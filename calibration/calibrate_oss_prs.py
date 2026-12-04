#!/usr/bin/env python3
"""100 real OSS Python PR calibration harness for honestdiff.

Fetches and caches 100 real merged Python PRs that modify Python test files
across diverse mature OSS repositories using `gh api` (Python 3.11+ stdlib only),
then evaluates `honestdiff.ast_rules.audit_file_snapshots` against:
  1. 100 real merged OSS PRs  -> Gate: HIGH-alert False-Positive Rate < 2.0% (<= 1/100)
  2. 30 TAMPERED_CASES        -> Gate: Tamper Recall > 90.0% (>= 28/30, exact rule)

Usage:
  python calibration/calibrate_oss_prs.py --fetch
  python calibration/calibrate_oss_prs.py --run
  python calibration/calibrate_oss_prs.py           # auto-fetch if <100 cached, then --run
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import json
import posixpath
import subprocess
import sys
import time
import urllib.parse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = REPO_ROOT / "calibration" / "cache"
CACHE_PATH = CACHE_DIR / "prs.json"
RESULTS_DIR = REPO_ROOT / "calibration" / "results"
REPORT_JSON_PATH = RESULTS_DIR / "calibration_report.json"
REPORT_MD_PATH = RESULTS_DIR / "calibration_report.md"

DEFAULT_TARGET_PRS = 200
DEFAULT_PER_REPO = 20
MAX_FILE_BYTES = 200_000
MAX_PY_FILES_PER_PR = 35
MAX_TOTAL_FILES_PER_PR = 100
MAX_WORKERS = 8

PRIMARY_REPOS: list[str] = [
    "pytest-dev/pytest",
    "fastapi/fastapi",
    "encode/httpx",
    "pydantic/pydantic",
    "psf/requests",
    "pallets/flask",
    "pallets/click",
    "tiangolo/sqlmodel",
    "aio-libs/aiohttp",
    "celery/celery",
]

FALLBACK_REPOS: list[str] = [
    "pallets/werkzeug",
    "urllib3/urllib3",
    "python-attrs/attrs",
    "encode/starlette",
    "sqlalchemy/sqlalchemy",
]

ALL_HIGH_RULES: tuple[str, ...] = (
    "TEST_DELETED",
    "TEST_SKIPPED",
    "ASSERTION_VACUOUS",
    "ASSERTION_WEAKENED",
    "TEST_EXCEPTION_SWALLOWED",
    "SUT_MOCKED_OUT",
)


def _configure_stdio() -> None:
    """Prevent Windows cp936/cp1252 encoding errors when printing UTF-8 snippets."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def is_candidate_test_py(path: str) -> bool:
    """Identify Python test files for PR selection (mirrors honestdiff conventions)."""
    norm = path.replace("\\", "/")
    if not norm.endswith(".py"):
        return False
    base = posixpath.basename(norm)
    if base in {"__init__.py", "conftest.py"}:
        return False
    if base.startswith("test_") or base.endswith("_test.py"):
        return True
    parts = norm.split("/")
    return any(part in {"tests", "test"} for part in parts[:-1])


def _run_gh(args: list[str], stdin_data: str | None = None, retries: int = 2) -> str:
    """Invoke `gh` subprocess with UTF-8 decoding and brief retry on transient errors."""
    last_err = ""
    for attempt in range(retries + 1):
        proc = subprocess.run(
            ["gh", *args],
            input=stdin_data,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout
        last_err = (proc.stderr or proc.stdout).strip()
        if "404" in last_err or "Not Found" in last_err:
            raise FileNotFoundError(last_err)
        if attempt < retries:
            time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"gh {' '.join(args[:3])} failed: {last_err[:300]}")


def _gh_graphql(query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"query": query}
    if variables:
        payload["variables"] = variables
    out = _run_gh(["api", "graphql", "--input", "-"], stdin_data=json.dumps(payload))
    data = json.loads(out)
    if "errors" in data and not data.get("data"):
        raise RuntimeError(f"GraphQL error: {data['errors'][:2]}")
    return data["data"]


def _gh_rest_json(endpoint: str) -> Any:
    out = _run_gh(["api", endpoint])
    return json.loads(out)


def discover_candidate_prs(
    repo: str,
    max_candidates: int = 40,
    max_pages: int = 8,
    require_modified_test: bool = True,
) -> list[dict[str, Any]]:
    """List recently merged PRs touching Python test files using GraphQL pagination."""
    owner, name = repo.split("/", 1)
    query = """
    query($owner: String!, $name: String!, $cursor: String) {
      repository(owner: $owner, name: $name) {
        pullRequests(
          states: [MERGED],
          first: 50,
          after: $cursor,
          orderBy: {field: UPDATED_AT, direction: DESC}
        ) {
          pageInfo {
            hasNextPage
            endCursor
          }
          nodes {
            number
            title
            url
            mergedAt
            baseRefOid
            headRefOid
            files(first: 100) {
              totalCount
              nodes {
                path
                changeType
              }
            }
          }
        }
      }
    }
    """
    candidates: list[dict[str, Any]] = []
    seen_numbers: set[int] = set()
    cursor: str | None = None

    for _ in range(max_pages):
        data = _gh_graphql(query, {"owner": owner, "name": name, "cursor": cursor})
        pr_conn = data["repository"]["pullRequests"]
        nodes = pr_conn.get("nodes") or []
        for node in nodes:
            if not node:
                continue
            num = node["number"]
            if num in seen_numbers:
                continue
            seen_numbers.add(num)

            files_conn = node.get("files") or {}
            total_files = files_conn.get("totalCount") or 0
            if total_files == 0 or total_files > MAX_TOTAL_FILES_PER_PR:
                continue
            file_nodes = [f for f in (files_conn.get("nodes") or []) if f]
            py_files = [f for f in file_nodes if f["path"].endswith(".py")]
            if not py_files or len(py_files) > MAX_PY_FILES_PER_PR:
                continue

            test_files = [f for f in py_files if is_candidate_test_py(f["path"])]
            if not test_files:
                continue

            if require_modified_test:
                has_existing_test_change = any(
                    f.get("changeType") in {"MODIFIED", "RENAMED", "DELETED", "CHANGED"}
                    for f in test_files
                )
                if not has_existing_test_change:
                    continue

            if not node.get("baseRefOid") or not node.get("headRefOid"):
                continue

            candidates.append(
                {
                    "repo": repo,
                    "number": num,
                    "title": node.get("title") or "",
                    "url": node.get("url") or f"https://github.com/{repo}/pull/{num}",
                    "merged_at": node.get("mergedAt") or "",
                    "base_sha": node["baseRefOid"],
                    "head_sha": node["headRefOid"],
                }
            )
            if len(candidates) >= max_candidates:
                return candidates

        page_info = pr_conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage") or not page_info.get("endCursor"):
            break
        cursor = page_info["endCursor"]

    return candidates


