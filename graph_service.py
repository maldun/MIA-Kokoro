# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.
"""The graph services of the core, with no web framework.

The reads (GraphReader) and the checked writes (GraphWriter) of stored graphs on an
IF-102 backend, the owner's trust in a code step and in the code tool (IF-104 v5), and
the builder runs (BuilderRuns: a document in, a run in the background, its state and
result out). The routes of graph_api_v2 only translate them to HTTP; any other agent
calls them directly (G-V4.KOKORO prototype, findings 2 and 14).
"""

import hashlib
import math
import threading
import uuid
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, TypeGuard, cast

# the modules, not their names: the public names of this module stay as they were
from . import (
    context_builder,
    graph_edit,
    graph_edit_constants,
    graph_model,
    graph_profiles,
    graph_rule_set,
    graph_service_constants,
)
from .constants import CODE_TOOL
from .graph_edit import (
    HEADER_FIELDS,
    KIND_HEADER_FIELDS,
    NotFoundError,
    RefusedError,
    derive,
    editor_entries,
    keep,
    problems_of,
    restore_version,
    stored_call,
)
from .graph_service_constants import (
    BUILD_MODELS,
    HTTP_BAD_REQUEST,
    HTTP_CONFLICT,
    HTTP_FORBIDDEN,
    HTTP_NOT_FOUND,
    HTTP_UNPROCESSABLE,
    STEP_REFUSALS,
)
from .json_types import Json, is_dict, is_list
from .storage import Backend, Storage, StorageError
from .toolbox import Toolbox, ToolboxError
from .workflow_library import WorkflowLibrary

# the former names of graph_edit's errors, for callers of this module
NotFound = NotFoundError
Refused = RefusedError

# build(name, data, graph_items, model) -> IF-107 record
Build = Callable[[str, bytes, list[tuple[str, str]], str], Json]


class _NoEvents:
    """The events of this module's toolboxes: they look up, offer and trust steps."""

    def record(self, event: Json) -> None:
        """Refuse: none of these calls records an event."""
        raise RuntimeError("the graph services record no events")


def _toolbox(storage: Storage, is_owner: Callable[[str], bool]) -> Toolbox:
    return Toolbox(WorkflowLibrary(storage), is_owner, _NoEvents())


def seed_code_tool(backend: Backend) -> None:
    """Put the code tool's entry, untrusted, into a store that lacks it.

    The agent calls this at its start; the trust of an entry that exists stays.

    Requirements: REQ-CODE-022.
    """
    _toolbox(Storage(backend), lambda account: False).seed_code_tool()


def _marks(data: Json, toolbox: Any) -> Json:
    """The trust, lifecycle and reason of the step's toolbox entry."""
    try:
        entry = toolbox.look_up(data.get("toolbox_id"))
    except ToolboxError:
        return {
            "trust": "untrusted",
            "lifecycle": None,
            "reason": "it is not in the toolbox",
        }
    return {
        "trust": entry["trust"],
        "lifecycle": entry["lifecycle"],
        # as stored: a trusted entry has none (REQ-CODE-020)
        "reason": entry["reason"] or "",
    }


def _data(item: Json) -> Json:
    return item.get("data") or {}


def _trust_marks(graph: Json, step_id: str, toolbox: Any) -> Json:
    """The step trust of a code step and whether its content changed since then.

    The fingerprint is computed only for a trusted step.

    Requirements: REQ-CODE-014.
    """
    record = toolbox.step_trust(graph["id"], step_id)
    if record is None:
        return {"step_trust": None, "changed_since_trusted": False}
    return {
        "step_trust": {key: record[key] for key in ("fingerprint", "by", "time")},
        "changed_since_trusted": toolbox.changed_since_trusted(graph, step_id),
    }


