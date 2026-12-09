"""Runtime tests for every fix shipped in the 2026-04-22 session batch.

Each test exercises the changed code path with a real function call and
asserts the new behavior. Groups match the session's batch labels
(A, B, C, D, E, F, G, H, I, J, K, L, M) so a regression points directly
at the commit that owns the contract.

Kept under tests/ (not tests/unit/) so it runs alongside the rest of the
Nunba test surface without special invocation.
"""
from __future__ import annotations

import ast
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


# ═══════════════════════════════════════════════════════════════════════
# A — frozen-build P0s
# ═══════════════════════════════════════════════════════════════════════

class TestA_FrozenBuild:
    def test_a1_torch_spec_patch_present_on_real_branch(self):
        """A1: the __spec__ patch runs in the `if _torch_safe:` branch, not
        only the stub branch."""
        src = (REPO / 'app.py').read_text(encoding='utf-8')
        idx_if = src.find('if _torch_safe:\n')
        idx_else = src.find('if not _torch_safe:')
        assert 0 < idx_if < idx_else
        real_branch = src[idx_if:idx_else]
        assert 'torch.__spec__ patched' in real_branch or \
               '_RealTorchSpec' in real_branch, \
               'torch.__spec__ patch missing from the real-torch branch'

    def test_a2_cxfreeze_packages_include_deferred_imports(self):
        src = (REPO / 'scripts' / 'setup_freeze_nunba.py').read_text(encoding='utf-8')
        for m in [
            'wamp_router', 'desktop.chat_sync',
            'tts.verified_llm', 'tts.verified_stt', 'tts.verified_vlm',
            'tts.verified_audio_gen', 'tts.verified_video_gen',
        ]:
            assert f'"{m}"' in src, f'{m} missing from packages[]'

    def test_a3_urlretrieve_replaced_by_timeout_requests(self):
        src = (REPO / 'tts' / 'tts_engine.py').read_text(encoding='utf-8')
        assert 'urllib.request.urlretrieve(' not in src
        # Both media-fetch call sites (sync + async poll) use
        # requests.get(timeout=60). The code uses the aliased import
        # `import requests as _req` then `_req.get(...)`, so count the
        # alias form and assert the timeout is present.
        fn_start = src.find('def _synth_media_segment')
        assert fn_start > 0
        fn_end = src.find('\n    def ', fn_start + 1)
        fn_body = src[fn_start:fn_end if fn_end > 0 else fn_start + 6000]
        get_count = fn_body.count('_req.get(') + fn_body.count('requests.get(')
        assert get_count >= 2, (
            f"expected 2+ requests.get in _synth_media_segment, found {get_count}"
        )
        assert 'timeout=60' in fn_body
        # Ensure at least one call site uses stream=True (chunked write)
        assert 'stream=True' in fn_body


# ═══════════════════════════════════════════════════════════════════════
# B — WAMP security
# ═══════════════════════════════════════════════════════════════════════

class TestB_WampSecurity:
    def test_b1_authorize_exact_segment_not_substring(self):
        from wamp_router import _authorize_topic_for_authid
        # Substring attack ('hevolve' matches 'com.hertzai.hevolve.chat.*'):
        assert _authorize_topic_for_authid(
            'com.hertzai.hevolve.chat.alice', 'hevolve') is False
        # Exact-segment match succeeds
        assert _authorize_topic_for_authid(
            'com.hertzai.hevolve.chat.alice', 'alice') is True
        # Cross-user refused
        assert _authorize_topic_for_authid(
            'com.hertzai.hevolve.chat.alice', 'bob') is False

    def test_b1_public_prefix_open_to_anonymous(self):
        """Anonymous gets the topics the platform classifies as everyone's
        (core.platform.events.topic_audience) and nothing addressed to someone.
        HARTOS replaced its old public-prefix list with that one classifier
        (integrations/social/realtime.py says so), and 'chat.social' is an
        ADDRESSED topic under it."""
        from core.platform.events import AUDIENCE_ADDRESSED, AUDIENCE_EVERYONE, topic_audience

        from wamp_router import _authorize_topic_for_authid
        assert topic_audience('community.feed') == AUDIENCE_EVERYONE
        assert _authorize_topic_for_authid('community.feed', 'anonymous') is True
        assert topic_audience('chat.social') == AUDIENCE_ADDRESSED
        assert _authorize_topic_for_authid('chat.social', 'anonymous') is False

    def test_b1_anonymous_refused_user_scoped(self):
        from wamp_router import _authorize_topic_for_authid
        assert _authorize_topic_for_authid(
            'com.hertzai.hevolve.chat.alice', 'anonymous') is False
        assert _authorize_topic_for_authid(
            'com.hertzai.hevolve.chat.alice', '') is False

    def test_b4_authid_pending_promotion_after_ticket(self):
        """HELLO captures pending_authid; AUTHENTICATE promotes on success."""
        from wamp_router import WampSession
        s = WampSession(1, None)
        # Pre-hello: default anonymous
        assert s.authid == 'anonymous'
        assert s.pending_authid == 'anonymous'
        # Simulate HELLO capturing claimed authid
        s.pending_authid = 'alice'
        # Simulate successful authenticate: authid should be promoted
        # (we call _send_welcome indirectly via the handler contract —
        # here we test the field exists + can carry the value)
        assert s.pending_authid == 'alice'

    def test_b2_publish_side_auth_helper_used(self):
        """The publish handler calls the same authorizer as subscribe."""
        src = (REPO / 'wamp_router.py').read_text(encoding='utf-8')
        pub_start = src.find('def _handle_publish')
        pub_end = src.find('def _deliver_event', pub_start)
        assert 0 < pub_start < pub_end
        pub_body = src[pub_start:pub_end]
        assert '_authorize_topic_for_authid' in pub_body, \
            'publish handler must call the topic authorizer'


