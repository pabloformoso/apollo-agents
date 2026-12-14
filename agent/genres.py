"""One definition per genre — the single source of truth.

A genre used to live in SIX places across three files: ``BPM_GENRE_RANGES``
and ``GENRE_THEMES`` in both ``main.py`` and ``agent/tools.py``,
``GENRE_STYLE_PROMPTS`` in ``agent/tools.py``, and ``GENRE_NEIGHBOURS`` in
``agent/live_engine.py``. Adding one meant six edits, and five of the six
failures were SILENT:

* no BPM window → the raw detection is stored verbatim, which poisons tempo
  matching for every set that touches the genre
* no theme → artwork falls back to ``abstract`` without a word
* no style prompt → ACE generates off-genre and the take cannot be promoted
* no neighbours → an endless set cannot widen out of it

Only the theme mirror had a parity test, and it caught a real drift on
2026-09-08 — which is the argument for this module rather than against it.

**Why the defaults live in code and not only in the database.** A BPM window
is not user data, it is a decision with consequences: get it wrong and the
whole catalog's tempo matching degrades. It belongs in git history, reviewable
in a PR. And it has to keep working for ``python main.py --build-catalog``,
which runs standalone in Docker with madmom and knows nothing about the web
app's SQLite — worktrees and CI have no database at all.

**Why the database layer exists anyway.** Apollo is meant to be deployable at
home for someone's own music, which means adding a genre has to be possible
from the catalog UI rather than by editing Python. Those additions are that
installation's data, so they live in SQLite and are merged over these
defaults at load time.

The layering matters in one specific way: a default corrected here reaches
every installation on the next update. Seeding the database instead would
freeze today's values into every install forever, and a wrong BPM window
would never get fixed.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Callable

# ---------------------------------------------------------------------------
# Mixing craft — how a genre is mixed, for the engine AND the DJ
# ---------------------------------------------------------------------------
#
# One entry feeds two readers, which is the point: the live engine enforces
# the numbers, and the live DJ's prompt carries the ``guide`` rendered FROM
# the same numbers, so what the model is told and what the engine does
# cannot disagree.
#
# ``sync``: ``"beatmatch"`` tempo-matches the incoming deck through the blend
# and returns it to native speed afterwards; ``"drift"`` never touches tempo
# (one long native-speed blend — the beatless genres, whose BPMs are
# detection artefacts).
#
# ``max_stretch``: the largest speed change the engine will apply, as a
# fraction. Past it the transition degrades to a native-speed blend instead.
# The browser deck changes speed with ``playbackRate``, which does NOT keep
# pitch: 6 % is a semitone, and 1/1.5 (the old hard limit) is a fifth — that
# is what 'Whispered Jasmine' sounded like for its whole length (2026-12-13).
#
# ``max_bpm_step``: how far apart consecutive tracks should sit. Advice to the
# DJ today; the pickers will weigh it later.
#
# ``crossfade_sec``: the blend length for a drift genre (``None`` = engine
# default).

_GUIDE_BEATLESS = (
    "Beatless material: there is no pulse to match, so the engine never "
    "changes tempo here. Every transition is a long native-speed blend "
    "(drift). BPM numbers in this genre are detection artefacts: ignore "
    "them when choosing. Choose the next track by mood, key (same or "
    "adjacent Camelot) and density, and never jump energy; a calm set "
    "should feel like one continuous breath."
)

_GUIDE_SWUNG = (
    "Live-played, swung grooves. The engine tempo-matches the incoming "
    "track only within +/-{max_stretch_pct}% and brings it back to its "
    "native speed {release_sec} s after the blend; past that it blends at "
    "native speed without matching, and the two grooves will rub. Speed "
    "changes also shift pitch (about one semitone per 6%). Keep consecutive "
    "tracks within ~{max_bpm_step} BPM. To move tempo further, walk there "
    "in steps over several tracks or use a bridge track. Lift energy with "
    "key, instrumentation and density, never with a 30-50 BPM jump."
)

_GUIDE_FOUR_ON_FLOOR = (
    "Four-on-the-floor dance music. The engine locks the incoming track "
    "bar by bar within +/-{max_stretch_pct}% and brings it back to its "
    "native speed {release_sec} s after the blend; past that it cannot "
    "beatmatch and the transition becomes a native-speed blend with "
    "clashing kicks. Keep consecutive tracks within ~{max_bpm_step} BPM "
    "(1-2 BPM is ideal) and move tempo gradually across tracks. Prefer the "
    "same or an adjacent Camelot key. Energy changes come from track "
    "choice and the drop, not from tempo jumps."
)

_GUIDE_GENERIC = (
    "The engine tempo-matches within +/-{max_stretch_pct}% and returns to "
    "native speed {release_sec} s after the blend; past that it blends "
    "without matching. Keep consecutive tracks within ~{max_bpm_step} BPM "
    "and move tempo gradually."
)

_MIX_BEATLESS: dict[str, Any] = {
    "sync": "drift",
    "max_stretch": 0.0,
    "max_bpm_step": None,
    "crossfade_sec": 24.0,
    "guide": _GUIDE_BEATLESS,
}
_MIX_SWUNG: dict[str, Any] = {
    "sync": "beatmatch",
    "max_stretch": 0.08,
    "max_bpm_step": 10,
    "crossfade_sec": None,
    "guide": _GUIDE_SWUNG,
}
_MIX_FOUR_ON_FLOOR: dict[str, Any] = {
    "sync": "beatmatch",
    "max_stretch": 0.06,
    "max_bpm_step": 6,
    "crossfade_sec": None,
    "guide": _GUIDE_FOUR_ON_FLOOR,
}

#: What a genre WITHOUT a ``mixing`` entry gets — an installation-added genre
#: today, since the catalog UI cannot set one yet. Conservative on purpose: a
#: beatmatch with the swung window, never the old +/-50 %.
DEFAULT_MIXING: dict[str, Any] = {
    "sync": "beatmatch",
    "max_stretch": 0.08,
    "max_bpm_step": 10,
    "crossfade_sec": None,
    "guide": _GUIDE_GENERIC,
}

MIXING_SYNC_MODES = frozenset({"beatmatch", "drift"})


#: Shipped genres. Each entry is complete by construction — the test suite
#: refuses a partial one, because a partial genre is exactly the silent
#: failure this module exists to prevent.
#:
#: ``bpm``: one octave wide (``hi == 2 * lo``) wherever the material is slow
#: or beatless; librosa reads drones and pads at 2-4x their real pulse, and
#: the window drives the octave ladder that corrects it. Older entries
#: predate that rule and are left as they are — changing a window silently
#: re-tags a catalog.
#:
#: ``neighbours``: which genres may stand in when a set has exhausted its
#: own. Declared, never inferred from tempo — a soul jazz entry stored at
#: 165 BPM matched a 164 BPM synthware track and put techno on a live
#: meditation broadcast (2026-09-07). Written symmetrically; the test suite
#: enforces it.
GENRE_DEFAULTS: dict[str, dict[str, Any]] = {
    "aural": {
        "bpm": (48, 96),
        "theme": {
            "artwork_style": 'abstract',
            "title_color": '#8FD8F0',
            "title_stroke_color": '#07202C',
            "bg_color": [6, 16, 26],
            "waveform_color": [143, 216, 240],
            "particle_color": [190, 232, 248],
            "bg_darken": 0.8,
        },
        # 2026-09-25 — modelled on Polarity's Bitwig Grid patch "My Soundscape
        # for Sleeping at the Edge of the Universe" (youtu.be/fsxvm6W4EoY),
        # each phrase standing for one part of the patch: filtered white/pink
        # noise; sine and saw oscillators moved by slow S/H LFOs; Dice/Chance
        # triggers through a pitch quantizer; ±12 st pitch shift; the wall of
        # all-pass delays. The Grid's own words ("S/H", "all-pass") mean
        # nothing to ACE, so the template names the SOUND each part makes.
        # 266 chars: the caption ceiling is 512 with the user's words after it.
        "style_prompt": (
            'generative beatless deep-space ambient: soft filtered noise beds, '
            'slow drifting sine and saw drones, sparse random bell-like notes '
            'in a minor scale, octave shimmer, long diffuse reverb tails, '
            'faint distant signals drifting in and out, no drums, sleepy and '
            'mysterious'
        ),
        "neighbours": frozenset(['chillout', 'healing', 'lofi - ambient']),
        "mixing": _MIX_BEATLESS,
    },
    "chillout": {
        "bpm": (60, 120),
        "theme": {
            "artwork_style": 'organic-zen',
            "title_color": '#DCE7E3',
            "title_stroke_color": '#2F4440',
            "bg_color": [14, 20, 19],
            "waveform_color": [150, 190, 180],
            "particle_color": [180, 215, 205],
            "bg_darken": 0.85,
            "title_font_size": 36,
        },
        "style_prompt": (
            'downtempo chillout: relaxed broken beat, mellow synth pads, soft '
            'bass, airy and melodic'
        ),
        "neighbours": frozenset(['aural', 'cocktail house', 'healing', 'lofi - ambient', 'soul jazz']),
        "mixing": _MIX_BEATLESS,
    },
    "cocktail house": {
        "bpm": (102, 126),
        "theme": {
            "artwork_style": 'deep-house-neon',
            "title_color": '#E8B86C',
            "title_stroke_color": '#3A1F1A',
            "bg_color": [22, 10, 16],
            "waveform_color": [232, 184, 108],
            "particle_color": [255, 210, 140],
            "bg_darken": 0.75,
            "title_font_size": 32,
        },
        "style_prompt": (
            'cocktail lounge house: laid-back nu-disco groove, brushed '
            'percussion, warm Rhodes and muted guitar, sophisticated and '
            'unhurried'
        ),
        "neighbours": frozenset(['chillout', 'deep house', 'soul jazz']),
        "mixing": _MIX_SWUNG,
    },
    "cyberpunk": {
        "bpm": (120, 160),
        "theme": {
            "artwork_style": 'dark-techno',
            "title_color": '#00FF88',
            "title_stroke_color": '#004422',
            "bg_color": [8, 8, 14],
            "waveform_color": [0, 255, 136],
            "particle_color": [0, 200, 100],
            "bg_darken": 0.75,
            "title_font_size": 32,
        },
        "style_prompt": (
            'cyberpunk electronic: gritty synth arpeggios, distorted bass, '
            'industrial percussion, neon-noir and menacing'
        ),
        "neighbours": frozenset(['synthware', 'techno']),
        "mixing": _MIX_FOUR_ON_FLOOR,
    },
    "deep house": {
        "bpm": (115, 135),
        "theme": {
            "artwork_style": 'deep-house-neon',
            "title_color": '#6A5AFF',
            "title_stroke_color": '#1A0A3E',
            "bg_color": [12, 8, 28],
            "waveform_color": [106, 90, 255],
            "particle_color": [140, 120, 255],
            "bg_darken": 0.7,
            "title_font_size": 32,
        },
        "style_prompt": (
            'deep house: rolling four-on-the-floor kick, warm sub bass, '
            'smooth pad chords, subtle percussion, hypnotic late-night groove'
        ),
        "neighbours": frozenset(['cocktail house', 'synthware', 'techno']),
        "mixing": _MIX_FOUR_ON_FLOOR,
    },
    "healing": {
        "bpm": (50, 100),
        "theme": {
            "artwork_style": 'healing-aura',
            "title_color": '#9FE0D0',
            "title_stroke_color": '#0C2A2A',
            "bg_color": [8, 18, 22],
            "waveform_color": [159, 224, 208],
            "particle_color": [200, 240, 230],
            "bg_darken": 0.85,
            "video_bg_darken": 0.45,
            "title_font_size": 32,
        },
        "style_prompt": (
            'healing meditation music: slow binaural drones, breathy flutes '
            'and soft chimes, long reverb tails, no percussion, deeply calm '
            'and spacious'
        ),
        "neighbours": frozenset(['aural', 'chillout', 'lofi - ambient']),
        "mixing": _MIX_BEATLESS,
    },
    "lofi": {
        "bpm": (60, 110),
        "theme": {
            "artwork_style": 'anime',
            "title_color": '#E8D5B7',
            "title_stroke_color": '#5C4A32',
            "bg_color": [18, 15, 12],
            "waveform_color": [180, 160, 130],
            "particle_color": [200, 180, 150],
            "bg_darken": 0.85,
            "title_font_size": 36,
        },
        "style_prompt": (
            'lo-fi ambient: warm tape saturation, soft dusty drums, mellow '
            'jazz-tinged chords, gentle vinyl crackle, unhurried and hazy'
        ),
        "neighbours": frozenset(),
        "mixing": _MIX_SWUNG,
    },
    "lofi - ambient": {
        "bpm": (60, 110),
        "theme": {
            "artwork_style": 'anime',
            "title_color": '#E8D5B7',
            "title_stroke_color": '#5C4A32',
            "bg_color": [18, 15, 12],
            "waveform_color": [180, 160, 130],
            "particle_color": [200, 180, 150],
            "bg_darken": 0.85,
            "title_font_size": 36,
        },
        "style_prompt": (
            'lo-fi ambient: warm tape saturation, soft dusty drums, mellow '
            'jazz-tinged chords, gentle vinyl crackle, unhurried and hazy'
        ),
        "neighbours": frozenset(['aural', 'chillout', 'healing']),
        "mixing": _MIX_BEATLESS,
    },
    "soul jazz": {
        "bpm": (75, 140),
        "theme": {
            "artwork_style": 'organic-zen',
            "title_color": '#D98E3B',
            "title_stroke_color": '#2A140A',
            "bg_color": [20, 12, 8],
            "waveform_color": [217, 142, 59],
            "particle_color": [240, 180, 100],
            "bg_darken": 0.8,
            "title_font_size": 32,
        },
        "style_prompt": (
            'soul jazz: live drums with brushes, upright bass walking lines, '
            'Rhodes and Hammond organ, muted trumpet or sax, smoky and warm'
        ),
        "neighbours": frozenset(['chillout', 'cocktail house']),
        "mixing": _MIX_SWUNG,
    },
    "synthware": {
        "bpm": (85, 170),
        "theme": {
            "artwork_style": 'dark-techno',
            "title_color": '#F45BD0',
            "title_stroke_color": '#1A0322',
            "bg_color": [18, 4, 24],
            "waveform_color": [244, 91, 208],
            "particle_color": [120, 240, 232],
            "bg_darken": 0.4,
        },
        "style_prompt": (
            'retro synth electro: analog synth leads, acid bassline, crisp '
            'electro drums, glitch artefacts and tape hiss, neon and driving'
        ),
        "neighbours": frozenset(['cyberpunk', 'deep house', 'techno']),
        "mixing": _MIX_FOUR_ON_FLOOR,
    },
    "techno": {
        "bpm": (120, 160),
        "theme": {
            "artwork_style": 'dark-techno',
            "title_color": '#FF1744',
            "title_stroke_color": '#4A0010',
            "bg_color": [5, 2, 8],
            "waveform_color": [255, 23, 68],
            "particle_color": [255, 50, 80],
            "bg_darken": 0.85,
            "title_font_size": 32,
        },
        "style_prompt": (
            'techno: driving four-on-the-floor kick, hypnotic sequenced '
            'synths, industrial textures, relentless and dark'
        ),
        "neighbours": frozenset(['cyberpunk', 'deep house', 'synthware']),
        "mixing": _MIX_FOUR_ON_FLOOR,
    },
}


# ---------------------------------------------------------------------------
# Layer 2 — genres added by this installation
# ---------------------------------------------------------------------------

#: Set by the web layer at import time to a callable returning the same
#: shape as ``GENRE_DEFAULTS``.
#:
#: A callable rather than an import because the dependency only runs one
#: way: ``main.py`` and ``agent/`` must keep working with no database at
#: all. ``python main.py --build-catalog`` runs standalone in Docker, and
#: worktrees and CI have no ``apollo.db`` — so this stays ``None`` there and
#: the defaults are the whole answer.
_db_loader: Callable[[], dict[str, dict[str, Any]]] | None = None


def register_loader(loader: Callable[[], dict[str, dict[str, Any]]] | None) -> None:
    """Install (or clear) the source of installation-added genres."""
    global _db_loader
    _db_loader = loader


def all_genres() -> dict[str, dict[str, Any]]:
    """Defaults with this installation's additions merged over them.

    Merged per FIELD, not per genre: an installation that only overrides a
    BPM window keeps the shipped theme and style prompt. Replacing whole
    entries would mean the UI had to re-supply everything to change one
    number, and a half-filled override is the silent-failure case again.

    A loader that raises is ignored, deliberately loudly in the log but not
    fatally: a broken database must not take the CLI down with it, since the
    defaults alone are a working configuration.
    """
    merged: dict[str, dict[str, Any]] = {g: dict(d) for g, d in GENRE_DEFAULTS.items()}
    if _db_loader is None:
        return merged
    try:
        added = _db_loader()
    except Exception as exc:  # noqa: BLE001 — see docstring
        print(f"[genres] installation genres unavailable, using defaults: {exc}", flush=True)
        return merged
    for name, entry in (added or {}).items():
        key = (name or "").strip().lower()
        if not key:
            continue
        base = merged.get(key, {})
        merged[key] = {**base, **{k: v for k, v in entry.items() if v is not None}}
    return merged


# ---------------------------------------------------------------------------
# Views — the shapes the rest of the codebase already speaks
# ---------------------------------------------------------------------------
#
# Each returns a fresh dict, so a caller mutating what it got cannot
# reach back into the definitions. The old module-level constants derive
# from these, which is what keeps 40-odd call sites unchanged.


def bpm_ranges() -> dict[str, tuple[int, int]]:
    return {
        g: tuple(d["bpm"])  # type: ignore[misc]
        for g, d in all_genres().items()
        if d.get("bpm")
    }


def themes() -> dict[str, dict[str, Any]]:
    return {
        g: dict(d["theme"]) for g, d in all_genres().items() if d.get("theme")
    }


def style_prompts() -> dict[str, str]:
    return {
        g: d["style_prompt"]
        for g, d in all_genres().items()
        if d.get("style_prompt")
    }


def neighbours() -> dict[str, frozenset[str]]:
    """Adjacency, with any asymmetry an installation introduced repaired.

    A UI that adds "my ambient" as a neighbour of healing cannot be
    expected to also edit healing. Left one-way, widening would work in one
    direction only — a set anchored on healing could reach the new genre
    while one anchored there could never come back, which is exactly the
    one-way door that put techno on a meditation stream.
    """
    out: dict[str, set[str]] = {
        g: set(d.get("neighbours") or ()) for g, d in all_genres().items()
    }
    for genre, ns in list(out.items()):
        for n in ns:
            out.setdefault(n, set()).add(genre)
    return {g: frozenset(ns) for g, ns in out.items() if ns}


def mixing() -> dict[str, dict[str, Any]]:
    """Every genre's mixing profile, with the defaults filled in per key."""
    return {
        g: {**DEFAULT_MIXING, **(d.get("mixing") or {})}
        for g, d in all_genres().items()
    }


