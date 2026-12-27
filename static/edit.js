/* ============================================================
   PLAN EDITABLE
   El plan vigente vive aquí. Cada cambio pide al servidor que
   recalcule costes, validación y plantillas (POST /plan/update).
   ============================================================ */
let plan = null;
let optionsPromise = null;   // tipos de evento y requisitos, se piden una vez
let updateTimer = null;
let updateSeq = 0;           // descarta respuestas que llegan tarde

const SAVED_KEY = "event-planner.plan";
const SAVED_VERSION = 1;

const TEXTS = {
  agenda:     { content: "agenda-content", sub: "agenda-sub" },
  invitation: { content: "invite-content", sub: "invite-sub" },
};
const byId = id => document.getElementById(id);
const eur = n => `${fmtNum(n)}\u00a0€`;

function getOptions() {
  optionsPromise ??= fetch("/options").then(res => {
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }).catch(err => { optionsPromise = null; throw err; });
  return optionsPromise;
}

/* ── Creación ───────────────────────────────────────────────── */

/* Convierte el resultado del servidor en el plan editable. Con keepEdits (búsqueda
   desde la ficha) se conservan los precios, conceptos y lugares añadidos a mano. */
async function openPlan(data, keepEdits) {
  const options = await getOptions();
  const previous = keepEdits ? plan : null;
  clearTimeout(updateTimer);
  updateSeq++;
  // Los de las tarifas ya vienen en los resultados, si corresponden a la zona
  const isListed = (place, places) => places.some(p => p.name.toLowerCase() === place.name.toLowerCase());
  const own = (role, places) => previous
    ? previous.places[role].filter(p => p.custom && !p.saved && !isListed(p, places)) : [];
  // Lo que el usuario eligió se mantiene si sigue entre los resultados
  const keptPick = (role, places) => {
    const pick = previous?.picked[role] ? previous.selected[role] : null;
    if (!pick) return null;
    return places.find(p => pick.osm_url ? p.osm_url === pick.osm_url : isListed(pick, [p]))
      || (pick.custom && !pick.saved ? pick : null);
  };
  // "Sin decidir" también es una elección
  const undecided = role => previous?.picked[role] && !previous.selected[role];
  plan = {
    options,
    coords: data.coords,
    warnings: data.warnings,
    brief: data.brief,
    places: {
      venue: [...own("venue", data.venues), ...data.venues],
      caterer: [...own("caterer", data.restaurants), ...data.restaurants],
    },
    unavailable: { venue: data.venues_unavailable, caterer: data.restaurants_unavailable },
    selected: {
      venue: keptPick("venue", data.venues) || data.venues[0] || null,
      caterer: keptPick("caterer", data.restaurants) || (undecided("caterer") ? null
        : data.restaurants.find(p => p.name === data.caterer?.name) || null),
    },
    picked: previous?.picked || { venue: false, caterer: false },
    // Precio por proveedor: al cambiar de local no se arrastra la tarifa del anterior
    prices: previous?.prices || { venue: new Map(), caterer: new Map() },
    rates: data.rates,  // tarifas habituales al crear el plan: cambiarlas después no lo altera
    extras: previous?.extras || data.costs.extras.map(({ label, amount, per_person }) => ({ label, amount, per_person })),
    contingency: previous?.contingency ?? data.costs.contingency_pct,
    costs: data.costs,
    total: data.total_cost,
    withinBudget: data.within_budget,
    validation: data.validation,
    texts: {
      agenda: { text: data.agenda, source: data.agenda_source },
      invitation: { text: data.invitation, source: data.invitation_source },
    },
  };
  // El servidor redacta los textos con el primer local de su lista
  for (const kind of Object.keys(TEXTS)) plan.texts[kind].basis = textBasis(data.venues[0]);
  for (const role of ["venue", "caterer"]) {
    for (const { name, price } of plan.places[role]) {
      if (price && !plan.prices[role].has(name)) plan.prices[role].set(name, price);
    }
  }
  plan.touched = Boolean(previous);
  if (!previous) resetProposal();

  renderPlan();
  if (previous) await updatePlan();
  else savePlan();
}

