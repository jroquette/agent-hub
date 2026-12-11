"""The folders a session ``hub web`` drives may read besides its cwd (ADR 0070, P8).

Pure: the paths are the listing's real paths and the temp folder the composition resolved once.
"""

import os
from collections.abc import Sequence

from agent_hub.core.agent_sessions.workdirs import WorkdirListing


def session_add_dirs(
    listing: WorkdirListing, cwd: str, *, temp_dir: str | None, given: Sequence[str] = ()
) -> tuple[str, ...]:
    """``given`` first, then the hub, the repos kept and ``temp_dir``; a workspace folder that is
    or holds ``cwd`` is left out. Order kept, no duplicates."""
    workspace = [*listing.workspace_paths(), *([temp_dir] if temp_dir else [])]
    kept = [*given, *(path for path in workspace if not _holds(path, cwd))]
    return tuple(dict.fromkeys(kept))


def _holds(folder: str, cwd: str) -> bool:
    """Whether ``cwd`` is ``folder`` or below it."""
    return cwd == folder or cwd.startswith(folder.rstrip(os.sep) + os.sep)
