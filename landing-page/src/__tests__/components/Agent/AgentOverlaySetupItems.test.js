/* eslint-disable */
/**
 * A setup ask lists what it downloads (#44 P1a).  Owner 2026-11-28: "do let user know what are all
 * needed to setup so that user is aware of what gets downloaded and setup, this shd be model
 * agnostic for any model that gets set up".
 *
 * HARTOS model_catalog.setup_plan builds the list; consent_service sends it on the ask as `items`
 * ({what, bytes|null, measured}).  The card shows each item with its size, or "size not known"
 * (a size nothing on record gives is never guessed), and a total of the known sizes.  It is a list
 * to read, never an input: Accept grants exactly as before.
 */
import React from 'react';
import {render, screen, fireEvent, act, waitFor, within} from '@testing-library/react';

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
  chatApi: {vaultStore: jest.fn(() => Promise.resolve({success: true}))},
}));

const {default: AgentOverlay, askItems} = require('../../../components/AgentOverlay/AgentOverlay');
const {consentApi} = require('../../../services/socialApi');

const GB = 1024 ** 3;
const ASK = {
  type: 'consent.request',
  msg_id: 'consent.request:row-setup',
  consent_type: 'capability_setup',
  scope: 'tts:f5_tts',
  reason: 'Speaking in a recorded voice needs a cloning engine. Set it up?',
  items: [
    {what: 'F5-TTS model files', bytes: 2.5 * GB, measured: false},
    {what: 'Program code from https://example.org/f5', bytes: null, measured: false},
  ],
};

function mountOverlay() {
  const handlers = {};
  const rt = require('../../../services/realtimeService').default;
  rt.on = jest.fn((topic, cb) => {
    handlers[topic] = cb;
    return () => {};
  });
  render(<AgentOverlay navigate={jest.fn()} />);
  return (payload) => act(() => { handlers['agent.ui.update'](payload); });
}

beforeEach(() => jest.clearAllMocks());

describe('askItems', () => {
  test('each item gets its size or "size not known"; the total adds the known ones', () => {
    const got = askItems(ASK.items);
    expect(got.list.map((i) => i.size)).toEqual(['2.5 GB (estimate)', 'size not known']);
    expect(got.total).toBe('about 2.5 GB plus items of unknown size'); // an estimate is in the sum
    expect(askItems([{what: 'a.gguf', bytes: 300 * 1024 ** 2, measured: true}]).total).toBe('300 MB');
  });

  test('no list, or nothing readable in it, shows no list at all', () => {
    expect(askItems(undefined)).toBeNull();
    expect(askItems([{what: '  '}, null])).toBeNull();
    expect(askItems([{what: 'x', bytes: null}]).total).toBeNull(); // no size known: no total
  });
});

describe('the setup card', () => {
  test('lists what gets downloaded beside the reason, and Accept grants as before', async () => {
    const send = mountOverlay();
    send(ASK);
    expect(await screen.findByText(ASK.reason)).toBeInTheDocument();
    const box = screen.getByTestId('liquid-consent-items');
    expect(within(box).getByText('F5-TTS model files')).toBeInTheDocument();
    expect(within(box).getByText('2.5 GB (estimate)')).toBeInTheDocument();
    expect(within(box).getByText('size not known')).toBeInTheDocument();
    expect(within(box).getByText(/Total: about 2\.5 GB plus items of unknown size/)).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument(); // a list, never a form
    const allow = screen.getAllByRole('button').find((b) => /allow/i.test(b.textContent) && !/don/i.test(b.textContent));
    fireEvent.click(allow);
    await waitFor(() => expect(consentApi.grant).toHaveBeenCalledWith(
      {consent_type: 'capability_setup', scope: 'tts:f5_tts'}));
  });

  test('an ask without a list looks as it did', async () => {
    const send = mountOverlay();
    const {items, ...plain} = ASK;
    send({...plain, msg_id: 'consent.request:row-plain'});
    expect(await screen.findByText(ASK.reason)).toBeInTheDocument();
    expect(screen.queryByTestId('liquid-consent-items')).not.toBeInTheDocument();
  });
});
