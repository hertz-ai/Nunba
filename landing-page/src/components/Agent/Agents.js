import {Box} from '@mui/material';
import React, {Suspense, lazy, useCallback, useEffect, useState} from 'react';
import {useNavigate} from 'react-router-dom';
import {ToastContainer, toast} from 'react-toastify';

import 'react-toastify/dist/ReactToastify.css';
import Footer from '../footer';
import Navbar from '../navbar';
import {isPywebview} from '../Shell/NunbaTitleBar';

import './agents.css';
import {X, Search, ArrowRight, Sparkles, CloudOff} from 'lucide-react';

import AgentPoster from '../../assets/images/AgentPoster.png';
import {chatApi} from '../../services/socialApi';
import useAuthSession from '../../hooks/useAuthSession';
import {agentPath} from '../../utils/agentSlug';
import {idleLinkOf} from '../../utils/idleFace';

// Hevolve brand spectrum: the steward's six hues. Each card is tinted with one
// of these (by grid position) so the gallery reads as a spectrum rather than a
// single monochrome wash. Canonical source: hartResponsive.css (--hv-*).
const SPECTRUM = [
  ['#00E6C3', '0, 230, 195'], // teal
  ['#29C5FF', '41, 197, 255'], // cyan
  ['#3B82F6', '59, 130, 246'], // blue
  ['#9B5CFF', '155, 92, 255'], // violet
  ['#FF2E9A', '255, 46, 154'], // magenta
  ['#FFC83D', '255, 200, 61'], // amber
];

// Nunba's own layout, the one with the Nunba sidebar (every /social page sits in
// it). Loaded only in the Nunba window, so the website's /agents never fetches it.
const SocialLayout = lazy(() => import('../Social/SocialLayout'));

// The gallery panel's height in the Nunba window: the window less the room
// around the panel, so the panel ends at the window's bottom edge. Nothing is
// cut off and the window never scrolls; the grid scrolls inside the panel.
// SocialLayout's <main> pads a page by theme spacing 2 on a narrow window and 3
// from md up, and on a narrow window keeps 64px under its app bar and 72px plus
// the safe area over its bottom nav. Above the panel: in the frameless window
// NunbaTitleBar reserves the titlebar (--nunba-titlebar-h) and zeroes every
// <main>'s top padding, so the room above is the titlebar there and <main>'s
// top padding elsewhere, which is the var() fallback.
const nunbaPanelHeight = (theme) => ({
  height: {
    xs: `calc(100vh - var(--nunba-titlebar-h, ${theme.spacing(2)}) - ${theme.spacing(2)} - 64px - 72px - env(safe-area-inset-bottom, 0px))`,
    md: `calc(100vh - var(--nunba-titlebar-h, ${theme.spacing(3)}) - ${theme.spacing(3)})`,
  },
});

