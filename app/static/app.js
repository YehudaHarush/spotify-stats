// Navigation without full page loads, plus the few small behaviours every page needs.
// Every address still works as a normal page, so nothing here is required to read the numbers.
const version = document.documentElement.dataset.version;
const PAGES = `pages-${version}`;
const APP_PATH = /^\/($|(top|rhythm|search|status|track|artist|album|share|months|records|days)\b)/;
const FILTERED = /^\/($|top\/|rhythm$)/;
const FRESH_MS = 15000;
const calm = matchMedia("(prefers-reduced-motion: reduce)");
const main = () => document.querySelector("main");

// --- saved pages: in memory, and in the browser's cache for the next launch ------------------
const memory = new Map(); // address -> { html, at }
const loading = new Map(); // address -> promise, so one tap never loads twice
const keyOf = (url) => url.pathname + url.search;
const disk = () => (globalThis.caches ? caches.open(PAGES) : Promise.reject(new Error("no cache")));

async function saved(key) {
  if (memory.has(key)) return memory.get(key);
  const hit = await disk().then((cache) => cache.match(key)).catch(() => null);
  if (!hit) return null;
  const entry = { html: await hit.text(), at: 0 };
  memory.set(key, entry);
  return entry;
}

function save(key, html) {
  memory.set(key, { html, at: Date.now() });
  // "/" opens from the home screen, with the view that was chosen last.
  const keys = key === `/?${decodeURIComponent(viewCookie())}` ? [key, "/"] : [key];
  disk().then((cache) => Promise.all(keys.map((k) => cache.put(k, new Response(html, {
    headers: { "Content-Type": "text/html; charset=utf-8" },
  }))))).catch(() => {});
}

async function forget() {
  memory.clear();
  if (!globalThis.caches) return;
  for (const name of await caches.keys()) if (name.startsWith("pages-")) await caches.delete(name);
}

// --- the last time range and metric ----------------------------------------------------------
const viewCookie = () => document.cookie.match(/(?:^|; )tally_view=([^;]*)/)?.[1] ?? "";

function remember(url) {
  if (!url.searchParams.has("range") || !FILTERED.test(url.pathname)) return;
  const view = new URLSearchParams([...url.searchParams].filter(([k]) => ["range", "by", "from", "to"].includes(k)));
  const text = encodeURIComponent(view);
  if (text !== viewCookie()) {
    const secure = location.protocol === "https:" ? "; Secure" : "";
    document.cookie = `tally_view=${text}; Path=/; Max-Age=31536000; SameSite=Lax${secure}`;
    disk().then((cache) => cache.delete("/")).catch(() => {});
  }
}

function withView(url) {
  if (FILTERED.test(url.pathname) && !url.search) url.search = decodeURIComponent(viewCookie());
  return url;
}

// --- loading and showing ---------------------------------------------------------------------
class Leave extends Error {} // the answer is not a normal page of the app

function load(key) {
  if (!loading.has(key)) {
    loading.set(key, fetch(key, { headers: { Accept: "text/html" } }).then((r) => read(r, key))
      .finally(() => loading.delete(key)));
  }
  return loading.get(key);
}

async function read(response, key) {
  const html = await response.text();
  const doc = new DOMParser().parseFromString(html, "text/html");
  const usual = response.ok && doc.querySelector(".bar");
  if (!usual || doc.documentElement.dataset.version !== version) {
    // Logged out, or a new release: saved pages must not come back. A 404 only drops itself.
    if (usual || response.redirected) await forget();
    else if (key) { memory.delete(key); await disk().then((cache) => cache.delete(key)).catch(() => {}); }
    throw new Leave();
  }
  if (key && !doc.querySelector(".banner.once")) save(key, html);
  return html;
}

let turn = 0; // increases with every navigation, so late answers are ignored
let shown = null; // the HTML now on screen

function show(html, { animate = true } = {}) {
  const doc = new DOMParser().parseFromString(html, "text/html");
  const next = document.adoptNode(doc.querySelector("main"));
  main().replaceWith(next);
  document.title = doc.title;
  shown = html;
  start(next);
  if (animate && !calm.matches) {
    next.animate([{ opacity: 0, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }],
      { duration: 140, easing: "ease-out" });
  }
}

