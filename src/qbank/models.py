from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class PageText:
    page_no: int
    text: str
    source: str = "text"
    raw_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ParsedQuestion:
    question: str
    options: list[str] = field(default_factory=list)
    answer: str = ""


@dataclass(slots=True)
class Question:
    page_no: int
    topic: str
    question: str
    options: list[str] = field(default_factory=list)
    answer: str = ""
    confidence: float = 0.0
    raw_block: str = ""
    source_file: str = ""
    dedupe_key: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class PipelineResult:
    run_id: int
    source_file: str
    profile: str
    total_pages: int
    ocr_pages: int
    question_count: int
    skipped_blocks: int
    duplicate_count: int
    topic_counts: dict[str, int]
    db_path: str
    outputs: dict[str, str]
    status: str = "completed"
