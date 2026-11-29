"""여러 조각(본 구역 + 떨어진 섬) 경계와 도면 색 영역 경계 추출 시험(2026-11-29, 거제 기업혁신파크 ME2026M002).
실행: eiass 폴더에서 `python -m unittest discover -s tests -v` (네트워크 없이 돈다)"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import figure  # noqa: E402
import run_contour  # noqa: E402


class RingsOfTest(unittest.TestCase):
    def test_single_and_multi(self):
        one = [[0, 0], [10, 0], [10, 10]]
        two = [one, [[20, 20], [30, 20], [30, 30]]]
        self.assertEqual(len(figure.rings_of(one)), 1)
        self.assertEqual(figure.rings_of(one)[0].shape, (3, 2))
        self.assertEqual(len(figure.rings_of(two)), 2)
        self.assertEqual(figure.rings_of(np.array(one, float))[0].shape, (3, 2))


class SitePngTest(unittest.TestCase):
    def test_both_rings_are_cut_out(self):
        img = np.full((200, 300, 3), 255, np.uint8)
        rings = [np.array([[10, 10], [90, 10], [90, 90], [10, 90]], float), np.array([[200, 120], [280, 120], [280, 190], [200, 190]], float)]
        A = np.array([[1.0, 0, 0], [0, -1.0, 0]])
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x_site.png"
            size = figure.write_site_png(img, rings, A, 5186, p)
            out = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
        self.assertIsNotNone(size)
        h, w = out.shape[:2]
        self.assertGreater(w, 270)                       # 본 구역(10~90)과 섬(200~280)을 모두 포함하는 폭
        alpha = out[:, :, 3]
        self.assertGreater(alpha[20:60, 20:60].mean(), 200)          # 본 구역 안쪽은 보임
        self.assertGreater(alpha[-60:-20, -60:-20].mean(), 200)      # 섬 안쪽도 보임
        self.assertLess(alpha[:, 120:180].mean(), 5)                 # 둘 사이는 투명


class TraceTest(unittest.TestCase):
    @staticmethod
    def _page():
        img = np.full((600, 800, 3), 255, np.uint8)
        cv2.rectangle(img, (150, 150), (550, 450), (60, 160, 240), -1)            # 본 구역(색 있음)
        cv2.rectangle(img, (150, 290), (550, 310), (255, 255, 255), -1)           # 안쪽의 흰 도로(빈틈)
        cv2.rectangle(img, (620, 200), (700, 280), (80, 190, 90), -1)             # 떨어진 섬
        cv2.rectangle(img, (20, 20), (120, 90), (0, 0, 255), -1)                  # 범례(지워야 함)
        cv2.putText(img, "text", (300, 560), cv2.FONT_HERSHEY_SIMPLEX, 1, (60, 60, 60), 2)   # 회색 글자(채도 없음)
        return img

    def test_main_and_island_without_legend(self):
        rings = run_contour.trace_rings(self._page(), exclude=[(0, 0, 150, 120)], close_r=15, min_ratio=0.02)
        areas = sorted((run_contour.ring_area(r) for r in rings), reverse=True)
        self.assertEqual(len(rings), 2)
        self.assertAlmostEqual(areas[0], 400 * 300, delta=400 * 300 * 0.04)      # 흰 도로가 메워져 본 구역 전체 면적
        self.assertAlmostEqual(areas[1], 80 * 80, delta=80 * 80 * 0.12)

    def test_legend_would_be_picked_without_exclude(self):
        rings = run_contour.trace_rings(self._page(), exclude=[], close_r=15, min_ratio=0.02)
        self.assertEqual(len(rings), 3)

    def test_small_noise_is_dropped(self):
        img = self._page()
        cv2.circle(img, (700, 500), 4, (0, 200, 200), -1)
        rings = run_contour.trace_rings(img, exclude=[(0, 0, 150, 120)], close_r=15, min_ratio=0.02)
        self.assertEqual(len(rings), 2)


if __name__ == "__main__":
    unittest.main()
