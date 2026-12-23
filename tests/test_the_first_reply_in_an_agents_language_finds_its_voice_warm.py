"""The first reply in the language an agent last spoke finds its voice
already started: the boot warm-up starts the voices of the languages lines
were last spoken in, not only the person's own.

WHAT WENT WRONG (live walk, 23 Nov 2026, installed Nunba, local 4B on :8082)
  The speech agent's first Tamil reply was heard 60 s after its text; the
  next ones took 180 ms.  The Tamil voice was on disk; its worker started
  cold at the reply.  The boot warm-up warmed only the person's UI language
  ('en'), waited 90 s for a llama-server on a fixed :8080 while the LLM ran
  on :8082, then skipped every pre-load ("only 1.4GB VRAM free") although
  mms_tts runs on the CPU.  It could not have warmed Tamil anyway: it spoke
  "." and the engine picks the voice by the text's script, so "." went to
  the English voice.  And nothing kept which language the agent spoke: its
  Tamil replies came in labelled 'en'.

THE RULE
  * Each line spoken puts its language (the one the voice spoke) newest in
    tts_state.json's spoken_languages, kept short; a line with no audio
    does not.  A demotion written later keeps the list.
  * The warm-up waits for the llama-server on the port this node's llama
    config names (llama_config.get_llama_endpoint), then warms the person's
    language and the languages last spoken, newest last, each with a line in
    its own script.  A voice the registry says runs on the CPU is warmed on
    a full GPU; one that needs the GPU is not.  Nothing is warmed while the
    person is chatting.

Real TTSEngine.synthesize / _synthesize_multilingual / _synth_speech_segment
/ set_language / the state file, and main.py's _warmup_tts as written (read
from main.py, never imported).  Stand-ins only at the edges: the voices, the
lifecycle and VRAM managers, the realtime publisher, the selector's picks,
the warm-up's engine, its health probe and its model-setup helpers.

    python -m pytest tests/test_the_first_reply_in_an_agents_language_finds_its_voice_warm.py -q
"""
import ast
import io
import json
import logging
import os
import sys
import threading
import time
import types
import urllib.request
import wave
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from tts import tts_engine as _tts_engine  # noqa: E402  (the real rule, _books_gpu_room)

TAMIL = 'அர்ஜுன், இங்கே பாரு!'
HINDI = 'अर्जुन, यहाँ देखो!'
TELUGU = 'అర్జున్, ఇక్కడ చూడు!'
ENGLISH = 'Arjun, look here!'


# ── The engine: a line spoken puts its language on file ─────────────────

class _NoCache:
    def get(self, *_a, **_k):
        return None


def _write_wav(path):
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b'\0\0' * 8000)
    return path


@pytest.fixture
def speech(monkeypatch, tmp_path):
    """A TTSEngine with Piper and mms_tts loaded, English active, as after
    boot on the owner's desktop.  The voices write a WAV, or nothing."""
    from tts import backend_venv
    from tts import tts_engine as mod
    state = tmp_path / 'tts_state.json'
    monkeypatch.setenv('NUNBA_TTS_STATE_PATH', str(state))
    collector = types.ModuleType('hartos.exception_collector')
    collector.report_subsystem_failure = lambda **_k: None
    monkeypatch.setitem(sys.modules, 'hartos.exception_collector', collector)
    advice = types.ModuleType('core.error_advice')
    advice.handle_exception = lambda *_a, **_k: None
    monkeypatch.setitem(sys.modules, 'core.error_advice', advice)
    lifecycle = types.ModuleType('integrations.service_tools.model_lifecycle')
    lifecycle.get_model_lifecycle_manager = lambda: MagicMock()
    monkeypatch.setitem(sys.modules, 'integrations.service_tools.model_lifecycle', lifecycle)
    vram = types.ModuleType('integrations.service_tools.vram_manager')
    vram.vram_manager = types.SimpleNamespace(
        get_free_vram=lambda: 6.0, suggest_offload_mode=lambda tool: 'gpu')
    monkeypatch.setitem(sys.modules, 'integrations.service_tools.vram_manager', vram)
    realtime = types.ModuleType('core.realtime')
    realtime.publish_async = lambda *_a, **_k: None
    monkeypatch.setitem(sys.modules, 'core.realtime', realtime)
    monkeypatch.setattr(mod, '_clear_cuda_cache', lambda: None)

    silent = set()
    said = []

    class _Voice:
        """A worker adapter's or Piper's place: no process, no model."""

        def __init__(self, engine_id):
            self.engine_id = engine_id

        def synthesize(self, text, output_path=None, language=None, **_k):
            said.append((self.engine_id, language))
            if self.engine_id in silent:
                return None
            return _write_wav(output_path)

        def unload_model(self):
            pass

    monkeypatch.setattr(mod, '_SubprocessTTSBackend', _Voice)
    monkeypatch.setattr(mod, '_LazyPiper', lambda: _Voice(mod.BACKEND_PIPER))
    picks = {'en': mod.BACKEND_PIPER, 'ta': mod.BACKEND_MMS_TTS,
             'hi': mod.BACKEND_MMS_TTS, 'te': mod.BACKEND_MMS_TTS}
    monkeypatch.setattr(mod.TTSEngine, '_select_backend_for_language',
                        lambda self, language='en': picks[mod._normalize_lang(language)])
    monkeypatch.setattr(mod, '_get_lang_preference',
                        lambda lang: [picks[mod._normalize_lang(lang)]])
    monkeypatch.setattr(
        mod, '_get_engine_capabilities',
        lambda b=None: (mod._FALLBACK_ENGINE_CAPABILITIES if b is None
                        else mod._FALLBACK_ENGINE_CAPABILITIES.get(b, {})))
    monkeypatch.setattr(backend_venv, 'is_venv_healthy', lambda b, probe_module=None: True)
    vram_tools = {mod.BACKEND_MMS_TTS: 'tts_mms_tts'}
    monkeypatch.setattr(mod.TTSEngine, '_get_vram_tool_name',
                        classmethod(lambda cls, b: vram_tools.get(b)))

    eng = mod.TTSEngine.__new__(mod.TTSEngine)
    eng.auto_init = True
    eng._init_lock = threading.Lock()
    eng._synth_lock = threading.Lock()
    eng._presynth = _NoCache()
    eng._initialized = True
    eng._vram_manager = types.SimpleNamespace(allocate=lambda t: None,
                                              release=lambda t: None)
    eng._active_backend = mod.BACKEND_PIPER
    eng._language = 'en'
    eng._backends = {mod.BACKEND_PIPER: _Voice(mod.BACKEND_PIPER),
                     mod.BACKEND_MMS_TTS: _Voice(mod.BACKEND_MMS_TTS)}

    def say(text, language='en'):
        # The chat path passes the person's UI language, whatever the
        # reply's script (hart_intelligence_entry -> synthesize(lang='en')).
        return eng.synthesize(text, output_path=str(tmp_path / 'line.wav'),
                              language=language)

    def next_boot():
        return mod.TTSEngine(auto_init=False)

    def on_file():
        if not state.exists():
            return None
        return json.loads(state.read_text(encoding='utf-8')).get('spoken_languages')

    return types.SimpleNamespace(mod=mod, eng=eng, say=say, next_boot=next_boot,
                                 on_file=on_file, silent=silent, said=said)


