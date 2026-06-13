"""
Orchestrator — coordinador central del sistema multiagente.

Responsabilidades (las cuatro del patrón orquestador-especialistas):
  1. PARSEO: convierte el texto libre del usuario en un EventBrief estructurado.
     Estrategia dual: LLM primero → regex como fallback → valores por defecto.
  2. SECUENCIACIÓN: llama a los agentes en orden respetando dependencias:
       geocoder → venue + catering → cost → agenda + guests → critic
  3. ESTADO COMPARTIDO: mantiene un EventState que los agentes enriquecen.
  4. LOG DE PASOS: genera eventos (async generator) para la UI en tiempo real.

Al final del pipeline, el CriticAgent valida coherencia y marca si se
necesita replanificación. El orquestador emite el plan completo como
último evento con type='complete'.
"""

import json
import logging
import re
from datetime import datetime
from typing import Any, AsyncGenerator

from agents import (
    AgendaAgent, CateringAgent, CostAgent, EventBrief, EventState,
    GuestAgent, VenueAgent,
)
from services import geocoding, llm

logger = logging.getLogger(__name__)

DEFAULT_CITY = "Madrid"


def _default_date() -> str:
    year = datetime.now().year
    return f"septiembre {year}"

_SPANISH_MONTHS = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)


# ---------------------------------------------------------------------------
# Agente Crítico / Validador — se define aquí porque es puramente lógico
# ---------------------------------------------------------------------------

class CriticAgent:
    """
    Agente final de validación. Comprueba:
      • Coherencia presupuestaria (guardarraíl duro)
      • Capacidad del local vs. número de invitados
      • Completitud del plan (todas las secciones generadas)
    Produce un informe estructurado y una recomendación de si hace falta
    replanificar. No llama a APIs externas — solo lógica sobre el estado.
    """
    name = "critic"

    async def run(self, state: EventState) -> EventState:
        issues: list[str] = []
        suggestions: list[str] = []

        # ── GUARDARRAÍL PRESUPUESTARIO ──────────────────────────────────────
        if not state.within_budget:
            overrun = state.total_cost - state.brief.budget
            pct = overrun / state.brief.budget * 100
            issues.append(
                f"El coste estimado (€{state.total_cost:,.0f}) supera el presupuesto "
                f"(€{state.brief.budget:,.0f}) en €{overrun:,.0f} ({pct:.1f}%)."
            )
            # Sugerencias concretas de reducción de coste
            if state.brief.guests > 30:
                suggestions.append(
                    f"Reducir la lista de invitados de {state.brief.guests} a "
                    f"{int(state.brief.guests * 0.8)} personas ahorraría ~€"
                    f"{(state.catering_cost * 0.2 + state.venue_cost * 0.1):,.0f}."
                )
            suggestions.append(
                "Considera un estilo más económico (ej. 'casual') que reduce "
                "el coste de catering por cubierto."
            )
            suggestions.append(
                "Busca locales municipales o espacios comunitarios que suelen "
                "tener tarifas más reducidas."
            )

        # ── CAPACIDAD DEL LOCAL ─────────────────────────────────────────────
        for venue in state.venues[:1]:  # revisamos el local principal
            cap_str = venue.get("capacity", "N/D")
            if cap_str not in ("N/D", "", None):
                try:
                    capacity = int(cap_str)
                    if capacity < state.brief.guests:
                        issues.append(
                            f"El local '{venue['name']}' tiene capacidad declarada "
                            f"para {capacity} personas, pero hay {state.brief.guests} invitados."
                        )
                        suggestions.append(
                            "Amplía el radio de búsqueda o busca un local con mayor aforo."
                        )
                except ValueError:
                    pass

        # ── COMPLETITUD ─────────────────────────────────────────────────────
        if not state.venues:
            issues.append("No se encontraron locales reales en OSM — el plan está incompleto.")
            suggestions.append(
                "Prueba con otra zona cercana o amplía el radio en SEARCH_RADIUS_METERS."
            )
        if not state.agenda.strip():
            issues.append("El programa del evento no fue generado.")
        if not state.invitation.strip():
            issues.append("El texto de invitación no fue generado.")

        # ── VEREDICTO FINAL ─────────────────────────────────────────────────
        status = "APROBADO" if not issues else "REQUIERE REVISIÓN"
        replanning = not state.within_budget or len(issues) > 2

        state.validation = {
            "status": status,
            "issues": issues,
            "suggestions": suggestions,
            "replanning_needed": replanning,
            "summary": (
                f"Plan {status}: {len(issues)} problema(s) detectado(s). "
                "Se recomienda replanificar." if replanning else
                f"Plan {status}: coherente y dentro del presupuesto."
            ),
        }

        logger.info("CriticAgent: %s — %d problemas, replanificar=%s",
                    status, len(issues), replanning)
        return state


