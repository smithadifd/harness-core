"""Exercise the two-file install without the rest of the plugin on its search path."""
import stat
import subprocess

from test_omp_destructive_guard import A, E, ROOT, digest, prerequisites, run


PROBE = r"""
import assert from 'node:assert/strict';
const { default: register } = await import(process.argv[1]);
let invoke;
register({ on(name, callback) {
  assert.equal(name, 'tool_call');
  invoke = callback;
} });
const result = await invoke({ type: 'tool_call', toolName: 'bash', toolCallId: 'install',
  input: { command: "eval 'rm -r ./victim'" } }, { cwd: process.cwd() });
assert.equal(result?.block, true);
assert.match(result.reason, /\(reason=removal_beside_eval\):/);
"""


def test_omp_guard_install_layout(tmp_path):
    node, env = prerequisites(tmp_path)

    def git(*args):
        return subprocess.check_output(['git', *args], cwd=ROOT, env=env, timeout=10)

    commit = git('rev-parse', '--verify', 'HEAD^{commit}').decode('ascii').strip()
    install = tmp_path / commit
    files = ((E, 0o755), (A, 0o644))
    for path, mode in files:
        assert git('ls-tree', commit, '--', path).startswith(b'100644 blob '), path
        data = git('show', f'{commit}:{path}')
        source = ROOT / path
        assert stat.S_ISREG(source.lstat().st_mode) and source.read_bytes() == data, path
        target = install / path
        target.parent.mkdir(parents=True)
        target.write_bytes(data)
        target.chmod(mode)

    # Compare the whole table, not just rows a permissive parser recognized.
    rows = ['| Installed path relative to `<root>/<provider-commit>/` | Mode | SHA-256 |',
            '|---|---|---|']
    for path, mode in files:
        target = install / path
        assert target.lstat().st_mode == stat.S_IFREG | mode, f'wrong installed mode: {path}'
        rows.append(f'| `{path}` | `{mode:04o}` | `{digest(target.read_bytes())}` |')
    provenance = (ROOT / A).with_name('PROVENANCE.md').read_text(encoding='utf-8')
    assert provenance.split('## Install manifest\n\n')[1:] == ['\n'.join(rows) + '\n'], \
        'install manifest path, mode or SHA-256 mismatch'

    result = run([node, '--input-type=module', '-e', PROBE, (install / A).as_uri()],
                 cwd=tmp_path, env=env, timeout=15)
    assert result.returncode == 0, result.stderr.decode(errors='replace')
