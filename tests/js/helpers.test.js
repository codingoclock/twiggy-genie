// Run with: node tests/js/helpers.test.js  (pytest runs it via tests/test_voice_helpers.py)
const assert = require("assert");
const h = require("../../app/web/static/helpers.js");

assert.strictEqual(h.isHinglish("Haan, order kar do"), true);
assert.strictEqual(h.isHinglish("kuch teekha chahiye"), true);
assert.strictEqual(h.isHinglish("मुझे बिरयानी चाहिए"), true);
assert.strictEqual(h.isHinglish("Yes, place the order."), false);
assert.strictEqual(h.isHinglish("something spicy under 300"), false);
assert.strictEqual(h.isHinglish(""), false);

assert.strictEqual(h.readPrices("Total ₹1,250 only"), "Total rupees 1250 only");
assert.strictEqual(h.readPrices("Rs. 99 and ₹ 45.50"), "rupees 99 and rupees 45.50");

assert.strictEqual(h.speechText("**Paneer Tikka** is ₹250 — [menu](http://x)", "en-IN"), "Paneer Tikka is rupees 250 — menu");
assert.strictEqual(h.speechText("# Title\n- one\n- two\n1. three", "en-IN"), "Title one two three");
assert.ok(!h.speechText("a `code` b ```x = 1``` c", "en-IN").includes("`"));
const long = ("This is a sentence about food. ").repeat(30);
const spoken = h.speechText(long, "en-IN");
assert.ok(spoken.length <= h.SPEECH_CAP + 30, "capped");
assert.ok(spoken.endsWith("Details are on screen."));
assert.ok(h.speechText(long, "hi-IN").endsWith("Details screen par hain."));
assert.strictEqual(h.speechText("short", "en-IN"), "short");

const voices = [{ lang: "en-US", name: "a" }, { lang: "hi-IN", name: "b" }, { lang: "en-IN", name: "c" }];
assert.strictEqual(h.pickVoice(voices, "en-IN").name, "c");
assert.strictEqual(h.pickVoice(voices, "hi-IN").name, "b");
assert.strictEqual(h.pickVoice([{ lang: "en-US", name: "a" }], "en-IN").name, "a");
assert.strictEqual(h.pickVoice([{ lang: "fr-FR" }], "hi-IN"), null);
assert.strictEqual(h.pickVoice([], "en-IN"), null);

assert.strictEqual(h.safeLang("hi-IN"), "hi-IN");
assert.strictEqual(h.safeLang("fr-FR"), "en-IN");
assert.strictEqual(h.safeLang(null), "en-IN");
const rainy = { time_bucket: "lunch", weather: { temp_c: 24, condition: "light rain", is_raining: true } };
assert.strictEqual(h.badgeText(rainy), "Lunch · 24°C, light rain");
assert.strictEqual(h.badgeText({ time_bucket: "late_night", weather: null }), "Late night");
assert.strictEqual(h.chipText(rainy), "🌧️ Rainy lunch — hot Street Food?");
assert.strictEqual(h.chipText({ time_bucket: "dinner", weather: null }), "🍽️ Not sure? Ideas for dinner");
console.log("helpers ok");
