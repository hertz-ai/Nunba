"""
piper_tts.py - Piper TTS integration for Nunba

Provides local, CPU-based text-to-speech using Piper TTS.
Converts text responses to audio without requiring GPU or internet.

Piper TTS: https://github.com/rhasspy/piper
"""
import hashlib
import logging
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import wave
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger('NunbaPiperTTS')

# Voice presets - common Piper voices
VOICE_PRESETS = {
    "en_US-amy-medium": {
        "name": "Amy (US English)",
        "language": "en_US",
        "quality": "medium",
        "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx.json",
        "size_mb": 63,
        # A voice's gender, where it is known: voice_for_lang picks the
        # avatar's (#123).  The voices without one have none recorded yet.
        "gender": "female",
    },
    "en_US-lessac-medium": {
        "name": "Lessac (US English)",
        "language": "en_US",
        "quality": "medium",
        "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json",
        "size_mb": 63,
        "gender": "female",
    },
    "en_GB-alan-medium": {
        "name": "Alan (British English)",
        "language": "en_GB",
        "quality": "medium",
        "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_GB/alan/medium/en_GB-alan-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_GB/alan/medium/en_GB-alan-medium.onnx.json",
        "size_mb": 63,
        "gender": "male",
    },
    "en_US-libritts-high": {
        "name": "LibriTTS (US English, High Quality)",
        "language": "en_US",
        "quality": "high",
        "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/libritts/high/en_US-libritts-high.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/libritts/high/en_US-libritts-high.onnx.json",
        "size_mb": 75
    },
    # ── Cross-platform voice coverage via rhasspy/piper-voices ──────────
    # Every entry below is a .onnx + .onnx.json pair that runs identically
    # on Windows / macOS / Linux with NO GPU, NO system-installed voice,
    # and NO VRAM contention with the main LLM.  Portable CPU TTS — the
    # answer to "voice should work across every device regardless of OS".
    # Voices installed on demand (first use per language) so the bundled
    # installer stays small.  ~10-65 MB cached per language once used.
    #
    # ── Indic-language Piper voices (CPU fallback for the "fallback
    #     shd always be available" constraint, 2026-05-27).
    # As of voices.json on rhasspy/piper-voices @ main, the available
    # Indic coverage is: hi (pratham/priyamvada/rohan), ml (arjun/
    # meera), te (maya/padmavathi/venkatesh), ur (fasih).  Picking one
    # voice per language — medium quality, ~63 MB each — gives every
    # user on every OS a CPU-runnable fallback without needing GPU.
    # Indic Parler / MMS-TTS remain the quality tier when VRAM allows.
    #
    # Still genuinely absent from rhasspy/piper-voices (verified
    # against voices.json 2026-05-27): ta (Tamil), bn (Bengali), gu
    # (Gujarati), kn (Kannada), mr (Marathi), or (Odia), pa (Punjabi),
    # as (Assamese).  For those, _LANG_CAPABLE_BACKENDS keeps
    # indic_parler / chatterbox_ml / mms_tts as the fallback path, and
    # _publish_lang_unsupported emits a WAMP toast when no engine fits
    # the hardware so the UI shows a text-only badge instead of
    # mumbling wrong-language audio.
    #
    # A downloaded 15-byte "Entry not found" stub previously caused
    # PiperVoice.load to crash with `Expecting value: line 1 column 1`.
    # Do NOT re-add ta_IN-pavithra-medium without verifying the URL
    # returns a real .onnx (>1MB) — the original 404 still stands.
    "ne_NP-google-medium": {
        "name": "Google (Nepali)",
        "language": "ne_NP", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/ne/ne_NP/google/medium/ne_NP-google-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/ne/ne_NP/google/medium/ne_NP-google-medium.onnx.json",
        "size_mb": 35,
    },
    "ar_JO-kareem-medium": {
        "name": "Kareem (Arabic)",
        "language": "ar_JO", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/ar/ar_JO/kareem/medium/ar_JO-kareem-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/ar/ar_JO/kareem/medium/ar_JO-kareem-medium.onnx.json",
        "size_mb": 35,
    },
    "zh_CN-huayan-medium": {
        "name": "Huayan (Mandarin Chinese)",
        "language": "zh_CN", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/zh/zh_CN/huayan/medium/zh_CN-huayan-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/zh/zh_CN/huayan/medium/zh_CN-huayan-medium.onnx.json",
        "size_mb": 35,
    },
    "vi_VN-vivos-x_low": {
        "name": "VIVOS (Vietnamese)",
        "language": "vi_VN", "quality": "x_low", "sample_rate": 16000,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/vi/vi_VN/vivos/x_low/vi_VN-vivos-x_low.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/vi/vi_VN/vivos/x_low/vi_VN-vivos-x_low.onnx.json",
        "size_mb": 10,
    },
    "es_ES-davefx-medium": {
        "name": "Davefx (Spanish)",
        "language": "es_ES", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_ES/davefx/medium/es_ES-davefx-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_ES/davefx/medium/es_ES-davefx-medium.onnx.json",
        "size_mb": 63,
    },
    "fr_FR-siwis-medium": {
        "name": "Siwis (French)",
        "language": "fr_FR", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR/siwis/medium/fr_FR-siwis-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR/siwis/medium/fr_FR-siwis-medium.onnx.json",
        "size_mb": 63,
    },
    "de_DE-thorsten-medium": {
        "name": "Thorsten (German)",
        "language": "de_DE", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/medium/de_DE-thorsten-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/medium/de_DE-thorsten-medium.onnx.json",
        "size_mb": 63,
    },
    "it_IT-riccardo-x_low": {
        "name": "Riccardo (Italian)",
        "language": "it_IT", "quality": "x_low", "sample_rate": 16000,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/it/it_IT/riccardo/x_low/it_IT-riccardo-x_low.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/it/it_IT/riccardo/x_low/it_IT-riccardo-x_low.onnx.json",
        "size_mb": 10,
    },
    "pt_BR-faber-medium": {
        "name": "Faber (Brazilian Portuguese)",
        "language": "pt_BR", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR/faber/medium/pt_BR-faber-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR/faber/medium/pt_BR-faber-medium.onnx.json",
        "size_mb": 63,
    },
    "nl_NL-mls-medium": {
        "name": "MLS (Dutch)",
        "language": "nl_NL", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/nl/nl_NL/mls/medium/nl_NL-mls-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/nl/nl_NL/mls/medium/nl_NL-mls-medium.onnx.json",
        "size_mb": 63,
    },
    "pl_PL-mc_speech-medium": {
        "name": "MC Speech (Polish)",
        "language": "pl_PL", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/pl/pl_PL/mc_speech/medium/pl_PL-mc_speech-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/pl/pl_PL/mc_speech/medium/pl_PL-mc_speech-medium.onnx.json",
        "size_mb": 63,
    },
    "ru_RU-ruslan-medium": {
        "name": "Ruslan (Russian)",
        "language": "ru_RU", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/ruslan/medium/ru_RU-ruslan-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/ruslan/medium/ru_RU-ruslan-medium.onnx.json",
        "size_mb": 63,
    },
    "tr_TR-dfki-medium": {
        "name": "DFKI (Turkish)",
        "language": "tr_TR", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/tr/tr_TR/dfki/medium/tr_TR-dfki-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/tr/tr_TR/dfki/medium/tr_TR-dfki-medium.onnx.json",
        "size_mb": 63,
    },
    "sv_SE-nst-medium": {
        "name": "NST (Swedish)",
        "language": "sv_SE", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/sv/sv_SE/nst/medium/sv_SE-nst-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/sv/sv_SE/nst/medium/sv_SE-nst-medium.onnx.json",
        "size_mb": 63,
    },
    "hu_HU-anna-medium": {
        "name": "Anna (Hungarian)",
        "language": "hu_HU", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/hu/hu_HU/anna/medium/hu_HU-anna-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/hu/hu_HU/anna/medium/hu_HU-anna-medium.onnx.json",
        "size_mb": 63,
    },
    "uk_UA-ukrainian_tts-medium": {
        "name": "Ukrainian TTS (Ukrainian)",
        "language": "uk_UA", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/uk/uk_UA/ukrainian_tts/medium/uk_UA-ukrainian_tts-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/uk/uk_UA/ukrainian_tts/medium/uk_UA-ukrainian_tts-medium.onnx.json",
        "size_mb": 63,
    },
    # ── Indic CPU fallback voices (2026-05-27) ────────────────────────
    "hi_IN-pratham-medium": {
        "name": "Pratham (Hindi)",
        "language": "hi_IN", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/hi/hi_IN/pratham/medium/hi_IN-pratham-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/hi/hi_IN/pratham/medium/hi_IN-pratham-medium.onnx.json",
        "size_mb": 63,
    },
    "ml_IN-arjun-medium": {
        "name": "Arjun (Malayalam)",
        "language": "ml_IN", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/ml/ml_IN/arjun/medium/ml_IN-arjun-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/ml/ml_IN/arjun/medium/ml_IN-arjun-medium.onnx.json",
        "size_mb": 63,
    },
    "te_IN-maya-medium": {
        "name": "Maya (Telugu)",
        "language": "te_IN", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/te/te_IN/maya/medium/te_IN-maya-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/te/te_IN/maya/medium/te_IN-maya-medium.onnx.json",
        "size_mb": 63,
    },
    "ur_PK-fasih-medium": {
        "name": "Fasih (Urdu)",
        "language": "ur_PK", "quality": "medium", "sample_rate": 22050,
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/ur/ur_PK/fasih/medium/ur_PK-fasih-medium.onnx",
        "config_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/ur/ur_PK/fasih/medium/ur_PK-fasih-medium.onnx.json",
        "size_mb": 63,
    },
}

