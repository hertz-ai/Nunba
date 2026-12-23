/**
 * The narrow window's Display Mode menu puts the open agent's idle face back (owner 8 Dec 2026).
 *
 * Owner, on desktop build #36: "the current install speaks using Einstein video but idle video is
 * playing voice viz" ... "another regression in media mode?".  Below 768 px the agent menu is the
 * drawer (AgentSidebar), whose Display Mode menu offers Text and Media Mode.  It called
 * setIsTextMode, which only set the mode: Media Mode turned video mode on with no idle face put
 * back, so the panel showed the voice orb, while each reply still showed the talking face on its
 * own layer (#129).  The wide window's mode menu goes through changeMediaMode, which puts the open
 * agent's idle face back; the drawer's menu now goes through it too.
 *
 * Demopage is too large to render in a unit test, so both functions are cut out of Demopage.js and
 * run as written, the way the other Demopage tests do (demopageFaceHandover, twoAgentsOneName).
 */
import {idleLinkOf} from '../../utils/idleFace';

import fs from 'fs';
import path from 'path';

// CRLF read as LF: a Windows checkout must not hide the markers.
const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8')
  .replace(/\r\n/g, '\n');

function cut(start, end) {
  const a = SRC.indexOf(start);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = SRC.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return SRC.slice(a, b);
}

const SET_TEXT_MODE = cut('  const setIsTextMode = ', '\n');
// changeMediaMode, up to its own closing line at the component's indent.
const CHANGE_MODE = `${cut('  const changeMediaMode = (newMode', '\n  };\n')}\n  };`;

const IDLE = '/avatar/idle/1796072370280.mp4';
const EINSTEIN = {prompt_id: '1796072370280', name: 'Einstein', teacher_avatar_id: 1000000028,
  fillers: [{type: 'idle', page_link: IDLE, source: 'local_face'}]};

// The page with `agent` open in `mode`, its video holding `videoUrl`: what a Display Mode choice does.
function page({agent = EINSTEIN, mode = 'text', videoUrl = null, failed = new Set()} = {}) {
  const seen = {mode: [], videoUrl: [], remembered: [], stops: 0};
  const scope = {
    setMediaMode: (m) => seen.mode.push(m),
    rememberChoice: (a, m) => seen.remembered.push([a && a.prompt_id, m]),
    currentAgent: agent,
    agentData: null,
    mediaMode: mode,
    stopLiveAvatar: () => { seen.stops += 1; },
    setLiveFace: () => {},
    videoRef: {current: null},
    audioRef: {current: null},
    videoUrl,
    idleVideoUrl: IDLE,
    setVideoUrl: (v) => seen.videoUrl.push(v),
    setAudioUrl: () => {},
    setIsPlayingResponse: () => {},
    idleLinkOf,
    failedIdleUrlsRef: {current: failed},
  };
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  seen.setIsTextMode = new Function(...names,
    `${CHANGE_MODE}\n${SET_TEXT_MODE}\nreturn setIsTextMode;`)(...names.map((n) => scope[n]));
  return seen;
}

describe("the narrow window's Display Mode menu", () => {
  test("Media Mode puts the open agent's idle face back (not the voice orb)", () => {
    const p = page({mode: 'text', videoUrl: null});
    p.setIsTextMode(false); // AgentSidebar: Display Mode -> Media Mode
    expect(p.mode).toEqual(['video']);
    expect(p.videoUrl).toEqual([IDLE]);
    expect(p.remembered).toEqual([['1796072370280', 'video']]); // the person's choice, as the mode menu
  });

  test('Text stops the media, as the mode menu does', () => {
    const p = page({mode: 'video', videoUrl: IDLE});
    p.setIsTextMode(true); // AgentSidebar: Display Mode -> Text
    expect(p.mode).toEqual(['text']);
    expect(p.videoUrl).toEqual([null]);
    expect(p.stops).toBe(1); // a live reply ends
    expect(p.remembered).toEqual([['1796072370280', 'text']]);
  });

  test("a text-mode link is not saved as the person's choice for the agent", () => {
    const p = page({mode: 'audio'});
    p.setIsTextMode(true, {remember: false}); // the ?isTextMode link
    expect(p.mode).toEqual(['text']);
    expect(p.remembered).toEqual([]);
  });

  test('an idle face that already failed is not tried again (the voice orb, no retry loop)', () => {
    const failed = new Set([new URL(IDLE, window.location.href).href]);
    const p = page({mode: 'text', videoUrl: null, failed});
    p.setIsTextMode(false);
    expect(p.mode).toEqual(['video']);
    expect(p.videoUrl).toEqual([]);
  });
});
