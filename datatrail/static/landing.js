// The landing page: a run that really happened, played back stage by stage.
import * as draw from "./stages.js";

const $ = (id) => document.getElementById(id);
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
const WAITING = [
  ["Find", "DataFindr", "Where the data comes from, and which bytes exactly."],
  ["Verify", "DataSentinel", "The quality gate. PASS, WARNING or BLOCK, before any agent is judged with it."],
  ["Evaluate", "AgentOps", "The approved version, pinned as the test set. That pin is the bridge."],
  ["Trace", "DataTrail", "A failing case, walked back to the exact row, version and verdict behind it."],
];
let examples = [], chosen = null, timers = [], view = null;

const later = (fn, ms) => (reduced ? fn() : timers.push(setTimeout(fn, ms)));

function record(text, tone) {
  const damaged = $("corrupt").checked, version = damaged ? chosen.damaged : chosen.version;
  $("rec-id").textContent = chosen.view.dataset_id;
  $("rec-version").textContent = `v${version.number}, ${draw.short(version.sha256)}${damaged ? " (damaged copy)" : ""}`;
  const verdict = $("rec-verdict");
  verdict.textContent = text;
  verdict.className = `verdict ${tone}`;
  if (!reduced) { void verdict.offsetWidth; verdict.classList.add("bump"); }
}

function reset() {
  timers.forEach(clearTimeout);
  timers = [];
  view = null;
  $("stages").innerHTML = WAITING.map(([title, repo, text], i) => draw.shell(i + 1, title, repo, "waiting", `<p class="empty">${text}</p>`, " ", "example")).join("");
  $("run-note").textContent = "";
  record("NOT RUN", "none");
}

function list() {
  $("ds-list").innerHTML = examples.map((e, i) => `<button type="button" class="ds" data-i="${i}" aria-pressed="${e === chosen}"><span class="ds-name">${draw.esc(e.title)}</span><span class="ds-meta">${draw.int(e.version.rows)} rows, ${draw.esc(e.about)}</span></button>`).join("");
}

function stage(n, state, html, tone) {
  const [title, repo] = WAITING[n - 1];
  $(`example-${n}`).outerHTML = draw.shell(n, title, repo, state, html, tone, "example");
}

function play() {
  reset();
  const damaged = $("corrupt").checked, version = damaged ? chosen.damaged : chosen.version;
  record("RUNNING", "none");
  $("run-note").textContent = `Recorded ${draw.date(version.checked_at)}, shown faster than it happened.`;
  stage(1, "reading", draw.find(chosen.view, version), "active");
  later(() => stage(1, "done", draw.find(chosen.view, version)), 700);
  later(() => {
    stage(2, "checking", draw.verify(chosen.view, version, reduced), "active");
    document.querySelectorAll("#example-2 .stage-body > .checks li").forEach((li, i) => later(() => li.classList.add("shown"), 120 * i));
  }, 800);
  later(() => {
    stage(2, "done", draw.verify(chosen.view, version));
    record(version.verdict, draw.TONE[version.verdict]);
  }, 2000);
  if (version.verdict === "BLOCK") {
    later(() => {
      stage(3, "halted", '<div class="halted"><b>Never reached.</b> A blocked version cannot become a test set, so AgentOps never sees this copy.</div>');
      stage(4, "halted", '<div class="halted"><b>Nothing to trace.</b> The failure was prevented, not investigated.</div>');
      $("run-note").textContent = "Blocked at the gate. That is the system working.";
    }, 2500);
    return;
  }
  later(() => {
    view = { agent: Object.keys(chosen.run.scores)[0], row: null };
    evaluation("done");
  }, 2600);
  later(() => tracing(), 3400);
}

