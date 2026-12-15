/**
 * NunbaChatProvider - Context + state for the floating Nunba chat widget.
 *
 * Wires to the EXISTING chatApi (Flask :5000 /chat) and useTTS hook.
 * Does NOT import Demopage — lightweight direct API calls only.
 */

import {steerError} from '../../../../constants/steerOutcome';
import {useSocial} from '../../../../contexts/SocialContext';
import useAuthSession from '../../../../hooks/useAuthSession';
import {useConsentedCameraStream} from '../../../../hooks/useCameraConsent';
import useComputerActivity from '../../../../hooks/useComputerActivity';
import {useTTS} from '../../../../hooks/useTTS';
import realtimeService, {
  isRemoteChatTurn,
  subscribeChatNew,
} from '../../../../services/realtimeService';
import {chatApi, dashboardApi} from '../../../../services/socialApi';
import {getTtsAudioElement} from '../../../../services/ttsAudioElement';
import {playTtsClip} from '../../../../services/ttsClipPlayer';
import {
  classifyError,
  getBackoff,
  makeMsgId,
  rememberOwnTurn,
  retryingText,
} from '../../../../utils/chatRetry';
import {getStableDeviceIdOnce} from '../../../../utils/deviceId';
import {rememberServerPromptId} from '../../../../utils/promptId';
import {
  initialTtsEnabled,
  shouldPlayPushedClip,
} from '../../../../utils/ttsGuards';

import React, {
  createContext,
  useContext,
  useState,
  useCallback,
  useRef,
  useEffect,
} from 'react';
import {v4 as uuidv4} from 'uuid';

const NunbaChatContext = createContext(null);

export function useNunbaChat() {
  const ctx = useContext(NunbaChatContext);
  if (!ctx) throw new Error('useNunbaChat must be inside NunbaChatProvider');
  return ctx;
}

/* ── Diverse avatar palette — seeded by agent name ── */
const AVATAR_PALETTES = [
  {bg: '#8B5E3C', accent: '#FFD8B1'}, // warm brown
  {bg: '#6C63FF', accent: '#C5C1FF'}, // aspiration violet
  {bg: '#D4A373', accent: '#FEFAE0'}, // golden tan
  {bg: '#2D6A4F', accent: '#B7E4C7'}, // forest green
  {bg: '#E76F51', accent: '#FFDDD2'}, // terracotta
  {bg: '#264653', accent: '#A8DADC'}, // deep teal
  {bg: '#F4A261', accent: '#FFF1DB'}, // amber
  {bg: '#7B2CBF', accent: '#E0AAFF'}, // royal purple
  {bg: '#D62828', accent: '#FFCCD5'}, // crimson
  {bg: '#023E8A', accent: '#90E0EF'}, // navy
  {bg: '#BC6C25', accent: '#DDA15E'}, // sienna
  {bg: '#606C38', accent: '#FEFAE0'}, // olive
];

/** Deterministic palette from agent name/id */
export function getAgentPalette(seed) {
  if (!seed) return AVATAR_PALETTES[0];
  let hash = 0;
  for (let i = 0; i < seed.length; i++)
    hash = ((hash << 5) - hash + seed.charCodeAt(i)) | 0;
  return AVATAR_PALETTES[Math.abs(hash) % AVATAR_PALETTES.length];
}

// Storage key scoped to (userId, agentId) so guest vs logged-in +
// multiple users on the same machine don't bleed conversation state
// into each other.  Guest falls back to 'guest' namespace, which
// persists across webview close+reopen for same-machine users.
const STORAGE_KEY = (userId, agentId) =>
  `nunba_chat_${userId || 'guest'}_${agentId || 'default'}`;
const MAX_STORED = 50;

// One-shot migration for users upgrading from the old single-key scheme
// (`nunba_chat_<agentId>`) — copy old value into the new (guest, agentId)
// bucket so existing conversations aren't lost.  Runs idempotently.
function _migrateLegacyKeys() {
  try {
    if (localStorage.getItem('nunba_chat_migrated_v2')) return;
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      if (!k || !k.startsWith('nunba_chat_')) continue;
      if (k.startsWith('nunba_chat_guest_')) continue;
      // Already new-scheme keys contain two underscores after 'nunba_chat_'
      const rest = k.slice('nunba_chat_'.length);
      if (rest.includes('_')) continue;
      const newKey = `nunba_chat_guest_${rest || 'default'}`;
      if (!localStorage.getItem(newKey)) {
        localStorage.setItem(newKey, localStorage.getItem(k));
      }
    }
    localStorage.setItem('nunba_chat_migrated_v2', '1');
  } catch {
    /* quota / access */
  }
}

/**
 * One-shot migration for the hardware-derived guest_id upgrade.
 *
 * Before this change the guest user_id was either a random UUID (minted
 * by OtpAuthModal on first boot) or the literal 'guest'.  Storage
 * buckets were keyed by that ephemeral id.  After the upgrade the
 * canonical guest id is `window.__NUNBA_GUEST_ID__` (hardware-derived,
 * stable across reinstalls).  We copy every `nunba_chat_<oldId>_*`
 * bucket to `nunba_chat_<newId>_*` so the user's conversations are
 * reachable under the new id.
 *
 * Runs ONCE per (oldId → newId) pair; idempotent.
 */
