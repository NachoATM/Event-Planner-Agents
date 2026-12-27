"""
Agentes Especialistas — cada agente tiene una única responsabilidad y una
única herramienta externa. Esta separación mantiene el flujo claro, trazable
y fácil de auditar.

Flujo de datos compartido:
  EventBrief   — ficha estructurada del evento (inmutable tras el parsing)
  EventState   — estado mutable que los agentes enriquecen en secuencia

Guardarraíles (busca "# GUARDARRAÍL" en el código para localizarlos):
  1. VenueAgent / CateringAgent: nunca inventan lugares; solo datos de OSM.
  2. CostAgent: la comparación presupuestaria es aritmética pura, no LLM.
  3. AgendaAgent / GuestAgent: si el LLM falla, usan plantillas deterministas.
  4. El disclaimer de "no es una reserva real" siempre está presente en el estado.
"""

import logging
import unicodedata
from dataclasses import dataclass, field

from services import llm, places

logger = logging.getLogger(__name__)

UNKNOWN_DATE = "fecha por determinar"


def eur(amount: float) -> str:
    """Importe con separador de miles español: 1540 → '€1.540'."""
    return "€" + f"{amount:,.0f}".replace(",", ".")


# ---------------------------------------------------------------------------
# Modelos de datos compartidos
# ---------------------------------------------------------------------------

@dataclass
class EventBrief:
    """Ficha estructurada extraída del texto libre del usuario."""
    city: str = ""
    guests: int = 50
    budget: float = 10_000.0
    date: str = UNKNOWN_DATE
    style: str = "moderno"
    raw_text: str = ""
    llm_used: bool = False  # True si el parser usó LLM, False si usó regex


@dataclass
class EventState:
    """
    Estado compartido del pipeline. El orquestador lo pasa de agente en agente;
    cada uno rellena su sección sin tocar las del resto.
    """
    brief: EventBrief = field(default_factory=EventBrief)
    lat: float = 40.4168
    lon: float = -3.7038

    # Sección VenueAgent
    venues: list[dict] = field(default_factory=list)
    venues_unavailable: bool = False  # True si falló el servicio, no si hay 0 resultados
    venue_cost: float = 0.0

    # Sección CateringAgent
    restaurants: list[dict] = field(default_factory=list)
    restaurants_unavailable: bool = False
    catering_cost: float = 0.0

    # Sección CostAgent
    total_cost: float = 0.0
    within_budget: bool = True

    # Sección AgendaAgent
    agenda: str = ""

    # Sección GuestAgent
    invitation: str = ""

    # Sección CriticAgent (rellenada por el orquestador)
    validation: dict = field(default_factory=dict)

    # Advertencias acumuladas de todos los agentes
    warnings: list[str] = field(default_factory=list)

    # GUARDARRAÍL: disclaimer permanente — siempre presente en la respuesta final
    disclaimer: str = (
        "⚠️ Plan orientativo generado con IA local + datos de OpenStreetMap. "
        "Los locales y restaurantes pueden estar desactualizados. "
        "Nada aquí constituye una reserva real. "
        "Verifica disponibilidad directamente con cada proveedor."
    )


# ---------------------------------------------------------------------------
# Clase base (protocolo mínimo)
# ---------------------------------------------------------------------------

class BaseAgent:
    name: str = "base"
    description: str = ""

    async def run(self, state: EventState) -> EventState:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# VenueAgent — herramienta: Overpass API (locales de eventos)
# ---------------------------------------------------------------------------

class VenueAgent(BaseAgent):
    """
    Responsabilidad: encontrar espacios reales para eventos en OpenStreetMap.
    Herramienta: places.search_event_venues → Overpass API (sin API key).

    # GUARDARRAÍL: si Overpass no devuelve nada, el agente AVISA al usuario
    en lugar de inventar un local. El coste se estima igual para que
    CostAgent pueda funcionar con datos coherentes.
    """
    name = "venue"
    description = "Busca locales para eventos en OpenStreetMap"

    # Heurístico de coste cuando el local no tiene tarifa publicada: €/persona
    _COST_PER_PERSON = 35.0

    async def run(self, state: EventState) -> EventState:
        try:
            state.venues = await places.search_event_venues(state.lat, state.lon)
        except places.PlacesUnavailable:
            state.venues_unavailable = True
        venues = state.venues

        # Coste estimado (heurístico declarado como tal, no inventado)
        state.venue_cost = round(self._COST_PER_PERSON * state.brief.guests, 2)

        if state.venues_unavailable:
            state.warnings.append(
                "El servicio de OpenStreetMap no responde, así que no se han podido "
                "buscar locales. Inténtalo de nuevo en unos minutos. "
                "El coste del local es una estimación."
            )
        elif not venues:
            # GUARDARRAÍL: aviso explícito, no datos inventados
            state.warnings.append(
                "No se encontraron locales para eventos en OSM en esta ciudad. "
                "Puede que el radio de búsqueda sea pequeño o la cobertura de OSM "
                "en esa zona sea limitada. Se mantiene una estimación de coste heurística."
            )
            logger.warning("VenueAgent: sin resultados OSM para (%.4f, %.4f)", state.lat, state.lon)

        logger.info("VenueAgent: %d locales, coste estimado €%.0f", len(venues), state.venue_cost)
        return state