def test_a_tamil_reply_labelled_en_is_on_file_as_tamil_for_the_next_boot(speech):
    assert speech.say(TAMIL, language='en')
    assert speech.said == [(speech.mod.BACKEND_MMS_TTS, 'ta')]
    assert speech.on_file() == ['ta'], (
        f"tts_state.json spoken_languages is {speech.on_file()!r} after a Tamil reply")
    assert speech.next_boot().last_spoken_languages() == ['ta']


def test_the_language_spoken_last_is_newest_and_the_list_stays_short(speech):
    for text in (ENGLISH, TAMIL, ENGLISH, TAMIL):
        assert speech.say(text)
    # Each language once, the one spoken last newest.
    assert speech.eng.last_spoken_languages() == ['en', 'ta']
    for text in (HINDI, TELUGU, TELUGU):
        assert speech.say(text)
    kept = speech.mod._SPOKEN_LANGUAGES_KEPT
    expected = ['en', 'ta', 'hi', 'te'][-kept:]
    assert speech.eng.last_spoken_languages() == expected
    assert speech.on_file() == expected
    assert speech.next_boot().last_spoken_languages() == expected


def test_each_language_of_a_mixed_reply_is_on_file_in_the_order_spoken(speech):
    assert speech.say(f'{ENGLISH} {TAMIL}')
    assert speech.on_file() == ['en', 'ta']


@pytest.mark.parametrize('label', ['en', 'ta'])
def test_a_line_with_no_audio_is_not_on_file(speech, label):
    """Labelled 'en' the line goes through the segment path; labelled 'ta'
    through the whole-line path."""
    speech.silent.update({speech.mod.BACKEND_MMS_TTS, speech.mod.BACKEND_PIPER})
    assert not speech.say(TAMIL, language=label)
    assert speech.eng.last_spoken_languages() == []
    assert not speech.on_file()


def test_a_demotion_written_later_keeps_the_spoken_languages(speech):
    mod = speech.mod
    assert speech.say(TAMIL)
    for _ in range(speech.eng._failure_threshold):
        speech.eng._record_backend_failure(mod.BACKEND_CHATTERBOX_TURBO)
    data = json.loads(Path(os.environ['NUNBA_TTS_STATE_PATH']).read_text(encoding='utf-8'))
    assert mod.BACKEND_CHATTERBOX_TURBO in data['demoted']
    assert data['spoken_languages'] == ['ta']
    eng2 = speech.next_boot()
    assert eng2.last_spoken_languages() == ['ta']
    assert mod.BACKEND_CHATTERBOX_TURBO in eng2._demoted_backends


# ── The boot warm-up: main.py's _warmup_tts, run as written ─────────────

def _warmup_source():
    tree = ast.parse((ROOT / 'main.py').read_text(encoding='utf-8'))
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == '_warmup_tts')
    return compile(ast.Module(body=[fn], type_ignores=[]), str(ROOT / 'main.py'), 'exec')


class _BootEngine:
    """The TTS engine as _warmup_tts sees it: the language set, the voice
    that selects, the languages last spoken, and what it is asked to say."""

    def __init__(self, spoken, voices, on_file=()):
        self._spoken = list(spoken)
        self._voices = voices
        self._on_file = set(on_file)
        self._pending_backend = None
        self.lang = 'en'
        self.set_to = []
        self.said = []
        self.measured = []

    def measure_voice_if_unmeasured(self, backend, language):
        # After its greeting: the voice is loaded and has said where it runs.
        self.measured.append((language, backend, len(self.said)))
        return False

    def speech_cost_on_file(self, backend, language, any_device=False):
        # What setup measured of a voice; before it is loaded, on any device.
        if any_device and (backend, language) in self._on_file:
            return {'per_call_s': 0.5, 'per_char_s': 0.01, 'audio_per_char_s': 0.07}
        return None

    def set_language(self, language):
        self.set_to.append(language)
        self.lang = language

    def _select_backend_for_language(self, language='en'):
        return self._voices[language]

    @staticmethod
    def _get_vram_tool_name(backend):
        # A voice with a VRAM budget: a switch to one unloads the others.
        return BUDGETS.get(backend)

    # The engine's own rule, run on this double's budgets and on the voices the
    # boot fixture puts on audio.cpp (rv_9796 F1: a copy here hid any change
    # to it from every boot test).
    _books_gpu_room = classmethod(_tts_engine.TTSEngine._books_gpu_room.__func__)
    # And the engine's own answers to "which voices does a switch unload" and
    # "does set_language change anything", which the warm-up asks (conf_1217 F-N1).
    _switch_unloads = classmethod(_tts_engine.TTSEngine._switch_unloads.__func__)
    _holds_language = _tts_engine.TTSEngine._holds_language

    @property
    def _language(self):
        return self.lang

    @property
    def _active_backend(self):
        # No voice is up until a language is set: the engine starts with none (#310).
        return self._voices[self.lang] if self.set_to else _tts_engine.BACKEND_NONE

    @property
    def backend(self):
        return self._voices[self.lang]

    def last_spoken_languages(self):
        return list(self._spoken)

    def synthesize(self, text, output_path=None, language=None, **_k):
        self.said.append((language, self.backend, text))
        return output_path

    def get_info(self):
        return {'backend': self.backend}


VOICES = {'en': 'piper', 'ta': 'mms_tts', 'hi': 'mms_tts', 'zh': 'cosyvoice3'}
ON_CPU = {'piper', 'mms_tts'}
# TTSEngine._get_vram_tool_name as the HARTOS registry answers: DviTTS-Nano
# (CPU only) has vram_key '', which books no GPU room, so a switch to it
# unloads nothing (rv_jvtts; until 15 Dec the switch's "not None" test
# unloaded the other voices for it, build #39, 9 Dec 17:18:28 "Unloaded
# mms_tts" on the switch to dvitts_nano).  Piper has no registry key: None.
BUDGETS = {'mms_tts': 'tts_mms_tts', 'cosyvoice3': 'tts_cosyvoice3', 'kokoro': 'tts_kokoro',
           'dvitts_nano': ''}


def _conversations(rows):
    """nunba_db's conversations table holding ``rows`` of (created_date,
    topic, response), as routes.db_routes._get_db opens it."""
    import sqlite3
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE conversations (conv_id INTEGER PRIMARY KEY, "
                 "topic TEXT, response TEXT, created_date TEXT)")
    conn.executemany("INSERT INTO conversations (created_date, topic, response) "
                     "VALUES (?, ?, ?)", list(rows))
    return conn


