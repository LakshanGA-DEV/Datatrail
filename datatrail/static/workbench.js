// The working pages: find or upload a dataset, and take it through the four stages.
import { api } from "./api.js";
import { toast } from "./app.js";
import * as draw from "./stages.js";

const { esc, int } = draw;
const say = (text) => { document.getElementById("live").textContent = text; };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const DAMAGE_ORDER = ["swap", "swap_one", "blank", "repeat", "drop_column"];

/** Run something that asks the server, and show what went wrong in words. */
async function attempt(work, button) {
  if (button) button.disabled = true;
  toast("");
  try {
    return await work();
  } catch (error) {
    toast(error.message);
    return undefined;
  } finally {
    if (button?.isConnected) button.disabled = false;
  }
}

async function send(file, path, fields = {}) {
  const form = new FormData();
  form.append("file", file);
  Object.entries(fields).forEach(([k, v]) => form.append(k, v));
  return api(path, { method: "POST", form });
}

/* ================================================================ workbench */

function hit(r, i) {
  const parts = r.parts.map((p) => `<div class="score-row"><span>${esc(p.label)}</span><span class="bar"><i style="width:${p.score ?? 0}%"></i></span><span class="num">${p.score ?? "–"}</span></div>`).join("");
  const size = [r.rows != null ? `${int(r.rows)} rows` : "", r.columns != null ? `${int(r.columns)} columns` : "", r.licence === "Not stated" ? "licence not stated" : r.licence].filter(Boolean).join(", ");
  return `<li class="hit"><div class="stack"><h3>${esc(r.name)}</h3><p class="mono small">${esc(r.provider)}. ${esc(size)}</p><p class="small">${esc(r.notices.length ? r.summary.split(" Check first:")[0] : r.summary)}</p>
      ${r.notices.map((n) => `<p class="notice"><b>Check first.</b> ${esc(n)}</p>`).join("")}</div>
    <div><p><span class="total">${r.score}</span> <span class="small">of 100</span></p><details class="quiet"><summary>Open the score</summary><div class="score-rows" style="margin-top:8px">${parts}</div></details></div>
    <div>${r.direct ? `<button type="button" class="btn btn-small" data-use="${i}">Use this one</button>` : `<p class="small" style="max-width:26ch">${esc(r.access_note || "The source offers no direct download.")} Download it there and upload the file here.</p>`}</div></li>`;
}

function trailRow(t) {
  const v = t.versions.at(-1), good = t.versions.findLast((x) => x.origin !== "damaged") ?? v;
  const runs = t.versions.flatMap((x) => x.runs).length;
  return `<li><a class="trail-row" href="#/trail/${t.id}"><span><b>${esc(t.title)}</b><br><span class="mono small">${esc(t.dataset_id)}</span></span>
    <span class="small">${t.working ? esc(t.working) : `${int(t.versions.length)} ${t.versions.length === 1 ? "version" : "versions"}, ${int(runs)} ${runs === 1 ? "run" : "runs"}`}</span><span class="mono">v${good.number} ${draw.verdict(good.verdict)}</span></a></li>`;
}

function connection(health) {
  if (health.ready) return "";
  const down = Object.entries(health.apps).filter(([, a]) => !a.ok);
  return `<div class="notice" style="margin-top:32px"><b>Not everything is connected.</b><ul style="margin:8px 0 0;padding-left:20px">${down.map(([, a]) => `<li>${esc(a.message)}</li>`).join("")}</ul><p style="margin-top:8px">Start the three applications, then run <code class="inline">datatrail setup --email you@example.com</code> once. The README has the steps.</p></div>`;
}

