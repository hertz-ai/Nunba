"""A key typed on Admin > Providers is kept across a restart, for every
provider, and a Hugging Face key typed there is the token the gated-model
path reads (hf_any_model_1208, step A).

Before: the page's POST called HARTOS ProviderRegistry.set_api_key, which
only set os.environ[env_key].  Nothing saved the value and nothing put it
back at start, so every key typed there was gone after a restart.  The
Hugging Face row went by HF_TOKEN, while hf_token() reads only
HEVOLVE_HF_TOKEN, so the gated-model path never saw a key typed there and
asked for it again.

Now the page stores through the consent card's one writer
(routes.chatbot_routes.store_tool_key: the desktop vault, export_to_env,
announce_credential_stored), DELETE takes the key back out of the desktop
vault and HARTOS's held copy, and Provider.get_api_key reads HARTOS's vault.

This runs the real Nunba route, the real HARTOS registry and both real
vaults.  The desktop vault (tests/conftest.py _private_desktop_vault) and the
registry file live in tmp_path, never the owner's ~/.nunba or
Documents\\Nunba (whose data root core.platform_paths swaps for a temp folder
under pytest).  Dummy values only.
"""
import json
import os

import pytest

DUMMY = 'dummy-provider-key-0123456789'


def _providers_with_a_key():
    from integrations.providers.registry import _builtin_providers
    return [p.id for p in _builtin_providers() if p.env_key]


def _names_a_key_can_set():
    """The environment names a key typed on the page can reach: every
    provider's env_key and both Hugging Face names.  Only these are reset;
    main sets others once at import."""
    from hartos.ai_key_vault import HF_TOKEN_KEY
    from integrations.providers.registry import _builtin_providers
    names = {p.env_key for p in _builtin_providers() if p.env_key}
    return sorted(names | {'HF_TOKEN', HF_TOKEN_KEY})


class _PlainFernet:
    """Stands in for the machine-derived cipher: the vault file is still
    written and read back across the restart, with no machine identity
    read."""

    def __init__(self, key=None):
        pass

    def encrypt(self, data):
        return b'ENC:' + data

    def decrypt(self, token):
        return token[4:]


class _Page:
    """The Providers page against the real route, and a restart."""

    def __init__(self, client, registry_mod, registry_path, told):
        self.client = client
        self.registry_mod = registry_mod
        self.registry_path = registry_path
        self.told = told
        # What the process was launched with, for the names a key can set.
        self.launch_env = {name: os.environ.get(name)
                           for name in _names_a_key_can_set()}

    def set_key(self, provider_id, value):
        return self.client.post(f'/api/admin/providers/{provider_id}/api-key',
                                json={'api_key': value})

    def remove_key(self, provider_id):
        return self.client.delete(f'/api/admin/providers/{provider_id}/api-key')

    def registry(self):
        return self.registry_mod.get_registry()

    def restart(self):
        """A new process: the environment it was launched with, no vault or
        registry object from before; then Nunba's start step (app.py:
        AIKeyVault.get_instance().export_to_env()) and a registry read from
        the same file."""
        for name, value in self.launch_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        import hartos.ai_key_vault as hartos_vault
        from security.secrets_manager import SecretsManager

        import desktop.ai_key_vault as desktop_vault
        desktop_vault.AIKeyVault._instance = None
        hartos_vault.AIKeyVault._instance = None
        hartos_vault._instance = None
        SecretsManager._instance = None
        desktop_vault.AIKeyVault.get_instance().export_to_env()
        return self.registry_mod.ProviderRegistry(
            registry_path=str(self.registry_path))


