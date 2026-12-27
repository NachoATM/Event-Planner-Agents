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
import re
from dataclasses import dataclass, field

import events
from services import llm, places

logger = logging.getLogger(__name__)

UNKNOWN_DATE = "fecha por determinar"


def eur(amount: float) -> str:
    """Importe en formato español: 1540 → '1.540 €' (con espacio de no separación)."""
    return f"{amount:,.0f}".replace(",", ".") + "\u00a0€"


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
    event_type: str = ""  # clave de events.EVENT_TYPES; "" si no se sabe
    needs: list[str] = field(default_factory=list)  # claves de events.NEEDS
    raw_text: str = ""
    llm_used: bool = False  # True si el parser usó LLM, False si usó regex
    assumed: list[str] = field(default_factory=list)  # campos que el texto no indicaba


@dataclass
class Price:
    amount: float
    per_person: bool = True

    def total(self, guests: int) -> float:
        return round(self.amount * (guests if self.per_person else 1), 2)


@dataclass
class Extra(Price):
    """Concepto añadido por el usuario: música, flores, transporte…"""
    label: str = ""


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

    # Decisiones del usuario al editar el plan
    caterer: dict | None = None
    venue_price: Price | None = None  # None → tarifa estimada
    catering_price: Price | None = None
    venue_rate: Price | None = None  # tarifa habitual del usuario, a falta de precio real
    catering_rate: Price | None = None
    extras: list[Extra] = field(default_factory=list)
    contingency_pct: float = 10.0  # margen para imprevistos

    # Sección CostAgent
    costs: dict = field(default_factory=dict)  # desglose por concepto
    total_cost: float = 0.0
    within_budget: bool = True

    # Sección AgendaAgent
    agenda: str = ""
    agenda_source: str = ""  # "llm" | "template"

    # Sección GuestAgent
    invitation: str = ""
    invitation_source: str = ""  # "llm" | "template"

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

    def fallback(self, state: EventState) -> None:
        """Completa la sección del agente sin servicios externos.
        El orquestador la usa cuando run() falla o agota su tiempo."""


def _describe(b: EventBrief) -> str:
    """Contexto del evento para los prompts, con las palabras del propio usuario."""
    needs = ", ".join(events.NEEDS[n].label for n in b.needs)
    return (
        f"{events.event_type(b.event_type).label}"
        + (f" (requisitos: {needs})" if needs else "")
        + f'. Petición original del cliente: "{b.raw_text}" '
        "(si contradice los datos siguientes, valen los datos)"
    )


def _plain_text(text: str) -> str:
    """Quita el Markdown que añaden los LLMs: la UI y el portapapeles usan texto plano."""
    text = re.sub(r"^#+\s*", "", text, flags=re.MULTILINE)
    return text.replace("**", "").replace("__", "")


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
    description = "Buscando en OpenStreetMap"

    # Heurístico de coste mientras el usuario no indique la tarifa real: €/persona
    COST_PER_PERSON = 35.0

    async def run(self, state: EventState) -> EventState:
        try:
            state.venues = await places.search_event_venues(
                state.lat, state.lon, state.brief.event_type, state.brief.needs)
        except places.PlacesUnavailable:
            self.fallback(state)
            return state

        if not state.venues:
            # GUARDARRAÍL: aviso explícito, no datos inventados
            state.warnings.append(
                "OpenStreetMap no tiene locales adecuados para este evento en la zona. "
                "Prueba con una ciudad cercana. El coste del local es una estimación."
            )
            logger.warning("VenueAgent: sin resultados OSM para (%.4f, %.4f)", state.lat, state.lon)

        logger.info("VenueAgent: %d locales", len(state.venues))
        return state

    def fallback(self, state: EventState) -> None:
        state.venues_unavailable = True
        state.warnings.append(
            "El servicio de OpenStreetMap no responde, así que no se han podido "
            "buscar locales. Inténtalo de nuevo en unos minutos. "
            "El coste del local es una estimación."
        )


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
    description = "Buscando en OpenStreetMap"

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

    @classmethod
    def cost_per_person(cls, style: str) -> float:
        return cls._CPP_BY_STYLE.get(events.plain(style), cls._DEFAULT_CPP)

    async def run(self, state: EventState) -> EventState:
        try:
            state.restaurants = await places.search_restaurants(
                state.lat, state.lon, state.brief.needs)
        except places.PlacesUnavailable:
            self.fallback(state)
            return state

        if not state.restaurants:
            state.warnings.append(
                "No se encontraron empresas de catering ni restaurantes con contacto en la zona. "
                "El coste del catering es una estimación por estilo."
            )

        logger.info("CateringAgent: %d opciones", len(state.restaurants))
        return state

    def fallback(self, state: EventState) -> None:
        state.restaurants_unavailable = True
        state.warnings.append(
            "El servicio de OpenStreetMap no responde, así que no se han podido "
            "buscar restaurantes. Inténtalo de nuevo en unos minutos. "
            "El coste del catering es una estimación por estilo."
        )


