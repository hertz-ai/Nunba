/**
 * The persona card read after it is saved is the saved card, not a cached one.
 *
 * DiscoverableTogglePanel reads GET /encounter/persona only when it mounts
 * and saves "share my interests" with PUT /encounter/persona.  socialApi's
 * client (services/axiosFactory) caches every GET for 60 s (apiCache
 * DEFAULT_TTL), so without an invalidation rule for the PUT, opening the
 * panel again within a minute of a save showed the choice from before it.
 * Checked at the wire with the real factory and the real cache.
 */
import {apiCache} from '../../services/apiCache';
import {bleEncounterApi} from '../../services/socialApi';

import axios from 'axios';

jest.mock('axios', () =>
  jest.requireActual('../../testSupport/axiosWire').wireAxios()
);

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  apiCache.clearAll();
  apiCache.clearPublic();
});

it('re-reads the card from the server after it is saved', async () => {
  let saved = {interests_discoverable: false};
  // axiosWire routes every non-POST request (GET and PUT) to axios.get.
  axios.get.mockImplementation(async (url, body, config) => {
    if (String(config.method).toLowerCase() === 'put') {
      saved = {...saved, ...body};
      return {data: {success: true, data: saved}};
    }
    return {data: {success: true, data: saved}};
  });

  const before = await bleEncounterApi.getPersona();
  expect(before.data.interests_discoverable).toBe(false);

  await bleEncounterApi.setPersona({interests_discoverable: true});

  const after = await bleEncounterApi.getPersona();
  expect(after.data.interests_discoverable).toBe(true);
  const reads = axios.get.mock.calls.filter(
    ([, , config]) => String(config.method).toLowerCase() === 'get'
  );
  expect(reads).toHaveLength(2);
});
