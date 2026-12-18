/**
 * #230: the open desktop page reads its agent list again (owner 9 Dec, "do #38 and #39 by eod today").
 *
 * Live on build #37, 9 Dec: Face Test Cut's idle clip was made at 01:10, and /prompts listed it with its
 * idle filler, yet the open page kept the voice orb at 01:29.  Face Test Kept, built at 01:24, was
 * missing from All Agents.  The page read /prompts only on an agent, user, retry or session change.
 *
 * Now a re-read is asked for when All Agents opens, and every minute while the open agent has a face
 * but no idle clip yet.  That re-read refreshes the list and the open agent's own record only; it never
 * chooses an agent again, so a chat in hand or a creation in progress is left as it is.
 *
 * Demopage is too large to render in a unit test, so each piece is cut out of Demopage.js and run as
 * written, the way the other Demopage tests do.
 */
import {agentKey} from '../../utils/agentMediaMode';
import {idleLinkOf} from '../../utils/idleFace';

import fs from 'fs';
import path from 'path';

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8');

function cut(start, end) {
  const a = SRC.indexOf(start);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = SRC.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return SRC.slice(a, b);
}

function run(code, scope, ret) {
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  return new Function(...names, `${code}\n${ret ? `return ${ret};` : ''}`)(...names.map((n) => scope[n]));
}

// The list-only branch of fetchPrompts, cut from its comment to the local-list comment after it.
const LIST_ONLY = cut('        // #230: a re-read asked for while an agent is open',
  '        // Local /prompts already merges HARTOS + cloud agents');
// The two places that ask for a re-read.
const ON_ALL_AGENTS = cut('    if (showAgentsOverlay && allAgents.length > 0) {', '\n  }, [showAgentsOverlay]);');
const WHILE_NO_CLIP = cut('    if (!openedAgentHasFace || idleLinkOf(currentAgent)', '\n  }, [openedAgentKey, openedAgentHasFace,');
const IDLE_EFFECT = cut('    const switched = idleAgentKeyRef.current !== openedAgentKey;',
  '    // eslint-disable-next-line react-hooks/exhaustive-deps');

const CLIP = '/avatar/idle/1796757290938.mp4';
const IDLE = {type: 'idle', page_link: CLIP, source: 'local_face'};

function listOnly({prevList, prevCurrent, listed}) {
  const out = {list: prevList, current: prevCurrent, calls: 0};
  run(`(() => {${LIST_ONLY}})()`, {
    listOnly: true, allAgents: listed, agentKey,
    setAllAgents: (f) => { out.calls += 1; out.list = typeof f === 'function' ? f(out.list) : f; },
    setCurrentAgent: (f) => { out.calls += 1; out.current = typeof f === 'function' ? f(out.current) : f; },
  });
  return out;
}