function evaluation(state) {
  const tabs = Object.keys(chosen.run.scores).map((a) => `<button type="button" class="tab" data-agent="${draw.esc(a)}" aria-pressed="${a === view.agent}">${draw.esc(a)}</button>`).join("");
  stage(3, state, `<p><strong class="mono">${draw.esc(chosen.view.dataset_id)}@v${chosen.version.number}</strong> is pinned as the test set, verdict ${draw.verdict(chosen.version.verdict)} on file. Test agents answered ${draw.int(chosen.cases)} cases each:</p>
    <div style="margin-top:16px">${draw.scores(chosen.run)}</div><div class="tabs" role="group" aria-label="Agent">${tabs}</div>${draw.tiles(chosen.after, view.agent, view.row)}
    <p class="hint">Each square is a case. Choose a marked one to trace it.</p>`);
}

function tracing() {
  const failures = chosen.after.failures.filter((f) => f.agent === view.agent);
  const f = failures.find((x) => x.row === view.row) ?? failures[0];
  view.row = f?.row ?? null;
  stage(4, "done", `<div class="moves">
      <div class="step-line"><p class="mono">BEFORE ANYBODY SETTLED A LABEL</p><p>${draw.esc(chosen.before.headline)}</p></div>
      <div class="step-line now"><p class="mono">${draw.esc(chosen.settled_by.toUpperCase())}</p>${draw.answer(chosen.after.counts, chosen.after.headline)}</div>
      ${chosen.again ? `<div class="step-line"><p class="mono">THE PROOF</p><p>${draw.esc(chosen.again)}</p></div>` : ""}
    </div>${f ? draw.chain(chosen.view, chosen.after, f) : ""}`);
  document.querySelectorAll("#example-3 .case[data-row]").forEach((b) => b.setAttribute("aria-pressed", String(+b.dataset.row === view.row)));
}

function closeup() {
  const e = examples[0], f = e.after.failures.find((x) => x.cause === "data" && !x.evidence[0].includes("review")) ?? e.after.failures[0], v = e.version;
  const warned = v.gate.checks.filter((c) => c.state === "warn").length;
  $("closeup").innerHTML = [
    ["The case fails", `Case <code>r-${f.row}</code>: the label says “${draw.esc(f.label)}”, the agent answered “${draw.esc(f.answer)}”. One failure among ${draw.int(e.after.failures.filter((x) => x.agent === f.agent).length)}.`],
    ["The test set is pinned", `The case came from <code>${draw.esc(e.view.dataset_id)}@v${v.number}</code>, the exact version that was evaluated, not whatever the file looks like today.`],
    ["The verdict is on file", `That version passed the gate as ${v.verdict}, with ${warned} ${warned === 1 ? "finding" : "findings"} to review. They travel with the test set.`],
    ["The row is named", `Row <code>${draw.int(f.row)}</code>. ${draw.esc(f.evidence[0])} <strong>${f.cause === "data" ? "It was the data." : ""}</strong>`],
  ].map(([title, text], i) => `<div class="chain-step"><span class="dot">${i + 1}</span><div><h3>${title}</h3><p>${text}</p></div></div>`).join("");
  $("spec").innerHTML = `{
  <span class="a">"dataset_id"</span>: "${draw.esc(e.view.dataset_id)}",
  <span class="a">"version"</span>: "v${v.number}",
  <span class="a">"sha256"</span>: "${v.sha256}",
  <span class="a">"verdict"</span>: "${v.verdict}",          <span class="c">// PASS | WARNING | BLOCK</span>
  "quality_score": ${v.quality_score},
  "checked_at": "${v.checked_at}",
  "checked_by": "DataSentinel",
  "findings": [ <span class="c">/* what the gate warned about */</span> ],
  "test_set": { "cases": ${e.cases} }
}`;
}

