import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).resolve().parents[1] / "ticket_source.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("ticket_source_under_test", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ticket_source = _load_module()


def _load_overrides():
    spec = importlib.util.spec_from_file_location(
        "overrides_for_ticket_source_test", MODULE_PATH.with_name("overrides.py")
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


overrides = _load_overrides()
NEW_DIR = "harness-core"
# The previous folder name is read from the module so no test spells it out.
PREVIOUS_DIR = overrides.PREVIOUS_TOOLKIT_CONFIG_DIRNAME


def test_notion_source_requires_a_helper_path_with_a_named_refusal():
    with pytest.raises(ticket_source.TicketSourceRefused) as raised:
        ticket_source.NotionTicketSource(notion_tasks=None)

    assert raised.value.reason == "notion_tasks_path_unset"
    with pytest.raises(TypeError, match="notion_tasks"):
        ticket_source.NotionTicketSource()


def test_flag_selection_requires_a_helper_path_with_a_named_refusal():
    with pytest.raises(ticket_source.TicketSourceRefused) as raised:
        ticket_source.get_ticket_source(
            {"TICKET_SOURCE": "notion"}, notion_tasks=None
        )

    assert raised.value.reason == "notion_tasks_path_unset"


def _notion_helpers(response, *, dry_run=False):
    calls = []

    def transport(method, path, body):
        calls.append((method, path, body))
        return response

    helpers = types.SimpleNamespace(
        api=transport,
        CFG={"tasks_database_id": "db-under-test"},
        DRY_RUN=dry_run,
        chunk=lambda text, n=1900: [text[i:i + n] for i in range(0, len(text), n)] or [""],
    )
    return ticket_source.NotionTicketSource(notion_tasks=lambda: helpers), calls


def test_create_subtask_posts_one_child_page_under_the_anchor():
    source, calls = _notion_helpers({"id": "sub-1", "url": "https://www.notion.so/sub1"})

    subtask = source.create_subtask("anchor-page", "Child task", "child body")

    assert subtask == ticket_source.Subtask(id="sub-1", url="https://www.notion.so/sub1")
    assert calls == [("POST", "/pages", {
        "parent": {"page_id": "anchor-page"},
        "properties": {"title": {"title": [{"type": "text", "text": {"content": "Child task"}}]}},
        "children": [{"object": "block", "type": "paragraph", "paragraph": {
            "rich_text": [{"type": "text", "text": {"content": "child body"}}]}}],
    })]


def test_create_subtask_refuses_a_dry_run_and_a_reply_without_an_id():
    source, calls = _notion_helpers({"id": "sub-1"}, dry_run=True)
    with pytest.raises(ticket_source.TicketSourceRefused) as raised:
        source.create_subtask("anchor-page", "Child task", "child body")
    assert raised.value.reason == "notion_dry_run"
    assert calls == []

    source, calls = _notion_helpers({})
    with pytest.raises(ticket_source.TicketSourceRefused) as raised:
        source.create_subtask("anchor-page", "Child task", "child body")
    assert raised.value.reason == "notion_create_missing_id"
    assert len(calls) == 1


def test_comment_posts_one_comment_on_the_page_and_creates_nothing():
    source, calls = _notion_helpers({"id": "comment-1"})

    assert source.comment("anchor-page", "Split step 3?") == "comment-1"
    assert calls == [("POST", "/comments", {
        "parent": {"page_id": "anchor-page"},
        "rich_text": [{"type": "text", "text": {"content": "Split step 3?"}}],
    })]


@pytest.mark.parametrize("text, response, dry_run, reason, sent", [
    ("  \n", {"id": "comment-1"}, False, "comment_text_empty", 0),
    ("Split step 3?", {"id": "comment-1"}, True, "notion_dry_run", 0),
    ("Split step 3?", {}, False, "notion_comment_missing_id", 1),
])
def test_comment_refuses_by_name(text, response, dry_run, reason, sent):
    source, calls = _notion_helpers(response, dry_run=dry_run)
    with pytest.raises(ticket_source.TicketSourceRefused) as raised:
        source.comment("anchor-page", text)
    assert raised.value.reason == reason
    assert len(calls) == sent


def test_the_work_stub_refuses_subtasks_and_comments():
    stub = ticket_source.WorkTrackerStub()
    for call in (lambda: stub.create_subtask("anchor", "title", "body"),
                 lambda: stub.comment("anchor", "text")):
        with pytest.raises(ticket_source.TicketSourceRefused) as raised:
            call()
        assert raised.value.reason == "work_tracker_not_implemented"


def _planner_ticket(**changes):
    values = dict(
        id="a", title=" ", description="", body="", lane="Ready", type=None,
        sot_ref="", url=None, comments=(), ai_labels=(), seat=None, created_time=None,
    )
    values.update(changes)
    return ticket_source.PlannerTicket(**values)


def _taxonomy_result(**changes):
    values = dict(kind="tag", tag="BAU", cell_text="", type_value="maintenance")
    values.update(changes)
    return types.SimpleNamespace(**values)


def _planner_source(batch=(), *, reader=None, loader=None, helpers=None, transport=None):
    helpers = helpers or types.SimpleNamespace(
        api=lambda *args: {}, CFG={"tasks_database_id": "db"},
    )
    taxonomy = types.SimpleNamespace(
        UnknownTicketType=LookupError,
        classify_type_value=lambda value: _taxonomy_result(),
    )
    return ticket_source.NotionTicketSource(
        notion_tasks=lambda: helpers, transport=transport,
        planner_reader=reader if reader is not None else lambda lane: batch,
        taxonomy_loader=loader if loader is not None else lambda: taxonomy,
    )


def _refuses(token, call):
    with pytest.raises(ticket_source.TicketSourceRefused) as raised:
        call()
    assert raised.value.reason == token


def test_base_methods_do_not_touch_planner():
    calls = []
    helper = types.SimpleNamespace(
        api=lambda *args: {"id": "a"}, CFG={
            "tasks_database_id": "db", "props": {"name": "Name", "description": "Desc"},
        },
        DRY_RUN=False, chunk=lambda text: [text],
        query_todo_pages=lambda *args, **kwargs: [{}],
        page_to_dict=lambda page, **kwargs: (
            {"id": "a", "title": "t", "body": "", "description": "d"}
            if kwargs == {"with_body": True, "with_comments": False}
            else pytest.fail("base read requested comments")
        ),
        page_lane=lambda page: None, page_type=lambda page: None,
    )
    source = _planner_source(
        helpers=helper, reader=lambda lane: calls.append("reader"),
        loader=lambda: calls.append("loader"),
    )
    expected = ticket_source.Ticket("a", "t", "d", None, None, "", None)
    assert source.pull("Ready") == [expected]
    assert source.get("a") == expected
    assert source.file(expected) == "a"
    assert source.comment("a", "comment") == "a"
    assert source.create_subtask("a", "child", "body").id == "a"
    assert calls == []


@pytest.mark.parametrize("reader_present,loader_present", [
    (False, False), (True, False), (False, True), (True, True),
])
def test_planner_unavailable_without_callbacks(reader_present, loader_present):
    calls = []
    helper = types.SimpleNamespace(api=object(), CFG={"tasks_database_id": "db"})
    source = ticket_source.NotionTicketSource(
        notion_tasks=lambda: helper,
        planner_reader=(lambda lane: calls.append("reader")) if reader_present else None,
        taxonomy_loader=(lambda: calls.append("loader")) if loader_present else None,
    )
    assert source.planner_read_available() is (reader_present and loader_present)
    if not (reader_present and loader_present):
        for call in (lambda: source.pull_for_planning("Ready"), source.read_taxonomy,
                     lambda: source.pull_for_planning("bad")):
            _refuses("planner_capability_unavailable", call)
    assert calls == []


@pytest.mark.parametrize("lane", ["ready", "", None, "In-wave", [], True])
def test_ready_only_lane(lane):
    calls = []
    source = _planner_source(reader=lambda lane: calls.append(lane))
    _refuses("planner_lane_unsupported", lambda: source.pull_for_planning(lane))
    assert calls == []


@pytest.mark.parametrize("field,value", [
    ("comments", None), ("comments", []), ("ai_labels", None), ("ai_labels", []),
    ("title", None), ("body", None), ("seat", 5), ("url", 5),
])
def test_known_empty_versus_wrong_type(field, value):
    good = _planner_ticket()
    assert _planner_source([good]).pull_for_planning("Ready") == (good,)
    bad = _planner_ticket(**{field: value})
    _refuses(f"planner_snapshot_invalid:{field}",
             lambda: _planner_source([bad]).pull_for_planning("Ready"))


@pytest.mark.parametrize("bad", [object(), {"id": "a"}])
def test_known_empty_rejects_untyped_ticket(bad):
    _refuses("planner_snapshot_invalid:ticket",
             lambda: _planner_source([bad]).pull_for_planning("Ready"))


def test_batch_returned_unchanged():
    from dataclasses import FrozenInstanceError, fields

    first = _planner_ticket(description="d")
    second = _planner_ticket(id="b")
    batch = [first, second]
    result = _planner_source(batch).pull_for_planning("Ready")
    assert isinstance(result, tuple)
    assert result == (first, second)
    assert result[0] is first and result[1] is second
    assert result[0].body == ""
    assert len(fields(first)) == 12
    for obj, field in ((first, "title"), (ticket_source.PlannerComment("x"), "text")):
        with pytest.raises(FrozenInstanceError):
            setattr(obj, field, "changed")
    with pytest.raises(TypeError):
        ticket_source.PlannerTicket(id="missing")
    batch.append(_planner_ticket(id="c"))
    assert result == (first, second)
    batch.clear()
    assert result == (first, second)


def test_order_and_comment_order_preserved():
    comments = (
        ticket_source.PlannerComment("z", created_time="3"),
        ticket_source.PlannerComment("a", created_time="1"),
        ticket_source.PlannerComment("m", created_time="2"),
    )
    batch = tuple(_planner_ticket(id=id, comments=comments) for id in ("c", "a", "b"))
    result = _planner_source(batch).pull_for_planning("Ready")
    assert result == batch
    assert all(actual is expected for actual, expected in zip(result, batch))
    assert result[0].comments is comments


@pytest.mark.parametrize("changes,field", [
    ({"title": None}, "title"),
    ({"comments": (ticket_source.PlannerComment("ok"),)}, None),
    ({"ai_labels": ("ok", 5)}, "ai_labels"),
])
def test_whole_batch_refused_on_one_bad_ticket(changes, field):
    if field is None:
        changes = {"comments": (
            ticket_source.PlannerComment("ok"), ticket_source.PlannerComment(5),
        )}
        field = "comment.text"
    batch = [_planner_ticket(), _planner_ticket(id="b", **changes)]
    _refuses(f"planner_snapshot_invalid:{field}",
             lambda: _planner_source(batch).pull_for_planning("Ready"))


@pytest.mark.parametrize("case,field", [
    ("empty", "id"), ("duplicate", "id_duplicate"), ("wrong_lane", "lane"),
    ("none_lane", "lane"), ("none_batch", "batch"), ("generator", "batch"),
    ("mapping", "batch"),
])
def test_snapshot_identity_and_lane(case, field):
    batch = {
        "empty": lambda: [_planner_ticket(id="")],
        "duplicate": lambda: [_planner_ticket(), _planner_ticket()],
        "wrong_lane": lambda: [_planner_ticket(lane="In-wave")],
        "none_lane": lambda: [_planner_ticket(lane=None)],
        "none_batch": lambda: None,
        "generator": lambda: (t for t in [_planner_ticket()]),
        "mapping": lambda: {"a": _planner_ticket()},
    }[case]()
    _refuses(f"planner_snapshot_invalid:{field}",
             lambda: _planner_source(batch).pull_for_planning("Ready"))


@pytest.mark.parametrize("field,value", [
    ("id", True), ("title", True), ("description", False), ("body", True),
    ("sot_ref", True), ("type", 5), ("seat", 5), ("created_time", 5),
    ("url", 5), ("comments", "x"), ("ai_labels", "x"), ("comment", object()),
    ("comment.text", True), ("comment.id", 5), ("comment.created_time", 5),
    ("comment.author", 5), ("comment.is_bot", "yes"),
])
def test_type_strictness(field, value):
    if field == "comment":
        changes = {"comments": (value,)}
    elif field.startswith("comment."):
        values = {"text": "ok", field.split(".")[1]: value}
        changes = {"comments": (ticket_source.PlannerComment(**values),)}
    else:
        changes = {field: value}
    _refuses(f"planner_snapshot_invalid:{field}", lambda: _planner_source(
        [_planner_ticket(**changes)]
    ).pull_for_planning("Ready"))


_STRING_CEILINGS = (
    "id", "title", "description", "body", "type", "sot_ref", "url", "seat",
    "created_time", "comment.text", "comment.id", "comment.created_time",
    "comment.author", "ai_labels",
)


@pytest.mark.parametrize("field", ("tickets", "comments", "labels") + _STRING_CEILINGS)
def test_each_ceiling_refuses_without_truncation(field):
    long = field in ("body", "description", "comment.text")
    limit = ticket_source.PLANNER_MAX_TEXT if long else ticket_source.PLANNER_MAX_STRING
    limit = {
        "tickets": ticket_source.PLANNER_MAX_TICKETS,
        "comments": ticket_source.PLANNER_MAX_COMMENTS,
        "labels": ticket_source.PLANNER_MAX_AI_LABELS,
    }.get(field, limit)

    def batch(size):
        if field == "tickets":
            return [_planner_ticket(id=str(i)) for i in range(size)]
        if field == "comments":
            return [_planner_ticket(comments=(ticket_source.PlannerComment(""),) * size)]
        if field == "labels":
            return [_planner_ticket(ai_labels=("",) * size)]
        text = "é" * size
        if field.startswith("comment."):
            values = {"text": "", field.split(".")[1]: text}
            return [_planner_ticket(comments=(ticket_source.PlannerComment(**values),))]
        return [_planner_ticket(**{
            field: (text,) if field == "ai_labels" else text,
        })]

    original = batch(limit)
    result = _planner_source(original).pull_for_planning("Ready")
    assert result == tuple(original)
    assert all(a is b for a, b in zip(result, original))
    token = "ai_labels" if field == "labels" else field
    _refuses(f"planner_limit_exceeded:{token}",
             lambda: _planner_source(batch(limit + 1)).pull_for_planning("Ready"))


@pytest.mark.parametrize("changes,field", [
    ({"kind": "tag", "tag": None}, "tag"),
    ({"kind": "route_to_topic", "tag": "BAU"}, "tag"),
    ({"kind": "x", "tag": "BAU"}, "kind"), ({"tag": "OTHER"}, "tag"),
    ({"kind": []}, "kind"), ({"tag": {}}, "tag"),
    ({"type_value": ""}, "type_value"), ({"type_value": 5}, "type_value"),
    ({"cell_text": 5}, "cell_text"), (None, "result"),
    ("missing", "result"), ("none", "result"),
])
def test_taxonomy_result_grammar_through_the_wrapper(changes, field):
    if changes is None:
        result = vars(_taxonomy_result())
    elif changes == "missing":
        result = types.SimpleNamespace(kind="tag")
    elif changes == "none":
        result = None
    else:
        result = _taxonomy_result(**changes)
    taxonomy = types.SimpleNamespace(
        UnknownTicketType=LookupError, classify_type_value=lambda value: result,
    )
    wrapped = _planner_source(loader=lambda: taxonomy).read_taxonomy()
    assert isinstance(wrapped, ticket_source.ValidatedTaxonomy)
    assert wrapped is not taxonomy
    assert wrapped.UnknownTicketType is LookupError
    _refuses(f"planner_taxonomy_invalid:{field}",
             lambda: wrapped.classify_type_value("x"))


def test_taxonomy_valid_results_exceptions_and_no_cache():
    calls = []
    result = _taxonomy_result()
    error = None

    def classify(value):
        assert value == "input"
        if error is not None:
            raise error
        return result

    taxonomy = types.SimpleNamespace(
        UnknownTicketType=LookupError, classify_type_value=classify,
    )

    def load():
        calls.append("load")
        return taxonomy

    source = _planner_source(loader=load)
    first, second = source.read_taxonomy(), source.read_taxonomy()
    assert calls == ["load", "load"]
    assert first is not second
    for kind, tag in (
        ("tag", "BAU"), ("tag", "GROWTH"), ("tag", "RECORDS"),
        ("route_to_topic", None), ("route_to_direct", None),
        ("route_to_proposal", None),
    ):
        result = _taxonomy_result(kind=kind, tag=tag)
        assert first.classify_type_value("input") is result
    for error in (LookupError("unknown"), RuntimeError("classifier failure")):
        with pytest.raises(type(error)) as raised:
            first.classify_type_value("input")
        assert raised.value is error


@pytest.mark.parametrize("taxonomy,field", [
    (None, "classify_type_value"),
    (types.SimpleNamespace(classify_type_value=5), "classify_type_value"),
    (types.SimpleNamespace(classify_type_value=lambda v: v), "UnknownTicketType"),
    (types.SimpleNamespace(classify_type_value=lambda v: v, UnknownTicketType=5),
     "UnknownTicketType"),
    (types.SimpleNamespace(classify_type_value=lambda v: v, UnknownTicketType=str),
     "UnknownTicketType"),
])
def test_taxonomy_loader_shape(taxonomy, field):
    _refuses(f"planner_taxonomy_invalid:{field}",
             lambda: _planner_source(loader=lambda: taxonomy).read_taxonomy())


def _lock_from_another_thread():
    import threading

    acquired = []

    def probe():
        taken = ticket_source._NOTION_LOCK.acquire(timeout=0.2)
        acquired.append(taken)
        if taken:
            ticket_source._NOTION_LOCK.release()

    thread = threading.Thread(target=probe)
    thread.start()
    thread.join(timeout=1)
    assert not thread.is_alive()
    return acquired == [True]


@pytest.mark.parametrize("callback", ["reader", "loader"])
@pytest.mark.parametrize("exception", [None, "refused", "runtime"])
def test_reader_runs_under_the_transport_and_the_lock(callback, exception):
    original, injected = object(), object()
    assert original is not injected
    helpers = types.SimpleNamespace(api=original, CFG={"tasks_database_id": "db"})
    error = {
        None: None, "refused": ticket_source.TicketSourceRefused("incomplete"),
        "runtime": RuntimeError("read failed"),
    }[exception]
    calls = []

    def classify(value):
        assert helpers.api is original
        assert _lock_from_another_thread()
        return _taxonomy_result()

    taxonomy = types.SimpleNamespace(
        UnknownTicketType=LookupError, classify_type_value=classify,
    )

    def run(*args):
        calls.append(args)
        assert helpers.api is injected
        assert not _lock_from_another_thread()
        if error is not None:
            raise error
        return [] if callback == "reader" else taxonomy

    source = _planner_source(
        helpers=helpers, transport=injected,
        reader=run if callback == "reader" else None,
        loader=run if callback == "loader" else None,
    )
    call = (lambda: source.pull_for_planning("Ready")) if callback == "reader" else source.read_taxonomy
    if error is None:
        result = call()
        if callback == "loader":
            result.classify_type_value("x")
    else:
        with pytest.raises(type(error)) as raised:
            call()
        assert raised.value is error
    assert len(calls) == 1
    assert helpers.api is original
    assert _lock_from_another_thread()


def test_stub_and_older_implementer():
    stub = ticket_source.WorkTrackerStub()
    assert stub.planner_read_available() is False
    for call in (lambda: stub.pull_for_planning("Ready"), stub.read_taxonomy):
        _refuses("work_tracker_not_implemented", call)
    _refuses("planner_capability_unavailable", lambda: ticket_source.require_planner_read(stub))
    for obj in (
        object(), types.SimpleNamespace(planner_read_available=lambda: True),
        types.SimpleNamespace(planner_read_available=lambda: True, pull_for_planning=lambda l: ()),
        types.SimpleNamespace(planner_read_available=lambda: True,
                              pull_for_planning=5, read_taxonomy=lambda: None),
    ):
        _refuses("planner_capability_unavailable", lambda: ticket_source.require_planner_read(obj))
    for value in (1, "yes", None, [], False):
        source = types.SimpleNamespace(
            planner_read_available=lambda: value, pull_for_planning=lambda l: (),
            read_taxonomy=lambda: None,
        )
        _refuses("planner_capability_unavailable", lambda: ticket_source.require_planner_read(source))
    error = RuntimeError("availability failed")

    def broken():
        raise error

    source.planner_read_available = broken
    with pytest.raises(RuntimeError) as raised:
        ticket_source.require_planner_read(source)
    assert raised.value is error
    available = _planner_source()
    assert ticket_source.require_planner_read(available) is available


def test_factory_passes_callbacks_to_notion_only():
    calls = []
    helper = types.SimpleNamespace(api=object(), CFG={"tasks_database_id": "db"})
    args = dict(
        notion_tasks=lambda: helper,
        planner_reader=lambda lane: calls.append(lane) or [],
        taxonomy_loader=lambda: types.SimpleNamespace(
            UnknownTicketType=LookupError, classify_type_value=lambda v: _taxonomy_result(),
        ),
    )
    source = ticket_source.get_ticket_source({"TICKET_SOURCE": "notion"}, **args)
    assert source.planner_read_available() is True
    assert source.pull_for_planning("Ready") == ()
    source.read_taxonomy()
    assert calls == ["Ready"]
    stub = ticket_source.get_ticket_source({"TICKET_SOURCE": "work-stub"}, **args)
    assert stub.planner_read_available() is False
    for env in ({}, {"TICKET_SOURCE": ""}, {"TICKET_SOURCE": " "}):
        assert ticket_source.get_ticket_source(env, **args) is None
    old = ticket_source.get_ticket_source({"TICKET_SOURCE": "notion"}, notion_tasks=lambda: helper)
    assert old.planner_read_available() is False
    _refuses("unknown_ticket_source:other", lambda: ticket_source.get_ticket_source(
        {"TICKET_SOURCE": "other"}, **args,
    ))


def test_taxonomy_rejects_mapping_with_result_attributes():
    class MappingResult(dict):
        kind = "tag"
        tag = "BAU"
        cell_text = ""
        type_value = "maintenance"

    taxonomy = types.SimpleNamespace(
        UnknownTicketType=LookupError,
        classify_type_value=lambda value: MappingResult(),
    )
    wrapped = _planner_source(loader=lambda: taxonomy).read_taxonomy()
    _refuses("planner_taxonomy_invalid:result",
             lambda: wrapped.classify_type_value("maintenance"))


def test_taxonomy_accepted_tags_are_exactly_the_closed_set():
    result = _taxonomy_result()
    taxonomy = types.SimpleNamespace(
        UnknownTicketType=LookupError,
        classify_type_value=lambda value: result,
    )
    wrapped = _planner_source(loader=lambda: taxonomy).read_taxonomy()
    accepted = set()
    for tag in ("BAU", "GROWTH", "RECORDS", "OTHER", "X"):
        result = _taxonomy_result(tag=tag)
        try:
            wrapped.classify_type_value("maintenance")
        except ticket_source.TicketSourceRefused as error:
            assert error.reason == "planner_taxonomy_invalid:tag"
        else:
            accepted.add(tag)
    assert accepted == {"BAU", "GROWTH", "RECORDS"}


def test_dangling_current_trackers_override_refuses_writeback_defaults(
    tmp_path, monkeypatch
):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    current = home / ".config" / NEW_DIR / "trackers.json"
    current.parent.mkdir(parents=True)
    current.symlink_to(tmp_path / "missing-trackers.json")
    previous = home / ".config" / PREVIOUS_DIR / "trackers.json"
    previous.parent.mkdir(parents=True)
    previous.write_text(
        json.dumps({"github": {"writeback": "auto"}}), encoding="utf-8"
    )
    with pytest.raises(ticket_source.WritebackPolicyError) as raised:
        ticket_source.writeback_policy("github")
    assert str(current) in str(raised.value)
    assert type(raised.value.__cause__).__name__ == "OverrideError"

    with pytest.raises(overrides.OverrideError) as raised:
        overrides.load_toolkit_overrides("trackers", {"default": 1})
    assert str(current) in str(raised.value)
