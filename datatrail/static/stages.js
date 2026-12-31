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
  const trust = !labels.suspects
    ? "No label stands out. That does not prove that every label is right."
    : labels.reliability === "reliable"
    ? "It tested itself on this data first. Most of the labels it names really are wrong, but it does not find every wrong one."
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

/** What was learned from the answers of a person, and how far it can be trusted. */
function learned(l) {
  if (l.state === "early") return `<p class="estimate"><b>Not enough answers yet.</b> It takes ${int(l.needs.reviewed)} rows that you have looked at, and at least ${int(l.needs.each)} wrong and ${int(l.needs.each)} right labels among them. So far: ${many(l.reviewed, "row")}, ${int(l.wrong)} with a wrong label. The random sample is a good start.</p>`;
  if (l.state === "missing") return '<p class="estimate"><b>scikit-learn is not installed.</b> Run <code class="inline">uv sync --all-extras</code> and start DataTrail again.</p>';
  if (l.state === "unclear") return `<p class="estimate"><b>No pattern that holds.</b> Of ${many(l.reviewed, "row")} that you have looked at, ${int(l.wrong)} had a wrong label, but what they have in common does not predict the others. So no row is named. More answers may change that.</p>`;
  return `<p class="estimate"><b>${many(l.rows, "more row")} ${l.rows === 1 ? "looks" : "look"} like the ones you corrected.</b> Tested on your own answers, ${int(l.hits)} of ${int(l.named)} rows named this way really had a wrong label.</p>
    ${l.sure ? `<p style="margin-top:16px"><button type="button" class="btn btn-small" data-do="accept">Accept the ${int(l.sure)} surest ${l.sure === 1 ? "suggestion" : "suggestions"}</button></p><p class="hint">The number grows with the wrong labels that you confirm yourself. They are marked as accepted without a look, and you can take each one back.</p>` : ""}`;
}

/** One row at a time, so that a hundred of them are quick to go through. */
export function review(data, kind, choices) {
  const tabs = [["suspects", "Most doubtful"], ["sample", "Random sample"], ["similar", "Like your corrections"], ["settled", "Settled"]]
    .map(([k, text]) => `<button type="button" class="tab" data-queue="${k}" aria-pressed="${k === kind}">${text}</button>`).join("");
  const head = `<div class="tabs" role="group" aria-label="Which rows">${tabs}</div>`;
  if (!data) return `${head}<p class="busy" style="margin-top:24px">Reading the rows</p>`;
  const e = data.estimate, l = data.learned, about = {
    similar: "Rows that look like the ones you corrected. DataTrail learns this from your answers, and it learns again after each one.",
    suspects: "Rows that break a rule or that the label check doubts, the most doubtful first.",
    sample: `Go through these ${int(e.of)} random rows in order, also the ones that look fine. They tell how many labels are wrong in the whole dataset.`,
    settled: "Rows with a label that somebody has decided: you, or a newer version.",
  }[kind];
  const share = kind === "sample" && e.reviewed ? `<p class="estimate"><b>${int(e.wrong)} of the first ${int(e.reviewed)}</b> random rows ${e.wrong === 1 ? "has" : "have"} a wrong label. So between ${pct(e.range[0], 1)} and ${pct(e.range[1], 1)} of all labels are wrong. <span class="small">95% range. It gets narrower with every row.</span></p>` : "";
  const lesson = kind === "similar" ? learned(l) : "";
  const item = data.items[0];
  if (!item && kind === "similar") return `${head}<p class="hint">${about}</p>${lesson}`;
  if (!item) {
    const none = { suspects: "No rule and no check speaks against any row. The random sample can still find what they miss.", sample: "No row has a label.", settled: "Nobody has settled a row yet." }[kind];
    return `${head}<p class="hint">${about}</p><p class="empty" style="margin-top:16px">${none}</p>`;
  }
  const why = [item.suggested && `${item.like ? "Your corrections speak for" : "The label check suggests"} “${esc(item.suggested)}”. Chance that the label is wrong: ${pct(item.chance)}.`, ...item.rules.map((r) => `Breaks a rule: ${esc(r)}`)].filter(Boolean);
  const state = item.right == null ? "" : item.right === item.label ? `<p class="settled"><b>Settled.</b> The label is right: ${esc(item.who)}.</p>` : `<p class="settled"><b>Settled.</b> “${esc(item.right)}” is right: ${esc(item.who)}.</p>`;
  const first = item.right ?? (item.suggested || item.label);
  const options = [...new Set([item.label, item.suggested, item.right, ...choices])].filter(Boolean);
  return `${head}<p class="hint">${about}</p>${share}${lesson}
    <div class="card" id="review-card"><div class="card-head"><span class="mono">row ${int(item.row)}</span><span class="mono">${int(data.skip + 1)} of ${int(data.total)}${kind === "settled" ? "" : `, ${int(data.open)} open`}</span></div>
      <dl class="fields">${Object.entries(item.record).map(([k, v]) => `<div ${v.length > 60 ? 'class="long"' : ""}><dt>${esc(k)}</dt><dd>${esc(v || "(missing)")}</dd></div>`).join("")}</dl>
      <p class="card-label">Label: <strong>${esc(item.label)}</strong></p>${why.map((w) => `<p class="hint">${w}</p>`).join("")}${state}
      <form id="review-form" class="row" data-row="${item.row}"><button class="btn btn-small" name="keep" value="1">The label is right</button>
        <span class="row"><select class="input" name="right" aria-label="Right label">${options.map((o) => `<option ${o === first ? "selected" : ""}>${esc(o)}</option>`).join("")}</select><button class="btn btn-small" name="keep" value="">This one is right</button></span></form>
      <div class="row card-foot"><button type="button" class="link-btn" data-step="-1" ${data.skip ? "" : "disabled"}>Previous</button><button type="button" class="link-btn" data-step="1" ${data.skip + 1 < data.total ? "" : "disabled"}>Next</button>${item.reviewed ? `<button type="button" class="link-btn" data-undo="${item.row}">Take my answer back</button>` : ""}</div></div>`;
}

