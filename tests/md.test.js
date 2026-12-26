// Tests for the Markdown renderer used for agent replies. Run:  node tests/md.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
const src = html.split('// <md>')[1].split('// </md>')[0];
const {mdHtml} = new Function(src + '; return {mdHtml};')();

const has = (out, s, msg) => assert.ok(out.includes(s), (msg || s) + '\n--- got ---\n' + out);
const not = (out, s, msg) => assert.ok(!out.includes(s), (msg || 'must not contain ' + s) + '\n--- got ---\n' + out);

// ---- safety first: nothing the agent writes can become live HTML ----
let o = mdHtml('<script>alert(1)</script> and <img src=x onerror=alert(1)> and <b>bold?</b>');
not(o, '<script'); not(o, '<img'); not(o, '<b>'); has(o, '&lt;script&gt;');
o = mdHtml('[click](javascript:alert(1)) and [x](data:text/html,hi) and [ok](https://example.com/a?b=1&c=2)');
not(o, 'href="javascript'); not(o, 'href="data'); has(o, '<a href="https://example.com/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer">ok</a>');
o = mdHtml('[x](https://a.com/" onmouseover="alert(1))');
not(o, 'onmouseover="'); // the quote cannot break out of the attribute
o = mdHtml('```\n<script>alert(1)</script>\n```');
not(o, '<script'); has(o, '&lt;script&gt;');
o = mdHtml('`<img src=x onerror=1>`'); not(o, '<img');
o = mdHtml('| a | b |\n|---|---|\n| <i>x</i> | y |'); not(o, '<i>'); has(o, '&lt;i&gt;');

// ---- inline ----
o = mdHtml('Use **bold**, *italic* and `code` here.');
has(o, '<strong>bold</strong>'); has(o, '<em>italic</em>'); has(o, '<code>code</code>');
o = mdHtml('inline `**not bold**` stays literal');
has(o, '<code>**not bold**</code>'); not(o, '<strong>');
o = mdHtml('snake_case_name and 2*3*4 and a * b'); not(o, '<em>'); has(o, 'snake_case_name');

// ---- blocks ----
o = mdHtml('# Title\n\n## Sub\n\ntext');
has(o, 'mdh'); has(o, 'Title'); has(o, 'Sub'); has(o, '<p>text</p>');
o = mdHtml('- one\n- two\n* three');
has(o, '<ul>'); assert.strictEqual((o.match(/<li>/g) || []).length, 3);
o = mdHtml('1. first\n2) second\n\nafter');
has(o, '<ol>'); assert.strictEqual((o.match(/<li>/g) || []).length, 2); has(o, '<p>after</p>');
o = mdHtml('> quoted *text*'); has(o, '<blockquote>'); has(o, '<em>text</em>');
o = mdHtml('above\n\n---\n\nbelow'); has(o, '<hr>');
o = mdHtml('| name | n |\n|:---|---:|\n| a | 1 |\n| b | 2 |');
has(o, '<table>'); has(o, '<th>name</th>'); has(o, '<td>2</td>'); assert.strictEqual((o.match(/<tr>/g) || []).length, 3);

// ---- code fences ----
o = mdHtml('before\n```js\nconst a = **1**;\n  indented\n```\nafter');
has(o, '<pre class="mdcode">'); has(o, 'Copy'); has(o, 'const a = **1**;\n  indented'); not(o, '<strong>'); has(o, '<p>before</p>'); has(o, '<p>after</p>');
o = mdHtml('```\nunclosed block\nstill code'); has(o, 'still code'); has(o, '<pre class="mdcode">');
// the language label is shown but cannot inject
o = mdHtml('```<b>x</b>\ncode\n```'); not(o, '<b>x</b>');

// ---- plain text is left readable ----
o = mdHtml('just a sentence.\nwith a second line.');
has(o, 'just a sentence.\nwith a second line.');
assert.strictEqual(mdHtml(''), ''); assert.strictEqual(mdHtml(null), '');
// huge input does not hang or explode
const big = ('word '.repeat(50) + '\n').repeat(2000); const t0 = Date.now(); mdHtml(big); assert.ok(Date.now() - t0 < 1500, 'fast enough');
console.log('markdown: all assertions passed');
