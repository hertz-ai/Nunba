/**
 * serverChatHistory.js — an agent's chat from the page's server copy, put
 * back beside the copy in localStorage.
 *
 * Demopage keeps each agent's chat in localStorage (chat_messages_<id>), and
 * every save also POSTs the chat's last two messages to /conversation
 * (routes/db_routes.py): one row per save, `request` the second-to-last
 * message and `response` the last.  The page read that copy back only when
 * localStorage held nothing at all for the agent.
 *
 * Since 5bd57b07 (2026-09-17) an agent switch keeps the setup cards on screen,
 * and a save that lands inside the switch wrote those cards alone over the
 * agent's stored chat.  localStorage then held a list, so the server copy was
 * never read and the chat showed only cards.  Measured 2026-11-04: agents 54,
 * local_assistant, 49 and 1793365100141 held only setup cards while
 * /conversation still held their conversations.
 *
 *   holdsAgentChat        the save guard: setup cards alone are not an
 *                         agent's chat and are never saved as one.
 *   historyFromServerRows the server rows as chat messages, oldest first.
 *   mergeServerHistory    the server messages older than the stored chat,
 *                         put before it.
 *   restoreServerHistory  fetch, rebuild and merge, while the agent is open.
 */

import { firstChatTime, isChatMessage, mergeRestoredMessages, timeOf } from './mergeRestoredMessages';
import { apiCache } from '../services/apiCache';

// Setup/install cards (Demopage isGlobalSetupCard, chat/SetupProgressCard)
// report system-wide state and ride along across agent switches; they are
// never part of one agent's conversation.
const SETUP_CARD_TYPES = ['setup_progress', 'llm_setup_card'];

// /conversation answers the newest rows first.  The newest 100 come first and
// the older ones as the person scrolls up (restoreServerHistory `before`; owner
// 2026-12-13: "load the last 100 messages chunk first folowed by the older on
// scrolling up just like whatsapp teams").  It was 1000: measured 13 Dec, a
// switch to Speech Therapy (1000 rows) drew 19,020 DOM nodes.
export const SERVER_HISTORY_LIMIT = 100;

export function isSetupCard(message) {
  return !!message && SETUP_CARD_TYPES.includes(message.type);
}

/** True when the list holds anything besides setup cards. */
export function holdsAgentChat(messages) {
  return Array.isArray(messages) && messages.some((m) => m && !isSetupCard(m));
}

const textOf = (m) => {
  const t = m && (m.content !== undefined && m.content !== null ? m.content : m.text);
  return typeof t === 'string' ? t.trim() : '';
};

/**
 * The list with its LLM setup cards settled.  Owner 2026-11-28, seeing a
 * card from 2026-10-29 ("Server failed to start (Qwen3.5-4B VL ...)") in
 * seven agents' stored chats while that model served: "when a task uses the
 * same model at runtime, why show that card and confuse the user?"
 *
 * A card the page's status check or auto-setup added (Demopage) reported the
 * local LLM's state at that moment.  The live check (Demopage's status check,
 * hooks/useLocalEngineReady) decides it again on every load and adds a fresh
 * card when one is still needed, so a kept copy is always stale: dropped.
 * A card that answered a /chat question (isLlmAnswerCard) is that
 * question's answer from the past: it stays as a plain line saying so,
 * without the Auto Setup button its own words pointed at ("Click below").
 */
export const ASKED_WITHOUT_LOCAL_AI = 'No local AI was running when this was asked.';

/**
 * True for the card /chat answers a question with when no LLM is reachable
 * (routes/chatbot_routes.py: its setupCard is one of the missing models and
 * carries model_type).  The page's status check and auto-setup build theirs
 * from the recommendation, which has none.  It belongs to the agent whose
 * question it answered, unlike the status cards, which are system-wide.
 */
export function isLlmAnswerCard(message) {
  return !!message && message.type === 'llm_setup_card' &&
    !!(message.setupCard && message.setupCard.model_type);
}

/**
 * ``status``: drop the status cards (default).  ``answers``: settle the /chat
 * answer cards into their line (default).  Only the kinds asked for change;
 * a list with nothing to change comes back as the same list, so a
 * setMessages with it does not re-render.  Demopage asks for one kind alone
 * in two places: the live list before a restore merge (answers only, so the
 * stored line and the card on screen are the same message -- review rv_card1
 * P5a), and a ready engine (status only: a status card that arrives while a
 * server is up is not true -- review rv_card1 P1/P2).
 */
export function settleLlmSetupCards(messages, {status = true, answers = true} = {}) {
  if (!Array.isArray(messages)) return [];
  const changes = (m) => !!m && m.type === 'llm_setup_card' &&
    (isLlmAnswerCard(m) ? answers : status);
  if (!messages.some(changes)) return messages;
  const out = [];
  messages.forEach((m) => {
    if (!changes(m)) {
      out.push(m);
      return;
    }
    if (isLlmAnswerCard(m)) {
      out.push({
        type: 'system',
        content: ASKED_WITHOUT_LOCAL_AI,
        ...(m.timestamp !== undefined ? {timestamp: m.timestamp} : {}),
      });
    }
  });
  return out;
}

const rowMs = (r) => timeOf({timestamp: r.created_date}) || 0;

const fieldText = (v) => (typeof v === 'string' ? v.trim() : '');

