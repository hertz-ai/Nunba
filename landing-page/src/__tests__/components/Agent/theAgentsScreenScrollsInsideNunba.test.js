/* eslint-disable */
/**
 * The agents screen inside Nunba's own window.
 *
 * Owner, 2026-12-05, on localhost:5000/agents in the Nunba desktop window:
 * "This page appears with header without the nunba sidebar and also is not
 * scrollable within Nunba desktop ... why Agents are not vieweing".
 *
 * /agents rendered the website page there: the website Navbar, a min-h-screen
 * page and the website Footer, with no scroller of its own.  The desktop
 * window locks the page on /agents (NunbaTitleBar FIXED_VIEWPORT_ROUTES: html
 * overflow hidden, .min-h-screen clamped to the window), so the header and the
 * search filled the window and the cards sat below it with no way to reach
 * them.
 *
 * His decision: in the Nunba window the screen sits in Nunba's own layout (the
 * sidebar every /social page has), the grid scrolls in its own panel, and the
 * window itself never scrolls (desktop checklist a1).  The website's /agents in
 * a normal browser stays as it is.
 *
 * What runs here: the real gallery (Agents.js), the real Nunba layout
 * (SocialLayout.js) and, for the window lock, the real NunbaTitleBar.  The
 * layout's boundaries are stubbed the way SocialLayout.test.js stubs them.
 * jsdom does no layout, so "scrolls in its own panel" is read from the DOM:
 * the grid's nearest scrolling ancestor, inside the layout's <main>.
 */
import {renderWithProviders} from '../../testHelpers';

import {act, fireEvent, screen, within} from '@testing-library/react';
import React from 'react';

jest.mock('../../../assets/images/AgentPoster.png', () => 'agent-poster.png', {virtual: true});

// The website chrome, made visible so its presence or absence can be asserted.
jest.mock('../../../components/navbar', () => {
  const React = require('react');
  return {__esModule: true, default: () => <div data-testid="website-navbar" />};
});
jest.mock('../../../components/footer', () => {
  const React = require('react');
  return {__esModule: true, default: () => <div data-testid="website-footer" />};
});

// Any icon name answers (see Agents.test.js for why this is a Proxy).
jest.mock('lucide-react', () => {
  const React = require('react');
  return new Proxy({}, {
    get: (_t, name) => (name === '__esModule' ? true : (props) => React.createElement('svg', props)),
  });
});

jest.mock('react-toastify', () => ({
  __esModule: true,
  ToastContainer: () => null,
  toast: {error: jest.fn(), success: jest.fn()},
}));

// The one manual mock of socialApi: SocialLayout's leaderboard call resolves
// { data: [] }.  The gallery gets its agents as predefinedAgents, so it fetches
// nothing.
jest.mock('../../../services/socialApi');

jest.mock('../../../hooks/useAuthSession', () => ({
  __esModule: true,
  default: () => ({identity: {user_id: '10202'}}),
}));

const mockNavigate = jest.fn();
jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useNavigate: () => mockNavigate,
}));

// SocialLayout's boundaries, as SocialLayout.test.js stubs them.
jest.mock('../../../services/routePrefetcher', () => ({prefetchRoute: jest.fn()}));
jest.mock('../../../components/RoleGuard', () => ({
  ...jest.requireActual('../../../components/RoleGuard'),
  useRoleAccess: () => ({canWrite: true}),
}));
jest.mock('../../../contexts/ThemeContext', () => ({
  useNunbaTheme: () => ({isVisitorTheme: false, visitorUser: null, clearVisitorTheme: jest.fn()}),
}));
jest.mock('../../../components/Social/Autopilot/autopilotStore', () => ({logActivity: jest.fn()}));
jest.mock('../../../hooks/useAgentObserver', () => ({usePageObserver: jest.fn()}));
jest.mock('../../../components/Social/shared/NunbaChat', () => ({
  NunbaChatProvider: ({children}) => children,
  NunbaChatPill: () => null,
  NunbaChatPanel: () => null,
}));

import Agents from '../../../components/Agent/Agents';
import NunbaTitleBar from '../../../components/Shell/NunbaTitleBar';

const AGENTS = [
  {prompt_id: 1, name: 'Local Tutor', description: 'On-device math tutor', origin: 'local'},
  {prompt_id: 2, name: 'Cloud Coach', description: 'Cloud-hosted productivity coach', origin: 'hive'},
];

// The desktop window: pywebview puts window.pywebview.api on it.
function inTheNunbaWindow() {
  window.pywebview = {api: {}};
}

function renderAt(ui) {
  window.history.pushState({}, '', '/agents');
  return renderWithProviders(ui, {
    socialContextValue: {accessTier: 'flat', currentUser: null, resonance: {level: 0}},
  });
}

// Nunba's sidebar, the layout's navigation landmark.  The layout is loaded
// lazily, and jest transpiles it on its first load in a run (measured 1.15 s,
// past findBy's 1 s default), so the wait is longer than the default.
function findNunbaSidebar() {
  return screen.findByRole('navigation', {}, {timeout: 10000});
}

