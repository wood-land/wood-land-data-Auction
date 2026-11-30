"""목록 페이지 일부 stale·재훑기 종료 판정 테스트(2026-11-30).
배경: W48 수집이 사이트 총 8,958건 중 8,824건(수동 실행은 8,949건 중 8,652건)만 스캔해 '건수검증 실패'로 끝났다.
 1) 한 페이지에서 일부(81건)만 stale 로 빠지면 그 페이지를 다시 읽지 않고 넘어가 물건이 통째로 누락됐다(전부 실패한 페이지만 재시도했음).
 2) 놓친 물건을 채우려는 재훑기는 이미 처리한 물건만 있는 1~2쪽을 '추출된 데이터 없음'으로 보고 2쪽에서 끝나 한 건도 못 채웠다.
실행: auction 폴더에서 `python -m unittest discover -s tests -v`"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import crawler as C  # noqa: E402


class StalePageRetryTest(unittest.TestCase):
    def test_partial_stale_triggers_a_reread(self):
        self.assertTrue(C.stale_page_needs_retry(81, 0))      # 100건 중 81건 stale (예전엔 재시도 안 함)
        self.assertTrue(C.stale_page_needs_retry(1, 2))

    def test_no_stale_no_retry(self):
        self.assertFalse(C.stale_page_needs_retry(0, 0))

    def test_retry_limit_is_respected(self):
        self.assertFalse(C.stale_page_needs_retry(5, C.PAGE_STALE_RETRY_LIMIT))
        self.assertTrue(C.stale_page_needs_retry(5, C.PAGE_STALE_RETRY_LIMIT - 1))


class RescanEndTest(unittest.TestCase):
    def test_page_of_already_seen_items_is_not_the_end(self):
        self.assertFalse(C.page_has_no_data(0, 100, 2))       # 재훑기의 2쪽: 전부 이미 처리한 물건

    def test_page_with_new_items_is_not_the_end(self):
        self.assertFalse(C.page_has_no_data(30, 0, 5))

    def test_empty_page_after_the_first_is_the_end(self):
        self.assertTrue(C.page_has_no_data(0, 0, 2))

    def test_first_page_is_never_the_end(self):
        self.assertFalse(C.page_has_no_data(0, 0, 1))


if __name__ == "__main__":
    unittest.main()
