/* eslint-disable react-hooks/exhaustive-deps */
import React, {useState, useRef, useEffect, useLayoutEffect, useCallback} from 'react';

// Tick cadence for the clock-driven mode. The index is computed from elapsed
// time on every tick, so this only bounds how often the DOM updates; it never
// sets the typing speed.
const TICK_MS = 50;

// The letters and digits of a text, lower-cased, and where each sits in it.  A clip's words are
// the words SPOKEN (HARTOS strip_for_speech: the marks **, -, # and the line breaks cut), while
// the line shows the reply as written, marks and all (#194, #39 walk: "**Three easy points:**\n-
// Sunlight" was said as "Three easy points: Sunlight"), so the two are matched on these only.
function lettersOf(text) {
  let letters = '';
  const at = [];
  for (let i = 0; i < text.length; i += 1) {
    if (/[\p{L}\p{M}\p{N}]/u.test(text[i])) {
      for (const c of text[i].toLowerCase()) {
        letters += c;
        at.push(i);
      }
    }
  }
  return {letters, at};
}

// The space, list or heading mark and opening marks just before the next piece's words are that
// piece's own ("end.\n\n- **Next"); closing punctuation after a piece's last word is this one's.
const NEXT_LEAD = /(?:\s*\n[ \t]*(?:[-+*>#]+|\d+[.)])[ \t]*|\s*)[*_`~]*$/;
const CLOSING = /[.,!?;:)\]'"’”…]/;

/**
 * Where the words one clip of a reply says end in the reply's text (#194), looked for from
 * ``from`` on: the index after them, or null when they are not there (that clip then moves
 * nothing).  A clip carries at most the first 200 characters of its piece (HARTOS sends them with
 * the clip), so when the next piece's words are known (``nextWords``) this piece ends where those
 * start; until then a longer piece ends where its words do and the next one lets the line go on.
 * The next piece's words are looked for after this one's (rv_194b F3: a short next piece, "OK!",
 * was found inside this one and the line stopped at "Let's lo").
 */
export function typedThroughWords(text, words, from = 0, nextWords = null) {
  const said = typeof words === 'string' ? lettersOf(words).letters : '';
  if (!text || !said) return null;
  const {letters, at} = lettersOf(text);
  let after = 0;
  while (after < at.length && at[after] < from) after += 1;
  const start = letters.indexOf(said.slice(0, 16), after);
  if (start < 0) return null;
  const next = typeof nextWords === 'string' ? lettersOf(nextWords).letters : '';
  const nextAt = next ? letters.indexOf(next.slice(0, 16), start + said.length) : -1;
  if (nextAt > start) {
    return Math.max(at[start] + 1, text.slice(0, at[nextAt]).replace(NEXT_LEAD, '').length);
  }
  let end = at[Math.min(at.length, start + said.length) - 1] + 1;
  while (end < text.length && CLOSING.test(text[end])) end += 1;
  return end;
}

/**
 * The part of a reply typed so far, ready to draw with the reply's own formatting (#194, #39
 * walk: raw ** showed while the line typed): a mark cut part-way, or opened and not yet closed,
 * would show as written, so a trailing one is dropped and an open code block, code span or bold
 * is closed.  An open single * or _, or a link cut part-way, still shows as written until it is
 * typed through.
 */
export function closeTypedMarks(typed) {
  let t = (typed || '').replace(/[\s*_`#>+-]+$/, '');
  if (((t.match(/```/g) || []).length) % 2) return `${t}\n\`\`\``;
  if (((t.replace(/```/g, '').match(/`/g) || []).length) % 2) t += '`';
  if (((t.match(/\*\*/g) || []).length) % 2) t += '**';
  return t;
}

