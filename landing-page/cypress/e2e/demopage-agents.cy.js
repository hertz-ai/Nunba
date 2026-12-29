/// <reference types="cypress" />

describe('Demopage - Agent Loading E2E', () => {
  beforeEach(() => {
    // Intercept real API calls to localhost:5000 backend
    cy.intercept('GET', '**/prompts*').as('getPrompts');
  });

  it('loads the demopage and fetches agents from backend', () => {
    cy.visit('/local', {timeout: 60000, failOnStatusCode: false});

    cy.wait('@getPrompts', {timeout: 30000}).then((interception) => {
      // Assert backend returned correct format
      expect(interception.response.statusCode).to.eq(200);
      expect(interception.response.body).to.have.property('prompts');
      expect(interception.response.body.prompts).to.be.an('array');
      expect(interception.response.body.prompts.length).to.be.greaterThan(0);
    });
  });

  it('renders agent names from API response in the UI', () => {
    // The agents show in the chat, which a first visit does not reach (it
    // asks for the HART language first): open the sealed, returning-guest
    // chat.  A plain visit only ever rendered the language picker here.
    cy.openLocalChat();

    cy.wait('@getPrompts', {timeout: 30000}).then((interception) => {
      const agentNames = interception.response.body.prompts.map((p) => p.name);

      // Wait for React to render the data
      cy.wait(2000);

      // At least one agent name from the API should appear in the UI
      cy.get('#root').then(($root) => {
        const pageText = $root.text();
        const foundAgent = agentNames.some((name) => pageText.includes(name));
        expect(
          foundAgent,
          `Expected one of [${agentNames.join(', ')}] in the UI`
        ).to.be.true;
      });
    });
  });

  it('does NOT crash with .map error on prompts response', () => {
    cy.visit('/local', {timeout: 60000, failOnStatusCode: false});

    cy.wait('@getPrompts', {timeout: 30000});
    cy.wait(2000);

    // Page should not show crash or .map error
    cy.get('#root').invoke('html').should('not.be.empty');
    cy.get('body')
      .invoke('text')
      .should('not.contain', '.map is not a function');
  });

  it('agent cards are interactive (buttons exist)', () => {
    cy.visit('/local', {timeout: 60000, failOnStatusCode: false});

    cy.wait('@getPrompts', {timeout: 30000});
    cy.wait(2000);

    // Page should have clickable buttons for agents
    cy.get('button', {timeout: 30000}).should('have.length.greaterThan', 0);
  });
});

/**
 * #229 and #129 on the real page in Chrome (owner 12-09: "why do we ever write source code
 * tests and not actual functional tests from ui").  The page runs unchanged; only the network
 * is faked: the agent list, and two small real mp4 files in cypress/fixtures (ffmpeg testsrc,
 * H.264, the reply also AAC) that Chrome decodes frame by frame.  The face reply comes in
 * through realtimeService's own frame handler (_dispatchSocialPayload, what an SSE frame
 * calls), shaped as HARTOS pushes it.  No code of the page is stubbed.
 *
 * Run it only with the live app out of reach (dev server with the API base on a dead port,
 * blockHosts for :5000 and :8088), as tonight's run is set up.
 */
const FACE_AGENT = {
  prompt_id: 990229,
  id: 990229,
  name: 'Cypress Face 229',
  type: 'local',
  teacher_avatar_id: 990229, // a face agent opens in Video Mode (utils/agentMediaMode.openingMode)
  fillers: [{type: 'idle', page_link: '/cy-fixture/idle-clip-229.mp4'}],
  create_agent: false, is_active: true, is_public: false, user_id: 999, image_url: '',
  created_date: '2026-12-09T10:00:00', description: 'Face agent X.',
};
// A second face agent, for the X -> Y -> X switch.  Its clip is held 20 s: it never plays.
const AGENT_Y = {
  ...FACE_AGENT, prompt_id: 990230, id: 990230, name: 'Cypress Face 230', teacher_avatar_id: 990230,
  fillers: [{type: 'idle', page_link: '/cy-fixture/idle-clip-229-y.mp4'}], description: 'Face agent Y.',
};
const IDLE_SRC = 'idle-clip-229.mp4';
const X_LINK = '/cy-fixture/idle-clip-229.mp4';
const Y_LINK = '/cy-fixture/idle-clip-229-y.mp4';

