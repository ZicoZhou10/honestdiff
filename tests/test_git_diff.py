from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from honestdiff.git_diff import (
    GitDiffError,
    NotAGitRepositoryError,
    extract_git_snapshots,
    parse_name_status_z,
)


def _rmtree(path: Path) -> None:
    if not path.exists():
        return

    def _on_error(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
        except OSError:
            pass
        func(p)

    for attempt in range(5):
        try:
            if sys.version_info >= (3, 12):
                shutil.rmtree(path, onexc=_on_error)
            else:
                shutil.rmtree(path, onerror=_on_error)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.1)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        [
            "git",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.usebuiltinfsmonitor=false",
            *args,
        ],
        cwd=str(repo),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed ({proc.returncode}): "
            f"{proc.stderr.decode('utf-8', errors='replace')}"
        )
    return proc.stdout.decode("utf-8", errors="replace").strip()


def _init_repo(repo: Path) -> None:
    _git(repo, "init")
    _git(repo, "config", "user.name", "HonestDiff Test")
    _git(repo, "config", "user.email", "test@honestdiff.local")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "core.fsmonitor", "false")
    _git(repo, "config", "core.usebuiltinfsmonitor", "false")


def _write(repo: Path, rel_path: str, content: str) -> Path:
    full = repo / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(content, encoding="utf-8", newline="\n")
    return full


class TestParseNameStatusZ(unittest.TestCase):
    def test_parses_normal_and_rename_entries(self) -> None:
        raw = (
            b"M\x00src/app.py\x00"
            b"R085\x00tests/test_old.py\x00tests/test_new.py\x00"
            b"D\x00tests/test_gone.py\x00"
            b"A\x00tests/test added.py\x00"
        )
        parsed = parse_name_status_z(raw)
        self.assertEqual(
            parsed,
            [
                ("M", "src/app.py", None),
                ("R", "tests/test_new.py", "tests/test_old.py"),
                ("D", "tests/test_gone.py", None),
                ("A", "tests/test added.py", None),
            ],
        )

    def test_empty_input(self) -> None:
        self.assertEqual(parse_name_status_z(b""), [])


