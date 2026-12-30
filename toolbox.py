# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.
"""The toolbox of the Workflow management (N-2.3, G-V2.TOOLBOX T-01 to T-05).

One entry per transform ID, with a trust status and a lifecycle. The toolbox keeps no
state of its own: entries, versions, trust and lifecycle live in the library part
`transforms` of IF-203 v1 (tests: tests/helpers/mocks/if_203_transforms.py), so the real
library of T-06 replaces the mock without a change here.
- Toolbox(library, is_owner, events): `is_owner(account)` says whether an account is the
  owner (REQ-WFM-066), `events.record(event)` takes the event of REQ-WFM-093 (IF-401).
- import_transform(text, author) -> the transform ID; the exchange form is one JSON text
  with id, version, inputs, outputs and code (a field `status` in it is ignored); a text
  that fails the exchange schema raises ToolboxError("invalid_file") naming the first
  problem and stores nothing; an ID that exists with an equal or lower version raises
  ToolboxError("duplicate_id") naming the ID; a higher version replaces the code, keeps
  trust and lifecycle and clears the baseline allowance (REQ-WFM-092, D-229); the code
  text is never compiled or run here (REQ-WFM-053).
- export_transform(id) -> the exchange text; a shipped transform raises
  ToolboxError("not_exportable"), why names "no code text" (REQ-WFM-094).
- look_up(id) -> {"id", "version", "trust", "lifecycle", "reason", "evidence",
  "baseline_allowed", "shipped"}; `reason` says why a transform is untrusted.
- set_trust(id, value, account), set_lifecycle(id, value, account, evidence=None,
  allow_baseline=False): a value outside the lists raises ToolboxError("invalid_trust"
  or "invalid_lifecycle") and the status stays as it was; trusted by an account that is
  not the owner raises ToolboxError("owner_only").
- `tested` without evidence raises ToolboxError("evidence_missing"); allow_baseline by
  an account that is not the owner raises ToolboxError("owner_only") (REQ-WFM-095);
  allow_baseline with another lifecycle than retired raises
  ToolboxError("allowance_needs_retired"), and any other lifecycle change clears the
  allowance (D-229).
- every call that names an ID not in the toolbox raises ToolboxError("not_found") (F8);
  a failure of the event store or the library while importing raises
  ToolboxError("store_failed") (N2).
- offer() -> the sorted IDs a new graph may pick (retired ones left out, REQ-WFM-070).
- run(id, args, as_baseline=False) -> the result of the code text's run(args); an
  untrusted transform raises ToolboxError("untrusted") unless it is retired, runs as the
  baseline of a check and has the owner's allowance (REQ-WFM-091); a retired one raises
  ToolboxError("retired") unless as_baseline (REQ-WFM-068).
- run_stage(id, inputs, outputs, node) -> the result of the code text's
  stage(inputs, outputs, node), under the same trust and lifecycle rules as run (A-124);
  an entry without stage raises ToolboxError("no_stage").
- Toolbox(..., trusted_code=False) refuses the run of every trusted transform with
  ToolboxError("trusted_code_off") (IF-406 v2, REQ-KOK-045); an untrusted one is
  "untrusted" as before.
- fingerprint(graph, step_id), trust_step, untrust_step, step_trust, step_trust_history,
  changed_since_trusted and run_check: the owner's trust in one code step of a graph
  (IF-203 v6, A-262), apart from the trust of its tool. The graph is passed as a value;
  only the owner writes, ToolboxError("owner_only") for any other account;
  "unknown_step", "invalid" with rule "not_code_step" and "not_trusted" name the step
  as detail.
- Toolbox(..., sandbox=None): where code steps run, an object with `available` and
  run(code, data) (D-741). seed_code_tool() puts the entry code.python, untrusted;
  run_code_step(graph, step_id, inputs, settings) -> the result of the step's code
  text in the sandbox (REQ-CODE-010 to 012).
ToolboxError has `code` and `why` (a text for the person); `rule` and `detail` where the
contract names them.
- seed_shipped(nodes_dir): see the method (REQ-WFM-056); shipped entries hold thin code
  text that calls common_operations (T-CV-03b).
"""

