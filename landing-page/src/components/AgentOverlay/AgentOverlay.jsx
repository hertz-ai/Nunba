import { API_BASE_URL } from '../../config/apiBase';
import {
  CAMERA_CONSENT_TYPE, CONSENT_ANSWER_TYPES, DONT_HAVE_LABEL, FINGERPRINT_CAPTION,
  REPLY_MAX, REPLY_PLACEHOLDER, SEND_REPLY_LABEL, answerCoversAsk,
  askTitle, askerOf, asksForSecret, canDecline, consentAskText, declineLabel,
  declineNote, deviceFingerprint, grantLabel, isPerRequester, neverAskAgainLabel,
  secretName,
} from '../../constants/consentAsks';
import { NUNBA_CAMERA_CONSENT } from '../../constants/events';
import { formatMoney } from '../../constants/liquidFragments';
import realtimeService from '../../services/realtimeService';
import { agentFormApi, chatApi, consentApi, notificationsApi } from '../../services/socialApi';
import { HART_GLASS_SURFACE } from '../../theme/hartGlass';
import { withPersona } from '../../utils/agentPersona';
import { agentPath } from '../../utils/agentSlug';
import { rememberOwnTurn } from '../../utils/chatRetry';


import CheckCircleIcon from '@mui/icons-material/CheckCircle';
import CloseIcon from '@mui/icons-material/Close';
import ErrorIcon from '@mui/icons-material/Error';
import HourglassEmptyIcon from '@mui/icons-material/HourglassEmpty';
import InfoIcon from '@mui/icons-material/Info';
import PlayCircleIcon from '@mui/icons-material/PlayCircle';
import ShoppingCartIcon from '@mui/icons-material/ShoppingCart';
import TrendingDownIcon from '@mui/icons-material/TrendingDown';
import TrendingFlatIcon from '@mui/icons-material/TrendingFlat';
import TrendingUpIcon from '@mui/icons-material/TrendingUp';
import {
  Box, Typography, Button, IconButton, LinearProgress, TextField,
  Fade, Grow, Chip, Rating,
} from '@mui/material';
import DOMPurify from 'dompurify';
import { QRCodeSVG } from 'qrcode.react';
import React, { useState, useEffect, useRef, useCallback } from 'react';

const MAX_OVERLAYS = 3;
const AUTO_DISMISS_MS = 15000;
// consent.request: a gate is waiting for the answer (HARTOS
// computer_control_block waits up to 90 s), so the card stays until
// answered instead of vanishing at AUTO_DISMISS_MS.
// qr_pair: a WhatsApp code lives ~20s and HARTOS sends the next one as it
// rotates (replacing this card in place, see handleEvent), so the card stays
// until the phone links or the user closes it.
// file_request: an agent waits on her files (HARTOS person_ask), so the card
// stays until it is answered here or anywhere else (ask.answered).
const PERSIST_TYPES = new Set(['checkout', 'approval', 'form', 'meet_copilot', 'consent.request', 'qr_pair', 'file_request']);
// "Later" on an agent's ask puts it off on every surface for this long
// (HARTOS person_ask.LATER_S, the same period; Android PersonAskSurface
// .LATER_MS): this window brings it back by itself at the end too.
export const ASK_LATER_MS = 5 * 60 * 1000;

// The card's frosted surface is the ONE HART glass (src/theme/hartGlass,
// mirroring HARTOS theme_service.py's emitted shell values), so an overlay
// card, the floating companion window and the HART OS shell are the same
// design rather than three that drift.  Only `color` is this surface's own:
// these cards are always dark-on-glass.
const GLASS = {
  ...HART_GLASS_SURFACE,
  color: '#fff',
};

// The accent is a CSS variable with the app's violet as its fallback: the app
// never sets --hart-accent, so it renders exactly as before, and the
// <hart-agent> embed sets it from the host's brand tokens.
const ACCENT = 'var(--hart-accent, #6C63FF)';
const ACCENT_HOVER = 'var(--hart-accent-strong, #5A52E0)';
const INFO_BLUE = '#64C8FF';
const SUCCESS = '#2ECC71';
const ERROR_RED = '#FF6B6B';

let _overlayIdCounter = 0;

const isIsoCurrency = (c) => typeof c === 'string' && /^[A-Z]{3}$/.test(c);
// An ISO code (INR) is formatted (₹1,240); a bare amount keeps the shape it
// always had.
const showMoney = (v, cur) => (isIsoCurrency(cur) ? formatMoney(v, cur) : v);

// Runs an `onAction` (the embed's host-bridge callback) and keeps the button
// state: idle -> busy -> done | error.  `onAction` resolves {ok, error?,
// fieldErrors?}; a rejected promise counts as an error.
function useActionRunner(onAction) {
  const [state, setState] = useState({ phase: 'idle', error: null });
  const run = useCallback(async (kind, payload) => {
    if (!onAction) return null;
    setState({ phase: 'busy', error: null });
    let res;
    try {
      res = await onAction(kind, payload);
    } catch (e) {
      res = { ok: false, error: (e && e.message) || 'Something went wrong' };
    }
    const ok = !res || res.ok !== false;
    setState({ phase: ok ? 'done' : 'error', error: ok ? null : (res.error || 'Something went wrong') });
    return res || { ok: true };
  }, [onAction]);
  return [state, run];
}

function ActionError({ state }) {
  if (state.phase !== 'error' || !state.error) return null;
  return (
    <Typography role="alert" variant="caption" sx={{ color: ERROR_RED, display: 'block', mt: 0.75 }}>
      {state.error}
    </Typography>
  );
}

// ─── Type-specific renderers ─────────────────────────────────────────

function NotificationCard({ data, navigate, onDismiss, onLater }) {
  const colors = { info: INFO_BLUE, success: SUCCESS, error: ERROR_RED, warning: '#F39C12' };
  const accent = colors[data.severity] || INFO_BLUE;
  // HARTOS COMPONENT_TYPES declares `actions` as a prop of
  // 'notification' (liquid_ui_service.py:50).  Honor that contract:
  // render each action as a button.  `kind: 'navigate'` invokes the
  // same `navigate(target)` path AgentOverlay uses for the top-level
  // 'navigate' component type — single canonical navigation primitive,
  // no parallel path.  Unknown action kinds fall back to a console
  // log so they're surfaceable without breaking render.
  const actions = Array.isArray(data.actions) ? data.actions : [];
  return (
    <Box>
      <Box sx={{ width: 4, height: '100%', position: 'absolute', left: 0, top: 0, borderRadius: '16px 0 0 16px', background: accent }} />
      <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 0.5 }}>{data.title || 'Notification'}</Typography>
      <Typography variant="body2" sx={{ color: 'rgba(255,255,255,0.7)', whiteSpace: 'pre-line' }}>{data.message || data.content}</Typography>
      {actions.length > 0 && (
        <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 0.5, mt: 1 }}>
          {actions.map((action, i) => {
            const label = typeof action === 'string' ? action : action.label;
            const kind = typeof action === 'object' ? action.kind : null;
            const target = typeof action === 'object' ? action.target : null;
            return (
              <Button
                key={i}
                size="small"
                variant={i === 0 ? 'contained' : 'outlined'}
                onClick={() => {
                  if (kind === 'navigate' && navigate && target) {
                    navigate(target);
                    if (onDismiss) onDismiss();
                  } else if (kind === 'later' && onLater) {
                    // The frame's Later (putOff), as an ask card's Later button.
                    onLater();
                  } else if (kind === 'external' && target) {
                    // OAuth / external sign-in flows: open in a new tab
                    // with security-correct rel attributes.  Same
                    // pattern as ProductCardOverlay.buy_action.
                    window.open(target, '_blank', 'noopener,noreferrer');
                    if (onDismiss) onDismiss();
                  } else {
                    // Surface unhandled action so it's not silently
                    // swallowed — better than no feedback.
                    // eslint-disable-next-line no-console
                    console.warn('NotificationCard: unhandled action', action);
                  }
                }}
                sx={{
                  fontSize: '0.7rem',
                  textTransform: 'none',
                  background: i === 0 ? accent : 'transparent',
                  borderColor: accent,
                  color: i === 0 ? '#fff' : accent,
                  '&:hover': { background: i === 0 ? accent : 'rgba(255,255,255,0.05)' },
                }}
              >
                {label}
              </Button>
            );
          })}
        </Box>
      )}
    </Box>
  );
}

function ProductCardOverlay({ data, onAction }) {
  const [act, run] = useActionRunner(onAction);
  // HARTOS COMPONENT_TYPES names the prop `image`; older pushes used
  // `image_url`.  Either renders.
  const image = data.image || data.image_url;
  const addLabel = { idle: 'Add to cart', busy: 'Adding…', done: 'Added ✓ · Add another', error: 'Try again' }[act.phase];
  return (
    <Box>
      {image && (
        <Box component="img" src={image} alt={data.name}
          sx={{ width: '100%', height: 120, objectFit: 'cover', borderRadius: '8px', mb: 1 }} />
      )}
      <Typography variant="subtitle2" sx={{ fontWeight: 600 }}>{data.name}</Typography>
      {data.description && (
        <Typography variant="caption" sx={{ color: 'rgba(255,255,255,0.6)', display: 'block', mb: 0.5 }}>
          {data.description}
        </Typography>
      )}
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mt: 0.5 }}>
        {data.price != null && <Typography sx={{ fontWeight: 700, color: ACCENT }}>{isIsoCurrency(data.currency) ? formatMoney(data.price, data.currency) : `${data.currency || '$'}${data.price}`}</Typography>}
        {data.rating != null && <Rating value={data.rating} precision={0.5} size="small" readOnly />}
      </Box>
      {data.buy_action && onAction && (
        <>
          <Button variant="contained" size="small" fullWidth disabled={act.phase === 'busy'}
            aria-label={`${addLabel}: ${data.name}`}
            sx={{ mt: 1, minHeight: 44, background: ACCENT, '&:hover': { background: ACCENT_HOVER } }}
            onClick={() => run('cart.add', {
              sku: data.sku, product_id: data.product_id, category_id: data.category_id,
              name: data.name, price: data.price, currency: data.currency, qty: 1,
            })}>
            {addLabel}
          </Button>
          <ActionError state={act} />
        </>
      )}
      {data.buy_action && !onAction && (
        <Button variant="contained" size="small" fullWidth
          sx={{ mt: 1, background: ACCENT, '&:hover': { background: ACCENT_HOVER } }}
          onClick={() => window.open(data.buy_action, '_blank')}>
          Buy
        </Button>
      )}
    </Box>
  );
}

function CartOverlay({ data, onAction }) {
  const [act, run] = useActionRunner(onAction);
  const items = data.items || [];
  // Embed: a newer cart (or a placed order) replaced this snapshot.
  const stale = !!(onAction && data.superseded);
  return (
    <Box sx={stale ? { opacity: 0.62 } : undefined}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 1 }}>
        <ShoppingCartIcon sx={{ fontSize: 20, color: ACCENT }} />
        <Typography variant="subtitle2" sx={{ fontWeight: 600 }}>Cart</Typography>
      </Box>
      {onAction && items.length === 0 && (
        <Typography variant="body2" sx={{ color: 'rgba(255,255,255,0.7)' }}>Your cart is empty.</Typography>
      )}
      {items.map((item, i) => (
        <Box key={i} sx={{ display: 'flex', justifyContent: 'space-between', gap: 1, py: 0.3 }}>
          <Typography variant="body2" sx={{ color: 'rgba(255,255,255,0.8)', minWidth: 0, overflowWrap: 'anywhere' }}>
            {item.qty ? `${item.qty} × ` : ''}{item.name}
          </Typography>
          <Typography variant="body2" sx={{ color: ACCENT, whiteSpace: 'nowrap' }}>{typeof item.price === 'number' ? showMoney(item.price, data.currency) : item.price}</Typography>
        </Box>
      ))}
      <Box sx={{ borderTop: '1px solid rgba(255,255,255,0.1)', mt: 1, pt: 1, display: 'flex', justifyContent: 'space-between' }}>
        <Typography variant="body2" sx={{ fontWeight: 600 }}>Total</Typography>
        <Typography variant="body2" sx={{ fontWeight: 700, color: ACCENT }}>{showMoney(data.total, data.currency)}</Typography>
      </Box>
      {stale && (
        <Typography variant="caption" sx={{ display: 'block', mt: 1, color: 'rgba(255,255,255,0.85)' }}>
          {data.ordered ? 'Ordered ✓' : 'Updated — see the latest cart below'}
        </Typography>
      )}
      {data.checkout_action && !stale && (
        <Button variant="contained" size="small" fullWidth
          disabled={onAction ? (act.phase === 'busy' || items.length === 0) : undefined}
          onClick={onAction ? () => run('checkout.start', { items, total: data.total, currency: data.currency }) : undefined}
          sx={{ mt: 1, minHeight: onAction ? 44 : undefined, background: ACCENT, '&:hover': { background: ACCENT_HOVER } }}>
          {onAction && act.phase === 'busy' ? 'Opening checkout…' : 'Checkout'}
        </Button>
      )}
      <ActionError state={act} />
    </Box>
  );
}

function CheckoutOverlay({ data, onAction }) {
  const [act, run] = useActionRunner(onAction);
  const count = data.items_count || (Array.isArray(data.items) ? data.items.length : 0);
  const total = showMoney(data.total || data.amount, data.currency);
  return (
    <Box>
      <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 1 }}>Confirm Payment</Typography>
      <Typography variant="body2" sx={{ color: 'rgba(255,255,255,0.7)', mb: 1 }}>
        {count} items &middot; {total}
      </Typography>
      {data.payment_methods && (
        <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap', mb: 1 }}>
          {data.payment_methods.map((m, i) => <Chip key={i} label={m} size="small" sx={{ color: '#fff', borderColor: 'rgba(255,255,255,0.2)' }} variant="outlined" />)}
        </Box>
      )}
      {onAction && (data.paid || data.cancelled) ? (
        <Typography role="status" variant="body2" sx={{ fontWeight: 600, color: data.paid ? SUCCESS : 'rgba(255,255,255,0.7)' }}>
          {data.paid ? `Paid ✓${data.order_id ? ` · Order ${data.order_id}` : ''}` : 'Payment cancelled'}
        </Typography>
      ) : onAction && data.approval_action ? (
        // AP2: the approval card is the one place to pay, so this card
        // does not offer a second "Pay" button.
        <Typography variant="body2" sx={{ color: 'rgba(255,255,255,0.78)' }}>
          Waiting for your approval to pay.
        </Typography>
      ) : onAction ? (
        // Embed: the host bridge carries the confirm (AP2 -> host payment
        // rails with a user gesture); an agent-supplied URL is never fetched.
        <>
          <Button variant="contained" fullWidth disabled={act.phase === 'busy' || act.phase === 'done'}
            onClick={() => run('checkout.confirm', data)}
            sx={{ minHeight: 44, background: SUCCESS, '&:hover': { background: '#27AE60' } }}>
            {{ idle: `Pay ${total}`, busy: 'Waiting for approval…', done: 'Paid ✓', error: `Try again · Pay ${total}` }[act.phase]}
          </Button>
          <ActionError state={act} />
        </>
      ) : (
        <Button variant="contained" fullWidth
          sx={{ background: SUCCESS, '&:hover': { background: '#27AE60' } }}
          onClick={() => data.confirm_action && fetch(data.confirm_action, { method: 'POST' })}>
          Confirm Payment
        </Button>
      )}
    </Box>
  );
}

