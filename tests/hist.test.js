// Tests for rendering stored conversation history. Run:  node tests/hist.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const mdSrc = html.split('// <md>')[1].split('// </md>')[0];
const hSrc = html.split('// <hist>')[1].split('// </hist>')[0];
const {histHtml} = new Function('esc', mdSrc + hSrc + '; return {histHtml};')(esc);

const has = (o, s) => assert.ok(o.includes(s), 'missing: ' + s + '\n' + o);
const not = (o, s) => assert.ok(!o.includes(s), 'must not contain: ' + s + '\n' + o);
const U = (id, t, text) => ({id, role: 'user', time: t, items: [{t: 'text', text}]});
const A = (id, t, items, extra) => ({id, role: 'assistant', time: t, model: 'glm-5.3', completed: t + 4000, items, ...extra});

// order, roles and labels
let o = histHtml([U('1', 1000, 'hello'), A('2', 2000, [{t: 'text', text: 'hi **there**'}])], {fmt: ms => 't' + ms});
assert.ok(o.indexOf('class="msg user"') < o.indexOf('class="msg agent"'), 'user first, then agent');
has(o, 'You<span>t1000</span>'); has(o, '<strong>there</strong>'); has(o, 'glm-5.3 · 4s');

// tool calls are chips showing the label only; reasoning is dim text; patches list files
o = histHtml([A('2', 2000, [{t: 'reasoning', text: 'let me think'}, {t: 'tool', name: 'read', summary: '/a/b.txt'}, {t: 'patch', files: ['a.py', 'b.py'], n: 5}])]);
has(o, '<div class="think">let me think</div>'); has(o, '<div class="tool">→ read /a/b.txt</div>'); has(o, '✎ edited a.py, b.py +3 more');

// a tool call between two pieces of text keeps them as separate boxes, in order
o = histHtml([A('2', 2000, [{t: 'text', text: 'before'}, {t: 'tool', name: 'bash', summary: 'ls'}, {t: 'text', text: 'after'}])]);
assert.ok(o.indexOf('before') < o.indexOf('→ bash') && o.indexOf('→ bash') < o.indexOf('after'));
assert.strictEqual((o.match(/class="msg agent"/g) || []).length, 2);
// adjacent text pieces from one message share a box
o = histHtml([A('2', 2000, [{t: 'text', text: 'one'}, {t: 'text', text: 'two'}])]);
assert.strictEqual((o.match(/class="msg agent"/g) || []).length, 1);

// SAFETY: nothing stored can become HTML, and your own text is not Markdown-rendered
o = histHtml([U('1', 1, '<img src=x onerror=alert(1)> **keep**'), A('2', 2, [{t: 'text', text: '<script>alert(1)</script> [x](javascript:alert(1))'}, {t: 'reasoning', text: '<b>r</b>'}, {t: 'tool', name: '<i>n</i>', summary: '<u>s</u>'}, {t: 'patch', files: ['<f>'], n: 1}])]);
['<img', '<script', '<b>', '<i>', '<u>', '<f>', 'href="javascript'].forEach(s => not(o, s));
has(o, '**keep**'); not(o, '<strong>keep');

// paging button and pending bubble
o = histHtml([U('1', 1, 'x')], {more: true, total: 40, shown: 1});
has(o, 'id="hist-more"'); has(o, 'Load earlier messages (39 more)');
not(histHtml([U('1', 1, 'x')], {more: false}), 'hist-more');
o = histHtml([U('1', 1, 'x')], {pending: ['not stored yet']});
has(o, 'msg user pending'); has(o, 'sending…'); has(o, 'not stored yet');

// empty and odd input
assert.strictEqual(histHtml([]), '');
assert.doesNotThrow(() => histHtml([{id: 'x', role: 'user', time: 1, items: []}, A('y', 2, [])]));
const big = Array.from({length: 600}, (_, i) => A('m' + i, i, [{t: 'text', text: 'word '.repeat(80)}]));
const t0 = Date.now(); histHtml(big); assert.ok(Date.now() - t0 < 1500, 'renders hundreds of messages quickly');
console.log('history: all assertions passed');
