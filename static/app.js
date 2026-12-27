/* ============================================================
   CONFIGURACIÓN Y CONSTANTES
   ============================================================ */
const EXAMPLE_BRIEF =
  "Quiero organizar una boda de 80 personas, " +
  "presupuesto máximo de 15.000 €, estilo rústico. Me gustaría un espacio con jardín " +
  "y catering incluido si es posible.";

const AGENT_LABELS = {
  orchestrator: { icon: "◈", label: "Orquestador"   },
  parser:       { icon: "⊙", label: "Analizador"    },
  geocoder:     { icon: "◎", label: "Geocodificador" },
  venue:        { icon: "⊞", label: "Ag. Local"     },
  catering:     { icon: "⊟", label: "Ag. Catering"  },
  cost:         { icon: "⊠", label: "Ag. Costes"    },
  agenda:       { icon: "⊡", label: "Ag. Agenda"    },
  guests:       { icon: "⊢", label: "Ag. Invitados" },
  critic:       { icon: "✓", label: "Ag. Crítico"   },
};

const SERVICE_DOWN_HTML =
  `<p class="no-results">OpenStreetMap no responde ahora mismo. Vuelve a generar el plan en unos minutos.</p>`;

let leafletMap = null;

/* ============================================================
   CHEQUEO DE OLLAMA AL CARGAR
   ============================================================ */