def mixing_for(genre: str | None) -> dict[str, Any]:
    """The mixing profile for one genre; ``DEFAULT_MIXING`` when unknown."""
    key = (genre or "").strip().lower()
    entry = all_genres().get(key, {}).get("mixing") if key else None
    return {**DEFAULT_MIXING, **(entry or {})}


def mixing_guide(genre: str | None, release_sec: float = 16.0) -> str:
    """The DJ-facing craft paragraph for ``genre``, rendered from its numbers.

    Rendered, not written per genre, so the figure the model reads is the
    figure the engine applies.
    """
    m = mixing_for(genre)
    return str(m["guide"]).format(
        max_stretch_pct=round(float(m["max_stretch"] or 0) * 100),
        max_bpm_step=m["max_bpm_step"] if m["max_bpm_step"] is not None else "-",
        release_sec=int(round(release_sec)),
    )


def is_defined(genre: str) -> bool:
    """Whether ``genre`` has a COMPLETE definition.

    Complete means all four fields. A partial one is the failure this
    module exists to prevent, so callers can screen for it instead of
    discovering it as off-genre audio or missing artwork.
    """
    d = all_genres().get((genre or "").strip().lower())
    if not d:
        return False
    return all(d.get(k) for k in ("bpm", "theme", "style_prompt", "neighbours"))


