"""Offline consistency proof for one externally approved OMP guard release.

No provisioning, payload execution, repair, network, or launch-readiness claim.
The caller must independently authenticate these bytes before executing them.
"""
import ctypes
import errno
import hashlib
import json
import os
import re
import selectors
import stat
import subprocess
import sys
import time

AUTHORITY = "/Library/Application Support/harness-core/guard-release.json"
BASE = "plugins/rails/adapters/omp/"
VERIFIER = BASE + "verify_release.py"
MANIFEST = BASE + "release-manifest.json"
ROLES = {
    "module": (BASE + "destructive-command-guard.mjs", "0644"),
    "policy": ("plugins/rails/hooks/destructive-command-guard.sh", "0755"),
}
HEX40 = re.compile(r"[0-9a-f]{40}\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
JSON_LIMIT = 16384
OBJECT_LIMIT = 16 * 1024 * 1024


class Refusal(Exception):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def exact(value, keys):
    if type(value) is not dict or value.keys() != set(keys):
        raise ValueError("keys")


def document(data):
    if len(data) > JSON_LIMIT:
        raise ValueError("size")
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError("duplicate")
            value[key] = item
        return value
    def constant(_):
        raise ValueError("constant")
    value = json.loads(data.decode("utf-8"), object_pairs_hook=pairs,
                       parse_constant=constant)
    if type(value) is not dict:
        raise ValueError("object")
    return value


def hex_string(value, pattern):
    return type(value) is str and pattern.fullmatch(value) is not None


def canonical(path):
    return (type(path) is str and path.startswith("/") and "\0" not in path
            and path != "/" and all(part not in ("", ".", "..")
                                     for part in path.split("/")[1:]))


def anchor(data):
    value = document(data)
    exact(value, ("schema", "provider_commit", "manifest_sha256", "verifier_sha256",
                  "source_root", "install_root"))
    if value["schema"] != "guard-release/v1":
        raise ValueError("schema")
    if not hex_string(value["provider_commit"], HEX40):
        raise ValueError("commit")
    for key in ("manifest_sha256", "verifier_sha256"):
        if not hex_string(value[key], HEX64):
            raise ValueError("digest")
    for key in ("source_root", "install_root"):
        if not canonical(value[key]):
            raise ValueError("root")
    if value["install_root"].rsplit("/", 1)[1] != value["provider_commit"]:
        raise ValueError("install basename")
    return value


def manifest(data):
    value = document(data)
    exact(value, ("version", "artifacts"))
    if type(value["version"]) is not int or value["version"] != 1:
        raise ValueError("version")
    exact(value["artifacts"], ROLES)
    for role, (path, mode) in ROLES.items():
        entry = value["artifacts"][role]
        exact(entry, ("path", "mode", "sha256"))
        if entry["path"] != path or entry["mode"] != mode:
            raise ValueError("path or mode")
        if not hex_string(entry["sha256"], HEX64):
            raise ValueError("digest")
    return value["artifacts"]


def no_acl(fd):
    if sys.platform == "darwin":
        libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        libc.acl_get_fd_np.argtypes = [ctypes.c_int, ctypes.c_int]
        libc.acl_get_fd_np.restype = ctypes.c_void_p
        libc.acl_to_text.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ssize_t)]
        libc.acl_to_text.restype = ctypes.c_void_p
        libc.acl_free.argtypes = [ctypes.c_void_p]
        ctypes.set_errno(0)
        acl = libc.acl_get_fd_np(fd, 0x100)  # ACL_TYPE_EXTENDED, descriptor-bound
        if not acl:
            # Darwin's descriptor ACL API uses ENOENT for no extended ACL.
            # No pathname is being resolved here: the fd is already open.
            if ctypes.get_errno() == errno.ENOENT:
                return
            raise ValueError("ACL unavailable")
        text = None
        try:
            length = ctypes.c_ssize_t()
            text = libc.acl_to_text(acl, ctypes.byref(length))
            if not text or ctypes.string_at(text, length.value) != b"!#acl 1\n":
                raise ValueError("extended or unsupported ACL")
        finally:
            if text:
                libc.acl_free(text)
            libc.acl_free(acl)
    elif sys.platform.startswith("linux"):
        inspect = getattr(os, "listxattr", None)
        if inspect is None:
            raise ValueError("ACL unavailable")
        if any(name in ("system.posix_acl_access", "system.posix_acl_default")
               for name in inspect(fd)):
            raise ValueError("extended ACL")
    else:
        raise ValueError("ACL unsupported")


