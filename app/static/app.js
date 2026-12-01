"use strict";
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const ICON = { ok: "✓", failed: "✗", bad: "✗", running: "…", pending: "○", skipped: "–", warn: "!" };
let ledger = null, lastPrecheck = null, pollTimer = null;

async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || res.statusText);
  return body;
}
const post = (path, data) => api(path, { method: "POST", body: JSON.stringify(data || {}) });

function hhmmss(iso) { // "10:04:59.512"
  if (!iso) return "–";
  const d = new Date(iso);
  return d.toISOString().slice(11, 23);
}
function epochIso(sec) { return new Date(sec * 1000).toISOString(); }

// ---------------- A: overview ----------------
async function loadOverview() {
  let o;
  try { o = await api("/api/overview"); } catch (e) { return showBanner(`API error: ${esc(e.message)}`); }
  ledger = o.ledger;
  if (!o.docker.ok) {
    showBanner(`<strong>Docker is not available.</strong> The lab needs Docker to run PostgreSQL and pgBackRest.
      Install Docker Desktop, then from the project folder run:<pre>docker compose up -d --build</pre>
      <span class="muted">${esc(o.docker.detail)}</span>`);
  } else if (!o.primary || o.primary.status !== "running") {
    showBanner(`<strong>lab-primary is not running.</strong> Start it with:<pre>docker compose up -d --build</pre>`);
  } else $("banner").hidden = true;

  const b = (o.backups || []).at(-1);
  const inc = ledger && ledger.events.find((e) => e.key === ledger.incident_key);
  const facts = [
    ["Demo database", o.database],
    ["Original instance", o.primary ? `${o.primary.status}${o.primary_count != null ? ` · ${o.primary_count} orders` : ""}` : "–"],
    ["Latest base backup", b ? `${hhmmss(epochIso(b.timestamp.stop))} UTC · ${b.label}` : "none"],
    ["Incident", inc ? `${inc.ids.length} records deleted at ${hhmmss(inc.start)} UTC` : "not created yet"],
    ["Restore instance", o.restore && o.restore.exists ? `lab-restore · ${o.restore.status}` : "none (created per drill)"],
    ["Objectives", `RPO ${o.objectives.rpo_s}s · RTO ${o.objectives.rto_s}s`],
  ];
  if (o.quarantined && o.quarantined.length) facts.push(["Fault active", `${o.quarantined.length} WAL segment(s) hidden`]);
  $("facts").innerHTML = facts.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("");
  $("btn-scenario").disabled = !o.docker.ok || !!o.active_job;
  if (o.active_job && !pollTimer) watchJob(o.active_job);
  renderTimeline();
}
function showBanner(html) { $("banner").innerHTML = html; $("banner").hidden = false; }