function renderPlan() {
  setView("plan");
  closeBriefForm();
  renderBriefCard();
  renderPlaces("venue");
  renderPlaces("caterer");
  renderBudgetForm();
  renderSavedServices();
  byId("save-prices-status").textContent = "";
  renderText("agenda");
  renderText("invitation");
  renderValidation(plan.validation);
  setPlanStatus("");
  renderMap();
}

/* Con la vista oculta no se puede medir: se ajusta al volver a mostrarla */
function onPlanShown() {
  Object.values(TEXTS).forEach(t => fitHeight(byId(t.content)));
  leafletMap?.invalidateSize();
}

/* ── Último plan, guardado en este navegador ────────────────── */

function savePlan() {
  const { options, ...data } = plan;
  const perRole = build => ({ venue: build("venue"), caterer: build("caterer") });
  const saved = {
    version: SAVED_VERSION,
    plan: {
      ...data,
      selected: perRole(role => plan.places[role].indexOf(plan.selected[role])),
      prices: perRole(role => [...plan.prices[role]]),
    },
    proposal: readProposal(),
  };
  const note = byId("save-note");
  try {
    localStorage.setItem(SAVED_KEY, JSON.stringify(saved));
    note.textContent = "Guardado en este navegador hasta que prepares otro plan.";
  } catch {
    note.textContent = "Este navegador no permite guardar el plan: se perderá al recargar la página.";
  }
}

async function restorePlan() {
  let raw = null;
  try { raw = localStorage.getItem(SAVED_KEY); } catch { /* almacenamiento bloqueado */ }
  if (!raw) return;
  try {
    const saved = JSON.parse(raw);
    if (saved.version !== SAVED_VERSION) return;
    const options = await getOptions();
    if (document.body.dataset.view !== "form") return;  // ya se está preparando otro
    const perRole = build => ({ venue: build("venue"), caterer: build("caterer") });
    const data = saved.plan;
    plan = {
      ...data,
      options,
      selected: perRole(role => data.places[role][data.selected[role]] || null),
      prices: perRole(role => new Map(data.prices[role])),
    };
    writeProposal(saved.proposal);
    renderPlan();
    savePlan();
  } catch (err) {
    console.error(err);
    plan = null;
    setView("form");
    showGlobalError("No se ha podido recuperar el último plan. Recarga la página para volver a intentarlo.");
  }
}

function deletePlan() {
  if (!confirm("Se borrará este plan de este navegador. ¿Continuar?")) return;
  clearTimeout(updateTimer);
  updateSeq++;
  try { localStorage.removeItem(SAVED_KEY); } catch { /* almacenamiento bloqueado */ }
  plan = null;
  resetProposal();
  openForm();
}

const needLabels = keys => keys.map(k => plan.options.needs[k]).filter(Boolean);
const eventLabel = () => plan.options.event_types[plan.brief.event_type] || plan.options.event_types[""];
const priceOf = role => plan.prices[role].get(plan.selected[role]?.name || "") || null;
/* Datos de los que depende un texto: si cambian, el texto puede quedar desfasado */
const textBasis = (venue = plan.selected.venue) => JSON.stringify([
  plan.brief.event_type, plan.brief.city, plan.brief.date, plan.brief.guests, plan.brief.style,
  plan.brief.needs, venue?.name]);

function planPayload() {
  const { event_type, city, guests, budget, date, style, needs, raw_text, assumed } = plan.brief;
  return {
    brief: { event_type, city, guests, budget, date, style, needs, raw_text, assumed },
    venue: plan.selected.venue,
    caterer: plan.selected.caterer,
  };
}

/* ── Recálculo ──────────────────────────────────────────────── */

function scheduleUpdate(delay = 350) {
  plan.touched = true;
  savePlan();
  clearTimeout(updateTimer);
  updateTimer = setTimeout(updatePlan, delay);
}

