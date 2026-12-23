"""The kinds of ignored file a registered cleanup removal allows, and nothing else.

A worktree removal named by this seat's cleanup row is accepted when every
ignored file is a Python cache or one of the rebuildable kinds the guard proves:
a ruff cache its own tag and file names prove, a top-level .mut folder whose
only file is its .gitignore, files below node_modules, dist, .astro or .next,
next-env.d.ts and *.tsbuildinfo.

Each case runs the real engine on one registered, clean worktree, then an engine
copy with the one rule the case is about made wrong. The copy must give the
other answer, so no case passes for a reason other than its own.
"""
from __future__ import annotations

import pytest

from test_destructive_guard_removal_detail import ACCEPTED, NO_TEMP_ROOTS, PLAIN, World, named, whole_command

EXCLUDED = ("node_modules\ndist\n.astro\n.next\nnode_modules.bak\nNode_Modules\nxdist\n.mut\n.venv\n.ruff_cache\n"
            ".ruff_cache2\nnext-env.d.ts*\nmy-next-env.d.ts\n*.tsbuildinfo*\n.env*\n.ENV*\n*.db*\n*.sqlite*\n*.SQLITE*\n")
FOLDERS = ["node_modules", "dist", ".astro", ".next"]
SIGNATURE = "Signature: 8a477f597d28d172789f06886806bc55"


@pytest.fixture
def world(tmp_path):
    made = World(tmp_path)
    (made.primary / ".git/info/exclude").write_text(EXCLUDED)
    return made


def files(*relatives, text="x\n"):
    def make(world):
        for relative in relatives:
            path = world.tree / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    return make


def links(relative):
    """RELATIVE is a link to a folder, or for a file name to a file, outside the tree."""
    def make(world):
        outside = world.base / "outside"
        outside.mkdir()
        (outside / "file").write_text("kept\n")
        path = world.tree / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(outside if path.name in FOLDERS else outside / "file")
    return make


def unreadable(make, relative):
    """MAKE, then no permission left on RELATIVE."""
    def broken(world):
        make(world)
        (world.tree / relative).chmod(0)
        with pytest.raises(PermissionError):
            (world.tree / relative).read_bytes()
    return broken


def ruff(*extra, tag=SIGNATURE + "\n# a cache folder\n", folder="sub/.ruff_cache"):
    def make(world):
        files(f"{folder}/.gitignore", text="*\n")(world)
        files(f"{folder}/0.14.10/1234567890", *(f"{folder}/{name}" for name in extra))(world)
        if tag is not None:
            files(f"{folder}/CACHEDIR.TAG", text=tag)(world)
    return make


def mut(*extra, text="*\n"):
    def make(world):
        files(".mut/.gitignore", text=text)(world)
        files(*(f".mut/{name}" for name in extra))(world)
    return make


def both(*makes):
    def make(world):
        for one in makes:
            one(world)
    return make


# The engine's lines, and the edits that make one of them wrong.
BUILD_RULE = "  next if $parts =~ m{/(?:node_modules|dist|\\.astro|\\.next)/[^/]};\n"
NAME_RULE = "  next if $path =~ m{(?:(?:\\A|/)next-env\\.d\\.ts|\\.tsbuildinfo)\\z} && readable($path);\n"
RUFF_PATTERN = "/(?:CACHEDIR\\.TAG|\\.gitignore|[0-9]+\\.[0-9]+\\.[0-9]+/[0-9]+)\\z}"
RUFF_PROOF = "    next if $tagged{$folder} && readable($path);\n"
NO_RUFF = (RUFF_PROOF, "")
NO_TAG = (RUFF_PROOF, "    next if readable($path);\n")
MUT_PROOF = '    exit 3 unless $path eq ".mut/.gitignore" && regular($path) && first_bytes($path, 3) eq "*\\n";\n'
NO_MUT_PROOF = (MUT_PROOF, "")
NO_ENV_RULE = ("  exit 3 if $parts =~ m{/\\.env}i;\n", "")
DATABASE_RULE = "  exit 3 if $path =~ /\\.(?:db3?|sqlite3?|duckdb)(?:-(?:wal|shm|journal)|\\.wal)?\\z/i;\n"
NO_DATABASE_RULE = (DATABASE_RULE, "")
NO_DOT_WAL = (DATABASE_RULE, DATABASE_RULE.replace("|\\.wal", ""))
# A path of no kind reaches the Python-cache rule; this drops it instead.
NO_REST = ("  push @rest, $path;\n}\nprint", "}\nprint")
NO_NESTED_CHECK = ('  cleanup_nested_git_absent "$CLEANUP_GIT_WORK_TREE" || return 1\n', "")
NO_MARKER_CHECK = ('  cleanup_cache_markers_absent "$CLEANUP_GIT_WORK_TREE" "$mode" || return 1\n', "")
NO_COMPONENT_RULE = ("  exit 3 if $parts =~ m{/\\.{0,2}/};\n", "")
SIBLINGS = "\\( -iname objects -o -iname refs -o -iname commondir -o -iname gitdir \\)"
NO_SIBLINGS = (SIBLINGS, "-iname none")
BUILD_NAMES = "\\( -iname HEAD -o -iname packed-refs \\) \\( \"${build[@]}\" \\)"


