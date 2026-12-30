# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.
"""Unit tests of the step trust (IF-203 v6, IF-302 v17; REQ-CODE-001 to 004, 014 of MIA's G-V4.GRAPHAPI.CODE): the table, the library's records, the
fingerprint and the toolbox's rules on a files store in a fresh folder. The contract is checked on MIA's side (TC-IF-203-023, 024, TC-IF-302-016, 017).
Run with: python tests/test_step_trust.py"""
import copy
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mia_kokoro import core_tables                                                  # noqa: E402
from mia_kokoro.storage import Storage                                              # noqa: E402
from mia_kokoro.storage_files import FileBackend                                    # noqa: E402
from mia_kokoro.toolbox import Toolbox, ToolboxError                                # noqa: E402
from mia_kokoro.workflow_library import WorkflowLibrary, WorkflowLibraryError       # noqa: E402

TOOL = "code.python"
# printf '%s' '["return x * 2", "code.python", ["{\"a\": 1, \"b\": 2}"], ["x"], ["y"]]' | sha256sum
KNOWN = "5f647621f4965bec6c7648f4635a991e56c7be45e93584ebeaadc2f22f0a51ba"


class Events:
    def record(self, event):
        return None


def edge(source, target, **data):
    return {"id": "%s>%s" % (source, target), "from": source, "to": target, "data": data}


def graph(graph_id="g1"):
    """the code step C doubles x: code text TEXT, settings SET, input IN, output OUT"""
    return {"id": graph_id, "nodes": [
        {"id": "IN", "data": {"type": "data", "value": 21}}, {"id": "TEXT", "data": {"type": "data", "value": "return x * 2"}},
        {"id": "SET", "data": {"type": "data", "value": {"b": 2, "a": 1}}}, {"id": "C", "data": {"type": "transform", "toolbox_id": TOOL}},
        {"id": "OUT", "data": {"type": "data"}}],
        "edges": [edge("IN", "C", **{"as": "x"}), edge("TEXT", "C", role="code"), edge("SET", "C", role="settings"), edge("C", "OUT", **{"as": "y"})]}


