/**
 * services/gameApiBody: the one reader of a gamesApi answer.
 *
 * gamesApi resolves to the response BODY ({success, data, meta}); the payload
 * is body.data.  Reading body.data.data, as GameHub, ActivityHub,
 * useGameCatalog and useMultiplayerSync each did, found nothing.
 */
import {gameListFrom, gameSessionFrom} from '../../services/gameApiBody';

describe('gameSessionFrom', () => {
  it('is the session in a successful answer', () => {
    const session = {id: 's1', status: 'waiting'};
    expect(gameSessionFrom({success: true, data: session})).toBe(session);
  });

  it('is null for a refusal, an empty answer or nothing', () => {
    expect(gameSessionFrom({success: false, data: {id: 's1'}})).toBeNull();
    expect(gameSessionFrom({success: true})).toBeNull();
    expect(gameSessionFrom(undefined)).toBeNull();
  });

  it('does not read the payload one level too deep', () => {
    // The old reads: body.data.data, i.e. a field of the session.
    expect(gameSessionFrom({success: true, data: {id: 's1', data: null}}).id).toBe('s1');
  });
});

describe('gameListFrom', () => {
  it('is the list in a list or catalog answer', () => {
    const games = [{id: 'g1'}, {id: 'g2'}];
    expect(gameListFrom({success: true, data: games, meta: {}})).toBe(games);
  });

  it('is [] when the payload is not a list', () => {
    expect(gameListFrom({success: true, data: {id: 'g1'}})).toEqual([]);
    expect(gameListFrom({success: false})).toEqual([]);
    expect(gameListFrom(null)).toEqual([]);
  });
});