def without(folder):
    names = "|".join(name.replace(".", "\\.") for name in FOLDERS if name != folder)
    return (BUILD_RULE, "  next if $parts =~ m{/(?:" + names + ")/[^/]};\n")


# ---------------------------------------------------------------------------
# Allowed: (make, edits that remove the kind)

ALLOWED = {
    **{f"files below {name}": (files(f"{name}/a/b.js", f"sub/{name}/c.js"), [without(name)]) for name in FOLDERS},
    "a ruff cache": (ruff(), [NO_RUFF]),
    "a ruff cache at the top": (ruff(folder=".ruff_cache"), [NO_RUFF]),
    "a .mut folder with only its .gitignore": (mut(), [(MUT_PROOF, "    exit 3;\n")]),
    "next-env.d.ts": (files("next-env.d.ts", "sub/next-env.d.ts"), [(NAME_RULE, NAME_RULE.replace("next-env", "none"))]),
    "a .tsbuildinfo": (files("tsconfig.tsbuildinfo", "sub/x.tsbuildinfo"),
                       [(NAME_RULE, NAME_RULE.replace("tsbuildinfo", "none"))]),
    "every kind beside a Python cache": (both(*(files(f"{name}/x") for name in FOLDERS), ruff(), mut(),
                                              files("next-env.d.ts", "a.tsbuildinfo", "sub/__pycache__/m.pyc")), [NO_RUFF]),
}


@pytest.mark.parametrize("case", ALLOWED)
def test_a_rebuildable_kind_is_allowed(case, world):
    make, edits = ALLOWED[case]
    make(world)
    assert world.policy() == ACCEPTED
    assert world.policy(world.engine(*edits)) == named("ignored_path"), "another rule allows it"


PLAIN_NAMES = files("node_modules/ajv/lib/refs/a.json", "node_modules/ajv/lib/objects/b.js", "dist/HEAD",
                    ".next/gitdir/x", ".astro/commondir")


def test_a_file_below_the_four_folders_is_never_read(world):
    """Its name is the whole proof, so one that cannot be read is allowed too."""
    unreadable(files("node_modules/a/index.js"), "node_modules/a/index.js")(world)
    assert world.policy() == ACCEPTED
    reads = world.engine((BUILD_RULE, BUILD_RULE.replace(";\n", " && readable($path);\n")))
    assert world.policy(reads) == named("ignored_path")


def test_an_empty_generated_file_is_allowed(world):
    files("next-env.d.ts", "a.tsbuildinfo", text="")(world)
    assert world.policy() == ACCEPTED
    by_size = world.engine(("defined first_bytes($_[0], 1) }", "first_bytes($_[0], 1) }"))
    assert world.policy(by_size) == named("ignored_path")


def test_a_wal_file_with_no_database_ending_before_it_is_allowed(world):
    files(".next/something.wal", ".next/db.wal")(world)
    assert world.policy() == ACCEPTED
    any_wal = world.engine((DATABASE_RULE, DATABASE_RULE.replace("|duckdb)", "|duckdb|wal)")))
    assert world.policy(any_wal) == named("ignored_path")


def test_package_folders_named_like_a_repository_part_are_allowed(world):
    PLAIN_NAMES(world)
    assert world.policy() == ACCEPTED
    by_name = world.engine((BUILD_NAMES, BUILD_NAMES.replace("packed-refs", "packed-refs -o -iname refs")))
    assert world.policy(by_name) == named("nested_repository")


# ---------------------------------------------------------------------------
# Refused: (make, name, edits that remove the rule)


def repository(*args):
    def make(world):
        folder = world.tree / "node_modules/store"
        folder.mkdir(parents=True)
        world.git(folder, "init", "-q", *args)
    return make


