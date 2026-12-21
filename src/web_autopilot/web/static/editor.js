// The automation editor: a step list kept in step with the JSON definition below it.
(function () {
  "use strict";
  const area = document.getElementById("definition"), list = document.getElementById("step-list");
  if (!area || !list) return;

  function describe(step) {
    const target = step.target && step.target.candidates && step.target.candidates[0];
    const what = target ? (target.name || target.value).replace(/^\^|\$$/g, "").replace(/\\/g, "") : "";
    const detail = { goto: step.url, fill: step.secret ? "a secret" : JSON.stringify(step.value), select: step.value,
                     press: step.key, pause: step.seconds + " s", wait_for: step.text || step.url_contains || what,
                     assert: step.text_contains || step.url_contains || what }[step.type];
    return (step.label || step.type + (what && !["wait_for", "assert"].includes(step.type) ? " " + what : "") +
            (detail !== undefined ? ": " + detail : "")).slice(0, 120);
  }
  function button(text, title, action) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = text;
    b.title = title;
    b.className = "secondary";
    b.addEventListener("click", action);
    return b;
  }
  function render() {
    let data;
    try { data = JSON.parse(area.value); } catch (e) { list.replaceChildren(); return; }
    const steps = Array.isArray(data.steps) ? data.steps : [];
    const change = (fn) => () => { fn(steps); area.value = JSON.stringify(data, null, 2); render(); };
    list.replaceChildren(...steps.map((step, i) => {
      const li = document.createElement("li");
      const label = document.createElement("span");
      label.textContent = describe(step) + (step.optional ? " (optional)" : "") + (step.effect ? " (needs approval)" : "");
      li.append(label,
        button("↑", "Move up", change((s) => { if (i > 0) s.splice(i - 1, 0, s.splice(i, 1)[0]); })),
        button("↓", "Move down", change((s) => { if (i < s.length - 1) s.splice(i + 1, 0, s.splice(i, 1)[0]); })),
        button("optional", "A failure doesn't stop the run", change((s) => { s[i].optional = !s[i].optional; })),
        button("✕", "Delete", change((s) => { s.splice(i, 1); })));
      if (["click", "check", "press"].includes(step.type)) {
        li.insertBefore(button("effect", "Changes something on the site: needs approval",
                               change((s) => { s[i].effect = !s[i].effect; })), li.lastChild);
      }
      return li;
    }));
  }
  area.addEventListener("input", render);
  render();
})();
