"""
Geocoding Service — convierte nombres de ciudad en coordenadas (lat, lon)
usando Nominatim de OpenStreetMap. Sin API key.

Política de uso: incluimos User-Agent descriptivo tal como exige Nominatim.

Fallback: tabla de ciudades españolas comunes → siempre devuelve coordenadas
válidas, nunca (0, 0).
"""

import logging
import os
import time
from typing import Tuple

import httpx

logger = logging.getLogger(__name__)

NOMINATIM_URL = os.getenv("NOMINATIM_URL", "https://nominatim.openstreetmap.org")

# User-Agent requerido por la política de uso de Nominatim
_HEADERS = {"User-Agent": "EventPlannerAgents/1.0 (event-planning-demo)"}

# Simple in-memory cache: city_key → (lat, lon, expires_at)
_GEO_CACHE: dict[str, tuple[float, float, float]] = {}
_GEO_CACHE_TTL = 3600  # 1 hour

# Coordenadas de respaldo para ciudades españolas frecuentes
_FALLBACK: dict[str, Tuple[float, float]] = {
    "madrid":    (40.4168, -3.7038),
    "barcelona": (41.3851,  2.1734),
    "valencia":  (39.4699, -0.3763),
    "sevilla":   (37.3891, -5.9845),
    "bilbao":    (43.2630, -2.9350),
    "málaga":    (36.7213, -4.4213),
    "malaga":    (36.7213, -4.4213),
    "zaragoza":  (41.6488, -0.8891),
    "granada":   (37.1773, -3.5986),
    "murcia":    (37.9922, -1.1307),
    "alicante":  (38.3452, -0.4815),
    "palma":     (39.5696,  2.6502),
    "córdoba":   (37.8882, -4.7794),
    "cordoba":   (37.8882, -4.7794),
    "valladolid":(41.6523, -4.7245),
    "san sebastián": (43.3183, -1.9812),
    "san sebastian": (43.3183, -1.9812),
    "donostia":  (43.3183, -1.9812),
    "toledo":    (39.8628, -4.0273),
    "salamanca": (40.9701, -5.6635),
    "burgos":    (42.3439, -3.6969),
    "cádiz":     (36.5275, -6.2887),
    "cadiz":     (36.5275, -6.2887),
    "gijón":     (43.5322, -5.6611),
    "gijon":     (43.5322, -5.6611),
    "oviedo":    (43.3619, -5.8494),
    "santander": (43.4623, -3.8099),
    "a coruña":  (43.3623, -8.4115),
    "coruña":    (43.3623, -8.4115),
    "vigo":      (42.2406, -8.7207),
    "pamplona":  (42.8125, -1.6458),
    "logroño":   (42.4627, -2.4449),
    "logrono":   (42.4627, -2.4449),
    "león":      (42.5987, -5.5671),
    "leon":      (42.5987, -5.5671),
    "ibiza":     (38.9067,  1.4206),
    "menorca":   (39.9496,  4.1104),
    "mallorca":  (39.6953,  3.0176),
    "tenerife":  (28.2916, -16.6291),
    "gran canaria": (27.9202, -15.5474),
    "lanzarote": (29.0469, -13.5890),
    "costa brava": (41.8870, 3.1840),
    "costa del sol": (36.5101, -4.8824),
    "ribadesella": (43.4614, -5.0593),
}


async def geocode_city(city: str) -> Tuple[float, float]:
    """
    Devuelve (lat, lon) para la ciudad indicada.
    Prioridad: cache → Nominatim restringido a España → tabla de fallback → Madrid.
    """
    city_key = city.lower().strip()

    # Cache hit
    cached = _GEO_CACHE.get(city_key)
    if cached and time.monotonic() < cached[2]:
        logger.info("Geocode cache hit para '%s'", city_key)
        return cached[0], cached[1]

    try:
        async with httpx.AsyncClient(timeout=10.0, headers=_HEADERS) as client:
            resp = await client.get(
                f"{NOMINATIM_URL}/search",
                params={
                    "q": f"{city}, España",
                    "format": "json",
                    "limit": 1,
                    "countrycodes": "es",
                    "addressdetails": 1,
                },
            )
            resp.raise_for_status()
            results = resp.json()
            if results:
                lat, lon = float(results[0]["lat"]), float(results[0]["lon"])
                logger.info("Nominatim: '%s' → (%.4f, %.4f)", city, lat, lon)
                _GEO_CACHE[city_key] = (lat, lon, time.monotonic() + _GEO_CACHE_TTL)
                return lat, lon
    except Exception as exc:
        logger.warning("Nominatim error para '%s': %s", city, exc)

    # Fallback 1: tabla local
    if city_key in _FALLBACK:
        coords = _FALLBACK[city_key]
        logger.info("Usando coords de fallback para '%s': %s", city, coords)
        return coords

    # Fallback 2: buscar coincidencia parcial
    for key, coords in _FALLBACK.items():
        if key in city_key or city_key in key:
            logger.info("Coincidencia parcial '%s' → '%s'", city, key)
            return coords

    # Fallback final: Madrid
    logger.warning("Ciudad desconocida '%s', usando Madrid", city)
    return _FALLBACK["madrid"]
