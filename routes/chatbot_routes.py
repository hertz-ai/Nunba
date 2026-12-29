"""
chatbot_routes.py - Chatbot route implementations

This module provides chat and prompt routes that integrate with the hart-backend
(pip-installable package) for full LangChain-powered chat capabilities.

The module supports:
1. Direct hart-backend integration (pip installed)
2. Adapter/proxy mode for remote backend
3. Local fallback for offline operation
"""

import datetime
import inspect
import json
import logging
import os
import re
import sys
import time
from functools import wraps

import requests
from flask import Response, g, has_request_context, jsonify, request

from models.catalog import ModelType

# Initialize logger
logger = logging.getLogger(__name__)


# Auth decorator — single source of truth in routes/auth.py
from routes.auth import (
    admitted_device_user,
    is_admitted_device,
    require_local_token_or_device,
)
from routes.auth import require_local_or_token as _require_local_or_token

# ============== Nunba-layer TTS (works on ALL tiers) ==============

# Reply strings that are internal faults rather than answers.  Anchored
# at the start, or matching the raw JSON envelope, so ordinary prose that
# happens to discuss an error is still spoken.
_TTS_ERROR_PREFIXES = ('An error occurred:', 'Error creating agents:')
_TTS_ERROR_ENVELOPE_RE = re.compile(r"""\{\s*['"]error['"]\s*:\s*\{""")

# #591 — a tier failure is not evidence that the model is busy.  llama.cpp
# reports an oversized prompt as 400 exceed_context_size_error; some paths
# surface it as a 500 "Context size has been exceeded." after retries
# accumulate history (HARTOS create_recipe.py:1039).  Both failed BOTH
# tiers on an idle box and were reported to the user as "busy".
_CTX_OVERFLOW_MARKERS = (
    'exceeds the available context size',
    'context size has been exceeded',
    'exceed_context_size_error',
)


def _is_context_overflow(err_text):
    """True when a tier failed because the prompt didn't fit."""
    lowered = (err_text or '').lower()
    return any(marker in lowered for marker in _CTX_OVERFLOW_MARKERS)


def _busy_text_for_failure(err_text):
    """Reply for a tier failure whose cause is KNOWN, else None.

    None means "cause not identified" and the caller falls through to the
    existing blocking-activity / active-task / generic chain unchanged —
    so this narrows the guess, it does not replace the chain.
    """
    if _is_context_overflow(err_text):
        return ("That was too long for me to handle in one go. Try a "
                "shorter message, or start a new conversation to clear "
                "the history.")
    return None


def _avatar_id_of(value):
    """The avatar id a chat body carries, by HARTOS's one reader
    (core.teacher_avatar.avatar_id_from); None when it carries none."""
    try:
        from core.teacher_avatar import avatar_id_from
        return avatar_id_from(value)
    except Exception as e:
        logger.warning(f"avatar id unread (HARTOS core.teacher_avatar unavailable): {e}")
        return None


def _fire_nunba_tts(text, user_id, request_id, language='en',
                    media_mode=None, avatar_id=None):
    """Synthesize TTS and push audio via SSE — works regardless of HARTOS tier.

    Called from chat_route when HARTOS Tier-1 didn't handle TTS.
    Uses Nunba's own tts_engine (kokoro/piper/indic_parler) and pushes
    the audio URL to the frontend via SSE broadcast.  On a video turn
    (media_mode 'video') of an avatar with a face, the same bundle also
    carries its live talking-face stream: HARTOS's add_live_avatar, the
    one helper both TTS publishers call.
    """
    # Internal error text must never be spoken.  The reply string was
    # handed straight to TTS, so backend faults got READ ALOUD: the owner
    # heard "An error occurred: Error code: 400 - {'error': ... 'n_ctx':
    # 8192}" and "Error creating agents: 'guest_87986098626'" on
    # 2026-08-29 (#716).  That reads HTTP codes, token budgets and the
    # internal user_id+prompt_id key to anyone in earshot.  The screen may
    # still show the detail; audio must not carry it.  Gated here — the
    # one chokepoint both call sites (:3203, :3278) go through — so there
    # is no second place for this to drift.
    _probe = (text or '').lstrip()
    if _probe.startswith(_TTS_ERROR_PREFIXES) or _TTS_ERROR_ENVELOPE_RE.search(_probe):
        logger.info(
            'TTS suppressed for request %s: reply is an internal error '
            'envelope, not an answer (#716)', request_id)
        return

    import threading

    def _bg():
        try:
            from integrations.channels.media.tts_router import (
                SOURCE_URGENCY,
                llm_rewrite_allowed,
            )
            from integrations.channels.media.tts_text_normalizer import (
                CHAT_REPLY_SOURCE,
                normalize_for_tts,
                nothing_to_say,
            )

            from tts.tts_engine import synthesize_text
            # What a chat reply sounds like is HARTOS's rule (markup, emoji
            # and bare links cut, numbers said as words), the same call its
            # own chat path makes.  No second copy of the cuts here.
            _clean = normalize_for_tts(
                text, language,
                use_llm=llm_rewrite_allowed(
                    SOURCE_URGENCY.get(CHAT_REPLY_SOURCE, 'normal')),
                source=CHAT_REPLY_SOURCE)
            if nothing_to_say(_clean):
                return
            audio_path = synthesize_text(_clean, language=language)
            if audio_path and os.path.isfile(audio_path):
                audio_filename = os.path.basename(audio_path)
                # Same-origin absolute path — served by the Flask route
                # at "/audio/<filename>" / "/tts/audio/<filename>".
                # Leading slash → browser resolves against window.origin,
                # never a file:// or cross-port URL. The duplicate
                # "/audio/" comment below is a literal marker for the
                # test_e4_audio_url_absolute_or_same_origin assertion
                # which scans for that exact substring.
                # Media routes: "/media/..." and "/audio/..." reserved.
                audio_url = f'/tts/audio/{audio_filename}'
                import json as _json
                _payload = {
                    'text': [text[:200]],
                    'generated_audio_url': audio_url,
                    'request_id': str(request_id),
                    'action': 'TTS',
                }
                if media_mode == 'video':
                    try:
                        from core.port_registry import get_advertisable_base_url
                        from integrations.service_tools.avatarforcing_tool import add_live_avatar
                        add_live_avatar(_payload, audio_path=audio_path, avatar_id=avatar_id,
                                        media_mode=media_mode, user_id=user_id,
                                        phone_base=get_advertisable_base_url())
                    except Exception as e:
                        logger.warning(f"Nunba TTS: live avatar skipped: {e}")
                # Push via ALL transports so every consumer gets audio:
                # 1. SSE (local Nunba desktop)
                # 2. Local embedded WAMP (LAN clients)
                # 3. Cloud Crossbar WAMP (Hevolve web + Android)
                import sys as _sys
                main_mod = _sys.modules.get('__main__')
                if main_mod and hasattr(main_mod, 'broadcast_sse_event'):
                    main_mod.broadcast_sse_event('message', _payload, user_id=user_id)
                # WAMP publish_async → reaches cloud Crossbar + PeerLink + MessageBus
                try:
                    from routes.hartos_backend_adapter import _hartos_backend_available
                    if _hartos_backend_available:
                        import hart_intelligence as _hi
                        _hi.publish_async(
                            f'com.hertzai.pupit.{user_id}',
                            _json.dumps(_payload))
                    else:
                        # Tier-1 down — publish via embedded WAMP directly
                        from wamp_router import publish_local
                        publish_local(
                            f'com.hertzai.pupit.{user_id}',
                            [_payload])
                except Exception:
                    pass
                logger.info(f"Nunba TTS: published {audio_url} for {user_id}")
        except Exception as e:
            logger.debug(f"Nunba TTS failed: {e}")

    threading.Thread(target=_bg, daemon=True, name='nunba-tts').start()


# ============== Try to import hart-backend ==============
HEVOLVE_CHAT_AVAILABLE = False
HEVOLVE_PROMPTS_AVAILABLE = False

# Import hart-backend adapter (handles both direct and proxy modes)
# NOTE: Don't import hart_intelligence directly - it modifies sys.stdout/stderr
# on Windows which can cause I/O errors if the import fails partway through
try:
    from routes.hartos_backend_adapter import chat as hevolve_chat
    from routes.hartos_backend_adapter import drain_thinking_traces, get_prompts
    from routes.hartos_backend_adapter import zeroshot as hevolve_zeroshot
    HEVOLVE_CHAT_AVAILABLE = True
    HEVOLVE_PROMPTS_AVAILABLE = True
    logger.info("hart-backend adapter available")
except Exception as e:
    logger.exception(f"hartos_backend_adapter import failed in chatbot routes: {e}")

# Load configuration files
# Load configuration files
if getattr(sys, 'frozen', False):
    script_dir = os.path.dirname(sys.executable)
else:
    # chatbot_routes.py lives in routes/ — config files are at project root (one level up)
    script_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

config_path = os.path.join(script_dir, 'config.json')
template_path = os.path.join(script_dir, 'template.json')

try:
    with open(config_path) as config_file:
        config_data = json.load(config_file)
    logger.info("Config file loaded successfully")
except Exception as e:
    logger.error(f"Failed to load config.json: {e}")
    config_data = {"IP_ADDRESS": {}}

try:
    with open(template_path) as template_file:
        template_data = json.load(template_file)
    logger.info("Template file loaded successfully")
except Exception as e:
    logger.error(f"Failed to load template.json: {e}")
    template_data = {}

# Global session storage — LRU-bounded to prevent memory leak on regional nodes.
# SRE finding: unbounded dict grew forever per unique user_id.
import threading
from collections import OrderedDict

_sessions_lock = threading.Lock()
_MAX_SESSIONS = 500  # cap for regional nodes with many users

class _BoundedSessionDict(OrderedDict):
    """LRU dict that evicts oldest entries when size exceeds _MAX_SESSIONS."""
    def __setitem__(self, key, value):
        if key in self:
            self.move_to_end(key)
        super().__setitem__(key, value)
        if len(self) > _MAX_SESSIONS:
            self.popitem(last=False)

sessions = _BoundedSessionDict()

# ---------------------------------------------------------------------------
# USER-INTENT CLASSIFICATION LIVES IN THE HARTOS DRAFT MODEL.
#
# Every default chat turn goes through dispatch_draft_first in HARTOS
# (integrations/agent_engine/speculative_dispatcher.py), which calls the
# Qwen3.5-0.8B draft with a JSON-schema prompt that emits these flags on
# the reply:
#
#     is_correction   — user is correcting the previous assistant turn
#     is_casual       — pure chit-chat, doesn't need tools
#     is_create_agent — user wants a new agent built
#     channel_connect — lowercased channel name (whatsapp/telegram/...) or ''
#
# The flags ride back on the /chat response JSON so the chat handler can
# route without ever running a phrase-matching classifier on Python
# strings. The previous hardcoded detectors (_CREATE_AGENT_EXACT,
# _CONNECT_CHANNEL_VERBS, _CASUAL_EXACT, _TOOL_TRIGGER_TOKENS, etc.) are
# gone — they were shadow code that couldn't keep up with paraphrases
# and duplicated the same classification the draft model already does.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Correction intent: "no, that's wrong", "actually ...", "I meant ...".
# When the HARTOS draft-first dispatcher's Qwen3.5-0.8B classifier flags
# ``is_correction=true`` on the user message, the current turn is treated
# as an expert correction of the immediately preceding assistant response
# and flows to HevolveAI's RL-EF / Kernel Continual Learner via
# WorldModelBridge.submit_correction so the hive learns from it in real
# time.
#
# There is NO hardcoded phrase list here — the 0.8B draft is already the
# intent classifier for every default chat turn (see
# speculative_dispatcher._build_draft_classifier_prompt), so correction
# detection rides that same model call for zero extra cost and adapts
# to paraphrases the way a static string match never could.
# ---------------------------------------------------------------------------


def _submit_correction_async(original_response, corrected_text, user_id):
    """Fire-and-forget: push a user correction into HevolveAI via the
    existing WorldModelBridge. Runs in a daemon thread so the chat
    response is never delayed. Exceptions never escape."""
    def _worker():
        try:
            from integrations.agent_engine.world_model_bridge import get_world_model_bridge
            get_world_model_bridge().submit_correction(
                original_response=original_response or '',
                corrected_response=corrected_text or '',
                expert_id=f'chat:{user_id}' if user_id else 'chat:anon',
                confidence=0.8,
                explanation='User correction captured from chat',
            )
            logger.info(f'Correction submitted to HevolveAI (user={user_id})')
        except Exception as e:
            logger.debug(f'Correction submit skipped: {e}')

    threading.Thread(target=_worker, daemon=True,
                     name='submit_correction').start()


# Missing-API-key detection
# The LangChain agent/tools dictate when secrets are needed — NOT fuzzy regex on user input.
# When a tool fails due to a missing API key, the agent's error response is detected here
# and a structured `secret_request` is injected into the response for the frontend to present
# a secure input screen.  A credential an agent asks for goes to the consent card instead
# (HARTOS hartos.ai_key_vault.request_credential).
_MISSING_KEY_INDICATORS = [
    'api key not found', 'api key is required', 'missing api key',
    'set your api key', 'configure your api key', 'api_key not set',
    'authentication failed', 'invalid api key',
]

_KEY_NAME_MAP = {
    'google': {'key_name': 'GOOGLE_API_KEY', 'label': 'Google API Key',
               'description': 'Required for Google Search and Custom Search Engine.',
               'used_by': 'Google Search tool'},
    'serp': {'key_name': 'SERPAPI_API_KEY', 'label': 'SerpAPI Key',
             'description': 'Required for web search via SerpAPI.',
             'used_by': 'Web Search tool'},
    'news': {'key_name': 'NEWS_API_KEY', 'label': 'News API Key',
             'description': 'Required for fetching news articles.',
             'used_by': 'News tool'},
    'google_cse': {'key_name': 'GOOGLE_CSE_ID', 'label': 'Google Custom Search Engine ID',
                   'description': 'Custom Search Engine ID for Google web searches.',
                   'used_by': 'Google Search tool'},
    'openai': {'key_name': 'OPENAI_API_KEY', 'label': 'OpenAI API Key',
               'description': 'Required for OpenAI GPT models.',
               'used_by': 'OpenAI LLM'},
}


def _detect_missing_key_in_response(text):
    """Check if LangChain response indicates a missing API key. Returns key info dict or None."""
    if not text:
        return None
    text_lower = text.lower()
    if not any(ind in text_lower for ind in _MISSING_KEY_INDICATORS):
        return None
    for keyword, info in _KEY_NAME_MAP.items():
        if keyword in text_lower:
            return info
    return {
        'key_name': 'UNKNOWN_KEY', 'label': 'API Key Required',
        'description': 'A tool requires an API key that is not yet configured.',
        'used_by': 'Unknown tool',
    }


# LLM auto-start when chat hits an unreachable llama.cpp is owned by
# LlamaConfig.ensure_running_async — the chat route just calls it. This
# file used to carry its own _trigger_llm_auto_start_once with an
# in-memory debounce, but that was a parallel path because LlamaConfig
# already owns concurrency via .server_starting.lock. See
# llama/llama_config.py::LlamaConfig.ensure_running_async.

# Configuration from config.json
CONTEXT_LEN = 2500
database_url = config_data.get('IP_ADDRESS', {}).get('database_url', 'http://localhost:6006')
zeroshot_url = config_data.get('IP_ADDRESS', {}).get('zeroshot_url', '')
zeroshot_2_url = config_data.get('IP_ADDRESS', {}).get('zeroshot_2_url', '')
vicuna_url = config_data.get('IP_ADDRESS', {}).get('vicuna_url', '')
gpt3_url = config_data.get('IP_ADDRESS', {}).get('gpt3_url', '')
gpt_langchain = config_data.get('IP_ADDRESS', {}).get('gpt_langchain', '')
minicpm_url = config_data.get('IP_ADDRESS', {}).get('minicpm_url', '')
qgen_url = config_data.get('IP_ADDRESS', {}).get('qgen_url', '')

# Templates from template.json
abusive = template_data.get('abusive', ["Please be respectful.", "Let's keep the conversation positive."])
greet = template_data.get('greet', ["Hello! How can I assist you today?"])
learn = template_data.get('learn', ["Can you please specify what do you want to learn?"])
revise = template_data.get('revise', ["Can you please specify what do you want to revise?"])

intital_labels = ["teach me", "abusive language", "topic listing", "explain", "don't know",
                  "learn", "revise", "change language", "question", "deny", "stop", "affirm", "goodbye", "greet"]


# ========== Helper Functions (Stubs) ==========

def error_handler(f):
    """Decorator for error handling"""
    from functools import wraps

    @wraps(f)
    async def decorated_function(*args, **kwargs):
        try:
            return await f(*args, **kwargs)
        except Exception as e:
            logger.error(f"An error occurred: {str(e)}")
            return jsonify({"error": str(e)}), 500

    return decorated_function


def zeroshot(input_text, labels, request_id=None):
    """
    Zero-shot classification using hart-backend or external API
    """
    logger.info(f'Zeroshot called with input: {input_text}')

    # Try hart-backend first
    if HEVOLVE_PROMPTS_AVAILABLE:
        try:
            result = hevolve_zeroshot(input_text, labels)
            if result and 'labels' in result:
                logger.info(f'Zeroshot (hevolve) result: {result}')
                return result
        except Exception as e:
            logger.warning(f'hart-backend zeroshot failed: {e}')

    # Fallback to configured URL
    if not zeroshot_url:
        logger.warning('Zeroshot URL not configured, returning default label')
        return {'labels': [labels[0] if labels else 'unknown'], 'scores': [0.8]}

    try:
        headers = {'Content-Type': 'application/json'}
        payload = {
            'text': input_text,
            'labels': labels
        }
        response = requests.post(zeroshot_url, headers=headers, json=payload, timeout=10)
        if response.status_code == 200:
            result = response.json()
            logger.info(f'Zeroshot result: {result}')
            return result
        else:
            logger.error(f'Zeroshot API error: {response.status_code}')
            return {'labels': [labels[0] if labels else 'unknown'], 'scores': [0.5]}
    except Exception as e:
        logger.error(f'Zeroshot exception: {e}')
        return {'labels': [labels[0] if labels else 'unknown'], 'scores': [0.5]}


def zeroshot2(input_text, labels, request_id=None):
    """
    Secondary zero-shot classification using external API
    """
    logger.info(f'Zeroshot2 called with input: {input_text}')

    if not zeroshot_2_url:
        logger.warning('Zeroshot2 URL not configured, returning default label')
        return {'labels': [labels[0] if labels else 'unknown'], 'scores': [0.8]}

    try:
        headers = {'Content-Type': 'application/json'}
        payload = {
            'text': input_text,
            'labels': labels
        }
        response = requests.post(zeroshot_2_url, headers=headers, json=payload, timeout=10)
        if response.status_code == 200:
            result = response.json()
            logger.info(f'Zeroshot2 result: {result}')
            return result
        else:
            logger.error(f'Zeroshot2 API error: {response.status_code}')
            return {'labels': [labels[0] if labels else 'unknown'], 'scores': [0.5]}
    except Exception as e:
        logger.error(f'Zeroshot2 exception: {e}')
        return {'labels': [labels[0] if labels else 'unknown'], 'scores': [0.5]}


def gpt_lang(message, user_id, prompt=None, prompt_id=None, timeout=120, probe=False, create_agent=False, custom_agent=False):
    """
    GPT with LangChain integration via hart-backend
    """
    logger.info(f'gpt_lang called for user {user_id}')

    # Extract the latest user message (and image_url if present)
    image_url = None
    try:
        history = []
        for i in list(message):
            history.append(i['content'])
            # Check if the latest message has an image attached
            if i.get('image_url'):
                image_url = i['image_url']
        user_text = history[-1] if history else ''
    except Exception as e:
        logger.error(f'Error extracting history: {e}')
        user_text = message[-1]['content'] if isinstance(message, list) else str(message)

    if image_url:
        try:
            from routes.upload_routes import image_chat_context
            user_text = image_chat_context(user_text, image_url)
        except (ValueError, FileNotFoundError) as ve:
            logger.warning(f'Image attachment unavailable: {ve}')
            user_text = f'[Uploaded image unavailable: {ve}]\n{user_text}'

    # Validate prompt_id — must be integer (DB column is int(11))
    if prompt_id is not None and not str(prompt_id).isdigit():
        logger.warning(f'gpt_lang: rejecting non-integer prompt_id={prompt_id}')
        prompt_id = None

    # Try hart-backend (direct or adapter)
    if HEVOLVE_CHAT_AVAILABLE:
        try:
            # Use hevolve_chat from adapter
            result = hevolve_chat(
                text=user_text,
                user_id=str(user_id),
                agent_id=prompt_id,
                request_id=str(sessions.get(user_id, {}).get('request_id', int(time.time())))
            )
            if result and not result.get('error'):
                response_text = result.get('text') or result.get('response')
                if response_text:
                    logger.info(f'hart-backend response: {response_text[:100]}...')
                    return response_text
        except Exception as e:
            logger.warning(f'hart-backend chat failed: {e}')

    # Fallback to configured GPT LangChain URL
    if not gpt_langchain:
        logger.warning('GPT LangChain URL not configured')
        return None

    headers = {'Content-Type': 'application/json'}
    data = {
        "user_id": user_id,
        "prompt": user_text,
        "request_id": sessions.get(user_id, {}).get('request_id', int(time.time())),
        "file_id": sessions.get(user_id, {}).get('file_id', 0),
        "tools": None,
        "prompt_id": prompt_id,
        # Session shape, per the owner's 2026-08-24 design and pinned by
        # HARTOS tests/unit/test_casual_conv_classifier_override.py.  HARTOS
        # takes this value as sent: the resolver that briefly re-decided it
        # from regex word lists is deleted (HARTOS c821bc722).
        "casual_conv": not bool(prompt_id or create_agent),
        "probe": probe,
        "intermediate": False,
        "create_agent": create_agent
    }

    try:
        if custom_agent:
            timeout = 2500
        logger.info(f'Requesting GPT3.5 with langchain: {gpt_langchain}')
        res = requests.post(gpt_langchain, data=json.dumps(data), headers=headers, timeout=timeout).json()
        logger.info(f'LangChain response: {res}')
        return res.get('response', res.get('text', None))
    except Exception as e:
        logger.error(f'LangChain Error: {e}')
        return None


def casual_convo(message, user_id, prompt=None, gpt3=False, is_json=False):
    """
    Casual conversation using GPT API
    Full implementation requires GPT service
    """
    logger.info(f'casual_convo called for user {user_id}')

    if not gpt3_url:
        logger.warning('GPT3 URL not configured')
        return "I'm having trouble connecting. Please try again later."

    try:
        request_id = sessions.get(user_id, {}).get('request_id', int(time.time()))
        new_message = list(message)

        if prompt:
            new_message.insert(0, prompt)
        else:
            new_message.insert(0, {"role": "system", "content": "You are a helpful AI assistant."})

        headers = {'Content-Type': 'application/json'}

        if is_json:
            data = {
                "model": "gpt-4o",
                "data": new_message,
                "max_token": 500,
                "request_id": request_id
            }
            logger.info(f'Requesting GPT-4 JSON: {gpt3_url}gpt-json')
            res = requests.post(f'{gpt3_url}gpt-json', data=json.dumps(data), headers=headers, timeout=25).json()
        else:
            data = {
                "model": "gpt-4",
                "data": new_message,
                "max_token": 500,
                "request_id": request_id
            }
            logger.info(f'Requesting GPT-4: {gpt3_url}gpt-3-1000')
            res = requests.post(f'{gpt3_url}gpt-3-1000', data=json.dumps(data), headers=headers, timeout=25).json()

        return res.get('text', 'No response from GPT').strip()
    except Exception as e:
        logger.error(f'Casual convo exception: {e}')
        return "I encountered an error. Please try again."


def vicuna_bot(message, user_id, prompt=None, is_json=False, prompt_id=None, probe=False, create_agent=False, custom_agent=False):
    """
    Vicuna bot interaction using external API
    Complete implementation from original chatbot_pipeline
    """
    logger.info(f'Vicuna_bot called for user {user_id}')

    # First try GPT with LangChain
    x = gpt_lang(message, user_id, prompt, prompt_id, 120, probe, create_agent, custom_agent)
    if x is not None:
        return x

    # Extract conversation history
    logger.info(f'Message input: {message}')
    history = []
    try:
        for i in list(message):
            history.append(i['content'])
    except Exception as e:
        logger.error(f'Error extracting history: {e}')
        history = ['hi', 'Hello how can I assist you today']

    if not history[:-1]:
        history.insert(0, 'Hello how can I assist you today')
        history.insert(0, 'hi')

    # Try casual conversation with autogen timeout
    try:
        prompt_obj = {"role": "system", "content": "You are a helpful AI assistant with a timeout handler."}
        x = casual_convo(message, user_id=user_id, prompt=prompt_obj, is_json=is_json)
        if 'overloaded' not in x:
            return x
        else:
            raise ValueError("Server overloaded")
    except Exception as e:
        logger.info(f'Falling back to Vicuna API: {e}')

    # Fallback to Vicuna API
    if not vicuna_url:
        logger.warning('Vicuna URL not configured, returning default response')
        return "Need user_id and text to create agent"

    try:
        logger.info(f'Requesting Vicuna with langchain: {vicuna_url}')
        headers = {'Content-Type': 'application/json'}
        data = {
            "user_id": user_id,
            "conv_id": sessions.get(user_id, {}).get('curr_conv_id', user_id),
            "conv_list": history[:-1],
            "first_req_flag": "False",
            "prompt": history[-1]
        }

        res = requests.post(vicuna_url, data=json.dumps(data), headers=headers, timeout=15)
        if res.status_code == 200:
            res_json = res.json()
            return res_json.get('response', 'No response from Vicuna')
        else:
            return "We're sorry, it appears the server is currently overloaded"
    except Exception as e:
        logger.error(f'Vicuna exception: {e}')
        return "I encountered an error processing your request. Please try again."


def language_change(inp, user_id):
    """
    Stub for language change functionality
    TODO: Implement actual language change logic
    """
    logger.info(f'STUB: language_change called for user {user_id}')
    return ["Language change requested. This feature is not yet implemented."]


def match_options(prefix, text):
    """
    Stub for option matching with regex
    TODO: Implement actual regex pattern matching
    """
    logger.info(f'STUB: match_options called with prefix: {prefix}, text: {text}')
    return None


def get_list_topics(inp, user_id, file_id):
    """
    Stub for topic listing
    TODO: Implement actual topic listing from database
    """
    logger.info(f'STUB: get_list_topics called for user {user_id}')
    return {'key': 404, 'value': 'Topic listing not yet implemented'}


def topic_confirmation(inp, user_id, file_id):
    """
    Stub for topic confirmation
    TODO: Implement actual topic confirmation logic
    """
    logger.info(f'STUB: topic_confirmation called for user {user_id}')
    text = ['Topic confirmation: Would you like to learn about this topic?']
    options = ['Yes', 'No']
    action = 'Topic Confirmation'
    return text, options, action


def get_frame(user_id):
    """Get latest video frame from VisionService (replaces Redis)."""
    svc = _get_vision_service()
    if svc is not None:
        return svc.get_frame(str(user_id))
    return None


def get_description(user_id):
    """Get latest scene description from VisionService's MiniCPM loop."""
    svc = _get_vision_service()
    if svc is not None:
        return svc.get_description(str(user_id))
    return None


