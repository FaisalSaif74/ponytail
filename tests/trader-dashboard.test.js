#!/usr/bin/env node
// trader-dashboard is Python: run its offline unit tests (mock Alpaca fixtures,
// no network) so `npm test` covers the margin, P&L and R-multiple math too.
// The render tests skip themselves when `rich` is not installed.

const test = require('node:test');
const assert = require('node:assert/strict');
const { spawnSync } = require('child_process');
const path = require('path');

const root = path.join(__dirname, '..');
const python = ['python3', 'python'].find((p) => spawnSync(p, ['--version']).status === 0);

test('trader-dashboard python unit tests pass', { skip: !python && 'python not installed' }, () => {
  const r = spawnSync(python, ['-m', 'unittest', 'discover', '-s', path.join('trader-dashboard', 'tests')], {
    cwd: root,
    encoding: 'utf8',
  });
  assert.equal(r.status, 0, r.stdout + r.stderr);
  assert.match(r.stderr, /^OK/m);
});
