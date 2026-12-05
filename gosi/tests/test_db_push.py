# -*- coding: utf-8 -*-
"""중간 저장이 열려 있는 DB 를 건드리지 않는지(2026-11-29~12-04 'attempt to write a readonly database' 회귀)."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from core.db_push import push_file  # noqa: E402


def git(cwd, *a):
    return subprocess.run(["git", "-C", cwd, "-c", "user.name=t", "-c", "user.email=t@t", *a],
                          check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


class DbPushTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        t = self.tmp.name
        origin, seed = os.path.join(t, "origin.git"), os.path.join(t, "seed")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", origin], check=True)
        subprocess.run(["git", "clone", "-q", origin, seed], check=True, capture_output=True)
        os.makedirs(os.path.join(seed, "gosi"))
        for name in ("인천", "대전"):
            c = sqlite3.connect(os.path.join(seed, "gosi", name + ".sqlite"))
            c.execute("create table t(x)")
            c.commit()
            c.close()
        git(seed, "add", "-A")
        git(seed, "commit", "-qm", "init")
        git(seed, "push", "-q", "origin", "HEAD:main")
        url = "file:///" + origin.replace(os.sep, "/").lstrip("/")
        self.origin, self.a, self.b = origin, os.path.join(t, "a"), os.path.join(t, "b")
        for d in (self.a, self.b):  # Actions 처럼 얕은 복제
            subprocess.run(["git", "clone", "-q", "--depth", "1", url, d], check=True, capture_output=True)

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, repo, name, value):
        path = os.path.join(repo, "gosi", name + ".sqlite")
        con = sqlite3.connect(path)
        con.execute("insert into t values(?)", (value,))
        con.commit()
        return con, path

    def rows(self, name):
        out = os.path.join(self.tmp.name, "out.sqlite")
        with open(out, "wb") as f:
            subprocess.run(["git", "-C", self.origin, "show", f"main:gosi/{name}.sqlite"], check=True, stdout=f)
        c = sqlite3.connect(out)
        r = [x for (x,) in c.execute("select x from t order by x")]
        c.close()
        return r

    def test_other_job_pushed_first_and_connection_stays_writable(self):
        con, path = self.add(self.a, "인천", 1)
        other, other_path = self.add(self.b, "대전", 9)
        self.assertTrue(push_file(other_path, "대전", wait=(0, 0)))
        self.assertTrue(push_file(path, "중간 1", wait=(0, 0)))
        con.execute("insert into t values(2)")  # 예전 방식은 여기서 readonly 오류
        con.commit()
        self.assertTrue(push_file(path, "최종", wait=(0, 0)))
        self.assertFalse(push_file(path, "변화 없음", wait=(0, 0)))
        self.assertEqual(self.rows("인천"), [1, 2])
        self.assertEqual(self.rows("대전"), [9])
        con.close()
        other.close()

    def test_refuses_to_overwrite_same_file_changed_elsewhere(self):
        con, path = self.add(self.a, "인천", 1)
        other, other_path = self.add(self.b, "인천", 7)
        push_file(other_path, "다른 곳", wait=(0, 0))
        with self.assertRaises(RuntimeError):
            push_file(path, "덮어쓰기", wait=(0, 0))
        self.assertEqual(self.rows("인천"), [7])
        con.close()
        other.close()


if __name__ == "__main__":
    unittest.main()
