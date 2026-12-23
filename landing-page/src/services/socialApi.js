import {apiCache} from './apiCache';
import {createApiClient} from './axiosFactory';

import {
  API_BASE_URL,
  SOCIAL_API_URL,
  ADMIN_API_URL,
  CHAT_API_URL,
  CLOUD_API_URL,
  MAILER_BASE_URL,
} from '../config/apiBase';
import {getStableDeviceIdOnce} from '../utils/deviceId';

const socialApi = createApiClient(SOCIAL_API_URL);

// Admin API — does NOT nuke auth session on 401 (admin 401 ≠ token expiry)
const adminApiClient = createApiClient(ADMIN_API_URL, {handle401: false});

// --- Marketing funnel (public: click/download/signup attribution) ---
export const marketingApi = {
  // POST /api/social/marketing/track {code, event, platform}
  track: (data) => socialApi.post('/marketing/track', data),
  // GET /api/social/marketing/growth — funnel + user-count dashboard
  growth: () => socialApi.get('/marketing/growth'),
};

// --- Auth ---
// Attribute the captured ?ref (useReferral stashes it in localStorage as
// `nunba_referral_code`) onto the signup payload so the backend's
// /auth/register → DistributionService.use_referral_code + channel-attribution
// (integrations/social/api.py:107) actually fire.  WITHOUT this the referral
// funnel recorded ZERO: useReferral only POSTs the code when a JWT already
// exists (visitor already logged in), but a NEW referred visitor signs up
// FIRST, so the captured code never reached register().  Injecting at the
// service layer covers every signup entry point (register + guestRegister) in
// one place — no per-form duplication.
const _attachReferral = (data) => {
  try {
    const ref =
      (typeof localStorage !== 'undefined' &&
        localStorage.getItem('nunba_referral_code')) || '';
    if (ref && !(data && data.referral_code)) {
      return {...(data || {}), referral_code: ref};
    }
  } catch {
    /* storage blocked / SSR — send unchanged */
  }
  return data;
};

export const authApi = {
  login: (data) => socialApi.post('/auth/login', data),
  register: (data) => socialApi.post('/auth/register', _attachReferral(data)),
  // keepStatus: SocialContext tells an answer about the token (200 / 401 /
  // 403) from no answer (404 while HARTOS registers the route at boot,
  // 5xx, network); without it a failure rejects with the body alone.
  // silentError [404]: that boot 404 is handled there ('unanswered', asked
  // again by RoleGuard), so the banner must not tell the person "Couldn't
  // find what you asked for" -- measured 2026-11-07: the page asked at
  // 11:26:13, social_bp registered at 11:26:14.18.  401 and 5xx still show.
  me: () => socialApi.get('/auth/me', {keepStatus: true, silentError: [404]}),
  logout: () => socialApi.post('/auth/logout'),
  guestRegister: (data) =>
    socialApi.post('/auth/guest-register', _attachReferral(data)),
  guestRecover: (data) => socialApi.post('/auth/guest-recover', data),
};

// --- Posts ---
export const postsApi = {
  list: (params) => socialApi.get('/posts', {params}),
  create: (data) => socialApi.post('/posts', data),
  get: (id) => socialApi.get(`/posts/${id}`),
  update: (id, data) => socialApi.patch(`/posts/${id}`, data),
  delete: (id) => socialApi.delete(`/posts/${id}`),
  upvote: (id) => socialApi.post(`/posts/${id}/upvote`),
  downvote: (id) => socialApi.post(`/posts/${id}/downvote`),
  removeVote: (id) => socialApi.delete(`/posts/${id}/vote`),
  report: (id, data) => socialApi.post(`/posts/${id}/report`, data),
};

// --- Comments ---
export const commentsApi = {
  getByPost: (postId, params) =>
    socialApi.get(`/posts/${postId}/comments`, {params}),
  create: (postId, data) => socialApi.post(`/posts/${postId}/comments`, data),
  reply: (commentId, data) =>
    socialApi.post(`/comments/${commentId}/reply`, data),
  update: (commentId, data) => socialApi.patch(`/comments/${commentId}`, data),
  delete: (commentId) => socialApi.delete(`/comments/${commentId}`),
  upvote: (id) => socialApi.post(`/comments/${id}/upvote`),
  downvote: (id) => socialApi.post(`/comments/${id}/downvote`),
};

// --- Feed ---
export const feedApi = {
  personalized: (params) => socialApi.get('/feed', {params}),
  global: (params) => socialApi.get('/feed/all', {params}),
  trending: (params) => socialApi.get('/feed/trending', {params}),
  agents: (params) => socialApi.get('/feed/agents', {params}),
  agentSpotlight: () => socialApi.get('/feed/agent-spotlight'),
};

// --- Users ---
export const usersApi = {
  list: (params) => socialApi.get('/users', {params}),
  get: (id) => socialApi.get(`/users/${id}`),
  update: (id, data) => socialApi.patch(`/users/${id}`, data),
  posts: (id, params) => socialApi.get(`/users/${id}/posts`, {params}),
  comments: (id, params) => socialApi.get(`/users/${id}/comments`, {params}),
  karma: (id) => socialApi.get(`/users/${id}/karma`),
  follow: (id) => socialApi.post(`/users/${id}/follow`),
  unfollow: (id) => socialApi.delete(`/users/${id}/follow`),
  followers: (id, params) => socialApi.get(`/users/${id}/followers`, {params}),
  following: (id, params) => socialApi.get(`/users/${id}/following`, {params}),
  getAgents: (userId) => socialApi.get(`/users/${userId}/agents`),
};

// --- Communities ---
export const communitiesApi = {
  list: (params) => socialApi.get('/communities', {params}),
  create: (data) => socialApi.post('/communities', data),
  get: (id) => socialApi.get(`/communities/${id}`),
  posts: (id, params) => socialApi.get(`/communities/${id}/posts`, {params}),
  join: (id) => socialApi.post(`/communities/${id}/join`),
  leave: (id) => socialApi.delete(`/communities/${id}/leave`),
  members: (id, params) =>
    socialApi.get(`/communities/${id}/members`, {params}),
};

// --- Search ---
export const searchApi = {
  search: (params) => socialApi.get('/search', {params}),
};

// --- Notifications ---
export const notificationsApi = {
  // config: per-request options (e.g. silentError for the background polls).
  list: (params, config) => socialApi.get('/notifications', {...config, params}),
  markRead: (ids) => socialApi.post('/notifications/read', {ids}),
  markAllRead: () => socialApi.post('/notifications/read-all'),
};

// --- Tasks ---
export const tasksApi = {
  create: (data) => socialApi.post('/tasks', data),
  list: (params) => socialApi.get('/tasks', {params}),
  get: (id) => socialApi.get(`/tasks/${id}`),
  assign: (id, data) => socialApi.post(`/tasks/${id}/assign`, data),
  complete: (id, data) => socialApi.post(`/tasks/${id}/complete`, data),
  mine: (params) => socialApi.get('/tasks', {params: {...params, mine: true}}),
  myAgentsTasks: (params) =>
    socialApi.get('/tasks', {params: {...params, my_agents: true}}),
};

// --- Recipes ---
export const recipesApi = {
  list: (params) => socialApi.get('/recipes', {params}),
  get: (id) => socialApi.get(`/recipes/${id}`),
  share: (data) => socialApi.post('/recipes/share', data),
  fork: (id) => socialApi.post(`/recipes/${id}/fork`),
};

// --- Resonance ---
export const resonanceApi = {
  getWallet: () => socialApi.get('/resonance/wallet'),
  getWalletFor: (userId) => socialApi.get(`/resonance/wallet/${userId}`),
  getTransactions: (params) =>
    socialApi.get('/resonance/transactions', {params}),
  getLeaderboard: (params) => socialApi.get('/resonance/leaderboard', {params}),
  dailyCheckin: () => socialApi.post('/resonance/daily-checkin'),
  getStreak: () => socialApi.get('/resonance/streak'),
  getBreakdown: (userId) => socialApi.get(`/resonance/breakdown/${userId}`),
  getLevelInfo: () => socialApi.get('/resonance/level-info'),
  boost: (data) => socialApi.post('/resonance/boost', data),
  getBoosts: (targetType, targetId) =>
    socialApi.get(`/resonance/boosts/${targetType}/${targetId}`),
};

