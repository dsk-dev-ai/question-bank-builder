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
from .pdf import missing_tools
from .pipeline import run_pipeline
from .storage import Database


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

    summary = sub.add_parser("summary", help="Show a run summary.")
    summary.add_argument("--db", type=Path, required=True)
    summary.add_argument("--run", type=int, help="Run ID (default: latest).")
    summary.add_argument("--json", action="store_true")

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
    if args.json:
        print(json.dumps(result.__dict__, ensure_ascii=False, indent=2))
        return 0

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
        print(f"Profile: {run['profile']}")
        print(f"Questions: {run['question_count']}  Pages: {run['total_pages']}  OCR: {run['ocr_pages']}")
        print(f"Started: {run['started_at']}  Finished: {run['finished_at']}")
        print(f"Reviewed: {review['reviewed']} / {review['total']}  Pending: {review['pending']}")
        for topic, count in topics.items():
            print(f"  {topic}: {count}")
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
        if args.command == "summary":
            return command_summary(args)
        if args.command == "gui":
            return command_gui(args)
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
