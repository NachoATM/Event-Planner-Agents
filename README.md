# Planificador de Eventos · Sistema Multiagente

Arquitectura orquestador + agentes especialistas corriendo 100 % en local,
sin APIs de pago ni servicios en la nube. La UI permite elegir cualquier zona
de España y una fecha concreta; si no se indica fecha, usa septiembre de 2025
por defecto.

## Arquitectura

```
Usuario (texto libre)
       │
  ┌────▼────────────────────────────────────────────┐
  │              ORQUESTADOR                        │
  │  1. Parsea brief (LLM → regex fallback)         │
  │  2. Geocodifica ciudad (Nominatim/OSM)           │
  │  3. Llama agentes en orden de dependencias       │
  │  4. Fusiona estado · emite log SSE en tiempo real│
  └──┬──────────┬──────────┬──────────┬─────────────┘
     │          │          │          │
  Ag.Local  Ag.Catering  Ag.Costes  Ag.Agenda + Ag.Invitados
  (Overpass) (Overpass)  (aritmética)   (LLM / plantilla)
     │          │          │          │
  └──┴──────────┴──────────┴──────────┘
                     │
              Ag. Crítico / Validador
              (coherencia + guardarraíles)
                     │
              Plan del Evento (JSON → UI)
```

Ver `docs/architecture.svg` para el diagrama completo.

## Stack

| Capa | Tecnología |
|------|-----------|
| Backend | Python 3.11+ · FastAPI · httpx async |
| LLM local | Ollama (`llama3.2`, configurable) |
| Geocoding | Nominatim (OpenStreetMap, sin API key) |
| POIs | Overpass API (OpenStreetMap, sin API key) |
| Frontend | HTML/CSS/JS vanilla · Leaflet + OSM tiles |

## Instalación

```bash
# 1. Clonar / entrar al directorio
cd event-planner-agents

# 2. Entorno virtual (recomendado)
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

# 3. Dependencias
pip install -r requirements.txt

# 4. Modelo LLM local
ollama pull llama3.2        # ~2 GB — solo la primera vez

# 5. Variables de entorno (opcional; los defaults funcionan sin .env)
cp .env.example .env
# Editar .env si quieres cambiar el modelo o el radio de búsqueda

# 6. Arrancar el servidor
uvicorn main:app --reload --host 0.0.0.0 --port 8000

# 7. Abrir en el navegador
#    http://localhost:8000
```

> **Sin Ollama**: el sistema funciona igualmente usando fallbacks por regex (parser)
> y plantillas deterministas (agenda e invitación). Ideal para demos sin GPU.

## Verificar que todo funciona

```bash
# Comprobación de salud (devuelve estado de Ollama y config activa)
curl http://localhost:8000/health
```

Respuesta esperada:
```json
{
  "status": "ok",
  "ollama_available": true,
  "model": "llama3.2",
  "ollama_host": "http://localhost:11434",
  "fallback_active": false
}
```

## Brief de ejemplo para la demo

Pega esto en el campo de texto o pulsa **"Cargar ejemplo de demo"** en la UI:

> Quiero organizar una boda de 80 personas en Valencia el 20 de septiembre de 2025,
> presupuesto máximo de 15.000 €, estilo rústico. Me gustaría un espacio con
> jardín y catering incluido si es posible.

También puedes lanzarlo por API:

```bash
curl -X POST http://localhost:8000/plan \
  -H "Content-Type: application/json" \
  -d '{"brief": "Boda de 80 personas, presupuesto 15000 euros, estilo rustico", "city": "Costa Brava", "date": "2025-09-20"}' \
  --no-buffer
```

## Estructura del repositorio

```
event-planner-agents/
├── README.md
├── requirements.txt
├── .env.example          ← copia a .env y ajusta si necesitas
├── main.py               ← FastAPI: sirve UI + POST /plan (SSE)
├── orchestrator.py       ← orquestador + parser + CriticAgent
├── agents.py             ← 5 agentes especialistas + modelos de datos
├── services/
│   ├── llm.py            ← cliente Ollama + fallback
│   ├── geocoding.py      ← Nominatim con tabla de coords de respaldo
│   └── places.py         ← Overpass API (locales + restaurantes)
├── static/
│   └── index.html        ← SPA: timeline en vivo + mapa Leaflet + tarjetas
└── docs/
    └── architecture.svg  ← diagrama del patrón multiagente
```

## Guardarraíles implementados

| # | Guardarraíl | Dónde está en el código |
|---|-------------|------------------------|
| 1 | Nunca se inventan locales — solo datos reales de OSM | `services/places.py` + `agents.py` VenueAgent/CateringAgent |
| 2 | Tope de presupuesto impuesto por aritmética, no por LLM | `agents.py` CostAgent |
| 3 | Si Ollama falla, el sistema usa fallback (regex + plantilla) | `services/llm.py`, `orchestrator.py`, `agents.py` AgendaAgent/GuestAgent |
| 4 | Disclaimer "no es una reserva real" presente en todo output | `agents.py` EventState.disclaimer |
| 5 | Fuente OSM enlazada en cada local/restaurante | `services/places.py` `_osm_url()` + frontend |
| 6 | Agente Crítico valida coherencia y marca replanificación | `orchestrator.py` CriticAgent |

## Variables de entorno

| Variable | Default | Descripción |
|----------|---------|-------------|
| `OLLAMA_HOST` | `http://localhost:11434` | URL de Ollama |
| `OLLAMA_MODEL` | `llama3.2` | Modelo a usar (ej. `llama3.1`, `mistral`) |
| `OVERPASS_URL` | `https://overpass-api.de/api/interpreter` | Endpoint Overpass |
| `NOMINATIM_URL` | `https://nominatim.openstreetmap.org` | Endpoint Nominatim |
| `SEARCH_RADIUS_METERS` | `10000` | Radio de búsqueda POIs en metros |

## Requisitos del sistema

- Python 3.11 o superior
- Ollama instalado y corriendo (opcional — el sistema degrada con fallback)
- Conexión a internet para Nominatim y Overpass API (OpenStreetMap)
- Navegador moderno con soporte de `ReadableStream` (todos los actuales)
