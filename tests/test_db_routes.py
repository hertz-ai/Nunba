"""
test_db_routes.py - Comprehensive tests for routes/db_routes.py

Covers all public functions and route handlers:
- _resolve_nunba_dir, _get_db, _init_db
- POST/GET /create_action
- GET /get_visual_bymins, /action_by_user_id
- POST/GET /conversation
- POST /db/getstudent_by_user_id, /getstudent_by_user_id
- POST /createpromptlist
- GET /getprompt/, /getprompt_onlyuserid/ (+ /getprompt_userid/), /getprompt_all/
- register_db_routes

The book library routes moved to HARTOS (integrations/learning/api_books.py)
and are tested there, in tests/unit/test_api_books.py.
"""
import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def tmp_nunba_dir(tmp_path):
    """Provide an isolated NUNBA_DATA_DIR for DB routes."""
    data_dir = tmp_path / "nunba_test"
    data_dir.mkdir()
    return str(data_dir)


@pytest.fixture
def db_app(tmp_nunba_dir, monkeypatch):
    """Create a minimal Flask app with db_routes registered, using temp DB.

    An agent's history GET tells HARTOS's face the agent was opened (#195); stubbed here, so an
    agent record on this machine can never start a real face load from a unit test (rv_a37 N3)."""
    from flask import Flask

    monkeypatch.setattr('integrations.service_tools.avatarforcing_tool.agent_opened',
                        lambda prompt_id: None)

    with patch.dict(os.environ, {"NUNBA_DATA_DIR": tmp_nunba_dir}):
        # Force reload of the module so it picks up the patched env
        import importlib

        import routes.db_routes as db_mod
        importlib.reload(db_mod)

        app = Flask(__name__, static_folder=None)
        app.config["TESTING"] = True
        db_mod.register_db_routes(app)

    # Expose module reference for direct function testing
    app._db_mod = db_mod
    return app


@pytest.fixture
def client(db_app):
    """Flask test client."""
    return db_app.test_client()


@pytest.fixture
def db_mod(db_app):
    """Direct reference to the db_routes module (already initialized)."""
    return db_app._db_mod


# ============================================================
# Unit tests: _resolve_nunba_dir
# ============================================================

