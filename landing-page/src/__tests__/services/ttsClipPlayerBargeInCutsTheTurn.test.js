/**
 * A barge-in stops ALL of the interrupted reply's speech, also its sentences still to come.
 *
 * HARTOS a36deb8d4 speaks a reply sentence by sentence: each sentence its own clip (and on a video
 * turn its own face) under the reply's one request id, sent as soon as it is synthesized.  With one
 * clip per reply, the page's barge-in (Demopage cutEarlierSpeech: a typed or addressed send, or an
 * open-mic final HARTOS takes up) stopped the whole reply.  With n clips it did not: it paused the
 * element, which then never reported an end, the turn's queue stayed, and the next sentence to
 * arrive found nothing "speaking", started at once, and on its end played what was queued -- the
 * interrupted reply went on talking after the person cut in (rv_a36d F3, via hevolve-66e6 12-03:
 * keep the parent's behaviour).
 *
 * Real: services/ttsClipPlayer with constants/chatBubble.turnIdOf, and the barge-in function cut out
 * of Demopage.js.  Faked: the audio element (src, paused/ended, play, onended).
 */
import fs from 'fs';
import path from 'path';
import {
  playTtsClip, queueForTurn, cutSpeakingTurn, _resetTtsClipPlayer,
} from '../../services/ttsClipPlayer';

const TURN = 'msg_1796200000000_ab12cd';
const NEXT = 'msg_1796200009999_ef34gh';

function element() {
  return {
    src: '',
    paused: true,
    ended: false,
    played: [],
    onended: null,
    onerror: null,
    play() {
      this.paused = false;
      this.ended = false;
      this.played.push(this.src);
      return Promise.resolve();
    },
    pause() { this.paused = true; },
    finish() {
      this.paused = true;
      this.ended = true;
      if (this.onended) this.onended();
    },
  };
}

beforeEach(() => _resetTtsClipPlayer());

describe('a barge-in cuts the turn being said', () => {
  it("drops the reply's queued sentences and every later one", () => {
    const el = element();
    expect(playTtsClip(el, '/tts/s0.wav', {requestId: TURN})).toBe('played');
    expect(playTtsClip(el, '/tts/s1.wav', {requestId: TURN})).toBe('queued');
    cutSpeakingTurn();
    el.pause(); // what the page's barge-in does to the element
    expect(playTtsClip(el, '/tts/s2.wav', {requestId: TURN})).toBe('cut');
    el.finish(); // a late end of the cut clip starts nothing
    expect(el.played).toEqual(['/tts/s0.wav']);
  });

  it("a face of the cut reply is not started", () => {
    const el = element();
    playTtsClip(el, '/tts/s0.wav', {requestId: TURN});
    cutSpeakingTurn();
    const run = jest.fn();
    expect(queueForTurn(el, TURN, run)).toBe('cut');
    expect(run).not.toHaveBeenCalled();
  });

  it('the next turn speaks as before', () => {
    const el = element();
    playTtsClip(el, '/tts/s0.wav', {requestId: TURN});
    cutSpeakingTurn();
    el.pause();
    expect(playTtsClip(el, '/tts/n0.wav', {requestId: NEXT})).toBe('played');
    expect(playTtsClip(el, '/tts/n1.wav', {requestId: NEXT})).toBe('queued');
    el.finish();
    expect(el.played).toEqual(['/tts/s0.wav', '/tts/n0.wav', '/tts/n1.wav']);
  });

  it("the page's barge-in cuts the turn in the clip player", () => {
    const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8')
      .replace(/\r\n/g, '\n');
    const start = SRC.indexOf('  cutEarlierSpeechRef.current = () => {');
    expect(start).toBeGreaterThan(0);
    const body = SRC.slice(start, SRC.indexOf('\n  };', start) + 5);
    const calls = [];
    const cutEarlierSpeechRef = {};
    // eslint-disable-next-line no-new-func
    new Function('cutEarlierSpeechRef', 'cutSpeakingTurn', 'stopLiveAvatar', 'tts', 'setDuration',
      'setAnimatingMessageIndex', 'document', body)(
      cutEarlierSpeechRef, () => calls.push('cut'), () => calls.push('face'),
      {isSpeaking: false}, () => {}, () => {}, {getElementById: () => null});
    cutEarlierSpeechRef.current();
    expect(calls[0]).toBe('cut'); // before the face's stop runs its handlers
    expect(calls).toContain('face');
  });
});
