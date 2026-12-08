"""A reply is spoken in its avatar's gender (#123, #192).

Owner, 12-08: "the agent avatar and audio signature controlling the voice signature by
default".  HARTOS passes the avatar's gender with the line (synthesize_text voice_gender,
from core/teacher_avatar.lookup_avatar).  The gender is engine-agnostic: it rides the line's
kwargs to whichever engine speaks it, fallbacks included, and the engine's own tool picks its
preset (HARTOS kokoro_tool: 'male' -> am_adam).  An engine whose tool takes no gender still
speaks.  A line cached in the default voice is not served to a gendered avatar.
"""
import json
import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))


class _Stop(Exception):
    pass


def test_synthesize_text_passes_the_gender_on():
    import tts.tts_engine as te
    engine = MagicMock()
    with patch.object(te, 'get_tts_engine', return_value=engine):
        te.synthesize_text('Hello there.', language='en', voice_gender='male')
    assert engine.synthesize.call_args.kwargs.get('voice_gender') == 'male'


def test_no_gender_keeps_the_call_as_it_was():
    import tts.tts_engine as te
    engine = MagicMock()
    with patch.object(te, 'get_tts_engine', return_value=engine):
        te.synthesize_text('Hello there.', language='en')
    assert 'voice_gender' not in engine.synthesize.call_args.kwargs


def _engine():
    from tts.tts_engine import TTSEngine
    eng = TTSEngine.__new__(TTSEngine)
    eng._language = 'en'
    eng._active_backend = 'kokoro'
    eng._backends = {'kokoro': MagicMock()}
    eng._presynth = MagicMock(get=MagicMock(return_value=None))
    eng._pending_backend = None
    return eng


def test_a_gendered_line_is_not_served_the_default_voices_cache():
    eng = _engine()
    with patch.object(eng, '_ensure_initialized'), \
            patch.object(eng, '_speak_with_active_engine', side_effect=_Stop) as speak:
        try:
            eng.synthesize('I understand.', language='en', speed=1.0, voice_gender='male')
        except _Stop:
            pass
    assert eng._presynth.get.call_args.args[1] == 'male'
    assert speak.call_args.kwargs.get('voice_gender') == 'male'


def _adapter(fn):
    from tts.tts_engine import _SubprocessTTSBackend
    adapter = _SubprocessTTSBackend('kokoro')
    adapter._worker = MagicMock()
    adapter._synthesize_fn = fn
    return adapter


def test_the_subprocess_engine_gets_the_gender(tmp_path):
    seen = {}

    def _kokoro(text, language='en', voice=None, output_path=None, speed=1.0,
                voice_gender=None):
        seen['voice_gender'] = voice_gender
        open(output_path, 'wb').write(b'RIFF')
        return json.dumps({'path': output_path})

    out = str(tmp_path / 'k.wav')
    _adapter(_kokoro).synthesize('Hello.', output_path=out, language='en',
                                 voice_gender='male')
    assert seen['voice_gender'] == 'male'


def test_an_engine_that_takes_no_gender_still_speaks(tmp_path):
    seen = {}

    def _plain(text, language='en', voice=None, output_path=None):
        seen['spoke'] = True
        open(output_path, 'wb').write(b'RIFF')
        return json.dumps({'path': output_path})

    out = str(tmp_path / 'p.wav')
    _adapter(_plain).synthesize('Hello.', output_path=out, language='en',
                                voice_gender='male')
    assert seen.get('spoke')
