/**
 * ttsClipPlayer.js — the one function that loads a TTS clip into the shared
 * audio element (services/ttsAudioElement.js).
 *
 * The same clip reaches the chat page over two transports (SSE through
 * realtimeService's 'tts' event, WAMP through the crossbar worker), and each
 * used to assign `el.src` and call play() itself.  Assigning `src` is a new
 * load; it aborts a play() still pending on the same element, so the second
 * delivery cancelled the first and the owner heard nothing (console,
 * 2026-10-02: "The play() request was interrupted by a new load request",
 * twice per clip).  Deduping by URL here makes the second delivery a no-op.
 *
 * One turn's clips play in order.  HARTOS speaks every message an agent
 * sends during a turn as it is sent, each its own clip under the send's id
 * (owner 2026-11-24: "a text reaching the tablet shd also get the audio
 * delivered as and when it was fanned out"; 2026-11-27: "only final reply is
 * ever spoke ... why are they not spoken").  A clip of the turn that is
 * playing now waits for it to end (the turn is cut from the clip's request
 * id, `hooks.requestId`); a clip of another turn replaces it and drops what
 * was waiting, as every clip did before.  The Android app queues the same
 * way (AbstractChatActivity videoQueue).
 *
 * A duplicate is the same clip for the same message (url AND request id):
 * the same words sent twice in a turn are two messages with two ids, and
 * HARTOS's cache hands both the same file, so a url-only check dropped the
 * second (rv_voice F11).
 *
 * A message HARTOS said it would speak itself (`voiced`) is left to its own
 * voice, on no clock (awaitVoice): its clips, or HARTOS telling the page that
 * the message, or one sentence of it, is not said (voiceFailed, HARTOS
 * _tts_synthesize_and_publish voiced).  A sentence told is said by the page in
 * that clip's place, and the sentences after it play their own clips; the
 * whole message told is said by the page (claimForPage), and a clip that
 * comes later for it is not played, so it is heard once either way (rv_voice
 * gap c: a synth failure after the message was marked voiced was silent
 * everywhere).  With no push connection left to carry its clips, the page
 * says what it still waits on (clipsUnreachable).  The page used to claim
 * the message when a 5 s race ended, and so dropped clips that were only slow
 * (live 12-03: sentences of 5.5 s and 12.4 s, both faces dropped).
 *
 * One turn's speech is one queue: its clips, its talking faces (each spoken
 * message of a video turn carries its own, played in the video element, not
 * the audio element), and the page's own saying of a message whose clip never
 * came all take their place in it (queueForTurn).  A face that started over a
 * clip still being said paused it (rv_voice F7); dropping that face instead
 * left a video turn with no face at all (R3-1); and the page saying a message
 * while the turn's clip played set the shared element's src and cut the clip
 * mid-sentence (R3-2).  Each now waits for what is before it.
 */
import { turnIdOf } from '../constants/chatBubble';

const DEDUP_MS = 30000;
// Message ids remembered for the voiced hand-off: well over one turn's sends,
// a bound on the page's memory, not a rule about speech.
const MARKS_KEPT = 64;

let lastClip = { url: '', at: 0, turn: '', id: '' };
// What the speaking turn still has to say, oldest first: a clip
// {url, hooks, turn, id} or a step {run, turn, id} (a face to start, or the
// page saying a message itself).
let waiting = [];
const arrived = new Map();   // message id -> a clip came for it
const pageSpoke = new Map(); // message id -> the page said it itself
const played = new Map();    // url + id -> when that clip started (dedup)
// A message spoken sentence by sentence (HARTOS a36deb8d4) is open from a
// sentence that is not its last until its final; a barge-in cuts the open
// message being said (cutSpeakingTurn).
const openIds = new Map();   // message id -> its last sentence seen is not final
const cutIds = new Map();    // message id -> a barge-in cut it: no more of it is said
// A voiced message the page waits on: message id -> {sayAll, say} (awaitVoice).
const voiceWaits = new Map();
// Tells that came before their message, kept until it is waited on.
const toldEarly = new Map(); // message id -> [tell, ...]
// The face playing now, {turn, id}; a step the turn is waiting on (the page's
// own speech, until its promise settles); the element the queue runs on.
let facePlaying = null;
let stepRunning = null;
let element = null;
// The next clips the turn has waiting, fetched while the one before them plays (#213, owner
// 12-08: the gap between pieces "shd not show as a blip or delay"): url -> a detached element
// the page never plays, so the shared element finds the bytes already here.
const FETCHED_AHEAD = 2;
const fetchedAhead = new Map();

