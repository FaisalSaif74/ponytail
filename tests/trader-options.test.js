#!/usr/bin/env node
// options support is Python: run its offline unit tests (bearish triggers, the contract
// picker on mock chains, option plans, PoP, sizing, risk, tickets, journal, alerts) so `npm test` covers
// them. No network. Skips when python is not installed.

const test = require('node:test');
const assert = require('node:assert/strict');
const { spawnSync } = require('child_process');
const path = require('path');

const root = path.join(__dirname, '..');
const python = ['python3', 'python'].find((p) => spawnSync(p, ['--version']).status === 0);

test('trader options python unit tests pass', { skip: !python && 'python not installed' }, () => {
  const r = spawnSync(python, ['-m', 'unittest', 'discover', '-s', path.join('trader-exit', 'tests')], {
    cwd: root,
    encoding: 'utf8',
  });
  assert.equal(r.status, 0, r.stdout + r.stderr);
  assert.match(r.stderr, /^OK/m);
});
