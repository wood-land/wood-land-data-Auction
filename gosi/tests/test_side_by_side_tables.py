"""2026-12-21: 한 줄에 토지조서 두 벌이 좌우로 나란히 인쇄된 시트(충북도청 문방천 문방지구 '사유지출력')를 한 표로 읽어
소재지가 '충청북도 청주시 산군청안면 문방리금신리 926' 처럼 섞이던 오류. 표를 둘로 나눠 위아래로 이어 읽는다."""
import io
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import openpyxl  # noqa: E402

from core import jose_extractor as J  # noqa: E402
from core.jose_extractor import Grid, Regions  # noqa: E402


def make_xlsx():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "사유지출력"
    head1 = ["구 역", "토지소재지", "", "", "지 번", "지 목", "지 적", "편입면적", "토지소유자", ""]
    head2 = ["", "군", "면", "리", "", "", "(㎡)", "(㎡)", "주 소", "성 명"]
    ws.append(head1 + [""] + head1)
    ws.append(head2 + [""] + head2)
    left = [("876", "답", "황ㅇ무", "서울특별시 강서구 공항동 67"), ("877-1", "답", "최ㅇ득", "충청북도 괴산군 청안면 읍내리 1"),
            ("14-1", "답", "이ㅇ희", "청주시 흥덕구 수곡동 1002")]
    right = [("898", "답", "신ㅇ우", "충청북도 청주시 흥덕구 증안로"), ("550-2", "도", "성ㅇ철", "충청북도 괴산군 청안면 청안읍내로6길 14")]
    for i in range(3):
        a = left[i]
        row = [str(i + 1), "괴산군", "청안면", "금신리", a[0], a[1], "100", "5", a[3], a[2], ""]
        if i < len(right):
            b = right[i]
            row += [str(i + 28), "괴산군", "청안면", "청용리", b[0], b[1], "200", "7", b[3], b[2]]
        ws.append(row)
    bio = io.BytesIO()
    wb.save(bio)
    return bio.getvalue()


class SideBySideTest(unittest.TestCase):
    def test_grid_is_stacked(self):
        grids = J.local_grids("xlsx", make_xlsx())
        g = grids[0][2]
        data = [r for r in g if r[4] and r[4][0].isdigit()]
        self.assertEqual([r[4] for r in data], ["876", "877-1", "14-1", "898", "550-2"])
        self.assertEqual([r[3] for r in data], ["금신리"] * 3 + ["청용리"] * 2)

    def test_extracted_sojaeji_is_not_mixed(self):
        regions = Regions(sido_name="충청북도", sigun_name="괴산군")
        rep = {}
        rows = J.extract_from_attachment(make_xlsx(), "xlsx", "토지조서.xlsx", "하천공사 시행계획 변경 고시", regions, report=rep)
        got = sorted(r["sojaeji"] for r in rows)
        self.assertEqual(got, sorted(["충청북도 괴산군 청안면 금신리 876", "충청북도 괴산군 청안면 금신리 877-1", "충청북도 괴산군 청안면 금신리 14-1",
                                     "충청북도 괴산군 청안면 청용리 898", "충청북도 괴산군 청안면 청용리 550-2"]))

    def test_normal_table_unchanged(self):
        g = Grid([["지번", "지목"], ["1", "답"], ["2", "전"]])
        self.assertIs(J.split_side_by_side(g), g)


if __name__ == "__main__":
    unittest.main()


class BoundaryChangeLocationTest(unittest.TestCase):
    """2026-12-21: 소재지 열이 '기정'(옛 동)·'변경'(새 동) 둘인 행정구역 경계변경 표(양산 신기2지구 지형도면 고시)를 이어 읽어
    '신기동북정동 495' 가 되던 오류. 지금 이름인 변경 열만 쓴다."""

    def test_only_changed_location_is_used(self):
        g = Grid([
            ["연번", "소재지 (양산시)", "소재지 (양산시)", "지번", "지목", "면적(㎡)", "비고"],
            ["연번", "기정", "변경", "지번", "지목", "편입 면적", "비고"],
            ["합 계", "합 계", "합 계", "합 계", "합 계", "300", ""],
            ["1", "신기동", "북정동", "495", "답", "183", "행정구역 경계변경"],
            ["2", "신기동", "북정동", "495-7", "답", "91", "행정구역 경계변경"],
            ["3", "신기동", "북정동", "496", "답", "26", "행정구역 경계변경"],
        ])
        ctx = {"lastLoc": "", "prev": None, "debug": [], "tag": "t"}
        rows = J.rows_from_grid(g, ctx)
        self.assertEqual([r["sojaeji"] for r in rows], ["양산시 북정동"] * 3)
        self.assertEqual([r["jibun_incl"] for r in rows], ["495", "495-7", "496"])


def _rows(grid):
    return J.rows_from_grid(grid, {"lastLoc": "", "prev": None, "debug": [], "tag": "t", "notice_text": ""})


class HeaderAndDivisionTest(unittest.TestCase):
    """2026-12-21 미해결 분석: 헤더 괄호가 열 설명이거나, 구분 열이 기정/변경이거나, 광역시 약칭이거나, 읍·면이 벌어진 표."""

    def test_column_description_in_parentheses_is_not_a_place(self):
        g = Grid([
            ["일련번호", "소재지(시,군, 읍,면,동,리)", "지 번", "지목", "편입면적"],
            ["번호", "", "", "", "(㎡)"],
            ["1", "남해군 남해읍 평리", "1594", "구", "1358"],
            ["2", "남해군 서 면 대정리", "1231-12", "답", "51"],
        ])
        got = [r["sojaeji"] for r in _rows(g)]
        self.assertEqual(got, ["남해군 남해읍 평리", "남해군 서면 대정리"])

    def test_division_column_with_status_words_is_ignored(self):
        g = Grid([
            ["연번", "구분", "소재지 (김해시)", "지번", "지목", "편입 면적"],
            ["연번", "구분", "소재지 (김해시)", "지번", "지목", "(㎡)"],
            ["1", "기정", "신문", "855", "전", "1,144"],
            ["2", "변경", "신문", "856", "답", "231"],
        ])
        got = [r["sojaeji"] for r in _rows(g)]
        self.assertEqual(got, ["김해시 신문", "김해시 신문"])

    def test_metro_short_name_is_kept_as_metro(self):
        from core.jose_extractor import Regions
        r = Regions(sido_name="경상남도", sigun_name="양산시").resolve("부산시 기장군 정관읍 병산리")
        self.assertEqual(r["region"], "부산광역시 기장군 정관읍 병산리")
