"""The desktop clipboard as the chat bar's "Paste from clipboard" button sees it.

A daemon thread polls the system clipboard every 2 s and keeps the last text
it read; main.py's GET /clipboard/latest hands that text to this machine's own
page (Demopage.handleClipboardPaste).  app.py starts the thread on the
desktop; a backend run without app.py (python main.py, CI) never starts it,
and the route answers with an empty text.

pyperclip is imported inside the poll, not at module scope: the clipboard
API can deadlock while another program holds the clipboard lock during
startup (app.py's note on its former inline copy of this loop).

HARTOS integrations/remote_desktop/clipboard_sync.py (ClipboardSync) is a
second clipboard poller, for remote-desktop sync.  It is not reused here: it
imports pyperclip at module scope and reads the clipboard in the caller's
thread on start, the startup deadlock above.  Folding the two into one
poller belongs to HARTOS, tracked in hertz-ai/HARTOS#183; until then this
one serves only the chat bar.
"""
import threading
import time

POLL_SECONDS = 2

_latest = ''
_thread = None
_start_lock = threading.Lock()


def latest():
    """The last text read from the clipboard ('' until one is read)."""
    return _latest


def poll_once():
    """Read the clipboard once and keep the text if it changed.

    A clipboard that cannot be read (no pyperclip, a headless Linux with no
    xclip, another program holding the lock) keeps the last text.
    """
    global _latest
    try:
        import pyperclip
        current = pyperclip.paste()
    except Exception:
        return
    if isinstance(current, str) and current != _latest:
        _latest = current


def _run():
    while True:
        poll_once()
        time.sleep(POLL_SECONDS)


def start():
    """Start the polling thread; a second call while it runs starts none."""
    global _thread
    with _start_lock:
        if _thread is not None and _thread.is_alive():
            return
        _thread = threading.Thread(target=_run, daemon=True, name='ClipboardMonitor')
        _thread.start()
