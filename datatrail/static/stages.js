// The four stages, drawn from the shared record. The landing page and the workbench use the same functions,
// so what the example shows is exactly what your own dataset shows.

export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
export const int = (n) => Number(n).toLocaleString("en-IN");
export const pct = (x, digits = 0) => `${(100 * x).toFixed(digits)}%`;
export const short = (sha) => sha.slice(0, 12);
export const date = (t) => new Date(t).toLocaleString("en-IN", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
const many = (n, one, more = one + "s") => `${int(n)} ${n === 1 ? one : more}`;

export const TONE = { PASS: "pass", WARNING: "warn", BLOCK: "block" };
export const CAUSES = {
  data: ["D", "The data"], both: ["B", "Both"], data_suspected: ["S", "Data suspected"], open: ["?", "Not settled"], agent: ["A", "The agent"],
};
const ANSWER = {
  data: "It was the data.", agent: "It was the agent.", both: "Both were wrong.",
  data_suspected: "The data is suspected, and nobody has settled it yet.",
  open: "Not settled. Nothing speaks against this row, and nobody has confirmed it.",
};
export const ORIGIN = { found: "as linked by DataFindr", upload: "uploaded", current: "publisher’s current file", corrected: "corrected by review", damaged: "damaged on purpose" };

export const verdict = (v) => `<span class="verdict ${TONE[v] ?? "none"}">${v || "NOT CHECKED"}</span>`;
const stamp = (v) => `<span class="verdict stamp ${TONE[v] ?? "none"}">${v}</span>`;
const link = (url, text) => (/^https?:\/\//.test(url || "") ? `<a href="${esc(url)}" rel="noreferrer" target="_blank">${esc(text)}</a>` : esc(text));

export function shell(n, title, repo, state, body, tone = "", id = "stage") {
  return `<div class="stage ${tone || "done"}" id="${id}-${n}"><div class="stage-head"><span class="stage-no">${n}</span><h3>${title}</h3><span class="repo">${repo}</span><span class="stage-state">${state}</span></div><div class="stage-body">${body}</div></div>`;
}

/* ---------------------------------------------------------------- 1 find */

export function find(view, version) {
  const s = view.source;
  const notices = (version.origin === "found" ? s.notices : []).map((n) => `<p class="notice" style="margin-top:16px"><b>Check first.</b> ${esc(n)}</p>`).join("");
  return `<dl class="kv">
    <dt>dataset</dt><dd><strong>${esc(view.title)}</strong></dd>
    <dt>source</dt><dd>${link(s.page, s.provider)}, licence: ${esc(s.licence.toLowerCase() === "not stated" ? "not stated" : s.licence)}</dd>
    <dt>size</dt><dd>${many(version.rows, "row")}, ${many(version.columns.length, "column")}</dd>
    <dt>file</dt><dd>${version.source_url ? link(version.source_url, version.source_url.split("/").pop()) : esc(version.note)}</dd>
    <dt>sha-256</dt><dd class="mono" style="font-size:14px">${version.sha256}</dd>
  </dl>${notices}`;
}

/* ---------------------------------------------------------------- 2 verify */

const line = (c) => `<li><span class="st ${c.state}">${{ block: "BLOCK", warn: "WARN", pass: "PASS" }[c.state]}</span><span>${esc(c.text)}</span></li>`;

export function labelCheck(labels) {
  if (!labels) return "";
  if (labels.status === "not_checked" || labels.reliability === "none")
    return `<p class="hint">Label check: no answer for this data. ${esc(labels.reason)}</p>`;
  const test = labels.self_test;
  const trust = labels.reliability === "reliable"
    ? "It tested itself on this data first and did well, so most of these labels really are wrong."
    : "Its test on this data was only fair. About half of such hints are right, so look before you change anything.";
  const rows = labels.listed.slice(0, 10).map((x) => `<tr><td class="n">${int(x.row)}</td><td>${esc(x.given)}</td><td>${esc(x.suggested)}</td><td class="n">${pct(x.probability)}</td></tr>`).join("");
  return `<details class="quiet"><summary>Label check: ${labels.suspects ? `${many(labels.suspects, "label")} of ${int(labels.checked)} ${labels.reliability === "reliable" ? "probably wrong" : "look odd"}` : "nothing stands out"}</summary>
    <p class="hint">${trust} It found ${pct(test.found)} of ${int(test.planted)} labels that it had swapped itself.</p>
    ${rows ? `<div class="table-wrap" style="margin-top:16px"><table class="data"><thead><tr><th class="n">Row</th><th>Label</th><th>Rows like it say</th><th class="n">Chance it is wrong</th></tr></thead><tbody>${rows}</tbody></table></div>${labels.suspects > 10 ? `<p class="hint">The 10 most likely of ${int(labels.suspects)}.</p>` : ""}` : ""}</details>`;
}

export function verify(view, version, still = true) {
  const gate = version.gate;
  const loud = gate.checks.filter((c) => c.state !== "pass"), quiet = gate.checks.filter((c) => c.state === "pass");
  const shown = loud.length ? loud : quiet.slice(0, 4), rest = loud.length ? quiet : quiet.slice(4);
  const broken = gate.broken.filter((b) => b.count).map((b) => `<details class="quiet"><summary>${many(b.count, "row")}: ${esc(b.text)}</summary><p class="rowlist">Rows ${b.rows.map(int).join(", ")}${b.count > b.rows.length ? `, and ${int(b.count - b.rows.length)} more in the record file` : ""}</p></details>`).join("");
  return `<ul class="checks ${still ? "still" : ""}">${shown.map(line).join("")}</ul>
    ${rest.length ? `<details class="quiet"><summary>${many(rest.length, "more check")} passed</summary><ul class="checks still">${rest.map(line).join("")}</ul></details>` : ""}
    ${broken}${labelCheck(gate.labels)}
    <p class="gate-verdict">Verdict ${stamp(version.verdict)} <span class="small">on v${version.number}, ${short(version.sha256)}. Quality score ${version.quality_score?.toFixed(1) ?? "none"} of 100.</span></p>`;
}

/* ---------------------------------------------------------------- 3 evaluate */

export function scores(run) {
  return Object.entries(run.scores).map(([agent, s]) => {
    const rate = s.total ? s.passed / s.total : 0, [low, high] = s.range ?? [0, 0];
    return `<div class="result"><b>${esc(agent)}</b>
      <div class="range" role="img" aria-label="${pct(rate)} passed, 95% range ${pct(low)} to ${pct(high)}"><i style="left:${pct(low, 1)};width:${pct(high - low, 1)}"></i><em style="left:${pct(rate, 1)}"></em></div>
      <span class="num">${s.passed}/${s.total} passed (${pct(rate)}) <span class="small" style="font-weight:400">95% range ${pct(low)}–${pct(high)}</span></span></div>`;
  }).join("");
}

export function tiles(trace, agent, selected, limit = 300) {
  const failed = new Map(trace.failures.filter((f) => f.agent === agent).map((f) => [f.row, f]));
  let all = trace.outcomes[agent] ?? [];
  const cut = all.length > limit;
  if (cut) all = all.filter(([row]) => failed.has(row)).slice(0, limit);
  const cells = all.map(([row, outcome], i) => {
    const f = failed.get(row), delay = `style="animation-delay:${Math.min(i * 4, 900)}ms"`;
    if (!f) return `<span class="case" ${delay} title="Row ${int(row)}, ${outcome === "pass" ? "passed" : "not scored"}">${outcome === "pass" ? "" : "–"}</span>`;
    return `<button type="button" class="case ${f.cause}" ${delay} data-row="${row}" aria-pressed="${row === selected}" aria-label="Row ${int(row)} failed: ${CAUSES[f.cause][1].toLowerCase()}">${CAUSES[f.cause][0]}</button>`;
  }).join("");
  return `<div class="cases many" role="group" aria-label="Cases of ${esc(agent)}">${cells}</div>${cut ? `<p class="hint">Only failed cases are drawn, up to ${limit}.</p>` : ""}`;
}

/* ---------------------------------------------------------------- 4 trace */

export function answer(counts, headline) {
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  if (!total) return `<p class="answer">${esc(headline)}</p>`;
  const order = ["data", "both", "data_suspected", "open", "agent"].filter((c) => counts[c]);
  return `<p class="answer">${esc(headline)}</p>
    <div class="split-bar" role="img" aria-label="${order.map((c) => `${CAUSES[c][1]}: ${counts[c]}`).join(", ")}">${order.map((c) => `<span class="${c}" style="flex:${counts[c]}"></span>`).join("")}</div>
    <ul class="key">${order.map((c) => `<li><span class="case ${c}" aria-hidden="true">${CAUSES[c][0]}</span>${CAUSES[c][1]} <span class="n">${counts[c]}</span></li>`).join("")}</ul>`;
}

export function chain(view, trace, f, settle = "") {
  const record = Object.entries(f.record).map(([k, v]) => `<span>${esc(k)} <b>${esc(v || "(missing)")}</b></span>`).join("");
  return `<div class="trace"><ol>
    <li><span class="step">case</span><span><code>r-${f.row}</code> <span class="why">${esc(f.agent)} answered “${esc(f.answer || "nothing")}”, the label says “${esc(f.label)}”.</span></span></li>
    <li><span class="step">test set</span><span><code>${esc(view.dataset_id)}@v${trace.version}</code> <span class="why">sha-256 ${short(trace.sha256)}, exactly as it was evaluated.</span></span></li>
    <li><span class="step">verdict</span><span>${verdict(trace.verdict)} <span class="why">from DataSentinel for that version.</span></span></li>
    <li><span class="step">row</span><span><code>row ${int(f.row)}</code><span class="record">${record}</span></span></li>
    <li><span class="step">evidence</span><span class="why">${f.evidence.map(esc).join(" ")}</span></li>
    <li><span class="step">answer</span><span><strong>${ANSWER[f.cause]}</strong></span></li>
  </ol>${settle}</div>`;
}