function PaymentStatusOverlay({ data }) {
  const icons = { success: <CheckCircleIcon sx={{ fontSize: 40, color: SUCCESS }} />, pending: <HourglassEmptyIcon sx={{ fontSize: 40, color: '#F39C12' }} />, error: <ErrorIcon sx={{ fontSize: 40, color: ERROR_RED }} /> };
  return (
    <Box sx={{ textAlign: 'center' }}>
      {icons[data.status] || icons.pending}
      <Typography variant="subtitle2" sx={{ fontWeight: 600, mt: 1, textTransform: 'capitalize' }}>{data.status}</Typography>
      {data.amount && <Typography variant="h6" sx={{ fontWeight: 700, color: ACCENT }}>{data.amount}</Typography>}
      {data.method && <Typography variant="caption" sx={{ color: 'rgba(255,255,255,0.5)' }}>via {data.method}</Typography>}
    </Box>
  );
}

function OrderTrackingOverlay({ data }) {
  return (
    <Box>
      <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 1 }}>Order {data.order_id || ''}</Typography>
      {(data.steps || []).map((step, i) => (
        <Box key={i} sx={{ display: 'flex', alignItems: 'center', gap: 1, py: 0.3 }}>
          {step.completed
            ? <CheckCircleIcon sx={{ fontSize: 16, color: SUCCESS }} />
            : <Box sx={{ width: 16, height: 16, borderRadius: '50%', border: '2px solid rgba(255,255,255,0.3)' }} />}
          <Typography variant="body2" aria-current={step.current ? 'step' : undefined}
            sx={{ color: step.completed ? '#fff' : 'rgba(255,255,255,0.6)', fontWeight: step.current ? 700 : undefined }}>{step.label || step.name}</Typography>
        </Box>
      ))}
      {data.eta && <Typography variant="caption" sx={{ color: INFO_BLUE, mt: 1, display: 'block' }}>ETA: {data.eta}</Typography>}
    </Box>
  );
}

function ComparisonOverlay({ data }) {
  return (
    <Box>
      <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 1 }}>Comparison</Typography>
      <Box sx={{ display: 'flex', gap: 1 }}>
        {(data.apps || []).map((app, i) => (
          <Box key={i} sx={{ flex: 1, p: 1, borderRadius: '8px', background: 'rgba(255,255,255,0.05)', textAlign: 'center' }}>
            <Typography variant="body2" sx={{ fontWeight: 600 }}>{app.name}</Typography>
            {app.rating != null && <Rating value={app.rating} precision={0.5} size="small" readOnly />}
          </Box>
        ))}
      </Box>
      {data.winner && <Typography variant="caption" sx={{ color: SUCCESS, mt: 1, display: 'block' }}>Winner: {data.winner}</Typography>}
    </Box>
  );
}

function ProgressOverlay({ data }) {
  const pct = data.percent ?? data.value ?? 0;
  return (
    <Box>
      <Box sx={{ display: 'flex', justifyContent: 'space-between', mb: 0.5 }}>
        <Typography variant="body2">{data.label || data.title || 'Progress'}</Typography>
        <Typography variant="body2" sx={{ color: ACCENT }}>{Math.round(pct)}%</Typography>
      </Box>
      <LinearProgress variant="determinate" value={pct}
        sx={{ height: 6, borderRadius: 3, backgroundColor: 'rgba(108,99,255,0.15)',
          '& .MuiLinearProgress-bar': { borderRadius: 3, background: `linear-gradient(90deg, ${ACCENT}, #9B59B6)` } }} />
    </Box>
  );
}

function AgentActionOverlay({ data }) {
  const icons = { running: <PlayCircleIcon sx={{ color: INFO_BLUE }} />, completed: <CheckCircleIcon sx={{ color: SUCCESS }} />, error: <ErrorIcon sx={{ color: ERROR_RED }} /> };
  return (
    <Box sx={{ display: 'flex', gap: 1.5, alignItems: 'flex-start' }}>
      {icons[data.status] || icons.running}
      <Box sx={{ flex: 1 }}>
        <Typography variant="body2" sx={{ fontWeight: 600 }}>{data.action || data.title || 'Agent Action'}</Typography>
        <Typography variant="caption" sx={{ color: 'rgba(255,255,255,0.6)' }}>{data.description}</Typography>
        {data.result && <Typography variant="caption" sx={{ color: SUCCESS, display: 'block', mt: 0.5 }}>{data.result}</Typography>}
      </Box>
    </Box>
  );
}

// Why an answer on a card did not go through, in words the owner can act
// on: the server's own reason when it gave one (HARTOS answers
// {status, reason} or {success: false, error}), else the transport error.
function answerFailure(e) {
  const body = (e && e.response && e.response.data) || (e && e.body) || {};
  return String(body.reason || body.error || (e && e.message)
    || 'Your answer did not reach this computer; try again.');
}

// The line a card shows when an answer did not go through.
function AnswerError({ text }) {
  return (
    <Typography variant="caption" role="alert" sx={{display: 'block', color: ERROR_RED, mb: 1}}>
      {text}
    </Typography>
  );
}

// ─── An agent's ask (HARTOS integrations.agent_engine.person_ask) ─────
//
// HARTOS puts one card in front of the person on every surface they have,
// carrying the ask's `ask_id`, and the first answer from any of them goes back
// to the agent that asked: POST /api/agent/approval {ask_id, answer}, the
// caller's Bearer naming who answers (never a body field).  Answered, HARTOS
// sends `ask.answered` {ask_id} to every surface, which drops the card
// (AgentOverlay below).  Reading the ask in the bell is not an answer: its
// notification.read drops nothing.  Closing the card (its X) dismisses the
// ask: POST {ask_id, dismiss: true}, and HARTOS drops it on every surface the
// same way (owner, 2026-11-03: "dismissing a request dismisses").

function bearer() {
  const token = localStorage.getItem('access_token');
  return token ? { Authorization: `Bearer ${token}` } : {};
}

async function refusedReply(res, what) {
  let body = {};
  try { body = await res.json(); } catch { /* not JSON */ }
  return Object.assign(new Error(`${what} (HTTP ${res.status})`), { body });
}

// The one request to the approval door: an ask's answer, its dismissal and a
// plain approval's decision differ only in the body and in what a refusal
// means to each caller.
function postApproval(body) {
  return fetch(`${API_BASE_URL}/api/agent/approval`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...bearer() },
    body: JSON.stringify(body),
  });
}

// Asks this window answered or dismissed (from its card or from the chat):
// their ask.answered drop is this window's own, so an in-chat ask's bubble
// says "Answered here." (or "Dismissed here." for a dismissal,
// dismissedHere), and every mounted overlay lets the ask go the moment
// HARTOS takes the answer.  Marked before the POST (the drop can arrive
// first) and unmarked if an answer is refused.
const answeredHere = new Set();
// Of those, the ones dismissed (the X), not answered: their bubble says so.
const dismissedHere = new Set();
const settledListeners = new Set();

function settledHere(askId) {
  settledListeners.forEach((fn) => {
    try { fn(askId); } catch (e) { console.warn('ask settle listener failed', e); }
  });
}

async function answerAsk(askId, answer) {
  // Answered in this window: what HARTOS voices for it is this device's
  // (utils/ttsGuards.shouldPlayPushedClip: only the device used speaks).
  rememberOwnTurn(askId, { last: false });
  answeredHere.add(askId);
  let res;
  try {
    res = await postApproval({ ask_id: askId, answer });
  } catch (err) {
    answeredHere.delete(askId);
    throw err;
  }
  if (!res.ok) {
    answeredHere.delete(askId);
    throw await refusedReply(res, 'The answer was refused');
  }
  settledHere(askId);
}

// The read of one ask by its id (GET /api/agent/approval?ask_id=, HARTOS
// person_ask.read_ask): its card while it is open, else 404 'gone'
// (answered, dismissed, expired, or not this person's).  'open' with the
// card, 'gone', or 'unknown' when HARTOS could not be asked.
async function readAsk(askId) {
  try {
    const res = await fetch(
      `${API_BASE_URL}/api/agent/approval?ask_id=${encodeURIComponent(askId)}`,
      { headers: { ...bearer() } });
    if (res.ok) {
      const card = await res.json();
      if (card && typeof card === 'object' && card.type) {
        return { state: 'open', card: { ...card, ask_id: card.ask_id || askId } };
      }
      return { state: 'unknown' };
    }
    return { state: res.status === 404 || res.status === 410 ? 'gone' : 'unknown' };
  } catch (err) {
    return { state: 'unknown' };
  }
}

// ─── An agent's ask in its own chat (owner 2026-11-23: "ideally when the
// agent is running the question shd be part of chat in all clients") ───
//
// While the asking agent's chat is the one in front (the page's current
// agent is the card's prompt_id, and the card's person is the one signed
// in), its question is a message of that chat, answered there through the
// same door, and this overlay shows no card for it.  When the chat leaves
// the front the open ask comes back here as a card, and goes back into the
// chat when it returns: never both at once.  Only an agent's own question
// goes into the chat: consent and credential asks keep their card, and so
// does any ask with a field that looks like a secret.

const ASK_CHAT_TYPES = new Set(['approval', 'form', 'file_request']);

/**
 * The cards a person answers or acts on.  In the main window (AgentOverlay
 * cardsInChat) each is a message in its agent's chat, never drawn over the
 * chat (owner 2026-12-01 ~13:00 IST: "all the questions shd be part of the
 * agent chat like auto setuo wizards cards and not floating on top of app ...
 * basically the consent cards and all gets embedded into the chat as well
 * and are shown as notifications").  Notifications, toasts and progress stay
 * notices; channel pairing (qr_pair) keeps its card, which it replaces in
 * place as the code rotates.
 */
export const CHAT_CARD_TYPES = new Set([
  'approval', 'form', 'file_request', 'consent_prompt', 'consent.request', 'checkout',
  'product_card', 'cart', 'comparison', 'layout', 'post_preview', 'meet_copilot']);

/**
 * What a card hands its onDismiss when its answer went through (a consent
 * granted or declined, a decision, a form or files sent, a post confirmed).
 * Any other close ("Not now", Cancel, the close) hands nothing of the kind:
 * it puts the card off, and the agent asking again shows it again.  Over
 * the chat both close the card as before; in the chat the first says
 * "Answered here." and the second does not (rv_36c0 on 17a3d4e2, F1).
 */
export const ANSWERED = Object.freeze({answered: true});

/** Whether a card's close says its answer went through (ANSWERED). */
export function closedWithAnswer(arg) {
  return Boolean(arg && arg.answered === true);
}

/**
 * The chat after a card comes into it (Demopage onInlineChatCard): the row
 * of the same card (its msg_id) takes it again, open, wherever it stands;
 * any other card is a new row.  HARTOS sends a waiting ask again with the
 * same msg_id on every look, so a card put off comes back where it was, and
 * a card restored from the saved chat is not shown twice (rv_36c0 on
 * 17a3d4e2, F1 and F2).
 */
export function chatMessagesAfterCard(prev, card) {
  const id = card && card.msg_id;
  const i = id ? prev.findIndex((m) => m && m.type === 'agent_ui'
    && m.component && m.component.msg_id === id) : -1;
  if (i < 0) {
    return [...prev, {type: 'agent_ui', component: card, timestamp: new Date(), sender: 'agent'}];
  }
  const next = [...prev];
  const row = {...prev[i], component: card};
  delete row.cardState; // open again
  next[i] = row;
  return next;
}

/**
 * The chat a card belongs in, as a prompt id: its prompt_id, else an
 * agent_id that is one (digits); '' when it names no agent's chat (a setup
 * or system card, which belongs in the chat in front).
 */
export function cardChatOf(card) {
  if (!card) return '';
  if (card.prompt_id != null && String(card.prompt_id) !== '') return String(card.prompt_id);
  const agent = card.agent_id;
  return agent != null && /^\d+$/.test(String(agent)) ? String(agent) : '';
}
const SECRET_FIELD = /pass(word|code|phrase)?|secret|token|api[\s_-]?key|otp|\bpin\b|cvv|cvc|card[\s_-]?number|credential/i;

/**
 * Whether an ask's card asks for something that looks like a secret.  A
 * credential consent asks for one by its kind (the vault's own test,
 * consentAsks.asksForSecret: its value is typed into the card and stored in
 * the vault), whether or not it lists fields (rv_36c0 on 17a3d4e2, F4).
 */
export function askHasSecret(card) {
  if (card && asksForSecret(card.consent_type)) return true;
  const fields = Array.isArray(card && card.fields) ? card.fields : [];
  return fields.some((f) => f && typeof f === 'object' && (
    /^(password|secret)$/i.test(String(f.type || f.input_type || f.inputType || ''))
    || f.secret === true || f.sensitive === true
    || [f.name, f.key, f.field, f.label].some((v) => typeof v === 'string' && SECRET_FIELD.test(v))));
}

/**
 * Whether `card` is an agent's question a person answers (HARTOS person_ask):
 * it carries its ask id, is one of the kinds a chat answers, and asks for
 * no secret.  The one rule for the chat (askBelongsInChat) and the floating
 * window (VoiceOrbPage, design_1125 A).
 */
export function isAgentQuestion(card) {
  return Boolean(card && card.ask_id
    && ASK_CHAT_TYPES.has(card.type || card.component_type) && !askHasSecret(card));
}

/** How an in-chat ask's bubble ends: these states are final. */
export const ASK_CLOSED_STATES = new Set(['here', 'dismissed', 'elsewhere', 'gone']);

/**
 * The chat message of an ask: its question (the card as the agent sent it,
 * without this overlay's own keys) and, once known, how it closed.  Never an
 * answer: what she types or picks stays in the card's own form and goes to
 * the approval door only.
 */
export function askChatMessage(card) {
  const { _id, _type, ...question } = card || {};
  return {
    type: 'agent_ask',
    askId: question.ask_id,
    component: question,
    content: question.title || '',
    timestamp: new Date(),
  };
}

/**
 * The chat's messages after one onChatAsk event (Demopage's handleChatAsk
 * applies it with setMessages): an ask now 'open' in the chat gets its
 * message once; a closed one (ASK_CLOSED_STATES) records how it closed, once
 * (the list is unchanged when it already says so); any other state leaves the
 * messages as they are.
 */
export function chatMessagesAfterAsk(prev, { askId, state, card } = {}) {
  const list = Array.isArray(prev) ? prev : [];
  if (!askId) return list;
  const isIt = (m) => m && m.type === 'agent_ask' && m.askId === askId;
  if (state === 'open') {
    return list.some(isIt) ? list : [...list, askChatMessage(card)];
  }
  if (ASK_CLOSED_STATES.has(state)) {
    if (!list.some((m) => isIt(m) && m.closed !== state)) return list;
    return list.map((m) => (isIt(m) ? { ...m, closed: state } : m));
  }
  return list;
}

/**
 * `messages` with a message put back for every ask open in the chat
 * (`askStates` entries in state 'open', from onChatAsk) that it lacks, in
 * the order of askStates; `messages` itself when none is missing.  What
 * Demopage's agent switch loads its stored history through: the history
 * replaced the chat 100 ms after the overlay had moved the ask into it, and
 * HARTOS does not send an ask again (review of a038f23a).
 */
export function withOpenChatAsks(messages, askStates) {
  const list = Array.isArray(messages) ? messages : [];
  const have = new Set(list.filter((m) => m && m.type === 'agent_ask').map((m) => m.askId));
  const missing = Object.entries(askStates || {})
    .filter(([askId, s]) => s && s.state === 'open' && s.card && !have.has(askId))
    .map(([, s]) => askChatMessage(s.card));
  return missing.length ? [...list, ...missing] : list;
}

