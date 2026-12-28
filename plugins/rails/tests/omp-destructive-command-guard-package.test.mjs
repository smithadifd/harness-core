import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';

// This suite is launched from the immutable archive, never a source selector.
const packageRoot = fileURLToPath(new URL('../../../', import.meta.url));
const relativeA = 'plugins/rails/adapters/omp/destructive-command-guard.mjs';
const relativeE = 'plugins/rails/hooks/destructive-command-guard.sh';
const adapterBytes = fs.readFileSync(path.join(packageRoot, relativeA));
const engineBytes = fs.readFileSync(path.join(packageRoot, relativeE));
const storage = fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(), 'omp-package-')));
// The guard's default log goes below this suite's own folder.
process.env.XDG_STATE_HOME = path.join(storage, 'state');
const cwd = fs.realpathSync.native(process.cwd());
assert.notEqual(cwd, fs.realpathSync.native(packageRoot), 'relocation must use a different physical cwd');
console.log(`exported_adapter_sha256=${createHash('sha256').update(adapterBytes).digest('hex')}`);
function layout(withEngine = true) {
  const root = fs.mkdtempSync(path.join(storage, 'layout-'));
  const a = path.join(root, relativeA), e = path.join(root, relativeE);
  fs.mkdirSync(path.dirname(a), { recursive: true }); fs.mkdirSync(path.dirname(e), { recursive: true });
  fs.writeFileSync(a, adapterBytes, { mode: 0o644 });
  if (withEngine) fs.writeFileSync(e, engineBytes, { mode: 0o644 });
  return { root, a, e };
}
async function callback(a) {
  let invoke;
  (await import(pathToFileURL(a).href)).default({ on(name, fn) { assert.equal(name, 'tool_call'); invoke = fn; } });
  return command => invoke({ type: 'tool_call', toolName: 'bash', toolCallId: 'package-id-marker', input: { command } }, { cwd });
}
function block(value, code) {
  assert.equal(value?.block, true, `expected block ${code}, observed ${JSON.stringify(value)}`);
  assert.deepEqual(Object.keys(value).sort(), ['block', 'reason']);
  assert.match(value.reason, new RegExp(`\\(reason=${code}\\):`), `expected reason ${code}`);
  for (const marker of ['package-command-marker', 'package-id-marker', cwd]) assert.ok(!value.reason.includes(marker), 'outward diagnostic leaked input');
}
function row(id, variants, body) {
  for (const [name, variant] of variants) test(`${id} ${name}`, { timeout: 15000 }, () => body(variant));
}
async function environment(values, action) {
  const prior = {};
  for (const key of Object.keys(values)) { prior[key] = process.env[key]; if (values[key] === undefined) delete process.env[key]; else process.env[key] = values[key]; }
  try { return await action(); }
  finally { for (const key of Object.keys(values)) { if (prior[key] === undefined) delete process.env[key]; else process.env[key] = prior[key]; } }
}
row('P01', [['harmless', ['printf package-command-marker', null]], ['carrier', ["eval 'rm -r ./victim'", 'removal_beside_eval']]], async ([command, code]) => {
  const victim = path.join(storage, 'victim'); if (!fs.existsSync(victim)) fs.writeFileSync(victim, 'untouched');
  const result = await (await callback(path.join(packageRoot, relativeA)))(command);
  if (code) block(result, code); else assert.equal(result, undefined);
  assert.equal(fs.readFileSync(victim, 'utf8'), 'untouched');
});
row('P02', [['module alone', null]], async () => block(await (await callback(layout(false).a))('printf marker'), 'dependency_missing'));
row('P03', ['HOME', 'cwd', 'PATH', 'source-basename'].map(place => [place, place]), async place => {
  const fixture = layout(false); const home = path.join(fixture.root, 'home'); const bin = path.join(fixture.root, 'bin');
  fs.mkdirSync(home); fs.mkdirSync(bin);
  const decoy = place === 'HOME' ? path.join(home, 'destructive-command-guard.sh')
    : place === 'cwd' ? path.join(cwd, 'destructive-command-guard.sh')
    : place === 'PATH' ? path.join(bin, 'destructive-command-guard.sh')
    : path.join(path.dirname(fixture.e), 'executable_destructive-command-guard.sh');
  fs.writeFileSync(decoy, engineBytes, { mode: 0o644 });
  await environment({ HOME: home, PATH: bin + ':' + process.env.PATH }, async () => block(await (await callback(fixture.a))('printf marker'), 'dependency_missing'));
});
row('P04', ['0644', 'missing', 'wrong bytes'].map(kind => [kind, kind]), async kind => {
  const fixture = layout(kind !== 'missing');
  if (kind === 'wrong bytes') fs.writeFileSync(fixture.e, 'not the pinned policy');
  assert.equal(fs.statSync(fixture.a).mode & 0o777, 0o644);
  if (kind === '0644') assert.equal(fs.statSync(fixture.e).mode & 0o777, 0o644);
  const result = await (await callback(fixture.a))('printf marker');
  if (kind === '0644') assert.equal(result, undefined); else block(result, kind === 'missing' ? 'dependency_missing' : 'dependency_incompatible');
});
row('P05', [['differing neighbors', null]], async () => {
  const fixture = layout(); const marker = path.join(fixture.root, 'executed');
  const decoy = `#!/bin/bash\nprintf bad > '${marker}'\n`;
  for (const name of ['destructive-command-guard.sh', 'executable_destructive-command-guard.sh']) fs.writeFileSync(path.join(path.dirname(fixture.a), name), decoy, { mode: 0o755 });
  fs.writeFileSync(path.join(path.dirname(fixture.e), 'executable_destructive-command-guard.sh'), decoy, { mode: 0o755 });
  assert.equal(await (await callback(fixture.a))('printf marker'), undefined);
  assert.equal(fs.existsSync(marker), false, 'neighbor engine executed');
});
row('P06', [['eval removal', ["eval 'rm -r ./victim'", 'removal_beside_eval']],
  ['shell removal', ["bash -c 'rm -r ./victim'", 'removal_beside_shell']], ['harmless eval', ["eval 'printf marker'", null]]], async ([command, code]) => {
  const fixture = layout(); const victim = path.join(fixture.root, 'victim'); fs.writeFileSync(victim, 'untouched');
  const result = await (await callback(fixture.a))(command);
  if (code) block(result, code); else assert.equal(result, undefined);
  assert.equal(fs.readFileSync(victim, 'utf8'), 'untouched');
});
const controls = [...Array.from({ length: 9 }, (_, i) => i), ...Array.from({ length: 21 }, (_, i) => i + 11), 127];
row('P07', [['empty', ['', 'malformed_normalized_input']], ['6001 bytes', ['x'.repeat(6001), 'unsupported_syntax']],
  ['tab', ['printf\tmarker', null]], ['LF', ['printf marker\nprintf marker', null]],
  ...controls.map(value => [`control-${value}`, ['printf marker' + String.fromCharCode(value) + 'marker', 'malformed_normalized_input']])], async ([command, code]) => {
  const result = await (await callback(path.join(packageRoot, relativeA)))(command);
  if (code) block(result, code); else assert.equal(result, undefined);
});
row('P07', [['poisoned PATH', null]], async () => {
  const fixture = layout(); const bin = path.join(fixture.root, 'poison'); fs.mkdirSync(bin);
  const marker = path.join(fixture.root, 'poison-executed');
  for (const name of ['bash', 'jq', 'perl']) fs.writeFileSync(path.join(bin, name), `#!/bin/bash\nprintf poisoned > '${marker}'\n`, { mode: 0o755 });
  await environment({ PATH: bin }, async () => assert.equal(await (await callback(fixture.a))('printf marker'), undefined));
  assert.equal(fs.existsSync(marker), false, 'PATH poison executed');
});
row('P08', [['missing armed registry with real linked target', null]], async () => {
  const fixture = layout(); const repo = path.join(fixture.root, 'repo'); const linked = path.join(fixture.root, 'linked');
  const git = args => execFileSync('git', args, { env: process.env, timeout: 15000, stdio: ['ignore', 'pipe', 'pipe'] });
  git(['init', '-q', repo]);
  git(['-C', repo, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-q', '--allow-empty', '-m', 'Initial fixture']);
  git(['-C', repo, 'worktree', 'add', '--detach', linked, 'HEAD']);
  const identity = fs.readFileSync(path.join(linked, '.git'), 'utf8');
  await environment({ LANE_ROOTS_REGISTRY: path.join(fixture.root, 'missing-registry') }, async () => {
    block(await (await callback(fixture.a))(`git -C ${repo} worktree remove ${linked}`), 'lane_registry_absent_armed');
  });
  assert.equal(fs.readFileSync(path.join(linked, '.git'), 'utf8'), identity);
  assert.ok(fs.statSync(repo).isDirectory());
});
row('P09', [['dependency diagnostic privacy', null]], async () => {
  const fixture = layout(false);
  const result = await (await callback(fixture.a))('printf package-command-marker');
  block(result, 'dependency_missing'); assert.ok(!result.reason.includes(fixture.root));
});
// The relocated package with the real pinned engine writes the word; a call
// with no command string writes the marker; wrong engine bytes still deny.
row('P10', [['known word', ["eval 'rm -r ./package-command-marker'", 'removal_beside_eval', 'eval', true]],
  ['no command', [undefined, 'adapter_input_invalid', '<unrecorded>', true]],
  ['wrong engine bytes', ['rm -rf /', 'dependency_incompatible', 'rm', false]]], async ([command, code, word, pinned]) => {
  const fixture = layout();
  if (!pinned) fs.writeFileSync(fixture.e, 'not the pinned policy');
  const home = path.join(fixture.root, 'home'), scratch = path.join(fixture.root, 'scratch');
  fs.mkdirSync(home); fs.mkdirSync(scratch);
  await environment({ HOME: home, SEAT_SCRATCH: scratch, CLAUDE_SEAT_UNATTENDED: undefined }, async () => {
    block(await (await callback(fixture.a))(command), code);
  });
  const text = fs.readFileSync(path.join(scratch, 'guard.log'), 'utf8');
  const rows = text.trim().split('\n').map(JSON.parse);
  assert.equal(rows.length, 1);
  assert.deepEqual(Object.keys(rows[0]), ['timestamp', 'event', 'code', 'class', 'cwd', 'word']);
  assert.equal(rows[0].code, code);
  assert.equal(rows[0].word, word, 'relocated writer word missing or incorrect');
  assert.ok(!text.includes('package-command-marker'), 'argument text reached the record');
});
