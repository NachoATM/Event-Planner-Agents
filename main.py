"""
FastAPI entrypoint — sirve la UI y expone el endpoint POST /plan.

El endpoint /plan usa Server-Sent Events (SSE) para enviar los pasos del
pipeline al navegador en tiempo real, creando el efecto de "orquestación en vivo".

Flujo:
  Browser → POST /plan {brief: "..."}
         ← SSE stream de eventos JSON (tipo: step | complete | error)
         → UI renderiza timeline + mapa + tarjetas de resultados
"""

import json
import logging
import logging.handlers
import os
from datetime import date as Date
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

load_dotenv()  # Carga .env si existe; debe ir antes de importar los módulos que leen el entorno

import editing  # noqa: E402
from catalog import Catalog  # noqa: E402
from orchestrator import Orchestrator  # noqa: E402
from parsing import BriefError  # noqa: E402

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
    date: Date | None = None
    details: editing.BriefData | None = None  # ficha editada: sustituye al análisis del texto
    catalog: Catalog | None = None  # tarifas y proveedores del usuario

    @field_validator("brief")
    @classmethod
    def brief_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("El brief no puede estar vacío")
        return v

    @field_validator("date", mode="before")
    @classmethod
    def empty_date_is_none(cls, v):
        return v or None  # el formulario envía "" cuando no hay fecha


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
    orchestrator = Orchestrator()
    details = _or_422(req.details.to_brief) if req.details else None

    async def event_stream():
        # El orquestador limita el tiempo de cada paso y siempre termina
        try:
            async for step in orchestrator.run(
                    req.brief.strip(), city=req.city, date=req.date, brief=details,
                    catalog=req.catalog):
                yield f"data: {json.dumps(step, ensure_ascii=False)}\n\n"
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


def _or_422(build):
    """Ejecuta `build` y convierte un dato incorrecto en una respuesta 422 legible."""
    try:
        return build()
    except BriefError as exc:
        raise HTTPException(422, {"message": str(exc), "field": exc.field}) from None


# ---------------------------------------------------------------------------
# Edición del plan (sin estado en el servidor)
# ---------------------------------------------------------------------------

@app.get("/options")
async def get_options():
    return editing.options()


@app.post("/plan/update")
async def update_plan(req: editing.UpdateRequest):
    _or_422(req.brief.to_brief)
    return await editing.update_plan(req)


@app.post("/plan/text")
async def regenerate_text(req: editing.TextRequest):
    _or_422(req.brief.to_brief)
    return await editing.regenerate_text(req)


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

class _Static(StaticFiles):
    """Obliga al navegador a revalidar: evita mezclar HTML nuevo con JS antiguo."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", _Static(directory=STATIC_DIR), name="static")


@app.get("/")
async def serve_ui():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})