const Agents = ({
  isOverlay = false,
  onClose = () => {},
  onAgentSelect = () => {},
  predefinedAgents = null,
}) => {
  // The signed-in person's agents, not the anonymous list: /prompts lists a user's own
  // agents only for their user_id (live 1 Dec: 82 for the owner, the built-ins without).
  const userId = useAuthSession()?.identity?.user_id || undefined;
  const [agentsData, setAgentsData] = useState([]);
  const [loading, setLoading] = useState(true);
  const [searchQuery, setSearchQuery] = useState('');
  const [filteredAgents, setFilteredAgents] = useState([]);
  // A failed load is NOT an empty list.  Before this flag existed the catch
  // below only console.error'd, so the page rendered the same "No agents found"
  // copy for "your backend is down" and "you genuinely have zero agents" — the
  // user cannot tell those apart, and one of them is fixable by retrying.
  const [loadError, setLoadError] = useState(false);
  // In Nunba's desktop window /agents is one of Nunba's own screens (owner
  // 12-05): Nunba's layout and sidebar around it, the grid in its own scroller.
  // isPywebview() is the window test; pywebview attaches its api after a cold
  // load's first render and then fires 'pywebviewready', so it is read again
  // then, as NunbaTitleBar does.
  const [inNunbaWindow, setInNunbaWindow] = useState(isPywebview);
  useEffect(() => {
    const recheck = () => setInNunbaWindow(isPywebview());
    window.addEventListener('pywebviewready', recheck);
    return () => window.removeEventListener('pywebviewready', recheck);
  }, []);
  const nunbaScreen = inNunbaWindow && !isOverlay;

  // Lifted out of the effect so the retry CTA can re-run the exact same load
  // path.  A second inline fetch for retry would be a parallel path that drifts.
  const fetchAgents = useCallback(async () => {
    setLoadError(false);
    setLoading(true);
    try {
      if (predefinedAgents && predefinedAgents.length > 0) {
        const validAgents = predefinedAgents.filter(
          (agent) => agent.name && agent.name.trim() !== ''
        );
        setAgentsData(validAgents);
        setFilteredAgents(validAgents);
        return;
      }

      // Otherwise fetch from API
      const res = await chatApi.getPrompts(userId);
      const data = res?.prompts || res?.data?.prompts || res || [];

      // Filter out agents without a name
      const validAgents = (data || []).filter(
        (agent) => agent.name && agent.name.trim() !== ''
      );
      setAgentsData(validAgents);
      setFilteredAgents(validAgents);
    } catch (error) {
      console.error('Error fetching agents:', error);
      setLoadError(true);
      // Leave any previously-loaded list in place rather than blanking it — a
      // failed refresh should not destroy what the user can already see.
    } finally {
      setLoading(false);
    }
  }, [predefinedAgents, userId]);

  useEffect(() => {
    fetchAgents();
  }, [fetchAgents]);

  const handleSearchChange = (e) => {
    const query = e.target.value;
    setSearchQuery(query);

    const filtered = agentsData.filter((agent) =>
      agent.name.toLowerCase().includes(query.toLowerCase())
    );
    setFilteredAgents(filtered);
  };

  const skeletonCards = [0, 1, 2, 3, 4, 5, 6, 7].map((i) => (
    <SkeletonCard key={i} />
  ));

  // The Nunba screen shows its skeleton inside the panel, so the layout and
  // sidebar show while the agents load.
  if (loading && !nunbaScreen) {
    return (
      <div
        className={`agents-page agents-loading ${
          isOverlay ? 'text-white px-6 pb-8' : 'min-h-[50vh] px-4'
        }`}
      >
        <div className="agents-grid">
          {skeletonCards}
        </div>
      </div>
    );
  }

  const count = filteredAgents.length;
  const countLabel = `${count} agent${count === 1 ? '' : 's'}`;

  // The gallery panel: the title with the count, the search, and the grid in
  // its own scroller (flex-1 overflow-y-auto). One panel, two hosts: the chat
  // page's All Agents overlay shows it over the page, and /agents in the Nunba
  // window shows it inside Nunba's layout. A card in the overlay hands the agent
  // back (onAgentSelect); on the Nunba screen it opens the agent's page.
  const panel = (className) => (
    <div
      className={className}
      style={{
        background:
          'linear-gradient(180deg, rgba(20,24,32,0.98), rgba(13,17,23,0.98))',
        border: '1px solid rgba(255,255,255,0.08)',
      }}
    >
      <div
        className="flex justify-between items-center p-5"
        style={{borderBottom: '1px solid rgba(255,255,255,0.07)'}}
      >
        <div className="flex items-center gap-3">
          <h2 className="text-xl font-bold text-white">All Agents</h2>
          {!loading && (
            <span className="agents-search__count" style={{margin: 0}}>
              {countLabel}
            </span>
          )}
        </div>
        {isOverlay && (
          <button
            onClick={onClose}
            aria-label="Close"
            className="btn-feedback text-gray-400 hover:text-white rounded-full p-1.5 transition-colors"
          >
            <X className="w-6 h-6" />
          </button>
        )}
      </div>

      {/* Search Bar */}
      <div className="flex justify-center px-5 pt-4">
        <div className="agents-search">
          <Search className="agents-search__icon" />
          <input
            type="text"
            placeholder="Search agents..."
            value={searchQuery}
            onChange={handleSearchChange}
            className="agents-search__input"
          />
        </div>
      </div>

      {/* Agents Grid */}
      <div className="flex-1 overflow-y-auto px-3 pb-4">
        <div className="agents-grid">
          {loading ? (
            skeletonCards
          ) : filteredAgents.length === 0 && loadError ? (
            <LoadErrorState onRetry={fetchAgents} />
          ) : filteredAgents.length === 0 ? (
            <EmptyState query={searchQuery} />
          ) : (
            filteredAgents.map((agent, index) => (
              <AgentCard
                key={index}
                agent={agent}
                index={index}
                isOverlay={isOverlay}
                onSelect={() => onAgentSelect(agent)}
              />
            ))
          )}
        </div>
      </div>
    </div>
  );

  if (isOverlay) {
    return (
      <div
        className="agents-page fixed inset-0 w-full z-50 flex justify-center items-center overflow-y-auto"
        style={{background: 'rgba(0,0,0,0.78)', backdropFilter: 'blur(10px)'}}
      >
        {panel('rounded-3xl shadow-2xl max-h-[95vh] w-[95vw] max-w-5xl flex flex-col overflow-hidden')}
      </div>
    );
  }

  // The Nunba window: the panel fills Nunba's layout beside the sidebar. The
  // window keeps no page scroll on /agents (NunbaTitleBar FIXED_VIEWPORT_ROUTES);
  // the grid scrolls in the panel.
  if (nunbaScreen) {
    return (
      <Suspense fallback={null}>
        <SocialLayout>
          <Box className="agents-page" sx={nunbaPanelHeight}>
            {panel('rounded-3xl h-full flex flex-col overflow-hidden')}
          </Box>
        </SocialLayout>
      </Suspense>
    );
  }

  // Regular standalone view
  return (
    <>
      <div className="bg-[#212A31]">
        <Navbar />

        <div className="agents-page min-h-screen bg-[#212A31] pt-28 pb-16">
          {/* Header */}
          <header className="agents-header">
            <span className="agents-header__eyebrow">
              <Sparkles /> HART OS Agents
            </span>
            <h1 className="agents-header__title">Explore Agents</h1>
            <p className="agents-header__subtitle">
              Pick an agent trained for a specific craft and start a
              conversation. Each one learns once, then works for you.
            </p>
          </header>

          {/* Search Bar */}
          <div className="flex flex-col items-center mt-9 mb-1 px-4">
            <div className="agents-search">
              <Search className="agents-search__icon" />
              <input
                type="text"
                placeholder="Search agents..."
                value={searchQuery}
                onChange={handleSearchChange}
                className="agents-search__input"
              />
            </div>
            {count > 0 && <span className="agents-search__count">{countLabel}</span>}
          </div>

          <div className="max-w-6xl mx-auto px-2">
            <div className="agents-grid">
              {filteredAgents.length === 0 && loadError ? (
                <LoadErrorState onRetry={fetchAgents} />
              ) : filteredAgents.length === 0 ? (
                <EmptyState query={searchQuery} />
              ) : (
                filteredAgents.map((agent, index) => (
                  <AgentCard
                    key={index}
                    agent={agent}
                    index={index}
                    isOverlay={false}
                  />
                ))
              )}
            </div>
          </div>
        </div>
      </div>

      <Footer />
    </>
  );
};

