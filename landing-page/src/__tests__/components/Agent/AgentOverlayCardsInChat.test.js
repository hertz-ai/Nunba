/* eslint-disable */
/**
 * Cards live in the chat: the main window draws no card over the chat.
 *
 * Owner 2026-12-01 ~13:00 IST: "all the questions shd be part of the agent
 * chat like auto setuo wizards cards and not floating on top of app in
 * desktop or android ... Within the conversation flow is current selected
 * agent is the one asking question) else normal floating window notification
 * mechanism ... basically the consent cards and all gets embedded into the
 * chat as well and are shown as notifications".  Earlier the same day: "all
 * questions shd be part of conversation itself".
 *
 * With cardsInChat (Demopage's AgentOverlay), a card the person answers or
 * acts on is a message in the chat in front when it is that agent's, or
 * names no agent; another agent's card is a notification whose Open goes to
 * that agent's chat, and the card is in that chat once it is in front.
 * Plain notifications stay notifications.  Without cardsInChat (the McGroce
 * embed) nothing changes.
 */
import React from 'react';
import {render, screen, fireEvent, act} from '@testing-library/react';

jest.mock('lottie-react', () => ({__esModule: true, default: () => null}));
jest.mock('../../../assets/hourglass-lottie.json', () => ({}), {virtual: true});
jest.mock('../../../pages/chat/TypeWriterSubtitle', () => ({__esModule: true, default: () => null}));
jest.mock('../../../pages/chat/ThinkingProcessContainer', () => ({__esModule: true, default: () => null}));
jest.mock('../../../pages/chat/WorkflowFlowchart', () => ({__esModule: true, default: () => null}));
jest.mock('../../../pages/chat/SetupProgressCard', () => ({__esModule: true, default: () => null}));
jest.mock('lucide-react', () => ({FileText: () => null}));
jest.mock('markdown-to-jsx', () => ({__esModule: true, default: ({children}) => <div>{children}</div>}));
jest.mock('../../../services/realtimeService', () => ({
  __esModule: true,
  default: {on: jest.fn(() => () => {}), off: jest.fn()},
}));
jest.mock('../../../config/apiBase', () => ({API_BASE_URL: ''}));
jest.mock('../../../constants/events', () => ({NUNBA_CAMERA_CONSENT: 'evt'}));
jest.mock('qrcode.react', () => ({QRCodeSVG: () => null}));
jest.mock('../../../services/socialApi', () => ({
  consentApi: {grant: jest.fn(() => Promise.resolve({})), decline: jest.fn(() => Promise.resolve({}))},
  notificationsApi: {markRead: jest.fn(() => Promise.resolve({}))},
  chatApi: {vaultStore: jest.fn()},
  agentFormApi: {submit: jest.fn(() => Promise.resolve({}))},
}));

const overlayModule = require('../../../components/AgentOverlay/AgentOverlay');
const {default: AgentOverlay} = overlayModule;
const ChatMessageList = require('../../../pages/chat/ChatMessageList').default;
const {agentPath} = require('../../../utils/agentSlug');

const CHAT = {promptId: '342', userId: '10202'};
const EINSTEIN = {promptId: '999', userId: '10202'};
let n = 0;
const ask = (extra = {}) => {
  n += 1;
  const id = `ask${n}`;
  return {type: 'approval', msg_id: id, ask_id: id, agent_id: '342', prompt_id: '342',
          user_id: '10202', action: 'name_it', title: `Call it Reely ${n}?`,
          description: 'The agent asks for a name.', ...extra};
};
const consent = (extra = {}) => {
  n += 1;
  return {type: 'consent.request', msg_id: `c${n}`, consent_type: 'data_access',
          scope: '*', user_id: '10202', reason: `Read your files, please ${n}.`, ...extra};
};

let handlers;
const navigate = jest.fn();