export function changes(c) {
  if (!c) return '<p class="busy">Comparing</p>';
  const facts = [many(c.same, "row") + " without a change", many(c.changed, "row") + " changed", many(c.added, "row") + " added", many(c.removed, "row") + " removed"];
  const moves = c.labels.map((m) => `<tr><td>${esc(m.old || "(missing)")}</td><td>${esc(m.new || "(missing)")}</td><td class="n">${int(m.rows)}</td></tr>`).join("");
  const others = c.columns.filter((x) => x.name !== c.label).map((x) => `${esc(x.name)} in ${many(x.rows, "row")}`).join(", ");
  const rows = c.rows.slice(0, 20).map((r) => `<tr><td class="n">${int(r.was)}</td><td class="n">${int(r.row)}</td><td>${Object.entries(r.cells).map(([k, [a, b]]) => `<span class="mono small">${esc(k)}</span> ${esc(a || "(missing)")} → <b>${esc(b || "(missing)")}</b>`).join("<br>")}</td></tr>`).join("");
  return `<p class="hint">v${c.new} next to v${c.old}: ${facts.join(", ")}.${c.gone.length ? ` Columns that are gone: ${esc(c.gone.join(", "))}.` : ""}${c.fresh.length ? ` New columns: ${esc(c.fresh.join(", "))}.` : ""}</p>
    ${moves ? `<div class="table-wrap" style="margin-top:16px"><table class="data"><thead><tr><th>Label in v${c.old}</th><th>Label in v${c.new}</th><th class="n">Rows</th></tr></thead><tbody>${moves}</tbody></table></div>` : ""}
    ${others ? `<p class="hint">Other columns with changes: ${others}.</p>` : ""}
    ${rows ? `<div class="table-wrap" style="margin-top:16px"><table class="data"><thead><tr><th class="n">Row, v${c.old}</th><th class="n">Row, v${c.new}</th><th>What changed</th></tr></thead><tbody>${rows}</tbody></table></div>${c.changed > 20 ? `<p class="hint">The first 20 of ${int(c.changed)}.</p>` : ""}` : ""}`;
}

/* ---------------------------------------------------------------- 3 evaluate */

/** Things a rate hides: missing answers, a wrong format, and one label that always fails. */
export function details(trace, agent) {
  const error = trace.errors?.[agent], lines = trace.by_label?.[agent] ?? [], out = [];
  if (error) out.push(`<p class="notice"><b>${many(error.count, "question")} without an answer.</b> They count as failed. ${esc(agent)} said: ${esc(error.example)}</p>`);
  const format = trace.failures.filter((f) => f.agent === agent && f.format).length;
  if (format) out.push(`<p class="notice"><b>${many(format, "right answer")} with other words around ${format === 1 ? "it" : "them"}.</b> The test accepts the label alone. Tell the agent to answer with nothing else, and run it again.</p>`);
  if (lines.length > 1) out.push(`<details class="quiet"><summary>How ${esc(agent)} does on each label</summary><div class="table-wrap" style="margin-top:16px"><table class="data"><thead><tr><th>Label</th><th class="n">Passed</th><th>It says instead</th></tr></thead><tbody>${lines.map((l) => `<tr><td>${esc(l.label)}</td><td class="n">${int(l.passed)} of ${int(l.total)}</td><td>${l.instead.map((x) => `${esc(x.answer)} (${int(x.count)})`).join(", ")}</td></tr>`).join("")}</tbody></table></div></details>`);
  return out.join("");
}

export function scores(run, settled = {}) {
  return Object.entries(run.scores).map(([agent, s]) => {
    const again = settled[agent], moved = again?.settled && again.passed !== s.passed;
    const rate = s.total ? s.passed / s.total : 0, [low, high] = s.range ?? [0, 0];
    return `<div class="result"><b>${esc(agent)}</b>
      <div class="range" role="img" aria-label="${pct(rate)} passed, 95% range ${pct(low)} to ${pct(high)}"><i style="left:${pct(low, 1)};width:${pct(high - low, 1)}"></i><em style="left:${pct(rate, 1)}"></em></div>
      <span class="num">${s.passed}/${s.total} passed (${pct(rate)}) <span class="small" style="font-weight:400">95% range ${pct(low)}–${pct(high)}</span></span>
      ${moved ? `<p class="again">With the ${many(again.settled, "settled label")} put right: <b>${again.passed}/${again.total}</b> (${pct(again.passed / again.total)}), 95% range ${pct(again.range[0])}–${pct(again.range[1])}</p>` : ""}</div>`;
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