/** Fetch the next FETCHED_AHEAD clips waiting; let go of any other. */
function fetchAhead() {
  const next = waiting.filter((w) => w.url).slice(0, FETCHED_AHEAD).map((w) => w.url);
  [...fetchedAhead].forEach(([url, audio]) => {
    if (next.includes(url)) return;
    fetchedAhead.delete(url);
    try { audio.removeAttribute('src'); } catch (e) { /* already gone */ }
  });
  if (typeof Audio === 'undefined') return;
  next.forEach((url) => {
    if (fetchedAhead.has(url)) return;
    try {
      const audio = new Audio();
      audio.preload = 'auto';
      audio.src = url;
      fetchedAhead.set(url, audio);
    } catch (e) { /* no media here: the clip loads when it starts, as before */ }
  });
}

function remember(marks, id, value = true) {
  if (!id) return;
  marks.delete(id);
  marks.set(id, value);
  while (marks.size > MARKS_KEPT) marks.delete(marks.keys().next().value);
}

/**
 * Whether a clip or face of message ``id`` belongs to a message a barge-in cut.  A later sentence
 * of it does (sentence_index > 0), and its final ends the cut.  A new message under the same id
 * -- sentence 0, or a whole bundle with no sentence -- ends the cut and is said: a background
 * agent's fixed daemon_<goal> id speaks again at its next push, and a message whose final never
 * comes (be54d6a25: a silent last sentence sends nothing) cuts nothing later.  A call with no
 * ``place`` at all is the page's own saying of the cut message (its 5 s voiced hand-off), so it is
 * cut too; a face of a whole bundle carries a place with no sentence, and is a new message
 * (review of aabc143e F2).
 */
function isCut(id, place) {
  if (!id || !cutIds.has(id)) return false;
  if (!place) return true;
  const i = place.sentenceIndex;
  if (Number.isInteger(i) && i > 0) {
    if (place.sentenceFinal) {
      cutIds.delete(id);
      openIds.delete(id);
    }
    return true;
  }
  cutIds.delete(id);
  return false;
}

/** Note whether message ``id`` is open after this sentence (its last seen is not final). */
function noteSentence(id, place) {
  if (!id) return;
  if (place.sentenceFinal) openIds.delete(id);
  else remember(openIds, id);
}

function isPlaying(el) {
  return Boolean(el.src) && !el.paused && !el.ended;
}

/** Whether the turn has something being said right now. */
function speakingNow(el) {
  return Boolean(facePlaying) || Boolean(stepRunning) || (Boolean(el) && isPlaying(el));
}

function runNext(el) {
  const next = waiting.shift();
  fetchAhead();
  if (!next) return;
  if (next.run) {
    runStep(el, next);
  } else {
    start(el, next.url, next.hooks, next.turn, Date.now(), next.id);
  }
}

function runStep(el, step) {
  lastClip = { ...lastClip, turn: step.turn, id: step.id };
  let out;
  try {
    out = step.run();
  } catch (err) {
    out = undefined;
  }
  if (out && typeof out.then === 'function') {
    stepRunning = step;
    const settled = () => {
      if (stepRunning !== step) return;
      stepRunning = null;
      runNext(el);
    };
    out.then(settled, settled);
    return;
  }
  // A step that started nothing (the clip came after all, or no face could
  // start and its audio went in front) leaves the turn to what is next.
  if (!speakingNow(el)) runNext(el);
}