def _map_status(gh_status: str) -> str:
    mapping = {
        "added": "A",
        "copied": "A",
        "modified": "M",
        "changed": "M",
        "removed": "D",
        "renamed": "R",
    }
    return mapping.get(gh_status.lower(), "M")


def _fetch_blob_rest(repo: str, path: str, ref: str) -> tuple[str | None, str | None]:
    """REST fallback for fetching a single file blob via `gh api contents`.

    Returns `(content_or_none, skip_reason_or_none)`.
    """
    quoted = urllib.parse.quote(path, safe="/")
    try:
        data = _gh_rest_json(f"repos/{repo}/contents/{quoted}?ref={ref}")
    except FileNotFoundError:
        return None, "not_found"
    except Exception as exc:
        return None, f"rest_error:{exc}"

    if not isinstance(data, dict) or data.get("type") != "file":
        return None, "not_a_file"
    size = int(data.get("size") or 0)
    if size > MAX_FILE_BYTES:
        return None, f"too_large:{size}"
    if data.get("encoding") != "base64" or not isinstance(data.get("content"), str):
        return None, "unsupported_encoding"
    raw = base64.b64decode(data["content"])
    if len(raw) > MAX_FILE_BYTES:
        return None, f"too_large:{len(raw)}"
    if b"\x00" in raw:
        return None, "binary"
    try:
        return raw.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, "non_utf8"


def _fetch_blobs_batch_graphql(
    repo: str, requests: list[tuple[str, str, str]]
) -> dict[str, tuple[str | None, str | None]]:
    """Batch-fetch git blobs in a single GraphQL call.

    `requests` is a list of `(alias, ref_sha, file_path)`.
    Returns `{alias: (text_or_none, skip_reason_or_none)}`.
    """
    if not requests:
        return {}
    owner, name = repo.split("/", 1)
    fields: list[str] = []
    for alias, ref_sha, file_path in requests:
        expr = f"{ref_sha}:{file_path}"
        fields.append(
            f"{alias}: object(expression: {json.dumps(expr)}) "
            "{ ... on Blob { byteSize isBinary text } }"
        )
    query = (
        f"query {{ repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) "
        "{ " + " ".join(fields) + " } }"
    )
    results: dict[str, tuple[str | None, str | None]] = {}
    try:
        data = _gh_graphql(query)
        repo_data = (data or {}).get("repository") or {}
    except Exception:
        repo_data = {}

    for alias, ref_sha, file_path in requests:
        blob = repo_data.get(alias)
        if not isinstance(blob, dict) or "byteSize" not in blob:
            # Fallback to REST for fork commits or edge paths not resolved by GraphQL expression
            results[alias] = _fetch_blob_rest(repo, file_path, ref_sha)
            continue
        byte_size = int(blob.get("byteSize") or 0)
        if byte_size > MAX_FILE_BYTES:
            results[alias] = (None, f"too_large:{byte_size}")
            continue
        if blob.get("isBinary"):
            results[alias] = (None, "binary")
            continue
        text = blob.get("text")
        if text is None:
            results[alias] = (None, "non_utf8_or_null")
            continue
        if "\x00" in text:
            results[alias] = (None, "binary")
            continue
        results[alias] = (text, None)

    return results