class TestResolveNunbaDir:

    def test_returns_env_var_when_set(self, tmp_path):
        custom_dir = str(tmp_path / "custom")
        with patch.dict(os.environ, {"NUNBA_DATA_DIR": custom_dir}):
            from routes.db_routes import _resolve_nunba_dir
            # Re-call the function directly
            result = _resolve_nunba_dir()
            assert result == custom_dir

    def test_falls_back_to_home_documents(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NUNBA_DATA_DIR", None)
            with patch.dict("sys.modules", {"core": None, "core.platform_paths": None}):
                from routes.db_routes import _resolve_nunba_dir
                result = _resolve_nunba_dir()
                expected = os.path.join(os.path.expanduser("~"), "Documents", "Nunba")
                assert result == expected

    def test_uses_platform_paths_when_available(self):
        mock_mod = MagicMock()
        mock_mod.get_data_dir.return_value = "/custom/platform/path"
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NUNBA_DATA_DIR", None)
            with patch.dict("sys.modules", {
                "core": MagicMock(),
                "core.platform_paths": mock_mod,
            }):
                from routes.db_routes import _resolve_nunba_dir
                result = _resolve_nunba_dir()
                assert result == "/custom/platform/path"


# ============================================================
# Action routes: POST/GET /create_action
# ============================================================

class TestCreateOrGetActions:

    def test_post_creates_action(self, client):
        resp = client.post("/create_action", json={
            "user_id": 42,
            "action": "Viewed page",
            "conv_id": "conv-1",
            "zeroshot_label": "view",
            "gpt3_label": "Visual Context",
        })
        assert resp.status_code == 200
        data = resp.get_json()
        assert "action_id" in data
        assert data["status"] == "created"

    def test_post_action_text_capped_at_100(self, client):
        long_action = "x" * 200
        resp = client.post("/create_action", json={
            "user_id": 1,
            "action": long_action,
        })
        assert resp.status_code == 200
        # Verify stored value is capped
        get_resp = client.get("/create_action?user_id=1")
        actions = get_resp.get_json()
        assert len(actions) == 1
        assert len(actions[0]["action"]) == 100

    def test_post_defaults(self, client):
        resp = client.post("/create_action", json={})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] == "created"

    def test_a_caption_row_keeps_where_its_frame_came_from(self, client):
        """Owner 2026-11-10: "my images do not have source provenance?"  The
        producer states the source; a row posted without one reads None, and
        every other field reads as before."""
        client.post("/create_action", json={
            "user_id": 7, "action": "child looks at the screen",
            "zeroshot_label": "Video Reasoning", "gpt3_label": "Visual Context",
            "source": "camera|ws:127.0.0.1:61167"})
        client.post("/create_action", json={
            "user_id": 7, "action": "an older producer",
            "zeroshot_label": "Video Reasoning", "gpt3_label": "Visual Context"})
        newest, first = client.get("/create_action?user_id=7").get_json()
        assert first["source"] == "camera|ws:127.0.0.1:61167"
        assert first["action"] == "child looks at the screen"
        assert first["gpt3_label"] == "Visual Context"
        assert newest["source"] is None
        by_mins = client.get("/get_visual_bymins?user_id=7&mins=5").get_json()
        assert {r["source"] for r in by_mins} == {"camera|ws:127.0.0.1:61167", None}

    def test_a_database_from_an_older_build_gains_the_source_column(self, tmp_nunba_dir):
        """The actions table of an installed node predates the column: it is
        added in place and the old rows still read back."""
        import importlib
        import sqlite3
        # Where db_routes keeps it: <NUNBA_DATA_DIR>/data/nunba_db.sqlite.
        os.makedirs(os.path.join(tmp_nunba_dir, "data"), exist_ok=True)
        old = sqlite3.connect(os.path.join(tmp_nunba_dir, "data", "nunba_db.sqlite"))
        old.executescript("""
            CREATE TABLE actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, conv_id TEXT,
                user_id INTEGER NOT NULL, action TEXT NOT NULL,
                zeroshot_label TEXT DEFAULT '', gpt3_label TEXT DEFAULT '',
                created_date TEXT NOT NULL DEFAULT (datetime('now')), updated_at TEXT);
            INSERT INTO actions (user_id, action) VALUES (5, 'from the old build');
        """)
        old.commit()
        old.close()
        from flask import Flask
        with patch.dict(os.environ, {"NUNBA_DATA_DIR": tmp_nunba_dir}):
            import routes.db_routes as db_mod
            importlib.reload(db_mod)
            importlib.reload(db_mod)        # a second start changes nothing
            app = Flask(__name__, static_folder=None)
            db_mod.register_db_routes(app)
        old_client = app.test_client()
        rows = old_client.get("/create_action?user_id=5").get_json()
        assert [(r["action"], r["source"]) for r in rows] == [("from the old build", None)]
        old_client.post("/create_action", json={
            "user_id": 5, "action": "new", "source": "screen|desktop-capture"})
        assert old_client.get("/create_action?user_id=5").get_json()[0]["source"] == \
            "screen|desktop-capture"

    def test_get_actions_by_user_id(self, client):
        # Create two actions for user 99
        client.post("/create_action", json={"user_id": 99, "action": "a1"})
        client.post("/create_action", json={"user_id": 99, "action": "a2"})
        # Create one for different user
        client.post("/create_action", json={"user_id": 100, "action": "a3"})

        resp = client.get("/create_action?user_id=99")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) == 2

    def test_get_actions_no_user_id_returns_empty(self, client):
        resp = client.get("/create_action")
        assert resp.status_code == 200
        assert resp.get_json() == []

    def test_get_actions_nonexistent_user_returns_empty(self, client):
        resp = client.get("/create_action?user_id=9999")
        assert resp.status_code == 200
        assert resp.get_json() == []


# ============================================================
# Visual/time-window routes: GET /get_visual_bymins
# ============================================================