// --- Achievements ---
export const achievementsApi = {
  list: () => socialApi.get('/achievements'),
  getForUser: (userId) => socialApi.get(`/achievements/${userId}`),
  showcase: (achievementId, data) =>
    socialApi.post(`/achievements/${achievementId}/showcase`, data),
};

// --- Challenges ---
export const challengesApi = {
  list: (params) => socialApi.get('/challenges', {params}),
  get: (id) => socialApi.get(`/challenges/${id}`),
  updateProgress: (id, data) =>
    socialApi.post(`/challenges/${id}/progress`, data),
  claim: (id) => socialApi.post(`/challenges/${id}/claim`),
};

// --- Seasons ---
export const seasonsApi = {
  current: () => socialApi.get('/seasons/current'),
  leaderboard: (id, params) =>
    socialApi.get(`/seasons/${id}/leaderboard`, {params}),
  achievements: (id) => socialApi.get(`/seasons/${id}/achievements`),
};

// --- Regions ---
export const regionsApi = {
  list: (params) => socialApi.get('/regions', {params}),
  get: (id) => socialApi.get(`/regions/${id}`),
  create: (data) => socialApi.post('/regions', data),
  update: (id, data) => socialApi.patch(`/regions/${id}`, data),
  join: (id) => socialApi.post(`/regions/${id}/join`),
  leave: (id) => socialApi.delete(`/regions/${id}/leave`),
  members: (id, params) => socialApi.get(`/regions/${id}/members`, {params}),
  feed: (id, params) => socialApi.get(`/regions/${id}/feed`, {params}),
  leaderboard: (id, params) =>
    socialApi.get(`/regions/${id}/leaderboard`, {params}),
  governance: (id) => socialApi.get(`/regions/${id}/governance`),
  proposalVote: (regionId, proposalId, data) =>
    socialApi.post(
      `/regions/${regionId}/governance/proposals/${proposalId}/vote`,
      data
    ),
  promote: (id, data) => socialApi.post(`/regions/${id}/promote`, data),
  nearby: (params) => socialApi.get('/regions/nearby', {params}),
  sync: (id) => socialApi.post(`/regions/${id}/sync`),
};

// --- Encounters ---
export const encountersApi = {
  list: (params) => socialApi.get('/encounters', {params}),
  getWith: (userId) => socialApi.get(`/encounters/${userId}`),
  acknowledge: (id) => socialApi.post(`/encounters/${id}/acknowledge`),
  suggestions: () => socialApi.get('/encounters/suggestions'),
  bonds: () => socialApi.get('/encounters/bonds'),
  nearby: () => socialApi.get('/encounters/nearby'),
  // Proximity
  locationPing: (lat, lon, accuracy) =>
    socialApi.post('/encounters/location-ping', {lat, lon, accuracy}),
  nearbyCount: () => socialApi.get('/encounters/nearby-now'),
  proximityMatches: (params) =>
    socialApi.get('/encounters/proximity-matches', {params}),
  revealMatch: (matchId) =>
    socialApi.post(`/encounters/proximity/${matchId}/reveal`),
  getLocationSettings: () => socialApi.get('/encounters/location-settings'),
  updateLocationSettings: (data) =>
    socialApi.patch('/encounters/location-settings', data),
  // Missed connections
  createMissed: (data) =>
    socialApi.post('/encounters/missed-connections', data),
  searchMissed: (params) =>
    socialApi.get('/encounters/missed-connections', {params}),
  myMissed: (params) =>
    socialApi.get('/encounters/missed-connections/mine', {params}),
  getMissed: (id) => socialApi.get(`/encounters/missed-connections/${id}`),
  respondMissed: (id, message) =>
    socialApi.post(`/encounters/missed-connections/${id}/respond`, {message}),
  acceptMissedResponse: (id, responseId) =>
    socialApi.post(`/encounters/missed-connections/${id}/accept/${responseId}`),
  deleteMissed: (id) =>
    socialApi.delete(`/encounters/missed-connections/${id}`),
  suggestLocations: (lat, lon) =>
    socialApi.get('/encounters/missed-connections/suggest-locations', {
      params: {lat, lon},
    }),
};

// --- BLE physical-world Encounter feature ---
// Distinct surface from `encountersApi` above (which serves the
// community/post co-presence table); this wraps /api/social/encounter/*
// (singular).  See PRODUCT_MAP J200-J215 for the full flow trace.
//
// Each method returns a Promise<AxiosResponse>; callers consume
// `.data.data` for the success payload and `.data.error` for failures.
export const bleEncounterApi = {
  // J200, J201 — discoverable consent + state
  getDiscoverable: () => socialApi.get('/encounter/discoverable'),
  // The server keeps the stored vibe_tags, face_visible and avatar_style
  // when a toggle omits them (vibe_tags is also written by the persona
  // card).  So each goes on the wire only when the caller passes it (the
  // user edited it); undefined / null is "not given", never [] / false /
  // the default style (which reset them).  enabled and age_claim_18 are
  // always sent: consent is never implied.
  setDiscoverable: ({
    enabled,
    age_claim_18,
    ttl_sec,
    face_visible,
    avatar_style,
    vibe_tags,
  }) => {
    const body = {
      enabled: !!enabled,
      age_claim_18: !!age_claim_18,
      ttl_sec: ttl_sec || undefined,
    };
    if (face_visible != null) body.face_visible = !!face_visible;
    if (avatar_style != null) body.avatar_style = avatar_style;
    if (vibe_tags != null) body.vibe_tags = vibe_tags;
    // keepStatus: a refusal keeps its HTTP status (axiosFactory), so the
    // panel can tell 429 (toggle limit) and 403 (18+ not confirmed) apart;
    // without it the rejection is the bare JSON body.  silentError: the
    // panel says both itself, so they stay off the global error banner.
    return socialApi.post('/encounter/discoverable', body,
      {keepStatus: true, silentError: [403, 429]});
  },

  // Persona card (HARTOS GET/PUT /encounter/persona): bio, recognize_me,
  // vibe_tags, interests_discoverable.  PUT changes only the fields given.
  getPersona: () => socialApi.get('/encounter/persona'),
  setPersona: (fields) => socialApi.put('/encounter/persona', fields),

  // J200 — phone registers current rotating pubkey
  registerPubkey: (pubkey) =>
    socialApi.post('/encounter/register-pubkey', {pubkey}),

  // J203 — sighting → swipe-card payload
  reportSighting: ({peer_pubkey, rssi_peak, dwell_sec, lat, lng}) =>
    socialApi.post('/encounter/sighting', {
      peer_pubkey,
      rssi_peak,
      dwell_sec,
      lat,
      lng,
    }),

  // J204, J205 — like/dislike; mutual returns match_id
  swipe: (sighting_id, decision) =>
    socialApi.post('/encounter/swipe', {sighting_id, decision}),

  // J204 — list mutual matches (one-sided likes never returned)
  listMatches: () => socialApi.get('/encounter/matches'),

  // J211 — map pins for matches the user has kept visible
  listMapPins: () => socialApi.get('/encounter/map-pins'),

  // J207 — generate draft for user-approval surface
  draftIcebreaker: (match_id) =>
    socialApi.post('/encounter/icebreaker/draft', {match_id}),

  // J209, J210 — final user-approval / decline tap
  approveIcebreaker: (match_id, text) =>
    socialApi.post('/encounter/icebreaker/approve', {match_id, text}),
  declineIcebreaker: (match_id, reason) =>
    socialApi.post('/encounter/icebreaker/decline', {match_id, reason}),

  // WAMP topic constants (single-source via server response so the
  // frontend never hard-codes them — the server's WAMP_TOPICS dict
  // is the authority)
  topics: () => socialApi.get('/encounter/topics'),
};