/* Devuelve false si no se ha podido recalcular */
async function updatePlan() {
  clearTimeout(updateTimer);
  const seq = ++updateSeq;
  setPlanStatus("Recalculando…");
  try {
    const result = await postJson("/plan/update", {
      ...planPayload(),
      venue_price: priceOf("venue"),
      catering_price: priceOf("caterer"),
      venue_rate: plan.rates?.venue,
      catering_rate: plan.rates?.catering,
      extras: plan.extras.filter(e => e.label.trim()),
      contingency_pct: plan.contingency,
    });
    if (seq !== updateSeq) return true;  // hay otro recálculo más reciente en marcha
    plan.brief.date = result.date;
    plan.costs = result.costs;
    plan.total = result.total_cost;
    plan.withinBudget = result.within_budget;
    plan.validation = result.validation;
    for (const kind of Object.keys(TEXTS)) refreshText(kind, result.templates[kind]);
    renderBriefCard();
    renderTotals();
    renderValidation(plan.validation);
    setPlanStatus("");
    savePlan();
    return true;
  } catch (err) {
    if (seq !== updateSeq) return true;
    setPlanStatus(err.message, true);
    return false;
  }
}

/* POST JSON. Lanza un Error con un mensaje que se puede enseñar al usuario. */
async function postJson(url, body) {
  let response;
  try {
    response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    throw new Error("No se ha podido conectar con el servidor. Tus cambios siguen aquí; vuelve a intentarlo.");
  }
  if (response.ok) return response.json();
  const detail = (await response.json().catch(() => ({}))).detail;
  if (detail?.message) throw new Error(detail.message);
  if (response.status === 422) {
    const names = {
      guests: "los invitados", budget: "el presupuesto", city: "la zona", style: "el estilo",
      date: "la fecha", amount: "los precios", contingency_pct: "el margen para imprevistos",
      extras: "los conceptos añadidos", label: "los conceptos añadidos", name: "el nombre",
    };
    const field = detail?.[0]?.loc?.findLast(part => names[part]);
    throw new Error(`Revisa ${names[field] || "los datos"}: hay un valor que no es válido.`);
  }
  throw new Error(`El servidor ha devuelto un error (${response.status}). El detalle está en logs/app.log.`);
}

function setPlanStatus(message, isError = false) {
  const el = byId("plan-status");
  el.textContent = message;
  el.classList.toggle("is-error", isError);
}

/* ── Ficha ──────────────────────────────────────────────────── */

function renderBriefCard() {
  const b = plan.brief;
  const label = eventLabel();
  byId("plan-title").textContent = `${capitalize(label)} en ${b.city}`;
  const fact = (field, name, value) => `<div><dt>${name}</dt><dd>${escHtml(capitalize(String(value)))}${b.assumed.includes(field) ? " <em>(supuesto)</em>" : ""}</dd></div>`;
  byId("brief-facts").innerHTML = `
    ${fact("date", "Fecha", b.date)}
    ${fact("guests", "Invitados", fmtNum(b.guests))}
    ${fact("budget", "Presupuesto", eur(b.budget))}
    ${fact("style", "Estilo", b.style)}
    ${b.needs.length ? fact("needs", "Requisitos", needLabels(b.needs).join(", ")) : ""}`;
  byId("assumed-note").textContent = b.assumed.length
    ? "Los datos supuestos no estaban en el texto. Edítalos o guárdalos tal cual para confirmarlos."
    : "";
}

function openBriefForm() {
  const b = plan.brief;
  const { event_types: types, needs } = plan.options;
  byId("ed-type").innerHTML = Object.entries(types)
    .map(([key, label]) => `<option value="${key}">${escHtml(capitalize(label))}</option>`).join("");
  byId("ed-type").value = b.event_type;
  byId("ed-city").value = b.city;
  byId("ed-guests").value = b.guests;
  byId("ed-budget").value = b.budget;
  byId("ed-date").value = b.date;
  byId("ed-style").value = b.style;
  byId("ed-needs").innerHTML = Object.entries(needs).map(([key, label]) => `
    <label class="check"><input type="checkbox" value="${key}"${b.needs.includes(key) ? " checked" : ""}>
      ${escHtml(capitalize(label))}</label>`).join("");
  byId("brief-form").hidden = false;
  byId("edit-brief-btn").hidden = true;
  byId("ed-type").focus();
}

function closeBriefForm() {
  byId("brief-form").hidden = true;
  byId("edit-brief-btn").hidden = false;
}