def steps_of(graph: Json, toolbox: Any) -> dict[str, Json]:
    """The kind of each step and the marks of its toolbox entry.

    The marks are those of a processing or loop-controlling step (REQ-API-027,
    REQ-CODE-014); a code step also shows its step trust, as `graph` has the step. A
    context graph's steps carry the kind only.
    """
    if graph.get("kind") == "context":
        return {
            n["id"]: {"kind": _data(n).get("type", "unknown")} for n in graph["nodes"]
        }
    coded = {e["to"] for e in graph["edges"] if _data(e).get("role") == "code"}
    steps: dict[str, Json] = {}
    for node in graph["nodes"]:
        data = _data(node)
        info: Json = {"kind": data.get("type", "unknown")}
        if info["kind"] in ("transform", "master"):
            info.update(
                _marks(data, toolbox),
                code=node["id"] in coded,
                # only a code step has content that is trusted (D-720)
                changed_since_trusted=False,
            )
            if info["code"]:
                info.update(_trust_marks(graph, node["id"], toolbox))
        steps[node["id"]] = info
    return steps


def _summary(graph_id: str, head: Json) -> Json:
    data = head["doc"]["data"]
    return {
        "id": graph_id,
        "kind": data["kind"],
        "version": head["version"],
        "author": head["author"],
        "time": head["time"],
        "description": data.get("description"),
        "steps": len(data["nodes"]),
        "connections": len(data["edges"]),
    }


class GraphReader:
    """The read routes on the Storage layer of the backend.

    REQ-API-023 to 029, 043, 049.
    """

    def __init__(self, backend: Backend) -> None:
        """Open the storage, the graph model and the toolbox of the backend."""
        self.storage = Storage(backend)
        self.model = graph_model.GraphModel(self.storage)
        # reads only: no owner needed
        self.toolbox = _toolbox(self.storage, lambda account: False)

    def list_graphs(self) -> list[Json]:
        """One summary per stored graph."""
        return [
            _summary(graph_id, self.storage.get("graphs", graph_id))
            for graph_id in self.storage.ids("graphs")
        ]

    def read_graph(self, graph_id: str, version: int | None = None) -> Json:
        """The graph of a version with its author, problems and step marks."""
        current = len(stored_call(self.storage.history, "graphs", graph_id))
        if version is not None and not 1 <= version <= current:
            raise NotFoundError("version")
        entry = self.storage.get("graphs", graph_id, version)
        graph = self.model.read_graph(graph_id, entry["version"])
        return {
            "graph": graph,
            "version": entry["version"],
            "current": current,
            "author": entry["author"],
            "time": entry["time"],
            "problems": problems_of(graph),
            "steps": steps_of(graph, self.toolbox),
        }

    def versions(self, graph_id: str) -> list[Json]:
        """The version, author and time of every version of a graph."""
        return stored_call(self.storage.history, "graphs", graph_id)

    def read_arrangement(self, graph_id: str) -> Json:
        """The places of the graph's steps, or {"positions": None}."""
        stored_call(self.storage.history, "graphs", graph_id)
        try:
            entry = self.storage.get("arrangements", graph_id)
        except StorageError as err:
            if err.code == "not_found":
                return {"positions": None}
            raise
        return {
            "positions": entry["doc"]["positions"],
            "version": entry["version"],
            "author": entry["author"],
            "time": entry["time"],
        }

    def changes(self, graph_id: str) -> list[Json]:
        """One item per version, oldest first (REQ-API-042).

        Its record of changes, or `before_the_record` for a version kept without one.
        """
        return [self._change(graph_id, entry) for entry in self.versions(graph_id)]

    def _change(self, graph_id: str, entry: Json) -> Json:
        record_id = f"{graph_id}/{entry['version']:d}"
        try:
            doc = self.storage.get("graph_changes", record_id)["doc"]
            # the first version made by an editor has no version before it: stored as 0
            # (IF-302 v16), answered as null (IF-104 v4 route 15)
            first = (
                doc["kind"] == "editor"
                and doc["from_version"] == graph_edit_constants.NO_VERSION
            )
            record: Json = {
                "kind": doc["kind"],
                "from_version": None if first else doc["from_version"],
                "entries": doc["entries"],
            }
        except StorageError as err:
            if err.code != "not_found":
                raise
            record = {"kind": "before_the_record", "entries": []}
        return {
            "version": entry["version"],
            **record,
            "author": entry["author"],
            "time": entry["time"],
        }

    def toolbox_entries(self) -> list[Json]:
        """Route 13 (REQ-API-073): every entry that is not retired, sorted by ID.

        The loop controllers are the IDs starting with `control.`.
        """
        found = ((tid, self.toolbox.look_up(tid)) for tid in self.toolbox.offer())
        return [
            {
                "id": tid,
                "trust": entry["trust"],
                "lifecycle": entry["lifecycle"],
                "controller": tid.startswith("control."),
            }
            for tid, entry in found
        ]

    def sent_graph(self, graph_id: str, body: object) -> tuple[Json, Json]:
        """The graph a request describes, with the stored one.

        The sent steps and connections under the stored header; `description` and the
        header fields of the stored kind taken when sent, a header field of another kind
        refused (IF-104 v2 save body, v3 graph body).
        """
        stored = self.read_graph(graph_id)
        graph = _sent_body(body)
        allowed = KIND_HEADER_FIELDS.get(stored["graph"].get("kind", "workflow"), ())
        for field in HEADER_FIELDS:
            if field in graph and field not in allowed:
                # REQ-API-076: a workflow header stays as CORE stores it
                raise RefusedError(HTTP_BAD_REQUEST, "bad_request", field=field)
        header = {
            k: v for k, v in stored["graph"].items() if k not in ("nodes", "edges")
        }
        # taken when sent, kept when not (IF-104 v3 graph body)
        sent = {k: graph[k] for k in ("description", *allowed) if k in graph}
        merged = {**header, **sent, "nodes": graph["nodes"], "edges": graph["edges"]}
        return stored, merged