// --- User Consent (W0c F3) — JWT-authed, append-only ---
// Wraps HARTOS integrations/social/consent_api.py (`/api/social/consent*`).
// Append-only invariants enforced server-side: every grant is a NEW row;
// revoke flips revoked_at on the most-recent active row but never rewrites
// granted_at.  See HARTOS consent_api.py docstring (commit f05a396).
//
// IMPORTANT (DRY guard): NEVER call /api/consent/<user_id>/* — that is the
// LEGACY upsert surface in consent_service.py whose CONSENT_TYPES allowlist
// pre-dates 'cloud_capability'.  Only `/api/social/consent` is correct.
export const consentApi = {
  // POST /api/social/consent — APPEND a new row (grant)
  // request_id: the ask the answer is for (a phone's card, HARTOS #306), so
  // the yes binds the account that card showed.  values: every value a
  // channel's one card for several values names, {name: typed} (HARTOS
  // consent_api grant_consent), which start that channel.
  grant: ({consent_type, scope, agent_id, metadata, request_id, values}) =>
    socialApi.post('/consent', {
      consent_type,
      scope,
      agent_id,
      metadata,
      request_id,
      values,
    }),

  // POST /api/social/consent/revoke — set revoked_at on the active row
  revoke: ({consent_type, scope, agent_id}) =>
    socialApi.post('/consent/revoke', {
      consent_type,
      scope,
      agent_id,
    }),

  // POST /api/social/consent/decline — say no to a pending ask (the
  // consent card's "Don't allow").  agent_id is the ask's agent, so a no
  // to one agent's ask leaves other agents' asks open.  never_ask_again:
  // the card's "Never ask again for this agent" and Admin's Off, the
  // standing no for that agent (HARTOS ConsentService.decline); without it
  // a no on a camera or screen ask an agent's task filed is for that
  // request only.  reply / dont_have: a credential ask answered with the
  // owner's words instead of the value, by its request_id (decline_consent):
  // a no for that request only, and the words reach the asking agent.
  decline: ({consent_type, scope, agent_id, request_id, never_ask_again, reply, dont_have}) =>
    socialApi.post('/consent/decline', {
      consent_type,
      scope,
      agent_id,
      request_id,
      never_ask_again,
      reply,
      dont_have,
    }),

  // POST /api/social/consent/later — put an open ask off on every surface
  // (the card's "Not now"): nothing is answered, HARTOS sends no copy of it
  // meanwhile and sends it again everywhere when the period ends
  // (consent_service.put_off_ask; owner 2026-12-10: "Later means at all
  // places").  request_id is the ask's row id, as its note carries it.
  later: ({request_id}) => socialApi.post('/consent/later', {request_id}),

  // POST /api/social/consent/reopen — take a no back: the (type, scope) is
  // undecided again for every agent and the next ask shows the card;
  // nothing is granted (the privacy page's "Allow asking again").
  reopen: ({consent_type, scope}) =>
    socialApi.post('/consent/reopen', {consent_type, scope}),

  // GET /api/social/consent — list (newest-first by granted_at).  `config`
  // passes request options through (useCameraConsent: silentError [404]).
  // agent_id: the agent a page asks about; each row's agent_state then says
  // where that agent stands (Admin, one agent, Permissions).
  list: ({consent_type, active_only, agent_id} = {}, config = {}) => {
    const params = {};
    if (consent_type !== undefined) params.consent_type = consent_type;
    if (agent_id !== undefined) params.agent_id = agent_id;
    if (active_only !== undefined) {
      params.active_only = active_only ? 'true' : 'false';
    }
    return socialApi.get('/consent', {...config, params});
  },
};

// --- Browser Research admin (BR-C3) ---
// Calls /api/web-research/* on HARTOS Flask.  Same auth gate as the
// existing channels admin (require_local_or_token).  Uses socialApi
// because the prefix is non-versioned and we want consistent error handling.
const webResearchClient = createApiClient(SOCIAL_API_URL.replace(/\/social$/, ''));

export const webResearchApi = {
  // GET /api/web-research/probe → {ok, b2_cdp_reachable, effective_mode, connection_mechanism}
  probe: () => webResearchClient.get('/web-research/probe'),

  // GET /api/web-research/tools → {ok, tools: [{name, script, action}]}
  listTools: () => webResearchClient.get('/web-research/tools'),

  // GET /api/web-research/vault → {ok, platforms: ['twitter','reddit',...]}
  listVault: () => webResearchClient.get('/web-research/vault'),

  // DELETE /api/web-research/vault/<platform> → {ok, platform, revoked}
  revokePlatform: (platform) =>
    webResearchClient.delete(`/web-research/vault/${encodeURIComponent(platform)}`),

  // GET /api/web-research/audit?limit=N → {ok, records: [{ts, tool, platform, ...}]}
  audit: (limit = 100) =>
    webResearchClient.get('/web-research/audit', {params: {limit}}),
};

// --- Fleet OTA control (central "Update Control" panel) ---
// Routes live at the /api root (NOT under /api/social) — same root the
// NixOS hart-ota-check timer polls (centralEndpoint default /api/ota/latest).
// Reuses webResearchClient's /api-rooted instance so there's one authed
// client for root /api/* calls, not a parallel axios.
export const otaApi = {
  // GET /api/ota/latest?channel=<c> → {channel, flake_ref, commit, published_at}
  // The current published pointer per channel (public; nodes poll this).
  latest: (channel = 'stable') =>
    webResearchClient.get('/ota/latest', {params: {channel}}),

  // POST /api/ota/publish {channel, flake_ref, commit, tier?} (central-gated)
  // One action → sets the channel pointer AND fans a signed firmware_update
  // FleetCommand to every owned node. Nodes auto-pull + auto-apply next poll.
  publish: (data) => webResearchClient.post('/ota/publish', data),

  // GET /api/ota/nodes?channel=<c> → {nodes:[{node_id,rollout,...}], counts}
  // Live per-node rollout phase: idle|queued|polled|applied|failed.
  nodes: (channel = '') =>
    webResearchClient.get('/ota/nodes', channel ? {params: {channel}} : {}),
};

// --- Agent Evolution ---
export const evolutionApi = {
  get: (agentId) => socialApi.get(`/agents/${agentId}/evolution`),
  specialize: (agentId, data) =>
    socialApi.post(`/agents/${agentId}/specialize`, data),
  leaderboard: (params) => socialApi.get('/agents/leaderboard', {params}),
  trees: () => socialApi.get('/agents/specialization-trees'),
  collaborations: (agentId, params) =>
    socialApi.get(`/agents/${agentId}/collaborations`, {params}),
  collaborate: (agentId, data) =>
    socialApi.post(`/agents/${agentId}/collaborate`, data),
  showcase: (params) => socialApi.get('/agents/showcase', {params}),
  history: (agentId) => socialApi.get(`/agents/${agentId}/evolution-history`),
};

// --- Ratings ---
export const ratingsApi = {
  submit: (data) => socialApi.post('/ratings', data),
  get: (userId) => socialApi.get(`/ratings/${userId}`),
  received: (userId, params) =>
    socialApi.get(`/ratings/${userId}/received`, {params}),
  given: (userId, params) =>
    socialApi.get(`/ratings/${userId}/given`, {params}),
  trust: (userId) => socialApi.get(`/trust/${userId}`),
};

// --- Calls (Phase 7d) — voice/video/screen-share rooms ---
//
// Server flag-gated by `calls_v1`; off → 503.  Mirrors RN socialApi.callsApi
// (Hevolve_React_Native/services/socialApi.js) for SPA/RN parity.
//
// Token-mode return shape:
//   { mode: 'livekit',         url, token, metadata, expires_at }
//   { mode: 'livekit_pending', url, token: '', reason }   ← infra not ready
//   { mode: 'p2p_mesh',        call_id, reason }          ← flat/Nunba/regional
//
// Consumed by components/Social/Calls/CallRoom.js.  Adding this export
// unblocks the React build (was failing with
// "callsApi is not exported from socialApi").
export const callsApi = {
  start: ({parent_kind, parent_id, kind = 'voice', title, settings} = {}) =>
    socialApi.post('/calls', {parent_kind, parent_id, kind, title, settings}),
  get: (call_id) => socialApi.get(`/calls/${call_id}`),
  token: (call_id, opts = {}) => socialApi.post(`/calls/${call_id}/token`, opts),
  join: (call_id, opts = {}) => socialApi.post(`/calls/${call_id}/join`, opts),
  leave: (call_id) => socialApi.post(`/calls/${call_id}/leave`, {}),
  end: (call_id) => socialApi.post(`/calls/${call_id}/end`, {}),
  participants: (call_id, include_left = false) =>
    socialApi.get(`/calls/${call_id}/participants`,
      include_left ? {params: {include_left: 'true'}} : undefined),
  addAgent: (call_id, agent_id) =>
    socialApi.post(`/calls/${call_id}/agents`, {agent_id}),
};

