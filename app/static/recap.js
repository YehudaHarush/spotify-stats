// The grid of months and the full-screen story of one month.
import { drawCard } from "./recap-card.js";

const esc = (text) => String(text).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const num = (value) => Math.round(value).toLocaleString("en-US");
const name = (text, cls = "") => `<span class="nm ${cls}" dir="auto">${esc(text)}</span>`;
const word = (count, one) => `${one}${count === 1 ? "" : "s"}`;
const picture = (item, cls) => item.img ? `<img class="${cls}" src="${esc(cls === "cover" ? item.big : item.img)}" alt="">`
  : `<span class="${cls} tile" aria-hidden="true">${esc([...item.name][0].toUpperCase())}</span>`;
const hour = (h) => `${String(h % 24).padStart(2, "0")}:00`;

function ranking(rows) {
  const [first, ...rest] = rows;
  return `<div class="first">${picture(first, "cover")}
      <div class="line"><div>${name(first.name)}${first.artist ? name(first.artist, "quiet") : ""}</div><span class="count">${num(first.streams)}</span></div></div>
    <ol class="rest" start="2">${rest.map((r, i) => `<li><span class="n">${i + 2}</span>${picture(r, "art")}
      <div>${name(r.name)}${r.artist ? name(r.artist, "sub") : ""}</div><span class="count">${num(r.streams)}</span></li>`).join("")}</ol>`;
}

function calendar(m) {
  const peak = Math.max(...m.days), best = m.days.indexOf(peak);
  const cells = m.days.map((n, i) => `<span class="${i === best ? "best" : n ? `l${Math.min(4, 1 + Math.floor(4 * n / peak))}` : ""}">${i + 1}</span>`);
  return `<div class="cal" aria-hidden="true">${[..."SMTWTFS"].map((d) => `<span class="wd">${d}</span>`).join("")}${
    '<span class="gap"></span>'.repeat(m.firstWeekday)}${cells.join("")}</div>`;
}

function versus(label, now, before, m) {
  const top = Math.max(now, before) || 1, change = before ? Math.round(100 * (now - before) / before) : null;
  return `<div><h3>${label}${change === null ? "" : `<b>${change > 0 ? "+" : change < 0 ? "−" : ""}${Math.abs(change)}%</b>`}</h3>
    <div class="vs"><span>${m.name.slice(0, 3)}</span><i class="now" style="width:${100 * now / top}%"></i><span>${num(now)}</span></div>
    <div class="vs quiet"><span>${m.prev.name.slice(0, 3)}</span><i style="width:${100 * before / top}%"></i><span>${num(before)}</span></div></div>`;
}

const slide = (title, body) => `<section class="slide"><h2>${title}</h2><div class="body">${body}</div></section>`;

function screens(m) {
  const numbers = `<p class="huge">${num(m.streams)}<small>${word(m.streams, "stream")}</small></p>
    <div class="pair"><p><b>${num(m.minutes)}</b>minutes</p><p><b>${num(m.trackCount)}</b>${word(m.trackCount, "song")}</p><p><b>${num(m.artistCount)}</b>${word(m.artistCount, "artist")}</p></div>${m.since ? `<p class="mid">Counted since ${m.since}</p>` : ""}`;
  const list = [];
  const add = (html, tone = "") => list.push({ html, tone });
  if (m.sparse) { // too few plays for a story: everything on one screen
    add(slide(`${m.name} ${m.year}`, `${numbers}<ol class="rest">${m.tracks.slice(0, 3).map((r, i) => `<li><span class="n">${i + 1}</span>${picture(r, "art")}<div>${name(r.name)}${name(r.artist, "sub")}</div><span class="count">${num(r.streams)}</span></li>`).join("")}</ol>`));
    return list;
  }
  const peakDay = Math.max(...m.days), day = m.days.indexOf(peakDay);
  const weekday = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"][(m.firstWeekday + day) % 7];
  const peakHour = Math.max(...m.hours), at = m.hours.indexOf(peakHour);
  add(slide("Your month in music", `${picture(m.albums[0], "cover")}<p class="large">${m.name}<br>${m.year}</p>`), "deep");
  add(slide("In total", numbers), "green");
  add(slide("Top tracks", ranking(m.tracks)));
  add(slide("Top artists", ranking(m.artists)));
  add(slide("Top albums", ranking(m.albums)));
  add(slide("Busiest day", `<div><p class="large">${weekday}</p><p class="mid quiet">${day + 1} ${m.name}</p></div>${calendar(m)}<p class="mid"><b class="green">${num(peakDay)}</b> ${word(peakDay, "stream")}</p>`));
  add(slide("Peak hour", `<div><p class="large">${hour(at)}–${hour(at + 1)}</p><p class="mid quiet">${num(peakHour)} ${word(peakHour, "stream")} this month</p></div>
    <div aria-hidden="true"><div class="hrs">${m.hours.map((n) => `<i class="${n === peakHour ? "best" : ""}" style="height:${100 * n / peakHour}%"></i>`).join("")}</div><div class="hrl"><span>00</span><span>06</span><span>12</span><span>18</span></div></div>`));
  if (m.fresh?.length) add(slide("New artists", `<p class="huge green">${num(m.freshCount)}<small class="quiet">played for the first time</small></p>
    <ol class="rest">${m.fresh.slice(0, 4).map((r, i) => `<li><span class="n">${i + 1}</span>${picture(r, "art")}${name(r.name)}<span class="count">${num(r.streams)}</span></li>`).join("")}</ol>`));
  if (m.prev?.streams) add(slide(`Compared with ${m.prev.name}`, `<div class="versus">${versus("Streams", m.streams, m.prev.streams, m)}${versus("Minutes", m.minutes, m.prev.minutes, m)}${versus("Artists", m.artistCount, m.prev.artistCount, m)}</div>`));
  add(`<section class="slide final"><div class="hold"><canvas width="1080" height="1920" role="img" aria-label="Share card for ${m.name} ${m.year}"></canvas></div>
    <div><p class="actions"><button class="btn" data-share hidden>Share</button><button class="btn quiet" data-save disabled>Download</button></p><p class="note" role="status"></p></div></section>`);
  return list;
}

