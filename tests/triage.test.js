// Tests for decide-once triage (allow all waiting approvals once, end all ready) in the pages. Run:  node tests/triage.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const read = f => fs.readFileSync(path.join(__dirname, '..', f), 'utf8');
const block = (html, tag) => html.split(`// <${tag}>`)[1].split(`// </${tag}>`)[0];

const prom = (extra = {}) => ({summary: ['Bash command', 'ls'], options: ['Allow once', 'Allow always', 'Reject'], selected: 0, sig: 's1', ...extra});

// the same eligibility rule on the web page and the phone page
for (const f of ['godview.html', 'pocket.html']) {
  const html = read(f);
  const {allowOnceOk, bulkOnceItems} = new Function(block(html, 'triage') + '; return {allowOnceOk, bulkOnceItems};')();
  assert.strictEqual(allowOnceOk(prom()), true, f);
  assert.strictEqual(allowOnceOk(prom({options: ['Allow once', 'Reject']})), true, f);
  assert.strictEqual(allowOnceOk(prom({kind: 'question'})), false, f);                       // questions are never bulk-answered
  assert.strictEqual(allowOnceOk(prom({selected: null})), false, f);                        // no readable highlight: leave it
  assert.strictEqual(allowOnceOk(prom({options: ['Allow always', 'Reject']})), false, f);    // must offer Allow once
  assert.strictEqual(allowOnceOk(prom({options: ['Allow once']})), false, f);                // and Reject
  assert.strictEqual(allowOnceOk(prom({summary: ['Codex asks whether to trust this folder']})), false, f);
  assert.strictEqual(allowOnceOk(prom({labels: ['Trust this folder', 'No']})), false, f);
  assert.strictEqual(allowOnceOk(null), false, f);
  assert.deepStrictEqual(bulkOnceItems([{pane: 'w1:p1', sig: 'a'}, {pane: 'box/w2:p2', sig: 'b'}], 'pane'),
    {items: [{pane: 'w1:p1', sig: 'a'}, {pane: 'box/w2:p2', sig: 'b'}]}, f);
  assert.ok(html.includes('permission_all'), f + ' calls permission_all');
  assert.ok(/never always/.test(html), f + ' says never always');
  assert.ok(/changed since this list was drawn/.test(html), f + ' says changed prompts are left for you');
}

// the web inbox shows "allow all once" only when 2+ eligible approvals wait, behind a confirm listing each one
const web = read('godview.html');
assert.ok(web.includes('const picks=allowOncePicks();'));
assert.ok(web.includes('if(picks.length>=2)h+=`<div class="ir k-all">'));
assert.ok(web.includes('data-perm-all="once"'));
assert.ok(web.includes("if(pab){e.stopPropagation();permAllOnce();return}"));
assert.ok(web.includes("if(!await ask({title:`Allow all ${picks.length} once?`"));
assert.ok(web.includes("const r=await post('permission_all',bulkOnceItems(picks));"));

// the phone shows both bulk buttons only with 2+, and "end all ready" never forces
const pocket = read('pocket.html');
const endall = pocket.split('async function endAllReady(){')[1].split('\nasync function ')[0];
assert.ok(endall.includes("act('end_agent',{pane:cur.id})"));
assert.ok(!endall.includes('force_end_agent'));
assert.ok(endall.includes('for(const a of list)') && endall.includes('await act('));   // one at a time
assert.ok(pocket.includes('g.ready.length>=2?'));
console.log('triage: all assertions passed');