import builtins
import inspect
import json
import time
import types
from collections.abc import Callable, Mapping
from typing import Any, Protocol, TypedDict, Unpack

import jsonschema

from . import code_steps, common_operations
from .code_steps import CodeCheck
from .constants import (
    CODE_TOOL,
    CODE_TOOL_WHY,
    CONTROL_CODE,
    CONTROLS,
    EXCHANGE_SCHEMA,
    IMPORT_OPS,
    LIFECYCLE,
    MALFORMED_CODE_STEP,
    NO_SANDBOX,
    REASON_IMPORTED,
    REASON_UNTRUSTED_BY_ACCOUNT,
    REASON_UNTRUSTED_BY_OWNER,
    REFUSED,
    SHIPPED_AUTHOR,
    SHIPPED_EVIDENCE,
    STEP_UNTRUSTED,
    TOOL_UNTRUSTED,
    TOOLBOX_POSITIONAL,
    TRUST,
)
from .json_types import Json, is_dict
from .keywords import add_positional, check_keywords
from .library_entries import node_entries
from .storage_constants import TIME_FORMAT

__all__ = [
    "CONTROLS",
    "CONTROL_CODE",
    "EXCHANGE_SCHEMA",
    "IMPORT_OPS",
    "LIFECYCLE",
    "REASON_IMPORTED",
    "REASON_UNTRUSTED_BY_ACCOUNT",
    "REASON_UNTRUSTED_BY_OWNER",
    "REFUSED",
    "SHIPPED_AUTHOR",
    "SHIPPED_EVIDENCE",
    "TRUST",
    "Toolbox",
    "ToolboxError",
    "shipped_code",
]


def _defaults(node: Json, accepted: set[str] | None = None) -> Json:
    """The `params` defaults of a library node as {name: default}.

    With `accepted` (the parameter names of the function) only those it takes: a node
    may declare a param its function lacks.
    """
    params: Json = node.get("params") or {}
    found = {
        name: spec["default"]
        for name, spec in params.items()
        if is_dict(spec) and "default" in spec
    }
    if accepted is None:
        return found
    return {name: value for name, value in found.items() if name in accepted}


def _accepted(function: Callable[..., Any]) -> set[str] | None:
    """The parameter names of a function.

    None when it takes any keyword (a placeholder that the app binds later).
    """
    parameters = inspect.signature(function).parameters.values()
    if any(p.kind is p.VAR_KEYWORD for p in parameters):
        return None
    return {p.name for p in parameters}


def _code_node_text(node: Json, name: str) -> str:
    """The code text of a code node that calls the common function `name`."""
    # an agent's function (MIA's apply_rules) is not in the core's table when the entry
    # is seeded; the name is looked up when the entry runs
    function = common_operations.FUNCTIONS.get(name)
    defaults = _defaults(node, _accepted(function) if function is not None else None)
    return (
        IMPORT_OPS
        + f"\nDEFAULTS = {defaults!r}\n\n\n"
        + "def run(args, settings=None):\n"
        + f"    return ops.call({name!r}, "
        + "{**DEFAULTS, **(settings or {}), **args})\n"
    )


def _model_node_text(node: Json, body: Json) -> str:
    """The code text of a model node: a stage that runs the model step."""
    # as the old runner: a node may have no system text and no schema
    system, schema = body.get("system"), body.get("schema")
    arguments = f"{system!r}, {body['template']!r}, {schema!r}"
    return (
        IMPORT_OPS
        + f"\nDEFAULTS = {_defaults(node)!r}\n\n\n"
        + "def stage(inputs, outputs, node):\n"
        + f"    return ops.model_step({arguments}, {{**DEFAULTS, **inputs}}, "
        + f"retries={body.get('retries', 1)!r})\n"
    )


def shipped_code(node: Json) -> str:
    """The thin code text of a shipped node (T-CV-03b).

    Code nodes call the common module by name, models and tools run as steps with the
    node's data. The `params` defaults of the node are embedded as data and a value in
    the call wins (T-CV-04a, D-253).
    """
    kind, body = node.get("kind"), node.get("body", {})
    if kind == "code" and body.get("function"):
        return _code_node_text(node, body["function"])
    if kind == "model":
        return _model_node_text(node, body)
    if kind == "tool":
        return (
            IMPORT_OPS
            + "\n\ndef stage(inputs, outputs, node):\n"
            + "    return ops.tool_step(inputs)\n"
        )
    why = f"{node['id']} runs only in the old runner: it has no common function."
    return REFUSED.format(why=why)


