/* ============================================================
   PROPUESTA PARA EL CLIENTE
   Documento limpio a partir del plan. Se guarda como PDF con la
   impresión del navegador. Los datos de marca se recuerdan solo
   en este navegador.
   ============================================================ */
const BRAND_KEY = "event-planner.brand";
const MAX_LOGO_BYTES = 500 * 1024;
const DEFAULT_TERMS =
  "Propuesta orientativa, sujeta a disponibilidad y a la confirmación de los precios por parte de los proveedores.";

let brand = loadBrand();
let autoTitle = "";  // último título propuesto, para no pisar uno escrito a mano
const pageTitle = document.title;

function loadBrand() {
  const empty = { name: "", contact: "", logo: "", terms: DEFAULT_TERMS };
  try {
    return { ...empty, ...JSON.parse(localStorage.getItem(BRAND_KEY)) };
  } catch {
    return empty;
  }
}

function saveBrand() {
  try {
    localStorage.setItem(BRAND_KEY, JSON.stringify(brand));
  } catch {
    byId("logo-error").textContent = "Este navegador no permite recordar tus datos; tendrás que escribirlos cada vez.";
  }
}

/* Lo propio de cada propuesta se guarda con el plan; la marca, aparte */
const PROPOSAL_FIELDS = ["pr-client", "pr-title", "pr-intro"];
const PROPOSAL_CHECKS = ["pr-show-agenda", "pr-show-costs"];

function readProposal() {
  return Object.fromEntries([
    ...PROPOSAL_FIELDS.map(id => [id, byId(id).value]),
    ...PROPOSAL_CHECKS.map(id => [id, byId(id).checked]),
    ["autoTitle", autoTitle],
  ]);
}

function writeProposal(values) {
  for (const id of PROPOSAL_FIELDS) byId(id).value = values[id];
  for (const id of PROPOSAL_CHECKS) byId(id).checked = values[id];
  autoTitle = values.autoTitle;
}

/* Un plan nuevo suele ser para otro cliente: no se arrastra nada del anterior */
function resetProposal() {
  writeProposal({ "pr-client": "", "pr-title": "", "pr-intro": "", "pr-show-agenda": true, "pr-show-costs": true, autoTitle: "" });
}

async function openProposal() {
  clearTimeout(updateTimer);
  if (!await updatePlan()) {  // la propuesta debe salir con los últimos cambios
    byId("plan-status").scrollIntoView({ block: "center" });
    return;
  }
  byId("pr-business").value = brand.name;
  byId("pr-contact").value = brand.contact;
  byId("pr-terms").value = brand.terms;
  const title = byId("pr-title");
  if (!title.value || title.value === autoTitle) {
    autoTitle = `Propuesta para tu ${eventLabel()}`;
    title.value = autoTitle;
  }
  document.body.classList.add("proposal-mode");
  byId("proposal").hidden = false;
  renderProposal();
  scrollTo(0, 0);
  byId("proposal-heading").focus();
}

function closeProposal() {
  document.body.classList.remove("proposal-mode");
  byId("proposal").hidden = true;
  document.title = pageTitle;
  onPlanShown();
  byId("proposal-btn").focus();
}

function loadLogo(event) {
  const file = event.target.files[0];
  const error = byId("logo-error");
  error.textContent = "";
  if (!file) return;
  if (!["image/png", "image/jpeg", "image/webp", "image/svg+xml"].includes(file.type) || file.size > MAX_LOGO_BYTES) {
    error.textContent = "Usa una imagen PNG, JPG, WebP o SVG de menos de 500 KB.";
    event.target.value = "";
    return;
  }
  const reader = new FileReader();
  reader.onload = () => { brand.logo = reader.result; saveBrand(); renderProposal(); };
  reader.onerror = () => { error.textContent = "No se ha podido leer la imagen."; };
  reader.readAsDataURL(file);
}

function removeLogo() {
  brand.logo = "";
  byId("pr-logo").value = "";
  saveBrand();
  renderProposal();
}

function onProposalInput() {
  brand.name = byId("pr-business").value.trim();
  brand.contact = byId("pr-contact").value.trim();
  brand.terms = byId("pr-terms").value.trim();
  saveBrand();
  savePlan();
  renderProposal();
}

/* Las líneas con hora forman una tabla y el resto se conserva como texto. Se omite
   la cabecera de la plantilla porque la propuesta ya muestra esos datos. */
function scheduleHtml(text) {
  const time = String.raw`\d{1,2}[:.]\d{2}(?:\s*h)?`;
  const timed = new RegExp(`^[^\\p{L}\\d]*(${time}(?:\\s*[-–—]\\s*${time})?)[\\s—–:-]+(.+)$`, "u");
  const rows = text.split("\n").map(line => line.trim())
    .filter(line => line && !/^Programa(:| —) | invitados$/i.test(line))
    .map(line => {
      const match = line.match(timed);
      return match
        ? `<tr><th scope="row">${escHtml(match[1])}</th><td>${escHtml(match[2])}</td></tr>`
        : `<tr><td colspan="2">${escHtml(line)}</td></tr>`;
    });
  return `<table class="sheet-schedule">${rows.join("")}</table>`;
}

function placeHtml(title, p) {
  if (!p) return "";
  // Sin teléfono ni web: el contacto con el proveedor lo lleva quien organiza
  return `<div><h3>${title}</h3><p class="sheet-place">${escHtml(p.name)}</p>
    ${p.address ? `<p>${escHtml(p.address)}</p>` : ""}</div>`;
}

