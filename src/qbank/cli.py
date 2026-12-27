from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .classification import discover_profiles, load_profile
from .config import PipelineConfig
from .export import export_all
from .lifecycle import RunCancelled
from .pdf import missing_tools
from .pipeline import resume_pipeline, run_pipeline
from .storage import Database, check_database, restore_database


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="qbank",
        description="Offline question-bank extraction from PDFs.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="Show detailed logs.")

    sub = parser.add_subparsers(dest="command", required=True)

    extract = sub.add_parser("extract", help="Extract questions from a PDF.")
    extract.add_argument("pdf", type=Path)
    extract.add_argument("-o", "--out", type=Path, help="Output directory.")
    extract.add_argument("--config", type=Path, help="Optional YAML config file.")
    extract.add_argument(
        "--profile",
        "--subject",
        dest="profile",
        help="Subject/profile name or YAML path (default: maths).",
    )
    extract.add_argument("--db", type=Path, help="SQLite database path.")
    extract.add_argument("--ocr-mode", choices=["auto", "always", "never"])
    extract.add_argument("--dpi", type=int)
    extract.add_argument("--lang")
    extract.add_argument("--workers", type=int)
    extract.add_argument("--min-chars", type=int)
    extract.add_argument("--min-question-length", type=int)
    extract.add_argument("--page-range", help="Pages to process, e.g. 1-20,25,30-35.")
    extract.add_argument("--topics", help="Comma-separated topic names to keep.")
    unmatched = extract.add_mutually_exclusive_group()
    unmatched.add_argument(
        "--include-unmatched",
        dest="include_unmatched",
        action="store_true",
        default=None,
        help="Keep questions that match no topic under the fallback topic.",
    )
    unmatched.add_argument(
        "--skip-unmatched",
        dest="include_unmatched",
        action="store_false",
        help="Drop questions that match no topic.",
    )
    extract.add_argument("--no-dedupe", action="store_true", help="Keep duplicate questions.")
    extract.add_argument("--json", action="store_true", help="Print result as JSON.")

    profiles = sub.add_parser("profiles", help="List available subjects and topics.")
    profiles.add_argument("name", nargs="?", help="Show one profile by name.")
    profiles.add_argument("--json", action="store_true")

    export = sub.add_parser("export", help="Re-export an existing database.")
    export.add_argument("--db", type=Path, required=True)
    export.add_argument("-o", "--out", type=Path, required=True)
    export.add_argument("--run", type=int, help="Run ID (default: latest).")
    export.add_argument("--profile", help="Profile used for section ordering.")
    export.add_argument("--title", default="Question Bank")
    export.add_argument(
        "--reviewed-only",
        action="store_true",
        help="Export only questions marked reviewed.",
    )
    export.add_argument(
        "--allow-partial",
        action="store_true",
        help="Explicitly export a failed, cancelled, or unfinished run with a warning file.",
    )

    resume = sub.add_parser("resume", help="Safely resume a failed or cancelled run.")
    resume.add_argument("--db", type=Path, required=True)
    resume.add_argument("--run", type=int, help="Run ID (default: latest incomplete run).")
    resume.add_argument("-o", "--out", type=Path, help="Override output directory.")
    resume.add_argument("--json", action="store_true")

    summary = sub.add_parser("summary", help="Show a run summary.")
    summary.add_argument("--db", type=Path, required=True)
    summary.add_argument("--run", type=int, help="Run ID (default: latest).")
    summary.add_argument("--json", action="store_true")

    backup = sub.add_parser("backup", help="Create and verify a database backup.")
    backup.add_argument("--db", type=Path, required=True)
    backup.add_argument("-o", "--out", type=Path, help="Backup file path.")
    backup.add_argument("--json", action="store_true")

    restore = sub.add_parser("restore", help="Restore a database from a verified backup.")
    restore.add_argument("backup", type=Path)
    restore.add_argument("--db", type=Path, required=True, help="Database path to restore into.")
    restore.add_argument("--json", action="store_true")

    check = sub.add_parser("check", help="Check database integrity and schema version.")
    check.add_argument("--db", type=Path, required=True)
    check.add_argument("--json", action="store_true")

    gui = sub.add_parser("gui", help="Launch the desktop application.")
    gui.add_argument("pdf", nargs="?", type=Path, help="Optional PDF to pre-select.")

    return parser


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )


