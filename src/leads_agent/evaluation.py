"""Evaluate the extraction on a JSONL file of finished conversations.

Works with or without `expected` labels (the live review brings an unseen set), survives bad rows,
runs N times to expose LLM variance, and reports tokens/cost.
"""

from __future__ import annotations

import asyncio
import csv
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from leads_agent.config import Settings
from leads_agent.llm.client import LLMClient
from leads_agent.llm.extractor import extract

FIELDS = [
    "customer_profile",
    "motivation",
    "product_offered",
    "price_amount",
    "price_currency",
    "price_period",
    "purchased",
    "reason_not_purchased",
]


def load_rows(path: Path) -> list[dict[str, Any]]:
    rows = []
    for i, line in enumerate(path.read_text("utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            rows.append({"conversation_id": f"line_{i}", "_load_error": str(exc)})
    return rows


def alliance_countries(data_dir: Path) -> dict[str, str]:
    with (data_dir / "alliances.csv").open(encoding="utf-8") as f:
        return {r["alliance_id"]: r["country"] for r in csv.DictReader(f)}


def flatten(d: dict[str, Any]) -> dict[str, Any]:
    price = d.get("price_offered")
    return {
        "customer_profile": d.get("customer_profile"),
        "motivation": d.get("motivation"),
        "product_offered": d.get("product_offered"),
        "price_amount": price["amount"] if price else None,
        "price_currency": price["currency"] if price else None,
        "price_period": price["period"] if price else None,
        "purchased": d.get("purchased"),
        "reason_not_purchased": d.get("reason_not_purchased"),
    }


@dataclass
class RowResult:
    conversation_id: str
    predicted: dict[str, Any] | None = None  # flattened
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0


async def _run_once(
    client: LLMClient, rows: list[dict[str, Any]], countries: dict[str, str], concurrency: int
) -> list[RowResult]:
    sem = asyncio.Semaphore(concurrency)

    async def one(row: dict[str, Any]) -> RowResult:
        cid = str(row.get("conversation_id", "?"))
        if "_load_error" in row or not row.get("turns"):
            return RowResult(cid, error=row.get("_load_error", "no turns"))
        async with sem:
            try:
                ex = await extract(
                    client,
                    row["turns"],
                    alliance_country=countries.get(row.get("alliance_id", "")),
                    language=row.get("language"),
                    conversation_key=cid,
                )
            except Exception as exc:  # one bad row must not sink the whole evaluation
                return RowResult(cid, error=f"{type(exc).__name__}: {exc}")
            return RowResult(
                cid, flatten(ex.as_dict()), warnings=ex.warnings,
                tokens_in=ex.tokens_in, tokens_out=ex.tokens_out,
            )

    return list(await asyncio.gather(*(one(r) for r in rows)))


def score(rows: list[dict[str, Any]], results: list[RowResult]) -> dict[str, Any]:
    """Per-field accuracy over the rows that have labels and a prediction."""
    correct = {f: 0 for f in FIELDS}
    total = {f: 0 for f in FIELDS}
    mismatches: list[dict[str, Any]] = []
    exact = labelled = 0
    for row, res in zip(rows, results, strict=True):
        if "expected" not in row or res.predicted is None:
            continue
        labelled += 1
        want = flatten(row["expected"])
        row_ok = True
        for f in FIELDS:
            total[f] += 1
            if want[f] == res.predicted[f]:
                correct[f] += 1
            else:
                row_ok = False
                mismatches.append(
                    {"conversation_id": res.conversation_id, "field": f,
                     "expected": want[f], "got": res.predicted[f]}
                )
        exact += row_ok
    return {
        "labelled_rows": labelled,
        "accuracy": {f: (correct[f] / total[f] if total[f] else None) for f in FIELDS},
        "exact_match_rows": exact,
        "mismatches": mismatches,
    }


async def evaluate(
    client: LLMClient, path: Path, settings: Settings, runs: int = 1, concurrency: int = 4
) -> dict[str, Any]:
    rows = load_rows(path)
    countries = alliance_countries(settings.data_dir)
    all_runs = [await _run_once(client, rows, countries, concurrency) for _ in range(runs)]

    scores = [score(rows, r) for r in all_runs]
    unstable = []  # rows whose prediction changed between runs
    for i, row in enumerate(rows):
        preds = [r[i].predicted for r in all_runs if r[i].predicted is not None]
        if len({json.dumps(p, sort_keys=True) for p in preds}) > 1:
            unstable.append(str(row.get("conversation_id")))

    tin = sum(x.tokens_in for r in all_runs for x in r)
    tout = sum(x.tokens_out for r in all_runs for x in r)
    cost = (tin * settings.llm_usd_per_1m_input + tout * settings.llm_usd_per_1m_output) / 1_000_000
    errors = [
        {"conversation_id": x.conversation_id, "error": x.error}
        for x in all_runs[0] if x.error
    ]
    return {
        "file": str(path),
        "model": settings.llm_model if settings.llm_mode == "live" else settings.llm_mode,
        "rows": len(rows),
        "runs": runs,
        "scores_per_run": scores,
        "mean_accuracy": {
            f: _mean([s["accuracy"][f] for s in scores]) for f in FIELDS
        },
        "unstable_rows": unstable,
        "row_errors": errors,
        "warnings": {x.conversation_id: x.warnings for x in all_runs[0] if x.warnings},
        "tokens_in": tin,
        "tokens_out": tout,
        "cost_usd": round(cost, 4),
        "cost_usd_per_conversation": round(cost / max(1, len(rows) * runs), 5),
    }


def _mean(xs: list[float | None]) -> float | None:
    vals = [x for x in xs if x is not None]
    return sum(vals) / len(vals) if vals else None


def to_markdown(report: dict[str, Any]) -> str:
    out = [
        f"# Extraction evaluation — {report['file']}",
        "",
        f"Model: `{report['model']}` · rows: {report['rows']} · runs: {report['runs']}",
        "",
        "| field | mean accuracy |",
        "|---|---|",
    ]
    for f, v in report["mean_accuracy"].items():
        out.append(f"| {f} | {'n/a' if v is None else f'{v:.0%}'} |")
    first = report["scores_per_run"][0]
    out += [
        "",
        f"Rows with every field right (run 1): {first['exact_match_rows']}/{first['labelled_rows']}. "
        "With ~12 rows one wrong field moves its accuracy by about 8 points.",
        f"Unstable rows across runs: {report['unstable_rows'] or 'none'}",
        f"Tokens in/out: {report['tokens_in']}/{report['tokens_out']} · cost ≈ ${report['cost_usd']} "
        f"(${report['cost_usd_per_conversation']} per conversation; price assumptions in config.py)",
        "",
    ]
    if first["mismatches"]:
        out += ["## Mismatches (run 1)", "", "| conversation | field | expected | got |", "|---|---|---|---|"]
        out += [
            f"| {m['conversation_id']} | {m['field']} | {m['expected']} | {m['got']} |"
            for m in first["mismatches"]
        ]
        out.append("")
    if report["row_errors"]:
        out += ["## Rows that failed", ""] + [f"- {e['conversation_id']}: {e['error']}" for e in report["row_errors"]]
        out.append("")
    if report["warnings"]:
        out += ["## Post-processing warnings", ""] + [f"- {k}: {'; '.join(v)}" for k, v in report["warnings"].items()]
    return "\n".join(out)