# ---------------------------------------------------------------------------
# Parser de brief — LLM + regex + valores por defecto
# ---------------------------------------------------------------------------

async def _llm_parse(text: str) -> dict:
    """Extrae campos del brief usando el LLM. Devuelve {} si Ollama no responde."""
    prompt = (
        'Extrae del siguiente texto de evento los campos en JSON estricto:\n'
        '{"city": "<ciudad>", "guests": <entero>, "budget": <decimal>, '
        '"date": "<fecha o periodo>", "style": "<estilo>"}\n'
        f'Texto: "{text}"\n'
        'Responde SOLO con el JSON, sin texto adicional ni bloques de código.'
    )
    response = await llm.generate(prompt, system="Eres un extractor de datos estructurados.")
    if not response:
        return {}

    # Los LLMs a veces envuelven el JSON en markdown — lo extraemos con regex.
    # Usamos una búsqueda balanceada para soportar objetos anidados.
    start = response.find("{")
    if start != -1:
        depth = 0
        for i, ch in enumerate(response[start:], start):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidate = response[start : i + 1]
                    try:
                        return json.loads(candidate)
                    except json.JSONDecodeError:
                        logger.warning("JSON del LLM inválido: %s", candidate[:200])
                    break
    return {}


def _regex_parse(text: str) -> dict:
    """
    Parser heurístico de fallback usando expresiones regulares para español.
    Cubre los patrones más habituales en los briefs de demo.
    """
    result: dict[str, Any] = {}

    # Zona libre: "en Madrid", "en Costa Brava", "en Ribadesella",
    # "por la zona de Cádiz", etc. Evita una whitelist que sesgue a Madrid.
    city_pattern = (
        r'\b(?:por la zona de|zona de|alrededor de|cerca de|en|por)\s+'
        r'([A-Za-zÁÉÍÓÚÜÑáéíóúüñ][A-Za-zÁÉÍÓÚÜÑáéíóúüñ\s\.\'-]{1,60}?)'
        r'(?=,|\.|;|\s+(?:en\s+)?(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|'
        r'septiembre|octubre|noviembre|diciembre|con|para|presupuesto|estilo|de\s+\d{4})|$)'
    )
    m = re.search(city_pattern, text, re.IGNORECASE)
    if m:
        result["city"] = _clean_city(m.group(1))

    # Invitados: "80 personas", "para 80", "80 invitados", etc.
    m = re.search(r'(\d{1,4})\s*(?:personas?|invitados?|asistentes?|comensales?)', text, re.IGNORECASE)
    if m:
        result["guests"] = int(m.group(1))

    # Presupuesto: "15.000 €", "15000 euros", "15k €", "15 mil euros"
    m = re.search(
        r'(\d[\d.,]*)\s*(?:k\s*)?(?:€|euros?|EUR)',
        text, re.IGNORECASE
    )
    if m:
        raw = m.group(1).replace(".", "").replace(",", ".")
        budget = float(raw)
        if "k" in m.group(0).lower():
            budget *= 1000
        result["budget"] = budget

    # Fecha: mes en español (con año opcional)
    m = re.search(
        r'(enero|febrero|marzo|abril|mayo|junio|julio|agosto|'
        r'septiembre|octubre|noviembre|diciembre)'
        r'(?:\s+(?:de\s+)?(\d{4}))?',
        text, re.IGNORECASE,
    )
    if m:
        month = m.group(1).capitalize()
        year = m.group(2) or str(datetime.now().year)
        result["date"] = f"{month} {year}"

    # Estilo: búsqueda de palabras clave de estilo
    for style in ["rústico", "rustico", "elegante", "formal", "moderno", "casual",
                  "boho", "bohemio", "industrial", "vintage", "minimalista", "tropical"]:
        if style.lower() in text.lower():
            result["style"] = style
            break

    return result


def _clean_city(value: str) -> str:
    city = re.sub(r"\s+", " ", value).strip(" ,.;")
    city = re.sub(r"\s+España$", "", city, flags=re.IGNORECASE).strip(" ,.;")
    return city


def _format_date(value: str) -> str:
    raw = value.strip()
    if not raw:
        return _default_date()

    # HTML date input: 2025-09-20 → 20 septiembre 2025
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", raw)
    if m:
        year, month, day = m.groups()
        month_idx = max(1, min(12, int(month))) - 1
        return f"{int(day)} {_SPANISH_MONTHS[month_idx]} {year}"

    return raw


