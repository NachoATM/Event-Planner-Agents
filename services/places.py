"""
Places Service — busca locales y restaurantes reales usando la Overpass API
(OpenStreetMap) y los ordena por idoneidad. Sin API key.

GUARDARRAÍL CLAVE: este módulo NUNCA inventa ni alucina lugares.
Solo devuelve elementos que Overpass ha confirmado que existen en OSM,
cada uno con su URL de fuente verificable. Una lista vacía significa que OSM no
tiene resultados; si el servicio falla se lanza PlacesUnavailable. Son casos
distintos y el usuario debe poder diferenciarlos.

La puntuación es una suma de reglas, sin IA: clase de lugar según el tipo de
evento, nombre, requisitos confirmados, datos de contacto y distancia.
"""

import asyncio
import logging
import math
import os
import re
import time
from typing import Any

import httpx

import events

logger = logging.getLogger(__name__)

OVERPASS_URL = os.getenv("OVERPASS_URL", "https://overpass-api.de/api/interpreter")
SEARCH_RADIUS = int(os.getenv("SEARCH_RADIUS_METERS", "10000"))
# Los restaurantes son miles en una ciudad grande: se buscan más cerca del centro
_RESTAURANT_RADIUS = min(3000, SEARCH_RADIUS)

# Timeout del servidor Overpass (segundos) — evita que la query cuelgue
_QUERY_TIMEOUT = 25

# In-memory cache: query → (elementos, expires_at)
_PLACES_CACHE: dict[str, tuple[list, float]] = {}
_PLACES_CACHE_TTL = 1800  # 30 minutes
_OVERPASS_MAX_RETRIES = 2
_RETRY_DELAY = 1.5  # segundos entre intentos
_BUSY_DELAY = 10  # la espera que pide Overpass cuando está saturado (429 o 504)


class PlacesUnavailable(Exception):
    """Overpass no respondió correctamente (no equivale a «sin resultados»)."""


_BANQUET_NAME = "salones|banquete|celebraciones|eventos"

# Clase de lugar → (nombre visible, filtros de Overpass).
# No se usan "building=civic" (incluye comisarías y tanatorios) ni palacios y
# castillos (casi todos son monumentos, embajadas o ministerios).
VENUE_KINDS: dict[str, tuple[str, tuple[str, ...]]] = {
    "events": ("Espacio para eventos", ('["amenity"="events_venue"]',)),
    "conference": ("Centro de congresos", ('["amenity"="conference_centre"]',)),
    "banquet": ("Salón de celebraciones", (f'["amenity"="restaurant"]["name"~"{_BANQUET_NAME}",i]',)),
    "hotel": ("Hotel", ('["tourism"="hotel"]["website"]', '["tourism"="hotel"]["contact:website"]')),
    "arts": ("Centro cultural", ('["amenity"="arts_centre"]',)),
    "community": ("Centro comunitario", ('["amenity"~"^(community_centre|social_centre)$"]',)),
    "restaurant": (
        "Restaurante", ('["amenity"="restaurant"]["website"]', '["amenity"="restaurant"]["phone"]')),
}
_CATERER_FILTER = '["craft"="caterer"]'

# Nombres que delatan para qué sirve el lugar (sin tildes)
_TALKS_NAME = re.compile(r"salon de actos|conferencia|paraninfo|auditori|congres")
_KIDS_NAME = re.compile(r"infantil|balloon|globo|circus|\bbolas\b|\bkids?\b|peque|ludoteca")
_UNSUITABLE_NAME = re.compile(
    r"tanatori|funerari|mayores|\bmajors\b|jubilad|pensionist|vecin|colegio oficial|"
    r"\bhostal|\bpension\b|\balbergue|\bhostel")
_FAST_FOOD = re.compile(
    r"burger|pizza|kebab|sandwich|fast_food|chicken|ice_cream|crepe|hot_dog|cake|coffee|salad")
_LOCAL_CUISINE = re.compile(r"regional|spanish|mediterranean|local|tapas|seafood|international")


def _osm_url(element: dict) -> str:
    """Genera la URL pública de OSM para el elemento dado (fuente trazable)."""
    etype = element.get("type", "node")
    eid = element.get("id", 0)
    return f"https://www.openstreetmap.org/{etype}/{eid}"


def _best_name(tags: dict) -> str:
    return tags.get("name") or tags.get("name:es") or tags.get("brand") or ""


