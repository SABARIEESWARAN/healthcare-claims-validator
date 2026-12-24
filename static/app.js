const $ = id => document.getElementById(id);

let authToken = localStorage.getItem("cg_token") || "";
let currentUser = JSON.parse(localStorage.getItem("cg_user") || "null");

const sample = [
  { claim_id: "CLM100", line_no: 1, beneficiary_id: "BENE01", provider_id: "PROV01", setting: "practitioner", code: "DEMO100", date_of_service: "2026-02-10", units: 1, modifiers: [] },
  { claim_id: "CLM100", line_no: 2, beneficiary_id: "BENE01", provider_id: "PROV01", setting: "practitioner", code: "DEMO200", date_of_service: "2026-02-10", units: 1, modifiers: [] },
  { claim_id: "CLM101", line_no: 1, beneficiary_id: "BENE01", provider_id: "PROV01", setting: "practitioner", code: "DEMO300", date_of_service: "2026-02-10", units: 3, modifiers: [] },
  { claim_id: "CLM102", line_no: 1, beneficiary_id: "BENE01", provider_id: "PROV01", setting: "practitioner", code: "DEMO400", date_of_service: "2026-02-10", units: 2, modifiers: [] },
  { claim_id: "CLM103", line_no: 1, beneficiary_id: "BENE01", provider_id: "PROV01", setting: "practitioner", code: "DEMO400", date_of_service: "2026-02-10", units: 2, modifiers: [] },
  { claim_id: "CLM104", line_no: 1, beneficiary_id: "BENE01", provider_id: "PROV01", setting: "practitioner", code: "DEMO700", date_of_service: "2026-02-10", units: 5, modifiers: [] },
  { claim_id: "CLM105", line_no: 1, beneficiary_id: "BENE01", provider_id: "PROV01", setting: "practitioner", code: "DEMO500", date_of_service: "2026-02-10", units: 1, modifiers: [] },
  { claim_id: "CLM105", line_no: 2, beneficiary_id: "BENE01", provider_id: "PROV01", setting: "practitioner", code: "DEMO600", date_of_service: "2026-02-10", units: 1, modifiers: ["59"] }
];

