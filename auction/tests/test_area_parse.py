"""경매 목록 면적 추출 단위 테스트(2026-11-23).
배경: 두인옥션 경매 목록의 면적 글자가 'div.gray.f12 span.gray' 에서 'div.gray.f12' 바로 안으로 바뀌어 경매 면적이 W47 탭부터 전부 비었다.
실제 화면에서 읽은 글('토지 6070㎡(1836.175평)')로 새 구조·옛 구조를 모두 확인한다.
실행: auction 폴더에서 `python -m unittest discover -s tests -v` (네트워크 없이 돈다)"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import crawler as C  # noqa: E402


class FakeEl:
    def __init__(self, text):
        self._t = text

    def get_attribute(self, name):
        return self._t if name == "textContent" else None


class FakeRow:
    """CSS 선택자 -> 요소 목록. 'div.gray.f12' 만 응답해 선택자가 바뀌면 테스트가 깨지게 한다."""
    def __init__(self, mapping):
        self.mapping = mapping

    def find_elements(self, by, css):
        return [FakeEl(t) for t in self.mapping.get(css, [])]


class ParseLandArea(unittest.TestCase):
    def test_real_strings(self):
        self.assertEqual(C.parse_land_area("토지 6070㎡(1836.175평)"), 6070.0)
        self.assertEqual(C.parse_land_area("토지 225㎡(68.063평)"), 225.0)
        self.assertEqual(C.parse_land_area("토지 1,084.5㎡(327.91평)"), 1084.5)

    def test_land_preferred_over_building(self):
        self.assertEqual(C.parse_land_area("건물 80㎡ 토지 300㎡"), 300.0)
        self.assertEqual(C.parse_land_area("건물 80㎡(24.2평)"), 80.0)

    def test_none(self):
        for bad in (None, "", "면적 없음", "토지 ㎡"):
            self.assertIsNone(C.parse_land_area(bad))


class ExtractRowArea(unittest.TestCase):
    def test_new_structure_text_in_div(self):
        row = FakeRow({"div.gray.f12": ["토지 6070㎡(1836.175평)"]})
        self.assertEqual(C.extract_row_area(row), 6070.0)

    def test_old_structure_span_inside_div(self):
        # div 의 textContent 는 안쪽 span 글자를 포함한다
        row = FakeRow({"div.gray.f12": ["토지 1385㎡(418.963평)"]})
        self.assertEqual(C.extract_row_area(row), 1385.0)

    def test_no_area(self):
        self.assertIsNone(C.extract_row_area(FakeRow({})))

    def test_selector_is_the_div(self):
        self.assertEqual(C.ROW_AREA_CSS, "div.gray.f12")


if __name__ == "__main__":
    unittest.main()