@pytest.fixture
def boot(monkeypatch):
    """Run _warmup_tts with a given node: the person's language, the
    languages last spoken, free VRAM, the llama config's port, and whether
    the person is chatting.  Returns the engine and the URLs polled."""
    import tts.verified_synth  # noqa: F401  (the real greeting picker)
    monkeypatch.delenv('NUNBA_DISABLE_TTS', raising=False)
    code = _warmup_source()

    def run(*, preferred='en', spoken=(), free_gb=1.4, llm_port=8082, busy=False,
            engine=None, voices=None, on_cpu=None, reopened=(), measured=(),
            on_audio_cpp=()):
        """``reopened``: the conversation rows on file, (created_date, topic,
        response); the page reopens the agent with the newest.  ``measured``:
        the (voice, language) pairs setup has measured (tts_state.json)."""
        polled = run.polled = []

        def _module(name, **attrs):
            mod = types.ModuleType(name)
            mod.__dict__.update(attrs)
            monkeypatch.setitem(sys.modules, name, mod)

        _module('tts._torch_probe', check_cuda_available=lambda: False)
        _module('core.user_lang', get_preferred_lang=lambda: preferred)
        # Never the person's own nunba_db.
        _module('routes.db_routes', _get_db=lambda: _conversations(reopened))
        # The voices on audio.cpp, as the real _books_gpu_room reads them.
        monkeypatch.setattr(_tts_engine, '_speaks_through_audio_cpp',
                            lambda backend: backend in on_audio_cpp)
        if engine is None:
            engine = _BootEngine(spoken, voices or VOICES, measured)
            cpu = ON_CPU if on_cpu is None else on_cpu
            _module('tts.tts_engine',
                    TTSEngine=types.SimpleNamespace(_import_check_cache={}),
                    get_tts_engine=lambda: engine,
                    _runs_on_cpu=lambda backend: backend in cpu)
        else:
            # A real TTSEngine (the `speech` fixture's): its synthesize, its
            # state file and the real _runs_on_cpu.
            from tts import tts_engine as real
            monkeypatch.setattr(real, 'get_tts_engine', lambda: engine)
        _module('tts.package_installer',
                should_install_gpu_ctranslate2=lambda: False,
                has_nvidia_gpu=lambda: False, is_cuda_torch=lambda: True,
                INSTALL_IN_PROGRESS='install in progress')
        _module('llama.llama_config',
                get_llama_endpoint=lambda: f'http://localhost:{llm_port}')
        _module('integrations.service_tools.vram_manager',
                vram_manager=types.SimpleNamespace(
                    get_free_vram=lambda: free_gb,
                    suggest_offload_mode=lambda tool: 'gpu'))
        _module('integrations.agent_engine.dispatch',
                is_user_recently_active=lambda: busy)

        def _urlopen(url, timeout=None):
            polled.append(url)
            if f':{llm_port}/' not in url:
                raise OSError('connection refused')
            return io.BytesIO(b'{"status":"ok"}')

        monkeypatch.setattr(urllib.request, 'urlopen', _urlopen)
        clock = types.SimpleNamespace(sleep=lambda _s: None, time=time.time,
                                      monotonic=time.monotonic)
        ns = {'__name__': 'main_warmup_under_test', '_hb_register': lambda *a, **k: None,
              'os': os, 'logging': logging, 'time': clock}
        exec(code, ns)
        ns['_warmup_tts']()
        return engine, polled

    return run


def _no_warmup_failure(caplog):
    failed = [r.getMessage() for r in caplog.records if 'TTS warm-up failed' in r.getMessage()]
    assert not failed, failed


def _script_of(text):
    from tts.language_segmenter import segment
    return [s['lang'] for s in segment(text) if s.get('type') == 'speech']


def test_the_warm_up_waits_for_the_llm_on_the_port_its_config_names(boot, caplog):
    caplog.set_level(logging.INFO)
    _engine, polled = boot(llm_port=8082)
    _no_warmup_failure(caplog)
    assert polled == ['http://localhost:8082/health'], (
        f"the warm-up polled {polled[:3]}... ({len(polled)} polls), not the "
        f"configured :8082 once")


def test_the_warm_up_starts_the_voice_last_spoken_on_a_full_gpu(boot, caplog):
    """The owner's desktop: UI 'en', the speech agent last spoke Tamil,
    1.4 GB of VRAM free, mms_tts runs on the CPU."""
    caplog.set_level(logging.INFO)
    engine, _ = boot(preferred='en', spoken=['ta'], free_gb=1.4)
    _no_warmup_failure(caplog)
    assert [(lang, voice) for lang, voice, _t in engine.said] == [
        ('en', 'piper'), ('ta', 'mms_tts')], engine.said
    # Each line is in its own language's script, so the engine keeps that
    # language's voice (it picks the voice by the text's script).
    for lang, _voice, text in engine.said:
        assert _script_of(text) == [lang], (lang, text)
    # The voice spoken last stays the active one, the one set_language pins.
    assert engine.set_to[-1] == 'ta' and engine.backend == 'mms_tts'


def test_the_language_spoken_last_is_warmed_last_even_when_it_is_the_persons_own(boot):
    engine, _ = boot(preferred='en', spoken=['ta', 'en'], free_gb=1.4)
    assert [lang for lang, _v, _t in engine.said] == ['ta', 'en']
    assert engine.set_to[-1] == 'en'


def test_a_voice_that_needs_the_gpu_is_started_only_with_room_there(boot):
    """zh's voice (cosyvoice3) runs only on the GPU, ta's (mms_tts) on the CPU
    too.  zh, spoken last, is the GPU voice kept only when it fits; without
    room ta's is.  One of them, never both: a switch to one unloads the other
    (#242; this test asked for ['en', 'zh', 'ta'] on 6 GB before, and zh's warm
    was unloaded by ta's)."""
    on_file = {('mms_tts', 'ta'), ('cosyvoice3', 'zh')}
    engine, _ = boot(preferred='en', spoken=['ta', 'zh'], free_gb=1.4, measured=on_file)
    assert [lang for lang, _v, _t in engine.said] == ['en', 'ta']
    # zh's voice cannot load, so it is not set either: setting it unloaded ta's.
    assert engine.set_to[-1] == 'ta' and engine.backend == 'mms_tts', engine.set_to
    engine, _ = boot(preferred='en', spoken=['ta', 'zh'], free_gb=6.0, measured=on_file)
    assert [lang for lang, _v, _t in engine.said] == ['en', 'zh']


def test_a_gpu_voice_never_measured_is_still_warmed_and_measured_once(boot):
    """Setup's speed measure runs only after a boot warm (measure_voice_if_
    unmeasured has no other caller), and the owner's goals need each voice's
    figures (#134, #226): a GPU voice with nothing on file is warmed and
    measured though the switch after it unloads it; only one measured already
    is skipped.  The voice kept is still warmed last."""
    engine, _ = boot(preferred='en', spoken=['ta', 'zh'], free_gb=6.0)
    assert [(lang, voice) for lang, voice, _t in engine.said] == [
        ('en', 'piper'), ('ta', 'mms_tts'), ('zh', 'cosyvoice3')], engine.said
    assert ('ta', 'mms_tts', 2) in engine.measured, engine.measured
    assert engine.set_to[-1] == 'zh' and engine.backend == 'cosyvoice3'


