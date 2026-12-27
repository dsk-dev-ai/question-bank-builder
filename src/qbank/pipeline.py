from __future__ import annotations

import hashlib
import inspect
import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .classification import load_profile
from .cleaning import clean_page, clean_text
from .config import OCRConfig, PipelineConfig
from .export import export_all
from .lifecycle import CancellationToken, ResumeValidationError, RunCancelled
from .models import PageText, PipelineResult, Question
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


def _sha256_file(path: Path, cancel_token: CancellationToken | None = None) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            if cancel_token is not None:
                cancel_token.raise_if_cancelled()
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), size


def _profile_fingerprint(profile: Any) -> str:
    digest = hashlib.sha256()
    candidates: list[Path] = []
    source = getattr(profile, "SOURCE", None)
    if source:
        candidates.append(Path(str(source)))
    if inspect.ismodule(profile):
        source_file = inspect.getsourcefile(profile)
        if source_file:
            candidates.append(Path(source_file))
    for candidate in candidates:
        try:
            if candidate.is_file():
                digest.update(candidate.read_bytes())
                return digest.hexdigest()
        except OSError:
            continue

    rules: list[Any] = []
    for rule in getattr(profile, "TOPICS", ()) or ():
        if hasattr(rule, "pattern"):
            pattern = getattr(rule.pattern, "pattern", str(rule.pattern))
            exclude = getattr(rule, "exclude", None)
            rules.append(
                [
                    getattr(rule, "name", ""),
                    pattern,
                    getattr(exclude, "pattern", None) if exclude is not None else None,
                    bool(getattr(rule, "requires_digit", False)),
                ]
            )
        elif isinstance(rule, (tuple, list)):
            rules.append(list(rule))
        else:
            rules.append(str(rule))
    fallback = {
        "name": str(getattr(profile, "NAME", "")),
        "topics": list(getattr(profile, "TOPIC_ORDER", []) or []),
        "include_unmatched": bool(getattr(profile, "INCLUDE_UNMATCHED", False)),
        "fallback_topic": str(getattr(profile, "FALLBACK_TOPIC", "")),
        "question_start_pattern": getattr(profile, "QUESTION_START_PATTERN", None),
        "rules": rules,
    }
    digest.update(
        json.dumps(fallback, ensure_ascii=False, sort_keys=True, default=str).encode(
            "utf-8"
        )
    )
    return digest.hexdigest()


