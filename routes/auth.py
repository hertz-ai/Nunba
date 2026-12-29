"""Shared authentication decorators for Nunba Flask routes.

Single source of truth — used by main.py and chatbot_routes.py.
"""
import hmac
import logging
import os
from functools import wraps

from flask import jsonify, request

# Read once at import time (not per-request)
API_TOKEN = os.environ.get('NUNBA_API_TOKEN', '')


def _ci_trusts_every_caller():
    """HARTOS's rule for Nunba's staging container
    (core.auth_local.ci_trusts_every_caller), imported rather than copied so
    the dispatcher, these decorators and HARTOS's gate cannot disagree about
    it.  Without HARTOS, nobody is trusted that way."""
    try:
        from core.auth_local import ci_trusts_every_caller
    except Exception:
        return False
    return ci_trusts_every_caller()


def is_local_environ(environ):
    """True when a WSGI request comes from this machine: HARTOS's one rule,
    core.auth_local.is_local_environ, imported rather than copied.

    Local means the SOCKET peer is loopback and, when that peer is a proxy on
    this machine, the client it forwards is loopback too.  A forwarded claim
    never makes a request local: this used to take the FIRST
    X-Forwarded-For hop behind TRUSTED_PROXY, so a client that wrote
    '127.0.0.1' there was this machine (review of HARTOS 291e548df, F3).

    CI bypass: HARTOS's core.auth_local.ci_trusts_every_caller, imported
    rather than copied so the two rules cannot diverge again.  NUNBA_CI=1
    (set ONLY by docker-compose.staging.yml, whose e2e probe arrives through
    Docker's port mapping from the bridge IP, not 127.0.0.1) trusts every
    caller in a build run from source; an installed (frozen) build ignores
    it.  Without HARTOS, nobody is trusted that way.

    The one loopback rule: _is_local_request applies it to the current Flask
    request, and app.py's dispatcher to a raw environ before any app has it.
    """
    try:
        from core.auth_local import is_local_environ as _rule
    except Exception:
        # ImportError (an older HARTOS) or a HARTOS module that failed part-
        # way: the fallback is the same rule, so it can neither grant nor
        # refuse more (tests/test_inprocess_dispatch_reachable.py covers the
        # half-loaded module, tests/test_one_client_address_rule.py the rest).
        return _is_local_environ_without_hartos(environ)
    return _rule(environ)


def _is_local_environ_without_hartos(environ):
    """HARTOS's rule (core.auth_local._local_from) for a HARTOS without
    is_local_environ: an installed desktop whose bundled core/auth_local.py
    predates it (measured 2026-09-27: both installed copies, md5 c4b060ce).

    The same two conditions, so the degraded path can neither grant more nor
    refuse more: the SOCKET peer is loopback, and when it forwarded a client
    (a proxy on this machine) the LAST X-Forwarded-For hop, the one that
    proxy appended, is loopback too.  A TRUSTED_PROXY that is loopback and
    names no client is not local.  Tested with the import forced to fail
    (tests/test_one_client_address_rule.py).
    """
    import ipaddress

    def _norm(v):
        v = (v or '').strip().strip('[]').lower()
        try:
            ip = ipaddress.ip_address(v)
            return str(getattr(ip, 'ipv4_mapped', None) or ip)
        except ValueError:
            return v

    def _loop(v):
        v = _norm(v)
        if v == 'localhost':
            return True
        try:
            return ipaddress.ip_address(v).is_loopback
        except ValueError:
            return False

    if _ci_trusts_every_caller():
        return True
    remote = _norm(environ.get('REMOTE_ADDR', ''))
    if not _loop(remote):
        return False
    hops = [h for h in (environ.get('HTTP_X_FORWARDED_FOR') or '').split(',')
            if h.strip()]
    if hops:
        return _loop(hops[-1])
    trusted = {_norm(p) for p in os.environ.get('TRUSTED_PROXY', '').split(',')
               if p.strip()}
    return remote not in trusted


def _is_local_request():
    """Check if the current Flask request is truly local (is_local_environ)."""
    return is_local_environ(request.environ)


def app_for_caller(environ, full_app, boot_app):
    """The app a request is served by, for app.py's dispatcher.

    This machine's callers get full_app as soon as it exists.  Another machine
    gets it only once HARTOS's API gate is confirmed on it
    (security.middleware.install_api_gate sets ``_hartos_api_gate`` after
    checking the hook is in place), and boot_app's stubs until then, so the
    desktop never serves /chat ungated to its network whatever fails at boot.
    Peers see the stubs for that window too.
    """
    if full_app is None:
        return boot_app
    if getattr(full_app, '_hartos_api_gate', False) or is_local_environ(environ):
        return full_app
    return boot_app