# ---------------------------------------------------------------------------
# CateringAgent — herramienta: Overpass API (restaurantes) + heurístico de precio
# ---------------------------------------------------------------------------

class CateringAgent(BaseAgent):
    """
    Responsabilidad: encontrar restaurantes/caterers y estimar el coste de catering.
    Herramienta: places.search_restaurants → Overpass API.

    El coste por cubierto depende del estilo del evento (tabla de heurísticos
    declarada explícitamente, no generada por LLM).
    """
    name = "catering"
    description = "Busca restaurantes y estima coste de catering"

    # Tabla de precio por cubierto según estilo (€/persona) — heurístico documentado.
    # Las claves están sin tildes (se normalizan antes de buscar).
    _CPP_BY_STYLE: dict[str, float] = {
        "rustico":      45.0,
        "elegante":     85.0,
        "formal":       90.0,
        "moderno":      55.0,
        "casual":       35.0,
        "boho":         40.0,
        "bohemio":      40.0,
        "industrial":   50.0,
        "vintage":      48.0,
        "minimalista":  52.0,
        "tropical":     42.0,
        "campestre":    43.0,
    }
    _DEFAULT_CPP = 50.0

    @staticmethod
    def _normalize_style(style: str) -> str:
        """Strips accents and lowercases so 'Rústico' matches 'rustico'."""
        nfkd = unicodedata.normalize("NFKD", style)
        return "".join(c for c in nfkd if not unicodedata.combining(c)).lower()

    @classmethod
    def cost_per_person(cls, style: str) -> float:
        return cls._CPP_BY_STYLE.get(cls._normalize_style(style), cls._DEFAULT_CPP)

    async def run(self, state: EventState) -> EventState:
        try:
            state.restaurants = await places.search_restaurants(state.lat, state.lon)
        except places.PlacesUnavailable:
            state.restaurants_unavailable = True
        restaurants = state.restaurants

        cpp = self.cost_per_person(state.brief.style)
        state.catering_cost = round(cpp * state.brief.guests, 2)

        if state.restaurants_unavailable:
            state.warnings.append(
                "El servicio de OpenStreetMap no responde, así que no se han podido "
                "buscar restaurantes. Inténtalo de nuevo en unos minutos. "
                "El coste del catering es una estimación por estilo."
            )
        elif not restaurants:
            state.warnings.append(
                "No se encontraron restaurantes/caterers en OSM. "
                "La estimación de coste de catering se basa en heurísticos por estilo."
            )

        logger.info(
            "CateringAgent: %d restaurantes, €%.0f/cub × %d = €%.0f",
            len(restaurants), cpp, state.brief.guests, state.catering_cost,
        )
        return state


# ---------------------------------------------------------------------------
# CostAgent — herramienta: aritmética pura (sin LLM, sin APIs externas)
# ---------------------------------------------------------------------------

class CostAgent(BaseAgent):
    """
    Responsabilidad: calcular el coste total e imponer el guardarraíl de presupuesto.
    Herramienta: aritmética. Este agente NO llama al LLM ni a APIs externas.

    # GUARDARRAÍL PRESUPUESTARIO: si el total supera el presupuesto, se marca
    within_budget=False. El CriticAgent usa este flag para avisar y proponer ajustes.
    Un margen de contingencia del 10 % se añade siempre para imprevistos.
    """
    name = "cost"
    description = "Calcula costes totales y verifica el presupuesto"

    CONTINGENCY = 0.10  # 10 % de margen para imprevistos

    async def run(self, state: EventState) -> EventState:
        subtotal = state.venue_cost + state.catering_cost
        contingency = round(subtotal * self.CONTINGENCY, 2)
        state.total_cost = round(subtotal + contingency, 2)
        state.within_budget = state.total_cost <= state.brief.budget

        logger.info(
            "CostAgent: local=€%.0f catering=€%.0f contingencia=€%.0f "
            "total=€%.0f presupuesto=€%.0f ok=%s",
            state.venue_cost, state.catering_cost, contingency,
            state.total_cost, state.brief.budget, state.within_budget,
        )
        return state


# ---------------------------------------------------------------------------
# AgendaAgent — herramienta: LLM (Ollama) con fallback por plantilla
# ---------------------------------------------------------------------------

