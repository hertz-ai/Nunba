"""DviTTS-Nano (HARTOS engine 'dvitts_nano') can speak a desktop reply in Hindi, Marathi, Bengali,
Punjabi, Gujarati and Odia (#127).

Owner 2026-12-03 ~20:30 IST asked for realtime speech in ten Indian languages
(huggingface.co/prakharkhatri/IndiCodec-Lite); the engine built on that codec, DviTTS-Nano, runs on
the CPU and speaks six of them.  HARTOS ranks it first for those six (tts_router
LANG_ENGINE_PREFERENCE).  The desktop reaches a HARTOS engine only through the names in
tts_engine.py: _BACKEND_TO_REGISTRY_KEY (backend -> registry key) and _LANG_CAPABLE_BACKENDS (who
may speak a language; omnivoice is missing from it and so never speaks a desktop reply, tts_diag
12-03).  Until hevolve-66e6's fix 2 builds those from the HARTOS registry, the new engine is added
to them here, and FIRST in the catalog-down fallback table for its six languages, the catalog's
own order (hevolve-66e6 12-03); Indic Parler follows it there.  Setup fetches its weights in its
one weights step, and names it.
"""
import os
import sys

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tts import tts_engine as te  # noqa: E402

NANO_LANGS = ('hi', 'mr', 'bn', 'pa', 'gu', 'or')


def test_the_backend_is_the_hartos_engine():
    assert te.BACKEND_DVITTS_NANO == 'dvitts_nano'
    assert te._BACKEND_TO_REGISTRY_KEY[te.BACKEND_DVITTS_NANO] == 'dvitts_nano'


@pytest.mark.parametrize('lang', NANO_LANGS)
def test_it_may_speak_the_six_languages(lang):
    assert te.BACKEND_DVITTS_NANO in te._capable_backends_for(lang)


@pytest.mark.parametrize('lang', ['ta', 'te', 'kn', 'ml', 'en'])
def test_it_never_speaks_the_others(lang):
    assert te.BACKEND_DVITTS_NANO not in te._capable_backends_for(lang)


@pytest.mark.parametrize('lang', NANO_LANGS)
def test_the_fallback_ladder_puts_nano_first_as_the_catalog_does(lang):
    """The catalog-down table gives the catalog's order (hevolve-66e6 12-03: two sources that
    disagree are the diverged copy the owner ruled against); Indic Parler follows."""
    ladder = te._FALLBACK_LANG_ENGINE_PREFERENCE[lang]
    assert ladder[:2] == [te.BACKEND_DVITTS_NANO, te.BACKEND_INDIC_PARLER]


@pytest.mark.parametrize('lang', ['ta', 'te', 'kn', 'ml'])
def test_the_south_keeps_indic_parler_first(lang):
    ladder = te._FALLBACK_LANG_ENGINE_PREFERENCE[lang]
    assert ladder[0] == te.BACKEND_INDIC_PARLER
    assert te.BACKEND_DVITTS_NANO not in ladder


def test_the_fallback_capabilities_say_cpu_and_the_six_languages():
    caps = te._FALLBACK_ENGINE_CAPABILITIES[te.BACKEND_DVITTS_NANO]
    assert set(caps['languages']) == set(NANO_LANGS)
    assert caps['vram_gb'] == 0 and caps['voice_cloning'] is False
    assert caps['sample_rate'] == 24000


def test_setup_fetches_its_weights_before_the_first_reply(monkeypatch):
    """Setup's one weights step (_download_model_weights, called by install_backend_full and
    TTSLoader.load) fetches the voice's files through HARTOS's dvitts_tool, so the first Hindi
    reply never waits ~331 MB inside the worker's start window (review a3a3e08b A2)."""
    from integrations.service_tools import dvitts_tool

    from tts import package_installer as pi
    calls = []
    monkeypatch.setattr(dvitts_tool, 'ensure_weights', lambda: calls.append(1) or 'C:/m/dvitts_nano')
    ok, _msg = pi._download_model_weights('dvitts_nano')
    assert ok is True and calls == [1]
    monkeypatch.setattr(dvitts_tool, 'ensure_weights', lambda: None)
    ok, msg = pi._download_model_weights('dvitts_nano')
    assert ok is False and msg


def test_setup_names_the_voice():
    from tts import package_installer as pi
    assert pi.BACKEND_DISPLAY_NAMES.get('dvitts_nano')


def test_the_engine_runs_on_the_cpu_by_the_hartos_registry():
    """The device class Nunba reads for 'may it run without GPU memory' is HARTOS's."""
    from integrations.channels.media.tts_router import ENGINE_REGISTRY, TTSDevice
    assert ENGINE_REGISTRY['dvitts_nano'].device == TTSDevice.CPU_ONLY