class TestGetVisualByMins:

    def test_no_user_id_returns_empty(self, client):
        resp = client.get("/get_visual_bymins")
        assert resp.status_code == 200
        assert resp.get_json() == []

    def test_returns_recent_actions(self, client):
        # Insert an action (should be within last 60 mins)
        client.post("/create_action", json={
            "user_id": 5, "action": "recent", "gpt3_label": "Visual Context",
        })
        resp = client.get("/get_visual_bymins?user_id=5&mins=60")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) >= 1

    def test_action_by_user_id_alias(self, client):
        client.post("/create_action", json={"user_id": 6, "action": "test"})
        resp = client.get("/action_by_user_id?user_id=6")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) >= 1

    def test_default_mins_is_60(self, client):
        """When mins param is absent, defaults to 60."""
        client.post("/create_action", json={"user_id": 7, "action": "x"})
        resp = client.get("/get_visual_bymins?user_id=7")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) >= 1


# ============================================================
# Conversation routes: POST/GET /conversation
# ============================================================

class TestConversation:

    def test_post_creates_conversation(self, client):
        resp = client.post("/conversation", json={
            "user_id": 10,
            "request": "What is AI?",
            "response": "AI is...",
            "topic": "general",
            "request_id": "req-001",
        })
        assert resp.status_code == 200
        data = resp.get_json()
        assert "conv_id" in data

    def test_post_defaults(self, client):
        resp = client.post("/conversation", json={"user_id": 1})
        assert resp.status_code == 200
        data = resp.get_json()
        assert "conv_id" in data

    def test_get_by_user_id(self, client):
        client.post("/conversation", json={"user_id": 20, "topic": "math"})
        client.post("/conversation", json={"user_id": 20, "topic": "science"})
        resp = client.get("/conversation?user_id=20")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) == 2

    def test_get_by_topic(self, client):
        client.post("/conversation", json={"user_id": 30, "topic": "art"})
        client.post("/conversation", json={"user_id": 30, "topic": "music"})
        resp = client.get("/conversation?user_id=30&topic=art")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) == 1
        assert data[0]["topic"] == "art"

    def test_get_by_request_id(self, client):
        client.post("/conversation", json={"user_id": 40, "request_id": "unique-req"})
        resp = client.get("/conversation?request_id=unique-req")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) == 1

    def test_get_with_limit(self, client):
        for i in range(5):
            client.post("/conversation", json={"user_id": 50, "topic": f"t{i}"})
        resp = client.get("/conversation?user_id=50&limit=2")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) == 2

    def test_get_no_filters_returns_all(self, client):
        client.post("/conversation", json={"user_id": 60})
        resp = client.get("/conversation")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) >= 1

    def test_revision_truthy(self, client):
        resp = client.post("/conversation", json={"user_id": 1, "revision": True})
        assert resp.status_code == 200


