/**
 * Every clip the page plays logs when it starts and when it ends.
 *
 * Owner, 2026-12-18 ~09:44 IST, installed build #56: "two audio playing
 * simultaneously sometime".  The day's log could not show it: a clip that
 * plays at once logs "[TTS] Clip played" (Demopage), but a clip that waited
 * in the queue starts later through runNext -> start() with no line, and no
 * clip logs its end.  8 clips were queued that morning and their starts are
 * nowhere.  Owner, same day, on logging every start and end: "you do it".
 *
 * The lines hold the clip's url and request id, never its words, and are
 * written where every clip starts (start()), so a clip played at once and a
 * clip from the queue log alike.
 *
 * Real: services/ttsClipPlayer.playTtsClip with constants/chatBubble.turnIdOf.
 * Faked: the audio element (src, paused/ended, play, onended, onerror).
 */
import { playTtsClip, _resetTtsClipPlayer } from '../../services/ttsClipPlayer';

const TURN = 'msg_1797567103505_78jmfu';

function element() {
  return {
    src: '',
    paused: true,
    ended: false,
    onended: null,
    onerror: null,
    onpause: null,
    play() {
      this.paused = false;
      this.ended = false;
      return Promise.resolve();
    },
    finish() {
      this.paused = true;
      this.ended = true;
      if (this.onended) this.onended();
    },
    fail() {
      this.paused = true;
      if (this.onerror) this.onerror();
    },
    // What the page does to stop a clip: the browser then fires 'pause'.
    pause() {
      this.paused = true;
      if (this.onpause) this.onpause();
    },
  };
}

let lines;
let spy;

beforeEach(() => {
  _resetTtsClipPlayer();
  lines = [];
  spy = jest.spyOn(console, 'log').mockImplementation((...a) => { lines.push(a.join(' ')); });
});

afterEach(() => spy.mockRestore());

const starts = () => lines.filter((l) => l.startsWith('[TTS] Clip starts'));
const ends = () => lines.filter((l) => l.startsWith('[TTS] Clip ends'));

test('a clip played at once logs its start and its end, with its url and request id', () => {
  // RED at Nunba 37182a24f: no line.
  const el = element();
  playTtsClip(el, '/tts/audio/a.wav', { requestId: TURN }, 1000);
  expect(starts()).toHaveLength(1);
  expect(starts()[0]).toContain('/tts/audio/a.wav');
  expect(starts()[0]).toContain(TURN);
  expect(ends()).toHaveLength(0);
  el.finish();
  expect(ends()).toHaveLength(1);
  expect(ends()[0]).toContain('/tts/audio/a.wav');
  expect(ends()[0]).toContain(TURN);
});

test('a clip that waited in the queue logs its start when it starts, not when it arrived', () => {
  // RED at Nunba 37182a24f: THE EXACT CASE, a queued clip started with no line.
  const el = element();
  playTtsClip(el, '/tts/audio/q1.wav', { requestId: `${TURN}-intermediate-1` }, 1000);
  expect(playTtsClip(el, '/tts/audio/q2.wav',
    { requestId: `${TURN}-intermediate-2` }, 1100)).toBe('queued');
  expect(starts().map((l) => l.includes('q2.wav'))).toEqual([false]);
  el.finish();
  // The first ended before the second started: the order the lines are in.
  const order = lines.filter((l) => /^\[TTS\] Clip (starts|ends)/.test(l))
    .map((l) => `${l.includes('starts') ? 'start' : 'end'} ${l.includes('q1.wav') ? 'q1' : 'q2'}`);
  expect(order).toEqual(['start q1', 'end q1', 'start q2']);
  expect(starts()[1]).toContain(`${TURN}-intermediate-2`);
});

test('a clip that errors logs its end too', () => {
  // RED at Nunba 37182a24f: no line.
  const el = element();
  playTtsClip(el, '/tts/audio/a.wav', { requestId: TURN }, 1000);
  el.fail();
  expect(ends()).toHaveLength(1);
});

test('a clip another turn replaced logs that it was replaced', () => {
  // RED at Nunba 37182a24f: no line.  Assigning src cuts the clip playing
  // and its 'ended' never fires, so without this its end would be missing.
  const el = element();
  playTtsClip(el, '/tts/audio/old.wav', { requestId: TURN }, 1000);
  playTtsClip(el, '/tts/audio/new.wav', { requestId: 'msg_1797567147006_9mw84w' }, 2000);
  const replaced = lines.filter((l) => l.startsWith('[TTS] Clip replaced'));
  expect(replaced).toHaveLength(1);
  expect(replaced[0]).toContain('/tts/audio/old.wav');
  expect(replaced[0]).toContain(TURN);
  expect(starts()).toHaveLength(2);
});

test('a clip the page paused logs that it was paused, and is not later named as replaced', () => {
  // RED at Nunba 786627f8: no line for the pause.  Review rv_cliplog1218 F1 + F2: the log is
  // read from the element, so a clip that was paused is not reported as cut by the next one.
  const el = element();
  playTtsClip(el, '/tts/audio/a.wav', { requestId: TURN }, 1000);
  el.pause();
  const paused = lines.filter((l) => l.startsWith('[TTS] Clip paused'));
  expect(paused).toHaveLength(1);
  expect(paused[0]).toContain('/tts/audio/a.wav');
  expect(paused[0]).toContain(TURN);
  playTtsClip(el, '/tts/audio/b.wav', { requestId: 'msg_1797567147006_9mw84w' }, 31000);
  expect(lines.filter((l) => l.startsWith('[TTS] Clip replaced'))).toHaveLength(0);
});

test('a clip that ended on its own logs no pause', () => {
  // GUARD: a natural end fires 'pause' in a browser too; only "ends" is logged for it.
  const el = element();
  playTtsClip(el, '/tts/audio/a.wav', { requestId: TURN }, 1000);
  el.paused = true;
  el.ended = true;
  if (el.onpause) el.onpause();
  el.onended();
  expect(lines.filter((l) => l.startsWith('[TTS] Clip paused'))).toHaveLength(0);
  expect(ends()).toHaveLength(1);
});

test('the callbacks a clip had still run, once each', () => {
  // GUARD at Nunba 37182a24f: the lines change nothing a caller sees.
  const el = element();
  const seen = [];
  expect(playTtsClip(el, '/tts/audio/a.wav', {
    requestId: TURN, onStart: () => seen.push('start'), onEnd: () => seen.push('end'),
  }, 1000)).toBe('played');
  el.finish();
  expect(seen).toEqual(['start', 'end']);
});