def tracked_head(world):
    """HEAD is tracked, so git's ignored listing never names it."""
    files("dist/store/HEAD", "dist/store/objects/pack/p")(world)
    world.git(world.tree, "add", "-f", "dist/store/HEAD")
    world.git(world.tree, "commit", "-qm", "head")


def empty_repository(world):
    """The siblings are empty folders, which no git listing shows."""
    files("node_modules/store/HEAD")(world)
    (world.tree / "node_modules/store/refs").mkdir()


def modified(world):
    (world.tree / "f.txt").write_text("changed\n")


BUILD = files("node_modules/a/index.js")
OTHER_NAMES = (NAME_RULE, "  next if $path =~ m{(?:next-env\\.d\\.ts|\\.tsbuildinfo)};\n")
ANY_NAME = (BUILD_RULE, "  next if $parts =~ m{(?:node_modules|dist)};\n")
UNTRACKED_RULE = '  [ -z "$CLEANUP_GIT_OUTPUT" ] || { name_failed_check untracked_file; return 1; }\n'
DATABASES = ["a.DB", "a.SQLITE3", "a.DuckDB-WAL", *(f"a.{ending}{companion}" for ending in ("db", "db3", "sqlite", "sqlite3", "duckdb")
                                                    for companion in ("", "-wal", "-shm", "-journal"))]
# DuckDB's own log: the whole file name, then .wal.
DOT_WALS = ["x.db.wal", "x.db3.wal", "x.sqlite.wal", "x.sqlite3.wal", "x.duckdb.wal", "x.DuckDB.WAL", "x.Db.Wal"]