class TestConversationHistoryIds:
    """GET /conversation for the desktop's owner also returns the rows the
    page wrote under this device's anonymous ids.

    Measured 2026-11-04 on the desktop: the owner (10202) signed in on 09-25;
    the page's rows from before that sit under d68c9dee-... (590 rows, a guest
    account HARTOS registered for this device) and 'guest' (64 rows), and the
    page asked only for 10202's, so the Aug-Sep chats never came back.
    """

    @staticmethod
    def _post(client, user_id, text):
        client.post("/conversation", json={
            "user_id": user_id, "topic": "agent_54", "request": text, "response": "ok"})

    def _post_all(self, client):
        for uid, text in (("10202", "signed in"), ("d68c9dee-guest", "as forgeki"),
                          ("guest", "no id yet"), ("g_02d12543ce57f2b2", "desktop guest"),
                          ("7777", "someone else")):
            self._post(client, uid, text)

    def test_owner_gets_the_rows_of_this_devices_guest_ids(self, client, db_mod, monkeypatch):
        monkeypatch.setattr("desktop.guest_identity.get_desktop_owner_id", lambda: "10202")
        # raising=False: on the route before this fix the GET itself is what
        # fails (it returns the 10202 rows only), not the missing helper.
        monkeypatch.setattr(db_mod, "_device_guest_ids",
                            lambda: {"guest", "g_02d12543ce57f2b2", "d68c9dee-guest"},
                            raising=False)
        self._post_all(client)
        rows = client.get("/conversation?user_id=10202&topic=agent_54").get_json()
        assert sorted(r["request"] for r in rows) == [
            "as forgeki", "desktop guest", "no id yet", "signed in"]

    def test_anyone_else_gets_only_their_own_rows(self, client, db_mod, monkeypatch):
        monkeypatch.setattr("desktop.guest_identity.get_desktop_owner_id", lambda: "10202")
        guest_ids = MagicMock(return_value={"guest", "d68c9dee-guest"})
        monkeypatch.setattr(db_mod, "_device_guest_ids", guest_ids)
        self._post_all(client)
        rows = client.get("/conversation?user_id=7777&topic=agent_54").get_json()
        assert [r["request"] for r in rows] == ["someone else"]
        guest_ids.assert_not_called()

    def test_an_unreadable_owner_gives_the_users_own_rows_only(self, client, db_mod, monkeypatch):
        def broken():
            raise OSError("user_data.json unreadable")
        monkeypatch.setattr("desktop.guest_identity.get_desktop_owner_id", broken)
        monkeypatch.setattr(db_mod, "_device_guest_ids", lambda: {"guest", "d68c9dee-guest"})
        self._post_all(client)
        rows = client.get("/conversation?user_id=10202&topic=agent_54").get_json()
        assert [r["request"] for r in rows] == ["signed in"]

    def test_device_guest_ids_are_the_placeholder_desktop_guest_and_its_guest_accounts(
            self, db_mod, monkeypatch):
        monkeypatch.setattr("desktop.guest_identity.get_guest_id", lambda: "g_02d12543ce57f2b2")
        monkeypatch.setattr(db_mod, "_NODE_DEVICE_ID", "679f1a3d8563")
        session = MagicMock()
        session.__enter__ = MagicMock(return_value=session)
        session.__exit__ = MagicMock(return_value=False)
        (session.query.return_value.join.return_value.filter.return_value
         .all.return_value) = [("d68c9dee-guest", "guest"), ("10203", "human")]
        models = MagicMock(db_session=MagicMock(return_value=session))
        with patch.dict("sys.modules", {"integrations": MagicMock(), "integrations.social": MagicMock(),
                                         "integrations.social.models": models}):
            ids = db_mod._device_guest_ids()
        # A recovered account that is no longer a guest is a person's account.
        assert ids == {"guest", "g_02d12543ce57f2b2", "d68c9dee-guest"}

    def test_without_a_device_id_no_guest_account_is_looked_up(self, db_mod, monkeypatch):
        monkeypatch.setattr("desktop.guest_identity.get_guest_id", lambda: "g_02d12543ce57f2b2")
        monkeypatch.setattr(db_mod, "_NODE_DEVICE_ID", None)
        models = MagicMock()
        with patch.dict("sys.modules", {"integrations": MagicMock(), "integrations.social": MagicMock(),
                                         "integrations.social.models": models}):
            ids = db_mod._device_guest_ids()
        assert ids == {"guest", "g_02d12543ce57f2b2"}
        models.db_session.assert_not_called()


# ============================================================
# Student/user profile: POST /db/getstudent_by_user_id
# ============================================================

class TestGetStudentByUserId:

    def test_fallback_returns_defaults(self, client):
        """When social DB is unavailable, returns default profile."""
        resp = client.post("/db/getstudent_by_user_id", json={"user_id": 123})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["user_id"] == 123
        assert data["preferred_language"] == "English"
        assert data["display_name"] == "User 123"

    def test_alias_route(self, client):
        resp = client.post("/getstudent_by_user_id", json={"user_id": 456})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["user_id"] == 456

    def test_social_db_user_found(self, client):
        """When social user exists, returns their data."""
        mock_user = MagicMock()
        mock_user.id = 7
        mock_user.preferred_language = "Spanish"
        mock_user.standard = "10th"
        mock_user.board = "CBSE"
        mock_user.display_name = "TestUser"
        mock_user.email = "test@example.com"

        mock_session = MagicMock()
        mock_session.__enter__ = MagicMock(return_value=mock_session)
        mock_session.__exit__ = MagicMock(return_value=False)
        mock_session.query.return_value.get.return_value = mock_user

        with patch.dict("sys.modules", {
            "integrations": MagicMock(),
            "integrations.social": MagicMock(),
            "integrations.social.models": MagicMock(
                User=MagicMock,
                db_session=MagicMock(return_value=mock_session),
            ),
        }):
            resp = client.post("/db/getstudent_by_user_id", json={"user_id": 7})
            assert resp.status_code == 200
            data = resp.get_json()
            assert data["preferred_language"] == "Spanish"
            assert data["display_name"] == "TestUser"

    def test_default_user_id_zero(self, client):
        resp = client.post("/db/getstudent_by_user_id", json={})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["user_id"] == 0