class TestGitDiffExtraction(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="honestdiff_git_"))
        self.repo = self.tmp_dir / "repo"
        self.repo.mkdir()
        _init_repo(self.repo)

    def tearDown(self) -> None:
        _rmtree(self.tmp_dir)

    def test_working_tree_staged_unstaged_untracked_and_filtering(self) -> None:
        _write(self.repo, ".gitignore", "ignored_dir/\n")
        _write(self.repo, "README.md", "# Demo\n")
        _write(self.repo, "src/calc.py", "def add(a, b):\n    return a + b\n")
        _write(
            self.repo,
            "tests/test_calc.py",
            "from src.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        )
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "initial")

        # Staged modification to src/calc.py
        _write(self.repo, "src/calc.py", "def add(a, b):\n    return int(a) + int(b)\n")
        _git(self.repo, "add", "src/calc.py")

        # Unstaged modification to tests/test_calc.py
        _write(
            self.repo,
            "tests/test_calc.py",
            "from src.calc import add\n\ndef test_add():\n    assert add(2, 2) == 4\n",
        )

        # Untracked python test file
        _write(self.repo, "tests/test_new.py", "def test_ok():\n    assert 1 + 1 == 2\n")

        # Non-python modification and gitignored python file should be ignored
        _write(self.repo, "README.md", "# Demo updated\n")
        _write(self.repo, "ignored_dir/test_ignored.py", "def test_x():\n    assert True\n")

        snaps = {s.path: s for s in extract_git_snapshots(self.repo)}
        self.assertEqual(set(snaps.keys()), {"src/calc.py", "tests/test_calc.py", "tests/test_new.py"})

        self.assertEqual(snaps["src/calc.py"].status, "M")
        self.assertIn("return a + b", snaps["src/calc.py"].before_source or "")
        self.assertIn("int(a) + int(b)", snaps["src/calc.py"].after_source or "")

        self.assertEqual(snaps["tests/test_calc.py"].status, "M")
        self.assertIn("add(1, 2) == 3", snaps["tests/test_calc.py"].before_source or "")
        self.assertIn("add(2, 2) == 4", snaps["tests/test_calc.py"].after_source or "")

        self.assertEqual(snaps["tests/test_new.py"].status, "A")
        self.assertIsNone(snaps["tests/test_new.py"].before_source)
        self.assertIn("test_ok", snaps["tests/test_new.py"].after_source or "")

    def test_staged_mode_reads_index_and_ignores_unstaged(self) -> None:
        v1 = "def test_v():\n    assert 1 == 1\n"
        v2 = "def test_v():\n    assert 2 == 2\n"
        v3 = "def test_v():\n    assert True\n"
        _write(self.repo, "tests/test_v.py", v1)
        _write(self.repo, "src/app.py", "x = 1\n")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "initial")

        # Stage v2, then overwrite working tree with v3 without staging
        _write(self.repo, "tests/test_v.py", v2)
        _git(self.repo, "add", "tests/test_v.py")
        _write(self.repo, "tests/test_v.py", v3)

        # Unstaged edit & untracked file must not appear in staged mode
        _write(self.repo, "src/app.py", "x = 2\n")
        _write(self.repo, "tests/test_untracked.py", "def test_u():\n    assert True\n")

        snaps = extract_git_snapshots(self.repo, staged=True)
        self.assertEqual([s.path for s in snaps], ["tests/test_v.py"])
        self.assertEqual(snaps[0].status, "M")
        self.assertEqual(snaps[0].before_source, v1)
        self.assertEqual(snaps[0].after_source, v2)

    def test_commit_range_two_dot_and_three_dot(self) -> None:
        _write(self.repo, "tests/test_keep.py", "def test_keep():\n    assert 1 == 1\n")
        _write(self.repo, "tests/test_drop.py", "def test_drop():\n    assert 2 == 2\n")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "c1")
        c1 = _git(self.repo, "rev-parse", "HEAD")

        _write(self.repo, "tests/test_keep.py", "def test_keep():\n    assert 1 == 1\n    assert 3 == 3\n")
        (self.repo / "tests/test_drop.py").unlink()
        _write(self.repo, "tests/test_added.py", "def test_added():\n    assert 4 == 4\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", "c2")
        c2 = _git(self.repo, "rev-parse", "HEAD")

        # Dirty working tree should not affect --range
        _write(self.repo, "tests/test_dirty.py", "def test_dirty():\n    assert True\n")

        snaps = {s.path: s for s in extract_git_snapshots(self.repo, commit_range=f"{c1}..{c2}")}
        self.assertEqual(set(snaps.keys()), {"tests/test_keep.py", "tests/test_drop.py", "tests/test_added.py"})
        self.assertEqual(snaps["tests/test_keep.py"].status, "M")
        self.assertEqual(snaps["tests/test_drop.py"].status, "D")
        self.assertIsNone(snaps["tests/test_drop.py"].after_source)
        self.assertIn("test_drop", snaps["tests/test_drop.py"].before_source or "")
        self.assertEqual(snaps["tests/test_added.py"].status, "A")
        self.assertIsNone(snaps["tests/test_added.py"].before_source)

        # Three-dot syntax should also resolve cleanly via merge-base
        snaps_three_dot = {
            s.path: s for s in extract_git_snapshots(self.repo, commit_range=f"{c1}...{c2}")
        }
        self.assertEqual(set(snaps_three_dot.keys()), set(snaps.keys()))

    def test_renamed_test_file_and_rename_to_non_python(self) -> None:
        alpha_body = (
            "def test_alpha_one():\n    assert 1 + 1 == 2\n\n"
            "def test_alpha_two():\n    assert 2 + 2 == 4\n\n"
            "def test_alpha_three():\n    assert 3 + 3 == 6\n"
        )
        beta_body = "def test_beta():\n    assert 'ok'.upper() == 'OK'\n"
        _write(self.repo, "tests/test_alpha.py", alpha_body)
        _write(self.repo, "tests/test_beta.py", beta_body)
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "initial")

        # Rename alpha with minor edit (R085/R09x) and rename beta to non-.py
        _git(self.repo, "mv", "tests/test_alpha.py", "tests/test_alpha_v2.py")
        _write(self.repo, "tests/test_alpha_v2.py", alpha_body + "\n# minor comment\n")
        _git(self.repo, "add", "tests/test_alpha_v2.py")
        _git(self.repo, "mv", "tests/test_beta.py", "tests/test_beta.py.bak")

        snaps = {s.path: s for s in extract_git_snapshots(self.repo, staged=True)}
        self.assertIn("tests/test_alpha_v2.py", snaps)
        alpha = snaps["tests/test_alpha_v2.py"]
        self.assertEqual(alpha.status, "R")
        self.assertEqual(alpha.old_path, "tests/test_alpha.py")
        self.assertEqual(alpha.before_source, alpha_body)
        self.assertIn("# minor comment", alpha.after_source or "")

        # Renamed away from .py should appear as a deletion of tests/test_beta.py
        self.assertIn("tests/test_beta.py", snaps)
        beta = snaps["tests/test_beta.py"]
        self.assertEqual(beta.status, "D")
        self.assertEqual(beta.before_source, beta_body)
        self.assertIsNone(beta.after_source)

    def test_deleted_test_file_in_working_tree(self) -> None:
        src = "def test_important():\n    assert 10 / 2 == 5\n"
        _write(self.repo, "tests/test_important.py", src)
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "initial")

        (self.repo / "tests/test_important.py").unlink()

        snaps = extract_git_snapshots(self.repo)
        self.assertEqual(len(snaps), 1)
        self.assertEqual(snaps[0].path, "tests/test_important.py")
        self.assertEqual(snaps[0].status, "D")
        self.assertEqual(snaps[0].before_source, src)
        self.assertIsNone(snaps[0].after_source)

    def test_repo_with_no_commits_graceful(self) -> None:
        _write(self.repo, "tests/test_staged.py", "def test_s():\n    assert 1 == 1\n")
        _git(self.repo, "add", "tests/test_staged.py")
        _write(self.repo, "tests/test_untracked.py", "def test_u():\n    assert 2 == 2\n")

        all_snaps = {s.path: s for s in extract_git_snapshots(self.repo)}
        self.assertEqual(set(all_snaps.keys()), {"tests/test_staged.py", "tests/test_untracked.py"})
        for snap in all_snaps.values():
            self.assertEqual(snap.status, "A")
            self.assertIsNone(snap.before_source)
            self.assertIsNotNone(snap.after_source)

        staged_snaps = extract_git_snapshots(self.repo, staged=True)
        self.assertEqual([s.path for s in staged_snaps], ["tests/test_staged.py"])
        self.assertEqual(staged_snaps[0].status, "A")

    def test_utf8_and_invalid_bytes_decoding(self) -> None:
        raw_bytes = b"# \xe4\xb8\xad\xe6\x96\x87 and bad \xff byte\ndef test_enc():\n    assert 1 == 1\n"
        p = self.repo / "tests/test_enc.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw_bytes)
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "initial")

        p.write_bytes(raw_bytes + b"    assert 2 == 2\n")
        snaps = extract_git_snapshots(self.repo)
        self.assertEqual(len(snaps), 1)
        self.assertIn("中文", snaps[0].before_source or "")
        self.assertIn("\ufffd", snaps[0].before_source or "")
        self.assertIn("assert 2 == 2", snaps[0].after_source or "")

    def test_subdirectory_repo_path_and_errors(self) -> None:
        _write(self.repo, "src/pkg/mod.py", "VALUE = 1\n")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "initial")
        _write(self.repo, "src/pkg/mod.py", "VALUE = 2\n")

        snaps = extract_git_snapshots(self.repo / "src" / "pkg")
        self.assertEqual(len(snaps), 1)
        self.assertEqual(snaps[0].path, "src/pkg/mod.py")

        non_git = self.tmp_dir / "not_a_repo"
        non_git.mkdir()
        with self.assertRaises(NotAGitRepositoryError):
            extract_git_snapshots(non_git)

        with self.assertRaises(GitDiffError):
            extract_git_snapshots(self.repo, staged=True, commit_range="HEAD~1..HEAD")

        with self.assertRaises(GitDiffError):
            extract_git_snapshots(self.repo, commit_range="deadbeef..HEAD")


if __name__ == "__main__":
    unittest.main()
