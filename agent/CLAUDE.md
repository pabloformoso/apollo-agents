# agent/ — orchestrator, live engines, and LLM tools

## What lives here

- `run.py` — Apollo orchestrator + agent loops (planner → critic → editor).
- `live_dj.py` — LiveDJ loop that narrates and steers a live session.
- `live_engine.py` — TWO engines behind one protocol: `LiveEngineLocal`
  (PortAudio, has its own clock) and `LiveEngineBrowser` (ping-driven —
  **no clock of its own**; every advance is driven by `playback_pos`
  pings or `track_ended` from the browser). The v3.6.3 stall watchdog
  exists because a wedged browser stops pinging and the set dies.
- `tools.py` — all LLM-callable tools.
- `tracing.py` — the ONE guarded door to `deus_obs` (spans, LLM spans,
  token counts, `@traced`). Import it, never `deus_obs`: the `obs` group
  is absent in CI. Metadata only, never prompt/tool content — see
  `web/CLAUDE.md` → Tracing.
- `eligibility.py` — session-eligibility rules (v3.9.1): tracks under
  `MIN_TRACK_DURATION_SEC` (120 s, env `APOLLO_MIN_TRACK_DURATION_SEC`)
  are never SELECTED into a session.
- `phase_lock.py` / `transition_styles.py` — beatmatch planning shared
  by offline render and both live engines.
