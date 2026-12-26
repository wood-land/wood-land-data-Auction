"""등기부 소유지분현황 표 → 소유자표(이름·등록번호·지분·순위번호) 추출 (2026-12-25).
배경: 같은 순위번호 = 같은 시점에 지분을 얻은 사람들(상속·동시 증여) → 가족 판별 자료가 될 수 있다.
실행: auction 폴더에서 `python -m unittest discover -s tests -v` (네트워크 없이 돈다; PDF 시험은 reportlab 이 있을 때만)"""
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import crawler as C  # noqa: E402


TABLE = [
    ["등기명의인", "(주민)등록번호", "최종지분", "주 소", "순위번호"],
    ["김순영 (공유자)", "770225-*******", "4분의 1", "대구광역시 달서구 학산로7길 5, 105동\n1303호(월성동,월성동서타운)", "3"],
    ["김순주 (공유자)", "730102-*******", "4분의 2", "대전광역시 서구 둔산로 201, 203동\n308호(둔산동,국화아파트)", "3"],
    ["김인식 (공유자)", "700419-*******", "4분의 1", "충청북도 영동군 황간면 신흥3길 5", "3"],
]


class T(unittest.TestCase):
    def test_rows_with_rank(self):
        rows = C.parse_owner_table_rows([TABLE])
        self.assertEqual(rows[0], ("김순영", "공유자", "770225-*******", "4분의 1", "3"))
        self.assertEqual([r[4] for r in rows], ["3", "3", "3"])
        self.assertEqual(len(rows), 3)

    def test_public_owner_without_regno_and_multi_rank(self):  # 국: 등록번호·주소 없음, 순위번호 여러 개
        t = [["국 (공유자)", "", "10분의 9", "", "1, 2, 3,\n4"], ["김은숙 (공유자)", "750413-*******", "10분의 1", "여수시 신월동 177-29", "16"]]
        rows = C.parse_owner_table_rows([t])
        self.assertEqual(rows[0], ("국", "공유자", "", "10분의 9", "1,2,3,4"))
        self.assertEqual(rows[1][4], "16")

    def test_corporation_with_visible_regno(self):
        t = [["한국전력공사 (공유자)", "114671-0001456", "332828분의 332", "전라남도 나주시 전력로 55 (빛가람동)", "2, 3, 4"]]
        rows = C.parse_owner_table_rows([t])
        self.assertEqual(rows[0][0:3], ("한국전력공사", "공유자", "114671-0001456"))
        self.assertEqual(rows[0][4], "2,3,4")

    def test_no_owner_rows_or_none(self):
        self.assertEqual(C.parse_owner_table_rows(None), [])
        self.assertEqual(C.parse_owner_table_rows([[["갑구", "가압류", "2020"]]]), [])
        self.assertEqual(C.format_owner_table_block([]), "")

    def test_block_format_is_not_parsed_as_old_owner_lines(self):
        import re
        block = C.format_owner_table_block(C.parse_owner_table_rows([TABLE]))
        self.assertIn("#소유자|김순영|공유자|770225-*******|4분의 1|3", block)
        # 211 의 기존 등기부 파서(이름 (공유자) 주민번호)에 걸리지 않아야 한다
        self.assertIsNone(re.search(r"([가-힣]{2,10})\s*\(공유자\)\s*(\d{6})-\*+", block))
        self.assertIsNone(re.search(r"(?m)^([가-힣A-Za-z()·]{2,30}?)\s+\d{6}-\d{7}\b", block))

    def test_real_pdf_roundtrip(self):
        try:
            from reportlab.lib.pagesizes import A4
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
            from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph
            from reportlab.lib.styles import ParagraphStyle
            from reportlab.lib import colors
        except ImportError:
            self.skipTest("reportlab 없음")
        font = r"C:\Windows\Fonts\HANBatang.ttf"
        if not os.path.exists(font):
            self.skipTest("한글 글꼴 없음")
        pdfmetrics.registerFont(TTFont("K", font))
        st = ParagraphStyle("k", fontName="K", fontSize=9)
        data = [[Paragraph(c.replace("\n", "<br/>"), st) for c in row] for row in TABLE]
        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=A4)
        doc.build([Paragraph("주요 등기사항 요약", st), Paragraph("1. 소유지분현황 ( 갑구 )", st),
                   Table(data, colWidths=[90, 90, 60, 220, 50],
                         style=TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)])),
                   Paragraph("2. 소유지분을 제외한 소유권에 관한 사항", st)])
        out = C.extract_registry_summary_from_pdf(buf.getvalue())
        self.assertIn("소유지분현황", out)
        self.assertIn("#소유자|김인식|공유자|700419-*******|4분의 1|3", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class _FakePage:
    def __init__(self, text):
        self._t = text

    def extract_text(self):
        return self._t

    def extract_tables(self):
        return []


class _FakePdf:
    def __init__(self, texts):
        self.pages = [_FakePage(t) for t in texts]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _run_summary(texts):
    import types
    import crawler
    old = crawler.pdfplumber
    crawler.pdfplumber = types.SimpleNamespace(open=lambda _b: _FakePdf(texts))
    try:
        return crawler.extract_registry_summary_from_pdf(b"x")
    finally:
        crawler.pdfplumber = old


def test_summary_header_with_spaces_found():
    out = _run_summary(["표제부", "주 요 등 기 사 항 요 약\n1. 소유지분현황 ( 갑구 )\n김가 (공유자) 700101-******* 1/2 서울 1", "기 타 사 항"])
    assert "김가 (공유자)" in out


def test_summary_missing_returns_empty_not_last_page():
    assert _run_summary(["표제부", "갑구", "기 타 사 항\n열람일시 35/35"]) == ""


def test_summary_falls_back_to_owner_section():
    out = _run_summary(["표제부", "1. 소유지분현황 ( 갑구 )\n이나 (공유자) 800101-******* 1/2 강원 2", "기타"])
    assert "이나 (공유자)" in out