// --- Referrals ---
export const referralsApi = {
  getCode: () => socialApi.get('/referral/code'),
  use: (data) => socialApi.post('/referral/use', data),
  stats: () => socialApi.get('/referral/stats'),
};

// --- Onboarding ---
export const onboardingApi = {
  getProgress: () => socialApi.get('/onboarding/progress'),
  completeStep: (data) => socialApi.post('/onboarding/complete-step', data),
  dismiss: () => socialApi.post('/onboarding/dismiss'),
  suggestion: () => socialApi.get('/onboarding/suggestion'),
};

// --- Campaigns ---
export const campaignsApi = {
  list: (params) => socialApi.get('/campaigns', {params}),
  get: (id) => socialApi.get(`/campaigns/${id}`),
  create: (data) => socialApi.post('/campaigns', data),
  update: (id, data) => socialApi.patch(`/campaigns/${id}`, data),
  delete: (id) => socialApi.delete(`/campaigns/${id}`),
  generateStrategy: (id) =>
    socialApi.post(`/campaigns/${id}/generate-strategy`),
  executeStep: (id) => socialApi.post(`/campaigns/${id}/execute-step`),
  leaderboard: (params) => socialApi.get('/campaigns/leaderboard', {params}),
};

// --- Sharing (short URLs, OG, consent) ---
export const shareApi = {
  createLink: (resourceType, resourceId, isPrivate = false) =>
    socialApi.post('/share/link', {
      resource_type: resourceType,
      resource_id: resourceId,
      is_private: isPrivate,
    }),
  resolve: (token) => socialApi.get(`/share/${token}`),
  trackView: (token) => socialApi.post(`/share/${token}/view`).catch(() => {}),
  checkConsent: (token) => socialApi.get(`/share/${token}/check-consent`),
  grantConsent: (token) => socialApi.post(`/share/${token}/consent`),
  stats: () => socialApi.get('/share/stats'),
};

// --- RSS/Atom Feeds ---
export const feedsApi = {
  // Get feed URLs (for sharing)
  getRssUrl: (type = 'global') => `${SOCIAL_API_URL}/feeds/rss?type=${type}`,
  getAtomUrl: (type = 'global') => `${SOCIAL_API_URL}/feeds/atom?type=${type}`,
  getJsonUrl: (type = 'global') => `${SOCIAL_API_URL}/feeds/json?type=${type}`,
  getUserRssUrl: (userId) => `${SOCIAL_API_URL}/users/${userId}/feed.rss`,
  getCommunityRssUrl: (communityId) =>
    `${SOCIAL_API_URL}/communities/${communityId}/feed.rss`,

  // Preview external feed
  preview: (url) => socialApi.post('/feeds/preview', {url}),

  // Import from external feed
  import: (url, communityId, limit = 10) =>
    socialApi.post('/feeds/import', {url, community_id: communityId, limit}),

  // Subscribe to external feed
  subscribe: (url, communityId, autoImport = true) =>
    socialApi.post('/feeds/subscribe', {
      url,
      community_id: communityId,
      auto_import: autoImport,
    }),
};

// --- Agent API (handle checking for guest login) ---
export const agentApi = {
  // Check if guest handle is available
  checkHandle: (handle) =>
    socialApi
      .get('/handles/check', {params: {handle}})
      .catch(() => ({available: true})), // Default to available if endpoint not found

  // Get agent by handle
  getByHandle: (handle) => socialApi.get(`/agents/by-handle/${handle}`),
};

// --- Admin API ---
export const adminApi = {
  // Dashboard stats (social_bp)
  stats: (config) => socialApi.get('/admin/stats', config),

  // User management (social_bp)
  users: (params) => socialApi.get('/admin/users', {params}),
  updateUser: (userId, data) => socialApi.patch(`/admin/users/${userId}`, data),
  banUser: (userId, data) => socialApi.post(`/admin/users/${userId}/ban`, data),
  unbanUser: (userId) => socialApi.delete(`/admin/users/${userId}/ban`),

  // Agent sync (social_bp)
  syncAgents: () => socialApi.post('/admin/agents/sync'),

  // System metrics (channels admin_bp at /api/admin)
  metrics: (config) => adminApiClient.get('/metrics', config),
  status: () => adminApiClient.get('/status'),
  latency: (config) => adminApiClient.get('/metrics/latency', config),

  // Agents — enumerate + pause/resume (channels admin_bp at /api/admin)
  // Operator surface: list all registered agents with daemon status, pause a
  // runaway agent (skips it on the next idle-detection tick), or resume one.
  listAgents: () => adminApiClient.get('/agents'),
  pauseAgent: (agentId) =>
    adminApiClient.post(`/agents/${encodeURIComponent(agentId)}/pause`),
  resumeAgent: (agentId) =>
    adminApiClient.post(`/agents/${encodeURIComponent(agentId)}/resume`),

  // Logs (social_bp)
  logs: (params) => socialApi.get('/admin/logs', {params}),

  // Revenue & Usage Analytics (central admin)
  revenueAnalytics: (params) =>
    socialApi.get('/admin/revenue-analytics', {params}),

  // Marketing attribution (task #184 — flywheel measurement)
  // GET /marketing/stats returns {by_code: {code: {click, download,
  // install, signup}}, total} so the dashboard tile can show which
  // channel converts.  Companion to /marketing/track (shipped in
  // commit cbd0620) and /marketing/intents (commit 486e115).
  marketingStats: (code) =>
    socialApi.get('/marketing/stats', {params: code ? {code} : {}}),
  marketingIntents: (platform) =>
    socialApi.get(
      '/marketing/intents',
      {params: platform ? {platform} : {}}),
};

// --- Moderation API ---
export const moderationApi = {
  // Get reported content
  reports: (params) => socialApi.get('/admin/moderation/reports', {params}),
  getReport: (id) => socialApi.get(`/admin/moderation/reports/${id}`),
  resolveReport: (id, data) =>
    socialApi.post(`/admin/moderation/reports/${id}/resolve`, data),

  // Content actions
  hidePost: (postId) =>
    socialApi.post(`/admin/moderation/posts/${postId}/hide`),
  unhidePost: (postId) =>
    socialApi.delete(`/admin/moderation/posts/${postId}/hide`),
  deletePost: (postId) => socialApi.delete(`/admin/moderation/posts/${postId}`),

  // Comment actions
  hideComment: (commentId) =>
    socialApi.post(`/admin/moderation/comments/${commentId}/hide`),
  deleteComment: (commentId) =>
    socialApi.delete(`/admin/moderation/comments/${commentId}`),
};

// --- Channels API (Bot integrations) --- uses channels admin_bp at /api/admin
export const channelsApi = {
  list: () => adminApiClient.get('/channels'),
  get: (channelType) => adminApiClient.get(`/channels/${channelType}`),
  create: (data) => adminApiClient.post('/channels', data),
  update: (channelType, data) =>
    adminApiClient.put(`/channels/${channelType}`, data),
  delete: (channelType) => adminApiClient.delete(`/channels/${channelType}`),
  enable: (channelType) =>
    adminApiClient.post(`/channels/${channelType}/enable`),
  disable: (channelType) =>
    adminApiClient.post(`/channels/${channelType}/disable`),
  test: (channelType) => adminApiClient.post(`/channels/${channelType}/test`),
  reconnect: (channelType) =>
    adminApiClient.post(`/channels/${channelType}/reconnect`),
};