// The nearest ancestor that scrolls its content, or null.
function scrollerOf(el) {
  for (let n = el.parentElement; n; n = n.parentElement) {
    if (n.classList.contains('overflow-y-auto')) return n;
  }
  return null;
}

beforeEach(() => {
  jest.clearAllMocks();
});

afterEach(() => {
  delete window.pywebview;
  window.history.pushState({}, '', '/');
});

describe('the agents screen in the Nunba window', () => {
  it("sits in Nunba's layout: the Nunba sidebar is there, the website header and footer are not", async () => {
    inTheNunbaWindow();
    renderAt(<Agents predefinedAgents={AGENTS} />);

    const sidebar = await findNunbaSidebar();
    expect(within(sidebar).getByText('Nunba')).toBeInTheDocument();
    expect(within(sidebar).getByRole('link', {name: 'Feed'})).toHaveAttribute('href', '/social');
    expect(await screen.findByText('Local Tutor')).toBeInTheDocument();
    expect(screen.getByText('Cloud Coach')).toBeInTheDocument();
    expect(screen.queryByTestId('website-navbar')).toBeNull();
    expect(screen.queryByTestId('website-footer')).toBeNull();
  });

  it('the grid scrolls in its own panel inside the layout, and the window does not scroll', async () => {
    inTheNunbaWindow();
    renderAt(
      <NunbaTitleBar>
        <Agents predefinedAgents={AGENTS} />
      </NunbaTitleBar>
    );

    await findNunbaSidebar();
    const grid = (await screen.findByText('Local Tutor')).closest('.agents-grid');
    const scroller = scrollerOf(grid);
    expect(scroller).not.toBeNull();
    expect(scroller).toContainElement(screen.getByText('Cloud Coach'));
    // The scroller is inside the layout's <main>, beside the sidebar.
    expect(scroller.closest('main')).not.toBeNull();
    // Nothing between the grid and <main> is a min-h-screen page: that is the
    // class the window clamps, which left the cards below the window's edge.
    for (let n = grid; n && n.tagName !== 'MAIN'; n = n.parentElement) {
      expect(n).not.toHaveClass('min-h-screen');
    }
    // The window keeps no page scroll on /agents.
    expect(document.documentElement).toHaveClass('nunba-fixed-viewport');
  });

  it("a card opens that agent's own page", async () => {
    inTheNunbaWindow();
    renderAt(<Agents predefinedAgents={AGENTS} />);

    await findNunbaSidebar();
    fireEvent.click((await screen.findByText('Cloud Coach')).closest('[role="button"]'));
    expect(mockNavigate).toHaveBeenCalledWith(
      '/agents/cloud-coach?id=2',
      expect.objectContaining({state: {agentData: AGENTS[1]}}),
    );
  });

  it("a window whose desktop bridge arrives after the first paint still gets Nunba's layout", async () => {
    // pywebview attaches window.pywebview.api after a cold load's first render
    // and then fires 'pywebviewready'.
    renderAt(<Agents predefinedAgents={AGENTS} />);
    expect(await screen.findByText('Local Tutor')).toBeInTheDocument();
    expect(screen.getByTestId('website-navbar')).toBeInTheDocument();

    act(() => {
      inTheNunbaWindow();
      window.dispatchEvent(new Event('pywebviewready'));
    });

    expect(await findNunbaSidebar()).toBeInTheDocument();
    expect(screen.queryByTestId('website-navbar')).toBeNull();
    expect(await screen.findByText('Local Tutor')).toBeInTheDocument();
  });

  it("the chat page's All Agents overlay stays an overlay", async () => {
    inTheNunbaWindow();
    const onAgentSelect = jest.fn();
    const onClose = jest.fn();
    renderAt(<Agents isOverlay predefinedAgents={AGENTS} onAgentSelect={onAgentSelect} onClose={onClose} />);

    fireEvent.click((await screen.findByText('Local Tutor')).closest('[role="button"]'));
    expect(onAgentSelect).toHaveBeenCalledWith(AGENTS[0]);
    expect(mockNavigate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name: 'Close'}));
    expect(onClose).toHaveBeenCalled();
    expect(screen.queryByRole('navigation')).toBeNull();
  });
});

describe('the website /agents in a normal browser', () => {
  it('keeps the website header, page and footer, and no Nunba sidebar', async () => {
    renderAt(<Agents predefinedAgents={AGENTS} />);

    expect(await screen.findByText('Local Tutor')).toBeInTheDocument();
    expect(screen.getByTestId('website-navbar')).toBeInTheDocument();
    expect(screen.getByTestId('website-footer')).toBeInTheDocument();
    expect(screen.getByRole('heading', {name: 'Explore Agents'})).toBeInTheDocument();
    expect(screen.queryByRole('navigation')).toBeNull();
    expect(scrollerOf(screen.getByText('Local Tutor'))).toBeNull();
  });
});
