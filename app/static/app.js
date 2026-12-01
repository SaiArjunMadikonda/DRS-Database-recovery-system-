"use strict";
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const NODE = { ok: "✓", failed: "✕", running: "", pending: "", skipped: "–" };
const state = { ledger: null, precheck: null, job: null, reportShown: false };
let pollTimer = null;

async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || res.statusText);
  return body;
}
const post = (path, data) => api(path, { method: "POST", body: JSON.stringify(data || {}) });
const t = (s) => new Date(s).getTime();
const hms = (iso, ms = true) => (iso ? new Date(iso).toISOString().slice(11, ms ? 23 : 19) : "–");
const epochIso = (sec) => new Date(sec * 1000).toISOString();
function toast(msg) {
  const el = $("toast"); el.textContent = msg; el.hidden = false;
  clearTimeout(toast.t); toast.t = setTimeout(() => (el.hidden = true), 4500);
}

// ---------------- header pills + rail ----------------
function pill(label, cls) { return `<span class="pill ${cls}"><i></i>${esc(label)}</span>`; }
function renderPills(o) {
  const p = o.primary, r = o.restore;
  $("pills").innerHTML =
    pill(o.docker.ok ? `Docker ${o.docker.detail}` : "Docker offline", o.docker.ok ? "on" : "off") +
    pill(`lab-primary ${p && p.exists ? p.status : "missing"}`, p && p.status === "running" ? "on" : "off") +
    pill(`lab-restore ${r && r.exists ? r.status : "not created"}`, r && r.status === "running" ? "on" : "idle");
}
function updateRail() {
  const done = {
    overview: !!state.ledger,
    timeline: !!parseTarget(),
    precheck: !!(state.precheck && state.precheck.ok),
    status: !!(state.job && state.job.status !== "running" && state.job.kind === "drill"),
    report: state.reportShown,
  };
  document.querySelectorAll("#rail a").forEach((a) => a.classList.toggle("done", done[a.dataset.step]));
}
const observer = new IntersectionObserver((entries) => {
  entries.forEach((e) => {
    if (e.isIntersecting) document.querySelectorAll("#rail a").forEach((a) => a.classList.toggle("active", a.dataset.step === e.target.id));
  });
}, { rootMargin: "-45% 0px -50% 0px" });
["overview", "timeline", "precheck", "status", "report"].forEach((id) => observer.observe($(id)));

// ---------------- A: overview ----------------
async function loadOverview() {
  let o;
  try { o = await api("/api/overview"); } catch (e) { return showBanner(`API error: ${esc(e.message)}`); }
  state.ledger = o.ledger;
  renderPills(o);
  if (!o.docker.ok) {
    showBanner(`<strong>Docker is not available.</strong> The lab runs PostgreSQL and pgBackRest in containers.
      Start Docker Desktop, then from the project folder run:<pre>docker compose up -d --build</pre>
      <span class="muted">${esc(o.docker.detail)}</span>`);
  } else if (!o.primary || o.primary.status !== "running") {
    showBanner(`<strong>lab-primary is not running.</strong> Start it with:<pre>docker compose up -d --build</pre>`);
  } else $("banner").hidden = true;

  const L = state.ledger, b = (o.backups || []).at(-1);
  const inc = L && L.events.find((e) => e.key === L.incident_key);
  const stat = (k, v, s, c, cls = "") => `<div class="stat ${cls}"><div class="k"><i style="--c:${c}"></i>${esc(k)}</div><div class="v">${esc(v)}</div><div class="s">${esc(s)}</div></div>`;
  $("facts").innerHTML =
    stat("Orders now", o.primary_count ?? "–", `${o.database} on lab-primary`, "var(--area-line)") +
    stat("Base backup", b ? hms(epochIso(b.timestamp.stop), false) : "none", b ? `${b.label} · UTC` : "create the scenario", "var(--backup)") +
    stat("Incident", inc ? `−${inc.ids.length}` : "–", inc ? `orders deleted at ${hms(inc.start, false)} UTC` : "not created yet", "var(--bad)", inc ? "alert" : "") +
    stat("Objectives", `${Math.round(o.objectives.rpo_s / 60)}m / ${Math.round(o.objectives.rto_s / 60)}m`, "RPO data loss / RTO drill time", "var(--accent)") +
    (o.quarantined && o.quarantined.length ? stat("Fault active", `${o.quarantined.length} WAL`, "segment(s) hidden in quarantine", "var(--warn)", "alert") : "");
  $("btn-scenario").disabled = !o.docker.ok || !!o.active_job;
  if (o.active_job && !pollTimer) watchJob(o.active_job);
  renderTimeline();
  updateRail();
}
function showBanner(html) { $("banner").innerHTML = `<div class="ic">!</div><div>${html}</div>`; $("banner").hidden = false; }

