"""Two starters arriving together start ONE chat server.

Seen live 2026-12-12 09:34 IST on the 8 GB desktop: one app start spawned two
4B llama-servers in the same millisecond (ports 8080 and 8082, both on the
GPU).  A third then went to the CPU and became the chat model, and the
caption server was refused for lack of room.

_start_server_once looked for the start lock and, finding none, wrote it.
Looking and writing were two steps, so two starters that looked before either
wrote both started.  A starter arriving 3 s later (the next boot) saw the lock
and waited, which is why this shows only now and then.

These tests drive the REAL _start_server_once; only the spawn and the
"does the model answer" probe are stubbed.

    python -m pytest tests/test_two_starters_at_once_start_one_chat_server.py -q
"""
import os
import sys
import threading
import time

_NUNBA = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if _NUNBA not in sys.path:
    sys.path.insert(0, _NUNBA)

from llama.llama_config import _SERVER_START_LOCK, LlamaConfig  # noqa: E402


def _cfg(tmp_path):
    """A LlamaConfig that shares config_dir with its siblings, as every
    caller's fresh LlamaConfig() does, without __init__'s installer work."""
    cfg = LlamaConfig.__new__(LlamaConfig)
    cfg.config_dir = tmp_path
    return cfg


class _Box:
    """The machine both starters share: how many servers were spawned, and
    whether one answers."""

    def __init__(self):
        self.spawns = 0
        self.serving = False
        self.guard = threading.Lock()

    def spawn(self, *_a, **_k):
        with self.guard:
            self.spawns += 1
        time.sleep(0.3)          # a model takes time to load
        self.serving = True
        return True


def _starters_that_look_together(tmp_path, monkeypatch, box, n=2):
    """n starters, each held after its FIRST look at the lock until all n
    have looked: the live case, made certain."""
    looked = threading.Barrier(n, timeout=10)
    first_look = threading.local()
    real_wait = LlamaConfig._wait_for_start_under_way

    def wait_then_meet(self, done=None):
        verdict = real_wait(self, done=done)
        if not getattr(first_look, 'done', False):
            first_look.done = True
            looked.wait()
        return verdict

    monkeypatch.setattr(LlamaConfig, '_wait_for_start_under_way', wait_then_meet)
    monkeypatch.setattr(LlamaConfig, '_do_start_server', box.spawn)
    monkeypatch.setattr(LlamaConfig, 'is_llm_available', lambda self: box.serving)

    results = []

    def run():
        results.append(_cfg(tmp_path)._start_server_once())

    threads = [threading.Thread(target=run) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not any(t.is_alive() for t in threads), "a starter never came back"
    return results


def test_two_starters_that_look_together_spawn_one_server(tmp_path, monkeypatch):
    box = _Box()
    results = _starters_that_look_together(tmp_path, monkeypatch, box)
    assert box.spawns == 1, f"{box.spawns} chat servers were spawned for one start"
    assert results == [True, True], "the starter that waited did not reuse the server"


def test_the_starter_that_waited_leaves_the_lock_to_its_holder(tmp_path, monkeypatch):
    """The lock is the holder's until its start ends: a starter that lost the
    race does not remove it on its way out."""
    box = _Box()
    lock_file = tmp_path / _SERVER_START_LOCK
    seen = []
    spawn = box.spawn

    def spawn_and_note(*a, **k):
        ok = spawn(*a, **k)
        # the other starter has had the whole load time to come and go
        seen.append(lock_file.exists())
        return ok

    box.spawn = spawn_and_note
    _starters_that_look_together(tmp_path, monkeypatch, box)
    assert seen == [True], "the lock was gone while its holder was still starting"
    assert not lock_file.exists(), "the lock outlived the start"


def test_one_starter_alone_still_starts_and_clears_the_lock(tmp_path, monkeypatch):
    box = _Box()
    monkeypatch.setattr(LlamaConfig, '_do_start_server', box.spawn)
    monkeypatch.setattr(LlamaConfig, 'is_llm_available', lambda self: box.serving)
    assert _cfg(tmp_path)._start_server_once() is True
    assert box.spawns == 1
    assert not (tmp_path / _SERVER_START_LOCK).exists()


def test_a_lock_made_but_not_filled_is_still_cleared_by_its_holder(tmp_path, monkeypatch):
    """The lock file is the holder's from the moment it exists.  A write that
    fails after the create (a full disk) must not leave the file behind for
    the next starter to wait out (review rv_dd2a F1, reproduced)."""
    import builtins

    import llama.llama_config as mod

    class _WriteFails:
        def __init__(self, f):
            self._f = f

        def __enter__(self):
            self._f.__enter__()
            return self

        def __exit__(self, *exc):
            return self._f.__exit__(*exc)

        def write(self, _text):
            raise OSError(28, 'No space left on device')

    def open_x_write_fails(path, mode='r', *a, **k):
        f = builtins.open(path, mode, *a, **k)
        return _WriteFails(f) if mode == 'x' else f

    box = _Box()
    monkeypatch.setattr(mod, 'open', open_x_write_fails, raising=False)
    monkeypatch.setattr(LlamaConfig, '_do_start_server', box.spawn)
    monkeypatch.setattr(LlamaConfig, 'is_llm_available', lambda self: box.serving)
    assert _cfg(tmp_path)._start_server_once() is True
    assert box.spawns == 1
    assert not (tmp_path / _SERVER_START_LOCK).exists(), \
        "an empty start lock was left behind after its holder's start ended"
