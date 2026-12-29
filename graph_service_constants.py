# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.
"""The constants of the graph services: statuses, build models, limits of a graph."""

import re
from typing import Final

# the statuses of the refusals (IF-104 v2/v3, IF-106)
HTTP_BAD_REQUEST: Final = 400
HTTP_NOT_FOUND: Final = 404
HTTP_CONFLICT: Final = 409
HTTP_UNPROCESSABLE: Final = 422
# the model profiles a build may name (IF-106)
BUILD_MODELS: Final = ("light", "full")

# the limits of the graph web part; the app passes its own to create_graph_v2_blueprint
# (IF-104 v4: route 1 `limits.label_chars`, route 15 the ID limit)
DEFAULT_LABEL_CHARS: Final = 50
DEFAULT_GRAPH_ID_MAX_CHARS: Final = 64
# an ID the stores keep as a file name or a path part: ASCII only, so that no ID
# exceeds a file-name limit or holds a NUL or a lone surrogate (IF-104 v4, A-408)
GRAPH_ID_CHARACTERS: Final = re.compile(r"[A-Za-z0-9._:-]+")
GRAPH_ID_RESERVED: Final = (".", "..")