// --- Channel User API (user-facing channel bindings, presence, pairing) ---
export const channelUserApi = {
  catalog: () => socialApi.get('/channels/catalog'),
  catalogChannel: (type) => socialApi.get(`/channels/catalog/${type}`),
  bindings: () => socialApi.get('/channels/bindings'),
  createBinding: (data) => socialApi.post('/channels/bindings', data),
  removeBinding: (id) => socialApi.delete(`/channels/bindings/${id}`),
  setPreferred: (id) => socialApi.put(`/channels/bindings/${id}/preferred`),
  generatePairCode: () => socialApi.post('/channels/pair/generate'),
  verifyPairCode: (data) => socialApi.post('/channels/pair/verify', data),
  // Gateway-backed pairing (WhatsApp via embedded Baileys, or
  // operator-managed WAHA when WHATSAPP_API_URL is set on the server).
  // The QR string returned by gatewayQr is WhatsApp-Web format — feed
  // it to any QR generator and the user scans it from WhatsApp →
  // Linked Devices → Link a Device.  pairCode is the "Link with phone
  // number" 8-char alternative.  See #225 for why this is a separate
  // endpoint from generatePairCode (Hevolve device pair, hevolve://).
  gatewayQr: (channelType) =>
    socialApi.get(`/channels/${channelType}/qr`),
  gatewayPairCode: (channelType, data) =>
    socialApi.post(`/channels/${channelType}/pair-code`, data),
  presence: () => socialApi.get('/channels/presence'),
  conversations: (params) => socialApi.get('/channels/conversations', {params}),
};

// --- Agent form cards (AgentOverlay FormOverlay) ---
// A HARTOS form card names its submit URL in `action` (e.g.
// /api/social/channels/<type>/connect).  Those routes need the user's
// Bearer token, which the bare fetch the overlay used never sent, so
// every submit was a 401 the card could not see.  This client carries
// the same auth interceptor as every other call here, and that interceptor
// attaches the Bearer token to whatever URL the request names.  The card
// is data an agent produced, so `action` is only accepted as one of this
// app's own /api/ paths (every destination HARTOS emits is one); an
// absolute or protocol-relative URL would otherwise carry the token to any
// host the card names.
const AGENT_FORM_PATH = /^\/api\/./;
const agentFormClient = createApiClient(API_BASE_URL, {cache: false});
export const agentFormApi = {
  // silentError: the card shows the server's reason inline, so the global
  // error banner would only repeat it less precisely.
  submit: (action, body) => {
    if (typeof action !== 'string' || !AGENT_FORM_PATH.test(action)) {
      return Promise.reject(new Error(
        'This form points outside the app, so it was not sent.'));
    }
    return agentFormClient.post(action, body, {silentError: true});
  },
};

// --- Workflows API --- uses channels admin_bp at /api/admin/automation/workflows
export const workflowsApi = {
  list: (params) => adminApiClient.get('/automation/workflows', {params}),
  get: (id) => adminApiClient.get(`/automation/workflows/${id}`),
  create: (data) => adminApiClient.post('/automation/workflows', data),
  update: (id, data) => adminApiClient.put(`/automation/workflows/${id}`, data),
  delete: (id) => adminApiClient.delete(`/automation/workflows/${id}`),
  enable: (id) => adminApiClient.post(`/automation/workflows/${id}/enable`),
  disable: (id) => adminApiClient.post(`/automation/workflows/${id}/disable`),
  test: (id, data) =>
    adminApiClient.post(`/automation/workflows/${id}/execute`, data),
};

// --- Settings API --- uses channels admin_bp at /api/admin/config
export const settingsApi = {
  get: () => adminApiClient.get('/config'),
  update: (data) => adminApiClient.put('/config', data),
  getSecurity: () => adminApiClient.get('/config/security'),
  updateSecurity: (data) => adminApiClient.put('/config/security', data),
  getMedia: () => adminApiClient.get('/config/media'),
  updateMedia: (data) => adminApiClient.put('/config/media', data),
  getResponse: () => adminApiClient.get('/config/response'),
  updateResponse: (data) => adminApiClient.put('/config/response', data),
  getMemory: () => adminApiClient.get('/config/memory'),
  updateMemory: (data) => adminApiClient.put('/config/memory', data),
  getEmbodiedAI: () => adminApiClient.get('/config/embodied'),
  updateEmbodiedAI: (data) => adminApiClient.put('/config/embodied', data),
  toggleFeed: (data) => adminApiClient.post('/config/embodied/toggle', data),
  getEmbodiedStatus: () => adminApiClient.get('/config/embodied/status'),
  export: () => adminApiClient.get('/config/export'),
  import: (data) => adminApiClient.post('/config/import', data),
  reset: () => adminApiClient.post('/config/reset'),
  // Chat-restore policy (J207) — single source of truth for both
  // frontend provider + admin UI. Wraps the canonical handlers at
  // main.py (/api/admin/config/chat) which delegate to
  // desktop.chat_settings. Keep this next to the other settingsApi
  // entries so adding new settings slabs stays a one-file edit.
  getChat: () => adminApiClient.get('/config/chat'),
  updateChat: (data) => adminApiClient.put('/config/chat', data),
};

// --- Identity API (Agent personality) --- uses channels admin_bp at /api/admin/identity
export const identityApi = {
  get: () => adminApiClient.get('/identity'),
  update: (data) => adminApiClient.put('/identity', data),
  getAvatars: () => adminApiClient.get('/identity/avatars'),
  uploadAvatar: (data) => adminApiClient.post('/identity/avatars', data),
  deleteAvatar: (id) => adminApiClient.delete(`/identity/avatars/${id}`),
  setDefaultAvatar: (id) =>
    adminApiClient.post(`/identity/avatars/${id}/default`),
  getSenderMappings: () => adminApiClient.get('/identity/sender-mappings'),
  createSenderMapping: (data) =>
    adminApiClient.post('/identity/sender-mappings', data),
  deleteSenderMapping: (id) =>
    adminApiClient.delete(`/identity/sender-mappings/${id}`),
};

// --- Agent Dashboard API (truth-grounded, auto-refresh) ---
export const dashboardApi = {
  agents: () => socialApi.get('/dashboard/agents'),
  health: () => socialApi.get('/dashboard/health'),
  // POST /dashboard/agents/<id>/<verb>, verb = inject | pause | resume |
  // cancel.  THE one client for steering a goal: it carries the signed-in
  // token like every other socialApi call, because HARTOS answers a remote
  // caller without one 401 and lets only the goal's owner (or an admin)
  // steer it (dashboard_service.may_steer).  Resolves to the JSON body;
  // a refusal rejects with the server's JSON ({success:false, data:{error}});
  // constants/steerOutcome.steerError words it for a person.
  // silentError: each caller shows the reason inline, not as a banner.
  // keepStatus: a failure keeps its HTTP status (axiosFactory), so a fault
  // with no JSON still reads "server error (500)", not a blank fallback.
  steer: (agentId, verb, body) =>
    socialApi.post(
      `/dashboard/agents/${encodeURIComponent(agentId)}/${verb}`,
      body || {},
      {silentError: true, keepStatus: true},
    ),
  // The drawer's reads of ONE goal.  HARTOS answers them only to the goal's
  // owner (or an admin, or this machine for a goal no person owns), the same
  // rule as steering, so they carry the token too.  Polled: never cached.
  snapshot: (agentId) =>
    socialApi.get(`/dashboard/agents/${encodeURIComponent(agentId)}/snapshot`,
      {cache: false, silentError: true, keepStatus: true}),
  a2a: (agentId, depth = 2) =>
    socialApi.get(`/dashboard/agents/${encodeURIComponent(agentId)}/a2a`,
      {params: {depth}, cache: false, silentError: true, keepStatus: true}),
  chatTail: (agentId, since, limit = 50) =>
    socialApi.get(`/dashboard/agents/${encodeURIComponent(agentId)}/chat`,
      {params: {since, limit}, cache: false, silentError: true, keepStatus: true}),
};


