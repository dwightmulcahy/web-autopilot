import { test } from "node:test";
import assert from "node:assert/strict";
import { fire, page, plain } from "./helpers.mjs";

const FORM = `
<form id="f">
  <label for="q">Search flights</label><input id="q" name="q" placeholder="From">
  <label>Password <input type="password" name="pw"></label>
  <input name="code" autocomplete="one-time-code" aria-label="Code">
  <input name="pin_entry" placeholder="PIN">
  <input name="nick" data-wa-secret="true">
  <select name="size" aria-label="Size"><option value="s">Small</option><option value="l">Large</option></select>
  <label><input type="checkbox" name="gift" id="gift"> Gift wrap</label>
  <input type="radio" name="r" value="1" aria-label="One">
  <textarea name="note" aria-labelledby="note-label"></textarea><span id="note-label">Note to seller</span>
  <button type="submit" data-testid="buy">Buy now</button>
  <button type="button" id="x1234567">Random id</button>
  <input type="submit" value="Send">
</form>
<div><a href="/next">Next page</a><a href="/next">Next page</a></div>
<div role="tab" aria-label="Details tab">Details</div>
<span id="loose">Loose text</span><h2>Heading here</h2>
<input type="search" name="s"><input type="email" name="e"><input type="url" name="u"><input type="tel" name="t">
<input type="button" value="Plain"><input type="reset" value="Reset"><input type="image" alt="Go"><input type="date" name="d">`;

function recorder() {
  const events = [];
  const w = page(FORM, "recorder.js", (win) => { win.__waRecord = (e) => events.push(plain(e)); });
  return { w, d: w.document, events, api: w.__waRecorder };
}

function type(w, el, value) {
  el.focus();
  el.value = value;
  fire(w, el, "input");
}

test("typing is coalesced into one fill when the field loses focus", () => {
  const { w, d, events } = recorder();
  const q = d.getElementById("q");
  type(w, q, "Bos");
  type(w, q, "Boston");
  assert.equal(events.length, 0);
  fire(w, q, "focusout");
  assert.equal(events.length, 1);
  assert.equal(events[0].type, "fill");
  assert.equal(events[0].value, "Boston");
  assert.deepEqual(plain(events[0].target.candidates[0]), { kind: "role", value: "textbox", name: "^Search flights$" });
  assert.ok(events[0].target.candidates.some((c) => c.kind === "label"));
  assert.ok(events[0].target.candidates.some((c) => c.kind === "placeholder" && c.value === "^From$"));
  assert.ok(events[0].target.candidates.some((c) => c.value === "#q"));
  assert.equal(events[0].target.fingerprint.text, "Search flights");
});

test("secret fields never send their value", () => {
  const { w, d, events } = recorder();
  for (const name of ["pw", "code", "pin_entry", "nick"]) {
    const el = d.querySelector(`[name=${name}]`);
    type(w, el, "hunter2");
    fire(w, el, "change");
  }
  assert.equal(events.length, 4);
  for (const e of events) {
    assert.equal(e.secret, true);
    assert.equal(e.value, undefined);
    assert.ok(!JSON.stringify(e).includes("hunter2"));
  }
  assert.equal(events[0].hint, "pw");
});

test("switching fields sends the previous one", () => {
  const { w, d, events } = recorder();
  type(w, d.getElementById("q"), "a");
  type(w, d.querySelector("textarea"), "hello");
  assert.equal(events.length, 1);
  assert.equal(events[0].value, "a");
  fire(w, d.querySelector("textarea"), "change");
  assert.equal(events[1].target.candidates[0].name, "^Note to seller$");
});

test("selects, checkboxes and radios are recorded from change", () => {
  const { w, d, events } = recorder();
  const select = d.querySelector("select");
  select.selectedIndex = 1;
  fire(w, select, "change");
  const box = d.getElementById("gift");
  box.checked = true;
  fire(w, box, "change");
  d.querySelector("[type=radio]").checked = true;
  fire(w, d.querySelector("[type=radio]"), "change");
  assert.deepEqual(plain(events.map((e) => [e.type, e.value ?? e.checked])), [["select", "Large"], ["check", true], ["check", true]]);
  assert.equal(events[0].target.candidates[0].value, "combobox");
  const empty = d.createElement("select");
  d.body.append(empty);
  fire(w, empty, "change");
  assert.equal(events.at(-1).value, "");
  fire(w, d.getElementById("loose"), "change");
  assert.equal(events.length, 4);
});

