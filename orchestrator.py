"""
Orchestrator — coordinador central del sistema multiagente.

Responsabilidades (las cuatro del patrón orquestador-especialistas):
  1. PARSEO: convierte el texto libre del usuario en un EventBrief estructurado.
     Estrategia dual: LLM primero → regex como fallback → valores por defecto.
  2. SECUENCIACIÓN: llama a los agentes en orden respetando dependencias:
       geocoder → venue + catering → cost → agenda + guests → critic
  3. ESTADO COMPARTIDO: mantiene un EventState que los agentes enriquecen.
  4. LOG DE PASOS: genera eventos (async generator) para la UI en tiempo real.

Al final del pipeline, el CriticAgent valida coherencia y separa los
problemas detectados de lo que queda por comprobar. El orquestador emite el
plan completo como último evento con type='complete'.
"""

import json
import logging
import math
import re
from datetime import datetime
from typing import Any, AsyncGenerator

from agents import (
    AgendaAgent, CateringAgent, CostAgent, EventBrief, EventState,
    GuestAgent, UNKNOWN_DATE, VenueAgent, eur,
)
from services import geocoding, llm

logger = logging.getLogger(__name__)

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
    Separa los problemas detectados de lo que no se ha podido comprobar: con datos
    de OSM no se conocen disponibilidad ni precio, así que nunca «aprueba» un plan.
    No llama a APIs externas — solo lógica sobre el estado.
    """
    name = "critic"

    async def run(self, state: EventState) -> EventState:
        issues: list[str] = []
        suggestions: list[str] = []
        pending: list[str] = []

        # ── GUARDARRAÍL PRESUPUESTARIO ──────────────────────────────────────
        if not state.within_budget:
            overrun = state.total_cost - state.brief.budget
            pct = f" ({overrun / state.brief.budget * 100:.0f} %)" if state.brief.budget else ""
            issues.append(
                f"El coste estimado ({eur(state.total_cost)}) supera el presupuesto "
                f"({eur(state.brief.budget)}) en {eur(overrun)}{pct}."
            )
            # Sugerencias con el ahorro calculado con el mismo modelo que CostAgent:
            # local y catering son costes por persona, más la contingencia.
            guests = state.brief.guests
            if guests > 30:
                fewer = int(guests * 0.8)
                saving = state.total_cost * (guests - fewer) / guests
                suggestions.append(
                    f"Reducir la lista de {guests} a {fewer} invitados "
                    f"ahorraría unos {eur(saving)}."
                )
            casual_cpp = CateringAgent.cost_per_person("casual")
            cpp_saving = CateringAgent.cost_per_person(state.brief.style) - casual_cpp
            if cpp_saving > 0:
                saving = cpp_saving * guests * (1 + CostAgent.CONTINGENCY)
                suggestions.append(
                    f"Un catering de estilo casual ahorraría unos {eur(saving)}."
                )
            suggestions.append(
                "Busca locales municipales o espacios comunitarios que suelen "
                "tener tarifas más reducidas."
            )

        # ── CAPACIDAD DEL LOCAL ─────────────────────────────────────────────
        for venue in state.venues[:1]:  # revisamos el local principal
            try:
                capacity = int(venue.get("capacity"))
            except (TypeError, ValueError):
                pending.append(
                    f"El aforo de «{venue['name']}»: OpenStreetMap no lo indica y "
                    f"necesitas espacio para {state.brief.guests} personas."
                )
            else:
                if capacity < state.brief.guests:
                    issues.append(
                        f"El local «{venue['name']}» tiene capacidad declarada "
                        f"para {capacity} personas, pero hay {state.brief.guests} invitados."
                    )
                    suggestions.append("Busca un local con mayor aforo.")
            pending.append(f"La disponibilidad y el precio real de «{venue['name']}».")

        # ── COMPLETITUD ─────────────────────────────────────────────────────
        if state.venues_unavailable:
            issues.append("No se han podido buscar locales: OpenStreetMap no responde.")
            suggestions.append("Vuelve a generar el plan en unos minutos.")
        elif not state.venues:
            issues.append("No se encontraron locales reales en OSM — el plan está incompleto.")
            suggestions.append(
                "Prueba con otra zona cercana o amplía el radio en SEARCH_RADIUS_METERS."
            )
        if not state.agenda.strip():
            issues.append("El programa del evento no fue generado.")
        if not state.invitation.strip():
            issues.append("El texto de invitación no fue generado.")

        # ── VEREDICTO FINAL ─────────────────────────────────────────────────
        status = "REQUIERE REVISIÓN" if issues else "FALTA COMPROBAR"
        if issues:
            n = len(issues)
            summary = "Se ha detectado 1 problema." if n == 1 else f"Se han detectado {n} problemas."
        else:
            summary = (
                "El coste estimado entra en el presupuesto. "
                "Confirma los puntos pendientes antes de reservar."
            )

        state.validation = {
            "status": status,
            "issues": issues,
            "suggestions": suggestions,
            "pending": pending,
            "summary": summary,
        }

        logger.info("CriticAgent: %s — %d problemas", status, len(issues))
        return state


# ---------------------------------------------------------------------------
# Parser de brief — LLM + regex + valores por defecto
# ---------------------------------------------------------------------------

def _to_number(value: Any) -> float | None:
    """
    Convierte a número un valor del LLM o del texto: 15000, "15.000 €", "1,5k",
    "80 personas". Devuelve None si no hay un número utilizable.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) and value >= 0 else None

    m = re.search(r"(\d[\d.,]*)\s*(k\b|mil\b)?", str(value), re.IGNORECASE)
    if not m:
        return None
    raw = m.group(1).rstrip(".,")
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw):
        raw = re.sub(r"[.,]", "", raw)  # 15.000 / 15,000 → miles
    elif "," in raw and raw.rfind(",") > raw.rfind("."):
        raw = raw.replace(".", "").replace(",", ".")  # 15.000,50
    else:
        raw = raw.replace(",", "")  # 15,000.50
    try:
        number = float(raw)
    except ValueError:
        return None
    return number * 1000 if m.group(2) else number


