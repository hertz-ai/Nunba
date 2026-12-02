/**
 * The idle face's own sound.  Owner 12-02: "we can add some sounds so that the agnet need not be fully
 * idle in idle video"; "just create an audio with some sighs and feeble audio and replace the silent
 * audio that gets sent" (HARTOS makes the idle clip over quiet breathing and sighs).  It is the agent's
 * own sound, like its speech (hevolve-66e6 12-02): played unmuted, off when the speaker is off, and
 * never under the agent's own voice; the always-open mic does not mute it (owner 12-02: "mic is
 * supposed to be always open").  Demopage is too large to render in a unit test, so the piece is cut
 * out of Demopage.js and run as written, the way the other Demopage tests do.
 */
import fs from 'fs';
import path from 'path';

// CRLF read as LF: a Windows checkout must not hide the markers.
const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8')
  .replace(/\r\n/g, '\n');

function cut(start, end) {
  const a = SRC.indexOf(start);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = SRC.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return SRC.slice(a, b);
}

const EFFECT_START = '  useEffect(() => {\n    applyIdleSound(false);';
const APPLY = cut('  const applyIdleSound = (atLoopStart) => {', `\n${EFFECT_START}`);

/** A <video>: muted as rendered; ``blocksUnmute`` is a browser that pauses an element unmuted
 * without a click (Chrome's autoplay rule). */
function video({muted = true, blocksUnmute = false} = {}) {
  // play() fires the element's own 'play' (onplay), as a browser does; a hook that answers its own
  // replay by trying again loops, which the guard below turns into a failure instead of a hang.
  const v = {paused: false, plays: 0, _muted: muted, blocksUnmute, onplay: null,
    play() {
      this.paused = false;
      this.plays += 1;
      if (this.plays > 5) throw new Error('the idle clip replays without end');
      if (this.onplay) this.onplay();
      return Promise.resolve();
    }};
  Object.defineProperty(v, 'muted', {
    get() { return this._muted; },
    set(x) { this._muted = x; if (!x && this.blocksUnmute) this.paused = true; },
  });
  return v;
}

function apply(v, {idle = true, ttsEnabled = true, agentVoiceOn = false,
  refused = {current: false}, doc = {addEventListener() {}}} = {}) {
  // eslint-disable-next-line no-new-func
  return new Function('videoRef', 'isIdleVideo', 'videoUrl', 'ttsEnabled', 'agentVoiceOn',
    'idleUnmuteRefusedRef', 'document', `${APPLY}\nreturn applyIdleSound;`)(
    {current: v}, () => idle, '/avatar/idle/1.mp4', ttsEnabled, agentVoiceOn, refused, doc);
}

describe("the idle face's own sound", () => {
  it('is heard from the start of a loop', () => {
    const v = video();
    apply(v)(true);
    expect(v.muted).toBe(false);
    expect(v.paused).toBe(false);
  });

  it("never plays under the agent's own voice: the voice starting mutes it at once, mid-loop", () => {
    const v = video({muted: false});
    apply(v, {agentVoiceOn: true})(false);
    expect(v.muted).toBe(true);
  });

  it('after the voice it comes back from the next loop start, never mid-sigh', () => {
    const v = video();
    const applyIdleSound = apply(v);
    applyIdleSound(false);
    expect(v.muted).toBe(true);
    applyIdleSound(true);
    expect(v.muted).toBe(false);
  });

  it('is off while the speaker is off, like the agent\'s speech', () => {
    const v = video({muted: false});
    const applyIdleSound = apply(v, {ttsEnabled: false});
    applyIdleSound(false);
    expect(v.muted).toBe(true);
    applyIdleSound(true);
    expect(v.muted).toBe(true);
  });

  it('is not muted by the mic: the mic is always open (owner 12-02)', () => {
    expect(APPLY).not.toMatch(/isRecording|alwaysListening|wakeListener/);
  });

  it("a live reply on the element is the live player's: never muted or unmuted here", () => {
    const v = video({muted: false});
    apply(v, {idle: false, agentVoiceOn: true})(false);
    expect(v.muted).toBe(false);
    const w = video();
    apply(w, {idle: false})(true);
    expect(w.muted).toBe(true);
  });

  it('a browser that will not unmute without a click keeps the idle face moving, muted, and tries '
    + 'again only after a click (review of 2a90aba0 F2: it looped unmute-pause-play)', () => {
    const v = video({blocksUnmute: true});
    const clicks = [];
    const doc = {addEventListener: (ev, fn) => { if (ev === 'click') clicks.push(fn); }};
    const applyIdleSound = apply(v, {doc});
    v.onplay = () => applyIdleSound(true); // the replay's own 'play' runs the hook again
    applyIdleSound(true);
    expect(v.muted).toBe(true);
    expect(v.paused).toBe(false);
    expect(v.plays).toBe(1);
    expect(clicks.length).toBe(1);
    clicks[0](); // the person clicks: the browser now lets the page unmute
    v.blocksUnmute = false;
    v.onplay = null;
    applyIdleSound(true); // the next loop start
    expect(v.muted).toBe(false);
  });

  it('both idle <video>s apply it at each loop start; the voice or the speaker apply it at once', () => {
    const refs = SRC.split('ref={videoRef}').length - 1;
    expect(refs).toBe(2);
    expect(SRC.split('onPlay={() => applyIdleSound(true)}').length - 1).toBe(refs);
    const effect = cut(EFFECT_START, ']);');
    for (const dep of ['videoUrl', 'idleVideoUrl', 'ttsEnabled', 'agentVoiceOn']) {
      expect(effect).toContain(dep);
    }
  });

  it('the effect sits below every value its deps read (a dep read before its const throws each render)', () => {
    const effectAt = SRC.indexOf(EFFECT_START);
    expect(effectAt).toBeGreaterThan(0);
    for (const decl of ['const [videoUrl,', 'const [idleVideoUrl,', 'const [ttsEnabled,',
      'const agentVoiceOn =', 'const isIdleVideo =', 'const applyIdleSound =']) {
      const at = SRC.indexOf(decl);
      expect([decl, at > 0 && at < effectAt]).toEqual([decl, true]);
    }
  });
});
