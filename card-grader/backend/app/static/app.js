"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v) => (v == null || Number.isNaN(v) ? "–" : (v < 0 ? "-$" : "$") + Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const pct = (v) => (v == null ? "–" : Math.round(v * 100) + "%");
const share = (s) => (s == null ? "–" : `${Math.round(s * 100)}/${100 - Math.round(s * 100)}`);

const images = { front: null, back: null };

async function loadHealth() {
  try {
    const h = await (await fetch("/api/health")).json();
    const parts = [
      h.ai_enabled ? `<span class="ok">AI assessment on</span>` : `<span class="warn">AI off – no Anthropic credentials; use the condition sliders</span>`,
      h.pricecharting_enabled ? `<span class="ok">Graded sales: PriceCharting</span>` : `<span class="muted">Graded prices: estimated from raw price</span>`,
    ];
    $("#status").innerHTML = parts.join(" · ");
    if (!h.ai_enabled) $("details").open = true;
  } catch (e) {
    $("#status").textContent = "Backend unreachable";
  }
}

function drawPreview(canvas, bitmap, measurement) {
  const maxW = canvas.parentElement.clientWidth - 16;
  const scale = Math.min(1, maxW / bitmap.width, 360 / bitmap.height);
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  const ctx = canvas.getContext("2d");
  ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  canvas.hidden = false;
  if (!measurement) return;
  const k = canvas.width / measurement.image_size[0];
  const box = (b, color) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.strokeRect(b[0] * k, b[1] * k, (b[2] - b[0]) * k, (b[3] - b[1]) * k);
  };
  box(measurement.card_box, "#ff4d4d");
  box(measurement.inner_box, "#3da5ff");
}

function setupUpload(name) {
  const input = $(`input[name=${name}]`);
  input.addEventListener("change", async () => {
    const file = input.files[0];
    const label = input.closest(".drop");
    const canvas = $("canvas", label);
    if (!file) { canvas.hidden = true; images[name] = null; return; }
    try {
      images[name] = await createImageBitmap(file);
      drawPreview(canvas, images[name], null);
      label.classList.add("has-image");
    } catch (e) {
      images[name] = null; // e.g. HEIC the browser can't decode; the server may still read it
      label.classList.add("has-image");
      $(".drop-label", label).textContent = `${name === "front" ? "Front" : "Back"}: ${file.name}`;
    }
  });
}

function setupSliders() {
  $$("input[type=range]").forEach((r) => {
    const out = $(`output[data-for=${r.name}]`);
    r.addEventListener("input", () => { r.dataset.auto = "0"; out.textContent = r.value; });
  });
  $("#reset-sliders").addEventListener("click", () => {
    $$("input[type=range]").forEach((r) => { r.dataset.auto = "1"; $(`output[data-for=${r.name}]`).textContent = "auto"; });
  });
}

function buildForm() {
  const fd = new FormData($("#form"));
  $$("input[type=range]").forEach((r) => { if (r.dataset.auto === "1") fd.delete(r.name); });
  fd.set("use_ai", $("input[name=use_ai]").checked ? "true" : "false");
  for (const key of ["raw_price", "back"]) {
    const v = fd.get(key);
    if (v === "" || (v instanceof File && !v.name)) fd.delete(key);
  }
  return fd;
}

function renderVerdict(r) {
  const v = r.valuation;
  const el = $("#verdict");
  if (!v) {
    el.className = "panel verdict neutral";
    el.innerHTML = `<h2>Grades estimated – no price found</h2><p>Add the card name, set and number (or a raw price) to get values and a recommendation.</p>`;
    return;
  }
  const rec = v.recommendation;
  el.className = "panel verdict " + (v.recommended_service ? "good" : "neutral");
  el.innerHTML = `<div class="verdict-head">${esc(rec.verdict)}</div><p>${esc(rec.detail)}</p>`;
}