// ---------------- B: timeline ----------------
const G = { X0: 56, X1: 976, YT: 36, YB: 196, PIN: 236 };
function geometry() {
  const ev = state.ledger.events;
  const t0 = t(ev[0].start) - 1200, t1 = t(ev.at(-1).end) + 1200;
  const maxN = Math.max(...ev.map((e) => e.count_after)) * 1.18;
  return {
    t0, t1,
    x: (ms) => G.X0 + ((ms - t0) / (t1 - t0)) * (G.X1 - G.X0),
    y: (n) => G.YB - (n / maxN) * (G.YB - G.YT),
    ms: (vx) => t0 + ((vx - G.X0) / (G.X1 - G.X0)) * (t1 - t0),
  };
}
function countAt(ms) {
  let n = 0;
  for (const e of state.ledger.events) if (e.kind !== "marker" && t(e.end) < ms) n = e.count_after;
  return n;
}
function renderTimeline() {
  const L = state.ledger;
  if (!L) { $("tl").hidden = true; $("tl-empty").hidden = false; return; }
  $("tl").hidden = false; $("tl-empty").hidden = true;
  if (!$("target").value) $("target").value = L.suggested_target;
  const { t0, t1, x, y } = geometry();
  const ev = L.events, bk = L.backup, marker = ev.find((e) => e.kind === "marker");
  let s = "";

  // recoverable band
  const bx0 = x(t(bk.stop)), bx1 = x(t(marker.start));
  s += `<rect class="band" x="${bx0}" y="${G.YT - 14}" width="${bx1 - bx0}" height="${G.PIN - G.YT + 26}" rx="8"/>`;
  s += `<line class="band-edge" x1="${bx0}" x2="${bx0}" y1="${G.YT - 14}" y2="${G.PIN + 12}"/><line class="band-edge" x1="${bx1}" x2="${bx1}" y1="${G.YT - 14}" y2="${G.PIN + 12}"/>`;
  s += `<text x="${bx0 + 8}" y="${G.YT - 1}" style="fill:var(--accent);font-size:11px;font-weight:600">RECOVERABLE WINDOW</text>`;

  // grid + y axis
  for (const n of [0, 50, 100]) {
    s += `<line class="grid" x1="${G.X0}" x2="${G.X1}" y1="${y(n)}" y2="${y(n)}"/><text class="tick" x="${G.X0 - 10}" y="${y(n) + 4}" text-anchor="end">${n}</text>`;
  }
  // x ticks
  const step = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600].map((v) => v * 1000).find((v) => (t1 - t0) / v <= 7) || 900000;
  for (let ms = Math.ceil(t0 / step) * step; ms < t1; ms += step) {
    s += `<text class="tick" x="${x(ms)}" y="288" text-anchor="middle">${new Date(ms).toISOString().slice(11, 19)}</text>`;
  }

  // order-count step area
  const pts = [[x(t0), y(0)]];
  let cur = 0;
  for (const e of ev) {
    if (e.kind === "marker") continue;
    pts.push([x(t(e.end)), y(cur)], [x(t(e.end)), y(e.count_after)]);
    cur = e.count_after;
  }
  pts.push([x(t1), y(cur)]);
  const d = pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join("");
  s += `<path class="area" d="${d}L${x(t1)},${y(0)}L${x(t0)},${y(0)}Z"/><path class="line" d="${d}"/>`;
  for (const e of ev) {
    if (e.kind === "marker") continue;
    const cx = x(t(e.end));
    s += `<text class="count" x="${cx + 6}" y="${y(e.count_after) - 8}">${e.count_after}</text>`;
  }

  // baseline: backup + event pins
  s += `<line x1="${G.X0}" x2="${G.X1}" y1="${G.PIN}" y2="${G.PIN}" stroke="var(--line-2)" stroke-width="2"/>`;
  s += `<rect x="${x(t(bk.start))}" y="${G.PIN - 6}" width="${Math.max(6, x(t(bk.stop)) - x(t(bk.start)))}" height="12" rx="6" fill="var(--backup)"/>`;
  s += `<text class="pin-label" x="${(x(t(bk.start)) + x(t(bk.stop))) / 2}" y="${G.PIN + 26}" text-anchor="middle" style="fill:var(--backup)">base backup</text>`;
  const color = (e) => (e.kind === "delete" ? "var(--bad)" : e.kind === "marker" ? "var(--muted)" : "var(--ok)");
  for (const e of ev) {
    const cx = x(t(e.end));
    const label = e.kind === "marker" ? "marker" : e.key === "seed" ? "seed 100" : `${e.kind === "delete" ? "−" : "+"}${e.ids.length}`;
    s += `<circle cx="${cx}" cy="${G.PIN}" r="${e.kind === "delete" ? 8 : 6}" fill="${color(e)}" stroke="var(--surface-2)" stroke-width="3"><title>${esc(e.label)} · ${hms(e.end)} UTC</title></circle>`;
    s += `<text class="pin-label" x="${cx}" y="${G.PIN + 26}" text-anchor="middle" style="fill:${color(e)}">${esc(label)}</text>`;
  }

  // target needle
  const target = parseTarget();
  if (target && target >= t0 && target <= t1) {
    const nx = x(target), ny = y(countAt(target));
    s += `<line class="needle" x1="${nx}" x2="${nx}" y1="${G.YT - 6}" y2="${G.PIN + 10}"/>`;
    s += `<circle cx="${nx}" cy="${ny}" r="5.5" fill="var(--accent)" stroke="var(--surface-2)" stroke-width="2.5"/>`;
    const lx = Math.min(Math.max(nx, G.X0 + 50), G.X1 - 50);
    s += `<rect class="needle-head" x="${lx - 50}" y="${G.YT - 32}" width="100" height="22" rx="7"/>`;
    s += `<text class="needle-text" x="${lx}" y="${G.YT - 17}" text-anchor="middle">${hms(new Date(target).toISOString())}</text>`;
  }
  $("tl-svg").innerHTML = s;
  renderReadout(target);

  $("tl-table").innerHTML = `<thead><tr><th>Event</th><th>Commit window (UTC)</th><th>WAL segment</th><th class="num">Orders after</th></tr></thead><tbody>` +
    `<tr><td><span class="dot" style="--c:var(--backup)"></span>Base backup ${esc(bk.label)}</td><td class="mono">${hms(bk.start)} – ${hms(bk.stop)}</td><td class="mono">${esc(bk.archive_start)}…</td><td></td></tr>` +
    ev.map((e) => `<tr><td><span class="dot" style="--c:${color(e)}"></span>${esc(e.label)}</td><td class="mono">${hms(e.start)} – ${hms(e.end)}</td><td class="mono">${esc(e.wal_segment)}</td><td class="num">${e.kind === "marker" ? "" : e.count_after}</td></tr>`).join("") + "</tbody>";
}
function renderReadout(target) {
  const L = state.ledger, el = $("readout");
  if (!target) { el.innerHTML = `<div class="n" style="color:var(--bad)">?</div><div class="l">not a valid time</div>`; return; }
  const inside = L.events.find((e) => target >= t(e.start) && target <= t(e.end));
  const marker = L.events.find((e) => e.kind === "marker");
  const outside = target <= t(L.backup.stop) || target >= t(marker.start);
  const note = inside ? "inside an event window" : outside ? "outside recoverable window" : "orders at this point";
  el.innerHTML = `<div class="n" style="color:${inside || outside ? "var(--warn)" : "var(--ink)"}">${countAt(target)}</div><div class="l">${note}</div>`;
}
function parseTarget() { const v = Date.parse($("target").value.trim()); return Number.isNaN(v) ? null : v; }
function onTargetChange() {
  state.precheck = null;
  $("btn-drill").disabled = true; $("force-wrap").hidden = true; $("pc-plan").textContent = "";
  $("pc-list").innerHTML = `<div class="empty">Target changed. Run the pre-check.</div>`;
  renderTimeline(); updateRail();
}
// drag the needle
(() => {
  const svg = $("tl-svg");
  let dragging = false, raf = 0;
  const setFrom = (evt) => {
    if (!state.ledger) return;
    const r = svg.getBoundingClientRect();
    const { t0, t1, ms } = geometry();
    const v = Math.min(t1, Math.max(t0, ms(((evt.clientX - r.left) / r.width) * 1000)));
    $("target").value = new Date(Math.round(v)).toISOString();
    cancelAnimationFrame(raf); raf = requestAnimationFrame(onTargetChange);
  };
  svg.addEventListener("pointerdown", (e) => { dragging = true; svg.setPointerCapture(e.pointerId); setFrom(e); });
  svg.addEventListener("pointermove", (e) => dragging && setFrom(e));
  svg.addEventListener("pointerup", () => (dragging = false));
  svg.addEventListener("pointercancel", () => (dragging = false));
})();