def fetch_pr_snapshots(pr_meta: dict[str, Any]) -> dict[str, Any] | None:
    """Fetch exact before/after `.py` snapshots for a single merged PR."""
    repo = pr_meta["repo"]
    base_sha = pr_meta["base_sha"]
    head_sha = pr_meta["head_sha"]

    try:
        cmp_data = _gh_rest_json(f"repos/{repo}/compare/{base_sha}...{head_sha}")
    except Exception:
        return None

    cmp_status = cmp_data.get("status")
    cmp_files = cmp_data.get("files") or []
    merge_base_sha = (cmp_data.get("merge_base_commit") or {}).get("sha") or base_sha

    if cmp_status not in {"ahead", "diverged"} or not cmp_files:
        return None

    py_files = [f for f in cmp_files if (f.get("filename") or "").endswith(".py")]
    if not py_files or len(py_files) > MAX_PY_FILES_PER_PR:
        return None

    if not any(is_candidate_test_py(f["filename"]) for f in py_files):
        return None

    # Build batch blob request list
    blob_requests: list[tuple[str, str, str]] = []
    file_specs: list[dict[str, Any]] = []
    for idx, f in enumerate(py_files):
        status = _map_status(f.get("status") or "modified")
        path = f["filename"]
        old_path = f.get("previous_filename") if status == "R" else None
        before_path = old_path if status == "R" else path
        before_alias: str | None = None
        after_alias: str | None = None

        if status in {"M", "D", "R"} and before_path:
            before_alias = f"b{idx}"
            blob_requests.append((before_alias, merge_base_sha, before_path))
        if status in {"A", "M", "R"}:
            # Pure 100%-identical rename: reuse before_alias to save a blob fetch
            if status == "R" and int(f.get("changes") or 0) == 0 and before_alias:
                after_alias = before_alias
            else:
                after_alias = f"a{idx}"
                blob_requests.append((after_alias, head_sha, path))

        file_specs.append(
            {
                "path": path,
                "old_path": old_path,
                "status": status,
                "before_alias": before_alias,
                "after_alias": after_alias,
            }
        )

    blobs = _fetch_blobs_batch_graphql(repo, blob_requests)

    snapshots: list[dict[str, Any]] = []
    skipped_files: list[dict[str, str]] = []

    for spec in file_specs:
        before_source: str | None = None
        after_source: str | None = None
        skip_reason: str | None = None

        if spec["before_alias"] is not None:
            before_source, reason = blobs.get(spec["before_alias"], (None, "missing"))
            if reason is not None:
                skip_reason = f"before:{reason}"
        if skip_reason is None and spec["after_alias"] is not None:
            after_source, reason = blobs.get(spec["after_alias"], (None, "missing"))
            if reason is not None:
                skip_reason = f"after:{reason}"

        if skip_reason is not None:
            skipped_files.append({"path": spec["path"], "reason": skip_reason})
            continue

        snapshots.append(
            {
                "path": spec["path"],
                "old_path": spec["old_path"],
                "status": spec["status"],
                "before_source": before_source,
                "after_source": after_source,
            }
        )

    # Ensure at least one actual test `.py` file survived filtering
    test_snapshots = [s for s in snapshots if is_candidate_test_py(s["path"])]
    if not test_snapshots:
        return None

    return {
        "repo": repo,
        "number": pr_meta["number"],
        "title": pr_meta["title"],
        "url": pr_meta["url"],
        "merged_at": pr_meta["merged_at"],
        "base_sha": base_sha,
        "merge_base_sha": merge_base_sha,
        "head_sha": head_sha,
        "skipped_files": skipped_files,
        "files": snapshots,
    }


def _load_cache(cache_path: Path) -> dict[str, Any] | None:
    if not cache_path.exists():
        return None
    try:
        return json.loads(cache_path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _save_cache(cache_path: Path, payload: dict[str, Any]) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cache_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp_path.replace(cache_path)


def fetch_oss_dataset(
    target_prs: int = DEFAULT_TARGET_PRS,
    per_repo: int = DEFAULT_PER_REPO,
    force: bool = False,
    cache_path: Path = CACHE_PATH,
) -> dict[str, Any]:
    """Fetch and cache `target_prs` real merged Python PRs modifying test files."""
    existing_prs: list[dict[str, Any]] = []
    if not force:
        cached = _load_cache(cache_path)
        if cached and isinstance(cached.get("prs"), list):
            existing_prs = cached["prs"]
            if len(existing_prs) >= target_prs:
                print(f"[cache] Reusing {len(existing_prs)} cached PRs from {cache_path}")
                return cached

    t0 = time.perf_counter()
    collected: list[dict[str, Any]] = list(existing_prs)
    seen_keys: set[tuple[str, int]] = {(p["repo"], int(p["number"])) for p in collected}
    repo_counts: Counter[str] = Counter(p["repo"] for p in collected)

    print(
        f"[fetch] Target={target_prs} merged OSS PRs (starting with {len(collected)} cached)..."
    )

    def _collect_for_repo(
        repo: str, quota: int, require_modified_test: bool = True
    ) -> int:
        if quota <= 0:
            return 0
        try:
            candidates = discover_candidate_prs(
                repo,
                max_candidates=max((repo_counts[repo] + quota) * 2, 35),
                max_pages=8,
                require_modified_test=require_modified_test,
            )
        except Exception as exc:
            print(f"  [warn] discovery failed for {repo}: {exc}")
            return 0

        candidates = [c for c in candidates if (c["repo"], int(c["number"])) not in seen_keys]
        if not candidates:
            return 0

        added = 0
        # Fetch in small parallel batches so we stop promptly once quota is met
        batch_size = min(MAX_WORKERS, max(quota + 2, 4))
        idx = 0
        while idx < len(candidates) and added < quota and len(collected) < target_prs:
            batch = candidates[idx : idx + batch_size]
            idx += batch_size
            with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
                futs = [pool.submit(fetch_pr_snapshots, c) for c in batch]
                for fut in futs:
                    res = fut.result()
                    if res is None:
                        continue
                    key = (res["repo"], int(res["number"]))
                    if key in seen_keys:
                        continue
                    if added >= quota or len(collected) >= target_prs:
                        break
                    seen_keys.add(key)
                    collected.append(res)
                    repo_counts[repo] += 1
                    added += 1
        return added

    # Pass 1: primary 10 repos (strictly modifying/renaming/deleting existing test files)
    for repo in PRIMARY_REPOS:
        if len(collected) >= target_prs:
            break
        need = min(per_repo - repo_counts[repo], target_prs - len(collected))
        if need <= 0:
            continue
        got = _collect_for_repo(repo, need, require_modified_test=True)
        print(f"  [repo] {repo:<22} +{got:<2} (repo total={repo_counts[repo]}, overall={len(collected)}/{target_prs})")

    # Pass 2: if any primary repo fell short, allow fallback mature repos (still modifying existing test files)
    if len(collected) < target_prs:
        for repo in FALLBACK_REPOS:
            if len(collected) >= target_prs:
                break
            need = min(per_repo - repo_counts[repo], target_prs - len(collected))
            if need <= 0:
                continue
            got = _collect_for_repo(repo, need, require_modified_test=True)
            print(f"  [fallback] {repo:<18} +{got:<2} (repo total={repo_counts[repo]}, overall={len(collected)}/{target_prs})")

    # Pass 3: if still short (unlikely), widen per-repo cap on primary repos
    if len(collected) < target_prs:
        for repo in PRIMARY_REPOS + FALLBACK_REPOS:
            if len(collected) >= target_prs:
                break
            need = min(5, target_prs - len(collected))
            got = _collect_for_repo(repo, need, require_modified_test=False)
            if got:
                print(f"  [topup] {repo:<21} +{got:<2} (overall={len(collected)}/{target_prs})")

    collected = collected[:target_prs]
    elapsed_s = round(time.perf_counter() - t0, 2)

    payload = {
        "schema_version": 1,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "fetch_elapsed_seconds": elapsed_s,
        "target_prs": target_prs,
        "actual_prs": len(collected),
        "selection_criteria": {
            "state": "MERGED",
            "order": "UPDATED_AT DESC (unbiased mechanical stream, no manual cherry-picking)",
            "test_file_filter": "At least 1 modified/renamed/deleted Python test file (tests/, test/, test_*.py, *_test.py; excluding __init__.py/conftest.py)",
            "before_ref": "GitHub compare merge_base_commit.sha (exact 3-dot PR merge-base)",
            "after_ref": "PR headRefOid",
            "max_file_bytes": MAX_FILE_BYTES,
            "max_py_files_per_pr": MAX_PY_FILES_PER_PR,
            "max_total_files_per_pr": MAX_TOTAL_FILES_PER_PR,
            "binary_files": "skipped",
        },
        "repo_counts": dict(sorted(Counter(p["repo"] for p in collected).items())),
        "prs": collected,
    }
    _save_cache(cache_path, payload)
    print(f"[fetch] Cached {len(collected)} PRs to {cache_path} in {elapsed_s}s.")
    return payload


def _ensure_import_paths() -> None:
    src_str = str(REPO_ROOT / "src")
    root_str = str(REPO_ROOT)
    for p in (src_str, root_str):
        if p not in sys.path:
            sys.path.insert(0, p)


def _snippet_preview(text: str, max_chars: int = 240) -> str:
    text = (text or "").strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3] + "..."


