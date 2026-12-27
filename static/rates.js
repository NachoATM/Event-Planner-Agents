/* ============================================================
   MIS TARIFAS
   Precios habituales y proveedores de quien organiza. Se guardan
   solo en este navegador y se envían al preparar cada plan; qué
   proveedores corresponden a cada evento lo decide catalog.py.
   ============================================================ */
const RATES_KEY = "event-planner.rates";
const MAX_PROVIDERS = 300;
const ROLES = { venue: "Local", caterer: "Catering", service: "Otro servicio" };

let rates = loadRates();
let viewBeforeRates = "form";

/* ── Datos ──────────────────────────────────────────────────── */

/* null si el campo está vacío o el valor no sirve */
function numberOrNull(value, min, max) {
  const n = value === "" || value == null ? NaN : Number(value);
  return Number.isFinite(n) && n >= min && n <= max ? n : null;
}

function cleanPrice(price) {
  const amount = numberOrNull(price?.amount, 0, 1e9);
  return amount === null ? null : { amount, per_person: Boolean(price.per_person) };
}

/* Deja solo valores que el servidor acepta: una tarifa mal guardada no debe impedir planificar */
function cleanRates(raw) {
  const providers = Array.isArray(raw?.providers) ? raw.providers : [];
  return {
    venue_rate: cleanPrice(raw?.venue_rate),
    catering_rate: cleanPrice(raw?.catering_rate),
    contingency_pct: numberOrNull(raw?.contingency_pct, 0, 100) ?? 10,
    providers: providers.filter(p => ROLES[p?.role]).slice(0, MAX_PROVIDERS).map(p => ({
      role: p.role,
      name: String(p.name ?? "").slice(0, 80),
      zone: String(p.zone ?? "").slice(0, 200),
      price: cleanPrice(p.price),
      per_person: Boolean(p.price ? p.price.per_person : p.per_person),  // se recuerda aunque falte el importe
      capacity: p.role === "venue" ? numberOrNull(Math.floor(p.capacity) || null, 1, 100000) : null,
      always: p.role === "service" && Boolean(p.always),
      address: String(p.address ?? "").slice(0, 200),
    })),
  };
}

function loadRates() {
  try {
    return cleanRates(JSON.parse(localStorage.getItem(RATES_KEY)));
  } catch {
    return cleanRates(null);
  }
}

/* Devuelve false si el navegador no permite guardar */
function saveRates() {
  try {
    localStorage.setItem(RATES_KEY, JSON.stringify(rates));
    return true;
  } catch {
    return false;
  }
}

/* Lo que se envía al preparar un plan: sin filas a medio escribir */
function catalogPayload() {
  const clean = cleanRates(rates);
  return { ...clean, providers: clean.providers.filter(p => p.name.trim()) };
}

/* ── Pantalla ───────────────────────────────────────────────── */

function openRates() {
  viewBeforeRates = document.body.dataset.view;
  renderRates();
  setView("rates");
  scrollTo(0, 0);
  byId("rates-title").focus();
}

function closeRates() {
  renderSavedServices();
  setView(viewBeforeRates);
  scrollTo(0, 0);
  byId("rates-btn").focus();
}

const modeOptions = perPerson => `
  <option value="1"${perPerson ? " selected" : ""}>por persona</option>
  <option value=""${perPerson ? "" : " selected"}>en total</option>`;

function renderRates() {
  for (const key of ["venue", "catering"]) {
    const rate = rates[`${key}_rate`];
    byId(`rate-${key}`).value = rate ? rate.amount : "";
    byId(`rate-${key}-mode`).innerHTML = modeOptions(rate ? rate.per_person : true);
  }
  byId("rate-contingency").value = rates.contingency_pct;
  byId("rates-back").textContent = viewBeforeRates === "plan" ? "Volver al plan" : "Volver al inicio";
  renderProviders();
}

function renderProviders() {
  const detail = p => ({
    venue: `<label class="rate-detail">Aforo <input data-field="capacity" type="number" min="1" max="100000" step="1" inputmode="numeric" value="${p.capacity ?? ""}"></label>`,
    service: `<label class="check rate-detail"><input data-field="always" type="checkbox"${p.always ? " checked" : ""}> En todos los planes</label>`,
    caterer: "<span></span>",
  }[p.role]);
  byId("provider-rows").innerHTML = rates.providers.map((p, i) => `
    <div class="rate-row" role="group" aria-label="${escHtml(p.name || "Proveedor nuevo")}" data-index="${i}">
      <select data-field="role" aria-label="Tipo">${Object.entries(ROLES).map(([key, label]) =>
        `<option value="${key}"${p.role === key ? " selected" : ""}>${label}</option>`).join("")}</select>
      <input data-field="name" type="text" maxlength="80" value="${escHtml(p.name)}" placeholder="Nombre" aria-label="Nombre">
      <input data-field="zone" type="text" maxlength="200" value="${escHtml(p.zone)}" placeholder="Cualquier zona" aria-label="Zona">
      <input class="cost-amount" data-field="amount" type="number" min="0" step="any" inputmode="decimal" value="${p.price ? p.price.amount : ""}" placeholder="Sin precio" aria-label="Precio en euros">
      <select data-field="mode" aria-label="Cómo se aplica el precio">${modeOptions(p.per_person)}</select>
      ${detail(p)}
      <button type="button" class="text-btn" data-remove-provider="${i}" aria-label="Quitar ${escHtml(p.name || "proveedor")}">Quitar</button>
    </div>`).join("");
  byId("providers-empty").hidden = rates.providers.length > 0;
  byId("providers-head").hidden = !rates.providers.length;
}

