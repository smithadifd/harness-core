// Optional deny-only OMP adapter. Command text is data for the existing rails
// policy, never shell source. Import/registration and host admission are outside
// callback coverage. Cwd/payload races, escaped process groups and synchronous
// filesystem stalls remain; the child budget is not a universal callback bound.
import fs from 'node:fs';
import process from 'node:process';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';

const ENGINE = fileURLToPath(new URL('../../hooks/destructive-command-guard.sh', import.meta.url));
const ENGINE_SHA256 = '5a2be2edf0b39608ed6993432a8ab4a79bf6985df3ee6be6315d1056e74e6c25';
const CWD_KEYS = new Set(['cwd', 'workingDirectory', 'working_directory', 'dir']);
const HINTS = {
  unsafe_rm: 'an rm target is not a literal path accepted by the existing rails policy',
  unsafe_worktree_remove: 'the existing rails policy did not authorize this worktree removal',
  unsupported_syntax: 'the command is over 6000 bytes or has unsupported syntax',
  invalid_cwd: 'the working directory could not be validated',
  cwd_mismatch: 'session directory metadata disagrees with the physical process directory',
  adapter_input_invalid: 'the hook input could not be read',
  malformed_normalized_input: 'the policy input is empty or contains a denied control character',
  dependency_missing: 'the pinned policy could not be read',
  dependency_incompatible: 'the policy is not a regular file with the pinned digest',
  engine_timeout: 'the policy child exceeded its eight-second budget',
  engine_failed: 'the policy process failed',
  engine_output_invalid: 'the policy output does not satisfy the verdict protocol',
  engine_stderr_on_accept: 'the policy emitted diagnostics on accepted output',
  engine_cleanup_failed: 'the policy process group could not be cleaned up',
};
function denial(code) {
  return { block: true, reason: `Destructive command guard denied the command (reason=${code}): ${Object.hasOwn(HINTS, code) ? HINTS[code] : 'see the reason code'}.` };
}
function logClass(code) {
  if (['unsafe_rm', 'unsupported_rm_prefix', 'non_literal_rm_targets'].includes(code) || code.startsWith('path_repointing_') || code.startsWith('rm_roots_')) return 'rm';
  if (code === 'unsafe_worktree_remove' || code.startsWith('lane_registry_') || code.startsWith('lane_ids_') || code.startsWith('cleanup_')) return 'git-worktree-remove';
  if (code === 'unsafe_redirect') return 'redirect';
  return 'other';
}

// The audit record's word: the basename of the command's first complete
// unquoted literal word, or the marker; the same derivation as the shell
// adapter and the historical module. Only the first 4096 code units are read,
// leading spaces, tabs and LFs are skipped, and the head must end at a space,
// tab, LF, ;, & or | inside that prefix, or at the true end of the command.
// Nothing is dequoted, expanded, case-folded or normalized, and the scan never
// moves past the head, so no argument can supply the word.
const UNRECORDED = '<unrecorded>';
const RESERVED_HEADS = new Set(['if', 'then', 'else', 'elif', 'fi', 'for', 'while', 'until', 'do', 'done',
  'case', 'esac', 'in', 'select', 'function', 'time', 'coproc']);
const HEAD_SPACE = /[ \t\n]/;
const HEAD_CHAR = /[A-Za-z0-9_./+-]/;
const HEAD_END = /[ \t\n;&|]/;
const BASENAME = /^[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}$/;
function logWord(command) {
  if (typeof command !== 'string') return UNRECORDED;
  const limit = Math.min(command.length, 4096);
  let end = 0;
  while (end < limit && HEAD_SPACE.test(command[end])) end++;
  let base = end;
  while (end < limit && HEAD_CHAR.test(command[end])) {
    if (command[end] === '/') base = end + 1;
    end++;
  }
  if (end < command.length && (end === limit || !HEAD_END.test(command[end]))) return UNRECORDED;
  if (end - base > 128) return UNRECORDED;
  const word = command.slice(base, end);
  return BASENAME.test(word) && !RESERVED_HEADS.has(word) ? word : UNRECORDED;
}