# ============================================================
# Prompt (agent) routes
# ============================================================

class TestCreatePromptList:

    def test_sync_prompts(self, client):
        resp = client.post("/createpromptlist", json={
            "listprompts": [
                {"prompt_id": "agent-1", "prompt": "Do X", "user_id": 1, "name": "Agent One"},
                {"prompt_id": "agent-2", "prompt": "Do Y", "user_id": 1, "name": "Agent Two"},
            ]
        })
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] == "ok"
        assert data["synced"] == 2

    def test_skips_entries_without_prompt_id(self, client):
        resp = client.post("/createpromptlist", json={
            "listprompts": [
                {"prompt": "No ID here", "user_id": 1},
                {"prompt_id": "valid-1", "prompt": "Has ID", "user_id": 1},
            ]
        })
        data = resp.get_json()
        assert data["synced"] == 1

    def test_empty_list(self, client):
        resp = client.post("/createpromptlist", json={"listprompts": []})
        data = resp.get_json()
        assert data["synced"] == 0

    def test_merge_preserves_existing_fields(self, client):
        # Create initial prompt
        client.post("/createpromptlist", json={
            "listprompts": [{"prompt_id": "merge-test", "prompt": "Original", "name": "OG"}]
        })
        # Update with partial data
        client.post("/createpromptlist", json={
            "listprompts": [{"prompt_id": "merge-test", "name": "Updated Name"}]
        })
        # Fetch and verify merge
        resp = client.get("/getprompt/?prompt_id=merge-test")
        data = resp.get_json()
        assert data["name"] == "Updated Name"
        # goal should still be "Original" from the first sync
        assert data["prompt"] == "Original"


class TestGetPrompt:

    def test_missing_prompt_id_returns_400(self, client):
        resp = client.get("/getprompt/")
        assert resp.status_code == 400
        assert "error" in resp.get_json()

    def test_nonexistent_prompt_returns_404(self, client):
        resp = client.get("/getprompt/?prompt_id=doesnotexist")
        assert resp.status_code == 404

    def test_existing_prompt_returns_data(self, client):
        client.post("/createpromptlist", json={
            "listprompts": [{"prompt_id": "fetch-me", "prompt": "Goal", "name": "FetchAgent", "user_id": 5}]
        })
        resp = client.get("/getprompt/?prompt_id=fetch-me")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["prompt_id"] == "fetch-me"
        assert data["name"] == "FetchAgent"
        assert data["source"] == "local"


# Both spellings are live client calls; see get_prompt_by_user's docstring.
GETPROMPT_BY_USER_PATHS = ("/getprompt_onlyuserid/", "/getprompt_userid/")


@pytest.mark.parametrize("path", GETPROMPT_BY_USER_PATHS)
class TestGetPromptByUser:

    def test_returns_user_prompts(self, client, path):
        client.post("/createpromptlist", json={
            "listprompts": [
                {"prompt_id": "u1-agent", "user_id": 10, "name": "A"},
                {"prompt_id": "u2-agent", "user_id": 20, "name": "B"},
            ]
        })
        resp = client.get(f"{path}?user_id=10")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) == 1
        assert data[0]["prompt_id"] == "u1-agent"

    def test_no_user_id_returns_all(self, client, path):
        client.post("/createpromptlist", json={
            "listprompts": [
                {"prompt_id": "all-1", "user_id": 1, "name": "X"},
                {"prompt_id": "all-2", "user_id": 2, "name": "Y"},
            ]
        })
        resp = client.get(path)
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) >= 2

    def test_filters_out_recipe_and_vlm_files(self, client, db_mod, path):
        """Files with _recipe or _vlm_agent in name should be excluded."""
        prompts_dir = db_mod._get_prompts_dir()
        # Write a recipe file directly
        recipe_file = prompts_dir / "test_recipe.json"
        recipe_file.write_text(json.dumps({"user_id": 1, "name": "recipe"}))
        vlm_file = prompts_dir / "test_vlm_agent.json"
        vlm_file.write_text(json.dumps({"user_id": 1, "name": "vlm"}))

        resp = client.get(f"{path}?user_id=1")
        data = resp.get_json()
        names = [p["name"] for p in data]
        assert "recipe" not in names
        assert "vlm" not in names