function _migrateToHardwareGuestId(newGuestId) {
  if (!newGuestId) return;
  try {
    const breadcrumbKey = `nunba_chat_migrated_hw_${newGuestId}`;
    if (localStorage.getItem(breadcrumbKey)) return;
    const oldId = localStorage.getItem('guest_user_id');
    // Nothing to migrate if there was no prior guest id, or if we're
    // already using the hardware-derived id (handled by
    // populate-from-global below).
    if (!oldId || oldId === newGuestId) {
      localStorage.setItem(breadcrumbKey, '1');
      return;
    }
    const prefixOld = `nunba_chat_${oldId}_`;
    const prefixNew = `nunba_chat_${newGuestId}_`;
    const moves = [];
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      if (!k || !k.startsWith(prefixOld)) continue;
      moves.push(k);
    }
    for (const k of moves) {
      const newKey = prefixNew + k.slice(prefixOld.length);
      if (!localStorage.getItem(newKey)) {
        const val = localStorage.getItem(k);
        if (val != null) localStorage.setItem(newKey, val);
      }
    }
    localStorage.setItem(breadcrumbKey, '1');
  } catch {
    /* quota / access */
  }
}

/**
 * Resolve the canonical guest_id for this install, preferring (in
 * order): existing localStorage entry, Flask-injected global, 'guest'.
 *
 * Also lazily populates `guest_user_id` in localStorage from the
 * injected global the FIRST time we see it, so downstream code that
 * still reads `localStorage.getItem('guest_user_id')` (e.g. legacy
 * Demopage paths, Cypress fixtures) keeps working.
 */
function _resolveGuestId() {
  try {
    const injected =
      (typeof window !== 'undefined' && window.__NUNBA_GUEST_ID__) || null;
    let stored = null;
    try {
      stored = localStorage.getItem('guest_user_id');
    } catch {
      stored = null;
    }
    // Prefer injected (hardware-stable) if localStorage was wiped.
    if (!stored && injected) {
      try {
        localStorage.setItem('guest_user_id', injected);
      } catch {
        /* quota */
      }
      return injected;
    }
    return stored || injected || null;
  } catch {
    return null;
  }
}

function loadMessages(userId, agentId) {
  try {
    _migrateLegacyKeys();
    const raw = localStorage.getItem(STORAGE_KEY(userId, agentId));
    if (!raw) return [];
    const msgs = JSON.parse(raw);
    // Clean up stale in-flight statuses from previous sessions
    return msgs.map((m) =>
      m.status === 'sending' || m.status === 'retrying'
        ? {...m, status: 'failed', error: 'Interrupted — tap to retry'}
        : m
    );
  } catch {
    return [];
  }
}
function saveMessages(userId, agentId, msgs) {
  try {
    localStorage.setItem(
      STORAGE_KEY(userId, agentId),
      JSON.stringify(msgs.slice(-MAX_STORED))
    );
  } catch {
    /* quota */
  }
}