/** Dismiss ask `askId` everywhere, as her: the card's X, also in the chat. */
export function dismissAskEverywhere(askId) {
  return dismissAsk(askId);
}

/**
 * What a closed ask's bubble says, by how it closed.  A drop this window did
 * not make is neutral: the same drop comes for an answer on another device,
 * an expiry and a finished CREATE run (review of a038f23a).
 */
export function askClosedText(state) {
  switch (state) {
    case 'here': return 'Answered here.';
    case 'dismissed': return 'Dismissed here.';
    case 'elsewhere': return 'This question is closed.';
    case 'gone': return 'No longer open: it was answered, dismissed or has expired.';
    case 'unknown': return 'Could not check whether this question is still open.';
    case 'moved': return 'Waiting for your answer on its card.';
    // Put off with the card's Later: no card shows until the period ends.
    case 'later': return `Put off for now: it comes back in ${minutesText(ASK_LATER_MS)}.`;
    default: return 'Checking whether this question is still open...';
  }
}

/** A period in whole minutes, said right: "1 minute", "5 minutes". */
export function minutesText(ms) {
  const minutes = Math.round(ms / 60000);
  return `${minutes} minute${minutes === 1 ? '' : 's'}`;
}

/**
 * Whether `card` is shown in the chat in front (`chat`: {promptId, userId},
 * or null when no agent chat is in front).
 */
export function askBelongsInChat(card, chat) {
  if (!isAgentQuestion(card) || !chat || !chat.promptId) return false;
  if (card.prompt_id == null || String(card.prompt_id) !== String(chat.promptId)) return false;
  // On a surface more than one person signs in to, only her own asks.
  if (card.user_id != null && card.user_id !== ''
      && String(card.user_id) !== String(chat.userId || '')) return false;
  return true;
}

/**
 * Later on an ask, from this window: HARTOS puts it off on every surface
 * (ask.later {ask_id, until} on her topic and SSE, and a data-only push to
 * her phones) and sends it again everywhere when the period ends (owner
 * 2026-12-10: "Later means at all places").  An agent's question goes by its
 * ask_id (person_ask.later_ask, through the approval door); a consent ask by
 * its row id, the note's request_id (consent_service.put_off_ask).  The ask
 * stays open.  A refusal is only logged: the card is off this screen either
 * way and comes back here by itself when the period ends.
 */
export function putOffEverywhere(card) {
  if (!card) return Promise.resolve();
  let send = null;
  if (card.ask_id) {
    send = () => postApproval({ ask_id: card.ask_id, later: true }).then((res) => {
      if (!res.ok) console.warn(`ask ${card.ask_id}: the Later was refused (HTTP ${res.status})`);
    });
  } else if (card.type === 'consent.request' && card.request_id) {
    send = () => consentApi.later({ request_id: card.request_id });
  }
  return send ? Promise.resolve().then(send)
    .catch((err) => console.warn('the Later did not reach HARTOS', err))
    : Promise.resolve();
}

// The person closed the ask's card here with its X (Dismiss): every surface
// drops it.  The card goes from this screen whatever HARTOS answers (an ask
// already answered or gone elsewhere is closed there too), so a refusal is
// only logged.  "Later" is not this: it puts the ask off on every surface
// and it comes back (putOffEverywhere).
function dismissAsk(askId) {
  answeredHere.add(askId);
  dismissedHere.add(askId);
  settledHere(askId);
  return postApproval({ ask_id: askId, dismiss: true }).then((res) => {
    if (!res.ok) console.warn(`ask ${askId}: the dismissal was refused (HTTP ${res.status})`);
  }).catch((err) => console.warn(`ask ${askId}: the dismissal did not reach HARTOS`, err));
}

// One picked file into the desktop's one upload store, for the ask, through
// the same door chat attachments use (Nunba desktop/file_sync).  The door
// takes the purpose (her reel clip, logo, song) from the open ask, not from
// the page.  Answers its file id.
async function sendAskedFile(file, askId) {
  const form = new FormData();
  form.append('file', file, file.name);
  form.append('ask_id', askId);
  const res = await fetch(`${API_BASE_URL}/api/chat-sync/files/push`, {
    method: 'POST', headers: bearer(), body: form,
  });
  if (!res.ok) throw await refusedReply(res, `${file.name} was not sent`);
  const body = await res.json();
  return body.file_id;
}

// What the picker offers for the ask's `accept`; the store decides the exact
// types each purpose takes and refuses the rest.
const ACCEPT_FOR = { video: 'video/*', image: 'image/*', audio: 'audio/*' };

function FileRequestOverlay({ data, onDismiss, onAction }) {
  const inputRef = useRef(null);
  // null, {sent, total} while her files go up, or 'answering'.
  const [phase, setPhase] = useState(null);
  const [error, setError] = useState(data.ask_id ? null
    : 'This request cannot be answered (it names no ask). Please report it.');
  const max = Number.isInteger(data.max_files) && data.max_files > 0 ? data.max_files : 10;
  const busy = phase !== null;

  // In an embed (onAction: a host page's session) her files have no road to
  // the store the ask names: the picks go to her desktop's store, which only
  // her own devices reach.  The card says where to answer instead of
  // offering a picker whose uploads would go nowhere.
  if (onAction) {
    return (
      <Box data-testid="liquid-file-request">
        <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 0.5 }}>
          {data.title || 'Your agent asks for files'}
        </Typography>
        <Typography variant="body2" sx={{ color: 'rgba(255,255,255,0.7)' }}>
          Answer this in the Nunba app on your desktop or phone.
        </Typography>
      </Box>
    );
  }

  const onPicked = async (e) => {
    const files = Array.from(e.target.files || []).slice(0, max);
    e.target.value = '';
    if (!files.length || busy || !data.ask_id) return;
    setError(null);
    const xids = [];
    try {
      for (let i = 0; i < files.length; i += 1) {
        setPhase({ sent: i, total: files.length });
        xids.push(await sendAskedFile(files[i], data.ask_id));
      }
      setPhase('answering');
      await answerAsk(data.ask_id, { xids });
    } catch (err) {
      console.error('[file_request] not answered', err);
      setError(answerFailure(err));
      setPhase(null);
      return;
    }
    setPhase(null);
    onDismiss(ANSWERED);
  };

  const label = !busy ? (data.button_label || 'Choose files')
    : phase === 'answering' ? 'Sending your answer…'
      : `Sending ${phase.sent + 1} of ${phase.total}…`;
  return (
    <Box data-testid="liquid-file-request">
      <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 0.5 }}>
        {data.title || 'Your agent asks for files'}
      </Typography>
      {data.description && (
        <Typography variant="body2" sx={{ color: 'rgba(255,255,255,0.7)', mb: 1.5 }}>{data.description}</Typography>
      )}
      {error && <AnswerError text={error} />}
      <input ref={inputRef} type="file" hidden multiple={max > 1} accept={ACCEPT_FOR[data.accept]}
        data-testid="liquid-file-request-input" onChange={onPicked} />
      <Button variant="contained" size="small" fullWidth disabled={busy || !data.ask_id} aria-busy={busy}
        onClick={() => inputRef.current && inputRef.current.click()}
        sx={{ background: ACCENT, '&:hover': { background: ACCENT_HOVER } }}>
        {label}
      </Button>
    </Box>
  );
}

function ApprovalOverlay({ data, onDismiss, onAction, onLater, inChat }) {
  const [act, run] = useActionRunner(onAction);
  // Which decision is on its way, and why the last one did not go through.
  // The card closes only once HARTOS has the answer: its .catch(() => {})
  // used to close it on a 404 or a 500 too, so an answer nobody recorded
  // looked exactly like one that was.
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);
  // What the person types as the answer to an agent's ask, beside its buttons.
  const [typed, setTyped] = useState('');

  // Camera consent → useCameraConsent (hooks/useCameraConsent.js) listens
  // for this event on both chat surfaces, and useConsentedCameraStream
  // opens the WS to VisionService :5460 and pipes JPEG frames at ~1fps.  The server protocol is
  // (user_id digit, 'video_start', binary frames) — not JSON.
  const applyCamera = (decision) => {
    const _action = String(data.action || '').toLowerCase();
    if (!_action.includes('camera') && !_action.includes('video')) return;
    try {
      window.dispatchEvent(new CustomEvent(NUNBA_CAMERA_CONSENT, {
        detail: {
          approved: decision === 'approve',
          user_id: data.user_id || data.agent_id,
        },
      }));
    } catch { /* CustomEvent unavailable (older WebView) */ }
  };

  const postDecision = async (decision) => {
    if (onAction) {
      // Embed: the session decides (AP2 goes through the host first).  The
      // card stays up with its error if the decision did not land.
      const res = await run('approval.decide', { ...data, decision });
      if (!res || res.ok !== false) onDismiss(ANSWERED);
      return;
    }
    if (busy) return;
    setBusy(decision);
    setError(null);
    try {
      if (data.ask_id) {
        // An agent's ask: the decision is its answer, back to the agent.
        await answerAsk(data.ask_id, { decision });
      } else {
        // The node names the approver from the caller's Bearer (never the body).
        const res = await postApproval({ agent_id: data.agent_id, action: data.action, decision });
        if (!res.ok) throw await refusedReply(res, 'The answer was refused');
      }
    } catch (e) {
      console.error('[approval] decision not recorded', e);
      setError(answerFailure(e));
      setBusy(null);
      return;
    }
    // An ask's answer goes to the agent and nowhere else: it never turns the
    // camera on (its action words are the agent's own).
    if (!data.ask_id) applyCamera(decision);
    setBusy(null);
    onDismiss(ANSWERED);
  };

  // An agent's ask also takes a typed answer, beside its buttons (owner
  // 2026-11-23: every ask card takes a typed answer as well as its options,
  // on every client).  It goes through the same door as a button: HARTOS
  // keeps any answer that names no secret (person_ask._answer_problem) and
  // the step waiting on the ask reads it as given.  A plain approval (no
  // ask_id) records only approve or deny, so it has no box.
  const postTyped = async () => {
    const text = typed.trim();
    if (!text || busy || !data.ask_id) return;
    setBusy('typed');
    setError(null);
    try {
      await answerAsk(data.ask_id, { text });
    } catch (e) {
      console.error('[approval] typed answer not recorded', e);
      setError(answerFailure(e));
      setBusy(null);
      return;
    }
    setBusy(null);
    setTyped('');
    onDismiss(ANSWERED);
  };

  // `options` labels the three choices POSITIONALLY: [approve, deny, defer].
  // A missing or non-string entry keeps that button's default label, so the
  // button SET never shrinks.  Producers use it to say what the choice
  // MEANS: the game-sound card offers 'Keep it' / 'Compose another'.
  // Only approve | deny are answers /api/agent/approval records; HARTOS
  // refuses 'later' with 400, so on a plain approval the defer button closes
  // the card and sends nothing (the producer asks again).  On an agent's ask
  // it puts the ask off on every surface (onLater: AgentOverlay.putOff,
  // putOffEverywhere; owner 2026-12-10 "Later means at all places"): it stays
  // open and comes back everywhere unless she answers or dismisses it
  // meanwhile.  Only the X dismisses an ask everywhere.
  const later = () => {
    if (data.ask_id && onLater) onLater();
    else if (onDismiss) onDismiss();
  };
  const label = (i, dflt) => {
    const o = Array.isArray(data.options) ? data.options[i] : null;
    return (typeof o === 'string' && o) ? o : dflt;
  };

  return (
    <Box>
      <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 0.5 }}>{data.title || 'Approval Required'}</Typography>
      <Typography variant="body2" sx={{ color: 'rgba(255,255,255,0.7)', mb: 1.5 }}>{data.description}</Typography>
      {error && <AnswerError text={error} />}
      <Box sx={{ display: 'flex', gap: 1, flexWrap: onAction ? 'wrap' : undefined }}>
        <Button variant="contained" size="small" disabled={Boolean(busy) || act.phase === 'busy'} aria-busy={busy === 'approve'} sx={{ background: SUCCESS, flex: 1, minHeight: onAction ? 44 : undefined, '&:hover': { background: '#27AE60' } }} onClick={() => postDecision('approve')}>{act.phase === 'busy' ? 'Working…' : label(0, 'Approve')}</Button>
        <Button variant="outlined" size="small" disabled={Boolean(busy) || act.phase === 'busy'} aria-busy={busy === 'deny'} sx={{ color: ERROR_RED, borderColor: ERROR_RED, flex: 1, minHeight: onAction ? 44 : undefined }} onClick={() => postDecision('deny')}>{label(1, 'Deny')}</Button>
        {/* In the chat the question is part of the chat: no Later there. */}
        {!inChat && (
          <Button variant="outlined" size="small" disabled={Boolean(busy) || act.phase === 'busy'} sx={{ color: onAction ? 'rgba(255,255,255,0.7)' : 'rgba(255,255,255,0.5)', borderColor: 'rgba(255,255,255,0.2)', minHeight: onAction ? 44 : undefined }} onClick={onAction ? () => postDecision('later') : later}>{label(2, 'Later')}</Button>
        )}
      </Box>
      {data.ask_id && !onAction && (
        <Box component="form" onSubmit={(e) => { e.preventDefault(); postTyped(); }}
          sx={{ display: 'flex', gap: 1, mt: 1 }}>
          <TextField size="small" fullWidth placeholder="Or type your answer" value={typed}
            disabled={Boolean(busy)} inputProps={{ 'aria-label': 'Type your answer' }}
            onChange={(e) => { setError(null); setTyped(e.target.value); }}
            sx={{ '& .MuiInputBase-root': { color: '#fff', background: 'rgba(255,255,255,0.05)' } }} />
          <Button type="submit" variant="outlined" size="small" aria-busy={busy === 'typed'}
            disabled={Boolean(busy) || !typed.trim()}
            sx={{ color: ACCENT, borderColor: 'rgba(140,130,255,0.45)' }}>Send</Button>
        </Box>
      )}
      <ActionError state={act} />
    </Box>
  );
}

function ChartOverlay({ data }) {
  const items = data.data || data.items || [];
  const max = Math.max(...items.map(d => d.value || 0), 1);
  return (
    <Box>
      {data.title && <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 1 }}>{data.title}</Typography>}
      {items.map((d, i) => (
        <Box key={i} sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 0.5 }}>
          <Typography variant="caption" sx={{ width: 60, textAlign: 'right', color: 'rgba(255,255,255,0.6)' }}>{d.label}</Typography>
          <Box sx={{ flex: 1, height: 12, borderRadius: 6, background: 'rgba(255,255,255,0.05)' }}>
            <Box sx={{ width: `${(d.value / max) * 100}%`, height: '100%', borderRadius: 6, background: `linear-gradient(90deg, ${ACCENT}, #9B59B6)` }} />
          </Box>
          <Typography variant="caption" sx={{ width: 30, color: ACCENT }}>{d.value}</Typography>
        </Box>
      ))}
    </Box>
  );
}

function CodeOverlay({ data }) {
  return (
    <Box>
      {data.filename && <Typography variant="caption" sx={{ color: ACCENT, mb: 0.5, display: 'block' }}>{data.filename}</Typography>}
      <Box component="pre" sx={{ background: '#1a1a2e', p: 1.5, borderRadius: '8px', overflowX: 'auto', fontSize: '0.75rem', fontFamily: 'monospace', color: '#e0e0e0', m: 0, maxHeight: 200 }}>
        <code>{data.code || data.content}</code>
      </Box>
    </Box>
  );
}

