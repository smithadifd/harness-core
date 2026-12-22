import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { fileURLToPath } from 'node:url';
import * as cp from 'node:child_process';
import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';

const modulePath = fileURLToPath(new URL('../adapters/omp/destructive-command-guard.mjs', import.meta.url));
const enginePath = fileURLToPath(new URL('../hooks/destructive-command-guard.sh', import.meta.url));
const storage = fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(), 'omp-callback-')));
const session = path.join(storage, 'session');
const other = path.join(storage, 'other');
fs.mkdirSync(session); fs.mkdirSync(other);
const source = fs.readFileSync(modulePath, 'utf8');
const frame = (decision = 'no_opinion', reason = 'accepted') => JSON.stringify({ decision, reason });
const event = (input = {}) => ({ type: 'tool_call', toolName: 'bash', toolCallId: 'call-marker', input: { command: 'printf command-marker', ...input } });
const error = (code = 'EACCES') => Object.assign(new Error('error-marker'), { code });
function block(value, code) {
  assert.equal(value?.block, true, `expected block ${code}, observed ${JSON.stringify(value)}`);
  assert.deepEqual(Object.keys(value).sort(), ['block', 'reason']);
  assert.match(value.reason, new RegExp(`\\(reason=${code}\\):`), `expected reason ${code}`);
  for (const marker of ['command-marker', 'call-marker', 'error-marker', 'output-marker']) assert.ok(!value.reason.includes(marker), `private marker leaked: ${marker}`);
}
function row(id, variants, body) {
  for (const [name, variant] of variants) test(`${id} ${name}`, { timeout: 15000 }, () => body(variant));
}

async function load(options = {}) {
  const calls = [];
  const children = [];
  const consoleOutput = [];
  // The default log is off, and its folder is this suite's own if a row turns
  // it on; test_destructive_guard_default_log.py covers it.
  const env = { ...process.env, XDG_STATE_HOME: path.join(storage, 'state'), RAILS_GUARD_LOG: 'off', ...options.env };
  // No parent arming variables: only the wrapper's minimal environment plus explicit fixtures.
  const fsView = { ...fs, ...options.fs };
  const fakeProcess = { env, cwd: options.cwd ?? (() => session), kill: options.kill ?? (() => true) };
  function fakeSpawn(exe, args, launch) {
    calls.push({ exe, args, launch });
    if (exe === '/usr/bin/perl') {
      if (options.writer) return options.writer(exe, args, launch);
      return cp.spawn(exe, args, launch);
    }
    if (options.spawn) return options.spawn(exe, args, launch, calls);
    const child = new EventEmitter();
    child.pid = 900000;
    child.stdin = new PassThrough(); child.stdout = new PassThrough(); child.stderr = new PassThrough();
    children.push(child);
    let input = '';
    child.stdin.on('data', data => { input += data; });
    child.stdin.on('finish', () => queueMicrotask(() => {
      calls.at(-1).payload = JSON.parse(input);
      const emit = options.emit ?? ((c) => {
        c.stdout.write(options.stdout ?? frame());
        if (options.stderr) c.stderr.write(options.stderr);
        c.emit('exit', options.exit ?? 0, options.signal ?? null);
        c.stdout.end(); c.stderr.end();
        c.emit('close', options.exit ?? 0, options.signal ?? null);
      });
      emit(child);
    }));
    return child;
  }
  const context = vm.createContext({ Buffer, URL, setTimeout, clearTimeout,
    console: { log: (...args) => consoleOutput.push(args.join(' ')), error: (...args) => consoleOutput.push(args.join(' ')) } });
  const builtins = { 'node:fs': { default: fsView }, 'node:process': { default: fakeProcess },
    'node:child_process': { spawn: fakeSpawn } };
  const module = new vm.SourceTextModule(source, { context, identifier: modulePath,
    initializeImportMeta(meta) { meta.url = new URL(`file://${modulePath}`).href; } });
  await module.link(async specifier => {
    if (options.loaderError) throw error();
    const exports = builtins[specifier] ?? await import(specifier);
    const linked = new vm.SyntheticModule(Object.keys(exports), function () {
      for (const [key, value] of Object.entries(exports)) this.setExport(key, value);
    }, { context });
    return linked;
  });
  await module.evaluate();
  let callback;
  const registrar = options.registrar ?? { on(name, fn) { assert.equal(name, 'tool_call'); callback = fn; } };
  module.namespace.default(registrar);
  return { invoke: (...args) => callback(...args), calls, children, consoleOutput, process: fakeProcess };
}

row('C01', [['null', null], ['scalar', 1], ['array', []], ['wrong type', { ...event(), type: 'other' }],
  ['missing name', { type: 'tool_call' }], ['empty name', { ...event(), toolName: '' }], ['nonstring name', { ...event(), toolName: 3 }]], async value => block(await (await load()).invoke(value), 'adapter_input_invalid'));
