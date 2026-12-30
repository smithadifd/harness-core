"""Offline release admission; metadata doubles never become CLI switches."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
V = "plugins/rails/adapters/omp/verify_release.py"
M = "plugins/rails/adapters/omp/release-manifest.json"
A = "plugins/rails/adapters/omp/destructive-command-guard.mjs"
E = "plugins/rails/hooks/destructive-command-guard.sh"
GIT_ENV = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}


def load():
    spec = importlib.util.spec_from_file_location("guard_release", ROOT / V)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def double_host_metadata(v, fixture_root, monkeypatch):
    # Shared host ancestors can change because unrelated processes use /tmp.
    # Double only those host facts, never fixture files or their directories.
    host = {}
    original = v.metadata
    for parent in fixture_root.parents:
        info = parent.stat()
        host[(info.st_dev, info.st_ino)] = original(info)
    def metadata(info):
        return host.get((info.st_dev, info.st_ino), original(info))
    monkeypatch.setattr(v, "metadata", metadata)


def test_cli_arguments():
    done = subprocess.run([sys.executable, "-I", str(ROOT / V), "extra"], capture_output=True)
    assert (done.returncode, done.stdout, done.stderr) == (
        2, b"", b"guard_release_request_invalid\n")


@pytest.fixture
def release(tmp_path, monkeypatch):
    v = load()
    double_host_metadata(v, tmp_path, monkeypatch)
    source = tmp_path / "source"
    source.mkdir()
    def git(*args):
        return subprocess.check_output(["/usr/bin/git", "-C", str(source), *args],
                                       env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1",
                                            "GIT_CONFIG_GLOBAL": "/dev/null"}, timeout=10)
    git("init", "-q")
    for path in (V, M, A, E):
        target = source / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / path).read_bytes())
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
    commit = git("rev-parse", "HEAD").decode().strip()
    install = tmp_path / commit
    for path in (V, M, A, E):
        target = install / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((source / path).read_bytes())
        target.chmod(0o755 if path == E else 0o644)
    authority = tmp_path / "authority.json"
    anchor = dict(schema="guard-release/v1", provider_commit=commit,
                  manifest_sha256=v.digest((source / M).read_bytes()),
                  verifier_sha256=v.digest((source / V).read_bytes()),
                  source_root=str(source), install_root=str(install))
    authority.write_text(json.dumps(anchor))
    monkeypatch.setattr(v, "AUTHORITY", str(authority))
    monkeypatch.setattr(v, "__file__", str(install / V))
    # Real filesystem structure and stability; only host ownership/access/ACL
    # facts are doubled because no fixture provisions system authority.
    monkeypatch.setattr(v, "trusted_metadata", lambda fd, directory: None)
    return v, source, install, authority, anchor


def result(v, capsys, expected):
    assert v.main([]) == (0 if expected == "guard_release_verified" else 2)
    out = capsys.readouterr()
    assert out.out == (expected + "\n" if expected == "guard_release_verified" else "")
    assert out.err == ("" if expected == "guard_release_verified" else expected + "\n")


def test_relocated_release(release, monkeypatch, capsys):
    v, source, install, authority, anchor = release
    monkeypatch.chdir(install.parent)
    monkeypatch.setenv("PATH", "/nonexistent")
    authority.write_text(json.dumps(anchor, indent=2, sort_keys=True))
    result(v, capsys, "guard_release_verified")


@pytest.mark.parametrize("path", [A, E])
def test_payload_drift(release, capsys, path):
    v, _, install, _, _ = release
    (install / path).write_bytes(b"changed")
    result(v, capsys, "guard_release_artifact_drift")


def test_revalidation(release, capsys):
    v, _, install, _, _ = release
    result(v, capsys, "guard_release_verified")
    (install / A).write_bytes(b"changed")
    result(v, capsys, "guard_release_artifact_drift")


@pytest.mark.parametrize("path", [V, M, A, E])
@pytest.mark.parametrize("defect", ["missing", "symlink", "directory", "mode", "special"])
def test_installed_structure(release, capsys, path, defect):
    v, _, install, _, _ = release
    target = install / path
    if defect in ("missing", "symlink", "directory"):
        target.unlink()
        if defect == "symlink":
            target.symlink_to(ROOT / path)
        if defect == "directory":
            target.mkdir()
    else:
        target.chmod(0o600 if defect == "mode" else 0o1644)
    # The executing verifier is checked before installation structure.
    expected = "guard_release_verifier_unverified" if path == V and defect in (
        "missing", "symlink", "directory") else "guard_release_install_invalid"
    result(v, capsys, expected)


def test_changed_verifier(release, capsys):
    v, _, install, _, _ = release
    (install / V).write_bytes(b"changed")
    result(v, capsys, "guard_release_verifier_unverified")


@pytest.mark.parametrize("defect", ["absent", "symlink", "directory", "swap"])
def test_authority_structure(release, capsys, monkeypatch, defect):
    v, _, _, authority, _ = release
    if defect == "swap":
        original = v.objects
        def swapped(anchor):
            data = original(anchor)
            authority.write_bytes(authority.read_bytes() + b" ")
            return data
        monkeypatch.setattr(v, "objects", swapped)
    else:
        authority.unlink()
        if defect == "symlink":
            authority.symlink_to(ROOT / M)
        if defect == "directory":
            authority.mkdir()
    result(v, capsys, "guard_release_anchor_unverified")


@pytest.mark.parametrize("key,value", [
    ("schema", "other"), ("provider_commit", "A" * 40),
    ("manifest_sha256", "g" * 64), ("verifier_sha256", False),
    ("source_root", "relative"), ("install_root", "/wrong"),
    ("source_root", "/a//b"), ("source_root", "/a/../b"),
    ("source_root", "/a/./b"), ("source_root", "/a/"),
])
def test_anchor_grammar(release, capsys, key, value):
    v, _, _, authority, anchor = release
    anchor[key] = value
    authority.write_text(json.dumps(anchor))
    result(v, capsys, "guard_release_anchor_unverified")


@pytest.mark.parametrize("document", [b"\xef\xbb\xbf{}", b"{} {}", b"{\"a\":NaN}",
    b"{\"a\":Infinity}", b"{\"a\":1,\"\\u0061\":2}", b"[]", b"\xff", b" " * 16385])
def test_json_grammar(document):
    v = load()
    with pytest.raises(ValueError):
        v.document(document)


@pytest.mark.parametrize("key,value", [("version", True), ("version", 1.0),
    ("version", 2), ("extra", 1), ("artifacts", []), ("artifacts", {})])
def test_manifest_top_level(key, value):
    v = load()
    manifest = json.loads((ROOT / M).read_bytes())
    manifest[key] = value
    with pytest.raises(ValueError):
        v.manifest(json.dumps(manifest).encode())


@pytest.mark.parametrize("role", ["module", "policy"])
@pytest.mark.parametrize("key,value", [("path", "elsewhere"), ("mode", "0600"),
    ("sha256", "A" * 64), ("extra", 1), ("sha256", 1)])
def test_manifest_roles(role, key, value):
    v = load()
    manifest = json.loads((ROOT / M).read_bytes())
    manifest["artifacts"][role][key] = value
    with pytest.raises(ValueError):
        v.manifest(json.dumps(manifest).encode())


@pytest.mark.parametrize("key", ["manifest_sha256", "verifier_sha256"])
def test_anchor_digest(release, capsys, key):
    v, _, _, authority, anchor = release
    anchor[key] = "0" * 64
    authority.write_text(json.dumps(anchor))
    result(v, capsys, "guard_release_object_unverified" if key == "manifest_sha256"
           else "guard_release_verifier_unverified")


def test_internal_error(release, monkeypatch, capsys):
    v, *_ = release
    def broken():
        raise RuntimeError("private diagnostic")
    monkeypatch.setattr(v, "verify", broken)
    result(v, capsys, "guard_release_internal_error")


@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.parametrize("defect", ["owner", "group_write", "world_write",
                                    "caller_write", "acl", "acl_unavailable"])
def test_authority_metadata(monkeypatch, directory, defect):
    from types import SimpleNamespace
    import stat
    v = load()
    mode = (stat.S_IFDIR | 0o755) if directory else (stat.S_IFREG | 0o644)
    info = SimpleNamespace(st_uid=0, st_gid=0, st_mode=mode)
    if defect == "owner":
        info.st_uid = 123
    if defect == "group_write":
        info.st_mode |= 0o020
    if defect == "world_write":
        info.st_mode |= 0o002
    monkeypatch.setattr(v.os, "fstat", lambda fd: info)
    monkeypatch.setattr(v.os, "geteuid", lambda: 0 if defect == "caller_write" else 501)
    monkeypatch.setattr(v.os, "getegid", lambda: 501)
    monkeypatch.setattr(v.os, "getgroups", lambda: [501])
    def acl(fd):
        if defect == "acl":
            raise ValueError("extended ACL")
        if defect == "acl_unavailable":
            raise OSError("ACL unavailable")
    monkeypatch.setattr(v, "no_acl", acl)
    with pytest.raises((ValueError, OSError)):
        v.trusted_metadata(99, directory)


@pytest.mark.parametrize("path", [V, M, A, E])
@pytest.mark.parametrize("defect", ["missing", "symlink", "file"])
def test_installed_parent(release, capsys, path, defect):
    v, _, install, _, _ = release
    parent = (install / path).parent
    saved = parent.with_name(parent.name + "-saved")
    parent.rename(saved)
    if defect == "symlink":
        parent.symlink_to(saved, target_is_directory=True)
    if defect == "file":
        parent.write_bytes(b"not directory")
    result(v, capsys, "guard_release_verifier_unverified" if path != E
           else "guard_release_install_invalid")


@pytest.mark.parametrize("kind", ["commit", "tree", "blob"])
@pytest.mark.parametrize("defect", ["missing", "corrupt"])
def test_object_integrity(release, capsys, kind, defect):
    import zlib
    v, source, _, _, anchor = release
    oid = anchor["provider_commit"]
    if kind != "commit":
        commit = v.raw_object(str(source), oid, "commit")
        oid = commit.split(b"\n", 1)[0][5:].decode()
    if kind == "blob":
        for name in V.encode().split(b"/"):
            _, oid = v.tree_entries(v.raw_object(str(source), oid, "tree"))[name]
    target = source / ".git/objects" / oid[:2] / oid[2:]
    if defect == "missing":
        target.unlink()
    else:
        target.chmod(0o644)
        target.write_bytes(zlib.compress(kind.encode() + b" 5\0wrong"))
    result(v, capsys, "guard_release_object_unverified")


@pytest.mark.parametrize("role", ["module", "policy"])
def test_committed_payload_digest(release, capsys, monkeypatch, role):
    v, *_ = release
    original = v.objects
    def altered(anchor):
        blobs = original(anchor)
        blobs[v.ROLES[role][0]] = b"changed committed payload"
        return blobs
    monkeypatch.setattr(v, "objects", altered)
    result(v, capsys, "guard_release_object_unverified")


def test_committed_verifier_binding(release, monkeypatch, capsys):
    v, *_ = release
    original = v.objects
    def altered(anchor):
        blobs = original(anchor)
        blobs[V] = b"other committed verifier"
        return blobs
    monkeypatch.setattr(v, "objects", altered)
    result(v, capsys, "guard_release_object_unverified")


@pytest.mark.parametrize("data", [
    b'{"version":1,"version":1,"artifacts":{}}',
    b'{"version":1,"artifacts":{"module":{},"module":{},"policy":{}}}',
    b'{"version":1,"artifacts":{"module":{"path":1,"path":2},"policy":{}}}',
    b'{"version":1}', b'{"version":1,"artifacts":{"module":{},"policy":{}}}',
])
def test_manifest_nested_grammar(data):
    v = load()
    with pytest.raises(ValueError):
        v.manifest(data)


@pytest.mark.parametrize("defect", ["duplicate", "extra", "missing", "bom", "trailing",
                                    "size", "nan", "array", "utf8"])
def test_authority_document(release, capsys, defect):
    v, _, _, authority, anchor = release
    data = json.dumps(anchor).encode()
    if defect == "duplicate":
        data = data[:-1] + b',"schema":"guard-release/v1"}'
    elif defect == "extra":
        data = data[:-1] + b',"extra":1}'
    elif defect == "missing":
        del anchor["schema"]
        data = json.dumps(anchor).encode()
    elif defect == "bom":
        data = b"\xef\xbb\xbf" + data
    elif defect == "trailing":
        data += b"{}"
    elif defect == "size":
        data += b" " * 16385
    elif defect == "nan":
        data = data.replace(b'"guard-release/v1"', b"NaN")
    elif defect == "array":
        data = b"[]"
    elif defect == "utf8":
        data = b"\xff"
    authority.write_bytes(data)
    result(v, capsys, "guard_release_anchor_unverified")


def test_authenticated_manifest_invalid(release, monkeypatch, capsys):
    v, _, install, authority, anchor = release
    original = v.objects
    invalid = b'{"version":true,"artifacts":{}}'
    anchor["manifest_sha256"] = v.digest(invalid)
    authority.write_text(json.dumps(anchor))
    def altered(value):
        blobs = original(value)
        blobs[M] = invalid
        return blobs
    monkeypatch.setattr(v, "objects", altered)
    result(v, capsys, "guard_release_manifest_invalid")


@pytest.mark.parametrize("path", [V, M, A, E])
def test_installed_swap(release, monkeypatch, capsys, path):
    v, _, install, _, _ = release
    original = v.Snapshot.check
    changed = False
    def racing(snapshot):
        nonlocal changed
        if not changed and any(name == path.rsplit("/", 1)[1]
                               for _, _, name, _ in snapshot.entries):
            # Do not race the pre-object executing-buffer read.
            if any(name == "release-manifest.json" for _, _, name, _ in snapshot.entries):
                changed = True
                target = install / path
                replacement = target.with_name(target.name + ".new")
                replacement.write_bytes(target.read_bytes())
                replacement.chmod(target.stat().st_mode & 0o7777)
                replacement.replace(target)
        return original(snapshot)
    monkeypatch.setattr(v.Snapshot, "check", racing)
    result(v, capsys, "guard_release_install_invalid")


def test_git_subprocess_policy(release, monkeypatch, capsys):
    v, _, _, _, _ = release
    monkeypatch.setenv("GIT_DIR", "/not-the-source")
    monkeypatch.setenv("GIT_WORK_TREE", "/not-the-source")
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", "/not-the-source")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.repositoryformatversion")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "99")
    original = v.subprocess.Popen
    calls = []
    def checked(command, **kwargs):
        calls.append(command)
        env = kwargs["env"]
        assert not any(key in env for key in ("GIT_DIR", "GIT_WORK_TREE",
                                              "GIT_OBJECT_DIRECTORY", "GIT_CONFIG_COUNT",
                                              "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"))
        assert env["GIT_NO_REPLACE_OBJECTS"] == "1"
        assert env["GIT_NO_LAZY_FETCH"] == "1"
        assert env["GIT_CONFIG_GLOBAL"] == env["GIT_CONFIG_SYSTEM"] == "/dev/null"
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"
        assert "--no-replace-objects" in command
        assert "protocol.allow=never" in command
        return original(command, **kwargs)
    monkeypatch.setattr(v.subprocess, "Popen", checked)
    result(v, capsys, "guard_release_verified")
    assert calls


@pytest.mark.parametrize("mode", [b"100755", b"120000", b"160000", b"40000"])
def test_leaf_git_mode(release, monkeypatch, capsys, mode):
    v, *_ = release
    original = v.tree_entries
    def altered(data):
        entries = original(data)
        if b"verify_release.py" in entries:
            _, oid = entries[b"verify_release.py"]
            entries[b"verify_release.py"] = (mode, oid)
        return entries
    monkeypatch.setattr(v, "tree_entries", altered)
    result(v, capsys, "guard_release_object_unverified")


@pytest.mark.parametrize("mode", [b"100644", b"120000", b"160000"])
def test_directory_git_mode(release, monkeypatch, capsys, mode):
    v, *_ = release
    original = v.tree_entries
    def altered(data):
        entries = original(data)
        if b"plugins" in entries:
            _, oid = entries[b"plugins"]
            entries[b"plugins"] = (mode, oid)
        return entries
    monkeypatch.setattr(v, "tree_entries", altered)
    result(v, capsys, "guard_release_object_unverified")


@pytest.mark.parametrize("path", [V, M])
def test_package_candidate_rejects_uncommitted(tmp_path, monkeypatch, path):
    import test_omp_destructive_guard as package
    class Entry:
        def __truediv__(self, relative):
            if relative == path:
                return (tmp_path / "candidate")
            return ROOT / relative
        def __str__(self):
            return str(ROOT)
    target = tmp_path / "candidate"
    target.write_bytes(b"uncommitted")
    monkeypatch.setattr(package, "ROOT", Entry())
    with pytest.raises(pytest.fail.Exception, match="package_candidate_uncommitted: " + path):
        package.committed_package(tmp_path, GIT_ENV)


@pytest.mark.parametrize("kind", ["commit", "tree", "blob"])
def test_raw_object_rehash(release, kind):
    import zlib
    v, source, *_ = release
    oid = "1" * 40
    target = source / ".git/objects" / oid[:2] / oid[2:]
    target.parent.mkdir(exist_ok=True)
    payload = b"independent hash evidence"
    target.write_bytes(zlib.compress(kind.encode() + b" " +
                                    str(len(payload)).encode() + b"\0" + payload))
    with pytest.raises(ValueError, match="hash"):
        v.raw_object(str(source), oid, kind)


@pytest.mark.parametrize("kind,limit", [("commit", 1024 * 1024),
                                      ("tree", 16 * 1024 * 1024),
                                      ("blob", 16 * 1024 * 1024)])
def test_object_size(release, kind, limit):
    import hashlib
    import zlib
    v, source, *_ = release
    payload = b"x" * (limit + 1)
    raw = kind.encode() + b" " + str(len(payload)).encode() + b"\0" + payload
    oid = hashlib.sha1(raw).hexdigest()
    target = source / ".git/objects" / oid[:2] / oid[2:]
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(zlib.compress(raw))
    with pytest.raises(ValueError, match="size"):
        v.raw_object(str(source), oid, kind)


def test_object_deadline(release, monkeypatch):
    v, source, _, _, anchor = release
    original = v.selectors.DefaultSelector
    class Expired:
        def __enter__(self):
            self.selector = original()
            return self
        def __exit__(self, *args):
            self.selector.close()
        def register(self, *args):
            return self.selector.register(*args)
        def select(self, timeout):
            assert 0 < timeout <= 10
            return []
    monkeypatch.setattr(v.selectors, "DefaultSelector", Expired)
    with pytest.raises(ValueError, match="deadline"):
        v.raw_object(str(source), anchor["provider_commit"], "commit")


def test_acl_inspection(tmp_path):
    import os
    v = load()
    path = tmp_path / "regular"
    path.write_bytes(b"fixture")
    fd = os.open(path, os.O_RDONLY)
    try:
        v.no_acl(fd)
    finally:
        os.close(fd)


@pytest.mark.parametrize("role", ["module", "policy"])
@pytest.mark.parametrize("key", ["path", "mode", "sha256"])
def test_manifest_missing_role_key(role, key):
    v = load()
    value = json.loads((ROOT / M).read_bytes())
    del value["artifacts"][role][key]
    with pytest.raises(ValueError):
        v.manifest(json.dumps(value).encode())


@pytest.mark.parametrize("key", ["schema", "provider_commit", "manifest_sha256",
                                 "verifier_sha256", "source_root", "install_root"])
@pytest.mark.parametrize("value", [None, True, 1, [], {}])
def test_anchor_wrong_types(release, capsys, key, value):
    v, _, _, authority, anchor = release
    anchor[key] = value
    authority.write_text(json.dumps(anchor))
    result(v, capsys, "guard_release_anchor_unverified")


@pytest.mark.parametrize("path", [V, M])
def test_archive_comparison(tmp_path, monkeypatch, path):
    import test_omp_destructive_guard as package
    original = package.subprocess.run
    def extract(args, **kwargs):
        done = original(args, **kwargs)
        if args[0] == "tar":
            (tmp_path / "package" / path).write_bytes(b"wrong archive")
        return done
    monkeypatch.setattr(package.subprocess, "run", extract)
    with pytest.raises(AssertionError, match="package blob mismatch: " + path):
        package.committed_package(tmp_path, GIT_ENV)


def test_manifest_whitespace(release, monkeypatch, capsys):
    v, _, install, authority, anchor = release
    original = v.objects
    data = json.dumps(json.loads((ROOT / M).read_bytes()), sort_keys=True, indent=4).encode()
    anchor["manifest_sha256"] = v.digest(data)
    authority.write_text(json.dumps(anchor))
    (install / M).write_bytes(data)
    def reordered(value):
        blobs = original(value)
        blobs[M] = data
        return blobs
    monkeypatch.setattr(v, "objects", reordered)
    result(v, capsys, "guard_release_verified")


@pytest.mark.parametrize("path", [M])
def test_installed_metadata_bytes(release, capsys, path):
    v, _, install, _, _ = release
    (install / path).write_bytes(b"changed")
    result(v, capsys, "guard_release_install_invalid")


def test_executing_location(release, monkeypatch, capsys):
    v, *_ = release
    monkeypatch.setattr(v, "__file__", str(ROOT / V))
    result(v, capsys, "guard_release_install_invalid")


def test_nested_authority(release, capsys):
    v, _, _, authority, _ = release
    authority.write_bytes(b'{"extra":' + b"[" * 1100 + b"0" + b"]" * 1100 + b"}")
    result(v, capsys, "guard_release_anchor_unverified")


@pytest.mark.parametrize("case", ["absent", "empty", "extended", "unavailable", "unreadable"])
def test_darwin_acl(monkeypatch, case):
    import ctypes
    import errno
    from types import SimpleNamespace
    v = load()
    monkeypatch.setattr(v.sys, "platform", "darwin")
    text = ctypes.create_string_buffer(b"!#acl 1\n" if case == "empty" else b"!#acl 1\nuser:entry\n")
    def get(fd, kind):
        assert kind == 0x100
        ctypes.set_errno(errno.ENOENT if case == "absent" else errno.ENOTSUP)
        return 123 if case in ("empty", "extended", "unreadable") else None
    def to_text(acl, length):
        length._obj.value = len(text.value)
        return None if case == "unreadable" else ctypes.addressof(text)
    libc = SimpleNamespace(acl_get_fd_np=get, acl_to_text=to_text, acl_free=lambda acl: 0)
    monkeypatch.setattr(v.ctypes, "CDLL", lambda *args, **kwargs: libc)
    if case in ("absent", "empty"):
        v.no_acl(99)
    else:
        with pytest.raises(ValueError):
            v.no_acl(99)


@pytest.mark.parametrize("case", ["empty", "access", "default", "unavailable"])
def test_linux_acl(monkeypatch, case):
    v = load()
    monkeypatch.setattr(v.sys, "platform", "linux")
    def attrs(fd):
        if case == "unavailable":
            raise OSError("ACL inspection unavailable")
        return [] if case == "empty" else ["system.posix_acl_" + case]
    monkeypatch.setattr(v.os, "listxattr", attrs, raising=False)
    if case == "empty":
        v.no_acl(99)
    else:
        with pytest.raises((ValueError, OSError)):
            v.no_acl(99)


def test_acl_api_missing(monkeypatch):
    v = load()
    monkeypatch.setattr(v.sys, "platform", "linux")
    monkeypatch.delattr(v.os, "listxattr", raising=False)
    with pytest.raises(ValueError):
        v.no_acl(99)


def test_acl_platform_unsupported(monkeypatch):
    v = load()
    monkeypatch.setattr(v.sys, "platform", "unsupported")
    with pytest.raises(ValueError):
        v.no_acl(99)
