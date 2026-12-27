"""
FastAPI entrypoint — sirve la UI y expone el endpoint POST /plan.

El endpoint /plan usa Server-Sent Events (SSE) para enviar los pasos del
pipeline al navegador en tiempo real, creando el efecto de "orquestación en vivo".

Flujo:
  Browser → POST /plan {brief: "..."}
         ← SSE stream de eventos JSON (tipo: step | complete | error)
         → UI renderiza timeline + mapa + tarjetas de resultados
"""

import asyncio
import json
import logging
import logging.handlers
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

load_dotenv()  # Carga .env si existe

_LOG_DIR = Path(__file__).parent / "logs"
_LOG_DIR.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
_file_handler = logging.handlers.RotatingFileHandler(
    _LOG_DIR / "app.log",
    maxBytes=2 * 1024 * 1024,  # 2 MB per file
    backupCount=3,
    encoding="utf-8",
)
_file_handler.setFormatter(logging.Formatter(
    "%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
))
logging.getLogger().addHandler(_file_handler)

logger = logging.getLogger(__name__)

_PIPELINE_TIMEOUT = int(os.getenv("PIPELINE_TIMEOUT_SECONDS", "120"))

app = FastAPI(
    title="Event Planner Agents",
    description="Sistema multiagente para planificación de eventos",
    version="1.0.0",
)

STATIC_DIR = Path(__file__).parent / "static"


# ---------------------------------------------------------------------------
# Modelos de request / response
# ---------------------------------------------------------------------------

class PlanRequest(BaseModel):
    brief: str = Field(..., min_length=1, max_length=2000)
    city: str | None = Field(default=None, max_length=100)
    date: str | None = Field(default=None, max_length=20)

    @field_validator("brief")
    @classmethod
    def brief_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("El brief no puede estar vacío")
        return v


# ---------------------------------------------------------------------------
# Endpoint principal: orquestación via SSE
# ---------------------------------------------------------------------------

@app.post("/plan")
async def plan_event(req: PlanRequest):
    """
    Ejecuta el pipeline multiagente y devuelve los pasos como SSE.

    Cada evento tiene el formato:
      data: {"type": "step"|"complete"|"error", "agent": "...", ...}\n\n

    El cliente JS itera el ReadableStream y actualiza la UI por cada evento.
    """
    from orchestrator import Orchestrator

    orchestrator = Orchestrator()

    async def event_stream():
        async def _run():
            async for step in orchestrator.run(
                req.brief.strip(),
                city=req.city,
                date=req.date,
            ):
                yield step

        try:
            async with asyncio.timeout(_PIPELINE_TIMEOUT):
                async for step in _run():
                    payload = json.dumps(step, ensure_ascii=False)
                    yield f"data: {payload}\n\n"
        except TimeoutError:
            logger.error("Pipeline timeout tras %ds", _PIPELINE_TIMEOUT)
            yield f"data: {json.dumps({'type': 'error', 'message': f'El pipeline tardó más de {_PIPELINE_TIMEOUT}s. Inténtalo de nuevo.'}, ensure_ascii=False)}\n\n"
        except Exception as exc:
            logger.exception("Error catastrófico en el orquestador")
            error_payload = json.dumps(
                {
                    "type": "error",
                    "message": "Ha fallado la preparación del plan "
                               f"({type(exc).__name__}). El detalle está en logs/app.log.",
                },
                ensure_ascii=False,
            )
            yield f"data: {error_payload}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # Deshabilita buffering en nginx/proxies
        },
    )


# ---------------------------------------------------------------------------
# Health check — útil para la demo y el README
# ---------------------------------------------------------------------------

@app.get("/health")
async def health():
    from services.llm import is_available
    ollama_ok = await is_available()
    return {
        "status": "ok",
        "ollama_available": ollama_ok,
        "model": os.getenv("OLLAMA_MODEL", "llama3.2"),
        "ollama_host": os.getenv("OLLAMA_HOST", "http://localhost:11434"),
        "fallback_active": not ollama_ok,
    }


# ---------------------------------------------------------------------------
# Frontend — sirve el index.html como ruta raíz
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
async def serve_ui():
    html_path = STATIC_DIR / "index.html"
    return HTMLResponse(content=html_path.read_text(encoding="utf-8"))