// Demopage's part, as written there: onChatAsk (handleChatAsk) and
// onInlineChatCard (appends {type: 'agent_ui', component}), the chat drawn by
// ChatMessageList, and the overlay with the chat in front.
function Page({chat, cardsInChat, initial}) {
  const [messages, setMessages] = React.useState(initial || []);
  const [askStates, setAskStates] = React.useState({});
  const onChatAsk = React.useCallback((event) => {
    const {askId, state, card} = event;
    setAskStates((prev) => ({...prev, [askId]: {state, card: state === 'open' ? card : undefined}}));
    setMessages((prev) => overlayModule.chatMessagesAfterAsk(prev, event));
  }, []);
  const onInlineChatCard = React.useCallback((card) => {
    setMessages((prev) => overlayModule.chatMessagesAfterCard(prev, card));
  }, []);
  return (
    <>
      <div data-testid="chat">
        <ChatMessageList
          messages={messages} setMessages={setMessages} isRequestInFlight={false}
          currentThinkingId={null} animatingMessageIndex={-1} duration={0} isTextMode
          videoUrl="" idleVideoUrl="idle.mp4" progress={0} messagesEndRef={{current: null}}
          onPdfClick={jest.fn()} onImageClick={jest.fn()} onImgError={jest.fn()}
          onRetryMessage={jest.fn()} onDeleteMessage={jest.fn()} setCodeContent={jest.fn()}
          askStates={askStates} />
      </div>
      <div data-testid="overlay">
        <AgentOverlay navigate={navigate} chatAsks={chat} onChatAsk={onChatAsk}
                      onInlineChatCard={onInlineChatCard} cardsInChat={cardsInChat} />
      </div>
    </>
  );
}

function mount(chat = CHAT, cardsInChat = true, initial = undefined) {
  handlers = {};
  const rt = require('../../../services/realtimeService').default;
  // Every listener of a topic (the overlay and each card in the chat listen to the same
  // consent answers).
  rt.on = jest.fn((topic, cb) => {
    handlers[topic] = (handlers[topic] || []).concat(cb);
    return () => { handlers[topic] = (handlers[topic] || []).filter((f) => f !== cb); };
  });
  const view = render(<Page chat={chat} cardsInChat={cardsInChat} initial={initial} />);
  const fire = (topic, payload) => act(() => { (handlers[topic] || []).forEach((cb) => cb(payload)); });
  const send = (payload) => fire('agent.ui.update', payload);
  return {send, fire, switchTo: (c) => view.rerender(<Page chat={c} cardsInChat={cardsInChat} />)};
}

const inChat = (text) => screen.getByTestId('chat').textContent.includes(text);
const inOverlay = (text) => screen.getByTestId('overlay').textContent.includes(text);

beforeEach(() => {
  navigate.mockClear();
  global.fetch = jest.fn(() => Promise.resolve({ok: true, status: 200, json: () => Promise.resolve({})}));
});
afterEach(() => { delete global.fetch; });

describe('the selected agent\'s cards are messages in its chat', () => {
  test('a consent card that names no agent is in the chat in front, not over it', () => {
    const {send} = mount();
    const c = consent();
    send(c);
    expect(inChat(c.reason)).toBe(true);
    expect(inOverlay(c.reason)).toBe(false);
  });

  test('a consent card of the agent in front is in its chat', () => {
    const {send} = mount();
    const c = consent({agent_id: '342'});
    send(c);
    expect(inChat(c.reason)).toBe(true);
    expect(inOverlay(c.reason)).toBe(false);
  });

  test('the same card sent again is one message', () => {
    const {send} = mount();
    const c = consent();
    send(c);
    send({...c});
    expect(screen.getByTestId('chat').textContent.split(c.reason).length - 1).toBe(1);
  });

  test('the agent in front\'s own question is still its chat\'s message', () => {
    const {send} = mount();
    const q = ask();
    send(q);
    expect(screen.getByTestId('chat-ask').getAttribute('data-ask-state')).toBe('open');
    expect(inOverlay(q.title)).toBe(false);
  });
});

