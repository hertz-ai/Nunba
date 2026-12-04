/**
 * Owner 12-04, on build #25 (Hevolve in Video Mode showed a broken "Hevolve" picture): "it shd
 * either be idle video if video avatar agent or idle voice wtf is this image".  In video mode the
 * agent's panel plays its idle clip when it has one; otherwise it shows the voice orb - never a
 * still picture (the built-ins' stock portraits, e.g. /static/media/local-bot.png, 404'd there).
 * Demopage is too large to render here, so the video-mode branch is cut out of its source, the way
 * the other Demopage tests read it.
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

test('video mode with no idle clip shows the voice orb, never a picture', () => {
  const panel = cut("                      ) : mediaMode === 'video' ? (",
    "                      ) : mediaMode === 'audio' ? (");
  expect(panel).toContain('<VoiceVisualizer');
  expect(panel).not.toMatch(/<img\b/);
  expect(panel).not.toMatch(/image_url|\.avatar\b/);
});
