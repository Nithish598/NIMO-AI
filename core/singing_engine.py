"""
core/singing_engine.py — Public-Domain Nursery Rhymes, Original Song Composer,
Copyright Guard & Pure NumPy/SciPy Melodic Singing Synthesizer for ULTRON.

Additive, CPU-only, zero extra installs (uses existing numpy, scipy, sounddevice):
  - Sample rate: 24 kHz mono int16 (matches ULTRON's speaker format).
  - Real musical pitch synthesis with harmonic timbre, subtle vowel-formant warmth,
    gentle vibrato, legato pitch glide, ADSR envelope (zero clicks), light room echo,
    and bounded memory (max 45s per render ~2.16 MB peak).
  - Honest note: This produces clean pitched melodic singing-synth tones (not neural
    human vocal cloning like DiffSinger/RVC, which requires PyTorch/GPU unavailable on
    Python 3.14 + 8.46 GB Intel UHD 620).
  - Instant cancellation via threading.Event (<100 ms halt on user Stop/interrupt).
  - Copyright audit covers all 20 requested traditional nursery rhymes, strictly separating
    verified public-domain versions from copyrighted songs (Vijay, Tamil cinema, pop hits).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import math
import re
import threading
import time
from typing import Any, Callable, Optional

import numpy as np

SAMPLE_RATE = 24000
MAX_RENDER_SECONDS = 45.0
CHUNK_SAMPLES = 2400  # 100 ms per cancellable output chunk


class SingingState(str, Enum):
    IDLE = "IDLE"
    GENERATING_AUDIO = "GENERATING_AUDIO"
    PLAYING = "PLAYING"
    INTERRUPTED = "INTERRUPTED"
    COMPLETED = "COMPLETED"
    ERROR = "ERROR"


@dataclass
class NoteEvent:
    midi: Optional[int]  # None represents a musical rest
    duration_beats: float
    lyric: str = ""
    velocity: float = 0.85
    confidence: float = 1.0


@dataclass
class RhymeEntry:
    rhyme_id: str
    title: str
    aliases: tuple[str, ...]
    bpm: float
    lyrics_pd: str
    source_note: str
    notes: tuple[NoteEvent, ...]


def midi_to_hz(midi: float) -> float:
    return 440.0 * (2.0 ** ((float(midi) - 69.0) / 12.0))


def _n(midi: Optional[int], beats: float, lyric: str = "", vel: float = 0.85) -> NoteEvent:
    return NoteEvent(midi=midi, duration_beats=float(beats), lyric=lyric, velocity=float(vel))


def _r(beats: float) -> NoteEvent:
    return NoteEvent(midi=None, duration_beats=float(beats))


# ── Complete 20-Rhyme Public-Domain Audit Table ──────────────────────────────────
# Distinguishes traditional public-domain verses/tunes from modern copyrighted recordings.
NURSERY_RHYME_AUDIT: tuple[dict[str, Any], ...] = (
    {"num": 1, "id": "twinkle_twinkle", "title": "Twinkle, Twinkle, Little Star", "pd_status": "public_domain_traditional", "playable": True, "origin": "Jane Taylor (1806); Ah! vous dirai-je, maman (1761)"},
    {"num": 2, "id": "humpty_dumpty", "title": "Humpty Dumpty", "pd_status": "public_domain_traditional", "playable": True, "origin": "Traditional English rhyme (c. 1803)"},
    {"num": 3, "id": "baa_baa_black_sheep", "title": "Baa, Baa, Black Sheep", "pd_status": "public_domain_traditional", "playable": True, "origin": "Traditional (1744); Ah! vous dirai-je, maman melody (1761)"},
    {"num": 4, "id": "mary_had_a_little_lamb", "title": "Mary Had a Little Lamb", "pd_status": "public_domain_traditional", "playable": True, "origin": "Sarah Josepha Hale (1830); traditional melody"},
    {"num": 5, "id": "row_row_row_your_boat", "title": "Row, Row, Row Your Boat", "pd_status": "public_domain_traditional", "playable": True, "origin": "Traditional round (1852)"},
    {"num": 6, "id": "jack_and_jill", "title": "Jack and Jill", "pd_status": "public_domain_traditional", "playable": True, "origin": "Traditional English rhyme (c. 1765)"},
    {"num": 7, "id": "hickory_dickory_dock", "title": "Hickory Dickory Dock", "pd_status": "public_domain_traditional", "playable": True, "origin": "Tommy Thumb's Pretty Song Book (1744)"},
    {"num": 8, "id": "hey_diddle_diddle", "title": "Hey Diddle Diddle", "pd_status": "public_domain_traditional", "playable": False, "origin": "Traditional (c. 1765); modern arrangements may carry separate ©"},
    {"num": 9, "id": "london_bridge", "title": "London Bridge Is Falling Down", "pd_status": "public_domain_traditional", "playable": True, "origin": "Traditional singing game (c. 1744)"},
    {"num": 10, "id": "old_macdonald", "title": "Old MacDonald Had a Farm", "pd_status": "public_domain_traditional", "playable": True, "origin": "Traditional folk song (pre-1917)"},
    {"num": 11, "id": "the_muffin_man", "title": "The Muffin Man", "pd_status": "public_domain_traditional", "playable": False, "origin": "Traditional (c. 1820); melody not yet encoded"},
    {"num": 12, "id": "three_blind_mice", "title": "Three Blind Mice", "pd_status": "public_domain_traditional", "playable": False, "origin": "Thomas Ravenscroft (1609); melody not yet encoded"},
    {"num": 13, "id": "little_miss_muffet", "title": "Little Miss Muffet", "pd_status": "public_domain_traditional", "playable": False, "origin": "Traditional (1805); melody not yet encoded"},
    {"num": 14, "id": "rock_a_bye_baby", "title": "Rock-a-Bye Baby", "pd_status": "public_domain_traditional", "playable": False, "origin": "Traditional lullaby (1765); melody not yet encoded"},
    {"num": 15, "id": "pat_a_cake", "title": "Pat-a-Cake", "pd_status": "public_domain_traditional", "playable": False, "origin": "Traditional clapping rhyme (1698); melody not yet encoded"},
    {"num": 16, "id": "rain_rain_go_away", "title": "Rain, Rain, Go Away", "pd_status": "public_domain_traditional", "playable": True, "origin": "Traditional chant (17th century)"},
    {"num": 17, "id": "this_old_man", "title": "This Old Man", "pd_status": "public_domain_traditional", "playable": False, "origin": "Traditional folk song (1906); melody not yet encoded"},
    {"num": 18, "id": "yankee_doodle", "title": "Yankee Doodle", "pd_status": "public_domain_traditional", "playable": False, "origin": "Traditional (18th century); melody not yet encoded"},
    {"num": 19, "id": "itsy_bitsy_spider", "title": "The Itsy Bitsy Spider", "pd_status": "public_domain_traditional", "playable": False, "origin": "Traditional folk song (early 20th c.); modern arrangements may be ©"},
    {"num": 20, "id": "pop_goes_the_weasel", "title": "Pop Goes the Weasel", "pd_status": "public_domain_traditional", "playable": False, "origin": "Traditional dance tune (1853); melody not yet encoded"},
)


# ── Verified Public-Domain Nursery Rhyme Melody Catalog (10 Classics) ──────────
# MIDI note reference: C4=60, D4=62, E4=64, F4=65, G4=67, A4=69, B4=71, C5=72, D5=74
RHYME_CATALOG: dict[str, RhymeEntry] = {
    "twinkle_twinkle": RhymeEntry(
        rhyme_id="twinkle_twinkle",
        title="Twinkle, Twinkle, Little Star",
        aliases=("twinkle", "twinkle twinkle", "twinkle twinkle little star", "little star"),
        bpm=106.0,
        lyrics_pd=(
            "Twinkle, twinkle, little star, how I wonder what you are! "
            "Up above the world so high, like a diamond in the sky. "
            "Twinkle, twinkle, little star, how I wonder what you are!"
        ),
        source_note="Public-domain text (Jane Taylor, 1806) & traditional melody (1761).",
        notes=(
            _n(60, 1, "Twin-"), _n(60, 1, "kle"), _n(67, 1, "twin-"), _n(67, 1, "kle"),
            _n(69, 1, "lit-"), _n(69, 1, "tle"), _n(67, 2, "star"),
            _n(65, 1, "How"), _n(65, 1, "I"), _n(64, 1, "won-"), _n(64, 1, "der"),
            _n(62, 1, "what"), _n(62, 1, "you"), _n(60, 2, "are"),
            _n(67, 1, "Up"), _n(67, 1, "a-"), _n(65, 1, "bove"), _n(65, 1, "the"),
            _n(64, 1, "world"), _n(64, 1, "so"), _n(62, 2, "high"),
            _n(67, 1, "Like"), _n(67, 1, "a"), _n(65, 1, "dia-"), _n(65, 1, "mond"),
            _n(64, 1, "in"), _n(64, 1, "the"), _n(62, 2, "sky"),
            _n(60, 1, "Twin-"), _n(60, 1, "kle"), _n(67, 1, "twin-"), _n(67, 1, "kle"),
            _n(69, 1, "lit-"), _n(69, 1, "tle"), _n(67, 2, "star"),
            _n(65, 1, "How"), _n(65, 1, "I"), _n(64, 1, "won-"), _n(64, 1, "der"),
            _n(62, 1, "what"), _n(62, 1, "you"), _n(60, 2, "are"),
        ),
    ),
    "baa_baa_black_sheep": RhymeEntry(
        rhyme_id="baa_baa_black_sheep",
        title="Baa, Baa, Black Sheep",
        aliases=("baa baa", "black sheep", "baa baa black sheep"),
        bpm=108.0,
        lyrics_pd=(
            "Baa, baa, black sheep, have you any wool? Yes sir, yes sir, three bags full. "
            "One for the master, and one for the dame, and one for the little boy who lives down the lane."
        ),
        source_note="Public-domain rhyme (1744) & traditional melody (1761).",
        notes=(
            _n(60, 1, "Baa"), _n(60, 1, "baa"), _n(67, 1, "black"), _n(67, 1, "sheep"),
            _n(69, 0.5, "have"), _n(69, 0.5, "you"), _n(69, 0.5, "a-"), _n(69, 0.5, "ny"), _n(67, 2, "wool"),
            _n(65, 1, "Yes"), _n(65, 1, "sir"), _n(64, 1, "yes"), _n(64, 1, "sir"),
            _n(62, 1, "three"), _n(62, 1, "bags"), _n(60, 2, "full"),
            _n(67, 1, "One"), _n(67, 0.5, "for"), _n(67, 0.5, "the"), _n(65, 1, "mas-"), _n(65, 1, "ter"),
            _n(64, 0.5, "and"), _n(64, 0.5, "one"), _n(64, 0.5, "for"), _n(64, 0.5, "the"), _n(62, 2, "dame"),
            _n(67, 0.5, "and"), _n(67, 0.5, "one"), _n(67, 0.5, "for"), _n(67, 0.5, "the"),
            _n(65, 0.5, "lit-"), _n(65, 0.5, "tle"), _n(65, 1, "boy"),
            _n(64, 0.5, "who"), _n(64, 0.5, "lives"), _n(64, 0.5, "down"), _n(64, 0.5, "the"), _n(62, 2, "lane"),
        ),
    ),
    "mary_had_a_little_lamb": RhymeEntry(
        rhyme_id="mary_had_a_little_lamb",
        title="Mary Had a Little Lamb",
        aliases=("mary had a little lamb", "little lamb", "mary lamb"),
        bpm=112.0,
        lyrics_pd=(
            "Mary had a little lamb, little lamb, little lamb. "
            "Mary had a little lamb, whose fleece was white as snow."
        ),
        source_note="Public-domain poem (Sarah Josepha Hale, 1830) & traditional tune.",
        notes=(
            _n(64, 1, "Ma-"), _n(62, 1, "ry"), _n(60, 1, "had"), _n(62, 1, "a"),
            _n(64, 1, "lit-"), _n(64, 1, "tle"), _n(64, 2, "lamb"),
            _n(62, 1, "lit-"), _n(62, 1, "tle"), _n(62, 2, "lamb"),
            _n(64, 1, "lit-"), _n(67, 1, "tle"), _n(67, 2, "lamb"),
            _n(64, 1, "Ma-"), _n(62, 1, "ry"), _n(60, 1, "had"), _n(62, 1, "a"),
            _n(64, 1, "lit-"), _n(64, 1, "tle"), _n(64, 1, "lamb"), _n(64, 1, "whose"),
            _n(62, 1, "fleece"), _n(62, 1, "was"), _n(64, 1, "white"), _n(62, 1, "as"), _n(60, 3, "snow"),
        ),
    ),
    "row_row_row_your_boat": RhymeEntry(
        rhyme_id="row_row_row_your_boat",
        title="Row, Row, Row Your Boat",
        aliases=("row row row your boat", "row your boat", "row boat"),
        bpm=108.0,
        lyrics_pd=(
            "Row, row, row your boat, gently down the stream. "
            "Merrily, merrily, merrily, merrily, life is but a dream."
        ),
        source_note="Public-domain traditional round (c. 1852).",
        notes=(
            _n(60, 1.5, "Row"), _n(60, 1.5, "row"), _n(60, 1.0, "row"), _n(62, 0.5, "your"), _n(64, 1.5, "boat"),
            _n(64, 1.0, "gent-"), _n(62, 0.5, "ly"), _n(64, 1.0, "down"), _n(65, 0.5, "the"), _n(67, 3.0, "stream"),
            _n(72, 0.5, "Mer-"), _n(72, 0.5, "ri-"), _n(72, 0.5, "ly"),
            _n(67, 0.5, "mer-"), _n(67, 0.5, "ri-"), _n(67, 0.5, "ly"),
            _n(64, 0.5, "mer-"), _n(64, 0.5, "ri-"), _n(64, 0.5, "ly"),
            _n(60, 0.5, "mer-"), _n(60, 0.5, "ri-"), _n(60, 0.5, "ly"),
            _n(67, 1.0, "life"), _n(65, 0.5, "is"), _n(64, 1.0, "but"), _n(62, 0.5, "a"), _n(60, 3.0, "dream"),
        ),
    ),
    "humpty_dumpty": RhymeEntry(
        rhyme_id="humpty_dumpty",
        title="Humpty Dumpty",
        aliases=("humpty dumpty", "humpty"),
        bpm=116.0,
        lyrics_pd=(
            "Humpty Dumpty sat on a wall, Humpty Dumpty had a great fall. "
            "All the king's horses and all the king's men, couldn't put Humpty together again."
        ),
        source_note="Public-domain traditional rhyme (c. 1803).",
        notes=(
            _n(64, 1.0, "Hump-"), _n(64, 0.5, "ty"), _n(65, 1.0, "Dump-"), _n(65, 0.5, "ty"),
            _n(67, 1.0, "sat"), _n(69, 0.5, "on"), _n(67, 1.0, "a"), _n(65, 0.5, "wall"),
            _n(64, 1.0, "Hump-"), _n(64, 0.5, "ty"), _n(65, 1.0, "Dump-"), _n(65, 0.5, "ty"),
            _n(67, 1.0, "had"), _n(64, 0.5, "a"), _n(62, 1.0, "great"), _n(60, 0.5, "fall"),
            _n(67, 1.0, "All"), _n(67, 0.5, "the"), _n(69, 1.0, "king's"), _n(67, 0.5, "hor-"), _n(65, 1.0, "ses"),
            _n(64, 0.5, "and"), _n(67, 1.0, "all"), _n(67, 0.5, "the"), _n(65, 1.0, "king's"), _n(64, 0.5, "men"),
            _n(62, 1.0, "couldn't"), _n(62, 0.5, "put"), _n(64, 1.0, "Hump-"), _n(62, 0.5, "ty"),
            _n(65, 1.0, "to-"), _n(64, 0.5, "ge-"), _n(62, 1.0, "ther"), _n(60, 2.0, "again"),
        ),
    ),
    "jack_and_jill": RhymeEntry(
        rhyme_id="jack_and_jill",
        title="Jack and Jill",
        aliases=("jack and jill", "jack jill"),
        bpm=118.0,
        lyrics_pd=(
            "Jack and Jill went up the hill to fetch a pail of water. "
            "Jack fell down and broke his crown, and Jill came tumbling after."
        ),
        source_note="Public-domain traditional rhyme (c. 1765).",
        notes=(
            _n(60, 1.0, "Jack"), _n(60, 0.5, "and"), _n(62, 1.0, "Jill"), _n(62, 0.5, "went"),
            _n(64, 1.0, "up"), _n(64, 0.5, "the"), _n(65, 1.5, "hill"),
            _n(67, 0.5, "to"), _n(67, 1.0, "fetch"), _n(67, 0.5, "a"), _n(69, 1.0, "pail"),
            _n(67, 0.5, "of"), _n(65, 1.0, "wa-"), _n(64, 1.5, "ter"),
            _n(65, 1.0, "Jack"), _n(65, 0.5, "fell"), _n(64, 1.0, "down"), _n(64, 0.5, "and"),
            _n(62, 1.0, "broke"), _n(62, 0.5, "his"), _n(60, 1.5, "crown"),
            _n(64, 0.5, "and"), _n(65, 1.0, "Jill"), _n(64, 0.5, "came"), _n(62, 1.0, "tum-"),
            _n(62, 0.5, "bling"), _n(60, 2.0, "after"),
        ),
    ),
    "london_bridge": RhymeEntry(
        rhyme_id="london_bridge",
        title="London Bridge Is Falling Down",
        aliases=("london bridge", "london bridge is falling down"),
        bpm=116.0,
        lyrics_pd=(
            "London Bridge is falling down, falling down, falling down. "
            "London Bridge is falling down, my fair lady."
        ),
        source_note="Public-domain traditional singing game (c. 1744).",
        notes=(
            _n(67, 1.5, "Lon-"), _n(69, 0.5, "don"), _n(67, 1.0, "Bridge"), _n(65, 1.0, "is"),
            _n(64, 1.0, "fall-"), _n(65, 1.0, "ing"), _n(67, 2.0, "down"),
            _n(62, 1.0, "fall-"), _n(64, 1.0, "ing"), _n(65, 2.0, "down"),
            _n(64, 1.0, "fall-"), _n(65, 1.0, "ing"), _n(67, 2.0, "down"),
            _n(67, 1.5, "Lon-"), _n(69, 0.5, "don"), _n(67, 1.0, "Bridge"), _n(65, 1.0, "is"),
            _n(64, 1.0, "fall-"), _n(65, 1.0, "ing"), _n(67, 2.0, "down"),
            _n(62, 2.0, "my"), _n(67, 2.0, "fair"), _n(64, 1.0, "la-"), _n(60, 3.0, "dy"),
        ),
    ),
    "old_macdonald": RhymeEntry(
        rhyme_id="old_macdonald",
        title="Old MacDonald Had a Farm",
        aliases=("old macdonald", "macdonald", "old mcdonald"),
        bpm=116.0,
        lyrics_pd=(
            "Old MacDonald had a farm, E-I-E-I-O! "
            "And on that farm he had a cow, E-I-E-I-O!"
        ),
        source_note="Public-domain traditional folk song (pre-1917).",
        notes=(
            _n(67, 1.0, "Old"), _n(67, 1.0, "Mac-"), _n(67, 1.0, "Don-"), _n(62, 1.0, "ald"),
            _n(64, 1.0, "had"), _n(64, 1.0, "a"), _n(62, 2.0, "farm"),
            _n(71, 1.0, "E"), _n(71, 1.0, "I"), _n(69, 1.0, "E"), _n(69, 1.0, "I"), _n(67, 3.0, "O"),
            _r(1.0),
            _n(62, 0.5, "And"), _n(67, 1.0, "on"), _n(67, 1.0, "that"), _n(67, 1.0, "farm"),
            _n(62, 1.0, "he"), _n(64, 1.0, "had"), _n(64, 1.0, "a"), _n(62, 2.0, "cow"),
            _n(71, 1.0, "E"), _n(71, 1.0, "I"), _n(69, 1.0, "E"), _n(69, 1.0, "I"), _n(67, 3.0, "O"),
        ),
    ),
    "hickory_dickory_dock": RhymeEntry(
        rhyme_id="hickory_dickory_dock",
        title="Hickory Dickory Dock",
        aliases=("hickory dickory dock", "hickory dickory"),
        bpm=126.0,
        lyrics_pd=(
            "Hickory, dickory, dock, the mouse ran up the clock. "
            "The clock struck one, the mouse ran down, hickory, dickory, dock."
        ),
        source_note="Public-domain traditional rhyme (1744).",
        notes=(
            _n(64, 1.0, "Hick-"), _n(62, 0.5, "o-"), _n(60, 1.0, "ry"), _n(62, 0.5, "dick-"),
            _n(64, 1.0, "o-"), _n(64, 0.5, "ry"), _n(64, 2.0, "dock"),
            _n(65, 0.5, "the"), _n(67, 1.0, "mouse"), _n(67, 0.5, "ran"), _n(67, 1.0, "up"),
            _n(67, 0.5, "the"), _n(67, 2.0, "clock"),
            _n(69, 0.5, "the"), _n(69, 1.0, "clock"), _n(69, 0.5, "struck"), _n(69, 2.0, "one"),
            _n(67, 0.5, "the"), _n(67, 1.0, "mouse"), _n(65, 0.5, "ran"), _n(64, 2.0, "down"),
            _n(64, 1.0, "hick-"), _n(62, 0.5, "o-"), _n(60, 1.0, "ry"), _n(62, 0.5, "dick-"),
            _n(64, 1.0, "o-"), _n(62, 0.5, "ry"), _n(60, 2.5, "dock"),
        ),
    ),
    "rain_rain_go_away": RhymeEntry(
        rhyme_id="rain_rain_go_away",
        title="Rain, Rain, Go Away",
        aliases=("rain rain go away", "rain go away", "rain rain"),
        bpm=110.0,
        lyrics_pd=(
            "Rain, rain, go away, come again another day. "
            "Little children want to play, rain, rain, go away."
        ),
        source_note="Public-domain traditional chant (17th century).",
        notes=(
            _n(67, 1.0, "Rain"), _n(64, 1.0, "rain"), _n(67, 0.5, "go"), _n(67, 0.5, "a-"), _n(64, 1.0, "way"),
            _n(67, 0.5, "come"), _n(67, 0.5, "a-"), _n(69, 0.5, "gain"), _n(67, 0.5, "a-"),
            _n(67, 0.5, "noth-"), _n(64, 0.5, "er"), _n(64, 1.0, "day"),
            _n(67, 0.5, "Lit-"), _n(67, 0.5, "tle"), _n(64, 0.5, "chil-"), _n(64, 0.5, "dren"),
            _n(67, 0.5, "want"), _n(67, 0.5, "to"), _n(64, 1.0, "play"),
            _n(67, 1.0, "rain"), _n(64, 1.0, "rain"), _n(67, 0.5, "go"), _n(67, 0.5, "a-"), _n(64, 2.0, "way"),
        ),
    ),
}


# ── Copyrighted Song / Artist Guard ────────────────────────────────────────────
_COPYRIGHTED_PATTERNS: tuple[tuple[str, str], ...] = (
    # Vijay / Tamil cinema hits (use substring matching; avoid \b after Tamil virama)
    ("arabic kuthu", "energetic"),
    ("halamithi habibo", "energetic"),
    ("vaathi coming", "energetic"),
    ("naa ready", "energetic"),
    ("whistle podu", "energetic"),
    ("ranjithame", "happy"),
    ("jolly o gymkhana", "happy"),
    ("kutti story", "happy"),
    ("aalaporan thamizhan", "energetic"),
    ("selfie pulla", "happy"),
    ("verithanam", "energetic"),
    ("badass", "energetic"),
    ("vijay song", "energetic"),
    ("vijay", "energetic"),
    ("thalapathy", "energetic"),
    ("விஜய்", "energetic"),
    ("தளபதி", "energetic"),
    ("அனிருத்", "energetic"),
    ("anirudh", "energetic"),
    ("ar rahman", "calm"),
    ("a.r. rahman", "calm"),
    ("ilaiyaraaja", "calm"),
    ("ilayaraja", "calm"),
    ("rowdy baby", "energetic"),
    ("enjoy enjaami", "energetic"),
    ("why this kolaveri", "funny"),
    ("kaavaalaa", "energetic"),
    ("hukum", "energetic"),
    ("munbe vaa", "calm"),
    ("kanne kalaimane", "lullaby"),
    ("tamil movie song", "happy"),
    ("cinema song", "happy"),
    ("movie song", "happy"),
    ("படப் பாடல்", "happy"),
    ("சினிமா பாடல்", "happy"),
    # Popular English copyrighted songs / artists
    ("shape of you", "energetic"),
    ("blinding lights", "energetic"),
    ("despacito", "energetic"),
    ("believer", "energetic"),
    ("perfect ed sheeran", "calm"),
    ("someone like you", "sad"),
    ("taylor swift", "happy"),
    ("ed sheeran", "calm"),
    ("justin bieber", "happy"),
    ("adele", "sad"),
    ("bts", "energetic"),
    ("billie eilish", "sad"),
    ("the weeknd", "energetic"),
    ("bruno mars", "happy"),
    ("coldplay", "calm"),
    ("eminem", "energetic"),
    ("drake", "energetic"),
    ("michael jackson", "energetic"),
    ("ariana grande", "happy"),
    ("harry styles", "happy"),
    ("katy perry", "happy"),
    ("famous english song", "happy"),
)


def match_public_domain_rhyme(query: str) -> Optional[RhymeEntry]:
    q = re.sub(r"[^a-z0-9\s]", " ", (query or "").lower())
    q = re.sub(r"\s+", " ", q).strip()
    if not q:
        return None
    if q in RHYME_CATALOG:
        return RHYME_CATALOG[q]
    for entry in RHYME_CATALOG.values():
        if entry.rhyme_id.replace("_", " ") in q:
            return entry
        for alias in entry.aliases:
            if alias in q:
                return entry
    return None


def check_song_copyright(query: str) -> dict[str, Any]:
    """Identify PD nursery rhymes vs copyrighted songs without ever reproducing © lyrics."""
    raw = (query or "").strip()
    low = raw.lower()
    rhyme = match_public_domain_rhyme(raw)
    if rhyme is not None:
        return {
            "status": "public_domain",
            "allowed_lyrics": True,
            "rhyme_id": rhyme.rhyme_id,
            "title": rhyme.title,
            "source_note": rhyme.source_note,
            "message": f"'{rhyme.title}' is a verified public-domain traditional rhyme and can be performed directly.",
        }

    # Check audited-but-not-yet-encoded PD rhymes
    for item in NURSERY_RHYME_AUDIT:
        if item["title"].lower() in low or item["id"].replace("_", " ") in low:
            return {
                "status": "public_domain_unencoded",
                "allowed_lyrics": True,
                "rhyme_id": item["id"],
                "title": item["title"],
                "source_note": item["origin"],
                "message": (
                    f"'{item['title']}' is a traditional public-domain rhyme, though its melody notes "
                    "are not yet encoded in the local synthesizer. I can offer one of the 10 encoded "
                    "classic rhymes or compose a joyful original melody instead."
                ),
            }

    for pat, mood in _COPYRIGHTED_PATTERNS:
        if pat in low:
            alt = compose_original_song(mood=mood, language="ta" if any("\u0b80" <= ch <= "\u0bff" for ch in raw) or "tamil" in low or "vijay" in low else "en")
            return {
                "status": "copyrighted",
                "allowed_lyrics": False,
                "matched_term": pat,
                "recommended_mood": mood,
                "message": (
                    f"'{raw}' appears to be a copyrighted song or artist request. "
                    "I cannot reproduce copyrighted lyrics or claim to perform the original recording. "
                    f"Instead, I can honestly perform an ORIGINAL {mood} song with a similar broad energy and tempo!"
                ),
                "original_alternative": {
                    "title": alt["title"],
                    "mood": alt["mood"],
                    "language": alt["language"],
                    "bpm": alt["bpm"],
                    "lyrics_original": alt["lyrics_original"],
                },
            }

    return {
        "status": "original_recommended",
        "allowed_lyrics": False,
        "recommended_mood": "happy",
        "message": (
            f"I cannot verify public-domain rights for '{raw}'. "
            "To stay honest about copyright, I can sing one of 10 verified public-domain nursery rhymes "
            "or perform a freshly composed original song in Tamil or English."
        ),
    }


def compose_original_song(mood: str = "happy", language: str = "ta", topic: str = "") -> dict[str, Any]:
    """Compose a genuinely original melody (pentatonic / Mohanam / major / minor) + original lyrics."""
    m = (mood or "happy").strip().lower()
    if m not in ("happy", "sad", "energetic", "calm", "lullaby"):
        m = "happy"
    lang = "en" if str(language or "").strip().lower().startswith("en") else "ta"

    # Original motifs inspired by broad tonalities (Mohanam = C-D-E-G-A, natural minor = A-B-C-D-E-F-G)
    if m == "energetic":
        bpm = 132.0
        notes = (
            _n(60, 0.5), _n(64, 0.5), _n(67, 0.5), _n(69, 0.5), _n(72, 1.0), _n(69, 0.5), _n(67, 0.5),
            _n(64, 0.5), _n(67, 0.5), _n(69, 0.5), _n(72, 1.0), _n(74, 0.5), _n(72, 1.0), _r(0.5),
            _n(72, 0.5), _n(69, 0.5), _n(67, 0.5), _n(69, 0.5), _n(72, 1.0), _n(67, 0.5), _n(64, 0.5),
            _n(62, 0.5), _n(64, 0.5), _n(67, 1.0), _n(64, 0.5), _n(62, 0.5), _n(60, 2.0),
        )
        title = "Morning Spark Beat (Original)" if lang == "en" else "காலை தீப்பொறி (சொந்தப் பாடல்)"
        lyrics = (
            "Step up bright, feel the rhythm glow, let the good vibes carry where we go! "
            "Raise your smile, clap along with me, every fresh sunrise sets us free!"
            if lang == "en"
            else "புதிய காலை எழுந்தது பார், உன் சிரிப்பில் உலகம் மின்னுது பார்! "
                 "தைரியமா முன்னாடி நட, வெற்றி வாசல் திறந்தது பார்!"
        )
    elif m == "sad":
        bpm = 76.0
        notes = (
            _n(69, 1.5), _n(67, 0.5), _n(64, 1.5), _n(62, 0.5), _n(60, 2.0), _r(0.5),
            _n(64, 1.0), _n(65, 1.0), _n(64, 1.5), _n(62, 0.5), _n(60, 2.0), _r(0.5),
            _n(67, 1.0), _n(65, 1.0), _n(64, 1.0), _n(62, 1.0), _n(57, 2.5),
        )
        title = "Quiet Rain Window (Original)" if lang == "en" else "மழைத்துளி நினைவு (சொந்தப் பாடல்)"
        lyrics = (
            "Soft drops trace the evening glass, gentle echoes softly pass. "
            "Even clouds drift slow away, making room for brighter day."
            if lang == "en"
            else "மழைத்துளி ஜன்னலில் மெதுவா விழ, அமைதி மனசுல இனிமையா எழ. "
                 "கருமேகம் நகர்ந்து போய்விடும், நாளை விடியல் சிரித்திடும்."
        )
    elif m == "calm" or m == "lullaby":
        bpm = 78.0 if m == "lullaby" else 86.0
        notes = (
            _n(60, 1.0), _n(64, 1.0), _n(67, 1.5), _n(64, 0.5), _n(62, 2.0),
            _n(64, 1.0), _n(67, 1.0), _n(69, 1.5), _n(67, 0.5), _n(64, 2.0),
            _n(65, 1.0), _n(64, 1.0), _n(62, 1.0), _n(60, 3.0),
        )
        title = "Starlight Breeze (Original)" if lang == "en" else "நிலாக் காற்று (சொந்தப் பாடல்)"
        lyrics = (
            "Drift with silver clouds tonight, stars are humming soft and bright. "
            "Close your eyes and rest in peace, gentle moonlight brings release."
            if lang == "en"
            else "நிலாக் காற்று மெதுவா வீசுது, நட்சத்திரம் இனிமையா பாடுது. "
                 "அமைதியா கண்கள் மூடிக்கோ, கனவுல அழகா ஆடிக்கோ."
        )
    else:  # happy
        bpm = 114.0
        notes = (
            _n(60, 0.5), _n(62, 0.5), _n(64, 1.0), _n(67, 1.0), _n(69, 1.0),
            _n(67, 0.5), _n(64, 0.5), _n(62, 1.0), _n(60, 1.5), _r(0.5),
            _n(64, 0.5), _n(67, 0.5), _n(69, 1.0), _n(72, 1.0), _n(69, 1.0),
            _n(67, 0.5), _n(64, 0.5), _n(62, 1.0), _n(60, 2.0),
        )
        title = "Golden Sky Walk (Original)" if lang == "en" else "பொன்னிற வானம் (சொந்தப் பாடல்)"
        lyrics = (
            "Sunbeams dance across the lane, smiling bright after the rain. "
            "Hum a tune and walk ahead, golden joy in steps we tread."
            if lang == "en"
            else "வானவில் சிரிக்குது தோழி, மகிழ்ச்சி பொங்குது பாடி. "
                 "நம்பிக்கை தீபம் ஏற்றிடு, நல்ல நாளைக் கொண்டாடு."
        )

    return {
        "is_original": True,
        "title": title,
        "mood": m,
        "language": lang,
        "topic": (topic or "").strip(),
        "bpm": bpm,
        "lyrics_original": lyrics,
        "notes": notes,
        "source_note": "100% original ULTRON melody & lyrics (no copyrighted melody or text copied).",
    }


def render_notes_pcm16(
    notes: list[NoteEvent] | tuple[NoteEvent, ...],
    *,
    bpm: float = 110.0,
    tempo_scale: float = 1.0,
    sample_rate: int = SAMPLE_RATE,
    vibrato_hz: float = 5.2,
    echo: bool = True,
) -> np.ndarray:
    """Render a sequence of NoteEvents into clean 24 kHz mono int16 melodic singing-synth PCM."""
    eff_bpm = max(40.0, min(220.0, float(bpm) * max(0.45, min(2.2, float(tempo_scale)))))
    sec_per_beat = 60.0 / eff_bpm
    max_samples = int(MAX_RENDER_SECONDS * sample_rate)

    out_chunks: list[np.ndarray] = []
    total_samples = 0
    phase = 0.0
    prev_hz: Optional[float] = None

    for ev in notes:
        dur_s = max(0.03, float(ev.duration_beats) * sec_per_beat)
        n_samp = int(round(dur_s * sample_rate))
        if total_samples + n_samp > max_samples:
            n_samp = max(0, max_samples - total_samples)
        if n_samp <= 0:
            break

        if ev.midi is None:
            out_chunks.append(np.zeros(n_samp, dtype=np.float32))
            prev_hz = None
            total_samples += n_samp
            continue

        target_hz = midi_to_hz(ev.midi)
        t = np.arange(n_samp, dtype=np.float64) / float(sample_rate)

        # Gentle legato glide on first 28 ms when transitioning from an adjacent pitched note
        if prev_hz is not None and abs(target_hz - prev_hz) < prev_hz * 1.1:
            glide_n = min(n_samp, int(0.028 * sample_rate))
            freq = np.full(n_samp, target_hz, dtype=np.float64)
            if glide_n > 1:
                freq[:glide_n] = np.linspace(prev_hz, target_hz, glide_n, dtype=np.float64)
        else:
            freq = np.full(n_samp, target_hz, dtype=np.float64)
        prev_hz = target_hz

        # Subtle natural vibrato on sustained notes (>= 0.28s)
        if dur_s >= 0.28 and vibrato_hz > 0.0:
            vib_ramp = np.clip((t - 0.06) / 0.14, 0.0, 1.0)
            freq = freq * (1.0 + 0.0068 * vib_ramp * np.sin(2.0 * math.pi * vibrato_hz * t))

        # Continuous instantaneous phase integration (zero phase discontinuity!)
        dphase = 2.0 * math.pi * freq / float(sample_rate)
        ph = phase + np.cumsum(dphase)
        phase = float(ph[-1] % (2.0 * math.pi))

        # Warm vowel-like harmonic synthesis (fundamental + soft overtones)
        sig = (
            1.00 * np.sin(ph)
            + 0.42 * np.sin(2.0 * ph)
            + 0.22 * np.sin(3.0 * ph)
            + 0.10 * np.sin(4.0 * ph)
            + 0.04 * np.sin(5.0 * ph)
        )

        # Smooth ADSR envelope to prevent clicks
        att = min(n_samp // 3, int(0.018 * sample_rate))
        rel = min(n_samp // 3, int(0.048 * sample_rate))
        dec = min(max(0, n_samp - att - rel), int(0.055 * sample_rate))
        env = np.full(n_samp, 0.78, dtype=np.float64)
        if att > 0:
            env[:att] = np.linspace(0.0, 1.0, att, dtype=np.float64)
        if dec > 0:
            env[att:att + dec] = np.linspace(1.0, 0.78, dec, dtype=np.float64)
        if rel > 0:
            env[-rel:] = env[-rel:] * np.linspace(1.0, 0.0, rel, dtype=np.float64)

        vel = max(0.2, min(1.0, float(ev.velocity)))
        out_chunks.append((sig * env * vel).astype(np.float32))
        total_samples += n_samp

    if not out_chunks:
        return np.zeros(0, dtype=np.int16)

    mix = np.concatenate(out_chunks)
    if echo and mix.size > int(0.12 * sample_rate):
        delay = int(0.092 * sample_rate)
        padded = np.zeros(mix.size + delay, dtype=np.float32)
        padded[:mix.size] += mix
        padded[delay:] += 0.14 * mix
        mix = padded[:max_samples]

    peak = float(np.max(np.abs(mix))) if mix.size else 0.0
    if peak > 1e-6:
        mix = mix * (0.72 / peak)
    return np.clip(mix * 32767.0, -32768.0, 32767.0).astype(np.int16)


class SingingEngine:
    """Thread-safe cancellable melodic singing playback coordinator."""

    def __init__(self, sample_rate: int = SAMPLE_RATE) -> None:
        self.sample_rate = int(sample_rate)
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._play_thread: Optional[threading.Thread] = None
        self._state = SingingState.IDLE
        self._last_title: str = ""
        self._last_error: str = ""
        self._last_duration_s: float = 0.0

    @property
    def state(self) -> SingingState:
        with self._lock:
            return self._state

    def stop(self) -> dict[str, Any]:
        """Promptly interrupt active melodic singing (<100 ms chunk check)."""
        self._cancel_event.set()
        t = self._play_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=0.35)
        with self._lock:
            if self._state in (SingingState.GENERATING_AUDIO, SingingState.PLAYING):
                self._state = SingingState.INTERRUPTED
            st = self._state.value
        return {"ok": True, "state": st}

    def _play_pcm_worker(
        self,
        pcm16: np.ndarray,
        title: str,
        on_level: Optional[Callable[[float], None]],
        on_speaking: Optional[Callable[[bool], None]],
    ) -> None:
        try:
            import sounddevice as sd
            with self._lock:
                self._state = SingingState.PLAYING
            if on_speaking:
                try:
                    on_speaking(True)
                except Exception:
                    pass
            with sd.OutputStream(samplerate=self.sample_rate, channels=1, dtype="int16", blocksize=CHUNK_SAMPLES) as stream:
                pos = 0
                while pos < pcm16.size and not self._cancel_event.is_set():
                    chunk = pcm16[pos:pos + CHUNK_SAMPLES]
                    stream.write(chunk.reshape(-1, 1))
                    pos += chunk.size
                    if on_level:
                        try:
                            rms = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))
                            on_level(min(1.0, rms / 14000.0))
                        except Exception:
                            pass
            with self._lock:
                self._state = SingingState.INTERRUPTED if self._cancel_event.is_set() else SingingState.COMPLETED
        except Exception as exc:
            with self._lock:
                self._state = SingingState.ERROR
                self._last_error = str(exc)
        finally:
            if on_level:
                try:
                    on_level(0.0)
                except Exception:
                    pass
            if on_speaking:
                try:
                    on_speaking(False)
                except Exception:
                    pass

    def play_notes(
        self,
        notes: list[NoteEvent] | tuple[NoteEvent, ...],
        *,
        bpm: float = 110.0,
        tempo_scale: float = 1.0,
        title: str = "Melody",
        play_audio: bool = True,
        wait: bool = False,
        on_level: Optional[Callable[[float], None]] = None,
        on_speaking: Optional[Callable[[bool], None]] = None,
    ) -> dict[str, Any]:
        if not notes:
            return {"ok": False, "error": "No notes provided to sing."}
        self.stop()
        self._cancel_event.clear()
        with self._lock:
            self._state = SingingState.GENERATING_AUDIO
            self._last_title = title
            self._last_error = ""

        t0 = time.perf_counter()
        pcm = render_notes_pcm16(notes, bpm=bpm, tempo_scale=tempo_scale, sample_rate=self.sample_rate)
        render_ms = (time.perf_counter() - t0) * 1000.0
        dur_s = pcm.size / float(self.sample_rate) if pcm.size else 0.0
        with self._lock:
            self._last_duration_s = round(dur_s, 2)

        if not play_audio:
            with self._lock:
                self._state = SingingState.COMPLETED
            return {
                "ok": True,
                "played": False,
                "title": title,
                "samples": int(pcm.size),
                "duration_s": round(dur_s, 2),
                "render_ms": round(render_ms, 1),
                "state": SingingState.COMPLETED.value,
            }

        th = threading.Thread(
            target=self._play_pcm_worker,
            args=(pcm, title, on_level, on_speaking),
            daemon=True,
            name="ultron-singing-synth",
        )
        self._play_thread = th
        th.start()
        if wait:
            th.join(timeout=dur_s + 2.0)

        return {
            "ok": True,
            "played": True,
            "title": title,
            "duration_s": round(dur_s, 2),
            "render_ms": round(render_ms, 1),
            "bpm_effective": round(bpm * tempo_scale, 1),
            "note_count": len([n for n in notes if n.midi is not None]),
            "state": self.state.value,
            "synthesis_note": "Clean harmonic melodic synthesizer (24 kHz int16); not neural human vocal cloning.",
        }

    def sing_rhyme(self, query: str, *, tempo_scale: float = 1.0, play_audio: bool = False, wait: bool = False) -> dict[str, Any]:
        entry = match_public_domain_rhyme(query)
        if entry is None:
            chk = check_song_copyright(query)
            return {"ok": False, **chk}
        res = self.play_notes(entry.notes, bpm=entry.bpm, tempo_scale=tempo_scale, title=entry.title, play_audio=play_audio, wait=wait)
        res.update({
            "rhyme_id": entry.rhyme_id,
            "lyrics_pd": entry.lyrics_pd,
            "source_note": entry.source_note,
            "status": "public_domain",
            "background_music": bool(play_audio),
        })
        return res

    def sing_original(
        self,
        *,
        mood: str = "happy",
        language: str = "ta",
        topic: str = "",
        tempo_scale: float = 1.0,
        play_audio: bool = False,
        wait: bool = False,
    ) -> dict[str, Any]:
        song = compose_original_song(mood=mood, language=language, topic=topic)
        res = self.play_notes(song["notes"], bpm=song["bpm"], tempo_scale=tempo_scale, title=song["title"], play_audio=play_audio, wait=wait)
        res.update({
            "is_original": True,
            "mood": song["mood"],
            "language": song["language"],
            "lyrics_original": song["lyrics_original"],
            "source_note": song["source_note"],
            "background_music": bool(play_audio),
        })
        return res

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self._state.value,
                "last_title": self._last_title,
                "last_duration_s": self._last_duration_s,
                "last_error": self._last_error,
                "encoded_pd_rhymes": len(RHYME_CATALOG),
                "audited_rhymes_total": len(NURSERY_RHYME_AUDIT),
            }


_SINGING_SINGLETON: Optional[SingingEngine] = None
_SINGING_LOCK = threading.Lock()


def get_singing_engine() -> SingingEngine:
    global _SINGING_SINGLETON
    if _SINGING_SINGLETON is None:
        with _SINGING_LOCK:
            if _SINGING_SINGLETON is None:
                _SINGING_SINGLETON = SingingEngine()
    return _SINGING_SINGLETON
