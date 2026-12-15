/**
 * utils/liveAvatar: one live talking-avatar reply at a time, stoppable from the page's one
 * stop, never started before its buffer rule allows, and never leaving a reply unheard.
 *
 * The buffer rule: buffered ahead >= remaining * (1/(rate*0.85) - 1) + 0.3 s, so playback
 * never catches the generator mid-sentence; a whole buffered stream plays at once; an unknown
 * speed holds rather than guesses.
 */
import {NO_DATA_S, neededAhead, startLiveAvatar, stopLiveAvatar} from '../../utils/liveAvatar';

describe('neededAhead', () => {
  it('starts at once (0.3 s) when generation is comfortably faster than real time', () => {
    expect(neededAhead(10, 2.0, false)).toBeCloseTo(0.3, 5);
  });

  it('waits long enough to cover the rest when generation is slower than real time', () => {
    expect(neededAhead(10, 1.0, false)).toBeCloseTo(10 * (1 / 0.85 - 1) + 0.3, 5);
  });

  it('needs more buffer the more of the reply is left', () => {
    expect(neededAhead(20, 0.8, false)).toBeGreaterThan(neededAhead(5, 0.8, false));
  });

  it('holds when the speed is unknown', () => {
    expect(neededAhead(5, null, false)).toBe(Infinity);
  });

  it('plays straight away once the whole stream is buffered', () => {
    expect(neededAhead(5, null, true)).toBe(0.02);
    expect(neededAhead(0, 0.5, false)).toBe(0.02);
  });
});

// ── fakes: MediaSource, the agent's <video>, fetch ───────────────────────────────────────
// Closer to a browser than a stub: the MediaSource opens a tick after it is attached (as
// 'sourceopen' does), appends complete a tick later with `updating` set meanwhile, and the
// element can fire events of its PREVIOUS source after the new one is set.

class FakeSourceBuffer extends EventTarget {
  constructor(video) {
    super();
    this.updating = false;
    this.video = video;
  }

  appendBuffer(bytes) {
    this.updating = true;
    setTimeout(() => {
      this.video.bufferedEnd += bytes.length / 10; // 10 bytes = 1 s of media
      this.updating = false;
      this.dispatchEvent(new Event('updateend'));
    }, 0);
  }
}

let lastMS;
class FakeMediaSource extends EventTarget {
  static isTypeSupported() {
    return true;
  }

  constructor() {
    super();
    this.readyState = 'closed';
    this.ended = false;
    lastMS = this;
    setTimeout(() => {
      this.readyState = 'open';
      this.dispatchEvent(new Event('sourceopen'));
    }, 0);
  }

  addSourceBuffer() {
    this.sb = new FakeSourceBuffer(this.video);
    return this.sb;
  }

  endOfStream() {
    this.ended = true;
    this.readyState = 'ended';
  }
}

function fakeVideo(url) {
  const v = new EventTarget();
  Object.assign(v, {
    autoplay: true,
    muted: true,
    paused: true,
    currentTime: 0,
    isConnected: true,
    bufferedEnd: 0,
    src: url || '',
    play: jest.fn(() => {
      v.paused = false;
      v.dispatchEvent(new Event('play'));
      return Promise.resolve();
    }),
    pause: jest.fn(() => {
      v.paused = true;
    }),
  });
  Object.defineProperty(v, 'buffered', {
    get: () => ({length: v.bufferedEnd > 0 ? 1 : 0, end: () => v.bufferedEnd}),
  });
  return v;
}

function streamOf(chunks, {failAfter = null} = {}) {
  let i = 0;
  return {
    ok: true,
    body: {
      getReader: () => ({
        read: () => {
          if (failAfter !== null && i >= failAfter) return Promise.reject(new Error('relay timed out'));
          if (i >= chunks.length) return Promise.resolve({done: true});
          return Promise.resolve({done: false, value: chunks[i++]});
        },
      }),
    },
  };
}

const neverEnding = () => ({ok: true, body: {getReader: () => ({read: () => new Promise(() => {})})}});

const flush = async (n = 20) => {
  for (let k = 0; k < n; k++) {
    // eslint-disable-next-line no-await-in-loop
    await Promise.resolve();
    jest.advanceTimersByTime(1);
  }
};

const STREAM = '/avatar/live/abcdef012345.mp4';

