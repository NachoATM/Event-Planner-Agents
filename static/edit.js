/* ============================================================
   PLAN EDITABLE
   El plan vigente vive aquí. Cada cambio pide al servidor que
   recalcule costes, validación y plantillas (POST /plan/update).
   ============================================================ */
let plan = null;
let optionsPromise = null;   // tipos de evento y requisitos, se piden una vez
let updateTimer = null;
let updateSeq = 0;           // descarta respuestas que llegan tarde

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
  const own = role => previous ? previous.places[role].filter(p => p.custom) : [];
  // Lo que el usuario eligió se mantiene si sigue entre los resultados
  const keptPick = (role, places) => {
    const pick = previous?.picked[role] ? previous.selected[role] : null;
    return pick?.custom ? pick : pick && places.find(p => p.osm_url === pick.osm_url) || null;
  };
  plan = {
    options,
    brief: data.brief,
    places: {
      venue: [...own("venue"), ...data.venues],
      caterer: [...own("caterer"), ...data.restaurants],
    },
    unavailable: { venue: data.venues_unavailable, caterer: data.restaurants_unavailable },
    selected: {
      venue: keptPick("venue", data.venues) || data.venues[0] || null,
      caterer: keptPick("caterer", data.restaurants),
    },
    picked: previous?.picked || { venue: false, caterer: false },
    // Precio por proveedor: al cambiar de local no se arrastra la tarifa del anterior
    prices: previous?.prices || { venue: new Map(), caterer: new Map() },
    extras: previous?.extras || [],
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
  plan.touched = Boolean(previous);
  if (!previous) resetProposal();

  closeBriefForm();
  renderBriefCard();
  renderPlaces("venue");
  renderPlaces("caterer");
  renderBudgetForm();
  renderTotals();
  renderText("agenda");
  renderText("invitation");
  renderValidation(plan.validation);
  setPlanStatus("");
  if (previous) await updatePlan();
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
  const chip = (field, label, value) => {
    const assumed = b.assumed.includes(field);
    return `<span class="chip${assumed ? " chip-assumed" : ""}">
      <span class="chip-label">${label}</span> ${escHtml(value)}${assumed ? " <em>supuesto</em>" : ""}</span>`;
  };
  byId("brief-chips").innerHTML = `
    ${chip("event_type", "Tipo", eventLabel())}
    ${chip("city", "Zona", b.city)}
    ${chip("guests", "Invitados", fmtNum(b.guests))}
    ${chip("budget", "Presupuesto", eur(b.budget))}
    ${chip("date", "Fecha", b.date)}
    ${chip("style", "Estilo", b.style)}
    ${b.needs.length ? chip("needs", "Requisitos", needLabels(b.needs).join(", ")) : ""}`;
  byId("assumed-note").textContent = b.assumed.length
    ? "Los datos supuestos no estaban en tu texto. Edita la ficha para confirmarlos."
    : "";
}

