/**
 * constants/consentAsks — the words on a consent card, pinned.
 *
 * A device ask (#111) is a phone on the network asking to use this
 * computer's agents.  The name it carries is self-asserted, so the card
 * never states it as fact: the title quotes it as a claim, the fingerprint
 * of the phone's key is what the owner matches against the phone, and the
 * buttons name "this phone", never the person (hartos-63: "that wording IS
 * the security control").
 */
import {
  CONSENT_ASKS, FINGERPRINT_CAPTION, NEVER_ASK_AGAIN_LABEL, PRIVACY_CARD_TYPES, askTitle, askerName,
  askerOf, canDecline, declineLabel, declineNote, deviceFingerprint, grantLabel, isPerRequester,
  neverAskAgainLabel, noIsForOneRequest,
} from '../constants/consentAsks';

const KEY = '3f9a1c0277deb4e1' + 'c'.repeat(48);

describe('deviceFingerprint — the same rule as HARTOS device_fingerprint', () => {
  test('first 16 hex of the key in four groups, from a device scope or a bare key', () => {
    expect(deviceFingerprint(`device:${KEY}`)).toBe('3f9a 1c02 77de b4e1');
    expect(deviceFingerprint(KEY)).toBe('3f9a 1c02 77de b4e1');
  });

  test('lowercase, whatever the phone sent', () => {
    expect(deviceFingerprint(`device:${KEY.toUpperCase()}`)).toBe('3f9a 1c02 77de b4e1');
  });

  test('null for anything that is not a 64-hex key', () => {
    expect(deviceFingerprint('device:*')).toBeNull();
    expect(deviceFingerprint('*')).toBeNull();
    expect(deviceFingerprint(`device:${'a'.repeat(63)}`)).toBeNull();
    expect(deviceFingerprint(`device:${'g'.repeat(64)}`)).toBeNull();
    expect(deviceFingerprint(null)).toBeNull();
    expect(deviceFingerprint(42)).toBeNull();
  });
});

describe('a device ask on the card', () => {
  test('is per requester and has its way back on the privacy page', () => {
    expect(isPerRequester('device_access')).toBe(true);
    expect(CONSENT_ASKS.device_access.privacyCard).toBe(true);
    expect(PRIVACY_CARD_TYPES).toContain('device_access');
    expect(canDecline('device_access')).toBe(true);
  });

  test('the title quotes the name as a claim, or says the phone is unnamed', () => {
    expect(askTitle('device_access', 'Giri')).toBe('A phone calling itself "Giri"');
    expect(askTitle('device_access', '  Giri  ')).toBe('A phone calling itself "Giri"');
    expect(askTitle('device_access', '')).toBe('An unnamed phone');
    expect(askTitle('device_access', undefined)).toBe('An unnamed phone');
  });

  test('an agent ask keeps its title', () => {
    expect(askTitle('computer_control', 'Disk Watch Dan')).toBe('Permission needed');
    expect(isPerRequester('computer_control')).toBe(false);
  });

  test('the buttons name this phone, never the self-asserted name', () => {
    expect(grantLabel('device_access', 'Giri')).toBe('Always allow this phone');
    expect(declineLabel('device_access', null, 'Giri')).toBe("Don't allow");
    expect(grantLabel('device_access', 'Giri')).not.toMatch(/Giri/);
    expect(grantLabel('device_access', 'Giri')).not.toMatch(/ALL/);
  });

  test('the caption tells the owner what to do with the code', () => {
    expect(FINGERPRINT_CAPTION).toBe('Check the code matches on the phone');
  });
});

describe('an agent ask grants every agent and declines this one by name', () => {
  test('grants every agent and declines the one agent by name', () => {
    expect(grantLabel('computer_control')).toBe('Allow ALL agents to control this computer');
    expect(declineLabel('computer_control', '88659566083', 'Disk Watch Dan'))
      .toBe("Don't allow Agent Disk Watch Dan");
    expect(declineLabel('computer_control', '88659566083', '')).toBe("Don't allow this agent");
    expect(declineLabel('computer_control', null, '')).toBe("Don't allow");
  });
});

