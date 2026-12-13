# web/ — FastAPI backend (:4020) + Next.js frontend (:4010)

Run both from the **main checkout** (worktrees lack tracks/.env/venv).
Ports 4010/4020 are the live prod stack — dev servers go on 4011/4021.

## Architecture decisions

- **Automatic published-track preparation**: `track_processing.py` owns a
  single lifespan worker with durable queued/running/ready/failed catalog
  state. The initial ingest write includes the queued marker; automatic
  session eligibility excludes pending/failed entries. Per-track CPU analysis
  runs in a bounded subprocess; web publishes and result commits share a
  lock and atomic catalog replacement. The take row polls status and offers
  retry/legacy preparation. See `docs/track-preparation.md` for limits,
  notably single-worker operation and no concurrent CLI catalog writers.

- **S0 ACE control** (`ace_control.py`, `ace_supervisor.py`): opt-in via
  `ACESTEP_CONTROL_URL`; deployment and limits in `docs/s0-ace-control.md`.
  The supervisor runs on the GPU host and only manages the fixed user unit
  `apollo-acestep.service`. Apollo needs one worker: a shared admission lock
  covers task/edit release, lifecycle commands and live WS registration.
  Queue UNKNOWN is never idle. A pending generation record prevents stopping
  before its results are persisted. The Generations service panel remains
  visible while ACE is down and refreshes generation availability when ready.

- **Catalog playback queue**: the always-visible `CatalogPlayer` uses the
  shared player, not a second audio element. Catalog card/detail playback and
  Play results set `queueSource="catalog"`; search, genre and favorites then
  update the queue without seeking/restarting the song. If the song leaves
  the results, Next/end advances to the first result; empty/loading results
  stop auto-advance. Other pages' queues remain untouched until explicit
  catalog playback. The bar is catalog-only; audio still survives navigation.

- **Catalog loaders here must NOT filter session eligibility.**
  `pipeline.load_catalog` feeds stream-by-id, ratings and the library
  UI — a short track must still resolve. The eligibility screen lives
  in the SELECTION paths (`agent/eligibility.py` consumers).
- **`brief_parser` follows `AGENT_PROVIDER`, never a hardcoded
  vendor** (v3.11). It called Anthropic unconditionally, so on this
  box — no `ANTHROPIC_API_KEY` since the move to local LM Studio —
  every free-text brief silently parsed to all-null and the planner
  fell back to the conversational genre-guard. Detection is read at
  CALL time (not import) so a late-loaded `.env` still works, and
  `AGENT_PROVIDER=mock` short-circuits before any network. The local /
  Azure path asks for a JSON object rather than a forced tool call:
  small models are markedly better at emitting JSON than at
  function-calling, and `_normalize` treats the payload as untrusted
  either way.
- **Generator module (`generator.py` + `acestep_client.py`, G0)** —
  ACE-Step lives behind its own router (one `include_router` line in
  `app.py`, the `render.py` precedent). `GET /api/generator/health`
  returns `{available, blocked_by_live, stats}`; "unavailable" is a
  NORMAL answer, never a 5xx — `ACESTEP_BASE_URL` unset disables the
  feature with zero HTTP, and the box is off most of the time by
  design. Env is read at CALL time (the `brief_parser` lesson below).
  `live_session_active()` is Apollo's half of the **VRAM protocol**:
  ACE-Step retains ~12.5 GB of the shared 16 GB once loaded, so
  generating during a broadcast starves the DJ's LM Studio model. It
  reads the REAL registry — `ws_manager`'s `live`-channel entries,
  written by the primary live WS handler — never log output. G1's
  generation endpoints import this helper and refuse to release tasks
  while it is true; keep one definition of "a set is on air".