DEFAULT_VOICE = "en_US-amy-medium"


# Language-code → voice-id map.  Single source of truth — keep in sync
# with VOICE_PRESETS above.  Cross-platform: a Piper .onnx voice runs
# identically on Windows / macOS / Linux with zero system-voice dep.
#
# Languages NOT in this map have no upstream Piper voice — as of
# rhasspy/piper-voices voices.json @ 2026-05-27, the still-missing
# Indic set is: ta (Tamil), bn (Bengali), gu (Gujarati), kn (Kannada),
# mr (Marathi), or (Odia), pa (Punjabi), as (Assamese).  For those,
# _LANG_CAPABLE_BACKENDS keeps indic_parler / chatterbox_ml / mms_tts
# as the fallback path; never falls back to the English DEFAULT_VOICE
# for the wrong language (see voice_for_lang docstring +
# tts_engine._LazyPiper.synthesize).
LANG_TO_VOICE: dict[str, str] = {
    'en':    'en_US-amy-medium',
    'en_US': 'en_US-amy-medium',
    'en_GB': 'en_GB-alan-medium',
    'ne':    'ne_NP-google-medium',
    'ne_NP': 'ne_NP-google-medium',
    'ar':    'ar_JO-kareem-medium',
    'ar_JO': 'ar_JO-kareem-medium',
    'zh':    'zh_CN-huayan-medium',
    'zh_CN': 'zh_CN-huayan-medium',
    'vi':    'vi_VN-vivos-x_low',
    'vi_VN': 'vi_VN-vivos-x_low',
    'es':    'es_ES-davefx-medium',
    'es_ES': 'es_ES-davefx-medium',
    'fr':    'fr_FR-siwis-medium',
    'fr_FR': 'fr_FR-siwis-medium',
    'de':    'de_DE-thorsten-medium',
    'de_DE': 'de_DE-thorsten-medium',
    'it':    'it_IT-riccardo-x_low',
    'it_IT': 'it_IT-riccardo-x_low',
    'pt':    'pt_BR-faber-medium',
    'pt_BR': 'pt_BR-faber-medium',
    'nl':    'nl_NL-mls-medium',
    'nl_NL': 'nl_NL-mls-medium',
    'pl':    'pl_PL-mc_speech-medium',
    'pl_PL': 'pl_PL-mc_speech-medium',
    'ru':    'ru_RU-ruslan-medium',
    'ru_RU': 'ru_RU-ruslan-medium',
    'tr':    'tr_TR-dfki-medium',
    'tr_TR': 'tr_TR-dfki-medium',
    'sv':    'sv_SE-nst-medium',
    'sv_SE': 'sv_SE-nst-medium',
    'hu':    'hu_HU-anna-medium',
    'hu_HU': 'hu_HU-anna-medium',
    'uk':    'uk_UA-ukrainian_tts-medium',
    'uk_UA': 'uk_UA-ukrainian_tts-medium',
    # ── Indic CPU fallback (2026-05-27) ──
    'hi':    'hi_IN-pratham-medium',
    'hi_IN': 'hi_IN-pratham-medium',
    'ml':    'ml_IN-arjun-medium',
    'ml_IN': 'ml_IN-arjun-medium',
    'te':    'te_IN-maya-medium',
    'te_IN': 'te_IN-maya-medium',
    'ur':    'ur_PK-fasih-medium',
    'ur_PK': 'ur_PK-fasih-medium',
}


