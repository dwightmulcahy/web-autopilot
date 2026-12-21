// Injected by Web Autopilot into pages it is recording (trusted app instrumentation, never page content).
// Reports user actions as step candidates through window.__waRecord. Never reports what is typed into
// password, one-time-code or other secret fields: only that they were filled.
(function () {
  "use strict";
  if (window.__waRecorder) return;
  const send = (event) => { try { window.__waRecord(event); } catch (e) { /* binding not ready */ } };
  const SECRET_AUTOCOMPLETE = /(current|new)-password|one-time-code/i;
  const SECRET_NAME = /pass(word|wd|code)?|pwd|otp|one.?time|verification.?code|security.?code|\bpin\b|2fa|mfa|totp/i;
  const TEXT_TYPES = ["", "text", "email", "search", "tel", "url", "number", "password", "date", "datetime-local",
                      "month", "week", "time"];

  function clean(s, max) { return (s || "").replace(/\s+/g, " ").trim().slice(0, max || 80); }
  function escapeRe(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); }
  function exact(s) { return "^" + escapeRe(s) + "$"; }
  function cssString(s) { return '"' + s.replace(/\\/g, "\\\\").replace(/"/g, '\\"') + '"'; }

  function isField(e) {
    return e.tagName === "TEXTAREA" || (e.tagName === "INPUT" && TEXT_TYPES.includes((e.type || "").toLowerCase()));
  }
  function isSecret(e) {
    if (e.dataset && e.dataset.waSecret === "true") return true;
    if ((e.type || "").toLowerCase() === "password") return true;
    if (SECRET_AUTOCOMPLETE.test(e.getAttribute("autocomplete") || "")) return true;
    return SECRET_NAME.test([e.name, e.id, e.getAttribute("aria-label"), e.placeholder].join(" "));
  }
  function labelOf(e) {
    if (e.labels && e.labels.length) return clean(e.labels[0].innerText);
    const by = e.getAttribute("aria-labelledby");
    if (by) {
      const l = document.getElementById(by.split(/\s+/)[0]);
      if (l) return clean(l.innerText);
    }
    return "";
  }
  function roleOf(e) {
    const explicit = e.getAttribute("role");
    if (explicit) return explicit.split(/\s+/)[0];
    const tag = e.tagName, type = (e.type || "").toLowerCase();
    if (tag === "BUTTON" || (tag === "INPUT" && ["submit", "button", "reset", "image"].includes(type))) return "button";
    if (tag === "A" && e.hasAttribute("href")) return "link";
    if (tag === "SELECT") return "combobox";
    if (tag === "TEXTAREA") return "textbox";
    if (tag === "INPUT") {
      if (type === "checkbox") return "checkbox";
      if (type === "radio") return "radio";
      if (["", "text", "email", "tel", "url", "password"].includes(type)) return "textbox";
      if (type === "search") return "searchbox";
    }
    if (/^H[1-6]$/.test(tag)) return "heading";
    return null;
  }
  function nameOf(e) {
    const aria = e.getAttribute("aria-label");
    if (aria) return clean(aria);
    const label = labelOf(e);
    if (label) return label;
    if (["INPUT", "TEXTAREA", "SELECT"].includes(e.tagName)) {
      return clean(e.tagName === "INPUT" && ["submit", "button"].includes(e.type) ? e.value : e.placeholder);
    }
    return clean(e.innerText || e.getAttribute("title") || e.getAttribute("alt"));
  }
  function stableId(id) { return id && id.length < 40 && !/\d{4,}/.test(id) && !/^[a-f0-9-]{16,}$/i.test(id); }
  function unique(selector) {
    try { return document.querySelectorAll(selector).length === 1; } catch (e) { return false; }
  }
  function cssPath(e) {
    const parts = [];
    for (let n = e; n && n.nodeType === 1 && parts.length < 5; n = n.parentElement) {
      if (n !== e && n.id && stableId(n.id)) { parts.unshift("#" + CSS.escape(n.id)); break; }
      let part = n.tagName.toLowerCase();
      const parent = n.parentElement;
      if (parent) {
        const same = Array.from(parent.children).filter((c) => c.tagName === n.tagName);
        if (same.length > 1) part += ":nth-of-type(" + (same.indexOf(n) + 1) + ")";
      }
      parts.unshift(part);
    }
    return parts.join(" > ");
  }

  function candidates(e) {
    const out = [], seen = new Set();
    const add = (c) => { const k = JSON.stringify(c); if (!seen.has(k) && out.length < 8) { seen.add(k); out.push(c); } };
    const tag = e.tagName.toLowerCase();
    const testid = e.getAttribute("data-testid");
    if (testid && unique('[data-testid=' + cssString(testid) + ']')) add({ kind: "testid", value: testid });
    const role = roleOf(e), name = nameOf(e);
    if (role && name) add({ kind: "role", value: role, name: exact(name) });
    const label = labelOf(e);
    if (label && ["INPUT", "TEXTAREA", "SELECT"].includes(e.tagName)) add({ kind: "label", value: exact(label) });
    if (e.placeholder) add({ kind: "placeholder", value: exact(clean(e.placeholder)) });
    if (stableId(e.id) && unique("#" + CSS.escape(e.id))) add({ kind: "css", value: "#" + CSS.escape(e.id) });
    if (e.name) {
      const sel = tag + "[name=" + cssString(e.name) + "]";
      if (unique(sel)) add({ kind: "css", value: sel });
    }
    if ((role === "button" || role === "link") && name && !label) add({ kind: "text", value: exact(name) });
    const path = cssPath(e);
    if (unique(path)) add({ kind: "css", value: path });
    return out;
  }
  function fingerprint(e) {
    const fp = { tag: e.tagName.toLowerCase() };
    for (const k of ["type", "name", "role"]) { const v = e.getAttribute(k); if (v) fp[k] = v.slice(0, 30); }
    if (e.id) fp.id = e.id.slice(0, 300);
    const text = isField(e) || e.tagName === "SELECT" ? labelOf(e) || e.getAttribute("aria-label") || e.placeholder : nameOf(e);
    if (text) fp.text = clean(text);
    return fp;
  }
  function target(e) { return { candidates: candidates(e), fingerprint: fingerprint(e) }; }
  function actionable(e) {
    return e.closest("a[href],button,input,select,textarea,label,summary,[role=button],[role=link],[role=tab]," +
                     "[role=menuitem],[role=option],[role=checkbox],[role=radio],[onclick]") || e;
  }

  // Typing is coalesced: one fill per field, sent when the field loses focus, changes, or another action starts.
  let pending = null;
  function flush() {
    if (!pending) return;
    const e = pending;
    pending = null;
    if (isSecret(e)) send({ type: "fill", target: target(e), secret: true, hint: clean(e.name || e.id || "secret", 30) });
    else send({ type: "fill", target: target(e), value: e.value.slice(0, 2000) });
  }

  document.addEventListener("input", (ev) => {
    const e = ev.target;
    if (!(e instanceof Element) || !isField(e)) return;
    if (pending && pending !== e) flush();
    pending = e;
  }, true);
  document.addEventListener("change", (ev) => {
    const e = ev.target;
    if (!(e instanceof Element)) return;
    if (isField(e)) { if (pending === e) flush(); return; }
    flush();
    if (e.tagName === "SELECT") {
      const option = e.options[e.selectedIndex];
      send({ type: "select", target: target(e), value: option ? clean(option.text, 300) : e.value });
    } else if (e.type === "checkbox" || e.type === "radio") {
      send({ type: "check", target: target(e), checked: e.checked });
    }
  }, true);
  document.addEventListener("focusout", (ev) => { if (pending === ev.target) flush(); }, true);
  document.addEventListener("click", (ev) => {
    if (!ev.isTrusted || !(ev.target instanceof Element)) return;
    const e = actionable(ev.target);
    if (e.tagName === "SELECT" || (e.tagName === "INPUT" && ["checkbox", "radio"].includes(e.type))) return;
    if (isField(e) || e.tagName === "OPTION") return;
    if (e.tagName === "LABEL" && e.control) return;      // the control's change event records it
    flush();
    const submit = (e.tagName === "BUTTON" && (e.getAttribute("type") || "submit") === "submit" && !!e.form) ||
                   (e.tagName === "INPUT" && ["submit", "image"].includes(e.type));
    send({ type: "click", target: target(e), submit: submit });
  }, true);
  document.addEventListener("keydown", (ev) => {
    if (!ev.isTrusted || ev.key !== "Enter" || !(ev.target instanceof Element)) return;
    const e = ev.target;
    if (!isField(e) || e.tagName === "TEXTAREA") return;
    flush();
    send({ type: "press", key: "Enter", target: target(e), inForm: !!e.form });
  }, true);

  window.__waRecorder = { candidates: candidates, fingerprint: fingerprint, isSecret: isSecret, flush: flush };
})();
//# sourceURL=wa-recorder.js
