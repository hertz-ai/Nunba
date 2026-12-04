/**
 * #20-D: an agent's own push is heard only where that agent is in front.
 *
 * Owner 2026-12-01 ~12:5x IST: "for autonomous push from agent it shd be
 * across all devices with same persona , when it plays video or speaks as
 * long as the agent is running in foreground or send notification".
 *
 * A message or clip of no person's turn (an empty request id: the owner's
 * scheduled agents, /time_agent; or 'daemon_<goal>': a background goal) that
 * names its agent (prompt_id) is voiced only where that agent's chat is in
 * front and the page is visible.  Elsewhere it is a notification (N2,
 * AgentOverlay).  Without a prompt_id (an older server) nothing changes, and
 * a person's turn keeps "only the device you used".
 * Design: D:\claude_scratch\60687043\design_20D\agent_push_voice.md
 * (approved for N1/N2 by hartos-91, 2026-12-01).
 */

const {
  shouldPlayPushedClip,
  speaksPushedText,
  agentPushPlaysHere,
} = require('../../utils/ttsGuards');

const GOAL = 'daemon_goal_20261201_142500_ab12cd34';
const ON = true;
const NONE = new Set();
const front = (promptId, visible = true) => ({promptId, visible});
const clip = (requestId, promptId) => ({
  generated_audio_url: '/tts/audio/a.wav',
  request_id: requestId,
  ...(promptId === undefined ? {} : {prompt_id: promptId}),
});

describe('agentPushPlaysHere: the one rule', () => {
  test('its agent in front of a visible page', () => {
    expect(agentPushPlaysHere(342, front('342'))).toBe(true);
    expect(agentPushPlaysHere('342', front(342))).toBe(true);
  });

  test('another agent in front, a hidden page, or nothing in front', () => {
    expect(agentPushPlaysHere('342', front('999'))).toBe(false);
    expect(agentPushPlaysHere('342', front('342', false))).toBe(false);
    expect(agentPushPlaysHere('342', null)).toBe(false);
    expect(agentPushPlaysHere('342', undefined)).toBe(false);
    expect(agentPushPlaysHere('342', front(undefined))).toBe(false);
  });

  test('a push that names no agent never counts as in front', () => {
    expect(agentPushPlaysHere(undefined, front(undefined))).toBe(false);
    expect(agentPushPlaysHere('', front(''))).toBe(false);
    expect(agentPushPlaysHere(null, front('342'))).toBe(false);
  });
});

describe("an agent's own clip plays only where that agent is in front", () => {
  test('a background goal\'s clip plays with its agent in front of a visible page', () => {
    expect(shouldPlayPushedClip(clip(GOAL, 342), null, ON, NONE, '', front('342'))).toBe(true);
  });

  test('every send of the run plays the same way, whatever turn the page is on', () => {
    expect(shouldPlayPushedClip(clip(`${GOAL}-intermediate-2`, '342'), 'msg_1', ON, new Set(['msg_1']), 'msg_1', front('342'))).toBe(true);
  });

  test('a scheduled agent\'s clip (no request id) plays with its agent in front', () => {
    expect(shouldPlayPushedClip(clip('', '342'), null, ON, NONE, '', front('342'))).toBe(true);
    expect(shouldPlayPushedClip(clip(undefined, '342'), 'msg_1', ON, NONE, '', front('342'))).toBe(true);
  });

  test('another agent in front: not heard', () => {
    expect(shouldPlayPushedClip(clip(GOAL, '342'), null, ON, NONE, '', front('999'))).toBe(false);
    expect(shouldPlayPushedClip(clip('', '342'), null, ON, NONE, '', front('999'))).toBe(false);
  });

  test('page hidden (minimised): not heard', () => {
    expect(shouldPlayPushedClip(clip(GOAL, '342'), null, ON, NONE, '', front('342', false))).toBe(false);
    expect(shouldPlayPushedClip(clip('', '342'), null, ON, NONE, '', front('342', false))).toBe(false);
  });

  test('a caller that says nothing about the front (the floating window, the embed) hears no agent push', () => {
    expect(shouldPlayPushedClip(clip(GOAL, '342'), null, ON)).toBe(false);
    expect(shouldPlayPushedClip(clip('', '342'), null, ON)).toBe(false);
  });

  test('speaker off: not heard, even in front', () => {
    expect(shouldPlayPushedClip(clip(GOAL, '342'), null, false, NONE, '', front('342'))).toBe(false);
  });
});

describe('what does not name an agent, or is a person\'s turn, is as before', () => {
  test('a background clip with no prompt_id still never plays', () => {
    expect(shouldPlayPushedClip(clip(GOAL), null, ON, NONE, '', front('342'))).toBe(false);
  });

  test('a clip with no id and no prompt_id still plays', () => {
    expect(shouldPlayPushedClip(clip(undefined), 'msg_1', ON, NONE, '', front('999'))).toBe(true);
  });

  test("a person's turn from another device stays silent, even with its agent in front", () => {
    expect(shouldPlayPushedClip(clip('msg_9', '342'), null, ON, NONE, '', front('342'))).toBe(false);
  });

  test("this page's own turn still plays, whatever is in front", () => {
    expect(shouldPlayPushedClip(clip('msg_9', '342'), 'msg_9', ON, new Set(['msg_9']), 'msg_9', front('999'))).toBe(true);
    expect(shouldPlayPushedClip(clip('msg_9-intermediate-1', '342'), 'msg_9', ON, new Set(['msg_9']), 'msg_9', front('342', false))).toBe(true);
  });
});

describe("an agent's pushed text, spoken by the page itself", () => {
  test('spoken only with its agent in front of a visible page', () => {
    expect(speaksPushedText(GOAL, null, NONE, '', {promptId: '342', front: front('342')})).toBe(true);
    expect(speaksPushedText('', null, NONE, '', {promptId: 342, front: front('342')})).toBe(true);
  });

  test('another agent in front, or hidden, or no front given: not spoken', () => {
    expect(speaksPushedText(GOAL, null, NONE, '', {promptId: '342', front: front('999')})).toBe(false);
    expect(speaksPushedText('', null, NONE, '', {promptId: '342', front: front('342', false)})).toBe(false);
    expect(speaksPushedText('', null, NONE, '', {promptId: '342'})).toBe(false);
  });

  test('text that names no agent is spoken as before', () => {
    expect(speaksPushedText(GOAL, null, NONE, '')).toBe(true);
    expect(speaksPushedText('', 'msg_1', NONE, '')).toBe(true);
  });

  test("a person's turn is as before: only the device used", () => {
    expect(speaksPushedText('msg_9-intermediate-1', null, NONE, '', {promptId: '342', front: front('342')})).toBe(false);
    expect(speaksPushedText('msg_9-intermediate-1', 'msg_9', new Set(['msg_9']), 'msg_9', {promptId: '342', front: front('999')})).toBe(true);
  });
});
