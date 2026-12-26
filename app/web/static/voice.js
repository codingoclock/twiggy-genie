/* Voice input and voice replies, using the BROWSER's own speech features.
 * WHY browser-native: no new paid service, no audio ever reaches our server.
 * SAFETY: speech only fills the composer. It is sent as a normal chat message, so the
 * server-side confirmation gate is unchanged. A spoken "yes" is just text; nothing here
 * can confirm an order by itself, and the transcript is visible before it is sent. */
(function () {
  "use strict";
  const helpers = window.GenieHelpers;
  const form = document.getElementById("composer");
  const input = document.getElementById("input");
  const micBtn = document.getElementById("mic");
  const langSel = document.getElementById("voice-lang");
  const speakBox = document.getElementById("voice-replies");
  const status = document.getElementById("voice-status");
  const bar = document.getElementById("voice-bar");
  if (!form || !input || !micBtn) return;

  const AUTO_SEND_MS = 1200;
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const canSpeak = "speechSynthesis" in window && "SpeechSynthesisUtterance" in window;

  // localStorage can throw (private mode, blocked cookies): never let that break the page.
  function load(key) { try { return window.localStorage.getItem(key); } catch (e) { return null; } }
  function save(key, value) { try { window.localStorage.setItem(key, value); } catch (e) { /* ignore */ } }

  function say(text) { status.textContent = text; }

  langSel.value = helpers.safeLang(load("genie.voice.lang"));
  langSel.addEventListener("change", () => save("genie.voice.lang", langSel.value));

  // ---------------------------------------------------------------- speech in
  if (!Recognition) {
    micBtn.disabled = true;
    micBtn.hidden = true;
    langSel.hidden = true;
    bar.title = "Voice input works in Chrome/Edge";
    say("Voice input works in Chrome/Edge");
  } else {
    let rec = null;
    let timer = null;
    let listening = false;

    const stopCountdown = () => { if (timer) { clearTimeout(timer); timer = null; } };

    function startCountdown() {
      stopCountdown();
      say("Sending… (tap to edit)");
      timer = setTimeout(() => {
        timer = null;
        say("");
        if (input.value.trim()) form.requestSubmit();
      }, AUTO_SEND_MS);
    }

    // Editing the text, or tapping the status line, cancels the auto-send.
    input.addEventListener("input", () => { if (timer) { stopCountdown(); say(""); } });
    status.addEventListener("click", () => { if (timer) { stopCountdown(); say("Edit, then press Send"); input.focus(); } });

    function stopListening() {
      if (rec && listening) rec.stop();
    }

    function start() {
      window.speechSynthesis && window.speechSynthesis.cancel(); // never listen to ourselves
      stopCountdown();
      rec = new Recognition();
      rec.lang = langSel.value;
      rec.interimResults = true;
      rec.continuous = false;
      let finalText = "";
      rec.onstart = () => { listening = true; micBtn.classList.add("listening"); micBtn.setAttribute("aria-pressed", "true"); say("Listening…"); };
      rec.onresult = (e) => {
        let interim = "";
        for (let i = e.resultIndex; i < e.results.length; i++) {
          const piece = e.results[i][0].transcript;
          if (e.results[i].isFinal) finalText += piece; else interim += piece;
        }
        input.value = (finalText + interim).trim();
      };
      rec.onerror = (e) => {
        const messages = {
          "not-allowed": "Microphone is blocked. Allow it in the browser's site settings, or type instead.",
          "service-not-allowed": "Microphone is blocked. Allow it in the browser's site settings, or type instead.",
          "no-speech": "I didn't hear anything. Tap the mic and try again.",
          "audio-capture": "No microphone found. You can type instead.",
          "network": "Speech recognition needs an internet connection.",
        };
        say(messages[e.error] || "Voice input stopped. You can type instead.");
        finalText = "";
      };
      rec.onend = () => {
        listening = false;
        micBtn.classList.remove("listening");
        micBtn.setAttribute("aria-pressed", "false");
        if (finalText.trim()) {
          input.value = finalText.trim();
          startCountdown();
        } else if (status.textContent === "Listening…") say("");
      };
      try { rec.start(); } catch (e) { say("Voice input could not start. Try again."); }
    }

    micBtn.addEventListener("click", () => (listening ? stopListening() : start()));
    // Starting to type or sending by hand ends any listening/countdown.
    form.addEventListener("submit", () => { stopCountdown(); stopListening(); });
  }

  // ---------------------------------------------------------------- speech out
  if (!canSpeak) {
    speakBox.disabled = true;
    speakBox.parentElement.hidden = true;
  } else {
    speakBox.checked = load("genie.voice.replies") === "1";
    speakBox.addEventListener("change", () => {
      save("genie.voice.replies", speakBox.checked ? "1" : "0");
      if (!speakBox.checked) window.speechSynthesis.cancel();
    });
    // The user sending (typing or speaking) interrupts Genie.
    document.addEventListener("genie:send", () => window.speechSynthesis.cancel());
    document.addEventListener("genie:reply", (e) => {
      if (!speakBox.checked) return;
      const lang = langSel.value;
      const text = helpers.speechText(e.detail.text, lang);
      if (!text) return;
      const u = new SpeechSynthesisUtterance(text);
      u.lang = lang;
      const voice = helpers.pickVoice(window.speechSynthesis.getVoices(), lang);
      if (voice) u.voice = voice;
      window.speechSynthesis.cancel();
      window.speechSynthesis.speak(u);
    });
  }
})();
