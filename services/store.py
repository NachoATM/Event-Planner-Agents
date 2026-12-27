"""
Copia en disco de los datos públicos de los mapas (zonas y locales).

Evita repetir consultas a servidores gratuitos y compartidos, y permite seguir
trabajando cuando no responden. Aquí no se guarda nada de los clientes ni de los planes.
"""

import hashlib
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DATA_DIR = Path(__file__).parent.parent / "data"


def _path(key: str) -> Path:
    return DATA_DIR / f"{hashlib.sha256(key.encode()).hexdigest()[:24]}.json"


def load(key: str) -> tuple[Any, float] | None:
    """(valor, fecha en que se guardó) o None si no hay copia legible."""
    try:
        saved = json.loads(_path(key).read_text(encoding="utf-8"))
        return saved["value"], float(saved["saved_at"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("Copia ilegible, se descarta: %s", exc)
        return None


def save(key: str, value: Any) -> None:
    """Sin copia la aplicación funciona igual, así que un disco lleno no es un error."""
    temporary = None
    try:
        DATA_DIR.mkdir(exist_ok=True)
        # Se escribe aparte y se renombra: nunca queda un fichero a medias
        with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=DATA_DIR, suffix=".tmp", delete=False) as file:
            temporary = file.name
            json.dump({"key": key, "saved_at": time.time(), "value": value}, file, ensure_ascii=False)
        os.replace(temporary, _path(key))
    except OSError as exc:
        logger.warning("No se pudo guardar la copia: %s", exc)
        if temporary:
            Path(temporary).unlink(missing_ok=True)
