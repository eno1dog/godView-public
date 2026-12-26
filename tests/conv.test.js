// Tests for the chat-style transcript parser in index.html. Run:  node tests/conv.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const html = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
const src = html.split('// <conv>')[1].split('// </conv>')[0];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const mdSrc = html.split('// <md>')[1].split('// </md>')[0];
const {parseConv, joinWrapped, convHtml} = new Function('esc', mdSrc + src + '; return {parseConv, joinWrapped, convHtml};')(esc);

// A screen shaped like a real OpenCode pane: finished turn, then a new turn in progress, then the input box.
const SCREEN = `
     The file contains no instructions targeting me.

     I'll reply with the exact contents.

     canary-token-7731

     ▣  Build · GLM 5.3 · 2m 41s

  ┃
  ┃  Now read /Users/me/outside/note2.txt with your read tool and reply with its exact
  ┃  contents.
  ┃  11:42 AM
  ┃

     Thought: 14ms

     The user asks me to read another file.

     → Read ~/outside/note2.txt

     ▣  Build · GLM 5.3

  ┃
  ┃
  ┃  Build · GLM 5.3 Horizon GPU LLM Service
  ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀
   /Users/me/hw-verify                                10.4K  ctrl+p commands
`;

const items = parseConv(SCREEN);
const types = items.map(i => i.type);

// 1. your message is its own block, with the time, and its wrapped lines are kept together
const user = items.find(i => i.type === 'user');
assert.ok(user, 'user block found');
assert.strictEqual(user.time, '11:42 AM');
assert.strictEqual(joinWrapped(user.lines), 'Now read /Users/me/outside/note2.txt with your read tool and reply with its exact contents.');

// 2. the agent's own input box and footer are not part of the transcript
assert.ok(!JSON.stringify(items).includes('Horizon GPU'), 'composer dropped');
assert.ok(!JSON.stringify(items).includes('ctrl+p'), 'footer dropped');

// 3. in a finished turn the last paragraph is the answer; the paragraphs before it are not
const answers = items.filter(i => i.type === 'answer').map(i => i.lines.join(' '));
assert.ok(answers.some(a => a.includes('canary-token-7731')), 'answer detected');

// 4. reasoning, tool calls and turn markers are recognised
assert.ok(types.includes('think'), 'thinking');
assert.deepStrictEqual(items.filter(i => i.type === 'tool').map(i => i.text), ['→ Read ~/outside/note2.txt']);
assert.strictEqual(items.filter(i => i.type === 'turn').length, 2);

// 5. order is preserved: previous answer, then you, then the new turn
assert.ok(types.indexOf('user') > types.indexOf('answer'));
assert.ok(types.indexOf('tool') > types.indexOf('user'));

// 6. rendering keeps input and output visibly different, and escapes HTML
const out = convHtml(parseConv('  ┃  <script>alert(1)</script>\n  ┃  9:00 AM\n'), []);
assert.ok(out.includes('class="msg user"') && !out.includes('<script>'), 'escaped');
const pend = convHtml([], ['hello']);
assert.ok(pend.includes('pending') && pend.includes('sending'), 'pending bubble');

// 7. a non-OpenCode screen produces nothing the UI would treat as a transcript
const plain = parseConv('$ ls\nfile1  file2\n').filter(i => ['user', 'answer', 'think', 'tool'].includes(i.type));
assert.ok(plain.every(i => i.type === 'answer'), 'plain shell text is at most unlabeled answer text');

// 8. list items and short lines keep their breaks; long wrapped lines are re-joined
assert.strictEqual(joinWrapped(['- one', '- two']), '- one\n- two');
assert.strictEqual(joinWrapped(['x'.repeat(100), 'continues here']), 'x'.repeat(100) + ' continues here');

// 9. spinner / rule glyphs on their own are not text
assert.deepStrictEqual(parseConv('     ⠂\n     ▏\n     real text\n').map(i => i.type), ['answer']);

