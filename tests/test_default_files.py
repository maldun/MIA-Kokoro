# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.
"""The files the core brings (G-V4.KOKORO T-24, D-1060; REQ-KOK-052, 053): offered beside an agent's own entries, replaced by an agent's
entry of the same name or ID and version. Run with: bash tools/run_tests.sh tests/test_default_files.py"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(HERE, "helpers"))

from markers import mark                                              # noqa: E402
from mia_kokoro import converted_run, events, library as library_module, library_constants, skill_store_constants  # noqa: E402
from mia_kokoro.library import Library                                # noqa: E402
from mia_kokoro.skill_store import SkillStore                         # noqa: E402
from mia_kokoro.storage import Storage                                # noqa: E402
from mia_kokoro.storage_files import FileBackend                      # noqa: E402
from mia_kokoro.toolbox import Toolbox                                # noqa: E402
from mia_kokoro.workflow_library import WorkflowLibrary               # noqa: E402

OWN_NODE = {"id": "code.tally", "version": 1, "title": "The agent's own tally", "kind": "code", "status": "tested", "body": {"function": "own_tally"}}


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fp:
        fp.write(text)


def skill(name, pipeline, version=1):
    return "---\nname: %s\nversion: %d\npipeline: %s\n---\n" % (name, version, pipeline)


class Folders(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="kok-defaults-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.skills = os.path.join(self.work, "skills")
        self.library = os.path.join(self.work, "library")


class Skills(Folders):
    @mark.req("REQ-KOK-053")
    def test_the_defaults_are_offered_beside_the_agents_skills(self):
        """Example: a folder with only greet.md -> greet and verify_claim; a folder that does not exist -> the defaults."""
        write(os.path.join(self.skills, "greet.md"), skill("greet", "own.rules@1"))
        store = SkillStore(self.skills)
        self.assertTrue({"greet", "verify_claim", "context_build"} <= set(store.names()))
        self.assertEqual((store.errors, store.folder), ({}, self.skills))
        self.assertIn("verify_claim", SkillStore(os.path.join(self.work, "nope")).names())

    @mark.req("REQ-KOK-053")
    def test_the_agents_skill_replaces_the_default_of_its_name_until_it_is_removed(self):
        """Example: an own file mine.md with name verify_claim wins without an error; after it is removed the default is back."""
        store = SkillStore(self.skills)
        for file_name in ("mine.md", "verify_claim.md"):
            path = os.path.join(self.skills, file_name)
            write(path, skill("verify_claim", "own.rules@1", 7))
            store.reload()
            self.assertEqual((store.get("verify_claim")["version"], store.errors), (7, {}))
            os.remove(path)
            self.assertTrue(store.reload())
            self.assertTrue(store.get("verify_claim")["path"].startswith(skill_store_constants.DEFAULT_SKILLS_DIR))

    @mark.req("REQ-KOK-053")
    def test_a_broken_file_of_the_agent_is_not_hidden_by_the_default_of_the_same_file(self):
        """Example: an own verify_claim.md without a front matter -> no skill verify_claim, its error under the agent's path."""
        path = os.path.join(self.skills, "verify_claim.md")
        write(path, "no front matter")
        store = SkillStore(self.skills)
        self.assertNotIn("verify_claim", store.names())
        self.assertEqual(list(store.errors), [path])


