from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass(slots=True)
class OCRConfig:
    mode: str = "auto"
    dpi: int = 300
    lang: str = "mar+eng"
    min_chars: int = 40
    workers: int = max(1, min(8, (os.cpu_count() or 2) - 1))
    psm: int = 6


@dataclass(slots=True)
class PipelineConfig:
    profile: str = "maths"
    output_dir: Path = Path("output")
    ocr: OCRConfig = field(default_factory=OCRConfig)
    min_question_length: int = 12
    max_question_length: int = 700
    max_pipes: int = 1
    deduplicate: bool = True
    page_range: str | None = None
    topics: list[str] | None = None
    include_unmatched: bool | None = None
    confidence_review_threshold: float = 0.70

    @classmethod
    def from_yaml(cls, path: str | Path) -> "PipelineConfig":
        data: dict[str, Any] = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        ocr_data = data.pop("ocr", {}) or {}
        output_dir = Path(data.pop("output_dir", "output"))
        topics = data.pop("topics", None)
        if isinstance(topics, str):
            topics = [item.strip() for item in topics.split(",") if item.strip()]
        return cls(output_dir=output_dir, ocr=OCRConfig(**ocr_data), topics=topics, **data)

    def pages(self, total: int) -> list[int]:
        return parse_page_range(self.page_range, total)


def parse_page_range(value: str | None, total: int) -> list[int]:
    if not value or value.strip().lower() in {"all", "*"}:
        return list(range(1, total + 1))

    pages: set[int] = set()
    for chunk in value.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "-" in chunk:
            start_s, end_s = chunk.split("-", 1)
            start = int(start_s) if start_s.strip() else 1
            end = int(end_s) if end_s.strip() else total
        else:
            start = end = int(chunk)
        for page in range(max(1, start), min(total, end) + 1):
            pages.add(page)
    return sorted(pages)
