"""
Places Service — busca locales y restaurantes reales usando la Overpass API
(OpenStreetMap). Sin API key.

GUARDARRAÍL CLAVE: este módulo NUNCA inventa ni alucina lugares.
Solo devuelve elementos que Overpass ha confirmado que existen en OSM,
cada uno con su URL de fuente verificable. Una lista vacía significa que OSM no
tiene resultados; si el servicio falla se lanza PlacesUnavailable. Son casos
distintos y el usuario debe poder diferenciarlos.
"""

import asyncio
import logging
import os
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

OVERPASS_URL = os.getenv("OVERPASS_URL", "https://overpass-api.de/api/interpreter")
SEARCH_RADIUS = int(os.getenv("SEARCH_RADIUS_METERS", "10000"))

# Timeout del servidor Overpass (segundos) — evita que la query cuelgue
_QUERY_TIMEOUT = 25

# In-memory cache: cache_key → (results, expires_at)
_PLACES_CACHE: dict[str, tuple[list, float]] = {}
_PLACES_CACHE_TTL = 1800  # 30 minutes
_OVERPASS_MAX_RETRIES = 2
_RETRY_DELAY = 1.5  # segundos entre intentos


class PlacesUnavailable(Exception):
    """Overpass no respondió correctamente (no equivale a «sin resultados»)."""


# Tags OSM considerados espacios válidos para eventos
_VENUE_TAGS = (
    '"amenity"="events_venue"',
    '"amenity"="community_centre"',
    '"amenity"="conference_centre"',
    '"amenity"="social_centre"',
    '"leisure"="sports_hall"',
    '"building"="civic"',
)
_RESTAURANT_TAGS = (
    '"amenity"="restaurant"',
    '"amenity"="banquet_hall"',
    '"amenity"="catering"',
)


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
            if isinstance(exc, httpx.HTTPStatusError):
                status = exc.response.status_code
                if status != 429 and status < 500:
                    break  # Error permanente: repetir la misma query no ayuda
            if attempt < _OVERPASS_MAX_RETRIES:
                await asyncio.sleep(_RETRY_DELAY)
    logger.error("Overpass no disponible: %s", last_exc)
    raise PlacesUnavailable(str(last_exc)) from last_exc


async def _search(tags: tuple[str, ...], lat: float, lon: float, limit: int) -> list[dict]:
    """
    Busca elementos con nombre que tengan alguno de los tags cerca de (lat, lon).
    Devuelve los elementos OSM sin duplicados por nombre, como mucho `limit`.
    Los fallos del servicio no se guardan en caché.
    """
    cache_key = f"{tags[0]}:{round(lat, 2)},{round(lon, 2)}:{SEARCH_RADIUS}:{limit}"
    cached = _PLACES_CACHE.get(cache_key)
    if cached and time.monotonic() < cached[1]:
        logger.info("Places cache hit: %s", cache_key)
        return cached[0]

    selectors = "\n".join(f"  nwr[{tag}](around:{SEARCH_RADIUS},{lat},{lon});" for tag in tags)
    query = (
        f"[out:json][timeout:{_QUERY_TIMEOUT}];\n"
        f"(\n{selectors}\n);\n"
        f"out center body {limit * 6};"
    )
    by_name: dict[str, dict] = {}
    for element in await _run_query(query):
        name = _best_name(element.get("tags", {}))
        if name:
            by_name.setdefault(name, element)

    results = list(by_name.values())[:limit]
    _PLACES_CACHE[cache_key] = (results, time.monotonic() + _PLACES_CACHE_TTL)
    logger.info("Overpass %s: %d resultado(s) en radio %dm", tags[0], len(results), SEARCH_RADIUS)
    return results


def _place(element: dict, lat: float, lon: float) -> dict[str, Any]:
    """Datos comunes a locales y restaurantes."""
    tags = element.get("tags", {})
    address = " ".join(filter(None, (
        tags.get("addr:street"), tags.get("addr:housenumber"), tags.get("addr:city"))))
    item_lat, item_lon = _coords(element, lat, lon)
    return {
        "name": _best_name(tags),
        "address": address or "Dirección no disponible",
        "phone": tags.get("phone", ""),
        "website": tags.get("website", ""),
        "lat": item_lat,
        "lon": item_lon,
        "osm_url": _osm_url(element),
        "source": "OpenStreetMap / Overpass API",  # Atribución obligatoria
    }


async def search_event_venues(lat: float, lon: float, limit: int = 5) -> list[dict[str, Any]]:
    """Espacios para eventos cerca de (lat, lon). Vacía si OSM no tiene ninguno."""
    venues = []
    for element in await _search(_VENUE_TAGS, lat, lon, limit):
        tags = element["tags"]
        venues.append({
            **_place(element, lat, lon),
            "type": tags.get("amenity") or tags.get("leisure") or tags.get("building", "espacio"),
            "capacity": tags.get("capacity", "N/D"),
        })
    return venues


async def search_restaurants(lat: float, lon: float, limit: int = 5) -> list[dict[str, Any]]:
    """Restaurantes y salones de banquetes cerca de (lat, lon)."""
    return [
        {**_place(element, lat, lon),
         "cuisine": element["tags"].get("cuisine", "variada").replace(";", ", ")}
        for element in await _search(_RESTAURANT_TAGS, lat, lon, limit)
    ]