function motion() {
  const half = "FIND → VERIFY → EVALUATE → TRACE → AGENT, OR DATA? → ".repeat(4);
  $("marquee-track").innerHTML = `<span>${half}</span><span>${half}</span>`;
  const hero = document.querySelector(".hero");
  if (!reduced && matchMedia("(hover:hover)").matches) {
    const move = (x, y) => { hero.style.setProperty("--mx", x); hero.style.setProperty("--my", y); };
    hero.addEventListener("mousemove", (e) => {
      const r = hero.getBoundingClientRect();
      move(((e.clientX - r.left) / r.width - 0.5).toFixed(3), ((e.clientY - r.top) / r.height - 0.5).toFixed(3));
    });
    hero.addEventListener("mouseleave", () => move(0, 0));
  }
  const bar = $("progress"), page = document.documentElement;
  const scrolled = () => { const most = page.scrollHeight - page.clientHeight; bar.style.width = `${most > 0 ? (100 * page.scrollTop) / most : 0}%`; };
  addEventListener("scroll", scrolled, { passive: true });
  if (reduced || !("IntersectionObserver" in window)) return;
  const parts = document.querySelectorAll("#landing :is(.sec-head,.ledger-row,.steps li,.risks li,.working li,.manifesto-grid > div,.record-grid > *,.closer .wrap > *)");
  const seen = new IntersectionObserver((entries) => entries.forEach(({ isIntersecting, target }) => {
    if (!isIntersecting) return;
    target.classList.add("in");
    seen.unobserve(target);
    setTimeout(() => { target.removeAttribute("data-reveal"); target.style.transitionDelay = ""; }, 1100);
  }), { rootMargin: "0px 0px -8% 0px", threshold: 0.08 });
  parts.forEach((el) => {
    el.setAttribute("data-reveal", "");
    el.style.transitionDelay = `${Math.min([...el.parentNode.children].indexOf(el), 4) * 90}ms`;
    seen.observe(el);
  });
  // Nothing may stay hidden, for example when the page is printed or read by a tool that never scrolls.
  setTimeout(() => parts.forEach((el) => el.classList.add("in")), 1500);
  const ground = new IntersectionObserver((entries) => entries.forEach((e) => { if (e.isIntersecting) bar.style.background = e.target.dataset.progress; }), { rootMargin: "-40% 0px -55% 0px" });
  document.querySelectorAll("[data-progress]").forEach((el) => ground.observe(el));
}

export async function landing() {
  motion();
  let file;
  try {
    const answer = await fetch("recorded.json");
    if (!answer.ok) throw new Error(String(answer.status));
    file = await answer.json();
  } catch {
    $("stages").innerHTML = '<p class="notice"><b>The recorded run could not be loaded.</b> Reload the page, or open the workbench.</p>';
    return;
  }
  examples = file.examples;
  chosen = examples[0];
  $("stats").innerHTML = [[3, "REPOS, UNMERGED"], [1, "SHARED RECORD"], [4, "STAGES"], [examples.length, "RECORDED DATASETS"]].map(([n, text]) => `<div class="stat"><b>${n}</b><span>${text}</span></div>`).join("");
  $("foot-note").textContent = `Example recorded ${draw.date(file.recorded_at)}.`;
  list();
  reset();
  closeup();
  $("ds-list").addEventListener("click", (e) => {
    const button = e.target.closest(".ds");
    if (!button) return;
    chosen = examples[+button.dataset.i];
    list();
    reset();
    $("ds-list").querySelector(`[data-i="${button.dataset.i}"]`).focus();
  });
  $("corrupt").addEventListener("change", reset);
  $("run").addEventListener("click", play);
  $("stages").addEventListener("click", (e) => {
    const tab = e.target.closest(".tab"), tile = e.target.closest(".case[data-row]");
    if (!view || !(tab || tile)) return;
    if (tab) { view.agent = tab.dataset.agent; view.row = null; } else view.row = +tile.dataset.row;
    if (tab) evaluation("done");
    tracing();
    const again = tab ? `.tab[data-agent="${CSS.escape(view.agent)}"]` : `.case[data-row="${view.row}"]`;
    $("example-3").querySelector(again)?.focus();
  });
}
