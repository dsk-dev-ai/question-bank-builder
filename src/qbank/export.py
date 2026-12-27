from __future__ import annotations

import csv
import html
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .lifecycle import IncompleteRunError
from .storage import Database

LABELS = {
    "1": "A",
    "2": "B",
    "3": "C",
    "4": "D",
}


def format_answer(answer: str, options: list[str]) -> str:
    value = (answer or "").strip()
    if not value:
        return ""
    if value in {"1", "2", "3", "4"}:
        index = int(value) - 1
        if 0 <= index < len(options):
            return f"({LABELS[value]}) {options[index]}"
        return f"({LABELS[value]})"
    return value


def _ordered_topics(questions: Iterable[dict[str, Any]], topic_order: list[str]) -> list[str]:
    present = {item["topic"] for item in questions}
    ordered = [topic for topic in topic_order if topic in present]
    ordered.extend(sorted(present - set(ordered)))
    return ordered


def export_txt(
    database: Database,
    run_id: int,
    path: Path,
    topic_order: list[str],
    *,
    reviewed_only: bool = False,
) -> int:
    questions = list(database.iter_questions(run_id, reviewed_only=reviewed_only))
    lines: list[str] = []
    count = 0
    for topic in _ordered_topics(questions, topic_order):
        items = [item for item in questions if item["topic"] == topic]
        if not items:
            continue
        lines.append(f"\n=== {topic} ({len(items)}) ===")
        for number, item in enumerate(items, start=1):
            count += 1
            lines.append(f"{number}. {item['question']}")
            for option_no, option in enumerate(item["options"], start=1):
                lines.append(f"({option_no}) {option}")
            answer = format_answer(item["answer"], item["options"])
            if answer:
                lines.append(f"उत्तर: {answer}")
            lines.append("")
    path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    return count


def export_jsonl(
    database: Database,
    run_id: int,
    path: Path,
    *,
    reviewed_only: bool = False,
) -> int:
    count = 0
    with path.open("w", encoding="utf-8") as handle:
        for item in database.iter_questions(run_id, reviewed_only=reviewed_only):
            payload = {
                "page_no": item["page_no"],
                "topic": item["topic"],
                "question": item["question"],
                "options": item["options"],
                "answer": item["answer"],
                "answer_text": format_answer(item["answer"], item["options"]),
                "confidence": item["confidence"],
                "reviewed": bool(item.get("reviewed")),
                "reviewed_at": item.get("reviewed_at"),
            }
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
            count += 1
    return count


def export_csv(
    database: Database,
    run_id: int,
    path: Path,
    *,
    reviewed_only: bool = False,
) -> int:
    fields = [
        "page_no",
        "topic",
        "question",
        "option_1",
        "option_2",
        "option_3",
        "option_4",
        "answer",
        "confidence",
        "reviewed",
    ]
    count = 0
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for item in database.iter_questions(run_id, reviewed_only=reviewed_only):
            options = item["options"] + [""] * (4 - len(item["options"]))
            writer.writerow(
                {
                    "page_no": item["page_no"],
                    "topic": item["topic"],
                    "question": item["question"],
                    "option_1": options[0],
                    "option_2": options[1],
                    "option_3": options[2],
                    "option_4": options[3],
                    "answer": format_answer(item["answer"], item["options"]),
                    "confidence": f"{item['confidence']:.2f}",
                    "reviewed": "yes" if item.get("reviewed") else "no",
                }
            )
            count += 1
    return count


