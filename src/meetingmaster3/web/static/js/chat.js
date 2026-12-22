/* MeetingMaster3 "Ask AI about this meeting" (Phase 16b, R34): a non-modal side panel on the
   review page. Questions are answered from this meeting's note and transcript by New meeting's
   default model. The answer streams in as plain text and is replaced by the server's sanitised
   HTML (S3) when it is done; times in it are .ts-link buttons, which transcript.js already turns
   into player seeks. Opening the panel makes no request to a model provider. */
(function () {
  "use strict";
  const $ = (sel, root) => (root || document).querySelector(sel);
  const panel = $("#chat-panel");
  const button = $("#btn-chat");
  if (!panel || !button) return;
  const split = $("#ws-split");
  const log = $("#chat-log");
  const form = $("#chat-form");
  const input = $("#chat-input");
  const send = $("#chat-send");
  const stop = $("#chat-stop");
  const statusEl = $("#chat-status");
  const errorBox = $("#chat-error");
  const announce = $("#chat-announce");
  const modelLine = $("#chat-model");
  const consent = $("#chat-consent");
  const consentBox = $("#chat-consent-box");
  const consentName = $("#chat-consent-name");
  const unsaved = $("#chat-unsaved");
  const clearBtn = $("#chat-clear");
  const confirmBox = $("#chat-confirm");
  const url = panel.dataset.url;
  const path = panel.dataset.path;
  const POLL_MS = 600;
  const csrf = () => { const m = $('meta[name="csrf-token"]'); return m ? m.content : ""; };

  let model = null;        // what the server says will answer (describe())
  let loaded = false;
  let task = null;         // the running question's snapshot
  let pending = null;      // { user, answer } elements of the question being answered
  let lastQuestion = "";
  let consentFor = null;   // the backend this chat's consent tick was given for

  async function call(suffix, body, method) {
    const res = await fetch(url + suffix, {
      method: method || "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json", "X-CSRF-Token": csrf() },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    let out = {};
    try { out = await res.json(); } catch (e) { /* not JSON */ }
    if (!res.ok) {
      const err = new Error(out.message || "The request failed (" + res.status + ").");
      err.data = out;
      err.status = res.status;
      throw err;
    }
    return out;
  }

  // -- drawing -----------------------------------------------------------------------------
  function showError(message, hint, code) {
    const box = document.createElement("div");
    box.className = "alert error";
    const p = document.createElement("p");
    const strong = document.createElement("strong");
    strong.textContent = message;
    p.append(strong);
    if (hint) p.append(document.createTextNode(" " + hint));
    box.append(p);
    if (code === "E_CHAT_NO_MODEL" || code === "E_LLM_AUTH" || code === "E_LLM_UNKNOWN_BACKEND") {
      const link = document.createElement("a");
      link.href = "/settings/llm";
      link.textContent = "Open Settings → Language models";
      const q = document.createElement("p");
      q.append(link);
      box.append(q);
    }
    errorBox.replaceChildren(box);
  }
  const clearError = () => errorBox.replaceChildren();

  function userBubble(text) {
    const el = document.createElement("div");
    el.className = "chat-msg user";
    el.textContent = text;
    return el;
  }

  function meta(message) {
    const row = document.createElement("div");
    row.className = "chat-meta";
    const who = document.createElement("span");
    who.textContent = message.model ? message.model + (message.backend ? " · " + message.backend : "") : "";
    row.append(who);
    const copy = document.createElement("button");
    copy.type = "button";
    copy.className = "chat-copy";
    copy.textContent = "Copy";
    copy.setAttribute("aria-label", "Copy this answer");
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(message.text);
        copy.textContent = "Copied";
      } catch (e) {
        copy.textContent = "Copy failed";
      }
      setTimeout(() => { copy.textContent = "Copy"; }, 1500);
    });
    row.append(copy);
    return row;
  }

  function answerBubble(message) {
    const el = document.createElement("div");
    el.className = "chat-msg assistant note";
    const body = document.createElement("div");
    body.className = "chat-text";
    body.innerHTML = message.html; // rendered and sanitised by the server (S3)
    el.append(body);
    if (message.coverage) {
      const cov = document.createElement("p");
      cov.className = "chat-coverage";
      cov.textContent = message.coverage;
      el.append(cov);
    }
    el.append(meta(message));
    return el;
  }

  function draw(message) {
    log.append(message.role === "assistant" ? answerBubble(message) : userBubble(message.text));
  }

  const scrollDown = () => { log.scrollTop = log.scrollHeight; };

  function drawModel() {
    modelLine.replaceChildren();
    if (!model) return;
    if (!model.ok) {
      const span = document.createElement("span");
      span.className = "muted";
      span.textContent = "No model is ready.";
      modelLine.append(span);
      showError(model.error.message, model.error.hint, model.error.code);
      return;
    }
    modelLine.append(document.createTextNode("Model: "));
    const strong = document.createElement("strong");
    strong.textContent = model.model;
    modelLine.append(strong, document.createTextNode(" on " + model.backend + " "));
    const badge = document.createElement("span");
    badge.className = "badge " + (model.local ? "local" : "cloud");
    badge.textContent = model.local ? "local" : "cloud";
    modelLine.append(badge);
    const needs = model.needs_consent;
    consent.hidden = !needs;
    consentName.textContent = model.backend;
    if (consentFor !== model.backend) consentBox.checked = false;
  }

  function setBusy(on, message) {
    send.disabled = on;
    stop.hidden = !on;
    clearBtn.disabled = on;
    statusEl.textContent = message || "";
  }

  // -- loading and opening -----------------------------------------------------------------
  async function load() {
    const out = await call("?path=" + encodeURIComponent(path), undefined, "GET");
    model = out.model;
    log.replaceChildren();
    for (const m of out.messages) draw(m);
    drawModel();
    loaded = true;
    if (out.task && out.task.state === "running") {
      lastQuestion = (out.task.info && out.task.info.question) || "";
      startPending(lastQuestion);
      follow(out.task);
    }
    scrollDown();
  }

  async function open() {
    split.classList.add("chat-open");
    panel.hidden = false;
    button.setAttribute("aria-expanded", "true");
    unsaved.hidden = !(window.mm3ReviewDirty && window.mm3ReviewDirty());
    input.focus();
    if (!loaded) {
      try { await load(); } catch (err) { showError(err.message, (err.data && err.data.hint) || ""); }
    }
  }

  function close() {
    panel.hidden = true;
    split.classList.remove("chat-open");
    button.setAttribute("aria-expanded", "false");
    button.focus();
  }

  button.addEventListener("click", () => (panel.hidden ? open() : close()));
  $("#chat-close").addEventListener("click", close);
  panel.addEventListener("keydown", (evt) => {
    if (evt.key === "Escape" && !evt.defaultPrevented) {
      evt.preventDefault();
      evt.stopPropagation();
      close();
    }
  });

  // -- asking --------------------------------------------------------------------------------
  function startPending(question) {
    const user = userBubble(question);
    const answer = document.createElement("div");
    answer.className = "chat-msg assistant pending";
    const text = document.createElement("div");
    text.className = "chat-text";
    answer.append(text);
    log.append(user, answer);
    pending = { user, answer, text };
    scrollDown();
  }

  function dropPending() {
    if (!pending) return;
    pending.user.remove();
    pending.answer.remove();
    pending = null;
  }

  function giveBack() {
    if (!input.value.trim()) input.value = lastQuestion;
  }

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  async function follow(snapshot) {
    task = snapshot;
    setBusy(true, snapshot.message);
    while (task && task.state === "running") {
      await sleep(POLL_MS);
      if (!task) return;
      let out;
      try {
        out = await call("/task/" + task.id, undefined, "GET");
      } catch (err) {
        task = null;
        setBusy(false);
        dropPending();
        giveBack();
        showError(err.message, (err.data && err.data.hint) || "");
        return;
      }
      task = out.task;
      const partial = (task.info && task.info.partial) || "";
      if (pending && partial) {
        const near = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
        pending.text.textContent = partial; // plain text until the finished, sanitised answer
        if (near) scrollDown();
      }
      statusEl.textContent = task.state === "running" ? task.message : "";
    }
    finish(task);
  }

  function finish(final) {
    task = null;
    setBusy(false);
    if (!final) return;
    if (final.state === "done" && final.messages) {
      if (pending) { pending.answer.replaceWith(answerBubble(final.messages[1])); pending = null; }
      announce.textContent = "Answer: " + final.messages[1].text;
      scrollDown();
      return;
    }
    dropPending();
    giveBack();
    if (final.state === "cancelled") {
      statusEl.textContent = "Stopped. Your question is back in the box.";
      return;
    }
    const e = final.error || {};
    showError(e.message || "The question could not be answered.", e.hint || "", e.code);
  }

  async function ask() {
    const question = input.value.trim();
    if (!question || task) return;
    clearError();
    unsaved.hidden = !(window.mm3ReviewDirty && window.mm3ReviewDirty());
    if (model && model.ok && model.needs_consent && !consentBox.checked) {
      showError("Tick the box to send this meeting to " + model.backend + ", or choose a local default model in Settings.", "");
      consentBox.focus();
      return;
    }
    lastQuestion = question;
    input.value = "";
    startPending(question);
    const ticked = consentBox.checked && !consent.hidden;
    if (ticked) consentFor = model.backend;
    try {
      const out = await call("", {
        path, question,
        cloud_consent: ticked,
        consent_backend: ticked ? model.backend : null,
      });
      await follow(out.task);
    } catch (err) {
      dropPending();
      giveBack();
      setBusy(false);
      const code = err.data && err.data.code;
      if (code === "E_CONSENT_REQUIRED" || code === "E_CHAT_NO_MODEL") {
        // The default model may have changed in Settings: show what will answer now.
        try { const out = await call("?path=" + encodeURIComponent(path), undefined, "GET"); model = out.model; drawModel(); } catch (e) { /* keep the old line */ }
      }
      showError(err.message, (err.data && err.data.hint) || "", code);
    }
  }

  form.addEventListener("submit", (evt) => { evt.preventDefault(); ask(); });
  input.addEventListener("keydown", (evt) => {
    if (evt.key === "Enter" && !evt.shiftKey && !evt.isComposing) {
      evt.preventDefault();
      ask();
    }
  });
  consentBox.addEventListener("change", () => { if (consentBox.checked) clearError(); });

  stop.addEventListener("click", async () => {
    if (!task) return;
    const current = task;
    try {
      const out = await call("/task/" + current.id + "/cancel", {});
      if (task && task.id === current.id) { task = null; finish(out.task); }
    } catch (err) {
      showError(err.message, (err.data && err.data.hint) || "");
    }
  });

  // -- clearing ------------------------------------------------------------------------------
  clearBtn.addEventListener("click", () => { confirmBox.hidden = false; $("#chat-confirm-no").focus(); });
  $("#chat-confirm-no").addEventListener("click", () => { confirmBox.hidden = true; clearBtn.focus(); });
  $("#chat-confirm-yes").addEventListener("click", async () => {
    try {
      await call("", { path }, "DELETE");
      task = null;
      pending = null;
      setBusy(false);
      log.replaceChildren();
      confirmBox.hidden = true;
      statusEl.textContent = "Chat cleared.";
      input.focus();
    } catch (err) {
      showError(err.message, (err.data && err.data.hint) || "");
    }
  });
})();
