// The name a person gave a session, as the desktop page works it out. tests/test_names.py checks that the hub says the same. Run: node tests/names.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', 'godview.html'), 'utf8');
const givenName = new Function(html.split('// <given>')[1].split('// </given>')[0] + '; return givenName;')();
for (const [label, cwd, machine, wid, named, want] of JSON.parse(fs.readFileSync(path.join(__dirname, 'fixtures', 'names.json'), 'utf8')))
  assert.strictEqual(givenName(label, cwd, machine, wid, named), want, JSON.stringify([label, cwd, machine, wid]));
console.log('names ok');
