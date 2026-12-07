/**
 * #206 backfill — pin the local-reply speak-guard contract.
 *
 * Extracted from Demopage.handleSend so the guards are testable
 * without React Testing Library.  See ttsGuards.js for the design
 * doc.
 */

const {
  shouldSpeakLocalReply,
  isDraftReply,
  hasServerAudioPayload,
  shouldPlayPushedClip,
} = require('../../utils/ttsGuards');


describe('#206 isDraftReply', () => {
  test('true when speculation_id + expert_pending both present', () => {
    expect(isDraftReply({
      speculation_id: 'spec-1',
      expert_pending: true,
    })).toBe(true);
  });

  test('false when only speculation_id present', () => {
    expect(isDraftReply({speculation_id: 'spec-1'})).toBe(false);
  });

  test('false when only expert_pending present', () => {
    expect(isDraftReply({expert_pending: true})).toBe(false);
  });

  test('false on null/empty resultData', () => {
    expect(isDraftReply(null)).toBe(false);
    expect(isDraftReply(undefined)).toBe(false);
    expect(isDraftReply({})).toBe(false);
  });
});


describe('#206 hasServerAudioPayload', () => {
  test('detects audio_url', () => {
    expect(hasServerAudioPayload({audio_url: '/tts/a.wav'})).toBe(true);
  });

  test('detects aud_url (alt key)', () => {
    expect(hasServerAudioPayload({aud_url: '/tts/a.wav'})).toBe(true);
  });

  test('detects nested video_link.aud_url (SSE shape)', () => {
    expect(hasServerAudioPayload({
      video_link: {aud_url: '/tts/a.wav'},
    })).toBe(true);
  });

  test('false when no audio keys present', () => {
    expect(hasServerAudioPayload({text: 'just text'})).toBe(false);
  });

  test('false on null/empty input', () => {
    expect(hasServerAudioPayload(null)).toBe(false);
    expect(hasServerAudioPayload({})).toBe(false);
  });
});


describe('#206 shouldSpeakLocalReply', () => {
  const baseOpts = {
    ttsEnabled: true,
    ttsAvailable: true,
    responseText: 'Hi there!',
    isDraft: false,
    hasServerAudio: false,
    realtimeConnected: false,  // SSE disconnected — client is the fallback
  };

  test('allows speak when SSE disconnected AND all other conditions met', () => {
    expect(shouldSpeakLocalReply(baseOpts)).toBe(true);
  });

  test('blocks when SSE is connected (server delivers audio via SSE)', () => {
    expect(shouldSpeakLocalReply({...baseOpts, realtimeConnected: true}))
      .toBe(false);
  });

  test('blocks when ttsEnabled=false', () => {
    expect(shouldSpeakLocalReply({...baseOpts, ttsEnabled: false}))
      .toBe(false);
  });

  test('blocks when ttsAvailable=false (engine still loading)', () => {
    expect(shouldSpeakLocalReply({...baseOpts, ttsAvailable: false}))
      .toBe(false);
  });

  test('blocks when responseText is empty/null', () => {
    expect(shouldSpeakLocalReply({...baseOpts, responseText: ''}))
      .toBe(false);
    expect(shouldSpeakLocalReply({...baseOpts, responseText: null}))
      .toBe(false);
  });

  test('blocks draft (expert reply still pending)', () => {
    expect(shouldSpeakLocalReply({...baseOpts, isDraft: true})).toBe(false);
  });

  test('blocks when backend already shipped audio', () => {
    expect(shouldSpeakLocalReply({...baseOpts, hasServerAudio: true}))
      .toBe(false);
  });

  test('all-blocked combos return false', () => {
    expect(shouldSpeakLocalReply({
      ttsEnabled: false,
      ttsAvailable: false,
      responseText: '',
      isDraft: true,
      hasServerAudio: true,
      realtimeConnected: true,
    })).toBe(false);
  });
});


// Whether a server-pushed clip (SSE 'tts' or WAMP, Demopage.playPushedTts)
// plays: the speaker is on, and the clip is of a turn this device sent (or of
// no person's turn).  Owner 2026-12-02 (D5): the page's "only the current
// turn speaks" rule is removed ("remove things that breaks things"): all 15
// clips the desktop skipped that day were skipped by it (none by the device
// rule), among them the joined answer published under the first message's
// id (10:52:34, three clips).
describe('shouldPlayPushedClip', () => {
  const first = 'msg_1760160492473_k3j9x1';
  const second = 'msg_1760160521422_a1b2c3';
  const clip = (requestId) => ({generated_audio_url: '/tts/audio/a.wav', request_id: requestId});
  const ON = true;
  const bothSentHere = new Set([first, second]);

  test("the current turn's clip plays", () => {
    expect(shouldPlayPushedClip(clip(second), second, ON)).toBe(true);
  });

  test("an earlier turn's clip plays after a newer turn was sent from this device", () => {
    expect(shouldPlayPushedClip(clip(first), second, ON, bothSentHere, second)).toBe(true);
  });

  test("the joined answer, published under the first message's id, plays while the second is current", () => {
    expect(shouldPlayPushedClip(clip(`${first}-intermediate-1`), second, ON, bothSentHere, second)).toBe(true);
  });

  test("a background agent's clip never plays, with or without a turn of our own", () => {
    expect(shouldPlayPushedClip(clip('daemon_goal_20260412_235046_b18bba6f'), second, ON)).toBe(false);
    expect(shouldPlayPushedClip(clip('daemon_goal_20260412_235046_b18bba6f'), null, ON)).toBe(false);
  });

  test('a clip with no id plays, with or without a turn of our own', () => {
    expect(shouldPlayPushedClip(clip(undefined), second, ON)).toBe(true);
    expect(shouldPlayPushedClip(clip(undefined), null, ON)).toBe(true);
  });

  // Owner 2026-11-23: "Only the device you used".  A clip arriving before the
  // page has a turn is another device's turn's unless this page started it
  // (pages/demopageVoiceOnTheDeviceUsed.test.js).
  test('a clip of a turn this page did not start does not play, even before the page has a turn', () => {
    expect(shouldPlayPushedClip(clip(first), null, ON, new Set())).toBe(false);
    expect(shouldPlayPushedClip(clip(first), null, ON, new Set([first]))).toBe(true);
  });

  test('nothing plays without a clip url', () => {
    expect(shouldPlayPushedClip({request_id: second}, second, ON)).toBe(false);
    expect(shouldPlayPushedClip(null, second, ON)).toBe(false);
    expect(shouldPlayPushedClip(undefined, null, ON)).toBe(false);
  });

  // 2026-10-21, measured on the installed app: with the speaker toggle OFF,
  // the server still synthesised the reply and the page logged "[TTS] Clip
  // played" -- the toggle only gated the client-side fallback speak, which
  // never runs while SSE is connected.  The toggle is the user's word on
  // hearing the reply, so it gates the pushed clip too.
  test("with the speaker off, not even the current turn's clip plays", () => {
    expect(shouldPlayPushedClip(clip(second), second, false)).toBe(false);
    expect(shouldPlayPushedClip(clip(undefined), null, false)).toBe(false);
  });

  test('the speaker state is required: a caller that leaves it out plays nothing', () => {
    expect(shouldPlayPushedClip(clip(second), second)).toBe(false);
  });
});