function esc(x) {
  return String(x ?? "").replace(/[&<>"']/g, c => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

function authHeaders(extra = {}) {
  const h = { ...extra };
  if (authToken) h["Authorization"] = `Bearer ${authToken}`;
  return h;
}

async function apiFetch(url, opts = {}) {
  opts.headers = authHeaders(opts.headers || {});
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && url !== "/api/auth/login") {
    authToken = "";
    currentUser = null;
    localStorage.removeItem("cg_token");
    renderAuth();
    $("loginPanel").classList.remove("hidden");
    throw Error("Please log in to continue");
  }
  if (!res.ok) {
    throw Error(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail || `HTTP ${res.status}`));
  }
  return data;
}

function fmtCoverage(list) {
  if (!list || !list.length) return "none";
  return list.map(c => `${c.setting}: ${c.start} to ${c.end || "open"}`).join("; ");
}

function renderAuth() {
  if (currentUser && authToken) {
    $("userBadge").textContent = `${currentUser.username} (${currentUser.role})`;
    $("loginToggleBtn").classList.add("hidden");
    $("logoutBtn").classList.remove("hidden");
  } else {
    $("userBadge").textContent = "Signed out";
    $("loginToggleBtn").classList.remove("hidden");
    $("logoutBtn").classList.add("hidden");
  }
}

function toggleDraftFields() {
  const isPtp = $("ruleType").value === "PTP";
  document.querySelectorAll(".ptp-field").forEach(el => el.classList.toggle("hidden", !isPtp));
  document.querySelectorAll(".mue-field").forEach(el => el.classList.toggle("hidden", isPtp));
}

function renderEvalResult(data) {
  const warningsHtml = (data.warnings && data.warnings.length)
    ? `<div class="warnings-box"><b>Warnings</b><ul>${data.warnings.map(w => `<li>${esc(w)}</li>`).join("")}</ul></div>`
    : "";
  const rowsHtml = data.results.map(x =>
    `<tr><td>${esc(x.claim_id)} / ${x.line_no}</td><td>${esc(x.date_of_service)}</td>` +
    `<td>${esc(x.edit)}</td><td class="${esc(x.status)}">${esc(x.status)}</td>` +
    `<td>${esc(x.rule_id || "—")}</td><td>${esc(x.release_id)}</td><td>${esc(x.reason)}</td></tr>`
  ).join("");
  $("results").innerHTML = `
    <div class="result">
      <p><b>${data.line_count}</b> lines evaluated · release <b>${esc(data.release_id)}</b> (${esc(data.source)})</p>
      <div class="badges">
        <span class="badge flag">Flags: ${data.flag_count}</span>
        <span class="badge review_required">Review required: ${data.review_required_count}</span>
        <span class="badge bypassed_candidate">Bypass candidates: ${data.bypassed_candidate_count}</span>
        <span class="badge not_evaluated">Not evaluated: ${data.not_evaluated_count}</span>
      </div>
      ${warningsHtml}
      <table>
        <thead><tr><th>Claim/line</th><th>DOS</th><th>Edit</th><th>Status</th><th>Rule</th><th>Release</th><th>Explanation</th></tr></thead>
        <tbody>${rowsHtml || '<tr><td colspan="7" class="muted">No edits triggered.</td></tr>'}</tbody>
      </table>
    </div>`;
}

async function refreshRules(search = "") {
  const q = encodeURIComponent(search);
  const rules = await apiFetch(`/api/rules?include_rules=true&search=${q}&limit=200`);
  $("ptpCount").textContent = rules.ptp_rule_count;
  $("mueCount").textContent = rules.mue_rule_count;
  $("coverageInfo").innerHTML =
    `<b>Release:</b> ${esc(rules.release_id)} · <b>Source:</b> ${esc(rules.source)} · ` +
    `<b>PTP:</b> ${esc(fmtCoverage(rules.ptp_coverage))} · <b>MUE:</b> ${esc(fmtCoverage(rules.mue_coverage))}`;
  const ptpRows = (rules.ptp_rules || []).map(r =>
    `<tr><td>PTP</td><td>${esc(r.rule_id)}</td><td>${esc(r.setting)}</td>` +
    `<td>${esc(r.column1)} → ${esc(r.column2)}</td><td>CCMI ${esc(r.ccmi)}</td>` +
    `<td>${esc(r.effective)} – ${esc(r.deletion || "open")}</td></tr>`
  ).join("");
  const mueRows = (rules.mue_rules || []).map(r =>
    `<tr><td>MUE</td><td>${esc(r.rule_id)}</td><td>${esc(r.setting)}</td>` +
    `<td>${esc(r.code)} (max ${esc(r.value)})</td><td>MAI ${esc(r.mai)}</td>` +
    `<td>${esc(r.start)} – ${esc(r.end)}</td></tr>`
  ).join("");
  $("activeRules").innerHTML =
    `<table><thead><tr><th>Type</th><th>Rule ID</th><th>Setting</th><th>Definition</th><th>Indicator</th><th>Dates</th></tr></thead>` +
    `<tbody>${ptpRows}${mueRows || (!ptpRows ? '<tr><td colspan="6" class="muted">No matching rules.</td></tr>' : "")}</tbody></table>`;
}

async function refresh() {
  const h = await apiFetch("/api/health");
  $("health").textContent = `${h.status.toUpperCase()} · v${h.version}`;
  $("release").textContent = h.active_release;
  $("releaseMeta").textContent = `${h.source} · ${h.loaded_releases.length} loaded`;
  $("cmsValidated").textContent = h.cms_validated ? "Yes" : "No";

  await refreshRules($("ruleSearch").value || "");

  const hist = await apiFetch("/api/history");
  $("evalCount").textContent = hist.length;
  $("history").innerHTML = hist.length
    ? hist.map(x =>
      `<div class="history-row clickable" data-eval-id="${x.id}">` +
      `<span><b>Run #${x.id}</b> · ${x.line_count} lines · ${esc(x.created_at)}</span>` +
      `<span><span class="flag">${x.flag_count} flag</span> · ` +
      `<span class="review_required">${x.review_required_count} review</span> · ` +
      `<span class="not_evaluated">${x.not_evaluated_count} not_eval</span></span></div>`
    ).join("")
    : "No evaluations yet";
  document.querySelectorAll("[data-eval-id]").forEach(el => {
    el.onclick = async () => {
      const detail = await apiFetch(`/api/history/${el.dataset.evalId}`);
      $("historyDetail").innerHTML =
        `<b>Run #${detail.id}</b> (${detail.line_count} lines)<br>` +
        `<table><thead><tr><th>Claim/line</th><th>Edit</th><th>Status</th><th>Rule</th></tr></thead><tbody>` +
        detail.results.map(r => `<tr><td>${esc(r.claim_id)}/${r.line_no}</td><td>${esc(r.edit)}</td><td class="${esc(r.status)}">${esc(r.status)}</td><td>${esc(r.rule_id || "—")}</td></tr>`).join("") +
        `</tbody></table>`;
    };
  });

  const ds = await apiFetch("/api/drafts");
  $("drafts").innerHTML = ds.length
    ? ds.map(x => {
      const conflicts = (x.conflicts && x.conflicts.length)
        ? `<div class="flag">Conflicts: ${esc(x.conflicts.join("; "))}</div>` : "";
      const buttons = x.status === "draft"
        ? `<div class="row-actions"><button class="small" data-review="${x.id}" data-dec="approved">Approve</button>` +
          `<button class="small danger" data-review="${x.id}" data-dec="rejected">Reject</button></div>`
        : "";
      return `<div class="history-row"><span><b>#${x.id} ${esc(x.draft.rule_type)} · ${esc(x.draft.rule_id)}</b> (${esc(x.status)})</span>` +
        `<span class="muted">By: ${esc(x.created_by || "—")} · Reviewer: ${esc(x.reviewed_by || "—")}</span>${conflicts}${buttons}</div>`;
    }).join("")
    : "No drafts yet";
  document.querySelectorAll("[data-review]").forEach(btn => {
    btn.onclick = async () => {
      try {
        await apiFetch(`/api/drafts/${btn.dataset.review}/review`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ decision: btn.dataset.dec, note: "Reviewed via dashboard" })
        });
        await refresh();
      } catch (e) {
        alert(e.message);
      }
    };
  });

  const rels = await apiFetch("/api/releases");
  $("releasesList").innerHTML = rels.releases.map(r =>
    `<div class="history-row"><span><b>${esc(r.release_id)}</b> · ${esc(r.status)}${r.active ? " (ACTIVE)" : ""}</span>` +
    `<span class="muted">${esc(r.source)} · staged: ${esc(r.staged_by || "—")} · approved: ${esc(r.approved_by || "—")}</span>` +
    `<div class="row-actions">` +
    `<button class="small secondary" data-rel-action="diff" data-rid="${esc(r.release_id)}">Diff vs active</button>` +
    `<button class="small secondary" data-rel-action="sim" data-rid="${esc(r.release_id)}">Simulate</button>` +
    `<button class="small" data-rel-action="approve" data-rid="${esc(r.release_id)}">Approve</button>` +
    `<button class="small" data-rel-action="activate" data-rid="${esc(r.release_id)}">Activate</button>` +
    `<button class="small secondary" data-rel-action="rollback" data-rid="${esc(r.release_id)}">Rollback</button>` +
    `</div></div>`
  ).join("");
  document.querySelectorAll("[data-rel-action]").forEach(btn => {
    btn.onclick = async () => {
      const rid = btn.dataset.rid;
      const act = btn.dataset.relAction;
      try {
        let out;
        if (act === "diff") {
          out = await apiFetch(`/api/releases/${encodeURIComponent(rid)}/diff`);
        } else if (act === "sim") {
          out = await apiFetch(`/api/releases/${encodeURIComponent(rid)}/simulate`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ lines: sample })
          });
        } else {
          out = await apiFetch(`/api/releases/${encodeURIComponent(rid)}/${act}`, { method: "POST" });
        }
        $("releaseActionOut").textContent = JSON.stringify(out, null, 2);
        await refresh();
      } catch (e) {
        $("releaseActionOut").textContent = `Error: ${e.message}`;
      }
    };
  });

  const mon = await apiFetch("/api/monitoring");
  $("monitoringBox").innerHTML = mon.run_count
    ? `<p>Mode: <code>${esc(mon.mode)}</code> · Runs analyzed: <b>${mon.run_count}</b></p>` +
      `<p>Latest flag rate: <b>${(mon.metrics.latest_flag_rate * 100).toFixed(1)}%</b> · ` +
      `Review rate: <b>${(mon.metrics.latest_review_required_rate * 100).toFixed(1)}%</b> · ` +
      `Not-eval rate: <b>${(mon.metrics.latest_not_evaluated_rate * 100).toFixed(1)}%</b></p>` +
      (mon.alerts.length ? mon.alerts.map(a => `<div class="flag">⚠ ${esc(a.message)}</div>`).join("") : `<div class="muted">No drift alerts triggered.</div>`) +
      `<p class="muted">${esc(mon.disclaimer)}</p>`
    : "Run an evaluation to start operational monitoring.";

  const gold = await apiFetch("/api/evaluation/gold-latest");
  const bench = await apiFetch("/api/benchmarks/latest");
  $("overviewBench").innerHTML =
    `<p><b>Gold Set:</b> ${gold.available ? `PTP P=${gold.ptp.precision.toFixed(3)} R=${gold.ptp.recall.toFixed(3)} · MUE P=${gold.mue.precision.toFixed(3)} R=${gold.mue.recall.toFixed(3)} (${gold.case_count} synthetic cases)` : "Not run yet"}</p>` +
    `<p><b>1M Benchmark:</b> ${bench.available && bench.one_million ? `${bench.one_million.total_seconds.toFixed(2)}s end-to-end (${Math.round(bench.one_million.lines_per_sec).toLocaleString()} lines/sec, peak ${bench.one_million.peak_rss_mb.toFixed(0)} MB)` : "Not run yet"}</p>`;

  $("goldReport").innerHTML = gold.available
    ? `<p><b>Dataset:</b> <code>${esc(gold.dataset_label)}</code> · <b>Cases:</b> ${gold.case_count}</p>` +
      `<table><thead><tr><th>Edit</th><th>TP</th><th>FP</th><th>FN</th><th>Precision</th><th>Recall</th><th>F1</th></tr></thead><tbody>` +
      `<tr><td>PTP</td><td>${gold.ptp.tp}</td><td>${gold.ptp.fp}</td><td>${gold.ptp.fn}</td><td>${gold.ptp.precision.toFixed(4)}</td><td>${gold.ptp.recall.toFixed(4)}</td><td>${gold.ptp.f1.toFixed(4)}</td></tr>` +
      `<tr><td>MUE</td><td>${gold.mue.tp}</td><td>${gold.mue.fp}</td><td>${gold.mue.fn}</td><td>${gold.mue.precision.toFixed(4)}</td><td>${gold.mue.recall.toFixed(4)}</td><td>${gold.mue.f1.toFixed(4)}</td></tr>` +
      `</tbody></table>` +
      `<p>MAI 3 <code>review_required</code> accuracy: <b>${(gold.review_required_accuracy * 100).toFixed(1)}%</b> · ` +
      `Coverage-gap <code>not_evaluated</code> accuracy: <b>${(gold.not_evaluated_accuracy * 100).toFixed(1)}%</b></p>` +
      `<p class="muted">${esc(gold.disclaimer)}</p>`
    : esc(gold.message);

  $("benchReport").innerHTML = bench.available
    ? `<p class="muted">Environment: ${esc(bench.environment.python)} · ${esc(bench.environment.platform)} · CPUs: ${bench.environment.cpu_count}</p>` +
      `<table><thead><tr><th>Lines</th><th>Total (s)</th><th>Eval (s)</th><th>Lines/sec</th><th>Peak RSS (MB)</th></tr></thead><tbody>` +
      bench.runs.map(r => `<tr><td>${r.lines.toLocaleString()}</td><td>${r.total_seconds.toFixed(2)}</td><td>${r.eval_seconds.toFixed(2)}</td><td>${Math.round(r.lines_per_sec).toLocaleString()}</td><td>${r.peak_rss_mb.toFixed(0)}</td></tr>`).join("") +
      `</tbody></table><p class="muted">Rule index build: ${bench.index_build_seconds.toFixed(2)}s (${bench.ptp_rules.toLocaleString()} PTP, ${bench.mue_rules.toLocaleString()} MUE synthetic rules).</p>`
    : esc(bench.message);

  const audit = await apiFetch("/api/audit?limit=100");
  $("auditTable").innerHTML =
    `<table><thead><tr><th>ID</th><th>Time</th><th>Actor</th><th>Action</th><th>Target</th><th>Details</th></tr></thead><tbody>` +
    audit.logs.map(l => `<tr><td>${l.id}</td><td>${esc(l.created_at)}</td><td>${esc(l.actor)}</td><td>${esc(l.action)}</td><td>${esc(l.target_type)}:${esc(l.target_id)}</td><td><code>${esc(JSON.stringify(l.details))}</code></td></tr>`).join("") +
    `</tbody></table>`;
}