export function workbench(root) {
  let alive = true, results = [];
  document.title = "Workbench, DataTrail";
  root.innerHTML = `<section class="page-head theme-light"><div class="wrap">
      <p class="tag">Workbench</p><h1>Find a dataset.</h1>
      <p class="lede">Describe your project in a few words. DataFindr searches public catalogues and explains every score.</p>
      <div id="health"></div>
      <form class="search-row" id="search" style="margin-top:32px">
        <input class="input" name="title" aria-label="Project title" placeholder="For example: predict the weather in Seattle" minlength="3" maxlength="300" required autocomplete="off">
        <button class="btn btn-fill">Search</button>
      </form>
      <form id="upload" style="margin-top:24px"><label class="link-btn" style="display:inline-flex;align-items:center;min-height:44px;cursor:pointer"><input type="file" name="file" accept=".csv,.tsv,.txt,.xlsx,.json,.jsonl,.ndjson,.parquet,.gz,.zip" class="skip">Or upload your own table</label><p class="hint">CSV, TSV, Excel, JSON, JSON Lines or Parquet, also zipped. It stays on this computer.</p></form>
      <div id="found" aria-live="polite"></div></div></section>
    <section class="theme-grey"><div class="wrap"><div class="sec-head"><p class="tag">Your datasets</p><h2>On the trail.</h2></div><div id="trails"><p class="empty">Loading.</p></div></div></section>`;
  const found = root.querySelector("#found");

  api("/health").then((h) => { if (alive) root.querySelector("#health").innerHTML = connection(h); }).catch((e) => toast(e.message));
  api("/trails").then((all) => {
    if (alive) root.querySelector("#trails").innerHTML = all.length ? `<ul style="list-style:none;margin:0;padding:0;border-top:4px solid var(--black)">${all.map(trailRow).join("")}</ul>` : '<p class="lede">Nothing yet. Search above, or upload a table with a column that holds the right answers.</p>';
  }).catch((e) => toast(e.message));

  root.querySelector("#search").addEventListener("submit", (e) => {
    e.preventDefault();
    const title = new FormData(e.target).get("title");
    attempt(async () => {
      found.innerHTML = '<p class="busy" style="margin-top:32px">DataFindr is searching</p>';
      try {
        const { id } = await api("/searches", { method: "POST", body: { title } });
        let state;
        do { await wait(700); state = await api(`/searches/${id}`); } while (alive && ["queued", "running"].includes(state.status));
        if (!alive) return;
        if (state.status !== "completed") throw new Error("The search did not finish. Try again.");
        results = state.results;
        found.innerHTML = results.length ? `<ol class="results" style="list-style:none;padding:0">${results.map(hit).join("")}</ol>` : '<p class="lede" style="margin-top:32px">Nothing fits this title. Try fewer or more common words.</p>';
      } catch (error) {
        found.innerHTML = "";
        throw error;
      }
    }, e.submitter);
  });
  found.addEventListener("click", (e) => {
    const button = e.target.closest("[data-use]");
    if (!button) return;
    button.textContent = "Reading the file";
    attempt(async () => {
      try {
        const { id } = await api("/trails", { method: "POST", body: { datafindr_id: results[+button.dataset.use].datafindr_id } });
        location.hash = `#/trail/${id}`;
      } finally { button.textContent = "Use this one"; }
    }, button);
  });
  root.querySelector("#upload input").addEventListener("change", (e) => {
    const [file] = e.target.files;
    if (file) attempt(async () => { location.hash = `#/trail/${(await send(file, "/trails/upload")).id}`; });
    e.target.value = "";
  });
  return () => { alive = false; };
}

/* ================================================================ one trail */

function planForm(view) {
  const p = view.plan ?? { ...view.proposal, rules: [] };
  const column = (c) => `<small>${int(c.different)} different, for example ${esc(c.examples.join(", ") || "nothing")}${c.missing ? `. ${int(c.missing)} missing` : ""}</small>`;
  const options = view.columns.map((c) => `<option ${c.name === p.label ? "selected" : ""}>${esc(c.name)}</option>`).join("");
  return `<form id="plan" class="stack-lg">
    <p>An agent answers questions, so each row becomes one. DataTrail proposes how. Check it, then start.</p>
    <div><label class="field-label" for="p-label">Which column holds the right answer?</label><select class="input" id="p-label" name="label">${options}</select></div>
    <fieldset><legend class="field-label">What may the agent see?</legend><div class="ticks">${view.columns.map((c) => `<label class="tick" data-column="${esc(c.name)}"><input type="checkbox" name="inputs" value="${esc(c.name)}" ${p.inputs.includes(c.name) ? "checked" : ""}><span>${esc(c.name)}${column(c)}</span></label>`).join("")}</div></fieldset>
    <div><label class="field-label" for="p-key">Which column names a row?</label><select class="input" id="p-key" name="key"><option value="">None, use the place in the file</option>${view.columns.map((c) => `<option ${p.key[0] === c.name ? "selected" : ""}>${esc(c.name)}</option>`).join("")}</select>
      <p class="hint">An ID or a date that never repeats. With it, a corrected file is matched row by row even if its order changed.</p></div>
    <div><label class="field-label" for="p-cases">How many cases?</label><input class="input" id="p-cases" name="cases" type="number" min="1" max="5000" value="${p.cases}" style="max-width:160px"><p class="hint">Drawn at random. More cases give a narrower range and cost more agent calls.</p></div>
    <div><label class="field-label" for="p-rules">What must be true for every row? One rule per line, may stay empty.</label><textarea class="input" id="p-rules" name="rules" rows="3" spellcheck="false" placeholder="if precipitation > 0 then weather != 'sun'">${esc(p.rules.map((r) => r.expression).join("\n"))}</textarea>
      <label class="tick"><input type="checkbox" name="blocks" ${p.rules.some((r) => r.blocks) ? "checked" : ""}><span>A broken rule blocks the dataset<small>Otherwise it is a warning, and the rows are remembered for the trace.</small></span></label></div>
    <details class="quiet"><summary>Write the question yourself</summary><textarea class="input" name="instruction" aria-label="Question" rows="2" maxlength="2000" style="margin-top:8px" placeholder="Give the ${esc(p.label)} for this record.">${esc(p.instruction)}</textarea></details>
    <button class="btn btn-fill">Check this dataset</button></form>`;
}