def test_a_measure_on_file_is_read_before_its_voice_is_loaded():
    """The boot asks before loading a voice whether setup measured it:
    the device it runs on is known only once loaded, so any device counts
    then; loaded, only the device it speaks on does (as before)."""
    import threading

    from tts.tts_engine import TTSEngine
    row = {'per_call_s': 0.4, 'per_char_s': 0.01, 'audio_per_char_s': 0.07, 'at': 1.0}
    eng = types.SimpleNamespace(_speech_cost={'mms_tts': {'ta': {'cuda': row}}},
                                _state_lock=threading.Lock(), speaks_on=lambda b: None)
    assert TTSEngine.speech_cost_on_file(eng, 'mms_tts', 'ta') is None
    assert TTSEngine.speech_cost_on_file(eng, 'mms_tts', 'ta', any_device=True) == row
    assert TTSEngine.speech_cost_on_file(eng, 'mms_tts', 'hi', any_device=True) is None
    eng.speaks_on = lambda b: 'cpu'
    assert TTSEngine.speech_cost_on_file(eng, 'mms_tts', 'ta') is None
    eng.speaks_on = lambda b: 'cuda'
    assert TTSEngine.speech_cost_on_file(eng, 'mms_tts', 'ta') == row


def test_nothing_is_pre_loaded_while_the_person_is_chatting(boot):
    engine, _ = boot(preferred='en', spoken=['ta'], free_gb=6.0, busy=True)
    assert engine.said == []
    assert engine.measured == []


def test_each_voice_warmed_is_measured_by_setup_if_it_never_was(boot):
    """A voice set up before setup measured its speed has nothing on file
    for SentencePipeline (owner 12-04: "this shd be at model setup time").
    The warm-up asks the engine, after each voice's greeting, to run setup's
    measure for it when it has none (TTSEngine.measure_voice_if_unmeasured)."""
    engine, _ = boot(preferred='en', spoken=['ta'], free_gb=1.4)
    assert engine.measured == [('en', 'piper', 1), ('ta', 'mms_tts', 2)], engine.measured


# ── One GPU voice stays loaded: the boot warms the one needed first (#242) ──

# Build #39's voices: Hindi on DviTTS-Nano (CPU only, no GPU budget: its VRAM
# name is ''), Tamil on MMS (a GPU budget, able to run on the CPU too); 2.2 GB
# free at its boot, both were warmed.
BUILD_39 = {'en': 'piper', 'ta': 'mms_tts', 'hi': 'dvitts_nano'}
BUILD_39_CPU = {'piper', 'mms_tts', 'dvitts_nano'}
# Its tts_state.json: setup had measured Tamil on MMS (cuda) and Hindi on
# DviTTS-Nano (cpu).
BUILD_39_MEASURED = {('mms_tts', 'ta'), ('dvitts_nano', 'hi')}
# The demo greeting (walk 10 Dec, agent 355): more Latin letters than Tamil.
MIXED_GREETING = "நம்மோம்! [Child's Name]! (Hello! [Child's Name]!)"
QUICK_LESSON = '# Quick Lesson: How Plants Make Food\n\nPlants make their own food.'
# Agent 365's English lesson is the newest conversation; Rumi (368) spoke Tamil before.
REOPENS_365 = [('2026-12-09T13:13:37.347194+00:00', 'agent_365', QUICK_LESSON),
               ('2026-12-09T12:00:00.000000+00:00', 'agent_368', TAMIL)]
# Rumi is the newest; her last turn has no reply on file, the one before is Tamil.
REOPENS_RUMI = [('2026-12-09T19:27:14.721740+00:00', 'agent_368', ''),
                ('2026-12-09T19:15:35.009665+00:00', 'agent_368', TAMIL),
                ('2026-12-09T13:13:37.347194+00:00', 'agent_365', QUICK_LESSON)]


def test_build_39s_boot_warms_one_gpu_voice_not_one_per_budgeted_language(boot, caplog):
    """Build #39, 9 Dec 23:52 IST: tts_state.json read ['ta', 'hi', 'en'] and
    the page reopened agent 365 (English).  The boot warmed Tamil on mms_tts,
    then set Hindi, and the switch to dvitts_nano unloaded mms_tts 10 s later:
    the Tamil warm was thrown away.  DviTTS-Nano books no GPU room (its VRAM
    name is '', rv_jvtts), so that switch unloads nothing now: the one GPU
    voice kept is Tamil's, the budgeted language spoken last, and Hindi's CPU
    voice and English (Piper) are warmed beside it, none skipped."""
    caplog.set_level(logging.INFO)
    engine, _ = boot(preferred='en', spoken=['ta', 'hi', 'en'], free_gb=2.2,
                     voices=BUILD_39, on_cpu=BUILD_39_CPU, reopened=REOPENS_365,
                     measured=BUILD_39_MEASURED)
    _no_warmup_failure(caplog)
    # The person's 'en' is warmed in its newest place, spoken last; nothing is
    # set before the llama-server wait (#310; rv_7866 N2).
    assert engine.set_to == ['ta', 'hi', 'en'], engine.set_to
    assert [(lang, voice) for lang, voice, _t in engine.said] == [
        ('ta', 'mms_tts'), ('hi', 'dvitts_nano'), ('en', 'piper')], engine.said
    assert not [r.getMessage() for r in caplog.records
                if 'not pre-loaded: one GPU voice' in r.getMessage()]


def test_kokoro_on_audio_cpp_is_not_the_gpu_voice_kept_and_skips_no_other(boot, caplog):
    """rv_daf4 F2: a switch to kokoro on audio.cpp keeps the Tamil GPU voice
    loaded beside it (_switch_backend), so the warm-up neither keeps kokoro as
    "the one GPU voice" nor skips Tamil for it: both are warmed, with the
    switch's own test (a VRAM tool name, and not a voice on audio.cpp)."""
    caplog.set_level(logging.INFO)
    # 3.5 GB free: room for a GPU voice to load at boot (_warmup_tts: 3.0 GB).
    engine, _ = boot(preferred='en', spoken=['ta', 'en'], free_gb=3.5,
                     voices={'en': 'kokoro', 'ta': 'mms_tts'}, on_cpu={'piper'},
                     on_audio_cpp={'kokoro'},
                     measured={('kokoro', 'en'), ('mms_tts', 'ta')})
    _no_warmup_failure(caplog)
    said = [(lang, voice) for lang, voice, _t in engine.said]
    assert ('ta', 'mms_tts') in said and ('en', 'kokoro') in said, said
    assert not [r for r in caplog.records
                if 'not pre-loaded: one GPU voice' in r.getMessage()]


