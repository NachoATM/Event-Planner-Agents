/* ============================================================
   MIS PLANES Y COPIA DE SEGURIDAD
   Cada plan ocupa su propia entrada en el almacenamiento de este
   navegador. La copia es un archivo con planes, tarifas y datos
   del negocio; al recuperarla no se borra nada de lo que ya hay.
   ============================================================ */
const PLAN_PREFIX = "event-planner.plan.";
const CURRENT_KEY = "event-planner.current";  // último plan abierto
const OLD_PLAN_KEY = "event-planner.plan";    // versiones con un solo plan
const SAVED_VERSION = 1;
const MAX_BACKUP_BYTES = 20 * 1024 * 1024;

let planSaved = true;  // false si el último guardado falló

const newPlanId = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
const validId = id => /^[\w-]{1,64}$/.test(id);
const perRole = build => ({ venue: build("venue"), caterer: build("caterer") });

/* ── Guardar y abrir ────────────────────────────────────────── */

function savePlan() {
  const { id, options, ...data } = plan;
  const saved = {
    version: SAVED_VERSION,
    saved_at: new Date().toISOString(),
    plan: {
      ...data,
      selected: perRole(role => plan.places[role].indexOf(plan.selected[role])),
      prices: perRole(role => [...plan.prices[role]]),
    },
    proposal: readProposal(),
  };
  const note = byId("save-note");
  try {
    localStorage.setItem(PLAN_PREFIX + id, JSON.stringify(saved));
    localStorage.setItem(CURRENT_KEY, id);
    planSaved = true;
    note.textContent = "Guardado en Mis planes, solo en este navegador.";
  } catch (err) {
    planSaved = false;
    note.textContent = err.name === "QuotaExceededError"
      ? "No queda espacio para guardar este plan. Descarga una copia en Mis planes y borra los que no necesites."
      : "Este navegador no permite guardar el plan: se perderá al recargar la página.";
  }
}

/* Lee un plan guardado. Lanza un error si está dañado. */
function readSaved(id) {
  const saved = JSON.parse(localStorage.getItem(PLAN_PREFIX + id));
  if (saved.version !== SAVED_VERSION) throw new Error("Versión desconocida");
  return saved;
}

/* Convierte lo guardado en el plan vigente y lo muestra. Si falla, el anterior sigue abierto. */
async function loadPlan(id) {
  const { plan: data, proposal } = readSaved(id);
  const options = await getOptions();
  const previous = plan, previousProposal = readProposal();
  try {
    plan = {
      ...data,
      id,
      options,
      selected: perRole(role => data.places[role][data.selected[role]] || null),
      prices: perRole(role => new Map(data.prices[role])),
    };
    cancelUpdate();
    writeProposal(proposal);
    renderPlan();
  } catch (err) {
    plan = previous;
    writeProposal(previousProposal);
    if (plan) renderPlan();
    throw err;
  }
  planSaved = true;
  byId("save-note").textContent = "Guardado en Mis planes, solo en este navegador.";
  byId("progress").hidden = true;  // los pasos son del plan que se preparó antes
  try { localStorage.setItem(CURRENT_KEY, id); } catch { /* almacenamiento bloqueado */ }
}

/* Al abrir la página: vuelve al último plan */
async function restorePlan() {
  try { localStorage.getItem(CURRENT_KEY); } catch { return; }  // almacenamiento bloqueado: nada que recuperar
  let connected = false;
  try {
    migrateOldPlan();
    const id = localStorage.getItem(CURRENT_KEY);
    if (!id || !localStorage.getItem(PLAN_PREFIX + id)) return;
    await getOptions();
    connected = true;
    if (document.body.dataset.view !== "form") return;  // ya se está haciendo otra cosa
    await loadPlan(id);
  } catch (err) {
    console.error(err);
    setView("form");
    showGlobalError(connected
      ? "El último plan guardado está dañado y no se puede abrir. Los demás siguen en Planes."
      : "No se ha podido conectar con el servidor. Tus planes siguen guardados; recarga la página para abrirlos.");
  }
}

/* Antes solo se guardaba un plan: pasa a ser uno más de la lista */
function migrateOldPlan() {
  const raw = localStorage.getItem(OLD_PLAN_KEY);
  if (!raw) return;
  const id = newPlanId();
  let saved = raw;  // si está dañado sale así en la lista, donde se puede borrar
  try { saved = JSON.stringify({ saved_at: new Date().toISOString(), ...JSON.parse(raw) }); } catch { /* dañado */ }
  localStorage.setItem(PLAN_PREFIX + id, saved);
  localStorage.setItem(CURRENT_KEY, id);
  localStorage.removeItem(OLD_PLAN_KEY);
}