function readPlan(form) {
  const data = new FormData(form), label = data.get("label"), key = data.get("key");
  const rules = data.get("rules").split("\n").map((x) => x.trim()).filter(Boolean);
  return {
    label, key: key ? [key] : [], cases: Number(data.get("cases")), instruction: data.get("instruction"),
    inputs: data.getAll("inputs").filter((c) => c !== label), rules: rules.map((expression) => ({ expression, blocks: data.has("blocks") })),
  };
}

function helpers(ui, trail, busy) {
  const off = busy ? "disabled" : "";
  return `<div class="ways"><div><p><strong>Try it for free.</strong></p><p class="hint">Two small test agents that learned from rows outside the test set. They cost nothing and make honest mistakes.</p><button type="button" class="btn btn-small" data-do="free" ${off}>Add two test agents</button></div>
    <div><p><strong>Your model runs somewhere else.</strong></p><p class="hint">Download the questions, let your model fill the column <span class="mono">answer</span>, and bring the file back. It becomes an agent that repeats those answers.</p>
      <p class="row"><a class="text-link" href="api/trails/${trail}/questions">Questions as CSV</a><a class="text-link" href="api/trails/${trail}/questions?format=jsonl">as JSON Lines</a></p>
      <form id="answers" class="stack"><label class="field-label" for="answers-file">File with the answers</label><input id="answers-file" class="input" type="file" name="file" accept=".csv,.tsv,.txt,.xlsx,.json,.jsonl,.ndjson,.parquet,.gz,.zip" required>
        <label class="field-label" for="answers-name">Name of the model</label><input id="answers-name" class="input" name="name" maxlength="40" placeholder="my model" autocomplete="off"><button class="btn btn-small" ${off}>Bring the answers</button></form></div>
    <div><p><strong>An agent of your own.</strong></p><p class="hint">Add it in AgentOps to the project DataTrail, then load the list again.</p><button type="button" class="btn btn-small" data-do="reload">Load the list again</button></div></div>`;
}

function agentForm(agents, ui, again, view, busy) {
  const trail = view.id, title = view.title.slice(0, 60);
  if (!agents) return '<p class="empty">Asking AgentOps for its agents.</p>';
  const helper = helpers(ui, trail, busy);
  if (!agents.length) return `<p>AgentOps has no active agent in this project yet. There are three ways to get one.</p>${helper}`;
  const list = `<form id="agents"><fieldset><legend class="field-label">Which agents?</legend><div class="ticks">${agents.map((a) => `<label class="tick"><input type="checkbox" name="agents" value="${a.id}" ${ui.agents.has(a.id) ? "checked" : ""}><span>${esc(a.name.startsWith(title) ? a.name.slice(title.length).replace(/^( [0-9a-f]{4})?, /, "") : a.name)}<small>version ${esc(a.version)}, ${esc(a.kind)}</small></span></label>`).join("")}</div></fieldset>
    <div style="margin-top:16px"><label class="field-label" for="trials">How often is each question asked?</label><input class="input" id="trials" name="trials" type="number" min="1" max="10" value="${ui.trials}" style="max-width:160px"><p class="hint">A model that answers differently each time needs more than one. A question counts as passed when all of its answers are right.</p></div>
    <div class="row" style="margin-top:16px"><button class="btn ${again ? "" : "btn-fill"}">${again ? "Run again" : "Run the test set"}</button></div></form><details class="quiet"><summary>Add another agent</summary>${helper}</details>`;
  return again ? `<details class="quiet" ${ui.openAgents ? "open" : ""} id="again"><summary>Run agents on this version again</summary><div style="margin-top:16px">${list}</div></details>` : list;
}

