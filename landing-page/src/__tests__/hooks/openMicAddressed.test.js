/**
 * A mic the chat page opened by itself sends what it hears, marked open_mic.
 *
 * The page starts its mic on its own once speech recognition is ready
 * (Demopage's bootstrap poll calls handleStart with no click).  From 11-03 to
 * 11-25 such a mic sent a final only when it started with "Nunba", after room
 * speech became agent turns on 2026-11-03 ("1.5°C 1.5°C", "And he leaves me
 * sickly..." each ran the tutor for minutes).  On 2026-11-24 that drop ate the
 * owner's own words ("[STT] open mic: 39 / 87 chars not addressed to Nunba,
 * not sent").  Owner 2026-11-24/25: "Saying Nunba for a speech therapy agent
 * is not gonna work", "mic is on by default is the design".  So the page
 * gates nothing: every final goes through the same send as a clicked mic,
 * marked open_mic.  From 11-25 to 12-01 HARTOS then judged whether it was
 * meant for the agent (not_addressed) and the page showed the bubble muted,
 * "Heard - not for me".  Owner 2026-11-30 19:34 IST agreed that judge goes,
 * and 2026-12-01 asked why it was still there: every open-mic final is now a
 * turn of the person's session, handled exactly like a typed message.
 * A mic the person clicked open is unchanged: everything they say is sent,
 * unmarked.
 *
 * Two parts are tested here:
 *   - the helpers in hooks/useSpeechRecognition.js, called directly;
 *   - Demopage's own handlers, RUN, not read: the Whisper tier's onmessage,
 *     the Web Speech tier's onresult, handleSend's open-mic mark and its
 *     reply, the STT-ready poll and the "Hey Nunba" listener.
 *     Demopage is too large to render in a unit test, so each handler's real
 *     text is cut out of the page (between the markers below) and executed
 *     with the page's state stubbed.  A changed handler changes what these
 *     tests see; a missing marker fails loudly.
 *
 * OPEN_MIC_DEMOPAGE=<path> runs the same tests against another copy of
 * Demopage.js (the parent commit, a mutant) to show they fail there.
 *
 *   npx react-scripts test --watchAll=false src/__tests__/hooks/openMicAddressed.test.js
 */
const speechHook = require('../../hooks/useSpeechRecognition');

const {
  addressedToNunba, micTurnText, OPEN_MIC_CUE, hearsAgentVoice, agentVoiceTailMs,
} = speechHook;
const {EMPTY_REPLY_REASON} = require('../../utils/chatRetry');
const {repeatsShownMessage} = require('../../constants/chatBubble');

const fs = require('fs');
const path = require('path');

const PAGE = process.env.OPEN_MIC_DEMOPAGE
  || path.join(__dirname, '..', '..', 'pages', 'Demopage.js');
const SRC = fs.readFileSync(PAGE, 'utf8');
// The page's mic frame size, read from the page so it cannot drift.
const MIC_FRAME_SAMPLES = Number(SRC.match(/const MIC_FRAME_SAMPLES = (\d+);/)[1]);

// The three Whisper finals that reached agent 54 as turns on 2026-11-03, and
// the owner's own words the old filter dropped on 2026-11-24.
const ROOM_SPEECH = [
  '1.5°C 1.5°C',
  'Learner to learner to learner wants to restart learning from the business by',
  'And he leaves me sickly, sickly, sickly, sickly, sickly',
];
const OWNER_SPEECH = 'hello do you hear me';

describe('speech addressed to Nunba (the "Hey Nunba" listener only)', () => {
  test.each(ROOM_SPEECH)('room speech is not addressed: %s', (said) => {
    expect(addressedToNunba(said)).toBeNull();
  });

  test('what follows the name is the turn, in the words as spoken', () => {
    expect(addressedToNunba('Nunba, what is two plus two?')).toBe('what is two plus two?');
    expect(addressedToNunba('hey nunba open my lesson')).toBe('open my lesson');
    expect(addressedToNunba('Okay NUNBA. Continue my lesson')).toBe('Continue my lesson');
  });

  test('the name with nothing after it is addressed but empty', () => {
    expect(addressedToNunba('Nunba.')).toBe('');
    expect(addressedToNunba('hey nunba')).toBe('');
  });

  test('the name counts only as a whole word', () => {
    expect(addressedToNunba('the nunbas are here')).toBeNull();
    expect(addressedToNunba('mynunba app')).toBeNull();
  });

  test('no text is not addressed', () => {
    expect(addressedToNunba('')).toBeNull();
    expect(addressedToNunba(undefined)).toBeNull();
  });
});