function renderCard(r) {
  const c = r.card;
  const m = c.match;
  const id = c.identified;
  const ai = c.ai_identity;
  let html = `<h2>Card</h2><div class="card-row">`;
  if (m && m.image) html += `<img class="ref" src="${esc(m.image)}" alt="Reference image">`;
  html += `<div><div class="card-name">${esc(m ? m.name : id.name || "Unknown card")}</div>`;
  if (m) {
    html += `<div>${esc(m.set_name)} · #${esc(m.number)}${m.printed_total ? "/" + esc(m.printed_total) : ""} · ${esc(m.rarity || "")} · ${esc(m.release_year || "")}</div>`;
    const variants = Object.entries(m.variants || {}).map(([k, p]) => `${esc(k)} ${money(p)}`).join(" · ");
    if (variants) html += `<div class="muted">TCGplayer market: ${variants}</div>`;
    if (m.tcgplayer_url) html += `<a href="${esc(m.tcgplayer_url)}" target="_blank" rel="noopener">TCGplayer listing</a>`;
  } else if (id.name) {
    html += `<div class="muted">No catalogue match for “${esc([id.name, id.set_name, id.card_number].filter(Boolean).join(" "))}”.</div>`;
  }
  if (ai) html += `<div class="muted small">AI read: ${esc([ai.name, ai.set_name, ai.card_number, ai.variant, ai.language, ai.year].filter(Boolean).join(" · "))} (confidence ${pct(ai.confidence)})</div>`;
  if (c.other_matches && c.other_matches.length) {
    html += `<div class="muted small">Not right? Other matches: ${c.other_matches.map((o) => `${esc(o.name)} – ${esc(o.set_name)} #${esc(o.number)}`).join("; ")}. Enter the set/number to pick one.</div>`;
  }
  html += `</div></div>`;
  $("#card-panel").innerHTML = html;
}

function bar(label, value, sigma, source) {
  const w = Math.max(0, Math.min(100, (value / 10) * 100));
  return `<div class="attr"><span>${label}</span><div class="meter"><div style="width:${w}%"></div></div>
    <b>${value.toFixed(1)}</b><span class="muted small">±${sigma.toFixed(1)} · ${esc(source)}</span></div>`;
}

function renderCondition(r) {
  const c = r.condition;
  const cen = c.centering;
  const fm = cen.front_measurement;
  const bm = cen.back_measurement;
  let html = `<h2>Condition estimate</h2>`;
  html += bar("Corners", c.corners, c.sigma.corners, c.sources.corners);
  html += bar("Edges", c.edges, c.sigma.edges, c.sources.edges);
  html += bar("Surface", c.surface, c.sigma.surface, c.sources.surface);
  html += `<div class="centering"><div><b>Front centering</b> ${share(cen.front_worst_share)} worst axis <span class="muted small">(${esc(cen.front_source)})</span>`;
  if (fm) html += `<div class="small">L/R ${esc(fm.lr_label)} · T/B ${esc(fm.tb_label)} · measurement confidence ${pct(fm.confidence)}</div>`;
  html += `</div><div><b>Back centering</b> ${cen.back_worst_share ? share(cen.back_worst_share) : "not measured"} <span class="muted small">(${esc(cen.back_source)})</span>`;
  if (bm) html += `<div class="small">L/R ${esc(bm.lr_label)} · T/B ${esc(bm.tb_label)} · confidence ${pct(bm.confidence)}</div>`;
  html += `</div></div><p class="muted small">Red box = card edge, blue box = inner frame used for centering (drawn on your photos above).</p>`;
  const ai = c.ai;
  if (ai) {
    html += `<div class="notes"><div><b>Corners:</b> ${esc(ai.corners.notes)}</div><div><b>Edges:</b> ${esc(ai.edges.notes)}</div><div><b>Surface:</b> ${esc(ai.surface.notes)}</div>`;
    if (ai.defects.length) {
      html += `<ul class="defects">${ai.defects.map((d) => `<li class="sev-${esc(d.severity)}">${esc(d.side)} · ${esc(d.location)}: ${esc(d.kind)} <span class="muted">(${esc(d.severity)})</span></li>`).join("")}</ul>`;
    }
    if (ai.authenticity_concerns.length) html += `<div class="warn"><b>Authenticity concerns:</b> ${ai.authenticity_concerns.map(esc).join("; ")}</div>`;
    if (ai.image_issues.length) html += `<div class="muted small">Photo issues: ${ai.image_issues.map(esc).join("; ")}</div>`;
    html += `<div class="muted small">${esc(ai.overall_notes)} (photo quality ${esc(ai.image_quality)}, uncertainty ${esc(ai.uncertainty)})</div></div>`;
  }
  $("#condition-panel").innerHTML = html;
}

function renderGrades(r) {
  const order = ["PSA", "CGC", "BGS", "SGC", "TAG"];
  $("#grades").innerHTML = order.map((svc) => {
    const g = r.grades[svc];
    const rows = g.distribution.map((d) => `<div class="dist-row"><span class="lab">${esc(d.label)}</span>
      <div class="dist-bar"><div style="width:${Math.max(1, d.prob * 100)}%"></div></div><span class="p">${pct(d.prob)}</span></div>`).join("");
    let extra = "";
    if (g.subgrades) extra = `<div class="small muted">Sub-grades: Cen ${g.subgrades.centering} · Cor ${g.subgrades.corners} · Edg ${g.subgrades.edges} · Sur ${g.subgrades.surface}</div>`;
    if (g.score_estimate) extra = `<div class="small muted">≈ TAG score ${g.score_estimate}/1000</div>`;
    return `<div class="grade-card"><div class="grade-head"><b>${svc}</b><span class="big">${esc(g.most_likely)}</span></div>
      <div class="small">Point estimate ${esc(g.point_estimate)} · Gem 10 chance ${pct(g.p_gem)}</div>${rows}${extra}</div>`;
  }).join("");
}

