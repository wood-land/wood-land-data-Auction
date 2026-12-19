"""카카오 PNU 조회: 연속 통신 실패 차단기, 지번 불일치 거부(2026-12-19).
배경: 러너에서 dapi.kakao.com 이 ConnectTimeout 으로 막히자 주소 1개당 약 33초가 걸려 수집이 마감(320분)에 걸렸다.
실행: auction 폴더에서 `python -m unittest discover -s tests -v` (네트워크 없이 돈다)"""
import os
import sys
import time
import unittest

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import crawler as C  # noqa: E402


class FakeResp:
    status_code = 200

    def __init__(self, addr):
        self._a = addr

    def raise_for_status(self):
        pass

    def json(self):
        return {"documents": [{"address": self._a}]}


class FakeSession:
    def __init__(self, fn):
        self.fn = fn
        self.calls = 0

    def get(self, *a, **k):
        self.calls += 1
        return self.fn(k["params"]["query"])


def addr(main, sub="", mountain="N", name=""):
    return {"b_code": "4311310100", "main_address_no": str(main), "sub_address_no": str(sub),
            "mountain_yn": mountain, "address_name": name}


class PnuTest(unittest.TestCase):
    def setUp(self):
        C.KAKAO_REST_API_KEY = "x"
        C._PNU_CACHE.clear()
        C._PNU_REASON.clear()
        C._kakao_net_fails = 0
        C._kakao_open_until = 0.0
        C._kakao_skipped = 0
        C._kakao_mismatch = 0
        self._sleep = time.sleep
        time.sleep = lambda s: None

    def tearDown(self):
        time.sleep = self._sleep
        C._KAKAO_SESSION = None

    def test_normal(self):
        C._KAKAO_SESSION = FakeSession(lambda q: FakeResp(addr(712, 94)))
        self.assertEqual(C.lookup_pnu("충청북도 충주시 중앙탑면 용전리 712-94"), "4311310100" + "1" + "0712" + "0094")

    def test_breaker_opens_and_skips(self):
        def boom(q):
            raise requests.ConnectTimeout("x")
        s = FakeSession(boom)
        C._KAKAO_SESSION = s
        for i in range(30):
            self.assertEqual(C.lookup_pnu(f"충청북도 충주시 용전리 {i + 1}-1"), "")
        # 한도(5번) 이후에는 호출하지 않는다: 3회 재시도로 최대 6~8번 호출 후 멈춤
        self.assertLessEqual(s.calls, C.KAKAO_BREAKER_FAILS + 3)
        self.assertGreater(C._kakao_skipped, 20)
        # 통신 실패·건너뜀은 캐시하지 않는다
        self.assertEqual(len(C._PNU_CACHE), 0)

    def test_breaker_recovers_after_cooldown(self):
        def boom(q):
            raise requests.ConnectTimeout("x")
        C._KAKAO_SESSION = FakeSession(boom)
        for i in range(10):
            C.lookup_pnu(f"충청북도 충주시 용전리 {i + 1}-1")
        self.assertTrue(C._kakao_breaker_open())
        C._kakao_open_until = time.time() - 1          # 냉각 시간이 지남
        C._KAKAO_SESSION = FakeSession(lambda q: FakeResp(addr(7, 1)))
        self.assertEqual(C.lookup_pnu("충청북도 충주시 용전리 7-1"), "4311310100" + "1" + "0007" + "0001")

    def test_jibun_mismatch_rejected(self):
        # 712-94 를 찾았는데 카카오가 712-9 를 돌려준 경우: 다른 필지이므로 PNU 를 만들지 않는다
        C._KAKAO_SESSION = FakeSession(lambda q: FakeResp(addr(712, 9)))
        self.assertEqual(C.lookup_pnu("충청북도 충주시 중앙탑면 용전리 712-94"), "")
        self.assertEqual(C._kakao_mismatch, 1)
        self.assertIn("지번불일치", C._PNU_REASON[C._clean_address_for_pnu("충청북도 충주시 중앙탑면 용전리 712-94")])

    def test_mountain_jibun(self):
        C._KAKAO_SESSION = FakeSession(lambda q: FakeResp(addr(39, 13, "Y")))
        self.assertEqual(C.lookup_pnu("충청북도 충주시 앙성면 조천리 산39-13"), "4311310100" + "2" + "0039" + "0013")
        C._PNU_CACHE.clear()
        C._KAKAO_SESSION = FakeSession(lambda q: FakeResp(addr(39, 13, "N")))   # 산 여부가 다르면 거부
        self.assertEqual(C.lookup_pnu("충청북도 충주시 앙성면 조천리 산39-13"), "")

    def test_no_jibun_in_query_not_checked(self):
        self.assertIsNone(C._query_jibun("충청북도 충주시 용전리 일원"))
        self.assertTrue(C._jibun_agrees("충청북도 충주시 용전리 일원", addr(5, 1)))

    def test_blank_stats(self):
        vals = [["a", "필지별 주소", "pnu"], ["1", "충주 1-1", ""], ["2", "충주 2-1", "4311310100100020001"],
                ["3", "", ""], ["4", "충주 3-1"]]
        self.assertEqual(C.pnu_blank_stats(vals), (2, 3))
        self.assertEqual(C.pnu_blank_stats([]), (0, 0))
        self.assertEqual(C.pnu_blank_stats([["a", "b"]]), (0, 0))


if __name__ == "__main__":
    unittest.main()
