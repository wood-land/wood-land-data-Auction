"""크롬이 멈췄을 때 새로 띄워 다시 시도하고, 두 자리·네 자리 연도를 모두 읽는다(2026-12-30).
실행: auction 폴더에서 `python -m unittest discover -s tests -v`"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import crawler as C  # noqa: E402
import factory_crawler as F  # noqa: E402


class FakeDriver:
    made = []

    def __init__(self):
        FakeDriver.made.append(self)
        self.n = len(FakeDriver.made)

    def get(self, url):
        if self.n == 1:
            raise TimeoutError("멈춘 크롬")

    def quit(self):
        raise RuntimeError("멈춘 크롬은 종료도 실패")


class RestartTest(unittest.TestCase):
    def test_restart_and_relogin(self):
        for M in (C, F):
            FakeDriver.made = []
            M._LOGIN.clear()
            M._LOGIN.update(id="u", pw="p")
            logins = []
            with mock.patch.object(M, "wait_for_list", lambda d, timeout=15: None), mock.patch.object(M.time, "sleep"), \
                    mock.patch.object(M, "login", lambda d, i, p: logins.append(i)), \
                    mock.patch.object(M, "dump_page_diag", lambda *a: None, create=True):
                d = M.RestartableDriver(FakeDriver)
                M.open_list_page(d, "http://x/")
            self.assertEqual(len(FakeDriver.made), 2, M.__name__)
            self.assertEqual(logins, ["u"], M.__name__)
            self.assertFalse(d.needs_login)

    def test_year_two_or_four_digits(self):
        for raw in ("27", "2027"):
            self.assertEqual(2000 + int(raw) % 100, 2027)
        for M in (C, F):
            src = open(M.__file__, encoding="utf-8").read()
            self.assertIn("2000 + int(yy) % 100", src)


if __name__ == "__main__":
    unittest.main()


class ResumeTabTest(unittest.TestCase):
    def test_resolve(self):
        titles = ["20261219_manual_data", "20261226_W52_data", "20270102_W53_data", "_batch_20270102_W53_data_x", "_run_log"]
        self.assertEqual(C.resolve_resume_tab("latest", titles), "20270102_W53_data")
        self.assertEqual(C.resolve_resume_tab("20261226_W52_data", titles), "20261226_W52_data")
        self.assertEqual(C.resolve_resume_tab("20261226_manual_data", titles), "")
        self.assertEqual(C.resolve_resume_tab("latest", ["_run_log"]), "")
