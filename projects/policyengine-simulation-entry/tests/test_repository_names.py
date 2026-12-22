"""No file uses the planning name that API v2's workers had before their rename.

Two places keep it. The release history records the changes made under that
name. Four metadata keys are written inside every simulation output file;
those files are kept for good and read again when a run is reused, so a key
that changed would leave the stored files unreadable.
"""

from __future__ import annotations

import re
import subprocess

from workflow_script_support import REPOSITORY_ROOT

PLANNING_NAME = re.compile(rb"stage.?12", re.IGNORECASE)
RELEASE_HISTORY = ("CHANGELOG.md", "changelog.d/")
STORED_METADATA_KEYS = (
    b"policyengine.stage12.schema_version",
    b"policyengine.stage12.dtypes",
    b"policyengine.stage12.calculation_provenance",
    b"policyengine.stage12.uk_local_authority_metadata",
)


def _tracked_files() -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPOSITORY_ROOT, check=True, capture_output=True
    )
    return [name for name in listed.stdout.decode().split("\0") if name]


def _uses_the_planning_name(tracked_file: str) -> bool:
    if PLANNING_NAME.search(tracked_file.encode()):
        return True
    file_path = REPOSITORY_ROOT / tracked_file
    if not file_path.is_file():
        return False
    content = file_path.read_bytes()
    for metadata_key in STORED_METADATA_KEYS:
        content = content.replace(metadata_key, b"")
    return PLANNING_NAME.search(content) is not None


def test_only_the_release_history_and_stored_metadata_keys_use_the_planning_name():
    tracked_files = [
        name for name in _tracked_files() if not name.startswith(RELEASE_HISTORY)
    ]
    assert "projects/policyengine-simulation-entry/pyproject.toml" in tracked_files

    assert [name for name in tracked_files if _uses_the_planning_name(name)] == []
