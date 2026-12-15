/**
 * #179, the Nunba twin of Hevolve 723cc97 (owner 12-07): on a short landscape screen the idle clip
 * sat 11rem (bottom-44) above the bottom of a pane too short for it, so its top was cut off
 * (hevolve.ai at 844x390: pane 276 px, clip 196 px, top at y=-96).  max-h-[calc(100%-11rem)]
 * keeps the whole clip in the room above that 11rem, smaller; tall screens never reach the cap.
 * The reply's face layer (#129) sits in the same box as the idle clip, so it carries the same cap,
 * or the face would be cut where the idle clip is not.
 *
 * Demopage is too large to render here, so the main layout is cut out of its source, the way the
 * other Demopage tests read it.
 */
const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8')
  .replace(/\r\n/g, '\n');

function cut(start, end) {
  const a = SRC.indexOf(start);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = SRC.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return SRC.slice(a, b);
}

// The main layout (no upload/PDF): its idle clip and the reply's face layer.
const MAIN = cut('                  {!uploadedImage && !uploadedPdf ? (', '\n                  ) : (');
const CAP = 'max-h-[calc(100%-11rem)]';

test('in landscape the idle clip and the face layer are capped to the room above 11rem', () => {
  // Every landscape placement in the main layout (one per <video>: the idle clip and the face).
  const placements = MAIN.match(/'absolute bottom-44[^']*'/g) || [];  // #268: the right gap is a style
  expect(placements).toHaveLength(2);
  placements.forEach((p) => expect(p).toContain(CAP));
});

test('portrait keeps its top-0 placement with no cap (its pane is sized for the clip)', () => {
  const portrait = MAIN.match(/\? 'absolute top-0 '/g) || [];
  expect(portrait).toHaveLength(2);
});
