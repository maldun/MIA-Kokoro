# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.
"""The constants of the skill files: the default budget, the patterns of the parts."""

import os
import re
from types import MappingProxyType
from typing import Final

# the skills the core brings, offered beside those of every agent (D-1060)
DEFAULT_SKILLS_DIR: Final = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "skills"
)
DEFAULT_BUDGET: Final = MappingProxyType({"steps": 50, "seconds": 600})

FRONT_MATTER: Final = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.DOTALL)
SKILL_NAME: Final = re.compile(r"[a-z][a-z0-9_]{0,39}")
SCHEMA_BLOCK: Final = re.compile(r"```(?:json)?\s*\n(.*?)```", re.DOTALL)
BULLET: Final = re.compile(r"^\s*[-*]\s+(.*\S)\s*$", re.MULTILINE)

FENCE: Final = "```"
SECTION_MARK: Final = "## "  # starts a section
PART_MARK: Final = "### "  # starts a part of a section