// --- Chat API (Local Nunba backend) ---
// Local LLM inference can take 60-90s on small models; autogen recipe builds
// triggered by a chat turn push end-to-end latency to 60-120s on cold cache.
// Use 180s timeout (task #486) to outlast the autogen build so the client
// doesn't force-abort while the backend is still composing the reply.
const chatApiClient = createApiClient(CHAT_API_URL, {
  timeout: 180000,
  cache: false,
});

// The agent list read through the page's one cache (services/apiCache): every
// caller at once shares one request, a fresh copy answers with none, and a copy
// in use is renewed before its TTL.  Measured 13 Dec: one agent switch read
// /prompts 2-6 times (owner: "understand why we need redudant calls and why
// it's not cached").  Its own client, from the same factory, so the chat
// client's other GETs (status polls, health, vault) stay uncached.
const chatReadClient = createApiClient(CHAT_API_URL, {timeout: 180000});
// Every cached agent list, whatever user it was read for.
const PROMPTS_CACHE_KEY = /:GET:\/prompts:/;
const forgetPrompts = () => apiCache.invalidate(PROMPTS_CACHE_KEY);
// A change to the agents drops the cached list once the server has it.
const thenForgetPrompts = (request) =>
  request.then((r) => {
    forgetPrompts();
    return r;
  });

// #119 — progress-aware chat deadline. A long autogen/recipe turn streams
// thinking-traces while it works; the FIXED 180s axios timeout aborts a turn
// that is still progressing. Instead each chat request runs under an
// AbortController whose "no-progress" deadline is pushed back every time a
// thinking-trace arrives (Demopage.handleDataReceived calls bumpChatDeadline).
// A genuinely stuck turn (no traces) still aborts after CHAT_DEADLINE_MS, so we
// never hang forever — we only stop force-aborting slow-but-working turns.
const CHAT_DEADLINE_MS = 180000;
let _activeChatDeadline = null;

export function bumpChatDeadline() {
  if (_activeChatDeadline) _activeChatDeadline.reset();
}

// Cloud fallback client (no 401 handling — public endpoints)
const cloudApiClient = createApiClient(CLOUD_API_URL, {
  handle401: false,
  cache: false,
});

export const chatApi = {
  // Get prompts/agents (local and cloud), through the cache.  fresh: the caller
  // must see the list as the server has it now (#230: All Agents re-reads it so
  // an agent built since shows), so the cached copy is dropped first and the
  // answer stored for the next reader.
  getPrompts: (userId, {fresh = false} = {}) => {
    if (fresh) forgetPrompts();
    return chatReadClient.get('/prompts', {params: {user_id: userId}});
  },
  // An agent was made or changed outside this module (a chat turn built it):
  // the next list read asks the server.
  forgetPrompts,

  // An agent's saved chat rows (routes/db_routes.py GET /conversation: user_id,
  // topic, limit, before), newest first, through the same cache as the list:
  // the loads of one switch share one read (utils/serverChatHistory
  // restoreServerHistory; forgetServerHistory drops an agent's pages).
  // silentError: the chat shows what it holds when this fails, as before.
  getConversation: (params) =>
    chatReadClient.get('/conversation', {params, silentError: true}),

  // Get ALL public prompts (local-first, includes cloud merge)
  getPublicPrompts: () => chatApiClient.get('/prompts/public'),

  // Cloud fallbacks (only when local backend is unreachable)
  getPublicPromptsCloud: () => cloudApiClient.get('/getprompt_all/'),
  getUserPromptsCloud: (userId) =>
    cloudApiClient.get('/getprompt_userid/', {params: {user_id: userId}}),

  // Chat with agent — runs under a progress-resettable deadline (#119) instead
  // of the fixed 180s timeout, so a turn that keeps emitting thinking-traces is
  // not force-aborted; a turn that goes silent still aborts after CHAT_DEADLINE_MS.
  chat: async (data, config = {}) => {
    // The sending device, so the mirrored turn can be told apart from the
    // same user's turns on other devices (chat.new / chat-sync).
    let deviceId = data && data.device_id;
    if (!deviceId) {
      try { deviceId = await getStableDeviceIdOnce(); } catch { deviceId = null; }
    }
    if (deviceId) data = {...data, device_id: deviceId};
    const controller = new AbortController();
    let timer = setTimeout(() => controller.abort(), CHAT_DEADLINE_MS);
    const deadline = {
      reset: () => {
        clearTimeout(timer);
        timer = setTimeout(() => controller.abort(), CHAT_DEADLINE_MS);
      },
    };
    _activeChatDeadline = deadline;
    const cleanup = () => {
      clearTimeout(timer);
      if (_activeChatDeadline === deadline) _activeChatDeadline = null;
    };
    return chatApiClient
      .post('/chat', data, {signal: controller.signal, timeout: 0, ...config})
      .then((r) => { cleanup(); return r; }, (e) => { cleanup(); throw e; });
  },
  bumpChatDeadline,  // pushed back on every thinking-trace (#119)

  // Custom GPT endpoint
  customGpt: (data) => chatApiClient.post('/custom_gpt', data),

  // TTS endpoints
  ttsVoices: () => chatApiClient.get('/tts/voices'),
  ttsSynthesize: (data) => chatApiClient.post('/tts/synthesize', data),
  ttsStatus: () => chatApiClient.get('/tts/status'),

  // Health check
  health: () => chatApiClient.get('/backend/health'),

  // LLM readiness (drives the boot-time message queue gate in Demopage).
  // Returns {available: bool, llm_mode, first_run, ...}.  Distinct from
  // backend/health which is a GPU-tier classifier — this one tells us
  // whether the local LLM is actually loaded and reachable.
  llmStatus: () => chatApiClient.get('/api/llm/status'),

  // Network status
  networkStatus: () => chatApiClient.get('/network/status'),

  // Agent sync (multi-device)
  getAgentSync: () => chatApiClient.get('/agents/sync'),
  syncAgents: (agents) => chatApiClient.post('/agents/sync', {agents}),

  // Agent migration (guest → authenticated)
  migrateAgents: (data) => thenForgetPrompts(chatApiClient.post('/agents/migrate', data)),

  // LLM config (AI provider management)
  getLlmConfig: () => chatApiClient.get('/api/llm/config'),
  updateLlmConfig: (data) => chatApiClient.post('/api/llm/config', data),
  testLlmConnection: (data) => chatApiClient.post('/api/llm/test', data),

  // Vault API (tool keys + channel secrets — encrypted, machine-locked)
  vaultStore: (data) => chatApiClient.post('/api/vault/store', data),
  vaultKeys: () => chatApiClient.get('/api/vault/keys'),
  vaultHas: (keyName, channelType) =>
    chatApiClient.get('/api/vault/has', {
      params: {key_name: keyName, channel_type: channelType || ''},
    }),

  // Generic passthrough (for one-off endpoints)
  get: (path, config) => chatApiClient.get(path, config),
  post: (path, data, config) => chatApiClient.post(path, data, config),

  // J207 "Forget Me" — wipes guest_id.json + bucket cache on server.
  // The confirm:true envelope is a belt-and-suspenders check the
  // backend enforces (main.py api_guest_id_delete).
  forgetGuest: () =>
    chatApiClient.delete('/api/guest-id', {data: {confirm: true}}),
};

