/**
 * useSpeechRecognition - Web Speech Recognition Hook
 *
 * Web equivalent of the React Native useSpeechRecognition hook.
 * Primary: WebSocket STT at ws://127.0.0.1:8005 (HARTOS streaming Whisper)
 * Fallback: Browser webkitSpeechRecognition / SpeechRecognition API
 *
 * API matches the RN hook exactly:
 *   { transcript, isListening, confidence, startListening, stopListening, resetTranscript, error }
 *
 * Language.  `language` PINS the recognizer to one language: the local
 * Whisper is told to decode that language and nothing else, and the browser
 * fallback is set to it.  The kids' games pass 'en' because they are English
 * by design.  Without it (the chat mic) the local Whisper detects the
 * language of each utterance itself -- the streaming server treats a config
 * with no language as "auto-detect per utterance" -- so a person can speak
 * Tamil, Hindi or English to the same mic.  Until 2026-09-16 the chat mic
 * pinned the stream to hart_language ('en' on the owner's box), so anything
 * spoken in another language was decoded as English.  The browser fallback
 * (Web Speech) cannot detect and must be told a language, so startListening
 * takes `preferredLanguage` (the person's hart_language) for that path.
 *
 * @param {Object} [config]
 * @param {string} [config.language] - ISO 639-1 code to pin the recognizer to (absent = detect)
 * @param {function} [config.onResult] - Callback with final transcript text
 * @param {function} [config.onPartialResult] - Callback with partial transcript text
 * @param {function} [config.onError] - Callback with error string
 * @param {string|null} [config.sttUrl] - streaming STT socket.  Default is
 *   the local HARTOS Whisper (ws://127.0.0.1:8005).  `null` / '' skips the
 *   socket and goes straight to the browser recognizer; so does a plain ws://
 *   URL on an https page, which the browser would block as mixed content.
 */

import {useState, useEffect, useRef, useCallback} from 'react';

const WS_STT_URL = 'ws://127.0.0.1:8005';

// A ws:// socket from an https page is mixed content: the browser refuses it,
// so trying it only adds the 3 s open timeout before the fallback.
export function usableSttUrl(url, pageProtocol) {
  if (!url) return null;
  if (pageProtocol === 'https:' && /^ws:\/\//i.test(url)) return null;
  return url;
}

// Check if browser SpeechRecognition is available
const SpeechRecognitionAPI =
  typeof window !== 'undefined'
    ? window.SpeechRecognition || window.webkitSpeechRecognition
    : null;

// The streaming server's per-connection config: {type:'config', language}
// pins the language; the same message without `language` leaves Whisper to
// detect it per utterance (whisper_tool._stt_stream_handler).
//
// `continuous` says the mic stays open (the chat page opened it by itself):
// nobody releases it, so the server ends each utterance at a pause instead of
// waiting for {control:'final'} (whisper_tool._stt_stream_handler; owner
// 2026-11-24: an open mic's words otherwise waited for the 30 s flush).
//
// `mic` says which mic the stream comes from (micOf), so the server's log and
// its hearing record name the device (#336, owner 2026-12-05: "these stray
// speech heard are via the correct mic? or some other mic?").
export function sttConfigMessage(language, {continuous = false, mic = null} = {}) {
  const message = language ? {type: 'config', language} : {type: 'config'};
  if (continuous) message.continuous = true;
  if (mic) message.mic = mic;
  return message;
}

// The mic a getUserMedia stream comes from: the device's name and how the
// browser processes it (its echo cancelling, noise suppression and auto gain,
// rate and channels, as the track reports them).  Null when the stream has no
// audio track.  The device id is never sent.
export function micOf(stream) {
  const track = stream && stream.getAudioTracks ? stream.getAudioTracks()[0] : null;
  if (!track) return null;
  const reported = track.getSettings ? (track.getSettings() || {}) : {};
  const settings = {};
  ['autoGainControl', 'echoCancellation', 'noiseSuppression', 'sampleRate', 'channelCount']
    .forEach((k) => { if (reported[k] !== undefined) settings[k] = reported[k]; });
  return {label: track.label || '', settings};
}

// How long a mic stays deaf after the agent's voice stops on the page, in
// ms: the frame being captured as it stopped (frameSamples at sampleRate),
// plus the latency the audio graph reports on the way out to the speakers
// and on the way in from the microphone.  A latency the browser does not
// report counts as nothing.  #289, live 2026-11-26 10:20:51: the frame being
// captured as a 112 s reply ended went to the speech server, and Whisper
// made 'Mm-hmm' of it for the parent's answer.
export function agentVoiceTailMs({frameSamples, sampleRate, outputLatencyS, inputLatencyS} = {}) {
  const ms = (s) => (Number.isFinite(s) && s > 0 ? s * 1000 : 0);
  const frame = frameSamples > 0 && sampleRate > 0 ? (frameSamples / sampleRate) * 1000 : 0;
  return frame + ms(outputLatencyS) + ms(inputLatencyS);
}

// Whether what a mic captures `now` may carry the agent's own voice: while
// it plays on the page (`voiceOn`), and until `tailMs` after it stopped at
// `voiceEndedAt` (ms on the clock `now` reads).  Such audio is never sent to
// be decoded; it goes to the hearing recorder only (agentVoiceMessage).
export function hearsAgentVoice(voiceOn, voiceEndedAt, now, tailMs) {
  if (voiceOn) return true;
  return typeof voiceEndedAt === 'number' && now - voiceEndedAt < tailMs;
}

// A frame heard while the agent speaks, as the one text message the speech
// server hands to its hearing recorder and never decodes (#361 P0; HARTOS
// whisper_tool's 'agent_voice' control): {"control":"agent_voice",
// "pcm":"<base64 PCM16>"}.  It measures what the browser's echo canceller
// leaves of the agent's own voice; an older server skips it.
export function agentVoiceMessage(pcm16) {
  const bytes = new Uint8Array(pcm16.buffer, pcm16.byteOffset, pcm16.byteLength);
  let binary = '';
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  }
  return JSON.stringify({control: 'agent_voice', pcm: btoa(binary)});
}

