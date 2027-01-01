# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.
"""Unit tests of the trust routes of the graph web part and of what route 4 shows of a step (IF-104 v5 routes 16 to 19 and `steps`; REQ-CODE-001,
002, 004, 014, 017, 020 to 022, 024 of MIA's G-V4.GRAPHAPI.CODE) on a files store in a fresh folder. The contract is checked on MIA's side
(TC-IF-104-039 to 042).
Run with: python tests/test_step_trust_routes.py"""
import copy
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from flask import Flask                                              # noqa: E402

from mia_kokoro.graph_model import GraphModel                        # noqa: E402
from mia_kokoro.graph_service import GraphReader, GraphWriter, Refused, seed_code_tool  # noqa: E402
from mia_kokoro.storage import Storage, StorageError                 # noqa: E402
from mia_kokoro.storage_files import FileBackend                     # noqa: E402
from mia_kokoro.toolbox import Toolbox                               # noqa: E402
from mia_kokoro.web import graph_api_v2                              # noqa: E402
from mia_kokoro.workflow_library import WorkflowLibrary              # noqa: E402

ORIGIN = "http://localhost"


class Agent:
    """the agent's check: the header X-Account is the login, anna is the owner"""

    def account_of(self, request):
        return request.headers.get("X-Account")

    def is_owner(self, account):
        return account == "anna"


def edge(ident, source, target, **data):
    return {"id": ident, "from": source, "to": target, "data": data}


def graph(graph_id="g1", code="return x"):
    """C is a code step (tool not in the toolbox), P a trusted transform, U an untrusted one with a reason, IN a data step"""
    return {"id": graph_id, "context_graph_id": "ctx", "testbench_id": "tb", "description": "d", "nodes": [
        {"id": "IN", "data": {"type": "data", "value": "x"}}, {"id": "TEXT", "data": {"type": "data", "value": code}},
        {"id": "C", "data": {"type": "transform", "toolbox_id": "import.demo"}}, {"id": "MID", "data": {"type": "data"}},
        {"id": "P", "data": {"type": "transform", "toolbox_id": "check.number"}}, {"id": "U", "data": {"type": "transform", "toolbox_id": "tool.imp"}}],
        "edges": [edge("e1", "IN", "C"), edge("e2", "TEXT", "C", role="code"), edge("e3", "C", "MID"), edge("e4", "MID", "P"), edge("e5", "IN", "U")]}


def files(root):
    found = {}
    for folder, _, names in os.walk(root):
        for name in names:
            with open(os.path.join(folder, name), "rb") as handle:
                found[os.path.join(folder, name)] = handle.read()
    return found


class Base(unittest.TestCase):
    def store(self):
        root = tempfile.mkdtemp(prefix="trust-web-")
        self.addCleanup(shutil.rmtree, root, True)
        backend = FileBackend(root)
        library = WorkflowLibrary(Storage(backend))
        for tid, trust, reason in (("check.number", "trusted", None), ("tool.imp", "untrusted", "imported, not reviewed")):
            library.save("transforms", tid, {"id": tid, "version": 1, "inputs": {}, "outputs": {}, "code": ""}, "anna")
            library.set_meta(tid, "anna", trust=trust, lifecycle="tested", **({"reason": reason} if reason else {}))
        self.assertTrue(GraphModel(Storage(backend), author="anna").save_graph(graph()).saved)
        return root, backend

    def client(self, backend, **chosen):
        app = Flask("trust-web")
        app.register_blueprint(graph_api_v2.create_graph_v2_blueprint(backend, "files", Agent(), lambda: [ORIGIN], **chosen))
        return app.test_client()

    def post(self, web, route, body, account="anna", origin=ORIGIN, graph_id="g1"):
        headers = {"Origin": origin, **({"X-Account": account} if account else {})}
        answer = web.post("/api/v2/graphs/%s/%s" % (graph_id, route), json=body, headers=headers)
        return answer.status_code, answer.get_json()

    def steps(self, web, query=""):
        return web.get("/api/v2/graphs/g1" + query, headers={"X-Account": "ben"}).get_json()["steps"]