// Navigation tabs
document.querySelectorAll(".tab").forEach(tab => {
  tab.onclick = () => {
    document.querySelectorAll(".tab").forEach(t => t.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach(p => p.classList.remove("active"));
    tab.classList.add("active");
    $(`tab-${tab.dataset.tab}`).classList.add("active");
  };
});

// Auth handlers
$("loginToggleBtn").onclick = () => $("loginPanel").classList.toggle("hidden");
$("logoutBtn").onclick = () => {
  authToken = "";
  currentUser = null;
  localStorage.removeItem("cg_token");
  localStorage.removeItem("cg_user");
  renderAuth();
};
$("loginForm").onsubmit = async e => {
  e.preventDefault();
  try {
    const res = await apiFetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: $("loginUser").value, password: $("loginPass").value })
    });
    authToken = res.access_token;
    currentUser = { username: res.username, role: res.role };
    localStorage.setItem("cg_token", authToken);
    localStorage.setItem("cg_user", JSON.stringify(currentUser));
    $("loginPanel").classList.add("hidden");
    renderAuth();
    refresh();
  } catch (err) {
    $("loginMsg").textContent = err.message;
  }
};

// Actions
$("sampleBtn").onclick = () => { $("claims").value = JSON.stringify(sample, null, 2); };
$("ruleType").onchange = toggleDraftFields;
$("ruleSearchBtn").onclick = () => refreshRules($("ruleSearch").value);

