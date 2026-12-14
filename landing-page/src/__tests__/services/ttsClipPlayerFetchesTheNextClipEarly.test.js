/**
 * The clip that plays next is fetched while the one before it plays (#213).
 *
 * Owner, 12-08: the gap between a reply's voice pieces "shd not show as a blip or delay or
 * abrupt discontinueity".  One turn's clips play one after another on ONE shared element
 * (services/ttsAudioElement.js): the next starts only when the one before ends
 * (onended -> runNext -> start, which sets the element's src), so each piece began with its own
 * fetch.  Now the next two clips the turn has waiting are fetched as soon as they are queued, by a
 * detached element the page never plays (preload 'auto'), so the shared element finds the bytes
 * already here.  What another turn or a barge-in drops is let go.  The shared element and the
 * order of play are as before.
 *
 * Real: services/ttsClipPlayer.  Faked: the shared element, and the Audio constructor.
 */
import {
  playTtsClip, cutSpeakingTurn, _resetTtsClipPlayer,
} from '../../services/ttsClipPlayer';

const TURN = 'msg_1795789738216_6i39gd';
const OTHER = 'msg_1795789739999_zz0000';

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
    finish() {
      this.paused = true;
      this.ended = true;
      if (this.onended) this.onended();
    },
  };
}

let made;
const RealAudio = global.Audio;

beforeEach(() => {
  _resetTtsClipPlayer();
  made = [];
  global.Audio = class {
    constructor() {
      this.preload = 'none';
      this.src = '';
      made.push(this);
    }

    removeAttribute(name) {
      if (name === 'src') this.src = '';
    }
  };
});

afterEach(() => {
  global.Audio = RealAudio;
});

const fetching = () => made.filter((a) => a.src).map((a) => a.src);

test('a clip queued behind the one playing is fetched while that one plays', () => {
  const el = element();
  expect(playTtsClip(el, '/s1.wav', { requestId: TURN }, 1)).toBe('played');
  expect(playTtsClip(el, '/s2.wav', { requestId: `${TURN}-intermediate-1` }, 2)).toBe('queued');
  expect(fetching()).toEqual(['/s2.wav']);
  expect(made[0].preload).toBe('auto');
  expect(el.played).toEqual(['/s1.wav']);
});

test('the clip that plays at once is not fetched a second time', () => {
  const el = element();
  playTtsClip(el, '/s1.wav', { requestId: TURN }, 1);
  expect(made).toEqual([]);
});

test("the other transport's copy of a queued clip is fetched once", () => {
  const el = element();
  playTtsClip(el, '/s1.wav', { requestId: TURN }, 1);
  playTtsClip(el, '/s2.wav', { requestId: `${TURN}-intermediate-1` }, 2);
  expect(playTtsClip(el, '/s2.wav', { requestId: `${TURN}-intermediate-1` }, 3)).toBe('duplicate');
  expect(made).toHaveLength(1);
});

test('the next two clips are fetched, and the third when its turn is next but one', () => {
  const el = element();
  playTtsClip(el, '/s1.wav', { requestId: TURN }, 1);
  ['/s2.wav', '/s3.wav', '/s4.wav'].forEach((url, i) => (
    playTtsClip(el, url, { requestId: `${TURN}-intermediate-${i + 1}` }, 2 + i)));
  expect(fetching()).toEqual(['/s2.wav', '/s3.wav']);
  el.finish();
  expect(el.played).toEqual(['/s1.wav', '/s2.wav']);
  expect(fetching()).toEqual(['/s3.wav', '/s4.wav']);
  el.finish();
  el.finish();
  expect(el.played).toEqual(['/s1.wav', '/s2.wav', '/s3.wav', '/s4.wav']);
  expect(fetching()).toEqual([]);
});

test("another turn's clip lets go of what was being fetched for the last one", () => {
  const el = element();
  playTtsClip(el, '/s1.wav', { requestId: TURN }, 1);
  playTtsClip(el, '/s2.wav', { requestId: `${TURN}-intermediate-1` }, 2);
  expect(playTtsClip(el, '/other.wav', { requestId: OTHER }, 3)).toBe('played');
  expect(fetching()).toEqual([]);
  expect(el.played).toEqual(['/s1.wav', '/other.wav']);
});

test('a barge-in lets go of what was being fetched', () => {
  const el = element();
  playTtsClip(el, '/s1.wav', { requestId: TURN, sentenceIndex: 0, sentenceFinal: false }, 1);
  playTtsClip(el, '/s2.wav', { requestId: TURN, sentenceIndex: 1, sentenceFinal: false }, 2);
  expect(fetching()).toEqual(['/s2.wav']);
  cutSpeakingTurn();
  expect(fetching()).toEqual([]);
});

test('with no Audio constructor the queued clip still plays in its turn', () => {
  global.Audio = undefined;
  const el = element();
  playTtsClip(el, '/s1.wav', { requestId: TURN }, 1);
  expect(playTtsClip(el, '/s2.wav', { requestId: `${TURN}-intermediate-1` }, 2)).toBe('queued');
  el.finish();
  expect(el.played).toEqual(['/s1.wav', '/s2.wav']);
});
