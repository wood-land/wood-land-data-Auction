"""'외 N필지' 사건의 필지별 면적·감정가 추출 단위 테스트(2026-11-28).
배경: 여러 필지 사건을 필지별 행으로 나눌 때 모든 행에 사건 합계 면적·감평가·최저가를 복사해 공시지가 대비 비율이 필지마다 같았다.
경매: 충주시 단월동 521-3 외 3필지(2025타경30847)의 실제 '매각 물건 현황' 표, 공매: 필지 2개 물건의 면적 표로 확인한다.
실행: auction 폴더에서 `python -m unittest discover -s tests -v` (네트워크 없이 돈다)"""
import os
import sys
import unittest

from bs4 import BeautifulSoup

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import crawler as C  # noqa: E402
import factory_crawler as F  # noqa: E402

ROW = """<tr>
<th class="land w8"><span class="show_b">토지</span></th><th class="w4 no-mobile land1"><span class="show_b">{no}</span></th>
<td colspan="4"><div>{addr}  <span class="bold">[ 답 ]</span></div><div>생산녹지지역,도시지역</div></td>
<td class="right">{area}</td>
<td class="right no-mobile"><span class="payM">231,000원<br><span class="blue">(164,400원)</span></span></td>
<td class="right">{apsl}</td><td class="no-mobile">{note}</td></tr>"""

CA_HTML = ("<table class='ViewTbl'><tbody class='rowsTbody'>"
           + ROW.format(no=1, addr="단월동 521-3", area="528㎡<br>(159.72평)", apsl="121,968,000원", note="")
           + ROW.format(no=2, addr="단월동 521-5", area="542㎡<br>(163.955평)", apsl="125,202,000원", note="")
           + ROW.format(no=3, addr="단월동 522-2", area="509㎡<br>(153.973평)", apsl="123,687,000원", note="")
           + ROW.format(no=4, addr="단월동 522-11", area="전체 417㎡ (126.143평)<br>중 지분:<span class=\"blue\">165.88㎡(50.179평)</span>",
                        apsl="12,606,880원", note="*전체면적 417㎡중 공유자 박의순 지분 834분의 331.75 전부")
           + "</tbody></table>")

PA_HTML = """<table><tbody><tr><th>번호</th><th>종별(지목)</th><th>면적</th><th>지분</th><th>비고</th></tr>
<tr><td class="center">0</td><td>토지 &gt; 대</td><td class="right">55㎡ (16.638평)</td><td class="right">총면적 55㎡</td><td class="center"></td></tr>
<tr><td class="center">0</td><td>토지 &gt; 대</td><td class="right">124㎡ (37.51평)</td><td class="right">총면적 124㎡</td><td class="center"></td></tr>
</tbody></table>"""


def _data(area=1744.88, minp=268425000, apsl=383463880):
    d = [None] * 19
    d[5], d[8], d[9] = area, minp, apsl
    return d


class AuctionParcelValuesTest(unittest.TestCase):
    def setUp(self):
        self.soup = BeautifulSoup(CA_HTML, "html.parser")

    def test_per_parcel_area_and_appraisal(self):
        det = C.extract_parcel_details(self.soup)
        self.assertEqual([d["area"] for d in det], [528.0, 542.0, 509.0, 165.88])   # 지분 필지는 지분 면적
        self.assertEqual(det[3]["area_total"], 417.0)
        self.assertEqual([d["appraisal"] for d in det], [121968000, 125202000, 123687000, 12606880])
        self.assertEqual(len(det), len(C.extract_parcel_texts(self.soup)))

    def test_allocation_sums_to_case_values_and_unit_prices_differ(self):
        vals = C.allocate_parcel_values(_data(), C.extract_parcel_details(self.soup), 4)
        self.assertEqual(sum(v[2] for v in vals), 268425000)
        self.assertEqual(sum(v[1] for v in vals), 383463880)
        self.assertAlmostEqual(vals[0][2] / vals[0][0], 231000 * 0.7, delta=300)
        self.assertAlmostEqual(vals[3][2] / vals[3][0], 76000 * 0.7, delta=300)

    def test_falls_back_when_table_does_not_match_case(self):
        det = C.extract_parcel_details(self.soup)
        self.assertIsNone(C.allocate_parcel_values(_data(apsl=999999999), det, 4))
        self.assertIsNone(C.allocate_parcel_values(_data(area=5000.0), det, 4))
        self.assertIsNone(C.allocate_parcel_values(_data(), det[:3], 4))
        self.assertIsNone(C.allocate_parcel_values(_data(), det, 1))