describe('what a mic final sends', () => {
  test.each([...ROOM_SPEECH, OWNER_SPEECH])('what was said, trimmed, with or without the name: %s', (said) => {
    expect(micTurnText(`  ${said}  `)).toBe(said);
  });

  test('speech naming Nunba is sent as said, name included', () => {
    expect(micTurnText('Nunba, continue my lesson')).toBe('Nunba, continue my lesson');
  });

  test('silence sends nothing', () => {
    expect(micTurnText('   ')).toBeNull();
    expect(micTurnText(undefined)).toBeNull();
  });
});

// ── Demopage's handlers, run with the page's state stubbed ──────────────

function cut(src, start, end) {
  const a = src.indexOf(start);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = src.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return src.slice(a, b);
}

// What the person would see: the composer's successive contents, the turns
// sent (the composer as it stood when handleSend fired) and what handleSend
// was told about each (marks).  Timers run only when flushed, so "1 s of
// silence" is a flush.
function pageStubs() {
  const page = { composer: [], live: [], sent: [], marks: [], logs: [], toasts: [],
    ttsActiveRef: { current: false }, agentVoiceEndedAtRef: { current: null },
    // The Whisper tier's agent-voice tail (one frame, as with no latencies).
    tailMs: (MIC_FRAME_SAMPLES / 16000) * 1000 };
  // The chat's live row, as the person would see it change.
  page.setLiveHeard = (v) => { page.live.push(v); };
  const timers = new Map();
  let nextTimer = 0;
  page.setInputMessage = (v) => { page.composer.push(v); };
  page.handleSendRef = {
    // An open-mic send carries its own words (how.text); any other send
    // takes the composer as it stands.
    current: (how) => {
      page.sent.push(how && how.openMic ? how.text : page.composer[page.composer.length - 1]);
      page.marks.push(how ? how.openMic === true : false);
    },
  };
  page.setTimeout = (cb) => { nextTimer += 1; timers.set(nextTimer, cb); return nextTimer; };
  page.clearTimeout = (id) => { timers.delete(id); };
  page.flush = () => { const due = [...timers.values()]; timers.clear(); due.forEach((cb) => cb()); };
  page.console = { log: (line) => { page.logs.push(line); } };
  page.pushNotification = (n) => { page.toasts.push(n); };
  return page;
}

const TIER_ARGS = ['micTurnText', 'unprompted', 'setInputMessage',
  'handleSendRef', 'setTimeout', 'clearTimeout', 'console',
  'setLiveHeard', 'hearsAgentVoice', 'agentVoiceTailMs', 'ttsActiveRef', 'agentVoiceEndedAtRef',
  'tailMs', 'MIC_FRAME_SAMPLES'];
const tierArgs = (page, unprompted) => [micTurnText, unprompted,
  page.setInputMessage, page.handleSendRef, page.setTimeout, page.clearTimeout, page.console,
  page.setLiveHeard, hearsAgentVoice, agentVoiceTailMs, page.ttsActiveRef, page.agentVoiceEndedAtRef,
  page.tailMs, MIC_FRAME_SAMPLES];

// Tier 1: the streaming-Whisper socket's onmessage.
function whisperMic(unprompted) {
  const tier = cut(SRC, 'const _useStreamingWhisper = async () => {', 'const _useWebSpeech = () => {');
  // The socket's message handler, handed to the shared speech link
  // (openSttLink) since 2026-11-24.
  const handler = cut(tier, 'const onMessage = (evt) => {', '\n        const onGiveUp');
  const page = pageStubs();
  // eslint-disable-next-line no-new-func
  const onmessage = new Function(...TIER_ARGS,
    `let fullText = ''; let autoSendTimer = null;\n${handler}\nreturn onMessage;`,
  )(...tierArgs(page, unprompted));
  page.hear = (...msgs) => {
    msgs.forEach(([text, isFinal]) => onmessage({ data: JSON.stringify({ text, is_final: isFinal }) }));
    page.flush();
    return page;
  };
  return page;
}