// Armed, deny-only audit. No fallback, no raw capture. The writer's child owns
// filesystem I/O; its parent and the caller each impose an independent bound.
const WRITER = String.raw`
use strict;
use Fcntl qw(O_WRONLY O_APPEND O_CREAT O_NOFOLLOW O_NONBLOCK S_ISREG);
use POSIX qw(strftime WNOHANG);
use Time::HiRes ();
my ($base, $code, $class, $cwd, $word) = @ARGV;
exit 1 unless defined $cwd && $base =~ m{\A/} && -d $base;
exit 1 unless $code =~ /\A[a-z_]{1,64}\z/ && $class =~ /\A(?:git-worktree-remove|rm|redirect|other)\z/;
exit 1 unless defined $word && ($word eq "<unrecorded>" || $word =~ /\A[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}\z/);
my %short = ("\x08" => "\\b", "\t" => "\\t", "\n" => "\\n", "\x0c" => "\\f", "\r" => "\\r");
sub json_string {
  my $s = shift;
  $s =~ s/(["\\])/\\$1/g;
  $s =~ s/([\x00-\x1f])/exists $short{$1} ? $short{$1} : sprintf("\\u%04x", ord $1)/ge;
  return "\"$s\"";
}
my $pid = fork();
exit 1 unless defined $pid;
if ($pid == 0) {
  $SIG{ALRM} = sub { POSIX::_exit(1) };
  Time::HiRes::alarm(0.5);
  umask 077;
  my $line = "{\"timestamp\":" . json_string(strftime("%Y-%m-%dT%H:%M:%SZ", gmtime))
    . ",\"event\":\"deny\",\"code\":" . json_string($code)
    . ",\"class\":" . json_string($class) . ",\"cwd\":" . json_string($cwd)
    . ",\"word\":" . json_string($word) . "}\n";
  sysopen(my $fh, "$base/guard.log", O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0600) or POSIX::_exit(1);
  my @st = stat($fh); POSIX::_exit(1) unless @st && S_ISREG($st[2]) && $st[3] == 1 && $st[4] == $>;
  my $wrote = syswrite($fh, $line);
  close($fh);
  POSIX::_exit((defined $wrote && $wrote == length $line) ? 0 : 1);
}
my $deadline = Time::HiRes::time() + 0.45;
while (1) {
  my $done = waitpid($pid, WNOHANG);
  exit(($done == $pid && $? == 0) ? 0 : 1) if $done != 0;
  last if Time::HiRes::time() >= $deadline;
  Time::HiRes::sleep(0.002);
}
kill "KILL", $pid;
exit 1;
`;

