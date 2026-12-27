"""
LLM Service — cliente asíncrono para Ollama (inferencia local).

Guardarraíl de disponibilidad: si Ollama no responde, generate() devuelve ""
y cada llamador aplica su propio fallback (regex / plantilla). Así el sistema
nunca se cae aunque el modelo local no esté arrancado.

Variables de entorno relevantes:
  OLLAMA_HOST   — URL base de Ollama  (default: http://localhost:11434)
  OLLAMA_MODEL  — modelo a usar       (default: llama3.2)
"""

import logging
import os

import httpx

logger = logging.getLogger(__name__)

OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2")


async def generate(
    prompt: str, system: str = "", timeout: float = 90.0, as_json: bool = False
) -> str:
    """
    Envía un prompt a Ollama y devuelve el texto generado.
    Con as_json pide salida JSON y temperatura 0 (extracción, no redacción).
    Devuelve "" si Ollama no está disponible — los llamadores deben manejar esto.
    """
    payload = {
        "model": OLLAMA_MODEL,
        "prompt": prompt,
        "system": system,
        "stream": False,
        "options": {
            "temperature": 0 if as_json else 0.7,
            "num_predict": 600,
            "top_p": 0.9,
        },
    }
    if as_json:
        payload["format"] = "json"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(f"{OLLAMA_HOST}/api/generate", json=payload)
            resp.raise_for_status()
            return resp.json().get("response", "").strip()
    except Exception as exc:
        # Degradación controlada: el fallback lo gestionará cada agente
        logger.warning("Ollama no disponible (%s) — modo fallback activado", exc)
        return ""


async def is_available() -> bool:
    """Comprobación rápida de salud contra Ollama (usada en /health)."""
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"{OLLAMA_HOST}/api/tags")
            return resp.status_code == 200
    except Exception:
        return False
