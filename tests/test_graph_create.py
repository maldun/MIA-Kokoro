# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.
"""Unit tests of the create route of the graph web part and of its service (IF-104 v4 route 15, route 1 `limits`; REQ-API-105 to 110, 112 of MIA's G-V4.CTXQUALITY).
The contract and the options through setup_cfg.json are checked on MIA's side (TC-IF-104-36 to 38, TC-API-104, 105); these run the core alone on a files store
in a fresh folder and name the cases a direct call has: the ID rule with its limit as an argument, the order of the refusals, the record of changes.
Run with: python tests/test_graph_create.py"""
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from flask import Flask                                              # noqa: E402

from mia_kokoro.graph_edit import NotFound, Refused                  # noqa: E402
from mia_kokoro.graph_service import GraphReader, GraphWriter        # noqa: E402
from mia_kokoro.storage import Storage, StorageError                 # noqa: E402
from mia_kokoro.storage_files import FileBackend                     # noqa: E402
from mia_kokoro.web import graph_api_v2                              # noqa: E402

ORIGIN = "http://localhost"


class Agent:
    """the agent's check: the header X-Account is the login, anna is the owner"""

    def account_of(self, request):
        return request.headers.get("X-Account")

    def is_owner(self, account):
        return account == "anna"


class Service(unittest.TestCase):
    def setUp(self):
        root = tempfile.mkdtemp(prefix="create-")
        self.addCleanup(shutil.rmtree, root, True)
        self.backend = FileBackend(root)
        self.writer = GraphWriter(self.backend, GraphReader(self.backend))

    def refusal(self, body, limit=64):
        with self.assertRaises(Refused) as caught:
            self.writer.create(body, "anna", limit)
        return caught.exception.status, caught.exception.code, caught.exception.fields

    def test_an_empty_graph_of_each_kind_is_version_1_with_its_record(self):
        """REQ-API-105, 110: Example: context and workflow give version 1; the record is editor, no entries, from_version null; the description is kept."""
        # When a context and a workflow graph are created
        self.assertEqual(self.writer.create({"id": "c1", "kind": "context"}, "anna", 64), {"graph": "c1", "kind": "context", "version": 1})
        self.writer.create({"id": "w1", "kind": "workflow", "description": "made"}, "anna", 64)
        reader = self.writer.reader
        # Then they read empty with their header, and the record of changes holds one item
        context = reader.read_graph("c1")["graph"]
        self.assertEqual((context["kind"], context["nodes"], context["edges"], context["categories"], context["relations"]), ("context", [], [], [], []))
        workflow = reader.read_graph("w1")["graph"]
        self.assertEqual((workflow["description"], workflow["context_graph_id"], workflow["testbench_id"], workflow["nodes"]), ("made", "", "", []))
        item = reader.changes("c1")
        self.assertEqual([(i["version"], i["kind"], i["author"], i["entries"], i["from_version"]) for i in item], [(1, "editor", "anna", [], None)])
        self.assertIn("from_version", item[0])

    def test_the_id_rule_with_the_limit_as_an_argument(self):
        """REQ-API-107: Example: 64 refused above 64; with the limit 20 a 21-character ID is refused and 20 kept; non-ASCII, NUL, a lone surrogate and "..", "." are refused."""
        bad = ["", "a/b", ".", "..", "x/..", "a b", " ", "\u00e4", "a\x00b", "\ud800", 123, None, "a\nb", "a" * 65]
        for graph_id in bad:
            with self.subTest(graph_id=graph_id):
                self.assertEqual(self.refusal({"id": graph_id, "kind": "context"}), (422, "invalid", {"detail": "id"}))
        for graph_id in ("a..b", "a_b", "a:b", "A-1.x", "a" * 64):
            with self.subTest(graph_id=graph_id):
                self.assertEqual(self.writer.create({"id": graph_id, "kind": "context"}, "anna", 64)["version"], 1)
        self.assertEqual(self.refusal({"id": "b" * 21, "kind": "context"}, 20)[2], {"detail": "id"})
        self.assertEqual(self.writer.create({"id": "b" * 20, "kind": "context"}, "anna", 20)["version"], 1)

    def test_the_refusals_come_in_the_contract_order(self):
        """REQ-API-106, 107, 109: Example: a bad ID and a bad kind -> id; kind 7 -> invalid kind; unknown kind before an ID in use; an ID in use -> graph_exists and no new version."""
        self.writer.create({"id": "taken", "kind": "context"}, "anna", 64)
        self.assertEqual(self.refusal({"id": "a/b", "kind": 7})[2], {"detail": "id"})
        self.assertEqual(self.refusal({"id": "x", "kind": 7}), (422, "invalid", {"detail": "kind"}))
        self.assertEqual(self.refusal({"id": "x"})[2], {"detail": "kind"})
        self.assertEqual(self.refusal({"id": "taken", "kind": "nonsense"}), (422, "unknown_kind", {"kind": "nonsense"}))
        self.assertEqual(self.refusal({"id": "taken", "kind": "context"}), (409, "graph_exists", {}))
        self.assertEqual(self.refusal(["not", "an", "object"])[2], {"detail": "id"})
        self.assertEqual(self.writer.reader.read_graph("taken")["current"], 1)
        self.assertEqual(self.backend.ids("graph_changes"), ["taken/1"])

    def test_a_description_the_stores_cannot_keep_is_refused(self):
        """Verify S1b F-02: Example: a lone surrogate or a NUL -> 422 refused, rule schema (IF-104 v4, a record check), nothing stored; an emoji and a line break are kept; 7 -> ""."""
        for text, detail in (("\ud800", "a lone surrogate"), ("a\udfffb", "a lone surrogate"), ("a\x00b", "a NUL character")):
            with self.subTest(text=ascii(text)):
                self.assertEqual(self.refusal({"id": "d", "kind": "context", "description": text}), (422, "refused", {"rule": "schema", "detail": detail}))
        self.assertEqual((self.backend.ids("graphs"), self.backend.ids("graph_changes")), ([], []))
        for number, (text, kept) in enumerate((("\U0001f600 \u00e4\nb", "\U0001f600 \u00e4\nb"), ("", ""), (7, ""))):
            with self.subTest(text=text):
                self.writer.create({"id": "d%d" % number, "kind": "context", "description": text}, "anna", 64)
                self.assertEqual(self.writer.reader.read_graph("d%d" % number)["graph"]["description"], kept)

    def test_a_refusal_writes_nothing(self):
        """REQ-API-107, 109: Example: after four refusals the store holds no graph and no record."""
        for body in ({"id": "..", "kind": "context"}, {"id": "x", "kind": "nonsense"}, {"id": "y", "kind": 1}, {"id": "", "kind": "context"}):
            self.refusal(body)
        self.assertEqual((self.backend.ids("graphs"), self.backend.ids("graph_changes")), ([], []))