class PublicSaleParcelAreasTest(unittest.TestCase):
    def test_areas_from_table(self):
        areas = C.extract_parcel_areas_pa(BeautifulSoup(PA_HTML, "html.parser"))
        self.assertEqual([a["area"] for a in areas], [55.0, 124.0])
        self.assertEqual([a["total"] for a in areas], [55.0, 124.0])

    def test_allocation_keeps_unit_price(self):
        areas = C.extract_parcel_areas_pa(BeautifulSoup(PA_HTML, "html.parser"))
        vals = C.allocate_parcel_values_pa(_data(area=179.0, minp=358000000, apsl=500000000), areas, 2)
        self.assertEqual([v[0] for v in vals], [55.0, 124.0])
        self.assertEqual(sum(v[2] for v in vals), 358000000)
        self.assertEqual(sum(v[1] for v in vals), 500000000)
        self.assertAlmostEqual(vals[0][2] / vals[0][0], vals[1][2] / vals[1][0], delta=1)

    def test_building_rows_ignored_and_mismatch_falls_back(self):
        html = PA_HTML.replace("</tbody>", '<tr><td>1</td><td>건물 &gt; 주택</td><td class="right">30㎡</td><td class="right"></td><td></td></tr></tbody>')
        areas = C.extract_parcel_areas_pa(BeautifulSoup(html, "html.parser"))
        vals = C.allocate_parcel_values_pa(_data(area=179.0, minp=358000000, apsl=500000000), areas, 2)
        self.assertEqual([v[0] for v in vals], [55.0, 124.0])
        self.assertIsNone(C.allocate_parcel_values_pa(_data(area=500.0), areas, 2))
        self.assertIsNone(C.allocate_parcel_values_pa(_data(area=179.0), areas[:1], 1))