def test_english_on_audio_cpp_does_not_name_the_reopened_agents_voice(boot):
    """conf_1215 F-265: the reopened agent's language was counted from the
    words a voice with a VRAM tool name says, so English on kokoro through
    audio.cpp (which unloads nothing) outvoted the greeting's Tamil word and
    the boot ended on English: the active voice was kokoro, not mms_tts, the
    one GPU voice the warm-up keeps.  (mms_tts stayed pinned and loaded: a
    switch to a voice on audio.cpp unpins nothing, rv_9796 F2.)  It is the
    switch's own test now, the one the warm-up's kept voice reads, so the
    boot ends on the reopened agent's Tamil voice.  Kokoro, measured already,
    is not warmed: it would be the active voice when Tamil's switch runs, and
    that switch unloads the active voice (rv_jvtts F2)."""
    engine, _ = boot(preferred='en', spoken=['en', 'ta'], free_gb=3.5,
                     voices={'en': 'kokoro', 'ta': 'mms_tts'}, on_cpu={'piper'},
                     on_audio_cpp={'kokoro'},
                     measured={('kokoro', 'en'), ('mms_tts', 'ta')},
                     reopened=[('2026-12-09T23:25:52+00:00', 'agent_355', MIXED_GREETING)])
    assert engine.set_to[-1] == 'ta' and engine.backend == 'mms_tts', engine.set_to
    said = [(lang, voice) for lang, voice, _t in engine.said]
    assert said == [('ta', 'mms_tts')], said


def test_the_agent_the_page_reopens_has_its_voice_warmed_and_kept(boot):
    """Rumi (368) has the newest conversation, so the page reopens her at
    start: her language, Tamil (her newest reply on file, an empty one
    skipped), is the voice kept and warmed last, the active voice that
    set_language pins (J214), though Hindi was spoken after Tamil.  Hindi's
    CPU voice is warmed first and stays: English (Piper) is the active voice
    when Tamil's switch runs, and DviTTS-Nano books no GPU room (rv_jvtts)."""
    engine, _ = boot(preferred='en', spoken=['ta', 'hi', 'en'], free_gb=2.2,
                     voices=BUILD_39, on_cpu=BUILD_39_CPU, reopened=REOPENS_RUMI,
                     measured=BUILD_39_MEASURED)
    assert engine.set_to == ['hi', 'en', 'ta'], engine.set_to
    assert [(lang, voice) for lang, voice, _t in engine.said] == [
        ('hi', 'dvitts_nano'), ('en', 'piper'), ('ta', 'mms_tts')], engine.said
    assert engine.backend == 'mms_tts'


def test_the_voice_skipped_is_never_one_another_warm_would_take_the_place_of(boot):
    """rv_jvtts2 F-A, the installed state's order: Hindi, English, Tamil kept,
    with English (Piper) measured already.  Skipping English as "the voice
    active at Tamil's switch" left Hindi's DviTTS active there instead, and
    Tamil's switch unloaded it: Hindi's warm was thrown away and the first
    Hindi reply after boot was cold.  Only the first language of the warm-up
    can be skipped on that ground; here all three are warmed and Piper,
    the voice active at Tamil's switch, is the one let go."""
    engine, _ = boot(preferred='en', spoken=['ta', 'hi', 'en'], free_gb=2.2,
                     voices=BUILD_39, on_cpu=BUILD_39_CPU, reopened=REOPENS_RUMI,
                     measured=BUILD_39_MEASURED | {('piper', 'en')})
    assert [(lang, voice) for lang, voice, _t in engine.said] == [
        ('hi', 'dvitts_nano'), ('en', 'piper'), ('ta', 'mms_tts')], engine.said
    assert engine.backend == 'mms_tts'


def test_a_later_language_the_lost_voice_also_speaks_is_still_warmed(boot):
    """rv_jvtts3 F-C: Kokoro on audio.cpp speaks English and French, and Tamil
    is kept between them.  English is skipped: Tamil's switch would unload
    Kokoro.  French comes after that switch and nothing unloads it, so it is
    warmed.  Skipping it because it shares English's voice left the language
    spoken last cold after a restart."""
    engine, _ = boot(preferred='en', spoken=['ta', 'fr'], free_gb=3.5,
                     on_cpu={'piper', 'mms_tts'}, on_audio_cpp={'kokoro'},
                     voices={'en': 'kokoro', 'ta': 'mms_tts', 'fr': 'kokoro'},
                     measured={('kokoro', 'en'), ('mms_tts', 'ta'), ('kokoro', 'fr')})
    assert [(lang, voice) for lang, voice, _t in engine.said] == [
        ('ta', 'mms_tts'), ('fr', 'kokoro')], engine.said


def test_with_no_conversation_on_file_the_budgeted_voice_spoken_last_is_kept(boot):
    """Tamil's mms_tts is the budgeted voice spoken last (DviTTS-Nano books no
    GPU room, rv_jvtts): it is kept and warmed, and Hindi's CPU voice after it."""
    engine, _ = boot(preferred='en', spoken=['ta', 'hi'], free_gb=2.2,
                     voices=BUILD_39, on_cpu=BUILD_39_CPU, measured=BUILD_39_MEASURED)
    assert engine.set_to == ['en', 'ta', 'hi'], engine.set_to
    assert [lang for lang, _v, _t in engine.said] == ['en', 'ta', 'hi']


def test_an_english_reply_on_file_never_ends_the_boot_on_piper(boot):
    """rv_voicewarm2 F1: the reopened agent's language is read only from the
    words a GPU voice says.  Rumi spoke Tamil last and the newest agent row
    is a text-only English lesson: the boot must still end on Tamil's voice,
    the active one set_language pins.  Ending on English (Piper) left mms_tts
    with no keep and its worker stopped 300 s after boot."""
    engine, _ = boot(preferred='en', spoken=['en', 'ta'], free_gb=1.4,
                     reopened=[REOPENS_365[0]], measured={('mms_tts', 'ta')})
    assert engine.set_to[-1] == 'ta' and engine.backend == 'mms_tts', engine.set_to


def test_the_demo_greeting_reopens_on_its_tamil_voice(boot):
    """The demo's own greeting has more Latin letters than Tamil (an English
    placeholder and gloss): the Tamil word names the voice to keep, not the
    English Piper says.  Hindi's DviTTS-Nano, measured, is warmed and then
    unloaded at Tamil's switch as the voice active there; skipping it would
    leave English's Piper warmed and lost instead, and only the first
    language is skipped on that ground (rv_jvtts2 F-A)."""
    engine, _ = boot(preferred='en', spoken=['ta', 'hi'], free_gb=2.2,
                     voices=BUILD_39, on_cpu=BUILD_39_CPU, measured=BUILD_39_MEASURED,
                     reopened=[('2026-12-09T23:25:52+00:00', 'agent_355', MIXED_GREETING)])
    assert engine.set_to[-1] == 'ta' and engine.backend == 'mms_tts', engine.set_to
    assert ('hi', 'dvitts_nano') in [(lang, v) for lang, v, _t in engine.said]