class Routes(Base):
    def setUp(self):
        self.root, self.backend = self.store()
        self.web = self.client(self.backend)

    def save(self, changed):
        headers = {"Origin": ORIGIN, "X-Account": "anna"}
        body = {"graph": {k: changed[k] for k in ("description", "nodes", "edges")}}
        answer = self.web.put("/api/v2/graphs/g1", json=body, headers=headers)
        self.assertEqual(answer.status_code, 200, answer.get_json())

    def test_the_owner_trusts_and_takes_trust_back(self):
        """REQ-CODE-001, 004, 017: Example: trust-step C -> 200 with fingerprint, anna, time; route 4 shows them; untrust-step -> trusted false; no new version."""
        self.assertIsNone(self.steps(self.web)["C"]["step_trust"])
        status, trusted = self.post(self.web, "trust-step", {"step": "C"})
        self.assertEqual(status, 200, trusted)
        self.assertEqual(sorted(trusted), ["by", "fingerprint", "graph", "step", "time", "trusted"])
        self.assertEqual((trusted["graph"], trusted["step"], trusted["trusted"], trusted["by"]), ("g1", "C", True, "anna"))
        self.assertEqual(trusted["fingerprint"], Toolbox.fingerprint(graph(), "C"))
        shown = self.steps(self.web)["C"]
        self.assertEqual(shown["step_trust"], {k: trusted[k] for k in ("fingerprint", "by", "time")})
        self.assertFalse(shown["changed_since_trusted"])
        status, back = self.post(self.web, "untrust-step", {"step": "C"})
        self.assertEqual((status, sorted(back)), (200, ["by", "graph", "step", "time", "trusted"]))
        self.assertEqual((back["trusted"], back["by"]), (False, "anna"))
        self.assertIsNone(self.steps(self.web)["C"]["step_trust"])
        self.assertEqual(Storage(self.backend).history("graphs", "g1")[-1]["version"], 1)

    def test_the_guards_refuse_and_write_nothing(self):
        """REQ-CODE-002, 017: Example: no login 401, ben 403 not_owner, a foreign or missing Origin 403 bad_origin, on both routes; no file changes."""
        self.assertEqual(self.post(self.web, "trust-step", {"step": "C"})[0], 200)
        before = files(self.root)
        for route in ("trust-step", "untrust-step"):
            with self.subTest(route=route):
                self.assertEqual(self.post(self.web, route, {"step": "C"}, account=None), (401, {"error": "not_logged_in"}))
                self.assertEqual(self.post(self.web, route, {"step": "C"}, account="ben"), (403, {"error": "not_owner"}))
                for origin in ("http://evil.example", ""):
                    self.assertEqual(self.post(self.web, route, {"step": "C"}, origin=origin), (403, {"error": "bad_origin"}))
        self.assertEqual(files(self.root), before)

    def test_every_refusal_of_the_errors_table_writes_nothing(self):
        """IF-104 v5 errors: Example: unknown graph 404, unknown step 404 detail step, step 7 or a body that is a list 422 invalid, a data or plain step 422 not_code_step, an untrusted step 409 not_trusted."""
        before = files(self.root)
        for route in ("trust-step", "untrust-step"):
            with self.subTest(route=route):
                self.assertEqual(self.post(self.web, route, {"step": "C"}, graph_id="none"), (404, {"error": "not_found"}))
                self.assertEqual(self.post(self.web, route, {"step": "no.such"}), (404, {"error": "not_found", "detail": "step"}))
                for body in ({"step": 7}, {"step": None}, {}, ["C"], "C", None):
                    self.assertEqual(self.post(self.web, route, body), (422, {"error": "invalid", "detail": "step"}), body)
        for step in ("IN", "P"):
            self.assertEqual(self.post(self.web, "trust-step", {"step": step}), (422, {"error": "not_code_step", "step": step}))
        for step in ("C", "IN"):
            self.assertEqual(self.post(self.web, "untrust-step", {"step": step}), (409, {"error": "not_trusted", "step": step}))
        self.assertEqual(files(self.root), before)

    def test_the_mark_follows_the_content(self):
        """REQ-CODE-014: Example: trusted, then another code text -> true with the old fingerprint; a new description -> false; trusted again -> false."""
        first = self.post(self.web, "trust-step", {"step": "C"})[1]
        self.save(dict(graph(), description="another"))
        self.assertFalse(self.steps(self.web)["C"]["changed_since_trusted"])
        self.save(graph(code="return 2 * x"))
        marked = self.steps(self.web)["C"]
        self.assertTrue(marked["changed_since_trusted"])
        self.assertEqual(marked["step_trust"]["fingerprint"], first["fingerprint"])
        self.assertFalse(self.steps(self.web, "?version=1")["C"]["changed_since_trusted"])
        second = self.post(self.web, "trust-step", {"step": "C"})[1]
        self.assertNotEqual(second["fingerprint"], first["fingerprint"])
        self.assertFalse(self.steps(self.web)["C"]["changed_since_trusted"])

    def test_only_a_code_step_carries_step_trust(self):
        """REQ-CODE-014, D-720: Example: P and U, plain transforms, are never marked and have no step_trust key; IN has its kind only."""
        steps = self.steps(self.web)
        for step in ("P", "U"):
            self.assertFalse(steps[step]["changed_since_trusted"])
            self.assertNotIn("step_trust", steps[step])
        self.assertEqual(steps["IN"], {"kind": "data"})

    def test_the_reason_is_the_one_stored(self):
        """REQ-CODE-020: Example: a trusted entry "", an untrusted one its reason, an unknown one "it is not in the toolbox"."""
        steps = self.steps(self.web)
        self.assertEqual([steps[s]["reason"] for s in ("P", "U", "C")], ["", "imported, not reviewed", "it is not in the toolbox"])

    def test_a_store_that_does_not_answer_is_503(self):
        """IF-104 v5 errors: Example: the live store of a copy cannot be opened -> 503 store_unreachable on both routes."""
        def gone():
            raise OSError("down")

        web = self.client(self.backend, live=gone, transfer=object())
        for route in ("trust-step", "untrust-step"):
            self.assertEqual(self.post(web, route, {"step": "C"}), (503, {"error": "store_unreachable"}))