def _sent_body(body: object) -> Json:
    """The `graph` of a request body with lists of steps and connections."""
    graph = body.get("graph") if is_dict(body) else None
    if (
        not is_dict(graph)
        or not isinstance(graph.get("nodes"), list)
        or not _connections_with_ids(graph.get("edges"))
    ):
        raise RefusedError(HTTP_UNPROCESSABLE, "invalid", detail="graph")
    return graph


def _connections_with_ids(edges: object) -> bool:
    """A list whose connection objects carry a text `id`.

    derive() keys them by it and broke with a 500 (REQ-API-048, V-5); every other wrong
    form of a step or connection is answered by the rule report (`rules_broken`) as
    before.
    """
    return is_list(edges) and all(
        not is_dict(e) or isinstance(e.get("id"), str) for e in edges
    )


def _finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def a_place(xy: object) -> bool:
    """A place of the arrangement body: x and y finite numbers, a boolean is none.

    IF-104 v2, REQ-API-048.
    """
    return is_dict(xy) and _finite_number(xy.get("x")) and _finite_number(xy.get("y"))


def _is_new_id(value: object, id_max_chars: int) -> TypeGuard[str]:
    """An ID of 1 to `id_max_chars` safe characters that is not `.` or `..`."""
    return (
        isinstance(value, str)
        and 1 <= len(value) <= id_max_chars
        and graph_service_constants.GRAPH_ID_CHARACTERS.fullmatch(value) is not None
        and value not in graph_service_constants.GRAPH_ID_RESERVED
    )