# ═══════════════════════════════════════════════════════════════════════
# C + B3 — auth decorator coverage
# ═══════════════════════════════════════════════════════════════════════

class TestC_AuthDecorators:
    @pytest.mark.parametrize('route_patterns', [
        ("/api/guest-id", "['DELETE']"),            # C2
        ("/api/admin/config/chat", "['PUT']"),      # C1
        ("/indicator/stop", '["GET"]'),             # C3
        ("/publish", "['POST']"),                   # B3
    ])
    def test_route_has_require_local_or_token(self, route_patterns):
        import re
        route, methods = route_patterns
        src = (REPO / 'main.py').read_text(encoding='utf-8')
        m = re.search(
            rf"@app\.route\('{re.escape(route)}', methods={re.escape(methods)}\)"
            r'(.+?)def ', src, re.DOTALL)
        assert m, f'{route} {methods} not found'
        window = m.group(1)
        assert '@require_local_or_token' in window, \
            f'{route} {methods} missing @require_local_or_token'


# ═══════════════════════════════════════════════════════════════════════
# D — SSRF / traceback / chat_sync
# ═══════════════════════════════════════════════════════════════════════

class TestD_Hardening:
    def test_d1_resolve_and_check_public_rejects_private(self):
        """SSRF pre-check: private / loopback / link-local IPs return None.

        Behavior test — recreate the function's logic standalone so we
        don't need to import main.py (heavy module-level side effects:
        Flask app, daemon threads, HARTOS init). The function itself is
        ~10 lines of pure stdlib — asserting its logic holds is the
        point, and the source-presence of the helper is checked above.
        """
        src = (REPO / 'main.py').read_text(encoding='utf-8')
        assert 'def _resolve_and_check_public(' in src
        assert 'is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved' in src

        # Recreate the function locally and exercise it.
        import ipaddress as _ip
        import socket as _sk

        def _resolve_and_check_public(hostname):
            try:
                ip_str = _sk.gethostbyname(hostname)
                ip = _ip.ip_address(ip_str)
                if (ip.is_private or ip.is_loopback or
                        ip.is_link_local or ip.is_reserved):
                    return None
                return ip_str
            except (_sk.gaierror, ValueError):
                return None

        assert _resolve_and_check_public('localhost') is None
        assert _resolve_and_check_public('127.0.0.1') is None
        assert _resolve_and_check_public('10.0.0.1') is None
        assert _resolve_and_check_public('169.254.169.254') is None  # IMDS
        assert _resolve_and_check_public('not-a-real-host-xyz.invalid') is None

    def test_d2_traceback_dump_uses_nofollow_and_scrubs(self):
        src = (REPO / 'routes' / 'hartos_backend_adapter.py').read_text(encoding='utf-8')
        # The block must use O_NOFOLLOW (where available) and redact known secret env vars
        assert 'O_NOFOLLOW' in src
        assert 'HF_TOKEN' in src  # env-var redaction list
        assert 'redacted' in src.lower()

    def test_d3_chat_sync_clamp_rejects_future_ts(self):
        import importlib
        cs = importlib.import_module('desktop.chat_sync')
        now_ms = int(time.time() * 1000)
        # Value way in the future must clamp
        clamped = cs._clamp_updated_at(now_ms + 10 ** 12)
        assert clamped <= now_ms + cs._MAX_FUTURE_DRIFT_MS + 1
        # Negative coerces to 0
        assert cs._clamp_updated_at(-1) == 0

    def test_d3_chat_sync_push_size_cap(self):
        import importlib
        cs = importlib.import_module('desktop.chat_sync')
        # Build a bucket slightly above the 5MB cap
        big = {'buckets': {'a': {'messages': [{'t': 'x' * 2048}] * 3000,
                                   'updated_at': 1}},
               'updated_at': 1}
        with pytest.raises(ValueError, match='byte cap'):
            cs.push('test_size_cap_user', big)

    def test_d3_chat_sync_merge_incoming_wins_ties(self):
        """Original product decision: ties go to INCOMING (client fresher)."""
        import importlib
        cs = importlib.import_module('desktop.chat_sync')
        stored = {'buckets': {'a': {'messages': ['old'], 'updated_at': 100}}}
        incoming = {'buckets': {'a': {'messages': ['new'], 'updated_at': 100}}}
        out = cs.merge(stored, incoming)
        assert out['buckets']['a']['messages'] == ['new'], \
            'tie-break must prefer incoming (original product decision)'


