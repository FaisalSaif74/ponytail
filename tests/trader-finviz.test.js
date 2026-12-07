#!/usr/bin/env node
// trader-finviz is Python: run its offline unit tests (pacing, limit retry, the
// 5-minute cache, batched snapshots, skill model settings) so `npm test` covers
// them. No network. Skips when python is not installed.

const test = require('node:test');
const assert = require('node:assert/strict');
const { spawnSync } = require('child_process');
const path = require('path');

const root = path.join(__dirname, '..');
const python = ['python3', 'python'].find((p) => spawnSync(p, ['--version']).status === 0);

test('trader-finviz python unit tests pass', { skip: !python && 'python not installed' }, () => {
  const r = spawnSync(python, ['-m', 'unittest', 'discover', '-s', path.join('trader-finviz', 'tests')], {
    cwd: root,
    encoding: 'utf8',
  });
  assert.equal(r.status, 0, r.stdout + r.stderr);
  assert.match(r.stderr, /^OK/m);
});