// The keys these tests add to the HART they seal (cy.sealHart before each visit).
const seedFaceAgent = (win) => {
  win.localStorage.setItem('hart_emoji', '✨');
  win.localStorage.setItem('welcome_done', 'true');
  win.localStorage.setItem('guest_user_id', 'cypress-229-probe');
  win.localStorage.setItem('nunba_media_mode', 'video');
  // Speech on, so a pushed reply is played (utils/ttsGuards.initialTtsEnabled).
  win.localStorage.setItem('nunba_speech_consent', 'granted');
  win.localStorage.setItem('tts_enabled', 'true');
  // The page opens this agent (Demopage's saved-agent restore).
  win.localStorage.setItem('active_agent_id', String(FACE_AGENT.prompt_id));
};

const stubFaceAgent = ({idleDelayMs = 0} = {}) => {
  const mp4 = {'content-type': 'video/mp4', 'cache-control': 'no-store'};
  cy.intercept('GET', '**/prompts*', {statusCode: 200, body: {prompts: [FACE_AGENT, AGENT_Y]}}).as('facePrompts');
  // The idle clip, held back so the panel waits for it as for a clip just made.
  cy.intercept('GET', `**/cy-fixture/${IDLE_SRC}`,
    {fixture: `${IDLE_SRC},null`, headers: mp4, delay: idleDelayMs}).as('idleClip');
  cy.intercept('GET', `**${Y_LINK}`, {fixture: `${IDLE_SRC},null`, headers: mp4, delay: 20000});
  // The reply's live face stream: a fragmented mp4 that the page feeds to MediaSource.
  cy.intercept('GET', '**/cy-fixture/face-reply-129.mp4',
    {fixture: 'face-reply-129.mp4,null', headers: mp4}).as('faceStream');
  cy.intercept('DELETE', '**/cy-fixture/**', {statusCode: 204, body: ''});
  // Its audio is played only if the face fails; then this test fails on the face anyway.
  cy.intercept('GET', '**/cy-fixture/face-reply-129.wav', {statusCode: 404, body: ''});
  // No real pushes reach this page.
  cy.intercept('GET', '**/events/stream*', {statusCode: 204, body: ''});
  cy.intercept('GET', '**/api/wamp/ticket*', {statusCode: 404, body: ''});
};

/**
 * Every animation frame: the clip layer's link, its opacity as Chrome paints it (computed, so
 * mid-fade values show), whether its element has a frame to show (readyState >= 2; an element
 * loading a link is empty even at opacity 1), and whether the voice orb (VoiceVisualizer's canvas,
 * a sibling branch in the same panel) is on screen.  A frame shows a picture when the orb is there
 * or the clip is fully in with a frame: `pictured`.  With them, a reply face's layer (#129: the
 * <video> playing a MediaSource, a blob: link): its opacity as Chrome paints it and its link, null
 * while there is none.
 */
const sampleOrbAndClip = (win) => {
  const samples = [];
  win.__cy229 = samples;
  const tick = () => {
    const clip = win.document.querySelector('video[src*="/cy-fixture/idle-clip-229"]');
    if (clip) {
      const canvas = clip.parentElement && clip.parentElement.querySelector('canvas');
      const box = canvas && canvas.getBoundingClientRect();
      const q = clip.getVideoPlaybackQuality && clip.getVideoPlaybackQuality();
      const face = win.document.querySelector('video[src^="blob:"]');
      samples.push({
        t: win.performance.now(),
        op: parseFloat(win.getComputedStyle(clip).opacity),
        orb: Boolean(box && box.width > 0 && box.height > 0),
        ct: clip.currentTime,
        rs: clip.readyState,
        src: clip.getAttribute('src'),
        frames: q ? q.totalVideoFrames : -1,
        faceOp: face ? parseFloat(win.getComputedStyle(face).opacity) : null,
        faceSrc: face ? face.getAttribute('src') : null,
      });
    }
    if (samples.length < 3000) win.requestAnimationFrame(tick);
  };
  win.requestAnimationFrame(tick);
};
const pictured = (x) => x.orb || (x.op === 1 && x.rs >= 2);