function openBriefForm() {
  const b = plan.brief;
  const { event_types: types, needs } = plan.options;
  byId("ed-type").innerHTML = Object.entries(types)
    .map(([key, label]) => `<option value="${key}">${escHtml(label)}</option>`).join("");
  byId("ed-type").value = b.event_type;
  byId("ed-city").value = b.city;
  byId("ed-guests").value = b.guests;
  byId("ed-budget").value = b.budget;
  byId("ed-date").value = b.date;
  byId("ed-style").value = b.style;
  byId("ed-needs").innerHTML = Object.entries(needs).map(([key, label]) => `
    <label class="check"><input type="checkbox" value="${key}"${b.needs.includes(key) ? " checked" : ""}>
      ${escHtml(label)}</label>`).join("");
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

const PLACE_UI = {
  venue: {
    list: "venues-list", none: "Sin local",
    empty: "OpenStreetMap no tiene locales adecuados en esta zona. Escribe uno que conozcas o prueba con una ciudad cercana.",
    details: p => [p.type, p.capacity && p.capacity !== "N/D" ? `Aforo: ${p.capacity}` : "Aforo sin confirmar"],
  },
  caterer: {
    list: "restaurants-list", none: "Sin decidir",
    empty: "No se han encontrado opciones de catering con contacto. Escribe una que conozcas.",
    details: p => [p.type, p.cuisine],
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
  none.className = "place-none";
  none.innerHTML = `<input type="radio" name="pick-${role}"${plan.selected[role] ? "" : " checked"}> ${ui.none}`;
  none.querySelector("input").addEventListener("change", () => selectPlace(role, null));
  list.appendChild(none);
}

function placeCard(role, p, index, details) {
  const selected = plan.selected[role] === p;
  const meta = [
    ...details,
    p.distance_km != null ? `a ${p.distance_km.toLocaleString("es-ES")} km del centro` : "",
    p.address,
    p.phone,
  ].filter(Boolean);
  const card = document.createElement("div");
  card.className = `place-card${selected ? " is-selected" : ""}`;
  card.innerHTML = `
    <label class="place-pick">
      <input type="radio" name="pick-${role}" id="pick-${role}-${index}"${selected ? " checked" : ""}>
      <span class="place-name">${escHtml(p.name)}</span>
    </label>
    <div class="place-meta">${meta.map(m => `<span>${escHtml(m)}</span>`).join("")}</div>
    ${p.needs_met?.length ? `<div class="place-needs">✓ ${escHtml(needLabels(p.needs_met).join(", "))}</div>` : ""}
    <div class="place-links">
      ${p.website ? `<a class="place-osm" href="${escHtml(p.website)}" target="_blank" rel="noopener noreferrer">Web ↗</a>` : ""}
      ${p.osm_url ? `<a class="place-osm" href="${escHtml(p.osm_url)}" target="_blank" rel="noopener noreferrer">Ver en OpenStreetMap ↗</a>` : ""}
    </div>`;
  card.querySelector("input").addEventListener("change", () => selectPlace(role, p));
  return card;
}

function selectPlace(role, place) {
  plan.selected[role] = place;
  plan.picked[role] = true;
  byId(PLACE_UI[role].list).querySelectorAll(".place-card").forEach((card, i) =>
    card.classList.toggle("is-selected", plan.places[role][i] === place));
  renderBudgetForm();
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
  const perPerson = on => `
    <option value="1"${on ? " selected" : ""}>por persona</option>
    <option value=""${on ? "" : " selected"}>en total</option>`;
  const row = (id, concept, price, placeholder, extra = "") => `
    <div class="cost-row" data-row="${id}">
      <div class="cost-concept">${concept}</div>
      <input class="cost-amount" type="number" min="0" step="any" inputmode="decimal"
        value="${price ? price.amount : ""}" placeholder="${placeholder}" aria-label="Precio">
      <select class="cost-mode" aria-label="Cómo se aplica el precio">${perPerson(price ? price.per_person : true)}</select>
      <div class="cost-total"></div>
      ${extra || "<span></span>"}
    </div>`;
  const provider = (role, label) => {
    const name = plan.selected[role]?.name;
    return `${label}${name ? `<small>${escHtml(name)}</small>` : ""}<small class="cost-flag"></small>`;
  };

  byId("cost-rows").innerHTML =
    row("venue", provider("venue", "Local"), priceOf("venue"), "Tu tarifa")
    + row("caterer", provider("caterer", "Catering"), priceOf("caterer"), "Tu tarifa")
    + plan.extras.map((e, i) => row(
        `extra-${i}`,
        `<input class="cost-label" type="text" maxlength="80" value="${escHtml(e.label)}" placeholder="Ej: DJ, flores, transporte" aria-label="Concepto">`,
        e, "0", `<button type="button" class="link-btn" data-remove="${i}" aria-label="Quitar concepto">Quitar</button>`,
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
    el.querySelector(".cost-flag").textContent = line.estimated
      ? `Estimado: ${eur(line.amount)} por persona` : "";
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

  const pct = brief.budget > 0 ? total / brief.budget * 100 : (total > 0 ? 101 : 0);
  const fill = byId("budget-fill");
  fill.className = `budget-bar-fill ${pct <= 80 ? "bar-green" : pct <= 100 ? "bar-yellow" : "bar-red"}`;
  fill.style.width = `${Math.min(pct, 100)}%`;
  const verdict = byId("budget-verdict");
  verdict.className = `budget-verdict ${plan.withinBudget ? "verdict-ok" : "verdict-bad"}`;
  verdict.textContent = plan.withinBudget
    ? `✓ Entra en el presupuesto. Quedan ${eur(brief.budget - total)}.`
    : `✗ Supera el presupuesto en ${eur(total - brief.budget)}.`;
}

/* ── Textos ─────────────────────────────────────────────────── */

function renderText(kind) {
  const t = plan.texts[kind];
  const area = byId(TEXTS[kind].content);
  if (area.value !== t.text) area.value = t.text;
  fitHeight(area);
  let status = t.edited ? "Editado por ti"
    : t.source === "llm" ? "Redactado por el modelo local"
    : "Plantilla general: revísala antes de usarla";
  if (t.basis !== textBasis()) status += " · Has cambiado datos del plan: revisa el texto o regenéralo";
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
