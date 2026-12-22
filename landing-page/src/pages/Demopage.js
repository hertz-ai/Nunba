/* eslint-disable no-unused-vars, camelcase, import/order, import/no-unresolved, prettier/prettier, valid-jsdoc, react-hooks/exhaustive-deps, react/no-unescaped-entities */
import React, {useState, useRef, useEffect, useLayoutEffect, useCallback, useMemo} from 'react';
import {createPortal} from 'react-dom';
import {useTitleBarRightSlot} from '../components/Shell/TitleBarSlotContext';
import {v4 as uuidv4} from 'uuid';
// import { Worker, Viewer, SpecialZoomLevel } from '@react-pdf-viewer/core';
// import '@react-pdf-viewer/core/lib/styles/index.css';
import connectedGif from '../assets/images/connected.gif';
// connectedImg / DisconnectedImg imports removed 2026-05-15 alongside
// the on-screen Companion-Connection status badge below — Nunba IS
// the companion, the icon was always self-referential noise.
import Lottie from 'lottie-react';
import creationModeAnimation from '../assets/images/Animation.json';
import AgentOverlay, { chatMessagesAfterAsk, chatMessagesAfterCard, withOpenChatAsks } from '../components/AgentOverlay/AgentOverlay';
import { newestPersona } from '../utils/agentPersona';
import {Link as RouterLink, useNavigate, useParams, useLocation} from 'react-router-dom';
import {
  ChevronDown,
  ClipboardCopy,
  ThumbsUp,
  ThumbsDown,
  CircleCheck,
  FileText,
  User,
  Clock,
  ChevronLeft,
} from 'lucide-react';
import { WAMP_LOCAL_URL, WAMP_CLOUD_URL, SOCIAL_API_URL } from '../config/apiBase';
import { selectPdf, selectImage } from '../utils/attachmentUpload';
import { isLocalBackendHost, localWampUrl } from '../utils/backendHost';
import { rememberServerPromptId } from '../utils/promptId';
import { CHAT_BUBBLE_PRIORITY, CHAT_ACTION_THINKING, CHAT_ACTION_STATUS, isOtherTurnEnvelope, repeatsShownMessage, pictureOf } from '../constants/chatBubble';
import {animateScroll as scrollLibrary} from 'react-scroll';

import autobahn from 'autobahn';
import { classifyError, getBackoff, startTurn, mintHeardTurn, promoteHeardTurn, MAX_RETRIES, turnHasReply, EMPTY_REPLY_REASON, PUSHED_REPLY_MISSING_REASON, retryingText, gaveUpText, interruptedText } from '../utils/chatRetry';
import { shouldSpeakLocalReply, isDraftReply, hasServerAudioPayload, shouldPlayPushedClip, speaksPushedText, initialTtsEnabled } from '../utils/ttsGuards';
import {
  startLiveAvatar, stopLiveAvatar, replyFace, addSentence, replySeconds, sentencesFrom,
  faceShown, faceHidden, faceFaded,
} from '../utils/liveAvatar';
import { afterVideoError, idleLinkOf, sameMediaUrl } from '../utils/idleFace';
import { agentKey, openingMode, rememberChoice } from '../utils/agentMediaMode';
import { firstChatTime, isChatMessage, mergeRestoredMessages, timeOf } from '../utils/mergeRestoredMessages';
import { normalizeRestoredMessages } from '../utils/normalizeRestoredMessages';
import { forgetServerHistory, holdsAgentChat, isLlmAnswerCard, isSetupCard, restoreServerHistory, settleLlmSetupCards } from '../utils/serverChatHistory';
import VoiceVisualizer from '../components/VoiceVisualizer';
import { decrypt, encrypt } from '../utils/encryption';
import useAuthSession, { setGuestIdentity, clearAuth, silentGuestRefresh, postDesktopSignInRecord } from '../hooks/useAuthSession';
import { logger } from '../utils/logger';
import { useShellBridge } from '../utils/shellBridge';
import { matchAgentBySlug, agentPath } from '../utils/agentSlug';

// NewHome is only loaded when user is not logged in (landing page)
const NewHome = React.lazy(() =>
  import('./newHomeforDemo').catch(() => ({default: () => null}))
);

import OtpAuthModal from './OtpAuthModal';
import SecureInputModal from '../components/SecureInputModal';
import {Document, Page, pdfjs} from 'react-pdf';
import 'react-pdf/dist/esm/Page/TextLayer.css';
import 'react-pdf/dist/esm/Page/AnnotationLayer.css';
import Agents from '../components/Agent/Agents';
import CreateAgentForm from './CreateAgentForm';
pdfjs.GlobalWorkerOptions.workerSrc = `//unpkg.com/pdfjs-dist@${pdfjs.version}/legacy/build/pdf.worker.min.mjs`;

// ── Use existing Nunba API services for local/global integration ──
import {chatApi, usersApi, agentApi, consentApi} from '../services/socialApi';
import realtimeService, {isRemoteChatTurn, subscribeChatNew} from '../services/realtimeService';
import {getStableDeviceIdOnce} from '../utils/deviceId';

// ── TTS hook for offline text-to-speech ──
import {useTTS} from '../hooks/useTTS';
// ── Camera frames, streamed while the owner's camera consent is on file ──
import {setCameraConsent, useConsentedCameraStream} from '../hooks/useCameraConsent';
import {sttConfigMessage, micOf, micTurnText, OPEN_MIC_CUE, MIC_STOPPED_CUE, openSttLink} from '../hooks/useSpeechRecognition';
import {getTtsAudioElement} from '../services/ttsAudioElement';
import {
  playTtsClip, queueForTurn, faceCameFor, faceStarted, faceEnded,
  turnFaceIsPlaying, cutSpeakingTurn, awaitVoice, voiceFailed, clipsUnreachable,
} from '../services/ttsClipPlayer';

// ── Local engine readiness — gates messageQueue while local LLM is booting.
//    Returns true in steady-state and on health-endpoint failure (optimistic),
//    so existing send behavior is unchanged when there is no boot to wait on.
import {useLocalEngineReady} from '../hooks/useLocalEngineReady';
import {useScrollDirection} from '../hooks/useAnimations';

// #161 — spaced backoff for re-sending a message the backend bounced with
// loading:true (model warming). scheduleLoadingRetry is the single, unit-tested
// source for the delay decision + the deferred re-enqueue; Demopage only tracks
// the returned timer id for cleanup.
import {scheduleLoadingRetry} from '../utils/loadingRetry';

// ── Extracted sub-components ──
import AgentPersonaLabel from '../components/chat/AgentPersonaLabel';
import GpuTierBadge from '../components/chat/GpuTierBadge';
import NotificationBell from '../components/Common/NotificationBell';
import AgentSidebar from './chat/AgentSidebar';
import PdfViewer from './chat/PdfViewer';
import ChatInputBar from './chat/ChatInputBar';
import ChatMessageList, {drawnAbove} from './chat/ChatMessageList';
import {typedThroughWords} from './chat/TypeWriterSubtitle';
import LlmUpgradeCard from './chat/LlmUpgradeCard';
import {pollBootstrapStatus, withSetupProgress} from './chat/SetupProgressCard';
import ProactiveConciergeCard from '../components/chat/ProactiveConciergeCard';

const HOSTED_URL = 'https://hevolve.hertzai.com';

// Boot-time send queue is gated on engineReady ONLY for this long after the
// chat mounts.  After the grace window, sends go through even if the local
// engine still reports not-ready — because `available:false` is also the
// stable state of a box whose llama.cpp needs a GPU-binary upgrade (chat still
// works via the CPU binary / cloud), and the backend has its own
// liveness/busy/down handling + "starting AI engine" stub.  Without this bound
// a never-ready engine queued every message forever (regression from the #475
// engineReady gate; the hook is realtime-reconciled, NOT sticky-true).
const ENGINE_BOOT_GRACE_MS = 20000;

// How long a send to the default assistant (no agent id, so no running turn
// to join) waits after the last send while that answer is still coming; the
// stuck-queue flush below uses the same bound.  Owner 2026-12-02: "make it
// 2.5 seconds" (was 10 s).
const DEFAULT_ASSISTANT_SEND_HOLD_MS = 2500;

// How long a send whose reply is pushed later (the cloud path, or a local
// `no_content`) stays open waiting for that push before the message says no
// reply came.  The same 2 minutes the cloud branch waited before.
const PUSHED_REPLY_WAIT_MS = 120000;

// The chat draws the newest CHAT_WINDOW messages of the open agent; scrolling
// to the top draws CHAT_WINDOW more (owner 2026-12-13: "load the last 100
// messages chunk first folowed by the older on scrolling up just like whatsapp
// teams etc but do not rtegress").  Measured 13 Dec: the whole history was
// drawn, 19,020 DOM nodes and 3.4 s of long tasks for a 1000-row chat.
const CHAT_WINDOW = 100;
// How near the top of the chat (px) a scroll up draws the older messages.
const CHAT_OLDER_AT_PX = 80;

// Where the drawn part of the chat starts in `messages`.  `held` is what the
// last render drew: its first message (`anchor`, by identity), its index and
// the agent it was for.  A message added at the end leaves the start where it
// is (no row is re-keyed); messages put in front (the server's older copy)
// move it with its anchor; another agent, or a chat short enough to draw
// whole, starts again at the newest CHAT_WINDOW.
export function chatWindowStart(messages, held, agent, size = CHAT_WINDOW) {
  if (!Array.isArray(messages) || messages.length <= size) return 0;
  if (!held || held.agent !== agent || !held.anchor) return messages.length - size;
  const at = messages.indexOf(held.anchor);
  if (at >= 0) return at;
  // The anchor row itself changed (a card answered, a trace opened): same place.
  return Math.min(held.start, messages.length - size);
}

// The box the chat scrolls in: the nearest ancestor of endEl (the marker
// after the last row) that scrolls, or null.
export function chatScrollBox(endEl) {
  let box = endEl ? endEl.parentElement : null;
  while (box && box.parentElement) {
    if (/(auto|scroll)/.test(window.getComputedStyle(box).overflowY)) return box;
    box = box.parentElement;
  }
  return null;
}

// Whether a box shows its end: the distance left to scroll is within a quarter
// of its own height.
export function boxAtEnd(box) {
  return !box || box.scrollHeight - box.scrollTop - box.clientHeight <= box.clientHeight / 4;
}

// Whether the chat follows a change of its messages down to the end (owner
// 2026-11-29): always for the person's own send ("this ideally shd scroll on
// new message by user"), and for anything else only when they were at the
// end; one who has scrolled up to read is never moved ("scroll to last
// message shd not interrupt a user held scroll").  shouldScroll: a caller
// asked for it.
// Only a change that moves the end counts (#82/#111, owner 2026-11-30:
// "opening or closing the thought process container is now scrolling for a
// unknown reason"): a new row, or the last row grew (endBefore -> endNow,
// both from chatEnd).  A toggle changes neither.  Without them every change
// counts, as before.
// Rows put in front (the server's older history, a page loaded on scrolling up) leave the last
// row the same: that is no move of the end, so it never pulls a reader who scrolled up down,
// even under their own last message; a reader at the end stays there (rv_278 M3).
export function followsNewMessages({lastType, shouldScroll, wasAtEnd, endBefore, endNow}) {
  if (shouldScroll) return true;
  const prepended = Boolean(endBefore && endNow && endNow.rows > endBefore.rows && endNow.last
    && endNow.last === endBefore.last && endNow.first !== endBefore.first);
  if (prepended) return Boolean(wasAtEnd);
  const endMoved = !endBefore || !endNow || endNow.rows > endBefore.rows
    || (endNow.rows === endBefore.rows && endNow.size > endBefore.size);
  return endMoved && (lastType === 'user' || Boolean(wasAtEnd));
}

// The end of the chat: how many rows, and how much text the last row holds
// (its content, and a thinking container's steps).  The open/closed flags
// (isMainExpanded, a step's isExpanded) are not text, so a toggle leaves it
// as it was (#82/#111).  Setup progress cards are left out: they are drawn
// above the conversation (ChatMessageList drawnAbove).
export function chatEnd(messages) {
  const rows = messages.filter((m) => !drawnAbove(m));
  const last = rows[rows.length - 1];
  const text = (row) => (row && typeof row.content === 'string' ? row.content.length : 0);
  const steps = last && Array.isArray(last.thinkingSteps) ? last.thinkingSteps : [];
  // Drawn without text, so each counts one: a "failed, Retry" / "retrying, Cancel" line under the
  // last row, and a card that is open (a put-off card reopened in place grows the end).  The
  // retry countdown and a card sent again unchanged leave the end as it was (review rv_demo3).
  const line = last && (last.status === 'failed' || last.status === 'retrying') ? 1 : 0;
  const openCard = last && last.type === 'agent_ui' && !last.cardState ? 1 : 0;
  const end = {rows: rows.length,
    size: text(last) + steps.reduce((n, step) => n + 1 + text(step), 0) + line + openCard};
  // The first and last rows themselves, to tell rows put in front from a new last row
  // (followsNewMessages).  Not enumerable: two ends still compare by what they count.
  Object.defineProperty(end, 'first', {value: rows[0]});
  Object.defineProperty(end, 'last', {value: last});
  return end;
}

// Samples per captured mic frame (the Whisper tier's ScriptProcessor).
const MIC_FRAME_SAMPLES = 4096;

// How both speech tiers open the mic.  echoCancellation 'all' takes everything
// this device plays off the mic, with the system's own output as the reference:
// the agent's voice, the OS voice and the greeting, wherever they play.  So the
// mic stays on while the agent talks, and a person who cuts in is heard (#361;
// owner 12-08: "always on and have AEC from mic line").  A bare value is only
// ideal: a runtime without the mode opens the mic with its default canceller.
const MIC_CONSTRAINTS = {
  echoCancellation: 'all',
  noiseSuppression: true,
  autoGainControl: true,
  sampleRate: 16000,
};

// Setup/install cards (CUDA torch, GPU-whisper ctranslate2, model downloads,
// TTS engine setup) report SYSTEM-global state — they are NOT tied to the
// selected agent.  But the Demopage chat is per-agent: switching agents saves
// + clears + reloads the message list, which would wipe an in-flight setup
// card.  This carries those cards across the switch, deduped by jobType (the
// card id the setup_progress / tts_handshake handlers already key on):
//   - same jobType in BOTH the carried set and the loaded history -> keep ONE
//     (the carried/live copy wins; idempotent, like message dedup by id)
//   - different jobTypes -> all kept (two distinct cards both render)
// The caller filters out dismissed cards before carrying, so a user-dismissed
// card is never resurrected.
// A model server answers right now: the cheap /api/llm/status (/health, the
// call hooks/useLocalEngineReady polls), asked once.  A status card about a
// missing or failed local LLM is checked against it before it is shown (owner
// 2026-11-28: "when a task uses the same model at runtime, why show that
// card").  Asked at the source, not read from the hook, whose first answer
// is an optimistic true that hid a new install's onboarding card (review of
// the #45 follow-up).  Unreadable: not up, so the card shows.
async function llmServerIsUp() {
  try {
    const data = await chatApi.llmStatus();
    return data?.available === true;
  } catch {
    return false;
  }
}

function isGlobalSetupCard(message) {
  // A /chat answer card belongs to the agent whose question it answered
  // (isLlmAnswerCard): carried, it was settled into the next agent's history.
  return isSetupCard(message) && !message.dismissed && !isLlmAnswerCard(message);
}

function setupCardKey(message) {
  if (message.type === 'llm_setup_card') {
    const card = message.setupCard || {};
    return `llm:${card.model_id || card.model_name || 'recommended'}`;
  }
  return `setup:${message.jobType || 'unknown'}`;
}

function mergeCarriedSetupCards(loaded, carried) {
  if (!carried || carried.length === 0) return loaded || [];
  const carriedKeys = new Set(carried.map(setupCardKey));
  const loadedWithoutDupes = (loaded || []).filter(
    (m) => !(isGlobalSetupCard(m) && carriedKeys.has(setupCardKey(m)))
  );
  return [...loadedWithoutDupes, ...carried];
}

/* TypeWriterForSubtitle and ThinkingProcessContainer extracted to ./chat/ */

const ChatInterface = ({agentData, embeddedMode, onReady, chatActive = true}) => {
  const navigate = useNavigate();
  const location = useLocation();
  const {agentName} = useParams();

  // Detect if we're on the /local route to force guest mode
  const isLocalRoute = location.pathname === '/local';

  // Hero preloader: onReady fires exactly once — when agents are fetched
  // (via fetchPrompts finally block), OR after 5s safety timeout, whichever first.
  const readyFired = useRef(false);
  const fireOnReady = useCallback(() => {
    if (!readyFired.current && onReady) {
      readyFired.current = true;
      onReady();
    }
  }, [onReady]);

  useEffect(() => {
    const safetyTimer = setTimeout(fireOnReady, 5000);
    return () => clearTimeout(safetyTimer);
  }, [fireOnReady]);

  const videoRef = useRef(null);
  const audioRef = useRef(null);
  const textareaRef = useRef(null);
  // Viewport tick — forces a re-render on window resize.
  //
  // WHY: the VoiceVisualizer `size=` props below read window.innerWidth /
  // innerHeight INLINE during render.  React does not re-render on resize, so
  // whatever the viewport measured at first paint was frozen forever:
  //   - opening the desktop window minimized pinned the orb at ~126px and it
  //     stayed there after restore;
  //   - resizing portrait -> landscape kept the PORTRAIT formula's value
  //     (min(innerHeight*.32, innerWidth*.9)), so landscape rendered at a
  //     portrait size until something else happened to re-render.
  // Both reported live 2026-08-04.
  //
  // This fixes ONLY the staleness.  The two size formulas are unchanged, so
  // portrait keeps its portrait bound and landscape keeps its landscape one —
  // deliberately not a sizing-behaviour change.
  const [, _bumpViewport] = useState(0);
  useEffect(() => {
    let raf = 0;
    const onResize = () => {
      // Coalesce the resize storm into one re-render per frame.
      if (raf) return;
      raf = window.requestAnimationFrame(() => { raf = 0; _bumpViewport((t) => t + 1); });
    };
    window.addEventListener('resize', onResize);
    return () => {
      if (raf) window.cancelAnimationFrame(raf);
      window.removeEventListener('resize', onResize);
    };
  }, []);

  const [messages, setMessages] = useState([]);
  const [inputMessage, setInputMessage] = useState('');
  // What the mic is hearing right now, drawn as greyed ghost text in the text
  // box while the person speaks (ChatInputBar), never written into what they
  // type (owner 2026-11-29: live words in the box, as the clicked mic showed
  // them before 11-03; d5b850d4's reason, the typed text is never touched,
  // kept).  Never stored, never sent; '' when nothing is being said.
  const [liveHeard, setLiveHeard] = useState('');
  const [pdffileUrl, setpdfFileUrl] = useState(null);
  const [pdfFile, setPdfFile] = useState(null);
  const [videoUrl, setVideoUrl] = useState();
  // The reply's face on its own layer over the idle clip (#129): {url, shown} | null, moved only by
  // utils/liveAvatar's faceShown/faceHidden/faceFaded.  The idle clip keeps playing underneath.
  const [liveFace, setLiveFace] = useState(null);
  const liveVideoRef = useRef(null);

  const [currentThinkingId, setCurrentThinkingId] = useState(null);
  const [thinkingStartTime, setThinkingStartTime] = useState(null);
  // #508 — latest server-emitted stage text (first 6 words capped).  Drives
  // the spinner's CyclingVerb override so the user sees real status
  // ("Searching your message history…") instead of generic verb cycle.
  // Auto-clears after 3s of staleness so the spinner falls back to the
  // existing CyclingVerb rotation rather than getting stuck on a tool
  // name after that tool has finished.
  const [latestThinkingText, setLatestThinkingText] = useState('');
  const staleClearRef = useRef(null);
  // #508 — cleanup any pending stale-clear timer on unmount so a navigate-
  // away mid-request doesn't fire setState on an unmounted component.
  useEffect(() => () => {
    if (staleClearRef.current) clearTimeout(staleClearRef.current);
  }, []);
  // (the isRequestInFlight reset useEffect lives below, after isRequestInFlight
  // is declared at L~196 — must not reference a const before its TDZ binding
  // is initialised, which previously crashed startup with `Cannot access 'ot'
  // before initialization`.)
  // #508 — UI toggle: show the collapsible <ThinkingProcessContainer>?  When
  // OFF, only the spinner row stays visible (its CyclingVerb gets the same
  // dynamic text).  Default ON preserves today's UX.
  const [showThinkingTraces, setShowThinkingTraces] = useState(() => {
    try { return localStorage.getItem('chat_show_thinking_traces') !== 'false'; }
    catch { return true; }
  });
  const toggleShowThinkingTraces = useCallback(() => {
    setShowThinkingTraces((prev) => {
      const next = !prev;
      try { localStorage.setItem('chat_show_thinking_traces', next ? 'true' : 'false'); } catch {}
      return next;
    });
  }, []);

  const [shouldScroll, setShouldScroll] = useState(false);
  // Initialize false so the send button isn't disabled at boot.  The original
  // `true` was vestigial (no render spinner keyed on it); the queue/drain
  // effects at lines ~526 and ~539 are gated on messageQueue.length first, so
  // an initial-false value doesn't change their behavior.  `setLoading(true)`
  // still fires inside handleSend for every real request, which is what
  // ChatInputBar's send-button disabled state now keys on.
  const [loading, setLoading] = useState(false);
  const [messageQueue, setMessageQueue] = useState([]); // Queue for messages sent while loading or while local engine is booting
  const lastMessageSentAtRef = useRef(0); // Timestamp of last sent message
  // Bounded auto-retry counter for boot-window "Loading tools" fallbacks —
  // reset on the first non-loading response. See the resultData.loading gate.
  const loadingRetryRef = useRef(0);
  // #161 — pending setTimeout ids for the SPACED boot-window re-send. Tracked
  // so a non-loading response (turn resolved) or unmount can cancel them; a
  // stale retry must never resurface an old message after the turn is done.
  const loadingRetryTimersRef = useRef([]);
  // When this ChatInterface mounted — used to bound the engineReady send-gate
  // to ENGINE_BOOT_GRACE_MS so a never-ready local engine can't queue forever.
  const chatMountAtRef = useRef(Date.now());
  const [editingQueueId, setEditingQueueId] = useState(null); // Track which queue item is being edited
  // Local-engine readiness gate.  Defaults true (optimistic) — only flips
  // false when /api/llm/status reports `available:false`.  Once true,
  // sticky-true for the session.  See hooks/useLocalEngineReady.js for
  // the zero-regression contract.
  const engineReady = useLocalEngineReady();
  // requestId (state) feeds the worker's SET_REQUEST_ID effect; requestIdRef
  // is the current turn's id as handleDataReceived and the TTS player read it
  // (isOtherTurnEnvelope) without re-creating those callbacks per turn.
  // chatRetry.startTurn, at the send, and chatRetry.promoteHeardTurn, when
  // HARTOS takes up an open-mic final, are the ref's only writers.  There is no
  // state-sync effect: one wrote the state's value back after a later send
  // had already moved the ref on (two sends inside one frame, measured on a
  // copy in review), so for a moment the ref named the previous turn.
  const [requestId, setRequestId] = useState(null);
  const requestIdRef = useRef(null);
  // Per-msg_id dedup map.  The same priority=49 thinking trace can
  // arrive at handleDataReceived via THREE paths for a single chat
  // turn:
  //   1. WAMP (crossbarWorker → onmessage DATA_RECEIVED) — cloud-router path
  //   2. SSE (realtimeService.on('chat.response') → handleDataReceived)
  //   3. HTTP /chat final response (resultData.thinking_steps.forEach
  //      → handleDataReceived; see line ~3397 below)
  // Without dedup the UI renders each thinking step 1-3 times.  HARTOS
  // injects msg_id=uuid4().hex into every envelope at
  // core/peer_link/crossbar_publish.py:90 so the key is stable across
  // transports.  60s TTL covers slow autogen turns (1-2min) without
  // unbounded growth (cap 500 entries; prune entries older than TTL
  // on overflow).
  const seenMsgIdsRef = useRef(new Map());
  const [audioUrl, setAudioUrl] = useState(null);
  const messagesEndRef = useRef(null);
  const [userImage, setUserImage] = useState(null);
  const [selectedFile, setSelectedFile] = useState(null);
  const [showAgentsOverlay, setShowAgentsOverlay] = useState(false);
  const [fileUrl, setFileUrl] = useState(null);
  const connectionRef = useRef(null);
  const [displayedText, setDisplayedText] = useState('');
  const [showContent, setShowContent] = useState(false);
  const [connectionStatus, setConnectionStatus] = useState('Disconnected');
  const [messagesauto, setMessagesauto] = useState([]);
  const [codeContent, setCodeContent] = useState(null);
  const [isOpen, setIsOpen] = useState(false);
  const [error, setError] = useState(null);
  const [allAgents, setAllAgents] = useState([]);
  const [currentAgent, setCurrentAgent] = useState();
  const [agentsLoading, setAgentsLoading] = useState(true);
  const [agentFetchAttempts, setAgentFetchAttempts] = useState(0);
  const [conversationId] = useState(() => uuidv4());
  const messagesRef = useRef(messages);
  const currentAgentRef = useRef(currentAgent);
  const handleSendRef = useRef(null); // Stable ref for queue processor
  const handleStartRef = useRef(null); // Stable ref for auto-start mic when STT ready

  // ── HART OS shell bridge (utils/shellBridge.useShellBridge) ──
  // Inside HART OS this page is the desktop's one chat surface: the shell frames
  // it in its pinned assistant panel, routes the orb / command bar / "Ask" menu
  // text into this composer, and mirrors the turn on its orb lamp. A composed
  // send goes through handleSendRef, the same send a typed line takes.
  // Standalone Nunba has no parent window, so the hook does nothing there.
  useShellBridge({ setInputMessage, handleSendRef, textareaRef, loading });
  const [duration, setDuration] = useState(0);
  const [showTooltip, setShowTooltip] = useState(false);
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [intelligencePreference, setIntelligencePreference] = useState(
    () => localStorage.getItem('intelligence_preference') || 'auto'
  );
  // TB-Phase-B: when running inside pywebview's frameless mode, the toolbar
  // portals into NunbaTitleBar's right slot.  In browser mode (`null` slot)
  // it renders inline at its original position — zero regression.
  const titlebarSlot = useTitleBarRightSlot();
  const [backendHealth, setBackendHealth] = useState(null); // 'healthy' | 'degraded' | 'offline'
  const cloudAvailable = navigator.onLine; // true = cloud hevolve.ai reachable
  const [isRequestInFlight, setIsRequestInFlight] = useState(false); // true only during active HTTP request
  // #508 — reset latestThinkingText whenever a NEW turn fires so the spinner
  // doesn't show stale text from the previous turn before the first new emit.
  // Must live AFTER isRequestInFlight declaration (TDZ regression caught
  // 2026-05-11: minified `Cannot access 'ot' before initialization`).
  useEffect(() => {
    if (isRequestInFlight) setLatestThinkingText('');
  }, [isRequestInFlight]);
  const [agentRetryTrigger, setAgentRetryTrigger] = useState(0); // increment to retrigger fetchPrompts
  // #230: set with a retrigger that only refreshes the list and the open agent's record.
  const agentListOnlyRef = useRef(false);
  const [showAgentMentionList, setShowAgentMentionList] = useState(false);
  const [mentionFilter, setMentionFilter] = useState('');
  const [secretRequest, setSecretRequest] = useState(null);

  // Reactive token state — declared BEFORE the auto-refresh and storage-
  // listener useEffects below so their `[token]` deps arrays and inline
  // setToken closures are not in the TDZ (Temporal Dead Zone) when render
  // evaluates them.  Hoisted here from its original position lower in the
  // function body (post adba894d) to fix the boot-time
  // "Cannot access 'qt'/'ot' before initialization" minified TDZ error.
  // See Fix B docstring at the storage-listener useEffect for the
  // cross-tab / same-tab / poll sync rationale.
  const [token, setToken] = useState(() => localStorage.getItem('access_token'));

  // Auto-refresh guest token on relaunch — if guest_name exists but JWT is
  // missing or expired, silently re-register to get a fresh token.
  useEffect(() => {
    if (!isGuestMode || !guestName) return;
    const existingToken = localStorage.getItem('access_token');
    if (existingToken) return; // token still present, no refresh needed

    // Partial-cloud-state skip — useStorageSync set this sentinel when
    // user_data.json had user_id+email but access_token=null (the
    // Demopage:420 stale-const-token race).  In that state the user is
    // already logged in upstream — minting a fresh HART guest here
    // would clobber the cloud identity.  The login modal handles the
    // "complete signin" prompt instead (reads pending_cloud_email for
    // the hint).
    if (localStorage.getItem('pending_cloud_user_id')) {
      logger.log('[GUEST] Skipping auto-refresh — pending_cloud_user_id present, awaiting login');
      return;
    }

    (async () => {
      logger.log('[GUEST] Token missing — auto-refreshing with stored name:', guestName);
      // Canonical silentGuestRefresh helper — uses hardware-derived
      // device_id via /status so the backend returns our EXISTING
      // guest User (idempotent) instead of minting a new user_id,
      // preserving prompt_id→chat linkage in localStorage.
      const result = await silentGuestRefresh();
      if (!result) {
        logger.log('[GUEST] Auto-refresh failed — will show login modal on next action');
        return;
      }
      setToken(result.token);  // Fix B — same-tab React state mirror
      logger.log(
        result.existing
          ? '[GUEST] Token refreshed — same user, chat preserved'
          : '[GUEST] New guest user created (first-time device)',
      );
    })();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Fix B — reactive token + companion storage re-sync.
  //
  // Problem: localStorage.setItem('access_token', …) does NOT trigger
  // a React re-render, so Demopage's `token` state would stay stale
  // after an OtpAuthModal signin or useStorageSync hydrate.  That
  // staleness is what caused user_data.json.access_token to land as
  // null (the cloud-creds POST useEffect at :1925 captured token=null
  // at mount and never re-fired with the live value).
  //
  // Fix: listen for cross-tab storage events AND poll same-tab
  // localStorage on every mount/visibility tick so we catch in-page
  // setItem calls too (the standard `storage` event only fires for
  // OTHER tabs/windows).  When access_token changes, setToken triggers
  // a re-render and the cloud-creds POST useEffect re-fires with the
  // live value.
  //
  // Side-effect: also re-POST to /api/storage/set immediately on
  // token-change so user_data.json catches up without waiting for the
  // companionStatus.isRunning useEffect dep to flip.  Idempotent —
  // backend handles repeat writes with the same value.
  useEffect(() => {
    const syncToken = () => {
      const live = localStorage.getItem('access_token');
      if (live !== token) {
        setToken(live);
        // Also clear the pending-cloud-login sentinel — signin
        // completed, so the auto-guest-register skip is no longer
        // needed and the partial-state hint should disappear.
        if (live) {
          localStorage.removeItem('pending_cloud_user_id');
          localStorage.removeItem('pending_cloud_email');
        }
      }
    };
    window.addEventListener('storage', syncToken);
    // Same-tab signins don't fire 'storage' — poll on visibility.
    const onVis = () => { if (document.visibilityState === 'visible') syncToken(); };
    document.addEventListener('visibilitychange', onVis);
    // Same-tab same-window signins (SocialContext guestRecover / OtpAuthModal)
    // don't fire either of the above — 1s poll catches them.  Reading a
    // localStorage key is microseconds, so 1s interval is negligible.
    const pollId = setInterval(syncToken, 1000);
    // First-render catch-up in case a same-tab setItem already ran.
    syncToken();
    return () => {
      window.removeEventListener('storage', syncToken);
      document.removeEventListener('visibilitychange', onVis);
      clearInterval(pollId);
    };
  }, [token]);

  // Auto-open login modal on /local route if not authenticated
  useEffect(() => {
    if (isLocalRoute && !isAuthenticated) {
      setIsModalOpen(true);
    }
  }, [isLocalRoute]);

  // Keep refs in sync for unmount cleanup (avoids stale closure)
  useEffect(() => { messagesRef.current = messages; }, [messages]);
  useEffect(() => { currentAgentRef.current = currentAgent; }, [currentAgent]);
  // What this page shows, for an agent's own push (#20-D, ttsGuards
  // .agentPushPlaysHere): the agent whose chat is open, and whether the window
  // is visible.  Read when a push arrives, never kept.
  const agentInFront = () => ({
    promptId: currentAgentRef.current?.prompt_id,
    visible: typeof document === 'undefined' || document.visibilityState === 'visible',
  });

  // Backfill timestamp on any message added without one — every
  // setMessages call site (user send, assistant reply, system phase
  // events, restored history, orphan recovery, …) flows through this
  // single normalizer so the rendered chat shows consistent times
  // (ChatMessageList:486 conditionally renders message.timestamp).
  // Same value is persisted by saveMessagesToStorage so timestamps
  // survive navigation + reload.  Idempotent: subsequent renders see
  // every message timestamped, condition is false, no-op.  Latency:
  // single re-render pass (~ms) — backfill time tracks creation time
  // closely enough for chat UX.
  useEffect(() => {
    if (messages.some((m) => !m.timestamp)) {
      const now = new Date().toISOString();
      setMessages((prev) => prev.map((m) =>
        m.timestamp ? m : { ...m, timestamp: now }
      ));
    }
  }, [messages]);

  // Backend health check on mount — fast poll (3s) until healthy, then slow (30s)
  useEffect(() => {
    let intervalId = null;
    let isHealthy = false;
    const checkHealth = async () => {
      try {
        const data = await chatApi.health();
        const status = data.local?.available ? 'healthy' : 'degraded';
        setBackendHealth(status);
        // Once healthy, switch to slow polling
        if (!isHealthy && (status === 'healthy' || status === 'degraded')) {
          isHealthy = true;
          clearInterval(intervalId);
          intervalId = setInterval(checkHealth, 30000);
        }
      } catch {
        setBackendHealth('offline');
      }
    };
    checkHealth();
    // Fast poll every 3s during cold boot until backend responds
    intervalId = setInterval(checkHealth, 3000);
    return () => clearInterval(intervalId);
  }, []);

  // ── Capability announcements — tell user when models come online ──
  // ── System notifications (toasts, not chat messages) ──
  // All model status, capability announcements, and system alerts go here.
  // Auto-dismiss after 5s. Queued so multiple don't overlap.
  const [notifications, setNotifications] = useState([]);
  const notifIdRef = useRef(0);
  const pushNotification = useCallback(({ type = 'info', message, detail, duration = 5000 }) => {
    const id = ++notifIdRef.current;
    setNotifications(prev => [...prev.slice(-2), { id, type, message, detail }]); // keep max 3
    setTimeout(() => setNotifications(prev => prev.filter(n => n.id !== id)), duration);
  }, []);

  const CAPABILITY_LABELS = useMemo(() => ({
    stt: 'I can hear you now',
    tts: 'I can speak now',
    llm: 'Your Nunba is fully awake',
    vlm: 'I can see you now',
    audio_gen: 'I can compose music for you',
    video_gen: 'I can create videos for you',
  }), []);
  const announcedCapsRef = useRef(new Set());
  useEffect(() => {
    const startTime = Date.now();
    let pollId = null;
    // A page that is gone opens no mic: its timers are cleared below, and a
    // check already in flight stops here (rv_6e20: the first check was never
    // cleared, so a page left before it still opened a mic nothing closed).
    let gone = false;
    const poll = async () => {
      if (gone) return;
      if (Date.now() - startTime > 60000) { clearInterval(pollId); return; }
      try {
        const r = await fetch('/api/ai/bootstrap/status');
        if (gone || !r.ok) return;
        const data = await r.json();
        if (gone || !data.steps) return;
        for (const [type, step] of Object.entries(data.steps)) {
          if (step.status === 'ready' && !announcedCapsRef.current.has(type)) {
            announcedCapsRef.current.add(type);
            // Auto-start mic when STT is ready: the mic is on by default.
            // Nobody clicked it, so its turns go marked open_mic, and the
            // announcement says the mic is on.
            const opensMic = type === 'stt' && !isRecording && handleStartRef.current;
            const label = opensMic ? OPEN_MIC_CUE : CAPABILITY_LABELS[type];
            if (label) {
              pushNotification({ type: 'success', message: label });
            }
            if (opensMic) {
              handleStartRef.current();
            }
          }
        }
        if (data.phase === 'done') clearInterval(pollId);
      } catch { /* ignore */ }
    };
    pollId = setInterval(poll, 3000);
    // Initial check after 4s (give bootstrap time to start)
    const firstCheck = setTimeout(poll, 4000);
    return () => {
      gone = true;
      clearInterval(pollId);
      clearTimeout(firstCheck);
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Retry agent fetch when backend transitions to healthy/degraded after a failed cold-boot attempt
  useEffect(() => {
    if (
      (backendHealth === 'healthy' || backendHealth === 'degraded') &&
      allAgents.length === 0 &&
      agentFetchAttempts > 0
    ) {
      logger.log('Backend now reachable — retrying agent fetch (cold-boot recovery)');
      setAgentsLoading(true);
      setAgentRetryTrigger((prev) => prev + 1);
    }
  }, [backendHealth]); // eslint-disable-line react-hooks/exhaustive-deps

  const [isImageUploading, setIsImageUploading] = useState(false);
  // Synchronously hydrate auth state from localStorage on first render.
  // Without this, decryptedUserId stays null until the
  // localStorage→decrypt useEffect (Demopage.js ~line 2276) runs after
  // mount, and during that window `isAuthenticated` is false — which
  // makes the /local auto-open-modal effect fire and yank the user
  // back to the guest-login UI on every page reload mid-conversation
  // (live evidence 2026-05-12).  Decrypting here means the very
  // first render already knows whether a logged-in identity exists
  // in storage, so the modal stays closed and chat state can
  // continue.  Per-field try/catch keeps a stored-but-corrupt value
  // from blocking other fields.
  // Phase 7 — _hydrateLocalStorageField helper inlined.  Only remaining
  // call site was decryptedPhone below; the other identity fields now
  // derive from session.identity.* via useAuthSession (Phase 2).
  // Phase 2 of auth consolidation (commit c608135a Phase 1).  All
  // five identity-state variables below are derived from the canonical
  // useAuthSession() hook instead of being read independently from
  // localStorage at mount and patched via a rehydrate listener.  The
  // hook owns:
  //   • mount-time read (covers cold-start + useStorageSync race)
  //   • 'storage' / 'nunba:storage_hydrated' / 'nunba:auth_changed'
  //     event subscriptions
  //   • visibilitychange + 1s same-tab poll (covers SocialContext
  //     guestRecover, OtpAuthModal in-tab signin)
  //   • identity-stable equality short-circuit (no re-render on tick)
  //
  // The local useState variables are kept (same names) so the rest
  // of Demopage continues working unchanged — Phases 3-7 migrate the
  // setters away once every consumer reads from `session` directly.
  // For now the sync is one-way: session → local state.
  const session = useAuthSession();
  const [decryptedUserId, setDecryptedUserId] = useState(
    () => (session.status === 'cloud' ? session.identity.user_id : null)
  );
  const [decryptedPhone, setDecryptedPhone] = useState(() => {
    try {
      const v = localStorage.getItem('phone_number');
      return v ? decrypt(v) : null;
    } catch { return null; }
  });
  const [decryptedEmail, setDecryptedEmail] = useState(
    () => (session.status === 'cloud' ? session.identity.email : null)
  );
  const [isGuestMode, setIsGuestMode] = useState(
    () => session.status === 'guest'
  );
  const [guestName, setGuestName] = useState(
    () => session._raw.guest_name || ''
  );
  const [guestUserId, setGuestUserId] = useState(
    () => session._raw.guest_user_id || ''
  );

  // One-way sync: whenever the canonical session changes, push the
  // updated values into the local state variables.  Each setter uses
  // a functional-update with referential-equality short-circuit so
  // identical primitives don't churn the reconciler.
  useEffect(() => {
    const nextUserId =
      session.status === 'cloud' ? session.identity.user_id : null;
    const nextEmail =
      session.status === 'cloud' ? session.identity.email : null;
    const nextIsGuest = session.status === 'guest';
    const nextGuestName = session._raw.guest_name || '';
    const nextGuestUserId = session._raw.guest_user_id || '';
    setDecryptedUserId((p) => (p === nextUserId ? p : nextUserId));
    setDecryptedEmail((p) => (p === nextEmail ? p : nextEmail));
    setIsGuestMode((p) => (p === nextIsGuest ? p : nextIsGuest));
    setGuestName((p) => (p === nextGuestName ? p : nextGuestName));
    setGuestUserId((p) => (p === nextGuestUserId ? p : nextGuestUserId));
  }, [session]);
  const [guestNameConflict, setGuestNameConflict] = useState(null);
  const [uploadedImage, setUploadedImage] = useState(null);
  const [screenWidth, setScreenWidth] = useState(window.innerWidth);
  const [sessionExpiredMessage] = useState('');
  // (token + setToken are now hoisted above the auto-refresh useEffect
  // to avoid the TDZ error — see comment near line 222.)
  const isAuthenticated = (decryptedUserId && token) || isGuestMode;
  // Always fall back to 'guest' so we never ship empty/null user_id to chat
  // OR camera-frame POST.  Earlier behavior left this nullable, which caused
  // a silent mismatch: camera-frame POST applied its own 'guest' fallback
  // while chat sent ''. VisionService stored the frame under 'guest' but
  // chat_route looked it up under '' → 'no frame in store' → video-mode
  // LLM had no visual context.  Defaulting here means every consumer of
  // effectiveUserId sees the same non-empty value.  Cross-platform.
  const effectiveUserId = (isGuestMode ? guestUserId : decryptedUserId) || 'guest';
  // The open agent's questions shown in this chat (AgentOverlay chatAsks):
  // ask_id -> {state, card}, the card only while it is open here.  What the
  // chat's history keeps of an ask is its question and, once known, how it
  // closed (askChatMessage); never an answer.
  const [askStates, setAskStates] = useState({});
  // Read by the agent switch's delayed history load (withOpenChatAsks), which
  // runs after the overlay has moved the new chat's open asks into it.
  const askStatesRef = useRef(askStates);
  askStatesRef.current = askStates;
  const handleChatAsk = useCallback((event) => {
    const {askId, state, card} = event || {};
    if (!askId) return;
    setAskStates((prev) => ({...prev, [askId]: {state, card: state === 'open' ? card : undefined}}));
    // The one rule for what the chat keeps (AgentOverlay.chatMessagesAfterAsk).
    setMessages((prev) => chatMessagesAfterAsk(prev, event));
    if (state === 'open') setShouldScroll(true);
  }, []);
  // Asks the chat's history shows whose state this page does not know (a
  // reload): AgentOverlay reads them from HARTOS.
  const askIdsToCheck = messages
    .filter((m) => m && m.type === 'agent_ask' && !m.closed && !askStates[m.askId])
    .map((m) => m.askId);
  const [uploadedPdf, setUploadedPdf] = useState(null);
  const [pdfurl, setPdfurl] = useState(null);
  const [worker, setWorker] = useState(null);
  // Media mode: 'audio' (default — no idle video, plays server-pushed media),
  //             'video' (full video + idle filler), 'text' (no media at all)
  const [mediaMode, setMediaMode] = useState(() => localStorage.getItem('nunba_media_mode') || 'audio');
  const isTextMode = mediaMode === 'text';
  // A text-mode link (?isTextMode) sets the mode for the session: the agent's default never overrides it.
  const forcedModeRef = useRef(false);
  // Set while the mode changes to an agent's default, so it is not saved as the person's mode.
  const agentDefaultModeRef = useRef(false);
  // The narrow window's Display Mode menu (AgentSidebar: Text / Media Mode) changes the mode as the
  // mode menu does (changeMediaMode, declared below; called only after render): setting the mode
  // alone left Media Mode on the voice orb, the open agent's idle face never put back, while its
  // replies still showed the talking face (owner 8 Dec 2026, build #36).
  const setIsTextMode = (val, opts) => changeMediaMode(val ? 'text' : 'video', opts);
  const [isTrialExpired, setIsTrialExpired] = useState(false);
  const [currentInteractionType, setCurrentInteractionType] = useState('text');
  const [credits, setCredits] = useState(0);
  const [numPages, setNumPages] = useState(null);
  const [currentPage, setCurrentPage] = useState(1);

  const [progress, setProgress] = useState(0);
  const [text, setText] = useState('');
  const [isRecording, setIsRecording] = useState(false);
  const recognitionRef = useRef(null);

  const [scale, setScale] = useState(0.4);
  const containerRef = useRef(null);
  const [isMediaEnded, setIsMediaEnded] = useState(false);
  const [showCreateAgentForm, setShowCreateAgentForm] = useState(false);

  // #199 — per-agent unread counts.  Backend ships
  // /api/social/notifications/unread_by_source (commit 8e4ff64) which
  // returns {by_source: {sender_id: count}, total_unread}.  We fetch
  // on auth-state change + every 60s + when a 'notification' SSE event
  // arrives.  AgentSidebar reads this map and renders a red dot+count
  // on each agent's avatar.  Reuses existing socialApi client +
  // realtimeService listener — no new fetcher class, no new context.
  const [unreadBySource, setUnreadBySource] = useState({});
  useEffect(() => {
    if (!isAuthenticated) {
      setUnreadBySource({});
      return undefined;
    }
    let cancelled = false;
    const fetchUnread = async () => {
      try {
        const res = await fetch(
          `${SOCIAL_API_URL}/notifications/unread_by_source`,
          {headers: {Authorization: `Bearer ${token || localStorage.getItem('access_token') || ''}`}},
        );
        if (!res.ok) return;
        const data = await res.json();
        if (!cancelled && data?.by_source) {
          setUnreadBySource(data.by_source);
        }
      } catch (_e) { /* silent — non-critical badge */ }
    };
    fetchUnread();
    const id = setInterval(fetchUnread, 60000);
    // Refresh on every new notification event (realtimeService dispatches
    // 'notification' on both WAMP + SSE paths — see realtimeService.js:213).
    const unsub = realtimeService.on('notification', fetchUnread);
    return () => {
      cancelled = true;
      clearInterval(id);
      if (typeof unsub === 'function') unsub();
    };
  }, [isAuthenticated, token]);
  const [authFromUrl, setAuthFromUrl] = useState(() => {
    return localStorage.getItem('auth_source') === 'url';
  });
  const [requestIdFromCrossbar, setRequestIdFromCrossbar] = useState(null);
  const [idleVideoUrl, setIdleVideoUrl] = useState(null);
  // Idle URLs that failed to load: not tried again until the next agent listing (utils/idleFace).
  // Declared here, before the render reads it (the open agent's idle pick, changeMediaMode): read
  // before its declaration it threw on every render (TDZ; rv_page, 27 Nov).
  const failedIdleUrlsRef = useRef(new Set());
  const [isPlayingResponse, setIsPlayingResponse] = useState(false);

  const [waitingText, setWaitingText] = useState(null);
  const isSmallScreen = screenWidth < 768;
  const [companionStatus, setCompanionStatus] = useState(() => {
    const stored = localStorage.getItem('companionAppInstalled');
    return {
      isInstalled: stored === 'true',
      isRunning: false,
      showUI: false,
      lastChecked: null,
    };
  });
  const [animatingMessageIndex, setAnimatingMessageIndex] = useState(null);

  // Autonomous agent creation — auto-continuation loop trigger
  const [autoContinueFlag, setAutoContinueFlag] = useState(0);
  const autoContinueAbortRef = useRef(false);

  const [showNotification, setShowNotification] = useState(false);

  // ── Voice on or quiet (the chip) ──
  // Voice is on unless the person chose quiet (owner, 15 Dec 2026: "default is
  // speaker on and not off").  Nothing stored reads as 'granted', the same
  // answer utils/ttsGuards.initialTtsEnabled gives the speaker, so the chip
  // and the speaker agree at start.  Until 15 Dec nothing stored read as null
  // ("not yet asked"), which showed ProactiveConciergeCard; with stored
  // settings lost (C: at 0 bytes, 12 Dec) that left the page muted at every
  // launch.  The card's code is left as it was; nothing sets null now.
  const [speechConsent, setSpeechConsent] = useState(() => {
    try {
      const stored = localStorage.getItem('nunba_speech_consent');
      if (stored) return stored; // 'granted' | 'text_only'
      const legacyTts = localStorage.getItem('tts_enabled');
      if (legacyTts === 'false') return 'text_only';
      return 'granted';
    } catch (e) {
      return 'granted';
    }
  });

  // The speaker is on unless the person said off: quiet mode, or the speaker
  // icon switched off (utils/ttsGuards.initialTtsEnabled), so an "off"
  // survives a reload and a lost record does not mute the page.
  const [ttsEnabled, setTtsEnabled] = useState(() =>
    initialTtsEnabled((key) => localStorage.getItem(key)));
  // playPushedTts is a []-deps callback, so it reads the toggle through this
  // ref; the state value it would capture is the one from mount.
  const ttsEnabledRef = useRef(ttsEnabled);
  const [ttsSpeed, setTtsSpeed] = useState(() => {
    const stored = localStorage.getItem('tts_speed');
    return stored ? parseFloat(stored) : 1.0;
  });

  // Initialize TTS hook.  No voice is named (#305): nobody picks one on this
  // page, and the stored 'tts_voice' only ever held the page's own invented
  // Piper default, which Kokoro refused; the server picks the active voice.
  const tts = useTTS({
    speed: ttsSpeed,
    onError: (error) => console.error('TTS Error:', error),
  });
  // A barge-in: what the agent is saying now stops -- the live face, the
  // page's own voice and the pushed clip, which ends through the clip
  // player's own end path (so the page stops counting the agent as
  // speaking).  The message being said, when it is spoken sentence by
  // sentence and not finished, says none of its later sentences; the turn's
  // other messages and the next message still play (ttsClipPlayer
  // .cutSpeakingTurn).  A typed or addressed send does it at once.  An
  // open-mic final does it only when HARTOS takes it up (takeHeardTurn):
  // room talk the agent judges not meant for it does not cut the agent off
  // mid-sentence (review of 873f5a06).
  const cutEarlierSpeechRef = useRef(null);
  cutEarlierSpeechRef.current = () => {
    // First, so the face's stop below runs nothing more of the cut message
    // (rv_a36d F3; review of c5756875 #1/#2).
    cutSpeakingTurn();
    // #194: the cut line is let go, unnamed: no voice paces it now, so it shows whole over the
    // idle clip and types on by its clock elsewhere, as before #194.
    typeWithVoice(null, null);
    stopLiveAvatar();
    if (tts.isSpeaking) {
      tts.stop();
      setDuration(0);
      setAnimatingMessageIndex(null);
    }
    const ttsEl = document.getElementById('nunba-tts-audio');
    if (ttsEl && !ttsEl.paused) {
      ttsEl.pause();
      ttsEl.currentTime = 0;
    }
  };
  // An open-mic final HARTOS treats as a turn (its first trace, send, clip
  // or face, or an addressed reply) takes the current turn, and what the
  // agent was saying stops (cutEarlierSpeech).  False for anything else.
  const takeHeardTurnRef = useRef(null);
  takeHeardTurnRef.current = (rawId) => {
    if (!promoteHeardTurn(requestIdRef, rawId)) return false;
    cutEarlierSpeechRef.current();
    setRequestId(requestIdRef.current);
    return true;
  };

  const handleSpeechConsentDecision = useCallback(async (allowSpeak) => {
    const nextVal = allowSpeak ? 'granted' : 'text_only';
    setSpeechConsent(nextVal);
    setTtsEnabled(allowSpeak);
    try {
      localStorage.setItem('nunba_speech_consent', nextVal);
      localStorage.setItem('tts_enabled', allowSpeak ? 'true' : 'false');
    } catch (e) {}

    // Sync with canonical HARTOS consent API
    try {
      if (allowSpeak) {
        await consentApi.grant({ consent_type: 'voice_speech', scope: '*' });
      } else {
        await consentApi.revoke({ consent_type: 'voice_speech', scope: '*' });
      }
    } catch (err) {
      console.warn('[Consent] speech sync error:', err?.message || err);
    }

    const welcomeText = allowSpeak
      ? "Hello and welcome to Nunba! I am your personal intelligent companion. Everything here runs private by design on your terms. You can explore local AI models, connect custom agents, or contribute idle compute to earn better intelligence. How can I assist you today?"
      : "Welcome to Nunba! I have enabled quiet text mode. Everything here runs private by design on your terms. You can explore local AI models, connect custom agents, or contribute idle compute to earn better intelligence. How can I assist you today?";

    const starterMessage = {
      type: 'assistant',
      text: welcomeText,
      content: welcomeText,
      timestamp: new Date().toISOString(),
      messageId: `welcome-${Date.now()}`,
      isProactiveWelcome: true,
    };

    setMessages([starterMessage]);

    if (allowSpeak && tts && typeof tts.speak === 'function') {
      try {
        await tts.speak(welcomeText);
      } catch (ttsErr) {
        logger.warn('[TTS] Proactive welcome speak failed:', ttsErr?.message || ttsErr);
        if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
          try {
            const u = new SpeechSynthesisUtterance(welcomeText);
            window.speechSynthesis.speak(u);
          } catch (_) {}
        }
      }
    }
  }, [tts]);

  const toggleVoiceSpeechConsent = useCallback(async () => {
    const nextVal = speechConsent === 'granted' ? 'text_only' : 'granted';
    const allowSpeak = nextVal === 'granted';
    setSpeechConsent(nextVal);
    setTtsEnabled(allowSpeak);
    try {
      localStorage.setItem('nunba_speech_consent', nextVal);
      localStorage.setItem('tts_enabled', allowSpeak ? 'true' : 'false');
    } catch (e) {}
    try {
      if (allowSpeak) {
        await consentApi.grant({ consent_type: 'voice_speech', scope: '*' });
      } else {
        await consentApi.revoke({ consent_type: 'voice_speech', scope: '*' });
      }
    } catch (err) {
      console.warn('[Consent] speech toggle error:', err?.message || err);
    }
  }, [speechConsent]);

  // ── Client-side TTS -> the voice orb ──────────────────────────────────
  //
  // bb10f78cc ("VoiceVisualizer not animating during TTS playback", 2026-04-09)
  // fixed the orb with exactly one line: point audioRef at the element that is
  // speaking, so VoiceVisualizer can tap an analyser off it. At the time there
  // was one speak path — SSE-pushed audio — and that line lives in its handler.
  //
  // b6ee8fc0 (2026-05-20) added a SECOND speak path for local-backend replies
  // and did not carry the line across: tts.speak() plays through useTTS, which
  // raises tts.isSpeaking (the orb's `isActive` is `isPlayingResponse ||
  // tts.isSpeaking`, so the orb switches ON) while audioRef still points
  // wherever it last did. No analyser -> the draw loop takes its synthetic
  // branch, three fixed sines. That is the reported symptom: animation that
  // runs while audio plays but is not derived from it.
  //
  // Same one line, on the other path. Guarded on !paused so it only claims the
  // element when that element is what is actually making sound.
  //
  // A ref write, so no re-render: VoiceVisualizer re-reads audioRef every
  // animation frame and reconnects when the element changes.
  useEffect(() => {
    if (!tts.isSpeaking) return;
    const el = getTtsAudioElement();
    if (el && !el.paused) audioRef.current = el;
  }, [tts.isSpeaking]);

  // Persist media mode to localStorage: the PERSON's mode only.  A mode an agent opened in by its
  // default is not written, so the page's saved mode (read by NunbaChat and Agent.js) stays the
  // person's own choice (rv_page F3/F7).
  useEffect(() => {
    if (agentDefaultModeRef.current) {
      agentDefaultModeRef.current = false;
      return;
    }
    localStorage.setItem('nunba_media_mode', mediaMode);
  }, [mediaMode]);

  // The speaker toggle governs the clip the server pushes too (utils/
  // ttsGuards.shouldPlayPushedClip), and turning it off silences the reply
  // that is already playing instead of letting it finish.  tts.stop() is the
  // one stop: it pauses the shared element, and also stops browser PocketTTS
  // and clears the queue (a bare el.pause() did only the first).  `stop` is a
  // stable useCallback, so it is safe as a dep.
  useEffect(() => {
    ttsEnabledRef.current = ttsEnabled;
    if (ttsEnabled) return;
    tts.stop();
    setIsPlayingResponse(false);
    // #194: its clips are skipped now, so no voice paces the line waiting for one: let go.
    typeWithVoice(null, null);
  }, [ttsEnabled, tts.stop]); // eslint-disable-line react-hooks/exhaustive-deps

  // Persist TTS settings to localStorage
  useEffect(() => {
    localStorage.setItem('tts_enabled', ttsEnabled.toString());
    localStorage.setItem('tts_speed', ttsSpeed.toString());
  }, [ttsEnabled, ttsSpeed]);

  // ── Autonomous agent creation auto-continuation loop ──
  useEffect(() => {
    const MAX_AUTO_CONTINUE = 30;
    if (autoContinueFlag === 0) return;
    if (autoContinueFlag > MAX_AUTO_CONTINUE) {
      setMessages((prev) => [...prev, {
        type: 'system',
        content: 'Autonomous creation reached maximum iterations. Please continue manually or restart.',
      }]);
      setCurrentAgent((prev) => ({ ...prev, autonomous_creation: false }));
      return;
    }
    if (!currentAgent?.autonomous_creation) return;
    if (currentAgent?.agent_status === 'completed' || !currentAgent?.agent_status) return;

    autoContinueAbortRef.current = false;

    const timer = setTimeout(async () => {
      if (autoContinueAbortRef.current) return;
      try {
        // Show phase indicator
        const phaseLabel =
          currentAgent.agent_status === 'Creation Mode' ? 'Gathering agent details...' :
          currentAgent.agent_status === 'Review Mode' ? 'Reviewing agent workflows...' :
          currentAgent.agent_status === 'Evaluation Mode' ? 'Evaluating agent...' :
          'Processing...';
        setMessages((prev) => [...prev, { type: 'system', content: phaseLabel }]);

        // Each step the page sends on its own is a turn of this page,
        // started as handleSend starts one (chatRetry.startTurn), so its
        // reply's voice plays here (ttsGuards.shouldPlayPushedClip).  Sent
        // with no id, the server minted one this page did not know.
        const contTurn = startTurn(requestIdRef);
        setRequestId(contTurn);
        const contResult = await chatApi.chat({
          text: 'Yes, proceed with the next step',
          user_id: effectiveUserId,
          request_id: contTurn,
          agent_id: currentAgent?.id || 'local_assistant',
          agent_type: 'local',
          conversation_id: conversationId,
          prompt_id: currentAgent?.prompt_id,
          create_agent: true,
          autonomous_creation: true,
        });
        if (autoContinueAbortRef.current) return;

        const contData = contResult || {};
        const contText = contData.text || contData.response;
        setUploadedImage((shown) => pictureOf(contData) || shown);

        if (contText) {
          const contMessage = {
            type: 'assistant',
            content: contText,
            source: contData.source,
            servedBy: contData.served_by,
            nodeTier: contData.node_tier,
            persona: contData.persona,
            // The agent this turn was sent to (the server's id when it
            // minted one): only the open agent's replies name its persona.
            promptId: currentAgent?.prompt_id || contData.prompt_id,
            // The turn it ends: a send of this turn already showing these
            // words is this reply (constants/chatBubble.repeatsShownMessage).
            requestId: contTurn,
          };
          setMessages((prev) => (repeatsShownMessage(contMessage, prev) ? prev : [...prev, contMessage]));
          setShouldScroll(true);
        }

        if (contData.agent_status) {
          setCurrentAgent((prev) => {
            // Echo the SERVER-minted prompt_id on auto-continue turns too
            // (a default-agent-started creation has none locally).
            const sid = rememberServerPromptId(
              prev?.prompt_id, contData.prompt_id);
            return sid
              ? { ...prev, agent_status: contData.agent_status, prompt_id: sid }
              : { ...prev, agent_status: contData.agent_status };
          });
          if (contData.agent_status === 'completed') {
            // Agent done — present for reuse, then auto-execute if fully autonomous
            const wasAutonomous = currentAgent?.autonomous_creation;
            const originalTask = currentAgent?.original_task;
            const completedPid = currentAgent?.prompt_id || contData.prompt_id;
            setCurrentAgent((prev) => ({
              ...prev,
              create_agent: false,
              agent_status: 'Reuse Mode',
              available: true,
              prompt_id: prev?.prompt_id || contData.prompt_id,
              name: prev.name || 'Created Agent',
              // Keep autonomous_creation & original_task for auto-execute
            }));
            setAllAgents((prev) => {
              const exists = prev.some((a) => a.prompt_id === completedPid);
              if (!exists) return [...prev, { ...currentAgent, prompt_id: completedPid, create_agent: false, agent_status: null, available: true, name: currentAgent.name || 'Created Agent' }];
              return prev;
            });
            setMessages((prev) => [...prev, { type: 'system', content: 'Agent created successfully! You can now chat with your new agent.' }]);

            // If fully autonomous, auto-execute the original task with the new agent
            if (wasAutonomous && originalTask) {
              setMessages((prev) => [...prev, { type: 'system', content: 'Auto-executing your original request with the new agent...' }]);
              // Trigger one more continuation to run the agent with the original task
              setTimeout(async () => {
                try {
                  const execTurn = startTurn(requestIdRef);   // a turn of this page, as above
                  setRequestId(execTurn);
                  const execResult = await chatApi.chat({
                    text: originalTask,
                    user_id: effectiveUserId,
                    request_id: execTurn,
                    agent_id: currentAgent?.id || 'local_assistant',
                    agent_type: 'local',
                    conversation_id: conversationId,
                    // currentAgentRef is always fresh (kept in sync by the
                    // effect at the top) — explicit agent context first,
                    // then the completion response's id (review finding
                    // #20: server-first here let a stale/'0' server value
                    // beat an explicitly selected agent).
                    prompt_id: currentAgentRef.current?.prompt_id ||
                      contData.prompt_id,
                    create_agent: false,
                    autonomous_creation: false,
                  });
                  const execData = execResult || {};
                  const execText = execData.text || execData.response;
                  setUploadedImage((shown) => pictureOf(execData) || shown);
                  if (execText) {
                    // A REUSE turn of the new agent: its newest send is
                    // often this reply (repeatsShownMessage, as in handleSend).
                    const execMessage = {
                      type: 'assistant',
                      content: execText,
                      source: execData.source,
                      servedBy: execData.served_by,
                      nodeTier: execData.node_tier,
                      persona: execData.persona,
                      promptId: currentAgentRef.current?.prompt_id || contData.prompt_id,
                      requestId: execTurn,
                    };
                    setMessages((prev) => (repeatsShownMessage(execMessage, prev) ? prev : [...prev, execMessage]));
                    setShouldScroll(true);
                  }
                  // Clean up autonomous state
                  setCurrentAgent((prev) => ({
                    ...prev,
                    autonomous_creation: false,
                    original_task: null,
                    agent_status: 'Reuse Mode',
                  }));
                } catch (execErr) {
                  console.error('Auto-execute failed:', execErr);
                  setCurrentAgent((prev) => ({ ...prev, autonomous_creation: false, original_task: null }));
                }
              }, 1000);
            } else {
              setCurrentAgent((prev) => ({ ...prev, autonomous_creation: false, agent_status: null }));
            }
          } else {
            // Not complete yet — trigger next iteration
            setAutoContinueFlag((prev) => prev + 1);
          }
        } else {
          // No agent_status in response — might be done or error, stop loop
          setCurrentAgent((prev) => ({ ...prev, autonomous_creation: false }));
        }
      } catch (err) {
        console.error('Autonomous continuation failed:', err);
        setCurrentAgent((prev) => ({ ...prev, autonomous_creation: false }));
        setMessages((prev) => [...prev, { type: 'system', content: 'Autonomous creation interrupted. You can continue manually.' }]);
      }
    }, 1500);

    return () => {
      clearTimeout(timer);
      autoContinueAbortRef.current = true;
    };
  }, [autoContinueFlag]);

  // ── Message queue: auto-send next queued message when loading finishes ──
  // Also fires when engineReady transitions true→ (i.e., when a local-engine
  // boot completes), so messages typed during boot autopush exactly the same
  // way as messages typed during a previous in-flight request — and when the
  // agent list has named the agent a send routes as (agentsLoading).
  useEffect(() => {
    if (!loading && engineReady && !agentsLoading && messageQueue.length > 0) {
      const [next, ...rest] = messageQueue;
      setMessageQueue(rest);
      // Directly set inputMessage and call handleSend via ref on next tick
      // (an open-mic turn keeps its open_mic mark through the queue, and
      // goes with its own words, never through the input box).
      if (!next.openMic) setInputMessage(next.text);
      setTimeout(() => {
        if (handleSendRef.current) handleSendRef.current({ openMic: next.openMic === true, text: next.text });
      }, 50);
    }
  }, [loading, engineReady, agentsLoading]); // eslint-disable-line react-hooks/exhaustive-deps

  // ── A local engine that became ready settles the LLM setup cards on screen ──
  // (owner 2026-11-28: "when a task uses the same model at runtime, why show
  // that card").  engineReady is the session-long poll of the model server's
  // /health (hooks/useLocalEngineReady); its CONFIRMED turn from not-ready to
  // ready -- after an auto-setup, a card's own Auto Setup, or the server
  // finishing its load -- is the moment a card about a missing or failed LLM
  // stops being true.  Not its optimistic first true, which hid a new
  // install's onboarding card; a status card that would arrive while a
  // server is up is stopped where it is made instead (llmServerIsUp).  Not
  // while a request is in flight: the thinking row counts replies across a
  // request, and a card is one of them.
  const settleSetupCardsRef = useRef(false);
  const engineWasReadyRef = useRef(engineReady);
  useEffect(() => {
    if (engineReady && !engineWasReadyRef.current) settleSetupCardsRef.current = true;
    if (!engineReady) settleSetupCardsRef.current = false;
    engineWasReadyRef.current = engineReady;
    if (!settleSetupCardsRef.current || isRequestInFlight) return;
    settleSetupCardsRef.current = false;
    setMessages((prev) => settleLlmSetupCards(prev));
  }, [engineReady, isRequestInFlight]);

  // ── Safety: force-drain a stuck queue ──
  // The normal drain (effect above) only runs when `!loading && engineReady`.
  // If the queue can't drain because a request is still in flight (loading) OR
  // the local engine never reports ready (engineReady=false — e.g. a box whose
  // llama.cpp needs a GPU-binary upgrade), force-send the next item after a
  // bound.  For the engine-stuck case the bound must EXCEED ENGINE_BOOT_GRACE_MS
  // so the forced re-send clears the send-gate (grace expired) instead of just
  // re-queuing.  Without this an engine that never becomes ready stranded the
  // queue forever.
  useEffect(() => {
    if (messageQueue.length === 0) return;
    if (!loading && engineReady) return; // normal drain handles this
    const delay = !engineReady ? ENGINE_BOOT_GRACE_MS + 1000 : DEFAULT_ASSISTANT_SEND_HOLD_MS;
    const timer = setTimeout(() => {
      setMessageQueue((prev) => {
        if (prev.length === 0) return prev;
        const [next, ...rest] = prev;
        if (!next.openMic) setInputMessage(next.text);
        setTimeout(() => {
          if (handleSendRef.current) handleSendRef.current({ openMic: next.openMic === true, text: next.text });
        }, 50);
        return rest;
      });
    }, delay);
    return () => clearTimeout(timer);
  }, [messageQueue.length, loading, engineReady]); // eslint-disable-line react-hooks/exhaustive-deps

  // #161 — cancel any pending boot-window re-send timers on unmount so a
  // spaced retry can't fire (and resurface a stale message) after the chat
  // view is gone.
  useEffect(() => () => {
    loadingRetryTimersRef.current.forEach(clearTimeout);
    loadingRetryTimersRef.current = [];
  }, []);

  const isTextModeRef = useRef(isTextMode);
  const waitingTextRef = useRef(waitingText);
  const thinkingStartTimeRef = useRef(thinkingStartTime);
  const currentThinkingIdRef = useRef(currentThinkingId);

  useEffect(() => {
    isTextModeRef.current = isTextMode;
    waitingTextRef.current = waitingText;
    thinkingStartTimeRef.current = thinkingStartTime;
    currentThinkingIdRef.current = currentThinkingId;
  }, [isTextMode, waitingText, thinkingStartTime, currentThinkingId]);

  logger.log(companionStatus, showNotification, 'status of comp');

  // The agent URL the effect below last saw: a run with the same URL is a list read.
  const urlSeenRef = useRef(null);
  useEffect(() => {
    if (agentName) {
      // ?id=<prompt_id> from the gallery card tells apart two agents with one name.
      const agentId = new URLSearchParams(location.search).get('id');
      const sameUrl = urlSeenRef.current === `${agentName}${location.search}`;
      urlSeenRef.current = `${agentName}${location.search}`;
      let matchedAgent = matchAgentBySlug(allAgents, agentName, agentId);

      if (!matchedAgent) {
        matchedAgent = matchAgentBySlug(items, agentName, agentId);
      }

      if (matchedAgent) {
        if (
          (!currentAgent ||
          currentAgent.prompt_id !== matchedAgent.prompt_id)
          // An agent being made (Create) is in no list yet, and the URL still names the agent it
          // was made from: a list read took the person back there and the new agent's replies were
          // drawn in that chat (#205 review, walk38 18:02-18:17).  Only a new URL leaves it.
          && !(sameUrl && currentAgent?.create_agent)
        ) {
          const _switchFromId = currentAgent?.prompt_id || currentAgent?.id;
          if (_switchFromId && messages.length > 0) {
            logger.log(
              `💾 Saving ${messages.length} messages for agent: ${currentAgent.name}`
            );
            saveMessagesToStorage(messages, _switchFromId, currentAgent.name);
          }

          // Setup/install cards are system-global, not agent-scoped — carry
          // the live (non-dismissed) ones across the switch instead of wiping
          // them with the rest of the per-agent message list.
          const carriedSetup = messages.filter(isGlobalSetupCard);
          logger.log(
            `🧹 Clearing messages for agent switch to: ${matchedAgent.name} ` +
            `(carrying ${carriedSetup.length} setup card(s))`
          );
          setMessages(carriedSetup);
          // The last agent's picture closes with its chat, as a pick from the list closes it: the
          // page stays mounted across a switch the URL makes (#19, rv_fe8a M1).
          setUploadedImage(null);

          setCurrentAgent(matchedAgent);
          const _switchToId = matchedAgent.prompt_id || matchedAgent.id;
          if (_switchToId) {
            localStorage.setItem('active_agent_id', String(_switchToId));
          }
          // An open reads the agent's history from the server, never the cache: that read tells
          // HARTOS the agent was opened (#195 face; rv_278 C1).  This switch's other loads share it.
          forgetServerHistory(_switchToId);

          setTimeout(() => {
            const savedMessages = loadMessagesFromStorage(
              matchedAgent.prompt_id || matchedAgent.id
            );
            logger.log(
              `📥 Loading ${savedMessages.length} messages for agent: ${matchedAgent.name}`
            );
            // Re-merge the carried system setup cards on top of the new
            // agent's history, deduped by jobType: a same-id card collapses
            // to one (idempotent), distinct cards all stay visible.  The
            // agent's questions still open in its chat go back in too: the
            // overlay moved them into the chat before this load replaced it.
            setMessages(withOpenChatAsks(
              mergeCarriedSetupCards(savedMessages, carriedSetup), askStatesRef.current));
          }, 100);

        }
      }
    }
  }, [allAgents, agentName, location.search]);

  useEffect(() => {
    // restore-on-mount: the stored chat for the last active agent is in
    // localStorage already; waiting for /prompts + /agents/sync to return
    // left the chat empty for as long as boot made those slow (3-7 s warm,
    // far longer while HARTOS loads).  Merge, never replace: a message sent
    // in the meantime is newer than storage.  Routes that name an agent, and
    // embeds, keep the existing restore (the agent switch loads its own).
    if (agentName || embeddedMode) return;
    const activeId = localStorage.getItem('active_agent_id');
    const stored = readLocalMessages(activeId);
    if (stored && stored.length > 0) {
      // The stored list holds a /chat answer as its line; so does the live one
      // before the merge, or both show (review rv_card1 P5a).
      setMessages((prev) => mergeRestoredMessages(stored, settleLlmSetupCards(prev, {status: false})));
    }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    return () => {
      // Save messages when component unmounts (using refs to avoid stale closure)
      const _unmountId = currentAgentRef.current?.prompt_id || currentAgentRef.current?.id;
      if (_unmountId && messagesRef.current.length > 0) {
        logger.log(
          `💾 Component unmount: Saving ${messagesRef.current.length} messages for ${currentAgentRef.current.name}`
        );
        saveMessagesToStorage(messagesRef.current, _unmountId, currentAgentRef.current.name);
      }
    };
  }, []);

  // Load avatar voice clone when agent has a teacher_avatar_id: the OPEN agent's own, or the
  // page's agent only while no agent is open (an open agent with no avatar speaks in a stock
  // voice, never as the page's default agent: owner 12-02, Einstein shown as another face).
  useEffect(() => {
    const avatarId = (currentAgent || agentData)?.teacher_avatar_id;
    if (avatarId && ttsEnabled) {
      tts.loadAvatarVoice(avatarId).then((ok) => {
        if (ok) logger.log(`Avatar voice loaded for avatar ${avatarId}`);
      });
    }
  }, [currentAgent?.teacher_avatar_id, agentData?.teacher_avatar_id, ttsEnabled]);

  useEffect(() => {
    const listOnly = agentListOnlyRef.current && Boolean(currentAgentRef.current);
    agentListOnlyRef.current = false;
    // The list comes through the cache (chatApi.getPrompts).  A #230 re-read, and a retry while
    // the page holds no agent (the server still starting), ask the server itself: a cached list
    // would hide an agent built since, or keep an empty boot-time answer.
    const freshList = listOnly || allAgents.length === 0;
    if (agentData && !listOnly) {
      setCurrentAgent(agentData);
    }

    const fetchPrompts = async () => {
      failedIdleUrlsRef.current = new Set(); // a new listing may carry a clip made since (rv_page F4)
      try {
        let allAgents = [];

        // ── Fetch from LOCAL backend first (offline-first) via existing chatApi ──
        try {
          const localResult = await chatApi.getPrompts(effectiveUserId, {fresh: freshList});
          // Backend returns { prompts: [...], success: true, ... }
          const responseData = localResult || {};
          const promptsArray = responseData.prompts || responseData;
          // Ensure we have an array before calling .map
          const localAgents = Array.isArray(promptsArray)
            ? promptsArray.map((a) => ({...a, _isLocal: true}))
            : [];
          logger.log('Fetched local agents via chatApi:', localAgents.length);
          allAgents = localAgents;
        } catch (localError) {
          console.warn('Local backend not available:', localError.message);
        }

        // #230: a re-read asked for while an agent is open (All Agents opened, or its face still
        // waiting for its idle clip) refreshes the list and the open agent's own record, then stops:
        // it never chooses an agent again, so a chat in hand or a creation in progress stays as it
        // is.  A listed empty value never erases a known one (the #199 rule of the sync merge below).
        // Live on #37, 9 Dec: an idle clip made at 01:10 never reached the page open since before it.
        if (listOnly) {
          if (allAgents.length > 0) {
            const listed = (a) => allAgents.find((r) => agentKey(r) === agentKey(a));
            const held = (row) => Object.fromEntries(
              Object.entries(row).filter(([, v]) => v !== '' && v != null));
            // A synced record newer than the listing keeps its own values (the sync rule below);
            // the listing still brings its idle clip, which only it carries (review rv_page_NO F1).
            const merged = (a) => {
              const row = held(listed(a));
              if (!(a._isSynced && (a.updated_at || '') > (listed(a).updated_at || ''))) return {...a, ...row};
              // Its empty values erase nothing: /agents/sync stamps every record as updated now and
              // stores image_url '', so each card kept the stock picture (#315, owner 17 Dec).
              return {...a, ...row, ...held(a), ...(row.fillers ? {fillers: row.fillers} : {})};
            };
            setAllAgents((prev) => [
              ...prev.map((a) => (listed(a) ? merged(a) : a)),
              ...allAgents.filter((r) => !prev.some((a) => agentKey(a) === agentKey(r))),
            ]);
            setCurrentAgent((prev) => (prev && listed(prev) ? merged(prev) : prev));
          }
          return;
        }

        // Local /prompts already merges HARTOS + cloud agents — no separate cloud call needed

        // Multi-device agent sync (authenticated users only).  Gated on the
        // cloud session, not the user id alone: the id is known from storage
        // before useStorageSync restores the token, and a sync sent then went
        // out with no token, got 401 and never ran again (live 2026-11-25).
        const mergeSyncedAgents = async () => {
          if (decryptedUserId && !isGuestMode && session.status === 'cloud') {
            try {
              const syncRes = await chatApi.getAgentSync();
              const syncAgents = syncRes?.agents || [];
              syncAgents.forEach((syncAgent) => {
                const exists = allAgents.some(
                  (a) => String(a.prompt_id) === String(syncAgent.prompt_id)
                );
                if (!exists) {
                  allAgents.push({ ...syncAgent, _isSynced: true });
                } else {
                  // Merge: prefer newer updated_at
                  const idx = allAgents.findIndex(
                    (a) => String(a.prompt_id) === String(syncAgent.prompt_id)
                  );
                  if (idx >= 0 && syncAgent.updated_at > (allAgents[idx].updated_at || '')) {
                    // An empty value in the stored record never erases the
                    // listed one: the record keeps image_url '' while the
                    // listing carries the looked-up portrait, and the card fell
                    // to the stock face (owner 12-08, #199 #125).
                    const held = Object.fromEntries(
                      Object.entries(syncAgent).filter(([, v]) => v !== '' && v != null)
                    );
                    allAgents[idx] = { ...allAgents[idx], ...held, _isSynced: true };
                  }
                }
              });
              logger.log('Synced agents from server:', syncAgents.length);
            } catch (syncErr) {
              console.warn('Agent sync not available:', syncErr.message);
            }
          }
        };

        // Choose the agent as soon as the local list names it; wait for the
        // sync only when the saved agent may exist on another device alone.
        // Measured 2026-10-02: /agents/sync took 2 min 15 s after a restart,
        // and until an agent is chosen sends wait in the queue (agentsLoading).
        const savedAgentId = localStorage.getItem('active_agent_id');
        const isSavedAgent = (a) =>
          String(a.prompt_id) === String(savedAgentId) ||
          String(a.id) === String(savedAgentId);
        const knownLocally = allAgents.length > 0 &&
          (!savedAgentId || allAgents.some(isSavedAgent));
        if (!knownLocally) await mergeSyncedAgents();

        logger.log('Total merged agents:', allAgents);
        setAllAgents(allAgents);

        // #238: an agent being made (Create) is in no list until it is made, so the restore below
        // found no agent and opened another (its chat's ghost, or the default), and the URL effect
        // then opened the URL's agent: the answer to the new agent's question went to Quick Lesson
        // (#38, 9 Dec: re-read 18:00:24, answer msg_1796819467532_qin3l5 at 18:01:07).  It stays open,
        // returning as the ghost branch below does (nothing after the choice runs for an unlisted agent).
        const making = currentAgentRef.current;
        if (making?.create_agent && savedAgentId && !allAgents.some(isSavedAgent)
            && String(making.prompt_id || making.id) === String(savedAgentId)) return;

        // Restore last active agent from localStorage
        if (savedAgentId && allAgents.length > 0) {
          const savedAgent = allAgents.find(isSavedAgent);
          if (savedAgent) {
            logger.log('Restoring active agent:', savedAgent.name);
            setCurrentAgent(savedAgent);
            // fetchPrompts re-runs on agentRetryTrigger /
            // decryptedUserId churn mid-conversation.  Chat is
            // append-only, so saved and live form a superset chain:
            // whichever has MORE messages already contains the other.
            // Pick the longer.  This preserves both first-mount
            // restore AND mid-conversation live state without needing
            // a per-message dedup key (most non-user message types
            // are id-less, see comment at NunbaChatProvider:982).
            // Regression guard 2026-05-11 (overwrite caused live loss).
            const savedMessages = loadMessagesFromStorage(savedAgent.prompt_id || savedAgent.id);
            // Merge, never replace: a message sent before this fetch
            // returned (first chat after install) is newer than storage.
            // A /chat answer card on screen is merged as the line storage
            // keeps for it (review rv_card1 P5a: a sign-in showed it twice).
            setMessages((prev) => mergeRestoredMessages(savedMessages, settleLlmSetupCards(prev, {status: false})));
          } else {
            // Orphan-chat recovery: savedAgentId is valid but the
            // agent isn't in allAgents (server sync failed, backend
            // minted a new guest user before the idempotent fix, or
            // the agent was deleted server-side).  If we still have
            // localStorage chat for it, synthesize a ghost agent so
            // the user can see their conversation and decide whether
            // to keep going or switch.  The stored chat payload has
            // agentName metadata — use that for the label.
            try {
              const stored = localStorage.getItem(`chat_messages_${savedAgentId}`);
              if (stored) {
                const parsed = JSON.parse(stored);
                // The same settling readLocalMessages does (review rv_card1 P7).
                const orphanMessages = settleLlmSetupCards(Array.isArray(parsed?.messages) ? parsed.messages : []);
                if (orphanMessages.length > 0) {
                  const ghost = {
                    prompt_id: Number(savedAgentId),
                    id: `orphan_${savedAgentId}`,
                    name: parsed.agentName || 'Previous Session',
                    type: 'orphan',
                    _isOrphan: true,
                    lastUpdated: parsed.lastUpdated,
                  };
                  logger.log(
                    `Recovered orphan chat for agent ${savedAgentId} ` +
                    `("${ghost.name}", ${orphanMessages.length} messages)`
                  );
                  allAgents.push(ghost);
                  setAllAgents([...allAgents]);
                  setCurrentAgent(ghost);
                  // Append-only superset rule (same as savedAgent
                  // branch above) — pick whichever timeline is longer.
                  setMessages((prev) =>
                    orphanMessages.length > prev.length ? orphanMessages : prev
                  );
                  // Skip the "default agent" fallback below so we
                  // don't clobber the ghost we just restored.
                  return;
                }
              }
            } catch (orphanErr) {
              console.warn('Orphan chat recovery failed:', orphanErr.message);
            }
            logger.log(`Saved agent ${savedAgentId} not found and no orphan chat — falling back to default`);
          }
        }

        // If still no current agent, prefer the built-in default (local_assistant).
        // Never auto-select a user-created agent — those have full agentic prompts
        // that would make a simple "hi" trigger an autonomous agent workflow.
        if (!savedAgentId || !allAgents.find(isSavedAgent)) {
          if (allAgents.length > 0) {
            const defaultAgent =
              allAgents.find(a => a.id === 'local_assistant') ||
              allAgents.find(a => a.is_default === true) ||
              allAgents.find(a => a.type === 'local' && !a.create_agent) ||
              allAgents[0];
            setCurrentAgent(defaultAgent);
            // Symmetric with the saved-agent restore at line 769-771 and
            // the orphan recovery at line 821 — when the fallback default
            // is selected on a fresh boot, load any prior conversation
            // for THIS agent from localStorage.  Without this the user
            // sees an empty chat even though their previous default-agent
            // history is intact in storage (whatsapp/teams expectation:
            // navigation back shows last conversation, not a clean slate).
            const _defaultId = defaultAgent?.prompt_id || defaultAgent?.id;
            if (_defaultId) {
              localStorage.setItem('active_agent_id', String(_defaultId));
            }
            if (defaultAgent?.prompt_id) {
              const savedMessages = loadMessagesFromStorage(defaultAgent.prompt_id);
              // Same append-only superset rule as the savedAgent +
              // orphan branches above — pick whichever timeline is
              // longer, preserving both first-mount restore AND
              // mid-conversation live state.
              setMessages((prev) => mergeRestoredMessages(savedMessages, settleLlmSetupCards(prev, {status: false})));
            }
          }
        }

        // The agent is chosen: release queued sends now, then merge the
        // other-device agents into the list without choosing again.
        setAgentsLoading(false);
        if (knownLocally) {
          allAgents = [...allAgents];
          await mergeSyncedAgents();
          setAllAgents(allAgents);
        }
      } catch (error) {
        console.error('Error fetching agents:', error);
        setAllAgents([]);
      } finally {
        setAgentsLoading(false);
        setAgentFetchAttempts((prev) => prev + 1);
        fireOnReady();
      }
    };
    fetchPrompts();
  }, [agentData, decryptedUserId, agentRetryTrigger, session.status]);

  // HART welcome: previously injected a fake assistant message which prevented
  // the empty-state welcome view (agent name + starter chips) from showing.
  // Removed — the default agent now shows the same clean welcome view as all
  // other agents. The HART name is displayed in the agent heading instead.

  // Proactive LLM status check — diagnose hardware + software state and act accordingly
  // Handles: GPU binary w/o GPU, CPU binary w/ GPU, GPU occupied, model too big,
  // mmproj missing, nothing available, etc. Server-side compute determines model choice.
  // Tier-1 global capability card lives in component state (NOT the per-agent
  // message stream) so it survives agent morphing. See LlmUpgradeCard.
  const [versionUpgrade, setVersionUpgrade] = useState(null);
  const llmCheckedRef = useRef(false);
  // On a fresh-install first boot the webview mounts BEFORE Flask listens, so
  // a once-only check died silently and no card appeared until the next
  // restart. Un-latch on failure and retry (bounded) until the backend
  // answers once — mirrors the agentRetryTrigger pattern below.
  const llmCheckAttemptsRef = useRef(0);
  const [llmCheckRetry, setLlmCheckRetry] = useState(0);
  useEffect(() => {
    if (llmCheckedRef.current) return;
    llmCheckedRef.current = true;
    const retryLater = () => {
      llmCheckAttemptsRef.current += 1;
      if (llmCheckAttemptsRef.current > 24) return; // ~2 min, then give up
      llmCheckedRef.current = false;
      setTimeout(() => setLlmCheckRetry((r) => r + 1), 5000);
    };
    (async () => {
      try {
        // ?full=1 — this one-shot setup/first-run check needs the full
        // diagnosis (version_upgrade, recommended, diagnosis.action). The
        // default /api/llm/status is now the cheap liveness path used by the
        // send-gate poller (hooks/useLocalEngineReady); only this path pays the
        // verified-inference + hardware diagnose cost.
        const res = await fetch('/api/llm/status?full=1');
        if (!res.ok) { retryLater(); return; }
        const data = await res.json();

        // Tier-1 (global) capability: llama.cpp binary version upgrade. Agent-
        // independent — a newer binary helps EVERY agent (grammar-constrained
        // tool output unblocks autonomous goals, #124/#134) — so it surfaces even
        // when the LLM is already running fine, i.e. before the setup_needed gate.
        // Dismiss is keyed by target build so a NEWER release re-surfaces later.
        try {
          const vu = data.version_upgrade;
          if (vu && vu.available) {
            const dismissKey = `hart_llm_upgrade_dismissed_b${vu.required_build || 'latest'}`;
            if (!localStorage.getItem(dismissKey)) {
              // Global state, NOT the per-agent message stream — the card must
              // survive agent morphing (capability is agent-independent).
              setVersionUpgrade({
                current_build: vu.current_build,
                required_build: vu.required_build,
                queued: !!vu.pending_restart,
                dismissKey,
              });
            }
          }
        } catch { /* version_upgrade is best-effort; never block setup on it */ }

        if (!data.setup_needed || !data.recommended) return;

        const rec = data.recommended;
        const diag = data.diagnosis || {};
        const action = diag.action || 'download_all';
        const sizeLabel = rec.size_mb >= 1024
          ? `${(rec.size_mb / 1024).toFixed(1)}GB`
          : `${rec.size_mb}MB`;

        // Actions that can proceed automatically (model/binary available or fixable)
        const autoActions = ['start', 'start_cpu', 'upgrade_binary', 'download_mmproj', 'downgrade_model'];
        const needsDownload = ['download_model', 'install_binary', 'download_all'];

        if (autoActions.includes(action)) {
          // Auto-start: server-side diagnose() already computed the right model + mode
          const statusMsgs = {
            start: `Starting ${rec.model_name} (${rec.gpu_mode})...`,
            start_cpu: diag.gpu_occupied
              ? `GPU is occupied by another model (${diag.gpu_free_gb?.toFixed(1)}/${diag.gpu_total_gb?.toFixed(1)}GB free). Starting ${rec.model_name} in CPU mode...`
              : `GPU build not available. Starting ${rec.model_name} in CPU mode...`,
            upgrade_binary: `GPU detected (${diag.gpu_name || 'CUDA'}) but llama.cpp is CPU-only. Upgrading to CUDA build and starting ${rec.model_name}...`,
            download_mmproj: `${rec.model_name} found but vision projector is missing. Downloading mmproj and starting...`,
            downgrade_model: `${rec.model_name} is too big for available compute (${diag.compute_budget_mb}MB budget). Selecting a smaller model that fits...`,
          };
          pushNotification({
            type: 'info',
            message: statusMsgs[action] || 'Setting up...',
          });
          try {
            const setupRes = await fetch('/api/llm/auto-setup', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({}),
            });
            const setupData = await setupRes.json();
            if (setupData.success) {
              pushNotification({
                type: 'success',
                message: 'Your Nunba is fully awake',
                detail: setupData.model_name,
              });
            } else if (await llmServerIsUp()) {
              // A model server answers although this start did not say so
              // (another process's start finished first): nothing failed for
              // the person, so no warning and no card (review rv_card1 P1).
              logger.log('Auto-setup did not report success, but a model server answers; no failure shown');
            } else {
              pushNotification({
                type: 'warning',
                message: setupData.message || 'Setup needs attention',
              });
              // Fall through to show setup card
              setMessages((prev) => [...prev, {
                type: 'llm_setup_card',
                content: setupData.message || 'Auto-start failed. Try again or configure manually.',
                setupCard: {
                  model_name: rec.model_name,
                  model_index: rec.model_index,
                  size_mb: rec.size_mb,
                  gpu_mode: rec.gpu_mode,
                  description: rec.description,
                },
              }]);
            }
          } catch {
            setMessages((prev) => [...prev, {
              type: 'system',
              content: `Failed to auto-start. The server may not be ready yet.`,
            }]);
          }
        } else if (needsDownload.includes(action)) {
          // A model server answers /health while the full check asked for a
          // download: the model in use is serving, so no card (review
          // rv_card1 P2).
          if (await llmServerIsUp()) return;
          // Needs download — show setup card for user consent (don't download without asking)
          const cardMsgs = {
            download_model: `No suitable model found on disk. I recommend ${rec.model_name} (${rec.gpu_mode}, ~${sizeLabel}).`,
            install_binary: `Model found but llama.cpp server is not installed. Click "Auto Setup" to install it and start.`,
            download_all: `No local AI setup found. I recommend ${rec.model_name} (${rec.gpu_mode}, ~${sizeLabel}) for offline chat and agents.`,
          };
          setMessages((prev) => [...prev, {
            type: 'llm_setup_card',
            content: cardMsgs[action] || diag.message,
            setupCard: {
              model_name: rec.model_name,
              model_index: rec.model_index,
              size_mb: rec.size_mb,
              gpu_mode: rec.gpu_mode,
              description: rec.description,
            },
          }]);
        }
      } catch {
        // Backend not ready yet (fresh-install first boot) — retry until it
        // answers so the upgrade/setup cards fire without needing a restart.
        retryLater();
      }
    })();
  }, [llmCheckRetry]);

  // Retry fetchPrompts when backend is offline and no agents loaded
  useEffect(() => {
    if (agentsLoading || allAgents.length > 0 || agentFetchAttempts >= 5) return;
    const retryDelay = 3000 * Math.min(agentFetchAttempts + 1, 3);
    const retryTimer = setTimeout(() => {
      setAgentRetryTrigger((prev) => prev + 1);
    }, retryDelay);
    return () => clearTimeout(retryTimer);
  }, [agentsLoading, allAgents.length, agentFetchAttempts]);

  useEffect(() => {}, [audioUrl, videoUrl]);

  useEffect(() => {
    const getUrlParams = () => {
      const searchParams = new URLSearchParams(window.location.search);
      const params = {
        agentName: searchParams.get('agent_name')?.trim(),
        // SECURITY: token param removed — tokens must come from auth flow, not URL
        token: null,
        userId: searchParams.get('userid')?.trim(),
        email: searchParams.get('email')?.trim(),
        isTextMode: searchParams.get('text_mode')?.trim() === 'true' || false,
      };
      logger.log('[Debug]: Extracted URL params:', params);
      return params;
    };

    const encryptValue = (value) => {
      try {
        if (!value || !SECRET_KEY) {
          console.warn('[Encryption Warning]: Missing value or SECRET_KEY');
          return null;
        }
        const encrypted = encrypt(value);
        logger.log('[Encryption]: Value encrypted successfully');
        return encrypted;
      } catch (error) {
        console.error('[Encryption Error]: Failed to encrypt value', error);
        return null;
      }
    };

    const storeEncryptedItem = (key, value) => {
      try {
        const encrypted = encryptValue(value);
        if (encrypted) {
          localStorage.setItem(key, encrypted);
          logger.log(`[LocalStorage]: Set ${key} =`, encrypted);
          return true;
        } else {
          console.warn(
            `[LocalStorage Warning]: Encrypted value for ${key} is null`
          );
        }
      } catch (error) {
        console.error(`[LocalStorage Error]: Failed to store ${key}`, error);
      }
      return false;
    };

    const params = getUrlParams();
    let paramsFound = false;

    // SECURITY: URL-based token injection removed (S8 vulnerability).
    // Tokens must be obtained through the proper auth flow (login/register),
    // not passed via URL parameters which can be leaked in logs and referrer headers.
    if (params.token) {
      console.warn('[Auth]: URL token parameter ignored for security reasons');
    }

    if (params.userId) {
      logger.log('[UserID]: Found userId in URL:', params.userId);
      if (storeEncryptedItem('user_id', params.userId)) {
        paramsFound = true;
      }
    } else {
      console.warn('[UserID Warning]: No userId found in URL');
    }

    if (params.email) {
      logger.log('[Email]: Found email in URL:', params.email);
      if (storeEncryptedItem('email_address', params.email)) {
        paramsFound = true;
      }
    } else {
      console.warn('[Email Warning]: No email found in URL');
    }
    if (params.isTextMode) {
      forcedModeRef.current = true; // a text-mode link is not overridden by the agent's default
      setIsTextMode(true, {remember: false}); // the link's mode, not the person's choice for an agent
      logger.log('[Text Mode]: Text mode enabled from URL');
    }
    if (paramsFound) {
      setDecryptedUserId(params.userId || '');
      setDecryptedEmail(params.email || '');
      localStorage.setItem('auth_source', 'url');
      setAuthFromUrl(true);

      logger.log('[Auth Source]: Authentication data set from URL parameters');
    } else {
      logger.log('[Init]: No URL parameters found for authentication.');
    }
  }, []);

  useEffect(() => {
    const adjustScale = () => {
      if (containerRef.current) {
        const containerHeight = containerRef.current.clientHeight;
        const targetHeight = containerHeight * 0.95;
        setScale(targetHeight / 842);
      }
    };

    adjustScale();
    window.addEventListener('resize', adjustScale);
    return () => window.removeEventListener('resize', adjustScale);
  }, [scale]);
  useEffect(() => {
    const handleResize = () => setScreenWidth(window.innerWidth);
    window.addEventListener('resize', handleResize);
    return () => window.removeEventListener('resize', handleResize);
  }, []);

  const getChatStorageKey = (promptId) => {
    return `chat_messages_${promptId}`;
  };

  // `name` is the name of the agent whose id is promptId.  Every caller passes
  // it: currentAgent in this closure can be another agent (a stale render).
  const saveMessagesToStorage = (messages, promptId, name) => {
    // Setup cards alone are not this agent's chat.  An agent switch keeps
    // them on screen (isGlobalSetupCard), and a save inside the switch wrote
    // them over the agent's stored conversation: 2026-11-04, agents 54,
    // local_assistant, 49 and 1793365100141 (utils/serverChatHistory).
    // Asked of the list as it is on screen, before any card is settled into
    // a plain line (review of #45: a settled line would pass this guard).
    if (!promptId || !holdsAgentChat(messages)) return;
    // An LLM setup card is never kept as it stood: the live status check
    // decides it again on every load (utils/serverChatHistory
    // settleLlmSetupCards), for the localStorage copy and the /conversation
    // row alike.
    const kept = settleLlmSetupCards(messages);

    try {
      const storageKey = getChatStorageKey(promptId);
      const chatData = {
        agentId: promptId,
        agentName: name,
        lastUpdated: new Date().toISOString(),
        messageCount: kept.length,
        messages: kept,
      };
      const value = JSON.stringify(chatData);
      try {
        localStorage.setItem(storageKey, value);
      } catch (error) {
        // #205: the page's localStorage was full (measured 9 Dec on #37: 10,484,252 of
        // 10,485,760 bytes), so every save that grew a chat threw here and the chat was
        // lost (agent 359's 8 Dec stories; 362, 364 and 365 never stored).  Setup cards are
        // system state, never an agent's conversation (isSetupCard), and the live ones ride
        // along on screen (isGlobalSetupCard): the other agents' stored copies give theirs
        // up, then this save is tried once more.
        if (error?.name !== 'QuotaExceededError') throw error;
        const prefix = getChatStorageKey('');
        for (let i = localStorage.length - 1; i >= 0; i -= 1) {
          const key = localStorage.key(i);
          if (key && key !== storageKey && key.startsWith(prefix)) {
            let other = null;
            try {
              other = JSON.parse(localStorage.getItem(key));
            } catch (parseError) {
              if (!(parseError instanceof SyntaxError)) throw parseError;
            }
            const list = Array.isArray(other) ? other : other?.messages;
            if (Array.isArray(list) && list.some(isSetupCard)) {
              const conversation = list.filter((m) => !isSetupCard(m));
              localStorage.setItem(key, JSON.stringify(Array.isArray(other) ? conversation
                : {...other, messageCount: conversation.length, messages: conversation}));
            }
          }
        }
        localStorage.setItem(storageKey, value);
      }
      logger.log(`Saved ${kept.length} messages for agent ${promptId}`);
    } catch (error) {
      console.error('Failed to save messages to localStorage:', error);
    }

    // Also persist to server DB (survives app reinstall/WebView reset)
    try {
      const uid = effectiveUserId || localStorage.getItem('guest_user_id') || 'guest';
      const last = kept[kept.length - 1];
      const prev = kept.length >= 2 ? kept[kept.length - 2] : null;
      if (last) {
        // A save that repeats the agent's newest row adds none: POST /conversation keeps one
        // (routes/db_routes.py; a switch saved the chat it left two or three times, 13 Dec).
        fetch('/conversation', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            user_id: uid,
            request: prev?.text || prev?.content || '',
            response: last?.text || last?.content || '',
            topic: `agent_${promptId}`,
          }),
        }).catch(() => {});
        // The cached copy may lack this row: the agent's next read asks the server.
        forgetServerHistory(promptId);
      }
    } catch (_) {}
  };

  // localStorage only — no network.  Returns null when nothing is stored (or
  // the stored value cannot be read).  The mount-time restore uses this alone:
  // it runs before the agents fetch, while the open agent is still the route's
  // placeholder, so the server copy is merged by the load that follows
  // (loadMessagesFromStorage).
  const readLocalMessages = (promptId) => {
    if (!promptId) return null;

    try {
      const storageKey = getChatStorageKey(promptId);
      const savedData = localStorage.getItem(storageKey);

      if (savedData) {
        const chatData = JSON.parse(savedData);
        const messages = Array.isArray(chatData)
          ? chatData
          : chatData.messages || [];
        // Coerce mid-flight statuses to 'failed' — `retrying` / `sending`
        // are driven by a LIVE per-second loop in handleSend; restoring
        // them verbatim freezes a stale countdown string ("retrying in
        // 24s...") forever because no live ticker is running on a fresh
        // mount.  Captured 2026-05-11 after user saw a 43-min-old turn
        // permanently stuck at "retrying in 24s".  `failed` renders the
        // retry button instead, which is the correct affordance after
        // the original request context has died.
        const sanitized = messages.map((m) => {
          if (m && (m.status === 'retrying' || m.status === 'sending')) {
            return {
              ...m,
              status: 'failed',
              error: interruptedText(m.error),
              retryCount: undefined,
            };
          }
          return m;
        });
        logger.log(
          `📥 Loaded ${sanitized.length} messages for agent ${promptId}`
        );
        // A stored LLM setup card is stale whatever it said (settleLlmSetupCards).
        return normalizeRestoredMessages(settleLlmSetupCards(sanitized));
      }
    } catch (error) {
      console.error('Failed to load messages from localStorage:', error);
    }
    return null;
  };

  // The stored chat now, and the server's copy of what came before it once
  // that arrives (utils/serverChatHistory.restoreServerHistory), merged only
  // while this agent is still the open one.  The server copy used to be read
  // with a synchronous XHR, and only when localStorage held nothing for the
  // agent, so a stored list of setup cards hid the whole conversation.
  const loadMessagesFromStorage = (promptId) => {
    if (!promptId) return [];

    restoreServerHistory({
      readFn: chatApi.getConversation,
      userId: effectiveUserId || localStorage.getItem('guest_user_id') || 'guest',
      promptId,
      isOpen: (id) => {
        const open = currentAgentRef.current;
        return String(open?.prompt_id || open?.id) === String(id);
      },
      setMessages,
    });

    return readLocalMessages(promptId) || [];
  };

  const getVideoWidthforMobile = () => {
    if (screenWidth <= 360) return '70%';
    if (screenWidth <= 450) return '70%';
    if (screenWidth < 500) return '60%';

    if (screenWidth >= 500 && screenWidth <= 650) return '50%';

    if (screenWidth <= 768) return '40%';
    if (screenWidth >= 2001) return 500;
    if (screenWidth >= 1861) return 460;
    if (screenWidth >= 1751) return 440;
    if (screenWidth >= 1651) return 420;
    if (screenWidth >= 1551) return 400;
    if (screenWidth >= 1451) return 380;
    if (screenWidth >= 1351) return 360;
    if (screenWidth >= 1251) return 340;
    if (screenWidth >= 1151) return 320;
    if (screenWidth >= 1051) return 300;
    if (screenWidth >= 951) return 280;
    return 260;
  };

  // #268 (owner 12 Dec: "the 14px overlap is coz of the video having a left offset or right margin
  // pushed to left"): the face's gap from its column's right edge.  1.25rem where the column has
  // room for it; only what is spare where it has not (a 420 px face in the 426 px column beside an
  // open agent list keeps 6 px), so the gap never pushes the face over the chat and the face keeps
  // the size the screen gives it.
  const faceRightGap = () => {
    const w = getVideoWidthforMobile();
    return typeof w === 'number' ? `clamp(0px, calc(100% - ${w}px), 1.25rem)` : '1.25rem';
  };

  const changeMediaMode = (newMode, {remember = true} = {}) => {
    setMediaMode(newMode);
    // The person's own choice (the mode menu, the cycle button) is remembered for this agent and
    // wins the next time it opens (utils/agentMediaMode).
    if (remember) rememberChoice(currentAgent, newMode);
    // A live avatar reply lives in the video element this change replaces (its onStop
    // clears the speaking state); the mode's own video choice below then applies.
    stopLiveAvatar();
    // Its layer goes at once (#129 review M1): the new mode may not render the layer, so its
    // fade-out would never end and a face agent with no idle clip would lose its voice orb.
    setLiveFace(null);

    if (newMode === 'text') {
      // Text mode: stop all media
      if (videoRef.current) {
        videoRef.current.pause();
        videoRef.current.currentTime = 0;
      }
      if (audioRef.current) {
        audioRef.current.pause();
        audioRef.current.currentTime = 0;
      }
      setVideoUrl(null);
      setAudioUrl(null);
      setIsPlayingResponse(false);
    } else if (newMode === 'audio') {
      // Audio-only: stop idle video but keep server-pushed audio/video capability
      if (videoRef.current && videoUrl === idleVideoUrl) {
        videoRef.current.pause();
      }
      setVideoUrl(null); // clear idle video
    } else if (newMode === 'video') {
      // Full video mode: restore THIS agent's idle face, by the one pick (utils/idleFace).  Not the
      // idleVideoUrl state: in the commit that opens another agent it still holds the last one's.
      // An open agent with no clip yet shows none (the voice orb), never the page's default agent's
      // (owner 12-02: Einstein, opened in video, played another agent's idle clip).
      const idleLink = idleLinkOf(currentAgent || agentData, failedIdleUrlsRef.current);
      if (idleLink) {
        setVideoUrl(idleLink);
      }
    }
  };

  // The open agent's idle face (rv_page F1/F2): ONE effect, keyed on the open agent, sets it for
  // every way an agent is opened (the route, a create, the agentData prop, the list, an @mention,
  // the saved restore, the orphan and the default), so the face shown is never the last agent's.
  // A new agent shows its own face, or none; the same agent's face arriving later (a listing with a
  // new clip, a failed link) replaces only an idle face on screen, never a reply that is playing.
  // Declared before the opening-mode effect, which may switch the mode in the same commit.
  const openedAgentKey = agentKey(currentAgent);
  const openedIdleLink = idleLinkOf(currentAgent, failedIdleUrlsRef.current);
  const idleAgentKeyRef = useRef(null);
  useEffect(() => {
    const switched = idleAgentKeyRef.current !== openedAgentKey;
    idleAgentKeyRef.current = openedAgentKey;
    // The idle clip this render has: its copy (idleVideoUrlRef) is written by an effect declared below this
    // one, so in this commit the copy still held the clip before the last (#324).  Not a dependency: the
    // panel follows the open agent and its link, not every write of the idle state.
    const previousIdle = idleVideoUrl;
    const shown = mediaMode === 'video' ? openedIdleLink : null;
    setIdleVideoUrl(openedIdleLink);
    setVideoUrl((current) => (switched || !current || current === previousIdle ? shown : current));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openedAgentKey, openedIdleLink]);

  // The mode an agent opens in (owner 27 Nov: "Face agents open in video"): the person's own
  // choice for it, else video for an agent with a face, else voice.  Decided again when the agent's
  // face becomes known (it can arrive after the agent itself); a text-mode link is left alone.
  const openedAgentHasFace = Boolean(currentAgent?.teacher_avatar_id);
  useEffect(() => {
    if (!openedAgentKey || forcedModeRef.current) return;
    const mode = openingMode(currentAgent);
    if (mode && mode !== mediaMode) {
      agentDefaultModeRef.current = true;
      changeMediaMode(mode, {remember: false});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openedAgentKey, openedAgentHasFace]);

  // #230: the list is read again (the list-only read in fetchPrompts) when All Agents opens, so an
  // agent built since shows (Face Test Kept, built 01:24 on #37, was missing), and every minute while
  // the open agent has a face but no idle clip yet: HARTOS makes the clip in the background while
  // nobody is at the desk, and tells no page (Face Test Cut kept the orb at 01:29, her clip made at
  // 01:10).  A failed clip link counts as a clip here, so it is never retried every minute.
  useEffect(() => {
    if (showAgentsOverlay && allAgents.length > 0) {
      agentListOnlyRef.current = true;
      setAgentRetryTrigger((n) => n + 1);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showAgentsOverlay]);
  useEffect(() => {
    if (!openedAgentHasFace || idleLinkOf(currentAgent) || allAgents.length === 0) return undefined;
    const wait = setTimeout(() => {
      agentListOnlyRef.current = true;
      setAgentRetryTrigger((n) => n + 1);
    }, 60000);
    return () => clearTimeout(wait);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openedAgentKey, openedAgentHasFace, openedIdleLink, agentRetryTrigger]);

  // Legacy toggle for mobile (cycles: audio → video → text → audio)
  const toggleTextMode = () => {
    const cycle = { audio: 'video', video: 'text', text: 'audio' };
    changeMediaMode(cycle[mediaMode] || 'audio');
  };

  const handleCreateAgentClick = (seed) => {
    // A seed is the create form's (CreateAgentForm onSubmit): the agent it describes is
    // made on this desktop (owner 2026-11-28, "Create locally, sync up") by the same
    // conversational creation a guest's agent is made by, with the face the form
    // uploaded, and syncs as any desktop agent does.  A click passes an event, never a seed.
    const fromForm = seed?.fromCreateForm === true;
    if (!isAuthenticated) {
      setIsModalOpen(true);
      return;
    }

    const useLocal = fromForm || isGuestMode || !navigator.onLine;
    if (useLocal) {
      // Local mode: Start conversational agent creation via autogen
      const newPromptId = Date.now();
      const newAgent = {
        id: String(newPromptId),
        prompt_id: newPromptId,
        name: (fromForm && seed.name) || 'New Agent',
        type: 'local',
        _isLocal: true,
        create_agent: true,
        agent_status: 'Creation Mode',
        // The face it speaks with: named on each creation turn, so HARTOS keeps it on
        // the agent's record (_stamp_agent_face); a face agent opens in video.
        ...(fromForm && seed.teacher_avatar_id
          ? { teacher_avatar_id: seed.teacher_avatar_id } : {}),
        // Public or private, as the form chose: named on each creation turn too.  The mark says
        // the creator chose it here (a list row's is_public is a default, never a choice).
        ...(fromForm && typeof seed.is_public === 'boolean'
          ? { is_public: seed.is_public, _publicChosen: true } : {}),
      };

      if (currentAgent?.prompt_id && messages.length > 0) {
        saveMessagesToStorage(messages, currentAgent.prompt_id || currentAgent.id, currentAgent.name);
      }
      setMessages([
        {
          type: 'assistant',
          content:
            "Let's create a new agent! Tell me about the agent you want to build \u2014 its name, purpose, and what it should be able to do.",
        },
      ]);
      setUploadedImage(null); // the last agent's picture closes with its chat (#19, rv_fe8a M1)
      setCurrentAgent(newAgent);
      if (newPromptId && /^\d+$/.test(String(newPromptId))) {
        localStorage.setItem('active_agent_id', String(newPromptId));
      }
      // The form's description is this conversation's first turn, sent as a typed one is
      // (the message queue's drain below: put in the box, then the page's own send on the
      // next tick, when this agent is the one the page holds).  Left in the box, the open
      // mic's first words would have been the creation turn instead (review M2).
      if (fromForm && seed.prompt) {
        setInputMessage(`Create an agent named "${seed.name}". ${seed.prompt}`);
        setTimeout(() => {
          if (handleSendRef.current) handleSendRef.current();
        }, 50);
      }
      setShowCreateAgentForm(false);
      return;
    }

    // Signed in and online: the create form, which makes the agent here too (above).
    setShowCreateAgentForm(true);
  };
  const handleAgentSelect = (agent) => {
    setShowAgentsOverlay(false);
    logger.log('hello');

    if (agent && agentKey(agent) !== agentKey(currentAgent)) { // #176 F2: a string id is the same agent
      if (currentAgent?.prompt_id && messages.length > 0) {
        logger.log(
          `💾 Saving ${messages.length} messages before selecting ${agent.name}`
        );
        saveMessagesToStorage(messages, currentAgent.prompt_id || currentAgent.id, currentAgent.name);
      }

      logger.log(`🧹 Clearing messages for agent selection: ${agent.name}`);
      setMessages((prev) => prev.filter(isGlobalSetupCard));

      setTimeout(() => {
        handleButtonClick(agent);
      }, 50);
    }
  };

  const safeParsePayload = (data) => {
    if (data && typeof data === 'object' && !Array.isArray(data)) {
      return data;
    }

    if (Array.isArray(data)) {
      return data[0] && typeof data[0] === 'object' ? data[0] : data;
    }

    if (typeof data !== 'string') {
      return data || {};
    }

    try {
      return JSON.parse(data);
    } catch (err) { console.error('JSON parse failed, trying fallback:', err); }

    try {
      let jsonString = data;

      const protectedStrings = [];
      jsonString = jsonString.replace(/(\w)'(\w)/g, (match, p1, p2) => {
        const placeholder = `__APOSTROPHE_${protectedStrings.length}__`;
        protectedStrings.push({placeholder, p1, p2});
        return placeholder;
      });

      jsonString = jsonString.replace(/\bNone\b/g, 'null');
      jsonString = jsonString.replace(/\bTrue\b/g, 'true');
      jsonString = jsonString.replace(/\bFalse\b/g, 'false');
      jsonString = jsonString.replace(/'/g, '"');

      protectedStrings.forEach(({placeholder, p1, p2}) => {
        jsonString = jsonString.replace(placeholder, `${p1}'${p2}`);
      });

      return JSON.parse(jsonString);
    } catch (err) {
      console.error('❌ Failed to parse payload:', err.message);
      return {error: 'parse_failed', raw: data};
    }
  };

  // #194 (owner 9 Dec: "the typing follows each voice piece and pauses with it"): how far the
  // voiced reply being said may type now, {text, upTo}; null lets the line type by its clock.
  const [typingHold, setTypingHold] = useState(null);
  const voiceTypingRef = useRef({text: null, requestId: null, from: 0});
  // A reply HARTOS says itself comes: its typing follows its clips (typeWithClip).  Until its
  // first piece is heard (a clip starts, or the face plays it) it waits at its start (upTo 0):
  // build #40 walk W40, 10 Dec, all three replies typed by the clock from the answer 3-13 s
  // before their voice (the first clip waits for its synthesis, a cold voice 15 s).  No clock of
  // the page's own holds the line or lets it go (rv_194b F2): its pieces and HARTOS's tells do
  // (every piece has one outcome, its clip or a tell, and a page that says it itself lets it go).
  // With no reply (null): a barge-in or a lost connection, so the line being said types on by
  // its clock.
  // The hold names the line, so it types over the idle clip too, where an unnamed line is drawn
  // whole (#194 review: Quick Lesson's answer was drawn whole before its face, #38 9 Dec 17:41).
  // ``byClock``: the page says it itself (no clip of it comes), so it types on by its clock.
  // Fallback (rv_M1210 F1): HARTOS tells nothing when the turn's reply goes unsaid (no voice
  // engine, a failed first sentence), so a line no piece of which was heard in VOICE_WAIT_MS
  // types on by its clock then, never left empty.  The walk's slowest first voice was 15 s.
  const typeWithVoice = (requestId, text, byClock = false) => {
    const VOICE_WAIT_MS = 25000;
    voiceTypingRef.current = {text, requestId, from: 0};
    setTypingHold(text ? {text, upTo: byClock ? null : 0} : null);
    if (text && !byClock) {
      // Matched by the reply, not the object: the /chat answer calls this from a setMessages
      // updater, which React may run more than once.
      setTimeout(() => {
        const now = voiceTypingRef.current;
        if (now.requestId === requestId && now.text === text && !now.piece && !now.heard) {
          setTypingHold({text, upTo: null});
        }
      }, VOICE_WAIT_MS);
    }
  };
  // A clip of that reply starts: the line types to the end of the words the clip says and waits
  // there for the reply's next part, however long it takes.  HARTOS gives every part one outcome,
  // its clip or a tell the page says it itself, with no clock (hart_intelligence_entry _not_said;
  // live 12-03 sentences took 5.5 s and 12.4 s).  Its last clip, a clip that cannot play and a part
  // the page says itself (``settled``) let the line type on by its clock, so it is never left
  // short; the line stays named, so over the idle clip (under a face too) the rest types rather
  // than shows whole (#39 walk, wb171o: a 644-character last piece).  A clip of another message,
  // or one whose words are not in the line, changes nothing, except that a first piece heard
  // whose words are not found (spoken words normalised: numbers, abbreviations) lets the line
  // type on by its clock from then, so it never waits unheard while its voice is heard (#194).
  // ``how``: false, a clip starts; true, settled as above; 'ended', a clip is over, which moves no
  // hold, but the end of the reply's last clip shows it whole and formatted, as a face's end does
  // (#194 review: an audio reply stayed raw text until the next reply).
  // ``next``: the reply's next piece, when it has come (a face's pieces, typeWithFace).  A clip
  // carries only the first 200 characters of its piece, so its piece ends where the next one's
  // words start (#39 walk, g33jmb: a 401-character piece waited at 200 while it was said).  The
  // same piece again with its next one now known is looked for again from where it started.
  const typeWithClip = (data, how = false, next = null) => {
    const voice = voiceTypingRef.current;
    if (!data || !voice.text || data.request_id !== voice.requestId) return;
    if (how === 'ended') {
      if (data.sentence_final) setAnimatingMessageIndex(null);
      return;
    }
    if (how || data.sentence_final) {
      setTypingHold({text: voice.text, upTo: null});
      return;
    }
    const said = (d) => (Array.isArray(d.text) ? d.text[0] : d.text);
    const again = data === voice.piece;
    const upTo = typedThroughWords(voice.text, said(data), again ? voice.at : voice.from,
      next ? said(next) : null);
    if (upTo == null) {
      if (!voice.piece && !voice.heard) {
        voice.heard = true;
        setTypingHold({text: voice.text, upTo: null});
      }
      return;
    }
    if (!again) {
      voice.at = voice.from;
      voice.piece = data;
    }
    voice.from = upTo;
    setTypingHold({text: voice.text, upTo});
  };

  // THE TTS player for this page.  A clip arrives over SSE ('tts' listener) and
  // over WAMP (handleDataReceived); both call this, which skips a clip for a
  // superseded request and loads the shared element at most once per clip
  // (services/ttsClipPlayer.js).  Two inline players aborted each other's
  // play() and the reply was never heard.
  const playPushedTts = useCallback((data, {startAt} = {}) => {
    // An open-mic final whose clip arrives is a turn HARTOS answered: it
    // takes the current turn now (chatRetry.promoteHeardTurn), so its own
    // clip is this turn's and plays.
    // A send's clip names its turn with a send mark after it (the helper
    // cuts it), so a heard turn's first SEND promotes it too.
    if (data) takeHeardTurnRef.current(data.request_id);
    // A clip of any turn this device sent plays (utils/ttsGuards.shouldPlayPushedClip;
    // owner 2026-12-02, D5: no "current turn only" rule).  Another device's
    // turn, or a background agent's, is skipped, unless it is that agent's own
    // push and its chat is in front (#20-D).
    if (!shouldPlayPushedClip(data, requestIdRef.current, ttsEnabledRef.current,
      undefined, undefined, agentInFront())) {
      if (data && data.generated_audio_url) {
        if (!ttsEnabledRef.current) {
          console.log('[TTS] Speaker off: skipped clip', data.request_id);
        } else {
          console.log('[TTS] Skipped a clip of another device\'s or a background turn:', data.request_id);
        }
      }
      return;
    }
    // A clip of another turn takes over from a live face; a clip of the turn
    // whose face is speaking waits for it (ttsClipPlayer queues it).
    if (!turnFaceIsPlaying(data.request_id)) stopLiveAvatar();
    const el = getTtsAudioElement();
    const outcome = playTtsClip(el, data.generated_audio_url, {
      requestId: data.request_id, // one turn's clips play in order
      // Its place in a message spoken sentence by sentence (HARTOS a36deb8d4): a barge-in
      // cuts the rest of the open message only (ttsClipPlayer.cutSpeakingTurn).
      sentenceIndex: data.sentence_index,
      sentenceFinal: data.sentence_final,
      startAt, // a face that ended early: the rest of its reply, from where it stopped
      onStart: () => {
        // Wire to audioRef so VoiceVisualizer can animate
        audioRef.current = el;
        setIsPlayingResponse(true);
        // A voice with no face takes the idle clip off the panel: the voice orb shows, and holds
        // after the voice, until a reply comes with its face (startFace) or the agent or mode
        // changes (#193; owner 11-30 "play audio visualiser ... until a video frame arrives";
        // Android 1709a76c7 + d3e196d07).  Only the panel: the person's mode stays.
        voiceTakesThePanel();
        typeWithClip(data); // #194: its line types to the end of these words
      },
      onEnd: () => {
        setIsPlayingResponse(false);
        typeWithClip(data, 'ended'); // #194: its reply's last clip over, the reply shows whole
      },
      onError: (err) => {
        console.error('[TTS] Play FAILED:', err && err.message);
        setIsPlayingResponse(false);
        typeWithClip(data, true); // #194: a voice that cannot be heard holds no line back
        const resumeAudio = () => {
          el.play().catch(() => {});
          document.removeEventListener('click', resumeAudio);
        };
        document.addEventListener('click', resumeAudio, { once: true });
      },
    });
    console.log('[TTS] Clip', outcome + ':', data.generated_audio_url);
  }, []);

  // Talking avatar: on a video turn of an agent with a face, the pushed TTS bundle also
  // carries generated_video_url, a live stream of the agent's portrait speaking the reply
  // (HARTOS avatarforcing_tool.add_live_avatar; utils/liveAvatar plays it). The same
  // bundle arrives on both the WAMP and the SSE path, so it is deduped by URL like the
  // audio player. A bundle without a stream, a browser that cannot play it, or a stream
  // that fails to start plays the reply's audio exactly as before (playPushedTts).
  // The mode and the idle clip (idleVideoUrlRef, below) for code made once and run later: playReply, which the
  // mount-once WAMP and SSE handlers keep from the first render; voiceTakesThePanel, from playPushedTts's
  // voice start; and a face's end.  They read the copies, as playPushedTts reads ttsEnabledRef.  Code the
  // page renders anew reads mediaMode and idleVideoUrl themselves, never the copies (#324).
  const mediaModeRef = useRef(mediaMode);
  useEffect(() => { mediaModeRef.current = mediaMode; }, [mediaMode]);
  const liveAvatarRef = useRef(null);
  // Each reply's face by its stream (utils/liveAvatar.replyFace): a reply spoken sentence by
  // sentence brings one stream for all its sentences (#121), and SSE and WAMP bring each twice.
  const replyFacesRef = useRef(new Map());
  const idleVideoUrlRef = useRef(null);
  // A voice with no face takes the idle clip off the panel, so the voice orb shows and holds (#193).
  // One rule for both voices: the pushed clip's start (onStart above) and the page's own voice, which
  // speaks a reply itself when no push connection carries one (audit 18 Dec: that voice left the idle
  // clip on and no orb showed).  Only the idle clip: a face on the panel stays.
  const voiceTakesThePanel = useCallback(
    () => setVideoUrl((v) => (v === idleVideoUrlRef.current ? null : v)), []);
  useEffect(() => {
    if (tts.isSpeaking) voiceTakesThePanel();
  }, [tts.isSpeaking, voiceTakesThePanel]);
  useEffect(() => { idleVideoUrlRef.current = idleVideoUrl; }, [idleVideoUrl]);
  // #194 review: a face reply types with its face, as a heard one types with its clips.  The face
  // layer says where it is (its timeupdate, ``t`` seconds into the reply); the piece it is saying
  // then (sentencesFrom, the pieces its stream carries) lets the line type to the end of its words.
  // Past the last piece it has, the line waits there for the next one.  The piece after it, once
  // it has come, says where this one ends (typeWithClip ``next``), so its coming moves the line too.
  const typeWithFace = (t) => {
    const live = liveAvatarRef.current;
    const [now, after] = live && live.rec ? sentencesFrom(live.rec, t) : [];
    const next = now && after && after.data.sentence_index === now.data.sentence_index + 1
      ? after.data : null;
    if (!now || (now.data === live.typedPiece && next === live.typedNext)) return;
    live.typedPiece = now.data;
    live.typedNext = next;
    typeWithClip(now.data, false, next);
  };
  // #229: a face's first frame plays (the face layer's onPlaying, both layouts).  Only now does a
  // panel with no clip (a voice-only reply's orb, #193; a pushed reply with no clip) get the open
  // agent's idle clip back under the face, so the orb shows while the face buffers, not a black
  // panel (2.1 s and 3.6 s on #37, 8-9 Dec), and the face's end still fades onto the clip (#185).
  const faceSeen = () => {
    setLiveFace(faceShown);
    if (mediaMode === 'video') setVideoUrl((v) => v || idleVideoUrl);
  };
  // #229 (build #38 walk, Sky Helper): the panel's clip (videoUrl) whose first frame has played.
  // The panel leaves the orb for a clip only then: a clip's new <video> is empty until that frame,
  // and opening a just-built agent showed the black column through it for 1.4 s.
  const [clipSeen, setClipSeen] = useState(null);
  // ...and the clip whose fade-in (the face layer's 300 ms) has ended.  The orb stays under the
  // fading clip until then, so the clip fades in over the orb, never up from a dark panel
  // (owner 12-03: no abrupt cut, no gap).
  const [clipIn, setClipIn] = useState(null);
  const clipPlays = (e) => setClipSeen(e.currentTarget.getAttribute('src'));
  const clipFadedIn = () => { if (clipSeen === videoUrl) setClipIn(videoUrl); }; // not a fade-out
  // The fade's end when no transitionend comes: 300 ms from when the fade has begun (its opacity
  // transition is under way), set in the commit that makes the layer opaque.  Timed from the first
  // frame it ran out a frame before the fade did, and the orb left at 0.99 (Cypress, #229).
  useEffect(() => {
    if (!videoUrl || clipSeen !== videoUrl || clipIn === videoUrl) return undefined;
    const el = videoRef.current;
    const fade = el && el.getAnimations
      ? el.getAnimations().find((a) => a.transitionProperty === 'opacity') : null;
    let timer;
    let live = true;
    (fade ? fade.ready : Promise.resolve()).then(() => {
      if (live) timer = setTimeout(() => setClipIn(videoUrl), 300);
    }).catch(() => {}); // a fade cancelled (the clip changed) sets nothing
    return () => { live = false; clearTimeout(timer); };
  }, [clipSeen, videoUrl, clipIn]);
  // Every link put on the clip layer is a new load of its element, one shown before too: idle A put
  // back after reply clip B failed (handleVideoError), or an X->Y->X agent switch.  Kept only on a
  // null link, A counted as on screen while its element was empty: the black gap (rv_page_NO r4).
  useEffect(() => {
    setClipSeen(null); setClipIn(null); // wait for this load's first frame and fade
  }, [videoUrl, mediaMode]);
  // One spoken message's face: starts the live stream in the agent's <video>, or,
  // when no stream can start, plays the message's audio in its place.
  const startFace = useCallback((data, stream) => {
    const id = data.request_id;
    const rec = replyFace(replyFacesRef.current, stream);
    // Its own audio takes its place in the turn: every sentence of the reply from where the face
    // stopped (none of it seen: all of them), in order, and any sentence still to come is heard in
    // its place too (#121 review C2: the fallback said only the first sentence).
    const sayFrom = (startAt) => {
      rec.fellBack = true;
      sentencesFrom(rec, startAt).forEach(({data: d, startAt: at}) =>
        playPushedTts(d, at === undefined ? {} : {startAt: at}));
    };
    const live = startLiveAvatar({streamUrl: stream, seconds: data.video_seconds});
    if (!live) {
      sayFrom();
      return;
    }
    rec.live = live;
    live.rec = rec; // its pieces, which its typing follows (typeWithFace)
    live.grow(replySeconds(rec)); // sentences that came while this face waited its turn
    faceStarted(id); // the turn is speaking until this face is over
    live.requestId = id;
    getTtsAudioElement().pause(); // another turn's clip yields to this face
    live.fallback = (startAt) => {
      faceEnded(id, {stopped: true});
      sayFrom(startAt);
    };
    live.onEarlyStop = () => { // stopped before the element took it
      if (liveAvatarRef.current === live) liveAvatarRef.current = null;
      typeWithClip({request_id: id}, true); // #194: its line types on by its clock (as onStop)
      faceEnded(id, {stopped: true});
      setIsPlayingResponse(false);
      setLiveFace((f) => faceHidden(f, live.url));
    };
    liveAvatarRef.current = live;
    setIsPlayingResponse(true);
    // Its own layer, see-through until its first frame plays: the idle clip keeps playing under
    // it, so the wait for the first frames is never a blank (#129).  A panel with no clip keeps the
    // orb until that first frame (faceSeen, #229).
    setLiveFace({url: live.url, shown: false});
    // The element must take the stream soon; if it never does, the message is heard.
    setTimeout(() => {
      if (!live.attached && live.active && liveAvatarRef.current === live) {
        live.stop();
        liveAvatarRef.current = null;
        setLiveFace((f) => faceHidden(f, live.url));
        live.fallback();
      }
    }, 2500);
  }, [playPushedTts]);
  const playReply = useCallback((data) => {
    const stream = data && data.generated_video_url;
    // A heard turn whose first message comes with a face takes the turn
    // here, before the face is checked against the current turn: checked
    // against the turn before it, the face was dropped and the message was
    // heard with no face (review of 873f5a06, probe P4).
    if (data) takeHeardTurnRef.current(data.request_id);
    // Only where the agent's <video> is on the page (video mode); anywhere else the
    // message is heard, as before.  Every spoken message of a video turn carries its
    // own face (HARTOS _speak_send, rv_voice R3-1).  One turn's faces and clips play
    // in order: a face whose turn is still saying an earlier message starts when that
    // ends (ttsClipPlayer.queueForTurn), never over it (rv_voice F7).
    if (stream && mediaModeRef.current === 'video'
        && shouldPlayPushedClip(data, requestIdRef.current, ttsEnabledRef.current,
          undefined, undefined, agentInFront())) {
      const rec = replyFace(replyFacesRef.current, stream);
      if (rec.sentences.size) {
        // The same stream again: a later sentence of the reply this face says (one face per
        // reply, #121), or a copy of one already here.  It grows that face and starts nothing
        // (its words are in the stream); once the face has failed it is heard in its place.
        if (!addSentence(rec, data)) return;
        if (rec.fellBack) playPushedTts(data);
        else if (rec.live) rec.live.grow(replySeconds(rec));
        return;
      }
      addSentence(rec, data);
      if (!faceCameFor(data.request_id)) { // the page already said this message
        console.log('[TTS] Face after the page said it, not played:', data.request_id);
        return;
      }
      // #194: its line waits at its start until the face plays this piece (typeWithFace), so the
      // typing starts with the voice, not at the piece's arrival 1-2 s before (walk W40).
      queueForTurn(getTtsAudioElement(), data.request_id, () => startFace(data, stream),
        {sentenceIndex: data.sentence_index, sentenceFinal: data.sentence_final});
      return;
    }
    playPushedTts(data);
  }, [playPushedTts, startFace]);
  const liveFaceUrl = liveFace ? liveFace.url : null;
  useEffect(() => {
    const live = liveAvatarRef.current;
    if (live && !live.attached && liveFaceUrl === live.url && liveVideoRef.current) {
      // playedS: how far the face was seen (liveAvatar's finish gives it to every callback).
      const done = ({playedS = 0} = {}) => {
        if (liveAvatarRef.current === live) liveAvatarRef.current = null;
        setIsPlayingResponse(false);
        // The face fades out (300 ms) over whatever the panel shows under it: the idle clip, a
        // reply's own clip or the orb (#129, owner 12-03: no abrupt switch either way).  Over a
        // clip the fade crosses two faces, so it shows one face only if the face ends on the
        // clip's frame.
        const hide = () => setLiveFace((f) => faceHidden(f, live.url));
        // #129 (build #38 walk, Quick Lesson): an idle clip drifts from the portrait's pose over its
        // 60 s, so a fade onto a drifted frame showed two faces at once.  The idle clip goes back to
        // its first frame (the portrait's pose) and the face fades out once that frame is on
        // screen.  Build #39 (4 of 4 replies): the face's last pose and colour still differ from
        // frame 0, so one blended frame is left; that is for the face to end on the portrait's
        // pose at its source, not for a cut here.  A face never seen (it failed, or was stopped
        // while it buffered) leaves the idle clip where it is: with no face over it, the seek
        // would be a pose cut on the idle clip itself (rv_129c F1).
        const idle = videoRef.current;
        if (!idle || !(playedS > 0) || !sameMediaUrl(idle.currentSrc || idle.src, idleVideoUrlRef.current)
            || !(idle.currentTime > 0)) {
          hide();
          return;
        }
        let hidden = false;
        const hideOnce = () => { if (!hidden) { hidden = true; hide(); } };
        idle.addEventListener('seeked', hideOnce, {once: true});
        setTimeout(hideOnce, 300); // a seek that never reports still lets the face go
        idle.currentTime = 0;
      };
      live.attach(liveVideoRef.current, {
        onEnd: ({playedS, cut} = {}) => {
          done({playedS});
          if (cut) {
            // The stream stopped before the reply did (the model evicted or failed mid-reply):
            // the rest of it is heard from where the face stopped (critic review, 29 Nov).
            live.fallback(playedS);
            return;
          }
          // The reply's text shows whole (formatted), as when its face's end ran the page's
          // handleMediaEnded on the shared element before #129.
          setAnimatingMessageIndex(null);
          faceEnded(live.requestId); // the turn's next message, if one is waiting
        },
        onFail: (seen) => {
          // Nothing of it could play: the idle face is still there, and the message is heard.
          done(seen);
          live.fallback();
        },
        onStop: (seen) => {
          // Stopped (barge-in, speaker off, a new reply, a switch): not speaking any more,
          // and the face fades back to idle instead of freezing mid-word.
          done(seen);
          typeWithClip({request_id: live.requestId}, true); // #194: its line types on by its clock
          faceEnded(live.requestId, {stopped: true});
        },
      });
    }
  }, [liveFaceUrl]);
  // Leaving the page stops a live reply (and its generation on the server).
  useEffect(() => () => stopLiveAvatar(), []);

  const handleDataReceived = useCallback((data) => {
    logger.log('🚦 handleDataReceived START');
    logger.log('📥 Raw data:', data);

    const getCurrentState = () => ({
      isTextMode: isTextModeRef.current,
      waitingText: waitingTextRef.current,
      thinkingStartTime: thinkingStartTimeRef.current,
      currentThinkingId: currentThinkingIdRef.current,
    });

    try {
      let rawPayload = data;

      if (data && typeof data === 'object' && data.data !== undefined) {
        rawPayload = data.data;
      }

      const parsed = safeParsePayload(rawPayload);

      if (parsed?.error === 'parse_failed') {
        // Not the end of the turn: an unreadable push need not even belong
        // to it.  The turn still ends with its reply, or with the reason on
        // the message (handleSend / awaitPushedReply).
        console.error('Payload parsing failed, aborting message handling');
        return;
      }

      // #119: a valid incoming payload (thinking-trace / partial / final) means
      // the in-flight chat turn is still progressing — push back its no-progress
      // deadline so a long-but-working turn is never force-aborted at 180s.
      try { chatApi.bumpChatDeadline && chatApi.bumpChatDeadline(); } catch (_) {}

      // Per-msg_id dedup (see seenMsgIdsRef declaration block for context).
      // Drops the 2nd/3rd delivery of the same trace silently — first
      // delivery wins, all downstream side effects (setMessages, audio,
      // thinking-spinner) fire exactly once.  Skips payloads without
      // msg_id (legacy emitters, non-trace events, parse-failures) so
      // this is a strict additive guard.
      const _msgId = parsed && parsed.msg_id;
      if (_msgId) {
        const _seen = seenMsgIdsRef.current;
        const _now = Date.now();
        const _prev = _seen.get(_msgId);
        if (_prev && _now - _prev < 60000) {
          logger.log(`Dropping duplicate trace msg_id=${String(_msgId).slice(0, 8)}…`);
          return;
        }
        _seen.set(_msgId, _now);
        if (_seen.size > 500) {
          for (const [k, t] of _seen) {
            if (_now - t > 60000) _seen.delete(k);
          }
        }
      }

      const {
        isTextMode,
        waitingText,
        thinkingStartTime,
        currentThinkingId,
      } = getCurrentState();

      if (Number(parsed.priority) === 48 && parsed.action === 'ChannelMessage') {
        logger.log('CHANNEL MESSAGE:', parsed.channel, parsed.sender);
        setMessages((prev) => [...prev, {
          type: 'channel_notification',
          channel: parsed.channel,
          sender: parsed.sender,
          text: parsed.text?.[0] || '',
          response: parsed.response,
          timestamp: new Date(),
        }]);
        return;
      }

      if (Number(parsed.priority) === 50 && parsed.action === 'WorkflowFlowchart') {
        logger.log('WORKFLOW FLOWCHART RECEIVED');
        setMessages((prev) => [...prev, {
          type: 'workflow_flowchart',
          recipe: parsed.recipe,
          promptId: parsed.prompt_id,
          timestamp: new Date(),
        }]);
        return;
      }

      // Declared before its first use, the draft replacement below.  It was
      // declared further down, so that branch read the const in its temporal
      // dead zone and an expert reply never replaced its draft (#581).
      const extractedText = parsed.text?.[0] || '';

      // Draft-replacement: if the WAMP message carries a speculation_id,
      // find the draft bubble and replace its content in-place instead of
      // appending a second message. This prevents the "two bubbles" confusion.
      if (parsed.speculation_id && extractedText) {
        const specId = parsed.speculation_id;
        setMessages((prev) => {
          const idx = prev.findIndex(
            (m) => m.speculationId === specId && m.isDraft
          );
          if (idx !== -1) {
            const updated = [...prev];
            updated[idx] = {
              ...updated[idx],
              content: extractedText,
              isDraft: false,
              source: parsed.source || 'expert',
              servedBy: parsed.served_by,
              nodeTier: parsed.node_tier,
            };
            return updated;
          }
          // No matching draft found — append normally
          return [...prev, {
            type: 'assistant',
            content: extractedText,
            source: parsed.source || 'expert',
            servedBy: parsed.served_by,
            nodeTier: parsed.node_tier,
          }];
        });
        setShouldScroll(true);
        setLoading(false);
        setIsRequestInFlight(false);
        return;
      }

      // HARTOS telling the page a voiced message, or one sentence of it, is not
      // said (the WAMP copy of what realtimeService's 'voice_failed' also
      // hands over): the page says it in its place (ttsClipPlayer.voiceFailed,
      // which keeps one of the two copies).  It carries no text and no audio.
      if (parsed.action === 'TTS' && parsed.voice_failed) {
        // #194 (rv_194b F2): a tell no voiced send waits on ('early': a /chat answer HARTOS says)
        // lets that answer's line type on by its clock, in its place in the turn as sayTold
        // queues a told sentence: clips before it still play first (rv_194c N2).  Only the line
        // being typed: another turn's tell (a phone's, a background push's) must never take this
        // turn's place in the queue (rv_194d N7; typeWithClip's own rule).
        if (voiceFailed(getTtsAudioElement(), parsed) === 'early'
          && parsed.request_id === voiceTypingRef.current.requestId) {
          const i = parsed.sentence_index;
          queueForTurn(getTtsAudioElement(), parsed.request_id, () => typeWithClip(parsed, true),
            Number.isInteger(i) ? {sentenceIndex: i, sentenceFinal: Boolean(parsed.sentence_final)} : undefined);
        }
        return;
      }

      // TTS audio pushed from backend (the WAMP copy of a clip the SSE 'tts'
      // listener also receives): the same single player, deduped by URL.
      if (parsed.action === 'TTS' && parsed.generated_audio_url) {
        logger.log('TTS AUDIO RECEIVED:', parsed.generated_audio_url);
        playReply(parsed);
        return;
      }

      // #508 split — canned pipeline PROGRESS stages (publish_chat_stage →
      // action 'Status': "Loading your context…", "Recalling…", "Preparing
      // tools…") drive ONLY the "analysing…" spinner override, never the
      // Step container.  The priority-49 / action 'Thinking' container below
      // is reserved for the model's ACTUAL reasoning, so canned milestones no
      // longer masquerade as Thought-process steps.
      if (Number(parsed.priority) === CHAT_BUBBLE_PRIORITY && parsed.action === CHAT_ACTION_STATUS) {
        if (isOtherTurnEnvelope(parsed.request_id, requestIdRef.current)) {
          return; // a background agent's, or an earlier turn's — not this turn
        }
        try {
          const rawText = Array.isArray(parsed.text) ? parsed.text[0] : (parsed.text || '');
          if (rawText) {
            const words = String(rawText).trim().split(/\s+/);
            const preview = words.slice(0, 6).join(' ') + (words.length > 6 ? '…' : '');
            setLatestThinkingText(preview);
            if (staleClearRef.current) clearTimeout(staleClearRef.current);
            staleClearRef.current = setTimeout(() => setLatestThinkingText(''), 3000);
          }
        } catch {}
        return;
      }

      if (Number(parsed.priority) === CHAT_BUBBLE_PRIORITY && parsed.action === CHAT_ACTION_THINKING) {
        const traceRequestId = parsed.request_id || 'unknown';

        // Only show thinking traces that belong to the current turn.  A
        // background agent's traces reach this topic too (HARTOS
        // trace_audience) and belong on the floating window only; they are
        // dropped even before this window has a turn of its own.  An earlier
        // turn's late traces are dropped once a newer turn was sent: each
        // turn carries its own id, so they no longer land in the newer
        // turn's container.
        // The first trace of an open-mic final: HARTOS is working on it, so
        // it takes the current turn now (chatRetry.promoteHeardTurn).
        takeHeardTurnRef.current(parsed.request_id);
        const currentReqId = requestIdRef.current;
        if (isOtherTurnEnvelope(parsed.request_id, currentReqId)) {
          logger.log(`Dropping another turn's thinking trace (req=${traceRequestId}, current=${currentReqId})`);
          return;
        }

        // #508 — feed the spinner's CyclingVerb override.  First 6 words capped.
        // 3s stale-timeout: if no new emit arrives, the text clears and the
        // spinner falls back to CyclingVerb's auto-rotation of generic verbs
        // (Analyzing, Understanding, …).  Each fresh emit resets the timer.
        try {
          const rawText = Array.isArray(parsed.text) ? parsed.text[0] : (parsed.text || '');
          if (rawText) {
            const words = String(rawText).trim().split(/\s+/);
            const preview = words.slice(0, 6).join(' ') + (words.length > 6 ? '…' : '');
            setLatestThinkingText(preview);
            if (staleClearRef.current) clearTimeout(staleClearRef.current);
            staleClearRef.current = setTimeout(() => setLatestThinkingText(''), 3000);
          }
        } catch {}

        logger.log('THINKING MODE DETECTED');

        const thinkingText = parsed.text?.[0] || '';
        const requestId = traceRequestId;

        const uniqueThinkingId = `thinking_step_${Date.now()}_${Math.random()
          .toString(36)
          .substr(2, 9)}`;

        if (!thinkingStartTime) {
          setThinkingStartTime(new Date());
        }

        let containerRequestId = null;
        let userMessageIndex = null;

        setMessages((prev) => {
          const lastUserMessageIndex = prev
            .map((msg, index) => ({msg, index}))
            .reverse()
            .find(({msg}) => msg.type === 'user')?.index;

          if (lastUserMessageIndex === undefined) {
            console.warn('No user message found for thinking step');
            return prev;
          }

          containerRequestId = `${requestId}_after_user_${lastUserMessageIndex}`;
          userMessageIndex = lastUserMessageIndex;

          const existingContainerIndex = prev.findIndex(
            (msg, index) =>
              msg.type === 'thinking_container' &&
              msg.containerRequestId === containerRequestId &&
              index > lastUserMessageIndex
          );

          if (existingContainerIndex >= 0) {
            const updated = [...prev];
            const newThinkingStep = {
              id: uniqueThinkingId,
              content: thinkingText,
              timestamp: new Date(),
              lastUpdated: new Date(),
              isExpanded: false,
              isCompleted: false,
              duration: null,
            };

            updated[existingContainerIndex] = {
              ...updated[existingContainerIndex],
              thinkingSteps: [
                ...updated[existingContainerIndex].thinkingSteps,
                newThinkingStep,
              ],
              lastUpdated: new Date(),
            };

            return updated;
          } else {
            const newThinkingContainer = {
              type: 'thinking_container',
              id: `thinking_container_${containerRequestId}`,
              requestId: requestId,
              containerRequestId: containerRequestId,
              userMessageIndex: lastUserMessageIndex,
              timestamp: new Date(),
              lastUpdated: new Date(),
              isMainExpanded: false,
              isCompleted: false,
              totalDuration: null,
              thinkingSteps: [
                {
                  id: uniqueThinkingId,
                  content: thinkingText,
                  timestamp: new Date(),
                  lastUpdated: new Date(),
                  isExpanded: false,
                  isCompleted: false,
                  duration: null,
                },
              ],
            };

            return [...prev, newThinkingContainer];
          }
        });

        setCurrentThinkingId(containerRequestId);
        setLoading(false);
        // isRequestInFlight stays on: a trace is progress, not the reply, so
        // the spinner and its live stage text run until the reply lands.
        // Clearing it here showed "Thought for X" with no reply (2026-10-02).
        return;
      }

      const responseVideoUrl = parsed.video_link?.video || '';
      const responseAudioUrl = parsed.video_link?.aud_url || '';

      if (extractedText || responseVideoUrl || responseAudioUrl) {
        const endTime = new Date();
        const duration = thinkingStartTime
          ? (endTime - thinkingStartTime) / 1000
          : 0;

        logger.log('🏁 MAIN RESPONSE ARRIVED');
        logger.log('🔍 Current thinking ID:', currentThinkingId);
        logger.log('🔍 Response request_id:', parsed.request_id);
        logger.log('🔍 Duration calculated:', duration);

        let foundAndCompleted = false;

        setMessages((prev) => {
          logger.log('📋 Looking for thinking containers to complete...');

          const thinkingContainers = prev.filter(
            (msg) => msg.type === 'thinking_container'
          );
          logger.log(
            '🔍 Found thinking containers:',
            thinkingContainers.length
          );

          const updated = prev.map((msg) => {
            if (msg.type === 'thinking_container' && !msg.isCompleted) {
              if (
                currentThinkingId &&
                msg.containerRequestId === currentThinkingId
              ) {
                foundAndCompleted = true;
                return {
                  ...msg,
                  isCompleted: true,
                  totalDuration: duration,
                  completedAt: endTime,
                  thinkingSteps: msg.thinkingSteps.map((step) => ({
                    ...step,
                    isCompleted: true,
                    duration: duration / msg.thinkingSteps.length,
                  })),
                };
              }

              if (
                parsed.request_id &&
                (msg.requestId === parsed.request_id ||
                  msg.containerRequestId?.includes(parsed.request_id))
              ) {
                foundAndCompleted = true;
                return {
                  ...msg,
                  isCompleted: true,
                  totalDuration: duration,
                  completedAt: endTime,
                  thinkingSteps: msg.thinkingSteps.map((step) => ({
                    ...step,
                    isCompleted: true,
                    duration: duration / msg.thinkingSteps.length,
                  })),
                };
              }
            }
            return msg;
          });

          if (!foundAndCompleted && thinkingStartTime) {
            for (let i = updated.length - 1; i >= 0; i--) {
              if (
                updated[i].type === 'thinking_container' &&
                !updated[i].isCompleted
              ) {
                updated[i] = {
                  ...updated[i],
                  isCompleted: true,
                  totalDuration: duration,
                  completedAt: endTime,
                  thinkingSteps: updated[i].thinkingSteps.map((step) => ({
                    ...step,
                    isCompleted: true,
                    duration: duration / updated[i].thinkingSteps.length,
                  })),
                };
                break;
              }
            }
          }

          return updated;
        });

        setCurrentThinkingId(null);
        setThinkingStartTime(null);
      }

      // Read here, before the branches below that return: words with no voice
      // link left before their picture was read, so it never showed.
      setUploadedImage((shown) => pictureOf(parsed) || shown);

      if (isTextMode) {
        if (extractedText) {
          const assistantMessage = {
            type: 'assistant',
            content: extractedText,
            source: parsed.source || 'cloud',
            servedBy: parsed.served_by,
            nodeTier: parsed.node_tier,
            // The persona HARTOS named for this person in the agent that
            // pushed it (design_1125 B): the chat header shows the newest
            // of the open agent's (AgentPersonaLabel).
            persona: parsed.persona,
            promptId: parsed.prompt_id,
            // Its turn and its own id: the same words of this turn already
            // on screen (its /chat reply, another leg of this push) are this
            // message (constants/chatBubble.repeatsShownMessage).
            requestId: parsed.request_id,
            msgId: parsed.msg_id,
          };
          setMessages((prev) => {
            if (repeatsShownMessage(assistantMessage, prev)) return prev;
            const newMessages = [...prev, assistantMessage];
            setAnimatingMessageIndex(null);
            setShouldScroll(true);
            return newMessages;
          });
          setLoading(false);
          setIsRequestInFlight(false);
        }
        return;
      }

      const hasText = !!extractedText;
      const hasAudio = !!(responseAudioUrl || responseVideoUrl);
      const hasWaitingText = !!waitingText;

      if (hasText && !hasAudio) {
        const assistantMessage = {
          type: 'assistant',
          content: extractedText,
          source: parsed.source || 'cloud',
          servedBy: parsed.served_by,
          nodeTier: parsed.node_tier,
          persona: parsed.persona,
          promptId: parsed.prompt_id,
          requestId: parsed.request_id,
          msgId: parsed.msg_id,
        };

        setMessages((prev) => {
          if (repeatsShownMessage(assistantMessage, prev)) {
            // Shown already, so no row of its own types.  The voice below
            // still says it and starts the typewriter clock: left on another
            // row (another device's line, drawn whole), that row would retype
            // from blank under these words.
            setAnimatingMessageIndex(null);
            return prev;
          }
          const newMessages = [...prev, assistantMessage];
          setAnimatingMessageIndex(newMessages.length - 1);
          setShouldScroll(true);
          return newMessages;
        });

        // Speak + typewriter: whichever comes first — audio arrival or 5s timeout.
        // Only the device that started a person's turn speaks it; the words
        // show everywhere.  A background agent's message is spoken as before
        // (ttsGuards.speaksPushedText).  A message HARTOS speaks itself
        // (`voiced`: its own clips follow under its request id, owner
        // 2026-11-24 "audio delivered as and when it was fanned out") is
        // left to its own voice, on no clock: its clips, or HARTOS telling
        // the page what of it is not said (voice_failed), which the page then
        // says in its place; with no connection left to carry its clips, the
        // page says it (services/ttsClipPlayer.awaitVoice; rv_voice gap c: a
        // failed clip was silent).  The 5 s race only starts the typewriter:
        // as the page's claim it dropped clips that were only slow (live
        // 12-03: sentences of 5.5 s and 12.4 s, both faces dropped).
        // A heard turn's send arriving as text is HARTOS answering it.
        takeHeardTurnRef.current(parsed.request_id);
        if (ttsEnabled && tts.isAvailable && extractedText
            && speaksPushedText(parsed.request_id, requestIdRef.current, undefined, undefined,
              {promptId: parsed.prompt_id, front: agentInFront()})) {
          const wordCount = extractedText.split(/\s+/).length;
          const estimatedSeconds = Math.max(2, wordCount / 2.5);
          let typewriterStarted = false;
          const startTypewriter = () => {
            if (typewriterStarted) return;
            typewriterStarted = true;
            setDuration(estimatedSeconds);
          };
          // Race: audio arrival vs 5s timeout
          const timeout = setTimeout(startTypewriter, 5000);
          const speakHere = () => tts.speak(extractedText).then(() => {
            clearTimeout(timeout);
            startTypewriter();
          });
          if (!parsed.voiced) {
            speakHere();
          } else {
            // Its own pace now (#194, owner 12-08: "the typing was so fast"): until the
            // race it typed at the duration an earlier reply left.  It waits for each
            // piece of its voice (owner 9 Dec, typeWithClip).
            typeWithVoice(parsed.request_id, extractedText);
            startTypewriter();
            // What the page says of it takes its place in the turn: while an earlier
            // message of the turn is still being said it waits, so it never cuts that
            // clip (rv_voice R3-2).
            // What the page says itself types on by its clock (#194).
            const typeByClock = () => typeWithClip({request_id: parsed.request_id}, true);
            awaitVoice(getTtsAudioElement(), parsed.request_id, {
              sayAll: () => { typeByClock(); return speakHere(); },
              say: (words) => { typeByClock(); return tts.speak(words); },
            });
          }
        }

        setWaitingText(null);
        setLoading(false);
        setIsRequestInFlight(false);
        return;
      }
      if (hasAudio) {
        const textToShow = hasWaitingText
          ? waitingText
          : hasText
          ? extractedText
          : null;

        if (textToShow) {
          const assistantMessage = {
            type: 'assistant',
            content: textToShow,
            source: parsed.source,
            servedBy: parsed.served_by,
            nodeTier: parsed.node_tier,
            persona: parsed.persona,
            promptId: parsed.prompt_id,
            requestId: parsed.request_id,
            msgId: parsed.msg_id,
          };
          setMessages((prev) => {
            if (repeatsShownMessage(assistantMessage, prev)) return prev;
            const newMessages = [...prev, assistantMessage];
            setAnimatingMessageIndex(newMessages.length - 1);
            setShouldScroll(true);
            return newMessages;
          });
          setWaitingText(null);
        }

        setVideoUrl(responseVideoUrl);
        setAudioUrl(responseAudioUrl);
        setIsPlayingResponse(true);
        setLoading(false);
        setIsRequestInFlight(false);
      }
    } catch (err) {
      // Not the end of the turn either (see parse_failed above).
      console.error('Error processing data:', err);
    }
  }, []);

  useEffect(() => {
    logger.log('🎯 currentThinkingId changed:', currentThinkingId);
  }, [currentThinkingId]);

  useEffect(() => {
    logger.log('📝 thinkingMessages1 changed:', messages);
  }, [messages]);

  useEffect(() => {
    // Phase 6 — HART keys now read from canonical session.hart.*
    // instead of 4 independent localStorage.getItem calls.  Same
    // values (the hook is the source of truth and re-reads
    // localStorage on every relevant event).  This eliminates the
    // last inline-localStorage reads from this POST; the surrounding
    // orchestration (currentAgent?.name, companionStatus.isRunning
    // gating) stays in Demopage because it depends on local
    // component state that isn't part of useAuthSession's scope.
    const payload = {
      agentname: currentAgent?.name,
      email: isGuestMode ? guestName : decryptedEmail,
      access_token: token,
      user_id: effectiveUserId,
      // HART identity — persist into user_data.json so reinstall
      // (which wipes WebView2 localStorage) doesn't force the user
      // back through the HART onboarding gate.
      hart_sealed: session.hart.sealed ? 'true' : undefined,
      hart_name: session.hart.name || undefined,
      hart_emoji: session.hart.emoji || undefined,
      hart_language: session.hart.language || undefined,
    };
    // Phase 6 — removed dead `if (companionStatus.isRunning)` gate.
    // Nunba IS the companion now; the React app is served by the same
    // Flask process that serves /api/storage/set.  The gate was a
    // relic of the OmniParser-GUI era when Nunba and the React app
    // were SEPARATE processes communicating via WAMP, and isRunning
    // was set true only on receipt of a COMPANION_STATUS_UPDATE
    // event (Demopage.js:2156).  With unified-process Nunba the
    // WAMP message rarely fires, leaving the POST stranded and
    // user_data.json stale until the WAMP path delivers a status
    // beacon.  Strict improvement: POST now always fires when any
    // identity/agent field changes.
    // Through the one poster of the desktop's sign-in record (plain axios:
    // a refused post must not delete the tab's token as the shared API
    // clients do on a 401).  It never rejects.
    const sendPostRequest = async () => {
      const posted = await postDesktopSignInRecord(payload);
      logger.log('Desktop sign-in record posted:', posted);
    };
    sendPostRequest();
  }, [
    currentAgent?.name,
    decryptedEmail,
    token,
    decryptedUserId,
    session.hart.sealed,
    session.hart.name,
    session.hart.emoji,
    session.hart.language,
  ]);

  useEffect(() => {
    let activeWorker = null;
    let isInitializing = false;

    const initializeWorker = () => {
      if (isInitializing) {
        logger.log('⚠️ Worker initialization already in progress');
        return;
      }

      isInitializing = true;

      try {
        if (activeWorker) {
          logger.log('🔄 Terminating existing worker');
          activeWorker.terminate();
          activeWorker = null;
        }

        const crossbarWorker = new Worker(
          new URL('./crossbarWorker.js', import.meta.url),
          {type: 'module'}
        );

        crossbarWorker.onmessage = (e) => {
          const {type, payload} = e.data;

          switch (type) {
            case 'CONNECTION_STATUS':
              setConnectionStatus(payload);
              break;

            case 'PROGRESS_UPDATE':
              setProgress(payload);
              break;

            case 'DATA_RECEIVED':
              handleDataReceived(payload);
              break;

            case 'LOG':
              break;

            case 'ERROR':
              console.error(`❌ Error:`, payload);
              break;

            case 'COMPANION_STATUS_UPDATE':
              const storedInstallationStatus =
                localStorage.getItem('companionAppInstalled') === 'true';

              if (payload.isInstalled && !storedInstallationStatus) {
                localStorage.setItem('companionAppInstalled', 'true');
              }

              setCompanionStatus((prevStatus) => {
                const finalInstallationStatus =
                  storedInstallationStatus || payload.isInstalled;

                const newStatus = {
                  isInstalled: finalInstallationStatus,
                  isRunning: payload.isRunning,
                  showUI: payload.showUI === true,
                  lastChecked: new Date().toISOString(),
                };

                if (payload.showUI && payload.fromActionRequest) {
                  setShowNotification(true);
                  setTimeout(() => {
                    setShowNotification(false);
                  }, 6000);
                }

                return newStatus;
              });
              break;

            case 'UPDATE_LOCAL_STORAGE':
              localStorage.setItem(payload.key, payload.value);
              break;

            case 'GAME_EVENT':
              // Handled by gameRealtimeService via realtimeService.attachWorker
              break;

            case 'SOCIAL_EVENT':
              // Handled by realtimeService (attachWorker binds its listener)
              break;

            case 'COMMUNITY_EVENT':
              // Handled by realtimeService community handler
              break;

            case 'ACTION_ERROR':
              console.error('Action RPC error:', payload);
              break;

            case 'WARNING':
              console.warn('Worker warning:', payload);
              break;

            default:
              break;
          }
        };

        crossbarWorker.onerror = (error) => {
          console.error('❌ Worker error:', error);
          setConnectionStatus('Worker Error');
          isInitializing = false;
        };

        activeWorker = crossbarWorker;
        setWorker(crossbarWorker);
        realtimeService.attachWorker(crossbarWorker);

        if (decryptedUserId) {
          logger.log(
            '🚀 Initializing worker with user ID:',
            decryptedUserId,
            requestId
          );
          // Local-first: connect to embedded WAMP router (port 8088)
          // when Flask backend is on the same machine OR on the LAN.
          // Recognises localhost, RFC1918 private IPs, .local mDNS hosts,
          // and link-local addresses — see utils/backendHost.js.
          //
          // Privacy invariant: a phone visiting Nunba on a desktop's LAN
          // IP must connect to the LAN crossbar, not the public cloud
          // crossbar.  Before this fix, only literal localhost matched
          // and every cross-device LAN client silently shipped social
          // events through wss://aws_rasa.hertzai.com.
          //
          // localWampUrl rewrites the bundled WAMP_LOCAL_URL to point
          // at the SAME host the SPA was served from (port 8088), so
          // LAN clients reach the desktop's embedded router instead of
          // their own loopback.
          const hostname = window.location.hostname;
          const isLocalBackend = isLocalBackendHost(hostname);
          // Env-override (REACT_APP_WAMP_URL via WAMP_LOCAL_URL) wins
          // over auto-detection — preserves the manual escape hatch
          // for power users / CI / sandbox configurations.
          const envOverride = process.env.REACT_APP_WAMP_URL ? WAMP_LOCAL_URL : null;
          const wsUri = envOverride
            || (isLocalBackend ? localWampUrl(hostname) : WAMP_CLOUD_URL);
          // 2026-05-11: dual-subscribe was considered (subscribe to
          // BOTH guest_user_id AND decryptedUserId topics) but rejected
          // — guest_user_id can be a stale UUID inherited from a prior
          // device session (re-install, shared device); subscribing to
          // it would let this client receive events for an identity it
          // doesn't own.  WAMP router ACL should reject but we can't
          // rely on that.  Instead the state-prop fix (nunba:auth_changed
          // event → Demopage re-decrypts → [decryptedUserId] deps re-
          // fire → worker terminate-and-reinit with the cloud uid)
          // ensures the worker is on the right id BEFORE the first
          // /chat send.  See the auth-sync useEffect at ~L2301.
          crossbarWorker.postMessage({
            type: 'INIT',
            payload: {
              wsUri,
              userId: decryptedUserId,
              maxRetries: 8,
              retryDelay: 5000,
            },
          });
        }
      } catch (error) {
        console.error('❌ Worker initialization error:', error);
        setConnectionStatus('Failed to Initialize');
        // No stream to open here: RealtimeProvider owns the SSE stream that
        // carries local TTS/agent events, and it does not depend on this
        // worker, so a failed worker cannot take the reply audio down.
      } finally {
        isInitializing = false;
      }
    };

    if (!activeWorker) {
      initializeWorker();
    }

    return () => {
      logger.log('🧹 Cleanup: Terminating worker');
      if (activeWorker) {
        realtimeService.detachWorker(activeWorker);
        activeWorker.terminate();
      }
      isInitializing = false;
    };
  }, [decryptedUserId]);

  // SSE identity is owned by RealtimeProvider (realtimeService.setIdentity).
  // This component only attaches and detaches its Crossbar worker, which
  // never opens or re-keys the stream, so the two cannot race.

  // ── Realtime event subscriptions (transport-agnostic) ─────────────────
  // All events arrive via realtimeService (WAMP primary, SSE fallback).
  // No transport-specific code here — realtimeService handles reconnection,
  // dedup, and guest/JWT auth internally.
  // Redirect JS console to server log file (WebView2 has no dev tools access)
  useEffect(() => {
    const _origLog = console.log;
    const _origWarn = console.warn;
    const _origErr = console.error;
    const _send = (level, args) => {
      const msg = args.map(a => typeof a === 'object' ? JSON.stringify(a) : String(a)).join(' ');
      // [Nunba Pill]: the reason behind the desktop's red error pill (app.py
      // setup_connectivity_monitor).  Without it the pill named no failure
      // and no log held one (owner's auto-start, 2026-11-05).
      if (msg.includes('[TTS]') || msg.includes('[SSE]') || msg.includes('[VIDEO]') || msg.includes('[STT]')
          || msg.includes('[Nunba Pill]')) {
        fetch('/api/jslog', { method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({level, msg}) }).catch(() => {});
      }
    };
    console.log = (...args) => { _origLog(...args); _send('log', args); };
    console.warn = (...args) => { _origWarn(...args); _send('warn', args); };
    console.error = (...args) => { _origErr(...args); _send('error', args); };
    return () => { console.log = _origLog; console.warn = _origWarn; console.error = _origErr; };
  }, []);

  useEffect(() => {
    // TTS audio — play when received, skip stale request_ids
    // Persistent audio element — survives across TTS events.
    // WebView2 autoplay policy blocks new Audio().play() from async callbacks.
    // A persistent element primed by user interaction (handleSend click) is allowed.
    // The one shared element (services/ttsAudioElement.js). This block used to
    // create it inline, which meant useTTS could not name it and kept a private
    // `new Audio()` — the split that blinded the voice orb (see that module).
    // Null only where there is no DOM at all; guarded at the point of use
    // below rather than by an early return, so a missing element can never
    // take the realtime subscriptions in this effect down with it.
    const ttsAudio = getTtsAudioElement();

    const unsubTts = realtimeService.on('tts', (data) => {
      console.log('[TTS] Event received:', data.generated_audio_url, 'req:', data.request_id);
      // playPushedTts decides whose turn the clip is; this listener only
      // hands it over, as the WAMP path does.
      playReply(data);
    });
    // HARTOS telling the page what of a voiced message is not said (the SSE copy;
    // handleDataReceived takes the WAMP one), and no connection left to carry a
    // voiced message's clips: the page says it (ttsClipPlayer.awaitVoice).
    // A tell no voiced send waits on lets its answer's line type on in its place in the
    // turn (#194, as the WAMP copy does); only the line being typed (rv_194d N7).
    const unsubVoiceFailed = realtimeService.on('voice_failed', (data) => {
      if (voiceFailed(getTtsAudioElement(), data) === 'early'
        && data.request_id === voiceTypingRef.current.requestId) {
        const i = data.sentence_index;
        queueForTurn(getTtsAudioElement(), data.request_id, () => typeWithClip(data, true),
          Number.isInteger(i) ? {sentenceIndex: i, sentenceFinal: Boolean(data.sentence_final)} : undefined);
      }
    });
    const unsubDropped = realtimeService.on('disconnected', (state) => {
      if (!state || !state.connected) {
        clipsUnreachable(getTtsAudioElement());
        // #194: no clip may come, so the line, still named, types on by its clock (as onStop).
        typeWithClip({request_id: voiceTypingRef.current.requestId}, true);
      }
    });

    // Setup progress — TTS engine install, model downloads.
    // isComplete here only means "install job ended" — it is NOT a
    // "Ready" banner gate.  The banner only turns green when a
    // tts_handshake event with status='ready' arrives (see below).
    // If we keyed the banner off setup_progress text like we used
    // to, the Indic Parler "installed" message flipped the banner
    // green BEFORE verification ran — and then the engine crashed
    // silently on first use (2026-04-18 sympy ModuleNotFoundError).
    // The card's reducer lives beside the card (withSetupProgress): a card
    // that refuses in its first event ends there, and a new run of a job
    // starts its card over.
    const unsubSetup = realtimeService.on('setup_progress', (data) => {
      if (data.type !== 'setup_progress') return;
      setMessages((prev) => withSetupProgress(prev, data));
    });

    // TTS handshake — authoritative voice-ready signal.  Fires
    // AFTER the backend produces real audio bytes for the localized
    // greeting phrase (GREETINGS dict in core.constants).  Only this
    // event is allowed to flip the banner to green.
    const unsubHandshake = realtimeService.on('tts_handshake', (data) => {
      if (data.type !== 'tts_handshake') return;
      // Attach to the matching setup card (by engine name) if one
      // exists; otherwise create a floating handshake card so the
      // verdict still reaches the user on a re-run that skipped install.
      const jobType = `tts_setup_${data.engine}`;
      setMessages((prev) => {
        const existingIdx = prev.findIndex(
          (m) => m.type === 'setup_progress' && m.jobType === jobType
        );
        const handshake = {
          status: data.status,
          engine: data.engine,
          lang: data.lang,
          err: data.err || '',
          fallbacks: Array.isArray(data.fallbacks) ? data.fallbacks : [],
        };
        if (existingIdx >= 0) {
          const updated = [...prev];
          updated[existingIdx] = {
            ...updated[existingIdx],
            handshake,
            // A verified 'ready' is terminal — mark complete so the
            // progress bar fills.  A 'failed' is also terminal.
            isComplete: data.status === 'ready' || data.status === 'failed',
            // Terminal verdicts are still activity: this is the moment the
            // staleness clock should start from, not whenever the install
            // last logged a step.
            updatedAt: new Date(),
          };
          return updated;
        }
        return [...prev, {
          type: 'setup_progress',
          jobType,
          steps: [],
          isComplete: handshake.status === 'ready' || handshake.status === 'failed',
          handshake,
          timestamp: new Date(),
        }];
      });
      // Play the greeting the user just heard the engine synth —
      // inline b64 payload means zero extra fetch.  The engine also
      // played locally on the server host; in dev mode the server
      // and user share a machine, so this guards against double
      // playback by skipping when audio_b64 is empty.
      if (data.status === 'ready' && data.audio_b64) {
        try {
          const bin = window.atob(data.audio_b64);
          const bytes = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
          const blob = new Blob([bytes], { type: 'audio/wav' });
          const url = URL.createObjectURL(blob);
          const audio = new Audio(url);
          audio.play().catch(() => {
            // Autoplay blocked — attach a one-shot click resumer.
            const resume = () => { audio.play().catch(() => {}); document.removeEventListener('click', resume); };
            document.addEventListener('click', resume, { once: true });
          });
        } catch (e) {
          console.warn('[tts_handshake] playback decode failed', e);
        }
      }
    });

    // Capability updates — "I can see/talk/hear" when models load
    const unsubCapability = realtimeService.on('capability_update', (data) => {
      const label = CAPABILITY_LABELS[data.capability];
      if (label && !announcedCapsRef.current.has(data.capability)) {
        announcedCapsRef.current.add(data.capability);
        pushNotification({ type: 'success', message: label });
      }
    });

    // Route SSE chat.response events to the same handler that processes
    // WAMP DATA_RECEIVED events.  realtimeService emits 'chat.response'
    // when EventSource delivers the named SSE event (see
    // realtimeService.js addEventListener array).  Without this
    // subscription, the SSE-delivered priority=49 thinking traces would
    // be silently dropped in desktop mode where crossbarWorker (cloud
    // WAMP) isn't connected.  Dedup via seenMsgIdsRef inside
    // handleDataReceived prevents double-render when WAMP + SSE both
    // deliver the same msg_id.
    const unsubChatResponse = realtimeService.on('chat.response', handleDataReceived);

    return () => {
      unsubTts(); unsubSetup(); unsubHandshake(); unsubCapability();
      unsubChatResponse(); unsubVoiceFailed(); unsubDropped();
    };
  }, [handleDataReceived]);

  // A turn this user made on another device (phone, another window) for the
  // agent open here.  HARTOS publishes every persisted turn as chat.new with
  // the device it came from; this device's own turns are already on screen
  // from its /chat reply, so they are dropped by device id, and a turn that
  // arrives twice (SSE and WAMP, or a replay) is dropped by its msg_id.
  useEffect(() => {
    let deviceId = null;
    getStableDeviceIdOnce().then((id) => { deviceId = id; }, () => {});
    return subscribeChatNew((row) => {
      if (!isRemoteChatTurn(row, deviceId)) return;
      const openAgent = String(currentAgentRef.current?.prompt_id || '');
      if (String(row.prompt_id || '') !== openAgent) return;
      setMessages((prev) => {
        if (prev.some((m) => m.messageId === row.msg_id)) return prev;
        const mirrored = {
          type: row.role,
          content: row.content,
          messageId: row.msg_id,
          // Its turn: an agent's reply mirrored here repeats the send of its
          // turn this page already shows (constants/chatBubble.
          // repeatsShownMessage).  No msgId: the server's ids are not a
          // push's.
          requestId: row.request_id,
          sourceDevice: row.device_id || 'another device',
        };
        if (repeatsShownMessage(mirrored, prev)) return prev;
        return [...prev, mirrored];
      });
      setShouldScroll(true);
    });
  }, []);

  // Once per turn, since each turn has its own id: the worker's confirmation
  // publish (com.hertzai.hevolve.confirmation) names the turn it is for.
  useEffect(() => {
    if (requestId && worker) {
      logger.log('📋 Sending request ID to worker:', requestId);
      setRequestIdFromCrossbar(requestId);
      worker.postMessage({
        type: 'SET_REQUEST_ID',
        payload: {
          request_Id: requestId,
        },
      });
    }
  }, [requestId, worker]);
  // Auth-state sync — re-decrypt localStorage and push to React state
  // on (a) initial mount, (b) cross-tab `storage` events, and (c) the
  // same-tab `nunba:auth_changed` event dispatched by OtpAuthModal
  // after a successful login.  Previously this effect's dep array was
  // `[decryptedEmail, decryptedUserId]` — its OWN state — which made it
  // self-referential: it could not detect a fresh localStorage write
  // from another component (OtpAuthModal navigates without reload, so
  // mount-time hydration never re-runs).  That left `decryptedUserId`
  // stuck at the pre-login value, broke worker subscription topics
  // (`com.hertzai.*.<stale_uid>`) and SSE registration, and silently
  // dropped chat + TTS responses.  Regression captured 2026-05-11.
  useEffect(() => {
    const sync = (evtSource) => {
      const encryptedUserId = localStorage.getItem('user_id');
      const encryptedEmail = localStorage.getItem('email_address');
      if (encryptedUserId && encryptedEmail) {
        const userId = decrypt(encryptedUserId);
        const email = decrypt(encryptedEmail);
        setDecryptedUserId(userId);
        setDecryptedEmail(email);
        // guest_mode is cleared by OtpAuthModal on successful login;
        // mirror that into React state so effectiveUserId flips from
        // guestUserId to decryptedUserId in the same tick.
        if (localStorage.getItem('guest_mode') !== 'true') {
          setIsGuestMode(false);
        }
        logger.log(`auth sync (${evtSource}): user_id=${userId}, isGuest=false`);
      }
    };
    sync('mount');
    const onStorage = () => sync('storage');         // other tab
    const onAuthChanged = () => sync('auth_changed'); // same tab (OtpAuthModal)
    window.addEventListener('storage', onStorage);
    window.addEventListener('nunba:auth_changed', onAuthChanged);
    return () => {
      window.removeEventListener('storage', onStorage);
      window.removeEventListener('nunba:auth_changed', onAuthChanged);
    };
  }, []);

  // Guest name uniqueness check when internet becomes available
  useEffect(() => {
    if (!isGuestMode) return;
    const guestVerified = localStorage.getItem('guest_name_verified');
    if (guestVerified === 'true') return;

    const checkGuestName = async () => {
      if (!navigator.onLine) return;
      try {
        const data = await agentApi.checkHandle(guestName);
        if (data.available) {
          localStorage.setItem('guest_name_verified', 'true');
          setGuestNameConflict(null);
        } else {
          // Forge legendary variants — anime-style suffixes, not boring numbers
          const _suffixes = ['zen', 'ra', 'ki', 'va', 'rin', 'ax', 'ix', 'on', 'ex', 'ith', 'ark', 'os'];
          const _pick = (arr) => arr[Math.floor(Math.random() * arr.length)];
          setGuestNameConflict({
            taken: true,
            suggestions: data.suggestions || [
              `${guestName}${_pick(_suffixes)}`,
              `${guestName}${_pick(_suffixes)}`,
              `${guestName}${_pick(_suffixes)}`,
            ].filter((v, i, a) => a.indexOf(v) === i), // dedupe
          });
        }
      } catch (err) {
        console.warn('Guest name check failed:', err.message);
      }
    };

    checkGuestName();
    const handleOnline = () => checkGuestName();
    window.addEventListener('online', handleOnline);
    return () => window.removeEventListener('online', handleOnline);
  }, [isGuestMode, guestName]);

  const handleGuestNameChange = (newName) => {
    setGuestName(newName);
    localStorage.setItem('guest_name', newName);
    localStorage.setItem('guest_name_verified', 'true');
    setGuestNameConflict(null);
  };

  const isIdleVideo = (videoUrl) => {
    return videoUrl === idleVideoUrl;
  };

  const handleImgError = (e) => {
    e.target.style.display = 'none';
  };

  const handleVideoError = (e) => {
    // A live avatar reply plays on its own layer and handles its own errors (utils/liveAvatar
    // falls back to the audio, #129); this element holds the idle clip or a reply's clip.
    // Nothing is hidden for good any more: that left video mode with no face for every later
    // reply (owner 27 Nov).  A failed idle face falls back to the voice orb and is not retried;
    // a failed clip goes back to the idle face (utils/idleFace).
    const next = afterVideoError({
      failedSrc: e.target.src,
      idleUrl: idleVideoUrl,
      failedIdle: failedIdleUrlsRef.current,
    });
    if (next.clearIdle) setIdleVideoUrl(null);
    setVideoUrl(next.videoUrl);
  };

  const handleMediaEnded = (e) => {
    try {
      logger.log('🎬 Media ended, returning to idle video');
      logger.log('🔊 Current audioUrl:', audioUrl);
      logger.log('🎥 Current videoUrl:', videoUrl);

      // The idle clip's own loop end is not the end of a reply: a reply heard without a
      // face may be playing in the audio element meanwhile.  Clearing the reply's state
      // here unmuted the idle sound over it mid-reply (review of 2a90aba0 F1).  The idle
      // clip only restarts.
      const ended = e && e.target;
      const idleLooped = Boolean(ended)
        && sameMediaUrl(ended.currentSrc || ended.src, idleVideoUrl);
      // #222: the idle clip's own end plays it again in place.  The reload below (src + load())
      // emptied the panel for a moment at every loop (owner, 8 Dec, build #37); play() on an
      // ended clip starts it from frame 0 with its last frame still on screen, and fires 'play'
      // (applyIdleSound's loop-start rule).
      if (idleLooped && mediaMode === 'video') {
        Promise.resolve(ended.play()).catch((err) => console.warn('Idle video play failed:', err));
        return;
      }
      if (!idleLooped) {
        setIsPlayingResponse(false);
        setAnimatingMessageIndex(null);
        setAudioUrl(null); // This should clear the audio URL
      }

      // Get idle video URL
      let targetIdleUrl = idleVideoUrl;
      if (!targetIdleUrl) {
        // the one pick (utils/idleFace): a link that already failed is not tried again (no loop)
        // the open agent's own clip, or the page's agent's only while none is open (as above)
        targetIdleUrl = idleLinkOf(currentAgent || agentData, failedIdleUrlsRef.current);
        if (targetIdleUrl) setIdleVideoUrl(targetIdleUrl);
      }

      // Only restore idle video in full video mode (not audio-only or text)
      if (targetIdleUrl && mediaMode === 'video') {
        logger.log('🎥 Setting idle video:', targetIdleUrl);
        setTimeout(() => {
          // A live face plays on its own layer (#129), so the idle clip restarts under it too:
          // the face then fades out onto a moving idle clip, not a frozen frame.
          setVideoUrl(targetIdleUrl);

          if (videoRef.current) {
            videoRef.current.src = targetIdleUrl;
            videoRef.current.load();

            videoRef.current.addEventListener(
              'canplay',
              () => {
                videoRef.current
                  .play()
                  .catch((err) => console.warn('Idle video play failed:', err));
              },
              {once: true}
            );
          }
        }, 200);
      } else {
        // Audio-only or text mode: clear video after response ends
        setVideoUrl(null);
      }
    } catch (error) {
      console.error('Error handling media end:', error);
    }
  };

  const handleButtonClick = (chat) => {
    stopLiveAvatar(); // the last agent's live reply ends with its chat
    // No blanking here (#176): a click on the agent already open kept no idle clip, as the idle
    // effect, keyed on the agent, never runs again; on a real switch that effect sets the new
    // agent's own clip (hevolve.ai twin, Hevolve 24053ef).  Agents compare by agentKey (F2).
    setCurrentAgent(chat);
    logger.log('hello');
    if (chat && agentKey(chat) !== agentKey(currentAgent)) {
      // The last agent's picture closes with its chat (#19); the next agent's own push or
      // reply brings its own (pictureOf).
      setUploadedImage(null);
      // for save messsage
      if (currentAgent?.prompt_id && messages.length > 0) {
        logger.log(
          `💾 Saving ${messages.length} messages before switching to ${chat.name}`
        );
        saveMessagesToStorage(messages, currentAgent.prompt_id || currentAgent.id, currentAgent.name);
      }

      logger.log(`🧹 Clearing messages for agent switch to: ${chat.name}`);
      const carriedSetup = messages.filter(isGlobalSetupCard);
      setMessages(carriedSetup);

      setCurrentAgent(chat);
      // #205: the URL change below gives this page a new agentData, so the agent read runs again
      // and restores the agent active_agent_id names; it names the picked one, as the URL effect
      // writes it.  Left on the agent before, the read reopened that one and the URL effect saved
      // the picked agent's chat under its id (build #38, 9 Dec 17:50:44, Einstein's chat saved as
      // Quick Lesson's).
      const pickedId = chat.prompt_id || chat.id;
      if (pickedId) localStorage.setItem('active_agent_id', String(pickedId));
      // An open reads the agent's history from the server, never the cache: that read tells
      // HARTOS the agent was opened (#195 face; rv_278 C1).  This switch's other loads share it.
      forgetServerHistory(pickedId);

      setTimeout(() => {
        const savedMessages = loadMessagesFromStorage(chat.prompt_id);
        logger.log(
          `📥 Loading ${savedMessages.length} messages for agent: ${chat.name}`
        );
        // The agent's questions still open in its chat go back in
        // (withOpenChatAsks): the overlay moved them in before this load.
        setMessages(withOpenChatAsks(
          mergeCarriedSetupCards(savedMessages, carriedSetup), askStatesRef.current));
      }, 100);

      setIsOpen(false);
      navigate(agentPath(chat));
    } else {
      logger.log('Same agent or agent not found');
    }
  };

  // The chat's header row (persona label, voice pill, bell, GPU badge) is
  // pinned below the orb or video pane and steps out of the way while the
  // person scrolls down; a scroll up brings it back (owner 2026-12-09: "it shd
  // intelligently hide show only when we scroll up pinned below the voice viz
  // or video container").  useScrollDirection owns which way the person is
  // scrolling; the row only gets an attribute, never state, so scrolling
  // re-renders nothing (owner: "no regression and no latency").  The row's own
  // height is the move that flips it, measured from the turning point.
  const chatColumnRef = useRef(null);
  const headerRowRef = useRef(null);
  const flipHeaderRow = useCallback((direction) => {
    const row = headerRowRef.current;
    if (!row) return;
    if (direction === 'down') row.setAttribute('data-hidden', '');
    else row.removeAttribute('data-hidden');
  }, []);
  useScrollDirection({
    target: chatColumnRef,
    onFlip: flipHeaderRow,
    threshold: () => (headerRowRef.current ? headerRowRef.current.offsetHeight : 0),
  });

  // Where the reader was before the newest change: at the end of the chat or
  // scrolled up.  Read on every scroll of the chat's box, so a row that has
  // just grown the chat does not count as the reader scrolling up.
  // The listener is attached on every render and removed by that render's own
  // cleanup, so attach and detach always pair up.  A guard that skipped the
  // attach for the same box lost the listener after one re-render, because
  // React had already run the cleanup (rv_onemic M1, 2026-11-29).
  const chatAtEndRef = useRef(true);
  const chatTopRef = useRef(0); // the box's scrollTop at the last scroll event
  useEffect(() => {
    const box = chatScrollBox(messagesEndRef.current);
    if (!box) return undefined;
    // #258 (rv_M1210 F3): a scroll up by the reader, short of the very end, is a reader who has
    // left the end, however near it, so a typing line never pulls them back.  A box that only
    // shrank (scrollTop clamped) stays at its very end and still counts.
    const onScroll = () => {
      const up = box.scrollTop < chatTopRef.current;
      chatTopRef.current = box.scrollTop;
      chatAtEndRef.current = up && box.scrollHeight - box.scrollTop - box.clientHeight > 2
        ? false : boxAtEnd(box);
    };
    box.addEventListener('scroll', onScroll, {passive: true});
    return () => box.removeEventListener('scroll', onScroll);
  });

  // The end of the chat as this effect last saw it (chatEnd), so a toggle of
  // a thought process container is not followed (#82/#111).
  const chatEndRef = useRef(null);
  useEffect(() => {
    // The chat follows its messages down to the end for the person's own
    // send, and for anything else only when they were at the end
    // (followsNewMessages).  Until 2026-11-29 every change scrolled.
    const last = messages[messages.length - 1];
    const endNow = chatEnd(messages);
    // The chat filled from no rows: an agent opened or switched to (its chat
    // is cleared to the setup cards, then loaded), or the server copy filled
    // an empty chat.  It lands on the latest message at once, wherever the
    // view sat over the setup cards (#200, owner 2026-12-08: "after an agent
    // is selected it usually scrolls to bottom immediately").
    const filled = endNow.rows > 0 && !(chatEndRef.current && chatEndRef.current.rows);
    const follow = filled || followsNewMessages({
      lastType: last && last.type, shouldScroll, wasAtEnd: chatAtEndRef.current,
      endBefore: chatEndRef.current, endNow,
    });
    chatEndRef.current = endNow;
    // Not moved: read where the reader is from the box itself.  Opening a
    // trace makes the chat taller with no scroll event (#82/#111 review).
    if (!follow) chatAtEndRef.current = boxAtEnd(chatScrollBox(messagesEndRef.current));
    setTimeout(() => {
      if (follow) scrollToBottom(filled ? 'auto' : 'smooth');
      if (shouldScroll) setShouldScroll(false);
    }, 50);
  }, [messages, shouldScroll]);

  const scrollToBottom = (behavior) => {
    if (messagesEndRef.current) {
      messagesEndRef.current.scrollIntoView({
        behavior,
        block: 'nearest',
        inline: 'nearest',
      });
    }
  };

  // #258 (walk W40, 10 Dec: a list typed below the fold): a typed line grows the chat with no
  // change of its messages, so the effect above never saw it.  Each growth is the end moving, so
  // the same rule follows it (followsNewMessages): only a reader at the end is moved, never one
  // who scrolled up to read (#111 is the reverse: a toggle moves no end, so nothing moves).
  const followTyping = () => {
    if (followsNewMessages({lastType: 'assistant', shouldScroll: false,
      wasAtEnd: chatAtEndRef.current, endBefore: null, endNow: null})) scrollToBottom('auto');
  };
  // ...and a line drawn whole before its typing is done (its voice or face ended) grows it too.
  const typedRowRef = useRef(null);
  useEffect(() => {
    if (typedRowRef.current !== null && animatingMessageIndex === null) followTyping();
    typedRowRef.current = animatingMessageIndex;
  }, [animatingMessageIndex]); // eslint-disable-line react-hooks/exhaustive-deps

  // ── The drawn part of the chat (CHAT_WINDOW, chatWindowStart; owner 2026-12-13) ──
  // What the last commit drew: its first message (anchor), its start, the agent, the list.
  const chatWindowRef = useRef({anchor: null, first: null, start: 0, agent: null, list: []});
  const [, setChatWindowGrown] = useState(0);
  // The box's height and scrollTop before older rows are drawn at the top, so the rows the
  // reader was looking at stay where they were (WhatsApp/Teams); used by one commit within 2 s.
  const chatKeepRef = useRef(null);
  // The older-page read of the open agent: one at a time, none once the server has no more.
  // reveal: the list before its older rows were put in front, until a commit draws them.
  const olderChatRef = useRef({agent: null, loading: false, done: false, reveal: null});
  const openChatKey = String(currentAgent?.prompt_id || currentAgent?.id || '');
  const chatFrom = chatWindowStart(messages, chatWindowRef.current, openChatKey);
  const shownMessages = useMemo(
    () => (chatFrom > 0 ? messages.slice(chatFrom) : messages), [messages, chatFrom]);
  // ChatMessageList's updaters find rows by their index in what it draws: they run on that part.
  const setShownMessages = useCallback((update) => setMessages((prev) => {
    if (typeof update !== 'function') return update;
    const held = chatWindowRef.current;
    const at = held.anchor ? prev.indexOf(held.anchor) : 0;
    const from = at >= 0 ? at : held.start;
    return from > 0 ? [...prev.slice(0, from), ...update(prev.slice(from))] : update(prev);
  }), []);
  useLayoutEffect(() => {
    const first = messages[chatFrom] || null;
    chatWindowRef.current = {
      anchor: messages.length > CHAT_WINDOW ? first : null,
      first,
      start: chatFrom,
      agent: openChatKey,
      list: messages,
    };
    const keep = chatKeepRef.current;
    if (keep && Date.now() - keep.at > 2000) {
      chatKeepRef.current = null;
    } else if (keep && keep.first !== first) { // the top of the chat changed: keep the reader's rows
      chatKeepRef.current = null;
      const box = chatScrollBox(messagesEndRef.current);
      if (box) box.scrollTop = keep.top + (box.scrollHeight - keep.height);
    }
    // The server's older rows are in the list now (loadOlderChat): draw them above.
    // Only when they landed hidden behind the drawn part (its first row is the same).
    const older = olderChatRef.current;
    if (older.reveal && older.reveal.list !== messages) {
      const {first: firstBefore} = older.reveal;
      older.reveal = null;
      if (chatFrom > 0 && first === firstBefore) showOlderMessages();
    }
  });
  const keepChatScroll = () => {
    const box = chatScrollBox(messagesEndRef.current);
    chatKeepRef.current = box
      ? {height: box.scrollHeight, top: box.scrollTop, first: chatWindowRef.current.first, at: Date.now()}
      : null;
  };
  // CHAT_WINDOW more of the messages the page holds, drawn above.  False when it holds none.
  const showOlderMessages = () => {
    const held = chatWindowRef.current;
    const at = held.anchor ? held.list.indexOf(held.anchor) : -1;
    if (at <= 0) return false;
    keepChatScroll();
    const start = Math.max(0, at - CHAT_WINDOW);
    chatWindowRef.current = {...held, anchor: held.list[start], start};
    setChatWindowGrown((n) => n + 1);
    return true;
  };
  // The page holds no older message: the server's page of rows before the oldest one, through
  // the same loader as the agent's open (restoreServerHistory, `before`), put in front.
  const loadOlderChat = () => {
    const open = currentAgentRef.current;
    const id = open?.prompt_id || open?.id;
    if (!id) return;
    if (olderChatRef.current.agent !== String(id)) {
      olderChatRef.current = {agent: String(id), loading: false, done: false, reveal: null};
    }
    const older = olderChatRef.current;
    if (older.loading || older.done) return;
    const list = chatWindowRef.current.list;
    const firstTime = firstChatTime(list);
    // No timed message to page back from (a switch in progress shows only setup cards).
    if (firstTime === Infinity) return;
    // A server message carries its row's created_date as it is stored: the exact cut.
    const oldest = list.find((m) => isChatMessage(m) && timeOf(m) === firstTime);
    const before = typeof oldest?.timestamp === 'string' ? oldest.timestamp : new Date(firstTime).toISOString();
    older.loading = true;
    restoreServerHistory({
      readFn: chatApi.getConversation,
      userId: effectiveUserId || localStorage.getItem('guest_user_id') || 'guest',
      promptId: id,
      before,
      isOpen: (pid) => {
        const now = currentAgentRef.current;
        return String(now?.prompt_id || now?.id) === String(pid);
      },
      setMessages: (update) => {
        setMessages((prev) => {
          const next = update(prev);
          if (next !== prev) {
            keepChatScroll(); // runs before the commit, so it reads the box as it is now
            // They arrive behind the anchor, so hidden: the commit that holds them draws them.
            older.reveal = {list: prev, first: chatWindowRef.current.first};
          }
          return next;
        });
      },
    }).then((added) => {
      older.loading = false;
      // 0: the server has no older row.  null: it could not be read (Flask busy), so the next
      // scroll up asks again (rv_278 m4).
      if (added === 0) older.done = true;
    });
  };
  // A scroll up to near the top draws the older messages: those held first, then the server's.
  // Attached on every render, as the listener above, so it always sees this render's list.
  useEffect(() => {
    const box = chatScrollBox(messagesEndRef.current);
    if (!box) return undefined;
    let lastTop = box.scrollTop;
    const onScroll = () => {
      const up = box.scrollTop < lastTop;
      lastTop = box.scrollTop;
      if (!up || box.scrollTop > CHAT_OLDER_AT_PX) return;
      if (!showOlderMessages()) loadOlderChat();
    };
    box.addEventListener('scroll', onScroll, {passive: true});
    return () => box.removeEventListener('scroll', onScroll);
  });

  const handlePlay = async () => {
    if (isTextMode) {
      logger.log('Text mode is enabled, skipping video playback');
      return;
    }

    if (videoRef.current) {
      try {
        if (videoRef.current.readyState >= 2) {
          await videoRef.current.play();
        } else {
          videoRef.current.addEventListener(
            'canplay',
            async () => {
              try {
                await videoRef.current.play();
              } catch (err) {
                console.error('Video play failed after canplay:', err);
              }
            },
            {once: true}
          );
        }
      } catch (error) {
        console.error('Video playback failed:', error);
      }
    }
  };

  const TextModeToggle = () => (
    <button
      onClick={toggleTextMode}
      className={`btn-feedback flex items-center gap-2 px-3 py-1 rounded-lg transition-colors ${
        mediaMode === 'text'
          ? 'bg-blue-600 text-white'
          : mediaMode === 'video'
          ? 'bg-purple-600 text-white'
          : 'bg-gray-700 text-gray-200 hover:bg-gray-600'
      }`}
      title={`Current: ${mediaMode === 'audio' ? 'Audio Only' : mediaMode === 'video' ? 'Video Mode' : 'Text Mode'}`}
    >
      <FileText className="w-4 h-4" />
      <span className="text-sm">{mediaMode === 'audio' ? 'Audio' : mediaMode === 'video' ? 'Video' : 'Text'}</span>
    </button>
  );

  const onDocumentLoadSuccess = ({numPages}) => {
    setNumPages(numPages);
    setCurrentPage(1);
  };

  const nextPage = () =>
    setCurrentPage((prev) => (prev < numPages ? prev + 1 : prev));
  const prevPage = () => setCurrentPage((prev) => (prev > 1 ? prev - 1 : prev));

  // BCP-47 locale map for Web Speech API (needs ta-IN not ta)
  const _sttLangMap = {
    en: 'en-US', ta: 'ta-IN', hi: 'hi-IN', te: 'te-IN', bn: 'bn-IN',
    gu: 'gu-IN', kn: 'kn-IN', ml: 'ml-IN', mr: 'mr-IN', pa: 'pa-IN',
    ur: 'ur-PK', as: 'as-IN', ne: 'ne-NP', sa: 'sa-IN', or: 'or-IN',
    es: 'es-ES', fr: 'fr-FR', de: 'de-DE', pt: 'pt-BR', ru: 'ru-RU',
    ja: 'ja-JP', ko: 'ko-KR', zh: 'zh-CN', ar: 'ar-SA', it: 'it-IT',
    tr: 'tr-TR', vi: 'vi-VN', th: 'th-TH', id: 'id-ID',
  };

  // MediaRecorder fallback refs (used when Web Speech API is unavailable, e.g. macOS WKWebView)
  const mediaRecorderRef = useRef(null);
  const audioChunksRef = useRef([]);
  // True while the native pywebview mic bridge is actively recording —
  // lets handleStop() know to call native_mic_stop() instead of (or in
  // addition to) recognitionRef/mediaRecorderRef.
  const nativeMicActiveRef = useRef(false);
  // True while native_mic_stop()'s transcribe round-trip is in flight —
  // isRecording stays true during this window (so the UI still shows
  // "busy"), so a second click on the now-showing-stop button would
  // otherwise re-enter handleStop and, since nativeMicActiveRef already
  // flipped false, fall through to clearing isRecording/micBusyRef early
  // — reopening the race with the still-pending native_mic_stop() call.
  const nativeMicStoppingRef = useRef(false);
  // True from the instant handleStart is clicked until the mic interaction
  // is fully resolved (recording confirmed active, or every tier failed).
  // isRecording alone isn't enough to guard re-clicks: every tier has an
  // async gap (getUserMedia/fetch/native_mic_start round-trip) BEFORE
  // isRecording flips true, and a re-click during that gap raced past the
  // isRecording check and hit the Python side's "already recording" guard
  // repeatedly.  This ref closes that window synchronously.
  const micBusyRef = useRef(false);

  const handleStart = () => {
    if (isRecording || micBusyRef.current) return;
    micBusyRef.current = true;
    // One mic.  Started by the page or by the button, it is the always-on mic
    // (owner 2026-11-29: "the click of mic butto is to start the always on
    // mic, these are not two different or sepewrate things they are one and
    // the same").  It stays open; what it hears shows live as ghost text in
    // the text box (liveHeard), never written into it; each utterance is sent after its
    // pause marked open_mic ({ openMic: true }), and HARTOS decides whether
    // the agent answers (useSpeechRecognition.micTurnText).  Until then a
    // click opened a push-to-talk mic that dictated into the text box.

    // Barge-in: if TTS is playing, stop it before starting mic
    if (tts.isSpeaking) {
      tts.stop();
      setDuration(0);
      setAnimatingMessageIndex(null);
    }

    // ── Native mic fallback (pywebview JS-Python bridge) ──
    // Used when getUserMedia AND the browser SpeechRecognition API are both
    // unavailable (macOS WKWebView over HTTP, where WKWebView denies
    // getUserMedia() and SpeechRecognition errors 'not-allowed').  Records
    // via Python sounddevice and transcribes via Whisper server-side.
    // Shared by both call sites in _useWebSpeech below (unsupported API,
    // and a live 'not-allowed'/'service-not-allowed' error) so the fallback
    // logic isn't duplicated.
    const _useNativeMic = () => {
      if (!(window.pywebview && window.pywebview.api && window.pywebview.api.native_mic_start)) {
        alert('Microphone is not available. Please check System Settings > Privacy > Microphone.');
        micBusyRef.current = false;
        return;
      }
      console.log('[STT] Using native pywebview mic capture');
      // Talk for as long as you need — click the mic button again (handleStop)
      // to end the recording and transcribe. Safety-capped server-side at 30s.
      setInputMessage('Listening... (click mic again to stop)');
      window.pywebview.api.native_mic_start().then((result) => {
        if (result === 'ok') {
          nativeMicActiveRef.current = true;
          setIsRecording(true);
        } else {
          setInputMessage('');
          micBusyRef.current = false;
          console.warn('[STT] Native mic start failed:', result);
        }
      }).catch((err) => {
        setInputMessage('');
        micBusyRef.current = false;
        console.error('[STT] Native mic start call failed:', err);
      });
    };

    // Tier 1: WebSocket streaming STT (GPU faster-whisper, real-time)
    // Tier 2: Browser Web Speech API (fallback)
    // Tier 3: Native pywebview mic bridge (macOS WKWebView last resort)
    const _useStreamingWhisper = async () => {
      try {
        // Discover streaming STT WebSocket port
        const portResp = await fetch('/voice/stt/stream-port');
        if (!portResp.ok) return false;
        const { url: wsUrl } = await portResp.json();
        if (!wsUrl) return false;

        const stream = await navigator.mediaDevices.getUserMedia({ audio: MIC_CONSTRAINTS });

        let autoSendTimer = null;
        let fullText = '';
        // The audio nodes, made below; the link's give-up tears them down.
        let audioCtx = null;
        let source = null;
        let processor = null;
        const stopAudio = () => {
          try { if (processor) processor.disconnect(); } catch { /* gone */ }
          try { if (source) source.disconnect(); } catch { /* gone */ }
          try { if (audioCtx && audioCtx.state !== 'closed') audioCtx.close().catch(() => { /* gone */ }); } catch { /* gone */ }
          stream.getTracks().forEach(t => t.stop());
        };
        // A signed-in person's id labels their voice window on the server
        // (whisper_tool: which voice said each final); it never authorizes
        // anything.  The same id this page's chat request sends.
        const sttUrl = effectiveUserId && effectiveUserId !== 'guest'
          ? `${wsUrl}${wsUrl.includes('?') ? '&' : '?'}user_id=${encodeURIComponent(effectiveUserId)}`
          : wsUrl;

        // One speech socket kept open for as long as the mic is: it
        // reconnects, holding what is said meanwhile, and says so when it
        // cannot (useSpeechRecognition.openSttLink, shared with the hook).
        // Owner 2026-11-24: this mic's socket died at 14:39, the button kept
        // showing Stop, and nothing said from 15:00 to 15:06 was heard.
        // The speech server's plain words for why nothing was heard yet
        // (whisper_tool: the voice model is still downloading, or this
        // computer cannot run one for the person's language).  Every pause
        // repeats it, so it shows once until words are heard again.
        let lastNotice = '';
        const onMessage = (evt) => {
          try {
            const data = JSON.parse(evt.data);
            if (data.notice && !data.text?.trim()) {
              if (data.notice !== lastNotice) {
                lastNotice = data.notice;
                pushNotification({ type: 'info', message: data.notice });
              }
              return;
            }
            // The live row (setLiveHeard): what the mic hears now, in the
            // person's bubble at the end of the chat.
            if (data.is_final && !data.text?.trim()) {
              // The server ended an utterance that kept no words after it had
              // shown some (whisper_tool: room only, too short, nothing left
              // after its gate): the row goes back to the words still waiting
              // to be sent.  Without this the last interim stayed on screen
              // (rv_livemic MF-1).  An interim since the last final held
              // their send; it counts again from here.
              setLiveHeard(fullText);
              sendAfterPause();
              return;
            }
            if (data.text?.trim()) {
              lastNotice = '';
              if (data.is_final) {
                const words = micTurnText(data.text);
                if (!words) {
                  setLiveHeard(fullText);
                  return;
                }
                fullText += (fullText ? ' ' : '') + words;
                setLiveHeard(fullText);
                sendAfterPause();
              } else {
                // Words after a final hold its send: the 1 s pause counts from
                // the last words heard (owner 12-03).
                clearTimeout(autoSendTimer);
                setLiveHeard(fullText + (fullText ? ' ' : '') + data.text.trim());
              }
            }
          } catch { /* ignore malformed messages */ }
        };
        // What the mic heard is sent 1 s after the last words the server gave,
        // interim or final (owner 12-03), marked open_mic.  The text box is
        // never written: the person may be typing in it.
        const sendAfterPause = () => {
          clearTimeout(autoSendTimer);
          if (!fullText.trim()) return;
          autoSendTimer = setTimeout(() => {
            if (fullText.trim() && handleSendRef.current) {
              handleSendRef.current({ openMic: true, text: fullText });
              fullText = '';
              // The turn's own bubble takes the live row's place.
              setLiveHeard('');
            }
          }, 1000);
        };
        const onGiveUp = () => {
          stopAudio();
          clearTimeout(autoSendTimer);
          setLiveHeard('');
          if (fullText.trim() && handleSendRef.current) {
            handleSendRef.current({ openMic: true, text: fullText });
            fullText = '';
          }
          recognitionRef.current = null;
          setIsRecording(false);
          micBusyRef.current = false;
          pushNotification({ type: 'warning', message: MIC_STOPPED_CUE });
        };
        const link = openSttLink(sttUrl, {
          // No pinned language: Whisper detects what was spoken, so the
          // person can talk in any language.  (This used to pin
          // hart_language "so Whisper doesn't auto-detect"; on an 'en' box
          // that decoded every other language as English.)  The mic stays
          // open, so the server ends each utterance at a pause (it has no
          // release to wait for).  It also says which mic it opened (#336).
          config: sttConfigMessage(undefined, { continuous: true, mic: micOf(stream) }),
          onMessage,
          // A socket that comes back: the words a dropped socket stranded are
          // sent 1 s after it, as after an empty final (the server never ends
          // the open utterance on a drop).  On the first open none wait.
          onOpen: () => {
            setLiveHeard(fullText);
            sendAfterPause();
          },
          onGiveUp,
        });

        // Record audio and send chunks over WebSocket
        // Use AudioWorklet or ScriptProcessor to get raw PCM
        // Note: WKWebView on macOS may ignore sampleRate constraint and
        // give hardware rate (48kHz). We resample to 16kHz before sending.
        const TARGET_RATE = 16000;
        audioCtx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: TARGET_RATE });
        const actualRate = audioCtx.sampleRate;
        const needsResample = actualRate !== TARGET_RATE;
        source = audioCtx.createMediaStreamSource(stream);
        const FRAME_SAMPLES = MIC_FRAME_SAMPLES;
        processor = audioCtx.createScriptProcessor(FRAME_SAMPLES, 1, 1);

        processor.onaudioprocess = (e) => {
          // Every frame is sent, while the agent speaks too: the browser's
          // canceller takes the agent's voice off the line (MIC_CONSTRAINTS),
          // so a person who talks over the agent is heard (#361, owner 12-08:
          // "why will mic mute unmute?").  Until then the mic was deaf while
          // the agent spoke and for a tail after it (#289).  Every mic: the
          // button starts the same always-on mic (owner 2026-11-29).
          let float32 = e.inputBuffer.getChannelData(0);

          // Resample if AudioContext gave a different rate than 16kHz
          if (needsResample) {
            const ratio = actualRate / TARGET_RATE;
            const newLen = Math.round(float32.length / ratio);
            const resampled = new Float32Array(newLen);
            for (let i = 0; i < newLen; i++) {
              resampled[i] = float32[Math.round(i * ratio)];
            }
            float32 = resampled;
          }

          // Convert float32 [-1,1] to int16 PCM
          const pcm16 = new Int16Array(float32.length);
          for (let i = 0; i < float32.length; i++) {
            pcm16[i] = Math.max(-32768, Math.min(32767, Math.round(float32[i] * 32767)));
          }
          // While the socket is down the link holds the frame and sends it
          // once it is back.
          link.send(pcm16.buffer);
        };

        source.connect(processor);
        processor.connect(audioCtx.destination);

        recognitionRef.current = {
          stop: () => {
            // Ask for the last words; the link closes once the server says
            // the flush is done (after its final), then this runs.
            // finish() also ends any reconnect in progress.
            link.finish(() => {
              clearTimeout(autoSendTimer);
              setLiveHeard('');
              if (fullText.trim() && handleSendRef.current) {
                // The last words, as the turn's own text: a bare send would
                // take the text box, where this mic never writes.
                handleSendRef.current({ openMic: true, text: fullText });
                fullText = '';
              }
              setIsRecording(false);
            });
            stopAudio();
          },
          // The page went away: drop the stream without asking for its last
          // words and stop the audio, so nothing is sent from a gone page.
          close: () => {
            clearTimeout(autoSendTimer);
            link.close();
            stopAudio();
          },
          _type: 'whisper-stream',
        };
        setIsRecording(true);
        return true;
      } catch (err) {
        console.warn('Streaming STT failed:', err.message);
        return false;
      }
    };

    const _useWebSpeech = () => {
      const SpeechRecognition =
        window.SpeechRecognition || window.webkitSpeechRecognition;

      if (!SpeechRecognition) {
        // Browser has no SpeechRecognition at all (or WKWebView reports
        // an object that's non-functional) — try the native mic bridge
        // before giving up entirely.
        _useNativeMic();
        return;
      }

      const recognition = new SpeechRecognition();
      recognition.continuous = true;
      recognition.interimResults = true;
      const _hartLang = localStorage.getItem('hart_language') || 'en';
      recognition.lang = _sttLangMap[_hartLang] || _hartLang;

      let committedText = '';
      let autoSendTimer = null;
      // onend fires right after onerror (per spec, every error ends the
      // session) — when onerror hands off to _useNativeMic(), onend must
      // NOT clear micBusyRef, or it would release the guard while the
      // native mic's own async start is still pending, reopening the
      // exact "already recording" race this guard exists to prevent.
      let _handedOffToNativeMic = false;
      // The mic this recognizer hears (opened at the end, below), and whether
      // a stop() or close() came first: then the recognizer never starts.
      let micTrack = null;
      let ended = false;
      const stopMicTrack = () => {
        if (micTrack) micTrack.stop();
        micTrack = null;
      };

      recognition.onresult = (event) => {
        // Iterate from event.resultIndex (NOT 0): with continuous=true,
        // event.results keeps every finalized utterance for the whole
        // session. Starting at 0 re-collects every previous final each
        // time onresult fires, so the second utterance gets sent as
        // "<previous> <new>" concatenated. resultIndex marks where the
        // newly-changed results begin in this event — that's what we
        // want for the current segment only. Matches the correct pattern
        // already in hooks/useSpeechRecognition.js:187.
        //
        // ACCUMULATE (+=), don't reassign: if the user speaks two phrases
        // close together before the auto-send timer below fires, the next
        // onresult event's resultIndex window only contains the newly
        // finalized segment — reassigning committedText here would silently
        // drop everything finalized in a prior firing of this same handler.
        let interim = '';
        let newFinal = '';
        for (let i = event.resultIndex; i < event.results.length; i++) {
          const result = event.results[i];
          if (result.isFinal) newFinal += result[0].transcript;
          else interim += result[0].transcript;
        }
        if (newFinal) {
          const words = micTurnText(newFinal);
          // Chrome's finals carry their own leading space; the words are
          // trimmed, so two finals need one between.
          newFinal = words ? (committedText ? ' ' : '') + words : '';
          interim = '';
        }
        if (newFinal) committedText += newFinal;
        // The live row shows the words waiting to be sent and what is being
        // heard.  The text box is never written: the person may be typing.
        const live = interim.trim();
        setLiveHeard(committedText + (committedText && live ? ' ' : '') + live);

        // Re-arm autosend only when THIS event delivered new final text.
        if (newFinal) {
          clearTimeout(autoSendTimer);
          autoSendTimer = setTimeout(() => {
            if (committedText.trim() && handleSendRef.current) {
              handleSendRef.current({ openMic: true, text: committedText });
              committedText = '';
              setLiveHeard('');
            }
          }, 1000);
        }
      };

      recognition.onerror = (event) => {
        console.error('Speech recognition error', event.error);
        // Permission denied (expected under macOS WKWebView over HTTP) —
        // fall through to the native mic bridge instead of dead-ending.
        if (event.error === 'not-allowed' || event.error === 'service-not-allowed') {
          _handedOffToNativeMic = true;
          setIsRecording(false);
          recognitionRef.current = null;
          _useNativeMic(); // manages micBusyRef itself from here on
        } else {
          // Other error types (aborted, no-speech, network, ...) have no
          // further fallback — release the busy guard so the next click
          // can retry instead of being silently ignored forever.
          setIsRecording(false);
          recognitionRef.current = null;
          micBusyRef.current = false;
        }
      };

      recognition.onend = () => {
        stopMicTrack();
        clearTimeout(autoSendTimer);
        setLiveHeard('');
        if (committedText.trim() && handleSendRef.current) {
          handleSendRef.current({ openMic: true, text: committedText });
          committedText = '';
        }
        setIsRecording(false);
        if (!_handedOffToNativeMic) micBusyRef.current = false;
      };

      // The page going away closes this mic and sends nothing more: the send
      // waiting on its 1 s pause is dropped, and abort() fires onend, which
      // would send the same words (rv_6e20 on aa66cae8 and 1e96c148).  The
      // unmount effect calls close() on whichever mic is open.
      recognition.close = () => {
        ended = true;
        stopMicTrack();
        clearTimeout(autoSendTimer);
        committedText = '';
        recognition.onresult = null;
        recognition.onend = null;
        recognition.onerror = null;
        recognition.abort();
      };
      // A stop before the start below: the recognizer never starts.  After
      // it, the recognizer ends as it always did, and its end stops the track.
      const stopRecognition = recognition.stop.bind(recognition);
      recognition.stop = () => {
        ended = true;
        stopRecognition();
      };

      recognitionRef.current = recognition;
      setIsRecording(true);

      // The recognizer hears a mic opened with the speech mic's constraint,
      // so the browser cancels the system line on it too (start(track),
      // Chromium 135+).  An engine without start(track) drops the track with
      // no error and opens its own capture, as start() does when the mic
      // cannot be opened here: that capture is outside the line (#361 risk 4).
      Promise.resolve()
        .then(() => navigator.mediaDevices.getUserMedia({ audio: MIC_CONSTRAINTS }))
        .then((stream) => {
          if (ended) {
            stream.getTracks().forEach((t) => t.stop());
            return;
          }
          [micTrack] = stream.getAudioTracks();
          recognition.start(micTrack);
        })
        .catch((err) => {
          if (ended) return;
          console.warn('[STT] the browser recognizer opens its own mic:', err && err.message);
          stopMicTrack();
          recognition.start();
        });
    };

    // Tier cascade: WebSocket streaming → Web Speech → native mic bridge
    _useStreamingWhisper().then(ok => { if (!ok) _useWebSpeech(); });
  };
  handleStartRef.current = handleStart;

  const handleStop = () => {
    // A stop is already in flight (native mic transcribing) — ignore
    // further clicks until it resolves, instead of re-entering below.
    if (nativeMicStoppingRef.current) return;

    if (recognitionRef.current) {
      recognitionRef.current.stop();
    }
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
      mediaRecorderRef.current.stop();
    }
    if (nativeMicActiveRef.current && window.pywebview?.api?.native_mic_stop) {
      nativeMicActiveRef.current = false;
      nativeMicStoppingRef.current = true;
      setInputMessage('Transcribing...');
      // Keep isRecording/micBusyRef true until the stop+transcribe
      // round-trip actually finishes — clearing them synchronously here
      // (like the other tiers do) would let a re-click during
      // transcription race a fresh native_mic_start() against this still-
      // in-flight native_mic_stop(), hitting "already recording" again.
      window.pywebview.api.native_mic_stop().then((result) => {
        if (result && !result.startsWith('__ERROR__')) {
          setInputMessage(result);
          setTimeout(() => { if (handleSendRef.current) handleSendRef.current(); }, 500);
        } else {
          setInputMessage('');
          console.warn('[STT] Native mic error:', result);
        }
        nativeMicStoppingRef.current = false;
        setIsRecording(false);
        micBusyRef.current = false;
      }).catch((err) => {
        setInputMessage('');
        console.error('[STT] Native mic stop call failed:', err);
        nativeMicStoppingRef.current = false;
        setIsRecording(false);
        micBusyRef.current = false;
      });
      return;
    }
    setIsRecording(false);
    micBusyRef.current = false;
  };

  // Leaving the page closes its mic. /local and /agents/:name mount separate
  // pages and the new one opens its own mic, so a page that goes away must not
  // keep listening (owner 2026-11-30: "multiple audio played simultaneoiusly").
  // As the shared hook's unmount does: no last words, no reconnect, nothing
  // sent. A browser recogniser is aborted, which drops its pending results.
  useEffect(() => () => {
    const mic = recognitionRef.current;
    recognitionRef.current = null;
    if (mic) {
      try {
        (mic.close || mic.abort || mic.stop).call(mic);
      } catch (e) {
        // the page is going away; nothing left to tell
      }
    }
    if (nativeMicActiveRef.current && window.pywebview?.api?.native_mic_stop) {
      nativeMicActiveRef.current = false;
      window.pywebview.api.native_mic_stop().catch(() => {});
    }
  }, []);

  // ── Clipboard fetch — pulls from backend clipboard monitor ──
  const handleClipboardPaste = async () => {
    try {
      const r = await fetch('/clipboard/latest');
      if (r.ok) {
        const d = await r.json();
        if (d.text && d.text.trim()) {
          setInputMessage(`Explain: ${d.text.trim().slice(0, 500)}`);
          pushNotification({ type: 'info', message: 'Clipboard captured' });
        }
      }
    } catch { /* clipboard not available */ }
  };

  // ── Video mode: stream webcam frames to VisionService at 5 FPS ──
  const frameStreamRef = useRef(null);

  // ── Camera consent: the one gate (owner 2026-11-09) ──
  // This page never listened for the owner's camera answer, so a yes started
  // nothing here and agents found no frame (get_user_camera_inp, 28 calls on
  // 2026-11-07).  Stream at 1 fps while the consent is on file; video mode
  // already streams its own 5 fps, so it holds the stream paused.  Video
  // mode streams only while the consent is on, so the chat bar's camera
  // switch turns it off too.
  const cameraOn = useConsentedCameraStream(effectiveUserId, {paused: mediaMode === 'video'});

  // The chat bar's camera switch: the Privacy page camera card's own consent.
  const handleToggleCamera = () => {
    setCameraConsent(!cameraOn).catch(() => {
      pushNotification({type: 'error', message: 'Could not change the camera consent. Please retry.'});
    });
  };

  useEffect(() => {
    if (mediaMode !== 'video' || !cameraOn) {
      // Cleanup if switching away from video mode
      if (frameStreamRef.current) {
        frameStreamRef.current.stop();
        frameStreamRef.current = null;
      }
      return;
    }

    let cancelled = false;
    // Must match the user_id sent by /chat (effectiveUserId) so VisionService
    // frames land in the same FrameStore bucket the chat pipeline looks up.
    // Previously used decryptedUserId || guest_name, which produced the
    // display name (e.g. Serene.Purple.Monisha) while chat was sending the
    // guest UUID — descriptions were stored under one id and queried under
    // another, so the LLM received no visual context.
    const userId = effectiveUserId || localStorage.getItem('guest_user_id') || 'guest';

    const startStreaming = async () => {
      // This visit's camera, so that every way out below can free it.
      let stream = null;
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          video: { width: 640, height: 480, frameRate: 5 },
        });
        if (cancelled) { stream.getTracks().forEach(t => t.stop()); return; }
        console.log('[VIDEO] getUserMedia OK, tracks=', stream.getVideoTracks().length);

        const video = document.createElement('video');
        video.srcObject = stream;
        video.muted = true;
        await video.play();
        // Video mode may have ended (another mode, another page, another
        // user) while the camera started.  That cleanup had nothing to stop
        // yet, so the camera is freed here; before, its LED stayed on.
        if (cancelled) {
          stream.getTracks().forEach(t => t.stop());
          video.srcObject = null;
          return;
        }

        const canvas = document.createElement('canvas');
        canvas.width = 640;
        canvas.height = 480;
        const ctx = canvas.getContext('2d');

        const stopCommon = () => {
          stream.getTracks().forEach(t => t.stop());
          video.srcObject = null;
        };

        // HTTP fallback transport — only used when the WebSocket path
        // below fails to connect. WKWebView (macOS desktop) hard-blocks
        // ws:// from the http://127.0.0.1 page with a synchronous
        // SecurityError ("The operation is insecure") that no
        // WKPreference/ATS key unlocks, so `new WebSocket(...)` throws
        // before ever reaching onopen there. POSTs to the existing
        // /api/vision/frame endpoint instead, which writes to the same
        // frame store the WebSocket handler uses. Windows (WebView2) and
        // Linux (WebKitGTK) don't have this restriction and never reach
        // this path — they keep streaming over the WebSocket unchanged.
        let fallbackStarted = false;
        let framesSent = 0;
        const startHttpFallback = () => {
          if (fallbackStarted || cancelled) return;
          fallbackStarted = true;
          console.log('[VIDEO] HTTP fallback active, posting to', `/api/vision/frame?user_id=${userId}&channel=camera`);
          let inFlight = false;
          const frameUrl = `/api/vision/frame?user_id=${encodeURIComponent(userId)}&channel=camera`;
          const interval = setInterval(() => {
            if (cancelled || inFlight) return;
            ctx.drawImage(video, 0, 0, 640, 480);
            canvas.toBlob((blob) => {
              if (!blob || cancelled) return;
              inFlight = true;
              fetch(frameUrl, {
                method: 'POST',
                headers: { 'Content-Type': 'image/jpeg' },
                body: blob,
              }).then((res) => {
                if (!res.ok) {
                  console.warn(`[VIDEO] frame POST rejected: ${res.status} ${res.statusText}`);
                } else {
                  framesSent += 1;
                  if (framesSent === 1 || framesSent % 25 === 0) {
                    console.log(`[VIDEO] frame POST ok (#${framesSent}, ${blob.size}B)`);
                  }
                }
              }).catch((err) => {
                console.warn('[VIDEO] frame POST failed:', err.message);
              }).finally(() => { inFlight = false; });
            }, 'image/jpeg', 0.6); // quality 0.6 = ~20-40KB per frame
          }, 200); // 200ms = 5 FPS
          frameStreamRef.current = {
            stop: () => { clearInterval(interval); stopCommon(); },
          };
        };

        // Primary transport: VisionService WebSocket (port 5460) — unchanged
        // behavior for every platform where it already works.
        try {
          const wsPort = 5460;
          const ws = new WebSocket(`ws://127.0.0.1:${wsPort}`);
          let wsInterval = null;
          let opened = false;

          ws.onopen = () => {
            opened = true;
            console.log('[VIDEO] WebSocket connected, streaming via ws');
            // Send user_id first, then video_start
            ws.send(userId);
            ws.send('video_start');
          };
          ws.onerror = () => {
            if (opened) return; // onclose follows and releases the camera
            console.warn('[VIDEO] WebSocket onerror, switching to HTTP fallback');
            if (wsInterval) clearInterval(wsInterval);
            try { ws.close(); } catch {}
            startHttpFallback();
          };
          ws.onclose = (ev) => {
            // A socket that was in use and closed (VisionService stopped,
            // Nunba quitting): release the camera.  Falling back to HTTP
            // here kept the device held with nothing taking the frames.
            if (opened) {
              if (wsInterval) clearInterval(wsInterval);
              if (!cancelled) stopCommon();
              return;
            }
            // Some WebKit builds close without ever firing onerror or
            // onopen (handshake refused silently) — treat an unopened
            // close the same as an error so we still fall back.
            if (!fallbackStarted && !cancelled) {
              console.warn(`[VIDEO] WebSocket closed before use (code=${ev.code}), switching to HTTP fallback`);
              if (wsInterval) clearInterval(wsInterval);
              startHttpFallback();
            }
          };

          // Stream frames at 5 FPS — backend discards what it can't process
          wsInterval = setInterval(() => {
            if (ws.readyState !== WebSocket.OPEN || cancelled) return;
            ctx.drawImage(video, 0, 0, 640, 480);
            canvas.toBlob((blob) => {
              if (blob && ws.readyState === WebSocket.OPEN) {
                blob.arrayBuffer().then(buf => ws.send(buf));
              }
            }, 'image/jpeg', 0.6); // quality 0.6 = ~20-40KB per frame
          }, 200); // 200ms = 5 FPS

          frameStreamRef.current = {
            stop: () => {
              if (wsInterval) clearInterval(wsInterval);
              try { ws.send('video_stop'); } catch {}
              ws.close();
              stopCommon();
            },
          };
        } catch (wsErr) {
          // Synchronous SecurityError — WKWebView (macOS). Fall back to HTTP.
          console.warn('[VIDEO] WebSocket construction threw, falling back to HTTP:', wsErr.message);
          startHttpFallback();
        }
      } catch (err) {
        console.warn('[VIDEO] getUserMedia/streaming setup failed:', err.name, err.message);
        // A camera that opened but would not play is freed, not left on.
        if (stream) stream.getTracks().forEach(t => t.stop());
        // Video mode is over: no camera, native or not, starts for it.
        if (cancelled) return;
        // Native camera fallback — WKWebView (macOS) routes camera access
        // through its OWN TCC identity. If that identity's camera grant
        // was never made (or got reset), getUserMedia rejects silently
        // with NO OS permission prompt at all — no WKWebView preference
        // fixes that. native_camera_start() opens the camera through the
        // Python process's OWN TCC identity instead (same escape hatch
        // native_mic_start already uses for the mic via sounddevice),
        // which triggers a real permission prompt if one's still needed.
        if (window.pywebview?.api?.native_camera_start) {
          console.log('[VIDEO] Falling back to native camera capture');
          window.pywebview.api.native_camera_start(userId).then((result) => {
            if (result === 'ok') {
              console.log('[VIDEO] native camera capture started');
              const stopNative = () => {
                window.pywebview.api.native_camera_stop().catch(() => {});
              };
              // Video mode ended while the native camera started.
              if (cancelled) { stopNative(); return; }
              frameStreamRef.current = { stop: stopNative };
            } else {
              console.warn('[VIDEO] native_camera_start failed:', result);
            }
          }).catch((nativeErr) => {
            console.warn('[VIDEO] native_camera_start call failed:', nativeErr.message);
          });
        }
      }
    };

    startStreaming();
    return () => {
      cancelled = true;
      if (frameStreamRef.current) {
        frameStreamRef.current.stop();
        frameStreamRef.current = null;
      }
    };
  }, [mediaMode, effectiveUserId, cameraOn]);

  // ── Camera capture — snap frame, send as image ──
  const handleCameraCapture = async () => {
    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: true });
      const video = document.createElement('video');
      video.srcObject = stream;
      await video.play();
      const canvas = document.createElement('canvas');
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      canvas.getContext('2d').drawImage(video, 0, 0);
      stream.getTracks().forEach(t => t.stop());
      const dataUrl = canvas.toDataURL('image/jpeg', 0.8);
      setUserImage(dataUrl);
      pushNotification({ type: 'success', message: 'Photo captured' });
    } catch {
      // A camera that opened but gave no photo is freed too.
      if (stream) stream.getTracks().forEach(t => t.stop());
      pushNotification({ type: 'warning', message: 'Camera not available' });
    }
  };

  // ── Memory panel toggle ──
  const [memoryPanelOpen, setMemoryPanelOpen] = useState(false);

  const handleLoadedMetadata = (event) => {
    if (videoRef.current) {
      const el = videoRef.current;
      // The idle clip restarts under a live face (#129): its few seconds are not the reply's
      // length, which the subtitle types over.  (A live face plays on its own layer, never here.)
      if (!sameMediaUrl(el.currentSrc || el.src, idleVideoUrl)) setDuration(el.duration);
      handlePlay();
    }
  };
  const handleLoadedMetadataaudio = (event) => {
    const duration = event.target.duration;
    setDuration(duration);
  };
  // PDF / image attach.  The two flows (native dialog where the shell has one,
  // the browser file input otherwise) live in utils/attachmentUpload.js, which
  // is tested without mounting this component; this hands them our setters.
  const handlePdfSelect = (event) => selectPdf(event, {
    userId: decryptedUserId,
    setPdfFile,
    setpdfFileUrl,
    setPdfurl,
    notify: pushNotification,
  });

  const handleRemovePdf = () => {
    setPdfFile(null);
    setpdfFileUrl(null);
  };

  const handleImageSelect = (event) => selectImage(event, {
    userId: decryptedUserId,
    setUserImage,
    setIsImageUploading,
    notify: pushNotification,
  });

  const handleRemoveImage = () => {
    setUserImage(null);
    setSelectedFile(null);
    setFileUrl(null);
  };

  const LogOutUser = () => {
    // Phase 4d — canonical logout writer.  clearAuth handles 12 auth
    // keys including the 7 the inline block used to remove.  Extra
    // removeItem('guest_name') below preserves Demopage's prior
    // semantic of forcing HART re-onboarding on logout from this
    // surface (navbar.js / navbarlite.js do NOT clear guest_name,
    // intentionally — those logouts preserve HART node identity).
    clearAuth();
    localStorage.removeItem('guest_name');
    setIsGuestMode(false);
    setGuestNameConflict(null);
    navigate('/');
  };

  const handleFocus = () => {
    if (!token && !isGuestMode) {
      setShowTooltip(true);
    }
  };

  const handleBlur = () => {
    setShowTooltip(false);
  };

  // ── Retry: message status updater ──
  const updateMessageStatus = (messageId, updates) => {
    setMessages(prev => prev.map(msg =>
      msg.messageId === messageId ? { ...msg, ...updates } : msg
    ));
  };

  // ── A reply that comes by push, not in the HTTP response ──
  // The cloud (and a local `no_content`) only accepts the message; its reply
  // is pushed to handleDataReceived, which ends the turn.  Until then the turn
  // stays open (spinner).  If no reply has landed after PUSHED_REPLY_WAIT_MS,
  // the message says so.  sentAt is this send's lastMessageSentAtRef value:
  // a newer send owns the spinner, so only the latest send's wait closes it.
  const awaitPushedReply = (msgId, sentAt) => {
    setTimeout(() => {
      const msgs = messagesRef.current;
      const idx = msgs.findIndex((m) => m.messageId === msgId);
      if (idx !== -1 && !turnHasReply(msgs, idx)) {
        updateMessageStatus(msgId, { status: 'failed', error: PUSHED_REPLY_MISSING_REASON });
      }
      if (lastMessageSentAtRef.current === sentAt) {
        setLoading(false);
        setIsRequestInFlight(false);
      }
    }, PUSHED_REPLY_WAIT_MS);
  };

  const handleSend = async (how) => {
    // True for a turn the mic heard (handleStart: every mic is the always-on
    // mic): it goes marked open_mic and HARTOS decides whether the agent answers.
    // A click or key passes an event, which is never an open-mic turn.
    const openMic = how?.openMic === true;
    // An open-mic turn carries its own words (how.text) and never writes
    // into or clears the input box, so what the person is typing stays.
    const turnText = openMic && typeof how.text === 'string' ? how.text : inputMessage;
    // Prime TTS audio element on user gesture — required by WebView2 autoplay policy.
    // Without this, audio.play() from async SSE callbacks is silently blocked.
    // Fire-and-forget: a stray `await` here blocks the rest of handleSend
    // long enough for the user to click send again (UI hasn't updated yet),
    // which produces a double-dispatch at the same millisecond.  The priming
    // only needs to happen inside the user gesture stack — the promise
    // resolving later is irrelevant.
    try {
      // Same element as everything else now (services/ttsAudioElement.js), so
      // this gesture-priming also covers client-side TTS. It did not before:
      // useTTS played through a private `new Audio()` that no user gesture had
      // ever touched, which is the second thing the split cost us.
      const ttsEl = getTtsAudioElement();
      if (ttsEl && ttsEl.paused && !ttsEl._primed) {
        ttsEl.volume = 0;
        ttsEl.src = 'data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=';
        ttsEl.play().then(() => {
          ttsEl.volume = 1;
          ttsEl._primed = true;
          console.log('[TTS] Audio element primed on user gesture');
        }).catch(() => {
          // Restore the volume on the FAILURE path too. Priming mutes the
          // element to hide the silent probe clip and only unmuted it in
          // .then(), so a rejected play() left volume at 0 permanently — and
          // _primed false, so the next send muted it again. Harmless while
          // this element only carried SSE audio; now that useTTS plays server
          // TTS through it as well, a blocked prime would silence BOTH voices
          // instead of one. Routing the second path here is what made this
          // worth closing.
          ttsEl.volume = 1;
        });
      }
    } catch {}

    // Barge-in: a typed or addressed send stops the live face, the page's
    // voice and the pushed clip now.  An open-mic final stops them only when
    // HARTOS takes it up (takeHeardTurnRef), not before it is judged.
    if (!openMic) cutEarlierSpeechRef.current();

    const origin = window.location.origin.toLowerCase();
    const pathname = window.location.pathname.toLowerCase();

    logger.log(origin, pathname, 'origin and pathname');

    setCurrentThinkingId(null);
    setThinkingStartTime(null);

    if (!turnText.trim() && !fileUrl && !userImage) return;
    // Queue message when:
    //   - The local engine reports not-ready (engineReady=false) AND we're
    //     still within the boot-grace window after mount; OR
    //   - the agent list is still loading (agentsLoading, below).
    //
    // Not because an earlier message's answer is still coming (`loading`) in
    // an agent's conversation: a message sent while that agent is busy goes
    // to the server at once, and HARTOS reads it in the running turn's next
    // model call (hartos.helper.joins_kept_words; owner 2026-12-01: "add it
    // part of its next request to LLM while still processing previous
    // message").  The page held it for up to 10 s after the earlier send, so
    // it reached HARTOS late.
    //
    // Only an agent's conversation has a running turn to join: HARTOS admits
    // turns one at a time only when they carry an agent id
    // (hart_intelligence_entry._admit_chat_turn).  A send to the default
    // assistant carries none (promptIdForBackend: 0, an orphan ghost's too),
    // so it keeps a short hold, up to DEFAULT_ASSISTANT_SEND_HOLD_MS (2.5 s)
    // after the earlier send while that answer is coming; without it two
    // turns would run side by side (review rv_4c0b F2).  Only after a real send (lastMessageSentAtRef > 0): the
    // page's first `loading` covers onboarding and auth, not a chat in flight,
    // and must not trap the first click.
    //
    // engineReady is realtime-reconciled (hooks/useLocalEngineReady.js), NOT
    // sticky-true: on a box whose llama.cpp needs a GPU-binary upgrade,
    // /api/llm/status reports available:false indefinitely even though chat
    // works.  Gating sends on it UNBOUNDED queued every message forever (the
    // stuck-queue flush above only armed while `loading`).  So the engine gate
    // only holds for ENGINE_BOOT_GRACE_MS — long enough to auto-flush a real
    // cold boot, after which we trust the backend's own readiness handling.
    //
    // agentsLoading: until the agent list names the agent, currentAgent is
    // the route's placeholder (Agent.js's cloud "Hevolve"), so a send would
    // route as that agent.  Measured 2026-10-02: the first message after a
    // restart went to the cloud and no reply came back.  The queue drains
    // once the agent is chosen.
    const withinEngineBootGrace =
      Date.now() - chatMountAtRef.current < ENGINE_BOOT_GRACE_MS;
    // The agent id a send to `agent` carries to HARTOS: 0 for the default
    // assistant and for an orphan ghost, whose prompt is gone (the send
    // below routes it as the default local agent).
    const promptIdForBackend = (agent) =>
      (agent?.type === 'orphan' || agent?._isOrphan) ? 0 : (agent?.prompt_id ?? 0);
    const noTurnToJoin = !promptIdForBackend(currentAgent);
    if (
      (noTurnToJoin && loading && lastMessageSentAtRef.current > 0 &&
        Date.now() - lastMessageSentAtRef.current < DEFAULT_ASSISTANT_SEND_HOLD_MS) ||
      (!engineReady && withinEngineBootGrace) ||
      agentsLoading
    ) {
      setMessageQueue((prev) => [...prev, { text: turnText.trim(), id: Date.now(), openMic }]);
      if (!openMic) setInputMessage('');
      return;
    }

    // The agent this turn goes to.  setCurrentAgent below shows only on the
    // next render, so the rest of this send reads turnAgent, not currentAgent.
    let turnAgent = currentAgent;
    // Parse @agent mention and route to that agent
    const agentMentionMatch = turnText.match(/@(\S+)/);
    if (agentMentionMatch) {
      const mentionedName = agentMentionMatch[1];
      const targetAgent = allAgents.find(a =>
        a.name === mentionedName || String(a.prompt_id) === mentionedName
      );
      if (targetAgent && targetAgent.prompt_id !== currentAgent?.prompt_id) {
        setCurrentAgent(targetAgent);
        localStorage.setItem('active_agent_id', String(targetAgent.prompt_id));
        turnAgent = targetAgent;
      } else if (!targetAgent) {
        setMessages((prev) => [...prev, {
          type: 'system',
          content: `Agent "@${mentionedName}" not found. Use /h to see available agents.`,
        }]);
      }
    }
    setShowAgentMentionList(false);

    // This send is a new turn.  startTurn (utils/chatRetry) mints its id,
    // which is the user bubble's message id and the request_id the POST
    // carries (NunbaChatProvider sends the same id), and writes requestIdRef
    // before anything else runs, so an envelope that lands before the next
    // render is judged against this turn.  One page used to mint one uuid
    // and keep it for every later turn, so the stale-turn rule
    // (isOtherTurnEnvelope) never separated two turns of the same page and
    // the thinking container keyed on `_after_user_N` to tell them apart;
    // measured 2026-10-11, two voice turns 29 s apart reached HARTOS under
    // one id.
    // An open-mic final is minted as a turn of this page but does NOT take
    // the current turn here: room speech the agent judges not meant for it
    // would otherwise make the turn the person is in "another turn", and
    // its remaining clips were skipped (live 2026-11-27/28: 276 of 515
    // clips; review of cbaa6e68).  It takes the turn when HARTOS treats it
    // as one: its first trace, its clip, or a reply that is addressed.
    const msgId = openMic ? mintHeardTurn() : startTurn(requestIdRef);
    if (!openMic) setRequestId(msgId);
    const userMessage = {
      type: 'user',
      content: turnText,
      pdf: pdffileUrl || null,
      image: userImage || null,
      messageId: msgId,
      status: 'sending',
    };

    setMessages((prevMessages) => [...prevMessages, userMessage]);
    setLoading(true);
    const sentAt = Date.now();
    lastMessageSentAtRef.current = sentAt;
    // Force-clear the textarea DOM value immediately.  React's controlled
    // rerender is enough in theory, but WKWebView occasionally ignores the
    // rerender when another source (STT) writes to the same
    // value in the same tick.  Direct DOM clear is belt-and-suspenders.
    // Not for an open-mic turn: the box holds what the person is typing.
    if (!openMic && textareaRef.current) {
      textareaRef.current.value = '';
    }
    setShouldScroll(true);
    setWaitingText(null);
    logger.log('agentdata', agentData);
    logger.log('turnAgent', turnAgent);

    // Clear form data
    setUploadedPdf(null);
    setUserImage(null);
    if (!openMic) setInputMessage('');
    setFileUrl(null);
    setPdfFile(null);
    setpdfFileUrl(null);

    if (textareaRef.current) {
      textareaRef.current.style.height = '70px';
      textareaRef.current.style.overflowY = 'hidden';
    }

    try {
      if (!token && !isGuestMode) {
        console.error('Authorization token is missing.');
        updateMessageStatus(msgId, { status: 'failed', error: 'Not sent: log in first' });
        setLoading(false);
        setIsModalOpen(true);
        return;
      }

      // Every turn goes to this node's /chat, which runs it here or forwards
      // a cloud-only agent's turn to the cloud (chatbot_routes
      // _resolve_agent).  The page used to post cloud-flagged agents' turns
      // to azurekong itself and never showed the reply (2026-10-03).
      logger.log('Routing to LOCAL backend via chatApi');
        let localSuccess = false;
        let retryCount = 0;
        let lastLocalReason = '';

        // #125 — terminal retry cap.  Previously this loop had no
        // upper bound and would burn forever on a backend that was
        // permanently down (e.g. offline + local_only).  After
        // MAX_RETRIES attempts mark the message failed with the last
        // known reason so the user can manually retry via the
        // handleRetryMessage button.
        while (!localSuccess && retryCount <= MAX_RETRIES) {
          // Update status for retries
          if (retryCount > 0) {
            setIsRequestInFlight(false); // no active request during backoff
            const totalSec = Math.max(1, Math.round(getBackoff(retryCount - 1) / 1000));
            let aborted = false;
            for (let sec = totalSec; sec > 0; sec--) {
              updateMessageStatus(msgId, {
                status: 'retrying',
                error: retryingText(lastLocalReason, sec),
                retryCount,
              });
              await new Promise((r) => setTimeout(r, 1000));
              // Check if message was deleted by user during backoff
              const stillExists = messagesRef.current.find(m => m.messageId === msgId);
              if (!stillExists) { aborted = true; break; }
            }
            if (aborted) { setLoading(false); return; }
          }

          try {
            setIsRequestInFlight(true);
            updateMessageStatus(msgId, { status: 'sending', error: null });
            // Orphan agents are display-only ghosts (Demopage.js:806-824)
            // synthesised when localStorage has chat history for an
            // agent the backend no longer knows about.  We render their
            // history but new messages must route through the default
            // local agent — the chat backend rejects `agent_type='orphan'`
            // with 400 ("Unknown agent type: orphan", chatbot_routes.py:2822).
            const _isOrphan = turnAgent?.type === 'orphan' || turnAgent?._isOrphan;
            const _agentTypeForBackend = _isOrphan ? 'local' : (turnAgent?.type || 'local');
            const _agentIdForBackend = _isOrphan
              ? 'local_assistant'
              : (turnAgent?.id || turnAgent?.prompt_id || 'local_assistant');
            // Orphan ghosts also drop their stale prompt_id so the
            // backend's "is this a real custom agent?" check
            // (chatbot_routes.py:2427-2439) doesn't try to read a
            // non-existent prompt file at PROMPTS_DIR/{prompt_id}.json.
            const _promptIdForBackend = promptIdForBackend(turnAgent);
            const localResult = await chatApi.chat({
              text: turnText,
              user_id: effectiveUserId,
              request_id: msgId,
              agent_id: _agentIdForBackend,
              agent_type: _agentTypeForBackend,
              conversation_id: conversationId,
              media_mode: mediaMode || 'audio',
              prompt_id: _promptIdForBackend,
              // A video turn names the avatar this agent speaks as, for its face (and its
              // voice) in the live reply (HARTOS core/teacher_avatar): the key Android
              // already sends.  A creation turn names it in any mode, as a client names
              // an agent's goal tags, so the turn that saves the agent keeps its face
              // (HARTOS _stamp_agent_face).  Other audio turns stay as they were.
              ...((mediaMode === 'video' || turnAgent?.create_agent) && turnAgent?.teacher_avatar_id
                ? { teacher_avatar_id: turnAgent.teacher_avatar_id } : {}),
              // The creator's public/private choice, on creation turns only (HARTOS keeps
              // it on the agent's record and sends it with the agent to central).  Public only
              // when the create form chose it: a central or local list row still in Creation
              // Mode carries is_public True by DEFAULT, and sent, central served that agent to
              // every account (review rv_22c3 F1 of 22c32b191).  A row's False is private either
              // way and still goes.
              ...(turnAgent?.create_agent && typeof turnAgent?.is_public === 'boolean'
                && (turnAgent._publicChosen || turnAgent.is_public === false)
                ? { is_public: turnAgent.is_public } : {}),
              create_agent: turnAgent?.create_agent || false,
              autonomous_creation: turnAgent?.autonomous_creation || false,
              image_url: userImage || null,
              file_url: fileUrl || null,
              // The language saved on this browser, or none: HARTOS then uses the
              // language chosen in this agent, else the device's (#348).
              preferred_lang: localStorage.getItem('hart_language') || undefined,
              // Local | Hybrid | Hive from the toggle: a Hive turn runs here
              // first and escalates (HARTOS speculative_dispatcher).
              intelligence_preference: intelligencePreference,
              // Heard by the mic the page opened, nobody clicked: a turn like a
              // typed one.  HARTOS reads the mark only so it never answers an
              // open-mic final "send the same message again".
              ...(openMic ? { open_mic: true } : {}),
            });
            // isRequestInFlight is cleared below, once the reply (or the
            // reason there is none) is on screen.
            const resultData = localResult || {};
            logger.log('Local backend response:', resultData);

            // Mark message as sent
            updateMessageStatus(msgId, { status: 'sent', error: null, retryCount: undefined });
            localSuccess = true;

            // Track autonomous creation flag from backend
            if (resultData.autonomous_creation) {
              setCurrentAgent((prev) => ({
                ...prev,
                autonomous_creation: true,
                original_task: turnText,
              }));
            }
            // Handle creation_suggested from reuse agent (Step 17/19)
            if (resultData.creation_suggested) {
              setMessages((prev) => [...prev, {
                type: 'system',
                content: 'The agent suggests creating a specialized agent for this task. Say "create an agent" to start, or "create it automatically" for autonomous creation.',
              }]);
            }
            // Handle LLM setup card — no local LLM configured
            if (resultData.llm_setup_card) {
              setMessages((prev) => [...prev, {
                type: 'llm_setup_card',
                content: resultData.text || resultData.response || 'A local LLM is needed for chat.',
                setupCard: resultData.llm_setup_card,
              }]);
            }
            // Handle agentic plan from Agentic_Router tool (Plan Mode)
            if (resultData.agentic_plan && resultData.agent_status === 'Plan Mode') {
              const plan = resultData.agentic_plan;
              setMessages((prev) => [...prev, {
                type: 'plan_card',
                content: resultData.text || resultData.response || 'Here is my proposed plan:',
                plan: plan,
                prompt_id: resultData.prompt_id,
              }]);
            }
            // Track Agent_status for creation/reuse mode animation
            if (resultData.agent_status) {
              setCurrentAgent((prev) => {
                // prompt_id is SERVER-OWNED: the create/reuse flow mints it
                // and returns it on every response. Echo it on follow-ups
                // (only when the session had none — an explicitly selected
                // agent is never hijacked). See utils/promptId.js.
                const sid = rememberServerPromptId(
                  prev?.prompt_id, resultData.prompt_id);
                return sid
                  ? { ...prev, agent_status: resultData.agent_status, prompt_id: sid }
                  : { ...prev, agent_status: resultData.agent_status };
              });
              if (resultData.agent_status === 'completed' && turnAgent?.create_agent) {
                const agentName = resultData.agent_display_name || resultData.agent_name || turnAgent?.name || 'Created Agent';
                setCurrentAgent((prev) => ({
                  ...prev,
                  create_agent: false,
                  autonomous_creation: false,
                  agent_status: null,
                  available: true,
                  name: agentName,
                }));
                setAllAgents((prev) => {
                  const pid = resultData.prompt_id || turnAgent?.prompt_id;
                  const exists = prev.some((a) => a.prompt_id === pid);
                  if (!exists) return [...prev, { ...turnAgent, prompt_id: pid, create_agent: false, autonomous_creation: false, agent_status: null, available: true, name: agentName }];
                  return prev;
                });
                setMessages((prev) => [...prev,
                  { type: 'system', content: `Agent "${agentName}" created successfully! You can now chat with your new agent.` },
                  { type: 'system', content: `Your agent "${agentName}" has been shared to the social feed! View it in Thought Experiments.` },
                ]);
                // The agent exists now: a cached agent list lacks it, and the page it is opened
                // in below reads that list (#230: a just-built agent missing from All Agents).
                chatApi.forgetPrompts();
                if (decryptedUserId && !isGuestMode) {
                  const pid = resultData.prompt_id || turnAgent?.prompt_id;
                  chatApi.syncAgents([{
                    prompt_id: pid,
                    name: agentName,
                    updated_at: new Date().toISOString(),
                  }]).catch(() => {});
                }
                // Navigate to the newly created agent's page
                navigate(agentPath({ name: agentName, prompt_id: resultData.prompt_id || turnAgent?.prompt_id }));
              }
            }
            // Track prompt_id from auto-generated creation flow — through
            // the ONE server-owned rule (review finding: this raw check
            // read the stale closure and accepted '0'/'null' strings the
            // rule exists to reject, double-writing next to the canonical
            // adoption above).
            setCurrentAgent((prev) => {
              const sid = rememberServerPromptId(
                prev?.prompt_id, resultData.prompt_id);
              return sid ? { ...prev, prompt_id: sid } : prev;
            });
            // Trigger autonomous auto-continuation loop if applicable
            if (resultData.autonomous_creation && resultData.agent_status && resultData.agent_status !== 'completed') {
              setAutoContinueFlag((prev) => prev + 1);
            }

            // Agent-driven secret request: the LangChain agent/tool signals
            // that an API key is needed — open SecureInputModal instead of
            // displaying the raw error message
            if (resultData.secret_request) {
              setSecretRequest(resultData.secret_request);
            }

            // #171 — thinking traces stream live via SSE 'chat.response'
            // (EventBus.emit fan-out in HARTOS commit 29ac1b9).  The
            // resultData.thinking_steps batched fallback was removed —
            // it was the source of the "all at once" UI burst because
            // forEach-dispatched the entire list once HTTP returned,
            // long after the same traces had already streamed via SSE.
            // Backward-compat: a legacy HARTOS that still attaches the
            // batch is handled by the forEach below — dedup by msg_id
            // at handleDataReceived makes the duplicate delivery a no-op.
            if (resultData.thinking_steps?.length > 0) {
              logger.log(`Legacy thinking_steps batch (${resultData.thinking_steps.length}) — dedup will absorb duplicates`);
              resultData.thinking_steps.forEach((trace) => {
                handleDataReceived(trace);
              });
            }

            // Notify user about model state changes (toast, not chat)
            if (resultData.source === 'local_llama' && !announcedCapsRef.current.has('_fallback_notified')) {
              announcedCapsRef.current.add('_fallback_notified');
              pushNotification({ type: 'info', message: 'Using direct mode while tools load' });
            }
            if (resultData.loading) {
              pushNotification({ type: 'info', message: "Warming up the local model — I'll send this automatically when it's ready." });
              // #161 — boot-window re-send on SPACED backoff. The backend
              // bounced this with loading:true (model still warming, ~2min).
              // The old code re-enqueued 3× IMMEDIATELY, so all 3 attempts
              // burned in seconds of fast round-trips and the message was
              // dropped before the model was ready ("why the hell?", live
              // 2026-06-17). loadingRetryDelayMs (single source, unit-tested)
              // returns spaced delays that span the warm window, or null when
              // exhausted (bounded — no infinite loop). The original text is
              // captured here (closure-safe) and re-queued after the delay so
              // the EXISTING queue drain sends it once ready. Timers are
              // tracked so the else-branch / unmount can cancel a stale retry.
              const _timer = scheduleLoadingRetry(
                loadingRetryRef.current,
                turnText,
                (text) => setMessageQueue((prev) => [...prev, { text, id: Date.now(), openMic }]),
              );
              if (_timer !== null) {
                loadingRetryRef.current += 1;
                loadingRetryTimersRef.current.push(_timer);
              }
            } else {
              // Non-loading response → the model answered; cancel any pending
              // boot-window retries for this turn and reset the counter so a
              // stale timer can't resurface this message after it resolved.
              loadingRetryTimersRef.current.forEach(clearTimeout);
              loadingRetryTimersRef.current = [];
              loadingRetryRef.current = 0;
            }

            // LiquidActionBar: if the Navigate_App tool fired, the backend
            // attached a ui_actions array. Republish via the window event
            // bus so the floating bar reshuffles to surface the resolved
            // destination first. Swallow errors so a malformed payload
            // never breaks the chat flow.
            if (Array.isArray(resultData.ui_actions) && resultData.ui_actions.length > 0) {
              try {
                window.dispatchEvent(
                  new CustomEvent('nunba:ui_actions', { detail: resultData.ui_actions }),
                );
              } catch (e) {
                logger.warn('liquid_action_bar publish failed', e);
              }
            }

            // Local backend returns 'text' field, not 'response'
            // Skip assistant message when a card already consumed the text
            const responseText = resultData.text || resultData.response;
            // Shown whether or not the words get a row of their own below.
            setUploadedImage((shown) => pictureOf(resultData) || shown);
            const cardConsumedText = !!(resultData.llm_setup_card || (resultData.agentic_plan && resultData.agent_status === 'Plan Mode'));
            // no_content: the reply is pushed to this window later, as on the
            // cloud path, so the turn stays open for it (awaitPushedReply).
            const replyPushed = resultData.status === 'no_content';
            // An open-mic final is a turn of the person's session, like a typed
            // message (owner 2026-11-30 / 12-01: no "is this for me?" judge).
            // Its reply is HARTOS taking it up, so it takes the current turn:
            // except a final heard while the person's own turn runs, answered
            // at once with an acknowledgement (kept: the agent answers it when
            // that turn is done) or a held reply (held).  Neither is
            // the final being taken up, so the running answer stays current
            // and keeps its voice, traces and clip (rv_36c0 F2 on 524b01f7).
            if (openMic && !resultData.kept && !resultData.held) takeHeardTurnRef.current(msgId);
            if (!cardConsumedText && !replyPushed && responseText) {
              const assistantMessage = {
                type: 'assistant',
                content: responseText,
                source: resultData.source || 'langchain_local',
                // Privacy-first: surface where the bytes were served
                // from so ChatMessageList can render the tier badge
                // (on-device / LAN / cloud).  Server defaults at
                // routes/chatbot_routes.py:2693.
                servedBy: resultData.served_by,
                nodeTier: resultData.node_tier,
                // The persona HARTOS named for this person in the agent
                // (design_1125 B): the chat header shows the newest.
                persona: resultData.persona,
                // The agent this turn was sent to (an @mention's agent too):
                // the header counts only the open agent's own replies.
                promptId: turnAgent?.prompt_id,
                // The turn this reply ends (handleSend's msgId is the turn's
                // id): a send of the turn already showing these words is
                // this reply (constants/chatBubble.repeatsShownMessage).
                requestId: msgId,
                timestamp: new Date(),
                // Draft-first: tag with speculationId so the expert
                // response arriving via WAMP can replace this bubble
                // instead of appending a second one.
                ...(resultData.speculation_id && resultData.expert_pending && {
                  speculationId: resultData.speculation_id,
                  isDraft: true,
                }),
              };
              // #206 speak-guard (used below): the page says this answer itself, so no clip
              // of it comes and its line types by its clock (#194, typeWithVoice).
              const saysItself = shouldSpeakLocalReply({
                ttsEnabled,
                ttsAvailable: tts.isAvailable,
                responseText,
                isDraft: isDraftReply(resultData),
                hasServerAudio: hasServerAudioPayload(resultData),
                // 2026-05-20 — when SSE is connected, server-side TTS
                // delivers audio via chat.pupit; client-side is a
                // disconnected-fallback only.  Prevents the double
                // playback seen at frozen_debug.log 19:30:00 + 19:30:12.
                realtimeConnected: realtimeService.connected,
              });
              setMessages((prev) => {
                const updated = [...prev];
                // #171 — completion signal is the arrival of the final
                // response text, NOT the presence of a thinking_steps
                // batch (which is gone now that traces stream live via
                // SSE).  Any open thinking_container is marked complete
                // when responseText lands — the assistant turn is
                // semantically over at that point regardless of how
                // traces were delivered.
                if (responseText) {
                  for (let i = updated.length - 1; i >= 0; i--) {
                    if (updated[i].type === 'thinking_container' && !updated[i].isCompleted) {
                      updated[i] = {
                        ...updated[i],
                        isCompleted: true,
                        completedAt: new Date(),
                        thinkingSteps: updated[i].thinkingSteps.map((step) => ({
                          ...step,
                          isCompleted: true,
                        })),
                      };
                      break;
                    }
                  }
                }
                // HARTOS makes a turn's newest send its reply, so these words
                // are usually on screen already, pushed during the turn (live
                // 2026-11-26: every reply of agents 348, 344 and 353 showed
                // twice).  Shown once; the thought process above still closes.
                if (repeatsShownMessage(assistantMessage, updated)) return updated;
                const added = [...updated, assistantMessage];
                // #194: HARTOS says this answer itself unless the turn was text (_chat_reply
                // turn_voice), under this turn's id, so it types with its clips as a voiced send
                // does (handleDataReceived), with that branch's clock until the first clip.  Live
                // on #38 (9 Dec 17:41) it was drawn whole 6 s before its voice.  Speaker off:
                // its clips are not played (shouldPlayPushedClip), so it is drawn whole (rv_194c N1).
                if ((mediaMode || 'audio') !== 'text' && ttsEnabledRef.current) {
                  // No live link now: no clip can come (the disconnect tell fires only on a drop).
                  typeWithVoice(msgId, responseText, saysItself || !realtimeService.connected);
                  setDuration(Math.max(2, responseText.split(/\s+/).length / 2.5));
                  setAnimatingMessageIndex(added.length - 1);
                }
                return added;
              });
              setShouldScroll(true);

              // #206 — speak the response.  Previously only the SSE
              // no_content branch (line ~1956) invoked tts.speak; the
              // local/on-device direct-reply path silently skipped TTS
              // even when the badge said "On-device".  Lost in merge
              // e1717d12 (2026-05-12 macos-fix into main) which adopted
              // main's version of this block — main never had
              // Monisha's 558cb56b speak line from 2026-03-25.
              //
              // Draft-first guard: when expert_pending=true, the local
              // bubble is a draft that will be REPLACED by the expert
              // reply arriving via WAMP/SSE.  The SSE branch at line
              // 1956 will speak the expert reply — speaking the draft
              // here too would cause double playback.  Only speak when
              // this is the final answer.
              //
              // Server-audio guard: symmetric to the SSE branch's
              // `hasText && !hasAudio` at line 1939.  Local backend
              // today never returns synthesized audio bytes (text
              // only — that's why this branch needed client TTS in
              // the first place), but if it ever does, defer to the
              // server's audio instead of speaking the same text again.
              // #206 — canonical speak-guard.  Helper lives in
              // utils/ttsGuards.js so the contract is unit-testable
              // without a React harness + reusable from other chat
              // surfaces.  Pure boolean composition: enabled +
              // available + non-empty text + not-a-draft + no
              // server-side audio.
              if (saysItself) {
                tts.speak(responseText).catch((err) => {
                  logger.warn('[TTS] local-reply speak failed:', err?.message || err);
                });
              }
            } else if (!cardConsumedText && !replyPushed && !resultData.kept) {
              // A 200 with no text and no card: say so on the message
              // rather than end the turn with nothing on screen.  A kept ack
              // has no text by design: its answer comes when the running
              // turn is done, so it is not a failure.
              updateMessageStatus(msgId, { status: 'failed', error: EMPTY_REPLY_REASON });
            }
            // Auto-save after each response (survives force-quit)
            // Only while this turn's agent is the one open: the chat on screen is the open agent's,
            // and a turn runs as long as its answer takes (26 s on #38), so a switch meanwhile left
            // another agent's chat saved under this turn's agent (#205 review).
            const _saveId = turnAgent?.prompt_id || turnAgent?.id;
            if (_saveId) {
              setTimeout(() => {
                const open = currentAgentRef.current;
                if (String(open?.prompt_id || open?.id) !== String(_saveId)) return;
                saveMessagesToStorage(messagesRef.current, _saveId, turnAgent?.name);
              }, 100);
            }
            setLoading(false);
            if (replyPushed) {
              awaitPushedReply(msgId, sentAt);
            } else {
              setIsRequestInFlight(false);
            }
            setUserImage(null);
            setPdfFile(null);
            return;
          } catch (localError) {
            setIsRequestInFlight(false);
            console.warn('Local backend failed:', localError.message);
            const { reason, retryable } = classifyError(localError);
            lastLocalReason = reason;

            // Non-retryable error (e.g. 401) — mark failed, stop
            if (!retryable) {
              updateMessageStatus(msgId, { status: 'failed', error: reason });
              setLoading(false);
              return;
            }

            retryCount++;
            // Loop continues...
          }
        }

      if (localSuccess) return; // already handled above

      // #125 — exhausted retries.  Mark the message failed with the last
      // known reason so the user can see why it's stuck + retry via the
      // handleRetryMessage button.
      updateMessageStatus(msgId, {
        status: 'failed',
        error: gaveUpText(lastLocalReason, MAX_RETRIES),
      });
      setLoading(false);
      setIsRequestInFlight(false);
      return;
    } catch (err) {
      console.error('Unexpected error during request:', err);
      setIsRequestInFlight(false);
      const { reason } = classifyError(err);
      updateMessageStatus(msgId, { status: 'failed', error: reason });
      setLoading(false);
    }

    setPdfFile(null);
  };

  // Keep ref in sync for queue processor
  handleSendRef.current = handleSend;

  // Whether the agent's voice is playing on this page.  The idle face's sound
  // is applied again whenever it changes (the effect below).
  const agentVoiceOn = tts.isSpeaking || isPlayingResponse;

  // The idle face is silent.  Owner 12-04: "the idle videos sound cplayback shd be muted while the
  // actual streaming playback shd be non muted and normal", then "right now i hear the breathing
  // silent audio" (HARTOS makes the idle clip over quiet breathing and sighs, owner 12-02; this
  // unmuted it at each loop start).  It is muted at each loop start and whenever the voice or the
  // speaker change, so no browser's autoplay rule ever pauses it.  A live reply on the element is
  // the live player's, unmuted (utils/liveAvatar).
  const applyIdleSound = () => {
    const v = videoRef.current;
    if (!v || !isIdleVideo(videoUrl)) return;
    v.muted = true;
  };
  useEffect(() => {
    applyIdleSound(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [videoUrl, idleVideoUrl, ttsEnabled, agentVoiceOn]);

  // ── Manual retry for failed messages ──
  const handleRetryMessage = useCallback((messageId) => {
    const failedMsg = messagesRef.current.find(m => m.messageId === messageId);
    if (!failedMsg || failedMsg.status !== 'failed') return;
    // Remove the failed message — handleSend will re-add it with a fresh msgId
    setMessages(prev => prev.filter(m => m.messageId !== messageId));
    setInputMessage(failedMsg.content);
    setTimeout(() => { if (handleSendRef.current) handleSendRef.current(); }, 50);
  }, []);

  // ── Delete a stuck/retrying message ──
  const handleDeleteMessage = useCallback((messageId) => {
    setMessages(prev => prev.filter(m => m.messageId !== messageId));
  }, []);

  // Handle user clicking "Execute Plan" on a plan card (agentic routing)
  const handleExecutePlan = useCallback(async (plan, promptId) => {
    try {
      setIsRequestInFlight(true);
      const effectiveUserId = decryptedUserId || guestUserId;
      // Executing the plan is a turn of this page, started as handleSend
      // starts one, so its reply's voice plays here.
      const planTurn = startTurn(requestIdRef);
      setRequestId(planTurn);
      const result = await chatApi.chat({
        text: plan.task_description,
        user_id: effectiveUserId,
        request_id: planTurn,
        prompt_id: promptId,
        agentic_execute: true,
        agentic_plan: plan,
      });
      setIsRequestInFlight(false);
      const resultData = result?.data || result || {};
      const responseText = resultData.text || resultData.response;
      setUploadedImage((shown) => pictureOf(resultData) || shown);
      if (responseText) {
        // A plan run of a matched agent is a REUSE turn: its newest send is
        // often this reply (repeatsShownMessage, as in handleSend).
        const planMessage = {
          type: 'assistant',
          content: responseText,
          source: resultData.source || null,
          servedBy: resultData.served_by,
          nodeTier: resultData.node_tier,
          persona: resultData.persona,
          promptId,
          requestId: planTurn,
        };
        setMessages((prev) => (repeatsShownMessage(planMessage, prev) ? prev : [...prev, planMessage]));
      } else {
        // No text back: say so, rather than end the run with nothing shown.
        setMessages((prev) => [...prev, { type: 'system', content: EMPTY_REPLY_REASON }]);
      }
      // Track agent status from execution response
      if (resultData.agent_status) {
        setCurrentAgent((prev) => ({ ...prev, agent_status: resultData.agent_status }));
      }
      // Server-owned rule: adopt only when the session has no explicit
      // agent (review finding: the unconditional write hijacked an
      // explicitly selected agent when a plan card carried another id).
      setCurrentAgent((prev) => {
        const sid = rememberServerPromptId(
          prev?.prompt_id, resultData.prompt_id);
        return sid ? { ...prev, prompt_id: sid } : prev;
      });
      // Trigger autonomous creation loop if HARTOS started auto-creating an agent
      if (resultData.autonomous_creation && resultData.agent_status) {
        setCurrentAgent((prev) => ({
          ...prev,
          autonomous_creation: true,
          agent_status: resultData.agent_status,
          prompt_id: resultData.prompt_id || prev.prompt_id,
          original_task: plan.task_description,
        }));
        setAutoContinueFlag(1);
      }
    } catch (err) {
      setIsRequestInFlight(false);
      logger.error('Execute plan failed:', err);
      setMessages((prev) => [...prev, {
        type: 'system',
        content: 'Plan execution failed. Please try again.',
      }]);
    }
  }, [decryptedUserId, guestUserId]);

  const handleSetupLlm = useCallback(async (setupCard) => {
    try {
      setIsRequestInFlight(true);
      const sizeLabel = setupCard.size_mb >= 1024
        ? `${(setupCard.size_mb / 1024).toFixed(1)}GB`
        : `${setupCard.size_mb}MB`;
      setMessages((prev) => [...prev, {
        type: 'system',
        content: `Setting up AI models (~${sizeLabel})... This includes LLM, TTS, STT — detecting GPU, installing CUDA if needed.`,
      }]);

      // Use bootstrap endpoint — handles ALL models: LLM, TTS, STT, CUDA torch install
      const lang = localStorage.getItem('hart_language') || 'en';
      const res = await fetch('/api/ai/bootstrap', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ language: lang }),
      });
      const data = await res.json();

      // Poll for completion, up to 2 min (pollBootstrapStatus, beside the card).
      pollBootstrapStatus({
        fetchStatus: async () => (await fetch('/api/ai/bootstrap/status')).json(),
        setMessages,
        wait: (ms) => new Promise((r) => setTimeout(r, ms)),
        onDone: (status) => {
          setIsRequestInFlight(false);
          if (status.error) {
            pushNotification({ type: 'warning', message: `Setup completed with issues: ${status.error}` });
          } else {
            pushNotification({ type: 'success', message: 'All AI models ready', detail: `GPU: ${status.gpu_name || 'CPU'}` });
          }
        },
        onTimeout: () => {
          setIsRequestInFlight(false);
          pushNotification({ type: 'warning', message: 'Setup is taking longer than expected — it will continue in the background' });
        },
      });
    } catch (err) {
      setIsRequestInFlight(false);
      logger.error('Bootstrap setup failed:', err);
      setMessages((prev) => [...prev, {
        type: 'system',
        content: 'Auto setup failed. Check your internet connection and try again.',
      }]);
    }
  }, []);

  const handleConfigureLlm = useCallback(async () => {
    try {
      setMessages((prev) => [...prev, {
        type: 'system',
        content: 'Launching AI configuration wizard... You can connect Ollama, Jan, LM Studio, or cloud APIs (OpenAI, Anthropic, etc.)',
      }]);
      const res = await fetch('/api/llm/configure', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
      });
      const data = await res.json();
      if (!data.success) {
        setMessages((prev) => [...prev, {
          type: 'system',
          content: `Could not launch wizard: ${data.message}. You can configure manually in Settings.`,
        }]);
      }
    } catch {
      setMessages((prev) => [...prev, {
        type: 'system',
        content: 'Could not launch the configuration wizard. You can configure AI endpoints in Settings > AI Configuration.',
      }]);
    }
  }, []);

  // Tier-1 global upgrade card actions. The endpoint only QUEUES the swap (it's
  // applied at the next cold start — the running server holds the binary open),
  // so success = "queued, restart to apply", not an in-place upgrade.
  const handleUpgradeLlm = useCallback(async () => {
    try {
      const res = await fetch('/api/llm/upgrade', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      const data = await res.json();
      if (data.success) {
        setVersionUpgrade((v) => (v ? { ...v, queued: true } : v));
        pushNotification({ type: 'success', message: 'AI engine upgrade queued', detail: 'Restart Nunba to apply.' });
      } else {
        pushNotification({ type: 'warning', message: data.message || 'Could not queue the upgrade.' });
      }
    } catch {
      pushNotification({ type: 'warning', message: 'Could not reach the upgrade service. Try again from Settings.' });
    }
  }, []);

  const handleDismissUpgrade = useCallback((upgradeCard) => {
    try {
      if (upgradeCard?.dismissKey) localStorage.setItem(upgradeCard.dismissKey, '1');
    } catch { /* localStorage may be unavailable */ }
    setVersionUpgrade(null);
  }, []);

  const handleImageClick = (imageUrl) => {
    setUploadedImage(imageUrl);
  };
  const handlePdfClick = (pdfUrl) => {
    logger.log(pdfUrl);
    setUploadedPdf(pdfurl);
  };

  const closePreview = () => {
    setUploadedImage(null);
  };

  const selectMentionedAgent = (agent) => {
    const val = inputMessage;
    const cursorPos = textareaRef.current?.selectionStart || val.length;
    const textBeforeCursor = val.substring(0, cursorPos);
    const newText = textBeforeCursor.replace(/\/h\s*\S*$/, `@${agent.name || agent.prompt_id} `) + val.substring(cursorPos);
    setInputMessage(newText);
    setShowAgentMentionList(false);
    if (agent.prompt_id !== currentAgent?.prompt_id) {
      setCurrentAgent(agent);
      localStorage.setItem('active_agent_id', String(agent.prompt_id));
    }
  };

  const handleKeyPress = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
    if (e.key === 'Escape') {
      setShowAgentMentionList(false);
    }
  };
  const toggleDropdown = () => {
    setIsOpen(!isOpen);
  };
  const items = [
    {
      prompt: 'Your name is Radha, you are a sweet beautiful female .',
      prompt_id: 54,
      name: 'Personalised Learning',
      created_date: '2024-11-19T10:24:38',
      request_id: '8b3e7d91-a49b-497d-8051-a3fa4ff3c53e',
      is_public: true,
      create_agent: false,
      is_active: true,
      user_id: 10077,
      image_url:
        'http://aws_rasa.hertzai.com:5459/output/25dfe16e-a6a4-11ef-a097-42010aa00006.png',
      teacher_avatar_id: 2759,
      video_url: null,
      video_text: 'This is Static Description',
      teacher_image_url:
        'https://azurekong.hertzai.com/mkt-aws/txt/voice_dump/8f4c3958-9cropped_image.png',
      description:
        'https://azurekong.hertzai.com/mkt-azure/examples/74eaec428f4c3958-9cropped_image_pred_fls_f4203dae_bf375f78-eLily_audio_embed.mp4',
      image_name: '8f4c3958-9cropped_image.png',
      fillers: [
        {
          text: 'Oops something went wrong',
          video_link:
            'https://azurekong.hertzai.com/mkt-azure/examples/7293f99b8f4c3958-9cropped_image_pred_fls_289940eb_bf375f78-eLily_audio_embed.mp4',
          type: 'internal_server_error',
        },
        {
          text: '',
          video_link:
            'https://azurekong.hertzai.com/mkt-aws/examples/8f4c3958-9cropped_image_pred_fls_Blank_audio_embed.mp4',
          type: 'idle',
        },
      ],
    },

    {
      prompt_id: 49,
      name: 'Speech Therapy Agent',
      prompt:
        'You are the great India itself,  you talk about greatness of India and Indiana and its diversity. ',
      created_date: '2024-11-11T10:06:25',
      request_id: '9ac457f0-eb8d-4869-9d24-4d445f6f6d66',
      is_public: true,
      create_agent: false,
      is_active: true,
      user_id: decryptedUserId,
      image_url:
        'http://aws_rasa.hertzai.com:5459/output/32cbfdba-a17a-11ef-b355-42010aa00006.png',
      teacher_avatar_id: 2739,
      video_url: null,
      video_text: 'This is Static Description',
      teacher_image_url:
        'https://azurekong.hertzai.com/mkt-aws/txt/voice_dump/acb7ea45-0cropped_image.png',
      description:
        'https://azurekong.hertzai.com/mkt-azure/examples/ed5b3666acb7ea45-0cropped_image_pred_fls_a94bd0b3_2665af70-2Katie_audio_embed.mp4',
      image_name: 'acb7ea45-0cropped_image.png',
      fillers: [
        {
          text: 'Oops something went wrong',
          video_link:
            'https://azurekong.hertzai.com/mkt-aws/examples/f6a8d897acb7ea45-0cropped_image_pred_fls_b4e1970c_2665af70-2Katie_audio_embed.mp4',
          type: 'internal_server_error',
        },
        {
          text: '',
          video_link:
            'https://azurekong.hertzai.com/mkt-aws/examples/acb7ea45-0cropped_image_pred_fls_Blank_audio_embed.mp4',
          type: 'idle',
        },
      ],
    },

    {
      prompt_id: 20,
      name: 'Spoken English Agent',
      prompt: 'talk as if you are my kid',
      created_date: '2024-07-10T15:21:01',
      request_id: '1c11d245-08f8-4e1a-9d2d-5c8128a0b185',
      is_public: true,
      create_agent: false,
      is_active: true,
      user_id: 10077,
      image_url:
        'http://aws_rasa.hertzai.com:5459/output/cb7b4fe8-3ed8-11ef-becc-000d3af074c1.png',
      teacher_avatar_id: 2193,
      video_url: null,
      video_text: 'This is Static Description',
      teacher_image_url:
        'https://azurekong.hertzai.com/mkt-aws/txt/voice_dump/comfyinstant_89b6fbf1-2cropped2922730214132889043.png',
      description:
        'https://azurekong.hertzai.com/mkt-azure/examples/0b63bbb0comfyinstant_89b6fbf1-2cropped2922730214132889043_pred_fls_cc94d287_450f5ce5-3Margaret_audio_embed.mp4',
      image_name: 'comfyinstant_89b6fbf1-2cropped2922730214132889043.png',
      fillers: [
        {
          text: 'Oops something went wrong',
          video_link:
            'https://azurekong.hertzai.com/mkt-azure/examples/5fffd4e3comfyinstant_89b6fbf1-2cropped2922730214132889043_pred_fls_4ad5022f_450f5ce5-3Margaret_audio_embed.mp4',
          type: 'internal_server_error',
        },
        {
          text: '',
          video_link:
            'https://azurekong.hertzai.com/mkt-azure/examples/comfyinstant_89b6fbf1-2cropped2922730214132889043_pred_fls_Blank_audio_embed.mp4',
          type: 'idle',
        },
      ],
    },

    {
      prompt_id: 5,
      name: 'News Agent',
      prompt: 'You are a Teacher who responds as if you are Naruto',
      created_date: '2024-02-08T10:46:49',
      request_id: null,
      is_public: true,
      create_agent: false,
      is_active: true,
      user_id: 104,
      image_url:
        'https://azurekong.hertzai.com/mkt-azure/examples/bace4e36-0naruto.jpg',
      teacher_avatar_id: 2759,
      video_url:
        'https://azurekong.hertzai.com/mkt-azure/examples/74eaec428f4c3958-9cropped_image_pred_fls_f4203dae_bf375f78-eLily_audio_embed.mp4',
      video_text: 'This is Static Description',
      teacher_image_url:
        'https://azurekong.hertzai.com/mkt-aws/txt/voice_dump/8f4c3958-9cropped_image.png',
      description:
        'https://azurekong.hertzai.com/mkt-azure/examples/74eaec428f4c3958-9cropped_image_pred_fls_f4203dae_bf375f78-eLily_audio_embed.mp4',
      image_name: '8f4c3958-9cropped_image.png',
      fillers: [
        {
          text: 'Oops something went wrong',
          video_link:
            'https://azurekong.hertzai.com/mkt-azure/examples/7293f99b8f4c3958-9cropped_image_pred_fls_289940eb_bf375f78-eLily_audio_embed.mp4',
          type: 'internal_server_error',
        },
        {
          text: '',
          video_link:
            'https://azurekong.hertzai.com/mkt-aws/examples/8f4c3958-9cropped_image_pred_fls_Blank_audio_embed.mp4',
          type: 'idle',
        },
      ],
    },

    {
      prompt_id: 12,
      name: 'Podcast Agent',
      prompt: 'create an alaram after an hour',
      created_date: '2024-07-09T01:34:29',
      request_id: '454dfsdfsdsfasf564545',
      is_public: true,
      create_agent: false,
      is_active: true,
      user_id: 10669,
      image_url:
        'http://aws_rasa.hertzai.com:5459/output/8e891f44-96b6-11ef-a097-42010aa00006.png',
      teacher_avatar_id: 1802,
      video_url: null,
      video_text: 'This is Static Description',
      teacher_image_url:
        'https://azurekong.hertzai.com/mkt-aws/txt/voice_dump/27b62c6e-fcropped6488793763494973038.png',
      description:
        'https://azurekong.hertzai.com/mkt-azure/examples/77047ca627b62c6e-fcropped6488793763494973038_pred_fls_de571ca5_79b9078f-5Hindi_F_Tyagi_audio_embed.mp4',
      image_name: '27b62c6e-fcropped6488793763494973038.png',
      fillers: [
        {
          text: '',
          video_link:
            'https://azurekong.hertzai.com/mkt-azure/examples/27b62c6e-fcropped6488793763494973038_pred_fls_Blank_audio_embed.mp4',
          type: 'idle',
        },
      ],
    },

    {
      prompt_id: 13,
      name: 'Story Narrator Agent',
      prompt: 'play music for 6 month old',
      created_date: '2024-07-09T10:23:12',
      request_id: '14417881-e4d8-467d-8201-b66552e48531',
      is_public: true,
      create_agent: false,
      is_active: true,
      user_id: 10676,
      image_url:
        'http://aws_rasa.hertzai.com:5459/output/4b987996-96bb-11ef-a35b-42010aa00006.png',
      teacher_avatar_id: 2141,
      video_url: null,
      video_text: 'This is Static Description',
      teacher_image_url:
        'https://azurekong.hertzai.com/mkt-aws/txt/voice_dump/comfyinstant_235bda39-8cropped6966416360302249442.png',
      description:
        'https://azurekong.hertzai.com/mkt-azure/examples/43932170comfyinstant_235bda39-8cropped6966416360302249442_pred_fls_56c3e733__Abdul_Kalam-_English_Motivational_Speech_audio_embed.mp4',
      image_name: 'comfyinstant_235bda39-8cropped6966416360302249442.png',
      fillers: [
        {
          text: '',
          video_link:
            'https://azurekong.hertzai.com/mkt-azure/examples/comfyinstant_235bda39-8cropped6966416360302249442_pred_fls_Blank_audio_embed.mp4',
          type: 'idle',
        },
      ],
    },

    {
      prompt_id: 48,
      name: 'Casual Conversation Agent',
      prompt: 'Spoken English tutor',
      created_date: '2024-11-11T10:06:26',
      request_id: '6a65e893-644a-4049-8572-202172e50d00',
      is_public: true,
      create_agent: false,
      is_active: true,
      user_id: 10077,
      image_url:
        'http://aws_rasa.hertzai.com:5459/output/8fc43ae2-a124-11ef-a35b-42010aa00006.png',
      teacher_avatar_id: 2735,
      video_url: null,
      video_text: 'This is Static Description',
      teacher_image_url:
        'https://azurekong.hertzai.com/mkt-aws/txt/voice_dump/cf9788e4-ccropped_image.png',
      description:
        'https://azurekong.hertzai.com/mkt-azure/examples/77a8e926cf9788e4-ccropped_image_pred_fls_a596bcb8_efe2bbf3-aLily_audio_embed.mp4',
      image_name: 'cf9788e4-ccropped_image.png',
      fillers: [
        {
          text: '',
          video_link:
            'https://azurekong.hertzai.com/mkt-azure/examples/cf9788e4-ccropped_image_pred_fls_Blank_audio_embed.mp4',
          type: 'idle',
        },
      ],
    },
  ];

  const showSidebar = () => setShowContent(true);
  const hideSidebar = () => setShowContent(false);
  // #260: portrait Video Mode, no upload: the media column takes the video's own height (see the
  // column), whether its clip, its face or its waiting orb shows, so the chat never jumps.
  const faceFillsColumn = window.innerWidth <= 768 && !isTextMode && mediaMode === 'video'
    && !uploadedImage && !uploadedPdf;

  return (
    <>
      {/* System notifications — auto-dismiss toast stack */}
      {notifications.length > 0 && (
        <div style={{
          position: 'fixed', bottom: 24, right: 24,
          zIndex: 9999, display: 'flex', flexDirection: 'column-reverse', gap: 8,
          pointerEvents: 'none', maxWidth: 320,
        }}>
          {notifications.map((n) => {
            const colors = {
              success: { bg: 'rgba(46,204,113,0.95)', icon: '\u2713' },
              warning: { bg: 'rgba(255,171,0,0.95)', icon: '\u26A0' },
              info:    { bg: 'rgba(108,99,255,0.95)', icon: '\u2139' },
              error:   { bg: 'rgba(255,107,107,0.95)', icon: '\u2717' },
            };
            const c = colors[n.type] || colors.info;
            return (
              <div key={n.id} style={{
                background: c.bg, color: '#fff',
                padding: '10px 16px', borderRadius: '12px',
                display: 'flex', alignItems: 'flex-start', gap: 10,
                fontFamily: '"Inter", system-ui, sans-serif',
                boxShadow: '0 4px 24px rgba(0,0,0,0.25)',
                backdropFilter: 'blur(8px)',
              }}>
                <span style={{ fontSize: '1rem', lineHeight: 1.3, flexShrink: 0 }}>{c.icon}</span>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontSize: '0.82rem', fontWeight: 600, lineHeight: 1.3 }}>{n.message}</div>
                  {n.detail && (
                    <div style={{ fontSize: '0.7rem', opacity: 0.7, marginTop: 2, lineHeight: 1.3 }}>{n.detail}</div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
      <div className="flex bg-black min-h-screen">
        <AgentSidebar
          screenWidth={screenWidth}
          showContent={showContent}
          onMouseEnterSidebar={showSidebar}
          onMouseLeaveSidebar={hideSidebar}
          isOpen={isOpen}
          setIsOpen={setIsOpen}
          isAuthenticated={isAuthenticated}
          isGuestMode={isGuestMode}
          decryptedEmail={decryptedEmail}
          decryptedUserId={decryptedUserId}
          guestUserId={guestUserId}
          token={token}
          isTextMode={isTextMode}
          setIsTextMode={setIsTextMode}
          isModalOpen={isModalOpen}
          setIsModalOpen={setIsModalOpen}
          sessionExpiredMessage={sessionExpiredMessage}
          isLocalRoute={isLocalRoute}
          items={items}
          unreadBySource={unreadBySource}
          handleCreateAgentClick={handleCreateAgentClick}
          handleButtonClick={handleButtonClick}
          handleImgError={handleImgError}
          setShowAgentsOverlay={setShowAgentsOverlay}
          LogOutUser={LogOutUser}
          toggleDropdown={toggleDropdown}
          currentAgent={currentAgent}
          currentPersona={newestPersona(messages, currentAgent?.prompt_id)}
          onOpenAgent={(agent) => {
            if (agent?.prompt_id != null && agent.prompt_id !== '') {
              navigate(`/social/agent/${encodeURIComponent(agent.prompt_id)}`);
            }
          }}
        />

        <div className="flex flex-col h-screen bg-black w-full overflow-hidden">
          {/* VoiceVisualizer removed from here — lives in the media column */}
          <div className="w-full flex flex-col md:flex-row-reverse flex-1 min-h-0">
            {/* Media column — fixed height in portrait, sticky in landscape.
                Does NOT scroll with chat.
                #260 (owner 10 Dec: "the scroll up to show notifications bar is occupying space in the
                bottom of the video container rather than leveragig the black bar below video"): in
                portrait Video Mode the column is the video's own height (clip, face or waiting orb)
                (the video is P% of the column's width, square), at most 35vh, so the chat and its
                header row start right under the video, not under ~60 px of empty black.  The orb
                (Audio Only) keeps the 35vh box; review rv_M1210 r3: no jump at a clip's fade-in. */}

            <div
              className={`${
                !uploadedImage && !uploadedPdf && window.innerWidth > 768
                  ? (isTextMode ? 'w-0 overflow-hidden' : (mediaMode === 'video' || mediaMode === 'audio' ? 'w-[30%]' : 'w-0 overflow-hidden'))
                  : 'w-full'
              } ${
                window.innerWidth <= 768 ? (isTextMode ? '' : (mediaMode === 'video' || mediaMode === 'audio'
                  ? (faceFillsColumn ? 'shrink-0' : 'h-[35vh] shrink-0') : '')) : ''
              } relative flex justify-center items-center transition-all duration-300 md:h-full`}
              style={faceFillsColumn
                ? {overflow: 'visible', maxHeight: '35vh',
                  aspectRatio: String(100 / parseFloat(getVideoWidthforMobile()))}
                : { overflow: 'visible' }}
            >
              {!isTextMode && (
                <>
                  {!uploadedImage && !uploadedPdf ? (
                    <>
                      {/* Branch on the user's INTENT (mediaMode) — not
                          on whether videoUrl happens to be populated.
                          The previous gate `videoUrl ?` made any
                          background setVideoUrl(idleFiller.video_link)
                          pre-empt audio mode even when the dropdown
                          was set to "Audio Only" — bug captured
                          2026-05-15 against /agents/Personalised
                          %20Learning where the agent's idle filler
                          video silently hid the VoiceVisualizer.  Now
                          videoUrl is only consulted INSIDE the video
                          branch as the data to render. */}
                      {mediaMode === 'video' && ((videoUrl && clipIn === videoUrl) || liveFace?.shown) ? (
                        null /* the clip and the face are their own layers, after these branches (#229) */
                      ) : mediaMode === 'video' ? (
                        /* Idle fallback: built-in/local agents carry NO filler
                           videos (fillers are a synced cloud-agent feature), so
                           videoUrl is null on /local and this branch used to
                           render nothing: an empty black column reported as
                           "idle videos not loading" (2026-06-10).  It shows the
                           voice orb: owner 12-04, "it shd either be idle video if
                           video avatar agent or idle voice wtf is this image" -
                           never a still picture (a built-in's stock portrait,
                           /static/media/local-bot.png, also 404'd in build #25
                           and showed as a broken image). */
                        <div className="absolute top-0 inset-x-0 h-full flex justify-center items-center">
                            <VoiceVisualizer
                              audioRef={audioRef}
                              isActive={isPlayingResponse || tts.isSpeaking}
                              canvasMax="100%"
                              /* Restored 2026-08-04 after removing it broke
                                 PORTRAIT.  The <=768 branch is a DIFFERENT
                                 formula from landscape (0.32h/0.9w vs
                                 0.28w/0.68h), so this prop was the only
                                 portrait-aware bound — dropping it left
                                 portrait unbounded.  It is now a CAP that
                                 VoiceVisualizer mins against its measured
                                 container, not the orb's size, so squareness
                                 and resize-tracking still hold. */
                              /* NO `size` prop — deliberately (#627).  `size`
                                 was min(innerWidth*.28, innerHeight*.68),
                                 evaluated at RENDER time, and it participates
                                 in computeOrbEdge's min() as a CAP.  Video
                                 evidence 2026-08-07 (15-frame sequence):
                                 maximize portrait→landscape left the orb at
                                 the portrait-era size (stale cap), restore
                                 landscape→portrait left it landscape-huge and
                                 clipped; a mode-switch REMOUNT fixed both —
                                 i.e. only prop refresh was missing, the
                                 ResizeObserver container measurement was
                                 always fresh.  VoiceVisualizer's own size
                                 test states the doctrine: "Demopage must not
                                 pass it."  The container (this pane) is the
                                 single authority; canvasMax="100%" already
                                 says use all of it.  LightYourHART's fixed
                                 fixed-cap (100) orb is unaffected — the prop still
                                 exists for callers that WANT a fixed cap
                                 (the guard regex scans this whole tag, so
                                 this comment must not spell the prop form).
                                 #617a — how much of the canvas the RESTING
                                 orb fills.  0.38 put the resting circle at
                                 ~76% of the column and was reported too big
                                 (2026-08-08, landscape only); 0.30 is ~60%,
                                 between that and portrait's 50%.  The peak
                                 envelope rescales to the remaining headroom,
                                 so nothing clips at any of these.
                                 This value NO LONGER affects the idle
                                 breathing depth — that was the second half of
                                 the same report and is fixed in
                                 VoiceVisualizer (see IDLE_FRACTION), so this
                                 is now purely a size choice.
                                 PORTRAIT keeps 0.25: that pane is short and
                                 wide, and the orb already fills it.
                                 screenWidth STATE, not window.innerWidth —
                                 the state is wired to the resize listener
                                 (Demopage:1545), so orientation changes
                                 re-evaluate this branch; an inline window
                                 read froze it until remount (the #627 bug). */
                              fill={screenWidth <= 768 ? 0.25 : 0.30}
                              /* Breathing depth, decoupled from size.  The idle
                                 wave is mapped through the headroom left after
                                 `fill`, so depth = 0.0805*(0.49-fill)/fill and
                                 a bigger orb is always a flatter one: 0.25 ->
                                 7.4%, 0.30 -> 4.9%, 0.38 -> 2.2%.  Landscape
                                 could therefore breathe like portrait ONLY by
                                 becoming portrait-sized, which is the #617
                                 "dot in an empty column" complaint again.
                                 1.36 restores portrait's 7.4% at fill 0.30.
                                 PORTRAIT passes 1 — an identity multiply, so
                                 that path is bit-for-bit unchanged. */
                              idleGain={screenWidth <= 768 ? 1 : 1.36}
                            />
                        </div>
                      ) : mediaMode === 'audio' ? (
                        <>
                          {audioUrl && (
                            <audio
                              ref={audioRef}
                              src={audioUrl}
                              autoPlay
                              controlsList="nodownload noplaybackrate"
                              controls={false}
                              onLoadedMetadata={handleLoadedMetadataaudio}
                              onEnded={handleMediaEnded}
                              style={{display: 'none'}}
                            />
                          )}
                          <div className="absolute top-0 inset-x-0 h-full flex justify-center items-center">
                            <VoiceVisualizer
                              audioRef={audioRef}
                              isActive={isPlayingResponse || tts.isSpeaking}
                              canvasMax="100%"
                              /* Restored 2026-08-04 after removing it broke
                                 PORTRAIT.  The <=768 branch is a DIFFERENT
                                 formula from landscape (0.32h/0.9w vs
                                 0.28w/0.68h), so this prop was the only
                                 portrait-aware bound — dropping it left
                                 portrait unbounded.  It is now a CAP that
                                 VoiceVisualizer mins against its measured
                                 container, not the orb's size, so squareness
                                 and resize-tracking still hold. */
                              /* NO `size` prop — deliberately (#627).  `size`
                                 was min(innerWidth*.28, innerHeight*.68),
                                 evaluated at RENDER time, and it participates
                                 in computeOrbEdge's min() as a CAP.  Video
                                 evidence 2026-08-07 (15-frame sequence):
                                 maximize portrait→landscape left the orb at
                                 the portrait-era size (stale cap), restore
                                 landscape→portrait left it landscape-huge and
                                 clipped; a mode-switch REMOUNT fixed both —
                                 i.e. only prop refresh was missing, the
                                 ResizeObserver container measurement was
                                 always fresh.  VoiceVisualizer's own size
                                 test states the doctrine: "Demopage must not
                                 pass it."  The container (this pane) is the
                                 single authority; canvasMax="100%" already
                                 says use all of it.  LightYourHART's fixed
                                 fixed-cap (100) orb is unaffected — the prop still
                                 exists for callers that WANT a fixed cap
                                 (the guard regex scans this whole tag, so
                                 this comment must not spell the prop form).
                                 #617a — how much of the canvas the RESTING
                                 orb fills.  0.38 put the resting circle at
                                 ~76% of the column and was reported too big
                                 (2026-08-08, landscape only); 0.30 is ~60%,
                                 between that and portrait's 50%.  The peak
                                 envelope rescales to the remaining headroom,
                                 so nothing clips at any of these.
                                 This value NO LONGER affects the idle
                                 breathing depth — that was the second half of
                                 the same report and is fixed in
                                 VoiceVisualizer (see IDLE_FRACTION), so this
                                 is now purely a size choice.
                                 PORTRAIT keeps 0.25: that pane is short and
                                 wide, and the orb already fills it.
                                 screenWidth STATE, not window.innerWidth —
                                 the state is wired to the resize listener
                                 (Demopage:1545), so orientation changes
                                 re-evaluate this branch; an inline window
                                 read froze it until remount (the #627 bug). */
                              fill={screenWidth <= 768 ? 0.25 : 0.30}
                              /* Breathing depth, decoupled from size.  The idle
                                 wave is mapped through the headroom left after
                                 `fill`, so depth = 0.0805*(0.49-fill)/fill and
                                 a bigger orb is always a flatter one: 0.25 ->
                                 7.4%, 0.30 -> 4.9%, 0.38 -> 2.2%.  Landscape
                                 could therefore breathe like portrait ONLY by
                                 becoming portrait-sized, which is the #617
                                 "dot in an empty column" complaint again.
                                 1.36 restores portrait's 7.4% at fill 0.30.
                                 PORTRAIT passes 1 — an identity multiply, so
                                 that path is bit-for-bit unchanged. */
                              idleGain={screenWidth <= 768 ? 1 : 1.36}
                            />
                          </div>
                        </>
                      ) : null}
                      {/* #229 (build #38 walk): the clip layer beside the branches, not in one: it keeps
                          its element while the panel goes from the orb to the clip, and it is
                          see-through until its first frame (clipPlays) and then fades in like the
                          face, so the orb shows until then, never the black column (1.4 s opening the
                          just-built Sky Helper). */}
                      {mediaMode === 'video' && videoUrl && (
                        <video
                          src={videoUrl}
                          width={getVideoWidthforMobile()}
                          onLoadedMetadata={handleLoadedMetadata}
                          // #179 (Hevolve 723cc97): the cap keeps the whole clip above the 11rem
                          // on a short landscape screen; a tall one never reaches it.
                          // #268: the width is set by the screen (420 px at 1707), not by this
                          // column; with the agent list open the 30% column is 426 px, and a fixed
                          // 1.25rem gap from its right edge pushed the face 14 px over the chat.
                          // The gap gives way (faceRightGap); max-w-full only where even no gap
                          // leaves the column narrower than the face.
                          style={window.innerWidth <= 768 ? undefined : {right: faceRightGap()}}
                          className={`${
                            window.innerWidth <= 768
                              ? 'absolute top-0 '
                              : 'absolute bottom-44 max-h-[calc(100%-11rem)] max-w-full '
                          } object-contain rounded-lg transition-opacity duration-300 ${
                            clipSeen === videoUrl ? 'opacity-100' : 'opacity-0'}`}
                          autoPlay
                          ref={videoRef}
                          muted
                          onPlay={() => applyIdleSound(true)}
                          onPlaying={clipPlays}
                          onTransitionEnd={clipFadedIn}
                          controlsList="nodownload noplaybackrate"
                          controls={false}
                          onEnded={handleMediaEnded}
                          onError={handleVideoError}
                        />
                      )}
                      {/* #229: the face layer beside the branches, not in one: it keeps its element
                          while the panel goes from the orb to the face, and the orb shows under it
                          until its first frame (it was a black panel for 2.1-3.6 s on #37).
                          The reply's face (#129): its own layer over the idle clip, in the same
                          box; utils/liveAvatar owns its play, sound and end.  It fades in at its
                          first frame and out at its end, so no switch is a cut or a gap. */}
                      {mediaMode === 'video' && liveFace && (
                        <video
                          ref={liveVideoRef}
                          src={liveFace.url}
                          width={getVideoWidthforMobile()}
                          // #268: the same box as the idle clip above, so the same gap.
                          style={window.innerWidth <= 768 ? undefined : {right: faceRightGap()}}
                          className={`${
                            window.innerWidth <= 768
                              ? 'absolute top-0 '
                              : 'absolute bottom-44 max-h-[calc(100%-11rem)] max-w-full '
                          } object-contain rounded-lg transition-opacity duration-300 ${
                            liveFace.shown ? 'opacity-100' : 'opacity-0'}`}
                          playsInline
                          controlsList="nodownload noplaybackrate"
                          controls={false}
                          onPlaying={faceSeen}
                          onTimeUpdate={(e) => typeWithFace(e.target.currentTime)}
                          onTransitionEnd={() => setLiveFace(faceFaded)}
                        />
                      )}
                    </>
                  ) : (
                    <div
                      className={`${
                        window.innerWidth <= 768 ? 'h-full' : 'h-[85vh]'
                      } w-full flex flex-col items-center justify-between gap-4`}
                    >
                      {/* #142: the upload layout in video mode is the idle clip or the voice orb,
                          never nothing (owner 12-04); as in the main layout (#229), the face layer
                          sits beside the branches and the orb shows under it until its first frame. */}
                      {(videoUrl || liveFace || audioUrl || mediaMode === 'video') && (
                      <div className="w-full relative">
                        {(videoUrl || liveFace?.shown) ? (
                          <div className="w-full relative">
                            {videoUrl && (
                            <video
                              src={videoUrl}
                              width={getVideoWidthforMobile()}
                              height="auto"
                              className={`${
                                window.innerWidth <= 768
                                  ? 'h-[15vh]'
                                  : 'h-[40vh]'
                              } w-full object-contain rounded-lg animate-fade-in`}
                              autoPlay
                              ref={videoRef}
                              muted
                              onPlay={() => applyIdleSound(true)}
                              controlsList="nodownload noplaybackrate"
                              controls={false}
                              onLoadedMetadata={handleLoadedMetadata}
                              onEnded={handleMediaEnded}
                              onError={handleVideoError}
                            />
                            )}
                          </div>
                        ) : audioUrl ? (
                          <div className="w-full">
                            <div className="flex items-center space-x-4 justify-center mt-5 px-4 py-4">
                              <div className="w-16 h-16 rounded-full bg-gray-200 flex items-center justify-center">
                                <button className="btn-feedback text-gray-700 text-xl">
                                  ▶️
                                </button>
                              </div>
                            </div>
                            <div className="mt-4">
                              <audio
                                ref={audioRef}
                                src={audioUrl}
                                className="w-full"
                                autoPlay
                                controlsList="nodownload noplaybackrate"
                                controls={false}
                                onLoadedMetadata={handleLoadedMetadataaudio}
                                onEnded={handleMediaEnded}
                              />
                            </div>
                          </div>
                        ) : mediaMode === 'video' ? (
                          <div
                            className={`${
                              window.innerWidth <= 768 ? 'h-[15vh]' : 'h-[40vh]'
                            } w-full flex justify-center items-center`}
                          >
                            <VoiceVisualizer
                              audioRef={audioRef}
                              isActive={isPlayingResponse || tts.isSpeaking}
                              canvasMax="100%"
                            />
                          </div>
                        ) : null}
                        {liveFace && (
                          /* The reply's face (#129): over the idle clip or the orb, in the same
                             box, until its first frame; alone once shown with no clip under it. */
                          <video
                            ref={liveVideoRef}
                            src={liveFace.url}
                            width={getVideoWidthforMobile()}
                            height="auto"
                            className={`${(videoUrl || !liveFace.shown) ? 'absolute inset-0 ' : ''}${
                              window.innerWidth <= 768
                                ? 'h-[15vh]'
                                : 'h-[40vh]'
                            } w-full object-contain rounded-lg transition-opacity duration-300 ${
                              liveFace.shown ? 'opacity-100' : 'opacity-0'}`}
                            playsInline
                            controlsList="nodownload noplaybackrate"
                            controls={false}
                            onPlaying={faceSeen}
                            onTimeUpdate={(e) => typeWithFace(e.target.currentTime)}
                            onTransitionEnd={() => setLiveFace(faceFaded)}
                          />
                        )}
                      </div>
                      )}
                    </div>
                  )}
                </>
              )}

              {/* In every display mode: Text Mode gives a picture or a PDF this whole column
                  too, and drew nothing in it. */}
              <PdfViewer
                uploadedImage={uploadedImage}
                uploadedPdf={uploadedPdf}
                currentPage={currentPage}
                numPages={numPages}
                scale={scale}
                onDocumentLoadSuccess={onDocumentLoadSuccess}
                onPrevPage={prevPage}
                onNextPage={nextPage}
                onClose={() => {
                  setUploadedImage(null);
                  setUploadedPdf(null);
                }}
                onImgError={handleImgError}
              />

              {codeContent && (
                <div className="mt-4 bg-black p-4 rounded-lg shadow-md">
                  <h3 className="text-lg font-medium text-gray-900 mb-2">
                    Code Snippet
                  </h3>
                  <pre className="bg-gray-100 p-2 rounded-md text-sm overflow-auto">
                    <code>{codeContent}</code>
                  </pre>
                  <button
                    onClick={() => setCodeContent(null)}
                    className="btn-feedback mt-2 bg-red-500 text-white px-3 py-1 rounded-md"
                  >
                    Close Code
                  </button>
                </div>
              )}
            </div>

            {/* Chat column — messages scroll here; flex-1 fills the row beside
                the fixed-width media (orb) pane. The composer + its demarcator
                line live BELOW the whole [messages | orb] row and span the FULL
                width, so the media pane is md:h-full (NOT h-screen) and never
                overflows down into the composer band.
                #260 (owner 11 Dec on #42: "i still see that in desktop", "just the gap"): the header
                row pins (sticky top-0) at this column's content edge, so a top padding is a strip under
                the video where the scrolled chat shows.  In portrait Video Mode (faceFillsColumn) the
                column has none: the row starts at the video's bottom edge.
                #280 (owner 13 Dec on #48, docked, Audio Only: "the gap above notification ... still
                exists in latest install"): the orb sits above the chat the same way, and so does an
                upload in Video Mode, so the padding is dropped whenever a media pane sits above the
                chat (every narrow window but Text Mode, whose column has no height); at the chat's
                end the slid-out row then shows nothing under the pane.  Text Mode keeps it, narrow
                only, written as pt-[0.5rem]: the template stylesheet (assets/css/tailwind.css)
                sets .pt-2 with !important, so md:pt-0 never won over pt-2 and the 8 px strip showed
                in a wide window too (owner 13 Dec, maximized: "the gap exists in landscape page as
                well").
                #268 (owner 11 Dec: maximized Video Mode showed no video): a word too long for a
                line (a speech decode loop, 2400-3400 px of Tamil with no break) made this column's
                minimum its width, and the media pane was squeezed to 0 px.  min-w-0 lets it take
                only the rest of the row, and the messages wrap such a word (ChatMessageList).  Not
                while an image or PDF fills the media pane (w-full): the chat then keeps its own
                minimum, or it would be squeezed to nothing (rv_L1211 F1). */}
            <div
              ref={chatColumnRef}
              className={`flex-1 w-full ${uploadedImage || uploadedPdf ? '' : 'min-w-0'} min-h-0 flex flex-col overflow-x-clip overflow-y-auto ${
                isTextMode ? 'pt-[0.5rem] md:pt-0' : ''}`}
            >
              {/* Chat header bar — GPU tier badge surfaces the speculation-capability
                  boundary (see components/chat/GpuTierBadge.jsx for the product-owner +
                  accessibility rationale). Right-aligned; no layout shift when hidden.
                  #198 — NotificationBell sits here so the bell + unread badge are
                  visible on the FIRST page the user sees (the chat), matching LinkedIn-
                  style global top-right placement. Same component the AdminLayout uses
                  (commit 8ffa635e); reads /api/social/notifications.
                  On its left, "<agent name> · <persona>" once the open agent's
                  reply names a persona (design_1125 B, AgentPersonaLabel).
                  Pinned under the orb or video pane; it slides out while the
                  person scrolls down and back on a scroll up, and stays while
                  it has keyboard focus (#385, flipHeaderRow). */}
              <div
                ref={headerRowRef}
                className="sticky top-0 z-10 shrink-0 bg-black flex justify-end items-center gap-2 px-3 pt-2 transition-transform duration-200 motion-reduce:transition-none [&[data-hidden]:not(:focus-within)]:-translate-y-full"
              >
                <AgentPersonaLabel name={currentAgent?.name} promptId={currentAgent?.prompt_id}
                  messages={messages} />
                <button
                  type="button"
                  onClick={toggleVoiceSpeechConsent}
                  data-testid="voice-privacy-pill"
                  title={speechConsent === 'granted' ? 'Voice Guidance Active — click to mute' : 'Quiet Mode Active — click to enable voice'}
                  className="btn-feedback flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-medium transition-all duration-200"
                  style={{
                    background: speechConsent === 'granted'
                      ? 'rgba(108, 99, 255, 0.2)'
                      : 'rgba(255, 255, 255, 0.08)',
                    border: `1px solid ${speechConsent === 'granted' ? 'rgba(108, 99, 255, 0.45)' : 'rgba(255, 255, 255, 0.15)'}`,
                    color: speechConsent === 'granted' ? '#c4c0ff' : 'rgba(255, 255, 255, 0.65)',
                    boxShadow: speechConsent === 'granted' ? '0 0 12px rgba(108, 99, 255, 0.25)' : 'none',
                    cursor: 'pointer',
                  }}
                >
                  <span>{speechConsent === 'granted' ? '🔊' : '🔇'}</span>
                  <span>{speechConsent === 'granted' ? 'Voice Active' : 'Quiet Mode'}</span>
                </button>
                <NotificationBell />
                <GpuTierBadge />
              </div>
              {messages.length === 0 ? (
                <>
                  {guestNameConflict && (
                    <div className="mx-4 mt-2 overflow-hidden"
                         style={{
                           background: 'linear-gradient(135deg, rgba(15,14,23,0.95) 0%, rgba(25,22,40,0.95) 100%)',
                           border: '1px solid rgba(108,99,255,0.25)',
                           borderRadius: '16px',
                           padding: '16px 20px',
                           boxShadow: '0 0 30px rgba(108,99,255,0.08), inset 0 1px 0 rgba(255,255,255,0.05)',
                           backdropFilter: 'blur(20px)',
                         }}>
                      <div className="flex items-center gap-2 mb-3">
                        <div style={{
                          width: 6, height: 6, borderRadius: '50%',
                          background: '#FF6B6B',
                          boxShadow: '0 0 8px rgba(255,107,107,0.5)',
                          animation: 'pulse 2s ease-in-out infinite',
                        }} />
                        <span style={{
                          color: 'rgba(255,255,255,0.5)',
                          fontSize: '0.7rem',
                          fontFamily: '"SF Mono", "Fira Code", monospace',
                          letterSpacing: '0.1em',
                          textTransform: 'uppercase',
                        }}>
                          Name taken globally
                        </span>
                      </div>
                      <p style={{
                        color: 'rgba(255,255,255,0.4)',
                        fontSize: '0.78rem',
                        marginBottom: 12,
                        fontFamily: '"SF Mono", "Fira Code", monospace',
                      }}>
                        Forge your identity —
                      </p>
                      <div className="flex flex-wrap gap-2">
                        {guestNameConflict.suggestions.map((name) => (
                          <button
                            key={name}
                            onClick={() => handleGuestNameChange(name)}
                            className="btn-feedback transition-all duration-200"
                            style={{
                              background: 'rgba(108,99,255,0.12)',
                              border: '1px solid rgba(108,99,255,0.3)',
                              borderRadius: '10px',
                              padding: '8px 16px',
                              color: '#c4c0ff',
                              fontSize: '0.82rem',
                              fontFamily: '"SF Mono", "Fira Code", monospace',
                              fontWeight: 500,
                              letterSpacing: '0.04em',
                              cursor: 'pointer',
                            }}
                            onMouseOver={(e) => {
                              e.target.style.background = 'rgba(108,99,255,0.25)';
                              e.target.style.borderColor = 'rgba(108,99,255,0.6)';
                              e.target.style.boxShadow = '0 0 16px rgba(108,99,255,0.2)';
                              e.target.style.transform = 'translateY(-1px)';
                            }}
                            onMouseOut={(e) => {
                              e.target.style.background = 'rgba(108,99,255,0.12)';
                              e.target.style.borderColor = 'rgba(108,99,255,0.3)';
                              e.target.style.boxShadow = 'none';
                              e.target.style.transform = 'translateY(0)';
                            }}
                          >
                            @{name}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                  {/* In the chat column, below the header row, never over it
                      (#385, owner 2026-12-09: the header "overlaps with start
                      a thought experiment").  25dabb63 had centred this on the
                      whole window; below 768 px the column starts under the
                      orb pane, so a window-centred starter crossed the row. */}
                  <div className="flex-1 flex items-center justify-center py-4">
                    {speechConsent === null ? (
                      <ProactiveConciergeCard
                        onConsent={handleSpeechConsentDecision}
                        agentName={currentAgent?.name || 'Nunba'}
                        guestName={guestName}
                      />
                    ) : agentsLoading ? (
                      /* ── Loading skeleton while agents are being fetched ── */
                      <div className="text-center space-y-4 mb-1 w-full max-w-lg px-4">
                        {/* Agent name skeleton */}
                        <div className="flex justify-center">
                          <div className="animate-pulse bg-gray-800 rounded h-12 w-64 md:h-16 md:w-80" />
                        </div>
                        {/* Subtitle skeleton */}
                        <div className="flex justify-center">
                          <div className="animate-pulse bg-gray-700 rounded h-6 w-52" />
                        </div>
                        {/* Description skeleton */}
                        <div className="flex justify-center">
                          <div className="animate-pulse bg-gray-700 rounded h-4 w-72" />
                        </div>
                        {/* Prompt chips skeleton */}
                        <div className="flex flex-wrap justify-center gap-2 mt-4">
                          {[1, 2, 3, 4].map((i) => (
                            <div key={i} className="animate-pulse bg-gray-800 rounded-full h-10 w-36" />
                          ))}
                        </div>
                        {/* Connecting indicator — only when no path forward (local_only or no internet) */}
                        {backendHealth === 'offline' && (intelligencePreference === 'local_only' || !navigator.onLine) && (
                          <div className="flex items-center justify-center gap-2 mt-4 text-gray-400 text-sm">
                            <svg className="animate-spin h-4 w-4 text-gray-400" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24">
                              <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
                              <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
                            </svg>
                            Connecting to backend...
                          </div>
                        )}
                      </div>
                    ) : (
                    <div className="text-center space-y-4 mb-1 w-full max-w-2xl mx-auto px-4">
                      {/* Backend offline warning — only when no path forward (local_only or no internet) */}
                      {backendHealth === 'offline' && allAgents.length === 0 && (intelligencePreference === 'local_only' || !navigator.onLine) && (
                        <div className="flex items-center justify-center gap-2 mb-4 px-4 py-2 rounded-lg text-sm"
                             style={{ background: 'rgba(231,76,60,0.12)', color: '#E74C3C', border: '1px solid rgba(231,76,60,0.25)' }}>
                          <svg className="animate-spin h-4 w-4" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24">
                            <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
                            <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
                          </svg>
                          Connecting to backend... Will retry automatically when available.
                        </div>
                      )}
                      <h1 className="animate-fade-in-up text-5xl md:text-6xl lg:text-7xl xl:text-8xl font-bold leading-tight mb-3" style={{ animationDelay: '0ms', animationFillMode: 'both' }}>
                        {currentAgent?.name}
                      </h1>
                      <h2 className="text-2xl font-medium text-white-900 animate-fade-in-up" style={{ animationDelay: '100ms', animationFillMode: 'both' }}>
                        {isGuestMode
                          ? `Welcome, ${guestName}!`
                          : 'How can I help you today?'}
                      </h2>
                      <p className="text-white-600 animate-fade-in-up" style={{ animationDelay: '200ms', animationFillMode: 'both' }}>
                        I'm an AI agent. I'm here to help with various task!
                      </p>
                      <p className="text-white-600 animate-fade-in-up" style={{ animationDelay: '300ms', animationFillMode: 'both' }}>
                        {currentAgent?.video_text ===
                          'This is Static Description' ||
                        agentData?.video_text === 'This is Static Description'
                          ? ''
                          : currentAgent?.video_text}
                      </p>

                      {/* Security trust indicator — HARTOS privacy disclosure */}
                      <p className="text-gray-400 text-xs flex items-center justify-center gap-1.5 animate-fade-in-up"
                         style={{ animationDelay: '250ms', animationFillMode: 'both', opacity: 0.7 }}
                         title="Conversations improve your AI locally on this device. No single entity owns or controls the intelligence. You decide what is shared. End-to-end encrypted, local-first architecture per HARTOS constitutional rules.">
                        <span className="inline-flex items-center justify-center w-3.5 h-3.5 rounded-full text-white text-[8px] font-bold"
                              style={{ background: 'linear-gradient(135deg, #2ECC71, #A8E6CF)' }}>{'\u2713'}</span>
                        Encrypted &middot; AI learns locally &middot; No single entity controls the model
                      </p>

                      {/* Starter prompt chips */}
                      <div className="flex flex-wrap justify-center gap-2 animate-fade-in-up" style={{ animationDelay: '350ms', animationFillMode: 'both' }}>
                        {['Create an agent for me', 'What can you help me with?', 'Run a thought experiment', 'Help me learn something new'].map((prompt) => (
                          <button
                            key={prompt}
                            onClick={() => setInputMessage(prompt)}
                            className="btn-feedback px-4 py-2 text-sm rounded-full border transition-all duration-200 hover:scale-105 active:scale-95"
                            style={{
                              borderColor: 'rgba(108,99,255,0.3)',
                              background: 'rgba(108,99,255,0.08)',
                              color: '#9B94FF',
                            }}
                          >
                            {prompt}
                          </button>
                        ))}
                      </div>

                      {!isAuthenticated && (
                        <ul className="buy-button list-none mb-0 animate-fade-in-scale" style={{ animationDelay: '400ms', animationFillMode: 'both' }}>
                          <li className="inline mb-0">
                            <RouterLink
                              onClick={() => setIsModalOpen(true)}
                              className="py-[6px] px-4 inline-block text-sm text-center rounded transition-all duration-200 hover:scale-105 active:scale-95"
                              style={{
                                background:
                                  'linear-gradient(to right, #00e89d, #0078ff)',
                                borderColor: '#00f0c5',
                                color: '#FFFAE8',
                                cursor: 'pointer',
                              }}
                            >
                              Login
                            </RouterLink>
                          </li>
                          <span className="mx-4">OR</span>
                          <li className="inline mb-0 ps-1">
                            <RouterLink
                              onClick={() => {
                                const element = document.getElementById(
                                  'signup-section'
                                );
                                element?.scrollIntoView({behavior: 'smooth'});
                              }}
                              to="#signup-section"
                              className="py-[6px] px-4 inline-block text-sm text-center rounded text-white font-semibold"
                              style={{
                                background:
                                  'linear-gradient(to right, #00e89d, #0078ff)',
                                borderColor: '#FFFAE8',
                                cursor: 'pointer',
                                transition: 'background-color 0.3s ease',
                              }}
                            >
                              Signup
                            </RouterLink>
                          </li>
                        </ul>
                      )}
                    </div>
                    )}
                  </div>
                </>
              ) : (
                <ChatMessageList
                  // The newest CHAT_WINDOW messages and any drawn above them (chatWindowStart);
                  // its indexes are into that part, so its setter and the typing index are too.
                  messages={shownMessages}
                  setMessages={chatFrom > 0 ? setShownMessages : setMessages}
                  isRequestInFlight={isRequestInFlight}
                  currentThinkingId={currentThinkingId}
                  animatingMessageIndex={animatingMessageIndex === null ? null : animatingMessageIndex - chatFrom}
                  duration={duration}
                  typingHold={typingHold}
                  onTyped={followTyping}
                  isTextMode={isTextMode}
                  videoUrl={liveFace ? liveFace.url : videoUrl}
                  idleVideoUrl={idleVideoUrl}
                  progress={progress}
                  messagesEndRef={messagesEndRef}
                  onPdfClick={handlePdfClick}
                  onImageClick={handleImageClick}
                  onImgError={handleImgError}
                  onRetryMessage={handleRetryMessage}
                  onDeleteMessage={handleDeleteMessage}
                  setCodeContent={setCodeContent}
                  onExecutePlan={handleExecutePlan}
                  onSetupLlm={handleSetupLlm}
                  onConfigureLlm={handleConfigureLlm}
                  latestThinkingText={latestThinkingText}
                  showThinkingTraces={showThinkingTraces}
                  askStates={askStates}
                />
              )}
            </div>
          </div>

          {/* In-progress / capability cards sit at the BOTTOM of the chat
              column (above the input bar), consistent with conversations and
              the other cards. Still global + state-driven (NOT in the per-agent
              message stream) so it survives agent morphing. */}
          <LlmUpgradeCard
            card={versionUpgrade}
            onUpgrade={handleUpgradeLlm}
            onDismiss={handleDismissUpgrade}
          />

          <ChatInputBar
            liveHeard={liveHeard}
            messageQueue={messageQueue}
            setMessageQueue={setMessageQueue}
            editingQueueId={editingQueueId}
            setEditingQueueId={setEditingQueueId}
            pdfFile={pdfFile}
            userImage={userImage}
            showAgentMentionList={showAgentMentionList}
            setShowAgentMentionList={setShowAgentMentionList}
            allAgents={allAgents}
            mentionFilter={mentionFilter}
            setMentionFilter={setMentionFilter}
            inputMessage={inputMessage}
            setInputMessage={setInputMessage}
            isAuthenticated={isAuthenticated}
            loading={loading}
            ttsEnabled={ttsEnabled}
            setTtsEnabled={setTtsEnabled}
            isRecording={isRecording}
            textareaRef={textareaRef}
            handleRemovePdf={handleRemovePdf}
            handleRemoveImage={handleRemoveImage}
            selectMentionedAgent={selectMentionedAgent}
            handleFocus={handleFocus}
            handleBlur={handleBlur}
            handleKeyPress={handleKeyPress}
            handleSend={handleSend}
            handleStart={handleStart}
            handleStop={handleStop}
            handleImageSelect={handleImageSelect}
            handlePdfSelect={handlePdfSelect}
            setIsModalOpen={setIsModalOpen}
            onClipboardPaste={handleClipboardPaste}
            onCameraCapture={handleCameraCapture}
            onMemoryOpen={() => setMemoryPanelOpen(true)}
            showThinkingTraces={showThinkingTraces}
            onToggleShowThinkingTraces={toggleShowThinkingTraces}
            cameraOn={cameraOn}
            onToggleCamera={handleToggleCamera}
          />
          {/* The one sign-in modal.  It lived inside the empty-chat welcome
              card, so with restored history "Please login to talk to agent"
              opened nothing. */}
          {!isAuthenticated && (
            <OtpAuthModal
              isOpen={isModalOpen}
              onClose={() => setIsModalOpen(false)}
              message={sessionExpiredMessage}
              forceGuestMode={isLocalRoute}
            />
          )}
        </div>
      </div>
      {!isAuthenticated && (
        <React.Suspense
          fallback={
            <div className="text-white text-center p-8">Loading...</div>
          }
        >
          <NewHome />
        </React.Suspense>
      )}

      {showAgentsOverlay && (
        <Agents
          isOverlay={true}
          onClose={() => setShowAgentsOverlay(false)}
          onAgentSelect={handleAgentSelect}
          predefinedAgents={allAgents}
        />
      )}
      {showCreateAgentForm && (
        <CreateAgentForm
          onClose={() => setShowCreateAgentForm(false)}
          onSubmit={handleCreateAgentClick}
          userId={decryptedUserId}
        />
      )}
      {secretRequest && (
        <SecureInputModal
          secretRequest={secretRequest}
          onClose={() => setSecretRequest(null)}
        />
      )}

      {/* ── Top-right toolbar: hidden when embedded in AgentChatPage ──
          In pywebview frameless mode, portal into NunbaTitleBar's right slot;
          in browser mode (titlebarSlot === null) render inline at top-1 right-2. */}
      {!embeddedMode && (() => {
        // Display-mode (Audio Only / Video / Text) control. In FRAMELESS desktop
        // mode it renders in the page BODY at top-right, just BELOW the window
        // min/max/close buttons (see the separate block in the returned fragment)
        // — the placement it had before the frameless titlebar shipped, which the
        // user asked to restore — rather than crammed into the 32px titlebar row.
        // In BROWSER mode (no titlebar) it stays inline in the toolbar's
        // top-right cluster exactly as before.
        const modeSelect = (
          <select
            value={mediaMode}
            onChange={(e) => changeMediaMode(e.target.value)}
            aria-label="Display mode"
            className="bg-gray-800 text-white border border-gray-600 rounded-lg px-2 py-1 text-xs focus:outline-none focus:ring-1 focus:ring-blue-500 hover:bg-gray-700 transition-colors cursor-pointer flex-shrink-0"
          >
            <option value="audio" className="bg-gray-800 text-white">Audio Only</option>
            <option value="video" className="bg-gray-800 text-white">Video Mode</option>
            <option value="text" className="bg-gray-800 text-white">Text Mode</option>
          </select>
        );
        const toolbar = <div className={titlebarSlot ? "flex items-center gap-1.5 flex-wrap justify-end" : "absolute top-1 right-2 z-50 flex items-center gap-1.5 flex-wrap justify-end"}>
        {/* Install / Launch Companion buttons removed 2026-04-28:
            Nunba IS the companion app — pointing users to a separate
            "HevolveAI Agent Companion .exe" or `hevolveai://` launcher
            from inside Nunba (or from cloud Hevolve, which now points
            people at Nunba directly) is misleading.  Cloud-side desktop
            app discovery now flows through the Nunba downloads page. */}

        {/* Intelligence preference toggle + backend health */}
        <div className="flex items-center gap-1.5 flex-shrink-0">
          <div className="flex items-center gap-0.5 bg-gray-800 rounded-full p-0.5 border border-gray-700">
            {intelligencePreference === 'auto' && (
              <span
                className="w-2 h-2 rounded-full ml-1 flex-shrink-0"
                style={{
                  backgroundColor:
                    backendHealth === 'healthy' ? '#2ECC71' :
                    backendHealth === 'degraded' ? '#F39C12' :
                    navigator.onLine ? '#F39C12' : '#E74C3C',
                }}
                title={
                  backendHealth === 'healthy' ? 'Local AI active' :
                  backendHealth === 'degraded' ? 'No local model — using cloud' :
                  navigator.onLine ? 'Local offline — using cloud' : 'No connection available'
                }
              />
            )}
            {['local_only', 'auto', 'hive_preferred'].map((mode) => (
              <button
                key={mode}
                onClick={() => {
                  setIntelligencePreference(mode);
                  localStorage.setItem('intelligence_preference', mode);
                }}
                className={`btn-feedback px-2 py-0.5 text-[10px] rounded-full transition-all duration-200 whitespace-nowrap ${
                  intelligencePreference === mode
                    ? 'bg-gray-600 text-white'
                    : 'text-gray-400 hover:text-gray-200'
                }`}
              >
                {mode === 'local_only' ? 'Local' : mode === 'auto' ? 'Hybrid' : 'Hive'}
              </button>
            ))}
          </div>
        </div>

        {/* Display-mode select — visible in BOTH portrait and landscape
            (previously gated on `screenWidth >= 768`, which hid it entirely in
            portrait).  Inline here ONLY in browser mode; in frameless desktop
            mode it renders below the titlebar via the fragment block below, so
            it sits under the window buttons instead of inside the titlebar. */}
        {!titlebarSlot && modeSelect}

        {/* Creation/Review Mode Animation */}
        {currentAgent?.agent_status && currentAgent.agent_status !== 'completed' && (
          <div className="flex items-center gap-1">
            {currentAgent.autonomous_creation && (
              <div className="flex items-center gap-1 px-2 py-1 bg-gray-800 bg-opacity-80 rounded-lg">
                <div className="animate-spin w-3 h-3 border-2 border-green-500 border-t-transparent rounded-full" />
                <span className="text-green-400 text-xs whitespace-nowrap">
                  {currentAgent.agent_status === 'Creation Mode' ? 'Gathering...' :
                   currentAgent.agent_status === 'Review Mode' ? 'Reviewing...' :
                   currentAgent.agent_status === 'Evaluation Mode' ? 'Evaluating...' :
                   'Auto-creating...'}
                </span>
              </div>
            )}
            <div className="relative w-10 h-10">
              <Lottie
                animationData={creationModeAnimation}
                loop={true}
                autoplay={true}
                className="w-10 h-10"
                title={`Agent ${currentAgent.agent_status}`}
              />
              <span className="absolute inset-0 flex items-center justify-center text-white text-[6px] font-medium pointer-events-none">
                {currentAgent.agent_status === 'Creation Mode' ? 'Creating' :
                 currentAgent.agent_status === 'Review Mode' ? 'Reviewing' :
                 currentAgent.agent_status === 'Evaluation Mode' ? 'Evaluating' :
                 currentAgent.agent_status === 'Reuse Mode' ? 'Ready' : 'Processing'}
              </span>
            </div>
          </div>
        )}

        {/* Companion status icon removed 2026-05-15: Nunba IS the
            companion, so a green-dot "Connected"/red-dot "Disconnected"
            badge is always self-referential and noisy.  isRunning is
            still read by the cloud-creds POST useEffect upstream
            (Demopage.js:1924) — keeping that gate, just dropping the
            on-screen indicator. */}
      </div>;
        return (
          <>
            {titlebarSlot
              ? (chatActive ? createPortal(toolbar, titlebarSlot) : null)
              : toolbar}
            {/* Frameless desktop: the Audio/Video/Text selector sits at the
                top-right of the page BODY, just under the window min/max/close
                buttons.  The titlebar reserves the top 32px via html padding, so
                `absolute top-1 right-2` here lands right below it — the position
                this control had before the frameless titlebar shipped. */}
            {titlebarSlot && (
              <div className="absolute top-1 right-2 z-50 flex justify-end">
                {modeSelect}
              </div>
            )}
          </>
        );
      })()}

      {/* Agent UI Overlay — notifications only in the main window: every card a
          person answers is a message in its agent's chat, another agent's card
          a notification with Open (cardsInChat; owner 2026-11-23 "the question
          shd be part of chat", 2026-12-01 "all the questions shd be part of the
          agent chat ... not floating on top of app"). */}
      <AgentOverlay
        navigate={navigate}
        cardsInChat
        chatAsks={currentAgent?.prompt_id != null && currentAgent?.prompt_id !== ''
          ? {promptId: String(currentAgent.prompt_id), userId: String(effectiveUserId || '')}
          : null}
        onChatAsk={handleChatAsk}
        askIdsToCheck={askIdsToCheck}
        onInlineChatCard={(card) => {
          // One row per card (by msg_id): sent again, it reopens its row.
          // Whether the chat follows is chatEnd's (an open card counts).
          setMessages((prev) => chatMessagesAfterCard(prev, card));
        }}
      />
    </>
  );
};

export default ChatInterface;