// ---------------- C: pre-check ----------------
const checkCard = (c, cls) => `<div class="check ${cls}"><div class="ic">${cls === "ok" ? "✓" : cls === "warn" ? "!" : "✕"}</div>
  <div><span class="t">${esc(c.label)}</span><span class="d">${esc(c.detail)}</span></div></div>`;
async function runPrecheck() {
  $("btn-precheck").disabled = true;
  $("pc-list").innerHTML = `<div class="empty">Checking backups, WAL archive and destination…</div>`;
  try {
    state.precheck = await post("/api/precheck", { target: $("target").value, destination: $("dest").value });
  } catch (e) {
    $("pc-list").innerHTML = checkCard({ label: "Pre-check could not run", detail: e.message }, "bad"); return;
  } finally { $("btn-precheck").disabled = false; }
  const p = state.precheck;
  $("pc-list").innerHTML = p.checks.map((c) => checkCard(c, c.ok ? "ok" : c.overridable ? "warn" : "bad")).join("");
  $("pc-plan").innerHTML = p.plan && p.plan.expected_count != null
    ? `Expected in the recovered copy: <b>${p.plan.expected_count}</b> orders · excludes ${esc((p.plan.excluded_events || []).join(", ") || "nothing")}` : "";
  const hardFail = p.checks.some((c) => !c.ok && !c.overridable);
  const walFail = p.checks.some((c) => !c.ok && c.overridable);
  $("force-wrap").hidden = !(walFail && !hardFail);
  $("force").checked = false;
  $("btn-drill").disabled = hardFail || walFail;
  updateRail();
}
async function startDrill() {
  try {
    const { job_id } = await post("/api/drills", { target: $("target").value, destination: $("dest").value, allow_wal_gap: $("force").checked });
    location.hash = "#status";
    watchJob(job_id);
  } catch (e) { toast(e.message); }
}