// Tier 2: the browser's SpeechRecognition onresult.  Chrome keeps every
// result of the session and marks where the new ones start.
function webSpeechMic(unprompted) {
  const tier = cut(SRC, 'const _useWebSpeech = () => {', '// Tier cascade:');
  const handler = cut(tier, 'recognition.onresult = (event) => {', '\n      recognition.onerror');
  const page = pageStubs();
  // eslint-disable-next-line no-new-func
  const onresult = new Function(...TIER_ARGS,
    `let committedText = ''; let autoSendTimer = null; const recognition = {};\n${handler}\nreturn recognition.onresult;`,
  )(...tierArgs(page, unprompted));
  const results = [];
  page.hear = (...events) => {
    events.forEach((event) => {
      const resultIndex = results.length;
      event.forEach(([transcript, isFinal]) => {
        const r = [{ transcript }];
        r.isFinal = isFinal;
        results.push(r);
      });
      onresult({ resultIndex, results: results.slice() });
    });
    page.flush();
    return page;
  };
  return page;
}

const OPEN_MIC = true;
const CLICKED = false;
// What the person is typing in the chat box while the open mic hears the room.
const TYPED = 'what I am typing';

describe('a mic the page opened, Whisper tier', () => {
  test.each([...ROOM_SPEECH, OWNER_SPEECH])('a final without "Nunba" is sent as a turn, marked open_mic: %s', (said) => {
    const page = whisperMic(true).hear([said.slice(0, 8), false], [said, true]);
    expect(page.sent).toEqual([said]);
    expect(page.marks).toEqual([OPEN_MIC]);
    // The open mic never writes into the chat box, not even its final.
    expect(page.composer).toEqual([]);
  });

  test('with text typed in the box, a final sends its own words and the box keeps the typed text', () => {
    const page = whisperMic(true);
    page.composer.push(TYPED);
    page.hear([OWNER_SPEECH.slice(0, 5), false], [OWNER_SPEECH, true]);
    expect(page.sent).toEqual([OWNER_SPEECH]);
    expect(page.marks).toEqual([OPEN_MIC]);
    expect(page.composer).toEqual([TYPED]);
  });

  test('speech naming Nunba is sent as said, marked open_mic', () => {
    const page = whisperMic(true).hear(['Nunba, continue', false], ['Nunba, continue my lesson.', true]);
    expect(page.sent).toEqual(['Nunba, continue my lesson.']);
    expect(page.marks).toEqual([OPEN_MIC]);
  });

  test('the drop is gone: no "not addressed to Nunba" line is left in the page', () => {
    expect(SRC).not.toContain('not addressed to Nunba');
    expect(SRC).not.toContain('toldToSayName');
  });
});

describe('the mic button starts the same always-on mic', () => {
  // Owner 2026-11-29: "the click of mic butto is to start the always on mic,
  // these are not two different or sepewrate things they are one and the
  // same", and "canonicalise into the clicked path".  Until then a click
  // opened a push-to-talk mic: its words filled the text box, its turns went
  // unmarked, and the agent's voice only muted it.  Dropped by that ruling:
  // mic dictation into the text box.  Every case in this file now runs the
  // one path the button and the page both start.
  test('one mic path: no second kind of mic is left in the page', () => {
    expect(SRC).not.toContain('UNPROMPTED_MIC');
    expect(SRC).not.toMatch(/\bunprompted\b/);
    expect(SRC).toContain('const handleStart = () => {');
    expect(SRC).toContain('sttConfigMessage(undefined, { continuous: true })');
    expect(SRC).toContain("handleSendRef.current({ openMic: true, text: fullText });");
    // The mic's Stop sends its last words as its own text, never the box.
    expect(SRC).not.toMatch(/fullText\.trim\(\) && handleSendRef\.current\) \{\s+handleSendRef\.current\(\);/);
  });
});

describe('a mic the page opened, Web Speech tier', () => {
  test('a final without "Nunba" is sent as a turn, marked open_mic', () => {
    const page = webSpeechMic(true).hear(
      [['And he leaves me', false]], [['And he leaves me sickly sickly', true]]);
    expect(page.sent).toEqual(['And he leaves me sickly sickly']);
    expect(page.marks).toEqual([OPEN_MIC]);
    // The open mic never writes into or clears the chat box.
    expect(page.composer).toEqual([]);
  });

  test('with text typed in the box, a final sends its own words and the box keeps the typed text', () => {
    const page = webSpeechMic(true);
    page.composer.push(TYPED);
    page.hear([['hello do', false]], [[OWNER_SPEECH, true]]);
    expect(page.sent).toEqual([OWNER_SPEECH]);
    expect(page.marks).toEqual([OPEN_MIC]);
    expect(page.composer).toEqual([TYPED]);
  });

  test('two finals inside one second are one turn, words apart', () => {
    const page = webSpeechMic(true).hear(
      [['open my lesson', true]], [[' read it aloud', true]]);
    expect(page.sent).toEqual(['open my lesson read it aloud']);
    expect(page.marks).toEqual([OPEN_MIC]);
  });
});


