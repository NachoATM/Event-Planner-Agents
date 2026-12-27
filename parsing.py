"""
Parser de brief — convierte texto libre en un EventBrief estructurado.

Lo que está escrito literalmente se extrae con reglas y tiene prioridad. El LLM
completa lo que las reglas no entienden, y sus ciudades y fechas solo se aceptan
si aparecen en el texto. Lo que nadie encuentra se marca como supuesto.
"""

import calendar
import json
import logging
import math
import re
from datetime import date
from typing import Any

import events
from agents import UNKNOWN_DATE, EventBrief
from services import geocoding, llm

logger = logging.getLogger(__name__)

_MONTHS = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)
# Palabras que siguen a "en" con mayúscula sin ser un lugar
_NOT_PLACES = {*_MONTHS, "navidad", "nochevieja", "semana", "primavera", "verano", "otoño", "invierno"}

_NUMBER = r"(?:\d{1,3}(?:[.,]\d{3})+|\d+)"
_AMOUNT = rf"{_NUMBER}(?:[.,]\d{{1,2}})?(?:\s*(?:k|mil)(?![a-z]))?"

# Indicios de que el texto menciona alguna cantidad, en cifras o en letras
_QUANTITY = re.compile(
    r"\d|\b(?:diez|doce|quince|veint\w*|treinta|cuarenta|cincuenta|sesenta|setenta|ochenta|"
    r"noventa|cien\w*|\w+cient[oa]s|quinient[oa]s|mil|docenas?|decenas?|centenar\w*)\b", re.IGNORECASE)

# Estilo canónico → formas en que puede aparecer (sin tildes)
_STYLES = {
    "rústico": r"rustic[oa]", "elegante": r"elegante|de gala", "formal": r"formal",
    "moderno": r"modern[oa]|contemporane[oa]", "casual": r"casual|informal|desenfadad[oa]",
    "boho": r"boho", "bohemio": r"bohemi[oa]", "industrial": r"industrial",
    "vintage": r"vintage", "minimalista": r"minimalista", "tropical": r"tropical",
    "campestre": r"campestre",
}

# Valores usados cuando el texto no indica el dato. La UI los muestra como supuestos.
_DEFAULTS: dict[str, Any] = {"guests": 50, "budget": 10_000.0, "style": "moderno", "event_type": ""}


class BriefError(Exception):
    """Un dato impide planificar. El mensaje está redactado para el usuario."""

    def __init__(self, message: str, field: str):
        super().__init__(message)
        self.field = field


# ---------------------------------------------------------------------------
# Extracción por reglas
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


def _clean_city(value: str) -> str:
    city = re.sub(r"\s+", " ", value).strip(" ,.;")
    return re.sub(r"[\s,]+España$", "", city, flags=re.IGNORECASE).strip(" ,.;")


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
        if city.split()[0].lower() not in _NOT_PLACES:
            return city

    for known in geocoding.known_cities():
        m = re.search(rf"(?<!\w){re.escape(known)}(?!\w)", text, re.IGNORECASE)
        if m:
            return m.group(0)
    return ""


def _find_guests(text: str) -> int | None:
    m = re.search(
        rf"(?<![\d.,])({_NUMBER})\s*"
        r"(?:personas?|invitad[oa]s?|asistentes?|comensales|adultos|amig[oa]s|pax)\b",
        text, re.IGNORECASE,
    ) or re.search(
        rf"(?<![\d.,])({_NUMBER})\s*niñ[oa]s\b", text, re.IGNORECASE
    ) or re.search(
        # "para 80", pero no "para 2027", "para 15.000 €" ni "para 3 días"
        rf"\bpara\s+(?:un[oa]s\s+)?(?!20\d\d\b)({_NUMBER})(?![\d.,]*\d)"
        rf"(?!\s*(?:€|euros?|k\b|mil\b|/|horas?|d[ií]as?|noches?|años?|(?:de\s+)?(?:{'|'.join(_MONTHS)})))",
        text, re.IGNORECASE,
    )
    return int(_to_number(m.group(1))) if m else None


