"""An agent's portrait is stored small enough to reach a phone.

Live 12-02: Rumi's photo, a 2160x3840 phone wallpaper, was stored as sent (7.7 MB).  The tablet
loads a portrait its desktop serves over the device link, which carries at most
MAX_BODY_BYTES a reply (HARTOS mobile_adapter), so her card fell back to central, which has no
copy, and showed the stock face.  /upload/image now re-encodes an avatar that would not fit one
reply, at the largest size that fits, through HARTOS's one shrink step
(frame_store.shrink_frame); an avatar that fits is stored as sent.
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


def _png(size, mode='RGB', noise=True):
    from PIL import Image
    w, h = size
    if noise:
        img = Image.frombytes('RGB', size, os.urandom(w * h * 3))
        if mode != 'RGB':
            img = img.convert(mode)
    else:
        img = Image.new(mode, size, (200, 120, 80, 255)[:len(mode)])
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _upload(client, name, data):
    return client.post('/upload/image', content_type='multipart/form-data',
                       data={'image': (io.BytesIO(data), name), 'user_id': '7',
                             'name': 'Rumi', 'request_id': 'req-1'})


def test_a_wallpaper_too_big_for_one_link_reply_is_stored_at_the_largest_size_that_fits(
        client, tmp_path):
    from integrations.mobile_adapter.adapter import MAX_BODY_BYTES
    from integrations.vision.frame_store import shrink_frame
    from PIL import Image
    sent = _png((2160, 3840))
    assert len(sent) > MAX_BODY_BYTES   # the live case: one link reply cannot carry it
    resp = _upload(client, 'Rumi.png', sent)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    stored = tmp_path / body['file_name']
    assert body['avatar_url'] == f"/uploads/avatars/{body['file_name']}"
    assert body['file_name'].endswith('_Rumi.jpg')
    assert [p.name for p in tmp_path.iterdir()] == [body['file_name']]   # no oversize copy left
    assert stored.stat().st_size <= MAX_BODY_BYTES
    with Image.open(stored) as img:
        assert img.format == 'JPEG'
        w, h = img.size
    assert abs(w / h - 2160 / 3840) < 0.01   # the same picture, only smaller
    if h < 3840:   # shrunk only as far as needed: twice this size does not fit
        assert len(shrink_frame(sent, max_side=h * 2)) > MAX_BODY_BYTES


def test_an_avatar_that_fits_one_reply_is_kept_as_sent_however_many_pixels(client, tmp_path):
    sent = _png((3000, 3000), noise=False)   # large in pixels, small in bytes
    body = _upload(client, 'face.png', sent).get_json()
    assert body['file_name'].endswith('_face.png')
    assert (tmp_path / body['file_name']).read_bytes() == sent


def _cutout(size):
    """An RGBA PNG as an avatar's cut-out is (HARTOS bg_remove, owner 12-07): a clear border,
    nothing under it, around an opaque and busy person, so it does not compress small."""
    import numpy as np
    from PIL import Image
    w, h = size
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[h // 8: 7 * h // 8, w // 8: 7 * w // 8, :3] = np.frombuffer(
        os.urandom((3 * h // 4) * (3 * w // 4) * 3), dtype=np.uint8).reshape(3 * h // 4, 3 * w // 4, 3)
    rgba[h // 8: 7 * h // 8, w // 8: 7 * w // 8, 3] = 255
    buf = io.BytesIO()
    Image.fromarray(rgba, mode='RGBA').save(buf, format='PNG')
    return buf.getvalue()


def test_a_transparent_avatar_too_big_for_one_reply_is_shrunk_and_stays_transparent(
        client, tmp_path):
    """A cut-out keeps its transparency, and one over the link's limit is shrunk into a PNG that
    keeps it.  Kept as sent, as until 12-07, a phone could not load it and showed the stock
    face (Rumi, 12-02); a JPEG would turn its clear pixels black."""
    from integrations.mobile_adapter.adapter import MAX_BODY_BYTES
    from PIL import Image
    sent = _cutout((1800, 1800))
    assert len(sent) > MAX_BODY_BYTES
    body = _upload(client, 'cutout.png', sent).get_json()
    stored = tmp_path / body['file_name']
    assert body['file_name'].endswith('_cutout.png')
    assert [p.name for p in tmp_path.iterdir()] == [body['file_name']]   # no oversize copy left
    assert stored.stat().st_size <= MAX_BODY_BYTES
    with Image.open(stored) as img:
        assert img.format == 'PNG' and img.mode == 'RGBA'
        assert max(img.size) < 1800
        assert img.getpixel((1, 1))[3] == 0                                 # still clear
        assert img.getpixel((img.width // 2, img.height // 2))[3] == 255    # the person opaque


def test_a_transparent_avatar_that_fits_one_reply_is_kept_as_sent(client, tmp_path):
    sent = _cutout((400, 400))
    body = _upload(client, 'small_cutout.png', sent).get_json()
    assert body['file_name'].endswith('_small_cutout.png')
    assert (tmp_path / body['file_name']).read_bytes() == sent


def test_bytes_that_are_no_image_are_kept_as_sent(client, tmp_path):
    body = _upload(client, 'avatar.png', b'fake avatar').get_json()
    assert (tmp_path / body['file_name']).read_bytes() == b'fake avatar'