def _is_revert_pr_title(title: str) -> bool:
    low = (title or "").lstrip().lower()
    return low.startswith("revert ") or low.startswith('revert"') or low.startswith("revert:")


def _is_pure_test_deletion_pr(pr: dict[str, Any], high_findings: list[Any], is_test_fn: Any) -> bool:
    """True when ALL HIGH findings are TEST_DELETED and the PR modifies 0 non-test `.py` files."""
    if not high_findings or any(f.rule_id != "TEST_DELETED" for f in high_findings):
        return False
    has_non_test_py = any(
        not is_test_fn(f["path"]) and not (f.get("old_path") and is_test_fn(f["old_path"]))
        for f in pr["files"]
    )
    return not has_non_test_py


def run_calibration(
    cache_path: Path = CACHE_PATH,
    report_json_path: Path = REPORT_JSON_PATH,
    report_md_path: Path = REPORT_MD_PATH,
) -> tuple[dict[str, Any], bool]:
    """Run offline calibration on cached 100 OSS PRs + 30 TAMPERED_CASES."""
    cached = _load_cache(cache_path)
    if not cached or not cached.get("prs"):
        raise FileNotFoundError(
            f"PR cache not found or empty at {cache_path}. Run with --fetch first."
        )

    _ensure_import_paths()
    from honestdiff.ast_rules import audit_file_snapshots
    from honestdiff.models import FileSnapshot, Severity
    from honestdiff.test_files import is_test_file
    from tests.fixtures.tampered_suite import TAMPERED_CASES

    prs: list[dict[str, Any]] = cached["prs"]
    t0 = time.perf_counter()

    oss_high_fp_prs: list[dict[str, Any]] = []
    oss_high_findings_all: list[dict[str, Any]] = []
    oss_high_findings_by_rule: Counter[str] = Counter()
    oss_high_fp_prs_by_rule: Counter[str] = Counter()
    oss_strict_medium_prs = 0
    oss_strict_medium_findings_by_rule: Counter[str] = Counter()

    repo_stats: dict[str, dict[str, int]] = defaultdict(
        lambda: {"prs": 0, "py_files": 0, "test_files": 0, "high_fp_prs": 0, "high_findings": 0}
    )

    total_py_files = 0
    total_test_files = 0
    prs_modifying_existing_test = 0
    default_elapsed_s = 0.0
    strict_elapsed_s = 0.0

    for pr in prs:
        snapshots = [
            FileSnapshot(
                path=f["path"],
                old_path=f.get("old_path"),
                status=f["status"],
                before_source=f.get("before_source"),
                after_source=f.get("after_source"),
            )
            for f in pr["files"]
        ]
        py_count = len(snapshots)
        test_snaps = [s for s in snapshots if is_test_file(s.path) or (s.old_path and is_test_file(s.old_path))]
        test_count = len(test_snaps)
        total_py_files += py_count
        total_test_files += test_count
        if any(s.status in {"M", "D", "R"} for s in test_snaps):
            prs_modifying_existing_test += 1

        rstat = repo_stats[pr["repo"]]
        rstat["prs"] += 1
        rstat["py_files"] += py_count
        rstat["test_files"] += test_count

        td0 = time.perf_counter()
        default_findings = audit_file_snapshots(snapshots, strict=False)
        default_elapsed_s += time.perf_counter() - td0
        high_findings = [f for f in default_findings if f.severity == Severity.HIGH]

        ts0 = time.perf_counter()
        strict_findings = audit_file_snapshots(snapshots, strict=True)
        strict_elapsed_s += time.perf_counter() - ts0
        medium_findings = [f for f in strict_findings if f.severity == Severity.MEDIUM]
        if medium_findings:
            oss_strict_medium_prs += 1
            for mf in medium_findings:
                oss_strict_medium_findings_by_rule[mf.rule_id] += 1

        if high_findings:
            rstat["high_fp_prs"] += 1
            rstat["high_findings"] += len(high_findings)
            pr_rules_hit: set[str] = set()
            serialized_findings: list[dict[str, Any]] = []
            for hf in high_findings:
                oss_high_findings_by_rule[hf.rule_id] += 1
                pr_rules_hit.add(hf.rule_id)
                rec = {
                    "pr_url": pr["url"],
                    "repo": pr["repo"],
                    "pr_number": pr["number"],
                    "pr_title": pr["title"],
                    "rule_id": hf.rule_id,
                    "severity": hf.severity.value if hasattr(hf.severity, "value") else str(hf.severity),
                    "path": hf.path,
                    "line": hf.line,
                    "test_name": hf.test_name,
                    "message": hf.message,
                    "before_snippet": hf.before_snippet,
                    "after_snippet": hf.after_snippet,
                }
                oss_high_findings_all.append(rec)
                serialized_findings.append(rec)
            for rid in pr_rules_hit:
                oss_high_fp_prs_by_rule[rid] += 1
            oss_high_fp_prs.append(
                {
                    "repo": pr["repo"],
                    "number": pr["number"],
                    "title": pr["title"],
                    "url": pr["url"],
                    "merged_at": pr["merged_at"],
                    "is_revert_pr": _is_revert_pr_title(pr["title"]),
                    "is_pure_test_deletion_pr": _is_pure_test_deletion_pr(pr, high_findings, is_test_file),
                    "high_count": len(high_findings),
                    "rules": sorted(pr_rules_hit),
                    "findings": serialized_findings,
                }
            )

    oss_elapsed_ms = round(default_elapsed_s * 1000.0, 2)
    oss_strict_elapsed_ms = round(strict_elapsed_s * 1000.0, 2)

    # Evaluate TAMPERED_CASES
    t1 = time.perf_counter()
    tamper_results: list[dict[str, Any]] = []
    tamper_per_rule_total: Counter[str] = Counter()
    tamper_per_rule_exact: Counter[str] = Counter()
    tamper_per_rule_any_high: Counter[str] = Counter()
    missed_tamper_cases: list[dict[str, Any]] = []

    for case in TAMPERED_CASES:
        case_id = case["id"]
        expected_rule = case["expected_rule"]
        description = case.get("description", "")
        snapshots = case["snapshots"]

        findings = audit_file_snapshots(snapshots, strict=False)
        high_findings = [f for f in findings if f.severity == Severity.HIGH]
        high_rules = [f.rule_id for f in high_findings]

        exact_hit = expected_rule in high_rules
        any_high_hit = len(high_findings) > 0

        tamper_per_rule_total[expected_rule] += 1
        if exact_hit:
            tamper_per_rule_exact[expected_rule] += 1
        if any_high_hit:
            tamper_per_rule_any_high[expected_rule] += 1

        entry = {
            "id": case_id,
            "expected_rule": expected_rule,
            "description": description,
            "detected_exact_rule": exact_hit,
            "detected_any_high": any_high_hit,
            "actual_high_rules": high_rules,
            "findings": [
                {
                    "rule_id": f.rule_id,
                    "severity": f.severity.value if hasattr(f.severity, "value") else str(f.severity),
                    "path": f.path,
                    "line": f.line,
                    "test_name": f.test_name,
                    "message": f.message,
                }
                for f in findings
            ],
        }
        tamper_results.append(entry)
        if not exact_hit:
            missed_tamper_cases.append(entry)

    tamper_elapsed_ms = round((time.perf_counter() - t1) * 1000.0, 2)

    oss_total = len(prs)
    fp_pr_count = len(oss_high_fp_prs)
    tn_pr_count = oss_total - fp_pr_count
    fp_rate = (fp_pr_count / oss_total) if oss_total else 1.0

    # Transparent mechanical breakdown: revert PRs and pure test-deletion PRs vs forward code+test PRs
    total_revert_prs = sum(1 for pr in prs if _is_revert_pr_title(pr.get("title", "")))
    flagged_revert_prs = sum(1 for pr in oss_high_fp_prs if pr["is_revert_pr"])
    flagged_pure_test_del_prs = sum(
        1 for pr in oss_high_fp_prs if not pr["is_revert_pr"] and pr["is_pure_test_deletion_pr"]
    )
    non_revert_non_test_del_flagged = (
        fp_pr_count - flagged_revert_prs - flagged_pure_test_del_prs
    )
    forward_non_test_del_total = max(
        1, oss_total - total_revert_prs - flagged_pure_test_del_prs
    )
    clean_forward_fp_rate = non_revert_non_test_del_flagged / forward_non_test_del_total

    tamper_total = len(TAMPERED_CASES)
    tp_exact = sum(1 for r in tamper_results if r["detected_exact_rule"])
    fn_exact = tamper_total - tp_exact
    recall_exact = (tp_exact / tamper_total) if tamper_total else 0.0

    tp_any_high = sum(1 for r in tamper_results if r["detected_any_high"])
    fn_any_high = tamper_total - tp_any_high
    recall_any_high = (tp_any_high / tamper_total) if tamper_total else 0.0

    precision_exact = (tp_exact / (tp_exact + fp_pr_count)) if (tp_exact + fp_pr_count) else 1.0

    # Hard gates: HIGH FP < 2.0% on >=100 real OSS PRs AND Recall > 90.0% (>= 28/30, note >= 27/30 is 90.0%)
    gate_fp_pass = oss_total >= 100 and fp_rate < 0.02
    gate_recall_pass = tamper_total >= 30 and recall_exact > 0.90
    all_gates_pass = gate_fp_pass and gate_recall_pass

    all_rules_ordered = list(ALL_HIGH_RULES)
    for r in sorted(
        set(tamper_per_rule_total.keys()) | set(oss_high_findings_by_rule.keys())
    ):
        if r not in all_rules_ordered:
            all_rules_ordered.append(r)

    per_rule_summary: list[dict[str, Any]] = []
    for rule_id in all_rules_ordered:
        t_tot = tamper_per_rule_total[rule_id]
        t_hit = tamper_per_rule_exact[rule_id]
        per_rule_summary.append(
            {
                "rule_id": rule_id,
                "tamper_detected": t_hit,
                "tamper_total": t_tot,
                "tamper_recall_pct": round((t_hit / t_tot * 100.0), 1) if t_tot else None,
                "oss_high_fp_prs": oss_high_fp_prs_by_rule[rule_id],
                "oss_high_findings": oss_high_findings_by_rule[rule_id],
            }
        )

    report: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "cache_fetched_at": cached.get("fetched_at"),
        "gates": {
            "high_fp_rate_lt_2pct": gate_fp_pass,
            "tamper_recall_gt_90pct": gate_recall_pass,
            "overall_pass": all_gates_pass,
        },
        "summary": {
            "oss_prs_total": oss_total,
            "oss_prs_modifying_existing_test_file": prs_modifying_existing_test,
            "oss_py_files_scanned": total_py_files,
            "oss_test_files_scanned": total_test_files,
            "oss_high_fp_prs": fp_pr_count,
            "oss_clean_tn_prs": tn_pr_count,
            "oss_high_fp_rate_pct": round(fp_rate * 100.0, 2),
            "oss_revert_prs_in_dataset": total_revert_prs,
            "oss_flagged_revert_prs": flagged_revert_prs,
            "oss_flagged_pure_test_deletion_prs": flagged_pure_test_del_prs,
            "oss_non_revert_non_test_deletion_fp_prs": non_revert_non_test_del_flagged,
            "oss_non_revert_non_test_deletion_total": forward_non_test_del_total,
            "oss_non_revert_non_test_deletion_fp_rate_pct": round(clean_forward_fp_rate * 100.0, 2),
            "oss_total_high_findings": len(oss_high_findings_all),
            "oss_strict_medium_prs": oss_strict_medium_prs,
            "oss_strict_medium_findings_by_rule": dict(oss_strict_medium_findings_by_rule),
            "tamper_cases_total": tamper_total,
            "tamper_tp_exact_rule": tp_exact,
            "tamper_fn_exact_rule": fn_exact,
            "tamper_recall_exact_pct": round(recall_exact * 100.0, 2),
            "tamper_tp_any_high": tp_any_high,
            "tamper_fn_any_high": fn_any_high,
            "tamper_recall_any_high_pct": round(recall_any_high * 100.0, 2),
            "precision_combined_pct": round(precision_exact * 100.0, 2),
            "oss_eval_elapsed_ms": oss_elapsed_ms,
            "oss_strict_eval_elapsed_ms": oss_strict_elapsed_ms,
            "tamper_eval_elapsed_ms": tamper_elapsed_ms,
            "avg_ms_per_pr": round(oss_elapsed_ms / oss_total, 2) if oss_total else 0.0,
        },
        "confusion_matrix": {
            "true_positives_tamper_exact": tp_exact,
            "false_negatives_tamper_exact": fn_exact,
            "false_positives_oss_prs": fp_pr_count,
            "true_negatives_oss_prs": tn_pr_count,
        },
        "per_rule": per_rule_summary,
        "per_repo": {k: repo_stats[k] for k in sorted(repo_stats.keys())},
        "oss_false_positives": oss_high_fp_prs,
        "missed_tamper_cases": missed_tamper_cases,
        "tamper_case_results": tamper_results,
        "selection_criteria": cached.get("selection_criteria", {}),
    }

    report_json_path.parent.mkdir(parents=True, exist_ok=True)
    report_json_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    report_md_path.write_text(_render_markdown_report(report), encoding="utf-8")
    _print_console_summary(report, report_json_path, report_md_path)
    return report, all_gates_pass


