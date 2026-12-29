// Tests for the pure helpers inside the phone page (pocket.html). Run:  node tests/pocket.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', 'pocket.html'), 'utf8');
const block = tag => html.split(`// <${tag}>`)[1].split(`// </${tag}>`)[0];

// ---- the live terminal's key mapping (same rules as the desktop page) ----
const termKeyFor = new Function(block('termkeys') + '; return termKeyFor;')();
const k = (key, o = {}) => termKeyFor({key, ctrlKey: false, metaKey: false, altKey: false, ...o});
assert.deepStrictEqual(k('a'), {text: 'a'});
assert.deepStrictEqual(k('Enter'), {keys: ['enter']});
assert.deepStrictEqual(k('Backspace'), {keys: ['backspace']});
assert.deepStrictEqual(k('Tab'), {keys: ['tab']});
assert.deepStrictEqual(k('ArrowUp'), {keys: ['up']});
assert.deepStrictEqual(k('ArrowLeft'), {keys: ['left']});
assert.deepStrictEqual(k('Escape'), {keys: ['esc']});
assert.deepStrictEqual(k('c', {ctrlKey: true}), {keys: ['ctrl+c']});
assert.strictEqual(k('a', {metaKey: true}), null);
assert.strictEqual(k('é', {altKey: true}), null);

// ---- read and hidden, shared through the hub ----
const {sharedMerge, sharedBack, draftPick} = new Function(block('shared') + '; return {sharedMerge, sharedBack, draftPick};')();
assert.deepStrictEqual(sharedMerge({opened: {a: 5, b: 9}, cleared: 3}, {opened: {a: 7, b: 2, c: 1}, hidden: {a: '/x', b: '/y'}, cleared: 1, drafts: {a: {text: 'hi', by: 'gv', rev: 2}}}, {hidden: {a: null, d: '/z'}}),
  {opened: {a: 7, b: 9, c: 1}, hidden: {b: '/y', d: '/z'}, drafts: {a: {text: 'hi', by: 'gv', rev: 2}}, cleared: 3});
assert.deepStrictEqual(sharedBack({hidden: {a: null}, drafts: {a: 'new'}}, {cleared: 4, opened: {b: 1}, hidden: {a: '/x', c: '/y'}, drafts: {b: 'old', a: 'mine'}}), {cleared: 4, opened: {b: 1}, hidden: {a: null, c: '/y'}, drafts: {b: 'old', a: 'new'}});
assert.deepStrictEqual(draftPick('a', '', {a: {text: 'from gv', by: 'gv', rev: 1}}, {}), {text: 'from gv', by: 'gv'});
assert.deepStrictEqual(draftPick('a', 'typed here', {a: {text: 'from gv', by: 'gv', rev: 1}}, {}), {text: 'typed here', by: '', local: true});
assert.deepStrictEqual(draftPick('a', 'typed here', {a: {text: 'from gv', by: 'gv', rev: 1}}, {drafts: {a: 'sending'}}), {text: 'sending', by: '', pending: true});
assert.deepStrictEqual(draftPick('b', '', {}, {}), {text: '', by: ''});

// ---- decide-once triage: what "allow all once" may include ----
const {allowOnceOk, bulkOnceItems} = new Function(block('triage') + '; return {allowOnceOk, bulkOnceItems};')();
const prom = (extra = {}) => ({summary: ['Bash command', 'ls'], options: ['Allow once', 'Allow always', 'Reject'], selected: 0, sig: 's1', ...extra});
assert.strictEqual(allowOnceOk(prom()), true);
assert.strictEqual(allowOnceOk(prom({options: ['Allow once', 'Reject']})), true);
assert.strictEqual(allowOnceOk(prom({kind: 'question'})), false);
assert.strictEqual(allowOnceOk(prom({selected: null})), false);
assert.strictEqual(allowOnceOk(prom({options: ['Allow always', 'Reject']})), false);
assert.strictEqual(allowOnceOk(prom({summary: ['Codex asks whether to trust this folder']})), false);
assert.strictEqual(allowOnceOk(prom({labels: ['Trust this folder', 'No']})), false);
assert.strictEqual(allowOnceOk(null), false);
assert.deepStrictEqual(bulkOnceItems([{id: 'w1:p1', sig: 'a'}, {id: 'box/w2:p2', sig: 'b'}]), {items: [{pane: 'w1:p1', sig: 'a'}, {pane: 'box/w2:p2', sig: 'b'}]});

// ---- markdown: everything escaped first, links only http(s), code never interpreted ----
const {mdHtml} = new Function(block('md') + '; return {mdHtml};')();
const has = (out, s) => assert.ok(out.includes(s), s + '\n--- got ---\n' + out);
const not = (out, s) => assert.ok(!out.includes(s), 'must not contain ' + s + '\n--- got ---\n' + out);
let o = mdHtml('<script>alert(1)</script> and <img src=x onerror=alert(1)>');
not(o, '<script'); not(o, '<img'); has(o, '&lt;script&gt;');
o = mdHtml('[click](javascript:alert(1)) and [ok](https://example.com/a?b=1&c=2)');
not(o, 'href="javascript'); has(o, '<a href="https://example.com/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer">ok</a>');
o = mdHtml('```\n<script>alert(1)</script>\n```'); not(o, '<script'); has(o, 'Copy');
o = mdHtml('Use **bold**, *italic* and `code`.\n\n- one\n- two');
has(o, '<strong>bold</strong>'); has(o, '<em>italic</em>'); has(o, '<code>code</code>'); has(o, '<ul>');
assert.strictEqual(mdHtml(''), ''); assert.strictEqual(mdHtml(null), '');

