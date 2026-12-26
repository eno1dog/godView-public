// Tests for the live terminal's key mapping in godview.html. Run:  node tests/term.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', 'godview.html'), 'utf8');
const src = html.split('// <termkeys>')[1].split('// </termkeys>')[0];
const termKeyFor = new Function(src + '; return termKeyFor;')();
const k = (key, o = {}) => termKeyFor({key, ctrlKey: false, metaKey: false, altKey: false, ...o});

assert.deepStrictEqual(k('a'), {text: 'a'});
assert.deepStrictEqual(k('A'), {text: 'A'});
assert.deepStrictEqual(k(' '), {text: ' '});
assert.deepStrictEqual(k('é'), {text: 'é'});
assert.deepStrictEqual(k('Enter'), {keys: ['enter']});
assert.deepStrictEqual(k('Backspace'), {keys: ['backspace']});
assert.deepStrictEqual(k('Tab'), {keys: ['tab']});
assert.deepStrictEqual(k('ArrowUp'), {keys: ['up']});
assert.deepStrictEqual(k('ArrowLeft'), {keys: ['left']});
assert.deepStrictEqual(k('Escape'), {keys: ['esc']});
assert.deepStrictEqual(k('c', {ctrlKey: true}), {keys: ['ctrl+c']});
assert.deepStrictEqual(k('C', {ctrlKey: true}), {keys: ['ctrl+c']});     // caps lock or shift still means ctrl+c
assert.deepStrictEqual(k('d', {ctrlKey: true}), {keys: ['ctrl+d']});
// anything the hub would refuse is never even sent: other ctrl keys, alt, meta, function and unknown keys
for (const key of ['q', 'x', 'b', 'p', 'v', '[', ']']) assert.strictEqual(k(key, {ctrlKey: true}), null, 'ctrl+' + key);
assert.strictEqual(k('a', {altKey: true}), null);
assert.strictEqual(k('c', {metaKey: true}), null);
assert.strictEqual(k('F5'), null);
assert.strictEqual(k('Shift'), null);
assert.strictEqual(k('Dead'), null);
assert.strictEqual(k('Home'), null);
console.log('term key mapping ok');

// ---- the terminal's colour renderer and width fitting ----
const asrc = html.split('// <ansi>')[1].split('// </ansi>')[0];
const {ansiHtml, termFit} = new Function(asrc + '; return {ansiHtml, termFit};')();
{
  const r = ansiHtml('\x1b[31mred\x1b[0m plain\n  indented');
  assert.ok(r.html.includes('<span style="color:#cd3131">red</span>'), r.html);
  assert.ok(r.html.includes(' plain\n  indented'), 'indent and newlines are kept');
  assert.strictEqual(r.cols, 10); assert.strictEqual(r.rows, 2);
  // everything but colour is dropped, and what is left is escaped: nothing a program prints becomes markup
  const evil = ansiHtml('<img src=x onerror=1>\x1b]0;title\x07\x1b[2J\x1b[Hok\x07\x00');
  assert.ok(!evil.html.includes('<img') && evil.html.includes('&lt;img'), evil.html);
  assert.ok(!evil.html.includes('title') && !evil.html.includes('\x1b') && evil.html.endsWith('ok'), JSON.stringify(evil.html));
  assert.ok(ansiHtml('\x1b[38;5;196mx').html.includes('color:rgb(255,0,0)'));
  assert.ok(ansiHtml('\x1b[48;2;1;2;3mx').html.includes('background:rgb(1,2,3)'));
  assert.ok(!ansiHtml('\x1b[38;2;999;0;0mx').html.includes('999'), 'out-of-range colours are ignored');
  assert.ok(ansiHtml('\x1b[1;4mx').html.includes('font-weight:700;text-decoration:underline'));
  assert.ok(!ansiHtml('\x1b[31;"><script>mx').html.includes('<script'));
  assert.strictEqual(ansiHtml('').html, ''); assert.strictEqual(ansiHtml(null).cols, 0);
}
assert.strictEqual(termFit(200, 1500), 12);       // 200 columns in 1500 px
assert.strictEqual(termFit(80, 1500), 14);          // capped: a narrow terminal is not blown up
assert.strictEqual(termFit(400, 1000), 9);          // floored: below it, scroll sideways instead
assert.strictEqual(termFit(0, 1000), 14);
console.log('term ansi/fit ok');