class FactoryCrawlerSameBehaviorTest(unittest.TestCase):
    """공장·근린상가 크롤러(factory_crawler.py)도 같은 규칙을 쓴다(2026-11-28)."""

    def test_auction_and_public_sale(self):
        det = F.extract_parcel_details(BeautifulSoup(CA_HTML, "html.parser"))
        vals = F.allocate_parcel_values(_data(), det, 4)
        self.assertEqual([v[0] for v in vals], [528.0, 542.0, 509.0, 165.88])
        self.assertEqual(sum(v[2] for v in vals), 268425000)
        areas = F.extract_parcel_areas_pa(BeautifulSoup(PA_HTML, "html.parser"))
        pv = F.allocate_parcel_values_pa(_data(area=179.0, minp=358000000, apsl=500000000), areas, 2)
        self.assertEqual([v[0] for v in pv], [55.0, 124.0])

    def test_mismatch_falls_back(self):
        det = F.extract_parcel_details(BeautifulSoup(CA_HTML, "html.parser"))
        self.assertIsNone(F.allocate_parcel_values(_data(area=5000.0), det, 4))

    def test_jisiwe_included(self):
        """원주 건등리 1063 (2025-20827): 토지 5억4434만 + 제시외(관정 900만·물탱크 300만, 면적 없음) = 사건 감평가 5억5634만이면 필지별 값을 쓴다"""
        html = ("<table class='ViewTbl'><tbody class='rowsTbody'></tbody><tbody>"
                "<tr><th rowspan='2'>제시외</th><th rowspan='2'>2</th><td>건등리 1063-139 단층 관정 1식</td><td>9,000,000원</td><td>매각포함</td></tr>"
                "<tr><td>건등리 1063-139 물탱크, 펌프등</td><td>3,000,000원</td><td>매각포함</td></tr>"
                "<tr><th>감정가 합계</th><td>토지면적 : 2122㎡(641.905평)</td><td>556,344,000원</td></tr></tbody></table>")
        self.assertEqual(C._jisiwe_total(BeautifulSoup(html, "html.parser")), 12000000)
        self.assertEqual(F._jisiwe_total(BeautifulSoup(html, "html.parser")), 12000000)
        base = [(448, 147392000), (387, 141255000), (139, 17653000), (452, 43392000), (644, 188048000), (52, 6604000)]
        for mod in (C, F):
            det = mod._Details({"area": a, "area_total": a, "share": False, "appraisal": v} for a, v in base)
            det.extra_apsl = 12000000
            vals = mod.allocate_parcel_values(_data(area=2122.0, minp=272609000, apsl=556344000), det, 6)
            self.assertIsNotNone(vals)
            self.assertEqual([v[0] for v in vals], [448, 387, 139, 452, 644, 52])
            self.assertEqual(sum(v[2] for v in vals), 272609000)
            # 제시외를 못 읽으면(0) 예전처럼 사건 값을 복사
            det.extra_apsl = 0
            self.assertIsNone(mod.allocate_parcel_values(_data(area=2122.0, minp=272609000, apsl=556344000), det, 6))

    def test_jisiwe_real_html(self):
        """실제 두인옥션 제시외 행 구조(둘째 행의 th 는 display:none, 토지와 다른 tbody.rowsTbody)"""
        html = ("<table class='ViewTbl'><tbody class='rowsTbody'><tr><th>토지</th><th>1</th><td colspan='4'><div>건등리 1063-15 <span>[ 임야 ]</span></div></td>"
                "<td class='right'>448㎡</td><td class='right no-mobile'>x</td><td class='right'>147,392,000원</td><td></td></tr></tbody>"
                "<tbody class='rowsTbody'><tr><th rowspan='2'>제시외</th><th rowspan='2'><span>2</span></th><td colspan='4'><div>건등리 1063-139 <span>단층</span></div><div>관정 1식</div></td>"
                "<td class='right'></td><td></td><td class='right'>9,000,000원</td><td><span>매각포함</span></td></tr>"
                "<tr><th style='display: none;'>제시외</th><th style='display: none;'><span>2</span></th><td colspan='4'><div>건등리 1063-139</div><div>물탱크, 펌프등</div></td>"
                "<td class='right'></td><td></td><td class='right'>3,000,000원</td><td><span>매각포함</span></td></tr></tbody></table>")
        soup = BeautifulSoup(html, "html.parser")
        for mod in (C, F):
            self.assertEqual(mod._jisiwe_total(soup), 12000000)
            self.assertEqual(mod.extract_parcel_texts(soup), ["건등리 1063-15"])
            self.assertEqual(mod.extract_parcel_details(soup).extra_apsl, 12000000)

    def test_registry_dates_dotted(self):
        """두인 매각일자 '2026.12.07 (월) (10:00)' 도 읽어야 기준일·연체일수·예상연체이자가 채워진다(2026-12-13)"""
        ref = F.calc_reference_date("2026.12.07 (월) (10:00)")
        self.assertEqual(ref.strftime("%Y-%m-%d"), "2027-02-05")
        self.assertEqual(F.calc_interest_overdue_days(ref, "2025-10-20"), 473)
        self.assertIsNone(F.parse_date_prefix("없음"))

    def test_region_conditions(self):
        """종류별 지역·최저가 조건(2026-12-13): 공장·공매 산업용은 전국 2억~10억, 나머지는 강원·충북 1억~5억"""
        self.assertEqual(F.condition_for("공장"), (None, 200000000, None))
        self.assertEqual(F.condition_for("창고시설")[1:], (100000000, 700000000))   # 2026-12-30 상한 7억
        r, bgn, end = F.condition_for("근린상가")
        self.assertEqual((bgn, end), (100000000, 500000000))
        self.assertTrue(F.region_ok("강원특별자치도 원주시 문막읍 건등리 1063", r))
        self.assertTrue(F.region_ok("충청북도 충주시 단월동 521-3", r))
        self.assertFalse(F.region_ok("경기도 수원시 팔달구", r))
        self.assertFalse(F.region_ok("", r))
        self.assertTrue(F.region_ok("경기도 수원시", None))

    def test_min_fail_count(self):
        """유찰 2회 이상만(2026-12-13): 기본값 2"""
        self.assertEqual(F.MIN_FAIL_COUNT, 2)


if __name__ == "__main__":
    unittest.main()
