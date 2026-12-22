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
import {
  playTtsClip, queueForTurn, cutSpeakingTurn, _resetTtsClipPlayer,
} from '../../services/ttsClipPlayer';

import fs from 'fs';
import path from 'path';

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
      'setAnimatingMessageIndex', 'document', 'typeWithVoice', body)(
      cutEarlierSpeechRef, () => calls.push('cut'), () => calls.push('face'),
      {isSpeaking: false}, () => {}, () => {}, {getElementById: () => null},
      () => calls.push('typing')); // #194: the cut line types on (demopageTypingFollowsTheVoice)
    cutEarlierSpeechRef.current();
    expect(calls[0]).toBe('cut'); // before the face's stop runs its handlers
    expect(calls).toContain('face');
    expect(calls).toContain('typing');
  });

  it('a second copy of a cut sentence is never said (the page gets each clip over SSE and WAMP)',
    () => {
      // review of aabc143e F1: the final's first copy ended the cut, so its second copy played.
      const el = element();
      playTtsClip(el, '/tts/a.wav?s=0', part(TURN, 0));
      cutSpeakingTurn();
      el.pause();
      expect(playTtsClip(el, '/tts/a.wav?s=1', part(TURN, 1))).toBe('cut');
      expect(playTtsClip(el, '/tts/a.wav?s=1', part(TURN, 1))).not.toBe('played');
      expect(playTtsClip(el, '/tts/a.wav?s=2', part(TURN, 2, true))).toBe('cut');
      expect(playTtsClip(el, '/tts/a.wav?s=2', part(TURN, 2, true))).not.toBe('played');
      expect(playTtsClip(el, '/tts/a.wav?s=0', part(TURN, 0))).not.toBe('played'); // a late copy
      expect(el.played).toEqual(['/tts/a.wav?s=0']);
    });

  it("a whole-reply face under a cut id plays and ends the cut; only the page's own hand-off "
    + '(no place at all) is the cut message\'s', () => {
    // review of aabc143e F2: a face bundle with no sentence fields was taken for the hand-off.
    const el = element();
    playTtsClip(el, '/tts/news1.wav?s=0', part(GOAL, 0));
    cutSpeakingTurn();
    el.pause();
    const handOff = jest.fn();
    expect(queueForTurn(el, GOAL, handOff)).toBe('cut');
    const face = jest.fn();
    expect(queueForTurn(el, GOAL, face, {sentenceIndex: undefined, sentenceFinal: undefined}))
      .toBe('ran');
    expect(face).toHaveBeenCalled();
    expect(handOff).not.toHaveBeenCalled();
  });
});