# Sentinel raised when the caller hands voice_for_lang a language Piper
# can't speak.  Distinguishes "no voice available" from "voice exists
# but download failed" so the engine selector can fall back to the
# next capable backend (chatterbox_ml / indic_parler) instead of
# silently synthesizing the wrong language with the English voice.
class PiperLangUnavailable(Exception):
    """Piper has no voice for the requested language."""


def voice_for_lang(lang: str | None, gender: str | None = None) -> str:
    """Return the Piper voice_id for the given language code.

    Accepts BCP-47 ('ta-IN'), POSIX ('ta_IN') or bare ('ta') forms.

    Returns the matching voice_id when registered.  Raises
    `PiperLangUnavailable` when the language has no Piper voice —
    callers MUST handle this and fall through to the next capable
    backend.  Never silently substitutes DEFAULT_VOICE (English) for
    a non-English language; that produces "speaking Tamil with
    English voice" = silent/garbled audio (data-scientist cohort
    analysis 2026-04-15).

    ``gender``: the avatar's ('female' | 'male').  When the language's
    voice is known to be of the other gender and VOICE_PRESETS has one of
    the same language of the avatar's, that one is returned (#123; owner
    12-08: with no cloning, the voice keeps the agent's gender).  A
    language with no such voice keeps its own.
    """
    if gender:
        voice = voice_for_lang(lang)
        if VOICE_PRESETS.get(voice, {}).get('gender') not in (None, gender):
            bare = VOICE_PRESETS[voice]['language'].split('_')[0]
            for voice_id, preset in VOICE_PRESETS.items():
                if (preset.get('gender') == gender
                        and preset['language'].split('_')[0] == bare):
                    return voice_id
        return voice
    if not lang:
        return DEFAULT_VOICE
    normalized = lang.replace('-', '_')
    if normalized in LANG_TO_VOICE:
        return LANG_TO_VOICE[normalized]
    bare = normalized.split('_')[0]
    if bare in LANG_TO_VOICE:
        return LANG_TO_VOICE[bare]
    # English-family fallback only for English variants.  Everything
    # else raises so the caller picks a different backend.
    if bare == 'en' or normalized.startswith('en_'):
        return DEFAULT_VOICE
    raise PiperLangUnavailable(f"No Piper voice for lang={lang!r}")