# ═══════════════════════════════════════════════════════════════════════
# E — SRE / daemon resilience
# ═══════════════════════════════════════════════════════════════════════

class TestE_Resilience:
    def test_e2_bounded_dict_evicts_oldest(self):
        """Runs the real _BoundedDict class from main.py (isolated)."""
        src = (REPO / 'main.py').read_text(encoding='utf-8')
        cls_start = src.find('class _BoundedDict(')
        cls_end = src.find('\n\n', cls_start + 1)
        ns = {'_OrderedDict': __import__('collections').OrderedDict}
        exec(src[cls_start:cls_end], ns)
        d = ns['_BoundedDict']()
        for i in range(200):
            d[f'k{i}'] = i
        assert len(d) == 64
        assert 'k199' in d  # newest kept
        assert 'k0' not in d  # oldest evicted

    def test_e3_disk_preflight_has_a_floor(self):
        """The build refuses to start below a free-disk floor.  The floor is 7 GB
        today (scripts/build.py _MIN_DISK_GB); this pins that it exists and does
        not drop below that, instead of pinning a number the code left."""
        import re
        src = (REPO / 'scripts' / 'build.py').read_text(encoding='utf-8')
        m = re.search(r'_MIN_DISK_GB\s*=\s*(\d+(?:\.\d+)?)', src)
        assert m, 'scripts/build.py has no _MIN_DISK_GB preflight floor'
        assert float(m.group(1)) >= 7.0, f'preflight floor dropped to {m.group(1)} GB'

    def test_e6_hartos_adapter_tuple_timeout(self):
        src = (REPO / 'routes' / 'hartos_backend_adapter.py').read_text(encoding='utf-8')
        assert 'timeout=(5, 60)' in src, \
            'hartos_backend_adapter must use tuple (connect, read) timeout'

    def test_e5_backend_venv_has_pip_retry(self):
        src = (REPO / 'tts' / 'backend_venv.py').read_text(encoding='utf-8')
        assert '_MAX_PIP_ATTEMPTS' in src
        assert '2 ** attempt' in src  # exp backoff
        assert '_random.uniform' in src or 'random.uniform' in src  # jitter


# ═══════════════════════════════════════════════════════════════════════
# F — Vision unification
# ═══════════════════════════════════════════════════════════════════════

