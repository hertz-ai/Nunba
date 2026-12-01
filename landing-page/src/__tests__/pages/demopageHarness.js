/**
 * What Demopage's harnesses hand the page lines they cut out of Demopage.js
 * and run (demopageReplyShowsOnce, demopageEveryMessageHasItsFace,
 * demopageTextOnlyVoiceOnTheDeviceUsed, demopageVoiceOnTheDeviceUsed,
 * components/companionTurnSpeaksOnTheDesktop).
 *
 * Since 07ebe6b9 a pushed reply, clip, face or text-only send calls
 * takeHeardTurnRef.current(request_id): an open-mic final HARTOS took up
 * becomes the page's current turn (chatRetry.promoteHeardTurn), and the page
 * then stops the earlier turn's voice and sets its requestId state.  A
 * harness gives the page its real turn rule on the harness's own
 * requestIdRef; the voice it would stop and the state it would set are not
 * what these harnesses count (c5cc63b4 first did this in
 * demopageReplyShowsOnce).  promoteHeardTurn is passed in so a harness with
 * its own copy of chatRetry (jest.isolateModules, jest.resetModules) uses
 * that copy's record of heard turns.
 */
export function heardTurnRule(requestIdRef, promoteHeardTurn) {
  return {current: (rawId) => promoteHeardTurn(requestIdRef, rawId)};
}

// CRA runs every file in __tests__/ as a test suite (as testHelpers.js notes).
test('the heard-turn rule asks the given rule about the harness turn', () => {
  const asked = [];
  const requestIdRef = {current: 'turn-1'};
  const rule = heardTurnRule(requestIdRef, (ref, id) => { asked.push([ref, id]); return false; });
  expect(rule.current('turn-2')).toBe(false);
  expect(asked).toEqual([[requestIdRef, 'turn-2']]);
});