def _is_version(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _rounded(positions: Json, steps: set[str]) -> Json:
    """The places of the known steps, rounded; a wrong place is refused."""
    kept: Json = {}
    for step, xy in positions.items():
        if step in steps:
            if not a_place(xy):
                raise RefusedError(HTTP_UNPROCESSABLE, "invalid", detail=step)
            kept[step] = {"x": round(xy["x"]), "y": round(xy["y"])}
    return kept


@dataclass(frozen=True)
class _Copy:
    """What a copy_step body asks."""

    step: str
    target: str
    name: Any
    version: int | None


def _copy_request(body: object) -> _Copy:
    asked: Json = body if is_dict(body) else {}
    step, target = asked.get("step"), asked.get("target")
    name, version = asked.get("name"), asked.get("version")
    if not isinstance(step, str) or not isinstance(target, str):
        raise RefusedError(HTTP_UNPROCESSABLE, "invalid", detail="step and target")
    if version is not None and not _is_version(version):
        raise NotFoundError("version")
    return _Copy(step, target, name, version)


def _new_name(asked: _Copy, graph_id: str) -> str:
    """The name of the copied step; refused when empty, with `/`, or in the source."""
    name = asked.step if asked.name is None else asked.name
    if not isinstance(name, str) or not name or "/" in name:
        raise RefusedError(HTTP_UNPROCESSABLE, "invalid", detail="name")
    if asked.target == graph_id:
        raise RefusedError(HTTP_UNPROCESSABLE, "same_graph")
    return name


def _step_data(source: Json, stored: Json, step: str, name: str) -> Json:
    """A copy of the data of `step` of `source`, for a step `name` new in `stored`."""
    node = next((n for n in source["nodes"] if n["id"] == step), None)
    if node is None:
        raise NotFoundError("step")
    if any(n["id"] == name for n in stored["graph"]["nodes"]):
        raise RefusedError(HTTP_CONFLICT, "name_taken", name=name)
    # a deep copy: a later change of either step leaves the other as it was
    # (REQ-API-096)
    return deepcopy(_data(node))


def _asked_step(body: object) -> str:
    step = body.get("step") if is_dict(body) else None
    if not isinstance(step, str):
        raise RefusedError(HTTP_UNPROCESSABLE, "invalid", detail="step")
    return step


def _step_trust_refused(error: ToolboxError) -> Exception:
    """The refusal of the toolbox as the errors table of IF-104 v5 names it."""
    if error.code == "owner_only":
        return RefusedError(HTTP_FORBIDDEN, "not_owner")
    if error.code == "unknown_step":
        return NotFoundError("step")
    # the refusals that name the step; `invalid` is told apart by its rule
    named = STEP_REFUSALS.get(error.rule or error.code)
    if named is None:
        return error
    status, code = named
    return RefusedError(status, code, step=error.detail)


def _tool_trust_set(toolbox: Toolbox, trust: str, account: str) -> Json:
    toolbox.set_trust(CODE_TOOL, trust, account)
    return {"id": CODE_TOOL, "trust": trust, "by": account}


# two creations of one new ID at once give one version and one refusal; the lock is
# the process's, so it holds for every writer of it
_CREATING = threading.Lock()


def _empty_graph(graph_id: str, kind: str, body: Json) -> Json:
    """The graph with no steps and no connections of `kind` (IF-104 v4 route 15)."""
    description = body.get("description")
    graph: Json = {
        "id": graph_id,
        "context_graph_id": "",
        "testbench_id": "",
        "description": description if isinstance(description, str) else "",
        "nodes": [],
        "edges": [],
    }
    if kind == "workflow":  # a workflow graph keeps the shape it had before
        return graph
    graph["kind"] = kind
    if kind == "context":
        graph.update(categories=[], relations=[])
    return graph


class GraphWriter:
    """The routes that check or change (REQ-API-031 to 037, 041, 044, 048).

    A new version authored by the account with its record of changes, or a refusal that
    writes nothing.
    """

    def __init__(self, backend: Backend, reader: GraphReader) -> None:
        """Keep the storage of the backend and the reader."""
        self.storage, self.reader = Storage(backend), reader

    def check(self, graph_id: str, body: object) -> Json:
        """The rule report of a working copy under the stored graph's kind.

        Nothing is stored (REQ-API-031). With no rule broken also the record check's
        refusal as `refused`, so the page withholds Keep before Keep refuses (TD-120's
        target, D-656; only then, D-657 Q-5).
        """
        graph = self.reader.sent_graph(graph_id, body)[1]
        rules = graph_rule_set.rule_report(graph)
        model = graph_model.GraphModel
        refused = None if rules else model(self.storage).record_refusal(graph)
        return {"rules": rules, **({"refused": refused} if refused else {})}

    def trust_step(
        self,
        graph_id: str,
        body: object,
        account: str,
        is_owner: Callable[[str], bool],
    ) -> Json:
        """Route 16: trust a code step with its content in the current version.

        The graph gets no new version; a refusal writes nothing.

        Requirements: REQ-CODE-001, REQ-CODE-002, REQ-CODE-017.
        """
        trust = _toolbox(self.storage, is_owner).trust_step
        return self._step_trust(trust, graph_id, body, account)

    def untrust_step(
        self,
        graph_id: str,
        body: object,
        account: str,
        is_owner: Callable[[str], bool],
    ) -> Json:
        """Route 17: take the trust in a code step back; the earlier records stay.

        Requirements: REQ-CODE-002, REQ-CODE-004, REQ-CODE-017.
        """
        untrust = _toolbox(self.storage, is_owner).untrust_step
        return self._step_trust(untrust, graph_id, body, account)

    def trust_tool(
        self, tool_id: str, account: str, is_owner: Callable[[str], bool]
    ) -> Json:
        """Route 18: trust the code tool; an entry the store lacks is made first.

        No step gets step trust from it (D-729).

        Requirements: REQ-CODE-021.
        """
        toolbox = self._code_tool_box(tool_id, account, is_owner)
        toolbox.seed_code_tool()
        return _tool_trust_set(toolbox, "trusted", account)

    def untrust_tool(
        self, tool_id: str, account: str, is_owner: Callable[[str], bool]
    ) -> Json:
        """Route 19: take the trust in the code tool back; step trust stays.

        Requirements: REQ-CODE-021.
        """
        toolbox = self._code_tool_box(tool_id, account, is_owner)
        if _marks({"toolbox_id": tool_id}, toolbox)["trust"] != "trusted":
            raise RefusedError(HTTP_CONFLICT, "not_trusted", id=tool_id)
        return _tool_trust_set(toolbox, "untrusted", account)

    def _code_tool_box(
        self, tool_id: str, account: str, is_owner: Callable[[str], bool]
    ) -> Toolbox:
        """The toolbox for a change of the code tool's trust, by the owner only.

        The toolbox lets any account take trust back; these routes do not.
        """
        if not is_owner(account):
            raise RefusedError(HTTP_FORBIDDEN, "not_owner")
        if tool_id != CODE_TOOL:
            raise RefusedError(HTTP_UNPROCESSABLE, "not_code_tool", id=tool_id)
        return _toolbox(self.storage, is_owner)

    def _step_trust(
        self,
        call: Callable[[Json, str, str], Json],
        graph_id: str,
        body: object,
        account: str,
    ) -> Json:
        step = _asked_step(body)
        graph = self.reader.read_graph(graph_id)["graph"]
        try:
            return call(graph, step, account)
        except ToolboxError as error:
            raise _step_trust_refused(error) from error

    def editable(self, graph_id: str) -> None:
        """The guard of save and restore, before the body (REQ-API-074, 075, ASM-12).

        The stored kind against the same answer as route 12.
        """
        head = stored_call(self.storage.get, "graphs", graph_id)
        kind = head["doc"]["data"]["kind"]
        entry = graph_profiles.kinds_answer()["kinds"].get(kind)
        if entry is None:
            raise RefusedError(HTTP_UNPROCESSABLE, "unknown_kind", kind=kind)
        if not entry["editable"]:
            raise RefusedError(
                HTTP_UNPROCESSABLE, "not_editable", kind=kind, reason=entry["reason"]
            )

    def save(self, graph_id: str, body: Json, author: str) -> Json:
        """Keep the sent graph as a new version, or refuse."""
        self.editable(graph_id)
        stored, graph = self.reader.sent_graph(graph_id, body)
        current = stored["current"]
        expected = body.get("expected_version")
        if expected is not None and expected != current:
            raise RefusedError(HTTP_CONFLICT, "conflict", current=current)
        if body.get("changes") is None:
            kind, entries_of = "derived", lambda: derive(stored["graph"], graph)
        else:
            kind, entries_of = (
                "editor",
                lambda: editor_entries(stored["graph"], graph, body["changes"]),
            )
        kept = keep(
            self.storage,
            graph_id,
            stored,
            graph,
            author=author,
            kind=kind,
            entries_of=entries_of,
        )
        if kept is None:
            return {"version": current, "changed": False, "logged": None, "entries": 0}
        version, entries, logged = kept
        return {
            "version": version,
            "changed": True,
            "logged": logged,
            "entries": entries,
        }

    def create(self, body: object, author: str, id_max_chars: int) -> Json:
        """Store an empty graph of the sent kind as version 1, or refuse (route 15).

        The refusals come in the order of the contract: the ID, the kind (not a text,
        unknown, not editable), the ID in use, then the rules and record checks as a
        save does. A refusal writes nothing.
        """
        sent: Json = body if is_dict(body) else {}
        graph_id, kind = sent.get("id"), sent.get("kind")
        if not _is_new_id(graph_id, id_max_chars):
            raise RefusedError(HTTP_UNPROCESSABLE, "invalid", detail="id")
        if not isinstance(kind, str):
            raise RefusedError(HTTP_UNPROCESSABLE, "invalid", detail="kind")
        entry = graph_profiles.kinds_answer()["kinds"].get(kind)
        if entry is None:
            raise RefusedError(HTTP_UNPROCESSABLE, "unknown_kind", kind=kind)
        if not entry["editable"]:
            raise RefusedError(
                HTTP_UNPROCESSABLE, "not_editable", kind=kind, reason=entry["reason"]
            )
        with _CREATING:
            if self._stored(graph_id):
                raise RefusedError(HTTP_CONFLICT, "graph_exists")
            version, _ = graph_edit.keep_first(
                self.storage, graph_id, _empty_graph(graph_id, kind, sent), author
            )
        return {"graph": graph_id, "kind": kind, "version": version}

    def _stored(self, graph_id: str) -> bool:
        try:
            self.storage.get("graphs", graph_id)
        except StorageError as err:
            if err.code == "not_found":
                return False
            raise
        return True

    def restore(self, graph_id: str, body: object, author: str) -> Json:
        """The content of an earlier version as a new version with a `restore` entry.

        Nothing is deleted (REQ-API-041).
        """
        self.editable(graph_id)
        asked: Json = body if is_dict(body) else {}
        version: Any = asked.get("version")
        if not _is_version(version):
            raise NotFoundError("version")
        reason: Any = asked.get("reason")
        reason = reason.strip() if isinstance(reason, str) and reason.strip() else None
        return restore_version(self.storage, graph_id, version, author, reason)

    def save_arrangement(self, graph_id: str, body: object, author: str) -> Json:
        """The places of the graph's steps as the one arrangement record of the graph.

        Rounded; places of unknown steps ignored (REQ-API-044).
        """
        steps = {n["id"] for n in self.reader.read_graph(graph_id)["graph"]["nodes"]}
        positions = body.get("positions") if is_dict(body) else None
        if not is_dict(positions):
            raise RefusedError(HTTP_UNPROCESSABLE, "invalid", detail="positions")
        kept = _rounded(positions, steps)
        record = {"graph": graph_id, "positions": kept}
        saved = self.storage.put("arrangements", graph_id, record, author)
        return {"version": saved["version"], "saved": len(kept)}

    def copy_step(self, graph_id: str, body: object, author: str) -> Json:
        """Route 14 (REQ-API-096 to 100).

        Step `step` of `graph_id` (of `version`, default the current one) as a new step
        `name` of `target` with the same data and no connection, kept as route 9 keeps a
        version, with one `add_step` entry; the refusals in IF-104 v3's one order
        (A-270, D-804): the kinds of both graphs before the name, so two kinds are
        refused also with an empty name.
        """
        asked = _copy_request(body)
        # the kind is the stored graph's, so the kind refusals precede the version
        # (IF-104 v3)
        current = self.reader.read_graph(graph_id)["graph"]
        stored = self.reader.read_graph(asked.target)
        from_kind = current.get("kind", "workflow")
        to_kind = stored["graph"].get("kind", "workflow")
        if from_kind != to_kind:
            raise RefusedError(
                HTTP_UNPROCESSABLE,
                "kinds_differ",
                from_kind=from_kind,
                to_kind=to_kind,
            )
        self.editable(asked.target)
        name = _new_name(asked, graph_id)
        source = current
        if asked.version is not None:
            source = self.reader.read_graph(graph_id, asked.version)["graph"]
        data = _step_data(source, stored, asked.step, name)
        nodes = [*stored["graph"]["nodes"], {"id": name, "data": data}]
        graph = {**stored["graph"], "nodes": nodes}
        entry = {
            "op": "add_step",
            "target": name,
            "before": None,
            "after": deepcopy(data),
            "reason": None,
        }
        kept = keep(
            self.storage,
            asked.target,
            stored,
            graph,
            author=author,
            kind="editor",
            entries_of=lambda: [entry],
        )
        # never None: a graph with one step more is another content
        version = cast("tuple[int, int, bool]", kept)[0]
        return {
            "graph": asked.target,
            "step": name,
            "version": version,
            "changed": True,
        }


class BuilderRefusedError(Exception):
    """A build the service does not start.

    The status and error code of IF-106, and a detail for a refused document.
    """

    def __init__(self, status: int, code: str, detail: str | None = None) -> None:
        """Keep the status, the code and the detail."""
        super().__init__(code)
        self.status, self.code, self.detail = status, code, detail


# the former name, the same class
BuilderRefused = BuilderRefusedError


@dataclass(frozen=True)
class _Job:
    """One accepted build."""

    run: str
    name: str
    data: bytes
    graph_id: str
    model: str
    items: list[tuple[str, str]]
    account: str


class BuilderRuns:
    """The build runs of IF-106 on `backend` (an IF-102 backend).

    `build(name, data, graph_items, model) -> IF-107 record` is the run's seam; without
    it a run fails (`no_builder`) because the model is wired by the app, not here. On
    success one new version of the chosen context graph holds the accepted proposals
    marked proposed. The state is in memory; the lock also keeps two runs on one graph
    from saving over each other's version.
    """

    def __init__(self, backend: Backend, build: Build | None = None) -> None:
        """Keep the backend and the seam; no run yet."""
        self.backend, self.build = backend, build
        self.runs: dict[str, Json] = {}
        self.lock = threading.Lock()

    def start(
        self, name: str, data: bytes, graph_id: str, model: str, account: str
    ) -> str:
        """Check the build, start the run in the background and return its ID.

        BuilderRefused before anything starts.
        """
        try:
            # the refusals of REQ-CGB-007, 008 before anything starts
            context_builder.read_document(name, data)
        except context_builder.RefusedError as err:
            raise BuilderRefusedError(HTTP_UNPROCESSABLE, err.code, err.detail) from err
        graph = self._context_graph(graph_id, account)
        if model not in BUILD_MODELS:
            raise BuilderRefusedError(HTTP_UNPROCESSABLE, "bad_model")
        items = [
            (n["id"], n["data"].get("name", ""))
            for n in graph["nodes"]
            if n["data"].get("type") == "item"
        ]
        run = uuid.uuid4().hex
        self.runs[run] = {"state": "running"}
        job = _Job(run, name, data, graph_id, model, items, account)
        threading.Thread(target=self._run, args=(job,), daemon=True).start()
        return run

    def _context_graph(self, graph_id: str, account: str) -> Json:
        try:
            model = graph_model.GraphModel(Storage(self.backend), account)
            graph = model.read_graph(graph_id)
        except StorageError as err:
            if err.code != "not_found":
                raise
            graph = None
        if graph is None or graph.get("kind") != "context":
            raise BuilderRefusedError(HTTP_NOT_FOUND, "unknown_graph")
        return graph

    def result(self, run: str) -> Json | None:
        """The state of a run, or None for a run nobody started."""
        return self.runs.get(run)

    def _run(self, job: _Job) -> None:
        try:
            result = self._built(job)
        # a failed run is its answer, never a crashed thread nobody sees (IF-106
        # `failed`)
        except Exception as err:
            result = {"state": "failed", "error": str(err) or type(err).__name__}
        self.runs[job.run] = result

    def _built(self, job: _Job) -> Json:
        if self.build is None:
            raise RuntimeError("no_builder")
        record = self.build(job.name, job.data, job.items, job.model)
        # the marks name the bytes this route received
        record["document"]["sha256"] = hashlib.sha256(job.data).hexdigest()
        with self.lock:
            version = self._save(job, record)
        return {
            "state": "done",
            "result": record,
            "graph": job.graph_id,
            "version": version,
        }

    def _save(self, job: _Job, record: Json) -> Any:
        """The record's proposals as a new version of the context graph; its number."""
        models = graph_model.GraphModel(Storage(self.backend), job.account)
        graph = models.read_graph(job.graph_id)
        number = models.graph_versions(job.graph_id)[-1]["version"]
        header = {
            "categories": graph.get("categories", []),
            "relations": graph.get("relations", []),
        }
        before = {
            "version": number,
            "header": header,
            "nodes": graph["nodes"],
            "edges": graph["edges"],
        }
        after = context_builder.saved_version(before, record, job.run)
        content = {"nodes": after["nodes"], "edges": after["edges"]}
        saved = models.save_graph({**graph, **after["header"], **content})
        if not saved.saved:
            reason = saved.rule or saved.detail or "the rules of the context kind"
            raise RuntimeError(f"save refused: {reason}")
        return saved.version
