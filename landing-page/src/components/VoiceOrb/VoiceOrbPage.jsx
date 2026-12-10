
import { CHAT_ACTION_THINKING, CHAT_BUBBLE_PRIORITY } from '../../constants/chatBubble';
import { CONSENT_ANSWER_TYPES, answerCoversAsk, askerOf } from '../../constants/consentAsks';
import { steerError } from '../../constants/steerOutcome';
import useComputerActivity from '../../hooks/useComputerActivity';
import realtimeService from '../../services/realtimeService';
import { dashboardApi } from '../../services/socialApi';
import { COMPANION_CARD_RADIUS, COMPANION_GLASS_SURFACE } from '../../theme/hartGlass';
import { makeMsgId, rememberOwnTurn } from '../../utils/chatRetry';
import { ASK_LATER_MS, ConsentPromptOverlay, OverlayContent, isAgentQuestion, putOffEverywhere } from '../AgentOverlay/AgentOverlay';
import VoiceVisualizer from '../VoiceVisualizer';

import React, { useState, useEffect, useRef, useCallback } from 'react';

/**
 * VoiceOrbPage — the floating conversational presence, surfaced on every HART
 * surface from ONE place: rendered standalone (transparent) so the HART OS glass
 * shell can host it as an always-on-top floating iframe and the desktop
 * companion window can load it directly.
 *
 * Visualiser-first (admin-toggleable skin):
 *   - 'viz'       (default) -> the EXISTING <VoiceVisualizer/>, untouched.
 *   - 'character'           -> a minimal face that brightens while speaking.
 * Skin is read from localStorage 'hart_orb_skin' (written by the admin page),
 * and updates live via the cross-document `storage` event.
 *
 * Voice state: a passive presence must NOT open the mic itself (privacy +
 * double-mic), so the orb reflects the one real, cross-surface signal it
 * legitimately has — the agent SPEAKING, via the canonical realtimeService
 * 'tts' push (generated_audio_url). It does NOT play the audio (the chat
 * surface already does — playing it twice would echo); the clip's metadata
 * duration sizes the speaking window. A "listening" indicator would need a real
 * cross-surface broadcast that doesn't exist yet, so it is intentionally not
 * faked.
 *
 * Auto-hide: idle AND not speaking is "away"; any pointer interaction, or
 * speaking, brings it back.  In the HART OS shell "away" is a corner peek
 * (translate, taskbar-style).
 *
 * In the desktop companion window the page owns the presence and the window
 * follows it (on_companion_presence(state, shape), app.py):
 *   'hidden' -> idle: no window at all;
 *   'orb'    -> an agent is speaking (or just stopped): the window is cut to
 *               the orb's own rect, a floating disc and nothing else;
 *   'shown'  -> the owner reached for it (pointer / keys), or an agent is
 *               asking for consent: the whole card, with rounded corners.
 * Owner 2026-09-15: the floating window exists only while an agent wants to
 * talk, and morphs from the orb to the card on demand.  A HARTOS consent ask
 * (type 'consent.request' on the agent.ui.update channel) is an agent
 * wanting to talk, and the one thing an autonomous agent stops for (owner
 * (c): "if it is autonomous it shd auto ask"), so the page shows
 * AgentOverlay's own consent card in the orb's place and holds the window
 * open until it is answered.  Measured 2026-09-15: that card was mounted in
 * Demopage alone, so an ask reached the main window only, and the floating
 * window built for exactly this stayed hidden.  `shape` is the CSS
 * rect to keep (x, y, w, h, corner radius r, viewport vw/vh); the bridge
 * clips the window to it.  That clipping is the only way to get the look
 * here: measured that day with the install's own pywebview, a transparent
 * window is a transparent WebView2 over an OPAQUE form (the "see-through"
 * area painted Control grey or WebView2's #202020), so the page paints its
 * own opaque card and the window shape does the rest.  Also measured on
 * 89096d49: the corner peek (translate + scale(.5)) inside the 220x310
 * window read as an opaque black rectangle with the orb shrunk to a dot --
 * the visualiser measures its box with getBoundingClientRect, which includes
 * the ancestor scale, so every shrink re-measured smaller until the canvas
 * was 1px.  The companion never applies the peek transform.
 */
const SKIN_KEY = 'hart_orb_skin';
const IDLE_MS = 6000;
// The computer-use phases the owner has to SEE.  A run that is finished or
// idle is not one of them: this window is a live presence, not a run log.
// 'blocked' and 'failed' stay in because the card renders both (": needs
// attention" / ": step failed") and silently dropping them would hide a
// stuck agent.  ONE set, read by every presence decision below -- the two
// call sites used to disagree (strict `phase === 'executing'` in one, loose
// `Boolean(activity)` in the other), and the loose one opened the whole card
// for a run that had already ended.
const VISIBLE_RUN_PHASES = new Set(['executing', 'blocked', 'failed']);
// How long a reasoning line stays on the card after it arrives.  Traces come
// in bursts; without this the last line of a burst would vanish instantly and
// the card would flicker between text and no-text.
const TRACE_TTL_MS = 12000;
const ACCENT = '#6C63FF';
// The frosted card's look is NOT this file's to decide: blur, saturation,
// tint, border and shadow all come from src/theme/hartGlass, which mirrors
// HARTOS theme_service.py's emitted shell values, so the companion window,
// the agent overlay and the HART OS shell are one design rather than three
// that drift.  The corner radius is the ONE exception and is documented
// there: it is the rect the OS clips this window to (see shapeFor below),
// not just a CSS corner.

function readSkin() {
  try {
    return localStorage.getItem(SKIN_KEY) === 'character' ? 'character' : 'viz';
  } catch (e) {
    return 'viz';
  }
}

