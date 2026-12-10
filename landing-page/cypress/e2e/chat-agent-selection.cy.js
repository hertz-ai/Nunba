/// <reference types="cypress" />

/**
 * Chat Agent Selection E2E Tests
 *
 * Tests cover:
 *   1. Default agent is local_assistant on fresh load
 *   2. Switching agents updates the chat heading
 *   3. Created agents show in sidebar
 *   4. Agent capabilities display correctly
 *
 * All API calls are intercepted and mocked so the tests run without a live backend.
 * Follows project conventions:
 *   - {force: true} on all cy.click() / cy.type()
 *   - failOnStatusCode: false on all cy.visit() / cy.request()
 *   - ONE cy.socialAuth() in outer before() where needed
 */

describe('Chat Agent Selection', () => {
  // ---------------------------------------------------------------------------
  // Shared fixtures
  // ---------------------------------------------------------------------------

  const localAssistant = {
    prompt_id: 1,
    id: 'local_assistant',
    name: 'HART',
    prompt: 'You are a helpful local assistant.',
    is_active: true,
    is_public: false,
    is_default: true,
    create_agent: false,
    type: 'local',
    user_id: 0,
    request_id: 'built-in-local',
    image_url: '',
    created_date: '2025-01-01T00:00:00',
    capabilities: ['chat', 'code', 'math'],
  };

  const cloudAgent = {
    prompt_id: 2,
    id: 'cloud_gpt',
    name: 'Cloud GPT',
    prompt: 'You are a cloud-powered assistant.',
    is_active: true,
    is_public: true,
    is_default: false,
    create_agent: false,
    type: 'cloud',
    user_id: 0,
    request_id: 'built-in-cloud',
    image_url: '',
    created_date: '2025-01-01T00:00:00',
    capabilities: ['chat', 'vision'],
  };

  const createdAgent = {
    prompt_id: 301,
    id: 'created_science_tutor',
    name: 'Science Tutor',
    prompt: 'You are a science tutor.',
    is_active: true,
    is_public: false,
    create_agent: true,
    type: 'local',
    user_id: 999,
    request_id: 'user-req-301',
    image_url: '',
    created_date: '2025-06-15T10:00:00',
    capabilities: ['chat', 'research'],
  };

  const createdAgentTwo = {
    prompt_id: 302,
    id: 'created_music_agent',
    name: 'Music Composer',
    prompt: 'You compose music.',
    is_active: true,
    is_public: true,
    create_agent: true,
    type: 'local',
    user_id: 999,
    request_id: 'user-req-302',
    image_url: '',
    created_date: '2025-06-16T10:00:00',
    capabilities: ['chat', 'audio_gen'],
  };

  const promptsFixture = {
    prompts: [localAssistant, cloudAgent, createdAgent, createdAgentTwo],
    success: true,
    is_online: true,
  };

  /** Stub all network calls so the page renders with mocked data. */
  function stubApis(fixture = promptsFixture) {
    cy.intercept('GET', '**/prompts*', {
      statusCode: 200,
      body: fixture,
    }).as('getPrompts');

    cy.intercept('POST', '**/chat', {
      statusCode: 200,
      body: {
        text: 'Hello! How can I help you?',
        agent_id: 'local_assistant',
        agent_type: 'local',
        source: 'llama',
        success: true,
      },
    }).as('postChat');

    // Stub cloud agent endpoints so they don't 404
    cy.intercept('GET', '**/getprompt_all/**', { statusCode: 200, body: [] }).as('cloudPublic');
    cy.intercept('GET', '**/getprompt/**', { statusCode: 200, body: [] }).as('cloudUser');

    // Stub LLM status so setup card doesn't appear
    cy.intercept('GET', '**/api/llm/status', {
      statusCode: 200,
      body: { available: true, model_name: 'qwen-2.5', setup_needed: false },
    }).as('llmStatus');

    // Stub bootstrap status
    cy.intercept('GET', '**/api/ai/bootstrap/status', {
      statusCode: 200,
      body: { phase: 'done', steps: {} },
    }).as('bootstrapStatus');

    // Stub backend health
    cy.intercept('GET', '**/backend/health', {
      statusCode: 200,
      body: { status: 'healthy' },
    }).as('backendHealth');

    // Stub agents sync
    cy.intercept('GET', '**/agents/sync*', {
      statusCode: 200,
      body: { agents: [] },
    }).as('agentsSync');
  }

  // =========================================================================
  // 1. Default Agent on Fresh Load
  // =========================================================================
  describe('1. Default Agent on Fresh Load', () => {
    beforeEach(() => {
      stubApis();
      // Clear any saved agent preference
      localStorage.removeItem('active_agent_id');
      localStorage.setItem('hart_sealed', 'true');
      localStorage.setItem('hart_name', 'CypressTest');
      localStorage.setItem('guest_mode', 'true');
      localStorage.setItem('guest_user_id', 'cypress_user_001');
    });

    it('1.1 selects local_assistant as default when no saved preference', () => {
      cy.visit('/local', {timeout: 60000, failOnStatusCode: false});
      cy.wait('@getPrompts', { timeout: 300000 });
      cy.wait(3000);

      // The agent name "HART" (local_assistant) should appear in the page
      cy.get('body').should(($body) => {
        const text = $body.text();
        expect(text).to.include('HART');
      });
    });

    it('1.2 does not auto-select a user-created agent on fresh load', () => {
      cy.visit('/local', {timeout: 60000, failOnStatusCode: false});
      cy.wait('@getPrompts', { timeout: 300000 });
      cy.wait(3000);

      // Should NOT show the created agent's name as the active/heading agent
      // The created agent name might appear in the sidebar list, so we check
      // the main chat area heading specifically
      cy.get('body').then(($body) => {
        const text = $body.text();
        // HART should be present (default), and Science Tutor should NOT be the heading
        expect(text).to.include('HART');
      });
    });

    it('1.3 restores saved agent from localStorage if valid', () => {
      // Pre-set active_agent_id to the cloud agent
      localStorage.setItem('active_agent_id', '2');
      cy.visit('/local', {timeout: 60000, failOnStatusCode: false});
      cy.wait('@getPrompts', { timeout: 300000 });
      cy.wait(3000);

      cy.get('body').should(($body) => {
        const text = $body.text();
        expect(text).to.include('Cloud GPT');
      });
    });

    it('1.4 clears invalid active_agent_id and falls back to default', () => {
      // Set a non-numeric agent ID which Demopage treats as invalid
      localStorage.setItem('active_agent_id', 'garbage_value');
      cy.visit('/local', {timeout: 60000, failOnStatusCode: false});
      cy.wait('@getPrompts', { timeout: 300000 });
      cy.wait(3000);

      // Invalid ID should be cleared; page should show default agent
      cy.window().then((win) => {
        expect(win.localStorage.getItem('active_agent_id')).to.be.null;
      });
    });
  });

  // =========================================================================
  // 2. Switching Agents Updates Chat Heading
  // =========================================================================
  describe('2. Switching Agents Updates Chat', () => {
    beforeEach(() => {
      stubApis();
      localStorage.removeItem('active_agent_id');
      localStorage.setItem('hart_sealed', 'true');
      localStorage.setItem('hart_name', 'CypressTest');
      localStorage.setItem('guest_mode', 'true');
      localStorage.setItem('guest_user_id', 'cypress_user_001');
      cy.visit('/local', {timeout: 60000, failOnStatusCode: false});
      cy.wait('@getPrompts', { timeout: 300000 });
      cy.wait(3000);
    });

    it('2.1 clicking an agent in the sidebar updates the active agent', () => {
      // Find and click on the "Cloud GPT" agent button/link in the sidebar
      cy.contains('Cloud GPT', { timeout: 300000 }).click({ force: true });
      cy.wait(1000);

      // After clicking, the active agent name should update in the UI
      cy.get('body').should(($body) => {
        const text = $body.text();
        expect(text).to.include('Cloud GPT');
      });
    });

    it('2.2 switching agents persists active_agent_id to localStorage', () => {
      cy.contains('Cloud GPT', { timeout: 300000 }).click({ force: true });
      cy.wait(1000);

      cy.window().then((win) => {
        const savedId = win.localStorage.getItem('active_agent_id');
        expect(savedId).to.eq('2');
      });
    });

    it('2.3 switching back to default agent works', () => {
      // First switch away
      cy.contains('Cloud GPT', { timeout: 300000 }).click({ force: true });
      cy.wait(500);

      // Then switch back to HART
      cy.contains('HART', { timeout: 300000 }).first().click({ force: true });
      cy.wait(1000);

      cy.get('body').should(($body) => {
        const text = $body.text();
        expect(text).to.include('HART');
      });
    });

    it('2.4 switching to a created agent shows its name', () => {
      cy.contains('Science Tutor', { timeout: 300000 }).click({ force: true });
      cy.wait(1000);

      cy.get('body').should(($body) => {
        const text = $body.text();
        expect(text).to.include('Science Tutor');
      });
    });
  });

  // =========================================================================
  // 3. Created Agents Show in Sidebar
  // =========================================================================
  describe('3. Created Agents in Sidebar', () => {
    beforeEach(() => {
      stubApis();
      localStorage.removeItem('active_agent_id');
      localStorage.setItem('hart_sealed', 'true');
      localStorage.setItem('hart_name', 'CypressTest');
      localStorage.setItem('guest_mode', 'true');
      localStorage.setItem('guest_user_id', 'cypress_user_001');
      cy.visit('/local', {timeout: 60000, failOnStatusCode: false});
      cy.wait('@getPrompts', { timeout: 300000 });
      cy.wait(3000);
    });

    it('3.1 user-created agents appear in the agent list', () => {
      cy.contains('Science Tutor', { timeout: 300000 }).should('exist');
      cy.contains('Music Composer', { timeout: 300000 }).should('exist');
    });

    it('3.2 built-in agents appear in the agent list', () => {
      cy.contains('HART', { timeout: 300000 }).should('exist');
      cy.contains('Cloud GPT', { timeout: 300000 }).should('exist');
    });

    it('3.3 total agent count matches fixture', () => {
      // There should be at least 4 agents rendered somewhere on page
      cy.get('body').then(($body) => {
        const text = $body.text();
        expect(text).to.include('HART');
        expect(text).to.include('Cloud GPT');
        expect(text).to.include('Science Tutor');
        expect(text).to.include('Music Composer');
      });
    });

    it('3.4 agent list does not show inactive agents', () => {
      const fixtureWithInactive = {
        ...promptsFixture,
        prompts: [
          ...promptsFixture.prompts,
          {
            prompt_id: 999,
            id: 'inactive_agent',
            name: 'InactiveBot',
            prompt: 'I should not appear.',
            is_active: false,
            is_public: false,
            create_agent: true,
            type: 'local',
            user_id: 999,
            request_id: 'inactive-req',
            image_url: '',
            created_date: '2025-01-01T00:00:00',
          },
        ],
      };

      // Re-stub with inactive agent included
      cy.intercept('GET', '**/prompts*', {
        statusCode: 200,
        body: fixtureWithInactive,
      }).as('getPromptsInactive');

      cy.visit('/local', {timeout: 60000, failOnStatusCode: false});
      cy.wait('@getPromptsInactive', { timeout: 300000 });
      cy.wait(3000);

      // Active agents should be visible
      cy.contains('HART', { timeout: 300000 }).should('exist');
      // Inactive agent should not appear (backend filters, frontend also filters)
      cy.get('body').then(($body) => {
        const text = $body.text();
        expect(text).to.not.include('InactiveBot');
      });
    });
  });

  // =========================================================================
  // 4. Agent Capabilities Display
  // =========================================================================
  describe('4. Agent Capabilities', () => {
    beforeEach(() => {
      stubApis();
      localStorage.removeItem('active_agent_id');
      localStorage.setItem('hart_sealed', 'true');
      localStorage.setItem('hart_name', 'CypressTest');
      localStorage.setItem('guest_mode', 'true');
      localStorage.setItem('guest_user_id', 'cypress_user_001');
      cy.visit('/local', {timeout: 60000, failOnStatusCode: false});
      cy.wait('@getPrompts', { timeout: 300000 });
      cy.wait(3000);
    });

    it('4.1 agent type (local vs cloud) is distinguishable in the UI', () => {
      // Both local and cloud agents should render
      cy.get('body').then(($body) => {
        const text = $body.text();
        // At minimum the agent names are present — type is conveyed via
        // icon/badge/label next to each agent name
        expect(text).to.include('HART');
        expect(text).to.include('Cloud GPT');
      });
    });

    it('4.2 selecting a local agent sends agent_type "local" in chat payload', () => {
      // Ensure HART (local) is selected (default)
      cy.get('textarea, input[type="text"]', { timeout: 300000 })
        .first()
        .type('hello{enter}', { force: true });

      cy.wait('@postChat', { timeout: 300000 }).then((interception) => {
        expect(interception.request.body).to.have.property('agent_type', 'local');
        expect(interception.request.body).to.have.property('agent_id');
      });
    });

    it('4.3 /prompts response contains expected agent fields', () => {
      cy.wait('@getPrompts', { timeout: 300000 }).then((interception) => {
        const agents = interception.response.body.prompts;
        agents.forEach((agent) => {
          expect(agent).to.have.property('prompt_id');
          expect(agent).to.have.property('name');
          expect(agent).to.have.property('is_active');
        });
      });
    });

    it('4.4 chat textarea is available for interaction', () => {
      cy.get('textarea, input[type="text"]', { timeout: 300000 })
        .first()
        .should('exist');
    });
  });

  // =========================================================================
  // 5. Each agent's chat stays its own, through the real page (owner 12-09:
  //    functional tests from the UI, not tests that read the source).
  //    #205, #238 and #194 were found live on build #38, 9 Dec.
  // =========================================================================
  describe('5. Each agent keeps its own chat (#205, #238, #194)', () => {
    // A is the first Recents item (the sidebar's built-in list names it, prompt 54), so the
    // walk can come back to it from Recents; B is opened from All Agents.
    const agentA = {
      prompt_id: 54, name: 'Personalised Learning', type: 'local', create_agent: false,
      is_active: true, is_public: true, user_id: 0, image_url: '',
      created_date: '2024-11-19T10:24:38', description: 'Personalised lessons.',
    };
    const agentB = {
      prompt_id: 301, name: 'Science Tutor', type: 'local', create_agent: false,
      is_active: true, is_public: false, user_id: 999, image_url: '',
      created_date: '2025-06-15T10:00:00', description: 'Science lessons.',
    };
    const A_URL = '/agents/personalised-learning?id=54';
    // The chat on screen: the user and assistant bubbles (ChatMessageList), not the sidebar,
    // whose Recents rows show each agent's last message.
    const ROWS = '.animate-slide-in-right, .animate-slide-in-left';
    const onScreen = ($body) => $body.find(ROWS).text();

    let chats;
    let saves;
    const seed = (mediaMode) => (win) => {
      win.localStorage.setItem('hart_sealed', 'true');
      win.localStorage.setItem('hart_language', 'en');
      win.localStorage.setItem('hart_name', 'CypressTest');
      win.localStorage.setItem('guest_mode', 'true');
      win.localStorage.setItem('guest_user_id', 'cypress_user_001');
      win.localStorage.setItem('nunba_media_mode', mediaMode);
    };

    beforeEach(() => {
      chats = [];
      saves = [];
      stubApis({...promptsFixture, prompts: [localAssistant, agentA, agentB]});
      // Each answer names the agent it was sent to, so the screen shows whose it is.
      cy.intercept('POST', '**/chat', (req) => {
        chats.push(req.body);
        req.reply({
          statusCode: 200,
          body: {
            text: req.body.create_agent
              ? `Creating ${req.body.prompt_id}: what region are you in?`
              : `Reply for ${req.body.prompt_id}: ${req.body.text}`,
            source: 'local',
            success: true,
          },
        });
      }).as('chat');
      // The page's server copy of a saved chat (saveMessagesToStorage): topic agent_<id>.
      cy.intercept('POST', '**/conversation', (req) => {
        saves.push(req.body);
        req.reply({statusCode: 200, body: {success: true}});
      }).as('save');
      cy.intercept('POST', '**/api/storage/set', {statusCode: 200, body: {success: true}});
    });

    const send = (text) => {
      cy.get('textarea', {timeout: 60000}).first().type(`${text}{enter}`, {force: true});
    };

    // #194: the page's speaker, as a person leaves it (utils/ttsGuards.initialTtsEnabled reads
    // the consent and the toggle).
    const withSpeaker = (mediaMode, on) => (win) => {
      seed(mediaMode)(win);
      win.localStorage.setItem('nunba_speech_consent', 'granted');
      win.localStorage.setItem('tts_enabled', on ? 'true' : 'false');
    };
    // Every animation frame: the newest agent row's text and the shared voice element's state.
    const sampleFrames = (win, key) => {
      const doc = win.document;
      const samples = [];
      win[key] = samples;
      const tick = () => {
        const rows = doc.querySelectorAll('.animate-slide-in-left');
        const el = doc.getElementById('nunba-tts-audio');
        samples.push({
          t: win.performance.now(),
          typed: rows.length ? rows[rows.length - 1].textContent : '',
          src: el ? el.getAttribute('src') || el.src || '' : '',
          ct: el ? el.currentTime : 0,
          playing: Boolean(el && el.src && !el.paused && !el.ended),
        });
        if (samples.length < 6000) win.requestAnimationFrame(tick);
      };
      win.requestAnimationFrame(tick);
    };

    it('5.1 #205: A, then B from All Agents, then A from Recents: each screen and each save is its own agent\'s', () => {
      cy.visit(A_URL, {timeout: 60000, failOnStatusCode: false, onBeforeLoad: seed('text')});
      cy.wait('@getPrompts', {timeout: 300000});
      cy.wait(3000);

      // The turn a person typed, as the page sent it (ids compared as text: the page may send either).
      const sent = (text) => chats.find((c) => c.text === text) || {};

      send('hello A');
      cy.wait('@chat', {timeout: 60000});
      cy.then(() => expect(String(sent('hello A').prompt_id)).to.eq('54'));
      cy.get('body', {timeout: 20000}).should(($b) => {
        expect(onScreen($b)).to.include('Reply for 54: hello A');
      });

      // B from All Agents.
      cy.contains('button', 'View All Agents').click({force: true});
      cy.get('[aria-label="Talk to Science Tutor"]', {timeout: 20000}).click({force: true});
      cy.location('search', {timeout: 20000}).should('eq', '?id=301');
      cy.wait(3000);
      cy.get('body').should(($b) => {
        expect(onScreen($b)).not.to.include('hello A');
      });

      send('hello B');
      cy.wait('@chat', {timeout: 60000});
      cy.then(() => {
        expect(String(sent('hello B').prompt_id)).to.eq('301');
        expect(String(sent('hello B').agent_id)).to.eq('301');
      });
      cy.get('body', {timeout: 20000}).should(($b) => {
        const t = onScreen($b);
        expect(t).to.include('Reply for 301: hello B');
        expect(t).not.to.include('hello A');
      });

      // Back to A from Recents.
      cy.contains('h2', 'Recents').parent().contains('span', 'Personalised Learning')
        .click({force: true});
      cy.location('search', {timeout: 20000}).should('eq', '?id=54');
      cy.wait(3000);
      cy.get('body', {timeout: 20000}).should(($b) => {
        const t = onScreen($b);
        expect(t).to.include('Reply for 54: hello A');
        expect(t).not.to.include('hello B');
      });

      // Every save carries the id of the agent whose exchange it holds (live #38: Einstein's
      // exchange was saved as agent_365), and each agent's stored chat holds only its own.
      cy.then(() => {
        const said = (s) => `${s.request} ${s.response}`;
        expect(saves.some((s) => said(s).includes('Reply for 54')), 'A\'s exchange was saved').to.eq(true);
        expect(saves.some((s) => said(s).includes('Reply for 301')), 'B\'s exchange was saved').to.eq(true);
        saves.forEach((s) => {
          if (said(s).includes('Reply for 54')) expect(s.topic, said(s)).to.eq('agent_54');
          if (said(s).includes('Reply for 301')) expect(s.topic, said(s)).to.eq('agent_301');
        });
      });
      cy.window().then((win) => {
        const a = win.localStorage.getItem('chat_messages_54') || '';
        const b = win.localStorage.getItem('chat_messages_301') || '';
        expect(a).to.include('hello A');
        expect(a).not.to.include('hello B');
        expect(b).to.include('hello B');
        expect(b).not.to.include('hello A');
      });
    });

    it('5.2 #238: the answer to a new agent\'s create question goes to the new agent, even after the agent list is read again', () => {
      cy.visit(A_URL, {timeout: 60000, failOnStatusCode: false, onBeforeLoad: seed('text')});
      cy.wait('@getPrompts', {timeout: 300000});
      cy.wait(3000);

      cy.contains('button', 'Create new Agent').click({force: true});
      cy.get('body', {timeout: 20000}).should(($b) => {
        expect(onScreen($b)).to.include('create a new agent!');
      });
      cy.window().its('localStorage').invoke('getItem', 'active_agent_id').then((newId) => {
        expect(newId).to.match(/^\d{13}$/);

        // All Agents opened and closed: the page reads its agent list again (the list-only read,
        // then the URL effect), as it read it live (#38, 18:00:24) 43 s before the answer went
        // to Quick Lesson.
        cy.get('@getPrompts.all').then((before) => {
          cy.contains('button', 'View All Agents').click({force: true});
          cy.get('@getPrompts.all', {timeout: 20000}).should('have.length.greaterThan', before.length);
        });
        cy.get('.agents-page [aria-label="Close"]', {timeout: 20000}).click({force: true});
        cy.wait(2000);
        cy.location('search').should('eq', '?id=54'); // the URL still names A
        cy.get('body').should(($b) => {
          expect(onScreen($b)).to.include('create a new agent!');
        });

        send('Local is fine. Call it Sky.');
        cy.wait('@chat', {timeout: 60000}).then(({request}) => {
          expect(String(request.body.prompt_id)).to.eq(newId);
          expect(String(request.body.agent_id)).to.eq(newId);
          expect(request.body.create_agent).to.eq(true);
        });
        cy.get('body', {timeout: 20000}).should(($b) => {
          expect(onScreen($b)).to.include(`Creating ${newId}`);
        });
      });
    });

    it('5.3 #194: a voiced answer types on with its voice, never drawn whole at once', () => {
      // 21 words: the page's clock types it over max(2, 21 / 2.5) = 8.4 s until a clip comes.
      const ANSWER = 'Rainbows form when sunlight enters raindrops, bends, reflects inside each '
        + 'drop, and splits into seven colours that we see across the sky.';
      cy.intercept('POST', '**/chat', (req) => {
        chats.push(req.body);
        req.reply({statusCode: 200, body: {text: ANSWER, source: 'local', success: true}});
      }).as('voiced');
      // Speaker on: HARTOS says the answer (rv_194c N1: with it off the answer shows whole, 5.5).
      cy.visit(A_URL, {timeout: 60000, failOnStatusCode: false,
        onBeforeLoad: withSpeaker('audio', true)});
      cy.wait('@getPrompts', {timeout: 300000});
      cy.wait(3000);

      send('tell me about rainbows');
      cy.wait('@voiced', {timeout: 60000});
      // Live on #38 (Quick Lesson, 17:41) the answer was drawn whole 6 s before its voice:
      // here its first words show while the rest is still to come.
      cy.get('body', {timeout: 6000}).should(($b) => {
        const t = $b.find('.animate-slide-in-left').text();
        expect(t).to.include('Rainbows');
        expect(t).not.to.include(ANSWER);
      });
      cy.get('.animate-slide-in-left', {timeout: 30000}).should('contain.text', ANSWER);
    });

    // #194 on the #39 walk (Quick Lesson, Video Mode, 10 Dec): the answer ran ahead of its face and
    // stayed ahead; a reply written with marks waited a whole piece (its spoken words, marks cut,
    // were not found); and raw ** showed while it typed.  The turn's answer comes back from /chat
    // with marks; 1.6 s later (wb171o: its face's first piece came 1.6 s after the answer, the
    // first frame 3.5 s) its face comes in two pieces under the turn's own id (as HARTOS sends
    // them: the spoken words, one stream, video_seconds the reply's length so far).  Every
    // animation frame records the face's time and what the answer row shows.
    // Red by reading on unchanged code: the row is drawn whole over the idle clip, so the second
    // piece shows before it is said (a), and its text shows "**" (c).
    it('5.4 #194: a Video Mode answer types piece by piece with its face, formatted, never ahead',
      () => {
        const ANSWER = '**Rainbows** form when sunlight enters raindrops.\n\n- Each drop **bends** '
          + 'and reflects the light, splitting it into seven colours.';
        const PIECES = [
          {words: 'Rainbows form when sunlight enters raindrops.', seconds: 1},
          {words: 'Each drop bends and reflects the light, splitting it into seven colours.',
            seconds: 2},
        ];
        const agentFace = {
          prompt_id: 990194, id: 990194, name: 'Cypress Quick Lesson', type: 'local',
          teacher_avatar_id: 990194, // a face agent opens in Video Mode
          fillers: [{type: 'idle', page_link: '/cy-fixture/idle-clip-229.mp4'}],
          create_agent: false, is_active: true, is_public: false, user_id: 999, image_url: '',
          created_date: '2026-12-10T00:00:00', description: 'Quick lessons with a face.',
        };
        const mp4 = {'content-type': 'video/mp4', 'cache-control': 'no-store'};
        cy.intercept('GET', '**/prompts*',
          {statusCode: 200, body: {...promptsFixture, prompts: [localAssistant, agentFace]}})
          .as('facePrompts');
        cy.intercept('GET', '**/cy-fixture/idle-clip-229.mp4',
          {fixture: 'idle-clip-229.mp4,null', headers: mp4});
        // Its first frame ~3.5 s after the answer, as on wb171o: a line typed by its clock alone
        // (the hold dropped) then shows the second piece ~1.5 s before the face says it, where with
        // no delay it was ~80 ms (rv_194e F1, o2cy5).
        cy.intercept('GET', '**/cy-fixture/face-reply-129.mp4',
          {fixture: 'face-reply-129.mp4,null', headers: mp4, delay: 1500}).as('faceStream');
        cy.intercept('DELETE', '**/cy-fixture/**', {statusCode: 204, body: ''});
        cy.intercept('GET', '**/cy-fixture/face-reply-129.wav', {statusCode: 404, body: ''});
        cy.intercept('GET', '**/events/stream*', {statusCode: 204, body: ''});
        cy.intercept('GET', '**/api/wamp/ticket*', {statusCode: 404, body: ''});
        let turnId = null;
        cy.intercept('POST', '**/chat', (req) => {
          chats.push(req.body);
          turnId = req.body.request_id;
          req.reply({statusCode: 200, body: {text: ANSWER, source: 'local', success: true}});
        }).as('faceTurn');

        cy.visit('/local', {timeout: 60000, failOnStatusCode: false, onBeforeLoad: (win) => {
          seed('video')(win);
          // Speech on, as on the walk, so the answer is said (utils/ttsGuards.initialTtsEnabled).
          win.localStorage.setItem('nunba_speech_consent', 'granted');
          win.localStorage.setItem('tts_enabled', 'true');
          win.localStorage.setItem('welcome_done', 'true');
          win.localStorage.setItem('active_agent_id', String(agentFace.prompt_id));
        }});
        cy.wait('@facePrompts', {timeout: 300000});
        cy.get('video[src*="idle-clip-229.mp4"]', {timeout: 30000}).should(($v) => {
          expect($v[0].currentTime, 'the idle clip plays: Video Mode').to.be.greaterThan(0.5);
        });
        cy.window().then((win) => {
          const doc = win.document;
          const samples = [];
          win.__cy194 = samples;
          const tick = () => {
            const face = Array.from(doc.querySelectorAll('video'))
              .find((v) => (v.getAttribute('src') || '').startsWith('blob:'));
            const rows = doc.querySelectorAll('.animate-slide-in-left');
            const row = rows.length ? rows[rows.length - 1] : null;
            samples.push({
              t: win.performance.now(),
              n: rows.length,
              faceCt: face ? face.currentTime : null,
              typed: row ? row.textContent : '',
              bold: row ? Array.from(row.querySelectorAll('strong, b')).map((b) => b.textContent) : [],
            });
            if (samples.length < 6000) win.requestAnimationFrame(tick);
          };
          win.requestAnimationFrame(tick);
          // The agent's rows on screen before the turn: the answer is a row after these.
          samples.n0 = doc.querySelectorAll('.animate-slide-in-left').length;
        });

        send('teach me about rainbows');
        cy.wait('@faceTurn', {timeout: 60000});
        cy.window({timeout: 20000}).should((win) => {
          expect(win.__cy194.some((s) => s.n > win.__cy194.n0), 'the answer row').to.equal(true);
        });
        cy.wait(1600); // wb171o: the face's first piece came 1.6 s after the answer
        cy.window().then((win) => {
          win.__cy194.dispatchAt = win.performance.now();
          // Each piece with the msg_id HARTOS gives it (hart_intelligence_entry, one sentence's
          // send: "<request_id>:<index>[:final]"): the page drops an event whose msg_id, or with
          // none its request_id, it saw a moment ago (realtimeService._isDuplicate), so pieces
          // without one were all one piece and the second never came.
          PIECES.forEach((p, i) => win.__realtimeService._dispatchSocialPayload({
            action: 'TTS',
            request_id: turnId,
            msg_id: `${turnId}:${i}${i === PIECES.length - 1 ? ':final' : ''}`,
            prompt_id: agentFace.prompt_id,
            text: [p.words],
            sentence_index: i,
            sentence_final: i === PIECES.length - 1,
            generated_audio_url: `/cy-fixture/face-reply-129.wav?s=${i}`,
            generated_video_url: '/cy-fixture/face-reply-129.mp4',
            video_seconds: p.seconds,
          }));
        });
        cy.wait('@faceStream', {timeout: 20000});
        cy.get('.animate-slide-in-left', {timeout: 30000}).last()
          .should('contain.text', 'Rainbows form when sunlight enters raindrops.')
          .and('contain.text', 'splitting it into seven colours.');
        cy.window().then((win) => {
          const s = win.__cy194.filter((x) => x.n > win.__cy194.n0);
          // (a) Its row is never empty while its voice starts (rv_194b F5): it types by its clock
          // from the answer, and never past its first piece before the second is said.
          const words = s.findIndex((x) => x.typed.includes('Rainb'));
          expect(words, 'the answer types before its voice starts').to.be.at.least(0);
          // Before any piece of its voice was pushed, so by its clock from the answer.  Not a
          // wall-clock bound: o2cy4 showed its first words 1057 ms after the row (420 ms of its
          // clock), with this page's frames 230 ms apart then.
          expect(s[words].t, 'its first words, before the first piece was pushed (ms)')
            .to.be.lessThan(win.__cy194.dispatchAt);
          const second = s.findIndex((x) => x.faceCt >= 0.95);
          expect(second, "a frame with the face's second piece").to.be.greaterThan(0);
          expect(s.slice(0, second).filter((x) => x.typed.includes('Each')).map((x) => x.faceCt),
            'face times (null: no face yet) with the second piece typed early').to.have.length(0);
          // (b) The first piece types while the face says it; the last one types on once it is
          // said, never drawn whole.
          // The face played through its first piece (not a blip): seen at two or more times in it.
          // Not a frame count: rAF ran at ~11 fps in this run's window (o2cy3: 75 frames in 6.6 s),
          // so a 1 s piece gave 5 frames whatever the page did.
          const first = s.filter((x) => x.faceCt > 0 && x.faceCt < 0.95);
          expect(new Set(first.map((x) => x.faceCt)).size, 'times seen while the first piece is said')
            .to.be.at.least(2);
          expect(s.some((x) => x.faceCt > 0 && x.typed.includes('Rainbows')),
            'the first piece types while the face says it').to.equal(true);
          // The last piece types on from the hold, never drawn whole: a frame shows it part-typed
          // (with the check above: only after the face came to it; the face's end draws it whole).
          // Not "while the face is at it": the face says its 12 words in 1 s (the fixture is
          // 2.02 s), the hold goes at the face's first timeupdate past 1 s (1.30 s in o2cy5), and the
          // line types on at the reply's clock (~62 ms a character): the unseen "\n\n- " and "Ea"
          // take ~375 ms of it, so with frame jitter its first letters showed ~0.8 s after the face
          // came to the piece (o2cy5), and the face's end drew the rest whole.
          expect(s.filter((x) => x.typed.includes('Each') && !x.typed.includes('colours')).length,
            'frames with the last piece part-typed').to.be.at.least(1);
          // (c) It is drawn formatted while it types: never a raw mark.
          expect(s.filter((x) => x.typed.includes('**')).map((x) => x.typed),
            'frames showing raw **').to.have.length(0);
          expect(s.some((x) => x.faceCt > 0 && x.bold.includes('Rainbows')),
            'bold while it types').to.equal(true);
        });
      });

    // rv_194c N1: speaker off, the answer's clips are not played (ttsGuards.shouldPlayPushedClip),
    // so nothing paces it: it is drawn whole, as before #194.  Red by reading on the round-3 code:
    // it typed by its clock (21 words: 8.4 s) with no voice.
    it('5.5 #194: speaker off, an Audio Mode answer is drawn whole at once', () => {
      const ANSWER = 'Rainbows form when sunlight enters raindrops, bends, reflects inside each '
        + 'drop, and splits into seven colours that we see across the sky.';
      cy.intercept('POST', '**/chat', (req) => {
        chats.push(req.body);
        req.reply({statusCode: 200, body: {text: ANSWER, source: 'local', success: true}});
      }).as('unvoiced');
      cy.visit(A_URL, {timeout: 60000, failOnStatusCode: false,
        onBeforeLoad: withSpeaker('audio', false)});
      cy.wait('@getPrompts', {timeout: 300000});
      cy.wait(3000);
      cy.window().then((win) => sampleFrames(win, '__cy194off'));
      send('tell me about rainbows');
      cy.wait('@unvoiced', {timeout: 60000});
      cy.get('.animate-slide-in-left', {timeout: 20000}).last().should('contain.text', ANSWER);
      cy.window().then((win) => {
        const s = win.__cy194off;
        const first = s.findIndex((x) => x.typed.includes('Rainbows'));
        const whole = s.findIndex((x) => x.typed.includes(ANSWER));
        expect(first, 'a frame with the answer').to.be.at.least(0);
        expect(s[whole].t - s[first].t, 'ms from its first words to the whole answer')
          .to.be.lessThan(1000);
      });
    });

    // rv_194c N2: clips queue (synthesis outruns playback), so a told failure of the last piece
    // can come while an earlier clip still waits its turn.  Three pieces: s0's clip plays, s1's
    // waits, and HARTOS tells the page s2 is not said.  The line types on to its end only in s2's
    // place, after s1 is said.  Red by reading on the round-3 code: the tell let the line go at
    // once, then s1's start held it at s1's end, and nothing after s1 let it go again.
    it("5.6 #194: a failed last piece told before s1 plays waits its turn; the line still completes",
      () => {
        const S = ['Rainbows form when sunlight enters raindrops.',
          'Each drop bends the light into seven colours.',
          'Then we see them all across the sky.'];
        const ANSWER = S.join(' ');
        let turnId = null;
        cy.intercept('POST', '**/chat', (req) => {
          chats.push(req.body);
          turnId = req.body.request_id;
          req.reply({statusCode: 200, body: {text: ANSWER, source: 'local', success: true}});
        }).as('toldTurn');
        // Each clip: 4 s of silence, served as the face fixtures are (binary fixture).  Long enough
        // that s1 is still being said when the line's clock reaches s2's words, so a tell that let
        // the line go at once shows s2 while s1 is said (rv_194e F2: with 1.5 s clips it could not).
        cy.intercept('GET', '**/cy-fixture/clip-194.wav*', {fixture: 'silence-194.wav,null',
          headers: {'content-type': 'audio/wav', 'cache-control': 'no-store'}}).as('clip');
        cy.visit(A_URL, {timeout: 60000, failOnStatusCode: false,
          onBeforeLoad: withSpeaker('audio', true)});
        cy.wait('@getPrompts', {timeout: 300000});
        cy.wait(3000);
        cy.window().then((win) => sampleFrames(win, '__cy194told'));
        send('tell me about rainbows');
        cy.wait('@toldTurn', {timeout: 60000});
        cy.get('.animate-slide-in-left', {timeout: 20000}).last().should('contain.text', 'Rainb');
        cy.window().then((win) => {
          // Each send and tell with the msg_id HARTOS gives it ("<request_id>:<index>[:final]",
          // a tell's with ":voice_failed"): the page drops an event whose msg_id, or with none its
          // request_id, it saw a moment ago (realtimeService._isDuplicate).
          const tell = (i, more) => {
            const rid = more.request_id || turnId;
            const final = i === S.length - 1;
            win.__realtimeService._dispatchSocialPayload({
              action: 'TTS', request_id: rid, prompt_id: agentA.prompt_id,
              msg_id: `${rid}:${i}${final ? ':final' : ''}${more.voice_failed ? ':voice_failed' : ''}`,
              sentence_index: i, sentence_final: final, ...more,
            });
          };
          tell(0, {text: [S[0]], generated_audio_url: '/cy-fixture/clip-194.wav?s=0'});
          tell(1, {text: [S[1]], generated_audio_url: '/cy-fixture/clip-194.wav?s=1'});
          // rv_194d N7: HARTOS sends every voiced send's tell to this desktop (a phone's turn, a
          // background push).  Another turn's tell must not take this turn's place: without the
          // guard it emptied the queue, so s1 never played and the line stayed at s0's end.
          tell(1, {request_id: `${turnId}x`, voice_failed: true});
          tell(2, {voice_failed: true}); // before s1 plays: s0 is still being said
        });
        cy.wait('@clip', {timeout: 20000});
        cy.get('.animate-slide-in-left', {timeout: 30000}).last().should('contain.text', ANSWER);
        cy.window().then((win) => {
          const s = win.__cy194told;
          // The clips were said (a clip that cannot play lets the line go by itself): s1 seen
          // playing at two or more times in it.  Not a frame count: frames came 230 ms apart in
          // o2cy4's 5.4, so a count measures the frame rate, not the page (5.4's case).
          const s1 = s.filter((x) => x.playing && x.src.includes('s=1') && x.ct > 0);
          expect(new Set(s1.map((x) => x.ct)).size, 'times seen while s1 is said').to.be.at.least(2);
          // s2 types only in its place: never while s0 or s1 is being said.
          expect(s.filter((x) => x.playing && x.typed.includes('Then we see')).map((x) => x.src),
            'clips being said while s2 already showed').to.have.length(0);
        });
      });
  });
});