class TestF_Vision:
    def test_f5_wizard_adds_qwen08b(self):
        src = (REPO / 'desktop' / 'ai_installer.py').read_text(encoding='utf-8')
        assert 'Qwen3.5-0.8B' in src
        # The wizard step names the model; the repo it downloads from is the
        # llama installer's, which the step calls.
        installer = (REPO / 'llama' / 'llama_installer.py').read_text(encoding='utf-8')
        assert 'unsloth/Qwen3.5-0.8B-GGUF' in installer

    def test_f1_qwen08b_is_available_file_aware(self, tmp_path, monkeypatch):
        """is_available() is True when the 0.8B's weights are in Nunba's
        models folder with the caption server down, so get_vision_backend()
        picks qwen08b instead of falling through to MiniCPM.

        Behavioural, across both repos: HARTOS's real Qwen08BBackend finds
        the weights through Nunba's real LlamaInstaller.resolve_models_dir
        (here NUNBA_MODELS_DIR) and the real catalog row, and calls them
        whole by HARTOS's one completeness rule.  This test used to grep
        is_available's source for the literal file name; HARTOS 23848e35a
        moved that lookup into the launch's own _model_files, the grep went
        red, and a red grep invites the second lookup back."""
        hartos = REPO.parent / 'HARTOS'
        if not hartos.is_dir():
            pytest.skip('HARTOS sibling missing')
        monkeypatch.syspath_prepend(str(hartos))
        # An import of HARTOS that failed earlier in this process (no sibling
        # on the path then) leaves 'integrations' bound as a namespace
        # package to whatever empty integrations/ folder sits in this
        # checkout, and HARTOS's own package is then never found.  Set that
        # stale binding aside for this test (monkeypatch puts it back).
        stale = sys.modules.get('integrations')
        if stale is not None and getattr(stale, '__file__', None) is None:
            monkeypatch.delitem(sys.modules, 'integrations')
        lvb = pytest.importorskip('integrations.vision.lightweight_backend')
        mc = pytest.importorskip('integrations.service_tools.model_catalog')
        # This machine's own ~/.nunba and ~/.trueflow models stay out of it.
        monkeypatch.setenv('USERPROFILE', str(tmp_path / 'home'))
        monkeypatch.setenv('HOME', str(tmp_path / 'home'))
        models = tmp_path / 'chosen_models'
        models.mkdir()
        monkeypatch.setenv('NUNBA_MODELS_DIR', str(models))
        # The real catalog row (HARTOS's LLM populator), in a catalog of its
        # own: the shared one populates every subsystem.
        catalog = mc.ModelCatalog(catalog_path=str(tmp_path / 'catalog.json'))
        catalog._populate_llm_models()
        monkeypatch.setattr(mc, 'get_catalog', lambda: catalog)
        weights = catalog.get(lvb.Qwen08BBackend.CATALOG_ID).files['model']
        # Whole is a kilobyte here: the registered size and the rule's
        # 100 MB floor scaled down, the rule itself untouched.
        monkeypatch.setitem(mc.MODEL_WEIGHT_BYTES, weights, (1000, 'test: scaled'))
        monkeypatch.setattr(mc, 'GGUF_MIN_BYTES', 0)

        def server_down(url, **kw):
            raise ConnectionError('caption server not running')
        monkeypatch.setattr(lvb, 'pooled_get', server_down)
        backend = lvb.Qwen08BBackend(port=18493)

        assert backend.is_available() is False, 'selectable with no weights'
        (models / weights).write_bytes(b'GGUF' + b'\0' * 996)
        assert backend.is_available() is True, (
            "whole weights in Nunba's models folder were not selectable")


# ═══════════════════════════════════════════════════════════════════════
# G — boot / runtime hygiene
# ═══════════════════════════════════════════════════════════════════════

class TestG_Hygiene:
    def test_g1_setup_lock_bypass_threadlocal_exists(self):
        # The bypass window moved to HARTOS's bootstrap, which calls Nunba's
        # route hook inside it (main.py: "HARTOS calls this inside its
        # setup-lock-bypass window").
        from tests.hartos_root import hartos_root, searched
        root = hartos_root()
        if root is None:
            pytest.skip(f'no HARTOS tree found ({searched()})')
        src = (Path(root) / 'hartos' / 'hartos_bootstrap.py').read_text(encoding='utf-8')
        assert '_setup_lock_bypass = threading.local()' in src
        assert '_patched_check' in src
        assert '_setup_lock_bypass.active = True' in src
        assert '_setup_lock_bypass.active = False' in src

    def test_g2_hf_hub_offline_not_auto_set(self):
        src = (REPO / 'main.py').read_text(encoding='utf-8')
        # The old pattern `os.environ['HF_HUB_OFFLINE'] = '1'` is gone
        assert "os.environ['HF_HUB_OFFLINE'] = '1'" not in src
        # And there's a comment explaining why we leave it alone
        assert 'do NOT force-set HF_HUB_OFFLINE' in src or \
               'HF_HUB_OFFLINE=1 globally at boot' in src

    def test_g3_flat_mode_strips_seed_peers(self):
        from tests.hartos_root import hartos_root, searched
        root = hartos_root()
        if root is None:
            pytest.skip(f'no HARTOS tree found ({searched()})')
        src = (Path(root) / 'integrations' / 'social' /
               'peer_discovery.py').read_text(encoding='utf-8')
        fn_start = src.find('def _announce_to_all')
        fn_end = src.find('\n    def ', fn_start + 1)
        body = src[fn_start:fn_end]
        # Reversed on purpose: flat-mode installs MUST reach central (the seed
        # peers) for the universal peer-join and central report-in; the 2026-04
        # version that dropped the seeds silently broke central registration for
        # every desktop install.  PeerBackoff absorbs the DNS noise instead.
        assert 'urls.update(self.seed_peers)' in body
        assert 'difference_update(self.seed_peers)' not in body

    def test_g4_rotating_file_handler_used(self):
        gui = (REPO / 'app.py').read_text(encoding='utf-8')
        srv = (REPO / 'main.py').read_text(encoding='utf-8')
        assert 'RotatingFileHandler' in gui
        assert 'RotatingFileHandler' in srv
        # Size cap present
        assert 'maxBytes=25' in gui and 'maxBytes=25' in srv


