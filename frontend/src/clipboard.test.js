// Copy in the Outreach Agent: the clipboard helper and what the Copy button copies
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { copyText } from "./clipboard.js";

// a tiny stand-in for the page: records the text box and the copy command
function fakePage({ execResult = true, execThrows = false } = {}) {
  const page = { appended: [], removed: 0, copiedText: null, focused: 0 };
  const active = { focus: () => { page.focused += 1; } };
  const body = { appendChild: (el) => { page.appended.push(el); el.parent = body; } };
  page.document = {
    body,
    activeElement: active,
    createElement: () => {
      const el = { value: "", style: {}, attrs: {}, selected: false };
      el.setAttribute = (k, v) => { el.attrs[k] = v; };
      el.select = () => { el.selected = true; };
      el.remove = () => { page.removed += 1; };
      return el;
    },
    execCommand: (cmd) => {
      if (execThrows) throw new Error("not allowed");
      const box = page.appended[page.appended.length - 1];
      if (cmd === "copy" && box?.selected) page.copiedText = box.value;
      return execResult;
    },
  };
  return page;
}

test("copyText uses the Clipboard API on a secure page", async () => {
  const page = fakePage();
  let written = null;
  const env = { isSecureContext: true, navigator: { clipboard: { writeText: async (t) => { written = t; } } }, document: page.document };
  assert.equal(await copyText("Subject: Hi\n\nHello", { env }), true);
  assert.equal(written, "Subject: Hi\n\nHello");
  assert.equal(page.appended.length, 0, "no text box needed");
});

test("copyText falls back to a hidden text box when the Clipboard API refuses, and cleans up", async () => {
  const page = fakePage();
  const env = { isSecureContext: true, navigator: { clipboard: { writeText: async () => { throw new Error("Document is not focused"); } } }, document: page.document };
  assert.equal(await copyText("Hello", { env }), true);
  assert.equal(page.copiedText, "Hello");
  assert.equal(page.removed, 1, "the text box is removed");
  assert.equal(page.focused, 1, "the focus goes back where it was");
});

test("copyText uses the text box where there is no Clipboard API (a plain http page), inside the given host", async () => {
  const page = fakePage();
  const host = { appendChild: (el) => { page.appended.push(el); el.parent = host; } };
  const env = { isSecureContext: false, navigator: {}, document: page.document };
  assert.equal(await copyText("Hi there", { env, host }), true);
  assert.equal(page.appended[0].parent, host);
  assert.equal(page.copiedText, "Hi there");
});

test("copyText reports failure when nothing can copy", async () => {
  const refused = { isSecureContext: true, navigator: { clipboard: { writeText: async () => { throw new Error("denied"); } } } };
  assert.equal(await copyText("x", { env: { ...refused, document: fakePage({ execResult: false }).document } }), false);
  const page = fakePage({ execThrows: true });
  assert.equal(await copyText("x", { env: { ...refused, document: page.document } }), false);
  assert.equal(page.removed, 1, "the text box is removed even when the copy command throws");
  assert.equal(await copyText("x", { env: { navigator: {} } }), false, "no page at all");
});

test("Outreach Agent Copy: subject and body or the message, never the notes; tick only after it worked; LinkedIn after the copy", () => {
  const source = readFileSync(new URL("./OutreachAgent.jsx", import.meta.url), "utf8");
  const handler = source.slice(source.indexOf("const copy = async"), source.indexOf("// Splits \"profile text"));
  assert.match(handler, /`Subject: \$\{subject\}\\n\\n\$\{draft\.body\}` : draft\.body/);
  assert.doesNotMatch(handler, /notes/);
  const copyAt = handler.indexOf("await copyText(");
  assert.ok(copyAt > 0 && copyAt < handler.indexOf("if (!ok) return;"));
  assert.ok(handler.indexOf("if (!ok) return;") < handler.indexOf("window.open("), "LinkedIn opens only after a successful copy");
  assert.match(handler, /setTimeout\([^]*?, 2000\)/, "the tick goes back to the copy icon after two seconds");
  assert.match(source, /const copied = copyResult\?\.id === draft\.id \? copyResult\.ok : null;/, "feedback only on the clicked response");
  assert.match(source, /copied === false && <p role="alert"/, "a failed copy says so");
});