async function saveBriefForm(event) {
  event.preventDefault();
  const before = plan.brief;
  const edited = {
    ...before,
    event_type: byId("ed-type").value,
    city: byId("ed-city").value.trim(),
    guests: Number(byId("ed-guests").value),
    budget: Number(byId("ed-budget").value),
    date: byId("ed-date").value.trim(),
    style: byId("ed-style").value.trim(),
    needs: [...byId("ed-needs").querySelectorAll("input:checked")].map(i => i.value),
    assumed: [],  // al guardar, el usuario confirma lo que ve
  };
  const needsSearch = edited.city !== before.city || edited.event_type !== before.event_type
    || [...edited.needs].sort().join() !== [...before.needs].sort().join();

  if (needsSearch) {
    const custom = Object.values(plan.texts).some(t => t.edited);
    if (custom && !confirm("Se buscarán locales nuevos y se volverán a redactar los textos que has editado. ¿Continuar?")) return;
    startPlan(edited);
    return;
  }
  plan.brief = edited;
  plan.touched = true;
  if (await updatePlan()) {
    closeBriefForm();
    byId("edit-brief-btn").focus();
  } else {
    plan.brief = before;
  }
}

/* ── Locales y catering ─────────────────────────────────────── */

/* OpenStreetMap guarda el tipo de cocina en inglés; lo que no esté aquí se muestra tal cual */
const CUISINES = {
  mediterranean: "mediterránea", spanish: "española", regional: "regional", local: "local", tapas: "tapas",
  seafood: "marisco", fish: "pescado", international: "internacional", italian: "italiana", grill: "parrilla",
  barbecue: "barbacoa", "steak house": "carnes", basque: "vasca", japanese: "japonesa", asian: "asiática",
  french: "francesa", mexican: "mexicana", vegetarian: "vegetariana", rice: "arroces", paella: "paella",
};
const cuisineLabel = value => value
  ? `cocina ${value.split(/[;,]/).map(c => CUISINES[c.trim()] || c.trim()).join(", ")}` : "";

const PLACE_UI = {
  venue: {
    list: "venues-list", none: "Sin local",
    empty: "OpenStreetMap no tiene locales adecuados en esta zona. Escribe uno que conozcas o prueba con una ciudad cercana.",
    details: p => [p.type, p.capacity && p.capacity !== "N/D" ? `aforo ${p.capacity}` : "aforo sin confirmar"],
  },
  caterer: {
    list: "restaurants-list", none: "Sin decidir",
    empty: "No se han encontrado opciones de catering con contacto. Escribe una que conozcas.",
    details: p => [p.type, cuisineLabel(p.cuisine)],
  },
};

function renderPlaces(role) {
  const ui = PLACE_UI[role];
  const list = byId(ui.list);
  const places = plan.places[role];
  list.innerHTML = "";
  if (!places.length) {
    list.innerHTML = plan.unavailable[role] ? SERVICE_DOWN_HTML : `<p class="no-results">${ui.empty}</p>`;
    return;
  }
  places.forEach((p, i) => list.appendChild(placeCard(role, p, i, ui.details(p))));
  const none = document.createElement("label");
  none.className = "place";
  none.innerHTML = `<input type="radio" name="pick-${role}"${plan.selected[role] ? "" : " checked"}> <span>${ui.none}</span>`;
  none.querySelector("input").addEventListener("change", () => selectPlace(role, null));
  list.appendChild(none);
}

function placeCard(role, p, index, details) {
  const selected = plan.selected[role] === p;
  const meta = [
    ...details,
    p.address,
    p.phone?.replaceAll(" ", "\u00a0"),
  ].filter(Boolean);
  const card = document.createElement("div");
  card.className = `place${selected ? " is-selected" : ""}`;
  card.innerHTML = `
    <input type="radio" name="pick-${role}" id="pick-${role}-${index}"${selected ? " checked" : ""}>
    <label for="pick-${role}-${index}">${escHtml(p.name)}</label>
    <span class="place-distance">${p.distance_km != null ? `${p.distance_km.toLocaleString("es-ES")}\u00a0km` : ""}</span>
    <div class="place-meta">${escHtml(meta.join(", "))}
      ${p.needs_met?.length ? `<span class="place-needs">Consta: ${escHtml(needLabels(p.needs_met).join(", "))}</span>` : ""}
    </div>
    <div class="place-links">
      ${p.website ? `<a href="${escHtml(p.website)}" target="_blank" rel="noopener noreferrer" aria-label="Web de ${escHtml(p.name)}">Web</a>` : ""}
      ${p.osm_url ? `<a href="${escHtml(p.osm_url)}" target="_blank" rel="noopener noreferrer" aria-label="${escHtml(p.name)} en OpenStreetMap">Ficha</a>` : ""}
    </div>`;
  card.querySelector("input").addEventListener("change", () => selectPlace(role, p));
  return card;
}