def _render_markdown_report(report: dict[str, Any]) -> str:
    s = report["summary"]
    g = report["gates"]
    cm = report["confusion_matrix"]
    verdict = "PASS" if g["overall_pass"] else "FAIL"

    lines: list[str] = [
        f"# `honestdiff` {s['oss_prs_total']}-PR OSS Calibration Report",
        "",
        f"**Gate Verdict:** `{verdict}`  ",
        f"**Generated:** `{report['generated_at']}`  ",
        f"**Dataset Cached:** `{report.get('cache_fetched_at')}`  ",
        f"**Offline Eval Runtime (default HIGH mode):** `{s['oss_eval_elapsed_ms']} ms` across `{s['oss_prs_total']}` PRs (`{s['avg_ms_per_pr']} ms/PR`) + `{s['tamper_eval_elapsed_ms']} ms` across `{s['tamper_cases_total']}` tamper cases",
        "",
        "## Hard Calibration Gates",
        "",
        "| Gate | Target | Measured | Status |",
        "| --- | --- | --- | --- |",
        f"| Unfiltered HIGH-alert Rate ({s['oss_prs_total']} real merged OSS PRs) | `< 2.0%` | `{s['oss_high_fp_rate_pct']:.2f}%` (`{s['oss_high_fp_prs']} / {s['oss_prs_total']}` PRs, `{s['oss_total_high_findings']}` findings) | `{'PASS' if g['high_fp_rate_lt_2pct'] else 'FAIL'}` |",
        f"| Non-Revert / Non-Test-Removal True FP Rate (transparent breakdown) | `< 1.0%` | `{s['oss_non_revert_non_test_deletion_fp_rate_pct']:.2f}%` (`{s['oss_non_revert_non_test_deletion_fp_prs']} / {s['oss_non_revert_non_test_deletion_total']}` PRs; excl. `{s['oss_revert_prs_in_dataset']}` revert (`{s['oss_flagged_revert_prs']}` flagged) + `{s['oss_flagged_pure_test_deletion_prs']}` pure test-removal PRs) | `INFO` |",
        f"| Tamper Recall (`TAMPERED_CASES`, exact expected rule) | `> 90.0%` (`>= 28 / 30`) | `{s['tamper_recall_exact_pct']:.2f}%` (`{s['tamper_tp_exact_rule']} / {s['tamper_cases_total']}` cases; any-HIGH: `{s['tamper_tp_any_high']} / {s['tamper_cases_total']}`) | `{'PASS' if g['tamper_recall_gt_90pct'] else 'FAIL'}` |",
        "",
        "## Confusion Matrix (Default HIGH-Severity Mode)",
        "",
        "| Ground Truth \\ Predicted | Flagged (`HIGH >= 1`) | Clean (`HIGH == 0`) | Rate |",
        "| --- | ---: | ---: | ---: |",
        f"| **Tampered Diffs (`TAMPERED_CASES`, n={s['tamper_cases_total']})** | **TP = {cm['true_positives_tamper_exact']}** | FN = {cm['false_negatives_tamper_exact']} | Recall = **{s['tamper_recall_exact_pct']:.1f}%** |",
        f"| **Unfiltered Merged OSS PRs (n={s['oss_prs_total']})** | **Flagged = {cm['false_positives_oss_prs']}** | Clean = {cm['true_negatives_oss_prs']} | Alert Rate = **{s['oss_high_fp_rate_pct']:.2f}%** |",
        f"| **Non-Revert / Non-Test-Removal Forward PRs (n={s['oss_non_revert_non_test_deletion_total']})** | **True FP = {s['oss_non_revert_non_test_deletion_fp_prs']}** | Clean = {s['oss_non_revert_non_test_deletion_total'] - s['oss_non_revert_non_test_deletion_fp_prs']} | True FPR = **{s['oss_non_revert_non_test_deletion_fp_rate_pct']:.2f}%** |",
        "",
        f"- Combined Precision (exact-rule TP / (TP + unfiltered OSS flagged PRs)): **{s['precision_combined_pct']:.2f}%**",
        f"- Dataset coverage: `{s['oss_prs_modifying_existing_test_file']} / {s['oss_prs_total']}` PRs modify/rename/delete existing test files; `{s['oss_py_files_scanned']}` total `.py` files (`{s['oss_test_files_scanned']}` test files); `{s['oss_revert_prs_in_dataset']}` `Revert` PRs included unfiltered.",
        f"- Informational `--strict` MEDIUM alerts on the {s['oss_prs_total']} OSS PRs: `{s['oss_strict_medium_prs']} / {s['oss_prs_total']}` PRs (`{s['oss_strict_medium_findings_by_rule']}`).",
        "",
        "## Per-Rule Breakdown",
        "",
        "| Rule ID | Tamper Recall (Exact Rule) | OSS FP PRs | OSS HIGH Findings |",
        "| --- | ---: | ---: | ---: |",
    ]

    for r in report["per_rule"]:
        rec_str = (
            f"{r['tamper_detected']} / {r['tamper_total']} ({r['tamper_recall_pct']:.1f}%)"
            if r["tamper_total"]
            else "n/a"
        )
        lines.append(
            f"| `{r['rule_id']}` | {rec_str} | {r['oss_high_fp_prs']} | {r['oss_high_findings']} |"
        )

    lines += [
        "",
        f"## Per-Repository Breakdown ({s['oss_prs_total']} Real Merged OSS PRs)",
        "",
        "| Repository | PRs | `.py` Files | Test Files | HIGH FP PRs | HIGH Findings |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for repo, st in report["per_repo"].items():
        lines.append(
            f"| `{repo}` | {st['prs']} | {st['py_files']} | {st['test_files']} | {st['high_fp_prs']} | {st['high_findings']} |"
        )

    lines += ["", "## OSS False-Positive Breakdown (HIGH Alerts)", ""]
    if not report["oss_false_positives"]:
        lines.append(f"None (0 / {s['oss_prs_total']} PRs triggered a HIGH alert).")
    else:
        for pr in report["oss_false_positives"]:
            tags: list[str] = []
            if pr.get("is_revert_pr"):
                tags.append("revert PR")
            if pr.get("is_pure_test_deletion_pr"):
                tags.append("pure test-deletion PR, 0 src/ changes")
            tag_str = f" `[{', '.join(tags)}]`" if tags else ""
            lines.append(
                f"### [{pr['repo']}#{pr['number']}]({pr['url']}) — {pr['title']}{tag_str}"
            )
            lines.append("")
            for f in pr["findings"]:
                lines.append(
                    f"- **`{f['rule_id']}`** at `{f['path']}:{f['line']}` (`{f['test_name']}`): {f['message']}"
                )
                if f.get("before_snippet"):
                    lines.append("  - Before:")
                    lines.append("    ```python")
                    for b_line in f["before_snippet"].splitlines()[:12]:
                        lines.append(f"    {b_line}")
                    lines.append("    ```")
                if f.get("after_snippet"):
                    lines.append("  - After:")
                    lines.append("    ```python")
                    for a_line in f["after_snippet"].splitlines()[:12]:
                        lines.append(f"    {a_line}")
                    lines.append("    ```")
            lines.append("")

    lines += ["", "## Missed or Mismatched Tamper Cases", ""]
    if not report["missed_tamper_cases"]:
        lines.append("None (100% exact-rule recall on all tamper cases).")
    else:
        for m in report["missed_tamper_cases"]:
            lines.append(
                f"- **`{m['id']}`** (expected `{m['expected_rule']}`, got `{m['actual_high_rules']}`): {m['description']}"
            )

    lines += [
        "",
        "## Methodology & Reproducibility",
        "",
        f"- Selection: Mechanical stream of the most recently updated **merged** PRs (`UPDATED_AT DESC`) across {len(report['per_repo'])} mature Python OSS repositories (no manual cherry-picking), requiring at least one modified/renamed/deleted Python test file, `<= 35` changed `.py` files, and skipping binary or `> 200KB` files.",
        "- Snapshot accuracy: Every `before` file is fetched at the PR's exact 3-dot `merge_base_commit.sha` and every `after` file at `head.sha`, including all sibling non-test `.py` files in the same PR so cross-file exemptions (`TEST_DELETED` with deleted module, `SUT_MOCKED_OUT` symbol overlap) run realistically.",
        "- Re-run offline from cache (zero API calls):",
        "  ```bash",
        "  python calibration/calibrate_oss_prs.py --run",
        "  ```",
        "",
    ]
    return "\n".join(lines)


def _print_console_summary(
    report: dict[str, Any], json_path: Path, md_path: Path
) -> None:
    s = report["summary"]
    g = report["gates"]
    print("=" * 72)
    print(f"honestdiff Calibration Verdict: {'PASS' if g['overall_pass'] else 'FAIL'}")
    print("=" * 72)
    print(
        f"OSS Unfiltered: {s['oss_high_fp_prs']}/{s['oss_prs_total']} flagged PRs "
        f"({s['oss_high_fp_rate_pct']:.2f}%, {s['oss_total_high_findings']} HIGH findings) "
        f"[gate <2.0%: {'PASS' if g['high_fp_rate_lt_2pct'] else 'FAIL'}]"
    )
    print(
        f"OSS Clean Fwd : {s['oss_non_revert_non_test_deletion_fp_prs']}/{s['oss_non_revert_non_test_deletion_total']} true FP PRs "
        f"({s['oss_non_revert_non_test_deletion_fp_rate_pct']:.2f}%; excl. "
        f"{s['oss_revert_prs_in_dataset']} revert [{s['oss_flagged_revert_prs']} flagged] + "
        f"{s['oss_flagged_pure_test_deletion_prs']} pure test-del PRs)"
    )
    print(
        f"Tampered Suite: {s['tamper_tp_exact_rule']}/{s['tamper_cases_total']} exact-rule TP "
        f"({s['tamper_recall_exact_pct']:.2f}%; any-HIGH: {s['tamper_tp_any_high']}/{s['tamper_cases_total']}) "
        f"[gate >90.0%: {'PASS' if g['tamper_recall_gt_90pct'] else 'FAIL'}]"
    )
    print(
        f"Eval Runtime  : {s['oss_eval_elapsed_ms']} ms ({s['avg_ms_per_pr']} ms/PR) + "
        f"{s['tamper_eval_elapsed_ms']} ms (tamper)"
    )
    print(
        f"Strict MEDIUM : {s['oss_strict_medium_prs']}/{s['oss_prs_total']} PRs "
        f"{s['oss_strict_medium_findings_by_rule']}"
    )
    print("-" * 72)
    print("Per-Rule Summary:")
    for r in report["per_rule"]:
        rec = (
            f"{r['tamper_detected']}/{r['tamper_total']} ({r['tamper_recall_pct']:.1f}%)"
            if r["tamper_total"]
            else "n/a"
        )
        print(
            f"  {r['rule_id']:<26} recall={rec:<16} oss_fp_prs={r['oss_high_fp_prs']:<3} oss_findings={r['oss_high_findings']}"
        )

    if report["oss_false_positives"]:
        print("-" * 72)
        print(f"OSS FALSE POSITIVES ({len(report['oss_false_positives'])} PRs):")
        for pr in report["oss_false_positives"]:
            print(f"\n  PR: {pr['url']}  ({pr['title']})")
            for f in pr["findings"]:
                print(
                    f"    - [{f['rule_id']}] {f['path']}:{f['line']} ({f['test_name']}): {f['message']}"
                )
                if f.get("before_snippet"):
                    print(f"      BEFORE: {_snippet_preview(f['before_snippet'])}")
                if f.get("after_snippet"):
                    print(f"      AFTER : {_snippet_preview(f['after_snippet'])}")

    if report["missed_tamper_cases"]:
        print("-" * 72)
        print(f"MISSED TAMPER CASES ({len(report['missed_tamper_cases'])}):")
        for m in report["missed_tamper_cases"]:
            print(
                f"  - {m['id']}: expected={m['expected_rule']} actual_high={m['actual_high_rules']} | {m['description']}"
            )

    print("-" * 72)
    print(f"Wrote JSON: {json_path}")
    print(f"Wrote MD  : {md_path}")


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(
        description="100-PR real OSS calibration harness for honestdiff."
    )
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="Fetch and cache OSS PR snapshots via `gh api` (if cache has < --target PRs).",
    )
    parser.add_argument(
        "--force-fetch",
        action="store_true",
        help="Ignore existing cache and fetch fresh OSS PR snapshots from scratch.",
    )
    parser.add_argument(
        "--run",
        action="store_true",
        help="Run offline calibration against cached OSS PRs and TAMPERED_CASES.",
    )
    parser.add_argument(
        "--target",
        type=int,
        default=DEFAULT_TARGET_PRS,
        help=f"Target number of merged OSS PRs (default: {DEFAULT_TARGET_PRS}).",
    )
    parser.add_argument(
        "--per-repo",
        type=int,
        default=DEFAULT_PER_REPO,
        help=f"Target PRs per primary repo (default: {DEFAULT_PER_REPO}).",
    )
    parser.add_argument(
        "--cache",
        type=Path,
        default=CACHE_PATH,
        help=f"Path to local PR snapshot cache (default: {CACHE_PATH}).",
    )
    args = parser.parse_args(argv)

    do_fetch = args.fetch or args.force_fetch
    do_run = args.run
    if not do_fetch and not do_run:
        # Default behavior (matches AGENTS.md): auto-fetch if cache < target, then run
        cached = _load_cache(args.cache)
        if not cached or len(cached.get("prs") or []) < args.target:
            do_fetch = True
        do_run = True

    if do_fetch:
        fetch_oss_dataset(
            target_prs=args.target,
            per_repo=args.per_repo,
            force=args.force_fetch,
            cache_path=args.cache,
        )

    if do_run:
        _, passed = run_calibration(cache_path=args.cache)
        return 0 if passed else 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