// Each exit/fault starts cleanup exactly once, before waiting for pipe EOF.
// Closing pipes cannot wait for descendants indefinitely. complete() runs under
// the settlement guard so late events cannot duplicate an audit append.
function childRun(executable, args, options, input, budget, complete) {
  return new Promise(resolve => {
    let child, timer, grace;
    let phase = 'running', fault = null, cleanupFailed = false;
    const output = [[], []], sizes = [0, 0];
    function destroyStreams() {
      for (const stream of [child?.stdin, child?.stdout, child?.stderr]) stream?.destroy();
    }
    async function finish() {
      if (phase === 'settled') return;
      phase = 'settled';
      clearTimeout(timer); clearTimeout(grace);
      destroyStreams();
      const report = { fault, cleanupFailed, stdout: Buffer.concat(output[0]), stderr: Buffer.concat(output[1]) };
      resolve(await complete(report));
    }
    function stop(code) {
      if (phase === 'settled') return;
      if (code && !fault) fault = code;
      if (phase === 'draining') return;
      phase = 'draining';
      clearTimeout(timer);
      if (child?.pid) {
        try { process.kill(-child.pid, 'SIGKILL'); }
        catch (error) { if (error?.code !== 'ESRCH') cleanupFailed = true; }
      }
      child?.stdin?.destroy();
      grace = setTimeout(finish, 100);
      if (fault) { child?.stdout?.destroy(); child?.stderr?.destroy(); }
    }
    try {
      timer = setTimeout(() => stop('engine_timeout'), budget);
      child = spawn(executable, args, options);
      child.on('error', () => stop('engine_failed'));
      child.on('exit', (code, signal) => stop(code === 0 && signal === null ? null : 'engine_failed'));
      child.on('close', (code, signal) => {
        if (phase === 'running') stop(code === 0 && signal === null ? null : 'engine_failed');
        void finish();
      });
      for (const [index, stream] of [child.stdout, child.stderr].entries()) {
        stream.on('data', chunk => {
          if (phase === 'settled') return;
          const bytes = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
          sizes[index] += bytes.length;
          if (sizes[index] > 16384) { stop('engine_output_invalid'); return; }
          output[index].push(bytes);
        });
        stream.on('error', () => stop('engine_failed'));
      }
      child.stdin.on('error', () => stop('engine_failed'));
      child.stdin.end(input);
    } catch {
      stop('engine_failed');
      if (!child) void finish();
    }
  });
}
async function appendLog(code, cwd, command) {
  try {
    if (process.env.CLAUDE_SEAT_UNATTENDED === '1') return;
    const scratch = process.env.SEAT_SCRATCH;
    if (typeof scratch !== 'string' || !scratch.startsWith('/') || scratch.includes('\0') || !fs.statSync(scratch).isDirectory()) return;
    let word = UNRECORDED;
    try { word = logWord(command); } catch { /* A recovery fault keeps the record, with the marker. */ }
    await childRun('/usr/bin/perl', ['-e', WRITER, '--', scratch, code, logClass(code), cwd, word],
      { env: {}, detached: true, shell: false, stdio: ['pipe', 'pipe', 'pipe'] }, '', 500, () => undefined);
  } catch { /* Audit failure never weakens or replaces a denial. */ }
}
async function blocked(code, cwd, command) {
  await appendLog(code, cwd, command);
  return denial(code);
}
function object(value) { return value !== null && typeof value === 'object' && !Array.isArray(value); }
function directory(raw) {
  const resolved = fs.realpathSync.native(raw);
  if (!fs.statSync(resolved).isDirectory()) throw new Error();
  fs.accessSync(resolved, fs.constants.R_OK | fs.constants.X_OK);
  return resolved;
}
function inputCwd(input, session) {
  if (!('cwd' in input)) return { cwd: session };
  const raw = input.cwd;
  if (typeof raw !== 'string') return { code: 'adapter_input_invalid' };
  if (!/^[\x20-\x7e]+$/.test(raw)) return { code: 'invalid_cwd' };
  if (raw.length > 1024) return { code: 'invalid_cwd' };
  if (!raw.startsWith('/')) return { code: 'invalid_cwd' };
  if (/^\/+$/ .test(raw)) return { code: 'invalid_cwd' };
  if (raw.split('/').some(segment => segment === '.' || segment === '..')) return { code: 'invalid_cwd' };
  try { return { cwd: directory(raw) }; }
  catch { return { code: 'invalid_cwd' }; }
}
function metadata(value, session, input, snapshots, seen = new WeakSet()) {
  if (value === null || typeof value !== 'object') return null;
  if (seen.has(value)) return null;
  seen.add(value);
  for (const key of Object.keys(value)) {
    if (value === input && key === 'cwd') continue;
    const snapshot = snapshots.get(value);
    const child = snapshot && Object.hasOwn(snapshot, key) ? snapshot[key] : value[key];
    if (CWD_KEYS.has(key)) {
      if (typeof child !== 'string') return 'adapter_input_invalid';
      let resolved;
      try { resolved = directory(child); }
      catch { return 'adapter_input_invalid'; }
      if (resolved !== session) return 'cwd_mismatch';
    }
    const code = metadata(child, session, input, snapshots, seen);
    if (code) return code;
  }
  return null;
}
function dependency() {
  try {
    if (!fs.lstatSync(ENGINE).isFile()) return 'dependency_incompatible';
    if (createHash('sha256').update(fs.readFileSync(ENGINE)).digest('hex') !== ENGINE_SHA256) return 'dependency_incompatible';
    return null;
  } catch { return 'dependency_missing'; }
}

