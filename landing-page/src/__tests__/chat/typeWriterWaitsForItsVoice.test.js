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
import TypeWriterForSubtitle, {closeTypedMarks, typedThroughWords} from '../../pages/chat/TypeWriterSubtitle';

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

// #40 for the speech therapy demo, #194 on the #39 walk (Quick Lesson, turns g33jmb and wb171o).
// The reply shown is written with marks (Quick Lesson's own answers, nunba_db conversations); the
// words a clip carries are the words SPOKEN, the marks cut (HARTOS strip_for_speech, then
// normalize_for_tts, then the clip's text).  Red by reading on unchanged code: the clip's first 24
// characters are looked for as they are, so "Three easy points: Sunli" is not in
// "**Three easy points:**\n- Sunli", no place is given, and the line waited 28 s at the piece before.
describe('the words said are found in a reply written with marks (#194, #39 walk)', () => {
  const LESSON = "Here's your quick lesson!\n\n**Why is the sky blue?**\n\nThe sky appears blue "
    + 'because of Rayleigh scattering.\n\n**Three easy points:**\n- Sunlight contains all colors '
    + 'of the rainbow\n- Blue light scatters more easily\n\n**One fact to remember:**\nWithout air '
    + 'the sky would be black.';
  // As HARTOS speaks them: marks, dashes and line breaks gone.
  const SAID0 = "Here's your quick lesson! Why is the sky blue?";
  const SAID1 = 'The sky appears blue because of Rayleigh scattering.';
  const SAID2 = 'Three easy points: Sunlight contains all colors of the rainbow';

  test('each spoken piece ends where its words end in the written reply, marks and all', () => {
    const first = typedThroughWords(LESSON, SAID0, 0);
    expect(LESSON.slice(0, first)).toBe("Here's your quick lesson!\n\n**Why is the sky blue?");
    const second = typedThroughWords(LESSON, SAID1, first);
    expect(LESSON.slice(first, second))
      .toBe('**\n\nThe sky appears blue because of Rayleigh scattering.');
    const third = typedThroughWords(LESSON, SAID2, second);
    expect(LESSON.slice(second, third))
      .toBe('\n\n**Three easy points:**\n- Sunlight contains all colors of the rainbow');
  });

  test('a piece cut at 200 characters ends where the next piece starts, once that is known', () => {
    // turn g33jmb: piece 1 was 401 characters said over 26 s; its clip carried the first 200.
    const long = `**Part one:**\n${'word '.repeat(80)}end.\n\n- **Next part** begins here.`;
    const cut = `Part one: ${'word '.repeat(80)}`.slice(0, 200);
    const bare = typedThroughWords(long, cut, 0);
    expect(bare).toBeLessThan(long.indexOf('end.'));
    const withNext = typedThroughWords(long, cut, 0, 'Next part begins here.');
    expect(long.slice(0, withNext)).toBe(`**Part one:**\n${'word '.repeat(80)}end.`);
  });

  test('words that are not in the reply still give no place', () => {
    expect(typedThroughWords(LESSON, 'Bananas are yellow.', 0)).toBeNull();
    expect(typedThroughWords(LESSON, SAID0, typedThroughWords(LESSON, SAID2, 0))).toBeNull();
  });

  // rv_194b F3 (its probe): the next piece's words were looked for from this piece's second letter,
  // so a short next piece whose letters are inside this one was found there and the line stopped
  // mid-word for the whole piece.
  test("a short next piece is looked for after this piece's words, never inside them", () => {
    const t = "Let's look at leaves today, they are green. OK! Now the roots.";
    expect(t.slice(0, typedThroughWords(t, "Let's look at leaves today, they are green.", 0, 'OK!')))
      .toBe("Let's look at leaves today, they are green.");
    const y = 'Yes. Eyes need light. Yes!';
    expect(y.slice(0, typedThroughWords(y, 'Eyes need light.', 4, 'Yes!')))
      .toBe('Yes. Eyes need light.');
  });
});

// #194 on the #39 walk (turn wb171o): the line showed raw ** while it typed, formatted only at its
// end.  The typewriter draws what it has typed the way its list draws a finished reply (format).
// Red by reading on unchanged code: TypeWriterSubtitle draws its text plain and has no format.
describe('a line is drawn formatted while it types (#194, #39 walk)', () => {
  beforeEach(() => {
    jest.useFakeTimers();
    jest.setSystemTime(new Date('2026-12-10T00:00:00Z'));
  });
  afterEach(() => { jest.useRealTimers(); });
  const format = (t) => <b data-testid="formatted">{t}</b>;

  test('what it has typed so far goes through format', () => {
    const {getByTestId} = render(
      <TypeWriterForSubtitle text="**Why** the sky is blue" duration={2} isIdle={false} upTo={7}
        format={format} />,
    );
    act(() => { jest.advanceTimersByTime(2500); });
    expect(getByTestId('formatted').textContent).toBe('**Why**');
  });

  test('a line shown whole goes through format too', () => {
    const {getByTestId} = render(
      <TypeWriterForSubtitle text="**Why** the sky is blue" duration={2} isIdle format={format} />,
    );
    expect(getByTestId('formatted').textContent).toBe('**Why** the sky is blue');
  });

  test('what has typed is made whole for drawing: a cut mark dropped, an open bold or code closed',
    () => {
      // rv_194b F4: an open code span showed its raw backtick until it was typed through.
      expect(closeTypedMarks('Use `co')).toBe('Use `co`');
      expect(closeTypedMarks('**Use `co')).toBe('**Use `co`**');
      expect(closeTypedMarks('Use `code` here')).toBe('Use `code` here');
      expect(closeTypedMarks('**Why is the sky')).toBe('**Why is the sky**');
      expect(closeTypedMarks('**Why** the sky')).toBe('**Why** the sky');
      expect(closeTypedMarks('**Why **')).toBe('**Why**');
      // A bare "-" under a line would draw it as a heading for a moment.
      expect(closeTypedMarks('Points:\n- *')).toBe('Points:');
      expect(closeTypedMarks('Here:\n```js\nconst a')).toBe('Here:\n```js\nconst a\n```');
      expect(closeTypedMarks('Plain words, ')).toBe('Plain words,');
      expect(closeTypedMarks('')).toBe('');
    });
});