function costsHtml(showBreakdown) {
  const { costs, brief, total } = plan;
  const line = (label, c) => `<tr><td>${escHtml(label)}${c.estimated ? " <em>(estimado)</em>" : ""}
      ${c.per_person ? `<small>${fmtPrice(c.amount)} × ${fmtNum(brief.guests)} invitados</small>` : ""}</td>
    <td>${eur(c.total)}</td></tr>`;
  const rows = showBreakdown ? [
    line("Local", costs.venue),
    line("Catering", costs.catering),
    ...costs.extras.map(e => line(e.label, e)),
    costs.contingency ? `<tr><td>Imprevistos (${fmtNum(costs.contingency_pct)} %)</td><td>${eur(costs.contingency)}</td></tr>` : "",
  ].join("") : "";
  const estimated = costs.venue.estimated || costs.catering.estimated;
  return `<table class="sheet-costs"><tbody>${rows}</tbody>
    <tfoot><tr><th scope="row">Total${estimated ? " estimado" : ""}</th><td>${eur(total)}</td></tr></tfoot></table>`;
}

const fmtPrice = n => `${Number(n).toLocaleString("es-ES", { maximumFractionDigits: 2 })}\u00a0€`;

function renderProposal() {
  const b = plan.brief;
  const client = byId("pr-client").value.trim();
  const title = byId("pr-title").value.trim();
  const intro = byId("pr-intro").value.trim();
  const { venue, caterer } = plan.selected;
  const today = new Date().toLocaleDateString("es-ES", { day: "numeric", month: "long", year: "numeric" });
  const places = placeHtml("Local", venue) + placeHtml("Catering", caterer);
  const fromOsm = [venue, caterer].some(p => p?.osm_url);
  const needs = needLabels(b.needs);

  byId("sheet").innerHTML = `
    <header class="sheet-head">
      <div>${brand.logo ? `<img src="${escHtml(brand.logo)}" alt="${escHtml(brand.name || "Logotipo")}">` : ""}
        ${brand.name ? `<p class="sheet-business">${escHtml(brand.name)}</p>` : ""}</div>
      <p class="sheet-date">${today}</p>
    </header>
    <h1>${escHtml(title)}</h1>
    ${client ? `<p class="sheet-client">Para ${escHtml(client)}</p>` : ""}
    ${intro ? `<p class="sheet-text">${escHtml(intro)}</p>` : ""}
    <dl class="sheet-facts">
      <div><dt>Fecha</dt><dd>${escHtml(capitalize(b.date))}</dd></div>
      <div><dt>Zona</dt><dd>${escHtml(b.city)}</dd></div>
      <div><dt>Invitados</dt><dd>${fmtNum(b.guests)}</dd></div>
      <div><dt>Estilo</dt><dd>${escHtml(capitalize(b.style))}</dd></div>
    </dl>
    ${needs.length ? `<p class="sheet-needs">Requisitos: ${escHtml(needs.join(", "))}.</p>` : ""}
    ${places ? `<section><h2>Local y catering</h2><div class="sheet-places">${places}</div></section>` : ""}
    ${byId("pr-show-agenda").checked ? `<section><h2>Programa</h2>${scheduleHtml(plan.texts.agenda.text)}</section>` : ""}
    <section class="keep"><h2>Presupuesto</h2>${costsHtml(byId("pr-show-costs").checked)}</section>
    <footer class="sheet-foot">
      ${brand.terms ? `<p class="sheet-text">${escHtml(brand.terms)}</p>` : ""}
      ${brand.contact ? `<p class="sheet-contact">${escHtml(brand.contact)}</p>` : ""}
      ${fromOsm ? `<p class="sheet-source">Datos de lugares: © colaboradores de OpenStreetMap</p>` : ""}
    </footer>`;
  byId("logo-remove").hidden = !brand.logo;
  // El navegador propone el título como nombre del PDF
  document.title = [title || "Propuesta", client].filter(Boolean).join(" - ");
  renderChecks(client);
}

/* Avisos solo para quien prepara la propuesta: no se imprimen */
function renderChecks(client) {
  const { costs, brief } = plan;
  const checks = [
    costs.venue.estimated && "El precio del local es una estimación.",
    costs.catering.estimated && "El precio del catering es una estimación.",
    !plan.withinBudget && `El total supera el presupuesto del cliente (${eur(brief.budget)}).`,
    !plan.selected.venue && "No hay local elegido.",
    brief.assumed.length && "Hay datos supuestos sin confirmar.",
    brief.date === "fecha por determinar" && "Falta la fecha.",
    byId("pr-show-agenda").checked && plan.texts.agenda.basis !== textBasis() && "El programa puede estar desfasado.",
    !brand.name && "Falta el nombre de tu negocio.",
    !client && "Falta el nombre del cliente.",
  ].filter(Boolean);
  byId("pr-checks").innerHTML = checks.length
    ? `<h2>Antes de enviarla</h2><ul>${checks.map(c => `<li>${escHtml(c)}</li>`).join("")}</ul>`
    : `<p class="note">Nada pendiente antes de enviarla.</p>`;
}

byId("proposal-form").addEventListener("input", e => {
  if (e.target.type !== "file") onProposalInput();
});
byId("proposal-form").addEventListener("submit", e => { e.preventDefault(); window.print(); });
byId("pr-logo").addEventListener("change", loadLogo);

restorePlan();  // último plan guardado: necesita todo lo anterior ya cargado
