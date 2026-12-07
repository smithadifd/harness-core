"""Ticket-source interface with opt-in Notion and refusing implementations.

The command-line entry is a separate ``ticket_source.py`` script in the unpublished source repository.
This module loads no code itself: a caller that wants the Notion source loads
the Notion helpers and passes a loader for them."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from typing import Callable, Iterator, Mapping, Protocol, Sequence


Transport = Callable[[str, str, dict | None], dict]
# Returns the caller's loaded Notion helpers module.
NotionTasksLoader = Callable[[], object]


_NOTION_LOCK = threading.RLock()


@dataclass(frozen=True)
class Ticket:
    id: str
    title: str
    body_md: str
    lane: str | None
    type: str | None
    sot_ref: str
    url: str | None


@dataclass(frozen=True)
class Subtask:
    """A tracker item created under an anchor: its id and, when known, its URL."""

    id: str
    url: str | None


class TicketSource(Protocol):
    """Read and write one tracker.

    ``create_subtask`` creates one tracker item under the anchor item
    ``anchor_id`` and returns it; ``comment`` posts one comment on a tracker
    item and returns the comment's id. Neither edits the anchor itself or the
    tracker's own breakdown of it. A caller that must write at most once
    turns off its transport's retries around these calls.
    """

    def pull(self, lane: str) -> list[Ticket]: ...

    def get(self, ticket_id: str) -> Ticket: ...

    def file(self, ticket: Ticket) -> str: ...

    def create_subtask(self, anchor_id: str, title: str, body_md: str) -> Subtask: ...

    def comment(self, ticket_id: str, text: str) -> str: ...


class TicketSourceRefused(RuntimeError):
    """A named, safe refusal to select or use a ticket source."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class PlannerComment:
    text: str
    id: str | None = None
    created_time: str | None = None
    author: str | None = None
    is_bot: bool | None = None


@dataclass(frozen=True)
class PlannerTicket:
    id: str
    title: str
    description: str
    body: str
    lane: str | None
    type: str | None
    sot_ref: str
    url: str | None
    comments: tuple[PlannerComment, ...]
    ai_labels: tuple[str, ...]
    seat: str | None
    created_time: str | None


class PlannerTaxonomy(Protocol):
    UnknownTicketType: type[Exception]

    def classify_type_value(self, value: str) -> object: ...


class PlannerReadSource(Protocol):
    def planner_read_available(self) -> bool: ...

    def pull_for_planning(self, lane: str) -> tuple[PlannerTicket, ...]: ...

    def read_taxonomy(self) -> PlannerTaxonomy: ...


PlannerReader = Callable[[str], list[PlannerTicket] | tuple[PlannerTicket, ...]]
TaxonomyLoader = Callable[[], PlannerTaxonomy]

PLANNER_MAX_TICKETS = 1000
PLANNER_MAX_COMMENTS = 1000
PLANNER_MAX_AI_LABELS = 100
PLANNER_MAX_TEXT = 1_000_000
PLANNER_MAX_STRING = 2000


def validate_taxonomy_result(result: object) -> None:
    fields = ("kind", "tag", "cell_text", "type_value")
    if result is None or isinstance(result, Mapping) or not all(
        hasattr(result, field) for field in fields
    ):
        raise TicketSourceRefused("planner_taxonomy_invalid:result")
    kind, tag, cell_text, type_value = (getattr(result, field) for field in fields)
    if not isinstance(kind, str) or kind not in {
        "tag", "route_to_topic", "route_to_direct", "route_to_proposal"
    }:
        raise TicketSourceRefused("planner_taxonomy_invalid:kind")
    # This closed tag set mirrors the planner's current classifier.
    if (kind == "tag" and (not isinstance(tag, str) or tag not in {
        "BAU", "GROWTH", "RECORDS"
    })) or (kind != "tag" and tag is not None):
        raise TicketSourceRefused("planner_taxonomy_invalid:tag")
    if not isinstance(cell_text, str):
        raise TicketSourceRefused("planner_taxonomy_invalid:cell_text")
    if not isinstance(type_value, str) or not type_value:
        raise TicketSourceRefused("planner_taxonomy_invalid:type_value")


class ValidatedTaxonomy:
    def __init__(self, taxonomy: PlannerTaxonomy):
        self._taxonomy = taxonomy
        self.UnknownTicketType = taxonomy.UnknownTicketType

    def classify_type_value(self, value: str) -> object:
        result = self._taxonomy.classify_type_value(value)
        validate_taxonomy_result(result)
        return result


def require_planner_read(source: object) -> PlannerReadSource:
    if not all(callable(getattr(source, name, None)) for name in (
        "planner_read_available", "pull_for_planning", "read_taxonomy"
    )):
        raise TicketSourceRefused("planner_capability_unavailable")
    available = source.planner_read_available()
    if not isinstance(available, bool) or not available:
        raise TicketSourceRefused("planner_capability_unavailable")
    return source