row('C02', ['read', 'edit', 'shell', 'Bash', 'eval'].flatMap(name => [
  [`${name} absent`, { type: 'tool_call', toolName: name }],
  [`${name} throwing`, { type: 'tool_call', toolName: name, get input() { throw error(); }, get toolCallId() { throw error(); } }]
]), async value => {
  const host = await load({ fs: { lstatSync() { throw error(); } } });
  assert.equal(await host.invoke(value), undefined); assert.equal(host.calls.length, 0);
});
row('C03', [['missing ID', { ...event(), toolCallId: undefined }], ['empty ID', { ...event(), toolCallId: '' }],
  ['nonstring ID', { ...event(), toolCallId: 1 }], ['null input', { ...event(), input: null }], ['array input', { ...event(), input: [] }],
  ['missing command', { ...event(), input: {} }], ['nonstring command', event({ command: 1 })]], async value => block(await (await load()).invoke(value), 'adapter_input_invalid'));
row('C04', ['type', 'toolName', 'toolCallId', 'input'].map(key => [key, () => Object.defineProperty(event(), key, { get() { throw error(); } })]).concat([
  ['command', () => ({ ...event(), input: { get command() { throw error(); } } })],
  ['cwd', () => ({ ...event(), input: { command: 'printf marker', get cwd() { throw error(); } } })],
  ['keys', () => new Proxy(event(), { ownKeys() { throw error(); } })],
  ['nested', () => ({ ...event(), nested: { get dir() { throw error(); } } })]
]), async make => block(await (await load()).invoke(make()), 'adapter_input_invalid'));
row('C05', [['first snapshot', null]], async () => {
  let reads = 0;
  const value = { ...event(), input: { get command() { reads++; return reads === 1 ? 'printf first' : 'printf second'; } } };
  const host = await load(); assert.equal(await host.invoke(value), undefined);
  assert.equal(reads, 1); assert.equal(host.calls[0].payload.command, 'printf first');
});
row('C06', [['per-call cwd', null]], async () => {
  let cwd = session;
  const host = await load({ cwd: () => cwd });
  assert.equal(await host.invoke(event()), undefined); cwd = other;
  assert.equal(await host.invoke(event()), undefined);
  assert.deepEqual(host.calls.filter(call => call.payload).map(call => call.payload), [
    { command: 'printf command-marker', cwd: session }, { command: 'printf command-marker', cwd: other }
  ]);
  for (const call of host.calls) { assert.equal(call.launch.cwd, call.payload.cwd); assert.equal(call.launch.shell, false); assert.equal(call.launch.detached, true); }
});
row('C07', [['throws', () => { throw error(); }], ['missing', () => path.join(storage, 'absent')]], async cwd => block(await (await load({ cwd })).invoke(event()), 'invalid_cwd'));
row('C08', [['own', event({ cwd: 1 })], ['inherited', { ...event(), input: Object.assign(Object.create({ cwd: null }), { command: 'printf marker' }) }]], async value => block(await (await load()).invoke(value), 'adapter_input_invalid'));
row('C09', [['empty', ''], ['relative', 'relative'], ['slashes', '///'], ['dot', '/one/./two'], ['dot-dot', '/one/../two'],
  ['control', '/one\t'], ['non-ASCII', '/oneé'], ['overlong', '/' + 'a'.repeat(1024)]], async cwd => {
  const native = value => value === cwd ? session : fs.realpathSync.native(value);
  const host = await load({ fs: { realpathSync: Object.assign(() => session, { native }) } });
  block(await host.invoke(event({ cwd })), 'invalid_cwd'); assert.equal(host.calls.length, 0);
});
row('C10', ['missing', 'file', 'unreadable', 'unsearchable', 'realpath', 'access'].map(kind => [kind, kind]), async kind => {
  const inputCwd = path.join(storage, `cwd-${kind}`);
  if (kind === 'file') fs.writeFileSync(inputCwd, 'fixture', { mode: 0o755 });
  else if (kind !== 'missing') fs.mkdirSync(inputCwd);
  const overrides = {};
  if (kind === 'realpath') overrides.realpathSync = Object.assign(() => session, { native(value) { if (value === inputCwd) throw error(); return fs.realpathSync.native(value); } });
  if (['access', 'unreadable', 'unsearchable'].includes(kind)) overrides.accessSync = (value, mode) => { if (value === inputCwd) throw error(); return fs.accessSync(value, mode); };
  block(await (await load({ fs: overrides })).invoke(event({ cwd: inputCwd })), 'invalid_cwd');
});
const alias = path.join(storage, 'alias'); fs.symlinkSync(other, alias);
const spaced = path.join(storage, 'with spaces'); fs.mkdirSync(spaced);
row('C11', [['canonical', other], ['symlink', alias], ['doubled', other.replaceAll('/', '//') + '//'], ['spaces', spaced], ['boundary', '/' + 'a'.repeat(1023)]], async cwd => {
  const resolved = cwd.length === 1024 ? other : fs.realpathSync.native(cwd);
  const overrides = cwd.length === 1024 ? { realpathSync: Object.assign(() => resolved, { native: value => value === cwd ? resolved : fs.realpathSync.native(value) }) } : {};
  const host = await load({ fs: overrides }); assert.equal(await host.invoke(event({ cwd })), undefined);
  assert.equal(host.calls[0].payload.cwd, resolved); assert.equal(host.calls[0].launch.cwd, session);
});
row('C12', ['accepted', 'not_explicit_operation', 'unsafe_rm'].map(reason => [reason, reason]), async reason => {
  const host = await load({ stdout: frame(reason === 'unsafe_rm' ? 'deny' : 'no_opinion', reason) });
  const result = await host.invoke({ ...event({ cwd: other }), cwd: session }, { cwd: session });
  if (reason === 'unsafe_rm') block(result, reason); else assert.equal(result, undefined);
});
row('C13', ['cwd', 'workingDirectory', 'working_directory', 'dir'].flatMap(key => ['root', 'nested', 'input', 'context'].map(location => [`${location}/${key}`, { key, location }])), async ({ key, location }) => {
  const value = event(); const context = {};
  if (location === 'root') value[key] = other;
  if (location === 'nested') value.nested = { [key]: other };
  if (location === 'input') value.input.nested = { [key]: other };
  if (location === 'context') context[key] = other;
  block(await (await load()).invoke(value, context), 'cwd_mismatch');
});
row('C14', [['nonstring', { cwd: 1 }], ['missing', { cwd: undefined }], ['unresolvable', { dir: path.join(storage, 'absent') }],
  ['enumeration', new Proxy({}, { ownKeys() { throw error(); } })], ['read', { get dir() { throw error(); } }]], async context => block(await (await load()).invoke(event(), context), 'adapter_input_invalid'));