def _clean_llm_data(data: dict) -> dict:
    """Descarta lo que el LLM devuelva con un tipo o contenido inservible."""
    clean: dict[str, Any] = {}
    for key in ("guests", "budget"):
        number = _to_number(data.get(key))
        if number and number >= 1:  # 0 suele significar «no lo sé»
            clean[key] = number
    for key in ("city", "date", "style"):
        value = data.get(key)
        # "<ciudad>" es la plantilla del prompt devuelta sin rellenar
        if isinstance(value, str) and value.strip() and "<" not in value:
            clean[key] = value.strip()
    return clean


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
                        return _clean_llm_data(json.loads(candidate))
                    except json.JSONDecodeError:
                        logger.warning("JSON del LLM inválido: %s", candidate[:200])
                    break
    return {}


def _find_city(text: str) -> str:
    """
    Busca la zona en texto libre: "en Costa Brava", "por la zona de Cádiz"…
    Solo acepta nombres con mayúscula para no confundir "en una finca" o
    "en septiembre" con una ciudad; después busca ciudades conocidas sin importar
    mayúsculas ni preposición. Devuelve "" si no hay ninguna: mejor preguntar
    que planificar en el sitio equivocado.
    """
    # Palabras con mayúscula unidas por partículas: "Jerez de la Frontera"
    word = r"[A-ZÁÉÍÓÚÜÑ][\w'’\-]*"
    name = rf"{word}(?:\s+(?:(?:de|del|la|las|los|el|y)\s+)*{word})*"
    pattern = rf"\b(?i:zona de|alrededor de|cerca de|en|por)\s+(?:(?:el|la|los|las)\s+)?({name})"
    for m in re.finditer(pattern, text):
        city = _clean_city(m.group(1))
        if city.split()[0].lower() not in _SPANISH_MONTHS:
            return city

    for known in geocoding.known_cities():
        m = re.search(rf"(?<!\w){re.escape(known)}(?!\w)", text, re.IGNORECASE)
        if m:
            return m.group(0)
    return ""


def _regex_parse(text: str) -> dict:
    """
    Parser heurístico de fallback usando expresiones regulares para español.
    Cubre los patrones más habituales en los briefs de demo.
    """
    result: dict[str, Any] = {}

    city = _find_city(text)
    if city:
        result["city"] = city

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
        budget = _to_number(m.group(0))
        if budget is not None:
            result["budget"] = budget

    # Fecha: mes en español (con día y año opcionales)
    m = re.search(
        r'\b(?:(\d{1,2})\s+(?:de\s+)?)?(enero|febrero|marzo|abril|mayo|junio|julio|agosto|'
        r'septiembre|octubre|noviembre|diciembre)\b'
        r'(?:\s+(?:de\s+)?(\d{4}))?',
        text, re.IGNORECASE,
    )
    if m:
        day, month, year = m.group(1), m.group(2).lower(), m.group(3)
        if not year:  # sin año: la próxima vez que llegue ese mes
            now = datetime.now()
            year = now.year + (_SPANISH_MONTHS.index(month) + 1 < now.month)
        result["date"] = f"{day} {month} {year}" if day else f"{month} {year}"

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
        return UNKNOWN_DATE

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
    Prioridad: formulario → LLM → regex → defaults para lo que falte.
    La ciudad no tiene default: si no se identifica, queda vacía y el
    orquestador la pide.
    Marca llm_used=True/False para que la UI lo muestre en la ficha.
    """
    brief = EventBrief(raw_text=raw_text)

    llm_data = await _llm_parse(raw_text)
    brief.llm_used = bool(llm_data)

    regex_data = _regex_parse(raw_text)

    # Merge: LLM tiene prioridad, regex rellena lo que LLM no extrajo
    merged = {**regex_data, **llm_data}

    brief.city = _clean_city(city_override or merged.get("city") or "")
    brief.guests = max(1, int(merged.get("guests", 50)))
    brief.budget = merged.get("budget", 10_000.0)
    brief.date = _format_date(date_override or merged.get("date") or "")
    brief.style = merged.get("style", "moderno")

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
        "venues_unavailable": state.venues_unavailable,
        "venue_cost": state.venue_cost,
        "restaurants": state.restaurants,
        "restaurants_unavailable": state.restaurants_unavailable,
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
            f"Brief: {brief.city or 'zona sin identificar'} · {brief.guests} inv. · "
            f"{eur(brief.budget)} · {brief.date} · estilo {brief.style}"
            + (" · [LLM ✓]" if brief.llm_used else " · [regex fallback]")
        )
        yield _step("parser", "done", _brief_dict(brief), parser_msg)

        if not brief.city:
            yield _error(
                "No se ha podido identificar la zona del evento. "
                "Escríbela en el campo Zona.", field="city",
            )
            return

        # ── 2. Geocodificación ───────────────────────────────────────────────
        yield _step("geocoder", "running", {}, f"Geocodificando '{brief.city}'…")
        try:
            lat, lon = await geocoding.geocode_city(brief.city)
        except geocoding.GeocodingError as exc:
            yield _error(str(exc), field="city")
            return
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
                yield _step(agent.name, "error", {},
                            "Este paso ha fallado; el resto del plan continúa. "
                            f"Detalle: {type(exc).__name__} (ver logs/app.log)")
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
        yield _step("orchestrator", "done", {}, "Plan preparado")
        yield {"type": "complete", "data": _full_state(state)}
