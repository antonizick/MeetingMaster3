/* MeetingMaster3 UI behaviour. No inline script is allowed by the CSP, so everything lives here.
   Alpine runs in its CSP build: templates may only reference properties and call methods. */
(function () {
  "use strict";

  const csrfToken = () => {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.content : "";
  };

  function toast(kind, message, hint) {
    const region = document.getElementById("toasts");
    if (!region) return;
    const el = document.createElement("div");
    el.className = "toast " + kind;
    el.setAttribute("role", kind === "error" ? "alert" : "status");
    const strong = document.createElement("strong");
    strong.textContent = message;
    el.append(strong);
    if (hint) el.append(" ", hint);
    region.replaceChildren(el);
  }
  window.mm3Toast = toast; // used by the review workspace (static/js/review.js)

  // -- Model drop-down (Settings and New meeting): choosing an option fills the model input. The
  // input stays the value that is saved or submitted, so a typed custom id still works. ----------
  document.body.addEventListener("change", (evt) => {
    const select = evt.target instanceof Element ? evt.target.closest("select[data-model-target]") : null;
    if (!select || !select.value) return;
    const input = document.getElementById(select.getAttribute("data-model-target") || "");
    if (!input) return;
    input.value = select.value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });

  // A freshly loaded drop-down starts on the model already in the input, if the list has it.
  document.body.addEventListener("htmx:afterSwap", (evt) => {
    const root = evt.target instanceof Element ? evt.target : null;
    if (!root) return;
    for (const select of root.querySelectorAll("select[data-model-target]")) {
      const input = document.getElementById(select.getAttribute("data-model-target") || "");
      if (input && Array.from(select.options).some((o) => o.value === input.value)) {
        select.value = input.value;
      }
    }
  });

  // -- Copy-path buttons (Settings > About): <button data-copy="text"> -------------------------------
  document.body.addEventListener("click", (evt) => {
    const button = evt.target instanceof Element ? evt.target.closest("[data-copy]") : null;
    if (!button) return;
    const text = button.getAttribute("data-copy") || "";
    const done = () => toast("info", "Copied.", text);
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done, () => toast("error", "Could not copy.", text));
    } else {
      toast("info", "Select and copy this path:", text);
    }
  });

  // -- HTMX: show failed requests as toasts instead of swapping them in -------------------------
  document.body.addEventListener("htmx:beforeSwap", (evt) => {
    const xhr = evt.detail.xhr;
    if (!xhr || xhr.status < 400) return;
    evt.detail.shouldSwap = false;
    evt.detail.isError = false;
    const type = xhr.getResponseHeader("Content-Type") || "";
    if (type.includes("json")) {
      try {
        const err = JSON.parse(xhr.responseText);
        toast("error", err.message || "The request failed.", err.hint || "");
        return;
      } catch (e) { /* fall through */ }
    } else if (type.includes("html") && xhr.responseText.includes('class="toast error"')) {
      document.getElementById("toasts").innerHTML = xhr.responseText; // our own escaped fragment
      return;
    }
    toast("error", "The request failed (" + xhr.status + ").", "Reload the page and try again.");
  });
  document.body.addEventListener("htmx:sendError", () => {
    toast("error", "Cannot reach MeetingMaster3.", "Is the server still running?");
  });

  // -- Paged sections (Meetings): after a page swap, put focus back on the section heading -------
  document.body.addEventListener("htmx:afterSwap", (evt) => {
    const elt = evt.detail && evt.detail.requestConfig ? evt.detail.requestConfig.elt : null;
    const id = elt && elt.dataset ? elt.dataset.focus : "";
    const heading = id ? document.getElementById(id) : null;
    if (heading) heading.focus({ preventScroll: false });
  });

  // -- Job page: the SSE stream says "something changed", the server renders the panel ---------
  function setupJobPanel() {
    const panel = document.getElementById("job-panel");
    if (!panel || !panel.dataset.eventsUrl) return;
    const live = document.getElementById("live-status");
    let source = null;
    let queued = false;
    let lastLive = "";

    const marker = () => panel.querySelector("[data-live]");
    const isFinal = () => {
      const m = marker();
      return m ? m.dataset.final === "true" : panel.dataset.final === "true";
    };
    const refresh = () => {
      if (queued) return;
      queued = true;
      setTimeout(() => { queued = false; htmx.trigger(panel, "mm3:refresh"); }, 250);
    };
    const close = () => { if (source) { source.close(); source = null; } };
    const open = () => {
      if (source || isFinal() || !window.EventSource) return;
      source = new EventSource(panel.dataset.eventsUrl);
      for (const name of ["snapshot", "stage", "job"]) source.addEventListener(name, refresh);
      source.onerror = () => { close(); setTimeout(open, 2000); }; // the server closes after the end
    };

    panel.addEventListener("htmx:afterSwap", () => {
      const m = marker();
      // The tab title follows the job, so a background tab shows its state (no announcement).
      if (m && m.dataset.title && document.title !== m.dataset.title) document.title = m.dataset.title;
      if (m && live && m.dataset.live !== lastLive) {
        lastLive = m.dataset.live;
        live.textContent = lastLive;
      }
      if (isFinal()) close(); else open();
    });
    // A job that is running but quiet (a long stage) still updates its clock and ETA.
    setInterval(() => {
      const m = marker();
      if (m && ["queued", "running"].includes(m.dataset.status)) refresh();
    }, 5000);
    open();
  }

  // -- Alpine components ----------------------------------------------------------------------
  document.addEventListener("alpine:init", () => {
    Alpine.data("uploader", () => ({
      file: null,
      dragging: false,
      uploading: false,
      progress: 0,
      error: "",
      errorHint: "",
      backendName: "",
      badge: "",
      needsConsent: false,
      consented: "",
      modelNote: "",
      syncing: false, // the model list and prices are being fetched
      modelsWanted: false, // Phase 16a: the list loads on first use of the Notes card, not on page load
      modelProblem: "",
      models: {},
      suggestedModel: "",
      audioMinutes: 0,
      templateHint: "",

      dateEdited: false,
      dateFromName: false,
      mode: "audio", // or "import": a transcript or AI conversation (Phase 15k)
      shareUrl: "", // or, for an import, a Grok share link (Phase 15l)
      fetching: false, // the job is downloading the shared conversation

      today() { return new Date().toLocaleDateString("en-CA"); }, // in the browser's time zone

      init() {
        const picked = this.$root.querySelector('input[name="mode"]:checked');
        this.mode = picked ? picked.value : "audio";
        const date = this.field("meeting_date");
        date.value = this.today();
        date.addEventListener("input", () => { this.dateEdited = true; this.dateFromName = false; });
        this.backendChanged();
        this.templateChanged();
      },

      get isImport() { return this.mode === "import"; },
      get isAudio() { return this.mode !== "import"; },
      get maxMb() { return this.$root.dataset[this.isImport ? "importMaxMb" : "maxMb"]; },
      get accept() { return this.$root.dataset[this.isImport ? "importAccept" : "audioAccept"]; },
      get fileHeading() { return this.isImport ? "1. Transcript or conversation" : "1. Audio"; },
      get pickLabel() {
        return this.isImport ? "Choose a transcript or conversation file" : "Choose an audio or video file";
      },
      get titlePlaceholder() { return this.isImport ? "From the file (its heading, else its name)" : ""; },
      modeChanged(evt) {
        this.mode = evt.target.value;
        this.file = null;
        this.shareUrl = "";
        this.error = "";
        this.field("file").value = "";
        this.audioMinutes = 0;
        this.refreshPicker();
      },

      get hasError() { return this.error !== ""; },
      get hasFile() { return this.file !== null; },
      get hasLink() { return this.isImport && this.shareUrl.trim() !== ""; },
      get hasSource() { return this.file !== null || this.hasLink; },
      get cannotStart() { return !this.hasSource || this.uploading; },
      get startHint() {
        if (this.hasSource) return "";
        return this.isImport ? "Choose a file or paste a Grok share link first." : "Choose a file first.";
      },
      get dropClass() { return this.dragging ? "dragging" : ""; },
      get badgeClass() { return this.badge === "local" ? "local" : "cloud"; },
      get consentValue() {
        return this.needsConsent && this.consented === this.backendName ? "true" : "false";
      },
      get fileLabel() {
        if (this.file === null) return "No file chosen. Up to " + this.maxMb + " MB.";
        return this.file.name + " (" + (this.file.size / 1048576).toFixed(1) + " MB)";
      },

      field(name) { return this.$root.elements[name]; },

      dragOver() { this.dragging = true; },
      dragLeave() { this.dragging = false; },
      onDrop(evt) {
        this.dragging = false;
        const files = evt.dataTransfer && evt.dataTransfer.files;
        if (files && files.length) {
          this.field("file").files = files;
          this.setFile(files[0]);
        }
      },
      onPick(evt) {
        const files = evt.target.files;
        if (files && files.length) this.setFile(files[0]);
      },

      async setFile(file) {
        this.file = file;
        this.error = "";
        const max = Number(this.maxMb) * 1048576;
        if (file.size > max) {
          this.error = "That file is larger than the " + this.maxMb + " MB limit.";
          this.errorHint = this.isImport ? "Split the conversation into parts first."
            : "Trim or compress the recording first.";
        }
        this.prefill(file.name);
        if (this.isAudio) this.loadHardware();
      },

      async prefill(name) {
        let guess = {};
        try {
          const res = await fetch("/ui/parse-filename?name=" + encodeURIComponent(name));
          guess = await res.json();
        } catch (e) { /* the form just stays empty */ }
        const title = this.field("title");
        const date = this.field("meeting_date");
        const time = this.field("meeting_time");
        // An import's title comes from the file itself (its heading) on the server.
        if (!title.value && this.isAudio) title.value = guess.title || name.replace(/\.[^.]+$/, "");
        // A date found in the file name beats the "today" default, but never an edit by the user.
        if (!this.dateEdited) {
          date.value = guess.date || this.today();
          this.dateFromName = Boolean(guess.date);
        }
        if (!time.value && guess.time) time.value = guess.time;
      },

      audioDuration() {
        return new Promise((resolve) => {
          const probe = document.createElement("audio");
          const url = URL.createObjectURL(this.file);
          const done = (value) => { URL.revokeObjectURL(url); resolve(value); };
          probe.preload = "metadata";
          probe.onloadedmetadata = () => done(Number.isFinite(probe.duration) ? probe.duration : null);
          probe.onerror = () => done(null);
          probe.src = url;
        });
      },

      async loadHardware() {
        if (this.file === null) return;
        const duration = await this.audioDuration();
        this.audioMinutes = duration ? duration / 60 : 0;
        this.refreshPicker();
        const diarize = this.field("diarize").checked;
        let url = "/ui/hardware?diarize=" + diarize;
        if (duration) url += "&duration=" + duration.toFixed(1);
        htmx.ajax("GET", url, { target: "#hardware-panel", swap: "innerHTML" });
      },
      diarizeChanged() { this.loadHardware(); },

      templateChanged() {
        const sel = this.field("template");
        const opt = sel.options[sel.selectedIndex];
        this.templateHint = opt ? opt.dataset.description || "" : "";
        this.refreshPicker();
      },

      // The first click or focus in the Notes card loads the model list and prices, once per visit.
      // The Language model drop-down waits for its own change (or blur), so choosing another
      // backend as the first action sends one set of requests, not two.
      wantModels(evt) {
        if (this.modelsWanted) return;
        if (evt && evt.type !== "focusout" && evt.target && evt.target.id === "backend") return;
        this.modelsWanted = true;
        return this.listModels(this.backendName, this.badge === "local");
      },
      get modelHint() {
        if (this.modelsWanted) return "";
        return this.field("model").value.trim()
          ? "Using your default model. Click here to see other models and prices."
          : "No default model is set. Click here to choose one.";
      },

      backendChanged(evt) {
        const sel = this.field("backend");
        const opt = sel.options[sel.selectedIndex];
        if (!opt) return;
        this.backendName = opt.value;
        this.badge = opt.dataset.badge || "";
        this.needsConsent = opt.dataset.consent === "yes";
        this.field("model").value = opt.dataset.model || "";
        if (evt && evt.type === "change") this.modelsWanted = true; // the user is in Notes now
        this.listModels(opt.value, this.badge === "local");
        if (this.needsConsent && this.consented !== opt.value) this.$refs.consent.showModal();
      },
      allowCloud() {
        this.consented = this.backendName;
        this.$refs.consent.close();
      },
      refuseCloud() {
        this.$refs.consent.close();
        const sel = this.field("backend");
        const local = Array.from(sel.options).find((o) => o.dataset.consent === "no");
        if (local) { sel.value = local.value; this.backendChanged(); }
      },

      async listModels(name, isLocal) {
        if (!this.modelsWanted) return; // quiet until the user goes to Notes (Phase 16a)
        this.models = {};
        this.suggestedModel = "";
        this.modelNote = "";
        this.modelProblem = "";
        this.refreshPicker(name);
        try {
          const res = await fetch("/api/llm/backends/" + encodeURIComponent(name) + "/models");
          const body = await res.json();
          if (!res.ok) throw new Error(body.hint || body.message);
          if (this.backendName && this.backendName !== name) return; // the user moved on
          for (const m of body.models) this.models[m.id] = m;
          this.suggestedModel = body.suggested || "";
          const input = this.field("model");
          const current = this.models[input.value];
          if ((!input.value || (current && !current.usable)) && this.suggestedModel) {
            input.value = this.suggestedModel;
          }
          if (!body.models.length) this.modelNote = "No models are listed for this backend yet.";
          else if (!this.suggestedModel) {
            this.modelNote = isLocal
              ? "None of the installed models can write notes. Install a chat model, for " +
                "example: ollama pull qwen3:8b"
              : "None of the listed models can write notes. Type a model id, or choose " +
                "Show all models.";
          } else this.modelChanged();
        } catch (e) {
          this.modelNote = "Could not list models (" + e.message + "). You can type a model name.";
        }
      },

      // The grouped drop-down (capable models, prices, recommendations) is rendered on the server.
      refreshPicker(name) {
        if (!this.modelsWanted) return;
        const slot = document.getElementById("model-picker");
        if (!slot) return;
        const backend = name || this.backendName || this.field("backend").value;
        let url = "/settings/llm/" + encodeURIComponent(backend) + "/models?target=model";
        if (this.audioMinutes) url += "&minutes=" + this.audioMinutes.toFixed(1);
        const template = this.field("template").value;
        if (template) url += "&template=" + encodeURIComponent(template);
        clearTimeout(this.pickerTimer); // a backend and a template change arrive together
        this.syncing = true;
        const token = (this.pickerToken = (this.pickerToken || 0) + 1);
        const done = () => { if (token === this.pickerToken) this.syncing = false; };
        this.pickerTimer = setTimeout(
          () => htmx.ajax("GET", url, { target: "#model-picker", swap: "innerHTML" })
            .then(done, done), 50);
      },

      modelChanged() {
        const id = this.field("model").value.trim();
        const m = this.models[id] || this.models[id + ":latest"];
        this.modelProblem = "";
        if (!m) { this.modelNote = ""; return; }
        const better = this.suggestedModel ? " Try " + this.suggestedModel + "." : "";
        if (!m.usable) this.modelProblem = id + ": " + (m.reason || "cannot write notes.") + better;
        this.modelNote = this.modelProblem || (m.context_window
          ? "Reads up to " + m.context_window.toLocaleString() + " tokens at a time." : "");
      },

      options() {
        const form = this.$root;
        const v = (n) => form.elements[n].value.trim();
        const list = (n) => v(n).split(",").map((s) => s.trim()).filter(Boolean);
        const opts = {
          title: v("title"),
          template: v("template"),
          remember_template: true,
          backend: v("backend"),
          cloud_consent: this.consentValue === "true",
          participants: list("participants"),
          tags: list("tags"),
        };
        const put = (key, value) => { if (value !== "") opts[key] = value; };
        if (this.isImport) {
          if (this.hasLink) opts.share_url = this.shareUrl.trim();
          // Today's date is only a default: a date in the file (or its name) wins on the server.
          if (this.dateEdited || this.dateFromName) put("meeting_date", v("meeting_date"));
          put("meeting_time", v("meeting_time"));
          put("location", v("location"));
          put("model", v("model"));
          put("instructions", v("instructions"));
          return opts;
        }
        opts.diarize = form.elements.diarize.checked;
        put("meeting_date", v("meeting_date"));
        put("meeting_time", v("meeting_time"));
        put("location", v("location"));
        put("model", v("model"));
        put("instructions", v("instructions"));
        for (const key of ["min_speakers", "max_speakers", "batch_size"]) {
          const el = form.elements[key];
          if (el && el.value !== "") opts[key] = Number(el.value);
        }
        for (const key of ["transcription_model", "compute_type"]) {
          const el = form.elements[key];
          if (el && el.value.trim() !== "") opts[key] = el.value.trim();
        }
        return opts;
      },

      // No default model and the list never loaded: load it so the suggestion fills in, and ask
      // the user to check it, instead of queueing a job that would fail after transcription.
      async askForModel() {
        await this.wantModels();
        const input = this.field("model");
        this.error = input.value.trim()
          ? "No default model was set. We suggest " + input.value.trim() + "."
          : "Choose a model before starting.";
        this.errorHint = input.value.trim()
          ? "Check the model in Notes, then press Start again."
          : "Pick one from the list in Notes, or type a model id.";
        input.focus();
      },

      submit() {
        if (!this.hasSource || this.uploading) return;
        if (this.file !== null && this.hasLink) {
          this.fail("Choose a file or paste a share link, not both.", "Clear one of them and start again.");
          return;
        }
        if (this.needsConsent && this.consented !== this.backendName) {
          this.$refs.consent.showModal();
          return;
        }
        if (!this.modelsWanted && !this.field("model").value.trim()) {
          this.askForModel();
          return;
        }
        if (this.modelProblem) {
          this.error = "Choose another model before starting.";
          this.errorHint = this.modelProblem;
          this.field("model").focus();
          return;
        }
        this.error = "";
        this.uploading = true;
        this.progress = 0;
        const body = new FormData();
        body.append("options", JSON.stringify(this.options()));
        if (!this.hasLink) body.append("file", this.file, this.file.name);
        const xhr = new XMLHttpRequest();
        xhr.open("POST", this.isImport ? "/api/imports" : "/api/jobs");
        xhr.setRequestHeader("X-CSRF-Token", csrfToken());
        xhr.upload.onprogress = (e) => {
          if (e.lengthComputable) this.progress = Math.round((e.loaded / e.total) * 100);
        };
        xhr.onload = () => {
          let data = {};
          try { data = JSON.parse(xhr.responseText); } catch (e) { /* not JSON */ }
          if (xhr.status === 201 && data.id) {
            if (this.hasLink) this.awaitDownload(data.id);
            else window.location.assign("/jobs/" + data.id);
            return;
          }
          this.fail(data.message || "The upload failed (" + xhr.status + ").", data.hint || "");
        };
        xhr.onerror = () => this.fail("Cannot reach MeetingMaster3.", "Is the server still running?");
        xhr.send(body);
      },
      // A share link is downloaded by the job's first stage: wait for it here, so a link that
      // is not shared, an unreachable grok.com or a changed Grok shows its error on this page.
      async awaitDownload(id) {
        this.fetching = true;
        const until = Date.now() + 90000;
        while (Date.now() < until) {
          await new Promise((r) => setTimeout(r, 700));
          let job = null;
          try { job = await (await fetch("/api/jobs/" + id)).json(); } catch (e) { continue; }
          const parse = (job.stages || []).find((st) => st.stage === "import_parse");
          if (job.status === "failed" && job.error) {
            this.fetching = false;
            this.fail(job.error.message, job.error.hint || "");
            fetch("/api/jobs/" + id, { method: "DELETE", headers: { "X-CSRF-Token": csrfToken() } });
            return;
          }
          if ((parse && parse.status === "completed") || !["queued", "running"].includes(job.status)) break;
        }
        window.location.assign("/jobs/" + id);
      },
      fail(message, hint) {
        this.fetching = false;
        this.uploading = false;
        this.error = message;
        this.errorHint = hint;
      },
    }));

    // Import check (Phase 15k): a turn's name button gives the turn to the next speaker.
    Alpine.data("importCheck", () => ({
      speakers() {
        return Array.from(this.$root.querySelectorAll('input[name^="name__"]')).map((el, i) => ({
          label: el.dataset.label,
          name: el.value.trim() || el.defaultValue || el.dataset.label,
          colour: i % 8,
        }));
      },

      paint(btn, speaker) {
        btn.dataset.label = speaker.label;
        btn.textContent = speaker.name;
        btn.className = "who spk-" + speaker.colour;
        const n = Number(btn.closest("li").dataset.i) + 1;
        btn.setAttribute("aria-label", "Turn " + n + ": said by " + speaker.name +
          ". Press to give it to the next speaker.");
      },

      flip(evt) {
        const btn = evt.currentTarget;
        const list = this.speakers();
        if (list.length < 2) return;
        const at = list.findIndex((s) => s.label === btn.dataset.label);
        const next = list[(at + 1) % list.length];
        this.paint(btn, next);
        btn.parentElement.querySelector('input[type="hidden"]').value = next.label;
        btn.closest("li").classList.add("changed");
      },

      renamed(evt) {
        const label = evt.target.dataset.label;
        const speaker = this.speakers().find((s) => s.label === label);
        for (const btn of this.$root.querySelectorAll(".who")) {
          if (btn.dataset.label === label) this.paint(btn, speaker);
        }
      },
    }));

    Alpine.data("speakers", () => ({
      stopAt: null,

      init() {
        const audio = document.getElementById("speaker-audio");
        audio.addEventListener("timeupdate", () => {
          if (this.stopAt !== null && audio.currentTime >= this.stopAt) {
            audio.pause();
            this.stopAt = null;
          }
        });
        audio.addEventListener("error", () => {
          toast("error", "The audio cannot be played.", "It may have been removed by the retention policy.");
        });
      },

      play(evt) {
        const audio = document.getElementById("speaker-audio");
        const start = Number(evt.currentTarget.dataset.start);
        this.stopAt = Number(evt.currentTarget.dataset.end);
        const go = () => { audio.currentTime = start; audio.play(); };
        if (audio.readyState >= 1) go();
        else { audio.addEventListener("loadedmetadata", go, { once: true }); audio.load(); }
      },

      useSuggestion(evt) {
        const box = evt.currentTarget.closest("fieldset");
        box.querySelector('input[name^="name__"]').value = evt.currentTarget.dataset.name;
        box.querySelector('input[name^="person__"]').value = evt.currentTarget.dataset.person;
      },

      nameTyped(evt) {
        const box = evt.target.closest("fieldset");
        const hidden = box.querySelector('input[name^="person__"]');
        const known = Array.from(document.querySelectorAll("#people-list option"));
        const match = known.find((o) => o.value === evt.target.value);
        hidden.value = match ? match.dataset.person : "";
      },
    }));
  });

  document.addEventListener("DOMContentLoaded", setupJobPanel);
})();