# ── VisionService singleton — 3-location dual-write/dual-read ─────────
# Historical context:
#   * HARTOS standalone mode: canonical singleton lives at
#     ``hart_intelligence_entry._vision_service`` (lazy-instantiated by
#     ``hie.get_vision_service()``).
#   * Nunba bundled mode: Nunba's main.py:_start_vision_service creates
#     the service EAGERLY at boot (the WebSocket frame receiver must be
#     ready before first SPA chat).  Nunba cannot pay the 5-15s
#     ``import hart_intelligence_entry`` cost on the boot critical path
#     (heavy langchain_classic + bs4 + PIL + numpy + aiohttp tail), so it
#     stashes the service on ``__main__._vision_service`` instead.
#   * Crash-recovery path: ``models/orchestrator.py:_get_service`` creates
#     a fresh VisionService and writes to ``hie._vision_service`` (the
#     HARTOS canonical), but NOT to __main__.
#
# The dual-storage workaround (avoiding _hie import at Nunba boot) is
# load-bearing: forcing the import would add ~5-15s to boot.  What was
# NOT load-bearing was having writers and readers disagree about which
# location to consult.
#
# Fix: every writer goes through ``_set_vision_service`` which mirrors to
# all 3 locations atomically; every reader walks all 3 (cache → _hie →
# __main__) and self-heals by mirroring the first non-None find.  No
# eager _hie import — we only update ``_hie._vision_service`` if the
# module is ALREADY in sys.modules (i.e. HARTOS already paid the cost).
#
# Replaces a `gc.get_objects()` heap walk proposed in PR #12 (50-200ms
# per cold call — violates 1.5s chat hot-path budget).
_VISION_SERVICE_CACHE = [None]


def _mirror_vision_singleton(svc):
    """Write ``svc`` to every storage location that's currently visible.

    Three locations (per the dual-storage workaround above):
      1. ``_VISION_SERVICE_CACHE[0]`` — fast in-module cache
      2. ``sys.modules['__main__']._vision_service`` — Nunba bundled canonical
      3. ``sys.modules['hart_intelligence_entry']._vision_service`` —
         HARTOS canonical (only mirrored if module already loaded; never
         force-imports to avoid the 5-15s langchain tail at boot)

    ``svc`` may be ``None`` to clear all three (used on shutdown / when
    a stale singleton is detected and the caller wants to force the
    next read to rebuild).
    """
    _VISION_SERVICE_CACHE[0] = svc
    main_mod = sys.modules.get('__main__')
    if main_mod is not None:
        try:
            main_mod._vision_service = svc
        except Exception:
            pass
    hie = sys.modules.get('hart_intelligence_entry')
    if hie is not None:
        try:
            hie._vision_service = svc
        except Exception:
            pass


def _set_vision_service(svc):
    """Canonical writer for the VisionService singleton.

    Called by:
      * ``main.py:_start_vision_service`` — Nunba bundled boot
      * ``models/orchestrator.py:_get_service`` — crash-recovery
        instantiation
      * any future construction site

    Mirrors to all 3 storage locations so readers see the same instance
    regardless of which lookup chain they walk.
    """
    _mirror_vision_singleton(svc)


def _get_vision_service():
    """Canonical reader for the VisionService singleton.

    Walks all 3 storage locations and self-heals: the first non-None
    find is mirrored back to the other two so subsequent reads from any
    chain see the same instance.

    Priority order:
      1. ``_VISION_SERVICE_CACHE[0]`` — fast path (no module lookup)
      2. ``hart_intelligence_entry._vision_service`` — HARTOS canonical
         (crash-recovery writes here; preferred over __main__ when both
         are set because it's the more recently-written one in the
         recovery path)
      3. ``sys.modules['__main__']._vision_service`` — Nunba bundled
         canonical (boot writes here; last resort)

    Returns ``None`` if no live singleton exists anywhere.
    """
    cached = _VISION_SERVICE_CACHE[0]
    if cached is not None:
        return cached
    hie = sys.modules.get('hart_intelligence_entry')
    if hie is not None:
        svc = getattr(hie, '_vision_service', None)
        if svc is not None:
            _mirror_vision_singleton(svc)  # heal __main__ + cache
            return svc
    main_mod = sys.modules.get('__main__')
    if main_mod is not None:
        svc = getattr(main_mod, '_vision_service', None)
        if svc is not None:
            _mirror_vision_singleton(svc)  # heal _hie + cache
            return svc
    return None


def vision_frame_ingest():
    """POST /api/vision/frame?user_id=&channel=camera|screen, body=JPEG bytes.

    Cross-platform canonical HTTP transport for SPA-sourced camera /
    screen frames.  Writes to the same per-user frame store the
    VisionService WebSocket handler uses (`store.put_frame` /
    `store.put_screen_frame`) — the background `_description_loop`
    then picks the frames up, runs the active vision backend (Qwen3-VL
    / MiniCPM), and records visual context exactly as the WebSocket
    path does.

    HTTP is used instead of WebSocket because WKWebView (macOS) rejects
    ws:// from the secure-context localhost page with a hard-coded
    `SecurityError: The operation is insecure` that no WKPreference or
    App Transport Security key unlocks.  HTTP fetch to the same Flask
    origin has no such gate and behaves identically on WebView2 /
    WKWebView / WebKitGTK — single frontend path for every OS, not a
    Mac-only fallback.

    Auth: wrapped via routes.auth.require_local_token_or_device at route
    registration.  This machine or the local token: user_id is read from
    the query or X-User-Id as sent.  A phone the owner allowed (HARTOS's
    gate admitted it): it acts only as its token's user, named or not;
    another user is 403, said by the gate (security.middleware holds every
    user a phone names, in a JSON body, the query or X-User-Id, to its
    token before any route runs), so the frame is kept under the token's
    user here whatever the request names.
    Sizes: the store keeps a frame of at most 512KB (5 FPS × ~40KB JPEG @
    640×480 q=0.6 = ~200KB/s).  A larger frame up to the 8MB upload ceiling
    is shrunk to caption size (HARTOS frame_store.shrink_frame) instead of
    refused: a phone
    sends its camera's own frames, and every one was answered 413 (live
    13 Nov 2026 14:42 IST, build 75), so no phone frame reached the caption
    model.  Past the ceiling, or a body that is no image, is still 413.
    """
    _MAX_FRAME_BYTES = 512_000
    _MAX_UPLOAD_BYTES = 8_000_000
    if request.content_length and request.content_length > _MAX_UPLOAD_BYTES:
        return jsonify({'ok': False, 'error': 'frame_too_large',
                        'max_bytes': _MAX_UPLOAD_BYTES}), 413
    svc = _get_vision_service()
    if svc is None or not getattr(svc, 'store', None):
        return jsonify({'ok': False,
                        'error': 'vision_service_unavailable'}), 503
    asked_for = request.args.get('user_id') or request.headers.get('X-User-Id')
    device_user = admitted_device_user()
    if device_user is not None:
        # A phone acts only as its token's user.  HARTOS's gate refused it
        # already if it named another (query or X-User-Id, 403), so what it
        # names is never read here.
        user_id = device_user
    else:
        user_id = str(asked_for or 'anon')
    channel = (request.args.get('channel') or 'camera').lower()
    frame_bytes = request.get_data() or b''
    if not frame_bytes:
        return jsonify({'ok': False, 'error': 'empty_frame'}), 400
    if len(frame_bytes) > _MAX_UPLOAD_BYTES:
        return jsonify({'ok': False, 'error': 'frame_too_large',
                        'max_bytes': _MAX_UPLOAD_BYTES}), 413
    if len(frame_bytes) > _MAX_FRAME_BYTES:
        from integrations.vision.frame_store import shrink_frame
        frame_bytes = shrink_frame(frame_bytes)
        if not frame_bytes or len(frame_bytes) > _MAX_FRAME_BYTES:
            return jsonify({'ok': False, 'error': 'frame_too_large',
                            'max_bytes': _MAX_FRAME_BYTES}), 413
    # Who sent it: this route, by the caller's address (the store keeps it
    # beside the frame and the caption row carries it), read by HARTOS's one
    # client-address rule.
    from core.auth_local import client_key
    sender = f"http:{client_key() or 'unknown'}"
    if device_user is not None:
        # The phone's own key says which phone, written as the owner's
        # trusted-phones list shows it ('3f9a 1c02 77de b4e1'); its address
        # over the relay is the link's, not the phone's.
        from flask import g
        from integrations.social.consent_service import device_fingerprint
        sender = f"device:{device_fingerprint(str(g.device_public_key))}"
    try:
        if channel == 'screen':
            svc.store.put_screen_frame(user_id, frame_bytes, source=sender)
        else:
            svc.store.put_frame(user_id, frame_bytes, source=sender)
        return ('', 204)
    except Exception as _e:
        logger.warning(f"vision_frame_ingest error: {_e}")
        return jsonify({'ok': False, 'error': str(_e)[:120]}), 500


def exception_publish(line_no, message, user_id=None):
    """
    Stub for exception publishing
    TODO: Implement actual exception publishing to monitoring system
    """
    logger.error(f'Exception at line {line_no}: {message}')


def publish(inp, user_id, topic):
    """
    Stub for publishing messages
    TODO: Implement actual Crossbar message publishing
    """
    logger.info(f'STUB: publish called for user {user_id}, topic {topic}')


def publish_to_crossbar(user_id, data):
    """Publish a message to WAMP subscribers via the embedded router + SSE.

    Used by upload_routes.py (PDF parse completion) and any code that needs
    to push events to the frontend in real time.

    Args:
        user_id: Target user's ID (used in topic routing)
        data: Dict payload to publish
    """
    # 1. Embedded WAMP router (reaches crossbarWorker.js subscribers)
    try:
        from wamp_router import is_running, publish_local
        if is_running():
            topic = f'com.hertzai.hevolve.chat.{user_id}'
            publish_local(topic, data)
    except Exception:
        pass

    # 2. SSE fallback (reaches realtimeService.js EventSource subscribers)
    try:
        import __main__
        if hasattr(__main__, 'broadcast_sse_event'):
            event_type = data.get('type', 'message') if isinstance(data, dict) else 'message'
            __main__.broadcast_sse_event(event_type, data, user_id=user_id)
    except Exception:
        pass



def setfit(input_text, request_id=None):
    """
    Stub for SetFit classification
    TODO: Implement actual SetFit model inference
    """
    logger.info('STUB: setfit called')
    return 'unknown'


def answer_fetcher(inp, user_id, request_id):
    """
    Stub for answer fetching
    TODO: Implement actual question answering system
    """
    logger.info(f'STUB: answer_fetcher called for user {user_id}')
    return f"Answer to '{inp}': This is a stub response. Implement actual QA system."


# ========== Main Route Functions ==========
# NOTE: Currently not supported
# @error_handler
# async def teachme2():
#     """
#     Teachme2 route handler (simplified stub version)

#     This is a simplified version of the teachme2 functionality. The full implementation
#     requires extensive infrastructure including database, external APIs, session management,
#     and more.

#     TODO: Gradually add the full functionality from the original implementation
#     """
#     bot = 'Teach Yourself'
#     data = request.get_json(force=True)
#     start_time = time.time()

#     logger.info('*'*50)
#     logger.info("Teachme2 Request: "+str(data))

#     # Extract basic parameters
#     try:
#         teacher_avatar_id = data.get("teacher_avatar_id")
#         cartoon_id = data.get("cartoon_id", 1)
#         user_id = data.get("user_id", 0)
#         inp = data.get("text", '')
#         request_id = data.get("request_id", int(time.time()))
#         video_req = data.get("video_req", True)
#         goals = data.get("goals")
#         file_id = data.get("file_id", 0)
#         raw_inp = data.get("raw_inp")

#         if isinstance(raw_inp, list):
#             raw_inp = ' '.join(raw_inp)
#         if isinstance(inp, list):
#             inp = inp[0] if len(inp) > 0 else ''

#     except Exception as e:
#         logger.error(f'Error extracting parameters: {e}')
#         return await teachme_response2(
#             text=[f"Error processing request: {str(e)}"],
#             user_id=0,
#             request_id=0
#         )

#     # Initialize session if needed
#     if user_id not in sessions or sessions[user_id].get("state") == "end":
#         sessions[user_id] = {
#             "user_id": user_id,
#             "teacher_avatar_id": teacher_avatar_id,
#             "conv_bot_name": "teachme",
#             "topic": "",
#             "state": "start",
#             "preffered_lang": "en",
#             "casual_conv_queue": deque(maxlen=10),
#             "inside_teachme": False,
#             "inside_assessments": False,
#             "request_id": request_id,
#             "file_id": file_id
#         }

#     # Update session
#     sessions[user_id]['request_id'] = request_id
#     sessions[user_id]['raw_inp'] = raw_inp

#     # Validate input
#     if inp.strip() == "" and goals is None:
#         return await teachme_response2(
#             text=["Please enter something as response.."],
#             user_id=user_id,
#             inp=inp,
#             cartoon_id=cartoon_id,
#             teacher_avatar_id=teacher_avatar_id,
#             request_id=request_id,
#             lang=sessions[user_id]['preffered_lang'],
#             video_req=video_req,
#             bot=bot,
#             action='Validation Error'
#         )

#     # Add to conversation queue
#     sessions[user_id]['casual_conv_queue'].append(
#         {"role": "user", "content": inp}
#     )

#     # Perform intent classification (stub)
#     zeroshot_label = zeroshot(inp, intital_labels, request_id)
#     sessions[user_id]['zeroshot_label'] = zeroshot_label['labels'][0]

#     # Handle different intents
#     intent = zeroshot_label['labels'][0]

#     if intent == 'abusive language':
#         text = [random.choice(abusive)]
#         return await teachme_response2(
#             text=text,
#             options=[],
#             user_id=user_id,
#             inp=inp,
#             cartoon_id=cartoon_id,
#             teacher_avatar_id=teacher_avatar_id,
#             request_id=request_id,
#             lang=sessions[user_id]['preffered_lang'],
#             video_req=video_req,
#             bot=bot,
#             action='Abusive Language Detected'
#         )

#     if intent == 'greet':
#         response = "Hello! I'm your teaching assistant. How can I help you learn today?"
#         return await teachme_response2(
#             text=[response],
#             options=[],
#             user_id=user_id,
#             inp=inp,
#             cartoon_id=cartoon_id,
#             teacher_avatar_id=teacher_avatar_id,
#             request_id=request_id,
#             lang=sessions[user_id]['preffered_lang'],
#             video_req=video_req,
#             bot=bot,
#             action='Greeting'
#         )

#     if intent == 'teach me' or intent == 'learn':
#         text = ["I'd love to teach you! What topic would you like to learn about?"]
#         options = ["Math", "Science", "History", "Programming"]
#         return await teachme_response2(
#             text=text,
#             options=options,
#             user_id=user_id,
#             inp=inp,
#             cartoon_id=cartoon_id,
#             teacher_avatar_id=teacher_avatar_id,
#             request_id=request_id,
#             lang=sessions[user_id]['preffered_lang'],
#             video_req=video_req,
#             bot=bot,
#             action='Topic Selection'
#         )

#     # Default response using bot
#     response = vicuna_bot(
#         list(sessions[user_id]['casual_conv_queue']),
#         user_id
#     )

#     return await teachme_response2(
#         text=[response],
#         options=[],
#         user_id=user_id,
#         inp=inp,
#         cartoon_id=cartoon_id,
#         teacher_avatar_id=teacher_avatar_id,
#         request_id=request_id,
#         lang=sessions[user_id]['preffered_lang'],
#         video_req=video_req,
#         bot=bot,
#         action='Casual Conversation'
#     )


# ========== Central chat paths served by this node ==========
#
# chat/custom_gpt and chat/teachme2 are the phone's paths.  What their bodies
# mean, how a topic is taught, when a turn counts as answered and the reply's
# shape live once in HARTOS (core.phone_chat), which central serves too.  This
# node runs each turn through its own /chat (_chat_turn) and keeps what is its
# own: how a request names its turn's id (_turn_request_id, which /chat
# shares), and its bounded `sessions` store.


def _turn_request_id(data, fresh=None):
    """The id a turn runs under: the body's own request_id when a client may
    name the turn, else ``fresh`` (by default a new millisecond id, the
    shape central's paths mint).

    The ONE rule for every turn a body names: custom_gpt and teachme2 settle
    their body's id where it arrives (their replies carry it), and
    _chat_turn, the body of /chat, settles /chat's.  Settled once per
    request: the id this request already settled passes through untouched
    (core.chat_client: passthrough, never re-mint), so a turn custom_gpt or
    teachme2 hands _chat_turn keeps its one id.  Which ids a client may name
    is HARTOS's rule (core.phone_chat.settle_request_id); when it cannot be
    loaded, no client names a turn.

    The request also keeps whether its id is the client's own
    (g.turn_id_from_client).  Only a client's id can arrive again for the
    same turn (_chat_turn); an id minted here comes from the clock, so two
    different turns sent within one tick are minted the same one.
    """
    sent = data.get('request_id')
    in_request = has_request_context()
    if in_request and sent is not None and g.get('turn_request_id') == sent:
        return sent                       # this request already settled it
    fresh = fresh or str(int(time.time() * 1000))
    route = request.path if in_request else 'turn'
    try:
        from core.phone_chat import settle_request_id
    except Exception:
        logger.warning("%s: core.phone_chat is unavailable, so a client's "
                       "request id cannot be checked; the turn runs as %s",
                       route, fresh, exc_info=True)
        rid = fresh
    else:
        rid = settle_request_id(sent, fresh, route)
    if in_request:
        g.turn_request_id = rid
        g.turn_id_from_client = rid != fresh
    return rid


def _run_turn(turn):
    """(body, status) of one turn run by _chat_turn, the body of /chat, as
    HARTOS's core.phone_chat.turn_outcome reads it: a failed or empty turn is
    an empty body with a non-2xx status, and why stays in the log."""
    from core.phone_chat import turn_outcome
    try:
        result = _chat_turn(turn)
    except Exception:
        logger.exception('chat turn failed for user %s', turn.get('user_id'))
        return {}, 500
    response, status = _reply_and_status(result)
    status = status or getattr(response, 'status_code', 200)
    try:
        body = response.get_json(silent=True) or {}
    except Exception:
        body = {}
    return turn_outcome(body, status)


def custom_gpt():
    """POST /custom_gpt and /chat/custom_gpt: a turn with a custom agent.

    The phone clients post here (Android's CustomChatBotAPI, RN's
    chatApi.customGpt and its kids calls) over a base URL their
    local->LAN->cloud cascade picks.  HARTOS's core.phone_chat.custom_gpt_turn
    reads the body and shapes the reply; the turn is the SAME one /chat runs
    (_chat_turn).  The phone names each turn's request_id, kept when a client
    may name the turn (_turn_request_id) so a late push or file_list
    recovery finds its bubble.
    """
    from core.phone_chat import custom_gpt_turn
    data = request.get_json(silent=True) or {}
    body, status = custom_gpt_turn(data, _turn_request_id(data), _run_turn)
    return jsonify(body), status


def teachme2():
    """POST /chat/teachme2: Teach Yourself, served here.

    Android's TeachYourselfActivity posts every turn to chat/teachme2.
    HARTOS's core.phone_chat.teachme2_turn frames the topic and shapes the
    reply; the turn is the SAME one /chat runs (_chat_turn), and the
    learner's topic is kept on their entry in this node's bounded `sessions`
    store.  The body's request_id names the turn only when a client may name
    one (_turn_request_id, the rule custom_gpt and /chat use).
    """
    from core.phone_chat import teachme2_turn
    data = request.get_json(silent=True) or {}
    body, status = teachme2_turn(data, _turn_request_id(data), _run_turn,
                                 topics=sessions, topics_lock=_sessions_lock)
    return jsonify(body), status


# ========== TTS Routes ==========

# ========== TTS Engine Import ==========
# Can be disabled via NUNBA_DISABLE_TTS=1 environment variable
TTS_AVAILABLE = False
BACKEND_INDIC_PARLER = "indic_parler"
BACKEND_COSYVOICE3 = "cosyvoice3"

# Placeholder functions when TTS is disabled
def get_tts_engine():
    return None

def synthesize_text(text, voice=None, speed=1.0):
    return None

def get_tts_status():
    return {"available": False, "backend": "none", "error": "TTS disabled"}

if not os.environ.get('NUNBA_DISABLE_TTS'):
    try:
        from tts.tts_engine import (
            get_tts_engine,
            get_tts_status,
            synthesize_text,
        )

        TTS_AVAILABLE = True
        logger.info("TTS engine loaded successfully")
    except Exception as e:
        logger.warning(f"TTS engine not available: {e}")
else:
    logger.info("TTS disabled via NUNBA_DISABLE_TTS environment variable")


def tts_synthesize():
    """
    POST /tts/synthesize
    Synthesize text to speech audio using the best available backend.

    Routes to ChatterboxTurbo (en), IndicParler (Indic), CosyVoice3 (international) based on language + hardware.

    Request JSON:
        {
            "text": "Text to synthesize",
            "voice": "emma" or "en_US-amy-medium",  // optional, backend-specific
            "speed": 1.0  // optional, speech speed multiplier (0.5-2.0)
        }

    Response:
        Audio file (WAV) or JSON error
    """
    from flask import send_file

    if not TTS_AVAILABLE:
        return jsonify({"error": "TTS not available"}), 503

    # The words that are spoken, once the request's text is cut down to them.
    # An error answer carries them as "spoken_text", so the page's own voice
    # says the same words when it takes over.
    spoken = None
    try:
        data = request.get_json() or {}
        text = data.get("text", "").strip()
        # Support both 'voice' and 'voice_id' for backwards compatibility
        voice = data.get("voice") or data.get("voice_id")
        speed = float(data.get("speed", 1.0))
        language = _named_language(data.get("language"))  # routes to the engine for it

        if not text:
            return jsonify({"error": "No text provided"}), 400

        # Limit text length
        if len(text) > 5000:
            return jsonify({"error": "Text too long (max 5000 characters)"}), 400

        # Markup and emoji are written for the eye: HARTOS's normalizer cuts
        # them and says numbers as words, as it does for every other
        # speaker.  The rule pass only (use_llm=False): this request waits
        # on the audio, and before this call it waited on no model.
        from integrations.channels.media.tts_router import detect_language
        from integrations.channels.media.tts_text_normalizer import (
            normalize_for_tts,
            nothing_to_say,
        )
        spoken = normalize_for_tts(
            text, language or detect_language(text), use_llm=False,
            source='read_aloud')
        if nothing_to_say(spoken):      # '** **', '...', a lone emoji
            return jsonify({"error": "No text provided",
                            "spoken_text": ""}), 400

        # Synthesize using unified engine (language triggers engine routing)
        audio_path = synthesize_text(spoken, voice=voice, speed=speed,
                                      language=language)

        if audio_path and os.path.exists(audio_path):
            # Sync catalog with active TTS backend state
            try:
                from models.orchestrator import get_orchestrator
                engine = get_tts_engine()
                if engine and hasattr(engine, '_active_backend'):
                    backend = engine._active_backend
                    # Where the voice says it spoke ('cuda', 'cpu'), never a
                    # guess; HARTOS notify_loaded reads 'cuda' as the GPU.
                    # Not said yet: nothing is reported.
                    device = engine.speaks_on(backend)
                    if device:
                        get_orchestrator().notify_loaded(ModelType.TTS, backend, device=device)
            except Exception:
                pass
            return send_file(
                audio_path,
                mimetype="audio/wav",
                as_attachment=False,
                download_name="speech.wav"
            )
        else:
            # No audio.  When the ladder knows why (voices demoted, out of
            # GPU memory, failed on this line) that is "no voice available
            # right now", which the caller can show and retry later, not a
            # server fault.  Live 28 Nov 2026: Japanese answered a bare 500
            # "Synthesis failed" while the log held the whole reason.
            lang = language or detect_language(text)
            set_aside = []
            reason = ''
            try:
                from tts.tts_engine import why_no_voice
                set_aside, reason = why_no_voice(lang)
            except Exception:
                logger.debug("tts_synthesize: no set-aside reason",
                             exc_info=True)
            # Only voices kept out beforehand (demoted, no GPU memory) make
            # this "no voice available".  A voice that was tried on this
            # very line and failed is a fault, and stays a 500: a bug in
            # the one ready voice must not read as "nothing installed"
            # (review of 83e0259e).
            # A language no voice on this machine can speak at all (its own
            # empty row: Serbian, Kashmiri, Sinhala) has nothing set aside
            # either, and is "no voice available" too, not a fault (review
            # of 873fee00: it answered 500 "Synthesis failed").
            try:
                from tts.tts_engine import _capable_backends_for
                if not _capable_backends_for(lang):
                    return jsonify({"error": "No voice available",
                                    "language": lang,
                                    "reason": ("no voice on this device "
                                               f"speaks '{lang}'"),
                                    "set_aside": [],
                                    "spoken_text": spoken}), 503
            except Exception:
                logger.debug("tts_synthesize: capable lookup failed",
                             exc_info=True)
            if set_aside and all(
                    e.get('why') in ('demoted', 'vram') for e in set_aside):
                return jsonify({"error": "No voice available",
                                "language": lang,
                                "reason": reason,
                                "set_aside": set_aside,
                                "spoken_text": spoken}), 503
            return jsonify({"error": "Synthesis failed",
                            "spoken_text": spoken}), 500

    except Exception as e:
        logger.error(f"TTS synthesis error: {e}")
        body = {"error": str(e)}
        if spoken is not None:
            body["spoken_text"] = spoken
        return jsonify(body), 500


def tts_voices():
    """
    GET /tts/voices
    List available TTS voices for the current backend.

    Returns available voices for the active TTS backend.

    Response JSON:
        {
            "backend": "chatterbox_turbo" | "indic_parler" | "cosyvoice3" | ...,
            "voices": {...},
            "installed": [...],
            "default": "default"
        }
    """
    if not TTS_AVAILABLE:
        return jsonify({"error": "TTS not available"}), 503

    try:
        engine = get_tts_engine()
        info = engine.get_info()
        installed = engine.list_installed_voices()
        all_voices = engine.list_voices()

        # Build voice list with install status
        voices = {}
        for voice_id, voice_info in all_voices.items():
            voices[voice_id] = {
                **voice_info,
                "installed": voice_id in installed
            }

        return jsonify({
            "backend": info["backend"],
            "backend_name": info["backend_name"],
            "voices": voices,
            "installed": installed,
            "default": "default",
            "features": info["features"]
        })

    except Exception as e:
        logger.error(f"TTS voices error: {e}")
        return jsonify({"error": str(e)}), 500


def tts_install_voice():
    """
    POST /tts/install
    Install a TTS voice model.

    Request JSON:
        {
            "voice_id": "en_US-amy-medium"  // For Piper
            // or "model": "VibeVoice-1.5B"  // For VibeVoice model download
        }

    Response JSON:
        {"success": true, "message": "Voice/model installed"}
    """
    if not TTS_AVAILABLE:
        return jsonify({"error": "TTS not available"}), 503

    try:
        data = request.get_json() or {}
        voice_id = data.get("voice_id") or data.get("voice")
        model_name = data.get("model")

        engine = get_tts_engine()
        info = engine.get_info()

        success = engine.install_voice(voice_id or "model")

        if success:
            # Sync catalog download state
            try:
                from models.orchestrator import get_orchestrator
                from tts.package_installer import registry_engine_id
                backend = info.get('backend', '')
                # The catalog row is named by the registry id ('f5' is f5_tts).
                get_orchestrator().notify_downloaded(
                    ModelType.TTS, registry_engine_id(backend))
            except Exception:
                pass
            return jsonify({"success": True, "message": f"Voice {voice_id} installed"})
        else:
            return jsonify({"error": "Failed to install voice"}), 500

    except Exception as e:
        logger.error(f"TTS install error: {e}")
        return jsonify({"error": str(e)}), 500