const SkeletonCard = () => (
  <div className="skeleton-card" aria-hidden="true">
    <div className="skeleton-card__media shimmer" />
    <div className="skeleton-card__body">
      <div className="skeleton-line is-title shimmer" />
      <div className="skeleton-line shimmer" />
      <div className="skeleton-line is-short shimmer" />
    </div>
  </div>
);

const EmptyState = ({query = ''}) => (
  <div className="agents-empty">
    <div className="agents-empty__icon">
      <Search />
    </div>
    <p className="agents-empty__title">No agents found</p>
    <p className="agents-empty__hint">
      {query
        ? 'Nothing matches that search. Try a different term.'
        : 'No agents are available right now. Check back soon.'}
    </p>
  </div>
);

// Distinguishable sibling of EmptyState: "we could not load" is a different fact
// from "there is nothing to show", and only this one is worth retrying.  Reuses
// the agents-empty* classes so it needs no new CSS and matches the surrounding
// visual language.  role="alert" so screen readers announce the failure instead
// of leaving a silently-empty grid.
const LoadErrorState = ({onRetry}) => (
  <div className="agents-empty" role="alert">
    <div className="agents-empty__icon">
      <CloudOff />
    </div>
    <p className="agents-empty__title">Couldn&apos;t load your agents</p>
    <p className="agents-empty__hint">
      The local backend didn&apos;t respond. Your agents are still there — this is
      a connection problem, not an empty list.
    </p>
    <button type="button" className="btn-feedback agents-empty__retry" onClick={onRetry}>
      Retry
    </button>
  </div>
);

// Where does this agent's record come from (this machine, or central's list)? The card's one
// honest provenance claim; where a turn runs is decided on the server (chatbot_routes
// _resolve_agent), not by this badge or the row's `type`.
//
// The label vocabulary matches Hevolve web's card (local/peer/hive) so the two
// surfaces describe the same agent the same way. The AUTHORITY is the backend's
// `origin` field, stamped per source in chatbot_routes.get_prompts_route —
// nothing here infers provenance from field shapes.
//
// That matters because inference was the trap. Web's own isBrowsableAgent
// docstring records, from a real local dump, that all 1157 rows come back with
// `is_public` absent — so the parity plan's "port the is_public filter" would
// have been a predicate that can never fire. The fix belonged at the producer,
// which used to build the list from three labelled sections and throw the label
// away.
//
// UNKNOWN OR ABSENT origin renders NOTHING, deliberately. A default of "local"
// would assert something false about a hive agent whenever the backend is older
// than this component — and a confidently wrong provenance badge is worse than
// no badge, because the user has no way to tell it is guessing.
const ORIGIN_LABELS = {
  local: 'On your machine',
  peer: 'Peer node',
  hive: 'Hive',
};

