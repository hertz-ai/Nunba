/**
 * #385: the chat's header row (persona label, voice pill, bell, GPU badge) is
 * pinned below the orb or video pane, steps out of the way while the person
 * scrolls down, and comes back on a scroll up (owner 2026-12-09: "it shd
 * intelligently hide show only when we scroll up pinned below the voice viz or
 * video container in portrait").  The empty chat's starter sits in the chat
 * column below that row, never over it (owner 2026-12-09: the header "overlaps
 * with start a thought experiment and options").
 *
 * Demopage's provider tree cannot be mounted in a test (see
 * demopageCameraFreed.test.js), so the flip is the page's own code, cut from
 * Demopage.js and run.  The hook that decides the direction is tested for real
 * in hooks/useAnimations.test.js.  The structure checks at the end read the
 * source: they prove the shape, not the pixels.  The live check on the build
 * proves the pixels (rv_385d F1).
 */
const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8')
  .replace(/\r\n/g, '\n');

function cut(src, start, end) {
  const a = src.indexOf(start);
  if (a < 0) throw new Error(`marker not found: ${start}`);
  const b = src.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`end marker not found: ${end}`);
  return src.slice(a, b);
}

function pageFlip(headerRowRef) {
  const body = cut(SRC, '  const flipHeaderRow = ', '\n  useScrollDirection({');
  // eslint-disable-next-line no-new-func
  return new Function('useCallback', 'headerRowRef', `${body}\nreturn flipHeaderRow;`)(
    (fn) => fn, headerRowRef);
}

describe("the page's header-row flip", () => {
  it('a scroll down hides the row and a scroll up shows it again', () => {
    const row = document.createElement('div');
    const flip = pageFlip({current: row});

    flip('down');
    expect(row.hasAttribute('data-hidden')).toBe(true);
    flip('up');
    expect(row.hasAttribute('data-hidden')).toBe(false);
  });

  it('does nothing before the row exists', () => {
    const flip = pageFlip({current: null});
    expect(() => flip('down')).not.toThrow();
  });
});

describe('structure (source only; the live check on the build proves the pixels)', () => {
  it('the starter is no longer a window-wide fixed layer', () => {
    expect(SRC).not.toContain('fixed inset-0 flex items-center justify-center pointer-events-none');
  });

  it('the chat column is a flex column, and it is what the hook watches', () => {
    const column = cut(SRC, 'ref={chatColumnRef}', '>');
    expect(column).toContain('flex flex-col');
    expect(column).toContain('overflow-y-auto');
  });

  it('the header row is pinned, hides by transform, and stays while it has focus', () => {
    const row = cut(SRC, 'ref={headerRowRef}', '>');
    expect(row).toContain('sticky top-0');
    expect(row).toContain('shrink-0');
    expect(row).toContain('bg-black');
    expect(row).toContain('[&[data-hidden]:not(:focus-within)]:-translate-y-full');
    expect(row).toContain('motion-reduce:transition-none');
    expect(row).not.toContain('inert');
    expect(row).not.toContain('will-change');
  });

  it('the page watches the chat column and uses the row height as the threshold', () => {
    const call = cut(SRC, '  useScrollDirection({', '});');
    expect(call).toContain('target: chatColumnRef');
    expect(call).toContain('onFlip: flipHeaderRow');
    expect(call).toContain('headerRowRef.current.offsetHeight');
  });

  it("none of it sits in the follow-to-end test's cut window", () => {
    const window_ = cut(SRC, '  const chatAtEndRef = useRef(true);', '  const scrollToBottom = (');
    expect(window_).not.toMatch(/headerRowRef|chatColumnRef|flipHeaderRow|useScrollDirection/);
  });
});
