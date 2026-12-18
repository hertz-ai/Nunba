/**
 * Live talking avatar for a spoken reply.
 *
 * On a video turn of an agent with a face, the reply's TTS bundle (WAMP or SSE, the same
 * push that carries its audio) also carries `generated_video_url`: one live fragmented MP4
 * (H.264 + AAC) of the agent's portrait speaking the reply, made by the AvatarForcing model
 * while it plays (HARTOS avatarforcing_tool.add_live_avatar; Nunba serves it at
 * /avatar/live/<sid>.mp4), and `video_seconds`, its length. It plays here through Media
 * Source Extensions in the agent's own <video> element.
 *
 * Playback starts (and resumes after a stall) only when what is buffered covers the rest of
 * the reply at the speed the stream is arriving, so a busy GPU costs a short start delay,
 * not a pause mid-sentence. The speed is measured from the buffer itself; before there is a
 * measurement, the speed this browser saw last time is used. When the face cannot keep up
 * (no data within NO_DATA_S, or a start delay past MAX_START_WAIT_S), the reply is heard
 * instead: onFail, and the caller plays its audio.
 *
 * One reply plays at a time: starting one stops the last, and stopLiveAvatar() (which the
 * page's one stop, useTTS.stop, calls) stops it. Whenever a reply ends before the server
 * finished it, the server is told (DELETE), so it stops generating.
 */

const TYPES = [
  'video/mp4; codecs="avc1.42C01E, mp4a.40.2"',
  'video/mp4; codecs="avc1.42E01E, mp4a.40.2"',
  'video/mp4; codecs="avc1.4D401E, mp4a.40.2"',
];
const RATE_KEY = 'nunba_avatar_rate';
export const NO_DATA_S = 8;
export const MAX_START_WAIT_S = 6;
/** A face that stops this far or more before its reply's own length was cut (the model
 * evicted or failed mid-reply); less is the stream's last block rounding. */
export const CUT_SLACK_S = 0.5;

let current = null; // the one live reply

function rememberedRate() {
  try {
    const r = parseFloat(localStorage.getItem(RATE_KEY));
    return r > 0 ? r : null;
  } catch (e) {
    return null;
  }
}

function rememberRate(r) {
  try {
    localStorage.setItem(RATE_KEY, String(r));
  } catch (e) {
    /* a preference only */
  }
}

/**
 * Seconds of buffer needed ahead of the playhead to play the rest without stalling.
 * remaining: seconds of the reply not yet buffered; rate: seconds of video arriving per
 * second (null = unknown, hold); ended: the whole stream is buffered.
 */
export function neededAhead(remaining, rate, ended) {
  if (ended || remaining <= 0) return 0.02;
  if (rate == null) return Infinity;
  const eff = rate * 0.85;
  return (eff >= 1 ? 0 : remaining * (1 / eff - 1)) + 0.3;
}

/** Stop the live reply, if one is playing. True when there was one. */
export function stopLiveAvatar() {
  if (!current) return false;
  current.stop();
  return true;
}

/**
 * A player for one reply's live stream, or null when this browser cannot play it (the
 * caller then plays the reply's audio). Stops the reply playing before it.
 *
 * Returns {url, attach(videoEl, {onEnd, onFail, onStop}), stop(), attached, active}: `url`
 * goes into the video element's src (React state), then attach() feeds the stream and runs
 * playback. Exactly one callback runs once attached: onEnd when the reply played to its end
 * (or as far as it arrived), onFail when nothing of it could be played (the caller plays the
 * reply's audio instead), onStop when stop() ended it first. onEnd gets {natural, playedS,
 * cut}: natural is true when the element reached its 'ended' (its own onEnded handler runs
 * too); playedS is how far the reply was seen; cut is true when the stream ended CUT_SLACK_S
 * or more before the reply's own length (the caller then says the rest from playedS).
 */
