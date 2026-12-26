// Tests for the globe's 3D rotation math in godview.html. Run:  node tests/spin.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', 'godview.html'), 'utf8');
const src = html.split('// <spin>')[1].split('// </spin>')[0];
const {viewFwd, viewInv, clampPitch, wrapAngle} = new Function(src + '; return {viewFwd, viewInv, clampPitch, wrapAngle};')();

const rot = (yaw, pitch) => [Math.cos(yaw), Math.sin(yaw), Math.cos(pitch), Math.sin(pitch)];
const near = (a, b, eps = 1e-9) => assert.ok(Math.abs(a - b) < eps, `${a} vs ${b}`);

// no spin leaves everything where it was
let o = viewFwd(0.3, -0.4, 0.8, ...rot(0, 0), []);
near(o[0], 0.3); near(o[1], -0.4); near(o[2], 0.8);

// what the globe shows is undone exactly by the inverse (the sphere's pattern follows the rings), for many orientations
for (let i = 0; i < 200; i++) {
  const v = [Math.random() * 2 - 1, Math.random() * 2 - 1, Math.random() * 2 - 1];
  const yaw = (Math.random() - 0.5) * 2 * Math.PI, pitch = (Math.random() - 0.5) * 2.6, r = rot(yaw, pitch);
  const back = viewInv(...viewFwd(...v, ...r, []), ...r, []);
  for (let k = 0; k < 3; k++) near(back[k], v[k]);
  const f = viewFwd(...v, ...r, []);
  near(Math.hypot(...f), Math.hypot(...v));                    // a spin never changes distances: nothing shrinks or grows
}

// dragging right brings the front of the globe to the right; dragging down brings it down (y grows downward on screen)
let f = viewFwd(0, 0, 1, ...rot(0.3, 0), []);
assert.ok(f[0] > 0.29 && f[2] > 0.9);
f = viewFwd(0, 0, 1, ...rot(0, -0.3), []);
assert.ok(f[1] > 0.29 && f[2] > 0.9);

// half a turn puts the back in front: a ring's far side comes toward you
f = viewFwd(0, 0, -1, ...rot(Math.PI, 0), []);
near(f[2], 1); near(f[0], 0, 1e-9);

// limits: you cannot flip over the poles, and the turn count never grows without bound
assert.strictEqual(clampPitch(5), 1.35); assert.strictEqual(clampPitch(-5), -1.35); assert.strictEqual(clampPitch(0.5), 0.5);
near(Math.abs(wrapAngle(3 * Math.PI)), Math.PI, 1e-9); near(Math.abs(wrapAngle(-3 * Math.PI)), Math.PI, 1e-9); near(wrapAngle(0.4), 0.4);          // plus and minus pi are the same direction
for (let i = 0; i < 50; i++) { const w = wrapAngle((Math.random() - 0.5) * 100); assert.ok(w >= -Math.PI - 1e-9 && w <= Math.PI + 1e-9); }

console.log('spin.test.js ok');
