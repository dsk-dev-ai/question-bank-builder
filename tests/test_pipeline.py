import json
from pathlib import Path

import pytest

from qbank.config import OCRConfig, PipelineConfig
from qbank.models import PageText
from qbank.pipeline import run_pipeline


def test_pipeline_populates_answer_from_chosen_option(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pdf_path = tmp_path / "sample.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 fake")
    output_dir = tmp_path / "out"
    db_path = tmp_path / "project.sqlite"

    page = PageText(
        page_no=1,
        text=(
            "Q.1 What is the total distance traveled?\n"
            "Ans 1. 100 km\n"
            "2. 120 km\n"
            "3. 140 km\n"
            "4. 160 km\n"
            "Chosen Option : 2"
        ),
        source="text",
        raw_text=(
            "Q.1 What is the total distance traveled?\n"
            "Ans 1. 100 km\n"
            "2. 120 km\n"
            "3. 140 km\n"
            "4. 160 km\n"
            "Chosen Option : 2"
        ),
    )

    monkeypatch.setattr("qbank.pipeline.page_count", lambda pdf: 1)
    monkeypatch.setattr("qbank.pipeline.extract_pages", lambda pdf, config, **kwargs: [page])

    result = run_pipeline(
        pdf_path,
        PipelineConfig(
            profile="general",
            output_dir=output_dir,
            ocr=OCRConfig(mode="never"),
        ),
        db_path=db_path,
    )

    assert result.question_count == 1
    rows = [
        json.loads(line)
        for line in Path(result.outputs["jsonl"]).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    rows = [row for row in rows if row["question"].startswith("What is the total distance")]

    assert len(rows) == 1
    assert rows[0]["answer"] == "2"
    assert rows[0]["answer_text"] == "(B) 120 km"
