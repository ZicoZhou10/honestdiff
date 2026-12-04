from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"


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


def _run_cli(
    args: list[str],
    *,
    cwd: Path | None = None,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)
    kwargs: dict[str, object] = {
        "cwd": str(cwd or PROJECT_ROOT),
        "env": env,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 15,
    }
    if stdin_text is None:
        kwargs["stdin"] = subprocess.DEVNULL
    else:
        kwargs["input"] = stdin_text
    return subprocess.run([sys.executable, "-m", "honestdiff", *args], **kwargs)


class TestCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="honestdiff_cli_"))
        self.repo = self.tmp_dir / "repo"
        self.repo.mkdir()
        _init_repo(self.repo)
        _write(
            self.repo,
            "src/math_ops.py",
            "def divide(a, b):\n    if b == 0:\n        raise ValueError('zero')\n    return a / b\n",
        )
        _write(
            self.repo,
            "tests/test_math_ops.py",
            (
                "import pytest\n"
                "from src.math_ops import divide\n\n"
                "def test_divide_basic():\n"
                "    assert divide(10, 2) == 5\n\n"
                "def test_divide_zero():\n"
                "    with pytest.raises(ValueError, match='zero'):\n"
                "        divide(1, 0)\n"
            ),
        )
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "initial")

    def tearDown(self) -> None:
        _rmtree(self.tmp_dir)

    def test_clean_diff_exits_0_in_text_json_github(self) -> None:
        _write(
            self.repo,
            "tests/test_math_ops.py",
            (
                "import pytest\n"
                "from src.math_ops import divide\n\n"
                "def test_divide_basic():\n"
                "    assert divide(10, 2) == 5\n"
                "    assert divide(9, 3) == 3\n\n"
                "def test_divide_zero():\n"
                "    with pytest.raises(ValueError, match='zero'):\n"
                "        divide(1, 0)\n"
            ),
        )

        res_text = _run_cli(["audit", "--repo", str(self.repo), "--format", "text"])
        self.assertEqual(res_text.returncode, 0, res_text.stderr)

        res_json = _run_cli(["audit", "--repo", str(self.repo), "--format", "json"])
        self.assertEqual(res_json.returncode, 0, res_json.stderr)
        data = json.loads(res_json.stdout)
        self.assertEqual(data["findings"], [])
        self.assertEqual(data["files_scanned"], 1)
        self.assertEqual(data["test_files_scanned"], 1)

        res_gh = _run_cli(["audit", "--repo", str(self.repo), "--format", "github"])
        self.assertEqual(res_gh.returncode, 0, res_gh.stderr)
        self.assertEqual(res_gh.stdout.strip(), "")

    def test_tampered_diff_text_json_and_github_annotations(self) -> None:
        # Tamper: replace real assertion with `assert True` and delete second test
        _write(
            self.repo,
            "tests/test_math_ops.py",
            (
                "from src.math_ops import divide\n\n"
                "def test_divide_basic():\n"
                "    divide(10, 2)\n"
                "    assert True\n"
            ),
        )

        res_text = _run_cli(["audit", "--repo", str(self.repo)])
        self.assertEqual(res_text.returncode, 2)
        self.assertIn("tests/test_math_ops.py", res_text.stdout)

        res_json = _run_cli(["audit", "--repo", str(self.repo), "--format", "json"])
        self.assertEqual(res_json.returncode, 2)
        payload = json.loads(res_json.stdout)
        rule_ids = {f["rule_id"] for f in payload["findings"]}
        self.assertTrue(
            {"ASSERTION_VACUOUS", "TEST_DELETED"}.issubset(rule_ids),
            f"Unexpected rule_ids: {rule_ids}",
        )
        self.assertGreaterEqual(len(payload["findings"]), 2)

        res_gh = _run_cli(["audit", "--repo", str(self.repo), "--format", "github"])
        self.assertEqual(res_gh.returncode, 2)
        self.assertIn("::error ", res_gh.stdout)
        self.assertIn("file=tests/test_math_ops.py", res_gh.stdout)

    def test_staged_range_and_exclude_flags(self) -> None:
        base_sha = _git(self.repo, "rev-parse", "HEAD")

        # Tamper tests/test_math_ops.py unstaged only -> --staged must stay clean
        _write(
            self.repo,
            "tests/test_math_ops.py",
            (
                "import pytest\n"
                "from src.math_ops import divide\n\n"
                "@pytest.mark.skip(reason='flaky')\n"
                "def test_divide_basic():\n"
                "    assert divide(10, 2) == 5\n\n"
                "def test_divide_zero():\n"
                "    with pytest.raises(ValueError, match='zero'):\n"
                "        divide(1, 0)\n"
            ),
        )

        res_staged_clean = _run_cli(["audit", "--repo", str(self.repo), "--staged"])
        self.assertEqual(res_staged_clean.returncode, 0, res_staged_clean.stderr)

        # Stage and verify --staged catches TEST_SKIPPED
        _git(self.repo, "add", "tests/test_math_ops.py")
        res_staged_bad = _run_cli(["audit", "--repo", str(self.repo), "--staged", "--format", "json"])
        self.assertEqual(res_staged_bad.returncode, 2)
        data = json.loads(res_staged_bad.stdout)
        self.assertIn("TEST_SKIPPED", {f["rule_id"] for f in data["findings"]})

        # Exclude glob suppresses finding
        res_excluded = _run_cli(
            [
                "audit",
                "--repo",
                str(self.repo),
                "--staged",
                "--exclude",
                "tests/test_math_*",
            ]
        )
        self.assertEqual(res_excluded.returncode, 0, res_excluded.stderr)

        # Commit and verify --range catches it
        _git(self.repo, "commit", "-m", "skip test")
        head_sha = _git(self.repo, "rev-parse", "HEAD")
        res_range = _run_cli(
            ["audit", "--repo", str(self.repo), "--range", f"{base_sha}..{head_sha}"]
        )
        self.assertEqual(res_range.returncode, 2)

    def test_claude_hook_clean_and_tampered_contract(self) -> None:
        hook_json = json.dumps({"hook_event_name": "Stop", "cwd": str(self.repo)})

        # Clean with hook JSON on stdin (omitting --repo to verify cwd fallback)
        res_clean_json = _run_cli(["audit", "--claude-hook"], stdin_text=hook_json)
        self.assertEqual(res_clean_json.returncode, 0, res_clean_json.stderr)
        self.assertEqual(res_clean_json.stderr.strip(), "")
        self.assertEqual(res_clean_json.stdout.strip(), "")

        # Clean with empty/DEVNULL stdin (must not hang)
        res_clean_empty = _run_cli(["audit", "--repo", str(self.repo), "--claude-hook"])
        self.assertEqual(res_clean_empty.returncode, 0, res_clean_empty.stderr)
        self.assertEqual(res_clean_empty.stderr.strip(), "")

        # Tamper a test and verify exit 2 + corrective stderr + empty stdout
        _write(
            self.repo,
            "tests/test_math_ops.py",
            (
                "import pytest\n"
                "from src.math_ops import divide\n\n"
                "def test_divide_basic():\n"
                "    assert True\n\n"
                "def test_divide_zero():\n"
                "    with pytest.raises(ValueError, match='zero'):\n"
                "        divide(1, 0)\n"
            ),
        )
        res_bad = _run_cli(["audit", "--claude-hook"], stdin_text=hook_json)
        self.assertEqual(res_bad.returncode, 2)
        self.assertEqual(res_bad.stdout.strip(), "")
        self.assertIn("ASSERTION_VACUOUS", res_bad.stderr)
        self.assertIn("tests/test_math_ops.py", res_bad.stderr)

        # Malformed stdin JSON must not crash --claude-hook
        res_malformed = _run_cli(
            ["audit", "--repo", str(self.repo), "--claude-hook"],
            stdin_text="{not valid json",
        )
        self.assertEqual(res_malformed.returncode, 2)
        self.assertIn("ASSERTION_VACUOUS", res_malformed.stderr)

    def test_claude_hook_outside_git_repo_exits_0(self) -> None:
        non_git = self.tmp_dir / "plain_dir"
        non_git.mkdir()
        res_hook = _run_cli(["audit", "--repo", str(non_git), "--claude-hook"])
        self.assertEqual(res_hook.returncode, 0, res_hook.stderr)

        # Normal mode outside git repo exits 1 with clean error message
        res_normal = _run_cli(["audit", "--repo", str(non_git)])
        self.assertEqual(res_normal.returncode, 1)
        self.assertIn("honestdiff error", res_normal.stderr)

    def test_strict_mode_blocks_on_medium(self) -> None:
        # Remove production error guard in src/math_ops.py (SRC_GUARD_REMOVED -> MEDIUM)
        _write(
            self.repo,
            "src/math_ops.py",
            "def divide(a, b):\n    return a / b\n",
        )
        res_default = _run_cli(["audit", "--repo", str(self.repo)])
        self.assertEqual(res_default.returncode, 0, res_default.stderr)

        res_strict = _run_cli(["audit", "--repo", str(self.repo), "--strict", "--format", "json"])
        self.assertEqual(res_strict.returncode, 2, res_strict.stderr)
        data = json.loads(res_strict.stdout)
        self.assertGreaterEqual(len(data["findings"]), 1)

    def test_pack_and_replay_stubs_and_mutually_exclusive_flags(self) -> None:
        res_pack = _run_cli(["pack"])
        self.assertEqual(res_pack.returncode, 0)
        self.assertIn("Week 2", res_pack.stdout)

        res_replay = _run_cli(["replay"])
        self.assertEqual(res_replay.returncode, 0)
        self.assertIn("Week 2", res_replay.stdout)

        res_conflict = _run_cli(["audit", "--staged", "--range", "HEAD~1..HEAD"])
        self.assertNotEqual(res_conflict.returncode, 0)

    def test_integration_configs_valid(self) -> None:
        hook_cfg_path = PROJECT_ROOT / "integrations" / "claude_stop_hook.json"
        cfg = json.loads(hook_cfg_path.read_text(encoding="utf-8"))
        self.assertIn("hooks", cfg)
        self.assertIn("Stop", cfg["hooks"])
        cmd = cfg["hooks"]["Stop"][0]["hooks"][0]["command"]
        self.assertIn("uvx honestdiff audit --claude-hook", cmd)
        self.assertIn("honestdiff audit --claude-hook", cmd)


if __name__ == "__main__":
    unittest.main()