class TestGetAllPrompts:

    def test_an_agent_its_creator_made_private_is_not_listed(self, client, db_mod):
        """The create form's "Make this agent public" (owner 2026-11-28), kept
        on the record as is_public by HARTOS: an unticked one is no public
        agent here either.  A record that names no choice is listed, as before."""
        prompts_dir = db_mod._get_prompts_dir()
        prompts_dir.mkdir(parents=True, exist_ok=True)
        for stem, choice in (("8801", False), ("8802", True), ("8803", None)):
            record = {"user_id": 7, "name": f"agent {stem}", "goal": "g"}
            if choice is not None:
                record["is_public"] = choice
            (prompts_dir / f"{stem}.json").write_text(json.dumps(record), encoding="utf-8")
        listed = {p["prompt_id"] for p in client.get("/getprompt_all/").get_json()}
        assert "8801" not in listed
        assert {"8802", "8803"} <= listed

    def test_returns_all_prompts(self, client):
        client.post("/createpromptlist", json={
            "listprompts": [
                {"prompt_id": "pub-1", "user_id": 1, "name": "P1"},
                {"prompt_id": "pub-2", "user_id": 2, "name": "P2"},
            ]
        })
        resp = client.get("/getprompt_all/")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) >= 2

    def test_excludes_build_artifacts_but_keeps_underscore_agent_ids(
            self, client, db_mod):
        """Only agent records — not the build files beside them.

        Measured live 2026-09-06 against the running app: GET /getprompt_all/
        returned 1,844 rows, of which 1,161 (63%) were not agents —

            588  per-action    {pid}_{flow}_{n}      e.g. 10009855073_0_10
            386  personality   {pid}_personality
            187  proposal      {pid}.proposed.rN

        and 974/974 of those ids were EXACTLY a .json filename stem in the
        prompts directory, because the handler does `prompt_id = f.stem` over
        every file whose name lacks '_recipe' / '_vlm_agent'.  979 of them
        carried an empty prompt body and defaulted to user_id 0.

        The filter must key on the artifact SHAPES.  HARTOS's sibling
        (/prompts/public) uses `'_' not in fname`, which is too aggressive
        here: 9 legitimate agents carry underscores in their ids
        (hive_economics_*, hive_infra_*, p2p_food_*, p2p_bills_*,
        p2p_rental_*) and a blanket underscore rule silently drops them.
        """
        prompts_dir = db_mod._get_prompts_dir()

        artifacts = [
            "10009855073_0_10",        # per-action
            "10009855073_0_3",         # per-action
            "10009855073_0_recipe",    # assembled recipe
            "12165936867_personality",  # personality
            "10009855073.proposed.r0",  # proposal variant
            "10009855073.proposed.r1",
            # The plan waiting on its creator's approval card (HARTOS
            # _hold_for_the_creator writes {pid}.proposed.json on every hold
            # and keeps it after approve or deny; review of HARTOS 06f729559).
            "10009855073.proposed",
            # Per-action file whose PARENT id is a UUID, not digits.  Live
            # 2026-09-06 the registry carried exactly one:
            # c38e8b7c-ccbc-4127-a0a4-7604f69f9203_0_1, with an empty prompt
            # body.  An artifact pattern anchored as ^\d+_\d+_\d+$ matches only
            # numeric parents and lets this through.
            "c38e8b7c-ccbc-4127-a0a4-7604f69f9203_0_1",
        ]
        for stem in artifacts:
            (prompts_dir / f"{stem}.json").write_text(
                json.dumps({"user_id": 0, "name": stem}), encoding="utf-8")

        real_agents = [
            "10009855073",              # ordinary numeric id
            "hive_economics_d2f34440",  # underscores, but a REAL agent
            "p2p_food_2d57bc33",
            # Near misses of the plan names, which HARTOS's
            # is_proposed_plan_filename does not match: a filter wider than
            # HARTOS's naming rule would hide these real agents (review of
            # 38e6dd78, two surviving mutants).
            "12.proposedx",
            "12proposed",
            "hive_proposed_9",
            "12.proposed.rx",
        ]
        for stem in real_agents:
            (prompts_dir / f"{stem}.json").write_text(
                json.dumps({"user_id": 7, "name": stem, "goal": "real work"}),
                encoding="utf-8")

        data = client.get("/getprompt_all/").get_json()
        returned = {p["prompt_id"] for p in data}

        leaked = sorted(returned & set(artifacts))
        assert not leaked, (
            f"build artifacts surfaced as agents: {leaked}. These are files "
            "the pipeline writes beside an agent, not agents — live this put "
            "1,161 non-agents (63%) into the registry.")

        missing = sorted(set(real_agents) - returned)
        assert not missing, (
            f"real agents were filtered out: {missing}. An underscore in the "
            "id does not make a file an artifact — excluding on any '_' drops "
            "the 9 live hive_*/p2p_* agents.")


