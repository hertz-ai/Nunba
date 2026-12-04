"""An uploaded avatar learns its face's gender, after the upload has answered (#128).

Owner 2026-12-03 ~20:40 IST: "also avatar upload shd understand the gender from the face
recognition we have".  That evening Rumi (a woman's face) spoke in a man's voice.  Nothing here
recognises faces (owner 11-29: detection only, no recognition, no stored biometrics), so the
upload asks HARTOS's one image-description path (image_describe.describe_image, every answer on
the audit trail; NOT cached: a cache file per upload is never read again and would keep each
face's gender on disk, review a3a3e08b B2) ONE fixed question, parses the JSON answer with
HARTOS's one parser (vlm.parser.extract_json) and stores 'female' or 'male' on the avatar row;
anything else leaves it NULL, which every reader takes as "no preference", exactly as today.
The question runs on a background thread: the description can take up to the main model's
timeout, and the create-agent form waits for this upload.  Once the answer is stored, HARTOS's
remembered lookup of that avatar is dropped (teacher_avatar.forget), so the next reply reads it.
An install whose avatar table predates the column gains it in place (PRAGMA + ALTER, the
actions.source pattern), so an old install's upload never fails on the new column.
Reviewed: a9bb389f (APPROVE-WITH-CHANGES), boundary agreed with hevolve-66e6.
"""
import io
import os
import sqlite3
import sys
import threading
import types

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

#: conftest's _no_real_gender_question leaves the question in place here: each test gives its
#: own model (the asked fixture).
REAL_GENDER_QUESTION = True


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
    app.register_blueprint(db_routes.db_bp)
    return app.test_client()


@pytest.fixture
def asked(monkeypatch):
    """The image model, stubbed: answers what a test sets, and records what it was asked."""
    from routes import upload_routes
    state = {'answer': None, 'calls': [], 'raise': None}

    def describe(image_path, prompt=None, *, cache=False):
        state['calls'].append((image_path, prompt, cache))
        if state['raise']:
            raise state['raise']
        return state['answer']
    monkeypatch.setattr(upload_routes, '_describe_image_via_llm', describe)
    return state


@pytest.fixture
def inline(monkeypatch):
    """upload_routes' background work runs at start(), so a test reads its result at once."""
    from routes import upload_routes
    names = []

    class _Inline:
        def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
            self._run = lambda: target(*args, **(kwargs or {}))
            names.append(name)

        def start(self):
            self._run()
    monkeypatch.setattr(upload_routes, 'threading',
                        types.SimpleNamespace(Thread=_Inline), raising=False)
    return names


@pytest.fixture
def forgotten(monkeypatch):
    from core import teacher_avatar
    seen = []
    monkeypatch.setattr(teacher_avatar, 'forget', seen.append, raising=False)
    return seen


def _photo():
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (300, 400), (200, 150, 120)).save(buf, format='JPEG')
    return buf.getvalue()


def _upload(client):
    resp = client.post('/upload/image', content_type='multipart/form-data',
                       data={'image': (io.BytesIO(_photo()), 'Rumi.jpg'), 'user_id': '7',
                             'name': 'Rumi', 'request_id': 'req-1'})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()


def _gender(client, avatar_id):
    return client.get(f'/get_image_by_id/{avatar_id}').get_json()['gender']


