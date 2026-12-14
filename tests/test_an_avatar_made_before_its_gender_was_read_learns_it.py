"""An avatar made before its face's gender was read learns it when a reply reads it (#182).

Since #128 an upload asks the image model, once, whether the face is a man's or a woman's.
Every avatar uploaded before that has no gender on its row, so its agent speaks in whatever
voice the language's engine has by default (Einstein in Amy's voice, #123).  The avatar is read
by id (GET /get_image_by_id, HARTOS lookup_avatar, again every LOOKUP_TTL_S) before its agent
speaks; when that row has no gender and its image is stored on this node, the upload's own
question (upload_routes._learn_avatar_gender) is asked on the upload's background thread, after
the read has answered.  It is asked once per run: a face the model cannot read is not asked
again at every lookup, and an avatar whose upload already asked is not asked twice.  An avatar
whose image is not on this node (central's) is never asked here.

    python -m pytest tests/test_an_avatar_made_before_its_gender_was_read_learns_it.py -q
"""
import io
import os
import sys
import types

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

#: conftest's _no_real_gender_question leaves the question in place here: the model is the
#: asked fixture's stand-in.
REAL_GENDER_QUESTION = True


@pytest.fixture
def node(tmp_path, monkeypatch):
    """This node's DB and upload store in tmp_path; the image model is a stand-in that records
    each question; background work runs at start(); HARTOS's remembered lookup is a list."""
    from flask import Flask

    from core import teacher_avatar
    from routes import db_routes, upload_routes
    monkeypatch.setattr(db_routes, 'DB_PATH', tmp_path / 'nunba_db.sqlite')
    db_routes._init_db()
    monkeypatch.setattr(upload_routes, 'UPLOAD_DIR', tmp_path / 'uploads')
    monkeypatch.setattr(upload_routes, 'AVATAR_DIR', tmp_path / 'uploads' / 'avatars')
    (tmp_path / 'uploads' / 'avatars').mkdir(parents=True)
    monkeypatch.setattr(upload_routes, '_GENDER_ASKED', set(), raising=False)
    state = types.SimpleNamespace(answer='{"gender": "male"}', calls=[], forgotten=[])

    def describe(image_path, prompt=None, *, cache=False):
        state.calls.append((str(image_path), prompt))
        return state.answer
    monkeypatch.setattr(upload_routes, '_describe_image_via_llm', describe)

    class _Inline:
        def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
            self._run = lambda: target(*args, **(kwargs or {}))

        def start(self):
            self._run()
    monkeypatch.setattr(upload_routes, 'threading',
                        types.SimpleNamespace(Thread=_Inline), raising=False)
    monkeypatch.setattr(teacher_avatar, 'forget', state.forgotten.append, raising=False)
    app = Flask(__name__)
    app.config['TESTING'] = True
    app.register_blueprint(upload_routes.upload_bp)
    app.register_blueprint(db_routes.db_bp)
    state.client = app.test_client()
    state.dir = tmp_path / 'uploads' / 'avatars'
    return state


def _older_avatar(node, name='Einstein.jpg', stored=True):
    """A row as an upload before #128 left it: image stored, no gender."""
    from routes.db_routes import record_teacher_avatar
    if stored:
        from PIL import Image
        Image.new('RGB', (64, 80), (200, 150, 120)).save(node.dir / name, format='JPEG')
    avatar_id, _ = record_teacher_avatar(name, f'/uploads/avatars/{name}', '7', '', 'Einstein')
    return avatar_id


def _read(node, avatar_id):
    resp = node.client.get(f'/get_image_by_id/{avatar_id}')
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()


def test_an_older_avatar_is_asked_its_gender_when_it_is_read(node):
    from routes import upload_routes
    avatar_id = _older_avatar(node)
    assert _read(node, avatar_id)['gender'] is None, 'this read answers as the row was'
    assert node.calls == [(str((node.dir / 'Einstein.jpg').resolve()),
                           upload_routes.AVATAR_GENDER_PROMPT)]
    assert node.forgotten == [avatar_id], 'the next reply reads the answer, not memory'
    assert _read(node, avatar_id)['gender'] == 'male'


@pytest.mark.parametrize('answer', [None, '{"gender": "unsure"}'])
def test_a_face_the_model_cannot_read_is_asked_once_per_run(node, answer):
    node.answer = answer
    avatar_id = _older_avatar(node)
    for _ in range(3):
        assert _read(node, avatar_id)['gender'] is None
    assert len(node.calls) == 1


def test_an_avatar_whose_gender_is_known_is_not_asked(node):
    from routes.db_routes import record_avatar_gender
    avatar_id = _older_avatar(node)
    assert record_avatar_gender(avatar_id, 'female')
    assert _read(node, avatar_id)['gender'] == 'female'
    assert node.calls == []


def test_an_avatar_whose_image_is_not_on_this_node_is_not_asked(node):
    avatar_id = _older_avatar(node, stored=False)
    assert _read(node, avatar_id)['gender'] is None
    assert node.calls == []


def test_an_upload_that_asked_is_not_asked_again_when_read(node):
    node.answer = '{"gender": "unsure"}'
    resp = node.client.post('/upload/image', content_type='multipart/form-data',
                            data={'image': (io.BytesIO(_jpeg()), 'Rumi.jpg'), 'user_id': '7',
                                  'name': 'Rumi', 'request_id': 'req-1', 'remove_bg': 'false'})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    avatar_id = resp.get_json()['teacher_avatar_id']
    assert len(node.calls) == 1, "the upload's own question"
    assert _read(node, avatar_id)['gender'] is None
    assert len(node.calls) == 1, 'asked once in this run, by the upload'


def _jpeg():
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (300, 400), (200, 150, 120)).save(buf, format='JPEG')
    return buf.getvalue()
