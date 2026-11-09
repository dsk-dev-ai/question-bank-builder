from qbank.cleaning import clean_page
from qbank.parsing import parse_block, split_blocks


def test_parse_explicit_options_block():
    block = """Q.1 एक ट्रेन 60 किमी/तास वेगाने 2 तास धावते. अंतर किती?
Options:
1. 100 किमी
2. 120 किमी
3. 140 किमी
4. 160 किमी
Ans 2"""
    parsed = parse_block(block)
    assert parsed is not None
    assert parsed.question.startswith("एक ट्रेन")
    assert parsed.options == ["100 किमी", "120 किमी", "140 किमी", "160 किमी"]
    assert parsed.answer == "2"


def test_parse_ans_style_block():
    block = """Q.2 एका वस्तूची किंमत 500 रुपये आहे. 20% नफा किती?
Ans 1. 50
2. 100
3. 150
4. 200
Chosen Option : 2"""
    parsed = parse_block(block)
    assert parsed is not None
    assert parsed.question.startswith("एका वस्तूची")
    assert parsed.options == ["50", "100", "150", "200"]
    assert parsed.answer == "2"


def test_parse_ans_style_after_clean_page_keeps_answer():
    page = """Q.2 एका वस्तूची किंमत 500 रुपये आहे. 20% नफा किती?
Ans 1. 50
2. 100
3. 150
4. 200
Chosen Option : 2"""
    block = split_blocks(clean_page(page))[0]
    parsed = parse_block(block)
    assert parsed is not None
    assert parsed.options == ["50", "100", "150", "200"]
    assert parsed.answer == "2"


def test_parse_explicit_options_with_chosen_option():
    block = """Q.3 2 + 2 = ?
Options:
1. 3
2. 4
3. 5
4. 6
Chosen Option : 2"""
    parsed = parse_block(block)
    assert parsed is not None
    assert parsed.options == ["3", "4", "5", "6"]
    assert parsed.answer == "2"


def test_split_blocks_ignores_metadata_headers():
    page = """Question Type : MCQ
Question ID : 123
Q.1 2 + 2 = ?
1. 3
2. 4
Q.2 3 + 3 = ?
1. 5
2. 6"""
    blocks = split_blocks(page)
    assert len(blocks) == 2
    assert blocks[0].startswith("Q.1")
    assert blocks[1].startswith("Q.2")
