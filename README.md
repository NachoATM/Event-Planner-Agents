# Planificador de eventos

Pasa del mensaje de un cliente a una propuesta con local, catering, programa, presupuesto y PDF. Pensado para agencias pequeñas y organizadores de eventos en España.

![Plan de una boda con mapa, proveedores y presupuesto](docs/plan.png)

## Qué hace

1. **Lee el mensaje del cliente.** Reconoce tipo de evento, zona, fecha, invitados, presupuesto, estilo y requisitos como jardín, aparcamiento o dietas. Lo que falta lo supone y lo marca para que lo corrijas.
2. **Busca locales y catering reales** en OpenStreetMap y los ordena según el evento. Los tuyos, si trabajan en la zona, salen primero con su precio.
3. **Calcula el presupuesto** y avisa si no encaja o si queda algo por confirmar.
4. **Redacta el programa y la invitación**, con un modelo local o con plantillas.
5. **Genera la propuesta en PDF** con tu nombre, tu logotipo y tus condiciones.

Todo es editable, el total se recalcula al momento y cada plan queda guardado para seguir más tarde.

![Propuesta para el cliente, lista para guardar como PDF](docs/propuesta.png)

*Las capturas usan datos ficticios.*

## Instalación

Necesitas Python 3.11 o posterior y conexión a internet.

```bash
git clone https://github.com/NachoATM/Event-Planner-Agents.git
cd Event-Planner-Agents
python -m venv .venv
source .venv/bin/activate        # en Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --port 8000
```

Abre <http://localhost:8000>.

