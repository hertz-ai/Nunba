/* eslint-disable */
/**
 * 18 Dec 2026: the desktop page fell to "Something went wrong ... Minified React error #137
 * (args: param)" at startup.  An agent reply carried leaked tool syntax
 * ("...💕</parameter>\n<parameter=expects_reply>\ntrue", gui_app.log 12:49:11 and 12:50:43), and the
 * reply typewriter redraws the part typed so far.  Typed as far as "...💕</parameter>\n<param", the
 * chat's Markdown renderer made a `param` element holding another `param`; React refuses content in
 * an element that can hold none, and the error took the whole page.
 *
 * Owner 18 Dec: "escape and make em not crash when cant render".  Tags in a reply show as text, and a
 * reply that still cannot be drawn shows its own words, never the page's error screen.
 *
 * Drawn in the browser's React (jsdom, react-dom client), as the page draws it.
 */
import React from 'react';
import {render} from '@testing-library/react';
import Markdown from 'markdown-to-jsx';
import {ASSISTANT_MD_OPTS} from '../../pages/chat/ChatMessageList';
import ErrorBoundary from '../../components/shared/ErrorBoundary';

// The real renderer, not a stand-in: its CJS bundle requires the package's own 'entities' subpath,
// which this Jest cannot follow (ChatMessageList.test.js mocks the library for that reason), so the
// subpath is pointed at the bundle's browser file.
jest.mock('markdown-to-jsx/entities',
  () => jest.requireActual('../../../node_modules/markdown-to-jsx/dist/entities.browser.cjs'), {virtual: true});
jest.mock('lottie-react', () => ({__esModule: true, default: () => null}));
jest.mock('../../assets/hourglass-lottie.json', () => ({}), {virtual: true});
jest.mock('../../hooks/useAgentObserver', () => ({reportErrorObservation: () => {}}));

const LEAKED = "You're so close! Take your time, my dear friend. We'll get there together! 💕</parameter>\n<parameter=expects_reply>\ntrue";

/** Every part of the reply the typewriter shows on its way to the whole line. */
const typedParts = () => Array.from({length: LEAKED.length}, (_, i) => LEAKED.slice(0, i + 1));

function draws(options, text) {
  const spy = jest.spyOn(console, 'error').mockImplementation(() => {});
  try {
    const {unmount} = render(<Markdown options={options}>{text}</Markdown>);
    unmount();
    return true;
  } catch (e) {
    return String(e.message);
  } finally {
    spy.mockRestore();
  }
}

test('the renderer as it was takes the page down on the typed part that ends mid-tag', () => {
  const before = {...ASSISTANT_MD_OPTS};
  delete before.disableParsingRawHTML;
  const failed = typedParts().map((t) => [t, draws(before, t)]).filter(([, r]) => r !== true);
  expect(failed.length).toBeGreaterThan(0);
  expect(failed[0][0].endsWith('</parameter>\n<param')).toBe(true);
  expect(failed[0][1]).toMatch(/137|void element/);
});

test('every typed part of the leaked reply draws, and its tags show as text', () => {
  for (const t of typedParts()) {
    expect(draws(ASSISTANT_MD_OPTS, t)).toBe(true);
  }
  const {container} = render(<Markdown options={ASSISTANT_MD_OPTS}>{LEAKED}</Markdown>);
  expect(container.textContent).toContain("We'll get there together!");
  expect(container.textContent).toContain('</parameter>');
  expect(container.querySelector('parameter, param')).toBeNull();
});

test('an ordinary reply draws as before (bold, a list, a link)', () => {
  const {container} = render(
    <Markdown options={ASSISTANT_MD_OPTS}>{'**Ball**\n\n- one\n- two\n\n[site](https://hevolve.ai)'}</Markdown>);
  expect(container.querySelector('strong').textContent).toBe('Ball');
  expect(container.querySelectorAll('li').length).toBe(2);
  expect(container.querySelector('a').getAttribute('target')).toBe('_blank');
});

test('a message that cannot be drawn shows its words; the messages around it stay', () => {
  const Broken = () => { throw new Error('cannot draw'); };
  const spy = jest.spyOn(console, 'error').mockImplementation(() => {});
  const {container} = render(
    <div>
      <p>before</p>
      <ErrorBoundary variant="silent" fallback={<span>the reply's own words</span>}><Broken /></ErrorBoundary>
      <p>after</p>
    </div>);
  spy.mockRestore();
  expect(container.textContent).toBe("beforethe reply's own wordsafter");
});
