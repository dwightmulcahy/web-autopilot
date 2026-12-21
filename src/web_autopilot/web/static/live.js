// The recording page: shows the server's browser and sends it mouse and keyboard input over a WebSocket.
(function () {
  "use strict";
  const root = document.getElementById("recorder");
  if (!root) return;
  const img = document.getElementById("screen"), status = document.getElementById("status");
  const stepList = document.getElementById("steps"), notices = document.getElementById("notices");
  let size = { w: 1366, h: 768 }, control = false, socket = null, lastMove = 0;
  const scheme = location.protocol === "https:" ? "wss://" : "ws://";

  function send(message) {
    if (socket && socket.readyState === WebSocket.OPEN && control) socket.send(JSON.stringify(message));
  }
  function point(ev) {
    const box = img.getBoundingClientRect();
    return { x: (ev.clientX - box.left) * size.w / box.width, y: (ev.clientY - box.top) * size.h / box.height };
  }
  function list(el, items) {
    el.replaceChildren(...items.map((text) => { const li = document.createElement("li"); li.textContent = text; return li; }));
  }
  function onMessage(ev) {
    const m = JSON.parse(ev.data);
    if (m.t === "frame") {
      img.src = "data:image/jpeg;base64," + m.data;
      if (m.w && m.h) size = { w: m.w, h: m.h };
    } else if (m.t === "state") {
      control = m.control;
      list(stepList, m.steps);
      list(notices, m.notices.slice(-5));
      status.textContent = m.state === "live" ? (control ? "Recording. Do the task in the picture above." :
                                                 "Watching: another window has control.")
                         : m.state === "starting" ? "Starting the browser…"
                         : "Closed" + (m.error ? ": " + m.error : ".");
    }
  }
  function connect() {
    socket = new WebSocket(scheme + location.host + root.dataset.ws);
    socket.addEventListener("message", onMessage);
    socket.addEventListener("close", () => { control = false; status.textContent = "Disconnected. Reload to reconnect."; });
  }

  img.addEventListener("mousedown", (ev) => { ev.preventDefault(); img.focus({ preventScroll: true });
    send({ t: "mouse", kind: "down", button: ["left", "middle", "right"][ev.button] || "left", ...point(ev) }); });
  img.addEventListener("mouseup", (ev) => {
    send({ t: "mouse", kind: "up", button: ["left", "middle", "right"][ev.button] || "left", ...point(ev) }); });
  img.addEventListener("mousemove", (ev) => {
    const now = Date.now();
    if (now - lastMove < 40) return;
    lastMove = now;
    send({ t: "mouse", kind: "move", ...point(ev) });
  });
  img.addEventListener("contextmenu", (ev) => ev.preventDefault());
  img.addEventListener("wheel", (ev) => { ev.preventDefault(); send({ t: "wheel", dx: ev.deltaX, dy: ev.deltaY }); },
                       { passive: false });
  img.addEventListener("keydown", (ev) => {
    if (ev.key === "Unidentified" || ["Shift", "Control", "Alt", "Meta"].includes(ev.key)) return;
    ev.preventDefault();
    const mods = ["Shift", "Control", "Alt", "Meta"].filter((m) => ev.getModifierState(m));
    send({ t: "key", key: ev.key, mods: mods });
  });
  img.addEventListener("paste", (ev) => {
    ev.preventDefault();
    send({ t: "text", text: (ev.clipboardData && ev.clipboardData.getData("text")) || "" });
  });
  document.getElementById("go").addEventListener("submit", (ev) => {
    ev.preventDefault();
    send({ t: "goto", url: document.getElementById("url").value });
  });
  document.getElementById("back").addEventListener("click", () => send({ t: "back" }));
  document.getElementById("assert").addEventListener("submit", (ev) => {
    ev.preventDefault();
    send({ t: "assert_text", text: document.getElementById("assert-text").value });
  });
  document.querySelectorAll("[data-cmd]").forEach((button) => button.addEventListener("click", () => {
    const message = { t: button.dataset.cmd };
    if (message.t === "wait_text") message.text = document.getElementById("assert-text").value;
    send(message);
  }));
  connect();
})();