function start(el, url, hooks, turn, now, id = '') {
  // Every clip starts here, played at once or from the queue, so its start and its end are
  // logged here: url and request id, never its words.  Owner 2026-12-18, "two audio playing
  // simultaneously sometime": a queued clip started with no line and no clip logged its end,
  // so the day's log could not show what was sounding when.  Assigning src below cuts whatever
  // the element is still playing and its 'ended' never fires: that is logged as replaced, read
  // from the element itself (isPlaying), so a clip that was paused or refused is not named.
  if (isPlaying(el)) console.log('[TTS] Clip replaced:', el.src, 'req:', lastClip.id, 'by', url);
  console.log('[TTS] Clip starts:', url, 'req:', id);
  lastClip = { url, at: now, turn, id };
  remember(played, `${id}\n${url}`, now);
  el.src = url;
  // `startAt`: the reply's own audio taking over from a live face that ended early, from where
  // the face stopped (Demopage startFace; critic review 29 Nov: the rest was never heard).
  if (hooks.startAt > 0) {
    const seek = () => { try { el.currentTime = hooks.startAt; } catch (e) { /* not seekable */ } };
    if (el.readyState >= 1) seek();
    else el.addEventListener('loadedmetadata', seek, { once: true });
  }
  if (hooks.onStart) hooks.onStart();
  const finished = () => {
    el.onended = null;
    el.onerror = null;
    el.onpause = null;
    console.log('[TTS] Clip ends:', url, 'req:', id);
    if (hooks.onEnd) hooks.onEnd();
    runNext(el);
  };
  el.onended = finished;
  el.onerror = finished;
  // A pause from anywhere on the page (a face taking over, the speaker turned off, a barge-in)
  // gets its line here, so the log tells a paused clip from one still sounding.  A natural end
  // fires 'pause' too: that one is the "ends" line above.
  el.onpause = () => { if (!el.ended) console.log('[TTS] Clip paused:', url, 'req:', id); };
  const started = el.play();
  if (started && typeof started.catch === 'function') {
    started.catch((err) => { if (hooks.onError) hooks.onError(err); });
  }
}

/**
 * @param {HTMLAudioElement|null} el  the shared element
 * @param {string} url                the clip
 * @param {{onStart?:Function,onEnd?:Function,onError?:Function,requestId?:string,startAt?:number}} [hooks]
 *        `requestId`: the clip's request id; a clip of the turn playing now
 *        (constants/chatBubble.turnIdOf, the send mark cut off) waits its turn.
 *        `startAt`: seconds into the clip to start from (a face that ended early).
 * @param {number} [now]              injectable clock (tests)
 * @returns {'played'|'queued'|'duplicate'|'spoken-by-page'|'cut'|'no-element'|'no-url'}
 */
export function playTtsClip(el, url, hooks = {}, now = Date.now()) {
  if (!el) return 'no-element';
  if (!url) return 'no-url';
  element = el;
  const id = hooks.requestId || '';
  // The other transport's copy of a clip already seen -- said, queued or cut -- is a
  // duplicate before anything else: a second copy must never end or reopen a cut (review
  // of aabc143e F1: the final's first copy ended the cut and its second copy was said).
  const startedAt = played.get(`${id}\n${url}`);
  if (startedAt !== undefined && now - startedAt < DEDUP_MS) return 'duplicate';
  if (waiting.some((w) => w.url === url && w.id === id)) return 'duplicate';
  if (isCut(id, hooks)) {
    remember(played, `${id}\n${url}`, now);
    return 'cut';
  }
  if (Number.isInteger(hooks.sentenceIndex)) noteSentence(id, hooks);
  else openIds.delete(id); // a whole message: nothing of it is left to come
  if (id && pageSpoke.has(id)) return 'spoken-by-page';
  remember(arrived, id);
  const turn = turnIdOf(id);
  if (turn && turn === lastClip.turn && speakingNow(el)) {
    waiting.push({ url, hooks, turn, id });
    fetchAhead();
    return 'queued';
  }
  // Another turn's clip replaces what was left of the last one; the same
  // turn's clip goes ahead of what is still waiting (a face that could not
  // start hands its place to its own audio).
  if (turn !== lastClip.turn || !turn) {
    waiting = [];
    facePlaying = null;
    stepRunning = null;
    fetchAhead();
  }
  start(el, url, hooks, turn, now, id);
  return 'played';
}

