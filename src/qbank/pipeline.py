from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Callable

from .classification import load_profile
from .cleaning import clean_page, clean_text
from .config import PipelineConfig
from .export import export_all
from .models import PipelineResult, Question
from .parsing import parse_block, split_blocks
from .pdf import extract_pages, page_count
from .storage import Database

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str, int, int, str], None]


def _dedupe_key(question: str) -> str:
    return re.sub(r"[\s\u00a0]+", "", question.lower())[:160]


def confidence_score(
    question: str,
    options: list[str],
    answer: str,
    source: str,
) -> float:
    score = 0.45
    score += min(0.25, 0.06 * len(options))
    if len(options) == 4:
        score += 0.10
    if answer:
        score += 0.05
    if 20 <= len(question) <= 500:
        score += 0.10
    if len(question) < 25:
        score -= 0.05
    if source == "ocr":
        score -= 0.05
    if source == "text-fallback":
        score -= 0.15
    return round(max(0.05, min(0.99, score)), 2)


def run_pipeline(
    pdf_path: str | Path,
    config: PipelineConfig,
    *,
    progress: ProgressCallback | None = None,
    db_path: str | Path | None = None,
) -> PipelineResult:
    pdf = Path(pdf_path).expanduser().resolve()
    if not pdf.exists():
        raise FileNotFoundError(f"PDF not found: {pdf}")

    output_dir = Path(config.output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    profile = load_profile(config.profile)
    profile_name = str(getattr(profile, "NAME", config.profile))
    total_pages = page_count(pdf)
    selected_pages = config.pages(total_pages)
    if not selected_pages:
        raise ValueError("The selected page range is empty.")

    db_file = Path(db_path).expanduser().resolve() if db_path else output_dir / "project.sqlite"
    database = Database(db_file)
    run_id = database.create_run(str(pdf), profile_name)
    selected_topics = set(config.topics) if config.topics is not None else None
    include_unmatched = config.include_unmatched
    if include_unmatched is None:
        include_unmatched = bool(getattr(profile, "INCLUDE_UNMATCHED", False))
    fallback_topic = str(getattr(profile, "FALLBACK_TOPIC", "Unclassified"))
    question_start_pattern = getattr(profile, "QUESTION_START_PATTERN", None)

    try:
        def ocr_progress(current: int, total: int, page_no: int, source: str) -> None:
            if progress:
                progress("ocr", current, total, f"Page {page_no}: {source}")

        pages = extract_pages(
            pdf,
            config.ocr,
            selected_pages=selected_pages,
            progress=ocr_progress,
        )

        question_count = 0
        skipped_blocks = 0
        duplicate_count = 0
        ocr_pages = 0
        progress_step = max(1, len(pages) // 100)

        for index, page in enumerate(pages, start=1):
            if page.source == "ocr":
                ocr_pages += 1
            cleaned_page = clean_page(page.text)
            database.add_page(run_id, page, cleaned_page)

            for block in split_blocks(cleaned_page, question_start_pattern):
                parsed = parse_block(block)
                if not parsed:
                    skipped_blocks += 1
                    continue

                question_text = clean_text(parsed.question)
                options = [clean_text(option) for option in parsed.options if option.strip()]
                answer = clean_text(parsed.answer) if parsed.answer else ""

                if len(question_text) < config.min_question_length:
                    skipped_blocks += 1
                    continue
                if len(question_text) > config.max_question_length and question_text.count("?") > 3:
                    skipped_blocks += 1
                    continue

                topic = profile.topic_for(question_text)
                if not topic:
                    if include_unmatched:
                        topic = fallback_topic
                    else:
                        skipped_blocks += 1
                        continue
                if selected_topics is not None and topic not in selected_topics:
                    skipped_blocks += 1
                    continue

                key = _dedupe_key(question_text)
                if not config.deduplicate:
                    key = f"{page.page_no}:{question_count}:{key}"
                item = Question(
                    page_no=page.page_no,
                    topic=topic,
                    question=question_text,
                    options=options[:4],
                    answer=answer,
                    confidence=confidence_score(question_text, options[:4], answer, page.source),
                    raw_block=block,
                    source_file=str(pdf),
                    dedupe_key=key,
                )
                if database.add_question(run_id, item):
                    question_count += 1
                else:
                    duplicate_count += 1

            if index % 10 == 0:
                database.commit()
            if progress and (
                index == 1
                or index == len(pages)
                or index % progress_step == 0
            ):
                progress(
                    "parse",
                    index,
                    len(pages),
                    f"Page {page.page_no}: {question_count} questions",
                )

        database.finish_run(
            run_id,
            total_pages=total_pages,
            ocr_pages=ocr_pages,
            question_count=question_count,
            skipped_blocks=skipped_blocks,
            duplicate_count=duplicate_count,
        )
        topic_order = list(getattr(profile, "TOPIC_ORDER", []))
        outputs = export_all(
            database,
            run_id,
            output_dir,
            topic_order,
            title=pdf.stem.replace("_", " "),
        )
        result = PipelineResult(
            run_id=run_id,
            source_file=str(pdf),
            profile=profile_name,
            total_pages=total_pages,
            ocr_pages=ocr_pages,
            question_count=question_count,
            skipped_blocks=skipped_blocks,
            duplicate_count=duplicate_count,
            topic_counts=database.topic_counts(run_id),
            db_path=str(db_file),
            outputs=outputs,
        )
        return result
    finally:
        database.close()
