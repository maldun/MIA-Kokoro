# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.
"""Unit tests of the code tool (REQ-CODE-006 to 013 of MIA's G-V4.GRAPHAPI.CODE): the shipped entry, the stage that hands the code text to the sandbox
and the refusal before the run. The acceptance checks are on MIA's side (TC-CODE-010 to 013).
Run with: python tests/test_code_tool.py"""
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mia_kokoro.converted_run import code_step_check, stages_from_toolbox           # noqa: E402
from mia_kokoro.graph_run import GraphRunner                                        # noqa: E402
from mia_kokoro.sandbox import BubblewrapSandbox, SandboxResult                     # noqa: E402
from mia_kokoro.storage import Storage                                              # noqa: E402
from mia_kokoro.storage_files import FileBackend                                    # noqa: E402
from mia_kokoro.toolbox import Toolbox, ToolboxError                                # noqa: E402
from mia_kokoro.workflow_library import WorkflowLibrary                             # noqa: E402

TOOL = "code.python"
DOUBLE = "result = data['x'] * 2"


class Events:
    def record(self, event):
        return None


class FakeSandbox:
    """counts its calls and gives a scripted result; it never runs the text"""

    def __init__(self, result=None, available=True):
        self.result, self.available, self.calls = result or SandboxResult("ok", result=42), available, []

    def run(self, code, data=None, **options):
        self.calls.append((code, data, options))
        return self.result


def edge(source, target, **data):
    return {"id": "%s>%s" % (source, target), "from": source, "to": target, "data": data}


def graph(text=DOUBLE):
    """the code step C: input IN (named x), code text TEXT, settings SET, output OUT"""
    return {"id": "g1", "nodes": [
        {"id": "IN", "data": {"type": "data"}}, {"id": "TEXT", "data": {"type": "data", "value": text}},
        {"id": "SET", "data": {"type": "data", "value": {"a": 1}}}, {"id": "C", "data": {"type": "transform", "toolbox_id": TOOL}},
        {"id": "OUT", "data": {"type": "data"}}],
        "edges": [edge("IN", "C", **{"as": "x"}), edge("TEXT", "C", role="code"), edge("SET", "C", role="settings"), edge("C", "OUT")]}


