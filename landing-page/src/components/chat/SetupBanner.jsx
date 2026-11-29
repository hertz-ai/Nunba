/**
 * SetupBanner — one "Nunba is still setting up" line above the chat.
 *
 * WHY (owner, 2026-11-29): on a fresh start the chat answered from the warm-up
 * fallback (or not at all) while HARTOS loaded and voice engines installed,
 * and the only signals were setup cards scattered through the conversation.
 * People could not tell they should wait.  This says so in one place, names
 * what is still under way, says "ready" when it is done, and then goes away.
 *
 * Inputs, both already on the page — no second tracking path:
 *   - the chat's setup cards (messages of type 'setup_progress'), read through
 *     setupCardVerdict, the card's own reading, so the banner can never call a
 *     job finished that its card still shows running, or the reverse;
 *   - GET /backend/health -> chat_ready (main.py), polled only until true.
 *
 * Unknown readiness (an older backend with no chat_ready, a hosted build, a
 * failed request) never shows the banner by itself: it would otherwise sit
 * there for good on any page that cannot answer.
 */
import {API_BASE_URL} from '../../config/apiBase';
import {setupCardVerdict, setupJobLabel} from '../../pages/chat/SetupProgressCard';

import React, {useEffect, useRef, useState} from 'react';

/**
 * An unfinished card with no event for this long is not counted.  A card
 * restored from an earlier session's history never finishes, and a job that
 * died with the app never sends its end; without a bound either would hold the
 * banner up for good.  Long enough for a quiet multi-GB pip install (torch, a
 * TTS engine) between its step events.
 */
export const SETUP_IDLE_LIMIT_MS = 30 * 60_000;

/**
 * What the banner shows for these messages and chat readiness.
 * Pure: `{show, chatLoading, jobs}` where jobs are the labels of the setup
 * cards still running (each once, in order of appearance).
 */
export function setupBannerState(messages, chatReady, now = Date.now()) {
  const jobs = [];
  for (const m of messages || []) {
    if (!m || m.type !== 'setup_progress' || m.dismissed) continue;
    if (setupCardVerdict(m).isTerminal) continue;
    const last = m.updatedAt || m.timestamp;
    if (!last || now - new Date(last).getTime() > SETUP_IDLE_LIMIT_MS) continue;
    const label = setupJobLabel(m.jobType);
    if (!jobs.includes(label)) jobs.push(label);
  }
  const chatLoading = chatReady === false;
  return {show: chatLoading || jobs.length > 0, chatLoading, jobs};
}

function describe({chatLoading, jobs}) {
  const parts = [];
  if (chatLoading) parts.push('loading the chat');
  if (jobs.length) {
    const named = jobs.slice(0, 3).join(', ');
    const more = jobs.length > 3 ? ` and ${jobs.length - 3} more` : '';
    parts.push(`setting up ${named}${more}`);
  }
  return parts.join('; ');
}

const POLL_MS = 3000;
// ~10 minutes of polling at most: a backend that never turns ready must not be
// asked every 3 s for the rest of the session.
const MAX_POLLS = 200;
const DONE_MS = 4000;

export default function SetupBanner({messages = [], pollMs = POLL_MS, doneMs = DONE_MS}) {
  // undefined: not asked yet; null: unknown; true/false: /backend/health's answer
  const [chatReady, setChatReady] = useState(undefined);
  const [now, setNow] = useState(() => Date.now());
  const [showDone, setShowDone] = useState(false);
  const wasShowing = useRef(false);

  useEffect(() => {
    let cancelled = false;
    let timer = null;
    let polls = 0;
    const ask = async () => {
      polls += 1;
      let ready = null;
      try {
        const res = await fetch(`${API_BASE_URL}/backend/health`, {
          method: 'GET',
          headers: {Accept: 'application/json'},
          credentials: 'same-origin',
        });
        if (res.ok) {
          const data = await res.json();
          ready = typeof data?.chat_ready === 'boolean' ? data.chat_ready : null;
        }
      } catch {
        ready = null;
      }
      if (cancelled) return;
      setChatReady(ready);
      setNow(Date.now());
      // Keep asking only while the backend says "not yet".
      if (ready === false && polls < MAX_POLLS) timer = setTimeout(ask, pollMs);
    };
    ask();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [pollMs]);

  // Re-read the idle limit once a minute while something is showing, so a
  // card that went quiet drops out on its own.
  const state = setupBannerState(messages, chatReady, now);
  useEffect(() => {
    if (!state.show) return undefined;
    const t = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(t);
  }, [state.show]);

  // When setup finishes, say so briefly before going away.
  useEffect(() => {
    if (state.show) {
      wasShowing.current = true;
      setShowDone(false);
      return undefined;
    }
    if (!wasShowing.current) return undefined;
    wasShowing.current = false;
    setShowDone(true);
    const t = setTimeout(() => setShowDone(false), doneMs);
    return () => clearTimeout(t);
  }, [state.show, doneMs]);

  if (!state.show && !showDone) return null;

  const done = !state.show;
  return (
    <div
      data-testid="setup-banner"
      role="status"
      aria-live="polite"
      className="sticky top-0 z-10 mx-3 mt-2 px-4 py-2 rounded-xl text-sm flex items-center gap-3"
      style={{
        background: done ? 'rgba(46, 204, 113, 0.12)' : 'rgba(108, 99, 255, 0.14)',
        border: `1px solid ${done ? 'rgba(46, 204, 113, 0.4)' : 'rgba(108, 99, 255, 0.4)'}`,
        color: 'rgba(255, 255, 255, 0.9)',
        backdropFilter: 'blur(12px)',
      }}
    >
      <span
        aria-hidden="true"
        style={{
          width: 8, height: 8, borderRadius: '50%', flexShrink: 0,
          background: done ? '#2ECC71' : '#6C63FF',
          animation: done ? 'none' : 'setupBannerPulse 1.5s infinite',
        }}
      />
      <style>{'@keyframes setupBannerPulse{0%,100%{opacity:1}50%{opacity:.35}}'}</style>
      {done ? (
        <span>Nunba is ready.</span>
      ) : (
        <span>
          <strong>Nunba is still setting up</strong>
          {' — '}{describe(state)}. Replies may be slow or simpler until it finishes;
          this will update here.
        </span>
      )}
    </div>
  );
}