function renderValue(r) {
  const v = r.valuation;
  if (!v) { $("#value-table").innerHTML = `<p class="muted">No price data.</p>`; $("#price-note").textContent = ""; return; }
  const raw = v.raw;
  let html = `<div class="raw-line">Raw (ungraded): NM market ${money(raw.near_mint_market_price)} · your card ≈ <b>${esc(raw.estimated_condition)}</b>
    → ${money(raw.estimated_raw_value)} (${money(raw.net_after_selling_fees)} after selling fees)</div>`;
  html += `<table><thead><tr><th>Service</th><th>Tier</th><th>Turnaround</th><th>Cost/card</th><th>Likely grade</th>
    <th>Expected sale</th><th>Gain vs raw</th><th>Risk of loss</th></tr></thead><tbody>`;
  for (const o of v.options) {
    const t = o.tier || {};
    const days = t.turnaround_days ? `${t.turnaround_days[0]}–${t.turnaround_days[1]} days` : "–";
    const flag = t.status === "verify" ? ` <span class="badge" title="${esc(t.note || "")}">verify</span>` : "";
    const best = v.recommended_service === o.service ? ' class="best"' : "";
    html += `<tr${best}><td><b>${o.service}</b></td><td>${esc(t.name || "–")}${flag}</td><td>${days}</td>
      <td>${money(o.total_cost)}<div class="muted small">${money(o.grading_fee)} + ${money(o.shipping_per_card)} ship</div></td>
      <td>${esc(o.most_likely_grade)}<div class="muted small">${money(o.most_likely_grade_price)}</div></td>
      <td>${money(o.expected_sale_price)}</td>
      <td class="${o.expected_gain_vs_raw >= 0 ? "pos" : "neg"}">${money(o.expected_gain_vs_raw)}</td>
      <td>${pct(o.probability_of_loss)}</td></tr>`;
  }
  html += `</tbody></table>`;
  html += `<details class="ladders"><summary>Estimated sale price by grade</summary>${v.options.map((o) =>
    `<div class="ladder"><b>${o.service}</b> ${Object.entries(o.price_table).map(([k, p]) => `<span>${esc(k)}: ${money(p)}</span>`).join("")}</div>`).join("")}</details>`;
  $("#value-table").innerHTML = html;
  $("#price-note").textContent = `Raw price: ${raw.price_source || "–"}. Graded prices: ${v.price_source === "pricecharting"
    ? "PriceCharting recent sales (other grades/services scaled from them)"
    : "estimated from the raw price with typical 2026 Pokémon graded premiums – treat as rough"}. Expected values weight each grade by its probability; "risk of loss" is the chance the graded card nets less than selling raw.`;
}

function renderWarnings(r) {
  const p = $("#warnings-panel");
  if (!r.warnings.length) { p.hidden = true; return; }
  p.hidden = false;
  p.innerHTML = `<h2>Notes</h2><ul>${r.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>`;
}

function render(r) {
  $("#results").hidden = false;
  renderVerdict(r);
  renderCard(r);
  renderCondition(r);
  renderGrades(r);
  renderValue(r);
  renderWarnings(r);
  $("#disclaimer").textContent = r.disclaimer;
  const cen = r.condition.centering;
  if (images.front) drawPreview($("#drop-front canvas"), images.front, cen.front_measurement);
  if (images.back) drawPreview($("#drop-back canvas"), images.back, cen.back_measurement);
  $("#results").scrollIntoView({ behavior: "smooth", block: "start" });
}

async function submit(ev) {
  ev.preventDefault();
  const btn = $("#submit");
  btn.disabled = true;
  const useAi = $("input[name=use_ai]").checked;
  btn.textContent = useAi ? "Analyzing… (AI review takes up to a minute)" : "Analyzing…";
  try {
    const resp = await fetch("/api/analyze", { method: "POST", body: buildForm() });
    const data = await resp.json();
    if (!resp.ok) throw new Error(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail));
    render(data);
  } catch (e) {
    alert("Analysis failed: " + e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Estimate grade & value";
  }
}

setupUpload("front");
setupUpload("back");
setupSliders();
$("#form").addEventListener("submit", submit);
loadHealth();
