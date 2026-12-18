/* eslint-disable */
/**
 * Owner 18 Dec: "escape and make em not crash when cant render".  The morning's fix (644da011) guarded a
 * reply's text and the thinking preview; the audit of closed rows (18 Dec) found the card rows (plan, ask,
 * setup, agent card) still unguarded: one card that cannot draw takes the whole page to "Something went
 * wrong".  A plan step whose description arrives as an object (the model's JSON, not a string) is such a
 * card: React refuses an object as a child (#31).  Every row now sits in the shared ErrorBoundary: the
 * card shows its message's own words and the rows around it stay.
 */
import React from 'react';
import {render, screen} from '@testing-library/react';

jest.mock('lottie-react', () => ({__esModule: true, default: () => null}));
jest.mock('../../assets/hourglass-lottie.json', () => ({}), {virtual: true});
jest.mock('../../pages/chat/TypeWriterSubtitle', () => ({__esModule: true, default: () => null}));
jest.mock('../../pages/chat/ThinkingProcessContainer', () => ({__esModule: true, default: () => null}));
jest.mock('../../pages/chat/WorkflowFlowchart', () => ({__esModule: true, default: () => null}));
jest.mock('../../pages/chat/SetupProgressCard', () => ({__esModule: true, default: () => null}));
jest.mock('lucide-react', () => ({FileText: () => null}));
jest.mock('markdown-to-jsx', () => ({__esModule: true, default: ({children}) => <div>{children}</div>}));

// AgentOverlay's own imports, mocked as its tests mock them
// (AgentOverlayNotificationActions.test.js): no realtime transport, no API
// clients built at import.
jest.mock('../../services/realtimeService', () => ({
  __esModule: true,
  default: {on: jest.fn(() => () => {}), off: jest.fn()},
}));
jest.mock('../../config/apiBase', () => ({API_BASE_URL: ''}));
jest.mock('qrcode.react', () => ({QRCodeSVG: () => null}));
jest.mock('../../services/socialApi', () => ({
  agentFormApi: {submit: jest.fn()},
  chatApi: {vaultStore: jest.fn()},
  consentApi: {grant: jest.fn(), decline: jest.fn()},
  notificationsApi: {markRead: jest.fn(() => Promise.resolve({}))},
}));

import ChatMessageList from '../../pages/chat/ChatMessageList';

const props = {
  setMessages: jest.fn(),
  isRequestInFlight: false,
  currentThinkingId: null,
  animatingMessageIndex: -1,
  duration: 0,
  isTextMode: true,
  videoUrl: '',
  idleVideoUrl: 'idle.mp4',
  progress: 0,
  messagesEndRef: {current: null},
  onPdfClick: jest.fn(),
  onImageClick: jest.fn(),
  onImgError: jest.fn(),
  onRetryMessage: jest.fn(),
  onDeleteMessage: jest.fn(),
  setCodeContent: jest.fn(),
};

const BROKEN_PLAN = {
  type: 'plan_card',
  content: 'Here is my proposed plan:',
  plan: {steps: [{step_num: 1, description: {text: 'Find the ball'}}]},
};

describe('a card that cannot draw', () => {
  it('shows its own words, and the rows around it and the page stay', () => {
    const spy = jest.spyOn(console, 'error').mockImplementation(() => {});
    let container;
    try {
      ({container} = render(<ChatMessageList {...props} messages={[
        {type: 'user', content: 'before the card', timestamp: new Date()},
        BROKEN_PLAN,
        {type: 'user', content: 'after the card', timestamp: new Date()},
      ]} />));
    } finally {
      spy.mockRestore();
    }
    expect(container.textContent).toContain('before the card');
    expect(container.textContent).toContain('Here is my proposed plan:');
    expect(container.textContent).toContain('after the card');
  });

  // rv_d1df F1: a caught error belongs to the message, not to its place in the list.  Rows are keyed by their
  // place (plan-card-<index>), so when the broken card above is deleted (or older rows load above it) a healthy
  // card moves into that place; it must draw as itself, not as the broken card's plain words.
  it('a healthy card that moves into the place of a broken one draws as itself', () => {
    const HEALTHY = {...BROKEN_PLAN, content: 'Here is the second plan:',
      plan: {steps: [{step_num: 1, description: 'Walk to the park'}]}};
    const spy = jest.spyOn(console, 'error').mockImplementation(() => {});
    try {
      const {rerender} = render(<ChatMessageList {...props} messages={[BROKEN_PLAN, HEALTHY]} />);
      expect(screen.getByText('Walk to the park')).toBeInTheDocument();
      rerender(<ChatMessageList {...props} messages={[HEALTHY]} />);
    } finally {
      spy.mockRestore();
    }
    expect(screen.getByText('Walk to the park')).toBeInTheDocument();
  });

  it('a card that draws is drawn as before', () => {
    render(<ChatMessageList {...props} messages={[{...BROKEN_PLAN,
      plan: {steps: [{step_num: 1, description: 'Find the ball'}]}}]} />);
    expect(screen.getByText('Find the ball')).toBeInTheDocument();
  });
});
