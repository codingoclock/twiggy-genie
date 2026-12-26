/* Small PURE functions shared by the chat page and by the Node tests.
 * No DOM access here, so they are easy to test. WHY a separate file: voice and
 * Hinglish logic should be testable without a browser.. */
(function (root) {
  "use strict";

  // Roman-script Hinglish markers. A message with one of these counts as Hinglish.
  const HINGLISH = /\b(haan|han ji|nahi|nahin|nhi|mat karo|kar do|karo|chahiye|chahie|kuch|mujhe|batao|dikhao|accha|achha|bhai|theek hai|abhi|ruko|jaldi|teekha|teekhi|meetha|mithai|ke andar|se kam|rupaye|khana|bilkul|kaisa|kya)\b/i;
  const DEVANAGARI = /[\u0900-\u097F]/;

  function isHinglish(text) {
    return HINGLISH.test(text || "") || DEVANAGARI.test(text || "");
  }

  // Speech works best when prices are words: "₹250" -> "rupees 250".
  function readPrices(text) {
    return text.replace(/(?:₹|Rs\.?\s?)\s?(\d[\d,]*(?:\.\d+)?)/gi, (m, n) => "rupees " + n.replace(/,/g, ""));
  }

  const SPEECH_CAP = 300;
  const DETAILS_LINE = { "en-IN": "Details are on screen.", "hi-IN": "Details screen par hain." };

  // Turn a markdown reply into text that sounds fine when read aloud.
  function speechText(markdown, lang) {
    let t = String(markdown || "");
    t = t.replace(/```[\s\S]*?```/g, " ");
    t = t.replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1");
    t = t.replace(/^\s{0,3}#{1,6}\s*/gm, "");
    t = t.replace(/^\s*[-*+]\s+/gm, "");
    t = t.replace(/^\s*\d+\.\s+/gm, "");
    t = t.replace(/[*_`~>|]/g, "");
    t = readPrices(t);
    t = t.replace(/\s+/g, " ").trim();
    if (t.length <= SPEECH_CAP) return t;
    // cut at the last sentence end before the cap, else at the last space
    const head = t.slice(0, SPEECH_CAP);
    const stop = Math.max(head.lastIndexOf(". "), head.lastIndexOf("? "), head.lastIndexOf("! "));
    const cut = stop > 80 ? head.slice(0, stop + 1) : head.slice(0, head.lastIndexOf(" "));
    return cut.trim() + " " + (DETAILS_LINE[lang] || DETAILS_LINE["en-IN"]);
  }

  // Pick a voice for the language: exact match first, then same language prefix, else null.
  function pickVoice(voices, lang) {
    const list = voices || [];
    const exact = list.find((v) => v.lang === lang);
    if (exact) return exact;
    const prefix = lang.split("-")[0].toLowerCase();
    return list.find((v) => (v.lang || "").toLowerCase().startsWith(prefix)) || null;
  }

  // Only en-IN and hi-IN are offered; anything else (a bad localStorage value) becomes en-IN.
  function safeLang(value) {
    return value === "hi-IN" ? "hi-IN" : "en-IN";
  }

  const SLOT_LABEL = {
    breakfast: "Breakfast", lunch: "Lunch", snacks: "Snacks", dinner: "Dinner", late_night: "Late night",
  };

  // "Lunch · 24°C, light rain" (weather part dropped when there is no weather)
  function badgeText(s) {
    const slot = SLOT_LABEL[s.time_bucket] || "Now";
    return s.weather ? `${slot} · ${s.weather.temp_c}°C, ${s.weather.condition}` : slot;
  }

  // The chip on a new chat: a rainy day points at hot Street Food, otherwise the meal slot.
  function chipText(s) {
    const slot = (SLOT_LABEL[s.time_bucket] || "Now").toLowerCase();
    if (s.weather && s.weather.is_raining) return `🌧️ Rainy ${slot} — hot Street Food?`;
    return `🍽️ Not sure? Ideas for ${slot}`;
  }

  const api = { badgeText, chipText, isHinglish, readPrices, speechText, pickVoice, safeLang, SPEECH_CAP };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.GenieHelpers = api;
})(typeof window !== "undefined" ? window : globalThis);
