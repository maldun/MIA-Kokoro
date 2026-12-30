# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.
"""The constants of the core.

The setting keys the core reads. MIA's own keys (character, chat, accounts, ports,
routes ...) are in constants.py of MIA, which imports these.
"""

from types import MappingProxyType
from typing import Final

# the full model of the chat (pin MP-full of eval-spec.md)
MODEL_KEY: Final = "version"
MODEL_LIGHT_KEY: Final = "version_light"  # the light model (pin MP-light)

# control_flow.py: a map with fewer items than this runs them one after the other
MIN_PARALLEL_ITEMS: Final = 2

# toolbox.py: trust and lifecycle of a transform, the shipped entries, the exchange form
TRUST: Final = ("untrusted", "trusted")
LIFECYCLE: Final = ("draft", "tested", "retired")
# Why a transform is untrusted (REQ-WFM-090): every import is untrusted, so this is the
# one reason that exists.
SHIPPED_AUTHOR: Final = "MIA"
SHIPPED_EVIDENCE: Final = "shipped with MIA"
REASON_IMPORTED: Final = "It came from outside MIA and was not reviewed."
# What an agent that sets nothing gets (REQ-KOK-038): the set-up of the core takes
# these. The classes made directly keep the three above, which MIA's records carry.
# Each is replaced by the setting of the same name (REQ-KOK-037).
NEUTRAL_SHIPPED_AUTHOR: Final = "agent"
NEUTRAL_SHIPPED_EVIDENCE: Final = "shipped with the core"
NEUTRAL_REASON_IMPORTED: Final = "It came from outside and was not reviewed."
NEUTRAL_DEFAULT_USER: Final = "agent"
NEUTRAL_UNREACHABLE_TEXT: Final = "The model server cannot be reached right now."
NEUTRAL_STORE_NAME: Final = "store.json"
REASON_UNTRUSTED_BY_OWNER: Final = "The owner took its trust back."
REASON_UNTRUSTED_BY_ACCOUNT: Final = "An account took its trust back."
# The exchange form (REQ-WFM-055). Extra fields such as `status` are allowed and
# dropped on import.
EXCHANGE_SCHEMA: Final = MappingProxyType(
    {
        "type": "object",
        "required": ["id", "version", "inputs", "outputs", "code"],
        "properties": {
            "id": {"type": "string", "minLength": 1},
            "version": {"type": "integer", "minimum": 1},
            "inputs": {"type": "object"},
            "outputs": {"type": "object"},
            "code": {"type": "string"},
        },
    }
)
# F-7: the toolbox that runs the code (only `_code_namespace` runs it) hands it its own
# common_operations, the module run_converted registers model and tools in; importing
# one could give a second module once both MIA.common_operations and common_operations
# are importable.
IMPORT_OPS: Final = "ops = common_operations\n"
# Kinds without a common function (script: its sandbox runs only in the old runner)
# still define the function, so a call is a clear refusal and not a KeyError.
REFUSED: Final = """

def run(args):
    raise RuntimeError({why!r})


def stage(inputs, outputs, node):
    raise RuntimeError({why!r})
"""
CONTROLS: Final = ("control.branch", "control.map", "control.loop")
CONTROL_CODE: Final = (
    IMPORT_OPS + "\n\ndef stage(inputs, outputs, node):\n"
    "    return ops.control_step(inputs, outputs, node)\n"
)

# IF-203 v6 (REQ-CODE-001 to 008): a code step has a connection of this role from the
# data step with its code text (D-426), or names the shipped code tool (D-729)
CODE_ROLE: Final = "code"
CODE_TOOL: Final = "code.python"
SETTINGS_ROLE: Final = "settings"  # the connections that bring the settings (D-740)
SETTINGS_INPUT: Final = "settings"  # the name the code reads its settings by (D-745)
# why a code step may not run, in the order they are asked (REQ-CODE-006 to 008)
MALFORMED_CODE_STEP: Final = "malformed_code_step"
NO_SANDBOX: Final = "no_sandbox"  # REQ-CODE-009
TOOL_UNTRUSTED: Final = "tool_untrusted"
STEP_UNTRUSTED: Final = "step_untrusted"
# the entry of the code tool holds no code of its own: the text is the step's and runs
# in the sandbox only (REQ-CODE-010, 011)
CODE_TOOL_WHY: Final = "code.python runs only as a code step, in the sandbox."

# Toolbox(): the options that may be given by position, in their order
TOOLBOX_POSITIONAL: Final = ("trusted_code",)
