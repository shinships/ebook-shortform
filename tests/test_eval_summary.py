import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import eval_summary  # noqa: E402
from ebook_translator.models import Book, Chapter  # noqa: E402
from ebook_translator.writers.epub_writer import write_epub  # noqa: E402


def _lesson_html(body: str, insights: list[str], commentary: str = "") -> str:
    items = "".join(f"<li>{x}</li>" for x in insights)
    box = f'<div class="commentary-box"><p>{commentary}</p></div>' if commentary else ""
    return f"<h1>Bài</h1><p>{body}</p>{box}<div class=\"insights-box\"><ul>{items}</ul></div>"


def test_evaluate_reports_grounding_duplicates_and_cliches(tmp_path):
    source = Book(
        title="Src", author="A", language="en",
        chapters=[Chapter(id="c1", title="One", html="<p>In 2019 Daniel Kahneman surveyed 1,200 people.</p>", order=1)],
    )
    summary = Book(
        title="Sum", author="A", language="vi",
        chapters=[
            Chapter(id="b1", title="Bài một", order=1, html=_lesson_html(
                "Năm 2019, Daniel Kahneman khảo sát 1.200 người; 47% bẻ khóa được vấn đề.",
                ["Thói quen nhỏ tạo thay đổi lớn theo thời gian."],
                commentary="Theo Robert Cialdini, 80% người...",
            )),
            Chapter(id="b2", title="Bài hai", order=2, html=_lesson_html(
                "Nội dung khác.",
                ["Thói quen nhỏ tạo thay đổi lớn theo thời gian!"],
            )),
        ],
    )
    src_path, sum_path = tmp_path / "src.epub", tmp_path / "sum.epub"
    write_epub(source, str(src_path))
    write_epub(summary, str(sum_path))

    report = eval_summary.evaluate(src_path, sum_path)
    assert report["lessons"] == 2
    assert report["unsupported_claims"] == 1  # chỉ "47"; box Góc nhìn thêm được miễn
    assert report["per_lesson"][0]["unsupported"] == ["47"]
    assert report["duplicate_insights"] == 1
    assert report["cliches"].get("bẻ khóa") == 1