/* El que está abierto se cierra */
function deletePlan(id = plan.id) {
  try { localStorage.removeItem(PLAN_PREFIX + id); } catch { /* almacenamiento bloqueado */ }
  if (plan?.id !== id) return;
  cancelUpdate();
  plan = null;
  resetProposal();
}

function deleteOpenPlan() {
  if (!confirm("Se borrará este plan de este navegador. ¿Continuar?")) return;
  deletePlan();
  openForm();
}

/* ── Lista ──────────────────────────────────────────────────── */

function planIds() {
  try {
    return Object.keys(localStorage).filter(key => key.startsWith(PLAN_PREFIX))
      .map(key => key.slice(PLAN_PREFIX.length)).filter(validId);
  } catch {
    return [];
  }
}

/* Lo que muestra la lista. Un plan dañado también sale, para poder borrarlo. */
function planSummary(id, options) {
  try {
    const { plan: p, proposal, saved_at } = readSaved(id);
    const type = options.event_types[p.brief.event_type] || options.event_types[""];
    return {
      id, saved_at: String(saved_at || ""),
      title: `${capitalize(type)} en ${p.brief.city}`,
      client: String(proposal["pr-client"] || "").trim(),
      facts: `${capitalize(String(p.brief.date))}, ${fmtNum(p.brief.guests)} invitados`,
      total: eur(p.total),
    };
  } catch {
    return { id, saved_at: "", title: "Plan dañado", client: "", facts: "No se puede abrir.", total: "", broken: true };
  }
}

async function openPlans() {
  await flushUpdate();  // el total de la lista debe incluir el último cambio
  byId("plans-status").textContent = "";
  openPanel("plans");
  await renderPlans();
}

async function renderPlans() {
  let options;
  try {
    options = await getOptions();
  } catch {
    byId("plans-status").textContent = "No se ha podido conectar con el servidor. Tus planes siguen guardados; recarga la página.";
    return;
  }
  const plans = planIds().map(id => planSummary(id, options))
    .sort((a, b) => b.saved_at.localeCompare(a.saved_at));
  const day = iso => {
    const date = new Date(iso);
    return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString("es-ES", { day: "numeric", month: "short", year: "numeric" });
  };
  byId("plans-empty").hidden = plans.length > 0;
  byId("plans-list").innerHTML = plans.map(p => {
    const name = escHtml([p.title, p.client].filter(Boolean).join(", "));
    return `<li class="saved-plan">
      ${p.broken ? `<strong>${name}</strong>` : `<button type="button" class="saved-plan-name" data-open="${p.id}">${name}</button>`}
      <span class="saved-plan-facts">${escHtml(p.facts)}</span>
      <span class="saved-plan-total">${escHtml(p.total)}</span>
      <span class="saved-plan-date">${p.id === plan?.id ? "Abierto" : p.saved_at ? `Guardado el ${escHtml(day(p.saved_at))}` : ""}</span>
      <button type="button" class="text-btn" data-delete="${p.id}" aria-label="Borrar ${name}">Borrar</button>
    </li>`;
  }).join("");
}

async function onPlansClick(event) {
  const { open, delete: remove } = event.target.dataset;
  if (open) {
    try {
      if (open === plan?.id) setView("plan");
      else await loadPlan(open);
      scrollTo(0, 0);
      byId("plan-title").focus({ preventScroll: true });
    } catch (err) {
      console.error(err);
      setView("plans");
      byId("plans-status").textContent = "Este plan no se puede abrir: los datos guardados están dañados.";
    }
  } else if (remove) {
    if (!confirm("Se borrará este plan de este navegador. ¿Continuar?")) return;
    deletePlan(remove);
    await renderPlans();
    byId("plans-status").textContent = "Plan borrado.";
    byId("plans-title").focus();
  }
}

/* ── Copia de seguridad ─────────────────────────────────────── */

