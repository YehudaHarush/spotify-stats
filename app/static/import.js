// Reads the export in the browser, keeps only the fields the app needs, and uploads one small
// ZIP. IP addresses never leave the computer, and the upload stays far below the host's limit.
// Without JavaScript the form still works and the server drops the same fields.
// Loaded by app.js when a page has data-module; `start` receives the form.
function loadZip(src) {
  return globalThis.fflate ? Promise.resolve() : new Promise((resolve, reject) => {
    const script = Object.assign(document.createElement("script"), { src, onload: resolve });
    script.onerror = () => reject(new Error("The import tool could not be loaded"));
    document.head.append(script);
  });
}

function slim(row) {
  if (!row || typeof row !== "object") return row;
  const kept = {
    ts: row.ts, ms_played: row.ms_played, spotify_track_uri: row.spotify_track_uri,
    master_metadata_track_name: row.master_metadata_track_name,
    master_metadata_album_artist_name: row.master_metadata_album_artist_name,
    master_metadata_album_album_name: row.master_metadata_album_album_name,
  };
  // Only the fact that a row is not music matters, not what was played.
  if (row.spotify_episode_uri || row.episode_name) kept.episode_name = "1";
  if (row.audiobook_uri || row.audiobook_title) kept.audiobook_title = "1";
  return kept;
}

function convert(name, bytes) {
  let rows;
  try {
    rows = JSON.parse(new TextDecoder().decode(bytes));
  } catch {
    throw new Error(`${name} is not valid JSON`);
  }
  if (!Array.isArray(rows) || !rows.length) return null;
  if (rows[0] && "msPlayed" in Object(rows[0])) return [{ msPlayed: 0 }]; // lets the server explain
  if (!("ms_played" in Object(rows[0]))) return null;
  return rows.map(slim);
}

async function send(form, note, open) {
  const button = form.querySelector("button");
  button.disabled = true;
  try {
    await loadZip(form.dataset.zip);
    const output = {};
    let index = 0;
    const add = (name, bytes) => {
      const rows = convert(name, bytes);
      if (rows) output[`${index++}/${name}`] = fflate.strToU8(JSON.stringify(rows));
    };
    for (const file of form.elements.files.files) {
      note.textContent = `Reading ${file.name}…`;
      await new Promise((resolve) => setTimeout(resolve, 30)); // let the message appear
      const bytes = new Uint8Array(await file.arrayBuffer());
      if (bytes[0] === 0x50 && bytes[1] === 0x4b) {
        const wanted = (f) => /\.json$/i.test(f.name) && !f.name.includes("__MACOSX");
        for (const [path, content] of Object.entries(fflate.unzipSync(bytes, { filter: wanted }))) {
          add(path.split("/").pop(), content);
        }
      } else {
        add(file.name, bytes);
      }
    }
    if (!index) throw new Error("No extended streaming history was found in these files");
    note.textContent = "Uploading and counting…";
    const body = new FormData();
    body.append("files", new Blob([fflate.zipSync(output, { level: 6 })]), "history.zip");
    const response = await fetch(form.action, { method: "POST", body, redirect: "manual" });
    if (response.type !== "opaqueredirect") throw new Error(`The import failed (HTTP ${response.status})`);
    open("/status"); // the result is shown there
  } catch (error) {
    note.textContent = `${error.message}. Nothing was imported.`;
    note.classList.add("problem");
    button.disabled = false;
  }
}

export default function start(form, open) {
  const note = form.querySelector("#import-note");
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    send(form, note, open);
  });
}