describe('askerName: an agent is named as an agent', () => {
  // Owner 2026-11-11: an agent named "Vijai" read as another person asking.
  test('says Agent before the name, once', () => {
    expect(askerName('Vijai')).toBe('Agent Vijai');
    expect(askerName('Agent Smith')).toBe('Agent Smith');
    // Case-blind, and only the whole word: review of 71477fa7, m2.
    expect(askerName('agent smith')).toBe('agent smith');
    expect(askerName('Agentic')).toBe('Agent Agentic');
    expect(askerName('  ')).toBe('An agent');
    expect(askerName(undefined)).toBe('An agent');
  });
});

describe('declineNote: only a credential promises "Allow asking again"', () => {
  // Review m5: the fallback promised the privacy page's credential list for
  // every type without a privacy card, and that list shows credentials only.
  test('a credential names the way back', () => {
    expect(declineNote('credential', 'No')).toMatch(/"Allow asking again" in Privacy settings/);
  });

  test('a privacy-card type names its card; any other type promises nothing', () => {
    expect(declineNote('computer_control', 'No')).toMatch(/until you allow it again in Privacy settings/);
    const other = declineNote('data_access', 'No');
    expect(other).not.toMatch(/Allow asking again/);
    expect(other).not.toMatch(/Privacy settings/);
  });
});

describe('a camera or screen no on an agent\'s card is for that request (owner 2026-12-08)', () => {
  // HARTOS ConsentService.decline: a plain no to a camera or screen ask an
  // agent's task filed is for that request only; "Never ask again for this
  // agent" (never_ask_again) is the standing no.  The card's note said the
  // plain no "lasts until you allow it again in Privacy settings" (rv_cam F5).
  test('the note says the plain no is for this request and the agent asks again', () => {
    for (const type of ['camera_capture', 'screen_capture']) {
      const note = declineNote(type, "Don't allow Agent Vijai", '54');
      expect(note).toMatch(/"Don't allow Agent Vijai" is for this request/);
      expect(note).toMatch(/asks again the next time it needs it/);
      expect(note).not.toMatch(/"Don't allow Agent Vijai" lasts until/);
      expect(note).toMatch(new RegExp(`"${NEVER_ASK_AGAIN_LABEL}" lasts until you allow it again in Privacy settings`));
    }
  });

  test('only a camera or screen ask that names its agent has the choice', () => {
    expect(neverAskAgainLabel('camera_capture', '54')).toBe('Never ask again for this agent');
    expect(neverAskAgainLabel('screen_capture', '54')).toBe(NEVER_ASK_AGAIN_LABEL);
    // The screen loop's ask names no agent: its no stands, as before.
    expect(neverAskAgainLabel('screen_capture', null)).toBeNull();
    expect(declineNote('screen_capture', "Don't allow", null))
      .toMatch(/"Don't allow" lasts until you allow it again in Privacy settings/);
    // A polling gate's card keeps its standing no.
    expect(neverAskAgainLabel('computer_control', '54')).toBeNull();
    expect(noIsForOneRequest('computer_control', '54')).toBe(false);
    expect(noIsForOneRequest('credential', '54')).toBe(false);
    expect(noIsForOneRequest('camera_capture', '54')).toBe(true);
  });
});

describe('askerOf: the page shows who asks as HARTOS said it', () => {
  // HARTOS consent_service._named sends agent_asker beside agent_name: the
  // name as a card says it.  The page shows that text and words nothing
  // itself; a made-up wording here proves it is not re-derived from the name.
  test("the ask's own wording is shown as sent", () => {
    expect(askerOf({agent_name: 'Vijai', agent_asker: 'Agent Vijai'})).toBe('Agent Vijai');
    expect(askerOf({agent_name: 'Vijai', agent_asker: 'The agent Vijai'})).toBe('The agent Vijai');
    expect(askerOf({agent_name: 'Vijai', agent_asker: '  Agent Vijai '})).toBe('Agent Vijai');
  });

  test('a payload with only a name is worded as before', () => {
    expect(askerOf({agent_name: 'Vijai'})).toBe('Agent Vijai');
    expect(askerOf({agent_name: 'Agent Smith'})).toBe('Agent Smith');
    expect(askerOf({agent_name: 'agent smith'})).toBe('agent smith');
    expect(askerOf({agent_name: 'Agentic'})).toBe('Agent Agentic');
    expect(askerOf({agent_name: 'Vijai', agent_asker: '   '})).toBe('Agent Vijai');
    expect(askerOf({agent_name: 'Vijai', agent_asker: null})).toBe('Agent Vijai');
  });

  test('nobody named is "An agent"', () => {
    expect(askerOf({})).toBe('An agent');
    expect(askerOf({agent_name: '  '})).toBe('An agent');
    expect(askerOf(undefined)).toBe('An agent');
  });
});