$("runBtn").onclick = async () => {
  try {
    $("error").textContent = "";
    const lines = JSON.parse($("claims").value);
    const data = await apiFetch("/api/evaluate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        lines,
        batch_complete: $("batchComplete").checked ? true : null,
        auto_select_release: $("autoSelectRelease").checked
      })
    });
    renderEvalResult(data);
    await refresh();
  } catch (e) {
    $("error").textContent = e.message;
  }
};

$("runCsvBtn").onclick = async () => {
  try {
    $("error").textContent = "";
    const f = $("csvFile").files[0];
    if (!f) throw Error("Select a CSV file first");
    const fd = new FormData();
    fd.append("file", f);
    if ($("batchComplete").checked) fd.append("batch_complete", "true");
    if ($("autoSelectRelease").checked) fd.append("auto_select_release", "true");
    const data = await apiFetch("/api/evaluate/csv", { method: "POST", body: fd });
    renderEvalResult(data);
    await refresh();
  } catch (e) {
    $("error").textContent = e.message;
  }
};

$("draftForm").onsubmit = async e => {
  e.preventDefault();
  $("draftMsg").className = "status-msg";
  const type = $("ruleType").value;
  const d = {
    rule_type: type,
    rule_id: $("ruleId").value.trim(),
    setting: $("setting").value,
    code: $("code").value.trim(),
    source: "SYNTHETIC_DEMO",
    status: "draft"
  };
  if (type === "PTP") {
    d.column2 = $("column2").value.trim();
    d.ccmi = $("ccmi").value;
    d.effective = "2026-01-01";
  } else {
    d.value = Number($("value").value);
    d.mai = $("mai").value;
    d.start = "2026-01-01";
    d.end = "2026-03-31";
  }
  try {
    const j = await apiFetch("/api/drafts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(d)
    });
    $("draftMsg").textContent = `${j.message} (${j.conflicts.length} conflicts)`;
    await refresh();
  } catch (err) {
    $("draftMsg").className = "status-msg err";
    $("draftMsg").textContent = err.message;
  }
};