// ---- terminal text: only colour/style survives; every escape outside SGR is dropped and HTML is escaped ----
const {ansiHtml, termFit} = new Function(block('ansi') + '; return {ansiHtml, termFit};')();
let a = ansiHtml('\x1b[31mred\x1b[0m \x1b[1;32mbold\x1b[0m');
has(a.html, 'color:#cd3131'); has(a.html, 'font-weight:700'); has(a.html, '>red<');
a = ansiHtml('\x1b]0;window title\x07ok \x1b[2J<script>');
not(a.html, '<script'); has(a.html, '&lt;script&gt;'); not(a.html, 'window title'); not(a.html, '\x1b');
a = ansiHtml('\x1b[38;5;196mx\x1b[0m \x1b[38;2;1;2;3my\x1b[0m');
has(a.html, 'color:rgb(255,0,0)'); has(a.html, 'color:rgb(1,2,3)');
assert.strictEqual(ansiHtml('').html, '');
assert.strictEqual(termFit(80, 360, 9, 14), 9);                 // clamped to min
assert.strictEqual(termFit(20, 360, 7, 13), 13);                // clamped to max
assert.ok(termFit(80, 720, 7, 13) <= 13);

// ---- names: a title that says nothing gives way to the project ----
const {titleOf, readyNow} = new Function(block('names') + '; return {titleOf, readyNow};')();
for (const n of ['office-laptop/w18:p1', 'w1A:p1', 'Claude Code', '✳ Claude Code', 'OpenCode', 'codex', '', null]) assert.strictEqual(titleOf(n, '/Users/x/app'), '', String(n));
assert.strictEqual(titleOf('OC | Check the proposals', '/a/b'), 'Check the proposals');
assert.strictEqual(titleOf('Review project progress | stockTrade', '/a/stockTrade/'), 'Review project progress');
assert.strictEqual(titleOf('Fix Codex login', '/a/b'), 'Fix Codex login');

// ---- ready: finished recently and not seen since ----
assert.ok(readyNow(60, 0, 10000, 43200)); assert.ok(!readyNow(60, 9990, 10000, 43200));
assert.ok(!readyNow(50000, 0, 100000, 43200)); assert.ok(!readyNow(null, 0, 10000, 43200));

// ---- the brief for the agent taking over ----
const briefFor = new Function(block('brief') + '; return briefFor;')();
const msg = (role, text) => ({role, items: [{t: 'text', text}, {t: 'tool', name: 'Bash'}]});
let b = briefFor('Claude', '/p/app', [msg('user', 'first ask'), msg('assistant', 'old'), msg('user', 'second ask'), msg('assistant', 'tests pass')]);
assert.ok(b.read); has(b.text, 'worked in /p/app'); has(b.text, 'first ask'); has(b.text, '- second ask'); has(b.text, 'tests pass'); not(b.text, 'old'); has(b.text, 'Do not push');
b = briefFor('Codex', '/p/app', null); assert.strictEqual(b.read, false); has(b.text, 'Codex');
assert.ok(briefFor('Claude', '/p', Array(9).fill(msg('user', 'x'.repeat(5000))), 1000).text.length <= 1000);

console.log('pocket helpers: all assertions passed');

// ---- voice dictation joins the typed text ----
const {mergeDictation} = new Function(block('voice') + '; return {mergeDictation};')();
assert.strictEqual(mergeDictation('', 'fix the login', ''), 'Fix the login');
assert.strictEqual(mergeDictation('please ', ' fix it', ' now'), 'please fix it now');
assert.strictEqual(mergeDictation('typed', '', ''), 'typed');
assert.strictEqual(mergeDictation('', '', 'still talking'), 'Still talking');
console.log('voice ok');

// ---- hide on this phone ----
const {isHidden, pruneHidden} = new Function(block('hide') + '; return {isHidden, pruneHidden};')();
assert.strictEqual(isHidden({id: 'w1:p1', cwd: '/a'}, {'w1:p1': '/a'}), true);
assert.strictEqual(isHidden({id: 'w1:p1', cwd: '/b'}, {'w1:p1': '/a'}), false);   // the pane id went to another session
assert.strictEqual(isHidden({id: 'w1:p1', cwd: '/b'}, {'w1:p1': ''}), true);
assert.strictEqual(isHidden({id: 'w2:p1'}, {'w1:p1': '/a'}), false);
assert.strictEqual(isHidden({id: 'toString'}, {}), false);
assert.deepStrictEqual(pruneHidden({a: '/x', gone: '/y'}, [{id: 'a'}]), {a: '/x'});
assert.deepStrictEqual(pruneHidden({a: '/x'}, []), {a: '/x'});
console.log('hide ok');
