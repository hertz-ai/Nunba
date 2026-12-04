/* eslint-disable */
/**
 * Every page that lists agents asks for the signed-in person's agents.
 *
 * Live 1 Dec 2026 on the owner's desktop: GET /prompts?user_id=10202 lists
 * 82 agents (79 local, 3 cloud), but the agents panel (components/Agent/
 * Agents.js) and the agent page (Social/Agents/AgentProfilePage.jsx) called
 * chatApi.getPrompts() with no user id and got only the built-ins, so his
 * own agents never showed there.  The user id comes from the one auth
 * session hook (hooks/useAuthSession); a call with no argument is the bug.
 */
const fs = require('fs');
const path = require('path');

const SRC = path.resolve(__dirname, '../../..');

function sourceFiles(dir) {
  const out = [];
  for (const entry of fs.readdirSync(dir, {withFileTypes: true})) {
    if (entry.name === '__tests__' || entry.name === 'node_modules') continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...sourceFiles(full));
    else if (/\.(js|jsx)$/.test(entry.name)) out.push(full);
  }
  return out;
}

describe('agent lists name their user', () => {
  it('no page calls chatApi.getPrompts() without the user id', () => {
    const offenders = [];
    for (const file of sourceFiles(SRC)) {
      // CRLF checkouts: compare on normalised text.
      const text = fs.readFileSync(file, 'utf8').replace(/\r\n/g, '\n');
      if (/\.getPrompts\(\s*\)/.test(text)) offenders.push(path.relative(SRC, file));
    }
    expect(offenders).toEqual([]);
  });

  it('the agents panel and the agent page take the user id from the auth session hook', () => {
    for (const rel of ['components/Agent/Agents.js', 'components/Social/Agents/AgentProfilePage.jsx']) {
      const text = fs.readFileSync(path.join(SRC, rel), 'utf8');
      expect({rel, imports: /from ['"][./]*hooks\/useAuthSession['"]/.test(text)})
        .toEqual({rel, imports: true});
    }
  });
});