class Entries(Folders):
    @mark.req("REQ-KOK-053")
    def test_the_defaults_are_offered_beside_the_agents_entries(self):
        """Example: an empty agent folder -> verify.single and check.number, all shipped, no error."""
        library = Library(self.library)
        self.assertEqual(library.errors, {})
        self.assertEqual(library.resolve("verify.single@1", "pipeline")["_source"], "shipped")
        self.assertIn(("check.number", 1), library.nodes)

    @mark.req("REQ-KOK-053")
    def test_the_agents_entry_replaces_the_default_of_its_id_and_version(self):
        """Example: an own code.tally@1 is the one that resolves and no error is listed."""
        write(os.path.join(self.library, "nodes", "code.tally", "1.json"), json.dumps(OWN_NODE))
        library = Library(self.library)
        self.assertEqual((library.resolve("code.tally@1", "node")["body"], library.errors), ({"function": "own_tally"}, {}))

    def test_a_broken_entry_of_the_agent_leaves_the_default_in_use(self):
        """Example: an own nodes/check.number/1.json that is no JSON -> its error under the agent's path, check.number@1 is the core's."""
        path = os.path.join(self.library, "nodes", "check.number", "1.json")
        write(path, "{")
        library = Library(self.library)
        self.assertEqual(list(library.errors), [path])
        self.assertTrue(library.resolve("check.number@1", "node")["_path"].startswith(library_constants.DEFAULT_LIBRARY_DIR))

    def test_a_higher_version_of_the_core_wins_a_reference_without_version(self):
        """Example: the core has code.tally@2, the agent code.tally@1 -> "code.tally" is the core's, "code.tally@1" the agent's."""
        core = os.path.join(self.work, "core")
        write(os.path.join(core, "nodes", "code.tally", "2.json"), json.dumps(dict(OWN_NODE, version=2, title="The core's tally")))
        write(os.path.join(self.library, "nodes", "code.tally", "1.json"), json.dumps(OWN_NODE))
        with mock.patch.object(library_module, "DEFAULT_LIBRARY_DIR", core):
            library = Library(self.library)
        self.assertEqual(library.errors, {})
        self.assertEqual(library.resolve("code.tally", "node")["version"], 2)
        self.assertEqual(library.resolve("code.tally@1", "node")["title"], OWN_NODE["title"])

    def test_an_entry_of_the_user_folder_does_not_replace_a_default(self):
        """Example: data/library with code.tally@1 -> an error under its path, the default stays (versions are immutable, as before the move)."""
        user = os.path.join(self.work, "user")
        path = os.path.join(user, "nodes", "code.tally", "1.json")
        write(path, json.dumps(OWN_NODE))
        library = Library(self.library, user)
        self.assertEqual(list(library.errors), [path])
        self.assertNotEqual(library.resolve("code.tally@1", "node")["body"], {"function": "own_tally"})


class ByPath(Folders):
    """The readers that take folder paths."""

    @mark.req("REQ-KOK-052")
    def test_a_default_skill_is_converted_with_only_the_agents_folders(self):
        """Example: answer_step("verify_claim") with two empty folders names the result step var.verdict of verify.single."""
        os.makedirs(self.skills)
        self.assertEqual(converted_run.answer_step("verify_claim", self.skills, self.library), "var.verdict")

    @mark.req("REQ-KOK-052")
    def test_the_toolbox_is_seeded_with_the_default_nodes_and_the_agents(self):
        """Example: seeding an agent folder with its own code.tally gives its code and check.number; a retired own entry drops the default."""
        nodes = os.path.join(self.library, "nodes")
        write(os.path.join(nodes, "code.tally", "1.json"), json.dumps(OWN_NODE))
        write(os.path.join(nodes, "check.number", "1.json"), json.dumps(dict(OWN_NODE, id="check.number", status="retired")))
        workflows = WorkflowLibrary(Storage(FileBackend(os.path.join(self.work, "db"))))
        box = Toolbox(workflows, lambda account: True, events.EventStream())
        box.seed_shipped(nodes, with_core=True)
        seeded = workflows.list_ids("transforms")
        self.assertIn("view.verdict", seeded)
        self.assertNotIn("check.number", seeded)
        self.assertIn("own_tally", workflows.read("transforms", "code.tally")["doc"]["code"])

    def test_the_toolbox_is_seeded_with_the_folder_alone_unless_asked(self):
        """Example: seed_shipped(folder with code.tally) -> exactly ["code.tally"]."""
        nodes = os.path.join(self.library, "nodes")
        write(os.path.join(nodes, "code.tally", "1.json"), json.dumps(OWN_NODE))
        workflows = WorkflowLibrary(Storage(FileBackend(os.path.join(self.work, "db"))))
        Toolbox(workflows, lambda account: True, events.EventStream()).seed_shipped(nodes)
        self.assertEqual(workflows.list_ids("transforms"), ["code.tally"])

    def test_the_default_folders_are_inside_the_package(self):
        """Example: DEFAULT_LIBRARY_DIR holds source_trust.json."""
        self.assertTrue(os.path.isfile(os.path.join(library_constants.DEFAULT_LIBRARY_DIR, "source_trust.json")))


if __name__ == "__main__":
    unittest.main()
