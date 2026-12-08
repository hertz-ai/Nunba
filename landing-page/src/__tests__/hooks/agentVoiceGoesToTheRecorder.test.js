/**
 * What the mic hears while the agent speaks goes to the hearing recorder, and
 * nowhere else (#361 P0, page half; the server half is HARTOS 34a2a4124).
 *
 * The page's mic has been deaf while the agent speaks since April (#289): no
 * frame went out, so nobody knows what the browser's echo canceller leaves of
 * the agent's own voice.  Live 2026-12-06..08: 39 / 202 / 116 deaf spans.
 * Before the mic may listen through the agent's voice, that residue has to be
 * measured, so each deaf frame now goes out as ONE self-describing text
 * message, {"control":"agent_voice","pcm":"<base64 PCM16>"}.  The server hands
 * it to the recorder and never to the buffer, the labels or the decoder; an
 * older server skips the unknown message.  It is sent only while the socket is
 * open: nothing enters the reconnect hold, so what the server decodes after an
 * outage is unchanged (the reconnect case runs through the page in
 * chatMicNeverHearsTheAgent.test.js).
 */
import fs from 'fs';
import path from 'path';

const {agentVoiceMessage} = require('../../hooks/useSpeechRecognition');

const pcm = () => Int16Array.from([0, 1, -1, 32767, -32768, 1234]);

describe('the agent_voice message', () => {
  test('carries the frame as base64 PCM16 under control agent_voice', () => {
    const frame = pcm();
    const msg = JSON.parse(agentVoiceMessage(frame));
    expect(msg.control).toBe('agent_voice');
    const bytes = Buffer.from(msg.pcm, 'base64');
    expect(Array.from(new Int16Array(bytes.buffer, bytes.byteOffset, bytes.length / 2))).toEqual(Array.from(frame));
  });

  test('a frame of 4096 samples, as the page captures, encodes whole', () => {
    const frame = new Int16Array(4096).map((_, i) => (i * 37) % 30000 - 15000);
    const bytes = Buffer.from(JSON.parse(agentVoiceMessage(frame)).pcm, 'base64');
    expect(bytes.length).toBe(8192);
    expect(new Int16Array(bytes.buffer, bytes.byteOffset, 4096)[4095]).toBe(frame[4095]);
  });
});

describe('the page mic', () => {
  const src = fs.readFileSync(path.join(__dirname, '../../pages/Demopage.js'), 'utf8');
  // The frame callback's gate (the page has other hearsAgentVoice calls).
  const start = src.indexOf('if (hearsAgentVoice(ttsActiveRef.current, voiceEndedAt, Date.now(), tailMs))');
  const gate = src.slice(start, src.indexOf('deafForVoice = false;', start));

  test('sends the deaf frame to the recorder through the link, and still returns before the decoded stream', () => {
    expect(gate).toMatch(/if \(link\.isOpen\(\)\) link\.send\(agentVoiceMessage\(/);
    expect(gate).toMatch(/return;/);
    expect(gate).not.toMatch(/link\.send\(pcm16\.buffer\)/);
  });
});
