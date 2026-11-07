from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable

import yaml

DEFAULT_BLACKLIST = [
    "Question ID",
    "Question Type",
    "Chosen Option",
    "Status :",
    "Copyright",
    "Report each question",
]


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower())
    return slug.strip("-") or "custom-subject"


def keyword_pattern(keywords: Iterable[str]) -> str:
    escaped: list[str] = []
    seen: set[str] = set()
    for item in keywords:
        keyword = item.strip()
        if not keyword or keyword.lower() in seen:
            continue
        seen.add(keyword.lower())
        escaped.append(re.escape(keyword))
    if not escaped:
        raise ValueError("At least one non-empty keyword is required.")
    return "(?:" + "|".join(escaped) + ")"


def write_keyword_profile(
    path: str | Path,
    *,
    name: str,
    description: str,
    topics: list[dict[str, Any]],
    include_unmatched: bool = False,
    fallback_topic: str = "Other / Unclassified",
) -> Path:
    label = name.strip()
    if not label:
        raise ValueError("Subject name is required.")
    if not topics:
        raise ValueError("At least one topic is required.")

    rules: list[dict[str, Any]] = []
    for item in topics:
        topic = str(item.get("name", "")).strip()
        keywords = item.get("keywords", [])
        if not topic:
            raise ValueError("Every topic needs a name.")
        if isinstance(keywords, str):
            keywords = [part for part in re.split(r"[,;\n]+", keywords)]
        rules.append(
            {
                "name": topic,
                "pattern": keyword_pattern(keywords),
                "requires_digit": bool(item.get("requires_digit", False)),
            }
        )

    slug = slugify(label)
    data = {
        "name": slug,
        "label": label,
        "description": description.strip() or f"{label} custom keyword profile.",
        "include_unmatched": bool(include_unmatched),
        "fallback_topic": fallback_topic.strip() or "Other / Unclassified",
        "requires_digit": False,
        "min_question_length": 12,
        "max_question_length": 1000,
        "max_pipes": 2,
        "blacklist": list(DEFAULT_BLACKLIST),
        "topics": rules,
    }
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return target
