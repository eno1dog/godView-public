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

// what the pages do with the hub's drafts: newer ones win, sent words never come back, and a hub that restarted counts again
const take = (f, name, setup) => new Function('store', setup + '\n' + read(f).split('function ' + name)[1].split('\n}\n')[0].replace(/^/, 'function ' + name) + '\n}\nreturn {' + name + ',out:()=>typeof DRAFT!=="undefined"?DRAFT.out:OUT.drafts||{}};');
const web = store => take('godview.html', 'applyHubDrafts', "const S={},DRAFT={out:{},prev:{},rev:0,timer:0};const draftStore={get:i=>store[i]||'',set:(i,v)=>{store[i]=v}},draftSave=()=>{},draftSyncInput=()=>{},flushDrafts=()=>{};")(store);
const pocket = store => take('pocket.html', 'adoptDrafts', "let OUT={};const P={drafts:{},draftRev:0,chat:{}},LS={set(){}},draftGet=(k,i)=>store[i]||'',draftSet=(k,i,v)=>{store[i]=v},sharedBack=(a,b)=>({...b,...a});")(store);
for (const [make, name] of [[web, 'applyHubDrafts'], [pocket, 'adoptDrafts']]) {
  const store = {a: 'hello'};                                  // kept by the browser from before the page was opened
  const page = make(store), hub = (rev, text) => page[name]({rev, drafts: {a: {text, by: 'app', rev}}});
  hub(7, '');
  assert.strictEqual(store.a, '', name + ': sent elsewhere, so gone here');
  assert.deepStrictEqual(page.out(), {}, name + ': and not offered to the others again');
  hub(8, 'next'); store.a = 'next thing'; hub(8, 'next');
  assert.strictEqual(store.a, 'next thing', name + ': nothing new leaves what is here');
  hub(1, 'after a restart');
  assert.strictEqual(store.a, 'after a restart', name + ': a restarted hub is listened to');
}
console.log('drafts: all assertions passed');