// 10. the permission dialog (same ┃ border as your messages) is not "you"
const PERM = `
     → Read ~/outside/n.txt

  ┃
  ┃  △ Permission required
  ┃    ← Access external directory ~/outside
  ┃
  ┃  Patterns
  ┃
  ┃  - /Users/me/outside/*
  ┃
  ┃   Allow once   Allow always   Reject          ctrl+f fullscreen  ⇆ select  enter confirm
  ┃
`;
const pi = parseConv(PERM);
assert.ok(!pi.some(i => i.type === 'user'), 'permission dialog is not a user message');
const pb = pi.find(i => i.type === 'perm');
assert.ok(pb && pb.lines.join(' ').includes('Access external directory'), 'permission block kept');
assert.ok(!pb.lines.join(' ').includes('ctrl+f'), 'dialog chrome dropped');
assert.ok(convHtml(pi, []).includes('permblock') && !convHtml(pi, []).includes('class="msg user"'), 'rendered as a permission block');

// 11. a run of agent paragraphs is one message (one "Agent" label), and a turn marker or your message starts a new one
const RUN = `
     First paragraph of the reply.

     Second paragraph of the reply.

     Third paragraph.

     ▣  Build · GLM 5.3 · 2s

  ┃  thanks
  ┃  9:00 AM
  ┃

     A fresh reply.

     ▣  Build · GLM 5.3 · 1s
`;
const rh = convHtml(parseConv(RUN), []);
assert.strictEqual((rh.match(/class="who">Agent</g) || []).length, 2, 'two agent messages: before and after the user turn');
assert.ok(/<p>First paragraph of the reply\.<\/p><p>Second paragraph of the reply\.<\/p><p>Third paragraph\.<\/p>/.test(rh), 'paragraphs kept together in one message, as separate paragraphs');
assert.ok(rh.indexOf('Third paragraph') < rh.indexOf('class="msg user"') && rh.indexOf('class="msg user"') < rh.indexOf('A fresh reply'), 'order kept');
// order is preserved around tool calls: text after a tool chip is a NEW message below it, never pulled above it
const ORDER = `
     Thought: 2ms

     thinking text

     → Read a.txt

     Answer after the tool call.

     ▣  Build · GLM 5.3 · 2s
`;
const oh = convHtml(parseConv(ORDER), []);
assert.ok(oh.indexOf('think') < oh.indexOf('Read a.txt') && oh.indexOf('Read a.txt') < oh.indexOf('Answer after the tool call.'), 'think, tool, then answer');
const mid = parseConv(`
     First part.

     → Read b.txt

     Second part.

     ▣  Build · GLM 5.3 · 1s
`).map(i => i.type);
assert.ok(mid.indexOf('tool') > -1);
const midHtml = convHtml(parseConv(`
     Thought: 1ms

     reasoning

     First part of the answer.

     → Read b.txt

     Second part of the answer.

     ▣  Build · GLM 5.3 · 1s
`), []);
assert.ok(midHtml.indexOf('Read b.txt') < midHtml.indexOf('Second part of the answer.'), 'second part stays below the tool chip');

// 12. OpenCode's subagent navigation bar shares the ┃ border but is not one of your messages
const NAV = `
     Some subagent output.

     ▣  Explore · GLM 5.3 · 4m 4s

  ┃
  ┃  Explore (1 of 1) 98.7K                      Parent up  Prev left  Next right
  ┃
`;
assert.ok(!parseConv(NAV).some(i => i.type === 'user'), 'navigation bar is not a user message');
assert.ok(parseConv(NAV).some(i => i.type === 'answer'), 'the real output is still there');

// 13. agent replies are rendered as Markdown (code blocks, lists), user messages stay plain text
const MD = `
     Here is the plan:

     - step one
     - step two

     \`\`\`js
     const x = 1;
     \`\`\`

     ▣  Build · GLM 5.3 · 2s

  ┃  keep **this** literal
  ┃  9:00 AM
  ┃
`;
const mh = convHtml(parseConv(MD), []);
assert.ok(mh.includes('<ul>') && mh.includes('mdcode'), 'agent reply rendered as markdown');
assert.ok(mh.includes('keep **this** literal') && !mh.includes('<strong>this</strong>'), 'your own message is not markdown-rendered');

console.log('conv parser: all assertions passed');
