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
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel

load_dotenv()  # Carga .env si existe

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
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
    brief: str  # Texto libre del usuario
    city: str | None = None
    date: str | None = None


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
        try:
            async for step in orchestrator.run(
                req.brief.strip(),
                city=req.city,
                date=req.date,
            ):
                payload = json.dumps(step, ensure_ascii=False)
                yield f"data: {payload}\n\n"
        except Exception as exc:
            logger.exception("Error catastrófico en el orquestador")
            error_payload = json.dumps(
                {"type": "error", "message": f"Error interno: {exc}"},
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