// Two literal-key orders only. No JSON escapes or parser duplicate-key loss.
// The final negative lookahead is absolute EOF (unlike JavaScript's $ anchor).
const VERDICT = /^[ \t]*\{[ \t]*(?:"decision"[ \t]*:[ \t]*"(no_opinion|deny)"[ \t]*,[ \t]*"reason"[ \t]*:[ \t]*"([a-z_]{1,64})"|"reason"[ \t]*:[ \t]*"([a-z_]{1,64})"[ \t]*,[ \t]*"decision"[ \t]*:[ \t]*"(no_opinion|deny)")[ \t]*\}[ \t]*(?:\n)?(?![\s\S])/;
function verdict(report) {
  if (report.fault) return report.fault;
  const match = VERDICT.exec(report.stdout.toString('utf8'));
  if (!match) return 'engine_output_invalid';
  const decision = match[1] ?? match[4], code = match[2] ?? match[3];
  if (decision === 'deny') return code;
  if (code === 'accepted') {
    if (report.stderr.length) return 'engine_stderr_on_accept';
  } else if (code === 'not_explicit_operation') {
    if (report.stderr.length) return 'engine_failed';
  } else return 'engine_output_invalid';
  if (report.cleanupFailed) return 'engine_cleanup_failed';
  return null;
}

export default function register(pi) {
  pi.on('tool_call', async (event, context) => {
    // The audit word comes only from the single command snapshot below, the
    // value the engine judges; a block before that snapshot logs the marker.
    let logCwd = '', command;
    try {
      if (!object(event)) return await blocked('adapter_input_invalid', logCwd, command);
      const type = event.type, toolName = event.toolName;
      if (type !== 'tool_call' || typeof toolName !== 'string' || toolName.length === 0) return await blocked('adapter_input_invalid', logCwd, command);
      if (toolName !== 'bash') return undefined;
      const toolCallId = event.toolCallId, input = event.input;
      if (typeof toolCallId !== 'string' || toolCallId.length === 0 || !object(input)) return await blocked('adapter_input_invalid', logCwd, command);
      command = input.command;
      if (typeof command !== 'string') return await blocked('adapter_input_invalid', logCwd, command);
      let session;
      try { session = directory(process.cwd()); }
      catch { return await blocked('invalid_cwd', logCwd, command); }
      logCwd = session;
      const judged = inputCwd(input, session);
      if (judged.code) return await blocked(judged.code, logCwd, command);
      logCwd = judged.cwd;
      const snapshots = new Map([[event, { type, toolName, toolCallId, input }]]);
      snapshots.set(input, { ...snapshots.get(input), command });
      const metadataCode = metadata(event, session, input, snapshots) || metadata(context, session, input, snapshots);
      if (metadataCode) return await blocked(metadataCode, logCwd, command);
      const dependencyCode = dependency();
      if (dependencyCode) return await blocked(dependencyCode, logCwd, command);
      return await childRun('/bin/bash', ['--noprofile', '--norc', '-p', ENGINE, '--policy'],
        { cwd: session, env: process.env, detached: true, shell: false, stdio: ['pipe', 'pipe', 'pipe'] },
        JSON.stringify({ command, cwd: judged.cwd }), 8000, async report => {
          const code = verdict(report);
          return code ? blocked(code, logCwd, command) : undefined;
        });
    } catch { return await blocked('adapter_input_invalid', logCwd, command); }
  });
}