// ---------------- D: status ----------------
function watchJob(id) {
  clearInterval(pollTimer);
  $("log").textContent = "";
  let since = 0;
  const tick = async () => {
    let j;
    try { j = await api(`/api/jobs/${id}?since=${since}`); } catch { return; }
    state.job = j;
    since = j.log_total;
    if (j.log.length) { $("log").textContent += j.log.join("\n") + "\n"; $("log").scrollTop = 1e9; }
    const drill = j.kind === "drill";
    $("job-title").textContent = drill ? (j.status === "running" ? "Recovery drill in progress" : "Recovery drill finished") : "Creating incident scenario";
    $("job-chip").className = `chip ${j.status}`; $("job-chip").textContent = j.status;
    $("steps").innerHTML = j.steps.map((s) => `<li class="${s.status}"><div class="node">${NODE[s.status] ?? ""}</div>
      <div class="step-t">${esc(s.label)}<span class="step-d">${esc(s.detail)}</span></div>
      <div class="step-s">${s.seconds != null ? s.seconds.toFixed(2) + "s" : ""}</div></li>`).join("") +
      (j.error ? `<li class="failed"><div class="node">!</div><div class="step-t">Error<span class="step-d">${esc(j.error)}</span></div><div></div></li>` : "");
    updateRail();
    if (j.status !== "running") {
      clearInterval(pollTimer); pollTimer = null;
      await loadOverview();
      if (drill) { await showReport(j.id); loadHistory(); location.hash = "#report"; }
      else if (j.result) { $("target").value = j.result.ledger.suggested_target; onTargetChange(); toast("Scenario recorded. Pick a target and run the pre-check."); }
    }
  };
  pollTimer = setInterval(tick, 1000); tick();
}