- `generative/strudel_mind.py` — the algorave lane's slow plane (S2,
  docs/algorave-livecoding-plan.md §8.2): state + intent → **validated
  Strudel code**, the sibling of `generative/mind.py` with the private
  JSON spec swapped for the language LLMs already speak. Same
  reject-and-hold contract (one retry carrying the error, then
  `StrudelMindError` and the caller holds), three differences worth
  knowing: validation is a `node scripts/algorave-spike/validate.mjs`
  subprocess (JS can only be judged by evaluating it), so a missing
  node/`node_modules` is diagnosed by `require_validator()` with the
  `npm install` fix in the message instead of a traceback; a non-empty
  `state["current_code"]` turns the call into a MUTATION of that code
  (in an algorave the code on screen is the performance); and the model
  is `GENERATIVE_MODEL` > `AGENT_MODEL` > provider default, so the lane
  can run on a different model from the live DJ (#123 precedent).
  The sound vocabulary — drum roles, synth voices, sampled instruments
  (bankless: `piano`), each bank's
  actual sound set, and the melodic role table (voice + register per
  role, rendered by `roles_block()`; prompt-side only, the validator
  cannot attribute events to roles) — comes from
  `scripts/algorave-spike/palette.json`
  (ONE registry, plan §10; also read by `validate.mjs` and the spike
  pages). Add sounds/banks/roles THERE, never in this module: it loads the
  registry at import and fails LOUD on a missing/corrupt file, and
  `next_code` passes `--genre` so the validator enforces the same
  per-genre fence the prompt teaches (a (sound, bank) pair the matrix
  lacks plays silence live — the failure the pairing gate exists for).
  Benched by `scripts/bench_strudel_mind.py` before it goes anywhere
  near a stream.
  **Two things learned on a real set (2026-09-22, gemma-4-e4b, 17 asks,
  11 refused):** (1) a local reasoning model THINKS for 6-11 s per reply
  and its code validates no more often for it, so every OpenAI-compatible
  transport (`_default_llm`, the bench's `make_llm`, the playground's
  fallback) sends `chat_template_kwargs.enable_thinking=false` unless
  `GENERATIVE_THINKING=1` — a phrase is ~15 s and a thinking reply plus
  its retry lands a phrase late. `reasoning_effort: "none"` is NOT the
  same switch: gemma then thinks inside the content. (2) The single
  biggest refusal was `s("sh").bank("RolandTR909")` — the model wants a
  shaker, the 909 has none — so `repair_banks()` moves a same-line drum
  step to the first bank in the genre's list that carries all its sounds
  (and drops a `.bank()` from a bankless instrument) BEFORE the validator
  runs; the validator remains the gate, and `StrudelCode.repairs` says
  what moved. `rejections_block()` puts the same facts, derived from the
  registry, in the prompt.

## Decisions (do not re-litigate without a reason)

- **Tool signature convention**: `def tool(params..., context_variables: dict) -> str`.
  `context_variables` is injected by the orchestrator, never by the LLM.
  List parameters travel as JSON strings (schema-builder limitation).
- **Eligibility screens at SELECTION time, not catalog time.** Short
  tracks stay in `tracks.json` (stream-by-id, ratings, artwork must
  still resolve). Screening lives in: `propose_playlist`,
  `pick_next_track`, `extend_set`, `swap_track`, `_autoplay_pick`, and
  `main.load_catalog`. Manual swaps in the web UI are a deliberate
  human override and are NOT screened.
- **The confirmed ctx genre beats the LLM's tool argument**
  (`propose_playlist`, PR #91) — small local models pass their prior
  ("lofi - ambient") instead of the confirmed genre.
- **Live picks are genre-fenced (v3.9.2)**: `pick_next_track` /
  `extend_set` only surface/accept the session's ctx genre. One
  out-of-genre pick flips the endless engine's genre permanently (it
  inherits genre from the current track — aural→synthware 2026-07-28,
  aural→lofi 2026-08-04). The `include_other_genres` /
  `allow_other_genre` escape hatch is reserved for EXPLICIT audience
  requests; never loosen the default.
- **Appends are dedupe-guarded (v3.9.2)**: `append_track` (both
  engines) rejects an id that is currently playing or queued ahead,
  and the endless pickers hard-exclude the upcoming queue in every
  tier (`_autoplay_pick(never_ids=...)`). Played tracks stay
  appendable — recycling is what keeps a 24/7 set alive.
- **No-repeat is take-aware (v3.10, `agent/track_identity.py`)**: a
  "piece" can live under several ids (Suno takes: `variant_of`/-vN
  ids, hand-saved 'x bis' files). Exclusion, the append guard, the
  planner, and the pick_next_track table all key on PIECE identity
  (structural key + genre-scoped normalized-name key). Same-stem ids
  with different UUID tails are separate GENERATIONS (distinct music,
  e.g. quiet_pages×13) and are deliberately NOT collapsed. Known
  limitation: bare '-2' collision renames only link when display
  names align.
- **The planner never repeats a piece to fill time (2026-09-23)**:
  `propose_playlist` used to CYCLE its pool when the BPM cluster could
  not cover the requested duration — a 5 h healing request became 28
  pieces looped ~3x, and the broadcast replayed its opener at 90 min.
  The endless no-repeat window never saw it: it guards only what the
  ENGINE appends. A short catalog now yields a short playlist plus a
  note saying so; endless mode fills the rest live. `swap_track` and
  `insert_bridge_track` refuse a piece already in the playlist.
  Sessions saved before this fix still carry their loops.
- **Tool error strings coach the model**: on a bad id / ineligible
  track, tell the LLM exactly which tool to re-run (`pick_next_track`)
  — never a bare "not found".
- **The engine says when ITS safety net picked (`decision` event,
  2026-09-20)**: both endless fallbacks (`_try_endless_extend_inflight`
  and the end-of-track `_maybe_end_or_extend`) emit
  `{"type":"decision","kind":"endless_pick","tier":…,"track":…,
  "picked_by":"engine"}` after a successful append, with the tier
  `_endless_pick` already returned. Until then a track the model chose and
  one the fallback chose looked identical from the browser — both just
  appeared — and the tier only reached the backend log. A rejected pick
  emits nothing: nothing was queued, so nothing is claimed. The frontend
  folds it into the reasoning feed (`web/frontend/lib/reasoning.ts`) next
  to the model's own `tool_call`s; the two are different sentences on
  purpose.

- **The stall watchdog alarms, and holds only when nobody can hear it
  (2026-11-19)**: `LiveEngineBrowser.check_stall` counts forced advances
  since a reported position last MOVED (a first ping is a baseline, not
  progress — a deck frozen at ~0 sends that much). At
  `LIVE_STALL_ALARM_AFTER` (3, env `APOLLO_LIVE_STALL_ALARM_AFTER`, 0 =
  off) it emits one `stall_alarm` (`state: raised`, `holding`) and, if
  the WS watchdog passes `can_hold=True` — no OBS viewer attached
  (`live_runtime.viewer_count`) — stops advancing until a moving
  `playback_pos` emits `state: cleared`. With a viewer it only alarms:
  the viewer follows engine commands and never pings, so with the
  operator tab frozen the forced advances ARE the audible stream, and
  holding would kill a broadcast that sounds. Without one, advancing
  only announced tracks nobody heard (2026-08-01: 21 of them). The
  event is not in `_classify` (no LLM turn) and the frontend shows it to
  the operator as a banner, never in the reasoning feed, which OBS puts
  on the public stream. The 2026-08-01 logs were gone by the time this
  was built, so whether that set had a viewer is unknown — the rule is
  safe either way.

- **How a genre is MIXED lives in its `mixing` entry (`agent/genres.py`,
  2026-12-14)** and feeds two readers: the browser engine (`sync`
  beatmatch/drift, `max_stretch`) and the live DJ's system prompt
  (`genres.mixing_guide`, rendered FROM those numbers). Never write a
  limit into the prompt by hand — it will drift from what the engine does.
  `transition_styles.GENRE_TRANSITION_PROFILES` is now a view of it. Three
  rules came out of a soul jazz set where 'Whispered Jasmine' played at
  0.667x — a fifth down, the deck's `playbackRate` does not keep pitch —
  for its whole length: (1) the browser plan passes
  `release_sec=DEFAULT_TEMPO_RAMP_SEC`, so the incoming deck glides back
  to 1.0 after the blend in grid-warp AND static (`static_release`) mode —
  before, nothing ever released it; (2) a jump past the stricter genre's
  `max_stretch` becomes a short native-speed drift (`drift_reason:
  "tempo_gap"`, `TEMPO_GAP_CROSSFADE_SEC`) instead of a clamped stretch;
  (3) `APPROACHING_CF` carries a `MIX:` line telling the DJ the rate and
  pitch it will apply, or that tempo was not matched. The CLI engine keeps
  its pyrubberband pre-stretch and none of this. The pickers do not weigh
  `max_bpm_step` yet — that is the follow-up.

## Known issues / gotchas

- Local LLM (gemma via LM Studio) **hallucinates track ids** shaped
  like real ones but with non-hex UUID chars — `extend_set` rejects
  them; the `[llm-shim]` recovers textual tool calls.
- Poisoned BPMs in catalog: a handful of lofi@150 and synthware
  176–212 entries act as genre-drift bridges.