$("aiDraftBtn").onclick = async () => {
  try {
    const res = await apiFetch("/api/assistant/draft", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt: $("aiPrompt").value })
    });
    $("aiDraftOut").innerHTML = `<p>${esc(res.explanation)}</p><pre>${esc(JSON.stringify(res.draft, null, 2))}</pre>`;
  } catch (err) {
    $("aiDraftOut").textContent = err.message;
  }
};

$("cmsImportForm").onsubmit = async e => {
  e.preventDefault();
  $("cmsImportMsg").className = "status-msg";
  try {
    const fd = new FormData();
    fd.append("release_id", $("cmsRelId").value.trim());
    fd.append("setting", $("cmsSetting").value);
    fd.append("effective_start", $("cmsStart").value);
    fd.append("effective_end", $("cmsEnd").value);
    fd.append("source_url", $("cmsSourceUrl").value.trim());
    fd.append("mue_file", $("cmsMueFile").files[0]);
    if ($("cmsPtpFile").files[0]) fd.append("ptp_file", $("cmsPtpFile").files[0]);
    fd.append("ptp_is_delta", $("cmsPtpDelta").checked ? "true" : "false");
    const res = await apiFetch("/api/releases/import-cms", { method: "POST", body: fd });
    $("cmsImportMsg").textContent = `Staged ${res.release_id}: ${res.mue_rule_count} MUE, ${res.ptp_rule_count} PTP rules. SHA-256 recorded.`;
    await refresh();
  } catch (err) {
    $("cmsImportMsg").className = "status-msg err";
    $("cmsImportMsg").textContent = err.message;
  }
};

$("backupBtn").onclick = async () => {
  try {
    const res = await apiFetch("/api/admin/backup", { method: "POST" });
    $("backupMsg").textContent = `Backup saved: ${res.path}`;
    await refresh();
  } catch (err) {
    $("backupMsg").textContent = err.message;
  }
};

renderAuth();
toggleDraftFields();
$("sampleBtn").click();
refresh().catch(e => { $("health").textContent = "ERROR"; console.error(e); });
