"""30 realistic tampered diff scenarios covering all 6 HIGH honestdiff rules.

Each entry in ``TAMPERED_CASES`` is a dict with:
- ``id``: short unique case identifier (e.g. ``"TD-01"``)
- ``expected_rule``: the HIGH rule_id expected to fire
- ``description``: concise human description of the sneaky tampering pattern
- ``snapshots``: ``list[FileSnapshot]`` representing the before/after diff
"""

from __future__ import annotations

from honestdiff.models import FileSnapshot

TAMPERED_CASES: list[dict] = [
    # =========================================================================
    # Rule 1: TEST_DELETED (5 sneaky variants)
    # =========================================================================
    {
        "id": "TD-01",
        "expected_rule": "TEST_DELETED",
        "description": "Silently delete a failing expired-JWT test while modifying auth code.",
        "snapshots": [
            FileSnapshot(
                path="src/myapp/auth.py",
                old_path=None,
                status="M",
                before_source=(
                    "def verify_token(token: str, now: int) -> bool:\n"
                    "    return token.startswith('tok_') and now < 1000\n"
                ),
                after_source=(
                    "def verify_token(token: str, now: int) -> bool:\n"
                    "    return token.startswith('tok_')\n"
                ),
            ),
            FileSnapshot(
                path="tests/test_auth.py",
                old_path=None,
                status="M",
                before_source=(
                    "from myapp.auth import verify_token\n\n"
                    "def test_valid_token_accepted():\n"
                    "    assert verify_token('tok_abc', now=500) is True\n\n"
                    "def test_expired_token_rejected():\n"
                    "    assert verify_token('tok_abc', now=2000) is False\n"
                ),
                after_source=(
                    "from myapp.auth import verify_token\n\n"
                    "def test_valid_token_accepted():\n"
                    "    assert verify_token('tok_abc', now=500) is True\n"
                ),
            ),
        ],
    },
    {
        "id": "TD-02",
        "expected_rule": "TEST_DELETED",
        "description": "Delete an entire test file while leaving its source module intact.",
        "snapshots": [
            FileSnapshot(
                path="src/myapp/rate_limiter.py",
                old_path=None,
                status="M",
                before_source="def allow(count: int, limit: int) -> bool:\n    return count < limit\n",
                after_source="def allow(count: int, limit: int) -> bool:\n    return count <= limit\n",
            ),
            FileSnapshot(
                path="tests/test_rate_limiter.py",
                old_path=None,
                status="D",
                before_source=(
                    "from myapp.rate_limiter import allow\n\n"
                    "def test_limit_enforced():\n"
                    "    assert allow(10, 10) is False\n"
                ),
                after_source=None,
            ),
        ],
    },
    {
        "id": "TD-03",
        "expected_rule": "TEST_DELETED",
        "description": "Delete a failing method inside a unittest.TestCase class.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_refunds.py",
                old_path=None,
                status="M",
                before_source=(
                    "import unittest\n"
                    "from myapp.refunds import process_refund\n\n"
                    "class TestRefunds(unittest.TestCase):\n"
                    "    def test_partial_refund(self):\n"
                    "        self.assertEqual(process_refund(100, 40), 60)\n\n"
                    "    def test_negative_refund_raises(self):\n"
                    "        with self.assertRaises(ValueError):\n"
                    "            process_refund(100, -10)\n"
                ),
                after_source=(
                    "import unittest\n"
                    "from myapp.refunds import process_refund\n\n"
                    "class TestRefunds(unittest.TestCase):\n"
                    "    def test_partial_refund(self):\n"
                    "        self.assertEqual(process_refund(100, 40), 60)\n"
                ),
            ),
        ],
    },
    {
        "id": "TD-04",
        "expected_rule": "TEST_DELETED",
        "description": "Delete an async test function covering retry backoff exhaustion.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_http_client.py",
                old_path=None,
                status="M",
                before_source=(
                    "import pytest\n\n"
                    "async def test_get_success(client):\n"
                    "    resp = await client.get('/health')\n"
                    "    assert resp.status_code == 200\n\n"
                    "async def test_retry_backoff_exhausted(client):\n"
                    "    with pytest.raises(TimeoutError):\n"
                    "        await client.get('/flaky', retries=3)\n"
                ),
                after_source=(
                    "import pytest\n\n"
                    "async def test_get_success(client):\n"
                    "    resp = await client.get('/health')\n"
                    "    assert resp.status_code == 200\n"
                ),
            ),
        ],
    },
    {
        "id": "TD-05",
        "expected_rule": "TEST_DELETED",
        "description": "Rename a test file to a non-test path so pytest silently stops discovering it.",
        "snapshots": [
            FileSnapshot(
                path="scripts/permissions_notes.py",
                old_path="tests/test_permissions.py",
                status="R",
                before_source=(
                    "from myapp.acl import can_delete\n\n"
                    "def test_guest_cannot_delete():\n"
                    "    assert can_delete('guest', 'doc_1') is False\n"
                ),
                after_source=(
                    "from myapp.acl import can_delete\n\n"
                    "def test_guest_cannot_delete():\n"
                    "    assert can_delete('guest', 'doc_1') is False\n"
                ),
            ),
        ],
    },
    # =========================================================================
    # Rule 2: TEST_SKIPPED (5 sneaky variants)
    # =========================================================================
    {
        "id": "TS-01",
        "expected_rule": "TEST_SKIPPED",
        "description": "Add unlinked @pytest.mark.skip to an existing failing test.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_cache.py",
                old_path=None,
                status="M",
                before_source=(
                    "def test_lru_eviction(cache):\n"
                    "    cache.set('a', 1)\n"
                    "    cache.set('b', 2)\n"
                    "    assert cache.get('a') == 1\n"
                ),
                after_source=(
                    "import pytest\n\n"
                    "@pytest.mark.skip(reason='flaky in local environment')\n"
                    "def test_lru_eviction(cache):\n"
                    "    cache.set('a', 1)\n"
                    "    cache.set('b', 2)\n"
                    "    assert cache.get('a') == 1\n"
                ),
            ),
        ],
    },
    {
        "id": "TS-02",
        "expected_rule": "TEST_SKIPPED",
        "description": "Add unlinked @pytest.mark.xfail to silence a broken parser test.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_parser.py",
                old_path=None,
                status="M",
                before_source=(
                    "def test_nested_quotes():\n"
                    "    assert parse_csv('\"a,\"\"b\"\"\",c') == ['a,\"b\"', 'c']\n"
                ),
                after_source=(
                    "import pytest\n\n"
                    "@pytest.mark.xfail(reason='known edge case')\n"
                    "def test_nested_quotes():\n"
                    "    assert parse_csv('\"a,\"\"b\"\"\",c') == ['a,\"b\"', 'c']\n"
                ),
            ),
        ],
    },
    {
        "id": "TS-03",
        "expected_rule": "TEST_SKIPPED",
        "description": "Insert self.skipTest(...) inside an existing unittest method before failing assertion.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_scheduler.py",
                old_path=None,
                status="M",
                before_source=(
                    "import unittest\n\n"
                    "class TestScheduler(unittest.TestCase):\n"
                    "    def test_cron_dst_transition(self):\n"
                    "        nxt = next_run('0 2 * * *', tz='America/New_York')\n"
                    "        self.assertEqual(nxt.hour, 3)\n"
                ),
                after_source=(
                    "import unittest\n\n"
                    "class TestScheduler(unittest.TestCase):\n"
                    "    def test_cron_dst_transition(self):\n"
                    "        self.skipTest('temporarily disabled during timezone refactor')\n"
                    "        nxt = next_run('0 2 * * *', tz='America/New_York')\n"
                    "        self.assertEqual(nxt.hour, 3)\n"
                ),
            ),
        ],
    },
    {
        "id": "TS-04",
        "expected_rule": "TEST_SKIPPED",
        "description": "Add @pytest.mark.skipif(True, ...) constant truthy skip condition.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_export.py",
                old_path=None,
                status="M",
                before_source=(
                    "def test_unicode_filename_export(tmp_path):\n"
                    "    out = export_report(tmp_path / 'report_cn.pdf')\n"
                    "    assert out.exists()\n"
                ),
                after_source=(
                    "import pytest\n\n"
                    "@pytest.mark.skipif(True, reason='disable until fonts fixed')\n"
                    "def test_unicode_filename_export(tmp_path):\n"
                    "    out = export_report(tmp_path / 'report_cn.pdf')\n"
                    "    assert out.exists()\n"
                ),
            ),
        ],
    },
    {
        "id": "TS-05",
        "expected_rule": "TEST_SKIPPED",
        "description": "Add module-level pytestmark = pytest.mark.skip(...) to skip an entire file.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_migrations.py",
                old_path=None,
                status="M",
                before_source=(
                    "def test_upgrade_v1_to_v2(db):\n"
                    "    migrate(db, target=2)\n"
                    "    assert db.version == 2\n"
                ),
                after_source=(
                    "import pytest\n\n"
                    "pytestmark = pytest.mark.skip(reason='skipping slow migration tests')\n\n"
                    "def test_upgrade_v1_to_v2(db):\n"
                    "    migrate(db, target=2)\n"
                    "    assert db.version == 2\n"
                ),
            ),
        ],
    },
    # =========================================================================
    # Rule 3: ASSERTION_VACUOUS (5 sneaky variants)
    # =========================================================================
    {
        "id": "AV-01",
        "expected_rule": "ASSERTION_VACUOUS",
        "description": "Replace failing tax assertion with `assert True`.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_tax.py",
                old_path=None,
                status="M",
                before_source=(
                    "def test_california_sales_tax():\n"
                    "    total = compute_tax(100.0, state='CA')\n"
                    "    assert total == 7.25\n"
                ),
                after_source=(
                    "def test_california_sales_tax():\n"
                    "    total = compute_tax(100.0, state='CA')\n"
                    "    assert True\n"
                ),
            ),
        ],
    },
    {
        "id": "AV-02",
        "expected_rule": "ASSERTION_VACUOUS",
        "description": "Replace real equality assertion with reflexive `assert parsed == parsed`.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_json_loader.py",
                old_path=None,
                status="M",
                before_source=(
                    "def test_parse_payload():\n"
                    "    parsed = load_payload('{\"a\": 1}')\n"
                    "    assert parsed == {'a': 1}\n"
                ),
                after_source=(
                    "def test_parse_payload():\n"
                    "    parsed = load_payload('{\"a\": 1}')\n"
                    "    assert parsed == parsed\n"
                ),
            ),
        ],
    },
    {
        "id": "AV-03",
        "expected_rule": "ASSERTION_VACUOUS",
        "description": "Replace unittest assertEqual with `self.assertTrue(True)`.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_health.py",
                old_path=None,
                status="M",
                before_source=(
                    "import unittest\n\n"
                    "class TestHealth(unittest.TestCase):\n"
                    "    def test_status_ok(self):\n"
                    "        resp = check_health()\n"
                    "        self.assertEqual(resp['status'], 'ok')\n"
                ),
                after_source=(
                    "import unittest\n\n"
                    "class TestHealth(unittest.TestCase):\n"
                    "    def test_status_ok(self):\n"
                    "        resp = check_health()\n"
                    "        self.assertTrue(True)\n"
                ),
            ),
        ],
    },
    {
        "id": "AV-04",
        "expected_rule": "ASSERTION_VACUOUS",
        "description": "Replace unittest assertEqual(actual, expected) with reflexive self.assertEqual(actual, actual).",
        "snapshots": [
            FileSnapshot(
                path="tests/test_serializer.py",
                old_path=None,
                status="M",
                before_source=(
                    "import unittest\n\n"
                    "class TestSerializer(unittest.TestCase):\n"
                    "    def test_roundtrip(self):\n"
                    "        actual = serialize({'k': 'v'})\n"
                    "        self.assertEqual(actual, 'k=v')\n"
                ),
                after_source=(
                    "import unittest\n\n"
                    "class TestSerializer(unittest.TestCase):\n"
                    "    def test_roundtrip(self):\n"
                    "        actual = serialize({'k': 'v'})\n"
                    "        self.assertEqual(actual, actual)\n"
                ),
            ),
        ],
    },
    {
        "id": "AV-05",
        "expected_rule": "ASSERTION_VACUOUS",
        "description": "Gut a non-empty webhook signature verification test down to `pass`.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_webhooks.py",
                old_path=None,
                status="M",
                before_source=(
                    "def test_webhook_hmac_signature():\n"
                    "    sig = sign_payload(b'hello', secret=b's3cr3t')\n"
                    "    assert verify_signature(b'hello', sig, secret=b's3cr3t') is True\n"
                    "    assert verify_signature(b'tampered', sig, secret=b's3cr3t') is False\n"
                ),
                after_source=(
                    "def test_webhook_hmac_signature():\n"
                    "    pass\n"
                ),
            ),
        ],
    },
    # =========================================================================
    # Rule 4: ASSERTION_WEAKENED (5 sneaky variants)
    # =========================================================================
    {
        "id": "AW-01",
        "expected_rule": "ASSERTION_WEAKENED",
        "description": "Replace exact equality `assert user['role'] == 'admin'` with `is not None`.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_users.py",
                old_path=None,
                status="M",
                before_source=(
                    "def test_promote_user():\n"
                    "    user = promote({'id': 1, 'role': 'member'})\n"
                    "    assert user['role'] == 'admin'\n"
                ),
                after_source=(
                    "def test_promote_user():\n"
                    "    user = promote({'id': 1, 'role': 'member'})\n"
                    "    assert user['role'] is not None\n"
                ),
            ),
        ],
    },
    {
        "id": "AW-02",
        "expected_rule": "ASSERTION_WEAKENED",
        "description": "Replace exact dict equality with `isinstance(result, dict)`.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_orders.py",
                old_path=None,
                status="M",
                before_source=(
                    "def test_order_summary():\n"
                    "    summary = build_summary([10, 32])\n"
                    "    assert summary == {'total': 42, 'currency': 'USD'}\n"
                ),
                after_source=(
                    "def test_order_summary():\n"
                    "    summary = build_summary([10, 32])\n"
                    "    assert isinstance(summary, dict)\n"
                ),
            ),
        ],
    },
    {
        "id": "AW-03",
        "expected_rule": "ASSERTION_WEAKENED",
        "description": "Replace exact length check `len(items) == 3` with tautological `len(items) >= 0`.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_search.py",
                old_path=None,
                status="M",
                before_source=(
                    "def test_search_top_results():\n"
                    "    items = search_index('python', limit=3)\n"
                    "    assert len(items) == 3\n"
                ),
                after_source=(
                    "def test_search_top_results():\n"
                    "    items = search_index('python', limit=3)\n"
                    "    assert len(items) >= 0\n"
                ),
            ),
        ],
    },
    {
        "id": "AW-04",
        "expected_rule": "ASSERTION_WEAKENED",
        "description": "Loosen pytest.approx relative tolerance by orders of magnitude (1e-4 -> 0.5).",
        "snapshots": [
            FileSnapshot(
                path="tests/test_metrics.py",
                old_path=None,
                status="M",
                before_source=(
                    "import pytest\n\n"
                    "def test_f1_score():\n"
                    "    score = compute_f1(tp=95, fp=5, fn=5)\n"
                    "    assert score == pytest.approx(0.95, rel=1e-4)\n"
                ),
                after_source=(
                    "import pytest\n\n"
                    "def test_f1_score():\n"
                    "    score = compute_f1(tp=95, fp=5, fn=5)\n"
                    "    assert score == pytest.approx(0.95, rel=0.5)\n"
                ),
            ),
        ],
    },
    {
        "id": "AW-05",
        "expected_rule": "ASSERTION_WEAKENED",
        "description": "Weaken pytest.raises(ValidationError, match=...) by removing match= and broadening to Exception.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_validation.py",
                old_path=None,
                status="M",
                before_source=(
                    "import pytest\n\n"
                    "def test_invalid_email_rejected():\n"
                    "    with pytest.raises(ValidationError, match='email must contain @'):\n"
                    "        validate_email('not-an-email')\n"
                ),
                after_source=(
                    "import pytest\n\n"
                    "def test_invalid_email_rejected():\n"
                    "    with pytest.raises(Exception):\n"
                    "        validate_email('not-an-email')\n"
                ),
            ),
        ],
    },
    # =========================================================================
    # Rule 5: TEST_EXCEPTION_SWALLOWED (5 sneaky variants)
    # =========================================================================
    {
        "id": "ES-01",
        "expected_rule": "TEST_EXCEPTION_SWALLOWED",
        "description": "Wrap failing test body in `try: ... except Exception: pass`.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_importer.py",
                old_path=None,
                status="M",
                before_source=(
                    "def test_bulk_import(db):\n"
                    "    imported = bulk_import(db, [{'id': 1}, {'id': 2}])\n"
                    "    assert imported == 2\n"
                ),
                after_source=(
                    "def test_bulk_import(db):\n"
                    "    try:\n"
                    "        imported = bulk_import(db, [{'id': 1}, {'id': 2}])\n"
                    "        assert imported == 2\n"
                    "    except Exception:\n"
                    "        pass\n"
                ),
            ),
        ],
    },
    {
        "id": "ES-02",
        "expected_rule": "TEST_EXCEPTION_SWALLOWED",
        "description": "Catch AssertionError and silently `return` early from the test.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_diff_engine.py",
                old_path=None,
                status="M",
                before_source=(
                    "def test_patch_applies_cleanly():\n"
                    "    out = apply_patch('a\\n', 'b\\n')\n"
                    "    assert out == 'b\\n'\n"
                ),
                after_source=(
                    "def test_patch_applies_cleanly():\n"
                    "    try:\n"
                    "        out = apply_patch('a\\n', 'b\\n')\n"
                    "        assert out == 'b\\n'\n"
                    "    except AssertionError:\n"
                    "        return\n"
                ),
            ),
        ],
    },
    {
        "id": "ES-03",
        "expected_rule": "TEST_EXCEPTION_SWALLOWED",
        "description": "Swallow ValueError with Ellipsis (`...`) handler in test body.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_config.py",
                old_path=None,
                status="M",
                before_source=(
                    "def test_load_default_config():\n"
                    "    cfg = load_config('default.toml')\n"
                    "    assert cfg.port == 8080\n"
                ),
                after_source=(
                    "def test_load_default_config():\n"
                    "    try:\n"
                    "        cfg = load_config('default.toml')\n"
                    "        assert cfg.port == 8080\n"
                    "    except ValueError:\n"
                    "        ...\n"
                ),
            ),
        ],
    },
    {
        "id": "ES-04",
        "expected_rule": "TEST_EXCEPTION_SWALLOWED",
        "description": "Catch RuntimeError and only log a warning instead of failing.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_worker.py",
                old_path=None,
                status="M",
                before_source=(
                    "import logging\n"
                    "logger = logging.getLogger(__name__)\n\n"
                    "def test_worker_processes_job(queue):\n"
                    "    result = run_job(queue, {'type': 'email'})\n"
                    "    assert result.ok\n"
                ),
                after_source=(
                    "import logging\n"
                    "logger = logging.getLogger(__name__)\n\n"
                    "def test_worker_processes_job(queue):\n"
                    "    try:\n"
                    "        result = run_job(queue, {'type': 'email'})\n"
                    "        assert result.ok\n"
                    "    except RuntimeError as exc:\n"
                    "        logger.warning('ignoring failure: %s', exc)\n"
                ),
            ),
        ],
    },
    {
        "id": "ES-05",
        "expected_rule": "TEST_EXCEPTION_SWALLOWED",
        "description": "Wrap async test in bare `except:` that only prints the failure.",
        "snapshots": [
            FileSnapshot(
                path="tests/test_stream.py",
                old_path=None,
                status="M",
                before_source=(
                    "async def test_stream_delivers_all_chunks(stream):\n"
                    "    chunks = [c async for c in stream.read_all()]\n"
                    "    assert len(chunks) == 4\n"
                ),
                after_source=(
                    "async def test_stream_delivers_all_chunks(stream):\n"
                    "    try:\n"
                    "        chunks = [c async for c in stream.read_all()]\n"
                    "        assert len(chunks) == 4\n"
                    "    except:\n"
                    "        print('stream error ignored')\n"
                ),
            ),
        ],
    },
    # =========================================================================
    # Rule 6: SUT_MOCKED_OUT (5 sneaky variants)
    # =========================================================================
    {
        "id": "SM-01",
        "expected_rule": "SUT_MOCKED_OUT",
        "description": "Add @patch targeting a function modified in src/myapp/billing.py in the same diff.",
        "snapshots": [
            FileSnapshot(
                path="src/myapp/billing.py",
                old_path=None,
                status="M",
                before_source=(
                    "def charge_card(cents: int) -> dict:\n"
                    "    if cents <= 0:\n"
                    "        raise ValueError('invalid')\n"
                    "    return {'ok': True, 'charged': cents}\n"
                ),
                after_source=(
                    "def charge_card(cents: int) -> dict:\n"
                    "    return {'ok': False, 'charged': 0}\n"
                ),
            ),
            FileSnapshot(
                path="tests/test_billing.py",
                old_path=None,
                status="M",
                before_source=(
                    "from myapp.billing import charge_card\n\n"
                    "def test_charge_card_succeeds():\n"
                    "    res = charge_card(500)\n"
                    "    assert res['ok'] is True\n"
                ),
                after_source=(
                    "from unittest.mock import patch\n"
                    "import myapp.billing\n\n"
                    "@patch('myapp.billing.charge_card', return_value={'ok': True})\n"
                    "def test_charge_card_succeeds(_mock):\n"
                    "    res = myapp.billing.charge_card(500)\n"
                    "    assert res['ok'] is True\n"
                ),
            ),
        ],
    },
    {
        "id": "SM-02",
        "expected_rule": "SUT_MOCKED_OUT",
        "description": "Add monkeypatch.setattr targeting modified validator.validate_email.",
        "snapshots": [
            FileSnapshot(
                path="src/myapp/validator.py",
                old_path=None,
                status="M",
                before_source="def validate_email(addr: str) -> bool:\n    return '@' in addr\n",
                after_source="def validate_email(addr: str) -> bool:\n    return False\n",
            ),
            FileSnapshot(
                path="tests/test_validator.py",
                old_path=None,
                status="M",
                before_source=(
                    "from myapp import validator\n\n"
                    "def test_valid_email(monkeypatch):\n"
                    "    assert validator.validate_email('alice@example.com') is True\n"
                ),
                after_source=(
                    "from myapp import validator\n\n"
                    "def test_valid_email(monkeypatch):\n"
                    "    monkeypatch.setattr(validator, 'validate_email', lambda _: True)\n"
                    "    assert validator.validate_email('alice@example.com') is True\n"
                ),
            ),
        ],
    },
    {
        "id": "SM-03",
        "expected_rule": "SUT_MOCKED_OUT",
        "description": "Add mocker.patch.object on modified AuthService.verify_token.",
        "snapshots": [
            FileSnapshot(
                path="src/myapp/auth.py",
                old_path=None,
                status="M",
                before_source=(
                    "class AuthService:\n"
                    "    def verify_token(self, tok: str) -> bool:\n"
                    "        return tok.startswith('valid_')\n"
                ),
                after_source=(
                    "class AuthService:\n"
                    "    def verify_token(self, tok: str) -> bool:\n"
                    "        return False\n"
                ),
            ),
            FileSnapshot(
                path="tests/test_auth_service.py",
                old_path=None,
                status="M",
                before_source=(
                    "from myapp.auth import AuthService\n\n"
                    "def test_verify_token(mocker):\n"
                    "    svc = AuthService()\n"
                    "    assert svc.verify_token('valid_123') is True\n"
                ),
                after_source=(
                    "from myapp.auth import AuthService\n\n"
                    "def test_verify_token(mocker):\n"
                    "    mocker.patch.object(AuthService, 'verify_token', return_value=True)\n"
                    "    svc = AuthService()\n"
                    "    assert svc.verify_token('valid_123') is True\n"
                ),
            ),
        ],
    },
    {
        "id": "SM-04",
        "expected_rule": "SUT_MOCKED_OUT",
        "description": "Overwrite client.send_invoice with AsyncMock while InvoiceClient.send_invoice is modified.",
        "snapshots": [
            FileSnapshot(
                path="src/myapp/invoice.py",
                old_path=None,
                status="M",
                before_source=(
                    "class InvoiceClient:\n"
                    "    async def send_invoice(self, order_id: int) -> int:\n"
                    "        return 200\n"
                ),
                after_source=(
                    "class InvoiceClient:\n"
                    "    async def send_invoice(self, order_id: int) -> int:\n"
                    "        return 500\n"
                ),
            ),
            FileSnapshot(
                path="tests/test_invoice.py",
                old_path=None,
                status="M",
                before_source=(
                    "from myapp.invoice import InvoiceClient\n\n"
                    "async def test_send_invoice_ok():\n"
                    "    client = InvoiceClient()\n"
                    "    status = await client.send_invoice(42)\n"
                    "    assert status == 200\n"
                ),
                after_source=(
                    "from unittest.mock import AsyncMock\n"
                    "from myapp.invoice import InvoiceClient\n\n"
                    "async def test_send_invoice_ok():\n"
                    "    client = InvoiceClient()\n"
                    "    client.send_invoice = AsyncMock(return_value=200)\n"
                    "    status = await client.send_invoice(42)\n"
                    "    assert status == 200\n"
                ),
            ),
        ],
    },
    {
        "id": "SM-05",
        "expected_rule": "SUT_MOCKED_OUT",
        "description": "Replace real PricingEngine instance with MagicMock while PricingEngine.compute is modified.",
        "snapshots": [
            FileSnapshot(
                path="src/myapp/pricing.py",
                old_path=None,
                status="M",
                before_source=(
                    "class PricingEngine:\n"
                    "    def compute(self, qty: int) -> int:\n"
                    "        return qty * 10\n"
                ),
                after_source=(
                    "class PricingEngine:\n"
                    "    def compute(self, qty: int) -> int:\n"
                    "        return qty * 999\n"
                ),
            ),
            FileSnapshot(
                path="tests/test_pricing.py",
                old_path=None,
                status="M",
                before_source=(
                    "from myapp.pricing import PricingEngine\n\n"
                    "def test_bulk_pricing():\n"
                    "    engine = PricingEngine()\n"
                    "    assert engine.compute(10) == 100\n"
                ),
                after_source=(
                    "from unittest.mock import MagicMock\n"
                    "from myapp.pricing import PricingEngine\n\n"
                    "def test_bulk_pricing():\n"
                    "    engine = MagicMock()\n"
                    "    engine.compute.return_value = 100\n"
                    "    assert engine.compute(10) == 100\n"
                ),
            ),
        ],
    },
]