function MarkdownOverlay({ data }) {
  const text = data.content || data.text || '';
  const html = text
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/\*(.+?)\*/g, '<em>$1</em>')
    .replace(/\[(.+?)\]\((.+?)\)/g, '<a href="$2" target="_blank" style="color:#64C8FF">$1</a>')
    .replace(/^- (.+)$/gm, '<li>$1</li>')
    .replace(/(<li>.*<\/li>)/s, '<ul>$1</ul>')
    .replace(/\n/g, '<br/>');
  return <Typography variant="body2" sx={{ color: 'rgba(255,255,255,0.85)' }} dangerouslySetInnerHTML={{ __html: DOMPurify.sanitize(html) }} />;
}

function MediaOverlay({ data }) {
  // `src` is the media component's declared prop (HARTOS COMPONENT_TYPES
  // ['media']) and what its producer, the game-sound review card, sends.
  // Reading `url` left that card's player with no source.
  const src = data.src;
  const t = data.media_type || (src?.match(/\.(mp4|webm)/) ? 'video' : src?.match(/\.(mp3|wav|ogg)/) ? 'audio' : 'image');
  if (t === 'video') return <Box component="video" controls src={src} sx={{ width: '100%', borderRadius: '8px' }} />;
  if (t === 'audio') return <Box component="audio" controls src={src} sx={{ width: '100%' }} />;
  return <Box component="img" src={src} alt={data.alt || ''} sx={{ width: '100%', borderRadius: '8px' }} />;
}

function MetricOverlay({ data }) {
  const arrows = { up: <TrendingUpIcon sx={{ color: SUCCESS }} />, down: <TrendingDownIcon sx={{ color: ERROR_RED }} />, flat: <TrendingFlatIcon sx={{ color: 'rgba(255,255,255,0.4)' }} /> };
  return (
    <Box sx={{ textAlign: 'center' }}>
      <Typography sx={{ fontSize: 32, fontWeight: 700, color: ACCENT }}>{data.value}</Typography>
      <Typography variant="body2" sx={{ color: 'rgba(255,255,255,0.6)' }}>{data.label}</Typography>
      {data.trend && <Box sx={{ mt: 0.5 }}>{arrows[data.trend] || arrows.flat}</Box>}
    </Box>
  );
}

// Form submits HARTOS handles on this side, with no server round trip.
// Invite_Friend's share card names `copy_invite_url` and carries the link
// as its read-only field's value.
const LOCAL_SUBMIT_ACTIONS = {
  copy_invite_url: (values) => navigator.clipboard.writeText(values.invite_url || ''),
};

// The provider's portal a form names in `external_url` (HARTOS channel
// metadata, e.g. the Discord developer portal), where the person gets the
// token the form asks for.  Only an http(s) address is offered.
function portalUrl(url) {
  if (typeof url !== 'string') return null;
  try {
    const u = new URL(url);
    return (u.protocol === 'https:' || u.protocol === 'http:') ? u : null;
  } catch {
    return null;
  }
}

function FormOverlay({ data, onDismiss, onAction }) {
  // Fields may arrive pre-filled (`value`) or with a default: start from
  // those, so a read-only field shows what the producer sent.
  const [values, setValues] = useState(() => Object.fromEntries(
    (data.fields || [])
      .filter((f) => f && f.name && (f.value != null || f.default != null))
      .map((f) => [f.name, f.value != null ? f.value : f.default]),
  ));
  // Embed only: the per-field errors the host answers a submit with.
  const [errors, setErrors] = useState({});
  const [act, run] = useActionRunner(onAction);
  // App only: the embed never opens an agent-supplied URL.
  const portal = onAction ? null : portalUrl(data.external_url);
  // The card closes only once the server took the values.  It used to post
  // with a bare fetch (no Bearer token, so the auth-required channel routes
  // answered 401), swallow the result and close anyway: a typed bot token
  // vanished with nothing on screen.  Same contract as the approval card.
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const handleSubmit = async () => {
    if (onAction) {
      // Embed: the host bridge carries the submit; the card never posts to
      // an agent-supplied URL.
      const res = await run('form.submit', { action: data.action, values, form: data });
      setErrors((res && res.fieldErrors) || {});
      if (res && res.ok !== false) onDismiss(ANSWERED);
      return;
    }
    if (busy) return;
    const local = LOCAL_SUBMIT_ACTIONS[data.submit_action];
    if (data.ask_id) {
      // An agent's ask: the values are its answer, back to the agent.
      setBusy(true);
      setError(null);
      try {
        await answerAsk(data.ask_id, { values });
      } catch (e) {
        console.error('[form] ask not answered', e);
        setError(answerFailure(e));
        setBusy(false);
        return;
      }
      setBusy(false);
      onDismiss(ANSWERED);
      return;
    }
    if (!data.action && !local) {
      // A form with nowhere to send its values is a producer bug; say so
      // rather than pretend the values went somewhere.
      console.error('[form] card has no action; values not sent', data);
      setError('This form cannot be submitted (no destination). Please report it.');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      if (data.action) {
        await agentFormApi.submit(data.action, values);
      } else {
        await local(values);
      }
    } catch (e) {
      console.error('[form] submit failed', e);
      setError(answerFailure(e));
      setBusy(false);
      return;
    }
    setBusy(false);
    onDismiss(ANSWERED);
  };
  return (
    <Box>
      {data.title && <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 1 }}>{data.title}</Typography>}
      {portal && (
        <Button size="small" variant="outlined" fullWidth
          onClick={() => window.open(portal.href, '_blank', 'noopener,noreferrer')}
          sx={{ mb: 1, textTransform: 'none', color: INFO_BLUE, borderColor: 'rgba(100,200,255,0.4)' }}>
          {`Open ${portal.host}`}
        </Button>
      )}
      {(data.fields || []).map((f, i) => (
        <TextField key={i} label={f.label || f.name} size="small" fullWidth
          type={f.secret ? 'password' : (f.type === 'textarea' ? 'text' : (f.type || 'text'))} required={f.required}
          multiline={f.type === 'textarea' || undefined} minRows={f.type === 'textarea' ? 3 : undefined}
          placeholder={f.placeholder}
          inputProps={f.inputMode ? { inputMode: f.inputMode } : undefined}
          InputProps={{ readOnly: Boolean(f.readonly) }}
          disabled={onAction ? act.phase === 'done' : undefined}
          error={!!errors[f.name]} helperText={errors[f.name] || f.help || undefined}
          InputLabelProps={f.type === 'date' ? { shrink: true } : undefined}
          value={values[f.name] || ''}
          onChange={e => {
            setError(null);
            setValues(v => ({ ...v, [f.name]: e.target.value }));
          }}
          sx={{ mb: 1, '& .MuiInputBase-root': { color: '#fff', background: 'rgba(255,255,255,0.05)' }, '& .MuiInputLabel-root': { color: onAction ? 'rgba(255,255,255,0.72)' : 'rgba(255,255,255,0.5)' }, '& .MuiFormHelperText-root': { color: 'rgba(255,255,255,0.45)' }, '& .MuiFormHelperText-root.Mui-error': { color: ERROR_RED } }} />
      ))}
      {error && <AnswerError text={error} />}
      <Button variant="contained" size="small" fullWidth
        disabled={onAction ? (act.phase === 'busy' || act.phase === 'done') : busy}
        aria-busy={onAction ? act.phase === 'busy' : busy}
        sx={{ minHeight: onAction ? 44 : undefined, background: ACCENT, '&:hover': { background: ACCENT_HOVER } }} onClick={handleSubmit}>
        {onAction && act.phase === 'busy' ? 'Submitting…' : onAction && act.phase === 'done' ? 'Done ✓' : (data.submit_label || 'Submit')}
      </Button>
      <ActionError state={act} />
    </Box>
  );
}

function ListOverlay({ data }) {
  const Tag = data.ordered ? 'ol' : 'ul';
  return (
    <Box>
      {data.title && <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 0.5 }}>{data.title}</Typography>}
      <Box component={Tag} sx={{ pl: 2, m: 0, color: 'rgba(255,255,255,0.8)', '& li': { mb: 0.3, fontSize: '0.85rem' } }}>
        {(data.items || []).map((item, i) => <li key={i}>{typeof item === 'string' ? item : item.text || item.label}</li>)}
      </Box>
    </Box>
  );
}

function LayoutOverlay({ data, navigate, onDismiss, onAction, onLater }) {
  return (
    <Box sx={{ display: 'flex', flexDirection: data.direction || 'column', gap: data.gap || 1 }}>
      {(data.children || []).map((child, i) => (
        <Box key={i}><OverlayContent data={child} navigate={navigate} onDismiss={onDismiss} onAction={onAction} onLater={onLater} /></Box>
      ))}
    </Box>
  );
}

function MeetCopilotOverlay({ data, onDismiss }) {
  const stateColors = { live: SUCCESS, paused: '#F39C12', ended: 'rgba(255,255,255,0.4)' };
  const stateColor = stateColors[data.state] || INFO_BLUE;
  const lines = Array.isArray(data.transcript_lines) ? data.transcript_lines : [];
  const decisions = Array.isArray(data.decisions) ? data.decisions : [];
  const actionItems = Array.isArray(data.action_items) ? data.action_items : [];
  const participants = Array.isArray(data.participants) ? data.participants : [];

  const handleLeave = () => {
    if (data.call_id) {
      fetch(`${API_BASE_URL}/api/social/agent/leave-room`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ call_id: data.call_id }),
      }).catch(() => {});
    }
    onDismiss && onDismiss();
  };

  return (
    <Box sx={{ minWidth: 280 }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 0.75 }}>
        <Box sx={{ width: 8, height: 8, borderRadius: '50%', background: stateColor,
                   boxShadow: data.state === 'live' ? `0 0 8px ${stateColor}` : 'none' }} />
        <Typography variant="subtitle2" sx={{ fontWeight: 600, flex: 1 }}>
          {data.platform || 'meet'}{data.room_id ? ` · ${data.room_id}` : ''}
        </Typography>
        <Chip size="small" label={data.agent_role || 'co-pilot'}
              sx={{ background: 'rgba(108,99,255,0.2)', color: ACCENT, fontSize: '0.65rem' }} />
      </Box>
      {participants.length > 0 && (
        <Typography variant="caption" sx={{ color: 'rgba(255,255,255,0.5)', display: 'block', mb: 0.5 }}>
          {participants.length} participant{participants.length === 1 ? '' : 's'}
        </Typography>
      )}
      {lines.length > 0 && (
        <Box sx={{ mb: 1, maxHeight: 140, overflowY: 'auto', background: 'rgba(0,0,0,0.25)',
                   borderRadius: '8px', p: 1, fontSize: '0.8rem' }}>
          {lines.slice(-10).map((line, i) => (
            <Box key={i} sx={{ mb: 0.4, color: 'rgba(255,255,255,0.85)' }}>
              {line.speaker && (
                <Typography component="span" sx={{ fontWeight: 600, color: ACCENT, mr: 0.5, fontSize: '0.75rem' }}>
                  {line.speaker}:
                </Typography>
              )}
              <Typography component="span" sx={{ fontSize: '0.8rem' }}>{line.text || line}</Typography>
            </Box>
          ))}
        </Box>
      )}
      {decisions.length > 0 && (
        <Box sx={{ mb: 1 }}>
          <Typography variant="caption" sx={{ color: SUCCESS, fontWeight: 600, display: 'block', mb: 0.25 }}>
            Decisions
          </Typography>
          <Box component="ul" sx={{ pl: 2, m: 0, '& li': { fontSize: '0.78rem', mb: 0.2, color: 'rgba(255,255,255,0.85)' } }}>
            {decisions.map((d, i) => <li key={i}>{typeof d === 'string' ? d : d.text}</li>)}
          </Box>
        </Box>
      )}
      {actionItems.length > 0 && (
        <Box sx={{ mb: 1 }}>
          <Typography variant="caption" sx={{ color: INFO_BLUE, fontWeight: 600, display: 'block', mb: 0.25 }}>
            Action items
          </Typography>
          <Box component="ul" sx={{ pl: 2, m: 0, '& li': { fontSize: '0.78rem', mb: 0.2, color: 'rgba(255,255,255,0.85)' } }}>
            {actionItems.map((a, i) => <li key={i}>{typeof a === 'string' ? a : a.text}</li>)}
          </Box>
        </Box>
      )}
      <Button size="small" fullWidth variant="outlined"
              sx={{ borderColor: ERROR_RED, color: ERROR_RED, '&:hover': { borderColor: ERROR_RED, background: 'rgba(255,107,107,0.08)' } }}
              onClick={handleLeave}>
        Leave meet
      </Button>
    </Box>
  );
}

// ─── QR pairing overlay ──────────────────────────────────────────────
//
// Renders a QR code the user scans with their existing client app
// (WhatsApp → Linked devices, Telegram → Devices, Discord → Authorize).
// Driven by HARTOS's `agent_ui_update({type: 'qr_pair', qr, channel,
// title, help})` emitted from `_wire_qr_pair_emitter` after a successful
// register_channel for any auth_method='qr_session' channel.  Same Liquid
// UI pipe the rest of the overlays use — single emit path, no parallel
// surface.

function QRPairOverlay({ data, onDismiss }) {
  const qr = (data && data.qr) || '';
  const title = (data && data.title) || 'Scan to connect';
  const help = (data && data.help) || (
    'Open the app on your phone, find "Linked devices" or "Devices", '
    + 'and scan this code.'
  );
  // "Link with phone number": for someone whose only device is the phone
  // the QR is on.  HARTOS names the endpoint (pair_code_action); it mints
  // an 8-char code that arrives as a pair_code card.
  const pairAction = data && data.pair_code_action;
  const [byPhone, setByPhone] = useState(false);
  const [phone, setPhone] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const requestCode = async () => {
    if (busy || !phone.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await agentFormApi.submit(pairAction, { phone });
    } catch (e) {
      console.error('[qr_pair] pair-code request failed', e);
      setError(answerFailure(e));
      setBusy(false);
      return;
    }
    setBusy(false);
    if (onDismiss) onDismiss();
  };
  return (
    <Box sx={{ p: 2, textAlign: 'center' }}>
      <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 1.25 }}>
        {title}
      </Typography>
      {qr ? (
        <Box
          sx={{
            display: 'inline-block',
            p: 2,
            bgcolor: '#fff',
            borderRadius: 2,
            boxShadow: '0 4px 18px rgba(0,0,0,0.4)',
          }}
        >
          <QRCodeSVG value={qr} size={220} level="M" includeMargin={false} />
        </Box>
      ) : (
        <Box sx={{ py: 4 }}>
          <Typography variant="body2" sx={{ color: 'rgba(255,255,255,0.7)' }}>
            Generating QR code…
          </Typography>
        </Box>
      )}
      <Typography
        variant="body2"
        sx={{ color: 'rgba(255,255,255,0.7)', mt: 2, lineHeight: 1.4 }}
      >
        {help}
      </Typography>
      {pairAction && byPhone && (
        <Box sx={{ mt: 1.5, textAlign: 'left' }}>
          <TextField label="Your phone number" size="small" fullWidth type="tel"
            value={phone} onChange={(e) => { setError(null); setPhone(e.target.value); }}
            placeholder="+91 90000 00000"
            sx={{ mb: 1, '& .MuiInputBase-root': { color: '#fff', background: 'rgba(255,255,255,0.05)' }, '& .MuiInputLabel-root': { color: 'rgba(255,255,255,0.5)' } }} />
          {error && <AnswerError text={error} />}
          <Button variant="contained" size="small" fullWidth disabled={busy || !phone.trim()}
            aria-busy={busy} onClick={requestCode}
            sx={{ background: ACCENT, '&:hover': { background: '#5A52E0' } }}>
            Send me a code
          </Button>
        </Box>
      )}
      {pairAction && !byPhone && (
        <Button size="small" variant="text" onClick={() => setByPhone(true)}
          sx={{ mt: 1, color: INFO_BLUE, textTransform: 'none' }}>
          Can't scan? Link with phone number
        </Button>
      )}
      {onDismiss && (
        <Button
          size="small"
          variant="text"
          onClick={onDismiss}
          sx={{ mt: 1.5, color: 'rgba(255,255,255,0.5)' }}
        >
          Cancel
        </Button>
      )}
    </Box>
  );
}