- **Generation endpoints (G1)** — `POST /api/generator/tasks` is the
  ONLY GPU-touching call, so it is the only one behind the 409 VRAM
  guard (`VRAM_CONFLICT_MESSAGE`, rendered verbatim by the wizard, hence
  English like the rest of the wizard's copy); polling and the audio
  proxy stay open during a live set.
  Refusal ladder: 503 disabled/unreachable → 409 live → 422 bad
  genre/field → 429 ACE queue full → 502 ACE broke. The body is
  `extra="forbid"` (a silently ignored knob only surfaces hours later as
  an ordinary take); `experimental` is a verbatim passthrough that may
  NOT shadow server-owned fields — `audio_format: "wav"` and
  `thinking: true` are the catalog contract, not preferences.
  **`bpm` defaults to the centre of the genre window** (spec §5.5:
  pinned at release time so `metas.bpm` comes back in-window and G2
  never has to re-detect it). That table is bound to
  `agent.tools._BPM_GENRE_RANGES`, NOT to the canonical
  `main.BPM_GENRE_RANGES`: importing `main` costs ~2.6 s and ~1800
  modules (librosa/numba/moviepy) inside a request handler. Since that
  copy is knowingly partial, the window table is used ONLY for the
  default and never as the genre allow-list — a genre the table misses
  but the catalog has (`aural`, `synthware`) still generates, logs
  `no BPM window for genre`, and lets the LM pick the tempo.
- **A poll must never 5xx** — the wizard polls every 3 s, so an
  ACE-Step transport blip, a 500, a malformed batch or an id the box
  does not know yet all answer `200 {status: "pending", degraded:
  true}`; only an auth/bad-request failure (a misconfiguration retrying
  cannot fix) becomes a 502. A take's `result_parse_error` is carried
  through, never raised. Keys are always present so the poll loop never
  feature-detects.
- **A finished take is Apollo's file, not ACE's (2026-11-23,
  `take_store.py`).** The first done-poll copies every take from ACE into
  `generations/takes/<ace basename>` (`APOLLO_TAKES_DIR`, gitignored and
  dockerignored), and the proxy, publish, critique and the edit's upload
  fallback all read that copy first — ACE is asked only when Apollo has
  none. Before this the take lived ONLY in ACE's tmp dir behind
  `/v1/audio`, a leftover of the era when Apollo ran on Windows and ACE on
  another box: ten finished, unpublished "Chapter" takes went silent the
  moment ACE was stopped, and critique could run neither with ACE stopped
  (503, no audio) nor safely with it running (the LLM read loads a model
  beside ACE). Three rules hold it together: the copy happens BEFORE the
  row turns `done`, so ACE's stop guard (`pending_results`) cannot pull the
  source mid-copy; a copy that fails or comes back EMPTY is never stored,
  because every reader prefers the store and a bad copy would shadow the
  real file forever; and the proxy validates the path (root check) BEFORE
  looking in the store. A missing copy degrades to the old ACE path and is
  repaired by `scripts/backfill_take_store.py` (idempotent, stdlib only,
  run on jarvis from the main checkout — it reads ACE's disk directly).
  Edit/repaint still needs ACE: it is GPU work on the source file.
- **`GET /api/generator/audio` is a streaming proxy, not a redirect** —
  the browser never talks to :8001 (auth + LAN isolation live here).
  `path` is the take's `file`, forwarded UNREWRITTEN to
  `AceStepClient.stream_audio` but not unexamined: an absolute decoded
  path must sit under `ACESTEP_AUDIO_ROOT` (same rule as publish — see
  the validator bullet below), and a value carrying a host, a drive or
  traversal is a 400. `Range` is forwarded and upstream's 206 +
  range headers are mirrored, so `<audio>` seeking works as it does on
  `FileResponse` without buffering a 35 MB WAV. Auth accepts a bearer
  header OR `?token=`, the same escape hatch as `stream_track`.
- **One validator decides what "a take's audio" is** (G2b):
  `validate_ace_audio_path` — the proxy and the publisher both call it,
  so flipping the accepted location is a constant, not a refactor. Three
  shapes, and every ABSOLUTE path any of them names is root-checked on
  EVERY route: a bare absolute path, the decoded inner path of
  `/v1/audio?path=<encoded>`, and everything **publish** resolves must
  all sit under `ACESTEP_AUDIO_ROOT` (default
  `/home/pablo/code/ACE-Step-1.5/.cache/acestep/tmp/api_audio`,
  comma-separated for several, read at CALL time). The endpoint shape
  named an ACE *endpoint*, so the proxy used to forward its inner path
  unchecked (hosts and traversal only) and let ACE's validator decide —
  which made the read-only route the soft way in and let the two call
  sites disagree about one value. ACE is still the far-side authority;
  Apollo just does not forward a location it would refuse to publish.
  **Only the status differs now: the proxy answers 400, publish/edit
  422.** Confirmed with the ACE session 2026-08-29: the encoding is
  `quote(p, safe="")`, so slashes arrive as `%2F` and there are **no
  literal `/` in the query param** — decode once, then prefix-match.
  Decoding uses `unquote`, never `parse_qs`, which would turn a `+` in a
  filename into a space. A **relative** path is the one shape the root
  check cannot reach — ACE resolves it against a root only ACE knows, so
  there is no absolute path to prefix-match and guessing one would mean
  inventing the far side's layout; it still streams and can still never
  publish.
- **`POST /api/generator/publish` (G2b) runs the CLI's ingest, not a
  copy.** It downloads the take through `stream_audio` and calls
  `main.ingest_track` — the same function `python main.py --ingest`
  runs — with `main` imported **inside the handler** (~2.61 s, ~1800
  modules: unacceptable at module scope per the G1 rule, fine as a
  one-off for a rare human action, and the only way not to fork the
  catalog's id/filename conventions). Body carries the take's
  DECODED path + metas from the PAGE (`extra="forbid"`): ACE's job
  records expire but its result files never do, so the backend never
  re-queries an old task and there is no `task_id` in the contract.
  `lyrics` is TEXT (the sidecar's semantics), bridged to the ingest's
  file-taking `--lyrics` through one temp file. **Ingest refusals pass
  through as 422 with the message verbatim** — "bpm 90 is outside the
  'techno' window 120-160 BPM" is what the user has to act on, and
  paraphrasing it would fork the wording from the CLI; `main.IngestRefused`
  (a `SystemExit` subclass carrying `.message`) is what makes that
  possible without changing the CLI's behaviour. There is **no 409**:
  publishing touches the disk, not the GPU, so the VRAM protocol has
  nothing to protect here.
- **`POST /api/generator/edit` (G3) is GPU work, so it keeps the 409.**
  Repaint / cover / complete on an existing take: it re-releases through
  `release_task` with `task_type` set and `src_audio_path` pointing at
  the SOURCE take's decoded path — validated by the same
  `validate_ace_audio_path(resolve_file=True)` publish uses, because
  that value is handed to ACE as a filesystem location. Full `/tasks`
  ladder (503 → **409 VRAM** → 422 → 429 → 502); publish's "no 409"
  exemption does NOT apply — an edit loads the model exactly like a
  fresh generation. It answers `{task_id, queue_position, eta_seconds}`
  and is polled by the SAME `GET /tasks/{id}`: an edit *is* an ordinary
  task, and what makes it an edit is its source, which only the page
  remembers (no `task_id` in the contract, per the persistence rule).
  **Wrong-mode parameters are a 422, never ignored** — a
  `repainting_start` sent with `mode: "cover"` means the caller believes
  something untrue, and the only other evidence would be three minutes
  of wrong music. `repainting_*` are SECONDS with `-1` = "to the end",
  and repaint always ships `chunk_mask_mode: "explicit"` (without it the
  range is a hint, not a mask); cover pins `audio_cover_strength` to
  0.2 when unset, the same "don't let the model invent it" rule as `bpm`.
- **The edit's TMPDIR degradation: one 400 means "upload it instead".**
  ACE validates `src_audio_path` against its own process `gettempdir()`,
  which a foreign `TMPDIR` in its launch env moves — so the box can 400
  the very paths it handed out. On a 400 matching
  `ABSOLUTE_PATH_REFUSAL_MARKERS` (a whitespace-normalised marker SET,
  not an equality: the sentence is ACE's to reword and a fatal error
  costs the operator the edit) the handler downloads the take through
  `stream_audio` and re-releases it as `multipart/form-data` with the
  spec's `src_audio` field, same response shape, degradation logged.
  **Every other 400 stays a 502** — a mistyped `task_type` must not be
  answered by uploading 35 MB and failing identically. That is the only
  reason `acestep_client.release_task` grew a `files=` argument (JSON
  stays the default, so no existing caller changed shape); form values
  are flattened by `_form_value` — bools lower-case, `None` empty,
  structured values as JSON.
- **`POST /api/generator/critique` (G4): the bench scores, the LLM only
  reads.** An LLM cannot hear, so the number comes from
  `agent.generative.bench.bench_wav` — the same merge gate the generative
  engine is judged by — imported **inside the handler** (the librosa
  family, publish's rule) after the take is downloaded through
  `stream_audio`. The two layers fail independently and neither is an
  error: a genre with no committed references answers **200 with
  `passed: null` + the bench's own `note`** (every `BenchInputError`
  lands there — this endpoint is advisory by construction, and a 5xx
  would read as something the operator must fix before publishing), and
  any LLM trouble answers `critique: null`. **Scoring never gates
  publishing** — the panel's own label says so. `genre_folder` is mapped
  to a bench GENRE key (`_reference_genre`: `deep house`→`deep`,
  `lofi - ambient`→`lofi` via the folder's leading text, unknown folders
  pass through so the bench's message names them); it is deliberately
  NOT run through `_resolve_genre`, since nothing is written and the
  bench's refusal is the better sentence. The reported `bands` are the
  **effective** ones — the reference range widened by the bench's own
  margins (2.5× centroid, ±8 dB/oct tilt) — because that is the band
  that decides `passed`, and a chip contradicting the verdict beside it
  is worse than a wide band; the raw range rides along as
  `reference_min`/`reference_max`. `APOLLO_BENCH_REFERENCES` overrides
  the references file (read at CALL time; it is also how the tests inject
  bands measured around a synthetic take). **No 409**: the bench runs on
  the CPU and parks no VRAM, so the score is always given. **The LLM
  read is NOT free while ACE holds the GPU, and is skipped rather than
  refused** (`_llm_read_blocked_by_ace`, 2026-11-21). It used to be
  argued harmless as "one short completion" — wrong for a local
  provider: a REQUEST alone makes LM Studio JIT-load the main model, and
  `CRITIQUE_TIMEOUT_SEC` abandons the answer, not the load. On prod a
  critique with ACE resident timed out at 15 s, left `gemma-4-e4b`
  (4.7 GB) beside ACE's ~11 GB, and the next `POST /tasks` got the
  controller's 409 "The main LLM still holds the GPU". So for a LOCAL
  provider (`llm_failover.LOCAL_PROVIDERS`) the read is asked only when
  `ace_control.controller()` answers `stopped`/`failed`; any other
  state, a controller error or no answer within
  `CRITIQUE_ACE_CHECK_TIMEOUT_SEC` (5 s — unknown is never idle), and an
  install with NO controller configured (ACE just served the download,
  and nothing can say it is idle) all answer **200, bench intact,
  `critique: null` + a `note` saying why**. Remote providers (Anthropic,
  Azure, LiteLLM) and `mock` skip the check — no controller call (LiteLLM
  because nothing behind it can JIT-load; on jarvis it fails while ACE runs
  instead, and the read is then `null`, not failed over — see "Local LLM →
  Azure failover"). It is
  checked after the bench, so a verdict-less take never asks. It does
  NOT fail over to Azure: that would be a paid call per Score click. A
  check-then-ask window remains (ACE starting in the ≤15 s after a
  `stopped` answer); the gate is deliberately not held for the read, and
  the controller's admission check still refuses a generation while the
  main LLM is resident (the 409 above). When the read
  does run it is ONE completion under `CRITIQUE_TIMEOUT_SEC` (15 s,
  `asyncio.wait_for` over the SDK's own timeout — a thread that outlives
  it is abandoned), never retried. Provider detection is
  `brief_parser.detect_provider()` (one definition, read at CALL time,
  `AGENT_PROVIDER=mock` short-circuits before any SDK import); the model
  is `GENERATIVE_MODEL` > `AGENT_MODEL` > provider default, the #123
  precedent — the critic is generative-lane work and must be free to run
  off a different model from the tool-calling live DJ. The client is NOT
  `brief_parser`'s: that one carries a 45 s bound and `BRIEF_MODEL`.
- **The generations library (G6) is written by HOOKS, never by the
  page.** Two tables (`generations` + `generation_takes`, `db.init_db`,
  the playlists precedent) whose primary key IS ACE's `task_id` — there
  is no second identity to keep in sync. The existing endpoints record
  as they succeed, with **zero contract change**: `/tasks` inserts
  `pending` with the ACTUAL outgoing payload as `request_json`
  (server-pinned `bpm`/`audio_format` included, plus the `genre_folder`
  ACE never sees); the first done-poll upserts the takes; `/publish`
  marks one take `published` + `published_track_id`; `/edit` opens its
  own row, whose `task_type` + `src_audio_path` ARE the lineage. **A
  store failure logs and returns — it can never break the endpoint it
  hangs off** (`_store`), the 3-second poll least of all: a SQLite
  hiccup is even less of a reason to 5xx than an ACE blip. The upsert is
  idempotent and deliberately does NOT touch `state` /
  `published_track_id`: a re-poll must not resurrect a discarded take.
  Publish still carries no `task_id`, so the take is found by the one
  value both sides hold — the DECODED path, resolved through the SAME
  `validate_ace_audio_path` the publisher uses, so the two strings are
  equal by construction; an unmatched path is a log line, not a refusal.
  **Every mutation is user-scoped in the SQL itself**, not in the
  caller: task ids come from the browser, so `WHERE user_id = ?` is what
  stops one user's poll from rewriting another's row (and "unknown to
  the store" stays a normal poll — tasks predating G6 still work).
  The three read/repair routes: `GET /api/generator/generations` (a bare
  array like `/api/playlists`, newest first, `limit` 1–100 default 20,
  takes POLL-SHAPED plus `decoded_path`/`state`/`published_track_id`);
  `PATCH .../takes/{idx}` with `{state: "discarded"|"fresh"}` — a
  `Literal`, so asking for `published` is a 422, because published is
  earned by publishing and a track id no catalog entry backs is worse
  than a refusal (patching an already-published take is allowed and
  KEEPS its `published_track_id`: the catalog entry is a fact about the
  past, not a state the feed owns); and `POST .../refresh`, the resume
  lane for a tab that died mid-flight. **`stale` and `degraded` are
  different answers and must never be conflated** — ACE *answering*
  without the task means its 24 h record window closed, which is
  terminal (`stale`), while ACE not answering says nothing about the job
  (stays `pending`, `degraded: true`, the poll's own word). Note this
  inverts the poll endpoint's rule for the same input: an id ACE has not
  registered YET must not tear the wizard's card down, but a refresh is
  asked about a generation old enough to have been abandoned. A
  terminal generation answers **409** naming its status: `done`,
  `failed` and `stale` all have nothing left to poll for.
- **Publishing while `--build-catalog` is running is a human-scheduling
  problem, not a lock** (same class as the VRAM rule). The builder is
  serial, takes ~1.25 min/track, and writes `tracks.json` **only at the
  very end** — so a publish that lands mid-build is silently discarded
  when the builder overwrites the file. The backend deliberately does
  NOT introspect Docker to detect it: that check would be unreliable,
  untestable and one more thing to keep true. What the ingest path does
  give for free is that it re-reads `tracks.json` inside the same call
  that appends to it and backs it up first (`tracks.json.<stamp>.bak`),
  so the loser of a race loses one entry and the backup is the way back.
  Rule: don't publish while a catalog build is in flight — check with
  `docker ps | grep apollo-build` first.
- **Live WS roles**: `/live/stream` = PRIMARY (drives playback, sends
  `playback_pos` every ~250 ms and `track_ended`); `/live/viewer` =
  read-only follower (OBS). Viewers never send. A wrongly-primary OBS
  page tears the session down on disconnect (v3.6.2 fix).
- **The reasoning feed (2026-09-20) — `lib/reasoning.ts` +
  `ReasoningFeed`.** The DJ's `text_delta` / `tool_call` / `tool_result`
  were ALWAYS on both live sockets (`run_agent_streaming` emits through the
  live emitter, which fans out to viewers) and `useLiveSession` dropped
  them at `default: break`. They now fold — pure reducer, tested without a
  socket — into `live.reasoning` + `live.thinking`, together with the
  engine's verdicts that were computed and never said: the transition
  style in `approaching_crossfade.phase_lock` (announced once per next
  track), `critic_warning`, and the new `decision` event. The vocabulary
  turns arguments into sentences (`pick_next_track(bpm_min, bpm_max,
  key)` → "Searching the catalog … 74–82 BPM · key 9A"); `emit_chat` is
  hidden because it is already the chat feed. A streamed thought stays
  `open` until the turn's `live_message`, which CLOSES it instead of
  repeating it; a `live_message` with no stream before it — the OBS
  replay case — IS the thought. The panel is the booth's; the overlay is
  bottom-right in Audience + Immersive so the OBS Browser Source, and so
  the YouTube stream, carries the WHY. `live_runtime` replays the last 12
  reasoning events (never `text_delta`) after the state snapshot, so a
  reconnecting OBS tab does not come back to a blank panel. Do not add a
  second feed for a new kind of reason: add a `case` to the reducer.
- **Server-side stall watchdog** (v3.6.3, `app.py` + engine
  `check_stall`): the browser engine is ping-driven, so a frozen tab
  wedges the set; the watchdog synthesises the missing `track_ended`.
- **Endless safety top-up** (v3.9.4): `_try_endless_extend_inflight`
  runs from every `playback_pos` ping, not just past the crossfade
  point. The watchdog can only RAMP into a deck the browser already
  pre-loaded, so a track playing with `remaining_after == 0` can only
  ever be hard-cut. It self-gates (endless on + empty queue + grace
  elapsed) and a healthy agent holds `remaining >= 1`, so it engages
  only when the agent has stopped extending. Appending two tracks at
  end-of-track does NOT substitute: that gate only runs at zero, and
  the cursor advance puts the queue straight back to zero.
- **`[engine track_ended]` diagnostic** (v3.9.3): every `track_ended`
  logs the reported position vs `duration_sec` plus a `src=` label
  (`client` = browser message, `endgame` = last-2-s safeguard, `stall`
  = watchdog). A `src=client` line marked `PREMATURE` is the signature
  of a skip-on-load-failure. Before this the WS handler logged nothing,
  so a browser-side skip and a track finishing were identical in the
  backend log; don't reach for `[beatmatch]` or `[live_dj]` timestamps
  to reconstruct on-air time — the first is emitted at plan time (late
  whenever the endless queue is dry) and the second is gated by LLM
  latency, so both drift by a minute or more.

## Schema migrations and the SQLite connection (2026-09-10)

`db.init_db()` used to BE the schema: `CREATE TABLE IF NOT EXISTS`
throughout, re-run on every boot, plus one guarded `ALTER TABLE`. That
expresses exactly one change — "add a thing that was not there" — and
nothing else. `db.KEYCLOAK_PASSWORD_SENTINEL` exists ONLY because
`users.hashed_password NOT NULL` could not be relaxed without a
mechanism; read its comment before adding a second sentinel.

- **The version counter is `PRAGMA user_version`, not a table.** A
  `schema_migrations` table would itself need a migration to exist. The
  pragma is 4 bytes in the database header: it cannot be half-written
  and reading it needs no schema at all. Prod was at 0 and is at 1 after
  the baseline.
- **`m0001_baseline.py` is the old `init_db` body, byte for byte** —
  including the odd four-extra-spaces indentation on the SQL literals.
  SQLite stores a `CREATE` statement's TEXT in `sqlite_master.sql`, so
  re-indenting the string changes what a NEW database records and a
  schema diff against an existing one lights up for no reason.
  `tests/web/test_db_migrations.py` compares those strings against a
  frozen copy of the pre-runner `init_db` and fails on one space. Do not
  let a formatter near that file.
- **Adding a migration is one file**: `mNNNN_name.py` exporting
  `VERSION`, `NAME`, `up(c)`. Discovery is a directory scan, and
  `load_migrations()` refuses to run unless the versions are unique,
  contiguous from 1, and match the filename — the guard against two
  branches both shipping an `m0007`. It runs on every boot, so a bad
  merge fails at startup instead of halfway through a migration.
- **`up()` runs inside the runner's transaction.** No `BEGIN`, no
  `COMMIT`, no `VACUUM`, and no PRAGMA that SQLite ignores mid-
  transaction (`foreign_keys`, `journal_mode`). The whole run is one
  `BEGIN IMMEDIATE`, so two backends booting at once cannot both
  migrate, and a raise anywhere leaves the DDL *and* the counter
  untouched.
- **There is no `down()`, by decision.** The rollback is the file:
  `migrations._backup` writes `apollo.db.<stamp>.bak` before touching
  anything, same convention as `main.py._catalog_backup_path`. It uses
  SQLite's backup API, not `cp` — under WAL the committed truth is split
  across `apollo.db` and `apollo.db-wal`, so copying the first alone can
  hand you a database missing its latest commits.
- **`migrations.rebuild_table` is the 12-step rebuild** (create new,
  copy, drop, rename) — the only way to relax a constraint. Nothing
  calls it yet; that is the point, since the sentinel above is what
  happens when there is nowhere for such a change to live. DROP comes
  before RENAME: since SQLite 3.25 a rename rewrites references to the
  table in triggers and views.
- **`db._conn()` sets `journal_mode=WAL` and `busy_timeout=3000`**, in
  that order — flipping the journal mode needs the write lock, so the
  timeout has to be in place first. WAL is a PERSISTENT property of the
  file: the first open converts `apollo.db` for good and it stays
  converted even if this code is reverted. The `-wal`/`-shm` siblings
  are gitignored and dockerignored.
- **The one thing to check the first time the compose stack comes up.**
  `apollo.db` lives under the `./:/app` bind mount, and WAL needs a
  shared-memory file (`apollo.db-shm`) that it mmaps. Every native Linux
  filesystem supports that; a Docker Desktop mount backed by
  virtiofs/9p over a Windows host historically has not, and the failure
  is asymmetric — converting the file on the host succeeds, and the
  CONTAINER is then the one that cannot open it ("disk I/O error" /
  "unable to open database file") because the conversion travelled with
  the file. Bringing the stack up and hitting `/api/auth/login` is the
  only proof; CI builds on the host layout and never starts compose, so
  it cannot catch this — the same blind spot that shipped the two
  frontend-container bugs on 2026-09-02. If it does bite, the fix is
  `PRAGMA journal_mode=DELETE` once on the host, not a code revert.

- **`foreign_keys` stays OFF, deliberately.** Six tables declare an FK
  and none has ever been enforced; `db.delete_playlist` deletes its
  children by hand *because* cascade does nothing. Turning it on is a
  behaviour change, not a hardening — its own PR, with `PRAGMA
  foreign_key_check` run against prod first (it comes back clean today).

## Tracing (`packages/py-obs`, stage 2 — 2026-11-23)

- **`import deus_obs` in `app.py` is inside a `try`, and the guard must
  stay.** The `obs` dependency group is deliberately NOT in
  `default-groups`, so CI (`uv sync --all-extras --group web --group
  dev --group youtube`) and every plain `uv sync` run the backend with
  the package absent. That is what makes "the backend runs untraced" a
  state exercised on every CI run instead of one nobody tries — and it
  means an unguarded import would break the app for everyone who has
  not opted in. To opt in: `uv sync --group obs`.
- **Startup prints exactly one line, and prints it rather than logging
  it.** Uvicorn's log config forwards nothing from `backend.app`, so an
  `INFO` record here goes nowhere and an operator cannot tell that the
  endpoint they put in `.env` never reached the process. `_start_tracing`
  is silent in exactly one case — package absent AND no endpoint
  configured, i.e. CI — because a line about a package that is not there
  would be noise on thousands of test runs. It is NOT silent when an
  endpoint is set and the package is missing: that is the
  configured-but-not-effective failure, and it presents as a trace store
  that simply stays empty.
- **`shutdown()` after the `yield` is not decoration.** The batch
  exporter ships on a five-second schedule, so without it the spans of
  the last seconds — the end of a live session, the error that stopped
  it — are still buffered when the process goes away. Nothing else ran
  after the `yield` before this.
- **Every call site imports `agent/tracing.py`, never `deus_obs`.** That
  module holds the one guarded import, so `generator.py` & co. cannot break
  a backend without the `obs` group. It lives in `agent/` because
  `live_dj.py` needs it and `agent/` must not import `web/`.
- **Metadata only, whatever `OBS_CAPTURE` says.** Model, provider, token
  counts, sizes, outcomes, the NAMES of a tool's arguments — never a
  prompt, a completion, an argument value or a tool result. The live DJ's
  prompts carry viewers' chat, `context_variables` carries API keys, and
  the store is shared. `tests/web/test_tracing_spans.py` plants a fake key
  and a prompt marker and asserts neither reaches any span attribute.
  Content capture behind the capture level is its own change.
- **FastAPI's native telemetry is OFF (`app._FASTAPI_TELEMETRY`), and must
  stay off until two things exist.** FastAPI 0.163 traces itself the moment
  a global provider exists, which `install()` creates: a request span plus
  dependency/endpoint/serialization spans for every call — the wizard's
  3 s poll alone is a root trace every 3 s per tab — and its `url.query`
  redaction knows only cloud-signature parameters, so the `?token=<JWT>`
  that the audio proxy and cover routes take would be stored verbatim. Found
  when a test for "a poll emits nothing" came back with 12 spans. Turning
  request spans on needs a `telemetry["exclude"]` for the polls AND a scrub
  of `url.query` first.
- **The span tree.** `agent.<lane>` (AGENT: `genre_guard`, `planner`,
  `critic`, `editor`, `validator`) wraps one phase's run, opened at the
  CALL site by `pipeline._agent_span` — not inside `run_agent_streaming`,
  whose signature a dozen tests fake. Under it, one `llm.stream` (LLM) per
  turn and one TOOL span per tool call (`_run_tool_traced`, which flags
  the `"Tool error: …"` strings `_run_tool` returns instead of raising).
  The live set is `live_dj.turn` (event TYPES and an input COUNT, never the
  text) over the same `run_agent_streaming` — one trace per turn, not one
  per set. `llm.brief_parser`, `llm.critique` and
  `llm.cover_art_direction` are one span per ATTEMPT, so a failover reads
  as a failed local span followed by an Azure one; `llm.stream` reads its
  model and provider AFTER the stream opens, because `acall` may have
  flipped it to Azure.
- **Streaming token counts are often absent, and that is not a bug.** The
  OpenAI-compatible stream only carries `usage` with
  `stream_options.include_usage`, which the runner does not send (changing
  the request shape of the live DJ is not this change's call). Anthropic's
  final message and every non-streaming call do carry it.
- **The generator lane**: `generator.release` / `.edit` (with
  `ace.release_task` under them, `http.status_code` on a 409/429/502),
  `generator.publish`, `generator.critique` (`apollo.critique.read` says
  `given` / `none` / `skipped_ace_gpu` — the last is the 2026-11-21 gate
  doing its job, not a failure), `generator.takes_done` over one
  `generator.take_copy` per take, and `covers.render` (the Azure image
  call, the one that costs money). Long handlers use `@tracing.traced`
  UNDER `@router.*` plus `tracing.annotate()`, so their bodies are not
  re-indented; `functools.wraps` keeps the signature FastAPI builds the
  route from (asserted in `tests/test_tracing.py`).
- **Polls are never spanned, on purpose** — `GET /tasks/{id}` and
  `query_result` run every 3 s per open wizard and each would be a root
  trace. Only the done-poll's real work (`takes_done`, `take_copy`) is,
  and a re-poll that finds the copy in place emits nothing.
- Errors the code handles instead of raising (a brief that parses to
  all-null, a take copy that fails, a live turn that errored) are flagged
  with `tracing.mark_error`, or they would read green in Phoenix.
- Verified 2026-11-23 against a throwaway Phoenix 21.3 (auth off), both
  from the host venv and from inside the rebuilt backend image, through the
  real lifespan bootstrap and OTLP exporter: the expected 12-span tree in
  its own project, nothing from the pending poll, no key or JWT in any
  span. Against the SHARED Phoenix (auth on), the same run from the host
  and from a throwaway compose project (`-p apollo-pr234-verify`, prod
  untouched) proved the header path: compose passes
  `OTEL_EXPORTER_OTLP_HEADERS` through from `env_file` unquoted and NOT
  blanked, the exporter sends it (Phoenix identifies the user), no header
  is `401` plus the startup warning, and every refusal is printed. With a
  system key both runs landed the full 12-span tree in their own projects;
  reading them back, the 30 stored attribute keys were all metadata and no
  planted key, JWT, prompt or tool-result text appeared. Test projects are
  deletable afterwards (`DELETE /v1/projects/<name>` → 204).
- Config, precedence and the container gotcha: `packages/py-obs/README.md`.

## Strudel in the app (§11 S3)

- **Strudel is NOT bundled, and that is load-bearing.** Its dist resolves its
  own AudioWorklet asset with
  `new URL("assets/clockworker-<hash>.js", import.meta.url)` — relative to the
  MODULE's URL — so the bundle and its `assets/` folder have to be neighbours
  on the server. Bundled, `import.meta.url` becomes a hashed chunk path, the
  asset 404s, and every AudioWorkletNode construction then throws
  *"AudioWorklet does not have a valid AudioWorkletGlobalScope"* — once per
  event, forever, while superdough cheerfully logs `[superdough] ready`.
  `app/vendor/strudel/[...path]/route.ts` serves the dist from node_modules
  under a stable prefix (the same mapping `serve.mjs` does), and
  `lib/strudel.ts` loads it from that URL through a `new Function` import no
  bundler can see. An eslint `no-restricted-imports` rule makes a static
  `@strudel/*` import an error, so a bundled second copy cannot creep back.
- **An alias is NOT enough, and looked like it was.** The first attempt used a
  Turbopack `resolveAlias` to force one `Pattern` class. The identity assertion
  went green in a real browser against a production build — and the page was
  silent. Structural checks pass while audio fails; **the only honest check is
  playing something and reading the console.**
- **Sample sources must be registered before anything plays.** `initStrudel`
  boots the engine but registers no sounds, so `.bank("RolandTR909")` resolves
  to nothing and every event logs `sound RolandTR909_bd not found!` while the
  transport runs happily. `lib/strudel.ts`'s `boot()` registers sources first,
  the way the playground does; a source that fails is reported, not thrown.
- **`pkill -f "next start"` does not kill a Next server.** It renames itself to
  `next-server (v16.2.4)`, so the pattern never matches, the port stays taken,
  every "restart" silently fails to bind, and you keep measuring a build from
  an hour ago. This cost a wrong conclusion (that `next start` does not serve
  `public/` — it does). Kill by port or by `next-server`, and check the PID's
  start time before trusting a measurement. Related: never combine the kill and
  the relaunch in one shell command — the pattern then matches the command's
  own argv and it kills itself.
- **A non-secure origin has no AudioWorklet at all**, and this is the one that
  will keep biting. `AudioContext.audioWorklet` is `undefined` outside a secure
  context, so superdough's registration dies with `Cannot read properties of
  undefined (reading 'addModule')` and every worklet-backed sound — supersaw,
  the effects chain — throws once per event. **Samples still load and play**,
  which is exactly what makes it read as a Strudel bug instead of a URL
  problem. Measured 2026-08-31: `127.0.0.1:4011` → `isSecureContext: true`,
  AudioWorklet defined; `100.68.5.104:4011` → `false`, undefined.
  Secure contexts are HTTPS plus the `localhost`/`127.0.0.1` exception, so it
  works on the box and fails over the tailnet by IP. `boot()` returns
  `secureContext` and the page must say so rather than swallow it.
  **This applies to the `:4031` playground too** — served by IP over plain
  HTTP, its supersaw and pads (#145) have never been able to sound over the
  tailnet. Tailscale HTTPS certs are not enabled on this tailnet
  (`CertDomains: None`), so `tailscale serve` cannot fix it until they are.
- **`initStrudel` does not await the worklets — `initAudio` does.** It only
  arms `initAudioOnFirstClick`, so evaluating straight afterwards races the
  registration and every event in the meantime logs "AudioWorkletNode cannot be
  created". Intermittent by nature (it depends on whether evaluate beats
  addModule), which is exactly why it first read as a flake. `boot()` awaits
  `initAudio()` and reports `workletError`. This is a DIFFERENT failure from
  the non-secure-origin one above and they must not be conflated: one is a
  race that a secure context still suffers, the other is the browser
  withholding the API entirely.

## The algorave route (§11 S4)

- **There are TWO algorave surfaces on purpose** (§11 S9): this route, and the
  `:4031` playground, which stays as the rehearsal room. They share `pen.js`
  and `palette.json`, so turn-taking and the sound vocabulary cannot diverge —
  but each page's own wiring can, and a fix here is not a fix there. What this
  route still lacks: persistence across a reload, `summarizeHumanEdit`, and
  genre/key selection. See `scripts/CLAUDE.md`.

- **`/live` and `/algorave` render the SAME mode switcher** —
  `components/ember/ModeSwitcher` — with the same hash sync. This is seam 3 of
  §11.3, and the extraction happened in the same PR that created the second
  consumer so the duplication never existed. If a third performance surface
  appears, it uses this too; do not copy the markup.
- **`cabin` is not renamed.** It is what the code has always called the Booth,
  and every URL hash, bookmark and OBS Browser Source carries it. The label is
  "Booth"; the id is `cabin`, and a tidier identifier is not worth breaking
  those for.
- **`Shell` takes an optional `hideNav`.** `/live` hides the nav by route
  because it is always broadcasting; `/algorave` hides it only in immersive
  mode, which the route alone cannot know.
- **A rave run gets an id from day one** (`lib/algorave-run.ts`, seam 5),
  minted in the browser and carried in `?run=`. Nothing server-side consumes
  it yet — the point is that the surface already addresses itself by id, so
  S5's mind calls and any later server session adopt it without changing how
  the page is reached, and the fusion of §11.1 stays a composition rather than
  a data migration. It is minted **in the click handler, not an effect**:
  that avoids a hydration mismatch, avoids `set-state-in-effect`, and adds no
  second consumer of `useSearchParams` — the hook whose prerender bailout was
  S1. `crypto.randomUUID` is unavailable outside a secure context, so it
  degrades to a readable random string rather than throwing.
- The buffer is a plain `<textarea>` on purpose: no editor library gets to own
  Ctrl/Cmd+Enter before S5 decides what the pen needs.

## The mind, from the app (§11 S5)

- **The browser never calls the mind directly, and it cannot.** The page must
  be a secure context or Strudel gets no AudioWorklet (S3), and an HTTPS page
  cannot `fetch` the plain-HTTP mind on :4032 — mixed content, blocked
  outright. `app/api/algorave/mind/route.ts` proxies it server-side, where no
  such rule applies.
- **That deletes the CORS problem rather than managing it.**
  `algorave_playground.py` compares origins byte-exact (`SPIKE_ORIGINS` plus
  `--allow-origin`), so every new surface used to mean another flag on a
  process someone must remember to restart — §11.5 risk 2. No browser origin
  reaches the mind now, so there is nothing to keep in sync. **The plan's task
  to widen `--allow-origin` is obsolete, not skipped.**
- **Managed Mind:** `lib/mind.ts` remains the browser inference seam. Its
  same-origin route forwards the user's bearer token to `/api/mind/infer` on
  Apollo's backend, which calls the authenticated host supervisor. The fixed
  host service binds loopback:4032; `ALGORAVE_MIND_URL` is no longer used.
  See `deploy/acestep/MIND.md` for installation and concurrency protections.
- **The Mind thinks with the MAIN LLM; it owns no model (2026-09-19).**
  `main_llm.py` (`/api/main-llm`, `MainLlmPanel.tsx`) is the ONE place the
  LM Studio model is chosen, loaded and unloaded, and `persisted_model()` /
  `current_model()` is how every caller names it: `brief_parser`,
  `pipeline`, the critic in `generator.py` and `mind_control.infer`, which
  pins `payload["model"]` to it. The host `mind_supervisor` keeps only
  service start/stop and inference, and forwards a request only when
  `lms ps` shows that model resident; the playground runs `--any-model`.
  It was two panels — "Session intelligence" over LM Studio's REST API and
  "Mind" loading its own copy under the alias `apollo-mind` via `lms` — for
  one physical model, i.e. two settings files, two Load buttons and, when
  both were pressed, two copies in VRAM on the GPU ACE shares. Do not
  reintroduce a per-consumer model selector: a second name is a second
  JIT load. `GENERATIVE_MODEL` and `BRIEF_MODEL` stay as explicit env
  overrides ABOVE the Settings choice; `SESSION_MODEL` is gone. The
  `.tmp/session-model-settings.json` of #207 is still read until the
  first save writes `.tmp/main-llm-settings.json`. ACE is the other GPU
  resident and keeps its own panel: it is not an LLM.
  **A load EVICTS what is resident first** (`_unload_resident`, shared with
  the unload action): LM Studio's own load does not, so "load B" with A
  resident was two copies in VRAM — through the very panel built to stop
  that. The eviction is gated on the Mind exactly like an unload. And the
  host's `_uncertain` (a Mind transport that timed out after dispatch) is
  cleared by ONE thing: a successful `stop` of the unit, which kills the
  process that could still have been working. Stop is therefore never
  refused for being uncertain — only for `busy` — or an unresolved
  transport would wedge the main LLM's unload, and with it ACE, until a
  controller restart on the GPU host.
  **`persisted_model()` answers only while `main_llm.managed()`** (an LM
  Studio endpoint under `AGENT_PROVIDER=ollama|lmstudio`): the saved key
  names an LM Studio model and the file outlives a provider switch, so
  without that gate the planner, the brief parser and the critic would
  send `google/gemma-4-e4b` to Anthropic. `managed()` is also what the
  Mind's `infer` checks (503 naming the fix) — a Claude name can never be
  resident on the GPU host, and 409 "load it from Settings" forever is
  the wrong sentence. **The unload guard is exact, not a race**:
  `mind_control.infer` registers `_inflight` UNDER `ace_control.gate()`
  and answers outside it (holding the lock for a 20 s answer would hold
  up live-set registration and ACE), while the unload holds the gate for
  its whole run — so an ask cannot slip in between the check and the LM
  Studio call. The host's `busy` stays as the second half, for answers
  this process did not dispatch. `GET /api/mind` answers 200 with
  `configured: false` when there is no host controller — a normal
  install, not a failure — so the panel can tell that apart from a
  configured host that did not answer (a 503, "Mind status unavailable").
  "Configured" is `ace_control.configured()` (the URL), one rule for both
  controllers; a URL with a short token is a loud 503, never "unmanaged".
- **The mind's statuses mean different things and must not be flattened**: 400
  the page sent something malformed, 502 it could not produce valid Strudel
  (ask again), 503 the validator is not installed (`npm install`, not a retry),
  504 no answer in time. `MindError.worthRetrying` is that distinction, and the
  UI wording follows it.
- **The tie rule (#148) lives in `autoApplyDecision`** — pure, exported, and
  tested including the whitespace case. A proposal may only be applied WITHOUT
  ASKING when the buffer is byte-identical to what the mind was shown; if the
  human typed meanwhile their edit stands and the proposal drops to a manual
  diff. S5 computes and shows it; S6 hands it to the scheduler. The manual
  Apply button is never gated by it.
- The ~20 s wait is a designed state, not a spinner: it names the intent it is
  answering and counts. Measured 5.6 s on a warm e4b with a short buffer, so
  treat 20 s as the p50 to pace for, not a constant.

## Turn-taking: the pen, phrases and B2B (§11 S6)

- **The pen module has ONE copy, and it is the spike's.**
  `scripts/algorave-spike/patterns/pen.js` is imported by the spike's page, the
  spike's tests AND this app, through `@algorave/pen`. Making that work needed
  three aligned pieces: a `paths` entry in `tsconfig.json`, `turbopack.root`
  widened to the repo in `next.config.ts` (Turbopack's default root is
  `web/frontend`, which would refuse the import), and a matching alias in
  `vitest.config.ts`. Change one, change all three.
- **Do not reimplement anything the pen already exports.** S5 shipped its own
  line diff, its own request builder and its own tie rule before the module was
  shared — all three already existed there, better documented. That is the
  duplication seam 2 exists to prevent, and it happened anyway because the app
  code came first. `diffLines`, `mindRequest`, `autoApplyDecision` and
  `pushReason` are re-exported from `lib/mind.ts`; reach for those.
- **`decide` is modulo arithmetic on the absolute bar, deliberately.** A
  boundary missed because a call was in flight is SKIPPED, never queued — with
  subtraction it would stay due forever and fire the instant the previous
  answer landed. Verified live: phrase 2, and the log reads
  `bar 2 · asking the mind` then `bar 4/6/8 · boundary SKIPPED ·
  request-in-flight`.
- **The scheduler's log must report the bar the boundary fired at.** `ask` runs
  from an interval, so reading `barsNow` out of its closure logged the bar the
  closure was born on — an off-by-a-few that made the log untrustworthy, which
  defeats the point of showing the WHY at all. It reads `barsRef` now.
- **`TurnStrip` takes plain numbers and strings and imports nothing from the
  algorave** (seam 4). A crossfade IS a phrase boundary, so the same strip is
  meant to sit over the DJ lane's decks unchanged; a test mounts it with a
  deck-shaped prop set to keep that true before the DJ lane exists.
- Layout follows the original playground: **editor left, proposal right**,
  controls in a rail. Reading a diff means reading it against the code it
  changes, and stacked panes make that a scroll.

## The palette browser (§11 S7)

- **The registry is read, never copied.** `/api/algorave/palette` reads
  `scripts/algorave-spike/palette.json` from disk at request time, so adding a
  sound shows up without a rebuild and without a frontend change. That file is
  the one vocabulary the validator, `strudel_mind` and the pages share (§10);
  a second list in TS is exactly the drift the root CLAUDE.md warns about.
- **The browser exists to make the bank rule VISIBLE**, not merely enforced.
  Drums are offered only on a bank that actually carries them — the
  (sound, bank) matrix is data, and a pair outside it plays SILENCE live, which
  is the worst kind of wrong because it looks like it worked. Synths and
  sampled instruments are written with no bank at all, and `insertionFor` does
  not accept one for them, so the UI has no path to that mistake.
- **`insertIntoBuffer` is about the comma.** The last element of a `stack(...)`
  carries no trailing comma, so appending before the closing paren without
  moving it yields `a\nb)` — a syntax error that surfaces only on evaluate,
  which mid-set means the pattern stops. Every sound in the registry is
  inserted and parsed in a test for that reason.
- **Audition is off while a set is running.** `evaluate` replaces the running
  pattern, so a preview would take the room with it. The browser says so rather
  than offering a button that would cost a performance.
- **Known registry wart: `fx` is a drum no bank carries.** It is therefore in
  the mind's palette and unusable by it — the validator rejects whichever bank
  is tried. Pinned by a test so a NEW orphan fails; removing it is a registry
  decision, not a frontend one. The browser already renders it permanently
  disabled with "<bank> does not carry fx".

## Live validation — the same gate, applied to the human

- **The editor runs `validate.mjs`, not a checker of its own.** That process is
  what decides whether the MIND's output may play; running it against what the
  human types means both players are judged by one rule, and a disagreement
  between the editor and what the mind is allowed to write becomes impossible
  rather than merely unlikely. It answers in ~100 ms, which is what makes this
  viable on a 500 ms debounce.
- **`invalid` and `out of key` are different colours on purpose.** Invalid
  means the pattern will NOT play; out-of-key means it WILL play and clash.
  Flattening them would tell a performer to stop when they only need to listen,
  and plenty of good music is out of key deliberately. `readVerdict` is a pure
  fold and the distinction is tested, including the case where both are true —
  the one that stops the music wins the colour.
- **Genre and key are not decoration**: they are what the validator checks
  against and what fences the mind. Adding the two selects is what closed the
  last of the three gaps `scripts/CLAUDE.md` lists against the `:4031`
  playground, and it is why the note check has anything to compare to.
- **Turbopack claims `spawn()` arguments.** A literal `"validate.mjs"` in the
  args array fails the build with `Can't resolve ('validate.mjs' | <dynamic>)`
  — the bundler treats it as a module to resolve, when it is a sibling PROCESS.
  The name is assembled (`["validate", "mjs"].join(".")`) to keep the extension
  out of the literal. Any future `spawn` of a `.mjs` here needs the same.
- **Security posture, stated rather than assumed.** The validator EVALUATES the
  code in a Node subprocess; its screen (import/require/fetch/eval/process) is
  a denylist, not a sandbox. This route does not weaken the posture the mind's
  path already had, but it widens who supplies the input from "an LLM we
  prompt" to "whoever has the page open". Fine for a single-operator tool on a
  private tailnet; **revisit before `/algorave` is ever exposed publicly.**

## Human edits become state (§9.1)

- **A human edit is diffed, never typed.** Nobody live-coding narrates their
  own edits into a text box mid-phrase, so every evaluate of a CHANGED buffer
  becomes a `human: ±N lines — "…"` entry in the recent-reasons ring. The mind
  then sees it beside its own reasons, and its "do not repeat the recent
  reasons" rule notices that a human just moved something.
- **The baseline is the last EVALUATED text, and it moves on every evaluate —
  the mind's own included.** Without that, handing the pen back would report
  the mind's last mutation as if a human had made it. The rule is the
  playground's; `summarizeHumanEdit` is imported from the pen module, not
  rewritten (§11.3 seam 2).
- Nothing is attributed while the MIND holds the pen, and the first evaluate of
  a session reports nothing because there is no baseline to diff against.
- **Known limitation worth knowing before reading a summary:** adding a layer
  to a `stack(...)` also changes the line above it (a trailing comma appears),
  and the summary quotes the FIRST changed line — so it says "+1 line" and
  shows the comma edit rather than the new layer. The direction is right, which
  is what the ring is for, but it does not name the new sound.
- **A suspended AudioContext is resumed on evaluate.** A backgrounded tab or a
  sleeping device suspends it; `evaluate` then schedules onto a stopped clock
  and the page reads "playing" in total silence. From the playground's first
  real practice (2026-08-30) — the app had never carried the fix.

## Persistence, and `/algorave` being client-only

- **What is NOT saved is the important half.** The pen and the B2B mode never
  persist (§9.1, §9.2, the playground's rule kept): a freshly loaded page must
  never fire an LLM call by itself and never wake up alternating, so it is
  always HUMAN and always FREE on arrival. The transport is not saved either —
  nothing should start making sound because a browser refreshed. The saved
  shape has no field for any of them, so a reload cannot inherit an armed
  scheduler even by mistake; a test asserts that on the DATA rather than on the
  caller's discipline.
- **`/algorave` is `ssr: false`, and that retired a class of bug.** Three times
  in this lane a value only the browser knows — the run id, `midiSupport()`,
  the saved session — could not be read during render without a hydration
  mismatch, and each was worked around separately (mint in a click handler,
  drop the render-time check, …). A client-only mount lets state be initialised
  from the browser in a lazy `useState`: no effect, no `set-state-in-effect`,
  nothing to reconcile. The route stops prerendering, which for a page that is
  blank until an AudioContext exists is not a cost.
- Anything client-only added here should go in `AlgoraveClient.tsx`;
  `page.tsx` is only the dynamic wrapper.
- A wrong TYPE in storage is replaced with the default, not passed through: a
  string where `phraseBars` belongs would make `decide()` compare against NaN
  and the mind would never fire again.

## The editor and its autocomplete

- **Plain `@codemirror/*`, never `@strudel/codemirror`** — that package depends
  on `@strudel/core` and would bring a second `Pattern` class, the silent
  failure lib/strudel.ts documents. Our completions have to know the bank rule,
  the chromatic/one-shot rule and the live palette anyway; a generic Strudel
  mode knows none of them.
- **The rules live in `lib/completions.ts` as pure functions**, and CodeMirror
  is a thin layer over them. What is worth getting right is WHICH suggestions
  are legal at a point, and that is testable without a DOM.
- **`.bank("` is the whole point of the feature.** The validator has always
  rejected a bank that does not carry its sound, the browser shows the rule and
  the prompt explains it — and a wrong pair still plays SILENCE rather than
  failing. Completion is the first place the wrong bank is simply not offered:
  carriers rank first, non-carriers are labelled "does NOT carry X — silence",
  and a sound that takes no bank at all (a synth, a sampled instrument) offers
  an EMPTY list rather than a plausible mistake.
- Suggestions are built from the live registry, never a list in the file. A
  sound added to `palette.json` is completable with no frontend change, exactly
  as it is browsable without one. The one hand-written list is the METHOD names
  — those are Strudel's own vocabulary, not our data, and they are kept in step
  with the idiom paragraph in `strudel_mind.py` so the mind and the human are
  offered the same words.
- **The editor is controlled but CodeMirror owns the document.** The `value`
  prop is pushed in only when it differs from what the view holds, or every
  keystroke fights a re-render and the cursor jumps. That matters more here
  than usual: the mind rewrites this buffer while a human may be typing in it.
- The extensions are built ONCE; callbacks and the palette are read through
  refs. Rebuilding on a palette load would throw away the cursor mid-set.
- **`data-testid="buffer"` is now the CodeMirror container, not a textarea.**
  Playwright's `fill()` / `inputValue()` no longer apply — drive `.cm-content`
  with `keyboard.type`, or read the doc through the view.

## Chromatic or one-shot — the rule the registry does not record (2026-09-01)

- **58 of 61 sampled instruments were being written with `note()`, and only 3
  should be.** A sampled instrument is addressed one of two ways and the SAMPLE
  MAP decides: an entry that is an OBJECT is keyed by note name and chromatic
  (`piano`, `balafon`, `fmpiano` — that is the whole list), while a flat ARRAY
  is a set of one-shots walked with `.n(i)`. `palette.json` records neither.
- **`note()` over a one-shot set is not an error and makes no noise.** It picks
  one sample and transposes it — for a drum kit, one hit at three pitches
  instead of the kit. That is why it survived: it plays. `conga` had been
  written this way since the day it was added.
- **Derived, not curated.** `/api/algorave/palette` fetches each source's map
  (cached per process) and returns `pitched: Record<string, boolean>`. Curating
  it by hand would be a second copy of something the data already states, and
  it would go stale the next time a source is added.
- **Unknown falls back to `.n()`**, deliberately: `.n()` on a chromatic map
  still plays its samples, while `note()` on a one-shot silently transposes.
  When the CDN cannot be reached, take the cheaper mistake.
- The prompt now states the RULE rather than listing examples by hand — a hand
  list was already stale at 61 sounds.
- `__tests__/fixtures/dirt-shapes.json` is generated from the real maps, so the
  test asserts against the library rather than against anyone's belief about it.

## Two silent bugs the palette browser hid (2026-08-31)

Both shipped green and neither raised anything. Worth knowing the shapes.

- **Only `drum-machines` was registered.** `boot()` defaulted to
  `FALLBACK_SOURCES`, so `piano.json` and `vcsl.json` were never fetched and
  every sampled instrument — the piano and the nine VCSL sounds of #146/#147 —
  resolved to nothing. No error, no sample fetch, no sound: the browser offered
  them and they did not play. The page now boots with the registry's OWN
  `sources`; the fallback is only for a registry that could not be read.
- **`insertIntoBuffer` used `lastIndexOf(")")`.** The opening buffer ends
  `).cpm(124/4)`, so that paren closes `cpm`, and every insertion became
  `cpm(124/4, note(...).s("piano"))` — **valid JavaScript, no layer, no sound**.
  `stackCloseIndex` counts depth from `stack(` and is string-aware, so a `)`
  inside `"bd(3,8)"` closes nothing.

**The lesson is about the test, not the code.** The acceptance criterion was
"the inserted buffer parses", and it passed for a year of runs while the
insertion was wrong — a criterion a broken implementation can satisfy is not a
criterion. It now asserts the line became a top-level LAYER of the stack
(`stackLayers`). Same shape as S3's "one `Pattern` class" going green on a
silent page: **structural checks pass while the music is wrong.**

## MIDI out — `.midi("port")`

- **Written here rather than installed, and that is not a preference.**
  `@strudel/midi` depends on `@strudel/core` and would arrive with its own copy
  — a SECOND `Pattern` class, the silent failure S3 spent a day proving. A
  method registered on a Pattern the scheduler does not run simply never fires.
  `lib/strudel-midi.ts` adds `.midi()` to OUR single bundle's prototype using
  hooks it already exports: `onTrigger`, `valueToMidi`, `getAudioContext`.
- **`installMidi` is idempotent per PROTOTYPE, not per module.** A module-level
  flag installs on the first Pattern it ever sees and silently skips any other.
  Caught by a test, which is the only place that difference shows.
- **The clock conversion is the part to read twice.** `onTrigger` hands over
  `targetTime` in the AUDIO clock; `output.send` wants the PERFORMANCE clock.
  Without `performance.now() + (target - audioNow) * 1000` every note still
  plays, at a time that looks plausible and is not — drifting with how long the
  page has been open. Nothing throws.
- **The validator has a no-op `.midi()`** (`validate.mjs`). Without it, the
  moment a human routes a layer to a synth every later mutation the mind writes
  carries `.midi(...)` and is rejected as a syntax error — the mind silently
  unable to touch the set again. A no-op is exactly right for gating: MIDI
  changes where notes GO, not what they are, so `queryArc` sees the same events.
- **Do not call `midiSupport()` during render.** It reads
  `window.isSecureContext`, which the server cannot know, and doing so produced
  a hydration mismatch (React #418). The button is always offered; `enableMidi()`
  reports which way it failed on the click.
- **WebMIDI needs a secure context**, exactly like AudioWorklet. And the notes
  reach the ports of the machine with the TAB open — the performer's, not the
  server's. That is what makes this a better fit than Strudel's OSC/SuperDirt
  path, where SuperCollider would make the sound on the server in an empty room.

## The OBS view (§11 S8)

- **The mirror carries WHY, for the code that IS playing (2026-09-20).**
  `RunSnapshot.reason` is the PENDING proposal's reason and was the only
  one mirrored — empty at exactly the moment the music changed, so the
  OBS view showed a reason for code the room was not hearing. The
  snapshot now also carries `history` (`AppliedChange[]`, bounded at
  `HISTORY_MAX`): every change that reached the room — the mind's applied
  answers AND the human's edits — with its bar, model, ±counts and the
  added lines, which the code view lights up. One `recordChange` derives
  all of that from the diff, so the auto-apply path, a hand-clicked Apply
  and a human edit record the same shape. `thinking` + `intent` let the
  viewer say "the mind is listening — <intent>"; `model` says who
  answered. The route validates and clips every field: it arrives from a
  browser. `humanizeWhy` turns the scheduler's enums into sentences on
  the strip; the enums themselves stay machine strings in the log.
- **`afterFiles` rewrites beat DYNAMIC routes, not static ones.** `next.config`
  rewrites `/api/:path*` to the FastAPI backend, and a `rewrites()` returning an
  array is `afterFiles` — checked AFTER static filesystem routes but BEFORE
  dynamic ones. So `/api/algorave/mind` wins and `/api/algorave/run/[id]` loses:
  every call silently became a proxy attempt to :4020 and came back
  `ECONNREFUSED`, with nothing in the route handler to debug because it never
  ran. The run id is a **query param** for that reason. Any new algorave
  endpoint must keep its segment static.
- **The viewer gate is three-state and shared** (`lib/viewer.ts`, seam 3). The
  v3.6.2 lesson it carries is worth restating: a `?viewer=1` page that treats
  "not yet resolved" as "operator" attaches to the PRIMARY endpoint, displaces
  the operator and kills the session on teardown — an OBS Browser Source that
  silently ends the set it is mirroring. Gate every attach on `resolved`.
- **The mirror goes through the server because it has to.** OBS's Browser
  Source is a separate browser, so `BroadcastChannel` and `localStorage` cannot
  reach it. `/api/algorave/run?id=` is an in-memory store keyed by the run id
  from seam 5 — a run is a performance, not a record, so nothing is persisted
  and a restart costs a reload. If it ever needs to survive one or span
  processes, it belongs behind FastAPI, and only `lib/algorave-run.ts` knows the
  endpoint, so that is a one-file move.
- **The viewer boots no engine.** OBS captures video; the audio comes from the
  operator's desktop. A second engine would double every sound.
- **A failed publish is swallowed on purpose.** The operator is performing, and
  a mirror that cannot be reached must never interrupt what the room hears.

## Frontend playback substrate (v3.4+, `lib/audio_buffer_decks.ts` + `lib/live.ts`)

- **A `playback_pos` ping's `track_id` and `currentTime` must come from
  the same object** (v3.9.5): both are read off the active deck, never
  the id from `currentTrackIdRef` and the clock from the deck. Those
  refs flip at different moments during a crossfade, so the ping went
  out with the INCOMING track's id and the OUTGOING deck's position;
  the engine compared that near-end position against the new, shorter
  track's duration and ended it on arrival, leaving both decks audible
  (2026-08-23). The backend cannot defend against this — a
  misattributed position is indistinguishable from a real one, and
  every wall-clock heuristic breaks legitimate resumes where the deck
  is legitimately far ahead of `_track_started_mono`.
- AudioBufferSourceNode decks, PCM decoded via `BufferCache`.
- **The cache is a working set, not an archive** (v3.9): after every
  successful schedule it is pruned to {current, preloaded-next}.
  Never remove the prune — an endless session that keeps every
  decoded track OOMs the renderer (~50–100 MB/track; the 2026-08-01
  30 h collapse).
- **Load-failure taxonomy** (v3.9): fetch-stage failures leave the
  deck INERT (the E2E suite drives the UI against 404ing mock streams
  and depends on that); decode failures/timeouts send a synthetic
  `track_ended` (skip), capped at 3 consecutive, streak reset on a
  healthy schedule. `BufferCache.load` races a 20 s deadline.

## Frontend generator surface (G1, `lib/generator.ts` + `components/ember/Generator*`)

- **Entry lives in the Editor's track row** — the "Generate (ACE)" tile
  sits beside "Add a track", because that row IS the wizard's
  track-selection stage; generating and picking are two ways into the
  same slot. `GenerateTrackTile` renders NOTHING while
  `/api/generator/health` is loading or `available` is false: the ACE box
  is off most of the time by design, so absent is the normal look, not an
  error state. `blocked_by_live` renders it disabled with the VRAM
  tooltip — a courtesy, since the POST's **409 is the authoritative
  guard** and its message is shown verbatim (never paraphrase a protocol
  refusal). Health is read once on mount, deliberately not polled.
- **A degraded poll is a blip, not a failure.** `applySnapshot` /
  `applyPollError` are pure folds so the transitions are testable without
  timers: a `degraded` snapshot keeps the task pending AND keeps the ETA
  it could not refresh, so the countdown ticks on through the blip. A
  thrown poll degrades too — only 401/403/404 ends the loop, otherwise a
  wrong turn spins forever. Cadence is 3 s with an immediate first poll.
- **The ETA is `(server estimate, capture time)`, not a local timer.**
  Every poll that carries `eta_seconds` restamps both, so the countdown
  resets to the server's newer number instead of drifting off a stale one.
- **Takes play through the existing `PlayerProvider`.** `Playable =
  Track & { stream_url?: string }` — catalog tracks still resolve via
  `streamUrl(id)`; a take is not a catalog entry and carries the
  `/api/generator/audio` proxy URL instead. The JWT rides the query
  string there for the same reason it does on `streamUrl`: `<audio>`
  can't set an Authorization header.
- Genres in the form come from `/api/catalog` (the same fetch
  `TrackPicker` makes) — ACE writes into a real genre folder. The BPM
  default is NOT duplicated client-side: the helper text says the server
  fills the centre of the genre's window. A third copy of
  `BPM_GENRE_RANGES` in TS is exactly the drift the root CLAUDE.md warns
  about.
- **Publish is per-take, confirmed, and one-way** (G2b). The G1
  placeholder is now a real button: `idle → confirm → publishing →
  published | failed`, all pure folds in `lib/generator.ts` so the
  machine is testable without a DOM. The confirm step exists because
  `display_name` becomes the WAV's filename and the track's name in
  every set forever — it is prefilled from the prompt
  (`suggestDisplayName`) and the genre from the form, both editable.
  A take that came back without `metas.bpm`/`keyscale` cannot publish at
  all (`canPublishTake`): the ingest refuses to guess, and guessed
  metadata is how the catalog got its poisoned BPMs. `decodedTakePath`
  is the page's half of the persistence rule — ACE's `file` is decoded
  ONCE here (with `decodeURIComponent`, never `URLSearchParams`, which
  would eat a `+` in a filename) and the decoded path is what publish
  sends. After the first take publishes, later takes in the same batch
  are offered `variant of <that name>` — the only way two takes of one
  prompt link as a single piece for the no-repeat machinery. Server
  refusals render VERBATIM, the same rule as the 409.
- **An edit renders as a CHAINED card inside its source's row** (G3).
  "Edit" is a sibling of "Publish" and steps aside while that take is
  publishing. The panel is mode-switched — repaint gets start/end in
  seconds over `metas.duration` (`-1` = to the end), cover gets a
  strength slider, complete gets neither — and an empty prompt override
  reuses the take's OWN prompt, which the page holds and the backend
  never re-queries. `editRangeError` is the one check that exists
  nowhere else: only the page knows how long the source is. On success
  the panel closes and a `ChainedTaskCard` appears **nested in the
  source's `<li>`** — the DOM tree IS the lineage, so an edit of an edit
  sits a level deeper — labelled `edited from <source> · <mode>`, where
  `<source>` becomes the source's CATALOG name once it is published.
  That card is an ordinary generation card: it adopts the task handle as
  `useGeneratorTask`'s lazy initial state (no effect, hence no
  set-state-in-effect) and its takes publish and edit like originals,
  offered `variant of` the SOURCE take's published name first
  (`variantOptionsFor`). `chainAppended` dedupes by task id, or a
  double-clicked submit would render two cards polling one task with
  separate publish state.
- **"Score" is the read-only sibling of Publish and Edit** (G4). It sits
  in every take row — chained takes included, since they render through
  the same `TakeRow` — and stays enabled whatever else the row is doing:
  it writes nothing. `canScoreTake` is as weak as `canEditTake` (audio is
  all the bench needs), so a take whose metas never parsed is scoreable
  though it cannot publish. The panel is pure folds in `lib/generator.ts`
  — `bandTone` is the ONE comparison, `scoreChips` the fold over it, both
  tested directly — so the component does no arithmetic: chips carry
  value + band and read in/out, LUFS/LRA/crest are toned `advisory`
  because nothing advisory can fail, and a response with no verdict folds
  to NO chips (the note is the whole answer). `scoreStarted` keeps the
  previous numbers on screen during a re-score — blanking would read as
  "those were wrong". The section label, `bench score · informs, never
  blocks`, is the UI's half of "scoring never gates publishing".
- **`/generations` reuses the take row, it does not re-implement it**
  (G6). `TakeRow` + `ChainedTaskCard` moved out of `GeneratorDialog` into
  `components/ember/GeneratorTakes.tsx` unchanged; the feed and the wizard
  import the SAME component, so play / Score / Edit / Publish behave
  identically in both and an edit still chains inside its source's row.
  The move added exactly two OPTIONAL props the dialog never passes —
  `actions` (the feed's Discard / Restore, left of Score) and
  `published` + `publishedTrackId` (the store's word that a take is
  already in the catalog, which the wizard cannot know: it only ever sees
  its own publishes). A take this row published itself still renders the
  full `pub.result` block — key, BPM, the ingest note — and the stored
  chip only fills in when there is no local result.
  **Every state the feed shows is a pure fold** (`generationsMerged`,
  `takeStateSet`, `generationReplaced`, `readGeneration`, the `feed*`
  trio), so the page does no reasoning: it renders `readGeneration`'s
  answer. That fold is where **`failed` ≠ `stale` ≠ `degraded`** is
  enforced on screen — ACE's verdict, ACE having forgotten (terminal,
  quiet, no resume), and Apollo not reaching ACE at all (still pending,
  keeps its Resume) are three different sentences, and only `pending`
  gets the button, which is also what keeps the refresh's 409-on-terminal
  out of reach. Discard is optimistic and rolled back VERBATIM when the
  PATCH refuses it — a row left hidden after a refusal would be a lie
  about the store — and a publish reconciles through `notePublished`
  rather than a re-fetch. `generationsFromPayload` reads the listing as a
  bare array OR a `{generations}` envelope: the plan wrote one and the
  router answers the other, and that is a spelling, not a feed worth
  breaking. Merge is by `created_at` (not arrival) so an overlapping
  "load more" cannot interleave an older card above a newer one, and the
  offset advances by what the SERVER sent, not by what the merge kept.
  Pagination is a plain "load more" guarded by a ref, since the button
  only goes disabled on the next render and a double fetch would skip a
  page. Nav lives in `Shell`'s `ROUTES` — the one place pages register —
  and the wizard dialog carries a `view all generations` link.

## WebSockets and the host the page came from

- **`lib/ws-base.ts` is the ONE place that decides where a WebSocket goes**, and
  it is a function called at CONNECT time, not a module constant. `lib/ws.ts`
  and `lib/live.ts` each used to carry their own copy, both defaulting to
  `ws://localhost:4020` — a string baked into the CLIENT bundle, so it means
  "the machine with the tab open". From any browser that is not on the server,
  every socket dialled the viewer's own laptop.
- **The failure is silent in the worst way**: `/api/*` is same-origin through
  the Next rewrite, so HTTP keeps working and only the live half dies. The
  session page sits on "no brief yet" forever with nothing in the log; the
  console shows one `WebSocket connection to 'ws://localhost:4020/...' failed`
  that is easy to read as noise. Found 2026-09-02 from a tailnet browser.
- **The default is derived from `window.location`** — the host that served the
  page is the one host known to reach this deployment, whatever it is called.
  Only the PORT is assumed (4020, what compose publishes). Protocol follows the
  page, so an HTTPS page gets `wss:`; that only starts working once something
  terminates TLS in front of the backend, and until then such a page needs
  `NEXT_PUBLIC_WS_BASE`.
- **Never read `location` at module scope.** These modules are imported during
  SSR, so a module-level constant either throws or freezes the server's answer —
  the same class of bug `ssr: false` retired on /algorave.
- `NEXT_PUBLIC_WS_BASE` still wins over everything: `playwright.config.ts` pins
  it to the mock server on 8801.

## Where generation is reached from (2026-09-04)

- **Two doors, two different questions.** `GenerateTrackTile` in the editor
  answers "fill THIS slot in the set I am building" — generation as a step
  inside a session, and it stays. `GenerateSongs` in `/catalog` and
  `/generations` answers the other half: sit down, write a prompt, make songs,
  keep the ones that work. That has nothing to do with a session, and while its
  only door was inside the session wizard it was unreachable from where anyone
  actually thinks about their library.
- **Nothing had to be decoupled.** `GeneratorDialog` takes
  `{open, onClose, defaultGenre}` and knows nothing about sessions, and publish
  already ran `main.ingest_track` straight into the catalog. The missing piece
  was the door, not the room — worth checking before assuming a refactor.
- **The absence rule is the one with teeth**: unavailable renders NOTHING, not
  a disabled button and not an error. The ACE box is off most of the time by
  design. `blocked_by_live` is different and renders DISABLED — the box is
  there, the GPU is busy, and hiding it would read as "the feature is gone"
  instead of "not right now". Tested, including the no-flicker case where the
  health answer is still in flight.
- The catalog's genre filter preselects the form's genre: the thing you are
  looking at is usually the thing you want more of.

## The composer, the cover and the title — Generations as songs (2026-09-20)

- **`GeneratorForm` is the ONE definition of the ACE request**, behind two
  frames: the dialog (the editor's "fill THIS slot" door, `variant="dialog"`,
  byte-for-byte the form it always had, test ids included — the four
  `generator-*.spec.ts` E2E runs drive it by those ids) and the composer on
  `/generations` (`GeneratorComposer`, `variant="composer"`: the prompt
  leads, genre · duration · takes on one row, lyrics and "style & advanced"
  folded). One state, one submit body, one caption arithmetic. Do not add
  a field to one variant only.
- **The composer owns one task and never renders takes.** It submits
  through `useGeneratorTask` (the dialog's hook), hands the feed a pending
  card the moment ACE accepts (`useGenerationsFeed.adopt` →
  `pendingGeneration`), and tells the feed to `resume` that card when the
  job lands. Adopt and land fire ONCE per task id, from effects keyed on
  the hook's state — `submit` resolves inside the hook, so the id only
  exists afterwards. The box stays visible when ACE is off (inert, with
  the reason): the "unavailable renders NOTHING" rule is right for a door
  on someone else's page, not for the page whose point is the prompt box.
- **A card is a song, not a request.** `generationTitle` is
  `suggestDisplayName` of the user's words — the same name the publish
  confirm suggests, so a take is published under the name its card
  carried; `generationSubtitle` is the prompt, one line. **The store keeps
  the composed ACE caption in `request.prompt`** (the genre's style
  descriptor FIRST, then the user's words — `_compose_prompt`), so a title
  from it would call every techno song "Driving Techno"; `_record_release`
  now also writes `request.user_prompt`, the raw words, and
  `generationPrompt` prefers it. Older rows fall back to the caption.
- **Covers are paid for at PUBLISH, not per batch.** A release draws a
  cover only with `APOLLO_COVER_ON_RELEASE=1` (default off — the
  agreement of 2026-09-21: every batch costs an Azure `gpt-image-1` call
  otherwise, kept or not). Without it the card wears the catalog cover of
  its first published take (`generationCoverUrl` falls back to
  `/api/tracks/{published_track_id}/cover`), so a kept song still gets its
  picture at no extra cost. The per-generation mechanism below stays for
  the opt-in.
- **The art direction is per SONG, not per genre (2026-09-21).** The
  genre template alone gave every organic-zen track the same stacked
  stones: one prompt per style, only the title varying, and the image
  model latching onto the template's first motif. With
  `APOLLO_COVER_PROMPT_DEPLOYMENT` set (prod: `gpt-4o-mini`, a fraction
  of a cent), `covers.art_direction` asks that chat deployment for one
  ≤80-word prompt from the title, the song's words and the genre template
  as a *reference*, and `main._generate_artwork(prompt=…)` uses it whole.
  Unset, failed or too short → the template, no call. NOT the main LLM:
  covers are drawn while ACE holds the GPU, and a call to LM Studio then
  JIT-loads a model beside ACE (the 2026-08-29 OOM).
- **One cover per generation (opt-in), drawn at release, in its own namespace.**
  `covers.generate_generation_cover(task_id, user_prompt, genre_folder)`
  runs as a `BackgroundTasks` on `POST /tasks` (the image takes ~20 s, ACE
  longer, so it is usually on disk before the takes are; the done-poll has
  no BackgroundTasks and re-runs every 3 s, so it is the wrong hook). The
  prompt for the image is `covers.cover_title(user_prompt)` — the frontend
  heuristic mirrored in Python, pinned by a parametrised test — never the
  task id and never the caption. Files land in `artwork/generations/`, NOT
  `artwork/catalog/`: `/api/tracks/{id}/cover` resolves by filename alone,
  so a task id in the catalog directory would be served under a track URL.
  `GET /api/generator/generations/{id}/cover` takes `?token=` (an `<img>`
  cannot set a header) and answers 404 for unknown, foreign and
  not-yet-drawn alike; the listing and `/refresh` hydrate `cover_url` from
  the disk (`_with_cover`) — it is a fact about a file, not a column.
- **The dock is shared.** `/generations` mounts `DashboardPlayer`, and a
  take's `Playable` carries `artwork_url` (the generation's cover) and the
  song's title as `display_name`; `lib/player.artworkFor` is the one
  answer to "what picture goes with this" for every dock.
- **Tests never buy an image.** `tests/web/conftest.py` deletes
  `AZURE_OPENAI_API_KEY` / `AZURE_OPENAI_IMAGE_DEPLOYMENT` for every test:
  publish and release both schedule a cover in the background, and a box
  that exports those would otherwise issue real DALL·E calls from the
  publish and library suites.

## The shared-GPU status panel (2026-09-04)

- **`available` and RESIDENT are different questions**, and confusing them cost
  hours twice. `GET /api/generator/health` answers "can we reach ACE";
  `GET /api/generator/engines` answers "is it holding the 16 GB". A box started
  with `--no-init` is reachable and weighing nothing — the intended resting
  state, and invisible from `available` alone.
- **It reports what each box says about itself, never a guess.** ACE's own
  `/health` body (`models_initialized`, `loaded_model`, …) and LM Studio's
  `/api/v0/models` (`state=loaded`). `loaded` and `known` stay separate numbers
  because LISTED IS NOT LOADABLE — the root CLAUDE.md records that one after LM
  Studio 400'd on every model it was still listing.
- **The LLM URL is DERIVED from `OLLAMA_BASE_URL`**, not configured separately:
  two addresses for one server is how they end up disagreeing. Note it uses
  `/api/v0/models`, not the OpenAI-compatible `/v1/models` — the latter lists
  what exists, which is not the question.
- **Free VRAM is deliberately NOT shown.** Neither server exposes it and
  `nvidia-smi` is not in the backend's container, so any figure would be an
  inference dressed as a measurement. It needs a host-side helper — the same
  one that would make LOAD/UNLOAD buttons possible, since ACE exposes
  `POST /v1/init` but no unload, LM Studio's unload lives in the `lms` CLI, and
  the container has neither `lms` nor sight of ACE's repo.
- **Never 5xx, and renders nothing when it cannot be read**: a status panel that
  can take the creation dialog down is worse than no panel.
- `readAce`/`readLlm` are pure folds, so the readings are tested without a DOM —
  including the one that matters, reachable-but-idle.

## Serving this over HTTPS (2026-09-02)

Set up by the jarvis web-server session, not here; this is what the app side
has to know.

- **Two subdomains, and that is load-bearing**: `apollo.pabloformoso.com` is the
  frontend, `apollo-api.pabloformoso.com` is the backend. They are separate
  because the backend CONTAINER owns port 4020 — nginx cannot terminate TLS
  on that port without stopping prod, so the WebSocket gets its own vhost on 443
  instead.
- **Since 2026-10-25 compose publishes both ports on `127.0.0.1` only**, so
  `http://<tailscale ip>:4010` no longer answers — nginx (the two subdomains)
  is the only way in from another machine.
- **`NEXT_PUBLIC_WS_BASE` is mandatory under HTTPS, and must land in the SAME
  restart that turns HTTPS on.** Without it `wsBase()` derives
  `wss://<page host>:4020`, where there is no TLS and cannot be, and every
  session and live socket dies. The value is `wss://apollo-api.pabloformoso.com`
  — no port; `wsBase()` returns an origin and the callers append the path.
- **Do not use `NEXT_PUBLIC_API_BASE` for this.** It also feeds `wsBase()`, but
  it would push the app's HTTP calls out of Next's rewrite and make them
  cross-origin for nothing.
- **The WebSocket is cross-origin by design** (page on one subdomain, socket on
  the other) and that is fine: none of the four `@app.websocket` routes reads
  `Origin`, and auth is the token in the query string. Starlette's
  `CORSMiddleware` does not gate WS handshakes, so `APOLLO_CORS_ORIGINS` has no
  say here either.
- **`APOLLO_DEV_ORIGINS` must carry the frontend hostname** or Next refuses its
  own dev resources from it — the HMR socket loops and the overlay font 403s.
- **Both subdomains are tailnet-only on purpose**: the allow-list is Pablo's own
  devices plus the home LAN, and an undeclared SNI does not even negotiate TLS.
  For a performance this matters — the machine you play from has to be on the
  tailnet or at home. A borrowed laptop in a venue does not get in.
- Debugging note from that session: `curl` without `--http1.1` reports 404
  instead of 403 on the WS route, because the vhost serves HTTP/2 where
  `Connection`/`Upgrade` are forbidden and curl drops them. Browsers open a
  separate HTTP/1.1 connection for `wss://`, so this is a curl artefact, not a
  proxy fault.

## The harness owns tempo (2026-09-02)

- **It always said so; it only just became true.** The mind's prompt has always
  carried "No `setcps`, `cps` or tempo calls of any kind: the harness owns
  tempo" — and nothing in the page ever called `setcps`. The tempo rode inside
  the buffer as `.cpm(124/4)`, which had two consequences nobody had connected:
  the **BPM control changed only WHEN phrases fire, never how fast the music
  goes** (`cps` was used solely for `barsElapsed`), and the mind — correctly
  obeying "never write tempo calls" — DROPPED the `.cpm` it was handed whenever
  it rewrote the buffer. Measured at 2 of 4 mutations. The audible effect was
  small only by luck: Strudel's default 0.5 cps is 120 BPM against the seed's
  124.
- `evaluate` calls `setcps` before every evaluation, and a BPM change pushes to
  a RUNNING engine so the control moves the music immediately. Tempo is read
  through `cpsRef`, the same closure rule as `barsRef` and the model.
- **A saved buffer is migrated on read, not refused.** `loadSession` strips a
  TRAILING `.cpm(...)`; anything else stays, because a `.cpm` mid-buffer is a
  performer's code and silently rewriting their work is worse than one stale
  tempo call.
- **The validator is deliberately NOT changed to reject tempo calls.** It would
  be the consistent move — the prompt-only rule is the one this repo keeps
  learning about — but it would turn every buffer saved before today into a red
  verdict mid-set, and the migration above already removes the shape that
  actually occurs. Revisit with a case in hand.

## Choosing the mind's model (/algorave only)

- **The page chooses, the SERVER owns the list.** `algorave_playground.py` takes
  `--model` repeatedly (first is the default), publishes them on `GET /models`,
  and `parse_request` refuses any `model` outside that list with a 400 that
  NAMES the valid ones. A free-form model field would let a browser pick which
  backend gets billed, and `gpt-4o` is not free — the allow-list is the feature,
  the dropdown is just its UI.
- **One client, several models.** They differ only in a string sent per call, so
  nothing is deferred to first use and the startup guarantee holds: a bad
  base URL still fails with a traceback the operator sees, never as a 500 on the
  first click.
- **The response says which model answered**, and the page shows it. Without
  that a performer who switches mid-set cannot tell whether what they are
  hearing is the new one, which is the entire point of switching.
- **The options carry their measured cost** (`MODEL_NOTES`), because otherwise
  the selector is a trap: pick a reasoner mid-set and the mind goes quiet for
  two minutes with nothing to explain it — a boundary missed while a call is in
  flight is SKIPPED, silently and correctly. For scale, an 8-bar phrase at
  `cpm(124/4)` is ~15 s. Numbers come from the bench in
  `docs/reasoned-generative-engine.md` §3.1b; a model absent from the map gets
  no hint rather than an invented one.
- **`model` is read through a REF inside `ask`**, exactly like `barsRef`. `ask`
  runs from an interval, so a value captured in its closure is the one the
  closure was born with — the switch would silently keep asking the old model.
  Listing it in the deps instead would rebuild `ask` and re-arm the scheduler
  mid-set.
- **`model` is added in `lib/mind.ts`, NOT in `mindRequest`.** That builder is
  the shared pen module the :4031 playground also uses, and the selector is
  /algorave's alone (seam 2: what is shared stays shared). It is emitted only
  when set, the same rule `b2b` follows.
- **It persists**, unlike the pen and B2B — a preference arms nothing. A saved
  model the mind no longer offers is dropped against the published list rather
  than sent and refused.
- **A declared model the endpoint does not list refuses to START** (exit 2,
  naming it). Without that, a typo — or the easy mistake now that one gateway
  serves several, naming a model that lives on a DIFFERENT endpoint — is
  accepted by the allow-list, offered in the selector, and fails as a 500 on
  the click meant to make music. One server talks to one endpoint. A listing
  that cannot be fetched is a WARNING instead (some endpoints do not implement
  it), and `--no-model-check` skips the check. Note LISTED IS NOT LOADABLE: LM
  Studio lists models it will 400 on when the shared GPU is full, so this
  catches a wrong NAME, never a model that is unavailable right now.
- **No list, no selector.** `fetchMindModels` returns null when the mind cannot
  be asked and the page then plays on the mind's default: being unable to
  CHOOSE must never mean being unable to play.

## Local LLM → Azure failover (2026-09-24, `agent/llm_failover.py`)

- **Why:** the demo of 2026-09-24 swapped models in Settings a few times
  and LM Studio then answered `400 Failed to load model
  "google/gemma-4-e4b"` — briefs parsed to all-null. The SDK retries
  connection errors and 5xx, never a 400.
- **Where it applies:** every call bound for a `FAILOVER_PROVIDERS`
  endpoint — LM Studio (`AGENT_PROVIDER=ollama`) and, since 2026-12-13,
  jarvis's own LiteLLM (`AGENT_PROVIDER=litellm`):
  `pipeline._run_openai_streaming` (planner, critic, guard, editor,
  validator AND the live DJ), `brief_parser` and the CLI `agent/run.py`.
  The generator critique fails over on LM Studio ONLY (below). NOT the
  Algorave Mind — its LLM call lives in the host-side playground behind a
  residency gate; that is its own change.
- **Why LiteLLM joined (2026-12-13).** The main LLM moved to
  `qwen4-35b-a3b`, served 24/7 by a llama-server on the shared GPU
  (`qwen4-factoria.service`, another project's) and published by jarvis's
  `litellm-sf` gateway. That upstream is STOPPED whenever ACE needs the
  card, and the gateway carries no fallbacks by design — its rule is "one
  name, one backend, no aliases", so a request for `qwen4-35b-a3b` is
  answered by qwen4 or fails. The old "the LiteLLM proxy is not ours"
  exclusion predates owning the gateway.
- **`LOCAL_PROVIDERS` and `FAILOVER_PROVIDERS` answer different
  questions — keep them apart.** `LOCAL_PROVIDERS` (ollama, lmstudio) is
  "a request here can JIT-load a model on the GPU beside ACE", and the
  critique's ACE gate keys on it. LiteLLM cannot JIT-load anything (its
  upstream is a fixed server), so it is in `FAILOVER_PROVIDERS` only.
- **The critique does NOT fail over on LiteLLM**, on purpose. On LM Studio
  the ACE gate has already kept the read away while ACE holds the GPU, so
  an outage there is a real one. On LiteLLM the commonest outage IS ACE —
  qwen4 stopped so ACE can run, which is exactly when takes get scored —
  so failing over would be a paid Azure call per Score click, the trade
  the gate exists to refuse. It answers `critique: null` instead.
- **What counts as down** (`is_local_outage`): connection/timeout, 5xx,
  404, 408, 429, and a 400/422 whose text says the model will not load. A
  request the model understood and refused is NOT re-sent — it would fail
  the same way on Azure and cost money doing it. The 408 is LiteLLM's
  (1.97 maps an upstream timeout to `litellm.Timeout` → 408; an unreachable
  upstream is a 500; its "No deployments available" cooldown error has no
  status of its own and leaves as a 5xx).
- **A BUSY qwen4 can fail over too.** The llama-server runs
  `--parallel 1` and is shared with the factoría, so an Apollo request can
  queue behind theirs. Past the client's budget (`local_timeout()`: 90 s
  between bytes for the pipeline and the CLI; the brief's own 45 s) that is
  a timeout, which trips the breaker and sends Apollo to Azure for the
  cooldown. Deliberate: a live set that waits minutes for a turn is worse
  than a paid one.
- **The breaker is process-wide**: one outage sends every call to Azure for
  `APOLLO_LLM_FAILOVER_COOLDOWN_SEC` (120 s), then local is tried again.
  Without it the live DJ would pay the local timeout on every turn. Log
  lines: `[llm-failover] <where>: local LLM failing over (…) — using Azure
  'gpt-4o' …` and `… answering again — back on it`.
- **The model name never crosses**: the Azure call always uses
  `APOLLO_LLM_FAILOVER_DEPLOYMENT` or `AZURE_OPENAI_DEPLOYMENT`.
- **A stream is only failed over when it cannot be OPENED.** One that
  breaks mid-way has already put words on the audience's screen. Once a
  run failed over it stays on Azure for its remaining turns.
- **`tools` is omitted when empty** — `[]` is a 400 on OpenAI/Azure and LM
  Studio merely tolerated it.
- **Every failover is paid Azure usage.** Off switch:
  `APOLLO_LLM_FAILOVER=0`. The root `conftest.py` pins it to 0 because a
  worktree's `load_dotenv` finds the main checkout's REAL Azure key;
  failover tests opt in with fake env and fake SDK classes.

## Live visuals: shader scenes (2026-09-24)

- **The default is `auto`**: one of four fullscreen shader scenes
  (`lib/visualizer/effects/shader_scenes.ts` — aurora, prism, tunnel,
  pulse) picked per track by `scene_picker.autoScene`. Beatless genres
  (healing, aural, lofi-ambient, chillout) ALWAYS get aurora whatever
  their BPM: the catalog's BPMs for those genres are detection artefacts,
  and a healing broadcast in a strobing tunnel is the visual version of
  the genre-drift bug. The genre comes from the id prefix because
  `LiveTrackSummary` has no genre field. The v2.5 effects stay, as
  "classic".
- **They hear the set through ONE analyser on the master bus.**
  `useLiveSession` fans both decks' gains into `analyserRef`, and nothing
  leaves the analyser, so it cannot change what the set sounds like. This
  is still one audio graph — the reason v2.5.3 refused an AnalyserNode was
  a SECOND graph. Without an analyser (viewer before its first deck, the
  lab) the scenes run on `syntheticFeatures(beat clock)`.
- **Photosensitivity is enforced by construction, not a rate cap.** Only
  `accent` may brighten a large area, and it fires once per bar (<3 Hz
  below 720 BPM); `kick` moves thin lines and small areas. Keep new scenes
  to that rule — this is a public YouTube broadcast.
- **Tuning rule learned on the first pass: dark ground, light in the
  structure.** The follower auto-gains every band towards ~1, so a term
  like `col *= 0.5 + bass` is bright ALL the time and washes the picture
  out. Use the bands as small modulations on top of a near-black base.
- **Verify in a real browser, never only in vitest.** happy-dom mocks
  three.js, so a GLSL compile error passes every unit test. `/visuals`
  (the lab: genre, BPM, key, beat clock / audio file / mic) renders the
  real thing; headless Chromium needs `--use-angle=swiftshader`. Reading
  pixels back with `drawImage` returns black (no `preserveDrawingBuffer`),
  so look at screenshots instead.
- The mic in the lab needs a secure context, like AudioWorklet — it works
  on localhost/HTTPS and says so over the tailnet IP.

## Leaving a live page (2026-09-24)

- **`LiveLeaveGuard` holds in-app links behind a dialog while a PRIMARY set
  plays**, and arms `beforeunload` for reloads/closes. The browser is the
  engine: unmounting the page closes the AudioContext and the WS, and the
  backend stops the set — a single click on Catalog lost one on
  2026-09-23. Clicks are caught in the CAPTURE phase on `document`, before
  React's root listener, so `next/link` never sees them; `leavingTo` (pure,
  tested) lets new-tab/modified/download/hash/same-page clicks through.
  **Never render it on a viewer** — the OBS capture must not grow a modal.
  Not covered: the Back button and programmatic `router.push`. The real
  fix is a player that survives navigation (a root-level provider), which
  must first split the hook's ~24 UI states from the engine and decide
  what the catalog preview does during a set.

## Testing

- Unit: `npx vitest run` in `web/frontend` (hook tests use the
  FakeWebSocket + FakeAudioContext harness in `__tests__/live.test.ts`).
- E2E: `npx playwright test` — the transition spec stubs
  `decodeAudioData` and shims stream fetches; other specs rely on the
  404→inert contract above. `generator-wizard.spec.ts` uses the same
  `addInitScript` fetch shim to script `/api/generator/*` (including two
  degraded polls), so it passes whether or not ACE is running.
  `generator-publish.spec.ts` picks up where it stops and walks take →
  confirm → refusal → published chip → variant, capturing the POST body
  so the DECODED-path contract is asserted on the wire.
  `generator-edit.spec.ts` walks take → publish → edit (repaint 10–20 s)
  → chained card → edited take, so the lineage label, the nesting, the
  `variant of` default and the edit's wire body are all asserted in one
  pass; its second test pins the 409 rendering verbatim with the panel
  left open. `generator-score.spec.ts` walks take → Score → chips +
  paragraph, and scores a SECOND take whose stubbed answer is the
  verdict-less one, so both the band readings and the reference-less note
  are covered in a single pass (the stub branches on the `file` it is
  sent); it also asserts Publish stays enabled the whole way. Locators there are scoped through
  `generator-chained-card`, not the outer take — once a card nests,
  `take.getByTestId(...)` matches twice and strict mode bites.

## Known issues

- **eslint baseline: 17 errors + 6 warnings across 11 files** (measured
  2026-08-31 on `main`). The long-standing "2 errors in `lib/live.ts`"
  note was stale — the debt spread while nothing measured it, because CI
  does not run `npm run lint`. Treat those numbers as a ceiling: a change
  may not raise either count in the files it touches. Fixing the existing
  ones is its own change, not a drive-by.
- **Every page reaching `useAutoSession` or `useAuthQueryBootstrap` needs
  its own Suspense boundary.** Both call `useSearchParams()`, which opts
  the route out of the prerender pass; without a boundary ABOVE the
  calling component, `next build` fails on that route — and `next dev`
  never notices. The boundary cannot live inside the hook (a hook cannot
  wrap its own caller), so the pattern is: rename the page component to
  `<Name>Inner` and export a default that wraps it in `<Suspense>`. Five
  pages already do this; CI now runs `npm run build`, so a sixth that
  forgets fails the PR instead of shipping.
- `tests/web/test_youtube_chat.py` fails LOCALLY only; passes in CI.
- **Every host this app is REACHED by needs an `allowedDevOrigins` entry**,
  and the failure is quiet. The frontend runs `next dev` even in the compose
  stack, so Next's dev-resource check applies: an origin that is not listed
  gets the HMR WebSocket refused — which the browser retries forever, filling
  the console with `webpack-hmr failed` — and 403s the devtools overlay font.
  The RSC payload still answers, so the PAGE works; what is lost is hot reload
  and a readable console. That console is the only honest check this project
  has for audio, so drowning it is not cosmetic. 127.0.0.1 and the tailnet IP
  are compiled in; `APOLLO_DEV_ORIGINS` (comma-separated, passed through by
  compose) adds more without a code change — that is the hook for the nginx
  subdomain. Verify a new origin with the font and an HMR upgrade, and check
  an UNLISTED origin still 403s, or "fixed" and "check disabled" look alike.
