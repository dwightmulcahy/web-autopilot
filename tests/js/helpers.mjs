import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import { JSDOM } from "jsdom";
import utils from "jsdom/lib/generated/idl/webidl2js-api.js";

export function staticFile(name) {
  return fileURLToPath(new URL(`../../src/web_autopilot/web/static/${name}`, import.meta.url));
}

/** A jsdom page with `html`, the given static script run in it, and the gaps jsdom has filled in. */
export function page(html, script, before = () => {}, url = "https://shop.example.com/cart") {
  const dom = new JSDOM(html, { runScripts: "outside-only", url });
  const w = dom.window;
  Object.defineProperty(w.HTMLElement.prototype, "innerText", {
    get() { return this.textContent; }, configurable: true });
  w.CSS = { escape: (s) => s.replace(/[^a-zA-Z0-9_-]/g, (c) => "\\" + c) };
  before(w);
  if (script) {
    const file = staticFile(script);
    // without its sourceURL comment, so coverage is reported against the file
    const code = readFileSync(file, "utf8").replace(/^\/\/# sourceURL=.*$/m, "");
    vm.runInContext(code, dom.getInternalVMContext(), { filename: file });
  }
  return w;
}

export function trusted(w, type, init = {}) {
  const Ctor = type.startsWith("key") ? w.KeyboardEvent : type === "click" ? w.MouseEvent : w.Event;
  const ev = new Ctor(type, { bubbles: true, cancelable: true, ...init });
  utils.implForWrapper(ev).isTrusted = !init.untrusted;     // as if the user did it
  return ev;
}

/** Objects from the jsdom window, as plain data. */
export function plain(value) {
  return JSON.parse(JSON.stringify(value));
}

/** Dispatch as the browser would for a user action (dispatchEvent always marks events untrusted). */
export function fire(w, target, type, init = {}) {
  const ev = trusted(w, type, init);
  if (init.untrusted) return target.dispatchEvent(ev);
  return utils.implForWrapper(target)._dispatch(utils.implForWrapper(ev));
}