// True inside the pywebview companion window RIGHT NOW.
//
// The comment here used to claim pywebview puts `window.pywebview` on the
// document "at creation".  It does not, and believing it is what made the
// companion a black rectangle: the object is injected asynchronously and
// announced with 'pywebviewready', so this returns false for any render that
// happens first.  Treat it as a sample of a value that CHANGES, never as a
// constant to latch at mount -- see the `hosted` state below.
function inCompanion() {
  try {
    return !!window.pywebview;
  } catch (e) {
    return false;
  }
}

// Call a companion bridge method when running inside the pywebview companion
// window (desktop); a safe no-op everywhere else (HART OS shell / browser).
function companionApi(method, ...args) {
  try {
    const api = window.pywebview && window.pywebview.api;
    if (api && typeof api[method] === 'function') api[method](...args);
  } catch (e) {
    /* not in the pywebview companion — no-op */
  }
}

// Input types a person types into; the rest (buttons, boxes, sliders) never
// need the keys.
const NOT_TYPED_INPUTS = new Set(['button', 'checkbox', 'color', 'file', 'hidden',
  'image', 'radio', 'range', 'reset', 'submit']);

// Does this element take typed text (a text input, a textarea, an editable
// element)?  It decides when the floating window asks for the keys.
export function takesTyping(el) {
  if (!el || !el.tagName) return false;
  if (el.isContentEditable) return true;
  const tag = String(el.tagName).toUpperCase();
  if (tag === 'TEXTAREA') return true;
  return tag === 'INPUT' && !NOT_TYPED_INPUTS.has(String(el.type || 'text').toLowerCase());
}

// What an agent's question asks, for its card here: the first of its field
// labels, its reason and its title that holds a question mark (HARTOS sends
// no form or approval without one, person_ask._asks_its_question), else the
// first of them that says anything.
const QUESTION_MARK = /[?？؟;՞፧]/;
function questionText(card) {
  const fields = Array.isArray(card.fields) ? card.fields : [];
  const texts = [...fields.map((f) => f && f.label), card.description, card.title]
    .filter((t) => typeof t === 'string' && t.trim())
    .map((t) => t.trim());
  return texts.find((t) => QUESTION_MARK.test(t)) || texts[0] || '';
}

// The window shape for a presence state, in CSS px of this page.
//   'shown' -> the whole card with rounded corners;
//   'orb'   -> the circle inscribed in the orb's own box: the visualiser's
//              square canvas, else its root (the character face), else the
//              wrapper.  An unmeasurable box (0 size) falls back to the card
//              rather than to nothing.
function shapeFor(state, orbBox) {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const card = { x: 0, y: 0, w: vw, h: vh, r: COMPANION_CARD_RADIUS, vw, vh };
  if (state === 'shown') return card;
  if (state !== 'orb') return null;
  const box = orbBox && orbBox.current;
  const target = box && (box.querySelector('canvas') || box.firstElementChild || box);
  const r = target && target.getBoundingClientRect();
  if (!r || !(r.width > 0) || !(r.height > 0)) return card;
  const d = Math.min(r.width, r.height);
  return {
    x: r.left + (r.width - d) / 2, y: r.top + (r.height - d) / 2,
    w: d, h: d, r: d / 2, vw, vh,
  };
}

// Curious character SVG — eyes follow the cursor, mouth animates while the agent
// speaks, periodic blink. Ported from the desktop companion (nanba-companion.html)
// so the orb is the SINGLE source of the character; the static companion retires.
const CHAR_CSS = `
.hart-char { width: 104px; height: 124px; position: relative;
  animation: hartFloat 3s ease-in-out infinite;
  filter: drop-shadow(0 6px 16px rgba(108,99,255,0.35)); }
.hart-char .char-body { fill: url(#hartBodyGrad); }
.hart-char .char-eye { fill: #fff; }
.hart-char .char-pupil { fill: #1a1a2e; transition: cx .12s ease-out, cy .12s ease-out; }
.hart-char .char-highlight { fill: rgba(255,255,255,0.35); }
.hart-char .char-mouth { fill: none; stroke: #fff; stroke-width: 2; stroke-linecap: round; }
.hart-char .char-antenna { stroke: #9B94FF; stroke-width: 2.5; fill: none; stroke-linecap: round; }
.hart-char .char-antenna-tip { fill: #FF6B6B; }
.hart-char .char-cheek { fill: rgba(255,107,107,0.25); }
.hart-char .char-eyelid { fill: url(#hartBodyGrad); opacity: 0; }
.hart-char.blink .char-eyelid { animation: hartBlink .15s ease-in-out; }
.hart-char.speaking .char-mouth { animation: hartSpeak .25s ease-in-out infinite alternate; }
.hart-char.speaking .char-antenna-tip { animation: hartTip .6s ease-in-out infinite alternate; }
@keyframes hartFloat { 0%,100% { transform: translateY(0); } 50% { transform: translateY(-8px); } }
@keyframes hartBlink { 0%,100% { opacity: 0; } 40%,60% { opacity: 1; } }
@keyframes hartSpeak { 0% { d: path('M 32 72 Q 42 76 52 72'); } 100% { d: path('M 32 72 Q 42 82 52 72'); } }
@keyframes hartTip { 0% { r: 5; fill: #FF6B6B; } 100% { r: 7; fill: #6C63FF; } }
`;