// The PNG is made before the first tap: phones allow sharing only right after one.
async function prepareCard(root, month) {
  const canvas = root.querySelector("canvas"), note = root.querySelector(".note");
  await drawCard(canvas, month);
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
  const file = new File([blob], `Tally ${month.name} ${month.year}.png`, { type: "image/png" });
  const save = root.querySelector("[data-save]"), share = root.querySelector("[data-share]");
  save.disabled = false;
  save.addEventListener("click", () => {
    const link = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: file.name });
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  });
  if (!navigator.canShare?.({ files: [file] })) return;
  share.hidden = false;
  share.addEventListener("click", () => navigator.share({ files: [file] }).catch((error) => {
    if (error.name !== "AbortError") note.textContent = "Sharing did not work. Download the image instead.";
  }));
}

function openStory(month) {
  const list = screens(month), box = document.createElement("dialog");
  box.className = "story";
  box.setAttribute("aria-label", `${month.name} ${month.year}`);
  box.innerHTML = `<div class="stage"><div class="steps" aria-hidden="true">${"<i></i>".repeat(list.length)}</div>
    <button class="zone back" aria-label="Previous"></button><button class="zone next" aria-label="Next"></button>
    <div class="screen" style="height:100%" aria-live="polite"></div>
    <button class="shut" aria-label="Close"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5l14 14M19 5 5 19"/></svg></button></div>`;
  const stage = box.querySelector(".stage"), screen = box.querySelector(".screen"), steps = [...box.querySelectorAll(".steps i")];
  screen.style.pointerEvents = "none";
  screen.style.position = "relative";
  screen.style.zIndex = 2;
  let at = 0;
  const show = (to) => {
    if (to < 0 || to >= list.length) return;
    at = to;
    stage.dataset.tone = list[at].tone;
    screen.innerHTML = list[at].html;
    steps.forEach((s, i) => s.classList.toggle("on", i <= at));
    if (screen.querySelector("canvas")) prepareCard(screen, month);
  };
  // Tap the right side for the next screen and the left side to go back. Swipe down to close.
  let from = null, swiped = false;
  stage.addEventListener("pointerdown", (e) => { from = [e.clientX, e.clientY]; swiped = false; });
  stage.addEventListener("pointerup", (e) => {
    if (!from) return;
    const dx = e.clientX - from[0], dy = e.clientY - from[1];
    from = null;
    if (dy > 90 && dy > Math.abs(dx)) { swiped = true; box.close(); }
    else if (Math.abs(dx) > 50) { swiped = true; show(at + (dx < 0 ? 1 : -1)); }
  });
  stage.addEventListener("click", (e) => {
    if (swiped && e.detail) return;
    if (e.target.closest(".back")) show(at - 1);
    else if (e.target.closest(".next")) show(at + 1);
    else if (e.target.closest(".shut")) box.close();
  });
  box.addEventListener("keydown", (e) => {
    if (e.key === "ArrowRight") show(at + 1);
    if (e.key === "ArrowLeft") show(at - 1);
  });
  box.addEventListener("close", () => box.remove());
  document.body.append(box);
  show(0);
  box.showModal();
  return box;
}

export default function start(grid, refresh, forget) {
  const note = document.getElementById("recap-note");
  let busy = false;
  grid.addEventListener("click", async (event) => {
    const tile = event.target.closest("[data-month]");
    if (!tile || busy) return;
    busy = true;
    note.textContent = "";
    try {
      const address = `/months/${tile.dataset.month}`, response = await fetch(address);
      if (response.redirected) return location.reload(); // logged out
      if (!response.ok) throw new Error(response.status);
      const box = openStory(await response.json());
      // Opening it once is enough: "New" and the card on Home go away.
      const opened = "new" in tile.dataset
        ? fetch(`${address}/opened`, { method: "POST" }).then((r) => r.ok && forget()).catch(() => {}) : null;
      // The story gets its own step in the history, so going back returns to the grid.
      history.replaceState({ ...history.state, y: scrollY }, "");
      history.pushState({ y: scrollY }, "");
      let wentBack = false;
      const leave = () => { wentBack = true; box.close(); };
      addEventListener("popstate", leave, { once: true });
      box.addEventListener("close", async () => {
        removeEventListener("popstate", leave);
        await opened;
        if (!wentBack) history.back();
        else if (opened) refresh(location.href);
      });
    } catch {
      note.textContent = "The recap could not be loaded. Check the connection and try again.";
    } finally {
      busy = false;
    }
  });
}
