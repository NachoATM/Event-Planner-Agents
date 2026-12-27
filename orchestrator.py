"""
Orchestrator — coordinador central del sistema multiagente.

Responsabilidades (las cuatro del patrón orquestador-especialistas):
  1. PARSEO: convierte el texto libre del usuario en un EventBrief estructurado.
     Reglas para lo literal, LLM para el resto; lo que falta se marca como supuesto.
  2. SECUENCIACIÓN: llama a los agentes en orden respetando dependencias:
       geocoder → venue + catering → cost → agenda + guests → critic
  3. ESTADO COMPARTIDO: mantiene un EventState que los agentes enriquecen.
  4. LOG DE PASOS: genera eventos (async generator) para la UI en tiempo real.
  5. TIEMPO: cada paso tiene un límite. Si lo agota, se usa su alternativa y el
     plan continúa, así que nunca se pierde lo ya calculado.

Al final del pipeline, el CriticAgent valida coherencia y separa los
problemas detectados de lo que queda por comprobar. El orquestador emite el
plan completo como último evento con type='complete'.
"""

import asyncio
import logging
import os
import time
from collections.abc import AsyncGenerator
from dataclasses import asdict
from datetime import date as Date

from agents import (
    AgendaAgent,
    BaseAgent,
    CateringAgent,
    CostAgent,
    CriticAgent,
    EventBrief,
    EventState,
    GuestAgent,
    VenueAgent,
    eur,
)
from catalog import Catalog
from events import event_type
from parsing import BriefError, parse_brief
from services import geocoding

logger = logging.getLogger(__name__)

# Segundos para el plan completo y límite de cada consulta. Lo que sobra es para los textos.
PIPELINE_TIMEOUT = int(os.getenv("PIPELINE_TIMEOUT_SECONDS", "120"))
_PARSER_LIMIT = 30
# Los locales y el catering salen de la misma consulta: espera el primero que la pide
_VENUE_LIMIT = 45
_CATERING_LIMIT = 15


# ---------------------------------------------------------------------------
# Helpers para serializar el estado en los eventos SSE
# ---------------------------------------------------------------------------

def _brief_dict(b: EventBrief) -> dict:
    return asdict(b)


def _agent_data(name: str, state: EventState) -> dict:
    """Resumen compacto por agente para los eventos de la timeline."""
    if name == "venue":
        return {"count": len(state.venues)}
    if name == "catering":
        return {"count": len(state.restaurants)}
    if name == "cost":
        return {
            "venue_cost": state.venue_cost,
            "catering_cost": state.catering_cost,
            "total": state.total_cost,
            "budget": state.brief.budget,
            "within_budget": state.within_budget,
        }
    if name == "agenda":
        return {"preview": state.agenda[:120] + "…" if len(state.agenda) > 120 else state.agenda}
    if name == "guests":
        return {"preview": state.invitation[:120] + "…" if len(state.invitation) > 120 else state.invitation}
    return {}


def _done_message(name: str, state: EventState) -> str:
    """Resultado de un paso, en palabras del usuario."""
    if name in ("venue", "catering"):
        count = len(state.venues if name == "venue" else state.restaurants)
        return f"{count} {'opción encontrada' if count == 1 else 'opciones encontradas'}"
    if name == "cost":
        return f"{eur(state.total_cost)} de {eur(state.brief.budget)}"
    source = state.agenda_source if name == "agenda" else state.invitation_source
    return "Redactado con IA local" if source == "llm" else "Hecho con una plantilla"


def _full_state(state: EventState) -> dict:
    """Serialización completa del estado para el evento 'complete'."""
    return {
        "brief": _brief_dict(state.brief),
        "coords": {"lat": state.lat, "lon": state.lon},
        "venues": state.venues,
        "venues_unavailable": state.venues_unavailable,
        "restaurants": state.restaurants,
        "restaurants_unavailable": state.restaurants_unavailable,
        "caterer": state.caterer,
        "rates": {
            "venue": state.venue_rate and asdict(state.venue_rate),
            "catering": state.catering_rate and asdict(state.catering_rate),
        },
        "costs": state.costs,
        "total_cost": state.total_cost,
        "within_budget": state.within_budget,
        "agenda": state.agenda,
        "agenda_source": state.agenda_source,
        "invitation": state.invitation,
        "invitation_source": state.invitation_source,
        "validation": state.validation,
        "warnings": state.warnings,
        "disclaimer": state.disclaimer,
    }


def _step(agent: str, status: str, data: dict, message: str) -> dict:
    return {
        "type": "step",
        "agent": agent,
        "status": status,   # "running" | "done" | "error"
        "data": data,
        "message": message,
    }


def _error(message: str, field: str | None = None) -> dict:
    """Error que detiene el plan. `field` indica qué campo debe corregir el usuario."""
    return {"type": "error", "message": message, "field": field}


# ---------------------------------------------------------------------------
# Orchestrator principal
# ---------------------------------------------------------------------------

