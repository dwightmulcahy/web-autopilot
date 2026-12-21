import { test } from "node:test";
import assert from "node:assert/strict";
import { page, plain } from "./helpers.mjs";

const HTML = `
<div id="recorder" data-ws="/record/abc/ws">
  <form id="go"><input id="url"><button>Go</button><button type="button" id="back">Back</button></form>
  <img id="screen"><p id="status"></p>
</div>
<ol id="steps"></ol><ul id="notices"></ul>
<form id="assert"><input id="assert-text"><button>Check</button></form>
<button data-cmd="wait_text" id="wait">Wait</button><button data-cmd="undo" id="undo">Undo</button>`;

function start(protocol = "https:") {
  const sockets = [];
  const w = page(HTML, "live.js", (win) => {
    class FakeSocket {
      constructor(url) { this.url = url; this.sent = []; this.readyState = 1; this.handlers = {}; sockets.push(this); }
      addEventListener(type, fn) { this.handlers[type] = fn; }
      send(text) { this.sent.push(JSON.parse(text)); }
    }
    FakeSocket.OPEN = 1;
    win.WebSocket = FakeSocket;
  }, protocol === "http:" ? "http://nas:8080/record/abc" : undefined);
  const d = w.document, socket = sockets[0];
  const message = (m) => socket.handlers.message({ data: JSON.stringify(m) });
  const img = d.getElementById("screen");
  img.getBoundingClientRect = () => ({ left: 10, top: 20, width: 683, height: 384 });
  return { w, d, socket, message, img };
}

function mouse(w, type, init) {
  return new w.MouseEvent(type, { bubbles: true, cancelable: true, ...init });
}

test("connects to the session's socket and shows frames and state", () => {
  const { d, socket, message, img } = start();
  assert.equal(socket.url, "wss://shop.example.com/record/abc/ws");
  message({ t: "frame", data: "AAAA", w: 1440, h: 900 });
  assert.equal(img.src, "data:image/jpeg;base64,AAAA");
  message({ t: "frame", data: "BBBB" });
  message({ t: "state", control: true, state: "live", steps: ["click 'Go'", "fill 'From'"], notices: ["n1"], error: "" });
  assert.equal(d.querySelectorAll("#steps li").length, 2);
  assert.match(d.getElementById("status").textContent, /^Recording/);
  message({ t: "state", control: false, state: "live", steps: [], notices: [], error: "" });
  assert.match(d.getElementById("status").textContent, /another window/);
  message({ t: "state", control: false, state: "starting", steps: [], notices: [], error: "" });
  assert.match(d.getElementById("status").textContent, /Starting/);
  message({ t: "state", control: false, state: "closed", steps: [], notices: [], error: "boom" });
  assert.equal(d.getElementById("status").textContent, "Closed: boom");
  message({ t: "state", control: false, state: "closed", steps: [], notices: [], error: "" });
  assert.equal(d.getElementById("status").textContent, "Closed.");
  message({ t: "other" });
  socket.handlers.close();
  assert.match(d.getElementById("status").textContent, /Disconnected/);
});

test("plain http uses ws://", () => {
  const { socket } = start("http:");
  assert.equal(socket.url, "ws://nas:8080/record/abc/ws");
});

test("mouse, wheel, keys and paste are scaled and sent only with control", () => {
  const { w, d, socket, message, img } = start();
  message({ t: "frame", data: "A", w: 1366, h: 768 });
  img.dispatchEvent(mouse(w, "mousedown", { clientX: 10 + 341.5, clientY: 20 + 192, button: 0 }));
  assert.equal(socket.sent.length, 0, "no control yet");
  message({ t: "state", control: true, state: "live", steps: [], notices: [], error: "" });
  img.dispatchEvent(mouse(w, "mousedown", { clientX: 10 + 341.5, clientY: 20 + 192, button: 0 }));
  img.dispatchEvent(mouse(w, "mouseup", { clientX: 10, clientY: 20, button: 2 }));
  img.dispatchEvent(mouse(w, "mousemove", { clientX: 30, clientY: 40 }));
  img.dispatchEvent(mouse(w, "mousemove", { clientX: 31, clientY: 41 }));     // throttled
  img.dispatchEvent(mouse(w, "mousedown", { button: 7 }));
  img.dispatchEvent(mouse(w, "mouseup", { button: 9 }));
  img.dispatchEvent(new w.WheelEvent("wheel", { deltaX: 1, deltaY: 120, cancelable: true }));
  img.dispatchEvent(new w.KeyboardEvent("keydown", { key: "a", cancelable: true }));
  img.dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter", ctrlKey: true, cancelable: true }));
  img.dispatchEvent(new w.KeyboardEvent("keydown", { key: "Shift", cancelable: true }));
  img.dispatchEvent(new w.KeyboardEvent("keydown", { key: "Unidentified", cancelable: true }));
  const paste = new w.Event("paste", { cancelable: true });
  paste.clipboardData = { getData: () => "pasted" };
  img.dispatchEvent(paste);
  img.dispatchEvent(new w.Event("paste", { cancelable: true }));
  const menu = new w.MouseEvent("contextmenu", { cancelable: true });
  img.dispatchEvent(menu);
  assert.equal(menu.defaultPrevented, true);
  const sent = plain(socket.sent);
  assert.deepEqual(sent[0], { t: "mouse", kind: "down", button: "left", x: 683, y: 384 });
  assert.deepEqual(sent[1], { t: "mouse", kind: "up", button: "right", x: 0, y: 0 });
  assert.equal(sent[2].kind, "move");
  assert.equal(sent.filter((m) => m.kind === "move").length, 1);
  assert.equal(sent[3].button, "left");
  assert.equal(sent[4].button, "left");
  assert.deepEqual(sent[5], { t: "wheel", dx: 1, dy: 120 });
  assert.deepEqual(sent[6], { t: "key", key: "a", mods: [] });
  assert.deepEqual(sent[7], { t: "key", key: "Enter", mods: ["Control"] });
  assert.deepEqual(sent.slice(8), [{ t: "text", text: "pasted" }, { t: "text", text: "" }]);
  socket.readyState = 3;
  img.dispatchEvent(new w.KeyboardEvent("keydown", { key: "b" }));
  assert.equal(socket.sent.length, 10);
});

test("address bar, back, checks and tools", () => {
  const { w, d, socket, message } = start();
  message({ t: "state", control: true, state: "live", steps: [], notices: [], error: "" });
  d.getElementById("url").value = "https://shop.example.com/x";
  d.getElementById("go").dispatchEvent(new w.Event("submit", { cancelable: true }));
  d.getElementById("back").click();
  d.getElementById("assert-text").value = "Total";
  d.getElementById("assert").dispatchEvent(new w.Event("submit", { cancelable: true }));
  d.getElementById("wait").click();
  d.getElementById("undo").click();
  assert.deepEqual(plain(socket.sent), [{ t: "goto", url: "https://shop.example.com/x" }, { t: "back" },
                                 { t: "assert_text", text: "Total" }, { t: "wait_text", text: "Total" }, { t: "undo" }]);
});

test("does nothing on pages without the recorder", () => {
  const w = page("<p>x</p>", "live.js", (win) => { win.WebSocket = () => { throw new Error("must not connect"); }; });
  assert.equal(w.document.querySelectorAll("img").length, 0);
});
