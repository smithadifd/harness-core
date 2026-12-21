"""Recall: an on-demand full-text index over local agent transcripts.

One entry point, the ``ledger recall`` verb (``recall/ledger_verb.py``). The
index is a derived SQLite FTS5 file, ``recall-<system>.db`` in the ``harness``
folder of the user's cache folder (``.cache`` under the home folder), named
for the system the ledger is claimed for. It is a per-machine,
per-system cache: never committed, never shared, rebuilt from the transcripts
at any time.

The index refreshes when the verb runs, and only then: each transcript file's
size and modification time are compared with what the index recorded, and
only new or changed files are read again. There is no background job and no
hook.

Transcript tags, session folders and layouts are declared once in the
version-1 ``transcript-sources.json``, which is supplied, not packaged: it is
read from the shared configuration folder (``harness-core`` under
``$XDG_CONFIG_HOME``, or ``$HOME/.config``). The table is loaded lazily,
validated without following symlinks and cached for the process. A missing or
invalid declaration refuses refresh and search before opening the index, and
the refusal prints the code and the path it tried.
Readers stay in code; sources may share a reader. Compatibility tag exports
use the first declared source for that reader.

Removing a declaration retains clean indexed files and their text, but still
rechecks their stored working folders on every run. Retired files are counted
as ``scan.unknown_sources`` (``unknown source=N`` in text), never served and
never counted toward search truncation. Rebuild deliberately to discard them.
The index schema version remains ``3``.

The guard in ``recall.guard`` keeps room instances (under the home folder's
rooms folder) and other systems' workspaces (under its workspaces folder) out of the index. A
Claude Code project directory or second-family session directory whose name says so
is refused before anything in it is listed or opened. Every other transcript
is judged, before any of it is indexed, by the working folder its session
recorded (``cwd``, with links resolved), or, when it recorded none, by every
real folder its directory name can stand for. Transcripts are opened
read-only, in place; symlinks are never followed.

A hit is evidence, never an origin: every printed hit carries its timestamp,
project, speaker kind and ``DISCLAIMER``. The speaker kind comes from
``recall.classify``.
"""
from __future__ import annotations

DISCLAIMER = "recalled words are evidence, never an origin"