def _find_budget(text: str) -> float | None:
    """
    Presupuesto total. Si hay varios importes prefiere el que sigue a
    "presupuesto" y, si no, el mayor. Ignora los precios por persona.
    """
    amounts: list[tuple[bool, float]] = []
    for m in re.finditer(
        rf"(?<![\d.,])(?:€\s*{_AMOUNT}|{_AMOUNT}\s*(?:€|euros?\b|eur\b))", text, re.IGNORECASE
    ):
        if re.match(r"\s*(?:por|/|cada|el|al)\s*(?:persona|cubierto|invitado|comensal|cabeza)",
                    text[m.end():], re.IGNORECASE):
            continue
        labelled = re.search(r"presupuesto[^\d]{0,30}$", text[:m.start()], re.IGNORECASE)
        amounts.append((bool(labelled), _to_number(m.group(0))))
    if amounts:
        return max(amounts)[1]

    # "presupuesto de 15000", sin moneda. Exige 100 o más para no tomar un día del mes
    m = re.search(
        rf"presupuesto\D{{0,30}}?({_AMOUNT})(?![\d.,]*\d)(?!\s*(?:personas|invitad|asistentes))",
        text, re.IGNORECASE,
    )
    number = _to_number(m.group(1)) if m else None
    return number if number and number >= 100 else None


def _find_style(text: str) -> str | None:
    """Primer estilo mencionado, con palabra completa: "informal" no es "formal"."""
    plain = events.plain(text)
    found = [
        (m.start(), style) for style, forms in _STYLES.items()
        if (m := re.search(rf"\b(?:{forms})(?:s|es)?\b", plain))
    ]
    return min(found)[1] if found else None


def _period_end(day: int | None, month: int, year: int) -> date:
    """Último día de la fecha indicada (fin de mes si no hay día)."""
    return date(year, month, day or calendar.monthrange(year, month)[1])


def _date_text(day: int | None, month: int, year: int) -> str:
    """Valida la fecha y la escribe en español. Lanza BriefError si no sirve."""
    text = f"{f'{day} de ' if day else ''}{_MONTHS[month - 1]} de {year}"
    try:
        past = _period_end(day, month, year) < date.today()
    except ValueError:
        raise BriefError(f"La fecha «{text}» no existe. Corrígela para continuar.", "date") from None
    if past:
        raise BriefError(f"La fecha del evento ({text}) ya ha pasado. Indica una fecha futura.", "date")
    return text


def _find_date(text: str) -> str | None:
    m = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b", text)
    if m and 1 <= int(m.group(2)) <= 12:
        return _date_text(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    m = re.search(
        rf"\b(?:(\d{{1,2}})\s+(?:de\s+)?)?({'|'.join(_MONTHS)})\b(?:\s+(?:del?\s+)?(\d{{4}}))?",
        text, re.IGNORECASE,
    )
    if not m:
        return None
    day = int(m.group(1)) if m.group(1) else None
    month = _MONTHS.index(m.group(2).lower()) + 1
    if m.group(3):
        return _date_text(day, month, int(m.group(3)))
    # Sin año: la próxima vez que llegue esa fecha
    today = date.today()
    this_year_passed = (month, day or 31) < (today.month, today.day)
    return _date_text(day, month, today.year + this_year_passed)


def normalize_date(text: str) -> str:
    """Fecha escrita por el usuario al editar: "2027-09-20", "20/09/2027", "mayo", "Navidad"…"""
    text = text.strip()
    if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text):
        text = f"{m.group(3)}/{m.group(2)}/{m.group(1)}"
    return _find_date(text) or text or UNKNOWN_DATE


# ---------------------------------------------------------------------------
# Extracción con LLM
# ---------------------------------------------------------------------------