def test_the_reopened_agents_language_unknown_is_logged_at_info(boot, caplog, monkeypatch):
    """rv_voicewarm2 F3: a failure reading the reopened agent's reply is
    logged where the boot's other warm-up lines are, with its exception."""
    import sqlite3
    caplog.set_level(logging.INFO)

    def _no_table(*_a, **_k):
        raise sqlite3.OperationalError('no such table: conversations')

    # The boot fixture opens the table through this module's _conversations.
    monkeypatch.setitem(globals(), '_conversations', _no_table)
    engine, _ = boot(preferred='en', spoken=['ta'], free_gb=1.4)
    assert engine.set_to[-1] == 'ta'
    lines = [r for r in caplog.records
             if "reopened agent's language is unknown" in r.getMessage()]
    assert lines and lines[0].levelno == logging.INFO, [r.getMessage() for r in lines]
    assert 'no such table' in lines[0].getMessage()


def test_languages_on_the_one_gpu_voice_kept_are_all_warmed(boot):
    """Hindi and Tamil on one voice (mms_tts keeps each language's model):
    a switch between them unloads nothing, so both are warmed."""
    engine, _ = boot(preferred='en', spoken=['hi', 'ta'], free_gb=2.2)
    assert engine.set_to == ['en', 'hi', 'ta'], engine.set_to
    assert [lang for lang, _v, _t in engine.said] == ['en', 'hi', 'ta']


# ── The warm-up with the real engine: nobody heard its lines ───────────

@pytest.mark.parametrize('spoken', [['ta'], ['hi', 'ta']])
def test_the_warm_up_leaves_the_languages_spoken_as_they_were(speech, boot, spoken):
    """Only a line spoken to a person counts as spoken.  The warm-up's own
    greetings did count (review of a069849a): with ['ta'] on file the file
    read ['en', 'ta'] after boot, the person's UI language taking a slot,
    and a voice skipped for want of GPU could move which language was
    newest.  A Tamil-at-home child's agent must keep Tamil as its language."""
    lines = {'ta': TAMIL, 'hi': HINDI}
    for lang in spoken:
        assert speech.say(lines[lang])
    assert speech.on_file() == spoken
    # The next boot: the engine reads the list back from the file.
    speech.eng._spoken_languages = []
    speech.eng._load_persisted_demotions()
    assert speech.eng.last_spoken_languages() == spoken
    del speech.said[:]

    boot(engine=speech.eng, preferred='en', free_gb=6.0)

    mod = speech.mod
    # The warm-up did start each voice, the one spoken last last ...
    assert speech.said == ([(mod.BACKEND_PIPER, 'en')]
                           + [(mod.BACKEND_MMS_TTS, lang) for lang in spoken]), speech.said
    # ... and the languages spoken are the ones on file before, in order.
    assert speech.eng.last_spoken_languages() == spoken
    assert speech.on_file() == spoken, (
        f"tts_state.json spoken_languages is {speech.on_file()!r} after the "
        f"warm-up; it was {spoken!r}")
    assert speech.next_boot().last_spoken_languages() == spoken


def test_piper_is_warmed_as_a_cpu_voice_on_a_full_gpu(speech, boot, caplog):
    """Piper is bundled and runs only on the CPU, yet the real _runs_on_cpu
    answered False for it, so the warm-up logged "piper (en) needs the GPU"
    and skipped it on a full GPU (review of a069849a)."""
    caplog.set_level(logging.INFO)
    boot(engine=speech.eng, preferred='en', free_gb=1.4)
    _no_warmup_failure(caplog)
    assert speech.said == [(speech.mod.BACKEND_PIPER, 'en')], speech.said
    gpu_lines = [r.getMessage() for r in caplog.records
                 if 'needs the GPU' in r.getMessage()]
    assert not gpu_lines, gpu_lines


def _desktop(speech, boot, monkeypatch, language, spoken, voices=None, budgets=None):
    """The real TTSEngine as it starts on a desktop whose own language is
    ``language``: the real constructor and the real set_language (the boot's
    double sets any language it is asked for, and starts in English).
    ``voices``: each language's voice, where it is not the `speech` fixture's;
    ``budgets``: their VRAM tool names.  Returns the engine, the voices pinned
    now, and the GPU room booked: (tool, polls of the chat model so far)."""
    mod = speech.mod
    if voices:
        base = mod.TTSEngine._select_backend_for_language
        monkeypatch.setattr(mod.TTSEngine, '_select_backend_for_language',
                            lambda self, lang='en': voices.get(lang) or base(self, lang))
        monkeypatch.setattr(mod.TTSEngine, '_get_vram_tool_name',
                            classmethod(lambda cls, b: (budgets or {}).get(b)))
    monkeypatch.setitem(sys.modules, 'core.user_lang', types.SimpleNamespace(
        get_preferred_lang=lambda *_a, **_k: language))
    eng = mod.TTSEngine()
    assert not eng._backends and eng.backend == mod.BACKEND_NONE
    eng._spoken_languages = list(spoken)
    kept, booked = set(), []
    eng._vram_manager = types.SimpleNamespace(
        allocate=lambda tool: booked.append((tool, len(boot.polled))),
        release=lambda tool: None)
    pin, set_language = eng._pin_active_tts_backend, eng.set_language

    def _pin(backend, unloaded=()):     # None pins nothing: it only lets ``unloaded`` go
        kept.difference_update(unloaded)
        kept.update([backend] if backend else [])
        return pin(backend, unloaded=unloaded)

    def _set_language(lang):
        chosen = set_language(lang)
        for thread in threading.enumerate():    # the load runs on its own thread
            if thread.name.startswith('tts-switch-'):
                thread.join(20)
        return chosen

    monkeypatch.setattr(eng, '_pin_active_tts_backend', _pin)
    monkeypatch.setattr(eng, 'set_language', _set_language)
    return eng, kept, booked


@pytest.mark.parametrize('free_gb', [1.4, 3.5])
def test_the_persons_own_voice_is_started_and_kept_after_english(speech, boot, monkeypatch, free_gb):
    """rv_b4a7 N1: desktop in Tamil, English then Tamil spoken, English
    measured.  Skipping English left Tamil's voice never switched to, as the
    engine's constructor already holds Tamil: with 1.4 GB free nothing was
    warmed, with 3.5 GB it was loaded but not pinned."""
    mod = speech.mod
    eng, kept, _booked = _desktop(speech, boot, monkeypatch, 'ta', ['en', 'ta'])
    assert eng._language == 'ta'
    eng._speech_cost = {
        voice: {lang: {'cpu': {'per_call_s': 0.1, 'per_char_s': 0.01,
                               'audio_per_char_s': 0.07, 'at': 1.0,
                               'on': mod._install_fingerprint(
                                   voice, eng._get_required_package(voice))}}}
        for voice, lang in ((mod.BACKEND_PIPER, 'en'), (mod.BACKEND_MMS_TTS, 'ta'))}
    assert eng.speech_cost_on_file(mod.BACKEND_PIPER, 'en', any_device=True)

    boot(engine=eng, preferred='ta', free_gb=free_gb)

    assert speech.said and speech.said[-1] == (mod.BACKEND_MMS_TTS, 'ta'), speech.said
    assert eng.backend == mod.BACKEND_MMS_TTS
    assert mod.BACKEND_MMS_TTS in kept, kept