const TypeWriterForSubtitle = ({
  text,
  duration,
  isIdle,
  shouldStart = true,
  onComplete,
  audioPosition, // ms — current playback position (audio-driven mode)
  audioDuration, // ms — total audio duration (audio-driven mode)
  // How much of the line may show now (#194, owner 9 Dec: "the typing follows each voice piece
  // and pauses with it"): the end of the sentence the voice is saying.  The clock types to it and
  // waits there.  null or undefined: the whole line.
  upTo,
  // How the line is drawn, typed so far or whole (#194: the reply's own formatting while it
  // types): format(shown, whole), `whole` when all of the line shows.  Absent: as plain text.
  format,
  // Called after the typed part grew and is on screen (#258: the chat follows a typing list).
  onGrow,
}) => {
  const [displayText, setDisplayText] = useState('');
  const charIndexRef = useRef(0);
  const intervalRef = useRef(null);
  const hasCompletedRef = useRef(false);
  const prevTextRef = useRef(text);

  const stopAnimation = useCallback(() => {
    if (intervalRef.current) {
      clearInterval(intervalRef.current);
      intervalRef.current = null;
    }
  }, []);

  // Audio-driven mode: character index follows audio progress ratio
  useEffect(() => {
    if (
      audioPosition == null ||
      audioDuration == null ||
      !text ||
      audioDuration <= 0
    )
      return;
    if (isIdle || !shouldStart) return;

    const ratio = Math.min(audioPosition / audioDuration, 1);
    const targetIdx = Math.floor(ratio * text.length);
    if (targetIdx > charIndexRef.current) {
      charIndexRef.current = targetIdx;
      setDisplayText(text.slice(0, targetIdx));
    }
    if (ratio >= 1 && !hasCompletedRef.current) {
      hasCompletedRef.current = true;
      setDisplayText(text);
      onComplete?.();
    }
  }, [audioPosition, audioDuration, text, isIdle, shouldStart, onComplete]);

  // Clock-driven mode (fallback when no audio position).
  //
  // The index is where the clock says it should be, never one step per tick.
  // The first version appended one character per setInterval tick, so a late
  // tick (busy main thread, software WebKit on the HART OS node) stretched the
  // subtitle past its own audio and made the reply read as "slow typing".
  // Computing the index from elapsed time means a late tick catches up.
  const startAnimation = useCallback(() => {
    if (
      hasCompletedRef.current ||
      !text ||
      duration <= 0 ||
      isIdle ||
      !shouldStart
    ) {
      return;
    }

    stopAnimation();

    // Where it may type to now (upTo); at or past it, it waits for the next hold.
    const end = upTo == null ? text.length : Math.max(0, Math.min(text.length, upTo));
    if (charIndexRef.current >= end) return;

    const charDelay = Math.max(1, (duration * 1000) / text.length);
    // Resume from the current index (a duration refinement mid-line keeps the
    // characters already shown instead of blanking the subtitle).
    const started = Date.now() - charIndexRef.current * charDelay;

    intervalRef.current = setInterval(() => {
      const idx = Math.min(
        end,
        Math.floor((Date.now() - started) / charDelay),
      );
      if (idx > charIndexRef.current) {
        charIndexRef.current = idx;
        setDisplayText(text.slice(0, idx));
      }
      if (idx >= text.length) {
        stopAnimation();
        hasCompletedRef.current = true;
        onComplete?.();
      } else if (idx >= end) {
        stopAnimation();
      }
    }, Math.min(charDelay, TICK_MS));
  }, [text, duration, isIdle, shouldStart, onComplete, stopAnimation, upTo]);

  useEffect(() => {
    // Skip the clock mode when audio-driven
    if (audioPosition != null && audioDuration != null) return;

    if (text !== prevTextRef.current) {
      charIndexRef.current = 0;
      hasCompletedRef.current = false;
      setDisplayText('');
      prevTextRef.current = text;
    }

    // Type whenever this line should be typing: on mount too (a reply pushed
    // from another device mounts with its text, no empty placeholder first),
    // on a new line, on any duration change, and when the idle video gives
    // way.  The cleanup below stops the clock on every re-run, so a re-run
    // that did not start it again left the line blank or frozen part-way.
    // startAnimation resumes from the shown index and does nothing once the
    // line is complete.
    if (shouldStart && !isIdle) {
      startAnimation();
    }

    return stopAnimation;
  }, [
    text,
    shouldStart,
    isIdle,
    startAnimation,
    stopAnimation,
    audioPosition,
    audioDuration,
  ]);

  // Before paint, so the chat follows in the same frame the line grows (#258).
  useLayoutEffect(() => {
    if (displayText) onGrow?.();
  }, [displayText]);

  const shown = isIdle || !shouldStart ? text : displayText;
  return <div>{format ? format(shown, shown === text) : shown}</div>;
};

export default TypeWriterForSubtitle;
