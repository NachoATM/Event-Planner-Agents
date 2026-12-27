"""
Geocoding Service — convierte nombres de ciudad en coordenadas (lat, lon)
usando Nominatim de OpenStreetMap. Sin API key.

Política de uso: incluimos User-Agent descriptivo tal como exige Nominatim.

Las zonas encontradas se guardan en disco: Nominatim pide no repetir consultas.

Fallback: tabla de ciudades españolas comunes. Si la zona no se reconoce se lanza
GeocodingError: nunca se sustituye por otra ciudad sin avisar al usuario.
"""

import logging
import os
import time

import httpx

from services import store

logger = logging.getLogger(__name__)

NOMINATIM_URL = os.getenv("NOMINATIM_URL", "https://nominatim.openstreetmap.org")

# User-Agent requerido por la política de uso de Nominatim
_HEADERS = {"User-Agent": "EventPlannerAgents/1.0 (event-planning-demo)"}

_FRESH_SECONDS = 180 * 86_400  # las ciudades no se mueven, pero OSM corrige errores

# Clases de Nominatim que representan una zona. Descarta calles, paradas, comercios…
# ("París, España" devuelve una calle de Tarragona).
_AREA_CLASSES = {"place", "boundary", "natural"}

# Coordenadas de respaldo para ciudades españolas frecuentes
_FALLBACK: dict[str, tuple[float, float]] = {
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


class GeocodingError(Exception):
    """La zona no se pudo situar. El mensaje está redactado para el usuario."""


def known_cities() -> tuple[str, ...]:
    """Zonas de la tabla local, de la más larga a la más corta."""
    return tuple(sorted(_FALLBACK, key=len, reverse=True))


async def geocode_city(city: str) -> tuple[float, float]:
    """
    Devuelve (lat, lon) para la ciudad indicada.
    Prioridad: copia en disco → Nominatim restringido a España → copia antigua → tabla.
    Lanza GeocodingError si ninguna fuente reconoce la zona.
    """
    city_key = city.lower().strip()

    saved = store.load(f"zona:{city_key}")
    if saved and time.time() - saved[1] < _FRESH_SECONDS:
        return tuple(saved[0])

    service_failed = False
    try:
        async with httpx.AsyncClient(timeout=10.0, headers=_HEADERS) as client:
            resp = await client.get(
                f"{NOMINATIM_URL}/search",
                params={
                    "q": f"{city}, España",
                    "format": "json",
                    "limit": 5,
                    "countrycodes": "es",
                    "addressdetails": 1,
                },
            )
            resp.raise_for_status()
            results = [r for r in resp.json() if r.get("class") in _AREA_CLASSES]
            if results:
                lat, lon = float(results[0]["lat"]), float(results[0]["lon"])
                logger.info("Nominatim: '%s' → (%.4f, %.4f)", city, lat, lon)
                store.save(f"zona:{city_key}", [lat, lon])
                return lat, lon
    except Exception as exc:
        service_failed = True
        logger.warning("Nominatim error para '%s': %s", city, exc)

    if service_failed and saved:
        return tuple(saved[0])

    # Fallback: tabla local, solo con coincidencia exacta
    if city_key in _FALLBACK:
        coords = _FALLBACK[city_key]
        logger.info("Usando coords de fallback para '%s': %s", city, coords)
        return coords

    if service_failed:
        raise GeocodingError(
            f"No se pudo localizar «{city}» porque el servicio de mapas no responde. "
            "Inténtalo de nuevo en unos minutos."
        )
    raise GeocodingError(
        f"No se encontró la zona «{city}» en España. "
        "Revisa el nombre o indica una ciudad cercana en el campo Zona."
    )
