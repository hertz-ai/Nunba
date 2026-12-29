"""
main.py -- Nunba Server

A Friend, A Well Wisher, Your LocalMind
Connect to Hivemind to collaborate with your friends' agents.
"""
# torch.__spec__ post-facto patch.
# app.py's frozen-build torch stub installs sys.modules['torch'] =
# types.ModuleType() with __spec__ = None, which makes Py 3.12
# importlib.util.find_spec('torch') raise ValueError.  The upstream
# fix is in app.py:980 (commit 2fbcca98) but this post-facto patch
# keeps BOTH paths working when main.py is loaded after a stub install
# from an older bundled app.py.  Safe to run even when the source is
# already patched (no-ops if __spec__ is already set).
import sys as _s_spec

try:
    from importlib.machinery import ModuleSpec as _MS_spec
    for _mod_name in ('torch', 'torch.autograd', 'torch.cuda',
                      'torch.nn', 'torch.nn.functional'):
        _m = _s_spec.modules.get(_mod_name)
        if _m is not None and getattr(_m, '__spec__', None) is None:
            try:
                _m.__spec__ = _MS_spec(
                    name=_mod_name, loader=None, origin='frozen_stub',
                    is_package=_mod_name in ('torch', 'torch.nn'),
                )
                if _mod_name == 'torch':
                    _m.__spec__.submodule_search_locations = []
            except Exception:
                pass
except Exception:
    pass

# WMI-hang prevention — Windows-only (MUST BE FIRST on Windows).
# platform.uname/node/system/release/version on Windows funnel through
# _wmi_query which hangs 60s+ when WMI is busy (Defender). Populate
# platform._uname_cache so every caller gets instant cached results
# and never touches WMI.  Witnessed 2026-04-21: startup blocked 70s+
# in desktop/ai_key_vault + 50s+ in mouseinfo (transitive via
# pyautogui).
#
# Do NOT run on macOS/Linux — the cache would override platform.system()
# from canonical 'Darwin'/'Linux' to lowercase (sys.platform is 'darwin'
# /'linux'), silently breaking any consumer that compares case-exact.
# Witnessed 2026-05-19: torch._load_global_deps fell back to .so on
# macOS arm64 because platform.system() returned 'darwin', so dlopen of
# libtorch_global_deps.so failed (the file ships only as .dylib).
import os as _o_wmi
import platform as _p_wmi
import sys as _s_wmi

if _s_wmi.platform == 'win32':
    try:
        import socket as _sk_wmi
        _hn_wmi = _sk_wmi.gethostname()
    except Exception:
        _hn_wmi = _o_wmi.environ.get('COMPUTERNAME') or 'unknown'
    try:
        from collections import namedtuple as _nt_wmi
        _UR_wmi = _nt_wmi('uname_result',
                          'system node release version machine processor')
        _p_wmi._uname_cache = _UR_wmi(
            system='Windows',
            node=_hn_wmi, release='', version='',
            machine=_o_wmi.environ.get('PROCESSOR_ARCHITECTURE', 'AMD64'),
            processor=_o_wmi.environ.get('PROCESSOR_IDENTIFIER', ''),
        )
    except Exception:
        pass
del _p_wmi, _s_wmi, _o_wmi
try:
    del _hn_wmi, _sk_wmi, _nt_wmi, _UR_wmi
except NameError:
    pass

import argparse
import logging
import os
import shlex
import subprocess
import tempfile
import threading
import traceback

# PYTORCH_CUDA_ALLOC_CONF is set in app.py (must be before first torch import).

# WebView2 autoplay: allow Audio.play() from async callbacks (TTS via SSE).
# Must be set before pywebview creates the WebView2 environment.
# main.py loads before webview.start() in the frozen build.
os.environ.setdefault('WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS',
                       '--autoplay-policy=no-user-gesture-required')

# HuggingFace: do NOT force-set HF_HUB_OFFLINE=1 globally at boot.
#
# The previous heuristic ("any model cache present → set OFFLINE")
# permanently blocked new TTS-backend installs from downloading their
# weights — witnessed 2026-04-21 in gui_app.log:
#     chatterbox_turbo install error: Cannot find an appropriate cached
#     snapshot folder ... outgoing traffic has been disabled. To enable
#     repo look-ups and downloads online, set 'HF_HUB_OFFLINE=0'.
# A user with cached Whisper / MiniCPM weights but missing Chatterbox
# could never auto-install the missing TTS engine because the cache
# heuristic flipped them into offline-only mode.
#
# huggingface_hub has its own ETag-based fast path that completes in
# ~50 ms when the cached file is current — the alleged 30-60s HEAD
# stall only manifests on a degraded network, where blocking outbound
# traffic doesn't help anyway (the install path needs the network).
#
# Users who want strict offline can still set HF_HUB_OFFLINE=1 in the
# env before launching Nunba.  Programmatic offline-during-read can be
# scoped by per-call kwargs to huggingface_hub APIs.
#
# Leaving HF_HUB_OFFLINE alone is the safer default for the auto-install
# venv pipeline.

from flask import Flask, jsonify, request, send_file

try:
    import pyautogui
    PYAUTOGUI_AVAILABLE = True
except Exception:
    pyautogui = None
    PYAUTOGUI_AVAILABLE = False
import hashlib
import ipaddress
import json
import platform
import socket
import sys
import time
import uuid
from io import BytesIO

import requests
from PIL import Image

# HARTOS's model storage, the voice-engine venvs and pip's cache follow the person's chosen models
# folder (#149); app.py did this first in the installed app, and a source run starts here.  Never
# raises; a variable already set is kept.
from desktop.models_location import apply_saved_models_location

apply_saved_models_location()

try:
    from desktop.indicator_window import get_status, initialize_indicator, toggle_indicator
except ImportError:
    logging.warning("Failed to import indicator_window (likely missing tkinter). UI features disabled.")
    def initialize_indicator(server_port=5000): return False
    def toggle_indicator(show=True, server_port=5000): return False
    def get_status(): return {"active": False, "start_time": 0}


def _splash(msg):
    """Update startup splash status. Safe no-op if splash not available."""
    try:
        # Use sys.modules to get the already-loaded app module.
        # A bare `import app as _app` re-executes app.py's module-level
        # code (including the single-instance guard) when main.py is
        # loaded via importlib from _import_main_app(), causing the
        # guard to fire SystemExit(0) on what looks like a duplicate
        # launch.  sys.modules lookup avoids the re-execution.
        _app = sys.modules.get('app') or sys.modules.get('__main__')
        if _app and hasattr(_app, '_startup_splash_update'):
            _app._startup_splash_update(msg)
    except Exception:
        pass


_splash('Configuring database...')

# ============== Configure hart-backend for local SQLite ==============
# Set database path BEFORE importing ANY hart-backend modules (chatbot_routes
# triggers import chain: adapter → helper → cache_loaders which reads HEVOLVE_DB_PATH
# at module level to resolve AGENT_DATA_DIR).
# Cross-platform: Windows → ~/Documents/Nunba, macOS → ~/Library/Application Support/Nunba,
# Linux → ~/.config/nunba, HARTOS OS → /var/lib/hartos. Override with NUNBA_DATA_DIR env var.
try:
    from core.platform_paths import get_data_dir, get_db_dir, get_db_path
    PROGRAM_DATA_DIR = get_data_dir()
    NUNBA_DB_PATH = get_db_path('hevolve_database.db')
except ImportError:
    # Fallback if HARTOS not installed yet
    _home = os.path.expanduser('~')
    if sys.platform == 'win32':
        PROGRAM_DATA_DIR = os.path.join(_home, 'Documents', 'Nunba')
    elif sys.platform == 'darwin':
        PROGRAM_DATA_DIR = os.path.join(_home, 'Library', 'Application Support', 'Nunba')
    else:
        PROGRAM_DATA_DIR = os.path.join(_home, '.config', 'nunba')
    NUNBA_DB_PATH = os.path.join(PROGRAM_DATA_DIR, 'data', 'hevolve_database.db')

# Ensure data directory exists
os.makedirs(os.path.dirname(NUNBA_DB_PATH), exist_ok=True)

# Configure hart-backend to use local SQLite
os.environ.setdefault('HEVOLVE_DB_PATH', NUNBA_DB_PATH)
os.environ.setdefault('HARTOS_BACKEND_URL', 'http://localhost:6777')  # LangChain service port
# Signal bundled mode so langchain/HevolveAI redirect logs to Documents/Nunba/logs
os.environ['NUNBA_BUNDLED'] = '1'

# ── Phase 7+ feature flags — Wave 1 batch enable (additive flags only) ──
# Each flag gates an additive code path: new route, new model registration,
# new daemon trigger, or new helper.  Off-path is no-op or empty fallback;
# audited 2026-05-09 (zero parallel paths, zero DRY violations).
# Data-shape flags (tenancy_v2, members_v2, friends_v2, post_privacy,
# moderation_v2, multi_tenant_cloud, tenant_strict_mode) and build-system
# flags (electron_build) are deferred — they need schema migration audit
# before flip; tracked separately.
# setdefault preserves any explicit override from the deploy environment.
# DRY: single dict + one loop replaces 20 setdefault repetitions.
# New flags: add one line to _FLAG_DEFAULTS, no risk of forgetting
# the setdefault call.  Comments document the WHY for each group;
# the dict literal is grouped to match the prior block exactly.
#
# Wave 2 data-shape flag context (schemas v41/v48/v50 verified live):
#   FRIENDS_V2   — friend-graph routes (10+ endpoints in api.py:449+).
#                  Schema v41 already created friendships table; gate is
#                  endpoint-only, no legacy data.
#   POST_PRIVACY — public/friends/community/private gating.
#                  v48 added posts.privacy column; privacy.py:_normalize
#                  maps NULL→'public' so all 363 pre-flag posts stay
#                  exactly as visible as before.
#   MODERATION_V2 — ContentClassifier post-DLP audit + is_quarantined.
#                   v50 added content_moderation_decisions table +
#                   posts.is_quarantined; legacy posts have no decision
#                   rows (audit-trail gap, acceptable per Phase 7e plan).
#
# DISPATCH_VIA_CHAT — read by HARTOS integrations/agentic_router.py
# dispatch_to_agent.  On, a social agent's turn is the same /chat turn a
# call turn is (_call_turn_reply: the agent's recipe, persona, tools and the
# person's history) instead of a raw single-shot llm.invoke; when /chat
# gives no reply, the plain model answers, so flag-on is strictly additive.
#
# Skipped — DEAD CONFIG (declared in feature_flags._DEFAULTS but no active
# reader in code; flipping would be no-op):
#   tenancy_v2 / members_v2 / multi_tenant_cloud / electron_build.
# Skipped — NO-OP for flat/desktop tier (g.tenant_id is None):
#   tenant_strict_mode.
# HEVOLVE_AGENT_ENGINE_ENABLED + HEVOLVE_SPECULATIVE_ENABLED are LLM-gated;
# set in app.py:1417 only when an LLM is configured (avoids agent-engine
# startup with no LLM, which would emit errors).  Don't duplicate here.
_FLAG_DEFAULTS = {
    # Wave 1 — additive feature flags
    'HEVOLVE_FLAG_MENTIONS_AUTOCOMPLETE': 'true',
    'HEVOLVE_FLAG_MENTIONS': 'true',
    'HEVOLVE_FLAG_AGENT_MEMBERS': 'true',
    'HEVOLVE_FLAG_INVITES_V2': 'true',
    'HEVOLVE_FLAG_CONVERSATIONS': 'true',
    'HEVOLVE_FLAG_REACTIONS': 'true',
    'HEVOLVE_FLAG_SYNC_V1': 'true',
    'HEVOLVE_FLAG_CALLS_V1': 'true',
    'HEVOLVE_FLAG_AGENT_VOICE_BRIDGE': 'true',
    'HEVOLVE_FLAG_WEAR_CALLS': 'true',
    'HEVOLVE_FLAG_NUNBA_DESKTOP_V2': 'true',
    'HEVOLVE_FLAG_E2E_DMS': 'true',
    # Wave 2 — data-shape flags
    'HEVOLVE_FLAG_FRIENDS_V2': 'true',
    'HEVOLVE_FLAG_POST_PRIVACY': 'true',
    'HEVOLVE_FLAG_MODERATION_V2': 'true',
    # Dispatch + vision + RSI
    'HEVOLVE_FLAG_DISPATCH_VIA_CHAT': 'true',
    'HEVOLVE_VISION_LITE_ENABLED': 'true',
    'HEVOLVE_RSI_REALTIME': 'true',
    'HEVOLVE_RSI_EXPLORE': 'true',
}
for _flag_name, _flag_default in _FLAG_DEFAULTS.items():
    os.environ.setdefault(_flag_name, _flag_default)

# Restore persisted node config (master key, tier) from previous session
_node_config_path = os.path.join(PROGRAM_DATA_DIR, 'data', 'node_config.json')
if os.path.isfile(_node_config_path):
    try:
        with open(_node_config_path) as _ncf:
            _node_cfg = json.load(_ncf)
        if _node_cfg.get('master_key_hex'):
            os.environ.setdefault('HEVOLVE_MASTER_PRIVATE_KEY', _node_cfg['master_key_hex'])
        if _node_cfg.get('tier'):
            os.environ.setdefault('HEVOLVE_NODE_TIER', _node_cfg['tier'])
    except Exception:
        pass  # Config unreadable — proceed with defaults

# Ensure SSL certs are findable in frozen builds (autogen/httpx need this)
if not os.environ.get('SSL_CERT_FILE'):
    try:
        import certifi
        os.environ['SSL_CERT_FILE'] = certifi.where()
    except Exception:
        pass

# Dev mode: disable social rate limiter when running locally (not frozen/production)
# This must be set BEFORE importing social modules (rate_limiter reads env at import time)
if not getattr(sys, 'frozen', False):
    os.environ.setdefault('SOCIAL_RATE_LIMIT_DISABLED', '1')

# Import chatbot routes (AFTER env vars are set so hart-backend modules resolve paths correctly)

# Try to import hart-backend adapter
HARTOS_BACKEND_AVAILABLE = False
try:
    from routes.hartos_backend_adapter import create_proxy_blueprint
    HARTOS_BACKEND_AVAILABLE = True
    # Register alias so HARTOS code using bare "from hartos_backend_adapter" works
    import sys

    import routes.hartos_backend_adapter as _hba
    sys.modules['hartos_backend_adapter'] = _hba
except Exception as e:
    # Use logging (not print) — in frozen mode print goes to devnull and is lost.
    # In frozen mode the root logger already has gui_app.log handler from app.py.
    logging.warning(f"hartos_backend_adapter import failed: {e}")

_splash('Loading chat routes...')
from routes import chatbot_routes

_splash('Loading social platform...')
# Try to import hart-backend directly (pip installed).  Uses
# core.optional_import so the failure (if any) lands in
# /api/admin/diag/degradations instead of being silently swallowed.
HARTOS_BACKEND_DIRECT = False
try:
    # Availability probe ONLY — we no longer bind init_social/social_bp/
    # init_db/get_engine at module load.  HARTOS owns its own bootstrap
    # via ``hartos_bootstrap.bootstrap()``; consumers must not reach
    # past the facade.  See `tests/test_hartos_facade_only.py` for the
    # AST guard, and the framework-bootstrap section near the bottom of
    # this file for the call site.
    from core.optional_import import optional_import as _opt_import
    _social_mod = _opt_import(
        'integrations.social',
        reason='HARTOS social platform (posts, comments, channels, auth)',
    )
    _social_models = _opt_import(
        'integrations.social.models',
        reason='HARTOS social DB engine availability probe',
    )
    if _social_mod is not None and _social_models is not None:
        HARTOS_BACKEND_DIRECT = True
    del _social_mod, _social_models
except Exception as _se:
    # core.optional_import itself failing is a cold-boot bug — log loud.
    logging.warning(f"social platform optional-import wiring failed: {_se}")

# Import crash reporter — visible in /api/admin/diag/degradations so the
# operator can SEE that crash telemetry is off (silent absence used to be
# the failure mode for "we never get crash reports from this build").
CRASH_REPORTER_AVAILABLE = False
add_breadcrumb = None
capture_exception = None
capture_message = None
create_crash_reporter_blueprint = None
init_crash_reporting = None
set_user = None
get_crash_status = None
try:
    from core.optional_import import optional_import as _opt_import_cr
    _cr_mod = _opt_import_cr(
        'desktop.crash_reporter',
        reason='Sentry crash reporter (operator-visible incident telemetry)',
    )
    if _cr_mod is not None:
        add_breadcrumb = _cr_mod.add_breadcrumb
        capture_exception = _cr_mod.capture_exception
        capture_message = _cr_mod.capture_message
        create_crash_reporter_blueprint = _cr_mod.create_crash_reporter_blueprint
        init_crash_reporting = _cr_mod.init_crash_reporting
        set_user = _cr_mod.set_user
        get_crash_status = _cr_mod.get_status
        CRASH_REPORTER_AVAILABLE = True
except Exception as _cre:
    logging.warning(f"crash_reporter optional-import wiring failed: {_cre}")

# Define default paths in Documents (uses PROGRAM_DATA_DIR defined above)
DEFAULT_LOG_DIR = os.path.join(PROGRAM_DATA_DIR, 'logs')
DEFAULT_LOG_FILE = os.path.join(DEFAULT_LOG_DIR, 'server.log')
DEFAULT_DEVICE_ID_FILE = os.path.join(PROGRAM_DATA_DIR, 'device_id.json')


def _export_owner_identity():
    """Boot-declare the desktop owner for daemon consent asks (#698).

    hive_guardrails' consent gate can only ASK a human it can name;
    daemon goals carry no requester, so the gate falls back to
    HEVOLVE_OWNER_USER_ID — the same boot-set trust source
    crossbar_server.py uses for publish auth.  The owner is the signed-in
    user, else this desktop's guest (desktop.guest_identity
    .get_desktop_owner_id).  This used to read user_data.json from
    get_data_dir()/storage, which nothing writes, so the signed-in user was
    never exported and asks went to the guest id, which the signed-in
    clients do not subscribe to (live 2026-09-14: targeted=0 of 2).

    Boot is only the FIRST export: /api/storage/set re-exports on every
    sign-in and sign-out through the same writer, so the owner never freezes
    at the boot-time guest.
    """
    try:
        from desktop.guest_identity import sync_owner_identity_env
        sync_owner_identity_env()
    except Exception as e:
        logging.warning(f"desktop owner export failed at boot: {e}")


_export_owner_identity()

def get_app_directory():
    """Get the application directory - works in both dev and frozen environments"""
    if getattr(sys, 'frozen', False):
        # Running as frozen executable
        return os.path.dirname(sys.executable)
    else:
        # Running as script
        return os.path.dirname(os.path.abspath(__file__))

APP_DIR = get_app_directory()

# Landing page build directory (built from landing-page source in Nunba)
LANDING_PAGE_BUILD_DIR = os.path.join(APP_DIR, 'landing-page', 'build')

# Default stop-API URL — resolved from HARTOS so cloud-trainer
# deployments can override via HEVOLVE_STOP_API_URL.  Default is empty
# string for local installs (no cloud trainer to stop) — callers
# below skip the POST when args.stop_api_url is falsy.  Used to live
# as a hardcoded `http://gcp_training2.hertzai.com:5001/stop`
# literal that timed out silently on every shutdown of every local
# install for years.
try:
    from core.config_cache import get_stop_api_url as _get_stop_api_url
    DEFAULT_STOP_API_URL = _get_stop_api_url()
except ImportError:
    DEFAULT_STOP_API_URL = os.environ.get('HEVOLVE_STOP_API_URL', '')

# Setting global variables to track LLM Control Status
llm_control_active = False
last_activity_time = 0
ACTIVITY_TIMEOUT = 15.0 # Seconds before considering control inactive

parser = argparse.ArgumentParser()
parser.add_argument("--log_file", help="log file path", type=str,
                    default=DEFAULT_LOG_FILE)
parser.add_argument("--port", help="port", type=int, default=5000)
parser.add_argument("--device_id_file", help="device ID file path", type=str,
                    default=DEFAULT_DEVICE_ID_FILE)
parser.add_argument("--stop_api_url", help="URL for stop API endpoint", type=str,
                    default=DEFAULT_STOP_API_URL)
args, _unknown = parser.parse_known_args()

# Ensure log directory exists
log_dir = os.path.dirname(args.log_file)
if not os.path.exists(log_dir):
    try:
        os.makedirs(log_dir, exist_ok=True)
    except Exception as e:
        # If there's an error creating the log directory, fall back to temporary directory
        temp_log_dir = os.path.join(tempfile.gettempdir(), 'Nunba')
        os.makedirs(temp_log_dir, exist_ok=True)
        args.log_file = os.path.join(temp_log_dir, 'server.log')
        print(f"Failed to create log directory {log_dir}: {str(e)}. Using {args.log_file} instead.")

# Ensure device_id directory exists
device_id_dir = os.path.dirname(args.device_id_file)
if not os.path.exists(device_id_dir):
    try:
        os.makedirs(device_id_dir, exist_ok=True)
    except Exception as e:
        # If there's an error creating the device ID directory, fall back to app directory
        args.device_id_file = os.path.join(os.path.dirname(__file__), 'device_id.json')
        print(f"Failed to create device ID directory {device_id_dir}: {str(e)}. Using {args.device_id_file} instead.")

# Configure logging
# When imported by app.py (frozen/GUI mode), the root logger already has
# a gui_app.log FileHandler. We only add server.log when:
# (a) running standalone (python main.py), or
# (b) root has no file handlers yet (first setup).
# This prevents duplicate handlers and the gui_app.log death bug.
_log_format = '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
_root_logger = logging.getLogger()
_root_logger.setLevel(logging.INFO)

# Check if root already has a FileHandler (set up by app.py)
_has_file_handler = any(
    isinstance(h, logging.FileHandler) for h in _root_logger.handlers
)

if not _has_file_handler:
    # Standalone mode — no app.py, so set up server.log ourselves.
    # 25MB × 5 = 125MB cap (was unbounded → 344MB witnessed 2026-04-21).
    from logging.handlers import RotatingFileHandler as _RFH_srv
    try:
        _server_fh = _RFH_srv(args.log_file, mode='a', encoding='utf-8',
                              maxBytes=25 * 1024 * 1024, backupCount=5)
        _server_fh.setLevel(logging.INFO)
        _server_fh.setFormatter(logging.Formatter(_log_format))
        _root_logger.addHandler(_server_fh)
    except Exception:
        temp_log_file = os.path.join(tempfile.gettempdir(), 'Nunba', 'server.log')
        os.makedirs(os.path.dirname(temp_log_file), exist_ok=True)
        _server_fh = _RFH_srv(temp_log_file, mode='a', encoding='utf-8',
                              maxBytes=25 * 1024 * 1024, backupCount=5)
        _server_fh.setLevel(logging.INFO)
        _server_fh.setFormatter(logging.Formatter(_log_format))
        _root_logger.addHandler(_server_fh)

    # Console handler only in standalone mode
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(logging.Formatter(_log_format))
    _root_logger.addHandler(console_handler)
else:
    # Imported by app.py — DON'T add new handlers.
    # app.py's gui_app.log FileHandler is the primary log destination.
    # Just add server.log as a SECONDARY destination (not replacing gui_app.log).
    try:
        from logging.handlers import RotatingFileHandler as _RFH_srv
        _server_fh = _RFH_srv(args.log_file, mode='a', encoding='utf-8',
                              maxBytes=25 * 1024 * 1024, backupCount=5)
        _server_fh.setLevel(logging.INFO)
        _server_fh.setFormatter(logging.Formatter(_log_format))
        _root_logger.addHandler(_server_fh)
    except Exception:
        pass  # gui_app.log is sufficient

logger = logging.getLogger('werkzeug')
logger.setLevel(logging.INFO)

# Create a dedicated langchain.log file handler.
# ONLY in standalone mode — when imported by app.py, hart_intelligence
# creates its own RotatingFileHandler. Two handlers on the same rotating
# file causes PermissionError on Windows (file lock during rotation).
_langchain_fh = None
if not _has_file_handler:
    try:
        from logging.handlers import RotatingFileHandler as _RFH
        _langchain_log_path = os.path.join(DEFAULT_LOG_DIR, 'langchain.log')
        _langchain_fh = _RFH(_langchain_log_path, maxBytes=5_000_000, backupCount=2)
        _langchain_fh.setLevel(logging.INFO)
        _langchain_fh.setFormatter(logging.Formatter(_log_format))
    except Exception:
        pass

# Ensure third-party library loggers (langchain, HevolveAI) propagate to root's
# file handlers so their output appears in Documents/Nunba/logs/server.log.
# Also attach the dedicated langchain.log handler to each library logger.
for _lib_name in ('langchain', 'langchain_core', 'langchain_community',
                   'hevolveai', 'embodied_ai', 'embodied_ai.context',
                   'embodied_ai.learning', 'routes.hartos_backend_adapter',
                   'hart_intelligence', 'LangChainWatchdog'):
    _lib_logger = logging.getLogger(_lib_name)
    _lib_logger.setLevel(logging.INFO)
    _lib_logger.propagate = True  # ensure propagation to root (→ server.log)
    if _langchain_fh:
        _lib_logger.addHandler(_langchain_fh)  # also write to langchain.log

logging.info(f"Starting Nunba Server on port {args.port}")
logging.info(f"Using log file: {args.log_file}")
logging.info(f"Using device ID file: {args.device_id_file}")
logging.info(f"Using Stop API URL: {args.stop_api_url}")

def initialize_indicator_window():
    # On macOS desktop.indicator_window.initialize_indicator itself builds
    # nothing: Tk must run on the main thread there.
    try:
        # Start in a separate thread to avoid blocking Flask startup
        def init_indicator_thread():
            if not initialize_indicator():
                logging.info("LLM Control indicator not built")
                return
            toggle_indicator(False)
            logging.info("LLM Control indicator initialized and hidden")
        threading.Thread(target=init_indicator_thread, daemon=True).start()
    except Exception as e:
        logger.error(f"Error initializing indicator: {str(e)}")

app = Flask(__name__, static_folder=None)

# HARTOS's API gate before the app serves anything.  The desktop's socket is
# 0.0.0.0, and app.py's dispatcher hands this app to another machine only once
# the gate is confirmed on it.  If HARTOS cannot be imported yet, bootstrap
# installs it later (security.middleware.install_api_gate).
try:
    from security.middleware import install_api_gate
    install_api_gate(app)
except Exception as _gate_err:
    logging.warning(f"API gate not installed at app creation ({_gate_err}); "
                    f"HARTOS bootstrap installs it")

# Bootstrap HARTOS subsystems in background — none of these are needed
# for serving the React SPA or handling the first chat message.
def _deferred_platform_init():
    """Bootstrap EventBus + Crossbar subscribers in background."""
    # WAMP transport target depends on the node's mode (canonical getter
    # LlamaConfig.get_llm_mode).  A LOCAL-only node stays on its own embedded
    # router and never dials out; an auto/hive node joins CENTRAL's relay so
    # the hive can fan pub/sub across nodes.
    #
    # This block used to hard-point CBURL at localhost "instead of the
    # unreachable cloud router", but central's router has answered on 8088 for
    # months (core.wamp_url canonicalised the endpoint).  Because this runs
    # BEFORE bootstrap_platform, a preset CBURL short-circuited bootstrap's
    # resolve_router_url() branch, so the canonical central URL was never used
    # and every desktop node was islanded on its own router.  Gate it on mode.
    _wamp_port = os.environ.get('NUNBA_WAMP_PORT', '8088')
    _flask_port = os.environ.get('NUNBA_PORT', '5000')
    _local_router = f'ws://localhost:{_wamp_port}/ws'
    _local_publish = f'http://localhost:{_flask_port}/publish'

    # Read the CANONICAL inference preference, not the legacy llm_mode. The
    # user's Local/Hybrid/Hive choice lives in intelligence_preference; llm_mode
    # (default 'local', only the setup wizard writes it) is NOT what the toggle
    # sets, so gating on it kept a Hybrid/Hive node off the relay. joins_hive_relay
    # resolves intelligence_preference (migrating a deliberate legacy llm_mode
    # grant) and is False only for an explicit local-only choice.
    _local_only = True
    try:
        from llama.llama_config import LlamaConfig
        _local_only = not LlamaConfig().joins_hive_relay()
    except Exception:
        # Config unreadable at boot: stay on the safe, private local router.
        _local_only = True

    if _local_only:
        # Private node: own embedded router + Flask publish bridge, no dial-out.
        if not os.environ.get('CBURL'):
            os.environ['CBURL'] = _local_router
        if not os.environ.get('WAMP_URL'):
            os.environ['WAMP_URL'] = _local_publish
    elif not os.environ.get('CBURL') and not os.environ.get('WAMP_URL'):
        # auto/hive: join CENTRAL's relay via the canonical resolver.  Leaving
        # CBURL unset lets core.platform.bootstrap call resolve_router_url() and
        # connect_wamp() dial central; resolve_publish_url() normalises the SAME
        # URL to central's /publish bridge.  Resolver failure falls back local
        # rather than leaving the bridge dark.  An operator-set CBURL/WAMP_URL
        # is always respected (this branch only runs when both are unset).
        try:
            from core.wamp_url import resolve_router_url
            os.environ['WAMP_URL'] = resolve_router_url()
        except Exception:
            os.environ['CBURL'] = _local_router
            os.environ['WAMP_URL'] = _local_publish

    try:
        from core.platform.bootstrap import bootstrap_platform
        bootstrap_platform()
        logging.info("Platform EventBus bootstrapped")
    except Exception as e:
        logging.warning(f"Platform bootstrap skipped: {e}")
    try:
        from core.peer_link.local_subscribers import bootstrap_local_subscribers
        bootstrap_local_subscribers()
        logging.info("Local Crossbar subscribers bootstrapped")
    except Exception as e:
        logging.warning(f"Local subscribers bootstrap skipped: {e}")

    # Subscribe to HARTOS caption server events (lazy start of the 0.8B VLM)
    try:
        from core.platform.registry import get_registry
        bus = get_registry().get('events')
        if bus:
            def _on_caption_requested(data):
                try:
                    from llama.llama_config import LlamaConfig
                    port = data.get('port', 8081)
                    LlamaConfig().start_caption_server(port=port)
                except Exception as e:
                    logging.warning(f"Caption server start failed: {e}")

            # No 'vlm_caption.stop' subscriber: HARTOS no longer emits it.  The
            # camera going off must not stop the shared caption server (it
            # serves page reads and reels too); only its catalog row's unload
            # stops it (models/orchestrator.py VLMLoader).  This handler
            # stopped nothing anyway: a fresh LlamaConfig() has no process.

            bus.on('vlm_caption.requested', lambda topic, data: _on_caption_requested(data))
            logging.info("Caption server event subscribers registered")
    except Exception as e:
        logging.debug(f"Caption server event subscription skipped: {e}")


    # Eager-start BOTH llama-server instances at boot so the first /chat
    # request doesn't cold-start either model.
    #
    # Why both, and why parallel:
    #   - The 0.8B (port 8081) is the low-latency vision CAPTION model, and
    #     the smallest model, so it is up early.  It is never the chat draft.
    #     Owner design (2026-11-29): a separate draft is 2B to half the main
    #     model and only at >= 10 GB VRAM; under that the main model is the
    #     draft.  Today nothing starts a separate draft: HARTOS
    #     core.port_registry.get_local_draft_url answers the main URL unless
    #     HEVOLVE_DRAFT_LLM_URL is set.
    #   - The main 4B (port 8080) services the full agentic path
    #     (LangChain + autogen tool calls). Lazy-starting it on first
    #     chat adds ~8-15s of cold-start on top of LangChain setup.
    #   - Each model has its OWN mmproj file — mmproj-Qwen3.5-0.8B-F16.gguf
    #     for the caption model and mmproj-Qwen3.5-4B-F16.gguf for the main.
    #     The installer.get_mmproj_path(preset) resolver inside
    #     start_server / start_caption_server handles the preset-specific
    #     download + path independently, so booting both in parallel
    #     does not race on a shared mmproj file.
    #   - We boot them on two separate background threads so the slower
    #     4B download+load doesn't hold up the faster 0.8B, and neither
    #     blocks the Flask app thread.
    #
    # Env var overrides; otherwise LlamaConfig.should_boot_draft() decides
    # (LlamaConfig._decide_draft_boot: CUDA and >= 1 GB free, and either
    # >= 10 GB total or 8–10 GB English with a Kokoro/Piper voice → also
    # pre-start the 0.8B caption server).  The gate is unchanged; only the
    # labels say what it starts.
    _draft_env = os.environ.get('HEVOLVE_DRAFT_FIRST', '').strip()
    # Accept BOTH env var names so pytest fixtures using either spelling
    # toggle eager-LLM-boot correctly.  Historically the flag migrated
    # from NUNBA_DISABLE_LLAMA_AUTOSTART to HEVOLVE_EAGER_LLM; tests/e2e
    # /conftest.py still sets the old name.  Either '0' disables eager
    # boot so pytest collection doesn't hang waiting for llama-server.
    _main_env = (
        os.environ.get('HEVOLVE_EAGER_LLM', '').strip()
        or ('0' if os.environ.get('NUNBA_DISABLE_LLAMA_AUTOSTART') == '1' else '')
    )

    if _draft_env:
        _boot_draft = _draft_env != '0'
    else:
        try:
            from llama.llama_config import LlamaConfig
            # refresh=True: this is THE boot decision — derive it fresh and
            # emit the drift-monitor line.  Everything after this (notably
            # /backend/health) reads the memoized value so a polled endpoint
            # can't re-decide under us.  See task #614.
            _boot_draft = LlamaConfig.should_boot_draft(refresh=True)
        except Exception:
            _boot_draft = True  # safe default if detection fails

    _boot_main = _main_env != '0' if _main_env else True
    if not _boot_main:
        # Said before this thread started, and no boot follows: closed here.
        _close_chat_model_boot(False)

    def _boot_caption_server():
        """Start the 0.8B caption server through the orchestrator: its catalog row
        (vlm-qwen08b) and that row's loader, so the row's fit check decides and the
        catalog knows the server is up.  Only when no orchestrator answers is the
        raw start used, as before."""
        port = int(os.environ.get('HEVOLVE_VLM_CAPTION_PORT', 8081))
        try:
            try:
                from integrations.service_tools.model_orchestrator import get_orchestrator
                orch = get_orchestrator()
            except Exception as e:
                logging.warning(f"Caption server (0.8B): no orchestrator ({e}); raw start")
                orch = None
            if orch is not None:
                entry = orch.load('vlm-qwen08b')
                ok = bool(entry is not None and entry.loaded)
            else:
                from llama.llama_config import LlamaConfig
                ok = LlamaConfig().start_caption_server(port=port)
            if ok:
                logging.info(f"Caption server (0.8B) pre-started at boot on port {port}")
            else:
                logging.warning(
                    "Caption server (0.8B) pre-start at boot did not start it (no "
                    "room, or it failed) — it is tried again on the vision "
                    "service's first request")
        except Exception as e:
            logging.warning(f"Caption server (0.8B) pre-start at boot failed: {e}")

    # The 0.8B is the vision caption model and the smallest model, up early (owner
    # 2026-11-29: "the smallest model we start early for even having any intelligence at
    # all").  Where the draft gate above says yes, it starts beside the main model, as
    # before.  Where it says no - its language and voice rules were for the 0.8B as a
    # speculative draft, which it no longer is - it starts right after the main model is up
    # (the main boot thread below), when the fit check sees the main model's real use and
    # so never squeezes it off the GPU.  HEVOLVE_DRAFT_FIRST=0 still turns it off.
    _caption_after_main = (not _boot_draft) and _draft_env != '0'
    if _boot_draft:
        threading.Thread(target=_boot_caption_server, daemon=True,
                         name='caption-server-boot').start()

    if _boot_main:
        def _boot_main_server():
            _served = False
            try:
                from llama.llama_config import LlamaConfig
                cfg = LlamaConfig()
                main_port = int(cfg.config.get('server_port', 8080))
                # Verify the port is ACTUALLY serving a llama.cpp model
                # by calling /v1/models. The previous check_server_running()
                # accepted any HTTP 200 on /health, which meant a stale
                # process or a non-llama service would cause the boot to
                # skip, leaving the main LLM down. This was the root cause
                # of the "Main LLM server already running — skipping" log
                # line at 01:26:08 on 2026-04-12 despite :8080 being dead.
                _already_running = False
                if cfg.check_server_running(main_port):
                    try:
                        import requests as _req
                        resp = _req.get(
                            f'http://127.0.0.1:{main_port}/v1/models',
                            timeout=2,
                        )
                        if resp.status_code == 200:
                            models = resp.json().get('data', [])
                            if any(m.get('id', '') for m in models):
                                model_id = models[0].get('id', 'unknown')
                                logging.info(
                                    f"Main LLM server verified on port "
                                    f"{main_port} (model={model_id}) — "
                                    f"skipping eager boot")
                                _already_running = True
                    except Exception:
                        pass
                if _already_running:
                    # The server is up: measured free VRAM already shows it.
                    _served = True
                    return
                ok = cfg.start_server()
                _served = bool(ok)
                if ok:
                    logging.info(
                        f"Main LLM server ready on port {main_port} "
                        f"(mmproj auto-loaded by start_server)")
                else:
                    logging.warning(
                        "Main LLM server failed to start at boot — "
                        "first /chat request will cold-start it")
            except Exception as e:
                logging.warning(f"Main LLM boot failed: {e}")
            finally:
                # Whatever happened above, what boot said is closed once.
                _close_chat_model_boot(_served)
                if _served and _caption_after_main:
                    threading.Thread(target=_boot_caption_server, daemon=True,
                                     name='caption-server-boot').start()

        threading.Thread(target=_boot_main_server, daemon=True,
                         name='main-llm-boot').start()
        # From here the boot thread closes it (its finally).
        _chat_model_boot['handed_over'] = True



