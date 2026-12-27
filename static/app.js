/* ============================================================
   CONFIGURACIÓN Y CONSTANTES
   ============================================================ */
const EXAMPLE_BRIEF =
  "Quiero organizar una boda de 80 personas, " +
  "presupuesto máximo de 15.000 €, estilo rústico. Me gustaría un espacio con jardín " +
  "y catering incluido si es posible.";

/* Nombre de cada paso en la lista y mientras está en curso */
const STEPS = {
  parser:   ["Leer tu mensaje", "Leyendo tu mensaje"],
  geocoder: ["Situar la zona", "Situando la zona"],
  venue:    ["Buscar locales", "Buscando locales"],
  catering: ["Buscar catering", "Buscando catering"],
  cost:     ["Calcular el presupuesto", "Calculando el presupuesto"],
  agenda:   ["Preparar el programa", "Preparando el programa"],
  guests:   ["Redactar la invitación", "Redactando la invitación"],
  critic:   ["Revisar el plan", "Revisando el plan"],
};

const SERVICE_DOWN_HTML =
  `<p class="no-results">OpenStreetMap no responde ahora mismo. Escribe uno que conozcas o vuelve a preparar el plan en unos minutos.</p>`;

let leafletMap = null;
let markerLayer = null;

/* ============================================================
   VISTAS: "form" (descripción), "busy" (preparando), "plan",
   y los paneles "plans" (mis planes) y "rates" (mis tarifas)
   ============================================================ */
function setView(view) {
  document.body.dataset.view = view;
  document.getElementById("back-to-plan").hidden = !plan;
  for (const panel of ["plans", "rates"]) {
    const button = document.getElementById(`${panel}-btn`);
    if (view === panel) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  if (view === "plan") onPlanShown();
}

let viewBehindPanel = "form";

/* Los paneles se abren sobre el inicio o el plan, y al cerrarlos se vuelve allí */
function openPanel(view) {
  const current = document.body.dataset.view;
  if (current === "form" || current === "plan") viewBehindPanel = current;
  setView(view);
  document.querySelectorAll(".panel-back").forEach(btn => {
    btn.textContent = viewBehindPanel === "plan" && plan ? "Volver al plan" : "Volver al inicio";
  });
  scrollTo(0, 0);
  document.getElementById(`${view}-title`).focus();
}

function closePanel() {
  if (viewBehindPanel !== "plan" || !plan) { openForm(); return; }
  renderSavedServices();  // pueden haber cambiado las tarifas
  setView("plan");
  scrollTo(0, 0);
  document.getElementById("plan-title").focus({ preventScroll: true });
}

function openForm() {
  clearError();
  setView("form");
  scrollTo(0, 0);
  document.getElementById("brief").focus();
}

/* Indica si los textos los redactará la IA local o saldrán de plantillas */
async function checkTextMode() {
  const el = document.getElementById("text-mode");
  try {
    const data = await (await fetch("/health")).json();
    el.textContent = data.ollama_available
      ? `El programa y la invitación se redactan con el modelo ${data.model}.`
      : "El programa y la invitación salen de plantillas. Para redactarlos a medida, arranca Ollama en este equipo.";
  } catch {
    el.textContent = "";
  }
}

/* ============================================================
   EJEMPLO DE DEMO
   ============================================================ */
function fillExample() {
  document.getElementById("brief").value = EXAMPLE_BRIEF;
  document.getElementById("city").value = "Valencia";
  // Use next September as example date
  const now = new Date();
  const exYear = now.getMonth() >= 8 ? now.getFullYear() + 1 : now.getFullYear();
  document.getElementById("event-date").value = `${exYear}-09-20`;
  briefEl.dispatchEvent(new Event("input")); // update char counter
  briefEl.focus();
}

/* ============================================================
   INICIO DEL PLAN — SSE vía fetch + ReadableStream
   ============================================================ */
/* Sin argumento analiza el texto; con una ficha editada busca de nuevo sin analizarlo */
async function startPlan(details = null) {
  const briefText = details ? details.raw_text : document.getElementById("brief").value.trim();
  if (document.getElementById("plan-btn").disabled) return;  // ya hay un plan en marcha
  if (!details && plan && !planSaved && !confirm("El plan abierto no se ha podido guardar y se perderá. ¿Continuar?")) return;
  const city = document.getElementById("city").value.trim();
  const date = document.getElementById("event-date").value;
  clearError();
  if (!briefText) {
    showGlobalError("Describe el evento antes de planificarlo.", "brief");
    return;
  }

  const before = plan;
  startProgress();
  setLoading(true);
  await flushUpdate();  // el plan abierto queda guardado con su último cambio
  let finished = false; // true al recibir "complete" o "error"

  try {
    const response = await fetch("/plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        brief: briefText,
        city: details ? null : city,
        date: details ? null : date,
        details,
        catalog: catalogPayload(),
      }),
    });

    if (!response.ok) {
      finished = true;
      await showHttpError(response);
      return;
    }

    // Leer el stream SSE línea a línea
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });
      // Los eventos SSE se separan por \n\n
      const parts = buffer.split("\n\n");
      buffer = parts.pop(); // el último fragmento puede estar incompleto

      for (const part of parts) {
        if (!part.trim()) continue;
        for (const line of part.split("\n")) {
          if (line.startsWith("data: ")) {
            const event = JSON.parse(line.slice(6));
            if (event.type !== "step") finished = true;
            await handleEvent(event, Boolean(details));
          }
        }
      }
    }
    if (!finished) {
      showGlobalError("La conexión se cortó antes de terminar el plan. Vuelve a intentarlo.");
    }
  } catch (err) {
    console.error(err);
    showGlobalError(finished
      ? `El plan se generó, pero no se ha podido mostrar completo (${err.message}).`
      : "No se ha podido conectar con el servidor. Comprueba que la aplicación está en marcha y vuelve a intentarlo.");
  } finally {
    setLoading(false);
    if (plan === before) {
      showFailure(Boolean(details));
    } else if (document.getElementById("error-box").textContent) {  // plan nuevo, mostrado a medias
      setPlanStatus(document.getElementById("error-box").textContent, true);
    }
  }
}