describe('another agent\'s card is a notification that opens its chat', () => {
  test('its question is not answerable over the chat: a notification names the agent, with Open', () => {
    const {send} = mount();
    const q = ask({prompt_id: '999', agent_id: '999', agent_name: 'Einstein'});
    send(q);
    expect(inOverlay('Einstein asks you something')).toBe(true);
    expect(screen.getByTestId('overlay').querySelectorAll('button')).not.toHaveLength(0);
    expect(screen.queryByText('Approve')).toBeNull();
    expect(inChat(q.title)).toBe(false);
  });

  test('Open goes to that agent\'s chat', () => {
    const {send} = mount();
    send(ask({prompt_id: '999', agent_id: '999', agent_name: 'Einstein'}));
    fireEvent.click(screen.getByText('Open'));
    expect(navigate).toHaveBeenCalledWith(agentPath({name: 'Einstein', prompt_id: '999'}));
  });

  test('once that chat is in front the question is its message and the notification is gone', () => {
    const {send, switchTo} = mount();
    const q = ask({prompt_id: '999', agent_id: '999', agent_name: 'Einstein'});
    send(q);
    switchTo(EINSTEIN);
    expect(screen.getByTestId('chat-ask').getAttribute('data-ask-state')).toBe('open');
    expect(inChat(q.title)).toBe(true);
    expect(inOverlay('Einstein asks you something')).toBe(false);
  });

  test('another agent\'s consent card waits for its chat the same way', () => {
    const {send, switchTo} = mount();
    const c = consent({agent_id: '999', prompt_id: '999', agent_name: 'Einstein'});
    send(c);
    expect(inOverlay('Einstein')).toBe(true);
    expect(inChat(c.reason)).toBe(false);
    switchTo(EINSTEIN);
    expect(inChat(c.reason)).toBe(true);
    expect(inOverlay(c.reason)).toBe(false);
  });

  test('its notice says what is asked even when the note carries the push words', () => {
    // HARTOS copies the push's title and body onto the note (AGT-73, owner OW1113) for the
    // phone's in-app card; owner 2026-12-03: the desktop notice keeps the ask's reason.
    const {send} = mount();
    const c = consent({agent_id: '999', prompt_id: '999', agent_name: 'Einstein',
                       title: 'Agent Einstein needs your OK', body: 'Agent Einstein asks for data.'});
    send(c);
    expect(inOverlay('Einstein needs your answer')).toBe(true);
    expect(inOverlay(c.reason)).toBe(true);
    expect(inOverlay('needs your OK')).toBe(false);
  });
});

describe('a card in the chat closes when it is answered anywhere', () => {
  // hevolve-66e6's #20-E design (cards_answered_by_words.md): words in the chat, or another
  // device, can answer a card; the page learns it from the existing answer events only.
  test('a consent card in the chat says it was answered once the consent is granted', () => {
    const {send, fire} = mount();
    const c = consent();
    send(c);
    expect(inChat(c.reason)).toBe(true);
    fire('consent.granted', {consent_type: 'data_access', scope: '*'});
    expect(screen.getByTestId('chat-card-done')).toBeInTheDocument();
    expect(inChat(c.reason)).toBe(false);
  });

  test('an answer for another consent leaves the card open', () => {
    const {send, fire} = mount();
    const c = consent();
    send(c);
    fire('consent.granted', {consent_type: 'camera', scope: '*'});
    expect(inChat(c.reason)).toBe(true);
    expect(screen.queryByTestId('chat-card-done')).toBeNull();
  });

  test('another agent\'s consent card answered meanwhile does not come into its chat', () => {
    const {send, fire, switchTo} = mount();
    const c = consent({agent_id: '999', prompt_id: '999', agent_name: 'Einstein'});
    send(c);
    fire('consent.granted', {consent_type: 'data_access', scope: '*', agent_id: '999'});
    expect(inOverlay('Einstein')).toBe(false);
    switchTo(EINSTEIN);
    expect(inChat(c.reason)).toBe(false);
  });
});

