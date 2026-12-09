/**
 * #142: with an image or PDF uploaded, the media column switches to the upload layout (the media
 * above the PdfViewer).  There a faceless agent in video mode showed nothing: the layout's media
 * block was `idle clip or face ? ... : audioUrl ? ... : null`, so with no clip the column above the
 * document stayed empty.  Owner 12-04: in video mode the panel is the idle video or the voice orb,
 * never a still picture or nothing (demopageVideoPanelIsIdleVideoOrVoice, the main layout).
 *
 * The same layout had the #229 wait: its face layer lived inside the idle clip's box, so a face on a
 * panel with no clip was an empty box until its first frame.  Now, as in the main layout, the face
 * layer sits beside the branches and the orb shows under it until its first frame.
 *
 * Demopage is too large to render here, so the upload layout is cut out of its source, the way the
 * other Demopage tests read it.
 */
const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8')
  .replace(/\r\n/g, '\n');

function cut(start, end, from = 0) {
  const a = SRC.indexOf(start, from);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = SRC.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return SRC.slice(a, b);
}

function run(code, scope) {
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  return new Function(...names, code)(...names.map((n) => scope[n]));
}

// The upload layout: after the main layout's own `) : (`, up to the PdfViewer.
const MAIN_START = SRC.indexOf('                  {!uploadedImage && !uploadedPdf ? (');
const UPLOAD = cut('\n                  ) : (', '<PdfViewer', MAIN_START);
const MARK = '{/* #142: the upload layout';
const BLOCK_COND = cut(MARK, ' && (\n').split('\n').pop().trim().slice(1);
const CLIP_COND = cut(`${MARK}`, ' ? (\n').split('\n').pop().trim().slice(1);
const ORB = cut("                        ) : mediaMode === 'video' ? (", '                        ) : null}', MAIN_START);

const shows = (s) => {
  const scope = {videoUrl: null, liveFace: null, audioUrl: null, mediaMode: 'video', ...s};
  if (!run(`return Boolean(${BLOCK_COND});`, scope)) return 'nothing';
  if (run(`return Boolean(${CLIP_COND});`, scope)) return 'clip';
  if (scope.audioUrl) return 'audio';
  return scope.mediaMode === 'video' ? 'orb' : 'nothing';
};

describe('#142 the upload layout in video mode shows the idle clip or the voice orb, never nothing', () => {
  it('a faceless agent (no idle clip, no face) shows the orb', () => {
    expect(shows({})).toBe('orb');
    expect(UPLOAD.indexOf(ORB)).toBeGreaterThan(-1); // the orb branch is in the upload layout
    expect(ORB).toContain('<VoiceVisualizer');
    expect(ORB).not.toMatch(/<img\b/);
  });

  it('an agent with its idle clip shows the clip', () => {
    expect(shows({videoUrl: '/avatar/idle/1.mp4'})).toBe('clip');
  });

  it('a reply heard as audio keeps its player (the audio branch comes before the orb)', () => {
    expect(shows({audioUrl: '/tts/audio/r1.wav'})).toBe('audio');
  });

  it('voice mode with nothing to play shows nothing, as before', () => {
    expect(shows({mediaMode: 'audio'})).toBe('nothing');
  });
});

describe('#229 in the upload layout: the orb under a buffering face, the face layer kept', () => {
  it('a face buffering with no clip shows the orb; its first frame shows the face', () => {
    expect(shows({liveFace: {url: 'blob:/face/1', shown: false}})).toBe('orb');
    expect(shows({liveFace: {url: 'blob:/face/1', shown: true}})).toBe('clip');
  });

  it('the face layer sits after the branches, over whichever one shows', () => {
    const layer = UPLOAD.indexOf('ref={liveVideoRef}');
    expect(layer).toBeGreaterThan(UPLOAD.indexOf('                        ) : null}'));
    expect(UPLOAD.split('ref={liveVideoRef}').length - 1).toBe(1);
  });
});