**Textos con IA (opcional).** Instala [Ollama](https://ollama.com) y descarga el modelo con `ollama pull llama3.2` (unos 2 GB). Sin él, la aplicación funciona igual con reglas y plantillas.

> La aplicación no tiene usuarios ni contraseñas, así que por defecto solo atiende a tu equipo. No la expongas a internet tal como está.

## Tus tarifas

En **Tarifas** guardas:

- **Precios habituales** de local y catering, y tu margen para imprevistos.
- **Proveedores**, con zona, precio y aforo. Aparecen en los planes de su zona.
- **Servicios propios**, como la coordinación o el DJ. Pueden sumarse solos a todos los planes.

También puedes guardar los precios que escribas en un plan. Cambiar las tarifas no altera el plan que tengas abierto.

## Tus planes y la copia de seguridad

En **Planes** están todos los que has preparado. Desde ahí puedes descargar un archivo con tus planes, tus tarifas y los datos de tu negocio, y recuperarlo en otro equipo o navegador. Al recuperarlo no se borra nada de lo que ya tengas; si un plan está en los dos sitios, se queda la versión más reciente.

El archivo no va cifrado y contiene datos de tus clientes: guárdalo en un sitio seguro.

## Tus datos

| Qué | Dónde está |
| --- | --- |
| Planes, tarifas y datos de tu negocio | Solo en tu navegador. Si borras sus datos, se pierden: descarga una copia de vez en cuando. |
| Zonas buscadas y locales públicos | En `data/`, para no repetir consultas. Se puede borrar. |
| Registro técnico, que incluye zona, fecha, invitados y presupuesto | En `logs/`, en tu equipo. |

A internet solo salen la zona del evento (a Nominatim), sus coordenadas (a Overpass) y las peticiones de imágenes del mapa. El mensaje del cliente no se envía a ningún servicio externo; si usas Ollama, lo procesa en `OLLAMA_HOST`, que por defecto es tu equipo.

## Límites

- OpenStreetMap casi nunca indica aforo ni precio, y puede tener datos antiguos. **Confirma siempre con el proveedor**: aquí no se reserva nada.
- Sin tarifas propias, los precios son estimaciones generales.
- Los servidores públicos de mapas son gratuitos y compartidos. Para un uso comercial intenso conviene un servidor de Overpass propio.

## Cómo funciona

El servidor sigue siempre los mismos pasos y envía cada uno al navegador en cuanto termina:

```mermaid
graph LR
    M[Mensaje] --> P[Análisis] --> Z[Zona]
    Z --> L[Locales] --> C[Catering] --> E[Costes]
    E --> A[Programa] --> I[Invitación] --> R[Revisión] --> D[Plan]
```

| Paso | Con qué | Si falla |
| --- | --- | --- |
| Análisis | Reglas en español; Ollama para lo que no entienden | Valores supuestos, marcados |
| Zona | Nominatim | Tabla de ciudades españolas; si no la reconoce, la pide |
| Locales y catering | Overpass, más tus proveedores | Aviso y tus proveedores |
| Costes | Aritmética en Python | No depende de servicios externos |
| Programa e invitación | Ollama | Plantilla según el tipo de evento |
| Revisión | Reglas en Python | No depende de servicios externos |

Principios que sigue el código:

- **Ningún local inventado.** Todos salen de OpenStreetMap, con enlace a su ficha, o los escribes tú.
- **La IA no toca los números.** Costes, orden de los locales y avisos son reglas en Python.
- **Un fallo no detiene el plan.** Cada paso tiene un límite de tiempo y una alternativa.
- **Pocas consultas.** Cada zona se busca una vez y se renueva a los 30 días en segundo plano.

## Configuración

Copia `.env.example` como `.env` si quieres cambiar algo.

| Variable | Valor por defecto | Para qué sirve |
| --- | --- | --- |
| `OLLAMA_HOST` | `http://localhost:11434` | Dirección de Ollama |
| `OLLAMA_MODEL` | `llama3.2` | Modelo que redacta los textos |
| `OVERPASS_URL` | `overpass-api.de` y `overpass.private.coffee` | Servidores de búsqueda, separados por comas y en orden de preferencia |
| `NOMINATIM_URL` | `https://nominatim.openstreetmap.org` | Servidor que sitúa la zona |
| `SEARCH_RADIUS_METERS` | `10000` | Radio de búsqueda |
| `PIPELINE_TIMEOUT_SECONDS` | `120` | Tiempo máximo para preparar un plan |

## Desarrollo

Python con FastAPI en el servidor; HTML, CSS y JavaScript sin framework en el navegador; Leaflet para el mapa.

```bash
pip install -r requirements-dev.txt
python -m unittest discover tests    # sin red ni Ollama
ruff check .
```

```text
main.py            Rutas y arranque
orchestrator.py    Orden de los pasos, límites de tiempo y eventos
agents.py          Pasos del plan, costes y revisión
parsing.py         Del texto libre a la ficha del evento
events.py          Tipos de evento y requisitos
catalog.py         Tarifas y proveedores propios
editing.py         Recálculo al editar un plan
services/          Ollama, Nominatim, Overpass y copia en disco
static/            Interfaz
tests/             Pruebas automáticas
```

### API

| Ruta | Uso |
| --- | --- |
| `POST /plan` | Prepara un plan y envía el progreso (SSE). Admite `brief`, `city`, `date`, `details` (ficha ya editada) y `catalog` (tarifas). |
| `POST /plan/update` | Recalcula costes, revisión y plantillas. No usa IA ni red. |
| `POST /plan/text` | Vuelve a redactar el programa (`agenda`) o la invitación (`invitation`). |
| `GET /options` | Tipos de evento y requisitos admitidos. |
| `GET /health` | Estado del servidor y de Ollama. |

```bash
curl -N http://localhost:8000/plan -H "Content-Type: application/json" \
  -d '{"brief": "Boda de 80 personas, 15.000 €, estilo rústico", "city": "Valencia"}'
```

## Créditos

Datos de lugares y mapas: © colaboradores de [OpenStreetMap](https://www.openstreetmap.org/copyright), bajo ODbL. Incluye [Leaflet](https://leafletjs.com) y la tipografía Libre Franklin, con sus licencias en `static/vendor/`.