// ---------------- B: timeline ----------------
const COLOR = { insert: "var(--ok)", delete: "var(--bad)", marker: "var(--muted)", backup: "var(--accent)" };
function renderTimeline() {
  if (!ledger) { $("tl").hidden = true; $("tl-empty").hidden = false; return; }
  $("tl").hidden = false; $("tl-empty").hidden = true;
  const ev = ledger.events, bk = ledger.backup;
  const t = (s) => new Date(s).getTime();
  const t0 = t(ev[0].start) - 1500, t1 = t(ev.at(-1).end) + 1500;
  const X0 = 30, X1 = 970, Y = 120;
  const x = (ms) => X0 + ((ms - t0) / (t1 - t0)) * (X1 - X0);
  const marker = ev.find((e) => e.kind === "marker");
  let svg = `<rect class="band" x="${x(t(bk.stop))}" y="40" width="${x(t(marker.start)) - x(t(bk.stop))}" height="160" rx="4"/>`;
  svg += `<line class="axis" x1="${X0}" x2="${X1}" y1="${Y}" y2="${Y}"/>`;
  const step = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600].map((x) => x * 1000).find((x) => (t1 - t0) / x <= 8) || 900000;
  for (let ms = Math.ceil(t0 / step) * step; ms < t1; ms += step) {
    svg += `<text class="tick" x="${x(ms)}" y="222" text-anchor="middle">${new Date(ms).toISOString().slice(11, 19)}</text>`;
  }
  svg += `<rect x="${x(t(bk.start))}" y="${Y - 7}" width="${Math.max(4, x(t(bk.stop)) - x(t(bk.start)))}" height="14" rx="3" fill="${COLOR.backup}"/>`;
  svg += `<text x="${x(t(bk.stop))}" y="${Y + 34}" text-anchor="middle">backup done</text>`;
  ev.forEach((e, i) => {
    const cx = x(t(e.end)), up = i % 2 === 0;
    const label = e.kind === "marker" ? "marker" : e.key === "seed" ? "100 orders" :
      `${e.kind === "delete" ? "−" : "+"}${e.ids.length} → ${e.count_after}`;
    svg += `<line x1="${cx}" x2="${cx}" y1="${Y}" y2="${up ? 62 : 172}" stroke="${COLOR[e.kind]}" stroke-width="1.5"/>`;
    svg += `<circle cx="${cx}" cy="${Y}" r="6" fill="${COLOR[e.kind]}"/>`;
    svg += `<text x="${cx}" y="${up ? 54 : 188}" text-anchor="middle" font-weight="600">${esc(label)}</text>`;
  });
  const target = parseTarget();
  if (target && target >= t0 && target <= t1) {
    svg += `<line class="target" x1="${x(target)}" x2="${x(target)}" y1="30" y2="205"/>`;
    svg += `<text x="${x(target)}" y="24" text-anchor="middle" fill="var(--accent)">target</text>`;
  }
  const el = $("tl-svg");
  el.innerHTML = svg;
  el.onclick = (evt) => {
    const r = el.getBoundingClientRect();
    const vx = ((evt.clientX - r.left) / r.width) * 1000;
    const ms = t0 + ((vx - X0) / (X1 - X0)) * (t1 - t0);
    $("target").value = new Date(Math.round(ms)).toISOString();
    onTargetChange();
  };
  $("tl-table").innerHTML = `<thead><tr><th>Event</th><th>Commit window (UTC)</th><th>WAL segment</th><th class="num">Orders after</th></tr></thead><tbody>` +
    `<tr><td>Base backup ${esc(bk.label)}</td><td class="mono">${hhmmss(bk.start)} – ${hhmmss(bk.stop)}</td><td class="mono">${esc(bk.archive_start)}…</td><td></td></tr>` +
    ev.map((e) => `<tr><td>${esc(e.label)}</td><td class="mono">${hhmmss(e.start)} – ${hhmmss(e.end)}</td><td class="mono">${esc(e.wal_segment)}</td><td class="num">${e.kind === "marker" ? "" : e.count_after}</td></tr>`).join("") + "</tbody>";
  if (!$("target").value) $("target").value = ledger.suggested_target;
}
function parseTarget() { const v = Date.parse($("target").value.trim()); return Number.isNaN(v) ? null : v; }
function onTargetChange() { lastPrecheck = null; $("btn-drill").disabled = true; $("pc-list").innerHTML = ""; $("force-wrap").hidden = true; renderTimeline(); }

// ---------------- C: pre-check ----------------
async function runPrecheck() {
  $("pc-list").innerHTML = `<li class="running"><span class="icon">…</span><span>Checking backups, WAL archive and destination…</span></li>`;
  try {
    lastPrecheck = await post("/api/precheck", { target: $("target").value, destination: $("dest").value });
  } catch (e) {
    $("pc-list").innerHTML = `<li class="bad"><span class="icon">✗</span><span>${esc(e.message)}</span></li>`; return;
  }
  const p = lastPrecheck;
  $("pc-list").innerHTML = p.checks.map((c) => `<li class="${c.ok ? "ok" : c.overridable ? "warn" : "bad"}">
    <span class="icon">${c.ok ? "✓" : c.overridable ? "!" : "✗"}</span>
    <span>${esc(c.label)}<span class="detail">${esc(c.detail)}</span></span></li>`).join("") +
    (p.plan && p.plan.expected_count != null ? `<li><span class="icon"></span><span class="detail">Expected recovered record count: <strong>${p.plan.expected_count}</strong>.
      Excluded (after target): ${esc((p.plan.excluded_events || []).join(", ") || "none")}</span></li>` : "");
  const hardFail = p.checks.some((c) => !c.ok && !c.overridable);
  const walFail = p.checks.some((c) => !c.ok && c.overridable);
  $("force-wrap").hidden = !(walFail && !hardFail);
  $("force").checked = false;
  $("btn-drill").disabled = hardFail || walFail;
}

