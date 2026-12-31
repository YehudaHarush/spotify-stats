// Draws the share card of one month, 1080 x 1920, the size of a phone story.
const EDGE = 84, WIDTH = 1080 - 2 * EDGE;

const isRtl = (text) => /[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF]/.test(text.match(/\p{L}/u)?.[0] ?? "");
const loadImage = (src) => new Promise((resolve) => {
  if (!src) return resolve(null);
  const image = new Image();
  image.onload = () => resolve(image);
  image.onerror = () => resolve(null);
  image.src = src;
});

export async function drawCard(canvas, m) {
  const ctx = canvas.getContext("2d"), theme = getComputedStyle(document.documentElement);
  const color = (key) => theme.getPropertyValue(key).trim();
  const num = (value) => Math.round(value).toLocaleString("en-US");
  const text = (words, x, y, size, weight, ink, width) => {
    ctx.font = `${weight} ${size}px Rubik, sans-serif`;
    let shown = String(words);
    if (width && ctx.measureText(shown).width > width) {
      const letters = [...shown];
      while (letters.length && ctx.measureText(letters.join("").trimEnd() + "…").width > width) letters.pop();
      shown = letters.join("").trimEnd() + "…";
    }
    ctx.fillStyle = ink;
    ctx.direction = isRtl(shown) ? "rtl" : "ltr";
    ctx.textAlign = "left";
    ctx.fillText(shown, x, y);
    return ctx.measureText(shown).width;
  };
  const letters = [...m.tracks, ...m.artists].map((r) => r.name).join("") + "0123456789 abc";
  const [image] = await Promise.all([loadImage(m.albums[0].art),
    ...[400, 500, 600].map((w) => document.fonts.load(`${w} 40px Rubik`, letters))]);

  ctx.fillStyle = color("--card");
  ctx.fillRect(0, 0, 1080, 1920);

  // Month, beside the tally mark. Apps cover the top and bottom edge, so both stay free.
  text(m.name, EDGE - 5, 288, 124, 600, color("--text"), 740);
  text(m.year, EDGE, 352, 48, 400, color("--soft"));
  ctx.lineCap = "round"; ctx.lineWidth = 11; ctx.strokeStyle = color("--text");
  ctx.beginPath();
  for (let i = 0; i < 4; i++) { ctx.moveTo(880 + i * 28, 204); ctx.lineTo(880 + i * 28, 288); }
  ctx.stroke();
  ctx.strokeStyle = color("--accent");
  ctx.beginPath(); ctx.moveTo(864, 272); ctx.lineTo(980, 220); ctx.stroke();

  const art = 480, top = 430; // the whole cover, never cropped
  if (image) {
    const scale = art / Math.max(image.naturalWidth, image.naturalHeight);
    ctx.save(); ctx.beginPath(); ctx.roundRect(EDGE, top, art, art, 14); ctx.clip();
    ctx.drawImage(image, EDGE, top, image.naturalWidth * scale, image.naturalHeight * scale);
    ctx.restore();
  } else {
    ctx.fillStyle = color("--raised");
    ctx.beginPath(); ctx.roundRect(EDGE, top, art, art, 14); ctx.fill();
    ctx.font = "600 220px Rubik, sans-serif";
    const letter = [...m.albums[0].name][0].toUpperCase();
    text(letter, EDGE + (art - ctx.measureText(letter).width) / 2, top + art / 2 + 78, 220, 600, color("--soft"));
  }
  const side = EDGE + art + 52, room = 1080 - EDGE - side;
  let big = 150;
  do { ctx.font = `600 ${big}px Rubik, sans-serif`; big -= 6; } while (ctx.measureText(num(m.streams)).width > room);
  text(num(m.streams), side - 5, top + 118, big, 600, color("--accent"));
  text(m.streams === 1 ? "stream" : "streams", side, top + 176, 42, 400, color("--soft"));
  text(num(m.minutes), side, top + 312, 72, 600, color("--text"));
  text("minutes", side, top + 360, 36, 400, color("--soft"));
  text("Top album", side, top + 436, 28, 400, color("--soft"));
  text(m.albums[0].name, side, top + 474, 34, 500, color("--text"), room);

  const column = (title, rows, x) => {
    text(title, x, 1022, 38, 500, color("--soft"));
    rows.forEach((r, i) => {
      const y = 1100 + i * 104;
      text(i + 1, x, y, 40, 600, color("--accent"));
      text(r.name, x + 48, y, 40, 600, color("--text"), 370);
      text(r.artist || `${num(r.streams)} streams`, x + 48, y + 40, 28, 400, color("--soft"), 370);
    });
  };
  column("Top tracks", m.tracks, EDGE);
  column("Top artists", m.artists, 1080 / 2 + 36);

  text("Tally", EDGE, 1690, 32, 600, color("--text"));
  ctx.font = "400 28px Rubik, sans-serif";
  const credit = "Listening data from Spotify";
  text(credit, EDGE + WIDTH - ctx.measureText(credit).width, 1690, 28, 400, color("--soft"));
  canvas.dataset.ready = "true";
}
