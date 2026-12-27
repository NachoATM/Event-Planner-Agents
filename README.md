# 🤖 Planificador de Eventos · Sistema Multiagente Local

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11+-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/Ollama-Local-black?style=for-the-badge&logo=ollama&logoColor=white" alt="Ollama Local">
  <img src="https://img.shields.io/badge/OpenStreetMap-OSM-74C043?style=for-the-badge&logo=openstreetmap&logoColor=white" alt="OSM">
  <img src="https://img.shields.io/badge/Licencia-MIT-green?style=for-the-badge" alt="MIT License">
</p>

---

Un sistema inteligente de **orquestador + agentes especialistas** para planificar eventos en España. El modelo de IA corre **en local** (Ollama), sin APIs de pago ni suscripciones. Necesita conexión a internet para consultar OpenStreetMap (la zona del evento se envía a Nominatim y sus coordenadas a Overpass) y para cargar las imágenes del mapa.

Escribe un brief en lenguaje natural y los agentes coordinados en tiempo real te devolverán locales reales de OpenStreetMap, estimación orientativa de costes, programa del evento y el texto de la invitación.

> 📝 **Ejemplo de entrada:** *"Boda de 80 personas, presupuesto 15.000 €, estilo rústico, Valencia"*

---

## 🏗️ Arquitectura del Sistema

El sistema utiliza un modelo de orquestación secuencial con dependencias y un agente crítico final que valida la calidad del resultado.



```mermaid
graph TD
    %% Estilos de nodos
    classDef orquestador fill:#e1f5fe,stroke:#0288d1,stroke-width:2px,color:#000;
    classDef agentes fill:#f1f8e9,stroke:#7cb342,stroke-width:2px,color:#000;
    classDef critico fill:#fff3e0,stroke:#f57c00,stroke-width:2px,color:#000;
    classDef final fill:#e8f5e9,stroke:#388e3c,stroke-width:2px,color:#000;

    Usuario[👤 Usuario <br><i>Texto libre</i>] --> ORQ

    subgraph Orquestación Central
        ORQ["🧠 ORQUESTADOR<br>1. Parsea brief (reglas + LLM)<br>2. Geocodifica ciudad (Nominatim)<br>3. Llama agentes en orden<br>4. Fusiona estado y emite SSE"]
    end
    class ORQ orquestador;

    %% Conexiones a Agentes
    ORQ --> A1
    ORQ --> A2
    ORQ --> A3
    ORQ --> A4

    subgraph Agentes Especialistas
        A1["🏠 Ag.Local<br><i>Overpass API</i>"]
        A2["🍔 Ag.Catering<br><i>Overpass API</i>"]
        A3["💰 Ag.Costes<br><i>Aritmética pura</i>"]
        A4["📅 Ag.Agenda + ✉️ Ag.Invitados<br><i>LLM / Plantilla</i>"]
    end
    class A1,A2,A3,A4 agentes;

    %% Unión hacia el crítico
    A1 --> CRT
    A2 --> CRT
    A3 --> CRT
    A4 --> CRT

    subgraph Validación
        CRT["⚖️ Ag. Crítico / Validador<br><i>Coherencia + Guardarraíles</i>"]
    end
    class CRT critico;

    %% Salida final
    CRT --> OUT["🚀 Plan del Evento<br><i>JSON ➔ UI</i>"]
    class OUT final;
```


> 🌐 Puedes ver el diagrama detallado en [`docs/architecture.svg`](docs/architecture.svg).

### 👥 Agentes y Responsabilidades

| # | Agente | Herramienta Principal | 🛡️ Mecanismo de Fallback |
| :--- | :--- | :--- | :--- |
| **1** | `Parser` | Reglas en español + LLM (Ollama) para lo que no entienden | Valores supuestos, marcados en la ficha |
| **2** | `Geocoder` | Nominatim (OSM) | Tabla interna de ciudades españolas; si no reconoce la zona, la pide |
| **3** | `VenueAgent` | Overpass API | Aviso en UI + coste estimado por persona |
| **4** | `CateringAgent` | Overpass API | Aviso en UI + coste base por estilo |
| **5** | `CostAgent` | Aritmética pura | *No usa LLM: suma determinista sobre tarifas estimadas* |
| **6** | `AgendaAgent` | LLM (Ollama) | Programa propio de cada tipo de evento |
| **7** | `GuestAgent` | LLM (Ollama) | Plantilla formal o cercana según el tipo de evento |
| **8** | `CriticAgent` | Lógica interna (Python) | *No usa LLM: separa problemas y puntos por comprobar* |

---

## 🛠️ Stack Tecnológico

* **Backend:** Python 3.11+ · FastAPI · `httpx` (asíncrono)
* **LLM Local:** Ollama (`llama3.2` por defecto, totalmente configurable)
* **Geocoding:** Nominatim (OpenStreetMap, libre de API keys)
* **POIs e Intereses:** Overpass API (OpenStreetMap, consultas geoespaciales en vivo)
* **Frontend:** HTML5 / CSS3 / JavaScript Vanilla · Leaflet.js + OSM tiles (Mapas interactivos)