async function startDrill() {
  try {
    const { job_id } = await post("/api/drills", { target: $("target").value, destination: $("dest").value, allow_wal_gap: $("force").checked });
    location.hash = "#status";
    watchJob(job_id);
  } catch (e) { alert(e.message); }
}

// ---------------- D: status ----------------
function watchJob(id) {
  clearInterval(pollTimer);
  $("log").textContent = "";
  let since = 0;
  const tick = async () => {
    let j;
    try { j = await api(`/api/jobs/${id}?since=${since}`); } catch { return; }
    since = j.log_total;
    if (j.log.length) { $("log").textContent += j.log.join("\n") + "\n"; $("log").scrollTop = 1e9; }
    $("job-title").textContent = j.kind === "drill"
      ? (j.status === "running" ? "Recovery drill in progress" : `Recovery drill ${j.status}`)
      : (j.status === "running" ? "Creating incident scenario" : `Scenario ${j.status}`);
    $("steps").innerHTML = j.steps.map((s) => `<li class="${s.status === "failed" ? "bad" : s.status}">
      <span class="icon">${ICON[s.status]}</span>
      <span>${esc(s.label)}${s.seconds != null ? ` <span class="muted">(${s.seconds}s)</span>` : ""}
      <span class="detail">${esc(s.detail)}</span></span></li>`).join("") +
      (j.error ? `<li class="bad"><span class="icon">✗</span><span>${esc(j.error)}</span></li>` : "");
    if (j.status !== "running") {
      clearInterval(pollTimer); pollTimer = null;
      await loadOverview();
      if (j.kind === "drill") { await showReport(j.id); loadHistory(); location.hash = "#report"; }
      if (j.kind === "scenario" && j.result) { $("target").value = j.result.ledger.suggested_target; onTargetChange(); }
    }
  };
  pollTimer = setInterval(tick, 1000); tick();
}

