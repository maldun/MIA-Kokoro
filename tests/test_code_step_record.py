# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.
"""Unit tests of a stored graph with a code step run through Core (REQ-CODE-006, 007, 012, 016 of MIA's G-V4.GRAPHAPI.CODE): the owner's trust is read from the
storage of the graphs, the run record names what ran. The acceptance checks are on MIA's side (TC-CODE-016).
Run with: python tests/test_code_step_record.py"""
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mia_kokoro import agent_registry, kokoro_setup, pipeline_graph                 # noqa: E402
from mia_kokoro.converted_run import code_toolbox                                   # noqa: E402
from mia_kokoro.sandbox import SandboxResult                                        # noqa: E402
from mia_kokoro.toolbox import Toolbox                                              # noqa: E402
from mia_kokoro.workflow_library import WorkflowLibrary                             # noqa: E402

TOOL = "code.python"
ID = "one.step@1"


class FakeSandbox:
    """gives a scripted result; it never runs the text"""

    def __init__(self):
        self.available, self.answer, self.calls = True, SandboxResult("ok", result=42), []

    def run(self, code, data=None, **options):
        self.calls.append((code, data))
        return self.answer


class CodeStepThroughCore(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="code-core-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.write("library/nodes/code.step/1.json", {"id": "code.step", "version": 1, "title": "s", "status": "tested", "kind": "code", "body": {"function": "shout"}})
        self.write("library/pipelines/one.step/1.json", {"id": "one.step", "version": 1, "title": "s", "status": "tested", "result": "out",
                                                         "nodes": [{"id": "a", "use": "code.step@1", "wire": {"text": "$input.text"}, "output": "out"}]})
        self.write("skills/step.md", "---\nname: step\npipeline: one.step@1\nmodel: {profile: light}\n---\n")
        self.shouted = []
        parts = [agent_registry.AgentParts("hello", functions={"shout": lambda text: self.shouted.append(text) or text.upper()})]
        self.services = kokoro_setup.build({"root": self.work}, model=object(), parts=parts)
        self.sandbox = self.services.core.sandbox = FakeSandbox()
        self.tables = self.services.core.graph_store.tables
        self.owner = Toolbox(WorkflowLibrary(self.tables), lambda account: account == "anna", None)

    def write(self, path, content):
        full = os.path.join(self.work, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as handle:
            handle.write(content if isinstance(content, str) else json.dumps(content))

    def save(self, code_step=True):
        """the stored graph of the skill, with IN -> C -> OUT and the code text TEXT beside its step"""
        library = self.services.library
        nodes = {"code.step": library.resolve("code.step@1", "node")}
        pipeline = {k: v for k, v in library.resolve(ID).items() if not k.startswith("_")}
        value = pipeline_graph.bind_skill(pipeline_graph.convert(pipeline, nodes, 60)["graph"], nodes, self.services.core.skills.get("step"))
        if code_step:
            value["nodes"] += [{"id": "IN", "data": {"type": "data", "value": 21}}, {"id": "TEXT", "data": {"type": "data", "value": "result = 1"}},
                               {"id": "C", "data": {"type": "transform", "toolbox_id": TOOL}}, {"id": "OUT", "data": {"type": "data"}}]
            value["edges"] += [{"id": "%s>%s" % pair, "from": pair[0], "to": pair[1], "data": data}
                               for pair, data in ((("IN", "C"), {}), (("TEXT", "C"), {"role": "code"}), (("C", "OUT"), {}))]
        self.assertTrue(self.services.graphs.save_graph(value).saved)

    def trust(self):
        self.owner.seed_code_tool()
        self.owner.set_trust(TOOL, "trusted", "anna")
        self.owner.trust_step(self.services.graphs.read_graph(ID), "C", "anna")

    def run_skill(self):
        result = self.services.core.run("step", {"text": "hi"}, started_by="command")
        return result, next(r for r in self.services.core.run_log.read() if r["id"] == result.run_id)

    def test_the_record_names_the_code_step_beside_the_graph(self):
        """REQ-CODE-016: Example: C trusted: done, code_steps has its fingerprint and the mark false; the skill's answer is as without C."""
        self.save()
        self.trust()
        result, record = self.run_skill()
        self.assertEqual((result.status, result.answer, record["graph"], record["graph_version"]), ("done", "HI", ID, 1), result.error)
        content = Toolbox.fingerprint(self.services.graphs.read_graph(ID), "C")
        self.assertEqual(record["code_steps"], [{"step": "C", "fingerprint": content, "changed_since_trusted": False}])
        self.assertEqual(self.sandbox.calls, [("result = 1", {"IN": 21})])

    def test_a_graph_without_a_code_step_has_no_such_field(self):
        self.save(code_step=False)
        result, record = self.run_skill()
        self.assertEqual((result.status, "code_steps" in record), ("done", False))

    def test_an_untrusted_code_step_refuses_the_run_before_any_step(self):
        """REQ-CODE-006, 007: Example: nothing trusted, not even a tool entry: refused in result and record, C and the reason named, no function called."""
        self.save()
        result, record = self.run_skill()
        self.assertEqual((result.status, record["status"], "code_steps" in record), ("refused", "refused", False))
        self.assertEqual(result.error, "the graph run ended with refused ['C']: tool_untrusted")
        self.assertEqual((self.shouted, self.sandbox.calls), ([], []))

    def test_a_graph_store_that_is_not_on_the_storage_layer_runs_no_code(self):
        """REQ-CODE-006: no place for the owner's trust. Example: the same trusted graph from a store with real False: refused, no call."""
        self.save()
        self.trust()
        store, stored = self.services.core.graph_store, self.services.graphs.read_graph(ID)
        store.real, store.read_graph, store.graph_versions = False, lambda *_args: stored, lambda _graph: [{"version": 1}]
        self.assertEqual((self.run_skill()[0].status, self.sandbox.calls), ("refused", []))

    def test_the_text_of_the_code_in_the_error_is_cut(self):
        """REQ-CODE-012 (F-7): the message may come from the code. Example: 10000 characters: the error names C and `error` and stays under 700."""
        self.save()
        self.trust()
        self.sandbox.answer = SandboxResult("error", error={"message": "x" * 10000})
        result, record = self.run_skill()
        self.assertEqual((result.status, record["error"]), ("error", result.error))
        self.assertIn("['C']: code_failed: C: error: xxx", result.error)
        self.assertLess(len(result.error), 700)

    def test_the_toolbox_of_a_run_has_no_owner(self):
        """REQ-CODE-013: a run never gives trust. Example: trust_step by anna through it: owner_only."""
        self.save()
        with self.assertRaises(Exception) as caught:
            code_toolbox(self.tables, self.sandbox, True).trust_step(self.services.graphs.read_graph(ID), "C", "anna")
        self.assertEqual(caught.exception.code, "owner_only")


if __name__ == "__main__":
    unittest.main()