function skeleton() {
  const box = Object.assign(document.createElement("main"), { className: "skeleton", ariaBusy: "true" });
  box.append(...["bone low", "bone tall", ...Array(6).fill("bone row")].map((className) =>
    Object.assign(document.createElement("div"), { className })));
  main().replaceWith(box);
  shown = null;
  scrollTo(0, 0);
}

function markTab(path) {
  const now = path === "/" ? "/" : path.startsWith("/top/") ? "/top/tracks" : /^\/(records|days)\b/.test(path) ? "/rhythm" : path;
  for (const tab of document.querySelectorAll(".tabs a")) {
    if (tab.pathname === now) tab.setAttribute("aria-current", "page"); else tab.removeAttribute("aria-current");
  }
}

async function go(target, { push = true, scroll = 0, fresh = false } = {}) {
  const url = withView(new URL(target, location.href));
  const key = keyOf(url), mine = ++turn;
  const stay = url.pathname === location.pathname && push; // a filter on the same page
  if (stay) {
    // Not a step in the history: swiping back leaves the page instead of undoing each filter.
    history.replaceState(history.state, "", key);
  } else if (push) {
    history.replaceState({ ...history.state, y: scrollY }, "");
    history.pushState({ y: 0 }, "", key);
  }
  hideTip();
  remember(url);
  markTab(url.pathname);
  const place = () => { if (!stay) scrollTo(0, scroll); };

  const old = fresh ? null : await saved(key);
  if (mine !== turn) return;
  if (old) {
    show(old.html, { animate: push && !stay }); // going back, the swipe is the animation
    place();
    if (Date.now() - old.at < FRESH_MS) return;
  }
  const wait = old ? 0 : setTimeout(() => {
    if (mine !== turn) return;
    // A filter keeps the page and the place on screen until the new numbers are here.
    if (stay && !main().matches(".skeleton, .failed")) main().classList.add("waiting"); else skeleton();
  }, 120);
  try {
    const html = await load(key);
    clearTimeout(wait);
    if (mine !== turn) return;
    main().classList.remove("waiting");
    if (html === shown) return;
    show(html, { animate: !old && !stay });
    if (!old) { place(); main().focus({ preventScroll: true }); }
  } catch (error) {
    clearTimeout(wait);
    if (mine !== turn) return;
    if (error instanceof Leave) location.assign(key);
    else if (!old) offline(key);
  }
}

function offline(key) {
  const box = document.createElement("main");
  const retry = Object.assign(document.createElement("button"), { className: "btn", textContent: "Try again" });
  retry.addEventListener("click", () => go(key, { push: false }));
  box.append(Object.assign(document.createElement("p"), { className: "note", textContent: "No connection to the server." }), retry);
  box.className = "failed";
  main().replaceWith(box);
  shown = null;
}

// Runs for the first page and after every change of <main>.
function start(root) {
  for (const element of root.querySelectorAll("[data-module]")) {
    import(element.dataset.module).then((module) => module.default(element, (to) => {
      for (const entry of memory.values()) entry.at = 0; // the data has changed
      go(to, { fresh: true });
    }, forget));
  }
  if (matchMedia("(pointer: fine)").matches) root.querySelector("[autofocus]")?.focus();
}

// --- taps, forms and the back button ----------------------------------------------------------
const plainClick = (e) => !e.defaultPrevented && e.button === 0 && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey;
const appLink = (event) => {
  const link = event.target.closest?.("a[href]");
  return link && link.origin === location.origin && !link.target && APP_PATH.test(link.pathname) ? link : null;
};

document.addEventListener("click", (event) => {
  const toggle = event.target.closest("[data-toggle]");
  if (toggle) {
    const target = document.getElementById(toggle.dataset.toggle);
    target.hidden = !target.hidden;
    toggle.setAttribute("aria-expanded", String(!target.hidden));
    if (!target.hidden) target.querySelector("input[type=date]").focus();
    return;
  }
  const link = plainClick(event) && appLink(event);
  if (!link) return;
  event.preventDefault();
  go(link.href);
});

