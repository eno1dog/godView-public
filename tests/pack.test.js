// Tests for the workspace-box packing used by the graph. Run:  node tests/pack.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
const src = html.split('// <pack>')[1].split('// </pack>')[0];
const packBoxes = new Function(src + '; return packBoxes;')();

const overlap = (a, b) => a.x < b.x + b.W && b.x < a.x + a.W && a.y < b.y + b.H && b.y < a.y + a.H;
const place = (items, r) => items.map((b, i) => ({...r.pos[i], W: b.W, H: b.H}));
function check(items, width, gap = 10) {
  const r = packBoxes(items, width, gap), p = place(items, r);
  for (let i = 0; i < p.length; i++) for (let j = i + 1; j < p.length; j++) assert.ok(!overlap(p[i], p[j]), `boxes ${i} and ${j} overlap`);
  p.forEach((b, i) => { assert.ok(b.x >= 0 && b.y >= 0, 'inside the origin'); if (items[i].W <= width) assert.ok(b.x + b.W <= width, `box ${i} wider than the row`); });
  assert.ok(r.W >= Math.max(...p.map(b => b.x + b.W)) && r.H >= Math.max(...p.map(b => b.y + b.H)), 'reported size covers every box');
  return {r, p};
}

// nothing, one box, a box wider than the space
assert.deepStrictEqual(packBoxes([], 500, 10), {pos: [], W: 0, H: 0});
check([{W: 100, H: 80}], 500);
check([{W: 900, H: 80}, {W: 100, H: 80}], 500);

// rows wrap at the available width
let {p} = check([{W: 200, H: 50}, {W: 200, H: 50}, {W: 200, H: 50}], 450);
assert.strictEqual(p[2].y > 0, true, 'third box wraps to a new row');

// keeps the given order when the alternative is not clearly better
const same = [{W: 100, H: 100}, {W: 100, H: 100}, {W: 100, H: 100}];
let r = packBoxes(same, 220, 10);
assert.deepStrictEqual(r.pos.map(q => [q.x, q.y]), [[0, 0], [110, 0], [0, 110]]);

// ...but reorders when that makes the whole thing clearly shorter
const mixed = [{W: 100, H: 40}, {W: 100, H: 300}, {W: 100, H: 40}, {W: 100, H: 300}];
r = packBoxes(mixed, 210, 10);
const asGiven = 40 + 10 + 300 + 10 + 40 + 10 + 300;
assert.ok(r.H < asGiven * 0.9, `reordered layout is shorter (${r.H} vs ${asGiven})`);
check(mixed, 210);

// many random boxes: never overlaps, never exceeds the width
let seed = 7; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
for (let k = 0; k < 200; k++) {
  const items = Array.from({length: 1 + Math.floor(rnd() * 14)}, () => ({W: 80 + Math.floor(rnd() * 300), H: 40 + Math.floor(rnd() * 400)}));
  check(items, 300 + Math.floor(rnd() * 1200), Math.floor(rnd() * 30));
}
console.log('pack: all assertions passed');