def missing_fields(genre: str) -> list[str]:
    """Which of the four fields ``genre`` lacks. Empty means complete."""
    d = all_genres().get((genre or "").strip().lower())
    if not d:
        return ["bpm", "theme", "style_prompt", "neighbours"]
    return [k for k in ("bpm", "theme", "style_prompt", "neighbours") if not d.get(k)]


# ---------------------------------------------------------------------------
# Live views of the four legacy names
# ---------------------------------------------------------------------------


class _LiveMapping(Mapping):
    """A read-only dict-alike that resolves from the definitions on access.

    This is what lets ``BPM_GENRE_RANGES`` and friends keep their names and
    their ~40 call sites while gaining two properties they did not have:
    one definition behind all of them, and visibility of a genre this
    installation added after the process started. A constant built at import
    time would need a restart to see a genre added from the catalog UI —
    which is the whole feature.

    Read-only on purpose. These used to be plain dicts, so a caller could
    have mutated one and silently reconfigured the process; ``Mapping``
    turns that into a TypeError at the point of the mistake.

    Recomputed per access rather than cached. There are eleven entries and a
    handful of dict merges, against a catalog build that spends a minute per
    track — and a cache would need invalidating from the UI, which is a
    staleness bug waiting for the day someone adds a genre and it does not
    appear.
    """

    __slots__ = ("_producer", "_label")

    def __init__(self, producer: Callable[[], dict], label: str) -> None:
        self._producer = producer
        self._label = label

    def __getitem__(self, key):
        return self._producer()[key]

    def __iter__(self):
        return iter(self._producer())

    def __len__(self) -> int:
        return len(self._producer())

    def __repr__(self) -> str:
        return f"<{self._label} {dict(self._producer())!r}>"


BPM_RANGES = _LiveMapping(bpm_ranges, "BPM_RANGES")
THEMES = _LiveMapping(themes, "THEMES")
STYLE_PROMPTS = _LiveMapping(style_prompts, "STYLE_PROMPTS")
NEIGHBOURS = _LiveMapping(neighbours, "NEIGHBOURS")
MIXING = _LiveMapping(mixing, "MIXING")