def _planner_limit(value: Sequence, limit: int, field: str) -> None:
    if len(value) > limit:
        raise TicketSourceRefused(f"planner_limit_exceeded:{field}")


def _planner_string(value: object, field: str, *, optional: bool = False,
                    limit: int = PLANNER_MAX_STRING) -> None:
    if optional and value is None:
        return
    if not isinstance(value, str):
        raise TicketSourceRefused(f"planner_snapshot_invalid:{field}")
    if field == "id" and not value:
        raise TicketSourceRefused("planner_snapshot_invalid:id")
    _planner_limit(value, limit, field)


def _validate_planner_batch(batch: tuple[PlannerTicket, ...], lane: str) -> None:
    _planner_limit(batch, PLANNER_MAX_TICKETS, "tickets")
    seen: set[str] = set()
    for ticket in batch:
        if not isinstance(ticket, PlannerTicket):
            raise TicketSourceRefused("planner_snapshot_invalid:ticket")
        for field in (
            "id", "title", "description", "body", "lane", "type", "sot_ref",
            "url", "comments", "ai_labels", "seat", "created_time"
        ):
            value = getattr(ticket, field)
            if field == "lane":
                if not isinstance(value, str) or value != lane:
                    raise TicketSourceRefused("planner_snapshot_invalid:lane")
            elif field == "comments":
                if not isinstance(value, tuple):
                    raise TicketSourceRefused("planner_snapshot_invalid:comments")
                _planner_limit(value, PLANNER_MAX_COMMENTS, "comments")
                for comment in value:
                    if not isinstance(comment, PlannerComment):
                        raise TicketSourceRefused("planner_snapshot_invalid:comment")
                    for name in ("text", "id", "created_time", "author"):
                        _planner_string(
                            getattr(comment, name), f"comment.{name}",
                            optional=name != "text",
                            limit=PLANNER_MAX_TEXT if name == "text" else PLANNER_MAX_STRING,
                        )
                    if comment.is_bot is not None and not isinstance(comment.is_bot, bool):
                        raise TicketSourceRefused("planner_snapshot_invalid:comment.is_bot")
            elif field == "ai_labels":
                if not isinstance(value, tuple):
                    raise TicketSourceRefused("planner_snapshot_invalid:ai_labels")
                _planner_limit(value, PLANNER_MAX_AI_LABELS, "ai_labels")
                for label in value:
                    _planner_string(label, "ai_labels")
            else:
                _planner_string(
                    value, field,
                    optional=field in ("type", "url", "seat", "created_time"),
                    limit=PLANNER_MAX_TEXT if field in ("description", "body")
                    else PLANNER_MAX_STRING,
                )
        if ticket.id in seen:
            raise TicketSourceRefused("planner_snapshot_invalid:id_duplicate")
        seen.add(ticket.id)


