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
_VENUE_TAGS = [
    '"amenity"="events_venue"',
    '"amenity"="community_centre"',
    '"amenity"="conference_centre"',
    '"amenity"="social_centre"',
    '"leisure"="sports_hall"',
    '"building"="civic"',
]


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


async def search_event_venues(lat: float, lon: float, limit: int = 5) -> list[dict[str, Any]]:
    """
    Busca espacios para eventos en OSM cerca de (lat, lon).
    Devuelve lista de dicts con name, type, address, lat, lon, osm_url, source.
    La lista puede estar vacía si OSM no tiene cobertura en esa zona.
    """
    cache_key = f"venues:{round(lat, 2)},{round(lon, 2)}:{SEARCH_RADIUS}"
    cached = _PLACES_CACHE.get(cache_key)
    if cached and time.monotonic() < cached[1]:
        logger.info("Places cache hit (venues) para (%.2f, %.2f)", lat, lon)
        return cached[0]

    # Construimos la query uniendo todos los tipos de local válidos
    tag_selectors = "\n  ".join(
        f"node[{tag}](around:{SEARCH_RADIUS},{lat},{lon});\n"
        f"  way[{tag}](around:{SEARCH_RADIUS},{lat},{lon});\n"
        f"  relation[{tag}](around:{SEARCH_RADIUS},{lat},{lon});"
        for tag in _VENUE_TAGS
    )
    query = (
        f"[out:json][timeout:{_QUERY_TIMEOUT}];\n"
        f"(\n  {tag_selectors}\n);\n"
        f"out center body {limit * 6};"
    )

    elements = await _run_query(query)
    venues: list[dict] = []
    seen: set[str] = set()

    for el in elements:
        tags = el.get("tags", {})
        name = _best_name(tags)
        if not name or name in seen:
            continue
        seen.add(name)

        address_parts = filter(None, [
            tags.get("addr:street", ""),
            tags.get("addr:housenumber", ""),
            tags.get("addr:city", ""),
        ])
        item_lat, item_lon = _coords(el, lat, lon)
        venues.append({
            "name": name,
            "type": tags.get("amenity") or tags.get("leisure") or tags.get("building", "espacio"),
            "address": " ".join(address_parts).strip() or "Dirección no disponible",
            "capacity": tags.get("capacity", "N/D"),
            "phone": tags.get("phone", ""),
            "website": tags.get("website", ""),
            "lat": item_lat,
            "lon": item_lon,
            "osm_url": _osm_url(el),
            "source": "OpenStreetMap / Overpass API",  # Atribución obligatoria
        })
        if len(venues) >= limit:
            break

    _PLACES_CACHE[cache_key] = (venues, time.monotonic() + _PLACES_CACHE_TTL)
    logger.info("search_event_venues: %d resultado(s) en radio %dm", len(venues), SEARCH_RADIUS)
    return venues


async def search_restaurants(lat: float, lon: float, limit: int = 5) -> list[dict[str, Any]]:
    """
    Busca restaurantes y salones de banquetes en OSM cerca de (lat, lon).
    """
    cache_key = f"restaurants:{round(lat, 2)},{round(lon, 2)}:{SEARCH_RADIUS}"
    cached = _PLACES_CACHE.get(cache_key)
    if cached and time.monotonic() < cached[1]:
        logger.info("Places cache hit (restaurants) para (%.2f, %.2f)", lat, lon)
        return cached[0]

    query = (
        f"[out:json][timeout:{_QUERY_TIMEOUT}];\n"
        f"(\n"
        f'  node["amenity"="restaurant"](around:{SEARCH_RADIUS},{lat},{lon});\n'
        f'  way["amenity"="restaurant"](around:{SEARCH_RADIUS},{lat},{lon});\n'
        f'  relation["amenity"="restaurant"](around:{SEARCH_RADIUS},{lat},{lon});\n'
        f'  node["amenity"="banquet_hall"](around:{SEARCH_RADIUS},{lat},{lon});\n'
        f'  way["amenity"="banquet_hall"](around:{SEARCH_RADIUS},{lat},{lon});\n'
        f'  relation["amenity"="banquet_hall"](around:{SEARCH_RADIUS},{lat},{lon});\n'
        f'  node["amenity"="catering"](around:{SEARCH_RADIUS},{lat},{lon});\n'
        f'  way["amenity"="catering"](around:{SEARCH_RADIUS},{lat},{lon});\n'
        f'  relation["amenity"="catering"](around:{SEARCH_RADIUS},{lat},{lon});\n'
        f");\n"
        f"out center body {limit * 6};"
    )

    elements = await _run_query(query)
    restaurants: list[dict] = []
    seen: set[str] = set()

    for el in elements:
        tags = el.get("tags", {})
        name = _best_name(tags)
        if not name or name in seen:
            continue
        seen.add(name)

        address_parts = filter(None, [
            tags.get("addr:street", ""),
            tags.get("addr:housenumber", ""),
        ])
        item_lat, item_lon = _coords(el, lat, lon)
        restaurants.append({
            "name": name,
            "cuisine": tags.get("cuisine", "variada").replace(";", ", "),
            "address": " ".join(address_parts).strip() or "Dirección no disponible",
            "phone": tags.get("phone", ""),
            "website": tags.get("website", ""),
            "lat": item_lat,
            "lon": item_lon,
            "osm_url": _osm_url(el),
            "source": "OpenStreetMap / Overpass API",
        })
        if len(restaurants) >= limit:
            break

    _PLACES_CACHE[cache_key] = (restaurants, time.monotonic() + _PLACES_CACHE_TTL)
    logger.info("search_restaurants: %d resultado(s)", len(restaurants))
    return restaurants