/**
 * The rows as messages, oldest first, each timed by its row.  A save posts
 * the chat's last two entries as one row (`request` the second-to-last,
 * `response` the last), so consecutive rows are overlapping two-message
 * windows:
 *   - the same pair as the row before: saved again with nothing new; skipped;
 *   - a row starting with the message the row before ended with: one new
 *     message (a save in the middle of a turn, or the save after it), added
 *     in the next speaker's role;
 *   - anything else: a new turn, `request` as the user's and `response` as
 *     the assistant's.
 * The rows hold no roles, so where the chat had two replies (or two user
 * messages) in a row the second can come back in the other side's role.
 * Measured 2026-11-04, this code on the real rows of the 7 agents whose page
 * copy is still intact on the desktop (402 messages rebuilt): 392 in the
 * page copy's order and role, 7 in the other role, 3 the copy does not hold.
 * The rule before this one skipped any message equal to one of the last two
 * kept, which dropped a repeated turn such as "next", "next" (review of
 * fc660500): 380 in order and role, 6 in the other role, the same 3.
 */
export function historyFromServerRows(rows) {
  if (!Array.isArray(rows)) return [];
  const ordered = rows
    .filter((r) => r && typeof r === 'object')
    .sort((a, b) => rowMs(a) - rowMs(b) || Number(a.conv_id) - Number(b.conv_id));
  const out = [];
  const add = (type, content, timestamp) => out.push({type, content, timestamp});
  let prev = null;
  ordered.forEach((r) => {
    const req = fieldText(r.request);
    const resp = fieldText(r.response);
    if (!req && !resp) return;
    if (prev && req === prev[0] && resp === prev[1]) return;
    if (prev && req && req === prev[1]) {
      const last = out[out.length - 1];
      if (resp) add(last && last.type === 'user' ? 'assistant' : 'user', resp, r.created_date);
    } else {
      if (req) add('user', req, r.created_date);
      if (resp) add('assistant', resp, r.created_date);
    }
    prev = [req, resp];
  });
  return out;
}

/**
 * The server messages older than the stored chat, placed by the one merge
 * rule (utils/mergeRestoredMessages), which puts them in front of it.  This
 * function only decides which server messages are history.  A newer server
 * message is in the stored chat already or was deleted on screen, so it is
 * left out.  A row is saved after the messages it holds were written
 * (measured 2026-11-04: no stored message on the desktop is timed after every
 * row holding its text), so cutting at the stored chat's first time keeps a
 * stored message's own server copy out, while an older message with the same
 * text ("next", "hi") still comes back.  A stored chat with no times has
 * nothing to cut at; there the server messages whose text the chat holds are
 * left out instead.  Setup cards and other non-conversation entries stay
 * where they are.  Returns `local` itself when there is nothing to add.
 */
export function mergeServerHistory(local, serverHistory) {
  const base = Array.isArray(local) ? local : [];
  if (!Array.isArray(serverHistory) || serverHistory.length === 0) return base;
  const first = firstChatTime(base);
  let older;
  if (first !== Infinity) {
    older = serverHistory.filter((m) => {
      const t = timeOf(m);
      return t !== null && t < first;
    });
  } else {
    const held = new Set(base.filter(isChatMessage).map(textOf));
    older = serverHistory.filter((m) => !held.has(textOf(m)));
  }
  return older.length ? mergeRestoredMessages(base, older) : base;
}

// Every cached page of one agent's rows (any user, any `before`), by the key
// services/apiCache builds: "<scope>:GET:/conversation:{...,"topic":"agent_<id>"}".
const historyKeyOf = (promptId) =>
  new RegExp(`:GET:/conversation:.*"topic":"agent_${String(promptId).replace(/[^\w-]/g, '\\$&')}"`);

/**
 * Drop the cached rows of one agent, so its next read asks the server: the
 * page has just saved a turn there (Demopage saveMessagesToStorage), or is
 * opening the agent.  An open must reach the server: the history GET is how
 * HARTOS learns the agent was opened and keeps or warms its face
 * (routes/db_routes.py agent_opened, #195; rv_278 C1).
 */
export function forgetServerHistory(promptId) {
  if (promptId) apiCache.invalidate(historyKeyOf(promptId));
}

/**
 * Read the agent's server copy and merge it into the chat on screen, but
 * only while that agent is still the open one (isOpen), so a slow answer never
 * lands in another agent's chat.  Resolves to the number of messages the
 * server copy held (0 when it held none), or null when it could not be read.
 *
 * readFn(params) answers the rows: services/socialApi chatApi.getConversation,
 * through the page's one cache (services/axiosFactory + apiCache), so the 2-5
 * loads of one agent switch (measured 13 Dec: handleButtonClick, the URL
 * effect and the agents read each load it) share one request.
 *
 * `before` (a row's created_date, as the oldest server message's timestamp
 * holds it): the page of rows older than that, for the person scrolling up.
 */
export function restoreServerHistory({readFn, userId, promptId, isOpen, setMessages, limit = SERVER_HISTORY_LIMIT, before = null}) {
  if (!promptId || typeof readFn !== 'function') return Promise.resolve(0);
  const params = {user_id: String(userId || 'guest'), topic: `agent_${promptId}`, limit,
    ...(before ? {before} : {})};
  return Promise.resolve()
    .then(() => readFn(params))
    .then((rows) => {
      const history = historyFromServerRows(rows);
      if (history.length === 0 || !isOpen(promptId)) return 0;
      setMessages((prev) => mergeServerHistory(prev, history));
      return history.length;
    })
    .catch(() => null);
}