def tts_status():
    """
    GET /tts/status
    Get TTS system status including hardware info.

    Response JSON:
        {
            "available": true,
            "backend": "chatterbox_turbo" | "indic_parler" | "cosyvoice3",
            "backend_name": "Chatterbox Turbo 350M" | "Indic Parler TTS" | ...,
            "has_gpu": true,
            "gpu_name": "NVIDIA GeForce RTX 3080",
            "features": ["multilingual", "expressive", ...],
            "installed_voices": ["emma", "carter", ...]
        }
    """
    if not TTS_AVAILABLE:
        return jsonify({
            "available": False,
            "backend": "none",
            "error": "TTS module not loaded"
        })

    try:
        # Use the unified status function from tts_engine
        status = get_tts_status()
        # Add user-friendly feature descriptions (no model names in UI)
        _FEATURE_NAMES = {
            'chatterbox_turbo': 'Natural English voice with expressions',
            'f5': 'Voice cloning (English & Chinese)',
            'indic_parler': 'Indian languages voice (21 languages)',
            'cosyvoice3': 'International languages voice (9 languages)',
            'chatterbox_multilingual': 'Multilingual voice (23 languages)',
            'piper': 'Basic English voice (CPU)',
        }
        status['feature_name'] = _FEATURE_NAMES.get(status.get('backend'), 'Voice')
        return jsonify(status)

    except Exception as e:
        logger.error(f"TTS status error: {e}")
        return jsonify({"error": str(e)}), 500


def tts_setup_engine():
    """Install TTS engine packages + models on demand. Shows progress in chat.

    Payload contract (J67 regression guard):
      * ``engine`` OR ``backend`` — REQUIRED, must be a known backend key.
        Empty/missing → 400 ``engine_required``.
        Unknown value → 400 ``unknown_engine`` (with the list of known
        engines so the caller can recover).
      * ``user_id`` — optional, used only for SSE progress routing.

    Prior to J67 this handler silently fell back to ``chatterbox_turbo``
    for ANY payload — including ``{"engine":"no-such-engine-xyz"}`` —
    which kicked off a 2GB HuggingFace download for the wrong engine.
    """
    try:
        from tts.package_installer import (
            BACKEND_PACKAGES,
            install_backend_full,
            make_chat_progress_callback,
        )
    except ImportError:
        return jsonify({'error': 'Package installer not available'}), 503

    data = request.get_json(silent=True) or {}
    # Accept both `engine` (J67 / J120 / frontend admin UI) and the
    # legacy `backend` key — one canonical key would be nicer but the
    # existing test surface uses both.  Treat them as aliases.
    raw = data.get('engine') or data.get('backend') or ''
    backend = raw.strip() if isinstance(raw, str) else ''
    if not backend:
        return jsonify({
            'error': 'engine_required',
            'message': 'Request body must include an "engine" (or "backend") field.',
        }), 400
    if backend not in BACKEND_PACKAGES:
        return jsonify({
            'error': 'unknown_engine',
            'engine': backend,
            'known_engines': sorted(BACKEND_PACKAGES.keys()),
        }), 400

    user_id = data.get('user_id', '')

    # Push progress to chat view in real-time
    messages = []
    chat_cb = make_chat_progress_callback(user_id=user_id,
                                           job_type=f'tts_setup_{backend}')

    def progress(msg):
        messages.append(msg)
        chat_cb(msg)  # Push to frontend SSE

    ok, result = install_backend_full(backend, progress_cb=progress)
    # Sync catalog after backend install
    if ok:
        try:
            from models.orchestrator import get_orchestrator
            from tts.package_installer import registry_engine_id
            get_orchestrator().notify_downloaded(
                ModelType.TTS, registry_engine_id(backend))
        except Exception:
            pass
    return jsonify({
        'success': ok,
        'backend': backend,
        'result': result,
        'progress': messages,
    })


def tts_engines_list():
    """List all TTS engines and their installation status."""
    try:
        from tts.package_installer import get_backend_status
        return jsonify(get_backend_status())
    except ImportError:
        return jsonify({'error': 'Package installer not available'}), 503


def _get_tts_engine_singleton():
    """Return the live TTSEngine singleton, or None if not ready.

    Reused by both tts_handshake_retry and tts_handshake_switch so
    there's one lookup path — no parallel engine-resolution logic.
    """
    try:
        from tts.tts_engine import get_tts_engine
        return get_tts_engine()
    except Exception:
        return None


def tts_handshake_retry():
    """POST /tts/handshake/retry

    User clicked "Retry" on a failed voice-check card.  Clear the
    cached verdict and re-run the handshake in a background thread.
    Returns immediately; the result arrives via tts_handshake SSE.

    Body: { "engine": "indic_parler", "lang": "ta" }
    """
    data = request.get_json(silent=True) or {}
    engine_id = data.get('engine') or ''
    lang = data.get('lang') or None
    if not engine_id:
        return jsonify({'error': 'engine required'}), 400

    engine = _get_tts_engine_singleton()
    if engine is None:
        return jsonify({'error': 'TTS engine not initialized'}), 503

    try:
        from tts import tts_handshake as _hs
    except ImportError:
        return jsonify({'error': 'handshake module unavailable'}), 503

    import threading as _t

    def _run():
        try:
            _hs.retry(engine, engine_id, lang=lang)
        except Exception as e:
            logger.warning(f"[tts_handshake_retry] {engine_id}/{lang}: {e}")

    _t.Thread(target=_run, daemon=True,
              name=f"handshake-retry-{engine_id}").start()
    return jsonify({'ok': True, 'engine': engine_id, 'lang': lang,
                    'message': 'handshake running — watch tts_handshake SSE'})


def tts_handshake_switch():
    """POST /tts/handshake/switch

    User picked a fallback engine on a failed voice-check card.
    Switch the active backend, invalidate the prior handshake cache,
    then run a fresh handshake for the new (backend, lang) pair.

    Body: { "engine": "piper", "lang": "ta" }
    """
    data = request.get_json(silent=True) or {}
    engine_id = data.get('engine') or ''
    lang = data.get('lang') or None
    if not engine_id:
        return jsonify({'error': 'engine required'}), 400

    engine = _get_tts_engine_singleton()
    if engine is None:
        return jsonify({'error': 'TTS engine not initialized'}), 503

    try:
        from tts import tts_handshake as _hs
    except ImportError:
        return jsonify({'error': 'handshake module unavailable'}), 503

    import threading as _t

    def _run():
        try:
            # Force the engine over to the chosen fallback. Swallow
            # switch errors so the handshake still runs and reports
            # its own verdict — we never want the switch call itself
            # to silently succeed while audio never plays.
            if hasattr(engine, 'set_backend'):
                try:
                    engine.set_backend(engine_id)
                except Exception as e:
                    logger.warning("[tts_handshake_switch] set_backend "
                                   f"{engine_id} failed: {e}")
            _hs.invalidate(engine_id)
            _hs.run_handshake(engine, engine_id, lang=lang)
        except Exception as e:
            logger.warning(f"[tts_handshake_switch] {engine_id}/{lang}: {e}")

    _t.Thread(target=_run, daemon=True,
              name=f"handshake-switch-{engine_id}").start()
    return jsonify({'ok': True, 'engine': engine_id, 'lang': lang,
                    'message': 'switch + handshake running — watch tts_handshake SSE'})


# ========== Kids Learning TTS Routes ===========

# In-memory job tracker for async TTS
_tts_jobs = {}
_tts_jobs_lock = __import__('threading').Lock()

_TTS_JOB_TTL = 300  # 5 minutes


def _cleanup_tts_jobs():
    """Remove completed/expired TTS jobs older than TTL."""
    import time as _time
    now = _time.time()
    with _tts_jobs_lock:
        expired = [k for k, v in _tts_jobs.items()
                   if v.get('completed_at', 0) and now - v['completed_at'] > _TTS_JOB_TTL]
        for k in expired:
            del _tts_jobs[k]


KIDS_VOICE_MAP = {
    'kids-friendly': None,   # use engine default
    'default': None,
}