def _config_payload(
    config: PipelineConfig,
    profile: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    profile_name = str(getattr(profile, "NAME", config.profile))
    include_unmatched = config.include_unmatched
    if include_unmatched is None:
        include_unmatched = bool(getattr(profile, "INCLUDE_UNMATCHED", False))
    topics = sorted(config.topics) if config.topics is not None else None
    relevant = {
        "schema": 1,
        "profile": profile_name,
        "profile_fingerprint": _profile_fingerprint(profile),
        "min_question_length": int(config.min_question_length),
        "max_question_length": int(config.max_question_length),
        "max_pipes": int(config.max_pipes),
        "deduplicate": bool(config.deduplicate),
        "page_range": config.page_range,
        "topics": topics,
        "include_unmatched": bool(include_unmatched),
        "fallback_topic": str(getattr(profile, "FALLBACK_TOPIC", "Unclassified")),
        "ocr": {
            "mode": config.ocr.mode,
            "dpi": int(config.ocr.dpi),
            "lang": config.ocr.lang,
            "min_chars": int(config.ocr.min_chars),
            "psm": int(config.ocr.psm),
        },
    }
    stored = json.loads(json.dumps(relevant, ensure_ascii=False))
    stored["profile_source"] = config.profile
    stored["output_dir"] = str(Path(config.output_dir).expanduser().resolve())
    stored["ocr"]["workers"] = int(config.ocr.workers)
    return relevant, stored


def _config_hash(relevant: dict[str, Any]) -> str:
    encoded = json.dumps(
        relevant,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _config_from_stored(
    payload: dict[str, Any],
    *,
    output_dir: str | Path | None = None,
) -> PipelineConfig:
    if not isinstance(payload, dict):
        raise ResumeValidationError("Stored run configuration is not valid.")
    ocr_data = payload.get("ocr")
    if not isinstance(ocr_data, dict):
        raise ResumeValidationError("Stored run OCR configuration is missing.")
    try:
        ocr = OCRConfig(
            mode=str(ocr_data.get("mode", "auto")),
            dpi=int(ocr_data.get("dpi", 300)),
            lang=str(ocr_data.get("lang", "mar+eng")),
            min_chars=int(ocr_data.get("min_chars", 40)),
            workers=int(ocr_data.get("workers", 1)),
            psm=int(ocr_data.get("psm", 6)),
        )
        topics = payload.get("topics")
        config = PipelineConfig(
            profile=str(
                payload.get("profile_source")
                or payload.get("profile")
                or "maths"
            ),
            output_dir=Path(
                str(
                    output_dir
                    if output_dir is not None
                    else payload.get("output_dir", "output")
                )
            ),
            ocr=ocr,
            min_question_length=int(payload.get("min_question_length", 12)),
            max_question_length=int(payload.get("max_question_length", 700)),
            max_pipes=int(payload.get("max_pipes", 1)),
            deduplicate=bool(payload.get("deduplicate", True)),
            page_range=payload.get("page_range"),
            topics=[str(item) for item in topics] if isinstance(topics, list) else None,
            include_unmatched=payload.get("include_unmatched"),
        )
    except (TypeError, ValueError) as exc:
        raise ResumeValidationError(
            f"Stored run configuration could not be loaded: {exc}"
        ) from exc
    return config


def _error_message(exc: BaseException) -> str:
    detail = str(exc).strip()
    if detail:
        return f"{type(exc).__name__}: {detail}"
    return type(exc).__name__


def _annotate_exception(
    exc: BaseException,
    run_id: int | None,
    db_file: Path | None,
) -> None:
    if run_id is None:
        return
    try:
        exc.run_id = run_id
        if db_file is not None:
            exc.db_path = str(db_file)
    except (AttributeError, TypeError):
        pass


def _page_count(pdf: Path, cancel_token: CancellationToken | None) -> int:
    if cancel_token is None:
        return page_count(pdf)
    return page_count(pdf, cancel_token=cancel_token)


def _extract_pages(
    pdf: Path,
    config: PipelineConfig,
    *,
    selected_pages: list[int],
    progress: Callable[[int, int, int, str], None],
    cancel_token: CancellationToken | None,
) -> list[PageText]:
    kwargs: dict[str, Any] = {
        "selected_pages": selected_pages,
        "progress": progress,
    }
    if cancel_token is not None:
        kwargs["cancel_token"] = cancel_token
    return extract_pages(pdf, config.ocr, **kwargs)


def run_pipeline(
    pdf_path: str | Path,
    config: PipelineConfig | None,
    *,
    progress: ProgressCallback | None = None,
    db_path: str | Path | None = None,
    resume_run_id: int | None = None,
    cancel_token: CancellationToken | None = None,
) -> PipelineResult:
    pdf = Path(pdf_path).expanduser().resolve()
    if not pdf.exists():
        raise FileNotFoundError(f"PDF not found: {pdf}")
    if resume_run_id is not None and db_path is None and config is None:
        raise ValueError("A database path is required when resuming a run.")
    if resume_run_id is None and config is None:
        raise ValueError("A pipeline configuration is required for a new run.")

    output_dir: Path | None = None
    db_file: Path | None = None
    if config is not None:
        output_dir = Path(config.output_dir).expanduser().resolve()
        if db_path is None and resume_run_id is None:
            output_dir.mkdir(parents=True, exist_ok=True)
            db_file = output_dir / "project.sqlite"
        elif db_path is not None:
            db_file = Path(db_path).expanduser().resolve()
    if db_path is not None:
        db_file = Path(db_path).expanduser().resolve()
    if db_file is None:
        raise ValueError("A database path is required.")

    profile: Any | None = None
    profile_name = str(config.profile) if config is not None else ""
    config_json = ""
    config_hash = ""
    source_hash = ""
    source_size = 0
    if config is not None:
        profile = load_profile(config.profile)
        profile_name = str(getattr(profile, "NAME", config.profile))
        relevant, stored = _config_payload(config, profile)
        config_json = json.dumps(stored, ensure_ascii=False, indent=2)
        config_hash = _config_hash(relevant)
        source_hash, source_size = _sha256_file(pdf, cancel_token)

    database = Database(db_file)
    run_id: int | None = resume_run_id
    claimed = False
    current_stage = "validation"
    try:
        total_pages: int
        selected_pages: list[int]
        pages_to_process: list[int]
        question_count = 0
        skipped_blocks = 0
        duplicate_count = 0
        ocr_pages = 0

        if resume_run_id is not None:
            existing = database.get_run(resume_run_id)
            if existing is None:
                raise ResumeValidationError(
                    f"Run {resume_run_id} was not found in {db_file}."
                )
            if config is None:
                try:
                    stored_payload = json.loads(str(existing.get("config_json") or ""))
                except (TypeError, ValueError) as exc:
                    raise ResumeValidationError(
                        "This run does not contain saved configuration metadata and "
                        "cannot be safely resumed. Start a new extraction run; the "
                        "existing run and its data have been preserved."
                    ) from exc
                config = _config_from_stored(stored_payload)
                output_dir = Path(config.output_dir).expanduser().resolve()
                profile = load_profile(config.profile)
                profile_name = str(getattr(profile, "NAME", config.profile))
                relevant, stored = _config_payload(config, profile)
                config_json = json.dumps(stored, ensure_ascii=False, indent=2)
                config_hash = _config_hash(relevant)
                source_hash, source_size = _sha256_file(pdf, cancel_token)
            assert profile is not None
            status = str(existing.get("status") or "running")
            if status == "completed":
                raise ResumeValidationError(
                    f"Run {resume_run_id} is already completed and will not be "
                    "processed again."
                )
            if status == "running":
                raise ResumeValidationError(
                    f"Run {resume_run_id} is still marked as running. If no other "
                    "process is active, reopen the database to recover it, then retry."
                )
            if status not in {"failed", "cancelled"}:
                raise ResumeValidationError(
                    f"Run {resume_run_id} has unsupported state '{status}'."
                )
            if not existing.get("source_hash") or not existing.get("config_hash"):
                raise ResumeValidationError(
                    f"Run {resume_run_id} predates source/config fingerprinting and "
                    "cannot be safely resumed. Start a new run; the existing run has "
                    "been preserved."
                )
            if existing.get("source_hash") != source_hash or int(
                existing.get("source_size") or 0
            ) != source_size:
                raise ResumeValidationError(
                    "The selected PDF does not match the interrupted run "
                    "(content hash or size changed). The existing run was preserved; "
                    "start a new run for the changed PDF."
                )
            if existing.get("config_hash") != config_hash:
                raise ResumeValidationError(
                    "The current processing configuration does not match the "
                    "interrupted run. The existing run was preserved; restore the "
                    "original settings or start a new run."
                )
            total_pages = _page_count(pdf, cancel_token)
            stored_total = int(existing.get("total_pages") or 0)
            if stored_total and stored_total != total_pages:
                raise ResumeValidationError(
                    "The PDF page count no longer matches the interrupted run. "
                    "The existing run was preserved."
                )
            selected_pages = config.pages(total_pages)
            if not selected_pages:
                raise ResumeValidationError("The selected page range is empty.")
            processed_pages = database.processed_page_numbers(resume_run_id)
            if not processed_pages.issubset(set(selected_pages)):
                raise ResumeValidationError(
                    "Stored page checkpoints do not match the current page range. "
                    "The existing run was preserved; start a new run."
                )
            if any(page_no < 1 or page_no > total_pages for page_no in processed_pages):
                raise ResumeValidationError(
                    "Stored page checkpoints are outside the PDF page range. "
                    "The existing run was preserved."
                )
            stats = database.page_stats(resume_run_id)
            current_stage = "validation"
            database.mark_run_running(resume_run_id)
            claimed = True
            database.set_run_total_pages(resume_run_id, total_pages)
            pages_to_process = [
                page_no for page_no in selected_pages if page_no not in processed_pages
            ]
            question_count = int(stats["question_count"])
            skipped_blocks = int(stats["skipped_blocks"])
            duplicate_count = int(stats["duplicate_count"])
            ocr_pages = int(stats["ocr_pages"])
            run_id = resume_run_id
        else:
            assert config is not None
            assert profile is not None
            assert output_dir is not None
            run_id = database.create_run(
                str(pdf),
                profile_name,
                source_hash=source_hash,
                source_size=source_size,
                config_json=config_json,
                config_hash=config_hash,
            )
            claimed = True
            current_stage = "extraction"
            total_pages = _page_count(pdf, cancel_token)
            selected_pages = config.pages(total_pages)
            if not selected_pages:
                raise ValueError("The selected page range is empty.")
            database.set_run_total_pages(run_id, total_pages)
            pages_to_process = list(selected_pages)

        assert profile is not None
        assert config is not None
        assert output_dir is not None
        selected_topics = set(config.topics) if config.topics is not None else None
        include_unmatched = config.include_unmatched
        if include_unmatched is None:
            include_unmatched = bool(getattr(profile, "INCLUDE_UNMATCHED", False))
        fallback_topic = str(getattr(profile, "FALLBACK_TOPIC", "Unclassified"))
        question_start_pattern = getattr(profile, "QUESTION_START_PATTERN", None)

        current_stage = "extraction"

        def ocr_progress(current: int, total: int, page_no: int, source: str) -> None:
            nonlocal current_stage
            current_stage = "ocr"
            if progress:
                progress("ocr", current, total, f"Page {page_no}: {source}")

        pages: list[PageText]
        if pages_to_process:
            pages = _extract_pages(
                pdf,
                config,
                selected_pages=pages_to_process,
                progress=ocr_progress,
                cancel_token=cancel_token,
            )
            if sorted(page.page_no for page in pages) != sorted(pages_to_process):
                raise RuntimeError(
                    "PDF extraction did not return all requested pages."
                )
        else:
            pages = []

        progress_step = max(1, len(pages) // 100)
        for index, page in enumerate(pages, start=1):
            if cancel_token is not None:
                cancel_token.raise_if_cancelled()
            current_stage = "parsing"
            cleaned_page = clean_page(page.text)
            page_question_count = 0
            page_skipped = 0
            page_duplicates = 0

            for block in split_blocks(cleaned_page, question_start_pattern):
                current_stage = "parsing"
                if cancel_token is not None:
                    cancel_token.raise_if_cancelled()
                parsed = parse_block(block)
                if not parsed:
                    page_skipped += 1
                    continue

                question_text = clean_text(parsed.question)
                options = [
                    clean_text(option) for option in parsed.options if option.strip()
                ]
                answer = clean_text(parsed.answer) if parsed.answer else ""

                if len(question_text) < config.min_question_length:
                    page_skipped += 1
                    continue
                if (
                    len(question_text) > config.max_question_length
                    and question_text.count("?") > 3
                ):
                    page_skipped += 1
                    continue

                current_stage = "classification"
                topic = profile.topic_for(question_text)
                if not topic:
                    if include_unmatched:
                        topic = fallback_topic
                    else:
                        page_skipped += 1
                        continue
                if selected_topics is not None and topic not in selected_topics:
                    page_skipped += 1
                    continue

                key = _dedupe_key(question_text)
                if not config.deduplicate:
                    key = f"{page.page_no}:{question_count + page_question_count}:{key}"
                item = Question(
                    page_no=page.page_no,
                    topic=topic,
                    question=question_text,
                    options=options[:4],
                    answer=answer,
                    confidence=confidence_score(
                        question_text, options[:4], answer, page.source
                    ),
                    raw_block=block,
                    source_file=str(pdf),
                    dedupe_key=key,
                )
                current_stage = "database"
                if database.add_question(run_id, item):
                    page_question_count += 1
                else:
                    page_duplicates += 1

            current_stage = "database"
            database.save_page_progress(
                run_id,
                page,
                cleaned_page,
                question_count=page_question_count,
                skipped_blocks=page_skipped,
                duplicate_count=page_duplicates,
            )
            question_count += page_question_count
            skipped_blocks += page_skipped
            duplicate_count += page_duplicates
            if page.source == "ocr":
                ocr_pages += 1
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

        current_stage = "export"
        topic_order = list(getattr(profile, "TOPIC_ORDER", []))
        outputs = export_all(
            database,
            run_id,
            output_dir,
            topic_order,
            title=pdf.stem.replace("_", " "),
            allow_incomplete=True,
            mark_partial=False,
        )
        current_stage = "database"
        database.finish_run(
            run_id,
            total_pages=total_pages,
            ocr_pages=ocr_pages,
            question_count=question_count,
            skipped_blocks=skipped_blocks,
            duplicate_count=duplicate_count,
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
            status="completed",
        )
        return result
    except RunCancelled as exc:
        database.rollback()
        if claimed and run_id is not None:
            try:
                database.cancel_run(
                    run_id,
                    reason=str(exc) or "Cancelled by user.",
                )
            except Exception:
                logger.exception("Could not record cancelled state for run %s", run_id)
            exc.run_id = run_id
            exc.db_path = str(db_file)
        raise
    except KeyboardInterrupt:
        database.rollback()
        if claimed and run_id is not None:
            try:
                database.cancel_run(run_id, reason="Interrupted by user.")
            except Exception:
                logger.exception("Could not record cancelled state for run %s", run_id)
        raise
    except Exception as exc:
        database.rollback()
        _annotate_exception(exc, run_id, db_file)
        if claimed and run_id is not None:
            stage = getattr(exc, "stage", None) or current_stage
            try:
                database.fail_run(
                    run_id,
                    stage=str(stage),
                    message=_error_message(exc),
                )
            except Exception:
                logger.exception("Could not record failed state for run %s", run_id)
        raise
    finally:
        database.close()


def resume_pipeline(
    run_id: int,
    *,
    db_path: str | Path,
    output_dir: str | Path | None = None,
    progress: ProgressCallback | None = None,
    cancel_token: CancellationToken | None = None,
) -> PipelineResult:
    db_file = Path(db_path).expanduser().resolve()
    with Database(db_file) as database:
        run = database.get_run(run_id)
    if run is None:
        raise ResumeValidationError(f"Run {run_id} was not found in {db_file}.")
    raw_config = run.get("config_json")
    try:
        payload = json.loads(str(raw_config or ""))
    except (TypeError, ValueError) as exc:
        raise ResumeValidationError(
            "This run does not contain saved configuration metadata and cannot be "
            "safely resumed. Start a new extraction run; the existing run has been "
            "preserved."
        ) from exc
    config = _config_from_stored(payload, output_dir=output_dir)
    source = Path(str(run["source_file"])).expanduser()
    return run_pipeline(
        source,
        config,
        progress=progress,
        db_path=db_file,
        resume_run_id=run_id,
        cancel_token=cancel_token,
    )
