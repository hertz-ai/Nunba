/**
 * #194 (owner 9 Dec: "the typing follows each voice piece and pauses with it").
 *
 * A voiced reply is said clip by clip, one sentence each (HARTOS sends each clip with the words it
 * says, at most their first 200 characters).  The page lets the line type to the end of the words
 * the clip being said holds (upTo) and the line waits there for the next clip.  Today the
 * typewriter knows only its clock, so a story typed through while its first sentence was said.
 *
 * Red by reading on unchanged code: TypeWriterSubtitle takes no upTo (the line types to its end on
 * the clock), and typedThroughWords does not exist.
 */
import TypeWriterForSubtitle, {typedThroughWords} from '../../pages/chat/TypeWriterSubtitle';

import {act, render} from '@testing-library/react';
import React from 'react';

const TEXT = 'x'.repeat(100);

describe('the typewriter waits where the voice is (#194)', () => {
  beforeEach(() => {
    jest.useFakeTimers();
    jest.setSystemTime(new Date('2026-12-09T00:00:00Z'));
  });
  afterEach(() => {
    jest.useRealTimers();
  });

  test('a held line types to its hold, waits there, and goes on when the hold moves', () => {
    const done = jest.fn();
    const {container, rerender} = render(
      <TypeWriterForSubtitle text={TEXT} duration={2} isIdle={false} upTo={30} onComplete={done} />,
    );
    act(() => { jest.advanceTimersByTime(2500); });
    expect(container.textContent).toBe(TEXT.slice(0, 30));
    expect(done).not.toHaveBeenCalled();

    rerender(<TypeWriterForSubtitle text={TEXT} duration={2} isIdle={false} upTo={60} onComplete={done} />);
    act(() => { jest.advanceTimersByTime(2500); });
    expect(container.textContent).toBe(TEXT.slice(0, 60));

    // The last clip: the whole line.
    rerender(<TypeWriterForSubtitle text={TEXT} duration={2} isIdle={false} onComplete={done} />);
    act(() => { jest.advanceTimersByTime(2500); });
    expect(container.textContent).toBe(TEXT);
    expect(done).toHaveBeenCalledTimes(1);
  });

  test('it goes on at its own pace from where it waited, not all at once', () => {
    const {container, rerender} = render(
      <TypeWriterForSubtitle text={TEXT} duration={2} isIdle={false} upTo={20} />,
    );
    act(() => { jest.advanceTimersByTime(5000); });
    expect(container.textContent.length).toBe(20);
    rerender(<TypeWriterForSubtitle text={TEXT} duration={2} isIdle={false} upTo={100} />);
    act(() => { jest.advanceTimersByTime(400); });
    // 50 characters a second: about 20 more, never the 80 left.
    expect(container.textContent.length).toBeGreaterThanOrEqual(35);
    expect(container.textContent.length).toBeLessThanOrEqual(45);
  });

  test('a hold behind what is shown keeps what is shown', () => {
    const {container, rerender} = render(
      <TypeWriterForSubtitle text={TEXT} duration={2} isIdle={false} />,
    );
    act(() => { jest.advanceTimersByTime(800); });
    const shown = container.textContent.length;
    expect(shown).toBeGreaterThan(30);
    rerender(<TypeWriterForSubtitle text={TEXT} duration={2} isIdle={false} upTo={10} />);
    act(() => { jest.advanceTimersByTime(3000); });
    expect(container.textContent.length).toBe(shown);
    rerender(<TypeWriterForSubtitle text={TEXT} duration={2} isIdle={false} />);
    act(() => { jest.advanceTimersByTime(3000); });
    expect(container.textContent).toBe(TEXT);
  });

  test('with no hold it types as before', () => {
    const {container} = render(
      <TypeWriterForSubtitle text={TEXT} duration={2} isIdle={false} upTo={null} />,
    );
    act(() => { jest.advanceTimersByTime(2500); });
    expect(container.textContent).toBe(TEXT);
  });
});

describe('where one clip\'s words end in the reply (#194)', () => {
  const REPLY = 'Once upon a time, a fox lived by the river. Every night he counted the stars. '
    + 'The end.';

  test('each sentence ends where its words end, looked for after the last one', () => {
    const first = typedThroughWords(REPLY, 'Once upon a time, a fox lived by the river.', 0);
    expect(REPLY.slice(0, first)).toBe('Once upon a time, a fox lived by the river.');
    const second = typedThroughWords(REPLY, 'Every night he counted the stars.', first);
    expect(REPLY.slice(first, second)).toBe(' Every night he counted the stars.');
  });

  test('words that are not in the reply give no place', () => {
    expect(typedThroughWords(REPLY, 'A different message of the turn.', 0)).toBeNull();
    expect(typedThroughWords(REPLY, '', 0)).toBeNull();
    expect(typedThroughWords(REPLY, undefined, 0)).toBeNull();
  });

  test('a sentence said earlier in the reply is not found again behind the last place', () => {
    const twice = 'Go to sleep. The moon is up. Go to sleep.';
    const first = typedThroughWords(twice, 'Go to sleep.', 0);
    const moon = typedThroughWords(twice, 'The moon is up.', first);
    expect(typedThroughWords(twice, 'Go to sleep.', moon)).toBe(twice.length);
  });

  test('a clip that carries only the first 200 characters of a long sentence ends there', () => {
    const long = `${'a'.repeat(300)}. Next.`;
    expect(typedThroughWords(long, 'a'.repeat(200), 0)).toBe(200);
  });
});
