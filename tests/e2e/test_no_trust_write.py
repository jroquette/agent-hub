"""No source names Claude Code's trust file (ADR 0070, "No trust write"): ``hub web`` never writes
trust or anything else to ``~/.claude.json``, so no file under ``packages/*/src`` names that file or
its ``hasTrustDialogAccepted`` key. The end-to-end side is ``test_hub_web_session_permissions.py``'s
``test_never_writes_trust_when_session_starts``."""

from collections.abc import Iterable
from pathlib import Path

from tests.e2e.conftest import REPO_ROOT

TRUST_NAMES = (b".claude.json", b"hasTrustDialogAccepted")


def _sources(root: Path) -> list[Path]:
    """Every file under ``root``'s ``packages/*/src``."""
    return sorted(path for path in root.glob("packages/*/src/**/*") if path.is_file())


def _naming_trust(files: Iterable[Path]) -> list[Path]:
    """The files whose bytes name the trust file or its key."""
    return [path for path in files if any(name in path.read_bytes() for name in TRUST_NAMES)]


def test_names_no_trust_file_when_sources_scanned() -> None:
    sources = _sources(REPO_ROOT)

    assert sources, "no file under packages/*/src"
    assert _naming_trust(sources) == []


def test_finds_trust_name_when_planted_in_scanned_tree(tmp_path: Path) -> None:
    source = tmp_path / "packages" / "demo" / "src" / "demo"
    source.mkdir(parents=True)
    (source / "clean.py").write_text("SETTINGS = 'settings.json'\n", encoding="utf-8")
    (source / "path.py").write_text("TRUST = '~/.claude.json'\n", encoding="utf-8")
    (source / "key.js").write_text("entry.hasTrustDialogAccepted = true;\n", encoding="utf-8")

    found = _naming_trust(_sources(tmp_path))

    assert found == [source / "key.js", source / "path.py"]