def trusted_metadata(fd, directory):
    info = os.fstat(fd)
    if info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("authority ownership or write mode")
    # Extended ACLs are rejected, so mode bits completely describe non-root
    # discretionary access. Root can write regardless of the mode bits.
    groups = set(os.getgroups()) | {os.getegid()}
    writable = (os.geteuid() == 0 or
                (info.st_mode & (0o200 if info.st_uid == os.geteuid() else
                                 0o020 if info.st_gid in groups else 0o002)))
    if writable:
        raise ValueError("effective caller write access")
    no_acl(fd)


def metadata(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


class Snapshot:
    """Keep every opened descriptor and its parent entry until the final check."""
    def __init__(self, trusted=False):
        self.entries = []
        self.trusted = trusted

    def close(self):
        for fd, _, _, _ in reversed(self.entries):
            os.close(fd)
        self.entries.clear()

    def open(self, path, directory=False):
        if not canonical(path):
            raise ValueError("path")
        parent = None
        for index, name in enumerate(["/"] + path.split("/")[1:]):
            is_dir = index < len(path.split("/")) - 1 or directory
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
            if is_dir:
                flags |= os.O_DIRECTORY
            fd = os.open(name, flags, dir_fd=parent)
            try:
                info = os.fstat(fd)
                if not (stat.S_ISDIR(info.st_mode) if is_dir else stat.S_ISREG(info.st_mode)):
                    raise ValueError("file type")
                if self.trusted:
                    trusted_metadata(fd, is_dir)
            except BaseException:
                os.close(fd)
                raise
            self.entries.append((fd, parent, name, metadata(info)))
            parent = fd
        return parent

    def read(self, path, limit, mode=None):
        fd = self.open(path)
        info = os.fstat(fd)
        if mode is not None and stat.S_IMODE(info.st_mode) != mode:
            raise ValueError("mode")
        if info.st_size > limit:
            raise ValueError("size")
        data = bytearray()
        deadline = time.monotonic() + 10
        while True:
            if time.monotonic() >= deadline:
                raise ValueError("read deadline")
            chunk = os.read(fd, min(65536, limit + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError("size")
        self.check()
        return bytes(data)

    def check(self):
        for fd, parent, name, before in self.entries:
            if metadata(os.fstat(fd)) != before or metadata(os.stat(
                    name, dir_fd=parent, follow_symlinks=False)) != before:
                raise ValueError("changed input")
            if self.trusted:
                trusted_metadata(fd, stat.S_ISDIR(before[2]))


def git_environment():
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_SYSTEM="/dev/null",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_NO_REPLACE_OBJECTS="1",
               GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0",
               GIT_OPTIONAL_LOCKS="0")
    return env


def raw_object(source, oid, kind):
    if not hex_string(oid, HEX40):
        raise ValueError("object id")
    limit = 1024 * 1024 if kind == "commit" else OBJECT_LIMIT
    command = ["/usr/bin/git", "--no-replace-objects", "-C", source,
               "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
               "-c", "protocol.allow=never", "cat-file", kind, oid]
    # Drain only bounded stdout; stderr is deliberately not exposed or buffered.
    with subprocess.Popen(command, env=git_environment(), stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        data = bytearray()
        deadline = time.monotonic() + 10
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise ValueError("object deadline")
                    chunk = os.read(child.stdout.fileno(), min(65536, limit + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > limit:
                        raise ValueError("object size")
            if child.wait(timeout=max(0.001, deadline - time.monotonic())) != 0:
                raise ValueError("object unavailable")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    data = bytes(data)
    header = kind.encode() + b" " + str(len(data)).encode() + b"\0"
    if hashlib.sha1(header + data).hexdigest() != oid:
        raise ValueError("object hash")
    return data


def tree_entries(data):
    entries = {}
    offset = 0
    while offset < len(data):
        end = data.index(b"\0", offset)
        mode, name = data[offset:end].split(b" ", 1)
        oid = data[end + 1:end + 21]
        if (len(oid) != 20 or not name or b"/" in name or name in (b".", b"..")
                or name in entries):
            raise ValueError("tree grammar")
        entries[name] = (mode, oid.hex())
        offset = end + 21
    return entries


def objects(value):
    source = value["source_root"]
    with_source = Snapshot()
    try:
        with_source.open(source, directory=True)
        commit = raw_object(source, value["provider_commit"], "commit")
        line = commit.split(b"\n", 1)[0]
        if not line.startswith(b"tree ") or not HEX40.fullmatch(line[5:].decode("ascii")):
            raise ValueError("commit tree")
        tree = line[5:].decode("ascii")
        cache = {}
        blobs = {}
        for path in (VERIFIER, MANIFEST, *(entry[0] for entry in ROLES.values())):
            current = tree
            parts = path.encode().split(b"/")
            for index, name in enumerate(parts):
                if current not in cache:
                    cache[current] = tree_entries(raw_object(source, current, "tree"))
                mode, oid = cache[current][name]
                if index < len(parts) - 1:
                    if mode != b"40000":
                        raise ValueError("tree directory mode")
                    current = oid
                else:
                    if mode != b"100644":
                        raise ValueError("tree leaf mode")
                    blobs[path] = raw_object(source, oid, "blob")
        with_source.check()
        return blobs
    finally:
        with_source.close()


def stage(name, function, *args):
    try:
        return function(*args)
    except (OSError, ValueError, KeyError, RecursionError, subprocess.SubprocessError) as error:
        raise Refusal(name) from error


def verify():
    authority = Snapshot(trusted=True)
    executing = Snapshot()
    installed = Snapshot()
    try:
        data = stage("guard_release_anchor_unverified", authority.read, AUTHORITY, JSON_LIMIT)
        value = stage("guard_release_anchor_unverified", anchor, data)
        verifier = stage("guard_release_verifier_unverified", executing.read,
                         os.path.abspath(__file__), OBJECT_LIMIT)
        if digest(verifier) != value["verifier_sha256"]:
            raise Refusal("guard_release_verifier_unverified")
        blobs = stage("guard_release_object_unverified", objects, value)
        if (blobs[VERIFIER] != verifier or
                digest(blobs[MANIFEST]) != value["manifest_sha256"]):
            raise Refusal("guard_release_object_unverified")
        entries = stage("guard_release_manifest_invalid", manifest, blobs[MANIFEST])
        for role, entry in entries.items():
            if digest(blobs[entry["path"]]) != entry["sha256"]:
                raise Refusal("guard_release_object_unverified")
        if os.path.abspath(__file__) != value["install_root"] + "/" + VERIFIER:
            raise Refusal("guard_release_install_invalid")
        for path, mode in ((VERIFIER, 0o644), (MANIFEST, 0o644),
                           *((entry["path"], int(entry["mode"], 8)) for entry in entries.values())):
            observed = stage("guard_release_install_invalid", installed.read,
                             value["install_root"] + "/" + path, OBJECT_LIMIT, mode)
            if observed != blobs[path]:
                raise Refusal("guard_release_artifact_drift" if path in
                              (entry[0] for entry in ROLES.values()) else
                              "guard_release_install_invalid")
        stage("guard_release_install_invalid", installed.check)
        stage("guard_release_verifier_unverified", executing.check)
        stage("guard_release_anchor_unverified", authority.check)
    finally:
        installed.close()
        executing.close()
        authority.close()


def main(arguments=None):
    arguments = sys.argv[1:] if arguments is None else arguments
    try:
        if arguments:
            raise Refusal("guard_release_request_invalid")
        verify()
    except Refusal as error:
        print(str(error), file=sys.stderr)
        return 2
    except Exception:
        print("guard_release_internal_error", file=sys.stderr)
        return 2
    print("guard_release_verified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
