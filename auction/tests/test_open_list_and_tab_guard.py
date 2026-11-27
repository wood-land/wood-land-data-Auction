"""목록 화면 열기 재시도·진단과 오래된 주차 탭 삭제 가드 테스트(2026-11-27).
배경: 깃 예약 실행(W48, 2026-11-27)이 목록 화면을 못 불러와 0건으로 끝났는데 예외가 sys.exit 에 가려져 원인이 로그에 없었고,
이번 주 탭이 빈 채로 지난주 탭(W47, 11,319행)을 보관 기간 규칙으로 삭제해 버렸다.
 - open_list_page: 실패하면 화면 진단을 남기고 간격을 두고 다시 시도, 끝내 못 열면 예외를 그대로 올린다.
 - week_tab_has_enough_data: 이번 주 탭에 데이터가 충분할 때만 True(확인 못 하면 False).
실행: auction 폴더에서 `python -m unittest discover -s tests -v` (네트워크 없이 돈다)"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import crawler as C  # noqa: E402


class FakeDriver:
    """get() 이 fail_times 번 실패한 뒤 성공하는 가짜 드라이버."""
    title = "가짜"
    current_url = "https://example.test/list"
    page_source = "<html></html>"

    def __init__(self, fail_times):
        self.fail_times = fail_times
        self.get_calls = 0

    def get(self, url):
        self.get_calls += 1

    def find_elements(self, *a, **k):
        return []

    def find_element(self, *a, **k):
        raise RuntimeError("no body")

    def save_screenshot(self, f):
        pass


class OpenListPageTest(unittest.TestCase):
    def setUp(self):
        self._wait, self._sleep, self._dump = C.wait_for_list, C.time.sleep, C.dump_page_diag
        C.time.sleep = lambda s: None
        self.dumps = []
        C.dump_page_diag = lambda d, tag: self.dumps.append(tag)

    def tearDown(self):
        C.wait_for_list, C.time.sleep, C.dump_page_diag = self._wait, self._sleep, self._dump

    def _wait_fail_first(self, n):
        state = {"n": 0}

        def fake(driver, timeout=15):
            state["n"] += 1
            if state["n"] <= n:
                raise C.TimeoutException("list not shown")
        C.wait_for_list = fake

    def test_succeeds_after_a_failed_attempt_and_leaves_a_diagnostic(self):
        self._wait_fail_first(1)
        d = FakeDriver(0)
        C.open_list_page(d, "https://example.test/list", "start", tries=3)
        self.assertEqual(d.get_calls, 2)
        self.assertEqual(self.dumps, ["start_1"])

    def test_raises_the_last_error_after_all_tries(self):
        self._wait_fail_first(99)
        d = FakeDriver(0)
        with self.assertRaises(C.TimeoutException):
            C.open_list_page(d, "https://example.test/list", "start", tries=3)
        self.assertEqual(d.get_calls, 3)
        self.assertEqual(self.dumps, ["start_1", "start_2", "start_3"])


class FakeWs:
    def __init__(self, n_rows):
        self.n = n_rows

    def col_values(self, c):
        return ["h"] + ["x"] * self.n if self.n >= 0 else []


class FakeSh:
    def __init__(self, tabs):
        self.tabs = tabs

    def worksheet(self, name):
        if name not in self.tabs:
            raise KeyError(name)
        return FakeWs(self.tabs[name])


class WeekTabGuardTest(unittest.TestCase):
    def test_empty_current_tab_keeps_previous_week(self):
        self.assertFalse(C.week_tab_has_enough_data(FakeWs(0), FakeSh({"prev": 11319}), "prev"))

    def test_partial_current_tab_below_half_of_previous_keeps_it(self):
        self.assertFalse(C.week_tab_has_enough_data(FakeWs(3000), FakeSh({"prev": 11319}), "prev"))

    def test_enough_data_allows_cleanup(self):
        self.assertTrue(C.week_tab_has_enough_data(FakeWs(9000), FakeSh({"prev": 11319}), "prev"))

    def test_no_previous_tab_needs_only_the_minimum(self):
        self.assertTrue(C.week_tab_has_enough_data(FakeWs(500), FakeSh({}), "prev"))
        self.assertFalse(C.week_tab_has_enough_data(FakeWs(50), FakeSh({}), "prev"))

    def test_unknown_current_tab_is_not_enough(self):
        self.assertFalse(C.week_tab_has_enough_data(None, FakeSh({}), "prev"))


if __name__ == "__main__":
    unittest.main()
