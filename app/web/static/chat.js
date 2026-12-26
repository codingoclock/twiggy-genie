// Genie chat page: streaming messages, tool-call trace, live cart, confirmation card.
//
// SAFETY: everything that comes from the model, a tool or a restaurant is put on the page
// with textContent / createTextNode ONLY, never an HTML-parsing API. The markdown renderer below
// builds <strong>, <em>, <ul> and <br> nodes itself, so there is nothing to inject into.
(function () {
  const boot = JSON.parse(document.getElementById("boot").textContent);
  const messagesEl = document.getElementById("messages");
  const form = document.getElementById("composer");
  const input = document.getElementById("input");
  const sendBtn = document.getElementById("send");
  const cartEl = document.getElementById("cart");
  const profileEl = document.getElementById("profile-box");
  const panel = document.getElementById("cart-panel");
  const toggle = document.getElementById("cart-toggle");
  const recentEl = document.getElementById("recent");
  let sessionId = boot.session_id;
  let busy = false;
  let lastCard = null;
  let lastUserText = "";
  const helpers = window.GenieHelpers;

  // ---------------------------------------------------------------- helpers
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  const rupees = (n) => "₹" + n;
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

  // Inline: **bold** and *italic*. Everything else is plain text.
  function inline(parent, text) {
    const parts = text.split(/(\*\*[^*]+\*\*|\*[^*]+\*)/g);
    for (const part of parts) {
      if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
        parent.appendChild(el("strong", "", part.slice(2, -2)));
      } else if (part.startsWith("*") && part.endsWith("*") && part.length > 2) {
        parent.appendChild(el("em", "", part.slice(1, -1)));
      } else if (part) {
        parent.appendChild(document.createTextNode(part));
      }
    }
  }

  // Block level: "- item" / "* item" lines become a list, other lines get <br> between them.
  function renderMarkdown(target, text) {
    target.textContent = "";
    let list = null;
    text.split("\n").forEach((line, i, all) => {
      const item = line.match(/^\s*[-*•]\s+(.*)$/);
      if (item) {
        if (!list) list = target.appendChild(el("ul"));
        inline(list.appendChild(el("li")), item[1]);
        return;
      }
      list = null;
      inline(target, line);
      if (i < all.length - 1) target.appendChild(document.createElement("br"));
    });
  }

  function scrollDown() {
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function setBusy(value) {
    busy = value;
    input.disabled = value;
    sendBtn.disabled = value;
    if (!value) input.focus();
  }

  // ---------------------------------------------------------------- profile + cart
  function renderProfile(p) {
    profileEl.textContent = "";
    const allergens = p.allergens.length ? p.allergens.join(", ") : "none";
    const budget = p.default_budget ? rupees(p.default_budget) : "not set";
    profileEl.appendChild(el("div", "profile-line", `${p.diet} · ${p.city}`));
    profileEl.appendChild(el("div", "profile-line muted", `Allergens: ${allergens} · Budget: ${budget}`));
    const link = el("a", "", "Edit profile");
    link.href = "/profile";
    profileEl.appendChild(link);
  }

  function renderCart(cart) {
    cartEl.textContent = "";
    const count = (cart.items || []).reduce((n, x) => n + x.qty, 0);
    toggle.textContent = count ? `Cart (${count}) · ${rupees(cart.total)}` : "Cart";
    if (!cart.items || !cart.items.length) {
      cartEl.appendChild(el("p", "muted", "Your cart is empty."));
      return;
    }
    cartEl.appendChild(el("div", "cart-rest", cart.restaurant_name || ""));
    const table = el("table", "cart-table");
    for (const line of cart.items) {
      const tr = table.appendChild(el("tr"));
      tr.appendChild(el("td", "", `${line.qty} × ${line.name}`));
      tr.appendChild(el("td", "num", rupees(line.line_total)));
    }
    const row = (label, value, cls) => {
      const tr = table.appendChild(el("tr", cls));
      tr.appendChild(el("td", "", label));
      tr.appendChild(el("td", "num", value));
    };
    row("Items", rupees(cart.subtotal));
    row("Delivery", rupees(cart.delivery_fee));
    row("Total", rupees(cart.total), "total");
    cartEl.appendChild(table);
    if (cart.eta_minutes) cartEl.appendChild(el("p", "muted", `ETA about ${cart.eta_minutes} min`));
    if (cart.max_total) cartEl.appendChild(el("p", "budget", `Budget cap: ${rupees(cart.max_total)}`));
    for (const w of cart.warnings || []) cartEl.appendChild(el("p", "warn", w));
  }

  // ---------------------------------------------------------------- recent orders (G2)
  function orderSummary(o) {
    const count = o.items.reduce((n, x) => n + x.qty, 0);
    return `${o.restaurant} · ${plural(count, "item")} · ${rupees(o.total)} · ${o.status}`;
  }

  function renderRecent(orders) {
    recentEl.textContent = "";
    if (!orders.length) {
      recentEl.appendChild(el("p", "muted", "No orders yet."));
      return;
    }
    for (const o of orders) {
      const row = el("div", "recent-row");
      row.appendChild(el("span", "recent-text", orderSummary(o)));
      const again = el("button", "secondary small", "Reorder");
      // Only SENDS A MESSAGE: Genie still previews and waits for your yes.
      again.addEventListener("click", () => send(`Repeat my order ${o.order_id}`));
      row.appendChild(again);
      recentEl.appendChild(row);
    }
  }

  function refreshRecent() {
    fetch("/api/orders?limit=3")
      .then((r) => (r.ok ? r.json() : []))
      .then((orders) => renderRecent(orders.map((o) => ({
        order_id: o.order_id, restaurant: o.restaurant_name, items: o.items,
        total: o.total, status: o.status,
      }))))
      .catch(() => { /* the list is a convenience; keep the old one */ });
  }

  // ---------------------------------------------------------------- live tracking card (G3)
  const STAGES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
  const STAGE_LABEL = { PLACED: "Placed", ACCEPTED: "Accepted", PREPARING: "Preparing", OUT_FOR_DELIVERY: "On the way", DELIVERED: "Delivered" };
  const STAGE_LINE = {
    PLACED: "✅ Your order is placed.",
    ACCEPTED: "👍 The restaurant accepted your order.",
    PREPARING: "🍳 Your order is being prepared…",
    OUT_FOR_DELIVERY: "🛵 Your order is on its way.",
    DELIVERED: "🎉 Delivered. Enjoy your meal!",
    CANCELLED: "❌ Your order was cancelled.",
  };
  const CANCELLABLE = ["PLACED", "ACCEPTED", "PREPARING"];
  const streams = {};

  function showTracking(o) {
    if (streams[o.order_id]) return; // one card per order
    const card = el("div", "tracking");
    card.appendChild(el("strong", "", `Tracking · ${o.restaurant}`));
    card.appendChild(el("p", "muted", `${o.items.map((x) => `${x.qty} × ${x.name}`).join(", ")} · ${rupees(o.total)}`));
    const steps = el("ol", "steps");
    const stepEls = {};
    for (const s of STAGES) {
      stepEls[s] = steps.appendChild(el("li", "", STAGE_LABEL[s]));
    }
    card.appendChild(steps);
    const bar = el("div", "bar");
    const fill = bar.appendChild(el("div", "bar-fill"));
    card.appendChild(bar);
    const etaEl = card.appendChild(el("p", "muted", ""));
    const cancelBtn = el("button", "secondary", "Cancel order");
    const note = el("p", "warn", "");
    card.append(cancelBtn, note);
    messagesEl.appendChild(card);
    scrollDown();

    let current = null;
    function paint(status, etaLeft) {
      const idx = STAGES.indexOf(status);
      STAGES.forEach((s, i) => {
        stepEls[s].className = i < idx ? "done" : i === idx ? "current" : "";
      });
      fill.style.width = (status === "CANCELLED" ? 0 : (Math.max(idx, 0) / (STAGES.length - 1)) * 100) + "%";
      card.classList.toggle("cancelled", status === "CANCELLED");
      etaEl.textContent =
        status === "DELIVERED" ? "Delivered" : status === "CANCELLED" ? "Cancelled" : `About ${plural(etaLeft, "min")} left`;
      cancelBtn.disabled = !CANCELLABLE.includes(status);
      cancelBtn.hidden = status === "DELIVERED" || status === "CANCELLED";
    }
    paint(o.status, o.eta_minutes_remaining);
    current = o.status;

    // EventSource reconnects by itself (sending Last-Event-ID) when the server ends a stream
    // after its lifetime; we only close it ourselves when the order is final.
    const es = new EventSource(`/api/orders/${encodeURIComponent(o.order_id)}/events`);
    streams[o.order_id] = es;
    es.addEventListener("status", (e) => {
      const d = JSON.parse(e.data);
      paint(d.status, d.eta_minutes_remaining);
      if (d.status !== current) {
        current = d.status;
        // a short assistant-style line, so the chat itself shows the progress
        messagesEl.appendChild(el("div", "bubble assistant status-line", STAGE_LINE[d.status] || d.status));
        scrollDown();
      }
    });
    es.addEventListener("done", () => {
      es.close();
      refreshRecent();
    });
    cancelBtn.addEventListener("click", async () => {
      cancelBtn.disabled = true;
      note.textContent = "";
      try {
        const res = await fetch(`/api/orders/${encodeURIComponent(o.order_id)}/cancel`, { method: "POST" });
        const body = await res.json().catch(() => ({}));
        if (!res.ok) {
          note.textContent = (body.error && body.error.message) || "Could not cancel the order.";
          return;
        }
        paint(body.status, 0); // the stream will also say CANCELLED and finish
        refreshRecent();
      } catch (err) {
        note.textContent = "Could not reach the server. Try again.";
        cancelBtn.disabled = false;
      }
    });
  }

  // ---------------------------------------------------------------- one assistant turn
  function newTurn() {
    const turn = el("div", "turn");
    const bubble = el("div", "bubble assistant");
    bubble.appendChild(el("span", "typing", "…"));
    const trace = el("div", "trace");
    const meta = el("div", "meta");
    turn.append(bubble, trace, meta);
    messagesEl.appendChild(turn);
    return { turn, bubble, trace, meta, text: "", chips: {}, attempts: [], badge: null, done: false, failed: false, ref: "" };
  }

  function addChip(t, name, args) {
    const chip = el("details", "chip pending");
    const summary = el("summary", "chip-line");
    const argText = Object.entries(args || {})
      .map(([k, v]) => `${k}=${typeof v === "string" ? JSON.stringify(v) : v}`)
      .join(", ");
    // The call text may be long: it gets the ellipsis. The result stays visible.
    summary.appendChild(el("span", "chip-call", `🔧 ${name}(${argText})`));
    const result = el("span", "chip-result", " …");
    summary.appendChild(result);
    chip.appendChild(summary);
    chip.appendChild(el("pre", "chip-body", JSON.stringify(args, null, 2)));
    t.trace.appendChild(chip);
    return { chip, result };
  }

  function finishChip(entry, ev) {
    entry.chip.classList.remove("pending");
    entry.chip.classList.add(ev.ok ? "ok" : "bad");
    const label = ev.ok ? `✓ ${ev.summary}` : `✗ ${ev.error_code}`;
    entry.result.textContent = ` → ${label} · ${ev.ms} ms`;
    entry.result.title = ev.summary;
    entry.chip.appendChild(el("pre", "chip-body", ev.ok ? ev.summary : `${ev.error_code}: ${ev.summary}`));
  }

  function showModel(t) {
    const last = t.attempts[t.attempts.length - 1];
    if (!last) return;
    if (!t.badge) {
      t.badge = el("span", "badge");
      t.meta.appendChild(t.badge);
    }
    t.badge.textContent = `via ${last.model}`;
    t.badge.title = t.attempts.map((a) => `${a.provider}:${a.model}`).join(" → ");
  }

  function showPreview(t, p) {
    if (lastCard) lastCard.classList.add("stale");
    const card = el("div", "confirm");
    card.appendChild(el("strong", "", `Order summary · ${p.restaurant}`));
    const table = el("table", "cart-table");
    for (const line of p.items) {
      const tr = table.appendChild(el("tr"));
      tr.appendChild(el("td", "", `${line.qty} × ${line.name}`));
      tr.appendChild(el("td", "num", rupees(line.line_total)));
    }
    const tr = table.appendChild(el("tr", "total"));
    tr.appendChild(el("td", "", `Total incl. ${rupees(p.fee)} delivery`));
    tr.appendChild(el("td", "num", rupees(p.total)));
    card.appendChild(table);
    card.appendChild(el("p", "muted", `ETA about ${p.eta} min · to ${p.address}`));
    const acks = p.requires_acknowledgement || [];
    if (acks.includes("high_value")) {
      card.appendChild(el("p", "highlight", "Above ₹2,000 — you'll be asked to confirm twice."));
    }
    if (acks.includes("over_budget")) {
      card.appendChild(el("p", "highlight", "Over your budget — you'll be asked to confirm twice."));
    }
    for (const w of p.warnings || []) card.appendChild(el("p", "warn", w));
    // Hinglish chips when the user wrote Hinglish. Either way the buttons only SEND A
    // NORMAL MESSAGE. The server-side gate still decides.
    const hinglish = helpers.isHinglish(lastUserText);
    const yes = el("button", "", hinglish ? "Haan, order kar do" : "Confirm order");
    const no = el("button", "secondary", hinglish ? "Abhi nahi" : "Not yet");
    yes.addEventListener("click", () => send(hinglish ? "Haan, order kar do" : "Yes, place the order."));
    no.addEventListener("click", () => send(hinglish ? "Abhi nahi" : "Not yet."));
    card.append(yes, no);
    t.turn.appendChild(card);
    lastCard = card;
  }

  function httpErrorMessage(status, body) {
    if (status === 429) return "You're sending messages too fast, try again in a minute.";
    if (status === 401) return "Your session expired. Please log in again.";
    if (status === 403) return "That request was blocked. Reload the page and try again.";
    if (status === 422) return "That message could not be sent (it may be empty or too long).";
    return (body && body.error && body.error.message) || `Something went wrong (HTTP ${status}).`;
  }

  // The stream ended without `done`: the connection (or the server function) died.
  // Retrying is safe: an order still needs a fresh "yes" that passes the server-side gate.
  function offerRetry(t, text) {
    t.bubble.classList.add("error-bubble");
    t.bubble.textContent = `Connection lost${t.ref ? ` (ref: ${t.ref})` : ""}.`;
    const retry = el("button", "secondary", "Retry");
    retry.addEventListener("click", () => {
      retry.remove();
      send(text);
    });
    t.turn.appendChild(retry);
  }

  // ---------------------------------------------------------------- SSE handling
  function handle(t, name, data) {
    if (name === "session") {
      sessionId = data.session_id;
      t.ref = data.ref;
    } else if (name === "model") {
      t.attempts.push(data);
      showModel(t);
    } else if (name === "token") {
      t.text += data.text;
      renderMarkdown(t.bubble, t.text);
    } else if (name === "retract") {
      t.text = "";
      t.bubble.textContent = "";
    } else if (name === "tool_call") {
      t.chips[data.id] = addChip(t, data.name, data.args);
    } else if (name === "tool_result") {
      if (t.chips[data.id]) finishChip(t.chips[data.id], data);
    } else if (name === "cart") {
      renderCart(data);
    } else if (name === "preview") {
      showPreview(t, data);
    } else if (name === "order") {
      showTracking(data);
      refreshRecent();
    } else if (name === "gate") {
      t.turn.appendChild(el("p", "gate", "Genie tried to place an order before you confirmed it. Blocked."));
    } else if (name === "error") {
      t.bubble.classList.add("error-bubble");
      t.bubble.textContent = data.message;
      t.failed = true;
    } else if (name === "done") {
      t.done = true;
      const u = data.usage || {};
      if (u.llm_calls !== undefined) {
        const counts = `${plural(u.llm_calls, "LLM call")} · ${plural(u.tool_calls, "tool")} · ${(u.ms / 1000).toFixed(1)}s`;
        t.meta.appendChild(el("span", "muted", " " + counts));
      }
      if (!t.text.trim() && !t.bubble.classList.contains("error-bubble")) t.bubble.textContent = "(no reply)";
      // voice.js listens for this to read the FINAL reply aloud (if the user switched that on)
      if (t.text.trim() && !t.failed) document.dispatchEvent(new CustomEvent("genie:reply", { detail: { text: t.text } }));
    }
    scrollDown();
  }

  function parseBlock(block) {
    let name = "message";
    const lines = [];
    for (const line of block.split("\n")) {
      if (line.startsWith("event:")) name = line.slice(6).trim();
      else if (line.startsWith("data:")) lines.push(line.slice(5).trim());
    }
    return lines.length ? [name, JSON.parse(lines.join("\n"))] : null;
  }

  async function send(text) {
    text = (text || "").trim();
    if (!text || busy) return;
    setBusy(true);
    lastUserText = text;
    document.dispatchEvent(new CustomEvent("genie:send", { detail: { text } }));
    if (lastCard) lastCard.classList.add("stale");
    messagesEl.appendChild(el("div", "bubble user", text));
    input.value = "";
    input.style.height = "";
    const t = newTurn();
    scrollDown();
    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionId, message: text }),
      });
      if (!res.ok || !res.body) {
        const err = await res.json().catch(() => ({}));
        handle(t, "error", { message: httpErrorMessage(res.status, err) });
        t.done = true; // an HTTP error is a complete answer, not a dropped stream
        return;
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let cut;
        while ((cut = buffer.indexOf("\n\n")) >= 0) {
          const parsed = parseBlock(buffer.slice(0, cut));
          buffer = buffer.slice(cut + 2);
          if (parsed) handle(t, parsed[0], parsed[1]);
        }
      }
    } catch (e) {
      // network error: handled below as "stream ended without done"
    } finally {
      if (!t.done) offerRetry(t, text);
      const typing = t.bubble.querySelector(".typing");
      if (typing) t.bubble.removeChild(typing);
      setBusy(false);
    }
  }

  // ---------------------------------------------------------------- history + wiring
  function renderHistory(items) {
    for (const m of items) {
      if (m.role === "user") {
        messagesEl.appendChild(el("div", "bubble user", m.text));
        continue;
      }
      const t = newTurn();
      t.bubble.textContent = "";
      if (m.text) renderMarkdown(t.bubble, m.text);
      else t.bubble.remove();
      for (const c of m.tools) {
        let args = {};
        try { args = JSON.parse(c.arguments || "{}"); } catch (e) { /* show empty args */ }
        const entry = addChip(t, c.name, args);
        finishChip(entry, { ok: c.ok, summary: c.summary, error_code: c.error_code, ms: c.ms ?? 0 });
      }
      if (m.model) {
        t.meta.appendChild(el("span", "badge", `via ${m.model}`));
      }
    }
    scrollDown();
  }

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      send(input.value);
    }
  });
  input.addEventListener("input", () => {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 140) + "px";
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    send(input.value);
  });
  toggle.addEventListener("click", () => panel.classList.toggle("open"));

  renderProfile(boot.profile);
  renderCart(boot.cart);
  renderRecent(boot.recent_orders || []);
  renderHistory(boot.messages);
  if (boot.active_order) showTracking(boot.active_order);
  if (!boot.messages.length) {
    const hello = newTurn();
    renderMarkdown(hello.bubble, "Hi! Tell me what you feel like eating, e.g. *something spicy under ₹300*.");
    if (boot.usual) {
      // G2: one tap for the order they place most (it only sends a normal message)
      const chip = el("button", "quick-reply", `Order my usual from ${boot.usual.restaurant}?`);
      chip.addEventListener("click", () => {
        chip.remove();
        send("Order my usual");
      });
      hello.turn.appendChild(chip);
    }
  }
  loadSuggestions(!boot.messages.length);
  input.focus();

  // The weather call can take up to 3 s on the server, so the page never waits for it:
  // this runs after everything else is drawn, and any failure just means no badge/chip.
  async function loadSuggestions(withChip) {
    try {
      const res = await fetch("/api/suggestions");
      if (!res.ok) return;
      const s = await res.json();
      const badge = document.getElementById("weather-badge");
      badge.textContent = helpers.badgeText(s);
      badge.hidden = false;
      if (withChip) {
        const chip = el("button", "quick-reply", helpers.chipText(s));
        chip.addEventListener("click", () => {
          chip.remove();
          send("Suggest something for this weather");
        });
        messagesEl.appendChild(chip);
      }
    } catch (e) {
      /* no weather, no chip: the chat works without it */
    }
  }
})();