class Routes(unittest.TestCase):
    def setUp(self):
        root = tempfile.mkdtemp(prefix="create-web-")
        self.addCleanup(shutil.rmtree, root, True)
        self.backend = FileBackend(root)

    def client(self, **limits):
        app = Flask("create-web")
        app.register_blueprint(graph_api_v2.create_graph_v2_blueprint(self.backend, "files", Agent(), lambda: [ORIGIN], **limits))
        return app.test_client()

    def post(self, web, body, account="anna", origin=ORIGIN):
        answer = web.post("/api/v2/graphs", json=body, headers={"Origin": origin, "X-Account": account} if account else {"Origin": origin})
        return answer.status_code, answer.get_json()

    def test_route_1_answers_the_label_limit_and_the_default_is_50(self):
        """REQ-API-112: Example: no argument -> limits.label_chars 50 for the owner and a guest; label_chars=20 -> 20."""
        for limits, expected in (({}, 50), ({"label_chars": 20}, 20)):
            web = self.client(**limits)
            for account in ("anna", "ben"):
                answer = web.get("/api/v2/me", headers={"Origin": ORIGIN, "X-Account": account}).get_json()
                self.assertEqual(answer, {"user": account, "owner": account == "anna", "limits": {"label_chars": expected}})

    def test_the_write_guards_come_before_the_body(self):
        """REQ-API-108: Example: no login 401, a guest 403 not_owner, a foreign Origin 403 bad_origin, each with a bad ID in the body; nothing is stored."""
        web = self.client()
        bad = {"id": "..", "kind": "nonsense"}
        self.assertEqual(self.post(web, bad, account=None), (401, {"error": "not_logged_in"}))
        self.assertEqual(self.post(web, bad, account="ben"), (403, {"error": "not_owner"}))
        self.assertEqual(self.post(web, bad, origin="https://evil.example"), (403, {"error": "bad_origin"}))
        self.assertEqual(self.backend.ids("graphs"), [])

    def test_a_description_with_a_lone_surrogate_is_refused_not_a_server_error(self):
        """Verify S1b F-02: Example: the JSON escape \\ud800 in the description -> 422 refused, rule schema (it was a 500); nothing is stored."""
        answer = self.post(self.client(), {"id": "ds1", "kind": "context", "description": "\ud800"})
        self.assertEqual(answer, (422, {"error": "refused", "rule": "schema", "detail": "a lone surrogate"}))
        self.assertEqual(self.backend.ids("graphs"), [])

    def test_the_id_limit_is_the_blueprints_argument(self):
        """REQ-API-107, 111: Example: id_max_chars=20: 21 characters -> 422 invalid id, 20 -> 200; the default allows 64."""
        web = self.client(id_max_chars=20)
        self.assertEqual(self.post(web, {"id": "a" * 21, "kind": "context"}), (422, {"error": "invalid", "detail": "id"}))
        self.assertEqual(self.post(web, {"id": "a" * 20, "kind": "context"})[0], 200)
        self.assertEqual(self.post(self.client(), {"id": "b" * 64, "kind": "context"})[0], 200)


