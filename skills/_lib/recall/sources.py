"""The single transcript-source declaration, validated lazily and cached on success.

No environment or working-directory override: the table travels with this package.
A process uses one immutable snapshot; table edits take effect in a new process.
"""
from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from functools import cache
from pathlib import Path

_TABLE = Path(__file__).with_name("transcript-sources.json")
_TAG = re.compile(r"[a-z][a-z0-9-]{0,31}")


class TranscriptSourceError(ValueError):
    """A named, fail-closed source-table refusal."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class TranscriptSource:
    tag: str
    reader: str
    home_parts: tuple[str, ...]
    discover: str
    folder_name: str
    label: str


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


@cache
def load_sources() -> tuple[TranscriptSource, ...]:
    """Open only the regular, non-symlink sibling table; never invent defaults."""
    from recall.extract import READERS

    try:
        fd = os.open(_TABLE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise TranscriptSourceError("transcript_source_unreadable")
            handle = os.fdopen(fd, "r", encoding="utf-8")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            data = json.load(handle, object_pairs_hook=_object)
    except FileNotFoundError as exc:
        raise TranscriptSourceError("transcript_source_table_absent") from exc
    except OSError as exc:
        raise TranscriptSourceError("transcript_source_unreadable") from exc
    except (UnicodeError, ValueError, RecursionError) as exc:
        if isinstance(exc, TranscriptSourceError):
            raise
        raise TranscriptSourceError("transcript_source_malformed") from exc
    if not isinstance(data, dict):
        raise TranscriptSourceError("transcript_source_malformed")
    if type(data.get("version")) is not int or data["version"] != 1:
        raise TranscriptSourceError("transcript_source_version")
    if data.keys() != {"version", "sources"}:
        raise TranscriptSourceError("transcript_source_malformed")
    rows = data["sources"]
    if not isinstance(rows, list) or not rows:
        raise TranscriptSourceError("transcript_source_row")
    sources = []
    tags: set[str] = set()
    folders: set[tuple[str, ...]] = set()
    for row in rows:
        if not isinstance(row, dict) or row.keys() != {"tag", "reader", "home_parts", "layout", "label"}:
            raise TranscriptSourceError("transcript_source_row")
        tag, reader, parts, layout, label = (row[key] for key in
                                            ("tag", "reader", "home_parts", "layout", "label"))
        if not isinstance(tag, str) or not _TAG.fullmatch(tag):
            raise TranscriptSourceError("transcript_source_row")
        if not isinstance(reader, str) or reader not in READERS:
            raise TranscriptSourceError("transcript_source_reader_unknown")
        if not isinstance(parts, list) or not parts:
            raise TranscriptSourceError("transcript_source_row")
        for part in parts:
            if not isinstance(part, str) or not part or part in (".", "..") or any(c in part for c in "/\\\x00"):
                raise TranscriptSourceError("transcript_source_row")
        if not isinstance(layout, dict) or layout.keys() != {"discover", "folder_name"}:
            raise TranscriptSourceError("transcript_source_row")
        if layout["discover"] not in ("subagents-only", "any-jsonl"):
            raise TranscriptSourceError("transcript_source_row")
        if layout["folder_name"] not in ("as-is", "absolute-encoded"):
            raise TranscriptSourceError("transcript_source_row")
        if not isinstance(label, str) or not label:
            raise TranscriptSourceError("transcript_source_row")
        folder = tuple(parts)
        if tag in tags or folder in folders:
            raise TranscriptSourceError("transcript_source_duplicate")
        tags.add(tag)
        folders.add(folder)
        sources.append(TranscriptSource(tag, reader, folder, layout["discover"], layout["folder_name"], label))
    return tuple(sources)


def source_for_tag(tag: str) -> TranscriptSource:
    for source in load_sources():
        if source.tag == tag:
            return source
    raise TranscriptSourceError("transcript_source_row")
