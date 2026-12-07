"""No Nunba test reads or writes the desktop vault of the home it runs in.

desktop/ai_key_vault.py keeps its file at Path.home()/.nunba/ai_keys.enc,
fixed when the module is imported.  A test that stores a key through a real
route (the Providers page POST, journey J260), or saves a vault it built with
patched paths (test_desktop_module TestAIKeyVault._make_vault: the paths are
put back before the vault saves), wrote that file: on the owner's own home
that replaces the owner's keys.  tests/conftest.py points the vault's paths
at each test's own folder and starts each test with no vault object.

Stat only (time and size): no vault file is ever read here.  Dummy values.
"""
import os
import pathlib

import pytest

DUMMY = 'dummy-guard-key-0123456789'


def _home_vault():
    return pathlib.Path.home() / '.nunba' / 'ai_keys.enc'


def _stat(path):
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        return None


def test_the_vault_files_are_this_tests_own():
    import desktop.ai_key_vault as vault
    home_dir = pathlib.Path.home() / '.nunba'
    assert pathlib.Path(vault._NUNBA_DIR) != home_dir
    assert pathlib.Path(vault._VAULT_PATH).parent != home_dir
    assert pathlib.Path(vault._SALT_PATH).parent != home_dir
    assert vault.AIKeyVault._instance is None


# A pair, run in this order: a key HARTOS holds for one test (J260's dummy,
# handed over by the desktop vault) is not another test's provider key (J74
# then made a real call to the provider with it).
def test_held_keys_1_one_test_holds_a_key():
    from hartos.ai_key_vault import get_ai_key_vault
    get_ai_key_vault().hold_credential('TOGETHER_API_KEY', DUMMY)
    assert get_ai_key_vault().get_tool_key('TOGETHER_API_KEY') == DUMMY


def test_held_keys_2_the_next_test_does_not_see_it(monkeypatch):
    monkeypatch.setenv('TOGETHER_API_KEY', 'unset-by-the-test')
    monkeypatch.delenv('TOGETHER_API_KEY')
    from hartos.ai_key_vault import get_ai_key_vault
    assert get_ai_key_vault().get_tool_key('TOGETHER_API_KEY') == ''


def _reset_optional_import_registry():
    try:
        from core.optional_import import _DEGRADED, _LOADED
        _LOADED.clear()
        _DEGRADED.clear()
    except ImportError:
        pass


@pytest.fixture
def fresh_optional_imports():
    """Cleared before and after: the real registry module this test resolves
    stayed cached, and a later test that injects a fake one got the real one
    (rv_stepA finding 4)."""
    _reset_optional_import_registry()
    yield
    _reset_optional_import_registry()


def test_a_key_typed_on_the_providers_page_never_reaches_the_home_vault(
        monkeypatch, fresh_optional_imports):
    monkeypatch.setenv('TOGETHER_API_KEY', 'unset-by-the-test')
    monkeypatch.delenv('TOGETHER_API_KEY')

    before = _stat(_home_vault())
    from main import app
    app.config['TESTING'] = True
    with app.test_client() as client:
        resp = client.post('/api/admin/providers/together/api-key',
                           json={'api_key': DUMMY})
    assert resp.status_code == 200, resp.get_json()
    assert _stat(_home_vault()) == before

    from desktop.ai_key_vault import AIKeyVault
    assert AIKeyVault.get_instance().get_tool_key('TOGETHER_API_KEY') == DUMMY
    assert 'TOGETHER_API_KEY' not in os.environ
