// The Records page after a tap on the milestone card: show the milestone, and let the card go.
let done = null; // a refresh or the back button must not scroll again

export default function start(section, refresh, forget) {
  const id = section.dataset.new;
  if (!id || id === done) return;
  done = id;
  section.scrollIntoView();
  fetch(`/records/opened/${id}`, { method: "POST" }).then((r) => r.ok && forget()).catch(() => {});
}