// ---------------- E: report ----------------
async function showReport(id) {
  let r;
  try { r = await api(`/api/reports/${id}`); } catch (e) { toast(e.message); return; }
  const ok = r.result === "successful";
  const title = { successful: "Recovery successful", failed: "Recovery failed", blocked: "Recovery blocked by pre-check" }[r.result] || r.result;
  const sub = ok ? `Restored to ${hms(r.target)} UTC from ${r.backup.label} and verified in ${r.rto.measured_s}s.`
    : (r.failure || "");
  let h = `<div class="result ${ok ? "ok" : "bad"}"><div class="badge">${ok ? "✓" : "✕"}</div>
    <div><div class="rt">${esc(title)}</div><div class="rs">${esc(sub)}</div></div>
    <div class="big"><div class="n">${r.recovered_count ?? "–"}</div><div class="l">orders recovered</div></div></div>`;
  if (r.forced_past_wal_check) h += `<div class="callout" style="margin:0 0 16px;background:var(--warn-soft);border-color:var(--warn)">Started despite a failed WAL availability check, to observe the real failure.</div>`;

  const expected = r.plan && r.plan.expected_count;
  const original = r.original_count;
  const maxN = Math.max(expected || 0, r.recovered_count || 0, original || 0, 1);
  const bar = (label, n, c) => n == null ? "" : `<div class="bar"><div class="bl"><span>${esc(label)}</span><b>${n}</b></div>
    <div class="track"><div class="fill" style="--c:${c};width:${(n / maxN) * 100}%"></div></div></div>`;
  const met = (m) => (m == null ? "" : `<span class="met ${m ? "y" : "n"}">${m ? "MET" : "MISSED"}</span>`);
  h += `<div class="report-grid"><div class="card"><h4>Record counts</h4><div class="bars">
      ${bar("Expected at target (from ledger)", expected, "var(--area-line)")}
      ${bar("Recovered copy · lab-restore", r.recovered_count, "var(--ok)")}
      ${bar("Original now · lab-primary (untouched)", original, "var(--muted)")}
    </div></div>
    <div class="card"><h4>Drill metrics</h4><dl class="kv">
      <dt>Target</dt><dd class="mono">${esc(r.target ? hms(r.target) + " UTC" : r.requested_target)}</dd>
      <dt>Backup used</dt><dd class="mono">${esc(r.backup ? r.backup.label : "–")}</dd>
      <dt>Drill time (start → verified)</dt><dd>${r.rto ? `${r.rto.measured_s}s${met(r.rto.met)}` : `${r.elapsed_s}s, not verified`}</dd>
      <dt>Data-loss window</dt><dd>${r.rpo ? `${r.rpo.data_loss_window_s}s${met(r.rpo.met)}` : "–"}</dd>
      <dt>Started / completed</dt><dd class="mono">${hms(r.started, false)} / ${hms(r.completed, false)}</dd>
    </dl></div></div>`;

  const checks = r.verification || (r.precheck && r.precheck.checks) || [];
  if (checks.length) h += `<h3 class="sub">${r.verification ? "Verification checks" : "Pre-checks"}</h3><div class="checks-grid">${checks.map((c) => checkCard(c, c.ok ? "ok" : "bad")).join("")}</div>`;
  if (r.excluded_changes && r.excluded_changes.length) {
    h += `<div class="callout"><strong>Not part of the recovered copy:</strong> changes after ${esc(hms(r.target))} UTC.<ul>` +
      r.excluded_changes.map((e) => `<li><span class="mono">${esc(hms(e.at))}</span> · ${esc(e.label)} (${e.rows} rows)${e.is_incident ? `<span class="tag">INCIDENT · correctly excluded</span>` : ""}</li>`).join("") + `</ul>`;
    if (r.needs_reconciliation && r.needs_reconciliation.length) h += `<div style="margin-top:8px">Valid later changes need separate review before reconciling: ${r.needs_reconciliation.map((x) => `${esc(x.label)} (IDs ${x.ids.join(", ")})`).join("; ")}.</div>`;
    h += `</div>`;
  }
  if (r.plan && r.plan.missing_segments && r.plan.missing_segments.length) h += `<p class="fineprint">Missing WAL at drill time: <span class="mono">${esc(r.plan.missing_segments.join(", "))}</span></p>`;
  if (r.recovery_log && r.recovery_log.length) h += `<details class="evidence" open><summary>PostgreSQL recovery log (evidence)</summary><pre>${esc(r.recovery_log.join("\n"))}</pre></details>`;
  h += `<p class="fineprint">Measured on this machine against a small fictional database. Drill time is a lab result, not a production estimate. Report ${esc(r.drill_id)}.</p>`;
  $("report-body").innerHTML = h;
  state.reportShown = true; updateRail();
}
async function loadHistory() {
  const rows = await api("/api/reports").catch(() => []);
  const color = (r) => (r === "successful" ? "var(--ok)" : r === "blocked" ? "var(--warn)" : "var(--bad)");
  $("history").innerHTML = rows.length ? `<thead><tr><th>Drill</th><th>Started</th><th>Target</th><th>Result</th><th class="num">Orders</th><th class="num">Seconds</th></tr></thead><tbody>` +
    rows.map((r) => `<tr><td><a href="#report" data-id="${esc(r.drill_id)}">${esc(r.drill_id)}</a></td><td class="mono">${hms(r.started, false)}</td><td class="mono">${hms(r.target)}</td>
      <td><span class="dot" style="--c:${color(r.result)}"></span>${esc(r.result)}${r.forced_past_wal_check ? " (forced)" : ""}</td><td class="num">${r.recovered_count ?? "–"}</td><td class="num">${r.elapsed_s}</td></tr>`).join("") + "</tbody>"
    : `<tbody><tr><td class="muted">No drills yet.</td></tr></tbody>`;
  $("history").querySelectorAll("a[data-id]").forEach((a) => (a.onclick = () => showReport(a.dataset.id)));
}

