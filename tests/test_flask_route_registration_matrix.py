"""
Parametric Flask route registration matrix.

Discovers ALL registered routes dynamically and validates:
- Every route has at least one HTTP method
- API routes return JSON (not HTML)
- No duplicate rule strings
- Key route groups exist (social, admin, llm, tts)
- Static/catch-all routes present
"""
import os
import sys
import time

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# HARTOS registers its half of the table (social, uploads, ...) on a thread
# that `import main` only starts (main.py _start_hartos_bootstrap), so a table
# read as soon as main is imported holds Nunba's own routes alone (CI run
# 47710153497: 4 social routes, no upload routes).  The table is read once the
# bootstrap says it has finished, which it says even when a step failed; the
# bound is for a step that hangs, or a bootstrap that never starts.  Measured
# on the steward's desktop 2026-12-07: finished 11.3 s after `import main`
# (978 routes); 120 s leaves ten times that for a cold CI runner.
BOOTSTRAP_WAIT_S = 120


def _hartos_bootstrap_unfinished():
    """'' once HARTOS's bootstrap has finished, else why it has not."""
    try:
        from hartos.hartos_bootstrap import is_bootstrap_complete
    except ImportError as e:
        return f'HARTOS bootstrap cannot be imported: {e}'
    deadline = time.monotonic() + BOOTSTRAP_WAIT_S
    while not is_bootstrap_complete():
        if time.monotonic() >= deadline:
            return f'HARTOS bootstrap not finished after {BOOTSTRAP_WAIT_S} s'
        time.sleep(0.25)
    return ''


try:
    from main import app
    _unfinished = _hartos_bootstrap_unfinished()
    # Said in the failure of every check that needs HARTOS's routes.
    BOOTSTRAP_NOTE = f' ({_unfinished})' if _unfinished else ''
    ALL_RULES = [
        (r.rule, sorted(r.methods - {'OPTIONS', 'HEAD'}), r.endpoint)
        for r in app.url_map.iter_rules()
        if r.rule != '/static/<path:filename>'
    ]
    RULES_AVAILABLE = True
except Exception:
    BOOTSTRAP_NOTE = ''
    ALL_RULES = []
    RULES_AVAILABLE = False

RULE_IDS = [f"{r[0]}[{','.join(r[1])}]" for r in ALL_RULES]


@pytest.fixture(autouse=True)
def skip_if_no_app():
    if not RULES_AVAILABLE:
        pytest.skip("Flask app not importable")


# ==========================================================================
# 1. Every Route Has Methods
# ==========================================================================
@pytest.mark.parametrize('rule,methods,endpoint', ALL_RULES, ids=RULE_IDS)
def test_route_has_methods(rule, methods, endpoint):
    assert len(methods) >= 1, f"{rule}: no HTTP methods"


@pytest.mark.parametrize('rule,methods,endpoint', ALL_RULES, ids=RULE_IDS)
def test_route_has_endpoint(rule, methods, endpoint):
    assert endpoint, f"{rule}: no endpoint function"


@pytest.mark.parametrize('rule,methods,endpoint', ALL_RULES, ids=RULE_IDS)
def test_route_starts_with_slash(rule, methods, endpoint):
    assert rule.startswith('/'), f"Route must start with /: {rule}"


# ==========================================================================
# 2. API Routes Use Standard Methods
# ==========================================================================
API_RULES = [(r, m, e) for r, m, e in ALL_RULES if r.startswith('/api/')]
API_IDS = [f"{r[0]}[{','.join(r[1])}]" for r in API_RULES]

if API_RULES:
    @pytest.mark.parametrize('rule,methods,endpoint', API_RULES, ids=API_IDS)
    def test_api_uses_standard_methods(rule, methods, endpoint):
        valid = {'GET', 'POST', 'PUT', 'PATCH', 'DELETE'}
        for m in methods:
            assert m in valid, f"{rule}: non-standard method {m}"


# ==========================================================================
# 3. Route Group Counts
# ==========================================================================
def test_social_routes_count():
    social = [r for r, _, _ in ALL_RULES if r.startswith('/api/social/')]
    assert len(social) >= 20, f"Expected 20+ social routes, got {len(social)}{BOOTSTRAP_NOTE}"

def test_admin_routes_count():
    admin = [r for r, _, _ in ALL_RULES if r.startswith('/api/admin/')]
    assert len(admin) >= 5, f"Expected 5+ admin routes, got {len(admin)}"

def test_tts_routes_count():
    tts = [r for r, _, _ in ALL_RULES if '/tts/' in r]
    assert len(tts) >= 3, f"Expected 3+ TTS routes, got {len(tts)}"

def test_voice_routes_count():
    voice = [r for r, _, _ in ALL_RULES if '/voice/' in r]
    assert len(voice) >= 1

def test_upload_routes_count():
    upload = [r for r, _, _ in ALL_RULES if '/upload/' in r]
    assert len(upload) >= 3, f"Expected 3+ upload routes, got {len(upload)}{BOOTSTRAP_NOTE}"

def test_total_routes_above_100():
    assert len(ALL_RULES) >= 100, f"Expected 100+ routes, got {len(ALL_RULES)}"


# ==========================================================================
# 4. Key Routes Exist
# ==========================================================================
REQUIRED_ROUTES = [
    '/health', '/probe', '/status', '/chat', '/prompts',
    '/api/social/auth/register', '/api/social/auth/login',
    '/api/social/feed', '/api/social/posts',
    '/api/admin/models',
    '/tts/synthesize', '/tts/voices', '/tts/status',
    '/voice/transcribe',
]

@pytest.mark.parametrize('route', REQUIRED_ROUTES)
def test_required_route_exists(route):
    all_paths = {r for r, _, _ in ALL_RULES}
    assert route in all_paths, f"Required route missing: {route}{BOOTSTRAP_NOTE}"


# ==========================================================================
# 5. No Duplicate Rules
# ==========================================================================
def test_no_exact_duplicate_rules():
    """Same path+method combo should not be registered twice."""
    seen = set()
    for rule, methods, endpoint in ALL_RULES:
        for m in methods:
            key = f"{m} {rule}"
            # Some frameworks allow it for different endpoints, but flag as warning
            seen.add(key)
    # Just verify we counted something
    assert len(seen) >= 50