// ---- the globe: one orbit per computer, pulses leaving the planet ----
const osrc = html.split('// <orbits>')[1].split('// </orbits>')[0];
const {groupByMachine, pulseAt} = new Function(osrc + '; return {groupByMachine, pulseAt};')();
{
  const ps = [{id: 1, m: 'vm'}, {id: 2, m: 'laptop'}, {id: 3, m: 'vm'}, {id: 4, m: 'homeserver'}];
  const gs = groupByMachine(ps, p => p.m, 'homeserver');
  assert.deepStrictEqual(gs.map(g => g.key), ['homeserver', 'laptop', 'vm']);        // this computer first, then by name
  assert.deepStrictEqual(gs.map(g => g.panes.length), [1, 1, 2]);
  assert.deepStrictEqual(groupByMachine([], p => p.m, 'x'), []);
  for (const t of [0, 0.3, 17.77, 1e6]) for (let i = 0; i < 4; i++) { const u = pulseAt(i, 4, t, 0.5); assert.ok(u >= 0 && u < 1, `pulse ${u}`); }
  assert.ok(Math.abs(pulseAt(1, 4, 0, 0.5) - pulseAt(0, 4, 0, 0.5) - 0.25) < 1e-9);  // pulses are spaced evenly along the line
  assert.ok(pulseAt(0, 4, 1, 0.5) > pulseAt(0, 4, 0, 0.5));                           // and move outward over time
}
console.log('orbits ok');

// ---- the command palette: a computer's name means every agent on it, and plain terminals are not messaged in bulk ----
{
  const m = html.match(/const machineNames=[^\n]*\nfunction palWho\(tok\)\{[\s\S]*?\n\}\n/);
  assert.ok(m, 'palWho found');
  const S = {localName: 'laptop'}, panes = [
    {pane_id: 'a', agent: 'opencode', machine: 'horizon-llm'}, {pane_id: 'b', agent: 'opencode', machine: 'horizon-llm'},
    {pane_id: 'sh', agent: '', machine: 'horizon-llm'}, {pane_id: 'c', agent: 'opencode'}];
  const f = new Function('S', 'palAgents', 'machineOf', 'stalled', 'stOf', 'wsKey', 'nameOf', 'wsOf', m[0] + '; return palWho;')(
    S, () => panes, p => p.machine || S.localName, () => false, () => 'idle', () => '', p => p.pane_id, () => '');
  assert.deepStrictEqual(f('horizon-llm').map(p => p.pane_id), ['a', 'b', 'sh']);
  assert.deepStrictEqual(f('"Laptop"').map(p => p.pane_id), ['c']);
}
const ps = html.match(/function palSplit\(targets,cmd\)\{[\s\S]*?\n\}\n/)[0];
{
  const split = new Function('viewOnly', 'stOf', 'isShell', ps + '; return palSplit;')(() => false, () => 'idle', p => !p.agent);
  const t = [{pane_id: 'a', agent: 'opencode'}, {pane_id: 'sh', agent: ''}];
  const r = split(t, 'msg');
  assert.deepStrictEqual(r.ok.map(p => p.pane_id), ['a']); assert.ok(/command/.test(r.skipped[0][1]));
  assert.deepStrictEqual(split([t[1]], 'msg').ok.map(p => p.pane_id), ['sh']);       // naming one terminal on purpose still works
}
console.log('palette machine targets ok');

