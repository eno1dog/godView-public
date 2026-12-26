// Tests for the notification decisions in index.html. Run:  node tests/act.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
const src = html.split('// <act>')[1].split('// </act>')[0];
const {notifyKind, notable, ageText, permClickAllowed, PERM_MIN_AGE_MS} = new Function(src + '; return {notifyKind, notable, ageText, permClickAllowed, PERM_MIN_AGE_MS};')();

const ev = (from, to) => ({from, to, pane: 'w1:p1'});

// blocked always notifies, whatever the settings
assert.strictEqual(notifyKind(ev('working', 'blocked'), {}), 'blocked');
assert.strictEqual(notifyKind(ev('idle', 'blocked'), {done: false}), 'blocked');
// finishing a task notifies only when asked for
assert.strictEqual(notifyKind(ev('working', 'done'), {done: false}), null);
assert.strictEqual(notifyKind(ev('working', 'done'), {done: true}), 'finished');
assert.strictEqual(notifyKind(ev('working', 'done'), undefined), null);
// ordinary changes never notify
for (const [a, b] of [['idle', 'working'], ['done', 'idle'], ['blocked', 'working'], ['done', 'working']]) assert.strictEqual(notifyKind(ev(a, b), {done: true}), null, a + '->' + b);
// a request rejected while blocked ends the turn: that counts as finished
assert.strictEqual(notifyKind(ev('blocked', 'done'), {done: true}), 'finished');
// 'done' that did not follow work (idle -> done) is not "finished a task"
assert.strictEqual(notifyKind(ev('idle', 'done'), {done: true}), null);

// bell counts blocked and finished only
assert.ok(notable(ev('x', 'blocked')) && notable(ev('x', 'done')));
assert.ok(!notable(ev('x', 'working')) && !notable(ev('x', 'idle')));

// readable ages
assert.strictEqual(ageText(2), 'just now');
assert.strictEqual(ageText(30), '30s ago');
assert.strictEqual(ageText(150), '3m ago');
assert.strictEqual(ageText(5400), '1.5h ago');
assert.strictEqual(ageText(7200), '2h ago');
assert.strictEqual(ageText(3 * 86400), '3d ago');
// an approval click is ignored until the buttons have been visible for a moment
assert.strictEqual(permClickAllowed(undefined, 5000), false);
assert.strictEqual(permClickAllowed(null, 5000), false);
assert.strictEqual(permClickAllowed(5000, 5000), false);
assert.strictEqual(permClickAllowed(5000, 5000 + PERM_MIN_AGE_MS - 1), false);
assert.strictEqual(permClickAllowed(5000, 5000 + PERM_MIN_AGE_MS), true);
assert.ok(PERM_MIN_AGE_MS >= 500 && PERM_MIN_AGE_MS <= 1500, 'long enough to matter, short enough not to annoy');
console.log('activity: all assertions passed');