describe('handleSend carries the open-mic mark and its own words', () => {
  // handleSend's first lines read what it was called with, and the words of
  // the turn: an open-mic send's own text, else the chat box.
  function turnOf(how, inputMessage) {
    const block = cut(SRC, 'const handleSend = async (how) => {', '// Prime TTS audio element');
    // eslint-disable-next-line no-new-func
    return new Function('how', 'inputMessage',
      `${block.replace('const handleSend = async (how) => {', '')}\nreturn { openMic, turnText };`,
    )(how, inputMessage);
  }

  test('an open-mic send is marked; a click event or no argument is not', () => {
    expect(turnOf({ openMic: true, text: 'x' }, '').openMic).toBe(true);
    expect(turnOf({ openMic: false }, '').openMic).toBe(false);
    expect(turnOf({ type: 'click', target: {} }, '').openMic).toBe(false);
    expect(turnOf(undefined, '').openMic).toBe(false);
  });

  test('an open-mic send takes its own words, not what is typed in the box', () => {
    expect(turnOf({ openMic: true, text: OWNER_SPEECH }, TYPED).turnText).toBe(OWNER_SPEECH);
  });

  test('a click or a clicked mic sends the box, as before', () => {
    expect(turnOf({ type: 'click', target: {} }, TYPED).turnText).toBe(TYPED);
    expect(turnOf({ openMic: false, text: 'ignored' }, TYPED).turnText).toBe(TYPED);
    expect(turnOf(undefined, TYPED).turnText).toBe(TYPED);
  });

  test('handleSend never clears the box for an open-mic turn', () => {
    const send = cut(SRC, 'const handleSend = async (how) => {', 'handleSendRef.current = handleSend;');
    expect(send.split("if (!openMic) setInputMessage('');").length - 1).toBe(2);
    expect(send).toContain('if (!openMic && textareaRef.current) {');
    // Every use of the box's text in handleSend goes through turnText.
    expect(send.split('inputMessage').length - 1).toBe(1);
  });

  test('the chat request sends the turn text, and open_mic only for a marked turn', () => {
    const body = cut(SRC, 'const localResult = await chatApi.chat({', '});');
    expect(body).toContain('text: turnText,');
    expect(body).toContain('...(openMic ? { open_mic: true } : {}),');
  });

  test('a queued open-mic turn keeps its mark and words through both drains, never via the box', () => {
    expect(SRC).toContain('{ text: turnText.trim(), id: Date.now(), openMic }');
    expect(SRC).toContain('(text) => setMessageQueue((prev) => [...prev, { text, id: Date.now(), openMic }]),');
    const sends = SRC.split('handleSendRef.current({ openMic: next.openMic === true, text: next.text })').length - 1;
    expect(sends).toBe(2);
    const boxWrites = SRC.split('if (!next.openMic) setInputMessage(next.text);').length - 1;
    expect(boxWrites).toBe(2);
  });
});

