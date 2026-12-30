# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.
"""What a code step of a graph is and which content the owner trusts (IF-203 v6).

Pure functions on a graph as the stored form gives it (`nodes`, `edges`); nothing here
reads a store or knows an account. The rules of trust are the toolbox's.
"""

import hashlib
import json
from typing import Any

from .constants import CODE_ROLE, CODE_TOOL, SETTINGS_INPUT, SETTINGS_ROLE
from .json_types import Json

__all__ = [
    "CodeCheck",
    "code_data",
    "code_input",
    "code_step_ids",
    "fingerprint",
    "has_step",
    "is_well_formed",
    "tool_id",
]


class CodeCheck(list[Json]):
    """The code steps that may not run, each {"step", "reason"}: a plain list.

    `ran` says for the run record what each code step runs with, {"step",
    "fingerprint", "changed_since_trusted"}; None when a step is refused or the graph
    has no code step.

    Requirements: REQ-CODE-006, REQ-CODE-016.
    """

    ran: list[Json] | None = None


def _data(item: Json) -> Json:
    return item.get("data") or {}


def _role(edge: Json) -> Any:
    return _data(edge).get("role")


def _values(graph: Json, step_id: str, role: str) -> list[Any]:
    """The values of the steps joined to a step by a connection of `role`."""
    values = {node["id"]: _data(node).get("value") for node in graph["nodes"]}
    return [
        values[edge["from"]]
        for edge in graph["edges"]
        if edge["to"] == step_id and _role(edge) == role
    ]


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


def _names(edges: list[Json]) -> list[str]:
    """The sorted names the connections give their values."""
    return sorted(_data(edge).get("as", "") for edge in edges)


def has_step(graph: Json, step_id: str) -> bool:
    """Whether the graph has a step of this ID."""
    return any(node["id"] == step_id for node in graph["nodes"])


def tool_id(graph: Json, step_id: str) -> Any:
    """The ID of the tool a step names, None when it names none."""
    step = next(node for node in graph["nodes"] if node["id"] == step_id)
    return _data(step).get("toolbox_id")


def code_step_ids(graph: Json) -> list[str]:
    """The code steps in the order of the graph.

    A step with a connection of role `code`, or one that names the shipped code tool.

    Requirements: D-426, D-729.
    """
    coded = {edge["to"] for edge in graph["edges"] if _role(edge) == CODE_ROLE}
    return [
        node["id"]
        for node in graph["nodes"]
        if node["id"] in coded or _data(node).get("toolbox_id") == CODE_TOOL
    ]


def is_well_formed(graph: Json, step_id: str) -> bool:
    """Whether exactly one connection of role `code` comes in, from a data step.

    Requirements: REQ-CODE-008.
    """
    sources = [
        edge["from"]
        for edge in graph["edges"]
        if edge["to"] == step_id and _role(edge) == CODE_ROLE
    ]
    data_steps = {n["id"] for n in graph["nodes"] if _data(n).get("type") == "data"}
    return len(sources) == 1 and sources[0] in data_steps


def code_input(graph: Json, step_id: str) -> tuple[str, Any]:
    """The input name and the stored code text of a well formed code step.

    The name is the one the runner hands the value over with.
    """
    edge = next(
        edge
        for edge in graph["edges"]
        if edge["to"] == step_id and _role(edge) == CODE_ROLE
    )
    name = _data(edge).get("as", edge["from"])
    return name, _values(graph, step_id, CODE_ROLE)[0]


def code_data(graph: Json, step_id: str, inputs: Json, settings: Any) -> Json | None:
    """The data of the code: its inputs by name, and its settings when it has any.

    None when the run brought something else than the graph has stored for the code
    text or the settings, the content the fingerprint is of, or when an input has the
    name of the settings.

    Requirements: REQ-CODE-003, REQ-CODE-011, D-745.
    """
    name, text = code_input(graph, step_id)
    data = {key: value for key, value in inputs.items() if key != name}
    if not isinstance(text, str) or inputs.get(name) != text:
        return None
    stored = _values(graph, step_id, SETTINGS_ROLE)
    if not stored:
        return data
    # the runner hands over {} for settings without a value; as JSON, as the
    # fingerprint compares them: true is not 1
    expected: Any = {} if stored[0] is None else stored[0]
    if SETTINGS_INPUT in data or _json(settings) != _json(expected):
        return None
    return {**data, SETTINGS_INPUT: settings}


def fingerprint(graph: Json, step_id: str) -> str:
    """The SHA-256 of what decides what a code step runs, as 64 hex digits.

    Over its code text, its tool ID, its settings and the names of its inputs and
    outputs. Place, description and reason text decide nothing and are left out. The
    parts are one JSON list, so no text can move from one part into the next unseen.

    Requirements: REQ-CODE-003, D-728, D-740.
    """
    code_texts = _values(graph, step_id, CODE_ROLE)
    settings = sorted(_json(value) for value in _values(graph, step_id, SETTINGS_ROLE))
    inputs = [
        edge
        for edge in graph["edges"]
        if edge["to"] == step_id and _role(edge) not in (CODE_ROLE, SETTINGS_ROLE)
    ]
    outputs = [edge for edge in graph["edges"] if edge["from"] == step_id]
    parts = [
        code_texts[0] if code_texts else None,
        tool_id(graph, step_id),
        settings,
        _names(inputs),
        _names(outputs),
    ]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()