// ---- git from Cmd-K: choosing repos and what each action applies to ----
{
  const src = html.split('// <gitcmd>')[1].split('// </gitcmd>')[0];
  const canPush = new Function('return x=>!!x.r.remote&&x.r.ahead!==0')();
  const {gitRepos, gitTargets, gitSplit, gitLine} = new Function('canPush', src + '; return {gitRepos, gitTargets, gitSplit, gitLine};')(canPush);
  const R = (name, o) => Object.assign({name, path: '/h/' + name, project: '', branch: 'main', dirty: 0, ahead: 0, behind: 0, remote: 'github.com/me/' + name}, o);
  const g = {machines: [
    {machine: 'laptop', local: false, repos: [R('a', {dirty: 2}), R('b', {ahead: 3}), R('c', {behind: 1}), R('scratch', {ahead: -1, remote: ''})]},
    {machine: 'vm', local: false, repos: [R('a', {ahead: -1}), R('d', {dirty: 1, behind: 2})]}]};
  assert.strictEqual(gitRepos(g).length, 6);
  assert.strictEqual(gitTargets(g, 'all').length, 6);
  assert.deepStrictEqual(gitTargets(g, 'dirty').map(x => x.m + '/' + x.r.name), ['laptop/a', 'vm/d']);
  assert.deepStrictEqual(gitTargets(g, 'ahead').map(x => x.m + '/' + x.r.name), ['laptop/b', 'vm/a']);          // a repo with no remote can never be pushed, so it is not "ahead"
  assert.deepStrictEqual(gitTargets(g, 'behind').map(x => x.r.name), ['c', 'd']);
  assert.deepStrictEqual(gitTargets(g, 'VM').map(x => x.r.name), ['a', 'd']);                                  // a computer's name means all of its repos
  assert.deepStrictEqual(gitTargets(g, 'm:lap').map(x => x.r.name), ['a', 'b', 'c', 'scratch']);
  assert.deepStrictEqual(gitTargets(g, 'a').map(x => x.m + '/' + x.r.name), ['laptop/a', 'laptop/scratch', 'vm/a']);   // a name matches by part of the name or folder
  assert.deepStrictEqual(gitTargets(g, 'zzz'), []);
  const all = gitTargets(g, 'all');
  const c = gitSplit('commit', all), p = gitSplit('push', all), l = gitSplit('pull', all);
  assert.deepStrictEqual(c.ok.map(x => x.m + '/' + x.r.name), ['laptop/a', 'vm/d']);
  assert.deepStrictEqual(p.ok.map(x => x.m + '/' + x.r.name), ['laptop/b', 'vm/a']);
  assert.ok(p.skip.some(([x, w]) => x.r.name === 'scratch' && /no remote/.test(w)));
  assert.deepStrictEqual(l.ok.map(x => x.r.name), ['c']);                                                      // behind and clean; d is behind but has uncommitted changes
  assert.ok(l.skip.some(([x, w]) => x.r.name === 'd' && /uncommitted/.test(w)));
  assert.ok(/laptop · a · main · \*2 uncommitted/.test(gitLine(all[0])) && /new branch/.test(gitLine(gitTargets(g, 'vm')[0])));
}
console.log('git commands ok');

// ---- the side panel: audit rows, the merged feed and the overview lines ----
{
  const src = html.split('// <panel>')[1].split('// </panel>')[0];
  const {auditEvent, feedRows, overviewLines} = new Function(src + '; return {auditEvent, feedRows, overviewLines};')();
  const a1 = auditEvent({t: 100, op: 'git_push', name: 'Gazette', ok: 1}), a2 = auditEvent({t: 110, op: 'denied:send_prompt', pane: 'w1:p1'}), a3 = auditEvent({t: 120, op: 'loop_started', actor: 'loop', name: 'abc123'});
  assert.deepStrictEqual([a1.who, a1.what, a1.group, a1.bad], ['you', 'pushed', 'git', false]);
  assert.deepStrictEqual([a2.what, a2.bad, a2.group], ['message sent (refused)', true, 'you']);
  assert.deepStrictEqual([a3.who, a3.group], ['loop', 'agents']);
  assert.strictEqual(auditEvent({op: 'x'}), null); assert.strictEqual(auditEvent(null), null);
  assert.strictEqual(auditEvent({t: 5, op: 'some_new_op'}).what, 'some new op');                              // an op the page does not know yet is still readable
  const ev = [{seq: 1, t: 105, pane: 'w1:p1', from: 'idle', to: 'working'}, {seq: 2, t: 90, pane: 'gone', from: 'a', to: 'b'}, {seq: 1, t: 105, pane: 'w1:p1', from: 'idle', to: 'working'}];
  const ids = new Set(['w1:p1']);
  const all = feedRows(ev, [a1, a2, a3, a1], ids, 'all');
  assert.deepStrictEqual(all.map(r => r.t), [100, 105, 110, 120]);                                           // sorted, deduped, rows for vanished panes dropped
  assert.deepStrictEqual(feedRows(ev, [a1, a2, a3], ids, 'git').map(r => r.what), ['pushed']);
  assert.deepStrictEqual(feedRows(ev, [a1, a2, a3], ids, 'you').map(r => r.what), ['message sent (refused)']);
  assert.deepStrictEqual(feedRows(ev, [a1, a2, a3], ids, 'agents').map(r => r.kind), ['status', 'audit']);
  assert.strictEqual(feedRows([], Array.from({length: 100}, (_, i) => auditEvent({t: i + 1, op: 'send_keys'})), ids, 'all').length, 60);
  const L = overviewLines({counts: {blocked: 0, working: 0}, agents: 18, computers: [{name: 'laptop', local: true, agents: 10, control: true}, {name: 'vm', stale: false, age: '4s', agents: 7, control: false}], lease: null, git: {repos: 3, dirty: 1, ahead: 2, behind: 0}, loops: [{name: 'agent', paused: false, more: 'round 3'}], previews: [{name: 'gazette', url: 'http://x:8780/', more: 'vm · up 5m'}]});
  assert.deepStrictEqual(L.map(l => l.k), ['now', 'pc', 'pc', 'mgr', 'git', 'loop', 'prev']);
  assert.strictEqual(L[0].text, 'ALL QUIET'); assert.ok(/18 agents on 2 computers/.test(L[0].more)); assert.ok(/view only/.test(L[2].more) && !/view only/.test(L[1].more));
  assert.strictEqual(L[3].more, 'none holding the lease'); assert.ok(/1 uncommitted · 2 unpushed · 0 behind/.test(L[4].more)); assert.strictEqual(L[6].href, 'http://x:8780/');
  assert.strictEqual(overviewLines({counts: {blocked: 2, working: 1}, agents: 1, computers: [], lease: {holder: 'ctl-x', expires_in: 90}})[0].cls, 'bad');   // waiting on you outranks working
}
console.log('panel helpers ok');

