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
  // How long we wait after the LAST heard word before we stop listening. Chrome's own
  // end-of-speech detection (continuous = false) cuts off at the first short pause, often
  // after 1-2 words, so we listen continuously and decide the end of the sentence ourselves.
  const SILENCE_MS = 2000;
  const FIRST_WORD_MS = 6000; // patience before the first word after tapping the mic
  const MAX_RESTARTS = 5; // safety net: sessions that end with no words in a row
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const canSpeak = "speechSynthesis" in window && "SpeechSynthesisUtterance" in window;

  // localStorage can throw (private mode, blocked cookies): never let that break the page.
  function load(key) { try { return window.localStorage.getItem(key); } catch (e) { return null; } }
  function save(key, value) { try { window.localStorage.setItem(key, value); } catch (e) { /* ignore */ } }

  function say(text) { status.textContent = text; }

  // Timeline of what the browser's recogniser does, for diagnosing mic problems:
  // open DevTools > Console and look for "[voice]" lines.
  const t0 = Date.now();
  function trace(event, detail) {
    try { console.info("[voice] +" + (Date.now() - t0) + "ms " + event + (detail ? " " + detail : "")); } catch (e) { /* ignore */ }
  }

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
    // ONE recogniser object for the whole page, created once (the same pattern as Google's own
    // Web Speech demo). Earlier versions made a new object per tap/restart; a second tap while
    // the microphone was still starting then created a SECOND recogniser, and the first one's
    // late `end` event restarted yet another: they fought over the microphone and cut each
    // other off. With one object and the explicit state below that cannot happen.
    //   idle      nothing running
    //   starting  start() called, microphone not live yet (taps are ignored)
    //   listening microphone is live
    const rec = new Recognition();
    rec.interimResults = true;
    rec.continuous = true;
    let state = "idle";
    let wanted = false; // true from the mic tap until the user is done (tap, silence or send)
    let timer = null; // auto-send countdown
    let silenceTimer = null;
    let base = ""; // text kept from earlier sessions of the same tap
    let heard = ""; // base + what the current session has heard
    let restarts = 0;

    const stopCountdown = () => { if (timer) { clearTimeout(timer); timer = null; } };
    const clearSilenceTimer = () => { if (silenceTimer) { clearTimeout(silenceTimer); silenceTimer = null; } };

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

    // The user is done (tap, silence or send): no more restarts, end the current session.
    function stopListening() {
      wanted = false;
      clearSilenceTimer();
      if (state !== "idle") { try { rec.stop(); } catch (e) { /* already stopped */ } }
    }

    // Every heard word restarts this timer; only real silence ends the recording.
    // Before the first word we are more patient (the user may need a moment to start).
    function armSilenceTimer(ms) {
      clearSilenceTimer();
      silenceTimer = setTimeout(stopListening, ms);
    }

    function openSession() {
      state = "starting";
      say("Starting microphone…");
      try { rec.start(); } catch (e) { state = "idle"; wanted = false; say("Voice input could not start. Try again."); }
    }

    rec.onstart = () => {
      trace("start", "session " + (restarts + 1));
      micBtn.classList.add("listening");
      micBtn.setAttribute("aria-pressed", "true");
      armSilenceTimer(heard ? SILENCE_MS : FIRST_WORD_MS);
      // If this browser never sends `audiostart`, do not stay "starting" (taps ignored) for long.
      setTimeout(() => { if (state === "starting") state = "listening"; }, 2500);
    };
    // Chrome fires `start` BEFORE the microphone is really open, so words said right after the
    // tap can be lost. Only `audiostart` means the mic is live: tell the user to speak then.
    rec.onaudiostart = () => { trace("audiostart"); state = "listening"; say("Listening… speak now"); };
    rec.onspeechstart = () => trace("speechstart");
    rec.onspeechend = () => trace("speechend");
    rec.onresult = (e) => {
      // Rebuild this session's text from ALL its results each time: re-reading them all
      // cannot duplicate or drop words.
      let text = "";
      for (let i = 0; i < e.results.length; i++) text += e.results[i][0].transcript + " ";
      state = "listening";
      heard = (base + " " + text).trim();
      trace("result", JSON.stringify(heard));
      input.value = heard;
      restarts = 0; // it is working: forgive earlier quick restarts
      armSilenceTimer(SILENCE_MS);
    };
    rec.onerror = (e) => {
      trace("error", e.error);
      if (e.error === "aborted") return; // we (or a page change) stopped it: onend follows
      const messages = {
        "not-allowed": "Microphone is blocked. Allow it in the browser's site settings, or type instead.",
        "service-not-allowed": "Microphone is blocked. Allow it in the browser's site settings, or type instead.",
        "no-speech": "I didn't hear anything. Tap the mic and try again.",
        "audio-capture": "No microphone found. You can type instead.",
        "network": "Speech recognition needs an internet connection.",
      };
      say(messages[e.error] || "Voice input stopped. You can type instead.");
      wanted = false; // a real error: never loop on it
      heard = "";
    };
    rec.onend = () => {
      state = "idle";
      trace("end", wanted ? "(browser ended it, reopening)" : "(finished)");
      if (wanted && restarts < MAX_RESTARTS) {
        // Chrome ended the session by itself (not the user, not silence): keep the words so
        // far and listen again, so a pause never cuts the sentence.
        restarts += 1;
        base = heard;
        openSession();
        return;
      }
      wanted = false;
      clearSilenceTimer();
      micBtn.classList.remove("listening");
      micBtn.setAttribute("aria-pressed", "false");
      if (heard.trim()) {
        input.value = heard.trim();
        startCountdown();
      } else if (/^(Listening|Starting)/.test(status.textContent)) say("");
    };

    function start() {
      // Never listen to our own spoken reply.
      if (window.speechSynthesis && window.speechSynthesis.speaking) window.speechSynthesis.cancel();
      stopCountdown();
      wanted = true;
      base = "";
      heard = "";
      restarts = 0;
      rec.lang = langSel.value;
      openSession();
    }

    micBtn.addEventListener("click", () => {
      if (state === "idle") start();
      else if (state === "listening") stopListening();
      // state === "starting": the microphone is still opening; a second tap must not start
      // a second recogniser, so it is ignored.
    });
    // Sending by hand ends any listening/countdown.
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