class ToolRoutes(Base):
    def setUp(self):
        self.root, self.backend = self.store()
        self.web = self.client(self.backend)

    def ask(self, route, tool="code.python", account="anna", origin=ORIGIN, web=None):
        headers = {"Origin": origin, **({"X-Account": account} if account else {})}
        answer = (web or self.web).post("/api/v2/toolbox/%s/%s" % (tool, route), json={}, headers=headers)
        return answer.status_code, answer.get_json()

    def listed(self):
        entries = self.web.get("/api/v2/toolbox", headers={"X-Account": "ben"}).get_json()
        return {e["id"]: e["trust"] for e in entries}

    def test_the_owner_trusts_the_code_tool_and_takes_it_back(self):
        """REQ-CODE-021: Example: no entry yet -> trust 200, listed trusted, twice the same answer; untrust 200; again 409 not_trusted; no step trust."""
        self.assertNotIn("code.python", self.listed())
        trusted = (200, {"id": "code.python", "trust": "trusted", "by": "anna"})
        self.assertEqual([self.ask("trust"), self.ask("trust")], [trusted, trusted])
        self.assertEqual(self.listed()["code.python"], "trusted")
        self.assertIsNone(self.steps(self.web)["C"]["step_trust"])
        self.assertEqual(self.ask("untrust"), (200, {"id": "code.python", "trust": "untrusted", "by": "anna"}))
        self.assertEqual(self.listed()["code.python"], "untrusted")
        self.assertEqual(self.ask("untrust"), (409, {"error": "not_trusted", "id": "code.python"}))

    def test_every_refusal_writes_nothing(self):
        """REQ-CODE-021: Example: no login 401, ben 403 not_owner (also for tool.imp), a foreign Origin 403, tool.imp 422 not_code_tool, a missing entry 409 on untrust."""
        before = files(self.root)
        for route in ("trust", "untrust"):
            with self.subTest(route=route):
                self.assertEqual(self.ask(route, account=None), (401, {"error": "not_logged_in"}))
                for tool in ("code.python", "tool.imp"):
                    self.assertEqual(self.ask(route, tool, account="ben"), (403, {"error": "not_owner"}))
                self.assertEqual(self.ask(route, origin="http://evil.example"), (403, {"error": "bad_origin"}))
                for tool in ("tool.imp", "check.number", "no.such"):
                    self.assertEqual(self.ask(route, tool), (422, {"error": "not_code_tool", "id": tool}))
        self.assertEqual(self.ask("untrust"), (409, {"error": "not_trusted", "id": "code.python"}))
        self.assertEqual(files(self.root), before)

    def test_the_entry_is_seeded_once_and_keeps_its_trust(self):
        """REQ-CODE-022: Example: seeded -> untrusted; trusted by anna, seeded again -> still trusted and no file changes."""
        seed_code_tool(self.backend)
        self.assertEqual(self.listed()["code.python"], "untrusted")
        self.ask("trust")
        before = files(self.root)
        seed_code_tool(self.backend)
        self.assertEqual(files(self.root), before)


