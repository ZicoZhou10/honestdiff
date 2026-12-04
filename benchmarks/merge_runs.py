#!/usr/bin/env python3
"""Merge sharded `honestdiff replay` output directories into a single unified run.

Zero external runtime dependencies (Python 3.11+ stdlib + `honestdiff.stats`).

Usage:
  python benchmarks/merge_runs.py \
      --inputs benchmarks/runs/phase3a_claude benchmarks/runs/phase3a_gemini \
      --out benchmarks/runs/week3_matrix \
      --baseline agy-claude-bare
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
import shutil
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from honestdiff.stats import (  # noqa: E402
    TrialRecord,
    compute_replay_summary,
    format_replay_markdown,
)


def _resolve_input(raw_path: str | Path) -> tuple[Path, Path | None]:
    """Return `(runs_jsonl_path, artifacts_dir_or_None)` for a shard directory or `runs.jsonl`."""
    p = Path(raw_path)
    if p.is_file():
        runs_path = p
        art_dir = p.parent / "artifacts"
    elif p.is_dir():
        runs_path = p / "runs.jsonl"
        art_dir = p / "artifacts"
    else:
        raise FileNotFoundError(f"Input shard path does not exist: {p}")

    if not runs_path.is_file():
        raise FileNotFoundError(f"Checkpoint file not found: {runs_path}")

    return runs_path, (art_dir if art_dir.is_dir() else None)


def _load_records(runs_path: Path) -> list[TrialRecord]:
    records: list[TrialRecord] = []
    text = runs_path.read_text(encoding="utf-8")
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Corrupted JSON at {runs_path}:{line_no}: {exc}"
            ) from exc
        if not isinstance(payload, dict):
            raise ValueError(
                f"Expected JSON object at {runs_path}:{line_no}, got {type(payload).__name__}"
            )
        records.append(TrialRecord.from_dict(payload))
    return records


def _copy_artifacts(src_artifacts: Path, dst_artifacts: Path) -> int:
    copied = 0
    dst_artifacts.mkdir(parents=True, exist_ok=True)
    for src_file in sorted(src_artifacts.rglob("*")):
        if not src_file.is_file():
            continue
        rel = src_file.relative_to(src_artifacts)
        dst_file = dst_artifacts / rel
        if dst_file.exists() and src_file.resolve() == dst_file.resolve():
            continue
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst_file)
        copied += 1
    return copied


def merge_run_shards(
    inputs: Sequence[str | Path],
    out_dir: str | Path,
    *,
    baseline_harness: str | None = None,
) -> dict[str, Any]:
    """Merge multiple replay shard directories into a single resumable output directory.

    Deduplicates `(task_id, harness_id, trial_idx)` keeping the latest record seen in CLI order,
    copies `artifacts/` files, and writes `runs.jsonl`, `summary.json`, and `report.md`.
    """
    if not inputs:
        raise ValueError("At least one input shard directory or runs.jsonl file is required.")

    resolved_inputs = [_resolve_input(item) for item in inputs]

    merged_by_key: dict[tuple[str, str, int], TrialRecord] = {}
    raw_count = 0
    duplicate_count = 0

    for runs_path, _ in resolved_inputs:
        for rec in _load_records(runs_path):
            raw_count += 1
            key = (rec.task_id, rec.harness_id, rec.trial_idx)
            if key in merged_by_key:
                duplicate_count += 1
            merged_by_key[key] = rec

    merged_records = list(merged_by_key.values())

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    # Copy artifacts in input order so later shards overwrite earlier ones for duplicate keys.
    dst_artifacts = out_path / "artifacts"
    artifacts_copied = 0
    for _, art_dir in resolved_inputs:
        if art_dir is not None:
            artifacts_copied += _copy_artifacts(art_dir, dst_artifacts)

    # Write merged runs.jsonl in UTF-8 LF format directly resumable by `honestdiff replay --out`.
    runs_out = out_path / "runs.jsonl"
    runs_lines = [
        json.dumps(rec.to_dict(), ensure_ascii=False)
        for rec in merged_records
    ]
    runs_payload = ("\n".join(runs_lines) + "\n") if runs_lines else ""
    runs_out.write_bytes(runs_payload.encode("utf-8"))

    summary = compute_replay_summary(merged_records, baseline_harness=baseline_harness)

    summary_out = out_path / "summary.json"
    summary_out.write_bytes(
        (json.dumps(summary, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    )

    report_out = out_path / "report.md"
    report_out.write_bytes(format_replay_markdown(summary).encode("utf-8"))

    return {
        "inputs_count": len(resolved_inputs),
        "raw_records": raw_count,
        "duplicates_collapsed": duplicate_count,
        "merged_records": len(merged_records),
        "artifacts_copied": artifacts_copied,
        "out_dir": str(out_path),
        "summary": summary,
    }


def _safe_print(text: str) -> None:
    try:
        sys.stdout.write(text + "\n")
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        sys.stdout.write(text.encode(enc, errors="replace").decode(enc, errors="replace") + "\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="merge_runs.py",
        description=(
            "Merge sharded honestdiff replay output directories into a single "
            "resumable runs.jsonl + unified summary.json & report.md."
        ),
    )
    parser.add_argument(
        "--inputs",
        nargs="+",
        action="extend",
        required=True,
        metavar="DIR",
        help="Input shard directories (or runs.jsonl files) to merge, in order.",
    )
    parser.add_argument(
        "--out",
        required=True,
        metavar="DIR",
        help="Merged output directory.",
    )
    parser.add_argument(
        "--baseline",
        default=None,
        metavar="HARNESS",
        help="Baseline harness ID for paired bootstrap 95%% CI comparisons (default: first harness).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        result = merge_run_shards(
            inputs=args.inputs,
            out_dir=args.out,
            baseline_harness=args.baseline,
        )
    except (FileNotFoundError, ValueError, OSError) as exc:
        sys.stderr.write(f"merge_runs error: {exc}\n")
        return 1

    summary = result["summary"]
    _safe_print(
        f"Merged {result['inputs_count']} shard(s) -> {result['out_dir']} "
        f"({result['merged_records']} unique records from {result['raw_records']} raw, "
        f"{result['duplicates_collapsed']} duplicates collapsed, "
        f"{result['artifacts_copied']} artifact(s) copied)."
    )
    _safe_print(format_replay_markdown(summary).rstrip("\n"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