class NotionTicketSource:
    """Adapt the existing Notion helpers to the ticket-source interface."""

    def __init__(
        self,
        transport: Transport | None = None,
        db_id: str | None = None,
        *,
        notion_tasks: NotionTasksLoader | None,
        planner_reader: PlannerReader | None = None,
        taxonomy_loader: TaxonomyLoader | None = None,
    ):
        if notion_tasks is None:
            raise TicketSourceRefused("notion_tasks_path_unset")
        try:
            self._notion = notion_tasks()
        except (ImportError, OSError, RuntimeError):
            raise TicketSourceRefused("notion_helper_unavailable") from None
        self._transport = transport or self._notion.api
        self._db_id = db_id or self._notion.CFG["tasks_database_id"]

        self._planner_reader = planner_reader
        self._taxonomy_loader = taxonomy_loader

    def planner_read_available(self) -> bool:
        return self._planner_reader is not None and self._taxonomy_loader is not None

    def pull_for_planning(self, lane: str) -> tuple[PlannerTicket, ...]:
        require_planner_read(self)
        if not isinstance(lane, str) or lane != "Ready":
            raise TicketSourceRefused("planner_lane_unsupported")
        with self._using_transport():
            batch = self._planner_reader(lane)
        if not isinstance(batch, (list, tuple)):
            raise TicketSourceRefused("planner_snapshot_invalid:batch")
        batch = tuple(batch)
        _validate_planner_batch(batch, lane)
        return batch

    def read_taxonomy(self) -> ValidatedTaxonomy:
        require_planner_read(self)
        with self._using_transport():
            taxonomy = self._taxonomy_loader()
        if not callable(getattr(taxonomy, "classify_type_value", None)):
            raise TicketSourceRefused("planner_taxonomy_invalid:classify_type_value")
        unknown = getattr(taxonomy, "UnknownTicketType", None)
        if not isinstance(unknown, type) or not issubclass(unknown, Exception):
            raise TicketSourceRefused("planner_taxonomy_invalid:UnknownTicketType")
        return ValidatedTaxonomy(taxonomy)

    @contextmanager
    def _using_transport(self) -> Iterator[None]:
        with _NOTION_LOCK:
            previous = self._notion.api
            self._notion.api = self._transport
            try:
                yield
            finally:
                self._notion.api = previous

    def _from_page(self, page: dict) -> Ticket:
        with self._using_transport():
            shaped = self._notion.page_to_dict(
                page, with_body=True, with_comments=False
            )
            lane = self._notion.page_lane(page)
            ticket_type = self._notion.page_type(page)
        return Ticket(
            id=shaped["id"],
            title=shaped["title"],
            body_md=shaped.get("body") or shaped.get("description", ""),
            lane=lane,
            type=ticket_type,
            sot_ref=shaped.get("sot_ref", ""),
            url=shaped.get("url"),
        )

    def pull(self, lane: str) -> list[Ticket]:
        with self._using_transport():
            pages = self._notion.query_todo_pages(self._db_id, lane=lane)
        return [self._from_page(page) for page in pages]

    def get(self, ticket_id: str) -> Ticket:
        page = self._transport("GET", f"/pages/{ticket_id}", None)
        return self._from_page(page)

    def file(self, ticket: Ticket) -> str:
        props = self._notion.CFG["props"]
        if ticket.lane is not None:
            lane_options = self._notion.CFG.get("lane_options") or []
            if ticket.lane not in lane_options:
                raise TicketSourceRefused("invalid_notion_lane")

        ticket_type = None
        if ticket.type is not None:
            ticket_type = self._notion.canonical_type_value(ticket.type)
            type_prop = props.get("type")
            type_options = self._notion.CFG.get("type_options") or []
            if self._notion.type_write_error(
                ticket_type, type_options, type_prop=type_prop, schema=None
            ):
                raise TicketSourceRefused("invalid_notion_type")
            schema = self._transport("GET", f"/databases/{self._db_id}", None)
            if self._notion.type_write_error(
                ticket_type, type_options, type_prop=type_prop, schema=schema
            ):
                raise TicketSourceRefused("invalid_notion_type")

        properties = {
            props["name"]: {
                "title": [{"type": "text", "text": {"content": ticket.title}}]
            },
            props["description"]: {
                "rich_text": [
                    {"type": "text", "text": {"content": part}}
                    for part in self._notion.chunk(ticket.body_md)
                ]
            },
        }
        if ticket.lane is not None:
            properties[props["lane"]] = {"select": {"name": ticket.lane}}
        if ticket_type is not None:
            properties[props["type"]] = {"select": {"name": ticket_type}}
        if ticket.sot_ref and props.get("sot_ref"):
            properties[props["sot_ref"]] = {
                "rich_text": [
                    {"type": "text", "text": {"content": part}}
                    for part in self._notion.chunk(ticket.sot_ref)
                ]
            }
        payload = {
            "parent": {"database_id": self._db_id},
            "properties": properties,
        }
        if self._notion.DRY_RUN:
            print(
                f"[dry-run] would create page: {json.dumps(payload)}",
                file=sys.stderr,
            )
            raise TicketSourceRefused("notion_dry_run")
        response = self._transport("POST", "/pages", payload)
        new_id = response.get("id")
        if not new_id:
            raise TicketSourceRefused("notion_create_missing_id")
        return new_id

    def create_subtask(self, anchor_id: str, title: str, body_md: str) -> Subtask:
        """Create a page under the anchor page ``anchor_id`` and return it.

        The tasks database has no sub-item relation, so the subtask is a child
        page of the anchor: ``title`` as its title and ``body_md`` as
        paragraphs. The anchor's properties and its database row are not
        touched.
        """
        payload = {
            "parent": {"page_id": anchor_id},
            "properties": {
                "title": {
                    "title": [
                        {"type": "text", "text": {"content": part}}
                        for part in self._notion.chunk(title)
                    ]
                }
            },
        }
        children = [
            {
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": [{"type": "text", "text": {"content": part}}]},
            }
            for part in self._notion.chunk(body_md)
            if part
        ]
        if children:
            payload["children"] = children
        if self._notion.DRY_RUN:
            print(
                f"[dry-run] would create subtask: {json.dumps(payload)}",
                file=sys.stderr,
            )
            raise TicketSourceRefused("notion_dry_run")
        response = self._transport("POST", "/pages", payload)
        new_id = response.get("id")
        if not new_id:
            raise TicketSourceRefused("notion_create_missing_id")
        return Subtask(id=new_id, url=response.get("url"))

    def comment(self, ticket_id: str, text: str) -> str:
        """Post one comment on the page ``ticket_id``; return the comment's id."""
        if not text.strip():
            raise TicketSourceRefused("comment_text_empty")
        payload = {
            "parent": {"page_id": ticket_id},
            "rich_text": [
                {"type": "text", "text": {"content": part}}
                for part in self._notion.chunk(text)
            ],
        }
        if self._notion.DRY_RUN:
            print(
                f"[dry-run] would comment: {json.dumps(payload)}",
                file=sys.stderr,
            )
            raise TicketSourceRefused("notion_dry_run")
        response = self._transport("POST", "/comments", payload)
        comment_id = response.get("id")
        if not comment_id:
            raise TicketSourceRefused("notion_comment_missing_id")
        return comment_id


