/**
 * chatRetry.test.js — #125 pin the MAX_RETRIES contract + verify
 * classifyError + getBackoff helpers stay stable.
 *
 * #125 root cause: Demopage handleSend used `while (!localSuccess)`
 * and `while (true)` with no upper bound — if classifyError kept
 * returning retryable=true (which it does for offline / timeout /
 * network error / 429 / 5xx), the loop ran indefinitely.
 *
 * This test pins:
 *   * MAX_RETRIES is exported and sane (>= 5, <= 20)
 *   * getBackoff caps at MAX_BACKOFF_MS no matter how high retryCount goes
 *   * classifyError returns retryable=false for 401 (the only
 *     non-retryable terminal status we recognize today)
 *   * 5xx + 429 + timeout + offline are all retryable
 */

const {
  classifyError,
  getBackoff,
  makeMsgId,
  BASE_BACKOFF_MS,
  MAX_BACKOFF_MS,
  MAX_RETRIES,
} = require('../../utils/chatRetry');

describe('#125 chatRetry contract', () => {
  test('MAX_RETRIES is exported and within sane bounds', () => {
    expect(typeof MAX_RETRIES).toBe('number');
    expect(MAX_RETRIES).toBeGreaterThanOrEqual(5);
    expect(MAX_RETRIES).toBeLessThanOrEqual(20);
  });

  test('getBackoff caps at MAX_BACKOFF_MS regardless of retry count', () => {
    // First retry: 2^0 * 2000 = 2000ms
    expect(getBackoff(0)).toBe(BASE_BACKOFF_MS);
    // 4th retry: 2^3 * 2000 = 16000ms (under cap)
    expect(getBackoff(3)).toBe(16000);
    // 5th retry: 2^4 * 2000 = 32000ms -> capped to MAX_BACKOFF_MS (30000)
    expect(getBackoff(4)).toBe(MAX_BACKOFF_MS);
    // Way beyond — still capped
    expect(getBackoff(100)).toBe(MAX_BACKOFF_MS);
  });

  test('classifyError: 401 is NOT retryable (the only terminal status)', () => {
    const result = classifyError({response: {status: 401}});
    expect(result.retryable).toBe(false);
    expect(result.reason).toMatch(/session expired/i);
  });

  test('classifyError: 429 IS retryable', () => {
    expect(classifyError({response: {status: 429}}).retryable).toBe(true);
  });

  test('classifyError: 500 IS retryable', () => {
    expect(classifyError({response: {status: 500}}).retryable).toBe(true);
  });

  test('classifyError: timeout IS retryable', () => {
    expect(classifyError({code: 'ECONNABORTED'}).retryable).toBe(true);
    expect(classifyError({message: 'request timeout'}).retryable).toBe(true);
  });

  test('classifyError: network error IS retryable', () => {
    expect(classifyError({code: 'ERR_NETWORK'}).retryable).toBe(true);
    expect(classifyError({message: 'Network Error'}).retryable).toBe(true);
  });

  test('classifyError offline detection (jsdom default)', () => {
    // jsdom defaults navigator.onLine = true; this validates the
    // happy path (offline branch tested manually in browser).
    const result = classifyError({response: {status: 500}});
    expect(result.retryable).toBe(true);
  });

  test('makeMsgId produces unique IDs', () => {
    const ids = new Set();
    for (let i = 0; i < 50; i++) ids.add(makeMsgId());
    expect(ids.size).toBe(50);
    for (const id of ids) {
      expect(id).toMatch(/^msg_\d+_[a-z0-9]+$/);
    }
  });
});

// The "✦ Thought for X" pill (ChatMessageList) and the no-reply reasons
// (Demopage) both decide "did this turn get a reply?" from these two.
describe('a chat turn and its reply', () => {
  const {isReplyMessage, turnHasReply} = require('../../utils/chatRetry');

  test('assistant text is a reply; an empty assistant bubble is not', () => {
    expect(isReplyMessage({type: 'assistant', content: 'Hello'})).toBe(true);
    expect(isReplyMessage({type: 'assistant', content: '   '})).toBe(false);
    expect(isReplyMessage({type: 'assistant'})).toBe(false);
  });

  test('a setup card or a plan card answers in place of text', () => {
    expect(isReplyMessage({type: 'llm_setup_card', setupCard: {model_name: 'm'}})).toBe(true);
    expect(isReplyMessage({type: 'plan_card', plan: {steps: []}})).toBe(true);
  });

  test.each([
    'user', 'system', 'thinking_container', 'setup_progress', 'workflow_flowchart',
  ])('%s is not a reply', (type) => {
    expect(isReplyMessage({type, content: 'text'})).toBe(false);
  });

  test('a turn runs from its user message to the next one', () => {
    const msgs = [
      {type: 'user', content: 'first'},
      {type: 'thinking_container', thinkingSteps: []},
      {type: 'user', content: 'second'},
      {type: 'assistant', content: 'answer to second'},
    ];
    expect(turnHasReply(msgs, 0)).toBe(false);
    expect(turnHasReply(msgs, 2)).toBe(true);
  });
});

