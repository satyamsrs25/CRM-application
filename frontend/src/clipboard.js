// Copying text to the clipboard. The Clipboard API is used where the browser offers it (a secure page: https or localhost);
// where it is missing or refuses (no permission, page not focused), the text is copied from a hidden text box instead.
// Resolves true only when the text was copied. `host` is where the hidden text box goes (inside an open dialog, so the
// dialog keeps its focus); the page's body by default.
export async function copyText(text, { host, env = globalThis } = {}) {
  const clipboard = env.navigator?.clipboard;
  if (typeof clipboard?.writeText === "function" && env.isSecureContext !== false) {
    try {
      await clipboard.writeText(text);
      return true;
    } catch {
      // refused: fall through to the text box
    }
  }
  return copyWithTextBox(text, env.document, host);
}

function copyWithTextBox(text, doc, host) {
  const parent = host || doc?.body;
  if (!parent || typeof doc?.execCommand !== "function") return false;
  const box = doc.createElement("textarea");
  box.value = text;
  box.setAttribute("readonly", "");
  box.setAttribute("aria-hidden", "true");
  box.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;padding:0;border:0;opacity:0;pointer-events:none";
  const focused = doc.activeElement;
  parent.appendChild(box);
  let copied = false;
  try {
    box.select();
    copied = doc.execCommand("copy") === true;
  } catch {
    copied = false;
  } finally {
    box.remove();
    focused?.focus?.({ preventScroll: true });
  }
  return copied;
}