function selectPlace(role, place) {
  plan.selected[role] = place;
  plan.picked[role] = true;
  byId(PLACE_UI[role].list).querySelectorAll(".place").forEach((card, i) =>
    card.classList.toggle("is-selected", plan.places[role][i] === place));
  renderBudgetForm();
  drawMarkers();
  scheduleUpdate(0);
}

/* Local o catering que el usuario ya conoce y no está en la lista */
function addOwnPlace(event, role) {
  event.preventDefault();
  const input = event.target.querySelector("input");
  const name = input.value.trim();
  if (!name) { input.focus(); return; }
  const place = { name, type: "Añadido por ti", kind: "custom", needs_met: [], custom: true };
  plan.places[role] = [place, ...plan.places[role].filter(p => p.name !== name)];
  input.value = "";
  selectPlace(role, place);
  renderPlaces(role);
}

/* ── Costes ─────────────────────────────────────────────────── */

/* Campos de precio. Se redibujan solo al cambiar la estructura, para no perder
   el foco al escribir; los importes los actualiza renderTotals(). */
function renderBudgetForm() {
  const row = (id, concept, price, placeholder, extra = "", rate = null) => `
    <div class="cost-row" data-row="${id}">
      <div class="cost-concept">${concept}</div>
      <input class="cost-amount" type="number" min="0" step="any" inputmode="decimal"
        value="${price ? price.amount : ""}" placeholder="${placeholder}" aria-label="Precio">
      <select class="cost-mode" aria-label="Cómo se aplica el precio">${modeOptions((price || rate || { per_person: true }).per_person)}</select>
      <div class="cost-total"></div>
      ${extra || "<span></span>"}
    </div>`;
  const provider = (role, label) => {
    const name = plan.selected[role]?.name;
    return `${label}${name ? ` <span class="cost-name">${escHtml(name)}</span>` : ""}`;
  };

  byId("cost-rows").innerHTML =
    row("venue", provider("venue", "Local"), priceOf("venue"), "", "", plan.rates?.venue)
    + row("caterer", provider("caterer", "Catering"), priceOf("caterer"), "", "", plan.rates?.catering)
    + plan.extras.map((e, i) => row(
        `extra-${i}`,
        `<input class="cost-label" type="text" maxlength="80" value="${escHtml(e.label)}" placeholder="DJ, flores, transporte" aria-label="Concepto">`,
        e, "0", `<button type="button" class="text-btn" data-remove="${i}" aria-label="Quitar concepto">Quitar</button>`,
      )).join("");
  byId("contingency").value = plan.contingency;
  renderTotals();
}

function onCostInput(event) {
  const row = event.target.closest(".cost-row");
  if (!row) return;
  const amountText = row.querySelector(".cost-amount").value;
  const price = {
    amount: Number(amountText) || 0,
    per_person: row.querySelector(".cost-mode").value === "1",
  };
  const id = row.dataset.row;
  if (id.startsWith("extra-")) {
    Object.assign(plan.extras[Number(id.slice(6))], price, { label: row.querySelector(".cost-label").value });
  } else {
    // Sin importe se vuelve a la estimación
    const key = plan.selected[id]?.name || "";
    if (amountText === "") plan.prices[id].delete(key);
    else plan.prices[id].set(key, price);
  }
  scheduleUpdate();
}

function addExtra() {
  plan.extras.push({ label: "", amount: 0, per_person: false });
  renderBudgetForm();
  byId("cost-rows").querySelector(".cost-row:last-child .cost-label").focus();
}

function removeExtra(index) {
  plan.extras.splice(index, 1);
  renderBudgetForm();
  byId("add-extra-btn").focus();
  scheduleUpdate(0);
}

