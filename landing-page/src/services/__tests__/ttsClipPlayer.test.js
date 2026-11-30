/**
 * One player for a TTS clip.  The same clip reaches Demopage over two
 * transports (SSE -> realtimeService 'tts', WAMP -> handleDataReceived), and
 * each used to load the shared <audio> element itself.  A second `src`
 * assignment aborts the first play() ("The play() request was interrupted by a
 * new load request" -- seen in the owner's console 2026-10-02), so the reply
 * was synthesized, delivered twice, and heard never.
 */
import { playTtsClip, _resetTtsClipPlayer } from '../ttsClipPlayer';

function fakeAudio() {
  const el = {
    srcAssignments: [],
    plays: 0,
    paused: true,
    set src(v) { this.srcAssignments.push(v); },
    get src() { return this.srcAssignments[this.srcAssignments.length - 1] || ''; },
    play() { this.plays += 1; this.paused = false; return Promise.resolve(); },
  };
  return el;
}

beforeEach(() => _resetTtsClipPlayer());

test('the same clip delivered twice loads the element once and plays once', () => {
  const el = fakeAudio();
  expect(playTtsClip(el, '/tts/audio/a.wav')).toBe('played');
  expect(playTtsClip(el, '/tts/audio/a.wav')).toBe('duplicate');
  expect(el.srcAssignments).toEqual(['/tts/audio/a.wav']);
  expect(el.plays).toBe(1);
});

test('a different clip is a new load', () => {
  const el = fakeAudio();
  playTtsClip(el, '/tts/audio/a.wav');
  expect(playTtsClip(el, '/tts/audio/b.wav')).toBe('played');
  expect(el.srcAssignments).toEqual(['/tts/audio/a.wav', '/tts/audio/b.wav']);
});

test('the same clip again after the dedup window plays again', () => {
  const el = fakeAudio();
  playTtsClip(el, '/tts/audio/a.wav', {}, 1000);
  expect(playTtsClip(el, '/tts/audio/a.wav', {}, 1000 + 31000)).toBe('played');
});

test('no element or no url is a no-op, never a throw', () => {
  expect(playTtsClip(null, '/x.wav')).toBe('no-element');
  expect(playTtsClip(fakeAudio(), '')).toBe('no-url');
});

test('startAt: a reply whose face was cut is heard from where the face stopped', () => {
  // critic review 29 Nov: a face stream cut mid-reply lost the rest of the reply.
  const el = fakeAudio();
  el.readyState = 0;
  const listeners = {};
  el.addEventListener = (ev, fn) => { listeners[ev] = fn; };
  playTtsClip(el, '/tts/audio/a.wav', { startAt: 3.2 });
  expect(el.currentTime).toBeUndefined(); // not seekable before its metadata
  listeners.loadedmetadata();
  expect(el.currentTime).toBe(3.2);
  expect(el.plays).toBe(1);
  const ready = fakeAudio();
  ready.readyState = 1;
  playTtsClip(ready, '/tts/audio/b.wav', { startAt: 1.5 });
  expect(ready.currentTime).toBe(1.5);
  const plain = fakeAudio();
  playTtsClip(plain, '/tts/audio/c.wav');
  expect(plain.currentTime).toBeUndefined(); // no startAt: from the start, as before
});

test('a rejected play() reports through onError', async () => {
  const el = fakeAudio();
  el.play = () => Promise.reject(new Error('blocked'));
  const onError = jest.fn();
  playTtsClip(el, '/tts/audio/a.wav', { onError });
  await Promise.resolve();
  await Promise.resolve();
  expect(onError).toHaveBeenCalled();
});
