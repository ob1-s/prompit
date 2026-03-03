"""
Tests for prompit — only the behaviors that could silently break during a refactor.

Each test guards one specific invariant. If you change list_files, the formatter,
or the CLI, exactly the right test(s) should fail and point you to the problem.
"""

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from prompit.cli import app
from prompit.module import FileManager


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def tmp_repo(tmp_path: Path) -> Path:
    """A bare directory — NOT a git repo."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("print('hello')")
    (tmp_path / "src" / "utils.py").write_text("def noop(): pass")
    (tmp_path / "README.md").write_text("# readme")
    (tmp_path / "secret.env").write_text("API_KEY=hunter2")
    (tmp_path / ".gitignore").write_text("secret.env\n")
    return tmp_path


@pytest.fixture()
def git_repo(tmp_repo: Path) -> Path:
    """Same layout, initialised as a real git repository."""
    subprocess.run(["git", "init"], cwd=tmp_repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=tmp_repo, check=True, capture_output=True)
    return tmp_repo


def _names(files: list) -> set:
    return {Path(f).name for f in files}


# ---------------------------------------------------------------------------
# 1. Git and non-git paths must produce the same file list.
#    If this breaks, users get different LLM context depending on whether
#    .git exists — a silent, dangerous divergence.
# ---------------------------------------------------------------------------


def test_git_and_walk_produce_same_files(tmp_repo, git_repo):
    walk_names = _names(FileManager(directory=tmp_repo).list_files())
    git_names = _names(FileManager(directory=git_repo).list_files())
    assert walk_names == git_names


# ---------------------------------------------------------------------------
# 2. -a override hierarchy: add must beat gitignore AND -i.
#    If a refactor flips the priority, the user loses control.
# ---------------------------------------------------------------------------


def test_add_overrides_gitignore_and_exclude(tmp_repo):
    fm = FileManager(
        directory=tmp_repo,
        exclude_patterns=["src/utils.py"],
        add_patterns=["secret.env", "src/utils.py"],
    )
    names = {f.name for f in fm.list_files()}
    assert "secret.env" in names  # beats .gitignore
    assert "utils.py" in names  # beats -i


# ---------------------------------------------------------------------------
# 3. Smart un-pruning: -a for a file inside a gitignored directory must
#    un-prune ONLY that file, not leak the whole directory.
# ---------------------------------------------------------------------------


def test_add_inside_gitignored_dir_doesnt_leak(tmp_repo):
    vendor = tmp_repo / "vendor"
    vendor.mkdir()
    (vendor / "lib.py").write_text("# keep")
    (vendor / "other.py").write_text("# discard")
    gi = tmp_repo / ".gitignore"
    gi.write_text(gi.read_text() + "\nvendor/\n")

    fm = FileManager(directory=tmp_repo, add_patterns=["vendor/lib.py"])
    names = {f.name for f in fm.list_files()}
    assert "lib.py" in names
    assert "other.py" not in names


# ---------------------------------------------------------------------------
# 4. Output file must not include itself (inception bug).
# ---------------------------------------------------------------------------


def test_output_file_self_exclusion(tmp_repo):
    out = tmp_repo / "out.md"
    out.write_text("old")
    fm = FileManager(directory=tmp_repo, out_file_path=out.resolve())
    assert "out.md" not in {f.name for f in fm.list_files()}


# ---------------------------------------------------------------------------
# 5. CLI round-trip: write → recover command via --from-dump.
# ---------------------------------------------------------------------------

runner = CliRunner()


def test_cli_roundtrip(tmp_repo):
    out = tmp_repo / "out.md"
    result = runner.invoke(app, [str(tmp_repo), "-o", str(out)])
    assert result.exit_code == 0

    content = out.read_text()
    assert "main.py" in content
    assert "hunter2" not in content  # gitignored content absent

    result = runner.invoke(app, ["--from-dump", str(out)])
    assert result.exit_code == 0
    assert "prompit" in result.output
