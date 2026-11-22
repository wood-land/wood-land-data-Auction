"""추출 결과 열 건강검진 단위 테스트(2026-11-23).
배경: 두인옥션 화면 구조가 바뀌어 경매 면적이 W47 탭에서 전부 비었는데 알림이 없었다. 열별 채움 비율이 기준 아래면 잡아내는지 확인한다.
실행: auction 폴더에서 `python -m unittest discover -s tests -v` (네트워크 없이 돈다)"""
import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import crawler as C  # noqa: E402


def make_row(label, **empty):
    """모든 점검 열이 채워진 행. empty 로 비울 열을 지정한다(예: 면적=None)."""
    row = [""] * len(C.TEMPLATE_HEADERS)
    row[0] = label
    for name in C.HEALTH_MIN_FILL:
        row[C.TEMPLATE_HEADERS.index(name)] = "값"
    for name, v in empty.items():
        row[C.TEMPLATE_HEADERS.index(name)] = v
    return row


class ColumnHealth(unittest.TestCase):
    def setUp(self):
        for side in ("A", "B"):
            C.COL_HEALTH[side] = {"n": 0, "filled": {}}

    def feed(self, side, n, **empty):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            for _ in range(n):
                C.note_row_health(side, make_row(C.TYPE_A_LABEL if side == "A" else C.TYPE_B_LABEL, **empty))
        return buf.getvalue()

    def test_healthy_run_has_no_notes(self):
        self.feed("A", 100)
        self.feed("B", 100)
        self.assertEqual(C.judge_column_health("A"), [])
        self.assertEqual(C.judge_column_health("B"), [])

    def test_empty_area_in_auction_is_caught(self):
        """실제 사고 재현: 경매 면적이 전부 None, 공매는 정상"""
        self.feed("A", 200, 면적=None)
        self.feed("B", 200)
        notes = C.judge_column_health("A")
        self.assertEqual(len(notes), 1)
        self.assertIn("면적", notes[0])
        self.assertIn(C.TYPE_A_LABEL, notes[0])
        self.assertEqual(C.judge_column_health("B"), [])

    def test_canary_warns_early_at_50_rows(self):
        out = self.feed("A", C.HEALTH_CANARY_ROWS, 면적="")
        self.assertIn("::error::[컬럼점검]", out)
        self.assertIn("면적", out)

    def test_no_warning_when_healthy_at_50(self):
        out = self.feed("A", C.HEALTH_CANARY_ROWS)
        self.assertNotIn("::error::", out)

    def test_small_sample_is_not_judged(self):
        self.feed("A", C.HEALTH_MIN_ROWS - 1, 면적=None)
        self.assertEqual(C.judge_column_health("A"), [])

    def test_partial_gaps_within_tolerance_are_ok(self):
        # 최저가율 98% 채움(실제 공매 비율)은 기준(90%) 이내
        for i in range(100):
            C.note_row_health("B", make_row(C.TYPE_B_LABEL, 최저가율=("" if i < 2 else "값")))
        self.assertEqual(C.judge_column_health("B"), [])

    def test_many_empty_columns_all_reported(self):
        self.feed("A", 100, 용도=None, 상세페이지="")
        names = " ".join(C.judge_column_health("A"))
        self.assertIn("용도", names)
        self.assertIn("상세페이지", names)

    def test_malformed_row_does_not_raise(self):
        C.note_row_health("A", None)
        C.note_row_health("A", [])
        C.note_row_health("Z", make_row("x"))


if __name__ == "__main__":
    unittest.main()