class CodeTool(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="code-tool-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.fake = FakeSandbox()
        self.toolbox = self.make(sandbox=self.fake)
        self.toolbox.seed_code_tool()

    def make(self, **options):
        library = WorkflowLibrary(Storage(FileBackend(self.root)), is_owner=lambda account: account == "anna")
        return Toolbox(library, lambda account: account == "anna", Events(), **options)

    def trust(self, value=None):
        self.toolbox.set_trust(TOOL, "trusted", "anna")
        self.toolbox.trust_step(value or graph(), "C", "anna")

    def run_graph(self, value=None, toolbox=None, check=True, **inputs):
        value, toolbox = value or graph(), toolbox or self.toolbox
        stages, trust = stages_from_toolbox(value, toolbox)
        available = toolbox.sandbox is not None and toolbox.sandbox.available
        code_check = (lambda g: toolbox.run_check(g, sandbox_available=available)) if check else None
        return GraphRunner(trust, code_check=code_check).run(value, stages, {"IN": 21, **inputs})

    def refusal(self, call, *args):
        with self.assertRaises(ToolboxError) as caught:
            call(*args)
        return caught.exception.code

    def test_the_seeded_entry_is_shipped_and_untrusted_and_a_second_call_changes_nothing(self):
        """REQ-CODE-010: Example: seed, trust by anna, seed again: still trusted, one entry."""
        entry = self.toolbox.look_up(TOOL)
        self.assertEqual((entry["trust"], entry["shipped"], self.toolbox.offer()), ("untrusted", True, [TOOL]))
        self.toolbox.set_trust(TOOL, "trusted", "anna")
        self.toolbox.seed_code_tool()
        self.assertEqual(self.toolbox.look_up(TOOL)["trust"], "trusted")

    def test_the_entry_runs_nothing_outside_the_sandbox(self):
        """REQ-CODE-011: Example: the trusted entry called as an ordinary transform or stage raises; the sandbox is not called."""
        self.trust()
        for call in (lambda: self.toolbox.run(TOOL, {"x": 1}), lambda: self.toolbox.run_stage(TOOL, {"x": 1}, {}, {})):
            with self.assertRaises(RuntimeError):
                call()
        self.assertEqual(self.fake.calls, [])

    def test_the_sandbox_gets_the_text_and_the_named_inputs_with_its_own_limits(self):
        """REQ-CODE-011, 012: Example: IN = 21 named x: one call with the text, {"x": 21} and the settings {"a": 1}, no option; no code text in the data."""
        self.trust()
        result = self.run_graph()
        self.assertEqual((result.status, result.values["OUT"]), ("done", 42))
        self.assertEqual(self.fake.calls, [(DOUBLE, {"x": 21, "settings": {"a": 1}}, {})])

    def test_a_step_without_settings_gets_only_its_inputs(self):
        """REQ-CODE-011: Example: no settings connection: the data are {"x": 21}; an input named settings is then an ordinary input."""
        value = graph()
        del value["edges"][2]
        self.trust(value)
        self.assertEqual(self.run_graph(value).status, "done")
        value["edges"][0]["data"]["as"] = "settings"
        self.assertEqual(self.run_graph(value).status, "done")
        self.assertEqual([call[1] for call in self.fake.calls], [{"x": 21}, {"settings": 21}])

    def test_settings_that_are_not_the_stored_ones_do_not_run(self):
        """REQ-CODE-003, 011: the fingerprint is that of the stored settings. Example: the run brings {"a": 2}, or true for 1: failed naming C, no call; {"a": 1} runs."""
        self.trust()
        for other in ({"a": 2}, {"a": True}, {}, "a"):
            with self.subTest(settings=other):
                result = self.run_graph(SET=other)
                self.assertEqual((result.status, result.named, self.fake.calls), ("failed", ["C"], []))
        self.assertEqual(self.run_graph(SET={"a": 1}).status, "done")

    def test_an_input_named_settings_beside_settings_does_not_run(self):
        """REQ-CODE-011: neither may hide the other. Example: IN is named settings and C has settings: failed naming C, no call."""
        value = graph()
        value["edges"][0]["data"]["as"] = "settings"
        self.trust(value)
        result = self.run_graph(value)
        self.assertEqual((result.status, result.named, self.fake.calls), ("failed", ["C"], []))

    def test_any_result_but_ok_fails_the_step(self):
        """REQ-CODE-012: Example: error, timeout, crashed, rejected, unavailable: failed naming C, and OUT gets no value."""
        self.trust()
        for status in ("error", "timeout", "crashed", "rejected", "unavailable"):
            with self.subTest(status=status):
                self.fake.result = SandboxResult(status, result="partial", error={"message": "no"})
                result = self.run_graph()
                self.assertEqual((result.status, result.named), ("failed", ["C"]))
                self.assertNotIn("OUT", result.values)

    def test_a_code_text_that_is_not_the_stored_one_does_not_run(self):
        """REQ-CODE-003, 006: the fingerprint is that of the stored text. Example: the run's inputs bring another text for TEXT: failed naming C, no call; the same text runs."""
        self.trust()
        result = self.run_graph(TEXT="result = 'other'")
        self.assertEqual((result.status, result.named, self.fake.calls), ("failed", ["C"], []))
        self.assertEqual(self.run_graph(TEXT=DOUBLE).status, "done")

    def test_an_input_with_the_name_of_the_code_text_never_becomes_code(self):
        """REQ-CODE-011: Example: IN is named TEXT too, so its value stands where the code text was: failed naming C, no call."""
        value = graph()
        value["edges"].append(value["edges"].pop(0))
        value["edges"][-1]["data"]["as"] = "TEXT"
        self.trust(value)
        result = self.run_graph(value)
        self.assertEqual((result.status, result.named, self.fake.calls), ("failed", ["C"], []))

    def test_the_stage_itself_refuses_an_untrusted_step(self):
        """REQ-CODE-006: a runner without the check runs no untrusted code. Example: tool trusted, step not, no code_check: failed naming C, no call."""
        self.toolbox.set_trust(TOOL, "trusted", "anna")
        result = self.run_graph(check=False)
        self.assertEqual((result.status, result.named, self.fake.calls), ("failed", ["C"], []))
        self.assertEqual(self.refusal(self.toolbox.run_code_step, graph(), "C", {"x": 1, "TEXT": DOUBLE}, {"a": 1}), "step_untrusted")

    def test_a_retired_tool_and_an_agent_without_trusted_code_run_nothing(self):
        """REQ-WFM-068, REQ-KOK-045: Example: trusted_code False: trusted_code_off; the entry retired: retired; no call."""
        self.trust()
        inputs = {"x": 1, "TEXT": DOUBLE}
        self.assertEqual(self.refusal(self.make(sandbox=self.fake, trusted_code=False).run_code_step, graph(), "C", inputs, {"a": 1}), "trusted_code_off")
        self.toolbox.set_lifecycle(TOOL, "retired", "anna")
        self.assertEqual(self.refusal(self.toolbox.run_code_step, graph(), "C", inputs, {"a": 1}), "retired")
        self.assertEqual(self.fake.calls, [])

    def test_without_a_sandbox_the_check_and_the_stage_refuse(self):
        """REQ-CODE-009: Example: no sandbox option, or one that is not available: refused, no_sandbox; a malformed step stays malformed; the default asks nothing."""
        self.trust()
        self.fake.available = False
        for toolbox in (self.toolbox, self.make()):
            result = self.run_graph(toolbox=toolbox)
            self.assertEqual((result.status, result.named, result.named_status), ("refused", ["C"], "no_sandbox"))
            self.assertEqual(self.refusal(toolbox.run_code_step, graph(), "C", {"x": 1, "TEXT": DOUBLE}, {"a": 1}), "no_sandbox")
        bare = graph()
        del bare["edges"][1]
        self.assertEqual(self.toolbox.run_check(bare, sandbox_available=False), [{"step": "C", "reason": "malformed_code_step"}])
        self.assertEqual(self.toolbox.run_check(graph()), [])
        self.assertEqual(self.fake.calls, [])

    def test_the_refusal_names_every_code_step_in_the_order_of_the_graph(self):
        """REQ-CODE-006, 007: Example: C and C2 both untrusted, C2 listed first: named [C2, C], the reason of the first."""
        value = graph()
        value["nodes"].insert(0, {"id": "C2", "data": {"type": "transform", "toolbox_id": TOOL}})
        value["nodes"].append({"id": "OUT2", "data": {"type": "data"}})
        value["edges"] += [edge("IN", "C2"), edge("TEXT", "C2", role="code"), edge("C2", "OUT2")]
        self.toolbox.set_trust(TOOL, "trusted", "anna")
        result = self.run_graph(value)
        self.assertEqual((result.status, result.named, result.named_status), ("refused", ["C2", "C"], "step_untrusted"))

    def test_the_result_names_what_each_code_step_ran_with(self):
        """REQ-CODE-016: Example: C trusted, then its text edited: code_steps has the current fingerprint and the mark true; trusted again: false."""
        self.trust()
        edited = graph("result = 1")
        for value, changed in ((graph(), False), (edited, True)):
            result = self.run_graph(value)
            self.assertEqual(result.code_steps, [{"step": "C", "fingerprint": Toolbox.fingerprint(value, "C"), "changed_since_trusted": changed}])
        self.toolbox.trust_step(edited, "C", "anna")
        self.assertFalse(self.run_graph(edited).code_steps[0]["changed_since_trusted"])

    def test_a_failed_run_names_the_code_steps_and_a_refused_one_none(self):
        """REQ-CODE-016: Example: the sandbox stops C: failed, code_steps names C; the trust taken back: refused, code_steps None; no check asked: None."""
        self.trust()
        self.fake.result = SandboxResult("timeout", error={"message": "too slow"})
        failed = self.run_graph()
        self.assertEqual((failed.status, [s["step"] for s in failed.code_steps]), ("failed", ["C"]))
        self.assertIsNone(self.run_graph(check=False).code_steps)
        self.toolbox.untrust_step(graph(), "C", "anna")
        refused = self.run_graph()
        self.assertEqual((refused.status, refused.code_steps), ("refused", None))

    def test_a_failed_step_keeps_the_text_of_its_error(self):
        """REQ-CODE-012 (F-7): Example: the sandbox stops C: `why` has the status and the message; a run that is done has none."""
        self.trust()
        self.assertIsNone(self.run_graph().why)
        self.fake.result = SandboxResult("timeout", error={"message": "too slow"})
        self.assertIn("timeout: too slow", self.run_graph().why)

    def test_the_check_of_a_graph_without_code_steps_asks_no_sandbox(self):
        """REQ-CODE-009: probing a sandbox is slow. Example: a graph of data steps only: [] and `available` was not read; with C it was."""
        asked = []

        class Asked(FakeSandbox):
            available = property(lambda self: asked.append(1) or True, lambda self, value: None)

        toolbox = self.make(sandbox=Asked())
        self.assertEqual(code_step_check(toolbox)({"id": "g", "nodes": [], "edges": []}), [])
        self.assertEqual(asked, [])
        self.assertEqual(code_step_check(toolbox)(graph()), [{"step": "C", "reason": "tool_untrusted"}])
        self.assertEqual(asked, [1])

    def test_the_real_sandbox_answers_the_doubling_step_as_the_fake_does(self):
        """TR-CODE-002: Example: x = 21: 42 from the host's sandbox; skipped where there is none."""
        real = BubblewrapSandbox()
        if not real.available:
            self.skipTest("no sandbox on this host (bubblewrap)")
        self.trust()
        result = self.run_graph(toolbox=self.make(sandbox=real))
        self.assertEqual((result.status, result.values["OUT"]), ("done", 42))


if __name__ == "__main__":
    unittest.main()
