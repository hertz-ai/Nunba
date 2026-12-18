/**
 * ttsGuards.js — pure helpers for the TTS speak-decision contract.
 *
 * Extracted from Demopage.js handleSend (#206) so the guards are
 * testable without React Testing Library and reusable across other
 * chat surfaces (NunbaChatProvider, future RN bridge) without
 * inlining the same conditions.
 *
 * The local-reply speak-guard contract:
 *
 *   shouldSpeakLocalReply({
 *     ttsEnabled,            // user has TTS toggled on
 *     ttsAvailable,          // useTTS.isAvailable
 *     responseText,          // non-empty text we'd actually speak
 *     isDraft,               // bubble is a draft awaiting expert reply (#206 draft-first guard)
 *     hasServerAudio,        // backend already shipped audio bytes (no need to re-synth)
 *   }) → boolean
 *
 * Returns true ONLY when every condition allows speaking:
 *   - TTS is enabled
 *   - TTS engine is available
 *   - Text is non-empty
 *   - NOT a draft (expert will arrive via WAMP/SSE and replace it)
 *   - Server didn't already include audio
 *
 * isDraftReply / hasServerAudioPayload extract the booleans from a
 * raw backend response so callers can pass the resultData straight in.
 *
 * shouldPlayPushedClip(data, currentRequestId, ttsEnabled) is the other
 * half: whether a clip the server pushed (SSE 'tts' or WAMP) plays at all.
 */

import {isBackgroundRequest, turnIdOf} from '../constants/chatBubble';
import {lastTurnStartedHere, turnsStartedHere} from './chatRetry';


export function isDraftReply(resultData) {
  if (!resultData) return false;
  return Boolean(resultData.speculation_id && resultData.expert_pending);
}


export function hasServerAudioPayload(resultData) {
  if (!resultData) return false;
  return Boolean(
    resultData.audio_url
    || resultData.aud_url
    || resultData.video_link?.aud_url,
  );
}


/**
 * Whether a server-pushed clip plays: only while the speaker toggle is on,
 * only a clip with a url, and only a turn this device sent (below), or no
 * person's turn.  A background agent's clip never plays unless it is that
 * agent's own push and its chat is in front (#20-D).  An earlier turn's clip
 * that lands after the next send plays too (owner 2026-12-02, D5: the page's
 * "only the current turn speaks" rule is removed); the clip player
 * (services/ttsClipPlayer) lets another turn's clip take over from what is
 * playing, as it always did.
 *
 * `ttsEnabled` is required, not defaulted: the server synthesises every
 * reply and pushes it whatever the toggle says, so this is the only place the
 * toggle can silence it (measured 2026-10-21: speaker OFF, "[TTS] Clip
 * played").  A caller that leaves it out plays nothing rather than speaking
 * over the user's choice.
 *
 * Only the device used speaks a turn (owner 2026-11-23: "Only the device you
 * used").  HARTOS publishes a turn's voice to every device of the person,
 * tagged with the turn's request id, and the desktop page played the
 * tablet's turns (live, ~18:30 IST: "[TTS] Clip played" for bc4ed03d,
 * f25d90c5, e90d9af5).  A clip of a person's turn plays only when this page
 * started that turn (`sentHere`, chatRetry.turnsStartedHere), the same rule
 * as the Android app's ChatBubble.playsVoiceOf: a clip of no person's turn
 * (no id, or one naming nothing: '', None, null, undefined) plays as before.
 * Only the voice: the reply's words show on every device.
 *
 * The device is the desktop, not one window of it.  The turns the desktop
 * sent (`sentHere`) and the last of them (`lastHere`,
 * chatRetry.lastTurnStartedHere) are written by whichever window sent them:
 * a quick prompt typed in the floating companion, which plays no audio, is
 * spoken by this window.
 */
export function shouldPlayPushedClip(data, currentRequestId, ttsEnabled,
  sentHere = turnsStartedHere(), lastHere = lastTurnStartedHere(), front = null) {
  if (ttsEnabled !== true) return false;
  if (!data || !data.generated_audio_url) return false;
  if (isAgentPush(data.request_id, data.prompt_id)) return agentPushPlaysHere(data.prompt_id, front);
  return isTurnVoicedHere(data.request_id, currentRequestId, sentHere, lastHere);
}

/**
 * Whether an agent's own push is heard on this page (#20-D).  Owner
 * 2026-12-01 ~12:5x IST: "for autonomous push from agent it shd be across all
 * devices with same persona , when it plays video or speaks as long as the
 * agent is running in foreground or send notification".  So a push is heard
 * where its agent's chat is in front of a visible page, and is a notification
 * elsewhere (AgentOverlay).
 *
 * `front` is what this page shows: {promptId, visible}.  A caller that gives
 * none (the floating window, the embed) hears no agent push.
 */
export function agentPushPlaysHere(promptId, front) {
  if (!namesAgent(promptId) || !front || front.visible !== true) return false;
  return namesAgent(front.promptId) && String(front.promptId).trim() === String(promptId).trim();
}

/**
 * A push of no person's turn that names its agent: an empty request id (the
 * owner's scheduled agents, HARTOS /time_agent) or a background goal's
 * ('daemon_<goal>', any of its sends), with a prompt_id.  One that names no
 * agent (an older server) is decided as before this rule.
 */
export function isAgentPush(requestId, promptId) {
  if (!namesAgent(promptId)) return false;
  const turn = clipTurnOf(requestId);
  return !turn || isBackgroundRequest(turn);
}

function namesAgent(promptId) {
  if (promptId === undefined || promptId === null) return false;
  const id = String(promptId).trim();
  return Boolean(id) && !NO_ID_WORDS.has(id.toLowerCase());
}