REFUSED = {
    "a .env file": (files(".env"), "ignored_path", [NO_ENV_RULE, NO_REST]),
    "a .env file inside node_modules": (files("node_modules/a/.env"), "ignored_path", [NO_ENV_RULE]),
    "a .ENV.local folder inside dist": (files("dist/.ENV.local/x"), "ignored_path", [NO_ENV_RULE]),
    "a .env file inside a Python cache": (files("sub/__pycache__/.env"), "ignored_path", [NO_ENV_RULE]),
    "a data.db file": (files("data.db"), "ignored_path", [NO_DATABASE_RULE, NO_REST]),
    **{f"{name} inside .next": (files(f".next/{name}"), "ignored_path", [NO_DATABASE_RULE]) for name in DATABASES},
    **{f"{name} inside .next": (files(f".next/{name}"), "ignored_path", [NO_DOT_WAL]) for name in DOT_WALS},
    "a mutation copy": (mut("m1/f.txt"), "ignored_path", [NO_MUT_PROOF]),
    "a mutation copy holding only node_modules": (mut("m1/node_modules/a.js"), "ignored_path", [NO_MUT_PROOF]),
    "a mutation copy holding only a Python cache": (mut("m1/__pycache__/a.pyc"), "ignored_path", [NO_MUT_PROOF]),
    "a .mut folder below the top": (files("sub/.mut/.gitignore", text="*\n"), "ignored_path", [NO_MUT_PROOF]),
    "a .mut folder inside node_modules": (files("node_modules/.mut/x"), "ignored_path", [NO_MUT_PROOF]),
    "a .mut/.gitignore with more text": (mut(text="*\n!keep\n"), "ignored_path", [NO_MUT_PROOF]),
    "a .mut/.gitignore with no line end": (mut(text="*"), "ignored_path", [NO_MUT_PROOF]),
    "a .mut/.gitignore that is a link": (links(".mut/.gitignore"), "ignored_path", [NO_MUT_PROOF]),
    "a nested repository": (repository(), "nested_repository", [NO_NESTED_CHECK, NO_COMPONENT_RULE, NO_MARKER_CHECK]),
    "a bare repository": (repository("--bare"), "nested_repository", [NO_SIBLINGS]),
    "a bare repository with a tracked HEAD": (tracked_head, "nested_repository", [NO_SIBLINGS]),
    "a bare repository of empty folders": (empty_repository, "nested_repository", [NO_SIBLINGS]),
    **{f"HEAD beside {name} alone": (files("dist/s/HEAD", f"dist/s/{name}"), "nested_repository",
                                     [(SIBLINGS, SIBLINGS.replace(f"-iname {name}", "-iname none"))])
       for name in ("objects", "refs", "commondir", "gitdir")},
    **{f"HEAD beside {name} in other letters": (files("dist/s/HEAD", f"dist/s/{name}"), "nested_repository",
                                                [(SIBLINGS, SIBLINGS.replace(f"-iname {name.lower()}", f"-name {name.lower()}"))])
       for name in ("Objects", "REFS", "CommonDir", "gitDir")},
    **{f"a bare repository in a nested {name}": (files(f"sub/{name}/s/HEAD", f"sub/{name}/s/objects/x"), "nested_repository",
                                                 [(f' -o -path "$target/*/{name}/*"', "")]) for name in FOLDERS},
    "a packed-refs file": (files(".astro/s/packed-refs"), "nested_repository",
                           [(BUILD_NAMES, BUILD_NAMES.replace(" -o -iname packed-refs", ""))]),
    "a plain refs folder in a Python cache below node_modules": (
        files("node_modules/gyp/__pycache__/refs/x"), "nested_repository", [NO_MARKER_CHECK]),
    "an untracked file": (both(BUILD, files("note.txt")), "untracked_file", [(UNTRACKED_RULE, "")]),
    "a modified tracked file": (both(BUILD, modified), "tracked_change",
                                [("  cleanup_tracked_files_match_index || return 1\n", "")]),
    "a ruff cache with no tag": (ruff(tag=None), "ignored_path", [NO_TAG]),
    "a ruff cache with another tag": (ruff(tag="Signature: 0\n"), "ignored_path", [NO_TAG]),
    "a ruff cache signed on its second line": (ruff(tag="\n" + SIGNATURE + "\n"), "ignored_path", [NO_TAG]),
    "a ruff cache whose tag is a link": (both(ruff(tag=None), links("sub/.ruff_cache/CACHEDIR.TAG")), "ignored_path",
                                         [(RUFF_PROOF, "    next;\n")]),
    "a ruff cache holding a link": (both(ruff(), links("sub/.ruff_cache/0.14.10/42")), "ignored_path",
                                    [(RUFF_PROOF, "    next if $tagged{$folder};\n")]),
    **{f"a ruff cache with an extra {name}": (ruff(name), "ignored_path", [(RUFF_PATTERN, "/}")])
       for name in ("notes.txt", "0.14.10/notes", "0.14.10/12/34", "0.14/12", "content/12")},
    "a tagged folder of another name": (ruff(folder=".ruff_cache2"), "ignored_path",
                                        [("\\.ruff_cache)/", "\\.ruff_cache2?)/")]),
    **{f"a folder named {name}": (files(f"{name}/a.js"), "ignored_path", [ANY_NAME]) for name in ("node_modules.bak", "xdist")},
    "a folder named Node_Modules": (files("Node_Modules/a.js"), "ignored_path",
                                    [(BUILD_RULE, BUILD_RULE.replace("};", "}i;"))]),
    **{f"a link named {name}": (links(name), "ignored_path", [(BUILD_RULE, BUILD_RULE.replace("[^/]", ""))]) for name in FOLDERS},
    "a file named dist": (files("dist"), "ignored_path", [(BUILD_RULE, BUILD_RULE.replace("[^/]", ""))]),
    "a link named next-env.d.ts": (links("next-env.d.ts"), "ignored_path",
                                   [(NAME_RULE, NAME_RULE.replace(" && readable($path)", ""))]),
    "a link named a.tsbuildinfo": (links("a.tsbuildinfo"), "ignored_path",
                                   [(NAME_RULE, NAME_RULE.replace(" && readable($path)", ""))]),
    **{f"a file named {name}": (files(name), "ignored_path", [OTHER_NAMES])
       for name in ("my-next-env.d.ts", "next-env.d.ts.bak", "a.tsbuildinfo.old")},
    "a ruff cache file that cannot be read": (unreadable(ruff(), "sub/.ruff_cache/0.14.10/1234567890"), "ignored_path",
                                              [(RUFF_PROOF, RUFF_PROOF.replace("readable", "regular"))]),
    **{f"a {name} that cannot be read": (unreadable(files(name), name), "ignored_path",
                                         [(NAME_RULE, NAME_RULE.replace("readable", "regular"))])
       for name in ("next-env.d.ts", "a.tsbuildinfo")},
    "a virtual environment": (files(".venv/pyvenv.cfg"), "ignored_path", [NO_REST]),
    "a name git quotes inside node_modules": (files("node_modules/caf\u00e9.js"), "unnamed",
                                              [('  if ($path =~ /\\A"/) { push @rest, $path; next }\n', '  next if $path =~ /\\A"/;\n')]),
}


@pytest.mark.parametrize("case", REFUSED)
def test_every_other_ignored_file_refuses(case, world):
    make, name, edits = REFUSED[case]
    make(world)
    assert world.policy() == named(name)
    assert world.policy(world.engine(*edits)) == ACCEPTED, "another rule refuses it"


