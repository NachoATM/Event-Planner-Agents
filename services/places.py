"""
Places Service — busca locales y restaurantes reales usando la Overpass API
(OpenStreetMap) y los ordena por idoneidad. Sin API key.

GUARDARRAÍL CLAVE: este módulo NUNCA inventa ni alucina lugares.
Solo devuelve elementos que Overpass ha confirmado que existen en OSM,
cada uno con su URL de fuente verificable. Una lista vacía significa que OSM no
tiene resultados; si el servicio falla se lanza PlacesUnavailable. Son casos
distintos y el usuario debe poder diferenciarlos.

Cada zona se consulta una sola vez, con todo lo que cualquier evento puede necesitar,
y se guarda en disco. Los planes siguientes en esa zona no usan la red.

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
from services import store

logger = logging.getLogger(__name__)

# Servidores en orden de preferencia: si uno falla se pregunta al siguiente
OVERPASS_URLS = [url.strip() for url in os.getenv(
    "OVERPASS_URL",
    "https://overpass-api.de/api/interpreter,https://overpass.private.coffee/api/interpreter",
).split(",") if url.strip()]
SEARCH_RADIUS = int(os.getenv("SEARCH_RADIUS_METERS", "10000"))
# Los restaurantes son miles en una ciudad grande: se buscan más cerca del centro
_RESTAURANT_RADIUS = min(3000, SEARCH_RADIUS)

_QUERY_TIMEOUT = 25  # segundos que se conceden al servidor para resolver la consulta

_FRESH_DAYS = 30        # pasado este plazo la copia se renueva en segundo plano
_FRESH_DAYS_EMPTY = 1   # una zona sin nada puede ser un fallo del servidor
_DAY = 86_400

_ROUNDS = 2         # vueltas a la lista de servidores
_RETRY_DELAY = 1.5  # segundos entre vueltas
_BUSY_DELAY = 10    # la espera que pide Overpass cuando está saturado (429 o 504)
_PAUSE = 30         # tras un fallo no se insiste durante este tiempo

_fetching: dict[str, asyncio.Task] = {}  # consultas en marcha, para no duplicarlas
_failed_at: dict[str, float] = {}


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


async def _ask(client: httpx.AsyncClient, url: str, query: str) -> list[dict]:
    resp = await client.post(url, data={"data": query})
    resp.raise_for_status()
    data = resp.json()
    # Overpass responde 200 aunque la query falle a mitad: lo indica en "remark"
    if "error" in data.get("remark", "").lower():
        raise ValueError(data["remark"])
    return data.get("elements", [])


async def _run_query(query: str) -> list[dict]:
    """
    Pregunta a cada servidor hasta que uno responda. Si fallan todos espera y da otra
    vuelta, salvo que ningún fallo sea transitorio. Lanza PlacesUnavailable.
    """
    headers = {
        "Accept": "application/json, */*",
        "User-Agent": "EventPlannerAgents/1.0 (event-planning-demo)",
    }
    timeout = httpx.Timeout(_QUERY_TIMEOUT + 5, connect=5)
    last_exc: Exception | None = None
    async with httpx.AsyncClient(timeout=timeout, headers=headers) as client:
        for round_number in range(1, _ROUNDS + 1):
            delay = None  # None: repetir la misma consulta no ayudaría
            for url in OVERPASS_URLS:
                try:
                    return await _ask(client, url, query)
                except Exception as exc:
                    last_exc = exc
                    logger.warning("Overpass, %s: %s %s", url, type(exc).__name__, exc)
                    status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                    if status in (429, 504):
                        delay = _BUSY_DELAY
                    elif status is None or status >= 500:
                        delay = max(delay or 0, _RETRY_DELAY)
            if delay is None or round_number == _ROUNDS:
                break
            await asyncio.sleep(delay)
    logger.error("Ningún servidor de Overpass disponible: %s", last_exc)
    raise PlacesUnavailable(str(last_exc)) from last_exc


def _zone_query(lat: float, lon: float) -> str:
    """
    Todo lo que puede necesitar cualquier evento en la zona. Sin límite de resultados:
    Overpass devuelve por antigüedad y recortar dejaría fuera a los mejores.
    """
    filters = [(_CATERER_FILTER, SEARCH_RADIUS)] + [
        (f, _RESTAURANT_RADIUS if kind == "restaurant" else SEARCH_RADIUS)
        for kind, (_, kind_filters) in VENUE_KINDS.items() for f in kind_filters
    ]
    # Centro redondeado (≈ 1 km): dos formas de nombrar una ciudad comparten la copia
    selectors = "\n".join(
        f'  nwr["name"]{f}(around:{radius},{lat:.2f},{lon:.2f});' for f, radius in filters)
    return f"[out:json][timeout:{_QUERY_TIMEOUT}];\n(\n{selectors}\n);\nout center tags;"


async def _fetch(query: str) -> list[dict]:
    try:
        elements = [e for e in await _run_query(query) if _best_name(e.get("tags", {}))]
    except PlacesUnavailable:
        _failed_at[query] = time.monotonic()
        raise
    _failed_at.pop(query, None)
    store.save(query, elements)
    logger.info("Overpass: %d lugares guardados", len(elements))
    return elements


def _start_fetch(query: str) -> asyncio.Task:
    """Consulta en marcha para la zona, o una nueva si no la hay."""
    task = _fetching.get(query)
    if task is None:
        task = _fetching[query] = asyncio.create_task(_fetch(query))

        def finished(done: asyncio.Task) -> None:
            _fetching.pop(query, None)
            if not done.cancelled():
                done.exception()  # ya está en el log; quizá nadie espere el resultado
        task.add_done_callback(finished)
    return task


async def _zone(lat: float, lon: float) -> list[dict]:
    """
    Lugares de la zona. Una copia antigua se usa al momento y se renueva en segundo
    plano. Sin copia hay que esperar a Overpass; si quien espera agota su tiempo la
    consulta sigue, y su resultado sirve para el siguiente intento.
    """
    query = _zone_query(lat, lon)
    paused = time.monotonic() - _failed_at.get(query, -math.inf) < _PAUSE
    saved = store.load(query)
    if saved:
        elements, saved_at = saved
        fresh_days = _FRESH_DAYS if elements else _FRESH_DAYS_EMPTY
        if time.time() - saved_at > fresh_days * _DAY and not paused:
            _start_fetch(query)
        return elements
    if paused:
        raise PlacesUnavailable("El servicio acaba de fallar")
    return await asyncio.shield(_start_fetch(query))


def _place(element: dict, lat: float, lon: float, needs: list[str]) -> dict[str, Any]:
    """Datos comunes a locales y restaurantes."""
    tags = element.get("tags", {})
    street = " ".join(filter(None, (tags.get("addr:street"), tags.get("addr:housenumber"))))
    address = ", ".join(filter(None, (street, tags.get("addr:city"))))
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
    scored = []
    for element in await _zone(lat, lon):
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


def _is_nearby_restaurant(element: dict, lat: float, lon: float) -> bool:
    """La zona incluye hoteles, salas y salones de banquetes lejanos o sin contacto."""
    tags = element["tags"]
    distance = _distance_km(lat, lon, *_coords(element, lat, lon))
    return (
        tags.get("amenity") == "restaurant"
        and bool(tags.get("website") or tags.get("phone"))
        and distance <= _RESTAURANT_RADIUS / 1000 + 1  # margen por el centro redondeado
    )


async def search_restaurants(
    lat: float, lon: float, needs: list[str] | None = None, limit: int = 5,
) -> list[dict[str, Any]]:
    """Empresas de catering primero y, después, restaurantes con contacto."""
    needs = [n for n in needs or [] if n in events.CATERING_NEEDS]
    scored = []
    for element in await _zone(lat, lon):
        tags = element["tags"]
        is_caterer = tags.get("craft") == "caterer"
        if not is_caterer and not _is_nearby_restaurant(element, lat, lon):
            continue
        cuisine = tags.get("cuisine", "")
        place = {
            **_place(element, lat, lon, needs),
            "type": "Empresa de catering" if is_caterer else "Restaurante",
            "cuisine": cuisine.replace(";", ", ").replace("_", " "),
        }
        score = (60 if is_caterer else 30) + _kind_score(tags) + _common_score(place)
        scored.append((score, place))
    return _top(scored, limit)
