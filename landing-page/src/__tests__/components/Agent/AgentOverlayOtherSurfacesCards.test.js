/* eslint-disable */
/**
 * AgentOverlay: a card meant for another surface draws nothing here.
 *
 * HARTOS sends two agent.ui.update types that no code in this page handles:
 *   - app_installed (integrations/agent_engine/app_installer._push_desktop_icon:
 *     {type, id, title, icon, exec, group, platform}) pins an installed app's
 *     icon on the desktop shell (hartPinIcon);
 *   - home_compose (integrations/agent_engine/liquid_ui_service.compose_home)
 *     is the agentic home feed for HartHome; 'home' is the alias HARTOS's
 *     COMPONENT_TYPES also accepts for it.
 * The overlay's default branch drew each as its title (or its type) over
 * JSON.stringify(card).  handleEvent drops them beside agent_message (#175,
 * hartos-91's finding of 2026-12-07; Nunba tests/test_liquid_ui_substrate.py
 * test_every_emit_type_has_web_renderer reads that drop line).  A composed
 * home given to OverlayContent as a layout child draws nothing either.
 */

import React from 'react';
import {render, screen, act} from '@testing-library/react';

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
  },
  notificationsApi: {markRead: jest.fn(() => Promise.resolve({}))},
  chatApi: {vaultStore: jest.fn(() => Promise.resolve({success: true}))},
}));

const {default: AgentOverlay, OverlayContent} = require('../../../components/AgentOverlay/AgentOverlay');

function mountOverlay() {
  // One handler per topic: the overlay subscribes to agent.ui.update for cards.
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

// As app_installer._push_desktop_icon sends it.
const APP_INSTALLED = {
  type: 'app_installed',
  id: 'calculator',
  title: 'Calculator',
  icon: 'calculate',
  exec: 'calc.exe',
  group: 'Utilities',
  platform: 'windows',
};

// A composed home: a hero and rows, as compose_home hands them on.
const HOME_COMPOSE = {
  type: 'home_compose',
  agent_id: 'home_composer',
  hero: {title: 'Good morning'},
  rows: [{title: 'Your agents', items: []}],
};

describe('AgentOverlay: cards for other surfaces', () => {
  test("an installed app's icon card draws nothing here", () => {
    const send = mountOverlay();
    send(APP_INSTALLED);
    expect(screen.queryByText('Calculator')).not.toBeInTheDocument();
    expect(screen.queryByText(/calc\.exe/)).not.toBeInTheDocument();
  });

  test('a composed home draws nothing here', () => {
    const send = mountOverlay();
    send(HOME_COMPOSE);
    expect(screen.queryByText('home_compose')).not.toBeInTheDocument();
    expect(screen.queryByText(/Good morning/)).not.toBeInTheDocument();
  });

  test("a composed home under HARTOS's other name, home, draws nothing here", () => {
    const send = mountOverlay();
    send({...HOME_COMPOSE, type: 'home'});
    expect(screen.queryByText('home')).not.toBeInTheDocument();
    expect(screen.queryByText(/Good morning/)).not.toBeInTheDocument();
  });

  test.each(['home_compose', 'home'])('a composed home as a layout child (%s) draws nothing', (type) => {
    const {container} = render(<OverlayContent data={{...HOME_COMPOSE, type}} onDismiss={() => {}} />);
    expect(container.firstChild).toBeNull();
  });

  test('a card with no case of its own still draws as before', () => {
    // Only those types are dropped: the default branch stays for any other.
    const send = mountOverlay();
    send({type: 'some_new_card', title: 'Something new', message: 'It still shows'});
    expect(screen.getByText('Something new')).toBeInTheDocument();
    expect(screen.getByText('It still shows')).toBeInTheDocument();
  });
});