row('C15', [['cycles', null]], async () => {
  const value = event(); value.self = value;
  const context = { cwd: session }; context.self = context; value.context = context;
  assert.equal(await (await load()).invoke(value, context), undefined);
});
row('C16', [['once-only cwd', 'once'], ['deep overflow', 'deep']], async kind => {
  const value = event();
  if (kind === 'once') {
    let reads = 0; Object.defineProperty(value.input, 'cwd', { enumerable: true, get() { if (++reads > 1) throw error(); return other; } });
    assert.equal(await (await load()).invoke(value, { cwd: session }), undefined); assert.equal(reads, 1);
  } else {
    let node = value;
    for (let i = 0; i < 20000; i++) node = node.next = {};
    block(await (await load()).invoke(value), 'adapter_input_invalid');
  }
});
row('C17', [['registrar', { registrar: { on() { throw error(); } } }], ['loader', { loaderError: true }]], async options => assert.rejects(load(options), /error-marker/));
row('C18', ['missing', 'unreadable', 'disappeared'].map(kind => [kind, kind]), async kind => {
  let missing = kind !== 'disappeared';
  const host = await load({ fs: {
    lstatSync(value) { if (value === enginePath && missing && kind !== 'unreadable') throw error('ENOENT'); return fs.lstatSync(value); },
    readFileSync(value, ...args) { if (value === enginePath && missing) throw error(); return fs.readFileSync(value, ...args); }
  } });
  if (kind === 'disappeared') { assert.equal(await host.invoke(event()), undefined); missing = true; }
  block(await host.invoke(event()), 'dependency_missing');
});
row('C19', ['directory', 'symlink', 'wrong digest', 'legacy allow', 'executable'].map(kind => [kind, kind]), async kind => {
  const host = await load({ fs: {
    lstatSync(value) { if (value === enginePath && ['directory', 'symlink'].includes(kind)) return { isFile: () => false }; return fs.lstatSync(value); },
    readFileSync(value, ...args) { if (value === enginePath && !['directory', 'symlink'].includes(kind)) return Buffer.from(kind === 'legacy allow' ? '#!/bin/bash\nprintf allow' : 'untrusted bytes'); return fs.readFileSync(value, ...args); }
  } });
  block(await host.invoke(event()), 'dependency_incompatible'); assert.equal(host.calls.length, 0);
});
row('C20', [['0644', 'valid'], ['ENOENT', 'ENOENT'], ['EACCES', 'EACCES'], ['spawn error', 'error']], async kind => {
  const host = await load(kind === 'valid' ? { spawn: (exe, args, launch) => cp.spawn(exe, args, launch), kill: process.kill.bind(process) } : { spawn() {
    if (kind !== 'error') throw error(kind);
    const child = new EventEmitter(); child.stdin = new PassThrough(); child.stdout = new PassThrough(); child.stderr = new PassThrough();
    queueMicrotask(() => child.emit('error', error())); return child;
  } });
  const result = await host.invoke(event());
  if (kind === 'valid') assert.equal(result, undefined);
  else block(result, 'engine_failed');
});
row('C21', [['privileged startup and preserved environment', null]], async () => {
  const startup = path.join(storage, 'startup'); const marker = path.join(storage, 'startup-marker');
  fs.writeFileSync(startup, `printf injected > '${marker}'\n`);
  const host = await load({ env: { BASH_ENV: startup, LANE_ROOTS_REGISTRY: 'fixture-registry', GIT_DIR: 'fixture-git' },
    spawn(exe, args, launch) {
      assert.equal(launch.env.LANE_ROOTS_REGISTRY, 'fixture-registry'); assert.equal(launch.env.GIT_DIR, 'fixture-git');
      return cp.spawn(exe, [...args.slice(0, -2), '-c', `printf '%s' '${frame()}'`], launch);
    }, kill: process.kill.bind(process) });
  assert.equal(await host.invoke(event()), undefined); assert.equal(fs.existsSync(marker), false, 'BASH_ENV startup executed');
});
row('C22', ['exit1', 'exit124', 'signal', 'stdin', 'stdout', 'stderr'].map(kind => [kind, kind]), async kind => {
  const host = await load({ emit(child) {
    child.stdout.write(frame());
    if (kind.startsWith('exit')) child.emit('exit', Number(kind.slice(4)), null);
    else if (kind === 'signal') child.emit('exit', null, 'SIGTERM');
    else child[kind].emit('error', error('EPIPE'));
    child.emit('close', 0, null);
  } });
  block(await host.invoke(event()), 'engine_failed');
});

