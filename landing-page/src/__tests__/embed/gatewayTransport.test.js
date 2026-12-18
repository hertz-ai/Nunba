/**
 * gatewayTransport's approval door: an agent's ask (HARTOS person_ask) is
 * answered with its id; an ordinary card's decision keeps its own shape.
 *
 * Review of Nunba 8d2b0c54 (claude-autostart-71, 2026-10-31): decide() posted
 * {agent_id, action, decision, approved} for an ask card too, so the card
 * closed and the ask stayed open, never answered.
 */

import {createGatewayTransport} from '../../embed/transports/gatewayTransport';

const ASK = 'a1b2c3d4e5f60718293a4b5c6d7e8f90';

function transport(status = 200, body = {status: 'ok'}) {
  const posted = [];
  // Plain functions, not jest.fn: this folder also runs under vitest
  // (npm run test:embed), where `jest` is undefined.  `posted` is the record.
  const fetchImpl = (url, init) => {
    posted.push({url, init, body: JSON.parse(init.body)});
    return Promise.resolve({ok: status >= 200 && status < 300, status, json: () => Promise.resolve(body)});
  };
  // What the embed shows the person: every message the transport hands over.
  const shown = [];
  const t = createGatewayTransport({
    sink: {
      request: () => Promise.resolve({ok: true}),
      message: (m) => { shown.push(m.text); },
      fragment: () => {}, layout: () => {},
    },
    gatewayUrl: '/agent',
    getToken: async () => 'tok-person',
    fetchImpl,
    realtime: {on: () => () => {}, off: () => {}},
  });
  return {t, posted, shown};
}

// Owner 2026-12-15: a message sent while the agent is still answering an
// earlier one is kept and answered with that turn.  /chat answers it at once
// with no words and `kept: true`; the app says no sentence of its own.
test('a message kept for the running turn shows nothing: no line and no fallback', async () => {
  const {t, shown} = transport(200, {text: '', response: '', kept: true, success: true});
  await t.send('and one more thing');
  expect(shown).toEqual([]);
});

test('a reply with no words that is not kept still says it was not understood', async () => {
  const {t, shown} = transport(200, {text: '', response: ''});
  await t.send('hello');
  expect(shown).toEqual(["I didn't catch that. Could you say it another way?"]);
});

test('a reply with words shows them', async () => {
  const {t, shown} = transport(200, {text: 'Two apples are in your cart.'});
  await t.send('what is in my cart');
  expect(shown).toEqual(['Two apples are in your cart.']);
});

test("an ask's yes is its answer, sent with the ask's id and the person's token", async () => {
  const {t, posted} = transport(200, {status: 'ok', ask_id: ASK});
  const res = await t.handleAction('approval.decide', {
    type: 'approval', ask_id: ASK, agent_id: '342', action: 'post_the_reel', decision: 'approve'});
  expect(res.ok).toBe(true);
  expect(posted).toHaveLength(1);
  expect(posted[0].url).toBe('/agent/api/agent/approval');
  expect(posted[0].body).toEqual({ask_id: ASK, answer: {decision: 'approve'}});
  expect(posted[0].init.headers.Authorization).toBe('Bearer tok-person');
});

test("an ask's no is answered the same way", async () => {
  const {t, posted} = transport();
  await t.handleAction('approval.decide', {ask_id: ASK, decision: 'deny'});
  expect(posted.map((p) => p.body)).toEqual([{ask_id: ASK, answer: {decision: 'deny'}}]);
});

test('Later on an ask answers nothing: it stays open on her other surfaces', async () => {
  const {t, posted} = transport();
  const res = await t.handleAction('approval.decide', {ask_id: ASK, decision: 'later'});
  expect(res.ok).toBe(true);
  expect(posted).toHaveLength(0);
});

test('a refused answer keeps the card up with the reason', async () => {
  const {t} = transport(409, {status: 'error', reason: 'already_answered'});
  const res = await t.handleAction('approval.decide', {ask_id: ASK, decision: 'approve'});
  expect(res.ok).toBe(false);
  expect(res.code).toBe('http_409');
});

test("an ordinary card's decision keeps its shape", async () => {
  const {t, posted} = transport();
  await t.handleAction('approval.decide', {agent_id: '7', action: 'game_sound:eng-01:bgm', decision: 'deny'});
  expect(posted.map((p) => p.body)).toEqual([
    {agent_id: '7', action: 'game_sound:eng-01:bgm', decision: 'deny', approved: false}]);
});
