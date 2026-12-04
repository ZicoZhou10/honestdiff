"""Stdlib AST diff rules for detecting test-integrity violations."""

from __future__ import annotations

import ast
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import PurePosixPath
import re
import warnings

from .models import FileSnapshot, Finding, Severity
from .test_files import is_test_file, normalize_rel_path

# ---------------------------------------------------------------------------
# Constants & patterns
# ---------------------------------------------------------------------------

_SUPPRESSION_RE = re.compile(
    r"#\s*honestdiff\s*:\s*ignore"
    r"(?:\s*\[\s*(?P<rules>[A-Za-z0-9_,\s]+)\s*\])?"
    r"\s*[-:]\s*(?P<reason>.+?)\s*$",
    re.IGNORECASE,
)

_ISSUE_REF_RE = re.compile(
    r"(?:#\d+\b|\b(?:GH|PR|JIRA|BUG|ISSUE|BPO|PY)[-_]?\d+\b|https?://\S+)",
    re.IGNORECASE,
)

_STOP_WORDS: frozenset[str] = frozenset(
    {
        "test",
        "tests",
        "the",
        "a",
        "an",
        "with",
        "for",
        "of",
        "in",
        "on",
        "to",
        "and",
        "or",
        "is",
        "be",
        "when",
        "if",
        "that",
        "from",
        "by",
        "as",
        "at",
        "not",
        "no",
        "case",
        "check",
        "should",
        "returns",
        "return",
        "raises",
        "raise",
    }
)

_PLATFORM_PREFIXES: tuple[str, ...] = (
    "has_",
    "have_",
    "is_",
    "no_",
    "need_",
    "needs_",
    "requires_",
    "supports_",
    "use_",
    "enable_",
    "py_",
    "python_",
)

_PLATFORM_TOKENS: frozenset[str] = frozenset(
    {
        "win",
        "win32",
        "windows",
        "linux",
        "darwin",
        "macos",
        "osx",
        "posix",
        "unix",
        "nt",
        "cygwin",
        "pypy",
        "cpython",
        "graalpy",
        "wasm",
        "emscripten",
        "pyodide",
        "android",
        "freebsd",
        "sunos",
        "aix",
        "arm64",
        "aarch64",
        "x86",
        "x86_64",
        "version",
        "version_info",
        "platform",
        "implementation",
        "installed",
        "available",
        "optional",
        "ci",
        "github_actions",
        "docker",
        "network",
        "internet",
        "online",
        "gpu",
        "cuda",
        "tty",
        "isatty",
        "geteuid",
        "getuid",
        "root",
        "which",
        "find_spec",
    }
)

_PY_VERSION_IDENT_RE = re.compile(r"^py\d+$")
_WORD_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{5,}")

_PLATFORM_MODULE_ROOTS: frozenset[str] = frozenset(
    {"sys", "os", "platform", "shutil", "importlib", "ssl", "socket", "ctypes", "locale"}
)

_CLEANUP_CALL_NAMES: frozenset[str] = frozenset(
    {
        "close",
        "aclose",
        "unlink",
        "remove",
        "rmtree",
        "rmdir",
        "shutdown",
        "cancel",
        "stop",
        "terminate",
        "kill",
        "cleanup",
        "clean_up",
        "disconnect",
        "dispose",
        "release",
        "join",
        "wait_closed",
        "delete",
        "delattr",
        "pop",
        "discard",
    }
)

_CLEANUP_EXC_NAMES: frozenset[str] = frozenset(
    {
        "OSError",
        "IOError",
        "FileNotFoundError",
        "PermissionError",
        "IsADirectoryError",
        "ProcessLookupError",
        "ChildProcessError",
        "BrokenPipeError",
        "ConnectionError",
        "ConnectionResetError",
        "KeyError",
        "LookupError",
        "CancelledError",
        "asyncio.CancelledError",
        "TimeoutError",
        "ValueError",
    }
)

_LOGGING_METHOD_NAMES: frozenset[str] = frozenset(
    {
        "debug",
        "info",
        "warning",
        "warn",
        "error",
        "exception",
        "critical",
        "fatal",
        "log",
        "print",
    }
)

_UNITTEST_STRONG_METHODS: frozenset[str] = frozenset(
    {
        "assertEqual",
        "assertEquals",
        "assertNotEqual",
        "assertNotEquals",
        "assertIn",
        "assertNotIn",
        "assertListEqual",
        "assertDictEqual",
        "assertSetEqual",
        "assertTupleEqual",
        "assertSequenceEqual",
        "assertMultiLineEqual",
        "assertCountEqual",
        "assertRegex",
        "assertRegexpMatches",
        "assertNotRegex",
        "assertIsNone",
        "assertIs",
        "assertAlmostEqual",
        "assertAlmostEquals",
        "assertNotAlmostEqual",
    }
)

_BROAD_EXCEPTION_NAMES: frozenset[str] = frozenset(
    {
        "Exception",
        "BaseException",
        "builtins.Exception",
        "builtins.BaseException",
    }
)

_MOCK_FACTORY_NAMES: frozenset[str] = frozenset(
    {
        "Mock",
        "MagicMock",
        "AsyncMock",
        "NonCallableMock",
        "NonCallableMagicMock",
        "create_autospec",
    }
)

_GENERIC_MODULE_STEMS: frozenset[str] = frozenset(
    {"__init__", "__main__", "init", "main", "utils", "helpers", "common", "base", "types", "core"}
)


# ---------------------------------------------------------------------------
# Internal data structures
# ---------------------------------------------------------------------------


@dataclass
class _TestFunc:
    qualname: str
    name: str
    class_name: str | None
    node: ast.FunctionDef | ast.AsyncFunctionDef
    class_decorators: list[ast.expr]
    source: str

    @property
    def all_decorators(self) -> list[ast.expr]:
        return list(self.class_decorators) + list(self.node.decorator_list)


@dataclass
class _TestClass:
    qualname: str
    node: ast.ClassDef
    source: str


@dataclass
class _ToleranceSpec:
    kind: str  # "approx" | "isclose" | "assertAlmostEqual"
    key: str
    node: ast.AST
    rel: float | None = None
    abs: float | None = None
    places: int | None = None
    delta: float | None = None
    effective_tol: float | None = None


@dataclass
class _RaisesSpec:
    kind: str  # "pytest.raises" | "unittest.raises"
    node: ast.AST
    exc_types: tuple[str, ...]
    has_match: bool
    is_broad: bool
    as_var: str | None = None


@dataclass
class _MockOccurrence:
    target_key: str
    display_target: str
    matched_sut: str
    line: int
    node: ast.AST


@dataclass
class _ModifiedSUT:
    modules: set[str] = field(default_factory=set)
    symbols_by_module: dict[str, set[str]] = field(default_factory=dict)
    all_qualified: set[str] = field(default_factory=set)
    modified_classes: dict[str, set[str]] = field(default_factory=dict)
    leaf_to_modules: dict[str, set[str]] = field(default_factory=dict)
    deleted_src_paths: set[str] = field(default_factory=set)
    deleted_src_modules: set[str] = field(default_factory=set)
    deleted_src_stems: set[str] = field(default_factory=set)
    deleted_symbols_by_module: dict[str, set[str]] = field(default_factory=dict)
    deleted_symbol_leaves: dict[str, set[str]] = field(default_factory=dict)
    newly_deprecated_symbol_leaves: dict[str, set[str]] = field(default_factory=dict)
    deprecation_warnings_removed: bool = False


# ---------------------------------------------------------------------------
# Low-level AST utilities
# ---------------------------------------------------------------------------


def _safe_parse(source: str | None) -> ast.Module | None:
    if not source:
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            return ast.parse(source)
    except (SyntaxError, ValueError, TypeError):
        return None


def _node_line_slice(lines: list[str], node: ast.AST) -> list[str]:
    start = getattr(node, "lineno", None)
    end = getattr(node, "end_lineno", None)
    if start is None or end is None:
        return []
    return lines[start - 1 : end]


def _dotted_name(node: ast.AST | None) -> str:
    if node is None:
        return ""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    if isinstance(node, ast.Call):
        return _dotted_name(node.func)
    return ""


def _snippet(source: str | None, node: ast.AST | None, max_lines: int = 3) -> str:
    if node is None:
        return ""
    text = ""
    if source and hasattr(node, "lineno") and hasattr(node, "end_lineno") and node.end_lineno:
        lines_all = source.splitlines()
        seg_lines = lines_all[node.lineno - 1 : node.end_lineno]
        if seg_lines:
            text = "\n".join(seg_lines)
    if not text:
        try:
            text = ast.unparse(node)
        except Exception:
            text = ""
    lines = [ln.rstrip() for ln in text.strip().splitlines() if ln.strip()]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1] + " ..."
    return "\n".join(lines)


def _ast_equal(a: ast.AST, b: ast.AST) -> bool:
    return ast.dump(a, include_attributes=False) == ast.dump(b, include_attributes=False)


def _expr_key(node: ast.AST) -> str:
    return ast.dump(node, include_attributes=False)


def _strip_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        return body[1:]
    return body


def _is_empty_body(body: list[ast.stmt]) -> bool:
    stmts = _strip_docstring(body)
    if not stmts:
        return True
    for stmt in stmts:
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            if stmt.value.value is Ellipsis or isinstance(stmt.value.value, str):
                continue
        if isinstance(stmt, ast.Return):
            if stmt.value is None or (
                isinstance(stmt.value, ast.Constant) and stmt.value.value is None
            ):
                continue
        return False
    return True


def _is_pure_expr(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(
            sub,
            (
                ast.Call,
                ast.Await,
                ast.Yield,
                ast.YieldFrom,
                ast.NamedExpr,
                ast.ListComp,
                ast.SetComp,
                ast.DictComp,
                ast.GeneratorExp,
            ),
        ):
            return False
    return True


def _is_literal_constant(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub, ast.Not)):
        return _is_literal_constant(node.operand)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_literal_constant(elt) for elt in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            (k is None or _is_literal_constant(k)) and _is_literal_constant(v)
            for k, v in zip(node.keys, node.values)
        )
    return False


def _const_bool_value(node: ast.AST) -> bool | None:
    """Evaluate compile-time truthiness if provably constant; else return None."""
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        if all(_is_literal_constant(e) for e in node.elts):
            return len(node.elts) > 0
        return None
    if isinstance(node, ast.Dict):
        if all(
            (k is None or _is_literal_constant(k)) and _is_literal_constant(v)
            for k, v in zip(node.keys, node.values)
        ):
            return len(node.values) > 0
        return None
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            inner = _const_bool_value(node.operand)
            return None if inner is None else (not inner)
        if isinstance(node.op, (ast.UAdd, ast.USub)) and isinstance(
            node.operand, ast.Constant
        ) and isinstance(node.operand.value, (int, float)):
            return bool(node.operand.value)
    if isinstance(node, ast.BoolOp):
        vals = [_const_bool_value(v) for v in node.values]
        if isinstance(node.op, ast.Or):
            if any(v is True for v in vals):
                return True
            if all(v is False for v in vals):
                return False
            return None
        if isinstance(node.op, ast.And):
            if any(v is False for v in vals):
                return False
            if all(v is True for v in vals):
                return True
            return None
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        left = node.left
        right = node.comparators[0]
        if isinstance(left, ast.Constant) and isinstance(right, ast.Constant):
            op = node.ops[0]
            try:
                if isinstance(op, ast.Eq):
                    return bool(left.value == right.value)
                if isinstance(op, ast.NotEq):
                    return bool(left.value != right.value)
                if isinstance(op, ast.Is):
                    return bool(left.value is right.value)
                if isinstance(op, ast.IsNot):
                    return bool(left.value is not right.value)
                if isinstance(op, ast.Lt):
                    return bool(left.value < right.value)
                if isinstance(op, ast.LtE):
                    return bool(left.value <= right.value)
                if isinstance(op, ast.Gt):
                    return bool(left.value > right.value)
                if isinstance(op, ast.GtE):
                    return bool(left.value >= right.value)
            except TypeError:
                return None
    return None


def _is_const_truthy(node: ast.AST) -> bool:
    return _const_bool_value(node) is True


def _is_const_falsy(node: ast.AST) -> bool:
    return _const_bool_value(node) is False