/* ============================================================
   MANEJO DE EVENTOS SSE
   ============================================================ */
async function handleEvent(evt, keepEdits) {
  if (evt.type === "step") {
    renderStep(evt);
  } else if (evt.type === "complete") {
    await renderResults(evt.data, keepEdits);
  } else if (evt.type === "error") {
    showGlobalError(evt.message, evt.field);
  }
}

/* ============================================================
   PROGRESO — un paso por evento SSE
   ============================================================ */
function startProgress() {
  const progress = document.getElementById("progress");
  document.getElementById("busy-slot").append(progress);
  document.getElementById("steps").innerHTML = "";
  document.getElementById("progress-now").textContent = "Preparando el plan…";
  progress.hidden = false;
  progress.open = true;
  setView("busy");
  scrollTo(0, 0);
}

function renderStep(evt) {
  if (!STEPS[evt.agent]) return;
  const [label, inProgress] = STEPS[evt.agent];
  let step = document.getElementById(`step-${evt.agent}`);
  if (!step) {
    step = document.createElement("li");
    step.id = `step-${evt.agent}`;
    document.getElementById("steps").appendChild(step);
  }
  step.className = `is-${evt.status}`;
  step.innerHTML = `<strong>${label}</strong> <span>${escHtml(evt.message)}</span>`;
  if (evt.status === "running") document.getElementById("progress-now").textContent = `${inProgress}…`;
}

/* Al terminar, el detalle de los pasos se pliega al final del plan */
function endProgress() {
  const progress = document.getElementById("progress");
  document.getElementById("progress-now").textContent = "";
  progress.open = false;
  document.getElementById("progress-slot").append(progress);
}

/* ============================================================
   RENDERIZADO DEL PLAN
   ============================================================ */
async function renderResults(data, keepEdits) {
  await openPlan(data, keepEdits);
  endProgress();
  scrollTo(0, 0);
  document.getElementById("plan-title").focus({ preventScroll: true });
}

/* Mapa: si falla, el resto del plan se muestra igual */
function renderMap() {
  const el = document.getElementById("map");
  if (leafletMap) { leafletMap.remove(); leafletMap = null; }
  // Sin lugares que situar, el mapa no aporta nada
  const hasPoints = Object.values(plan.places).flat().some(p => p.lat && p.lon);
  document.getElementById("map-block").hidden = !hasPoints;
  if (!hasPoints) return;
  el.classList.remove("map-failed");
  el.textContent = "";
  try {
    initMap(plan.coords.lat, plan.coords.lon);
    drawMarkers();
  } catch (err) {
    console.error(err);
    el.classList.add("map-failed");
    el.textContent = "No se ha podido cargar el mapa. Los lugares siguen disponibles en las listas.";
  }
}

function initMap(lat, lon) {
  leafletMap = L.map("map", { scrollWheelZoom: false }).setView([lat, lon], 13);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    maxZoom: 19,
  }).addTo(leafletMap);
  markerLayer = L.layerGroup().addTo(leafletMap);
  const points = Object.values(plan.places).flat().filter(p => p.lat && p.lon).map(p => [p.lat, p.lon]);
  if (points.length) leafletMap.fitBounds(points, { padding: [20, 20], maxZoom: 15 });
}

/* Se redibujan al elegir, para destacar el lugar elegido */
function drawMarkers() {
  if (!leafletMap) return;
  markerLayer.clearLayers();
  for (const role of ["caterer", "venue"]) {
    for (const p of plan.places[role]) {
      if (!p.lat || !p.lon) continue;  // los añadidos a mano no tienen coordenadas
      const chosen = plan.selected[role] === p;
      const size = chosen ? 20 : 12;
      const icon = L.divIcon({
        className: "", iconSize: [size, size],
        html: `<span class="pin pin-${role}${chosen ? " is-chosen" : ""}"></span>`,
      });
      L.marker([p.lat, p.lon], { icon, title: p.name, alt: p.name, zIndexOffset: chosen ? 1000 : 0 })
        .addTo(markerLayer)
        .bindPopup(`<strong>${escHtml(p.name)}</strong><br>${escHtml(p.type)}`);
    }
  }
}