// ---------------- wiring ----------------
$("btn-scenario").onclick = async () => {
  if (!confirm("Reset the fictional orders table and replay the incident? Takes about 30-60 seconds.")) return;
  try { const { job_id } = await post("/api/scenario"); location.hash = "#status"; watchJob(job_id); } catch (e) { toast(e.message); }
};
$("btn-suggest").onclick = () => { if (state.ledger) { $("target").value = state.ledger.suggested_target; onTargetChange(); } };
$("target").oninput = onTargetChange;
$("dest").onchange = onTargetChange;
$("btn-precheck").onclick = runPrecheck;
$("force").onchange = () => { $("btn-drill").disabled = !$("force").checked; };
$("btn-drill").onclick = startDrill;
$("btn-hide").onclick = async () => {
  try { const r = await post("/api/faults/missing-wal"); $("fault-msg").textContent = `Hid WAL segment ${r.hidden}. Run the pre-check to see it detected.`; onTargetChange(); loadOverview(); }
  catch (e) { $("fault-msg").textContent = e.message; }
};
$("btn-unhide").onclick = async () => {
  try { const r = await post("/api/faults/restore-wal"); $("fault-msg").textContent = `Put back ${r.restored} segment(s).`; onTargetChange(); loadOverview(); }
  catch (e) { $("fault-msg").textContent = e.message; }
};
loadOverview();
loadHistory().then(async () => {
  const first = (await api("/api/reports").catch(() => []))[0];
  if (first) showReport(first.drill_id);
});