# ---------------------------------------------------------------------------
# A check that cannot finish refuses: (the fault, the edit that ignores it)

FAULTS = {
    "the kinds program fails": (
        ("my $tree = shift @ARGV;\n", "exit 7;\n"),
        ('  [ "$status" -ne 3 ] || name_failed_check ignored_path\n  [ "$status" -eq 0 ]\n', "")),
    "git's ignored listing fails": (
        ("  cleanup_git ls-files --others --ignored --exclude-standard || return 1\n",
         "  cleanup_git rev-parse --verify --quiet refs/none || return 1\n"),
        ("refs/none || return 1\n", "refs/none\n")),
    "the walk fails": (
        ('  found="$(/usr/bin/find -P "$target" -mindepth 2 \\\n', '  found="$(/usr/bin/find -P "$target/absent" -mindepth 2 \\\n'),
        ('  [ "$status" -eq 0 ] || return 1\n  CLEANUP_MARKERS="$found"\n', '  CLEANUP_MARKERS="$found"\n')),
    "the listing beside a HEAD fails": (
        ('find -P "${entry%/*}" -mindepth 1', 'find -P "${entry%/*}/absent" -mindepth 1'),
        ('      -print 2>/dev/null)" || return 1\n', '      -print 2>/dev/null)"\n')),
}


@pytest.mark.parametrize("fault", FAULTS)
def test_a_check_that_cannot_finish_refuses(fault, world):
    both(BUILD, files("dist/HEAD"))(world)
    broken, ignored = FAULTS[fault]
    assert world.policy() == ACCEPTED
    failing = world.engine(broken)
    assert world.policy(failing) == named("unnamed")
    assert world.policy(world.engine(ignored, source=failing)) == ACCEPTED, "the fault does not reach the guarded line"


# ---------------------------------------------------------------------------
# Only the registered cleanup removal reads the kinds

ROW_RULE = ('  cleanup_registry_worktree_row "$repo" "$target" 1 || { name_registry_refusal "$?" "$repo" "$target"; return 1; }\n', "")


def other_seat(world):
    world.seat = "seat-other"


def unregistered(world):
    world.registry.write_text("repo\tpath\tkind\tseat\trow\tcreated_at\n")


OUTSIDE = {
    "another seat's row": (other_seat, "other_seat", [ROW_RULE]),
    "no row": (unregistered, "no_registry_row", [ROW_RULE]),
    "a compound command": (whole_command, "not_whole_command", None),
}


@pytest.mark.parametrize("case", OUTSIDE)
def test_a_tree_of_build_output_still_needs_the_registered_command(case, world):
    BUILD(world)
    assert world.policy(world.engine(NO_TEMP_ROOTS)) == ACCEPTED
    make, name, edits = OUTSIDE[case]
    make(world)
    assert world.policy(world.engine(NO_TEMP_ROOTS)) == named(name)
    if edits:
        assert world.policy(world.engine(NO_TEMP_ROOTS, *edits)) == ACCEPTED


def test_an_unarmed_registry_never_reads_the_kinds(world):
    BUILD(world)
    assert world.policy(world.engine(NO_TEMP_ROOTS), CLEANUP_ITEMS_REGISTRY=None) == PLAIN


def test_the_rule_without_the_registered_call_allows_only_python_caches(world):
    """The kinds are read only on the mode that call names; the default is the older rule."""
    call = "  cleanup_ignored_paths_allowed build\n"
    default = (call, call.replace(" build", ""))
    files("sub/__pycache__/m.pyc")(world)
    assert world.policy(world.engine(default)) == ACCEPTED
    BUILD(world)
    assert world.policy() == ACCEPTED
    assert world.policy(world.engine(default)) == named("ignored_path")
    widened = world.engine(default, ("  local mode=\"${1:-cache}\" path\n", "  local mode=\"${1:-build}\" path\n"))
    assert world.policy(widened) == ACCEPTED


# ---------------------------------------------------------------------------
# The accepted command, run


def test_the_accepted_removal_leaves_the_target_of_a_link_intact(world):
    outside = world.base / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("kept\n")
    BUILD(world)
    (world.tree / "node_modules/linked").symlink_to(outside)
    (world.tree / "node_modules/a/keep.txt").symlink_to(outside / "keep.txt")
    assert world.policy() == ACCEPTED
    assert world.policy(world.engine(without("node_modules"))) == named("ignored_path")
    world.git(world.primary, "worktree", "remove", str(world.tree))
    assert not world.tree.exists()
    assert (outside / "keep.txt").read_text() == "kept\n"
