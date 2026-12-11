"""Local (model-free) omission checks: quotes and code blocks must survive verbatim."""

from better_prompts.checks import extract_code_blocks, extract_quotes, local_findings


def test_extract_quotes_handles_straight_curly_and_lithuanian_marks_once_each():
    text = 'A said "ship it". B said “wait”. C: „Gerai“. A again: "ship it".'
    assert extract_quotes(text) == ['"ship it"', "“wait”", "„Gerai“"]


def test_extract_quotes_ignores_one_letter_and_multi_line_spans():
    assert extract_quotes('size 5" and 7"') == []
    assert extract_quotes('a "start\nend" b') == []


def test_extract_code_blocks_returns_inner_content():
    text = "intro\n```py\nprint(1)\nx = 2\n```\nmore\n```\nplain\n```"
    assert extract_code_blocks(text) == ["print(1)\nx = 2", "plain"]


def test_local_findings_flag_a_missing_quote_and_a_changed_code_block():
    source = 'Lukas: "keep the video part"\n```\nrun --fast\n```'
    draft = "# Prompt\n- Lukas wants the video\n```\nrun --slow\n```"
    findings = local_findings(source, draft)
    assert {"kind": "quote", "excerpt": '"keep the video part"'} in findings
    assert {"kind": "code", "excerpt": "run --fast"} in findings


def test_local_findings_accept_a_quote_rendered_as_a_blockquote():
    source = 'Lukas: "keep the video part"'
    draft = "> keep the video part\n\n(Lukas)"
    assert local_findings(source, draft) == []