function Character({ active }) {
  const rootRef = useRef(null);
  const pupilL = useRef(null);
  const pupilR = useRef(null);
  const [blink, setBlink] = useState(false);

  // Eyes follow the cursor. Listener is window-level because the orb container
  // is pointer-events:none (so it never blocks the desktop behind it).
  useEffect(() => {
    function onMove(e) {
      const el = rootRef.current;
      if (!el) return;
      const r = el.getBoundingClientRect();
      const dx = Math.max(-1, Math.min(1, (e.clientX - (r.left + r.width / 2)) / 90)) * 3;
      const dy = Math.max(-1, Math.min(1, (e.clientY - (r.top + r.height / 2)) / 120)) * 2;
      if (pupilL.current) { pupilL.current.setAttribute('cx', 30 + dx); pupilL.current.setAttribute('cy', 50 + dy); }
      if (pupilR.current) { pupilR.current.setAttribute('cx', 54 + dx); pupilR.current.setAttribute('cy', 50 + dy); }
    }
    window.addEventListener('mousemove', onMove);
    return () => window.removeEventListener('mousemove', onMove);
  }, []);

  // Periodic blink (3–7s).
  useEffect(() => {
    let t;
    const loop = () => {
      setBlink(true);
      setTimeout(() => setBlink(false), 200);
      t = setTimeout(loop, 3000 + Math.random() * 4000);
    };
    t = setTimeout(loop, 2000);
    return () => clearTimeout(t);
  }, []);

  return (
    <>
      <style>{CHAR_CSS}</style>
      <div
        ref={rootRef}
        className={'hart-char' + (active ? ' speaking' : '') + (blink ? ' blink' : '')}
        aria-label="HART voice"
      >
        <svg viewBox="0 0 84 100" xmlns="http://www.w3.org/2000/svg">
          <defs>
            <linearGradient id="hartBodyGrad" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0%" stopColor={ACCENT} />
              <stop offset="100%" stopColor="#9B94FF" />
            </linearGradient>
          </defs>
          <path className="char-antenna" d="M 42 22 Q 42 5 54 2" />
          <circle className="char-antenna-tip" cx="54" cy="2" r="5" />
          <ellipse className="char-body" cx="42" cy="58" rx="36" ry="38" />
          <ellipse className="char-cheek" cx="18" cy="62" rx="8" ry="5" />
          <ellipse className="char-cheek" cx="66" cy="62" rx="8" ry="5" />
          <ellipse className="char-eye" cx="30" cy="50" rx="9" ry="11" />
          <circle className="char-pupil" ref={pupilL} cx="30" cy="50" r="4.5" />
          <circle className="char-highlight" cx="33" cy="46" r="2" />
          <ellipse className="char-eyelid" cx="30" cy="50" rx="9" ry="11" />
          <ellipse className="char-eye" cx="54" cy="50" rx="9" ry="11" />
          <circle className="char-pupil" ref={pupilR} cx="54" cy="50" r="4.5" />
          <circle className="char-highlight" cx="57" cy="46" r="2" />
          <ellipse className="char-eyelid" cx="54" cy="50" rx="9" ry="11" />
          <path className="char-mouth" d="M 32 72 Q 42 78 52 72" />
        </svg>
      </div>
    </>
  );
}

// Quick-prompt input bar.  Guidance to a live run: dashboardApi.steer (the
// one steering client).  An ordinary prompt: the pywebview bridge
// (window.pywebview.api.on_companion_prompt, so the main app owns the /chat
// dispatch), else POST /chat (browser/debug).
function InputBar({liveRun}) {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [reply, setReply] = useState('');
  const replyTimer = useRef(null);

  const showReply = useCallback((msg) => {
    setReply(msg);
    if (replyTimer.current) clearTimeout(replyTimer.current);
    if (msg) replyTimer.current = setTimeout(() => setReply(''), 9000);
  }, []);

  const submit = useCallback(async () => {
    const t = text.trim();
    if (!t || busy) return;
    setBusy(true);
    showReply('Thinking…');
    try {
      let answer;
      const api = window.pywebview && window.pywebview.api;
      // Guidance is routed to the run only while useComputerActivity says
      // it is still live; afterwards the bar is an ordinary quick prompt.
      const context = liveRun ? {
        agent_id: liveRun.agent_id,
        prompt_id: liveRun.prompt_id,
        task_id: liveRun.task_id,
        priority: 'high',
        user_priority: true,
      } : {
        priority: 'high',
        user_priority: true,
      };
      if (context && context.agent_id) {
        // Guidance to a live run goes through the ONE steering client, in
        // the companion window too: it carries the signed-in token, which
        // is who HARTOS judges (may_steer).  The pywebview bridge would be
        // a second, tokenless client (review of e6e806bf).  A failure is
        // worded as its outcome (steerError), once.
        answer = await dashboardApi.steer(context.agent_id, 'inject', {
          instruction: t, actor_id: 'companion', priority: 'high', user_priority: true,
        }).then(
          (d) => (d?.success ? 'Guidance sent to the active HART.' : steerError(d)),
          (e) => steerError(e),
        );
      } else {
        // A quick prompt is a turn of this desktop.  Its id is minted and
        // recorded as the page's own sends are (utils/chatRetry, as the
        // Social panel's send does) and goes with it, so the reply's voice
        // plays on this desktop (utils/ttsGuards.shouldPlayPushedClip: only
        // the device used speaks a turn).  This window plays no audio; the
        // main window reads the record from the list of turns sent that both
        // windows share (one WebView2 profile, one origin).  Sent with no id, the
        // server minted one no window knew and the turn went silent.
        const requestId = makeMsgId();
        rememberOwnTurn(requestId);
        if (api && api.on_companion_prompt) {
          answer = await api.on_companion_prompt(t, {...context, request_id: requestId});
        } else {
          const r = await fetch('/chat', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
              text: t, request_id: requestId, source: 'companion_input_bar',
              priority: 'high', user_priority: true,
            }),
          });
          const d = await r.json().catch(() => null);
          answer = (d && (d.response || d.message || d.text)) || 'OK';
        }
      }
      showReply(typeof answer === 'string' && answer ? answer : 'Done');
      setText('');
    } catch (e) {
      showReply('Could not reach the agent.');
    } finally {
      setBusy(false);
    }
  }, [text, busy, showReply, liveRun]);

  useEffect(
    () => () => { if (replyTimer.current) clearTimeout(replyTimer.current); },
    [],
  );

  return (
    <div style={{width: '100%', maxWidth: 220, WebkitAppRegion: 'no-drag'}}>
      {reply ? (
        <div
          style={{
            margin: '0 auto 8px',
            maxWidth: 200,
            padding: '8px 12px',
            background: 'rgba(15,14,23,0.92)',
            border: '1px solid rgba(108,99,255,0.5)',
            borderRadius: 12,
            color: '#e8e8e8',
            fontSize: 12,
            lineHeight: 1.4,
            textAlign: 'center',
            maxHeight: 120,
            overflow: 'auto',
          }}
        >
          {reply}
        </div>
      ) : null}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 4,
          background: 'rgba(15,14,23,0.88)',
          border: '1px solid rgba(108,99,255,0.45)',
          borderRadius: 18,
          padding: '4px 6px 4px 10px',
          boxShadow: '0 4px 12px rgba(0,0,0,0.25)',
        }}
      >
        <input
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Ask HART…"
          aria-label="Quick prompt"
          maxLength={500}
          disabled={busy}
          style={{
            flex: 1,
            minWidth: 0,
            background: 'transparent',
            border: 0,
            outline: 'none',
            color: '#e8e8e8',
            fontSize: 11,
            padding: '4px 0',
          }}
        />
        <button className="btn-feedback"
          type="submit"
          disabled={busy}
          aria-label="Send prompt"
          style={{
            width: 22,
            height: 22,
            border: 0,
            borderRadius: '50%',
            background: 'linear-gradient(135deg, #6C63FF, #9B94FF)',
            color: '#fff',
            fontSize: 12,
            cursor: busy ? 'default' : 'pointer',
            opacity: busy ? 0.4 : 1,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
          }}
        >
          &#10148;
        </button>
      </form>
    </div>
  );
}

