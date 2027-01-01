// The page is one big inline script: a single syntax error leaves it blank. Run:  node tests/syntax.test.js
const fs = require('fs'), path = require('path'), assert = require('assert');
for (const f of ['godview.html', 'index.html', 'pocket.html']) {
  const html = fs.readFileSync(path.join(__dirname, '..', f), 'utf8');
  const scripts = [...html.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/g)].map(m => m[1]);
  scripts.forEach((s, i) => { try { new Function(s); } catch (e) { assert.fail(`${f} script ${i}: ${e.message}`); } });
}
for (const f of ['godview-themes.js', 'sw.js']) {
  const t = fs.readFileSync(path.join(__dirname, '..', f), 'utf8');
  new Function(t);
}
console.log('page scripts parse ok');
// a question must never open behind the window that asks it, nor a message behind either
const z = id => +new RegExp('#' + id + '\\{position:fixed[^}]*?z-index:(\\d+)').exec(require('fs').readFileSync(require('path').join(__dirname, '..', 'godview.html'), 'utf8'))[1];
if (!(z('toast') > z('modal') && z('modal') > z('fnd') && z('fnd') > z('gd') && z('gd') > z('chat'))) { console.error('windows are stacked in the wrong order'); process.exit(1); }
