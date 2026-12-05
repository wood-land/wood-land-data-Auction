# -*- coding: utf-8 -*-
import datetime as dt
import json
import os
import sqlite3
import tempfile
import unittest

import check_health as H

WF = os.path.join(os.path.dirname(__file__), "..", "..", ".github", "workflows", "collect-gosigongo.yml")


class CheckHealthTest(unittest.TestCase):
    def test_region_list_matches_workflow(self):
        text = open(WF, encoding="utf-8").read()
        for r in H.REGIONS + H.WIDE:
            self.assertIn(f'"{r}"', text)

    def test_stale_and_missing_db_reported(self):
        now = dt.datetime(2026, 12, 10, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            for region, day in (("강원", "2026-12-09"), ("경기", "2026-12-01")):
                con = sqlite3.connect(os.path.join(d, region + ".sqlite"))
                con.execute("create table runs(job text, finished_at text)")
                con.execute("insert into runs values('gazette', ?)", (day + "T00:00:00+00:00",))
                con.commit()
                con.close()
            problems = H.check_dbs(d, now)
        self.assertFalse([p for p in problems if p.startswith("강원")])
        self.assertTrue([p for p in problems if p.startswith("경기: gazette")])
        self.assertTrue([p for p in problems if p == "충남: DB 파일 없음"])

    def test_failed_job_in_last_run_reported(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "r.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"url": "u", "jobs": [{"name": "plan", "conclusion": "success"},
                                                {"name": "collect (인천)", "conclusion": "failure"}]}, f)
            self.assertIn("collect (인천)=failure", H.check_last_run(p)[0])


if __name__ == "__main__":
    unittest.main()