function groupFixture(mode, identity) {
  return `const fs=require('node:fs'),cp=require('node:child_process');
    const member=cp.spawn(process.execPath,['-e','setInterval(()=>{},1000)'],{stdio:['ignore',1,2]});
    fs.writeFileSync(${JSON.stringify(identity)},JSON.stringify([process.pid,member.pid]));
    ${mode === 'empty' ? '' : `process.stdout.write(${JSON.stringify(frame())});`}
    ${mode === 'exit' ? 'process.exit(0);' : 'setInterval(()=>{},1000);'}`;
}
function running(pid, observe = cp.execFileSync) {
  try { process.kill(pid, 0); }
  catch (fault) {
    if (fault.code === 'ESRCH') return false;
    throw new Error('process observer fault: kill', { cause: fault });
  }
  let state;
  try {
    state = observe('/bin/ps', ['-p', String(pid), '-o', 'stat='], { encoding: 'utf8', timeout: 15000 }).trim();
  } catch (fault) {
    // ps can race a successful kill(0) when the fixture exits between probes.
    if (fault.status === 1 && !fault.signal && fault.stdout?.toString().trim() === '') {
      try { process.kill(pid, 0); }
      catch (gone) { if (gone.code === 'ESRCH') return false; }
    }
    throw new Error('process observer fault: /bin/ps', { cause: fault });
  }
  if (!state) throw new Error('process observer fault: empty /bin/ps state');
  return !state.startsWith('Z');
}
row('C24', [['observer faults', null]], () => {
  assert.throws(() => running(process.pid, () => { throw error('EIO'); }), /process observer fault: \/bin\/ps/);
});
async function absent(pids) {
  const until = performance.now() + 800;
  while (pids.some(pid => running(pid)) && performance.now() < until) await new Promise(resolve => setTimeout(resolve, 10));
  assert.ok(pids.every(pid => !running(pid)), `fixture group survivor: ${pids}`);
}
async function processCase(mode, late = false) {
  const identity = path.join(storage, `pids-${mode}-${late}-${Math.random()}`);
  let child;
  const scratch = fs.mkdtempSync(path.join(storage, 'timeout-log-'));
  const host = await load({ env: { SEAT_SCRATCH: scratch }, kill: process.kill.bind(process), spawn(exe, args, launch) {
    child = cp.spawn(process.execPath, ['-e', groupFixture(mode, identity)], launch); return child;
  } });
  const start = performance.now();
  const watchdog = setTimeout(() => { try { if (child?.pid) process.kill(-child.pid, 'SIGKILL'); } catch {} }, 10500);
  try {
    const result = await host.invoke(event());
    if (mode === 'exit') assert.equal(result, undefined); else block(result, 'engine_timeout');
    assert.ok(performance.now() - start <= (mode === 'exit' ? 1200 : 9100), 'runner deadline missed');
    const pids = JSON.parse(fs.readFileSync(identity, 'utf8')); await absent(pids);
    if (late) {
      child.emit('close', 0, null); child.emit('error', error()); child.stdout.emit('data', Buffer.from(frame('deny', 'unsafe_rm')));
      await new Promise(resolve => setTimeout(resolve, 150));
      block(result, 'engine_timeout');
      const records = fs.readFileSync(path.join(scratch, 'guard.log'), 'utf8').trim().split('\n');
      assert.equal(records.length, 1, 'late events duplicated denial log');
    }
  } finally { clearTimeout(watchdog); try { if (child?.pid) process.kill(-child.pid, 'SIGKILL'); } catch {} }
}
row('C23', ['empty', 'partial'].map(mode => [mode, mode]), mode => processCase(mode));
row('C24', [['exited child with inherited pipe', 'exit']], mode => processCase(mode));
row('C25', [['late events after real timeout', 'partial']], mode => processCase(mode, true));
row('C26', [['ESRCH', { code: 'ESRCH', reason: 'accepted' }], ['EPERM accept', { code: 'EPERM', reason: 'accepted' }],
  ['EPERM deny', { code: 'EPERM', reason: 'unsafe_rm' }], ['EPERM fault', { code: 'EPERM', reason: 'fault' }]], async ({ code, reason }) => {
  const host = await load({ kill() { throw error(code); }, stdout: frame(reason === 'unsafe_rm' ? 'deny' : 'no_opinion', reason), exit: reason === 'fault' ? 1 : 0 });
  const result = await host.invoke(event());
  if (code === 'ESRCH') assert.equal(result, undefined);
  else block(result, reason === 'accepted' ? 'engine_cleanup_failed' : reason === 'fault' ? 'engine_failed' : reason);
});
row('C27', ['stdout', 'stderr'].flatMap(stream => [16384, 16385].map(size => [`${stream}/${size}`, { stream, size }])), async ({ stream, size }) => {
  const host = await load({ emit(child) {
    const bytes = Buffer.from(stream === 'stdout' ? frame().padEnd(size, ' ') : 'é'.repeat(Math.floor(size / 2)) + (size % 2 ? 'x' : ''));
    if (stream === 'stderr') child.stdout.write(frame('deny', 'unsafe_rm'));
    child[stream].write(bytes.subarray(0, 1)); child[stream].write(bytes.subarray(1)); child.emit('exit', 0, null); child.emit('close', 0, null);
  } });
  const result = await host.invoke(event());
  if (size > 16384) block(result, 'engine_output_invalid');
  else if (stream === 'stderr') block(result, 'unsafe_rm'); else assert.equal(result, undefined);
});
row('C28', ['', ' ', 'garbage', '[]', 'null', '1', '{}', '{"decision":"deny"}', '{"reason":"unsafe_rm"}',
  '{"decision":"deny","reason":"unsafe_rm","extra":1}', '{"decision":"deny","decision":"deny","reason":"unsafe_rm"}', frame() + frame()].map((output, i) => [`frame${i}`, output]), async stdout => block(await (await load({ stdout })).invoke(event()), 'engine_output_invalid'));
