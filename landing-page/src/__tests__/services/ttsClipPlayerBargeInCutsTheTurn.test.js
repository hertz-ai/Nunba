/**
 * A barge-in stops the rest of the message being said, and nothing else.
 *
 * HARTOS a36deb8d4 speaks a reply sentence by sentence: each sentence its own clip (and on a video
 * turn its own face) under the message's one request id, with sentence_index 0..n and
 * sentence_final on the last -- when the last sentence gives audio (be54d6a25: when it does not,
 * nothing more is sent and no final ever comes).  A whole-reply bundle carries neither field.
 *
 * The page's barge-in (Demopage cutEarlierSpeech: a typed or addressed send, or an open-mic final
 * HARTOS takes up) paused the element, and the turn's later sentences then played on (rv_a36d F3).
 * c5756875 cut the whole TURN for the session, which also silenced a typed follow-up's joined
 * answer (owner D5) and every later push of a background agent's fixed daemon_<goal> id, and it
 * left the paused clip without an end, so isPlayingResponse stayed true and the open mic was deaf
 * (review of c5756875 #1, #2).  Now the cut is the MESSAGE being said, only while it is open (its
 * last sentence seen is not final): its later sentences and faces are dropped; its final, or the
 * next message under that id (sentence 0, or a whole bundle), ends the cut; and the cut clip ends
 * through its own end path.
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
const SEND = `${TURN}-intermediate-1`; // a message the agent sent during the turn
const NEXT = 'msg_1796200009999_ef34gh';
const GOAL = 'daemon_goal_42'; // a background agent's fixed id (HARTOS chat_client)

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

/** One sentence clip's hooks, as the page passes them (Demopage playPushedTts). */
const part = (id, i, final = false, extra = {}) => ({requestId: id, sentenceIndex: i,
  sentenceFinal: final, ...extra});

beforeEach(() => _resetTtsClipPlayer());

describe('a barge-in cuts the message being said', () => {
  it("drops the open message's queued and later sentences, its final included", () => {
    const el = element();
    expect(playTtsClip(el, '/tts/a.wav?s=0', part(TURN, 0))).toBe('played');
    expect(playTtsClip(el, '/tts/a.wav?s=1', part(TURN, 1))).toBe('queued');
    cutSpeakingTurn();
    el.pause(); // what the page's barge-in does to the element
    expect(playTtsClip(el, '/tts/a.wav?s=2', part(TURN, 2))).toBe('cut');
    expect(playTtsClip(el, '/tts/a.wav?s=3', part(TURN, 3, true))).toBe('cut');
    expect(el.played).toEqual(['/tts/a.wav?s=0']);
  });

  it('the cut clip ends through its own end path, so the page is not left speaking (mic deaf)', () => {
    const el = element();
    const onEnd = jest.fn();
    playTtsClip(el, '/tts/a.wav?s=0', part(TURN, 0, false, {onEnd}));
    cutSpeakingTurn();
    expect(onEnd).toHaveBeenCalledTimes(1);
  });

  it("the open message's later face and the page's own saying of it are not started", () => {
    const el = element();
    playTtsClip(el, '/tts/a.wav?s=0', part(TURN, 0));
    cutSpeakingTurn();
    const run = jest.fn();
    expect(queueForTurn(el, TURN, run, {sentenceIndex: 1, sentenceFinal: false})).toBe('cut');
    expect(queueForTurn(el, TURN, run)).toBe('cut'); // the 5 s voiced hand-off of the same message
    expect(run).not.toHaveBeenCalled();
  });

  it("another message of the turn still plays: a typed follow-up's joined answer (owner D5)", () => {
    const el = element();
    // the agent's one-sentence update, finished, then the person types
    playTtsClip(el, '/tts/on_it.wav?s=0', part(SEND, 0, true));
    el.finish();
    cutSpeakingTurn();
    // the joined answer comes under the turn's own id
    expect(playTtsClip(el, '/tts/answer.wav?s=0', part(TURN, 0))).toBe('played');
    expect(playTtsClip(el, '/tts/answer.wav?s=1', part(TURN, 1, true))).toBe('queued');
  });

  it("a cut on one message never touches another, even mid-sentence", () => {
    const el = element();
    playTtsClip(el, '/tts/send.wav?s=0', part(SEND, 0));
    cutSpeakingTurn();
    el.pause();
    expect(playTtsClip(el, '/tts/send.wav?s=1', part(SEND, 1))).toBe('cut');
    expect(playTtsClip(el, '/tts/answer.wav?s=1', part(TURN, 1))).toBe('played');
  });

  it("a background agent's next push under the same id plays (daemon_<goal>)", () => {
    const el = element();
    playTtsClip(el, '/tts/news1.wav?s=0', part(GOAL, 0));
    cutSpeakingTurn();
    el.pause();
    expect(playTtsClip(el, '/tts/news1.wav?s=1', part(GOAL, 1))).toBe('cut');
    // two hours later: the next push starts at sentence 0
    expect(playTtsClip(el, '/tts/news2.wav?s=0', part(GOAL, 0))).toBe('played');
    expect(playTtsClip(el, '/tts/news2.wav?s=1', part(GOAL, 1))).toBe('queued');
  });

  it('a message whose final never comes (be54d6a25: a silent last sentence) cuts nothing later', () => {
    const el = element();
    playTtsClip(el, '/tts/a.wav?s=0', part(TURN, 0));
    cutSpeakingTurn();
    el.pause();
    // no more sentences of it, no final; the next turn and a whole bundle under the same id play
    expect(playTtsClip(el, '/tts/n.wav?s=0', part(NEXT, 0))).toBe('played');
    el.finish();
    expect(playTtsClip(el, '/tts/whole.wav', {requestId: TURN})).toBe('played');
  });

  it('a finished message is not cut: the person typing after a reply ends cuts nothing', () => {
    const el = element();
    playTtsClip(el, '/tts/a.wav?s=0', part(TURN, 0));
    playTtsClip(el, '/tts/a.wav?s=1', part(TURN, 1, true));
    el.finish();
    el.finish();
    cutSpeakingTurn();
    const run = jest.fn();
    expect(queueForTurn(el, TURN, run)).toBe('ran');
    expect(run).toHaveBeenCalled();
  });

  it("the page's barge-in cuts in the clip player first", () => {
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

  it("the page hands the clip player each clip's and face's place in its message", () => {
    const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8')
      .replace(/\r\n/g, '\n');
    const clip = SRC.slice(SRC.indexOf('const outcome = playTtsClip(el, data.generated_audio_url, {'));
    expect(clip.slice(0, 600)).toContain('sentenceIndex: data.sentence_index');
    expect(clip.slice(0, 600)).toContain('sentenceFinal: data.sentence_final');
    const face = SRC.slice(SRC.indexOf('queueForTurn(getTtsAudioElement(), data.request_id, () => startFace(data, stream)'));
    expect(face.slice(0, 200)).toContain('sentenceIndex: data.sentence_index');
  });
});