async function checkOllama() {
  try {
    const res = await fetch("/health");
    const data = await res.json();
    const badge = document.getElementById("ollama-badge");
    if (data.ollama_available) {
      badge.textContent = `Ollama ✓  ${data.model}`;
      badge.className = "status-badge ok";
    } else {
      badge.textContent = `Ollama offline · fallback activo`;
      badge.className = "status-badge fail";
    }
  } catch {
    document.getElementById("ollama-badge").textContent = "Estado desconocido";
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
async function startPlan() {
  const briefText = document.getElementById("brief").value.trim();
  const city = document.getElementById("city").value.trim();
  const date = document.getElementById("event-date").value;
  clearError();
  if (!briefText) {
    showGlobalError("Describe el evento antes de planificarlo.", "brief");
    return;
  }

  // Reset UI
  resetUI();
  setLoading(true);
  let finished = false; // true al recibir "complete" o "error"

  try {
    const response = await fetch("/plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        brief: briefText,
        city,
        date,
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
            handleEvent(event);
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
    stopPulse();
  }
}

/* ============================================================
   MANEJO DE EVENTOS SSE
   ============================================================ */
function handleEvent(evt) {
  if (evt.type === "step") {
    renderTimelineStep(evt);
  } else if (evt.type === "complete") {
    renderResults(evt.data);
  } else if (evt.type === "error") {
    showGlobalError(evt.message, evt.field);
  }
}

/* ============================================================
   TIMELINE — un paso por evento SSE
   ============================================================ */
function renderTimelineStep(evt) {
  document.getElementById("orch-section").style.display = "";
  const timeline = document.getElementById("timeline");

  // Buscar si ya existe un paso de este agente (actualizar en lugar de duplicar)
  let existing = document.getElementById(`step-${evt.agent}`);

  if (!existing) {
    existing = document.createElement("div");
    existing.id = `step-${evt.agent}`;
    existing.className = `tl-step agent-${evt.agent} status-${evt.status}`;
    existing.style.animationDelay = "0ms";
    timeline.appendChild(existing);
  } else {
    existing.className = `tl-step agent-${evt.agent} status-${evt.status}`;
  }

  const info = AGENT_LABELS[evt.agent] || { icon: "·", label: evt.agent };
  const dataStr = formatStepData(evt.agent, evt.data);

  existing.innerHTML = `
    <div class="tl-icon">${info.icon}</div>
    <div class="tl-body">
      <div class="tl-agent">${info.label}</div>
      <div class="tl-msg">${escHtml(evt.message)}</div>
      ${dataStr ? `<div class="tl-data">${escHtml(dataStr)}</div>` : ""}
    </div>`;
}

function formatStepData(agent, data) {
  if (!data || Object.keys(data).length === 0) return "";
  const d = data;
  if (agent === "geocoder")  return `${d.lat}°N · ${d.lon}°E`;
  if (agent === "parser")    return `${d.city || "zona sin identificar"} · ${d.guests} inv. · €${fmtNum(d.budget)} · ${d.date}`;
  if (agent === "venue")     return `${d.count} locales · €${fmtNum(d.cost)} estimado`;
  if (agent === "catering")  return `${d.count} restaurantes · €${fmtNum(d.cost)} estimado`;
  if (agent === "cost")      return `Total €${fmtNum(d.total)} / €${fmtNum(d.budget)} · ${d.within_budget ? "✓ OK" : "✗ Excedido"}`;
  if (agent === "agenda")    return d.preview ? `"${d.preview}"` : "";
  if (agent === "guests")    return d.preview ? `"${d.preview}"` : "";
  if (agent === "critic")    return d.summary || "";
  return "";
}

/* ============================================================
   RENDERIZADO DE RESULTADOS FINALES
   ============================================================ */
function renderResults(data) {
  const wrapper = document.getElementById("results-wrapper");
  wrapper.style.display = "";

  renderBriefCard(data.brief);
  renderMap(data);
  renderVenues(data.venues, data.venues_unavailable);
  renderRestaurants(data.restaurants, data.restaurants_unavailable);
  renderBudget(data);
  renderText("agenda", data.agenda, data.agenda_source, "Sin programa generado");
  renderText("invite", data.invitation, data.invitation_source, "Sin invitación generada");
  renderValidation(data.validation);
  renderWarnings(data.warnings);

  // Scroll suave a los resultados
  setTimeout(() => wrapper.scrollIntoView({ behavior: "smooth", block: "start" }), 100);
}

/* Ficha del evento */
function renderBriefCard(b) {
  const chips = document.getElementById("brief-chips");
  const llmTag = b.llm_used
    ? `<span class="chip chip-llm">LLM ✓</span>`
    : `<span class="chip chip-llm" style="opacity:.6">regex fallback</span>`;
  const chip = (field, label, value) => {
    const assumed = b.assumed.includes(field);
    return `<span class="chip${assumed ? " chip-assumed" : ""}">
      <span class="chip-label">${label}</span> ${escHtml(value)}${assumed ? " <em>supuesto</em>" : ""}</span>`;
  };
  chips.innerHTML = `
    ${chip("city", "Ciudad", b.city)}
    ${chip("guests", "Invitados", fmtNum(b.guests))}
    ${chip("budget", "Presupuesto", `€${fmtNum(b.budget)}`)}
    ${chip("date", "Fecha", b.date)}
    ${chip("style", "Estilo", b.style)}
    ${llmTag}`;
  document.getElementById("assumed-note").textContent = b.assumed.length
    ? "Los datos supuestos no estaban en tu texto. Añádelos y vuelve a planificar para ajustar el plan."
    : "";
}

/* Mapa: si falla, el resto del plan se muestra igual */
function renderMap(data) {
  const el = document.getElementById("map");
  el.classList.remove("map-failed");
  try {
    initMap(data.coords.lat, data.coords.lon);
    addMapMarkers(data.venues, data.restaurants, data.coords);
  } catch (err) {
    console.error(err);
    el.classList.add("map-failed");
    el.textContent = "No se ha podido cargar el mapa. Los lugares siguen disponibles en las listas.";
  }
}

function initMap(lat, lon) {
  if (leafletMap) { leafletMap.remove(); leafletMap = null; }
  leafletMap = L.map("map").setView([lat, lon], 13);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    maxZoom: 19,
  }).addTo(leafletMap);
}

function addMapMarkers(venues, restaurants, fallbackCoords) {
  if (!leafletMap) return;
  const bounds = [];

  // Icono personalizado para locales (verde)
  const venueIcon = L.divIcon({
    html: `<div style="width:24px;height:24px;background:#2d4a2d;border:2px solid #fff;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:11px;color:white;box-shadow:0 2px 6px rgba(0,0,0,.3)">🏛</div>`,
    className: "",
    iconSize: [24, 24],
    iconAnchor: [12, 12],
  });
  // Icono para restaurantes (dorado)
  const restIcon = L.divIcon({
    html: `<div style="width:24px;height:24px;background:#c9a227;border:2px solid #fff;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:11px;color:white;box-shadow:0 2px 6px rgba(0,0,0,.3)">🍽</div>`,
    className: "",
    iconSize: [24, 24],
    iconAnchor: [12, 12],
  });

  venues.forEach(v => {
    const lat = v.lat || fallbackCoords.lat;
    const lon = v.lon || fallbackCoords.lon;
    bounds.push([lat, lon]);
    L.marker([lat, lon], { icon: venueIcon })
      .addTo(leafletMap)
      .bindPopup(`<b>${escHtml(v.name)}</b><br><i>${escHtml(v.type)}</i><br>
        <a href="${escHtml(v.osm_url)}" target="_blank" style="font-size:.75rem;color:#3d6b3d">Ver en OpenStreetMap ↗</a>`);
  });

  restaurants.forEach(r => {
    const lat = r.lat || fallbackCoords.lat;
    const lon = r.lon || fallbackCoords.lon;
    bounds.push([lat, lon]);
    L.marker([lat, lon], { icon: restIcon })
      .addTo(leafletMap)
      .bindPopup(`<b>${escHtml(r.name)}</b><br><i>${escHtml(r.cuisine)}</i><br>
        <a href="${escHtml(r.osm_url)}" target="_blank" style="font-size:.75rem;color:#c9a227">Ver en OpenStreetMap ↗</a>`);
  });

  if (bounds.length > 0) {
    leafletMap.fitBounds(bounds, { padding: [40, 40], maxZoom: 15 });
  }
}

/* Locales */
function renderVenues(venues, unavailable) {
  const list = document.getElementById("venues-list");
  list.innerHTML = "";
  if (!venues || venues.length === 0) {
    list.innerHTML = unavailable ? SERVICE_DOWN_HTML : `<p class="no-results">No se encontraron locales en OpenStreetMap para esta zona. Prueba a ampliar el radio de búsqueda (SEARCH_RADIUS_METERS en .env).</p>`;
    return;
  }
  venues.forEach(v => {
    const card = document.createElement("div");
    card.className = "place-card";
    card.innerHTML = `
      <div class="place-name">${escHtml(v.name)} <span class="source-tag">OSM</span></div>
      <div class="place-meta">
        <span>📍 ${escHtml(v.address || "—")}</span>
        ${v.capacity !== "N/D" ? `<span>👥 Aforo: ${escHtml(v.capacity)}</span>` : ""}
        ${v.phone ? `<span>📞 ${escHtml(v.phone)}</span>` : ""}
      </div>
      <a class="place-osm" href="${escHtml(v.osm_url)}" target="_blank">Verificar en OpenStreetMap ↗</a>`;
    list.appendChild(card);
  });
}

/* Restaurantes */
function renderRestaurants(restaurants, unavailable) {
  const list = document.getElementById("restaurants-list");
  list.innerHTML = "";
  if (!restaurants || restaurants.length === 0) {
    list.innerHTML = unavailable ? SERVICE_DOWN_HTML : `<p class="no-results">No se encontraron restaurantes en OpenStreetMap. Se mantiene la estimación de coste por cubierto.</p>`;
  } else {
    restaurants.forEach(r => {
      const card = document.createElement("div");
      card.className = "place-card";
      card.innerHTML = `
        <div class="place-name">${escHtml(r.name)} <span class="source-tag">OSM</span></div>
        <div class="place-meta">
          <span>🍴 ${escHtml(r.cuisine)}</span>
          <span>📍 ${escHtml(r.address || "—")}</span>
          ${r.phone ? `<span>📞 ${escHtml(r.phone)}</span>` : ""}
        </div>
        <a class="place-osm" href="${escHtml(r.osm_url)}" target="_blank">Verificar en OpenStreetMap ↗</a>`;
      list.appendChild(card);
    });
  }
}

/* Presupuesto */
function renderBudget(data) {
  const rawPct = data.budget > 0 ? data.total_cost / data.budget : 1;
  const colorClass = rawPct <= 0.8 ? "bar-green" : rawPct <= 1.0 ? "bar-yellow" : "bar-red";
  const verdictClass = data.within_budget ? "verdict-ok" : "verdict-bad";
  const verdictText = data.within_budget
    ? `✓ Dentro del presupuesto (${(rawPct * 100).toFixed(0)} % utilizado)`
    : `✗ Presupuesto excedido en €${fmtNum(data.total_cost - data.budget)} (${(rawPct * 100).toFixed(0)} %)`;

  // Bar fill: show up to 100% of the visual bar; if over budget, clip at 100% and add overflow stripe
  const barPct = Math.min(rawPct * 100, 100);
  const overflowHtml = rawPct > 1
    ? `<div class="budget-bar-overflow" title="${(rawPct * 100).toFixed(0)} % del presupuesto"></div>`
    : "";

  document.getElementById("budget-meter").innerHTML = `
    <div class="budget-amounts">
      <span>€0</span>
      <span class="budget-total">Total estimado: €${fmtNum(data.total_cost)}</span>
      <span>€${fmtNum(data.budget)}</span>
    </div>
    <div class="budget-bar-bg">
      <div class="budget-bar-fill ${colorClass}" style="width: ${barPct}%"></div>
      ${overflowHtml}
    </div>
    <div class="budget-breakdown">
      <div class="breakdown-row"><span>Local (heurístico)</span><span>€${fmtNum(data.venue_cost)}</span></div>
      <div class="breakdown-row"><span>Catering (€/cubierto × invitados)</span><span>€${fmtNum(data.catering_cost)}</span></div>
      <div class="breakdown-row"><span>Contingencia (10 %)</span><span>€${fmtNum(Math.round(data.total_cost - data.venue_cost - data.catering_cost))}</span></div>
      <div class="breakdown-row breakdown-total"><span>Total estimado</span><span>€${fmtNum(data.total_cost)}</span></div>
      <div class="breakdown-row"><span style="color:var(--ink-soft)">Presupuesto disponible</span><span>€${fmtNum(data.budget)}</span></div>
    </div>
    <div class="budget-verdict ${verdictClass}">${verdictText}</div>`;
}

/* Programa e invitación: `source` indica si los escribió el modelo o una plantilla */
function renderText(id, text, source, emptyText) {
  document.getElementById(`${id}-content`).textContent = text || emptyText;
  document.getElementById(`${id}-sub`).textContent = source === "llm"
    ? "Redactado por el modelo local"
    : "Plantilla general: revísala antes de usarla";
}

/* Validación */
function renderValidation(v) {
  if (!v || !v.status) return;
  const hasIssues = v.issues.length > 0;
  const statusClass = hasIssues ? "vs-bad" : "vs-pending";

  let issuesHtml = "";
  if (v.issues && v.issues.length > 0) {
    issuesHtml = `<p class="vs-title" style="margin-top:.75rem">Problemas detectados</p>
      <ul class="validation-list">
        ${v.issues.map(i => `<li>⚠ ${escHtml(i)}</li>`).join("")}
      </ul>`;
  }
  let pendingHtml = "";
  if (v.pending && v.pending.length > 0) {
    pendingHtml = `<p class="vs-title" style="margin-top:.75rem">Pendiente de comprobar</p>
      <ul class="validation-list">
        ${v.pending.map(p => `<li>${escHtml(p)}</li>`).join("")}
      </ul>`;
  }
  let suggestHtml = "";
  if (v.suggestions && v.suggestions.length > 0) {
    suggestHtml = `<div class="validation-suggestions">
      <p class="vs-title">Sugerencias del Agente Crítico</p>
      <ul class="validation-list">
        ${v.suggestions.map(s => `<li>→ ${escHtml(s)}</li>`).join("")}
      </ul>
    </div>`;
  }

  document.getElementById("validation-content").innerHTML = `
    <div class="validation-status ${statusClass}">${hasIssues ? "⚠" : "○"} ${escHtml(v.status)}</div>
    <p style="font-size:.85rem;color:var(--ink-mid)">${escHtml(v.summary || "")}</p>
    ${issuesHtml}
    ${suggestHtml}
    ${pendingHtml}`;
}

/* Warnings */
function renderWarnings(warnings) {
  if (!warnings || warnings.length === 0) return;
  const box = document.getElementById("warnings-box");
  box.style.display = "";
  document.getElementById("warnings-content").innerHTML =
    warnings.map(w => `<p>⚠ ${escHtml(w)}</p>`).join("");
}

/* ============================================================
   HELPERS UI
   ============================================================ */
function resetUI() {
  document.getElementById("timeline").innerHTML = "";
  document.getElementById("orch-section").style.display = "none";
  document.getElementById("results-wrapper").style.display = "none";
  document.getElementById("warnings-box").style.display = "none";
  document.getElementById("orch-pulse").style.animationPlayState = "running";
  if (leafletMap) { leafletMap.remove(); leafletMap = null; }
}

function setLoading(on) {
  const btn = document.getElementById("plan-btn");
  btn.disabled = on;
  btn.classList.toggle("loading", on);
}

function stopPulse() {
  const p = document.getElementById("orch-pulse");
  if (p) p.style.animationPlayState = "paused";
}

const FIELD_IDS = { brief: "brief", city: "city", date: "event-date" };

/* Muestra el error junto al formulario y, si se conoce, señala el campo */
function showGlobalError(msg, field) {
  document.getElementById("error-box").textContent = msg;
  // Los pasos que quedaron a medias ya no están en curso
  document.querySelectorAll(".tl-step.status-running").forEach(el =>
    el.classList.replace("status-running", "status-error"));
  const input = document.getElementById(FIELD_IDS[field]);
  if (input) {
    input.setAttribute("aria-invalid", "true");
    input.focus();
  } else {
    document.getElementById("error-box").scrollIntoView({ block: "center" });
  }
}

function clearError() {
  document.getElementById("error-box").textContent = "";
  document.querySelectorAll("[aria-invalid]").forEach(el => el.removeAttribute("aria-invalid"));
}

async function showHttpError(response) {
  if (response.status === 422) {
    const body = await response.json().catch(() => ({}));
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
  const text = document.getElementById(elementId).textContent;
  try {
    await navigator.clipboard.writeText(text);
    btn.textContent = "✓ Copiado";
    btn.classList.add("copied");
    setTimeout(() => { btn.textContent = "⎘ Copiar"; btn.classList.remove("copied"); }, 2000);
  } catch {
    btn.textContent = "Error";
    setTimeout(() => { btn.textContent = "⎘ Copiar"; }, 2000);
  }
}

/* ============================================================
   INICIO
   ============================================================ */
checkOllama();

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
