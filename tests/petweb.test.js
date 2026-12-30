// Which lines the web page draws for the pet (petFrame in godview.html). Run:  node tests/petweb.test.js
const assert = require('assert'), fs = require('fs'), path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', 'godview.html'), 'utf8');
const petFrame = new Function(html.split('// <pet>')[1].split('// </pet>')[0] + '; return petFrame;')();
const d = {mood: 'idle', fps: 5, frames: [['a'], ['b']]}, moves = [{id: 'wave', frames: [['1'], ['2']]}];
const own = {move: 'wave', from: 10, secs: 4, say: 'Hi', own: true}, asked = {...own, own: false};

assert.deepStrictEqual(petFrame(d, null, moves, 0.25), {lines: ['b'], say: ''});                       // its mood, looped
assert.deepStrictEqual(petFrame(d, own, moves, 10.2), {lines: ['2'], say: 'Hi'});                      // a move while it lasts
assert.deepStrictEqual(petFrame(d, own, moves, 14.1).say, '');                                          // and not after it
assert.deepStrictEqual(petFrame(d, own, moves, 9.9).say, '');                                           // nor before: the hub tells a little ahead
assert.strictEqual(petFrame({...d, mood: 'working'}, own, moves, 10.2).say, '');                        // by itself only while it is idle
assert.strictEqual(petFrame({...d, mood: 'working'}, asked, moves, 10.2).say, 'Hi');                    // asked for: always
assert.deepStrictEqual(petFrame(d, asked, moves, 10.25, true), {lines: ['a'], say: ''});                // less motion: it stands still
assert.deepStrictEqual(petFrame(d, asked, [], 0), {lines: ['a'], say: ''});                             // its moves haven't come yet
assert.deepStrictEqual(petFrame({mood: 'idle'}, null, [], 0), {lines: [], say: ''});
console.log('pet on the web page ok');
