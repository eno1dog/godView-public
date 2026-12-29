// Tests for half-written messages shared between the pages, gv and the app. Run: node tests/drafts.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const read = f => fs.readFileSync(path.join(__dirname, '..', f), 'utf8');
const block = (html, tag) => html.split(`// <${tag}>`)[1].split(`// </${tag}>`)[0];

const {draftPick, draftByLabel} = new Function(block(read('godview.html'), 'draftpick') + '; return {draftPick, draftByLabel};')();
const hub = {a: {text: 'started on the phone', by: 'phone', rev: 4}};
assert.deepStrictEqual(draftPick('a', '', hub, {}), {text: 'started on the phone', by: 'phone'});
assert.deepStrictEqual(draftPick('a', 'typed here', hub, {}), {text: 'typed here', by: '', local: true});
assert.deepStrictEqual(draftPick('a', 'typed here', hub, {drafts: {a: 'on its way'}}), {text: 'on its way', by: '', pending: true});
assert.deepStrictEqual(draftPick('a', '', hub, {drafts: {a: ''}}), {text: '', by: '', pending: true});   // an emptied draft is still a draft update
assert.deepStrictEqual(draftPick('b', '', hub, {}), {text: '', by: ''});
assert.strictEqual(draftByLabel('phone'), 'the phone');
assert.strictEqual(draftByLabel('gv'), 'gv');
for (const f of ['godview.html', 'pocket.html', 'gv']) {
  const src = read(f);
  assert.ok(src.includes('/api/shared'), f + ' shares through the hub');
  assert.ok(/draft/.test(src), f + ' keeps drafts');
}
assert.ok(read('godview.html').includes("drafts:out,by:'web'"), 'the web page says its drafts are from the web');
assert.ok(read('pocket.html').includes("by:'phone'"), 'the phone says its drafts are from the phone');
console.log('drafts: all assertions passed');