// rv_36c0's review of 17a3d4e2 (verdict_17a3d4e2.md, F1-F4).
describe('a card closed without an answer is put off, not answered (F1)', () => {
  const chatButton = (text) => Array.from(screen.getByTestId('chat').querySelectorAll('button'))
    .find((b) => b.textContent.includes(text));

  test('"Not now" puts the consent card off: no "Answered here.", nothing granted or declined', () => {
    const api = require('../../../services/socialApi').consentApi;
    const before = [api.grant.mock.calls.length, api.decline.mock.calls.length];
    const {send} = mount();
    send(consent());
    fireEvent.click(chatButton('Not now'));
    expect(screen.queryByTestId('chat-card-done')).toBeNull();
    expect(screen.getByTestId('chat-card-put-off')).toBeInTheDocument();
    expect([api.grant.mock.calls.length, api.decline.mock.calls.length]).toEqual(before);
  });

  test('the agent asking again (same msg_id) reopens the card in its row, answerable', () => {
    const {send} = mount();
    const c = consent();
    send(c);
    fireEvent.click(chatButton('Not now'));
    send({...c});
    expect(screen.queryByTestId('chat-card-put-off')).toBeNull();
    expect(screen.getByTestId('chat').querySelectorAll('[data-testid="liquid-consent-grant"]')).toHaveLength(1);
    expect(screen.getByTestId('chat').textContent.split(c.reason).length - 1).toBe(1);
  });

  test('granting is answering: the card says "Answered here."', async () => {
    const {send} = mount();
    send(consent());
    await act(async () => { fireEvent.click(screen.getByTestId('liquid-consent-grant')); });
    expect(screen.getByTestId('chat-card-done')).toBeInTheDocument();
  });

  test('a post preview\'s Cancel puts it off; it never says it was answered', () => {
    const {send} = mount();
    send({type: 'post_preview', msg_id: 'pp1', platform: 'x', content: 'Hello world'});
    fireEvent.click(chatButton('Cancel'));
    expect(screen.queryByTestId('chat-card-done')).toBeNull();
    expect(screen.getByTestId('chat-card-put-off')).toBeInTheDocument();
  });
});

describe('a card keeps its state with the saved chat (F2)', () => {
  const row = (component, extra = {}) => ({type: 'agent_ui', component, timestamp: new Date(), sender: 'agent', ...extra});

  test('a card answered before the reload still says so, with no buttons', () => {
    const c = consent();
    mount(CHAT, true, [row(c, {cardState: 'done'})]);
    expect(screen.getByTestId('chat-card-done')).toBeInTheDocument();
    expect(screen.queryByTestId('liquid-consent-grant')).toBeNull();
  });

  test('a restored open card and the same ask sent again are one card', () => {
    const c = consent();
    const {send} = mount(CHAT, true, [row(c)]);
    send({...c});
    expect(screen.getByTestId('chat').querySelectorAll('[data-testid="liquid-consent-grant"]')).toHaveLength(1);
  });

  test('chatMessagesAfterCard: a new card is a new row, the same card takes its row again, open', () => {
    const {chatMessagesAfterCard} = overlayModule;
    const a = {type: 'consent.request', msg_id: 'm1'};
    const b = {type: 'consent.request', msg_id: 'm2'};
    let rows = chatMessagesAfterCard([], a);
    rows = chatMessagesAfterCard(rows, b);
    rows = [{...rows[0], cardState: 'put_off'}, rows[1]];
    rows = chatMessagesAfterCard(rows, {...a, reason: 'again'});
    expect(rows).toHaveLength(2);
    expect(rows[0].component.reason).toBe('again');
    expect(rows[0].cardState).toBeUndefined();
    const noId = chatMessagesAfterCard(rows, {type: 'cart'});
    expect(noId).toHaveLength(3);
  });
});

describe("another agent's ask does not vanish (F3)", () => {
  afterEach(() => { jest.useRealTimers(); });

  test('its notice stays past the notices\' 15 s until it is answered or opened', () => {
    jest.useFakeTimers();
    const {send, switchTo} = mount();
    send(ask({prompt_id: '999', agent_id: '999', agent_name: 'Einstein'}));
    act(() => { jest.advanceTimersByTime(6 * 60 * 1000); });
    expect(inOverlay('Einstein asks you something')).toBe(true);
    switchTo(EINSTEIN);
    expect(inOverlay('Einstein asks you something')).toBe(false);
  });
});

