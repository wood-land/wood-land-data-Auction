"""2026-12-11: PC 수집(run_blocked_local)이 pull 로 받은 코드에 새 패키지(requirements.txt 변경)가 있으면 그 실행에서 바로 설치한다.
run_pc_all.py 는 pull 보다 먼저 requirements 를 설치하므로, 이게 없으면 새 패키지(msoffcrypto-tool 등)는 다음 실행에서야 깔렸다."""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import run_blocked_local as R  # noqa: E402


class InstallAfterPullTest(unittest.TestCase):
    def test_installs_when_requirements_changed(self):
        calls = []
        self.assertTrue(R.install_if_requirements_changed("abc", call=lambda a, cwd: calls.append(a) or 0, changed=True))
        self.assertEqual(len(calls), 1)
        self.assertIn("requirements.txt", calls[0])
        self.assertEqual(calls[0][0], sys.executable)

    def test_skips_when_unchanged(self):
        calls = []
        R.install_if_requirements_changed("abc", call=lambda a, cwd: calls.append(a) or 0, changed=False)
        self.assertEqual(calls, [])

    def test_failure_does_not_stop(self):
        self.assertFalse(R.install_if_requirements_changed("abc", call=lambda a, cwd: 1, changed=True))

    def test_requirements_changed_with_real_git(self):
        with tempfile.TemporaryDirectory() as d:
            def g(*a):
                subprocess.run(["git", *a], cwd=d, check=True, capture_output=True)
            g("init", "-q")
            g("config", "user.email", "t@example.com")
            g("config", "user.name", "t")
            open(os.path.join(d, "requirements.txt"), "w").write("requests\n")
            g("add", ".")
            g("commit", "-qm", "1")
            first = subprocess.run(["git", "rev-parse", "HEAD"], cwd=d, capture_output=True, text=True).stdout.strip()
            open(os.path.join(d, "other.txt"), "w").write("x")
            g("add", ".")
            g("commit", "-qm", "2")
            self.assertFalse(R.requirements_changed(first, d))
            open(os.path.join(d, "requirements.txt"), "a").write("msoffcrypto-tool\n")
            g("add", ".")
            g("commit", "-qm", "3")
            self.assertTrue(R.requirements_changed(first, d))
            self.assertTrue(R.requirements_changed("", d))


if __name__ == "__main__":
    unittest.main()