row('C29', [frame() + '\r', frame() + '\0', frame() + '\n\n', '{\n"decision":"no_opinion","reason":"accepted"}',
  '{"deci\\u0073ion":"deny","reason":"unsafe_rm"}', '{"decision":"deny","reason":"unsafe\\u005frm"}',
  frame('unknown'), frame('deny', ''), frame('deny', 'UPPER'), frame('deny', 'a'.repeat(65))].map((output, i) => [`lexical${i}`, output]), async stdout => block(await (await load({ stdout })).invoke(event()), 'engine_output_invalid'));
row('C30', ['accepted', 'not_explicit_operation', 'unsafe_rm'].flatMap(reason => [false, true].flatMap(reversed => [false, true].map(lf => [`${reason}/${reversed}/${lf}`, { reason, reversed, lf }]))), async ({ reason, reversed, lf }) => {
  const decision = reason === 'unsafe_rm' ? 'deny' : 'no_opinion';
  const stdout = ` \t{ ${reversed ? `"reason" : "${reason}", "decision" : "${decision}"` : `"decision" : "${decision}", "reason" : "${reason}"`} }\t ${lf ? '\n' : ''}`;
  const result = await (await load({ stdout })).invoke(event());
  if (decision === 'deny') block(result, reason); else assert.equal(result, undefined);
});
// The longer verdict: a refused worktree removal that names its failed check.
const detailed = (detail, path, extra = {}) => JSON.stringify({ decision: 'deny', reason: 'unsafe_worktree_remove', detail, path, ...extra });
row('C46', [
  ['a name', [detailed('locked'), 'locked: the worktree is locked.']],
  ['horizontal space and LF', ['{ "decision" : "deny",\t"reason":"unsafe_worktree_remove", "detail":"unnamed" } \n', 'unnamed: no single check is named.']],
  ['a path', [detailed('ignored_path', 'dist/a b.js'), 'ignored_path: an ignored file that is not a Python cache is present: "dist/a b.js".']],
  ['the longest path', [detailed('ignored_path', 'x'.repeat(160) + '...'), `present: "${'x'.repeat(160)}...".`]],
], async ([stdout, ending]) => {
  const scratch = fs.mkdtempSync(path.join(storage, 'detail-'));
  const result = await (await load({ stdout, env: { SEAT_SCRATCH: scratch } })).invoke(event());
  block(result, 'unsafe_worktree_remove');
  assert.ok(result.reason.includes('. Refused by check ') && result.reason.endsWith(ending), `the message does not end with the check's sentence: ${result.reason}`);
  const [line] = records(scratch);
  assert.deepEqual(Object.keys(line), ['timestamp', 'event', 'code', 'class', 'cwd', 'word', 'detail']);
  assert.equal(line.detail, JSON.parse(stdout).detail, 'the record does not name the failed check');
  if (stdout.includes('"path"')) assert.ok(!fs.readFileSync(path.join(scratch, 'guard.log'), 'utf8').includes(JSON.parse(stdout).path), 'the path reached the record');
});
row('C47', [
  ['unknown name', detailed('future_check')], ['empty name', detailed('')], ['upper-case name', detailed('Locked')],
  ['inherited name', detailed('constructor')], ['numeric name', '{"decision":"deny","reason":"unsafe_worktree_remove","detail":7}'],
  ['path without ignored_path', detailed('locked', 'x')], ['ignored_path without path', detailed('ignored_path')],
  ['empty path', detailed('ignored_path', '')], ['path over the limit', detailed('ignored_path', 'x'.repeat(164))],
  ['path with an escape', detailed('ignored_path', 'a"b')], ['path with a backslash', detailed('ignored_path', 'a\\b')],
  ['path with a non-ASCII character', detailed('ignored_path', 'a\u00e9')], ['path with a DEL', detailed('ignored_path', 'a\x7f')],
  ['path alone', '{"decision":"deny","reason":"unsafe_worktree_remove","path":"x"}'], ['extra key', detailed('locked', undefined, { extra: 1 })],
  ['another order', '{"detail":"locked","decision":"deny","reason":"unsafe_worktree_remove"}'],
  ['another reason', '{"decision":"deny","reason":"unsafe_rm","detail":"locked"}'],
  ['another decision', '{"decision":"no_opinion","reason":"accepted","detail":"unnamed"}'],
], async stdout => block(await (await load({ stdout })).invoke(event()), 'engine_output_invalid'));
for (const [id, reason] of [['C31', 'accepted'], ['C32', 'not_explicit_operation']]) row(id, [['session', session], ['other', other]], async cwd => {
  const scratch = fs.mkdtempSync(path.join(storage, 'success-log-'));
  const result = await (await load({ stdout: frame('no_opinion', reason), env: { SEAT_SCRATCH: scratch } })).invoke(event({ cwd }));
  assert.equal(result, undefined); assert.equal(fs.existsSync(path.join(scratch, 'guard.log')), false);
});
row('C33', ['unsafe_rm', 'dependency_missing', 'unknown_valid_code'].flatMap(reason => ['', 'stderr-marker'].map(stderr => [`${reason}/${stderr || 'empty'}`, { reason, stderr }])), async ({ reason, stderr }) => {
  const result = await (await load({ stdout: frame('deny', reason), stderr })).invoke(event()); block(result, reason);
  if (reason === 'unknown_valid_code') assert.match(result.reason, /see the reason code/);
  assert.ok(!result.reason.includes('stderr-marker'));
});
row('C34', ['accepted', 'other'].flatMap(reason => ['', 'warning'].map(stderr => [`${reason}/${stderr || 'empty'}`, { reason, stderr }])), async ({ reason, stderr }) => block(await (await load({ stdout: frame('allow', reason), stderr })).invoke(event()), 'engine_output_invalid'));
for (const [id, reason, code] of [['C35', 'accepted', 'engine_stderr_on_accept'], ['C36', 'not_explicit_operation', 'engine_failed']]) row(id, [['warning', 'warning'], ['fork warning', '/bin/bash: fork: retry: Resource temporarily unavailable\n']], async stderr => block(await (await load({ stdout: frame('no_opinion', reason), stderr })).invoke(event()), code));
row('C37', [['other reason', null]], async () => block(await (await load({ stdout: frame('no_opinion', 'other') })).invoke(event()), 'engine_output_invalid'));
row('C38', [['bad output', { stdout: 'output-marker' }], ['spawn fault', { spawn() { throw error(); } }]], async options => {
  const scratch = fs.mkdtempSync(path.join(storage, 'privacy-'));
  const host = await load({ ...options, env: { SEAT_SCRATCH: scratch } });
  block(await host.invoke(event()), options.stdout ? 'engine_output_invalid' : 'engine_failed');
  assert.equal(records(scratch)[0].word, 'printf', 'adapter fault lost the command word');
  const text = host.consoleOutput.join('') + fs.readFileSync(path.join(scratch, 'guard.log'), 'utf8');
  for (const marker of ['command-marker', 'call-marker', 'error-marker', 'output-marker']) assert.ok(!text.includes(marker), `private marker logged: ${marker}`);
});
function records(scratch) { return fs.readFileSync(path.join(scratch, 'guard.log'), 'utf8').trim().split('\n').map(JSON.parse); }
row('C39', [['schema and per-call cwd', null]], async () => {
  const scratch = fs.mkdtempSync(path.join(storage, 'audit-'));
  const host = await load({ stdout: frame('deny', 'unsafe_rm'), env: { SEAT_SCRATCH: scratch } });
  for (const cwd of [session, other]) block(await host.invoke(event({ cwd })), 'unsafe_rm');
  const lines = records(scratch); assert.equal(lines.length, 2);
  assert.deepEqual(lines.map(line => line.cwd), [session, other]);
  assert.deepEqual(lines.map(line => line.word), ['printf', 'printf'], 'word missing from deny record');
  for (const line of lines) {
    assert.deepEqual(Object.keys(line), ['timestamp', 'event', 'code', 'class', 'cwd', 'word']);
    assert.match(line.timestamp, /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/); assert.equal(line.event, 'deny'); assert.equal(line.code, 'unsafe_rm'); assert.equal(line.class, 'rm');
  }
  assert.equal(fs.statSync(path.join(scratch, 'guard.log')).mode & 0o777, 0o600);
});
row('C40', [['unattended', 'unattended'], ['absent', 'absent'], ['relative', 'relative'], ['missing', 'missing'], ['NUL', 'nul']], async kind => {
  const scratch = fs.mkdtempSync(path.join(storage, 'unarmed-')); const home = fs.mkdtempSync(path.join(storage, 'home-'));
  const env = { HOME: home, SEAT_SCRATCH: kind === 'absent' ? undefined : kind === 'relative' ? 'relative' : kind === 'missing' ? path.join(scratch, 'absent') : kind === 'nul' ? scratch + '\0' : scratch,
    CLAUDE_SEAT_UNATTENDED: kind === 'unattended' ? '1' : undefined };
  block(await (await load({ stdout: frame('deny', 'unsafe_rm'), env })).invoke(event()), 'unsafe_rm');
  assert.deepEqual(fs.readdirSync(home), []); assert.deepEqual(fs.readdirSync(scratch), []);
});
row('C41', ['symlink', 'FIFO', 'directory', 'writer missing', 'writer error', 'I/O', 'unwritable', 'scratch stat fault'].map(kind => [kind, kind]), async kind => {
  const scratch = fs.mkdtempSync(path.join(storage, 'bad-log-')); const log = path.join(scratch, 'guard.log');
  const victim = path.join(scratch, 'victim'); fs.writeFileSync(victim, 'unchanged');
  if (kind === 'symlink') fs.symlinkSync(victim, log);
  if (kind === 'FIFO') cp.execFileSync('/usr/bin/mkfifo', [log], { timeout: 15000 });
  if (kind === 'directory') fs.mkdirSync(log);
  const options = { stdout: frame('deny', 'unsafe_rm'), env: { SEAT_SCRATCH: scratch } };
  if (['writer missing', 'writer error', 'I/O', 'unwritable'].includes(kind)) options.writer = () => { throw error(kind === 'writer missing' ? 'ENOENT' : 'EACCES'); };
  if (kind === 'scratch stat fault') options.fs = { statSync(value) { if (value === scratch) throw error('EIO'); return fs.statSync(value); } };
  const start = performance.now(); block(await (await load(options)).invoke(event()), 'unsafe_rm');
  assert.ok(performance.now() - start < 1600, 'logger did not remain bounded'); assert.equal(fs.readFileSync(victim, 'utf8'), 'unchanged');
});
row('C41', [['hard link outside scratch', 'hard link'], ['foreign owner', 'foreign owner']], async kind => {
  const scratch = fs.mkdtempSync(path.join(storage, 'descriptor-log-'));
  const log = path.join(scratch, 'guard.log');
  const victim = kind === 'hard link' ? path.join(storage, 'outside-audit-victim') : log;
  fs.writeFileSync(victim, 'unchanged');
  if (kind === 'hard link') fs.linkSync(victim, log);
  const options = { stdout: frame('deny', 'unsafe_rm'), env: { SEAT_SCRATCH: scratch } };
  if (kind === 'foreign owner') options.writer = (exe, args, launch) => {
    const prefix = 'BEGIN { *CORE::GLOBAL::stat = sub { my @s = CORE::stat($_[0]); $s[4] = $> + 1; return @s; }; }\n';
    return cp.spawn(exe, [args[0], prefix + args[1], ...args.slice(2)], launch);
  };
  block(await (await load(options)).invoke(event()), 'unsafe_rm');
  assert.equal(fs.readFileSync(victim, 'utf8'), 'unchanged',
    kind === 'hard link' ? 'hard-linked audit victim outside scratch was modified' : 'foreign-owned audit target was modified');
});
row('C42', [['hanging writer group', null]], async () => {
  const scratch = fs.mkdtempSync(path.join(storage, 'writer-')); const identity = path.join(scratch, 'pids'); let writer;
  const host = await load({ stdout: frame('deny', 'unsafe_rm'), env: { SEAT_SCRATCH: scratch }, kill: process.kill.bind(process), writer(exe, args, launch) {
    writer = cp.spawn(process.execPath, ['-e', groupFixture('empty', identity)], launch); return writer;
  } });
  const start = performance.now();
  const watchdog = setTimeout(() => { try { if (writer?.pid) process.kill(-writer.pid, 'SIGKILL'); } catch {} }, 2500);
  try {
    block(await host.invoke(event()), 'unsafe_rm'); assert.ok(performance.now() - start < 1600, 'writer deadline missed');
    await absent(JSON.parse(fs.readFileSync(identity, 'utf8')));
  } finally { clearTimeout(watchdog); try { if (writer?.pid) process.kill(-writer.pid, 'SIGKILL'); } catch {} }
});
row('C43', [['rm roots', ['rm_roots_invalid', 'rm']], ['cleanup', ['cleanup_invalid', 'git-worktree-remove']], ['unknown', ['unknown_valid_code', 'other']]], async ([code, cls]) => {
  const scratch = fs.mkdtempSync(path.join(storage, 'class-')); const log = path.join(scratch, 'guard.log');
  fs.writeFileSync(log, '', { mode: 0o664 }); fs.chmodSync(log, 0o664);
  block(await (await load({ stdout: frame('deny', code), env: { SEAT_SCRATCH: scratch } })).invoke(event()), code);
  assert.equal(records(scratch)[0].class, cls); assert.equal(fs.statSync(log).mode & 0o777, 0o664);
});
// Every deny branch carries the word of the one command snapshot, or the
// marker when the block comes before that snapshot.
row('C44', [
  ['not an object', { value: null, word: '<unrecorded>', code: 'adapter_input_invalid' }],
  ['missing command', { value: { ...event(), input: {} }, word: '<unrecorded>', code: 'adapter_input_invalid' }],
  ['throwing command', { value: { ...event(), input: { get command() { throw error(); } } }, word: '<unrecorded>', code: 'adapter_input_invalid' }],
  ['invalid input cwd', { value: event({ command: 'rm private-argument', cwd: 'relative' }), word: 'rm', code: 'invalid_cwd' }],
  ['process cwd fault', { options: { cwd() { throw error(); } }, word: 'rm', code: 'invalid_cwd' }],
  ['metadata mismatch', { context: { cwd: other }, word: 'rm', code: 'cwd_mismatch' }],
  ['metadata fault', { context: { get cwd() { throw error(); } }, word: 'rm', code: 'adapter_input_invalid' }],
  ['dependency fault', { options: { fs: { lstatSync() { throw error('ENOENT'); } } }, word: 'rm', code: 'dependency_missing' }],
  ['engine denial', { options: { stdout: frame('deny', 'unsafe_rm') }, word: 'rm', code: 'unsafe_rm' }],
  ['engine fault', { options: { exit: 1 }, word: 'rm', code: 'engine_failed' }],
  ['quoted head', { value: event({ command: '"rm" private-argument' }), options: { stdout: frame('deny', 'unsafe_rm') }, word: '<unrecorded>', code: 'unsafe_rm' }],
], async ({ value = event({ command: 'rm private-argument' }), options = {}, context, word, code }) => {
  const scratch = fs.mkdtempSync(path.join(storage, 'word-'));
  const host = await load({ ...options, env: { SEAT_SCRATCH: scratch } });
  block(await host.invoke(value, context), code);
  const text = fs.readFileSync(path.join(scratch, 'guard.log'), 'utf8');
  assert.deepEqual(records(scratch).map(line => line.word), [word], 'deny record word missing or incorrect');
  assert.ok(!text.includes('private-argument'), 'argument text reached the record');
});
// One snapshot: the word is the first read, the value the engine judged; a
// known word followed by a malformed call does not carry the word over.
row('C45', [['snapshot and per-call state', null]], async () => {
  const scratch = fs.mkdtempSync(path.join(storage, 'word-state-'));
  let reads = 0;
  const value = { ...event(), input: { get command() { reads++; return reads === 1 ? 'jq first' : 'grep second'; } } };
  const host = await load({ stdout: frame('deny', 'unsafe_rm'), env: { SEAT_SCRATCH: scratch } });
  block(await host.invoke(value), 'unsafe_rm');
  assert.equal(reads, 1); assert.equal(host.calls.find(call => call.payload).payload.command, 'jq first');
  block(await host.invoke(null), 'adapter_input_invalid');
  assert.deepEqual(records(scratch).map(line => line.word), ['jq', '<unrecorded>'], 'a word carried over between callbacks');
});