# ============================================================
# register_db_routes
# ============================================================

class TestRegisterDbRoutes:

    def test_registration_keeps_the_nodes_device_id(self, db_mod):
        from flask import Flask
        db_mod.register_db_routes(Flask(__name__), device_id="679f1a3d8563")
        assert db_mod._NODE_DEVICE_ID == "679f1a3d8563"

    def test_registers_blueprint(self, db_mod):
        from flask import Flask
        app = Flask(__name__)
        db_mod.register_db_routes(app)
        # Check some expected rules exist
        rules = [r.rule for r in app.url_map.iter_rules()]
        assert "/create_action" in rules
        assert "/conversation" in rules
        assert "/createpromptlist" in rules
        # The book library is HARTOS's (integrations/learning/api_books.py) on
        # every node; registering it here too would be a second, drifting copy.
        for moved in ("/db/layout", "/db/layouts", "/db/pdf_file", "/db/pdf_files",
                      "/add_batch_layouts"):
            assert moved not in rules


# ============================================================
# GET /conversation?before=: the older pages of an agent's chat
# ============================================================

class TestConversationBefore:
    """The page reads an agent's newest 100 rows first and the older ones as the
    person scrolls up (owner 2026-12-13: "load the last 100 messages chunk first
    folowed by the older on scrolling up just like whatsapp teams").  ``before``
    is the oldest created_date the page holds; ``before_id`` its conv_id."""

    TOPIC = "agent_54"

    def _rows(self, client, db_mod, dates, user_id=70):
        """One row per date, request 'q<i>', created_date as given."""
        ids = []
        for i, _ in enumerate(dates):
            resp = client.post("/conversation", json={
                "user_id": user_id, "topic": self.TOPIC, "request": f"q{i}", "response": f"a{i}"})
            ids.append(resp.get_json()["conv_id"])
        conn = db_mod._get_db()
        try:
            for conv_id, date in zip(ids, dates):
                conn.execute("UPDATE conversations SET created_date = ? WHERE conv_id = ?",
                             (date, conv_id))
            conn.commit()
        finally:
            conn.close()
        return ids

    @staticmethod
    def _dates(n):
        return [f"2026-12-13T06:{i:02d}:00+00:00" for i in range(n)]

    def test_before_gives_the_rows_strictly_older_newest_first(self, client, db_mod):
        self._rows(client, db_mod, self._dates(6))
        rows = client.get(f"/conversation?user_id=70&topic={self.TOPIC}&limit=2"
                          f"&before=2026-12-13T06:04:00%2B00:00").get_json()
        assert [r["request"] for r in rows] == ["q3", "q2"]

    def test_pages_walk_the_whole_chat_once(self, client, db_mod):
        self._rows(client, db_mod, self._dates(7))
        seen = []
        rows = client.get(f"/conversation?user_id=70&topic={self.TOPIC}&limit=3").get_json()
        while rows:
            seen.extend(r["request"] for r in rows)
            oldest = rows[-1]["created_date"].replace("+", "%2B")
            rows = client.get(f"/conversation?user_id=70&topic={self.TOPIC}&limit=3"
                              f"&before={oldest}").get_json()
        assert seen == ["q6", "q5", "q4", "q3", "q2", "q1", "q0"]

    def test_before_id_keeps_a_row_saved_in_the_same_instant(self, client, db_mod):
        # Windows' clock can give two saves one created_date; a cut on the date alone loses one.
        same = "2026-12-13T06:00:00+00:00"
        ids = self._rows(client, db_mod, [same, same, same])
        rows = client.get(f"/conversation?user_id=70&topic={self.TOPIC}&limit=1").get_json()
        # The save answers conv_id as text, the read as a number.
        assert [str(r["conv_id"]) for r in rows] == [str(ids[2])]
        older = client.get(f"/conversation?user_id=70&topic={self.TOPIC}&limit=5"
                           f"&before=2026-12-13T06:00:00%2B00:00&before_id={ids[2]}").get_json()
        assert [str(r["conv_id"]) for r in older] == [str(ids[1]), str(ids[0])]

    def test_without_before_the_newest_rows_come_as_before(self, client, db_mod):
        self._rows(client, db_mod, self._dates(4))
        rows = client.get(f"/conversation?user_id=70&topic={self.TOPIC}&limit=2").get_json()
        assert [r["request"] for r in rows] == ["q3", "q2"]

    def test_before_older_than_every_row_gives_none(self, client, db_mod):
        self._rows(client, db_mod, self._dates(3))
        rows = client.get(f"/conversation?user_id=70&topic={self.TOPIC}"
                          f"&before=2026-12-13T05:00:00%2B00:00").get_json()
        assert rows == []