def _say_chat_model_boot() -> bool:
    """Tell the VRAM manager a chat model start is coming, on this thread,
    before any boot thread exists: the voice warm-up and the face ask for
    GPU room seconds before the chat model's server is up (28 Nov 2026
    19:51 IST: a 3.8 GB voice took the room six seconds ahead of it).
    True when it was said, and then _close_chat_model_boot is owed once."""
    eager = (os.environ.get('HEVOLVE_EAGER_LLM', '').strip()
             or ('0' if os.environ.get('NUNBA_DISABLE_LLAMA_AUTOSTART') == '1'
                 else ''))
    if eager == '0':
        return False
    try:
        from llama.llama_config import LlamaConfig
        cfg = LlamaConfig()
        said = cfg.say_where_the_chat_model_goes()
        if said:
            # The close uses the config that said it, and the mode it said: it
            # never has to build one, so a build that fails later cannot lose
            # the close.
            _chat_model_boot['config'] = cfg
            _chat_model_boot['mode'] = said
        return bool(said)
    except Exception:
        logging.warning("chat model placement not said at boot: no GPU room "
                        "is held for it until its own start says so",
                        exc_info=True)
        return False


def _close_chat_model_boot(served: bool) -> None:
    """Close what _say_chat_model_boot said, once: the first caller closes
    it, every later call does nothing."""
    with _chat_model_boot_lock:
        owed, _chat_model_boot['owed'] = _chat_model_boot['owed'], False
    if not owed:
        return
    try:
        _chat_model_boot['config']._chat_model_start_ended(served, _chat_model_boot['mode'])
    except Exception:
        logging.warning("chat model boot hold not closed by its config; "
                        "telling the manager directly", exc_info=True)
        # The count of starts under way must come back down whatever failed
        # above, or the room stays held for the session (rv_stt3 on
        # 888b61c0).  Told as not started: nothing is known of where it
        # landed, and measured free VRAM shows a model that did load.
        try:
            from integrations.service_tools.vram_manager import vram_manager
            vram_manager.llm_start_ended(False, mode=_chat_model_boot['mode'])
        except Exception:
            logging.warning("chat model boot hold not closed", exc_info=True)


def _platform_init_then_close_boot():
    """_deferred_platform_init, and if it ends without having handed the
    boot say to the chat model's boot thread (it raised first, or does not
    boot one), the say is closed here: no hold outlives its start."""
    try:
        _deferred_platform_init()
    finally:
        if not _chat_model_boot['handed_over']:
            _close_chat_model_boot(False)


_chat_model_boot_lock = threading.Lock()
_chat_model_boot = {'owed': False, 'handed_over': False, 'config': None, 'mode': None}
_chat_model_boot['owed'] = _say_chat_model_boot()

try:
    threading.Thread(target=_platform_init_then_close_boot, daemon=True,
                     name='platform-init').start()
except Exception:
    _close_chat_model_boot(False)
    raise

# CORS is handled manually via the after_request handler and handle_preflight
# below. This avoids duplicate/conflicting headers from flask-cors CORS() init.

# =============================================================================
# Security: API Token Authentication for sensitive endpoints
# =============================================================================
# Auth decorators — single source of truth in routes/auth.py
from routes.auth import (  # noqa: E402
    _is_local_request,
    require_local_or_token,
    require_local_or_token_csrf_safe,
    require_local_token_or_device,
    require_this_machines_page,
)

# Register Nunba AI health endpoints
try:
    from llama.llama_config import LlamaConfig
    from llama.llama_health_endpoint import add_health_routes

    # Initialize LlamaConfig for health endpoints
    try:
        llama_config = LlamaConfig()
        add_health_routes(app, llama_config)
        logging.info("Nunba AI health endpoints registered")
    except Exception as e:
        # If config fails, register without config (basic health only)
        add_health_routes(app, None)
        logging.warning(f"Nunba AI health endpoints registered without config: {e}")
except ImportError:
    logging.info("Llama health endpoints not available (modules not found)")
except Exception as e:
    logging.error(f"Failed to register AI health endpoints: {e}")

# Auto-bootstrap is triggered by:
# 1. Frontend Agent.js on mount (POST /api/ai/bootstrap) — for returning users
# 2. Welcome bridge after HART onboarding — for new users
# NOT at import time — that blocks Waitress threads and causes OOM/starvation.

# Request logging for debugging static file issues
@app.before_request
def log_request():
    # Log all image/static requests for debugging
    path = request.path
    if path.startswith('/static/') or path.endswith(('.png', '.gif', '.svg', '.jpg', '.jpeg')):
        logging.debug(f"Static request: {request.method} {path}")

# ── CORS origin check (single source of truth) ─────────────────────────
_ALLOWED_ORIGINS = {
    'https://hevolve.ai',
    'https://www.hevolve.ai',
    'https://hertzai.com',
    'https://www.hertzai.com',
    'https://hevolve.hertzai.com',
    'https://www.hevolve.hertzai.com',
}


def _is_allowed_origin(origin):
    if origin in _ALLOWED_ORIGINS:
        return True
    if origin.startswith('http://localhost:') or origin == 'http://localhost':
        return True
    if origin.startswith('http://127.0.0.1:') or origin == 'http://127.0.0.1':
        return True
    return False


# Additional CORS headers for all routes
@app.after_request
def after_request(response):
    # Log response status for static files
    path = request.path
    if path.startswith('/static/') or path.endswith(('.png', '.gif', '.svg', '.jpg', '.jpeg')):
        logging.debug(f"Static response: {path} -> {response.status_code}")

    origin = request.headers.get('Origin')

    if origin and _is_allowed_origin(origin):
        response.headers['Access-Control-Allow-Origin'] = origin
        response.headers['Access-Control-Allow-Credentials'] = 'true'
    # If origin doesn't match, don't set Access-Control-Allow-Origin at all
    # The header differs by page, so a copy a browser kept for one page is
    # not the answer for another.
    response.vary.add('Origin')

    response.headers['Access-Control-Allow-Methods'] = 'GET, POST, PUT, DELETE, OPTIONS'
    response.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization, X-Requested-With'
    response.headers['Access-Control-Max-Age'] = '3600'

    # Chrome Private Network Access — only honor when the origin already
    # passed _is_allowed_origin (so any third-party page can't escalate
    # itself by asking for PNA).
    if (origin and _is_allowed_origin(origin)
            and request.headers.get('Access-Control-Request-Private-Network') == 'true'):
        response.headers['Access-Control-Allow-Private-Network'] = 'true'

    # Security headers — no external scripts; framed by ONE ancestor only,
    # the page's own origin.  Under HART OS the shell (hart-liquid-ui on
    # :6800) frames Nunba's routes (the pinned assistant bubble, agents,
    # recipes, communities) through its same-origin proxy over
    # unix:/run/hart/nunba.sock, so to the browser Nunba IS the shell's
    # origin.  DENY made every one of those panels paint blank with no
    # error anywhere (HART OS generation 18, 2026-10-11: the iframe loaded
    # the bundle, the browser refused to render it).  The standalone
    # desktop app is its own origin and is unaffected; every other site is
    # refused exactly as before.
    response.headers['X-Frame-Options'] = 'SAMEORIGIN'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    # Content-Security-Policy — desktop app talks to:
    # - own Flask origin ('self')
    # - localhost llama-server (:8080/:8082), VisionService (:5460),
    #   crossbar (:8088)
    # - hertzai.com cloud subdomains for OTP/auth/SMS: azurekong (login,
    #   OTP verify), mailer (teacher/admin auth, registration, content),
    #   sms (OTP delivery).  These are bundled-mode reality — without
    #   them CSP blocks the `Get OTP` fetch before it leaves the browser
    #   and users on registered accounts get told to "sign up" (live
    #   incident 2026-05-11, frontend console:
    #   "Refused to connect because it violates the document's Content
    #    Security Policy. https://azurekong.hertzai.com/data/login").
    # `unsafe-inline` is required because CRA's runtime and MUI emotion
    # inject inline styles; migrating to nonce/hash CSP is a separate,
    # larger task.  blob: covers generated audio URLs used for synthesized
    # TTS playback.
    #
    # Live console audit (2026-06-11) caught the CSP blocking real features:
    #   - media-src 'self' only -> idle filler videos served from
    #     azurekong.hertzai.com (.mp4) were blocked, so cloud-agent idle
    #     videos never rendered.  Allow media from the hertzai/hevolve CDNs
    #     (same trust boundary already granted to connect-src).
    #   - connect-src listed only `localhost`, but the streaming-STT
    #     WebSocket binds 127.0.0.1 (ws://127.0.0.1:8005) — CSP treats
    #     `localhost` and `127.0.0.1` as DIFFERENT origins, so the mic
    #     stream was blocked.  Add the 127.0.0.1 loopback variants.
    #   - style-src/font-src had no Google Fonts entry, so the Figtree
    #     webfont (fonts.googleapis.com css + fonts.gstatic.com files) was
    #     blocked.  Allow both font origins.
    #   - script-src/connect-src had no analytics entry, so gtag.js
    #     (the app's own GA property) failed to load.  Allow Google's
    #     analytics/tag origins.
    response.headers['Content-Security-Policy'] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' 'unsafe-eval' "
        "https://www.googletagmanager.com https://www.google-analytics.com "
        "https://ssl.google-analytics.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' data: https://fonts.gstatic.com; "
        "img-src 'self' data: blob: https:; "
        "media-src 'self' blob: data: https://*.hertzai.com https://*.hevolve.ai; "
        "connect-src 'self' "
        "http://localhost:* ws://localhost:* wss://localhost:* "
        "http://127.0.0.1:* ws://127.0.0.1:* wss://127.0.0.1:* "
        "https://*.hertzai.com wss://*.hertzai.com "
        "https://hevolve.ai https://*.hevolve.ai wss://*.hevolve.ai "
        "https://mcgroce.com https://*.mcgroce.com wss://*.mcgroce.com "
        "https://www.google-analytics.com https://www.googletagmanager.com; "
        # frame-src was ABSENT, so the YouTube hero embed in
        # landing-page/src/pages/newHomeforDemo.js:106 fell back to
        # `default-src 'self'` and was blocked outright — the logged-out
        # landing page rendered that section as an empty min-h-screen box
        # (a full viewport of black) instead of the video.  Scoped to the
        # two YouTube embed origins only.  frame-ancestors 'self' below
        # mirrors X-Frame-Options SAMEORIGIN above (this directive wins
        # when both are present): only the page's own origin may embed
        # US, which is how the HART OS shell shows Nunba in its panels.
        "frame-src https://www.youtube.com https://www.youtube-nocookie.com; "
        "frame-ancestors 'self'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )

    return response

# Add CORS preflight handler for all routes
@app.before_request
def handle_preflight():
    if request.method == "OPTIONS":
        response = jsonify({"status": "ok"})
        origin = request.headers.get('Origin')

        if origin and _is_allowed_origin(origin):
            response.headers['Access-Control-Allow-Origin'] = origin
            response.headers['Access-Control-Allow-Credentials'] = 'true'
        # If origin doesn't match, don't set Access-Control-Allow-Origin at all

        response.headers['Access-Control-Allow-Methods'] = 'GET, POST, PUT, DELETE, OPTIONS'
        response.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization, X-Requested-With'
        response.headers['Access-Control-Max-Age'] = '3600'

        # PNA preflight — same gating as the response handler.
        if (origin and _is_allowed_origin(origin)
                and request.headers.get('Access-Control-Request-Private-Network') == 'true'):
            response.headers['Access-Control-Allow-Private-Network'] = 'true'

        return response

computer_control_lock = threading.Lock()

# Function to get a deterministic device ID based on hardware identifiers.
# The same physical device always produces the same hash.
def _get_machine_fingerprint():
    """Build a stable fingerprint from hardware identifiers."""
    parts = [str(uuid.getnode())]  # MAC address (integer)

    if sys.platform == 'win32':
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r'SOFTWARE\Microsoft\Cryptography'
            ) as key:
                guid, _ = winreg.QueryValueEx(key, 'MachineGuid')
                parts.append(guid)
        except Exception:
            pass
    elif sys.platform == 'darwin':
        try:
            from desktop.platform_utils import get_subprocess_flags
            result = subprocess.run(
                ['ioreg', '-rd1', '-c', 'IOPlatformExpertDevice'],
                capture_output=True, text=True, timeout=5
            , **get_subprocess_flags())
            for line in result.stdout.splitlines():
                if 'IOPlatformSerialNumber' in line:
                    serial = line.split('"')[-2]
                    parts.append(serial)
                    break
        except Exception:
            pass

    parts.append(platform.node())
    return '|'.join(parts)


def get_device_id():
    """Get a deterministic device ID (SHA-256 hash of hardware fingerprint).

    Always returns the same ID for the same physical device.
    Cached to device_id.json for fast lookup.
    """
    device_id = hashlib.sha256(_get_machine_fingerprint().encode()).hexdigest()

    # Read cached value — if it matches, nothing to do
    if os.path.exists(args.device_id_file):
        try:
            with open(args.device_id_file) as f:
                data = json.load(f)
                cached = data.get('device_id')
                if cached == device_id:
                    return device_id
                # Hardware hash changed (e.g. NIC swap) or was random UUID — update
                logging.info(f"Device ID updated (was {cached[:12]}...)")
        except Exception as e:
            logging.error(f"Error reading device ID file: {str(e)}")

    # Write / update cache
    try:
        os.makedirs(os.path.dirname(args.device_id_file), exist_ok=True)
        with open(args.device_id_file, 'w') as f:
            json.dump({'device_id': device_id}, f)
        logging.info(f"Device ID: {device_id[:12]}...")
    except Exception as e:
        logging.error(f"Error saving device ID: {str(e)}")

    return device_id


def call_stop_api():
    """
    Call the handle_stop_request API endpoint using HTTP
    """
    try:
        logger.info("Initiating stop request via API")

        # Stop every screen-driving loop on this machine, whoever it runs as:
        # each VLM loop registers under its agent's creator, so a stop for the
        # desktop owner alone left another creator's loop driving the mouse
        # (live 2026-09-14, agent 88659566083).  HARTOS's vlm_stop accepts
        # scope=node only from this machine.  user_id stays for a bundled
        # HARTOS that predates the scope: it stops the owner's loops, and
        # answers a body with no user_id with 400 (gui_app.log 2026-09-14
        # 17:14, 17:15).
        stop_payload = {'scope': 'node'}
        try:
            from desktop.guest_identity import get_desktop_owner_id
            owner = get_desktop_owner_id()
            if owner:
                stop_payload['user_id'] = owner
        except Exception as e:
            logger.error(f"Error reading the desktop owner for the stop: {e}")

        # Skip the cloud-trainer notification when the URL isn't
        # configured.  Local installs have no cloud trainer to stop,
        # so an empty stop_api_url is the documented "no-op" path
        # (see core.config_cache.get_stop_api_url docstring).
        if not args.stop_api_url:
            logger.info(
                "stop API not configured (HEVOLVE_STOP_API_URL unset) — "
                "skipping cloud-trainer stop notification (no-op for "
                "local installs)"
            )
            return True

        # Make the API Call
        logger.info(f"Calling the stop API at {args.stop_api_url} with payload: {stop_payload}")

        response = requests.post(
            args.stop_api_url,
            json=stop_payload,
            headers={"Content-Type": "application/json"},
            timeout=10.0
        )

        # Log Response
        if response.status_code == 200:
            result = response.json()
            logger.info(f"Stop request result: {result}")

            # The vocabulary here is the STOP HANDLER's, not the retired
            # cloud /stop endpoint's.  hart_intelligence_entry.vlm_stop
            # documents and returns {"status": "stopped"|"no_active_session"};
            # neither was accepted, so this branch was false on every
            # successful stop and indicator_window's "✓ Stopped" (:626) was
            # unreachable -- the user was told the Stop failed while the VLM
            # session had in fact been stopped.  Both values satisfy the
            # postcondition the button promises (no VLM session is running),
            # and call_stop_api returns a bool, so both are True.
            # 'success'/'warning' stay for the non-bundled path, where
            # get_stop_api_url still resolves to the cloud endpoint.
            if isinstance(result, dict) and result.get('status') in (
                    'stopped', 'no_active_session', 'success', 'warning'):
                logger.info("Stop request successfully send and acknowledged")
                return True
            else:
                logger.warning(f"Stop request returned unexpected result: {result}")
                return False
        else:
            logger.error(f'Stop request failed with status code: {response.status_code}')
            logger.error(f'Response: {response.text}')
            return False
    except Exception as e:
        logger.error(f"Error calling stop API: {str(e)}")
        logger.error(traceback.format_exc())
        return False

# Get or generate device ID at startup
DEVICE_ID = get_device_id()
logging.info(f"Device ID: {DEVICE_ID}")

# Bootstrap the hardware-derived stable guest_id BEFORE any request
# comes in so /api/guest-id and the /local index.html injection both
# see the same cached id.  The file lives under get_data_dir() so it
# survives uninstall/reinstall — WebView2 localStorage wipes don't
# reach it.  See desktop/guest_identity.py for the derivation
# contract and J201/J206/J207 for the behavioural guards.
try:
    from desktop.guest_identity import get_guest_id as _get_guest_id
    GUEST_ID = _get_guest_id()
    logging.info(f"Guest ID (hardware-derived): {GUEST_ID}")
    # The guest as consent owner when nobody is signed in (#698, owner
    # 2026-08-26) is decided once, in get_desktop_owner_id, which
    # _export_owner_identity exported at import.
except Exception as _gie:
    # Never crash Flask boot because of guest-id derivation — degrade
    # gracefully so the frontend's chain still works (it falls through
    # to 'guest' if window.__NUNBA_GUEST_ID__ is null).
    logging.warning(f"guest_id bootstrap failed: {_gie}")
    GUEST_ID = None

@app.route('/probe', methods=['GET'])
def probe_endpoint():
    return jsonify({"status": "Probe successful", "message": "Service is operational"}), 200


@app.route('/api/guest-id', methods=['GET'])
def api_guest_id():
    """Return the hardware-derived stable guest_id for the frontend.

    Contract (J207):
      * 200 + {"guest_id": "g_<16 hex>"} on success
      * 503 + {"error": "unavailable"} if derivation failed at boot
      * Two calls in the same process MUST return the same value
    The frontend reads this in its fallback chain so guest identity
    survives a WebView2 cache wipe (uninstall/reinstall cycle).
    """
    if not GUEST_ID:
        return jsonify({'error': 'unavailable'}), 503
    return jsonify({'guest_id': GUEST_ID}), 200


@app.route('/api/guest-id', methods=['DELETE'])
@require_local_or_token
def api_guest_id_delete():
    """Wipe local guest identity + per-bucket history.

    Admin-driven destructive action: surface only behind the
    "Clear all guest history now" button in admin/config/chat.
    Body: ``{"confirm": true}`` (belt-and-suspenders against
    accidental no-body DELETEs).

    What gets wiped:
      * ``guest_id.json`` under ~/Documents/Nunba/data/
      * The module cache in ``desktop.guest_identity`` so the next
        ``GET /api/guest-id`` re-derives a fresh id (same hardware
        means same id — so this is more "rotate the cached file"
        than "rotate the identity").
    What does NOT get wiped (intentionally):
      * SQLite ``conversation_history`` rows. The browser's local
        per-bucket history is the user-facing surface; the SQLite
        rows are agent-side memory and are governed by a separate
        admin path (``/api/admin/clear-conversations``, J162).

    Returns: ``{"deleted": true, "previous_guest_id": "g_..."}``
    """
    body = request.get_json(silent=True) or {}
    if not body.get('confirm'):
        return jsonify({
            'error': 'confirm_required',
            'message': 'Body must include {"confirm": true} to wipe guest identity.',
        }), 400

    prev = GUEST_ID
    try:
        from desktop.guest_identity import (
            get_guest_id_file_path,
        )
        from desktop.guest_identity import (
            reset_cache_for_tests as _reset_guest_cache,
        )
        gid_path = get_guest_id_file_path()
        if os.path.isfile(gid_path):
            os.remove(gid_path)
        _reset_guest_cache()
    except Exception as e:  # noqa: BLE001 — never 5xx the admin
        logging.warning("guest-id delete failed: %s", e)
        return jsonify({'error': 'delete_failed', 'message': str(e)}), 500
    return jsonify({'deleted': True, 'previous_guest_id': prev}), 200


def _chat_cfg_request_id() -> str | None:
    """Pull the per-request correlation id from Flask's request context.

    Nunba's React SPA sets ``X-Request-Id`` on admin calls; if
    missing, fall back to ``X-Nunba-Local-Token`` last-8 so logs
    still have *something* greppable.  Never raises.
    """
    try:
        rid = request.headers.get('X-Request-Id')
        if rid:
            return rid[:64]  # defensive cap
        tok = request.headers.get('X-Nunba-Local-Token') or ''
        return tok[-8:] if tok else None
    except Exception:  # noqa: BLE001 — outside request ctx
        return None


@app.route('/api/admin/config/chat', methods=['GET'])
def api_admin_chat_config_get():
    """Return the current admin-controlled chat-restore settings.

    Schema:
      ``restore_policy``   one of ("always","prompt","never","session")
      ``restore_scope``    one of ("all_agents","active_only","manual")
      ``cloud_sync_enabled`` bool — opt-in cross-device guest sync
                          (Track 3 wires the export/import endpoints;
                          the toggle is here so the UI is forward-
                          compatible).

    The frontend (NunbaChatProvider) fetches this on mount and uses
    it to gate the auto-restore + auto-scroll behaviour. See
    desktop/chat_settings.py for the canonical schema + writer.
    """
    # Task #335 J2: stamp request_id so chat-config polling (fires
    # every few seconds from the UI) is greppable per-request.
    from desktop.log_ctx import log_ctx
    _log = log_ctx(logging.getLogger('main.chat_settings'),
                   request_id=_chat_cfg_request_id())
    try:
        from desktop.chat_settings import get_chat_settings
        _log.debug("chat-config GET ok")
        return jsonify(get_chat_settings().to_dict()), 200
    except Exception as e:  # noqa: BLE001
        _log.warning("chat-config GET failed: %s", e)
        # Defensive default — frontend treats this as 'always' so the
        # user still gets restore behaviour even if the settings file
        # is unreachable.
        return jsonify({
            'restore_policy': 'always',
            'restore_scope': 'all_agents',
            'cloud_sync_enabled': False,
            'fallback': True,
        }), 200


@app.route('/api/admin/config/chat', methods=['PUT'])
@require_local_or_token
def api_admin_chat_config_put():
    """Update the admin-controlled chat-restore settings.

    Body: any subset of ``{restore_policy, restore_scope,
    cloud_sync_enabled}``. Unknown keys are ignored (forward
    compat for older clients), invalid enum values 400.

    Auth: ``@require_local_or_token``. The "Nunba binds to 127.0.0.1
    so loopback is implicitly trusted" reasoning is wrong — any web
    page the user's browser visits while Nunba runs can fetch this
    PUT and silently flip restore policy / scope / cloud sync
    (drive-by CSRF, no Origin check on simple JSON POST).  The
    decorator forces an X-Nunba-Local-Token header that the in-app
    React SPA carries via http://localhost:<flask_port>/local but
    third-party origins do not.
    """
    # Task #335 J2: reuse request_id for the admin PUT trace.
    from desktop.log_ctx import log_ctx
    _log = log_ctx(logging.getLogger('main.chat_settings'),
                   request_id=_chat_cfg_request_id())
    try:
        from desktop.chat_settings import update_chat_settings
        payload = request.get_json(silent=True) or {}
        new_settings = update_chat_settings(payload)
        _log.info("chat-config PUT applied keys=%s",
                  sorted(k for k in payload if isinstance(payload, dict)))
        return jsonify(new_settings.to_dict()), 200
    except ValueError as ve:
        _log.warning("chat-config PUT invalid: %s", ve)
        return jsonify({'error': 'invalid_payload', 'message': str(ve)}), 400
    except Exception as e:  # noqa: BLE001
        _log.error("chat-config PUT failed: %s", e)
        return jsonify({'error': 'update_failed', 'message': str(e)}), 500


# ─── Chat-Sync (Track C: cross-device restore, opt-in) ──────────────
# Requires: (a) signed-in JWT and (b) cloud_sync_enabled=true in the
# admin chat settings. Both gates MUST pass; a stray JWT alone isn't
# enough. See desktop/chat_sync.py for the persistence contract.

def _cloud_sync_refusal():
    """The 403/500 response when cloud sync is not on, else None."""
    try:
        from desktop.chat_settings import get_chat_settings
        if not get_chat_settings().cloud_sync_enabled:
            return (jsonify({
                'error': 'sync_disabled',
                'message': 'Enable cloud sync in admin settings first.',
            }), 403)
    except Exception as e:  # noqa: BLE001
        logging.warning("chat-sync cloud_sync_enabled probe failed: %s", e)
        # Fail-closed: if we can't confirm the toggle is on, don't sync
        return (jsonify({'error': 'sync_probe_failed'}), 500)
    return None


def _chat_sync_resolve_uid(require_sync: bool = True):
    """Return (uid, err_response_or_None).

    Extracts the user id from Bearer token, gates on
    cloud_sync_enabled, and uniformly returns a 401/403 tuple on
    failure. Call sites only need to check the error slot:

        uid, err = _chat_sync_resolve_uid()
        if err: return err

    ``require_sync=False`` skips only the cloud-sync switch (Gate 1), for a
    route that decides it later (the file push: a file for her open ask is
    stored on this node for her own agent, not synced between devices).  The
    Bearer check always runs.
    """
    # Gate 1: cloud_sync_enabled
    if require_sync:
        refused = _cloud_sync_refusal()
        if refused:
            return None, refused

    # Gate 2: token → user_id, through HARTOS's resolver (a cloud login's
    # opaque token is the user's api_token; a JWT-only decode 401'd it).
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        return None, (jsonify({'error': 'unauthorized'}), 401)
    token = auth[7:].strip()
    try:
        from integrations.social.auth import user_id_for_token
        uid = user_id_for_token(token)
    except Exception:
        return None, (jsonify({'error': 'unauthorized'}), 401)
    if not uid:
        return None, (jsonify({'error': 'unauthorized'}), 401)
    return str(uid), None


@app.route('/api/chat-sync/push', methods=['POST'])
def api_chat_sync_push():
    """Merge the caller's chat-bucket into the server-side store.

    Body: ``{"buckets": {agent_key: {"messages":[...],
    "updated_at": ms_epoch}}, "updated_at": ms_epoch}``.

    Returns the merged blob so the client can update its local
    ``updated_at`` after the round-trip.
    """
    uid, err = _chat_sync_resolve_uid()
    if err:
        return err
    try:
        from desktop.chat_sync import push as _push
        body = request.get_json(silent=True) or {}
        merged = _push(uid, body)
        return jsonify(merged), 200
    except ValueError as ve:
        return jsonify({'error': 'invalid_payload', 'message': str(ve)}), 400
    except Exception as e:  # noqa: BLE001
        logging.error("chat-sync push failed for %s: %s", uid, e)
        return jsonify({'error': 'push_failed'}), 500


@app.route('/api/chat-sync/pull', methods=['GET'])
def api_chat_sync_pull():
    """Return the stored chat-bucket for the authenticated user.

    Shape: same as push-merge output. An empty dict (``{"buckets":
    {}, "updated_at": 0}``) is returned when the user has never
    pushed — the frontend should treat that as "no cloud copy".
    """
    uid, err = _chat_sync_resolve_uid()
    if err:
        return err
    try:
        from desktop.chat_sync import pull as _pull
        return jsonify(_pull(uid)), 200
    except Exception as e:  # noqa: BLE001
        logging.error("chat-sync pull failed for %s: %s", uid, e)
        return jsonify({'error': 'pull_failed'}), 500


@app.route('/api/chat-sync/forget', methods=['DELETE'])
def api_chat_sync_forget():
    """Delete the server-side chat-bucket for the authenticated
    user. Intended for 'Forget me on all devices' flows.

    Belt-and-suspenders: requires ``{"confirm": true}`` just like
    DELETE /api/guest-id does.
    """
    uid, err = _chat_sync_resolve_uid()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    if not body.get('confirm'):
        return jsonify({
            'error': 'confirm_required',
            'message': 'Body must include {"confirm": true}.',
        }), 400
    try:
        from desktop.chat_sync import forget as _forget
        deleted = _forget(uid)
        return jsonify({'deleted': bool(deleted)}), 200
    except Exception as e:  # noqa: BLE001
        logging.error("chat-sync forget failed for %s: %s", uid, e)
        return jsonify({'error': 'forget_failed'}), 500


# ─── Chat-Sync cursor-pull (U4: canonical ChatMessage replay) ───────
# DEPRECATED 2026-05-16 — use the canonical /api/social/sync (served
# by integrations.social.sync_api).  This route stays for backwards
# compat with the desktop + web callers that already use it; both
# delegate to the SAME chat_messages.pull_since() function, so there's
# no behavior drift, only an HTTP route divergence.  New clients
# (Android HartChatSyncManager, iOS) call /api/social/sync directly
# and get the multi-kind delta response shape (messages +
# conversations + friendships + …).  This route remains messages-only
# for the legacy {messages, next_cursor: int} contract.
#
# Migration sequencing:
#   1. Add Deprecation header here (done) so callers/tests detect.
#   2. Web + desktop UI switch to /api/social/sync at their own pace.
#   3. Once no caller hits /api/chat-sync/pull-since in production
#      telemetry for 30 days, remove this route.
#
# Unlike /api/chat-sync/pull (bucket blob), this endpoint returns the
# HARTOS ConversationEntry rows that landed via the chat hot path
# (hart_intelligence_entry._chat_reply → chat_messages.persist).  A
# fresh device that just signed in pulls ?since=0 to rebuild history;
# a subscribed device uses chat.new WAMP instead and never calls this
# at all.  Returns 501 if HARTOS is absent.
@app.route('/api/chat-sync/pull-since', methods=['GET'])
def api_chat_sync_pull_since():
    """DEPRECATED — prefer GET /api/social/sync.

    Cursor-pull of ConversationEntry rows for the authenticated user.
    Thin wrapper over chat_messages.pull_since(), shared with the
    canonical /api/social/sync route which returns the same rows in a
    multi-kind delta envelope.  Kept for legacy callers.

    Query params:
      since — integer cursor; returns rows with id > since (default 0)
      limit — cap, bounded by CHAT_CURSOR_PULL_MAX_ROWS (default 500)
      channel_type — filter to 'chat' / 'web' / etc. (optional)
      agent_id — filter to one agent (optional)

    Response:
      {'messages': [...], 'next_cursor': <int>}
      next_cursor = max(id) across returned rows, or the input since
      when nothing new was found.

    Response headers:
      Deprecation: true
      Link: </api/social/sync>; rel="successor-version"
    """
    uid, err = _chat_sync_resolve_uid()
    if err:
        return err
    try:
        from integrations.social import chat_messages as _cm
    except ImportError:
        return jsonify({
            'error': 'hartos_missing',
            'message': 'HARTOS chat_messages unavailable (pip not installed).',
        }), 501
    try:
        since_raw = request.args.get('since', '0')
        since = int(since_raw) if since_raw.isdigit() else 0
    except (TypeError, ValueError):
        since = 0
    try:
        limit_raw = request.args.get('limit')
        limit = int(limit_raw) if limit_raw and limit_raw.isdigit() else None
    except (TypeError, ValueError):
        limit = None
    channel_type = request.args.get('channel_type') or None
    agent_id = request.args.get('agent_id') or None
    try:
        msgs = _cm.pull_since(
            uid, since,
            limit=limit,
            channel_type=channel_type,
            agent_id=agent_id,
        )
    except Exception as e:  # noqa: BLE001
        logging.error("chat-sync pull-since failed for %s: %s", uid, e)
        return jsonify({'error': 'pull_failed'}), 500
    next_cursor = since
    for m in msgs:
        try:
            next_cursor = max(next_cursor, int(m.get('id') or 0))
        except (TypeError, ValueError):
            continue
    resp = jsonify({'messages': msgs, 'next_cursor': next_cursor})
    # RFC 8594-style deprecation signal so callers + monitoring can
    # discover the route is going away.  Successor link points at the
    # canonical multi-kind sync endpoint.
    resp.headers['Deprecation'] = 'true'
    resp.headers['Link'] = '</api/social/sync>; rel="successor-version"'
    return resp, 200


# ─── File-Sync (U9: WhatsApp-style cross-device attachments) ────────
# One upload service (owner ruling A10a, 2026-10-14): these four routes go
# through desktop.file_sync to HARTOS's core.user_file_store (purpose
# 'chat_attachment') and keep no storage of their own.

#: The HTTP status of each refusal the store gives a push (else 400).
#: not_found: a delete took the file before the push read its record.
_FILE_REFUSAL_STATUS = {'too_large': 413, 'quota': 413, 'no_space': 507, 'busy': 503,
                        'not_found': 409}


@app.route('/api/chat-sync/files/push', methods=['POST'])
def api_chat_sync_files_push():
    """Upload a binary for cross-device replication.

    multipart/form-data with a single file field 'file', and optionally a
    field 'ask_id': her OPEN file_request (HARTOS person_ask) that the file
    answers.  The purpose comes from that ask, never from the page.
    Response: {file_id, sha256, size, name, mime, purpose, created_at}
    (purpose 'chat_attachment' without an ask, for the client to echo in its
    /chat row); a refusal is {'error': <the store's reason>, 'message'}: 400
    bad_offer/bad_name/bad_mime, 409 no_open_ask (answered, gone or not
    hers), 413 too_large/quota, 507 no_space, 503 busy, 409 not_found
    (deleted while it was being stored).
    """
    # Who she is comes first, from the Bearer, before the body is read.
    uid, err = _chat_sync_resolve_uid(require_sync=False)
    if err:
        return err
    try:
        from desktop.file_sync import PURPOSE, FileRefused
        from desktop.file_sync import store as _store
    except ImportError:
        return jsonify({'error': 'file_sync_unavailable'}), 501
    ask_id = request.form.get('ask_id')
    if ask_id:
        # A file for her open ask is stored here for her own agent, under the
        # purpose the ask names, so the cloud-sync switch does not decide it.
        try:
            from integrations.agent_engine.person_ask import open_file_request
            asked = open_file_request(ask_id, uid)
        except ImportError:
            asked = None
        if not asked:
            return jsonify({'error': 'no_open_ask',
                            'message': 'that request is answered, gone or not yours'}), 409
        purpose = asked['purpose']
    else:
        # A chat attachment is synced between her devices: the switch decides.
        refused = _cloud_sync_refusal()
        if refused:
            return refused
        purpose = PURPOSE
    up = request.files.get('file')
    if up is None:
        return jsonify({'error': 'missing_file'}), 400
    try:
        meta = _store(
            uid,
            up.stream,
            name=up.filename or 'file',
            mime=up.mimetype or 'application/octet-stream',
            purpose=purpose,
        )
        return jsonify(meta), 200
    except FileRefused as refused:
        return (jsonify({'error': refused.reason, 'message': str(refused)}),
                _FILE_REFUSAL_STATUS.get(refused.reason, 400))
    except Exception as e:  # noqa: BLE001
        logging.error("chat-sync files push failed for %s: %s", uid, e)
        return jsonify({'error': 'push_failed'}), 500