/**
 * Run ``run`` in the turn of ``requestId``'s place: now when that turn has
 * nothing being said, else after everything it already has waiting.  A
 * ``run`` that returns a promise holds the turn until it settles (the page
 * saying a message itself); a face holds it from faceStarted to faceEnded.
 * Another turn's step replaces what was left of the last one, as its clip
 * would.
 * @returns {'ran'|'queued'|'cut'|'no-element'}
 */
export function queueForTurn(el, requestId, run, place) {
  if (!el) return 'no-element';
  element = el;
  if (isCut(requestId || '', place)) return 'cut';
  if (place && Number.isInteger(place.sentenceIndex)) noteSentence(requestId || '', place);
  const turn = turnIdOf(requestId);
  const step = { run, turn, id: requestId || '' };
  if (turn && turn === lastClip.turn && speakingNow(el)) {
    waiting.push(step);
    return 'queued';
  }
  if (turn !== lastClip.turn || !turn) {
    waiting = [];
    facePlaying = null;
    stepRunning = null;
    fetchAhead();
  }
  runStep(el, step);
  return 'ran';
}

/**
 * A face came for the message ``requestId``.  False when the page already
 * said that message itself (the face is not played, as a late clip is not);
 * true marks it, so the page will not say it while the face waits its place.
 */
export function faceCameFor(requestId) {
  if (requestId && pageSpoke.has(requestId)) return false;
  remember(arrived, requestId);
  return true;
}

/** A live face of ``requestId``'s turn is playing: the turn is speaking. */
export function faceStarted(requestId) {
  facePlaying = { turn: turnIdOf(requestId), id: requestId || '' };
  lastClip = { ...lastClip, turn: facePlaying.turn, id: facePlaying.id };
  remember(arrived, requestId);
}

/**
 * The face of ``requestId`` is over.  Ended (it said its words): the turn
 * goes on to what is waiting.  Stopped (the person cut in, the speaker went
 * off, the page closed) or failed (its audio is played in its place by the
 * caller): nothing more of the turn is started from here.
 */
export function faceEnded(requestId, { stopped = false } = {}) {
  // Only the face that is playing can end itself: an end with no id, or
  // another message's, must never end this turn's face.
  if (!facePlaying || !requestId || facePlaying.id !== requestId) return;
  facePlaying = null;
  if (!stopped) runNext(element);
}

/**
 * A barge-in (Demopage cutEarlierSpeech: a typed or addressed send, or an open-mic final HARTOS
 * takes up).  What is said now stops: what is waiting is dropped, and the clip being said ends
 * through its own end path, so its onEnd runs and the page stops counting the agent as speaking
 * (a paused clip never reports an end).
 *
 * The message being said is cut only while it is open -- a reply spoken sentence by sentence
 * (HARTOS a36deb8d4) whose last sentence seen is not final -- so its later sentences and faces,
 * sent after the person cut in, are not said (rv_a36d F3).  Nothing else is: another message of
 * the turn (a typed follow-up's joined answer, owner D5), a finished message, and the next message
 * under the same id all play (review of c5756875 #1; isCut).
 */
export function cutSpeakingTurn() {
  if (lastClip.id && openIds.has(lastClip.id)) remember(cutIds, lastClip.id);
  waiting = [];
  facePlaying = null;
  stepRunning = null;
  fetchAhead();
  if (element && typeof element.onended === 'function') element.onended();
}

/** Whether a face of ``requestId``'s turn is playing now. */
export function turnFaceIsPlaying(requestId) {
  return Boolean(facePlaying) && facePlaying.turn === turnIdOf(requestId);
}

/**
 * The page takes over saying the message ``requestId`` (its clip never came).
 * False when a clip came for it after all: that clip says it.  True marks
 * it, so a clip that comes later is not played.
 */
export function claimForPage(requestId) {
  if (!requestId) return true;
  if (arrived.has(requestId)) return false;
  remember(pageSpoke, requestId);
  return true;
}

