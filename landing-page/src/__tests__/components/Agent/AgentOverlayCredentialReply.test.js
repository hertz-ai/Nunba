/* eslint-disable */
/**
 * AgentOverlay — a credential card answered without the value.
 *
 * The owner may not have the key an agent asks for, or may want to tell the
 * agent something instead ("use the shop account").  Before, the card had the
 * value field, Not now and "Don't allow this agent", a no that stands until
 * Privacy settings, and nothing they typed reached the agent.
 *
 * Now a credential card also offers "I don't have it" and a reply field.
 * Both go to HARTOS /api/social/consent/decline on the ask its note names
 * (request_id): {request_id, dont_have: true} or {request_id, reply}.  HARTOS
 * makes that no for this request only and says the words to the asking agent
 * as the owner's chat turn (consent_api decline_consent).  The phone's card sends the
 * same bodies (Hevolve_React_Native ConsentAnswer.dontHaveBody / replyBody).
 *
 * The card is the one ConsentPromptOverlay, so the floating window
 * (VoiceOrbPage) and the card in the chat show the same choices.
 */

import React from 'react';
import {render, screen, fireEvent, act, waitFor} from '@testing-library/react';

jest.mock('../../../services/realtimeService', () => ({
  __esModule: true,
  default: {
    on: jest.fn(() => () => {}),
    off: jest.fn(),
  },
}));
jest.mock('../../../config/apiBase', () => ({API_BASE_URL: ''}));
jest.mock('../../../constants/events', () => ({NUNBA_CAMERA_CONSENT: 'evt'}));
jest.mock('qrcode.react', () => ({QRCodeSVG: () => null}));
jest.mock('../../../services/socialApi', () => ({
  consentApi: {
    grant: jest.fn(() => Promise.resolve({})),
    decline: jest.fn(() => Promise.resolve({})),
    later: jest.fn(() => Promise.resolve({})),
  },
  notificationsApi: {markRead: jest.fn(() => Promise.resolve({}))},
  chatApi: {vaultStore: jest.fn(() => Promise.resolve({success: true}))},
}));

const {default: AgentOverlay} = require('../../../components/AgentOverlay/AgentOverlay');
const {consentApi, chatApi} = require('../../../services/socialApi');

// A credential ask as HARTOS's note carries it (consent_service._emit): the
// row id is both in msg_id and as request_id.
const CRED_ASK = {
  type: 'consent.request',
  msg_id: 'consent.request:row-20',
  request_id: 'row-20',
  consent_type: 'credential',
  scope: 'secret:SITE_PASSWORD',
  agent_id: '42',
  reason: 'Site password is needed for the login step.',
};

const CAMERA_ASK = {
  type: 'consent.request',
  msg_id: 'consent.request:row-30',
  request_id: 'row-30',
  consent_type: 'camera_capture',
  scope: '*',
  agent_id: '42',
  reason: 'Agent 42 asks to see your camera.',
};

function mountOverlay() {
  const handlers = {};
  const rt = require('../../../services/realtimeService').default;
  rt.on = jest.fn((topic, cb) => {
    handlers[topic] = cb;
    return () => {};
  });
  render(<AgentOverlay navigate={jest.fn()} />);
  return (payload, topic = 'agent.ui.update') => act(() => {
    handlers[topic](payload);
  });
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe('AgentOverlay credential card: answered without the value', () => {
  test('"I don\'t have it" declines that ask with dont_have and closes the card', async () => {
    const send = mountOverlay();
    send(CRED_ASK);
    fireEvent.click(await screen.findByRole('button', {name: "I don't have it"}));

    await waitFor(() => {
      expect(consentApi.decline).toHaveBeenCalledWith({request_id: 'row-20', dont_have: true});
    });
    expect(chatApi.vaultStore).not.toHaveBeenCalled();
    expect(consentApi.grant).not.toHaveBeenCalled();
    await waitFor(() => {
      expect(screen.queryByText(CRED_ASK.reason)).not.toBeInTheDocument();
    });
  });

  test('a typed reply goes to that ask, trimmed; Send reply waits for words', async () => {
    const send = mountOverlay();
    send(CRED_ASK);
    const sendReply = await screen.findByRole('button', {name: 'Send reply'});
    expect(sendReply).toBeDisabled();

    fireEvent.change(screen.getByTestId('liquid-consent-reply'),
      {target: {value: '  Use the shop account instead  '}});
    expect(sendReply).not.toBeDisabled();
    fireEvent.click(sendReply);

    await waitFor(() => {
      expect(consentApi.decline).toHaveBeenCalledWith(
        {request_id: 'row-20', reply: 'Use the shop account instead'});
    });
  });

  test('a reply that is not taken stays on the card with the reason', async () => {
    consentApi.decline.mockImplementationOnce(() => Promise.reject(new Error('network down')));
    const send = mountOverlay();
    send(CRED_ASK);
    fireEvent.change(await screen.findByTestId('liquid-consent-reply'),
      {target: {value: 'later today'}});
    fireEvent.click(screen.getByRole('button', {name: 'Send reply'}));

    expect(await screen.findByRole('alert')).toHaveTextContent('network down');
    expect(screen.getByTestId('liquid-consent-reply')).toHaveValue('later today');
    expect(screen.getByRole('button', {name: 'Send reply'})).not.toBeDisabled();
  });

  test('the reply field takes at most what HARTOS takes', async () => {
    const send = mountOverlay();
    send(CRED_ASK);
    expect(await screen.findByTestId('liquid-consent-reply'))
      .toHaveAttribute('maxlength', '1000');
  });

  test('a card for any other ask has neither', async () => {
    const send = mountOverlay();
    send(CAMERA_ASK);
    await screen.findByText(CAMERA_ASK.reason);
    expect(screen.queryByRole('button', {name: "I don't have it"})).toBeNull();
    expect(screen.queryByTestId('liquid-consent-reply')).toBeNull();
  });

  test('a credential note that names no ask offers neither (nothing to answer)', async () => {
    const send = mountOverlay();
    const {request_id, msg_id, ...unnamed} = CRED_ASK;
    send(unnamed);
    await screen.findByText(CRED_ASK.reason);
    expect(screen.queryByRole('button', {name: "I don't have it"})).toBeNull();
  });
});