# ── #310: a desktop that speaks one language finds its voice warm too ──

@pytest.mark.parametrize('free_gb', [1.4, 3.5])
@pytest.mark.parametrize('spoken', [[], ['ta']])
def test_the_only_language_spoken_has_its_voice_started_and_kept(
        speech, boot, monkeypatch, caplog, spoken, free_gb):
    """The engine starts already holding the desktop's language, so
    set_language(that language) returned at once though no voice was up: with
    under 3 GB free nothing was warmed, with more it was loaded and never
    pinned, so it stopped after 300 s idle (rv_9dc2: 181 of 491 boots)."""
    caplog.set_level(logging.INFO)
    mod = speech.mod
    eng, kept, booked = _desktop(speech, boot, monkeypatch, 'ta', spoken)
    boot(engine=eng, preferred='ta', free_gb=free_gb)
    _no_warmup_failure(caplog)
    assert speech.said == [(mod.BACKEND_MMS_TTS, 'ta')], speech.said
    assert eng.backend == mod.BACKEND_MMS_TTS
    assert kept == {mod.BACKEND_MMS_TTS}, kept
    # Booked once, and only after the chat model answered: booked before it,
    # the voice takes or is refused the room that model is about to load into.
    assert booked == [('tts_mms_tts', 1)], booked


def test_an_english_only_desktop_starts_its_voice_on_audio_cpp(speech, boot, monkeypatch, caplog):
    """Kokoro through audio.cpp: HARTOS places and books it, so nothing is
    booked here, and it is warmed on a full card.  Cold, one line took 34.4 s
    on build #52, 27.0 s of it the load."""
    caplog.set_level(logging.INFO)
    mod = speech.mod
    eng, kept, booked = _desktop(speech, boot, monkeypatch, 'en', ['en'],
                                 voices={'en': mod.BACKEND_KOKORO},
                                 budgets={mod.BACKEND_KOKORO: 'tts_kokoro'})
    boot(engine=eng, preferred='en', free_gb=1.4, on_audio_cpp=(mod.BACKEND_KOKORO,))
    _no_warmup_failure(caplog)
    assert speech.said == [(mod.BACKEND_KOKORO, 'en')], speech.said
    assert eng.backend == mod.BACKEND_KOKORO and kept == {mod.BACKEND_KOKORO}, kept
    assert booked == [], booked


def test_an_own_voice_that_cannot_load_books_no_room(speech, boot, monkeypatch, caplog):
    """A GPU-only voice with 2.5 GB free: it fits the ladder's budget and not
    the warm-up's 3 GB.  It is not loaded, so it is not booked or pinned
    either: room held for a voice that is not up (design read, hartos-91)."""
    caplog.set_level(logging.INFO)
    mod = speech.mod
    eng, kept, booked = _desktop(speech, boot, monkeypatch, 'ta', ['ta'],
                                 voices={'ta': mod.BACKEND_INDIC_PARLER},
                                 budgets={mod.BACKEND_INDIC_PARLER: 'tts_indic_parler'})
    boot(engine=eng, preferred='ta', free_gb=2.5)
    _no_warmup_failure(caplog)
    assert (speech.said, booked, kept) == ([], [], set())
    assert eng.backend == mod.BACKEND_NONE
    assert [r for r in caplog.records if 'needs the GPU' in r.getMessage()]


def test_another_languages_voice_that_cannot_load_is_not_switched_to(boot):
    """The same for a second language when no GPU voice can be kept: the voice
    that is up stays the active one."""
    engine, _ = boot(preferred='en', spoken=['zh'], free_gb=2.5)
    assert [lang for lang, _v, _t in engine.said] == ['en']
    assert engine.set_to == ['en'] and engine.backend == 'piper', engine.set_to


@pytest.mark.parametrize('language', ['kok', 'ta-IN'])
def test_the_desktops_whole_language_code_is_kept(speech, boot, monkeypatch, language):
    """core.user_lang saves and answers the whole code.  The engine cut it to
    two letters ('kok', Konkani, became 'ko', Korean) and only the boot's early
    set_language put it back; a boot that warms nothing, the person already
    chatting, must leave the whole code too."""
    eng, _kept, _booked = _desktop(speech, boot, monkeypatch, language, [],
                                   voices={language: speech.mod.BACKEND_MMS_TTS},
                                   budgets={speech.mod.BACKEND_MMS_TTS: 'tts_mms_tts'})
    assert eng.language == language
    boot(engine=eng, preferred=language, busy=True)
    assert eng.language == language


def test_setting_the_same_language_again_switches_nothing(speech, monkeypatch):
    """Once a voice is up, the language already set is a no-op, as before."""
    eng, switched = speech.eng, []
    monkeypatch.setattr(eng, '_switch_backend', switched.append)
    monkeypatch.setattr(eng, '_pin_active_tts_backend',
                        lambda *a, **k: switched.append(a))
    assert eng.set_language('en') is None
    assert eng.backend == speech.mod.BACKEND_PIPER and switched == []


# ── A probe or warm-up line is not a spoken language (rv_tts nits, a6e9106e) ──

def test_a_warm_up_mixed_line_through_the_segment_path_is_not_on_file(speech, tmp_path):
    """A mixed-script line goes through _synthesize_multilingual and
    _synth_speech_segment; warm_up must reach that path too (the commit's own
    file only tested the whole-line path)."""
    out = speech.eng.synthesize(f'{ENGLISH} {TAMIL}',
                                output_path=str(tmp_path / 'warm.wav'),
                                language='en', warm_up=True)
    assert out
    assert {lang for _eng, lang in speech.said} == {'en', 'ta'}, speech.said
    assert speech.eng.last_spoken_languages() == []
    assert not speech.on_file()


def test_the_engines_voice_probe_is_not_on_file(speech, tmp_path, monkeypatch):
    """verified_synth probes an engine through verify_synth_via_backend; that
    probe line is nobody's speech."""
    monkeypatch.setattr(speech.eng, 'set_backend', lambda backend: True)
    path = speech.eng.verify_synth_via_backend(
        speech.mod.BACKEND_MMS_TTS, TAMIL, str(tmp_path / 'probe.wav'),
        language='ta')
    assert path
    assert speech.eng.last_spoken_languages() == []
    assert not speech.on_file()