class WorkTrackerStub:
    """Refuse until a work-tracker transport and field mapping are defined."""

    @staticmethod
    def _refuse() -> None:
        raise TicketSourceRefused("work_tracker_not_implemented")

    def pull(self, lane: str) -> list[Ticket]:
        self._refuse()

    def get(self, ticket_id: str) -> Ticket:
        self._refuse()

    def file(self, ticket: Ticket) -> str:
        self._refuse()

    def create_subtask(self, anchor_id: str, title: str, body_md: str) -> Subtask:
        self._refuse()

    def comment(self, ticket_id: str, text: str) -> str:
        self._refuse()

    def planner_read_available(self) -> bool:
        return False

    def pull_for_planning(self, lane: str) -> tuple[PlannerTicket, ...]:
        self._refuse()

    def read_taxonomy(self) -> PlannerTaxonomy:
        self._refuse()


def get_ticket_source(
    env: Mapping[str, str] = os.environ,
    *,
    notion_tasks: NotionTasksLoader | None,
    planner_reader: PlannerReader | None = None,
    taxonomy_loader: TaxonomyLoader | None = None,
) -> TicketSource | None:
    selected = env.get("TICKET_SOURCE")
    if selected is None or not selected.strip():
        return None
    if selected == "notion":
        return NotionTicketSource(
            notion_tasks=notion_tasks,
            planner_reader=planner_reader,
            taxonomy_loader=taxonomy_loader,
        )
    if selected == "work-stub":
        return WorkTrackerStub()
    raise TicketSourceRefused(f"unknown_ticket_source:{selected}")


# --- Write-back policy -------------------------------------------------------
# One setting per tracker source, ``trackers.<source>.writeback``, kept in the
# shared override file ``trackers.json``:
#     {"<source>": {"writeback": "auto" | "ask" | "off"}}
# ``auto`` lets a write to that tracker proceed, ``ask`` holds each write until
# it is named, ``off`` refuses. An absent file, source or key is ``off``.

WRITEBACK_VALUES = ("auto", "ask", "off")
DEFAULT_WRITEBACK = "off"
TRACKERS_OVERRIDE_NAME = "trackers"


class WritebackPolicyError(ValueError):
    """The write-back setting could not be read as a valid policy."""


def _overrides_module():
    spec = importlib.util.spec_from_file_location(
        "ticket_source_overrides", os.path.join(os.path.dirname(os.path.abspath(__file__)), "overrides.py")
    )
    if spec is None or spec.loader is None:
        raise WritebackPolicyError("cannot load the overrides reader")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def writeback_policy_file() -> str:
    """Return the path of the file that holds the write-back settings."""
    return str(_overrides_module().toolkit_override_path(TRACKERS_OVERRIDE_NAME))


def writeback_policy(source: str) -> str:
    """Return ``auto``, ``ask`` or ``off`` for one tracker source.

    The file is read on every call, so a change takes effect on the next
    apply. An unreadable file, a non-object entry or an unknown value raises
    :class:`WritebackPolicyError` naming the key and the file.
    """
    key = f"trackers.{source}.writeback"
    overrides = _overrides_module()
    path = overrides.toolkit_override_path(TRACKERS_OVERRIDE_NAME)
    try:
        document = overrides.load_toolkit_overrides(TRACKERS_OVERRIDE_NAME, {})
    except overrides.OverrideError as exc:
        raise WritebackPolicyError(f"{key}: {exc}") from exc
    entry = document.get(source)
    if entry is None:
        return DEFAULT_WRITEBACK
    if not isinstance(entry, dict):
        raise WritebackPolicyError(
            f"{key} in {path} must sit in a JSON object, got {type(entry).__name__}"
        )
    value = entry.get("writeback", DEFAULT_WRITEBACK)
    if value not in WRITEBACK_VALUES:
        raise WritebackPolicyError(
            f"{key} in {path} must be one of {', '.join(WRITEBACK_VALUES)}, got {value!r}"
        )
    return value
