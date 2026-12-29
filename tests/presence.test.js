// Tests for the machine presence strip (same rule on the desktop page and the phone page). Run:  node tests/presence.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const read = f => fs.readFileSync(path.join(__dirname, '..', f), 'utf8');
const block = (html, tag) => html.split(`// <${tag}>`)[1].split(`// </${tag}>`)[0];
const ago = s => s < 60 ? s + 's' : Math.round(s / 60) + 'm';

// the same thresholds as gv (gvtools.presence_level) and the app (Presence in Models.swift)
for (const f of ['godview.html', 'pocket.html']) {
  const html = read(f);
  const {presenceInfo, presenceText, presenceList} = new Function(block(html, 'presence') + '; return {presenceInfo, presenceText, presenceList};')();
  // the hub's own computer is always online, even if a stale age was passed in
  assert.deepStrictEqual(presenceInfo({machine: 'laptop', local: true, age: 999, control: false}, 'laptop'),
    {name: 'laptop', local: true, age: 999, level: 'online', control: true}, f);
  // 30s online, 90s lagging, after that stale; control false is view only
  assert.deepStrictEqual(presenceInfo({machine: 'studio', age: 30, control: true}, 'laptop'),
    {name: 'studio', local: false, age: 30, level: 'online', control: true}, f);
  assert.deepStrictEqual(presenceInfo({machine: 'studio', age: 31, control: false}, 'laptop'),
    {name: 'studio', local: false, age: 31, level: 'lagging', control: false}, f);
  assert.deepStrictEqual(presenceInfo({machine: 'studio', age: 90}, 'laptop'),
    {name: 'studio', local: false, age: 90, level: 'lagging', control: true}, f);
  assert.deepStrictEqual(presenceInfo({machine: 'studio', age: 91}, 'laptop'),
    {name: 'studio', local: false, age: 91, level: 'stale', control: true}, f);
  assert.strictEqual(presenceInfo(null, 'laptop').level, 'stale', f);

  const mc = {local_name: 'laptop', machines: [
    {machine: 'laptop', age: 999}, {machine: 'studio', age: 12, control: false},
    {machine: 'slow', age: 45}, {machine: 'gone', age: 200, control: true}]};
  const list = presenceList(mc, 'laptop');
  assert.deepStrictEqual(list.map(p => p.name + ':' + p.level + ':' + (p.control ? 'ctl' : 'view')),
    ['laptop:online:ctl', 'studio:online:view', 'slow:lagging:ctl', 'gone:stale:ctl'], f);
  assert.deepStrictEqual(presenceList(null, 'laptop'), [], f);
  assert.strictEqual(presenceText(list[0], ago), 'this computer (hub)', f);
  assert.strictEqual(presenceText(list[1], ago), 'online · view only', f);
  assert.strictEqual(presenceText(list[2], ago), 'lagging · last report 45s ago', f);
  assert.strictEqual(presenceText(list[3], ago), 'stale · last report 3m ago', f);
  assert.strictEqual(presenceText({...list[2], age: 75, control: false}, ago), 'lagging · last report 1m ago · view only', f);

  // the strip is on screen on both pages, and renders the same classes
  assert.ok(html.includes('id="presence"'), f + ' has the presence strip');
  assert.ok(html.includes('function renderPresence()'), f + ' renders it');
  assert.ok(html.includes('renderPresence();'), f + ' calls it on each poll');
  assert.ok(html.includes('p-lagging') && html.includes('p-stale') && html.includes('view only'), f + ' shows the same states');
}
console.log('presence: all assertions passed');
