"""An avatar photo loses its background on upload, by HARTOS's managed model.

Owner 2026-12-02: "the avatr upload is not doing BG removal?" - "the same one in makeittalk";
12-03: "shd be packaged within our code and model management of hartos".  MakeItTalk's
/upload_image/ sends the photo to its remove_bg service; /upload/image here hands it to HARTOS
(integrations/vision/bg_remove.remove_background, the U^2-Net human-seg row of the model
catalog) before the size bound, so the cut-out is what is stored, recorded and served.  The
photo is stored as sent whenever no cut-out comes back (no model here yet, offline, a photo over
the decode limit, an error): an upload is never failed by it.  The photo as sent is kept beside
its cut-out.
"""
import io
import os
import sys

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


@pytest.fixture
def client(tmp_path, tmp_path_factory, monkeypatch):
    from flask import Flask

    from routes import db_routes, upload_routes
    monkeypatch.setattr(db_routes, 'DB_PATH', tmp_path_factory.mktemp('db') / 'nunba_db.sqlite')
    db_routes._init_db()
    monkeypatch.setattr(upload_routes, 'AVATAR_DIR', tmp_path)
    app = Flask(__name__)
    app.config['TESTING'] = True
    app.register_blueprint(upload_routes.upload_bp)
    return app.test_client()


@pytest.fixture
def cut(monkeypatch):
    """HARTOS's remover, stubbed: it writes <stem>_nobg.png beside the photo, as the real one
    does, and records what it was handed."""
    from integrations.vision import bg_remove
    seen = []

    def remove_background(src, size=None, noise=False):
        from PIL import Image
        seen.append(os.path.basename(str(src)))
        with Image.open(src) as img:
            w, h = img.size
        dst = src.with_name(f'{src.stem}_nobg.png')
        if noise:   # a cut-out too big for one device-link reply
            Image.frombytes('RGB', (w, h), os.urandom(w * h * 3)).save(dst)
        else:
            Image.new('RGB', (w, h), (255, 255, 255)).save(dst)
        return dst
    monkeypatch.setattr(bg_remove, 'remove_background', remove_background)
    return seen