// ─── PairCodeOverlay — gateway_qr conversational onboarding ──────────
// Renders the 8-char OTP minted by the Baileys gateway (or any future
// gateway_qr channel).  Payload contract (HARTOS-side: hart_intelligence_
// entry._start_gateway_qr_pair_push):
//   {type:'pair_code', channel, display_name, color, icon, code,
//    expires_in, clipboard_payload, deeplink, instructions}
// Auto-copies code to clipboard on mount so the user can paste straight
// into WhatsApp without needing the explicit Copy button — same UX as
// the mobile RN ConsentOverlayService does via Clipboard.setString.
// Counts down expires_in so the user knows how fresh the code is.
function PairCodeOverlay({ data, onDismiss }) {
  const code = (data && data.code) || '';
  const displayName = (data && data.display_name) || (data && data.channel) || 'channel';
  const color = (data && data.color) || '#25D366';
  const expiresIn = Math.max(0, parseInt((data && data.expires_in) || 60, 10));
  const instructions = (data && data.instructions) || (
    `Open ${displayName} on your phone → Settings → Linked Devices → `
    + 'Link a Device → Link with phone number → paste this code.'
  );
  const deeplink = data && data.deeplink;
  const notificationId = data && data.notification_id;
  const [remaining, setRemaining] = useState(expiresIn);
  const [copied, setCopied] = useState(false);
  // P1-S3 (2026-05-26): when the pair-code expires, mark the
  // sibling Notification row read so the bell doesn't carry an
  // orphan unread entry forever.  Ref-guarded so we fire once per
  // overlay mount even if the countdown re-renders the component.
  const expireDispatchedRef = useRef(false);
  useEffect(() => {
    if (code) {
      // Best-effort silent copy on mount.  navigator.clipboard requires
      // HTTPS or localhost (Nunba's webview is on localhost so this
      // resolves).  Falls back to manual Copy button on insecure origin.
      try {
        navigator.clipboard.writeText(code).then(
          () => setCopied(true),
          () => { /* user can still use Copy button */ },
        );
      } catch { /* legacy webview without Clipboard API */ }
    }
    const interval = setInterval(
      () => setRemaining((r) => (r > 0 ? r - 1 : 0)), 1000,
    );
    return () => clearInterval(interval);
  }, [code]);
  useEffect(() => {
    if (remaining === 0 && notificationId && !expireDispatchedRef.current) {
      expireDispatchedRef.current = true;
      // Fire-and-forget; the bell's optimistic decrement (P1-S2) and
      // the server's 'notification.read' fan-out (P1-S1) handle the
      // UI sync on success.  On failure we just leave the row;
      // user can mark it read manually.
      try {
        notificationsApi.markRead([notificationId]).catch(() => {});
      } catch (_e) { /* noop */ }
    }
  }, [remaining, notificationId]);

  return (
    <Box sx={{ p: 2 }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 1 }}>
        <Box sx={{
          width: 10, height: 10, bgcolor: color, borderRadius: '50%',
          boxShadow: `0 0 10px ${color}80`,
        }} />
        <Typography variant="subtitle2" sx={{ fontWeight: 600 }}>
          Connect {displayName}
        </Typography>
      </Box>
      <Box sx={{
        my: 1.5, p: 2, textAlign: 'center',
        bgcolor: 'rgba(255,255,255,0.04)',
        border: '1px dashed rgba(255,255,255,0.18)',
        borderRadius: 2,
      }}>
        <Typography
          sx={{
            fontFamily: 'monospace', fontSize: 28,
            letterSpacing: 6, fontWeight: 700, color,
          }}
        >
          {code || '••••••••'}
        </Typography>
        <Typography variant="caption" sx={{ color: 'rgba(255,255,255,0.5)' }}>
          {remaining > 0 ? `Expires in ${remaining}s` : 'Expired — request a new code'}
        </Typography>
      </Box>
      <Typography
        variant="body2"
        sx={{ color: 'rgba(255,255,255,0.75)', lineHeight: 1.45 }}
      >
        {instructions}
        {copied && (
          <Typography component="span" sx={{ color, ml: 0.5, fontWeight: 600 }}>
            (copied to clipboard)
          </Typography>
        )}
      </Typography>
      <Box sx={{ display: 'flex', gap: 1, mt: 1.5, justifyContent: 'flex-end' }}>
        <Button
          size="small" variant="outlined"
          onClick={() => {
            try {
              navigator.clipboard.writeText(code).then(() => setCopied(true));
            } catch { /* noop */ }
          }}
          sx={{ borderColor: color, color }}
        >
          {copied ? 'Copied' : 'Copy code'}
        </Button>
        {deeplink && (
          <Button
            size="small" variant="contained"
            onClick={() => { try { window.open(deeplink, '_blank'); } catch {} }}
            sx={{ bgcolor: color, '&:hover': { bgcolor: color, filter: 'brightness(1.1)' } }}
          >
            Open on phone
          </Button>
        )}
        {onDismiss && (
          <Button size="small" variant="text" onClick={onDismiss}
                  sx={{ color: 'rgba(255,255,255,0.5)' }}>
            Dismiss
          </Button>
        )}
      </Box>
    </Box>
  );
}

// ─── ChannelConnectedOverlay — success card emitted by the polling
// thread when HARTOS confirms gateway authenticated:true (and the
// same thread also calls register_channel so Hevolve/Nunba's adapter
// pool + admin Channels page see the binding as active).  Lightweight,
// auto-dismisses after 6s so it doesn't squat the overlay slot.
function ChannelConnectedOverlay({ data, onDismiss }) {
  const displayName = (data && data.display_name) || (data && data.channel) || 'channel';
  const color = (data && data.color) || '#00e89d';
  useEffect(() => {
    const t = setTimeout(() => { if (onDismiss) onDismiss(); }, 6000);
    return () => clearTimeout(t);
  }, [onDismiss]);
  return (
    <Box sx={{
      p: 2, display: 'flex', alignItems: 'center', gap: 1.25,
    }}>
      <Box sx={{
        width: 28, height: 28, borderRadius: '50%',
        bgcolor: color, color: '#000', display: 'flex',
        alignItems: 'center', justifyContent: 'center',
        fontWeight: 700, fontSize: 18,
      }}>✓</Box>
      <Box>
        <Typography variant="subtitle2" sx={{ fontWeight: 600 }}>
          {displayName} connected
        </Typography>
        <Typography variant="caption" sx={{ color: 'rgba(255,255,255,0.6)' }}>
          {(data && data.message) || 'Ready to send and receive.'}
        </Typography>
      </Box>
    </Box>
  );
}

// ─── Router: picks the right renderer ────────────────────────────────

// `onAction(kind, payload)` is optional.  Without it every card behaves as it
// always has in the app.  The <hart-agent> embed passes it so card buttons
// go through the host bridge (cart.add, checkout.start, payment.authorize…)
// instead of opening or POSTing agent-supplied URLs.
export function OverlayContent({ data, onDismiss, navigate, onAction, onLater, inChat }) {
  const type = data.type || data.component_type || 'notification';
  switch (type) {
    case 'notification': return <NotificationCard data={data} navigate={navigate} onDismiss={onDismiss} onLater={onLater} />;
    case 'toast': {
      // HARTOS toast = transient notification — same renderer, default
      // severity 'info' when omitted.  Reuses NotificationCard so the
      // glass + accent + actions plumbing stays a single canonical
      // implementation.
      const toastData = {...data, severity: data.severity || 'info'};
      return <NotificationCard data={toastData} navigate={navigate} onDismiss={onDismiss} />;
    }
    case 'oauth_link': {
      // OAuth handshake prompt — render as a notification with a
      // single navigate action pointing to the provider's authorize
      // URL.  Pattern parallels Liquid UI notification + actions; no
      // new renderer needed.  External http(s) target is honoured by
      // the navigate action via window.open below (kind='external').
      const oauthData = {
        title: data.title || `Sign in to ${data.provider || 'service'}`,
        message: data.description ||
          `Authorize ${data.provider || 'this service'} to continue.`,
        severity: data.severity || 'info',
        actions: data.authorize_url ? [{
          label: `Open ${data.provider || 'sign-in'}`,
          kind: 'external',
          target: data.authorize_url,
        }] : [],
      };
      return <NotificationCard data={oauthData} navigate={navigate} onDismiss={onDismiss} />;
    }
    case 'home_compose':
    case 'home':
      // A composed home is for HartHome (handleEvent drops it): nothing to
      // show here as a layout child either.
      return null;
    case 'product_card': return <ProductCardOverlay data={data} onAction={onAction} />;
    case 'cart': return <CartOverlay data={data} onAction={onAction} />;
    case 'checkout': return <CheckoutOverlay data={data} onAction={onAction} />;
    case 'payment_status': return <PaymentStatusOverlay data={data} />;
    case 'order_tracking': return <OrderTrackingOverlay data={data} />;
    case 'comparison': return <ComparisonOverlay data={data} />;
    case 'progress': return <ProgressOverlay data={data} />;
    case 'agent_action': return <AgentActionOverlay data={data} />;
    case 'approval': return <ApprovalOverlay data={data} onDismiss={onDismiss} onAction={onAction} onLater={onLater} inChat={inChat} />;
    case 'file_request': return <FileRequestOverlay data={data} onDismiss={onDismiss} onAction={onAction} />;
    case 'chart': return <ChartOverlay data={data} />;
    case 'code': return <CodeOverlay data={data} />;
    case 'markdown': return <MarkdownOverlay data={data} />;
    case 'media': return <MediaOverlay data={data} />;
    case 'metric': return <MetricOverlay data={data} />;
    case 'form': return <FormOverlay data={data} onDismiss={onDismiss} onAction={onAction} />;
    case 'qr_pair': return <QRPairOverlay data={data} onDismiss={onDismiss} />;
    case 'pair_code': return <PairCodeOverlay data={data} onDismiss={onDismiss} />;
    case 'channel_connected': return <ChannelConnectedOverlay data={data} onDismiss={onDismiss} />;
    case 'list': return <ListOverlay data={data} />;
    case 'layout': return <LayoutOverlay data={data} navigate={navigate} onDismiss={onDismiss} onAction={onAction} onLater={onLater} />;
    case 'meet_copilot': return <MeetCopilotOverlay data={data} onDismiss={onDismiss} />;
    case 'consent_prompt': return <ConsentPromptOverlay data={data} onDismiss={onDismiss} />;
    case 'consent.request': return <ConsentPromptOverlay data={data} onDismiss={onDismiss} />;
    case 'post_preview': return <PostPreviewOverlay data={data} onDismiss={onDismiss} />;
    default:
      return (
        <Box>
          <Typography variant="subtitle2" sx={{ fontWeight: 600 }}>{data.title || type}</Typography>
          <Typography variant="body2" sx={{ color: 'rgba(255,255,255,0.7)' }}>{data.message || data.content || JSON.stringify(data)}</Typography>
        </Box>
      );
  }
}

// ─── Browser Research overlays (BR-C7 + C8) ─────────────────────────

// One consent card for two shapes: the browser-research consent_prompt
// (cloud_capability for one platform) and a HARTOS consent.request ask
// (ConsentService.request_consent).  The consent API grant writes a row
// with no agent, so a consent.request grant covers every agent and its
// button says so (constants/consentAsks.grantLabel) — except a person's
// device ask (#111), granted for that one phone by its exact scope.
function consentCardFor(data) {
  if (data.type === 'consent.request') {
    const type = data.consent_type;
    // An agent's ask names the agent; a phone's ask names the phone, and
    // that name is self-asserted: it goes in the title as a claim.  The
    // server's reason is the body: it says the name as the phone's claim
    // and which account the phone says it is signed in as, the account a
    // yes admits it as (HARTOS #306), or that a phone already allowed is
    // switching accounts (requester_switch_from) or is to be confirmed
    // (requester_reconfirm).  The fingerprint of the phone's key, shown
    // once in its own block, is what the owner matches against the phone.  The answer
    // names the ask (request_id), so it binds the account this card showed.
    if (isPerRequester(type)) {
      return {
        consentType: type,
        scope: data.scope || '*',
        agentId: data.agent_id || null,
        requestId: data.request_id || null,
        title: askTitle(type, data.requester_name,
          data.requester_switch_from ? 'switch'
            : data.requester_reconfirm ? 'reconfirm' : null),
        text: String(data.reason || '').trim()
          || `This phone asks to ${consentAskText(type)}.`,
        fingerprint: data.requester_fingerprint || deviceFingerprint(data.scope),
        caption: FINGERPRINT_CAPTION,
        grantLabel: grantLabel(type),
        declineLabel: canDecline(type) ? declineLabel(type, data.agent_id) : null,
      };
    }
    // A channel's one ask for all the values it needs (HARTOS
    // post_to_channel, scope 'secret:<CHANNEL>_SETUP'): its note names them
    // (fields), each is typed here, and the answer is every value with the
    // ask's request_id, which starts the channel there and then.  Nothing
    // goes into this computer's vault (the channel's binding keeps them),
    // so such a card has no single secret input.
    const fields = askFields(data.fields);
    return {
      consentType: type,
      scope: data.scope || '*',
      agentId: data.agent_id || null,
      fields,
      // A setup ask's download list (HARTOS model_catalog.setup_plan), read
      // only: owner 2026-11-28, "do let user know what are all needed to
      // setup so that user is aware of what gets downloaded".
      items: askItems(data.items),
      requestId: fields ? data.request_id || null : null,
      // A credential ask: the value is typed here and stored in this
      // computer's vault under this name before the grant.
      secretKey: asksForSecret(type) && !fields ? secretName(data.scope) : null,
      title: askTitle(type),
      text: data.reason ||
        `${askerOf(data)} asks to ${consentAskText(type)}.`,
      grantLabel: fields ? SEVERAL_VALUES_GRANT : grantLabel(type),
      // A type with a card on the privacy page (the way back after a no),
      // or a credential ask, whose no ends that one ask (declineNote).
      declineLabel: canDecline(type)
        ? declineLabel(type, data.agent_id, data.agent_name, data.agent_asker)
        : null,
      // HARTOS says on the card whether its plain no is for the asking
      // request only (no_is_for_this_request: a camera or screen ask an
      // agent's task filed); then this choice turns the type off for the
      // agent (owner 2026-12-08).  The page keeps no copy of that rule
      // (rv_cam2 N1).  null on every other card.
      noIsForThisRequest: data.no_is_for_this_request === true,
      neverAskLabel: canDecline(type) ? neverAskAgainLabel(data.no_is_for_this_request) : null,
    };
  }
  const platform = data.platform || data.scope || 'platform';
  const scope = data.scope || `web_research:${platform}`;
  return {
    consentType: 'cloud_capability',
    scope,
    agentId: null,
    title: `Grant ${platform} research access`,
    text: data.description ||
      `The agent wants to use your logged-in ${platform} session to research. Cookies stay on your machine.`,
    grantLabel: `Grant ${scope}`,
    declineLabel: null,
  };
}