describe('a credential ask keeps its own card (F4)', () => {
  test("a vault credential consent is not put into the chat", () => {
    const {send} = mount();
    const c = consent({consent_type: 'credential', scope: 'secret:OPENAI_API_KEY'});
    send(c);
    expect(inChat(c.reason)).toBe(false);
    expect(inOverlay(c.reason)).toBe(true);
  });

  test('askHasSecret reads the vault\'s own test for a credential ask with no fields', () => {
    expect(overlayModule.askHasSecret({type: 'consent.request', consent_type: 'credential', scope: 'secret:X'})).toBe(true);
    expect(overlayModule.askHasSecret({type: 'consent.request', consent_type: 'data_access', scope: '*'})).toBe(false);
  });
});

describe('what is not a card the person answers stays as it was', () => {
  test('a plain notification is still a notification', () => {
    const {send} = mount();
    send({type: 'notification', msg_id: 'note1', title: 'Backup finished', message: 'All good.'});
    expect(inOverlay('Backup finished')).toBe(true);
    expect(inChat('Backup finished')).toBe(false);
  });

  test('without cardsInChat (the embed) another agent\'s question keeps its answerable card', () => {
    const {send} = mount(CHAT, false);
    const q = ask({prompt_id: '999', agent_id: '999', agent_name: 'Einstein'});
    send(q);
    expect(inOverlay(q.title)).toBe(true);
    expect(screen.getAllByText('Approve')).toHaveLength(1);
  });
});

/**
 * Owner 2026-12-05 ~22:15 IST (#150): "the nunba card which says your agent
 * asks you something open as a button looks redudant and worser than what we
 * used to see later dismiss".  HARTOS titles an agent's question "Agent X asks
 * you" (person_ask) and puts the question in its description; the waiting
 * notice showed the title as its text, so it read "Einstein asks you
 * something / Agent Einstein asks you" with no question, and only Open.  The
 * notice now says the question, and has the card's Later and its X.
 */
describe("another agent's waiting notice says what is asked, with Later and its X (#150)", () => {
  afterEach(() => { jest.useRealTimers(); });
  const QUESTION = 'Which book shall we read tonight?';
  const einsteinAsks = () => ask({prompt_id: '999', agent_id: '999', agent_name: 'Einstein',
                                  title: 'Agent Einstein asks you', description: QUESTION});
  const notice = () => inOverlay('Einstein asks you something');

  test('the notice shows the question, not the card title a second time', () => {
    const {send} = mount();
    send(einsteinAsks());
    expect(notice()).toBe(true);
    expect(inOverlay(QUESTION)).toBe(true);
    expect(screen.getByTestId('overlay').textContent.split('asks you').length - 1).toBe(1);
  });

  test('Later puts the notice off; it comes back after ASK_LATER_MS, the ask still open', () => {
    jest.useFakeTimers();
    const {send} = mount();
    send(einsteinAsks());
    fireEvent.click(screen.getByText('Later'));
    expect(notice()).toBe(false);
    expect(global.fetch).not.toHaveBeenCalled();
    act(() => { jest.advanceTimersByTime(overlayModule.ASK_LATER_MS + 1000); });
    expect(notice()).toBe(true);
    expect(inOverlay(QUESTION)).toBe(true);
  });

  test('put off, then its chat opened: the question is in that chat and no notice comes back', () => {
    jest.useFakeTimers();
    const {send, switchTo} = mount();
    send(einsteinAsks());
    fireEvent.click(screen.getByText('Later'));
    switchTo(EINSTEIN);
    expect(screen.getByTestId('chat-ask').getAttribute('data-ask-state')).toBe('open');
    act(() => { jest.advanceTimersByTime(overlayModule.ASK_LATER_MS + 1000); });
    expect(notice()).toBe(false);
    expect(screen.getAllByTestId('chat-ask')).toHaveLength(1);
  });

  test('put off, opened in its chat, left and opened again: answerable, not "Put off" (rv_150 F1)', () => {
    jest.useFakeTimers();
    const {send, switchTo} = mount();
    send(einsteinAsks());
    fireEvent.click(screen.getByText('Later'));
    switchTo(EINSTEIN);
    switchTo(CHAT);
    switchTo(EINSTEIN);
    expect(screen.getByTestId('chat-ask').getAttribute('data-ask-state')).toBe('open');
    expect(inChat('Put off for now')).toBe(false);
  });

  test('a consent notice offers no Later: it has no ask to put off (rv_150 F2)', () => {
    const {send} = mount();
    send(consent({agent_id: '999', prompt_id: '999', agent_name: 'Einstein'}));
    expect(screen.getByText('Open')).toBeTruthy();
    expect(screen.queryByText('Later')).toBeNull();
  });

  test("its X dismisses the ask everywhere, as the card's X does", () => {
    const {send} = mount();
    const q = einsteinAsks();
    send(q);
    fireEvent.click(screen.getByLabelText('Dismiss'));
    expect(notice()).toBe(false);
    const bodies = global.fetch.mock.calls.map(([, init]) => String((init && init.body) || ''));
    expect(bodies.some((b) => b.includes(q.ask_id) && b.includes('"dismiss":true'))).toBe(true);
  });
});