def _config_from_args(args: argparse.Namespace) -> PipelineConfig:
    config = PipelineConfig.from_yaml(args.config) if args.config else PipelineConfig()
    if args.out is not None:
        config.output_dir = args.out
    if args.profile:
        config.profile = args.profile
    if args.ocr_mode:
        config.ocr.mode = args.ocr_mode
    if args.dpi:
        config.ocr.dpi = args.dpi
    if args.lang:
        config.ocr.lang = args.lang
    if args.workers:
        config.ocr.workers = args.workers
    if args.min_chars is not None:
        config.ocr.min_chars = args.min_chars
    if args.min_question_length is not None:
        config.min_question_length = args.min_question_length
    if args.page_range:
        config.page_range = args.page_range
    if args.topics:
        config.topics = [item.strip() for item in args.topics.split(",") if item.strip()]
    if args.include_unmatched is not None:
        config.include_unmatched = args.include_unmatched
    if args.no_dedupe:
        config.deduplicate = False
    return config


def _print_extract_result(result: object, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
        return
    print(f"Status: {result.status}")
    print(f"Subject: {result.profile}")
    print(f"Pages: {result.total_pages} (OCR pages: {result.ocr_pages})")
    print(f"Questions: {result.question_count} (duplicates skipped: {result.duplicate_count})")
    print(f"Skipped blocks: {result.skipped_blocks}")
    print("Topics:")
    for topic, count in result.topic_counts.items():
        print(f"  {topic}: {count}")
    print("Outputs:")
    for kind, path in result.outputs.items():
        print(f"  {kind}: {path}")
    print(f"Database: {result.db_path}")


def command_extract(args: argparse.Namespace) -> int:
    config = _config_from_args(args)
    missing = missing_tools(config.ocr.mode)
    if missing:
        raise RuntimeError(
            "Missing required tools: "
            + ", ".join(missing)
            + ". Install Poppler and Tesseract (with mar and eng data)."
        )
    result = run_pipeline(args.pdf, config, db_path=args.db)
    _print_extract_result(result, as_json=args.json)
    return 0


def command_resume(args: argparse.Namespace) -> int:
    run_id = args.run
    if run_id is None:
        with Database(args.db) as database:
            incomplete = database.list_incomplete_runs()
        if not incomplete:
            print("No incomplete run was found in the database.", file=sys.stderr)
            return 1
        run_id = int(incomplete[0]["id"])
    result = resume_pipeline(
        run_id,
        db_path=args.db,
        output_dir=args.out,
    )
    _print_extract_result(result, as_json=args.json)
    return 0


def command_profiles(args: argparse.Namespace) -> int:
    profiles = discover_profiles()
    if args.name:
        matches = [info for info in profiles if info.name == args.name]
        if not matches:
            profile = load_profile(args.name)
            info = getattr(profile, "to_info", lambda: None)()
            if info is None:
                from .classification import ProfileInfo

                info = ProfileInfo(
                    name=profile.NAME,
                    label=getattr(profile, "LABEL", profile.NAME),
                    description=getattr(profile, "DESCRIPTION", ""),
                    topics=tuple(getattr(profile, "TOPIC_ORDER", [])),
                    include_unmatched=bool(getattr(profile, "INCLUDE_UNMATCHED", False)),
                    source="file",
                )
            profiles = [info]
        else:
            profiles = matches

    if args.json:
        print(json.dumps([asdict(info) for info in profiles], ensure_ascii=False, indent=2))
        return 0

    for info in profiles:
        print(f"{info.name}: {info.label}")
        if info.description:
            print(f"  {info.description}")
        print(f"  unmatched: {'kept' if info.include_unmatched else 'dropped'}  source: {info.source}")
        for topic in info.topics:
            print(f"  - {topic}")
    return 0


def command_export(args: argparse.Namespace) -> int:
    with Database(args.db) as database:
        run = database.get_run(args.run) if args.run else database.latest_run()
        if not run:
            print("No run found in the database.", file=sys.stderr)
            return 1
        profile = load_profile(args.profile or run["profile"])
        topic_order = list(getattr(profile, "TOPIC_ORDER", []))
        outputs = export_all(
            database,
            int(run["id"]),
            args.out,
            topic_order,
            title=args.title,
            reviewed_only=args.reviewed_only,
            allow_incomplete=bool(args.allow_partial),
        )
        if args.reviewed_only:
            review = database.review_counts(int(run["id"]))
            count = review["reviewed"]
            count_label = f"{count} reviewed question{'' if count == 1 else 's'}"
        else:
            count = int(run["question_count"])
            count_label = f"{count} question{'' if count == 1 else 's'}"
    print(f"Exported run {run['id']} ({count_label}):")
    for kind, path in outputs.items():
        print(f"  {kind}: {path}")
    if "warning" in outputs:
        print("WARNING: partial run export; see EXPORT_WARNING.txt.", file=sys.stderr)
    return 0


def command_summary(args: argparse.Namespace) -> int:
    with Database(args.db) as database:
        run = database.get_run(args.run) if args.run else database.latest_run()
        if not run:
            print("No run found in the database.", file=sys.stderr)
            return 1
        topics = database.topic_counts(int(run["id"]))
        review = database.review_counts(int(run["id"]))
    payload = {"run": run, "topics": topics, "review": review}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Run {run['id']}: {run['source_file']}")
        print(f"Status: {run.get('status', 'unknown')}")
        print(f"Profile: {run['profile']}")
        print(f"Questions: {run['question_count']}  Pages: {run['total_pages']}  OCR: {run['ocr_pages']}")
        print(f"Started: {run['started_at']}  Finished: {run['finished_at']}")
        if run.get("error_stage") or run.get("error_message"):
            print(f"Error stage: {run.get('error_stage') or ''}")
            print(f"Error: {run.get('error_message') or ''}")
        if run.get("recovery_reason"):
            print(f"Recovery: {run.get('recovery_reason')}")
        if run.get("resume_count"):
            print(f"Resumes: {run.get('resume_count')}")
        print(f"Reviewed: {review['reviewed']} / {review['total']}  Pending: {review['pending']}")
        for topic, count in topics.items():
            print(f"  {topic}: {count}")
    return 0


def command_backup(args: argparse.Namespace) -> int:
    db_path = args.db.expanduser()
    if not db_path.is_file():
        print(f"Database not found: {db_path}", file=sys.stderr)
        return 1
    with Database(db_path) as database:
        destination = database.backup(args.out)
    payload = {"database": str(db_path), "backup": str(destination)}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Backup created and verified: {destination}")
    return 0


def command_restore(args: argparse.Namespace) -> int:
    backup = args.backup.expanduser()
    target = args.db.expanduser()
    safety = restore_database(backup, target)
    payload = {
        "backup": str(backup),
        "database": str(target),
        "previous_database": str(safety) if safety is not None else None,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Restored {target} from {backup}.")
        if safety is not None:
            print(f"Previous database preserved at: {safety}")
    return 0


def command_check(args: argparse.Namespace) -> int:
    info = check_database(args.db)
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print(f"Database: {info['path']}")
        print(f"Schema version: {info['schema_version']}")
        print(f"Integrity: {info['integrity']}")
    return 0


def command_gui(args: argparse.Namespace) -> int:
    from .desktop.app import main as gui_main

    return gui_main(args.pdf)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(getattr(args, "verbose", False))
    try:
        if args.command == "extract":
            return command_extract(args)
        if args.command == "profiles":
            return command_profiles(args)
        if args.command == "export":
            return command_export(args)
        if args.command == "resume":
            return command_resume(args)
        if args.command == "summary":
            return command_summary(args)
        if args.command == "backup":
            return command_backup(args)
        if args.command == "restore":
            return command_restore(args)
        if args.command == "check":
            return command_check(args)
        if args.command == "gui":
            return command_gui(args)
    except RunCancelled as exc:
        print(f"Cancelled: {exc}", file=sys.stderr)
        return 130
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130
    except Exception as exc:
        logging.getLogger(__name__).debug("Command failed", exc_info=True)
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    parser.error("Unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