class TestTheFaceIsAskedOnce:
    def test_a_womans_face_is_stored_as_female(self, client, asked, inline, forgotten):
        from routes import upload_routes
        asked['answer'] = '```json\n{"gender": "female"}\n```'
        body = _upload(client)
        assert len(asked['calls']) == 1
        path, prompt, cache = asked['calls'][0]
        assert os.path.basename(path) == body['file_name'], 'the stored image is what is asked'
        assert prompt == upload_routes.AVATAR_GENDER_PROMPT and cache is False
        assert _gender(client, body['teacher_avatar_id']) == 'female'
        assert forgotten == [body['teacher_avatar_id']], 'the next reply reads it, not memory'

    def test_a_mans_face_is_stored_as_male(self, client, asked, inline, forgotten):
        asked['answer'] = '{"gender": "Male"}'
        body = _upload(client)
        assert _gender(client, body['teacher_avatar_id']) == 'male'

    @pytest.mark.parametrize('answer', [
        None, '', 'I cannot tell from this image.', '{"gender": "unsure"}',
        '{"gender": "woman"}', '{"sex": "female"}', '["female"]',
    ])
    def test_anything_else_leaves_it_unknown(self, client, asked, inline, forgotten, answer):
        asked['answer'] = answer
        body = _upload(client)
        assert _gender(client, body['teacher_avatar_id']) is None
        assert forgotten == [], 'nothing stored, nothing to forget'

    def test_a_failing_model_never_fails_the_upload(self, client, asked, inline, forgotten):
        asked['raise'] = RuntimeError('LLM down')
        body = _upload(client)
        assert _gender(client, body['teacher_avatar_id']) is None


class TestTheUploadDoesNotWait:
    def test_the_reply_comes_back_while_the_face_is_still_being_described(
            self, client, asked, forgotten):
        from routes import upload_routes
        release, entered = threading.Event(), threading.Event()

        def slow(image_path, prompt=None, *, cache=False):
            entered.set()
            release.wait(10)
            return '{"gender": "female"}'
        upload_routes._describe_image_via_llm = slow   # restored by the asked fixture
        body = _upload(client)
        assert entered.wait(5), 'the question was asked'
        assert _gender(client, body['teacher_avatar_id']) is None, 'answered before the model'
        release.set()
        for t in threading.enumerate():
            if t is not threading.current_thread() and t.name == 'avatar-gender':
                t.join(10)
        assert _gender(client, body['teacher_avatar_id']) == 'female'


class TestAnOldInstall:
    def test_an_avatar_table_without_the_column_gains_it_in_place(
            self, tmp_path, monkeypatch):
        from routes import db_routes
        db = tmp_path / 'old.sqlite'
        conn = sqlite3.connect(db)
        conn.executescript("""
            CREATE TABLE teacher_avatar (
                teacher_avatar_id INTEGER PRIMARY KEY AUTOINCREMENT,
                image_name TEXT, image_url TEXT, user_id TEXT,
                in_use INTEGER NOT NULL DEFAULT 1, is_cartoon INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1,
                upload_date TEXT NOT NULL DEFAULT (datetime('now')),
                voice_id INTEGER, request_id TEXT, name TEXT);
            INSERT INTO teacher_avatar (teacher_avatar_id, image_name, image_url, user_id)
                VALUES (1000000000, 'old.png', '/uploads/avatars/old.png', '7');
        """)
        conn.commit()
        conn.close()
        monkeypatch.setattr(db_routes, 'DB_PATH', db)
        db_routes._init_db()
        conn = sqlite3.connect(db)
        cols = {r[1] for r in conn.execute('PRAGMA table_info(teacher_avatar)')}
        old = conn.execute('SELECT gender FROM teacher_avatar').fetchone()
        conn.close()
        assert 'gender' in cols
        assert old == (None,), 'an avatar made before has no gender, as today'
        avatar_id, _ = db_routes.record_teacher_avatar('n.png', '/uploads/avatars/n.png',
                                                       '7', 'req-2', 'Rumi')
        db_routes.record_avatar_gender(avatar_id, 'female')
        conn = sqlite3.connect(db)
        assert conn.execute('SELECT gender FROM teacher_avatar WHERE teacher_avatar_id = ?',
                            (avatar_id,)).fetchone() == ('female',)
        conn.close()

    @pytest.mark.parametrize('value', ['unsure', '', None, 'Female; DROP TABLE x'])
    def test_only_female_or_male_is_ever_stored(self, client, value):
        from routes import db_routes
        avatar_id, _ = db_routes.record_teacher_avatar('n.png', '/uploads/avatars/n.png',
                                                       '7', 'req-3', 'Rumi')
        db_routes.record_avatar_gender(avatar_id, value)
        assert _gender(client, avatar_id) is None