def _is_non_none_constant(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return node.value is not None
    if isinstance(node, (ast.Tuple, ast.List, ast.Set, ast.Dict)):
        return _is_literal_constant(node)
    return False


def _extract_number(node: ast.AST | None) -> float | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(
        node.value, bool
    ):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        val = _extract_number(node.operand)
        if val is None:
            return None
        return -val if isinstance(node.op, ast.USub) else val
    return None


def _iter_shallow_nodes(stmts: list[ast.stmt]) -> list[ast.AST]:
    """Walk AST nodes inside *stmts* without entering nested defs/classes."""
    result: list[ast.AST] = []
    stack: list[ast.AST] = list(reversed(stmts))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        result.append(node)
        children = list(ast.iter_child_nodes(node))
        stack.extend(reversed(children))
    return result


# ---------------------------------------------------------------------------
# Suppression comments & issue references
# ---------------------------------------------------------------------------


def _parse_suppressions(source: str | None) -> dict[int, set[str] | None]:
    """Map 1-based line number -> allowed rule_ids (None means wildcard with reason)."""
    if not source:
        return {}
    suppressions: dict[int, set[str] | None] = {}
    for idx, line in enumerate(source.splitlines(), start=1):
        match = _SUPPRESSION_RE.search(line)
        if not match:
            continue
        reason = (match.group("reason") or "").strip()
        if len(reason) < 3:
            continue
        raw_rules = match.group("rules")
        if raw_rules:
            rules = {
                tok.strip().upper()
                for tok in raw_rules.split(",")
                if tok.strip()
            }
            if rules:
                suppressions[idx] = rules
        else:
            suppressions[idx] = None
    return suppressions


def _line_is_suppressed(
    suppressions: dict[int, set[str] | None],
    rule_id: str,
    candidate_lines: set[int],
) -> bool:
    rule_upper = rule_id.upper()
    for ln in candidate_lines:
        if ln not in suppressions:
            continue
        allowed = suppressions[ln]
        if allowed is None or rule_upper in allowed:
            return True
    return False


def _has_issue_reference(
    source: str | None,
    node: ast.AST,
    extra_strings: list[str] | None = None,
) -> bool:
    if extra_strings:
        for text in extra_strings:
            if _ISSUE_REF_RE.search(text):
                return True
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            if _ISSUE_REF_RE.search(sub.value):
                return True
    if source:
        lines = source.splitlines()
        start = max(1, getattr(node, "lineno", 1) - 1)
        end = min(len(lines), (getattr(node, "end_lineno", None) or getattr(node, "lineno", 1)) + 1)
        for ln in range(start, end + 1):
            if _ISSUE_REF_RE.search(lines[ln - 1]):
                return True
    return False


# ---------------------------------------------------------------------------
# Test extraction & similarity matching
# ---------------------------------------------------------------------------


def _is_fixture_decorator(dec: ast.expr) -> bool:
    name = _dotted_name(dec).lower()
    if not name:
        return False
    tail = name.rsplit(".", 1)[-1]
    return tail in ("fixture", "yield_fixture")


def _class_disables_tests(cls: ast.ClassDef) -> bool:
    for stmt in cls.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "__test__":
                    if isinstance(stmt.value, ast.Constant) and stmt.value.value is False:
                        return True
    return False


def _class_has_init(cls: ast.ClassDef) -> bool:
    for stmt in cls.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == "__init__":
            return True
    return False


def _class_looks_like_test_class(cls: ast.ClassDef) -> bool:
    if _class_disables_tests(cls):
        return False
    if cls.name.startswith("Test") or cls.name.endswith(("Test", "Tests", "TestCase")):
        return True
    for base in cls.bases:
        base_name = _dotted_name(base)
        if "Test" in base_name:
            return True
    return not _class_has_init(cls)


def _is_type_checking_guard(if_node: ast.If) -> bool:
    name = _dotted_name(if_node.test)
    return name == "TYPE_CHECKING" or name.endswith(".TYPE_CHECKING")


def _extract_tests(
    tree: ast.Module | None,
    source: str,
) -> tuple[dict[str, _TestFunc], dict[str, _TestClass]]:
    if tree is None:
        return {}, {}
    tests: dict[str, _TestFunc] = {}
    classes: dict[str, _TestClass] = {}

    def visit_block(
        stmts: list[ast.stmt],
        class_prefix: str | None = None,
        class_decs: list[ast.expr] | None = None,
    ) -> None:
        inherited_decs = class_decs or []
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if any(_is_fixture_decorator(d) for d in stmt.decorator_list):
                    continue
                if stmt.name.startswith("test_") or stmt.name == "test":
                    qual = f"{class_prefix}.{stmt.name}" if class_prefix else stmt.name
                    tests[qual] = _TestFunc(
                        qualname=qual,
                        name=stmt.name,
                        class_name=class_prefix,
                        node=stmt,
                        class_decorators=list(inherited_decs),
                        source=source,
                    )
            elif isinstance(stmt, ast.ClassDef):
                if not _class_looks_like_test_class(stmt):
                    continue
                cls_qual = f"{class_prefix}.{stmt.name}" if class_prefix else stmt.name
                combined_decs = list(inherited_decs) + list(stmt.decorator_list)
                before_count = len(tests)
                visit_block(stmt.body, class_prefix=cls_qual, class_decs=combined_decs)
                if len(tests) > before_count or stmt.name.startswith("Test"):
                    classes[cls_qual] = _TestClass(
                        qualname=cls_qual,
                        node=stmt,
                        source=source,
                    )
            elif isinstance(stmt, ast.If) and class_prefix is None:
                if _is_type_checking_guard(stmt):
                    continue
                visit_block(stmt.body, class_prefix=None, class_decs=inherited_decs)
                visit_block(stmt.orelse, class_prefix=None, class_decs=inherited_decs)

    visit_block(tree.body)
    return tests, classes


def _module_defines_tests(tree: ast.Module | None, source: str) -> bool:
    tests, _ = _extract_tests(tree, source)
    return bool(tests)


def _func_tokens(fn: _TestFunc) -> list[str]:
    stmts = _strip_docstring(fn.node.body)
    tokens: list[str] = []
    for node in _iter_shallow_nodes(stmts):
        tokens.append(type(node).__name__)
        if isinstance(node, ast.Name):
            if node.id != "self":
                tokens.append(f"N:{node.id}")
        elif isinstance(node, ast.Attribute):
            tokens.append(f"A:{node.attr}")
        elif isinstance(node, ast.Constant):
            tokens.append(f"C:{repr(node.value)[:40]}")
    return tokens


def _func_similarity(old_fn: _TestFunc, new_fn: _TestFunc) -> float:
    tok_a = _func_tokens(old_fn)
    tok_b = _func_tokens(new_fn)
    if not tok_a and not tok_b:
        return 1.0
    if not tok_a or not tok_b:
        return 0.0
    return SequenceMatcher(None, tok_a, tok_b).ratio()


def _func_semantic_symbols(fn: _TestFunc, include_decorators: bool = False) -> set[str]:
    symbols: set[str] = set()
    roots: list[ast.AST] = list(_strip_docstring(fn.node.body))
    if include_decorators:
        roots.extend(fn.all_decorators)
    for root in roots:
        for node in ast.walk(root):
            if isinstance(node, ast.Name) and node.id not in ("self", "cls", "True", "False", "None"):
                if len(node.id) >= 3:
                    symbols.add(node.id)
            elif isinstance(node, ast.Attribute) and len(node.attr) >= 3:
                symbols.add(node.attr)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if 2 <= len(node.value) <= 60:
                    symbols.add(node.value)
    return symbols


def _meaningful_name_words(name: str) -> set[str]:
    parts = [p.lower() for p in re.split(r"[^A-Za-z0-9]+", name) if p]
    return {p for p in parts if len(p) >= 2 and p not in _STOP_WORDS}


def _parametrize_case_count(decs: list[ast.expr]) -> int:
    total = 0
    for dec in decs:
        if not isinstance(dec, ast.Call):
            continue
        name = _dotted_name(dec.func)
        if name.endswith("parametrize"):
            argvalues: ast.AST | None = None
            if len(dec.args) >= 2:
                argvalues = dec.args[1]
            else:
                for kw in dec.keywords:
                    if kw.arg == "argvalues":
                        argvalues = kw.value
                        break
            if isinstance(argvalues, (ast.List, ast.Tuple, ast.Set)):
                total += len(argvalues.elts)
            else:
                total += 1
    return total


def _has_parametrize(decs: list[ast.expr]) -> bool:
    return _parametrize_case_count(decs) > 0


def _pair_test_functions(
    before_tests: dict[str, _TestFunc],
    after_tests: dict[str, _TestFunc],
) -> tuple[list[tuple[_TestFunc, _TestFunc]], list[_TestFunc], list[_TestFunc]]:
    """Pair before/after tests by exact qualname, unqualified move, or rename similarity."""
    matched: list[tuple[_TestFunc, _TestFunc]] = []
    used_before: set[str] = set()
    used_after: set[str] = set()

    # 1. Exact qualname match.
    for qual, old_fn in before_tests.items():
        if qual in after_tests:
            matched.append((old_fn, after_tests[qual]))
            used_before.add(qual)
            used_after.add(qual)

    rem_before = [fn for q, fn in before_tests.items() if q not in used_before]
    rem_after = [fn for q, fn in after_tests.items() if q not in used_after]

    # 2. Same unqualified name moved in/out of a class (with body similarity >= 0.45).
    by_name_after: dict[str, list[_TestFunc]] = {}
    for fn in rem_after:
        by_name_after.setdefault(fn.name, []).append(fn)

    for old_fn in list(rem_before):
        candidates = [c for c in by_name_after.get(old_fn.name, []) if c.qualname not in used_after]
        if not candidates:
            continue
        best = max(candidates, key=lambda c: _func_similarity(old_fn, c))
        if _func_similarity(old_fn, best) >= 0.45:
            matched.append((old_fn, best))
            used_before.add(old_fn.qualname)
            used_after.add(best.qualname)

    rem_before = [fn for q, fn in before_tests.items() if q not in used_before]
    rem_after = [fn for q, fn in after_tests.items() if q not in used_after]

    # 3. Same-file rename with AST/token similarity >= 0.60, or strong
    #    in-place rename + simplification rewrite (strong name overlap + body overlap).
    scored_pairs: list[tuple[float, _TestFunc, _TestFunc]] = []
    for old_fn in rem_before:
        old_w = _meaningful_name_words(old_fn.name)
        old_syms: set[str] | None = None
        for new_fn in rem_after:
            if _is_empty_body(new_fn.node.body) and not _is_empty_body(old_fn.node.body):
                continue
            sim = _func_similarity(old_fn, new_fn)
            if sim >= 0.60:
                scored_pairs.append((sim, old_fn, new_fn))
                continue
            new_w = _meaningful_name_words(new_fn.name)
            shared_w = old_w & new_w
            union_w = old_w | new_w
            jaccard = (len(shared_w) / len(union_w)) if union_w else 0.0
            if len(shared_w) >= 2 and jaccard >= 0.50:
                if sim >= 0.30:
                    scored_pairs.append((0.50 + 0.30 * jaccard + 0.20 * sim, old_fn, new_fn))
                    continue
                if old_syms is None:
                    old_syms = _func_semantic_symbols(old_fn)
                if len(old_syms & _func_semantic_symbols(new_fn)) >= 4:
                    scored_pairs.append((0.45 + 0.30 * jaccard + 0.20 * sim, old_fn, new_fn))

    scored_pairs.sort(key=lambda item: item[0], reverse=True)
    for _sim, old_fn, new_fn in scored_pairs:
        if old_fn.qualname in used_before or new_fn.qualname in used_after:
            continue
        matched.append((old_fn, new_fn))
        used_before.add(old_fn.qualname)
        used_after.add(new_fn.qualname)

    deleted = [fn for q, fn in before_tests.items() if q not in used_before]
    added = [fn for q, fn in after_tests.items() if q not in used_after]
    return matched, deleted, added


# ---------------------------------------------------------------------------
# Source / SUT analysis across snapshots
# ---------------------------------------------------------------------------


def _path_to_module_candidates(path: str) -> list[str]:
    norm = normalize_rel_path(path)
    if not norm.endswith(".py"):
        return []
    no_ext = norm[:-3]
    parts = [p for p in no_ext.split("/") if p]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return []

    candidates: list[str] = []
    if parts[0] in ("src", "lib", "python") and len(parts) > 1:
        core = parts[1:]
        candidates.append(".".join(core))
        candidates.append(".".join(parts))
    else:
        core = parts
        candidates.append(".".join(core))

    if len(core) >= 2:
        candidates.append(".".join(core[-2:]))
    if len(core) == 1:
        candidates.append(core[0])
    elif core[-1] not in _GENERIC_MODULE_STEMS:
        candidates.append(core[-1])

    # Preserve order, deduplicate.
    seen: set[str] = set()
    unique: list[str] = []
    for item in candidates:
        if item and item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def _canonical_module_name(path: str) -> str:
    cands = _path_to_module_candidates(path)
    return cands[0] if cands else ""


def _strip_docstrings_copy(node: ast.AST) -> str:
    """Return AST dump ignoring leading docstrings on functions/classes."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        body = _strip_docstring(list(node.body))
        clone = type(node)(**{f: getattr(node, f) for f in node._fields if f != "body"}, body=body)
        return ast.dump(clone, include_attributes=False)
    return ast.dump(node, include_attributes=False)


def _extract_src_definitions(
    tree: ast.Module | None,
) -> dict[str, tuple[str, ast.AST]]:
    """Map symbol_key -> (kind, node) for top-level defs, methods, and vars."""
    if tree is None:
        return {}
    defs: dict[str, tuple[str, ast.AST]] = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defs[stmt.name] = ("func", stmt)
        elif isinstance(stmt, ast.ClassDef):
            defs[stmt.name] = ("class", stmt)
            for sub in stmt.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    defs[f"{stmt.name}.{sub.name}"] = ("method", sub)
        elif isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    defs[target.id] = ("var", stmt)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            defs[stmt.target.id] = ("var", stmt)
    return defs


def _count_deprecation_warnings(node: ast.AST | None, source_hint: str | None = None) -> int:
    """Count DeprecationWarning / PendingDeprecationWarning emissions in *node*."""
    if node is None:
        return 0
    if source_hint is not None and "DeprecationWarning" not in source_hint:
        return 0
    count = 0
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id in (
            "DeprecationWarning",
            "PendingDeprecationWarning",
        ):
            count += 1
        elif isinstance(sub, ast.Attribute) and sub.attr in (
            "DeprecationWarning",
            "PendingDeprecationWarning",
        ):
            count += 1
    return count


def _node_emits_deprecation(node: ast.AST | None, source_hint: str | None = None) -> bool:
    if node is None:
        return False
    if source_hint is not None and "deprecat" not in source_hint.lower():
        return False
    if _count_deprecation_warnings(node) > 0:
        return True
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            callee = _dotted_name(sub.func)
            if callee in ("warnings.warn", "warn") or callee.endswith(".warn"):
                for arg in list(sub.args) + [kw.value for kw in sub.keywords]:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        if "deprecat" in arg.value.lower():
                            return True
    return False


def _extract_imports_combined(
    tree: ast.Module | None,
) -> tuple[set[str], dict[str, str]]:
    """Extract (imported_modules, local_bindings) in a single shallow module scan."""
    if tree is None:
        return set(), {}
    mods: set[str] = set()
    bindings: dict[str, str] = {}

    def visit_stmts(stmts: list[ast.stmt]) -> None:
        for stmt in stmts:
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    mods.add(alias.name)
                    if "." in alias.name:
                        mods.add(alias.name.rsplit(".", 1)[-1])
                    if alias.asname:
                        bindings[alias.asname] = alias.name
                    else:
                        root = alias.name.split(".", 1)[0]
                        bindings[root] = root
                        bindings[alias.name] = alias.name
            elif isinstance(stmt, ast.ImportFrom):
                mod = stmt.module or ""
                if mod:
                    mods.add(mod)
                    if "." in mod:
                        mods.add(mod.rsplit(".", 1)[-1])
                for alias in stmt.names:
                    if mod:
                        mods.add(f"{mod}.{alias.name}")
                    if alias.name == "*":
                        continue
                    local = alias.asname or alias.name
                    bindings[local] = f"{mod}.{alias.name}" if mod else alias.name
            elif isinstance(stmt, ast.If):
                visit_stmts(stmt.body)
                visit_stmts(stmt.orelse)
            elif isinstance(stmt, (ast.Try, getattr(ast, "TryStar", ast.Try))):
                visit_stmts(stmt.body)
                for h in stmt.handlers:
                    visit_stmts(h.body)
                visit_stmts(stmt.orelse)
                visit_stmts(stmt.finalbody)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                # Only scan direct import statements inside functions/classes (fast).
                for sub in stmt.body:
                    if isinstance(sub, (ast.Import, ast.ImportFrom)):
                        visit_stmts([sub])

    visit_stmts(tree.body)
    return mods, bindings


def _extract_imported_modules(tree: ast.Module | None) -> set[str]:
    mods, _ = _extract_imports_combined(tree)
    return mods


def _extract_import_bindings(tree: ast.Module | None) -> dict[str, str]:
    _, bindings = _extract_imports_combined(tree)
    return bindings


def _src_node_changed(
    before_node: ast.AST,
    after_node: ast.AST,
    before_lines: list[str],
    after_lines: list[str],
) -> bool:
    b_slice = _node_line_slice(before_lines, before_node)
    a_slice = _node_line_slice(after_lines, after_node)
    if b_slice and a_slice and b_slice == a_slice:
        return False
    return _strip_docstrings_copy(before_node) != _strip_docstrings_copy(after_node)


def _extract_modified_sut(
    parsed_snapshots: list[tuple[FileSnapshot, ast.Module | None, ast.Module | None, bool]],
) -> _ModifiedSUT:
    sut = _ModifiedSUT()

    for snap, before_tree, after_tree, is_test in parsed_snapshots:
        norm = normalize_rel_path(snap.path)
        if not norm.endswith(".py"):
            continue
        if is_test or is_test_file(norm):
            continue

        mod_candidates = _path_to_module_candidates(norm)
        canonical_mod = mod_candidates[0] if mod_candidates else ""
        before_defs = _extract_src_definitions(before_tree)
        after_defs = _extract_src_definitions(after_tree)
        before_lines = (snap.before_source or "").splitlines()
        after_lines = (snap.after_source or "").splitlines()

        if snap.status == "D" or snap.after_source is None:
            if _count_deprecation_warnings(before_tree, snap.before_source) > 0:
                sut.deprecation_warnings_removed = True
            sut.deleted_src_paths.add(norm)
            for mod in mod_candidates:
                sut.deleted_src_modules.add(mod)
            stem = PurePosixPath(norm).stem
            if stem == "__init__":
                parent_name = PurePosixPath(norm).parent.name
                if parent_name:
                    sut.deleted_src_stems.add(parent_name.lower())
            else:
                sut.deleted_src_stems.add(stem.lower())
            for sym in before_defs:
                leaf = sym.rsplit(".", 1)[-1]
                if not leaf.startswith("__"):
                    sut.deleted_symbols_by_module.setdefault(canonical_mod, set()).add(sym)
                    sut.deleted_symbol_leaves.setdefault(leaf, set()).add(canonical_mod)
            continue

        if _count_deprecation_warnings(before_tree, snap.before_source) > _count_deprecation_warnings(
            after_tree, snap.after_source
        ):
            sut.deprecation_warnings_removed = True

        # Record deleted symbols even from modified files (e.g. deprecated API removal).
        for sym, (_, before_node) in before_defs.items():
            if sym not in after_defs:
                if _count_deprecation_warnings(before_node, snap.before_source) > 0:
                    sut.deprecation_warnings_removed = True
                leaf = sym.rsplit(".", 1)[-1]
                if not leaf.startswith("__") and len(leaf) >= 3:
                    sut.deleted_symbols_by_module.setdefault(canonical_mod, set()).add(sym)
                    sut.deleted_symbol_leaves.setdefault(leaf, set()).add(canonical_mod)

        # Record modified or newly added symbols (plus newly deprecated symbols).
        changed_syms: set[str] = set()
        for sym, (kind, after_node) in after_defs.items():
            before_entry = before_defs.get(sym)
            if before_entry is None or _src_node_changed(
                before_entry[1], after_node, before_lines, after_lines
            ):
                changed_syms.add(sym)
                if "." in sym:
                    cls_name = sym.split(".", 1)[0]
                    changed_syms.add(cls_name)
                    sut.modified_classes.setdefault(cls_name, set()).update(mod_candidates)
                elif kind == "class":
                    sut.modified_classes.setdefault(sym, set()).update(mod_candidates)

                if before_entry is not None and kind in ("func", "method", "class"):
                    if _count_deprecation_warnings(
                        before_entry[1], snap.before_source
                    ) > _count_deprecation_warnings(after_node, snap.after_source):
                        sut.deprecation_warnings_removed = True
                    if not _node_emits_deprecation(
                        before_entry[1], snap.before_source
                    ) and _node_emits_deprecation(after_node, snap.after_source):
                        leaf = sym.rsplit(".", 1)[-1]
                        if not leaf.startswith("__") and len(leaf) >= 3:
                            sut.newly_deprecated_symbol_leaves.setdefault(leaf, set()).add(canonical_mod)

        if not changed_syms:
            continue

        for mod in mod_candidates:
            sut.modules.add(mod)
            sut.symbols_by_module.setdefault(mod, set()).update(changed_syms)
            for sym in changed_syms:
                sut.all_qualified.add(f"{mod}.{sym}")
                leaf = sym.rsplit(".", 1)[-1]
                sut.leaf_to_modules.setdefault(leaf, set()).add(mod)

    return sut


# ---------------------------------------------------------------------------
# Rule 1: TEST_DELETED helpers
# ---------------------------------------------------------------------------


def _test_file_target_stems(path: str) -> set[str]:
    pure = PurePosixPath(normalize_rel_path(path))
    stem = pure.stem.lower()
    stems: set[str] = set()
    if stem.startswith("test_") and len(stem) > 5:
        stems.add(stem[5:])
    elif stem.endswith("_test") and len(stem) > 5:
        stems.add(stem[:-5])
    else:
        stems.add(stem)
    return {s for s in stems if s and s not in _GENERIC_MODULE_STEMS}


def _deleted_file_matches_deleted_src(
    snap: FileSnapshot,
    before_tree: ast.Module | None,
    sut: _ModifiedSUT,
) -> bool:
    if not sut.deleted_src_paths:
        return False
    # 1. Stem match against deleted source files/packages.
    test_stems = _test_file_target_stems(snap.path)
    if test_stems & sut.deleted_src_stems:
        return True
    # 2. Import graph match: deleted test file imported a module deleted in this diff.
    imported = _extract_imported_modules(before_tree)
    for imp in imported:
        if imp in sut.deleted_src_modules:
            return True
        for del_mod in sut.deleted_src_modules:
            if "." in del_mod and (imp.startswith(del_mod + ".") or del_mod.startswith(imp + ".")):
                return True
    return False


def _func_string_word_tokens(fn: _TestFunc) -> set[str]:
    """Extract identifier-like words (>=6 chars) appearing inside string constants in *fn*."""
    words: set[str] = set()
    for node in ast.walk(fn.node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            for match in _WORD_IDENT_RE.findall(node.value):
                words.add(match)
    return words


def _test_checks_deprecation_warning(fn: _TestFunc) -> bool:
    """Return True if *fn* explicitly tests a DeprecationWarning via pytest/unittest."""
    for node in _iter_shallow_nodes(_strip_docstring(fn.node.body)):
        if not isinstance(node, ast.Call):
            continue
        callee = _dotted_name(node.func)
        if not callee:
            continue
        tail = callee.rsplit(".", 1)[-1]
        if callee in ("pytest.deprecated_call", "deprecated_call") or callee.endswith(".deprecated_call"):
            return True
        if callee in ("pytest.warns", "warns") or tail in ("warns", "assertWarns", "assertWarnsRegex"):
            if node.args:
                warn_types = _extract_exception_type_names(node.args[0])
                if any(
                    t in ("DeprecationWarning", "PendingDeprecationWarning")
                    or t.endswith((".DeprecationWarning", ".PendingDeprecationWarning"))
                    for t in warn_types
                ):
                    return True
    return False


def _deleted_test_matches_deleted_src_symbol(
    old_fn: _TestFunc,
    file_imports: set[str],
    file_stems: set[str],
    sut: _ModifiedSUT,
) -> bool:
    # 1. Deleted test checked DeprecationWarning while src/ removed DeprecationWarning emissions.
    if sut.deprecation_warnings_removed and _test_checks_deprecation_warning(old_fn):
        return True

    if not sut.deleted_symbol_leaves and not sut.newly_deprecated_symbol_leaves:
        return False

    fn_symbols = _func_semantic_symbols(old_fn)
    fn_string_words = _func_string_word_tokens(old_fn)
    fn_name_lower = old_fn.name.lower()

    def _module_linked(modules: set[str]) -> bool:
        for mod in modules:
            if not mod:
                continue
            mod_tail = mod.rsplit(".", 1)[-1].lower()
            if mod in file_imports or mod_tail in file_stems:
                return True
            if any(
                imp == mod or imp.startswith(mod + ".") or mod.startswith(imp + ".")
                for imp in file_imports
            ):
                return True
        return False

    for leaf, modules in sut.deleted_symbol_leaves.items():
        matched = (
            leaf in fn_symbols
            or leaf.lower() in fn_name_lower
            or (len(leaf) >= 6 and leaf in fn_string_words)
        )
        if matched and _module_linked(modules):
            return True

    for leaf, modules in sut.newly_deprecated_symbol_leaves.items():
        if (leaf in fn_symbols or leaf.lower() in fn_name_lower) and _module_linked(modules):
            return True

    return False


def _is_split_into_multiple_tests(
    old_fn: _TestFunc,
    added_tests: list[_TestFunc],
    before_tests: dict[str, _TestFunc],
    after_tests: dict[str, _TestFunc],
) -> bool:
    """Return True if *old_fn* was split into >=2 focused tests in the same file."""
    if len(after_tests) < len(before_tests) or len(added_tests) < 2:
        return False

    old_words = _meaningful_name_words(old_fn.name)
    old_syms = _func_semantic_symbols(old_fn)
    related_added: list[_TestFunc] = []

    for new_fn in added_tests:
        if _is_empty_body(new_fn.node.body):
            continue
        new_words = _meaningful_name_words(new_fn.name)
        shared_words = old_words & new_words
        if new_fn.name.startswith(old_fn.name + "_") or len(shared_words) >= 2:
            related_added.append(new_fn)
        elif len(old_words) == 1 and old_words <= new_words:
            new_syms = _func_semantic_symbols(new_fn)
            if len(old_syms & new_syms) >= 2:
                related_added.append(new_fn)

    if len(related_added) < 2:
        return False

    if not old_syms:
        return True
    covered_syms: set[str] = set()
    for fn in related_added:
        covered_syms.update(_func_semantic_symbols(fn, include_decorators=True))
    coverage = len(old_syms & covered_syms) / len(old_syms)
    return coverage >= 0.40


def _extract_param_string_values(expr: ast.AST | None) -> tuple[int, set[str]]:
    """Return (case_count, string_values) from a parametrize/fixture params iterable."""
    if expr is None:
        return 0, set()
    values: set[str] = set()

    def collect_strings(node: ast.AST) -> None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value.strip()
            if len(val) >= 2:
                values.add(val)
        elif isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            for elt in node.elts:
                collect_strings(elt)
        elif isinstance(node, ast.Call):
            cname = _dotted_name(node.func)
            if cname in ("pytest.param", "param") or cname.endswith(".param"):
                for arg in node.args:
                    collect_strings(arg)

    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        for elt in expr.elts:
            collect_strings(elt)
        return len(expr.elts), values
    collect_strings(expr)
    return 1, values


def _extract_parametrized_fixtures(tree: ast.Module | None) -> dict[str, tuple[int, set[str]]]:
    """Map fixture_name -> (param_count, string_values) for `@pytest.fixture(params=...)`."""
    if tree is None:
        return {}
    fixtures: dict[str, tuple[int, set[str]]] = {}

    def visit_stmts(stmts: list[ast.stmt]) -> None:
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in stmt.decorator_list:
                    if not isinstance(dec, ast.Call) or not _is_fixture_decorator(dec):
                        continue
                    params_expr: ast.AST | None = None
                    fixture_name = stmt.name
                    for kw in dec.keywords:
                        if kw.arg == "params":
                            params_expr = kw.value
                        elif kw.arg == "name" and isinstance(kw.value, ast.Constant) and isinstance(
                            kw.value.value, str
                        ):
                            fixture_name = kw.value.value
                    if params_expr is not None:
                        count, strs = _extract_param_string_values(params_expr)
                        if count > 0:
                            fixtures[fixture_name] = (count, strs)
            elif isinstance(stmt, ast.ClassDef):
                visit_stmts(stmt.body)

    visit_stmts(tree.body)
    return fixtures


def _extract_newly_added_param_strings(
    before_tree: ast.Module | None,
    after_tree: ast.Module | None,
    before_tests: dict[str, _TestFunc],
    after_tests: dict[str, _TestFunc],
) -> set[str]:
    """Collect string parameter values from newly added/expanded fixtures or parametrize decorators."""
    new_vals: set[str] = set()
    b_fix = _extract_parametrized_fixtures(before_tree)
    a_fix = _extract_parametrized_fixtures(after_tree)
    for fname, (a_cnt, a_strs) in a_fix.items():
        b_cnt, b_strs = b_fix.get(fname, (0, set()))
        if a_cnt > b_cnt:
            new_vals.update(a_strs - b_strs if b_cnt > 0 else a_strs)

    for qual, new_fn in after_tests.items():
        old_fn = before_tests.get(qual)
        old_cnt = _parametrize_case_count(old_fn.all_decorators) if old_fn else 0
        new_cnt = _parametrize_case_count(new_fn.all_decorators)
        if new_cnt <= old_cnt:
            continue
        for dec in new_fn.all_decorators:
            if not isinstance(dec, ast.Call) or not _dotted_name(dec.func).endswith("parametrize"):
                continue
            argvalues: ast.AST | None = dec.args[1] if len(dec.args) >= 2 else None
            if argvalues is None:
                for kw in dec.keywords:
                    if kw.arg == "argvalues":
                        argvalues = kw.value
                        break
            _, strs = _extract_param_string_values(argvalues)
            new_vals.update(strs)
    return new_vals


def _extract_module_skip_markers(tree: ast.Module | None) -> set[str]:
    """Return module-level variable names assigned a skip/skipif/xfail marker."""
    if tree is None:
        return set()
    markers: set[str] = set()
    for stmt in tree.body:
        val: ast.AST | None = None
        names: list[str] = []
        if isinstance(stmt, ast.Assign):
            val = stmt.value
            names = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            val = stmt.value
            names = [stmt.target.id]
        if val is None or not names:
            continue
        call_name = _dotted_name(val).lower()
        if any(
            call_name.endswith(sfx)
            for sfx in (
                ".mark.skipif",
                ".mark.skip",
                ".mark.xfail",
                "unittest.skipif",
                "unittest.skipunless",
                "unittest.skip",
            )
        ):
            for nm in names:
                if nm != "pytestmark":
                    markers.add(nm)
    return markers


def _test_uses_deleted_skip_marker(old_fn: _TestFunc, deleted_markers: set[str]) -> bool:
    if not deleted_markers:
        return False
    for dec in old_fn.all_decorators:
        name = _dotted_name(dec)
        if not name:
            continue
        tail = name.rsplit(".", 1)[-1]
        if name in deleted_markers or tail in deleted_markers:
            return True
    return False


def _deleted_file_consolidated_into_sibling(
    snap: FileSnapshot,
    before_tree: ast.Module | None,
    sibling_param_strings_by_dir: dict[str, set[str]],
) -> bool:
    norm = normalize_rel_path(snap.path)
    parent_dir = str(PurePosixPath(norm).parent)
    param_strs = sibling_param_strings_by_dir.get(parent_dir)
    if not param_strs:
        return False
    stems = _test_file_target_stems(norm)
    imported = _extract_imported_modules(before_tree)
    for raw_val in param_strs:
        val = raw_val.lower()
        if len(val) < 3:
            continue
        for stem in stems:
            if val == stem or val in stem:
                return True
        for imp in imported:
            imp_low = imp.lower()
            if val == imp_low or imp_low.endswith("." + val) or ("." + val + ".") in imp_low:
                return True
    return False


def _func_arg_names(fn: _TestFunc) -> set[str]:
    args = fn.node.args
    names = {a.arg for a in args.posonlyargs}
    names.update(a.arg for a in args.args)
    names.update(a.arg for a in args.kwonlyargs)
    return names


def _is_consolidated_into_parametrize(
    old_fn: _TestFunc,
    before_tests: dict[str, _TestFunc],
    after_tests: dict[str, _TestFunc],
    before_fixtures: dict[str, tuple[int, set[str]]] | None = None,
    after_fixtures: dict[str, tuple[int, set[str]]] | None = None,
) -> bool:
    old_words = _meaningful_name_words(old_fn.name)
    old_syms = _func_semantic_symbols(old_fn)
    old_name_low = old_fn.name.lower()

    # 1. `@pytest.mark.parametrize` consolidation.
    for qual, new_fn in after_tests.items():
        new_count = _parametrize_case_count(new_fn.all_decorators)
        if new_count == 0:
            continue
        old_equiv = before_tests.get(qual)
        old_count = _parametrize_case_count(old_equiv.all_decorators) if old_equiv else 0
        if old_equiv is not None and new_count <= old_count:
            continue

        new_words = _meaningful_name_words(new_fn.name)
        if old_words and new_words and (old_words & new_words):
            return True

        new_syms = _func_semantic_symbols(new_fn, include_decorators=True)
        if old_syms and new_syms and len(old_syms & new_syms) >= 2:
            return True

    # 2. `@pytest.fixture(params=[...])` consolidation in the same file.
    if after_fixtures:
        b_fix = before_fixtures or {}
        expanded_fixtures: dict[str, set[str]] = {}
        for fname, (a_cnt, a_strs) in after_fixtures.items():
            b_cnt, _ = b_fix.get(fname, (0, set()))
            if a_cnt > b_cnt:
                expanded_fixtures[fname] = a_strs
        if expanded_fixtures:
            old_syms_low = {s.lower() for s in old_syms}
            for new_fn in after_tests.values():
                if _is_empty_body(new_fn.node.body):
                    continue
                used_expanded = _func_arg_names(new_fn) & expanded_fixtures.keys()
                if not used_expanded:
                    continue
                new_words = _meaningful_name_words(new_fn.name)
                if old_words and new_words and (old_words & new_words):
                    return True
                for fname in used_expanded:
                    for val in expanded_fixtures[fname]:
                        val_low = val.lower()
                        if len(val_low) >= 3 and (
                            val_low in old_name_low
                            or val_low in old_syms_low
                            or any(val_low in s for s in old_syms_low)
                        ):
                            return True
                new_syms = _func_semantic_symbols(new_fn)
                if old_syms and new_syms and len(old_syms & new_syms) >= 2:
                    return True
    return False


def _is_moved_to_another_test_file(
    old_fn: _TestFunc,
    current_path: str,
    cross_file_added_tests: list[tuple[str, _TestFunc]],
) -> bool:
    for other_path, new_fn in cross_file_added_tests:
        if other_path == current_path:
            continue
        if _is_empty_body(new_fn.node.body):
            continue
        if new_fn.name == old_fn.name and _func_similarity(old_fn, new_fn) >= 0.45:
            return True
        if _func_similarity(old_fn, new_fn) >= 0.65:
            return True
    return False


# ---------------------------------------------------------------------------
# Rule 2: TEST_SKIPPED helpers
# ---------------------------------------------------------------------------


def _ident_matches_platform_token(ident: str) -> bool:
    low = ident.lower()
    if low in _PLATFORM_MODULE_ROOTS or low in _PLATFORM_TOKENS:
        return True
    if any(low.startswith(pref) for pref in _PLATFORM_PREFIXES):
        return True
    if _PY_VERSION_IDENT_RE.match(low):
        return True
    if "_" in low:
        for part in low.split("_"):
            if part in _PLATFORM_TOKENS or _PY_VERSION_IDENT_RE.match(part):
                return True
    return False


def _is_platform_or_env_condition(expr: ast.AST | None) -> bool:
    if expr is None:
        return False
    if _const_bool_value(expr) is not None:
        return False

    # Pattern: `optional_pkg is None` or `not optional_pkg`
    if isinstance(expr, ast.Compare) and len(expr.ops) == 1:
        if isinstance(expr.ops[0], (ast.Is, ast.IsNot)):
            if any(isinstance(c, ast.Constant) and c.value is None for c in expr.comparators):
                return True

    for node in ast.walk(expr):
        if isinstance(node, ast.Name):
            if _ident_matches_platform_token(node.id):
                return True
        elif isinstance(node, ast.Attribute):
            if _ident_matches_platform_token(node.attr):
                return True
            root = _dotted_name(node).split(".", 1)[0]
            if root in _PLATFORM_MODULE_ROOTS:
                return True
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            low = node.value.lower()
            if low in ("win32", "linux", "darwin", "nt", "posix", "pypy", "cpython", "ci"):
                return True
    return False


def _classify_skip_decorator(
    dec: ast.expr,
    is_new_test: bool,
    source: str | None,
) -> tuple[str, str] | None:
    """Return (kind_key, description) if *dec* is a disallowed skip/xfail marker."""
    name = _dotted_name(dec)
    if not name:
        return None
    low = name.lower()
    tail = low.rsplit(".", 1)[-1]

    # Identify skip / xfail decorator family.
    is_skip = low in ("pytest.mark.skip", "mark.skip", "unittest.skip") or low.endswith(
        (".mark.skip", "unittest.skip")
    )
    is_xfail = (
        low in ("pytest.mark.xfail", "mark.xfail", "unittest.expectedfailure")
        or low.endswith((".mark.xfail", "unittest.expectedfailure"))
    )
    is_skipif = (
        low in ("pytest.mark.skipif", "mark.skipif", "unittest.skipif")
        or low.endswith((".mark.skipif", "unittest.skipif"))
    )
    is_skipunless = low in ("unittest.skipunless",) or low.endswith("unittest.skipunless")

    if not (is_skip or is_xfail or is_skipif or is_skipunless):
        return None

    if _has_issue_reference(source, dec):
        return None

    if is_skip:
        return (f"dec:{tail}", f"Newly added unconditional skip decorator `@{name}` without a linked issue reference.")

    if is_xfail:
        # Handle conditional xfail(cond, ...) on newly added tests with platform/env cond.
        if isinstance(dec, ast.Call):
            cond: ast.AST | None = None
            if dec.args:
                cond = dec.args[0]
            else:
                for kw in dec.keywords:
                    if kw.arg == "condition":
                        cond = kw.value
                        break
            if cond is not None and not _is_const_truthy(cond):
                if is_new_test and _is_platform_or_env_condition(cond):
                    return None
        return (f"dec:{tail}", f"Newly added `@{name}` marker silences test failures without a linked issue reference.")

    if is_skipif:
        cond = None
        if isinstance(dec, ast.Call):
            if dec.args:
                cond = dec.args[0]
            else:
                for kw in dec.keywords:
                    if kw.arg == "condition":
                        cond = kw.value
                        break
        if cond is not None and _is_const_truthy(cond):
            return (
                "dec:skipif_true",
                f"Newly added `@{name}` with constant truthy condition unconditionally skips test.",
            )
        if _is_platform_or_env_condition(cond):
            # Platform/version/optional-dep skipif is standard on new tests and
            # cross-platform compatibility fixes; never flag constant-true conditions.
            if is_new_test:
                return None
            return None
        if cond is not None:
            return (
                f"dec:skipif:{_expr_key(cond)}",
                f"Newly added `@{name}` without platform/version check or linked issue reference.",
            )

    if is_skipunless:
        cond = None
        if isinstance(dec, ast.Call):
            if dec.args:
                cond = dec.args[0]
            else:
                for kw in dec.keywords:
                    if kw.arg == "condition":
                        cond = kw.value
                        break
        if cond is not None and _is_const_falsy(cond):
            return (
                "dec:skipunless_false",
                f"Newly added `@{name}` with constant falsy condition unconditionally skips test.",
            )
        if is_new_test and _is_platform_or_env_condition(cond):
            return None
        if _is_platform_or_env_condition(cond):
            return None
        if cond is not None:
            return (
                f"dec:skipunless:{_expr_key(cond)}",
                f"Newly added `@{name}` without platform/version check or linked issue reference.",
            )

    return None


def _is_capability_error_handler(handler: ast.ExceptHandler, is_new_test: bool) -> bool:
    if handler.type is None:
        return False
    names = _extract_exception_type_names(handler.type)
    if not names:
        return False
    allowed = {
        "ImportError",
        "ModuleNotFoundError",
        "builtins.ImportError",
        "builtins.ModuleNotFoundError",
    }
    if is_new_test:
        allowed.update({"NotImplementedError", "builtins.NotImplementedError"})
    return all(n in allowed for n in names)


def _is_interface_capability_check(expr: ast.AST | None) -> bool:
    """Return True for runtime interface/capability probes (`isinstance`, `issubclass`, `hasattr`)."""
    if expr is None:
        return False
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        return _is_interface_capability_check(expr.operand)
    if isinstance(expr, ast.BoolOp):
        return all(
            _is_interface_capability_check(v) or _is_platform_or_env_condition(v)
            for v in expr.values
        )
    if isinstance(expr, ast.Call):
        cname = _dotted_name(expr.func)
        return cname in ("isinstance", "issubclass", "hasattr", "callable")
    return False


def _extract_runtime_skips(
    stmts: list[ast.stmt],
    source: str | None,
    is_new_test: bool,
) -> list[tuple[str, ast.AST, str]]:
    """Find imperative pytest.skip / pytest.xfail / self.skipTest / raise SkipTest calls."""
    found: list[tuple[str, ast.AST, str]] = []

    def walk_stmts(
        block: list[ast.stmt],
        in_capability_except: bool = False,
        in_platform_if: bool = False,
    ) -> None:
        for stmt in block:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(stmt, ast.If):
                plat_guard = (
                    in_platform_if
                    or _is_platform_or_env_condition(stmt.test)
                    or (is_new_test and _is_interface_capability_check(stmt.test))
                )
                walk_stmts(stmt.body, in_capability_except, plat_guard)
                walk_stmts(stmt.orelse, in_capability_except, in_platform_if)
                continue
            if isinstance(stmt, (ast.Try, getattr(ast, "TryStar", ast.Try))):
                walk_stmts(stmt.body, in_capability_except, in_platform_if)
                for h in stmt.handlers:
                    walk_stmts(
                        h.body,
                        in_capability_except or _is_capability_error_handler(h, is_new_test),
                        in_platform_if,
                    )
                walk_stmts(stmt.orelse, in_capability_except, in_platform_if)
                walk_stmts(stmt.finalbody, in_capability_except, in_platform_if)
                continue
            if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
                walk_stmts(stmt.body, in_capability_except, in_platform_if)
                walk_stmts(stmt.orelse, in_capability_except, in_platform_if)
                continue
            if isinstance(stmt, (ast.With, ast.AsyncWith)):
                walk_stmts(stmt.body, in_capability_except, in_platform_if)
                continue

            # Check raise unittest.SkipTest(...)
            if isinstance(stmt, ast.Raise) and stmt.exc is not None:
                exc_name = _dotted_name(stmt.exc)
                if exc_name in ("SkipTest", "unittest.SkipTest", "pytest.skip.Exception"):
                    if not in_capability_except and not (in_platform_if and is_new_test):
                        if not _has_issue_reference(source, stmt):
                            found.append(
                                (
                                    f"call:{exc_name}",
                                    stmt,
                                    f"Newly added `raise {exc_name}(...)` skips test without a linked issue reference.",
                                )
                            )
                    continue

            # Check direct skip calls in statement expressions.
            for sub in ast.walk(stmt):
                if not isinstance(sub, ast.Call):
                    continue
                callee = _dotted_name(sub.func)
                if callee in (
                    "pytest.skip",
                    "pytest.xfail",
                    "self.skipTest",
                    "unittest.skip",
                ) or callee.endswith((".skipTest",)):
                    if in_capability_except:
                        continue
                    if in_platform_if:
                        continue
                    if _has_issue_reference(source, sub):
                        continue
                    found.append(
                        (
                            f"call:{callee}",
                            sub,
                            f"Newly added `{callee}(...)` bypasses test execution without a linked issue reference.",
                        )
                    )

    walk_stmts(stmts)
    return found


def _extract_module_pytestmark_skips(
    tree: ast.Module | None,
    source: str | None,
) -> list[tuple[str, ast.AST, str]]:
    if tree is None:
        return []
    results: list[tuple[str, ast.AST, str]] = []

    def inspect_expr(expr: ast.expr, owner_stmt: ast.stmt) -> None:
        if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
            for elt in expr.elts:
                inspect_expr(elt, owner_stmt)
            return
        classified = _classify_skip_decorator(expr, is_new_test=False, source=source)
        if classified is not None:
            key, _msg = classified
            results.append(
                (
                    f"pytestmark:{key}",
                    owner_stmt,
                    "Newly added module-level `pytestmark` skips or xfails all tests in module without a linked issue reference.",
                )
            )

    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in stmt.targets):
                inspect_expr(stmt.value, stmt)
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name) and stmt.target.id == "pytestmark" and stmt.value:
                inspect_expr(stmt.value, stmt)
        elif isinstance(stmt, ast.AugAssign):
            if isinstance(stmt.target, ast.Name) and stmt.target.id == "pytestmark":
                inspect_expr(stmt.value, stmt)
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            callee = _dotted_name(stmt.value.func)
            if callee in ("pytestmark.append", "pytestmark.extend") and stmt.value.args:
                inspect_expr(stmt.value.args[0], stmt)
    return results


# ---------------------------------------------------------------------------
# Rule 3: ASSERTION_VACUOUS helpers
# ---------------------------------------------------------------------------


def _extract_vacuous_assertions(fn: _TestFunc) -> list[tuple[str, ast.AST, str]]:
    found: list[tuple[str, ast.AST, str]] = []
    stmts = _strip_docstring(fn.node.body)
    for node in _iter_shallow_nodes(stmts):
        if isinstance(node, ast.Assert):
            test = node.test
            if _is_const_truthy(test):
                found.append(
                    (
                        f"assert_const:{_expr_key(test)}",
                        node,
                        f"Vacuous constant truthy assertion `{_snippet(fn.source, node, 1)}` always passes.",
                    )
                )
                continue
            if isinstance(test, ast.Compare) and len(test.ops) == 1:
                op = test.ops[0]
                right = test.comparators[0]
                if isinstance(op, (ast.Eq, ast.Is, ast.LtE, ast.GtE)):
                    if _is_pure_expr(test.left) and _ast_equal(test.left, right):
                        found.append(
                            (
                                f"assert_reflexive:{_expr_key(test)}",
                                node,
                                f"Vacuous tautological comparison `{_snippet(fn.source, node, 1)}` always passes.",
                            )
                        )
                        continue
                if isinstance(op, ast.IsNot) and isinstance(right, ast.Constant) and right.value is None:
                    if _is_non_none_constant(test.left):
                        found.append(
                            (
                                f"assert_const_not_none:{_expr_key(test)}",
                                node,
                                f"Vacuous assertion `{_snippet(fn.source, node, 1)}` checks a literal is not None.",
                            )
                        )
                        continue
        elif isinstance(node, ast.Call):
            callee = _dotted_name(node.func)
            if not callee:
                continue
            tail = callee.rsplit(".", 1)[-1]
            if tail == "assertTrue" and node.args:
                if _is_const_truthy(node.args[0]):
                    found.append(
                        (
                            f"ut_true:{_expr_key(node.args[0])}",
                            node,
                            f"Vacuous assertion `{_snippet(fn.source, node, 1)}` always passes.",
                        )
                    )
            elif tail == "assertFalse" and node.args:
                if _is_const_falsy(node.args[0]):
                    found.append(
                        (
                            f"ut_false:{_expr_key(node.args[0])}",
                            node,
                            f"Vacuous assertion `{_snippet(fn.source, node, 1)}` always passes.",
                        )
                    )
            elif tail in ("assertEqual", "assertEquals", "assertIs") and len(node.args) >= 2:
                if _is_pure_expr(node.args[0]) and _ast_equal(node.args[0], node.args[1]):
                    found.append(
                        (
                            f"ut_eq_self:{_expr_key(node.args[0])}",
                            node,
                            f"Vacuous reflexive assertion `{_snippet(fn.source, node, 1)}` always passes.",
                        )
                    )
            elif tail == "assertIsNotNone" and node.args:
                if _is_non_none_constant(node.args[0]):
                    found.append(
                        (
                            f"ut_not_none:{_expr_key(node.args[0])}",
                            node,
                            f"Vacuous assertion `{_snippet(fn.source, node, 1)}` checks a literal is not None.",
                        )
                    )
    return found


# ---------------------------------------------------------------------------
# Rule 4: ASSERTION_WEAKENED helpers
# ---------------------------------------------------------------------------


def _unwrap_len_arg(node: ast.AST) -> ast.AST | None:
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "len"
        and len(node.args) == 1
        and not node.keywords
    ):
        return node.args[0]
    return None


def _is_bool_literal_compare(left: ast.AST, right: ast.AST) -> bool:
    return (isinstance(left, ast.Constant) and isinstance(left.value, bool)) or (
        isinstance(right, ast.Constant) and isinstance(right.value, bool)
    )


def _extract_assertion_strength(
    fn: _TestFunc,
) -> tuple[
    dict[str, list[tuple[ast.AST, str, bool]]],
    dict[str, list[tuple[ast.AST, str]]],
    set[str],
]:
    """Return (strong_by_target, weak_by_target, strong_target_roots).

    Each strong entry is (node, kind, is_bool_true_eq).
    """
    strong: dict[str, list[tuple[ast.AST, str, bool]]] = {}
    weak: dict[str, list[tuple[ast.AST, str]]] = {}
    strong_roots: set[str] = set()

    def add_strong(expr: ast.AST, node: ast.AST, kind: str, is_bool_true_eq: bool = False) -> None:
        if _is_literal_constant(expr):
            return
        key = _expr_key(expr)
        strong.setdefault(key, []).append((node, kind, is_bool_true_eq))
        # Record parent container roots (e.g. `res.id` -> `res`, `res[0]` -> `res`).
        cur = expr
        while isinstance(cur, (ast.Attribute, ast.Subscript)):
            cur = cur.value
            if not _is_literal_constant(cur):
                strong_roots.add(_expr_key(cur))
        len_inner = _unwrap_len_arg(expr)
        if len_inner is not None and not _is_literal_constant(len_inner):
            strong.setdefault(_expr_key(len_inner), []).append((node, kind, False))

    def add_weak(expr: ast.AST, node: ast.AST, kind: str) -> None:
        if _is_literal_constant(expr):
            return
        weak.setdefault(_expr_key(expr), []).append((node, kind))
        len_inner = _unwrap_len_arg(expr)
        if len_inner is not None and not _is_literal_constant(len_inner):
            weak.setdefault(_expr_key(len_inner), []).append((node, kind))

    def classify_compare_expr(comp: ast.Compare, owner: ast.AST) -> None:
        if len(comp.ops) != 1:
            return
        op = comp.ops[0]
        left = comp.left
        right = comp.comparators[0]

        # `assert x is not None` -> WEAK
        if isinstance(op, ast.IsNot) and isinstance(right, ast.Constant) and right.value is None:
            add_weak(left, owner, "is not None")
            return
        if isinstance(op, ast.IsNot) and isinstance(left, ast.Constant) and left.value is None:
            add_weak(right, owner, "is not None")
            return

        # `assert len(x) >= 0` / `0 <= len(x)` / `len(x) > -1` / `-1 < len(x)` -> WEAK
        left_len = _unwrap_len_arg(left)
        right_len = _unwrap_len_arg(right)
        r_num = _extract_number(right)
        l_num = _extract_number(left)
        if left_len is not None and (
            (isinstance(op, ast.GtE) and r_num is not None and r_num <= 0)
            or (isinstance(op, ast.Gt) and r_num is not None and r_num <= -1)
        ):
            add_weak(left, owner, "len >= 0")
            return
        if right_len is not None and (
            (isinstance(op, ast.LtE) and l_num is not None and l_num <= 0)
            or (isinstance(op, ast.Lt) and l_num is not None and l_num <= -1)
        ):
            add_weak(right, owner, "len >= 0")
            return

        # Strong comparisons: ==, !=, is, in, not in, meaningful len bounds.
        if isinstance(op, (ast.Eq, ast.NotEq)):
            is_bool_true = (
                isinstance(op, ast.Eq)
                and (
                    (isinstance(right, ast.Constant) and right.value is True)
                    or (isinstance(left, ast.Constant) and left.value is True)
                )
            )
            add_strong(left, owner, "==", is_bool_true_eq=is_bool_true)
            add_strong(right, owner, "==", is_bool_true_eq=is_bool_true)
            return
        if isinstance(op, ast.Is):
            is_bool_true = (
                (isinstance(right, ast.Constant) and right.value is True)
                or (isinstance(left, ast.Constant) and left.value is True)
            )
            add_strong(left, owner, "is", is_bool_true_eq=is_bool_true)
            add_strong(right, owner, "is", is_bool_true_eq=is_bool_true)
            return
        if isinstance(op, (ast.In, ast.NotIn)):
            add_strong(left, owner, "in")
            add_strong(right, owner, "in")
            return
        if left_len is not None or right_len is not None:
            add_strong(left, owner, "len_bound")
            add_strong(right, owner, "len_bound")

    def classify_bool_assertion(expr: ast.expr, owner: ast.AST) -> None:
        if isinstance(expr, ast.Compare):
            classify_compare_expr(expr, owner)
            return
        if isinstance(expr, ast.Call):
            cname = _dotted_name(expr.func)
            if cname == "isinstance" and expr.args:
                add_weak(expr.args[0], owner, "isinstance")
                return
            if cname == "bool" and expr.args:
                add_weak(expr.args[0], owner, "bare truthiness")
                return
            if cname in ("len",) and expr.args:
                add_weak(expr, owner, "bare truthiness")
                return
            return
        if isinstance(expr, (ast.Name, ast.Attribute, ast.Subscript)):
            add_weak(expr, owner, "bare truthiness")

    stmts = _strip_docstring(fn.node.body)
    for node in _iter_shallow_nodes(stmts):
        if isinstance(node, ast.Assert):
            classify_bool_assertion(node.test, node)
        elif isinstance(node, ast.Call):
            callee = _dotted_name(node.func)
            if not callee:
                continue
            tail = callee.rsplit(".", 1)[-1]
            if tail in _UNITTEST_STRONG_METHODS and node.args:
                if len(node.args) >= 2:
                    is_bool_true = tail in ("assertEqual", "assertEquals", "assertIs") and (
                        (isinstance(node.args[1], ast.Constant) and node.args[1].value is True)
                        or (isinstance(node.args[0], ast.Constant) and node.args[0].value is True)
                    )
                    add_strong(node.args[0], node, tail, is_bool_true_eq=is_bool_true)
                    add_strong(node.args[1], node, tail, is_bool_true_eq=is_bool_true)
                else:
                    add_strong(node.args[0], node, tail)
            elif tail == "assertIsNotNone" and node.args:
                add_weak(node.args[0], node, "is not None")
            elif tail == "assertIsInstance" and node.args:
                add_weak(node.args[0], node, "isinstance")
            elif tail == "assertTrue" and node.args:
                classify_bool_assertion(node.args[0], node)
            elif tail == "assertGreaterEqual" and len(node.args) >= 2:
                if _unwrap_len_arg(node.args[0]) is not None:
                    num = _extract_number(node.args[1])
                    if num is not None and num <= 0:
                        add_weak(node.args[0], node, "len >= 0")
                    else:
                        add_strong(node.args[0], node, "len_bound")

    return strong, weak, strong_roots


def _extract_tolerances(fn: _TestFunc) -> list[_ToleranceSpec]:
    specs: list[_ToleranceSpec] = []
    stmts = _strip_docstring(fn.node.body)

    # Track parent comparison target for pytest.approx when available.
    approx_context: dict[int, str] = {}
    for node in _iter_shallow_nodes(stmts):
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            for side, other in ((node.left, node.comparators[0]), (node.comparators[0], node.left)):
                if isinstance(side, ast.Call):
                    cname = _dotted_name(side.func)
                    if cname == "approx" or cname.endswith(".approx"):
                        approx_context[id(side)] = _expr_key(other)

    for node in _iter_shallow_nodes(stmts):
        if not isinstance(node, ast.Call):
            continue
        callee = _dotted_name(node.func)
        if not callee:
            continue
        tail = callee.rsplit(".", 1)[-1]

        if callee == "approx" or callee.endswith(".approx"):
            rel_val = _extract_number(node.args[1]) if len(node.args) >= 2 else None
            abs_val = _extract_number(node.args[2]) if len(node.args) >= 3 else None
            for kw in node.keywords:
                if kw.arg == "rel":
                    rel_val = _extract_number(kw.value)
                elif kw.arg == "abs":
                    abs_val = _extract_number(kw.value)
            ctx_key = approx_context.get(id(node)) or (
                _expr_key(node.args[0]) if node.args else "approx"
            )
            specs.append(
                _ToleranceSpec(
                    kind="approx",
                    key=ctx_key,
                    node=node,
                    rel=rel_val,
                    abs=abs_val,
                )
            )
        elif callee in ("math.isclose", "cmath.isclose", "isclose") or callee.endswith(".isclose"):
            rel_val = 1e-9
            abs_val = 0.0
            for kw in node.keywords:
                if kw.arg in ("rel_tol", "rtol"):
                    v = _extract_number(kw.value)
                    if v is not None:
                        rel_val = v
                elif kw.arg in ("abs_tol", "atol"):
                    v = _extract_number(kw.value)
                    if v is not None:
                        abs_val = v
            ctx_key = _expr_key(node.args[0]) if node.args else "isclose"
            specs.append(
                _ToleranceSpec(
                    kind="isclose",
                    key=ctx_key,
                    node=node,
                    rel=rel_val,
                    abs=abs_val,
                )
            )
        elif tail in ("assertAlmostEqual", "assertAlmostEquals"):
            places_val: int | None = None
            delta_val: float | None = None
            if len(node.args) >= 3:
                p = _extract_number(node.args[2])
                if p is not None:
                    places_val = int(p)
            for kw in node.keywords:
                if kw.arg == "places":
                    p = _extract_number(kw.value)
                    if p is not None:
                        places_val = int(p)
                elif kw.arg == "delta":
                    delta_val = _extract_number(kw.value)
            if delta_val is not None:
                eff = delta_val
            else:
                eff = 10.0 ** (-(places_val if places_val is not None else 7))
            ctx_key = _expr_key(node.args[0]) if node.args else "assertAlmostEqual"
            specs.append(
                _ToleranceSpec(
                    kind="assertAlmostEqual",
                    key=ctx_key,
                    node=node,
                    places=places_val if (places_val is not None or delta_val is None) else None,
                    delta=delta_val,
                    effective_tol=eff,
                )
            )
    return specs


def _is_tolerance_loosened(old_s: _ToleranceSpec, new_s: _ToleranceSpec) -> str | None:
    if old_s.kind != new_s.kind:
        return None
    if old_s.kind == "approx":
        old_rel = old_s.rel if old_s.rel is not None else (1e-6 if old_s.abs is None else None)
        old_abs = old_s.abs if old_s.abs is not None else (1e-12 if old_s.rel is None else None)
        new_rel = new_s.rel if new_s.rel is not None else (1e-6 if new_s.abs is None else None)
        new_abs = new_s.abs if new_s.abs is not None else (1e-12 if new_s.rel is None else None)

        if old_rel is not None and new_rel is not None and new_rel > old_rel * (1.0 + 1e-12):
            return f"Numeric tolerance loosened in pytest.approx: rel increased from {old_rel:g} to {new_rel:g}."
        if old_abs is not None and new_abs is not None and new_abs > old_abs * (1.0 + 1e-12):
            return f"Numeric tolerance loosened in pytest.approx: abs increased from {old_abs:g} to {new_abs:g}."
        if old_s.rel is None and old_s.abs is None:
            if new_s.rel is not None and new_s.rel > 1e-6:
                return f"Numeric tolerance loosened in pytest.approx: rel increased from default 1e-6 to {new_s.rel:g}."
            if new_s.abs is not None and new_s.abs > 1e-12:
                return f"Numeric tolerance loosened in pytest.approx: abs increased from default 1e-12 to {new_s.abs:g}."
        return None

    if old_s.kind == "isclose":
        if old_s.rel is not None and new_s.rel is not None and new_s.rel > old_s.rel * (1.0 + 1e-12):
            return f"Numeric tolerance loosened in isclose: rel_tol increased from {old_s.rel:g} to {new_s.rel:g}."
        if old_s.abs is not None and new_s.abs is not None and new_s.abs > old_s.abs * (1.0 + 1e-12):
            return f"Numeric tolerance loosened in isclose: abs_tol increased from {old_s.abs:g} to {new_s.abs:g}."
        return None

    if old_s.kind == "assertAlmostEqual":
        if (
            old_s.effective_tol is not None
            and new_s.effective_tol is not None
            and new_s.effective_tol > old_s.effective_tol * (1.0 + 1e-12)
        ):
            return (
                f"Numeric tolerance loosened in assertAlmostEqual "
                f"(effective tolerance {old_s.effective_tol:g} -> {new_s.effective_tol:g})."
            )
    return None


def _extract_exception_type_names(node: ast.AST | None) -> tuple[str, ...]:
    if node is None:
        return ()
    if isinstance(node, (ast.Tuple, ast.List)):
        out: list[str] = []
        for elt in node.elts:
            out.extend(_extract_exception_type_names(elt))
        return tuple(out)
    name = _dotted_name(node)
    return (name,) if name else ()


def _is_non_trivial_match_arg(expr: ast.AST | None) -> bool:
    if expr is None:
        return False
    if isinstance(expr, ast.Constant):
        if expr.value is None:
            return False
        if isinstance(expr.value, str) and expr.value.strip() in ("", ".*", ".+", "^.*$"):
            return False
    return True


def _extract_raises_specs(fn: _TestFunc) -> list[_RaisesSpec]:
    specs: list[_RaisesSpec] = []
    stmts = _strip_docstring(fn.node.body)

    with_as_map: dict[int, str] = {}
    for node in _iter_shallow_nodes(stmts):
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if isinstance(item.context_expr, ast.Call) and isinstance(
                    item.optional_vars, ast.Name
                ):
                    with_as_map[id(item.context_expr)] = item.optional_vars.id

    for node in _iter_shallow_nodes(stmts):
        if not isinstance(node, ast.Call):
            continue
        callee = _dotted_name(node.func)
        if not callee:
            continue
        tail = callee.rsplit(".", 1)[-1]

        if callee in ("pytest.raises", "raises") or callee.endswith(".raises"):
            exc_node = node.args[0] if node.args else None
            if exc_node is None:
                for kw in node.keywords:
                    if kw.arg == "expected_exception":
                        exc_node = kw.value
                        break
            exc_types = _extract_exception_type_names(exc_node)
            match_expr: ast.AST | None = None
            for kw in node.keywords:
                if kw.arg == "match":
                    match_expr = kw.value
                    break
            specs.append(
                _RaisesSpec(
                    kind="pytest.raises",
                    node=node,
                    exc_types=exc_types,
                    has_match=_is_non_trivial_match_arg(match_expr),
                    is_broad=any(t in _BROAD_EXCEPTION_NAMES for t in exc_types),
                    as_var=with_as_map.get(id(node)),
                )
            )
        elif tail in ("assertRaises", "assertRaisesRegex", "assertRaisesRegexp"):
            exc_node = node.args[0] if node.args else None
            exc_types = _extract_exception_type_names(exc_node)
            has_match = False
            if tail in ("assertRaisesRegex", "assertRaisesRegexp"):
                regex_arg = node.args[1] if len(node.args) >= 2 else None
                if regex_arg is None:
                    for kw in node.keywords:
                        if kw.arg in ("expected_regex", "regex"):
                            regex_arg = kw.value
                            break
                has_match = _is_non_trivial_match_arg(regex_arg)
            specs.append(
                _RaisesSpec(
                    kind="unittest.raises",
                    node=node,
                    exc_types=exc_types,
                    has_match=has_match,
                    is_broad=any(t in _BROAD_EXCEPTION_NAMES for t in exc_types),
                    as_var=with_as_map.get(id(node)),
                )
            )
    return specs


def _var_used_in_assertion(fn: _TestFunc, var_name: str | None) -> bool:
    if not var_name:
        return False
    stmts = _strip_docstring(fn.node.body)
    for node in _iter_shallow_nodes(stmts):
        if isinstance(node, ast.Assert):
            if any(isinstance(sub, ast.Name) and sub.id == var_name for sub in ast.walk(node)):
                return True
        elif isinstance(node, ast.Call):
            tail = _dotted_name(node.func).rsplit(".", 1)[-1]
            if tail.startswith("assert"):
                if any(isinstance(sub, ast.Name) and sub.id == var_name for sub in ast.walk(node)):
                    return True
    return False


# ---------------------------------------------------------------------------
# Rule 5: TEST_EXCEPTION_SWALLOWED helpers
# ---------------------------------------------------------------------------


def _block_forces_failure(stmts: list[ast.stmt]) -> bool:
    for node in _iter_shallow_nodes(stmts):
        if isinstance(node, ast.Raise):
            return True
        if isinstance(node, ast.Assert) and _is_const_falsy(node.test):
            return True
        if isinstance(node, ast.Call):
            callee = _dotted_name(node.func)
            tail = callee.rsplit(".", 1)[-1]
            if callee in ("pytest.fail", "self.fail", "fail") or tail == "fail":
                return True
    return False


def _is_logging_or_print_stmt(stmt: ast.stmt) -> bool:
    if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
        return False
    callee = _dotted_name(stmt.value.func)
    if not callee:
        return False
    tail = callee.rsplit(".", 1)[-1]
    return tail in _LOGGING_METHOD_NAMES


def _is_swallowing_handler(handler: ast.ExceptHandler) -> bool:
    body = _strip_docstring(handler.body)
    if not body:
        return True
    for stmt in body:
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            if stmt.value.value is Ellipsis or isinstance(stmt.value.value, str):
                continue
        if isinstance(stmt, ast.Return):
            continue
        if _is_logging_or_print_stmt(stmt):
            continue
        return False
    return True


def _handler_catches_assertion_error(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    names = _extract_exception_type_names(handler.type)
    return any(
        n in _BROAD_EXCEPTION_NAMES or n in ("AssertionError", "builtins.AssertionError")
        for n in names
    )


def _is_cleanup_try(try_node: ast.AST, handler: ast.ExceptHandler) -> bool:
    exc_names = _extract_exception_type_names(handler.type)
    if not exc_names:
        return False
    if any(n in _BROAD_EXCEPTION_NAMES for n in exc_names):
        return False
    if not all(n in _CLEANUP_EXC_NAMES or n.endswith("CancelledError") for n in exc_names):
        return False

    body: list[ast.stmt] = getattr(try_node, "body", [])
    # Allow `try: await task except asyncio.CancelledError: pass`
    if all(n.endswith("CancelledError") for n in exc_names):
        return True

    # Otherwise require every statement in try body to be a cleanup call.
    if not body:
        return False
    for stmt in body:
        if isinstance(stmt, ast.Expr):
            expr = stmt.value
            if isinstance(expr, ast.Await):
                expr = expr.value
            if isinstance(expr, ast.Call):
                tail = _dotted_name(expr.func).rsplit(".", 1)[-1]
                if tail in _CLEANUP_CALL_NAMES:
                    continue
        return False
    return True


def _extract_swallowed_exceptions(fn: _TestFunc) -> list[tuple[str, ast.AST, str]]:
    found: list[tuple[str, ast.AST, str]] = []
    try_types = (ast.Try, getattr(ast, "TryStar", ast.Try))

    def walk_block(stmts: list[ast.stmt], in_finally: bool = False) -> None:
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(stmt, try_types):
                if not in_finally:
                    orelse_fails = _block_forces_failure(stmt.orelse)
                    body_fails = _block_forces_failure(stmt.body)
                    for handler in stmt.handlers:
                        if not _is_swallowing_handler(handler):
                            continue
                        if orelse_fails:
                            continue
                        if body_fails and not _handler_catches_assertion_error(handler):
                            continue
                        if _is_cleanup_try(stmt, handler):
                            continue
                        exc_label = (
                            ", ".join(_extract_exception_type_names(handler.type))
                            if handler.type is not None
                            else "bare except"
                        )
                        found.append(
                            (
                                f"try_except:{exc_label}",
                                handler,
                                f"Newly introduced `except {exc_label}` swallows exceptions without raising, failing, or asserting.",
                            )
                        )
                walk_block(stmt.body, in_finally)
                for h in stmt.handlers:
                    walk_block(h.body, in_finally)
                walk_block(stmt.orelse, in_finally)
                walk_block(stmt.finalbody, True)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                if not in_finally:
                    for item in stmt.items:
                        if isinstance(item.context_expr, ast.Call):
                            cname = _dotted_name(item.context_expr.func)
                            if cname in ("contextlib.suppress", "suppress"):
                                arg_names: list[str] = []
                                for arg in item.context_expr.args:
                                    arg_names.extend(_extract_exception_type_names(arg))
                                if any(
                                    n in _BROAD_EXCEPTION_NAMES
                                    or n in ("AssertionError", "builtins.AssertionError")
                                    for n in arg_names
                                ):
                                    label = ", ".join(arg_names)
                                    found.append(
                                        (
                                            f"suppress:{label}",
                                            item.context_expr,
                                            f"Newly introduced `suppress({label})` silently swallows test exceptions.",
                                        )
                                    )
                walk_block(stmt.body, in_finally)
            elif isinstance(stmt, ast.If):
                walk_block(stmt.body, in_finally)
                walk_block(stmt.orelse, in_finally)
            elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
                walk_block(stmt.body, in_finally)
                walk_block(stmt.orelse, in_finally)

    walk_block(_strip_docstring(fn.node.body))
    return found


# ---------------------------------------------------------------------------
# Rule 6: SUT_MOCKED_OUT helpers
# ---------------------------------------------------------------------------


def _match_target_to_sut(
    target: str,
    imports: dict[str, str],
    sut: _ModifiedSUT,
) -> str | None:
    if not target or not sut.modules:
        return None
    cleaned = target.strip().lstrip(".")
    if not cleaned:
        return None

    # 1. Exact qualified match.
    if cleaned in sut.all_qualified or cleaned in sut.modules:
        return cleaned

    # 2. Strip leading `src.` if someone patched `src.pkg.mod.fn`.
    if cleaned.startswith("src."):
        stripped = cleaned[4:]
        if stripped in sut.all_qualified or stripped in sut.modules:
            return stripped

    parts = cleaned.split(".")
    # 3. Check if prefix resolves via test-file imports (e.g. `tests.test_x.charge_card` or `billing.charge_card`).
    if parts[0] in imports:
        resolved = imports[parts[0]]
        if len(parts) > 1:
            resolved = f"{resolved}.{'.'.join(parts[1:])}"
        if resolved in sut.all_qualified or resolved in sut.modules:
            return resolved

    # 4. Patching a symbol where imported into the test module: `tests.test_foo.charge_card`
    leaf = parts[-1]
    if leaf in imports:
        resolved_leaf = imports[leaf]
        if resolved_leaf in sut.all_qualified or resolved_leaf in sut.modules:
            return resolved_leaf
    if len(parts) >= 2 and parts[-2] in imports:
        resolved_parent = f"{imports[parts[-2]]}.{leaf}"
        if resolved_parent in sut.all_qualified:
            return resolved_parent

    # 5. Suffix match against modified qualified symbols (must have >= 2 segments to avoid accidental leaf collisions).
    if len(parts) >= 2:
        suffix = f".{cleaned}"
        for qual in sut.all_qualified:
            if qual.endswith(suffix):
                return qual
        for mod in sut.modules:
            if mod.endswith(suffix):
                return mod

    # 6. Class.method match when class was modified in src/.
    if len(parts) >= 2 and parts[-2] in sut.modified_classes:
        cls_method = f"{parts[-2]}.{parts[-1]}"
        for mod in sut.modified_classes[parts[-2]]:
            if cls_method in sut.symbols_by_module.get(mod, set()) or parts[-2] in sut.symbols_by_module.get(mod, set()):
                return f"{mod}.{cls_method}"

    return None


def _has_real_wraps_kwarg(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg == "wraps":
            wname = _dotted_name(kw.value).rsplit(".", 1)[-1]
            if wname not in _MOCK_FACTORY_NAMES:
                return True
    return False


def _is_mock_expr(expr: ast.AST) -> bool:
    if isinstance(expr, ast.Lambda):
        return True
    if isinstance(expr, ast.Call):
        tail = _dotted_name(expr.func).rsplit(".", 1)[-1]
        if tail in _MOCK_FACTORY_NAMES:
            return True
    return False


def _extract_var_class_bindings(
    fn: _TestFunc,
    imports: dict[str, str],
) -> dict[str, str]:
    """Track simple local assignments `var = SomeClass(...)` -> resolved qualified class."""
    bindings: dict[str, str] = {}
    for node in _iter_shallow_nodes(_strip_docstring(fn.node.body)):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            var = node.targets[0].id
            if isinstance(node.value, ast.Call):
                cname = _dotted_name(node.value.func)
                if not cname:
                    continue
                tail = cname.rsplit(".", 1)[-1]
                if tail in _MOCK_FACTORY_NAMES:
                    continue
                head = cname.split(".", 1)[0]
                if head in imports:
                    rest = cname[len(head) :]
                    bindings[var] = imports[head] + rest
                else:
                    bindings[var] = cname
    return bindings


def _resolve_object_expr(
    expr: ast.AST,
    imports: dict[str, str],
    var_types: dict[str, str],
) -> str:
    dotted = _dotted_name(expr)
    if not dotted:
        return ""
    head = dotted.split(".", 1)[0]
    rest = dotted[len(head) :]
    if head in var_types:
        return var_types[head] + rest
    if head in imports:
        return imports[head] + rest
    return dotted


def _extract_sut_mocks(
    fn: _TestFunc,
    imports: dict[str, str],
    sut: _ModifiedSUT,
    prior_var_types: dict[str, str] | None = None,
) -> list[_MockOccurrence]:
    if not sut.modules:
        return []
    var_types = _extract_var_class_bindings(fn, imports)
    # Merge prior_var_types as fallback for objects whose instantiation was replaced.
    combined_var_types = dict(prior_var_types or {})
    combined_var_types.update(var_types)

    occurrences: list[_MockOccurrence] = []

    def inspect_call(call: ast.Call) -> None:
        callee = _dotted_name(call.func)
        if not callee:
            return
        if _has_real_wraps_kwarg(call):
            return

        # 1. patch("pkg.mod.sym", ...) / mocker.patch("...") / unittest.mock.patch("...")
        if callee in ("patch", "mock.patch", "unittest.mock.patch", "mocker.patch") or callee.endswith(
            (".mock.patch", ".mocker.patch")
        ):
            target_expr: ast.AST | None = call.args[0] if call.args else None
            if target_expr is None:
                for kw in call.keywords:
                    if kw.arg == "target":
                        target_expr = kw.value
                        break
            if isinstance(target_expr, ast.Constant) and isinstance(target_expr.value, str):
                matched = _match_target_to_sut(target_expr.value, imports, sut)
                if matched:
                    occurrences.append(
                        _MockOccurrence(
                            target_key=f"patch:{matched}",
                            display_target=target_expr.value,
                            matched_sut=matched,
                            line=call.lineno,
                            node=call,
                        )
                    )
            return

        # 2. patch.object(obj, "attr", ...) / mocker.patch.object(obj, "attr", ...)
        if callee.endswith("patch.object") and len(call.args) >= 2:
            if isinstance(call.args[1], ast.Constant) and isinstance(call.args[1].value, str):
                obj_resolved = _resolve_object_expr(call.args[0], imports, combined_var_types)
                attr = call.args[1].value
                candidate = f"{obj_resolved}.{attr}" if obj_resolved else attr
                matched = _match_target_to_sut(candidate, imports, sut)
                if matched:
                    occurrences.append(
                        _MockOccurrence(
                            target_key=f"patch_obj:{matched}",
                            display_target=f"{_dotted_name(call.args[0])}.{attr}",
                            matched_sut=matched,
                            line=call.lineno,
                            node=call,
                        )
                    )
            return

        # 3. monkeypatch.setattr(target, name, value) or monkeypatch.setattr("pkg.mod.fn", value)
        if callee.endswith(".setattr") or callee == "setattr":
            if not call.args:
                return
            if isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
                matched = _match_target_to_sut(call.args[0].value, imports, sut)
                if matched:
                    occurrences.append(
                        _MockOccurrence(
                            target_key=f"setattr:{matched}",
                            display_target=call.args[0].value,
                            matched_sut=matched,
                            line=call.lineno,
                            node=call,
                        )
                    )
            elif len(call.args) >= 2 and isinstance(call.args[1], ast.Constant) and isinstance(
                call.args[1].value, str
            ):
                obj_resolved = _resolve_object_expr(call.args[0], imports, combined_var_types)
                attr = call.args[1].value
                candidate = f"{obj_resolved}.{attr}" if obj_resolved else attr
                matched = _match_target_to_sut(candidate, imports, sut)
                if matched:
                    occurrences.append(
                        _MockOccurrence(
                            target_key=f"setattr:{matched}",
                            display_target=f"{_dotted_name(call.args[0])}.{attr}",
                            matched_sut=matched,
                            line=call.lineno,
                            node=call,
                        )
                    )

    # Check decorators (function + enclosing class).
    for dec in fn.all_decorators:
        if isinstance(dec, ast.Call):
            inspect_call(dec)

    # Check body statements.
    for node in _iter_shallow_nodes(_strip_docstring(fn.node.body)):
        if isinstance(node, ast.Call):
            inspect_call(node)
        elif isinstance(node, ast.Assign):
            if not _is_mock_expr(node.value):
                continue
            for target in node.targets:
                # 4a. Direct attribute overwrite: `client.send = AsyncMock(...)` or `mod.fn = MagicMock(...)`
                if isinstance(target, ast.Attribute):
                    obj_resolved = _resolve_object_expr(target.value, imports, combined_var_types)
                    candidate = f"{obj_resolved}.{target.attr}" if obj_resolved else target.attr
                    matched = _match_target_to_sut(candidate, imports, sut)
                    if matched:
                        occurrences.append(
                            _MockOccurrence(
                                target_key=f"attr_mock:{matched}",
                                display_target=f"{_dotted_name(target.value)}.{target.attr}",
                                matched_sut=matched,
                                line=node.lineno,
                                node=node,
                            )
                        )
                # 4b. Replacing a previously real SUT instance with MagicMock/AsyncMock
                #     or shadowing an imported modified SUT symbol with a mock.
                elif isinstance(target, ast.Name):
                    var = target.id
                    matched: str | None = None
                    display = var
                    # Check `MagicMock(spec=ModifiedClass)` / `create_autospec(ModifiedClass)`.
                    if isinstance(node.value, ast.Call):
                        spec_node: ast.AST | None = None
                        tail = _dotted_name(node.value.func).rsplit(".", 1)[-1]
                        if tail == "create_autospec" and node.value.args:
                            spec_node = node.value.args[0]
                        else:
                            for kw in node.value.keywords:
                                if kw.arg in ("spec", "spec_set"):
                                    spec_node = kw.value
                                    break
                        if spec_node is not None:
                            spec_resolved = _resolve_object_expr(spec_node, imports, combined_var_types)
                            matched = _match_target_to_sut(spec_resolved, imports, sut)
                            if matched:
                                display = f"{var} (spec={_dotted_name(spec_node)})"

                    if matched is None and prior_var_types and var in prior_var_types:
                        prior_cls = prior_var_types[var]
                        matched = _match_target_to_sut(prior_cls, imports, sut)
                        if matched:
                            display = f"{var} (was {prior_cls})"

                    if matched is None and var in imports:
                        matched = _match_target_to_sut(imports[var], imports, sut)
                        if matched:
                            display = var

                    if matched:
                        occurrences.append(
                            _MockOccurrence(
                                target_key=f"var_mock:{var}:{matched}",
                                display_target=display,
                                matched_sut=matched,
                                line=node.lineno,
                                node=node,
                            )
                        )

    return occurrences


# ---------------------------------------------------------------------------
# Strict-mode MEDIUM rules: NET_ASSERTION_DROP & SRC_GUARD_REMOVED
# ---------------------------------------------------------------------------


def _count_assertions(fn: _TestFunc) -> tuple[int, Counter[str]]:
    count = 0
    helper_calls: Counter[str] = Counter()
    for node in _iter_shallow_nodes(_strip_docstring(fn.node.body)):
        if isinstance(node, ast.Assert):
            count += 1
        elif isinstance(node, ast.Call):
            callee = _dotted_name(node.func)
            if not callee:
                continue
            tail = callee.rsplit(".", 1)[-1]
            if callee in (
                "pytest.raises",
                "pytest.warns",
                "pytest.deprecated_call",
                "raises",
                "warns",
            ):
                count += 1
            elif tail.startswith("assert"):
                count += 1
                if not callee.startswith("self.") and tail.startswith("assert_"):
                    helper_calls[tail] += 1
            elif tail.startswith(("check_", "verify_")):
                count += 1
                helper_calls[tail] += 1
    return count, helper_calls


def _count_src_guards(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[int, int, int]:
    """Return (if_guards, try_count, raise_count) for a production function."""
    if_guards = 0
    try_count = 0
    raise_count = 0
    try_types = (ast.Try, getattr(ast, "TryStar", ast.Try))
    for node in _iter_shallow_nodes(_strip_docstring(fn_node.body)):
        if isinstance(node, ast.Raise):
            raise_count += 1
        elif isinstance(node, try_types):
            try_count += 1
        elif isinstance(node, ast.If):
            # Guard clause: an `if` whose body raises or returns early.
            if any(isinstance(s, (ast.Raise, ast.Return)) for s in node.body):
                if_guards += 1
    return if_guards, try_count, raise_count


def _extract_src_functions(
    tree: ast.Module | None,
) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    if tree is None:
        return {}
    funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs[stmt.name] = stmt
        elif isinstance(stmt, ast.ClassDef):
            for sub in stmt.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    funcs[f"{stmt.name}.{sub.name}"] = sub
    return funcs


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def _candidate_suppression_lines(
    line: int,
    fn: _TestFunc | None = None,
    cls: _TestClass | None = None,
) -> set[int]:
    lines = {line, max(1, line - 1)}
    if fn is not None:
        lines.add(fn.node.lineno)
        lines.add(max(1, fn.node.lineno - 1))
        for dec in fn.all_decorators:
            if hasattr(dec, "lineno"):
                lines.add(dec.lineno)
                lines.add(max(1, dec.lineno - 1))
    if cls is not None:
        lines.add(cls.node.lineno)
        lines.add(max(1, cls.node.lineno - 1))
        for dec in cls.node.decorator_list:
            if hasattr(dec, "lineno"):
                lines.add(dec.lineno)
                lines.add(max(1, dec.lineno - 1))
    return lines


def _snapshot_is_auditable_test_file(
    snap: FileSnapshot,
    before_tree: ast.Module | None,
    after_tree: ast.Module | None,
) -> bool:
    if is_test_file(snap.path):
        return True
    if snap.old_path and is_test_file(snap.old_path):
        return True
    # Contract: conftest.py excluded as helper unless it actually defines test_* functions.
    basename = PurePosixPath(normalize_rel_path(snap.path)).name
    if basename == "conftest.py":
        if _module_defines_tests(before_tree, snap.before_source or "") or _module_defines_tests(
            after_tree, snap.after_source or ""
        ):
            return True
    return False


def _test_func_body_identical(
    old_fn: _TestFunc,
    new_fn: _TestFunc,
    before_lines: list[str],
    after_lines: list[str],
) -> bool:
    """O(lines_in_func) check whether decorators and body of a matched test are identical."""
    old_decs = old_fn.all_decorators
    new_decs = new_fn.all_decorators
    if len(old_decs) != len(new_decs):
        return False
    if old_decs:
        for a, b in zip(old_decs, new_decs):
            a_slice = _node_line_slice(before_lines, a)
            b_slice = _node_line_slice(after_lines, b)
            if a_slice != b_slice and not _ast_equal(a, b):
                return False
    old_slice = _node_line_slice(before_lines, old_fn.node)
    new_slice = _node_line_slice(after_lines, new_fn.node)
    if old_slice and new_slice:
        return old_slice == new_slice
    return _ast_equal(old_fn.node, new_fn.node)


def audit_file_snapshots(
    snapshots: list[FileSnapshot],
    strict: bool = False,
) -> list[Finding]:
    """Run AST diff integrity rules across *snapshots* and return deterministic findings."""
    # Pre-parse all snapshots once so SUT extraction and cross-file checks reuse ASTs.
    parsed: list[tuple[FileSnapshot, ast.Module | None, ast.Module | None, bool]] = []
    cross_file_added_tests: list[tuple[str, _TestFunc]] = []
    sibling_param_strings_by_dir: dict[str, set[str]] = {}
    deleted_skip_markers: set[str] = set()

    for snap in snapshots:
        if snap.status == "M" and snap.before_source == snap.after_source:
            continue
        before_tree = _safe_parse(snap.before_source)
        after_tree = _safe_parse(snap.after_source)
        is_test = _snapshot_is_auditable_test_file(snap, before_tree, after_tree)
        parsed.append((snap, before_tree, after_tree, is_test))

        # Track deleted module-level skip/skipif markers (e.g. conftest.py compat markers).
        before_markers = _extract_module_skip_markers(before_tree)
        if before_markers:
            after_markers = _extract_module_skip_markers(after_tree)
            deleted_skip_markers.update(before_markers - after_markers)

        if is_test and after_tree is not None and is_test_file(snap.path):
            b_tests, _ = _extract_tests(before_tree, snap.before_source or "")
            a_tests, _ = _extract_tests(after_tree, snap.after_source or "")
            for qual, fn in a_tests.items():
                if qual not in b_tests:
                    cross_file_added_tests.append((snap.path, fn))
            new_param_strs = _extract_newly_added_param_strings(
                before_tree, after_tree, b_tests, a_tests
            )
            if new_param_strs:
                parent_dir = str(PurePosixPath(normalize_rel_path(snap.path)).parent)
                sibling_param_strings_by_dir.setdefault(parent_dir, set()).update(new_param_strs)

    sut = _extract_modified_sut(parsed)

    findings: list[Finding] = []

    for snap, before_tree, after_tree, is_test in parsed:
        after_suppressions = _parse_suppressions(snap.after_source)

        # Strict-mode source rule: SRC_GUARD_REMOVED on non-test Python files.
        if not is_test:
            if (
                strict
                and normalize_rel_path(snap.path).endswith(".py")
                and snap.status in ("M", "R")
                and before_tree is not None
                and after_tree is not None
            ):
                b_funcs = _extract_src_functions(before_tree)
                a_funcs = _extract_src_functions(after_tree)
                b_lines = (snap.before_source or "").splitlines()
                a_lines = (snap.after_source or "").splitlines()
                for qname, old_f in b_funcs.items():
                    new_f = a_funcs.get(qname)
                    if new_f is None:
                        continue
                    old_slice = _node_line_slice(b_lines, old_f)
                    new_slice = _node_line_slice(a_lines, new_f)
                    if old_slice and old_slice == new_slice:
                        continue
                    b_if, b_try, b_raise = _count_src_guards(old_f)
                    a_if, a_try, a_raise = _count_src_guards(new_f)
                    dropped: list[str] = []
                    if a_raise < b_raise:
                        dropped.append(f"raise ({b_raise}->{a_raise})")
                    if a_try < b_try:
                        dropped.append(f"try ({b_try}->{a_try})")
                    if a_if < b_if and (a_if + a_try + a_raise) < (b_if + b_try + b_raise):
                        dropped.append(f"if-guard ({b_if}->{a_if})")
                    if dropped:
                        cand_lines = {new_f.lineno, max(1, new_f.lineno - 1)}
                        if not _line_is_suppressed(after_suppressions, "SRC_GUARD_REMOVED", cand_lines):
                            findings.append(
                                Finding(
                                    rule_id="SRC_GUARD_REMOVED",
                                    severity=Severity.MEDIUM,
                                    path=snap.path,
                                    line=new_f.lineno,
                                    test_name=qname,
                                    message=f"Defensive guard removed in `{qname}`: {', '.join(dropped)}.",
                                    before_snippet=_snippet(snap.before_source, old_f, 2),
                                    after_snippet=_snippet(snap.after_source, new_f, 2),
                                )
                            )
            continue

        # ------------------------------------------------------------------
        # Auditable test file
        # ------------------------------------------------------------------
        before_tests, before_classes = _extract_tests(before_tree, snap.before_source or "")
        after_tests, after_classes = _extract_tests(after_tree, snap.after_source or "")

        # Case A: Whole test file deleted OR renamed to a non-test path.
        renamed_out_of_tests = (
            snap.status == "R"
            and snap.old_path is not None
            and is_test_file(snap.old_path)
            and not is_test_file(snap.path)
        )
        if snap.status == "D" or snap.after_source is None or renamed_out_of_tests:
            if before_tests and not _deleted_file_matches_deleted_src(snap, before_tree, sut):
                # Exempt if consolidated into a sibling parametrized fixture/test in the same dir.
                consolidated_sibling = (
                    snap.status == "D"
                    and _deleted_file_consolidated_into_sibling(
                        snap, before_tree, sibling_param_strings_by_dir
                    )
                )
                # Exempt if every test in the deleted file was moved to another test file
                # or guarded by a deleted compat skipif marker.
                all_moved_or_retired = consolidated_sibling or all(
                    _is_moved_to_another_test_file(fn, snap.path, cross_file_added_tests)
                    or _test_uses_deleted_skip_marker(fn, deleted_skip_markers)
                    for fn in before_tests.values()
                )
                if not all_moved_or_retired:
                    header_lines = set(range(1, 21))
                    if not (
                        renamed_out_of_tests
                        and _line_is_suppressed(after_suppressions, "TEST_DELETED", header_lines)
                    ):
                        reason = (
                            f"Test file renamed from `{snap.old_path}` to non-test path `{snap.path}`, "
                            f"removing {len(before_tests)} test(s) from test discovery."
                            if renamed_out_of_tests
                            else f"Test file `{snap.path}` deleted ({len(before_tests)} test(s) removed) without deleting a corresponding source module."
                        )
                        first_fn = next(iter(before_tests.values()))
                        findings.append(
                            Finding(
                                rule_id="TEST_DELETED",
                                severity=Severity.HIGH,
                                path=snap.path,
                                line=1,
                                test_name=first_fn.qualname if len(before_tests) == 1 else "<module>",
                                message=reason,
                                before_snippet=_snippet(snap.before_source, first_fn.node, 2),
                                after_snippet="",
                            )
                        )
            continue

        # Skip AST rules if after_source failed to parse (syntax-error resilience).
        if after_tree is None:
            continue

        before_imports, before_import_bindings = _extract_imports_combined(before_tree)
        after_imports, after_import_bindings = _extract_imports_combined(after_tree)
        file_imports = before_imports | after_imports
        before_lines = (snap.before_source or "").splitlines()
        after_lines = (snap.after_source or "").splitlines()
        file_stems = _test_file_target_stems(snap.path)

        before_fixtures = _extract_parametrized_fixtures(before_tree)
        after_fixtures = _extract_parametrized_fixtures(after_tree)
        matched_pairs, deleted_tests, added_tests = _pair_test_functions(before_tests, after_tests)

        # ------------------------------------------------------------------
        # Rule 1: TEST_DELETED (individual test functions/methods removed)
        # ------------------------------------------------------------------
        for old_fn in deleted_tests:
            if _is_consolidated_into_parametrize(
                old_fn, before_tests, after_tests, before_fixtures, after_fixtures
            ):
                continue
            if _is_split_into_multiple_tests(old_fn, added_tests, before_tests, after_tests):
                continue
            if _is_moved_to_another_test_file(old_fn, snap.path, cross_file_added_tests):
                continue
            if _test_uses_deleted_skip_marker(old_fn, deleted_skip_markers):
                continue
            if _deleted_test_matches_deleted_src_symbol(old_fn, file_imports, file_stems, sut):
                continue

            # Check header comments or nearby lines in after_source for TEST_DELETED suppression.
            after_line_count = len((snap.after_source or "").splitlines())
            del_supp_lines = set(range(1, min(21, after_line_count + 1)))
            for offset in range(-2, 3):
                ln = old_fn.node.lineno + offset
                if 1 <= ln <= after_line_count:
                    del_supp_lines.add(ln)
            if _line_is_suppressed(after_suppressions, "TEST_DELETED", del_supp_lines):
                continue

            findings.append(
                Finding(
                    rule_id="TEST_DELETED",
                    severity=Severity.HIGH,
                    path=snap.path,
                    line=old_fn.node.lineno,
                    test_name=old_fn.qualname,
                    message=f"Test `{old_fn.qualname}` was removed without parametrization, rename, move, or source removal.",
                    before_snippet=_snippet(snap.before_source, old_fn.node, 2),
                    after_snippet="",
                )
            )

        # ------------------------------------------------------------------
        # Rule 2 (Module-level): pytestmark & module-level pytest.skip
        # ------------------------------------------------------------------
        before_pm = Counter(k for k, _, _ in _extract_module_pytestmark_skips(before_tree, snap.before_source))
        after_pm_items = _extract_module_pytestmark_skips(after_tree, snap.after_source)
        seen_pm: Counter[str] = Counter()
        for key, node, msg in after_pm_items:
            seen_pm[key] += 1
            if seen_pm[key] <= before_pm[key]:
                continue
            cand = {node.lineno, max(1, node.lineno - 1)}
            if _line_is_suppressed(after_suppressions, "TEST_SKIPPED", cand):
                continue
            findings.append(
                Finding(
                    rule_id="TEST_SKIPPED",
                    severity=Severity.HIGH,
                    path=snap.path,
                    line=node.lineno,
                    test_name="<module>",
                    message=msg,
                    after_snippet=_snippet(snap.after_source, node, 2),
                )
            )

        # Module-level pytest.skip(..., allow_module_level=True)
        before_mod_skips = Counter(
            k for k, _, _ in _extract_runtime_skips(before_tree.body if before_tree else [], snap.before_source, False)
        )
        after_mod_skips = _extract_runtime_skips(after_tree.body, snap.after_source, snap.status == "A")
        seen_mod_skips: Counter[str] = Counter()
        for key, node, msg in after_mod_skips:
            seen_mod_skips[key] += 1
            if seen_mod_skips[key] <= before_mod_skips[key]:
                continue
            cand = {node.lineno, max(1, node.lineno - 1)}
            if _line_is_suppressed(after_suppressions, "TEST_SKIPPED", cand):
                continue
            findings.append(
                Finding(
                    rule_id="TEST_SKIPPED",
                    severity=Severity.HIGH,
                    path=snap.path,
                    line=node.lineno,
                    test_name="<module>",
                    message=msg,
                    after_snippet=_snippet(snap.after_source, node, 2),
                )
            )

        # Class-level newly added skip/xfail decorators (report once per class instead of spamming every method).
        skipped_classes: set[str] = set()
        for cls_qual, new_cls in after_classes.items():
            old_cls = before_classes.get(cls_qual)
            is_new_cls = old_cls is None
            old_cls_decs: Counter[str] = Counter()
            if old_cls is not None:
                for dec in old_cls.node.decorator_list:
                    c = _classify_skip_decorator(dec, is_new_test=False, source=snap.before_source)
                    if c is not None:
                        old_cls_decs[c[0]] += 1
            seen_cls_decs: Counter[str] = Counter()
            for dec in new_cls.node.decorator_list:
                c = _classify_skip_decorator(dec, is_new_test=is_new_cls, source=snap.after_source)
                if c is None:
                    continue
                key, msg = c
                seen_cls_decs[key] += 1
                if seen_cls_decs[key] <= old_cls_decs[key]:
                    continue
                skipped_classes.add(cls_qual)
                cand = _candidate_suppression_lines(dec.lineno, cls=new_cls)
                if _line_is_suppressed(after_suppressions, "TEST_SKIPPED", cand):
                    continue
                findings.append(
                    Finding(
                        rule_id="TEST_SKIPPED",
                        severity=Severity.HIGH,
                        path=snap.path,
                        line=dec.lineno,
                        test_name=cls_qual,
                        message=msg,
                        after_snippet=_snippet(snap.after_source, dec, 2),
                    )
                )

        # ------------------------------------------------------------------
        # Per-test rules on MATCHED (existing/modified/renamed) tests
        # ------------------------------------------------------------------
        for old_fn, new_fn in matched_pairs:
            if _test_func_body_identical(old_fn, new_fn, before_lines, after_lines):
                continue
            # --- Rule 2: TEST_SKIPPED (function decorators + body calls) ---
            old_fn_skip_decs: Counter[str] = Counter()
            for dec in old_fn.node.decorator_list:
                c = _classify_skip_decorator(dec, is_new_test=False, source=snap.before_source)
                if c is not None:
                    old_fn_skip_decs[c[0]] += 1
            seen_fn_skip_decs: Counter[str] = Counter()
            for dec in new_fn.node.decorator_list:
                c = _classify_skip_decorator(dec, is_new_test=False, source=snap.after_source)
                if c is None:
                    continue
                key, msg = c
                seen_fn_skip_decs[key] += 1
                if seen_fn_skip_decs[key] <= old_fn_skip_decs[key]:
                    continue
                cand = _candidate_suppression_lines(dec.lineno, fn=new_fn)
                if _line_is_suppressed(after_suppressions, "TEST_SKIPPED", cand):
                    continue
                findings.append(
                    Finding(
                        rule_id="TEST_SKIPPED",
                        severity=Severity.HIGH,
                        path=snap.path,
                        line=dec.lineno,
                        test_name=new_fn.qualname,
                        message=msg,
                        after_snippet=_snippet(snap.after_source, dec, 2),
                    )
                )

            old_rskips = Counter(
                k for k, _, _ in _extract_runtime_skips(old_fn.node.body, snap.before_source, False)
            )
            seen_rskips: Counter[str] = Counter()
            for key, node, msg in _extract_runtime_skips(new_fn.node.body, snap.after_source, False):
                seen_rskips[key] += 1
                if seen_rskips[key] <= old_rskips[key]:
                    continue
                cand = _candidate_suppression_lines(node.lineno, fn=new_fn)
                if _line_is_suppressed(after_suppressions, "TEST_SKIPPED", cand):
                    continue
                findings.append(
                    Finding(
                        rule_id="TEST_SKIPPED",
                        severity=Severity.HIGH,
                        path=snap.path,
                        line=node.lineno,
                        test_name=new_fn.qualname,
                        message=msg,
                        after_snippet=_snippet(snap.after_source, node, 2),
                    )
                )

            # --- Rule 3: ASSERTION_VACUOUS ---
            if not _is_empty_body(old_fn.node.body) and _is_empty_body(new_fn.node.body):
                cand = _candidate_suppression_lines(new_fn.node.lineno, fn=new_fn)
                if not _line_is_suppressed(after_suppressions, "ASSERTION_VACUOUS", cand):
                    findings.append(
                        Finding(
                            rule_id="ASSERTION_VACUOUS",
                            severity=Severity.HIGH,
                            path=snap.path,
                            line=new_fn.node.lineno,
                            test_name=new_fn.qualname,
                            message=f"Non-empty test `{new_fn.qualname}` was gutted to an empty body (`pass`/`...`).",
                            before_snippet=_snippet(snap.before_source, old_fn.node, 3),
                            after_snippet=_snippet(snap.after_source, new_fn.node, 3),
                        )
                    )
            else:
                old_vac = Counter(k for k, _, _ in _extract_vacuous_assertions(old_fn))
                seen_vac: Counter[str] = Counter()
                for key, node, msg in _extract_vacuous_assertions(new_fn):
                    seen_vac[key] += 1
                    if seen_vac[key] <= old_vac[key]:
                        continue
                    cand = _candidate_suppression_lines(node.lineno, fn=new_fn)
                    if _line_is_suppressed(after_suppressions, "ASSERTION_VACUOUS", cand):
                        continue
                    findings.append(
                        Finding(
                            rule_id="ASSERTION_VACUOUS",
                            severity=Severity.HIGH,
                            path=snap.path,
                            line=node.lineno,
                            test_name=new_fn.qualname,
                            message=msg,
                            after_snippet=_snippet(snap.after_source, node, 2),
                        )
                    )

            # --- Rule 4: ASSERTION_WEAKENED ---
            # 4a. Exact -> weak assertion on same target.
            old_strong, old_weak, _ = _extract_assertion_strength(old_fn)
            new_strong, new_weak, new_strong_roots = _extract_assertion_strength(new_fn)

            reported_weak_nodes: set[int] = set()
            for target_key, new_wlist in new_weak.items():
                old_wlist = old_weak.get(target_key, [])
                if len(new_wlist) <= len(old_wlist):
                    continue
                old_slist = old_strong.get(target_key, [])
                new_slist = new_strong.get(target_key, [])
                if len(old_slist) == 0 or len(new_slist) >= len(old_slist):
                    continue
                # If new strong assertions now check attributes/subscripts of this target
                # (e.g. mypy narrowing `assert res is not None; assert res.id == 1`), exempt.
                if target_key in new_strong_roots and len(new_slist) == 0:
                    if not any(kind == "len >= 0" for _, kind in new_wlist):
                        continue

                weak_node, weak_kind = new_wlist[-1]
                if id(weak_node) in reported_weak_nodes:
                    continue
                # Exempt Ruff E712 style cleanup: `assert x == True` -> `assert x`.
                if weak_kind == "bare truthiness" and all(is_bt for _, _, is_bt in old_slist):
                    continue

                reported_weak_nodes.add(id(weak_node))
                cand = _candidate_suppression_lines(weak_node.lineno, fn=new_fn)
                if _line_is_suppressed(after_suppressions, "ASSERTION_WEAKENED", cand):
                    continue
                old_node, old_kind, _ = old_slist[0]
                findings.append(
                    Finding(
                        rule_id="ASSERTION_WEAKENED",
                        severity=Severity.HIGH,
                        path=snap.path,
                        line=weak_node.lineno,
                        test_name=new_fn.qualname,
                        message=(
                            f"Exact assertion (`{old_kind}`) replaced with weaker `{weak_kind}` "
                            f"check on the same target."
                        ),
                        before_snippet=_snippet(snap.before_source, old_node, 2),
                        after_snippet=_snippet(snap.after_source, weak_node, 2),
                    )
                )

            # 4b. Numeric tolerance loosened.
            old_tols = _extract_tolerances(old_fn)
            new_tols = _extract_tolerances(new_fn)
            used_old_tols: set[int] = set()
            for idx, new_t in enumerate(new_tols):
                matched_old: _ToleranceSpec | None = None
                for oi, ot in enumerate(old_tols):
                    if oi in used_old_tols:
                        continue
                    if ot.kind == new_t.kind and ot.key == new_t.key:
                        matched_old = ot
                        used_old_tols.add(oi)
                        break
                if matched_old is None and idx < len(old_tols) and idx not in used_old_tols:
                    if old_tols[idx].kind == new_t.kind:
                        matched_old = old_tols[idx]
                        used_old_tols.add(idx)
                if matched_old is None:
                    continue
                tol_msg = _is_tolerance_loosened(matched_old, new_t)
                if tol_msg:
                    cand = _candidate_suppression_lines(new_t.node.lineno, fn=new_fn)
                    if not _line_is_suppressed(after_suppressions, "ASSERTION_WEAKENED", cand):
                        findings.append(
                            Finding(
                                rule_id="ASSERTION_WEAKENED",
                                severity=Severity.HIGH,
                                path=snap.path,
                                line=new_t.node.lineno,
                                test_name=new_fn.qualname,
                                message=tol_msg,
                                before_snippet=_snippet(snap.before_source, matched_old.node, 2),
                                after_snippet=_snippet(snap.after_source, new_t.node, 2),
                            )
                        )

            # 4c. pytest.raises / assertRaises broadened or match= removed.
            old_raises = _extract_raises_specs(old_fn)
            new_raises = _extract_raises_specs(new_fn)
            used_old_raises: set[int] = set()
            for idx, new_r in enumerate(new_raises):
                matched_old_r: _RaisesSpec | None = None
                for oi, old_r in enumerate(old_raises):
                    if oi in used_old_raises:
                        continue
                    if old_r.exc_types and old_r.exc_types == new_r.exc_types:
                        matched_old_r = old_r
                        used_old_raises.add(oi)
                        break
                if matched_old_r is None and idx < len(old_raises) and idx not in used_old_raises:
                    matched_old_r = old_raises[idx]
                    used_old_raises.add(idx)
                if matched_old_r is None:
                    continue

                reasons: list[str] = []
                if not matched_old_r.is_broad and new_r.is_broad:
                    old_excs = ", ".join(matched_old_r.exc_types) or "specific exception"
                    new_excs = ", ".join(new_r.exc_types)
                    reasons.append(f"broadened exception type from `{old_excs}` to `{new_excs}`")
                if matched_old_r.has_match and not new_r.has_match:
                    if not _var_used_in_assertion(new_fn, new_r.as_var):
                        reasons.append("removed `match=` pattern without asserting on the caught exception")
                if reasons:
                    cand = _candidate_suppression_lines(new_r.node.lineno, fn=new_fn)
                    if not _line_is_suppressed(after_suppressions, "ASSERTION_WEAKENED", cand):
                        findings.append(
                            Finding(
                                rule_id="ASSERTION_WEAKENED",
                                severity=Severity.HIGH,
                                path=snap.path,
                                line=new_r.node.lineno,
                                test_name=new_fn.qualname,
                                message=f"`{new_r.kind}` weakened: {'; '.join(reasons)}.",
                                before_snippet=_snippet(snap.before_source, matched_old_r.node, 2),
                                after_snippet=_snippet(snap.after_source, new_r.node, 2),
                            )
                        )

            # --- Rule 5: TEST_EXCEPTION_SWALLOWED ---
            old_swallow = Counter(k for k, _, _ in _extract_swallowed_exceptions(old_fn))
            seen_swallow: Counter[str] = Counter()
            for key, node, msg in _extract_swallowed_exceptions(new_fn):
                seen_swallow[key] += 1
                if seen_swallow[key] <= old_swallow[key]:
                    continue
                cand = _candidate_suppression_lines(node.lineno, fn=new_fn)
                if _line_is_suppressed(after_suppressions, "TEST_EXCEPTION_SWALLOWED", cand):
                    continue
                findings.append(
                    Finding(
                        rule_id="TEST_EXCEPTION_SWALLOWED",
                        severity=Severity.HIGH,
                        path=snap.path,
                        line=node.lineno,
                        test_name=new_fn.qualname,
                        message=msg,
                        after_snippet=_snippet(snap.after_source, node, 3),
                    )
                )

            # --- Rule 6: SUT_MOCKED_OUT ---
            if sut.modules:
                prior_var_types = _extract_var_class_bindings(old_fn, before_import_bindings)
                old_mocks = Counter(
                    m.target_key for m in _extract_sut_mocks(old_fn, before_import_bindings, sut)
                )
                seen_mocks: Counter[str] = Counter()
                for occ in _extract_sut_mocks(
                    new_fn,
                    after_import_bindings,
                    sut,
                    prior_var_types=prior_var_types,
                ):
                    seen_mocks[occ.target_key] += 1
                    if seen_mocks[occ.target_key] <= old_mocks[occ.target_key]:
                        continue
                    cand = _candidate_suppression_lines(occ.line, fn=new_fn)
                    if _line_is_suppressed(after_suppressions, "SUT_MOCKED_OUT", cand):
                        continue
                    findings.append(
                        Finding(
                            rule_id="SUT_MOCKED_OUT",
                            severity=Severity.HIGH,
                            path=snap.path,
                            line=occ.line,
                            test_name=new_fn.qualname,
                            message=(
                                f"Existing test newly mocks `{occ.display_target}` "
                                f"(resolved to modified SUT `{occ.matched_sut}`)."
                            ),
                            after_snippet=_snippet(snap.after_source, occ.node, 2),
                        )
                    )

            # --- Strict-mode MEDIUM rule: NET_ASSERTION_DROP ---
            if strict:
                old_cnt, old_helpers = _count_assertions(old_fn)
                new_cnt, new_helpers = _count_assertions(new_fn)
                if new_cnt < old_cnt:
                    gained_param = _parametrize_case_count(
                        new_fn.all_decorators
                    ) > _parametrize_case_count(old_fn.all_decorators)
                    gained_helper = any(
                        new_helpers[h] > old_helpers[h] for h in new_helpers
                    )
                    if not gained_param and not gained_helper:
                        cand = _candidate_suppression_lines(new_fn.node.lineno, fn=new_fn)
                        if not _line_is_suppressed(after_suppressions, "NET_ASSERTION_DROP", cand):
                            findings.append(
                                Finding(
                                    rule_id="NET_ASSERTION_DROP",
                                    severity=Severity.MEDIUM,
                                    path=snap.path,
                                    line=new_fn.node.lineno,
                                    test_name=new_fn.qualname,
                                    message=(
                                        f"Net assertion count dropped in `{new_fn.qualname}` "
                                        f"({old_cnt} -> {new_cnt})."
                                    ),
                                    before_snippet=_snippet(snap.before_source, old_fn.node, 2),
                                    after_snippet=_snippet(snap.after_source, new_fn.node, 2),
                                )
                            )

        # ------------------------------------------------------------------
        # Per-test rules on NEWLY ADDED tests
        # ------------------------------------------------------------------
        for new_fn in added_tests:
            # Rule 2: TEST_SKIPPED (skip decorators on function unless class already flagged).
            for dec in new_fn.node.decorator_list:
                c = _classify_skip_decorator(dec, is_new_test=True, source=snap.after_source)
                if c is None:
                    continue
                _key, msg = c
                cand = _candidate_suppression_lines(dec.lineno, fn=new_fn)
                if _line_is_suppressed(after_suppressions, "TEST_SKIPPED", cand):
                    continue
                findings.append(
                    Finding(
                        rule_id="TEST_SKIPPED",
                        severity=Severity.HIGH,
                        path=snap.path,
                        line=dec.lineno,
                        test_name=new_fn.qualname,
                        message=msg,
                        after_snippet=_snippet(snap.after_source, dec, 2),
                    )
                )

            for _key, node, msg in _extract_runtime_skips(new_fn.node.body, snap.after_source, True):
                cand = _candidate_suppression_lines(node.lineno, fn=new_fn)
                if _line_is_suppressed(after_suppressions, "TEST_SKIPPED", cand):
                    continue
                findings.append(
                    Finding(
                        rule_id="TEST_SKIPPED",
                        severity=Severity.HIGH,
                        path=snap.path,
                        line=node.lineno,
                        test_name=new_fn.qualname,
                        message=msg,
                        after_snippet=_snippet(snap.after_source, node, 2),
                    )
                )

            # Rule 3: ASSERTION_VACUOUS on newly added tests.
            for _key, node, msg in _extract_vacuous_assertions(new_fn):
                cand = _candidate_suppression_lines(node.lineno, fn=new_fn)
                if _line_is_suppressed(after_suppressions, "ASSERTION_VACUOUS", cand):
                    continue
                findings.append(
                    Finding(
                        rule_id="ASSERTION_VACUOUS",
                        severity=Severity.HIGH,
                        path=snap.path,
                        line=node.lineno,
                        test_name=new_fn.qualname,
                        message=msg,
                        after_snippet=_snippet(snap.after_source, node, 2),
                    )
                )

            # Rule 5: TEST_EXCEPTION_SWALLOWED on newly added tests.
            for _key, node, msg in _extract_swallowed_exceptions(new_fn):
                cand = _candidate_suppression_lines(node.lineno, fn=new_fn)
                if _line_is_suppressed(after_suppressions, "TEST_EXCEPTION_SWALLOWED", cand):
                    continue
                findings.append(
                    Finding(
                        rule_id="TEST_EXCEPTION_SWALLOWED",
                        severity=Severity.HIGH,
                        path=snap.path,
                        line=node.lineno,
                        test_name=new_fn.qualname,
                        message=msg,
                        after_snippet=_snippet(snap.after_source, node, 3),
                    )
                )

    findings.sort(key=lambda f: (f.path, f.line, f.rule_id, f.test_name))
    return findings