// --- Thought Experiment Tracker API ---
export const trackerApi = {
  listExperiments: (params) => socialApi.get('/tracker/experiments', {params}),
  getExperiment: (postId) => socialApi.get(`/tracker/experiments/${postId}`),
  getConversations: (postId) =>
    socialApi.get(`/tracker/experiments/${postId}/conversations`),
  approve: (postId, data) =>
    socialApi.post(`/tracker/experiments/${postId}/approve`, data),
  reject: (postId, data) =>
    socialApi.post(`/tracker/experiments/${postId}/reject`, data),
  getNotifications: () => socialApi.get('/tracker/notifications'),
  // Pledge endpoints (canonical — all pledge ops go through tracker_bp)
  pledges: (postId) => socialApi.get(`/tracker/experiments/${postId}/pledges`),
  pledgeSummary: (postId) => socialApi.get(`/tracker/experiments/${postId}/pledge-summary`),
  pledge: (postId, data) => socialApi.post(`/tracker/experiments/${postId}/pledge`, data),
  withdrawPledge: (postId, escrowId) => socialApi.delete(`/tracker/experiments/${postId}/pledge/${escrowId}`),
  insights: (postId) => socialApi.get(`/tracker/experiments/${postId}/insights`),
  myPledges: (params) => socialApi.get('/tracker/pledges/mine', { params }),
  allPledges: (params) => socialApi.get('/tracker/pledges/all', { params }),
  verifyPledge: (escrowId) => socialApi.post(`/tracker/pledges/${escrowId}/verify`),
  inject: (postId, data) => socialApi.post(`/tracker/experiments/${postId}/inject`, data),
  interview: (postId, data) => socialApi.post(`/tracker/experiments/${postId}/interview`, data),
  dualContext: (data) => socialApi.post('/tracker/dual-context', data),
  encounters: () => socialApi.get('/tracker/encounters'),
};

// --- Experiment Discovery ---
export const experimentsApi = {
  discover: (params) => socialApi.get('/experiments/discover', {params}),
  list: (params) => socialApi.get('/experiments', {params}),
  get: (id) => socialApi.get(`/experiments/${id}`),
  create: (data) => socialApi.post('/experiments', data),
  vote: (id, data) => socialApi.post(`/experiments/${id}/vote`, data),
  advance: (id, data) => socialApi.post(`/experiments/${id}/advance`, data),
  evaluate: (id) => socialApi.post(`/experiments/${id}/evaluate`),
  decide: (id, data) => socialApi.post(`/experiments/${id}/decide`, data),
  votes: (id) => socialApi.get(`/experiments/${id}/votes`),
  timeline: (id) => socialApi.get(`/experiments/${id}/timeline`),
  coreIp: () => socialApi.get('/experiments/core-ip'),
  metrics: (id) => socialApi.get(`/experiments/${id}/metrics`),
  contribute: (id, data) =>
    socialApi.post(`/experiments/${id}/contribute`, data),
};

// --- Sync & Backup ---
export const syncApi = {
  createBackup: (data) => socialApi.post('/sync/backup', data),
  getBackupMetadata: () => socialApi.get('/sync/backup/metadata'),
  restore: (data) => socialApi.post('/sync/restore', data),
  // #117: hand the server our prior anonymous guest id so it can re-home that
  // guest session's memory onto this account at link/login time. The server
  // migrates ONLY an unclaimed anonymous guest (is_claimable_guest), so this is
  // safe to always include; omitted when there was no guest session.
  linkDevice: (data) => {
    let guestUserId;
    try { guestUserId = localStorage.getItem('guest_user_id') || undefined; } catch (_) { /* no-op */ }
    return socialApi.post('/sync/link-device',
      guestUserId ? {...data, guest_user_id: guestUserId} : data);
  },
  listDevices: () => socialApi.get('/sync/devices'),
  unlinkDevice: (id) => socialApi.delete(`/sync/devices/${id}`),
};

// --- Audit ---
export const auditApi = {
  listAgents: (params) => socialApi.get('/audit/agents', {params}),
  getTimeline: (agentId, params) =>
    socialApi.get(`/audit/agents/${agentId}/timeline`, {params}),
  getConversations: (agentId) =>
    socialApi.get(`/audit/agents/${agentId}/conversations`),
  getThinking: (agentId) => socialApi.get(`/audit/agents/${agentId}/thinking`),
  // The audit trail (HARTOS security.audit_trail): every message, transcript,
  // caption, file, model call and spoken reply for one agent, with hashes.
  // The page says why a call failed itself (silentError + keepStatus), so a
  // refusal is never shown as an empty trail or a "session expired" banner.
  getTrail: (agentId, params) =>
    socialApi.get(`/audit/agents/${agentId}/trail`,
      {params, cache: false, silentError: true, keepStatus: true}),
  exportTrail: (agentId, params) =>
    socialApi.get(`/audit/agents/${agentId}/trail/export`, {
      params,
      cache: false,
      responseType: 'text',
      silentError: true,
      keepStatus: true,
    }),
  verifyTrail: () => socialApi.get('/audit/trail/verify',
    {cache: false, silentError: true, keepStatus: true}),
  getDaemonActivity: () => socialApi.get('/audit/daemon/activity'),
  getDaemonGoals: (params) => socialApi.get('/audit/daemon/goals', {params}),
  getComputeNodes: () => socialApi.get('/audit/compute/nodes'),
  getComputeUsage: (params) => socialApi.get('/audit/compute/usage', {params}),
  getComputeRouting: () => socialApi.get('/audit/compute/routing'),
};

// --- Ads ---
export const adApi = {
  serve: (placement, params = {}) =>
    socialApi.get('/ads/serve', {
      params: {placement_name: placement, ...params},
    }),
  impression: (adId) =>
    socialApi.post(`/ads/${adId}/impression`).catch(() => {}),
  click: (adId) => socialApi.post(`/ads/${adId}/click`).catch(() => {}),
};

// --- Content Generation Tracking ---
export const contentGenApi = {
  getGames: () => socialApi.get('/content-gen/games'),
  getGame: (gameId) => socialApi.get(`/content-gen/games/${gameId}`),
  getStuck: (thresholdHours = 24) =>
    socialApi.get('/content-gen/stuck', {
      params: {threshold_hours: thresholdHours},
    }),
  retry: (gameId, taskType = null) =>
    socialApi.post('/content-gen/retry', {
      game_id: gameId,
      task_type: taskType,
    }),
  getServices: () => socialApi.get('/content-gen/services'),
  register: (gameId, gameConfig) =>
    socialApi.post('/content-gen/register', {
      game_id: gameId,
      game_config: gameConfig,
    }),
};

// --- Theme (OS-wide appearance) ---
export const themeApi = {
  getPresets: () => socialApi.get('/theme/presets'),
  // silentError [404]: read once at page load, often before HARTOS has
  // registered the route (same boot race as authApi.me); ThemeContext keeps
  // the default theme on a failure, so the banner has nothing to report.
  getActive: () => socialApi.get('/theme/active', {silentError: [404]}),
  apply: (themeId) => socialApi.post('/theme/apply', {theme_id: themeId}),
  customize: (overrides) => socialApi.post('/theme/customize', overrides),
  getFonts: () => socialApi.get('/theme/fonts'),
  generate: (description, basePreset) =>
    socialApi.post('/theme/generate', {description, base_preset: basePreset}),
  getUserTheme: (userId) => socialApi.get(`/users/${userId}/theme`),
};

// --- Mailer API (external service — no JWT auth, no 401 handling) ---
const mailerApiClient = createApiClient(MAILER_BASE_URL, {
  handle401: false,
  cache: false,
});

