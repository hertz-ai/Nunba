/**
 * The Social chat panel says nothing of its own for a message the agent kept.
 *
 * Owner 2026-12-15: a message sent while the agent is still answering an
 * earlier one is kept and answered with that turn, and the app speaks no
 * canned sentence about it.  /chat answers such a message at once with no
 * words and `kept: true` (HARTOS _admit_chat_turn; Nunba's /chat passes it
 * on).  The panel used to show any reply without words as "I heard you, but
 * I have nothing to add right now.", which would be a canned line again.
 *
 * The provider's tree is not mountable here (as in
 * NunbaChatProvider.pushedClip.test.js), so what handleSend does with a
 * /chat answer is cut out of the provider and run as written.
 */
const fs = require('fs');
const path = require('path');

const src = fs.readFileSync(
  path.resolve(
    __dirname,
    '../../../../../components/Social/shared/NunbaChat/NunbaChatProvider.jsx',
  ),
  'utf8',
);

const ANSWERED = (() => {
  const end = src.indexOf('return; // success');
  const start = src.lastIndexOf('const data = res.data || res || {};', end);
  if (start < 0 || end < 0) throw new Error('handleSend answer block not found');
  return src.slice(start, end);
})();

const TURN = 'msg_1795670743478_w2gp9o';
const RUNNING = 'msg_1795670700000_first1';

// The panel while an earlier turn (RUNNING) is still being answered, given
// the /chat answer `data` of the message sent as TURN.
function panel(data) {
  const state = {messages: [], loading: true, typing: true};
  const latestRequestIdRef = {current: RUNNING};
  const scope = {
    res: {data},
    msgId: TURN,
    currentAgent: {prompt_id: '353', name: 'Speech'},
    adoptedPromptIdRef: {current: null},
    rememberServerPromptId: () => null,
    latestRequestIdRef,
    setMessages: (v) => { state.messages = typeof v === 'function' ? v(state.messages) : v; },
    setIsLoading: (v) => { state.loading = v; },
    setIsTyping: (v) => { state.typing = v; },
  };
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  new Function(...names, ANSWERED)(...names.map((n) => scope[n]));
  return {
    said: state.messages.filter((m) => m.role === 'assistant').map((m) => m.text),
    loading: state.loading,
    typing: state.typing,
    latest: latestRequestIdRef.current,
  };
}

describe('the panel and a message kept for the running turn', () => {
  test('a kept reply shows no line, and this send stops waiting', () => {
    const p = panel({text: '', response: '', kept: true, success: true, request_id: TURN});
    expect(p.said).toEqual([]);
    expect(p.loading).toBe(false);
    expect(p.typing).toBe(false);
  });

  test("the running turn stays the one whose voice plays", () => {
    const p = panel({text: '', kept: true, request_id: TURN});
    expect(p.latest).toBe(RUNNING);
  });

  test('a reply with words is shown and takes the turn, as before', () => {
    const p = panel({text: 'Look at the red ball!', request_id: TURN});
    expect(p.said).toEqual(['Look at the red ball!']);
    expect(p.latest).toBe(TURN);
    expect(p.loading).toBe(false);
  });
});
