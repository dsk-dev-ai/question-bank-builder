from __future__ import annotations

import re

FURNITURE = {
    "YBD ACADEMY",
    "Question Type : MCQ",
    "Status : Answered",
    "Status : Not Answered",
    "Status : Marked For Review",
    "EM",
    "AD",
    "AC",
    "D",
    "YB",
}

SKIP_PREFIXES = (
    "Question Type",
    "Question ID",
    "Option ",
    "Status",
    "Chosen Option",
    "Exam name",
    "Exam date",
    "Exam period",
    "Total Questions",
    "Copyright",
    "Report each question",
    "Notes:",
    "Marks ",
    "Unit ",
)

BAD_TOKENS = (
    "Opt.",
    "ID:",
    "Question ID",
    "Question Type",
    "Chosen Option",
    "Status :",
    "Marks ",
    "Unit ",
    "Report each",
    "Candidate Name",
)

TEXT_FIXES = (
    ("cm*", "cm²"),
    ("cm?", "cm²"),
    ("cm2", "cm²"),
    ("cm 2", "cm²"),
    ("1m)", "1m³"),
    ("Im?", "1m³"),
    ("sin?", "sin²"),
    ("Sin??", "sin² θ"),
    ("cosec?", "cosec²"),
    ("cos? 0", "cos² θ"),
    ("cos? θ", "cos² θ"),
    ("tan??", "tan² θ"),
    ("tan?", "tan² θ"),
    ("cot’?", "cot² θ"),
    ("cot?", "cot² θ"),
    ("Cosec? 0", "cosec² θ"),
    ("Sec?9", "sec² θ"),
    ("Sec? θ", "sec² θ"),
    ("A4BC", "ΔABC"),
    ("AABC", "ΔABC"),
    ("APQR", "ΔPQR"),
    ("APOR", "ΔPQR"),
)

TRIG_CONTEXT = re.compile(r"\b(?:sin|cos|tan|cosec|sec|cot)\b", re.I)
TRIG_DEGREES = (
    ("450", "45°"),
    ("900", "90°"),
    ("600", "60°"),
    ("300", "30°"),
)


def clean_page(page: str) -> str:
    lines: list[str] = []
    for line in page.splitlines():
        text = line.strip()
        if not text:
            continue
        if text in FURNITURE:
            continue
        if text.startswith(SKIP_PREFIXES):
            continue
        if re.fullmatch(r"[-=]{3,}", text):
            continue
        lines.append(text)
    return "\n".join(lines)


def clean_text(value: str) -> str:
    text = value.replace("\u00a0", " ")

    for before, after in TEXT_FIXES:
        text = text.replace(before, after)

    if TRIG_CONTEXT.search(text):
        for before, after in TRIG_DEGREES:
            text = text.replace(before, after)

    text = re.sub(r"\s+([\u093E-\u094F\u0951-\u0957\u0962\u0963])", r"\1", text)
    text = re.sub(r"([\u094D])\s+([\u0915-\u0939])", r"\1\2", text)
    text = re.sub(r"([\u0915-\u0939])\s+([\u094D])", r"\1\2", text)
    text = re.sub(r"(?<!\S)(?:AD|AC|YB|EM|YBD ACADEMY)(?!\S)", "", text)

    # Remove page numbers/IDs without destroying values such as 12.30 or 5:30.
    text = re.sub(r"(?<=[\u0900-\u097F])\s+\d{1,3}\s*$", "", text)
    text = re.sub(r"(?<=[?।!%\]>])\s*\d{1,4}\s*$", "", text)
    text = re.sub(r"(?<=\.)\s+\d{1,4}\s*$", "", text)
    text = re.sub(r"(?<=:)\d{3,4}$", "", text)
    text = re.sub(r"(?<=[)}}\]])\s*\d{1,4}\s*$", "", text)

    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r"([(])\s+", r"\1", text)
    text = re.sub(r"\s+([)])", r"\1", text)
    return text.strip(" |")


def quality_ok(
    question: str,
    *,
    min_length: int = 12,
    max_length: int = 700,
    max_pipes: int = 1,
) -> bool:
    devanagari = len(re.findall(r"[\u0900-\u097F]", question))
    latin = len(re.findall(r"[A-Za-z]", question))
    if devanagari + latin == 0:
        return False
    if len(question) < min_length:
        return False
    if question.count("|") > max_pipes:
        return False
    if any(token in question for token in BAD_TOKENS):
        return False
    if re.search(r"(?:\[\s*answer\s*\]|\bAnswer\b|\bId\s*\d|\bQy\b|SUBMIT OBJECTION)", question, re.I):
        return False
    if len(question) > max_length and question.count("?") > 3:
        return False
    return True