---

## ⚡ Instalación y Arranque Rápido

Sigue estos pasos para levantar el entorno en menos de 5 minutos:

  ### 1. Clonar y preparar el entorno
  * #### Entrar al directorio del proyecto
    cd event-planner-agents

  * #### Crear el entorno virtual
    python -m venv .venv

  * #### Activar el entorno virtual
    source .venv/bin/activate      # En macOS/Linux
    .venv\Scripts\activate         # En Windows



  ### 2. Instalar dependencias y Modelos

  * #### Instalar paquetes requeridos
    pip install -r requirements.txt

  * #### Descargar el modelo local (Peso: ~2 GB)
  * #### [Opcional: El sistema cuenta con fallbacks si no tienes Ollama]
    ollama pull llama3.2



  ### 3. Configuración y Despliegue

  * #### Crear archivo de configuración inicial
    cp .env.example .env

  * #### Arrancar el servidor de desarrollo
    uvicorn main:app --reload --port 8000



Abra su navegador web en: **`http://localhost:8000`**

> La aplicación no tiene control de acceso, por eso escucha solo en tu equipo. Usa `--host 0.0.0.0` únicamente si quieres exponerla a tu red local.

#### Ejecutar las pruebas (sin red ni Ollama)

    pip install -r requirements-dev.txt
    python -m unittest discover tests
    ruff check .

> [!TIP]
> **¿Sin GPU o sin Ollama?** No te preocupes. Si el sistema detecta que Ollama no está corriendo, activará automáticamente los fallbacks de expresiones regulares y plantillas. Ideal para demostraciones ligeras.

---

## 🔍 Verificación del Sistema

Puedes comprobar la salud del backend y la conectividad con Ollama realizando una petición rápida:

curl http://localhost:8000/health



**Respuesta esperada (`json`):**

json
{
  "status": "ok",
  "ollama_available": true,
  "model": "llama3.2",
  "ollama_host": "http://localhost:11434",
  "fallback_active": false
}



---

## 🚀 Guía de Uso

### 🖥️ Desde la Interfaz Web (UI)

1. Escribe o pega los detalles de tu evento en el cuadro de texto principal.
2. (*Opcional*) Indica la zona y la fecha en sus campos. Si los rellenas, tienen prioridad sobre el texto; la zona es obligatoria en uno de los dos sitios.
3. Presiona **"Preparar plan"** (o usa el atajo `Ctrl + Enter`).
4. **Progreso en vivo:** cada paso se muestra al momento mediante Server-Sent Events (SSE). Al terminar, el detalle queda plegado al final del plan.
5. Explora los locales mapeados sobre el visor interactivo de **Leaflet**.
6. **Ajusta el plan:** corrige la ficha, elige local y catering (o escribe los tuyos), pon tus tarifas reales, añade conceptos y edita los textos. El total y la validación se recalculan al momento.
7. **Prepara la propuesta:** añade cliente, nombre de tu negocio y logotipo, y guárdala como PDF desde la ventana de impresión del navegador.

8. **Guarda tus tarifas:** en **"Mis tarifas"** anotas precios habituales, proveedores y servicios propios. En cada plan nuevo, tus locales y caterings de esa zona salen los primeros con su precio, y los servicios marcados se suman solos. También puedes guardarlos desde el presupuesto de un plan.

> El servidor no guarda tus eventos ni tus clientes; solo una copia en `data/` de los datos públicos de los mapas (zonas buscadas y sus locales). El último plan, tus tarifas y los datos de tu negocio se guardan solo en tu navegador (si borras sus datos, se pierden); al preparar otro plan, el anterior se sustituye. Puedes borrarlo con **"Borrar este plan"**.

### 💻 Desde la API (Terminal)

Puedes consumir el pipeline directamente desde tus propios scripts:

curl -X POST http://localhost:8000/plan \
  -H "Content-Type: application/json" \
  -d '{
    "brief": "Boda de 80 personas, presupuesto 15000 euros, estilo rustico",
    "city": "Costa Brava",
    "date": "2027-09-20"
  }' \
  --no-buffer

Otros endpoints, los que usa la interfaz para editar un plan:

| Endpoint | Uso |
| --- | --- |
| `GET /options` | Tipos de evento y requisitos admitidos en la ficha. |
| `POST /plan` con `details` | Busca de nuevo a partir de una ficha editada, sin analizar el texto. |
| `POST /plan` con `catalog` | Incluye tarifas habituales y proveedores propios. |
| `POST /plan/update` | Recalcula costes, validación y plantillas con los datos y precios enviados. No usa IA ni red. |
| `POST /plan/text` | Vuelve a redactar solo el programa (`agenda`) o la invitación (`invitation`). |



---

## 🛡️ Guardarraíles y Robustez del Sistema

Para garantizar respuestas fiables y evitar las alucinaciones típicas de los LLMs, el sistema implementa estos guardarraíles:

1. ❌ **Cero Locales Inventados:** Toda localización o restaurante proviene estrictamente de nodos reales extraídos de OpenStreetMap.
2. 🧮 **Presupuestos Blindados:** La matemática del coste jamás se delega al LLM. El `CostAgent` opera mediante lógica aritmética determinista en Python.
3. 📉 **Degradación Elegante:** Si Ollama no responde, el plan se completa con reglas y plantillas, y la interfaz lo indica.
4. ⚠️ **Aviso Legal Automatizado:** Todo plan generado incluye el disclaimer obligatorio: *"Nada aquí constituye una reserva real"*.
5. 🎯 **Orden explicable:** Los locales se puntúan con reglas, sin IA: tipo de lugar según el evento, requisitos confirmados, datos de contacto y distancia. OpenStreetMap casi nunca indica aforo ni precio, y el plan avisa de lo que hay que confirmar.
6. 🔗 **Trazabilidad:** Cada local propuesto incluye el enlace a su ficha en `openstreetmap.org`.
7. ⚖️ **Validación del Crítico:** El `CriticAgent` revisa presupuesto, aforo y completitud, y enumera lo que no ha podido comprobar. No aprueba ni rehace el plan: la decisión es del usuario.
8. ⏱️ **Protección contra Bloqueos:** Cada paso tiene un límite de tiempo. Si lo agota se usa su alternativa y se conserva todo lo ya calculado.
9. 🛑 **Entradas y salidas controladas:** El tamaño del brief está limitado, la salida del LLM se valida antes de usarla (una ciudad o fecha que no esté en el texto se descarta) y los datos externos se escapan al mostrarlos.

---

## ⚙️ Variables de Entorno (`.env`)

| Variable | Valor por Defecto | Descripción |
| --- | --- | --- |
| `OLLAMA_HOST` | `http://localhost:11434` | Endpoint del servicio local de Ollama. |
| `OLLAMA_MODEL` | `llama3.2` | Modelo fundacional a utilizar. |
| `OVERPASS_URL` | `overpass-api.de` y `overpass.private.coffee` | Servidores de Overpass separados por comas, en orden de preferencia. |
| `NOMINATIM_URL` | `https://nominatim.openstreetmap.org` | Servidor para la resolución de coordenadas geográficas. |
| `SEARCH_RADIUS_METERS` | `10000` | Radio máximo de búsqueda periférica (en metros). |
| `PIPELINE_TIMEOUT_SECONDS` | `120` | Tiempo máximo del plan; los pasos que no lleguen usan su alternativa. |

### Búsqueda de locales

* La primera búsqueda en una zona hace una sola consulta a Overpass y guarda el resultado en `data/`. Los planes siguientes en esa zona no usan la red para buscar locales, sea cual sea el tipo de evento.
* A los 30 días la copia se sigue usando y se renueva en segundo plano. Para forzar una búsqueda nueva, borra `data/`.
* Si un servidor falla se pregunta al siguiente. Si la primera búsqueda tarda más de lo que espera el plan, sigue en marcha y basta con repetirla.
* Los servidores públicos son gratuitos y compartidos. `overpass-api.de` pide a las aplicaciones comerciales usar un servidor propio o de pago; `overpass.private.coffee` admite uso comercial. Con muchos usuarios conviene un servidor propio.

---

## 📂 Estructura del Proyecto

```text
event-planner-agents/
├── main.py                  # Punto de entrada FastAPI (Rutas UI, API y SSE)
├── orchestrator.py          # Orquestador: secuencia, límites de tiempo y eventos
├── events.py                # Tipos de evento y requisitos: palabras, locales, plantillas
├── parsing.py               # Texto libre → ficha del evento
├── catalog.py               # Tarifas y proveedores propios: cuáles corresponden a cada evento
├── editing.py               # Edición del plan: recálculo y regeneración de textos
├── agents.py                # Agentes especialistas, CriticAgent y modelos de datos (dataclasses)
├── services/                # Servicios y APIs externas
│   ├── llm.py               # Conector de Ollama
│   ├── geocoding.py         # Cliente de Nominatim
│   ├── places.py            # Cliente de Overpass API: búsqueda y orden por idoneidad
│   └── store.py             # Copia en disco de zonas y locales
├── data/                    # Copia de los mapas (se crea sola; se puede borrar)
├── static/                  # Frontend de la aplicación
│   ├── index.html           # Estructura de la página
│   ├── app.css              # Estilos, incluida la impresión de la propuesta
│   ├── app.js               # Vistas, formulario, progreso, mapa y revisión
│   ├── edit.js              # Plan editable y su guardado en el navegador
│   ├── rates.js             # Mis tarifas y su uso desde el plan
│   ├── proposal.js          # Propuesta para el cliente
│   └── vendor/              # Leaflet y tipografía, con sus licencias
├── tests/                   # Pruebas automáticas sin red ni Ollama
├── logs/                    # Registro rotativo de auditoría técnica del sistema
└── docs/                    # Documentación del sistema
    └── architecture.svg     # Gráfico vectorizado de los flujos de trabajo
```