// ---- previews: which preview belongs to an agent, and its status line ----
{
  const src = html.split('// <preview>')[1].split('// </preview>')[0];
  const {previewFor, previewLine} = new Function(src + '; return {previewFor, previewLine};')();
  const vs = [{machine: 'vm', name: 'gazette', cwd: '/home/agent/projects/10_Gazette', running: true, uptime: 7380, behind: 2, branch: 'self-improve/x', commit: 'abc123'},
              {machine: 'vm', name: 'other', cwd: '/home/agent/projects/Other', running: false, uptime: 0, behind: 0}];
  assert.strictEqual(previewFor({machine: 'vm', cwd: '/home/agent/projects/10_Gazette'}, vs).name, 'gazette');
  assert.strictEqual(previewFor({machine: 'vm', cwd: '/home/agent/projects/10_Gazette/gazette/'}, vs).name, 'gazette');       // an agent in a sub-folder of the project
  assert.strictEqual(previewFor({machine: 'vm', cwd: '/home/agent/projects/10_GazetteX'}, vs), null);                       // a folder that only starts with the same letters
  assert.strictEqual(previewFor({machine: 'laptop', cwd: '/home/agent/projects/10_Gazette'}, vs), null);                    // another computer's agent has no preview here
  assert.strictEqual(previewFor({machine: 'vm', cwd: ''}, vs), null); assert.strictEqual(previewFor({cwd: '/x'}, null), null);
  assert.strictEqual(previewLine(vs[0]), 'running 2h03 · self-improve/x @ abc123 · 2 newer commits since it started');
  assert.strictEqual(previewLine(Object.assign({}, vs[0], {behind: 1, uptime: 90})), 'running 1m · self-improve/x @ abc123 · 1 newer commit since it started');
  assert.strictEqual(previewLine(Object.assign({}, vs[0], {behind: 0})), 'running 2h03 · self-improve/x @ abc123 · up to date');
  assert.strictEqual(previewLine(vs[1]), 'not running');
}
console.log('previews ok');

// ---- the command line: every command is reachable, unique and handled ----
{
  const start = html.indexOf('const PCMDS=[');
  const end = html.indexOf('\n];', start);
  const PCMDS = new Function(html.slice(start, end + 3).replace('const PCMDS=', 'return ').replace(/;\s*$/, ';'))();
  const body = html.slice(0, start) + html.slice(end);                                      // the page without the command table itself
  const seen = new Map();
  for (const c of PCMDS) {
    assert.ok(c.c && c.use && c.d, 'command needs a name, a usage line and a description: ' + JSON.stringify(c.c));
    assert.ok(c.use.startsWith('/'), 'usage starts with a slash: ' + c.c);
    for (const n of [c.c, ...(c.al || [])]) {
      assert.ok(!seen.has(n), `the name "${n}" is used by both "${seen.get(n)}" and "${c.c}", so one of them can never be reached`);
      seen.set(n, c.c);
    }
    assert.ok(body.includes(`'${c.c}'`), 'no handler found for /' + c.c);
  }
  for (const must of ['commit', 'push', 'pull', 'gitstatus', 'brain', 'ask', 'preview', 'subagents', 'stopnow', 'selfreview', 'dream', 'changes', 'computers', 'vpn', 'refresh', 'layout', 'keys', 'compact', 'wall', 'theme', 'new', 'alerts', 'usage', 'planet', 'agents', 'git'])
    assert.ok(seen.has(must), 'missing command /' + must);
  assert.ok(PCMDS.length >= 45, 'expected the full command set, got ' + PCMDS.length);
}
console.log('command table ok');