// The id a chat turn is sent under.  Demopage.handleSend starts every send
// with this; the id is the turn's message id and its request_id (what
// NunbaChatProvider sends), and the ref is what the envelope readers
// (isOtherTurnEnvelope) compare against.  Measured 2026-10-11: one page sent
// two voice turns 29 s apart under one id, because the page minted a uuid
// once and reused it; review of e578848d then showed the inline mint could
// regress to `ref.current || makeMsgId()` with every test green.
describe('startTurn: every send is a new turn', () => {
  const {startTurn} = require('../../utils/chatRetry');

  test('two sends of one page get two ids, and the ref follows the latest', () => {
    const ref = {current: null};
    const first = startTurn(ref);
    expect(ref.current).toBe(first);
    const second = startTurn(ref);
    expect(second).not.toBe(first);
    expect(ref.current).toBe(second);
  });

  test('an id already held by the ref is never reused', () => {
    const held = 'msg_1760160492473_k3j9x1';
    const ref = {current: held};
    const id = startTurn(ref);
    expect(id).not.toBe(held);
    expect(ref.current).toBe(id);
  });

  test('the turn id is a message id, so one id names the bubble and the request', () => {
    expect(startTurn({current: null})).toMatch(/^msg_\d+_[a-z0-9]+$/);
  });

  test('the ref is written before the id is returned to the caller', () => {
    // The POST and the first trace can race the next render; the reader's
    // ref must already name this turn when startTurn returns.
    let seen = null;
    const ref = {};
    Object.defineProperty(ref, 'current', {
      set(v) { seen = v; },
      get() { return seen; },
    });
    const id = startTurn(ref);
    expect(seen).toBe(id);
  });
});

// Review of Nunba 873f5a06 + 1c90e2a4 (rv_heard, 2026-11-29): the heard-turn
// helpers had source guards only.  These drive them.
describe('an open-mic final takes the turn only when HARTOS takes it up', () => {
  const fresh = () => {
    jest.resetModules();
    return require('../../utils/chatRetry');
  };

  test('minting leaves the turn the person is in current', () => {
    const cr = fresh();
    const ref = {current: null};
    const typed = cr.startTurn(ref);
    const heard = cr.mintHeardTurn();
    expect(heard).not.toBe(typed);
    expect(ref.current).toBe(typed);
  });

  test('promotion takes the turn once, and only once', () => {
    const cr = fresh();
    const ref = {current: null};
    cr.startTurn(ref);
    const heard = cr.mintHeardTurn();
    expect(cr.promoteHeardTurn(ref, heard)).toBe(true);
    expect(ref.current).toBe(heard);
    expect(cr.promoteHeardTurn(ref, heard)).toBe(false);
  });

  test('a send id with its mark promotes the turn it names', () => {
    const cr = fresh();
    const ref = {current: null};
    cr.startTurn(ref);
    const heard = cr.mintHeardTurn();
    expect(cr.promoteHeardTurn(ref, `${heard}-intermediate-2`)).toBe(true);
    expect(ref.current).toBe(heard);
  });

  test('a final minted before a newer typed send never takes the turn back', () => {
    const cr = fresh();
    const ref = {current: null};
    cr.startTurn(ref);
    const heard = cr.mintHeardTurn();
    const typed = cr.startTurn(ref);
    expect(cr.promoteHeardTurn(ref, heard)).toBe(false);
    expect(ref.current).toBe(typed);
  });

  test('of two pending finals the newer one wins and the older is dropped', () => {
    const cr = fresh();
    const ref = {current: null};
    cr.startTurn(ref);
    const first = cr.mintHeardTurn();
    const second = cr.mintHeardTurn();
    expect(cr.promoteHeardTurn(ref, second)).toBe(true);
    expect(cr.promoteHeardTurn(ref, first)).toBe(false);
    expect(ref.current).toBe(second);
  });

  test('an id that is no pending final, or no id, promotes nothing', () => {
    const cr = fresh();
    const ref = {current: null};
    const typed = cr.startTurn(ref);
    for (const id of [typed, 'msg_1_other', '', null, undefined, 'None']) {
      expect(cr.promoteHeardTurn(ref, id)).toBe(false);
    }
    expect(ref.current).toBe(typed);
  });

  test('many unanswered finals do not pile up: an old one can no longer promote', () => {
    const cr = fresh();
    const ref = {current: null};
    cr.startTurn(ref);
    const oldest = cr.mintHeardTurn();
    for (let i = 0; i < 400; i += 1) cr.mintHeardTurn();
    expect(cr.promoteHeardTurn(ref, oldest)).toBe(false);
  });
});
