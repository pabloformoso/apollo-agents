"""Per-genre mixing craft (2026-12-14).

One ``mixing`` entry per genre in ``agent/genres.py`` feeds both the live
engine (how far it may stretch tempo, whether it beatmatches at all) and the
live DJ's prompt (the same numbers, in words). Written after a soul jazz set
on which the engine played 'Whispered Jasmine' at 0.667x — a fifth down, the
browser deck does not keep pitch — for its whole length: the rate was the
1/1.5 clamp itself, it was never released after the blend, and the DJ, told
nothing about mixing, announced that "the lift landed clean".
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import genres  # noqa: E402
from agent.live_dj import _mix_line, _mixing_block, _set_genre  # noqa: E402
from agent.live_engine import LiveEngineBrowser  # noqa: E402
from agent.phase_lock import (  # noqa: E402
    DEFAULT_TEMPO_RAMP_SEC,
    BeatRateSchedule,
    RateSegment,
    with_native_release,
)
from agent.transition_styles import (  # noqa: E402
    TEMPO_GAP_CROSSFADE_SEC,
    profile_for_genre,
    tempo_gap_exceeds,
)

BEATLESS = ("aural", "healing", "lofi - ambient", "chillout")


@pytest.fixture(autouse=True)
def _no_installation_genres():
    genres.register_loader(None)
    yield
    genres.register_loader(None)


def _track(track_id: str, *, genre: str, bpm: float, duration_sec: float = 240.0) -> dict:
    bar_sec = (60.0 / bpm) * 4.0
    downbeats = [round(i * bar_sec, 3) for i in range(int(duration_sec / bar_sec) + 1)]
    return {
        "id": track_id,
        "display_name": f"Track {track_id}",
        "bpm": bpm,
        "camelot_key": "8A",
        "duration_sec": duration_sec,
        "genre_folder": genre,
        "genre": genre,
        "hot_cues": [],
        "beatgrid": {
            "version": 2,
            "bpm": bpm,
            "first_beat_sec": 0.0,
            "downbeats_sec": downbeats,
            "beats_per_bar": 4,
            "source": "madmom",
        },
    }


# --- the definition -------------------------------------------------------

@pytest.mark.parametrize("genre", sorted(genres.GENRE_DEFAULTS))
def test_every_shipped_genre_has_a_complete_mixing_entry(genre):
    """A missing entry would silently fall back to the generic default."""
    m = genres.GENRE_DEFAULTS[genre].get("mixing")
    assert m, f"{genre} has no mixing entry"
    assert m["sync"] in genres.MIXING_SYNC_MODES
    assert m["guide"].strip()
    if m["sync"] == "beatmatch":
        assert 0 < m["max_stretch"] <= 0.12, "past ~12% a stretch is an effect, not a mix"
        assert m["max_bpm_step"]
    else:
        assert m["crossfade_sec"], "a drift genre needs its long blend"


@pytest.mark.parametrize("genre", BEATLESS)
def test_beatless_genres_drift(genre):
    """'Silver Bloom' (healing) entered at 0.815x on hallucinated BPMs."""
    assert genres.mixing_for(genre)["sync"] == "drift"
    assert profile_for_genre(genre).dj_mix is False
    assert profile_for_genre(genre).crossfade_sec == 24.0


def test_unknown_genre_gets_the_conservative_default():
    m = genres.mixing_for("polka")
    assert m["sync"] == "beatmatch"
    assert m["max_stretch"] == genres.DEFAULT_MIXING["max_stretch"]
    assert profile_for_genre("polka").dj_mix is True


def test_an_installation_override_merges_per_key():
    genres.register_loader(lambda: {"techno": {"mixing": {"max_stretch": 0.03}}})
    m = genres.mixing_for("techno")
    assert m["max_stretch"] == 0.03
    assert m["sync"] == "beatmatch"  # filled from the default, not dropped


def test_the_guide_is_rendered_from_the_numbers():
    """What the DJ reads must be what the engine enforces."""
    text = genres.mixing_guide("soul jazz")
    assert "8%" in text and "~10 BPM" in text and "16 s" in text
    assert "{" not in text
    for g in genres.GENRE_DEFAULTS:
        assert "{" not in genres.mixing_guide(g), g


# --- when a beatmatch gives up ---------------------------------------------

def test_the_jasmine_jump_exceeds_soul_jazz():
    needed = tempo_gap_exceeds(79.47, 129.73, ["soul jazz", "soul jazz"])
    assert needed == pytest.approx(0.387, abs=0.01)


def test_a_small_soul_jazz_step_is_matched():
    assert tempo_gap_exceeds(120.0, 126.0, ["soul jazz", "soul jazz"]) is None


def test_the_strictest_genre_sets_the_limit():
    # 120 -> 128 needs 6.25%: inside soul jazz's 8, outside techno's 6.
    assert tempo_gap_exceeds(120.0, 128.0, ["soul jazz", "soul jazz"]) is None
    assert tempo_gap_exceeds(120.0, 128.0, ["soul jazz", "techno"]) is not None


def test_missing_bpm_is_never_a_gap():
    assert tempo_gap_exceeds(None, 120.0, ["techno"]) is None


# --- back to native speed after the blend -----------------------------------

def test_a_static_rate_gets_its_release():
    out = with_native_release(BeatRateSchedule(mode="static"), 0.94, 12.0, 16.0)
    assert out.mode == "static_release"
    assert [(s.at_sec, s.rate, s.ramp) for s in out.segments] == [
        (0.0, 0.94, False), (12.0, 0.94, False), (28.0, 1.0, True),
    ]


def test_native_static_rate_needs_no_schedule():
    sched = BeatRateSchedule(mode="static")
    assert with_native_release(sched, 1.0, 12.0, 16.0) is sched


def test_grid_warp_gets_its_release_once():
    locked = BeatRateSchedule(
        mode="grid_warp",
        segments=[RateSegment(0.0, 0.95, False), RateSegment(2.0, 0.96, False)],
    )
    out = with_native_release(locked, 0.95, 12.0, 16.0)
    assert [(s.at_sec, s.rate, s.ramp) for s in out.segments[-2:]] == [
        (12.0, 0.96, False), (28.0, 1.0, True),
    ]
    assert with_native_release(out, 0.95, 12.0, 16.0) is out


def test_no_release_requested_changes_nothing():
    sched = BeatRateSchedule(mode="static")
    assert with_native_release(sched, 0.9, 12.0, 0.0) is sched


# --- the engine -------------------------------------------------------------

def test_engine_payload_returns_the_deck_to_native_speed():
    engine = LiveEngineBrowser(crossfade_sec=12)
    engine.play([_track("a", genre="soul jazz", bpm=120.0), _track("b", genre="soul jazz", bpm=126.0)])
    payload = engine._phase_lock_payload()
    sched = payload["beat_rate_schedule"]
    assert sched[-1]["rate"] == 1.0 and sched[-1]["ramp"] is True
    assert sched[-1]["at_sec"] == pytest.approx(payload["xfade_sec"] + DEFAULT_TEMPO_RAMP_SEC, abs=0.01)


def test_engine_drifts_on_the_jasmine_jump():
    engine = LiveEngineBrowser(crossfade_sec=12)
    a = _track("a", genre="soul jazz", bpm=79.47)
    b = _track("b", genre="soul jazz", bpm=129.73)
    engine.play([a, b])
    drift, cf, reason = engine._transition_mode(a, b)
    assert (drift, cf, reason) == (True, TEMPO_GAP_CROSSFADE_SEC, "tempo_gap")
    payload = engine._phase_lock_payload()
    assert payload == {"transition_style": "drift", "drift_reason": "tempo_gap"}


def test_engine_genre_drift_keeps_its_long_blend():
    engine = LiveEngineBrowser(crossfade_sec=12)
    a = _track("a", genre="healing", bpm=52.0)
    b = _track("b", genre="healing", bpm=64.0)
    assert engine._transition_mode(a, b) == (True, 24.0, "genre")


def test_a_drift_transition_expects_native_rate_on_the_deck():
    """Otherwise the next crossfade logs a false RATE MISMATCH."""
    engine = LiveEngineBrowser(crossfade_sec=12)
    engine.play([
        _track("a", genre="soul jazz", bpm=79.47),
        _track("b", genre="soul jazz", bpm=129.73),
        _track("c", genre="soul jazz", bpm=125.0),
    ])
    engine._begin_crossfade(engine.playlist[0], engine.playlist[1])
    assert engine._planned_incoming_rate == 1.0


# --- the DJ ---------------------------------------------------------------

def test_the_dj_hears_a_tempo_gap():
    line = _mix_line(
        {"transition_style": "drift", "drift_reason": "tempo_gap"},
        {"bpm": 79.47}, {"bpm": 129.73},
    )
    assert "NOT matched" in line and "79.47" in line and "Do not call it clean" in line


def test_the_dj_hears_the_rate_and_the_pitch():
    line = _mix_line(
        {"transition_style": "smooth_blend", "incoming_rate": 0.94,
         "beat_rate_schedule": [{"at_sec": 0.0, "rate": 0.94, "ramp": False}]},
        {"bpm": 120}, {"bpm": 127.6},
    )
    assert "0.940x" in line and "-6.0% speed" in line and "-1.1 semitones" in line


@pytest.mark.parametrize("pl", [
    {},
    {"transition_style": "drift"},  # a beatless genre: every transition
    {"transition_style": "smooth_blend", "incoming_rate": 1.0},
])
def test_nothing_worth_saying_says_nothing(pl):
    assert _mix_line(pl, {}, {}) == ""


def test_the_prompt_carries_the_set_genre_craft():
    block = _mixing_block("soul jazz")
    assert "MIXING CRAFT (soul jazz)" in block
    assert genres.mixing_guide("soul jazz") in block


def test_set_genre_prefers_the_confirmed_one():
    playlist = [{"genre_folder": "techno"}]
    assert _set_genre({"genre": "soul jazz"}, playlist) == "soul jazz"
    assert _set_genre({}, playlist) == "techno"
    assert _set_genre({}, []) is None
