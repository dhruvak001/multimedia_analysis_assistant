#!/usr/bin/env python3
"""End-to-end evaluation against a running API with known-answer questions.

    python -m evaluations.run_eval --api http://localhost:8000

Scores each case on behaviour (answer / abstain / clarify), answer keywords,
which files were cited, timestamp overlap and whether every citation resolves
to stored evidence. Each failure is listed with what actually came back.
Results from the mock provider say nothing about answer quality.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
TOLERANCE = 2.0


def ingest(client: httpx.Client, samples: Path, names: list[str]) -> tuple[str, dict]:
    conversation = client.post("/api/conversations", json={"title": "Evaluation run"}).json()["id"]
    started = time.perf_counter()
    files = [("files", (name, (samples / name).read_bytes())) for name in names]
    client.post(f"/api/conversations/{conversation}/media", files=files).raise_for_status()
    accepted = time.perf_counter() - started
    while True:
        media = client.get(f"/api/conversations/{conversation}/media").json()["media"]
        if all(m["status"] in ("ready", "failed") for m in media):
            break
        if time.perf_counter() - started > 900:
            raise SystemExit("Timed out waiting for processing.")
        time.sleep(1)
    failed = {m["filename"]: m["error"] for m in media if m["status"] == "failed"}
    return conversation, {
        "upload_seconds": round(accepted, 2),
        "ready_seconds": round(time.perf_counter() - started, 2),
        "failed": failed,
        "per_file": {
            m["filename"]: {"timings_ms": m["timings_ms"], "model_calls": m["model_calls"],
                            "segments": m["segment_count"], "reused": m["reused"]}
            for m in media
        },
    }  # fmt: skip


def score(client: httpx.Client, case: dict, reply: dict) -> dict[str, bool]:
    checks = {"behaviour": reply["status"] in case["status"]}
    text = reply["content"].lower()
    citations = reply["citations"]
    cited = {c["filename"] for c in citations}
    if "keywords" in case:
        checks["answer"] = all(any(k in text for k in group) for group in case["keywords"])
    if "files" in case:
        checks["evidence_files"] = set(case["files"]) <= cited
    if "allowed_files" in case:
        checks["no_irrelevant_files"] = cited <= set(case["allowed_files"])
    if case.get("no_citations"):
        checks["no_citations"] = not citations
    if citations:
        valid = []
        for citation in citations:
            found = client.get(f"/api/evidence/{citation['evidence_id']}")
            if citation["evidence_id"].startswith("file:"):
                valid.append(True)
                continue
            body = found.json() if found.status_code == 200 else {}
            segment = body.get("segment", {})
            valid.append(
                segment.get("media_id") == citation["media_id"]
                and segment.get("start") == citation["start"]
            )
        checks["citations_resolve"] = all(valid)
    if window := case.get("time"):
        checks["timestamp"] = any(
            c["filename"] == window["file"]
            and c["start"] is not None
            and c["start"] <= window["end"] + TOLERANCE
            and (c["end"] or c["start"]) >= window["start"] - TOLERANCE
            for c in citations
        )
    return checks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default=os.environ.get("EVAL_API", "http://localhost:8000"))
    parser.add_argument("--samples", type=Path, default=HERE.parents[1] / "sample_data")
    parser.add_argument("--out", type=Path, default=HERE / "results")
    args = parser.parse_args()
    dataset = json.loads((HERE / "dataset.json").read_text())
    headers = {"X-API-Key": os.environ["API_KEY"]} if os.environ.get("API_KEY") else {}

    with httpx.Client(base_url=args.api, headers=headers, timeout=300) as client:
        config = client.get("/api/config").raise_for_status().json()
        conversation, ingestion = ingest(client, args.samples, dataset["files"])
        rows = []
        for case in dataset["cases"]:
            if case.get("new_conversation_context"):
                # A fresh history over the same files; reuse makes this free of model calls.
                conversation, _ = ingest(client, args.samples, dataset["files"])
            started = time.perf_counter()
            response = client.post(
                f"/api/conversations/{conversation}/ask", json={"question": case["question"]}
            )
            latency = int((time.perf_counter() - started) * 1000)
            if response.status_code != 200:
                rows.append({"id": case["id"], "passed": False, "latency_ms": latency,
                             "checks": {"request": False}, "answer": response.text[:400],
                             "citations": [], "question": case["question"]})  # fmt: skip
                continue
            reply = response.json()
            checks = score(client, case, reply)
            rows.append(
                {
                    "id": case["id"],
                    "question": case["question"],
                    "passed": all(checks.values()),
                    "checks": checks,
                    "status": reply["status"],
                    "answer": reply["content"],
                    "citations": [
                        {"file": c["filename"], "start": c["start"], "end": c["end"]}
                        for c in reply["citations"]
                    ],
                    "latency_ms": latency,
                    "timings_ms": reply["timings_ms"],
                    "model_calls": reply["model_calls"],
                }
            )
            print(f"{'PASS' if rows[-1]['passed'] else 'FAIL'}  {case['id']:22} {latency:6} ms")

    report(args.out, config, ingestion, rows)
    return 0 if all(r["passed"] for r in rows) else 1


def report(out: Path, config: dict, ingestion: dict, rows: list[dict]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    provider = config["provider"]
    name = out / f"{stamp}-{provider}"
    latencies = sorted(r["latency_ms"] for r in rows)
    totals: dict[str, list[bool]] = {}
    for row in rows:
        for check, passed in row["checks"].items():
            totals.setdefault(check, []).append(passed)
    lines = [
        f"# Evaluation {stamp}",
        "",
        f"Models: {config['models']}",
        "",
        "**Mock provider: these results test plumbing only, not answer quality.**\n"
        if config["mock"] else "",
        f"Cases passed: {sum(r['passed'] for r in rows)} of {len(rows)}",
        "",
        "| Check | Passed |",
        "|---|---|",
        *[f"| {k} | {sum(v)}/{len(v)} |" for k, v in totals.items()],
        "",
        f"Question latency: median {int(statistics.median(latencies))} ms, "
        f"max {latencies[-1]} ms.",
        f"Ingestion: accepted in {ingestion['upload_seconds']} s, "
        f"all files ready in {ingestion['ready_seconds']} s.",
        "",
        "| Case | Result | Latency ms | Failed checks |",
        "|---|---|---|---|",
        *[
            f"| {r['id']} | {'pass' if r['passed'] else '**FAIL**'} | {r['latency_ms']} | "
            f"{', '.join(k for k, v in r['checks'].items() if not v) or '-'} |"
            for r in rows
        ],
        "",
        "## Failures",
    ]  # fmt: skip
    for row in rows:
        if not row["passed"]:
            lines += ["", f"### {row['id']}", f"Question: {row['question']}",
                      f"Got ({row.get('status', 'error')}): {row['answer']}",
                      f"Cited: {row['citations']}"]  # fmt: skip
    name.with_suffix(".md").write_text("\n".join(lines) + "\n")
    name.with_suffix(".json").write_text(
        json.dumps({"config": config, "ingestion": ingestion, "cases": rows}, indent=2)
    )
    print(f"\n{sum(r['passed'] for r in rows)}/{len(rows)} passed. Report: {name}.md")


if __name__ == "__main__":
    sys.exit(main())