test("clicks: buttons, submit, links, roles, labels and ignored targets", () => {
  const { w, d, events } = recorder();
  const click = (el, init) => fire(w, el, "click", init);
  click(d.querySelector("[data-testid=buy]"));
  assert.equal(events[0].submit, true);
  assert.deepEqual(plain(events[0].target.candidates[0]), { kind: "testid", value: "buy" });
  click(d.querySelector("[type=submit][value=Send]"));
  assert.equal(events[1].submit, true);
  assert.equal(events[1].target.candidates[0].name, "^Send$");
  click(d.getElementById("x1234567"));
  assert.ok(!events[2].target.candidates.some((c) => c.value === "#x1234567"), "random-looking ids are skipped");
  click(d.querySelector("a"));                     // two identical links: no unique css path for the first
  assert.equal(events[3].target.candidates[0].value, "link");
  click(d.querySelector("[role=tab]"));
  assert.equal(events[4].target.candidates[0].value, "tab");
  click(d.querySelector("h2"));
  assert.equal(events[5].target.candidates[0].value, "heading");
  const clicks = () => events.filter((e) => e.type === "click").length;
  const n = clicks();
  click(d.getElementById("gift"));                 // checkbox: recorded from change, not as a click
  click(d.getElementById("q"));                    // text field: recorded from input
  click(d.querySelector("option"));
  click(d.getElementById("gift").closest("label"));  // label of a control
  click(d.getElementById("loose"), { untrusted: true });
  d.body.dispatchEvent(new w.Event("click", { bubbles: true }));     // untrusted
  assert.equal(clicks(), n);
  assert.deepEqual(events.slice(-2).map((e) => [e.type, e.checked]), [["check", true], ["check", false]]);
  click(d.getElementById("loose"));
  assert.ok(events.at(-1).target.candidates.length >= 1);
});

test("Enter in a field is a press; elsewhere it isn't", () => {
  const { w, d, events } = recorder();
  type(w, d.getElementById("q"), "BOS");
  fire(w, d.getElementById("q"), "keydown", { key: "Enter" });
  assert.deepEqual(plain(events.map((e) => e.type)), ["fill", "press"]);
  assert.equal(events[1].inForm, true);
  fire(w, d.querySelector("textarea"), "keydown", { key: "Enter" });
  fire(w, d.getElementById("q"), "keydown", { key: "a" });
  fire(w, d.getElementById("q"), "keydown", { key: "Enter", untrusted: true });
  fire(w, d.querySelector("[type=search]"), "keydown", { key: "Enter" });
  assert.equal(events.length, 3);
  assert.equal(events[2].inForm, false);
});

test("roles of input types and fingerprints", () => {
  const { d, api } = recorder();
  const role = (sel) => api.candidates(d.querySelector(sel)).find((c) => c.kind === "role");
  assert.equal(api.candidates(d.querySelector("[type=search]"))[0].kind, "css");     // no name: no role candidate
  d.querySelector("[type=search]").setAttribute("aria-label", "Find");
  assert.equal(role("[type=search]").value, "searchbox");
  for (const [sel, want] of [["[type=email]", "textbox"], ["[type=button]", "button"], ["[type=reset]", "button"],
                             ["[type=image]", "button"]]) {
    d.querySelector(sel).setAttribute("aria-label", "x");
    assert.equal(role(sel).value, want, sel);
  }
  d.querySelector("[type=date]").setAttribute("aria-label", "When");
  assert.equal(role("[type=date]"), undefined);
  const fp = api.fingerprint(d.querySelector("[name=pw]"));
  assert.deepEqual(plain(fp), { tag: "input", type: "password", name: "pw", text: "Password" });
  assert.equal(api.isSecret(d.getElementById("q")), false);
  const img = d.createElement("img");
  img.setAttribute("alt", "Logo");
  d.body.append(img);
  assert.equal(api.fingerprint(img).text, "Logo");
  const titled = d.createElement("div");
  titled.setAttribute("title", "Tip");
  d.body.append(titled);
  assert.equal(api.fingerprint(titled).text, "Tip");
  const bare = d.createElement("input");
  d.body.append(bare);
  assert.deepEqual(plain(api.fingerprint(bare)), { tag: "input" });
});

test("aria-labelledby pointing nowhere, bad selectors and running twice", () => {
  const { w, d, api, events } = recorder();
  const el = d.createElement("input");
  el.setAttribute("aria-labelledby", "missing");
  el.name = 'we"ird';
  d.body.append(el);
  assert.ok(api.candidates(el).some((c) => c.value === 'input[name="we\\"ird"]'));
  const holder = d.createElement("div");
  holder.id = "box";
  holder.innerHTML = "<span></span><span></span>";
  d.body.append(holder);
  assert.equal(api.candidates(holder.children[1]).at(-1).value, "#box > span:nth-of-type(2)");
  w.document.querySelectorAll = () => { throw new Error("bad selector"); };
  assert.equal(api.candidates(holder.children[1]).length, 0);
  const before = w.__waRecorder;
  w.eval("1");
  assert.equal(w.__waRecorder, before);
  api.flush();
  assert.equal(events.length, 0);
});

test("a missing binding is ignored and the script runs once", () => {
  const w = page(FORM, "recorder.js");
  fire(w, w.document.querySelector("[data-testid=buy]"), "click");
  const again = page(FORM, null, (win) => { win.__waRecorder = { already: true }; });
  assert.ok(again.__waRecorder.already);
});
