// Tests for how the Chat inbox groups and orders agents. Run:  node tests/inbox.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
const src = html.split('// <inbox>')[1].split('// </inbox>')[0];
const {inboxSections, inboxOrder} = new Function(src + '; return {inboxSections, inboxOrder};')();

const P = (id, status) => ({pane_id: id, agent_status: status});
const ids = s => s.rows.map(p => p.pane_id);

// grouping and the order of the sections themselves
let s = inboxSections([P('a', 'idle'), P('b', 'blocked'), P('c', 'working'), P('d', 'done'), P('e', 'unknown'), P('f', undefined)], {});
assert.deepStrictEqual(s.map(x => x.key), ['needs', 'working', 'ready', 'other']);
assert.deepStrictEqual(s.map(x => x.label), ['Needs you', 'Working', 'Ready', 'Shells & other']);
assert.deepStrictEqual(ids(s[0]), ['b']);
assert.deepStrictEqual(ids(s[3]).sort(), ['e', 'f']);                     // missing status counts as other, not lost

// empty sections are left out; empty input is fine
assert.deepStrictEqual(inboxSections([], {}), []);
assert.deepStrictEqual(inboxSections([P('a', 'idle')], {}).map(x => x.key), ['ready']);

// Needs you: the one that has waited longest comes first (earliest "since")
s = inboxSections([P('late', 'blocked'), P('early', 'blocked'), P('mid', 'blocked')], {early: 100, mid: 200, late: 300});
assert.deepStrictEqual(ids(s[0]), ['early', 'mid', 'late']);

// Working: longest-running first. Ready: most recently finished first.
s = inboxSections([P('w2', 'working'), P('w1', 'working'), P('r1', 'idle'), P('r2', 'done')], {w1: 10, w2: 20, r1: 50, r2: 90});
assert.deepStrictEqual(ids(s.find(x => x.key === 'working')), ['w1', 'w2']);
assert.deepStrictEqual(ids(s.find(x => x.key === 'ready')), ['r2', 'r1']);

// ties are stable and use natural pane order (p2 before p10), whatever order they arrive in
s = inboxSections([P('w1:p10', 'blocked'), P('w1:p2', 'blocked'), P('w1:p1', 'blocked')], {});
assert.deepStrictEqual(ids(s[0]), ['w1:p1', 'w1:p2', 'w1:p10']);
const a = inboxSections([P('x', 'idle'), P('y', 'idle')], {}), b = inboxSections([P('y', 'idle'), P('x', 'idle')], {});
assert.deepStrictEqual(ids(a[0]), ids(b[0]));

// inboxOrder: the flat list used for first selection and for j/k, blocked agents first
const flat = inboxOrder(inboxSections([P('i', 'idle'), P('b', 'blocked'), P('w', 'working')], {}));
assert.deepStrictEqual(flat, ['b', 'w', 'i']);
assert.deepStrictEqual(inboxOrder([]), []);

// does not mutate its input
const input = [P('b', 'idle'), P('a', 'blocked')]; const copy = JSON.stringify(input);
inboxSections(input, {}); assert.strictEqual(JSON.stringify(input), copy);

console.log('inbox: all assertions passed');
