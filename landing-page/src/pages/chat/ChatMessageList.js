/* eslint-disable no-unused-vars, react-hooks/exhaustive-deps */
import TypeWriterForSubtitle, {closeTypedMarks} from './TypeWriterSubtitle';

import hourglassAnimation from '../../assets/hourglass-lottie.json';
import {OverlayContent, askClosedText, closedWithAnswer, dismissAskEverywhere} from '../../components/AgentOverlay/AgentOverlay';
import RelativeTime from '../../components/Common/RelativeTime';
import ErrorBoundary from '../../components/shared/ErrorBoundary';
import {CONSENT_ANSWER_TYPES, answerCoversAsk} from '../../constants/consentAsks';
import realtimeService from '../../services/realtimeService';
import {isReplyMessage} from '../../utils/chatRetry';
import {timeOf} from '../../utils/mergeRestoredMessages';
import {formatTier} from '../../utils/tier';

import Lottie from 'lottie-react';
import {FileText} from 'lucide-react';
import Markdown from 'markdown-to-jsx';
import React, {useState, useEffect, useRef} from 'react';


// Markdown renderer for assistant replies — the model emits standard
// Markdown (**bold**, _italic_, lists, code fences, links).  Without
// this, the bubble shows literal asterisks and underscores instead
// of formatted text.  ``markdown-to-jsx`` is already in the bundle
// (``pages/blogs/Markdown.js``) and sanitizes by default — no
// new dependency, no XSS risk from raw HTML.  ``forceBlock`` keeps
// paragraph wrapping consistent with the prior ``<div>`` layout so
// the bubble height doesn't visually shift.
export const ASSISTANT_MD_OPTS = {
  forceBlock: true,
  // Tags in a reply are shown as text, never made into elements (owner 18 Dec: "escape").  A reply
  // that carried leaked tool syntax, drawn while it typed ('...</parameter>\n<param'), became a
  // `param` holding a `param`; React's #137 took the whole page down.
  disableParsingRawHTML: true,
  overrides: {
    a: {
      props: {
        target: '_blank',
        rel: 'noopener noreferrer',
        className: 'underline',
      },
    },
    code: {props: {className: 'px-1 py-0.5 rounded bg-white/10 text-xs'}},
    pre: {props: {className: 'p-2 my-2 rounded bg-black/20 overflow-x-auto text-xs'}},
    ul: {props: {className: 'list-disc pl-5 my-2 space-y-1'}},
    ol: {props: {className: 'list-decimal pl-5 my-2 space-y-1'}},
    h1: {props: {className: 'text-base font-semibold mt-2 mb-1'}},
    h2: {props: {className: 'text-sm font-semibold mt-2 mb-1'}},
    h3: {props: {className: 'text-sm font-semibold mt-2 mb-1'}},
  },
};


// PERF-6 (audit #568): markdown-to-jsx re-parses the content string on EVERY
// render.  Demopage re-renders this whole list on every SSE token, so without
// memoization all n assistant bubbles re-parse their Markdown each token — yet
// only the last (growing) bubble's content actually changes.  React.memo keyed
// on the `content` string lets prior bubbles skip the re-parse entirely (the
// dominant streaming cost).  ONE canonical assistant-markdown renderer — both
// branches below use it (no parallel <Markdown> for assistant content).
// Owner 18 Dec: "escape and make em not crash when cant render".  Every row of the chat sits in the shared
// ErrorBoundary, not only a reply's text (audit 18 Dec: the card rows were left out): a card that cannot draw
// (a plan step whose description came as an object, a field of the wrong shape) shows the message's own words,
// and the rows around it and the page stay.  `row` is what the row's branch drew, keyed as before.  Rows are
// keyed by their place (plan-card-<index>), so the boundary is reset by its message (rv_d1df F1): a healthy
// message that moves into a broken one's place draws as itself.
const drawSafely = (message, row) => (row ? (
  <ErrorBoundary key={row.key} resetKey={message} variant="silent" fallback={typeof message.content === 'string'
    ? <div className="whitespace-pre-wrap">{message.content}</div> : null}>
    {row}
  </ErrorBoundary>
) : row);

const AssistantMarkdown = React.memo(function AssistantMarkdown({content}) {
  // A reply that cannot be drawn shows its own words as plain text; the page and the other
  // messages stay (owner 18 Dec: "make em not crash when cant render").
  return (
    <ErrorBoundary variant="silent" fallback={<span className="whitespace-pre-wrap">{content || ''}</span>}>
      <Markdown options={ASSISTANT_MD_OPTS}>{content || ''}</Markdown>
    </ErrorBoundary>
  );
});

// What a reply's typewriter has typed so far, drawn as a finished reply is (#194); the whole
// line as written, its marks untouched (rv_194c N5: a closing "_" was cut off).
const drawTyped = (typed, whole) => <AssistantMarkdown content={whole ? typed : closeTypedMarks(typed)} />;