export function startLiveAvatar({streamUrl, seconds}) {
  if (!streamUrl || !window.MediaSource) return null;
  const type = TYPES.find((t) => MediaSource.isTypeSupported(t));
  if (!type) return null;
  stopLiveAvatar();
  let totalS = seconds || 0; // the reply's length; grows as its later sentences come (grow)
  let grown = false; // spoken sentence by sentence: its stream came as fast as its voice was made
  const ms = new MediaSource();
  const url = URL.createObjectURL(ms);
  const abort = new AbortController();
  let finished = false;
  let timer = null;
  let video = null;
  let listeners = [];
  let serverDone = false; // the whole stream arrived
  let streamDone = false; // ... and is closed in the MediaSource
  let opened = false;     // our MediaSource is the element's source now
  let played = false;
  let allowPlay = false;  // only the buffer rule starts playback
  let callbacks = {};
  let endedNaturally = false; // played to its 'ended' (the page's own onEnded runs too)

  const tellServer = () => {
    if (!serverDone) fetch(streamUrl, {method: 'DELETE', keepalive: true}).catch(() => {});
  };

  const finish = (which) => {
    if (finished) return;
    finished = true;
    player.active = false;
    if (timer) clearInterval(timer);
    timer = null;
    // How far the reply was seen; `cut` when its stream ended well short of the reply's own
    // length (the model evicted or failed mid-reply): the caller then says the rest.
    const playedS = video && Number.isFinite(video.currentTime) ? video.currentTime : 0;
    const cut = played && totalS > 0 && playedS < totalS - CUT_SLACK_S;
    // The face's end is logged beside its start ("[TTS] Face starts"), so the log says what
    // was sounding when (owner 2026-12-18, two audio at once): how it ended and how far it got.
    const how = {onEnd: 'ended', onFail: 'failed', onStop: 'stopped'}[which] || which;
    console.log(`[TTS] Face ends ${streamUrl}: ${how}, played ${playedS.toFixed(2)} s`
      + ` of ${Number(totalS || 0).toFixed(2)} s${played ? '' : ', never started'}`);
    if (video) {
      video.pause();
      video.muted = true; // the element goes back to the (silent) idle video
    }
    listeners.forEach(([ev, fn]) => video && video.removeEventListener(ev, fn));
    listeners = [];
    tellServer();
    abort.abort();
    URL.revokeObjectURL(url);
    if (current === player) current = null;
    const cb = callbacks[which] || (which === 'onStop' && !player.attached ? player.onEarlyStop : null);
    if (cb) cb({natural: endedNaturally, playedS, cut});
  };

  const player = {
    url,
    attached: false,
    active: true,
    onEarlyStop: null, // the caller's stop handler while nothing is attached yet
    attach(v, cbs = {}) {
      if (!v || finished) return;
      player.attached = true;
      callbacks = cbs;
      video = v;
      v.autoplay = false;
      v.pause(); // the element's autoplay would start before the buffer rule allows
      v.muted = false; // the stream carries the reply's speech
      v.volume = 1; // at normal volume (owner 12-04: "non muted and normal")
      const t0 = performance.now();
      let firstData = null;
      let refused = 0;
      const samples = []; // [ms, buffered end in s], from the first data on
      const bufferedEnd = () => (v.buffered.length ? v.buffered.end(v.buffered.length - 1) : 0);
      const rate = () => {
        const now = performance.now();
        while (samples.length > 2 && now - samples[0][0] > 3000) samples.shift();
        const a = samples[0];
        // Up to the last sample where the buffer grew: video lands a block at a time, and the
        // quiet just before the next block is not the generator slowing down.
        let z = samples[samples.length - 1];
        for (let k = samples.length - 1; k > 0 && samples[k][1] === samples[k - 1][1]; k--) z = samples[k - 1];
        if (!a || z[0] - a[0] < 800) return rememberedRate();
        return (z[1] - a[1]) / ((z[0] - a[0]) / 1000);
      };
      const fail = () => finish(played ? 'onEnd' : 'onFail');
      const on = (ev, fn) => {
        v.addEventListener(ev, fn);
        listeners.push([ev, fn]);
      };
      on('ended', () => { endedNaturally = true; finish('onEnd'); });
      on('playing', () => { played = true; });
      // A play() from anyone else (a canplay listener left by the idle video) is undone.
      on('play', () => { if (!allowPlay) v.pause(); });
      // Events from the element's previous source arrive late; only ours count.
      on('error', () => { if (opened) fail(); });
      on('emptied', () => { if (opened && v.src !== url) fail(); });

      timer = setInterval(() => {
        if (finished) return;
        if (!v.isConnected) { player.stop(); return; } // the page removed the element
        const e = bufferedEnd();
        const now = performance.now();
        if (e <= 0) {
          // Nothing yet (the face crop and the first block run first): wait up to NO_DATA_S.
          if ((now - t0) / 1000 > NO_DATA_S) fail(); // the face is not coming
          return;
        }
        if (firstData === null) firstData = now;
        // The speed is measured from the first data on, never across the wait for it.
        samples.push([now, e]);
        const ahead = Math.max(0, e - v.currentTime);
        const r = rate();
        const need = neededAhead(Math.max(0, totalS - e), r, streamDone);
        if (!played && (now - firstData) / 1000 > 1.5 && r != null && need - ahead > MAX_START_WAIT_S) {
          fail(); // it cannot keep up: heard now beats seen much later
          return;
        }
        if (v.paused && ahead > 0 && ahead >= need) {
          if (!played && !allowPlay) {
            // #68 (owner 11-30: every playback logged), #213: when a face starts is the one
            // stage of the first voice no log measured (journey-validator, 12 Dec).  [TTS] is
            // the tag the page forwards to the app log; once per start, not per refused play().
            console.log(`[TTS] Face starts ${streamUrl}: ${Math.round(now - t0)} ms after `
              + `attach, ${Math.round(now - firstData)} ms after its first data, ${ahead.toFixed(2)} s `
              + `ahead, needed ${need.toFixed(2)} s at `
              + `${r == null ? 'an unknown speed' : `${r.toFixed(2)}x`}`);
          }
          allowPlay = true;
          v.play().then(() => { refused = 0; }).catch(() => {
            refused += 1;
            if (refused >= 5) fail(); // a browser that will not play it: heard instead
          });
        } else if (!v.paused && ahead < 0.04 && !streamDone) {
          allowPlay = false;
          v.pause();
        } else if (v.paused && streamDone) {
          // Paused at the end of what came, and then its stream closed: nothing is left to
          // play, and a paused element never fires 'ended'.  Live 12-08 19:53:51 (#382) the
          // reply never ended and the page kept the mic deaf until a reload.
          fail();
        }
      }, 100);

      const run = async () => {
        if (ms.readyState !== 'open') await new Promise((r) => ms.addEventListener('sourceopen', r, {once: true}));
        opened = true;
        const sb = ms.addSourceBuffer(type);
        const q = [];
        const closeStream = () => {
          if (finished) return;
          if (bufferedEnd() <= 0) { fail(); return; } // nothing playable came
          if (ms.readyState === 'open' && !sb.updating) ms.endOfStream();
          streamDone = true;
        };
        const pump = () => {
          if (sb.updating || finished) return;
          if (q.length) sb.appendBuffer(q.shift());
          else if (serverDone && ms.readyState === 'open') {
            closeStream();
            const took = (performance.now() - t0) / 1000;
            // A reply that grew waited for its sentences: its arrival is not this machine's speed.
            if (totalS > 1 && took > 0 && !grown) rememberRate(totalS / took);
          }
        };
        sb.addEventListener('updateend', pump);
        try {
          const r = await fetch(streamUrl, {cache: 'no-store', signal: abort.signal});
          if (!r.ok) throw new Error(`stream answered ${r.status}`);
          const rd = r.body.getReader();
          for (;;) {
            const {done, value} = await rd.read();
            if (done) { serverDone = true; pump(); break; }
            q.push(value);
            pump();
          }
        } catch (e) {
          if (finished) return;
          console.warn('[LiveAvatar] stream failed:', e && e.message);
          tellServer(); // the relay may still be reading it
          serverDone = true;
          // What arrived plays out and 'ended' follows; with nothing, the caller speaks the audio.
          q.length = 0;
          const decide = () => {
            if (finished) return;
            if (bufferedEnd() > 0.2) closeStream();
            else fail();
          };
          if (sb.updating) sb.addEventListener('updateend', decide, {once: true});
          else decide();
        }
      };
      run().catch((e) => {
        if (finished) return;
        console.warn('[LiveAvatar] player failed:', e && e.message);
        fail();
      });
    },
    stop() {
      finish('onStop');
    },
    // A reply spoken sentence by sentence (#121): its later sentences tell its length so far;
    // a copy that comes late never shortens it.
    grow(s) {
      if (s > totalS) {
        totalS = s;
        grown = true;
      }
    },
  };
  current = player;
  return player;
}