def _has_valid_token():
    """True when the request carries `Authorization: Bearer <NUNBA_API_TOKEN>`.

    Compared as bytes: hmac.compare_digest on two str raises TypeError if
    either holds a non-ASCII character, and the header is caller-controlled,
    so a junk token surfaced as a 500 instead of a 401.
    """
    if not API_TOKEN:
        return False
    auth_header = request.headers.get('Authorization', '')
    if not auth_header.startswith('Bearer '):
        return False
    return hmac.compare_digest(auth_header[7:].encode('utf-8', 'surrogatepass'),
                               API_TOKEN.encode('utf-8', 'surrogatepass'))


def _unauthorized(message):
    """The one 401 this module returns, so a refusal cannot grow a second
    copy of the local-or-token rule (tests/test_inprocess_dispatch_reachable.py
    test_source_guard_one_local_or_token_rule).  Each caller says what was
    wrong and what to do."""
    return jsonify({'error': 'Unauthorized', 'message': message}), 401


def require_local_or_token(f):
    """Decorator to protect sensitive endpoints.

    Allows access if:
    1. Request comes from localhost (127.0.0.1 or ::1), accounting for proxies
    2. Valid API token is provided in Authorization header
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if _is_local_request() or _has_valid_token():
            return f(*args, **kwargs)

        return _unauthorized(
            'This endpoint requires local access or valid API token')

    return decorated_function


def is_admitted_device():
    """Whether this request is a phone the owner allowed.

    On a desktop, HARTOS's API gate (security.middleware, install_api_gate)
    runs before every route.  It admits a phone that signed its token with
    the key the owner allowed, and marks that request g.auth_source ==
    'device' with g.device_public_key and the token's claims in
    g.jwt_payload.  The one reading of that mark: a route that acts for a
    person also needs the token's user (admitted_device_user); the
    in-process dispatcher (hartos_backend_adapter) forwards the token and
    HARTOS binds the user itself.
    """
    from flask import g
    return (getattr(g, 'auth_source', None) == 'device'
            and bool(getattr(g, 'device_public_key', None)))


def admitted_device_user():
    """The user id an admitted phone's token names, else None: None for
    every other caller, and for an admitted phone whose token names no
    user, so a route never acts for nobody."""
    if not is_admitted_device():
        return None
    from flask import g
    uid = (getattr(g, 'jwt_payload', None) or {}).get('user_id')
    return None if uid in (None, '') else str(uid)


def require_local_token_or_device(f):
    """require_local_or_token, and a phone the owner allowed, acting as its
    token's user only.

    require_local_or_token alone refuses that phone (it is neither this
    machine nor the local token), so a frame from it got 401 after the gate
    had admitted it.  The route must act only as admitted_device_user().  An
    admitted phone whose token names no user is told so, not that its token
    is invalid.
    """
    guarded = require_local_or_token(f)

    @wraps(f)
    def decorated_function(*args, **kwargs):
        if admitted_device_user() is not None:
            return f(*args, **kwargs)
        if is_admitted_device():
            return _unauthorized("This phone's token names no user. Sign in "
                                 "on the phone, then send again.")
        return guarded(*args, **kwargs)

    return decorated_function


def require_local_or_token_for_sign_in(f):
    """require_local_or_token for a route that reads or writes this
    desktop's own sign-in: app.py's /api/storage/set and
    /api/storage/get/<key>, over user_data.json, which names the desktop
    owner the consent gates act for and holds the Hevolve login a phone's
    cloud turn spends.  Only the page on this machine (127.0.0.1) signs in
    or out there, or a caller with the local token.

    HARTOS's gate lets another machine through with a credential it
    verifies: the API key when one is set, the token of a phone the owner
    allowed, or a sign-in, which on a personal desktop (HARTOS #52) must
    be the owner's or an account the owner allowed a phone as.  None of
    them is a reason to hand it this machine's sign-in.  A LAN device's
    guest JWT from the exempt /api/social/auth/guest-register passed as
    'jwt', read the owner's login back and posted itself as the desktop
    owner (review rv_aedb, measured, before #52): now the gate refuses it
    (403) unless the owner allowed that account, and then it gets
    require_local_or_token's 401 here.  A phone the owner allowed is told
    why instead, with 403 (review rv_6546: a phone allowed as B posted
    {user_id: B, access_token: ''} and signed owner A out); it keeps its own
    sign-in on the phone.
    """
    guarded = require_local_or_token(f)

    @wraps(f)
    def decorated_function(*args, **kwargs):
        if is_admitted_device():
            return jsonify({
                'success': False,
                'error': ("This desktop's sign-in is managed on the desktop: "
                          "sign in or out in Nunba there. This phone keeps "
                          "its own sign-in."),
            }), 403
        return guarded(*args, **kwargs)

    return decorated_function


_origin_check_unavailable_logged = False


def _browser_origin_allowed():
    """HARTOS's Origin/Referer check, core.auth_local.is_safe_csrf_origin.

    Imported rather than copied, so "is this a same-origin browser request"
    has one implementation.  A request with neither header is not from a
    browser (the scheduler, call_stop_api) and passes without HARTOS being
    importable.  If HARTOS's check cannot be loaded, anything a browser sent
    is refused, Nunba's own loopback page included.  Its browser callers (the
    Providers page, and the SPA's card answers and uploads through the
    in-process HARTOS door) all need HARTOS to do their work, so refusing
    them while HARTOS cannot be loaded loses nothing.
    """
    global _origin_check_unavailable_logged
    if not (request.headers.get('Origin') or request.headers.get('Referer')):
        return True
    try:
        from core.auth_local import is_safe_csrf_origin
    except Exception as e:
        if not _origin_check_unavailable_logged:
            _origin_check_unavailable_logged = True
            logging.getLogger(__name__).warning(
                "HARTOS core.auth_local.is_safe_csrf_origin unavailable (%s); "
                "browser requests to CSRF-guarded routes are refused", e)
        return False
    return is_safe_csrf_origin()


def is_cross_site_browser_request():
    """Whether a web page from another site sent this request: its Origin
    (or Referer) is not this server's own and it carries no NUNBA_API_TOKEN,
    which a page in the browser cannot read.  The one test both readers use:
    _refuse_cross_origin refuses such a request, and app.py's set_storage
    lets it sign in only a desktop that has no account (the hevolve.ai
    page's sign-in post is one; owner 12-07)."""
    return not (_has_valid_token() or _browser_origin_allowed())


def _refuse_cross_origin(f):
    """403 for a browser request from another origin.  A valid NUNBA_API_TOKEN
    skips the check: a page in the browser cannot read the token."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not is_cross_site_browser_request():
            return f(*args, **kwargs)
        return jsonify({
            'error': 'Forbidden',
            'message': 'Cross-origin browser request rejected'
        }), 403

    return decorated_function


_page_check_unavailable_logged = False


def _this_servers_page():
    """HARTOS's core.auth_local.is_this_servers_page, imported rather than
    copied, so "which page sent this request" has one home beside
    is_safe_csrf_origin.  It wants a Host this port is served under (the
    DNS-rebinding barrier) and, when the request names an Origin or Referer,
    exactly this origin: scheme, host and port.  HARTOS's
    is_safe_csrf_origin is not enough for a secret: it accepts any loopback
    host on any port, and main.py's CORS handler echoes any
    http://localhost:* origin with credentials, so a page another program
    serves on this machine could read the reply (review of a9eca6f6,
    measured).

    Without HARTOS's check (an older HARTOS, or its core.serve missing),
    every page is refused, logged once as _browser_origin_allowed does.  The
    call is guarded as well as the import: is_this_servers_page imports
    core.serve itself.
    """
    global _page_check_unavailable_logged
    try:
        from core.auth_local import is_this_servers_page
        return is_this_servers_page()
    except Exception as e:
        if not _page_check_unavailable_logged:
            _page_check_unavailable_logged = True
            logging.getLogger(__name__).warning(
                "HARTOS core.auth_local.is_this_servers_page unavailable (%s); "
                "pages are refused by require_this_machines_page", e)
        return False


def require_this_machines_page(f):
    """require_local_or_token, plus _this_servers_page: for a route that
    hands this machine's secrets (the clipboard) to the page Nunba serves
    and to nothing else.  A valid NUNBA_API_TOKEN skips the page check, as
    in require_local_or_token_csrf_safe."""
    @wraps(f)
    def page_only(*args, **kwargs):
        if _has_valid_token() or _this_servers_page():
            return f(*args, **kwargs)
        return jsonify({
            'error': 'Forbidden',
            'message': "Only this machine's Nunba page can read this",
        }), 403
    guarded = require_local_or_token(page_only)
    guarded._this_machines_page_only = True
    return guarded


def require_local_or_token_csrf_safe(f):
    """require_local_or_token, plus a refusal for cross-origin browser requests.

    For state-changing routes a web page could reach.  A page in the user's
    browser sends its request from 127.0.0.1, so the local check alone cannot
    tell Nunba's own page from any other: at d2f33033 a POST from 127.0.0.1
    carrying `Origin: https://evil.example` was served by /time_agent
    (tests/test_inprocess_dispatch_reachable.py, red run 2026-09-14).
    Callers with no Origin (the scheduler, call_stop_api) and same-origin
    pages pass.  A valid NUNBA_API_TOKEN skips the Origin check, as HARTOS's
    decorator of the same name does.

    Composed from require_local_or_token rather than restating it, so the
    local-or-token rule and its 401 have one implementation.
    """
    return require_local_or_token(_refuse_cross_origin(f))