@pytest.fixture
def page(tmp_path, monkeypatch, fresh_optional_imports):
    # Each name starts unset and is put back as it was afterwards (the
    # setenv records the value to restore; the delenv clears it).
    for name in _names_a_key_can_set():
        monkeypatch.setenv(name, 'unset-by-the-test')
        monkeypatch.delenv(name)

    # The vault's files are this test's own (tests/conftest.py
    # _private_desktop_vault); its cipher is a plain stand-in.
    import desktop.ai_key_vault as desktop_vault
    monkeypatch.setattr(desktop_vault, '_derive_fernet_key',
                        lambda salt: _PlainFernet(salt))

    import hartos.ai_key_vault as hartos_vault
    from security.secrets_manager import SecretsManager
    monkeypatch.setattr(SecretsManager, '_instance', None)
    told = {'stored': [], 'removed': []}
    monkeypatch.setattr(hartos_vault, '_STORED_LISTENERS',
                        [told['stored'].append])
    monkeypatch.setattr(hartos_vault, '_REMOVED_LISTENERS',
                        [told['removed'].append])

    import integrations.providers.registry as registry_mod

    # Shaped like this desktop's saved file: the huggingface row was saved
    # with env_key HF_TOKEN, and ProviderRegistry._load used to put it back.
    registry_path = tmp_path / 'provider_registry.json'
    registry_path.write_text(json.dumps({'huggingface': {
        'id': 'huggingface', 'name': 'HuggingFace Inference',
        'env_key': 'HF_TOKEN', 'enabled': True}}))
    monkeypatch.setattr(registry_mod, '_registry', registry_mod.ProviderRegistry(
        registry_path=str(registry_path)))

    from main import app
    app.config['TESTING'] = True
    with app.test_client() as client:
        yield _Page(client, registry_mod, registry_path, told)


def test_a_hugging_face_key_typed_on_the_page_is_the_token_after_a_restart(page):
    from hartos.ai_key_vault import HF_TOKEN_KEY, hf_token

    resp = page.set_key('huggingface', DUMMY)
    assert resp.status_code == 200, resp.get_json()

    registry = page.restart()
    assert hf_token() == DUMMY
    hf = registry.get('huggingface')
    assert hf.env_key == HF_TOKEN_KEY
    assert hf.has_api_key()
    # HF_TOKEN is only the hand-off name to loaders (gpu_worker): the page
    # never puts it in the environment, where it would shadow a later key.
    assert 'HF_TOKEN' not in os.environ


@pytest.mark.parametrize('provider_id', _providers_with_a_key())
def test_a_key_typed_on_the_page_is_kept_across_a_restart(page, provider_id):
    env_key = page.registry().get(provider_id).env_key
    resp = page.set_key(provider_id, DUMMY)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()['success'] is True

    registry = page.restart()
    p = registry.get(provider_id)
    assert p.has_api_key()
    assert p.get_api_key() == DUMMY
    # Told by name, as the consent card's store is: whatever waited for
    # this key comes back.
    assert page.told['stored'] == [env_key]


@pytest.mark.parametrize('provider_id', _providers_with_a_key())
def test_a_removed_key_is_gone_at_once(page, provider_id):
    from desktop.ai_key_vault import AIKeyVault
    p = page.registry().get(provider_id)
    page.set_key(provider_id, DUMMY)
    assert AIKeyVault.get_instance().get_tool_key(p.env_key) == DUMMY
    assert p.has_api_key()

    resp = page.remove_key(provider_id)
    assert resp.status_code == 200, resp.get_json()
    # No restart: the page and the gateway stop seeing it now.
    assert not p.has_api_key()
    assert AIKeyVault.get_instance().get_tool_key(p.env_key) is None
    assert p.env_key not in os.environ
    assert page.told['removed'] == [p.env_key]
    # And it stays gone after a restart.
    assert not page.restart().get(provider_id).has_api_key()


def test_a_key_deleted_through_the_vault_is_gone_everywhere_at_once(page):
    """The vault undoes its own delivery, whoever deletes the key (the
    page's DELETE, a later vault page, a channel cleanup): the environment
    loses the value it put there and HARTOS drops its held copy, with no
    restart.  That half lived in a route module, so any other caller left
    the key live until a restart (rv_prov F3)."""
    from desktop.ai_key_vault import AIKeyVault
    assert page.set_key('groq', DUMMY).status_code == 200
    assert os.environ.get('GROQ_API_KEY') == DUMMY

    AIKeyVault.get_instance().delete_tool_key('GROQ_API_KEY')

    assert 'GROQ_API_KEY' not in os.environ
    assert page.told['removed'] == ['GROQ_API_KEY']
    assert not page.registry().get('groq').has_api_key()