describe('Demopage - idle clip and face layers in Chrome (#229, #129)', () => {
  beforeEach(() => {
    cy.viewport(1280, 800);
  });

  it('#229 an agent whose idle clip is new: the clip fades in over the orb, the orb goes only once the clip is fully in, never neither', () => {
    stubFaceAgent({idleDelayMs: 1500});
    cy.sealHart('CypressProbe');
    cy.visit('/local', {
      timeout: 60000,
      failOnStatusCode: false,
      onBeforeLoad: (win) => {
        seedFaceAgent(win);
        sampleOrbAndClip(win);
        // The clip layer's fade-in as the page commits it and the browser runs it: when its class
        // turns opacity-100 (the fade starts), its opacity transition events (on the browser's own
        // animation clock), and when the orb (the canvas beside the clip) leaves the page.
        const fi = {fadeInAt: null, orbGoneAt: null, events: []};
        win.__cy229in = fi;
        const isClip = (el) => Boolean(el) && el.tagName === 'VIDEO'
          && (el.getAttribute('src') || '').includes('/cy-fixture/idle-clip-229');
        ['transitionrun', 'transitionend', 'transitioncancel'].forEach((type) => {
          win.document.addEventListener(type, (e) => {
            if (isClip(e.target) && e.propertyName === 'opacity') {
              fi.events.push({t: win.performance.now(), type, s: e.elapsedTime,
                into: e.target.classList.contains('opacity-100')});
            }
          }, true);
        });
        new win.MutationObserver((muts) => {
          if (fi.orbGoneAt !== null) return;
          muts.forEach((m) => {
            if (m.type === 'attributes' && isClip(m.target) && fi.fadeInAt === null
                && m.target.classList.contains('opacity-100')) fi.fadeInAt = win.performance.now();
          });
          if (fi.fadeInAt === null) return;
          const clip = win.document.querySelector('video[src*="/cy-fixture/idle-clip-229"]');
          const panel = clip && clip.parentElement;
          // The orb's canvas sits in the clip's panel (sampleOrbAndClip): a removed subtree holding a
          // canvas, taken from inside that panel, is the orb leaving.
          muts.forEach((m) => {
            if (m.type !== 'childList' || !panel || !(m.target === panel || panel.contains(m.target))) return;
            m.removedNodes.forEach((n) => {
              if (fi.orbGoneAt === null && n.nodeType === 1
                  && (n.tagName === 'CANVAS' || n.querySelector('canvas'))) fi.orbGoneAt = win.performance.now();
            });
          });
        }).observe(win.document, {subtree: true, childList: true, attributes: true, attributeFilter: ['class']});
      },
    });
    cy.wait('@facePrompts', {timeout: 60000});
    cy.wait('@idleClip', {timeout: 60000});
    // Until the orb has left and 600 ms more were sampled.
    cy.window({timeout: 30000}).should((win) => {
      const s = win.__cy229 || [];
      const gone = s.findIndex((x) => !x.orb);
      expect(gone, 'a frame without the orb').to.be.greaterThan(-1);
      expect(s[s.length - 1].t - s[gone].t, 'ms sampled after the orb left').to.be.greaterThan(600);
    });
    cy.window().then((win) => {
      const s = win.__cy229;
      const last = s[s.length - 1];
      const firstLit = s.findIndex((x) => x.op > 0);
      const gone = s.findIndex((x) => !x.orb);
      // Chrome decoded and is playing the clip.
      expect(last.frames, 'frames Chrome decoded').to.be.greaterThan(0);
      expect(last.ct, 'the clip plays').to.be.greaterThan(0);
      // While the clip loaded, the orb showed under the see-through clip layer.
      expect(s.slice(0, Math.max(firstLit, 0)).filter((x) => x.orb && x.op === 0).length,
        'orb frames while the clip loaded').to.be.greaterThan(10);
      // The clip faded in over the orb (owner 12-03: no abrupt cut, no gap).
      expect(firstLit, 'a frame with the clip showing').to.be.greaterThan(-1);
      expect(s[firstLit].orb, 'the orb is there as the clip starts to show').to.equal(true);
      // The fade-in is the browser's 300 ms opacity transition of the clip layer (the page's
      // onTransitionEnd={clipFadedIn}) run to its end, from the commit that started it, with no
      // cancel; a cut-in has none.  A count of sampled frames does not show it: the sampler runs on
      // the page's main thread, which on a loaded Cypress run caught 1 frame of this fade.
      const fi = win.__cy229in;
      const inEv = JSON.stringify(fi);
      expect(fi.fadeInAt, `the clip layer turned opaque by a class change (a fade-in) ${inEv}`)
        .to.be.a('number');
      const endIn = fi.events.find((x) => x.type === 'transitionend' && x.into && x.t >= fi.fadeInAt);
      expect(endIn && endIn.s, `the clip's fade-in ran its full length ${inEv}`).to.be.at.least(0.25);
      expect(fi.events.filter((x) => x.type === 'transitioncancel' && x.t >= fi.fadeInAt
        && x.t <= endIn.t), `the clip's fade-in cut short ${inEv}`).to.have.length(0);
      // The orb left the page only once the fade had run (clipFadedIn, or the page's 300 ms timer from
      // the fade's start), timed by the two commits themselves, not by sampled frames.
      expect(fi.orbGoneAt, `the orb left the page ${inEv}`).to.be.a('number');
      expect(fi.orbGoneAt - fi.fadeInAt, `ms from the clip's fade-in start to the orb leaving ${inEv}`)
        .to.be.at.least(250);
      expect(s[gone].t - s[firstLit].t, 'ms from the first clip frame to the orb leaving').to.be.at.least(250);
      // The orb goes only once the clip is fully in, and no frame shows neither.
      expect(s[gone].op, 'clip opacity on the first frame without the orb').to.equal(1);
      expect(s.filter((x) => !pictured(x)), 'frames with neither the orb nor the whole clip')
        .to.have.length(0);
      expect(s.slice(gone).filter((x) => x.orb), 'orb frames after it left').to.have.length(0);
    });
  });

  it("#229 X -> Y -> X before Y's clip plays: X's clip loads again under the orb, never as its empty element (rv_page_NO r4)", () => {
    stubFaceAgent({idleDelayMs: 1500});
    cy.sealHart('CypressProbe');
    cy.visit('/local', {
      timeout: 60000,
      failOnStatusCode: false,
      onBeforeLoad: (win) => { seedFaceAgent(win); sampleOrbAndClip(win); },
    });
    cy.wait('@facePrompts', {timeout: 60000});
    cy.window({timeout: 30000}).should((win) => {
      expect((win.__cy229 || []).some((x) => x.src === X_LINK && !x.orb && x.op === 1 && x.rs >= 2),
        "X's clip fully in, the orb gone").to.equal(true);
    });
    // Y from All Agents (its clip never plays), then straight back to X.
    cy.contains('button', 'View All Agents').click({force: true});
    cy.get(`[aria-label="Talk to ${AGENT_Y.name}"]`, {timeout: 20000}).click({force: true});
    cy.window({timeout: 20000}).should((win) => {
      const s = win.__cy229;
      expect(s[s.length - 1].src, "the panel took Y's clip link").to.equal(Y_LINK);
    });
    cy.window().then((win) => { win.__cyBackAt = win.performance.now(); });
    cy.contains('button', 'View All Agents').click({force: true});
    cy.get(`[aria-label="Talk to ${FACE_AGENT.name}"]`, {timeout: 20000}).click({force: true});
    // Until X's clip is fully in again and 600 ms more were sampled.
    cy.window({timeout: 30000}).should((win) => {
      const back = win.__cy229.filter((x) => x.t > win.__cyBackAt && x.src === X_LINK);
      const inAgain = back.findIndex((x) => !x.orb);
      expect(inAgain, "a frame of X's clip without the orb").to.be.greaterThan(-1);
      expect(back[back.length - 1].t - back[inAgain].t, 'ms sampled after').to.be.greaterThan(600);
    });
    cy.window().then((win) => {
      const s = win.__cy229;
      const back = s.filter((x) => x.t > win.__cyBackAt && x.src === X_LINK);
      expect(back[0].orb, "the orb is there as X's link goes back on").to.equal(true);
      expect(back.filter((x) => !pictured(x)), "frames with neither the orb nor X's whole clip")
        .to.have.length(0);
      expect(s.filter((x) => x.src === Y_LINK && !x.orb), "frames where Y's unplayed clip took the orb away")
        .to.have.length(0);
    });
  });

  // Build #39 walk (10 Dec, 4 of 4 replies): the seek to 0 landed, yet the 300 ms fade showed one
  // frame with two faces (the face's last pose half over the portrait's).  The owner asked for a
  // gradual switch (12-03: "make end frame gradually match the start frames"), so the page keeps
  // the fade and the face is to end on the portrait's pose at its source.  This holds the page's
  // half: the face fades out only over the idle clip's first frame, fully shown, never a cut, and
  // no painted frame has both layers part see-through.
  it('#129 a face reply ending while the idle clip is past 0: the idle clip seeks to 0, then the face fades out over it (no cut, no frame with both layers below full)', () => {
    stubFaceAgent();
    cy.sealHart('CypressProbe');
    cy.visit('/local', {
      timeout: 60000,
      failOnStatusCode: false,
      onBeforeLoad: (win) => { seedFaceAgent(win); sampleOrbAndClip(win); },
    });
    cy.wait('@facePrompts', {timeout: 60000});
    cy.window().should((win) => {
      expect(Boolean(win.MediaSource)
        && win.MediaSource.isTypeSupported('video/mp4; codecs="avc1.42C01E, mp4a.40.2"'),
      'this browser plays the live face (H.264 + AAC in MediaSource)').to.equal(true);
    });
    cy.get(`video[src*="${IDLE_SRC}"]`, {timeout: 30000}).should(($v) => {
      expect($v[0].currentTime, 'idle clip time').to.be.greaterThan(0.5);
    });
    cy.window({timeout: 30000}).should((win) => {
      const l = win.__realtimeService && win.__realtimeService._listeners.get('tts');
      expect(l ? (l.size || l.length || 0) : 0, "the page's 'tts' listeners").to.be.greaterThan(0);
    });
    cy.window().then((win) => {
      const doc = win.document;
      const now = () => win.performance.now();
      const idle = () => doc.querySelector(`video[src*="${IDLE_SRC}"]`);
      // The face layer is the <video> playing the MediaSource (a blob: URL).
      const isFace = (el) => Boolean(el) && el.tagName === 'VIDEO'
        && (el.getAttribute('src') || '').startsWith('blob:');
      const rec = {seeks: [], sets: [], allSeeks: [], fadeEvents: [], faceShownAt: null,
        faceEndedAt: null, fadeAt: null, idleAtFade: null, faceRemovedAt: null};
      win.__cy129 = rec;
      // The page's own writes of the idle clip's time: the setter is wrapped to note them and
      // passes every write on unchanged, so the page runs as is.
      const ctDesc = Object.getOwnPropertyDescriptor(win.HTMLMediaElement.prototype, 'currentTime');
      Object.defineProperty(win.HTMLMediaElement.prototype, 'currentTime', {
        configurable: true,
        get() { return ctDesc.get.call(this); },
        set(v) {
          if (this === idle()) rec.sets.push({t: now(), v, was: ctDesc.get.call(this)});
          ctDesc.set.call(this, v);
        },
      });
      // Media events do not bubble; capture on the document still sees them.
      doc.addEventListener('ended', (e) => {
        if (isFace(e.target) && rec.faceEndedAt === null) rec.faceEndedAt = now();
      }, true);
      doc.addEventListener('seeked', (e) => {
        const isIdle = e.target === idle();
        rec.allSeeks.push({t: now(), ct: e.target.currentTime, idle: isIdle,
          src: (e.target.getAttribute('src') || '').slice(-24)});
        if (isIdle) rec.seeks.push({t: now(), ct: e.target.currentTime});
      }, true);
      // The face layer's opacity transitions as the browser runs them, on its own animation clock
      // whatever the page's main thread is doing: started, ended (with its elapsed time) or cut.
      ['transitionrun', 'transitionend', 'transitioncancel'].forEach((type) => {
        doc.addEventListener(type, (e) => {
          if (isFace(e.target) && e.propertyName === 'opacity') {
            rec.fadeEvents.push({t: now(), type, s: e.elapsedTime});
          }
        }, true);
      });
      new win.MutationObserver((muts) => muts.forEach((m) => {
        if (m.type === 'attributes' && isFace(m.target)) {
          const c = m.target.classList;
          if (c.contains('opacity-100') && rec.faceShownAt === null) rec.faceShownAt = now();
          if (c.contains('opacity-0') && rec.faceShownAt !== null && rec.fadeAt === null) {
            rec.fadeAt = now();
            rec.idleAtFade = idle() ? idle().currentTime : null;
          }
        }
        if (m.type === 'childList') {
          m.removedNodes.forEach((n) => {
            if (isFace(n) && rec.faceRemovedAt === null) rec.faceRemovedAt = now();
          });
        }
      })).observe(doc.body, {subtree: true, childList: true, attributes: true, attributeFilter: ['class']});
      // An agent's own push to the agent in front (#20-D): no turn of the person's.
      win.__realtimeService._dispatchSocialPayload({
        action: 'TTS',
        request_id: '',
        prompt_id: FACE_AGENT.prompt_id,
        text: 'A face reply from the Cypress fixture.',
        generated_audio_url: '/cy-fixture/face-reply-129.wav',
        generated_video_url: '/cy-fixture/face-reply-129.mp4',
        video_seconds: 2,
      });
    });
    cy.wait('@faceStream', {timeout: 20000});
    cy.window({timeout: 30000}).should((win) => {
      const rec = win.__cy129;
      expect(rec.faceShownAt, 'the face layer showed a decoded frame').to.be.a('number');
      expect(rec.fadeAt !== null || rec.faceRemovedAt !== null, 'the face layer went').to.equal(true);
    });
    // Until the face layer is gone and 300 ms more were sampled (sampleOrbAndClip: faceOp is the
    // face layer, op/ct/rs the idle clip's layer).
    cy.window({timeout: 30000}).should((win) => {
      const f = win.__cy229;
      const lastFull = f.map((x) => x.faceOp === 1).lastIndexOf(true);
      const goneAt = f.findIndex((x, k) => k > lastFull && x.faceOp === null);
      expect(lastFull, 'a frame with the face fully shown').to.be.greaterThan(-1);
      expect(goneAt, 'a frame with the face layer gone').to.be.greaterThan(-1);
      expect(f[f.length - 1].t - f[goneAt].t, 'ms sampled after the face left').to.be.greaterThan(300);
    });
    cy.window().then((win) => {
      const rec = win.__cy129;
      expect(rec.faceEndedAt, "the face played to its end ('ended')").to.be.a('number');
      // The face fades out (owner 12-03: no abrupt switch), and only once the seek to frame 0 landed.
      expect(rec.fadeAt, 'the face faded out over the idle clip').to.be.a('number');
      expect(rec.faceRemovedAt, 'the face layer left').to.be.a('number');
      // What happened at the reply's end, in every message below (a failure shows its own cause).
      const diag = JSON.stringify({shown: rec.faceShownAt, ended: rec.faceEndedAt, fade: rec.fadeAt,
        idleAtFade: rec.idleAtFade, sets: rec.sets, seeks: rec.allSeeks.slice(-6)});
      const set0 = rec.sets.find((x) => x.t >= rec.faceShownAt && x.v === 0);
      expect(set0, `the page sends the idle clip to its first frame ${diag}`).to.not.equal(undefined);
      // The idle clip was past 0 (a drifted pose) when the page sent it back: the time it replaced.
      // (Read at the face's 'ended' event it was 0 twice: the page's own end path ran first.)
      expect(set0.was, `idle clip time the page sent back to its first frame ${diag}`).to.be.greaterThan(0.5);
      const seek = rec.seeks.find((x) => x.t >= set0.t);
      expect(seek, `the idle clip's seek to its first frame landed ${diag}`).to.not.equal(undefined);
      expect(seek.ct, `idle clip time as its seek landed ${diag}`).to.be.lessThan(0.3);
      expect(seek.t, `the seek landed before the fade began ${diag}`).to.be.at.most(rec.fadeAt);
      expect(rec.idleAtFade, `idle clip time as the fade began ${diag}`).to.be.lessThan(0.3);
      expect(rec.faceRemovedAt - rec.fadeAt, 'ms from the fade start to the face layer leaving')
        .to.be.at.least(250);
      const f = win.__cy229.slice(win.__cy229.findIndex((x) => x.faceOp !== null));
      const lastFull = f.map((x) => x.faceOp === 1).lastIndexOf(true);
      const after = f.slice(lastFull + 1);
      // Each sampled frame from the last full face frame to 2 after the layer left: ms from the
      // fade start, face opacity, idle opacity (a gap of 100 ms or more: the main thread was busy).
      const fadeFrames = JSON.stringify(f.slice(lastFull, lastFull + 1
        + Math.max(0, after.findIndex((x) => x.faceOp === null)) + 3)
        .map((x) => [Math.round(x.t - rec.fadeAt), x.faceOp, x.op]));
      // The fade is the browser's 300 ms opacity transition run to its end, never a cut: the face
      // layer's own transitionend after the fade start, at its full length, and no cancel.  A count
      // of sampled frames does not show it: the sampler runs on the page's main thread, which on a
      // loaded Cypress run ran frames up to 197 ms apart all through it, so a 300 ms fade got 1 to 3.
      const fadeEv = JSON.stringify(rec.fadeEvents.filter((x) => x.t >= rec.fadeAt));
      expect(rec.fadeEvents.filter((x) => x.t >= rec.fadeAt && x.type === 'transitioncancel'),
        `the face's fade cut short ${fadeEv} ${fadeFrames}`).to.have.length(0);
      expect(rec.fadeEvents.some((x) => x.t >= rec.fadeAt && x.type === 'transitionend' && x.s >= 0.25),
        `the face's fade ran its full length ${fadeEv} ${fadeFrames}`).to.equal(true);
      // Before the face's opacity drops below 1, the idle clip is at its first frame, fully in.
      expect(f[lastFull].ct, 'idle clip time on the last full face frame').to.be.lessThan(0.3);
      expect(f[lastFull].op, 'idle layer opacity on the last full face frame').to.equal(1);
      expect(f[lastFull].rs, 'the idle clip has a frame to show under the fade').to.be.at.least(2);
      // From the face layer's first painted frame on (opacity above 0), no frame has both layers
      // below full (a face layer that is gone counts as 0): a face fading in over a half-in idle
      // clip fails here too.  Before it the face layer paints nothing, waiting for its first frame
      // over whatever the panel shows (the idle clip fading in over the orb, #229).
      expect(f.slice(f.findIndex((x) => x.faceOp > 0))
        .filter((x) => (x.faceOp === null ? 0 : x.faceOp) < 1 && x.op < 1),
        'frames with both the face and the idle layer below full').to.have.length(0);
    });
  });

  // rv_129c F1: a face that never showed a frame (stopped while its stream was still coming: a
  // barge-in, a new reply, an agent switch) leaves the idle clip where it is.  With no face over
  // it, a seek to frame 0 would be a pose cut on the idle clip itself, which the page before #129
  // never made.  Here a new reply takes over from a face still waiting for its stream.
  it('#129 a face reply stopped before its first frame (a new reply took over): the page never moves the idle clip', () => {
    stubFaceAgent();
    const mp4 = {'content-type': 'video/mp4', 'cache-control': 'no-store'};
    // Both replies' streams are held back: neither face has a frame while this test looks.
    const asked = [];
    cy.intercept('GET', '**/cy-fixture/face-slow-129-*.mp4', (req) => {
      asked.push(req.url);
      req.reply({fixture: 'face-reply-129.mp4,null', headers: mp4, delay: 20000});
    });
    cy.sealHart('CypressProbe');
    cy.visit('/local', {
      timeout: 60000,
      failOnStatusCode: false,
      onBeforeLoad: (win) => { seedFaceAgent(win); sampleOrbAndClip(win); },
    });
    cy.wait('@facePrompts', {timeout: 60000});
    cy.get(`video[src*="${IDLE_SRC}"]`, {timeout: 30000}).should(($v) => {
      expect($v[0].currentTime, 'idle clip time').to.be.greaterThan(0.5);
    });
    cy.window({timeout: 30000}).should((win) => {
      const l = win.__realtimeService && win.__realtimeService._listeners.get('tts');
      expect(l ? (l.size || l.length || 0) : 0, "the page's 'tts' listeners").to.be.greaterThan(0);
    });
    // An agent's own push to the agent in front (#20-D), as in the case above.
    const reply = (win, n) => win.__realtimeService._dispatchSocialPayload({
      action: 'TTS',
      request_id: '',
      prompt_id: FACE_AGENT.prompt_id,
      text: `Face reply ${n} from the Cypress fixture.`,
      generated_audio_url: '/cy-fixture/face-reply-129.wav',
      generated_video_url: `/cy-fixture/face-slow-129-${n}.mp4`,
      video_seconds: 2,
    });
    cy.window().then((win) => {
      const idle = () => win.document.querySelector(`video[src*="${IDLE_SRC}"]`);
      // The page's own writes of the idle clip's time, noted and passed on unchanged.
      const sets = [];
      win.__cy129sets = sets;
      const ctDesc = Object.getOwnPropertyDescriptor(win.HTMLMediaElement.prototype, 'currentTime');
      Object.defineProperty(win.HTMLMediaElement.prototype, 'currentTime', {
        configurable: true,
        get() { return ctDesc.get.call(this); },
        set(v) {
          if (this === idle()) sets.push({t: win.performance.now(), v, was: ctDesc.get.call(this)});
          ctDesc.set.call(this, v);
        },
      });
      reply(win, 1);
    });
    // The first face has its element and asked for its stream: a stop now is the attached
    // face's onStop, not the stop before attach (onEarlyStop).
    cy.wrap(null, {timeout: 20000}).should(() => {
      expect(asked.some((u) => u.includes('face-slow-129-1')), "the first face's stream was asked for")
        .to.equal(true);
    });
    cy.window().then((win) => {
      win.__cy129at = win.performance.now();
      reply(win, 2); // starting a face stops the one before it (liveAvatar.startLiveAvatar)
    });
    cy.wrap(null, {timeout: 20000}).should(() => {
      expect(asked.some((u) => u.includes('face-slow-129-2')), "the second face's stream was asked for")
        .to.equal(true);
    });
    // Until 800 ms after the new reply took over were sampled.
    cy.window({timeout: 20000}).should((win) => {
      const s = win.__cy229;
      expect(s[s.length - 1].t - win.__cy129at, 'ms sampled after the new reply').to.be.greaterThan(800);
    });
    cy.window().then((win) => {
      const s = win.__cy229;
      const at = win.__cy129at;
      const before = s.filter((x) => x.t < at && x.faceSrc);
      const firstSrc = before.length ? before[before.length - 1].faceSrc : null;
      const diag = JSON.stringify({sets: win.__cy129sets, asked,
        firstFace: before.slice(-3).map((x) => [Math.round(x.t), x.faceOp, x.ct]),
        after: s.filter((x) => x.t >= at).slice(0, 4).map((x) => [Math.round(x.t), x.faceSrc === firstSrc, x.faceOp, x.ct])});
      expect(firstSrc, `the first face's layer was on the page ${diag}`).to.be.a('string');
      // It was stopped before its first frame: its layer stayed see-through all along.
      expect(s.filter((x) => x.faceSrc === firstSrc && x.faceOp > 0),
        `frames of the first face shown ${diag}`).to.have.length(0);
      expect(s.filter((x) => x.t > at + 300 && x.faceSrc === firstSrc),
        `frames with the first face's layer 300 ms after the new reply ${diag}`).to.have.length(0);
      // The idle clip, fully in all along, was never sent anywhere.
      expect(win.__cy129sets, `writes of the idle clip's time ${diag}`).to.have.length(0);
      expect(s.filter((x) => x.t >= at && x.op < 1), `frames with the idle clip below full ${diag}`)
        .to.have.length(0);
    });
  });

  // #193, audit 18 Dec: a reply the PAGE says itself (no push connection, so its own voice speaks the
  // reply: shouldSpeakLocalReply) took the idle clip off nothing: the clip stayed and no orb showed,
  // while a pushed voice (ttsClipPlayer onStart) did.  One rule for both voices: a voice with no face
  // shows the voice orb in the panel.
  it('#193 a reply the page says itself shows the voice orb in place of the idle clip', () => {
    stubFaceAgent();
    cy.intercept('POST', '**/chat', {
      statusCode: 200,
      body: {text: 'Rainbows come from sunlight bending in rain drops.', source: 'local', success: true},
    }).as('saidTurn');
    // The page's own voice is there (useTTS.checkStatus; without it a headless Chrome has no voice,
    // so the page never says the reply), and says 4 s of silence, as the #194 specs serve their clips.
    cy.intercept('GET', '**/tts/status', {statusCode: 200, body: {available: true, installed_voices: []}});
    cy.intercept('POST', '**/synthesize*', {fixture: 'silence-194.wav,null',
      headers: {'content-type': 'audio/wav', 'cache-control': 'no-store'}}).as('pageVoice');
    cy.sealHart('CypressProbe');
    cy.visit('/local', {timeout: 60000, failOnStatusCode: false, onBeforeLoad: seedFaceAgent});
    cy.wait('@facePrompts', {timeout: 60000});
    cy.wait('@idleClip', {timeout: 60000});
    const orbShown = (panel) => {
      const c = panel && panel.querySelector('canvas');
      const b = c && c.getBoundingClientRect();
      return Boolean(b && b.width > 0 && b.height > 0);
    };
    // Before the turn: the idle clip is in, fully, and the orb has left its panel.
    cy.get(`video[src*="${IDLE_SRC}"]`, {timeout: 30000}).should(($v) => {
      const v = $v[0];
      expect(v.readyState, 'the idle clip has a frame').to.be.at.least(2);
      expect(parseFloat(v.ownerDocument.defaultView.getComputedStyle(v).opacity), 'the idle clip is in')
        .to.equal(1);
      expect(orbShown(v.parentElement), 'the orb before the turn').to.equal(false);
    }).then(($v) => {
      $v[0].ownerDocument.defaultView.__cy193panel = $v[0].parentElement;
    });
    cy.get('textarea', {timeout: 30000}).first().type('tell me about rainbows{enter}', {force: true});
    cy.wait('@saidTurn', {timeout: 60000});
    cy.wait('@pageVoice', {timeout: 60000});
    // While the page says it: the orb shows in the same panel and the idle clip is not shown.
    cy.window({timeout: 15000}).should((win) => {
      const panel = win.__cy193panel;
      expect(panel && panel.isConnected, 'the media panel is still on the page').to.equal(true);
      expect(orbShown(panel), 'the voice orb shows while the page says the reply').to.equal(true);
      const clip = panel.querySelector(`video[src*="${IDLE_SRC}"]`);
      const op = clip ? parseFloat(win.getComputedStyle(clip).opacity) : 0;
      expect(op, 'the idle clip is off the panel').to.be.lessThan(1);
    });
  });
});