def _exchange_validator() -> Any:
    """The validator of the exchange form."""
    return jsonschema.Draft202012Validator(dict(EXCHANGE_SCHEMA))


class ToolboxError(Exception):
    """A refusal of the toolbox: `code` names it, `why` is a text for the person."""

    def __init__(
        self,
        code: str,
        why: str = "",
        rule: str | None = None,
        detail: str | None = None,
    ) -> None:
        """Make the error from its code and the text for the person.

        `rule` and `detail` are those of the contract (IF-203 v6), None elsewhere.
        """
        super().__init__(f"{code}: {why}")
        self.code, self.why = code, why
        self.rule, self.detail = rule, detail


class _Library(Protocol):
    """The library part `transforms` of IF-203 v1 as the toolbox uses it."""

    def read(self, kind: str, tid: str, /) -> Json:
        """The latest entry of a transform."""
        ...

    def list_ids(self, kind: str, /) -> list[str]:
        """The IDs of the entries of a kind."""
        ...

    def save(self, kind: str, tid: str, doc: Json, author: str, /) -> Any:
        """Save a new version of an entry."""
        ...

    def set_meta(self, tid: str, author: str, /, **fields: Any) -> Any:
        """Save a new version of the meta record of a transform."""
        ...

    def get_meta(self, tid: str, /) -> Json:
        """The meta record of a transform."""
        ...

    def set_trust(self, tid: str, value: str, account: str, /) -> Any:
        """Set the trust of a transform."""
        ...

    def get_lifecycle(self, tid: str, /) -> str:
        """The lifecycle of a transform."""
        ...

    def put_step_trust(
        self, graph_id: str, step_id: str, doc: Json, author: str, /
    ) -> Any:
        """Write one new version of the trust record of a code step."""
        ...

    def step_trust_history(self, graph_id: str, step_id: str, /) -> list[Json]:
        """The trust records of a code step, oldest first."""
        ...


class _Events(Protocol):
    """Where the toolbox records the replacing of a trusted transform (IF-401)."""

    def record(self, event: Json) -> Any:
        """Take one event."""
        ...


class _SandboxResult(Protocol):
    """What the toolbox reads of a sandbox run (sandbox.SandboxResult)."""

    @property
    def status(self) -> str:
        """`ok`, or why there is no result."""
        ...

    @property
    def result(self) -> Any:
        """What the code set as its result."""
        ...

    @property
    def error(self) -> Json | None:
        """The error with its `message`."""
        ...


class _Sandbox(Protocol):
    """Where the code of a code step runs (D-741)."""

    @property
    def available(self) -> bool:
        """Whether it can run code now."""
        ...

    def run(self, code: str, data: Any = None, /) -> _SandboxResult:
        """Run the code with the data as its input."""
        ...


class ToolboxOptions(TypedDict, total=False):
    """The settings of a `Toolbox` besides its library, owner check and event record."""

    trusted_code: bool
    shipped_author: str
    shipped_evidence: str
    reason_imported: str
    sandbox: _Sandbox | None


