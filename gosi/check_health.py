# -*- coding: utf-8 -*-
"""고시공고 수집 상태 점검(읽기 전용). 문제가 있으면 종료코드 1.

① 지역·기관 DB 의 마지막 수집(runs.finished_at, gosigongo·gazette 각각)이 기준일보다 오래됐는지
② (--runs 파일) 가장 최근에 끝난 예약 실행에 성공하지 못한 job 이 있는지

사용: python check_health.py <DB 저장소 폴더>/gosi [--runs last_run.json]
"""
import argparse
import datetime as dt
import json
import os
import sqlite3
import sys

# collect-gosigongo.yml 의 plan 단계와 같은 목록(tests/test_check_health.py 가 어긋남을 잡는다)
REGIONS = ["강원", "경기", "경남", "경북", "광주", "대구", "대전", "부산", "세종", "울산", "인천", "전남", "전북", "제주", "충남", "충북"]
WIDE = ["중앙국토부", "중앙환경청", "중앙보상", "중앙국방", "공기업개발공사", "공기업도시공사", "관보"]
MAX_AGE = {**{r: 6 for r in REGIONS}, **{r: 7 for r in WIDE}}  # 지자체는 4일, 전국 그룹은 5일 주기 + 여유 2일


def check_dbs(folder, now):
    problems = []
    for region, limit in MAX_AGE.items():
        path = os.path.join(folder, region + ".sqlite")
        if not os.path.isfile(path):
            problems.append(f"{region}: DB 파일 없음")
            continue
        try:
            con = sqlite3.connect(f"file:{os.path.abspath(path)}?mode=ro", uri=True)
            rows = con.execute("SELECT job, MAX(finished_at) FROM runs WHERE job IN ('gosigongo','gazette') GROUP BY job").fetchall()
            con.close()
        except sqlite3.Error as e:
            problems.append(f"{region}: DB 를 읽지 못함({e})")
            continue
        if not rows:
            problems.append(f"{region}: 수집 기록 없음")
        for job, last in rows:
            age = (now - dt.datetime.fromisoformat(last)).total_seconds() / 86400
            if age > limit:
                problems.append(f"{region}: {job} 마지막 수집 {last[:10]} ({age:.0f}일 전, 기준 {limit}일)")
    return problems


def check_last_run(path):
    """path: `gh run view --json url,jobs` 결과."""
    with open(path, encoding="utf-8") as f:
        run = json.load(f)
    bad = [f"{j['name']}={j['conclusion']}" for j in run.get("jobs", []) if j["conclusion"] not in ("success", "skipped")]
    return [f"최근 예약 실행 실패: {', '.join(bad)} {run.get('url', '')}"] if bad else []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--runs")
    a = ap.parse_args()
    problems = check_dbs(a.folder, dt.datetime.now(dt.timezone.utc))
    if a.runs:
        problems += check_last_run(a.runs)
    for p in problems:
        print(f"::error::{p}")
    print(f"점검 {len(MAX_AGE)}곳, 문제 {len(problems)}건")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