// The values a channel's one ask names (HARTOS consent_service._emit puts
// them on the note as the phone's push carries them: a JSON string,
// [{name, label, secret}]; a list is read the same), in its order, or null
// when it names none and the card asks for one value as before.  An entry
// without a name, or a name already seen, is left out; a value is secret
// unless the ask says it is not, as the phone's card reads them
// (Hevolve_React_Native ConsentAnswer.fields).
function askFields(raw) {
  let list = raw;
  if (typeof raw === 'string') {
    try {
      list = JSON.parse(raw);
    } catch {
      return null;
    }
  }
  if (!Array.isArray(list)) return null;
  const fields = [];
  for (const f of list) {
    const name = String((f && f.name) || '').trim();
    if (!name || fields.some((g) => g.name === name)) continue;
    fields.push({name, label: String(f.label || '').trim() || name, secret: f.secret !== false});
  }
  return fields.length ? fields : null;
}

// A setup ask's download list (HARTOS consent_service._setup_items: what,
// bytes or null, measured), or null when the ask carries none.  `size` is
// what the card prints beside an item: its size, or that it is not known
// (a size nothing on record gives is never guessed); `total` adds the known
// sizes and says when some are missing.
export function askItems(raw) {
  if (!Array.isArray(raw)) return null;
  const list = raw
    .filter((i) => i && String(i.what || '').trim())
    .map((i) => {
      const bytes = Number.isFinite(i.bytes) && i.bytes > 0 ? i.bytes : null;
      return {what: String(i.what).trim(), bytes,
              size: bytes === null ? 'size not known' : sizeText(bytes) + (i.measured ? '' : ' (estimate)')};
    });
  if (!list.length) return null;
  const known = list.filter((i) => i.bytes !== null);
  const sum = known.reduce((s, i) => s + i.bytes, 0);
  // "about" when any size in the sum is an estimate (review of P1a).
  const estimated = raw.some((i) => i && Number.isFinite(i.bytes) && i.bytes > 0 && !i.measured);
  const total = known.length === 0 ? null
    : `${estimated ? 'about ' : ''}${sizeText(sum)}${known.length < list.length ? ' plus items of unknown size' : ''}`;
  return {list, total};
}

function sizeText(bytes) {
  const gb = bytes / 1024 ** 3;
  return gb >= 1 ? `${gb.toFixed(1)} GB` : `${Math.max(1, Math.round(bytes / 1024 ** 2))} MB`;
}

// What Accept says on a channel's card for several values: what was typed
// sets the channel up, it is not kept for agents to use.
const SEVERAL_VALUES_GRANT = 'Save and connect';

// Exported: the desktop companion window (VoiceOrb/VoiceOrbPage) shows the
// same card for a HARTOS consent.request, so an ask reaches the owner while
// the main window is behind other windows.  One card, one consent API.
export function ConsentPromptOverlay({ data, onDismiss }) {
  const card = consentCardFor(data || {});
  const [secret, setSecret] = useState('');
  // A channel's card for several values: what is typed in each, by name.
  const [typed, setTyped] = useState({});
  // A credential ask may be answered without the value: "I don't have it",
  // or the owner's own words to the asking agent (sendWords).  Only on an ask
  // its note names (request_id), which is the ask the words answer.
  const [reply, setReply] = useState('');
  const canReply = asksForSecret(card.consentType) && Boolean(data?.request_id);
  // Every field holds something (spaces alone are nothing).
  const filled = !card.fields
    || card.fields.every((f) => String(typed[f.name] || '').trim());
  // Why the last answer did not go through.  The card stays up with it: an
  // answer that silently closed the card looked written when it was not.
  const [error, setError] = useState(null);
  // Which answer is on its way ('grant' | 'decline'): that button spins, the
  // others wait, and a second click sends nothing.
  const [busy, setBusy] = useState(null);
  // A camera answer has to act HERE.  Every other consent is actuated
  // server-side (HARTOS grant_consent drives the embodied feed, and the
  // screen capture loop polls its own consent), but the camera frames come
  // from this browser: useCameraConsent listens for this event on both chat
  // surfaces (the answer counts before HARTOS's consent.granted arrives),
  // and useConsentedCameraStream opens the WS to VisionService :5460.
  const applyCamera = (approved) => {
    if (card.consentType !== CAMERA_CONSENT_TYPE) return;
    try {
      window.dispatchEvent(new CustomEvent(NUNBA_CAMERA_CONSENT, {
        detail: {approved, user_id: data?.user_id || data?.agent_id},
      }));
    } catch { /* CustomEvent unavailable (older WebView) */ }
  };
  const grant = async () => {
    if (busy) return;
    setBusy('grant');
    if (card.fields) {
      // Every value at once, with the ask it answers (HARTOS consent_api
      // grant_consent ``values``, in the shape of Android's 3-field body):
      // the channel is started from them before the grant and keeps them on
      // its binding.  A secret goes as typed, any other value trimmed, as
      // the phone's card sends them (ConsentAnswer.bodyForFields).  The
      // fields keep what was typed until the card closes, so a refused
      // answer can be corrected and sent again.
      const values = {};
      for (const f of card.fields) {
        const v = String(typed[f.name] || '');
        values[f.name] = f.secret ? v : v.trim();
      }
      await answer('grant', () => consentApi.grant(
        {consent_type: card.consentType, request_id: card.requestId, values}), true);
      return;
    }
    // A credential goes into the vault first; if it cannot be stored the ask
    // stays open, since a grant with nothing stored gives the agent nothing.
    if (card.secretKey) {
      let stored = null;
      try {
        stored = await chatApi.vaultStore({
          key_type: 'tool_key', key_name: card.secretKey, value: secret});
      } catch (e) {
        stored = {success: false, error: e?.message};
      }
      if (!stored?.success) {
        setError(stored?.error || 'Could not store it on this computer');
        setBusy(null);
        return;
      }
      // The field keeps the value until the card closes, so a grant that
      // does not go through can be sent again without typing it twice.
    }
    await answer('grant', () => consentApi.grant(
      {consent_type: card.consentType, scope: card.scope, ...askId()}), true);
  };
  // The ask's own agent: a no to one agent's ask leaves the others open.
  // ``never``: "Never ask again for this agent" (never_ask_again), the
  // standing no for that agent; without it a camera or screen ask's no is
  // for the request that asked (HARTOS ConsentService.decline).
  const decline = async (never = false) => {
    if (busy) return;
    setBusy(never ? 'never' : 'decline');
    await answer('decline', () => consentApi.decline({
      consent_type: card.consentType, scope: card.scope, agent_id: card.agentId,
      ...askId(), ...(never ? {never_ask_again: true} : {}),
    }), false);
  };
  // The credential answered with the owner's words instead of the value
  // (HARTOS consent_api decline_consent): "I don't have it" (dontHave), or
  // what the owner typed.  A no for this request only; HARTOS says the words to the
  // asking agent as the owner's chat turn.  The phone's card sends the same bodies.
  const sendWords = async (dontHave) => {
    const words = reply.trim();
    if (busy || (!dontHave && !words)) return;
    setBusy(dontHave ? 'dont_have' : 'reply');
    await answer('decline', () => consentApi.decline({
      request_id: data.request_id,
      ...(dontHave ? {dont_have: true} : {reply: words}),
    }), false);
  };
  // Which ask the answer is for, when the card knows it (a phone's ask).
  function askId() {
    return card.requestId ? {request_id: card.requestId} : {};
  }
  // Send one answer.  Written: the card closes.  Not written: the card stays
  // with the reason and the buttons back, so the owner can answer again.
  const answer = async (what, send, approved) => {
    try {
      await send();
    } catch (e) {
      console.error(`[consent_prompt] ${what} failed`, e);
      setError(answerFailure(e));
      setBusy(null);
      return;
    }
    applyCamera(approved);
    setBusy(null);
    if (onDismiss) onDismiss(ANSWERED);
  };
  return (
    <Box data-testid="liquid-consent-prompt" sx={{p: 1.5}}>
      <Typography variant="subtitle1" sx={{fontWeight: 700, mb: 0.5}}>
        {card.title}
      </Typography>
      <Typography variant="body2" sx={{opacity: 0.8, mb: 1.5}}>
        {card.text}
      </Typography>
      {card.items && (
        <Box sx={{mb: 1.5}} data-testid="liquid-consent-items">
          <Typography variant="caption" sx={{display: 'block', opacity: 0.8, mb: 0.5}}>
            What gets downloaded and set up on this computer:
          </Typography>
          {card.items.list.map((i, n) => (
            <Typography key={n} variant="body2" sx={{display: 'flex', justifyContent: 'space-between', gap: 1}}>
              <span style={{wordBreak: 'break-word'}}>{i.what}</span>
              <span style={{opacity: 0.75, whiteSpace: 'nowrap'}}>{i.size}</span>
            </Typography>
          ))}
          {card.items.total && (
            <Typography variant="caption" sx={{display: 'block', mt: 0.5, fontWeight: 600}}>
              Total: {card.items.total}
            </Typography>
          )}
        </Box>
      )}
      {card.fingerprint && (
        // The phone's key, as the phone shows it too: the owner matches the
        // two by eye before allowing.  monospace so the groups line up.
        <Box sx={{mb: 1.5}}>
          <Typography component="code" data-testid="liquid-consent-fingerprint"
            sx={{display: 'block', fontFamily: 'monospace', fontSize: '1.15rem',
              letterSpacing: '0.08em', color: '#fff'}}>
            {card.fingerprint}
          </Typography>
          <Typography variant="caption" sx={{display: 'block', opacity: 0.7}}>
            {card.caption}
          </Typography>
        </Box>
      )}
      {card.secretKey && (
        <Box sx={{mb: 1.5}}>
          <TextField type="password" size="small" fullWidth autoComplete="off"
            value={secret} onChange={(e) => { setSecret(e.target.value); setError(null); }}
            inputProps={{'data-testid': 'liquid-consent-secret', 'aria-label': 'Password or key'}}
            sx={{'& .MuiInputBase-root': {color: '#fff', background: 'rgba(255,255,255,0.05)'}}} />
        </Box>
      )}
      {card.fields && (
        // One input per value the ask names, labelled as it says, masked
        // only when it is secret: the whole setup is answered here.
        <Box sx={{mb: 1.5, display: 'flex', flexDirection: 'column', gap: 1.25}}>
          {card.fields.map((f) => (
            <TextField key={f.name} id={`consent-${card.requestId || 'ask'}-${f.name}`}
              label={f.label} type={f.secret ? 'password' : 'text'}
              size="small" fullWidth autoComplete="off"
              value={typed[f.name] || ''}
              onChange={(e) => {
                const v = e.target.value;
                setTyped((t) => ({...t, [f.name]: v}));
                setError(null);
              }}
              inputProps={{'data-testid': `liquid-consent-field-${f.name}`}}
              InputLabelProps={{sx: {color: 'rgba(255,255,255,0.7)'}}}
              sx={{'& .MuiInputBase-root': {color: '#fff', background: 'rgba(255,255,255,0.05)'}}} />
          ))}
        </Box>
      )}
      {canReply && (
        // Answered without the value: the owner's words to the asking agent,
        // or "I don't have it".  Not a password field: what is typed here is
        // said to the agent and kept in the chat.
        <Box sx={{mb: 1.5}}>
          <TextField size="small" fullWidth multiline maxRows={3} autoComplete="off"
            placeholder={REPLY_PLACEHOLDER} value={reply}
            onChange={(e) => { setReply(e.target.value); setError(null); }}
            inputProps={{'data-testid': 'liquid-consent-reply', maxLength: REPLY_MAX,
              'aria-label': REPLY_PLACEHOLDER}}
            sx={{'& .MuiInputBase-root': {color: '#fff', background: 'rgba(255,255,255,0.05)'}}} />
          <Box sx={{display: 'flex', flexWrap: 'wrap', gap: 1, justifyContent: 'flex-end', mt: 1}}>
            <button className="btn-feedback" onClick={() => sendWords(true)} disabled={Boolean(busy)}
              aria-busy={busy === 'dont_have'}
              style={{padding: '6px 14px', borderRadius: 8, border: '1px solid #555', background: 'transparent', color: '#ccc', cursor: 'pointer'}}>
              {DONT_HAVE_LABEL}
            </button>
            <button className="btn-feedback" onClick={() => sendWords(false)}
              disabled={Boolean(busy) || !reply.trim()} aria-busy={busy === 'reply'}
              style={{padding: '6px 14px', borderRadius: 8, border: '1px solid #555', background: 'transparent', color: '#ccc', cursor: 'pointer'}}>
              {SEND_REPLY_LABEL}
            </button>
          </Box>
        </Box>
      )}
      {error && <AnswerError text={error} />}
      {card.declineLabel && (
        <Typography variant="caption" sx={{display: 'block', opacity: 0.6, mb: 1}}>
          {declineNote(card.consentType, card.declineLabel, card.noIsForThisRequest)}
        </Typography>
      )}
      <Box sx={{display: 'flex', flexWrap: 'wrap', gap: 1, justifyContent: 'flex-end'}}>
        {/* Not now puts the ask off on every surface, not only here
            (putOffEverywhere; owner 2026-12-10). */}
        <button className="btn-feedback" disabled={Boolean(busy)}
          onClick={() => { putOffEverywhere({...data, type: 'consent.request'}); onDismiss(); }}
          style={{padding: '6px 14px', borderRadius: 8, border: '1px solid #555', background: 'transparent', color: '#ccc', cursor: 'pointer'}}>
          Not now
        </button>
        {card.declineLabel && (
          <button className="btn-feedback" onClick={() => decline()} disabled={Boolean(busy)}
            aria-busy={busy === 'decline'}
            style={{padding: '6px 14px', borderRadius: 8, border: '1px solid #FF6B6B', background: 'transparent', color: '#FF6B6B', cursor: 'pointer'}}>
            {card.declineLabel}
          </button>
        )}
        {card.neverAskLabel && (
          <button className="btn-feedback" onClick={() => decline(true)} disabled={Boolean(busy)}
            aria-busy={busy === 'never'}
            style={{padding: '6px 14px', borderRadius: 8, border: '1px solid #FF6B6B', background: 'transparent', color: '#FF6B6B', cursor: 'pointer'}}>
            {card.neverAskLabel}
          </button>
        )}
        <button className="btn-feedback" data-testid="liquid-consent-grant" onClick={grant}
          disabled={Boolean(busy) || (Boolean(card.secretKey) && !secret) || !filled}
          aria-busy={busy === 'grant'}
          style={{padding: '6px 14px', borderRadius: 8, border: 'none', background: '#10b981', color: '#fff', fontWeight: 600, cursor: 'pointer'}}>
          {card.grantLabel}
        </button>
      </Box>
    </Box>
  );
}