function settle(view, trace, f) {
  if (!f || f.cause === "data" || f.cause === "agent" || f.cause === "both") return "";
  const labels = [...new Set([f.label, f.suggested, ...view.labels.map((x) => x.label)])].filter(Boolean);
  const first = f.suggested || (labels.includes(f.answer) ? f.answer : f.label);
  return `<form class="settle" id="settle"><p style="margin-bottom:12px"><strong>You decide.</strong> <span class="why">What is the right label of row ${int(f.row)}?</span></p>
    <div class="row"><select class="input" name="right" aria-label="Right label">${labels.map((l) => `<option ${l === first ? "selected" : ""} value="${esc(l)}">${esc(l)}${l === f.label ? " (as it is)" : ""}</option>`).join("")}</select><button class="btn btn-small">Settle this row</button></div></form>`;
}

export function trailPage(root, id) {
  let alive = true, view = null, seen = "", agents = null, traces = {}, options = null, timer = 0, compared = {};
  const ui = { version: null, run: null, agent: null, row: null, agents: new Set(), editing: false, openAgents: false, trials: 1, queue: null, kind: "suspects", reviewing: false };
  root.innerHTML = '<section class="page-head theme-light"><div class="wrap"><p class="busy">Loading the record</p></div></section>';

  const version = () => view.versions.find((v) => v.id === ui.version) ?? view.versions[0];
  const run = () => { const all = version().runs; return all.find((r) => r.id === ui.run) ?? all.findLast((r) => r.status === "completed") ?? all.at(-1); };

  /** Keep what is typed and opened while the page draws itself again. */
  function keep(draw) {
    const open = [...root.querySelectorAll("details[open]")].map((d) => d.querySelector("summary").textContent);
    const focus = document.activeElement?.id || "", y = scrollY;
    draw();
    root.querySelectorAll("details:not([id])").forEach((d) => { if (open.includes(d.querySelector("summary").textContent)) d.open = true; });
    if (focus) document.getElementById(focus)?.focus({ preventScroll: true });
    scrollTo(0, y);
  }

  function controls() {
    const v = version(), usable = ["PASS", "WARNING"].includes(v.verdict) && v.origin !== "damaged", busy = !!view.working;
    const listed = view.source.files.filter((f) => f.name.startsWith("current/") && !view.versions.some((x) => x.source_url === f.url));
    const list = view.versions.map((x) => `<button type="button" class="ds" data-version="${x.id}" aria-pressed="${x === v}"><span class="ds-name">v${x.number}, ${draw.ORIGIN[x.origin]}</span>${x.origin === "damaged" ? `<span class="ds-meta">${esc(x.note)}</span>` : ""}<span class="ds-meta">${x.verdict || "not checked"}, ${int(x.rows)} rows, ${draw.short(x.sha256)}</span></button>`).join("");
    return `<p class="field-label">Versions</p><div class="ds-list" style="margin-top:0" role="group" aria-label="Versions">${list}</div></div><div class="controls tools">
      ${view.plan ? `
      ${view.reviews ? `<div class="box"><p><strong>${int(view.reviews)} ${view.reviews === 1 ? "row" : "rows"} settled by you.</strong></p>${view.to_correct ? `<p class="hint">${int(view.to_correct)} of them had a wrong label. Make a version with the corrected labels, and run the agents on it to see which failures are gone.</p>` : '<p class="hint">Their labels were all right, so there is nothing to correct.</p>'}<button type="button" class="btn btn-small" data-do="correct" style="margin-top:12px" ${busy || !view.to_correct ? "disabled" : ""}>Make the corrected version</button></div>` : ""}
      <details class="box"><summary>Bring a corrected version</summary><div class="stack" style="padding:8px 0">
        ${listed.map((f) => `<button type="button" class="btn btn-small" data-url="${esc(f.url)}" ${busy ? "disabled" : ""}>Use the publisher’s current file</button>`).join("")}
        <form id="more"><label class="field-label" for="more-file">Upload a file</label><input id="more-file" class="input" type="file" name="file" required>
        <label class="tick"><input type="checkbox" name="exact"><span>It should be an exact copy<small>Then any difference blocks it.</small></span></label><p class="hint" style="margin-top:0">Its labels have to be ones that the dataset already uses. A new one is blocked, because it is usually a typing error.</p><button class="btn btn-small" ${busy ? "disabled" : ""}>Upload and check</button></form></div></details>
      ${usable && options ? `<details class="box"><summary>Corrupt it</summary><form id="damage" class="stack" style="padding:8px 0"><p class="hint" style="margin-top:0">Make a copy of v${v.number} that is wrong on purpose. The gate should block it before AgentOps ever sees it.</p>
        <select class="input" name="kind" aria-label="Kind of damage">${DAMAGE_ORDER.map((k) => `<option value="${k}">${esc(options.damages[k])}</option>`).join("")}</select><button class="btn btn-small" ${busy ? "disabled" : ""}>Send a damaged copy</button></form></details>` : ""}` : ""}
      <div class="stack take"><p class="field-label">Take it with you</p>
        <p class="row"><a class="text-link" href="api/trails/${id}/record?format=md">Report</a><a class="text-link" href="api/trails/${id}/record?format=json">Record as JSON</a><a class="text-link" href="api/versions/${v.id}/file">Rows of v${v.number}</a></p>
        <details class="quiet"><summary>Forget this dataset</summary><p class="hint">Removes the record and its files here. What DataSentinel and AgentOps have stored stays there.</p><button type="button" class="btn btn-small" data-do="forget" style="margin-top:12px" ${busy ? "disabled" : ""}>Forget it for good</button></details></div>`;
  }

  function stages() {
    const v = version(), r = run(), usable = ["PASS", "WARNING"].includes(v.verdict) && v.origin !== "damaged";
    const busy = view.working ? `<p class="busy">${esc(view.working)}</p>` : "";
    const problem = view.problem ? `<p class="notice"><b>That did not work.</b> ${esc(view.problem)}</p>` : "";
    const out = [draw.shell(1, "Find", "DataFindr", "done", draw.find(view, v))];
    if (!view.plan || ui.editing) return [...out, draw.shell(2, "Verify", "DataSentinel", "your turn", planForm(view), "active"), waiting(3), waiting(4)].join("");
    if (!v.verdict) return [...out, draw.shell(2, "Verify", "DataSentinel", view.working ? "checking" : "waiting", busy || `${problem}<div class="row" style="margin-top:16px"><button type="button" class="btn btn-fill" data-do="check">Check this version</button><button type="button" class="link-btn" data-do="edit">Change the questions</button></div>`, "active"), waiting(3), waiting(4)].join("");
    const tested = view.versions.some((x) => x.runs.length);
    out.push(draw.shell(2, "Verify", "DataSentinel", "done", draw.verify(view, v) + rowsAndChanges(v) + (tested || view.working ? "" : '<p style="margin-top:16px"><button type="button" class="link-btn" data-do="edit">Change the questions or rules</button></p>')));
    if (!usable) {
      const text = v.origin === "damaged" && v.verdict === "BLOCK" ? "<p><b>Never reached.</b> This damaged copy was stopped at the gate, so AgentOps never sees it.</p>" : "<p><b>Never reached.</b> A blocked version cannot become a test set. Correct the data, bring it as a new version, and the gate decides again.</p>";
      return [...out, draw.shell(3, "Evaluate", "AgentOps", "halted", `<div class="halted">${text}</div>`), draw.shell(4, "Trace", "DataTrail", "halted", '<div class="halted"><b>Nothing to trace.</b> The failure was prevented, not investigated.</div>')].join("");
    }
    const running = view.working && r?.status === "running", trace = r && traces[r.id];
    if (!r || r.status !== "completed") return [...out, draw.shell(3, "Evaluate", "AgentOps", running ? "running" : "your turn", (busy || problem) + (running ? stopButton(r) : "") + (busy ? "" : `<div class="stack">${agentForm(agents, ui, false, view, busy)}</div>`), "active"), waiting(4)].join("");
    ui.agent = r.agents.includes(ui.agent) ? ui.agent : r.agents[0];
    const pinned = v.pinned.at(-1), tabs = r.agents.length > 1 ? `<div class="tabs" role="group" aria-label="Agent">${r.agents.map((a) => `<button type="button" class="tab" data-agent="${esc(a)}" aria-pressed="${a === ui.agent}">${esc(a)}</button>`).join("")}</div>` : "";
    out.push(draw.shell(3, "Evaluate", "AgentOps", busy ? "running" : "done", `<p><strong class="mono">${esc(view.dataset_id)}@v${v.number}</strong> is pinned as a test set of ${int(pinned.cases)} cases, verdict ${draw.verdict(v.verdict)} on file. Run of ${draw.date(r.finished_at)}:</p>
      <div style="margin-top:16px">${draw.scores(r, trace?.settled)}</div>${tabs}${trace ? draw.tiles(trace, ui.agent, ui.row) : ""}<p class="hint">Each square is a case. Choose a marked one to trace it.</p>${trace ? draw.details(trace, ui.agent) : ""}${busy || problem}${view.working && v.runs.some((x) => x.status === "running") ? stopButton(v.runs.find((x) => x.status === "running")) : ""}${busy ? "" : agentForm(agents, ui, true, view, busy)}`));
    if (!trace) return [...out, draw.shell(4, "Trace", "DataTrail", "reading", '<p class="busy">Walking the failures back</p>', "active")].join("");
    const f = trace.failures.find((x) => x.agent === ui.agent && x.row === ui.row);
    const lucky = trace.passed_on_a_wrong_label ? `<p class="hint">${int(trace.passed_on_a_wrong_label)} more answers passed only because the label was wrong too.</p>` : "";
    out.push(draw.shell(4, "Trace", "DataTrail", trace.counts.open + trace.counts.data_suspected ? "partly open" : "done", draw.answer(trace.counts, trace.headline) + lucky + (f ? draw.chain(view, trace, f, settle(view, trace, f)) : "")));
    return out.join("");
  }
  const stopButton = (r) => (r.benchmark_id ? `<p style="margin-top:16px"><button type="button" class="btn btn-small" data-stop="${r.id}">Stop this run</button></p>` : "");
  /** Below the verdict: look at the rows themselves, and at what a new version changed. */
  function rowsAndChanges(v) {
    const before = v.origin === "damaged" ? view.versions.find((x) => x.id === v.parent_id) : view.versions.findLast((x) => x.number < v.number && x.origin !== "damaged" && ["PASS", "WARNING"].includes(x.verdict));
    const has = v.columns.includes(view.plan.label);
    return `${before ? `<details class="quiet" id="changes" ${ui.changes ? "open" : ""}><summary>What changed since v${before.number}</summary><div style="margin-top:16px">${draw.changes(compared[v.id])}</div></details>` : ""}
      ${has && v.origin !== "damaged" ? `<details class="quiet" id="review" ${ui.reviewing ? "open" : ""}><summary>Look at the rows yourself</summary><div id="review-body">${draw.review(ui.queue, ui.kind, view.labels.map((x) => x.label))}</div></details>` : ""}`;
  }
  const waiting = (n) => draw.shell(n, ...(n === 3 ? ["Evaluate", "AgentOps"] : ["Trace", "DataTrail"]), "waiting", `<p class="empty">${n === 3 ? "The approved version becomes the test set. That pin is the bridge." : "Each failure is walked back to its row, version and verdict."}</p>`, " ");

  function paint() {
    const v = version();
    document.title = `${view.title}, DataTrail`;
    keep(() => {
      root.innerHTML = `<div class="record-strip" aria-label="The shared record"><div class="wrap record-in"><span class="k">SHARED RECORD</span>
          <span><span class="k">dataset_id&nbsp;&nbsp;</span><span class="v">${esc(view.dataset_id)}</span></span><span><span class="k">version&nbsp;&nbsp;</span><span class="v">v${v.number}, ${draw.short(v.sha256)}</span></span><span><span class="k">verdict&nbsp;&nbsp;</span>${draw.verdict(v.verdict)}</span></div></div>
        <section class="page-head theme-light"><div class="wrap"><p class="tag"><a href="#/work">Workbench</a></p><h1>${esc(view.title)}</h1></div></section>
        <section class="theme-light no-anim" style="padding-top:0;border-top:0"><div class="wrap demo-grid trail-grid"><div class="controls versions">${controls()}</div><div class="flow"><h2 class="skip">The four stages</h2>${stages()}</div></div></section>`;
      guard();
    });
  }

  /** The answer must not be part of the question. */
  function guard() {
    const label = root.querySelector("#p-label");
    if (!label) return;
    root.querySelectorAll(".tick[data-column]").forEach((t) => { t.hidden = t.dataset.column === label.value; });
  }

  async function load(force = false) {
    clearTimeout(timer);
    const next = await api(`/trails/${id}`), text = JSON.stringify(next);
    if (!alive) return;
    const finished = view?.working && !next.working, changed = text !== seen;
    const newest = view && next.versions.length > view.versions.length ? next.versions.at(-1).id : null;
    view = next;
    seen = text;
    ui.version = newest ?? ui.version ?? (view.versions.findLast((v) => v.runs.length) ?? view.versions.findLast((v) => v.origin !== "damaged") ?? view.versions[0]).id;
    if (finished) { ui.run = null; ui.queue = null; say(view.problem ? `That did not work. ${view.problem}` : "Finished."); traces = {}; }
    if (changed || force) paint();
    await more();
    if (alive && view.working) timer = setTimeout(() => load().catch((e) => { toast(e.message); timer = setTimeout(() => load().catch(() => {}), 5000); }), 900);
  }

  async function more() {
    const r = run();
    if (r?.status === "completed" && !traces[r.id]) {
      const trace = await api(`/runs/${r.id}/trace`);
      if (!alive) return;
      traces[r.id] = trace;
      const mine = trace.failures.filter((f) => f.agent === (ui.agent ?? r.agents[0]));
      if (!mine.some((f) => f.row === ui.row)) ui.row = mine[0]?.row ?? null;
      paint();
    }
    if (!agents && view.plan) {
      agents = await api(`/agents?trail_id=${id}`).catch((e) => { toast(e.message); return []; });
      // Agents made for this dataset come first.
      agents.sort((x, y) => y.name.startsWith(view.title) - x.name.startsWith(view.title) || x.name.localeCompare(y.name));
      if (alive) paint();
    }
  }

  /** Rows of the review, or the comparison, when somebody opens them. */
  async function rows(skip = 0, unsettled = true, focus = false) {
    const v = version(), kind = ui.kind;
    const found = await api(`/versions/${v.id}/review?kind=${kind}&skip=${skip}&limit=1&unsettled=${unsettled}`);
    if (!alive || v !== version() || kind !== ui.kind) return;
    ui.queue = found;
    const place = root.querySelector("#review-body");
    if (place) place.innerHTML = draw.review(ui.queue, ui.kind, view.labels.map((x) => x.label));
    if (focus) (root.querySelector(focus === true ? "#review-form button" : focus) ?? root.querySelector("#review summary"))?.focus({ preventScroll: true });
  }
  const opened = (e) => {
    const d = e.target;
    if (d.id === "review") {
      ui.reviewing = d.open;
      if (d.open && !ui.queue) attempt(() => rows());
    } else if (d.id === "changes") {
      ui.changes = d.open;
      const v = version();
      if (d.open && !compared[v.id]) attempt(async () => { compared[v.id] = await api(`/versions/${v.id}/changes`); if (alive) paint(); });
    } else if (d.id === "again") ui.openAgents = d.open;
  };
  const fresh = () => { ui.queue = null; if (ui.reviewing) return rows(); };

  const start = (path, body, button, method = "POST") => attempt(async () => {
    const made = await api(path, { method, body });
    await load(true);
    return made;
  }, button);

  function choose(ids) { ids.forEach((x) => ui.agents.add(x)); agents = null; }

  const click = (e) => {
    const b = e.target.closest("button");
    if (!b || b.type === "submit") return;
    const d = b.dataset;
    if (d.version) { ui.version = d.version; ui.run = ui.row = null; ui.editing = ui.changes = ui.reviewing = false; ui.queue = null; paint(); more().catch((x) => toast(x.message)); root.querySelector(`[data-version="${d.version}"]`)?.focus({ preventScroll: true }); }
    else if (d.agent) { ui.agent = d.agent; ui.row = traces[run()?.id]?.failures.find((f) => f.agent === d.agent)?.row ?? null; paint(); root.querySelector(`.tab[data-agent="${CSS.escape(d.agent)}"]`)?.focus({ preventScroll: true }); }
    else if (d.row) { ui.row = +d.row; paint(); root.querySelector(`.case[data-row="${d.row}"]`)?.focus({ preventScroll: true }); say(`Row ${d.row} is traced below.`); }
    else if (d.url) start(`/trails/${id}/versions`, { url: d.url }, b);
    else if (d.queue) { ui.kind = d.queue; ui.queue = null; attempt(() => rows(0, true, `[data-queue="${d.queue}"]`)); }
    else if (d.step) attempt(() => rows(ui.queue.skip + Number(d.step), false, `[data-step="${d.step}"]`));
    else if (d.undo) attempt(async () => { await api(`/trails/${id}/reviews/${version().id}/${d.undo}`, { method: "DELETE" }); traces = {}; await rows(ui.queue.skip, false, true); await load(true); }, b);
    else if (d.stop) start(`/runs/${d.stop}/stop`, undefined, b);
    else if (d.do === "accept") attempt(async () => {
      const { settled } = await api(`/versions/${version().id}/review/accept`, { method: "POST" });
      traces = {};
      await rows(0, true, '[data-queue="similar"]');
      await load(true);
      toast(`${int(settled)} ${settled === 1 ? "row is" : "rows are"} settled. Make the corrected version when you are done.`);
    }, b);
    else if (d.do === "free") attempt(async () => { choose((await api(`/trails/${id}/agents/free`, { method: "POST" })).agents); await more(); }, b);
    else if (d.do === "reload") attempt(async () => { agents = null; await more(); }, b);
    else if (d.do === "check") start(`/versions/${version().id}/check`, undefined, b);
    else if (d.do === "edit") { ui.editing = true; paint(); root.querySelector("#p-label").focus(); }
    else if (d.do === "correct") start(`/trails/${id}/correct`, undefined, b);
    else if (d.do === "forget") attempt(async () => { await api(`/trails/${id}`, { method: "DELETE" }); location.hash = "#/work"; }, b);
  };
  const submit = (e) => {
    e.preventDefault();
    const form = e.target, data = new FormData(form), b = e.submitter;
    if (form.id === "plan") {
      const body = readPlan(form);
      attempt(async () => {
        if (!body.inputs.length) throw new Error("Choose at least one column that the agent may see.");
        await api(`/trails/${id}/plan`, { method: "PUT", body });
        ui.editing = false;
        ui.version = view.versions[0].id;
        await load(true);
      }, b);
    } else if (form.id === "agents") {
      ui.agents = new Set(data.getAll("agents"));
      if (!ui.agents.size) toast("Choose at least one agent.");
      else start(`/versions/${version().id}/runs`, { agents: [...ui.agents], trials: ui.trials }, b);
    } else if (form.id === "answers") {
      attempt(async () => {
        const made = await send(data.get("file"), `/trails/${id}/agents/answers`, { name: data.get("name") || "my model" });
        choose([made.id]);
        await more();
        toast(made.answered === made.questions ? `All ${int(made.questions)} questions have an answer. Choose the agent and run it.` : `${int(made.answered)} of ${int(made.questions)} questions have an answer. The others will count as failed.`);
      }, b);
    } else if (form.id === "review-form") {
      const row = Number(form.dataset.row), item = ui.queue.items[0];
      attempt(async () => {
        await api(`/trails/${id}/reviews`, { method: "POST", body: { version_id: version().id, row, right: b.value ? item.label : data.get("right") } });
        traces = {};
        say(`Row ${row} is settled.`);
        await rows(ui.queue.skip + 1, true, true);
        await load(true);
      }, b);
    } else if (form.id === "damage") start(`/versions/${version().id}/damage`, { kind: data.get("kind") }, b);
    else if (form.id === "more") attempt(async () => {
      const made = await send(data.get("file"), `/trails/${id}/versions/upload`, { exact_copy: data.has("exact") });
      await load(true);
      if (made.same_as) toast(`These are exactly the rows of ${made.same_as}, so its verdict stands.`);
    }, b);
    else if (form.id === "settle") {
      const r = run(), row = ui.row;
      attempt(async () => {
        await api(`/trails/${id}/reviews`, { method: "POST", body: { version_id: version().id, row, right: data.get("right") } });
        const left = (traces[r.id]?.failures ?? []).filter((f) => f.agent === ui.agent && f.row !== row && ["data_suspected", "open"].includes(f.cause));
        delete traces[r.id];
        ui.row = left[0]?.row ?? row;
        await fresh();
        await load(true);
        say(`Row ${row} is settled.`);
      }, b);
    }
  };
  const change = (e) => {
    if (e.target.id === "p-label") guard();
    if (e.target.id === "trials") ui.trials = Math.min(10, Math.max(1, Math.round(e.target.value) || 1));
    if (e.target.name === "agents") { if (e.target.checked) ui.agents.add(e.target.value); else ui.agents.delete(e.target.value); }
  };
  root.addEventListener("click", click);
  root.addEventListener("submit", submit);
  root.addEventListener("change", change);
  root.addEventListener("toggle", opened, true);
  attempt(async () => {
    options = await api("/options");
    try { await load(true); } catch (error) {
      if (alive) root.innerHTML = `<section class="page-head theme-light"><div class="wrap"><p class="tag">Workbench</p><h1>Not here.</h1><p class="lede">${esc(error.message)}</p><p style="margin-top:32px"><a class="btn btn-fill" href="#/work">Back to the workbench</a></p></div></section>`;
    }
  });
  return () => {
    alive = false;
    clearTimeout(timer);
    root.removeEventListener("click", click);
    root.removeEventListener("submit", submit);
    root.removeEventListener("change", change);
    root.removeEventListener("toggle", opened, true);
  };
}