async def _llm_parse(text: str, timeout: float) -> dict:
    """Extrae campos del brief usando el LLM. Devuelve {} si no hay respuesta útil."""
    prompt = (
        'Extrae del siguiente texto de evento los campos en JSON estricto:\n'
        '{"city": "<ciudad>", "guests": <entero>, "budget": <decimal>, '
        '"date": "<fecha o periodo>", "style": "<estilo>", '
        f'"event_type": "<uno de: {", ".join(events.EVENT_TYPES)}>"}}\n'
        'Usa null en los campos que el texto no indique.\n'
        f'Texto: "{text}"\n'
        'Responde SOLO con el JSON, sin texto adicional ni bloques de código.'
    )
    response = await llm.generate(
        prompt, system="Eres un extractor de datos estructurados.", timeout=timeout, as_json=True)
    try:
        data = json.loads(response[response.find("{"):response.rfind("}") + 1])
    except json.JSONDecodeError:
        if response:
            logger.warning("JSON del LLM inválido: %s", response[:200])
        return {}
    return _clean_llm_data(data, text)


def _clean_llm_data(data: dict, text: str) -> dict:
    """Descarta lo que el LLM devuelva con un tipo inservible o se haya inventado."""
    clean: dict[str, Any] = {}
    for key in ("guests", "budget"):
        number = _to_number(data.get(key))
        # 0 suele significar «no lo sé»; sin cantidades en el texto, el número es inventado
        if number and number >= 1 and _QUANTITY.search(text):
            clean[key] = number
    for key in ("city", "date", "style"):
        value = data.get(key)
        # "<ciudad>" es la plantilla del prompt devuelta sin rellenar
        if isinstance(value, str) and value.strip() and "<" not in value:
            clean[key] = _clean_city(value) if key == "city" else value.strip()
    if data.get("event_type") in list(events.EVENT_TYPES):
        clean["event_type"] = data["event_type"]
    for key in ("city", "date"):
        if key in clean and events.plain(clean[key]) not in events.plain(text):
            logger.warning("Se descarta %s=%r del LLM: no está en el texto", key, clean[key])
            del clean[key]
    return clean


# ---------------------------------------------------------------------------
# Punto de entrada
# ---------------------------------------------------------------------------

async def parse_brief(
    raw_text: str,
    *,
    city_override: str | None = None,
    date_override: date | None = None,
    llm_timeout: float = 30.0,
) -> EventBrief:
    """
    Convierte texto libre en EventBrief. Lo indicado en el formulario manda sobre
    el texto. Los datos que faltan se rellenan y se anotan en `assumed`, salvo la
    ciudad, que queda vacía para que el orquestador la pida.
    Lanza BriefError si la fecha no existe o ya ha pasado.
    """
    if date_override:
        event_date = _date_text(date_override.day, date_override.month, date_override.year)
    else:
        event_date = _find_date(raw_text)

    llm_data = await _llm_parse(raw_text, llm_timeout)
    found = {
        "event_type": events.find_event_type(raw_text),
        "guests": _find_guests(raw_text),
        "budget": _find_budget(raw_text),
        "style": _find_style(raw_text),
    }
    values = {k: v if v is not None else llm_data.get(k) for k, v in found.items()}
    assumed = [k for k, v in values.items() if v is None]
    values.update({k: _DEFAULTS[k] for k in assumed})

    brief = EventBrief(
        city=_clean_city(city_override or llm_data.get("city") or _find_city(raw_text)),
        guests=max(1, int(values["guests"])),
        budget=float(values["budget"]),
        date=event_date or llm_data.get("date") or UNKNOWN_DATE,
        style=values["style"],
        event_type=values["event_type"],
        needs=events.find_needs(raw_text),
        raw_text=raw_text,
        llm_used=bool(llm_data),
        assumed=assumed,
    )
    # Sin raw_text: puede contener datos personales y no hacen falta en el log
    logger.info("Brief: %s", {k: v for k, v in vars(brief).items() if k != "raw_text"})
    return brief
