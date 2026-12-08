/**
 * What a gamesApi answer holds (services/socialApi gamesApi).
 *
 * gamesApi resolves to the response BODY, {success, data, meta}
 * (axiosFactory's response interceptor returns response.data).  These two
 * read its payload: the one rule for every gamesApi caller.  Callers that
 * read `res.data.data` got `.data` of the payload itself, so no lobby, no
 * backend catalog and no quick-match or created session was ever seen;
 * the ones that read `res.data.data || res.data` worked only because a
 * session has no `data` field.
 *
 * A module of its own, not socialApi.js: tests replace socialApi with a
 * mock of gamesApi, and the rule must stay the real one under them.
 */

/**
 * The payload of a single-answer call, or null: the session in a create /
 * join / quick-match / get / results answer, the entry (or entries) in a
 * catalog-by-id answer.
 */
export function gameSessionFrom(body) {
  return body?.success && body.data ? body.data : null;
}

/** The list in a list / catalog answer, or [] when there is none. */
export function gameListFrom(body) {
  return Array.isArray(body?.data) ? body.data : [];
}
