# Phase 16a: Load the model list on New meeting only when Notes is used

**Model:** Sonnet 5.5 (`/model claude-sonnet-5-5`) · **Depends on:** 16 · **Branch:** `phase-16a-lazy-model-list` · **Worktree:** `../MeetingMaster3-phase-16a`

Inserted with `/phase-add` after the 0.1.0 release (ADR-0034, ADR-0056). New meeting is the landing page, and every
visit fetches the model list and prices from the default backend, twice, although most meetings use the default model.
This phase makes the page quiet until the user goes to its **3. Notes** card. It can run in parallel with 16b.

## Read first
- `CLAUDE.md`, `prompts/MM3_shared-instructions.md`, `docs/MM3_SPECIFICATION.md` §15 (S6), and **ADR-0056**.
- ADR-0029 (model checks before a job), ADR-0042 (cloud model picker), ADR-0019 (HTMX partials, Alpine CSP build).

## Nick's request (verbatim intent, 2026-12-21 15:04 CST)
"Right now, whenever the user opens up Meeting Master 3, they appropriately land on the 'New Meeting' page. However,
every single time the user navigates to this page, there is an inherent delay while the model list is retrieved from the
internet, causing a poor user experience and a delay. Can we modify the 'New Meeting' page so that when the user
navigates to it, the model list and prices etc. are not updated until or unless the user clicks in the 3. Notes Panel,
and only then would the page refresh the models and the pricing etc. that it is doing right now automatically every time
the page loads"

## Decisions already made (ADR-0056)
- The trigger is the first click **or keyboard focus** inside the Notes card, once per page visit. No other card, and not
  the page load, starts a model or price request.
- No server-side cache of the list or prices: when the user does go to Notes, the data is fresh, as today.
- The configured default backend and model are shown at once from the settings; they need no request.

## Goal
Opening New meeting sends no model or price request and shows no "Synchronizing models…" banner. The first click or focus
in **3. Notes** loads the list, prices and recommendations exactly as they load today. A meeting can be started with the
default model without the list ever loading.

## What exists (verified 2026-12-21 15:04 CST; re-check before relying on it)
- Measured on Nick's running server (default backend OpenRouter): `GET /` 0.20-0.25 s; `GET /api/llm/backends/openrouter/models`
  5.2-5.7 s; `GET /settings/llm/openrouter/models?target=model` 5.3-5.5 s. The page makes **both** calls on every load.
- `src/meetingmaster3/web/static/app.js`, Alpine component `uploader`: `init()` calls `backendChanged()` →
  `listModels()` (JSON: fills `models`, `suggestedModel`, `modelNote`, `modelProblem`) and → `refreshPicker()` (HTMX partial into
  `#model-picker`; sets `syncing`), then `templateChanged()` → `refreshPicker()` again (debounced 50 ms).
- **Other callers of `refreshPicker()`:** `modeChanged()` (audio/import) and `loadHardware()` (a file was chosen, or
  diarization toggled; it passes the audio length for the cost estimate). These are outside Notes and must stay quiet too.
- `backendChanged()` also sets the badge, consent state and the `#model` value from `data-model`, and opens the cloud consent
  dialog when the backend needs consent that is not remembered. That part needs no network.
- `web/templates/new.html`: `<section aria-labelledby="h-notes">` holds Template, Language model, Model, `#model-picker`,
  the `.sync` banner and Extra instructions. `web/pages.py:new_meeting` makes no provider request.
- `listModels()` today fills an **empty** model field with the suggested model, and `submit()` refuses a model known to be
  unusable (`modelProblem`). On the server, `templates/model_check.py:preflight` rejects unusable models before a job is queued,
  but only for **local** backends, and it returns early when no model is chosen at all (the job would then fail after
  transcription, in `templates/stages.py:resolve_model`).
- Tests: `tests/e2e/test_model_picker_flow.py` (picks a backend in Notes, then expects the picker and the banner),
  `tests/e2e/test_web_flow.py`, `tests/unit/web/test_pages.py`; `scripts/capture_screenshots.py` captures this page.
- The review page and Settings already load their lists on demand; leave them alone.

## Tasks
1. **Gate in `uploader`.** Add one flag (for example `modelsWanted`, false at start). `listModels()` and `refreshPicker()` return without
   a request, and without setting `syncing`, while it is false. Keep the local half of `backendChanged()` (badge,
   consent, default model) running at load.
2. **Trigger.** On the Notes section, `focusin` and `click` call one method that sets the flag and loads the list and picker
   once. The click that opens the Template or Language model menu must still work: check that the banner appearing
   does not move the control under the pointer or close an open native menu. After that, backend, template, mode, file and
   diarization changes refresh as they do today. If the first action is itself a backend change, send one set of
   requests, not two.
3. **Current state on the first load.** A file chosen before Notes was opened must still give the right meeting length
   (`audioMinutes`) in the first cost estimate.
4. **Before activation, say so quietly:** a one-line hint in the Model field, such as "Using your default model. Click here to
   see other models and prices." Hide it once loading starts.
5. **Safe start without the list.** If the model field is empty at submit and the list was never loaded, load it, let the
   suggestion fill in, move focus to the Model field and ask the user to check it, instead of queueing a job that would fail
   after transcription. With a default model set, submit goes straight through with no list request. A failed list request
   keeps today's message and lets a typed model through.
6. **Browser back/forward and reload:** a page restored with form values must not start a request by itself.

## Out of scope
- Caching the model list or prices; merging the JSON and HTML requests into one (record it as a follow-up if it looks easy).
- When the consent dialog opens; the review page's and Settings' pickers; provider speed.

## Tests
- **e2e** (Playwright, fake or stub providers; record requests): page load, choosing a file, switching audio/import and
  toggling diarization make **zero** requests to `/api/llm/backends/*/models` and `/settings/llm/*/models`; the first click in Notes
  makes one of each; more clicks make none; keyboard Tab into Notes triggers it too; a backend change still reloads.
- A meeting submitted without touching Notes uses the default backend and model; an empty default model is handled as in task 5.
- Update `test_model_picker_flow.py` for the new trigger, keeping its assertions on banner, prices and picks.
- Full `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy src`.

## Acceptance criteria (check in the real app)
- With OpenRouter as the default backend, opening New meeting shows no banner, and the browser's network panel shows no
  model-list request; navigating away and back behaves the same.
- Clicking anywhere in **3. Notes** shows the banner, then the same drop-down, prices and recommendations as before.
- A recording can be uploaded and started without opening Notes, and its note is written with the default model.

## Phase-specific docs
`docs/user-guide/llm-backends.md` and `getting-started.md` (when the list loads), `CHANGELOG.md` `[Unreleased]` (Changed), ADR-0056
(add an implementation note), and the README or guide screenshot of New meeting if it visibly changes. The owner's
project note is now in `05 Archive/` of the vault, not `02 Projects/`.

Then the standard close-out checklist.
