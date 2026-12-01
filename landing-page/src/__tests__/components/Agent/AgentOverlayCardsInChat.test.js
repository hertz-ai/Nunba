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
function Page({chat, cardsInChat}) {
  const [messages, setMessages] = React.useState([]);
  const [askStates, setAskStates] = React.useState({});
  const onChatAsk = React.useCallback((event) => {
    const {askId, state, card} = event;
    setAskStates((prev) => ({...prev, [askId]: {state, card: state === 'open' ? card : undefined}}));
    setMessages((prev) => overlayModule.chatMessagesAfterAsk(prev, event));
  }, []);
  const onInlineChatCard = React.useCallback((card) => {
    setMessages((prev) => [...prev, {type: 'agent_ui', component: card, timestamp: new Date(), sender: 'agent'}]);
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

function mount(chat = CHAT, cardsInChat = true) {
  handlers = {};
  const rt = require('../../../services/realtimeService').default;
  // Every listener of a topic (the overlay and each card in the chat listen to the same
  // consent answers).
  rt.on = jest.fn((topic, cb) => {
    handlers[topic] = (handlers[topic] || []).concat(cb);
    return () => { handlers[topic] = (handlers[topic] || []).filter((f) => f !== cb); };
  });
  const view = render(<Page chat={chat} cardsInChat={cardsInChat} />);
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