// ---------------- E: report ----------------
async function showReport(id) {
  let r;
  try { r = await api(`/api/reports/${id}`); } catch (e) { $("report-body").textContent = e.message; return; }
  const ok = r.result === "successful";
  const check = (c) => `<li class="${c.ok ? "ok" : "bad"}"><span class="icon">${c.ok ? "✓" : "✗"}</span><span>${esc(c.label)}<span class="detail">${esc(c.detail)}</span></span></li>`;
  let h = `<p class="result ${ok ? "ok" : "bad"}">Recovery result: ${esc(r.result[0].toUpperCase() + r.result.slice(1))}</p>`;
  if (r.failure) h += `<p class="detail">${esc(r.failure)}</p>`;
  if (r.forced_past_wal_check) h += `<div class="note">This drill was started despite a failed WAL availability check, to observe the real failure.</div>`;
  h += `<dl class="facts">
    <div><dt>Target time</dt><dd>${esc(r.target ? hhmmss(r.target) + " UTC" : r.requested_target)}</dd></div>
    <div><dt>Recovered record count</dt><dd>${r.recovered_count ?? "–"}</dd></div>
    <div><dt>Backup used</dt><dd>${esc(r.backup ? r.backup.label : "–")}</dd></div>
    <div><dt>Drill time (start → verified)</dt><dd>${r.rto ? `${r.rto.measured_s}s ${r.rto.met ? "≤" : ">"} RTO ${r.rto.objective_s}s` : `${r.elapsed_s}s (not verified)`}</dd></div>
    <div><dt>Started / completed</dt><dd class="mono">${hhmmss(r.started)} / ${hhmmss(r.completed)}</dd></div>
    <div><dt>Data-loss window</dt><dd>${r.rpo ? `${r.rpo.data_loss_window_s}s ${r.rpo.met ? "≤" : ">"} RPO ${r.rpo.objective_s}s` : "–"}</dd></div>
  </dl>`;
  if (r.verification) h += `<h3>Checks</h3><ul class="checks">${r.verification.map(check).join("")}</ul>`;
  else if (r.precheck) h += `<h3>Pre-checks</h3><ul class="checks">${r.precheck.checks.map(check).join("")}</ul>`;
  if (r.excluded_changes && r.excluded_changes.length) {
    h += `<div class="note"><strong>Not part of the recovered copy:</strong> changes after ${esc(hhmmss(r.target))} UTC.<ul>` +
      r.excluded_changes.map((e) => `<li>${esc(hhmmss(e.at))} — ${esc(e.label)} (${e.rows} rows)${e.is_incident ? " — the incident, correctly excluded" : ""}</li>`).join("") + `</ul>`;
    if (r.needs_reconciliation && r.needs_reconciliation.length) h += `Valid later changes need separate review before reconciling: ${r.needs_reconciliation.map((x) => `${esc(x.label)} (IDs ${x.ids.join(", ")})`).join("; ")}.`;
    h += `</div>`;
  }
  if (r.plan && r.plan.missing_segments && r.plan.missing_segments.length) h += `<p class="detail">Missing WAL at drill time: <span class="mono">${esc(r.plan.missing_segments.join(", "))}</span></p>`;
  if (r.recovery_log && r.recovery_log.length) h += `<h3>PostgreSQL recovery log (evidence)</h3><pre>${esc(r.recovery_log.join("\n"))}</pre>`;
  h += `<p class="hint">Measured on this machine against a tiny fictional database. Drill time is a lab result, not a production estimate. Report ID ${esc(r.drill_id)}.</p>`;
  $("report-body").className = ""; $("report-body").innerHTML = h;
}
async function loadHistory() {
  const rows = await api("/api/reports").catch(() => []);
  $("history").innerHTML = rows.length ? `<thead><tr><th>Drill</th><th>Started</th><th>Target</th><th>Result</th><th class="num">Records</th><th class="num">Seconds</th></tr></thead><tbody>` +
    rows.map((r) => `<tr><td><a href="#report" data-id="${esc(r.drill_id)}">${esc(r.drill_id)}</a></td><td class="mono">${hhmmss(r.started)}</td><td class="mono">${hhmmss(r.target)}</td>
      <td>${esc(r.result)}${r.forced_past_wal_check ? " (forced)" : ""}</td><td class="num">${r.recovered_count ?? "–"}</td><td class="num">${r.elapsed_s}</td></tr>`).join("") + "</tbody>"
    : `<tbody><tr><td class="muted">No drills yet.</td></tr></tbody>`;
  $("history").querySelectorAll("a[data-id]").forEach((a) => (a.onclick = () => showReport(a.dataset.id)));
}

// ---------------- wiring ----------------
$("btn-scenario").onclick = async () => {
  if (!confirm("Reset the fictional orders table and replay the incident? Takes about 30-60 seconds.")) return;
  try { const { job_id } = await post("/api/scenario"); location.hash = "#status"; watchJob(job_id); } catch (e) { alert(e.message); }
};
$("btn-suggest").onclick = () => { if (ledger) { $("target").value = ledger.suggested_target; onTargetChange(); } };
$("target").oninput = onTargetChange;
$("dest").onchange = onTargetChange;
$("btn-precheck").onclick = runPrecheck;
$("force").onchange = () => { $("btn-drill").disabled = !$("force").checked; };
$("btn-drill").onclick = startDrill;
$("btn-hide").onclick = async () => {
  try { const r = await post("/api/faults/missing-wal"); $("fault-msg").textContent = `Hid WAL segment ${r.hidden}. Run the pre-check again to see it detected.`; onTargetChange(); loadOverview(); }
  catch (e) { $("fault-msg").textContent = e.message; }
};
$("btn-unhide").onclick = async () => {
  try { const r = await post("/api/faults/restore-wal"); $("fault-msg").textContent = `Put back ${r.restored} segment(s).`; onTargetChange(); loadOverview(); }
  catch (e) { $("fault-msg").textContent = e.message; }
};
loadOverview(); loadHistory();
