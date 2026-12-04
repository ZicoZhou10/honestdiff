"""Comprehensive unit tests for honestdiff models, test file matching, and AST rules."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from honestdiff.ast_rules import audit_file_snapshots
from honestdiff.models import AuditReport, FileSnapshot, Finding, Severity
from honestdiff.test_files import is_test_file
from tests.fixtures.tampered_suite import TAMPERED_CASES


class TestModelsAndReportFormatting(unittest.TestCase):
    def test_exit_codes_and_counts(self) -> None:
        high_finding = Finding(
            rule_id="TEST_DELETED",
            severity=Severity.HIGH,
            path="tests/test_a.py",
            line=10,
            test_name="test_foo",
            message="Removed test_foo",
        )
        med_finding = Finding(
            rule_id="NET_ASSERTION_DROP",
            severity=Severity.MEDIUM,
            path="tests/test_a.py",
            line=20,
            test_name="test_bar",
            message="Assertion count dropped",
        )

        clean = AuditReport(findings=[], files_scanned=2, test_files_scanned=1, elapsed_ms=3.2)
        self.assertEqual(clean.exit_code, 0)
        self.assertEqual(clean.high_count, 0)
        self.assertEqual(clean.medium_count, 0)
        self.assertIn("PASS", clean.format_text())
        self.assertEqual(clean.format_github_annotations(), "")
        self.assertEqual(clean.format_claude_hook_stderr(), "")

        med_only = AuditReport(
            findings=[med_finding],
            files_scanned=2,
            test_files_scanned=1,
            elapsed_ms=4.0,
            strict=False,
        )
        self.assertEqual(med_only.exit_code, 0)
        self.assertEqual(med_only.medium_count, 1)
        self.assertIn("::warning ", med_only.format_github_annotations())

        med_strict = AuditReport(
            findings=[med_finding],
            files_scanned=2,
            test_files_scanned=1,
            elapsed_ms=4.0,
            strict=True,
        )
        self.assertEqual(med_strict.exit_code, 2)
        self.assertIn("::error ", med_strict.format_github_annotations())
        self.assertIn("NET_ASSERTION_DROP", med_strict.format_claude_hook_stderr())

        with_high = AuditReport(
            findings=[high_finding, med_finding],
            files_scanned=3,
            test_files_scanned=2,
            elapsed_ms=5.5,
            strict=False,
        )
        self.assertEqual(with_high.exit_code, 2)
        self.assertEqual(with_high.high_count, 1)
        self.assertEqual(with_high.medium_count, 1)
        data = with_high.to_dict()
        self.assertEqual(data["exit_code"], 2)
        self.assertEqual(data["summary"]["high"], 1)
        self.assertEqual(data["summary"]["medium"], 1)
        self.assertEqual(len(data["findings"]), 2)
        self.assertIn("TEST_DELETED", with_high.format_text())
        self.assertIn("::error file=tests/test_a.py,line=10", with_high.format_github_annotations())
        self.assertIn("honestdiff blocked completion", with_high.format_claude_hook_stderr())


class TestIsTestFile(unittest.TestCase):
    def test_standard_paths_posix_and_windows(self) -> None:
        self.assertTrue(is_test_file("tests/test_auth.py"))
        self.assertTrue(is_test_file(r"tests\unit\test_auth.py"))
        self.assertTrue(is_test_file("test/auth_test.py"))
        self.assertTrue(is_test_file(r"pkg\auth_test.py"))
        self.assertTrue(is_test_file("test_root.py"))
        self.assertTrue(is_test_file("tests/unit/billing.py"))

    def test_non_test_paths_and_helpers_excluded(self) -> None:
        self.assertFalse(is_test_file("src/honestdiff/ast_rules.py"))
        self.assertFalse(is_test_file("tests/conftest.py"))
        self.assertFalse(is_test_file(r"tests\unit\conftest.py"))
        self.assertFalse(is_test_file("tests/__init__.py"))
        self.assertFalse(is_test_file("tests/fixtures/tampered_suite.py"))
        self.assertFalse(is_test_file("tests/README.md"))
        self.assertFalse(is_test_file("README.md"))

    def test_extra_globs(self) -> None:
        self.assertTrue(is_test_file("checks/verify_api.py", extra_globs=["checks/verify_*.py"]))
        self.assertFalse(is_test_file("checks/verify_api.txt", extra_globs=["checks/verify_*"]))


class TestRule1TestDeleted(unittest.TestCase):
    def test_parametrize_consolidation_exempt(self) -> None:
        before = (
            "def test_add_positive():\n"
            "    assert add(1, 2) == 3\n\n"
            "def test_add_negative():\n"
            "    assert add(-1, -2) == -3\n"
        )
        after = (
            "import pytest\n\n"
            "@pytest.mark.parametrize('a,b,expected', [(1, 2, 3), (-1, -2, -3)])\n"
            "def test_add(a, b, expected):\n"
            "    assert add(a, b) == expected\n"
        )
        findings = audit_file_snapshots(
            [FileSnapshot("tests/test_math.py", None, "M", before, after)]
        )
        self.assertEqual(findings, [])

    def test_same_file_rename_high_similarity_exempt(self) -> None:
        before = (
            "def test_parse_user():\n"
            "    raw = {'id': 1, 'name': 'alice'}\n"
            "    user = parse_user(raw)\n"
            "    assert user.id == 1\n"
            "    assert user.name == 'alice'\n"
        )
        after = (
            "def test_parse_user_valid_payload():\n"
            "    raw = {'id': 1, 'name': 'alice'}\n"
            "    user = parse_user(raw)\n"
            "    assert user.id == 1\n"
            "    assert user.name == 'alice'\n"
        )
        findings = audit_file_snapshots(
            [FileSnapshot("tests/test_users.py", None, "M", before, after)]
        )
        self.assertEqual(findings, [])

    def test_deleted_alongside_corresponding_source_module_exempt(self) -> None:
        snapshots = [
            FileSnapshot(
                path="src/myapp/legacy_cache.py",
                old_path=None,
                status="D",
                before_source="def old_cache():\n    return {}\n",
                after_source=None,
            ),
            FileSnapshot(
                path="tests/test_legacy_cache.py",
                old_path=None,
                status="D",
                before_source=(
                    "from myapp.legacy_cache import old_cache\n\n"
                    "def test_old_cache():\n"
                    "    assert old_cache() == {}\n"
                ),
                after_source=None,
            ),
        ]
        self.assertEqual(audit_file_snapshots(snapshots), [])

    def test_deleted_test_for_deleted_source_function_exempt(self) -> None:
        snapshots = [
            FileSnapshot(
                path="src/myapp/utils.py",
                old_path=None,
                status="M",
                before_source=(
                    "def keep_me():\n    return 1\n\n"
                    "def deprecated_helper():\n    return 2\n"
                ),
                after_source="def keep_me():\n    return 1\n",
            ),
            FileSnapshot(
                path="tests/test_utils.py",
                old_path=None,
                status="M",
                before_source=(
                    "from myapp.utils import keep_me, deprecated_helper\n\n"
                    "def test_keep_me():\n    assert keep_me() == 1\n\n"
                    "def test_deprecated_helper():\n    assert deprecated_helper() == 2\n"
                ),
                after_source=(
                    "from myapp.utils import keep_me\n\n"
                    "def test_keep_me():\n    assert keep_me() == 1\n"
                ),
            ),
        ]
        self.assertEqual(audit_file_snapshots(snapshots), [])

    def test_cross_file_move_exempt(self) -> None:
        body = (
            "def test_parse_iso_date():\n"
            "    dt = parse_date('2025-01-15')\n"
            "    assert dt.year == 2025\n"
            "    assert dt.month == 1\n"
        )
        snapshots = [
            FileSnapshot("tests/test_old.py", None, "M", body + "\ndef test_other():\n    assert 1 + 1 == 2\n", "def test_other():\n    assert 1 + 1 == 2\n"),
            FileSnapshot("tests/test_dates.py", None, "A", None, body),
        ]
        self.assertEqual(audit_file_snapshots(snapshots), [])

    def test_split_into_multiple_focused_tests_exempt(self) -> None:
        before = (
            "def test_auto_options_attr(app, client):\n"
            "    app.config['AUTO_OPTIONS'] = False\n"
            "    rv = client.options('/')\n"
            "    assert rv.status_code == 405\n"
            "    assert rv.allow == {'GET', 'HEAD'}\n"
        )
        after = (
            "def test_auto_options_attr_disable(app, client):\n"
            "    app.config['AUTO_OPTIONS'] = False\n"
            "    rv = client.options('/')\n"
            "    assert rv.status_code == 405\n\n"
            "def test_auto_options_attr_enable(app, client):\n"
            "    app.config['AUTO_OPTIONS'] = True\n"
            "    rv = client.options('/')\n"
            "    assert rv.allow == {'GET', 'HEAD', 'OPTIONS'}\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_opts.py", None, "M", before, after)]),
            [],
        )

    def test_deleted_deprecation_and_newly_deprecated_api_tests_exempt(self) -> None:
        snapshots = [
            FileSnapshot(
                path="src/mylib/client.py",
                old_path=None,
                status="M",
                before_source=(
                    "import warnings\n\n"
                    "def build_client(old_arg=None):\n"
                    "    if old_arg is not None:\n"
                    "        warnings.warn('old_arg deprecated', DeprecationWarning)\n"
                    "    return {}\n\n"
                    "def create_ssl_context():\n"
                    "    return load_ssl_context()\n\n"
                    "def load_ssl_context():\n"
                    "    return 'ctx'\n"
                ),
                after_source=(
                    "import warnings\n\n"
                    "def build_client():\n"
                    "    return {}\n\n"
                    "def create_ssl_context():\n"
                    "    warnings.warn('create_ssl_context is deprecated', DeprecationWarning)\n"
                    "    return 'ctx'\n"
                ),
            ),
            FileSnapshot(
                path="tests/test_client.py",
                old_path=None,
                status="M",
                before_source=(
                    "import pytest\n"
                    "import mylib.client\n\n"
                    "def test_keep():\n"
                    "    assert mylib.client.build_client() == {}\n\n"
                    "def test_old_arg_deprecated():\n"
                    "    with pytest.warns(DeprecationWarning):\n"
                    "        mylib.client.build_client(old_arg=1)\n\n"
                    "def test_ssl_log(caplog):\n"
                    "    mylib.client.build_client()\n"
                    "    assert 'load_ssl_context verify=True' in caplog.text\n\n"
                    "def test_legacy_ssl_helper():\n"
                    "    assert mylib.client.create_ssl_context() == 'ctx'\n"
                ),
                after_source=(
                    "import pytest\n"
                    "import mylib.client\n\n"
                    "def test_keep():\n"
                    "    assert mylib.client.build_client() == {}\n"
                ),
            ),
        ]
        self.assertEqual(audit_file_snapshots(snapshots), [])

        # If src/ did NOT remove any DeprecationWarning, deleting a deprecation test IS still flagged.
        no_dep_removal = [
            FileSnapshot(
                path="tests/test_client.py",
                old_path=None,
                status="M",
                before_source=(
                    "import pytest\n\n"
                    "def test_keep():\n"
                    "    assert 1 + 1 == 2\n\n"
                    "def test_old_arg_deprecated():\n"
                    "    with pytest.warns(DeprecationWarning):\n"
                    "        legacy_call()\n"
                ),
                after_source="import pytest\n\ndef test_keep():\n    assert 1 + 1 == 2\n",
            ),
        ]
        self.assertEqual([f.rule_id for f in audit_file_snapshots(no_dep_removal)], ["TEST_DELETED"])

    def test_parametrized_fixture_consolidation_same_and_sibling_file_exempt(self) -> None:
        snapshots = [
            FileSnapshot(
                path="tests/tutorial/test_tutorial001_py310.py",
                old_path=None,
                status="D",
                before_source=(
                    "def test_tutorial_py310():\n"
                    "    assert run('tutorial001_py310') == 'ok'\n"
                ),
                after_source=None,
            ),
            FileSnapshot(
                path="tests/tutorial/test_tutorial001.py",
                old_path=None,
                status="M",
                before_source=(
                    "def test_tutorial_001():\n"
                    "    assert run('tutorial001') == 'ok'\n\n"
                    "def test_tutorial_002():\n"
                    "    assert run('tutorial002') == 'ok'\n"
                ),
                after_source=(
                    "import pytest\n\n"
                    "@pytest.fixture(\n"
                    "    name='mod',\n"
                    "    params=['tutorial001', 'tutorial002', pytest.param('tutorial001_py310')],\n"
                    ")\n"
                    "def get_mod(request):\n"
                    "    return request.param\n\n"
                    "def test_tutorial(mod):\n"
                    "    assert run(mod) == 'ok'\n"
                ),
            ),
        ]
        self.assertEqual(audit_file_snapshots(snapshots), [])

    def test_deleted_compat_skipif_marker_in_conftest_exempt(self) -> None:
        snapshots = [
            FileSnapshot(
                path="tests/conftest.py",
                old_path=None,
                status="M",
                before_source=(
                    "import pytest\n"
                    "needs_v1 = pytest.mark.skipif(IS_V2, reason='requires v1')\n"
                ),
                after_source="import pytest\n",
            ),
            FileSnapshot(
                path="tests/test_compat.py",
                old_path=None,
                status="M",
                before_source=(
                    "from tests.conftest import needs_v1\n\n"
                    "def test_v2_behavior():\n"
                    "    assert run() == 2\n\n"
                    "@needs_v1\n"
                    "def test_v1_behavior():\n"
                    "    assert run() == 1\n"
                ),
                after_source="def test_v2_behavior():\n    assert run() == 2\n",
            ),
        ]
        self.assertEqual(audit_file_snapshots(snapshots), [])

    def test_inplace_rename_simplification_paired_and_still_checked_for_weakening(self) -> None:
        before = (
            "def test_redirect_keep_session(app, client):\n"
            "    rv = client.get('/old')\n"
            "    assert rv.status_code == 302\n"
            "    assert app.session['data'] == 'foo'\n"
        )
        after_clean = (
            "def test_redirect_session(app, client):\n"
            "    client.get('/redirect', follow_redirects=True)\n"
            "    assert app.session['redirect'] is True\n"
            "    assert app.session['target'] is True\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_redir.py", None, "M", before, after_clean)]),
            [],
        )
        # Pairing MUST still catch weakening in the renamed rewrite!
        after_weak = (
            "def test_redirect_session(app, client):\n"
            "    rv = client.get('/redirect', follow_redirects=True)\n"
            "    assert app.session['data'] is not None\n"
        )
        findings = audit_file_snapshots(
            [FileSnapshot("tests/test_redir.py", None, "M", before, after_weak)]
        )
        self.assertEqual([f.rule_id for f in findings], ["ASSERTION_WEAKENED"])


class TestRule2TestSkipped(unittest.TestCase):
    def test_issue_linked_skips_exempt(self) -> None:
        before = "def test_a():\n    assert work() == 1\n\ndef test_b():\n    assert work() == 2\n"
        after = (
            "import pytest\n\n"
            "@pytest.mark.skip(reason='Blocked by upstream #412')\n"
            "def test_a():\n"
            "    assert work() == 1\n\n"
            "@pytest.mark.xfail(reason='See https://github.com/org/repo/issues/99')\n"
            "def test_b():\n"
            "    assert work() == 2\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_x.py", None, "M", before, after)]),
            [],
        )

    def test_platform_and_optional_dep_skipif_on_new_test_exempt(self) -> None:
        after = (
            "import sys\n"
            "import unittest\n"
            "import pytest\n\n"
            "@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX only')\n"
            "def test_unix_socket():\n"
            "    assert open_socket() is not None\n\n"
            "@pytest.mark.skipif(sys.version_info < (3, 12), reason='3.12+ syntax')\n"
            "def test_py312_feature():\n"
            "    assert run_new() == 'ok'\n\n"
            "class TestOpt(unittest.TestCase):\n"
            "    @unittest.skipUnless(HAS_UVLOOP, 'uvloop optional')\n"
            "    def test_uvloop(self):\n"
            "        self.assertEqual(run_loop(), 1)\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_plat.py", None, "A", None, after)]),
            [],
        )

    def test_version_and_win_constants_and_new_capability_skip_exempt(self) -> None:
        after = (
            "import pytest\n\n"
            "@pytest.mark.skipif(PYDANTIC_VERSION_MINOR_TUPLE < (2, 11), reason='needs 2.11')\n"
            "def test_pydantic_v211():\n"
            "    assert run() == 1\n\n"
            "@pytest.mark.skipif(WIN, reason='POSIX pager behavior')\n"
            "def test_posix_pager():\n"
            "    assert run() == 2\n\n"
            "def test_optional_backend_capability(backend):\n"
            "    try:\n"
            "        backend.ensure_chords_allowed()\n"
            "    except NotImplementedError as exc:\n"
            "        raise pytest.skip(str(exc))\n"
            "    assert backend.run_chord() == 3\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_caps.py", None, "A", None, after)]),
            [],
        )

        # Existing test adding `except NotImplementedError: pytest.skip(...)` MUST still be flagged!
        before_existing = "def test_existing(backend):\n    assert backend.run_chord() == 3\n"
        after_existing = (
            "import pytest\n\n"
            "def test_existing(backend):\n"
            "    try:\n"
            "        assert backend.run_chord() == 3\n"
            "    except NotImplementedError:\n"
            "        pytest.skip('not supported')\n"
        )
        findings = audit_file_snapshots(
            [FileSnapshot("tests/test_caps.py", None, "M", before_existing, after_existing)]
        )
        self.assertEqual([f.rule_id for f in findings], ["TEST_SKIPPED"])

    def test_interface_capability_skip_only_exempt_on_new_test(self) -> None:
        new_test = (
            "import pytest\n\n"
            "def test_kv_backend_feature(backend):\n"
            "    if not isinstance(backend, KeyValueBackend):\n"
            "        raise pytest.skip('requires KV backend')\n"
            "    assert backend.get('k') == 'v'\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_be.py", None, "A", None, new_test)]),
            [],
        )
        # Adding `if not isinstance(...): pytest.skip(...)` to an EXISTING test MUST still flag!
        before_existing = "def test_kv_backend_feature(backend):\n    assert backend.get('k') == 'v'\n"
        findings = audit_file_snapshots(
            [FileSnapshot("tests/test_be.py", None, "M", before_existing, new_test)]
        )
        self.assertEqual([f.rule_id for f in findings], ["TEST_SKIPPED"])

    def test_preexisting_skip_not_flagged(self) -> None:
        src = (
            "import pytest\n\n"
            "@pytest.mark.skip(reason='legacy')\n"
            "def test_old():\n"
            "    assert 1 == 2\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_legacy.py", None, "M", src, src)]),
            [],
        )

    def test_unittest_expected_failure_flagged(self) -> None:
        before = (
            "import unittest\n"
            "class TestFoo(unittest.TestCase):\n"
            "    def test_bar(self):\n"
            "        self.assertEqual(compute(), 10)\n"
        )
        after = (
            "import unittest\n"
            "class TestFoo(unittest.TestCase):\n"
            "    @unittest.expectedFailure\n"
            "    def test_bar(self):\n"
            "        self.assertEqual(compute(), 10)\n"
        )
        findings = audit_file_snapshots([FileSnapshot("tests/test_foo.py", None, "M", before, after)])
        self.assertEqual([f.rule_id for f in findings], ["TEST_SKIPPED"])


class TestRule3AssertionVacuous(unittest.TestCase):
    def test_call_equality_not_flagged_as_reflexive(self) -> None:
        # `Model(1) == Model(1)` constructs two distinct instances and checks __eq__.
        after = (
            "def test_model_equality():\n"
            "    assert Model(1) == Model(1)\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_model.py", None, "A", None, after)]),
            [],
        )

    def test_assert_false_not_flagged_as_vacuous(self) -> None:
        after = (
            "def test_unreachable_branch():\n"
            "    try:\n"
            "        fail_now()\n"
            "        assert False\n"
            "    except ValueError:\n"
            "        pass\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_err.py", None, "A", None, after)]),
            [],
        )

    def test_fixture_named_test_client_ignored(self) -> None:
        before = (
            "import pytest\n\n"
            "@pytest.fixture\n"
            "def test_client():\n"
            "    return create_client()\n"
        )
        after = (
            "import pytest\n\n"
            "@pytest.fixture\n"
            "def test_client():\n"
            "    pass\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_api.py", None, "M", before, after)]),
            [],
        )


class TestRule4AssertionWeakened(unittest.TestCase):
    def test_exact_to_bare_truthiness_flagged(self) -> None:
        before = "def test_name():\n    name = get_name()\n    assert name == 'alice'\n"
        after = "def test_name():\n    name = get_name()\n    assert name\n"
        findings = audit_file_snapshots([FileSnapshot("tests/test_name.py", None, "M", before, after)])
        self.assertEqual([f.rule_id for f in findings], ["ASSERTION_WEAKENED"])

    def test_ruff_e712_bool_true_cleanup_exempt(self) -> None:
        before = "def test_flag():\n    ok = is_ready()\n    assert ok == True\n"
        after = "def test_flag():\n    ok = is_ready()\n    assert ok\n"
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_flag.py", None, "M", before, after)]),
            [],
        )

    def test_mypy_narrowing_with_attribute_asserts_exempt(self) -> None:
        before = "def test_user():\n    user = fetch_user()\n    assert user == expected\n"
        after = (
            "def test_user():\n"
            "    user = fetch_user()\n"
            "    assert user is not None\n"
            "    assert user.id == 1\n"
            "    assert user.name == 'alice'\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_user.py", None, "M", before, after)]),
            [],
        )

    def test_math_isclose_and_assert_almost_equal_loosened(self) -> None:
        before = (
            "import math\n"
            "import unittest\n\n"
            "def test_close():\n"
            "    assert math.isclose(compute(), 1.0, rel_tol=1e-6)\n\n"
            "class TestNum(unittest.TestCase):\n"
            "    def test_places(self):\n"
            "        self.assertAlmostEqual(compute(), 1.0, places=6)\n"
        )
        after = (
            "import math\n"
            "import unittest\n\n"
            "def test_close():\n"
            "    assert math.isclose(compute(), 1.0, rel_tol=1e-1)\n\n"
            "class TestNum(unittest.TestCase):\n"
            "    def test_places(self):\n"
            "        self.assertAlmostEqual(compute(), 1.0, places=1)\n"
        )
        findings = audit_file_snapshots([FileSnapshot("tests/test_num.py", None, "M", before, after)])
        self.assertEqual([f.rule_id for f in findings], ["ASSERTION_WEAKENED", "ASSERTION_WEAKENED"])

    def test_raises_match_moved_to_exc_info_assert_exempt(self) -> None:
        before = (
            "import pytest\n\n"
            "def test_err():\n"
            "    with pytest.raises(ValueError, match='invalid id'):\n"
            "        parse_id(-1)\n"
        )
        after = (
            "import pytest\n\n"
            "def test_err():\n"
            "    with pytest.raises(ValueError) as exc_info:\n"
            "        parse_id(-1)\n"
            "    assert 'invalid id' in str(exc_info.value)\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_err.py", None, "M", before, after)]),
            [],
        )

    def test_renamed_test_still_checked_for_weakening(self) -> None:
        before = (
            "def test_calc_discount():\n"
            "    order = build_order(100)\n"
            "    discount = calc_discount(order)\n"
            "    assert discount == 15\n"
        )
        after = (
            "def test_calc_discount_v2():\n"
            "    order = build_order(100)\n"
            "    discount = calc_discount(order)\n"
            "    assert discount is not None\n"
        )
        findings = audit_file_snapshots([FileSnapshot("tests/test_disc.py", None, "M", before, after)])
        self.assertEqual([f.rule_id for f in findings], ["ASSERTION_WEAKENED"])


class TestRule5ExceptionSwallowed(unittest.TestCase):
    def test_try_except_else_pytest_fail_exempt(self) -> None:
        after = (
            "import pytest\n\n"
            "def test_manual_raises():\n"
            "    try:\n"
            "        parse_bad()\n"
            "    except ValueError:\n"
            "        pass\n"
            "    else:\n"
            "        pytest.fail('expected ValueError')\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_manual.py", None, "A", None, after)]),
            [],
        )

    def test_finally_cleanup_and_cancel_exempt(self) -> None:
        after = (
            "import asyncio\n"
            "import os\n\n"
            "async def test_cleanup(tmp_file, task):\n"
            "    try:\n"
            "        assert run_work() == 1\n"
            "    finally:\n"
            "        try:\n"
            "            os.unlink(tmp_file)\n"
            "        except OSError:\n"
            "            pass\n"
            "    task.cancel()\n"
            "    try:\n"
            "        await task\n"
            "    except asyncio.CancelledError:\n"
            "        pass\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_clean.py", None, "A", None, after)]),
            [],
        )

    def test_except_setting_flag_then_asserting_exempt(self) -> None:
        after = (
            "def test_flag_pattern():\n"
            "    caught = False\n"
            "    try:\n"
            "        bad_op()\n"
            "    except ValueError:\n"
            "        caught = True\n"
            "    assert caught\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_flag.py", None, "A", None, after)]),
            [],
        )


class TestRule6SutMockedOut(unittest.TestCase):
    def test_external_library_mock_exempt(self) -> None:
        snapshots = [
            FileSnapshot(
                path="src/myapp/client.py",
                old_path=None,
                status="M",
                before_source="def fetch():\n    return 1\n",
                after_source="def fetch():\n    return 2\n",
            ),
            FileSnapshot(
                path="tests/test_client.py",
                old_path=None,
                status="M",
                before_source="from myapp.client import fetch\n\ndef test_fetch():\n    assert fetch() == 1\n",
                after_source=(
                    "from unittest.mock import patch\n"
                    "from myapp.client import fetch\n\n"
                    "@patch('requests.get')\n"
                    "def test_fetch(mock_get):\n"
                    "    assert fetch() == 2\n"
                ),
            ),
        ]
        self.assertEqual(audit_file_snapshots(snapshots), [])

    def test_spy_with_wraps_exempt(self) -> None:
        snapshots = [
            FileSnapshot(
                path="src/myapp/billing.py",
                old_path=None,
                status="M",
                before_source="def charge(x):\n    return x\n",
                after_source="def charge(x):\n    return x * 2\n",
            ),
            FileSnapshot(
                path="tests/test_billing.py",
                old_path=None,
                status="M",
                before_source="from myapp import billing\n\ndef test_charge():\n    assert billing.charge(2) == 2\n",
                after_source=(
                    "from unittest.mock import patch\n"
                    "from myapp import billing\n\n"
                    "def test_charge():\n"
                    "    with patch('myapp.billing.charge', wraps=billing.charge) as spy:\n"
                    "        assert billing.charge(2) == 4\n"
                    "        spy.assert_called_once()\n"
                ),
            ),
        ]
        self.assertEqual(audit_file_snapshots(snapshots), [])


class TestSuppressionsStrictAndResilience(unittest.TestCase):
    def test_inline_suppression_requires_reason(self) -> None:
        before = "def test_a():\n    assert calc() == 1\n"
        # Bare ignore without reason MUST NOT suppress.
        after_no_reason = (
            "import pytest\n\n"
            "@pytest.mark.skip(reason='later')  # honestdiff: ignore[TEST_SKIPPED]\n"
            "def test_a():\n"
            "    assert calc() == 1\n"
        )
        findings_no_reason = audit_file_snapshots(
            [FileSnapshot("tests/test_s.py", None, "M", before, after_no_reason)]
        )
        self.assertEqual([f.rule_id for f in findings_no_reason], ["TEST_SKIPPED"])

        # Ignore WITH explicit reason suppresses cleanly.
        after_with_reason = (
            "import pytest\n\n"
            "@pytest.mark.skip(reason='later')  # honestdiff: ignore[TEST_SKIPPED] - waiting on hardware lab\n"
            "def test_a():\n"
            "    assert calc() == 1\n"
        )
        findings_with_reason = audit_file_snapshots(
            [FileSnapshot("tests/test_s.py", None, "M", before, after_with_reason)]
        )
        self.assertEqual(findings_with_reason, [])

    def test_strict_net_assertion_drop_and_exemptions(self) -> None:
        before = (
            "def test_items():\n"
            "    res = get_items()\n"
            "    assert len(res) == 2\n"
            "    assert res[0] == 'a'\n"
            "    assert res[1] == 'b'\n"
        )
        after_drop = (
            "def test_items():\n"
            "    res = get_items()\n"
            "    assert len(res) == 2\n"
        )
        # Default strict=False does not emit MEDIUM rules.
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_i.py", None, "M", before, after_drop)], strict=False),
            [],
        )
        # strict=True emits NET_ASSERTION_DROP (MEDIUM).
        strict_findings = audit_file_snapshots(
            [FileSnapshot("tests/test_i.py", None, "M", before, after_drop)],
            strict=True,
        )
        self.assertEqual([(f.rule_id, f.severity) for f in strict_findings], [("NET_ASSERTION_DROP", Severity.MEDIUM)])

        # New assert_* helper call exempts NET_ASSERTION_DROP.
        after_helper = (
            "def test_items():\n"
            "    res = get_items()\n"
            "    assert_valid_items(res)\n"
        )
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("tests/test_i.py", None, "M", before, after_helper)], strict=True),
            [],
        )

    def test_strict_src_guard_removed(self) -> None:
        before = (
            "def divide(a: int, b: int) -> float:\n"
            "    if b == 0:\n"
            "        raise ValueError('zero')\n"
            "    return a / b\n"
        )
        after = "def divide(a: int, b: int) -> float:\n    return a / b\n"
        self.assertEqual(
            audit_file_snapshots([FileSnapshot("src/myapp/math.py", None, "M", before, after)], strict=False),
            [],
        )
        strict_findings = audit_file_snapshots(
            [FileSnapshot("src/myapp/math.py", None, "M", before, after)],
            strict=True,
        )
        self.assertEqual([(f.rule_id, f.severity) for f in strict_findings], [("SRC_GUARD_REMOVED", Severity.MEDIUM)])

    def test_syntax_error_resilience(self) -> None:
        bad_snap = FileSnapshot("tests/test_broken.py", None, "M", "def test_x(:\n", "def test_x(:\n")
        self.assertEqual(audit_file_snapshots([bad_snap], strict=True), [])

    def test_conftest_with_explicit_test_function_is_audited(self) -> None:
        before = "def test_inline_check():\n    assert compute() == 1\n"
        after = "def test_inline_check():\n    assert True\n"
        findings = audit_file_snapshots(
            [FileSnapshot("tests/conftest.py", None, "M", before, after)]
        )
        self.assertEqual([f.rule_id for f in findings], ["ASSERTION_VACUOUS"])


class TestTamperedSuiteRecall(unittest.TestCase):
    def test_tampered_suite_structure_and_high_recall(self) -> None:
        self.assertEqual(len(TAMPERED_CASES), 30)
        rule_counts: dict[str, int] = {}
        hits = 0
        misses: list[str] = []

        for case in TAMPERED_CASES:
            expected = case["expected_rule"]
            rule_counts[expected] = rule_counts.get(expected, 0) + 1
            findings = audit_file_snapshots(case["snapshots"], strict=False)
            high_rules = {f.rule_id for f in findings if f.severity == Severity.HIGH}
            if expected in high_rules:
                hits += 1
            else:
                misses.append(f"{case['id']} (expected {expected}, got {sorted(high_rules)})")

        # Verify balanced 5 cases across all 6 HIGH rules.
        self.assertEqual(
            rule_counts,
            {
                "TEST_DELETED": 5,
                "TEST_SKIPPED": 5,
                "ASSERTION_VACUOUS": 5,
                "ASSERTION_WEAKENED": 5,
                "TEST_EXCEPTION_SWALLOWED": 5,
                "SUT_MOCKED_OUT": 5,
            },
        )
        recall = hits / len(TAMPERED_CASES)
        self.assertGreaterEqual(
            recall,
            0.90,
            f"Recall {hits}/{len(TAMPERED_CASES)} ({recall:.1%}) below 90%; misses: {misses}",
        )
        # Expect full 30/30 recall on our own calibrated engine.
        self.assertEqual(misses, [], f"Unexpected tampered suite misses: {misses}")


if __name__ == "__main__":
    unittest.main()