class Orchestrator:
    """
    Coordina el pipeline completo y emite eventos SSE como async generator.

    Grafo de dependencias:
      parse_brief → geocode → [VenueAgent, CateringAgent]
                                      ↓
                               CostAgent
                              ↙         ↘
                     AgendaAgent     GuestAgent
                              ↘         ↙
                             CriticAgent
                                  ↓
                            plan completo
    """

    # Agentes especialistas en orden de ejecución (respeta dependencias)
    _SPECIALIST_ORDER = [
        VenueAgent,
        CateringAgent,
        CostAgent,
        AgendaAgent,
        GuestAgent,
    ]

    async def run(
        self,
        raw_text: str,
        *,
        city: str | None = None,
        date: Date | None = None,
        brief: EventBrief | None = None,
        catalog: Catalog | None = None,
    ) -> AsyncGenerator[dict, None]:
        """
        Async generator. Emite un dict por cada paso del pipeline.
        El frontend consume estos eventos para animar la orquestación.
        Con `brief` (ficha ya confirmada por el usuario) no se analiza el texto.
        `catalog` son sus tarifas y proveedores, que van antes que los de OpenStreetMap.
        """
        deadline = time.monotonic() + PIPELINE_TIMEOUT

        # ── 0. Señal de inicio ───────────────────────────────────────────────
        yield _step("orchestrator", "running", {}, "Preparando el plan")

        # ── 1. Parsing del brief ─────────────────────────────────────────────
        yield _step("parser", "running", {}, "Leyendo la descripción…")
        try:
            brief = brief or await parse_brief(
                raw_text, city_override=city, date_override=date,
                llm_timeout=min(_PARSER_LIMIT, PIPELINE_TIMEOUT / 4),
            )
        except BriefError as exc:
            yield _error(str(exc), field=exc.field)
            return
        parser_msg = (
            f"{event_type(brief.event_type).label.capitalize()} en {brief.city or 'zona sin identificar'}, "
            f"{brief.guests} invitados, {eur(brief.budget)}, {brief.date}, estilo {brief.style}"
        )
        yield _step("parser", "done", _brief_dict(brief), parser_msg)

        if not brief.city:
            yield _error(
                "No se ha podido identificar la zona del evento. "
                "Escríbela en el campo Zona.", field="city",
            )
            return

        # ── 2. Geocodificación ───────────────────────────────────────────────
        yield _step("geocoder", "running", {}, f"Buscando {brief.city} en el mapa…")
        try:
            lat, lon = await geocoding.geocode_city(brief.city)
        except geocoding.GeocodingError as exc:
            yield _error(str(exc), field="city")
            return
        state = EventState(brief=brief, lat=lat, lon=lon)
        catalog = catalog or Catalog()
        catalog.prepare(state)
        yield _step(
            "geocoder", "done",
            {"lat": round(lat, 4), "lon": round(lon, 4)},
            f"{brief.city}, situada en el mapa",
        )

        # ── 3. Agentes especialistas ─────────────────────────────────────────
        for AgentClass in self._SPECIALIST_ORDER:
            agent = AgentClass()
            yield _step(agent.name, "running", {}, f"{agent.description}…")
            limit = self._time_limit(agent, deadline - time.monotonic())
            status, message = "done", ""
            try:
                async with asyncio.timeout(limit):
                    state = await agent.run(state)
            except TimeoutError:
                logger.warning("Agente '%s': agotados sus %.0f s", agent.name, limit)
                agent.fallback(state)
                message = "Ha tardado demasiado; el plan continúa con una alternativa"
            except Exception as exc:
                logger.exception("Error en agente '%s'", agent.name)
                agent.fallback(state)
                status = "error"
                message = ("Este paso ha fallado; el resto del plan continúa. "
                           f"Detalle: {type(exc).__name__} (ver logs/app.log)")
            # Los proveedores propios no dependen de que OpenStreetMap responda
            if isinstance(agent, VenueAgent):
                catalog.add_places("venue", state)
            elif isinstance(agent, CateringAgent):
                catalog.add_places("caterer", state)
            yield _step(agent.name, status, _agent_data(agent.name, state),
                        message or _done_message(agent.name, state))

        # ── 4. Agente Crítico ────────────────────────────────────────────────
        yield _step("critic", "running", {}, "Comprobando presupuesto, aforo y requisitos…")
        state = await CriticAgent().run(state)
        yield _step(
            "critic", "done",
            state.validation,
            state.validation.get("summary", "Validación completada"),
        )

        # ── 5. Plan completo ─────────────────────────────────────────────────
        yield _step("orchestrator", "done", {}, "Plan preparado")
        yield {"type": "complete", "data": _full_state(state)}

    @staticmethod
    def _time_limit(agent: BaseAgent, remaining: float) -> float:
        """Segundos para un agente. El programa deja la mitad del tiempo a la invitación."""
        remaining = max(0.0, remaining)
        if isinstance(agent, VenueAgent):
            return min(_VENUE_LIMIT, remaining)
        if isinstance(agent, CateringAgent):
            return min(_CATERING_LIMIT, remaining)
        return remaining / 2 if isinstance(agent, AgendaAgent) else remaining