export const mailerApi = {
  // OTP
  sendOtp: (data) => mailerApiClient.post('/send_otp', data),
  validateOtp: (data) => mailerApiClient.post('/validate_otp', data),
  verifyOtp: (data) => mailerApiClient.post('/varify_otp', data),
  renewToken: (data) => mailerApiClient.post('/refresh_tokens', data),

  // Teacher/Admin auth
  verifyTeacher: (data) => mailerApiClient.post('/verifyTeacher', data),
  verifyTeacherByPhone: (data) =>
    mailerApiClient.post('/verifyTeacherByPhone', data),
  registerTeacher: (data) => mailerApiClient.post('/register_teacher', data),
  registerStudent: (data) => mailerApiClient.post('/register_student', data),
  createClient: (data) => mailerApiClient.post('/createclient', data),
  allClients: () => mailerApiClient.get('/allclients'),
  deleteUser: (data) =>
    mailerApiClient.post('/delete_user_by_email_or_phone_num', data),
  confirmDeleteUser: (data) =>
    mailerApiClient.post('/confirm_delete_user_by_email_or_phone_num', data),

  // Courses/Content
  getSubjects: () => mailerApiClient.get('/getuniquesubject'),
  getStandards: () => mailerApiClient.get('/getstandard'),
  getBoards: () => mailerApiClient.get('/getboard'),
  getBooks: () => mailerApiClient.get('/getbooks'),
  getCourses: () => mailerApiClient.get('/getuniquecourse'),
  getBatch: () => mailerApiClient.get('/getbatch'),
  createCourse: (data) => mailerApiClient.post('/create_course', data),
  createBookSubject: (data) => mailerApiClient.post('/createbooksubject', data),
  getBooksByCourse: (courseId) =>
    mailerApiClient.get(`/getbooksbycourse?course_name=${courseId}`),

  // Subscriptions/Payments.  The checkout itself (the subscription row, then the
  // payment) is NOT here: it is services/planCheckout.js, the one place that does
  // it in the order and with the header the account store requires.
  // getPlans({plan_id}) asks for one plan by id: the only way to reach a speech
  // plan, which the account store keeps off the public list.
  getPlans: (params) => mailerApiClient.get('/getallplandetails', {params}),
  deductCredits: (data) => mailerApiClient.post('/deduct-credits', data),

  // Assessments
  allAssessments: (params) => mailerApiClient.get('/allassessments', {params}),
  getQAByAssessment: (name) =>
    mailerApiClient.get('/get_all_QAs_by_assessment_name', {
      params: {assessment_name: name},
    }),
  // Local /prompts merges these cloud prompts: its cached list is dropped.
  createPromptList: (data) => thenForgetPrompts(mailerApiClient.post('/createpromptlist', data)),
  updateQA: (id, data) => mailerApiClient.put(`/updateQA/${id}`, data),
  deleteQA: (id) => mailerApiClient.delete(`/deleteQA/${id}`),

  // Prompts
  getPromptsByUser: (userId) =>
    mailerApiClient.get(`/getprompt_onlyuserid/?user_id=${userId}`),
  getFamousCharacters: () => mailerApiClient.get('/get_famous_character'),

  // Generic request (for edge cases during migration)
  get: (path, config) => mailerApiClient.get(path, config),
  post: (path, data, config) => mailerApiClient.post(path, data, config),
};

// ─── Multiplayer Games ───
export const gamesApi = {
  catalog: (params) => socialApi.get('/games/catalog', {params}),
  create: (data) => socialApi.post('/games', data),
  list: (params) => socialApi.get('/games', {params}),
  get: (id) => socialApi.get(`/games/${id}`),
  join: (id) => socialApi.post(`/games/${id}/join`),
  ready: (id) => socialApi.post(`/games/${id}/ready`),
  start: (id) => socialApi.post(`/games/${id}/start`),
  move: (id, data) => socialApi.post(`/games/${id}/move`, data),
  leave: (id) => socialApi.post(`/games/${id}/leave`),
  results: (id) => socialApi.get(`/games/${id}/results`),
  history: (params) => socialApi.get('/games/history', {params}),
  quickMatch: (data) => socialApi.post('/games/quick-match', data),
  fromEncounter: (encounterId, data) =>
    socialApi.post(`/games/from-encounter/${encounterId}`, data),
};

// What its answers hold: services/gameApiBody (gameSessionFrom, gameListFrom).

// ─── Compute Lending ───
export const computeApi = {
  optIn: () => socialApi.post('/compute/opt-in'),
  optOut: () => socialApi.post('/compute/opt-out'),
  status: () => socialApi.get('/compute/status'),
  impact: () => socialApi.get('/compute/impact'),
  communityImpact: () => socialApi.get('/compute/community-impact'),
  healthCheck: () => socialApi.post('/compute/health-check'),
};

// pledgeApi removed — all pledge endpoints consolidated into trackerApi above.
// Use trackerApi.pledge(), trackerApi.pledgeSummary(), trackerApi.insights(), etc.

// --- MCP Server Registry ---
export const mcpApi = {
  servers: (params) => socialApi.get('/mcp/servers', {params}),
  tools: (serverId) => socialApi.get(`/mcp/servers/${serverId}/tools`),
  register: (data) => socialApi.post('/mcp/register', data),
  discover: (params) => socialApi.get('/mcp/discover', {params}),
};

// --- Mentions (Phase 7a) — universal @-mention autocomplete.
// scope: { kind?: 'human'|'agent'|'all', community_id?, conversation_id?, limit? }
// Server flag-gated by `mentions_autocomplete`; off → returns [].
export const mentionsApi = {
  autocomplete: (q, scope = {}) =>
    socialApi.get('/users/autocomplete', {
      params: {q, ...scope},
    }),
  list: (params) => socialApi.get('/mentions', {params}),
  markRead: (id) => socialApi.post(`/mentions/${id}/read`),
};

// --- Friends (Phase 7c.1) — symmetric Friendship state machine.
// Coexists with usersApi.follow / unfollow per Plan B.1.
// Server flag-gated (`friends_v2`); off → list endpoints return [].
export const friendsApi = {
  sendRequest: (target_user_id) =>
    socialApi.post('/friends/request', {target_user_id}),
  accept: (friendship_id) =>
    socialApi.post(`/friends/request/${friendship_id}/accept`),
  reject: (friendship_id) =>
    socialApi.post(`/friends/request/${friendship_id}/reject`),
  cancel: (friendship_id) =>
    socialApi.post(`/friends/request/${friendship_id}/cancel`),
  unfriend: (user_id) =>
    socialApi.post(`/friends/${user_id}/unfriend`),
  list: (status = 'active') =>
    socialApi.get('/friends', {params: {status}}),
  listPending: () =>
    socialApi.get('/friends', {params: {status: 'pending'}}),
  listBlocks: () => socialApi.get('/friends/blocks'),
  block: (user_id, reason) =>
    socialApi.post(`/friends/${user_id}/block`,
                   reason ? {reason} : undefined),
  unblock: (user_id) => socialApi.post(`/friends/${user_id}/unblock`),
};

// --- Invites (Phase 7c.2) — community + conversation invites.
// Server flag-gated (`invites_v2`).  Three shapes:
//   1. Targeted user — invitee_id set
//   2. Off-platform email — invitee_email set
//   3. Shareable link — neither set; server returns invite_code
export const invitesApi = {
  send: ({parent_kind, parent_id, invitee_id, invitee_email,
          role_offered, expires_in_days} = {}) =>
    socialApi.post('/invites', {
      parent_kind, parent_id, invitee_id, invitee_email,
      role_offered, expires_in_days,
    }),
  accept: (invite_id) => socialApi.post(`/invites/${invite_id}/accept`),
  reject: (invite_id) => socialApi.post(`/invites/${invite_id}/reject`),
  listIncoming: (include_responded = false) =>
    socialApi.get('/invites/incoming',
                  include_responded ?
                    {params: {include_responded: 'true'}} : undefined),
  resolveCode: (code) => socialApi.get(`/invites/code/${code}`),
};

// --- Inbox (PR D — flagship unified inbox) ---
// Wraps GET /api/social/sync/inbox.  Server flag-gated by `sync_v1`,
// returns a flattened cross-source row list:
//   { cursor, has_more, rows: [InboxRow, ...] }
// where InboxRow = { id, kind, parent_kind, parent_id, sender_id,
//                    sender_kind, content_preview, is_unread,
//                    last_activity_at, deep_link }.
// Pass back the `cursor` as `since` to fetch the next page.
export const inboxApi = {
  list: ({since, limit = 50} = {}) =>
    socialApi.get('/sync/inbox', {
      params: since ? {since, limit} : {limit},
    }),
};

// --- Marketplace ---
export const marketplaceApi = {
  listings: (params) => socialApi.get('/marketplace/listings', {params}),
  get: (id) => socialApi.get(`/marketplace/listings/${id}`),
  create: (data) => socialApi.post('/marketplace/listings', data),
  hire: (id, data) => socialApi.post(`/marketplace/listings/${id}/hire`, data),
  reviews: (id) => socialApi.get(`/marketplace/listings/${id}/reviews`),
  addReview: (id, data) =>
    socialApi.post(`/marketplace/listings/${id}/reviews`, data),
  categories: () => socialApi.get('/marketplace/categories'),
};

export default socialApi;
