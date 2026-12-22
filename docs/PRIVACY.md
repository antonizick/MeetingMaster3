# Privacy

MeetingMaster3 is local-first. This page states what data exists, where it lives, and when it can
leave your machine. Final inventory as of Phase 15 (2026-10-12); the threat model is
[THREAT_MODEL.md](THREAT_MODEL.md).

## What data exists
| Data | Where it lives |
|---|---|
| Your audio recordings | `$XDG_DATA_HOME/meetingmaster3/jobs/<job-id>/`. While a job runs: your upload (`original.<ext>`) and a 16 kHz mono WAV. When the note is written, both are replaced by a compressed Opus copy (`audio.opus`, about 11 MB per hour), which is deleted 90 days later by default (configurable, pinnable). Audio of jobs that never finish is deleted after the same period. |
| Transcripts and notes | Your Obsidian vault (Markdown), plus working copies in job folders |
| Imported transcripts and AI conversations (Phase 15k) | The file you import is kept in its job folder as `source.<ext>`, with the parsed preview (`import.json`) and the parsed and checked transcripts, until you delete the job (it is not audio, so audio retention does not delete it). It is never copied into the vault; the note, companion and readable transcript written from it are. Its text goes to the language model exactly like a spoken transcript (a cloud backend only with your consent) |
| Downloaded Grok share (Phase 15l) | When you import a Grok share link, the downloaded conversation is kept in its job folder as `source.json` (the share's JSON as Grok sent it, including fields MeetingMaster3 does not use), like an imported file. The link itself is not stored, only its share id in the job's options. |
| Job state, feedback ratings | Local SQLite database `mm3.db`. Ratings (stars or thumbs, an optional comment, the template, backend and model used) are only stored here; the Settings > About tab exports them as CSV or JSON for your own analysis. They are never sent anywhere. |
| Voiceprints (opt-in, off by default) | Local SQLite only (`mm3.db`, tables `voiceprints` and `voiceprint_embeddings`): each remembered person's name, dates, sample count, seconds of speech and up to 20 voice signatures (256 numbers each). **Biometric data**: stored only for speakers you chose to remember, never written to the vault, logs or API responses. See [Naming speakers and voice recognition](user-guide/speakers.md). |
| Speaker naming artifacts | Job folder: `speakers.json` (labels, talk time, clip times, candidate names and scores), `speaker_map.json`, `speakers.confirmed.json`, `transcript.named.json`. With voice recognition on, `speaker_embeddings.json` holds this meeting's voice signatures until you confirm the names, then it is deleted; if the job never gets that far, the file is deleted with the audio (retention) or by "delete all voiceprints", and it is never included in exports. |
| Config, API keys, HF token | `config.yaml` (mode `0600`) or environment variables; never logged or put in the vault |
| Model weights | `$XDG_CACHE_HOME/meetingmaster3/models` (`MM3_MODELS_DIR`) |
| Transcription artifacts | Job folder: `transcript.json`, `aligned.json`, `diarization.json` (who spoke when, as time ranges; no voice embeddings), `transcript.final.json`. Deleted with the job. |
| Note drafts | Job folder: `notes.draft.md` (the generated note), `generation.json` (template, backend, model), `generate.partial.json` (finished sections while generating), `written.json` (vault paths). Deleted with the job. |
| Review workspace copies | `$XDG_DATA_HOME/meetingmaster3/reviews/<mm3-id>/` (folder `0700`): the last few versions of a note as you opened it (used to detect edits made elsewhere), your unsaved edits (`draft.json`, deleted when you save) and a template switch waiting for your confirmation. They contain meeting text; delete the folder to remove them. Archived versions of sections and notes go to an `Archive` folder in your vault. |
| Feedback ratings | `mm3.db` (`feedback` table) |
| Copy of the audio in the vault (optional, off by default) | Your vault's attachments folder, linked from the note (`mm3-audio`); never replaces an existing file |
| Logs | The terminal (stderr) of `mm3 serve`; secrets are redacted and transcript text is not logged at the default level. Nothing is written to a log file unless you redirect it |
| Search index (Phase 15i) | `$XDG_DATA_HOME/meetingmaster3/search.db` (mode `0600`, never in the vault): a copy of the text of every meeting note (by section, AI Recommendations left out) and companion transcript (in windows with times and speaker names), each meeting's title, date, participants and named speakers, file paths and hashes, and the passages' meaning vectors (float numbers from the embedding model). Derived from the vault, so it can be deleted at any time: Settings → Search & Ask-AI → **Delete index** removes the file and its `-wal`/`-shm` files and turns indexing off; deleting the file by hand works too. SQLite `secure_delete` overwrites the text of meetings dropped from the index. |
| Ask-AI answers (Phase 15j) | In the vault, `MM3 Answers/` by default (`ask.answers_subfolder`): one note per answer with the question, the answer, a table of the cited meetings (dates, attendees, people and stated roles), short findings and quotes from them, and how it was answered (searches, model, time). In `mm3.db` (`answers` and `answer_sources` tables): the question, when it was asked, backend and model, the note's path, the cited meeting ids, titles and dates, and the short findings. Delete an answer from the app (removes both) or delete the note in Obsidian and press *Forget*. *Keep every answer* off (`ask.keep_history`) keeps nothing. Answers are not indexed for search. |
| Meeting chats (Phase 16b) | Local SQLite only (`mm3.db`, table `meeting_chats`): each question asked with **Ask AI** on a meeting's review page and its answer, with the meeting id, backend, model, time and the "too long to read in full" line if there was one. Never written to the vault and never indexed for search. **Clear chat** in the panel deletes one meeting's chat; Settings → Privacy → **Delete all meeting chats** deletes every one. Both really delete (SQLite `secure_delete`, then the WAL is truncated). A cancelled or failed question is not stored. Included in *Export all app data*. |
| Templates | Your vault's templates folder (`MeetingMaster3/templates/`); `templates.installed.json` in the app data folder records only file hashes, to avoid overwriting your edits. |

## Exports
**Export all app data** (Settings > About) builds a zip on your computer: the database tables as JSON, your settings with every secret masked, and each meeting's working files. It contains no API keys or tokens, no audio and no voiceprints. A meeting's **Download** menu exports its note, transcript or a zip (with the audio while it is kept). Nothing is uploaded by the app.

## What can leave your machine
- **Model downloads** from Hugging Face, download.pytorch.org and Ollama (inbound; your IP address
  and the model names are visible to those services, and the gated diarization model is tied to your
  Hugging Face account through your token). These are the only network calls transcription makes:
  once a model is cached, it is loaded from disk without contacting Hugging Face (verified in Phase 06
  by recording every socket connection of a full diarized job: the only one was to a local Ollama).
  `transcription.offline: true` (or `HF_HUB_OFFLINE=1`) also forbids downloads.
- **A local Ollama** is asked to unload its models before transcription (a request to
  `127.0.0.1`; nothing leaves the machine).
- **Transcript text sent to a cloud LLM**, only if you choose a cloud backend (AWS Bedrock, OpenRouter
  or another OpenAI-compatible endpoint). The UI badges the backend as "local" or "cloud: <provider>"
  and asks for confirmation on first use per job (which you can remember per backend): the job
  pauses before anything is sent, and declining stops it with nothing sent. A remote Ollama on another machine counts as cloud. Only the transcript text and prompt are sent; audio never leaves the machine.
  With **AWS Bedrock** the text goes to your own AWS account in the region you chose; a model ID that starts
  with a geography (`us.`, `eu.`, `apac.`) may be processed in another region of that geography, and one that
  starts with `global.` in any AWS region. Pick an in-region or geographic ID if data residency matters
  ([llm-backends.md](user-guide/llm-backends.md#aws-bedrock)).
- **Meeting text sent to a cloud embedder** (search, Phase 15i), only if you choose a cloud backend as the search
  embedder **and** tick its separate *Allow search indexing* switch (`cloud_embedding_consent`). Then building the
  index sends the **full text of every indexed meeting** (notes and transcripts) to that provider, and every search
  sends its query text. Note writing's remembered consent does not cover this. Without the switch nothing is sent
  and search works by words only. The default embedder is the local Ollama (`nomic-embed-text`), which sends
  nothing; the Search page shows a "local" or "cloud: <provider>" badge for the embedder.
- **Meeting excerpts sent to a cloud model by Ask-AI** (Phase 15j), only if you choose a cloud backend on the Ask-AI page
  **and** tick *Send the excerpts … for this question* (or `mm3 ask --allow-cloud`), or turned on that backend's
  separate *Always allow Ask-AI* switch (`ask_consent_remembered`). Then the question and the matching
  passages of up to `ask.max_meetings` (25) meetings, with their titles, dates, participants, named speakers and
  Meeting Context sections, are sent to the provider. Consent for writing notes does not cover Ask-AI. The default is the
  local model, which sends nothing.
- **A meeting's note and transcript sent to a cloud model by Ask AI on its review page** (Phase 16b), only if New
  meeting's default backend is a cloud backend **and** either its note-writing consent is remembered (*Remember my
  consent*, `consent_remembered`: the same data, one meeting's transcript, to the same provider) or you tick the box in
  the panel, once per chat. The tick counts only for the backend it was given for: if the default backend changes, you
  are asked again. Each question sends that meeting's whole note and transcript (or, for a meeting too long for the
  model, the note and the parts that best match), the meeting's title, date, participants and speakers, the earlier
  questions and answers of that chat, and the question. Nothing about other meetings is sent. The Ask-AI page's
  *Always allow Ask-AI* switch does not cover this. With a local default model nothing leaves the machine.
- **A request to grok.com when you import a Grok share link** (Phase 15l), only when you paste a share link and start
  that import. MeetingMaster3 makes one HTTPS request to `grok.com` for that one shared conversation. Grok sees the share's id,
  your IP address, the time and the user agent `MeetingMaster3/<version> (Grok share import)`. Nothing from your vault or
  your other meetings is sent, and no cookies, login or account. This is the only request MeetingMaster3 makes to a
  website that is not a language model or a model download. File imports never contact anything.
- **Your vault**, if you sync it (Obsidian Sync, cloud drives). That is outside this app's control.
  If you enable the optional "copy audio to vault" setting, the audio syncs too.

## What never leaves
No telemetry, analytics or crash reports are sent. Audio and voiceprints are never uploaded by the app.
Some libraries report usage by default, and MeetingMaster3 switches them off before they load:
pyannote.audio 4 would send model names, audio durations and speaker counts to `otel.pyannote.ai`
(`PYANNOTE_METRICS_ENABLED=false`), and Hugging Face Hub telemetry is disabled
(`HF_HUB_DISABLE_TELEMETRY=1`, `DO_NOT_TRACK=1`).

## Your controls
Delete the search index (Settings → Search & Ask-AI), clear a meeting's Ask AI chat or delete all of them (Settings → Privacy), delete any meeting's audio, pin audio to keep it, list and delete voiceprints or wipe the store, and
set the audio retention period (forever / N days / delete after write).

**Voiceprints.** Voice recognition is off unless you set `privacy.voiceprints_enabled: true`. While it
is off, no voice signatures are computed at all. When it is on, a voice is remembered only when you
tick "remember this voice" for that speaker. `uv run mm3 voiceprints list` shows who is stored (never
the signatures), `mm3 voiceprints delete <id>` forgets one person and `mm3 voiceprints wipe` forgets
everyone; the API equivalents are `GET /api/voiceprints`, `DELETE /api/voiceprints/<id>` and a two-step
`DELETE /api/voiceprints` (confirmation token). Deletion is physical: SQLite's `secure_delete`
overwrites the records and the write-ahead log is flushed and truncated. Turning the feature off keeps
stored voiceprints (unused) until you delete them.

Everything above is in **Settings**: *Privacy* (audio retention, preview and prune, voiceprints list,
delete and two-step "delete all"), *About & diagnostics* (export all app data, open the config folder),
and each meeting's *Download* menu. On the command line: `uv run mm3 jobs list` shows each job's audio
status, `uv run mm3 jobs prune --dry-run` lists what is due for deletion and `uv run mm3 jobs prune`
deletes it (it also runs at startup and every 24 hours); `POST /api/jobs/<id>/pin` keeps a meeting's
audio and `DELETE /api/jobs/<id>` removes a job and all its files. Retention follows the current
setting: switching to *forever* also keeps audio that was due to expire.