function renderTotals() {
  const { costs, total, brief } = plan;
  const rowEl = id => byId("cost-rows").querySelector(`[data-row="${id}"]`);
  const setProvider = (id, line) => {
    const el = rowEl(id);
    el.querySelector(".cost-total").textContent = eur(line.total);
    el.querySelector(".cost-amount").placeholder = line.estimated ? fmtNum(line.amount) : "";
  };
  setProvider("venue", costs.venue);
  setProvider("caterer", costs.catering);
  plan.extras.forEach((e, i) => {
    rowEl(`extra-${i}`).querySelector(".cost-total").textContent =
      e.label.trim() ? eur(e.amount * (e.per_person ? brief.guests : 1)) : "Falta el nombre";
  });
  byId("contingency-total").textContent = eur(costs.contingency);
  byId("plan-total").textContent = eur(total);
  byId("plan-budget").textContent = eur(brief.budget);

  const diff = eur(Math.abs(brief.budget - total));
  byId("budget-diff-label").textContent = plan.withinBudget ? "Disponible" : "Exceso";
  byId("budget-diff").textContent = diff;
  byId("budget-diff").classList.toggle("is-over", !plan.withinBudget);

  const estimated = costs.venue.estimated || costs.catering.estimated;
  byId("summary-label").textContent = estimated ? "Total estimado" : "Total";
  byId("summary-total").textContent = eur(total);
  byId("summary-diff").textContent = plan.withinBudget ? `Quedan ${diff}` : `${diff} por encima del presupuesto`;
  byId("summary-diff").classList.toggle("is-over", !plan.withinBudget);
}

/* ── Textos ─────────────────────────────────────────────────── */

function renderText(kind) {
  const t = plan.texts[kind];
  const area = byId(TEXTS[kind].content);
  if (area.value !== t.text) area.value = t.text;
  fitHeight(area);
  let status = t.edited ? "Editado por ti."
    : t.source === "llm" ? "Redactado por el modelo local. Revísalo antes de usarlo."
    : "Plantilla general. Revísala antes de usarla.";
  if (t.basis !== textBasis()) status += " El plan ha cambiado desde entonces: actualiza el texto o regenéralo.";
  byId(TEXTS[kind].sub).textContent = status;
}

function fitHeight(area) {
  area.style.height = "auto";
  area.style.height = `${area.scrollHeight + 2}px`;
}

/* Una plantilla sin tocar se actualiza sola; lo editado o redactado se respeta */
function refreshText(kind, template) {
  const t = plan.texts[kind];
  if (t.source === "template" && !t.edited) {
    t.text = template;
    t.basis = textBasis();
  }
  renderText(kind);
}

function onTextInput(kind) {
  const t = plan.texts[kind];
  t.text = byId(TEXTS[kind].content).value;
  t.edited = true;
  plan.touched = true;
  t.basis = textBasis();
  renderText(kind);
  savePlan();
}

async function regenerateText(kind, btn) {
  const t = plan.texts[kind];
  if (t.edited && !confirm("Se perderán los cambios que has hecho en este texto. ¿Regenerarlo?")) return;
  const current = plan, basis = textBasis();
  const area = byId(TEXTS[kind].content);
  area.readOnly = true;
  btn.disabled = true;
  btn.textContent = "Redactando…";
  try {
    const result = await postJson("/plan/text", { ...planPayload(), kind });
    if (plan === current) {
      plan.texts[kind] = { text: result.text, source: result.source, basis };
      renderText(kind);
      setPlanStatus("");
      savePlan();
    }
  } catch (err) {
    setPlanStatus(err.message, true);
  } finally {
    area.readOnly = false;
    btn.disabled = false;
    btn.textContent = "Regenerar";
  }
}

/* ── Eventos ────────────────────────────────────────────────── */
byId("brief-form").addEventListener("submit", saveBriefForm);
byId("cost-rows").addEventListener("input", onCostInput);
byId("cost-rows").addEventListener("click", e => {
  if (e.target.dataset.remove) removeExtra(Number(e.target.dataset.remove));
});
byId("contingency").addEventListener("input", e => {
  plan.contingency = Number(e.target.value) || 0;
  scheduleUpdate();
});
for (const kind of Object.keys(TEXTS)) {
  byId(TEXTS[kind].content).addEventListener("input", () => onTextInput(kind));
}
window.addEventListener("resize", () => {
  if (plan) Object.values(TEXTS).forEach(t => fitHeight(byId(t.content)));
});