/** The page says a told message, or one sentence of it, in its place in the turn. */
function sayTold(el, id, sayers, tell) {
  const i = tell.sentence_index;
  if (Number.isInteger(i)) {
    const place = {sentenceIndex: i, sentenceFinal: Boolean(tell.sentence_final)};
    // Its voice comes part by part: the page never says the whole of it.
    remember(arrived, id);
    if (place.sentenceFinal) voiceWaits.delete(id);
    const words = tell.words;
    return queueForTurn(el, id, () => (words ? sayers.say(words) : undefined), place);
  }
  voiceWaits.delete(id);
  // As the page's own saying of a voiced message always was: no place, so a
  // barge-in's cut of it holds (isCut).
  return queueForTurn(el, id, () => (claimForPage(id) ? sayers.sayAll() : undefined));
}

/**
 * The page waits for the voice of the voiced message ``requestId``: its clips,
 * or HARTOS telling it what of the message is not said (voiceFailed).  No clock:
 * a clip that comes after any time plays.  ``sayAll()`` is the page saying the
 * whole message, ``say(words)`` one sentence's words; each returns its promise.
 * @returns {'waiting'|'ran'|'queued'|'cut'|'no-element'}
 */
export function awaitVoice(el, requestId, sayers) {
  if (el) element = el;
  if (!requestId) {
    // Nothing can be told for a message with no id: said, as it always was.
    return queueForTurn(el, requestId, () => sayers.sayAll());
  }
  remember(voiceWaits, requestId, sayers);
  const early = toldEarly.get(requestId);
  if (!early) return 'waiting';
  toldEarly.delete(requestId);
  let outcome = 'waiting';
  early.forEach((tell) => {
    if (voiceWaits.has(requestId)) outcome = sayTold(el, requestId, sayers, tell);
  });
  return outcome;
}

/**
 * HARTOS tells the page that a voiced message, or one sentence of it
 * (``sentence_index``, ``sentence_final``, its ``words``), is not said.  The
 * same tell over the other transport is a duplicate; one that comes before
 * its message waits for it (awaitVoice); one for a message this page does not
 * say (another device's turn) is never said.
 * @param {HTMLAudioElement|null} el  the shared element
 * @param {{request_id:string,sentence_index?:number,sentence_final?:boolean,words?:string}} tell
 * @returns {'ran'|'queued'|'cut'|'duplicate'|'early'|'no-id'|'no-element'}
 */
export function voiceFailed(el, tell, now = Date.now()) {
  const id = (tell && tell.request_id) || '';
  if (!id) return 'no-id';
  if (el) element = el;
  const i = tell.sentence_index;
  const key = `${id}\nvoice_failed:${Number.isInteger(i) ? i : 'all'}`;
  const seenAt = played.get(key);
  if (seenAt !== undefined && now - seenAt < DEDUP_MS) return 'duplicate';
  remember(played, key, now);
  const sayers = voiceWaits.get(id);
  if (!sayers) {
    remember(toldEarly, id, [...(toldEarly.get(id) || []), tell]);
    return 'early';
  }
  return sayTold(el, id, sayers, tell);
}

/**
 * No push connection is left to carry clips: every voiced message nothing has
 * come for is said by the page, once.  A message whose clips or tells have begun
 * is left to them.
 * @returns {string[]} the message ids the page took over
 */
export function clipsUnreachable(el) {
  if (el) element = el;
  const taken = [];
  [...voiceWaits].forEach(([id, sayers]) => {
    if (arrived.has(id)) return;
    voiceWaits.delete(id);
    taken.push(id);
    queueForTurn(el, id, () => (claimForPage(id) ? sayers.sayAll() : undefined));
  });
  return taken;
}

/** Tests only. */
export function _resetTtsClipPlayer() {
  lastClip = { url: '', at: 0, turn: '', id: '' };
  waiting = [];
  arrived.clear();
  pageSpoke.clear();
  played.clear();
  openIds.clear();
  cutIds.clear();
  voiceWaits.clear();
  toldEarly.clear();
  facePlaying = null;
  stepRunning = null;
  element = null;
  fetchedAhead.clear();
}

export default playTtsClip;