async def parse_brief(
    raw_text: str,
    *,
    city_override: str | None = None,
    date_override: str | None = None,
) -> EventBrief:
    """
    Convierte texto libre en EventBrief estructurado.
    Prioridad: LLM → rellena huecos con regex → defaults para lo que falte.
    Marca llm_used=True/False para que la UI lo muestre en la ficha.
    """
    brief = EventBrief(raw_text=raw_text)

    llm_data = await _llm_parse(raw_text)
    brief.llm_used = bool(llm_data)

    regex_data = _regex_parse(raw_text)

    # Merge: LLM tiene prioridad, regex rellena lo que LLM no extrajo
    merged = {**regex_data, **{k: v for k, v in llm_data.items() if v not in (None, "", 0)}}

    city = city_override or merged.get("city") or DEFAULT_CITY
    date = date_override or merged.get("date") or _default_date()

    brief.city = _clean_city(str(city)) or DEFAULT_CITY
    brief.guests = max(1, int(float(merged.get("guests", 50))))
    brief.budget = max(0.0, float(merged.get("budget", 10_000.0)))
    brief.date = _format_date(str(date))
    brief.style = str(merged.get("style", "moderno"))

    logger.info(
        "parse_brief: city=%s guests=%d budget=%.0f date=%s style=%s llm=%s",
        brief.city, brief.guests, brief.budget, brief.date, brief.style, brief.llm_used,
    )
    return brief


# ---------------------------------------------------------------------------
# Helpers para serializar el estado en los eventos SSE
# ---------------------------------------------------------------------------

def _brief_dict(b: EventBrief) -> dict:
    return {
        "city": b.city, "guests": b.guests, "budget": b.budget,
        "date": b.date, "style": b.style, "llm_used": b.llm_used,
    }


def _agent_data(name: str, state: EventState) -> dict:
    """Resumen compacto por agente para los eventos de la timeline."""
    if name == "venue":
        return {"count": len(state.venues), "cost": state.venue_cost}
    if name == "catering":
        return {"count": len(state.restaurants), "cost": state.catering_cost}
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


def _full_state(state: EventState) -> dict:
    """Serialización completa del estado para el evento 'complete'."""
    return {
        "brief": _brief_dict(state.brief),
        "coords": {"lat": state.lat, "lon": state.lon},
        "venues": state.venues,
        "venue_cost": state.venue_cost,
        "restaurants": state.restaurants,
        "catering_cost": state.catering_cost,
        "total_cost": state.total_cost,
        "budget": state.brief.budget,
        "within_budget": state.within_budget,
        "agenda": state.agenda,
        "invitation": state.invitation,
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
        date: str | None = None,
    ) -> AsyncGenerator[dict, None]:
        """
        Async generator. Emite un dict por cada paso del pipeline.
        El frontend consume estos eventos para animar la orquestación.
        """
        # ── 0. Señal de inicio ───────────────────────────────────────────────
        yield _step("orchestrator", "running", {}, "Orquestador iniciado")

        # ── 1. Parsing del brief ─────────────────────────────────────────────
        yield _step("parser", "running", {}, "Analizando brief (LLM + regex)…")
        brief = await parse_brief(raw_text, city_override=city, date_override=date)
        parser_msg = (
            f"Brief: {brief.city} · {brief.guests} inv. · "
            f"€{brief.budget:,.0f} · {brief.date} · estilo {brief.style}"
            + (" · [LLM ✓]" if brief.llm_used else " · [regex fallback]")
        )
        yield _step("parser", "done", _brief_dict(brief), parser_msg)

        # ── 2. Geocodificación ───────────────────────────────────────────────
        yield _step("geocoder", "running", {}, f"Geocodificando '{brief.city}'…")
        lat, lon = await geocoding.geocode_city(brief.city)
        state = EventState(brief=brief, lat=lat, lon=lon)
        yield _step(
            "geocoder", "done",
            {"lat": round(lat, 4), "lon": round(lon, 4)},
            f"Coordenadas: {lat:.4f}°N, {lon:.4f}°E",
        )

        # ── 3. Agentes especialistas ─────────────────────────────────────────
        for AgentClass in self._SPECIALIST_ORDER:
            agent = AgentClass()
            yield _step(agent.name, "running", {}, f"{agent.description}…")
            try:
                state = await agent.run(state)
                yield _step(agent.name, "done", _agent_data(agent.name, state),
                            f"Agente '{agent.name}' completado")
            except Exception as exc:
                logger.exception("Error en agente '%s'", agent.name)
                yield _step(agent.name, "error", {}, f"Error inesperado: {exc}")
                # Continuamos con el siguiente agente — degradación parcial

        # ── 4. Agente Crítico ────────────────────────────────────────────────
        yield _step("critic", "running", {}, "Validando coherencia del plan…")
        state = await CriticAgent().run(state)
        yield _step(
            "critic", "done",
            state.validation,
            state.validation.get("summary", "Validación completada"),
        )

        # ── 5. Plan completo ─────────────────────────────────────────────────
        yield {"type": "complete", "data": _full_state(state)}