class Toolbox:
    """The transforms of the workflow management with their trust and lifecycle."""

    def __init__(
        self,
        library: _Library,
        is_owner: Callable[[str], bool],
        events: _Events,
        *positional: Any,
        **options: Unpack[ToolboxOptions],
    ) -> None:
        """Make the toolbox on a library.

        `trusted_code` False (the setting of kokoro_setup, REQ-KOK-045): no trusted
        transform runs in this agent's process; the untrusted rules are unchanged.
        `shipped_author`, `shipped_evidence` and `reason_imported` are the settings of
        that name (REQ-KOK-037). `sandbox` is where code steps run; without one none
        runs (REQ-CODE-009, D-741).
        """
        given = ToolboxOptions(
            **add_positional(
                "Toolbox.__init__", TOOLBOX_POSITIONAL, positional, options
            )
        )
        check_keywords("Toolbox.__init__", given, ToolboxOptions.__optional_keys__)
        self.library, self.is_owner, self.events = library, is_owner, events
        self.trusted_code = given.get("trusted_code", True)
        self.shipped_author = given.get("shipped_author", SHIPPED_AUTHOR)
        self.shipped_evidence = given.get("shipped_evidence", SHIPPED_EVIDENCE)
        self.reason_imported = given.get("reason_imported", REASON_IMPORTED)
        self.sandbox = given.get("sandbox")

    def _latest(self, tid: str) -> Json:
        self._known(tid)
        return self.library.read("transforms", tid)

    def _known(self, tid: str) -> None:
        # One error type for every caller (F8): the library raises its own type, the
        # mock another, and a caller should handle ToolboxError only.
        if tid not in self.library.list_ids("transforms"):
            raise ToolboxError("not_found", f"{tid} is not in the toolbox.")

    @staticmethod
    def _checked(text: str) -> Json:
        """The parsed exchange file, or ToolboxError("invalid_file") for a problem.

        The error names the first problem.

        Nothing is compiled or run (REQ-WFM-053).
        """
        try:
            file = json.loads(text)
        except ValueError as error:
            raise ToolboxError(
                "invalid_file", f"The file is not JSON: {error}"
            ) from error
        problems = sorted(
            _exchange_validator().iter_errors(file),
            key=lambda e: list(map(str, e.path)),
        )
        if problems:
            raise ToolboxError("invalid_file", problems[0].message)
        # jsonschema counts 1.0 as an integer; the table does not (F3)
        if isinstance(file["version"], float):
            raise ToolboxError(
                "invalid_file", f"{file['version']!r} is not a whole number"
            )
        return file

    def _add(self, doc: Json, author: str) -> None:
        """Store a new transform: its first version, then its meta record."""
        tid = doc["id"]
        try:
            self.library.save("transforms", tid, doc, author)
        except Exception as error:
            raise ToolboxError(
                "store_failed", f"{tid} was not stored: {error}"
            ) from error
        # The entry stands after this save (version 1, untrusted); "was not stored"
        # would be false when only the meta record fails (N4).
        try:
            self.library.set_meta(tid, author, reason=self.reason_imported)
        except Exception as error:
            raise ToolboxError(
                "store_failed",
                f"{tid} was stored without its meta record (its reason is empty): "
                f"{error}",
            ) from error

    def _replace(self, doc: Json, old: Json, author: str) -> None:
        """Replace a transform by a newer version; trust and lifecycle stay."""
        tid, version, old_version = doc["id"], doc["version"], old["doc"]["version"]
        if version <= old_version:
            raise ToolboxError(
                "duplicate_id",
                f"{tid} exists in version {old_version}; "
                f"version {version} is not newer.",
            )
        # The order is on purpose: the event first, so a failing event store refuses the
        # replace instead of leaving new trusted code without a trace (F5); the
        # allowance next, so a failure after it can only take a permission away, never
        # keep one for code the owner has not seen (F1). A failure of the event store or
        # the library is one error type for the caller (N2); an event may then stand
        # without a replace, on purpose.
        try:
            if old["trust"] == "trusted":
                event = {
                    "id": tid,
                    "old_version": old_version,
                    "new_version": version,
                    "author": author,
                }
                self.events.record(event)
            if self.library.get_meta(tid).get("baseline_allowed"):
                # an allowance belongs to the version the owner saw
                self.library.set_meta(tid, author, baseline_allowed=False)
            # trust and lifecycle stay with the meta record (REQ-WFM-092)
            self.library.save("transforms", tid, doc, author)
        except Exception as error:
            raise ToolboxError(
                "store_failed", f"{tid} was not replaced: {error}"
            ) from error

    def import_transform(self, text: str, author: str) -> str:
        """Import an exchange file as a new transform or a newer version; the ID."""
        file = self._checked(text)
        tid = file["id"]
        # `status` of the file is dropped: what a file says about its own trust never
        # counts (REQ-WFM-052).
        doc = {key: file[key] for key in ("id", "version", "inputs", "outputs", "code")}
        if tid not in self.library.list_ids("transforms"):
            self._add(doc, author)
        else:
            self._replace(doc, self._latest(tid), author)
        return tid

    def export_transform(self, tid: str) -> str:
        """The exchange text of a transform that is not shipped."""
        self._known(tid)
        if self.library.get_meta(tid).get("shipped"):
            raise ToolboxError(
                "not_exportable",
                f"{tid} ships with {self.shipped_author} and has no code text to"
                " export.",
            )
        return json.dumps(self._latest(tid)["doc"], sort_keys=True)

    def look_up(self, tid: str) -> Json:
        """What the toolbox knows of a transform."""
        entry, meta = self._latest(tid), self.library.get_meta(tid)
        untrusted = entry["trust"] == "untrusted"
        return {
            "id": tid,
            "version": entry["doc"]["version"],
            "trust": entry["trust"],
            "lifecycle": entry["lifecycle"],
            "reason": meta.get("reason", "") if untrusted else "",
            "evidence": meta.get("evidence"),
            "baseline_allowed": meta.get("baseline_allowed", False),
            "shipped": meta.get("shipped", False),
        }

    def offer(self) -> list[str]:
        """The sorted IDs a new graph may pick (retired ones left out)."""
        return sorted(
            tid
            for tid in self.library.list_ids("transforms")
            if self.library.get_lifecycle(tid) != "retired"
        )

    def set_trust(self, tid: str, value: str, account: str) -> None:
        """Set the trust of a transform.

        Only the owner trusts; any account may take trust back.
        """
        self._known(tid)
        if value not in TRUST:
            raise ToolboxError(
                "invalid_trust", f"Trust is untrusted or trusted, not {value!r}."
            )
        if value == "trusted" and not self.is_owner(account):
            # Exception to CON-6 (A-89): only the owner trusts code; any account may
            # take trust back (REQ-WFM-054).
            raise ToolboxError(
                "owner_only", "Only the owner may mark a transform as trusted."
            )
        if value == "untrusted" and self._latest(tid)["trust"] == "trusted":
            # the reason says who took the trust back (REQ-WFM-090); the import text
            # would be wrong here, and a shipped entry has none. An entry that is
            # untrusted already keeps its reason (N1): it was never trusted, so "took
            # back" would be false.
            by_owner = self.is_owner(account)
            reason = (
                REASON_UNTRUSTED_BY_OWNER if by_owner else REASON_UNTRUSTED_BY_ACCOUNT
            )
            self.library.set_meta(tid, account, trust=value, reason=reason)
        else:
            self.library.set_trust(tid, value, account)

    # --- the owner's trust in a code step of a graph (IF-203 v6, A-262) ---

    @staticmethod
    def _known_step(graph: Json, step_id: str) -> None:
        if not code_steps.has_step(graph, step_id):
            raise ToolboxError(
                "unknown_step", f"The graph has no step {step_id}.", detail=step_id
            )

    @staticmethod
    def fingerprint(graph: Json, step_id: str) -> str:
        """The fingerprint of what a code step runs, 64 hex digits (REQ-CODE-003)."""
        Toolbox._known_step(graph, step_id)
        return code_steps.fingerprint(graph, step_id)

    def _put_step_trust(
        self, graph: Json, step_id: str, fingerprint: str | None, account: str
    ) -> Json:
        """Write the trust record of a step with the account and the time of now."""
        now = time.strftime(TIME_FORMAT, time.gmtime())
        record: Json = {"fingerprint": fingerprint, "by": account, "time": now}
        self.library.put_step_trust(graph["id"], step_id, record, account)
        return record

    def _owned_step(self, graph: Json, step_id: str, account: str) -> None:
        """Refuse an account that is not the owner, then a step that is not there."""
        if not self.is_owner(account):
            raise ToolboxError("owner_only", "Only the owner trusts a code step.")
        self._known_step(graph, step_id)

    def trust_step(self, graph: Json, step_id: str, account: str) -> Json:
        """Trust a code step with the content it has in `graph`.

        Requirements: REQ-CODE-001, REQ-CODE-002.
        """
        self._owned_step(graph, step_id, account)
        if not code_steps.is_well_formed(graph, step_id):
            raise ToolboxError(
                "invalid",
                f"{step_id} is not a step with one code text.",
                rule="not_code_step",
                detail=step_id,
            )
        content = code_steps.fingerprint(graph, step_id)
        record = self._put_step_trust(graph, step_id, content, account)
        return {"graph": graph["id"], "step": step_id, "trusted": True, **record}

    def untrust_step(self, graph: Json, step_id: str, account: str) -> Json:
        """Take the trust back; the earlier records stay readable.

        Requirements: REQ-CODE-002, REQ-CODE-004.
        """
        self._owned_step(graph, step_id, account)
        if self.step_trust(graph["id"], step_id) is None:
            raise ToolboxError(
                "not_trusted", f"{step_id} is not trusted.", detail=step_id
            )
        record = self._put_step_trust(graph, step_id, None, account)
        return {
            "graph": graph["id"],
            "step": step_id,
            "trusted": False,
            "by": record["by"],
            "time": record["time"],
        }

    def step_trust_history(self, graph_id: str, step_id: str) -> list[Json]:
        """The trust records of a step, oldest first; a take-back has no fingerprint."""
        return self.library.step_trust_history(graph_id, step_id)

    def step_trust(self, graph_id: str, step_id: str) -> Json | None:
        """The current trust record of a step, None when it is not trusted."""
        history = self.step_trust_history(graph_id, step_id)
        return history[-1] if history and history[-1]["fingerprint"] else None

    def changed_since_trusted(self, graph: Json, step_id: str) -> bool:
        """Whether a trusted code step runs something else than what was trusted.

        False for a step that is not a well formed code step (D-720).

        Requirements: REQ-CODE-014.
        """
        if not code_steps.is_well_formed(graph, step_id):
            return False
        record = self.step_trust(graph["id"], step_id)
        content = code_steps.fingerprint(graph, step_id)
        return record is not None and record["fingerprint"] != content

    def _tool_trusted(self, tid: Any) -> bool:
        """Whether the toolbox has the tool and it is trusted."""
        known = tid in self.library.list_ids("transforms")
        return known and self._latest(tid)["trust"] == "trusted"

    def _step_refusal(
        self, graph: Json, step_id: str, sandbox_available: bool
    ) -> str | None:
        """The first reason why a code step may not run, None when it may."""
        tool = code_steps.tool_id(graph, step_id)
        demands = (
            (MALFORMED_CODE_STEP, code_steps.is_well_formed(graph, step_id)),
            (NO_SANDBOX, sandbox_available),
            (TOOL_UNTRUSTED, self._tool_trusted(tool)),
            (STEP_UNTRUSTED, self.step_trust(graph["id"], step_id) is not None),
        )
        return next((why for why, met in demands if not met), None)

    def run_check(self, graph: Json, sandbox_available: bool = True) -> CodeCheck:
        """The code steps that may not run, in the order of the graph, each with why.

        Asked once before any step. Only the records count: a `trusted` in the graph's
        own data is not read, and a step changed since it was trusted is not refused.
        `sandbox_available`: whether a sandbox can run code now, as the caller found.
        When none is refused, `ran` of the answer says what each runs with.

        Requirements: REQ-CODE-005 to REQ-CODE-009, REQ-CODE-015, REQ-CODE-016.
        """
        steps = code_steps.code_step_ids(graph)
        refusals = (
            (step_id, self._step_refusal(graph, step_id, sandbox_available))
            for step_id in steps
        )
        check = CodeCheck(
            {"step": step, "reason": why} for step, why in refusals if why
        )
        if steps and not check:
            check.ran = [
                {
                    "step": step_id,
                    "fingerprint": code_steps.fingerprint(graph, step_id),
                    "changed_since_trusted": self.changed_since_trusted(graph, step_id),
                }
                for step_id in steps
            ]
        return check

    def run_code_step(
        self, graph: Json, step_id: str, inputs: Json, settings: Any
    ) -> Any:
        """The result of a code step: its code text run in the sandbox.

        `inputs` are the step's inputs by name, the code text among them; the others
        are the data of the code, with `settings` under that name when the step has a
        settings connection. Only the text and the settings stored in `graph` run, the
        ones the fingerprint is of: when the run brought others, the step fails. The
        refusals of `run_check` hold here too, for a runner that did not ask it.

        Raises:
            ToolboxError: If the step may not run, or the sandbox gave no result.

        Requirements: REQ-CODE-011, REQ-CODE-012.
        """
        self._known_step(graph, step_id)
        sandbox = self.sandbox
        available = sandbox is not None and sandbox.available
        why = self._step_refusal(graph, step_id, available)
        if sandbox is None or why:
            raise ToolboxError(
                why or NO_SANDBOX, f"{step_id} does not run.", detail=step_id
            )
        self._runnable(code_steps.tool_id(graph, step_id), as_baseline=False)
        data = code_steps.code_data(graph, step_id, inputs, settings)
        if data is None:
            raise ToolboxError(
                "not_as_stored",
                f"The code text or the settings of {step_id} are not those stored in"
                " the graph, or an input is named settings beside its settings.",
                detail=step_id,
            )
        ran = sandbox.run(code_steps.code_input(graph, step_id)[1], data)
        if ran.status != "ok":
            message = (ran.error or {}).get("message", "")
            raise ToolboxError(
                "code_failed", f"{step_id}: {ran.status}: {message}", detail=step_id
            )
        return ran.result

    @staticmethod
    def _value_refusal(value: str, evidence: Any) -> ToolboxError | None:
        """The error of a lifecycle value that is none, or `tested` without evidence."""
        if value not in LIFECYCLE:
            return ToolboxError(
                "invalid_lifecycle",
                f"Lifecycle is draft, tested or retired, not {value!r}.",
            )
        if value == "tested" and not evidence:
            return ToolboxError(
                "evidence_missing", "Tested needs the check or run that shows it."
            )
        return None

    def _allowance_refusal(
        self, value: str, account: str, allow_baseline: bool
    ) -> ToolboxError | None:
        """The error of a baseline allowance by a non-owner or without retirement."""
        if allow_baseline and not self.is_owner(account):
            return ToolboxError(
                "owner_only",
                "Only the owner may allow a retired untrusted transform as the "
                "baseline of a check.",
            )
        if allow_baseline and value != "retired":
            return ToolboxError(
                "allowance_needs_retired",
                "The baseline allowance is given only when the transform is retired "
                "(REQ-WFM-091).",
            )
        return None

    def set_lifecycle(
        self,
        tid: str,
        value: str,
        account: str,
        evidence: Any = None,
        allow_baseline: bool = False,
    ) -> None:
        """Set the lifecycle of a transform, with evidence and baseline allowance."""
        self._known(tid)
        refusal = self._value_refusal(value, evidence) or self._allowance_refusal(
            value, account, allow_baseline
        )
        if refusal is not None:
            raise refusal
        fields: Json = {"lifecycle": value}
        if value != "retired":
            fields["baseline_allowed"] = (
                False  # leaving retirement takes the allowance back
            )
        if evidence is not None:
            fields["evidence"] = evidence
        if allow_baseline:
            # one new version of the meta record, so lifecycle and allowance never show
            # apart
            fields["baseline_allowed"] = True
        self.library.set_meta(tid, account, **fields)

    def _runnable(self, tid: str, as_baseline: bool) -> Json:
        """The entry of a transform that may run, or the refusal as ToolboxError."""
        entry, meta = self._latest(tid), self.library.get_meta(tid)
        retired = entry["lifecycle"] == "retired"
        if retired and not as_baseline:
            raise ToolboxError(
                "retired", f"{tid} is retired and is not a step of a graph."
            )
        # An untrusted transform runs only as the baseline of a check, retired, and with
        # the owner's allowance (REQ-WFM-091).
        allowed_baseline = as_baseline and retired and meta.get("baseline_allowed")
        if entry["trust"] != "trusted" and not allowed_baseline:
            raise ToolboxError("untrusted", f"{tid} is not trusted and does not run.")
        if not self.trusted_code:
            raise ToolboxError(
                "trusted_code_off",
                f"{tid} is trusted, and this agent runs no trusted code.",
            )
        return entry

    def _code_namespace(self, tid: str, as_baseline: bool) -> Json:
        entry = self._runnable(tid, as_baseline)
        namespace: Json = {
            "common_operations": common_operations,
            "__builtins__": vars(builtins),
        }
        # trusted code runs in the MIA process (SC-09 accepted); only here, never on
        # import
        code = compile(entry["doc"]["code"], "<string>", "exec")
        types.FunctionType(code, namespace)()
        return namespace

    def run(
        self,
        tid: str,
        args: Any,
        as_baseline: bool = False,
        settings: Any = None,
    ) -> Any:
        """The result of the code text's function `run`.

        `settings` (the settings node of a transform, D-254) goes only to an entry whose
        run takes a second parameter; entries of the form run(args) are called as
        before.
        """
        function = self._code_namespace(tid, as_baseline)["run"]
        if settings is not None and len(inspect.signature(function).parameters) > 1:
            return function(args, settings)
        return function(args)

    def run_stage(
        self,
        tid: str,
        inputs: Any,
        outputs: Any,
        node: Any,
        as_baseline: bool = False,
    ) -> Any:
        """Run the code text's stage(inputs, outputs, node)."""
        stage = self._code_namespace(tid, as_baseline).get("stage")
        if stage is None:
            raise ToolboxError(
                "no_stage", f"{tid} defines no stage(inputs, outputs, node)."
            )
        return stage(inputs, outputs, node)

    def seed_controls(self) -> None:
        """The three controllers as shipped, trusted entries (D-258).

        An entry that exists stays.

        Apart from seed_shipped: they are no library nodes.
        """
        for tid in CONTROLS:
            if tid not in self.library.list_ids("transforms"):
                doc: Json = {
                    "id": tid,
                    "version": 1,
                    "inputs": {},
                    "outputs": {},
                    "code": CONTROL_CODE,
                }
                self._seed(tid, doc)

    def seed_code_tool(self) -> None:
        """The code tool as a shipped entry that the owner has to trust once.

        An entry that exists stays, so the owner's trust stays.

        Requirements: REQ-CODE-010, D-729, D-740.
        """
        if CODE_TOOL not in self.library.list_ids("transforms"):
            doc: Json = {
                "id": CODE_TOOL,
                "version": 1,
                "inputs": {},
                "outputs": {},
                "code": REFUSED.format(why=CODE_TOOL_WHY),
            }
            self._seed(CODE_TOOL, doc, trust="untrusted")

    def _seed(self, tid: str, doc: Json, trust: str = "trusted") -> None:
        """Save a shipped entry as tested; the evidence says why (D-226)."""
        self.library.save("transforms", tid, doc, self.shipped_author)
        self.library.set_meta(
            tid,
            self.shipped_author,
            trust=trust,
            shipped=True,
            lifecycle="tested",
            evidence=self.shipped_evidence,
        )

    @staticmethod
    def _latest_nodes(nodes_dir: str, with_core: bool = False) -> Mapping[str, Json]:
        """{ID: node} of nodes_dir: highest version, not retired."""
        latest: dict[str, Json] = {}
        for node in node_entries(nodes_dir, with_core=with_core):
            newest = latest.get(node["id"], {"version": 0})["version"]
            if node.get("status") != "retired" and node["version"] > newest:
                latest[node["id"]] = node
        return latest

    def seed_shipped(self, nodes_dir: str, *, with_core: bool = False) -> None:
        """One entry per ID of nodes_dir/<id>/<version>.json, shipped and trusted.

        The highest version that is not retired (REQ-WFM-056). A second call adds
        nothing. `with_core`: the core's nodes too (REQ-KOK-052).
        """
        latest = self._latest_nodes(nodes_dir, with_core)
        for tid, node in sorted(latest.items()):
            if tid in self.library.list_ids("transforms"):
                continue
            doc: Json = {
                "id": tid,
                "version": node["version"],
                "inputs": node.get("inputs", {}),
                "outputs": node.get("outputs", {}),
                "code": shipped_code(node),
            }
            self._seed(tid, doc)