const OriginBadge = ({origin}) => {
  const label = ORIGIN_LABELS[origin];
  if (!label) return null;
  return (
    <span className={`agent-card__origin agent-card__origin--${origin}`}>
      {label}
    </span>
  );
};

const AgentCard = ({agent, index = 0, isOverlay = false, onSelect = () => {}}) => {
  const navigate = useNavigate();
  const accent = SPECTRUM[index % SPECTRUM.length];
  // The page's one pick of the idle clip; fillers in any other shape mean no clip (#221).
  const idleLink = Array.isArray(agent.fillers) ? idleLinkOf(agent) : null;
  // #297 (owner 14 Dec: "after adding idle video the agents page is slow"): the clip is
  // loaded and played only while the card is hovered or focused.  Every card playing its
  // clip at once put up to 63 video decoders on the page on build #51.
  const [clipShown, setClipShown] = useState(false);
  const showClip = () => setClipShown(true);
  // Mouse and focus share the one flag, so each hides the clip only when the other no longer
  // holds the card (rv_ac41 F2): the mouse leaving a focused card kept nothing playing, and focus
  // moving to the card's own Talk button blurred the card and restarted its clip.  As
  // VoiceOrbPage's focusout handler reads relatedTarget.
  const hideClipOnLeave = (e) => {
    if (!e.currentTarget.contains(document.activeElement)) setClipShown(false);
  };
  const hideClipOnBlur = (e) => {
    if (!e.currentTarget.contains(e.relatedTarget)) setClipShown(false);
  };

  const handleButtonClick = () => {
    if (isOverlay) {
      onSelect(agent);
      return;
    }

    // Canonical slug — the readers slugify too, so the round trip closes.
    // agentPath adds ?id=<prompt_id>, which tells apart two agents with one name.
    navigate(agentPath(agent), {
      state: {
        agentData: agent,
      },
    });
  };

  const handleKeyDown = (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      handleButtonClick();
    }
  };

  const description =
    // `description` and `capabilities` are what a LOCAL Nunba's /prompts
    // endpoint returns; `video_text` is the cloud list's name for the same
    // thing. Checking only video_text meant every card on a local install fell
    // through to the filler line while the real description sat in the payload
    // under a different key. Verified against the running app 2026-08-19:
    // /prompts returned 7 agents with 7 distinct descriptions and the gallery
    // showed the same sentence seven times.
    agent.video_text && agent.video_text !== 'This is Static Description'
      ? agent.video_text
      : (agent.description
        || (Array.isArray(agent.capabilities) ? agent.capabilities.join(', ') : agent.capabilities)
        || agent.capability
        || agent.tagline
        || 'An AI agent ready to help. Tap to start a conversation.');

  return (
    <article
      onClick={handleButtonClick}
      onKeyDown={handleKeyDown}
      onMouseEnter={showClip}
      onMouseLeave={hideClipOnLeave}
      onFocus={showClip}
      onBlur={hideClipOnBlur}
      role="button"
      tabIndex={0}
      aria-label={`Talk to ${agent.name}`}
      className="agent-card"
      style={{'--accent': accent[0], '--accent-rgb': accent[1]}}
    >
      {/* Media */}
      <div className="agent-card__media">
        <img
          /* `avatar` is the local /prompts spelling and `image` is the
             build-time registry's. Without them all seven local agents fell
             through to AgentPoster, so the gallery rendered one stock portrait
             seven times over while each agent had its own picture in the
             payload. */
          src={agent.teacher_image_url || agent.image_url || agent.avatar || agent.image || AgentPoster}
          className="agent-card__img"
          alt={agent.name}
          loading="lazy"
        />
        {/* #221 (owner 12-08): a card plays the agent's idle clip when it has one, silent and
            looping, over its picture (shown until the clip's first frame, and if it cannot play).
            #297: only while the card is hovered or focused; the picture otherwise. */}
        {idleLink && clipShown && (
          <video
            src={idleLink}
            className="agent-card__img absolute inset-0"
            autoPlay
            loop
            muted
            playsInline
            aria-hidden="true"
          />
        )}
        <div className="agent-card__scrim" />
        <div className="agent-card__glow" />
      </div>

      {/* Content */}
      <div className="agent-card__body">
        <h3 className="agent-card__name">{agent.name}</h3>
        <OriginBadge origin={agent.origin} />
        <p className="agent-card__desc">{description}</p>

        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            handleButtonClick();
          }}
          className="btn-feedback agent-card__cta"
        >
          <span>Talk to agent</span>
          <ArrowRight />
        </button>
      </div>
    </article>
  );
};

export default Agents;