@app.route('/api/chat-sync/files/pull', methods=['GET'])
def api_chat_sync_files_pull():
    """Fetch a previously-pushed file by file_id (SHA256 hex).

    ?file_id=<sha256>  → the stored file with its recorded mime (nosniff),
                         under a name that never ends in a program's
                         extension.
    ?since=<ms>        → returns a JSON list of file metadata modified
                         after since_ms (for cursor enumeration).
    """
    uid, err = _chat_sync_resolve_uid()
    if err:
        return err
    try:
        from desktop.file_sync import fetch as _fetch
        from desktop.file_sync import list_since as _list
    except ImportError:
        return jsonify({'error': 'file_sync_unavailable'}), 501

    file_id = request.args.get('file_id')
    if file_id:
        path, meta = _fetch(uid, file_id)
        if path is None or meta is None:
            return jsonify({'error': 'not_found'}), 404
        resp = send_file(
            path,
            mimetype=meta['mime'],
            as_attachment=False,
            download_name=meta['download_name'],
            max_age=0,
        )
        resp.headers['X-Content-Type-Options'] = 'nosniff'
        return resp

    try:
        since_raw = request.args.get('since', '0')
        since_ms = int(since_raw) if since_raw.isdigit() else 0
    except (TypeError, ValueError):
        since_ms = 0
    try:
        limit_raw = request.args.get('limit')
        limit = int(limit_raw) if limit_raw and limit_raw.isdigit() else 200
    except (TypeError, ValueError):
        limit = 200
    return jsonify({'files': _list(uid, since_ms, limit=limit)}), 200


@app.route('/api/chat-sync/files/usage', methods=['GET'])
def api_chat_sync_files_usage():
    """Return {'bytes': n, 'files': n, 'quota_bytes': n} for this user."""
    uid, err = _chat_sync_resolve_uid()
    if err:
        return err
    try:
        from desktop.file_sync import usage as _usage
    except ImportError:
        return jsonify({'error': 'file_sync_unavailable'}), 501
    try:
        return jsonify(_usage(uid)), 200
    except Exception as e:  # noqa: BLE001
        logging.error("chat-sync files usage failed for %s: %s", uid, e)
        return jsonify({'error': 'usage_failed'}), 500


@app.route('/api/chat-sync/files/<file_id>', methods=['DELETE'])
def api_chat_sync_files_delete(file_id):
    """Delete one of her chat attachments (desktop.file_sync.delete): the
    file stays while she holds the same bytes for another purpose (a clip,
    logo or song).  Returns {'deleted': bool}."""
    uid, err = _chat_sync_resolve_uid()
    if err:
        return err
    try:
        from desktop.file_sync import delete as _delete
    except ImportError:
        return jsonify({'error': 'file_sync_unavailable'}), 501
    try:
        return jsonify({'deleted': bool(_delete(uid, file_id))}), 200
    except Exception as e:  # noqa: BLE001
        logging.error("chat-sync files delete failed for %s: %s", uid, e)
        return jsonify({'error': 'delete_failed'}), 500


# ─── Memory-Sync (U10: agent memory-graph replication) ──────────────
@app.route('/api/memory-sync/pull', methods=['GET'])
def api_memory_sync_pull():
    """Export memory_graph rows modified since ?since=<ms>.

    Response: {'items': [...], 'links': [...], 'cursor': <ms>}.
    """
    uid, err = _chat_sync_resolve_uid()
    if err:
        return err
    try:
        from desktop.memory_sync import export as _export
    except ImportError:
        return jsonify({'error': 'memory_sync_unavailable'}), 501
    try:
        since_raw = request.args.get('since', '0')
        since_ms = int(since_raw) if since_raw.isdigit() else 0
    except (TypeError, ValueError):
        since_ms = 0
    try:
        limit_raw = request.args.get('limit')
        limit = int(limit_raw) if limit_raw and limit_raw.isdigit() else 500
    except (TypeError, ValueError):
        limit = 500
    try:
        return jsonify(_export(uid, since_ms, limit=limit)), 200
    except Exception as e:  # noqa: BLE001
        logging.error("memory-sync pull failed for %s: %s", uid, e)
        return jsonify({'error': 'pull_failed'}), 500


@app.route('/api/memory-sync/push', methods=['POST'])
def api_memory_sync_push():
    """Import a batch exported from another device.

    Body: the shape returned by GET /api/memory-sync/pull.
    Response: {'imported_items': n, 'skipped_items': n, 'imported_links': n}.
    """
    uid, err = _chat_sync_resolve_uid()
    if err:
        return err
    try:
        from desktop.memory_sync import import_batch as _import
    except ImportError:
        return jsonify({'error': 'memory_sync_unavailable'}), 501
    try:
        body = request.get_json(silent=True) or {}
        return jsonify(_import(uid, body)), 200
    except ValueError as ve:
        return jsonify({'error': 'invalid_payload', 'message': str(ve)}), 400
    except Exception as e:  # noqa: BLE001
        logging.error("memory-sync push failed for %s: %s", uid, e)
        return jsonify({'error': 'push_failed'}), 500


def get_embedded_python_path():
    """Get the path to the embedded Python executable"""
    if getattr(sys, 'frozen', False):
        # Running as frozen executable
        base_dir = os.path.dirname(sys.executable)
    else:
        # Running as script
        base_dir = os.path.dirname(os.path.abspath(__file__))

    # Check if embedded Python exists (cross-platform)
    if sys.platform == 'win32':
        embedded_python = os.path.join(base_dir, "python-embed", "python.exe")
    else:
        # macOS/Linux
        embedded_python = os.path.join(base_dir, "python-embed", "bin", "python3")

    if os.path.exists(embedded_python):
        logging.info(f"Found embedded Python at: {embedded_python}")
        return embedded_python

    logging.warning("Embedded Python not found, will use system Python")
    return None

@app.route('/execute', methods=['POST'])
@require_local_or_token
def execute_command():
    # Only execute one command at a time
    with computer_control_lock:
        global llm_control_active, last_activity_time

        data = request.json or {}
        # The 'command' key in the JSON request should contain the command to be executed.
        shell = data.get('shell', False)
        command = data.get('command', "" if shell else [])
        hide_window = data.get('hide_window', True) # To hide the cmd pop up

        cmd_text = command if isinstance(command, str) else ' '.join(str(c) for c in command)

        # This route runs `subprocess` itself (below), so it is a real OS
        # executor and not a delegate: HARTOS's RemoteDesktopExecutor is one
        # caller, but @require_local_or_token also admits any local process or
        # token holder that never passed through HARTOS's own gate.  Both
        # checks therefore have to hold HERE, and both must FAIL CLOSED.
        #
        # They call HARTOS's canonical policy rather than reimplementing it
        # (integrations.vlm.safety, the same function the VLM adapter, local
        # loop, local executor, Android dispatch and remote transport use).
        # An unavailable policy is not an allow: the recovery plan's Phase 1
        # says so outright ("An unavailable semantic agent must not become an
        # implicit allow"), and `except ImportError: pass` said the opposite --
        # one bundle that missed integrations/ and /execute would have run
        # shutdown with no destructive check and no consent check at all.
        # ModuleNotFoundError subclasses ImportError, so that was reachable
        # from a single packaging miss.

        # 1. Hard deny for destructive commands (power, reset, erase, format)
        try:
            from integrations.vlm.safety import destructive_computer_operation
            op_refusal = destructive_computer_operation(cmd_text)
        except Exception as policy_err:
            # A pure-regex policy that cannot even be reached means this
            # process cannot judge the command.  Refuse, loudly.
            logging.error(
                "/execute REFUSED: destructive-operation policy unavailable (%s)",
                policy_err, exc_info=True)
            return jsonify({
                'status': 'blocked',
                'exit_reason': 'safety_policy_unavailable',
                'error': 'Destructive-operation policy unavailable; refusing to execute.'
            }), 403
        if op_refusal:
            logging.warning(f"/execute refused destructive operation: {op_refusal}")
            return jsonify({
                'status': 'blocked',
                'exit_reason': 'destructive_operation',
                'error': op_refusal
            }), 403

        # 2. Owner consent check (computer_control)
        try:
            from integrations.vlm.safety import computer_control_block
            owner_prompt_id = data.get('prompt_id') or os.environ.get('HEVOLVE_OWNER_USER_ID')
            # wait=False: an HTTP request cannot be held for the owner's
            # answer (the gate's own docstring), and this one holds
            # computer_control_lock, so a 90 s wait stalled every other
            # /execute too.  The owner is still asked; the refusal says so.
            # The VLM loop already waited at its own gate before its first
            # action.  tests/test_execute_consent_does_not_wait.py.
            consent_refusal = computer_control_block(owner_prompt_id, wait=False)
            if consent_refusal:
                logging.warning(f"/execute refused consent: {consent_refusal}")
                return jsonify({
                    'status': 'blocked',
                    'exit_reason': 'consent_required',
                    'error': consent_refusal
                }), 403
        except ImportError as import_err:
            # Same reasoning: no consent module, no consent, no execution.
            logging.error(
                "/execute REFUSED: consent gate unavailable (%s)", import_err)
            return jsonify({
                'status': 'blocked',
                'exit_reason': 'consent_gate_unavailable',
                'error': 'Owner-consent gate unavailable; refusing to execute.'
            }), 403

        # set control as active and update timestamp
        llm_control_active = True
        last_activity_time = time.time()

        # Show the indicator window with command caption
        cmd_summary = cmd_text[:60]
        toggle_indicator(True, text=f"Running: {cmd_summary}")

        # Start a timeout thread to automatically reset status after inactivity
        def reset_after_timeout():
            global llm_control_active, last_activity_time
            time.sleep(ACTIVITY_TIMEOUT + 0.1)  # Add small buffer
            if (time.time() - last_activity_time) > ACTIVITY_TIMEOUT:
                llm_control_active = False
                toggle_indicator(False)

        timeout_thread = threading.Thread(target=reset_after_timeout, daemon=True)
        timeout_thread.start()

        if isinstance(command, str) and not shell:
            command = shlex.split(command)

        # Log the command being executed
        logging.info(f"Executing command: {command}")

        # Check if this is a Python command that we should intercept
        if (not shell and len(command) >= 2 and
            (command[0] == "python" or command[0] == "python3") and
            ("-c" in command or "-m" in command)):
            # Try to use embedded Python
            embedded_python = get_embedded_python_path()
            if embedded_python:
                # Replace the python command with embedded Python
                logging.info(f"Replacing system Python with embedded Python: {embedded_python}")
                command[0] = embedded_python

        # Expand user directory
        for i, arg in enumerate(command):
            if isinstance(arg, str) and arg.startswith("~/"):
                command[i] = os.path.expanduser(arg)

        # Execute the command without any safety checks.
        try:
            # Set up process creation flags for Windows to hide window
            startupinfo = None
            creation_flags = 0

            if sys.platform == "win32" and hide_window:
                # Import the necessary modules ofr windows
                import subprocess

                # ONE source for the hide flags — desktop.platform_utils.
                # This block used to hardcode 0x08000000 (the raw
                # CREATE_NO_WINDOW value) plus its own STARTUPINFO; it was one
                # of eleven first-party copies found 2026-08-11.  A magic number
                # is worse than a duplicate: nothing links it to the constant it
                # mirrors.  See tests/test_hidden_subprocess_single_source.py.
                from desktop.platform_utils import get_subprocess_flags
                _flags = get_subprocess_flags()
                creation_flags = _flags.get('creationflags', 0)
                startupinfo = _flags.get('startupinfo')

            # Add environment variables
            env = os.environ.copy()
            result = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=shell,
                text=True,
                timeout=120,
                env=env,
                startupinfo=startupinfo,
                creationflags=creation_flags)
            logging.info(f"Command executed with return code: {result.returncode}")

            # After executing the command, update the timestamp again to extend the indicator display
            last_activity_time = time.time()

            return jsonify({
                'status': 'success',
                'output': result.stdout,
                'error': result.stderr,
                'returncode': result.returncode
            })
        except Exception as e:
            logger.error("Command execution error: "+ traceback.format_exc())
            return jsonify({
                'status': 'error',
                'message': str(e)
            }), 500

@app.route('/screenshot', methods=['GET'])
@require_local_or_token
def capture_screen_with_cursor():
    try:
        if not PYAUTOGUI_AVAILABLE:
            return jsonify({'status': 'error', 'message': 'pyautogui not available'}), 503

        cursor_path = os.path.join(os.path.dirname(__file__), "cursor.png")

        # Check if cursor.png exists
        if not os.path.exists(cursor_path):
            logging.warning(f"Cursor image not found at {cursor_path}")
            screenshot = pyautogui.screenshot()
        else:
            # Take screenshot and overlay cursor
            screenshot = pyautogui.screenshot()
            cursor_x, cursor_y = pyautogui.position()

            try:
                cursor = Image.open(cursor_path)
                # make the cursor smaller
                cursor = cursor.resize((int(cursor.width / 1.5), int(cursor.height / 1.5)))
                screenshot.paste(cursor, (cursor_x, cursor_y), cursor)
            except Exception as e:
                logging.error(f"Failed to process cursor image: {str(e)}")


        # Convert PIL Image to bytes and send
        img_io = BytesIO()
        screenshot.save(img_io, 'PNG')
        img_io.seek(0)
        return send_file(img_io, mimetype='image/png')
    except Exception as e:
        logging.error("Screenshot error: "+ traceback.format_exc())
        return jsonify({
            'status': 'error',
            'message': 'Failed to capture screenshot: ' + str(e)
        }), 500

# Paste is a click: past this the button answers an empty text.
CLIPBOARD_READ_WAIT_S = 2.0


@app.route('/clipboard/latest', methods=['GET'])
@require_this_machines_page
def clipboard_latest():
    """The chat bar's "Paste from clipboard": the clipboard's text, read when
    Paste is pressed and kept nowhere.  A clipboard holds passwords, so only
    the page Nunba serves reads it.  Another machine gets 401.  A page from
    any other origin gets 403, including another port on localhost or a
    rebound DNS name (routes.auth.require_this_machines_page).

    The read is HARTOS's ClipboardSync.get_current (pyperclip), bounded by
    core.subprocess_safe.call_bounded: on macOS and Linux pyperclip runs
    pbpaste / xclip / xsel with no time limit of its own.  A clipboard that
    cannot be read, or one that has not answered within
    CLIPBOARD_READ_WAIT_S, answers an empty text."""
    from core.subprocess_safe import call_bounded

    def _read():
        from integrations.remote_desktop.clipboard_sync import ClipboardSync
        return ClipboardSync().get_current()

    finished, text, _error = call_bounded(
        _read, CLIPBOARD_READ_WAIT_S, name='nunba-clipboard-read')
    return jsonify({'text': text if finished and isinstance(text, str) else ''})

@app.route('/indicator/stop', methods=["GET"])
@require_local_or_token
def stop_ai_control_endpoint():
    """Stop AI Control and hide the indicator"""
    global llm_control_active

    try:
        logger.info("Stop AI Control request received")

        # Just hide the indicator
        llm_control_active = False
        toggle_indicator(False)

        # call the stop API
        success = call_stop_api()

        if success:
            return jsonify({
                "success": True,
                "status": "Stopped and hidden",
                "message": "Stop request sent successfully"
            })
        else:
            return jsonify({
                "success": False,
                "status": "indicator hidden but stop request failed",
                "error": "Failed to send stop request to server"
            })

    except Exception as e:
        logger.error(f"Error stopping AI Control: {str(e)}")
        logger.error(traceback.format_exc())

        # Even if we fail, try to hide the indicator
        try:
            toggle_indicator(False)
        except Exception:
            pass

        return jsonify({"success": False, "error": str(e)})

@app.route('/llm_control_status', methods=["GET"])
def llm_control_status():
    """Return the current status of LLM Control"""
    global llm_control_active, last_activity_time
    # Check if activity has timed out
    if llm_control_active and (time.time() - last_activity_time) > ACTIVITY_TIMEOUT:
        llm_control_active = False
        toggle_indicator(False)

    return jsonify({
        'active': llm_control_active,
        'last_activity': last_activity_time,
        'indicator_status': get_status()
    })

@app.route('/api/llm/status', methods=["GET"])
def llm_status():
    """Check if any LLM is available (local or cloud) and return full diagnostic state.

    Returns diagnosis covering: GPU state, binary state, model state, mmproj state,
    and the specific action the frontend should take (start, download, upgrade, etc.).
    """
    try:
        from llama.llama_config import MODEL_PRESETS, LlamaConfig
        config = LlamaConfig()

        # PERF (audit #1): the send-gate poller (hooks/useLocalEngineReady,
        # every 2-30s) reads only `available`.  The full path runs
        # is_llm_available() — a REAL /v1/chat/completions generation (200-800ms
        # + occupies a KV slot that contends with the n_parallel pool, so the
        # poll can itself trigger "context exceeded") — PLUS diagnose() (GPU
        # probe + binary glob + a `llama-server --version` subprocess) on EVERY
        # poll.  Default to the cheap liveness path (one /health hit, no
        # generation, no KV slot, no subprocess); gate the expensive
        # verified-inference + full diagnosis behind ?full=1 (the setup /
        # first-run UI passes it).  Liveness is the correct send-gate signal —
        # the backend has its own busy / "starting AI engine" handling.
        full = bool(request.args.get('full'))
        if not full:
            available = config.is_llm_server_running()  # /health, no generation
            return jsonify({
                "available": available,
                "llm_mode": config.get_llm_mode(),
                "cloud_configured": config.is_cloud_configured(),
                "first_run": config.is_first_run(),
                "setup_needed": not available and not config.is_cloud_configured(),
            })

        available = config.is_llm_available()
        preset = config.get_selected_model_preset()

        # Full hardware + software diagnosis
        diag = config.diagnose()

        best_idx = diag['best_model_index']
        best = MODEL_PRESETS[best_idx]

        # Version-upgrade detection (#124/#134): does the installed llama.cpp
        # binary meet the best model's min_build?  A too-old binary can't
        # grammar-constrain tool-call output, which is the root of the 52%
        # autogen toolcall-500 failure that blocks autonomous goal completion.
        # Surfaced as an `version_upgrade` block + an 'upgrade_version' action so
        # the frontend (and the self-heal coding agent) can actuate the upgrade
        # via POST /api/llm/upgrade — agent-independent, app-wide capability.
        version_upgrade = {"available": False, "current_build": None, "required_build": None}
        try:
            _ver_ok, _cur_build, _req_build = config.installer.check_version_for_model(best)
            if (not _ver_ok) and _req_build:
                version_upgrade = {
                    "available": True,
                    "current_build": _cur_build,
                    "required_build": _req_build,
                    # Staged swap may already be downloaded + waiting for restart.
                    "pending_restart": bool(config.config.get("pending_llama_swap")),
                }
        except Exception:
            pass

        return jsonify({
            "available": available,
            "llm_mode": config.get_llm_mode(),
            "cloud_configured": config.is_cloud_configured(),
            "first_run": config.is_first_run(),
            "version_upgrade": version_upgrade,
            "model_name": preset.display_name if preset else None,
            "model_count": len(MODEL_PRESETS),
            "gpu_detected": diag['gpu_detected'],
            "setup_needed": not available and not config.is_cloud_configured(),
            "recommended": {
                "model_name": best.display_name,
                "model_index": best_idx,
                "size_mb": best.size_mb,
                "gpu_mode": 'GPU' if diag['run_mode'] == 'gpu' else 'CPU',
                "description": best.description,
                "has_vision": best.has_vision,
                "downloaded": diag['best_model_downloaded'],
            },
            "diagnosis": {
                "action": diag['action'],
                "actions": diag['actions'],
                "run_mode": diag['run_mode'],
                "message": diag['message'],
                "gpu_type": diag['gpu_type'],
                "gpu_name": diag['gpu_name'],
                "gpu_total_gb": diag['gpu_total_gb'],
                "gpu_free_gb": diag['gpu_free_gb'],
                "gpu_occupied": diag['gpu_occupied'],
                "binary_found": diag['binary_found'],
                "binary_supports_gpu": diag['binary_supports_gpu'],
                "binary_mismatch": diag['binary_mismatch'],
                "mmproj_available": diag['mmproj_available'],
                "mmproj_needed": diag['mmproj_needed'],
                "compute_budget_mb": diag['compute_budget_mb'],
                "compute_source": diag['compute_source'],
                "current_model_too_big": diag['current_model_too_big'],
            },
        })
    except Exception as e:
        return jsonify({"available": False, "setup_needed": True, "error": str(e)})


@app.route('/api/llm/auto-setup', methods=["POST"])
def llm_auto_setup():
    """Auto-detect hardware, download best model, start llama.cpp. Non-blocking."""
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        from llama.llama_config import MODEL_PRESETS, LlamaConfig
        config = LlamaConfig()
        data = request.get_json(silent=True) or {}
        model_index = data.get('model_index')
        result = config.auto_setup(model_index=model_index)
        # Sync catalog state so dashboard reflects the loaded model
        if result.get('success'):
            try:
                from llama.llama_installer import model_size_gib
                from models.catalog import ModelType
                from models.orchestrator import get_orchestrator
                orch = get_orchestrator()
                idx = config.config.get('selected_model_index', 0)
                preset = MODEL_PRESETS[idx] if idx < len(MODEL_PRESETS) else None
                if preset:
                    device = 'gpu' if config.config.get('use_gpu') else 'cpu'
                    # The model just loaded, so its file is on disk and the
                    # ledger gets the MEASURED size rather than an estimate.
                    orch.notify_loaded(
                        ModelType.LLM, preset.display_name, device=device,
                        vram_gb=model_size_gib(preset, installer=config.installer))
            except Exception:
                pass
        return jsonify(result)
    except Exception as e:
        logging.error(f"Auto-setup failed: {e}")
        return jsonify({"success": False, "message": str(e)}), 500


@app.route('/api/llm/upgrade', methods=["POST"])
def llm_upgrade():
    """Queue a llama.cpp binary upgrade to the latest release (#124/#134).

    Applied at the next restart by LlamaConfig.apply_pending_llama_upgrade — we
    do NOT swap live (the running server holds the binary on Windows and the
    installer deletes-before-download).  Agent-independent + callable by the
    self-heal coding agent when a goal needs grammar-constrained tool output the
    current binary can't produce.
    """
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        from llama.llama_config import LlamaConfig
        config = LlamaConfig()
        result = config.queue_llama_upgrade()
        return jsonify({"success": True, **result})
    except Exception as e:
        logging.error(f"LLM upgrade queue failed: {e}")
        return jsonify({"success": False, "message": str(e)}), 500


@app.route('/api/llm/configure', methods=["POST"])
def llm_launch_configure():
    """Launch the AI setup wizard (--setup-ai) so user can wire Ollama, Jan, APIs, etc."""
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        import subprocess
        import sys
        # Launch a new process with --setup-ai flag (non-blocking)
        exe = sys.executable
        # In frozen builds, use the app executable itself
        if getattr(sys, 'frozen', False):
            exe = sys.argv[0]
        subprocess.Popen(
            [exe, '--setup-ai'],
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0,
        )
        return jsonify({"success": True, "message": "AI configuration wizard launched"})
    except Exception as e:
        logging.error(f"Failed to launch configure wizard: {e}")
        return jsonify({"success": False, "message": str(e)}), 500