// Owner 2026-11-30 19:34 IST: the "is this for me?" judge and the "Heard - not
// for me" row go; 2026-12-01: "i still see Heard - not for me, i thought we
// already removed as per yesterday's discussion".  Until then an open-mic
// final HARTOS judged not addressed got no reply, kept the turn it was in, and
// its bubble was marked heard (shown muted).  Now the page reads no such
// verdict: an open-mic final's reply is handled exactly as a typed turn's.
// handleSend's reply code, from the no_content check to the auto-save, is cut
// out of the page and run for both kinds of turn with the same reply.
describe('an open-mic final is a turn like a typed one (owner 2026-11-30 / 12-01)', () => {
  function reply(openMic, resultData) {
    const block = cut(SRC, "const replyPushed = resultData.status === 'no_content';",
      '// Auto-save after each response');
    const page = pageStubs();
    const taken = [];
    // The person's bubble, already marked sent when the reply arrived.
    let messages = [{ messageId: 'm1', type: 'user', content: 'say ball', status: 'sent', error: null }];
    const scope = {
      openMic, resultData, msgId: 'm1',
      responseText: resultData.text || resultData.response,
      cardConsumedText: false,
      turnAgent: { prompt_id: '355' },
      takeHeardTurnRef: { current: (id) => { taken.push(id); } },
      // Demopage's own updateMessageStatus: merge the updates into that bubble.
      updateMessageStatus: (id, updates) => {
        messages = messages.map((m) => (m.messageId === id ? { ...m, ...updates } : m));
      },
      setMessages: (v) => { messages = typeof v === 'function' ? v(messages) : v; },
      repeatsShownMessage,
      setShouldScroll: () => {},
      shouldSpeakLocalReply: () => false,
      ttsEnabled: false,
      tts: { isAvailable: false, speak: () => Promise.resolve() },
      isDraftReply: () => false,
      hasServerAudioPayload: () => false,
      realtimeService: { connected: true },
      logger: { log: () => {}, warn: () => {} },
      console: page.console,
      EMPTY_REPLY_REASON,
    };
    const names = Object.keys(scope);
    // eslint-disable-next-line no-new-func
    new Function(...names, block)(...names.map((n) => scope[n]));
    // The reply bubble's clock is the only thing that differs run to run.
    const rows = messages.map(({ timestamp, ...row }) => row);
    return { rows, taken, logs: page.logs };
  }

  test('a reply with words: the open-mic final takes the turn, and the rows match a typed turn\'s', () => {
    const said = { text: 'Say ball with me.' };
    const open = reply(true, said);
    const typed = reply(false, said);
    expect(open.taken).toEqual(['m1']);
    expect(typed.taken).toEqual([]);
    expect(open.rows).toEqual(typed.rows);
    expect(open.rows.map((m) => [m.type, m.content])).toEqual([
      ['user', 'say ball'], ['assistant', 'Say ball with me.']]);
  });

  test.each([
    ['no words', ''],
    ['words', 'Say ball with me.'],
  ])('a reply that still says not_addressed (%s) is read as any reply: the turn is taken, nothing is marked heard', (_n, text) => {
    const said = { text, addressed: false, not_addressed: true, reason: 'talking to the audience' };
    const open = reply(true, said);
    const typed = reply(false, said);
    expect(open.taken).toEqual(['m1']);
    expect(open.rows).toEqual(typed.rows);
    expect(open.rows.some((m) => 'heard' in m || 'heardReason' in m)).toBe(false);
    expect(open.logs).toEqual([]);
  });

  test('an empty reply says so on the bubble, for an open-mic final as for a typed turn', () => {
    const open = reply(true, { text: '', not_addressed: true });
    expect(open.rows).toEqual([{ messageId: 'm1', type: 'user', content: 'say ball',
      status: 'failed', error: EMPTY_REPLY_REASON }]);
  });

  // rv_36c0 F2 on 524b01f7: a final heard while the person's own turn runs is
  // answered at once with an acknowledgement (kept) or a held reply (held).
  // Neither is HARTOS taking the final up, so neither takes the turn:
  // the running answer stays current, keeps its voice, traces and clip.
  test('a kept reply (kept, no words) neither takes the turn nor fails the bubble', () => {
    const open = reply(true, { text: '', kept: true, reason: 'heard while answering; answered next' });
    expect(open.taken).toEqual([]);
    expect(open.rows).toEqual([{ messageId: 'm1', type: 'user', content: 'say ball',
      status: 'sent', error: null }]);
  });

  // HARTOS 9d6c50485 (owner 12-02): a person's final is never held at the
  // door any more; the held line left is the inner hold's typed one.
  test('a held reply shows its words but does not take the turn', () => {
    const words = 'This conversation is still answering an earlier message, so this '
      + 'message was not read. Please send the same message again once that answer arrives.';
    const open = reply(true, { text: words, held: true });
    expect(open.taken).toEqual([]);
    expect(open.rows.map((m) => [m.type, m.content])).toEqual([
      ['user', 'say ball'], ['assistant', words]]);
  });

  test('no "Heard - not for me" tag is left to show', () => {
    expect(speechHook.HEARD_NOT_FOR_ME).toBeUndefined();
  });
});

// How the chat list draws a row the open mic heard is pinned by rendering it:
// __tests__/chat/ChatMessageList.test.js ("a row the open mic heard ...").

