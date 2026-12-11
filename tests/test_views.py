"""Server-side rendering: safe Markdown preview and the source-vs-result diff."""

import random
import re
import time

from better_prompts.views import diff_html, render_markdown


def test_markdown_renders_headings_lists_and_tables():
    html = render_markdown("# Title\n\n- a\n- b\n\n| x | y |\n|---|---|\n| 1 | 2 |")
    assert "<h1>Title</h1>" in html and "<li>a</li>" in html and "<table>" in html


def test_markdown_never_passes_raw_html_or_script_links_through():
    html = render_markdown('<script>alert(1)</script>\n\n[x](javascript:alert(1))\n\n<img src=x onerror=alert(1)>')
    assert "<script>" not in html and "<img" not in html
    assert 'href="javascript:' not in html


def _tags(html):
    return re.findall(r"<(del|ins)>(.*?)</\1>", html, re.S)


def test_diff_marks_deleted_and_inserted_words_only():
    html, stats = diff_html("keep the video part please", "keep the part please now")
    assert ("del", "video ") in _tags(html)
    assert any(t == "ins" and "now" in s for t, s in _tags(html))
    assert "keep the " in html
    assert stats == {"deleted_words": 1, "inserted_words": 1}


def test_diff_of_identical_texts_has_no_marks():
    html, stats = diff_html("same\ntext", "same\ntext")
    assert _tags(html) == [] and stats == {"deleted_words": 0, "inserted_words": 0}


def test_a_changed_line_break_alone_is_not_a_change():
    html, stats = diff_html("one two\nthree", "one two three")
    assert stats == {"deleted_words": 0, "inserted_words": 0}


def test_diff_escapes_html_in_both_texts():
    html, _ = diff_html("<b>a</b>", "<script>x</script>")
    assert "<script>" not in html and "&lt;script&gt;" in html and "&lt;b&gt;" in html


def test_diff_of_a_60k_character_text_is_fast_enough():
    random.seed(7)
    vocab = ["".join(random.choice("abcdefghij") for _ in range(random.randint(2, 8))) for _ in range(3000)]
    words = [random.choice(vocab) for _ in range(10_000)]
    src = " ".join(words)
    changed = [w.upper() if i % 20 == 0 else w for i, w in enumerate(words)]
    dst = " ".join(changed[5000:] + changed[:5000])  # typos everywhere and two halves swapped
    assert len(src) > 50_000
    t0 = time.perf_counter()
    html, stats = diff_html(src, dst)
    assert time.perf_counter() - t0 < 8
    assert stats["deleted_words"] > 0