# ---------------------------------------------------------------------------
# CostAgent — herramienta: aritmética pura (sin LLM, sin APIs externas)
# ---------------------------------------------------------------------------

class CostAgent(BaseAgent):
    """
    Responsabilidad: calcular el coste total e imponer el guardarraíl de presupuesto.
    Herramienta: aritmética. Este agente NO llama al LLM ni a APIs externas.

    # GUARDARRAÍL PRESUPUESTARIO: si el total supera el presupuesto, se marca
    within_budget=False. El CriticAgent usa este flag para avisar y proponer ajustes.
    Usa el precio que indique el usuario; si no lo hay, su tarifa habitual y, en
    último término, una estimación por persona. Añade los conceptos extra y un margen para imprevistos.
    """
    name = "cost"
    description = "Sumando local, catering e imprevistos"

    async def run(self, state: EventState) -> EventState:
        guests = state.brief.guests
        venue = state.venue_price or state.venue_rate or Price(VenueAgent.COST_PER_PERSON)
        catering = (state.catering_price or state.catering_rate
                    or Price(CateringAgent.cost_per_person(state.brief.style)))
        prices = [venue, catering, *state.extras]

        def line(price: Price, **more) -> dict:
            return {"amount": price.amount, "per_person": price.per_person,
                    "total": price.total(guests), **more}

        state.venue_cost = venue.total(guests)
        state.catering_cost = catering.total(guests)
        subtotal = sum(price.total(guests) for price in prices)
        contingency = round(subtotal * state.contingency_pct / 100, 2)
        state.total_cost = round(subtotal + contingency, 2)
        state.within_budget = state.total_cost <= state.brief.budget
        state.costs = {
            "venue": line(venue, estimated=state.venue_price is None),
            "catering": line(catering, estimated=state.catering_price is None),
            "extras": [line(extra, label=extra.label) for extra in state.extras],
            "contingency_pct": state.contingency_pct,
            "contingency": contingency,
            # Lo que cuesta cada invitado de más o de menos
            "per_guest": sum(p.amount for p in prices if p.per_person) * (1 + state.contingency_pct / 100),
        }

        logger.info(
            "CostAgent: local=%.0f catering=%.0f extras=%d total=%.0f presupuesto=%.0f ok=%s",
            state.venue_cost, state.catering_cost, len(state.extras),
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
    description = "Ordenando los horarios"

    async def run(self, state: EventState) -> EventState:
        b = state.brief
        venue_name = self._venue_name(state)

        prompt = (
            f"Eres un coordinador de eventos experto. "
            f"Genera un programa detallado (run-of-show) para: {_describe(b)}. Estilo '{b.style}', "
            f"{b.guests} invitados, lugar previsto {venue_name}, {b.city}. Fecha: {b.date}. "
            f"Incluye horarios concretos, nombre de cada actividad y quién es responsable. "
            f"Formato: lista cronológica con 'HH:MM Actividad (responsable)'. "
            f"Idioma español. Texto plano, sin Markdown. Máximo 400 palabras."
        )
        system = "Eres un experto en planificación y coordinación de eventos sociales y corporativos."

        llm_response = await llm.generate(prompt, system=system)

        if llm_response:
            state.agenda = _plain_text(llm_response)
            state.agenda_source = "llm"
        else:
            self.fallback(state)
        logger.info("AgendaAgent: origen=%s (%d chars)", state.agenda_source, len(state.agenda))
        return state

    def fallback(self, state: EventState) -> None:
        state.agenda = self._template_agenda(state.brief, self._venue_name(state))
        state.agenda_source = "template"

    @staticmethod
    def _venue_name(state: EventState) -> str:
        return state.venues[0]["name"] if state.venues else "Lugar por decidir"

    def _template_agenda(self, b: EventBrief, venue_name: str) -> str:
        event = events.event_type(b.event_type)
        return "\n".join((
            f"Programa: {event.label}, {b.date}",
            f"{venue_name}, {b.city}, {b.guests} invitados",
            "",
            *event.schedule,
        ))


# ---------------------------------------------------------------------------
# GuestAgent — herramienta: LLM (Ollama) con fallback por plantilla
# ---------------------------------------------------------------------------

class GuestAgent(BaseAgent):
    """
    Responsabilidad: redactar el texto de invitación para los asistentes.
    Herramienta: LLM vía Ollama. Fallback: plantilla con los datos reales del evento.
    """
    name = "guests"
    description = "Escribiendo el texto"

    async def run(self, state: EventState) -> EventState:
        b = state.brief
        venue_name = self._venue_name(state)

        tone = "formal y cordial" if events.event_type(b.event_type).formal else "cálida y cercana"
        prompt = (
            f"Redacta una invitación {tone} para: {_describe(b)}. Estilo '{b.style}'. "
            f"Lugar previsto: {venue_name or 'por decidir'}, {b.city} (indica que está por confirmar). "
            f"Fecha: {b.date}. "
            f"Incluye: apertura emotiva, detalles del evento (fecha, lugar, hora aproximada), "
            f"instrucciones de RSVP y cierre memorable. "
            f"Idioma: español. Texto plano, sin Markdown. Máximo 250 palabras."
        )
        system = "Eres un redactor creativo especializado en comunicación de eventos."

        llm_response = await llm.generate(prompt, system=system)

        if llm_response:
            state.invitation = _plain_text(llm_response)
            state.invitation_source = "llm"
        else:
            self.fallback(state)
        logger.info("GuestAgent: origen=%s (%d chars)", state.invitation_source, len(state.invitation))
        return state

    def fallback(self, state: EventState) -> None:
        state.invitation = self._template_invitation(state.brief, self._venue_name(state))
        state.invitation_source = "template"

    @staticmethod
    def _venue_name(state: EventState) -> str:
        return state.venues[0]["name"] if state.venues else ""

    def _template_invitation(self, b: EventBrief, venue_name: str) -> str:
        event = events.event_type(b.event_type)
        if event.formal:
            greeting = "Estimado/a:"
            rsvp = "Le agradeceremos que confirme su asistencia con 15 días de antelación."
            closing = "Reciba un cordial saludo,"
        else:
            greeting = "¡Hola!"
            rsvp = "Confírmanos si vienes con 15 días de antelación para poder organizarlo todo."
            closing = "Con cariño,"
        # El lugar es una propuesta: nadie lo ha reservado todavía
        place = f"{venue_name}, {b.city}" if venue_name else b.city
        return f"""{greeting}

{event.opening}

Fecha: {b.date}
Lugar: {place} (por confirmar)
Hora: por confirmar

{rsvp}

{closing}
[Nombre de quien invita]"""


# ---------------------------------------------------------------------------
# Agente Crítico / Validador
# ---------------------------------------------------------------------------

_WEAK_FIT = 40  # por debajo, la clase de local solo sirve a falta de algo mejor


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

        if "budget" in state.brief.assumed:
            pending.append(
                f"Tu presupuesto: no lo indicabas y se ha supuesto {eur(state.brief.budget)}.")
        if "guests" in state.brief.assumed:
            pending.append(
                f"El número de invitados: no lo indicabas y se han supuesto {state.brief.guests}.")

        # ── GUARDARRAÍL PRESUPUESTARIO ──────────────────────────────────────
        if not state.within_budget:
            overrun = state.total_cost - state.brief.budget
            pct = f" ({overrun / state.brief.budget * 100:.0f} %)" if state.brief.budget else ""
            issues.append(
                f"El coste estimado ({eur(state.total_cost)}) supera el presupuesto "
                f"({eur(state.brief.budget)}) en {eur(overrun)}{pct}."
            )
            # Ahorros calculados con el mismo desglose que CostAgent
            guests = state.brief.guests
            fewer = int(guests * 0.8)
            saving = state.costs["per_guest"] * (guests - fewer)
            if guests > 30 and saving > 0:
                suggestions.append(
                    f"Reducir la lista de {guests} a {fewer} invitados "
                    f"ahorraría unos {eur(saving)}."
                )
            catering = state.costs["catering"]
            cpp_saving = catering["amount"] - CateringAgent.cost_per_person("casual")
            if catering["estimated"] and not state.catering_rate and cpp_saving > 0:
                saving = cpp_saving * guests * (1 + state.contingency_pct / 100)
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
                    f"El aforo de «{venue['name']}»: necesitas espacio para "
                    f"{state.brief.guests} personas."
                )
            else:
                if capacity < state.brief.guests:
                    issues.append(
                        f"El local «{venue['name']}» tiene capacidad declarada "
                        f"para {capacity} personas, pero hay {state.brief.guests} invitados."
                    )
                    suggestions.append("Busca un local con mayor aforo.")
            if state.venue_price:
                pending.append(f"La disponibilidad de «{venue['name']}».")
            else:
                pending.append(f"La disponibilidad y el precio real de «{venue['name']}».")
            for need in state.brief.needs:
                if need not in events.CATERING_NEEDS and need not in venue.get("needs_met", ()):
                    pending.append(
                        f"El requisito «{events.NEEDS[need].label}» en «{venue['name']}»: no consta."
                    )
            if venue.get("kind") == "hotel":
                pending.append(f"Si «{venue['name']}» acoge este tipo de eventos: es un hotel.")
            if venue.get("fit", 100) < _WEAK_FIT:
                event = events.event_type(state.brief.event_type).label
                issues.append(
                    f"No hay locales específicos para {event} en la zona. "
                    f"«{venue['name']}» es la opción más cercana a lo que buscas ({venue['type'].lower()})."
                )
                suggestions.append("Prueba con una ciudad mayor cercana.")

        caterer = state.caterer or {}
        caterer_name = f"«{caterer['name']}»" if caterer else "el catering"
        for need in state.brief.needs:
            if need in events.CATERING_NEEDS and need not in caterer.get("needs_met", ()):
                pending.append(f"Que {caterer_name} ofrezca {events.NEEDS[need].label}.")
        if not state.catering_price:
            pending.append(
                "El precio del catering: se ha usado tu tarifa habitual." if state.catering_rate
                else "El precio del catering: es una estimación por estilo.")

        # ── COMPLETITUD ─────────────────────────────────────────────────────
        if state.venues_unavailable and not state.venues:
            issues.append("No se han podido buscar locales: OpenStreetMap no responde.")
            suggestions.append("Vuelve a preparar el plan en unos minutos.")
        elif not state.venues:
            issues.append("El plan aún no tiene local.")
            suggestions.append("Escribe uno que conozcas o prueba con una ciudad cercana.")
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
            within = (
                "No se han detectado problemas. " if "budget" in state.brief.assumed
                else "El coste estimado entra en el presupuesto. "
            )
            summary = (
                f"{within}"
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