/**
 * One face per spoken reply (#121).  A reply spoken sentence by sentence (HARTOS a36deb8d4) brings
 * each sentence in its own bundle, all carrying the reply's ONE stream (HARTOS
 * avatarforcing_tool.add_live_avatar), with that sentence's clip and the reply's length so far
 * (video_seconds).  The page keeps them per stream in ``faces`` (a Map): the one face grows with
 * them, and when it fails or is cut every sentence from where it stopped is heard (review C2 of
 * #121), not only the first.  A reply spoken whole is one sentence here.
 */
export function replyFace(faces, stream) {
  if (!faces.has(stream)) {
    faces.set(stream, {sentences: new Map(), live: null, fellBack: false});
    while (faces.size > 8) faces.delete(faces.keys().next().value);
  }
  return faces.get(stream);
}

/** Adds one sentence's bundle; false for a copy of one already here (SSE and WAMP both bring it). */
export function addSentence(rec, data) {
  const i = Number.isInteger(data && data.sentence_index) ? data.sentence_index : 0;
  if (rec.sentences.has(i)) return false;
  rec.sentences.set(i, data);
  return true;
}

/** The reply's length so far: the largest video_seconds any of its sentences carried. */
export function replySeconds(rec) {
  let s = 0;
  rec.sentences.forEach((d) => { s = Math.max(s, Number(d.video_seconds) || 0); });
  return s;
}

