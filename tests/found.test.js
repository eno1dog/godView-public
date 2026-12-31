// Pull requests and words found in chats, as the web page draws them. Run: node tests/found.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', 'godview.html'), 'utf8');
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const {pullsHtml, foundHtml} = new Function('esc', 'ago', html.split('// <found>')[1].split('// </found>')[0] + '; return {pullsHtml,foundHtml};')(esc, s => s + 's');
const bad = '<img src=x onerror=alert(1)>';
const p = {title: bad, repo: 'me/app', number: 7, url: 'https://github.com/me/app/pull/7', checks: 'bad', failing: [bad], conflict: true, review: 'approved', added: 3, removed: 1, files: 1, branch: 'fix'};
let h = pullsHtml({pulls: [p, {...p, url: 'javascript:alert(1)', checks: 'wait', waiting: 2}], why: {box: 'not signed in'}, silent: ['nas']});
assert.ok(!h.includes('<img') && !h.includes('javascript:'), 'nothing from outside becomes part of the page');
for (const w of ['failing:', 'has conflicts', 'approved', '2 still running', 'box: not signed in', 'nas did not answer', '#7']) assert.ok(h.includes(w), w);
assert.ok(pullsHtml({pulls: []}).includes('no open pull requests') && pullsHtml(null).includes('did not answer'));
h = foundHtml({chats: [{title: bad, machine: 'box', tool: 'claude', session: 's', cwd: '/a/b', pane: 'box/w1:p1"x', hits: [{role: 'user', time: 90, text: bad}]}, {title: '', machine: 'm', tool: 'codex', session: 's2', cwd: '/a/app', hits: []}], silent: ['nas']}, 100);
assert.ok(!h.includes('<img') && h.includes('data-fpane="box/w1:p1&quot;x"') && h.includes('not running now') && h.includes('10s') && h.includes('<b>app</b>'));
console.log('found ok');