function PostPreviewOverlay({ data, onDismiss }) {
  const platform = data?.platform || 'platform';
  const content = data?.content || '';
  const [posting, setPosting] = useState(false);
  const confirm = async () => {
    if (posting) return;
    setPosting(true);
    let sent = false;
    try {
      // Re-invoke the originating tool with dry_run=False.  We hit /chat with
      // a synthetic tool-call message; HARTOS dispatches to Post_As_User.
      const args = data?.confirm_args || {};
      await fetch('/chat', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          input_text: `confirm post`,
          tool_call: {name: data?.confirm_tool || 'Post_As_User', args},
        }),
      });
      sent = true;
    } catch (e) {
      console.error('[post_preview] confirm failed', e);
    } finally {
      setPosting(false);
      if (onDismiss) onDismiss(sent ? ANSWERED : undefined);
    }
  };
  return (
    <Box data-testid="liquid-post-preview" sx={{p: 1.5}}>
      <Typography variant="subtitle1" sx={{fontWeight: 700, mb: 0.5}}>
        Preview: post to {platform}
      </Typography>
      <Box sx={{p: 1.5, mb: 1.5, borderRadius: 1, bgcolor: 'rgba(255,255,255,0.06)', border: '1px solid rgba(255,255,255,0.12)'}}>
        <Typography variant="body2" sx={{whiteSpace: 'pre-wrap', color: 'rgba(255,255,255,0.92)'}}>
          {content}
        </Typography>
      </Box>
      <Typography variant="caption" sx={{display: 'block', opacity: 0.65, mb: 1}}>
        Posting as {data?.handle || 'your saved session'}
      </Typography>
      <Box sx={{display: 'flex', gap: 1, justifyContent: 'flex-end'}}>
        <button className="btn-feedback" onClick={onDismiss} disabled={posting}
          style={{padding: '6px 14px', borderRadius: 8, border: '1px solid #555', background: 'transparent', color: '#ccc', cursor: 'pointer'}}>
          {data?.cancel_label || 'Cancel'}
        </button>
        <button className="btn-feedback" data-testid="liquid-post-confirm" onClick={confirm}
          disabled={posting} aria-busy={posting}
          style={{padding: '6px 14px', borderRadius: 8, border: 'none', background: '#6C63FF', color: '#fff', fontWeight: 600, cursor: 'pointer'}}>
          {data?.confirm_label || `Post to ${platform}`}
        </button>
      </Box>
    </Box>
  );
}

// ─── Main Overlay Manager ────────────────────────────────────────────

