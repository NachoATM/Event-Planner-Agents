"""
Tipos de evento y requisitos: qué se reconoce en el texto y qué implica.

Es el único sitio que hay que tocar para añadir un tipo de evento o un requisito.
"""

import re
import unicodedata
from dataclasses import dataclass, field


def plain(text: str) -> str:
    """Minúsculas y sin tildes, para comparar."""
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c)).lower()


@dataclass(frozen=True)
class EventType:
    label: str                 # cómo se nombra: "boda"
    words: str                 # regex (sin tildes) que lo identifica
    venues: dict[str, int]     # clase de lugar (ver places.VENUE_KINDS) → idoneidad 0-100
    opening: str               # primera frase de la invitación
    schedule: tuple[str, ...]  # programa orientativo
    formal: bool = field(default=False)


_PARTY_VENUES = {"events": 90, "banquet": 80, "hotel": 45, "community": 30}

EVENT_TYPES: dict[str, EventType] = {
    "familiar": EventType(
        "celebración familiar",
        r"bodas de (?:oro|plata)|bautizos?|comunion(?:es)?|aniversarios?|celebracion familiar",
        {"events": 85, "banquet": 90, "hotel": 45, "community": 25},
        "Nos hará mucha ilusión contar contigo en nuestra celebración familiar.",
        ("11:00 — Montaje y decoración (equipo de producción)",
         "13:00 — Recepción de invitados y aperitivo (anfitriones)",
         "14:00 — Comida (catering)",
         "16:00 — Tarta, palabras y fotos de familia (anfitriones)",
         "17:00 — Sobremesa y actividades para los niños (animación)",
         "20:00 — Despedida y recogida (equipo de producción)"),
    ),
    "boda": EventType(
        "boda", r"bodas?|casamiento|nupcial(?:es)?|enlace matrimonial",
        {"events": 90, "banquet": 85, "hotel": 50, "community": 10},
        "Nos casamos y queremos celebrarlo contigo.",
        ("09:00 — Montaje y decoración (equipo de producción)",
         "12:00 — Llegada de invitados (coordinación)",
         "12:30 — Ceremonia (oficiante)",
         "13:15 — Cóctel y fotografías (catering y fotógrafo/a)",
         "14:30 — Banquete (catering)",
         "17:00 — Tarta y brindis (la pareja)",
         "17:30 — Primer baile y música (DJ)",
         "20:30 — Recena (catering)",
         "22:00 — Fin de fiesta y recogida (equipo de producción)"),
    ),
    "cumpleanos": EventType(
        "cumpleaños", r"cumpleanos|cumple", _PARTY_VENUES,
        "¡Estamos de cumpleaños y queremos celebrarlo contigo!",
        ("16:00 — Montaje y decoración (organización)",
         "18:00 — Llegada de invitados y bienvenida (anfitriones)",
         "18:30 — Merienda o picoteo (catering)",
         "19:30 — Juegos, música o actividad principal (animación)",
         "20:30 — Tarta y regalos (anfitriones)",
         "22:00 — Despedida y recogida (organización)"),
    ),
    "congreso": EventType(
        "congreso o jornada",
        r"congresos?|conferencias?|jornadas?|seminarios?|simposios?|convencion(?:es)?|"
        r"talleres|taller|formacion|presentacion de",
        {"conference": 95, "hotel": 65, "events": 60, "arts": 40, "community": 25},
        "Tenemos el placer de invitarle a nuestra jornada.",
        ("08:00 — Montaje y prueba de sonido e imagen (equipo técnico)",
         "09:00 — Acreditación y café de bienvenida (secretaría)",
         "09:30 — Apertura (organización)",
         "10:00 — Primera sesión (ponentes)",
         "11:30 — Pausa para café (catering)",
         "12:00 — Segunda sesión y preguntas (ponentes)",
         "14:00 — Comida (catering)",
         "15:30 — Talleres o mesas redondas (moderación)",
         "17:30 — Conclusiones y cierre (organización)"),
        formal=True,
    ),
    "cena": EventType(
        "cena", r"cenas?",
        {"banquet": 90, "restaurant": 70, "events": 60, "hotel": 45},
        "Nos encantaría que nos acompañaras en esta cena.",
        ("18:30 — Montaje de sala y mesas (catering)",
         "20:30 — Recepción y aperitivo (anfitriones)",
         "21:00 — Cena (catering)",
         "22:30 — Postre, brindis y palabras (anfitriones)",
         "23:00 — Copas y música (DJ)",
         "01:00 — Cierre y recogida (catering)"),
    ),
    "comida": EventType(
        "comida", r"comidas?|almuerzos?|brunch",
        {"banquet": 90, "restaurant": 70, "events": 60, "hotel": 45},
        "Nos encantaría que nos acompañaras en esta comida.",
        ("12:00 — Montaje de sala y mesas (catering)",
         "13:30 — Recepción y aperitivo (anfitriones)",
         "14:15 — Comida (catering)",
         "15:45 — Postre, café y palabras (anfitriones)",
         "16:30 — Sobremesa (anfitriones)",
         "18:00 — Cierre y recogida (catering)"),
    ),
    "empresa": EventType(
        "evento de empresa", r"empresas?|corporativ[oa]s?|team ?building|networking|afterwork",
        {"events": 80, "conference": 75, "hotel": 65, "banquet": 50, "arts": 35, "community": 10},
        "Tenemos el placer de invitarle a nuestro evento.",
        ("08:30 — Montaje y prueba técnica (producción)",
         "10:00 — Recepción y café (organización)",
         "10:30 — Bienvenida y presentación (dirección)",
         "11:30 — Actividad principal o dinámicas de equipo (facilitación)",
         "14:00 — Comida o cóctel (catering)",
         "16:00 — Reconocimientos y networking (dirección)",
         "17:30 — Cierre y recogida (producción)"),
        formal=True,
    ),
    "fiesta": EventType(
        "fiesta", r"fiestas?|despedidas?|graduacion(?:es)?|jubilacion(?:es)?", _PARTY_VENUES,
        "Hay fiesta y contamos contigo.",
        ("18:00 — Montaje, sonido y decoración (producción)",
         "20:00 — Apertura y bienvenida (anfitriones)",
         "20:30 — Picoteo y bebidas (catering)",
         "22:00 — Momento central: palabras, sorpresa o actuación (anfitriones)",
         "22:30 — Música y baile (DJ)",
         "02:00 — Cierre y recogida (producción)"),
    ),
}