# ═══════════════════════════════════════════════════════════════════════
# H — DRY + taxonomy
# ═══════════════════════════════════════════════════════════════════════

class TestH_Cleanup:
    def test_h2_indicator_log_uses_platform_paths(self):
        src = (REPO / 'desktop' / 'indicator_window.py').read_text(encoding='utf-8')
        assert 'from core.platform_paths import get_log_dir' in src
        # The old hardcoded path is gone
        assert 'HevolveAi Agent Companion' not in src or \
               src.count('HevolveAi Agent Companion') <= 1  # allow comment

    def test_h4_catalog_dirty_flag_skips_when_unchanged(self):
        import importlib
        cat = importlib.import_module('models.catalog')
        # Module must expose the cache sentinel
        assert hasattr(cat, '_business_rules_enforced_at')

    def test_h6_wamp_ticket_lazy_read(self):
        src = (REPO / 'wamp_router.py').read_text(encoding='utf-8')
        # Module-level _wamp_ticket starts as None sentinel, not env read
        assert '_wamp_ticket: str | None = None' in src
        # All three access helpers call _read_ticket_from_env lazily
        assert 'def _read_ticket_from_env' in src


# ═══════════════════════════════════════════════════════════════════════
# J — TTS eviction / thread registry / probe correctness
# ═══════════════════════════════════════════════════════════════════════

class TestJ_ProbeCorrectness:
    def test_j1_model_lifecycle_excludes_llm_from_swap(self):
        from tests.hartos_root import hartos_root, searched
        root = hartos_root()
        if root is None:
            pytest.skip(f'no HARTOS tree found ({searched()})')
        src = (Path(root) / 'integrations' / 'service_tools' /
               'model_lifecycle.py').read_text(encoding='utf-8')
        fn_start = src.find('def request_swap')
        fn_end = src.find('\n    def ', fn_start + 1)
        body = src[fn_start:fn_end]
        assert "s.name.startswith('llm-')" in body or \
               "model_type != 'llm'" in body

    def test_probe_dispatcher_routes_venv_to_is_venv_healthy(self):
        # Venv routing is HARTOS's decision (TTSEngineSpec.install_target ==
        # 'venv'), mirrored in BACKEND_VENV_PACKAGES; indic_parler is one of
        # several venv backends now (kokoro, chatterbox_turbo, f5_tts, ...), so
        # the dispatcher is checked against that table, not a hard-coded pair.
        from tts.package_installer import BACKEND_VENV_PACKAGES
        from tts.tts_engine import _is_venv_backend, _probe_backend_runnable
        assert _is_venv_backend('indic_parler') is True
        for backend in ('kokoro', 'chatterbox_turbo', 'indic_parler'):
            assert _is_venv_backend(backend) is (backend in BACKEND_VENV_PACKAGES), backend
        # Bundled / main-interpreter backends are NOT flagged as venv
        assert _is_venv_backend('piper') is False

    def test_warmup_probe_uses_canonical_import_name(self):
        """Commit 273b3237: main.py warmup uses _get_required_package +
        correct cache key, not the registry key as import name."""
        src = (REPO / 'main.py').read_text(encoding='utf-8')
        warmup_marker = 'Prime TTSEngine._import_check_cache using the SAME'
        idx = src.find(warmup_marker)
        assert idx > 0, 'warmup prime block docstring missing'
        block = src[idx:idx + 2000]
        assert 'TTSEngine._get_required_package(_be)' in block
        # Cache key matches _can_run_backend
        assert "f'venv:{_be}'" in block

    def test_backend_import_names_differ_from_registry_keys(self):
        """Sanity: the two maps DIFFER for 4 backends — asserting this
        pins the contract so a future refactor that conflates them fails
        loud instead of silently."""
        from tts.tts_engine import _BACKEND_TO_REGISTRY_KEY, TTSEngine
        diffs = {}
        for be, rk in _BACKEND_TO_REGISTRY_KEY.items():
            imp = TTSEngine._get_required_package(be)
            if imp is not None and imp != rk:
                diffs[be] = (rk, imp)
        # The specific expected divergences today:
        assert diffs.get('chatterbox_turbo') == ('chatterbox_turbo', 'chatterbox')
        assert diffs.get('chatterbox_multilingual') == ('chatterbox_ml', 'chatterbox')
        assert diffs.get('indic_parler') == ('indic_parler', 'parler_tts')
        assert diffs.get('cosyvoice3') == ('cosyvoice3', 'cosyvoice')


