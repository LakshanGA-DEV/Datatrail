import { landing } from "./landing.js";
import { trailPage, workbench } from "./workbench.js";

const app = document.getElementById("app"), home = document.getElementById("landing"), main = document.getElementById("main");
let leave = () => {};

export function toast(text) {
  const box = document.getElementById("toast");
  box.firstElementChild.textContent = text;
  box.hidden = !text;
}
document.querySelector("#toast button").addEventListener("click", () => toast(""));

/** Routes start with #/. Every other hash is a place on the landing page. */
async function route() {
  const hash = location.hash, inside = hash.startsWith("#/");
  leave();
  leave = () => {};
  toast("");
  document.body.classList.toggle("page", inside);
  home.hidden = inside;
  app.hidden = !inside;
  const work = document.getElementById("nav-work");
  if (inside) work.setAttribute("aria-current", "page"); else work.removeAttribute("aria-current");
  if (!inside) {
    app.replaceChildren();
    document.title = "DataTrail: agent, or data?";
    if (hash.length > 1) document.getElementById(hash.slice(1))?.scrollIntoView();
    return;
  }
  window.scrollTo(0, 0);
  const [, page, id] = hash.split("/");
  leave = page === "trail" && id ? trailPage(app, id) : workbench(app);
  main.focus({ preventScroll: true });
}

landing();
window.addEventListener("hashchange", route);
route();