GENERIC = EventType(
    "evento", r"(?!)", {"events": 90, "banquet": 60, "hotel": 50, "community": 30},
    "Nos encantaría contar contigo en nuestro evento.",
    ("10:00 — Montaje (producción)",
     "12:00 — Recepción de invitados (organización)",
     "12:30 — Acto principal (organización)",
     "14:00 — Comida o cóctel (catering)",
     "16:00 — Actividades (organización)",
     "18:00 — Cierre y recogida (producción)"),
)


@dataclass(frozen=True)
class Need:
    label: str
    words: str                          # regex (sin tildes) que lo identifica en el texto
    tags: dict[str, str]                # tag de OSM → regex del valor que lo confirma


NEEDS: dict[str, Need] = {
    "exterior": Need(
        "jardín o espacio exterior", r"jardin(?:es)?|aire libre|exterior(?:es)?|terrazas?",
        {"outdoor_seating": r"yes|garden|terrace|patio", "garden": "yes", "beer_garden": "yes"}),
    "accesible": Need(
        "accesible en silla de ruedas",
        r"accesibles?|accesibilidad|silla de ruedas|sillas de ruedas|movilidad reducida",
        {"wheelchair": "yes|designated"}),
    "aparcamiento": Need(
        "aparcamiento", r"aparcamiento|parking|aparcar",
        {"parking": r"(?!no).+", "parking:fee": ".+"}),
    "alojamiento": Need(
        "alojamiento", r"alojamiento|alojar(?:se|nos)?|habitaciones|dormir|pernoctar",
        {"tourism": "hotel", "rooms": r"\d+"}),
    "vegetariano": Need(
        "opciones vegetarianas o veganas", r"vegetarian[oa]s?|vegan[oa]s?",
        {"diet:vegetarian": "yes|only", "diet:vegan": "yes|only", "cuisine": ".*(?:vegetarian|vegan).*"}),
    "sin_gluten": Need(
        "opciones sin gluten", r"sin gluten|celiac[oa]s?", {"diet:gluten_free": "yes|only"}),
    "infantil": Need(
        "apto para niños", r"infantil(?:es)?|nin[oa]s|[1-9] anos|1[0-2] anos", {}),
}
# Requisitos que se piden al catering y no al local
CATERING_NEEDS = {"vegetariano", "sin_gluten"}


def event_type(key: str) -> EventType:
    return EVENT_TYPES.get(key, GENERIC)


def find_event_type(text: str) -> str | None:
    """
    Los motivos concretos mandan ("cena de cumpleaños" es un cumpleaños). Entre los
    demás gana el primero mencionado ("evento de empresa con cena" es de empresa).
    """
    text = plain(text)
    found = {
        key: m.start() for key, event in EVENT_TYPES.items()
        if (m := re.search(rf"\b(?:{event.words})\b", text))
    }
    for key in ("familiar", "boda", "cumpleanos", "congreso"):
        if key in found:
            return key
    return min(found, key=found.get) if found else None


def find_needs(text: str) -> list[str]:
    """Requisitos mencionados. "sin jardín" o "no necesitamos parking" no cuentan."""
    text = plain(text)
    negated = r"(?<!\bsin )(?<!\bno necesitamos )(?<!\bno hace falta )(?<!\bno queremos )"
    return [k for k, n in NEEDS.items() if re.search(rf"{negated}\b(?:{n.words})\b", text)]


def meets(need: str, tags: dict) -> bool:
    """True solo si OSM lo confirma. False significa «no consta», no «no lo tiene»."""
    return any(re.fullmatch(rx, tags.get(tag, ""), re.IGNORECASE) for tag, rx in NEEDS[need].tags.items())
