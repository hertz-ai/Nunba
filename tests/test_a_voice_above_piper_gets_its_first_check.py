"""A voice set up above the one speaking gets its first check when nobody is being answered,
and a voice that has spoken a language here keeps its place in that language after a restart
(#148).

The defect (owner 2026-12-05, "Kokoro ... why"): Kokoro has had its venv since 10-03 and never
spoke.  Pass 1 of _select_backend_for_language keeps a voice only when a check passed in THIS
run (tts_handshake's cache lives in memory); Piper needs none.  After a restart nothing checks
an installed voice, so pass 1 always ended at Piper: 73 of 73 English picks, 12-01..12-05.

Agreed with hevolve-66e6 (12-05), reshaped by review rv_148: pass 1 also counts a good record in
THIS language (C1: mms_tts's 501 Tamil lines say nothing of its English); the voices above the
pick get one quiet check (_check_and_heal) when HARTOS's single canonical background-work gate
(dispatch.should_yield_to_user) does not ask it to yield and no line is being spoken (M1, F1; fails closed);
only a voice that fits as things stand, so nothing is swapped out for it (C2); a pass makes the
next line choose again (C3); once per voice per run; only from the engine that speaks; no other
test can start one (conftest, M3).

Real: _select_backend_for_language, _queue_first_check, _first_check_when_quiet,
_quiet_for_a_voice_check, _spoke_here_in, _record_backend_success, the record's save and load.
Faked: the import probe, the room check, the check's synthesis (_check_and_heal records the
verdict as a real check would), and the turn / person / last-chat signals.
"""
import sys
import time
import types

import pytest

from tts import tts_engine as _te

# The real job, taken before conftest's _no_real_first_voice_check replaces it for every test.
_REAL_QUEUE = _te.TTSEngine._queue_first_check