// Timestamp format — ported from Hevolve.ai ConversationHistoryPanel.js
function formatTimestamp(ts) {
  if (!ts) return '';
  const d = new Date(ts);
  const now = new Date();
  const diffMs = now - d;
  const diffMin = Math.floor(diffMs / 60000);
  if (diffMin < 1) return 'just now';
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  return d.toLocaleDateString(undefined, {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'});
}
import ThinkingProcessContainer from './ThinkingProcessContainer';
import WorkflowFlowchart from './WorkflowFlowchart';
import SetupProgressCard from './SetupProgressCard';

const THINKING_VERBS = [
  'Analyzing',
  'Understanding',
  'Reasoning',
  'Composing',
  'Evaluating',
  'Exploring',
  'Connecting',
  'Synthesizing',
  'Reflecting',
  'Processing',
  'Interpreting',
  'Considering',
];

// Hevolve brand palette — sampled from the in-app Lottie animations
// (hourglass-lottie.json #0197F7 + #FF0000) plus the secondary trio
// (#00E89D / #6C63FF) already used across pricing CTAs and Demopage
// accents.  Combined as a 3-stop cycle (skipping the bright red, which
// is too jarring for inline body text) so the gradient drifts smoothly
// across the visible characters without strobing.
const HEVOLVE_GRADIENT = 'linear-gradient(90deg, #0197F7 0%, #00E89D 33%, #6C63FF 66%, #0197F7 100%)';

/** Cycles through generic verbs unless overrideText (server-emitted stage)
 * is provided.  When server has real status text ("Searching your message
 * history…", "Preparing tools…"), use it directly and stop cycling.
 *
 * Colour treatment:
 *   - Text is rendered with the Hevolve gradient as `background-clip: text`.
 *     The gradient slowly drifts (background-position animation) so even
 *     idle "Analyzing..." text breathes between the brand colours.
 *   - On every fresh text change a `key` remount restarts both:
 *       1. The drift animation (gradient sweep) — sharp restart, no jump.
 *       2. A brief 600ms "highlight" overlay that boosts saturation, then
 *          fades back to the steady-state gradient.
 *     The combination produces a "light up on new word" feel without
 *     being epileptic on rapid trace bursts.
 */
function CyclingVerb({overrideText}) {
  const [idx, setIdx] = useState(0);
  useEffect(() => {
    if (overrideText) return;
    const id = setInterval(
      () => setIdx((i) => (i + 1) % THINKING_VERBS.length),
      2000
    );
    return () => clearInterval(id);
  }, [overrideText]);
  const text = overrideText || `${THINKING_VERBS[idx]}...`;
  return (
    <span
      key={text}
      className="inline-block text-xs font-medium truncate max-w-[60vw]"
      style={{
        backgroundImage: HEVOLVE_GRADIENT,
        backgroundSize: '300% 100%',
        backgroundClip: 'text',
        WebkitBackgroundClip: 'text',
        WebkitTextFillColor: 'transparent',
        color: 'transparent',
        // Two animations layered: gradient drift (steady) +
        // verbFadeSwap (existing vertical fade-in on remount).
        // hevolveTextDrift runs at 6s linear infinite so the colour
        // story is calm; verbFadeSwap is the per-change pulse.
        animation:
          'hevolveTextDrift 6s linear infinite, verbFadeSwap 600ms ease-out',
        // Smooth interpolation back to steady when the next text
        // arrives — covers any transient style mismatch.
        transition: 'filter 400ms ease, opacity 400ms ease',
        filter: 'saturate(1.2)',
      }}
    >
      {text}
    </span>
  );
}

/** Elapsed-time counter that ticks every 1s while active.  Format scales:
 * "5s" → "42s" → "1m 12s" → "1h 5m 30s".  Resets cleanly on next request. */
function ElapsedTimer({active}) {
  const [elapsed, setElapsed] = useState(0);
  const startRef = useRef(null);
  useEffect(() => {
    if (active) {
      startRef.current = Date.now();
      setElapsed(0);
      const id = setInterval(
        () => setElapsed(Date.now() - startRef.current),
        1000
      );
      return () => clearInterval(id);
    }
    startRef.current = null;
  }, [active]);
  if (!active) return null;
  const s = Math.floor(elapsed / 1000);
  const m = Math.floor(s / 60);
  const h = Math.floor(m / 60);
  const txt = h > 0
    ? `${h}h ${m % 60}m`
    : m > 0
    ? `${m}m ${s % 60}s`
    : `${s}s`;
  return (
    <span className="ml-auto text-xs text-gray-400 font-mono">⏱ {txt}</span>
  );
}

/**
 * ChatMessageList renders the scrollable list of chat messages.
 *
 * Extracted from Demopage.js to keep the main component focused on
 * orchestration logic rather than presentation.
 *
 * Props:
 *  - messages           Array of message objects
 *  - setMessages        State setter (needed for thinking-container toggles)
 *  - isRequestInFlight  Whether an HTTP request is currently pending
 *  - currentThinkingId  ID of the active thinking process (hides loading dots)
 *  - animatingMessageIndex  Index of the message currently animating (typewriter)
 *  - duration           Duration for the typewriter animation
 *  - isTextMode         Whether the chat is in text-only mode (no avatar video)
 *  - videoUrl           Current video URL (used for idle detection)
 *  - idleVideoUrl       The idle-loop video URL
 *  - progress           PDF upload progress percentage
 *  - messagesEndRef     Ref attached to the scroll-anchor div
 *  - onPdfClick         Callback when user clicks "View Uploaded PDF"
 *  - onImageClick       Callback when user clicks an uploaded image thumbnail
 *  - onImgError         Callback for broken image fallback
 *  - onRetryMessage     Callback to retry a failed message
 *  - onDeleteMessage    Callback to delete/cancel a message
 *  - setCodeContent     Callback to display code in the code viewer
 */
// An agent's card as a message in this chat (AgentOverlay hands it over with
// cardsInChat; owner 2026-12-01: cards live in the chat, not over it).  Drawn
// by the overlay's own renderer.  Its state is the row's (`cardState`, saved
// with the chat, so a reload keeps it: rv_36c0 on 17a3d4e2, F2):
//  - 'done': answered (a consent granted or declined, a decision, a form or
//    files sent, a post confirmed: the card's close says so, ANSWERED), or
//    a consent answered anywhere; it says so instead of offering its buttons.
//  - 'put_off': closed with no answer ("Not now", Cancel, the close).  It is
//    not "Answered here." (F1): the agent asking again reopens this row
//    (AgentOverlay.chatMessagesAfterCard).
function InlineAgentCard({message, setMessages}) {
  const component = message.component;
  const state = message.cardState;
  const setState = (next) => {
    if (!setMessages) return;
    setMessages((prev) => prev.map((m) => (m === message ? {...m, cardState: next} : m)));
  };
  // A consent card answered anywhere (another device, or words in the chat:
  // hevolve-66e6's #20-E) closes here too, on the overlay's own rule
  // (constants/consentAsks.answerCoversAsk over the consent answer events).
  // Only what this page answered says "Answered here." (rv_36c0 on 48e50aab,
  // F1): one answered on another device, or covered by a revoke, is closed.
  useEffect(() => {
    if (state === 'done' || state === 'elsewhere' || !component
        || component.type !== 'consent.request') return undefined;
    const offs = CONSENT_ANSWER_TYPES.map((t) => realtimeService.on(t, (answer) => {
      if (answerCoversAsk(answer, component)) setState('elsewhere');
    }));
    return () => offs.forEach((off) => { if (typeof off === 'function') off(); });
  }, [component, state]);
  // Put off on any surface (HARTOS ask.later, owner 2026-12-10: "Later means
  // at all places"): this row is put off too, as its own "Not now" does, and
  // HARTOS sending the ask again when the period ends opens it again
  // (AgentOverlay.chatMessagesAfterCard).  An agent's ask is named by its
  // ask_id, a consent ask by its row id (request_id).
  useEffect(() => {
    if (state || !component) return undefined;
    const id = component.ask_id || component.request_id;
    if (!id) return undefined;
    const off = realtimeService.on('ask.later', (later) => {
      if (later && later.ask_id === id) setState('put_off');
    });
    return () => { if (typeof off === 'function') off(); };
  }, [component, state]);
  if (state === 'done' || state === 'elsewhere') {
    return (
      <div data-testid="chat-card-done" style={{opacity: 0.75}}>
        {component.title ? `${component.title}: ` : ''}
        {askClosedText(state === 'done' ? 'here' : 'elsewhere')}
      </div>
    );
  }
  if (state === 'put_off') {
    return (
      <div data-testid="chat-card-put-off" style={{opacity: 0.6}}>
        {component.title ? `${component.title}: ` : ''}Put off. It comes back here when asked again.
      </div>
    );
  }
  return (
    <OverlayContent data={component} inChat
      onDismiss={(how) => setState(closedWithAnswer(how) ? 'done' : 'put_off')} />
  );
}

// Whether a message is drawn above the conversation, not in its place: the
// setup progress cards (why: the draw order in ChatMessageList below).
// Demopage's chat follow skips them too (chatEnd, #82/#111).
export const drawnAbove = (message) => message.type === 'setup_progress';

const ChatMessageList = ({
  messages,
  setMessages,
  isRequestInFlight,
  currentThinkingId,
  animatingMessageIndex,
  duration,
  // How far the voiced reply being said may type now, {text, upTo} (Demopage typeWithClip, #194).
  typingHold = null,
  // The typed line grew (#258): Demopage's chat follows it down when the reader is at the end.
  onTyped,
  isTextMode,
  videoUrl,
  idleVideoUrl,
  progress,
  messagesEndRef,
  onPdfClick,
  onImageClick,
  onImgError,
  onRetryMessage,
  onDeleteMessage,
  setCodeContent,
  onExecutePlan,
  onSetupLlm,
  onConfigureLlm,
  // #508 — server-emitted dynamic stage text (latest priority=49 'Thinking'
  // event text, ~6 words).  Substituted into the CyclingVerb spinner so
  // the user sees real status ("Searching your message history…") instead
  // of generic cycling verbs.  Empty/undefined falls back to the cycle.
  latestThinkingText,
  // #508 — when false, hide the collapsible <ThinkingProcessContainer>
  // entirely (the spinner row's CyclingVerb is the sole status surface).
  // Default true preserves today's UX.
  showThinkingTraces = true,
  // The open agent's asks shown in this chat: ask_id -> {state, card}
  // (Demopage, from AgentOverlay onChatAsk).
  askStates = null,
}) => {
  const isIdleVideo = (url) => url === idleVideoUrl;
  // Replies so far.  The hourglass row compares it across a request to tell
  // a request that got its reply from one that ended without one.
  const replyCount = messages.filter(isReplyMessage).length;
  // Setup cards (engine installs, model downloads) report the app's setup,
  // not this conversation.  Each is a message: a new one is added at the end
  // and every open one is carried to the end of the next agent's chat, so
  // they piled up under the newest reply (owner 2026-11-17: "lots of cards
  // are spamming the bottom of conversation, why are they not at the top?").
  // They are drawn above the conversation, in their own order; every other
  // message keeps its place.  Each keeps its own index: dismiss and the
  // other handlers find a message by it.
  // Only progress cards move.  The local LLM setup card (llm_setup_card) is
  // also a setup card to the history merge (isSetupCard), but when /chat has
  // no local LLM it IS the answer to the newest question: Demopage adds it
  // with the reply text and adds no other reply.  Moved up, the answer and
  // its Auto Setup button sat above the whole history and the last thing on
  // screen was the person's own question (review of da19a7f9).  It stays
  // under its question.  (drawnAbove, above the component.)
  const indexed = messages.map((message, index) => [message, index]);
  const drawOrder = [
    ...indexed.filter(([message]) => drawnAbove(message)),
    ...indexed.filter(([message]) => !drawnAbove(message)),
  ];

  return (
    // #268: a word too long for a line (a speech decode loop) wraps rather than running past the
    // chat's edge, where the chat column (min-w-0) would cut it off.  break-words, not anywhere:
    // anywhere also narrows table columns until short words split (rv_L1211 F2).
    <div className="w-full px-3 py-4 space-y-6 break-words" role="log" aria-live="polite"
      aria-label="Chat messages">
      {drawOrder.map(([message, index]) => drawSafely(message, (() => {
        if (message.type === 'thinking_container') {
          if (!showThinkingTraces) return null;  // #508 — toggle OFF: hide collapsible
          return (
            <ThinkingProcessContainer
              key={`thinking-container-${message.id}-${index}`}
              thinkingMessages={message.thinkingSteps}
              isMainExpanded={message.isMainExpanded}
              isContainerCompleted={message.isCompleted}
              hideTimer={isRequestInFlight}  // #508 — hourglass row owns the live timer while in-flight
              onToggleMain={() => {
                setMessages((prev) =>
                  prev.map((msg, msgIndex) =>
                    msgIndex === index
                      ? {
                          ...msg,
                          isMainExpanded: !msg.isMainExpanded,
                        }
                      : msg
                  )
                );
              }}
              onToggleIndividual={(stepId) => {
                setMessages((prev) =>
                  prev.map((msg, msgIndex) =>
                    msgIndex === index
                      ? {
                          ...msg,
                          thinkingSteps: msg.thinkingSteps.map((step) =>
                            step.id === stepId
                              ? {
                                  ...step,
                                  isExpanded: !step.isExpanded,
                                }
                              : step
                          ),
                        }
                      : msg
                  )
                );
              }}
            />
          );
        }

        if (message.type === 'workflow_flowchart' && message.recipe) {
          return (
            <WorkflowFlowchart
              key={`flowchart-${message.promptId || index}`}
              recipe={message.recipe}
            />
          );
        }

        if (message.type === 'setup_progress') {
          // Soft-delete: a dismissed card stays in the messages array
          // (so chat-sync replicas, history, and any future "undo"
          // affordance still see the record) but renders nothing.  We
          // check once here rather than inside SetupProgressCard so the
          // dismissed bubble doesn't claim layout space.  Rendering
          // nothing here is also what sends React down its keyed path,
          // so the key below must be unique per card.
          if (message.dismissed) {
            return null;
          }
          // Retry / Switch-engine handlers POST to the TTS handshake
          // API; success fires a fresh tts_handshake SSE which the
          // Demopage listener grafts back onto this card by engine.
          const handleRetry = async () => {
            try {
              await fetch('/api/tts/handshake/retry', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                  engine: message.handshake?.engine,
                  lang: message.handshake?.lang,
                }),
              });
            } catch (e) {
              console.warn('[handshake] retry failed', e);
            }
          };
          const handleSwitchEngine = async (engine) => {
            try {
              await fetch('/api/tts/handshake/switch', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                  engine,
                  lang: message.handshake?.lang,
                }),
              });
            } catch (e) {
              console.warn('[handshake] switch failed', e);
            }
          };
          // Soft-dismiss: flip ``dismissed:true`` on this message in
          // place so the next render skips it.  The setup_progress
          // SSE listener in Demopage looks the message up by jobType,
          // so a dismissed record can still be re-located if a fresh
          // event arrives — the user can resurrect the card by
          // triggering another setup run.
          const handleDismiss = () => {
            setMessages((prev) => prev.map((m, i) => (
              i === index ? { ...m, dismissed: true } : m
            )));
          };
          return (
            <SetupProgressCard
              // One key per card, and the same key for as long as the card
              // exists.  A restored chat can hold several cards of one job
              // (the owner's held 18 for 'tts'), and two children with one
              // key made React add the cards to the page again on every
              // render: 27 cards in state, 521 on the page, and the chat
              // grew under the reader as they scrolled (2026-11-10).  The
              // card's creation time keeps the key when a message above is
              // deleted, where an index would remount the card and replay
              // its fade and auto-dismiss.  It is read in milliseconds
              // (timeOf): a live card holds a Date and its stored copy an
              // ISO string, and the restore merge, which also compares
              // times in milliseconds, keeps the stored copy.  (The merge's
              // own key reads a missing time as 0; timeOf gives null, and
              // the index then stands in until the chat's backfill stamps
              // the card.)
              // Measured 2026-11-10: 139 stored cards in 12 chats, none
              // without a timestamp and no two alike within a job.
              key={`setup-${message.jobType || ''}-${timeOf(message) ?? index}`}
              steps={message.steps || []}
              jobType={message.jobType || ''}
              isComplete={message.isComplete || false}
              handshake={message.handshake || { status: 'pending' }}
              onRetry={handleRetry}
              onSwitchEngine={handleSwitchEngine}
              onDismiss={handleDismiss}
              // Same field the chat bubbles use — Demopage stamps it when the
              // card is created and backfills any message missing one, and
              // both SSE update paths spread the existing message, so it
              // survives as FIRST appearance rather than latest touch.
              firstSeen={message.timestamp}
              // updatedAt is only present on cards that have received an
              // update this session; history-restored cards fall back to
              // firstSeen inside the card so they can still go stale.
              lastActivity={message.updatedAt || message.timestamp}
            />
          );
        }

        if (message.type === 'llm_setup_card' && message.setupCard) {
          const card = message.setupCard;
          const sizeMb = card.size_mb;
          const sizeLabel =
            sizeMb >= 1024
              ? `${(sizeMb / 1024).toFixed(1)} GB`
              : `${sizeMb} MB`;
          return (
            <div
              key={`llm-setup-${index}`}
              className="rounded-lg p-6 shadow-sm animate-slide-in-left"
              style={{
                maxWidth: '100%',
                backgroundColor: '#1a2332',
                color: '#FFFFFF',
                border: '1px solid #6C63FF',
              }}
            >
              <div className="flex items-center gap-2 mb-3">
                <span
                  style={{
                    color: '#6C63FF',
                    fontWeight: 'bold',
                    fontSize: '1.1em',
                  }}
                >
                  Local LLM Setup
                </span>
                <span
                  className="text-xs px-2 py-0.5 rounded-full"
                  style={{
                    backgroundColor:
                      card.gpu_mode === 'GPU' ? '#4CAF5033' : '#FF980033',
                    color: card.gpu_mode === 'GPU' ? '#4CAF50' : '#FF9800',
                  }}
                >
                  {card.gpu_mode}
                </span>
              </div>
              {message.content && (
                <p className="text-sm text-gray-300 mb-3">{message.content}</p>
              )}
              <div className="text-sm space-y-1 mb-4" style={{color: '#ccc'}}>
                <div>
                  <strong>Model:</strong> {card.model_name}
                </div>
                <div>
                  <strong>Size:</strong> {sizeLabel}
                </div>
                <div>
                  <strong>Details:</strong> {card.description}
                </div>
              </div>
              <div className="flex gap-3">
                <button
                  onClick={() => onSetupLlm?.(card)}
                  disabled={isRequestInFlight}
                  className="btn-feedback px-4 py-2 rounded-lg text-sm font-semibold transition-colors"
                  style={{
                    backgroundColor: isRequestInFlight ? '#4a4a4a' : '#6C63FF',
                    color: '#fff',
                    cursor: isRequestInFlight ? 'not-allowed' : 'pointer',
                  }}
                >
                  {isRequestInFlight ? 'Setting up...' : 'Auto Setup'}
                </button>
                <button
                  onClick={() => onConfigureLlm?.()}
                  className="btn-feedback px-4 py-2 rounded-lg text-sm font-semibold transition-colors"
                  style={{
                    backgroundColor: 'transparent',
                    color: '#999',
                    border: '1px solid #555',
                    cursor: 'pointer',
                  }}
                >
                  I'll Configure
                </button>
              </div>
            </div>
          );
        }

        if (message.type === 'plan_card' && message.plan) {
          const plan = message.plan;
          return (
            <div
              key={`plan-card-${index}`}
              className="rounded-lg p-6 shadow-sm animate-slide-in-left"
              style={{
                maxWidth: '100%',
                backgroundColor: '#1a2332',
                color: '#FFFFFF',
                border: '1px solid #6C63FF',
              }}
            >
              <div className="flex items-center gap-2 mb-3">
                <span
                  style={{
                    color: '#6C63FF',
                    fontWeight: 'bold',
                    fontSize: '1.1em',
                  }}
                >
                  Proposed Plan
                </span>
                {plan.matched_agent_id && (
                  <span
                    className="text-xs px-2 py-0.5 rounded-full"
                    style={{backgroundColor: '#6C63FF33', color: '#6C63FF'}}
                  >
                    Agent matched
                  </span>
                )}
                {plan.requires_new_agent && (
                  <span
                    className="text-xs px-2 py-0.5 rounded-full"
                    style={{backgroundColor: '#FF6B6B33', color: '#FF6B6B'}}
                  >
                    New agent needed
                  </span>
                )}
              </div>
              {message.content && (
                <p className="text-sm text-gray-300 mb-3">{message.content}</p>
              )}
              <ol className="space-y-2 mb-4">
                {(plan.steps || []).map((step) => (
                  <li
                    key={step.step_num}
                    className="flex items-start gap-2 text-sm"
                  >
                    <span
                      className="flex-shrink-0 w-6 h-6 rounded-full flex items-center justify-center text-xs font-bold"
                      style={{backgroundColor: '#6C63FF', color: '#fff'}}
                    >
                      {step.step_num}
                    </span>
                    <span>{step.description}</span>
                  </li>
                ))}
              </ol>
              <div className="flex gap-3">
                <button
                  onClick={() => onExecutePlan?.(plan, message.prompt_id)}
                  disabled={isRequestInFlight}
                  className="btn-feedback px-4 py-2 rounded-lg text-sm font-semibold transition-colors"
                  style={{
                    backgroundColor: isRequestInFlight ? '#4a4a4a' : '#6C63FF',
                    color: '#fff',
                    cursor: isRequestInFlight ? 'not-allowed' : 'pointer',
                  }}
                >
                  {isRequestInFlight ? 'Executing...' : 'Execute Plan'}
                </button>
                <button
                  onClick={() => {
                    // Remove the plan card and let user rephrase
                    setMessages((prev) => prev.filter((_, i) => i !== index));
                  }}
                  className="btn-feedback px-4 py-2 rounded-lg text-sm font-semibold transition-colors"
                  style={{
                    backgroundColor: 'transparent',
                    color: '#999',
                    border: '1px solid #555',
                    cursor: 'pointer',
                  }}
                >
                  Modify
                </button>
              </div>
            </div>
          );
        }

        if (message.type === 'agent_ask') {
          // The open agent's own question, as its message in this chat
          // (AgentOverlay chatAsks).  Answered through the card's own door;
          // its open state is HARTOS's, never this history's: while it is
          // open here the live card is shown, else how it closed.
          const live = askStates && askStates[message.askId];
          const open = live && live.state === 'open' && live.card;
          const question = (open ? live.card : message.component) || {};
          return (
            <div
              key={`agent-ask-${message.askId || index}`}
              data-testid="chat-ask"
              data-ask-state={open ? 'open' : (message.closed || (live && live.state) || 'checking')}
              className="rounded-lg p-6 shadow-sm animate-slide-in-left"
              style={{maxWidth: '100%', backgroundColor: '#212A31', color: '#FFFFFF'}}
            >
              {open ? (
                <div style={{position: 'relative'}}>
                  {/* The card's own X: dismisses the ask everywhere, as her. */}
                  <button
                    type="button"
                    aria-label="Dismiss"
                    onClick={() => dismissAskEverywhere(message.askId)}
                    style={{position: 'absolute', top: -12, right: -12, background: 'none', border: 'none',
                            color: 'rgba(255,255,255,0.5)', cursor: 'pointer', fontSize: 16, lineHeight: 1}}
                  >
                    ×
                  </button>
                  {/* Answered through the card's own door; no Later in the chat. */}
                  <OverlayContent data={live.card} onDismiss={() => {}} inChat />
                </div>
              ) : (
                <>
                  {question.title && <div style={{fontWeight: 600, marginBottom: 4}}>{question.title}</div>}
                  <div style={{opacity: 0.75}}>
                    {askClosedText(message.closed || (live && live.state))}
                  </div>
                </>
              )}
            </div>
          );
        }

        if (message.type === 'agent_ui' && message.component) {
          // An agent's card for this chat: AgentOverlay forwards product_card,
          // cart, checkout and comparison cards here and Demopage appends each
          // as {type: 'agent_ui', component}.  The overlay's own renderer
          // draws it, so the chat shows the same card the overlay does.
          return (
            <div
              key={`agent-ui-${index}`}
              className="rounded-lg p-6 shadow-sm animate-slide-in-left"
              style={{maxWidth: '100%', backgroundColor: '#212A31', color: '#FFFFFF'}}
            >
              <InlineAgentCard message={message} setMessages={setMessages} />
            </div>
          );
        }

        return (
          <div key={index}>
            <div
              className={`rounded-lg p-6 shadow-sm overflow-visible ${message.type === 'user' ? 'animate-slide-in-right' : 'animate-slide-in-left'}`}
              style={{
                maxWidth: '100%',
                backgroundColor:
                  message.type === 'user' ? '#EFEAAA' : '#212A31',
                color: message.type === 'user' ? '#000000' : '#FFFFFF',
                animationDelay: `${Math.min(index * 30, 300)}ms`,
                animationFillMode: 'both',
              }}
            >
              <div className="flex-1 space-y-4">
                <div
                  className={
                    message.type === 'user'
                      ? 'text-black font-bold'
                      : 'text-white'
                  }
                >
                  {message.type === 'user' && (
                    <div className="space-y-2">
                      <div>{message.content}</div>

                      {message.pdf && (
                        <div className="flex flex-col gap-2 mt-2">
                          <div className="flex items-center gap-2">
                            <FileText className="w-5 h-5 text-gray-500" />
                            <span className="text-sm text-gray-700">
                              Understanding the Content: {progress}%
                            </span>
                          </div>

                          <div className="w-full h-4 bg-gray-200 rounded-full overflow-hidden">
                            <div
                              className="h-full bg-blue-600 transition-all duration-300 ease-out rounded-full"
                              style={{
                                width: `${Math.min(
                                  100,
                                  Math.max(0, progress)
                                )}%`,
                              }}
                            />
                          </div>

                          <button
                            onClick={() => onPdfClick(message.pdf)}
                            className="btn-feedback text-blue-600 hover:text-blue-800 underline flex items-center gap-2"
                          >
                            <FileText className="w-5 h-5" />
                            View Uploaded PDF
                          </button>
                        </div>
                      )}

                      {message.image && (
                        <div className="mt-2">
                          <img
                            src={message.image}
                            alt="Uploaded"
                            className="w-16 h-16 rounded-lg shadow-md cursor-pointer"
                            onClick={() => onImageClick(message.image)}
                            onError={onImgError}
                          />
                        </div>
                      )}
                      {/* Timestamp — parity with the assistant bubble below.
                          Same field (message.timestamp), same helper
                          (formatTimestamp).  Demopage backfills this on
                          every send (Demopage.js:1380) so the field is
                          reliably present. */}
                      {message.timestamp && (
                        // #223 — self-ticking timestamp so "just now" auto-
                        // advances to "1m ago" / "5m ago" while the bubble
                        // is visible.  Previously formatTimestamp was
                        // computed once at render; without the tick, labels
                        // froze until an unrelated re-render fired.
                        <RelativeTime
                          ts={message.timestamp}
                          className="text-xs mt-1"
                          style={{ color: 'rgba(0,0,0,0.55)', display: 'block' }}
                        />
                      )}
                    </div>
                  )}

                  {message.type === 'assistant' && (
                    <>
                      {isTextMode ? (
                        <div>
                          <AssistantMarkdown content={message.content} />
                        </div>
                      ) : animatingMessageIndex === index && duration > 0 ? (
                        // The typewriter counts raw chars; what it has typed is drawn with the
                        // reply's own formatting as it goes (#194, #39 walk: raw ** showed while
                        // the line typed), and the static branch takes over once it completes.
                        <TypeWriterForSubtitle
                          text={message.content}
                          duration={duration}
                          format={drawTyped}
                          // The line a voice is saying types with it over the idle clip too, never
                          // drawn whole before its voice (#194 review); any other line there shows whole.
                          isIdle={isIdleVideo(videoUrl)
                            && !(typingHold && typingHold.text === message.content)}
                          upTo={typingHold && typingHold.text === message.content
                            ? typingHold.upTo : undefined}
                          onGrow={onTyped}
                        />
                      ) : (
                        <div>
                          <AssistantMarkdown content={message.content} />
                        </div>
                      )}
                      {/* Intelligence source badge + timestamp.
                          servedBy/nodeTier come from /chat response_json
                          (Nunba routes/chatbot_routes.py:2693).  Fall back
                          to message.source so legacy buckets that didn't
                          plumb the new fields still render something. */}
                      {(() => {
                        const tier = formatTier(
                          message.servedBy ||
                            (message.source?.includes('local') ? 'local'
                              : message.source?.includes('cloud') ? 'cloud'
                              : message.source?.includes('hive') ? 'hive'
                              : 'local'),
                          message.nodeTier,
                        );
                        return (
                          <div className="flex items-center gap-2 mt-2 text-xs" style={{ color: 'rgba(255,255,255,0.45)' }}>
                            <div
                              className="flex items-center gap-1"
                              title={`${tier.label} · ${tier.sublabel}`}
                            >
                              <span
                                className="inline-block w-2 h-2 rounded-full"
                                style={{ backgroundColor: tier.color }}
                              />
                              <span>{tier.emoji} {tier.label}</span>
                            </div>
                            {message.timestamp && (
                              <>
                                <span>&middot;</span>
                                <RelativeTime ts={message.timestamp} />
                              </>
                            )}
                          </div>
                        );
                      })()}
                    </>
                  )}

                  {message.type === 'system' && (
                    <div className="text-center text-sm text-gray-400 italic">
                      {message.content}
                    </div>
                  )}
                </div>

                {message.code && (
                  <button
                    onClick={() => setCodeContent(message.code)}
                    className="btn-feedback bg-blue-500 text-white px-3 py-1 rounded-md"
                  >
                    Show Code
                  </button>
                )}
              </div>
            </div>

            {/* Message status — outside bubble */}
            {message.type === 'user' &&
              message.status &&
              message.status !== 'sent' && (
                <div className="mt-1 px-1" style={{maxWidth: '75%'}}>
                  <style>{`
                @keyframes sendDotPulse {
                  0%, 80%, 100% { opacity: 0.3; transform: scale(0.8); }
                  40% { opacity: 1; transform: scale(1.2); }
                }
                @keyframes retrySpinner { to { transform: rotate(360deg); } }
              `}</style>

                  {message.status === 'retrying' && (
                    <div
                      className="flex items-center gap-2 px-2 py-1.5 rounded-lg"
                      style={{
                        background: 'rgba(234, 179, 8, 0.08)',
                        border: '1px solid rgba(234, 179, 8, 0.15)',
                      }}
                    >
                      <span
                        className="inline-block w-3.5 h-3.5 rounded-full"
                        style={{
                          border: '2px solid #EAB308',
                          borderTopColor: 'transparent',
                          animation: 'retrySpinner 0.8s linear infinite',
                        }}
                      />
                      <span className="text-[11px] text-yellow-400/90 flex-1">
                        {message.error}
                      </span>
                      <button
                        onClick={(e) => {
                          e.stopPropagation();
                          onDeleteMessage(message.messageId);
                        }}
                        className="btn-feedback text-[11px] text-gray-500 hover:text-red-400 transition-colors font-medium"
                      >
                        Cancel
                      </button>
                    </div>
                  )}

                  {message.status === 'failed' && (
                    <div
                      className="flex items-center gap-2 px-2 py-1.5 rounded-lg"
                      style={{
                        background: 'rgba(239, 68, 68, 0.08)',
                        border: '1px solid rgba(239, 68, 68, 0.15)',
                      }}
                    >
                      <svg
                        width="14"
                        height="14"
                        viewBox="0 0 14 14"
                        className="text-red-400 flex-shrink-0"
                      >
                        <circle
                          cx="7"
                          cy="7"
                          r="6"
                          stroke="currentColor"
                          strokeWidth="1.5"
                          fill="none"
                        />
                        <path
                          d="M7 4v3.5M7 9.5v.01"
                          stroke="currentColor"
                          strokeWidth="1.5"
                          strokeLinecap="round"
                        />
                      </svg>
                      <span className="text-[11px] text-red-400/90 flex-1">
                        {message.error}
                      </span>
                      <button
                        onClick={(e) => {
                          e.stopPropagation();
                          onRetryMessage(message.messageId);
                        }}
                        className="btn-feedback text-[11px] font-semibold text-red-300 hover:text-white px-2 py-0.5 rounded-md transition-all"
                        style={{background: 'rgba(239, 68, 68, 0.2)'}}
                      >
                        Retry
                      </button>
                      <button
                        onClick={(e) => {
                          e.stopPropagation();
                          onDeleteMessage(message.messageId);
                        }}
                        className="btn-feedback text-[11px] text-gray-500 hover:text-red-400 transition-colors"
                      >
                        Delete
                      </button>
                    </div>
                  )}
                </div>
              )}
          </div>
        );
      })()))}

      <ThinkingHourglassRow
        isRequestInFlight={isRequestInFlight}
        latestThinkingText={latestThinkingText}
        replyCount={replyCount}
      />

      <div ref={messagesEndRef} />
    </div>
  );
};