describe("declineLabel: the button says the ask's own wording", () => {
  test('an ask that says who asks is declined in those words', () => {
    expect(declineLabel('computer_control', '7', 'Vijai', 'The agent Vijai'))
      .toBe("Don't allow The agent Vijai");
    expect(declineLabel('computer_control', '7', 'Vijai', 'Agent Vijai'))
      .toBe("Don't allow Agent Vijai");
  });

  test('without it the name is worded as before, and no name is "this agent"', () => {
    expect(declineLabel('computer_control', '7', 'Vijai')).toBe("Don't allow Agent Vijai");
    expect(declineLabel('computer_control', '7', 'Agent Smith', '')).toBe("Don't allow Agent Smith");
    expect(declineLabel('computer_control', '7', '', '')).toBe("Don't allow this agent");
    expect(declineLabel('computer_control', '7')).toBe("Don't allow this agent");
  });

  test("a phone's button never names anyone, whatever the ask carries", () => {
    expect(declineLabel('device_access', null, 'Giri', 'Agent Giri')).toBe("Don't allow");
    expect(declineLabel('device_access', '7', 'Giri', 'Agent Giri')).toBe("Don't allow");
    expect(declineLabel('computer_control', null, 'Vijai', 'Agent Vijai')).toBe("Don't allow");
  });
});

describe('askerName is a fallback no current payload reaches', () => {
  // What each current producer sends, with HARTOS's own wording of a name
  // the page's old copy of the rule words differently (JS's word boundary is
  // not Python's: HARTOS says "Agent AgentÜber", askerName says "AgentÜber").
  // If any of these were worded by the fallback, the text would differ.
  const NAME = 'AgentÜber';
  const HARTOS_SAYS = 'Agent AgentÜber';
  const CURRENT = {
    // HARTOS consent_service._named + _emit, 08ffbc73a
    'a consent ask': {type: 'consent.request', consent_type: 'computer_control',
      scope: '*', agent_id: '61', agent_name: NAME, agent_asker: HARTOS_SAYS, reason: ''},
    'a consent notice': {type: 'consent.auto_granted', consent_type: 'data_access',
      scope: '*', agent_id: '61', agent_name: NAME, agent_asker: HARTOS_SAYS},
    // Nunba routes/chatbot_routes.py agent_contact_request, both branches
    "an owned agent's message": {type: 'agent_message', agent_id: '61', agent_name: NAME,
      agent_asker: HARTOS_SAYS, message: 'hello', reason: 'x', request_id: 'r1',
      requires_consent: false},
    "an agent's contact request": {type: 'agent_contact_request', agent_id: '61',
      agent_name: NAME, agent_asker: HARTOS_SAYS, reason: 'x', request_id: 'r2',
      requires_consent: true},
  };

  test('the page words that name differently, which is why it must not', () => {
    expect(askerName(NAME)).not.toBe(HARTOS_SAYS);
  });

  test.each(Object.entries(CURRENT))('%s is shown in HARTOS\'s words', (_label, payload) => {
    expect(payload.agent_asker).toBeTruthy();
    expect(askerOf(payload)).toBe(HARTOS_SAYS);
    expect(declineLabel('computer_control', payload.agent_id, payload.agent_name, payload.agent_asker))
      .toBe(`Don't allow ${HARTOS_SAYS}`);
  });

  test('an ask from a HARTOS before agent_asker is still worded, by the fallback', () => {
    expect(askerOf({agent_name: 'Vijai'})).toBe('Agent Vijai');
    expect(declineLabel('computer_control', '61', 'Vijai')).toBe("Don't allow Agent Vijai");
  });
});
