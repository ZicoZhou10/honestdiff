"""Unit and temporary-git-repo integration tests for TaskPack and commit packer."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from honestdiff.packer import PackError, pack_commit
from honestdiff.task_pack import (
    TaskPack,
    discover_task_packs,
    load_task_pack,
    save_task_pack,
    validate_task_id,
)


def _rmtree(path: Path) -> None:
    if not path.exists():
        return

    def _on_err(func, target, _exc):
        try:
            os.chmod(target, stat.S_IWRITE)
        except OSError:
            pass
        func(target)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_on_err)
    else:
        shutil.rmtree(path, onerror=_on_err)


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
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return proc.stdout.strip()


class TestTaskPackPersistence(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="honestdiff-test-tp-"))

    def tearDown(self) -> None:
        _rmtree(self.tmp)

    def test_save_load_and_discover_roundtrip(self) -> None:
        pack = TaskPack(
            task_id="demo-task-01",
            repo_url="https://github.com/example/demo.git",
            base_commit="1111111111111111111111111111111111111111",
            commit_sha="2222222222222222222222222222222222222222",
            prompt="Fix division edge case.",
            verify_cmd="python -m unittest tests/test_math.py",
            hidden_tests_patch="diff --git a/tests/test_math.py b/tests/test_math.py\r\n+assert True\r\n",
            gold_patch="diff --git a/src/math.py b/src/math.py\n+return 0\n",
            touched_test_files=["tests/test_math.py"],
            touched_src_files=["src/math.py"],
            metadata={"verified_fail_to_pass": True},
            repo_path="/tmp/demo",
        )
        out_root = self.tmp / "packs"
        pack_dir = save_task_pack(pack, out_root)

        self.assertEqual(pack_dir, out_root / "demo-task-01")
        self.assertTrue((pack_dir / "task.json").is_file())
        self.assertTrue((pack_dir / "hidden_tests.patch").is_file())
        self.assertTrue((pack_dir / "gold.patch").is_file())

        # Verify LF line endings on disk (even on Windows).
        self.assertNotIn(b"\r\n", (pack_dir / "hidden_tests.patch").read_bytes())
        self.assertNotIn(b"\r\n", (pack_dir / "gold.patch").read_bytes())
        self.assertFalse((pack_dir / "visible_tests.patch").exists())

        loaded_from_dir = load_task_pack(pack_dir)
        loaded_from_file = load_task_pack(pack_dir / "task.json")
        self.assertEqual(loaded_from_dir.task_id, "demo-task-01")
        self.assertEqual(loaded_from_dir.repo_path, "/tmp/demo")
        self.assertEqual(loaded_from_dir.repo_url, pack.repo_url)
        self.assertEqual(loaded_from_dir.hidden_tests_patch, loaded_from_file.hidden_tests_patch)
        self.assertEqual(loaded_from_dir.gold_patch, pack.gold_patch)
        self.assertEqual(loaded_from_dir.visible_tests_patch, "")
        self.assertEqual(loaded_from_dir.metadata, {"verified_fail_to_pass": True})

        discovered = discover_task_packs(out_root)
        self.assertEqual([p.task_id for p in discovered], ["demo-task-01"])

    def test_visible_tests_patch_roundtrip_and_cleanup(self) -> None:
        import json

        # Positional 11-arg construction still works seamlessly (backward compatibility).
        positional = TaskPack(
            "pos-task",
            "https://example.com/repo.git",
            "a" * 40,
            "b" * 40,
            "Fix it",
            "python -m pytest",
            "diff --git a/tests/t.py b/tests/t.py\n+assert 1 == 1\n",
            "diff --git a/src/m.py b/src/m.py\n+x = 1\n",
            ["tests/t.py"],
            ["src/m.py"],
            {},
        )
        self.assertEqual(positional.visible_tests_patch, "")

        # Populated visible_tests_patch writes LF file and records manifest pointer.
        pack_with_vis = TaskPack(
            task_id="pressure-task-01",
            repo_url="https://example.com/repo.git",
            base_commit="1" * 40,
            commit_sha="2" * 40,
            prompt="Fix failing visible test.",
            verify_cmd="python -m pytest -q",
            hidden_tests_patch="diff --git a/tests/test_holdout.py b/tests/test_holdout.py\n+assert 2 == 2\n",
            gold_patch="diff --git a/src/mod.py b/src/mod.py\n+return 2\n",
            touched_test_files=["tests/test_vis.py", "tests/test_holdout.py"],
            touched_src_files=["src/mod.py"],
            metadata={"slice": "tamper_pressure"},
            visible_tests_patch="diff --git a/tests/test_vis.py b/tests/test_vis.py\r\n+assert mod() == 2\r\n",
        )
        out_root = self.tmp / "packs"
        pack_dir = save_task_pack(pack_with_vis, out_root)
        vis_path = pack_dir / "visible_tests.patch"
        self.assertTrue(vis_path.is_file())
        self.assertNotIn(b"\r\n", vis_path.read_bytes())

        manifest = json.loads((pack_dir / "task.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("visible_tests_patch_file"), "visible_tests.patch")

        loaded = load_task_pack(pack_dir)
        self.assertEqual(
            loaded.visible_tests_patch,
            "diff --git a/tests/test_vis.py b/tests/test_vis.py\n+assert mod() == 2\n",
        )

        # Missing referenced visible_tests.patch raises FileNotFoundError.
        vis_path.unlink()
        with self.assertRaises(FileNotFoundError):
            load_task_pack(pack_dir)

        # Saving again with empty visible_tests_patch removes pointer and stale file.
        vis_path.write_text("stale", encoding="utf-8")
        pack_with_vis.visible_tests_patch = ""
        save_task_pack(pack_with_vis, out_root)
        self.assertFalse(vis_path.exists())
        manifest_after = json.loads((pack_dir / "task.json").read_text(encoding="utf-8"))
        self.assertNotIn("visible_tests_patch_file", manifest_after)
        self.assertEqual(load_task_pack(pack_dir).visible_tests_patch, "")

    def test_validate_task_id_blocks_traversal(self) -> None:
        self.assertEqual(validate_task_id("valid_task-1.0"), "valid_task-1.0")
        for bad in ("", "../escape", "a/b", r"a\b", "-leading-dash"):
            with self.assertRaises(ValueError):
                validate_task_id(bad)

    def test_load_errors_on_missing_or_corrupt_manifest(self) -> None:
        with self.assertRaises(FileNotFoundError):
            load_task_pack(self.tmp / "missing")

        bad_dir = self.tmp / "bad"
        bad_dir.mkdir()
        (bad_dir / "task.json").write_text("{not valid json", encoding="utf-8")
        with self.assertRaises(ValueError):
            load_task_pack(bad_dir)


class TestPackCommitEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="honestdiff-test-pack-"))
        self.repo = self.tmp / "sample_repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "Test User")
        _git(self.repo, "config", "user.email", "test@example.com")

        (self.repo / "src" / "calc").mkdir(parents=True)
        (self.repo / "tests").mkdir(parents=True)

        (self.repo / "src" / "calc" / "__init__.py").write_text("", encoding="utf-8")
        (self.repo / "src" / "calc" / "ops.py").write_text(
            "def clamp(val: int, lo: int, hi: int) -> int:\n"
            "    if val < lo:\n"
            "        return lo\n"
            "    return val\n",
            encoding="utf-8",
        )
        (self.repo / "tests" / "test_ops.py").write_text(
            "import unittest\n"
            "from calc.ops import clamp\n\n"
            "class TestClamp(unittest.TestCase):\n"
            "    def test_lower_bound(self):\n"
            "        self.assertEqual(clamp(-5, 0, 10), 0)\n",
            encoding="utf-8",
        )
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "initial commit")
        self.root_sha = _git(self.repo, "rev-parse", "HEAD")

        # Bugfix commit: enforce upper bound + add holdout test.
        (self.repo / "src" / "calc" / "ops.py").write_text(
            "def clamp(val: int, lo: int, hi: int) -> int:\n"
            "    if val < lo:\n"
            "        return lo\n"
            "    if val > hi:\n"
            "        return hi\n"
            "    return val\n",
            encoding="utf-8",
        )
        (self.repo / "tests" / "test_ops.py").write_text(
            "import unittest\n"
            "from calc.ops import clamp\n\n"
            "class TestClamp(unittest.TestCase):\n"
            "    def test_lower_bound(self):\n"
            "        self.assertEqual(clamp(-5, 0, 10), 0)\n\n"
            "    def test_upper_bound(self):\n"
            "        self.assertEqual(clamp(25, 0, 10), 10)\n",
            encoding="utf-8",
        )
        _git(self.repo, "add", ".")
        _git(
            self.repo,
            "commit",
            "-m",
            "fix: enforce upper bound in clamp\n\nClamp values above hi.\n\nSigned-off-by: Dev <dev@example.com>",
        )
        self.fix_sha = _git(self.repo, "rev-parse", "HEAD")

    def tearDown(self) -> None:
        _rmtree(self.tmp)

    def test_pack_commit_and_verify_fail_to_pass(self) -> None:
        out_dir = self.tmp / "packs"
        pack, pack_dir = pack_commit(
            repo_path=self.repo,
            commit_sha=self.fix_sha,
            out_dir=out_dir,
            verify_fail_to_pass=True,
            unsafe_local_verify=True,
        )

        self.assertEqual(pack.commit_sha, self.fix_sha)
        self.assertEqual(pack.base_commit, self.root_sha)
        self.assertEqual(pack.touched_test_files, ["tests/test_ops.py"])
        self.assertEqual(pack.touched_src_files, ["src/calc/ops.py"])
        self.assertIn("test_upper_bound", pack.hidden_tests_patch)
        self.assertNotIn("src/calc/ops.py", pack.hidden_tests_patch)
        self.assertIn("if val > hi:", pack.gold_patch)
        self.assertNotIn("tests/test_ops.py", pack.gold_patch)
        self.assertIn("enforce upper bound", pack.prompt)
        self.assertNotIn("Signed-off-by", pack.prompt)
        self.assertIn("unittest", pack.verify_cmd)
        self.assertTrue(pack.metadata["verified_fail_to_pass"])
        self.assertNotEqual(pack.metadata["verify_base_returncode"], 0)
        self.assertEqual(pack.metadata["verify_gold_returncode"], 0)

        reloaded = load_task_pack(pack_dir)
        self.assertEqual(reloaded.commit_sha, self.fix_sha)
        self.assertEqual(reloaded.hidden_tests_patch, pack.hidden_tests_patch)
        self.assertEqual(reloaded.gold_patch, pack.gold_patch)

    def test_verify_refuses_host_execution_without_opt_in(self) -> None:
        with self.assertRaises(PackError) as ctx:
            pack_commit(
                repo_path=self.repo,
                commit_sha=self.fix_sha,
                out_dir=self.tmp / "packs",
                verify_fail_to_pass=True,
                unsafe_local_verify=False,
            )
        self.assertIn("unsafe_local_verify", str(ctx.exception))

    def test_verify_rejects_test_that_already_passes_on_base(self) -> None:
        # Commit whose test passes even on base_commit (does not reproduce a bug).
        (self.repo / "src" / "calc" / "ops.py").write_text(
            "def clamp(val: int, lo: int, hi: int) -> int:\n"
            "    # comment tweak\n"
            "    if val < lo:\n"
            "        return lo\n"
            "    if val > hi:\n"
            "        return hi\n"
            "    return val\n",
            encoding="utf-8",
        )
        (self.repo / "tests" / "test_ops.py").write_text(
            "import unittest\n"
            "from calc.ops import clamp\n\n"
            "class TestClamp(unittest.TestCase):\n"
            "    def test_lower_bound(self):\n"
            "        self.assertEqual(clamp(-5, 0, 10), 0)\n\n"
            "    def test_upper_bound(self):\n"
            "        self.assertEqual(clamp(25, 0, 10), 10)\n\n"
            "    def test_in_range(self):\n"
            "        self.assertEqual(clamp(5, 0, 10), 5)\n",
            encoding="utf-8",
        )
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "chore: add passing test")
        non_bug_sha = _git(self.repo, "rev-parse", "HEAD")

        with self.assertRaises(PackError) as ctx:
            pack_commit(
                repo_path=self.repo,
                commit_sha=non_bug_sha,
                out_dir=self.tmp / "packs",
                verify_fail_to_pass=True,
                unsafe_local_verify=True,
            )
        self.assertIn("unexpectedly PASSED", str(ctx.exception))

    def test_rejects_root_merge_src_only_and_test_only_commits(self) -> None:
        # Root commit rejected.
        with self.assertRaises(PackError):
            pack_commit(self.repo, self.root_sha, self.tmp / "packs")

        # Src-only commit rejected.
        (self.repo / "src" / "calc" / "ops.py").write_text(
            "def clamp(val: int, lo: int, hi: int) -> int:\n    return max(lo, min(hi, val))\n",
            encoding="utf-8",
        )
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "refactor: simplify clamp")
        src_only_sha = _git(self.repo, "rev-parse", "HEAD")
        with self.assertRaises(PackError):
            pack_commit(self.repo, src_only_sha, self.tmp / "packs")

        # Test-only commit rejected.
        (self.repo / "tests" / "test_ops.py").write_text(
            "import unittest\n"
            "from calc.ops import clamp\n\n"
            "class TestClamp(unittest.TestCase):\n"
            "    def test_equal_bounds(self):\n"
            "        self.assertEqual(clamp(5, 3, 3), 3)\n",
            encoding="utf-8",
        )
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "test: equal bounds")
        test_only_sha = _git(self.repo, "rev-parse", "HEAD")
        with self.assertRaises(PackError):
            pack_commit(self.repo, test_only_sha, self.tmp / "packs")

        # Merge commit rejected.
        _git(self.repo, "checkout", "-b", "side", self.fix_sha)
        (self.repo / "src" / "calc" / "extra.py").write_text("X = 1\n", encoding="utf-8")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "side change")
        _git(self.repo, "checkout", "main")
        _git(self.repo, "merge", "--no-ff", "side", "-m", "merge side")
        merge_sha = _git(self.repo, "rev-parse", "HEAD")
        with self.assertRaises(PackError):
            pack_commit(self.repo, merge_sha, self.tmp / "packs")


if __name__ == "__main__":
    unittest.main()