// The page itself: playPushedTts and playReply cut out of Demopage.js and run as written with the
// real clip player and device guard (the harness of demopageEveryMessageHasItsFace.test.js), so
// the sentence place the page hands the player is checked by what is played, not by its text.
describe("the page's barge-in on a reply spoken sentence by sentence", () => {
  const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8')
    .replace(/\r\n/g, '\n');
  const slice = (a, b) => {
    const i = SRC.indexOf(a);
    const j = SRC.indexOf(b, i);
    if (i < 0 || j < 0) throw new Error(`not found in Demopage.js: ${a}`);
    return SRC.slice(i, j + b.length);
  };
  const PUSHED = slice('  const playPushedTts = useCallback((data, {startAt} = {}) => {', '  }, []);');
  const FACE_AND_REPLY = slice('  const startFace = useCallback((data, stream) => {',
    '  }, [playPushedTts, startFace]);');
  const player = require('../../services/ttsClipPlayer');
  const guards = require('../../utils/ttsGuards');
  const {rememberOwnTurn} = require('../../utils/chatRetry');
  const {replyFace, addSentence, replySeconds, sentencesFrom} = require('../../utils/liveAvatar');
  const R = 'desk-sentence-turn';

  function page(mode) {
    const el = element();
    const faces = [];
    const scope = {
      useCallback: (fn) => fn,
      takeHeardTurnRef: {current: () => {}},
      shouldPlayPushedClip: guards.shouldPlayPushedClip,
      requestIdRef: {current: R},
      ttsEnabledRef: {current: true},
      agentInFront: () => ({promptId: undefined, visible: true}),
      console: {log: () => {}, error: () => {}},
      turnFaceIsPlaying: player.turnFaceIsPlaying,
      stopLiveAvatar: () => {},
      getTtsAudioElement: () => el,
      playTtsClip: player.playTtsClip,
      audioRef: {current: null},
      setIsPlayingResponse: () => {},
      typeWithClip: () => {}, // #194: the typing follows the clips (demopageTypingFollowsTheVoice)
      document: {addEventListener() {}, removeEventListener() {}},
      startLiveAvatar: ({streamUrl}) => {
        const live = {url: `blob:${streamUrl}`, stream: streamUrl, attached: false, active: true,
          grow() {}};
        faces.push(live);
        return live;
      },
      replyFace, addSentence, replySeconds, sentencesFrom,
      queueForTurn: player.queueForTurn,
      faceCameFor: player.faceCameFor,
      faceStarted: player.faceStarted,
      faceEnded: player.faceEnded,
      setVideoUrl: () => {},
      setTimeout: () => 0,
      mediaModeRef: {current: mode},
      replyFacesRef: {current: new Map()},
      liveAvatarRef: {current: null},
      idleVideoUrlRef: {current: '/idle.mp4'},
      // The page's onStart calls voiceTakesThePanel (#193); with setVideoUrl a no-op it does nothing.
      voiceTakesThePanel: () => {},
    };
    const names = Object.keys(scope);
    // eslint-disable-next-line no-new-func
    const {playReply} = new Function(...names,
      `${PUSHED}\n${FACE_AND_REPLY}\nreturn {playPushedTts, startFace, playReply};`)(
      ...names.map((n) => scope[n]));
    const say = (i, final, extra = {}) => playReply({request_id: R, action: 'TTS',
      generated_audio_url: `/tts/audio/r.wav?s=${i}`, sentence_index: i, sentence_final: final,
      ...extra});
    return {el, faces, say};
  }

  beforeEach(() => {
    try { window.localStorage.clear(); } catch (_) { /* no storage */ }
    player._resetTtsClipPlayer();
    rememberOwnTurn(R);
  });

  it('audio: the rest of the reply is not said after the person cuts in, nor its copies', () => {
    const p = page('audio');
    p.say(0, false);
    expect(p.el.played).toEqual(['/tts/audio/r.wav?s=0']);
    player.cutSpeakingTurn(); // the page's barge-in (cutEarlierSpeech)
    p.el.pause();
    p.say(1, false);
    p.say(2, true);
    p.say(2, true); // the other transport's copy
    expect(p.el.played).toEqual(['/tts/audio/r.wav?s=0']);
  });

  it("the chat panel's own copy of a clip (NunbaChatProvider) keeps the cut too", () => {
    // review rv_aabc F4: on /social/agent/:id/chat and /social/coding both surfaces are mounted;
    // the provider passed no sentence place, so its copy read as a new whole message, ended the
    // cut, and the cut reply went on talking.
    const PROVIDER = fs.readFileSync(path.join(__dirname, '..', '..', 'components', 'Social',
      'shared', 'NunbaChat', 'NunbaChatProvider.jsx'), 'utf8').replace(/\r\n/g, '\n');
    const a = PROVIDER.indexOf('    const handleTTSPush = (payload) => {');
    const b = PROVIDER.indexOf('\n    };', a);
    expect(a).toBeGreaterThan(0);
    const p = page('audio');
    // eslint-disable-next-line no-new-func
    const handleTTSPush = new Function('shouldPlayPushedClip', 'latestRequestIdRef',
      'ttsEnabledRef', 'getTtsAudioElement', 'playTtsClip', 'console', 'document',
      `${PROVIDER.slice(a, b + 7)}\nreturn handleTTSPush;`)(
      () => true, {current: R}, {current: true}, () => p.el, player.playTtsClip,
      {log: () => {}, error: () => {}}, {addEventListener() {}, removeEventListener() {}});
    const bundle = (i, final) => ({action: 'TTS', request_id: R, sentence_index: i,
      sentence_final: final, generated_audio_url: `/tts/audio/r.wav?s=${i}`});
    p.say(0, false);
    player.cutSpeakingTurn();
    p.el.pause();
    handleTTSPush({data: bundle(1, false)});
    p.say(1, false);
    handleTTSPush({data: bundle(2, true)});
    p.say(2, true);
    expect(p.el.played).toEqual(['/tts/audio/r.wav?s=0']);
  });

  it('video: the cut reply shows no more sentence faces', () => {
    const p = page('video');
    p.say(0, false, {generated_video_url: '/face/0'});
    expect(p.faces.map((f) => f.stream)).toEqual(['/face/0']);
    player.cutSpeakingTurn();
    p.say(1, false, {generated_video_url: '/face/1'});
    p.say(2, true, {generated_video_url: '/face/2'});
    expect(p.faces.map((f) => f.stream)).toEqual(['/face/0']);
  });
});
