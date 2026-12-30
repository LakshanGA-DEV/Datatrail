"""The shared record as the pages and the report show it."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import evalset
from .db import Review, Run, Trail, Version

if TYPE_CHECKING:
    from .pipeline import Pipeline

LISTED = 200


def _run(run: Run) -> dict[str, Any]:
    return {
        "id": run.id,
        "benchmark_id": run.benchmark_id,
        "status": run.status,
        "trials": run.trials,
        "agents": [a["label"] for a in run.agents],
        "scores": run.scores,
        "created_at": run.created_at,
        "finished_at": run.finished_at,
    }


def _version(line: Pipeline, version: Version, full: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": version.id,
        "number": version.number,
        "sha256": version.sha256,
        "origin": version.origin,
        "note": version.note,
        "source_url": version.source_url,
        "source_sha256": version.source_sha256,
        "parent_id": version.parent_id,
        "rows": version.rows,
        "columns": version.columns,
        "verdict": version.verdict,
        "quality_score": version.quality_score,
        "decision_hash": version.decision_hash,
        "checked_at": version.checked_at,
        "created_at": version.created_at,
        "pinned": [
            {"agentops_dataset": p.agentops_dataset, "content_hash": p.content_hash, "cases": len(p.case_rows)}
            for p in version.pins
        ],
        "runs": [_run(r) for p in version.pins for r in p.runs],
    }
    if full and version.gate:
        labels = version.gate.get("labels")
        out["gate"] = {
            "summary": version.gate["summary"],
            "mode": version.gate["mode"],
            "checks": version.gate["checks"],
            "broken": [
                {
                    "rule": rule,
                    "text": b["text"],
                    "actual": b["actual"],
                    "count": len(b["rows"]),
                    "rows": b["rows"][:LISTED],
                }
                for rule, b in version.gate["broken"].items()
            ],
            "labels": labels and labels | {"listed": labels["listed"][:LISTED]},
        }
    return out


def trail_view(line: Pipeline, session: Session, trail: Trail, *, full: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": trail.id,
        "dataset_id": trail.dataset_id,
        "title": trail.title,
        "source": trail.source,
        "plan": trail.plan or None,
        "working": trail.working,
        "problem": trail.problem,
        "created_at": trail.created_at,
        "versions": [_version(line, v, full) for v in trail.versions],
        "reviews": session.scalar(select(func.count()).select_from(Review).where(Review.trail_id == trail.id)),
    }
    if full:
        table = line.table(trail.versions[0])
        label = (trail.plan or trail.proposal)["label"]
        out["proposal"] = trail.proposal
        out["columns"] = [
            {
                "name": c,
                "different": len(set(table.column(c))),
                "missing": sum(not v for v in table.column(c)),
                "examples": list(dict.fromkeys(v[:60] for v in table.column(c) if v))[:3],
            }
            for c in table.columns
        ]
        counts = evalset.labels(table, label) if label in table.columns else {}
        out["labels"] = [{"label": k, "rows": n} for k, n in sorted(counts.items(), key=lambda p: (-p[1], p[0]))[:60]]
    return out


def _escape(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ").replace("<", "&lt;")


def report_markdown(trail: dict[str, Any], traces: list[dict[str, Any]]) -> str:
    """Everything that is needed to check the answer without DataTrail."""
    source = trail["source"]
    lines = [
        f"# {_escape(trail['title'])}",
        "",
        f"- Dataset: `{trail['dataset_id']}`",
        f"- Source: {_escape(source['provider'])} {source.get('page', '')}".rstrip(),
        f"- Licence: {_escape(source['licence'])}",
        *(f"- Note: {_escape(n)}" for n in source.get("notices", [])),
        "",
        "## Versions",
        "",
        "| Version | What | Rows | SHA-256 | Verdict | Score |",
        "|---|---|---|---|---|---|",
    ]
    for v in trail["versions"]:
        score = "" if v["quality_score"] is None else f"{v['quality_score']:.1f}"
        verdict = v["verdict"] or "not checked"
        lines.append(
            f"| v{v['number']} | {_escape(v['note'])} | {v['rows']:,} | `{v['sha256']}` | {verdict} | {score} |"
        )
    for v in trail["versions"]:
        for r in v["runs"]:
            lines += ["", f"## Run on v{v['number']}", ""]
            for agent, s in r["scores"].items():
                low, high = s["range"] or (0, 0)
                rate = s["passed"] / s["total"] if s["total"] else 0
                lines.append(
                    f"- {_escape(agent)}: {s['passed']} of {s['total']} passed ({rate:.1%}, 95% range {low:.1%} to {high:.1%})"
                )
            trace = next((t for t in traces if t["run_id"] == r["id"]), None)
            if trace is None:
                continue
            lines += ["", f"**{trace['headline']}**", ""]
            if trace["passed_on_a_wrong_label"]:
                lines += [
                    f"{trace['passed_on_a_wrong_label']} answers passed only because the label was wrong too.",
                    "",
                ]
            if trace["failures"]:
                lines += ["| Row | Agent | Label | Answer | Cause | Evidence |", "|---|---|---|---|---|---|"]
            for f in trace["failures"]:
                cells = (
                    f["row"],
                    f["agent"],
                    f["label"],
                    f["answer"],
                    f["cause"].replace("_", " "),
                    " ".join(f["evidence"]),
                )
                lines.append("| " + " | ".join(_escape(c) for c in cells) + " |")
    return "\n".join(lines) + "\n"