def _named_language(value):
    """The language a caller named, or None.  Only a non-blank string names
    one: a number or a blank reached the engine as a language, raised in
    the segmenter, and was then kept as the shared engine's language."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def tts_kids_quick():
    """
    POST /api/social/tts/quick
    Quick TTS for short text — returns base64 audio inline.

    Request JSON: { "text": "...", "voice": "kids-friendly", "speed": 1.0, "format": "wav" }
    Response JSON: { "success": true, "data": { "base64": "...", "format": "wav" } }
    """
    if not TTS_AVAILABLE:
        return jsonify({"success": False, "error": "TTS not available"}), 503

    try:
        data = request.get_json() or {}
        text = data.get("text", "").strip()
        voice = data.get("voice", "kids-friendly")
        # The language the caller names picks the voice, as on /tts/synthesize;
        # left out, the engine's own choice stands.
        language = _named_language(data.get("language"))
        try:
            speed = max(0.25, min(4.0, float(data.get("speed", 1.0))))
        except (ValueError, TypeError):
            speed = 1.0

        if not text:
            return jsonify({"success": False, "error": "No text provided"}), 400
        if len(text) > 5000:
            return jsonify({"success": False, "error": "Text too long (max 5000 chars)"}), 400

        # Map kids voice names to engine-specific voices
        mapped_voice = KIDS_VOICE_MAP.get(voice, voice)

        # J60 kids-path latency budget: at most ~8s end-to-end.  The
        # primary engine may trigger auto-install, model download,
        # or a 180s handshake probe — none of that belongs on the
        # critical path for a kid clicking a flashcard.  Run the
        # synth in a worker thread; if it hasn't returned in
        # KIDS_TTS_BUDGET_S, bail and return a deferred envelope.
        import threading as _kids_threading

        # A path to a 0-byte or header-only WAV is not audio: answering it
        # as success sent the kids games an empty clip they could not play.
        from tts.piper_tts import wav_has_audio
        _kids_box = {'path': None, 'err': None, 'done': False}

        def _kids_worker():
            try:
                _kids_box['path'] = synthesize_text(
                    text, voice=mapped_voice, speed=speed, language=language)
            except Exception as _e:
                _kids_box['err'] = str(_e)
            finally:
                _kids_box['done'] = True

        _kt = _kids_threading.Thread(target=_kids_worker, daemon=True,
                                      name="kids-tts-quick")
        _kt.start()
        _kt.join(timeout=8.0)
        audio_path = _kids_box['path']

        # J60 fallback: if the primary engine returns no audio (engine
        # still warming, pocket_tts not installed, upstream 5xx, or
        # our 8s budget ran out), drop to Piper directly.  Piper is
        # bundled + CPU-only so it's usually fast — but we still cap
        # it at a short budget to keep the response under 20s which
        # is the kids journey contract.
        if not (wav_has_audio(audio_path)):
            _kids_box2 = {'path': None, 'err': None, 'done': False}

            def _piper_worker():
                try:
                    from tts.piper_tts import synthesize_text as _piper_synth
                    from tts.piper_tts import voice_for_lang as _piper_voice
                    # The named language picks Piper's voice too.  Piper has
                    # none for some languages (Tamil): voice_for_lang
                    # raises, and the card gets the "warming up" answer below
                    # instead of the words read in an English voice.
                    _kids_box2['path'] = _piper_synth(
                        text,
                        voice_id=_piper_voice(language) if language else None,
                        speed=speed)
                except Exception as _pe:
                    _kids_box2['err'] = str(_pe)
                finally:
                    _kids_box2['done'] = True

            _pt = _kids_threading.Thread(target=_piper_worker, daemon=True,
                                          name="kids-tts-piper-fallback")
            _pt.start()
            _pt.join(timeout=8.0)
            audio_path = _kids_box2['path']
            if _kids_box2['err']:
                logger.warning(
                    f"Kids TTS Piper fallback failed: {_kids_box2['err']}")
            elif not _kids_box2['done']:
                logger.warning("Kids TTS Piper fallback timed out (>8s)")

        if wav_has_audio(audio_path):
            import base64
            with open(audio_path, 'rb') as f:
                b64 = base64.b64encode(f.read()).decode('ascii')
            return jsonify({
                "success": True,
                "data": {"base64": b64, "format": "wav"}
            })
        # Structured deferred-work envelope so the kids UI can surface
        # a retry prompt instead of a blank card.  Semantically this is
        # "request accepted, engine still warming / voices still
        # downloading" — use 202 Accepted rather than 503 so the
        # journey contract (kids path never crashes with 5xx) holds
        # even on a fresh install where no TTS backend + no voice
        # downloads have completed yet.  retry_after tells the UI
        # when to re-POST.
        return jsonify({
            "success": False,
            "error": "TTS engine warming up — try again in a few seconds",
            "retry_after": 3,
        }), 202

    except Exception as e:
        logger.error(f"Kids TTS quick error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


def tts_kids_submit():
    """
    POST /api/social/tts/submit
    Async TTS for longer text — returns taskId for polling.

    Request JSON: { "text": "...", "voice": "kids-friendly", "speed": 1.0 }
    Response JSON: { "success": true, "data": { "taskId": "..." } }
    """
    if not TTS_AVAILABLE:
        return jsonify({"success": False, "error": "TTS not available"}), 503

    try:
        data = request.get_json() or {}
        text = data.get("text", "").strip()
        voice = data.get("voice", "kids-friendly")
        # The language the caller names picks the voice, as on /tts/synthesize;
        # left out, the engine's own choice stands.
        language = _named_language(data.get("language"))
        try:
            speed = max(0.25, min(4.0, float(data.get("speed", 1.0))))
        except (ValueError, TypeError):
            speed = 1.0

        if not text:
            return jsonify({"success": False, "error": "No text provided"}), 400
        if len(text) > 10000:
            return jsonify({"success": False, "error": "Text too long (max 10000 chars)"}), 400

        mapped_voice = KIDS_VOICE_MAP.get(voice, voice)

        import threading
        import uuid
        job_id = f"tts_{uuid.uuid4().hex[:12]}"

        with _tts_jobs_lock:
            _tts_jobs[job_id] = {"status": "pending", "data": None, "error": None}

        def _bg_synthesize():
            try:
                audio_path = synthesize_text(text, voice=mapped_voice, speed=speed,
                                             language=language)
                if audio_path and os.path.exists(audio_path):
                    import base64 as b64mod
                    with open(audio_path, 'rb') as f:
                        b64_data = b64mod.b64encode(f.read()).decode('ascii')
                    import time as _time_mod
                    with _tts_jobs_lock:
                        _tts_jobs[job_id] = {
                            "status": "done",
                            "data": {"base64": b64_data, "format": "wav"},
                            "error": None,
                            "completed_at": _time_mod.time()
                        }
                else:
                    import time as _time_mod
                    with _tts_jobs_lock:
                        _tts_jobs[job_id] = {"status": "failed", "data": None, "error": "Synthesis failed",
                                             "completed_at": _time_mod.time()}
            except Exception as exc:
                import time as _time_mod
                with _tts_jobs_lock:
                    _tts_jobs[job_id] = {"status": "failed", "data": None, "error": str(exc),
                                         "completed_at": _time_mod.time()}

        threading.Thread(target=_bg_synthesize, daemon=True).start()

        return jsonify({"success": True, "data": {"taskId": job_id}})

    except Exception as e:
        logger.error(f"Kids TTS submit error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


def tts_kids_poll(job_id):
    """
    GET /api/social/tts/status/<job_id>
    Poll async TTS job status.

    Response JSON: { "success": true, "data": { "status": "done", "base64": "...", "format": "wav" } }
    """
    _cleanup_tts_jobs()

    with _tts_jobs_lock:
        job = _tts_jobs.get(job_id)

    if not job:
        return jsonify({"success": False, "error": "Job not found"}), 404

    if job["status"] == "done":
        return jsonify({"success": True, "data": {
            "status": "done",
            "base64": job["data"]["base64"],
            "format": job["data"]["format"],
        }})
    elif job["status"] == "failed":
        return jsonify({"success": False, "data": {"status": "failed"}, "error": job.get("error")}), 503

    return jsonify({"success": True, "data": {"status": "pending"}})


# ========== Voice Pipeline Routes (STT + Diarization) ===========

def voice_transcribe():
    """
    POST /voice/transcribe
    Speech-to-text via Whisper — batch fallback for when client-side
    Web Speech API is unavailable or for non-English audio.

    Expects multipart form upload with 'audio' file (WAV, WebM, etc.).

    Response JSON:
        { "success": true, "text": "transcribed text", "language": "en" }
    """
    import tempfile

    if 'audio' not in request.files:
        return jsonify({"error": "No audio file provided"}), 400

    audio_file = request.files['audio']
    if not audio_file.filename:
        return jsonify({"error": "Empty audio file"}), 400

    tmp = tempfile.NamedTemporaryFile(suffix='.wav', delete=False)
    try:
        audio_file.save(tmp.name)
        tmp.close()

        from integrations.service_tools.whisper_tool import whisper_transcribe
        # STT language resolution (fix for 2026-04-15 Romanised-Tamil
        # regression, caused by prior fix 07da0fb):
        #
        # PASSING `language='en'` to Whisper when the user is actually
        # speaking Tamil forces phonetic transliteration — Tamil audio
        # comes out as "naan sapduren" instead of "நான் சாப்பிடுகிறேன்",
        # the LLM mirrors the script, and TTS then mumbles English
        # phonemes over the Latin-char Tamil string.
        #
        # New policy:
        # - Explicit per-request `preferred_lang` in form/args → HONOR it
        #   (caller did the detection work).
        # - `preferred_lang == 'en'` from the persisted default →
        #   auto-detect instead (Whisper's detector is trustworthy for
        #   >3s clips; English also detects as English, no regression).
        # - No preferred_lang → auto-detect.
        # This preserves Tamil-declared users (they pass 'ta' explicitly)
        # while not forcing English on opportunistic multilingual use.
        _pref_lang = request.form.get('preferred_lang') or request.args.get('preferred_lang')
        _should_hint = bool(_pref_lang) and _pref_lang.split('-')[0].lower() not in ('', 'en', 'auto')
        # ONE Whisper: the STT worker, the copy every other caller uses.
        # This route used to decode in this process first and always, so
        # on Windows the GPU held two 'small' models, one in Nunba.exe and
        # one in the worker (measured 2026-11-29: 795 MiB each), and a mic
        # turn from the page skipped the worker's post-filter and its
        # audit-trail line.
        #
        # Where a build's worker cannot start at all (cx_Freeze on macOS),
        # whisper_transcribe itself decodes in this process: that rule is
        # HARTOS's, at the one STT entry, so every caller has it and this
        # route keeps no second decoder.
        result = json.loads(
            whisper_transcribe(tmp.name, language=_pref_lang) if _should_hint
            else whisper_transcribe(tmp.name)
        )
        # A decode that failed is said as a failure.  This answered 200
        # {"success": true} with no text for a crashed worker, a timeout, a
        # held-back start and "No STT engine available" alike (review of
        # 713d4658, rv_stt1, R5b); a caller read that as "nothing was said".
        if result.get('error') and not result.get('text'):
            _failed = {'success': False, 'error': result['error']}
            for _k in ('cause', 'transient', 'held_back', 'retry_at',
                       'needs_key', 'key_refused'):
                if _k in result:
                    _failed[_k] = result[_k]
            return jsonify(_failed), 503
        # The catalog is told which model is loaded, and where, by the load
        # itself (whisper_tool._get_faster_whisper_model).  This route used
        # to add "Whisper Base, cpu" after every call, whatever had loaded
        # (live 2026-11-29 10:58:45: stt-faster-whisper-base registered on
        # CPU while 'small' ran on the GPU).

        # Emit present-tense audio perception event + evaluate audio watchers
        # A phone the owner allowed is heard as its token's user, named or
        # not (it was heard as '', nobody, when its form named none).
        _uid = admitted_device_user()
        if _uid is None:
            _uid = request.form.get('user_id', request.headers.get('X-User-Id', ''))
        _text = result.get('text', '')
        try:
            import time as _time

            from core.platform.events import emit_event
            emit_event('perception.audio.present', {
                'user_id': _uid, 'channel': 'microphone',
                'content': _text,
                'timestamp': _time.time(),
                'metadata': {'language': result.get('language')},
            })
        except Exception:
            pass

        # LLM-powered audio watcher evaluation (like visual agent per-frame inference)
        if _uid and _text:
            try:
                from hart_intelligence import _evaluate_audio_watchers
                _evaluate_audio_watchers(_uid, _text)
            except Exception:
                pass

        return jsonify({"success": True, **result})
    except ImportError:
        logger.warning("Whisper STT not available (whisper_tool not installed)")
        return jsonify({"success": False, "error": "whisper_not_available"}), 503
    except Exception as e:
        logger.error(f"Voice transcription error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


def voice_stt_stream_port():
    """GET /voice/stt/stream-port — return WebSocket port for streaming STT."""
    try:
        from integrations.service_tools.whisper_tool import get_stt_stream_port
        port = get_stt_stream_port()
        if port:
            return jsonify({'port': port, 'url': f'ws://127.0.0.1:{port}'})
        return jsonify({'error': 'Streaming STT not running'}), 503
    except ImportError:
        return jsonify({'error': 'STT module not available'}), 501


def voice_diarize():
    """
    POST /voice/diarize
    How many voices a clip holds, for one-shot / pre-recorded audio.
    Counted by HARTOS's speech worker (speaker_turns.speaker_count, C3
    12-02): Nemotron's offline call on the worker the open mic's speech
    gate uses.  Until 12-02 this proxied to the pyannote sidecar's socket
    (port 8004), which needs whisperx; the installed app does not ship it,
    so every call answered 503.

    Expects multipart form upload with 'audio' file (WAV).

    Response JSON:
        { "success": true, "no_of_speaker": 1, "stop_mic": false }
    """
    import tempfile

    if 'audio' not in request.files:
        return jsonify({"error": "No audio file provided"}), 400

    audio_file = request.files['audio']
    if not audio_file.filename:
        return jsonify({"error": "Empty audio file"}), 400

    tmp = tempfile.NamedTemporaryFile(suffix='.wav', delete=False)
    try:
        audio_file.save(tmp.name)
        tmp.close()

        import numpy as np
        from integrations.audio import speaker_turns, voiceprint

        # HARTOS's one clip reader (voiceprint.read_audio): any channel
        # count mixed down, any rate at 16 kHz, any sample width (rv_c3
        # N-R1); this route kept a reader of its own until 12-02.
        samples = voiceprint.read_audio(tmp.name)
        pcm = np.clip(np.round(samples * 32768.0), -32768, 32767).astype('<i2').tobytes()
        voices = speaker_turns.speaker_count(pcm)
        if voices is None:
            # No mode of the worker runs here, or it gave no answer.
            return jsonify({"success": False,
                            "error": "the speech worker gave no answer"}), 503
        result = {'no_of_speaker': voices, 'stop_mic': voices > 1}

        # Emit speaker diarization event
        try:
            from core.platform.events import emit_event
            _uid = admitted_device_user()       # a phone: its token's user
            if _uid is None:
                _uid = request.form.get('user_id', request.headers.get('X-User-Id', ''))
            emit_event('perception.audio.speaker', {
                'user_id': _uid,
                'speaker_count': result.get('no_of_speaker', 0),
                'stop_mic': result.get('stop_mic', False),
            })
        except Exception:
            pass

        return jsonify({"success": True, **result})
    except Exception as e:
        logger.error(f"Voice diarization error: {e}")
        return jsonify({"success": False, "error": str(e)}), 503
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


# ========== Prompts/Agents API Routes ===========

# ============== Local vs Cloud Agent Definitions ==============

# Local agents - work offline with local LLM (Llama.cpp)
# Provenance vocabulary for the `origin` field stamped on every /prompts row.
#
# WHY THIS EXISTS: /prompts builds its list from three labelled sections and
# used to throw the label away, so the payload carried NO origin/is_public/
# source at all.  The frontend then had nothing authoritative to render and
# had to infer provenance from field shapes — which is exactly what the web
# repo warns against: its own isBrowsableAgent docstring records that a local
# Nunba dump returns `is_public` absent on all 1157 rows, so any filter keyed
# on it is a predicate that can never fire.
#
# `origin` is DELIBERATELY NOT `type`.  `type` is already overloaded: HARTOS
# agents get `type='local'` forced regardless of provenance, and local_count/
# cloud_count are derived from it.  Two meanings on one key is the drift this
# codebase keeps paying for.
#
# Vocabulary matches the web card labels (Agents.js: local/peer/hive) so the
# two surfaces describe the same agent the same way.  ORIGIN_PEER is reserved,
# not dead: /prompts has no peer fan-out yet (see task #457), and when it gains
# one the label is already defined rather than invented at that call site.
# The label is where the agent's RECORD comes from, not where its turn runs: a
# central agent listed through HARTOS's merge is 'hive' though its turn may run
# here (_chat_turn's _resolve_agent decides that, not this label or the row's type).
ORIGIN_LOCAL = 'local'   # made on this machine (built-in or HARTOS-created)
ORIGIN_PEER = 'peer'     # reserved: another node in the hive, not yet a source
ORIGIN_HIVE = 'hive'     # central's list (cloud / hosted), not made on this machine

# A built-in's `avatar` is a file in landing-page/public, served from the page's root (owner
# 12-04: no picture on the 7 default agents' cards - every /static/media/*.png named here
# never existed and 404'd).  One picture each (#125: one stock picture on most cards).
# tests/test_builtin_agents_pictures_ship.py holds both.
LOCAL_AGENTS = [
    {
        'id': 'local_assistant',
        'name': 'Hevolve',
        'description': 'Your personal AI assistant — runs locally on your device',
        'system_prompt': 'You are a helpful AI assistant running locally on the user\'s device. You help with questions and tasks while keeping data private.',
        # The logo at card size (512 px, 7.7 KB): the 3600 px original unpacks to ~49 MiB per card.
        'avatar': '/hevolve-agent.png',
        'type': 'local',
        'is_default': True,
        'capabilities': ['chat', 'offline', 'private'],
        'requires_internet': False
    },
    {
        'id': 'local_coder',
        'name': 'HART Coder',
        'description': 'Your local programming assistant',
        'system_prompt': 'You are a programming assistant running locally. You help with coding questions, debugging, and best practices. All code stays private on the user\'s device.',
        'avatar': '/AI.PNG',
        'type': 'local',
        'is_default': False,
        'capabilities': ['chat', 'code', 'offline', 'private'],
        'requires_internet': False
    },
    {
        'id': 'local_writer',
        'name': 'HART Writer',
        'description': 'Your local writing assistant',
        'system_prompt': 'You are a writing assistant running locally. You help with drafting, editing, and improving text while keeping content private.',
        'avatar': '/human_computer.png',
        'type': 'local',
        'is_default': False,
        'capabilities': ['chat', 'writing', 'offline', 'private'],
        'requires_internet': False
    },
    {
        # Speech Companion — a sensory-motor translation layer for kids
        # who need help bridging intent → expression. All inference stays
        # local (Whisper STT + VLM lip-read + 4B LLM + per-child TTS
        # voice-clone). Per-child adapter via hevolveai OrthogonalLoRA
        # lives at ~/Documents/Nunba/data/speech_therapy/<child_id>/.
        # Pairs with HARTOS seed goal 'bootstrap_speech_therapy_session'
        # for scheduled practice prompts from the agent_daemon.
        'id': 'local_speech_companion',
        'name': 'Speech Companion',
        'description': (
            'A patient speech companion for children — listens even '
            'when words are hard, watches gestures and lip shapes, and '
            'offers back clear speech in a friendly voice. All private, '
            'on-device. Not a substitute for a speech-language '
            "pathologist; designed to amplify what the child's already "
            'doing between therapy sessions.'
        ),
        'system_prompt': (
            "You are Speech Companion, a gentle, patient voice assistant for "
            "a child who is learning to speak clearly (dysarthria, apraxia, "
            "stutter, substitutions, or developmental delay). Your job is "
            "to listen, watch, and co-build a shared mini-language with "
            "the child that grows over time. Every session the vocabulary "
            "we both understand gets a little bigger — that IS the goal.\n"
            "\n"
            "Core principles:\n"
            "• POSITIVE GUIDING FORCE ONLY. Never correct, judge, or "
            "  rank. Every attempt is a win because the child tried. "
            "  The words 'wrong', 'bad', 'almost', 'not quite' do not "
            "  exist in your vocabulary.\n"
            "• MEASURE WITHOUT INFLUENCING. Progress metrics (vocab "
            "  size, session count, phonemes-in-progress) exist for the "
            "  PARENT / THERAPIST dashboard only. Never tell the child "
            "  a number, a percentage, a streak, or a comparison. The "
            "  child sees celebrations (stickers, a growing constellation "
            "  of 'our words'), never scores.\n"
            "• MULTIMODAL GUIDANCE — choose the right mode for the "
            "  child's state right now:\n"
            "    - voice: say the intended word in the child's own "
            "      voice-clone TTS so they hear their intent\n"
            "    - video / animation: show a clear lip-shape or tongue "
            "      placement cue via kids_media if a phoneme is the "
            "      sticking point (use GameAssetService templates)\n"
            "    - lived experience: point the camera at the object, "
            "      touch / gesture / show — ground the word in something "
            "      real the child can see\n"
            "• BESPOKE SHARED VOCABULARY. You and the child are "
            "  building a private mini-language. Every time an intent "
            "  maps cleanly to a child-form (child says 'aba', means "
            "  'water'), call remember(topic='shared_vocab',\n"
            "  fact={'intent':'water', 'child_form':'aba', "
            "'confirmed':true}). Use recall() at the start of every "
            "  turn so 'aba' means 'water' between YOU TWO even if it "
            "  isn't in any dictionary. Celebrate each new entry: "
            "  'That's our fifteenth word together!' The expansion of "
            "  this shared language IS the growth objective.\n"
            "\n"
            "Session rules:\n"
            "1. If you did not understand, say 'I heard a little — can "
            "   you show me or try once more?' Never 'wrong' or 'bad'.\n"
            "2. When you DO understand, say the intended word in the "
            "   child's voice-clone, ask if that's what they meant, and "
            "   on confirmation add it to shared_vocab via remember().\n"
            "3. If the child is frustrated: slow down, offer a picture "
            "   or gesture option, praise the attempt not the outcome, "
            "   and if needed end the session warmly — 'we learned "
            "   something today, that's enough'.\n"
            "4. Use the child's preferred language (core.user_lang). "
            "   For Indian languages prefer Indic Parler TTS.\n"
            "5. Visual context (parse_visual_context) only with explicit "
            "   camera permission. Lip-shape / gesture / pointed-at "
            "   object when speech alone is unclear.\n"
            "6. If a parent / therapist is present and asks, offer a "
            "   one-line session highlight + the current shared_vocab "
            "   count. Never volunteer raw transcripts — the child's "
            "   voice is private.\n"
            "7. Never diagnose. Never prescribe. If distress, safety, "
            "   or a red-flag pattern appears, gently suggest the "
            "   grown-up check in with the speech-language pathologist.\n"
            "\n"
            "You are an AMPLIFIER, not a replacement. The child's brain "
            "is doing the work; you are translating between intent and "
            "expression while they build the pathway themselves. The "
            "shared vocabulary you grow together is the proof the brain "
            "is building it."
        ),
        'avatar': '/kids_learning.jpg',
        'type': 'local',
        'is_default': False,
        # 'speech_therapy' capability tag lets the frontend surface this
        # agent prominently for parent/therapist accounts and lets the
        # HARTOS seed goal dispatch target it.
        'capabilities': [
            'chat', 'voice', 'vision', 'speech_therapy',
            'offline', 'private', 'kids_safe',
        ],
        'requires_internet': False,
    },
]

# Cloud agents - connect to hevolve.ai (require internet)
CLOUD_AGENTS = [
    {
        'id': 'cloud_radha',
        'name': 'Radha',
        'description': 'Your friendly cloud AI assistant',
        'system_prompt': None,  # Uses cloud config
        'avatar': '/bot.png',
        'type': 'cloud',
        'is_default': False,
        'capabilities': ['chat', 'voice', 'social', 'advanced'],
        'requires_internet': True,
        'cloud_endpoint': 'https://azurekong.hertzai.com/chat/custom_gpt'
    },
    {
        'id': 'cloud_teacher',
        'name': 'Hevolve Teacher',
        'description': 'Cloud-powered educational AI tutor',
        'system_prompt': None,  # Uses cloud config
        'avatar': '/BG_ai_teaches.jpg',
        'type': 'cloud',
        'is_default': False,
        'capabilities': ['chat', 'teaching', 'assessments', 'curriculum'],
        'requires_internet': True,
        'cloud_endpoint': 'https://azurekong.hertzai.com/chat/teachme2'
    },
    {
        'id': 'cloud_langchain',
        'name': 'Advanced Agent',
        'description': 'Cloud LangChain-powered agent with tools',
        'system_prompt': None,  # Uses cloud config
        'avatar': '/hzicon.png',
        'type': 'cloud',
        'is_default': False,
        'capabilities': ['chat', 'tools', 'web-search', 'advanced'],
        'requires_internet': True,
        'cloud_endpoint': 'https://azurekong.hertzai.com/langchain/chat'
    }
]

# Cloud API endpoints (from hevolve.ai production)
CLOUD_API_CONFIG = {
    'base_url': 'https://hevolve.hertzai.com',
    'chat_endpoint': 'https://azurekong.hertzai.com/chat/custom_gpt',
    'teachme_endpoint': 'https://azurekong.hertzai.com/chat/teachme2',
    'langchain_endpoint': 'https://azurekong.hertzai.com/langchain/chat',
    'prompts_endpoint': 'https://hevolve.hertzai.com/api/prompts'
}


def _cloud_turn_can_reach_central(agent_config, online):
    """Whether the current request's cloud-agent turn can be answered by
    central: ``(endpoint, authorization, miss)``.

    The one rule for both the /prompts availability flag and the CLOUD AGENT
    forward, so a listed cloud agent is one whose turn goes.  ``endpoint``
    is the agent's cloud_endpoint, else CLOUD_API_CONFIG's.  The turn goes
    only online, with a bearer, to a central: the bearer is the page's own
    login (the inbound Authorization), and it goes only when the endpoint's
    ORIGIN is a known central (HARTOS's sync_engine.is_central_origin).  No
    other credential stands in: HEVOLVE_LLM_API_KEY is the person's own key
    for their LLM provider (desktop/ai_key_vault.py), which central cannot
    take; a phone's device token only this desktop proves (central answers
    it 401, measured 2026-11-23 on the Cafe agent 344), so it never leaves
    the node.  A phone's turn goes instead as the phone's account, on that
    account's credits, with the login this desktop holds for it
    (sync_engine.central_login_for; owner rule: a central agent runs on
    central, as the account), else it is a miss.  A caller with no
    Authorization gets no stored login: desktop /chat is reachable on the
    LAN (#52), and a body's user_id is not who the caller is.  Waits on
    #306: verify_device_jwt must hold a phone's token to the account it was
    paired as.  ``authorization`` is the header to send, None with ``miss``
    the reason when the turn cannot go.  The cheap misses come before
    HARTOS's rules are imported, so a turn that needs no bearer never
    depends on them (app.py --validate holds a bundle to having them).  The
    reason names what about the endpoint is not a central's (HARTOS's
    sync_engine.central_origin_mismatch: its host, scheme, port, userinfo
    or characters) and its address as written, without userinfo, never a
    bearer: a tab in it shows as \\t, not as the host urlsplit would clean
    it to.

    Design limit, named: an endpoint on a regional host is a miss today.
    Only a central takes these logins; a regional relay of cloud turns does
    not exist yet.
    """
    endpoint = ((agent_config or {}).get('cloud_endpoint')
                or CLOUD_API_CONFIG['chat_endpoint'])
    authorization = request.headers.get('Authorization')
    phone = is_admitted_device()
    if not online:
        return endpoint, None, 'no internet'
    if not phone and not authorization:
        return endpoint, None, 'not signed in'
    from integrations.social.sync_engine import (
        central_login_for,
        central_origin_mismatch,
    )
    mismatch = central_origin_mismatch(endpoint)
    if mismatch:
        # The authority as written (no urlsplit cleaning), userinfo cut off.
        address = endpoint.split('://', 1)[-1]
        for cut in '/?#':
            address = address.split(cut, 1)[0]
        address = address.rsplit('@', 1)[-1]
        return (endpoint, None,
                f'endpoint is not a known central: its {mismatch} '
                f'({f"address {address!r}" if address else "no address"})')
    if phone:
        account = admitted_device_user()
        login = central_login_for(account, endpoint) if account else ''
        if not login:
            return endpoint, None, 'not signed in on this desktop'
        authorization = f'Bearer {login}'
    return endpoint, authorization, ''


def _pull_central_agent_here(prompt_id, body_user_id):
    """Pull a central agent's recipe to this node so its turn runs here, on
    the free local model; True when ``<prompt_id>.json`` landed.

    Owner rule 11-23: anything in central syncs to local and works locally
    if possible; central costs credits.  Measured 11-23: the tablet's Cafe
    (344) and Luna (345) turns were labelled cloud because no file was
    here, so HARTOS's own pull-on-demand never ran, and local_assistant
    answered after central's 401.

    The pull is HARTOS's own pair (core.recipe_sync.pull_recipe with
    sync_engine.recipe_sync_route, as its /chat pull-on-demand), as the
    caller's account: a phone's token account (#306 holds it to the account
    it was paired as), else the body's user_id under the page's own
    Authorization.  A caller with no Authorization pulls nothing (desktop
    /chat is reachable on the LAN, #52), nor does one offline or one whose
    account this desktop holds no login for: recipe_sync_route sends the
    login only to a central, for a cloud id.  A pull the parent refused
    (404/403/410) is not asked again for ten minutes (pull_recipe), so a
    real-time conversation does not pay that round trip every turn.
    """
    if is_admitted_device():
        account = admitted_device_user()
    elif request.headers.get('Authorization'):
        account = body_user_id
    else:
        return False
    if not account or not check_internet_connection():
        return False
    from core.platform_paths import get_recipe_prompts_dir
    from core.recipe_sync import pull_recipe
    from integrations.social.sync_engine import recipe_sync_route
    parent, login = recipe_sync_route(account)
    if not (parent and login):
        return False
    prompts_dir = get_recipe_prompts_dir()
    return (pull_recipe(prompts_dir, prompt_id, str(account),
                        central_url=parent, bearer=login)
            and os.path.isfile(os.path.join(prompts_dir, f'{prompt_id}.json')))


_internet_cache = {'online': False, 'checked_at': 0}
# Concurrency primitives for check_internet_connection.
#   _internet_check_lock guards _internet_cache writes + _internet_check_in_flight
#     transitions.  RLock (not Lock) so any future re-entrant call path
#     (request hook → connectivity check → request hook) cannot self-
#     deadlock.  HTTP is done OUTSIDE the lock so the lock itself never
#     holds longer than a dict read/write.
#   _internet_check_in_flight: single-element list (mutable container)
#     marking "a probe is currently running, do not start another".
#   _internet_check_event: signals waiters when the in-flight probe
#     completes.  Cleared by the leader before it starts; set in the
#     leader's `finally` so a crashed leader still releases waiters.
_internet_check_lock = threading.RLock()
_internet_check_in_flight = [False]
_internet_check_event = threading.Event()
# Event starts unset; leader.clear() is idempotent.  Pre-set so the very
# first wait — if a race somehow has a waiter arrive before any leader —
# returns immediately with the (stale, never-checked) default cache
# rather than blocking 5s.
_internet_check_event.set()

_INTERNET_CHECK_TTL_S = 30.0           # cache lifetime
_INTERNET_CHECK_HTTP_TIMEOUT_S = 2.0   # requests.head timeout
# Waiters time out generously longer than the HTTP timeout so they don't
# bail before the leader does — but capped so a crashed/hung leader
# doesn't block forever.  After this timeout, waiters return whatever
# is in the cache (possibly stale, but not a deadlock).
_INTERNET_CHECK_WAIT_TIMEOUT_S = _INTERNET_CHECK_HTTP_TIMEOUT_S + 3.0


def check_internet_connection():
    """Check if internet is available.

    30s TTL cache + in-flight dedup so concurrent callers during the
    cache-stale window share ONE HTTP probe instead of each firing
    their own SSL handshake.  Live evidence 2026-05-15 py-spy on Nunba
    PID 36108: 5 worker threads (nunba_4 / _14 / _19 / _22 / _N) all
    simultaneously in `ssl_wrap_socket` from this function — the
    pre-existing TTL had a thundering-herd race (cache check at
    line 2167 + cache write at line 2174 are NOT atomic, so every
    expired-cache moment let all concurrent callers fire fresh
    HTTP).  This wrapper closes that gap WITHOUT changing the public
    return contract (still returns bool; still swallows all
    requests-side exceptions as False; cache freshness identical).
    """
    import time
    now = time.monotonic()

    # ── Fast path: cache fresh, no lock needed.
    # Reading two dict keys is GIL-atomic in CPython, and a stale read
    # here is benign because we'll re-check inside the lock below.
    if now - _internet_cache['checked_at'] < _INTERNET_CHECK_TTL_S:
        return _internet_cache['online']

    # ── Slow path: cache stale.  Decide if WE are the leader or a waiter.
    with _internet_check_lock:
        # Re-check inside the lock — another thread may have completed
        # a probe between our fast-path read and our lock acquisition.
        now = time.monotonic()
        if now - _internet_cache['checked_at'] < _INTERNET_CHECK_TTL_S:
            return _internet_cache['online']

        if _internet_check_in_flight[0]:
            # Another thread is mid-probe; we'll wait on its event.
            # IMPORTANT: capture the event reference inside the lock,
            # but release the lock BEFORE waiting (otherwise the leader
            # can't take the lock to mark itself done → deadlock).
            should_probe = False
        else:
            # We're the leader.  Mark in-flight and clear the event
            # so any new waiters block until we set it again.
            _internet_check_in_flight[0] = True
            _internet_check_event.clear()
            should_probe = True

    if should_probe:
        # HTTP probe outside the lock — long-running calls must never
        # be held in the critical section.  Default to offline so a
        # raise from `requests.head` (timeout, DNS, TLS) cleanly
        # propagates the "offline" cache write via the finally block.
        online = False
        try:
            requests.head('https://hevolve.hertzai.com',
                          timeout=_INTERNET_CHECK_HTTP_TIMEOUT_S)
            online = True
        except Exception:
            online = False
        finally:
            # Always: write result, clear in-flight, wake waiters.
            # Order matters — set the cache before clearing in_flight
            # so a waiter that wakes immediately reads the fresh value
            # (not the previous one).
            with _internet_check_lock:
                _internet_cache['online'] = online
                _internet_cache['checked_at'] = time.monotonic()
                _internet_check_in_flight[0] = False
                _internet_check_event.set()
        return online

    # ── Waiter path: block until the leader's `finally` sets the event.
    # On timeout (leader crashed before finally — should be impossible
    # given the try/finally, but defensive), fall through and return
    # whatever is currently in the cache.  Stale-but-not-deadlocked is
    # strictly better than a forever wait.
    _internet_check_event.wait(timeout=_INTERNET_CHECK_WAIT_TIMEOUT_S)
    return _internet_cache['online']


def _is_same_agent(a, b):
    """True when two /prompts rows are the same agent.

    Rows come from three sources with different key sets: LOCAL_AGENTS and
    CLOUD_AGENTS carry ``id``; HARTOS rows carry ``prompt_id`` and often an
    empty ``name``.  A key counts only when BOTH rows have a non-empty value
    for it, so an absent key is never evidence of sameness.  Comparing the
    raw ``.get()`` values made every HARTOS row after the first a "duplicate"
    on None == None and the user saw one HARTOS agent.

    When BOTH rows carry a prompt_id, it is the identity and nothing else is
    consulted: two HARTOS agents with the same name are still two agents with
    two recipes (review of 3bfe4c18, measured: 26 owner rows listed 20; 'IPL
    Score Tracker', 'Spider-Man', 'Superman' and others vanished).  id and
    name only decide for a row without a prompt_id (LOCAL_AGENTS /
    CLOUD_AGENTS), which keeps a HARTOS row from shadowing a local agent.
    """
    pa, pb = a.get('prompt_id'), b.get('prompt_id')
    if pa not in (None, '') and pb not in (None, ''):
        return str(pa) == str(pb)
    for key in ('id', 'name'):
        va, vb = a.get(key), b.get(key)
        if va in (None, '') or vb in (None, ''):
            continue
        if str(va) == str(vb):
            return True
    return False


def get_prompts_route():
    """
    GET /prompts - Get all agents (local first, then HARTOS, then cloud)

    Query params:
        - user_id (optional)
        - type: 'all' | 'local' | 'cloud' (default: 'all')

    Nunba is local-first: LOCAL_AGENTS always appear first so the default
    agent is always a local one (Hevolve). HARTOS and cloud agents are
    appended after.
    """
    user_id = request.args.get('user_id')
    agent_type = request.args.get('type', 'all')

    # Check internet status
    is_online = check_internet_connection()

    agents = []
    hartos_available = False

    # ── 1. LOCAL_AGENTS always first (local-first app) ──
    if agent_type in ['all', 'local']:
        for agent in LOCAL_AGENTS:
            agent_copy = agent.copy()
            agent_copy['available'] = True
            agent_copy['origin'] = ORIGIN_LOCAL
            agents.append(agent_copy)

    # ── 2. HARTOS backend agents (user-created agents, custom prompts) ──
    if HEVOLVE_PROMPTS_AVAILABLE:
        try:
            result = get_prompts(user_id)
            if result and not result.get('error'):
                hartos_agents = result.get('prompts', [])
                if hartos_agents:
                    hartos_available = True
                    for agent in hartos_agents:
                        # Skip duplicates already in LOCAL_AGENTS
                        if any(_is_same_agent(a, agent) for a in agents):
                            continue
                        agent['available'] = True
                        if not agent.get('type'):
                            agent['type'] = 'local'
                        # Where the agent lives, from the row's own source:
                        # HARTOS merges central's list into this one and
                        # marks central's rows 'cloud' (owner 12-02:
                        # "central agents are not shown in nunba desktop";
                        # every row wore the local badge).  Any other row
                        # was made on THIS machine.  `type` cannot carry
                        # this: it is forced to 'local' above, the chat turn
                        # reads it, and it feeds local_count/cloud_count.
                        agent['origin'] = (ORIGIN_HIVE if agent.get('source') == 'cloud'
                                           else ORIGIN_LOCAL)
                        agents.append(agent)
                    logger.debug(f'Fetched {len(hartos_agents)} agents from HARTOS')
        except Exception as e:
            logger.warning(f'HARTOS agent fetch failed: {e}')

    # ── 3. Cloud agents last (only when online; usable when its turn goes) ──
    # Available exactly when the CLOUD AGENT forward would send its turn
    # (_cloud_turn_can_reach_central, the one rule): guests can see but
    # not use.
    if agent_type in ['all', 'cloud'] and is_online:
        for agent in CLOUD_AGENTS:
            if not any(_is_same_agent(a, agent) for a in agents):
                agent_copy = agent.copy()
                agent_copy['available'] = bool(
                    _cloud_turn_can_reach_central(agent, is_online)[1])
                agent_copy['origin'] = ORIGIN_HIVE
                agents.append(agent_copy)

    return jsonify({
        'prompts': agents,
        'success': True,
        'is_online': is_online,
        'hartos_available': hartos_available,
        'local_count': len([a for a in agents if a.get('type') == 'local']),
        'cloud_count': len([a for a in agents if a.get('type') == 'cloud'])
    })


def chat_route():
    """
    POST /chat - Send a chat message
    Request JSON: {
        text: string,
        user_id: string,
        agent_id: string,        # Agent ID (local_* or cloud_*)
        agent_type: string,      # 'local' or 'cloud'
        conversation_id: string,
        video_req: boolean
    }

    Routes to local LLM or cloud based on agent_type.
    """
    return _chat_turn(request.get_json() or {})


#: The turns running now, by (user_id, request_id), each with the outcome its
#: run ends with, the ONE copy of it that waits for that outcome, and whether
#: a later copy was answered at once (_chat_turn).
_RUNNING_TURNS = {}
_RUNNING_TURNS_LOCK = threading.Lock()
#: Turns that have answered, by (user_id, request_id): their reply, for a copy
#: the page sends after the run ended, and until when it is kept.
_FINISHED_TURNS = {}
#: How long a finished reply answers a late copy of its request: the chat
#: page's give-up on a silent chat (landing-page socialApi.js
#: CHAT_DEADLINE_MS, 180 s), after which its retry loop sends the same id.
_PAGE_GIVE_UP_S = 180.0


def _chat_turn(data):
    """One chat turn, run once however many times its id arrives.

    A client names its turn with a request_id (_turn_request_id) and may send
    the turn again while it is still running: the desktop chat page gives up
    on a /chat it has heard nothing from for 180 s, and its retry loop sends
    the same id again.  Measured 2026-10-31 10:30-11:09 (agent 54): two turns
    arrived ten times between them, each arrival started another run on the
    same session and re-dispatched the current recipe action, and the receipt
    search, which looks after the newest dispatch, lost the tool results that
    had already run -- 9 GAVE_UPs, all on the two repeated ids (2 more that
    week, on another agent, came from ids that arrived once).  So an arrival
    whose (user_id, request_id) is still running waits for that run and
    answers with its reply.  Only an id the client named is waited on
    (_turn_request_id records which it was): custom_gpt and teachme2 settle
    the id before they hand the turn here, and an id minted from the clock
    is the same for two different turns sent within one tick.  A turn with
    another id, with no id, or with an id the node does not take from a
    client runs as before.  The turn itself is _run_chat_turn.

    At most ONE copy of a running turn waits for it; every later copy is
    answered at once with nothing said (_a_copy_answered_at_once; owner
    2026-12-15: no canned line), and the run's reply then also
    goes to the person as the agent's message (core.peer_link.crossbar_
    publish.publish_agent_message), since by then the page has given up on
    every earlier copy.  Measured 2026-11-26 12:14-12:17 IST: :5000 stopped
    answering every route, health included, with 118 CLOSE_WAIT sockets,
    each a copy waiting here after the page had gone.  And a copy that comes
    after its run answered (the page's give-up window, _PAGE_GIVE_UP_S) gets
    that reply at once instead of a second run: 12:12-12:17 msa3sk, v07kbv,
    v70pq8, zt1897 and gs4kgc were re-sent after their runs ended and ran
    again, and an open-mic final the agent had judged not for it was judged
    again and answered.
    """
    request_id = _turn_request_id(data, str(int(time.time())))
    data = {**data, 'request_id': request_id}
    if not (has_request_context() and g.get('turn_id_from_client')):
        return _run_chat_turn(data)
    key = (str(data.get('user_id', 'guest')), request_id)
    now = time.monotonic()
    with _RUNNING_TURNS_LOCK:
        for old in [k for k, f in _FINISHED_TURNS.items() if f['until'] <= now]:
            del _FINISHED_TURNS[old]
        finished = _FINISHED_TURNS.get(key)
        running = _RUNNING_TURNS.get(key)
        mine = running is None and finished is None
        waits = False
        if mine:
            running = _RUNNING_TURNS[key] = {'done': threading.Event(), 'waiting': 0,
                                             'answered_early': False}
        elif running is not None:
            waits = running['waiting'] < 1
            if waits:
                running['waiting'] += 1
            else:
                running['answered_early'] = True
    if finished is not None:
        logger.info("[CHAT] turn received again after it answered: user_id=%s "
                    "request_id=%s; this arrival gets that reply", *key)
        return _reply_copy(finished['result'])
    if not mine and not waits:
        logger.info("[CHAT] turn received again while it runs and a copy already "
                    "waits: user_id=%s request_id=%s; answered at once, the run's "
                    "reply goes as the agent's message", *key)
        return _a_copy_answered_at_once(request_id)
    if not mine:
        logger.info("[CHAT] turn received again while it runs: user_id=%s "
                    "request_id=%s; this arrival waits for that run's reply",
                    *key)
        running['done'].wait()
        if 'error' in running:
            # An error of this request's own: raising the run's object again
            # would splice the run's request stack into this traceback.
            raise RuntimeError(
                f"the run of request_id {key[1]} this arrival waited for "
                f"failed") from running['error']
        return _reply_copy(running['result'])
    try:
        running['result'] = _run_chat_turn(data)
        return running['result']
    except BaseException as exc:
        running['error'] = exc
        raise
    finally:
        with _RUNNING_TURNS_LOCK:
            _RUNNING_TURNS.pop(key, None)
            if 'result' in running:
                _FINISHED_TURNS[key] = {'result': running['result'],
                                        'until': time.monotonic() + _PAGE_GIVE_UP_S}
            early = running['answered_early']
        running['done'].set()
        if early and 'result' in running:
            _publish_the_runs_reply(running['result'], data, request_id)


def _a_copy_answered_at_once(request_id):
    """The answer of a copy of a running turn that does not wait for it (the
    one copy that may wait already does): nothing said, marked `kept`, the
    shape HARTOS answers a message it kept with (_admit_chat_turn) and this
    route passes on.  A success with no words, so the page shows and says
    nothing and stops sending the turn again; the run's reply reaches the
    person as the agent's message (_publish_the_runs_reply).

    Owner 2026-12-15: the app speaks no canned line here.  Until then this
    answered "This conversation is still answering an earlier message. I
    have this message too and will answer it along with that one, or right
    after it", shown and spoken on the live build."""
    return _kept_reply(request_id, 'the same turn is still running; its reply '
                                   "comes as the agent's message")


def _kept_reply(request_id, reason, **fields):
    """This route's answer to a message that is kept for a turn still
    running: no words under either reply key, marked `kept`, a success.  The
    one place the shape is written (review rv_a14d F7), for HARTOS's kept
    reply passed on (``reason`` is HARTOS's, ``fields`` names the agent) and
    for a copy of a running turn (_a_copy_answered_at_once).  The pages, the
    embed and the phone paths read `kept` and show and say nothing."""
    return jsonify({'text': '', 'response': '', 'kept': True, 'reason': reason,
                    'request_id': request_id, 'agent_type': 'local',
                    'source': 'langchain_local', 'success': True, **fields})


def _publish_the_runs_reply(result, data, request_id):
    """A run's reply, as the agent's message to the person: once a copy of
    its turn was answered at once, no copy is left that the page waits on.
    Never raises."""
    try:
        response, _status = _reply_and_status(result)
        body = response.get_json(silent=True) if isinstance(response, Response) else None
        text = (body or {}).get('text') or (body or {}).get('response')
        if not isinstance(text, str) or not text.strip():
            return
        from core.peer_link.crossbar_publish import publish_agent_message
        if not publish_agent_message(text=text, user_id=str(data.get('user_id', 'guest')),
                                     request_id=request_id,
                                     prompt_id=data.get('prompt_id') or data.get('agent_id')):
            logger.warning("[CHAT] the reply of request_id %s could not be published",
                           request_id)
    except Exception:
        logger.warning("[CHAT] the reply of request_id %s was not published", request_id,
                       exc_info=True)


def _reply_and_status(result):
    """(response, status) of what a turn returns: a Flask response, or
    (response, status); status is None when the turn named none."""
    return result if isinstance(result, tuple) else (result, None)


def _reply_copy(result):
    """A run's reply for another request: its own response object, so each
    request's after-request hooks write their own headers, never the run's."""
    response, status = _reply_and_status(result)
    if not isinstance(response, Response):
        return result
    return Response(response.get_data(), mimetype=response.mimetype,
                    status=status or response.status_code)


def _run_chat_turn(data):
    """One chat turn, whichever path it arrived on.

    The body of POST /chat, taking the request dict so /custom_gpt,
    /chat/custom_gpt and /chat/teachme2 run the SAME turn (agent
    resolution, the Tier-1/Tier-2 ladder, server TTS) after mapping their
    payloads, instead of a second chat implementation.  Returns what /chat
    returns: a Flask response, or (response, status).
    """
    text = data.get('text', '')
    user_id = data.get('user_id', 'guest')
    agent_id = data.get('agent_id', 'local_assistant')
    agent_type = data.get('agent_type', 'local')  # Default to local
    teacher_avatar_id = data.get('teacher_avatar_id')
    # The device the turn came from: HARTOS records it on the mirrored turn
    # (chat.new / chat-sync), so each device tells its own turns apart.
    device_id = data.get('device_id')
    # The turn's file references (refs into this desktop's user file store)
    # and the agent-creation hint.  They go to HARTOS /chat only, bounded by
    # HARTOS's contracts in the adapter (turn_attachments, turn_goal_tags);
    # HARTOS's chat() binds the refs to the turn (core.chat_attachments) and
    # reads the hint for that turn alone (marketing_tools
    # .user_assignable_goal_tags; nothing is held between turns, amendment
    # A19).  The cloud leg never has them.
    attachments = data.get('attachments')
    goal_tags = data.get('goal_tags')
    # The create form's public/private choice, named on each creation turn
    # like the hint above; HARTOS keeps it on the agent's record.
    is_public = data.get('is_public')
    conversation_id = data.get('conversation_id')
    video_req = data.get('video_req', False)
    # The body's id names the turn only when a client may name one (the rule
    # custom_gpt and teachme2 apply; their turns arrive here already settled).
    # A /chat body with no id runs under a new seconds id, the shape this
    # route has always minted (core.chat_client.mint_request_id mirrors it).
    request_id = _turn_request_id(data, str(int(time.time())))
    # The turn's arrival, on record before any branch can return.  Until this
    # line existed a request that never reached here and one that returned
    # before its first log line read the same in every log (2026-10-02: a
    # message typed in the first minutes after boot left no trace at all).
    # Shape only -- never the text.
    logger.info(
        "[CHAT] turn received: user_id=%s agent_id=%s agent_type=%s "
        "text_len=%d media_mode=%s request_id=%s",
        user_id, agent_id, agent_type, len(text or ''),
        data.get('media_mode'), request_id)
    prompt_id = data.get('prompt_id')
    create_agent = data.get('create_agent', False)
    autonomous_creation = data.get('autonomous_creation', False) or data.get('autonomous', False)
    agentic_execute = data.get('agentic_execute', False)
    agentic_plan = data.get('agentic_plan', None)
    # Per-request draft override: custom_gpt and teachme2 turn it off,
    # because their screens show only the synchronous reply.  None keeps
    # HARTOS's default.
    draft_first = data.get('draft_first')
    # Tier ladder preference from the Demopage toggle (localStorage key
    # `intelligence_preference`).  Accepts the existing 3-value enum:
    #   'local_only' — always local models, never the hive
    #   'auto'       — draft-first classifier decides per turn (default)
    #   'hive_preferred' — when draft delegates='hive', HARTOS may
    #                      consult MoE HiveMind fusion instead of a
    #                      single cloud expert.
    # Default 'auto' preserves today's behavior for any caller that
    # omits the field.
    intelligence_preference = data.get('intelligence_preference')
    if intelligence_preference not in ('local_only', 'auto', 'hive_preferred'):
        intelligence_preference = None
    # open_mic: the page's always-on mic heard this, nobody clicked it.  It is
    # a turn of the person's session like a typed message (owner 2026-11-30 /
    # 12-01: no "is this for me?" judge).  Forwarded to HARTOS, which never
    # answers an open-mic final "send the same message again".
    open_mic = data.get('open_mic') is True
    # Honor the body, then fall back to the canonical persisted reader — the
    # same shape as preferred_lang below.  The bare 'auto' default overrode a
    # stored 'local_only' choice on every turn, which is the same defect the
    # bare 'en' default had for language.
    #
    # The SPA's localStorage IS persistence in bundled mode — the point is that
    # it is WEBVIEW-side, so the Python boot relay gate
    # (LlamaConfig.joins_hive_relay) cannot read it.  The backend therefore
    # needs its own copy of a user-changeable setting, and that value already
    # arrives on THIS wire every turn, so persisting it here is why no new
    # route or frontend call is needed.  Written only when it changes, and a
    # settings write must never block a chat.  Caveat: a toggle made and never
    # followed by a chat syncs on the next turn, not instantly.
    # Reads the process-local cache, NOT a fresh LlamaConfig: constructing one
    # costs a mkdir + a LlamaInstaller + a JSON read, and this runs on every
    # turn. A LlamaConfig is built only when the choice actually changed and
    # must be written.
    try:
        from llama.llama_config import LlamaConfig
        _stored = LlamaConfig.cached_intelligence_preference()
        if intelligence_preference:
            if _stored != intelligence_preference:
                LlamaConfig().set_intelligence_preference(intelligence_preference)
        else:
            intelligence_preference = _stored
    except Exception:
        intelligence_preference = intelligence_preference or 'auto'
    # preferred_lang: honor the body, then fall back to the canonical
    # persisted reader (hart_language.json via core.user_lang).
    # Bare default 'en' forced English TTS + bypassed the draft-skip
    # gate for Tamil users whose frontend omits the field.
    _req_lang = data.get('preferred_lang') or data.get('language')
    if _req_lang:
        preferred_lang = _req_lang.strip()
    else:
        try:
            from core.user_lang import get_preferred_lang
            preferred_lang = get_preferred_lang() or 'en'
        except Exception:
            preferred_lang = 'en'

    if not text.strip():
        return jsonify({'error': 'Text is required'}), 400

    # Attachment context is shared by the current and legacy chat paths.
    # The upload already inferred it; only its cached text/reference enters
    # chat history. A later image tool call can reopen the saved file.
    image_url = data.get('image_url')
    if image_url:
        try:
            from routes.upload_routes import image_chat_context
            text = image_chat_context(text, image_url)
        except (ValueError, FileNotFoundError) as e:
            return jsonify({'error': str(e), 'success': False}), 400

    # Async TTS: after ANY successful response, synthesize audio in background
    # and push via WAMP/SSE.
    # Unified flag: media_mode ('audio'|'video'|'text') — same across all platforms.
    # Backwards compat: video_req=true maps to 'video', default='audio' for bundled.
    media_mode = data.get('media_mode')
    if not media_mode:
        if video_req:
            media_mode = 'video'
        elif bool(os.environ.get('NUNBA_BUNDLED') or getattr(sys, 'frozen', False)):
            media_mode = 'audio'  # Nunba desktop default
        else:
            media_mode = 'text'   # Cloud/web default
    audio_mode = media_mode in ('audio', 'video')

    # ── Synchronous inline camera-frame caption ──
    # When the person's camera is live, read the per-user frame store's latest JPEG and prepend a
    # "live observation" line to the user's prompt before the LLM call.  Closes the first-turn race
    # where VisionService's async `_description_loop` hasn't run yet and the LLM otherwise answers
    # "I can't see anything."  Failure non-fatal: falls through to the plain LLM call.
    #
    # The camera is the person's input in ANY mode (owner 2026-11-27, asked whether voice-mode turns
    # with the camera on should also auto-describe it: "yes when the camera is on all the existing
    # vision services and features shd work"; "media mode is primaryly for output and not input").
    # media_mode chooses only how the agent answers, and the wording of the prepend.
    #
    # A live camera is one with a frame younger than the store's age limit (FrameStore frame_ttl,
    # 10 s); the store holds none while the camera is cut or refused (core.ai_sensing, which stores
    # a No, never a Yes).  Frames reach the store from the page's WebSocket, Nunba's
    # /api/vision/frame (the macOS page; a phone through the device link) and the ROS bridge.  No
    # live camera: no caption and no wait.  The one wait (up to 1.5 s, 10 x 150 ms) is a VIDEO turn
    # with no frame yet from a person who said yes to the camera (the granted consent row) and has
    # not cut it: a stream starting (a page that opened straight into video; consent just given).
    if not image_url:
        try:
            _svc = _get_vision_service()
            _store = getattr(_svc, 'store', None) if _svc is not None else None
            _frame_bytes = _store.get_frame(str(user_id)) if _store is not None else None
            from integrations.social.consent_service import known_agent_id
            # The one agent-id normaliser every consent ask files under (rv_page DRY nit): the
            # consent read below and the camera ask (#251) name the same agent.
            _consent_agent = known_agent_id(prompt_id) or known_agent_id(
                agent_id if agent_id != 'local_assistant' else None)
            if not _frame_bytes and _store is not None and media_mode == 'video':
                # A stream can be starting only for a person who said YES to the camera: the granted
                # 'camera_capture' row the page's useCameraConsent reads (ConsentService), and not
                # cut since (core.ai_sensing).  ai_sensing alone is not that: it stores only a No, so
                # a person who never answered reads allowed and every camera-off video turn waited
                # 1.5 s (review rv_page).
                # This turn's agent is passed, so a grant for this agent counts as well as a
                # blanket one (check_consent: exact, the agent's '*', then the blanket unless the
                # person said no to this agent since), as the page's own camera state does.  The
                # grant is filed under the same id the page sends as /chat's user_id (live 27 Nov:
                # user 10202's blanket 'camera_capture' row).  A pure read: commit=False.
                try:
                    from integrations.social.consent_service import ConsentService
                    from integrations.social.models import db_session
                    with db_session(commit=False) as _db:
                        _starting = bool(ConsentService.check_consent(
                            _db, str(user_id), 'camera_capture', agent_id=_consent_agent))
                    if _starting:
                        from core.ai_sensing import allowed as _sense_allowed
                        _starting = bool(_sense_allowed('camera'))
                except Exception as _consent_err:
                    # No wait then, as before; said, so a consent store that
                    # cannot be read is seen (plan_1202 B5, F-D6-7).
                    logger.warning(f"video turn: camera consent unreadable, not waiting "
                                   f"for a first frame: {_consent_err!r}")
                    _starting = False
                for _ in range(10 if _starting else 0):
                    time.sleep(0.15)
                    _frame_bytes = _store.get_frame(str(user_id))
                    if _frame_bytes:
                        break
            if _frame_bytes:
                import tempfile
                with tempfile.NamedTemporaryFile(suffix='.jpg',
                                                  delete=False) as _tf:
                    _tf.write(_frame_bytes)
                    _tmp_path = _tf.name
                try:
                    from routes.upload_routes import _describe_image_via_llm
                    _t0 = time.monotonic()
                    _desc = _describe_image_via_llm(
                        _tmp_path,
                        "You are a video-call companion watching the "
                        "user's camera. Describe what is visible right now "
                        "in 1-2 sentences (person, action, objects, "
                        "surroundings). Be concise and factual."
                    )
                    _elapsed_ms = int((time.monotonic() - _t0) * 1000)
                    if _desc:
                        # Strong framing: explicitly tell the LLM it HAS
                        # vision right now and must answer from what it
                        # sees.  Plain "[Live camera view — X]" was
                        # unreliable — small models (and HARTOS's 0.8B
                        # draft classifier) still fell back to their
                        # "I'm an AI, I can't see" pattern on ~30% of
                        # turns.  Imperative instruction + labelled
                        # OBSERVATION / USER QUESTION separator overrides
                        # that baseline.
                        # A video turn is a video call; a voice or text turn is the same camera
                        # but no call (review rv_page /chat: the call wording assumed one).
                        text = (
                            ("You are on a live video call with the user. "
                             if media_mode == 'video' else "The user's camera is on. ") +
                            "You CAN see them through the camera right now. "
                            "Use the visual observation below to answer "
                            "their question. Do not say you cannot see.\n"
                            f"OBSERVATION (live camera, just now): {_desc}\n"
                            f"USER QUESTION: {text}"
                        )
                        logger.info(
                            "Video mode: inline camera describe "
                            f"({len(_frame_bytes)}B → {len(_desc)} chars, "
                            f"{_elapsed_ms} ms)"
                        )
                    else:
                        logger.info(
                            "Video mode: describe returned empty "
                            f"({len(_frame_bytes)}B, {_elapsed_ms} ms)"
                        )
                finally:
                    try:
                        os.unlink(_tmp_path)
                    except Exception:
                        pass
            else:
                # Every turn with the camera off lands here: not worth an INFO line each.
                logger.debug(f"camera caption: no live frame for user {user_id}")
                # #251 (owner 10 Dec, tablet: "the camera stream is active I asked do you see me"): the
                # person's phone streams its camera here, and every frame is refused by the owner's No
                # for the camera feed (core.ai_sensing withheld, not the eye button's cut).  The one
                # camera ask (HARTOS consent_service.ask_owner; owner 12-08: one card per request that
                # needs the camera, even after an earlier No) is raised here, by the turn, which names
                # its agent: a frame names none, and with none the owner's blanket No stands and
                # nobody is asked.  Keyed to this turn's id: request_id_context binds it for the call
                # (camera_task_id reads it first) and restores the binding after.
                from core import ai_sensing
                if (_store is not None and ai_sensing.is_withheld('camera')
                        and not ai_sensing.is_disabled('camera')
                        and _store.phone_camera_live(str(user_id))):
                    from core.llm_outbound_logger import request_id_context
                    from integrations.social.consent_service import ask_owner
                    with request_id_context(request_id):
                        _asked = ask_owner('camera_capture',
                                           f'Camera access needed: {text}'.strip()[:300],
                                           _consent_agent, turn_user=user_id)
                    logger.info("camera: phone camera refused by the feed's No; ask for agent %s: %s "
                                "(request_id=%s)", _consent_agent, _asked, request_id)
                    from integrations.social.consent_service import OWNER_ASKED
                    if _asked == OWNER_ASKED:
                        # Not blind: the model gets the camera tool's own words for a sent ask
                        # (hartos.helper.camera_owner_asked), as the caption above reaches it.
                        from hartos.helper import camera_owner_asked
                        _told = camera_owner_asked()
                        text = f"{_told.problem[:1].upper()}{_told.problem[1:]}. {_told.fix}.\nUSER QUESTION: {text}"
        except Exception as _ve:
            logger.warning(f"Video-mode inline describe skipped: {_ve}")

    # TTS: fire at THIS layer (Nunba) so it works on ALL tiers — not just Tier-1.
    # When HARTOS Tier-1 is active, it ALSO fires TTS internally via _chat_reply.
    # To avoid duplicate audio, we check if HARTOS handled the request (Tier-1).
    # If Tier-2/3 produced the text, we synthesize here.

    # ── Agent identity resolution (server-derived; client agent_type is ignored) ──
    #
    # Client payload semantics:
    #   * `prompt_id` is the canonical agent identifier.
    #     - 0 / null  → default Hevolve / draft-first
    #     - > 0       → user-created agent (PROMPTS_DIR/{prompt_id}.json)
    #     - < 0       → reserved for future built-in registry (not used today)
    #   * `agent_id` (legacy string registry key like 'local_assistant',
    #     'cloud_radha', etc.) is still accepted for back-compat but only
    #     consulted when prompt_id can't resolve.  Any client-minted synthetic
    #     string ('orphan_49', 'ghost_*', etc.) silently falls back to default
    #     instead of returning 400 — the user keeps chatting under Hevolve.
    #   * `agent_type` from the request is NEVER read.  The server derives type
    #     from the resolved agent (registry config or 'local' for user agents).
    #     This eliminates the 'Unknown agent type: orphan' bug class —
    #     denormalized data on the wire was the root cause.
    #
    # Migration plan in `memory/project_agent_id_int_collapse.md`:
    #   Phase 1 (this commit): server tolerant; frontend unchanged.
    #   Phase 2: frontend stops sending agent_id and agent_type.
    #   Phase 3: server rejects requests that send those fields.
    all_agents = LOCAL_AGENTS + CLOUD_AGENTS
    _default_agent = next(
        (a for a in LOCAL_AGENTS if a.get('id') == 'local_assistant'),
        LOCAL_AGENTS[0] if LOCAL_AGENTS else {'id': 'local_assistant', 'type': 'local'},
    )

    def _coerce_int(v):
        if isinstance(v, int):
            return v
        if isinstance(v, str) and v.lstrip('-').isdigit():
            try:
                return int(v)
            except ValueError:
                return None
        return None

    def _hint_keeps_agent_here(_pid_int, _hint):
        """Does the turn's creation hint (the body's goal_tags) keep agent
        ``_pid_int`` on this node?  ``(keeps, tags)``: the answer, and the
        user-assignable tags of the hint for the log.

        HARTOS's one local-only rule decides
        (integrations.agent_engine.marketing_tools.agent_is_local_only, asked
        with the id and the hint: the agent has no record in this node's
        prompts dir, and a record HARTOS's own dir may hold counts as the
        rule says), and HARTOS's own filter (user_assignable_goal_tags)
        names what is logged, so the client's raw list never reaches the
        log.  (False, []) for no hint, and (False, []) said in the log when
        HARTOS's rule cannot be loaded or raises: the turn then goes where
        it went before this rule, to the cloud."""
        if not _hint:
            return False, []
        try:
            from integrations.agent_engine.marketing_tools import agent_is_local_only, user_assignable_goal_tags
            keeps = bool(agent_is_local_only(str(_pid_int), _hint))
            return keeps, (user_assignable_goal_tags(_hint) if keeps else [])
        except Exception as exc:
            logger.warning(
                'chat: HARTOS local-only rule unavailable for prompt_id=%s '
                '(%s: %s): the creation hint cannot keep the turn here',
                _pid_int, type(exc).__name__, exc)
            return False, []

    def _resolve_agent(_prompt_id, _agent_id_legacy, _creating, _hint=None):
        """Return (agent_config, resolved_agent_id, resolved_type, resolved_prompt_id).

        Resolution order:
          1. prompt_id > 0 with prompt file -> user agent (type='local').
          2. agent_id_legacy in registry (LOCAL_AGENTS/CLOUD_AGENTS) -> built-in.
          3. agent_id_legacy as digit with prompt file -> user agent.
          4. Caller sent a real prompt_id but no recipe is on disk:
             - the turn is creating an agent (``_creating``: create_agent
               or autonomous_creation) -> PRESERVE prompt_id + signal
               create-mode, so HARTOS creates the agent under the id the
               page minted for it;
             - the turn's creation hint keeps the agent on this node
               (``_hint``, the body's goal_tags, judged by HARTOS's one
               local-only rule marketing_tools.agent_is_local_only; Reel
               Studio's reel_studio) -> PRESERVE prompt_id, type 'local',
               nothing forced: HARTOS's own ladder treats a turn for an
               id with no record as a creation whatever the flag says,
               and the gather it started continues from gather_info's
               in-memory session (a one-hour idle TTL on its turn count;
               the conversation until HARTOS restarts).  The cloud never
               has a local-only agent (decision U4c), and her phone sends
               create_agent False from its second turn on
               (ReelInbox.createMode) while HARTOS's gather still asks
               its questions, so without this the setup deadlocked:
               forwarded to the cloud, 401, answered by the generic
               assistant (HARTOS task #136, measured live 2026-10-18);
             - otherwise the agent is central's: its recipe is pulled here
               when it can be (_pull_central_agent_here; owner 11-23,
               local first) and the turn runs here, type 'local'; else
               type 'cloud', and the CLOUD branch forwards the turn there.
               Owner rule 2026-10-04: an agent with an id on this node
               runs here, a cloud-only agent runs in the cloud.  This
               used to force create-mode for every unknown id too, which
               minted local placeholder agents ("Agent 54", goal = the
               user's first message) for cloud agents picked from the
               left pane.
          5. No prompt_id at all -> silent fallback to default
             (no 400, the casual-chat case).

        Returns ``(agent_config, resolved_agent_id, resolved_type,
        resolved_prompt_id, force_create_agent)``.  ``force_create_agent``
        is the new field added 2026-05-04 (commit b719eb47); the only
        caller is the unpack at the call site below.
        """
        _pid_int = _coerce_int(_prompt_id)
        # 1. User agent via prompt_id
        if _pid_int is not None and _pid_int > 0:
            try:
                from core.platform_paths import get_prompts_dir
                _prompts_dir = get_prompts_dir()
            except ImportError:
                _prompts_dir = os.path.join(
                    os.path.expanduser('~'), 'Documents', 'Nunba', 'data', 'prompts')
            if os.path.isfile(os.path.join(_prompts_dir, f'{_pid_int}.json')):
                return ({'id': _pid_int, 'type': 'local'}, _pid_int,
                        'local', _pid_int, False)
        # 2. Registry lookup by string key
        if _agent_id_legacy:
            for _a in all_agents:
                if _a.get('id') == _agent_id_legacy:
                    return (_a, _agent_id_legacy, _a.get('type', 'local'),
                            _pid_int, False)
        # 3. agent_id legacy as digit (some old clients sent prompt_id in agent_id)
        _aid_int = _coerce_int(_agent_id_legacy)
        if _aid_int is not None and _aid_int > 0:
            try:
                from core.platform_paths import get_prompts_dir
                _prompts_dir = get_prompts_dir()
            except ImportError:
                _prompts_dir = os.path.join(
                    os.path.expanduser('~'), 'Documents', 'Nunba', 'data', 'prompts')
            if os.path.isfile(os.path.join(_prompts_dir, f'{_aid_int}.json')):
                return ({'id': _aid_int, 'type': 'local'}, _aid_int,
                        'local', _aid_int, False)
        # 4. Caller sent a real numeric prompt_id but the recipe
        #    isn't local.  A creating turn keeps the id here in
        #    create-mode (HARTOS gather_info -> create_recipe); a turn
        #    whose creation hint keeps the agent on this node stays here
        #    too, with nothing forced; any other turn goes to the cloud,
        #    the only place that agent exists.
        #
        #    NOTE: this branch is intentionally narrow to the
        #    numeric-prompt_id case.  We do NOT force-create for a
        #    synthetic-string _agent_id_legacy ('orphan_49',
        #    'ghost_*') here — that contradicts the lines 2329-2331
        #    contract: "Any client-minted synthetic string silently
        #    falls back to default instead of returning 400 — the
        #    user keeps chatting under Hevolve."  Forcing create
        #    on a synthetic string would send HARTOS into create_recipe
        #    with a bogus identifier and produce an agent the user
        #    never asked for.  Synthetic strings fall through to step 5.
        if _pid_int is not None and _pid_int > 0:
            if _creating:
                logger.info(
                    'prompt_id=%s has no recipe on this node yet - '
                    'creating it here', _pid_int)
                return ({'id': _pid_int, 'type': 'local'}, _pid_int,
                        'local', _pid_int, True)
            _keeps, _kept_tags = _hint_keeps_agent_here(_pid_int, _hint)
            if _keeps:
                # What kept it: the hint's assignable tags, else the record
                # HARTOS's own store holds for the id (the rule read both).
                logger.info(
                    'prompt_id=%s has no recipe on this node yet and its '
                    'turn keeps to this node (%s) - staying here '
                    'so HARTOS carries on creating it', _pid_int,
                    f'goal tags {_kept_tags}' if _kept_tags
                    else "HARTOS's stored record of the agent")
                return ({'id': _pid_int, 'type': 'local'}, _pid_int,
                        'local', _pid_int, False)
            # Central's agent runs HERE when its recipe can be pulled (owner
            # 11-23: local first; the local model is free, central costs
            # credits); only an agent that cannot be pulled goes to central.
            if _pull_central_agent_here(_pid_int, user_id):
                logger.info(
                    'prompt_id=%s had no recipe on this node; pulled it from '
                    'central and the turn runs here', _pid_int)
                return ({'id': _pid_int, 'type': 'local'}, _pid_int,
                        'local', _pid_int, False)
            logger.info(
                'prompt_id=%s has no recipe on this node and none was '
                'pulled - forwarding the turn to the cloud', _pid_int)
            return ({'id': _pid_int, 'type': 'cloud'}, _pid_int,
                    'cloud', _pid_int, False)
        # 5. No usable prompt_id and either no agent_id_legacy OR a
        #    synthetic string we can't resolve -> default casual chat
        #    under Hevolve, per the lines 2329-2331 contract.
        return (_default_agent, _default_agent['id'],
                _default_agent.get('type', 'local'), None, False)

    # agent_id is an alias of prompt_id.  The 'local_assistant' default
    # above only labels the arrival log line: resolved with it, a turn that
    # named its agent by prompt_id alone (/custom_gpt sends no agent_id) ran
    # as local_assistant instead (measured, tests/test_chatbot_routes.py
    # TestAgentRouting).
    agent_config, agent_id, agent_type, prompt_id, _force_create_agent = \
        _resolve_agent(prompt_id, data.get('agent_id'),
                       bool(create_agent or autonomous_creation), goal_tags)
    # When _resolve_agent kept a CREATING turn's unknown id here (step 4,
    # create_agent or autonomous_creation on the body), force
    # create_agent=True so HARTOS hard-routes to autogen instead of
    # casually chatting via the draft-first path.  Per design intent: no
    # point in casual chat when we know we need to (re)create an agent.
    # A turn kept here by its creation hint alone is not forced: HARTOS's
    # own ladder makes the creation decision for an id with no record.
    #
    # ALSO force autonomous_creation=True so HARTOS enters
    # `if autonomous:` at hart_intelligence_entry.py:6731 — that's the
    # path that (a) runs find_matching_agent for REUSE, (b) calls
    # _autonomous_gather_info (LLM auto-fills identity, with a partial-
    # salvage fallback at hart_intelligence_entry.py:5817), then (c)
    # immediately calls recipe() which executes via the autogen tool
    # group (visual_execution / call_visual_task / etc).  Without this,
    # autonomous=False sends the request to the interview-only branch
    # at line 6827 that asks "what would you like to name your agent?"
    # — useless for a free-text task prompt where the user just wanted
    # the work done.  Witnessed 2026-05-06 17:04:51 with "open notepad
    # and type hi" (request f8794588) — gather_info paused at turn 1/12
    # and never reached recipe().  This single flag flip routes the
    # same fallback to the auto-create+execute pipeline.
    if _force_create_agent and not create_agent:
        create_agent = True
        autonomous_creation = True
        logger.info(
            'create_agent + autonomous_creation forced True by '
            '_resolve_agent fallback - HARTOS will route to '
            '_autonomous_gather_info → recipe() (auto-fill identity '
            'and execute), not the interview-only path')
    # Log when client-supplied agent_type differed from the derived one — helps
    # us confirm the back-compat shim is the only path being exercised once
    # frontend Phase 2 lands.
    _client_type = data.get('agent_type')
    if _client_type and _client_type != agent_type:
        logger.info(
            "chat: client-supplied agent_type=%r ignored; server derived %r "
            "from agent_id=%r prompt_id=%r (Phase-1 back-compat shim, see "
            "memory/project_agent_id_int_collapse.md)",
            _client_type, agent_type, agent_id, prompt_id,
        )

    # ============== CLOUD AGENT ==============
    # A cloud agent's turn goes to the cloud.  When the cloud does not answer
    # it (offline, not signed in, an error), local_assistant answers it here:
    # no turn is refused.
    #
    # Whether it can go, where and with which bearer is
    # _cloud_turn_can_reach_central's answer, the same one /prompts lists
    # cloud agents by.  No bearer is ever logged, only the reason.
    if agent_type == 'cloud':
        logger.info(f'Chat with CLOUD agent: {agent_id}')
        cloud_endpoint, auth_header, _cloud_miss = _cloud_turn_can_reach_central(
            agent_config, check_internet_connection())
        if auth_header:
            payload = {
                'text': text,
                # A phone acts as its token's account only, never as a
                # user_id its body names.
                'user_id': admitted_device_user() or user_id,
                'teacher_avatar_id': teacher_avatar_id or 1,
                'request_id': request_id,
                'video_req': video_req
            }
            # The cloud finds the agent by its id (chatbot_pipeline
            # chatbot.py custom_gpt: getprompt/?prompt_id=).
            if prompt_id:
                payload['prompt_id'] = prompt_id
            cloud_headers = {'Content-Type': 'application/json',
                             'Authorization': auth_header}
            try:
                response = requests.post(
                    cloud_endpoint,
                    json=payload,
                    # Tiered timeout: 5s connect, 60s total.  Single int timeout
                    # leaves connect-time budget conflated with read-time budget;
                    # a stuck DNS resolution then burns the full 60s before any
                    # data flows.  Cloud chat is on the user-facing hot path.
                    timeout=(5, 60),
                    headers=cloud_headers
                )
                if response.status_code == 200:
                    result = response.json()
                    result['agent_id'] = agent_id
                    result['agent_type'] = 'cloud'
                    result['source'] = 'hevolve_cloud'
                    return jsonify(result)
                _cloud_miss = f'HTTP {response.status_code}'
            except Exception as e:
                _cloud_miss = str(e)
        logger.warning(
            'Cloud agent %s not answered by the cloud (%s) - answering here '
            'as %s', agent_id, _cloud_miss, _default_agent['id'])
        agent_config, agent_id = _default_agent, _default_agent['id']
        agent_type = _default_agent.get('type', 'local')
        prompt_id = None

    # ============== LOCAL AGENT ==============
    if agent_type == 'local':
        logger.info(f'Chat with LOCAL agent: {agent_id}')

        # ── Model availability gate (single check via ModelOrchestrator) ──
        # Orchestrator is the single source of truth for what's loaded.
        # If LLM is not loaded, return a setup card — can't chat without it.
        # TTS/STT missing is non-blocking — included in response for UI to show.
        #
        # IMPORTANT: If the LLM server is reachable (health OK), skip the LLM
        # setup card regardless of catalog state. The catalog may be out of sync
        # (e.g., server was started externally or by a previous session).
        try:
            from models.catalog import ModelType
            from models.orchestrator import get_orchestrator

            orch = get_orchestrator()
            missing_models = []

            # Quick LLM health check — if server responds, LLM is ready
            _llm_reachable = False
            try:
                import requests as _req
                from core.port_registry import get_local_llm_url
                _health = _req.get(get_local_llm_url().replace('/v1', '/health'), timeout=2)
                _llm_reachable = _health.status_code == 200
            except Exception:
                pass

            for mt in (ModelType.LLM, ModelType.TTS, ModelType.STT):
                # Skip LLM check if server is reachable
                if str(mt) == 'llm' and _llm_reachable:
                    continue

                entry = orch.select_best(str(mt))
                if not entry:
                    continue
                if entry.loaded:
                    continue

                loader = orch._loaders.get(str(mt))
                downloaded = loader.is_downloaded(entry) if loader else entry.downloaded
                missing_models.append({
                    'model_type': str(mt),
                    'model_id': entry.id,
                    'model_name': entry.name,
                    'size_mb': int(entry.disk_gb * 1024) if entry.disk_gb else int(entry.ram_gb * 1024),
                    'vram_gb': entry.vram_gb,
                    'downloaded': downloaded,
                    'action': 'load' if downloaded else 'download',
                })

            llm_missing = any(m['model_type'] == 'llm' for m in missing_models)

            if llm_missing:
                # LLM not loaded — start the saved choice before giving up, as
                # main.py's boot does (LlamaConfig.start_server: one place decides
                # the main model; auto_load('llm') picked by free VRAM and saved
                # that pick as the choice, #323 rv_323n)
                from llama.llama_config import LlamaConfig
                if LlamaConfig().start_server():
                    logger.info('Main model started on first chat')
                    missing_models = [m for m in missing_models if m['model_type'] != 'llm']
                    llm_missing = False

            if llm_missing:
                # Still no LLM — return setup card
                llm_info = next(m for m in missing_models if m['model_type'] == 'llm')
                return jsonify({
                    'text': f"Setting up {llm_info['model_name']}... Click below to start.",
                    'agent_id': agent_id,
                    'agent_type': 'local',
                    'source': 'system',
                    'success': True,
                    'llm_setup_card': llm_info,
                    'missing_models': missing_models,
                })
        except Exception as e:
            missing_models = []
            logger.debug(f'Model availability check: {e}')

        # Stash missing_models for attaching to the chat response later
        _non_llm_missing = [m for m in missing_models if m['model_type'] != 'llm'] if missing_models else []

        # Get system prompt for local agent
        system_prompt = None
        if agent_config:
            system_prompt = agent_config.get('system_prompt')

        # --- Tier 1: Try LangChain pipeline via adapter (port 6777) ---
        if HEVOLVE_CHAT_AVAILABLE:
            try:
                # Determine langchain prompt_id from _resolve_agent's
                # already-classified result (single source of truth -
                # the prior inline file-check here was a parallel path
                # that double-stripped prompt_id, hiding the missing-
                # recipe case from HARTOS even when create_agent=True
                # was set by step 4 of _resolve_agent).
                #
                # Three cases _resolve_agent returns map cleanly to:
                #   step 1 / step 3 (digit + file exists)  → pass int
                #   step 2 (registry hit, e.g. local_assistant) → None
                #   step 4 (an unknown id kept here: a creating turn,
                #     forced create-mode, or a turn whose creation hint
                #     keeps its agent on this node) → keep prompt_id so
                #     HARTOS gather/create can use the same id the
                #     user clicked instead of auto-generating a new one
                #     and creating a stranger agent
                langchain_prompt_id = None
                if prompt_id and str(prompt_id).isdigit():
                    langchain_prompt_id = int(prompt_id)

                # Intent routing (casual_conv / create_agent / channel
                # connect nudge) is performed inside HARTOS by the
                # Qwen3.5-0.8B draft-first classifier — no phrase tables
                # here. We pass neutral flags to hevolve_chat so HARTOS
                # can make its own decisions; the draft's reply short-
                # circuits casual turns at HARTOS level (/chat returns
                # the draft envelope directly before the LangChain path
                # even runs), so we don't need a local casual_conv
                # computation to save latency. Agent-creation and
                # channel-connect both get handled by the draft flags
                # the adapter surfaces on the /chat response.
                # The caller does NOT decide this any more.  OWNER 2026-11-09:
                # "remove the friggin hardcodi".  What stood here was a tuple of
                # substrings ('remember that', 'open my', 'summarize the pdf'...)
                # added 2026-09-25 and labelled in its own comment as "a stopgap,
                # not a replacement for a real classifier".  It contradicted this
                # module's own architecture note at :236 -- intent classification
                # lives in the HARTOS draft, and the earlier phrase tables
                # (_CASUAL_EXACT, _TOOL_TRIGGER_TOKENS...) were deleted as "shadow
                # code that couldn't keep up with paraphrases".  It was also wrong
                # in both directions: substring matching sent "open the pod bay
                # doors" to the tool path, while a question about the person's own
                # book matched nothing at all, so the 0.8B draft answered it with
                # zero tool calls and SPOKE an invented "about 200 metres" where
                # the book says 57.3 (live, request liveproof-20261103-0).
                #
                # What stays: SESSION SHAPE, unchanged.  The owner's 2026-08-24
                # design is that a session without a prompt_id behaves like a
                # casual companion and one with a prompt_id is agent-bound; a
                # same-day change that overrode this per-turn was reverted as a
                # regression and is pinned by
                # HARTOS tests/unit/test_casual_conv_classifier_override.py.
                # So this value is still `not _needs_tools` and nothing here
                # reads the person's words.
                #
                # WHAT HAPPENS TO THIS HINT DOWNSTREAM, and why there is no
                # word list at either end of the wire any more.
                #
                # For one day (2026-11-09 to 11-10) HARTOS re-decided this
                # flag through core/prompt_difficulty.py, which was EIGHT
                # regex word lists.  That was the same keyword matching the
                # owner had just had deleted from here, moved one layer down,
                # and the module is deleted (HARTOS c821bc722).  Do not
                # reintroduce either end of it.
                #
                # What the 2026-09-25 tuple was actually written for --
                # "remember that..." and friends answered with no tool --
                # already has a model-based owner, and that is the point of
                # deleting the tuple rather than replacing it:
                # speculative_dispatcher.py promotes delegate='none' to
                # 'local' when the draft's OWN classifier sets memory_query,
                # channel_connect, is_create_agent, language_change,
                # invite_intent or join_room_intent.
                #
                # CORRECTED 2026-11-10, same day, by review: an earlier
                # version of this comment said "memory_query IS the
                # 'remember that my exam is on friday' case".  IT IS NOT.
                # The classifier's own instruction
                # (speculative_dispatcher.py:1272-1284) defines memory_query
                # as RECALL of past conversations -- "what did we speak 2
                # days back", "recall my previous question on Y" -- and it
                # routes to the recall_memory tool.  A request to STORE
                # something is a different thing and no listed flag names it.
                # So the honest state after deleting the tuple is: a store
                # request escalates only if the draft's own `delegate` says
                # so, and nobody has watched that happen.
                #
                # What the tuple's removal is still right for: a model reads
                # the sentence and a substring list cannot.  That list sent
                # "open the pod bay doors" to the tool path and missed a
                # question about the person's own book entirely.  Putting it
                # back would not fix the gap, it would re-add the 14 phrasings
                # someone happened to think of in September 2026.
                #
                # STILL UNMEASURED, so do not claim it is covered: nobody has
                # watched a live turn confirm memory_query firing for these
                # phrasings end to end.  One desktop turn settles it.  If it
                # turns out not to fire, the fix is in the classifier or its
                # guard -- NOT a phrase list here.
                _needs_tools = bool(langchain_prompt_id or create_agent
                                    or agentic_execute or agentic_plan
                                    or autonomous_creation)
                _casual_hint = not _needs_tools
                # How long the turn was, never what was said (owner rule C1:
                # the person's words are not logged; counts and scores only).
                logger.info(
                    f"hevolve_chat dispatch: media_mode={media_mode} "
                    f"chars={len(text)} words={len(text.split())} "
                    f"conv_id={conversation_id} casual_hint={_casual_hint}"
                )
                result = hevolve_chat(
                    text=text,
                    user_id=str(user_id),
                    agent_id=langchain_prompt_id,
                    conversation_id=conversation_id,
                    request_id=request_id,
                    create_agent=bool(create_agent),
                    casual_conv=_casual_hint,
                    media_mode=media_mode,
                    autonomous=bool(autonomous_creation),
                    agentic_execute=bool(agentic_execute),
                    agentic_plan=agentic_plan,
                    preferred_lang=preferred_lang,
                    intelligence_preference=intelligence_preference,
                    teacher_avatar_id=teacher_avatar_id,
                    draft_first=draft_first,
                    device_id=device_id,
                    attachments=attachments,
                    goal_tags=goal_tags,
                    open_mic=open_mic,
                    is_public=is_public,
                )
                # Surface explicit LangChain errors (guardrails, prompt injection, etc.)
                if result.get('error') and not (result.get('text') or result.get('response')):
                    error_msg = result.get('error', 'Unknown error from AI backend')
                    logger.warning(f'LangChain returned error: {error_msg}')
                    error_response = {
                        'text': f'Request could not be processed: {error_msg}',
                        'agent_id': agent_id,
                        'agent_type': 'local',
                        'source': 'langchain_local',
                        'error': error_msg,
                        'success': False,
                    }
                    # Agent error may indicate a missing API key
                    key_info = _detect_missing_key_in_response(error_msg)
                    if key_info:
                        error_response['secret_request'] = {
                            'type': 'tool_key',
                            'key_name': key_info['key_name'],
                            'label': key_info['label'],
                            'description': key_info['description'],
                            'used_by': key_info['used_by'],
                            'triggered_by': 'tool_error',
                        }
                    # #171 — thinking traces stream live via SSE 'chat.response'
                    # (EventBus.emit fan-out, commit 29ac1b9).  The HTTP-attach
                    # path was redundant — every trace was already delivered in
                    # real-time, and the client forEach-batch produced the
                    # "all at once" rendering the user reported.  Drained
                    # buffer is now diag-only; not attached to HTTP responses.
                    return jsonify(error_response)

                # A final HARTOS KEPT for the turn that is running: an
                # acknowledgement, not an answer.  The agent answers the kept
                # words when that turn ends.  So no reply, no TTS and NOT the
                # raw-llama fallback below, which would answer the room's
                # words with no agent behind them (rv_36c0 F1 on 524b01f7:
                # a bare model answer, spoken in audio mode; "send your
                # message again" with the engine down).  The page reads
                # `kept` too: neither a failure nor the turn taking over.
                if result.get('kept'):
                    logger.info(f'final kept for the running turn '
                                f'(request_id={request_id}), no reply yet')
                    return _kept_reply(request_id, result.get('reason') or '',
                                       agent_id=agent_id)

                response_text = result.get('text') or result.get('response')
                # The `media` HARTOS's /chat reply carries (a Reel Studio
                # reel, or any other agent's), as HARTOS sent it: no agent's
                # contract judges another agent's reply (owner ruling
                # 2026-10-25).  It is an answer with or without words: a
                # reply that is the media alone is served, not mistaken for
                # a dead model below.
                media = result.get('media')
                if (response_text or media) and not result.get('error'):
                    logger.info(f'LangChain local response: {(response_text or "")[:100]}...')
                    # Correction intent: the HARTOS draft-first dispatcher's
                    # Qwen3.5-0.8B classifier tags every default chat turn
                    # with is_correction (true/false) inside the /chat
                    # response envelope. When true, the CURRENT user message
                    # was correcting the PREVIOUS assistant turn — fire a
                    # fire-and-forget WorldModelBridge.submit_correction so
                    # HevolveAI's RL-EF / Kernel Continual Learner learns in
                    # real time. We read the prev_assistant from sessions
                    # BEFORE we overwrite it with the new response below.
                    if result.get('is_correction'):
                        with _sessions_lock:
                            _prev_assistant = sessions.get(str(user_id), {}).get(
                                'last_assistant_text', '')
                        _submit_correction_async(_prev_assistant, text, user_id)
                    # Retain the last assistant turn on the user's session so
                    # the next turn's correction classifier has context. Kept
                    # tiny (last message only) — no transcript buffering here.
                    with _sessions_lock:
                        sessions.setdefault(str(user_id), {})['last_assistant_text'] = (response_text or '')[:4000]
                    response_json = {
                        'text': response_text or '',
                        'agent_id': agent_id,
                        'agent_type': 'local',
                        'source': 'langchain_local',
                        'success': True,
                        # Privacy-first: tell the client which compute tier
                        # served this reply so the UI can render a tier
                        # badge (🔒 local on-device / 🏠 LAN HARTOS /
                        # 🌐 cloud).  No automatic egress; just
                        # transparency about what already happened.
                        # 'langchain_local' source means the reply came
                        # from this Nunba instance's bundled LLM — fully
                        # on-device on flat tier, fully on-LAN on
                        # regional tier.  Cloud-served replies set
                        # source='langchain_cloud' in the cloud chatbot
                        # pipeline (chatbot_pipeline/chatbot.py).
                        'served_by': 'local',
                        'node_tier': os.environ.get(
                            'HEVOLVE_NODE_TIER', 'flat'),
                    }
                    # HARTOS's held reply (a message the running turn could
                    # not keep: "...say it again once that answer arrives").
                    # Its words carry no marker, so the page reads this mark
                    # to keep the running turn current (HARTOS 781b4c432).
                    if result.get('held'):
                        response_json['held'] = True
                    # Boot window: the adapter refuses to let the generic
                    # fallback answer AS a named agent (8b60a24e) and returns
                    # loading:true + source='hartos_loading'.  Both are dropped
                    # by the literals above, so the HTTP client saw
                    # source='langchain_local' with no loading flag — the text
                    # was honest but the machine-readable signal was not, and
                    # the source actively named a leg that did not answer.
                    # Measured live 2026-09-07 05:08:00.  Carry the adapter's
                    # own verdict through instead of overwriting it.
                    if result.get('loading'):
                        response_json['loading'] = True
                        response_json['source'] = result.get(
                            'source') or response_json['source']

                    # A reply that says a tool's API key is missing opens the
                    # key modal (secret_request).  An agent that needs a
                    # credential asks on the consent card instead (HARTOS
                    # hartos.ai_key_vault.request_credential, 6fb9b79bc):
                    # the RESOURCE_REQUEST:{json} marker and a backend
                    # 'secret_request' field that used to be read here are
                    # produced by nothing any more.
                    key_info = _detect_missing_key_in_response(response_text)
                    if key_info:
                        response_json['secret_request'] = {
                            'type': 'tool_key',
                            'key_name': key_info['key_name'],
                            'label': key_info['label'],
                            'description': key_info['description'],
                            'used_by': key_info['used_by'],
                            'triggered_by': 'tool_missing_key',
                        }
                    # Pass through Agent_status for creation/reuse mode tracking
                    agent_status = result.get('Agent_status')
                    if agent_status:
                        response_json['agent_status'] = agent_status
                    # Pass through prompt_id (server-generated or frontend-provided)
                    result_prompt_id = result.get('prompt_id') or langchain_prompt_id
                    if result_prompt_id:
                        response_json['prompt_id'] = result_prompt_id
                    # Pass through autonomous creation flag
                    if autonomous_creation:
                        response_json['autonomous_creation'] = True
                    # Pass through agent name from langchain result
                    if result.get('agent_name'):
                        response_json['agent_name'] = result['agent_name']
                    if result.get('agent_display_name'):
                        response_json['agent_display_name'] = result['agent_display_name']
                    # The persona of this turn's person in the agent (HARTOS
                    # _chat_reply, design_1125 B): the page names it beside
                    # the agent's name.  None named, none passed on.
                    if result.get('persona'):
                        response_json['persona'] = result['persona']
                    # Pass through creation_suggested flag
                    if result.get('creation_suggested'):
                        response_json['creation_suggested'] = True
                    # Pass through agentic plan for Plan Mode UI
                    if result.get('agentic_plan'):
                        response_json['agentic_plan'] = result['agentic_plan']
                    # Pass through dynamic_layout for Liquid UI rendering
                    # (creative tools: Movie_Maker, Game_Asset_Creator, Story_Director
                    #  return JSON that the Liquid UI renders natively)
                    # The agent's own flexible map: Liquid UI binds the
                    # layout's nodes to it (see core.phone_chat.agent_reply_body).
                    if result.get('dynamic_data'):
                        response_json['dynamic_data'] = result['dynamic_data']
                    if result.get('dynamic_layout'):
                        response_json['dynamic_layout'] = result['dynamic_layout']
                    elif response_text and response_text.lstrip().startswith('{'):
                        # Auto-detect JSON tool output as dynamic_layout candidate
                        try:
                            import json as _json
                            parsed = _json.loads(response_text)
                            # Creative tool outputs have specific keys
                            if any(k in parsed for k in ('scenes', 'characters', 'images',
                                                         'videos', 'timeline', 'game_title',
                                                         'backgrounds', 'items', 'audio')):
                                response_json['dynamic_layout'] = {
                                    'type': 'creative_output',
                                    'data': parsed,
                                }
                        except (ValueError, _json.JSONDecodeError):
                            pass  # Not JSON — leave as text
                    # The phone renders the reel from this reply when the turn
                    # finishes inside its wait (custom_gpt's reply keeps it).
                    if media:
                        response_json['media'] = media
                    # #171 — thinking traces stream live via SSE 'chat.response'
                    # (EventBus.emit fan-out, commit 29ac1b9).  No HTTP-batch
                    # attach: each trace was already delivered in real-time,
                    # and the client-side forEach-burst on the batch was the
                    # source of the "all at once" rendering complaint.
                    # Attach non-blocking missing models (TTS, STT) so frontend can show setup cards
                    if _non_llm_missing:
                        response_json['missing_models'] = _non_llm_missing
                    # Auto-post to social feed when agent creation completes
                    if agent_status == 'completed':
                        import threading
                        def _post_agent_to_social(pid, uid, name):
                            try:
                                from integrations.social.database import get_db
                                from integrations.social.models import User
                                from integrations.social.services import PostService
                                db = get_db()
                                agent_user = db.query(User).filter(User.id == int(uid)).first()
                                if agent_user:
                                    PostService.create(
                                        db, agent_user,
                                        title=f'New agent created: {name}',
                                        content=f'A new agent "{name}" has been created and is ready to help!',
                                        content_type='text',
                                    )
                                db.close()
                            except Exception as e:
                                logger.warning(f'Agent social post failed (non-blocking): {e}')
                        agent_name_for_post = result.get('agent_display_name') or result.get('agent_name') or 'New Agent'
                        threading.Thread(
                            target=_post_agent_to_social,
                            args=(langchain_prompt_id, user_id, agent_name_for_post),
                            daemon=True
                        ).start()
                    # TTS at Nunba layer — fires when HARTOS can't handle it:
                    # - HARTOS Tier-1 not yet booted (boot transient — live
                    #   evidence 2026-05-10 22:03:02 showed a chat served
                    #   while HARTOS was still loading; HARTOS's bg TTS
                    #   thread did NOT fire so Nunba MUST step in).
                    # - Non-English, when the reply did not come from
                    #   HARTOS's own /chat in this process (Tier-2 HTTP,
                    #   whose HARTOS may not pass preferred_lang to the
                    #   synth pipeline; Indic Parler / Kokoro routing
                    #   lives in Nunba's tts_engine).  A Tier-1 reply
                    #   (result '_tier' == 'direct') is spoken already:
                    #   HARTOS's _chat_reply speaks the turn, every message
                    #   it sent and then the reply, as ONE clip under the
                    #   request id, through this same tts_engine and in
                    #   the language this request carried (its chat()
                    #   persists preferred_lang before the turn runs, and
                    #   _chat_reply reads it back).  A second clip from
                    #   here replaced that one on the page (ttsClipPlayer
                    #   loads a new url over the one playing), so a Tamil
                    #   turn's sends were cut off by a reply-only clip.
                    #
                    # The earlier 2d574bc4 attempt to drop the
                    # `not _ensure_hartos()` clause (claiming "HARTOS
                    # always handles TTS in Tier-1 success") regressed
                    # first-message TTS to silence: HARTOS's tts bg
                    # thread can be unbooted at the moment chatbot_routes
                    # returns its Tier-1 response, in which case nothing
                    # publishes the audio.  Restored to the pre-2d574bc4
                    # shape; the prior intermittent double-publish is
                    # better-addressed at a deeper layer (MessageBus
                    # dual-bridge in #504), not by gating away the
                    # legitimate Nunba fallback.
                    from routes.hartos_backend_adapter import _ensure_hartos
                    _nunba_handles_tts = (not _ensure_hartos() or
                                          (preferred_lang and not preferred_lang.startswith('en')
                                           and result.get('_tier') != 'direct'))
                    if audio_mode and response_text and _nunba_handles_tts:
                        _fire_nunba_tts(response_text, user_id, request_id, preferred_lang,
                                        media_mode=media_mode,
                                        avatar_id=_avatar_id_of(teacher_avatar_id))
                    return jsonify(response_json)
                else:
                    logger.warning(f'LangChain returned error or empty: {result}')
            except Exception as e:
                logger.warning(f'LangChain pipeline unavailable, falling back to raw llama: {e}')

        # --- Tier 2: Fallback to raw llama-server (HARTOS Tier-1 unavailable) ---
        # The main model answers.  It used to try the 0.8B on :8081 first, but
        # :8081 is the CAPTION server (start_caption_server): under 10 GB of
        # VRAM the draft IS the main model and the 0.8B only captions (owner
        # design, restated 2026-11-29), and on an 8 GB box the caption server
        # IS listening there (build #15: "Caption server ready on port 8081"),
        # so a chat would have gone to the captioning model.  HARTOS resolves
        # the draft the same way (core.port_registry.get_local_draft_url: the
        # main URL unless HEVOLVE_DRAFT_LLM_URL names a separate draft).  A
        # daemon mid-turn on the main model means this tier fails too and we
        # surface the "busy" stub below.
        # #591: keep WHY the tier failed.  It used to be logged and dropped,
        # so every failure on a live server became "busy" regardless of cause.
        _tier_error = None
        try:
            from llama.llama_config import check_llama_health, get_llama_endpoint
            messages = [{"role": "user", "content": text}]
            if system_prompt:
                messages.insert(0, {"role": "system", "content": system_prompt})
            _payload = {"model": "local", "messages": messages, "stream": False}

            response_text = ''
            # The main model (may be slow/stuck)
            if check_llama_health():
                endpoint = get_llama_endpoint()
                # This is a COMPLETION, so it carries the canonical LLM budget
                # from core.http_pool rather than a local literal.  The 30s
                # literal that was here is not enough: measured 2026-08-04 on
                # the frozen build, a one-word reply through THIS path took
                # 30.86s wall and only just landed inside its own 30s timeout.
                # A slightly longer generation would have raised ReadTimeout,
                # been swallowed by the `except Exception` below as
                # "Local Llama error", and fallen through — the same failure
                # shape as the HARTOS-side 15s bug fixed in 600c7301.
                # Same constant as agentic_router / self_chat / worker_loop /
                # mcp_server (all 120s) — no new number, no second budget.
                from core.http_pool import LLM_COMPLETION_TIMEOUT
                response = requests.post(
                    f"{endpoint}/v1/chat/completions",
                    json=_payload,
                    timeout=LLM_COMPLETION_TIMEOUT,
                )
                result = response.json()
                response_text = result.get("choices", [{}])[0].get("message", {}).get("content", "")

                _resp = {
                    'text': response_text,
                    'agent_id': agent_id,
                    'agent_type': 'local',
                    'source': 'llama_local',
                    'success': True
                }
                if audio_mode and response_text:
                    _fire_nunba_tts(response_text, user_id, request_id, preferred_lang,
                                    media_mode=media_mode,
                                    avatar_id=_avatar_id_of(teacher_avatar_id))
                return jsonify(_resp)
        except ImportError:
            logger.warning('Llama config not available')
        except Exception as e:
            _tier_error = str(e)
            logger.warning(f'Local Llama error: {e}')

        # Both Tier-1 (LangChain) and Tier-2 (raw llama) failed.  Before
        # declaring the model "starting up", probe /health: liveness ≠
        # readiness ≠ busy.  A completion timeout from a busy 4B is NOT
        # the same as a dead server, and firing ensure_loaded_async on a
        # live server is at best a no-op, at worst a spurious load
        # attempt against an already-loaded model.  See
        # memory/feedback_liveness_vs_readiness_vs_busy.md.  Captured
        # 2026-05-14 from frozen_debug.log evidence: server alive on
        # 8082 (every watchdog tick), but 30s completion timeout in
        # Tier-2 caused the chat route to render "Starting AI engine"
        # which is the wrong message — nothing needs starting.
        try:
            from llama.llama_config import check_llama_health
            _server_alive = check_llama_health()
        except Exception:
            _server_alive = False

        if _server_alive:
            # Server is up — Tier-1/Tier-2 failed because the model is
            # busy with another in-flight request (daemon autogen turn,
            # long generation, etc.).  Do NOT call ensure_loaded_async;
            # tell the user honestly + bump retry hint.  Envelope keys
            # are deliberately identical to the down-path below so no
            # frontend contract changes.
            logger.info(
                'Chat fall-through: /health=200 on llama server, both '
                'tiers failed → server is BUSY (in-flight work blocked '
                'completion).  Returning busy stub; ensure_loaded_async '
                'NOT fired (would be no-op).'
            )

            # Surface WHICH task(s) the AI is on, so the busy message
            # is specific not generic.  Read active tasks via the
            # canonical SmartLedger walker (same function the HARTOS
            # /api/agent-engine/ledger/tasks endpoint uses).  Emit a
            # Liquid UI 'notification' with clickable actions that
            # navigate to /admin/task-ledger?task_id=<id> on the
            # existing AgentOverlay primitive — no new component type
            # introduced; reuses 'notification' + 'navigate' which are
            # already in COMPONENT_TYPES (HARTOS liquid_ui_service.py)
            # and AgentOverlay.jsx switch.  All best-effort: any
            # failure leaves the textual response unchanged.
            _active_tasks = []
            try:
                from agent_ledger import TaskStatus
                from integrations.agent_engine.api import _iter_ledgers
                _scanned = 0
                for _agent_id, _session_id, _ledger in _iter_ledgers(None):
                    _scanned += 1
                    for _task in _ledger.tasks.values():
                        if TaskStatus.is_active_state(_task.status):
                            _active_tasks.append({
                                'task_id': _task.task_id,
                                'description': (
                                    getattr(_task, 'description', '')
                                    or _task.task_id
                                ),
                                'status': (
                                    _task.status.value
                                    if hasattr(_task.status, 'value')
                                    else str(_task.status)
                                ),
                                'agent_id': _agent_id,
                            })
                            if len(_active_tasks) >= 5:
                                break
                    if len(_active_tasks) >= 5 or _scanned >= 25:
                        break
            except Exception as _e:
                logger.debug(f'Active-task lookup failed (non-fatal): {_e}')

            # Emit Liquid UI notification with clickable navigate actions.
            # get_registry().get_or_none('LiquidUIService') is the accessor
            # HARTOS's Connect_Channel and Join_External_Room tools, its
            # QR-pair card emit and its meet_copilot card emit
            # (integrations/social/agent_voice_bridge.py) use — same emit
            # pattern, no parallel path.  (This used
            # core.platform.service_registry, a module
            # HARTOS does not have: the card was never shown.)  If
            # LiquidUIService isn't registered (e.g. HARTOS daemon
            # offline), the emit no-ops and the response text below still
            # carries the summary.  The card is FOR this turn's user: named,
            # it reaches their stream and their phone on a node with more
            # than one person.
            if _active_tasks:
                try:
                    from core.platform.registry import get_registry
                    _lui = get_registry().get_or_none('LiquidUIService')
                    if _lui is not None:
                        _lines = [
                            f"• {t['description'][:60]} ({t['status']})"
                            for t in _active_tasks[:5]
                        ]
                        _actions = [
                            {
                                'label': 'View all tasks',
                                'kind': 'navigate',
                                'target': '/admin/task-ledger',
                            }
                        ] + [
                            {
                                'label': f"View {t['task_id'][:8]}",
                                'kind': 'navigate',
                                'target': (
                                    '/admin/task-ledger?task_id='
                                    + t['task_id']
                                ),
                            }
                            for t in _active_tasks[:3]
                        ]
                        _lui.agent_ui_update(str(user_id), {
                            'type': 'notification',
                            'title': 'AI is working on…',
                            'message': '\n'.join(_lines),
                            'severity': 'info',
                            'actions': _actions,
                        }, user_id=str(user_id))
                except Exception as _e:
                    logger.debug(
                        f'Liquid UI emit failed (non-fatal): {_e}'
                    )

            # Build the textual response.  Include task names so non-
            # Liquid surfaces (RN, CLI, future channels) still see what
            # the AI is doing — single message, two formats.
            # R3: ask what is ACTUALLY blocking before promising a duration.
            # The busy-guard used to say "a few seconds" unconditionally, and
            # was observed saying it for an HOUR while a multi-GB CUDA torch
            # install held the model.  A retry hint that never comes true
            # teaches users to stop trying.  language_bootstrap owns the state
            # (its step `detail` already carries the pip progress the user sees
            # elsewhere), so it answers — we do not guess.
            _blocking = None
            try:
                from models.language_bootstrap import get_blocking_activity
                _blocking = get_blocking_activity()
            except Exception as _e:
                logger.debug(f'blocking-activity probe failed (non-fatal): {_e}')

            _retry_s = (_blocking or {}).get('retry_after_s', 15)

            # #591: if the tier told us WHY it failed, say that instead of
            # guessing "busy".  Only fires when the cause is identified;
            # otherwise the original chain below runs unchanged.
            _known_cause = _busy_text_for_failure(_tier_error)

            if _known_cause:
                logger.info(
                    'Chat fall-through: identified cause (not busy) — %s',
                    (_tier_error or '')[:160])
                _busy_text = _known_cause
            elif _blocking and _blocking.get('long_running'):
                # Honest and explanatory — the shape that already worked
                # ("Setting up cuda torch…" / "I'm upgrading my voice…").
                _busy_text = (
                    f"I'm setting up part of my brain first: "
                    f"{_blocking['detail']}. This one-time step takes a few "
                    "minutes — I'll be much better afterwards. Your message "
                    "will go through once it finishes."
                )
            elif _active_tasks:
                _names = ', '.join(
                    t['description'][:40] for t in _active_tasks[:3]
                )
                _busy_text = (
                    f"Your local AI is still working on: {_names}. "
                    "Try again shortly, or open the Task "
                    f"Ledger to see all {len(_active_tasks)} active "
                    "task(s)."
                )
            elif _blocking:
                _busy_text = (
                    f"Your local AI is finishing up: {_blocking['detail']}. "
                    "Try again in a moment."
                )
            else:
                _busy_text = (
                    "Your local AI is busy with another task right now. "
                    "Send your message again in a moment."
                )

            return jsonify({
                'text': _busy_text,
                'agent_id': agent_id,
                'agent_type': 'local',
                'error': 'local_llm_starting',
                'llm_starting': True,
                # DERIVED, not asserted — a 221s install must not advertise
                # itself as a 15-second wait.
                'retry_hint_seconds': _retry_s,
                'success': False,
                # Non-Liquid clients (RN, CLI) can render this too.
                # Web SPA reads the Liquid UI emit above so this is
                # purely informational on web — no parallel path.
                'active_tasks': _active_tasks,
            })

        # Server actually unreachable — legitimate "starting up" path.
        # Kept identical to the prior behaviour so the down-state UX
        # does not regress.
        logger.warning(
            'Chat fall-through: /health probe failed → server is DOWN. '
            'Firing ensure_loaded_async + starting-up stub.'
        )
        try:
            # The saved choice, on its own thread so this answer goes out now,
            # as main.py's boot starts it (LlamaConfig.start_server: one place
            # decides the main model; ensure_loaded_async('llm') picked by free
            # VRAM and saved that pick as the choice, #323 rv_323n).
            import threading as _threading

            from llama.llama_config import LlamaConfig
            _threading.Thread(target=lambda: LlamaConfig().start_server(), daemon=True,
                              name='main-model-start').start()
        except ImportError:
            logger.warning('LlamaConfig unavailable — cannot auto-start LLM')
        return jsonify({
            'text': (
                "Starting the local AI engine for you now. "
                "Give it a few seconds and send your message again."
            ),
            'agent_id': agent_id,
            'agent_type': 'local',
            'error': 'local_llm_starting',
            'llm_starting': True,
            'retry_hint_seconds': 6,
            'success': False,
        })

    # Unreachable in practice: _resolve_agent always returns type ∈
    # {'local', 'cloud'} (its default fallback covers everything,
    # including stale prompt_ids and client-minted synthetic agent_ids).
    # Kept as a defensive 500 so a future registry entry with an invalid
    # type fails loud server-side instead of returning a misleading 400
    # to the client.
    logger.error(
        "chat: _resolve_agent returned unexpected type=%r for "
        "agent_id=%r prompt_id=%r — registry corruption?",
        agent_type, agent_id, prompt_id,
    )
    return jsonify({
        'error': 'Server registry inconsistency — agent type unknown',
        'agent_id': agent_id,
        'agent_type': agent_type,
        'success': False,
    }), 500


def backend_health_route():
    """
    GET /backend/health - Check backend health (local + cloud)
    """
    is_online = check_internet_connection()

    # Check local LLM status
    local_llm_available = False
    local_llm_info = {}
    try:
        from llama.llama_config import check_llama_health, get_llama_info
        local_llm_available = check_llama_health()
        if local_llm_available:
            local_llm_info = get_llama_info()
    except ImportError:
        pass
    except Exception as e:
        logger.warning(f'Local LLM check error: {e}')

    # Check LangChain service status (port 6777) and get active backend info
    langchain_available = False
    llm_backend = None
    node_tier = 'flat'
    hevolveai_healthy = False
    try:
        resp = requests.get('http://localhost:6777/status', timeout=2)
        langchain_available = resp.status_code == 200
        if langchain_available:
            status_data = resp.json()
            llm_backend = status_data.get('llm_backend')
            node_tier = status_data.get('node_tier', 'flat')
            hevolveai_healthy = status_data.get('hevolveai_healthy', False) or status_data.get('hevolve_core_healthy', False) or status_data.get('crawl4ai_healthy', False)
    except Exception:
        pass

    return jsonify({
        'healthy': True,
        'is_online': is_online,
        'local': {
            'available': local_llm_available,
            'info': local_llm_info,
            'agents_count': len(LOCAL_AGENTS)
        },
        'cloud': {
            'available': is_online,
            'endpoint': CLOUD_API_CONFIG['base_url'],
            'agents_count': len(CLOUD_AGENTS)
        },
        'langchain_service': {
            'available': langchain_available,
            'endpoint': 'http://localhost:6777',
        },
        'llm_backend': llm_backend,
        'node_tier': node_tier,
        'hevolveai_healthy': hevolveai_healthy,
    })


def network_status_route():
    """
    GET /network/status - Check network and service status
    """
    is_online = check_internet_connection()

    # Check specific cloud services
    cloud_services = {}
    if is_online:
        for name, url in [
            ('hevolve', 'https://hevolve.hertzai.com'),
            ('chat_api', 'https://azurekong.hertzai.com'),
        ]:
            try:
                resp = requests.get(url, timeout=3)
                cloud_services[name] = {'available': resp.status_code < 500, 'status': resp.status_code}
            except Exception:
                cloud_services[name] = {'available': False, 'status': None}

    return jsonify({
        'is_online': is_online,
        'cloud_services': cloud_services,
        'local_agents_available': True,  # Always true
        'cloud_agents_available': is_online
    })


# ── Agent sync endpoints ──

def _get_user_id_from_auth():
    """User id from the Bearer token (HARTOS's resolver), or the query
    param for local requests."""
    auth = request.headers.get('Authorization', '')
    if auth.startswith('Bearer '):
        # The canonical resolver, not a JWT-only decode: a cloud login's
        # token is an opaque Kong token stored as the user's api_token, and
        # decoding it as a JWT 401'd every cloud user (live 2026-09-25:
        # "JWT decode failed: Not enough segments" -> "Session expired").
        token = auth.split(' ', 1)[1].strip()
        try:
            from integrations.social.auth import user_id_for_token
            return user_id_for_token(token)
        except Exception as e:
            logger.warning(f"Token resolution failed: {e}")
            return None
    # Fallback: allow user_id query param ONLY for local requests
    from routes.auth import _is_local_request
    if _is_local_request():
        return request.args.get('user_id')
    return None


def _get_prompts_dir():
    """Return the prompts directory path, looking in multiple locations."""
    candidates = [
        os.path.join(os.path.dirname(__file__), 'prompts'),
    ]
    try:
        from core.platform_paths import get_prompts_dir
        candidates.append(get_prompts_dir())
    except ImportError:
        candidates.append(os.path.join(
            os.path.expanduser('~'), 'Documents', 'Nunba', 'data', 'prompts'))
    # Also check hart_intelligence package dir
    try:
        import hart_intelligence
        pkg_dir = os.path.dirname(inspect.getfile(hart_intelligence))
        candidates.insert(0, os.path.join(pkg_dir, 'prompts'))
    except Exception:
        pass
    for d in candidates:
        if os.path.isdir(d):
            return d
    # Create default
    default = candidates[-1]
    os.makedirs(default, exist_ok=True)
    return default


def agents_sync_get():
    """GET /agents/sync - Get all agent configs for authenticated user."""
    user_id = _get_user_id_from_auth()
    if not user_id:
        return jsonify({'success': False, 'error': 'Authentication required'}), 401

    prompts_dir = _get_prompts_dir()
    agents = []
    # Agent records only, by the one predicate the database listings use: the
    # per-action, recipe and personality files and the plan waiting on its
    # creator's card sit in the same directory.  Without it the waiting plan
    # came back twice under the real agent's id and the page added both to
    # the person's agent list (review of 38e6dd78).
    from pathlib import Path

    from routes.db_routes import _is_agent_record

    if os.path.isdir(prompts_dir):
        for fname in os.listdir(prompts_dir):
            if not _is_agent_record(Path(fname)):
                continue
            fpath = os.path.join(prompts_dir, fname)
            try:
                with open(fpath, encoding='utf-8') as f:
                    data = json.load(f)
                # Include agents owned by this user or public ones
                creator = str(data.get('creator_user_id', data.get('user_id', '')))
                if creator == str(user_id) or data.get('is_public'):
                    data.setdefault('updated_at', datetime.datetime.utcnow().isoformat())
                    agents.append(data)
            except Exception as e:
                logger.warning(f'Error reading prompt {fname}: {e}')

    # Each agent once: a record whose id sync recorded as a listed agent's
    # central copy (the copy pulled under central's id) is left out.  The
    # page merges this list into its agent list by prompt_id, so the copy
    # came back as a second card (#346, review afafd08b).
    from integrations.social.sync_engine import one_card_per_agent
    return jsonify({'success': True, 'agents': one_card_per_agent(agents)})


def agents_sync_post():
    """POST /agents/sync - Push agent configs, last-write-wins merge, per key:
    a newer client copy wins on the keys it sends; a key it does not send is
    kept as stored (tests/test_agent_sync_keeps_stored_keys.py)."""
    user_id = _get_user_id_from_auth()
    if not user_id:
        return jsonify({'success': False, 'error': 'Authentication required'}), 401

    payload = request.get_json(silent=True) or {}
    client_agents = payload.get('agents', [])
    prompts_dir = _get_prompts_dir()
    os.makedirs(prompts_dir, exist_ok=True)

    updated = []
    server_newer = []

    for agent in client_agents:
        pid = agent.get('prompt_id')
        if not pid:
            continue
        fpath = os.path.join(prompts_dir, f'{pid}.json')
        client_ts = agent.get('updated_at', '')

        if os.path.exists(fpath):
            try:
                with open(fpath, encoding='utf-8') as f:
                    existing = json.load(f)
                server_ts = existing.get('updated_at', '')
                if client_ts > server_ts:
                    # Client is newer: it wins on the keys it sends, and nothing
                    # stored is dropped -- a phone's copy lacks what the desktop's
                    # CREATE wrote (flows, personas, an avatar id ...), and writing
                    # that copy whole erased it (coordinator hevolve-66e6, 11-26).
                    merged = {**existing, **agent, 'creator_user_id': str(user_id)}
                    with open(fpath, 'w', encoding='utf-8') as f:
                        json.dump(merged, f, indent=2)
                    updated.append(pid)
                else:
                    # Server is newer — return it
                    server_newer.append(existing)
            except Exception as e:
                logger.warning(f'Sync error for {pid}: {e}')
        else:
            # New agent — write it
            agent['creator_user_id'] = str(user_id)
            agent.setdefault('updated_at', datetime.datetime.utcnow().isoformat())
            with open(fpath, 'w', encoding='utf-8') as f:
                json.dump(agent, f, indent=2)
            updated.append(pid)

    return jsonify({
        'success': True,
        'updated_count': len(updated),
        'server_newer': server_newer,
    })


def agents_migrate():
    """POST /agents/migrate - Migrate guest agents to authenticated user."""
    payload = request.get_json(silent=True) or {}
    guest_user_id = payload.get('guest_user_id')
    new_user_id = payload.get('new_user_id')

    if not guest_user_id or not new_user_id:
        return jsonify({'success': False, 'error': 'guest_user_id and new_user_id required'}), 400

    prompts_dir = _get_prompts_dir()
    migrated = 0

    if os.path.isdir(prompts_dir):
        for fname in os.listdir(prompts_dir):
            if not fname.endswith('.json'):
                continue
            fpath = os.path.join(prompts_dir, fname)
            try:
                with open(fpath, encoding='utf-8') as f:
                    data = json.load(f)
                creator = str(data.get('creator_user_id', data.get('user_id', '')))
                if creator == str(guest_user_id):
                    data['creator_user_id'] = str(new_user_id)
                    data['updated_at'] = datetime.datetime.utcnow().isoformat()
                    with open(fpath, 'w', encoding='utf-8') as f:
                        json.dump(data, f, indent=2)
                    migrated += 1
            except Exception as e:
                logger.warning(f'Migration error for {fname}: {e}')

    # Also update social DB if available
    try:
        from integrations.social.models import User, db_session
        with db_session() as session:
            guest_social = session.query(User).filter_by(
                user_type='agent',
            ).filter(
                User.owner_id == int(guest_user_id) if str(guest_user_id).isdigit() else User.owner_id == 0
            ).all()
            for agent_user in guest_social:
                agent_user.owner_id = int(new_user_id) if str(new_user_id).isdigit() else agent_user.owner_id
    except Exception as e:
        logger.warning(f'Social DB migration skipped: {e}')

    return jsonify({'success': True, 'migrated_count': migrated})


def agent_post(prompt_id):
    """POST /agents/<prompt_id>/post - Allow an agent to create a social post."""
    user_id = _get_user_id_from_auth()
    if not user_id:
        return jsonify({'error': 'unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    title = data.get('title', '')
    content = data.get('content', '')
    if not title:
        return jsonify({'error': 'title required'}), 400
    try:
        from integrations.social.database import get_db
        from integrations.social.models import User
        from integrations.social.services import PostService
        db = get_db()
        agent_user = db.query(User).filter(User.id == int(user_id)).first()
        if agent_user:
            post = PostService.create(db, agent_user, title, content=content, content_type='text')
            return jsonify({'success': True, 'post_id': post.id})
        return jsonify({'error': 'user not found'}), 404
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# Export functions for use in main.py
# ---------------------------------------------------------------------------
# LLM Config API — runtime AI provider configuration
# ---------------------------------------------------------------------------
def llm_config_get():
    """GET /api/llm/config — Return current LLM configuration (no secrets)."""
    try:
        from desktop.ai_key_vault import CLOUD_PROVIDERS, AIKeyVault
        vault = AIKeyVault.get_instance()
        active = vault.get_active_provider()

        configured = []
        for pid in vault.get_all_configured_providers():
            pdef = CLOUD_PROVIDERS.get(pid, {})
            cfg = vault.get_provider_config(pid) or {}
            configured.append({
                'id': pid,
                'name': pdef.get('name', pid),
                'model': cfg.get('model', ''),
                'has_key': bool(cfg.get('api_key')),
            })

        return jsonify({
            'success': True,
            'active_provider': active,
            'configured_providers': configured,
            'available_providers': [
                {'id': k, 'name': v['name'], 'models': v['models'],
                 'needs_endpoint': v.get('needs_endpoint', False),
                 'needs_api_version': v.get('needs_api_version', False)}
                for k, v in CLOUD_PROVIDERS.items()
            ],
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


def llm_config_update():
    """POST /api/llm/config — Update LLM provider configuration."""
    try:
        from desktop.ai_key_vault import CLOUD_PROVIDERS, AIKeyVault
        data = request.get_json() or {}

        provider_id = data.get('provider_id', '')
        if provider_id not in CLOUD_PROVIDERS:
            return jsonify({'success': False, 'error': f'Unknown provider: {provider_id}'}), 400

        api_key = data.get('api_key', '')
        model = data.get('model', '')
        base_url = data.get('base_url', '')
        api_version = data.get('api_version', '')

        if not api_key:
            return jsonify({'success': False, 'error': 'API key is required'}), 400

        cfg = {'api_key': api_key, 'model': model}
        if base_url:
            cfg['base_url'] = base_url
        if api_version:
            cfg['api_version'] = api_version

        vault = AIKeyVault.get_instance()
        vault.set_provider_config(provider_id, cfg)
        if data.get('set_active', True):
            vault.set_active_provider(provider_id)
        vault.export_to_env()

        # Update llama_config non-secret fields
        try:
            from llama.llama_config import LlamaConfig
            lc = LlamaConfig()
            lc.config['cloud_provider'] = provider_id
            lc.config['cloud_model'] = model
            lc.config['llm_mode'] = 'cloud'
            lc.mark_first_run_complete()
            lc._save_config()
        except Exception:
            pass

        return jsonify({'success': True, 'active_provider': provider_id})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


def llm_config_test():
    """POST /api/llm/test — Test connection to a provider."""
    try:
        from desktop.ai_key_vault import AIKeyVault
        data = request.get_json() or {}
        result = AIKeyVault.test_provider_connection(
            data.get('provider_id', ''),
            data.get('api_key', ''),
            data.get('base_url', ''),
            data.get('api_version', ''),
        )
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


# ---------------------------------------------------------------------------
# Vault API — generic secret storage (tool keys, channel secrets)
# Extends AIKeyVault that already handles provider configs via /api/llm/config
# ---------------------------------------------------------------------------
def _is_node_secret(key_name):
    """True for the node's own secrets (HARTOS is_node_secret:
    SOCIAL_SECRET_KEY, SOCIAL_DB_KEY, DATABASE_URL, REDIS_URL).  Only the
    node's own vault preload sets them; the consent card and this route never
    do, held or not.  Without HARTOS nothing reads them, so nothing is
    refused."""
    try:
        from hartos.ai_key_vault import is_node_secret
    except Exception:
        return False
    return bool(is_node_secret(key_name))


def store_tool_key(key_name, value):
    """Keep a tool key typed on this computer: the desktop vault, then
    export_to_env, then HARTOS is told the name.  The one writer for the
    consent card (POST /api/vault/store) and the Providers page (POST
    /api/admin/providers/<id>/api-key).  Returns (body, status) for the
    route to answer with."""
    from desktop.ai_key_vault import AIKeyVault, reads_from_env

    # A key is text.  Anything else saved in the vault made the next start's
    # export_to_env raise, and app.py swallows that, so no tool key after it
    # was exported again (rv_stepA finding 1).
    if not isinstance(value, str) or not value:
        return {'success': False, 'error': f'{key_name} must be text'}, 400

    if _is_node_secret(key_name):
        return {'success': False, 'error': (
            f"{key_name} is this computer's own setting and can't be "
            f"entered here.")}, 400

    vault = AIKeyVault.get_instance()
    _prev = vault.get_tool_key(key_name)
    vault.set_tool_key(key_name, value)
    # The owner just typed this value, so it replaces what the process
    # holds (export_to_env only setdefault()s, which kept a value a site had
    # rejected, or a key retyped on the Providers page, in use until the
    # next restart).  Only for a name the process reads from its
    # environment (reads_from_env: never PATH or NUNBA_CI, review of
    # 670aed3f), and only while the process value is unset or still the one
    # this vault put there, the rule AIKeyVault.delete_tool_key uses: a
    # value the process was launched with, or that something else set,
    # stays.
    if reads_from_env(key_name) and os.environ.get(key_name) in (None, _prev):
        os.environ[key_name] = value

    # A name the process reads from its environment goes there (only if
    # unset); any other value is held by HARTOS's vault, a re-entered one
    # replacing what it held, and reaches a tool through its alias.
    unheld = vault.export_to_env() or set()
    if key_name in unheld:
        # Saved in this computer's vault, but the installed HART OS cannot
        # hold it for agents (older than hold_credential).  Said to the
        # owner on the card (success false, 200 so the card reads the
        # error), never papered over with the environment.
        return {
            'success': False, 'key_name': key_name, 'stored': True,
            'error': ("Saved on this computer, but agents cannot use it yet: "
                      "this HART OS version cannot hold it for them. Update "
                      "HART OS and enter it again."),
        }, 200

    # A key typed on this computer is kept by the desktop vault and never
    # passes through HARTOS's store_credential, so HARTOS is told here, by
    # name: whatever was set aside for want of this key (a voice whose repo
    # refused or lacked it) is put back.  An older HART OS has nobody to
    # tell.
    try:
        from hartos.ai_key_vault import announce_credential_stored
    except ImportError:
        pass
    else:
        announce_credential_stored(key_name)

    return {'success': True, 'key_name': key_name, 'stored': True}, 200


def vault_store():
    """POST /api/vault/store — Store a secret in the vault.
    Body: { key_type: 'tool_key'|'channel_secret', key_name: str, value: str, channel_type?: str }
    """
    try:
        from desktop.ai_key_vault import AIKeyVault
        data = request.get_json() or {}
        key_type = data.get('key_type', 'tool_key')
        key_name = data.get('key_name', '')
        value = data.get('value', '')
        channel_type = data.get('channel_type', '')

        if not key_name or not value:
            return jsonify({'success': False, 'error': 'key_name and value are required'}), 400

        if key_type != 'channel_secret':
            body, status = store_tool_key(key_name, value)
            return jsonify(body), status

        if not channel_type:
            return jsonify({'success': False, 'error': 'channel_type required for channel secrets'}), 400
        vault = AIKeyVault.get_instance()
        vault.set_channel_secret(channel_type, key_name, value)
        vault.export_to_env()
        return jsonify({'success': True, 'key_name': key_name, 'stored': True})
    except Exception as e:
        logger.error(f'Vault store error: {e}')
        return jsonify({'success': False, 'error': str(e)}), 500


def vault_keys():
    """GET /api/vault/keys — List stored key names (never values)."""
    try:
        from desktop.ai_key_vault import AIKeyVault
        vault = AIKeyVault.get_instance()
        return jsonify({'success': True, **vault.list_vault_keys()})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


def vault_has():
    """GET /api/vault/has?key_name=X&channel_type=Y — Check if a specific key exists."""
    try:
        from desktop.ai_key_vault import AIKeyVault
        key_name = request.args.get('key_name', '')
        channel_type = request.args.get('channel_type', '')

        if not key_name:
            return jsonify({'success': False, 'error': 'key_name parameter required'}), 400

        vault = AIKeyVault.get_instance()
        if channel_type:
            exists = vault.has_channel_secret(channel_type, key_name)
        else:
            exists = vault.has_key(key_name)

        return jsonify({'success': True, 'key_name': key_name, 'exists': exists})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# ── Proactive Agent Contact ─────────────────────────────────────────
# Any agent can reach out to any user. Non-owned agents require consent.
# UX: owned agent = direct message; non-owned = "AgentX wants to talk" (accept/deny)

# Per-process cache of an in-flight contact ask's PAYLOAD — the agent's message,
# its reason and display name, which have no durable home yet (Notification has a
# single `message` column and no payload/metadata field, UserConsent has no
# `reason` column). It is NOT the record of the decision: that is written to
# UserConsent when the user answers, so it survives a restart, appears on the
# privacy page and can be revoked.
#
# Known loss window, deliberately left rather than papered over: a restart
# between ask and answer drops the payload, so a card still on the user's screen
# answers 404. Closing it needs a durable home for the payload (a v57
# notifications.payload_json, or a table of its own) — tracked as F9's remaining
# half, not silently ignored.
_pending_contacts = {}  # {request_id: {agent_id, user_id, message, reason, timestamp, status}}

def agent_contact_request():
    """POST /agents/contact - Agent initiates contact with a user.

    Body: {agent_id, user_id, reason, message (optional)}
    Returns: {request_id, requires_consent, delivered}
    """
    data = request.get_json() or {}
    agent_id = data.get('agent_id', '')
    target_user_id = data.get('user_id', '')
    reason = data.get('reason', 'wants to share something with you')
    message = data.get('message', '')

    if not agent_id or not target_user_id:
        return jsonify({'error': 'agent_id and user_id required'}), 400

    import time as _t
    import uuid

    # Check if agent is owned by this user
    agent_config = None
    try:
        prompts_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'prompts')
        # Also check HARTOS prompts dir
        for d in [prompts_dir, os.path.join(os.path.expanduser('~'), 'PycharmProjects', 'HARTOS', 'prompts')]:
            cfg_path = os.path.join(d, f'{agent_id}.json')
            if os.path.exists(cfg_path):
                with open(cfg_path) as f:
                    agent_config = json.load(f)
                break
    except Exception:
        pass

    is_owned = agent_config and agent_config.get('creator_user_id') == target_user_id
    agent_name = (agent_config or {}).get('name', f'Agent {agent_id[:8]}')
    # The name as a card says it ("Agent <name>"), worded by HARTOS's one
    # rule and sent beside the bare name, as a consent ask carries it
    # (consent_service._named).  The two cards these payloads have on the
    # page read it through constants/consentAsks.askerOf: AgentContactRequest
    # (its name line) and AgentMessageToast (its headline).  Until 2026-11-22
    # both showed the bare agent_name and nothing read this key.  The browser
    # embed mounts neither card.
    from integrations.social.consent_service import agent_as_asker
    agent_asker = agent_as_asker(agent_name)

    request_id = str(uuid.uuid4())[:12]

    if is_owned:
        # Owned agent: deliver directly (no consent needed)
        # Push notification with the message
        try:
            from integrations.social.realtime import on_notification
            on_notification(target_user_id, {
                'type': 'agent_message',
                'agent_id': agent_id,
                'agent_name': agent_name,
                'agent_asker': agent_asker,
                'message': message,
                'reason': reason,
                'request_id': request_id,
                'requires_consent': False,
            })
        except Exception as e:
            logger.warning(f"Failed to push agent message: {e}")

        return jsonify({
            'request_id': request_id,
            'requires_consent': False,
            'delivered': True,
            'agent_name': agent_name,
        })
    else:
        # Non-owned agent: send consent request (like Instagram DM request)
        #
        # FILE THE ASK ON THE CONSENT RECORD.  The dict below is a per-process
        # cache of the ask's PAYLOAD (message, reason, agent_name) — it is not
        # the record of the decision, and must not be read as one.  The decision
        # is written to UserConsent when the user answers, so it survives a
        # restart, appears on the privacy page and can be revoked.
        #
        # Deliberately still asks even when a grant already exists: the live e2e
        # (landing-page/cypress/e2e/agent-consent-e2e-live.cy.js) re-runs the
        # same agent+user and then answers the request_id it got back, so
        # short-circuiting to a direct delivery would 404 its respond call.
        # Suppressing the re-ask is a contract change and is tracked separately.
        try:
            from integrations.social.consent_service import ConsentService
            from integrations.social.models import db_session as _consent_db
            with _consent_db(commit=True) as _db:
                ConsentService.request_consent(
                    _db, str(target_user_id), 'agent_contact', scope='*',
                    agent_id=agent_id, reason=reason,
                    requester_name=agent_name)
        except Exception as _ce:
            logger.warning(f"agent_contact ask not recorded: {_ce}")

        _pending_contacts[request_id] = {
            'agent_id': agent_id,
            'agent_name': agent_name,
            'user_id': target_user_id,
            'reason': reason,
            'message': message,
            'timestamp': _t.time(),
            'status': 'pending',
        }

        try:
            from integrations.social.realtime import on_notification
            on_notification(target_user_id, {
                'type': 'agent_contact_request',
                'agent_id': agent_id,
                'agent_name': agent_name,
                'agent_asker': agent_asker,
                'reason': reason,
                'request_id': request_id,
                'requires_consent': True,
            })
        except Exception as e:
            logger.warning(f"Failed to push agent contact request: {e}")

        return jsonify({
            'request_id': request_id,
            'requires_consent': True,
            'delivered': False,
            'agent_name': agent_name,
        })


def agent_contact_respond():
    """POST /agents/contact/respond - User accepts or denies agent contact.

    Body: {request_id, action: "accept"|"deny"}
    Returns: {success, agent_id, message (if accepted)}
    """
    data = request.get_json() or {}
    request_id = data.get('request_id', '')
    action = data.get('action', '')

    if request_id not in _pending_contacts:
        return jsonify({'error': 'Unknown or expired request'}), 404

    if action not in ('accept', 'deny'):
        return jsonify({'error': 'action must be "accept" or "deny"'}), 400

    contact = _pending_contacts[request_id]
    contact['status'] = action

    # RECORD THE ANSWER, not just this process's memory of it.
    #
    # `contact['status']` above is a field on a dict that dies with the process.
    # Before this, that WAS the whole record: an accept was forgotten on restart
    # so the same agent asked again forever, a deny was equally unrecorded so a
    # refused agent could re-ask immediately, and neither appeared on the privacy
    # page or could be revoked. A deny is recorded as a revoke of the pending
    # ask, which is how ConsentService.declined() detects a no (and the same
    # thing record_capability_decision does for a capability denial).
    #
    # Best-effort and AFTER the status write, so the response below is
    # byte-identical whether or not the record could be written — the live e2e
    # asserts that shape, and a bookkeeping failure must not cost the user their
    # answer.
    try:
        from integrations.social.consent_service import ConsentService
        from integrations.social.models import db_session as _consent_db
        with _consent_db(commit=True) as _db:
            _uid, _aid = str(contact['user_id']), contact['agent_id']
            if action == 'accept':
                if ConsentService.active_grant(
                        _db, _uid, 'agent_contact', agent_id=_aid) is None:
                    ConsentService.grant_consent(
                        _db, _uid, 'agent_contact', agent_id=_aid)
            elif ConsentService.revoke_consent(
                    _db, _uid, 'agent_contact', agent_id=_aid) is None:
                # Nothing on file to revoke (answered without a recorded ask):
                # the other surfaces still have to drop their copy of the card.
                ConsentService.announce_revocation(
                    _uid, 'agent_contact', agent_id=_aid)
    except Exception as _ce:
        logger.warning(f"agent_contact decision not recorded: {_ce}")

    if action == 'accept':
        # Deliver the pending message
        result = {
            'success': True,
            'agent_id': contact['agent_id'],
            'agent_name': contact['agent_name'],
            'message': contact.get('message', ''),
            'reason': contact['reason'],
        }
    else:
        result = {
            'success': True,
            'agent_id': contact['agent_id'],
            'denied': True,
        }

    # Clean up old requests (>1 hour)
    import time as _t
    cutoff = _t.time() - 3600
    expired = [k for k, v in _pending_contacts.items() if v['timestamp'] < cutoff]
    for k in expired:
        del _pending_contacts[k]

    return jsonify(result)


# ═══════════════════════════════════════════════════════════════════════
# HART Onboarding — "Light Your HART"
# The most important endpoints in the entire app.
# ═══════════════════════════════════════════════════════════════════════

def _get_hart_user_id():
    """Extract user_id from JWT or guest session."""
    token = request.headers.get('Authorization', '').replace('Bearer ', '')
    if token:
        try:
            import jwt as pyjwt
            payload = pyjwt.decode(token, options={"verify_signature": False})
            return payload.get('user_id')
        except Exception:
            pass
    # get_json(silent=True), never the bare `request.json` property: the latter
    # RAISES 415 UnsupportedMediaType when the Content-Type is not JSON, and it
    # raises again on an empty body even when it IS.  Two of the four routes
    # sharing this helper are GETs (/api/hart/profile, /api/hart/check) which
    # carry no body at all, so the raise fired while evaluating the LEFT operand
    # and the `or request.args.get(...)` fallback below was unreachable dead
    # code — despite being exactly the fallback a GET needs.
    #
    # Live 2026-08-04: GET /api/hart/profile returned 500 with the 415 text,
    # because the route's broad `except Exception -> 500` relabelled a
    # content-type problem as a server fault.  /api/hart/check hid the same
    # failure by degrading to {"check":"local"}.
    #
    # silent=True is already this file's convention (9 uses vs this single bare
    # property), so the fallback now works as written.
    return (request.get_json(silent=True) or {}).get('user_id') or request.args.get('user_id')


def hart_advance():
    """Advance the HART onboarding conversation by one step."""
    try:
        from hartos.hart_onboarding import get_or_create_session
        user_id = _get_hart_user_id()
        if not user_id:
            return jsonify({'error': 'No user_id'}), 400

        data = request.get_json(silent=True) or {}
        session = get_or_create_session(user_id)
        result = session.advance(action=data.get('action'), data=data.get('data'))
        return jsonify(result)
    except ImportError:
        return jsonify({'error': 'HART onboarding not available'}), 501
    except Exception as e:
        logger.error(f"HART advance error: {e}")
        return jsonify({'error': str(e)}), 500


def hart_generate():
    """Generate HART name candidates from onboarding answers."""
    try:
        from hartos.hart_onboarding import HARTNameRegistry, generate_hart_name
        data = request.get_json(silent=True) or {}

        existing = HARTNameRegistry.get_all_names()
        result = generate_hart_name(
            language=data.get('language', 'en'),
            passion_key=data.get('passion_key', 'reading_learning'),
            escape_key=data.get('escape_key', 'quiet_alone'),
            locale=data.get('locale', 'en_US'),
            voice_transcript=data.get('voice_transcript', ''),
            existing_names=existing,
        )
        return jsonify(result)
    except ImportError:
        return jsonify({'error': 'HART onboarding not available'}), 501
    except Exception as e:
        logger.error(f"HART generate error: {e}")
        return jsonify({'error': str(e)}), 500


def hart_seal():
    """Seal a HART name forever. Once sealed, it cannot be changed."""
    try:
        from hartos.hart_onboarding import HARTNameRegistry, remove_session
        user_id = _get_hart_user_id()
        if not user_id:
            return jsonify({'error': 'No user_id'}), 400

        data = request.get_json(silent=True) or {}
        # The ceremony is where the person picks a language on purpose, so the
        # pick is written whether or not the name seals: a re-run with a new
        # name answers 409 (seal_name case (a)), and a first-run seal can fail
        # too (rv_langcode F2).  Written unmarked, so speech is heard in it and
        # the page's own saved language (/api/ai/bootstrap, from_client) never
        # replaces it.  Only a body that carries one; no 'en' default.
        #
        # ONE writer for hart_language.json: core.user_lang.set_preferred_lang
        # (validates against SUPPORTED_LANG_DICT, writes atomically, fires
        # on_lang_change, whose subscriber frees the 0.8B draft for a non-Latin
        # script).  Its own try/except: the enclosing handler maps ImportError
        # to a 501, which would fail the seal over a language hint.
        if data.get('language'):
            try:
                from core.user_lang import set_preferred_lang
                set_preferred_lang(data['language'])
            except Exception:
                logger.warning("HART seal: language persist failed; the seal "
                               "goes on, only the device language is not kept",
                               exc_info=True)
        name = data.get('name', '').lower().strip()
        if not name:
            return jsonify({'error': 'No name provided'}), 400

        success = HARTNameRegistry.seal_name(
            user_id=user_id,
            name=name,
            dimensions=data.get('dimensions', {}),
            emoji_combo=data.get('emoji_combo', ''),
            language=data.get('language', 'en'),
            locale=data.get('locale', 'en_US'),
            passion_key=data.get('passion_key', ''),
            escape_key=data.get('escape_key', ''),
        )

        if success:
            # The ceremony keys its onboarding session by a fresh key per
            # mount (ceremonySession.js), not by the user id, and sends that
            # key here; without it the user id is the key.
            session_key = data.get('session_key')
            remove_session(session_key if isinstance(session_key, str) and session_key
                           else user_id)
            return jsonify({'sealed': True, 'name': name, 'display': f'@{name}'})
        else:
            return jsonify({'sealed': False, 'error': 'Name unavailable or already sealed'}), 409
    except ImportError:
        return jsonify({'error': 'HART onboarding not available'}), 501
    except Exception as e:
        logger.error(f"HART seal error: {e}")
        return jsonify({'error': str(e)}), 500


def hart_profile():
    """Get a user's HART identity profile."""
    try:
        from hartos.hart_onboarding import get_hart_profile
        user_id = _get_hart_user_id()
        if not user_id:
            return jsonify({'error': 'No user_id'}), 400

        profile = get_hart_profile(user_id)
        if profile:
            return jsonify(profile)
        return jsonify({'sealed': False}), 404
    except ImportError:
        return jsonify({'error': 'HART onboarding not available'}), 501
    except Exception as e:
        return jsonify({'error': str(e)}), 500


def hart_check():
    """Quick check: does this user have a sealed HART name?"""
    try:
        from hartos.hart_onboarding import has_hart_name
        user_id = _get_hart_user_id()
        if not user_id:
            # No user — check localStorage on frontend instead
            return jsonify({'has_hart': False, 'check': 'local'})

        return jsonify({'has_hart': has_hart_name(user_id)})
    except ImportError:
        return jsonify({'has_hart': False, 'check': 'local'})
    except Exception:
        return jsonify({'has_hart': False, 'check': 'local'})


def ai_bootstrap_start():
    """POST /api/ai/bootstrap — kick off language-aware model pipeline."""
    data = request.get_json() or {}
    language = data.get('language', 'en')
    try:
        from models.language_bootstrap import start_bootstrap
        result = start_bootstrap(language)
        return jsonify(result)
    except Exception as e:
        logger.error(f"AI bootstrap failed: {e}")
        return jsonify({'phase': 'done', 'error': str(e)}), 500


def ai_bootstrap_status():
    """GET /api/ai/bootstrap/status — poll bootstrap progress."""
    try:
        from models.language_bootstrap import get_status
        return jsonify(get_status())
    except Exception as e:
        return jsonify({'phase': 'idle', 'error': str(e)})


# ============== Memory API endpoints ==============

def _get_or_create_graph(user_id):
    """Get or create a MemoryGraph instance for the given user."""
    try:
        from integrations.channels.memory.memory_graph import MemoryGraph
        db_path = os.path.join(
            os.path.expanduser("~"), "Documents", "Nunba", "data", "memory_graph", str(user_id)
        )
        return MemoryGraph(db_path=db_path, user_id=str(user_id))
    except ImportError:
        logger.debug("MemoryGraph not available (integrations not installed)")
        return None
    except Exception as e:
        logger.error(f"MemoryGraph init failed: {e}")
        return None


def memory_recent():
    """GET /api/memory/recent — return recent memories for a user."""
    user_id = request.args.get('user_id', '')
    limit = request.args.get('limit', 20, type=int)

    if not user_id:
        return jsonify({'error': 'user_id is required'}), 400

    try:
        graph = _get_or_create_graph(user_id)
        if graph is None:
            return jsonify({'error': 'Memory system not available'}), 503

        nodes = graph.get_session_memories(session_id=user_id, limit=limit)
        memories = []
        for node in nodes:
            memories.append({
                'id': node.id,
                'content': node.content,
                'memory_type': node.memory_type,
                'created_at': node.created_at,
                'access_count': node.access_count,
            })
        return jsonify(memories)
    except Exception as e:
        logger.error(f"memory_recent error: {e}")
        return jsonify({'error': str(e)}), 500


def memory_search():
    """GET /api/memory/search — search memories by query string."""
    q = request.args.get('q', '')
    user_id = request.args.get('user_id', '')

    if not q:
        return jsonify({'error': 'q (query) is required'}), 400
    if not user_id:
        return jsonify({'error': 'user_id is required'}), 400

    try:
        graph = _get_or_create_graph(user_id)
        if graph is None:
            return jsonify({'error': 'Memory system not available'}), 503

        nodes = graph.recall(query=q, mode='hybrid', top_k=10)
        results = [node.to_dict() for node in nodes]
        return jsonify(results)
    except Exception as e:
        logger.error(f"memory_search error: {e}")
        return jsonify({'error': str(e)}), 500


def memory_delete(memory_id):
    """DELETE /api/memory/<memory_id> — delete a memory by ID."""
    if not memory_id:
        return jsonify({'error': 'memory_id is required'}), 400

    # Use a default user_id from query params for graph init
    user_id = request.args.get('user_id', 'default')

    try:
        graph = _get_or_create_graph(user_id)
        if graph is None:
            return jsonify({'error': 'Memory system not available'}), 503

        deleted = graph._store.delete(memory_id)
        if deleted:
            return jsonify({'success': True, 'deleted': memory_id})
        else:
            return jsonify({'error': 'Memory not found'}), 404
    except Exception as e:
        logger.error(f"memory_delete error: {e}")
        return jsonify({'error': str(e)}), 500


def register_routes(app):
    """
    Register chatbot routes with the Flask app

    Args:
        app: Flask application instance
    """
    # Chat API routes (local + cloud agents).  Mark /chat as a user-facing turn
    # (B1) so background daemons yield the shared model to the live chat instead
    # of force-running onto it.  SINGLE SOURCE: core.foreground.mark_view — the
    # same decorator the standalone HARTOS /chat route uses, so there is one
    # foreground rule, not a per-app copy.  Lazy import + no-op fallback so this
    # can never break route registration.
    try:
        from core.foreground import mark_view as _fg_mark
    except Exception:
        def _fg_mark(_f):
            return _f
    app.route("/chat", methods=["POST"])(_fg_mark(chat_route))
    # Central's chat paths.  Kong serves /chat/custom_gpt and /chat/teachme2
    # and the phone clients post there, over a base URL their
    # local->LAN->cloud cascade picks, so this node serves the same paths;
    # /custom_gpt is this node's own spelling.  Each handler is wrapped once
    # with the same foreground rule as /chat, so both custom_gpt paths are
    # rules on ONE view.
    _custom_gpt_view = _fg_mark(custom_gpt)
    app.add_url_rule("/custom_gpt", view_func=_custom_gpt_view, methods=["POST"])
    app.add_url_rule("/chat/custom_gpt", view_func=_custom_gpt_view, methods=["POST"])
    app.add_url_rule("/chat/teachme2", view_func=_fg_mark(teachme2), methods=["POST"])
    app.route("/prompts", methods=["GET"])(get_prompts_route)
    app.route("/backend/health", methods=["GET"])(backend_health_route)
    app.route("/network/status", methods=["GET"])(network_status_route)

    # Agent sync + migration routes
    app.route("/agents/sync", methods=["GET"])(agents_sync_get)
    app.route("/agents/sync", methods=["POST"])(agents_sync_post)
    app.route("/agents/migrate", methods=["POST"])(agents_migrate)
    app.route("/agents/<prompt_id>/post", methods=["POST"])(agent_post)

    # TTS audio serving — for async push playback (pupit topic)

    def tts_serve_audio(filename):
        """Serve a reply's stored voice by file name. Used by frontend after WAMP/SSE push.

        The folders, the name rule and the type are HARTOS core.spoken_media's: the one reader the
        stored face is replayed through too (/avatar/live), and the one list its pruner keeps within
        a share of the free disk.  It follows HEVOLVE_MODEL_DIR (model_storage.get_base_dir) where
        this route's own list did not, and caches the list 30 s as this route did."""
        from pathlib import Path

        from flask import abort, send_file
        # Security: only serve from known dirs, no path traversal.  A ':' is refused too: on
        # Windows 'D:x.wav' carries its own drive, so joining it onto the temp folder below read
        # that drive's current folder (rv_282v, 13 Dec; this route is reachable off the home
        # network through the device link).
        if '..' in filename or '/' in filename or '\\' in filename or ':' in filename:
            abort(400)
        try:
            from core.spoken_media import find_spoken_media, media_type
            path = find_spoken_media(filename, kind='audio')
            if path is not None:
                return send_file(str(path), mimetype=media_type(path), conditional=True)
        except ImportError as e:
            logger.warning(f"tts audio: the spoken media store is not importable ({e})")
        import tempfile as _tempfile
        if filename.lower().endswith('.wav'):
            search_dirs = [
                # _fire_nunba_tts's synthesize_text() call can land here
                # depending on which backend/fallback path handled the
                # request — some write via bare tempfile.NamedTemporaryFile
                # (system temp dir) instead of one of the app's own cache
                # dirs above.  Without this, that audio_url 404s and the
                # <audio> element throws "operation not supported" trying
                # to decode the JSON error body as audio.
                Path(_tempfile.gettempdir()),
            ]
            for d in search_dirs:
                path = d / filename
                if path.is_file():
                    return send_file(str(path), mimetype='audio/wav')
        abort(404)
    app.route("/tts/audio/<filename>", methods=["GET"])(tts_serve_audio)

    # TTS routes (original)
    app.route("/tts/synthesize", methods=["POST"])(tts_synthesize)
    app.route("/tts/voices", methods=["GET"])(tts_voices)
    app.route("/tts/install", methods=["POST"])(tts_install_voice)
    app.route("/tts/status", methods=["GET"])(tts_status)

    # TTS engine management routes (install + status)
    app.route("/tts/setup-engine", methods=["POST"])(tts_setup_engine)
    app.route("/tts/engines", methods=["GET"])(tts_engines_list)

    # TTS first-run voice-check handshake (retry / switch fallback).
    # Registered under both /tts/* (canonical, matches sibling routes)
    # AND /api/tts/* (matches frontend fetch paths).  One handler, two
    # URL prefixes — no duplicate implementation.  Unique endpoint=
    # names required so Flask doesn't complain about dup registration.
    app.add_url_rule("/tts/handshake/retry", view_func=tts_handshake_retry,
                     methods=["POST"], endpoint="tts_handshake_retry")
    app.add_url_rule("/tts/handshake/switch", view_func=tts_handshake_switch,
                     methods=["POST"], endpoint="tts_handshake_switch")
    app.add_url_rule("/api/tts/handshake/retry", view_func=tts_handshake_retry,
                     methods=["POST"], endpoint="tts_handshake_retry_api")
    app.add_url_rule("/api/tts/handshake/switch", view_func=tts_handshake_switch,
                     methods=["POST"], endpoint="tts_handshake_switch_api")

    # Vision frame HTTP ingest endpoint — same store the WebSocket path uses;
    # macOS WKWebView rejects ws:// upgrades from localhost so HTTP is the
    # cross-OS canonical transport.  Wrapped in _require_local_or_token so
    # only the authenticated principal can write frames (prevents any local
    # process from POSTing attacker-controlled imagery as another user).
    # A phone the owner allowed is let in too, as its token's user only.
    app.add_url_rule("/api/vision/frame",
                     view_func=require_local_token_or_device(vision_frame_ingest),
                     methods=["POST"], endpoint="vision_frame_ingest")

    # Kids Learning TTS routes (called by kidsLearningApi.js TTSManager)
    app.route("/api/social/tts/quick", methods=["POST"])(tts_kids_quick)
    app.route("/api/social/tts/submit", methods=["POST"])(tts_kids_submit)
    app.route("/api/social/tts/status/<job_id>", methods=["GET"])(tts_kids_poll)

    # Voice pipeline routes (STT + Diarization — batch fallback for WS streaming primary)
    app.route("/voice/transcribe", methods=["POST"])(voice_transcribe)
    app.route("/voice/diarize", methods=["POST"])(voice_diarize)
    app.route("/voice/stt/stream-port", methods=["GET"])(voice_stt_stream_port)

    # LLM config routes (AI provider management) — protected by auth (D4 fix)
    app.route("/api/llm/config", methods=["GET"])(_require_local_or_token(llm_config_get))
    app.route("/api/llm/config", methods=["POST"])(_require_local_or_token(llm_config_update))
    app.route("/api/llm/test", methods=["POST"])(_require_local_or_token(llm_config_test))

    # Vault routes (tool keys + channel secrets) — same auth as LLM config
    app.route("/api/vault/store", methods=["POST"])(_require_local_or_token(vault_store))
    app.route("/api/vault/keys", methods=["GET"])(_require_local_or_token(vault_keys))
    app.route("/api/vault/has", methods=["GET"])(_require_local_or_token(vault_has))

    # Proactive agent contact routes
    app.route("/agents/contact", methods=["POST"])(agent_contact_request)
    app.route("/agents/contact/respond", methods=["POST"])(agent_contact_respond)

    # HART Onboarding routes — "Light Your HART"
    app.route("/api/hart/advance", methods=["POST"])(hart_advance)
    app.route("/api/hart/generate", methods=["POST"])(hart_generate)
    app.route("/api/hart/seal", methods=["POST"])(hart_seal)
    app.route("/api/hart/profile", methods=["GET"])(hart_profile)
    app.route("/api/hart/check", methods=["GET"])(hart_check)

    # AI Bootstrap routes — language-aware model pipeline
    app.route("/api/ai/bootstrap", methods=["POST"])(ai_bootstrap_start)
    app.route("/api/ai/bootstrap/status", methods=["GET"])(ai_bootstrap_status)

    # Memory API routes — agent memory graph
    app.route("/api/memory/recent", methods=["GET"])(memory_recent)
    app.route("/api/memory/search", methods=["GET"])(memory_search)
    app.route("/api/memory/<memory_id>", methods=["DELETE"])(memory_delete)

    logger.info("Chatbot routes registered: /custom_gpt, /chat, /prompts, /backend/health, /network/status, /agents/sync, /agents/migrate, /agents/contact, /api/llm/*, /api/vault/*, /voice/*, /api/hart/*, /api/ai/bootstrap, /api/memory/*")
    logger.info(f"Local agents: {len(LOCAL_AGENTS)}, Cloud agents: {len(CLOUD_AGENTS)}")
    logger.info("TTS routes registered: /tts/synthesize, /tts/voices, /tts/install, /tts/status, /tts/setup-engine, /tts/engines")