function onRatesInput(event) {
  const row = event.target.closest(".rate-row");
  if (row) {
    updateProvider(rates.providers[Number(row.dataset.index)], row, event.target);
  } else {
    for (const key of ["venue", "catering"]) {
      rates[`${key}_rate`] = cleanPrice({
        amount: byId(`rate-${key}`).value, per_person: byId(`rate-${key}-mode`).value === "1" });
    }
    rates.contingency_pct = numberOrNull(byId("rate-contingency").value, 0, 100) ?? 10;
  }
  reportSaved();
}

function updateProvider(provider, row, input) {
  const value = field => row.querySelector(`[data-field="${field}"]`)?.value;
  const field = input.dataset.field;
  if (field === "role") {
    provider.role = input.value;
    provider.always = false;
    provider.capacity = null;
    renderProviders();
    byId("provider-rows").querySelector(`[data-index="${row.dataset.index}"] [data-field="role"]`).focus();
  } else if (field === "always") {
    provider.always = input.checked;
  } else if (field === "capacity") {
    provider.capacity = numberOrNull(input.value, 1, 100000);
  } else if (field === "name" || field === "zone") {
    provider[field] = input.value;
  } else {
    provider.per_person = value("mode") === "1";
    provider.price = cleanPrice({ amount: value("amount"), per_person: provider.per_person });
  }
}

function reportSaved() {
  byId("rates-status").textContent = saveRates()
    ? "Guardado."
    : "Este navegador no permite guardar tus tarifas: se perderán al cerrar la página.";
}

function addProvider() {
  if (rates.providers.length >= MAX_PROVIDERS) {
    byId("rates-status").textContent = `Has llegado al máximo de ${MAX_PROVIDERS} proveedores.`;
    return;
  }
  const last = rates.providers.at(-1);
  rates.providers.push({
    role: last?.role || "venue", name: "", zone: "", price: null, per_person: false,
    capacity: null, always: false, address: "",
  });
  renderProviders();
  byId("provider-rows").querySelector(".rate-row:last-child [data-field=name]").focus();
}

function removeProvider(index) {
  const { name } = rates.providers[index];
  if (name && !confirm(`Se quitará «${name}» de tus tarifas. ¿Continuar?`)) return;
  rates.providers.splice(index, 1);
  renderProviders();
  reportSaved();
  byId("add-provider-btn").focus();
}

/* ── Uso desde el plan ──────────────────────────────────────── */

/* Servicios guardados que se pueden añadir como concepto */
function renderSavedServices() {
  const select = byId("saved-services");
  const services = catalogPayload().providers.filter(p => p.role === "service");
  select.hidden = !services.length;
  select.innerHTML = `<option value="">Añadir de mis tarifas…</option>` + services.map((p, i) =>
    `<option value="${i}">${escHtml([p.name, p.price && `${fmtPrice(p.price.amount)}${p.price.per_person ? " por persona" : ""}`, p.zone].filter(Boolean).join(", "))}</option>`).join("");
}

function addSavedService(event) {
  if (event.target.value === "") return;
  const p = catalogPayload().providers.filter(s => s.role === "service")[Number(event.target.value)];
  event.target.value = "";
  plan.extras.push({ label: p.name, amount: p.price?.amount ?? 0, per_person: p.per_person });
  renderBudgetForm();
  scheduleUpdate(0);
}

/* Guarda los precios que has escrito en el plan; las estimaciones, no */
function savePlanPrices() {
  const { city } = plan.brief;
  const items = ["venue", "caterer"]
    .filter(role => plan.selected[role] && priceOf(role))
    .map(role => {
      const place = plan.selected[role];
      return { role, name: place.name, zone: city, address: place.address || "",
               capacity: role === "venue" ? numberOrNull(place.capacity, 1, 100000) : null, ...priceOf(role) };
    })
    .concat(plan.extras.filter(e => e.label.trim() && e.amount > 0).map(e => ({ role: "service", name: e.label.trim(), zone: "", ...e })));
  const status = byId("save-prices-status");
  if (!items.length) {
    status.textContent = "Escribe antes algún precio: las estimaciones no se guardan.";
    return;
  }
  const key = text => text.trim().toLocaleLowerCase("es");
  for (const { role, name, zone, amount, per_person, capacity = null, address = "" } of items) {
    const price = { amount, per_person };
    const known = rates.providers.find(p => p.role === role && key(p.name) === key(name));
    if (known) {
      Object.assign(known, { price, per_person });
      // Un proveedor que ya tenías también trabaja en esta zona
      if (zone && known.zone.trim() && !known.zone.split(",").some(z => key(z) === key(zone))) known.zone += `, ${zone}`;
    } else {
      rates.providers.push({ role, name, zone, price, per_person, capacity, always: false, address });
    }
  }
  rates = cleanRates(rates);
  status.textContent = saveRates()
    ? `Guardado en Mis tarifas: ${items.map(i => i.name).join(", ")}.`
    : "Este navegador no permite guardar tus tarifas.";
  renderSavedServices();
}

/* ── Eventos ────────────────────────────────────────────────── */
byId("rates-form").addEventListener("input", onRatesInput);
byId("rates-form").addEventListener("submit", e => e.preventDefault());
byId("provider-rows").addEventListener("click", e => {
  if (e.target.dataset.removeProvider) removeProvider(Number(e.target.dataset.removeProvider));
});
byId("saved-services").addEventListener("change", addSavedService);
