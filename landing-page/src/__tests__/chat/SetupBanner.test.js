/* eslint-disable */
/**
 * SetupBanner — one "still setting up" line above the chat while Nunba loads.
 *
 * WHY (owner, 2026-11-29): on a fresh start the chat answered from the warm-up
 * fallback (or not at all) while HARTOS loaded and voice engines installed, and
 * the only signals were per-job cards scattered through the chat.  People
 * could not tell they should wait.  The banner says so in one place, names
 * what is still under way, and goes away when it is done.
 *
 * Its two inputs are the ones already on the page: the chat's setup cards
 * (read through setupCardVerdict, the card's own reading, so the banner can
 * never disagree with a card) and /backend/health's chat_ready.
 */
import React from 'react';
import {act, render, screen} from '@testing-library/react';

import SetupBanner, {
  SETUP_IDLE_LIMIT_MS, setupBannerState,
} from '../../components/chat/SetupBanner';

const NOW = new Date('2026-11-29T10:00:00Z').getTime();
const ago = (ms) => new Date(NOW - ms);

const running = (over = {}) => ({
  type: 'setup_progress',
  jobType: 'tts_setup_neutts_air',
  steps: [{message: 'Step 1/2: Creating dedicated venv for NeuTTS Air'}],
  isComplete: false,
  handshake: {status: 'pending'},
  timestamp: ago(60_000),
  updatedAt: ago(30_000),
  ...over,
});

describe('setupBannerState', () => {
  it('shows while chat is not ready, even with no setup jobs', () => {
    const s = setupBannerState([], false, NOW);
    expect(s.show).toBe(true);
    expect(s.chatLoading).toBe(true);
    expect(s.jobs).toEqual([]);
  });

  it('hides when chat is ready and nothing is being set up', () => {
    expect(setupBannerState([{type: 'text', text: 'hi'}], true, NOW).show).toBe(false);
  });

  it('does not claim chat is loading when readiness is unknown', () => {
    // null/undefined: an older backend without chat_ready, or a hosted build.
    expect(setupBannerState([], null, NOW).show).toBe(false);
    expect(setupBannerState([], undefined, NOW).show).toBe(false);
  });

  it('names a setup job that is still running', () => {
    const s = setupBannerState([running()], true, NOW);
    expect(s.show).toBe(true);
    expect(s.jobs).toEqual(['neutts air']);
  });

  it('ignores a job that failed (the card says so, and the fallback serves)', () => {
    const failed = running({
      steps: [{message: 'neutts_air setup failed — using fallback engine'}],
      isComplete: true,
    });
    expect(setupBannerState([failed], true, NOW).show).toBe(false);
  });

  it('ignores a TTS job whose voice check passed', () => {
    const ready = running({isComplete: true, handshake: {status: 'ready'}});
    expect(setupBannerState([ready], true, NOW).show).toBe(false);
  });

  it('keeps a TTS install that finished but is still verifying its voice', () => {
    const verifying = running({isComplete: true, handshake: {status: 'pending'}});
    expect(setupBannerState([verifying], true, NOW).jobs).toEqual(['neutts air']);
  });

  it('counts a non-TTS job as done once it completes', () => {
    const boot = running({jobType: 'bootstrap', isComplete: true, steps: []});
    expect(setupBannerState([boot], true, NOW).show).toBe(false);
  });

  it('ignores an unfinished card with no news for longer than the idle limit', () => {
    // A card restored from an earlier session's history never finishes.
    const old = running({
      timestamp: ago(SETUP_IDLE_LIMIT_MS + 120_000),
      updatedAt: ago(SETUP_IDLE_LIMIT_MS + 60_000),
    });
    expect(setupBannerState([old], true, NOW).show).toBe(false);
    // A restored card carries only `timestamp`.
    const restored = running({updatedAt: undefined, timestamp: ago(SETUP_IDLE_LIMIT_MS + 1)});
    expect(setupBannerState([restored], true, NOW).show).toBe(false);
  });

  it('ignores a dismissed card', () => {
    expect(setupBannerState([running({dismissed: true})], true, NOW).show).toBe(false);
  });

  it('lists each running job once, by its card label', () => {
    const s = setupBannerState([
      running(),
      running({jobType: 'vlm_caption'}),
      running(),
    ], true, NOW);
    expect(s.jobs).toEqual(['neutts air', 'Vision model']);
  });
});

describe('<SetupBanner />', () => {
  const realFetch = global.fetch;
  afterEach(() => {
    global.fetch = realFetch;
    jest.useRealTimers();
  });

  const health = (chat_ready) => Promise.resolve({
    ok: true, json: () => Promise.resolve({status: 'operational', chat_ready}),
  });

  it('says chat is loading, then announces it is done and goes away', async () => {
    jest.useFakeTimers();
    const replies = [false, true];
    global.fetch = jest.fn(() => health(replies.length > 1 ? replies.shift() : replies[0]));

    render(<SetupBanner messages={[]} pollMs={1000} doneMs={2000} />);
    await act(async () => {});
    expect(screen.getByTestId('setup-banner')).toHaveTextContent(/still setting up/i);
    expect(screen.getByTestId('setup-banner')).toHaveTextContent(/chat/i);

    await act(async () => { jest.advanceTimersByTime(1000); });
    await act(async () => {});
    expect(screen.getByTestId('setup-banner')).toHaveTextContent(/ready/i);

    await act(async () => { jest.advanceTimersByTime(2000); });
    expect(screen.queryByTestId('setup-banner')).toBeNull();
  });

  it('stops polling once chat is ready', async () => {
    jest.useFakeTimers();
    global.fetch = jest.fn(() => health(true));
    render(<SetupBanner messages={[]} pollMs={1000} />);
    await act(async () => {});
    await act(async () => { jest.advanceTimersByTime(5000); });
    expect(global.fetch).toHaveBeenCalledTimes(1);
  });

  it('shows nothing when chat is ready and no setup is running', async () => {
    global.fetch = jest.fn(() => health(true));
    render(<SetupBanner messages={[]} />);
    await act(async () => {});
    expect(screen.queryByTestId('setup-banner')).toBeNull();
  });

  it('shows nothing when the health check fails (readiness unknown)', async () => {
    global.fetch = jest.fn(() => Promise.reject(new Error('offline')));
    render(<SetupBanner messages={[]} />);
    await act(async () => {});
    expect(screen.queryByTestId('setup-banner')).toBeNull();
  });

  it('names a running voice install', async () => {
    global.fetch = jest.fn(() => health(true));
    const card = {
      type: 'setup_progress', jobType: 'tts_setup_neutts_air',
      steps: [{message: 'Step 1/2'}], isComplete: false,
      handshake: {status: 'pending'}, timestamp: new Date(), updatedAt: new Date(),
    };
    render(<SetupBanner messages={[card]} />);
    await act(async () => {});
    expect(screen.getByTestId('setup-banner')).toHaveTextContent(/neutts air/i);
  });
});