// Compact human-readable formatter for the post-hoc "Thought for X"
// pill.  Sub-second → "Xms", under a minute → "X.Xs", longer → "Xm Ys".
// Keeps the standby pill short enough to sit comfortably on one row.
function formatThoughtMs(ms) {
  if (!ms || ms < 0) return '';
  const s = ms / 1000;
  if (s < 1) return `${Math.round(ms)}ms`;
  if (s < 60) return `${s.toFixed(1)}s`;
  const minutes = Math.floor(s / 60);
  const seconds = Math.round(s % 60);
  return `${minutes}m ${seconds}s`;
}

/** Hourglass row + Claude-Code-style standby pill.
 *
 * In-flight: Lottie + colour-cycling thinking text + ElapsedTimer.
 * Standby (post-request):  no Lottie, no animation — just
 *   "Thought for 4s" pill, matching Claude Code's silent end-state.
 *   Persists until the next request starts, then collapses.
 *   Only for a request that got its reply (replyCount grew while it was
 *   in flight).  One that ended without a reply shows nothing here; its
 *   reason is on the message.  Reported 2026-10-02: the pill showed with
 *   no reply.
 *
 * Implementation is kept INSIDE ChatMessageList.js so the existing prop
 * surface (isRequestInFlight, latestThinkingText) drives both states
 * without threading new props from Demopage (replyCount is counted from
 * `messages` above).  The total-elapsed capture is local: we observe the
 * in-flight transition and snapshot the duration on the trailing edge.
 */