/* Revisión: lo que hay que resolver y lo que falta por confirmar */
function renderValidation(v) {
  const list = (title, items, className = "") => items.length
    ? `<h2>${title}</h2><ul class="${className}">${items.map(i => `<li>${escHtml(i)}</li>`).join("")}</ul>`
    : "";
  document.getElementById("review").innerHTML =
    list("Por resolver", v.issues, "is-issue") + list("Sugerencias", v.suggestions) + list("Por confirmar", v.pending);
}

const capitalize = text => text.charAt(0).toUpperCase() + text.slice(1);

/* ============================================================
   HELPERS UI
   ============================================================ */
function setLoading(on) {
  document.getElementById("plan-btn").disabled = on;
  document.getElementById("new-plan-btn").disabled = on;
}

/* El plan anterior, si lo hay, sigue disponible. Si la búsqueda venía de la ficha,
   el error se muestra junto a ella. */
function showFailure(fromBriefForm) {
  const error = document.getElementById("error-box");
  document.getElementById("progress").hidden = true;
  if (!fromBriefForm) {
    setView("form");
    const invalid = document.querySelector("#input-section [aria-invalid]");
    if (invalid) invalid.focus();
    else error.scrollIntoView({ block: "center" });
    return;
  }
  const message = error.textContent;
  clearError();
  setView("plan");
  setPlanStatus(message, true);
  document.getElementById("plan-status").scrollIntoView({ block: "center" });
}

const FIELD_IDS = { brief: "brief", city: "city", date: "event-date" };

/* Muestra el error junto al formulario y, si se conoce, señala el campo */
function showGlobalError(msg, field) {
  document.getElementById("error-box").textContent = msg;
  // Los pasos que quedaron a medias ya no están en curso
  document.querySelectorAll("#steps .is-running").forEach(el => el.classList.replace("is-running", "is-error"));
  document.getElementById("progress-now").textContent = "";
  const input = document.getElementById(FIELD_IDS[field]);
  if (input) {
    input.setAttribute("aria-invalid", "true");
    input.setAttribute("aria-describedby", "error-box");
    input.focus();
  }
}

function clearError() {
  document.getElementById("error-box").textContent = "";
  document.querySelectorAll("[aria-invalid]").forEach(el => {
    el.removeAttribute("aria-invalid");
    el.removeAttribute("aria-describedby");
  });
}

async function showHttpError(response) {
  if (response.status === 422) {
    const body = await response.json().catch(() => ({}));
    if (body.detail?.message) {
      showGlobalError(body.detail.message);
      return;
    }
    const field = body.detail?.[0]?.loc?.at(-1);
    const names = { brief: "la descripción", city: "la zona" };
    if (field === "date") {
      showGlobalError("La fecha no es válida.", field);
      return;
    }
    showGlobalError(`Revisa ${names[field] || "los datos"}: el valor no es válido o es demasiado largo.`, field);
  } else {
    showGlobalError(`El servidor ha devuelto un error (${response.status}). El detalle está en logs/app.log.`);
  }
}

function fmtNum(n) {
  if (n == null) return "—";
  return Number(n).toLocaleString("es-ES", { maximumFractionDigits: 0, useGrouping: "always" });
}

function escHtml(str) {
  if (str == null) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/* ============================================================
   COPY TO CLIPBOARD
   ============================================================ */
async function copyText(elementId, btn) {
  const text = document.getElementById(elementId).value;
  try {
    await navigator.clipboard.writeText(text);
    btn.textContent = "Copiado";
    setTimeout(() => { btn.textContent = "Copiar"; }, 2000);
  } catch {
    btn.textContent = "No se ha podido copiar";
    setTimeout(() => { btn.textContent = "Copiar"; }, 2000);
  }
}

/* ============================================================
   INICIO
   ============================================================ */
checkTextMode();

// Zona y fecha empiezan vacías: un valor por defecto pisaría lo escrito en el texto
(function setMinDate() {
  document.getElementById("event-date").min = new Date().toLocaleDateString("sv-SE"); // AAAA-MM-DD local
})();

// Char counter for brief textarea
const briefEl = document.getElementById("brief");
const counterEl = document.getElementById("brief-chars");
function updateCharCounter() {
  const len = briefEl.value.length;
  counterEl.textContent = len;
  const cc = counterEl.parentElement;
  cc.classList.toggle("near-limit", len >= 1600 && len < 2000);
  cc.classList.toggle("at-limit", len >= 2000);
}
briefEl.addEventListener("input", updateCharCounter);

// Permitir Ctrl+Enter para lanzar la planificación
briefEl.addEventListener("keydown", e => {
  if ((e.ctrlKey || e.metaKey) && e.key === "Enter") startPlan();
});
