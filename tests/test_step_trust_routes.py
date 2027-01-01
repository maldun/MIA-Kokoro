# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.
"""Unit tests of the trust routes of the graph web part and of what route 4 shows of a step (IF-104 v5 routes 16, 17 and `steps`; REQ-CODE-001,
002, 004, 014, 017, 020 of MIA's G-V4.GRAPHAPI.CODE) on a files store in a fresh folder. The contract is checked on MIA's side (TC-IF-104-039 to 041).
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
from mia_kokoro.graph_service import GraphReader, GraphWriter, Refused  # noqa: E402
from mia_kokoro.storage import Storage                               # noqa: E402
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


class ReadCopy(Base):
    def test_the_trust_is_written_to_the_live_store_and_nothing_is_moved(self):
        """REQ-CODE-019: Example: with a copy set the record is in the live store only, no transfer is called, and the answer has no key `copy`."""
        live_root, live = self.store()
        copy_root, copied = self.store()
        before = files(copy_root)
        web = self.client(copied, live=lambda: live, transfer=object())
        status, trusted = self.post(web, "trust-step", {"step": "C"})
        self.assertEqual((status, "copy" in trusted), (200, False))
        self.assertEqual(len(WorkflowLibrary(Storage(live)).step_trust_history("g1", "C")), 1)
        self.assertEqual(files(copy_root), before)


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