describe('the live player', () => {
  const realMS = window.MediaSource;
  const realFetch = global.fetch;
  const realCreate = URL.createObjectURL;
  const realRevoke = URL.revokeObjectURL;
  let deletes;

  beforeEach(() => {
    jest.useFakeTimers();
    window.MediaSource = FakeMediaSource;
    URL.createObjectURL = jest.fn(() => 'blob:' + Math.random());
    URL.revokeObjectURL = jest.fn();
    deletes = [];
    localStorage.removeItem('nunba_avatar_rate');
  });
  afterEach(() => {
    stopLiveAvatar();
    jest.useRealTimers();
    window.MediaSource = realMS;
    global.fetch = realFetch;
    URL.createObjectURL = realCreate;
    URL.revokeObjectURL = realRevoke;
    localStorage.removeItem('nunba_avatar_rate');
  });

  const fetchWith = (stream) => {
    global.fetch = jest.fn((url, opts = {}) => {
      if (opts.method === 'DELETE') {
        deletes.push(url);
        return Promise.resolve({ok: true});
      }
      return Promise.resolve(typeof stream === 'function' ? stream() : stream);
    });
  };
  const start = (cbs = {}, seconds = 4, element = {}) => {
    const p = startLiveAvatar({streamUrl: STREAM, seconds});
    const v = Object.assign(fakeVideo(p.url), element);
    lastMS.video = v;
    p.attach(v, cbs);
    return {p, v};
  };

  it('gives no player without a stream, MSE, or H.264 + AAC, so the reply is heard', () => {
    expect(startLiveAvatar({streamUrl: '', seconds: 4})).toBeNull();
    window.MediaSource = undefined;
    expect(startLiveAvatar({streamUrl: STREAM, seconds: 4})).toBeNull();
    window.MediaSource = {isTypeSupported: () => false};
    expect(startLiveAvatar({streamUrl: STREAM, seconds: 4})).toBeNull();
  });

  // Owner 12-04: "the actual streaming playback shd be non muted and normal": the reply's face is
  // heard unmuted at full volume, whatever an element was left at before.
  it('plays the reply unmuted at normal volume', () => {
    fetchWith(neverEnding);
    const {v} = start({}, 4, {volume: 0.2});
    expect(v.muted).toBe(false);
    expect(v.volume).toBe(1);
  });

  it("turns the element's autoplay off and undoes anyone else's play()", () => {
    fetchWith(neverEnding);
    const {v} = start();
    expect(v.autoplay).toBe(false);
    expect(v.muted).toBe(false);
    v.pause.mockClear();
    v.play(); // e.g. a canplay listener left behind by the idle video
    expect(v.pause).toHaveBeenCalled();
    expect(v.paused).toBe(true);
  });

  it("stopLiveAvatar (the page's one stop) silences it, tells the server, lets go, and says so", () => {
    fetchWith(neverEnding);
    const onStop = jest.fn();
    const onEnd = jest.fn();
    const onFail = jest.fn();
    const {p, v} = start({onEnd, onFail, onStop});
    expect(stopLiveAvatar()).toBe(true);
    expect(v.pause).toHaveBeenCalled();
    expect(v.muted).toBe(true);
    expect(deletes).toEqual([STREAM]);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith(p.url);
    expect(onStop).toHaveBeenCalledTimes(1);
    expect(onEnd).not.toHaveBeenCalled();
    expect(onFail).not.toHaveBeenCalled();
    expect(p.active).toBe(false);
    expect(stopLiveAvatar()).toBe(false); // nothing left playing
  });

  it('a new reply stops the one before it', () => {
    fetchWith(neverEnding);
    const onStop = jest.fn();
    const first = startLiveAvatar({streamUrl: '/avatar/live/aaaaaaaaaaaa.mp4', seconds: 4});
    first.attach(fakeVideo(first.url), {onStop});
    startLiveAvatar({streamUrl: '/avatar/live/bbbbbbbbbbbb.mp4', seconds: 4});
    expect(deletes).toEqual(['/avatar/live/aaaaaaaaaaaa.mp4']);
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it('a late event of the previous source does not end the new reply', () => {
    fetchWith(neverEnding);
    const onFail = jest.fn();
    const {v} = start({onFail});
    v.dispatchEvent(new Event('emptied')); // queued by the src change, before sourceopen
    v.dispatchEvent(new Event('error'));
    expect(onFail).not.toHaveBeenCalled();
  });

  it('an element the page removed is stopped and never played again', async () => {
    fetchWith(streamOf([new Uint8Array(50)]));
    const onStop = jest.fn();
    const {v} = start({onStop});
    await flush();
    v.isConnected = false;
    v.play.mockClear();
    jest.advanceTimersByTime(500);
    expect(v.play).not.toHaveBeenCalled();
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it('holds while a slow stream cannot cover the rest, and plays the whole stream once it is in', async () => {
    localStorage.setItem('nunba_avatar_rate', '0.9'); // a little slower than real time, remembered
    let release;
    const gate = new Promise((r) => { release = r; });
    let i = 0;
    fetchWith(() => ({
      ok: true,
      body: {
        getReader: () => ({
          read: () => {
            i += 1;
            if (i === 1) return Promise.resolve({done: false, value: new Uint8Array(10)});
            return gate.then(() => ({done: true}));
          },
        }),
      },
    }));
    const {v} = start({}, 20);
    await flush(8);
    jest.advanceTimersByTime(1000); // ten decision ticks with 1 s buffered, 19 s still to come
    expect(v.play).not.toHaveBeenCalled(); // at 0.9x it would catch the generator: hold
    release();
    await flush(20); // the stream ended: what is buffered is all of it
    jest.advanceTimersByTime(250); // the next decision ticks (every 100 ms)
    expect(v.play).toHaveBeenCalled();
  });

  // Live 12-08 19:53:51 (#382): the face caught up with its stream and paused at the buffer end;
  // the server then closed the stream normally.  Nothing restarted a paused face with nothing left
  // ahead, and a paused element never fires 'ended', so the reply never ended and the page kept
  // the mic deaf until a reload.  The stream's own close ends the face.
  it('a face paused at its buffer end ends when its stream closes (#382)', async () => {
    let release;
    const gate = new Promise((r) => { release = r; });
    let i = 0;
    fetchWith(() => ({
      ok: true,
      body: {
        getReader: () => ({
          read: () => {
            i += 1;
            if (i === 1) return Promise.resolve({done: false, value: new Uint8Array(30)});
            return gate.then(() => ({done: true}));
          },
        }),
      },
    }));
    const onEnd = jest.fn();
    const onFail = jest.fn();
    const {v} = start({onEnd, onFail}, 3);
    await flush(10);
    jest.advanceTimersByTime(250); // the whole 3 s reply is buffered: it plays
    expect(v.play).toHaveBeenCalled();
    v.dispatchEvent(new Event('playing'));
    v.currentTime = 3; // it played to the end of what came
    jest.advanceTimersByTime(100); // the buffer rule pauses it there: the stream is still open
    expect(v.paused).toBe(true);
    release(); // the server closes the stream
    await flush(20);
    jest.advanceTimersByTime(250);
    expect(onEnd).toHaveBeenCalledTimes(1);
    expect(onEnd).toHaveBeenCalledWith({natural: false, playedS: 3, cut: false});
    expect(onFail).not.toHaveBeenCalled();
    expect(deletes).toEqual([]); // the whole stream arrived: nothing to stop on the server
  });

  // #68 (owner 11-30: every playback logged) and #213: when a face starts is the one stage of the
  // first voice that no log measured (journey-validator, 12 Dec).  Its first play says how long it
  // waited and what the buffer rule asked for.  [TTS] is the tag the page forwards to the app log
  // (Demopage's console bridge); a play() the browser refuses, and a resume after a pause, do not
  // say it again (rv_213B: a refused play() logged it on every 100 ms tick).
  it("logs a face's start once, with how long it waited (#213, #68)", async () => {
    const log = jest.spyOn(console, 'log').mockImplementation(() => {});
    try {
      const gate = new Promise(() => {}); // the stream stays open
      let i = 0;
      fetchWith(() => ({
        ok: true,
        body: {
          getReader: () => ({
            read: () => {
              i += 1;
              if (i === 1) return Promise.resolve({done: false, value: new Uint8Array(30)});
              return gate;
            },
          }),
        },
      }));
      let calls = 0;
      const play = jest.fn(function play() {
        calls += 1;
        if (calls === 1) return Promise.reject(new Error('NotAllowedError')); // refused once
        this.paused = false;
        this.dispatchEvent(new Event('play'));
        return Promise.resolve();
      });
      const {v} = start({}, 3, {play});
      await flush(10);
      jest.advanceTimersByTime(250); // the whole 3 s reply is buffered: refused, then plays
      await flush(5);
      const lines = () => log.mock.calls.map((c) => c.join(' '))
        .filter((s) => s.includes('[TTS] Face starts'));
      expect(v.play).toHaveBeenCalledTimes(2);
      v.dispatchEvent(new Event('playing'));
      expect(lines()).toHaveLength(1);
      expect(lines()[0]).toContain(STREAM);
      expect(lines()[0]).toMatch(/ms after its first data/);
      v.pause(); // paused (e.g. a stall), then resumed by the rule
      jest.advanceTimersByTime(100);
      expect(v.play).toHaveBeenCalledTimes(3);
      expect(lines()).toHaveLength(1);
    } finally {
      log.mockRestore();
    }
  });

  // A face waits for its next sentence while its stream stays open: a 12.4 s gap between
  // sentences was measured on 12-03.  Only the stream's close ends it (rv_mic F6).
  it('a face paused at its buffer end waits while its stream is still open', async () => {
    let i = 0;
    fetchWith(() => ({
      ok: true,
      body: {
        getReader: () => ({
          read: () => {
            i += 1;
            if (i === 1) return Promise.resolve({done: false, value: new Uint8Array(30)});
            return new Promise(() => {}); // the next sentence has not been voiced yet
          },
        }),
      },
    }));
    const onEnd = jest.fn();
    const onFail = jest.fn();
    const {p, v} = start({onEnd, onFail}, 3);
    await flush(10);
    jest.advanceTimersByTime(250);
    v.dispatchEvent(new Event('playing'));
    v.currentTime = 3;
    jest.advanceTimersByTime(100);
    expect(v.paused).toBe(true);
    p.grow(6); // the next sentence's bundle says the reply runs to 6 s
    jest.advanceTimersByTime(13000);
    expect(onEnd).not.toHaveBeenCalled();
    expect(onFail).not.toHaveBeenCalled();
    expect(p.active).toBe(true);
    expect(deletes).toEqual([]);
  });

  it('a stream that fails before any of it arrived falls back to the audio, once, and stops the server', async () => {
    fetchWith(streamOf([], {failAfter: 0}));
    const onFail = jest.fn();
    const onEnd = jest.fn();
    const {v} = start({onEnd, onFail});
    await flush();
    expect(onFail).toHaveBeenCalledTimes(1);
    expect(onEnd).not.toHaveBeenCalled();
    expect(deletes).toEqual([STREAM]);
    v.dispatchEvent(new Event('error'));
    expect(onFail).toHaveBeenCalledTimes(1);
  });

  it('a stream cut after some of it arrived plays what came, then ends, and stops the server', async () => {
    fetchWith(streamOf([new Uint8Array(30)], {failAfter: 1}));
    const onFail = jest.fn();
    const onEnd = jest.fn();
    const {v} = start({onEnd, onFail}, 10);
    await flush(30);
    expect(lastMS.ended).toBe(true); // the buffered 3 s play out
    expect(deletes).toEqual([STREAM]);
    expect(onFail).not.toHaveBeenCalled();
    v.dispatchEvent(new Event('ended'));
    expect(onEnd).toHaveBeenCalledTimes(1);
  });

  it('a face cut short of its reply says how far it got, so the rest is heard (critic review 29 Nov)', async () => {
    // The model evicted or failed mid-reply: 3 s of a 10 s reply arrived and played out.
    fetchWith(streamOf([new Uint8Array(30)], {failAfter: 1}));
    const onEnd = jest.fn();
    const {v} = start({onEnd}, 10);
    await flush(30);
    v.dispatchEvent(new Event('playing'));
    v.currentTime = 3;
    v.dispatchEvent(new Event('ended'));
    expect(onEnd).toHaveBeenCalledWith({natural: true, playedS: 3, cut: true});
  });

  it('a reply that grew sentence by sentence is cut against its whole length (#121)', async () => {
    // One face per reply: its later sentences tell the player the reply's length so far.
    fetchWith(streamOf([new Uint8Array(30)], {failAfter: 1}));
    const onEnd = jest.fn();
    const {p, v} = start({onEnd}, 2);
    p.grow(6);
    p.grow(4); // a copy that came late never shortens it
    await flush(30);
    v.dispatchEvent(new Event('playing'));
    v.currentTime = 3;
    v.dispatchEvent(new Event('ended'));
    expect(onEnd).toHaveBeenCalledWith({natural: true, playedS: 3, cut: true});
  });

  it("a reply that grew while it was spoken never sets this machine's face speed (#121, M2)", async () => {
    // Its stream arrived as fast as the voice was made, not as fast as the GPU makes faces.
    fetchWith(streamOf([new Uint8Array(30)]));
    const {p} = start({}, 2);
    p.grow(6);
    await flush(30);
    expect(localStorage.getItem('nunba_avatar_rate')).toBeNull();
  });

  it('a face that played to its own length is not cut', async () => {
    fetchWith(streamOf([new Uint8Array(30)]));
    const onEnd = jest.fn();
    const {v} = start({onEnd}, 4);
    await flush(30);
    v.dispatchEvent(new Event('playing'));
    v.currentTime = 3.8; // within CUT_SLACK_S of 4 s: the last block's rounding
    v.dispatchEvent(new Event('ended'));
    expect(onEnd).toHaveBeenCalledWith({natural: true, playedS: 3.8, cut: false});
  });

  it('a stream that ends with nothing playable is heard instead', async () => {
    fetchWith(streamOf([]));
    const onFail = jest.fn();
    start({onFail});
    await flush();
    expect(onFail).toHaveBeenCalledTimes(1);
  });

  it('a first fragment that comes after a face crop of a few seconds still shows the face', async () => {
    let send;
    const first = new Promise((r) => { send = r; });
    let i = 0;
    fetchWith(() => ({
      ok: true,
      body: {
        getReader: () => ({
          read: () => {
            i += 1;
            if (i === 1) return first; // the face crop and first block take 3 s
            if (i === 2) return Promise.resolve({done: false, value: new Uint8Array(60)});
            return Promise.resolve({done: true});
          },
        }),
      },
    }));
    const onFail = jest.fn();
    const {v} = start({onFail}, 8);
    await flush();
    jest.advanceTimersByTime(3000); // nothing yet: no verdict before NO_DATA_S
    expect(onFail).not.toHaveBeenCalled();
    send({done: false, value: new Uint8Array(20)});
    await flush(40);
    jest.advanceTimersByTime(250); // the next decision ticks (every 100 ms)
    expect(onFail).not.toHaveBeenCalled(); // its speed is measured from the first data on
    expect(v.play).toHaveBeenCalled();
  });

  it('no data within NO_DATA_S: the reply is heard', async () => {
    fetchWith(neverEnding);
    const onFail = jest.fn();
    start({onFail});
    await flush();
    jest.advanceTimersByTime((NO_DATA_S + 1) * 1000);
    expect(onFail).toHaveBeenCalledTimes(1);
    expect(deletes).toEqual([STREAM]);
  });

  it('a whole stream that arrived is not stopped on the server', async () => {
    fetchWith(streamOf([new Uint8Array(40)]));
    const onEnd = jest.fn();
    const {v} = start({onEnd});
    await flush(30);
    v.dispatchEvent(new Event('ended'));
    expect(onEnd).toHaveBeenCalledTimes(1);
    expect(deletes).toEqual([]);
  });
});

// #129 (owner 12-03): "the video end start are abrupt while switching from idle to playback and
// vice versa ... no gap between playbACKS".  The reply's face plays on its own layer over the idle
// clip, which keeps looping underneath: the layer fades in at the face's first frame and out at its
// end, so the idle clip is never torn down for a reply.  These are the layer's state steps
// ({url, shown} | null) the page hands to setLiveFace.
describe('the reply face layer over the idle clip (#129)', () => {
  const {faceShown, faceHidden, faceFaded} = require('../../utils/liveAvatar');
  const waiting = {url: 'blob:face-1', shown: false};

  it('stays see-through while the face buffers, so the idle clip shows: no gap', () => {
    expect(waiting.shown).toBe(false);
    expect(faceShown(null)).toBe(null);
  });

  it("fades in at the face's first frame", () => {
    expect(faceShown(waiting)).toEqual({url: 'blob:face-1', shown: true});
  });

  it('fades out at its end, then goes once faded', () => {
    const fading = faceHidden({url: 'blob:face-1', shown: true}, 'blob:face-1');
    expect(fading.shown).toBe(false);
    expect(fading.url).toBe('blob:face-1');
    expect(faceFaded(fading)).toBe(null);
  });

  it('a face that never showed goes at once (nothing to fade)', () => {
    expect(faceHidden(waiting, 'blob:face-1')).toBe(null);
  });

  it("another face's end leaves the layer alone", () => {
    const other = {url: 'blob:face-2', shown: true};
    expect(faceHidden(other, 'blob:face-1')).toBe(other);
  });

  it("the next face that took the layer mid-fade is not dropped when the old fade ends", () => {
    const next = {url: 'blob:face-2', shown: false};
    expect(faceFaded(next)).toBe(next);
    const shown = {url: 'blob:face-2', shown: true};
    expect(faceFaded(shown)).toBe(shown); // a fade-in's own end
  });
});