def _wait(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


@pytest.fixture
def ladder(monkeypatch, tmp_path):
    from tts import tts_handshake as hs
    te = _te
    monkeypatch.setattr(te.TTSEngine, '_queue_first_check', _REAL_QUEUE)
    monkeypatch.setenv('NUNBA_TTS_STATE_PATH', str(tmp_path / 'tts_state.json'))
    monkeypatch.setattr(te.TTSEngine, '_import_check_cache', {'_torch_cuda': True})
    monkeypatch.setattr(te, '_probe_backend_runnable', lambda backend, pkg: True)
    swaps = []
    monkeypatch.setattr(te.TTSEngine, '_vram_allows',
                        lambda self, b: swaps.append(b) or True)
    room = {}
    monkeypatch.setattr(te.TTSEngine, '_fits_now', lambda self, b: room.get(b, True))
    monkeypatch.setattr(te.TTSEngine, '_ensure_hw_detected', lambda self: None)
    monkeypatch.setattr(te.TTSEngine, '_try_auto_install_backend', lambda self, b: None)
    monkeypatch.setattr(te.TTSEngine, '_auto_install_failed', set())
    monkeypatch.setattr(te.TTSEngine, '_auto_install_pending', set())
    monkeypatch.setattr(hs, '_cache', {})
    monkeypatch.setattr(te, '_FIRST_CHECK_POLL_S', 0.01)
    # HARTOS's canonical background-work gate (dispatch.should_yield_to_user), faked from the
    # reasons it reads: a turn, a person at the desk, a recent chat or CREATE, pressure.
    sig = {'turn': False, 'person': False, 'recent': False, 'pressure': False}
    dispatch = types.ModuleType('integrations.agent_engine.dispatch')
    dispatch.should_yield_to_user = lambda: any(sig.values())
    monkeypatch.setitem(sys.modules, 'integrations.agent_engine.dispatch', dispatch)
    order = [te.BACKEND_KOKORO, te.BACKEND_PIPER]
    monkeypatch.setattr(te, '_get_lang_preference', lambda language: list(order))

    engine = te.TTSEngine(auto_init=False)
    engine.has_gpu = True
    engine._demoted_backends.clear()
    engine._voice_record.clear()
    monkeypatch.setattr(te, '_engine', engine)

    checks, verdicts = [], {}

    def check(self, backend, progress=None):
        ok = verdicts.get(backend, True)
        checks.append(backend)
        hs._cache[(backend, 'en')] = types.SimpleNamespace(ok=ok)
        if not ok:
            te.TTSEngine._auto_install_failed.add(backend)
        return types.SimpleNamespace(ok=ok)
    monkeypatch.setattr(te.TTSEngine, '_check_and_heal', check)
    return types.SimpleNamespace(te=te, engine=engine, checks=checks, verdicts=verdicts,
                                 sig=sig, room=room, order=order, swaps=swaps)


def _settled(ladder):
    return _wait(lambda: not ladder.engine._first_check_running)


def test_piper_speaks_and_the_voice_above_it_gets_one_check_when_quiet(ladder):
    assert ladder.engine._select_backend_for_language('en') == ladder.te.BACKEND_PIPER
    assert _settled(ladder)
    assert ladder.checks == [ladder.te.BACKEND_KOKORO]


def test_a_pass_makes_the_next_line_choose_its_voice_again(ladder):
    """rv_148 C3: the next line re-selects (the failure path's seam) and gets the voice."""
    ladder.engine._initialized = True  # before the select: the job it starts may run at once (R2-1)
    ladder.engine._select_backend_for_language('en')
    assert _settled(ladder)
    assert ladder.engine._initialized is False
    assert ladder.engine._select_backend_for_language('en') == ladder.te.BACKEND_KOKORO


@pytest.mark.parametrize('busy', [{'turn': True}, {'person': True}, {'recent': True},
                                  {'pressure': True}])
def test_while_someone_is_being_answered_the_check_waits(ladder, busy):
    ladder.sig.update(busy)
    ladder.engine._select_backend_for_language('en')
    time.sleep(0.3)
    assert ladder.checks == []
    # a second pick while it waits does not start another job
    assert ladder.engine._select_backend_for_language('en') == ladder.te.BACKEND_PIPER
    ladder.sig.update(turn=False, person=False, recent=False, pressure=False)
    assert _settled(ladder)
    assert ladder.checks == [ladder.te.BACKEND_KOKORO]


def test_a_voice_answered_for_while_the_job_waited_is_not_checked_again(ladder):
    """rv_148 R3-2: a load, install or heal can verify a voice before its quiet moment comes."""
    from tts import tts_handshake as hs
    ladder.sig['turn'] = True
    ladder.engine._select_backend_for_language('en')
    time.sleep(0.2)
    hs._cache[(ladder.te.BACKEND_KOKORO, 'en')] = types.SimpleNamespace(ok=True)
    ladder.sig['turn'] = False
    assert _settled(ladder)
    assert ladder.checks == []


def test_while_a_line_is_spoken_the_check_waits(ladder):
    with ladder.engine._synth_lock:
        ladder.engine._select_backend_for_language('en')
        time.sleep(0.3)
        assert ladder.checks == []
    assert _settled(ladder)
    assert ladder.checks == [ladder.te.BACKEND_KOKORO]


def test_a_gate_that_cannot_be_read_means_not_quiet(ladder, monkeypatch):
    broken = types.ModuleType('integrations.agent_engine.dispatch')
    monkeypatch.setitem(sys.modules, 'integrations.agent_engine.dispatch', broken)
    assert ladder.engine._quiet_for_a_voice_check() is False


def test_a_failure_leaves_piper_a_record_and_no_second_check(ladder):
    ladder.verdicts[ladder.te.BACKEND_KOKORO] = False
    ladder.engine._select_backend_for_language('en')
    assert _settled(ladder)
    assert ladder.te.BACKEND_KOKORO in ladder.te.TTSEngine._auto_install_failed
    assert ladder.engine._select_backend_for_language('en') == ladder.te.BACKEND_PIPER
    assert _settled(ladder)
    assert ladder.checks == [ladder.te.BACKEND_KOKORO]


def test_a_voice_that_fails_its_check_hands_on_to_the_next_one(ladder):
    """rv_148 R2-2: a voice that always fails must not keep the one below it unchecked."""
    te = ladder.te
    ladder.order[:] = [te.BACKEND_XTTS_V2, te.BACKEND_KOKORO, te.BACKEND_PIPER]
    ladder.verdicts[te.BACKEND_XTTS_V2] = False
    ladder.engine._select_backend_for_language('en')
    assert _settled(ladder)
    assert ladder.checks == [te.BACKEND_XTTS_V2, te.BACKEND_KOKORO]


def test_a_voice_that_does_not_fit_now_is_never_checked_and_nothing_is_swapped(ladder):
    """rv_148 C2: _can_run_backend's VRAM step asks for a swap; the job never reaches it."""
    te = ladder.te
    ladder.order[:] = [te.BACKEND_CHATTERBOX_TURBO, te.BACKEND_PIPER]
    ladder.room[te.BACKEND_CHATTERBOX_TURBO] = False
    assert ladder.engine._select_backend_for_language('en') == te.BACKEND_PIPER
    assert _settled(ladder)
    assert ladder.checks == []
    assert te.BACKEND_CHATTERBOX_TURBO not in ladder.swaps


def test_a_record_from_another_language_vouches_for_nothing_here(ladder):
    """rv_148 C1: mms_tts's Tamil record (501 lines) must not make it the English voice."""
    te = ladder.te
    ladder.order[:] = [te.BACKEND_KOKORO, te.BACKEND_MMS_TTS, te.BACKEND_PIPER]
    ladder.engine._voice_record[te.BACKEND_MMS_TTS] = {
        'successes': 501, 'failures': 3, 'languages': ['ta']}
    assert ladder.engine._select_backend_for_language('en') == te.BACKEND_PIPER
    assert _settled(ladder)
    assert ladder.checks == [te.BACKEND_KOKORO]
    assert ladder.engine._spoke_here_in(te.BACKEND_MMS_TTS, 'ta') is True


def test_the_voices_above_any_pick_get_their_check(ladder):
    te = ladder.te
    ladder.order[:] = [te.BACKEND_CHATTERBOX_TURBO, te.BACKEND_KOKORO, te.BACKEND_PIPER]
    ladder.engine._voice_record[te.BACKEND_KOKORO] = {
        'successes': 3, 'failures': 0, 'languages': ['en']}
    assert ladder.engine._select_backend_for_language('en') == te.BACKEND_KOKORO
    assert _settled(ladder)
    assert ladder.checks == [te.BACKEND_CHATTERBOX_TURBO]


def test_piper_gets_no_check_in_a_language_it_has_no_voice_for(ladder):
    """Build #32, 12-06 13:12:32: mms_tts spoke Tamil, Piper sat above it in the Tamil ladder,
    and the job checked Piper in Tamil.  Piper has no Tamil voice: PiperLangUnavailable, a
    crash report and a heal-Piper goal (the owner's "lots of heal TTS cards").  Pass 1 takes
    Piper with no check wherever it has the language's voice and never where it lacks one, so
    no check can change Piper's place."""
    te = ladder.te
    ladder.order[:] = [te.BACKEND_PIPER, te.BACKEND_MMS_TTS]
    ladder.engine._voice_record[te.BACKEND_MMS_TTS] = {
        'successes': 501, 'failures': 3, 'languages': ['ta']}
    assert ladder.engine._select_backend_for_language('ta') == te.BACKEND_MMS_TTS
    assert _settled(ladder)
    assert ladder.checks == []


def test_a_voice_that_has_spoken_english_here_needs_no_check_after_a_restart(ladder, tmp_path):
    te = ladder.te
    for _ in range(3):
        ladder.engine._record_backend_success(te.BACKEND_KOKORO, 'en')
    ladder.engine._save_persisted_demotions()
    again = te.TTSEngine(auto_init=False)
    assert again._voice_record[te.BACKEND_KOKORO]['languages'] == ['en']
    assert again._spoke_here_in(te.BACKEND_KOKORO, 'en') is True
    assert again._spoke_here_in(te.BACKEND_KOKORO, 'ta') is False


def test_one_failure_does_not_drop_a_voice_that_worked(ladder):
    """Owner 11-25: one failure never switches off a voice that worked."""
    ladder.engine._voice_record[ladder.te.BACKEND_KOKORO] = {
        'successes': 5, 'failures': 2, 'languages': ['en']}
    assert ladder.engine._select_backend_for_language('en') == ladder.te.BACKEND_KOKORO


def test_only_the_engine_that_speaks_starts_a_check(ladder, monkeypatch):
    monkeypatch.setattr(ladder.te, '_engine', object())
    assert ladder.engine._select_backend_for_language('en') == ladder.te.BACKEND_PIPER
    time.sleep(0.2)
    assert ladder.checks == []
    assert ladder.engine._first_check_running is False


def test_no_other_test_can_start_a_real_check():
    """conftest's _no_real_first_voice_check (rv_148 M3) is in force outside this file's fixture."""
    assert _te.TTSEngine._queue_first_check is not _REAL_QUEUE


def test_room_is_asked_of_vram_manager_without_a_swap(monkeypatch):
    """_fits_now asks VRAMManager.can_fit only: never the lifecycle's request_swap."""
    asked = []
    stub = types.ModuleType('integrations.service_tools.vram_manager')
    stub.vram_manager = types.SimpleNamespace(can_fit=lambda tool: asked.append(tool) or False)
    monkeypatch.setitem(sys.modules, 'integrations.service_tools.vram_manager', stub)
    engine = _te.TTSEngine(auto_init=False)
    tool = engine._get_vram_tool_name(_te.BACKEND_CHATTERBOX_TURBO)
    assert tool
    assert engine._fits_now(_te.BACKEND_CHATTERBOX_TURBO) is False
    assert asked == [tool]
