# -*- coding: utf-8 -*-
"""run_scheduled 의 멈춤 방지(2026-11-28 충남 러너 끊김 대응): 멈춘 항목은 포기하고 나머지는 계속한다."""
import os
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import run_scheduled as R  # noqa: E402


class Act:
    last = time.time()


class StallGuard(unittest.TestCase):
    def test_map_gives_none_for_hung_item_and_keeps_others(self):
        block = threading.Event()

        def fn(x):
            if x == 2:
                block.wait(30)  # 멈춘 게시판
            return {"v": x}

        act = Act()
        act.last = time.time()
        t0 = time.time()
        res = R.map_with_stall_guard(fn, [1, 2, 3, 4], 3, act, stall=2)
        block.set()
        self.assertEqual([r and r["v"] for r in res], [1, None, 3, 4])
        self.assertLess(time.time() - t0, 10)

    def test_map_exception_is_returned_not_raised(self):
        def fn(x):
            if x == 1:
                raise ValueError("boom")
            return {"v": x}

        act = Act()
        act.last = time.time()
        res = R.map_with_stall_guard(fn, [1, 2], 2, act, stall=5)
        self.assertIsInstance(res[0], ValueError)
        self.assertEqual(res[1], {"v": 2})

    def test_unit_gives_up_after_max_total_even_with_output(self):
        act = Act()

        def chatty():
            while True:  # 출력은 계속 나오지만 끝나지 않는 지자체
                act.last = time.time()
                time.sleep(0.2)

        done, value, err = R.run_with_stall_guard(chatty, act, stall=60, max_total=1)
        self.assertFalse(done)

    def test_checkpoint_is_noop_without_env(self):
        os.environ.pop("CHECKPOINT_COMMIT", None)
        self.assertIsNone(R.checkpoint(None, force=True))  # con 을 건드리지 않고 바로 반환


if __name__ == "__main__":
    unittest.main()