# A canonical PCM WAV header is 44 bytes; a file no bigger holds no audio.
_WAV_HEADER_BYTES = 44


def wav_has_audio(path) -> bool:
    """True if ``path`` names a WAV bigger than its header.  ``None`` (an
    engine that produced nothing) is simply not audio, never an error."""
    if not path:
        return False
    try:
        return os.path.getsize(path) > _WAV_HEADER_BYTES
    except (OSError, TypeError, ValueError):
        return False


def _discard(path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _publish(written, final_path):
    """Move a finished synthesis into place; ``None`` if it holds no audio."""
    if not written or not wav_has_audio(written):
        return None
    os.replace(written, final_path)
    return final_path


class PiperTTS:
    """
    Piper TTS engine for local text-to-speech synthesis.

    Uses piper-tts Python library or piper executable for synthesis.
    Runs entirely on CPU, no GPU required.
    """

    def __init__(self,
                 voices_dir: str | None = None,
                 cache_dir: str | None = None,
                 default_voice: str = DEFAULT_VOICE):
        """
        Initialize Piper TTS.

        Args:
            voices_dir: Directory to store voice models
            cache_dir: Directory to cache generated audio
            default_voice: Default voice preset to use
        """
        home = Path.home()
        self.voices_dir = Path(voices_dir) if voices_dir else home / ".nunba" / "piper" / "voices"
        self.cache_dir = Path(cache_dir) if cache_dir else home / ".nunba" / "piper" / "cache"
        self.voices_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        self.default_voice = default_voice
        self.current_voice = default_voice
        self._piper_module = None
        # Whether the piper import has been ATTEMPTED at all. The COOLDOWN
        # itself lives in the canonical KeyedCircuitBreaker (see
        # _import_breaker) — this flag only distinguishes "first try" from
        # "retry", so the retry can invalidate the import caches.
        self._piper_attempted = False
        self._synthesis_queue = queue.Queue()
        self._worker_thread = None
        self._running = False

        # Try to import piper-tts
        self._init_piper()

    # How long to wait before RE-ATTEMPTING a failed piper import. Long enough
    # that a synthesize-per-sentence loop cannot thrash the import machinery,
    # short enough that an auto-install finishing mid-session is picked up
    # without waiting for a restart.
    _PIPER_REPROBE_S = 20.0

    @classmethod
    def _import_breaker(cls):
        """The CANONICAL failure-cooldown primitive, not a local timer.

        core.circuit_breaker.KeyedCircuitBreaker already is "track failures per
        key, open after threshold, cool down, half-open recover" — its docstring
        names itself the single home for exactly this, after an ad-hoc
        frame_capture._CaptureCircuitBreaker was collapsed into it. whisper_tool
        already uses the same shape for faster_whisper loads. This engine had no
        business hand-rolling a second one.

        threshold=1: a single failed import should start the cooldown; there is
        no value in "try five times fast" against a package that is absent.

        Cached on the CLASS so every PiperTTS instance (and the module singleton)
        shares one cooldown — a per-instance timer would let a second instance
        thrash the importer the first was deliberately backing off from.

        Degraded mode: if core.circuit_breaker is genuinely unimportable, return
        None and let the caller attempt the import each time. That is worse but
        it is NOT a second cooldown implementation — the whole point is to avoid
        maintaining two.
        """
        cb = getattr(cls, '_piper_cb', None)
        if cb is not None:
            return cb
        if getattr(cls, '_piper_cb_unavailable', False):
            return None
        try:
            from core.circuit_breaker import KeyedCircuitBreaker
        except Exception as exc:
            logger.debug("circuit_breaker unavailable (%s); piper import "
                         "cooldown degraded to per-call retry", exc)
            cls._piper_cb_unavailable = True
            return None
        cls._piper_cb = KeyedCircuitBreaker(
            threshold=1, cooldown=cls._PIPER_REPROBE_S, name='piper_import')
        return cls._piper_cb

    def _init_piper(self):
        """Attempt the piper-tts import at construction.

        Delegates to _get_piper_module() so construction and later calls share
        ONE import path — a failure here is not final.
        """
        self._get_piper_module()

    def _get_piper_module(self):
        """The piper module, re-importing if an earlier attempt failed.

        WHY THIS RETRIES — this is the auto-heal dead end, diagnosed 2026-08-10
        from a real 63-minute outage.

        This used to be a one-shot import in _init_piper() that cached None on
        ImportError. Combined with the module-level singleton at the bottom of
        this file, a single failed import disabled Piper for the whole PROCESS.
        The observed sequence:

            14:30:47  the TTS auto-installer is writing packages
                      -> `import piper` fails inside that window
                      -> None is latched
            14:32:09  "No synthesis method available"
            15:35:40  "No synthesis method available"   (63 min later, still)

        The installer had SUCCEEDED. Nothing could tell the already-built engine
        to look again, so the ladder had no floor and TTS went silent. That is
        why repairing the environment never fixed anything: self-heal repairs the
        filesystem, but the consumer had frozen its verdict at construction.

        RULE: memoize a capability SUCCESS, never a capability FAILURE that an
        installer may be concurrently repairing. (Contrast the draft-boot probe,
        where memoizing the success was the fix.)

        invalidate_caches() is load-bearing, not defensive: Python caches
        directory listings in its path finders, so a package installed AFTER
        this process started stays unimportable until the cache is dropped.
        Without it a retry would keep failing on disk that is already correct —
        the fix would look right and do nothing.
        """
        if self._piper_module is not None:
            return self._piper_module

        breaker = self._import_breaker()
        if breaker is not None and breaker.is_open('piper'):
            return None          # cooling down; do not thrash the importer
        first_attempt = not self._piper_attempted
        self._piper_attempted = True

        if not first_attempt:
            # Drop cached "not found" directory listings so a package installed
            # since this process booted becomes visible.
            import importlib
            importlib.invalidate_caches()

        try:
            import piper
        except ImportError as exc:
            if breaker is not None:
                breaker.record_failure('piper')
            logger.warning(
                "piper-tts import failed (%s); will retry in %.0fs. If the TTS "
                "auto-installer is running, this is expected and self-corrects.",
                exc, self._PIPER_REPROBE_S)
            return None

        if breaker is not None:
            breaker.record_success('piper')
        self._piper_module = piper
        logger.info("Piper TTS module loaded successfully%s",
                    "" if first_attempt else " (on retry — auto-install landed)")
        return piper

    def is_available(self) -> bool:
        """Check if Piper TTS is available.

        Goes through _get_piper_module() so availability reflects the CURRENT
        state of the environment, not whatever was true at construction.
        """
        return (self._get_piper_module() is not None
                or self._find_piper_executable() is not None)

    def _find_piper_executable(self) -> str | None:
        """Find piper executable in system"""
        # Check common locations
        exe_name = "piper.exe" if sys.platform == "win32" else "piper"

        search_paths = [
            self.voices_dir.parent / exe_name,
            Path.home() / ".local" / "bin" / exe_name,
            Path("/usr/local/bin") / exe_name,
            Path("/usr/bin") / exe_name,
        ]

        for path in search_paths:
            if path.exists():
                return str(path)

        # Check PATH
        try:
            cmd = "where" if sys.platform == "win32" else "which"
            from tts._subprocess import hidden_startupinfo
            si, cf = hidden_startupinfo()
            result = subprocess.run(
                [cmd, "piper"],
                capture_output=True,
                text=True,
                startupinfo=si,
                creationflags=cf
            )
            if result.returncode == 0:
                return result.stdout.strip().split('\n')[0]
        except Exception:
            pass

        return None

    def get_voice_path(self, voice_id: str) -> tuple[Path | None, Path | None]:
        """
        Get paths to voice model and config files.

        Returns:
            Tuple of (model_path, config_path) or (None, None) if not found
        """
        model_path = self.voices_dir / f"{voice_id}.onnx"
        config_path = self.voices_dir / f"{voice_id}.onnx.json"

        if model_path.exists() and config_path.exists():
            return model_path, config_path
        return None, None

    def is_voice_installed(self, voice_id: str) -> bool:
        """Check if a voice is installed"""
        model_path, config_path = self.get_voice_path(voice_id)
        return model_path is not None and config_path is not None

    def download_voice(self,
                       voice_id: str,
                       progress_callback: Callable[[int, int], None] | None = None) -> bool:
        """
        Download a voice model.

        Args:
            voice_id: Voice preset ID from VOICE_PRESETS
            progress_callback: Optional callback(downloaded, total)

        Returns:
            True if successful
        """
        if voice_id not in VOICE_PRESETS:
            logger.error(f"Unknown voice: {voice_id}")
            return False

        if self.is_voice_installed(voice_id):
            logger.info(f"Voice {voice_id} already installed")
            return True

        preset = VOICE_PRESETS[voice_id]
        model_path = self.voices_dir / f"{voice_id}.onnx"
        config_path = self.voices_dir / f"{voice_id}.onnx.json"

        try:
            # Download model
            logger.info(f"Downloading voice model: {voice_id}")
            self._download_file(preset["url"], model_path, progress_callback)

            # Download config
            logger.info(f"Downloading voice config: {voice_id}")
            self._download_file(preset["config_url"], config_path)

            logger.info(f"Voice {voice_id} installed successfully")
            return True

        except Exception as e:
            logger.error(f"Failed to download voice {voice_id}: {e}")
            # Clean up partial downloads
            model_path.unlink(missing_ok=True)
            config_path.unlink(missing_ok=True)
            return False

    def _download_file(self,
                       url: str,
                       dest_path: Path,
                       progress_callback: Callable[[int, int], None] | None = None):
        """Download a file with optional progress callback"""
        req = urllib.request.Request(url)
        req.add_header('User-Agent', 'Nunba/1.0')

        with urllib.request.urlopen(req, timeout=60) as response:
            total_size = int(response.headers.get('Content-Length', 0))
            downloaded = 0
            block_size = 1024 * 1024  # 1MB

            with open(dest_path, 'wb') as f:
                while True:
                    buffer = response.read(block_size)
                    if not buffer:
                        break
                    f.write(buffer)
                    downloaded += len(buffer)
                    if progress_callback and total_size > 0:
                        progress_callback(downloaded, total_size)

    def list_installed_voices(self) -> list[str]:
        """List installed voice IDs"""
        voices = []
        for voice_id in VOICE_PRESETS:
            if self.is_voice_installed(voice_id):
                voices.append(voice_id)
        return voices

    def list_available_voices(self) -> dict[str, dict]:
        """List all available voice presets"""
        return VOICE_PRESETS.copy()

    def set_voice(self, voice_id: str) -> bool:
        """
        Set the current voice.

        Args:
            voice_id: Voice preset ID

        Returns:
            True if voice is available (installed or will be downloaded)
        """
        if voice_id not in VOICE_PRESETS:
            logger.error(f"Unknown voice: {voice_id}")
            return False

        self.current_voice = voice_id
        return True

    def synthesize(self,
                   text: str,
                   output_path: str | None = None,
                   voice_id: str | None = None,
                   speed: float = 1.0,
                   **_kwargs) -> str | None:
        """
        Synthesize text to speech.

        Args:
            text: Text to synthesize
            output_path: Output WAV file path (auto-generated if None)
            voice_id: Voice to use (uses current voice if None)
            speed: Speech speed multiplier (1.0 = normal)
            **_kwargs: Tolerated for polymorphic-signature parity with
                TTSEngine + the other backend adapters (all accept
                ``**kwargs``).  Callers like ``verified_synth`` pass
                ``language=lang`` so EVERY backend sees the same call;
                Piper is voice-scoped via ``voice_id`` so ``language``
                is informational here and deliberately ignored.  The
                handshake path (``tts/tts_handshake.py``) would
                otherwise TypeError against a raw PiperTTS instance —
                the J212 regression, 2026-04-18 live audit.

        Returns:
            Path to generated WAV file, or None on failure
        """
        if not text or not text.strip():
            logger.warning("Empty text provided")
            return None

        # LEAF DEFENCE, not the policy site.  The canonical guard lives at
        # tts_router.synthesize() — after text normalization and BEFORE engine
        # selection — so every engine benefits from one decision and the ladder
        # never reserves VRAM for a fragment with nothing to say.
        #
        # This copy exists because PiperTTS is ALSO constructed and driven
        # directly, bypassing the router: the module singleton at the bottom of
        # this file, tts_engine.py, and desktop/ai_installer.py.  For those
        # callers this turns an exception plus a misleading "No synthesis method
        # available" ERROR into a quiet no-op.  Boundary defence at a public
        # entry point, in the spirit of the per-site ImportError guards — if the
        # PREDICATE ever grows beyond one expression, hoist it to one home
        # rather than letting the two drift.
        #
        # Content-based, deliberately NOT length-based: a 1-char "5" IS
        # speakable and must still go through. isalnum() is unicode-aware, so
        # CJK / Indic / Cyrillic text passes unharmed.
        if not any(ch.isalnum() for ch in text):
            logger.debug("No speakable content in %r - skipping synthesis",
                         text[:40])
            return None

        voice_id = voice_id or self.current_voice

        # Ensure voice is installed
        if not self.is_voice_installed(voice_id):
            logger.info(f"Voice {voice_id} not installed, downloading...")
            if not self.download_voice(voice_id):
                logger.error(f"Failed to install voice {voice_id}")
                return None

        # Generate output path if not provided
        if output_path is None:
            # Use text hash for caching
            text_hash = hashlib.md5(f"{text}:{voice_id}:{speed}".encode()).hexdigest()[:16]
            output_path = str(self.cache_dir / f"tts_{text_hash}.wav")

            # Return the cached file only if it holds audio.  A 0-byte or
            # header-only WAV (a synthesis that died mid-write) used to be
            # served as a hit forever, so that line never spoke again.
            if wav_has_audio(output_path):
                logger.debug(f"Using cached audio: {output_path}")
                return output_path
            _discard(output_path)

        model_path, config_path = self.get_voice_path(voice_id)

        # Synthesize into a private file and move it into place only once it
        # is complete.  Writing straight to output_path let a concurrent call
        # for the same text see the half-written file as a cache hit and
        # return it empty (/api/social/tts/quick answered success with no
        # audio; measured 2026-09-23).
        final_path = output_path
        output_path = f"{final_path}.{os.getpid()}-{threading.get_ident()}.part.wav"
        try:
            return self._synthesize_to(text, output_path, final_path, model_path, speed)
        finally:
            _discard(output_path)

    def _synthesize_to(self, text, output_path, final_path, model_path, speed):
        """Run the synthesis chain into ``output_path``; publish it at ``final_path``."""

        # Record what was actually TRIED so the closing message cannot lie. The
        # old code logged "No synthesis method available" on every fall-through,
        # including when a method WAS available, ran, and raised — mislabelling
        # a bad-input failure as a missing engine. That line is what sent
        # repeated sessions off to reinstall piper, which was never the problem.
        attempted = []

        # Try piper-tts module first (accessor re-probes, so a mid-session
        # auto-install is picked up instead of being latched off).
        if self._get_piper_module():
            attempted.append('module')
            try:
                published = _publish(
                    self._synthesize_with_module(text, output_path, model_path, speed),
                    final_path)
                if published:
                    return published
            except Exception as e:
                logger.error(f"Module synthesis failed: {e}", exc_info=True)

        # Fallback to executable
        piper_exe = self._find_piper_executable()
        if piper_exe:
            attempted.append('executable')
            try:
                published = _publish(
                    self._synthesize_with_executable(text, output_path, model_path, piper_exe, speed),
                    final_path)
                if published:
                    return published
            except Exception as e:
                logger.error(f"Executable synthesis failed: {e}")

        if attempted:
            logger.error(
                "Piper synthesis FAILED after trying: %s. The engine IS present "
                "— the real cause is in the error(s) logged just above. Do not "
                "reinstall piper on the strength of this line.",
                ', '.join(attempted))
        else:
            logger.error(
                "No synthesis method available: the piper module is not "
                "importable AND no piper executable was found. This one really "
                "is a missing engine.")
        return None

    # Loaded voices, keyed by model path + mtime, shared by every PiperTTS
    # instance.  PiperVoice.load measured 8.5-13.3 s against 1.8 s of
    # synthesis (2026-10-03) and holds the GIL while onnxruntime builds the
    # session, so loading per reply froze the whole app before each clip.
    _voices: dict = {}
    _voices_lock = threading.Lock()

    @classmethod
    def _loaded_voice(cls, piper_voice_cls, model_path: Path):
        """(voice, lock) for ``model_path``, loading it on first use only.
        A re-downloaded model has a new mtime and is loaded afresh."""
        key = (str(model_path), os.path.getmtime(model_path))
        with cls._voices_lock:
            entry = cls._voices.get(key)
            if entry is None:
                entry = (piper_voice_cls.load(str(model_path)), threading.Lock())
                cls._voices[key] = entry
            return entry

    def _synthesize_with_module(self,
                                text: str,
                                output_path: str,
                                model_path: Path,
                                speed: float) -> str | None:
        """Synthesize using piper-tts module.

        Defensive WAV-format setup
        --------------------------
        ``piper.PiperVoice.synthesize_wav`` only sets the WAV header
        (``setnchannels`` / ``setsampwidth`` / ``setframerate``) on the
        FIRST audio chunk it produces.  When ``synthesize`` returns
        zero chunks — e.g. empty input after preprocessing, text that
        is purely unsupported characters, or an internal piper
        early-return — the format never gets set, and Python's
        ``wave.Wave_write.close()`` then raises the misleading
        ``# channels not specified`` error from the ``with`` block exit.

        The user-visible symptom (observed 2026-05-08 09:26:01) is
        ``Module synthesis failed: # channels not specified`` followed
        by ``No synthesis method available`` — the entire piper
        floor collapses, making TTS go silent.

        The fix is twofold and minimal:

        1. Pre-set the WAV header from ``voice.config.sample_rate``
           BEFORE calling piper.  Piper is canonically mono / 16-bit;
           sample rate is voice-specific and exposed on the loaded
           voice's config.  We pass ``set_wav_format=False`` so piper
           does NOT overwrite our headers when it does produce audio.
        2. After ``synthesize_wav`` returns, check that piper actually
           produced frames.  Zero frames now closes the file cleanly
           (valid empty WAV) and raises a clear, actionable error
           instead of the wave-module mask.

        This is a single canonical writer per the piper integration —
        callers above (``synthesize`` at line 322) keep the same
        contract: success ⇒ output_path, failure ⇒ exception that
        bubbles up to the executable-fallback path.
        """
        from piper import PiperVoice

        voice, voice_lock = self._loaded_voice(PiperVoice, model_path)

        # Build synthesis config with speed control
        syn_config = None
        if speed != 1.0:
            try:
                from piper.config import SynthesisConfig
                syn_config = SynthesisConfig(length_scale=1.0 / speed)
            except (ImportError, TypeError):
                pass  # Speed control unavailable, use default

        # Resolve voice-specific sample rate; piper voices default to
        # 22050 Hz but each model can ship with its own (e.g. lessac is
        # 22050, libritts is 16000).  Read it from the loaded voice
        # config so we pre-set the right value.  Falls back to piper's
        # baseline 22050 if the attribute path drifts in a future
        # piper release — better a slightly off sample rate than a
        # crashed close().
        try:
            sample_rate = int(voice.config.sample_rate)
        except (AttributeError, TypeError, ValueError):
            sample_rate = 22050

        with wave.open(output_path, 'wb') as wav_file:
            # Defensive headers — see method docstring.  Set BEFORE
            # ``synthesize_wav`` so a zero-chunk synthesis still closes
            # the file cleanly with valid (but empty) WAV headers.
            wav_file.setnchannels(1)         # piper output is mono
            wav_file.setsampwidth(2)         # 16-bit signed PCM
            wav_file.setframerate(sample_rate)

            # ``set_wav_format=False`` tells piper to honour our
            # pre-set headers instead of re-setting them on the first
            # chunk.  This is the API contract added in piper-tts
            # 1.x; older releases ignore the kwarg gracefully (they
            # just re-set the same values we already set).
            with voice_lock:
                voice.synthesize_wav(
                    text, wav_file,
                    syn_config=syn_config,
                    set_wav_format=False,
                )

            n_frames = wav_file.getnframes()

        # Zero frames = piper returned no audio.  This is NOT the
        # caller's bug — text was probably empty after preprocessing or
        # contains only characters the voice can't produce.  Surface
        # a clear, recoverable error so the upstream fallback chain
        # can either retry with a different voice or fall through to
        # the executable path.  Without this check, the user sees
        # "TTS went silent" with no diagnostic.
        if n_frames == 0:
            try:
                os.unlink(output_path)
            except OSError:
                pass
            raise RuntimeError(
                f"Piper produced 0 audio frames for {len(text)}-char input "
                f"(voice={model_path.name}, sample_rate={sample_rate}). "
                f"Text may be empty after preprocessing or contain only "
                f"characters this voice cannot synthesize."
            )

        logger.info(
            f"Synthesized audio: {output_path} "
            f"({n_frames} frames @ {sample_rate} Hz)"
        )
        return output_path

    def _synthesize_with_executable(self,
                                    text: str,
                                    output_path: str,
                                    model_path: Path,
                                    piper_exe: str,
                                    speed: float) -> str | None:
        """Synthesize using piper executable"""
        # Create temp file for input text
        with tempfile.NamedTemporaryFile(mode='w', suffix='.txt', delete=False) as f:
            f.write(text)
            text_file = f.name

        try:
            cmd = [
                piper_exe,
                '--model', str(model_path),
                '--output_file', output_path,
                '--length_scale', str(1.0 / speed)
            ]

            from tts._subprocess import hidden_startupinfo
            si, cf = hidden_startupinfo()

            # Pipe text to stdin
            with open(text_file) as f:
                result = subprocess.run(
                    cmd,
                    stdin=f,
                    capture_output=True,
                    text=True,
                    timeout=60,
                    startupinfo=si,
                    creationflags=cf
                )

            if result.returncode != 0:
                logger.error(f"Piper failed: {result.stderr}")
                return None

            logger.info(f"Synthesized audio: {output_path}")
            return output_path

        finally:
            os.unlink(text_file)

    def synthesize_async(self,
                         text: str,
                         callback: Callable[[str | None], None],
                         voice_id: str | None = None,
                         speed: float = 1.0):
        """
        Synthesize text asynchronously.

        Args:
            text: Text to synthesize
            callback: Callback function(audio_path) called when done
            voice_id: Voice to use
            speed: Speech speed
        """
        def worker():
            result = self.synthesize(text, voice_id=voice_id, speed=speed)
            callback(result)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()

    def clear_cache(self, max_age_hours: int = 24):
        """
        Clear old cached audio files.

        Args:
            max_age_hours: Remove files older than this many hours
        """
        import time

        now = time.time()
        max_age_seconds = max_age_hours * 3600

        for file in self.cache_dir.glob("tts_*.wav"):
            try:
                if now - file.stat().st_mtime > max_age_seconds:
                    file.unlink()
                    logger.debug(f"Removed cached file: {file}")
            except Exception as e:
                logger.warning(f"Failed to remove {file}: {e}")


# Global TTS instance
_tts_instance: PiperTTS | None = None


def get_tts() -> PiperTTS:
    """Get the global TTS instance"""
    global _tts_instance
    if _tts_instance is None:
        _tts_instance = PiperTTS()
    return _tts_instance


def synthesize_text(text: str,
                    voice_id: str | None = None,
                    speed: float = 1.0) -> str | None:
    """
    Convenience function to synthesize text.

    Args:
        text: Text to synthesize
        voice_id: Voice preset ID (uses default if None)
        speed: Speech speed multiplier

    Returns:
        Path to WAV file or None on failure
    """
    return get_tts().synthesize(text, voice_id=voice_id, speed=speed)


def synthesize_text_async(text: str,
                          callback: Callable[[str | None], None],
                          voice_id: str | None = None,
                          speed: float = 1.0):
    """
    Convenience function for async synthesis.

    Args:
        text: Text to synthesize
        callback: Callback(audio_path) when done
        voice_id: Voice preset ID
        speed: Speech speed
    """
    get_tts().synthesize_async(text, callback, voice_id=voice_id, speed=speed)


def is_tts_available() -> bool:
    """Check if TTS is available"""
    return get_tts().is_available()


def install_default_voice(progress_callback: Callable[[int, int], None] | None = None) -> bool:
    """Install the default voice model"""
    return get_tts().download_voice(DEFAULT_VOICE, progress_callback)