@app.route('/api/llm/switch', methods=["POST"])
def llm_switch_model():
    """Switch the local LLM model at runtime. Stops server, restarts with new model."""
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        data = request.get_json()
        model_index = data.get('model_index', 0)
        from llama.llama_config import MODEL_PRESETS, LlamaConfig
        config = LlamaConfig()
        if model_index < 0 or model_index >= len(MODEL_PRESETS):
            return jsonify({"error": f"Invalid index. Valid: 0-{len(MODEL_PRESETS)-1}"}), 400
        # Notify catalog of old model unload before switching
        old_idx = config.config.get('selected_model_index', 0)
        old_preset = MODEL_PRESETS[old_idx] if old_idx < len(MODEL_PRESETS) else None
        success = config.switch_model(model_index)
        preset = MODEL_PRESETS[model_index]
        # Sync catalog: unload old, load new
        try:
            from llama.llama_installer import model_size_gib
            from models.catalog import ModelType
            from models.orchestrator import get_orchestrator
            orch = get_orchestrator()
            if old_preset:
                orch.notify_unloaded(ModelType.LLM, old_preset.display_name)
            if success:
                device = 'gpu' if config.config.get('use_gpu') else 'cpu'
                # Same ledger, same unit, same measurement as every other
                # VRAM figure — see llama_installer.model_size_bytes.
                orch.notify_loaded(
                    ModelType.LLM, preset.display_name, device=device,
                    vram_gb=model_size_gib(preset, installer=config.installer))
        except Exception:
            pass
        return jsonify({
            "success": success,
            "model_index": model_index,
            "model_name": preset.display_name,
            "has_vision": preset.has_vision,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ── Unified Model Management API ─────────────────────────────────
# Central CRUD for ALL model types (LLM, TTS, STT, VLM, image_gen, etc.)
# Uses ModelCatalog (JSON-backed registry) + ModelOrchestrator (compute-aware loader).

@app.route('/api/harthash', methods=["GET"])
def harthash():
    """@HARTHASH — git commit hashes of the repos this build came from.

    desktop.boot_record.build_identity is the one reader: BUILD_INFO.txt
    beside a frozen exe (written by scripts/build.py), the legacy
    build_hashes.json, else live git in a source run.  The same values are
    logged as '[BUILD]' on every boot.  Always a JSON object; a value that
    cannot be read is 'unknown', never a 500.
    """
    from desktop.boot_record import build_identity
    return jsonify(build_identity())


@app.route('/avatar/idle/<prompt_id>.mp4', methods=["GET"])
@require_local_token_or_device
def avatar_idle_face(prompt_id):
    """An agent's idle face: 60 s of silence spoken by its portrait, made by the live face's own
    model (HARTOS integrations/service_tools/avatarforcing_idle; owner 27 Nov "60 seconds of idle
    video using the same no volume audio that is used in central").  The agent list carries this
    link as the agent's idle filler.  Keyed by AGENT (review hartos-17 I1): this machine and the
    local token see any agent's; an allowed phone only an agent the list shows its user (the
    listing's own rule, core.prompt_files.agent_account); anything else is answered as a clip
    that does not exist.  The file name is built here from the agent's avatar, never from the
    caller's text."""
    if not _re.fullmatch(r'\d{1,20}', prompt_id or ''):
        return jsonify({'error': 'no idle face'}), 404
    path = None
    try:
        from core.platform_paths import get_recipe_prompts_dir
        from core.prompt_files import agent_account
        from integrations.service_tools.avatarforcing_idle import stored_clip

        from routes.auth import admitted_device_user
        record_path = os.path.join(get_recipe_prompts_dir(), f'{prompt_id}.json')
        with open(record_path, encoding='utf-8') as f:
            record = json.load(f)
        phone_user = admitted_device_user()
        account = agent_account(record)
        if phone_user is None or not account or account == phone_user:
            path = stored_clip(record.get('teacher_avatar_id'))
    except Exception as e:
        logging.debug(f"idle face {prompt_id}: none ({type(e).__name__}: {e})")
        path = None
    if path is None:
        return jsonify({'error': 'no idle face'}), 404
    from flask import send_file
    return send_file(str(path), mimetype='video/mp4', conditional=True)


#: How long the relay below waits on the face sidecar for a stream's next bytes (#244).  A reply is
#: one stream that pauses between sentences while the next one's voice is made (Rumi, 10 Dec: 22 s
#: while a cold Tamil voice loaded), and the sidecar waits up to its own OPEN_REPLY_IDLE_S (HARTOS
#: servers/avatarforcing/stream_server.py, its own venv, so not imported here) for that sentence
#: before it ends the stream.  60 s cut a longer pause, and the rest of the reply was never seen.
#: Longer than the sidecar's wait, so the sidecar's end of the stream comes first.
LIVE_FACE_RELAY_READ_S = 240


@app.route('/avatar/live/<sid>.mp4', methods=["GET", "DELETE"])
@require_local_token_or_device
def avatar_live_stream(sid):
    """One spoken reply's live talking-avatar stream.

    HARTOS's add_live_avatar (integrations/service_tools/avatarforcing_tool.py)
    put this path in the reply's TTS bundle: generated_video_url for the
    page, video_link.video (on the advertised base) for a phone.  The model
    (AvatarForcing, a RuntimeToolManager sidecar managed like every other
    model) listens on loopback only, so this node's own origin serves its
    stream, as /tts/audio serves the audio of the same reply.  GET: one
    fragmented MP4 (H.264 + AAC), relayed chunk by chunk while the frames are
    made.  DELETE: the page left the reply (stopped, barged in, switched):
    the sidecar stops generating it.  Said explicitly because a viewer
    leaving a relayed stream is not always seen here (Hypercorn keeps
    accepting writes after the client is gone).  This machine and the local
    token watch any stream; an allowed phone acts as its token's user, so it
    watches or stops only the streams of that user's turns, and another
    user's stream is answered exactly like one that does not exist.
    """
    if not _re.fullmatch(r'[0-9a-f]{12}', sid or ''):  # main's module-level import
        return jsonify({'error': 'no such stream'}), 404
    owner_checked = False
    try:
        from integrations.service_tools.avatarforcing_tool import sidecar_port, stream_owner

        from routes.auth import admitted_device_user
        phone_user = admitted_device_user()  # None for this machine and the local token
        if phone_user is not None and phone_user != stream_owner(sid):
            return jsonify({'error': 'no such stream'}), 404
        owner_checked = True
        port = sidecar_port()
    except Exception as e:
        logging.warning(f"avatar stream {sid}: model lookup failed: {e}")
        if not owner_checked:
            # A check that did not complete clears nothing: answered like a stream that does not
            # exist, and the stored face is never reached (review rv_lowvram P1: a phone of user 42
            # got user 43's kept face when the owner lookup raised).
            return jsonify({'error': 'no such stream'}), 404
        port = None
    def stored_face():
        """This reply's face as kept after its live session (HARTOS core.spoken_media, the one
        reader of a node's spoken media, as /tts/audio is for its voice): its replay, with no GPU.
        Served after the same owner check as the live stream, above."""
        try:
            from core.spoken_media import find_spoken_media
            path = find_spoken_media(f'{sid}.mp4', kind='video')
        except Exception as e:
            logging.debug(f"avatar stream {sid}: stored face not looked up: {e}")
            path = None
        if path is None:
            return None
        from flask import send_file
        return send_file(str(path), mimetype='video/mp4', conditional=True)

    if not port:
        if request.method == 'GET':  # the model is gone (evicted, restarted): its replay may not be
            stored = stored_face()
            if stored is not None:
                return stored
        return jsonify({'error': 'the talking-avatar model is not running'}), 503
    sidecar = f'http://127.0.0.1:{port}/live.mp4'
    if request.method == 'DELETE':
        try:
            r = requests.delete(sidecar, params={'sid': sid}, json={}, timeout=5)
            return jsonify({'stopped': r.status_code == 200}), (200 if r.status_code in (200, 404) else 502)
        except requests.RequestException as e:
            logging.warning(f"avatar stream {sid}: stop not delivered: {e}")
            return jsonify({'error': 'the talking-avatar model did not answer'}), 502
    try:
        upstream = requests.get(sidecar, params={'sid': sid}, stream=True,
                                timeout=(5, LIVE_FACE_RELAY_READ_S))
    except requests.RequestException as e:
        logging.warning(f"avatar stream {sid}: sidecar unreachable: {e}")
        return jsonify({'error': 'the talking-avatar model did not answer'}), 502
    if upstream.status_code != 200:
        upstream.close()
        if upstream.status_code == 404:  # its live session ended: play what was kept of it
            stored = stored_face()
            if stored is not None:
                return stored
        return jsonify({'error': 'no such stream'}), upstream.status_code

    def relay():
        try:
            for chunk in upstream.iter_content(chunk_size=None):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    from flask import Response, stream_with_context
    return Response(stream_with_context(relay()), mimetype='video/mp4',
                    headers={'Cache-Control': 'no-cache, no-store', 'X-Accel-Buffering': 'no'})


@app.route('/api/admin/models', methods=["GET"])
def admin_models_list():
    """List all models in the catalog with compute state and runtime status."""
    try:
        from models.orchestrator import get_orchestrator
        orch = get_orchestrator()
        status = orch.get_status()
        return jsonify(status)
    except Exception as e:
        logging.error(f"Model catalog error: {e}")
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/models', methods=["POST"])
def admin_models_register():
    """Register a new model entry (any type). Persists to catalog JSON."""
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        from models.catalog import ModelEntry, get_catalog
        data = request.get_json()
        if not data or not data.get('id') or not data.get('model_type'):
            return jsonify({"error": "id and model_type are required"}), 400
        entry = ModelEntry.from_dict(data)
        # Refuse an entry that can never be downloaded rather than storing
        # it and reporting success.  2026-08-15: an entry with files={} and
        # repo_id='unsloth/Qwen3.8-27B-UD-Q4_K_XL.gguf' was accepted here
        # with 200 {"success": true}; it persisted to model_catalog.json and
        # every download then failed with "no preset for
        # Qwen3.8-27B-UD-Q4_K_XL.gguf", because models/orchestrator.py
        # ::_entry_to_preset returns None when files['model'] is empty.
        # The producer was more permissive than its consumer, so the UI
        # showed success for a model that could never work.
        problems = entry.validate()
        if problems:
            return jsonify({"error": "invalid model entry",
                            "problems": problems}), 400
        catalog = get_catalog()
        catalog.register(entry)
        return jsonify({"success": True, "model": entry.to_dict()})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/models/<model_id>', methods=["GET"])
def admin_models_get(model_id):
    """Get a single model entry by ID."""
    try:
        from models.catalog import get_catalog
        catalog = get_catalog()
        entry = catalog.get(model_id)
        if not entry:
            return jsonify({"error": "not found"}), 404
        d = entry.to_dict()
        d['downloaded'] = entry.downloaded
        d['loaded'] = entry.loaded
        d['device'] = entry.device
        d['error'] = entry.error
        return jsonify(d)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/models/<model_id>', methods=["PUT"])
def admin_models_update(model_id):
    """Update an existing model entry."""
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        from models.catalog import ModelEntry, get_catalog
        catalog = get_catalog()
        existing = catalog.get(model_id)
        if not existing:
            return jsonify({"error": "not found"}), 404
        data = request.get_json()
        # Merge updates into existing entry
        merged = existing.to_dict()
        merged.update(data)
        merged['id'] = model_id  # ID cannot change
        updated = ModelEntry.from_dict(merged)
        catalog.register(updated)
        return jsonify({"success": True, "model": updated.to_dict()})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/models/<model_id>', methods=["DELETE"])
def admin_models_delete(model_id):
    """Remove a model from the catalog.

    If the model is currently loaded, unload it first so the worker
    subprocess stops and VRAM is released. Otherwise deleting the
    catalog entry would orphan a running worker.
    """
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        from models.catalog import get_catalog
        from models.orchestrator import get_orchestrator
        catalog = get_catalog()
        entry = catalog.get(model_id)
        if entry is None:
            return jsonify({"success": False, "error": "not found"}), 404
        # Unload before delete so the worker subprocess stops
        # and VRAM/process resources are released.
        if entry.loaded:
            try:
                get_orchestrator().unload(model_id)
            except Exception as e:
                logging.warning(f"Unload before delete failed for {model_id}: {e}")
        removed = catalog.unregister(model_id)
        return jsonify({"success": removed})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/models/<model_id>/set-purpose', methods=["POST"])
def admin_models_set_purpose(model_id):
    """Toggle a purpose on/off for a model.

    Body: {"purpose": "draft", "enabled": true}
    A model can have multiple purposes (e.g. same LLM as draft + main).
    Each purpose is globally unique — enabling it here clears it from
    any other model regardless of type.
    """
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        from models.catalog import get_catalog
        catalog = get_catalog()
        entry = catalog.get(model_id)
        if not entry:
            return jsonify({"error": "not found"}), 404
        data = request.get_json(silent=True) or {}
        purpose = data.get('purpose')
        if not purpose:
            return jsonify({"error": "purpose is required"}), 400
        enabled = data.get('enabled', True)
        ok = catalog.set_purpose(model_id, purpose, enabled=enabled)
        if not ok:
            return jsonify({
                "error": f"Invalid purpose. Valid: {catalog.ALL_PURPOSES}",
            }), 400
        entry = catalog.get(model_id)
        return jsonify({
            "success": True, "model_id": model_id,
            "purposes": entry.purposes,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/models/<model_id>/load', methods=["POST"])
def admin_models_load(model_id):
    """Load a specific model (downloads if needed)."""
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        from models.orchestrator import get_orchestrator
        orch = get_orchestrator()
        entry = orch.load(model_id)
        if entry:
            return jsonify({
                "success": True, "model_id": model_id,
                "device": entry.device, "name": entry.name,
            })
        return jsonify({"success": False, "error": "Load failed"}), 500
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/models/<model_id>/unload', methods=["POST"])
def admin_models_unload(model_id):
    """Unload a model and free its resources."""
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        from models.orchestrator import get_orchestrator
        orch = get_orchestrator()
        success = orch.unload(model_id)
        return jsonify({"success": success})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# Bounded download-progress map (regression class of Task #237 / #259).
from collections import OrderedDict as _OrderedDict


class _BoundedDict(_OrderedDict):
    _MAX = 64
    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self.move_to_end(key)
        while len(self) > self._MAX:
            self.popitem(last=False)


_download_progress = _BoundedDict()


def _hb_sleep(name, total_s, chunk_s=10.0, stop_check=None):
    """Wrap watchdog.sleep_with_heartbeat with chunked-sleep fallback."""
    if total_s <= 0:
        return
    try:
        from security.node_watchdog import get_watchdog
        wd = get_watchdog()
        if wd is not None:
            wd.sleep_with_heartbeat(
                name, total_s, chunk_seconds=chunk_s, stop_check=stop_check)
            return
    except Exception:
        pass
    end = time.monotonic() + total_s
    while time.monotonic() < end:
        if stop_check and stop_check():
            return
        time.sleep(min(chunk_s, max(0.0, end - time.monotonic())))


def _hb_register(name, expected_interval=30.0):
    try:
        from security.node_watchdog import get_watchdog
        wd = get_watchdog()
        if wd is not None and hasattr(wd, 'register'):
            wd.register(name, expected_interval=expected_interval)
    except Exception:
        pass


def _open_lc_subprocess_log():
    """Append-mode line-buffered log handle for the LangChain subprocess."""
    log_dir = os.path.join(
        os.path.expanduser('~'), 'Documents', 'Nunba', 'logs')
    try:
        os.makedirs(log_dir, exist_ok=True)
    except OSError:
        pass
    return open(os.path.join(log_dir, 'langchain_subprocess.log'),
                'a', encoding='utf-8', errors='replace', buffering=1)


@app.route('/api/admin/models/storage-path', methods=["GET"])
def admin_models_storage_path_get():
    """Get current model storage directory and volume free/total disk space."""
    try:
        import shutil
        from pathlib import Path

        from llama.llama_config import LlamaConfig
        cfg = LlamaConfig()
        models_dir = Path(cfg.get_models_dir())
        models_dir.mkdir(parents=True, exist_ok=True)
        usage = shutil.disk_usage(models_dir)
        is_default = hasattr(cfg.installer, 'default_models_dir') and (
            str(models_dir) == str(cfg.installer.default_models_dir)
        )
        return jsonify({
            "models_dir": str(models_dir),
            "free_gb": round(usage.free / (1024 ** 3), 2),
            "total_gb": round(usage.total / (1024 ** 3), 2),
            "is_default": is_default,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/models/storage-path', methods=["POST"])
def admin_models_storage_path_set():
    r"""Set and validate a new model storage directory (e.g. D:\AI_Models)."""
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        data = request.get_json(silent=True) or {}
        models_dir = (data.get('models_dir') or '').strip()
        if not models_dir:
            return jsonify({"error": "models_dir is required"}), 400
        from llama.llama_config import LlamaConfig
        cfg = LlamaConfig()
        res = cfg.set_models_dir(models_dir)
        return jsonify({"success": True, **res})
    except PermissionError as pe:
        return jsonify({"error": str(pe)}), 403
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route('/api/admin/models/<model_id>/download', methods=["POST"])
def admin_models_download(model_id):
    """Download a model in background. Poll /download/status for progress."""
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        import threading
        import time

        from models.catalog import get_catalog
        from models.orchestrator import get_orchestrator
        orch = get_orchestrator()

        data = request.get_json(silent=True) or {}
        download_dir = (data.get('download_dir') or request.args.get('download_dir') or '').strip()
        if download_dir:
            entry = get_catalog().get(model_id)
            if entry:
                entry.files['local_dir'] = download_dir
                get_catalog().register(entry)

        _download_progress[model_id] = {
            'status': 'downloading', 'percent': 0,
            'message': 'Starting download...', 'started_at': time.time(),
        }

        def _bg_download():
            try:
                success = orch.download(model_id)
                _download_progress[model_id] = {
                    'status': 'complete' if success else 'error',
                    'percent': 100 if success else 0,
                    'message': 'Download complete' if success else 'Download failed',
                }
            except Exception as e:
                _download_progress[model_id] = {
                    'status': 'error', 'percent': 0, 'message': str(e),
                }

        threading.Thread(target=_bg_download, daemon=True).start()
        return jsonify({"success": True, "status": "downloading"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/models/<model_id>/download/status', methods=["GET"])
def admin_models_download_status(model_id):
    """Poll download progress for a model."""
    progress = _download_progress.get(model_id)
    if not progress:
        return jsonify({"status": "idle"})
    return jsonify(progress)


@app.route('/api/admin/models/auto-select', methods=["POST"])
def admin_models_auto_select():
    """Auto-select the best model for a given type + optional language.

    Body: {"model_type": "tts", "language": "en"}
    Returns the selected model entry without loading it.
    """
    try:
        from models.orchestrator import get_orchestrator
        data = request.get_json(silent=True) or {}
        model_type = data.get('model_type')
        if not model_type:
            return jsonify({"error": "model_type required"}), 400
        orch = get_orchestrator()
        entry = orch.select_best(model_type, language=data.get('language'))
        if entry:
            d = entry.to_dict()
            d['downloaded'] = entry.downloaded
            d['loaded'] = entry.loaded
            d['device'] = entry.device
            return jsonify({"success": True, "selected": d})
        return jsonify({"success": False, "message": f"No {model_type} model fits current compute"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/models/health', methods=["GET"])
def admin_models_health():
    """Full lifecycle health dashboard: process health, crash state, swap queue, pressure.

    Cross-checks the catalog flags against live loader.is_loaded() probes
    so idle auto-stops, subprocess crashes, and out-of-band process kills
    show up as drift warnings instead of stale loaded:True entries.
    """
    try:
        from integrations.service_tools.model_lifecycle import get_model_lifecycle_manager

        from models.orchestrator import get_orchestrator
        mlm = get_model_lifecycle_manager()

        # Sync catalog flags with live loader state BEFORE building the
        # response so the UI always sees reality.
        drift = []
        try:
            orch = get_orchestrator()
            # Build drift list before reconciling so we can report
            # the entries whose state was stale.
            for entry in orch._catalog.list_all():
                loader = orch._loaders.get(entry.model_type)
                if loader is None:
                    continue
                try:
                    live = bool(loader.is_loaded(entry))
                except Exception:
                    continue
                if live != bool(entry.loaded):
                    drift.append({
                        'model_id': entry.id,
                        'catalog_loaded': bool(entry.loaded),
                        'live_loaded': live,
                    })
            orch.reconcile_live_state()
        except Exception as e:
            logging.warning(f"Health: reconcile failed: {e}")

        status = mlm.get_status()
        if isinstance(status, dict):
            status['drift_detected'] = drift
            status['drift_count'] = len(drift)
        return jsonify(status)
    except ImportError:
        return jsonify({"error": "Lifecycle manager not available"}), 503
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/models/swap', methods=["POST"])
def admin_models_swap():
    """Atomically swap models: evict an existing GPU model and load a new one.

    Body: {"needed_model": "model_id", "evict_target": "optional_target_id"}

    Coordinates both halves of the swap via the orchestrator:
      1. Request eviction of the current GPU model (or explicit evict_target)
         through ModelLifecycleManager — this stops its worker subprocess
         and releases VRAM.
      2. Load the new model via ModelOrchestrator.load(), which goes through
         the matching loader (TTSLoader/STTLoader/VLMLoader/LlamaLoader)
         and eagerly spawns the new worker subprocess.
      3. On load failure, report the error so the caller can decide whether
         to retry or manually restore the evicted model.
    """
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        from integrations.service_tools.model_lifecycle import get_model_lifecycle_manager

        from models.orchestrator import get_orchestrator
        data = request.get_json(silent=True) or {}
        needed = data.get('needed_model')
        if not needed:
            return jsonify({"error": "needed_model required"}), 400

        mlm = get_model_lifecycle_manager()
        orch = get_orchestrator()

        # 1. Evict old model to free VRAM (its worker subprocess stops here)
        evict_ok = mlm.request_swap(
            needed_model=needed,
            evict_target=data.get('evict_target'),
        )
        if not evict_ok:
            return jsonify({
                "success": False,
                "needed_model": needed,
                "error": "no evictable model found, or it could not be stopped",
            }), 409

        # 2. Load new model (eagerly spawns the new worker subprocess)
        new_entry = orch.load(needed)
        if new_entry is None:
            return jsonify({
                "success": False,
                "needed_model": needed,
                "evicted": True,
                "error": "eviction succeeded but new model load failed",
            }), 500

        return jsonify({
            "success": True,
            "needed_model": needed,
            "device": new_entry.device,
            "evicted": True,
        })
    except ImportError:
        return jsonify({"error": "Lifecycle manager not available"}), 503
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ═══════════════════════════════════════════════════════════════════════
# HuggingFace Hub discovery  (/api/admin/models/hub/*)
# Browse trending/top-downloaded models by category + install into catalog
# ═══════════════════════════════════════════════════════════════════════

# Map Nunba purpose → (HF pipeline_tag, library filters).  Drives what
# shows up when user picks a category in the "Browse HuggingFace" UI tab.
_HUB_CATEGORY_FILTERS = {
    'llm':         {'pipeline_tag': 'text-generation', 'library': 'transformers'},
    'draft':       {'pipeline_tag': 'text-generation', 'library': 'transformers'},
    'vision':      {'pipeline_tag': 'image-text-to-text'},
    'caption':     {'pipeline_tag': 'image-to-text'},
    'tts':         {'pipeline_tag': 'text-to-speech'},
    'stt':         {'pipeline_tag': 'automatic-speech-recognition'},
    'diarization': {'pipeline_tag': 'voice-activity-detection'},  # pyannote tag
    'vad':         {'pipeline_tag': 'voice-activity-detection'},
    'embedding':   {'pipeline_tag': 'sentence-similarity'},
    'rerank':      {'pipeline_tag': 'text-ranking'},
    'ocr':         {'pipeline_tag': 'image-to-text'},  # OCR shows under image-to-text
    'music':       {'pipeline_tag': 'text-to-audio'},
    'image-gen':   {'pipeline_tag': 'text-to-image'},
    'video-gen':   {'pipeline_tag': 'text-to-video'},
    'translate':   {'pipeline_tag': 'translation'},
}


# Trusted-publisher list moved to runtime config (`~/.nunba/hub_allowlist.json`)
# managed by `core.hub_allowlist`.  Operators can add/remove via the admin
# CRUD endpoints below WITHOUT a release.  The legacy frozenset literal that
# lived here was the friction point that pushed the field team to recommend
# `confirm_unverified=True` instead of expanding the list — defeating the
# entire safety gate.  Seeded defaults preserve the previous 27 entries.
#
# Kept as a module-level alias for backward compat with any test that
# imports `_TRUSTED_HF_ORGS` directly.  New code MUST go through the
# allowlist API (`get_allowlist().is_trusted(org)`) so audit + persistence
# stay coherent.
def _get_trusted_orgs_legacy_view():
    """Backward-compat shim — returns the current trusted-org names as a
    frozenset.  Snapshots the live allowlist; do NOT cache the result."""
    from core.hub_allowlist import get_allowlist
    return frozenset(e['org'] for e in get_allowlist().list())


class _TrustedOrgsView:
    """Live, lazy view of the trusted-orgs allowlist.

    Supports the three idioms callers historically use against
    `_TRUSTED_HF_ORGS` when it was a frozenset literal:

      * `org in _TRUSTED_HF_ORGS`              → bool
      * `for org in _TRUSTED_HF_ORGS`          → iterator of names
      * `len(_TRUSTED_HF_ORGS)`                → count

    Every dunder reads the live allowlist via `core.hub_allowlist`, so
    operator CRUDs through the admin endpoints reflect immediately.
    No snapshot, no cache — that was the explicit intent of the
    original docstring on `_get_trusted_orgs_legacy_view` (the prior
    binding was a bug: assigning the function REFERENCE rather than
    its result, which made the view non-iterable).
    """

    __slots__ = ()

    def __contains__(self, org: object) -> bool:
        from core.hub_allowlist import get_allowlist
        return get_allowlist().is_trusted(str(org))

    def __iter__(self):
        from core.hub_allowlist import get_allowlist
        return iter(e['org'] for e in get_allowlist().list())

    def __len__(self) -> int:
        from core.hub_allowlist import get_allowlist
        return len(get_allowlist().list())

    def __repr__(self) -> str:
        return f'_TrustedOrgsView({list(self)!r})'


_TRUSTED_HF_ORGS = _TrustedOrgsView()


# Category → default capabilities mapping for HF-installed models.
# Today hub-install writes `capabilities={}` — which makes
# `ModelCatalog.select_best(require_capability=…)` silently reject the
# newly-installed model for every capability-driven route.  Seeding a
# small, well-known capability set from the user-selected category
# unblocks capability-based routing without introducing any new enum
# or taxonomy — the keys below are the ones already used by seeded
# populators (`'image_input'`, `'tts'`, `'stt'`, `'music_gen'`, etc.).
_CATEGORY_CAPABILITIES: dict[str, dict[str, bool]] = {
    'llm':         {'text_gen': True, 'reason': True},
    'draft':       {'text_gen': True, 'reason': True, 'draft': True},
    'translate':   {'text_gen': True, 'translate': True},
    'vision':      {'image_input': True, 'text_gen': True},
    'caption':     {'image_input': True, 'caption': True},
    'grounding':   {'image_input': True, 'grounding': True},
    'ocr':         {'image_input': True, 'ocr': True},
    'tts':         {'audio_gen': True, 'tts': True},
    'stt':         {'audio_input': True, 'stt': True},
    'diarization': {'audio_input': True, 'diarization': True},
    'vad':         {'audio_input': True, 'vad': True},
    'embedding':   {'embedding': True},
    'rerank':      {'rerank': True},
    'music':       {'audio_gen': True, 'music_gen': True},
    'image-gen':   {'image_gen': True},
    'video-gen':   {'video_gen': True},
}


def _bounded_hub_call(fn, *args, timeout: float = 5.0, **kwargs):
    """Run one blocking Hub SDK call without blocking the request past timeout.

    ``ThreadPoolExecutor`` as a context manager waits for its worker during
    ``__exit__``.  Calling ``future.result(timeout=5)`` inside that context
    therefore did not bound the request at all when DNS/TCP was stuck.  A
    daemon worker plus a one-item result queue gives the Admin endpoint the
    timeout it promises without adding another download path.
    """
    import queue
    import threading

    result = queue.Queue(maxsize=1)

    def _run():
        try:
            result.put((True, fn(*args, **kwargs)))
        except Exception as exc:
            result.put((False, exc))

    threading.Thread(target=_run, daemon=True,
                     name='nunba-hub-metadata').start()
    try:
        ok, value = result.get(timeout=timeout)
    except queue.Empty as exc:
        raise TimeoutError(f'Hub call timed out after {timeout:g}s') from exc
    if not ok:
        raise value
    return value


def _gguf_install_files(repo_files, requested_file: str = '',
                        file_sizes: dict | None = None,
                        compute_state: dict | None = None,
                        target_dir: str | None = None,
                        is_moe: bool = False) -> dict:
    """Build the llama.cpp file mapping from a verified Hub manifest.

    The Hub installer already obtains this manifest before it registers a
    catalog row.  Keeping the GGUF selection here means a model discovered
    through the Admin UI has exactly the same ``files`` contract as a manually
    registered model: a weight filename and, when published, its projector.
    ``requested_file`` is deliberately constrained to the manifest; it is an
    override for an operator who knows which quant they need, never an
    unchecked URL or filename.
    """
    ggufs = sorted(
        f for f in repo_files
        if f.lower().endswith('.gguf')
    )
    if not ggufs:
        return {}

    projectors = [
        f for f in ggufs
        if 'mmproj' in f.lower() or 'projector' in f.lower()
    ]
    weights = [f for f in ggufs if f not in projectors]
    if not weights:
        return {}
    file_sizes = file_sizes or {}
    from models.catalog import gguf_fits_gpu, llama_gguf_compute_requirements
    # Select the projector once and use that same file for fit accounting and
    # the loader mapping.  Summing every published projector variant can
    # falsely reject a model even though only one projector is downloaded.
    projector = next(
        (f for f in projectors if 'bf16' in f.lower()),
        projectors[0] if projectors else None,
    )

    def _fits_compute(path: str) -> bool:
        """Use the orchestrator's existing compute snapshot and Nunba's
        existing storage directory.  Unknown Hub metadata never invents a
        claim: the loader will still perform its canonical final fit check."""
        size = float(file_sizes.get(path, 0) or 0)
        if size <= 0 or not compute_state:
            return True
        size_gb = size / (1024 ** 3)
        projector_bytes = float(file_sizes.get(projector, 0) or 0)
        required_disk = size + projector_bytes
        try:
            from pathlib import Path

            from core.platform_paths import free_bytes

            from llama.llama_installer import LlamaInstaller
            target_storage = Path(target_dir).expanduser().resolve() if target_dir else LlamaInstaller().models_dir
            # free_bytes measures the folder's nearest existing parent: the
            # models folder is made by the download, not before it.
            if free_bytes(target_storage) < required_disk:
                return False
        except Exception as exc:
            raise ValueError(
                'could not inspect the configured Nunba model-storage volume'
            ) from exc
        vram, ram = llama_gguf_compute_requirements(size_gb)
        free_ram = float(compute_state.get('ram_free_gb', 0) or 0)
        ram_ok = free_ram >= ram
        free_vram = float(compute_state.get('vram_free_gb', 0) or 0)
        # THE SAME function the SELECTOR asks
        # (model_catalog.gguf_fits_gpu), so install and selection cannot
        # drift apart.  They used to be two hand-written rules and they
        # disagreed: Tiel-Coder-35B-A3B at 4.7 GB free VRAM / 21.4 GB free
        # RAM was refused here while the selector answered 'gpu' -- this
        # path declining to fetch the model that path would pick.
        #
        # Only `whole_need_gb` is passed because the model is NOT
        # downloaded: its expert/non-expert split is unknowable until the
        # file exists, so a MoE is judged on the COMBINED budget, which is
        # the "fits" figure a GGUF publisher quotes.  That is deliberately
        # more conservative than the measured rule the selector uses later
        # (28.6 GB demanded against a true 3.4 + 18.6) and erring this way
        # picks a smaller quant rather than a model that will not run.
        #
        # A DENSE model gets no combined arm at all -- it touches every
        # parameter on every token, so spilling it to RAM costs a PCIe
        # round trip per token.
        if gguf_fits_gpu(free_vram, free_ram,
                         gpu_available=bool(compute_state.get('gpu_available')),
                         moe=is_moe, whole_need_gb=vram):
            return True
        # GGUF is CPU-capable.  A GPU improves placement and throughput, but a
        # machine with sufficient system RAM must not be rejected merely
        # because CUDA/Metal is unavailable.
        return ram_ok

    if requested_file:
        if requested_file not in weights:
            raise ValueError(
                'gguf_file must name a non-projector GGUF published by the repo'
            )
        if not _fits_compute(requested_file):
            raise ValueError(
                'the selected GGUF does not fit the available VRAM, RAM, or '
                'configured Nunba model-storage volume'
            )
        model = requested_file
    else:
        # Prefer the highest-quality practical llama.cpp quant that fits the
        # canonical compute/storage snapshot.  Bonsai 2 falls through to its
        # ternary PQ2_0 when larger conventional quants are absent or do not
        # fit.  An operator can still select a manifest member explicitly.
        # Ordered by bit width first, then by variant within a width --
        # _XL (unsloth dynamic) > _M > _S > _0 -- which is the ordering the
        # publishers' own guidance uses.
        #
        # The list used to stop at the older spellings (q8_0, q6_k, q5_k_m,
        # q4_k_m, q4_k_s, q3_k_m, q3_k_s, q2_k). Against a modern repo that
        # publishes Q4_K_XL / IQ4_XS / Q8_K_XL, the ONLY marker that matched
        # anything was `q2_k`, via Q2_K_XL -- so the picker chose the tier
        # that repo's own card calls "THE LAST RESORT ... struggles with
        # agentic coding", on a machine with room for the 4-bit tiers.
        # Every IQ and _XL quant was invisible to it.
        preference = (
            'q8_k_xl', 'q8_0',
            'q6_k_xl', 'q6_k',
            'q5_k_xl', 'q5_k_m', 'q5_k_s', 'q5_0',
            'q4_k_xl', 'q4_k_m', 'q4_k_s', 'q4_0',
            'iq4_xs', 'iq4_nl',
            # pq2_0 sits ABOVE the 3-bit quants on purpose -- see the Bonsai 2
            # note above.  It is ternary, so bit width alone would bury it down
            # with q2_k, and an earlier pass of mine did exactly that: it was
            # moved from index 8 to index 19, which flipped a Bonsai 2 repo
            # publishing both PQ2_0 and Q3_K_M from PQ2_0 to Q3_K_M.  The 4-bit
            # additions above it are a genuine improvement on it; everything
            # below is not.
            'pq2_0',
            'q3_k_xl', 'q3_k_m', 'q3_k_s',
            'iq3_m', 'iq3_xxs',
            'q2_k_xl', 'q2_k',
            'iq2_m', 'iq2_xxs',
            'q2_0', 'ptq1_0', 'iq1_m', 'iq1_s',
        )
        lowered = {f: f.lower() for f in weights}
        candidates = [
            f for marker in preference for f in weights if marker in lowered[f]
        ] + [f for f in weights if f not in {
            f for marker in preference for f in weights if marker in lowered[f]
        }]
        model = next((f for f in candidates if _fits_compute(f)), None)
        if model is None:
            raise ValueError(
                'no published GGUF fits the available VRAM, RAM, and '
                'configured Nunba model-storage volume'
            )

    files = {'model': model}
    if projector:
        # The highest-fidelity projector is still far smaller than the model
        # and is the safe default; a model without a projector remains a text
        # model rather than being falsely advertised as vision-capable.
        files['mmproj'] = projector
        files['mmproj_source'] = projector
    return files


def _normalize_hf_id(raw: str) -> str:
    """NFKC-normalize + reject non-ASCII hf_ids to defeat Unicode
    homoglyph attacks.  `aí4bharat/indic-parler-tts` (Latin Small I
    With Acute, U+00ED) looks identical to `ai4bharat/...` but resolves
    to an attacker-controlled repo."""
    import unicodedata
    cleaned = unicodedata.normalize('NFKC', raw).strip()
    if any(ord(c) > 0x7F for c in cleaned):
        raise ValueError(
            f"hf_id must be ASCII only (non-ASCII char detected — "
            f"possible homoglyph attack): {cleaned!r}",
        )
    return cleaned


@app.route('/api/admin/models/peer-offers', methods=['GET'])
def admin_models_peer_offers():
    """Models an admitted hive peer has installed that this node does not.

    The fleet half of the Model Management page: someone on another
    machine installed a model, their node announced it, and it shows up
    here so the same work is not repeated per machine. Each row carries
    the peer's URL plus the facts its node MEASURED from the artifact --
    moe / experts_used / mtp come from read_gguf_facts() on the real
    file, so the decision to spend 21 GB is made on measurements rather
    than a description.

    Read-only. An offer is a pointer: installing one goes through
    /hub/install like any other model, which re-derives every compute
    number locally rather than trusting what a peer said.

    Query params:
      type:     (optional) model_type filter — 'llm', 'tts', ...
      all:      '1' to include models already in the local catalog
    """
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        from integrations.service_tools.model_mesh import peer_offers
    except ImportError as e:
        return jsonify({'success': False, 'error': f'mesh unavailable: {e}',
                        'offers': []}), 503
    try:
        offers = peer_offers(
            model_type=(request.args.get('type') or '').strip() or None,
            exclude_local=request.args.get('all') != '1')
        return jsonify({'success': True, 'offers': offers,
                        'count': len(offers)})
    except Exception as e:
        logging.info(f"[peer-offers] listing failed: {e}")
        return jsonify({'success': False, 'error': str(e),
                        'offers': []}), 500


@app.route('/api/admin/models/hub/search', methods=['GET'])
def admin_models_hub_search():
    """Search HuggingFace Hub by Nunba task category.

    Query params:
      category:   llm|draft|vision|caption|tts|stt|diarization|vad|embedding|...
      lang:       (optional) ISO code to filter — e.g. 'ta', 'hi', 'zh'
      sort:       downloads (default) | trending-score | likes
      limit:      (default 20, max 50)
      search:     (optional) substring to match in model id

    Returns top N models from HF Hub matching the filter.
    """
    # Local-only — avoid letting remote callers enumerate/recon via this
    # endpoint (same policy as /hub/install).  Previously unauthenticated.
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        from huggingface_hub import list_models
    except ImportError:
        return jsonify({"error": "huggingface_hub not installed"}), 503
    try:
        category = (request.args.get('category') or 'llm').lower()
        filt = _HUB_CATEGORY_FILTERS.get(category)
        if not filt:
            return jsonify({
                "error": "unknown category",
                "valid": sorted(_HUB_CATEGORY_FILTERS.keys()),
            }), 400
        lang = request.args.get('lang')
        sort_by = request.args.get('sort', 'downloads')
        if sort_by not in ('downloads', 'trending-score', 'likes'):
            sort_by = 'downloads'
        try:
            limit = max(1, min(50, int(request.args.get('limit', 20))))
        except ValueError:
            limit = 20
        search = request.args.get('search')

        kwargs = {
            'sort': sort_by,
            'limit': limit,
            'full': False,
        }
        if filt.get('pipeline_tag'):
            kwargs['pipeline_tag'] = filt['pipeline_tag']
        if search:
            kwargs['search'] = search

        # ── huggingface_hub compat shim ──
        # HF < 1.0 exposed dedicated per-facet kwargs (library=, language=,
        # tags=, task=) AND a `direction=-1` for descending sort.  HF >= 1.0
        # (bundled version in Nunba python-embed as of 2026-04-20 is 1.4.1)
        # removed all of them: per-facet kwargs consolidated into a single
        # `filter=` parameter (str | Iterable[str]); `direction` removed
        # entirely (HF 1.x sorts descending by default for download/like
        # metrics, ascending for time-based).  Passing any of these to the
        # new API raises ``TypeError: `HfApi.list_models() got an unexpected
        # keyword argument 'X'``.  Detect the installed API via
        # ``inspect.signature`` and route each kwarg through whichever
        # channel the installed version accepts.
        import inspect as _insp
        _lm_params = _insp.signature(list_models).parameters
        _supports_library_kw = 'library' in _lm_params
        _supports_language_kw = 'language' in _lm_params
        _supports_filter_kw = 'filter' in _lm_params
        _supports_direction_kw = 'direction' in _lm_params

        # Add `direction` only if the installed HF supports it.  HF 1.x
        # already sorts descending for download/likes by default.
        if _supports_direction_kw:
            kwargs['direction'] = -1

        _filter_terms: list = []
        if filt.get('library'):
            lib_val = filt['library']
            if _supports_library_kw:
                kwargs['library'] = lib_val
            elif _supports_filter_kw:
                if isinstance(lib_val, (list, tuple)):
                    _filter_terms.extend(lib_val)
                else:
                    _filter_terms.append(lib_val)

        if lang:
            if _supports_language_kw:
                kwargs['language'] = lang
            elif _supports_filter_kw:
                _filter_terms.append(lang)

        if _filter_terms and _supports_filter_kw:
            # Pass as single str when only one term (HF 1.x accepts both
            # str and Iterable[str], but str avoids a potential wrapper
            # round-trip for the common case).
            kwargs['filter'] = _filter_terms[0] if len(_filter_terms) == 1 else _filter_terms

        models = list(list_models(**kwargs))
        # Build minimal payload — don't leak full HF metadata blobs
        results = []
        for m in models:
            results.append({
                'id': m.id,
                'author': getattr(m, 'author', None),
                'downloads': getattr(m, 'downloads', 0) or 0,
                'likes': getattr(m, 'likes', 0) or 0,
                'pipeline_tag': getattr(m, 'pipeline_tag', None),
                'library_name': getattr(m, 'library_name', None),
                'tags': list(getattr(m, 'tags', []) or [])[:10],
                'created_at': getattr(m, 'created_at', None).isoformat()
                    if getattr(m, 'created_at', None) else None,
                'last_modified': getattr(m, 'last_modified', None).isoformat()
                    if getattr(m, 'last_modified', None) else None,
            })
        return jsonify({
            'category': category,
            'lang': lang,
            'count': len(results),
            'results': results,
        })
    except Exception as e:
        logging.warning(f"HF Hub search failed: {e}")
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/models/hub/install', methods=['POST'])
def admin_models_hub_install():
    """Register a HuggingFace model into the Nunba catalog + download.

    Body: {
      hf_id: 'org/model-name',         # required
      category: 'tts',                 # required — drives model_type mapping
      purposes: ['tts', 'main'],       # optional — auto-assign in catalog
      name: 'Friendly display name',   # optional — defaults to hf_id tail
      languages: ['en', 'ta'],         # optional — lang_priority hint
    }
    """
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        from models.catalog import ModelEntry, get_catalog
        from models.orchestrator import get_orchestrator
        data = request.get_json(silent=True) or {}
        # Accept both `hf_id` (Nunba native) and `repo_id` (HuggingFace
        # native, also what e2e probes use).  `hf_id` wins if both set.
        raw_hf_id = (data.get('hf_id') or data.get('repo_id') or '').strip()
        category = (data.get('category') or '').lower().strip()
        confirm_unverified = bool(data.get('confirm_unverified'))
        if not raw_hf_id or '/' not in raw_hf_id:
            return jsonify({"error": "hf_id must be 'org/name'"}), 400
        # ── Homoglyph / Unicode defense ──
        try:
            hf_id = _normalize_hf_id(raw_hf_id)
        except ValueError as ve:
            return jsonify({"error": str(ve)}), 400
        if category not in _HUB_CATEGORY_FILTERS:
            return jsonify({
                "error": "unknown category",
                "valid": sorted(_HUB_CATEGORY_FILTERS.keys()),
            }), 400

        # ── Trusted-org gate ──
        # Unknown orgs are allowed ONLY if the user explicitly confirms
        # they understand the supply-chain risk.  Frontend shows a red
        # "unverified publisher" banner and collects the checkbox.
        # Allowlist is now runtime-editable via /api/admin/hub/allowlist
        # so enterprise tenants can add internal orgs without a release.
        from core.hub_allowlist import get_allowlist
        _allowlist = get_allowlist()
        org = hf_id.split('/', 1)[0]
        if not _allowlist.is_trusted(org) and not confirm_unverified:
            return jsonify({
                "error": "unverified_org",
                "message": (
                    f"'{org}' is not in the trusted-publisher list. "
                    f"If you've verified the author and repo are legitimate, "
                    f"resubmit with confirm_unverified=true."
                ),
                "trusted_orgs": sorted(e['org'] for e in _allowlist.list()),
            }), 403

        # ── Safetensors-only gate ──
        # Reject repos whose weights are ONLY in pickle/.bin format —
        # `torch.load()` on a malicious pickle achieves arbitrary code
        # execution in the Nunba process (full user token).  If a repo
        # has both .safetensors and .bin, safetensors is preferred and
        # we accept.  If only .bin/.pt/.pkl, refuse.
        #
        # `list_repo_files` is a blocking HTTPS call with NO explicit
        # timeout in huggingface_hub (defaults to ~10s connect + TCP
        # stall up to 75s).  Running it directly on the Flask thread
        # can hang an admin worker for up to a minute on a network
        # blip.  Use the shared bounded Hub-call wrapper and fail the admin
        # request with 504 instead of stalling.
        try:
            from huggingface_hub import list_repo_files
            try:
                _files = set(_bounded_hub_call(
                    list_repo_files, hf_id, timeout=5.0))
            except TimeoutError:
                return jsonify({
                    "error": "hf_timeout",
                    "message": "HuggingFace Hub file listing timed out "
                               "after 5s — retry when network is stable",
                }), 504
            _file_sizes = {}
            # Bound here, not only inside the GGUF branch below: the tag
            # read further down runs for every repo, and a non-GGUF one
            # (a safetensors TTS model, say) would otherwise hit a
            # NameError on a path that works today.
            _info = None
            if any(f.lower().endswith('.gguf') for f in _files):
                # The file tree has the byte counts that let the existing
                # orchestrator snapshot reject a quant that cannot fit before
                # download.  Keep this bounded just like list_repo_files.
                from huggingface_hub import HfApi
                try:
                    _info = _bounded_hub_call(
                        HfApi().model_info, hf_id, files_metadata=True,
                        timeout=5.0)
                except TimeoutError:
                    return jsonify({
                        'error': 'hf_timeout',
                        'message': 'HuggingFace file metadata timed out after 5s',
                    }), 504
                _file_sizes = {
                    getattr(f, 'rfilename', ''): int(getattr(f, 'size', 0) or 0)
                    for f in (getattr(_info, 'siblings', None) or [])
                }
            _has_safetensors = any(
                f.endswith('.safetensors') for f in _files
            )
            _has_gguf = any(f.lower().endswith('.gguf') for f in _files)
            _risky = {
                f for f in _files
                if f.endswith(('.bin', '.pt', '.pkl', '.pickle', '.ckpt'))
            }
            if _risky and not (_has_safetensors or _has_gguf):
                return jsonify({
                    "error": "unsafe_weights_format",
                    "message": (
                        "This repo ships weights only in pickle format "
                        "(.bin/.pt/.pkl/.ckpt).  Loading these executes "
                        "arbitrary code.  Nunba requires a .safetensors "
                        "variant."
                    ),
                    "found_files": sorted(_risky)[:10],
                }), 415
        except Exception as _fe:
            # If list_repo_files fails (private repo, network), fail
            # closed — do not silently bypass the gate.
            return jsonify({
                "error": "file_probe_failed",
                "message": f"could not verify repo contents: {_fe}",
            }), 502

        # A GGUF repository needs a concrete model and (when present) a
        # projector filename.  The manifest above is the authoritative source
        # for both, so this follows the same files contract as the manual
        # Admin form instead of registering an unloadable generic Hub row.
        custom_dl_dir = (data.get('download_dir') or '').strip() or None
        try:
            _compute_state = get_orchestrator()._get_compute_state()
            # Whether this is a mixture of experts decides whether the
            # experts may live in system RAM, and so which quants fit.
            # Before download the artifact cannot be read, so the Hub tags
            # are the only signal there is -- publishers tag these
            # ('moe', 'qwen35moe'). It is a HINT and is treated as one: it
            # only ever WIDENS what is offered, the download still has to
            # fit the storage volume, and read_gguf_facts measures the
            # truth from the file afterwards and corrects the row.
            _tags = {str(t).lower() for t in (getattr(_info, 'tags', None)
                                              or [])}
            _is_moe = any('moe' in t for t in _tags)
            _llama_files = _gguf_install_files(
                _files, (data.get('gguf_file') or '').strip(),
                _file_sizes, _compute_state, target_dir=custom_dl_dir,
                is_moe=_is_moe)
        except ValueError as _file_error:
            return jsonify({'error': str(_file_error)}), 400
        _is_llama_gguf = bool(_llama_files)
        _model_gb = round(
            float(_file_sizes.get(_llama_files.get('model', ''), 0) or 0)
            / (1024 ** 3), 2) if _is_llama_gguf else 0.0
        if _is_llama_gguf and _model_gb <= 0:
            return jsonify({
                'error': 'hf_metadata_missing',
                'message': 'HuggingFace did not provide the selected GGUF size; '
                           'Nunba cannot verify VRAM, RAM, and storage fit',
            }), 502
        from models.catalog import llama_gguf_compute_requirements
        _vram_gb, _ram_gb = llama_gguf_compute_requirements(_model_gb)
        _disk_gb = round(sum(
            float(_file_sizes.get(f, 0) or 0)
            for f in set(_llama_files.values())
            if f in _file_sizes
        ) / (1024 ** 3), 2) if _is_llama_gguf else 0.0

        # Category → model_type mapping for catalog registration
        type_map = {
            'llm': 'llm', 'draft': 'llm',
            'vision': 'mllm', 'caption': 'vlm', 'grounding': 'vlm', 'ocr': 'vlm',
            'tts': 'tts', 'stt': 'stt',
            'diarization': 'audio', 'vad': 'audio',
            'embedding': 'embedding', 'rerank': 'embedding',
            'music': 'audio-gen', 'image-gen': 'image-gen',
            'video-gen': 'video-gen', 'translate': 'llm',
        }
        model_type = 'llm' if _is_llama_gguf else type_map.get(category, 'llm')

        # Synthesize catalog entry.  Use a safe id: strip org prefix + sanitize.
        safe_id = f"{category}-" + hf_id.split('/', 1)[1].lower().replace('_', '-').replace('.', '-')
        catalog = get_catalog()

        # Synthesize catalog entry.  Use a safe id: strip org prefix + sanitize.
        safe_id = f"{category}-" + hf_id.split('/', 1)[1].lower().replace('_', '-').replace('.', '-')
        catalog = get_catalog()
        if catalog.get(safe_id):
            return jsonify({"error": f"already registered as '{safe_id}'"}), 409

        # Seed capability dict from the user-chosen category so
        # capability-gated routing (`select_best(require_capability=…)`)
        # can actually pick this HF install.  Without this the entry
        # would register with `capabilities={}` and be invisible to
        # every capability-specific task.
        _seeded_caps = dict(_CATEGORY_CAPABILITIES.get(category, {}))
        if _is_llama_gguf:
            _seeded_caps.update({
                'chat': True,
                'has_vision': 'mmproj' in _llama_files,
                'vision': 'mmproj' in _llama_files,
            })
        # Source-tag marks the entry as "not yet runtime-proven"; the
        # background validate probe will flip `install_validated` to
        # True once `loader.load()` succeeds.  Until then, the
        # dispatcher capability gate treats the entry with caution.
        _seeded_caps['install_validated'] = False

        entry_dict = {
            'id': safe_id,
            'name': data.get('name') or hf_id.rsplit('/', 1)[-1],
            'model_type': model_type,
            # ModelEntry's canonical fields.  The old provider/hf_repo keys
            # are ignored by ModelEntry.from_dict(), which produced a row that
            # looked installed but had no repository or loader files.
            'repo_id': hf_id,
            'backend': 'llama.cpp' if _is_llama_gguf else 'torch',
            'files': _llama_files,
            'disk_gb': _disk_gb,
            'enabled': True,
            'purposes': [p for p in (data.get('purposes') or []) if p in catalog.ALL_PURPOSES],
            'languages': data.get('languages') or [],
            'language_priority': {
                language: index
                for index, language in enumerate(data.get('languages') or [])
            },
            'capabilities': _seeded_caps,
            'source': 'hub-install',
        }
        if custom_dl_dir:
            _llama_files['local_dir'] = custom_dl_dir
            entry_dict['download_dir'] = custom_dl_dir
        if _is_llama_gguf:
            entry_dict.update({
                'vram_gb': _vram_gb,
                'ram_gb': _ram_gb,
                'supports_gpu': True,
                'supports_cpu': True,
                # LlamaLoader currently maps cpu_offload to CPU mode; do not
                # claim hybrid placement until that canonical loader supports
                # and validates it.
                'supports_cpu_offload': False,
                'cpu_offload_method': 'none',
            })
        entry = ModelEntry.from_dict(entry_dict)
        problems = entry.validate()
        if problems:
            return jsonify({
                'error': 'invalid model entry',
                'problems': problems,
            }), 400
        catalog.register(entry)

        # Trigger background download so user sees progress in UI.
        import threading
        import time
        _download_progress[safe_id] = {
            'status': 'downloading', 'percent': 0,
            'message': f'Downloading {hf_id}...', 'started_at': time.time(),
        }
        def _bg():
            try:
                get_orchestrator().download(safe_id)
                # ── Runtime validation probe ────────────────────────
                # Until this point the install is merely "bytes landed
                # on disk".  Actually load() the model so we can prove
                # it works *before* a real user-facing request depends
                # on it.  Success flips capabilities['install_validated']
                # so the dispatcher capability gate will start routing
                # to it.  Failure leaves install_validated=False and
                # records the reason — the model stays in the catalog
                # but dispatch refuses it.
                validated = False
                validate_reason = ''
                try:
                    _entry = get_orchestrator().load(safe_id)
                    if _entry is not None:
                        # ── Capability probe ────────────────────────
                        # Beyond "subprocess started", actually send a
                        # canned modality-specific input and require a
                        # plausible response before claiming validated.
                        # VLMLoader.validate → 32×32 JPEG caption,
                        # TTSLoader.validate → synth a fixed phrase,
                        # STTLoader.validate → transcribe TTS output,
                        # LlamaLoader.validate → canned prompt complete.
                        # Default base returns (True, 'no probe defined')
                        # so loaders without an override don't gate.
                        _cap_ok, _cap_reason = True, 'no probe'
                        try:
                            _orch = get_orchestrator()
                            _loader = _orch._loaders.get(_entry.model_type)
                            if _loader is not None:
                                _cap_ok, _cap_reason = _loader.validate(_entry)
                        except Exception as _ve:
                            _cap_ok = False
                            _cap_reason = f'validate() raised: {_ve}'

                        if _cap_ok:
                            validated = True
                            validate_reason = _cap_reason
                            try:
                                from models.catalog import get_catalog as _get_cat
                                _e = _get_cat().get(safe_id)
                                if _e is not None:
                                    _e.capabilities['install_validated'] = True
                            except Exception as _ce:
                                logging.debug(
                                    f"[hub-install] capability flip skipped: {_ce}")
                            # ── Tell the hive ───────────────────────
                            # A model one person installed is a fact the
                            # other nodes can use, so the fleet stops
                            # rediscovering the same models one machine
                            # at a time.  Announced only HERE, after the
                            # load + capability probe passed: an advert
                            # is a claim this node can serve the model,
                            # and an unproven install cannot honour it.
                            # Peers cache the offer and surface it on
                            # their own Model Management page; nothing
                            # downloads without someone asking for it.
                            try:
                                from integrations.service_tools.model_mesh import announce_model_available
                                announce_model_available(safe_id)
                            except Exception as _me:
                                logging.debug(
                                    f"[hub-install] mesh announce skipped: {_me}")
                        else:
                            validate_reason = f'capability probe failed: {_cap_reason}'
                            logging.info(
                                f"[hub-install] {safe_id} loaded but "
                                f"capability probe failed: {_cap_reason}")
                    else:
                        validate_reason = 'loader returned None'
                except Exception as _le:
                    validate_reason = str(_le)
                    logging.info(
                        f"[hub-install] runtime validation failed "
                        f"for {safe_id}: {_le}")

                # ── Optional hive benchmark challenge ───────────────
                # If the HiveBenchmarkProver knows a baseline for this
                # model family, fire a CHALLENGE run in the background.
                # The prover compares hive output against KNOWN_BASELINES
                # and publishes results on 'hive.benchmark.challenge'.
                # Best-effort, non-blocking — most HF models won't have
                # a baseline and that's fine (the install is still
                # validated by the load probe above).
                if validated:
                    try:
                        from integrations.agent_engine.hive_benchmark_prover import (
                            KNOWN_BASELINES,
                            get_benchmark_prover,
                        )
                        _baselines = KNOWN_BASELINES.get(safe_id) or {}
                        if _baselines:
                            _bench = next(iter(_baselines.keys()))
                            _p = get_benchmark_prover()
                            threading.Thread(
                                target=lambda: _p.challenge(safe_id, _bench),
                                name=f'hub-challenge-{safe_id}',
                                daemon=True,
                            ).start()
                    except Exception as _pe:
                        logging.debug(
                            f"[hub-install] prover challenge skipped: {_pe}")

                _download_progress[safe_id] = {
                    'status': 'complete', 'percent': 100,
                    'message': 'Downloaded + validated' if validated
                               else f'Downloaded (unvalidated: {validate_reason})',
                    'validated': validated,
                    'validate_reason': validate_reason,
                    'started_at': _download_progress[safe_id]['started_at'],
                }

                # ── Clear persisted TTS demotions on a successful TTS
                # install. Reinstalling a previously-demoted engine
                # (e.g. user re-downloaded missing weights) should give
                # the ladder a fresh chance instead of waiting for the
                # 7-day TTL. Cleared globally because hf_id → BACKEND_*
                # mapping is fuzzy and the user's intent ("I just
                # repaired TTS") covers the whole TTS subsystem anyway.
                if validated and category == 'tts':
                    try:
                        from tts.tts_engine import TTSEngine
                        TTSEngine.clear_persisted_demotions()
                    except Exception as _ce:
                        logging.debug(
                            f"[hub-install] TTS demotion clear skipped: {_ce}")
            except Exception as e:
                _download_progress[safe_id] = {
                    'status': 'error', 'percent': 0,
                    'message': str(e), 'started_at': _download_progress[safe_id]['started_at'],
                }
        threading.Thread(target=_bg, name=f'hub-dl-{safe_id}', daemon=True).start()

        return jsonify({
            'success': True,
            'model_id': safe_id,
            'hf_repo': hf_id,
            'download_started': True,
        })
    except Exception as e:
        logging.warning(f"HF Hub install failed: {e}")
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/models/manifest/export', methods=['GET'])
def admin_models_manifest_export():
    """Export the user's hub-installed model set as a portable manifest.

    Today each user manually installs models one-by-one via the HF hub
    UI — there's no way to reproduce "my working model set" on another
    machine.  This endpoint serialises every catalog entry whose
    `source == 'hub-install'` into a JSON blob that admin_models_manifest_import
    can replay.  Seeded presets and manually-registered entries are
    intentionally excluded (they reproduce via the app version, not
    via a manifest).

    Response shape:
        {
          "manifest_version": 1,
          "exported_at": "<iso>",
          "entries": [
            {"hf_id": "...", "category": "...", "purposes": [...],
             "languages": [...], "name": "..."},
            ...
          ]
        }
    """
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        from datetime import datetime as _dt

        from models.catalog import get_catalog
        catalog = get_catalog()
        entries = []
        for entry in catalog.list_all():
            if getattr(entry, 'source', '') != 'hub-install':
                continue
            entries.append({
                'hf_id': getattr(entry, 'hf_repo', '') or '',
                # Derive category back from safe_id prefix (e.g. 'tts-…')
                # or fall back to model_type.
                'category': (entry.id.split('-', 1)[0]
                             if '-' in entry.id
                             else entry.model_type),
                'name': entry.name,
                'purposes': list(entry.purposes or []),
                'languages': list(entry.languages or []),
            })
        return jsonify({
            'manifest_version': 1,
            'exported_at': _dt.utcnow().isoformat() + 'Z',
            'entries': entries,
        })
    except Exception as e:
        logging.warning(f"manifest export failed: {e}")
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/models/manifest/import', methods=['POST'])
def admin_models_manifest_import():
    """Replay a manifest produced by /manifest/export on this machine.

    For each entry, re-run the existing admin_models_hub_install flow
    so every one of the 4 supply-chain gates is applied fresh (trusted
    org / safetensors / homoglyph / file-probe) — there is NO bypass.
    This guarantees that a manifest from a malicious peer cannot
    smuggle in an unverified repo just because it's in "import" mode.

    Body: {"manifest": {manifest_version, entries: [...]},
           "confirm_unverified": bool  # passed through to each install}

    Response:
        {success, attempted: N, succeeded: [...], failed: [{hf_id, reason}, ...]}
    """
    if not _is_local_request():
        return jsonify({"error": "local only"}), 403
    try:
        body = request.get_json(silent=True) or {}
        manifest = body.get('manifest') or {}
        entries = manifest.get('entries') or []
        confirm_unverified = bool(body.get('confirm_unverified'))
        if not isinstance(entries, list) or not entries:
            return jsonify({"error": "manifest.entries must be a non-empty list"}), 400

        # Re-dispatch each entry through admin_models_hub_install via
        # Flask's test_client so all gates fire identically — no
        # duplicated gate logic, no parallel code path.
        succeeded = []
        failed = []
        with app.test_client() as client:
            for e in entries:
                hf_id = (e.get('hf_id') or '').strip()
                category = (e.get('category') or '').lower().strip()
                if not hf_id or not category:
                    failed.append({'hf_id': hf_id, 'reason': 'missing hf_id/category'})
                    continue
                payload = {
                    'hf_id': hf_id,
                    'category': category,
                    'name': e.get('name'),
                    'purposes': e.get('purposes') or [],
                    'languages': e.get('languages') or [],
                    'confirm_unverified': confirm_unverified,
                }
                # test_client hits the live route — preserves every
                # gate (trusted-org, safetensors, homoglyph, file-probe,
                # capability seeding, load probe, optional challenge).
                # No forwarded address: this route already refused any
                # caller that is not this machine (_is_local_request above),
                # and the test client's own socket is loopback.  Forwarding
                # a claimed address here could only turn a failed lookup
                # into a loopback claim (review of the F3 consolidation).
                r = client.post(
                    '/api/admin/models/hub/install',
                    json=payload,
                )
                if r.status_code == 200:
                    succeeded.append(hf_id)
                else:
                    try:
                        err = r.get_json() or {}
                    except Exception:
                        err = {}
                    failed.append({
                        'hf_id': hf_id,
                        'status': r.status_code,
                        'reason': err.get('error') or err.get('message') or 'install failed',
                    })
        return jsonify({
            'success': True,
            'attempted': len(entries),
            'succeeded': succeeded,
            'failed': failed,
        })
    except Exception as e:
        logging.warning(f"manifest import failed: {e}")
        return jsonify({"error": str(e)}), 500


# ═══════════════════════════════════════════════════════════════════════
# Provider Management Admin API  (/api/admin/providers/*)
# Exposes HARTOS ProviderRegistry + Gateway + EfficiencyMatrix
#
# Every endpoint below routes the "is the provider integration actually
# loaded?" check through core.optional_import so silent failures (missing
# openai / anthropic wheel, bad import chain, stale python-embed snapshot)
# land in /api/admin/diag/degradations.  Previously each endpoint had an
# inline `except ImportError: return 503` that swallowed the reason —
# operators had no way to tell "is my OpenAI key wrong" apart from "did
# the openai wheel fail to install in the frozen build".  The helpers
# below return (module, None) on success or (None, 503_response) on
# failure; caller unpacks and either short-circuits or proceeds.
# ═══════════════════════════════════════════════════════════════════════

def _providers_registry():
    """Resolve integrations.providers.registry via optional_import.

    Returns:
        (module, None) on success so caller can call mod.get_registry().
        (None, (jsonify(...), 503)) on import failure — caller returns
        the tuple directly so Flask emits the 503 and the degradation is
        recorded in /api/admin/diag/degradations.
    """
    from core.optional_import import optional_import
    mod = optional_import(
        'integrations.providers.registry',
        reason='Provider admin API — registry CRUD',
    )
    if mod is None:
        return None, (jsonify({'error': 'Provider gateway not available'}), 503)
    return mod, None


def _providers_gateway():
    """Resolve integrations.providers.gateway via optional_import (same
    contract as _providers_registry — see its docstring)."""
    from core.optional_import import optional_import
    mod = optional_import(
        'integrations.providers.gateway',
        reason='Provider admin API — runtime dispatch / stats',
    )
    if mod is None:
        return None, (jsonify({'error': 'Provider gateway not available'}), 503)
    return mod, None


def _providers_matrix():
    """Resolve integrations.providers.efficiency_matrix via optional_import
    (same contract as _providers_registry)."""
    from core.optional_import import optional_import
    mod = optional_import(
        'integrations.providers.efficiency_matrix',
        reason='Provider admin API — efficiency leaderboard',
    )
    if mod is None:
        return None, (jsonify({'error': 'Efficiency matrix not available'}), 503)
    return mod, None


def _wamp_mod():
    """Resolve the embedded wamp_router module via optional_import.

    Same (module, None) / (None, error_response) contract as the provider
    helpers.  Routes a failed wamp_router import (missing file, port-
    conflict during module-init, circular import) into the degradations
    registry — previously every WAMP HTTP bridge / status / ticket call
    would silently 503 with no operator signal.
    """
    from core.optional_import import optional_import
    mod = optional_import(
        'wamp_router',
        reason='Embedded WAMP v2 router (realtime push bridge)',
    )
    if mod is None:
        return None, (jsonify({'error': 'WAMP router not available'}), 503)
    return mod, None


@app.route('/api/admin/providers', methods=['GET'])
def admin_providers_list():
    """List all providers with status, model count, and capabilities."""
    mod, err = _providers_registry()
    if err:
        return err
    try:
        reg = mod.get_registry()
        category = request.args.get('category', '')
        ptype = request.args.get('type', '')  # api, affiliate, local

        providers = reg.list_all()
        if category:
            providers = [p for p in providers if category in p.categories]
        if ptype:
            providers = [p for p in providers if p.provider_type == ptype]

        result = []
        for p in providers:
            result.append({
                'id': p.id,
                'name': p.name,
                'provider_type': p.provider_type,
                'url': p.url,
                'categories': p.categories,
                'tags': p.tags,
                'model_count': len(p.models),
                'api_key_set': p.has_api_key(),
                'enabled': p.enabled,
                'healthy': p.healthy,
                'commission_pct': p.commission_pct,
                'commission_type': p.commission_type,
                'avg_latency_ms': p.avg_latency_ms,
            })
        return jsonify({'success': True, 'providers': result})
    except Exception as e:
        logging.warning(f"admin_providers_list runtime error: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/admin/providers/<provider_id>', methods=['GET'])
def admin_providers_get(provider_id):
    """Get full provider details including all models and pricing."""
    mod, err = _providers_registry()
    if err:
        return err
    try:
        reg = mod.get_registry()
        p = reg.get(provider_id)
        if not p:
            return jsonify({'error': 'Provider not found'}), 404
        data = p.to_dict()
        data['api_key_set'] = p.has_api_key()
        return jsonify({'success': True, 'provider': data})
    except Exception as e:
        logging.warning(f"admin_providers_get runtime error: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/admin/providers/<provider_id>/api-key', methods=['POST'])
@require_local_or_token_csrf_safe
def admin_providers_set_key(provider_id):
    """Set or update API key for a provider.  Kept by the desktop vault
    through the consent card's writer (chatbot_routes.store_tool_key), so it
    survives a restart; HARTOS reads it through its vault
    (Provider.get_api_key).  Only this machine or the local API token, and
    no browser request from another origin: the app's CORS lets a page on
    an origin like http://localhost.evil.example through the preflight
    (task #272), and a page in the owner's browser posts from 127.0.0.1.
    The body must be JSON (text/plain needs no preflight at all)."""
    mod, err = _providers_registry()
    if err:
        return err
    try:
        data = request.get_json(silent=True)
        api_key = data.get('api_key', '') if isinstance(data, dict) else ''
        if api_key in (None, ''):
            return jsonify({'error': 'api_key required'}), 400
        p = mod.get_registry().get(provider_id)
        if not p or not p.env_key:
            return jsonify({'error': 'Provider not found or no env_key configured'}), 404
        from routes.chatbot_routes import store_tool_key
        body, status = store_tool_key(p.env_key, api_key)
        return jsonify(body), status
    except Exception as e:
        logging.warning(f"admin_providers_set_key runtime error: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/admin/providers/<provider_id>/api-key', methods=['DELETE'])
@require_local_or_token_csrf_safe
def admin_providers_remove_key(provider_id):
    """Remove API key for a provider, behind the same guard as setting it."""
    mod, err = _providers_registry()
    if err:
        return err
    try:
        reg = mod.get_registry()
        p = reg.get(provider_id)
        if not p or not p.env_key:
            return jsonify({'error': 'Provider not found'}), 404
        from desktop.ai_key_vault import AIKeyVault
        AIKeyVault.get_instance().delete_tool_key(p.env_key)
        return jsonify({'success': True})
    except Exception as e:
        logging.warning(f"admin_providers_remove_key runtime error: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/admin/providers/<provider_id>/test', methods=['POST'])
def admin_providers_test(provider_id):
    """Test provider connection with a simple request."""
    mod, err = _providers_gateway()
    if err:
        return err
    try:
        gw = mod.get_gateway()
        result = gw.generate(
            'Say "hello" in one word.',
            model_type='llm',
            provider_id=provider_id,
            max_tokens=10,
            temperature=0,
        )
        return jsonify({
            'success': result.success,
            'content': result.content[:200] if result.content else '',
            'latency_ms': round(result.latency_ms, 1),
            'cost_usd': result.cost_usd,
            'error': result.error,
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/admin/providers/<provider_id>/enable', methods=['POST'])
def admin_providers_enable(provider_id):
    """Enable or disable a provider."""
    mod, err = _providers_registry()
    if err:
        return err
    try:
        data = request.get_json(force=True)
        enabled = data.get('enabled', True)
        reg = mod.get_registry()
        p = reg.get(provider_id)
        if not p:
            return jsonify({'error': 'Provider not found'}), 404
        p.enabled = enabled
        reg.save()
        return jsonify({'success': True, 'enabled': p.enabled})
    except Exception as e:
        logging.warning(f"admin_providers_enable runtime error: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/admin/providers/gateway/stats', methods=['GET'])
def admin_providers_gateway_stats():
    """Get gateway usage stats: total cost, requests, recent activity."""
    mod, err = _providers_gateway()
    if err:
        return err
    try:
        return jsonify({'success': True, **mod.get_gateway().get_stats()})
    except Exception as e:
        logging.warning(f"admin_providers_gateway_stats runtime error: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/admin/providers/efficiency/leaderboard', methods=['GET'])
def admin_providers_leaderboard():
    """Get efficiency leaderboard — ranked by speed, quality, cost."""
    mod, err = _providers_matrix()
    if err:
        return err
    try:
        model_type = request.args.get('model_type', 'llm')
        sort_by = request.args.get('sort_by', 'efficiency')
        matrix = mod.get_matrix()
        entries = matrix.get_leaderboard(model_type, sort_by)
        from dataclasses import asdict
        return jsonify({
            'success': True,
            'leaderboard': [asdict(e) for e in entries[:20]],
            'summary': matrix.get_matrix_summary(),
        })
    except Exception as e:
        logging.warning(f"admin_providers_leaderboard runtime error: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/admin/providers/capabilities', methods=['GET'])
def admin_providers_capabilities():
    """Get capabilities summary: what model types Nunba can serve right now."""
    mod, err = _providers_registry()
    if err:
        return err
    try:
        return jsonify({
            'success': True,
            'capabilities': mod.get_registry().get_capabilities_summary(),
        })
    except Exception as e:
        logging.warning(f"admin_providers_capabilities runtime error: {e}")
        return jsonify({'error': str(e)}), 500


# ═══════════════════════════════════════════════════════════════════════
# Resource Monitor Admin API  (/api/admin/resources/*)
# ═══════════════════════════════════════════════════════════════════════

@app.route('/api/admin/resources/stats', methods=['GET'])
def admin_resources_stats():
    """Get current resource usage: CPU, RAM, GPU, throttle, mode."""
    from core.optional_import import optional_import
    _gov_mod = optional_import(
        'core.resource_governor',
        reason='Resource governor (CPU/RAM throttle, mode controller)',
    )
    if _gov_mod is None:
        return jsonify({'error': 'Resource governor not available'}), 503
    try:
        gov = _gov_mod.get_governor()
        stats = gov.get_stats()
        # Add live system metrics — both psutil (host process metrics) and
        # vram_manager (GPU telemetry) are optional, logged once via the
        # same registry that powers /api/admin/diag/degradations.
        _psutil = optional_import(
            'psutil', reason='Host CPU/RAM live metrics',
        )
        if _psutil is not None:
            stats['cpu_percent'] = _psutil.cpu_percent(interval=None)
            mem = _psutil.virtual_memory()
            stats['ram_used_gb'] = round(mem.used / (1024**3), 1)
            stats['ram_total_gb'] = round(mem.total / (1024**3), 1)
            stats['ram_percent'] = mem.percent
        _vram_mod = optional_import(
            'integrations.service_tools.vram_manager',
            reason='GPU VRAM telemetry (HARTOS service tool)',
        )
        if _vram_mod is not None:
            try:
                stats['gpu'] = _vram_mod.vram_manager.detect_gpu()
            except Exception as ge:
                # The MODULE imported but the live probe failed (driver
                # crash, no CUDA at runtime).  Surface as a soft warning
                # in the response, not a 503 — base stats are still useful.
                stats['gpu_error'] = str(ge)
        return jsonify({'success': True, **stats})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/status', methods=["GET"])
def status():
    response = {
        'status': 'operational',
    }
    # Only expose device_id and log_file to localhost requests (D5 fix)
    if _is_local_request():
        response['device_id'] = DEVICE_ID
        response['log_file'] = args.log_file
    return jsonify(response), 200


# ────────────────────────────────────────────────────────────────
# Coverage helper endpoints (loopback-only, coverage-run only).
#
# These are registered ONLY when the process was launched with
# `coverage run …` (which sets up a Coverage instance as the
# current tracer).  Windows `taskkill /F` bypasses atexit, so the
# only reliable way to collect a `.coverage.*` fragment is an HTTP
# call that flushes + exits in the middle of a Python instruction.
#
# Gated by `NUNBA_COVERAGE_ENABLED=1` in the env AND by
# `_is_local_request()` (loopback only) so these cannot be hit
# from a network peer.
# ────────────────────────────────────────────────────────────────
if os.environ.get('NUNBA_COVERAGE_ENABLED') == '1':
    @app.route('/_debug/coverage/flush', methods=['GET', 'POST'])
    def _cov_flush():  # pragma: no cover — loopback helper
        if not _is_local_request():
            return jsonify({'error': 'loopback only'}), 403
        try:
            import coverage
            cov = coverage.Coverage.current()
            if cov is not None:
                cov.save()
                return jsonify({'ok': True, 'flushed': True})
            return jsonify({'ok': False, 'error': 'no active Coverage instance'}), 500
        except Exception as e:
            return jsonify({'ok': False, 'error': str(e)}), 500

    @app.route('/_debug/coverage/shutdown', methods=['GET', 'POST'])
    def _cov_shutdown():  # pragma: no cover — loopback helper
        if not _is_local_request():
            return jsonify({'error': 'loopback only'}), 403
        try:
            import coverage
            cov = coverage.Coverage.current()
            if cov is not None:
                cov.save()
        except Exception:
            pass
        # Schedule process exit AFTER the HTTP response has flushed.
        # A short Timer avoids killing mid-response and losing the
        # 200 that the client needs to confirm shutdown.
        import threading as _t
        _t.Timer(0.25, lambda: os._exit(0)).start()
        return jsonify({'ok': True, 'shutdown': True})


@app.route('/backend/watchdog', methods=["GET"])
def watchdog_status():
    """Return the LangChain watchdog status."""
    langchain_port = 6777
    process_alive = (
        _langchain_process is not None
        and _langchain_process.poll() is None
    )
    return jsonify({
        'watchdog_active': _watchdog_restart_count < _WATCHDOG_MAX_RESTARTS,
        'restart_count': _watchdog_restart_count,
        'max_restarts': _WATCHDOG_MAX_RESTARTS,
        'langchain_process_alive': process_alive,
        'langchain_process_pid': _langchain_process.pid if process_alive else None,
        'langchain_port': langchain_port,
        'port_in_use': _is_port_in_use(langchain_port),
    })


@app.route('/health', methods=["GET"])
def health_alias():
    """Plain ``/health`` alias for liveness probes (LB, docker, e2e).

    HARTOS standalone exposes ``/health``; Nunba historically only had
    ``/backend/health`` (with the richer GPU/tier payload).  CI probes
    + reverse proxies routinely expect the bare ``/health`` path, so
    expose it as a thin redirect to the canonical backend_health view —
    single source of truth, no duplicate JSON-build code, no drift.
    """
    return backend_health()


# B3: GPU driver-adequacy guidance for the chat GPU badge.  detect_gpu()
# (desktop.ai_installer) flags a real NVIDIA GPU whose driver is too old for a
# CUDA-12 llama.cpp build: inference silently stays on CPU.  Surface WHY next to
# the "CPU" badge so the user knows a driver update would accelerate it, instead
# of blaming the product.  Cached because the driver identity is static per
# process and detect_gpu() shells out (nvidia-smi + WMI) — it must not run on
# every 60s /backend/health poll.
_GPU_GUIDANCE_UNSET = object()
_gpu_guidance_cached = _GPU_GUIDANCE_UNSET


def _gpu_driver_guidance():
    global _gpu_guidance_cached
    if _gpu_guidance_cached is _GPU_GUIDANCE_UNSET:
        try:
            from desktop.ai_installer import detect_gpu
            _gpu_guidance_cached = detect_gpu().get('gpu_guidance')
        except Exception as e:
            logging.debug(f"/backend/health: GPU guidance unavailable: {e}")
            _gpu_guidance_cached = None
    return _gpu_guidance_cached


@app.route('/backend/health', methods=["GET"])
def backend_health():
    """Return backend + GPU tier diagnostics for the chat UI badge.

    Surfaces the speculation-capability boundary so 8GB-GPU laptops can SEE
    why chat is ~1.3-2.0s slower per reply (commit 2acf21a raised the
    draft-boot threshold from >=8GB to >=10GB VRAM to leave room for TTS).

    Tier ladder (matches LlamaConfig.should_boot_draft + VRAMManager budget):
      ultra    >= 24 GB total VRAM  (70B-class models viable)
      full     >= 10 GB total VRAM  (draft + main speculative decoding)
      standard  4-10 GB total VRAM  (main-only, no speculation)
      none     no CUDA / < 4 GB     (CPU or tiny integrated GPU)
    """
    gpu_name = None
    vram_total = 0.0
    vram_free = 0.0
    cuda_available = False
    speculation_enabled = False

    # VRAMManager is the single source of truth for GPU state (shared with
    # TTS, vision, llama). Fall back to 'none' tier if import fails.
    try:
        from integrations.service_tools.vram_manager import vram_manager
        gpu_info = vram_manager.detect_gpu() or {}
        gpu_name = gpu_info.get('name')
        cuda_available = bool(gpu_info.get('cuda_available'))
        vram_total = float(vram_manager.get_total_vram() or 0.0)
        vram_free = float(vram_manager.get_free_vram() or 0.0)
    except Exception as e:
        logging.debug(f"/backend/health: VRAM detection unavailable: {e}")

    try:
        from llama.llama_config import LlamaConfig
        # NO refresh= here.  This endpoint is polled; it must report the
        # memoized BOOT decision, not re-derive one.  Re-deriving made
        # speculation_enabled flip with transient free-VRAM dips and appended
        # a jsonl line + GPU probe per poll (task #614).
        speculation_enabled = bool(LlamaConfig.should_boot_draft())
    except Exception as e:
        logging.debug(f"/backend/health: should_boot_draft unavailable: {e}")
        # Fall back to raw threshold if the helper errors.
        speculation_enabled = cuda_available and vram_total >= 10.0

    # Tier classification — single source of truth in core.gpu_tier.
    # Removed the inline 24/10/4 threshold ladder that used to live here
    # (drifted from the frontend GpuTierBadge.jsx hard-coded copy).  Any
    # future threshold change happens ONCE in core.gpu_tier and the
    # frontend re-fetches via /api/v1/system/tiers.
    from core.gpu_tier import classify as _classify_tier
    gpu_tier = _classify_tier(vram_total, cuda_available).value

    return jsonify({
        'status': 'operational',
        'gpu_tier': gpu_tier,
        'gpu_name': gpu_name,
        'cuda_available': cuda_available,
        'vram_total_gb': round(vram_total, 2),
        'vram_free_gb': round(vram_free, 2),
        'speculation_enabled': speculation_enabled,
        # B3: driver-too-old guidance so the "CPU" badge can explain a GPU that
        # is present but unusable (None when the GPU is fine / absent).
        'gpu_guidance': _gpu_driver_guidance(),
    }), 200


@app.route('/api/v1/system/tiers', methods=['GET'])
def system_tiers():
    """Return the canonical GPU tier table.

    Frontend consumers (GpuTierBadge.jsx) MUST fetch this on mount instead
    of hard-coding thresholds — that's the whole point of the refactor.
    Public endpoint (no auth gate) because the table contains no
    secrets and the chat UI needs it on the first render path.

    Cached aggressively at the CDN/proxy via Cache-Control because the
    table only changes when we ship a release.
    """
    from core.gpu_tier import tier_table
    response = jsonify({
        'tiers': tier_table(),
    })
    response.headers['Cache-Control'] = 'public, max-age=3600'
    return response, 200

def _is_private_ip(hostname):
    """Block SSRF by checking if resolved IP is private/internal."""
    try:
        ip = ipaddress.ip_address(socket.gethostbyname(hostname))
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except (socket.gaierror, ValueError):
        return True  # Block if can't resolve


def _resolve_and_check_public(hostname):
    """Resolve a hostname ONCE and return the public IP (or None if private).

    DNS-rebinding defense: ``_is_private_ip`` resolves once, then the
    follow-up ``requests.get`` resolves again — an attacker-controlled
    DNS record with TTL=0 alternating between a public address (passes
    the gate) and ``127.0.0.1`` / ``169.254.169.254`` (gets fetched)
    bypasses the check.  This helper returns the resolved IP so the
    caller can pass it as ``Host``-rewritten URL or override ``getaddrinfo``.

    Returns the IP string when the host resolves to a publicly-routable
    address, else None.
    """
    try:
        ip_str = socket.gethostbyname(hostname)
        ip = ipaddress.ip_address(ip_str)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return None
        return ip_str
    except (socket.gaierror, ValueError):
        return None

# Image proxy endpoint to fetch external images (avoids CORS issues)
@app.route('/api/image-proxy')
def image_proxy():
    """Proxy external images to avoid CORS issues and provide fallback"""
    import urllib.parse

    from flask import send_from_directory

    image_url = request.args.get('url', '')
    if not image_url:
        # Return fallback image — but tolerate a missing static_dir
        # (dev worktree without a built React bundle, or a frozen
        # install where the media directory layout differs).  Without
        # this guard `os.listdir(missing)` raises FileNotFoundError
        # which bubbles up as 500 and fails J98 "never 500 on bad
        # input" contract.
        static_dir = os.path.join(LANDING_PAGE_BUILD_DIR, 'static', 'media')
        try:
            fallback_files = [f for f in os.listdir(static_dir) if f.startswith('AgentPoster')]
        except OSError:
            fallback_files = []
        if fallback_files:
            return send_from_directory(static_dir, fallback_files[0])
        return jsonify({'error': 'No image URL provided'}), 400

    # Scheme + SSRF validation MUST fail hard before we fall into the
    # network-error fallback path below — otherwise `file:///etc/passwd`
    # produces a 200 with a decoy image, masking the SSRF attempt
    # entirely (J98 red-product).  Validate up-front, outside the
    # try/except that handles transient network failures.
    parsed = urllib.parse.urlparse(image_url)
    if parsed.scheme not in ('http', 'https'):
        return jsonify({
            'error': 'Only http/https URLs are allowed',
            'scheme': parsed.scheme or '(empty)',
        }), 400

    hostname = parsed.hostname
    # _resolve_and_check_public rejects loopback/private/link-local/reserved
    # with a single authoritative resolve. Residual TTL-based rebind window
    # exists between this check and requests.get's own resolve; mitigated by
    # no-auth / no-cookie trust posture on this path. Proper DNS-pinning
    # without breaking cert verification needs a custom HTTPAdapter; deferred.
    if not hostname or _resolve_and_check_public(hostname) is None:
        return jsonify({'error': 'Access to internal networks is not allowed'}), 403

    try:
        response = requests.get(image_url, timeout=10, stream=True)
        response.raise_for_status()
        content_type = response.headers.get('Content-Type', 'image/png')
        return response.content, 200, {'Content-Type': content_type}
    except Exception as e:
        logging.warning(f"Image proxy failed for {image_url}: {e}")
        # Return fallback image ONLY on transient network / server errors
        # (the scheme + SSRF gates above have already rejected malicious
        # inputs, so anything landing here is a remote-host issue).
        static_dir = os.path.join(LANDING_PAGE_BUILD_DIR, 'static', 'media')
        try:
            fallback_files = [f for f in os.listdir(static_dir) if f.startswith('AgentPoster')]
            if fallback_files:
                return send_from_directory(static_dir, fallback_files[0])
        except OSError:
            pass
        return jsonify({'error': 'Failed to fetch image'}), 502

# ============== Register API routes BEFORE catch-all ==============
# Register chatbot routes (includes /chat, /prompts, /tts, /custom_gpt)
_splash('Registering routes...')
logging.info("Registering chatbot routes...")
chatbot_routes.register_routes(app)

# Debug route to list all registered routes
@app.route('/debug/routes')
@require_local_or_token
def debug_routes():
    routes = []
    for rule in app.url_map.iter_rules():
        routes.append({
            'endpoint': rule.endpoint,
            'methods': list(rule.methods - {'OPTIONS', 'HEAD'}),
            'rule': rule.rule
        })
    return jsonify(sorted(routes, key=lambda x: x['rule']))

# Simple test route
@app.route('/test-api')
def test_api():
    return jsonify({'status': 'API routes working', 'message': 'This is a test endpoint'})

# Which unmatched paths must 404 instead of falling back to the SPA shell
# (API namespaces incl. API_ENDPOINTS, and missing assets).  Lives in
# routes/spa_fallback.py rather than here so it can be unit-tested without
# importing main (which pulls in torch/sympy/transformers).  API_ENDPOINTS is
# re-exported here for existing `from main import API_ENDPOINTS` callers.
from routes.spa_fallback import (  # noqa: E402
    API_ENDPOINTS,  # noqa: F401
    SPA_SHELL_CACHE_CONTROL,
    is_api_miss,
    is_asset_path,
)


# Landing-Page routes - redirect to hevolve.ai when online, /local when offline
@app.route('/')
def serve_landing_page_root():
    """
    Serve the main page:
    - Online: Redirect to hevolve.ai for full cloud experience
    - Offline: Redirect to /local so React SPA activates guest login flow
    """
    from flask import redirect

    # Check if user wants local mode (via query param or setting)
    force_local = request.args.get('local', '').lower() in ('1', 'true', 'yes')

    if not force_local:
        try:
            import requests as req
            req.head('https://hevolve.ai', timeout=2)
            return redirect('https://hevolve.ai', code=302)
        except Exception:
            pass

    # Offline: redirect to /local so the React SPA sees the /local path
    # and activates guest login mode + local-only assets
    return redirect('/local', code=302)


def _inject_guest_id_into_html(html_text: str) -> str:
    """Inject `window.__NUNBA_GUEST_ID__` into an index.html at request
    time so the React SPA can read the hardware-derived guest id
    synchronously (no API round-trip, no race with first-paint).

    The frontend fallback chain uses this AFTER localStorage (so it
    only kicks in when localStorage was wiped — exactly the WebView2
    UserDataFolder-wipe scenario we're protecting against).

    Idempotent: if __NUNBA_GUEST_ID__ is already present (e.g. the
    builder pre-injected it) we skip.  Never crashes the response —
    worst case the frontend sees no global and falls through to
    /api/guest-id or plain 'guest'.
    """
    if not GUEST_ID:
        return html_text
    try:
        if 'window.__NUNBA_GUEST_ID__' in html_text:
            return html_text
        # JSON-encode the id so a malicious override can't break out
        # of the string literal (defence-in-depth; derivation is SHA
        # truncation so characters are always [0-9a-f_]).
        import json as _json
        safe_id = _json.dumps(GUEST_ID)
        snippet = (
            f"<script>window.__NUNBA_GUEST_ID__={safe_id};</script>"
        )
        # Inject just before </head>; fall back to prepending if
        # </head> isn't present for any reason.
        idx = html_text.lower().find('</head>')
        if idx == -1:
            return snippet + html_text
        return html_text[:idx] + snippet + html_text[idx:]
    except Exception as _ie:  # noqa: BLE001 — never let injection break render
        logging.debug(f"guest-id injection skipped: {_ie}")
        return html_text


def _render_spa_index(build_dir: str):
    """Render the SPA index.html with guest-id injection.

    Used by every route that serves index.html (`/local`, the `/` SPA
    fallback, and the 404 handler) so the injected global is present
    regardless of which path the webview hit first.

    Returns `None` if the SPA bundle is missing or unreadable.  When
    returning None, logs a structured diagnostic so a failing frozen
    install (e.g. LANDING_PAGE_BUILD_DIR resolved to the wrong path on
    Program Files x86) is visible in `gui_app.log` / `server.log`
    instead of silently falling back to a boot-stub page.
    """
    from flask import Response
    index_path = os.path.join(build_dir, 'index.html')
    if not os.path.exists(index_path):
        # Diagnose: which build_dir was tried, what's in its parent, and
        # whether the parent exists at all.  Don't spam on every request —
        # use a module-level sentinel so we only log once per missing path.
        try:
            _miss_key = '_render_spa_index_missed_paths'
            _missed = globals().setdefault(_miss_key, set())
            if index_path not in _missed:
                _missed.add(index_path)
                _parent = os.path.dirname(index_path)
                _exists_parent = os.path.isdir(_parent)
                try:
                    _contents = (os.listdir(_parent)[:20]
                                 if _exists_parent else [])
                except OSError:
                    _contents = ['<listdir-failed>']
                logging.warning(
                    f"_render_spa_index: index.html NOT FOUND at {index_path} "
                    f"(parent_exists={_exists_parent}, "
                    f"parent_contents={_contents}). "
                    f"Caller will fall back to placeholder HTML.",
                )
        except Exception:
            pass
        return None
    try:
        with open(index_path, encoding='utf-8') as fh:
            html_text = fh.read()
    except Exception as e:
        logging.warning(
            f"_render_spa_index: read failed for {index_path}: "
            f"{type(e).__name__}: {e}",
        )
        return None
    html_text = _inject_guest_id_into_html(html_text)
    resp = Response(html_text, 200, content_type='text/html; charset=utf-8')
    # The shell must never be reused without revalidation — a cached shell
    # keeps executing the previous build's bundle after an upgrade (see
    # routes.spa_fallback.SPA_SHELL_CACHE_CONTROL for the measured incident).
    resp.headers['Cache-Control'] = SPA_SHELL_CACHE_CONTROL
    return resp


@app.route('/local')
def serve_local_page():
    """Always serve local page (for offline use or testing)"""
    from flask import Response
    rendered = _render_spa_index(LANDING_PAGE_BUILD_DIR)
    if rendered is not None:
        return rendered
    return Response(
        '<html><body style="background:#0F0E17;color:#fff;font-family:sans-serif;display:flex;'
        'align-items:center;justify-content:center;height:100vh;margin:0">'
        '<div style="text-align:center"><h1>Nunba</h1><p>React app not built yet.</p>'
        '<p>Run <code style="background:#333;padding:4px 8px;border-radius:4px">'
        'cd landing-page &amp;&amp; npm run build</code></p>'
        '<p>Or use <a href="http://localhost:3000" style="color:#6C63FF">'
        'localhost:3000</a> (dev server)</p></div></body></html>',
        200, content_type='text/html'
    )


@app.route('/api/connectivity')
def connectivity_check():
    """Fast connectivity check for the webview JS monitor.

    Returns JSON with online status. Uses the cached check_internet_connection()
    from chatbot_routes to avoid repeated timeouts.
    """
    try:
        from routes.chatbot_routes import check_internet_connection
        online = check_internet_connection()
    except ImportError:
        online = False
    return jsonify({'online': online})



# ─── Local SSE Event Bus ───────────────────────────────────────────────
# In-process push transport for flat/desktop topology where the central
# Crossbar router (aws_rasa.hertzai.com) is unreachable.
# Cloud/regional deployments use Crossbar WAMP as the primary transport;
# this SSE endpoint is the LOCAL FALLBACK only.
import queue as _queue
import threading as _threading

_sse_clients = {}   # {user_id: [(Queue, connected_at), ...]}
_sse_lock = _threading.Lock()

# REPLAY — what a stream missed while it was not connected (the 3s reconnect
# gap, an identity switch, a lagging client).
#
# Every frame carries `id: <epoch>-<seq>`.  seq only grows within one process;
# epoch changes on restart.  The last _SSE_HISTORY_LEN frames per user (key
# None = broadcast-to-all) are kept for _SSE_HISTORY_TTL_S.  A stream opened
# with ?since=<id> gets the kept frames after that id, then live ones.
#
# Exactly once: a publish assigns its seq, appends to history, snapshots its
# targets and enqueues in ONE lock hold; a stream registers and snapshots its
# replay in ONE lock hold.  So each frame lands in the replay snapshot or in
# the queue, never both, and in order.  The window is bounded: a frame older
# than _SSE_HISTORY_TTL_S or pushed out of the last _SSE_HISTORY_LEN is in
# neither.  Replay is idempotent: the same ?since= yields the same frames, and
# the client drops ids it already has.
import re as _re  # noqa: E402
from collections import deque as _deque  # noqa: E402

_SSE_EPOCH = uuid.uuid4().hex[:8]
_SSE_SINCE_RE = _re.compile(r'([0-9a-f]{1,32})-([0-9]{1,18})')
_SSE_HISTORY_LEN = 256
_SSE_HISTORY_TTL_S = 60.0
_sse_seq = 0
_sse_history = {}         # {user_id | None: deque[(seq, ts, frame)]}
_sse_lagged = set()       # queues that missed a frame; their stream ends so the client resumes
_sse_records_since_sweep = 0


def _sse_record(user_id, body):
    """Give `body` the next id, keep it for replay, return the frame.

    Caller holds _sse_lock.
    """
    global _sse_seq, _sse_records_since_sweep
    _sse_seq += 1
    now = time.time()
    frame = f"id: {_SSE_EPOCH}-{_sse_seq}\n{body}"
    history = _sse_history.get(user_id)
    if history is None:
        history = _sse_history[user_id] = _deque(maxlen=_SSE_HISTORY_LEN)
    history.append((_sse_seq, now, frame))
    # Users who stopped receiving frames are dropped every
    # _SSE_HISTORY_LEN records, so the dict holds only recent users.
    _sse_records_since_sweep += 1
    if _sse_records_since_sweep >= _SSE_HISTORY_LEN:
        _sse_records_since_sweep = 0
        cutoff = now - _SSE_HISTORY_TTL_S
        for key in [k for k, h in _sse_history.items() if h[-1][1] < cutoff]:
            del _sse_history[key]
    return frame


def _sse_replay(user_id, since):
    """Kept frames for `user_id` and for everyone, published after `since`.

    `since` is the last id the client holds.  Absent or malformed means a
    fresh page: nothing is replayed.  An id from another epoch means the
    server restarted after the client's last frame, so every kept frame is
    newer than it.  Caller holds _sse_lock.
    """
    # ASCII only and bounded: str.isdigit() accepts '²', and int() of a
    # 4300+ digit string raises inside the stream, killing every reconnect.
    match = _SSE_SINCE_RE.fullmatch(since or '')
    if not match:
        return []
    epoch, seq = match.groups()
    after = int(seq) if epoch == _SSE_EPOCH else 0
    cutoff = time.time() - _SSE_HISTORY_TTL_S
    kept = [entry for key in (user_id, None)
            for entry in _sse_history.get(key, ())
            if entry[0] > after and entry[1] >= cutoff]
    kept.sort(key=lambda entry: entry[0])
    return [frame for _seq, _ts, frame in kept]

# MEMBERSHIP HAS EXACTLY ONE AUTHORITY: the stream's own lifecycle.
#
# An entry is added when a stream starts and removed when it ends, both
# inside sse_event_stream.generate()'s try/finally (see below).  Nothing
# else may add or remove — not a clock, not the delivery path.
#
# There used to be a second, time-driven authority: _SSE_CLIENT_TTL=3600
# compared against the connect time, which is never refreshed.  It
# therefore dropped perfectly healthy streams exactly 3600s after they
# connected, WITHOUT closing them — so the browser saw no error,
# EventSource never reconnected, and every later per-user publish went
# to an empty list.  Live proof (2026-08-12): connect logged 01:16:27,
# registry 1 -> 0 at 02:16:27 (+3600s to the second), then 0 clients for
# 7h / 7,524 broadcasts, spanning a chat turn whose TTS wav synthesized
# correctly and was never heard.  Two authorities over one fact always
# drift; the fix is to delete one, not to retune it.
#
# `connected_at` is retained for diagnostics ONLY.  It must never gate
# delivery — tests/test_sse_client_registry.py fails if it does.
#
# Dead peers still self-clean without a sweeper: the generator's 30s
# heartbeat write raises on a closed socket, which unwinds the generator
# and runs its finally.  That converts a half-open connection into a
# real close event, which is the one authority.
#
# Under Hypercorn a write to a closed peer does not raise; HARTOS core.serve
# (build_asgi_app, _ClientGone) reads the client's disconnect and raises on
# the stream's next piece instead, so the same finally runs.  A stream is
# never ended for its age: that only cut every healthy stream on a timer
# (tests/test_sse_client_registry.py
# test_a_stream_open_for_hours_still_delivers).


def broadcast_sse_event(event_type, data, user_id=None):
    """Broadcast an SSE event to locally connected clients.

    Used by realtime.py as a local fallback when Crossbar WAMP is unavailable.
    If *user_id* is provided, only sends to that user's queues.
    If *user_id* is None, broadcasts to ALL connected clients.

    Also publishes into the embedded WAMP router (if running) so
    crossbarWorker.js subscribers receive the event in real time.
    """
    # Mirror to embedded WAMP router for crossbarWorker.js subscribers
    try:
        from wamp_router import is_running, publish_local
        if is_running() and user_id:
            # Map event types to the WAMP topics crossbarWorker.js subscribes to
            wamp_data = dict(data) if isinstance(data, dict) else {'raw': data}
            wamp_data['type'] = event_type
            if event_type == 'tts' or (isinstance(data, dict) and data.get('action') == 'TTS'):
                publish_local(f'com.hertzai.pupit.{user_id}', wamp_data)
            elif event_type == 'notification':
                publish_local(f'com.hertzai.hevolve.social.{user_id}', wamp_data)
            elif event_type == 'chat.new':
                # A persisted turn row, not a chat bubble: its own topic,
                # where crossbarWorker.js subscribes for cross-device sync.
                publish_local(f'com.hertzai.hevolve.chat.new.{user_id}', wamp_data)
            else:
                publish_local(f'com.hertzai.hevolve.chat.{user_id}', wamp_data)
    except Exception:
        pass  # WAMP router not available — SSE is the primary transport

    import json
    body = f"event: {event_type}\ndata: {json.dumps(data)}\n\n"

    # Delivery ONLY.  This function must never add or remove a
    # subscription — membership belongs to generate()'s try/finally.
    # Id assignment, the history append, the target snapshot and the
    # enqueue share ONE lock hold (see REPLAY above): put_nowait cannot
    # block, and enqueueing outside the hold let two publishers deliver
    # seq 8 before 7, so a stream dying between them resumed past 7.
    lagged = []
    with _sse_lock:
        msg = _sse_record(user_id, body)
        if user_id is not None:
            targets = list(_sse_clients.get(user_id, []))
        else:
            targets = [e for entries in _sse_clients.values() for e in entries]
        total = sum(len(v) for v in _sse_clients.values())
        for q, _connected_at in targets:
            try:
                q.put_nowait(msg)
            except _queue.Full:
                lagged.append(q)
        # Still registered here (same hold), so the stream's finally has
        # not run and will discard the flag.
        _sse_lagged.update(lagged)

    # Report the TARGETED queue count, not merely the global total.  The
    # previous line logged only the global sum, so it printed a
    # reassuring non-zero number while the addressed user had no queue
    # at all — an instrument structurally unable to observe the failure
    # it appeared to rule out.
    logging.info(f"broadcast_sse_event: type={event_type}, user_id={user_id}, "
                 f"targeted={len(targets)}, total_clients={total}")

    if lagged:
        # A full queue is a SLOW consumer, not a dead one.  The previous
        # code silently un-subscribed it by omitting it from `alive`, so
        # one burst of backpressure deafened a client permanently.  Now
        # the stream is ended at its next read: the client reconnects
        # with ?since= and the replay window hands back what it missed.
        logging.warning(
            f"broadcast_sse_event: type={event_type} queue full for "
            f"{len(lagged)}/{len(targets)} subscriber(s); their streams "
            f"end and resume from the replay window")


# Expose on __main__ so HARTOS can find it via `import __main__`.
# In frozen builds, __main__ is app.py (Nunba.exe). main.py is loaded as
# a module by _import_main_app(). Without this, HARTOS's
# `__main__.broadcast_sse_event` is undefined and SSE events are silently dropped.
try:
    import __main__ as _main_ref
    if not hasattr(_main_ref, 'broadcast_sse_event'):
        _main_ref.broadcast_sse_event = broadcast_sse_event
except Exception:
    pass


@app.route('/publish', methods=['POST'])
@require_local_or_token
def wamp_http_bridge():
    """HTTP bridge for WAMP publish — compatible with crossbarhttp3 protocol.

    Accepts POST with JSON body: {topic: str, args: list, kwargs: dict}
    Publishes into the embedded WAMP router so all WebSocket subscribers receive it.
    This replaces the Crossbar.io HTTP Bridge Service for local/bundled mode.

    Auth: ``@require_local_or_token``.  Without this, any page the user's
    browser visits while Nunba runs can ``fetch('http://127.0.0.1:5000/publish',
    {body: {topic: 'com.hertzai.hevolve.chat.<victim>', args: [...]}})``
    and inject spoofed chat / TTS audio URLs into the victim's UI.  The
    in-process callers (HARTOS, integrations.social.realtime) use
    publish_local() directly, NOT this HTTP path, so the decorator
    affects only external callers — exactly the threat model.

    Import failures land in /api/admin/diag/degradations via _wamp_mod —
    previously a missing wamp_router.py (bundle drift, port-conflict
    during module import) would silently 503 every realtime publish with
    no hint to the operator.
    """
    wmod, err = _wamp_mod()
    if err:
        return err
    try:
        if not wmod.is_running():
            return jsonify({'error': 'WAMP router not running'}), 503
        data = request.get_json(silent=True) or {}
        topic = data.get('topic', '')
        args = data.get('args', [])
        kwargs = data.get('kwargs', {})
        if not topic:
            return jsonify({'error': 'Missing topic'}), 400
        # crossbarhttp3 sends args as a single JSON string; unwrap it
        if isinstance(args, str):
            try:
                args = [json.loads(args)]
            except (json.JSONDecodeError, TypeError):
                args = [args]
        wmod.publish_local(topic, args, kwargs)
        return jsonify({'id': None}), 200
    except Exception as e:
        logging.warning(f"WAMP HTTP bridge error: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/wamp/status')
@require_local_or_token
def wamp_router_status():
    """Return embedded WAMP router health and statistics."""
    wmod, err = _wamp_mod()
    if err:
        # Preserve prior response shape for the /api/wamp/status endpoint
        # (frontend expects {running, error} not {error}).
        return jsonify({'running': False, 'error': 'module not available'}), 503
    try:
        return jsonify(wmod.get_stats())
    except Exception as e:
        return jsonify({'running': False, 'error': str(e)}), 500


@app.route('/api/wamp/ticket')
@require_local_or_token
def wamp_ticket():
    """Return WAMP ticket for authenticated clients (LAN mode).

    Protected by require_local_or_token — only local requests or
    requests with a valid API token can get the WAMP ticket.
    Returns empty ticket when auth is not required (localhost mode).
    """
    wmod, _err = _wamp_mod()
    if wmod is None:
        # Preserve prior contract: empty ticket on unavailability (frontend
        # falls back to LAN mode w/o auth). Degradation already recorded.
        return jsonify({'ticket': ''})
    try:
        return jsonify({'ticket': wmod.get_wamp_ticket()})
    except Exception:
        return jsonify({'ticket': ''})


@app.route('/api/jslog', methods=['POST'])
def jslog():
    """Receive console.log from WebView2 and write to frozen_debug.log."""
    data = request.get_json(silent=True) or {}
    msg = data.get('msg', '')
    level = data.get('level', 'log')
    logging.info(f"[JS:{level}] {msg}")
    return '', 204


@app.route('/api/social/events/stream')
def sse_event_stream():
    """Local SSE endpoint — fallback transport for flat/desktop topology.

    Frontend connects here only when the Crossbar worker reports disconnected.
    ``?token=`` names the person.  With none that resolves, ``?user_id=`` is
    taken at its word from this machine only.  The desktop answers on its
    network address too, and from there naming a person was enough to read
    their chat as it happened (measured 2026-12-16 on the installed build,
    no sign-in: 27 of 27 events of a test account's turn).
    """
    # Arg NAMES only: ?token= is a bearer credential, and logging the dict
    # wrote it in plaintext (seen 2026-09-25 in the Nunba logs).
    logging.info(f"SSE: client connecting (args={sorted(request.args.keys())})")
    from flask import Response
    from flask import jsonify as _jsonify
    from flask import request as flask_request

    token = flask_request.args.get('token', '').strip()

    # Same machine, no auth needed for TTS push.  Asked of the caller, not of
    # the build: NUNBA_BUNDLED is set on every run (top of this file).
    _is_local = _is_local_request()
    if not token and not _is_local:
        return _jsonify({"error": "Missing token query parameter"}), 401

    uid = None
    if token:
        # HARTOS's resolver, not a JWT-only decode: a cloud login's opaque
        # token is the user's api_token, and the JWT decode fell through to
        # 'guest' (live 2026-09-25), so pushes to the signed-in user were
        # delivered to nobody.
        try:
            from integrations.social.auth import user_id_for_token
            uid = user_id_for_token(token)
        except Exception:
            if not _is_local:
                return _jsonify({"error": "Invalid or expired token"}), 401
    if not uid:
        uid = flask_request.args.get('user_id', 'guest') if _is_local else None
    if not uid:
        return _jsonify({"error": "Invalid or expired token"}), 401

    client_queue = _queue.Queue(maxsize=50)
    entry = (client_queue, time.time())
    # Read here: the generator runs outside the request context.
    since = flask_request.args.get('since', '').strip()

    def generate():
        # Register INSIDE the generator, inside the try, so the add and
        # the remove share one scope and one lifetime — the subscription
        # exists exactly as long as the stream does.
        #
        # Registering in the view function (as this used to) leaks two
        # ways, both proven by tests/test_sse_client_registry.py:
        #   * a generator body does not run until Flask iterates it, and
        #     closing a NEVER-STARTED generator does not execute its
        #     try/finally — a client aborting before the first byte left
        #     an entry behind forever;
        #   * the "connected" yield used to sit OUTSIDE the try, so a
        #     client that closed while parked on it leaked as well.
        # Those leaks are why an age sweeper felt necessary: it was
        # compensating for the split scope instead of closing it.
        try:
            # Registration and the replay snapshot share one lock hold, so
            # every frame is in `replay` or arrives on the queue (REPLAY above).
            with _sse_lock:
                _sse_clients.setdefault(uid, []).append(entry)
                replay = _sse_replay(uid, since)
                head = f"{_SSE_EPOCH}-{_sse_seq}"
                uid_clients = len(_sse_clients.get(uid, []))
                total_clients = sum(len(v) for v in _sse_clients.values())
            logging.info(
                "SSE: client registered uid=%s uid_clients=%s total_clients=%s "
                "replayed=%s",
                uid, uid_clients, total_clients, len(replay),
            )
            yield from replay
            # Carries the id the client resumes from, in the data and NOT as
            # an `id:` line: head is the last id recorded for ANY user, so as
            # a frame id it collided with a real frame still queued on the
            # client's other stream, which the client then dropped as a
            # duplicate (review of 3e536fb4).  Sent after the replay: a
            # stream that dies mid-replay leaves the client on the last
            # replayed id, not past frames it never got.
            yield ("data: " + json.dumps({"type": "connected", "resume": head})
                   + "\n\n")
            while True:
                # A frame was dropped on this full queue: end the stream so
                # the client resumes from its last id via the replay window.
                if client_queue in _sse_lagged:
                    return
                try:
                    msg = client_queue.get(timeout=30)
                    yield msg
                except _queue.Empty:
                    # Doubles as the liveness probe: writing a heartbeat
                    # to a dead peer raises, which unwinds the generator
                    # into the finally below.  That is how a half-open
                    # socket becomes a real close event — no sweeper.
                    yield ": heartbeat\n\n"
        finally:
            with _sse_lock:
                _sse_lagged.discard(client_queue)
                remaining = [
                    e for e in _sse_clients.get(uid, [])
                    if e[0] is not client_queue
                ]
                if remaining:
                    _sse_clients[uid] = remaining
                else:
                    _sse_clients.pop(uid, None)

    return Response(
        generate(),
        mimetype='text/event-stream',
        headers={
            'Cache-Control': 'no-cache',
            'X-Accel-Buffering': 'no',
            # NOTE: Do NOT set 'Connection: keep-alive' — it's a hop-by-hop header
            # forbidden by PEP 3333 and crashes Waitress on every request.
        }
    )


@app.route('/s/<token>')
def share_redirect(token):
    """Serve OG-tagged HTML for social crawlers, redirect browsers to SPA."""
    import requests as req
    from flask import redirect, render_template

    # Resolve share token via social API (local)
    try:
        resp = req.get(f'http://localhost:5000/api/social/share/{token}', timeout=3)
        data = resp.json()
        if data.get('success') and data.get('data'):
            link_data = data['data']
            og = link_data.get('og', {})
            redirect_url = link_data.get('redirect_url', '/social')

            # Fire view count (async, don't block)
            try:
                req.post(f'http://localhost:5000/api/social/share/{token}/view', timeout=1)
            except Exception:
                pass

            base_url = request.host_url.rstrip('/')
            og_image = og.get('image', '')
            if og_image and not og_image.startswith('http'):
                og_image = f'{base_url}{og_image}'

            return render_template('share_og.html',
                og_title=og.get('title', 'Nunba'),
                og_description=og.get('description', ''),
                og_image=og_image or f'{base_url}/static/og-default.png',
                og_type=og.get('type', 'website'),
                og_url=f'{base_url}/s/{token}',
                redirect_url=redirect_url,
            )
    except Exception as e:
        logging.debug(f"Share redirect failed for {token}: {e}")

    # Fallback: redirect to SPA which handles /s/:token client-side
    return redirect(f'/social?share={token}', code=302)


def serve_static_file(path):
    """Serve static files from the Hevolve build directory"""
    from flask import send_from_directory
    file_path = os.path.join(LANDING_PAGE_BUILD_DIR, path)
    if os.path.exists(file_path) and os.path.isfile(file_path):
        return send_from_directory(LANDING_PAGE_BUILD_DIR, path)
    # For client-side routing, serve index.html with guest-id injected.
    rendered = _render_spa_index(LANDING_PAGE_BUILD_DIR)
    if rendered is not None:
        return rendered
    raw = send_from_directory(LANDING_PAGE_BUILD_DIR, 'index.html')
    raw.headers['Cache-Control'] = SPA_SHELL_CACHE_CONTROL
    return raw

# Static file routes (must be explicit to not conflict with API routes)
@app.route('/static/<path:path>')
def serve_static(path):
    """Serve static assets (JS, CSS, images)"""
    from flask import send_from_directory
    static_dir = os.path.join(LANDING_PAGE_BUILD_DIR, 'static')
    return send_from_directory(static_dir, path)

@app.route('/fonts/<path:path>')
def serve_fonts(path):
    """Serve font files"""
    from flask import send_from_directory
    fonts_dir = os.path.join(LANDING_PAGE_BUILD_DIR, 'fonts')
    return send_from_directory(fonts_dir, path)

# 404 handler - serve static files or index.html for client-side routing (SPA)
@app.errorhandler(404)
def handle_404(e):
    """Handle 404 errors by serving static files or React app for client-side routing"""
    from flask import send_from_directory
    path = request.path

    # Return 404 for API routes — UNLESS the exact path is an SPA page that
    # merely shares its first segment with an API namespace.  `/agents` is the
    # Agents Hub page while /agents/sync etc. are real APIs; classifying the
    # bare page path as API served raw JSON on deep link / F5 (task #628,
    # found live by route-smoke.cy.js 2026-08-07).
    if is_api_miss(path, request.headers.get('Accept')):
        return jsonify({'error': 'API endpoint not found', 'path': path}), 404

    # A missing asset is a missing FILE, not a client-side route.  Answering it
    # with index.html makes the browser cache HTML under a .js/.css URL as a
    # perfectly valid 200, so a stale or never-shipped bundle keeps being
    # served and no revalidation can dislodge it (#618, measured 2026-08-04:
    # GET /static/js/main.66d05810.js -> 200 with index.html's exact 20597 B).
    if is_asset_path(path):
        return jsonify({'error': 'Asset not found', 'path': path}), 404

    # Check if the file exists in the build directory (for root-level files like hevolve-widget.js)
    # Remove leading slash for file path
    file_path = path.lstrip('/')
    full_path = os.path.join(LANDING_PAGE_BUILD_DIR, file_path)

    if os.path.exists(full_path) and os.path.isfile(full_path):
        return send_from_directory(LANDING_PAGE_BUILD_DIR, file_path)

    # Serve React app for client-side routing (with guest-id injection)
    rendered = _render_spa_index(LANDING_PAGE_BUILD_DIR)
    if rendered is not None:
        return rendered
    return jsonify({'error': 'Not found', 'hint': 'React app not built. Run: cd landing-page && npm run build'}), 404

# Initialize crash reporting
if CRASH_REPORTER_AVAILABLE:
    try:
        init_crash_reporting(
            environment='development' if os.environ.get('FLASK_ENV') == 'development' else 'production',
            release="Nunba@1.0.0"
        )
        # Register crash reporter blueprint
        app.register_blueprint(create_crash_reporter_blueprint())
        logging.info("Crash reporting initialized")
    except Exception as e:
        logging.warning(f"Failed to initialize crash reporting: {e}")

_splash('Initializing services...')
# ============== HARTOS framework bootstrap (single facade call) ==============
# All HARTOS sub-init (init_social, blueprints, DB, migrations, channels,
# agent_engine) is owned by HARTOS itself — see ``bootstrap()`` at
# ``HARTOS/hartos_bootstrap.py``.  Nunba calls that one entry point.
#
# What we hand HARTOS:
#   * ``app``                       — our Flask instance.
#   * ``device_id``, ``nunba_db_path`` — consumer-tuning knobs.
#   * ``register_consumer_routes`` — Nunba-specific Flask routes (kids,
#     upload, db) get registered inside HARTOS's setup-lock-bypass window
#     so they don't trip Flask 3.x's "you can't register after first
#     request" guard.
#
# What stays in Nunba:
#   * Tier-1 chat-dispatcher import thread — ``routes.hartos_backend_adapter``
#     imports ``hart_intelligence`` for in-process LangChain chat.  That's
#     a Nunba-side adapter concern (chat UX), kicked off below.
#
# Regression guard: ``tests/test_hartos_facade_only.py`` AST-fails CI if
# main.py module-level body imports any of init_social / init_agent_engine /
# init_channels / register_all_blueprints / run_migrations / social_bp /
# distributed_agent_bp directly — they are HARTOS framework internals and
# must reach Flask via ``hartos_bootstrap.bootstrap()`` only.


def _register_nunba_consumer_routes(flask_app):
    """Nunba-specific routes — passed to HARTOS bootstrap as the
    ``register_consumer_routes`` hook.  HARTOS calls this inside its
    setup-lock-bypass window so each ``register_blueprint`` call lands
    even though Flask is already serving polls on /backend/health etc.
    """
    try:
        from routes import kids_media_routes
        kids_media_routes.register_routes(flask_app)
    except Exception as _e:
        logging.debug(f"kids_media_routes register skipped: {_e}")
    try:
        from routes.kids_game_recommendation import kids_recommendation_bp
        if 'kids_recommendation' not in getattr(flask_app, 'blueprints', {}):
            flask_app.register_blueprint(kids_recommendation_bp)
    except Exception as _e:
        logging.debug(f"kids_recommendation_bp register skipped: {_e}")
    try:
        from routes.upload_routes import register_upload_routes
        register_upload_routes(flask_app)
    except Exception as _e:
        logging.debug(f"upload_routes register skipped: {_e}")
    try:
        from routes.db_routes import register_db_routes
        register_db_routes(flask_app, device_id=DEVICE_ID)
    except Exception as _e:
        logging.debug(f"db_routes register skipped: {_e}")


def _kick_tier1_chat_adapter():
    """Spawn the Nunba-side Tier-1 chat-dispatcher import thread.

    Imports ``hart_intelligence`` for in-process LangChain chat.  Wired
    into HARTOS bootstrap via the ``on_bootstrap_complete`` callback so
    it fires AFTER ``init_agent_engine`` (matches legacy
    ``_deferred_social_init`` sequencing — both used to live in the
    same thread, in this exact order).  Sequencing this way avoids
    racing the bootstrap thread on the ``hart_intelligence`` per-
    package import lock, which was the smoking-gun deadlock observed
    in 2026-04-28's Admin Dashboard incident.
    """
    try:
        from routes.hartos_backend_adapter import start_hartos_init_background
        start_hartos_init_background()
    except Exception as e:
        logging.debug(f"start_hartos_init_background skipped: {e}")


def _start_hartos_bootstrap():
    """Kick off HARTOS framework bootstrap.

    Single facade call — HARTOS owns its own init order, threading,
    retry, and degradation-on-failure.  Tier-1 chat adapter kicks off
    inside HARTOS bootstrap's ``on_bootstrap_complete`` callback so it
    serialises after ``init_agent_engine`` exactly as legacy
    ``_deferred_social_init`` did.  Nunba's main thread proceeds
    straight to splash → webview → chat panel; chat falls through to
    Tier-3 (llama.cpp) until Tier-1 finishes loading.
    """
    if not HARTOS_BACKEND_DIRECT:
        return

    # RETRY THE IMPORT. It races the concurrently-loading `hartos` package and
    # loses transiently: measured 2026-08-31 23:38:49 on a build that HAS the
    # module. `No module named 'hartos.hartos_bootstrap'` was logged while the
    # exact same import succeeds under the bundle's own interpreter, so the file
    # was never missing. One transient miss used to cost EVERY HARTOS blueprint
    # for the life of the process, because register_all_blueprints only runs
    # inside bootstrap. The user-visible result: /api/social/hive-census and
    # /api/claude/v1/* both 404, and the UI shows ApiErrorBanner's 404 text,
    # "Couldn't find what you asked for", while chat still works on Tier-3.
    #
    # Only the IMPORT is retried, never the bootstrap CALL: a call that failed
    # part-way may have already initialised something, and re-running it is not
    # known to be safe. And Tier-1 is NOT kicked early to cover the wait, because
    # doing that concurrently with the bootstrap thread is the documented
    # 2026-04-28 Admin Dashboard deadlock on the hart_intelligence import lock.
    # Chat stays on Tier-3 during the retries, which is the same degradation the
    # fallback already accepts.
    _hartos_bootstrap = None
    _last_err = None
    for _attempt in range(1, 7):
        try:
            from hartos.hartos_bootstrap import bootstrap as _hartos_bootstrap
            if _attempt > 1:
                logging.info(
                    "hartos_bootstrap import succeeded on attempt %d", _attempt)
            break
        except Exception as _e:
            _last_err = _e
            logging.info(
                "hartos_bootstrap import attempt %d/6 failed (%s); retrying",
                _attempt, _e)
            time.sleep(min(2 * _attempt, 10))

    try:
        if _hartos_bootstrap is None:
            raise _last_err or ImportError('hartos.hartos_bootstrap unavailable')
        _hartos_bootstrap(app, config={
            'device_id': DEVICE_ID,
            'nunba_db_path': NUNBA_DB_PATH,
            'register_consumer_routes': _register_nunba_consumer_routes,
            'on_bootstrap_complete': _kick_tier1_chat_adapter,
        })
        logging.info("hartos_bootstrap kicked off")
    except Exception as e:
        # Resilience: if HARTOS bootstrap can't import (e.g. older HARTOS
        # bundle without `hartos_bootstrap` py-module — happened on the
        # 2026-04-28 14:08 UTC build), at least kick the Tier-1 chat
        # adapter so the user can still chat via in-process LangChain.
        # Admin Dashboard will be empty until HARTOS is updated, but
        # chat hot path stays alive.
        logging.warning(
            f"hartos_bootstrap failed to start: {e}; "
            "falling back to direct Tier-1 chat adapter kickoff "
            "(dashboard + agent_engine will be empty)"
        )
        _kick_tier1_chat_adapter()


threading.Thread(target=_start_hartos_bootstrap, daemon=True,
                 name='hartos-init-kickoff').start()

if not HARTOS_BACKEND_DIRECT and HARTOS_BACKEND_AVAILABLE:
    # Use adapter/proxy mode
    try:
        proxy_bp = create_proxy_blueprint()
        app.register_blueprint(proxy_bp)
        logging.info("hart-backend adapter registered (proxy mode)")
    except Exception as e:
        logging.warning(f"hart-backend adapter failed: {e}")

# HARTOS own-app routes (/api/vlm/stop, /time_agent, /visual_agent) are
# registered in BOTH backend modes, on purpose.  The proxy blueprint above is
# mounted only when NOT direct, and the desktop runs direct, so a route living
# there is never served: measured 2026-09-10, /api/vlm/stop returned 404 while
# a VLM loop was driving the desktop.  HARTOS's scheduler also dials
# /time_agent and /visual_agent on its local base URL
# (core.port_registry.get_local_backend_url), which here is :5000.
try:
    from routes.hartos_backend_adapter import create_inprocess_dispatch_blueprint
    app.register_blueprint(create_inprocess_dispatch_blueprint())
    logging.info("HARTOS in-process dispatch registered "
                 "(/api/vlm/stop, /time_agent, /visual_agent, "
                 "/api/agent/approval)")
except Exception as e:
    logging.warning(f"HARTOS in-process dispatch registration failed: {e}")

# ============== HARTOS MCP over HTTP (lifecycle-bound to Nunba) ==============
# The HTTP MCP blueprint at /api/mcp/local replaces the standalone stdio
# python subprocess that Claude Code would otherwise spawn (see
# HARTOS/integrations/mcp/mcp_server.py). When Claude Code's MCP config
# points at http://localhost:5000/api/mcp/local, the MCP lifecycle is the
# same as Nunba's — stop Nunba → /mcp/local 404s → Claude auto-disconnects.
# No orphan python.exe, no DB lock contention, no extra ~200MB RAM.
try:
    from integrations.mcp import auto_register_local_mcp, mcp_local_bp
    app.register_blueprint(mcp_local_bp)
    auto_register_local_mcp()
    logging.info(
        "HARTOS MCP mounted at /api/mcp/local — "
        "set Claude Code mcpServers.hartos = {type:'http', "
        "url:'http://localhost:5000/api/mcp/local'} to drop the stdio subprocess",
    )
except Exception as e:
    logging.warning(f"HARTOS MCP HTTP blueprint not registered: {e}")

# ============== Fleet Command Watcher (auto-restart on tier change) ==============
def _fleet_restart_watcher():
    """Background thread: checks for HEVOLVE_RESTART_REQUESTED and triggers reload.

    Fleet commands (tier_promote, tier_demote) set this env var when central
    pushes a tier change. The node must restart for the new tier to take effect.
    """
    _hb_register('fleet-restart-watcher', expected_interval=15.0)
    while True:
        _hb_sleep('fleet-restart-watcher', 10)
        restart_target = os.environ.pop('HEVOLVE_RESTART_REQUESTED', '')
        if restart_target:
            reason = os.environ.pop('HEVOLVE_RESTART_REASON', 'Fleet command')
            logging.warning(f"Fleet restart requested: {restart_target} — {reason}")
            # Graceful restart: re-exec the current process
            try:
                if getattr(sys, 'frozen', False):
                    # Frozen build: restart the executable
                    os.execv(sys.executable, [sys.executable] + sys.argv)
                else:
                    # Dev mode: restart python with same args
                    os.execv(sys.executable, [sys.executable] + sys.argv)
            except Exception as e:
                logging.error(f"Fleet restart failed: {e}. Manual restart required.")

if HARTOS_BACKEND_DIRECT:
    _restart_thread = threading.Thread(
        target=_fleet_restart_watcher, daemon=True, name='fleet-restart-watcher')
    _restart_thread.start()

# Log database configuration
logging.info(f"Nunba database path: {NUNBA_DB_PATH}")
logging.info(f"hart-backend direct: {HARTOS_BACKEND_DIRECT}, adapter: {HARTOS_BACKEND_AVAILABLE}")

# ============== Logs Viewer Endpoints ==============

@app.route('/logs', methods=['GET'])
@require_local_or_token
def list_logs():
    """List available log files"""
    log_files = []

    # Collect log files from various locations
    log_dirs = [
        DEFAULT_LOG_DIR,
        os.path.join(os.path.expanduser('~'), 'Documents', 'HevolveAi Agent Companion', 'logs'),
    ]

    for log_dir in log_dirs:
        if os.path.exists(log_dir):
            for f in os.listdir(log_dir):
                if f.endswith('.log'):
                    full_path = os.path.join(log_dir, f)
                    try:
                        stat = os.stat(full_path)
                        log_files.append({
                            'name': f,
                            'path': full_path,
                            'size': stat.st_size,
                            'modified': stat.st_mtime,
                            'dir': log_dir
                        })
                    except Exception:
                        pass

    # Sort by modified time (newest first)
    log_files.sort(key=lambda x: x['modified'], reverse=True)

    return jsonify({
        'logs': log_files,
        'log_dir': DEFAULT_LOG_DIR,
        'crash_reporting': get_crash_status() if CRASH_REPORTER_AVAILABLE else {'enabled': False}
    })


@app.route('/logs/view', methods=['GET'])
@require_local_or_token
def view_log():
    """View a specific log file"""
    log_file = request.args.get('file')
    lines = int(request.args.get('lines', 200))
    offset = int(request.args.get('offset', 0))

    if not log_file:
        return jsonify({'error': 'file parameter required'}), 400

    # Security: Only allow reading from known log directories
    allowed_dirs = [
        DEFAULT_LOG_DIR,
        os.path.join(os.path.expanduser('~'), 'Documents', 'HevolveAi Agent Companion', 'logs'),
        os.path.join(os.path.expanduser('~'), 'Documents', 'Nunba', 'logs'),
    ]

    # Resolve the full path
    log_path = os.path.realpath(log_file)  # realpath resolves symlinks to prevent traversal

    # Check if file is in an allowed directory
    is_allowed = any(log_path.startswith(os.path.realpath(d)) for d in allowed_dirs)

    if not is_allowed:
        return jsonify({'error': 'Access denied'}), 403

    if not os.path.exists(log_path):
        return jsonify({'error': 'Log file not found'}), 404

    try:
        with open(log_path, encoding='utf-8', errors='replace') as f:
            all_lines = f.readlines()

        total_lines = len(all_lines)

        # Get lines from the end (most recent)
        start = max(0, total_lines - lines - offset)
        end = total_lines - offset
        selected_lines = all_lines[start:end]

        return jsonify({
            'file': log_file,
            'content': ''.join(selected_lines),
            'lines': selected_lines,
            'total_lines': total_lines,
            'showing': f"{start+1}-{end} of {total_lines}",
            'has_more': start > 0
        })
    except Exception as e:
        logging.error(f"Error reading log file: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/admin/diag/thread-dump', methods=['POST'])
@require_local_or_token
def admin_diag_thread_dump():
    """On-demand thread-stack dump for diagnosing a live hang.

    Calls `_dump_all_thread_stacks()` (app.py) which writes to BOTH
    the logger AND ~/Documents/Nunba/logs/startup_trace.log (the
    trace channel flushes immediately and survives GIL-held hangs).
    Returns the number of threads dumped + path to the trace file.

    Guards: local-or-token gate (no remote callers); on `central`
    topology this endpoint is DISABLED outright (TPO finding) because
    dumping all Python thread stacks from a multi-tenant cloud process
    leaks cross-tenant source-line info (filename:lineno of handlers
    currently executing other tenants' requests, plus partial locals
    visible in frame-bound generators).  On `regional` and `flat`
    topologies the local-or-token gate is sufficient — a single
    operator owns the box.

    Topology is read from the env var ``HEVOLVE_TOPOLOGY`` (values:
    ``flat`` | ``regional`` | ``central``; default ``flat``) since
    Nunba has no ``core.platform_paths.get_topology`` helper today.
    """
    # TPO finding: on central (multi-tenant cloud) deployments, thread
    # stacks leak cross-tenant frame-source info.  Disable outright.
    _topology = os.environ.get('HEVOLVE_TOPOLOGY', 'flat').strip().lower()
    if _topology == 'central':
        return jsonify({
            'error': 'disabled_on_central',
            'message': 'Thread dump disabled for tenant isolation',
        }), 403
    try:
        # Single canonical dumper lives in `core.diag` (refactor: 3 parallel
        # implementations across app.py + node_watchdog.py + this endpoint
        # collapsed into one).  Direct import — no module-lookup chain.
        from core.diag import dump_all_thread_stacks
        reason = (request.get_json(silent=True) or {}).get(
            'reason', 'admin-requested'
        )
        dump_all_thread_stacks(f"admin diag: {reason}")
        import threading as _t
        return jsonify({
            'success': True,
            'threads_dumped': _t.active_count(),
            'trace_file': os.path.join(
                os.path.expanduser('~'), 'Documents', 'Nunba',
                'logs', 'startup_trace.log',
            ),
            'reason': reason,
        })
    except Exception as e:
        logging.error(f"thread-dump admin endpoint failed: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/admin/diag/degradations', methods=['GET'])
@require_local_or_token
def admin_diag_degradations():
    """List every optional dependency that failed to import.

    Powered by `core.optional_import` — every `try: import X; except: pass`
    block in main.py was refactored to register failures here so operators
    can DIAGNOSE silent feature degradation without re-bundling with print
    statements.  The legacy pattern silently swallowed ImportError and the
    affected feature simply never worked, with no logged signal.

    Response:
      {
        success: True,
        count: 3,
        degradations: [
          {module, reason, error, first_failed_at, attempts},
          ...
        ]
      }

    Guards: local-or-token gate.  On central tier this list could leak
    paid-tier integration absence (info disclosure) — the SAME gate
    protecting /api/admin/diag/thread-dump is sufficient because the
    central-tier check there is policy-equivalent.
    """
    try:
        from core.optional_import import list_degradations
        items = list_degradations()
        return jsonify({
            'success': True,
            'count': len(items),
            'degradations': items,
        })
    except Exception as e:
        logging.error(f"degradations admin endpoint failed: {e}")
        return jsonify({'error': str(e)}), 500


# ── Trusted-publisher allowlist CRUD ─────────────────────────────────────
# Enterprise tenants can add their internal HF org to the trusted list
# WITHOUT a release.  Pre-refactor the list was a frozenset literal in
# this file, which made the field team route around it (told customers
# to pass `confirm_unverified=true` instead).  All three endpoints are
# local-or-token gated — same gate that protects the install flow.

@app.route('/api/admin/hub/allowlist', methods=['GET'])
@require_local_or_token
def admin_hub_allowlist_list():
    """Return the current trusted HF org allowlist."""
    try:
        from core.hub_allowlist import get_allowlist
        return jsonify({
            'success': True,
            'orgs': get_allowlist().list(),
        })
    except Exception as e:
        logging.error(f"hub allowlist list failed: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/admin/hub/allowlist', methods=['POST'])
@require_local_or_token
def admin_hub_allowlist_add():
    """Add an HF org to the trusted-publisher allowlist.

    Body: {org: 'acme-corp', reason: 'internal model registry'}
    """
    try:
        from core.hub_allowlist import get_allowlist
        data = request.get_json(silent=True) or {}
        org = data.get('org', '')
        reason = data.get('reason', '')
        get_allowlist().add(org, reason)
        return jsonify({'success': True, 'org': org, 'reason': reason})
    except ValueError as ve:
        # Validation failures land here — surface the message verbatim
        # so the operator UI can render it.
        return jsonify({'error': str(ve)}), 400
    except Exception as e:
        logging.error(f"hub allowlist add failed: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/admin/hub/allowlist/<path:org>', methods=['DELETE'])
@require_local_or_token
def admin_hub_allowlist_remove(org):
    """Remove an HF org from the trusted-publisher allowlist.

    Idempotent — returns 200 with `removed: false` if the org wasn't
    present, so the operator UI can call this safely on a stale list.
    """
    try:
        from core.hub_allowlist import get_allowlist
        removed = get_allowlist().remove(org)
        return jsonify({'success': True, 'removed': removed, 'org': org})
    except Exception as e:
        logging.error(f"hub allowlist remove failed: {e}")
        return jsonify({'error': str(e)}), 500


# ── MCP bearer-token surface for Claude Code setup UX ─────────────────────
# Background: commit f5b99d8 added `/api/mcp/local` bearer-token auth gate
# in HARTOS/integrations/mcp/mcp_http_bridge.py.  Pre-existing Claude Code
# installs use the old stdio-spawn `.claude/settings.local.json` config
# and have NO way to discover (a) the token value, (b) the new HTTP URL,
# or (c) the JSON snippet they need to paste.  Silent 403s ensue.
#
# These two endpoints power the Admin → Integrations → Claude Code card
# that shows + rotates the token.  Gated by `require_local_or_token` so
# only the local desktop user (or a caller with the Nunba admin token)
# can read/rotate — this is the same gate protecting `/thread-dump`.
#
# NOTE: token I/O lives in HARTOS — Nunba uses the PUBLIC contract
# `from integrations.mcp import get_mcp_token, rotate_mcp_token`.  The
# previous implementation reached into the private `_ensure_mcp_token`
# + `_MCP_TOKEN_CACHE` poke + `_mcp_token_path()` direct-file-write,
# which silently broke any time HARTOS renamed an internal symbol.
# rotate_mcp_token() handles HARTOS_MCP_TOKEN env-pinning gracefully.
_MCP_CONFIG_URL = 'http://localhost:5000/api/mcp/local'


def _mcp_config_snippet(token: str) -> str:
    """Return the JSON blob users paste into `.claude/settings.local.json`.

    Kept in sync with Claude Code's http-type MCP server schema
    (type:'http' + url + headers).  The bearer header is the SAME
    token file Claude Code would otherwise read on its own — we
    expose it here so non-technical users don't have to `cat` the
    file out of `%LOCALAPPDATA%/Nunba/mcp.token`.
    """
    return json.dumps({
        'mcpServers': {
            'hartos': {
                'type': 'http',
                'url': _MCP_CONFIG_URL,
                'headers': {
                    'Authorization': f'Bearer {token}',
                },
            },
        },
    }, indent=2)


@app.route('/api/admin/mcp/token', methods=['GET'])
@require_local_or_token
def admin_mcp_token_get():
    """Return the current MCP bearer token + ready-to-paste client config.

    Response:
      {
        token: '<bearer token from %LOCALAPPDATA%/Nunba/mcp.token>',
        url: 'http://localhost:5000/api/mcp/local',
        config_snippet: '<JSON blob for .claude/settings.local.json>',
        enabled: <bool>   # the copilot switch, so the page can render it
      }
    """
    try:
        # Use the PUBLIC HARTOS API — was reaching into the private
        # underscore-prefix `_ensure_mcp_token` which coupled Nunba's
        # release cadence to HARTOS internal naming.
        from integrations.coding_agent.claude_code_backend import copilot_enabled, reconcile_copilot_switch
        from integrations.mcp import get_mcp_token
        token = get_mcp_token()
        # The switch is shown as it is in force: an off marker that went
        # missing is put back from the owner's last answer before it is read.
        reconcile_copilot_switch()
        return jsonify({
            'token': token,
            'url': _MCP_CONFIG_URL,
            'config_snippet': _mcp_config_snippet(token),
            'enabled': copilot_enabled(),
        })
    except Exception as e:
        logging.error(f"mcp token admin endpoint failed: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/admin/mcp/enable', methods=['POST'])
@require_local_or_token
def admin_mcp_enable():
    """Switch the Claude Code copilot off/on: {"enabled": bool}.  Same shape
    as the provider switch.  Off gates claude_code_available(), so the expert
    tier stops routing to Claude and /api/mcp/local answers 503; the token is
    untouched, so on again costs no client reconfiguration (rotate does).
    Returns the state IN FORCE (HARTOS_COPILOT_ENABLED can pin it).

    The answer is recorded as the owner's copilot_access consent
    (switch_copilot), as the camera and screen switches record theirs; the
    off marker follows it.  This used to flip the marker alone: an OFF of
    2026-09-16 was ON again two months later because that one file was gone
    and nothing else said OFF."""
    try:
        from integrations.coding_agent.claude_code_backend import switch_copilot
        wanted = bool((request.get_json(force=True, silent=True) or {}).get('enabled', True))
        in_force = switch_copilot(wanted)
        return jsonify({'success': True, 'enabled': in_force,
                        'pinned_by_env': in_force != wanted})
    except Exception as e:
        logging.error(f"mcp enable admin endpoint failed: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/admin/mcp/token/rotate', methods=['POST'])
@require_local_or_token
def admin_mcp_token_rotate():
    """Regenerate the MCP bearer token.

    Overwrites `%LOCALAPPDATA%/Nunba/mcp.token` (or `~/.nunba/mcp.token`
    on Unix) with a fresh `secrets.token_urlsafe(32)` and invalidates
    the in-process cache on the HARTOS module so the next
    `/api/mcp/local` before_request hook picks the new value.

    Any live Claude Code clients using the old token will start
    getting 403s immediately — operator must re-paste the new
    `config_snippet` into `.claude/settings.local.json`.
    """
    try:
        # PUBLIC HARTOS API — replaces the previous reach into private
        # `_mcp_token_path()` + direct file write + private cache poke
        # (`_MCP_TOKEN_CACHE = new_token`).  HARTOS now owns the rotation
        # mechanism end-to-end; Nunba just calls the contract.
        # rotate_mcp_token() also handles HARTOS_MCP_TOKEN env-var pinning
        # gracefully (no-ops with a warning instead of overwriting an
        # operator-controlled secret).
        from integrations.mcp import rotate_mcp_token
        new_token = rotate_mcp_token()
        return jsonify({
            'token': new_token,
            'url': _MCP_CONFIG_URL,
            'config_snippet': _mcp_config_snippet(new_token),
            'rotated': True,
        })
    except Exception as e:
        logging.error(f"mcp token rotate endpoint failed: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/logs/download', methods=['GET'])
@require_local_or_token
def download_log():
    """Download a log file"""
    log_file = request.args.get('file')

    if not log_file:
        return jsonify({'error': 'file parameter required'}), 400

    # Security check (same as view_log)
    allowed_dirs = [
        DEFAULT_LOG_DIR,
        os.path.join(os.path.expanduser('~'), 'Documents', 'HevolveAi Agent Companion', 'logs'),
        os.path.join(os.path.expanduser('~'), 'Documents', 'Nunba', 'logs'),
    ]

    log_path = os.path.realpath(log_file)  # realpath resolves symlinks to prevent traversal
    is_allowed = any(log_path.startswith(os.path.realpath(d)) for d in allowed_dirs)

    if not is_allowed:
        return jsonify({'error': 'Access denied'}), 403

    if not os.path.exists(log_path):
        return jsonify({'error': 'Log file not found'}), 404

    return send_file(log_path, as_attachment=True, download_name=os.path.basename(log_path))


@app.route('/logs/clear', methods=['POST'])
@require_local_or_token
def clear_log():
    """Clear a log file (truncate to empty)"""
    data = request.get_json() or {}
    log_file = data.get('file')

    if not log_file:
        return jsonify({'error': 'file parameter required'}), 400

    # Security check
    allowed_dirs = [
        DEFAULT_LOG_DIR,
        os.path.join(os.path.expanduser('~'), 'Documents', 'HevolveAi Agent Companion', 'logs'),
        os.path.join(os.path.expanduser('~'), 'Documents', 'Nunba', 'logs'),
    ]

    log_path = os.path.realpath(log_file)  # realpath resolves symlinks to prevent traversal
    is_allowed = any(log_path.startswith(os.path.realpath(d)) for d in allowed_dirs)

    if not is_allowed:
        return jsonify({'error': 'Access denied'}), 403

    if not os.path.exists(log_path):
        return jsonify({'error': 'Log file not found'}), 404

    try:
        with open(log_path, 'w') as f:
            f.write('')  # Truncate
        logging.info(f"Log file cleared: {log_path}")
        return jsonify({'success': True, 'message': f'Log file cleared: {os.path.basename(log_path)}'})
    except Exception as e:
        logging.error(f"Error clearing log file: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/logs/open-folder', methods=['GET'])
@require_local_or_token
def open_logs_folder():
    """Open the logs folder in file explorer"""
    try:
        from desktop.platform_utils import open_file_browser
        open_file_browser(DEFAULT_LOG_DIR)
        return jsonify({'success': True, 'path': DEFAULT_LOG_DIR})
    except Exception as e:
        logging.error(f"Error opening logs folder: {e}")
        return jsonify({'error': str(e)}), 500


initialize_indicator_window()

# ============== LangChain Service Auto-Start ==============

_langchain_process = None

def _is_port_in_use(port):
    """Check if a port is already in use"""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(('localhost', port)) == 0


def start_langchain_service():
    """Start hart_intelligence (hart_intelligence_entry.py) as a background subprocess on port 6777.

    Skips subprocess if hart-backend is available in-process (pip-installed),
    since the adapter will use direct test_client calls instead.
    """
    global _langchain_process
    import atexit

    # In bundled mode, never launch LangChain as a subprocess.
    # Tier-1 is import-only; Tier-2 is llama.cpp. No ports needed.
    if os.environ.get('NUNBA_BUNDLED') or getattr(sys, 'frozen', False):
        # `_hartos_backend_available` is set by a background thread that
        # imports `hart_intelligence` (takes 15-30s on first boot because
        # LangChain + hevolveai pulls are heavy).  Checking synchronously
        # the moment the main boot thread reaches here gives a FALSE-
        # NEGATIVE warning — the thread hasn't finished yet, but Tier-1
        # will be active shortly.  Wait briefly for a definitive answer
        # before emitting status, and if still pending, log as INFO (not
        # WARNING) so it isn't mistaken for a hard failure.
        def _report_tier_status():
            from routes.hartos_backend_adapter import (
                _hartos_backend_available as _avail,
            )
            from routes.hartos_backend_adapter import (
                _hartos_initialized as _done,
            )
            if _avail:
                logging.info("hart-backend available in-process (bundled), no subprocess needed")
            elif _done:
                # Init finished AND failed — this is a real failure
                logging.warning(
                    "hart-backend import failed in bundled mode — chat will use llama.cpp fallback",
                )
            else:
                # Still in flight — schedule a retry log shortly
                logging.info(
                    "hart-backend Tier-1 init in progress (background thread); "
                    "the adapter will log 'Tier-1 ACTIVE' when ready.",
                )

        try:
            _report_tier_status()
        except Exception as ex:
            logging.error(f"hartos_backend_adapter import failed in bundled mode: {ex}")
        return

    # Standalone mode: skip subprocess if hart-backend is directly available
    try:
        from routes.hartos_backend_adapter import _hartos_backend_available
        if _hartos_backend_available:
            logging.info("hart-backend available in-process, skipping LangChain subprocess on port 6777")
            return
    except Exception as ex:
        logging.error(f"hartos_backend_adapter import failed in main2: {ex}")

    langchain_port = 6777
    langchain_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 '..', 'HARTOS')
    # Prefer hart_intelligence_entry.py (actual implementation) with fallback to hart_intelligence.py (alias)
    langchain_script = os.path.join(langchain_dir, 'hart_intelligence_entry.py')
    if not os.path.isfile(langchain_script):
        langchain_script = os.path.join(langchain_dir, 'hart_intelligence.py')

    if not os.path.isfile(langchain_script):
        logging.warning(f"hart_intelligence service script not found in {langchain_dir}")
        return

    if _is_port_in_use(langchain_port):
        logging.info(f"LangChain service already running on port {langchain_port}")
        return

    try:
        creation_flags = 0
        if sys.platform == 'win32':
            creation_flags = subprocess.CREATE_NO_WINDOW

        # Was DEVNULL — crashes left zero diagnostic. Pipe stdio to a
        # tailable log file so the watchdog has something to grep.
        _lc_log = _open_lc_subprocess_log()
        _langchain_process = subprocess.Popen(
            [sys.executable, langchain_script],
            cwd=os.path.abspath(langchain_dir),
            stdout=_lc_log, stderr=_lc_log,
            creationflags=creation_flags,
        )
        logging.info(f"LangChain service starting (PID {_langchain_process.pid}) "
                     f"on port {langchain_port}")

        # Poll for readiness (up to 10 seconds)
        for i in range(20):
            time.sleep(0.5)
            if _is_port_in_use(langchain_port):
                logging.info(f"LangChain service ready on port {langchain_port}")
                break
        else:
            logging.warning("LangChain service did not become ready within 10 seconds")

        def _cleanup_langchain():
            if _langchain_process and _langchain_process.poll() is None:
                logging.info("Shutting down LangChain service")
                _langchain_process.terminate()
                try:
                    _langchain_process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    _langchain_process.kill()

        atexit.register(_cleanup_langchain)

    except Exception as e:
        logging.error(f"Failed to start LangChain service: {e}")


# ============== LangChain Service Watchdog ==============

_WATCHDOG_POLL_INTERVAL = 30    # seconds between health checks
_WATCHDOG_FAIL_THRESHOLD = 3    # consecutive failures before restart
_WATCHDOG_RESTART_COOLDOWN = 30 # seconds to wait after restart before checking again
_WATCHDOG_MAX_RESTARTS = 5      # max restarts before giving up (prevents restart loops)
_watchdog_restart_count = 0


def _langchain_health_check(port):
    """Check if the LangChain service on the given port is healthy.

    Tries GET /status first (hart_intelligence Flask app), then falls back
    to a simple TCP connect check. Returns True if the service responds.
    """
    try:
        resp = requests.get(f'http://localhost:{port}/status', timeout=5)
        return resp.status_code == 200
    except Exception:
        pass

    # Fallback: raw TCP connect (service is up but might not have /status)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(3)
            return s.connect_ex(('localhost', port)) == 0
    except Exception:
        return False


def _langchain_watchdog():
    """Daemon thread that monitors the LangChain subprocess and restarts it on failure.

    Only runs when a subprocess was launched by start_langchain_service().
    Skipped entirely in bundled mode or when hart-backend is available in-process.

    Behaviour:
        1. Polls the LangChain health endpoint every _WATCHDOG_POLL_INTERVAL seconds.
        2. On 3 consecutive failures, kills the existing process and restarts it.
        3. After restart, waits _WATCHDOG_RESTART_COOLDOWN seconds before checking again.
        4. Stops retrying after _WATCHDOG_MAX_RESTARTS to avoid infinite loops.
    """
    global _langchain_process, _watchdog_restart_count

    wdlog = logging.getLogger('LangChainWatchdog')
    wdlog.info("[WATCHDOG] LangChain watchdog started")
    _hb_register('langchain-watchdog',
                 expected_interval=max(60.0, _WATCHDOG_POLL_INTERVAL * 2))

    # Wait for initial startup to complete (give the service time to boot)
    _hb_sleep('langchain-watchdog', _WATCHDOG_RESTART_COOLDOWN)

    langchain_port = 6777
    langchain_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 '..', 'HARTOS')
    # Prefer hart_intelligence_entry.py (actual implementation) with fallback to hart_intelligence.py (alias)
    langchain_script = os.path.join(langchain_dir, 'hart_intelligence_entry.py')
    if not os.path.isfile(langchain_script):
        langchain_script = os.path.join(langchain_dir, 'hart_intelligence.py')

    consecutive_failures = 0

    while True:
        try:
            # If we have exhausted max restarts, stop monitoring
            if _watchdog_restart_count >= _WATCHDOG_MAX_RESTARTS:
                wdlog.error(
                    f"[WATCHDOG] Max restarts reached ({_WATCHDOG_MAX_RESTARTS}). "
                    "Stopping watchdog. Chat will fall back to llama.cpp."
                )
                return

            # Health check
            healthy = _langchain_health_check(langchain_port)

            if healthy:
                if consecutive_failures > 0:
                    wdlog.info(
                        f"[WATCHDOG] LangChain recovered after {consecutive_failures} "
                        f"failure(s) (port {langchain_port})"
                    )
                consecutive_failures = 0
                _hb_sleep('langchain-watchdog', _WATCHDOG_POLL_INTERVAL)
                continue

            # Service is not healthy
            consecutive_failures += 1
            wdlog.warning(
                f"[WATCHDOG] LangChain health check failed "
                f"({consecutive_failures}/{_WATCHDOG_FAIL_THRESHOLD}) "
                f"on port {langchain_port}"
            )

            if consecutive_failures < _WATCHDOG_FAIL_THRESHOLD:
                _hb_sleep('langchain-watchdog', _WATCHDOG_POLL_INTERVAL)
                continue

            # --- Threshold reached: restart the service ---
            wdlog.warning(
                f"[WATCHDOG] {_WATCHDOG_FAIL_THRESHOLD} consecutive failures. "
                "Attempting restart..."
            )

            # Kill existing process if it exists
            if _langchain_process is not None:
                try:
                    if _langchain_process.poll() is None:
                        wdlog.info(
                            f"[WATCHDOG] Terminating stale LangChain process "
                            f"(PID {_langchain_process.pid})"
                        )
                        _langchain_process.terminate()
                        try:
                            _langchain_process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            wdlog.warning("[WATCHDOG] Graceful terminate timed out, killing process")
                            _langchain_process.kill()
                            _langchain_process.wait(timeout=3)
                    else:
                        wdlog.info(
                            f"[WATCHDOG] LangChain process already exited "
                            f"(returncode={_langchain_process.returncode})"
                        )
                except Exception as kill_err:
                    wdlog.error(f"[WATCHDOG] Error killing LangChain process: {kill_err}")
                _langchain_process = None

            # Verify the script still exists
            if not os.path.isfile(langchain_script):
                wdlog.error(
                    f"[WATCHDOG] LangChain script not found: {langchain_script}. "
                    "Cannot restart."
                )
                return

            # Start the service again
            try:
                creation_flags = 0
                if sys.platform == 'win32':
                    creation_flags = subprocess.CREATE_NO_WINDOW

                _lc_log = _open_lc_subprocess_log()
                _langchain_process = subprocess.Popen(
                    [sys.executable, langchain_script],
                    cwd=os.path.abspath(langchain_dir),
                    stdout=_lc_log, stderr=_lc_log,
                    creationflags=creation_flags,
                )
                _watchdog_restart_count += 1
                wdlog.info(
                    f"[WATCHDOG] LangChain service restarted "
                    f"(PID {_langchain_process.pid}, "
                    f"restart {_watchdog_restart_count}/{_WATCHDOG_MAX_RESTARTS})"
                )

                # Poll for readiness (up to 15 seconds)
                ready = False
                for _ in range(30):
                    time.sleep(0.5)
                    if _is_port_in_use(langchain_port):
                        ready = True
                        break

                if ready:
                    wdlog.info(
                        f"[WATCHDOG] LangChain service recovered on port {langchain_port}"
                    )
                else:
                    wdlog.warning(
                        "[WATCHDOG] LangChain service did not become ready "
                        "within 15 seconds after restart"
                    )

            except Exception as start_err:
                wdlog.error(f"[WATCHDOG] Failed to restart LangChain service: {start_err}")

            # Reset failure counter and apply cooldown
            consecutive_failures = 0
            _hb_sleep('langchain-watchdog', _WATCHDOG_RESTART_COOLDOWN)

        except Exception as e:
            # Watchdog must never crash — catch everything and keep going
            wdlog.error(f"[WATCHDOG] Unexpected error in watchdog loop: {e}")
            _hb_sleep('langchain-watchdog', _WATCHDOG_POLL_INTERVAL)


_vision_service = None  # Global VisionService instance (accessed by chatbot_routes)


def _start_vision_service():
    """Start the VisionService in a daemon thread if GPU is available.

    Uses core.optional_import so a missing `integrations.vision` lands in
    /api/admin/diag/degradations (operator can see WHY visual context is
    silent) instead of the legacy `except ImportError: pass` pattern.
    """
    global _vision_service
    from core.optional_import import optional_import
    _vmod = optional_import(
        'integrations.vision',
        reason='HARTOS visual context (MiniCPM VLM sidecar)',
    )
    if _vmod is None:
        return
    try:
        _vision_service = _vmod.VisionService(
            ws_port=int(os.environ.get('VISION_WS_PORT', 5460)),
            minicpm_port=int(os.environ.get('HEVOLVE_MINICPM_PORT', 9891)),
        )
        _vision_service.start()
        # Canonical singleton registration — mirrors the new instance to
        # all 3 storage locations (cache + __main__ + hart_intelligence_entry
        # if loaded) so every consumer chain sees the same object.
        # Single writer = no drift between bundled (__main__) and HARTOS
        # canonical (_hie._vision_service) lookups.
        try:
            from routes import chatbot_routes as _cb_routes
            _cb_routes._set_vision_service(_vision_service)
        except Exception as _reg_err:
            logging.warning(
                f"VisionService singleton registration skipped: {_reg_err}"
            )
        logging.info("VisionService started (MiniCPM sidecar + frame receiver)")
    except Exception as e:
        logging.warning(f"VisionService failed to start: {e}")


_bg_services_started = False

def start_background_services():
    """Start all background services: LangChain, vision, TTS warm-up.

    Called from both `python main.py` (direct) and `app.py` (frozen exe import).
    Guarded — only runs once per process.
    """
    global _bg_services_started
    if _bg_services_started:
        logging.debug("Background services already started — skipping")
        return
    _bg_services_started = True

    # Start embedded WAMP router (port 8088) for realtime push — but ONLY
    # when we actually need cross-process messaging:
    #   (a) At least one non-web channel adapter is registered (Telegram,
    #       Discord, WhatsApp, Slack, etc. — these need WAMP for chat/agent
    #       push from Flask to the adapter thread), OR
    #   (b) At least one mobile peer is known via peer_link discovery.
    # On a fresh install with no channels or peers, the local SPA uses
    # SSE fallback for its realtime needs — saves ~80–120 MB resident memory
    # (Twisted reactor + Autobahn router + connection registry).
    #
    # Woken on demand as of 2026-08-19.  HARTOS's ChannelRegistry.register
    # emits 'channel.registered' on the shared core.platform EventBus and
    # _wamp_ensure_if_needed() below re-runs THIS SAME predicate -- the
    # trigger never re-implements the rule, so there is one decision site
    # for "is WAMP needed?", evaluated at boot and again whenever an input
    # moves.  A peer discovered after boot is still not covered: peer_link
    # has no equivalent emit yet, so that leg stays boot-only.
    def _wamp_is_needed() -> tuple[bool, str]:
        try:
            # Observe the singleton without creating it: get_registry()
            # constructs on first call, and a boot-time predicate must not
            # instantiate the channel registry just to find it empty.
            from integrations.channels import registry as _ch_registry
            _adapters = getattr(_ch_registry._registry, '_adapters', None) or {}
            _non_web = [ct for ct in _adapters if ct != 'web']
            if _non_web:
                return True, f"channels={_non_web}"
        except Exception:
            pass
        try:
            # core.peer_link is the canonical manager.  The previous path was
            # dead three ways: there is no 'hevolve' package, no
            # get_peer_link_manager(), and no get_active_peers() method -- so
            # the getattr default returned [] even if the import had worked.
            # This leg could never report a peer.  active_links counts links
            # in the connected state.  get_link_manager() allocates the
            # singleton if absent; __init__ opens no socket and starts no
            # thread (that is start()), so this stays read-only.
            from core.peer_link import get_link_manager
            pm = get_link_manager()
            if pm and (pm.get_status() or {}).get('active_links'):
                return True, "mobile peer discovered"
        except Exception:
            pass
        return False, ""

    def _wamp_ensure_if_needed(trigger: str = 'boot') -> None:
        """The ONE place that decides whether the router should be running.

        _wamp_is_needed() above is the only predicate; this is the only
        actuator.  Called at boot and re-called whenever an input to that
        predicate changes, so "is WAMP needed?" is never answered in two
        places.  A trigger must not re-implement the rule -- it only says
        "the inputs moved, look again".  ensure_wamp_running is
        is_running()-guarded and start_wamp_router holds _state_lock across
        check-and-spawn, so repeat calls are no-ops.
        """
        _needed, _reason = _wamp_is_needed()
        if not _needed:
            if trigger == 'boot':
                logging.info(
                    "WAMP router deferred — no non-web channels or mobile "
                    "peers at boot (SSE handles local realtime, saves "
                    "~100MB; re-checked whenever a channel/peer arrives)",
                )
            return
        try:
            from wamp_router import ensure_wamp_running
            ensure_wamp_running(reason=f"{_reason} [{trigger}]")
            logging.info(
                "Embedded WAMP router ensured on port %s (reason: %s, trigger: %s)",
                os.environ.get('NUNBA_WAMP_PORT', '8088'), _reason, trigger,
            )
        except Exception as e:
            logging.warning(
                "WAMP router failed to start (realtime will use SSE fallback): %s", e,
            )

    _wamp_ensure_if_needed('boot')

    # Re-evaluate when an input to _wamp_is_needed() changes.  HARTOS
    # cannot import wamp_router, so ChannelRegistry.register emits
    # 'channel.registered' on the shared EventBus and we re-run the SAME
    # predicate here.  No second rule, no second actuator.
    try:
        from core.platform.registry import get_registry
        _evt_bus = get_registry().get('events')
        if _evt_bus:
            _evt_bus.on(
                'channel.registered',
                lambda topic, data: _wamp_ensure_if_needed('channel.registered'),
            )
            logging.info("WAMP re-evaluation subscriber registered")
    except Exception as e:
        logging.debug("WAMP re-evaluation subscriber skipped: %s", e)

    # Start LangChain service in background thread (non-blocking)
    langchain_thread = threading.Thread(target=start_langchain_service, daemon=True)
    langchain_thread.start()

    # Start LangChain watchdog (monitors subprocess health, auto-restarts on failure).
    # Only needed when LangChain runs as a subprocess (standalone, non-bundled mode).
    _should_watchdog = not (os.environ.get('NUNBA_BUNDLED') or getattr(sys, 'frozen', False))
    if _should_watchdog:
        try:
            from routes.hartos_backend_adapter import _hartos_backend_available
            if _hartos_backend_available:
                _should_watchdog = False  # in-process, no subprocess to watch
        except Exception:
            pass  # import failed, subprocess might be needed

    if _should_watchdog:
        watchdog_thread = threading.Thread(
            target=_langchain_watchdog, daemon=True, name='LangChainWatchdog'
        )
        watchdog_thread.start()
        logging.info("LangChain watchdog thread started")
    else:
        logging.info("LangChain watchdog skipped (in-process or bundled mode)")

    # Start VisionService (MiniCPM + frame receiver) in daemon thread
    vision_thread = threading.Thread(target=_start_vision_service, daemon=True)
    vision_thread.start()

    # Start streaming STT WebSocket server (faster-whisper, real-time mic input).
    # Whisper model loads lazily on first transcription — NOT at server start.
    # This prevents whisper from claiming 3GB GPU VRAM before F5-TTS needs it.
    try:
        from integrations.service_tools.whisper_tool import start_stt_stream_server
        stt_port = start_stt_stream_server()
        if stt_port:
            logging.info(f"Streaming STT WebSocket server started on port {stt_port}")
    except Exception as e:
        logging.debug(f"Streaming STT server skipped: {e}")

    # Who spoke when is HARTOS's speaker-turns worker (C3), started on need by
    # the open mic; the whisperx diarization sidecar started here is deleted
    # (HARTOS rv_c3 F1: no install shipped whisperx, no client used :8004).

    # Warm-up TTS engine in background with user's preferred language
    # so the correct GPU engine (Indic Parler, CosyVoice3, Chatterbox Turbo)
    # is loaded BEFORE the first TTS request — no cold-start delay.
    # Wall-clock deadline for the warmup thread (seconds). A stalled
    # probe or hung HF download would otherwise block first-message
    # synth indefinitely — see WARMUP_TIMEOUT watchdog below.
    WARMUP_TIMEOUT = 180

    def _warmup_tts():
        """TTS engine warmup. Bounded by WARMUP_TIMEOUT (seconds) via
        the watchdog thread created at the bottom of the outer scope —
        the watchdog calls tts_thread.join(timeout=WARMUP_TIMEOUT) and
        logs a clear 'warmup exceeded' message if the probe is stuck,
        then lets the foreground request carry the cold-start penalty.
        """
        _hb_register('tts-warmup', expected_interval=30.0)
        try:
            if os.environ.get('NUNBA_DISABLE_TTS'):
                return

            # Pre-check CUDA torch via clean subprocess (avoids stub pollution).
            # Must run BEFORE importing tts_engine so the cache is primed.
            from tts._torch_probe import check_cuda_available
            _cuda_ok = check_cuda_available()

            # Read user's preferred language BEFORE probing backends — only probe
            # engines that appear in this language's ladder.  Avoids installing F5
            # (voice-cloning) for users who speak English/Tamil/Hindi and don't
            # need it.
            #
            # SINGLE source of truth: core.user_lang.get_preferred_lang().
            # The prior default-then-read pattern was responsible for the
            # "Chatterbox Turbo auto-installed for a Tamil user" bug — when
            # hart_language.json was 'ta' but warmup started before the file
            # existed (first boot) OR before set_language() had a chance to
            # flip, the 'en' default won and the English ladder installed.
            try:
                from core.user_lang import get_preferred_lang
                preferred_lang = get_preferred_lang() or 'en'
            except Exception as _lang_exc:
                # core.user_lang is the SINGLE source of truth for
                # `hart_language.json`.  The previous fallback re-read
                # the JSON inline, but with a different key name
                # ('language' vs 'preferred_lang') than the canonical
                # reader uses — a drift vector waiting to bite.  HARTOS
                # is a hard pip dependency in every shipped build, so
                # if this except branch fires we have a deeper problem
                # than language detection; log it loudly and keep 'en'.
                logging.error(
                    "core.user_lang unavailable in TTS warmup (%s); "
                    "falling back to 'en'. This indicates a HARTOS "
                    "import / packaging regression — investigate.",
                    _lang_exc,
                )
                preferred_lang = 'en'

            # Import TTSEngine class first (just the class, not get_tts_engine singleton)
            # so we can prime its cache BEFORE it constructs the engine
            from tts.tts_engine import TTSEngine
            if _cuda_ok:
                TTSEngine._import_check_cache['_torch_cuda'] = True
                logging.info("TTS: CUDA torch verified via subprocess — GPU TTS enabled")
                # Filter backends to only those in this language's ladder.
                #
                # Empty-ladder fallback: an unknown `preferred_lang` (e.g.
                # user set 'xx' by mistake) would otherwise produce an
                # empty set → the _ladder_backends filter becomes a no-op
                # AND every backend gets probed/installed (the opposite of
                # the intended lang-scoped install).  Fallback to a
                # deterministic minimal set so the worst case is "piper
                # CPU only" rather than "install-everything".
                _ladder_engines = set()
                try:
                    from integrations.channels.media.tts_router import LANG_ENGINE_PREFERENCE
                    _ladder_engines = set(LANG_ENGINE_PREFERENCE.get(preferred_lang, []))
                except Exception:
                    pass
                if not _ladder_engines:
                    # Minimal fallback: Piper is bundled, always runnable.
                    logging.warning(
                        "TTS: no ladder for lang=%r — falling back to minimal "
                        "backend set ['piper'] instead of probing every backend",
                        preferred_lang,
                    )
                    _ladder_engines = {'piper'}
                # Map engine_id → backend name (same as in TTSEngine._BACKEND_TO_REGISTRY_KEY)
                _ladder_backends = set()
                try:
                    for _eid in _ladder_engines:
                        # engine_id like 'chatterbox_turbo' → backend 'chatterbox_turbo'
                        _ladder_backends.add(_eid)
                except Exception:
                    pass

                # Prime TTSEngine._import_check_cache using the SAME
                # probe + cache-key schema that _can_run_backend uses, so
                # the warm-up result is actually consumed at request time.
                #
                # Source of truth: TTSEngine._get_required_package(backend)
                # derives the import name from HARTOS ENGINE_REGISTRY —
                # e.g. chatterbox_turbo → 'chatterbox' (NOT the registry
                # key 'chatterbox_turbo'), indic_parler → 'parler_tts'
                # (NOT 'indic_parler'). Using _BACKEND_TO_REGISTRY_KEY
                # values here was double-wrong: (a) registry keys are
                # bridge IDs not import names, and (b) the cache key the
                # dispatcher looks up is f'venv:{backend}' for venv
                # backends, so even a passing probe would leave the
                # cache miss in place.
                from tts.tts_engine import (
                    _BACKEND_TO_REGISTRY_KEY,
                    _is_venv_backend,
                    _probe_backend_runnable,
                )
                for _be in _BACKEND_TO_REGISTRY_KEY:
                    if _ladder_backends and _be not in _ladder_backends:
                        logging.debug(f"TTS: skipping probe of {_be} (not in {preferred_lang} ladder)")
                        continue
                    _imp = TTSEngine._get_required_package(_be)
                    if not _imp:
                        continue  # backend has no pip dep (piper/espeak) — skip probe
                    if _probe_backend_runnable(_be, _imp):
                        _cache_key = f'venv:{_be}' if _is_venv_backend(_be) else _imp
                        TTSEngine._import_check_cache[_cache_key] = True
                        logging.info(f"TTS: backend {_be} ({_imp}) verified runnable")
            # NOW create the engine — cache is primed, _can_run_backend will find entries
            from tts.tts_engine import get_tts_engine
            engine = get_tts_engine()

            # If GPU detected but the CUDA ctranslate2 runtime is missing,
            # install it NOW so faster-whisper STT runs on GPU (float16)
            # instead of CPU int8 — CPU int8 can't sustain realtime streaming
            # (29s cold load + can't keep the interim cadence). Independent of
            # CUDA torch: faster-whisper runs on CTranslate2, not torch. Gated
            # by should_install_gpu_ctranslate2(): a no-op once installed, and
            # once an install failed on this build (retried after an update or
            # from AI setup) instead of re-running pip every boot.
            try:
                from tts.package_installer import should_install_gpu_ctranslate2
                if should_install_gpu_ctranslate2():
                    logging.info("STT: GPU detected — installing CUDA ctranslate2 for GPU whisper...")
                    from tts.package_installer import install_gpu_ctranslate2
                    def _ct2_progress(msg):
                        logging.info(f"CUDA ctranslate2: {msg}")
                        try:
                            from integrations.social.realtime import publish_event
                            publish_event('setup_progress', {
                                'type': 'setup_progress',
                                'job_type': 'cuda_ctranslate2',
                                'status': 'loading',
                                'message': msg,
                            })
                        except Exception:
                            pass
                    _ct2_ok, _ct2_msg = install_gpu_ctranslate2(progress_cb=_ct2_progress)
                    logging.info(
                        "CUDA ctranslate2 installed — GPU STT active on next restart"
                        if _ct2_ok else f"CUDA ctranslate2 not installed: {_ct2_msg}")
                    # Terminal event.  Demopage decides card completion from
                    # Boolean(data.complete) — NOT from `status` — so a job that
                    # never emits `complete` leaves its card pinned at "loading"
                    # forever.  This install emitted no terminal event at all,
                    # which is why the STT setup card never came down.
                    # Emit on BOTH outcomes: a failed install has to close its
                    # card too, or the user watches a spinner for work that has
                    # already stopped.
                    try:
                        from integrations.social.realtime import publish_event
                        publish_event('setup_progress', {
                            'type': 'setup_progress',
                            'job_type': 'cuda_ctranslate2',
                            'status': 'done' if _ct2_ok else 'error',
                            'complete': True,
                            'message': (
                                "GPU speech-to-text ready on next restart"
                                if _ct2_ok else f"GPU STT unavailable: {_ct2_msg}"),
                        })
                    except Exception:
                        pass
            except Exception as _ct2_err:
                logging.debug(f"CUDA ctranslate2 auto-install skipped: {_ct2_err}")

            # If GPU detected but CUDA torch not installed, install it NOW
            # (blocking) so GPU TTS works on first launch. Shows progress via
            # WAMP push so the UI can display download status.
            try:
                from tts.package_installer import has_nvidia_gpu, is_cuda_torch
                if has_nvidia_gpu() and not is_cuda_torch():
                    logging.info("TTS: GPU detected — installing CUDA PyTorch (first launch, ~2.5GB)...")
                    from tts.package_installer import install_gpu_torch
                    def _progress(msg):
                        logging.info(f"CUDA torch: {msg}")
                        try:
                            from integrations.social.realtime import publish_event
                            publish_event('setup_progress', {
                                'type': 'setup_progress',
                                'job_type': 'cuda_torch',
                                'status': 'loading',
                                'message': msg,
                            })
                        except Exception:
                            pass
                    ok, msg = install_gpu_torch(progress_cb=_progress)
                    if ok:
                        logging.info("CUDA torch installed — GPU TTS active on next restart")
                        # Notify user in their language that voice is upgrading
                        _voice_msgs = {
                            'en': "I'm upgrading my voice. Next time we talk, I'll sound much better.",
                            'ta': "என் குரலை மேம்படுத்திக்கொண்டிருக்கிறேன். அடுத்த முறை இன்னும் நன்றாக பேசுவேன்.",
                            'hi': "मैं अपनी आवाज़ बेहतर कर रहा हूँ. अगली बार और अच्छा लगेगा.",
                            'bn': "আমার গলা আপগ্রেড করছি। পরের বার আরও ভালো শোনাবে।",
                            'te': "నా గొంతు అప్‌గ్రేడ్ చేస్తున్నాను. తర్వాత మాట్లాడినప్పుడు బాగుంటుంది.",
                            'kn': "ನನ್ನ ಧ್ವನಿ ಅಪ್‌ಗ್ರೇಡ್ ಮಾಡ್ತಿದ್ದೀನಿ. ಮುಂದಿನ ಸಲ ಇನ್ನೂ ಚೆನ್ನಾಗಿ ಮಾತಾಡ್ತೀನಿ.",
                            'ml': "എന്റെ ശബ്ദം അപ്‌ഗ്രേഡ് ചെയ്യുന്നു. അടുത്ത തവണ കൂടുതല്‍ നന്നായി സംസാരിക്കാം.",
                            'gu': "મારો અવાજ સુધારી રહ્યો છું. આવતી વખતે વધુ સારું લાગશે.",
                            'mr': "माझा आवाज सुधारतोय. पुढच्या वेळी अजून छान वाटेल.",
                            'pa': "ਮੈਂ ਆਪਣੀ ਆਵਾਜ਼ ਬਿਹਤਰ ਕਰ ਰਿਹਾ ਹਾਂ. ਅਗਲੀ ਵਾਰ ਹੋਰ ਵਧੀਆ ਲੱਗੇਗਾ.",
                            'ur': "میں اپنی آواز بہتر کر رہا ہوں۔ اگلی بار اور اچھا لگے گا۔",
                            'ne': "मेरो आवाज सुधार्दैछु। अर्को पटक झन राम्रो सुनिनेछ।",
                            'or': "ମୋ ସ୍ବର ଉନ୍ନତ କରୁଛି। ପରବର୍ତ୍ତୀ ଥର ଆହୁରି ଭଲ ଲାଗିବ।",
                            'as': "মোৰ মাত উন্নত কৰি আছোঁ। পিছৰবাৰ আৰু ভাল লাগিব।",
                            'sa': "मम स्वरं सुधारयामि। अग्रिमे वारे श्रेष्ठतरं भविष्यति।",
                            'ja': "声をアップグレード中。次に話す時はもっと自然に聞こえるよ。",
                            'ko': "목소리를 업그레이드하고 있어요. 다음에 만나면 더 좋아질 거예요.",
                            'zh': "正在升级我的声音。下次聊天时会好听很多。",
                            'es': "Estoy mejorando mi voz. La próxima vez sonaré mucho mejor.",
                            'fr': "J'améliore ma voix. La prochaine fois, ce sera beaucoup mieux.",
                            'de': "Ich verbessere meine Stimme. Nächstes Mal klinge ich viel besser.",
                            'it': "Sto migliorando la mia voce. La prossima volta sarà molto meglio.",
                            'pt': "Estou melhorando minha voz. Na próxima vez vai soar muito melhor.",
                            'ar': "أحسّن صوتي. المرة القادمة سيكون أفضل بكثير.",
                            'ru': "Улучшаю свой голос. В следующий раз буду звучать намного лучше.",
                        }
                        _vmsg = _voice_msgs.get(preferred_lang, _voice_msgs['en'])
                        try:
                            from integrations.social.realtime import publish_event
                            publish_event('setup_progress', {
                                'type': 'setup_progress',
                                'job_type': 'cuda_torch',
                                'status': 'done',
                                # `status` alone never closed the card: Demopage
                                # reads Boolean(data.complete).  Both keys are
                                # sent — `status` for any log/consumer already
                                # reading it, `complete` for the card contract.
                                'complete': True,
                                'message': _vmsg,
                            })
                        except Exception:
                            pass
                    else:
                        # "Still installing" is NOT "no GPU". This branch used to
                        # log every non-success as "using CPU TTS", so a held
                        # install lock — a sibling worker doing the exact same
                        # 2.5GB download — pinned the session to CPU one second
                        # after that worker started, on every boot. See the
                        # INSTALL_IN_PROGRESS rationale in
                        # tts/package_installer.install_gpu_torch.
                        from tts.package_installer import INSTALL_IN_PROGRESS
                        if str(msg).startswith(INSTALL_IN_PROGRESS):
                            logging.info(
                                "CUDA torch still installing: %s — NOT "
                                "downgrading to CPU TTS", msg)
                        else:
                            logging.warning(
                                f"CUDA torch install failed: {msg} — using CPU TTS")
                            # Close the card on real failure only.  The
                            # INSTALL_IN_PROGRESS leg above deliberately does
                            # NOT emit: a sibling worker is still downloading,
                            # so its card must stay up and keep ticking.
                            try:
                                from integrations.social.realtime import publish_event
                                publish_event('setup_progress', {
                                    'type': 'setup_progress',
                                    'job_type': 'cuda_torch',
                                    'status': 'error',
                                    'complete': True,
                                    'message': f"Voice upgrade unavailable: {msg}",
                                })
                            except Exception:
                                pass
            except Exception:
                pass

            # Pre-load the voices AFTER llama-server is ready: no voice is
            # chosen before that, for choosing one books its GPU room (#310).
            # Wait for llama-server to finish loading so VRAM settles.
            # Then force each voice's model load via a test synthesis.
            # The _synth_lock serializes with chat threads (no race condition).
            # The port is the one this node's llama config names (its
            # server_port; 8082 on the owner's desktop).  A fixed :8080 found
            # no llama-server there, so this waited out all 90 s (walk
            # 2026-11-23).
            from llama.llama_config import get_llama_endpoint
            _llm_health = f"{get_llama_endpoint()}/health"
            logging.info(f"TTS warm-up: waiting for llama-server ({_llm_health}) "
                         f"to settle before the voice pre-load...")
            for _llm_wait in range(30):  # up to 90s
                try:
                    import urllib.request as _ur
                    _h = _ur.urlopen(_llm_health, timeout=2)
                    _status = _h.read()
                    _h.close()
                    if b'"ok"' in _status:
                        logging.info("TTS warm-up: llama-server ready, pre-loading voices...")
                        break
                except Exception:
                    pass
                time.sleep(3)

            # A voice that needs the GPU is pre-loaded only with enough VRAM
            # (F5: model 1.3GB + buffers = need 2.5GB free).  A voice the
            # engine registry says runs on the CPU is pre-loaded either way:
            # it then runs on the CPU, as a reply would (tts_engine
            # _runs_on_cpu).  The GPU check alone skipped every pre-load on
            # the owner's desktop (1.4GB free, walk 2026-11-23).
            #
            # #218 — also defer pre-load when the user is actively
            # chatting.  Live evidence 2026-05-20 18:12-18:13 showed
            # TTS warmup firing between two user chat turns, burning
            # VRAM + CPU while the user was waiting on the second
            # reply (Piper synth took 13s instead of <1s).  Honor the
            # canonical user-priority gate (#123) — defer pre-load so
            # the user's chat turn gets the resources.  The 60s idle
            # timer will unload anything we DO load; the next chat
            # uses Piper CPU (instant fallback) until the next
            # idle-window warmup fires.
            _gpu_room = False
            try:
                from integrations.service_tools.vram_manager import vram_manager
                _free = vram_manager.get_free_vram()
                _gpu_room = _free >= 3.0  # need headroom above 2.5 for model + inference
                if not _gpu_room:
                    logging.info(f"TTS warm-up: only {_free:.1f}GB VRAM free — "
                                 f"pre-loading only voices that run on the CPU")
            except Exception:
                pass
            # #218 — user-priority gate (#123).  Skip user-blocking
            # warmup steps when user is actively chatting.
            _can_preload = True
            try:
                from integrations.agent_engine.dispatch import is_user_recently_active
                if is_user_recently_active():
                    _can_preload = False
                    logging.info(
                        "TTS warm-up: user is actively chatting — "
                        "deferring voice pre-load (next idle window "
                        "will retry).  Honors user-priority gate "
                        "(#123) so the user's chat turn gets the "
                        "VRAM/CPU.")
            except Exception:
                pass  # gate not importable — fall through

            # The voices to warm: the person's language, then the languages
            # lines were last spoken in (tts_state.json, newest last).  A
            # language in both keeps its newest place, so the voice spoken
            # last is warmed last and stays the active voice, the one
            # set_language pins against the idle sweep (J214).  Only the
            # person's language was warmed before, so a Tamil-speaking
            # agent's first reply started its voice cold: 60 s (walk
            # 2026-11-23).
            _order = [preferred_lang] + engine.last_spoken_languages()
            # #242: last, the language of the agent the page reopens at start,
            # the one likeliest to speak first.  The page keeps that agent's id
            # (localStorage active_agent_id); here it is the agent with the
            # newest conversation row (build #39: agent 365 both), and its
            # newest reply's script names the language, as the engine picks a
            # voice by script.  Only words a voice that books GPU room says
            # count (TTSEngine._books_gpu_room, the switch's own test: English
            # on audio.cpp outvoted a Tamil word, conf_1215 F-265): a CPU
            # voice is warmed anyway, and
            # ending the boot on English (Piper) left the GPU voice unkept,
            # stopped 300 s later (rv_voicewarm2 F1; the demo greeting has more
            # Latin letters than Tamil).  Nothing on file: the language spoken
            # last stays last.  routes.db_routes has no public accessor for the
            # db; _get_db is the one the routes use.
            try:
                from routes.db_routes import _get_db
                from tts.language_segmenter import segment
                _conn = _get_db()
                try:
                    _row = _conn.execute(
                        "SELECT response FROM conversations WHERE response <> '' AND topic = "
                        "(SELECT topic FROM conversations WHERE substr(topic, 1, 6) = 'agent_' "
                        "ORDER BY created_date DESC LIMIT 1) "
                        "ORDER BY created_date DESC LIMIT 1").fetchone()
                finally:
                    _conn.close()
                _chars, _unloads_others = {}, {}
                for _seg in (segment(_row[0]) if _row else []):
                    _lg = _seg.get('lang')
                    if _seg.get('type') != 'speech' or not _lg:
                        continue
                    if _lg not in _unloads_others:
                        _unloads_others[_lg] = engine._books_gpu_room(
                            engine._select_backend_for_language(_lg))
                    if _unloads_others[_lg]:
                        _chars[_lg] = _chars.get(_lg, 0) + len(_seg.get('text') or '')
                if _chars:
                    _order.append(max(_chars, key=_chars.get))
            except Exception as _ae:
                logging.info(f"TTS warm-up: the reopened agent's language is unknown: {_ae!r}")
            _warm_langs = [_lg for _i, _lg in enumerate(_order)
                           if _lg not in _order[_i + 1:]]
            if _can_preload:
                import tempfile as _tf

                from tts.tts_engine import _runs_on_cpu
                from tts.verified_synth import _pick_test_phrase
                _test_path = os.path.join(_tf.gettempdir(), '_nunba_tts_warmup.wav')
                # One voice with a VRAM budget stays loaded: a switch to one
                # unloads every other one (TTSEngine._switch_backend), so
                # warming each in turn threw all but the last away (#242,
                # build #39 boot: Tamil's warm unloaded 10 s later for Hindi's).
                # The budgeted voice of the language likeliest needed first
                # (latest in _warm_langs) that may load is the one kept, warmed
                # last; CPU voices all are.  Another budgeted voice is skipped
                # when setup has measured it already or it may not load: one
                # never measured is still warmed once, as before, for its
                # measure (setup's only caller after setup; owner goals #134,
                # #226; rv_voicewarm2 F2).  The engine's own selector and budget
                # name a language's voice, as set_language and the switch do,
                # with the switch's own test, TTSEngine._books_gpu_room: a VRAM
                # budget (DviTTS-Nano's '' is none: a switch to it unloads
                # nothing, rv_jvtts), and not a voice on audio.cpp, which a
                # switch keeps the others beside (rv_daf4 F2).  The switch to
                # the kept voice also unloads the voice active then, whatever
                # its budget (rv_jvtts F2: Hindi's CPU voice warmed, then thrown
                # away by Tamil's switch); the engine says which voices a switch
                # unloads (TTSEngine._switch_unloads, conf_1217 F-N1).  Which
                # voice is active then can be known from the order alone only
                # when the kept language is second: the first is then the only
                # one warmed before it, so that language alone is asked about
                # with its voice active.  The language, not its voice: a later
                # language the same voice speaks comes after the switch and
                # stays loaded (rv_jvtts3 F-C).  Not when set_language would
                # change nothing for the kept language without the first one's
                # turn (TTSEngine._holds_language; rv_b4a7 N1): that turn is
                # what switches to the kept voice.
                # Further down, skips change which voice is active, so none
                # is skipped on this ground (rv_jvtts2 F-A: English's Piper,
                # right before Tamil, was skipped while Hindi was active).
                _voice_of = {_lg: engine._select_backend_for_language(_lg)
                             for _lg in _warm_langs}
                _may_load = {_v: _gpu_room or _runs_on_cpu(_v) for _v in _voice_of.values()}
                _kept_lang = next((_lg for _lg in reversed(_warm_langs)
                                   if engine._books_gpu_room(_voice_of[_lg])
                                   and _may_load[_voice_of[_lg]]), None)
                _kept = _voice_of[_kept_lang] if _kept_lang else None
                _at = _warm_langs.index(_kept_lang) if _kept_lang else 0
                _active_then = (_voice_of[_warm_langs[0]]
                                if _at == 1 and not engine._holds_language(_kept_lang)
                                else None)
                for _lang in _warm_langs:
                    _v = _voice_of[_lang]
                    if (_kept and engine._switch_unloads(
                                _kept, _v, _active_then if _lang == _warm_langs[0] else None)
                            and (not _may_load[_v]
                                 or engine.speech_cost_on_file(_v, _lang, any_device=True))):
                        logging.info(f"TTS warm-up: {_v} ({_lang}) not pre-loaded: one GPU "
                                     f"voice stays loaded, {_kept}; this one is measured "
                                     f"or has no room, or the switch to {_kept} would "
                                     f"unload it")
                        continue
                    if not _may_load[_v]:
                        # Before set_language, which books and pins the voice:
                        # room held for one that is not up (#310).
                        logging.info(f"TTS warm-up: {_v} ({_lang}) needs "
                                     f"the GPU — not pre-loaded")
                        continue
                    engine.set_language(_lang)
                    for _wait in range(20):
                        if not getattr(engine, '_pending_backend', None):
                            break
                        time.sleep(0.5)
                    _backend = engine.backend
                    if not (_gpu_room or _runs_on_cpu(_backend)):
                        logging.info(f"TTS warm-up: {_backend} ({_lang}) needs "
                                     f"the GPU — not pre-loaded")
                        continue
                    # A line in the language's own script, the greeting the
                    # verified_synth handshake speaks: the engine picks the
                    # voice by the text's script, so "." was spoken by the
                    # English voice whatever language was asked for.
                    # warm_up=True: nobody hears it, so it never changes
                    # the languages on file or their order (review of
                    # a069849a: ['ta'] became ['en', 'ta'] at boot).
                    try:
                        engine.synthesize(_pick_test_phrase(_backend, _lang),
                                          output_path=_test_path, language=_lang,
                                          warm_up=True)
                        if os.path.exists(_test_path):
                            os.unlink(_test_path)
                        logging.info(f"TTS warm-up: engine pre-loaded (lang={_lang})")
                        # A voice set up before setup measured its speed has
                        # nothing on file for SentencePipeline: setup's own
                        # measure times it now, silently (owner 12-04: "this
                        # shd be at model setup time").  A measure that fails
                        # leaves it unmeasured, never failed.
                        engine.measure_voice_if_unmeasured(_backend, _lang)
                    except Exception as _se:
                        logging.info(f"TTS warm-up: pre-load skipped ({_se}) — first response uses Piper")

            logging.info(f"TTS engine warmed up: {engine.backend} (languages={_warm_langs})")
        except Exception as e:
            logging.warning(f"TTS warm-up failed (non-blocking): {e}")
    # WARMUP_TIMEOUT (seconds) is declared at the top of this scope,
    # just above `def _warmup_tts`. A watchdog thread joins the warmup
    # worker with that deadline; if it expires, we log and let the
    # foreground request path carry the cold-start penalty so the user
    # never sees an indefinite stall.
    tts_thread = threading.Thread(target=_warmup_tts, daemon=True, name='TTSWarmup')
    tts_thread.start()

    def _warmup_watchdog():
        tts_thread.join(timeout=WARMUP_TIMEOUT)
        if tts_thread.is_alive():
            logging.warning(
                f"TTS warmup exceeded {WARMUP_TIMEOUT}s — "
                f"continuing without blocking; first synth will run in the "
                f"foreground on the requesting thread"
            )
    threading.Thread(target=_warmup_watchdog, daemon=True, name='TTSWarmupWatchdog').start()

    # The get_tools google-search pre-warm used to start HERE as a separate
    # 'ToolsWarmup' daemon thread.  It now runs on the canonical HARTOS loader
    # thread instead — routes/hartos_backend_adapter._warm_get_tools_cache().
    #
    # WHY (#733, captured live 2026-09-07 with py-spy): warming here imports
    # hart_intelligence_entry -> langchain_core.tracers -> langsmith -> xxhash
    # concurrently with HARTOS bootstrap's own imports, and about one boot in
    # five the two deadlock on Python's import machinery — ToolsWarmup holding
    # the per-module locks for that chain while waiting on the global lock in a
    # module-lock finalizer, hartos-bootstrap waiting on the same global lock
    # for integrations.blueprint_registry.  Tier-1 then never goes ACTIVE and
    # every chat hangs, with nothing raised.
    #
    # That is the same hazard as the 2026-04-28 Admin Dashboard deadlock
    # recorded at :4606 — which is exactly why _kick_tier1_chat_adapter is
    # wired into on_bootstrap_complete rather than started early.  This warm
    # was the one heavy-import thread that escaped that rule, because the
    # banned-api guard names `hart_intelligence` and this imported
    # `hart_intelligence_entry`.  One thread owns the heavy import now.


if __name__ == '__main__':
    # Selector loops on Windows before any loop exists, so the server keeps
    # listening when a client resets mid-accept (reason in the docstring).
    from core.event_loop import use_selector_loop_policy
    use_selector_loop_policy()
    try:
        # Log Python version and environment info
        logging.info(f"Python version: {sys.version}")
        logging.info(f"Running from: {os.path.abspath(__file__)}")
        logging.info(f"Hevolve build directory: {LANDING_PAGE_BUILD_DIR}")
        # Which commits this run comes from.  app.py names the build for the
        # installed app; `python main.py` never runs app.py.  Never fatal: the
        # except below this block exits the server.
        try:
            from desktop.boot_record import record_build_identity
            record_build_identity()
        except Exception as _bi_err:
            logging.warning(f"[BUILD] build identity not logged: {_bi_err}")

        start_background_services()

        # Start the server via waitress (production WSGI).  Waitress is
        # Windows-safe (no fork required), multi-threaded, and production-
        # hardened — the stock Flask/werkzeug dev server is NOT safe to
        # expose even on loopback because it serialises every request on a
        # single Python thread.  Once a chat, TTS, or model-hub call is in
        # flight, every other endpoint (admin/models, /api/social/feed,
        # /backend/health) waits behind it — the user sees the UI freeze.
        #
        # Thread count chosen to saturate the hot-path ceiling Nunba cares
        # about: 16 parallel requests keeps chat (1.5s), draft (300ms),
        # TTS streaming SSE, and the admin-UI polling calls all concurrent
        # without starving CPU — llama.cpp workers run out of process on
        # :8080/:8081 so the WSGI threads are I/O-bound anyway.  Override
        # via NUNBA_WAITRESS_THREADS env for cloud/central deployments.
        # Default to 127.0.0.1 (loopback only) for security; set
        # NUNBA_BIND_HOST=0.0.0.0 to expose on all interfaces.
        bind_host = os.environ.get('NUNBA_BIND_HOST', '127.0.0.1')
        # HART OS native-daemon mode: bind a UNIX SOCKET instead of a TCP
        # port so Nunba runs fully in-process inside the OS with NO host
        # port occupied (steward 2026-07-09: "why shd we occupy host port
        # if we can pack it within OS as a daemon process?").  LiquidUI
        # reverse-proxies the socket same-origin.  Both Hypercorn (bind
        # "unix:<path>") and Waitress (unix_socket=<path>) bind it
        # natively; when unset the normal host:port path is unchanged.
        _hart_socket = os.environ.get('HART_NUNBA_SOCKET', '').strip()
        if _hart_socket:
            # Remove a stale socket left by an unclean crash-exit so the
            # rebind never fails with EADDRINUSE (systemd RuntimeDirectory
            # usually pre-cleans it, but a crash-restart may not).
            try:
                if os.path.exists(_hart_socket):
                    os.unlink(_hart_socket)
            except OSError as _sock_err:
                logging.warning("Could not remove stale socket %s: %s",
                                _hart_socket, _sock_err)
        try:
            _worker_threads = int(os.environ.get('NUNBA_WORKER_THREADS', '128'))
        except (TypeError, ValueError):
            _worker_threads = 128

        # Hypercorn (ASGI) — primary path.  Same server choice as the
        # HARTOS sibling; single binary on desktop bundle + central
        # Docker.  asyncio loop multiplexes connection IO so idle
        # keep-alive / SSE clients no longer burn worker threads
        # (waitress was holding one thread per connection regardless of
        # activity — that's how /tts/setup-engine queue-depth-68 happened
        # at 22:20–22:47 even with 16 worker threads on the bundle).
        # Sync Flask handlers run in loop.run_in_executor() against
        # NUNBA_WORKER_THREADS (default 128); slow paths (TTS pip install,
        # llama inference) occupy executor threads but never block the
        # IO layer, so dashboard / health / admin polls stay responsive.
        # Falls through to Waitress on ImportError so older bundles /
        # cx_Freeze installs missing the h2/wsproto chain still boot.
        # Also honors NUNBA_FORCE_WAITRESS=1 to skip Hypercorn entirely —
        # the e2e-staging container (docker-compose.staging.yml) sets this
        # because Hypercorn here returned 404 for all Flask routes despite
        # 136 rules being registered (the [DIAG-ROUTE-DUMP] + 36 probe
        # failures across cdd89120 / b78a0d49).  That was blamed on
        # AsyncioWSGIMiddleware; the cause was this path's Host allowlist,
        # server_names=['Nunba'], which Hypercorn checks BEFORE the app
        # runs, so `Host: localhost:5000` got a 404 from every route
        # (measured 2026-09-26, and the same 404 failed every cypress-e2e
        # shard).  The allowlist is now core.serve.local_server_names(),
        # which admits the loopback Host values real clients send.
        _force_waitress = os.environ.get('NUNBA_FORCE_WAITRESS', '').lower() in ('1', 'true', 'yes')
        try:
            if _force_waitress:
                raise ImportError(
                    'NUNBA_FORCE_WAITRESS=1 — skipping Hypercorn, using Waitress'
                )
            import asyncio
            from concurrent.futures import ThreadPoolExecutor

            from core.serve import (
                build_asgi_app,
                local_server_names,
                make_hypercorn_config,
            )
            from hypercorn.asyncio import serve as _hcserve

            # core.serve owns what all three entry points share: the four
            # Config settings and the peer_link-capable ASGI wrapping.  A
            # bare AsyncioWSGIMiddleware is WSGI and cannot see a websocket
            # scope, so ws://<this node>/peer_link fell through to it and
            # Hypercorn answered 403 -- HARTOS had the mount, both Nunba
            # paths did not.  What this path alone varies stays here: the
            # unix-socket bind, server_names, NUNBA_FORCE_WAITRESS above
            # (docker-compose.staging.yml sets it) and the Waitress tuning
            # below.  hypercorn is imported inside core.serve, so a missing
            # wheel still raises ImportError in this try block.
            #
            # server_names is Hypercorn's Host allowlist and the only
            # DNS-rebinding barrier on this path: exact match, port
            # included, 404 before the app runs.  local_server_names gives
            # ['Nunba'] on the unix socket (what the Liquid UI proxy sends)
            # and the loopback Host values at this port on a TCP bind.
            _bind = ([f'unix:{_hart_socket}'] if _hart_socket
                     else [f'{bind_host}:{args.port}'])
            config = make_hypercorn_config(
                _bind, server_names=local_server_names(_bind))
            asgi_app = build_asgi_app(app)

            async def _runner():
                loop = asyncio.get_running_loop()
                loop.set_default_executor(
                    ThreadPoolExecutor(max_workers=_worker_threads,
                                       thread_name_prefix='nunba'))
                await _hcserve(asgi_app, config)

            logging.info(
                f"Starting Hypercorn (ASGI) on "
                f"{('unix:' + _hart_socket) if _hart_socket else f'{bind_host}:{args.port}'} "
                f"(executor_threads={_worker_threads})"
            )
            asyncio.run(_runner())
        except ImportError as _hc_exc:
            logging.warning(
                f"Hypercorn unavailable ({_hc_exc}) — falling back to Waitress"
            )
            try:
                _waitress_threads = int(
                    os.environ.get('NUNBA_WAITRESS_THREADS', '64'))
            except (TypeError, ValueError):
                _waitress_threads = 64
            try:
                from waitress import serve
                logging.info(
                    f"Starting Waitress server on "
                    f"{('unix:' + _hart_socket) if _hart_socket else f'{bind_host}:{args.port}'} "
                    f"(threads={_waitress_threads})"
                )
                # channel_timeout keeps slow clients from tying up a worker forever.
                # cleanup_interval=30 keeps per-connection state from leaking on long
                # SSE/chat streams.  Both chosen to match the 1.5s chat budget with
                # generous safety margin for cold-start.
                # HART OS daemon mode binds the unix socket (host/port ignored
                # by waitress when unix_socket is set); desktop keeps host:port.
                _waitress_kwargs = dict(
                    threads=_waitress_threads,
                    channel_timeout=120,
                    cleanup_interval=30,
                    ident='Nunba',
                )
                if _hart_socket:
                    serve(app, unix_socket=_hart_socket, **_waitress_kwargs)
                else:
                    serve(app, host=bind_host, port=args.port, **_waitress_kwargs)
            except ImportError:
                logging.warning("waitress not available, falling back to Flask dev server")
                app.run(debug=False, host=bind_host, port=args.port,
                        use_reloader=False, threaded=True)
    except Exception as e:
        logging.critical(f"Failed to start server: {str(e)}")
        logging.critical(traceback.format_exc())
        sys.exit(1)
