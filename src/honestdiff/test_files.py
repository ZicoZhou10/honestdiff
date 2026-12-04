"""Test file path classification for Python projects (pytest / unittest)."""

from __future__ import annotations

from fnmatch import fnmatch
from pathlib import PurePosixPath

_NON_TEST_BASENAMES: frozenset[str] = frozenset(
    {
        "conftest.py",
        "__init__.py",
        "setup.py",
    }
)

_TEST_DIR_NAMES: frozenset[str] = frozenset({"tests", "test"})

_NON_TEST_SUBDIR_NAMES: frozenset[str] = frozenset(
    {
        "fixtures",
        "testdata",
        "test_data",
        "example_scripts",
        "samples",
        "assets",
        "data",
    }
)


def normalize_rel_path(path: str) -> str:
    """Normalize Windows/POSIX relative paths to clean POSIX form."""
    norm = path.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def is_test_file(path: str, extra_globs: list[str] | None = None) -> bool:
    """Return True if *path* refers to a Python test file.

    Matches standard pytest/unittest layouts cleanly on both ``/`` and ``\\``:
    - ``test_*.py`` and ``*_test.py`` (plus ``tests.py`` / ``test.py``)
    - Python files under ``tests/`` or ``test/`` directories, excluding
      ``conftest.py`` and ``__init__.py`` helpers (and fixture/data subdirs
      unless explicitly named ``test_*.py`` / ``*_test.py``).
    - Optional ``extra_globs`` matched against either normalized path or basename.
    """
    norm = normalize_rel_path(path)
    if not norm:
        return False

    pure = PurePosixPath(norm)
    basename = pure.name
    if not basename.endswith(".py"):
        return False

    if extra_globs:
        for raw_glob in extra_globs:
            pattern = normalize_rel_path(raw_glob)
            if not pattern:
                continue
            if fnmatch(norm, pattern) or fnmatch(basename, pattern):
                return True

    if basename in _NON_TEST_BASENAMES:
        return False

    parts_lower = [part.lower() for part in pure.parts[:-1]]

    if (
        basename.startswith("test_")
        or basename.endswith("_test.py")
        or basename in ("tests.py", "test.py")
    ):
        # Example/testdata scripts inside test harnesses (e.g. pytest's example_scripts)
        # are fixture inputs rather than runnable tests.
        if any(p in ("example_scripts", "testdata", "test_data") for p in parts_lower):
            return False
        return True

    if any(part in _TEST_DIR_NAMES for part in parts_lower):
        if any(part in _NON_TEST_SUBDIR_NAMES for part in parts_lower):
            return False
        return True

    return False