/**
 * hartos-d8 conformance sweep 13 (19 Dec 2026, board 10:43:22Z), read by avatar-lowvram: Demopage passes
 * onInlineChatCard as an inline arrow (Demopage.js ~7565), so every page render hands the overlay a new
 * callback.  handleEvent follows it, the subscription effect runs again, and its cleanup cleared every
 * card's auto-dismiss timer and armed none again: a notice shown before any page render (a typed letter, a
 * clip change) stayed until closed by hand.  The timers are the cards' own; only the overlay leaving the
 * page clears them.  The page here passes the callback the way Demopage does, not through useCallback.
 */
describe("a notice's 15 s outlive a page render (onInlineChatCard inline, as Demopage passes it)", () => {
  afterEach(() => { jest.useRealTimers(); });

  function DemoLike() {
    const [, setMessages] = React.useState([]);
    return (
      <div data-testid="overlay">
        <AgentOverlay navigate={navigate} chatAsks={CHAT} cardsInChat
                      onInlineChatCard={(card) => {
                        setMessages((prev) => overlayModule.chatMessagesAfterCard(prev, card));
                      }} />
      </div>
    );
  }

  function mountDemoLike() {
    handlers = {};
    const rt = require('../../../services/realtimeService').default;
    rt.on = jest.fn((topic, cb) => {
      handlers[topic] = (handlers[topic] || []).concat(cb);
      return () => { handlers[topic] = (handlers[topic] || []).filter((f) => f !== cb); };
    });
    const view = render(<DemoLike />);
    const send = (payload) => act(() => {
      (handlers['agent.ui.update'] || []).forEach((cb) => cb(payload));
    });
    // The page draws again (its own state changed): the overlay gets a new inline callback.
    const pageRenders = () => view.rerender(<DemoLike />);
    return {send, pageRenders};
  }

  const NOTICE = {type: 'notification', title: 'Backup finished', message: 'All good.'};
  const NOTICE_MS = 15000; // AgentOverlay's AUTO_DISMISS_MS

  test('with no page render the notice goes after its 15 s', () => {
    jest.useFakeTimers();
    const {send} = mountDemoLike();
    send({...NOTICE, msg_id: 'notice-t1'});
    expect(inOverlay('Backup finished')).toBe(true);
    act(() => { jest.advanceTimersByTime(NOTICE_MS + 500); });
    expect(inOverlay('Backup finished')).toBe(false);
  });

  test('page renders while it shows do not keep it past its 15 s', () => {
    jest.useFakeTimers();
    const {send, pageRenders} = mountDemoLike();
    send({...NOTICE, msg_id: 'notice-t2'});
    pageRenders();
    act(() => { jest.advanceTimersByTime(5000); });
    pageRenders();
    act(() => { jest.advanceTimersByTime(NOTICE_MS - 5000 + 500); });
    expect(inOverlay('Backup finished')).toBe(false);
  });

  test('the subscription is still one listener after page renders', () => {
    const {pageRenders} = mountDemoLike();
    pageRenders();
    pageRenders();
    expect((handlers['agent.ui.update'] || []).length).toBe(1);
  });
});
