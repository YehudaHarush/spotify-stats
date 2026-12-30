// Draws the share card on a canvas and exports it as a PNG.
// Loaded by app.js when a page has data-module; `start` receives that element.
let data, canvas, ctx, note, color;
const LEFT = 104, WIDTH = 872, ART = 640, TOP = 104;

const font = (size, weight = 400) => `${weight} ${size}px Rubik, sans-serif`;

// Same rule as dir="auto" in HTML: the first strong letter decides.
function direction(text) {
  const strong = text.match(/\p{L}/u);
  return strong && /[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF]/.test(strong[0]) ? "rtl" : "ltr";
}

function write(text, x, y, size, weight, ink, align = "left", dir = direction(text)) {
  ctx.font = font(size, weight);
  ctx.fillStyle = ink;
  ctx.textAlign = align;
  ctx.direction = dir;
  ctx.fillText(text, x, y);
}

function shorten(text, width) {
  if (ctx.measureText(text).width <= width) return text;
  const letters = [...text];
  while (letters.length && ctx.measureText(letters.join("").trimEnd() + "…").width > width) letters.pop();
  return letters.join("").trimEnd() + "…";
}

// Up to two lines, in the largest size that fits.
function fitTitle(text) {
  for (const size of [72, 64, 56, 50]) {
    ctx.font = font(size, 600);
    const lines = [""];
    for (const word of text.split(/\s+/)) {
      const longer = lines.at(-1) ? `${lines.at(-1)} ${word}` : word;
      if (ctx.measureText(longer).width <= WIDTH) lines[lines.length - 1] = longer;
      else lines.push(word);
    }
    const fits = lines.length <= 2 && lines.every((l) => ctx.measureText(l).width <= WIDTH);
    if (fits) return { size, lines };
    if (size === 50) return { size, lines: [shorten(lines[0], WIDTH), ...(lines.length > 1 ? [shorten(lines.slice(1).join(" "), WIDTH)] : [])] };
  }
}

function loadImage(src) {
  return new Promise((resolve) => {
    if (!src) return resolve(null);
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => resolve(null);
    image.src = src;
  });
}

function drawArt(image) {
  ctx.save();
  ctx.beginPath();
  ctx.roundRect(LEFT, TOP, ART, ART, 14);
  ctx.clip();
  ctx.fillStyle = image ? color("--bg") : color("--raised");
  ctx.fillRect(LEFT, TOP, ART, ART);
  if (image) { // whole picture, never cropped
    const scale = ART / Math.max(image.naturalWidth, image.naturalHeight);
    const w = image.naturalWidth * scale, h = image.naturalHeight * scale;
    ctx.drawImage(image, LEFT + (ART - w) / 2, TOP + (ART - h) / 2, w, h);
  } else {
    ctx.textBaseline = "middle";
    write([...data.name][0].toUpperCase(), LEFT + ART / 2, TOP + ART / 2 + 14, 300, 600, color("--soft"), "center");
    ctx.textBaseline = "alphabetic";
  }
  ctx.restore();
}

function drawTally(x, y) {
  ctx.lineCap = "round";
  ctx.lineWidth = 9;
  ctx.strokeStyle = color("--text");
  ctx.beginPath();
  for (let i = 0; i < 4; i++) { ctx.moveTo(x + 14 + i * 24, y); ctx.lineTo(x + 14 + i * 24, y + 72); }
  ctx.stroke();
  ctx.strokeStyle = color("--accent");
  ctx.beginPath(); ctx.moveTo(x, y + 58); ctx.lineTo(x + 100, y + 14); ctx.stroke();
}

async function draw() {
  const all = data.name + (data.artist || "");
  await Promise.all([400, 500, 600].map((w) => document.fonts.load(font(40, w), all + "0123456789 abc")));
  const image = await loadImage(data.art);

  ctx.fillStyle = color("--bg");
  ctx.fillRect(0, 0, 1080, 1350);
  ctx.fillStyle = color("--card");
  ctx.beginPath(); ctx.roundRect(40, 40, 1000, 1270, 60); ctx.fill();

  drawArt(image);
  const side = LEFT + ART + 44;
  drawTally(side + 4, TOP + 8);
  write("First play", side, TOP + ART - 162, 26, 400, color("--soft"));
  write(data.first, side, TOP + ART - 126, 29, 500, color("--text"));
  write("Last play", side, TOP + ART - 46, 26, 400, color("--soft"));
  write(data.last, side, TOP + ART - 10, 29, 500, color("--text"));

  const title = fitTitle(data.name);
  let y = TOP + ART + 40;
  for (const line of title.lines) { y += title.size * 1.08; write(line, LEFT, y, title.size, 600, color("--text"), "left", direction(data.name)); }
  if (data.artist) {
    y += 52;
    ctx.font = font(38, 400);
    write(shorten(data.artist, WIDTH), LEFT, y, 38, 400, color("--soft"));
  }

  // The numbers sit at the bottom, whatever the length of the title.
  write(data.streams, LEFT - 4, 1132, 132, 600, color("--accent"));
  const after = LEFT + ctx.measureText(data.streams).width + 14;
  write(data.streamsLabel, after, 1132, 42, 400, color("--soft"));
  let x = LEFT;
  for (const [value, label] of data.facts) {
    write(value, x, 1212, 46, 600, color("--text"));
    x += ctx.measureText(value).width + 12;
    write(label, x, 1212, 30, 400, color("--soft"));
    x += ctx.measureText(label).width + 44;
  }
  write("Tally", LEFT, 1274, 26, 600, color("--soft"));
  write("Listening data from Spotify", LEFT + WIDTH, 1274, 26, 400, color("--soft"), "right");

  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
  const safe = data.name.replace(/[\\/:*?"<>|\u0000-\u001f]/g, " ").trim() || data.kind;
  const file = new File([blob], `${safe}.png`, { type: "image/png" });
  const download = document.getElementById("download");
  download.disabled = false;
  download.addEventListener("click", () => {
    const link = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: file.name });
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  });
  const share = document.getElementById("share");
  if (navigator.canShare?.({ files: [file] })) {
    share.hidden = false;
    share.addEventListener("click", () => navigator.share({ files: [file] }).catch((error) => {
      if (error.name !== "AbortError") note.textContent = "Sharing did not work. Download the PNG instead.";
    }));
  }
  if (data.art && !image) note.textContent = "The cover could not be loaded, so the card uses a letter instead.";
  canvas.dataset.ready = "true";
}

export default function start(root) {
  data = JSON.parse(document.getElementById("card-data").textContent);
  canvas = root.querySelector("#card");
  ctx = canvas.getContext("2d");
  note = root.querySelector("#share-note");
  const theme = getComputedStyle(document.documentElement);
  color = (name) => theme.getPropertyValue(name).trim();
  return draw();
}