export default function NunbaChatProvider({children}) {
  const {currentUser} = useSocial();
  // Phase 3e of auth consolidation — render-time read of
  // hevolve_access_id moves to canonical session.  All other
  // localStorage reads in this file are inside useEffect / async
  // callbacks (one-shot or call-time fresh), so their reads are
  // already correct as-is and Phase 4 will migrate them with the
  // writer centralization.
  const _session = useAuthSession();
  // Fallback chain — aligned with STORAGE_KEY's own `|| 'guest'`
  // fallback above.  Regression history: the prior `|| '1'` default
  // made every fresh guest (no currentUser, no hevolve_access_id)
  // collapse to bucket `nunba_chat_1_default`, bleeding conversations
  // across distinct device/guest pairs.  See J204 regression test.
  //
  // `window.__NUNBA_GUEST_ID__` is the hardware-derived stable id
  // Flask injects into index.html at request time (see main.py
  // _inject_guest_id_into_html).  It lets a fresh-install (wiped
  // localStorage) recover the SAME guest identity on the SAME
  // hardware — closing the WebView2-UserDataFolder-wipe gap that
  // J201 guards against.
  const hwGuestId =
    (typeof window !== 'undefined' && window.__NUNBA_GUEST_ID__) || null;
  const resolvedGuest = _resolveGuestId();
  const userId =
    currentUser?.id ||
    _session._raw.hevolve_access_id ||
    resolvedGuest ||
    hwGuestId ||
    'guest';

  // One-shot storage-key migration: if the user had prior chat
  // history under the OLD guest_user_id and we've now picked up the
  // hardware-derived id, copy buckets forward so conversations
  // appear under the new id.
  useEffect(() => {
    if (hwGuestId) _migrateToHardwareGuestId(hwGuestId);
  }, [hwGuestId]);

  // Core state
  const [isExpanded, setIsExpanded] = useState(false);
  const [isDismissed, setIsDismissed] = useState(() => {
    try {
      return localStorage.getItem('nunba_chat_dismissed') === 'true';
    } catch {
      return false;
    }
  });
  const [messages, setMessages] = useState([]);
  // Compact projection of the durable Task Ledger for every chat variant,
  // reduced by the ONE hook the companion orb also reads.  `liveRun` is set
  // only while guidance can still reach the run; the event itself lingers a
  // few seconds after the run closes so the outcome stays readable.
  const {activity: computerActivity, liveRun} = useComputerActivity();
  const [isLoading, setIsLoading] = useState(false);
  const [isTyping, setIsTyping] = useState(false);
  const [currentAgent, setCurrentAgent] = useState(null); // { prompt_id, name }
  // prompt_id minted mid-conversation by a create/reuse flow (see
  // utils/promptId.js).  Send-body only — buffer keys stay on
  // currentAgent so the visible thread never jumps.
  const adoptedPromptIdRef = useRef(null);
  const [availableAgents, setAvailableAgents] = useState([]);
  // The speaker starts from the same storage reading Demopage uses (on unless
  // the person chose quiet or switched the speaker off) and the choice is saved when
  // the user changes it (effect below), so the panel does not fall silent
  // every session, and a speaker left on in Demopage is on here.
  const [ttsEnabled, setTtsEnabled] = useState(() =>
    initialTtsEnabled((key) => localStorage.getItem(key)));
  // Camera frames stream while the owner's camera consent is on file in
  // HARTOS: the one gate, kept and revoked on the privacy page.  It used to
  // be a per-session sessionStorage flag, so a yes was forgotten at the next
  // launch while HARTOS never asked again.  One stream per person even with
  // the agent page mounted beside this panel (useConsentedCameraStream).
  useConsentedCameraStream(userId);

  const conversationIdRef = useRef(uuidv4());
  const currentAgentRef = useRef(null); // race-condition guard
  // The last reply's request id: its clips play (ttsGuards.isTurnVoicedHere).
  const latestRequestIdRef = useRef(null);

  // Admin-controlled restore policy (J207). Defaults match backend
  // defaults so the very first paint (before fetch resolves) renders
  // restored history just like the prior behaviour — no perceived
  // regression for users who never visit /admin/config/chat.
  // restorePolicy ∈ ('always','prompt','never','session')
  // restoreScope  ∈ ('all_agents','active_only','manual')
  const [restorePolicy, setRestorePolicy] = useState('always');
  const [restoreScope, setRestoreScope] = useState('all_agents');
  // cloudSyncEnabled (Track C) — mirrors desktop.chat_settings.
  // Gated off by default; requires admin opt-in AND signed-in user.
  const [cloudSyncEnabled, setCloudSyncEnabled] = useState(false);
  const [restoreSettingsLoaded, setRestoreSettingsLoaded] = useState(false);
  // restorePromptVisible drives the one-tap "Restore your last chat?"
  // banner shown when restore_policy === 'prompt'. Once the user picks
  // Yes / No we set restorePromptDecided=true so the banner stays gone
  // for the rest of the session.
  const [restorePromptVisible, setRestorePromptVisible] = useState(false);
  const [restorePromptDecided, setRestorePromptDecided] = useState(false);

  // TTS — wired to existing hook
  const tts = useTTS({enabled: ttsEnabled, autoSpeak: false});

  // The pushed-clip listener below is registered once per `tts`, so it reads
  // the speaker toggle through this ref.  Turning the speaker off also stops
  // the reply already playing: tts.stop() is the one stop (shared element,
  // browser PocketTTS, queue).  `stop` is a stable useCallback, hence the
  // alias in the deps.
  //
  // Neither the stop nor the save runs on mount, only on a change: a save on
  // mount would write a choice the person never made, and a stop on mount
  // would pause the shared audio element for nothing.
  const ttsEnabledRef = useRef(ttsEnabled);
  const ttsMountedRef = useRef(false);
  const stopTts = tts.stop;
  useEffect(() => {
    ttsEnabledRef.current = ttsEnabled;
    if (!ttsMountedRef.current) return;
    if (ttsEnabled) return;
    stopTts();
  }, [ttsEnabled, stopTts]);
  useEffect(() => {
    if (!ttsMountedRef.current) {
      ttsMountedRef.current = true;
      return;
    }
    try {
      localStorage.setItem('tts_enabled', String(ttsEnabled));
    } catch {
      /* storage unavailable: the choice lasts for this session only */
    }
  }, [ttsEnabled]);

  // switchAgent must be defined BEFORE useEffects that reference it (TDZ fix)
  const switchAgent = useCallback(
    (agent) => {
      tts.stop();
      // Explicit agent choice supersedes any mid-conversation adoption.
      adoptedPromptIdRef.current = null;
      setCurrentAgent(agent);
    },
    [tts]
  );

  // Load agents on mount
  useEffect(() => {
    chatApi
      .getPrompts(userId)
      .then((res) => {
        const data = res.data || res || {};
        const prompts = Array.isArray(data.prompts)
          ? data.prompts
          : Array.isArray(data)
            ? data
            : [];
        setAvailableAgents(prompts.slice(0, 8)); // widget limit
      })
      .catch(() => {
        /* backend not up */
      });
  }, [userId]);

  // Sync HART preferences from browser → backend (one-time on mount).
  // Browser localStorage is the source of truth for HART identity
  // (set during LightYourHART onboarding). Backend needs hart_language.json
  // for TTS warm-up. This closes the gap when onboarding happened on the
  // Demopage route but NunbaChat is the active route on next launch.
  useEffect(() => {
    const lang = localStorage.getItem('hart_language');
    if (lang && lang !== 'en') {
      fetch('/api/ai/bootstrap', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({language: lang}),
      }).catch(() => {});
    }
  }, []);

  // Fetch admin-controlled restore policy on mount (J207).
  // Backend GET /api/admin/config/chat returns
  //   { restore_policy, restore_scope, cloud_sync_enabled, fallback? }
  // Network failure → keep the 'always/all_agents' defaults so the
  // user still gets the prior restore behaviour (graceful degradation).
  useEffect(() => {
    let cancelled = false;
    fetch('/api/admin/config/chat', {credentials: 'same-origin'})
      .then((r) => (r.ok ? r.json() : null))
      .then((j) => {
        if (cancelled || !j) return;
        if (j.restore_policy) setRestorePolicy(j.restore_policy);
        if (j.restore_scope) setRestoreScope(j.restore_scope);
        if (typeof j.cloud_sync_enabled === 'boolean') {
          setCloudSyncEnabled(j.cloud_sync_enabled);
        }
        setRestoreSettingsLoaded(true);
      })
      .catch(() => {
        // Backend down → still mark as loaded so the gating useEffect
        // proceeds with defaults rather than blocking forever.
        if (!cancelled) setRestoreSettingsLoaded(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Track C — Cloud sync (opt-in cross-device restore).
  //
  // Gate: cloudSyncEnabled === true AND currentUser?.id (signed-in).
  // Guests MUST NEVER sync to the server — there's no identity to
  // key on and the privacy-default is "local only".
  //
  // Flow on mount:
  //   1. Pull /api/chat-sync/pull
  //   2. For each agent_key in pulled.buckets, compare its
  //      updated_at against localStorage[STORAGE_KEY(uid, key)] and
  //      keep the newer side. Write the winner back to localStorage.
  //   3. Trigger a setMessages refresh if the current agent's bucket
  //      changed.
  //
  // Flow on message change:
  //   - debounced push of the CURRENT agent's bucket only (not the
  //     entire localStorage) to keep payloads small.
  useEffect(() => {
    if (!cloudSyncEnabled) return undefined;
    if (!currentUser?.id) return undefined;
    if (!restoreSettingsLoaded) return undefined;
    if (restorePolicy === 'never') return undefined;

    let cancelled = false;
    const token = localStorage.getItem('hevolve_access_token') || '';
    if (!token) return undefined;

    fetch('/api/chat-sync/pull', {
      method: 'GET',
      headers: {Authorization: `Bearer ${token}`},
      credentials: 'same-origin',
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((blob) => {
        if (cancelled || !blob || !blob.buckets) return;
        const buckets = blob.buckets || {};
        let touchedCurrentAgent = false;
        const agentKey = currentAgent?.prompt_id || 'default';
        Object.keys(buckets).forEach((key) => {
          const cloud = buckets[key] || {};
          const cloudTs = Number(cloud.updated_at || 0);
          try {
            const localRaw = localStorage.getItem(STORAGE_KEY(userId, key));
            const local = localRaw ? JSON.parse(localRaw) : null;
            const localTs = Number((local && local.updated_at) || 0);
            if (cloudTs > localTs) {
              localStorage.setItem(
                STORAGE_KEY(userId, key),
                JSON.stringify({
                  messages: Array.isArray(cloud.messages) ? cloud.messages : [],
                  updated_at: cloudTs,
                }),
              );
              if (String(key) === String(agentKey)) {
                touchedCurrentAgent = true;
              }
            }
          } catch {
            /* corrupt local or quota — skip this bucket */
          }
        });
        if (touchedCurrentAgent) {
          try {
            const raw = localStorage.getItem(STORAGE_KEY(userId, agentKey));
            if (raw) {
              const parsed = JSON.parse(raw);
              if (Array.isArray(parsed?.messages)) setMessages(parsed.messages);
            }
          } catch {
            /* ignore */
          }
        }
      })
      .catch(() => {
        /* network down — silent; next mount retries */
      });
    return () => {
      cancelled = true;
    };
  }, [
    cloudSyncEnabled,
    currentUser?.id,
    restoreSettingsLoaded,
    restorePolicy,
    userId,
    currentAgent,
  ]);

  // Debounced push of the CURRENT agent bucket when messages change.
  // Debounce keeps the wire quiet during a fast-typing burst; 1.5s is
  // a pragmatic compromise between "feels instant" and "doesn't spam".
  useEffect(() => {
    if (!cloudSyncEnabled) return undefined;
    if (!currentUser?.id) return undefined;
    if (!restoreSettingsLoaded) return undefined;
    if (restorePolicy === 'never') return undefined;
    if (!messages || messages.length === 0) return undefined;
    const token = localStorage.getItem('hevolve_access_token') || '';
    if (!token) return undefined;
    const agentKey = currentAgent?.prompt_id || 'default';

    const timer = setTimeout(() => {
      const body = {
        buckets: {
          [agentKey]: {
            messages,
            updated_at: Date.now(),
          },
        },
        updated_at: Date.now(),
      };
      fetch('/api/chat-sync/push', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
        },
        credentials: 'same-origin',
        body: JSON.stringify(body),
      }).catch(() => {
        /* offline-tolerant — next change re-attempts */
      });
    }, 1500);
    return () => clearTimeout(timer);
  }, [
    cloudSyncEnabled,
    currentUser?.id,
    restoreSettingsLoaded,
    restorePolicy,
    messages,
    currentAgent,
  ]);

  // restore_policy === 'session' → clear localStorage on tab close so
  // the next boot starts fresh. We use the storage 'beforeunload' hook
  // because the React unmount only fires on SPA route changes, not on
  // process exit.
  useEffect(() => {
    if (restorePolicy !== 'session') return undefined;
    const handler = () => {
      try {
        const agentKey = currentAgent?.prompt_id || 'default';
        localStorage.removeItem(STORAGE_KEY(userId, agentKey));
      } catch {
        /* quota / read-only storage */
      }
    };
    window.addEventListener('beforeunload', handler);
    return () => window.removeEventListener('beforeunload', handler);
  }, [restorePolicy, userId, currentAgent]);

  // Listen for external agent selection (e.g., "Chat with HART" buttons)
  useEffect(() => {
    const handler = (e) => {
      const {agentId, agentName} = e.detail || {};
      if (!agentId) return;
      // Find agent in available list or create a transient entry
      const found = availableAgents.find(
        (a) => String(a.prompt_id) === String(agentId)
      );
      if (found) {
        switchAgent(found);
      } else {
        switchAgent({prompt_id: agentId, name: agentName || `HART ${agentId}`});
      }
      setIsExpanded(true);
    };
    window.addEventListener('nunba:selectAgent', handler);
    return () => window.removeEventListener('nunba:selectAgent', handler);
  }, [availableAgents, switchAgent, setIsExpanded]);

  // Load messages when agent OR user changes.
  // Scope: (userId, agentKey) — guest and logged-in share the webview
  // localStorage but get separate buckets so a user logging in mid-session
  // doesn't inherit the prior guest's messages (and vice versa).
  //
  // Admin-controlled restore policy (J207) gates the load:
  //   'always'  → load history immediately (legacy behaviour)
  //   'prompt'  → start blank, set restorePromptVisible so the UI can
  //               show a one-tap "Restore your last chat?" banner;
  //               on Yes the banner handler calls loadMessages directly
  //   'never'   → never load; bucket remains on disk for bleed-prevention
  //               but stays unrendered
  //   'session' → load (within a boot cycle) — the beforeunload hook
  //               above clears the bucket on shutdown
  // Scope:
  //   'all_agents'  → standard per-bucket behaviour (each agent has its
  //                   own history; switching loads it)
  //   'active_only' → ONLY the currently-selected agent restores; other
  //                   agents start fresh (we accomplish this by clearing
  //                   non-current buckets — see effect below)
  //   'manual'      → suppress auto-load even on 'always'; user picks
  //                   via the same one-tap banner pattern
  useEffect(() => {
    const agentKey = currentAgent?.prompt_id || 'default';
    conversationIdRef.current = uuidv4();
    currentAgentRef.current = agentKey;

    // Wait for settings to load before deciding (otherwise we'd render
    // history then immediately wipe it, which is jarring).
    if (!restoreSettingsLoaded) {
      setMessages([]);
      return;
    }

    const shouldAutoLoad =
      (restorePolicy === 'always' || restorePolicy === 'session') &&
      restoreScope !== 'manual';

    const shouldShowPrompt =
      restorePolicy === 'prompt' || restoreScope === 'manual';

    if (shouldAutoLoad) {
      setMessages(loadMessages(userId, agentKey));
      setRestorePromptVisible(false);
    } else if (shouldShowPrompt && !restorePromptDecided) {
      setMessages([]);
      // Only show the banner if there IS prior history to restore —
      // no point asking when the bucket is empty.
      try {
        const raw = localStorage.getItem(STORAGE_KEY(userId, agentKey));
        const hasHistory = !!(raw && JSON.parse(raw).length > 0);
        setRestorePromptVisible(hasHistory);
      } catch {
        setRestorePromptVisible(false);
      }
    } else {
      // policy === 'never' OR (prompt|manual) already-decided
      setMessages([]);
      setRestorePromptVisible(false);
    }
  }, [
    currentAgent,
    userId,
    restorePolicy,
    restoreScope,
    restoreSettingsLoaded,
    restorePromptDecided,
  ]);

  // restore_scope === 'active_only' → wipe non-current agent buckets on
  // every agent switch so only the currently-selected agent has history
  // when the user comes back next session.
  useEffect(() => {
    if (restoreScope !== 'active_only' || !restoreSettingsLoaded) return;
    if (!availableAgents || availableAgents.length === 0) return;
    const currentKey = currentAgent?.prompt_id || 'default';
    availableAgents.forEach((agent) => {
      const k = agent.prompt_id;
      if (String(k) !== String(currentKey)) {
        try {
          localStorage.removeItem(STORAGE_KEY(userId, k));
        } catch {
          /* quota */
        }
      }
    });
  }, [
    restoreScope,
    restoreSettingsLoaded,
    currentAgent,
    availableAgents,
    userId,
  ]);

  // Banner action: user picked Yes — load history and dismiss the prompt.
  const acceptRestore = useCallback(() => {
    const agentKey = currentAgent?.prompt_id || 'default';
    setMessages(loadMessages(userId, agentKey));
    setRestorePromptVisible(false);
    setRestorePromptDecided(true);
  }, [currentAgent, userId]);

  // Banner action: user picked No — start fresh.
  const declineRestore = useCallback(() => {
    setRestorePromptVisible(false);
    setRestorePromptDecided(true);
  }, []);

  // Persist messages on change
  useEffect(() => {
    const agentKey = currentAgent?.prompt_id || 'default';
    if (messages.length > 0) saveMessages(userId, agentKey, messages);
  }, [messages, currentAgent, userId]);

  // Dismiss persistence
  const dismiss = useCallback(() => {
    setIsDismissed(true);
    setIsExpanded(false);
    try {
      localStorage.setItem('nunba_chat_dismissed', 'true');
    } catch (err) {
      console.error('localStorage dismiss failed:', err);
    }
  }, []);

  const undismiss = useCallback(() => {
    setIsDismissed(false);
    try {
      localStorage.removeItem('nunba_chat_dismissed');
    } catch (err) {
      console.error('localStorage undismiss failed:', err);
    }
  }, []);

  // ── Retry: message status updater ──
  const updateMsgById = useCallback((messageId, updates) => {
    setMessages((prev) =>
      prev.map((m) => (m.messageId === messageId ? {...m, ...updates} : m))
    );
  }, []);

  /** Parse @mentions from input text. Returns { cleanText, mentionedAgents[] } */
  const parseMentions = useCallback(
    (text) => {
      const mentionRegex = /@(\S+)/g;
      const mentionedAgents = [];
      let match;
      while ((match = mentionRegex.exec(text)) !== null) {
        const name = match[1].toLowerCase();
        const agent = availableAgents.find(
          (a) =>
            (a.name || '').toLowerCase() === name ||
            (a.name || '').toLowerCase().replace(/\s+/g, '.') === name
        );
        if (
          agent &&
          !mentionedAgents.find((m) => m.prompt_id === agent.prompt_id)
        ) {
          mentionedAgents.push(agent);
        }
      }
      return {mentionedAgents};
    },
    [availableAgents]
  );

  // Send message with persistent retry + @mention multi-HART support
  const sendMessage = useCallback(
    async (text) => {
      if (!text.trim() || isLoading) return;

      const {mentionedAgents} = parseMentions(text);
      const agentKey = currentAgentRef.current;
      const msgId = makeMsgId();
      // This page's turn: its voice plays here and only here (ttsGuards.
      // shouldPlayPushedClip: only the device used speaks a turn).
      rememberOwnTurn(msgId);
      const userMsg = {
        role: 'user',
        text: text.trim(),
        ts: Date.now(),
        messageId: msgId,
        status: 'sending',
        ...(mentionedAgents.length > 0
          ? {mentions: mentionedAgents.map((a) => a.name || a.prompt_id)}
          : {}),
      };
      setMessages((prev) => [...prev, userMsg]);
      setIsLoading(true);
      setIsTyping(true);

      // A LIVE computer-use run names a database goal accepted by the
      // existing GroupChat injector. Send guidance there, as the operations
      // drawer and companion already do, so it reaches the running agent
      // instead of starting a parallel general-chat turn.  Once the run has
      // closed (useComputerActivity), messages are ordinary chat again.
      const activeRun = liveRun;
      if (activeRun) {
        try {
          // dashboardApi.steer carries the signed-in token: HARTOS lets only
          // the goal's owner steer it, and a web caller without a token is
          // a 401.  A refusal rejects with the server's JSON reason (no live
          // GroupChat, agent not found, not yours); show it, don't guess.
          const data = await dashboardApi.steer(activeRun.agent_id, 'inject', {
            instruction: text.trim(), actor_id: 'nunba-chat',
          });
          if (!data?.success) throw data;
          updateMsgById(msgId, {status: 'sent', error: null, retryCount: undefined});
          setMessages((prev) => [...prev, {
            role: 'assistant', text: 'Guidance sent to the active HART.',
            ts: Date.now(), agentName: currentAgent?.name || null,
          }]);
        } catch (err) {
          updateMsgById(msgId, {
            status: 'failed', error: steerError(err, 'Could not reach the active HART'),
          });
        } finally {
          setIsLoading(false);
          setIsTyping(false);
        }
        return;
      }

      let retryCount = 0;
      let lastReason = '';

      while (true) {
        if (currentAgentRef.current !== agentKey) return; // agent switched

        if (retryCount > 0) {
          setIsTyping(false); // no dots during backoff
          const totalSec = Math.max(1, Math.round(getBackoff(retryCount - 1) / 1000));
          let aborted = false;
          for (let sec = totalSec; sec > 0; sec--) {
            updateMsgById(msgId, {
              status: 'retrying',
              error: retryingText(lastReason, sec),
              retryCount,
            });
            await new Promise((r) => setTimeout(r, 1000));
            if (currentAgentRef.current !== agentKey) { aborted = true; break; }
          }
          if (aborted) return;
          setIsTyping(true);
        }

        try {
          updateMsgById(msgId, {status: 'sending', error: null});
          const res = await chatApi.chat({
            // request_id is FOUNDATIONAL: the backend foreground gate
            // (_chat_request_is_genuine -> is_genuine_user_request) treats an
            // empty request_id as BACKGROUND, so a "hi" sent without one is
            // misclassified as daemon work — enter_foreground never fires, the
            // autonomous daemon never yields the llama slot, and the turn
            // starves (live: llm_outbound.jsonl rid='' + 200s daemon calls
            // holding both slots).  Send the per-turn msgId as the id; the
            // response handler already round-trips data.request_id || msgId.
            request_id: msgId,
            text: text.trim(),
            user_id: userId,
            agent_id: currentAgent?.prompt_id || 'local_assistant',
            agent_type: 'local',
            conversation_id: conversationIdRef.current,
            media_mode: localStorage.getItem('nunba_media_mode') || 'audio',
            // adoptedPromptIdRef: prompt_id the backend minted when a
            // create/reuse flow started in this default session — the
            // route derives casual (companion) vs agent-bound from its
            // presence, so follow-up turns must carry it.
            prompt_id:
              currentAgent?.prompt_id || adoptedPromptIdRef.current || null,
            create_agent: false,
            autonomous_creation: false,
            ...(mentionedAgents.length > 0
              ? {mentioned_agents: mentionedAgents.map((a) => a.prompt_id)}
              : {}),
          });

          if (currentAgentRef.current !== agentKey) return;

          updateMsgById(msgId, {
            status: 'sent',
            error: null,
            retryCount: undefined,
          });

          const data = res.data || res || {};
          // `kept`: the message came while the agent was answering an
          // earlier one.  It is kept and answered with that turn, so its own
          // reply has no words by design: no bubble, no fallback line and no
          // voice, and the running turn stays the one whose clips play
          // (owner 2026-12-15: the app speaks no canned line).  This send
          // stops waiting.
          if (data.kept) {
            setIsLoading(false);
            setIsTyping(false);
            return;
          }
          const reply =
            data.text ||
            data.response ||
            'I heard you, but I have nothing to add right now.';
          const agentStatus = data.Agent_status || data.agent_status || null;
          const respondingAgent =
            data.responding_agent || currentAgent?.name || null;

          const adopted = rememberServerPromptId(
            currentAgent?.prompt_id || adoptedPromptIdRef.current,
            data.prompt_id
          );
          if (adopted) {
            adoptedPromptIdRef.current = adopted;
          }

          setMessages((prev) => [
            ...prev,
            {
              role: 'assistant',
              text: reply,
              ts: Date.now(),
              agentStatus,
              postId: data.post_id || null,
              agentName: respondingAgent,
            },
          ]);

          // TTS: backend synthesizes async, pushes audio via SSE/WAMP.
          // The reply's request id: a clip of it plays here
          // (ttsGuards.isTurnVoicedHere), also when the server's id is one
          // this panel never recorded (msgId is recorded at the send).  A
          // clip of an earlier turn this device sent plays too (D5).
          latestRequestIdRef.current = data.request_id || msgId;

          setIsLoading(false);
          setIsTyping(false);
          return; // success
        } catch (err) {
          if (currentAgentRef.current !== agentKey) return;
          const {reason, retryable} = classifyError(err);
          lastReason = reason;

          if (!retryable) {
            updateMsgById(msgId, {status: 'failed', error: reason});
            setIsLoading(false);
            setIsTyping(false);
            return;
          }

          retryCount++;
          // Loop continues with backoff...
        }
      }
    },
    [
      userId,
      currentAgent,
      isLoading,
      ttsEnabled,
      tts,
      updateMsgById,
      parseMentions,
      liveRun,
    ]
  );

  // Manual retry for failed messages
  const retryMessage = useCallback(
    (messageId) => {
      const msg = messages.find((m) => m.messageId === messageId);
      if (!msg || msg.status !== 'failed' || isLoading) return;
      setMessages((prev) => prev.filter((m) => m.messageId !== messageId));
      sendMessage(msg.text);
    },
    [messages, isLoading, sendMessage]
  );

  // Delete a stuck/retrying message
  const deleteMessage = useCallback((messageId) => {
    setMessages((prev) => prev.filter((m) => m.messageId !== messageId));
  }, []);

  // Listen for backend-pushed TTS audio via SSE/WAMP (com.hertzai.pupit.{userId}).
  // Same pattern as Android's onEventPupitVideo → settingVideoResponse → play.
  // Whether a clip plays at all is ttsGuards.shouldPlayPushedClip (speaker on,
  // a url, a turn this device sent: the same decision Demopage's player asks), and it is
  // loaded through services/ttsClipPlayer on the shared element, so a clip
  // delivered twice (SSE + WAMP, or to a second mounted surface) is loaded
  // once instead of aborting its own play().
  //
  // WebView2 / Chrome autoplay policy rejects new Audio().play() from async
  // SSE callbacks that aren't within a user-gesture window, so the element is
  // the persistent, gesture-primed one (services/ttsAudioElement), failures
  // are logged loudly, and a one-shot document-level click handler resumes
  // playback on the next user gesture.
  useEffect(() => {
    const handleTTSPush = (payload) => {
      const data = payload?.data || payload;
      if (data?.action !== 'TTS') return;
      if (!shouldPlayPushedClip(data, latestRequestIdRef.current, ttsEnabledRef.current)) {
        return;
      }

      const el = getTtsAudioElement();
      const outcome = playTtsClip(el, data.generated_audio_url, {
        requestId: data.request_id, // one turn's clips play in order
        // Its place in a message spoken sentence by sentence, as Demopage passes it: this
        // copy of a clip must not read as a new whole message and end a barge-in's cut
        // (ttsClipPlayer.cutSpeakingTurn; rv_aabc F4).
        sentenceIndex: data.sentence_index,
        sentenceFinal: data.sentence_final,
        onError: (err) => {
          console.error('[TTS] Play FAILED (autoplay blocked or network):',
                        err && err.message);
          const resumeAudio = () => {
            el.play().catch(() => {});
            document.removeEventListener('click', resumeAudio);
          };
          document.addEventListener('click', resumeAudio, { once: true });
        },
      });
      console.log('[TTS] Clip', outcome + ':', data.generated_audio_url,
                  'req:', data.request_id);
    };

    // Subscribe to both SSE event types and crossbar worker messages
    realtimeService.on('pupit', handleTTSPush);
    realtimeService.on('message', handleTTSPush); // SSE generic messages
    realtimeService.on('tts', handleTTSPush);     // Demopage-style topic

    return () => {
      realtimeService.off('pupit', handleTTSPush);
      realtimeService.off('message', handleTTSPush);
      realtimeService.off('tts', handleTTSPush);
    };
  }, [tts]);

  // ── Cross-device sync (U5) ─────────────────────────────────────────
  //
  // No-parallel-paths invariant:
  //   * Local-device messages are written by sendMessage's optimistic
  //     setMessages (line ~738) and /chat-response setMessages (line
  //     ~795).  Those two stay as the sole writer for THIS device's
  //     turns.
  //   * Remote-device messages are written EXCLUSIVELY by
  //     `handleRemoteMessage` below; both the chat.new live path AND
  //     the cloud-pull backfill funnel into this single writer.
  //
  // The filter is `event.device_id === local_device_id` → drop.  The
  // server publishes chat.new for every persisted turn regardless of
  // origin, so this device's own turns echo back on WAMP shortly after
  // /chat returns; without the filter we'd double-render every local
  // turn.  msg_id dedup inside setMessages is defense in depth:
  // catches re-deliveries (worker reconnect; backfill racing live).

  // Single writer for remote-origin messages.  SRP: filter by
  // device_id, validate shape, dedup by msg_id, append.  Both the
  // live chat.new useEffect and the cloud-pull useEffect dispatch
  // every remote message through this callback.
  const handleRemoteMessage = useCallback((event, localDeviceId) => {
    if (!isRemoteChatTurn(event, localDeviceId)) return;
    const msgId = event.msg_id;
    const role = event.role;
    const content = event.content;
    const ts = event.created_at
      ? Date.parse(event.created_at) || Date.now()
      : Date.now();
    setMessages((prev) => {
      if (prev.some((m) => m.messageId === msgId)) return prev;
      return [
        ...prev,
        {
          role,
          text: content,
          ts,
          messageId: msgId,
          status: 'synced',
          sourceDevice: event.device_id || 'remote',
        },
      ];
    });
  }, []);

  // Live realtime: subscribe to chat.new WAMP topic.  Fail-safe if
  // local device id can't resolve — msg_id-only dedup would be
  // insufficient (frontend `messageId` from chatRetry.makeMsgId and
  // server `msg_id` ULID are different id schemes; they never
  // overlap, so without device_id filter every local turn double-
  // renders).  Refusing to subscribe is strictly better.
  useEffect(() => {
    if (!userId) return undefined;
    let mounted = true;
    let unsub = null;
    (async () => {
      let localDeviceId = null;
      try {
        localDeviceId = await getStableDeviceIdOnce();
      } catch (err) {
        console.warn('chat.new: getStableDeviceId failed:', err);
      }
      if (!mounted || !localDeviceId) {
        if (mounted) {
          console.warn(
            'chat.new: skipping subscription — no local device id ' +
            '(cross-device sync degraded; local /chat path still works).',
          );
        }
        return;
      }
      unsub = subscribeChatNew((event) => {
        handleRemoteMessage(event, localDeviceId);
      });
    })();
    return () => {
      mounted = false;
      if (unsub) unsub();
    };
  }, [userId, handleRemoteMessage]);

  // Bootstrap backfill: GET /api/chat-sync/pull-since on login (and
  // when userId changes — e.g., guest → registered).  Pulls every
  // ConversationEntry row > last-seen-cursor, feeds each through
  // handleRemoteMessage (so device_id filter + msg_id dedup apply
  // identically to live events).  Cursor persisted in localStorage
  // so a re-login skips already-mirrored history.
  useEffect(() => {
    if (!userId) return undefined;
    let cancelled = false;
    (async () => {
      let localDeviceId = null;
      try {
        localDeviceId = await getStableDeviceIdOnce();
      } catch (err) {
        console.warn('chat-sync pull: getStableDeviceId failed:', err);
      }
      if (cancelled || !localDeviceId) return;
      const cursorKey = `nunba_chat_sync_cursor_${userId}`;
      let cursor = 0;
      try {
        const stored = localStorage.getItem(cursorKey);
        if (stored) cursor = parseInt(stored, 10) || 0;
      } catch (err) {
        // localStorage disabled — start from 0
      }
      try {
        const res = await fetch(
          `/api/chat-sync/pull-since?since=${cursor}&limit=500`,
          {
            method: 'GET',
            credentials: 'include',
            headers: {'Content-Type': 'application/json'},
          },
        );
        if (!res.ok) {
          if (res.status !== 501) {
            console.warn('chat-sync pull-since non-OK:', res.status);
          }
          return;
        }
        const body = await res.json();
        if (cancelled) return;
        const messages = Array.isArray(body.messages) ? body.messages : [];
        const nextCursor =
          typeof body.next_cursor === 'number' ? body.next_cursor : cursor;
        // Sort chronologically before append so the message-list
        // ordering matches when-it-happened, not when-it-arrived.
        messages
          .slice()
          .sort((a, b) => {
            const ta = a.created_at ? Date.parse(a.created_at) : 0;
            const tb = b.created_at ? Date.parse(b.created_at) : 0;
            return ta - tb;
          })
          .forEach((m) => handleRemoteMessage(m, localDeviceId));
        try {
          localStorage.setItem(cursorKey, String(nextCursor));
        } catch (err) {
          // ignore
        }
      } catch (err) {
        console.warn('chat-sync pull-since error:', err);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [userId, handleRemoteMessage]);

  const clearMessages = useCallback(() => {
    const agentKey = currentAgent?.prompt_id || 'default';
    setMessages([]);
    conversationIdRef.current = uuidv4();
    // A cleared chat is a NEW conversation — drop any server prompt_id
    // remembered from a create/reuse flow, or the first message of the
    // fresh thread would ship as that flow's continuation (review
    // finding #13).
    adoptedPromptIdRef.current = null;
    try {
      localStorage.removeItem(STORAGE_KEY(userId, agentKey));
    } catch (err) {
      console.error('localStorage clearMessages failed:', err);
    }
  }, [currentAgent, userId]);

  const value = {
    isExpanded,
    setIsExpanded,
    isDismissed,
    dismiss,
    undismiss,
    messages,
    computerActivity,
    isLoading,
    isTyping,
    currentAgent,
    availableAgents,
    sendMessage,
    switchAgent,
    clearMessages,
    retryMessage,
    deleteMessage,
    ttsEnabled,
    setTtsEnabled,
    tts,
    getAgentPalette,
    // J207 admin-controlled restore policy — exposed so ChatPanel
    // can render the one-tap "Restore your last chat?" banner when
    // restorePolicy === 'prompt' (or restoreScope === 'manual').
    restorePolicy,
    restoreScope,
    restorePromptVisible,
    acceptRestore,
    declineRestore,
  };

  return (
    <NunbaChatContext.Provider value={value}>
      {children}
    </NunbaChatContext.Provider>
  );
}