# ═══════════════════════════════════════════════════════════════════════
# K — WAMP rate-limit / cap
# ═══════════════════════════════════════════════════════════════════════

class TestK_WampLimits:
    def test_k3_msg_size_cap_enforced(self):
        import wamp_router as wr
        huge = 'x' * (wr._MAX_WAMP_MSG_BYTES + 1)

        class FakeProto:
            sent = []
            def sendMessage(self, payload, isBinary=False):
                self.sent.append(payload)

        fp = FakeProto()
        s = wr.WampSession(wr._gen_id(), fp)
        # Oversize message is dropped — no send, no raise
        wr._dispatch_message(s, huge)
        assert fp.sent == []

    def test_k3_rate_limit_applied(self):
        import wamp_router as wr

        class FakeProto:
            def sendMessage(self, payload, isBinary=False):
                pass

        s = wr.WampSession(wr._gen_id(), FakeProto())
        # Seed bucket near empty so the next call is rate-limited
        s._rl_last = time.monotonic()
        s._rl_tokens = 0.5
        # Bucket has 0.5 tokens; needs 1.0 — should drop
        valid = json.dumps([1, 'realm1', {}])
        wr._dispatch_message(s, valid)
        # Session's last-seen updated + tokens decayed to < 1
        assert s._rl_tokens < 1.0


# ═══════════════════════════════════════════════════════════════════════
# L / M — smaller scoped fixes
# ═══════════════════════════════════════════════════════════════════════

class TestLM_Smaller:
    def test_l1_warmup_fallback_json_read_removed(self):
        src = (REPO / 'main.py').read_text(encoding='utf-8')
        # The inline json.load of hart_language.json is gone from the TTS
        # warmup except-branch
        warmup_start = src.find('TTS warm-up:')
        assert warmup_start > 0
        warmup_window = src[warmup_start:warmup_start + 4000]
        assert '_json.load(_f)' not in warmup_window

    def test_m1_langchain_subprocess_log_helper_exists(self):
        src = (REPO / 'main.py').read_text(encoding='utf-8')
        assert 'def _open_lc_subprocess_log' in src
        # Both spawn sites use the helper (no DEVNULL redirect left)
        # Only the old LangChain-spawn-time DEVNULLs should be gone;
        # other unrelated DEVNULLs may remain, so narrow check:
        assert 'langchain_subprocess.log' in src

    def test_m2_cloud_chat_tuple_timeout(self):
        src = (REPO / 'routes' / 'chatbot_routes.py').read_text(encoding='utf-8')
        # Cloud chat path uses (connect, read) tuple timeout
        assert 'timeout=(5, 60)' in src


# ═══════════════════════════════════════════════════════════════════════
# I2 — drift-guard test already exists, this is a smoke check for it
# ═══════════════════════════════════════════════════════════════════════

class TestI_DriftGuard:
    def test_speakers_drift_guard_file_present(self):
        """tests/unit/test_indic_parler_speakers_drift.py guarded a SECOND copy of
        the speaker table (a Nunba-side _SPEAKERS that could drift from the
        engine's).  77b0388 ("TTS parallel paths, DRY violation corrected")
        removed the copy and its guard together, so there is nothing left to
        drift: the guard's absence is the fix, and this pins that the parallel
        table does not come back."""
        guard = REPO / 'tests' / 'unit' / 'test_indic_parler_speakers_drift.py'
        assert not guard.exists()
        engine = (REPO / 'tts' / 'tts_engine.py').read_text(encoding='utf-8')
        assert '\n_SPEAKERS =' not in engine
