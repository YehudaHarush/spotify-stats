// Buttons that save or share a finished image.
// On iPhone and iPad a download only opens a file preview, so there is one button, which opens
// the system's share sheet. "Save Image" in it puts the image in Photos.
const isApple = /iPhone|iPad|iPod/.test(navigator.userAgent)
  || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

// The image must exist before the tap: phones allow sharing only right after one.
export function offerImage(blob, name, { save, share, note }) {
  const file = new File([blob], name, { type: "image/png" });
  const canShare = navigator.canShare?.({ files: [file] });
  save.disabled = false;
  save.hidden = Boolean(isApple && canShare);
  save.addEventListener("click", () => {
    const link = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: name });
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  });
  if (!canShare) return;
  if (isApple) {
    share.textContent = "Save or share";
    share.classList.remove("quiet");
  }
  share.hidden = false;
  share.addEventListener("click", () => navigator.share({ files: [file] }).catch((error) => {
    if (error.name === "AbortError") return; // closed without choosing
    save.hidden = false;
    note.textContent = "Sharing did not work. Download the image instead.";
  }));
}
