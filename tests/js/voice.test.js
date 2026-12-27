// Runs app/web/static/voice.js against a fake browser (no real microphone).
// Regression for the "mic stops after 1-2 words" bug: the recogniser must be CONTINUOUS and the
// recording must end only after real silence, not at the first short pause.
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const source = fs.readFileSync("app/web/static/voice.js", "utf8");

// Manual clock so the test controls every timer.
let now = 0, nextId = 1; const timers = new Map();
function setTimeoutFake(fn, ms) { const id = nextId++; timers.set(id, { at: now + ms, fn }); return id; }
function clearTimeoutFake(id) { timers.delete(id); }
function advance(ms) {
  const end = now + ms;
  for (;;) {
    const due = [...timers.entries()].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
    if (!due) break;
    now = due[1].at; timers.delete(due[0]); due[1].fn();
  }
  now = end;
}

function el() {
  const listeners = {};
  return {
    value: "", textContent: "", hidden: false, disabled: false, checked: false,
    classList: { add() {}, remove() {} }, setAttribute() {}, focus() {}, parentElement: { hidden: false },
    addEventListener(n, f) { (listeners[n] = listeners[n] || []).push(f); },
    fire(n) { (listeners[n] || []).forEach((f) => f({})); },
  };
}
const els = { composer: el(), input: el(), mic: el(), "voice-lang": el(), "voice-replies": el(), "voice-status": el(), "voice-bar": el() };
els.composer.requestSubmit = () => { submitted.push(els.input.value); };
const submitted = [];

let rec;
let sessions = 0;
class FakeRecognition {
  constructor() { rec = this; this.started = false; }
  start() { this.started = true; sessions += 1; this.onstart(); }
  stop() { this.started = false; this.onend(); }
}
const results = (...phrases) => ({ results: phrases.map((t) => Object.assign([{ transcript: t }], { isFinal: false })) });

const window = {
  GenieHelpers: { safeLang: () => "en-IN", speechText: (t) => t, pickVoice: () => null },
  webkitSpeechRecognition: FakeRecognition,
  localStorage: { getItem: () => null, setItem() {} },
};
vm.runInNewContext(source, {
  window, document: { getElementById: (id) => els[id], addEventListener() {} },
  setTimeout: setTimeoutFake, clearTimeout: clearTimeoutFake, SpeechSynthesisUtterance: function () {},
});

els.mic.fire("click");
assert.strictEqual(rec.continuous, true, "must listen continuously, not stop at the first pause");

rec.onresult(results("I want"));
advance(1500); // a 1.5 s thinking pause: the old code had already stopped here
assert.strictEqual(rec.started, true, "a short pause must NOT end the recording");
rec.onresult(results("I want", "a veg biryani under 300"));
assert.strictEqual(els.input.value, "I want a veg biryani under 300", "all phrases are kept, none duplicated");

advance(1999);
assert.strictEqual(rec.started, true, "still listening just before the silence limit");
advance(2); // 2 s of real silence: now it stops and starts the 1.2 s auto-send countdown
assert.strictEqual(rec.started, false);
assert.deepStrictEqual(submitted, []);
advance(1300);
assert.deepStrictEqual(submitted, ["I want a veg biryani under 300"]);

// Tapping the mic again while listening stops right away.
els.input.value = "";
els.mic.fire("click");
rec.onresult(results("yes"));
els.mic.fire("click");
assert.strictEqual(rec.started, false);
console.log("voice ok");

// Chrome ends a session BY ITSELF after a phrase (no tap, no silence): we must reopen it and keep
// the words, not send "coach" after one word.
submitted.length = 0; els.input.value = "";
els.mic.fire("click");
const before = sessions;
rec.onresult(results("place"));
rec.started = false; rec.onend(); // the browser's own end-of-session
assert.strictEqual(sessions, before + 1, "a browser-ended session is reopened");
assert.strictEqual(rec.started, true);
assert.deepStrictEqual(submitted, [], "nothing is sent while the user may still be speaking");
rec.onresult(results("the order"));
assert.strictEqual(els.input.value, "place the order", "words from both sessions are joined");
advance(2001);
advance(1300);
assert.deepStrictEqual(submitted, ["place the order"]);

// A real error (blocked mic) must NOT loop.
submitted.length = 0; els.input.value = "";
els.mic.fire("click");
const n = sessions;
rec.onerror({ error: "not-allowed" }); rec.started = false; rec.onend();
assert.strictEqual(sessions, n, "no restart after a real error");
console.log("voice ok (restart)");