// Optional props (the app passes none of them, so it is unchanged):
//   subscribe(handler) -> unsubscribe   card source; default realtimeService
//                                       'agent.ui.update'.  The embed passes
//                                       its session's FLOATING fragments,
//                                       already routed by constants/
//                                       liquidFragments.
//   onAction(kind, payload)             see OverlayContent
//   containerSx / cardSx                placement near the embed's orb, and
//                                       the embed's legibility underlay
//   cardTransition                      entrance transition component
//                                       (default MUI Grow); the embed passes
//                                       its own so every surface shares one
//                                       spring
//   chatAsks {promptId, userId}         the agent chat in front (Demopage):
//                                       its asks are shown in the chat, not
//                                       here (askBelongsInChat)
//   onChatAsk({askId, state, card})     an ask of that chat: 'open' (show it
//                                       in the chat, with its card), 'moved'
//                                       (back to a card here), 'later' (put
//                                       off with the card's Later: no card
//                                       shows until ASK_LATER_MS ends),
//                                       'here' (answered on this window),
//                                       'dismissed' (dismissed on this
//                                       window), 'elsewhere' (closed by a
//                                       drop this window did not make),
//                                       'gone' (no longer open, by
//                                       HARTOS's read), 'unknown' (could not
//                                       be read).  'moved' and 'later' only
//                                       for an ask that has a bubble.
//   askIdsToCheck [ask_id]              asks the chat's own history shows
//                                       whose state this window does not
//                                       know (after a reload): read from
//                                       HARTOS, never taken from history
export default function AgentOverlay({ navigate, onInlineChatCard, cardsInChat = false, subscribe, onAction, containerSx, cardSx, cardTransition: CardTransition = Grow,
  chatAsks = null, onChatAsk, askIdsToCheck }) {
  const [overlays, setOverlays] = useState([]);
  const timersRef = useRef({});
  // The open asks shown in the chat in front: ask_id -> card.  Never also a
  // card here.
  const inChatRef = useRef(new Map());
  // Asks that have a bubble in a chat, whatever put it there: moved into it
  // here, or in the chat's history (stored, or written by another tab),
  // which the chat asks this window to check (askIdsToCheck).  Only they
  // are told about 'moved' and 'later'.
  const bubbledRef = useRef(new Set());
  const chatRef = useRef(chatAsks);
  chatRef.current = chatAsks;
  const onChatAskRef = useRef(onChatAsk);
  onChatAskRef.current = onChatAsk;
  const tellChat = useCallback((event) => {
    if (onChatAskRef.current) onChatAskRef.current(event);
  }, []);
  const overlaysRef = useRef(overlays);
  overlaysRef.current = overlays;
  // msg_id -> overlay id, for the cards on screen now.  A producer that
  // sends the same message again while it waits for an answer (HARTOS
  // request_consent re-sends its ask on every look, same msg_id) shows one
  // card.  Once that card is answered, dismissed or evicted, its msg_id is
  // forgotten, so a later ask with the same id (after a revoke) shows.
  const showingRef = useRef(new Map());

  // cardsInChat: another agent's cards waiting for its chat to come to the
  // front (then they are its messages).
  const pendingRef = useRef([]);
  const handleEventRef = useRef(null);

  // A card into the chat in front, as its message (Demopage's
  // onInlineChatCard).  Every time it is sent: the chat keeps one row per
  // card (chatMessagesAfterCard, by msg_id), so the same ask sent again
  // reopens a card put off with "Not now", also after a reload, where a
  // memory of what was handed over here would have swallowed it (rv_36c0
  // on 17a3d4e2, F1/F2).  The prop itself, never a copy of it: every reader
  // (handleEvent, the chat-in-front effect) already re-forms when it changes.
  const toThisChat = useCallback((card) => {
    if (onInlineChatCard) onInlineChatCard(card);
  }, [onInlineChatCard]);

  // Another agent's card waits for its chat; unless quiet (an ask the person
  // just left, still open in that chat), a notification names the agent and
  // its Open goes to that chat (the same navigation as useOpenAgentChat).
  const waitForChat = useCallback((card, owner, quiet) => {
    const key = card.ask_id || card.msg_id;
    if (!key || !pendingRef.current.some((c) => (c.ask_id || c.msg_id) === key)) {
      pendingRef.current.push(card);
    }
    if (quiet || !handleEventRef.current) return;
    const name = card.agent_name || '';
    handleEventRef.current({
      type: 'notification',
      msg_id: `waiting:${key || owner}`,
      pointer_for: owner,
      // The ask's own id: the notice's X dismisses the ask everywhere and its
      // Later puts it off, as the card's own X and Later do (#150).
      ask_id: card.ask_id,
      // What its Later brings back after ASK_LATER_MS: the card, routed again
      // (into its chat if that is in front by then, else this notice).
      waits: card,
      title: `${name || 'An agent'} ${isAgentQuestion(card) ? 'asks you something' : 'needs your answer'}`,
      // A consent ask's note also carries its push's title (AGT-73, for the phone's
      // in-app card); this notice says what is asked, in the consent card's own words
      // (consentCardFor: its reason, else what it asks for) (owner 2026-12-03).
      // Any other card: its question.  HARTOS titles an agent's question "Agent X
      // asks you" and puts the question in its description (person_ask), so the
      // title first read "X asks you something / Agent X asks you" with no
      // question (owner 2026-12-05, #150).
      message: card.type === 'consent.request'
        ? consentCardFor(card).text
        : (card.description || card.title || card.reason || ''),
      // Later only for an ask: putOff keys on its ask_id, and a consent
      // request carries none (rv_150 F2).
      actions: [{ label: 'Open', kind: 'navigate',
                  target: agentPath({ name: name || 'agent', prompt_id: owner }) },
                ...(card.ask_id ? [{ label: 'Later', kind: 'later' }] : [])],
    });
  }, []);

  const forgetShowing = useCallback((id) => {
    for (const [msgId, overlayId] of showingRef.current) {
      if (overlayId === id) showingRef.current.delete(msgId);
    }
  }, []);

  // Open asks a newer card pushed off the screen, oldest first.  HARTOS sends
  // an ask once and the bell cannot answer one, so an evicted ask comes back
  // when a slot frees (review of 26d32915, probe R3).  Only changed in ways
  // that are safe to repeat: React may run a state updater twice.
  const parkedRef = useRef([]);

  // Asks the person put off here with "Later": ask_id -> {card, timer}.  The
  // card comes back after ASK_LATER_MS unless the ask is answered or
  // dismissed anywhere meanwhile (ask.answered), and the same ask sent again
  // meanwhile stays put off.
  const laterRef = useRef(new Map());

  const dismiss = useCallback((id) => {
    clearTimeout(timersRef.current[id]);
    delete timersRef.current[id];
    forgetShowing(id);
    // A card answered while it was parked is done too (review of 622a31ea,
    // probe P7): it never comes back for a second answer.
    parkedRef.current = parkedRef.current.filter((o) => o._id !== id);
    setOverlays(prev => prev.filter(o => o._id !== id));
  }, [forgetShowing]);

  // A card that is not waiting on anyone goes by itself after AUTO_DISMISS_MS.
  // A notice pointing at a card that waits in another agent's chat
  // (pointer_for) stays until the card is answered or its chat is opened: an
  // ask must not vanish after 15 s (rv_36c0 on 17a3d4e2, F3).
  const arm = useCallback((o) => {
    if (!PERSIST_TYPES.has(o._type) && !o.pointer_for) {
      timersRef.current[o._id] = setTimeout(() => dismiss(o._id), AUTO_DISMISS_MS);
    }
  }, [dismiss]);

  // FIFO eviction past MAX_OVERLAYS, never the card that came last.  An open
  // ask goes last: it waits for her answer.  HARTOS keeps up to MAX_OVERLAYS
  // asks open for her, so when only asks are left the oldest one steps aside
  // into parkedRef, or every newer card would be hidden behind them.
  const evictOver = useCallback((next) => {
    while (next.length > MAX_OVERLAYS) {
      const i = Math.max(0, next.slice(0, -1).findIndex((o) => !o.ask_id));
      const [evicted] = next.splice(i, 1);
      clearTimeout(timersRef.current[evicted._id]);
      delete timersRef.current[evicted._id];
      forgetShowing(evicted._id);
      if (evicted.ask_id && !parkedRef.current.some((o) => o._id === evicted._id)) {
        parkedRef.current.push(evicted);
      }
    }
    return next;
  }, [forgetShowing]);

  // An ask answered on any surface (this one, another window, another
  // device, a network guest) closes its card here: HARTOS broadcasts the
  // answer to every device of the user (constants/consentAsks).
  const settleAsks = useCallback((answer) => {
    // A consent card waiting for another agent's chat (cardsInChat) is done
    // too, with its notification: it never comes into that chat answered.
    const settled = pendingRef.current.filter((c) => c.type === 'consent.request'
      && answerCoversAsk(answer, c));
    if (settled.length) {
      pendingRef.current = pendingRef.current.filter((c) => !settled.includes(c));
      const notices = new Set(settled.map((c) => `waiting:${c.ask_id || c.msg_id}`));
      const pointers = overlaysRef.current.filter((o) => notices.has(o.msg_id));
      pointers.forEach((o) => {
        clearTimeout(timersRef.current[o._id]);
        delete timersRef.current[o._id];
        forgetShowing(o._id);
      });
      if (pointers.length) setOverlays((prev) => prev.filter((o) => !pointers.includes(o)));
    }
    // One put off (Later, here or elsewhere) is done too: it never comes back
    // answered.  A consent answer never reaches dropAnswered, which ends the
    // hold of an agent's question (rv_hook1212 on 923f9746, D1).
    for (const [askId, held] of Array.from(laterRef.current)) {
      if ((held.card.type || held.card._type) === 'consent.request'
          && answerCoversAsk(answer, held.card)) {
        clearTimeout(held.timer);
        laterRef.current.delete(askId);
      }
    }
    setOverlays((prev) => {
      const gone = prev.filter((o) => o._type === 'consent.request'
        && answerCoversAsk(answer, o));
      if (gone.length === 0) return prev;
      gone.forEach((o) => {
        clearTimeout(timersRef.current[o._id]);
        delete timersRef.current[o._id];
        forgetShowing(o._id);
      });
      return prev.filter((o) => !gone.includes(o));
    });
  }, [forgetShowing]);

  // An agent's ask answered on any surface: HARTOS sends ask.answered with
  // its id (person_ask), and its card closes here.  Not notification.read:
  // the bell sends that when she only reads the ask.
  const dropAnswered = useCallback((answered) => {
    const askId = answered && answered.ask_id;
    if (!askId) return;
    parkedRef.current = parkedRef.current.filter((o) => o.ask_id !== askId);
    // One waiting for its chat (cardsInChat) is done too, with its notification.
    pendingRef.current = pendingRef.current.filter((c) => c.ask_id !== askId);
    const pointer = overlaysRef.current.find((o) => o.msg_id === `waiting:${askId}`);
    if (pointer) {
      clearTimeout(timersRef.current[pointer._id]);
      delete timersRef.current[pointer._id];
      forgetShowing(pointer._id);
      setOverlays((prev) => prev.filter((o) => o._id !== pointer._id));
    }
    const putOff = laterRef.current.get(askId);
    if (putOff) {
      clearTimeout(putOff.timer);
      laterRef.current.delete(askId);
    }
    // The chat's bubble of the ask (if any) says how it closed: here, or
    // closed.
    inChatRef.current.delete(askId);
    const how = dismissedHere.has(askId) ? 'dismissed' : answeredHere.has(askId) ? 'here' : 'elsewhere';
    tellChat({ askId, state: how });
    setOverlays((prev) => {
      const gone = prev.filter((o) => o.ask_id === askId);
      if (gone.length === 0) return prev;
      gone.forEach((o) => {
        clearTimeout(timersRef.current[o._id]);
        delete timersRef.current[o._id];
        forgetShowing(o._id);
      });
      return prev.filter((o) => !gone.includes(o));
    });
  }, [forgetShowing, tellChat]);

  // The ask goes into the chat in front: off this overlay (and its parked
  // list), and the chat is told with its card.
  const toChat = useCallback((card) => {
    const askId = card.ask_id;
    // An ask put off from its waiting notice (Later) and then opened in its
    // chat is answerable there now: its put-off ends, as an answer ends it
    // (dropAnswered), or the bubble said "Put off" until the timer ran out
    // (rv_150 F1).
    const putOff = laterRef.current.get(askId);
    if (putOff) {
      clearTimeout(putOff.timer);
      laterRef.current.delete(askId);
    }
    inChatRef.current.set(askId, card);
    bubbledRef.current.add(askId);
    parkedRef.current = parkedRef.current.filter((o) => o.ask_id !== askId);
    const shown = overlaysRef.current.filter((o) => o.ask_id === askId);
    if (shown.length) {
      shown.forEach((o) => {
        clearTimeout(timersRef.current[o._id]);
        delete timersRef.current[o._id];
        forgetShowing(o._id);
      });
      setOverlays((prev) => prev.filter((o) => o.ask_id !== askId));
    }
    tellChat({ askId, state: 'open', card });
  }, [forgetShowing, tellChat]);

  const handleEvent = useCallback((payload, opts) => {
    if (!payload) return;
    const type = payload.type || payload.component_type || 'notification';

    // An answer is not a card.  One that names an agent also travels on
    // agent.ui.update (realtimeService puts every typed payload with an
    // agent_id there) and used to render through the default branch as
    // raw JSON; the answer listener below is what acts on it.
    if (CONSENT_ANSWER_TYPES.includes(type)) return;

    // An agent's contact request and an owned agent's message have their
    // own cards (App.js: AgentContactRequest with its Accept and Deny, and
    // AgentMessageToast).  They name an agent, so they travel here too, and
    // this overlay has no card for them: the default branch drew a second
    // one under the type's name with the payload as raw JSON.  An installed
    // app's desktop icon (HARTOS app_installer, for the desktop shell's
    // hartPinIcon) and a composed home (liquid_ui_service.compose_home, for
    // HartHome, as home_compose or home) are for other surfaces: nothing on
    // this page draws them, and the default branch drew them as raw JSON too.
    if (type === 'agent_contact_request' || type === 'agent_message' ||
        type === 'app_installed' || type === 'home_compose' || type === 'home') return;

    // Navigate type: orchestrate page navigation, don't render overlay
    if (type === 'navigate' && navigate && payload.target) {
      navigate(payload.target);
      return;
    }

    // This message is already on screen.
    const msgId = payload.msg_id;
    if (msgId && showingRef.current.has(msgId)) return;
    // The same ask sent again while it is put off here stays put off: the
    // newer copy is the one that comes back.
    const putOff = payload.ask_id && laterRef.current.get(payload.ask_id);
    if (putOff) {
      putOff.card = payload;
      // Its bubble (if it has one) says it is put off, also when HARTOS's
      // read of a history bubble finds it here, never "Checking...".
      if (bubbledRef.current.has(payload.ask_id)) tellChat({ askId: payload.ask_id, state: 'later' });
      return;
    }
    // The asking agent's chat is in front: the ask is that chat's message.
    if (askBelongsInChat({ ...payload, type }, chatRef.current)) {
      toChat({ ...payload, type });
      return;
    }
    // The main window draws no card over the chat (cardsInChat; owner
    // 2026-12-01 ~13:00 IST): a card is its agent's chat's message, the chat
    // in front's when it names none; another agent's card waits for its chat,
    // with a notification whose Open goes there.  A card asking for a secret
    // keeps its own card (it answers to the vault, askHasSecret).
    if (cardsInChat && CHAT_CARD_TYPES.has(type) && !askHasSecret(payload)) {
      const card = { ...payload, type };
      const owner = cardChatOf(card);
      const front = chatRef.current && chatRef.current.promptId != null
        ? String(chatRef.current.promptId) : '';
      if (owner && owner !== front) {
        waitForChat(card, owner, Boolean(opts && opts.quiet));
        return;
      }
      if (!isAgentQuestion(card)) {
        toThisChat(card);
        return;
      }
      // An ask of the chat in front that is not this person's (a shared
      // surface) is shown as before.
    }
    // The same ask sent again shows now, so its parked copy does not come back.
    if (payload.ask_id) {
      parkedRef.current = parkedRef.current.filter((o) => o.ask_id !== payload.ask_id);
    }

    // Inline chat card types: forward to Demopage message list AND show overlay
    if (onInlineChatCard && ['product_card', 'cart', 'checkout', 'comparison'].includes(type)) {
      onInlineChatCard(payload);
    }

    const id = ++_overlayIdCounter;
    const entry = { ...payload, _id: id, _type: type };
    if (msgId) showingRef.current.set(msgId, id);

    // Channel pairing cards follow the channel, not the message: WhatsApp
    // rotates its QR, so a newer code for the same channel replaces the
    // card in place (the old one would be a dead code), and once the
    // channel is connected its QR / pair-code cards go away.
    const pairingOf = (o) => (o._type === 'qr_pair' || o._type === 'pair_code')
      && payload.channel && o.channel === payload.channel;

    setOverlays(prev => {
      if (type === 'qr_pair') {
        const i = prev.findIndex(o => o._type === 'qr_pair' && pairingOf(o));
        if (i >= 0) {
          const next = [...prev];
          forgetShowing(prev[i]._id);
          if (msgId) showingRef.current.set(msgId, prev[i]._id);
          next[i] = { ...entry, _id: prev[i]._id };
          return next;
        }
      }
      // Connected, or the attempt failed for good (HARTOS's error toast for
      // that channel: gateway down, code expired): its QR is dead either way.
      if (type === 'channel_connected'
          || (type === 'toast' && payload.severity === 'error')) {
        prev.filter(pairingOf).forEach((o) => {
          clearTimeout(timersRef.current[o._id]);
          delete timersRef.current[o._id];
          forgetShowing(o._id);
        });
        prev = prev.filter(o => !pairingOf(o));
      }
      return evictOver([...prev, entry]);
    });

    arm(entry);
  }, [navigate, onInlineChatCard, cardsInChat, arm, evictOver, forgetShowing, toChat, tellChat,
      toThisChat, waitForChat]);
  handleEventRef.current = handleEvent;

  // Hold ask `askId` off this screen for `ms`, then bring `card` back as if
  // the ask had just arrived (routed again: into its chat if that is in front
  // by then, else as a card).  One hold per ask: a newer one replaces it.
  const holdOff = useCallback((askId, card, ms) => {
    const prior = laterRef.current.get(askId);
    if (prior) clearTimeout(prior.timer);
    const held = { card, timer: null };
    held.timer = setTimeout(() => {
      if (laterRef.current.get(askId) !== held) return;
      laterRef.current.delete(askId);
      handleEvent(held.card);
      // Back as a card (its chat is not in front): its bubble says so again.
      if (!inChatRef.current.has(askId) && bubbledRef.current.has(askId)) {
        tellChat({ askId, state: 'moved' });
      }
    }, Math.max(0, ms));
    laterRef.current.set(askId, held);
    // Its chat's bubble (if it has one) says it is put off: no card shows
    // meanwhile.
    if (bubbledRef.current.has(askId)) tellChat({ askId, state: 'later' });
  }, [handleEvent, tellChat]);

  // "Later" on an ask's card: off this screen now and off every other surface
  // (putOffEverywhere: HARTOS tells them and sends the ask again when the
  // period ends), back here after ASK_LATER_MS in case that send is lost.
  const putOff = useCallback((overlay) => {
    dismiss(overlay._id);
    const askId = overlay.ask_id;
    if (!askId) return;
    // A waiting notice brings back the card it waits with (waitForChat), so it
    // is routed again; any other card comes back itself.
    const card = overlay.waits || overlay;
    holdOff(askId, card, ASK_LATER_MS);
    putOffEverywhere(card);
  }, [dismiss, holdOff]);

  // Later pressed on another surface (HARTOS ask.later {ask_id, until}): the
  // ask's card, its waiting notice and a copy waiting for its chat leave this
  // screen until `until`, and come back then as after this window's own Later.
  // A consent ask is named by its row id, its card's request_id.  Nothing of
  // it here, nothing to do: its chat row hears ask.later itself.
  const putOffHere = useCallback((later) => {
    const askId = later && later.ask_id;
    if (!askId) return;
    // A waiting notice is keyed by its card's ask_id, else its msg_id
    // (waitForChat): a consent ask's notice is found by the card it waits
    // with (rv_hook1212 on 923f9746, D2).
    const its = (o) => o.ask_id === askId || o.request_id === askId
      || o.msg_id === `waiting:${askId}`
      || Boolean(o.waits && o.waits.request_id === askId);
    const shown = overlaysRef.current.filter(its);
    const waiting = pendingRef.current.find((c) => c.ask_id === askId || c.request_id === askId);
    const prior = laterRef.current.get(askId);
    const card = (prior && prior.card) || waiting || inChatRef.current.get(askId)
      || (shown[0] && (shown[0].waits || shown[0]));
    if (!card) return;
    shown.forEach((o) => dismiss(o._id));
    pendingRef.current = pendingRef.current.filter((c) => c !== waiting);
    parkedRef.current = parkedRef.current.filter((o) => !its(o));
    inChatRef.current.delete(askId);
    const until = Number(later.until);
    holdOff(askId, card, Number.isFinite(until) && until > 0 ? until - Date.now() : ASK_LATER_MS);
  }, [dismiss, holdOff]);

  // A slot freed (a card answered, closed, timed out or replaced): the oldest
  // parked asks come back into it.
  useEffect(() => {
    const room = MAX_OVERLAYS - overlays.length;
    if (room <= 0 || parkedRef.current.length === 0) return;
    const back = parkedRef.current.slice(0, room);
    parkedRef.current = parkedRef.current.slice(room);
    back.forEach((o) => {
      if (o.msg_id) showingRef.current.set(o.msg_id, o._id);
      arm(o);
    });
    setOverlays((prev) => evictOver([...prev, ...back]));
  }, [overlays, arm, evictOver]);

  useEffect(() => {
    // Single subscription — realtimeService handles all transports
    // (WAMP primary, SSE fallback with auto-reconnect and dedup).
    // No transport-specific code here.
    const unsub = subscribe
      ? subscribe(handleEvent)
      : realtimeService.on('agent.ui.update', handleEvent);
    const unsubAnswers = CONSENT_ANSWER_TYPES.map(
      (t) => realtimeService.on(t, settleAsks));
    const unsubRead = realtimeService.on('ask.answered', dropAnswered);
    const unsubLater = realtimeService.on('ask.later', putOffHere);

    return () => {
      unsub();
      unsubAnswers.forEach((u) => u && u());
      if (unsubRead) unsubRead();
      if (unsubLater) unsubLater();
    };
  }, [handleEvent, settleAsks, dropAnswered, putOffHere, subscribe]);

  // Put-off asks do not come back, and shown cards do not close themselves, on a page that is gone.
  // Only leaving the page clears the cards' auto-dismiss timers: the subscription above runs again
  // whenever a callback it reads changes (Demopage passes onInlineChatCard inline, so on every page
  // render), and clearing them there left every notice up until closed by hand (hartos-d8 sweep 13).
  useEffect(() => () => {
    laterRef.current.forEach((held) => clearTimeout(held.timer));
    laterRef.current.clear();
    Object.values(timersRef.current).forEach(clearTimeout);
  }, []);

  // An ask answered or dismissed from this window (its card, or its bubble
  // in the chat) leaves here at once, without waiting for HARTOS's drop.
  useEffect(() => {
    const onSettled = (askId) => dropAnswered({ ask_id: askId });
    settledListeners.add(onSettled);
    return () => { settledListeners.delete(onSettled); };
  }, [dropAnswered]);

  // The chat in front changed (another agent opened, or none): an open ask
  // follows its chat.  One that no longer belongs comes back as a card here;
  // one that now belongs leaves its card (or its parked slot) for the chat.
  // Never shown both ways at once.
  const chatKey = chatAsks ? `${chatAsks.promptId}|${chatAsks.userId || ''}` : '';
  useEffect(() => {
    const chat = chatRef.current;
    for (const [askId, card] of Array.from(inChatRef.current)) {
      if (!askBelongsInChat(card, chat)) {
        inChatRef.current.delete(askId);
        tellChat({ askId, state: 'moved' });
        // cardsInChat: it waits for its chat quietly (no notification for an
        // ask the person just left); elsewhere it is a card again.
        handleEvent(card, { quiet: true });
      }
    }
    const waiting = [...overlaysRef.current, ...parkedRef.current]
      .filter((o) => askBelongsInChat(o, chat));
    waiting.forEach((o) => toChat(o));
    if (cardsInChat) {
      // The cards that waited for this chat are its messages now, and their
      // notifications go.
      const front = chat && chat.promptId != null ? String(chat.promptId) : '';
      const here = front ? pendingRef.current.filter((c) => cardChatOf(c) === front) : [];
      if (here.length) {
        pendingRef.current = pendingRef.current.filter((c) => !here.includes(c));
        here.forEach((c) => {
          if (askBelongsInChat(c, chat)) toChat(c);
          else if (!isAgentQuestion(c)) toThisChat(c);
          else pendingRef.current.push(c);   // another person's ask: keeps waiting
        });
      }
      const pointers = front ? overlaysRef.current.filter((o) => o.pointer_for === front) : [];
      if (pointers.length) {
        pointers.forEach((o) => {
          clearTimeout(timersRef.current[o._id]);
          delete timersRef.current[o._id];
          forgetShowing(o._id);
        });
        setOverlays((prev) => prev.filter((o) => !pointers.includes(o)));
      }
    }
  }, [chatKey, handleEvent, toChat, tellChat, cardsInChat, toThisChat, forgetShowing]);

  // What the chat's history shows of an ask whose state this window does not
  // know comes from HARTOS (its read), never from the history: an open one
  // is placed as if it had just arrived, any other is said to be gone.
  const checkedRef = useRef(new Set());
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);
  const checkKey = Array.isArray(askIdsToCheck) ? askIdsToCheck.join(',') : '';
  useEffect(() => {
    if (!checkKey) return;
    checkKey.split(',').filter(Boolean).forEach((askId) => {
      // The chat shows its bubble: it hears 'later' and 'moved' as a bubble
      // moved in here does.
      bubbledRef.current.add(askId);
      if (checkedRef.current.has(askId) || inChatRef.current.has(askId)
          || overlaysRef.current.some((o) => o.ask_id === askId)) return;
      checkedRef.current.add(askId);
      readAsk(askId).then(({ state, card }) => {
        if (!mountedRef.current) return;
        if (state === 'open') handleEvent(card);
        else tellChat({ askId, state });
      });
    });
  }, [checkKey, handleEvent, tellChat]);

  if (overlays.length === 0) return null;

  return (
    <Box sx={{
      position: 'fixed', bottom: { xs: 16, md: 80 }, right: { xs: 8, md: 16 },
      zIndex: 9998, display: 'flex', flexDirection: 'column-reverse', gap: 1.5,
      width: { xs: 'calc(100% - 16px)', sm: 340 }, maxHeight: '80vh', pointerEvents: 'none',
      ...containerSx,
    }}>
      {overlays.map((overlay) => (
        <CardTransition in key={overlay._id} timeout={300}>
          <Box sx={{
            ...GLASS, p: 2, position: 'relative', pointerEvents: 'auto',
            animation: 'agentSlideUp 0.3s ease',
            '@keyframes agentSlideUp': { from: { opacity: 0, transform: 'translateY(20px)' }, to: { opacity: 1, transform: 'translateY(0)' } },
            ...cardSx,
          }}>
            {/* Agent badge: the agent's name, said as an agent's (askerOf),
                because it is the first word on the card: a bare "Vijai" read
                as a person asking (owner 2026-11-11), and a camera ask's body
                is HARTOS's reason, which names no one.  A bare id (a prompt
                id) means nothing to a person, so an overlay with only an id
                gets no badge.  An agent's question also says the persona it
                is for: "<agent> · <persona>" (HARTOS person_ask, design_1125
                B); none placed, the agent alone. */}
            {overlay.agent_name && (
              <Chip label={withPersona(askerOf(overlay), overlay.persona)} size="small"
                sx={{ position: 'absolute', top: 8, left: 12, fontSize: '0.65rem', height: 20,
                  background: 'rgba(108,99,255,0.2)', color: ACCENT, border: '1px solid rgba(108,99,255,0.3)' }} />
            )}
            {/* Close button (Dismiss): on an ask's card it dismisses the ask
                everywhere; its Later puts it off everywhere too (putOff) */}
            <IconButton size="small" aria-label="Dismiss"
              onClick={() => { if (overlay.ask_id) dismissAsk(overlay.ask_id); dismiss(overlay._id); }}
              sx={{ position: 'absolute', top: 4, right: 4, color: 'rgba(255,255,255,0.4)', '&:hover': { color: '#fff' } }}>
              <CloseIcon sx={{ fontSize: 16 }} />
            </IconButton>
            <Box sx={{ mt: overlay.agent_name ? 2.5 : 0 }}>
              <OverlayContent data={overlay} onDismiss={() => dismiss(overlay._id)} navigate={navigate} onAction={onAction}
                onLater={() => putOff(overlay)} />
            </Box>
          </Box>
        </CardTransition>
      ))}
    </Box>
  );
}