def _photo(size=(300, 400)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', size, (200, 150, 120)).save(buf, format='JPEG')
    return buf.getvalue()


def _upload(client, name, data, remove_bg=None):
    form = {'image': (io.BytesIO(data), name), 'user_id': '7', 'name': 'Rumi',
            'request_id': 'req-1'}
    if remove_bg is not None:  # #201: sent only when the client says it
        form['remove_bg'] = remove_bg
    return client.post('/upload/image', content_type='multipart/form-data', data=form)


def test_the_cut_out_is_what_is_stored_recorded_and_served(client, tmp_path, cut):
    from routes import db_routes
    resp = _upload(client, 'Rumi.jpg', _photo())
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert cut and cut[0].endswith('_Rumi.jpg'), 'the photo as saved went to HARTOS'
    assert body['file_name'].endswith('_Rumi_nobg.png')
    assert body['avatar_url'] == f"/uploads/avatars/{body['file_name']}"
    # The photo as sent stays beside the cut-out (review of #122 F7: a deleted original can
    # never be cut again by a better model); the cut-out is what is served.
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([cut[0], body['file_name']])
    conn = db_routes._get_db()
    try:
        row = conn.execute('SELECT image_url FROM teacher_avatar WHERE teacher_avatar_id = ?',
                           (body['teacher_avatar_id'],)).fetchone()
    finally:
        conn.close()
    assert row[0] == body['avatar_url']


def test_a_cut_out_too_big_for_the_phone_is_bounded_after_the_cut(client, tmp_path, monkeypatch,
                                                                    cut):
    from integrations.mobile_adapter.adapter import MAX_BODY_BYTES
    from integrations.vision import bg_remove
    real_stub = bg_remove.remove_background
    monkeypatch.setattr(bg_remove, 'remove_background',
                        lambda src: real_stub(src, noise=True))
    body = _upload(client, 'Rumi.jpg', _photo((1500, 2000))).get_json()
    stored = tmp_path / body['file_name']
    assert body['file_name'].endswith('_Rumi_nobg.jpg')
    assert stored.stat().st_size <= MAX_BODY_BYTES
    assert '_Rumi_nobg.png' not in ' '.join(p.name for p in tmp_path.iterdir())  # no oversize copy


@pytest.mark.parametrize('answer', ['none', 'raises'])
def test_no_cut_out_keeps_the_photo_as_sent(client, tmp_path, monkeypatch, answer):
    from integrations.vision import bg_remove

    def remove_background(src):
        if answer == 'raises':
            raise RuntimeError('boom')
        return None
    monkeypatch.setattr(bg_remove, 'remove_background', remove_background)
    sent = _photo()
    resp = _upload(client, 'Rumi.jpg', sent)
    assert resp.status_code == 200
    body = resp.get_json()
    assert body['file_name'].endswith('_Rumi.jpg')
    assert (tmp_path / body['file_name']).read_bytes() == sent


# #201, owner 2026-12-08: "bacground removal shd be made optional in avatar upload i guess in all
# clients and places where we upload one".  A client's form says remove_bg (the name MakeItTalk's
# own routes read for the same choice); a client that says nothing keeps the cut, as before.

def test_a_client_that_says_no_keeps_the_photo_as_sent(client, tmp_path, cut):
    from routes import db_routes
    sent = _photo()
    resp = _upload(client, 'Rumi.jpg', sent, 'false')
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert cut == [], 'the photo must not go to the remover'
    assert body['file_name'].endswith('_Rumi.jpg')
    assert [p.name for p in tmp_path.iterdir()] == [body['file_name']]   # no cut-out beside it
    assert (tmp_path / body['file_name']).read_bytes() == sent
    conn = db_routes._get_db()
    try:
        row = conn.execute('SELECT image_url FROM teacher_avatar WHERE teacher_avatar_id = ?',
                           (body['teacher_avatar_id'],)).fetchone()
    finally:
        conn.close()
    assert row[0] == body['avatar_url'] == f"/uploads/avatars/{body['file_name']}"


@pytest.mark.parametrize('remove_bg', [None, 'true'])
def test_a_client_that_says_yes_or_nothing_gets_the_cut_as_before(client, cut, remove_bg):
    body = _upload(client, 'Rumi.jpg', _photo(), remove_bg).get_json()
    assert len(cut) == 1
    assert body['file_name'].endswith('_Rumi_nobg.png')


def test_a_photo_kept_as_sent_is_still_bounded_for_the_phone(client, tmp_path, cut):
    """The device-link size bound (_bounded_avatar) runs whether or not the cut does."""
    from integrations.mobile_adapter.adapter import MAX_BODY_BYTES
    from PIL import Image
    buf = io.BytesIO()
    Image.frombytes('RGB', (1500, 2000), os.urandom(1500 * 2000 * 3)).save(buf, format='PNG')
    assert len(buf.getvalue()) > MAX_BODY_BYTES
    body = _upload(client, 'Rumi.png', buf.getvalue(), 'false').get_json()
    assert cut == []
    assert body['file_name'].endswith('_Rumi.jpg')
    assert (tmp_path / body['file_name']).stat().st_size <= MAX_BODY_BYTES


def test_the_faces_gender_is_asked_of_the_photo_kept_as_sent(client, cut, monkeypatch):
    """#128 runs whether or not the cut does, on the image that is stored."""
    import types

    from routes import upload_routes
    asked = []
    monkeypatch.setattr(upload_routes, '_learn_avatar_gender',
                        lambda path, avatar_id: asked.append((path.name, avatar_id)))

    class _Inline:
        def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
            self._run = lambda: target(*args, **(kwargs or {}))

        def start(self):
            self._run()
    monkeypatch.setattr(upload_routes, 'threading', types.SimpleNamespace(Thread=_Inline))
    body = _upload(client, 'Rumi.jpg', _photo(), 'false').get_json()
    assert asked == [(body['file_name'], body['teacher_avatar_id'])]
    assert asked[0][0].endswith('_Rumi.jpg')
