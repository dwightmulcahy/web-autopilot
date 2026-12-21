import { test } from "node:test";
import assert from "node:assert/strict";
import { page } from "./helpers.mjs";

const steps = [
  { type: "goto", url: "https://x.example/a" },
  { type: "fill", target: { candidates: [{ kind: "label", value: "^From$" }] }, value: "BOS" },
  { type: "fill", target: { candidates: [{ kind: "css", value: "#pw" }] }, value: "{{ pw }}", secret: true },
  { type: "click", target: { candidates: [{ kind: "role", value: "button", name: "^Search$" }] }, effect: true },
  { type: "wait_for", text: "Results" },
  { type: "assert", target: { candidates: [{ kind: "css", value: "#price" }] } },
  { type: "pause", seconds: 2, optional: true, label: "Breathe" },
  { type: "scroll" },
];

function editor(definition) {
  const html = `<ol id="step-list"></ol><textarea id="definition">${JSON.stringify(definition)}</textarea>`;
  const w = page(html, "editor.js");
  const area = w.document.getElementById("definition");
  const items = () => [...w.document.querySelectorAll("#step-list li")];
  const press = (i, title) => items()[i].querySelector(`button[title^="${title}"]`).click();
  return { w, area, items, press, data: () => JSON.parse(area.value) };
}

test("lists each step with a readable description", () => {
  const { items } = editor({ steps });
  assert.deepEqual(items().map((li) => li.querySelector("span").textContent), [
    "goto: https://x.example/a", 'fill From: "BOS"', "fill #pw: a secret", "click Search (needs approval)",
    "wait_for: Results", "assert: #price", "Breathe (optional)", "scroll"]);
  assert.equal(items()[3].querySelectorAll("button").length, 5);
  assert.equal(items()[0].querySelectorAll("button").length, 4);
});

test("move, toggle and delete edit the JSON", () => {
  const { press, data } = editor({ steps });
  press(1, "Move up");
  assert.equal(data().steps[0].type, "fill");
  press(0, "Move up");                                   // already first: no change
  press(7, "Move down");                                 // already last: no change
  press(0, "Move down");
  assert.equal(data().steps[1].type, "fill");
  press(0, "A failure");
  assert.equal(data().steps[0].optional, true);
  press(3, "Changes something");
  assert.equal(data().steps[3].effect, false);
  press(7, "Delete");
  assert.equal(data().steps.length, 7);
});

test("invalid JSON or no steps shows an empty list", () => {
  const { w, area, items } = editor({ name: "x" });
  assert.equal(items().length, 0);
  area.value = "{broken";
  area.dispatchEvent(new w.Event("input"));
  assert.equal(items().length, 0);
});

test("does nothing on pages without the editor", () => {
  const w = page("<p>other page</p>", "editor.js");
  assert.equal(w.document.querySelectorAll("li").length, 0);
});