function downloadBackup() {
  const plans = {};
  for (const id of planIds()) {
    try { plans[id] = readSaved(id); } catch { /* dañado: no serviría en la copia */ }
  }
  const backup = { app: "event-planner", version: 1, saved_at: new Date().toISOString(), plans, rates, brand };
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([JSON.stringify(backup)], { type: "application/json" }));
  link.download = `planes-y-tarifas-${new Date().toLocaleDateString("sv-SE")}.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
  const count = Object.keys(plans).length;
  byId("backup-status").textContent =
    `Copia descargada con ${count} ${count === 1 ? "plan" : "planes"}, tus tarifas y los datos de tu negocio.`;
}

async function restoreBackup(event) {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;
  const status = byId("backup-status");
  let backup;
  try {
    if (file.size > MAX_BACKUP_BYTES) throw new Error("Demasiado grande");
    backup = JSON.parse(await file.text());
    if (backup?.app !== "event-planner" || backup.version !== 1) throw new Error("Formato desconocido");
  } catch {
    status.textContent = "Ese archivo no es una copia de esta aplicación. No se ha cambiado nada.";
    return;
  }

  const result = restorePlans(backup.plans);
  const providers = restoreRates(backup.rates);
  restoreBrand(backup.brand);
  if (plan && result.restored.includes(plan.id)) {
    // Se ha recuperado una versión más reciente del plan abierto
    await loadPlan(plan.id).catch(console.error);
    setView("plans");
  }
  await renderPlans();
  const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  status.textContent = [
    `Recuperados ${count(result.restored.length, "plan", "planes")} y ${count(providers, "proveedor o servicio", "proveedores y servicios")}. Lo que ya tenías se conserva.`,
    result.invalid && `${count(result.invalid, "plan de la copia estaba dañado", "planes de la copia estaban dañados")}.`,
    result.full && "No ha cabido todo: borra planes que no necesites y repite la recuperación.",
  ].filter(Boolean).join(" ");
}

/* Añade los planes que faltan. Si uno está en los dos sitios, gana el más reciente. */
function restorePlans(plans) {
  const result = { restored: [], invalid: 0, full: false };
  for (const [id, saved] of Object.entries(plans || {})) {
    if (!validId(id) || !isPlan(saved)) { result.invalid++; continue; }
    let current = null;
    try { current = readSaved(id); } catch { /* no está o está dañado */ }
    if (current && String(current.saved_at || "") >= String(saved.saved_at || "")) continue;
    try {
      localStorage.setItem(PLAN_PREFIX + id, JSON.stringify(saved));
      result.restored.push(id);
    } catch {
      result.full = true;
      break;
    }
  }
  return result;
}

/* Comprobación mínima: lo que la pantalla del plan necesita para dibujarse */
function isPlan(saved) {
  const p = saved?.plan;
  const lists = [p?.brief?.needs, p?.brief?.assumed, p?.places?.venue, p?.places?.caterer, p?.prices?.venue,
                 p?.prices?.caterer, p?.extras, p?.costs?.extras, p?.validation?.issues, p?.validation?.suggestions,
                 p?.validation?.pending];
  return saved?.version === SAVED_VERSION && lists.every(Array.isArray)
    && typeof p.brief.city === "string" && Number.isFinite(p.total)
    && [...p.places.venue, ...p.places.caterer].every(place => typeof place?.name === "string")
    && Boolean(p.costs.venue && p.costs.catering && p.texts?.agenda && p.texts?.invitation
      && p.selected && p.picked && p.unavailable && p.coords && saved.proposal);
}

/* Devuelve cuántos proveedores se han añadido */
function restoreRates(raw) {
  const incoming = cleanRates(raw);
  let hasOwn = false;
  try { hasOwn = localStorage.getItem(RATES_KEY) !== null; } catch { /* almacenamiento bloqueado */ }
  const key = p => `${p.role} ${p.name.trim().toLocaleLowerCase("es")}`;
  const known = new Set(rates.providers.map(key));
  const added = incoming.providers.filter(p => p.name.trim() && !known.has(key(p)));
  rates = cleanRates({
    venue_rate: rates.venue_rate || incoming.venue_rate,
    catering_rate: rates.catering_rate || incoming.catering_rate,
    contingency_pct: hasOwn ? rates.contingency_pct : incoming.contingency_pct,
    providers: [...rates.providers, ...added],
  });
  saveRates();
  return added.length;
}

function restoreBrand(raw) {
  if (!raw || typeof raw !== "object") return;
  const text = (value, max) => typeof value === "string" ? value.slice(0, max) : "";
  const logo = /^data:image\/(png|jpeg|webp|svg\+xml);/.test(raw.logo) && raw.logo.length < 2 * MAX_LOGO_BYTES ? raw.logo : "";
  // Las condiciones de fábrica no cuentan como propias
  if (brand.terms === DEFAULT_TERMS && text(raw.terms, 1500)) brand.terms = text(raw.terms, 1500);
  brand.name ||= text(raw.name, 100);
  brand.contact ||= text(raw.contact, 200);
  brand.logo ||= logo;
  saveBrand();
}

/* ── Eventos ────────────────────────────────────────────────── */
byId("plans-list").addEventListener("click", onPlansClick);
byId("backup-file").addEventListener("change", restoreBackup);

restorePlan();  // necesita todos los demás scripts ya cargados