def test_a_remove_that_hartos_could_not_take_back_is_an_error(page, monkeypatch):
    """An installed HARTOS older than release_credential (52c7ef8e5) keeps
    its held copy, and agents still read the key through its alias.  The
    page must not say the key is gone: the DELETE answers 500, as it did
    before 6f857a78 (rv_fwd X1)."""
    import hartos.ai_key_vault as hartos_vault

    assert page.set_key('groq', DUMMY).status_code == 200

    class _OlderHartosVault:
        """A HARTOS vault from before release_credential."""

    monkeypatch.setattr(hartos_vault, 'get_ai_key_vault', _OlderHartosVault)
    resp = page.remove_key('groq')
    assert resp.status_code == 500, resp.get_json()


def test_a_remove_with_no_hartos_installed_is_done(page, monkeypatch):
    """With no HARTOS at all nothing holds a copy, so the key leaving the
    desktop vault and the environment is the whole job."""
    import sys

    from desktop.ai_key_vault import AIKeyVault
    assert page.set_key('groq', DUMMY).status_code == 200
    monkeypatch.setitem(sys.modules, 'hartos.ai_key_vault', None)

    resp = page.remove_key('groq')
    assert resp.status_code == 200, resp.get_json()
    assert AIKeyVault.get_instance().get_tool_key('GROQ_API_KEY') is None
    assert 'GROQ_API_KEY' not in os.environ


@pytest.mark.parametrize('name', ['GROQ_API_KEY', 'OPENROUTER_API_KEY'])
def test_a_key_some_code_reads_from_the_environment_reaches_it(page, name):
    """The provider keys a consumer reads from os.environ: GROQ_API_KEY
    (hart_intelligence_entry, coding_agent tool_backends) and
    OPENROUTER_API_KEY (tool_backends hands it to the coding tool it starts).
    set_api_key used to put a page key there; the one writer now does, for
    the names reads_from_env delivers, in the same process."""
    from routes.chatbot_routes import store_tool_key
    store_tool_key(name, DUMMY)
    assert os.environ.get(name) == DUMMY


def test_a_re_typed_key_is_the_one_the_running_process_uses(page):
    """Typing a key again replaces the value the vault put in the
    environment, as set_api_key did, with no restart."""
    page.set_key('groq', 'dummy-groq-key-A')
    page.set_key('groq', 'dummy-groq-key-B')
    assert os.environ['GROQ_API_KEY'] == 'dummy-groq-key-B'
    assert page.registry().get('groq').get_api_key() == 'dummy-groq-key-B'


def test_a_typed_key_leaves_a_launch_value_in_place(page):
    """A value the process was launched with is not the vault's: typing a
    key, once or again, does not replace it."""
    os.environ['GROQ_API_KEY'] = 'launched-with-another-dummy'
    page.set_key('groq', 'dummy-groq-key-A')
    page.set_key('groq', 'dummy-groq-key-B')
    assert os.environ['GROQ_API_KEY'] == 'launched-with-another-dummy'


def test_a_remove_leaves_an_environment_value_it_did_not_put_there(page):
    """DELETE takes back only what this vault handed out: a value the
    process was launched with (here GROQ_API_KEY, a name the process reads
    from its environment) stays."""
    os.environ['GROQ_API_KEY'] = 'launched-with-another-dummy'
    page.set_key('groq', DUMMY)
    page.remove_key('groq')
    assert os.environ['GROQ_API_KEY'] == 'launched-with-another-dummy'


# -- Who may set or remove a key (rv_stepA finding 1) ------------------------
#
# The page's routes take routes.auth require_local_or_token_csrf_safe (this
# machine or the local API token, and no browser request from another
# origin) and read a JSON body only.  /api/vault/store, the writer's other
# door, still has require_local_or_token only (task #272).  Shaped like
# tests/test_inprocess_dispatch_reachable.py's EVIL-origin and LAN tests;
# both take tests/conftest.py clean_auth_env.

EVIL = 'https://evil.example'
LAN = {'REMOTE_ADDR': '192.168.1.77'}


def _stored(name):
    from desktop.ai_key_vault import AIKeyVault
    return AIKeyVault.get_instance().get_tool_key(name)


def test_a_cross_origin_page_cannot_replace_a_key(page, clean_auth_env):
    """A web page posts from 127.0.0.1 and may send text/plain with no
    preflight.  get_json(force=True) read that as JSON, so the page replaced
    the owner's stored key and the key in use."""
    assert page.set_key('openrouter', DUMMY).status_code == 200
    resp = page.client.post(
        '/api/admin/providers/openrouter/api-key',
        data=json.dumps({'api_key': 'forged-dummy-key'}),
        content_type='text/plain', headers={'Origin': EVIL})
    assert resp.status_code in (400, 403, 415)
    assert _stored('OPENROUTER_API_KEY') == DUMMY
    assert os.environ.get('OPENROUTER_API_KEY') == DUMMY