function ThinkingHourglassRow({isRequestInFlight, latestThinkingText, replyCount}) {
  const [lastThoughtMs, setLastThoughtMs] = useState(0);
  const prevInFlightRef = useRef(false);
  const startMsRef = useRef(null);
  const startReplyCountRef = useRef(0);

  useEffect(() => {
    if (isRequestInFlight && !prevInFlightRef.current) {
      // false → true: new request starting, reset the standby pill.
      startMsRef.current = Date.now();
      startReplyCountRef.current = replyCount;
      setLastThoughtMs(0);
    } else if (!isRequestInFlight && prevInFlightRef.current) {
      // true → false: capture the duration, if the request got its reply.
      if (startMsRef.current && replyCount > startReplyCountRef.current) {
        setLastThoughtMs(Date.now() - startMsRef.current);
      }
      startMsRef.current = null;
    }
    prevInFlightRef.current = isRequestInFlight;
  }, [isRequestInFlight]);

  const showStandby = !isRequestInFlight && lastThoughtMs > 0;

  if (!isRequestInFlight && !showStandby) return null;

  return (
    <div className="flex items-center justify-start gap-2 py-2 px-1">
      <style>{`
        @keyframes verbFadeSwap {
          0%   { opacity: 0; transform: translateY(4px); }
          100% { opacity: 1; transform: translateY(0); }
        }
        @keyframes hevolveTextDrift {
          0%   { background-position: 0% 50%; }
          50%  { background-position: 100% 50%; }
          100% { background-position: 0% 50%; }
        }
        @keyframes hevolveStandbyFadeIn {
          0%   { opacity: 0; transform: translateY(2px); }
          100% { opacity: 1; transform: translateY(0); }
        }
      `}</style>
      {isRequestInFlight ? (
        <>
          <Lottie
            animationData={hourglassAnimation}
            loop
            style={{width: 24, height: 24}}
          />
          <CyclingVerb overrideText={latestThinkingText} />
          <ElapsedTimer active={isRequestInFlight} />
        </>
      ) : (
        // Standby pill — Claude Code shape: no animation, just the
        // post-hoc duration in subdued type.  Same row position so the
        // transition from in-flight → standby is a quiet swap rather
        // than a layout jump.
        <span
          className="text-[11px] text-gray-500 font-mono"
          style={{
            animation: 'hevolveStandbyFadeIn 280ms ease-out',
          }}
        >
          ✦ Thought for {formatThoughtMs(lastThoughtMs)}
        </span>
      )}
    </div>
  );
}

export default ChatMessageList;
