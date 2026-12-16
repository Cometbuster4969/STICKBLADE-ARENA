/**
 * Headless smoke test for the replay player, including the §10 research
 * debug overlay (`public/player.js`).
 *
 * Why this exists: the player is a vanilla `<script>` that binds to fixed
 * DOM ids, so the Next build never executes it — a typo in a draw call
 * would only surface as a blank arena in a real browser. And the debug
 * overlay exercises code paths (per-body hitboxes, blade geometry, event
 * playback) that the normal renderer never touches, so an exception there
 * would take down the whole replay for the user.
 *
 * It stubs just enough DOM to run `initPlayer()` against the checked-in
 * demo replay, turns the overlay on, drives a few frames, and asserts the
 * draw-call mix looks like a real frame. No browser, no deps:
 *
 *     node stickblade-web/scripts/check-player.mjs
 */
import fs from "node:fs";
import vm from "node:vm";

import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB = path.resolve(HERE, "..");

const replay = JSON.parse(
  fs.readFileSync(path.join(WEB, "public/demo_replay.json"), "utf8"));

const calls = [];
const lineSegments = [];
const listeners = { win: {}, doc: {} };
function makeCtx() {
  const noop = () => {};
  let lastMove = null;
  const rec = (name) => (...a) => {
    calls.push(name);
    if (name === "moveTo") lastMove = [a[0], a[1]];
    if (name === "lineTo" && lastMove) {
      lineSegments.push({ x1: lastMove[0], y1: lastMove[1], x2: a[0], y2: a[1], strokeStyle: ctxState.strokeStyle });
      lastMove = [a[0], a[1]];
    }
    return undefined;
  };
  const ctxState = {
    canvas: { width: 1280, height: 720 },
    setTransform: noop, drawImage: noop, save: noop, restore: noop,
    beginPath: noop, moveTo: rec("moveTo"), lineTo: rec("lineTo"),
    arc: rec("arc"), stroke: rec("stroke"), fill: rec("fill"),
    fillRect: rec("fillRect"), strokeRect: noop, fillText: rec("fillText"),
    measureText: () => ({ width: 40 }), createLinearGradient: () => ({ addColorStop: noop }),
    roundRect: noop, rect: noop, closePath: noop, clip: noop, translate: noop,
    scale: noop, rotate: noop, quadraticCurveTo: noop, bezierCurveTo: noop,
    ellipse: noop, setLineDash: noop, createRadialGradient: () => ({ addColorStop: noop }),
    fillStyle: "", strokeStyle: "", lineWidth: 1, font: "", textAlign: "",
    globalAlpha: 1, lineCap: "", globalCompositeOperation: "", shadowBlur: 0,
    shadowColor: "", lineJoin: "",
  };
  return ctxState;
}
function el(id) {
  return {
    id, value: "1", textContent: "", style: {}, tagName: "DIV",
    set innerHTML(value) { throw new Error("Replay player must use textContent, not HTML sinks"); },
    clientWidth: 1280, clientHeight: 720, width: 1280, height: 720,
    classList: { add: () => {}, remove: () => {}, toggle: () => {} },
    getContext: () => makeCtx(),
    addEventListener: () => {}, removeEventListener: () => {},
    setAttribute: () => {}, getAttribute: () => null,
    appendChild: () => {}, focus: () => {}, click: () => {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 1280, height: 720 }),
    max: "100", min: "0", step: "1", checked: false,
  };
}
const els = {};
const document = {
  getElementById: (id) => (els[id] ||= el(id)),
  createElement: (t) => el(t),
  addEventListener: (ev, fn) => { (listeners.doc[ev] ||= []).push(fn); },
  removeEventListener: (ev, fn) => { listeners.doc[ev] = (listeners.doc[ev] || []).filter((f) => f !== fn); },
  head: { appendChild: () => {} }, body: { appendChild: () => {} },
};
let rafCount = 0;
const sandbox = {
  document, console,
  window: {
    devicePixelRatio: 1,
    addEventListener: (ev, fn) => { (listeners.win[ev] ||= []).push(fn); },
    removeEventListener: (ev, fn) => { listeners.win[ev] = (listeners.win[ev] || []).filter((f) => f !== fn); },
    matchMedia: () => ({ matches: false, addEventListener: () => {} }),
  },
  requestAnimationFrame: (fn) => { if (rafCount++ < 3) setTimeout(() => fn(rafCount * 16), 0); return rafCount; },
  cancelAnimationFrame: () => {},
  setTimeout, clearTimeout, setInterval: () => 0, clearInterval: () => {},
  AudioContext: undefined, webkitAudioContext: undefined,
  Image: function () { return { onload: null, src: "" }; },
  performance: { now: () => 0 },
  Math, Date, JSON, Number, String, Array, Object, Set, Map, isNaN, parseFloat, parseInt,
};
sandbox.window.document = document;
sandbox.globalThis = sandbox;
const code = fs.readFileSync(path.join(WEB, "public/player.js"), "utf8");
vm.createContext(sandbox);
vm.runInContext(code, sandbox, { filename: "player.js" });
const api = vm.runInContext("initPlayer", sandbox)(replay);
console.log("initPlayer ok:", !!api, "isAlive:", api.isAlive && api.isAlive());
// Toggle the §10 overlay and drive several frames through it.
sandbox.window.__sbDebugToggle();
console.log("debug on:", sandbox.window.__sbDebug.on);
api.play && api.play();
setTimeout(() => {
  console.log("draw calls recorded:", calls.length);
  const kinds = {};
  for (const c of calls) kinds[c] = (kinds[c] || 0) + 1;
  console.log("primitive mix:", kinds);
  console.log("isAlive after frames:", api.isAlive && api.isAlive());
  if (calls.length < 100) { console.error("FAIL: too few draw calls"); process.exit(1); }
  // Verify sword debug overlay aligns with local +Y (pommel->tip length = 86px)
  // rather than rotated 90 deg along local +X.
  const f0 = replay.frames[0];
  const off = 4 + 10 * 3; // fighter 0 sword body [x, y, angle]
  const sx = f0[off], sy = f0[off + 1], sa = f0[off + 2];
  const tipX = sx - 52 * Math.sin(sa), tipY = 720 - (sy + 52 * Math.cos(sa));
  const pomX = sx - (-34) * Math.sin(sa), pomY = 720 - (sy + (-34) * Math.cos(sa));
  const matchedBlade = lineSegments.some((s) =>
    Math.hypot(s.x1 - pomX, s.y1 - pomY) < 20 &&
    Math.hypot(s.x2 - tipX, s.y2 - tipY) < 20);
  if (!matchedBlade) {
    console.error("FAIL: debug overlay sword blade does not match local +Y geometry");
    process.exit(1);
  }
  // Verify destroy() cleans up global listeners.
  api.destroy();
  for (const [scope, map] of [["window", listeners.win], ["document", listeners.doc]]) {
    for (const [ev, fns] of Object.entries(map)) {
      if (fns.length !== 0) {
        console.error(`FAIL: leaked ${scope} listener for ${ev}: ${fns.length}`);
        process.exit(1);
      }
    }
  }
  console.log("PASS");
}, 200);