class AgendaAgent(BaseAgent):
    """
    Responsabilidad: generar el programa detallado del evento (run-of-show).
    Herramienta: LLM vía Ollama. Si Ollama no responde, usa plantilla determinista.

    La plantilla de fallback es funcional y defendible — no es un error,
    es una degradación elegante que mantiene la demo operativa.
    """
    name = "agenda"
    description = "Genera el programa del evento con LLM"

    async def run(self, state: EventState) -> EventState:
        b = state.brief
        venue_name = state.venues[0]["name"] if state.venues else "el espacio seleccionado"

        prompt = (
            f"Eres un coordinador de eventos experto. "
            f"Genera un programa detallado (run-of-show) para un evento de estilo '{b.style}' "
            f"con {b.guests} invitados, celebrado en {venue_name}, {b.city}. Fecha: {b.date}. "
            f"Incluye horarios concretos, nombre de cada actividad y quién es responsable. "
            f"Formato: lista cronológica con 'HH:MM — Actividad (responsable)'. "
            f"Idioma español. Máximo 400 palabras."
        )
        system = "Eres un experto en planificación y coordinación de eventos sociales y corporativos."

        llm_response = await llm.generate(prompt, system=system)

        if llm_response:
            state.agenda = llm_response
            logger.info("AgendaAgent: agenda LLM (%d chars)", len(state.agenda))
        else:
            # Fallback por plantilla — resultado determinista y coherente
            state.agenda = self._template_agenda(b, venue_name)
            logger.info("AgendaAgent: agenda por plantilla (Ollama no disponible)")

        return state

    def _template_agenda(self, b: EventBrief, venue_name: str) -> str:
        style_adj = {"rústico": "campestre", "elegante": "de gala", "moderno": "contemporáneo"}.get(
            b.style.lower(), b.style
        )
        return f"""PROGRAMA DEL EVENTO — {b.date.upper()}
{venue_name} · {b.city} · Estilo {b.style} · {b.guests} invitados

09:00 — Montaje y decoración del espacio (equipo de producción)
10:30 — Revisión final de catering y protocolo (coordinador/a)
12:00 — Apertura de puertas · Bienvenida con cóctel de llegada (anfitriones)
13:00 — Inicio del acto principal (maestro/a de ceremonias)
13:30 — Presentaciones / ceremonia {style_adj} (protagonistas + MC)
14:30 — Entrada al comedor · Primer servicio (catering)
15:30 — Entregas, discursos o actividades centrales (anfitriones)
16:30 — Postre y café · Música ambiente (DJ / cuarteto)
17:30 — Actividades de entretenimiento para los invitados (animación)
19:00 — Brindis oficial y palabras de cierre (anfitriones)
19:30 — Fotografía grupal y despedida (fotógrafo/a)
20:00 — Fin del evento · Inicio de desmontaje (equipo de producción)

(*Programa generado mediante plantilla — Ollama no disponible en este momento)"""


# ---------------------------------------------------------------------------
# GuestAgent — herramienta: LLM (Ollama) con fallback por plantilla
# ---------------------------------------------------------------------------

class GuestAgent(BaseAgent):
    """
    Responsabilidad: redactar el texto de invitación para los asistentes.
    Herramienta: LLM vía Ollama. Fallback: plantilla con los datos reales del evento.
    """
    name = "guests"
    description = "Redacta la invitación con LLM"

    async def run(self, state: EventState) -> EventState:
        b = state.brief
        venue_name = state.venues[0]["name"] if state.venues else "nuestro espacio seleccionado"

        prompt = (
            f"Redacta una invitación elegante y cálida para un evento de estilo '{b.style}' "
            f"que tendrá lugar en {venue_name}, {b.city}. Fecha: {b.date}. "
            f"Dirigida a {b.guests} invitados. El tono debe ser acorde al estilo '{b.style}'. "
            f"Incluye: apertura emotiva, detalles del evento (fecha, lugar, hora aproximada), "
            f"instrucciones de RSVP y cierre memorable. "
            f"Idioma: español. Máximo 250 palabras."
        )
        system = "Eres un redactor creativo especializado en comunicación de eventos."

        llm_response = await llm.generate(prompt, system=system)

        if llm_response:
            state.invitation = llm_response
            logger.info("GuestAgent: invitación LLM (%d chars)", len(state.invitation))
        else:
            state.invitation = self._template_invitation(b, venue_name)
            logger.info("GuestAgent: invitación por plantilla (Ollama no disponible)")

        return state

    def _template_invitation(self, b: EventBrief, venue_name: str) -> str:
        return f"""✉ INVITACIÓN

Querido/a invitado/a,

Nos complace enormemente convocaros a un {b.style} e inolvidable evento
que celebraremos en {venue_name}, {b.city}.

Rodeados de quienes más queremos, compartiremos
una jornada diseñada con todo el cariño del mundo. Cada detalle ha sido
pensado para que viváis una experiencia única e irrepetible.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  📅 Fecha:   {b.date}
  📍 Lugar:   {venue_name}
  🏙  Ciudad:  {b.city}
  👥 Aforo:   {b.guests} personas
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Os pedimos que confirmáis vuestra asistencia antes de 15 días previos
al evento, para poder organizarlo todo con el mimo que os merecéis.

Con todo nuestro cariño,
El equipo organizador

(*Invitación generada mediante plantilla — Ollama no disponible en este momento)"""