/**
 * Whether this device gives voice to the turn `requestId` belongs to: the
 * device used speaks a turn, the others only show its words (owner
 * 2026-11-23, "Only the device you used").  The rule shouldPlayPushedClip
 * applies to a clip the server pushed, and the one a message pushed as text
 * alone, which this page speaks itself, must pass too: an agent's mid-turn
 * send of a tablet turn ('<turn>-intermediate-<n>') was spoken by the
 * desktop page, which never started that turn (live 2026-11-24 16:44 IST,
 * Cafe Flow: the desktop said the question twice before the tablet's clip
 * of the turn arrived).
 */
export function isTurnVoicedHere(requestId, currentRequestId,
  sentHere = turnsStartedHere(), lastHere = lastTurnStartedHere()) {
  const turn = clipTurnOf(requestId);
  if (!turn) return true;
  if (isBackgroundRequest(turn)) return false;
  // Any turn this device sent speaks, not only the page's current one.
  // Owner 2026-12-02 (D5): the "only the page's current turn speaks" check
  // that stood here is removed ("remove things that breaks things"); it
  // skipped all 15 clips the desktop skipped that day, among them the joined
  // answer HARTOS published under the first message's id.
  return turn === currentRequestId || turn === lastHere || Boolean(sentHere && sentHere.has(turn));
}

/**
 * Whether this page speaks a message pushed as text alone (Demopage's
 * text-only branch, which synthesises it here).  A person's turn follows
 * isTurnVoicedHere: only the device used speaks it.  A message of no person's
 * turn, a background agent's or a scheduled run's ('daemon_<goal>'), is
 * spoken as before that rule: the owner's 2026-11-23 ruling leaves proactive
 * speech unchanged until a "surface used last" signal exists, and the page
 * spoke such text before 5c8ee27d (rv_5c8e, Finding 1: with the device rule
 * alone no device spoke a reminder at all; the tablet plays clips only).  A
 * clip of a background turn still never plays (shouldPlayPushedClip), as
 * before.
 *
 * #20-D (owner 2026-12-01): a message of no person's turn that names its
 * agent (`promptId`) is spoken only where that agent is in front of a visible
 * page (agentPushPlaysHere, `front` as there); it spoke in any chat, and with
 * the window minimised.
 */
export function speaksPushedText(requestId, currentRequestId,
  sentHere = turnsStartedHere(), lastHere = lastTurnStartedHere(), {promptId, front} = {}) {
  if (isAgentPush(requestId, promptId)) return agentPushPlaysHere(promptId, front);
  const turn = clipTurnOf(requestId);
  if (turn && isBackgroundRequest(turn)) return true;
  return isTurnVoicedHere(requestId, currentRequestId, sentHere, lastHere);
}

// What a missing id reads as once a producer wrote it out: Python's
// str(None), JSON's null, JavaScript's undefined (RN ChatBubble.NO_ID_WORDS).
const NO_ID_WORDS = new Set(['none', 'null', 'undefined']);

/** The person's turn a clip names (its request id cut at the send mark), or '' for none. */
export function clipTurnOf(requestId) {
  const turn = turnIdOf(typeof requestId === 'string' ? requestId.trim() : requestId).trim();
  return !turn || NO_ID_WORDS.has(turn.toLowerCase()) ? '' : turn;
}


/**
 * The speaker state a page starts with, read from storage.
 *
 * The speaker is ON unless the person said off (owner, 15 Dec 2026: "default
 * is speaker on and not off").  Two keys can carry that "off":
 * `nunba_speech_consent` 'text_only' (quiet mode chosen) and `tts_enabled`
 * 'false' (the speaker icon switched off).  Nothing stored is not an "off".
 * Measured 2026-10-21: Demopage seeded the state from the consent alone, so a
 * reload after switching the speaker off turned it back on.
 * Measured 2026-12-15 (installed build #52): since 79936636 (21 Sep) the
 * speaker was on only with a stored 'granted'; when the stored settings were
 * lost (C: at 0 bytes, 12 Dec) the page started muted at every launch, and
 * the speaker icon's "on" (tts_enabled alone) did not survive a restart.
 *
 * `read(key)` is localStorage.getItem (injected so this stays pure); a read
 * that throws is not a person saying off, so it counts as on.
 */
export function initialTtsEnabled(read) {
  try {
    if (read('nunba_speech_consent') === 'text_only') return false;
    return read('tts_enabled') !== 'false';
  } catch (e) {
    return true;
  }
}


export function shouldSpeakLocalReply({
  ttsEnabled,
  ttsAvailable,
  responseText,
  isDraft,
  hasServerAudio,
  realtimeConnected,
}) {
  if (!ttsEnabled) return false;
  if (!ttsAvailable) return false;
  if (!responseText) return false;
  if (isDraft) return false;
  if (hasServerAudio) return false;
  // #206 / 2026-05-20 double-playback fix — server-side TTS
  // (HARTOS Tier-1 bg thread + chatbot_routes._fire_nunba_tts) ALWAYS
  // synthesizes the assistant reply and publishes audio_url via SSE
  // chat.pupit topic, ASYNC after this chat response returns.  The
  // sync resultData therefore never carries audio_url at this point,
  // and the `!hasServerAudio` guard alone is not sufficient — it lets
  // the client-side speak fire ALONGSIDE the inbound SSE audio.
  // Live evidence: frozen_debug.log 19:30:00 (server synth) +
  // 19:30:12 (client synth) producing two playbacks of identical
  // text ~12s apart.
  //
  // Correct gate: speak client-side ONLY when SSE is NOT connected.
  // When SSE is connected, the server publish IS the audio path;
  // client-side is just a fallback for the disconnected case.
  if (realtimeConnected) return false;
  return true;
}