def test_the_handshakes_kept_sample_is_not_on_file(speech, monkeypatch):
    """After a passing check the handshake speaks its phrase again to keep
    the bytes for playback; that line is not the person's language either."""
    from tts import tts_handshake as hs
    from tts import verified_synth as vs
    monkeypatch.setattr(speech.eng, 'set_backend', lambda backend: True)
    monkeypatch.setattr(
        vs, 'verify_backend_synth',
        lambda *a, **k: vs.Result(ok=True, n_bytes=48000, err='', elapsed_s=0.1))
    with hs._cache_lock:
        hs._cache.clear()
    hs.run_handshake(speech.eng, speech.mod.BACKEND_MMS_TTS, lang='ta',
                     broadcast=False, play_audio=False)
    assert speech.said, 'the handshake never spoke its sample'
    assert speech.eng.last_spoken_languages() == []
    assert not speech.on_file()


# ── A measure that fails never fails the voice (owner 11-25) ────────────

def _voice_that_measures(speech, monkeypatch, how):
    """mms_tts loaded on the CPU, its greeting fine.  A line longer than the
    greeting, which only setup's speed measure says, fails as a voice under
    load at boot does: 'raises' (the worker errors), 'silent' (no audio),
    'slow' (it takes longer than the check's whole budget), or is 'fine'.
    Each line takes time on the handshake's clock."""
    from tts import tts_handshake as hs
    clock = types.SimpleNamespace(now=1000.0)
    monkeypatch.setattr(hs, 'time', types.SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(hs, '_cache', {})
    voice = speech.eng._backends[speech.mod.BACKEND_MMS_TTS]
    voice.spoke_on = 'cpu'
    greeting = hs._pick_greeting('ta')[1]
    mode = {'how': how}

    def say(text, output_path=None, language=None, **_k):
        clock.now += 0.6 + 0.005 * len(text)
        if len(text) > len(greeting):
            if mode['how'] == 'raises':
                raise RuntimeError('mms_tts: worker died during startup (exit=1)')
            if mode['how'] == 'silent':
                return None
            if mode['how'] == 'slow':
                clock.now += 100.0
        return _write_wav(output_path)

    monkeypatch.setattr(voice, 'synthesize', say)
    return mode


@pytest.mark.parametrize('how', ['raises', 'silent', 'slow'])
@pytest.mark.parametrize('where', ['boot', 'setup'])
def test_a_measure_that_fails_leaves_the_voice_unmeasured_never_failed(
        speech, monkeypatch, caplog, where, how):
    """Boot is when a measure most often fails (models loading, the GPU
    shared).  A voice whose greeting is fine but whose speed measure fails
    or runs out of time stays loaded and selectable, with no failure counted
    and nothing set aside on file: it is only unmeasured (clips one per
    sentence, as before), says so in one INFO line, and is measured again at
    the next boot.  Owner 11-25: one failure never switches off a voice that
    worked.  'boot' is the warm-up's call, 'setup' the check an install runs."""
    from tts import tts_handshake as hs
    mod, eng, voice = speech.mod, speech.eng, speech.mod.BACKEND_MMS_TTS
    mode = _voice_that_measures(speech, monkeypatch, how)
    caplog.set_level(logging.INFO)
    if where == 'boot':
        eng.measure_voice_if_unmeasured(voice, 'ta')
    else:
        result = hs.run_handshake(eng, voice, lang='ta', broadcast=False, play_audio=False)
        assert result.ok, result.err

    assert eng.speech_cost_on_file(voice, 'ta') is None
    assert voice in eng._backends, 'the measure unloaded the voice'
    assert not eng._consecutive_failures.get(voice), eng._consecutive_failures
    assert not eng._is_demoted(voice)
    assert not mod._handshake_known_failed(voice)
    path = os.environ['NUNBA_TTS_STATE_PATH']
    state = json.loads(open(path, encoding='utf-8').read()) if os.path.isfile(path) else {}
    assert voice not in (state.get('demoted') or {}), state.get('demoted')
    assert voice not in (state.get('speech_cost') or {}), state.get('speech_cost')
    why = [r for r in caplog.records if 'unmeasured' in r.getMessage()]
    assert len(why) == 1 and why[0].levelno == logging.INFO, [
        (r.levelname, r.getMessage()) for r in why]
    loud = [r.getMessage() for r in caplog.records
            if r.levelno >= logging.WARNING and r.name.startswith('tts')]
    assert not loud, loud

    # The next boot measures it again.
    mode['how'] = 'fine'
    assert eng.measure_voice_if_unmeasured(voice, 'ta') is True
    assert eng.speech_cost_on_file(voice, 'ta')


def test_piper_runs_on_the_cpu_because_the_registry_says_so(monkeypatch):
    """_runs_on_cpu reads the registry for Piper by its own name, not a
    literal: a registry without Piper gives no CPU pass."""
    from integrations.channels.media.tts_router import TTSDevice

    from tts import tts_engine as mod
    spec = type('Spec', (), {'device': TTSDevice.CPU_ONLY})()
    monkeypatch.setattr(mod, '_get_engine_registry', lambda: {'piper': spec})
    assert mod._runs_on_cpu(mod.BACKEND_PIPER) is True
    monkeypatch.setattr(mod, '_get_engine_registry', lambda: {})
    assert mod._runs_on_cpu(mod.BACKEND_PIPER) is False


# ── conf_1217 F-N1: the warm-up asks the engine, which holds both rules ──

def test_a_switch_unloads_the_active_voice_and_the_voices_that_book_room(speech, monkeypatch):
    """TTSEngine._switch_unloads is _switch_backend's own test, and the one
    main.py's warm-up asks (it wrote the active-voice leg out for one place)."""
    mod = speech.mod
    books = {'gpu_a': True, 'gpu_b': True, 'cpu': False}
    monkeypatch.setattr(mod.TTSEngine, '_books_gpu_room',
                        classmethod(lambda cls, backend: books[backend]))
    unloads = mod.TTSEngine._switch_unloads
    assert unloads('gpu_a', 'gpu_b', None) is True        # another voice booking room goes
    assert unloads('gpu_a', 'cpu', None) is False         # a CPU voice beside it stays
    assert unloads('gpu_a', 'cpu', 'cpu') is True         # unless it is the voice up
    assert unloads('gpu_a', 'gpu_a', 'gpu_a') is False    # the voice switched to stays
    assert unloads('cpu', 'gpu_b', 'gpu_b') is False      # a switch to a CPU voice unloads none


def test_set_language_changes_nothing_only_with_a_voice_up(speech):
    """TTSEngine._holds_language is set_language's early return, and the one
    main.py's warm-up asks in place of comparing with the person's language."""
    mod = speech.mod
    eng = mod.TTSEngine(auto_init=False)
    eng._language, eng._active_backend = 'ta', mod.BACKEND_NONE
    assert eng._holds_language('ta') is False             # #310: none up, its call starts one
    eng._active_backend = mod.BACKEND_MMS_TTS
    assert eng._holds_language('ta') is True
    assert eng._holds_language('en') is False