describe('the cue says the mic is on, and asks for no keyword', () => {
  test('no "Nunba" in the cue', () => {
    expect(OPEN_MIC_CUE).not.toMatch(/nunba/i);
    expect(OPEN_MIC_CUE).toMatch(/microphone is on/i);
  });
});

describe('the STT-ready poll opens the mic as one nobody clicked', () => {
  function poll(readySteps) {
    const block = cut(SRC, 'for (const [type, step] of Object.entries(data.steps)) {',
      "if (data.phase === 'done')");
    const page = pageStubs();
    const opened = [];
    const steps = {};
    readySteps.forEach((type) => { steps[type] = { status: 'ready' }; });
    // eslint-disable-next-line no-new-func
    new Function('data', 'announcedCapsRef', 'CAPABILITY_LABELS', 'OPEN_MIC_CUE',
      'pushNotification', 'isRecording', 'handleStartRef', block,
    )({ steps }, { current: new Set() }, { stt: 'I can hear you now', tts: 'I can speak now' },
      OPEN_MIC_CUE, page.pushNotification, false,
      { current: (...args) => { opened.push(args); } });
    return { toasts: page.toasts, opened };
  }

  test('speech ready: the mic opens, the same start the button makes, and the person is told it is on', () => {
    const { toasts, opened } = poll(['stt']);
    expect(opened).toEqual([[]]);
    expect(toasts).toEqual([{ type: 'success', message: OPEN_MIC_CUE }]);
  });

  test('another capability keeps its own announcement and opens no mic', () => {
    const { toasts, opened } = poll(['tts']);
    expect(opened).toEqual([]);
    expect(toasts).toEqual([{ type: 'success', message: 'I can speak now' }]);
  });
});

describe('the "Hey Nunba" listener', () => {
  // The listener hands over the last result, lower-cased and trimmed.
  function wake(said) {
    const block = cut(SRC, '// Wake word: "Hey Nunba [command]"',
      '\n    };\n    const listener = startContinuousRecognition(');
    const page = pageStubs();
    // eslint-disable-next-line no-new-func
    new Function('text', 'setInputMessage', 'setTimeout', 'handleSendRef', 'addressedToNunba', block,
    )(said.toLowerCase().trim(), page.setInputMessage, page.setTimeout, page.handleSendRef,
      addressedToNunba);
    page.flush();
    return page.sent;
  }

  test('sends what follows the name', () => {
    expect(wake('Hey Nunba, open my lesson')).toEqual(['open my lesson']);
  });

  test.each(['Hey Nunba.', 'the nunbas are here', ...ROOM_SPEECH])('sends nothing: %s', (said) => {
    expect(wake(said)).toEqual([]);
  });
});

// ── The open mic shows the person's words while they speak ──────────────────
// Owner 2026-11-29: live transcription was no longer shown.  Since d5b850d4
// (2026-11-25) the mic the page opens never writes into the composer, and
// the composer was the only place interim words were drawn, so a person saw
// nothing until the turn was sent.  The words now show in the chat's live
// row (Demopage liveHeard, drawn by ChatMessageList) and never in the box.
describe.each([
  ['Whisper tier', whisperMic,
    (page) => page.hear(['can you', false], ['can you hear', false], ['Can you hear me?', true])],
  ['Web Speech tier', webSpeechMic,
    (page) => page.hear([['can you', false]], [['can you hear', false]], [['Can you hear me?', true]])],
])('the live row, %s', (_tier, mic, speak) => {
  test('an open-mic interim shows on screen and never changes the box', () => {
    const page = mic(true);
    page.composer.push(TYPED);
    speak(page);
    expect(page.live.slice(0, 2)).toEqual(['can you', 'can you hear']);
    expect(page.composer).toEqual([TYPED]);
  });

  test('the final settles into one sent turn and the live row is cleared', () => {
    const page = speak(mic(true));
    expect(page.sent).toEqual(['Can you hear me?']);
    expect(page.live[page.live.length - 2]).toBe('Can you hear me?');
    expect(page.live[page.live.length - 1]).toBe('');
  });
});

test('Web Speech tier: an interim heard while the agent speaks is not shown as the person\'s words', () => {
  const page = webSpeechMic(true);
  page.ttsActiveRef.current = true;
  page.hear([['well done, try again', false]]);
  expect(page.live).toEqual([]);
  page.ttsActiveRef.current = false;
  page.hear([['okay', false]]);
  expect(page.live).toEqual(['okay']);
});