class StepTrust(unittest.TestCase):
    def setUp(self):
        root = tempfile.mkdtemp(prefix="step-trust-")
        self.addCleanup(shutil.rmtree, root, True)
        self.library = WorkflowLibrary(Storage(FileBackend(root)), is_owner=lambda account: account == "anna")
        self.toolbox = Toolbox(self.library, lambda account: account == "anna", Events())

    def refusal(self, call, *args):
        with self.assertRaises(ToolboxError) as caught:
            call(*args)
        return caught.exception.code, caught.exception.rule, caught.exception.detail

    def add_tool(self, trust, tool=TOOL):
        doc = {"id": tool, "version": 1, "inputs": {}, "outputs": {}, "code": ""}
        self.library.save("transforms", tool, doc, "anna")
        self.library.set_trust(tool, trust, "anna")

    def test_the_fingerprint_is_the_known_answer(self):
        """REQ-CODE-003: Example: the SHA-256 of the five parts as JSON, computed with sha256sum; the order of the settings' keys does not matter."""
        self.assertEqual(Toolbox.fingerprint(graph(), "C"), KNOWN)

    def test_the_order_of_nodes_and_connections_does_not_change_the_fingerprint(self):
        """REQ-CODE-003: Example: a second input z; the same graph with its lists reversed has the same fingerprint."""
        two = graph()
        two["edges"].append(edge("OUT", "C", **{"as": "z"}))
        turned = {"id": "g1", "nodes": two["nodes"][::-1], "edges": two["edges"][::-1]}
        self.assertEqual(Toolbox.fingerprint(two, "C"), Toolbox.fingerprint(turned, "C"))
        self.assertNotEqual(Toolbox.fingerprint(two, "C"), KNOWN)

    def test_text_moved_between_the_parts_is_another_fingerprint(self):
        """REQ-CODE-003: Example: an input named y and an output named x are not the same as x and y; a setting with the code text is no code text."""
        swapped = graph()
        swapped["edges"][0]["data"]["as"], swapped["edges"][3]["data"]["as"] = "y", "x"
        self.assertNotEqual(Toolbox.fingerprint(swapped, "C"), KNOWN)
        roles = graph()
        roles["edges"][1]["data"]["role"], roles["edges"][2]["data"]["role"] = "settings", "code"
        self.assertNotEqual(Toolbox.fingerprint(roles, "C"), KNOWN)

    def test_a_step_that_is_not_there_has_no_fingerprint(self):
        """REQ-CODE-003: Example: fingerprint(g1, "X") is unknown_step with the step as detail."""
        self.assertEqual(self.refusal(Toolbox.fingerprint, graph(), "X"), ("unknown_step", None, "X"))

    def test_only_a_well_formed_code_step_is_trusted(self):
        """REQ-CODE-001: Example: code from a processing step, two code texts, or none: invalid, not_code_step, and nothing is written."""
        from_step = graph()
        from_step["nodes"][1]["data"]["type"] = "transform"
        double = graph()
        double["edges"].append(edge("IN", "C", role="code"))
        none = graph()
        del none["edges"][1]
        for bad in (from_step, double, none):
            self.assertEqual(self.refusal(self.toolbox.trust_step, bad, "C", "anna"), ("invalid", "not_code_step", "C"))
        self.assertEqual(self.toolbox.step_trust_history("g1", "C"), [])

    def test_the_owner_rule_comes_before_what_the_graph_holds(self):
        """REQ-CODE-002: Example: ben asks for a step that is not there: owner_only, so the answer tells him nothing about the graph."""
        for call in (self.toolbox.trust_step, self.toolbox.untrust_step):
            self.assertEqual(self.refusal(call, graph(), "X", "ben"), ("owner_only", None, None))

    def test_the_trust_belongs_to_one_step_of_one_graph(self):
        """REQ-CODE-001: Example: C of g1 is trusted; C of g2 with the same content is not."""
        self.toolbox.trust_step(graph(), "C", "anna")
        self.assertIsNotNone(self.toolbox.step_trust("g1", "C"))
        self.assertIsNone(self.toolbox.step_trust("g2", "C"))
        self.assertEqual(self.toolbox.step_trust_history("g2", "C"), [])

    def test_trust_after_a_take_back_is_current_again(self):
        """REQ-CODE-004: Example: trust, take back, trust: three records, the last one is current; a second take-back in a row is not_trusted."""
        self.toolbox.trust_step(graph(), "C", "anna")
        self.toolbox.untrust_step(graph(), "C", "anna")
        self.assertEqual(self.refusal(self.toolbox.untrust_step, graph(), "C", "anna"), ("not_trusted", None, "C"))
        self.toolbox.trust_step(graph(), "C", "anna")
        self.assertEqual([r["fingerprint"] for r in self.toolbox.step_trust_history("g1", "C")], [KNOWN, None, KNOWN])
        self.assertEqual(self.toolbox.step_trust("g1", "C")["fingerprint"], KNOWN)

    def test_a_step_that_lost_its_code_is_not_marked_as_changed(self):
        """REQ-CODE-014, D-720: Example: trusted C without its code connection: false (the run check calls it malformed); an unknown step: false."""
        self.toolbox.trust_step(graph(), "C", "anna")
        bare = graph()
        del bare["edges"][1]
        self.assertFalse(self.toolbox.changed_since_trusted(bare, "C"))
        self.assertFalse(self.toolbox.changed_since_trusted(graph(), "X"))

    def test_the_check_names_every_refused_step_in_the_order_of_the_graph(self):
        """REQ-CODE-006 to 008: Example: B malformed, C not trusted, A with a tool the toolbox lacks: three refusals in step order; the graph is unchanged."""
        self.add_tool("trusted")
        mixed = graph()
        mixed["nodes"][:0] = [{"id": "B", "data": {"type": "transform", "toolbox_id": TOOL}}]
        mixed["nodes"].append({"id": "A", "data": {"type": "transform", "toolbox_id": "no.such", "trusted": True}})
        mixed["edges"].append(edge("TEXT", "A", role="code"))
        before = copy.deepcopy(mixed)
        self.assertEqual(self.toolbox.run_check(mixed), [
            {"step": "B", "reason": "malformed_code_step"}, {"step": "C", "reason": "step_untrusted"}, {"step": "A", "reason": "tool_untrusted"}])
        self.assertEqual(mixed, before)

    def test_a_step_taken_back_is_refused_again(self):
        """REQ-CODE-004, 007: Example: trusted C passes the check; after the take-back it is step_untrusted."""
        self.add_tool("trusted")
        self.toolbox.trust_step(graph(), "C", "anna")
        self.assertEqual(self.toolbox.run_check(graph()), [])
        self.toolbox.untrust_step(graph(), "C", "anna")
        self.assertEqual(self.toolbox.run_check(graph()), [{"step": "C", "reason": "step_untrusted"}])

    def test_the_library_refuses_a_bad_record_and_writes_nothing(self):
        """IF-203 v6: Example: an empty fingerprint, no account or an empty time: invalid, schema, the field; the history stays empty."""
        good = {"fingerprint": KNOWN, "by": "anna", "time": "2026-12-30T10:00:00Z"}
        for field, bad in (("fingerprint", ""), ("fingerprint", 5), ("by", None), ("time", "")):
            with self.assertRaises(WorkflowLibraryError) as caught:
                self.library.put_step_trust("g1", "C", dict(good, **{field: bad}), "anna")
            self.assertEqual((caught.exception.code, caught.exception.rule, caught.exception.detail), ("invalid", "schema", field))
        self.assertEqual(self.library.step_trust_history("g1", "C"), [])
        self.assertEqual(self.library.put_step_trust("g1", "C", good, "anna"), {"version": 1})
        self.assertEqual(self.library.step_trust_history("g1", "C"), [good])

    def test_the_table_is_versioned_and_not_deletable(self):
        """IF-302 v17: Example: definitions() lists step_trust; a fingerprint of null is valid, a missing one is not."""
        self.assertEqual(core_tables.definitions()["step_trust"], {"versioned": True, "deletable": False})
        self.assertIsNone(core_tables.validate("step_trust", {"fingerprint": None, "by": "anna", "time": "t"}))
        self.assertEqual(core_tables.validate("step_trust", {"by": "anna", "time": "t"}), {"rule": "schema", "detail": "fingerprint"})


if __name__ == "__main__":
    unittest.main()