// How long a mic waits before each try to get its speech socket back.  After
// the last one it gives up and says so.  Owner 2026-11-24: the chat mic's
// socket died at 14:39, the button kept showing Stop, nothing reconnected, and
// everything said from 15:00 to 15:06 was lost.
export const STT_RECONNECT_DELAYS_MS = [500, 1000, 2000, 4000, 8000];
// Audio held while the socket is down: 30 s of 16 kHz PCM16, the server's
// own longest utterance.  The oldest frames go first.
export const STT_HELD_AUDIO_BYTES = 16000 * 2 * 30;
// A socket that stayed open this long earns a fresh set of retries.
const STT_STEADY_MS = 5000;
// The marker that ends the utterance the speech server holds: what a stop
// sends (finish).
const END_OF_UTTERANCE = JSON.stringify({control: 'final'});
// What the server sends once a flush is done, after that flush's final if it
// had words (whisper_tool._stt_stream_handler).  Every reader of the socket
// skips it: it carries no text.
const isFlushDone = (event) => {
  try { return JSON.parse(event.data).flushed === true; } catch (_) { return false; }
};

// One speech socket for a mic, kept open for as long as the mic is: every mic
// that streams to the local Whisper uses this (the chat page's own mic and
// useSpeechRecognition below), so reconnecting lives in one place.
//
//   send(frame)   streams a PCM frame; while the socket is down the frame is
//                 held and sent, in order, once it is back
//   finish(then)  ends the stream: asks for the last words ({control:'final'})
//                 and closes once the server says that flush is done, or the
//                 socket ends, then calls `then`.  No client timer: the server
//                 bounds the flush (the utterance's 60 s ceiling, the speech
//                 worker's 180 s bound).
//
// A socket that never opened is not retried (the caller falls back at once);
// one that was working is retried on STT_RECONNECT_DELAYS_MS, the config sent
// again each time.  onGiveUp() runs when it does not come back.
export function openSttLink(url, {config, onMessage, onOpen, onGiveUp} = {}) {
  let ws = null;
  let finished = false;
  let opened = false;
  let openedAt = 0;
  let failures = 0;
  let retry = null;
  const held = [];
  let heldBytes = 0;
  // The finish() waiting for the server to say its flush is done: its `then`,
  // run once, when the marker comes or the socket ends.
  let ending = null;
  const endFinish = () => {
    const then = ending;
    if (!then) return;
    ending = null;
    try { if (ws) ws.close(); } catch (_) { /* already closed */ }
    then();
  };

  const isOpen = () => !!ws && ws.readyState === WebSocket.OPEN;

  const flush = () => {
    while (held.length && isOpen()) {
      const frame = held.shift();
      heldBytes -= frame.byteLength || 0;
      ws.send(frame);
    }
  };

  const giveUp = (why) => {
    finished = true;
    console.warn(`[STT] the speech socket is gone (${why}); the mic stopped`);
    if (onGiveUp) onGiveUp();
  };

  const connect = () => {
    const sock = new WebSocket(url);
    ws = sock;
    sock.onopen = () => {
      if (ws !== sock || finished) return;
      opened = true;
      openedAt = Date.now();
      sock.send(JSON.stringify(config || {type: 'config'}));
      flush();
      if (onOpen) onOpen();
    };
    sock.onmessage = (event) => {
      if (ws !== sock) return;
      if (ending && isFlushDone(event)) { endFinish(); return; }
      if (onMessage) onMessage(event);
    };
    // A socket that never opened gives up on its error, so the caller falls
    // back at once; for one that was working the close that follows decides.
    sock.onerror = () => {
      if (ws === sock && ending) { endFinish(); return; }
      if (ws === sock && !opened && !finished) giveUp('it never opened');
    };
    sock.onclose = (event) => {
      if (ws !== sock) return;
      if (finished) { endFinish(); return; }
      const code = event && event.code;
      const reason = (event && event.reason) || '';
      if (!opened) {
        giveUp(`it never opened, code ${code}`);
        return;
      }
      if (openedAt && Date.now() - openedAt >= STT_STEADY_MS) failures = 0;
      openedAt = 0;
      if (failures >= STT_RECONNECT_DELAYS_MS.length) {
        giveUp(`closed with code ${code}${reason ? ` (${reason})` : ''} and did not come back`);
        return;
      }
      const delay = STT_RECONNECT_DELAYS_MS[failures];
      failures += 1;
      console.warn(`[STT] the speech socket closed (code ${code}${reason ? `, ${reason}` : ''}); `
        + `reconnecting in ${delay} ms`);
      retry = setTimeout(() => {
        retry = null;
        if (finished) return;
        // A socket that cannot be built now will not be built on a later
        // try either: say so instead of leaving a mic that hears nothing.
        try { connect(); } catch (e) { giveUp(`it could not be reopened: ${e && e.message}`); }
      }, delay);
    };
  };

  connect();
  return {
    send(frame) {
      if (finished) return;
      if (isOpen() && !held.length) {
        ws.send(frame);
        return;
      }
      held.push(frame);
      heldBytes += frame.byteLength;
      while (heldBytes > STT_HELD_AUDIO_BYTES && held.length) heldBytes -= held.shift().byteLength || 0;
      flush();
    },
    isOpen,
    // Drop the stream without asking for its last words (unmount, a page
    // that went away): no final, no reconnect.
    close() {
      finished = true;
      if (retry) { clearTimeout(retry); retry = null; }
      try { if (ws) ws.close(); } catch (_) { /* already closed */ }
    },
    finish(then) {
      // A second stop while the first waits: the first's `then` runs.
      if (ending) return;
      finished = true;
      if (retry) { clearTimeout(retry); retry = null; }
      const sock = ws;
      if (sock && sock.readyState === WebSocket.OPEN) {
        ending = then || (() => {});
        try { sock.send(END_OF_UTTERANCE); } catch (_) { endFinish(); }
      } else {
        try { if (sock) sock.close(); } catch (_) { /* already closed */ }
        if (then) then();
      }
    },
  };
}