class TestConversationOpenSignal:
    """An agent's history GET tells HARTOS's face the agent was opened (#195).  A page of
    older rows, read as the person scrolls up, is not an open (rv_278 C1): each page would
    have warmed the face again."""

    @pytest.fixture
    def opened(self, monkeypatch, db_app):
        seen = []
        monkeypatch.setattr('integrations.service_tools.avatarforcing_tool.agent_opened',
                            lambda prompt_id: seen.append(prompt_id))
        return seen

    def test_the_first_page_of_an_agents_rows_is_an_open(self, client, opened):
        client.get("/conversation?user_id=70&topic=agent_54&limit=100")
        assert opened == ["54"]

    def test_a_page_before_a_date_is_not_an_open(self, client, opened):
        client.get("/conversation?user_id=70&topic=agent_54&limit=100"
                   "&before=2026-12-13T06:00:00%2B00:00")
        assert opened == []


class TestConversationSavedOnce:
    """POST /conversation, the one writer of the rows, keeps one row for a save that repeats
    the newest row of the user's topic (rv_278 M5).  Measured 13 Dec: each agent switch
    saved the chat it left two or three times, each save one more copy of the same row."""

    @staticmethod
    def _save(client, request_text, response_text, topic="agent_54", user_id=70, **extra):
        return client.post("/conversation", json={
            "user_id": user_id, "topic": topic, "request": request_text,
            "response": response_text, **extra}).get_json()["conv_id"]

    @staticmethod
    def _rows(client, topic="agent_54", user_id=70):
        return client.get(f"/conversation?user_id={user_id}&topic={topic}").get_json()

    def test_the_same_pair_twice_is_one_row(self, client):
        first = self._save(client, "hi", "Hello!")
        again = self._save(client, "hi", "Hello!")
        assert again == first
        assert [(r["request"], r["response"]) for r in self._rows(client)] == [("hi", "Hello!")]

    def test_a_different_pair_is_a_new_row(self, client):
        first = self._save(client, "hi", "Hello!")
        second = self._save(client, "Hello!", "next")
        assert second != first
        assert len(self._rows(client)) == 2

    def test_only_the_newest_row_is_compared(self, client):
        # hi/Hello!, then another turn, then hi/Hello! again: a real third turn, kept.
        self._save(client, "hi", "Hello!")
        self._save(client, "Hello!", "next")
        self._save(client, "hi", "Hello!")
        assert len(self._rows(client)) == 3

    def test_the_same_pair_for_another_agent_or_user_is_its_own_row(self, client):
        self._save(client, "hi", "Hello!")
        self._save(client, "hi", "Hello!", topic="agent_99")
        self._save(client, "hi", "Hello!", user_id=71)
        assert len(self._rows(client)) == 1
        assert len(self._rows(client, topic="agent_99")) == 1
        assert len(self._rows(client, user_id=71)) == 1

    def test_a_turn_with_its_own_request_id_is_kept(self, client):
        # HARTOS saves each answered turn with its request id; a lookup by that id needs its row.
        self._save(client, "hi", "Hello!", request_id="req-1")
        self._save(client, "hi", "Hello!", request_id="req-2")
        assert len(self._rows(client)) == 2
        assert len(client.get("/conversation?request_id=req-2").get_json()) == 1