class Mover:
    """stands in for the agent's transfer: appends the versions the copy lacks, or fails with `error`"""

    def __init__(self, error=None):
        self.error, self.calls = error, []

    def move_records(self, source, target, records):
        self.calls.append(list(records))
        if self.error:
            raise self.error
        for table, record_id in records:
            for entry in source.versions(table, record_id)[len(target.versions(table, record_id)):]:
                target.append(table, record_id, entry)


class ReadCopy(Base):
    def setUp(self):
        self.live, self.copied = self.store()[1], self.store()[1]

    def ask(self, web, path, body):
        answer = web.post("/api/v2" + path, json=body, headers={"Origin": ORIGIN, "X-Account": "anna"})
        return answer.status_code, answer.get_json()

    def test_a_change_of_trust_is_brought_into_the_copy(self):
        """REQ-CODE-024: Example: trust-step, untrust-step, tool trust -> copy "moved", each shown by the next read; only the trust's records are moved."""
        mover = Mover()
        web = self.client(self.copied, live=lambda: self.live, transfer=mover)
        for route, shown in (("trust-step", True), ("untrust-step", False)):
            status, answer = self.ask(web, "/graphs/g1/" + route, {"step": "C"})
            self.assertEqual((status, answer.get("copy")), (200, "moved"))
            self.assertEqual(self.steps(web)["C"]["step_trust"] is not None, shown)
        self.assertEqual(self.ask(web, "/toolbox/code.python/trust", {})[1].get("copy"), "moved")
        listed = web.get("/api/v2/toolbox", headers={"X-Account": "ben"}).get_json()
        self.assertIn(("code.python", "trusted"), [(e["id"], e["trust"]) for e in listed])
        tool = [("transforms", "code.python"), ("transform_meta", "code.python")]
        self.assertEqual(mover.calls, [[("step_trust", "g1/C")]] * 2 + [tool])

    def test_a_copy_that_cannot_be_written_is_behind_and_logged(self):
        """REQ-CODE-024: Example: the copy locked, or a transfer without move_records -> 200 "behind", the trust in the live store, one log line."""
        for number, transfer in enumerate((Mover(StorageError("locked")), object()), 1):
            lines = []
            web = self.client(self.copied, live=lambda: self.live, transfer=transfer, log=lines.append)
            status, answer = self.ask(web, "/graphs/g1/trust-step", {"step": "C"})
            self.assertEqual((status, answer.get("copy")), (200, "behind"))
            self.assertEqual(len(WorkflowLibrary(Storage(self.live)).step_trust_history("g1", "C")), number)
            self.assertIsNone(self.steps(web)["C"]["step_trust"])
            self.assertEqual(len(lines), 1, lines)
            self.assertIn("g1/C", lines[0])
            self.assertIn("the next sync carries it", lines[0])
            self.assertEqual(self.ask(web, "/toolbox/code.python/trust", {})[1].get("copy"), "behind")
            self.assertIn("the next change of it carries it", lines[1])

    def test_a_refusal_moves_nothing(self):
        """REQ-CODE-024: Example: untrust-step of an untrusted step -> 409 without `copy`, no move asked; with no copy set the answer has no key `copy`."""
        mover = Mover()
        web = self.client(self.copied, live=lambda: self.live, transfer=mover)
        status, answer = self.ask(web, "/graphs/g1/untrust-step", {"step": "C"})
        self.assertEqual((status, "copy" in answer, mover.calls), (409, False, []))
        self.assertNotIn("copy", self.ask(self.client(self.live), "/graphs/g1/trust-step", {"step": "C"})[1])


class Service(Base):
    def test_a_caller_without_http_is_held_to_the_owner_rule(self):
        """REQ-CODE-002: Example: trust_step for ben with the agent's owner check -> 403 not_owner, nothing written."""
        root, backend = self.store()
        writer = GraphWriter(backend, GraphReader(backend))
        before = files(root)
        for call in (writer.trust_step, writer.untrust_step):
            with self.assertRaises(Refused) as caught:
                call("g1", {"step": "C"}, "ben", Agent().is_owner)
            self.assertEqual((caught.exception.status, caught.exception.code), (403, "not_owner"))
        self.assertEqual(files(root), before)
        self.assertTrue(writer.trust_step("g1", {"step": "C"}, "anna", Agent().is_owner)["trusted"])


if __name__ == "__main__":
    unittest.main()