def export_html(
    database: Database,
    run_id: int,
    path: Path,
    topic_order: list[str],
    *,
    title: str = "Question Bank",
    reviewed_only: bool = False,
) -> int:
    questions = list(database.iter_questions(run_id, reviewed_only=reviewed_only))
    parts = [
        "<!doctype html>",
        '<html lang="mr"><head><meta charset="utf-8">',
        f"<title>{html.escape(title)}</title>",
        """
        <style>
        body{font-family:system-ui,Segoe UI,sans-serif;max-width:1000px;margin:2rem auto;padding:0 1rem;color:#17202a}
        h1{font-size:1.6rem} h2{margin-top:2rem;border-bottom:2px solid #ddd;padding-bottom:.3rem}
        .q{margin:1.2rem 0;padding:1rem;border:1px solid #e2e2e2;border-radius:8px}
        .q p{margin:.35rem 0} .opts{color:#333} .ans{color:#0a6b32;font-weight:600}
        .meta{color:#777;font-size:.8rem}
        </style></head><body>
        """,
        f"<h1>{html.escape(title)}</h1>",
        f"<p class='meta'>{len(questions)} questions</p>",
    ]
    for topic in _ordered_topics(questions, topic_order):
        items = [item for item in questions if item["topic"] == topic]
        parts.append(f"<h2>{html.escape(topic)} ({len(items)})</h2>")
        for item in items:
            parts.append("<div class='q'>")
            parts.append(f"<p>{html.escape(item['question'])}</p>")
            parts.append("<div class='opts'>")
            for option_no, option in enumerate(item["options"], start=1):
                parts.append(f"<p>({option_no}) {html.escape(option)}</p>")
            parts.append("</div>")
            answer = format_answer(item["answer"], item["options"])
            if answer:
                parts.append(f"<p class='ans'>उत्तर: {html.escape(answer)}</p>")
            parts.append(
                f"<p class='meta'>Page {item['page_no']} · confidence {item['confidence']:.0%}</p>"
            )
            parts.append("</div>")
    parts.append("</body></html>")
    path.write_text("\n".join(parts), encoding="utf-8")
    return len(questions)


def export_all(
    database: Database,
    run_id: int,
    output_dir: Path,
    topic_order: list[str],
    *,
    title: str = "Question Bank",
    reviewed_only: bool = False,
    allow_incomplete: bool = False,
    mark_partial: bool = True,
) -> dict[str, str]:
    run = database.get_run(run_id)
    if run is None:
        raise ValueError(f"Run {run_id} was not found.")
    status = str(run.get("status") or "completed")
    incomplete = status != "completed"
    if incomplete and not allow_incomplete:
        detail = []
        if run.get("error_stage"):
            detail.append(f"Failed at stage: {run['error_stage']}.")
        if run.get("error_message"):
            detail.append(f"Reason: {run['error_message']}")
        raise IncompleteRunError(
            run_id,
            status,
            " ".join(detail),
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    txt = output_dir / "questions_topicwise.txt"
    jsonl = output_dir / "questions.jsonl"
    csv_path = output_dir / "questions.csv"
    html_path = output_dir / "questions.html"
    export_txt(
        database,
        run_id,
        txt,
        topic_order,
        reviewed_only=reviewed_only,
    )
    export_jsonl(database, run_id, jsonl, reviewed_only=reviewed_only)
    export_csv(database, run_id, csv_path, reviewed_only=reviewed_only)
    export_html(
        database,
        run_id,
        html_path,
        topic_order,
        title=title,
        reviewed_only=reviewed_only,
    )
    outputs = {
        "txt": str(txt),
        "jsonl": str(jsonl),
        "csv": str(csv_path),
        "html": str(html_path),
    }
    if incomplete and mark_partial:
        warning = output_dir / "EXPORT_WARNING.txt"
        warning.write_text(
            "PARTIAL EXPORT - THIS RUN IS NOT COMPLETED\n"
            f"Run: {run_id}\n"
            f"Status: {status}\n"
            f"Started: {run.get('started_at')}\n"
            f"Finished: {run.get('finished_at')}\n"
            f"Stage: {run.get('error_stage') or ''}\n"
            f"Reason: {run.get('error_message') or ''}\n"
            "These files contain only the partial data available for this run.\n",
            encoding="utf-8",
        )
        outputs["warning"] = str(warning)
    return outputs