// What one final transcript from the chat page's mic sends as a turn, or null
// to send nothing: what was said, for a mic the person clicked open and for
// one the page opened by itself alike.  The page used to send an open mic's
// speech only after the word "Nunba" (11-03, after room speech became agent
// turns).  Owner 2026-11-24/25: the mic is on by default, and whether speech
// was meant for the agent is worked out from context, not a keyword.  So the
// page sends it marked as heard by the open mic, and since 2026-12-01 (owner:
// no "is this for me?" judge) every such final is a turn of the person's
// session, like a typed message.
export function micTurnText(said) {
  return String(said || '').trim() || null;
}

// What the person is told when the page opens the mic by itself: that it is
// on.  It used to say 'Start with "Nunba" to talk to me.'
export const OPEN_MIC_CUE = 'The microphone is on. I\'m listening.';

// What the person is told when a mic's speech socket did not come back, so the
// button never shows a mic that hears nothing (owner 2026-11-24, "I see stop
// which means nunba is still listening isnt").
export const MIC_STOPPED_CUE = 'The microphone stopped because the speech service did not come back. Click the mic to start it again.';

export default function useSpeechRecognition(config = {}) {
  const {
    language: defaultLanguage = null,
    onResult,
    onPartialResult,
    onError: onErrorCallback,
    sttUrl = WS_STT_URL,
  } = config;
  const sttUrlRef = useRef(sttUrl);
  sttUrlRef.current = sttUrl;

  const [transcript, setTranscript] = useState('');
  const [isListening, setIsListening] = useState(false);
  const [confidence, setConfidence] = useState(-1);
  const [error, setError] = useState(null);
  // Which STT path is active — exposed as a state so the UI can show a
  // local-vs-cloud privacy badge.  null = idle, 'ws' = local Whisper,
  // 'browser' = browser SpeechRecognition (cloud-backed in Chrome/Edge).
  const [activeMethod, setActiveMethod] = useState(null);

  const mountedRef = useRef(true);
  const wsRef = useRef(null);
  const recognitionRef = useRef(null);
  const mediaStreamRef = useRef(null);
  const audioCtxRef = useRef(null);
  const processorRef = useRef(null);
  const activeMethodRef = useRef(null); // 'ws' | 'browser'

  const onResultRef = useRef(onResult);
  const onPartialResultRef = useRef(onPartialResult);
  const onErrorRef = useRef(onErrorCallback);

  onResultRef.current = onResult;
  onPartialResultRef.current = onPartialResult;
  onErrorRef.current = onErrorCallback;

  // ── WebSocket STT ──────────────────────────────────────────────────────────

  const startWebSocketSTT = useCallback(async (lang) => {
    const url = usableSttUrl(
      sttUrlRef.current,
      typeof window !== 'undefined' ? window.location.protocol : '');
    if (!url) return false;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({audio: true});
      if (!mountedRef.current) {
        stream.getTracks().forEach((t) => t.stop());
        return false;
      }
      mediaStreamRef.current = stream;

      return new Promise((resolve) => {
        // `settled` is the first open (or the 3 s give-up); a reconnect's
        // open finds the audio already flowing into the same link.
        let settled = false;
        const timeout = setTimeout(() => {
          if (settled) return;
          settled = true;
          link.close();
          resolve(false);
        }, 3000);

        const onMessage = (event) => {
          if (!mountedRef.current) return;
          try {
            const data = JSON.parse(event.data);
            const text = (data.text || data.transcript || '').trim();
            const conf = data.confidence ?? -1;

            if (text) {
              setTranscript(text);
              setConfidence(conf);

              if (data.is_final || data.isFinal) {
                if (onResultRef.current) onResultRef.current(text);
              } else {
                if (onPartialResultRef.current) onPartialResultRef.current(text);
              }
            }
          } catch (_) {}
        };

        // The socket did not come back: say so and stop the mic, so the
        // button never shows a mic that hears nothing.  Before the first
        // open this is the caller's fallback instead.
        const onGiveUp = () => {
          if (!settled) {
            settled = true;
            clearTimeout(timeout);
            resolve(false);
            return;
          }
          if (wsRef.current !== link) return;
          wsRef.current = null;
          if (processorRef.current) {
            try { processorRef.current.disconnect(); } catch (_) {}
            processorRef.current = null;
          }
          if (audioCtxRef.current) {
            try { audioCtxRef.current.close(); } catch (_) {}
            audioCtxRef.current = null;
          }
          if (mediaStreamRef.current) {
            mediaStreamRef.current.getTracks().forEach((t) => t.stop());
            mediaStreamRef.current = null;
          }
          if (mountedRef.current && activeMethodRef.current === 'ws') {
            activeMethodRef.current = null;
            setActiveMethod(null);
            setIsListening(false);
            setError(MIC_STOPPED_CUE);
          }
          if (onErrorRef.current) onErrorRef.current(MIC_STOPPED_CUE);
        };

        const onOpen = () => {
          if (settled) return;
          settled = true;
          clearTimeout(timeout);

          // Set up audio streaming via AudioContext + ScriptProcessor
          // Note: WKWebView may ignore sampleRate and give hardware rate
          const TARGET_RATE = 16000;
          const audioCtx = new (window.AudioContext || window.webkitAudioContext)({
            sampleRate: TARGET_RATE,
          });
          const actualRate = audioCtx.sampleRate;
          const needsResample = actualRate !== TARGET_RATE;
          const source = audioCtx.createMediaStreamSource(stream);
          // ScriptProcessor is deprecated but widely supported; AudioWorklet
          // requires a separate file which complicates bundling
          const processor = audioCtx.createScriptProcessor(4096, 1, 1);

          // Every frame goes to the link: while its socket is down the link
          // holds the frame and sends it once the socket is back.
          processor.onaudioprocess = (e) => {
            let inputData = e.inputBuffer.getChannelData(0);
            // Resample to 16kHz if AudioContext gave a different rate
            if (needsResample) {
              const ratio = actualRate / TARGET_RATE;
              const newLen = Math.round(inputData.length / ratio);
              const resampled = new Float32Array(newLen);
              for (let i = 0; i < newLen; i++) {
                resampled[i] = inputData[Math.round(i * ratio)];
              }
              inputData = resampled;
            }
            // Convert float32 to int16 PCM
            const pcm16 = new Int16Array(inputData.length);
            for (let i = 0; i < inputData.length; i++) {
              const s = Math.max(-1, Math.min(1, inputData[i]));
              pcm16[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
            }
            link.send(pcm16.buffer);
          };

          source.connect(processor);
          processor.connect(audioCtx.destination);

          audioCtxRef.current = audioCtx;
          processorRef.current = processor;

          if (mountedRef.current) {
            activeMethodRef.current = 'ws';
            setActiveMethod('ws');
            setIsListening(true);
          }
          resolve(true);
        };

        // No language = Whisper detects per utterance.  A socket that cannot
        // even be built (a malformed stt-url on the embed, WKWebView's
        // SecurityError on ws:// from http) is the caller's fallback, as it
        // was before the link: the throw would otherwise reject this promise
        // and leave the timer to close a link that never existed.
        let link;
        try {
          link = openSttLink(url, {
            config: sttConfigMessage(lang, {mic: micOf(stream)}), onMessage, onOpen, onGiveUp});
        } catch (_) {
          settled = true;
          clearTimeout(timeout);
          resolve(false);
          return;
        }
        wsRef.current = link;
      });
    } catch (err) {
      return false;
    }
  }, []);

  // ── Browser SpeechRecognition fallback ─────────────────────────────────────

  const startBrowserSTT = useCallback((lang) => {
    if (!SpeechRecognitionAPI) {
      const msg = 'Speech recognition not supported in this browser';
      if (mountedRef.current) setError(msg);
      if (onErrorRef.current) onErrorRef.current(msg);
      return;
    }

    const recognition = new SpeechRecognitionAPI();
    recognition.lang = lang;
    recognition.interimResults = true;
    recognition.continuous = true;
    recognition.maxAlternatives = 1;

    recognition.onstart = () => {
      if (!mountedRef.current) return;
      activeMethodRef.current = 'browser';
      setActiveMethod('browser');
      setIsListening(true);
      setError(null);
    };

    recognition.onresult = (event) => {
      if (!mountedRef.current) return;
      let interim = '';
      let final = '';

      for (let i = event.resultIndex; i < event.results.length; i++) {
        const result = event.results[i];
        const text = result[0].transcript;
        if (result.isFinal) {
          final += text;
          setConfidence(result[0].confidence ?? -1);
        } else {
          interim += text;
        }
      }

      if (final) {
        setTranscript(final.trim());
        if (onResultRef.current) onResultRef.current(final.trim());
      } else if (interim) {
        setTranscript(interim.trim());
        if (onPartialResultRef.current) onPartialResultRef.current(interim.trim());
      }
    };

    recognition.onerror = (event) => {
      if (!mountedRef.current) return;
      // 'no-speech' is common and not a real error
      if (event.error === 'no-speech') return;
      const msg = event.error || 'Speech recognition error';
      setError(msg);
      if (onErrorRef.current) onErrorRef.current(msg);
    };

    recognition.onend = () => {
      if (!mountedRef.current) return;
      setIsListening(false);
    };

    recognitionRef.current = recognition;
    recognition.start();
  }, []);

  // ── Public API ─────────────────────────────────────────────────────────────

  const startListening = useCallback(async (options = {}) => {
    if (!mountedRef.current) return;

    // A pinned language (options or hook config) binds both paths.  With
    // none, the local Whisper detects the spoken language; the browser
    // fallback cannot, so it takes the person's preference, else the
    // browser's own language.
    const pinned = options.language || defaultLanguage || null;

    setError(null);
    setTranscript('');
    setConfidence(-1);

    // Try WebSocket STT first (local HARTOS Whisper)
    const wsOk = await startWebSocketSTT(pinned);
    if (wsOk) return;

    // Fallback to browser SpeechRecognition
    const browserLang = pinned || options.preferredLanguage
      || (typeof navigator !== 'undefined' && navigator.language) || 'en';
    startBrowserSTT(browserLang);
  }, [defaultLanguage, startWebSocketSTT, startBrowserSTT]);

  const stopListening = useCallback(() => {
    // Stop capturing new audio immediately (mic + processor + context), so no
    // more frames are sent after the user releases the mic.
    if (processorRef.current) {
      try { processorRef.current.disconnect(); } catch (_) {}
      processorRef.current = null;
    }
    if (audioCtxRef.current) {
      try { audioCtxRef.current.close(); } catch (_) {}
      audioCtxRef.current = null;
    }
    if (mediaStreamRef.current) {
      mediaStreamRef.current.getTracks().forEach((t) => t.stop());
      mediaStreamRef.current = null;
    }

    // Flush a FINAL transcript before closing the WS. The streaming server only
    // emits {is_final:true} — which is what drives onResult — when it receives
    // {control:'final'} (or at the 30s max-buffer). Closing the socket without
    // it means the trailing audio is never transcribed and onResult NEVER
    // fires: every short utterance looked "broken". Send the flush and keep
    // the socket open until the server says it is done, so the final reply
    // (handled by the link's onMessage above) arrives, then close.  finish()
    // also stops any reconnect.
    const link = wsRef.current;
    wsRef.current = null;
    if (link) link.finish();

    // Stop browser SpeechRecognition
    if (recognitionRef.current) {
      try { recognitionRef.current.stop(); } catch (_) {}
      recognitionRef.current = null;
    }

    activeMethodRef.current = null;
    if (mountedRef.current) {
      setActiveMethod(null);
      setIsListening(false);
    }
  }, []);

  const resetTranscript = useCallback(() => {
    if (!mountedRef.current) return;
    setTranscript('');
    setConfidence(-1);
    setError(null);
  }, []);

  // ── Cleanup ────────────────────────────────────────────────────────────────

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (wsRef.current) wsRef.current.close();
      if (processorRef.current) try { processorRef.current.disconnect(); } catch (_) {}
      if (audioCtxRef.current) try { audioCtxRef.current.close(); } catch (_) {}
      if (mediaStreamRef.current) mediaStreamRef.current.getTracks().forEach((t) => t.stop());
      if (recognitionRef.current) try { recognitionRef.current.stop(); } catch (_) {}
    };
  }, []);

  return {
    transcript,
    isListening,
    confidence,
    startListening,
    stopListening,
    resetTranscript,
    error,
    // Path indicator: 'ws' when local HARTOS Whisper is connected,
    // 'browser' when falling back to the browser SpeechRecognition API
    // (cloud-backed in Chrome/Edge), null when idle.  UI uses this to
    // show users whether their audio stays local or is sent to the cloud.
    activeMethod,
    usingFallback: activeMethod === 'browser',
  };
}