/**
 * What is heard when the face stops at ``startAt`` seconds (undefined: none of it was seen):
 * [{data, startAt}] for the sentence it stopped in, from where it stopped, then every later one
 * whole, in order.  A sentence starts where the one before it ended (that one's video_seconds).
 */
export function sentencesFrom(rec, startAt) {
  const out = [];
  let begin = 0;
  [...rec.sentences.keys()].sort((a, b) => a - b).forEach((i) => {
    const d = rec.sentences.get(i);
    const end = Number(d.video_seconds) || begin;
    if (!(startAt > 0) || end > startAt) {
      out.push({data: d, startAt: startAt > begin ? startAt - begin : undefined});
    }
    begin = end;
  });
  return out;
}

/*
 * The reply-face layer (#129, owner 12-03: "no gap between playbACKS").  A reply's face plays on
 * its own <video> over the idle clip, which keeps looping underneath; the page holds the layer as
 * {url, shown} | null and moves it only through these three steps (setLiveFace(fn)).  While the face
 * buffers the layer is see-through (shown false), so the idle clip is what the person sees: no gap.
 */

/** The face's first frame plays: the layer fades in. */
export function faceShown(f) {
  return f && !f.shown ? {url: f.url, shown: true} : f;
}

/**
 * The face at ``url`` ended, failed or was stopped: a shown layer fades out (``hiding``) over the
 * idle clip; one never shown goes at once.  Another face's end leaves the layer alone.
 */
export function faceHidden(f, url) {
  if (!f || f.url !== url) return f;
  return f.shown ? {url: f.url, shown: false, hiding: true} : null;
}

/** The layer's fade finished: a hiding face goes; a face that took the layer since stays. */
export function faceFaded(f) {
  return f && f.hiding ? null : f;
}