class LaterWrites(unittest.TestCase):
    """What a create, a save, a copy and a restore refuse, they refuse before the first write (MIA G-V4.CTXQUALITY, Verify S1b F-10 to F-12)."""

    BROKEN = "x\ud800y"

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="writes-")
        self.addCleanup(shutil.rmtree, self.root, True)
        backend = FileBackend(self.root)
        self.reader = GraphReader(backend)
        self.writer = GraphWriter(backend, self.reader)
        self.writer.create({"id": "c1", "kind": "context"}, "anna", 80)
        self.save("c1", [self.step("a", "one")])

    @staticmethod
    def step(name, text):
        return {"id": name, "data": {"type": "claim", "text": text, "source": "s"}}

    CATEGORIES = [{"id": "claim", "name": "claim", "fields": [{"name": "text", "label": "t", "input": "text", "required": True}]}]

    def save(self, graph_id, nodes, **more):
        graph = {**self.reader.read_graph(graph_id)["graph"], "nodes": nodes, "categories": self.CATEGORIES}
        return self.writer.save(graph_id, {"graph": graph, **more}, "anna")

    def files(self):
        found = {}
        for folder, _, names in os.walk(self.root):
            for name in names:
                with open(os.path.join(folder, name), "rb") as handle:
                    found[os.path.join(folder, name)] = handle.read()
        return found

    def assert_refused(self, call, detail):
        """a 422 `refused` with rule schema, and not one file is different"""
        before = self.files()
        with self.assertRaises(Refused) as caught:
            call()
        self.assertEqual((caught.exception.status, caught.exception.code, caught.exception.fields), (422, "refused", {"rule": "schema", "detail": detail}))
        self.assertEqual(self.files(), before)

    def test_a_text_no_backend_keeps_in_a_later_step_leaves_the_earlier_step_alone(self):
        """F-11: Example: step a changed and step b with a NUL or a lone surrogate, in its text or its ID: refused, a's record keeps its version."""
        for text, detail in (("n\x00", "a NUL character"), (self.BROKEN, "a lone surrogate")):
            with self.subTest(detail=detail, where="text"):
                self.assert_refused(lambda: self.save("c1", [self.step("a", "two"), self.step("b", text)]), detail)
        with self.subTest(where="id"):
            self.assert_refused(lambda: self.save("c1", [self.step("a", "two"), self.step(self.BROKEN, "b")]), "a lone surrogate")

    def test_the_check_route_names_the_same_refusal(self):
        """F-11: Example: the check of a working copy with a lone surrogate answers `refused` with what the save would say."""
        graph = {**self.reader.read_graph("c1")["graph"], "nodes": [self.step(self.BROKEN, "b")]}
        self.assertEqual(self.writer.check("c1", {"graph": graph}), {"rules": [], "refused": {"rule": "schema", "detail": "a lone surrogate"}})

    def test_a_reason_no_backend_keeps_is_refused_and_no_version_is_made_without_its_record(self):
        """F-11: Example: a restore, and a save with changes, whose reason is a lone surrogate or a NUL: refused, no new version."""
        after = self.step("a", "two")["data"]
        change = {"op": "change_step", "target": "a", "before": self.step("a", "one")["data"], "after": after}
        for reason, detail in ((self.BROKEN, "a lone surrogate"), ("n\x00", "a NUL character")):
            with self.subTest(detail=detail):
                self.assert_refused(lambda: self.writer.restore("c1", {"version": 1, "reason": reason}, "anna"), detail)
                self.assert_refused(lambda: self.save("c1", [{"id": "a", "data": after}], changes=[{**change, "reason": reason}]), detail)
        # a reason every backend keeps is still written with its record
        self.assertTrue(self.save("c1", [{"id": "a", "data": after}], changes=[{**change, "reason": "gr\u00fcn \U0001f600"}])["logged"])

    def test_a_graph_or_step_of_an_id_no_backend_keeps_is_not_found(self):
        """F-10: Example: copy-step to a graph with a lone surrogate in its ID, and reading it: not found, no encoding error."""
        ask = {"step": "a", "name": "n", "target": self.BROKEN}
        with self.assertRaises(NotFound):
            self.writer.copy_step("c1", ask, "anna")
        with self.assertRaises(NotFound):
            self.reader.read_graph(self.BROKEN)

    def test_an_id_too_long_for_a_file_name_is_refused_before_the_first_write(self):
        """F-12: Example: in a graph of 80 colons a step of 7 letters is kept; one of 8 is refused and the step changed with it keeps its version."""
        graph_id = ":" * 80
        self.writer.create({"id": graph_id, "kind": "context"}, "anna", 80)
        self.save(graph_id, [self.step("a" * 7, "one")])
        self.assert_refused(lambda: self.save(graph_id, [self.step("a" * 7, "two"), self.step("b" * 8, "b")]), "an id too long")

    def test_a_version_kept_without_its_record_is_warned_about(self):
        """REQ-API-040 (F-19 of MIA's Verify S1b): Example: a changed list too large for the record -> the version is kept, `logged` is false, one warning names graph, version
        and error; a save with its record warns about nothing."""
        # Given a step with a large list, kept with its record: nothing is logged
        large = self.step("a", "one")
        large["data"]["items"] = list(range(60_000))
        with self.assertNoLogs("graph_edit", "WARNING"):
            self.assertTrue(self.save("c1", [large])["logged"])
        # When another list takes its place: the record holds both, which is too large
        other = {**large, "data": {**large["data"], "items": list(range(1, 60_001))}}
        with self.assertLogs("graph_edit", "WARNING") as seen:
            answer = self.save("c1", [other])
        # Then the version is there without its record, and the log says so once
        self.assertEqual((answer["changed"], answer["logged"]), (True, False))
        self.assertEqual(len(seen.output), 1)
        for part in ("'c1'", f"version {answer['version']}", "StorageError", "too large"):
            self.assertIn(part, seen.output[0])


class StoreIds(unittest.TestCase):
    def test_the_longest_id_is_the_longest_file_name(self):
        """F-12: Example: an ID of 250 letters is stored (255 bytes with .json), 251 are refused; ":" counts three, a letter with an umlaut six."""
        root = tempfile.mkdtemp(prefix="ids-")
        self.addCleanup(shutil.rmtree, root, True)
        store = Storage(FileBackend(root))
        for kept, refused in (("a" * 250, "a" * 251), (":" * 83, ":" * 84), ("\u00fc" * 41, "\u00fc" * 42)):
            with self.subTest(kept=kept[:1]):
                record = {"graph": "g", "positions": {}}
                self.assertEqual(store.put("arrangements", kept, record, "anna"), {"version": 1})
                with self.assertRaises(StorageError) as caught:
                    store.put("arrangements", refused, record, "anna")
                self.assertEqual((caught.exception.code, caught.exception.rule, caught.exception.detail), ("invalid", "schema", "an id too long"))
                for read in (store.get, store.history):
                    with self.assertRaises(StorageError) as caught:
                        read("arrangements", refused)
                    self.assertEqual(caught.exception.code, "not_found")


if __name__ == "__main__":
    unittest.main()