@pytest.mark.parametrize('allowed, status', [(False, 403), (True, 401)])
@pytest.mark.parametrize('method', ['delete', 'post'])
def test_a_lan_device_with_a_guest_token_cannot_change_a_key(
        page, clean_auth_env, monkeypatch, method, allowed, status):
    """Any LAN device gets a guest JWT from /api/social/auth/guest-register;
    with no guard on the route it removed the owner's Hugging Face token for
    good.  Since HARTOS #52 the gate refuses a sign-in from another machine
    whose account the desktop's owner never allowed (403); one they allowed,
    acting as itself, passes the gate and meets the route's guard (401)."""
    social_auth = pytest.importorskip('integrations.social.auth')
    from hartos.ai_key_vault import HF_TOKEN_KEY, hf_token
    monkeypatch.setattr(social_auth, 'account_allowed_on_this_desktop',
                        lambda account: allowed)
    assert page.set_key('huggingface', DUMMY).status_code == 200
    token = social_auth.generate_jwt('visitor-1', 'visitor-1')
    url = '/api/admin/providers/huggingface/api-key'
    kwargs = {'environ_overrides': LAN,
              'headers': {'Authorization': f'Bearer {token}'}}
    if method == 'post':
        kwargs['json'] = {'api_key': 'forged-dummy-key', 'user_id': 'visitor-1'}
    resp = getattr(page.client, method)(url, **kwargs)
    assert resp.status_code == status, resp.get_data(as_text=True)
    assert _stored(HF_TOKEN_KEY) == DUMMY
    assert hf_token() == DUMMY


@pytest.mark.parametrize('value', [12345, ['a-list'], {'a': 'dict'}, True])
def test_a_key_that_is_not_text_is_refused_and_nothing_is_stored(page, value):
    """{"api_key": 12345} answered 500 with the int already saved; the next
    start's export_to_env raised TypeError, and app.py swallowed it, so no
    tool key after it was exported again."""
    resp = page.client.post('/api/admin/providers/openrouter/api-key',
                            json={'api_key': value})
    assert resp.status_code == 400
    assert _stored('OPENROUTER_API_KEY') is None
    assert 'OPENROUTER_API_KEY' not in os.environ


LOOKALIKE = 'http://localhost.evil.example'


@pytest.mark.parametrize('method', ['post', 'delete'])
def test_a_page_on_a_lookalike_origin_cannot_change_a_key(page, clean_auth_env, method):
    """A page on http://localhost.evil.example sends from 127.0.0.1, where the
    local check alone admits it.  The app's preflight refuses that page
    (test_only_our_pages_read_the_desktop.py), and so does the route by
    itself: its Origin check (require_local_or_token_csrf_safe) takes no
    look-alike."""
    assert page.set_key('openrouter', DUMMY).status_code == 200
    kwargs = {'headers': {'Origin': LOOKALIKE}}
    if method == 'post':
        kwargs['json'] = {'api_key': 'forged-dummy-key'}
    resp = getattr(page.client, method)(
        '/api/admin/providers/openrouter/api-key', **kwargs)
    assert resp.status_code == 403
    assert _stored('OPENROUTER_API_KEY') == DUMMY
    assert os.environ.get('OPENROUTER_API_KEY') == DUMMY


@pytest.mark.parametrize('headers', [{'Origin': 'http://localhost:5000'}, {}],
                         ids=['same-origin', 'no-origin'])
def test_the_owners_page_still_sets_and_removes_a_key(page, clean_auth_env, headers):
    """What ProviderManagementPage.js sends: same origin, from this machine,
    a JSON body.  A caller with no Origin (not a browser) passes as well."""
    resp = page.client.post('/api/admin/providers/together/api-key',
                            json={'api_key': DUMMY}, headers=headers)
    assert resp.status_code == 200, resp.get_json()
    assert _stored('TOGETHER_API_KEY') == DUMMY
    resp = page.client.delete('/api/admin/providers/together/api-key',
                              headers=headers)
    assert resp.status_code == 200, resp.get_json()
    assert _stored('TOGETHER_API_KEY') is None