describe('#230: the open page reads its agent list again', () => {
  it("the open agent's idle clip made since the page loaded reaches it, and the panel shows it", () => {
    const cut1 = {prompt_id: 1796757290938, name: 'Face Test Cut', teacher_avatar_id: 1000000074,
      image_url: '/portrait/74.png', fillers: []};
    const got = listOnly({
      prevList: [cut1], prevCurrent: cut1,
      // the listing's own row: the idle clip is new; an empty portrait never erases the known one
      listed: [{prompt_id: 1796757290938, name: 'Face Test Cut', teacher_avatar_id: 1000000074,
        image_url: '', fillers: [IDLE]}],
    });
    expect(idleLinkOf(got.current)).toBe(CLIP);
    expect(got.current.image_url).toBe('/portrait/74.png');
    expect(idleLinkOf(got.list[0])).toBe(CLIP);

    // The one idle effect then puts the clip on the panel in place of the orb (no video showing).
    const shown = {video: null};
    run(IDLE_EFFECT, {
      idleAgentKeyRef: {current: agentKey(cut1)}, openedAgentKey: agentKey(got.current),
      openedIdleLink: idleLinkOf(got.current), mediaMode: 'video', idleVideoUrlRef: {current: null},
      setIdleVideoUrl: () => {},
      setVideoUrl: (f) => { shown.video = typeof f === 'function' ? f(shown.video) : f; },
    });
    expect(shown.video).toBe(CLIP);
  });

  it('an agent built since the page loaded joins the list; rows the listing lacks stay', () => {
    const a = {prompt_id: 1, name: 'A'};
    const synced = {prompt_id: 2, name: 'Synced', _isSynced: true};
    const got = listOnly({
      prevList: [a, synced], prevCurrent: a,
      listed: [{prompt_id: 1, name: 'A'}, {prompt_id: 1796758296810, name: 'Face Test Kept'}],
    });
    expect(got.list.map((r) => r.name)).toEqual(['A', 'Synced', 'Face Test Kept']);
  });

  it('never chooses an agent again: a creation in progress keeps its own record', () => {
    const creating = {id: '1796760000000', prompt_id: 1796760000000, name: 'New Agent',
      create_agent: true, agent_status: 'Creation Mode'};
    const got = listOnly({prevList: [{prompt_id: 1, name: 'A'}], prevCurrent: creating,
      listed: [{prompt_id: 1, name: 'A'}]});
    expect(got.current).toBe(creating);
  });

  it("the open agent keeps its in-chat state while its listed fields refresh", () => {
    const open = {prompt_id: 5, name: 'Story Weaver', agent_status: 'Reuse Mode', fillers: []};
    const got = listOnly({prevList: [open], prevCurrent: open,
      listed: [{prompt_id: '5', name: 'Story Weaver', fillers: [IDLE]}]});
    expect(got.current.agent_status).toBe('Reuse Mode');
    expect(idleLinkOf(got.current)).toBe(CLIP);
  });

  // Review rv_page_NO F1: the sync rule (a stored record with a newer updated_at wins on the values
  // it holds) holds on a list-only read too; the /prompts row carries no updated_at.
  const SYNCED = {prompt_id: 359, name: 'Bedtime Stories', image_url: '/uploads/avatars/new_face.png',
    updated_at: '2026-12-08T11:56:00', _isSynced: true, fillers: []};
  const LISTED_359 = {prompt_id: 359, name: 'Bedtime Story Narrator',
    image_url: '/uploads/avatars/a9ad5513b9e4_Bedtime_Story_Narrator.png', fillers: []};

  it('a synced record newer than the listing keeps its own fields after a list-only read', () => {
    const got = listOnly({prevList: [SYNCED], prevCurrent: SYNCED, listed: [LISTED_359]});
    expect(got.list[0].name).toBe('Bedtime Stories');
    expect(got.list[0].image_url).toBe('/uploads/avatars/new_face.png');
    expect(got.current.name).toBe('Bedtime Stories');
    expect(got.current.image_url).toBe('/uploads/avatars/new_face.png');
  });

  it('a synced record newer than the listing still gets the idle clip only the listing carries', () => {
    const got = listOnly({prevList: [SYNCED], prevCurrent: SYNCED,
      listed: [{...LISTED_359, fillers: [IDLE]}]});
    expect(idleLinkOf(got.current)).toBe(CLIP);
    expect(idleLinkOf(got.list[0])).toBe(CLIP);
    expect(got.current.name).toBe('Bedtime Stories');
  });

  // #315 (owner's screenshot, 17 Dec 13:05, build #54): every card in All Agents showed the stock
  // picture.  The first list after a start can carry no portrait (the server waits 2 s for them),
  // GET /agents/sync stamps every record as updated now, and all 57 stored records hold image_url
  // ''; so each of the person's own agents was "newer" and its empty picture won every re-read.
  it('a synced record with no picture takes the picture the re-read brings', () => {
    const rumi = {prompt_id: 368, name: 'Rumi', image_url: '', teacher_avatar_id: 1000000051,
      updated_at: '2026-12-17T05:35:00', _isSynced: true, fillers: []};
    const row = {prompt_id: 368, name: 'Rumi', image_url: '/uploads/avatars/7ec8837e8c38_Rumi.jpg',
      teacher_avatar_id: 1000000051, fillers: []};
    const plain = listOnly({prevList: [rumi], prevCurrent: rumi, listed: [row]});
    expect(plain.list[0].image_url).toBe(row.image_url);
    expect(plain.current.image_url).toBe(row.image_url);
    const withClip = listOnly({prevList: [rumi], prevCurrent: rumi, listed: [{...row, fillers: [IDLE]}]});
    expect(withClip.list[0].image_url).toBe(row.image_url);
    expect(idleLinkOf(withClip.list[0])).toBe(CLIP);
  });

  it('a failed local read changes nothing', () => {
    const a = {prompt_id: 1, name: 'A'};
    const got = listOnly({prevList: [a], prevCurrent: a, listed: []});
    expect(got.calls).toBe(0);
    expect(got.list).toEqual([a]);
  });

  it('opening All Agents asks for a list-only re-read once a list is loaded', () => {
    const ask = (showAgentsOverlay, allAgents) => {
      const ref = {current: false};
      let bumped = 0;
      run(ON_ALL_AGENTS, {showAgentsOverlay, allAgents, agentListOnlyRef: ref,
        setAgentRetryTrigger: (f) => { bumped = f(bumped); }});
      return {listOnly: ref.current, bumped};
    };
    expect(ask(true, [{prompt_id: 1}])).toEqual({listOnly: true, bumped: 1});
    expect(ask(false, [{prompt_id: 1}])).toEqual({listOnly: false, bumped: 0});
    expect(ask(true, [])).toEqual({listOnly: false, bumped: 0});  // the boot read is still to come
  });

  describe('a face agent with no idle clip yet asks again every minute', () => {
    beforeEach(() => jest.useFakeTimers());
    afterEach(() => jest.useRealTimers());

    function arm(currentAgent, allAgents = [{prompt_id: 1}]) {
      const ref = {current: false};
      const state = {bumped: 0};
      const cleanup = run(WHILE_NO_CLIP, {
        openedAgentHasFace: Boolean(currentAgent?.teacher_avatar_id), currentAgent, allAgents, idleLinkOf,
        agentListOnlyRef: ref, setAgentRetryTrigger: (f) => { state.bumped = f(state.bumped); },
      });
      return {ref, state, cleanup};
    }

    it('re-reads after a minute while the face has no clip', () => {
      const {ref, state} = arm({prompt_id: 1, teacher_avatar_id: 74, fillers: []});
      jest.advanceTimersByTime(59000);
      expect(state.bumped).toBe(0);
      jest.advanceTimersByTime(1000);
      expect(state.bumped).toBe(1);
      expect(ref.current).toBe(true);
    });

    it('asks nothing for an agent with its clip, a voice agent, or before the list loads', () => {
      for (const [agent, list] of [
        [{prompt_id: 1, teacher_avatar_id: 74, fillers: [IDLE]}, [{prompt_id: 1}]],
        [{prompt_id: 2, name: 'voice only'}, [{prompt_id: 2}]],
        [{prompt_id: 1, teacher_avatar_id: 74, fillers: []}, []],
      ]) {
        const {state} = arm(agent, list);
        jest.advanceTimersByTime(120000);
        expect(state.bumped).toBe(0);
      }
    });

    it('a failed clip link still counts as a clip, so a broken link is not retried every minute', () => {
      // idleFace.js: a failed idle link is retried only at the next listing the page makes anyway.
      const {state} = arm({prompt_id: 1, teacher_avatar_id: 74, fillers: [IDLE]});
      jest.advanceTimersByTime(120000);
      expect(state.bumped).toBe(0);
    });

    it('closing or switching the agent stops the wait', () => {
      const {state, cleanup} = arm({prompt_id: 1, teacher_avatar_id: 74, fillers: []});
      cleanup();
      jest.advanceTimersByTime(120000);
      expect(state.bumped).toBe(0);
    });
  });
});