// The finger is down: start loading tabs and filters before it is up.
document.addEventListener("pointerdown", async (event) => {
  const link = appLink(event);
  if (!link?.closest(".tabs, .seg, .kinds")) return;
  const key = keyOf(withView(new URL(link.href)));
  if (!memory.has(key)) load(key).catch(() => {});
}, { passive: true });
document.addEventListener("touchstart", () => {}, { passive: true }); // iOS needs this for :active

document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (event.defaultPrevented) return;
  if (form.dataset.confirm && !confirm(form.dataset.confirm)) return event.preventDefault();
  const url = new URL(form.action);
  if (form.method === "get") {
    event.preventDefault();
    url.search = new URLSearchParams(new FormData(form));
    go(url);
  } else if (url.pathname === "/sync" || url.pathname === "/disconnect") {
    event.preventDefault();
    const button = event.submitter;
    button.disabled = true;
    try {
      const response = await fetch(url, { method: "POST", body: new URLSearchParams(new FormData(form)) });
      const html = await read(response);
      for (const entry of memory.values()) entry.at = 0;
      turn++;
      show(html);
      scrollTo(0, 0);
    } catch {
      location.assign("/status");
    }
  }
});

// Scroll restoration stays on "auto". With "manual", iOS shows an empty screen under the finger
// during a back swipe whenever the two pages are scrolled differently.
addEventListener("popstate", (event) => go(location.href, { push: false, scroll: event.state?.y ?? 0 }));

// --- chart tooltips ---------------------------------------------------------------------------
const tip = document.createElement("div");
tip.id = "tip";
tip.hidden = true;
document.body.append(tip);
const hideTip = () => { tip.hidden = true; };

function showTip(mark) {
  const [label, value] = mark.dataset.tip.split("|");
  tip.replaceChildren(Object.assign(document.createElement("b"), { textContent: value }), label);
  tip.hidden = false;
  const box = (mark.querySelector("i") || mark).getBoundingClientRect();
  const left = box.left + box.width / 2 - tip.offsetWidth / 2;
  tip.style.left = `${Math.max(8, Math.min(left, document.documentElement.clientWidth - tip.offsetWidth - 8))}px`;
  tip.style.top = `${box.top + scrollY - tip.offsetHeight - 8}px`;
}
for (const type of ["pointerover", "focusin"]) {
  document.addEventListener(type, (event) => {
    const mark = event.target.closest?.("[data-tip]");
    if (mark) showTip(mark); else hideTip();
  });
}
document.addEventListener("focusout", hideTip);
document.addEventListener("keydown", (event) => { if (event.key === "Escape") hideTip(); });

// --- start ------------------------------------------------------------------------------------
// Quietly fetches what is most likely next, one request at a time.
async function warm() {
  if (navigator.connection?.saveData) return;
  const view = decodeURIComponent(viewCookie()) || "range=4w&by=streams";
  const next = [`/top/tracks?${view}`, `/rhythm?${view}`,
    ...[...document.querySelectorAll(".filters a")].map((a) => keyOf(a))];
  for (const key of next) {
    if (document.hidden) return;
    if (!memory.has(key) && key !== keyOf(location)) await load(key).catch(() => {});
  }
}

start(main());
if (document.querySelector(".bar")) {
  remember(new URL(location.href));
  if (!document.querySelector(".banner.once")) {
    // This page may have come from the saved copy, so check for newer numbers.
    const mine = turn, before = main().innerHTML;
    load(keyOf(location)).then((html) => {
      if (mine !== turn) return;
      const doc = new DOMParser().parseFromString(html, "text/html");
      if (doc.querySelector("main").innerHTML !== before) show(html, { animate: false });
      setTimeout(warm, 600);
    }).catch((error) => { if (error instanceof Leave) location.reload(); });
  }
  navigator.serviceWorker?.register("/sw.js", { updateViaCache: "none" }).catch(() => {});
} else if (location.pathname === "/login") {
  forget(); // nobody is logged in, so nothing private stays behind
}