def _coords(element: dict, fallback_lat: float, fallback_lon: float) -> tuple[float, float]:
    center = element.get("center", {})
    return (
        element.get("lat") or center.get("lat") or fallback_lat,
        element.get("lon") or center.get("lon") or fallback_lon,
    )


def _website(tags: dict) -> str:
    """Web del lugar. Solo http(s): el valor lo puede editar cualquiera en OSM."""
    url = (tags.get("website") or tags.get("contact:website") or "").strip()
    return url if re.match(r"https?://", url, re.IGNORECASE) else ""


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distancia en línea recta, suficiente para comparar dentro de una ciudad."""
    dx = math.radians(lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    return 6371 * math.hypot(dx, math.radians(lat2 - lat1))


async def _run_query(query: str) -> list[dict]:
    """Ejecuta una query Overpass QL y devuelve los elementos.
    Reintenta ante fallos transitorios (red, 429 y 5xx) y lanza PlacesUnavailable
    si no hay respuesta válida.
    """
    req_headers = {
        "Accept": "application/json, */*",
        "User-Agent": "EventPlannerAgents/1.0 (event-planning-demo)",
    }
    last_exc: Exception | None = None
    for attempt in range(1, _OVERPASS_MAX_RETRIES + 1):
        try:
            async with httpx.AsyncClient(timeout=35.0) as client:
                resp = await client.post(
                    OVERPASS_URL,
                    data={"data": query},
                    headers=req_headers,
                )
                resp.raise_for_status()
                data = resp.json()
                # Overpass responde 200 aunque la query falle a mitad: lo indica en "remark"
                if "error" in data.get("remark", "").lower():
                    raise ValueError(data["remark"])
                return data.get("elements", [])
        except Exception as exc:
            last_exc = exc
            logger.warning("Overpass intento %d/%d fallido: %s", attempt, _OVERPASS_MAX_RETRIES, exc)
            delay = _RETRY_DELAY
            if isinstance(exc, httpx.HTTPStatusError):
                status = exc.response.status_code
                if status != 429 and status < 500:
                    break  # Error permanente: repetir la misma query no ayuda
                if status in (429, 504):
                    delay = _BUSY_DELAY
            if attempt < _OVERPASS_MAX_RETRIES:
                await asyncio.sleep(delay)
    logger.error("Overpass no disponible: %s", last_exc)
    raise PlacesUnavailable(str(last_exc)) from last_exc


async def _search(filters: list[tuple[str, int]], lat: float, lon: float) -> list[dict]:
    """
    Todos los elementos con nombre que cumplan algún (filtro, radio en metros).
    Sin límite: Overpass devuelve por antigüedad, así que recortar aquí dejaría
    fuera a los mejores. Los fallos del servicio no se guardan en caché.
    """
    selectors = "\n".join(f'  nwr["name"]{f}(around:{radius},{lat},{lon});' for f, radius in filters)
    query = f"[out:json][timeout:{_QUERY_TIMEOUT}];\n(\n{selectors}\n);\nout center tags;"
    cached = _PLACES_CACHE.get(query)
    if cached and time.monotonic() < cached[1]:
        logger.info("Places cache hit (%.2f, %.2f)", lat, lon)
        return cached[0]

    elements = [e for e in await _run_query(query) if _best_name(e.get("tags", {}))]
    _PLACES_CACHE[query] = (elements, time.monotonic() + _PLACES_CACHE_TTL)
    logger.info("Overpass: %d candidato(s)", len(elements))
    return elements


def _place(element: dict, lat: float, lon: float, needs: list[str]) -> dict[str, Any]:
    """Datos comunes a locales y restaurantes."""
    tags = element.get("tags", {})
    address = " ".join(filter(None, (
        tags.get("addr:street"), tags.get("addr:housenumber"), tags.get("addr:city"))))
    item_lat, item_lon = _coords(element, lat, lon)
    return {
        "name": _best_name(tags),
        "address": address,
        "phone": tags.get("phone") or tags.get("contact:phone") or "",
        "website": _website(tags),
        "lat": item_lat,
        "lon": item_lon,
        "distance_km": round(_distance_km(lat, lon, item_lat, item_lon), 1),
        "needs_met": [
            n for n in needs
            if events.meets(n, tags)
            or n == "infantil" and _KIDS_NAME.search(events.plain(_best_name(tags)))
        ],
        "osm_url": _osm_url(element),
        "source": "OpenStreetMap / Overpass API",  # Atribución obligatoria
    }


def _common_score(place: dict) -> float:
    """Requisitos confirmados, contacto directo y cercanía."""
    return (
        20 * len(place["needs_met"])
        + (8 if place["website"] else 0)
        + (4 if place["phone"] else 0)
        - min(15, 1.5 * place["distance_km"])
    )


def _kind_score(tags: dict) -> int:
    """Ajuste propio de hoteles (categoría) y restaurantes (cocina)."""
    if tags.get("tourism") == "hotel":
        stars = tags.get("stars", "")[:1]
        return 10 if stars in ("4", "5") else -15 if stars in ("1", "2") else 0
    cuisine = tags.get("cuisine", "")
    if _FAST_FOOD.search(cuisine):
        return -60
    return 10 if _LOCAL_CUISINE.search(cuisine) else 0


def _venue_kind(tags: dict, wanted: dict[str, int]) -> str | None:
    amenity = tags.get("amenity")
    if amenity == "restaurant":
        is_banquet = re.search(_BANQUET_NAME, events.plain(tags.get("name", "")))
        kind = "banquet" if is_banquet and "banquet" in wanted else "restaurant"
    else:
        kind = {
            "events_venue": "events", "conference_centre": "conference", "arts_centre": "arts",
            "community_centre": "community", "social_centre": "community",
        }.get(amenity) or ("hotel" if tags.get("tourism") == "hotel" else None)
    return kind if kind in wanted else None


def _name_score(name: str, event_key: str, needs: list[str]) -> int:
    """Ajuste por lo que el nombre revela: un parque de bolas no es para una boda."""
    name = events.plain(name)
    if _UNSUITABLE_NAME.search(name):
        return -100
    score = 0
    if _KIDS_NAME.search(name):
        score += 10 if "infantil" in needs else -100
    if _TALKS_NAME.search(name):
        score += 10 if events.event_type(event_key).formal else -100
    return score


def _top(scored: list[tuple[float, dict]], limit: int) -> list[dict]:
    """Los mejores con puntuación positiva, sin repetir nombre."""
    best: dict[str, dict] = {}
    for score, place in sorted(scored, key=lambda item: -item[0]):
        if score > 0:
            best.setdefault(events.plain(place["name"]), place)
    return list(best.values())[:limit]


async def search_event_venues(
    lat: float, lon: float, event_key: str = "", needs: list[str] | None = None, limit: int = 5,
) -> list[dict[str, Any]]:
    """Locales adecuados para el tipo de evento, del más al menos idóneo."""
    needs = needs or []
    wanted = events.event_type(event_key).venues
    filters = [
        (f, _RESTAURANT_RADIUS if kind == "restaurant" else SEARCH_RADIUS)
        for kind in wanted for f in VENUE_KINDS[kind][1]
    ]
    scored = []
    for element in await _search(filters, lat, lon):
        tags = element["tags"]
        kind = _venue_kind(tags, wanted)
        if not kind:
            continue
        venue = {
            **_place(element, lat, lon, needs),
            "kind": kind,
            "type": VENUE_KINDS[kind][0],
            "fit": wanted[kind],
            "capacity": tags.get("capacity", "N/D"),
        }
        score = (
            wanted[kind] + _kind_score(tags)
            + _name_score(venue["name"], event_key, needs) + _common_score(venue)
        )
        scored.append((score, venue))
    return _top(scored, limit)


async def search_restaurants(
    lat: float, lon: float, needs: list[str] | None = None, limit: int = 5,
) -> list[dict[str, Any]]:
    """Empresas de catering primero y, después, restaurantes con contacto."""
    needs = [n for n in needs or [] if n in events.CATERING_NEEDS]
    filters = [(_CATERER_FILTER, SEARCH_RADIUS)] + [
        (f, _RESTAURANT_RADIUS) for f in VENUE_KINDS["restaurant"][1]]
    scored = []
    for element in await _search(filters, lat, lon):
        tags = element["tags"]
        is_caterer = tags.get("craft") == "caterer"
        cuisine = tags.get("cuisine", "")
        place = {
            **_place(element, lat, lon, needs),
            "type": "Empresa de catering" if is_caterer else "Restaurante",
            "cuisine": cuisine.replace(";", ", ").replace("_", " "),
        }
        score = (60 if is_caterer else 30) + _kind_score(tags) + _common_score(place)
        scored.append((score, place))
    return _top(scored, limit)
