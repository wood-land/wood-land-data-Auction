"""계획면적 읽기: python eiass/tests/test_plan_area.py"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.site import parse_plan_area


def test_overview_beats_partial_table_total():
    # 세종 신안지구(GG2026A005): 세대수 표의 '계 99,587' 을 전체 면적으로 읽던 오류
    texts = ["◦ 위    치 : 세종특별자치시 조치원읍 신안리 산 6-1번지 일원\n◦ 면    적 : 236,094㎡\n",
             "합 계 99,587 2,407 6,018", "합 계 99,587 100.0", "합  계 236,094 142,621"]
    assert parse_plan_area(texts) == 236094


def test_table_total_without_overview():
    assert parse_plan_area(["사업면적 : 243,774㎡", "합 계 243,774", "합 계 99,000"]) == 243774


if __name__ == "__main__":
    test_overview_beats_partial_table_total()
    test_table_total_without_overview()
    print("OK")
