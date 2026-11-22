"""공장·근린상가 크롤러의 추출 결과 열 건강검진 단위 테스트(2026-11-23).
배경: 두인옥션 화면 구조가 바뀌면 면적·건물면적이 전부 비는데, 이 크롤러는 건물면적 '미확인'을 제외해 물건이 통째로 사라진다.
실행: auction 폴더에서 `python -m unittest discover -s tests -v` (네트워크 없이 돈다)"""
import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import factory_crawler as F  # noqa: E402


def make_row(label, **over):
    row = [""] * len(F.TEMPLATE_HEADERS)
    row[0] = label
    for name in F.HEALTH_MIN_FILL:
        row[F.TEMPLATE_HEADERS.index(name)] = "값"
    for name, v in over.items():
        row[F.TEMPLATE_HEADERS.index(name)] = v
    return row


class FactoryColumnHealth(unittest.TestCase):
    def setUp(self):
        F.reset_column_health()

    def feed(self, side, n, **over):
        buf = io.StringIO()
        label = F.TYPE_A_LABEL if side == "A" else F.TYPE_B_LABEL
        with contextlib.redirect_stdout(buf):
            for _ in range(n):
                F.note_row_health(side, make_row(label, **over))
        return buf.getvalue()

    def test_healthy(self):
        self.feed("A", 100)
        self.assertEqual(F.judge_column_health("A"), [])

    def test_building_area_all_empty_is_caught(self):
        self.feed("A", 100, **{"건물면적(평)": None, "면적": ""})
        text = " ".join(F.judge_column_health("A"))
        self.assertIn("면적", text)
        self.assertIn("건물면적(평)", text)

    def test_canary_at_50(self):
        out = self.feed("A", F.HEALTH_CANARY_ROWS, **{"면적": None})
        self.assertIn("::error::[컬럼점검]", out)

    def test_some_land_only_rows_are_ok(self):
        # 건물만/토지만 있는 물건이 섞여 건물면적이 60% 채워지는 건 정상 범위(기준 40%)
        for i in range(100):
            F.note_row_health("A", make_row(F.TYPE_A_LABEL, **{"건물면적(평)": ("값" if i < 60 else "")}))
        self.assertEqual(F.judge_column_health("A"), [])

    def test_small_sample_not_judged(self):
        self.feed("A", F.HEALTH_MIN_ROWS - 1, **{"면적": None})
        self.assertEqual(F.judge_column_health("A"), [])

    def test_reset_between_categories(self):
        self.feed("A", 100, **{"면적": None})
        F.reset_column_health()
        self.feed("A", 100)
        self.assertEqual(F.judge_column_health("A"), [])

    def test_malformed_rows_do_not_raise(self):
        F.note_row_health("A", None)
        F.note_row_health("Z", make_row("x"))


if __name__ == "__main__":
    unittest.main()
