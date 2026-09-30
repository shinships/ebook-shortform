#!/usr/bin/env python3
"""eval_summary.py — Đo chất lượng một bản tóm tắt Shortform so với sách gốc.

Dùng để so sánh TRƯỚC/SAU mỗi lần đổi prompt trên cùng một bộ sách cố định:

  python scripts/eval_summary.py sach.epub output/sach_short.epub
  python scripts/eval_summary.py sach.epub output/sach_short.epub --out eval/sach_v3.json
  python scripts/eval_summary.py sach.epub out_short.epub --judge   # thêm chấm điểm bằng LLM

Chỉ số (không cần LLM):
  unsupported_ratio   tỉ lệ số liệu / tên riêng trong bài (trừ box "Góc nhìn thêm" và
                      "Giả định & giới hạn") không tìm thấy trong sách gốc — thấp là tốt
  length_ratio        số từ bản tóm tắt / số từ sách gốc
  duplicate_insights  số cặp "Điểm chính" gần trùng nhau giữa các bài — thấp là tốt
  cliches             số lần dùng cụm sáo rỗng (danh sách trong generate_podcast.py)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from difflib import SequenceMatcher
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR / "src"))
sys.path.insert(0, str(PROJECT_DIR / "scripts"))

from bs4 import BeautifulSoup  # noqa: E402

from ebook_translator.core.summarizer import _plain_text, _word_count, find_unsupported_claims  # noqa: E402
from ebook_translator.readers.loader import load_book  # noqa: E402

# Box được phép dùng kiến thức ngoài sách → không tính vào kiểm tra bám nguồn.
OUTSIDE_KNOWLEDGE_BOXES = ("commentary-box", "assumptions-box")
NON_LESSON_TITLES = ("Về cuốn sách này", "Tổng kết")
DUPLICATE_SIMILARITY = 0.75

JUDGE_PROMPT = """\
Chấm bài học sau trong một bản tóm tắt sách tiếng Việt, thang 1-5 cho mỗi tiêu chí:
- clarity: dễ hiểu, mạch lạc
- specificity: có ví dụ, số liệu, cơ chế cụ thể thay vì nói chung chung
- actionability: người đọc biết phải làm gì
- filler: 5 = không độn chữ / sáo rỗng, 1 = độn nhiều
Trả về JSON: {{"clarity": n, "specificity": n, "actionability": n, "filler": n, "note": "<1 câu>"}}

Bài học:
{lesson}"""


def _lesson_parts(html: str) -> tuple[str, list[str]]:
    """(văn bản phải bám nguồn, danh sách 'Điểm chính') của một bài."""
    soup = BeautifulSoup(html, "lxml")
    insights = []
    box = soup.find(class_="insights-box")
    if box:
        insights = [li.get_text(" ", strip=True) for li in box.find_all("li")]
    for cls in OUTSIDE_KNOWLEDGE_BOXES:
        for node in soup.find_all(class_=cls):
            node.decompose()
    return soup.get_text(" ", strip=True), insights


def _count_duplicates(insights: list[tuple[int, str]]) -> list[tuple[str, str]]:
    pairs = []
    for i in range(len(insights)):
        for j in range(i + 1, len(insights)):
            (li, a), (lj, b) = insights[i], insights[j]
            if li != lj and SequenceMatcher(None, a.lower(), b.lower()).ratio() >= DUPLICATE_SIMILARITY:
                pairs.append((a, b))
    return pairs


def _count_cliches(text: str) -> dict[str, int]:
    try:
        from generate_podcast import BANNED_PHRASES
    except Exception:
        return {}
    lower = text.lower()
    return {p: lower.count(p) for p in BANNED_PHRASES if p in lower}


def evaluate(source_path: Path, summary_path: Path, judge: bool = False, model: str | None = None) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        source = load_book(source_path, None, Path(tmp))
        summary = load_book(summary_path, None, Path(tmp))

    source_text = "\n".join(_plain_text(c.html) for c in source.chapters)
    lessons = [c for c in summary.chapters if (c.title or "").strip() not in NON_LESSON_TITLES]

    per_lesson = []
    all_insights: list[tuple[int, str]] = []
    total_claims = total_missing = 0
    for idx, chap in enumerate(lessons, 1):
        grounded_text, insights = _lesson_parts(chap.html)
        all_insights += [(idx, x) for x in insights]
        missing = find_unsupported_claims({"intro": grounded_text}, source_text)
        claims = len(set(re.findall(r"\d[\d.,]*\d|\d", grounded_text))) + len(
            set(re.findall(r"\b[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,}){1,2}\b", grounded_text))
        )
        total_claims += claims
        total_missing += len(missing)
        per_lesson.append({
            "title": chap.title,
            "words": _word_count(_plain_text(chap.html)),
            "unsupported": missing,
        })

    summary_text = "\n".join(_plain_text(c.html) for c in summary.chapters)
    duplicates = _count_duplicates(all_insights)
    report = {
        "source": str(source_path),
        "summary": str(summary_path),
        "lessons": len(lessons),
        "source_words": _word_count(source_text),
        "summary_words": _word_count(summary_text),
        "length_ratio": round(_word_count(summary_text) / max(1, _word_count(source_text)), 3),
        "unsupported_claims": total_missing,
        "checked_claims": total_claims,
        "unsupported_ratio": round(total_missing / max(1, total_claims), 3),
        "duplicate_insights": len(duplicates),
        "duplicate_examples": duplicates[:5],
        "cliches": _count_cliches(summary_text),
        "per_lesson": per_lesson,
    }

    if judge:
        from ebook_translator.core.glossary import _parse_json
        from ebook_translator.core.llm import LLMClient

        llm = LLMClient(model=model)
        scores = []
        for chap, row in zip(lessons, per_lesson):
            raw = llm.complete(
                system="Bạn là biên tập viên khó tính, chấm điểm công bằng.",
                messages=[{"role": "user", "content": JUDGE_PROMPT.format(lesson=_plain_text(chap.html)[:20000])}],
                max_tokens=400,
                json_mode=True,
                temperature=0.0,
            )
            row["judge"] = _parse_json(raw) or {}
            scores.append(row["judge"])
        keys = ("clarity", "specificity", "actionability", "filler")
        report["judge_avg"] = {
            k: round(sum(float(s.get(k, 0) or 0) for s in scores) / max(1, len(scores)), 2) for k in keys
        }
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Đo chất lượng bản tóm tắt Shortform so với sách gốc")
    parser.add_argument("source", help="Sách gốc (.epub/.pdf)")
    parser.add_argument("summary", help="Bản tóm tắt (_short.epub)")
    parser.add_argument("--out", help="Ghi báo cáo JSON ra file")
    parser.add_argument("--judge", action="store_true", help="Chấm thêm bằng LLM (tốn token)")
    parser.add_argument("--model", help="Model cho --judge")
    args = parser.parse_args()

    report = evaluate(Path(args.source), Path(args.summary), judge=args.judge, model=args.model)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(
        f"Bài: {report['lessons']} · tỉ lệ độ dài {report['length_ratio']} · "
        f"không bám nguồn {report['unsupported_claims']}/{report['checked_claims']} "
        f"({report['unsupported_ratio']:.0%}) · insight trùng {report['duplicate_insights']} · "
        f"sáo rỗng {sum(report['cliches'].values())}"
    )
    if "judge_avg" in report:
        print(f"LLM judge: {report['judge_avg']}")
    if not args.out:
        print(text)


if __name__ == "__main__":
    main()
