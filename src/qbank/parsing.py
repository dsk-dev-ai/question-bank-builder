from __future__ import annotations

import re

from .models import ParsedQuestion

META_PATTERNS = (
    r"Question\s*Type\s*:.*$",
    r"Question\s*ID\s*:.*$",
    r"Option\s*\d+\s*ID\s*:.*$",
    r"Status\s*:.*$",
    r"Chosen\s*Option\s*:.*$",
    r"Marks\s*:.*$",
    r"Section\s*:.*$",
    r"Section\s+\d+.*$",
)

OPTION_MARKER_RE = re.compile(r"^\s*([1-4]|[A-Da-d])\s*[\.\)\|:]\s*")
OPTION_END_RE = re.compile(
    r"^\s*(?:Chosen\s*Option|Status|Answer|Ans|Solution|Explanation|Section)\b",
    re.I,
)


def strip_meta(line: str) -> str:
    for pattern in META_PATTERNS:
        line = re.sub(pattern, "", line, flags=re.I)
    return line.strip()


def is_option_marker(text: str) -> bool:
    return bool(OPTION_MARKER_RE.match(text))


def option_marker_num(text: str) -> int | None:
    match = OPTION_MARKER_RE.match(text)
    if not match:
        return None
    value = match.group(1)
    if value.isdigit():
        return int(value)
    return "ABCD".index(value.upper()) + 1


def _strip_option_marker(text: str) -> str:
    return re.sub(r"^\s*(?:[1-4]|[A-Da-d])\s*[\.\)\|:]\s*", "", text).strip()


def split_blocks(page_text: str, start_pattern: str | None = None) -> list[str]:
    pattern = start_pattern or r"(?m)(?=^(?:Q\.|Question\b|प्रश्न\b))"
    parts = re.split(pattern, page_text)
    blocks: list[str] = []
    for part in parts:
        block = part.strip()
        if not re.match(r"^(?:Q\.|Question\b|प्रश्न\b)", block):
            continue
        if block.startswith(("Question Type", "Question ID", "प्रश्न प्रकार", "प्रश्न आयडी")):
            continue
        blocks.append(block)
    return blocks


def parse_block(block: str) -> ParsedQuestion | None:
    lines = [line.strip() for line in block.splitlines() if line.strip()]
    if not lines:
        return None

    first = re.sub(
        r"^\s*(?:Q\.\s*|Question\s*[:\|]?\s*|प्रश्न\s*(?:क्र\.?)?\s*\d*\s*[\.\):\|]?\s*)",
        "",
        lines[0],
        flags=re.I,
    )
    first = re.sub(r"^\d+\.?\s*", "", first)
    lines[0] = first

    options_idx = next(
        (i for i, text in enumerate(lines) if text.lower().startswith("options:")),
        None,
    )
    answer_idx = next(
        (i for i, text in enumerate(lines) if re.match(r"^\s*Ans\b", text)),
        None,
    )

    if options_idx is not None:
        return _parse_explicit_options(lines, options_idx, block)
    if answer_idx is not None:
        return _parse_answer_style(lines, answer_idx, block)
    return ParsedQuestion(question=" ".join(strip_meta(x) for x in lines if strip_meta(x)))


def _parse_explicit_options(lines: list[str], options_idx: int, block: str) -> ParsedQuestion:
    question_lines = lines[:options_idx]
    option_lines = lines[options_idx + 1 :]

    end = len(option_lines)
    for i, text in enumerate(option_lines):
        if OPTION_END_RE.match(text):
            end = i
            break
    option_lines = option_lines[:end]

    question = " ".join(strip_meta(x) for x in question_lines if strip_meta(x))
    options: list[str] = []
    current: str | None = None
    for text in option_lines:
        if is_option_marker(text):
            if current is not None:
                options.append(current)
            current = _strip_option_marker(text)
        elif current is not None:
            current = f"{current} {text}".strip()
    if current is not None:
        options.append(current)

    answer = ""
    match = re.search(r"(?:Answer|Ans)\s*[:\|]?\s*([A-Da-d1-4])", block, re.I)
    if not match:
        match = re.search(r"Chosen\s*Option\s*[:\|]?\s*([1-4])", block, re.I)
    if match:
        answer = match.group(1).upper()
    return ParsedQuestion(question=question, options=options[:4], answer=answer)


def _parse_answer_style(lines: list[str], answer_idx: int, block: str) -> ParsedQuestion:
    question_lines = lines[:answer_idx]
    first_option = re.sub(r"^\s*Ans\b\s*", "", lines[answer_idx]).strip()
    option_lines = ([first_option] if first_option else []) + lines[answer_idx + 1 :]

    end = len(option_lines)
    for i, text in enumerate(option_lines):
        if OPTION_END_RE.match(text):
            end = i
            break
    option_lines = option_lines[:end]

    question = " ".join(strip_meta(x) for x in question_lines if strip_meta(x))
    numbered: list[tuple[int | None, str]] = []
    current_num: int | None = None
    current: str | None = None
    for text in option_lines:
        if is_option_marker(text):
            if current is not None:
                numbered.append((current_num, current))
            current_num = option_marker_num(text)
            current = strip_meta(_strip_option_marker(text))
        elif current is not None:
            current = f"{current} {strip_meta(text)}".strip()
    if current is not None:
        numbered.append((current_num, current))

    options = [text for _, text in numbered if text and len(text) >= 1]
    answer = ""
    match = re.search(r"Chosen\s*Option\s*[:\|]?\s*([1-4])", block, re.I)
    if match:
        answer = match.group(1)
    return ParsedQuestion(question=question, options=options[:4], answer=answer)
