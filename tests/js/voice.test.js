// Runs app/web/static/voice.js against a fake browser (no real microphone).
// Regressions for "the mic needs 2-3 tries and stops after 1-2 words":
//  - the recogniser must be continuous and end only after real silence;
//  - a session the BROWSER ends is reopened (same single recogniser object), words are kept;
//  - a second tap while the microphone is still starting must not create another recogniser.
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const source = fs.readFileSync("app/web/static/voice.js", "utf8");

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
const submitted = [];
els.composer.requestSubmit = () => { submitted.push(els.input.value); };

let constructed = 0, starts = 0, rec;
class FakeRecognition {
  constructor() { constructed += 1; rec = this; this.running = false; }
  start() {
    if (this.running) throw new Error("InvalidStateError: already started");
    this.running = true; starts += 1; this.onstart();
  }
  stop() { if (this.running) { this.running = false; this.onend(); } }
}
const results = (...phrases) => ({ results: phrases.map((t) => Object.assign([{ transcript: t }], { isFinal: false })) });

const window = {
  GenieHelpers: { safeLang: () => "en-IN", speechText: (t) => t, pickVoice: () => null },
  webkitSpeechRecognition: FakeRecognition,
  localStorage: { getItem: () => null, setItem() {} },
};
vm.runInNewContext(source, {
  window, document: { getElementById: (id) => els[id], addEventListener() {} }, console,
  setTimeout: setTimeoutFake, clearTimeout: clearTimeoutFake, Date, JSON,
});

assert.strictEqual(constructed, 1, "exactly one recogniser object for the whole page");
assert.strictEqual(rec.continuous, true, "must listen continuously, not stop at the first pause");

// --- a normal sentence with a thinking pause
els.mic.fire("click");
rec.onaudiostart();
rec.onresult(results("I want"));
advance(1500);
assert.strictEqual(rec.running, true, "a short pause must NOT end the recording");
rec.onresult(results("I want", "a veg biryani under 300"));
assert.strictEqual(els.input.value, "I want a veg biryani under 300", "all phrases kept, none duplicated");
advance(1999);
assert.strictEqual(rec.running, true, "still listening just before the silence limit");
advance(2);
assert.strictEqual(rec.running, false);
assert.deepStrictEqual(submitted, []);
advance(1300);
assert.deepStrictEqual(submitted, ["I want a veg biryani under 300"]);

// --- impatient second tap while the mic is still starting: ignored, no second start
submitted.length = 0; els.input.value = "";
const startsBefore = starts;
els.mic.fire("click"); // start (no audiostart yet)
els.mic.fire("click"); // impatient tap
els.mic.fire("click"); // and another
assert.strictEqual(starts, startsBefore + 1, "taps while starting must not start/stop anything");
assert.strictEqual(rec.running, true);
rec.onaudiostart();
rec.onresult(results("hello"));
els.mic.fire("click"); // tap while listening = stop now
assert.strictEqual(rec.running, false);
advance(1300);
assert.deepStrictEqual(submitted, ["hello"]);

// --- the BROWSER ends a session by itself after a phrase: reopen it, keep the words
submitted.length = 0; els.input.value = "";
els.mic.fire("click");
rec.onaudiostart();
rec.onresult(results("place"));
const s1 = starts;
rec.running = false; rec.onend(); // browser's own end of session
assert.strictEqual(starts, s1 + 1, "a browser-ended session is reopened");
assert.strictEqual(rec.running, true);
assert.strictEqual(constructed, 1, "reopened on the SAME object");
assert.deepStrictEqual(submitted, [], "nothing is sent while the user may still be speaking");
rec.onaudiostart();
rec.onresult(results("the order"));
assert.strictEqual(els.input.value, "place the order", "words from both sessions are joined");
advance(2001); advance(1300);
assert.deepStrictEqual(submitted, ["place the order"]);

// --- a real error (blocked mic) must NOT loop
submitted.length = 0; els.input.value = "";
els.mic.fire("click");
const s2 = starts;
rec.onerror({ error: "not-allowed" }); rec.running = false; rec.onend();
assert.strictEqual(starts, s2, "no restart after a real error");
els.mic.fire("click"); // the user can try again afterwards
assert.strictEqual(starts, s2 + 1, "a new tap starts a fresh session");
console.log("voice ok");