// The ghost text is pinned by rendering ChatInputBar: __tests__/chat/ChatInputBarLiveWords.test.js.

// ── rv_livemic forward fixes ────────────────────────────────────────────────
test('Whisper tier: an utterance the server ends with no words takes them off the live row (MF-1)', () => {
  // whisper_tool sends {"text": "", "is_final": true} when an utterance it
  // showed words for ends with none kept (room only, too short, gated out).
  const page = whisperMic(true).hear(['Thank you.', false], ['', true]);
  expect(page.live).toEqual(['Thank you.', '']);
  expect(page.sent).toEqual([]);
});

test('Whisper tier: words decoded while the agent speaks, or inside its tail, are not drawn (d)', () => {
  const page = whisperMic(true);
  page.ttsActiveRef.current = true;
  page.hear(['ball', false]);
  expect(page.live).toEqual([]);
  page.ttsActiveRef.current = false;
  page.agentVoiceEndedAtRef.current = Date.now();
  page.hear(['ball again', false]);
  expect(page.live).toEqual([]);
  page.agentVoiceEndedAtRef.current = Date.now() - 10000;
  page.hear(['my turn', false]);
  expect(page.live).toEqual(['my turn']);
});

test('Whisper tier: a final of audio held from before the voice is still sent, but not drawn over it', () => {
  const page = whisperMic(true);
  page.ttsActiveRef.current = true;
  page.hear(['I said ball', true]);
  expect(page.sent).toEqual(['I said ball']);
  expect(page.live).toEqual(['']);
});

test('Web Speech tier: a final heard while the agent speaks, or inside the tail, is neither drawn nor sent (d)', () => {
  const page = webSpeechMic(true);
  page.ttsActiveRef.current = true;
  page.hear([['well done, try again', true]]);
  expect(page.sent).toEqual([]);
  expect(page.live).toEqual([]);
  page.ttsActiveRef.current = false;
  page.agentVoiceEndedAtRef.current = Date.now();
  page.hear([['again', false]]);
  expect(page.live).toEqual([]);
  page.agentVoiceEndedAtRef.current = Date.now() - 10000;
  page.hear([['okay then', false]]);
  expect(page.live).toEqual(['okay then']);
});

describe("the chat follows a new message: always the person's own, others only at the end (owner 2026-11-29)", () => {
  // eslint-disable-next-line no-new-func
  const {boxAtEnd, followsNewMessages, chatScrollBox} = new Function('window', `${cut(SRC,
    'export function chatScrollBox(endEl) {', '\n// Samples per captured mic frame').replace(/export /g, '')}
     return {chatScrollBox, boxAtEnd, followsNewMessages};`)(window);
  const box = (scrollTop) => {
    const el = document.createElement('div');
    el.style.overflowY = 'auto';
    Object.defineProperty(el, 'scrollHeight', {value: 2000});
    Object.defineProperty(el, 'clientHeight', {value: 600});
    el.scrollTop = scrollTop;
    return el;
  };

  test("the person's own send follows even when they had scrolled up", () => {
    expect(followsNewMessages({lastType: 'user', shouldScroll: false, wasAtEnd: false})).toBe(true);
  });

  test('an agent reply while scrolled up does not move the chat; at the end it follows', () => {
    expect(followsNewMessages({lastType: 'assistant', shouldScroll: false, wasAtEnd: false})).toBe(false);
    expect(followsNewMessages({lastType: 'assistant', shouldScroll: false, wasAtEnd: true})).toBe(true);
  });

  test('a caller that asks for a scroll still gets one', () => {
    expect(followsNewMessages({lastType: 'assistant', shouldScroll: true, wasAtEnd: false})).toBe(true);
  });

  test('the reader is at the end only within a quarter of the box height', () => {
    expect(boxAtEnd(box(1400))).toBe(true);
    expect(boxAtEnd(box(1300))).toBe(true);
    expect(boxAtEnd(box(200))).toBe(false);
  });

  test('the scrolling box is found from the end marker', () => {
    const b = box(0);
    const end = document.createElement('div');
    b.appendChild(end);
    document.body.appendChild(b);
    expect(chatScrollBox(end)).toBe(b);
  });

  // The wiring (listener through re-renders, follow on reply vs own send) is
  // pinned by rendering the page's effects: __tests__/pages/demopageChatScrollFollowsThePerson.test.js.
});