export default function VoiceOrbPage() {
  const [skin, setSkin] = useState(readSkin);
  const [speaking, setSpeaking] = useState(false);
  // STATE, not a first-render ref.  pywebview injects `window.pywebview`
  // asynchronously and announces it with 'pywebviewready' -- this file already
  // listened for that event to re-send presence, so the late arrival was known.
  // A ref read once at mount is false forever whenever React wins that race,
  // and three things then break off the one value: the glass shell falls back
  // to transparent (so the window's own black background is the whole card),
  // `shellPeek` turns the BROWSER corner-peek transform on inside the
  // companion (which clips the quick-prompt pill off the right edge), and the
  // presence effect early-returns so on_companion_presence is never called.
  // Measured on the install 2026-09-21; pinned by
  // src/__tests__/components/VoiceOrbLateHost.test.jsx.
  const [hosted, setHosted] = useState(inCompanion);
  // Hosted: born away (no window) until an agent speaks or the owner acts.
  const [presence, setPresence] = useState(inCompanion() ? 'hidden' : 'shown');
  const speakTimer = useRef(null);
  const lastInteract = useRef(inCompanion() ? 0 : Date.now());
  // A card the owner put away by hand (Later, an answer here, Open, a consent
  // answer) is the owner letting the window go, not reaching for it.  Owner,
  // 2026-12-01: "a later in floatig window is not immediatly dismissing
  // despite there is no active voice or thinking text if the card is the last
  // question for the user".  The press that put the card away had counted as
  // reaching (IDLE_MS), and every move of the pointer still on the window
  // renewed it.  So putting a card away ends the reach, and pointer moves do
  // not start a new one until the owner presses or types again, or the
  // pointer leaves the window.
  const reachEnded = useRef(false);
  const endReach = useCallback(() => {
    reachEnded.current = true;
    lastInteract.current = 0;
  }, []);
  // When the agent last stopped speaking: the orb lingers one idle window
  // after a clip so consecutive sentences do not blink the window.
  const lastSpoke = useRef(0);
  // Adopt the companion the moment pywebview shows up.  One writer for
  // `hosted`: this effect, whether the bridge was already there at mount, or
  // landed between first render and this effect, or announces itself later.
  useEffect(() => {
    if (hosted) return undefined;
    const adopt = () => {
      setHosted(true);
      // In the companion the window is born idle-hidden.  The browser seed
      // above (Date.now()) would otherwise read as "just interacted" and hold
      // the card open for one IDLE_MS after adoption.
      lastInteract.current = 0;
      // Same reason, same state: the seed above is 'shown' whenever pywebview
      // was absent at first render.  Left alone, the first presence sent to
      // the bridge is 'shown' and the born-hidden window appears on its
      // loading frame (measured 2026-10-02, 13:09 launch).  decide() takes
      // over from here within a second.
      setPresence('hidden');
    };
    if (inCompanion()) { adopt(); return undefined; }
    window.addEventListener('pywebviewready', adopt);
    return () => window.removeEventListener('pywebviewready', adopt);
  }, [hosted]);
  const orbBox = useRef(null);
  // HARTOS consent asks waiting for the owner, oldest first; one card at a
  // time.  Keyed by msg_id while on screen, the way AgentOverlay does it: a
  // gate that waits re-sends the same ask every 3 s, and after "Not now" it
  // may show again.
  const [asks, setAsks] = useState([]);
  // An agent's questions waiting for their person (HARTOS person_ask, the
  // kinds a chat answers: isAgentQuestion), oldest first, one card at a time
  // after any consent ask.  Owner 2026-11-25 (design_1125 A): asked here
  // "just like how we used to ask consent earlier", while Nunba is not in
  // front (the host hides this window over it, desktop/main_page_presence.py).
  // Keyed by ask_id; ask.answered from any surface takes one away.
  const [questions, setQuestions] = useState([]);
  // Questions put off (Later here or on any surface): ask_id -> the timer
  // that brings the question back when the Later ends, as the main window's
  // does.
  const laterRef = useRef(new Map());
  const questionsRef = useRef(questions);
  questionsRef.current = questions;
  // Hold question `q` off this window for `ms`, then show it again unless it
  // was answered or closed anywhere meanwhile (ask.answered clears the timer).
  const holdQuestion = useCallback((q, ms) => {
    const later = laterRef.current;
    setQuestions((prev) => prev.filter((x) => x.ask_id !== q.ask_id));
    clearTimeout(later.get(q.ask_id));
    later.set(q.ask_id, setTimeout(() => {
      later.delete(q.ask_id);
      setQuestions((prev) => (prev.some((x) => x.ask_id === q.ask_id) ? prev : [...prev, q]));
    }, Math.max(0, ms)));
  }, []);
  const asking = asks.length > 0 || questions.length > 0;
  // The computer-use projection, reduced by the ONE hook NunbaChat also
  // reads: the card and the guidance route can never disagree.
  const {activity: computerActivity, liveRun} = useComputerActivity();
  const [indicatorStep, setIndicatorStep] = useState(null);
  // The model's live reasoning, off the SAME chat envelope the main window
  // renders as Thought-process Steps.  The owner asked for the floating
  // window to show what the agent is thinking while it works, not only that
  // it is working; the traces were already on the wire and nothing here read
  // them.  `{text, at}` so the TTL can expire a stale line.
  const [trace, setTrace] = useState(null);

  // ONE predicate for "a computer-use run the owner should be seeing".  See
  // VISIBLE_RUN_PHASES: the presence decision below used to test mere
  // truthiness of the activity object while this line tested the phase, so a
  // finished run still forced the card open.
  const computerBusy = VISIBLE_RUN_PHASES.has(computerActivity?.phase);

  const active = speaking || computerBusy || Boolean(indicatorStep);

  // Canonical bridge listener for live indicator commentary.  Whether the
  // main window is in front is the host's gate, not this page's
  // (desktop/main_page_presence.py).
  useEffect(() => {
    const onIndicatorStep = (text) => {
      setIndicatorStep(text ? String(text).trim() : null);
    };

    window.__onIndicatorStep = onIndicatorStep;
    if (!window.companionAPI) window.companionAPI = {};
    window.companionAPI.setIndicatorStep = onIndicatorStep;

    return () => {
      delete window.__onIndicatorStep;
      if (window.companionAPI) {
        delete window.companionAPI.setIndicatorStep;
      }
    };
  }, []);

  useEffect(() => {
    const later = laterRef.current;
    function onAgentUi(payload) {
      if (!payload) return;
      if (payload.type === 'consent.request') {
        setAsks((prev) => (payload.msg_id && prev.some((a) => a.msg_id === payload.msg_id)
          ? prev : [...prev, payload]));
        return;
      }
      // The same question sent again (a reconnect's drain) shows once, and
      // one put off with Later stays put off.
      if (!isAgentQuestion(payload) || later.has(payload.ask_id)) return;
      setQuestions((prev) => (prev.some((q) => q.ask_id === payload.ask_id)
        ? prev : [...prev, payload]));
    }
    // An agent's question answered or closed on any surface: HARTOS sends
    // ask.answered with its id (person_ask), and it leaves here too, put off
    // or not.
    function onQuestionClosed(closed) {
      const askId = closed && closed.ask_id;
      if (!askId) return;
      clearTimeout(later.get(askId));
      later.delete(askId);
      setQuestions((prev) => prev.filter((q) => q.ask_id !== askId));
    }
    // Answered on any surface (the main window, another device, a network
    // guest): HARTOS broadcasts the answer to every device of the user, and
    // the asks it covers leave here too (constants/consentAsks).
    function onAnswer(answer) {
      setAsks((prev) => prev.filter((a) => !answerCoversAsk(answer, a)));
    }
    // Put off on any surface (HARTOS ask.later {ask_id, until}; owner
    // 2026-12-10: "Later means at all places"): it leaves here until then.  A
    // consent ask (named by its row id, request_id) comes back when HARTOS
    // sends it again at the end; an agent's question comes back by itself too.
    function onPutOff(put) {
      const askId = put && put.ask_id;
      if (!askId) return;
      setAsks((prev) => prev.filter((a) => a.request_id !== askId));
      const q = questionsRef.current.find((x) => x.ask_id === askId);
      if (!q) return;
      const until = Number(put.until);
      holdQuestion(q, Number.isFinite(until) && until > 0 ? until - Date.now() : ASK_LATER_MS);
    }
    const unsubs = [
      realtimeService.on('agent.ui.update', onAgentUi),
      ...CONSENT_ANSWER_TYPES.map((t) => realtimeService.on(t, onAnswer)),
      realtimeService.on('ask.answered', onQuestionClosed),
      realtimeService.on('ask.later', onPutOff),
    ];
    return () => {
      unsubs.forEach((u) => u && u());
      later.forEach((timer) => clearTimeout(timer));
      later.clear();
    };
  }, [holdQuestion]);
  // The floating window takes the person's keys only while they type in it.
  // It is set never to take keys when it appears (it shows up while the
  // person works in another app), so a click gave its fields a caret while
  // every key went to that other app (owner 2026-11-29: "not able to inline
  // type answers within the floating window ... despite cursor blinks").
  // A text field taking focus asks the window for the keys (on_companion_keys:
  // app.py -> platform_utils.set_window_takes_keys).  Leaving it for anything
  // that is not a text field, the window losing focus, the window hiding, a
  // card closing under the cursor and the page going away give them back.
  // Tabbing from one field to the next sends nothing.
  const holdingKeys = useRef(false);
  const releaseKeys = useCallback(() => {
    if (!holdingKeys.current) return;
    holdingKeys.current = false;
    companionApi('on_companion_keys', false);
    // The field gives up its caret too.  Clicking back into a field that
    // still holds focus sends no focusin, so the keys would never be asked
    // for again; and a field clipped out of view (the orb) must not keep
    // taking keys.
    const el = document.activeElement;
    if (takesTyping(el) && typeof el.blur === 'function') el.blur();
  }, []);
  useEffect(() => {
    if (!hosted) return undefined;
    const onIn = (e) => {
      if (holdingKeys.current || !takesTyping(e.target)) return;
      holdingKeys.current = true;
      companionApi('on_companion_keys', true);
    };
    const onOut = (e) => { if (!takesTyping(e.relatedTarget)) releaseKeys(); };
    document.addEventListener('focusin', onIn);
    document.addEventListener('focusout', onOut);
    window.addEventListener('blur', releaseKeys);
    window.addEventListener('pagehide', releaseKeys);
    return () => {
      document.removeEventListener('focusin', onIn);
      document.removeEventListener('focusout', onOut);
      window.removeEventListener('blur', releaseKeys);
      window.removeEventListener('pagehide', releaseKeys);
      releaseKeys();
    };
  }, [hosted, releaseKeys]);
  // A card answered or closed while its field held the keys: the field is
  // gone, and a removed element sends no focusout.  The keys go back unless
  // the person is already typing in another field.
  const frontCard = (asks[0] && asks[0].msg_id) || (questions[0] && questions[0].ask_id) || null;
  useEffect(() => () => {
    setTimeout(() => {
      if (!takesTyping(document.activeElement)) releaseKeys();
    }, 0);
  }, [frontCard, releaseKeys]);
  // The window hid (the gate in app.py gives the keys back on every hide), or
  // it went to the orb: the window is cut to the orb's rect, so the card and
  // its field are out of view and keys typed now would land in a field the
  // person cannot see.  The orb only takes over after IDLE_MS with no key,
  // no pointer and no open card while an agent speaks: typing keeps the card
  // ('interacting' in decide() below), and so does a question waiting.
  useEffect(() => {
    if (presence === 'hidden' || presence === 'orb') releaseKeys();
  }, [presence, releaseKeys]);
  const answerAsk = useCallback(() => {
    endReach();
    setAsks((prev) => prev.slice(1));
  }, [endReach]);
  // An agent's question answered here (its card took the answer): it leaves
  // this window now; HARTOS's ask.answered drops it everywhere else.
  const settleQuestion = useCallback((q) => {
    endReach();
    setQuestions((prev) => prev.filter((x) => x.ask_id !== q.ask_id));
  }, [endReach]);
  // Open: the main window comes forward on the asking agent's chat, where the
  // question is (app.py on_companion_open_ask; the page's useOpenAgentChat).
  // A second way to answer it; this window lets it go.
  const openQuestion = useCallback((q) => {
    endReach();
    setQuestions((prev) => prev.filter((x) => x.ask_id !== q.ask_id));
    companionApi('on_companion_open_ask', q.prompt_id, q.ask_id, q.agent_name);
  }, [endReach]);
  // Later: off this window now and off every other surface (putOffEverywhere),
  // back after ASK_LATER_MS unless it is answered anywhere meanwhile.  The
  // question stays open.
  const putOffQuestion = useCallback((q) => {
    endReach();
    holdQuestion(q, ASK_LATER_MS);
    putOffEverywhere(q);
  }, [endReach, holdQuestion]);

  // Skin follows the admin setting, live across documents.
  useEffect(() => {
    function onStorage(e) {
      if (e.key === SKIN_KEY) setSkin(readSkin());
    }
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);

  // Reflect agent speaking from the canonical 'tts' push WITHOUT playing audio.
  useEffect(() => {
    function onTts(data) {
      const url = data && (data.generated_audio_url || data.audio_url);
      if (!url) return;
      setSpeaking(true);
      if (speakTimer.current) clearTimeout(speakTimer.current);
      // Probe duration silently (metadata only) so the speaking window matches
      // the clip; never call play() here (the chat surface owns playback).
      const probe = new Audio();
      probe.preload = 'metadata';
      const finish = (secs) => {
        speakTimer.current = setTimeout(() => {
          lastSpoke.current = Date.now();
          setSpeaking(false);
        }, (secs > 0 ? secs : 3) * 1000 + 250);
      };
      probe.onloadedmetadata = () => finish(isFinite(probe.duration) ? probe.duration : 3);
      probe.onerror = () => finish(3);
      try { probe.src = url; } catch (e) { finish(3); }
    }
    realtimeService.on('tts', onTts);
    return () => {
      realtimeService.off('tts', onTts);
      if (speakTimer.current) clearTimeout(speakTimer.current);
    };
  }, []);

  // Live reasoning.  HARTOS publishes it on the chat envelope
  // (core.peer_link.crossbar_publish.publish_thinking_trace) with the
  // reserved priority and action='Thinking'; the main window's renderer keys
  // on the SAME two constants to build Thought-process Steps, so this reads
  // the canonical contract rather than sniffing message text.
  // action='Status' is canned pipeline progress ("analysing…") and is
  // deliberately NOT shown here -- the owner asked for the agent's thinking,
  // not the spinner's captions.
  useEffect(() => {
    function onChat(data) {
      if (!data) return;
      if (Number(data.priority) !== CHAT_BUBBLE_PRIORITY) return;
      if (data.action !== CHAT_ACTION_THINKING) return;
      const text = String(data.message || data.text || '').trim();
      if (!text) return;
      setTrace({text, at: Date.now()});
    }
    const unsub = realtimeService.on('chat.response', onChat);
    return () => { if (typeof unsub === 'function') unsub(); };
  }, []);

  // Presence: an ask waiting for the owner (consent, or an agent's
  // question), or the owner reaching for it, wins ('shown'), then the agent talking ('orb', lingering one idle window
  // past the clip), else idle ('hidden'). Decided on every change of
  // speaking or asking and once a second, like a taskbar's auto-hide.
  useEffect(() => {
    const decide = () => {
      const now = Date.now();
      // `computerBusy`, NOT Boolean(computerActivity): a run that has already
      // finished must not hold the card open.  That mismatch with `active`
      // (which always tested the phase) is what put the whole card on screen
      // outside the owner's rule -- show only while an agent is talking or a
      // computer-use step is live.
      // A fresh reasoning line is an agent talking, and the owner asked to
      // SEE it here: a trace that only set state while presence stayed
      // 'hidden' (or 'orb', which clips the card away) was a card nobody
      // could see.  Measured 2026-09-23 on the install: 182 chat.response
      // broadcasts in a day, ONE presence decision.  The card stays while
      // traces keep arriving and lets go TRACE_TTL_MS after the last one,
      // the same clock that clears the line itself below.
      const tracing = Boolean(trace) && now - trace.at < TRACE_TTL_MS;
      const interacting = asking || computerBusy || Boolean(indicatorStep) || tracing
        || now - lastInteract.current < IDLE_MS;
      const lingering = now - lastSpoke.current < IDLE_MS;
      const next = interacting ? 'shown' : (active || lingering) ? 'orb' : 'hidden';
      setPresence((prev) => (prev === next ? prev : next));
      // Expire a reasoning line the window has outlived, so the next time the
      // card opens it does not replay the last run's thinking.
      setTrace((prev) => (prev && now - prev.at > TRACE_TTL_MS ? null : prev));
    };
    // After a card was put away by hand (endReach) the pointer still on the
    // window is not reaching for it; a press or a key is.
    const wake = (ev) => {
      if (reachEnded.current && ev && (ev.type === 'mousemove' || ev.type === 'wheel')) return;
      reachEnded.current = false;
      lastInteract.current = Date.now();
      decide();
    };
    const left = () => { reachEnded.current = false; };
    const evs = ['mousemove', 'mousedown', 'keydown', 'touchstart', 'wheel'];
    evs.forEach((ev) => window.addEventListener(ev, wake, true));
    document.documentElement.addEventListener('mouseleave', left);
    decide();
    const id = setInterval(decide, 1000);
    return () => {
      evs.forEach((ev) => window.removeEventListener(ev, wake, true));
      document.documentElement.removeEventListener('mouseleave', left);
      clearInterval(id);
    };
    // `trace` belongs here: each line re-decides at once (so the window is
    // up for the FIRST line, not the next tick), and its expiry -- written
    // by decide() itself -- re-runs the decision that lets the window go.
  }, [active, asking, computerBusy, indicatorStep, trace]);

  // Hosted: the window follows the page's state and shape.  Sent on every
  // change, again at 'pywebviewready' (`.api` may not exist when the first
  // state is decided), and on resize (app.py sizes the window once loaded;
  // a shape mapped against the old size would be stale).
  useEffect(() => {
    if (!hosted) return undefined;
    const send = () => companionApi('on_companion_presence', presence, shapeFor(presence, orbBox));
    send();
    window.addEventListener('pywebviewready', send);
    window.addEventListener('resize', send);
    return () => {
      window.removeEventListener('pywebviewready', send);
      window.removeEventListener('resize', send);
    };
    // `hosted` belongs here.  It is the gate on the first line, and it starts
    // false whenever React mounts before pywebview injects.  Without it in the
    // deps the effect never re-runs on adoption -- `presence` has not changed
    // at that moment -- so the very first send is skipped and the window is
    // never told what to be.  Measured: presence calls 0 -> 1 on adoption.
  }, [presence, hosted]);

  // Idle = away.  The shell keeps the corner peek; the companion window
  // hides instead (see the module docstring for why a scaled peek cannot
  // live there).
  const peeked = presence === 'hidden';
  const shellPeek = peeked && !hosted;

  return (
    <div
      data-testid="voice-orb"
      data-skin={skin}
      data-active={active ? '1' : '0'}
      data-away={peeked ? '1' : '0'}
      data-presence={presence}
      style={{
        position: 'fixed', inset: 0,
        display: 'flex', flexDirection: 'column',
        alignItems: 'center', justifyContent: 'flex-end',
        padding: '0 10px 14px',
        // Translucent frosted glass shell with GPU blur — the ONE HART glass
        // (src/theme/hartGlass), so this window, the overlay cards and the
        // HART OS shell are the same surface.  Only when hosted: embedded in
        // a page the orb must stay a bare transparent presence.
        background: hosted ? COMPANION_GLASS_SURFACE.background : 'transparent',
        backdropFilter: hosted ? COMPANION_GLASS_SURFACE.backdropFilter : undefined,
        WebkitBackdropFilter: hosted ? COMPANION_GLASS_SURFACE.WebkitBackdropFilter : undefined,
        border: hosted ? COMPANION_GLASS_SURFACE.border : 'none',
        borderRadius: hosted ? COMPANION_GLASS_SURFACE.borderRadius : 0,
        boxShadow: hosted ? COMPANION_GLASS_SURFACE.boxShadow : 'none',
        // Drag the frameless companion window by the orb body; the input bar
        // opts out (no-drag, in InputBar) so it stays interactive.
        WebkitAppRegion: 'drag',
        transform: shellPeek ? 'translate(118px, 46px) scale(.5)' : undefined,
        opacity: shellPeek ? 0.4 : 1,
        transition: 'transform .45s cubic-bezier(.34,1.3,.64,1), opacity .45s ease',
        overflow: 'hidden',
      }}
    >
      {asks.length > 0 ? (
        // The ask in the orb's place: AgentOverlay's own card, answered
        // through the one consent API.  Scrolls inside the 220x310 card; the
        // buttons opt out of window drag so they take the click.
        <div
          data-testid="companion-consent"
          style={{
            flex: '1 1 auto', alignSelf: 'stretch', minHeight: 0,
            overflow: 'auto', color: '#fff', fontSize: 12,
            WebkitAppRegion: 'no-drag',
          }}
        >
          <ConsentPromptOverlay data={asks[0]} onDismiss={answerAsk} />
        </div>
      ) : questions.length > 0 ? (
        // An agent's question in the orb's place, answered HERE: the same
        // card the main window shows (AgentOverlay's OverlayContent: its
        // options, a typed answer, a form's fields, a file pick) through the
        // same answer door, with its own Later.  Open stays as a second way:
        // the main window comes forward on the agent's chat.  Owner,
        // 2026-11-27: "why are we showing open request instead of approve
        // deny or qa which can be directly answered in floating screen in
        // desktop, only in android we cannot directly show floating scren
        // isnt".  Scrolls inside the 220x310 card.
        <div
          data-testid="companion-question"
          style={{
            flex: '1 1 auto', alignSelf: 'stretch', minHeight: 0,
            display: 'flex', flexDirection: 'column',
            overflow: 'auto', color: '#fff', fontSize: 12, padding: '8px 6px',
            WebkitAppRegion: 'no-drag',
          }}
        >
          <div style={{fontSize: 11, fontWeight: 700, color: '#9B94FF', marginBottom: 4}}>
            {`${askerOf(questions[0])} asks`}
          </div>
          {!(questions[0].title || questions[0].description) && (
            <div style={{fontWeight: 500, color: '#F3F4F6', lineHeight: 1.35, marginBottom: 6}}>
              {questionText(questions[0])}
            </div>
          )}
          {/* inChat: the card leaves out its own Later; this window's row
              below has the one Later every kind of question gets. */}
          <OverlayContent
            data={questions[0]}
            onDismiss={() => settleQuestion(questions[0])}
            inChat
          />
          <div style={{display: 'flex', gap: 8, marginTop: 8}}>
            <button
              type="button"
              onClick={() => putOffQuestion(questions[0])}
              style={{
                flex: 1, padding: '5px 0', borderRadius: 10,
                border: '1px solid rgba(140, 130, 255, 0.45)', background: 'transparent',
                color: '#D6D2FF', fontSize: 12, cursor: 'pointer',
              }}
            >
              Later
            </button>
            <button
              type="button"
              onClick={() => openQuestion(questions[0])}
              style={{
                flex: 1, padding: '5px 0', borderRadius: 10,
                border: '1px solid rgba(140, 130, 255, 0.45)', background: 'transparent',
                color: '#D6D2FF', fontSize: 12, cursor: 'pointer',
              }}
            >
              Open in chat
            </button>
          </div>
        </div>
      ) : (
        <>
          {(computerBusy || indicatorStep || trace) && (
            <div
              onClick={() => companionApi('on_companion_click')}
              title="Open Nunba and view this agent run"
              style={{
                alignSelf: 'stretch', margin: '0 4px 6px', padding: '8px 10px',
                borderRadius: 12, color: '#fff', fontSize: 12, lineHeight: 1.35,
                background: (computerActivity?.phase === 'failed')
                  ? 'rgba(220, 38, 38, 0.75)'
                  : 'linear-gradient(135deg, rgba(30, 27, 55, 0.85) 0%, rgba(18, 16, 35, 0.92) 100%)',
                backdropFilter: 'blur(16px)',
                WebkitBackdropFilter: 'blur(16px)',
                border: '1px solid rgba(140, 130, 255, 0.35)',
                boxShadow: '0 4px 16px rgba(0, 0, 0, 0.35)',
                WebkitAppRegion: 'no-drag', cursor: 'pointer',
              }}
            >
              <div style={{
                display: 'flex', alignItems: 'center', gap: 6,
                fontSize: 10, fontWeight: 700, letterSpacing: '0.08em',
                color: '#9B94FF', textTransform: 'uppercase', marginBottom: 4,
              }}>
                <span style={{
                  width: 7, height: 7, borderRadius: '50%',
                  background: (computerActivity?.phase === 'failed') ? '#EF4444' : '#10B981',
                  boxShadow: (computerActivity?.phase === 'failed') ? '0 0 8px #EF4444' : '0 0 8px #10B981',
                  display: 'inline-block',
                }} />
                <span>LIVE COMMENTARY</span>
              </div>
              <div style={{fontWeight: 500, color: '#F3F4F6'}}>
                {indicatorStep || computerActivity?.summary || trace?.text}
                {computerActivity?.phase === 'blocked' ? ': needs attention' : ''}
                {computerActivity?.phase === 'failed' ? ': step failed' : ''}
              </div>
              {computerActivity?.caption && computerActivity.caption !== (indicatorStep || computerActivity.summary) ? (
                <div style={{marginTop: 3, color: 'rgba(255,255,255,.72)', fontSize: 11}}>
                  {computerActivity.caption}
                </div>
              ) : null}
              {/* The agent's own reasoning, under what it is doing.  Only when
                  the line above is something else -- a trace shown twice reads
                  as a rendering bug, not as more information. */}
              {trace?.text && trace.text !== (indicatorStep || computerActivity?.summary) ? (
                <div
                  data-testid="companion-trace"
                  style={{
                    marginTop: 5, paddingTop: 5,
                    borderTop: '1px solid rgba(155, 148, 255, 0.22)',
                    color: 'rgba(214, 210, 255, .86)', fontSize: 11,
                    fontStyle: 'italic', lineHeight: 1.3,
                    display: '-webkit-box', WebkitLineClamp: 3,
                    WebkitBoxOrient: 'vertical', overflow: 'hidden',
                  }}
                >
                  {trace.text}
                </div>
              ) : null}
            </div>
          )}
          <div
            ref={orbBox}
            onClick={() => companionApi('on_companion_click')}
            onDoubleClick={() => companionApi('on_companion_dblclick')}
            title="Open Nunba"
            style={{
              flex: '1 1 auto', alignSelf: 'stretch', display: 'flex',
              alignItems: 'center', justifyContent: 'center', minHeight: 0,
              WebkitAppRegion: 'no-drag', cursor: 'pointer',
            }}
          >
            {skin === 'character'
              ? <Character active={active} />
              : <VoiceVisualizer isActive={active} size={140} />}
          </div>
        </>
      )}
      <InputBar liveRun={liveRun} />
    </div>
  );
}
