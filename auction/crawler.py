from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    NoSuchElementException, TimeoutException, StaleElementReferenceException,
    UnexpectedAlertPresentException
)
from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter
from datetime import datetime, timedelta, date
import os
import sys
import time
import re
import random
import io
import base64
import traceback
import threading
from urllib.parse import parse_qs, unquote

import requests
from bs4 import BeautifulSoup

try:
    import pdfplumber
except ImportError:
    pdfplumber = None

try:
    import gspread
    from google.oauth2.service_account import Credentials as GoogleCredentials
except ImportError:
    gspread = None
    GoogleCredentials = None

# ========================= 식별정보 (전부 Secrets/환경변수에서 읽음) =========================
# 리포지토리가 Public이므로, 대상 사이트 도메인/물건 종류 명칭/개인 이메일/시트ID처럼
# 검색으로 찾아질 수 있는 값은 코드에 절대 리터럴로 적지 않는다. 전부 GitHub Secrets에
# 등록해두고 실행 시점에 환경변수로 읽어온다 - Secrets는 값이 로그에도 마스킹되고,
# 저장소 코드/커밋 히스토리 어디에도 실제 값이 남지 않는다.
SITE_DOMAIN = os.environ.get("SITE_DOMAIN", "")          # 예: 실제 사이트 도메인
SITE_BASE = f"https://{SITE_DOMAIN}" if SITE_DOMAIN else ""
TYPE_A_LABEL = os.environ.get("TYPE_A_LABEL", "TYPE_A")  # 예: 물건종류 A명칭
TYPE_B_LABEL = os.environ.get("TYPE_B_LABEL", "TYPE_B")  # 예: 물건종류 B명칭
TYPE_HEADER_LABEL = f"{TYPE_A_LABEL}/{TYPE_B_LABEL}"
LOGIN_ID = os.environ.get("SITE_LOGIN_ID", "")
LOGIN_PW = os.environ.get("SITE_LOGIN_PW", "")
GOOGLE_SHEET_ID = os.environ.get("GOOGLE_SHEET_ID", "")
GOOGLE_SHEET_SHARE_EMAIL = os.environ.get("SHARE_EMAIL", "")

# ========================= 사용자 설정 =========================
DAYS_AHEAD = 60
CTGR_VALUE = '30'
SAVE_DIR = "/tmp/"
MAX_PAGES = 500
LIST_PAGE_SIZE = "100"
TEMPLATE_HEADERS = [
    TYPE_HEADER_LABEL, '사건번호', '주소', '참고사항', '용도', '면적', '진행상태',
    '최저가율', '최저가', '감평가', '입찰일', '상세페이지', '신규여부',
    '지분 여부', '필지별 주소', 'pnu', '토지이용계획', '소유자', '키워드'
]

FETCH_DETAIL_DOCS = True
DETAIL_PAGE_DELAY = (1.0, 2.0)
PDF_DOWNLOAD_DELAY = (0.6, 1.5)
PAGE_CLICK_DELAY = (1.5, 3.0)
AC_COL = 29
CURRENCY_COLUMNS = (6, 9, 10)

GOOGLE_SHEETS_ENABLED = True
GOOGLE_CREDENTIALS_PATH_CANDIDATES = []
GOOGLE_SHEET_WEEK_RETENTION = 1  # 이번 주 탭만 남기고 지난 주차는 자동 삭제(과거 데이터 불필요)
AUTOSAVE_EVERY_N_ITEMS = 50
MAX_RECOLLECT_ATTEMPTS = 2  # 사이트 총 건수보다 스캔 건수가 부족하면 최대 이만큼 다시 훑는다(1회차 포함)
# (2026-09-30 추가) 한 페이지 안의 행이 "전부" StaleElementReferenceException으로 실패하면
# (페이지 전환 타이밍 문제로 실제 사례 확인됨 - 2026-09-25/26 실행에서 7,383건 중 1,972건만
# 스캔한 채 조기 종료) "마지막 페이지"가 아니라 "일시적 오류"로 보고 같은 페이지를 다시 읽는다.
# 이 재시도 한도를 넘기면 그때는 정말로 끝난 것으로 보고 다음 단계로 넘어간다.
PAGE_STALE_RETRY_LIMIT = 3


def stale_page_needs_retry(page_stale_count, retries, limit=None):
    """한 페이지에서 일부라도 일시적 오류(stale)로 추출에 실패했고 아직 재시도 횟수가 남았으면 True(같은 페이지를 다시 읽는다)."""
    return page_stale_count > 0 and retries < (PAGE_STALE_RETRY_LIMIT if limit is None else limit)


def page_has_no_data(extracted, seen, page_num):
    """2쪽 이후 페이지에서 새로 추출한 것도, 이미 처리한 것도 없으면 목록의 끝. 이미 처리한 물건만 있는 페이지(재훑기)는 끝이 아니다."""
    return extracted == 0 and seen == 0 and page_num > 1

# (2026-09-19) 워크플로우 timeout-minutes에 걸려 "실행" 단계가 강제 취소되면 main()의 finally
# (=임시 배치 탭 -> 공유 주차 탭 병합)까지 도달하지 못해 그 실행의 데이터가 임시 배치 탭에만
# 남고, 12시간 뒤 다음 실행이 그 탭을 방치 탭으로 보고 삭제해버리는 사고가 있었다(금요일 데이터
# 소실의 원인). 그래서 워크플로우 timeout보다 충분히 일찍 스스로 수집을 멈추고 정상적으로
# 병합 단계까지 가도록 마감 시각을 둔다. 0이면 마감 없음(로컬 실행용).
RUN_DEADLINE_MINUTES = float(os.environ.get("RUN_DEADLINE_MINUTES", "0") or 0)
_RUN_START_MONOTONIC = time.monotonic()


class RunDeadlineReached(BaseException):
    """수집 마감 시각 도달. BaseException이라 물건 단위 `except Exception`에 삼켜지지 않는다."""


def check_run_deadline():
    if RUN_DEADLINE_MINUTES > 0 and (time.monotonic() - _RUN_START_MONOTONIC) / 60 >= RUN_DEADLINE_MINUTES:
        raise RunDeadlineReached()

# --- GitHub Actions 환경변수 연동 (수집 범위/최저가격 상한/실행 트리거 종류) ---
COLLECT_MODE_ENV = os.environ.get("COLLECT_MODE", "both")
# (2026-09-07, 로컬 v32 반영) 감정가격(APSL) 기준 대신 최저가격(MINB) 기준으로 필터링한다.
# 워크플로우/Secrets 쪽 입력 이름은 하위 호환을 위해 그대로 APSL_AMT_END를 유지하되,
# 내부적으로는 "최저가격 상한"을 의미하는 값으로 사용한다.
MINB_AMT_END_ENV = os.environ.get("APSL_AMT_END", "500000000")
# TRIGGER_TYPE: 워크플로우가 "schedule"(예약)로 시작됐는지, 그 외(수동 실행 등)로
# 시작됐는지를 나타낸다. 워크플로우 파일에서 github.event_name 값을 그대로 넘겨준다.
# 기본값을 "manual"로 둔 이유: 이 값을 못 받아오는 상황(예: 로컬에서 직접 실행,
# 워크플로우 설정 누락 등)에서는 안전한 쪽(=예약 전용 탭을 건드리지 않는 별도 탭)으로
# 동작하도록 하기 위함이다 - "schedule"로 잘못 오인해서 예약 데이터가 있는 탭을
# 건드리는 사고보다는, 별도 탭에 쓰는 게 항상 더 안전하다.
TRIGGER_TYPE_ENV = os.environ.get("TRIGGER_TYPE", "manual")


_creds_json_env = os.environ.get("GOOGLE_SA_KEY_JSON", "")
if _creds_json_env:
    _tmp_cred_path = "/tmp/google_credentials.json"
    with open(_tmp_cred_path, "w", encoding="utf-8") as f:
        f.write(_creds_json_env)
    GOOGLE_CREDENTIALS_PATH_CANDIDATES = [_tmp_cred_path] + GOOGLE_CREDENTIALS_PATH_CANDIDATES


def _resolve_google_credentials_path(candidates):
    for path in candidates:
        if os.path.exists(path):
            return path
    return candidates[0] if candidates else ""


GOOGLE_CREDENTIALS_PATH = _resolve_google_credentials_path(GOOGLE_CREDENTIALS_PATH_CANDIDATES)
# ================================================================

오늘 = datetime.now()
start_date_str = 오늘.strftime('%Y-%m-%d')
end_date_str = (오늘 + timedelta(days=DAYS_AHEAD)).strftime('%Y-%m-%d')
# 로컬 엑셀 파일명은 main()에서 실제 사용된 구글 시트 탭 이름(예약 전용 탭인지 수동
# 전용 탭인지에 따라 달라짐)에 맞춰 그 이름 그대로 ".xlsx"만 붙여서 결정한다 - 그래야
# 어떤 실행이 만든 파일인지 파일명만 보고도 바로 알 수 있고, 탭 이름과 파일명이 항상
# 정확히 짝을 이룬다.

BASE_URL = f"{SITE_BASE}/ca/caList.php?srchHistory=1"

PA_BASE_URL = f"{SITE_BASE}/pa/paList.php?srchHistory=1"
PA_CTGR_VALUE = '10100'
PA_PRPTDVSN_VALUES = [
    ('seizure', '압류재산'), ('other_general', '기타일반재산'),
    ('finance_collateral', '금융권담보재산'), ('bankruptcy', '파산재산'),
    ('public', '공유재산'), ('public_development', '공공개발재산'),
    ('acquired', '유입재산'), ('entrusted', '수탁재산'), ('disused', '불용품'),
]

AMOUNT_OPTIONS = [
    (1000000, "1백만"), (2000000, "2백만"), (3000000, "3백만"), (4000000, "4백만"),
    (5000000, "5백만"), (6000000, "6백만"), (7000000, "7백만"), (8000000, "8백만"),
    (9000000, "9백만"), (10000000, "1천만"), (20000000, "2천만"), (30000000, "3천만"),
    (40000000, "4천만"), (50000000, "5천만"), (60000000, "6천만"), (70000000, "7천만"),
    (80000000, "8천만"), (90000000, "9천만"), (100000000, "1억"), (150000000, "1억 5천만"),
    (200000000, "2억"), (250000000, "2억 5천만"), (300000000, "3억"), (350000000, "3억 5천만"),
    (400000000, "4억"), (450000000, "4억 5천만"), (500000000, "5억"), (600000000, "6억"),
    (700000000, "7억"), (800000000, "8억"), (900000000, "9억"), (1000000000, "10억"),
    (1100000000, "11억"), (1200000000, "12억"), (1300000000, "13억"), (1400000000, "14억"),
    (1500000000, "15억"), (1600000000, "16억"), (1700000000, "17억"), (1800000000, "18억"),
    (1900000000, "19억"), (2000000000, "20억"), (3000000000, "30억"), (4000000000, "40억"),
    (5000000000, "50억"), (6000000000, "60억"), (7000000000, "70억"), (8000000000, "80억"),
    (9000000000, "90억"), (10000000000, "100억"), (20000000000, "200억"), (30000000000, "300억"),
    (40000000000, "400억"), (50000000000, "500억"), (60000000000, "600억"), (70000000000, "700억"),
    (80000000000, "800억"), (90000000000, "900억"), (100000000000, "1000억"),
]
DEFAULT_APSL_AMT_END = 500000000


# (2026-10-04) 같은 물건이 2번씩 저장되는 문제 방지: 이번 실행에서 이미 시트에 기록한(또는 구글 시트에서
# 불러온 기존) 행의 키를 기억해두고, 같은 키의 행은 다시 쓰지 않는다. 키에 chkNo(페이지 내 순번)는
# 넣지 않는다 - 재수집 때는 같은 물건이라도 순번이 달라질 수 있기 때문이다.
_WRITTEN_ROW_KEYS = set()


def _tid_from_url(url):
    m = re.search(r"(?:tid|cltrNo)=(\d+)", str(url or ""))
    return m.group(1) if m else ""


# ===================== PNU (카카오 주소검색) =====================
# 필지별 주소(14번 열)로 카카오 주소검색을 호출해 PNU(19자리)를 만들어 15번 열에 채운다.
# 같은 주소는 캐시해 다시 호출하지 않는다. 키가 없거나 실패하면 빈 값으로 두고 크롤링은 계속한다.
KAKAO_REST_API_KEY = os.environ.get("KAKAO_REST_API_KEY", "").strip()
KAKAO_ADDR_URL = "https://dapi.kakao.com/v2/local/search/address.json"
PNU_COL = 15
PNU_ADDR_COL = 14
PNU_BACKFILL_EXISTING = os.environ.get("PNU_BACKFILL_EXISTING", "1") == "1"
_PNU_CACHE = {}
_PNU_REASON = {}   # 실패한 주소 -> 실패 사유(원인 파악용 로그)
_KAKAO_SESSION = None
_kakao_key_warned = False
# (2026-12-19) 카카오 연결 불가 차단기: 러너에서 dapi.kakao.com 이 ConnectTimeout 으로 몇 시간씩 막히면
# 주소 1개당 약 33초(10초x3회+대기)가 걸려 수집이 320분 마감 안에 끝나지 못했다(처리 517/8,961건).
# 통신 오류가 연속 KAKAO_BREAKER_FAILS 번 나면 KAKAO_BREAKER_COOLDOWN 초 동안 카카오 호출을 건너뛴다.
# 건너뛴 주소는 캐시하지 않고 PNU 를 빈 값으로 둔다 -> 다음 수집 때 PNU_BACKFILL_EXISTING 이 채운다.
KAKAO_BREAKER_FAILS = int(os.environ.get("KAKAO_BREAKER_FAILS", "5"))
KAKAO_BREAKER_COOLDOWN = int(os.environ.get("KAKAO_BREAKER_COOLDOWN", "600"))
KAKAO_TIMEOUT = (4, 8)   # (연결, 읽기) 초
PNU_BLANK_ALERT_MIN = int(os.environ.get("PNU_BLANK_ALERT_MIN", "20"))      # PNU 빈 행이 이 건수 이상이고
PNU_BLANK_ALERT_RATIO = float(os.environ.get("PNU_BLANK_ALERT_RATIO", "0.1"))  # 이 비율 이상이면 알림(실패 표시)
_kakao_lock = threading.Lock()
_kakao_net_fails = 0
_kakao_open_until = 0.0
_kakao_skipped = 0
_kakao_mismatch = 0


def _kakao_breaker_open():
    global _kakao_skipped
    with _kakao_lock:
        if time.time() < _kakao_open_until:
            _kakao_skipped += 1
            return True
    return False


def _kakao_net_result(ok):
    """통신 성공/실패를 기록한다. 연속 실패가 한도에 닿으면 차단기를 연다."""
    global _kakao_net_fails, _kakao_open_until
    with _kakao_lock:
        if ok:
            _kakao_net_fails = 0
            return
        _kakao_net_fails += 1
        if _kakao_net_fails >= KAKAO_BREAKER_FAILS and time.time() >= _kakao_open_until:
            _kakao_open_until = time.time() + KAKAO_BREAKER_COOLDOWN
            _kakao_net_fails = 0
            print(f"[PNU] 카카오 연결이 연속 {KAKAO_BREAKER_FAILS}번 실패해 {KAKAO_BREAKER_COOLDOWN // 60}분 동안 "
                  f"카카오 조회를 건너뜁니다(PNU 는 빈 값, 다음 수집 때 채워짐).")


def _query_jibun(addr):
    """조회 주소 끝의 지번 -> (산여부, 본번, 부번). 지번이 없으면 None."""
    m = re.search(r"(산)?\s*(\d+)(?:-(\d+))?\s*$", addr)
    if not m:
        return None
    return (1 if m.group(1) else 0, int(m.group(2)), int(m.group(3) or 0))


def _jibun_agrees(addr, a):
    """카카오 결과가 조회한 지번과 같은지. 본번·부번·산여부가 다르면 다른 필지를 잘못 집은 것이다."""
    q = _query_jibun(addr)
    if q is None:
        return True
    try:
        main_no = int(str(a.get("main_address_no") or "0"))
        sub_no = int(str(a.get("sub_address_no") or "0") or 0)
    except ValueError:
        return False
    return q == (1 if a.get("mountain_yn") == "Y" else 0, main_no, sub_no)


def _clean_address_for_pnu(address):
    addr = re.sub(r"\s+", " ", str(address or "")).strip()
    addr = re.sub(r"외\s*\d+\s*필지", "", addr)        # "외 3필지" 표기 제거
    addr = re.sub(r"\([^)]*\)\s*$", "", addr).strip()  # 끝의 괄호 설명 제거
    return addr


def pnu_blank_stats(values):
    """시트 값(헤더 포함 2차원 목록)에서 필지별 주소는 있는데 pnu 가 빈 행 수와 주소 있는 전체 행 수를 센다."""
    if not values:
        return 0, 0
    head = [str(h).strip() for h in values[0]]
    if "pnu" not in head or "필지별 주소" not in head:
        return 0, 0
    pi, ai = head.index("pnu"), head.index("필지별 주소")
    blank = total = 0
    for r in values[1:]:
        addr = str(r[ai]).strip() if ai < len(r) else ""
        if not addr:
            continue
        total += 1
        if not (str(r[pi]).strip() if pi < len(r) else ""):
            blank += 1
    return blank, total


def lookup_pnu(address):
    """주소 -> PNU(19자리: 법정동코드 10 + 산여부 1 + 본번 4 + 부번 4). 못 구하면 ""."""
    global _KAKAO_SESSION, _kakao_key_warned
    if not KAKAO_REST_API_KEY:
        if not _kakao_key_warned:
            print("[PNU] KAKAO_REST_API_KEY가 없어 PNU 조회를 건너뜁니다.")
            _kakao_key_warned = True
        return ""
    addr = _clean_address_for_pnu(address)
    if not addr:
        return ""
    if addr in _PNU_CACHE:
        return _PNU_CACHE[addr]
    if _kakao_breaker_open():
        return ""   # 캐시하지 않는다(차단기가 풀린 뒤 다시 조회할 수 있게)
    if _KAKAO_SESSION is None:
        _KAKAO_SESSION = requests.Session()

    pnu = ""
    reason = "알수없음"
    for attempt in range(3):
        try:
            r = _KAKAO_SESSION.get(
                KAKAO_ADDR_URL, headers={"Authorization": f"KakaoAK {KAKAO_REST_API_KEY}"},
                params={"query": addr}, timeout=KAKAO_TIMEOUT)
            _kakao_net_result(True)
            if r.status_code == 429:
                reason = "카카오429(호출한도)"
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code in (401, 403):
                reason = f"카카오인증오류{r.status_code}(키/권한 확인)"
                print(f"[PNU] 카카오 인증 오류 HTTP {r.status_code}: {r.text[:150]}")
                break
            r.raise_for_status()
            docs = r.json().get("documents") or []
            if not docs:
                reason = "검색결과없음(주소 오타/번지없음)"
                break
            a = docs[0].get("address")
            if not a:
                reason = "지번주소없음(도로명/지역만 검색됨)"
                break
            b_code = a.get("b_code") or ""
            main_no = str(a.get("main_address_no") or "").strip()
            if len(b_code) < 10:
                reason = "법정동코드없음"
            elif not _jibun_agrees(addr, a):
                global _kakao_mismatch
                _kakao_mismatch += 1
                reason = f"지번불일치(조회 '{addr}' / 결과 '{a.get('address_name')}')"
            elif not main_no.isdigit() or int(main_no) <= 0:
                reason = "본번없음(번지 미기재)"
            else:
                sub_no = str(a.get("sub_address_no") or "0").strip()
                sub_no = sub_no if sub_no.isdigit() else "0"
                mountain = "2" if a.get("mountain_yn") == "Y" else "1"
                pnu = f"{b_code[:10]}{mountain}{int(main_no):04d}{int(sub_no):04d}"
                reason = ""
            break
        except Exception as e:
            reason = f"통신오류({type(e).__name__})"
            _kakao_net_result(False)
            if _kakao_breaker_open():
                return ""   # 방금 차단기가 열렸다: 이 주소도 캐시하지 않고 건너뜀
            if attempt == 2:
                print(f"[PNU] 카카오 조회 실패: '{addr}' -> {type(e).__name__}: {str(e)[:120]}")
            else:
                time.sleep(1.0 * (attempt + 1))
    if reason.startswith("통신오류"):
        return ""   # 통신 실패는 캐시하지 않는다(다음에 다시 시도)
    _PNU_CACHE[addr] = pnu
    if not pnu:
        _PNU_REASON[addr] = reason
    return pnu


def prefetch_pnus(addresses, workers=8):
    """주소 목록의 PNU를 병렬로 미리 조회해 캐시에 채운다(기존 행 채우기용)."""
    from concurrent.futures import ThreadPoolExecutor
    todo = []
    seen = set()
    for a in addresses:
        c = _clean_address_for_pnu(a)
        if c and c not in _PNU_CACHE and c not in seen:
            seen.add(c)
            todo.append(c)
    if not todo or not KAKAO_REST_API_KEY:
        return
    print(f"[PNU] 기존 행 {len(todo):,}개 주소의 PNU를 미리 조회합니다...")
    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(lookup_pnu, todo))
    ok = sum(1 for c in todo if _PNU_CACHE.get(c))
    print(f"[PNU] 미리 조회 완료: 성공 {ok:,} / {len(todo):,}")


def fill_pnu(row_values):
    """행의 PNU 칸(15번 열)이 비어 있으면 필지별 주소(14번 열)로 채운다(제자리 수정)."""
    if len(row_values) <= PNU_COL or str(row_values[PNU_COL] or "").strip():
        return
    addr = row_values[PNU_ADDR_COL] if len(row_values) > PNU_ADDR_COL else ""
    if not addr:
        stat_inc("pnu_no_addr")
        return
    pnu = lookup_pnu(addr)
    if pnu:
        row_values[PNU_COL] = pnu
        stat_inc("pnu_ok")
    elif KAKAO_REST_API_KEY:
        reason = _PNU_REASON.get(_clean_address_for_pnu(addr), "알수없음")
        stat_inc("pnu_fail")
        stat_inc(f"pnu_fail_{reason.split('(')[0]}")
        record_issue("A" if row_values[0] == TYPE_A_LABEL else "B", row_values[0],
                     _tid_from_url(row_values[11]) if len(row_values) > 11 else "",
                     row_values[1], "PNU실패", f"{reason} | {str(addr)[:60]}")
    else:
        stat_inc("pnu_skip_nokey")
    stat_inc("pnu_try")


def _row_dup_key(row_values):
    def _cell(i):
        return re.sub(r"\s+", " ", str(row_values[i] if i < len(row_values) and row_values[i] is not None else "")).strip()
    return (_cell(0), _cell(1), _tid_from_url(_cell(11)), _cell(14))


def append_row_with_format(sheet, row_values, ac_value=None, dedupe=True):
    """행을 추가한다. dedupe=True(기본)이고 같은 키의 행이 이미 있으면 추가하지 않고 None을 반환한다.
    기존 시트 내용을 그대로 옮겨 담을 때는 dedupe=False로 호출한다(키만 등록됨)."""
    key = _row_dup_key(row_values)
    if dedupe and key in _WRITTEN_ROW_KEYS:
        stat_inc("dup_blocked")
        record_issue("A" if key[0] == TYPE_A_LABEL else "B", key[0], key[2], key[1], "중복차단", key[3][:60])
        return None
    _WRITTEN_ROW_KEYS.add(key)
    try:
        fill_pnu(row_values)
    except Exception as e:
        print(f"[PNU] 채우기 중 오류(무시하고 계속): {type(e).__name__}: {e}")
    sheet.append(row_values)
    r = sheet.max_row
    sheet.cell(row=r, column=PNU_COL).number_format = '@'
    for col in CURRENCY_COLUMNS:
        cell = sheet.cell(row=r, column=col)
        if isinstance(cell.value, (int, float)):
            cell.number_format = '#,##0.##'
    if ac_value:
        sheet.cell(row=r, column=AC_COL, value=ac_value)
    return r


def _iso_week_label(dt):
    iso_year, iso_week, _ = dt.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def _week_tab_name(dt):
    """dt가 속한 ISO 주차의 "예약 실행 전용" 구글 시트 탭 이름을 만든다.
    형식은 "YYYYMMDD_W주차_data"이며, YYYYMMDD는 그 주의 **토요일** 날짜다
    (ISO 요일번호 6 = 토요일). 예약(schedule)으로 트리거된 실행만 이 탭을 쓴다."""
    iso_year, iso_week, _ = dt.isocalendar()
    saturday = date.fromisocalendar(iso_year, iso_week, 6)
    return f"{saturday.strftime('%Y%m%d')}_W{iso_week:02d}_data"


def _manual_tab_name(dt):
    """예약(schedule)이 아니라 사람이 직접(workflow_dispatch) 실행했을 때 쓰는 탭
    이름을 만든다: "YYYYMMDD_manual_data" (dt=실행일). 예약 실행 전용 탭
    (_week_tab_name)과 이름 패턴 자체가 달라서(주차 번호 "W.." 부분이 없음) 절대
    같은 탭을 가리키지 않는다 - 예약 실행 도중이든 끝난 뒤든 언제 수동 실행을 하더라도
    예약 데이터가 있는 탭을 절대 건드리지(=지우거나 덮어쓰지) 않는다. 같은 날 수동
    실행을 여러 번 하면(예: 실패해서 재시도) 그 날짜의 탭 하나에 자연스럽게 이어서
    쌓인다(증분 업데이트 로직이 그대로 적용됨)."""
    return f"{dt.strftime('%Y%m%d')}_manual_data"


WEEK_TAB_PATTERN = re.compile(r"^\d{8}_W\d{2}_data$")


def _read_service_account_email(credentials_path):
    try:
        import json as _json
        with open(credentials_path, "r", encoding="utf-8") as f:
            return _json.load(f).get("client_email", "")
    except Exception:
        return ""


def _validate_google_sheet_id(sheet_id):
    sid = (sheet_id or "").strip()
    if sid == "":
        return None, "GOOGLE_SHEET_ID가 비어있습니다."
    if sid.startswith("http"):
        return None, (f"GOOGLE_SHEET_ID에 URL 전체가 들어있습니다: {sid!r}")
    try:
        sid.encode("ascii")
    except UnicodeEncodeError:
        return None, f"GOOGLE_SHEET_ID에 한글/특수문자가 섞여 있습니다: {sid!r}"
    return sid, None


def get_google_spreadsheet():
    if not GOOGLE_SHEETS_ENABLED:
        return None
    if gspread is None or GoogleCredentials is None:
        print("[구글시트] gspread / google-auth 라이브러리가 설치되어 있지 않아 이번에는 건너뜁니다.")
        return None
    if not os.path.exists(GOOGLE_CREDENTIALS_PATH):
        print(f"[구글시트] 서비스 계정 키 파일을 찾을 수 없어 건너뜁니다: {GOOGLE_CREDENTIALS_PATH}")
        return None

    sheet_id, id_err = _validate_google_sheet_id(GOOGLE_SHEET_ID)
    if id_err and not GOOGLE_SHEET_ID:
        pass
    elif id_err:
        print(f"[구글시트] {id_err} 이번에는 건너뜁니다.")
        return None

    try:
        scopes = [
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive",
        ]
        gc = gspread.service_account(filename=GOOGLE_CREDENTIALS_PATH, scopes=scopes)
        service_account_email = _read_service_account_email(GOOGLE_CREDENTIALS_PATH)

        if sheet_id:
            try:
                sh = gc.open_by_key(sheet_id)
            except gspread.exceptions.APIError as e:
                print(f"[구글시트] 스프레드시트 접근 권한이 없어 이번에는 건너뜁니다 "
                      f"(GOOGLE_SHEET_ID={sheet_id!r}). 서비스 계정 이메일"
                      f"({service_account_email or '키 파일의 client_email 값'})을 '편집자'로 "
                      f"추가했는지 확인하세요. (원본 에러: {e})")
                return None
            except gspread.exceptions.SpreadsheetNotFound:
                print(f"[구글시트] GOOGLE_SHEET_ID로 스프레드시트를 찾을 수 없습니다: {sheet_id!r}")
                return None
        else:
            sh = gc.create("weekly_data_sheet")
            print(f"[구글시트] 새 스프레드시트를 생성했습니다: {sh.url}")
            if GOOGLE_SHEET_SHARE_EMAIL:
                try:
                    sh.share(GOOGLE_SHEET_SHARE_EMAIL, perm_type='user', role='writer')
                    print(f"[구글시트] {GOOGLE_SHEET_SHARE_EMAIL} 계정에 편집 권한을 공유했습니다.")
                except Exception as e:
                    print(f"[구글시트] 공유 실패: {e}")

        return sh
    except Exception as e:
        print(f"[구글시트] 인증/연결에 실패해 이번에는 건너뜁니다: {e}")
        return None


def get_or_create_tab(sh, tab_name):
    if sh is None:
        return None
    try:
        return sh.worksheet(tab_name)
    except gspread.exceptions.WorksheetNotFound:
        try:
            ws = sh.add_worksheet(title=tab_name, rows=100, cols=40)
            print(f"[구글시트] '{tab_name}' 탭이 없어 새로 만들었습니다.")
            return ws
        except Exception as e:
            print(f"[구글시트] '{tab_name}' 탭을 새로 만드는 데 실패했습니다: {e}")
            return None
    except Exception as e:
        print(f"[구글시트] '{tab_name}' 탭을 여는 데 실패했습니다: {e}")
        return None


def get_tab_if_exists(sh, tab_name):
    if sh is None:
        return None
    try:
        return sh.worksheet(tab_name)
    except gspread.exceptions.WorksheetNotFound:
        return None
    except Exception as e:
        print(f"[구글시트] '{tab_name}' 탭을 확인하는 데 실패했습니다: {e}")
        return None


def _build_header_row():
    """TEMPLATE_HEADERS + AC_COL(토지등기 요약) 자리까지 채운 헤더 행 한 줄을 만든다."""
    header_row = list(TEMPLATE_HEADERS)
    while len(header_row) < AC_COL:
        header_row.append("")
    header_row[AC_COL - 1] = "토지등기_요약(지분물건만, 임시)"
    return header_row


def _find_row_data_start(row_values):
    """이 행 안에서 실제 물건 데이터가 시작되는 열(0-based 인덱스)을 찾는다.
    모든 정상적인 데이터 행의 맨 첫 필드 값은 항상 TYPE_A_LABEL 또는
    TYPE_B_LABEL과 정확히 같으므로(예: 물건종류를 나타내는 짧은 단어 리터럴), 그 값이
    있는 칸을 찾으면 그 행의 진짜 데이터 시작 위치를 알 수 있다 - 사건번호
    패턴(정규식)보다 이 리터럴 값이 더 확실한 기준점이다(사건번호는 형식이
    여러 가지라 오탐 가능성이 있지만, 이 라벨 값은 절대 다른 의미로 쓰이지
    않는다).

    0번째 열부터 먼저 확인한다 - 이미 정상적으로 정렬된 행은 항상 0번째 열에
    라벨이 있으므로 즉시 통과되고, 뒤쪽 열까지 뒤질 필요가 없다. 0번째 열이
    라벨이 아닐 때만 나머지 열을 마저 찾는다 - 그래야 '참고사항'이나 '주소'
    같은 자유 텍스트 칸에 우연히 라벨과 같은 문자열이 들어있어도(예: 참고사항이
    그 글자만 딱 들어있는 극히 드문 경우), 이미 정상인 행을 오탐으로 잘못
    건드리는 일을 방지한다. 못 찾으면 None을 반환한다."""
    if row_values and row_values[0] in (TYPE_A_LABEL, TYPE_B_LABEL):
        return 0
    for idx, val in enumerate(row_values):
        if val in (TYPE_A_LABEL, TYPE_B_LABEL):
            return idx
    return None


def repair_shifted_data_columns(ws):
    """(2026-09-12 발견) append_rows()에 table_range를 지정하지 않아서 구글시트
    API가 표 위치를 잘못 추측해, 실제 물건 데이터 전체가 헤더보다 한참 오른쪽
    열(예: AC열, 심지어 700번째 열 이상)부터 시작해버리는 사고가 있었다. 더
    심각한 건 이 오작동이 자동저장(50건마다)마다 매번 다시 발생하면서, 밀리는
    정도가 배치마다 점점 더 심해져 누적됐다는 점이다(실제 확인된 사례: 같은
    탭 안에서 어떤 행은 29열부터, 어떤 행은 701열부터 시작 - 행마다 밀린 정도가
    전부 다름). 그래서 "탭 전체에 대해 한 번만 계산한 하나의 오프셋"으로는 이
    탭을 복구할 수 없고, **행 하나하나마다 개별적으로** 실제 데이터가 어디서
    시작하는지 찾아서 그만큼씩 왼쪽으로 당겨와야 한다(_find_row_data_start).

    ensure_header_row()가 처리하는 "헤더 자체가 아예 없는" 문제와는 완전히
    다른 종류의 손상이라(이쪽은 헤더는 멀쩡하고 데이터만 밀림) 별도 함수로
    처리한다. 헤더에 '사건번호'가 없으면(=ensure_header_row가 처리할 몫) 이
    함수는 아무것도 하지 않고 조용히 넘어간다. 밀린 행이 하나도 없으면(모든
    행이 정상적으로 1열부터 시작) 역시 아무것도 하지 않는다 - 매번 불필요하게
    시트를 다시 쓰지 않기 위함이다."""
    if ws is None:
        return
    try:
        all_values = ws.get_all_values()
    except Exception as e:
        print(f"[구글시트] '{ws.title}' 데이터 정렬 확인 중 오류: {e}")
        return
    if len(all_values) < 2:
        return

    header_row = all_values[0]
    if "사건번호" not in header_row:
        return  # 헤더 자체가 없는 문제는 ensure_header_row()가 처리

    n_fields = len(TEMPLATE_HEADERS)
    ac_relative_offset = AC_COL - 1  # 0-based, 첫 필드 열 기준 AC열까지의 상대 거리

    needs_repair = False
    fixed_rows = [header_row]
    for row in all_values[1:]:
        start = _find_row_data_start(row)
        if start is None:
            fixed_rows.append(row)  # 패턴을 못 찾은 행은 원본 그대로 보존(안전 우선)
            continue
        if start != 0:
            needs_repair = True
        core = list(row[start:start + n_fields])
        while len(core) < n_fields:
            core.append("")
        ac_idx = start + ac_relative_offset
        ac_val = row[ac_idx] if ac_idx < len(row) else ""
        new_row = core
        while len(new_row) < AC_COL:
            new_row.append("")
        new_row[AC_COL - 1] = ac_val
        fixed_rows.append(new_row)

    if not needs_repair:
        return

    print(f"[구글시트] ⚠️ '{ws.title}' 탭에서 데이터 열이 행마다 다르게 밀려있는 것을 "
          f"발견해 자동으로 재정렬합니다 (총 {len(fixed_rows) - 1}행, 시간이 걸릴 수 있습니다)...")
    try:
        needed_rows = len(fixed_rows) + 10
        needed_cols = AC_COL + 2
        if ws.row_count < needed_rows or ws.col_count < needed_cols:
            ws.resize(rows=max(ws.row_count, needed_rows), cols=max(ws.col_count, needed_cols))
        ws.clear()
        ws.update(values=fixed_rows, range_name="A1")
        print(f"[구글시트] ✅ '{ws.title}' 탭 데이터 재정렬 완료.")
    except Exception as e:
        print(f"[구글시트] 데이터 재정렬 중 오류가 발생했습니다: {e}")


def ensure_header_row(ws):
    """탭을 열거나 새로 만든 직후, 반드시 이 함수부터 호출해서 헤더 행이 있는지
    확인/보장한다.

    (2026-09-05 발견된 버그 수정) 기존에는 헤더 행이 "실행이 끝까지 완전히
    성공했을 때"만 마지막 sync_to_google_sheet()에서 한 번 쓰였다. 그런데
    실행 도중의 중간 저장(append_new_rows_to_gsheet, 50건마다)은 "헤더가 이미
    있다"고 가정하고 그 다음 행부터 이어붙이기만 한다 - 새로 만든 빈 탭은
    아직 헤더가 없으므로, 이 중간 저장이 원격 시트의 "데이터가 있는 마지막
    행 다음"(=빈 시트라 1행)에 그대로 물건 데이터를 써버려서, 헤더 자리를
    데이터가 차지해버리는 문제가 있었다. 만약 그 실행이 끝까지 완전히
    성공하지 못하면(도중에 구글 시트 저장만 조용히 실패하는 경우 등, GitHub
    Actions 자체는 "Success"로 표시될 수 있음) 이 헤더 없는 상태가 그대로
    굳어버린다(실제로 20260905_W36_data 탭에서 이 증상이 확인됨).

    이 함수는 두 가지 상황을 모두 처리한다:
    1) 탭이 완전히 비어있으면 -> 헤더 행을 1행에 즉시 써넣는다(데이터 수집을
       시작하기 전에 미리 해두므로, 이후 중간 저장이 실행 완료 여부와 무관하게
       항상 2행부터 정확하게 쌓인다).
    2) 탭에 이미 내용이 있는데 1행이 정상적인 헤더가 아니라 물건 데이터로
       보이면(위 버그로 이미 망가진 탭) -> 헤더 행을 1행에 삽입해서 기존
       데이터를 전부 한 칸씩 아래로 밀어내고 자동으로 복구한다.
    이미 정상적인 헤더가 있으면(1행에 "사건번호"가 포함되어 있으면) 아무것도
    하지 않는다. 어떤 경우든 예외가 나도 크롤링 자체를 막지 않도록 조용히
    로그만 남긴다."""
    if ws is None:
        return
    try:
        existing = ws.get_all_values()
    except Exception as e:
        print(f"[구글시트] '{ws.title}' 헤더 확인 중 오류: {e}")
        return

    header_row = _build_header_row()

    if not existing:
        try:
            ws.update(values=[header_row], range_name="A1")
            print(f"[구글시트] 새 탭 '{ws.title}'에 헤더 행을 미리 기록했습니다.")
        except Exception as e:
            print(f"[구글시트] '{ws.title}'에 헤더 행을 미리 쓰는 데 실패했습니다: {e}")
        return

    first_row = existing[0]
    if "사건번호" in first_row:
        return  # 이미 정상적인 헤더가 있음

    try:
        ws.insert_row(header_row, index=1)
        print(f"[구글시트] '{ws.title}' 탭에 헤더가 없어 자동으로 복구(1행에 삽입)했습니다.")
    except Exception as e:
        print(f"[구글시트] '{ws.title}' 헤더 자동 복구에 실패했습니다: {e}")


def load_existing_data_from_gsheet(ws):
    if ws is None:
        return set(), []
    try:
        all_values = ws.get_all_values()
    except Exception as e:
        print(f"[구글시트] '{ws.title}' 탭을 읽는 데 실패했습니다: {e} - 중복 검사 없이 진행합니다.")
        return set(), []

    if not all_values:
        return set(), []

    header_row = all_values[0]
    header_idx = {name: i for i, name in enumerate(header_row) if name}
    if "사건번호" not in header_idx:
        print(f"[구글시트] '{ws.title}' 탭에서 '사건번호' 열을 찾지 못해 중복 검사 없이 진행합니다.")
        return set(), []

    ac_idx = None
    for i, name in enumerate(header_row):
        if name and "토지등기" in str(name):
            ac_idx = i
            break

    currency_positions = {c - 1 for c in CURRENCY_COLUMNS}
    sano_i = header_idx["사건번호"]
    existing_case_numbers = set()
    existing_rows = []
    for row in all_values[1:]:
        if sano_i >= len(row):
            continue
        사건번호 = row[sano_i]
        if not 사건번호:
            continue
        existing_case_numbers.add(str(사건번호).strip())
        row_values = [
            row[header_idx[h]] if (h in header_idx and header_idx[h] < len(row)) else ""
            for h in TEMPLATE_HEADERS
        ]
        for i in currency_positions:
            if i < len(row_values) and row_values[i] not in ("", None):
                try:
                    cleaned = str(row_values[i]).replace(",", "").strip()
                    row_values[i] = float(cleaned) if "." in cleaned else int(cleaned)
                except (ValueError, TypeError):
                    pass
        ac_value = row[ac_idx] if (ac_idx is not None and ac_idx < len(row)) else None
        existing_rows.append((row_values, ac_value))

    return existing_case_numbers, existing_rows


def load_case_numbers_by_type_from_gsheet(ws):
    if ws is None:
        return set(), set()
    try:
        all_values = ws.get_all_values()
    except Exception:
        return set(), set()
    if not all_values:
        return set(), set()

    header_row = all_values[0]
    header_idx = {name: i for i, name in enumerate(header_row) if name}
    if TYPE_HEADER_LABEL not in header_idx or "사건번호" not in header_idx:
        return set(), set()

    jongryu_i = header_idx[TYPE_HEADER_LABEL]
    sano_i = header_idx["사건번호"]
    ca_set, pa_set = set(), set()
    for row in all_values[1:]:
        if sano_i >= len(row) or jongryu_i >= len(row):
            continue
        사건번호 = (row[sano_i] or "").strip()
        if not 사건번호:
            continue
        종류 = row[jongryu_i]
        if 종류 == TYPE_A_LABEL:
            ca_set.add(사건번호)
        elif 종류 == TYPE_B_LABEL:
            pa_set.add(사건번호)
    return ca_set, pa_set


# --- 실행 이력(감사 로그) ---
# 매 실행이 끝날 때마다 요약 정보 한 줄을 이 탭에 누적 기록한다. 주차별 데이터
# 탭(WEEK_TAB_PATTERN)과 이름 패턴이 달라서 cleanup_old_week_tabs()의 정리
# 대상이 되지 않으므로, 지금까지 총 몇 번 실행했는지/데이터가 얼마나 누적
# 됐는지를 한 곳에서 계속 추적할 수 있다.
RUN_LOG_TAB_NAME = "_run_log"
RUN_LOG_HEADERS = [
    "실행시각(KST)", "트리거", "수집범위", "대상탭",
    "시작전_원격행수", "종료후_원격행수", "이번실행_신규건수", "이번실행_건너뛴기존건수",
    "검증결과", "비고",
]


def ensure_run_log_tab(sh):
    """실행 이력 탭을 열거나(없으면) 새로 만들고, 헤더가 없으면 채워둔다."""
    if sh is None:
        return None
    try:
        ws = sh.worksheet(RUN_LOG_TAB_NAME)
    except gspread.exceptions.WorksheetNotFound:
        try:
            ws = sh.add_worksheet(title=RUN_LOG_TAB_NAME, rows=2000, cols=len(RUN_LOG_HEADERS) + 2)
            ws.update(values=[RUN_LOG_HEADERS], range_name="A1")
            print(f"[실행이력] '{RUN_LOG_TAB_NAME}' 탭을 새로 만들었습니다.")
        except Exception as e:
            print(f"[실행이력] 탭 생성 실패: {e}")
            return None
    except Exception as e:
        print(f"[실행이력] 탭을 여는 데 실패했습니다: {e}")
        return None

    try:
        existing = ws.get_all_values()
        if not existing:
            ws.update(values=[RUN_LOG_HEADERS], range_name="A1")
    except Exception as e:
        print(f"[실행이력] 헤더 확인 중 오류(치명적이지 않음): {e}")
    return ws


# (2026-10-04) 진단 컬럼. 기존 10개 컬럼 오른쪽에 이름으로 찾아 붙인다(기존 컬럼은 건드리지 않음 -
# 이 탭은 로컬 스크립트도 같이 쓰고 헤더 표기가 이미 다를 수 있어, 앞 10칸은 위치 기준 그대로 둔다).
# 종류 명칭(Secrets)은 코드에 쓰지 않으므로 A=type_a(TYPE_A_LABEL), B=type_b(TYPE_B_LABEL)로 표기한다.
RUN_LOG_EXT_HEADERS = [
    "A_총건수_시작", "A_총건수_끝", "A_처리tid", "A_미해결tid", "A_stale건너뜀", "A_재수집회차",
    "B_총건수_시작", "B_총건수_끝", "B_처리tid", "B_미해결tid", "B_stale건너뜀", "B_재수집회차",
    "페이지재시도", "중복차단행", "필지추출부족", "소요시간(분)", "마감도달", "문제기록건수",
    "PNU성공", "PNU실패", "PNU실패사유",
]


def log_run_summary(sh, summary: dict):
    """이번 실행의 요약 정보 한 줄을 실행 이력 탭에 추가한다. 이 로그 자체가
    실패해도(네트워크 오류 등) 크롤링 결과 저장에는 전혀 영향을 주지 않도록
    예외를 조용히 처리한다."""
    ws = ensure_run_log_tab(sh)
    if ws is None:
        return
    try:
        header = ws.row_values(1)
        base_n = len(RUN_LOG_HEADERS)
        while len(header) < base_n:
            header.append("")
        added = [name for name in RUN_LOG_EXT_HEADERS if name not in header]
        if added:
            start_col = len(header) + 1
            if ws.col_count < start_col + len(added):
                ws.resize(cols=start_col + len(added) + 1)
            ws.update(values=[added], range_name=f"{get_column_letter(start_col)}1")
            header.extend(added)
        row = [summary.get(h, "") for h in RUN_LOG_HEADERS]
        for name in header[base_n:]:
            row.append(summary.get(name, ""))
        ws.append_row(row, value_input_option="RAW", table_range="A1")
        print(f"[실행이력] 기록 완료 - 대상탭: {summary.get('대상탭')}, "
              f"신규: {summary.get('이번실행_신규건수')}건, 검증결과: {summary.get('검증결과')}")
    except Exception as e:
        print(f"[실행이력] 기록 실패(치명적이지 않음): {e}")


# ===================== 진단 로그 (2026-10-04) =====================
# 문제가 생겼을 때 Actions 로그를 열어보지 않고도 원인을 알 수 있도록, 실행 중 일어난 일을
# (1) 숫자 통계(RUN_STATS) -> _run_log 탭 오른쪽 컬럼 / Actions 요약 화면 / run_stats.json
# (2) 문제가 된 물건 목록(RUN_ISSUES) -> _run_issues 탭
# 으로 남긴다. 전부 "기록 실패가 크롤링을 막지 않도록" 예외를 삼킨다.
VERBOSE_ROWS = os.environ.get("VERBOSE_ROWS", "") == "1"   # 1이면 물건마다 행 내용을 로그에 출력
PROGRESS_EVERY = 50                 # N건 처리할 때마다 진행 한 줄 출력
DIAG_ISSUE_LIMIT = 500              # 실행 1회당 _run_issues에 남기는 최대 건수
DIAG_ISSUE_PER_REASON = 150         # 사유별 최대 건수(한 사유가 폭주해도 다른 사유가 밀리지 않게)
ISSUES_TAB_NAME = "_run_issues"
ISSUES_KEEP_ROWS = 4000             # _run_issues 탭 누적 상한(넘으면 오래된 것부터 삭제)
ISSUES_HEADERS = ["실행시각(KST)", "대상탭", "종류(A/B)", "tid", "사건번호", "사유", "상세", "최종상태"]
FAILURE_REASONS = ("추출실패", "stale", "예외")   # 나중에 해결됐는지 확인하는 사유
END_TOTAL_MIN_RATIO = 0.9           # 끝 시점 총 건수가 시작의 90% 미만이면 비정상 값으로 보고 무시

# (2026-10-24) 건수 부족 허용 오차. 크롤링은 몇 시간 걸리는 동안 목록이 실시간으로 바뀐다(마감된 물건이 빠지고 새 물건이
# 들어오면 시작/끝 총 건수가 같아도 페이지 경계의 1~2건이 건너뛰어진다). 실제 사례: 금요일 경매 6,570건 중 6,568건,
# 토요일 공매 2,514건 중 2,513건 - 둘 다 추출 실패 0건이었는데 "스캔 건수 부족"으로 실행이 실패 처리되고 임시 배치 탭이
# 지워지지 않았다. 추출 실패(미해결)가 0이고 부족분이 아래 허용 오차 이내면 경고만 남기고 정상으로 본다.
COUNT_SHORTFALL_ABS = 3             # 최소 허용 건수
COUNT_SHORTFALL_RATIO = 0.001       # 기준 건수의 0.1% (둘 중 큰 값)


# (2026-11-07) 목요일 예약 실행(type_a, 약 6,700건)은 RUN_DEADLINE_MINUTES(320분) 안에 다 못 끝나는 것이 정상이다.
# 토요일 새벽 실행(both)이 이미 저장된 물건(tid)을 건너뛰고 이어서 마무리하도록 설계돼 있는데, 목요일 실행이 '미완료'만으로 매번
# 실패(빨간 X)가 되어 진짜 실패와 구분이 안 됐다(10-29, 11-05). 워크플로가 목요일 cron 에만 이 값을 1로 넘기면, "마감 때문에 미완료"인
# 경우에 한해 경고로 끝낸다. 시트 합치기 실패·건수검증 실패·마감이 아닌 미완료는 그대로 실패다.
PARTIAL_OK_IF_DEADLINE = os.environ.get("PARTIAL_OK_IF_DEADLINE", "").strip().lower() in ("1", "true", "yes")


def run_should_fail(merge_result, count_check_ok, incomplete_notes, deadline_hit, partial_ok, safe_results):
    """GitHub Actions 실행을 실패(exit 1)로 표시할지. 안전하지 않은 결과가 있으면 실패다. 다만 partial_ok 이고 문제가
    '마감 도달로 인한 수집 미완료' 하나뿐이면(합치기 안전 + 건수검증 통과) 실패로 보지 않는다."""
    unsafe = merge_result not in safe_results or not count_check_ok or bool(incomplete_notes)
    if not unsafe:
        return False
    only_deadline_partial = (partial_ok and deadline_hit and bool(incomplete_notes)
                             and merge_result in safe_results and count_check_ok)
    return not only_deadline_partial


def count_shortfall_tolerance(expected):
    return max(COUNT_SHORTFALL_ABS, int((expected or 0) * COUNT_SHORTFALL_RATIO))


def judge_count_shortfall(label, expected, scanned, unresolved, rows_final):
    """사이트 총 건수(expected)와 실제 스캔한 물건(tid) 수 / 저장 행 수를 비교한다. -> (실패 사유 리스트, 경고 리스트).
    추출 실패 후 미해결 tid 가 있으면 허용 오차를 적용하지 않는다(실제로 놓친 물건이 있다는 뜻이므로)."""
    fails, warns = [], []
    tol = count_shortfall_tolerance(expected) if unresolved == 0 else 0
    short = expected - scanned
    if short > tol:
        fails.append(f"{label} 스캔 건수 부족(기준 {expected:,} / 실제 {scanned:,} / 추출실패 미해결 {unresolved:,})")
    elif short > 0:
        warns.append(f"{label} 스캔 {short}건 부족(허용 {tol}건 이내, 목록 변동으로 추정 / 추출실패 미해결 0)")
    if expected - rows_final > tol:
        fails.append(f"{label} 저장 행수 부족(기준 {expected:,} / 저장 {rows_final:,})")
    return fails, warns

RUN_STATS = {}
RUN_ISSUES = []
FAILED_TIDS = {"A": set(), "B": set()}


def stat_inc(key, n=1):
    RUN_STATS[key] = RUN_STATS.get(key, 0) + n


# ── 추출 결과 건강검진 (2026-11-23) ──
# 두인옥션 화면 구조가 바뀌면 선택자가 빈 값을 돌려줘도 오류 없이 지나간다(실제: 경매 면적이 W47 탭에서 전부 비었는데
# 알림이 없었다). 그래서 추출한 행의 "열별 채워진 비율"을 종류(경매 A / 공매 B)별로 세어, 정상일 때 거의 100% 채워지는 열이
# 기준 아래로 떨어지면 ① 50건 모인 시점에 바로 경고(::error:: 주석) ② 실행 끝에 검증결과·비고에 적고 실행을 실패로 표시한다.
# 기준값은 2026-11-21 W47 탭의 실제 비율(대부분 0.98~1.00)을 보고 여유를 둔 값이다. 지분 여부·pnu 등은 원래 비는 경우가 많아 제외.
HEALTH_MIN_FILL = {
    "사건번호": 0.95, "주소": 0.95, "용도": 0.9, "면적": 0.8, "진행상태": 0.9, "최저가율": 0.9,
    "최저가": 0.9, "감평가": 0.9, "입찰일": 0.9, "상세페이지": 0.9,
}
HEALTH_MIN_ROWS = 30      # 이보다 적게 모였으면 판단하지 않는다(적은 표본의 우연)
HEALTH_CANARY_ROWS = 50   # 이 건수가 모인 시점에 한 번 미리 경고한다
COL_HEALTH = {"A": {"n": 0, "filled": {}}, "B": {"n": 0, "filled": {}}}


def _health_filled(v):
    return v is not None and str(v).strip() not in ("", "nan", "None", "NaN")


def note_row_health(side, row):
    """추출한 행(TEMPLATE_HEADERS 순서) 1건의 열별 채움을 센다. 50건째에 바로 점검해 경고를 낸다."""
    try:
        st = COL_HEALTH[side]
        st["n"] += 1
        for name in HEALTH_MIN_FILL:
            idx = TEMPLATE_HEADERS.index(name)
            if idx < len(row) and _health_filled(row[idx]):
                st["filled"][name] = st["filled"].get(name, 0) + 1
        if st["n"] == HEALTH_CANARY_ROWS:
            for note in judge_column_health(side):
                print(f"::error::[컬럼점검] {note} - 사이트 화면 구조가 바뀌었을 수 있습니다. 추출 선택자를 확인하세요")
    except Exception:
        pass   # 점검 때문에 수집이 멈추면 안 된다


def judge_column_health(side, min_rows=HEALTH_MIN_ROWS, thresholds=None):
    """종류별로 기준 아래로 떨어진 열을 찾는다 -> ['경매 면적 0% (기준 80% 이상, 0/1,871)', ...]. 표본이 적으면 빈 목록."""
    st = COL_HEALTH.get(side) or {"n": 0, "filled": {}}
    n = st["n"]
    if n < min_rows:
        return []
    label = TYPE_A_LABEL if side == "A" else TYPE_B_LABEL
    notes = []
    for name, need in (thresholds or HEALTH_MIN_FILL).items():
        got = st["filled"].get(name, 0)
        if got / n < need:
            notes.append(f"{label} {name} {got / n:.0%} (기준 {need:.0%} 이상, {got:,}/{n:,})")
    return notes


def record_issue(side, type_label, tid, case_no, reason, detail=""):
    """문제가 된 물건 1건을 기록한다. 사유별/전체 상한을 넘으면 개수만 세고 목록에는 안 남긴다."""
    stat_inc("issue_total")
    stat_inc(f"issue_{reason}")
    if len(RUN_ISSUES) >= DIAG_ISSUE_LIMIT or RUN_STATS[f"issue_{reason}"] > DIAG_ISSUE_PER_REASON:
        stat_inc("issue_dropped")
        return
    RUN_ISSUES.append({
        "side": side, "type": type_label, "tid": str(tid or ""), "case": str(case_no or ""),
        "reason": reason, "detail": str(detail or "")[:150],
    })


def note_item_failure(side, type_label, tid, case_no, reason, detail=""):
    """물건 1건 처리에 실패했을 때(추출실패/stale/예외) 호출한다. tid를 알면 나중에 재시도로
    해결됐는지(최종 처리 tid 집합에 들어갔는지) 확인할 수 있게 FAILED_TIDS에 모아둔다."""
    stat_inc(f"{side}_fail_{reason}")
    if tid:
        FAILED_TIDS[side].add(str(tid))
        record_issue(side, type_label, tid, case_no, reason, detail)
    else:
        stat_inc(f"{side}_fail_tid불명")   # 행 요소 자체가 끊겨 tid도 못 읽은 경우(개수만 센다)


def note_parcel_shortfall(side, type_label, tid, case_no, base_address, parcel_addrs):
    """주소에 '외 N필지'라고 적혀 있는데 저장되는 서로 다른 필지 주소가 N+1개보다 적으면 기록한다."""
    m = MULTI_PARCEL_PATTERN.search(base_address or "")
    if not m:
        return
    expected = int(m.group(1)) + 1
    if parcel_addrs:
        saved = len({re.sub(r"\s+", " ", str(a or "")).strip() for a in parcel_addrs})
    else:
        saved = 1
    if saved < expected:
        stat_inc(f"{side}_parcel_short")
        record_issue(side, type_label, tid, case_no, "필지추출부족", f"표기 {expected}필지 / 저장 {saved}행")


def log_row(row):
    """물건마다 행 내용을 찍던 print. 로그가 수천 줄이 되어 경고가 묻히므로 기본은 끈다."""
    if VERBOSE_ROWS:
        print(row)


def progress_log(label, page_num, seen_count, expected):
    elapsed = (time.monotonic() - _RUN_START_MONOTONIC) / 60
    exp = f"/{expected:,}" if expected else ""
    print(f"[진행] {label} {page_num}페이지 / 처리한 물건 {seen_count:,}{exp}건 / 경과 {elapsed:.0f}분")


def read_end_total(driver):
    """스캔을 마친 직후 목록 화면의 총 건수(#totalCnt)를 다시 읽는다. 읽지 못하면 None."""
    try:
        return get_total_count(driver, timeout=5)
    except Exception:
        return None


def effective_expected(start_total, end_total, label=""):
    """건수검증의 기준이 되는 '기대 건수'를 정한다. 크롤링은 몇 시간 걸려서 그 사이 마감/취소된
    물건이 있으면 시작 때 읽은 총 건수보다 실제로 볼 수 있는 물건이 줄어든다. 그래서 시작/끝
    시점 총 건수 중 작은 쪽을 기준으로 삼는다. 단, 끝 값이 시작의 90% 미만이면 화면이 이상한
    상태에서 읽은 값으로 보고 무시한다(검증이 우연히 통과해버리는 것을 막기 위함)."""
    if start_total is None:
        return None
    if end_total is None:
        return start_total
    if end_total < start_total * END_TOTAL_MIN_RATIO:
        print(f"[검증] {label} 끝 시점 총 건수({end_total:,})가 시작 시점({start_total:,})보다 "
              f"비정상적으로 작아 무시하고 시작 시점 값을 기준으로 합니다.")
        return start_total
    return min(start_total, end_total)


def pnu_reason_summary():
    """PNU 실패 사유별 건수를 '사유:건수, ...' 한 줄로 만든다(없으면 빈 문자열)."""
    parts = [f"{k[len('pnu_fail_'):]}:{v}" for k, v in sorted(RUN_STATS.items()) if k.startswith("pnu_fail_")]
    if RUN_STATS.get("pnu_no_addr"):
        parts.append(f"주소없음:{RUN_STATS['pnu_no_addr']}")
    if RUN_STATS.get("pnu_skip_nokey"):
        parts.append(f"키없음:{RUN_STATS['pnu_skip_nokey']}")
    return ", ".join(parts)


def build_run_diag(seen_a, seen_b, a_start, a_end, b_start, b_end, a_recollect, b_recollect, deadline_hit):
    """_run_log 오른쪽 컬럼에 들어갈 진단 값을 만든다(키는 RUN_LOG_EXT_HEADERS와 같음)."""
    def _unresolved(side, seen):
        return len(FAILED_TIDS[side] - seen)

    def _stale(side):
        # tid를 못 읽은 stale도 note_item_failure에서 {side}_fail_stale에 이미 포함해서 센다
        return RUN_STATS.get(f"{side}_fail_stale", 0)

    return {
        "A_총건수_시작": a_start if a_start is not None else "",
        "A_총건수_끝": a_end if a_end is not None else "",
        "A_처리tid": len(seen_a),
        "A_미해결tid": _unresolved("A", seen_a),
        "A_stale건너뜀": _stale("A"),
        "A_재수집회차": a_recollect,
        "B_총건수_시작": b_start if b_start is not None else "",
        "B_총건수_끝": b_end if b_end is not None else "",
        "B_처리tid": len(seen_b),
        "B_미해결tid": _unresolved("B", seen_b),
        "B_stale건너뜀": _stale("B"),
        "B_재수집회차": b_recollect,
        "페이지재시도": RUN_STATS.get("page_retry", 0),
        "중복차단행": RUN_STATS.get("dup_blocked", 0),
        "필지추출부족": RUN_STATS.get("A_parcel_short", 0) + RUN_STATS.get("B_parcel_short", 0),
        "소요시간(분)": round((time.monotonic() - _RUN_START_MONOTONIC) / 60, 1),
        "마감도달": "예" if deadline_hit else "",
        "문제기록건수": RUN_STATS.get("issue_total", 0),
        "PNU성공": RUN_STATS.get("pnu_ok", 0),
        "PNU실패": RUN_STATS.get("pnu_fail", 0) + RUN_STATS.get("pnu_no_addr", 0),
        "PNU실패사유": pnu_reason_summary(),
    }


def finalize_issues(seen_a, seen_b):
    """기록된 문제 물건마다 '최종 상태'를 붙인다: 재시도로 해결됨 / 미해결 / 참고(실패가 아닌 사유)."""
    out = []
    for it in RUN_ISSUES:
        row = dict(it)
        if it["reason"] in FAILURE_REASONS:
            seen = seen_a if it["side"] == "A" else seen_b
            row["final"] = "재시도로 해결됨" if it["tid"] in seen else "미해결"
        else:
            row["final"] = "참고"
        out.append(row)
    return out


def ensure_issues_tab(sh):
    if sh is None:
        return None
    try:
        return sh.worksheet(ISSUES_TAB_NAME)
    except gspread.exceptions.WorksheetNotFound:
        try:
            ws = sh.add_worksheet(title=ISSUES_TAB_NAME, rows=1000, cols=len(ISSUES_HEADERS) + 1)
            ws.update(values=[ISSUES_HEADERS], range_name="A1")
            print(f"[진단로그] '{ISSUES_TAB_NAME}' 탭을 새로 만들었습니다.")
            return ws
        except Exception as e:
            print(f"[진단로그] '{ISSUES_TAB_NAME}' 탭 생성 실패(치명적이지 않음): {e}")
            return None
    except Exception as e:
        print(f"[진단로그] '{ISSUES_TAB_NAME}' 탭을 여는 데 실패했습니다(치명적이지 않음): {e}")
        return None


def log_run_issues(sh, target_tab, issues):
    """문제가 된 물건 목록을 _run_issues 탭에 누적 기록한다. 실패해도 크롤링에는 영향 없음."""
    if sh is None or not issues:
        return
    ws = ensure_issues_tab(sh)
    if ws is None:
        return
    try:
        now = (datetime.utcnow() + timedelta(hours=9)).strftime("%Y-%m-%d %H:%M:%S")
        rows = [[now, target_tab, i["side"], i["tid"], i["case"], i["reason"], i["detail"], i["final"]]
                for i in issues]
        existing = len(ws.col_values(1))
        needed = existing + len(rows) + 10
        if ws.row_count < needed:
            ws.resize(rows=needed)
        ws.append_rows(rows, value_input_option="RAW", table_range="A1")
        total = existing + len(rows)           # 헤더 포함 전체 행 수
        excess = (total - 1) - ISSUES_KEEP_ROWS
        if excess > 0:
            ws.delete_rows(2, 1 + excess)      # gspread: 두 번째 인자는 '끝 행 번호'(개수 아님)
        unresolved = sum(1 for i in issues if i["final"] == "미해결")
        print(f"[진단로그] '{ISSUES_TAB_NAME}' 탭에 문제 물건 {len(rows)}건 기록 (미해결 {unresolved}건)")
    except Exception as e:
        print(f"[진단로그] '{ISSUES_TAB_NAME}' 기록 실패(치명적이지 않음): {e}")


def _mask_labels(text):
    """공개 저장소의 Actions 요약에 종류 명칭(Secrets)이 그대로 노출되지 않게 A/B로 바꾼다."""
    out = str(text or "")
    for label, short in ((TYPE_A_LABEL, "A"), (TYPE_B_LABEL, "B")):
        if label and label not in ("TYPE_A", "TYPE_B"):
            out = out.replace(label, short)
    return out


def write_run_artifacts(diag, base, issues, save_dir):
    """Actions 실행 화면 요약(GITHUB_STEP_SUMMARY)과 run_stats.json(백업 아티팩트용)을 남긴다.
    저장소가 퍼블릭이라 요약에는 개수만 넣고, 종류 명칭은 A/B로 가린다."""
    import json
    try:
        def _n(v):
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return f"{v:,}"
            return v if v != "" else "-"
        lines = [
            "## 크롤링 실행 요약", "",
            f"- 대상 탭: `{base.get('대상탭', '')}` / 트리거: {base.get('트리거', '')} / 수집범위: {base.get('수집범위', '')}",
            f"- 검증 결과: **{_mask_labels(base.get('검증결과', '')) or '-'}**",
            f"- 신규 {_n(base.get('이번실행_신규건수', 0))}건 / 기존 건너뜀 {_n(base.get('이번실행_건너뛴기존건수', 0))}건"
            f" / 소요 {_n(diag.get('소요시간(분)'))}분" + (" / ⚠️ 마감 도달" if diag.get("마감도달") else ""),
            "", "| 항목 | A | B |", "|---|---|---|",
            f"| 사이트 총 건수 (시작 → 끝) | {_n(diag['A_총건수_시작'])} → {_n(diag['A_총건수_끝'])}"
            f" | {_n(diag['B_총건수_시작'])} → {_n(diag['B_총건수_끝'])} |",
            f"| 처리한 물건(tid) | {_n(diag['A_처리tid'])} | {_n(diag['B_처리tid'])} |",
            f"| 추출 실패 후 미해결 | {_n(diag['A_미해결tid'])} | {_n(diag['B_미해결tid'])} |",
            f"| stale로 건너뜀 | {_n(diag['A_stale건너뜀'])} | {_n(diag['B_stale건너뜀'])} |",
            f"| 재수집 회차 | {_n(diag['A_재수집회차'])} | {_n(diag['B_재수집회차'])} |",
            "", f"- PNU 성공 {_n(diag['PNU성공'])}건 / 실패 {_n(diag['PNU실패'])}건"
            + (f" ({diag['PNU실패사유']})" if diag.get("PNU실패사유") else ""),
            "", f"- 페이지 재시도 {_n(diag['페이지재시도'])}회 / 중복 차단 {_n(diag['중복차단행'])}행"
            f" / 필지추출부족 {_n(diag['필지추출부족'])}건 / 문제 기록 {_n(diag['문제기록건수'])}건"
            f" (상세는 `{ISSUES_TAB_NAME}` 탭)",
        ]
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
    except Exception as e:
        print(f"[진단로그] 실행 요약 작성 실패(치명적이지 않음): {e}")
    try:
        payload = {
            "base": {k: _mask_labels(v) if isinstance(v, str) else v for k, v in base.items()},
            "diag": diag,
            "counters": dict(RUN_STATS),
            "issues": [{"종류": i["side"], "tid": i["tid"], "사건번호": i["case"], "사유": i["reason"],
                        "상세": _mask_labels(i["detail"]), "최종상태": i["final"]} for i in issues],
        }
        tab = re.sub(r"[^0-9A-Za-z_]", "_", str(base.get("대상탭", "run")))
        path = os.path.join(save_dir, f"run_stats_{tab}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        print(f"[진단로그] 진단 통계를 저장했습니다: {path}")
    except Exception as e:
        print(f"[진단로그] run_stats.json 저장 실패(치명적이지 않음): {e}")
# ==================================================================


def count_total_runs(sh):
    """지금까지 총 몇 번 실행됐는지(실행 이력 탭의 데이터 행 수)를 센다.
    탭이 없거나 읽기에 실패하면 None을 반환한다."""
    if sh is None:
        return None
    ws = get_tab_if_exists(sh, RUN_LOG_TAB_NAME)
    if ws is None:
        return 0  # 아직 한 번도 로그가 기록된 적 없음(이번이 사실상 첫 실행)
    try:
        values = ws.get_all_values()
        return max(0, len(values) - 1)  # 헤더 제외
    except Exception:
        return None


# --- 임시 배치 탭 (실행 중 데이터를 공유 탭과 격리해서 저장) ---
# (2026-09-12 추가) 기존에는 실행 도중 50건마다 바로 "공유 주간 탭"(다른 실행/지난
# 실행들의 데이터가 이미 쌓여있는 그 탭)에 직접 append했다. 이러면 실행 도중
# 무엇이든 잘못되면(네트워크 문제, API 오작동, 예외 등) 그 공유 탭 자체가 영향을
# 받을 위험이 있다. 이제는 이번 "실행 1회" 전용의 완전히 격리된 임시 탭을 만들어서
# 실행 도중에는 거기에만 저장하고, 실행이 끝나고 검증까지 통과했을 때 딱 한 번만
# 공유 탭에 안전하게 반영(merge)한다 - 그래야 실행 도중 무슨 일이 생겨도 이미
# 쌓여있던 공유 탭의 과거 데이터는 전혀 손대지 않는다.
BATCH_TAB_PREFIX = "_batch_"


def _batch_tab_name(week_label, run_start_dt):
    """이번 실행 전용 임시 탭 이름을 만든다. 실행 시작 시각(초 단위)까지 포함해서
    같은 주 안에서 여러 번 실행해도, 심지어 거의 동시에 두 실행이 겹쳐도 서로
    다른 임시 탭을 쓰게 된다(이름이 절대 겹치지 않음)."""
    return f"{BATCH_TAB_PREFIX}{week_label}_{run_start_dt.strftime('%Y%m%d%H%M%S')}"


BATCH_TAB_PATTERN = re.compile(r"^_batch_.+_\d{14}$")


def merge_orphaned_batch_tabs(sh, week_ws, week_label, max_age_hours=12):
    """이전 실행이 타임아웃/강제 취소로 병합 단계에 못 가 임시 배치 탭에만 남은 데이터를
    이번 주 공유 탭(week_ws)으로 옮긴 뒤 그 임시 탭을 삭제한다 (2026-09-19 추가).

    예전에는 12시간 지난 임시 탭을 내용 확인 없이 그냥 지웠기 때문에, 5시간 타임아웃으로
    병합 못 한 금요일 실행의 데이터가 토요일 실행 시작 시점에 통째로 삭제됐다.
    - 이름이 "_batch_<이번 주 탭 이름>_<시각>" 인 것만 대상으로 한다(다른 주 것은 건드리지 않음).
    - 공유 탭에 이미 있는 사건번호의 행은 건너뛰고, 없는 것만 A1 기준으로 append한다.
    - append가 성공한 경우에만 임시 탭을 삭제한다. 실패하면 그대로 남겨둔다."""
    if sh is None or week_ws is None:
        return 0
    try:
        titles = [ws.title for ws in sh.worksheets()]
    except Exception as e:
        print(f"[구글시트] 탭 목록을 가져오지 못해 미병합 임시 탭 복구를 건너뜁니다: {e}")
        return 0

    now = datetime.utcnow() + timedelta(hours=9)
    orphans = []
    for title in titles:
        if not BATCH_TAB_PATTERN.match(title):
            continue
        body, ts_str = title[len(BATCH_TAB_PREFIX):].rsplit("_", 1)
        if body != week_label:
            continue
        try:
            created = datetime.strptime(ts_str, "%Y%m%d%H%M%S")
        except ValueError:
            continue
        if (now - created) < timedelta(hours=max_age_hours):
            continue  # 지금 진행 중인 다른 실행의 탭일 수 있음
        orphans.append(title)
    if not orphans:
        return 0

    try:
        week_values = week_ws.get_all_values()
    except Exception as e:
        print(f"[구글시트] 공유 탭을 읽지 못해 미병합 임시 탭 복구를 건너뜁니다: {e}")
        return 0
    if not week_values or "사건번호" not in week_values[0]:
        return 0
    sano_i = week_values[0].index("사건번호")
    url_i = week_values[0].index("상세페이지") if "상세페이지" in week_values[0] else None

    # (2026-10-10) 이미 있는 행 판별은 사건번호가 아니라 (사건번호, 물건 tid) 기준이다. 한 사건번호에
    # 물건이 여러 개 걸린 경우가 많아, 사건번호만 보면 같은 사건번호의 나머지 물건을 빠뜨린다.
    # 상세페이지 URL에서 tid를 못 읽는 행만 사건번호로 판단한다.
    def _row_key(r, case_i, u_i):
        case = (r[case_i] or "").strip() if case_i < len(r) else ""
        tid = _tid_from_url(r[u_i]) if (u_i is not None and u_i < len(r)) else ""
        return case, tid

    known = set()
    known_cases = set()
    for r in week_values[1:]:
        k = _row_key(r, sano_i, url_i)
        if k[0]:
            known.add(k)
            known_cases.add(k[0])

    merged_tabs = 0
    for title in sorted(orphans):
        try:
            bws = sh.worksheet(title)
            bvalues = bws.get_all_values()
            if not bvalues or "사건번호" not in bvalues[0]:
                continue
            b_sano_i = bvalues[0].index("사건번호")
            b_url_i = bvalues[0].index("상세페이지") if "상세페이지" in bvalues[0] else None
            to_add = []
            for r in bvalues[1:]:
                case, tid = _row_key(r, b_sano_i, b_url_i)
                if not case:
                    continue
                already = (case in known_cases) if not tid else ((case, tid) in known)
                if not already:
                    to_add.append(r)
            if to_add:
                needed_rows = len(week_values) + len(to_add) + 10
                if week_ws.row_count < needed_rows:
                    week_ws.resize(rows=needed_rows)
                week_ws.append_rows(to_add, value_input_option="RAW", table_range="A1")
                for r in to_add:
                    k = _row_key(r, b_sano_i, b_url_i)
                    known.add(k)
                    known_cases.add(k[0])
                week_values.extend(to_add)
            print(f"[구글시트] 미병합 임시 탭 '{title}'의 데이터 {len(to_add)}행을 "
                  f"공유 탭 '{week_label}'에 병합했습니다.")
            sh.del_worksheet(bws)
            merged_tabs += 1
        except Exception as e:
            print(f"[구글시트] 임시 탭 '{title}' 병합 실패 - 데이터 보존을 위해 삭제하지 않습니다: {e}")
    return merged_tabs


def cleanup_orphaned_batch_tabs(sh, max_age_hours=12):
    """실행이 중간에 죽어서(강제 종료 등) 끝까지 못 가 미처 정리되지 못하고 남은
    오래된 임시 배치 탭을 청소한다. 이름에 박힌 실행 시작 시각을 파싱해서
    max_age_hours시간보다 오래된 것만 지운다 - 지금 막 다른 실행이 만들어서
    한창 쓰고 있는 임시 탭까지 실수로 지우지 않기 위한 안전장치다(정상적인
    실행은 보통 5시간 이내에 끝나므로 12시간이면 충분히 안전한 여유).
    (2026-09-19) 데이터 행이 남아있는 탭은 지우지 않는다 - 병합 안 된 데이터일 수
    있으므로 merge_orphaned_batch_tabs()가 처리하거나 사람이 확인해야 한다."""
    if sh is None:
        return 0
    try:
        titles = [ws.title for ws in sh.worksheets()]
    except Exception as e:
        print(f"[구글시트] 탭 목록을 가져오는 데 실패해 임시 탭 정리를 건너뜁니다: {e}")
        return 0

    now = datetime.utcnow() + timedelta(hours=9)
    removed = 0
    for title in titles:
        if not BATCH_TAB_PATTERN.match(title):
            continue
        try:
            ts_str = title.rsplit("_", 1)[-1]
            created = datetime.strptime(ts_str, "%Y%m%d%H%M%S")
        except (ValueError, IndexError):
            continue
        if (now - created) < timedelta(hours=max_age_hours):
            continue
        try:
            ws = sh.worksheet(title)
            if len(ws.get_all_values()) > 1:
                print(f"[구글시트] 오래된 임시 배치 탭 '{title}'에 데이터가 남아있어 삭제하지 않고 보존합니다.")
                continue
            sh.del_worksheet(ws)
            removed += 1
            print(f"[구글시트] 오래돼 방치된 임시 배치 탭을 정리했습니다: {title} "
                  f"(생성 후 {(now - created).total_seconds() / 3600:.1f}시간 경과)")
        except Exception as e:
            print(f"[구글시트] '{title}' 임시 탭 삭제에 실패했습니다: {e}")
    return removed


def week_tab_has_enough_data(current_ws, sh, prev_label, min_rows=100, min_ratio=0.5):
    """이번 주 탭에 데이터 행이 min_rows 개 이상이고(지난주 탭이 있으면 그 절반 이상일 때) True. 확인하지 못하면 False(지우지 않는 쪽이 안전하다)."""
    if current_ws is None:
        return False
    try:
        cur = max(0, len(current_ws.col_values(1)) - 1)
        prev = 0
        if sh is not None and prev_label:
            try:
                prev = max(0, len(sh.worksheet(prev_label).col_values(1)) - 1)
            except Exception:  # noqa: BLE001
                prev = 0
        return cur >= min_rows and cur >= prev * min_ratio
    except Exception as e:  # noqa: BLE001
        print(f"[구글시트] 이번 주 탭 데이터 양을 확인하지 못해 오래된 탭 삭제를 건너뜁니다: {e}")
        return False


def cleanup_old_week_tabs(sh, retention=GOOGLE_SHEET_WEEK_RETENTION):
    if sh is None:
        return 0
    try:
        titles = [ws.title for ws in sh.worksheets()]
    except Exception as e:
        print(f"[구글시트] 탭 목록을 가져오는 데 실패해 오래된 탭 정리를 건너뜁니다: {e}")
        return 0

    week_titles = sorted({t for t in titles if WEEK_TAB_PATTERN.match(t)}, reverse=True)
    to_delete = [t for t in week_titles if t not in week_titles[:retention]]
    if not to_delete:
        return 0

    removed = 0
    for title in to_delete:
        try:
            ws = sh.worksheet(title)
            sh.del_worksheet(ws)
            removed += 1
            print(f"[구글시트] 보관 기간({retention}주)이 지난 오래된 주차 탭을 삭제했습니다: {title}")
        except Exception as e:
            print(f"[구글시트] '{title}' 탭 삭제에 실패했습니다: {e}")
    return removed


MANUAL_TAB_PATTERN = re.compile(r"^\d{8}_manual_data$")
GOOGLE_SHEET_MANUAL_RETENTION = 1  # 수동 실행 탭도 최신 것만 남기고 자동 삭제(과거 데이터 불필요)


def cleanup_old_manual_tabs(sh, retention=GOOGLE_SHEET_MANUAL_RETENTION):
    if sh is None:
        return 0
    try:
        titles = [ws.title for ws in sh.worksheets()]
    except Exception as e:
        print(f"[구글시트] 탭 목록을 가져오는 데 실패해 오래된 수동 실행 탭 정리를 건너뜁니다: {e}")
        return 0

    manual_titles = sorted({t for t in titles if MANUAL_TAB_PATTERN.match(t)}, reverse=True)
    to_delete = [t for t in manual_titles if t not in manual_titles[:retention]]
    if not to_delete:
        return 0

    removed = 0
    for title in to_delete:
        try:
            ws = sh.worksheet(title)
            sh.del_worksheet(ws)
            removed += 1
            print(f"[구글시트] 보관 기간이 지난 오래된 수동 실행 탭을 삭제했습니다: {title}")
        except Exception as e:
            print(f"[구글시트] '{title}' 탭 삭제에 실패했습니다: {e}")
    return removed


def _gsheet_json_safe(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    return value


def _apply_gsheet_formatting(ws, n_rows, n_cols):
    _apply_gsheet_formatting_range(ws, 1, n_rows, n_cols)


def _apply_gsheet_formatting_range(ws, start_row, end_row, n_cols):
    try:
        last_col = get_column_letter(n_cols)
        ws.format(f"A{start_row}:{last_col}{end_row}", {"wrapStrategy": "CLIP"})
        currency_start = max(start_row, 2)
        if end_row >= currency_start:
            for col in CURRENCY_COLUMNS:
                if col > n_cols:
                    continue
                col_letter = get_column_letter(col)
                ws.format(f"{col_letter}{currency_start}:{col_letter}{end_row}",
                          {"numberFormat": {"type": "NUMBER", "pattern": "#,##0.##"}})
    except Exception as e:
        print(f"[구글시트] 서식(줄바꿈/콤마) 적용 중 오류가 발생했지만 데이터 저장에는 영향이 없습니다: {e}")


def _get_remote_row_count(ws):
    """구글 시트 탭에 실제로 몇 행이 들어있는지 '전체를 읽어와서' 확인한다.
    시트의 모든 행/열 데이터를 통째로 내려받는 방식이라(get_all_values), 정확한
    총 행 수가 꼭 필요한 경우(예: 실행 마지막의 전체 덮어쓰기 안전장치)에만 쓴다.
    시트가 커질수록 이 호출 자체의 비용도 커지므로, 실행 도중 반복 호출되는
    가벼운 재확인 용도로는 대신 _remote_row_has_data()를 쓴다.
    읽기 자체가 실패하면(네트워크 오류 등) None을 반환한다."""
    try:
        return len(ws.get_all_values())
    except Exception as e:
        print(f"[검증] '{ws.title}' 탭의 실제 행 수를 확인하지 못했습니다: {e}")
        return None


def _remote_row_has_data(ws, row_number, col=2):
    """시트 전체를 내려받지 않고, 딱 하나의 셀(기본: 사건번호 열)만 가볍게
    확인한다 - "이 행까지 데이터가 실제로 들어갔는지"를 저비용으로 확인하는
    용도. get_all_values()가 전체 데이터를 통째로 가져오는 것과 달리, 이건
    셀 하나에 대한 요청 한 번뿐이라 시트 크기와 무관하게 항상 가볍다. 자동저장
    중간중간의 주기적 재확인(maybe_autosave)은 이 방식을 쓴다."""
    try:
        value = ws.cell(row_number, col).value
        return bool(value)
    except Exception as e:
        print(f"[검증] {row_number}행 확인 중 오류: {e}")
        return None


def sync_to_google_sheet(local_sheet, ws):
    """로컬 엑셀 시트의 전체 내용을 구글 시트 탭에 통째로 덮어써서 미러링한다.

    (2026-09-06 안전장치 추가) 덮어쓰기 직전에 원격 탭의 "현재" 행 수를 먼저
    확인한다. 만약 원격에 이미 있는 행 수가 지금 이 실행이 쓰려는 내용보다
    "더 많으면" - 이는 이 실행이 시작된 뒤 다른 실행(동시 실행, 또는 이 실행이
    미처 몰랐던 추가 데이터)이 원격에 더 많은 데이터를 이미 쌓아뒀다는 뜻이므로,
    그걸 이 실행이 가진 "더 적은" 내용으로 덮어써서 지워버리는 사고
    (2026-08-28~29에 실제로 발생 확인)를 막기 위해 **덮어쓰기 자체를 건너뛴다**.
    이런 경우 원격에는 이미 충분한(또는 더 많은) 데이터가 안전하게 있으므로
    손대지 않는 것이 항상 더 안전하다 - 이 실행이 자기가 새로 모은 데이터는
    이미 실행 도중 append_new_rows_to_gsheet()로 증분 저장됐으므로 유실되지 않는다.

    저장을 실제로 수행한 뒤에는 원격 탭을 다시 읽어 실제 행 수가 방금 쓴
    내용과 정확히 일치하는지 확인한다(사후 검증) - 불일치하면 경고를 남긴다.

    반환값: (성공여부: bool, 저장전_원격행수: int|None, 저장후_원격행수: int|None)"""
    if ws is None:
        return False, None, None
    try:
        remote_before = _get_remote_row_count(ws)

        values = []
        for row in local_sheet.iter_rows(values_only=True):
            values.append([_gsheet_json_safe(v) for v in row])

        n_rows = max(len(values), 1)
        n_cols = max((len(r) for r in values), default=1)
        n_cols = max(n_cols, AC_COL)

        # --- 사전 검증: 덮어쓰면 오히려 행 수가 줄어드는지 확인 ---
        if remote_before is not None and remote_before > n_rows:
            print(f"[구글시트] ⚠️ 덮어쓰기 안전장치 작동: 원격 탭에 이미 {remote_before}행이 "
                  f"있는데 이번 실행이 쓰려는 내용은 {n_rows}행뿐입니다(더 적음). 데이터 손실을 "
                  f"막기 위해 전체 덮어쓰기를 건너뜁니다 - 원격 데이터는 그대로 안전하게 남아있고, "
                  f"이 실행이 새로 모은 데이터는 이미 실행 도중 증분 저장으로 반영되어 있습니다.")
            return True, remote_before, remote_before

        needed_rows = n_rows + 10
        needed_cols = n_cols + 2
        if ws.row_count < needed_rows or ws.col_count < needed_cols:
            ws.resize(rows=max(ws.row_count, needed_rows), cols=max(ws.col_count, needed_cols))

        ws.clear()
        ws.update(values=values, range_name="A1")
        _apply_gsheet_formatting(ws, n_rows, n_cols)

        # --- 사후 검증: 실제로 저장된 행 수가 예상과 일치하는지 재확인 ---
        remote_after = _get_remote_row_count(ws)
        if remote_after is None:
            print(f"[검증] 저장 후 실제 행 수를 다시 확인하지 못했습니다 - 저장 자체는 완료됐습니다.")
        elif remote_after != n_rows:
            print(f"[검증] ⚠️ 불일치 발견: 저장 후 실제 행 수({remote_after})가 "
                  f"예상 행 수({n_rows})와 다릅니다. 탭을 직접 확인해보세요: {ws.title}")
        else:
            print(f"[검증] ✅ 저장 후 실제 행 수가 예상과 정확히 일치합니다 ({remote_after}행).")

        print(f"[구글시트] 동기화 완료: {len(values) - 1 if values else 0}건 "
              f"(스프레드시트 ID: {GOOGLE_SHEET_ID or '(신규 생성)'} / 탭: {ws.title})")
        return True, remote_before, remote_after
    except Exception as e:
        print(f"[구글시트] 업로드 중 오류가 발생해 이번에는 건너뜁니다: {e}")
        return False, None, None


_UPDATED_RANGE_ROWS_RE = re.compile(r"!?\$?[A-Z]+\$?(\d+)(?::\$?[A-Z]+\$?(\d+))?\s*$")


def _updated_row_span(append_response):
    """append_rows() 응답의 updates.updatedRange("'탭'!A2:AC79")에서 실제로 쓰인 (시작행, 끝행)을 읽는다. 못 읽으면 None.
    (2026-11-07) 로컬 엑셀에는 이번 주 탭의 기존 행(약 9천 행)이 먼저 들어 있고 임시 배치 탭에는 새 물건만 쌓이는데, 서식 적용·행 확인을
    로컬 행 번호로 해서 배치 탭에 없는 행(Max rows: 101)을 가리켜 매번 'exceeds grid limits' 오류가 났다. 탭 쪽 실제 행 번호를 여기서 얻는다."""
    try:
        rng = ((append_response or {}).get("updates") or {}).get("updatedRange") or ""
        m = _UPDATED_RANGE_ROWS_RE.search(rng)
        if not m:
            return None
        start = int(m.group(1))
        end = int(m.group(2) or m.group(1))
        return (start, end) if end >= start else None
    except Exception:
        return None


def append_new_rows_to_gsheet(local_sheet, ws, sync_state):
    """마지막 동기화 이후 새로 추가된 행만 구글 시트에 append한다.

    (2026-09-06) 자동저장(보통 50건마다)마다 실행되는 함수라, 여기서 매번 시트
    전체를 다시 읽어 검증하면(get_all_values) 실행 내내 반복되는 부담이 커진다
    - append_rows() API 호출 자체가 실패하면 예외로 걸러지므로(아래 except),
    추가 검증 읽기 없이도 실패 감지는 충분하다. 무거운 검증은 실행 전체에서
    딱 한 번(마지막 전체 저장 시점, sync_to_google_sheet)에만 집중한다."""
    if ws is None:
        return False
    try:
        last_synced = sync_state.get("synced_rows", 1)
        max_row = local_sheet.max_row
        if max_row <= last_synced:
            return True

        new_values = []
        for row in local_sheet.iter_rows(min_row=last_synced + 1, max_row=max_row, values_only=True):
            new_values.append([_gsheet_json_safe(v) for v in row])

        n_cols = max((len(r) for r in new_values), default=1)
        n_cols = max(n_cols, AC_COL)
        # 필요한 행 수는 로컬 엑셀이 아니라 이 탭(배치 탭은 새 물건만 쌓임)에 실제로 있는 행 기준으로 잡는다.
        needed_rows = int(sync_state.get("remote_last_row") or 1) + len(new_values) + 10
        needed_cols = n_cols + 2
        if ws.row_count < needed_rows or ws.col_count < needed_cols:
            ws.resize(rows=max(ws.row_count, needed_rows), cols=max(ws.col_count, needed_cols))

        # table_range="A1"을 반드시 명시한다 (2026-09-12, 실제 데이터 밀림 사고로 추가).
        # 지정하지 않으면 구글시트 API가 "어디부터 이어붙일지" 표 범위를 시트 안의
        # 데이터를 보고 자동으로 추측하는데, 헤더 행이 A~S열까지 채우고 한참 떨어진
        # AC열(29번째, 지분 물건 등기요약 칸)에도 값이 하나 있는 "듬성듬성한" 모양이라
        # 이걸 두 개의 표로 오인해서 새로 추가하는 행을 엉뚱한 열부터 이어붙이는 사고가
        # 실제로 발생했다 - 게다가 이 오작동이 자동저장(50건마다)마다 매번 다시
        # 발생하면서 그 밀리는 정도가 계속 누적돼(예: 29열 -> 169열 -> 365열 -> 701열),
        # 실행이 끝날 무렵엔 700열 넘게까지 밀려버렸다(사용자가 다운로드한 구글시트
        # 사본에서 실제 확인됨). table_range="A1"로 "표는 A1부터 시작한다"고 못박아
        # 두면 이 오작동 없이 항상 A열부터 정확히 이어붙는다.
        resp = ws.append_rows(new_values, value_input_option="RAW", table_range="A1")
        span = _updated_row_span(resp)
        if span:  # 이 탭에 실제로 쓰인 행에만 서식을 입히고, 다음 자동저장 때 확인할 행(remote_last_row)을 기억한다
            _apply_gsheet_formatting_range(ws, span[0], span[1], n_cols)
            sync_state["remote_last_row"] = span[1]
        sync_state["synced_rows"] = max_row

        print(f"[구글시트] 증분 동기화 완료: {len(new_values)}건 추가 (누적 {max_row - 1}건, 탭: {ws.title})")
        return True
    except Exception as e:
        print(f"[구글시트] 증분 업로드 중 오류가 발생해 이번에는 건너뜁니다: {e}")
        return False


def maybe_autosave(sheet, ws, save_path, total_new_count, sync_state):
    """새 물건이 AUTOSAVE_EVERY_N_ITEMS개 모일 때마다 중간 저장한다.

    검증 방식: 이번 저장을 하기 **전에**, 직전 자동저장이 마지막으로 기록해둔
    "마지막 행 번호"(sync_state["synced_rows"])에 지금도 데이터가 그대로 있는지
    셀 1개만 가볍게 확인한다(_remote_row_has_data - 시트 전체를 내려받지
    않으므로 시트가 커져도 비용이 항상 일정함). 이렇게 "쓰기 전에 직전 상태부터
    확인"하면, 혹시 그 사이(직전 자동저장 이후 지금까지) 다른 실행이 이 탭을
    건드렸거나 지워버린 경우를 다음 데이터를 쓰기 전에 미리 감지할 수 있다
    (문제가 생기고 나서 한참 뒤에야 알아채는 것보다 한 배치 더 빨리 발견됨).
    비용이 셀 1개 조회뿐이라 매 자동저장마다(50건마다) 수행해도 부담이 없다."""
    if total_new_count <= 0 or total_new_count % AUTOSAVE_EVERY_N_ITEMS != 0:
        return
    print(f"[자동 저장] 지금까지 새로 수집한 물건 {total_new_count}건 - 중간 저장 중...")
    if GOOGLE_SHEETS_ENABLED and ws is not None:
        # 로컬 엑셀 행 번호(synced_rows)가 아니라 이 탭에 실제로 쓴 마지막 행(remote_last_row)으로 확인한다.
        prev_last_row = int(sync_state.get("remote_last_row") or 1)
        if prev_last_row > 1:  # 1행(헤더)뿐이거나 아직 쓴 적이 없으면 비교할 이전 저장분이 없음
            still_there = _remote_row_has_data(ws, prev_last_row)
            if still_there is None:
                print(f"[검증] 직전 저장분({prev_last_row}행) 확인 실패(네트워크) - 이번 저장은 그대로 진행합니다.")
            elif not still_there:
                print(f"[검증] ⚠️ 직전 자동저장까지 있었어야 할 {prev_last_row}행이 지금 비어있습니다! "
                      f"다른 실행이 이 탭을 건드렸을 수 있으니 나중에 결과를 꼭 확인하세요.")
            else:
                print(f"[검증] ✅ 직전 저장분({prev_last_row}행) 그대로 있음 확인.")

        append_new_rows_to_gsheet(sheet, ws, sync_state)
    try:
        sheet.parent.save(save_path)
        print(f"[자동 저장] 로컬 엑셀에도 중간 저장했습니다: {save_path}")
    except Exception as e:
        print(f"[자동 저장] 로컬 엑셀 중간 저장에 실패했습니다: {e}")


def prompt_collect_mode():
    """GitHub Actions 환경변수 COLLECT_MODE로 대체 (type_a / type_b / both)"""
    mode = COLLECT_MODE_ENV
    if mode not in ("type_a", "type_b", "both"):
        print(f"알 수 없는 COLLECT_MODE 값({mode!r}) - 기본값(both)으로 진행합니다.")
        return "both"
    print(f"[설정] 수집 범위: {mode} (환경변수 COLLECT_MODE)")
    return mode


def prompt_apsl_amt_end():
    """GitHub Actions 환경변수 APSL_AMT_END(원 단위, 워크플로우 입력 이름은 하위
    호환을 위해 그대로 유지되지만 내부적으로는 MINB_AMT_END_ENV 변수에 담겨있음)로 대체.
    (참고: 값을 읽는 변수 이름이 MINB_AMT_END_ENV로 바뀌었는데 이 함수 안의 참조를
    같이 안 고쳐서 NameError로 크래시하던 버그를 수정함 - 2026-09-13)"""
    label_map = {label: val for val, label in AMOUNT_OPTIONS}
    valid_values = {val for val, _ in AMOUNT_OPTIONS}
    raw = MINB_AMT_END_ENV.strip()
    if raw in label_map:
        result = str(label_map[raw])
    elif raw.isdigit() and int(raw) in valid_values:
        result = raw
    else:
        print(f"[설정] APSL_AMT_END 값({raw!r})이 올바르지 않아 기본값(5억)으로 진행합니다.")
        result = str(DEFAULT_APSL_AMT_END)
    print(f"[설정] 최저가격 상한: {int(result):,}원 (환경변수 APSL_AMT_END)")
    return result


def find_chrome_binary():
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium-browser",
        "/usr/bin/chromium",
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


def get_driver():
    chrome_options = Options()
    chrome_options.add_experimental_option("excludeSwitches", ["enable-logging"])
    chrome_options.add_argument("--window-size=1920,1080")
    # GitHub Actions(리눅스 러너, 화면 없음)에서 반드시 headless로 실행
    chrome_options.add_argument("--headless=new")
    chrome_options.add_argument("--no-sandbox")
    chrome_options.add_argument("--disable-dev-shm-usage")
    chrome_options.add_argument("--disable-gpu")

    chrome_path = find_chrome_binary()
    if chrome_path:
        chrome_options.binary_location = chrome_path
        print(f"구글 크롬 실행 파일 사용: {chrome_path}")
    else:
        print("구글 크롬 실행 파일을 자동으로 찾지 못해 기본 설정으로 진행합니다.")

    service = Service()
    driver = webdriver.Chrome(service=service, options=chrome_options)
    driver.set_page_load_timeout(90)
    return driver


def dump_page_diag(driver, tag):
    """실패한 화면의 상태(제목·주소·본문 앞부분)를 로그로 남기고 /tmp/diag_<tag>.png|html 로 저장한다(Actions 백업 아티팩트에 올라간다).
    2026-11-27: 깃에서 목록 화면을 못 불러와 0건으로 끝났는데 예외가 sys.exit 에 가려져 원인을 알 수 없었다."""
    try:
        print(f"[진단:{tag}] 제목={driver.title!r} / 주소={driver.current_url}")
        body = driver.find_element(By.TAG_NAME, "body").text
        print(f"[진단:{tag}] 본문 앞부분: {' | '.join(body.split(chr(10))[:12])[:600]}")
        print(f"[진단:{tag}] 화면 요소: lsTbody={len(driver.find_elements(By.ID, 'lsTbody'))}, "
              f"행={len(driver.find_elements(By.CSS_SELECTOR, '#lsTbody > tr[data-tid]'))}, 페이지 길이={len(driver.page_source):,}")
    except Exception as e:  # noqa: BLE001
        print(f"[진단:{tag}] 화면 상태를 읽지 못했습니다: {e}")
    for ext, fn in (("png", lambda f: driver.save_screenshot(f)),
                    ("html", lambda f: open(f, "w", encoding="utf-8").write(driver.page_source))):
        try:
            fn(f"/tmp/diag_{tag}.{ext}" if os.name != "nt" else os.path.join(os.environ.get("TEMP", "."), f"diag_{tag}.{ext}"))
        except Exception:  # noqa: BLE001
            pass


class RestartableDriver:
    """크롬이 응답을 멈추면 새 크롬으로 바꿔 끼울 수 있게 감싼 것(나머지 동작은 원래 driver 그대로)."""

    def __init__(self, factory):
        self._factory = factory
        self._d = factory()
        self.needs_login = False

    def __getattr__(self, name):
        return getattr(self._d, name)

    def restart(self):
        try:
            self._d.quit()
        except Exception:  # noqa: BLE001  멈춘 크롬은 종료도 실패할 수 있다
            pass
        self._d = self._factory()
        self.needs_login = True   # 새 크롬은 로그인이 풀려 있다
        print("[접속] 크롬을 새로 띄웠습니다.")


_LOGIN = {}   # login() 에 넘긴 아이디·비밀번호(크롬을 새로 띄운 뒤 다시 로그인할 때 쓴다)


def open_list_page(driver, url, tag="list", tries=4, wait=45):
    """목록 화면을 열고 #lsTbody 가 나타날 때까지 기다린다. 못 열면 크롬을 새로 띄워 간격을 늘려 다시 시도한다(마지막엔 예외를 그대로 올린다)."""
    last = None
    for attempt in range(1, tries + 1):
        try:
            driver.get(url)
            wait_for_list(driver, timeout=wait)
            if getattr(driver, "needs_login", False) and _LOGIN:
                login(driver, _LOGIN["id"], _LOGIN["pw"])
                driver.needs_login = False
                driver.get(url)
                wait_for_list(driver, timeout=wait)
            return
        except Exception as e:  # noqa: BLE001
            last = e
            print(f"[접속] {tag} 목록 화면 열기 실패 ({attempt}/{tries}회): {type(e).__name__}: {str(e)[:160]}", flush=True)
            dump_page_diag(driver, f"{tag}_{attempt}")
            if attempt < tries:
                time.sleep(60 * attempt)
                try:
                    driver.restart()
                except Exception as e2:  # noqa: BLE001
                    print(f"[접속] 크롬 다시 띄우기 실패: {e2}")
    raise last


def dismiss_alert_if_present(driver, tid=None):
    try:
        alert = driver.switch_to.alert
        text = alert.text
        alert.accept()
        print(f"  [tid={tid}] 알림창 발견, 닫음: {text}")
        return text
    except Exception:
        return None


def login(driver, login_id, password):
    _LOGIN.update(id=login_id, pw=password)
    if not login_id or not password:
        print("로그인 정보가 입력되지 않아 로그인을 건너뜁니다 (상세페이지 관련 항목은 비어있게 됩니다).")
        return False
    try:
        driver.execute_script("""
            const btn = document.querySelector('span.topGrid[data-action="loginDivBtn"]');
            if (btn) btn.click();
        """)
        WebDriverWait(driver, 10).until(
            EC.visibility_of_element_located((By.ID, "client_id"))
        )
        id_el = driver.find_element(By.ID, "client_id")
        pw_el = driver.find_element(By.ID, "passwd")
        id_el.clear()
        id_el.send_keys(login_id)
        pw_el.clear()
        pw_el.send_keys(password)
        driver.find_element(By.ID, "loginBtn").click()
        time.sleep(1.5)
        dismiss_alert_if_present(driver)
        try:
            login_btn_still = driver.find_elements(
                By.CSS_SELECTOR, 'span.topGrid[data-action="loginDivBtn"]'
            )
            if login_btn_still and login_btn_still[0].is_displayed():
                print("경고: 로그인이 안 된 것 같습니다 (아이디/비밀번호를 확인해주세요).")
                return False
        except Exception:
            pass
        print("로그인 완료(또는 시도됨) - 이어서 진행합니다.")
        return True
    except TimeoutException:
        print("경고: 로그인 창(아이디 입력란)을 찾지 못했습니다.")
        return False
    except Exception as e:
        print(f"로그인 시도 중 오류: {e}")
        return False


def set_field_value(driver, selector, value, label):
    try:
        existed = driver.execute_script("""
            const el = document.querySelector(arguments[0]);
            if (!el) return false;
            el.value = arguments[1];
            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            return true;
        """, selector, value)
        if existed:
            print(f"{label} 설정 완료: {value}")
        else:
            print(f"{label} 설정 실패: {selector} 요소를 페이지에서 찾을 수 없습니다.")
    except Exception as e:
        print(f"{label} 설정 중 오류 발생: {e}")


def set_radio_value(driver, name, value, label):
    try:
        existed = driver.execute_script("""
            const el = document.querySelector(
                'input[name="' + arguments[0] + '"][value="' + arguments[1] + '"]'
            );
            if (!el) return false;
            el.checked = true;
            el.dispatchEvent(new Event('click', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            return true;
        """, name, value)
        if existed:
            print(f"{label} 설정 완료: {value}")
        else:
            print(f"{label} 설정 실패: input[name={name}][value={value}] 요소를 찾을 수 없습니다.")
    except Exception as e:
        print(f"{label} 설정 중 오류 발생: {e}")


def set_checkbox_value(driver, selector, checked, label):
    try:
        existed = driver.execute_script("""
            const el = document.querySelector(arguments[0]);
            if (!el) return false;
            el.checked = arguments[1];
            el.dispatchEvent(new Event('click', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            return true;
        """, selector, checked)
        if existed:
            print(f"{label} 설정 완료: {'체크' if checked else '해제'}")
        else:
            print(f"{label} 설정 실패: {selector} 요소를 페이지에서 찾을 수 없습니다.")
    except Exception as e:
        print(f"{label} 설정 중 오류 발생: {e}")


def set_page_size(driver, size=LIST_PAGE_SIZE):
    set_field_value(driver, "#dataSize", str(size), f"목록 표시 개수({size}개씩 보기)")
    time.sleep(1.5)


def apply_filters(driver, apsl_amt_end_value):
    set_field_value(driver, "#ctgr", CTGR_VALUE, "물건종류")
    time.sleep(1.2)
    set_field_value(driver, "#bgnDt", start_date_str, "매각기일 시작일")
    time.sleep(1.2)
    set_field_value(driver, "#endDt", end_date_str, "매각기일 종료일")
    time.sleep(1.2)
    set_field_value(driver, "#minbAmtEnd", apsl_amt_end_value, "최저가격 상한")
    time.sleep(2)


MULTI_PARCEL_PATTERN = re.compile(r'외\s*(\d+)\s*필지')


def is_multi_parcel(address: str) -> bool:
    return bool(MULTI_PARCEL_PATTERN.search(address or ""))


def collect_share_tids(driver, apsl_amt_end_value):
    apply_filters(driver, apsl_amt_end_value)
    wait_for_list(driver)
    set_checkbox_value(driver, '#chkSpl_121', True, "[사전조회] 지분입찰 물건 필터")
    time.sleep(1.5)
    wait_for_list(driver)
    set_page_size(driver)
    wait_for_list(driver)

    share_tids = set()
    page_num = 1
    while page_num <= MAX_PAGES:
        rows_present = False
        page_tids = []
        prev_first_tid = None
        for attempt in range(3):
            try:
                wait_for_list(driver)
                time.sleep(0.3)
                rows = get_rows(driver)
                if not rows:
                    break
                rows_present = True
                prev_first_tid = rows[0].get_attribute("data-tid")
                page_tids = [row.get_attribute("data-tid") for row in rows]
                page_tids = [tid for tid in page_tids if tid]
                break
            except StaleElementReferenceException:
                if attempt == 2:
                    raise
                print(f"[사전조회] {page_num} 페이지에서 목록 참조가 끊겨 재시도합니다 ({attempt + 1}/3)...")
                time.sleep(1.0)

        if not rows_present:
            break
        share_tids.update(page_tids)
        next_page = page_num + 1
        if not go_to_page(driver, next_page, prev_first_tid):
            break
        page_num = next_page

    set_checkbox_value(driver, '#chkSpl_121', False, "[사전조회] 지분입찰 물건 필터")
    time.sleep(1.0)
    print(f"[사전조회] 지분 물건 Tid {len(share_tids)}개 확인 (팝업 방문 없이 목록만으로 수집)")
    return share_tids


def apply_filters_pa(driver, apsl_amt_end_value, prptdvsn_value):
    set_field_value(driver, "#ctgr", PA_CTGR_VALUE, f"[{TYPE_B_LABEL}] 물건종류")
    time.sleep(1.0)
    set_field_value(driver, "#bgnDt", start_date_str, f"[{TYPE_B_LABEL}] 입찰일자 시작일")
    time.sleep(1.0)
    set_field_value(driver, "#clsDt", end_date_str, f"[{TYPE_B_LABEL}] 입찰일자 종료일")
    time.sleep(1.0)
    set_radio_value(driver, "dpslCd", "1", f"[{TYPE_B_LABEL}] 처분방식(매각)")
    time.sleep(1.0)
    set_field_value(driver, "#prptDvsn", prptdvsn_value, f"[{TYPE_B_LABEL}] 자산구분")
    time.sleep(1.0)
    set_field_value(driver, "#minbAmtEnd", str(apsl_amt_end_value), f"[{TYPE_B_LABEL}] 최저가격 상한")
    time.sleep(2.0)


def wait_for_list(driver, timeout=15):
    WebDriverWait(driver, timeout, ignored_exceptions=(StaleElementReferenceException,)).until(
        EC.presence_of_element_located((By.ID, "lsTbody"))
    )


def get_rows(driver):
    return driver.find_elements(By.CSS_SELECTOR, "#lsTbody > tr[data-tid]")


def get_first_tid(driver):
    rows = get_rows(driver)
    return rows[0].get_attribute("data-tid") if rows else None


def get_total_count(driver, timeout=10):
    """필터를 적용한 직후 화면에 표시되는 '(총 N건)'의 N을 읽어온다
    (#totalCnt 요소, 예: '<span id="totalCnt" class="blue bold">8,310</span>').
    사이트 자체가 "이 조건에 맞는 물건이 몇 개인지"를 알려주는 값이므로, 크롤링이
    끝난 뒤 실제로 스캔/저장된 건수와 비교하는 기준값으로 쓴다 - 페이지를 못
    넘겼거나 중간에 빠뜨린 물건이 있는지 가장 직접적으로 확인할 수 있는 방법이다.
    값을 못 읽으면(요소가 없거나 숫자 형식이 아니면) None을 반환한다 - 이 확인이
    실패해도 크롤링 자체의 진행에는 지장이 없어야 하므로 조용히 넘어간다."""
    try:
        el = WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.ID, "totalCnt"))
        )
        text = (el.get_attribute("textContent") or el.text or "").strip()
        return int(text.replace(",", ""))
    except Exception as e:
        print(f"[검증] 검색 결과 총 건수(#totalCnt)를 읽지 못했습니다: {e}")
        return None


def extract_row(row, tid, chk_no=None, tot_no=None):
    try:
        try:
            addr_el = row.find_element(By.CSS_SELECTOR, f"#adrs_{tid}")
            주소 = (addr_el.get_attribute("textContent") or "").strip()
        except NoSuchElementException:
            주소 = ""

        try:
            sano_el = row.find_element(By.CSS_SELECTOR, f"#saNo_{tid}")
            raw = sano_el.get_attribute("textContent") or ""
            사건번호 = re.sub(r"\s+", " ", raw.split("지도")[0]).strip()
        except NoSuchElementException:
            사건번호 = ""

        try:
            ctgr_el = row.find_element(By.CSS_SELECTOR, f"#ctgr_{tid}")
            용도 = (ctgr_el.get_attribute("textContent") or "").strip()
        except NoSuchElementException:
            용도 = ""

        면적 = extract_row_area(row)

        참고사항 = "-"
        try:
            note_els = row.find_elements(By.CSS_SELECTOR, "div.f12 span.orange.f12")
            note_text = (note_els[0].get_attribute("textContent") or "").strip() if note_els else ""
            if note_text:
                참고사항 = note_text
        except Exception:
            pass

        감평가 = None
        최저가 = None
        try:
            apsl_el = row.find_element(By.CSS_SELECTOR, f"#apslAmt_{tid}")
            v = (apsl_el.text or "").replace(",", "").strip()
            감평가 = int(v) if v.isdigit() else None
        except NoSuchElementException:
            pass
        try:
            minb_el = row.find_element(By.CSS_SELECTOR, f"#minbAmt_{tid}")
            v = (minb_el.text or "").replace(",", "").strip()
            최저가 = int(v) if v.isdigit() else None
        except NoSuchElementException:
            pass

        진행상태 = ""
        유찰횟수 = 0
        try:
            stat_el = row.find_element(By.CSS_SELECTOR, f"td.center.no-950 #statNm_{tid}")
            진행상태 = (stat_el.get_attribute("textContent") or stat_el.text or "").strip()
            m2 = re.search(r"유찰\s*(\d+)\s*회", 진행상태)
            유찰횟수 = int(m2.group(1)) if m2 else 0
        except NoSuchElementException:
            pass
        최저가율 = None
        try:
            rate_el = row.find_element(By.CSS_SELECTOR, f"td.center.no-950 #statNm_{tid} + div")
            rate_text = (rate_el.get_attribute("textContent") or rate_el.text or "")
            rate_match = re.search(r"\d+", rate_text)
            최저가율 = int(rate_match.group(0)) if rate_match else None
        except NoSuchElementException:
            pass

        입찰일 = None
        try:
            date_el = row.find_element(By.CSS_SELECTOR, f"td.center.no-950 #bidDt_{tid}")
            raw_date = date_el.text.strip()
            time_el = row.find_element(By.CSS_SELECTOR, f"td.center.no-950 #bidDt_{tid} + div")
            raw_time = time_el.text.strip().strip("()")
            yy, mm, dd = raw_date.split(".")
            hh, mi = raw_time.split(":")
            입찰일 = datetime(2000 + int(yy) % 100, int(mm), int(dd), int(hh), int(mi))
        except Exception:
            pass

        신규여부 = "신규물건" if 유찰횟수 == 0 else "기존물건"
        지분여부 = "지분" if "지분" in 참고사항 else ""

        상세페이지 = ""
        if chk_no is not None and tot_no is not None:
            상세페이지 = f"{SITE_BASE}/ca/caView.php?tid={tid}&chkNo={chk_no}&TotNo={tot_no}"

        필지별주소 = ""
        pnu = ""
        토지이용계획 = ""
        소유자 = ""
        키워드 = ""

        row_out = [
            TYPE_A_LABEL, 사건번호, 주소, 참고사항, 용도, 면적, 진행상태, 최저가율,
            최저가, 감평가, 입찰일, 상세페이지, 신규여부, 지분여부,
            필지별주소, pnu, 토지이용계획, 소유자, 키워드,
        ]
        note_row_health("A", row_out)
        return row_out
    except StaleElementReferenceException:
        raise  # 호출부의 stale 처리/페이지 재시도가 동작하도록 삼키지 않는다
    except Exception as e:
        print(f"[tid={tid}] 데이터 추출 중 오류 발생: {e}")
        return None


# (2026-11-23) 두인옥션 경매 목록에서 면적 글자가 'div.gray.f12 span.gray' 안이 아니라 'div.gray.f12' 바로 안에 들어가도록 바뀌어
# (예: <div class="gray f12">토지 6070㎡(1836.175평)</div>) 경매 면적이 W47 탭부터 전부 비었다. div 의 textContent 는 안쪽 span 글자도
# 포함하므로 div 만 읽으면 예전 구조와 새 구조 모두 잡힌다.
ROW_AREA_CSS = "div.gray.f12"


def parse_land_area(text):
    """'토지 6070㎡(1836.175평)' 같은 글에서 면적(㎡)을 읽는다. 토지가 있으면 토지, 없으면 건물. 없으면 None."""
    m = re.search(r"토지\s*([\d,\.]+)\s*㎡", text or "") or re.search(r"건물\s*([\d,\.]+)\s*㎡", text or "")
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def extract_row_area(row):
    try:
        els = row.find_elements(By.CSS_SELECTOR, ROW_AREA_CSS)
        return parse_land_area(" ".join((e.get_attribute("textContent") or "") for e in els))
    except StaleElementReferenceException:
        raise
    except Exception:
        return None


def resolve_pa_year(mm, dd, reference_date):
    year = reference_date.year
    try:
        candidate = datetime(year, mm, dd)
    except ValueError:
        return None
    if candidate < reference_date - timedelta(days=30):
        candidate = datetime(year + 1, mm, dd)
    return candidate


def extract_row_pa(row, tid, chk_no=None, tot_no=None):
    try:
        try:
            mgmt_el = row.find_element(By.CSS_SELECTOR, f"#mgmtNo_{tid}")
            raw = mgmt_el.get_attribute("textContent") or ""
            m0 = re.search(r"\d{4}-\d+-\d+", raw)
            사건번호 = m0.group(0) if m0 else re.sub(r"\s+", " ", raw).strip()
        except NoSuchElementException:
            사건번호 = ""

        try:
            addr_el = row.find_element(By.CSS_SELECTOR, f"#cltrNm_{tid}")
            주소 = (addr_el.get_attribute("textContent") or "").strip()
        except NoSuchElementException:
            주소 = ""

        try:
            ctgr_el = row.find_element(By.CSS_SELECTOR, f"#ctgr_{tid}")
            용도 = (ctgr_el.get_attribute("textContent") or "").strip()
        except NoSuchElementException:
            용도 = ""

        면적 = None
        try:
            area_el = row.find_element(By.CSS_SELECTOR, f"#area_{tid}")
            area_text = area_el.get_attribute("textContent") or ""
            m1 = re.search(r"토지\s*([\d,\.]+)\s*㎡", area_text)
            if m1:
                면적 = float(m1.group(1).replace(",", ""))
        except NoSuchElementException:
            pass

        참고사항 = "-"
        try:
            note_els = row.find_elements(By.CSS_SELECTOR, "span.orange.f12")
            note_text = (note_els[0].get_attribute("textContent") or "").strip() if note_els else ""
            if note_text:
                참고사항 = note_text
        except Exception:
            pass

        감평가 = None
        try:
            apsl_el = row.find_element(By.CSS_SELECTOR, f"td.right.bold.no-950 #apslAmt_{tid}")
            v = re.sub(r"[^\d]", "", apsl_el.get_attribute("textContent") or "")
            감평가 = int(v) if v else None
        except NoSuchElementException:
            pass
        최저가 = None
        try:
            minb_el = row.find_element(By.CSS_SELECTOR, f"td.right.bold.no-950 #minbAmt_{tid}")
            v = re.sub(r"[^\d]", "", minb_el.get_attribute("textContent") or "")
            최저가 = int(v) if v else None
        except NoSuchElementException:
            pass

        진행상태 = ""
        유찰횟수 = 0
        try:
            stat_el = row.find_element(By.CSS_SELECTOR, f"td.center.no-950 #statNm_{tid}")
            진행상태 = (stat_el.get_attribute("textContent") or "").strip()
            m2 = re.search(r"유찰\s*(\d+)\s*회", 진행상태)
            유찰횟수 = int(m2.group(1)) if m2 else 0
        except NoSuchElementException:
            pass
        최저가율 = None
        try:
            rate_el = row.find_element(By.CSS_SELECTOR, f"td.center.no-950 #statNm_{tid} ~ span.blue")
            rate_text = rate_el.get_attribute("textContent") or ""
            rate_match = re.search(r"\d+", rate_text)
            최저가율 = int(rate_match.group(0)) if rate_match else None
        except NoSuchElementException:
            pass

        입찰일 = None
        try:
            date_el = row.find_element(By.CSS_SELECTOR, f"td.center.no-950 #bgnDtm_{tid}")
            raw_dt = (date_el.get_attribute("textContent") or "").strip()
            m3 = re.match(r"(\d{2})\.(\d{2})\s+(\d{2}):(\d{2})", raw_dt)
            if m3:
                mm, dd, hh, mi = (int(x) for x in m3.groups())
                candidate = resolve_pa_year(mm, dd, 오늘)
                if candidate:
                    입찰일 = candidate.replace(hour=hh, minute=mi)
        except Exception:
            pass

        신규여부 = "신규물건" if 유찰횟수 == 0 else "기존물건"
        지분여부 = "지분" if "지분" in 참고사항 else ""

        상세페이지 = ""
        if chk_no is not None and tot_no is not None:
            상세페이지 = f"{SITE_BASE}/pa/paView.php?cltrNo={tid}&chkNo={chk_no}&TotNo={tot_no}"

        필지별주소 = ""
        pnu = ""
        토지이용계획 = ""
        소유자 = ""
        키워드 = ""

        row_out = [
            TYPE_B_LABEL, 사건번호, 주소, 참고사항, 용도, 면적, 진행상태, 최저가율,
            최저가, 감평가, 입찰일, 상세페이지, 신규여부, 지분여부,
            필지별주소, pnu, 토지이용계획, 소유자, 키워드,
        ]
        note_row_health("B", row_out)
        return row_out
    except StaleElementReferenceException:
        raise  # 호출부의 stale 처리/페이지 재시도가 동작하도록 삼키지 않는다
    except Exception as e:
        print(f"[{TYPE_B_LABEL}][tid={tid}] 데이터 추출 중 오류 발생: {e}")
        return None


def build_requests_session(driver):
    session = requests.Session()
    try:
        ua = driver.execute_script("return navigator.userAgent;")
    except Exception:
        ua = "Mozilla/5.0"
    session.headers.update({"User-Agent": ua, "Referer": BASE_URL})
    sync_session_cookies(driver, session)
    return session


def sync_session_cookies(driver, session):
    for c in driver.get_cookies():
        try:
            session.cookies.set(c["name"], c["value"], domain=c.get("domain"))
        except Exception:
            pass


def open_detail_tab(driver, detail_url, tid=None):
    original_handle = driver.current_window_handle
    driver.execute_script("window.open(arguments[0], '_blank');", detail_url)
    try:
        WebDriverWait(driver, 10).until(lambda d: len(d.window_handles) > 1)
    except UnexpectedAlertPresentException:
        text = dismiss_alert_if_present(driver, tid)
        print(f"  [tid={tid}] 새 탭이 열리기 전에 알림창 발생({text}) - 로그인 상태를 확인해주세요.")
        return None, ""
    except Exception as e:
        print(f"  [tid={tid}] 상세페이지 탭을 여는 중 오류: {e}")
        return None, ""

    new_handle = [h for h in driver.window_handles if h != original_handle][-1]
    driver.switch_to.window(new_handle)
    html = ""
    try:
        WebDriverWait(driver, 15).until(
            lambda d: d.execute_script("return document.readyState") == "complete"
        )
        time.sleep(0.8)
        html = driver.page_source
    except UnexpectedAlertPresentException:
        text = dismiss_alert_if_present(driver, tid)
        print(f"  [tid={tid}] 상세페이지 로딩 중 알림창 발생({text}) - 로그인 상태를 확인해주세요.")
    except Exception as e:
        print(f"  [tid={tid}] 상세페이지 로드 중 오류: {e}")
    return new_handle, html


def close_detail_tab(driver, handle, original_handle, tid=None):
    dismiss_alert_if_present(driver, tid)
    try:
        if handle and handle in driver.window_handles:
            driver.switch_to.window(handle)
            driver.close()
    except Exception:
        pass
    try:
        if original_handle in driver.window_handles:
            driver.switch_to.window(original_handle)
        elif driver.window_handles:
            driver.switch_to.window(driver.window_handles[0])
    except Exception:
        pass


def build_pdf_viewer_url(data_param):
    if not data_param:
        return None
    path = data_param if data_param.startswith("/") else "/" + data_param
    return SITE_BASE + path


def extract_raw_pdf_url(data_param):
    if not data_param:
        return None
    m = re.search(r"[?&]file=([^&]+)", data_param)
    if not m:
        return None
    # file= 값이 %2Finc%2Ffile.php%2F... 처럼 인코딩돼 오면 풀어야 404가 안 난다
    file_path = unquote(m.group(1))
    if not file_path.startswith("/"):
        file_path = "/" + file_path
    return SITE_BASE + file_path


def click_registry_pdf_link(driver, detail_tab_handle, tid=None, timeout=10):
    try:
        link = driver.find_element(By.CSS_SELECTOR, 'a.btn-fileView[data-ctgr="DA"]')
    except NoSuchElementException:
        print(f"  [tid={tid}] 상세페이지에서 토지등기(DA) 링크를 찾지 못했습니다.")
        return None

    before_handles = set(driver.window_handles)
    try:
        driver.execute_script("arguments[0].click();", link)
    except UnexpectedAlertPresentException:
        text = dismiss_alert_if_present(driver, tid)
        print(f"  [tid={tid}] 토지등기 링크 클릭 중 알림창 발생({text})")
        return None
    except Exception as e:
        print(f"  [tid={tid}] 토지등기 링크 클릭 중 오류: {e}")
        return None

    pdf_url = None
    new_handle = None
    try:
        WebDriverWait(driver, timeout).until(lambda d: len(d.window_handles) > len(before_handles))
        new_handle = [h for h in driver.window_handles if h not in before_handles][-1]
        driver.switch_to.window(new_handle)
        WebDriverWait(driver, timeout).until(
            lambda d: d.execute_script("return document.readyState") == "complete"
        )
        time.sleep(1.0)

        viewer_html = driver.page_source
        soup = BeautifulSoup(viewer_html, "html.parser")
        da_el = soup.select_one('div.file_menu.fileView[data-ctgr="DA"]')
        if da_el and da_el.get("data-param"):
            data_param = da_el["data-param"]
            pdf_url = extract_raw_pdf_url(data_param)
            if pdf_url:
                print(f"  [tid={tid}] 토지등기 팝업에서 실제 PDF 원본 URL 확인: {pdf_url}")
            else:
                pdf_url = build_pdf_viewer_url(data_param)
                print(f"  [tid={tid}] data-param에서 file= 파라미터를 못 찾아 뷰어 URL을 대신 사용: {pdf_url}")
        else:
            pdf_url = driver.current_url
            print(f"  [tid={tid}] 토지등기 팝업에서 data-param을 못 찾아 탭 URL을 그대로 사용: {pdf_url}")
    except UnexpectedAlertPresentException:
        text = dismiss_alert_if_present(driver, tid)
        print(f"  [tid={tid}] 토지등기 PDF 탭 로딩 중 알림창 발생({text})")
    except Exception as e:
        print(f"  [tid={tid}] 토지등기 링크 클릭 후 팝업 확인 중 오류: {e}")
    finally:
        dismiss_alert_if_present(driver, tid)
        try:
            if new_handle and new_handle in driver.window_handles:
                driver.switch_to.window(new_handle)
                driver.close()
        except Exception:
            pass
        try:
            if detail_tab_handle in driver.window_handles:
                driver.switch_to.window(detail_tab_handle)
            elif driver.window_handles:
                driver.switch_to.window(driver.window_handles[0])
        except Exception:
            pass
    return pdf_url


def download_pdf(session, pdf_url):
    try:
        resp = session.get(pdf_url, timeout=20)
        resp.raise_for_status()
        ctype = resp.headers.get("Content-Type", "").lower()
        if "pdf" in ctype or pdf_url.lower().endswith(".pdf"):
            return resp.content
        print(f"  PDF가 아닌 응답입니다: {pdf_url} (Content-Type={ctype})")
        return None
    except Exception as e:
        print(f"  PDF 다운로드 실패 ({pdf_url}): {e}")
        return None


def fetch_pdf_bytes_via_browser(driver, pdf_url, tid=None, timeout=25):
    driver.set_script_timeout(timeout)
    script = """
    var url = arguments[0];
    var callback = arguments[arguments.length - 1];
    fetch(url, {credentials: 'include'})
      .then(function(r) {
        var ctype = (r.headers.get('Content-Type') || '').toLowerCase();
        return r.arrayBuffer().then(function(buf) { return {ctype: ctype, buf: buf}; });
      })
      .then(function(result) {
        var bytes = new Uint8Array(result.buf);
        var binary = '';
        var chunk = 0x8000;
        for (var i = 0; i < bytes.length; i += chunk) {
          binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
        }
        callback({ok: true, ctype: result.ctype, b64: btoa(binary)});
      })
      .catch(function(err) { callback({ok: false, error: String(err)}); });
    """
    try:
        result = driver.execute_async_script(script, pdf_url)
    except Exception as e:
        print(f"  [tid={tid}] 브라우저 fetch()로 PDF 요청 중 오류: {e}")
        return None

    if not result or not result.get("ok"):
        print(f"  [tid={tid}] 브라우저 fetch() 실패: {result.get('error') if result else '응답 없음'}")
        return None

    ctype = result.get("ctype", "")
    try:
        pdf_bytes = base64.b64decode(result["b64"])
    except Exception as e:
        print(f"  [tid={tid}] PDF base64 디코딩 실패: {e}")
        return None

    if not pdf_bytes.startswith(b"%PDF"):
        preview = pdf_bytes[:200].decode("utf-8", errors="replace").strip()
        print(f"  [tid={tid}] PDF가 아닌 응답입니다 (Content-Type={ctype}, %PDF로 시작하지 않음). "
              f"응답 앞부분: {preview!r}")
        return None
    return pdf_bytes


_OWNER_ROLE_RE = re.compile(r"^(.*?)\s*\((공유자|소유자)\)")
_OWNER_REGNO_RE = re.compile(r"\d{6}-[\d*]{7}")


def parse_owner_table_rows(tables):
    """pdfplumber 표(행 목록의 목록) → 소유지분현황 표의 소유자 행.
    반환: [(이름, 구분(공유자/소유자), 등록번호, 지분, 순위번호), ...]
    표 머리글에 의존하지 않고 '이름 (공유자)' 칸이 있는 행만 읽는다(여러 쪽에 걸친 표도 같은 방식).
    순위번호는 같은 행 마지막 칸이 숫자·쉼표뿐일 때의 값('1, 2,\n3' → '1,2,3')."""
    out = []
    for table in tables or []:
        for row in table or []:
            cells = [re.sub(r"\s+", " ", str(c or "")).strip() for c in (row or [])]
            idx = next((i for i, c in enumerate(cells) if _OWNER_ROLE_RE.match(c)), None)
            if idx is None:
                continue
            m = _OWNER_ROLE_RE.match(cells[idx])
            name, role = m.group(1).strip(), m.group(2)
            rest = [c for j, c in enumerate(cells) if j != idx and c]
            regno = next((c.replace(" ", "") for c in rest if _OWNER_REGNO_RE.fullmatch(c.replace(" ", ""))), "")
            share = next((c for c in rest if "분의" in c), "")
            rank = ""
            if rest and re.fullmatch(r"[\d,\s]+", rest[-1]):
                rank = re.sub(r"\s+", "", rest[-1]).strip(",")
            out.append((name, role, regno, share, rank))
    return out


def format_owner_table_block(rows):
    """소유자 행 → 토지등기_요약 칸 끝에 덧붙이는 구조화 블록(없으면 빈 문자열).
    211 의 parse_owner_table() 이 이 형식을 읽는다. (기존 등기부 원문 파싱과 겹치지 않는 형식)"""
    if not rows:
        return ""
    lines = ["[소유자표 v1] 이름|구분|등록번호|지분|순위번호"]
    for r in rows:
        lines.append("#소유자|" + "|".join(str(x).replace("|", "/") for x in r))
    return "\n".join(lines)


def extract_registry_summary_from_pdf(pdf_bytes):
    if not pdf_bytes or pdfplumber is None:
        return ""
    owner_tables = []
    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            if not pdf.pages:
                return ""
            page_texts = [(page.extract_text() or "") for page in pdf.pages]
            # [v40] 소유자표(순위번호 포함): 표 추출이 실패해도 기존 요약은 그대로 돌려준다
            try:
                start = next((i for i, t in enumerate(page_texts) if "주요 등기사항 요약" in t), len(pdf.pages) - 1)
                for page in pdf.pages[start:]:
                    owner_tables.extend(page.extract_tables() or [])
            except Exception as e:
                print(f"  소유자표 추출 건너뜀: {e}")
                owner_tables = []
    except Exception as e:
        print(f"  토지등기 PDF 파싱 오류: {e}")
        return ""

    summary_start_idx = None
    for i, t in enumerate(page_texts):
        if "주요 등기사항 요약" in t:
            summary_start_idx = i
            break

    if summary_start_idx is None:
        # 글자 사이에 공백이 끼어 '주 요 등 기 사 항 요 약' 처럼 읽힌 경우도 찾는다
        summary_start_idx = next((i for i, t in enumerate(page_texts) if "주요등기사항요약" in re.sub(r"\s+", "", t)), None)
    if summary_start_idx is None:
        # 요약 쪽이 없는 등기부(다필지 등): '소유지분현황' 이 적힌 첫 쪽부터. 그것도 없으면 마지막 쪽(기타사항)을 쓰지 않고 빈 값
        summary_start_idx = next((i for i, t in enumerate(page_texts) if "소유지분현황" in re.sub(r"\s+", "", t)), None)
    if summary_start_idx is not None:
        full_text = "\n".join(page_texts[summary_start_idx:]).strip()
    else:
        print("  등기 PDF 에서 '주요 등기사항 요약'·'소유지분현황' 을 찾지 못했습니다(요약 비움).")
        return ""

    m = re.search(
        r"1\.\s*소유지분현황.*?(?=2\.\s*소유지분을\s*제외한|\Z)",
        full_text,
        re.DOTALL,
    )
    text = m.group(0).strip() if m else full_text
    try:
        block = format_owner_table_block(parse_owner_table_rows(owner_tables))
    except Exception as e:
        print(f"  소유자표 정리 건너뜀: {e}")
        block = ""
    return (text + "\n" + block) if block else text


def extract_parcel_texts(soup):
    parcels = []
    rows_tbody = soup.select_one("table.ViewTbl tbody.rowsTbody")
    if not rows_tbody:
        return parcels
    for tr in rows_tbody.find_all("tr"):
        first_td = tr.find("td")
        if not first_td:
            continue
        first_div = first_td.find("div")
        if not first_div:
            continue
        raw = first_div.get_text(separator=" ", strip=True)
        parcel = raw.split("[")[0].strip()
        if parcel:
            parcels.append(parcel)
    return parcels


def _first_number(text):
    m = re.search(r"([\d,]+(?:\.\d+)?)\s*㎡", text or "")
    return float(m.group(1).replace(",", "")) if m else None


class _Details(list):
    """extract_parcel_details 결과(필지 행 목록) + 제시외 감정가 합(extra_apsl)."""
    extra_apsl = 0


def _jisiwe_total(soup):
    """'매각 물건 현황' 표 아래쪽 '제시외' 구간(관정·물탱크 등 면적 없는 물건)의 감정가 합(원). 매각제외 행은 뺀다. 없으면 0.
    '제시외' 머리글 칸은 여러 행에 걸치므로, 머리글(th)을 가진 다음 행이 나올 때까지를 한 구간으로 본다."""
    total = 0
    for table in soup.select("table.ViewTbl"):
        in_section = False
        for tr in table.find_all("tr"):
            th = tr.find("th")
            if th is not None:
                in_section = "제시외" in th.get_text(strip=True)
            if not in_section:
                continue
            txt = tr.get_text(separator=" ", strip=True)
            if "매각제외" in txt:
                continue
            amts = re.findall(r"([\d,]{4,})\s*원", txt)
            if amts:
                total += int(amts[-1].replace(",", ""))
    return total


def extract_parcel_details(soup):
    """'매각 물건 현황' 표에서 필지별 면적·감정가를 읽는다(extract_parcel_texts 와 같은 순서·같은 행 거름 규칙).
    각 행: {"area": 감정가에 해당하는 면적(지분이면 지분 면적), "area_total": 전체 면적, "share": 지분 여부, "appraisal": 감정가(원)}.
    값을 못 읽은 항목은 None. (v38, 2026-11-28: '외 N필지' 사건이 모든 필지에 사건 합계 면적을 복사해 공시지가 대비 비율이 틀렸다)"""
    details = _Details()
    details.extra_apsl = _jisiwe_total(soup)
    rows_tbody = soup.select_one("table.ViewTbl tbody.rowsTbody")
    if not rows_tbody:
        return details
    for tr in rows_tbody.find_all("tr"):
        first_td = tr.find("td")
        first_div = first_td.find("div") if first_td else None
        if not first_div:
            continue
        if not first_div.get_text(separator=" ", strip=True).split("[")[0].strip():
            continue
        rights = [td for td in tr.find_all("td")
                  if "right" in (td.get("class") or []) and "no-mobile" not in (td.get("class") or [])]
        area = area_total = appraisal = None
        share = False
        if rights:
            atxt = rights[0].get_text(separator=" ", strip=True)
            area_total = _first_number(atxt)
            m_share = re.search(r"지분\s*:?\s*([\d,]+(?:\.\d+)?)\s*㎡", atxt)
            if m_share:
                share = True
                area = float(m_share.group(1).replace(",", ""))
            else:
                area = area_total
        if len(rights) >= 2:
            digits = re.sub(r"[^\d]", "", rights[1].get_text(separator=" ", strip=True).split("원")[0])
            appraisal = int(digits) if digits else None
        details.append({"area": area, "area_total": area_total, "share": share, "appraisal": appraisal})
    return details


def allocate_parcel_values(data, details, n_parcels):
    """여러 필지 사건의 필지별 (면적, 감평가, 최저가)를 돌려준다. 안전하게 맞출 수 없으면 None(예전처럼 사건 값을 그대로 복사).
    - 면적·감평가는 표의 필지별 값, 최저가는 사건 최저가를 필지별 감정가 비율로 나눈다(합이 사건 최저가와 같게 마지막 필지가 나머지).
    - 필지별 감정가 합이 사건 감평가와 1% 넘게 다르거나 면적 합이 사건 면적과 1% 넘게 다르면 표를 잘못 읽은 것이라 쓰지 않는다."""
    if n_parcels < 2 or len(details) != n_parcels:
        return None
    if any(d.get("area") is None or d.get("appraisal") is None for d in details):
        return None
    total_apsl = sum(d["appraisal"] for d in details)
    if total_apsl <= 0:
        return None
    case_min, case_apsl, case_area = data[8], data[9], data[5]
    # 2026-12-13: 감정가 합은 '토지 필지 + 제시외(관정·물탱크 등, 면적 없음)'가 사건 감평가와 1% 안에서 맞아야 한다(원주 2025-20827: 토지 5억4434만 + 제시외 1200만 = 5억5634만)
    total_area = sum(d["area"] for d in details)
    if isinstance(case_apsl, (int, float)) and case_apsl and abs(total_apsl + getattr(details, "extra_apsl", 0) - case_apsl) / case_apsl > 0.01:
        return None
    if isinstance(case_area, (int, float)) and case_area and abs(total_area - case_area) / case_area > 0.01:
        return None
    out, used = [], 0
    for i, d in enumerate(details):
        if isinstance(case_min, (int, float)) and case_min:
            minp = int(case_min) - used if i == n_parcels - 1 else int(round(case_min * d["appraisal"] / total_apsl))
            used += minp
        else:
            minp = case_min
        out.append((d["area"], d["appraisal"], minp))
    return out


def build_full_parcel_address(base_address, parcel_text):
    if not base_address or not parcel_text:
        return parcel_text or base_address or ""
    primary = re.sub(r"\s*외\s*\d+\s*필지\s*$", "", base_address).strip()
    prefix = re.sub(r"\S*(동|리|가)\s*(산)?\d+(-\d+)?\s*$", "", primary).strip()
    if prefix:
        return f"{prefix} {parcel_text}".strip()
    return parcel_text


def extract_notes_from_detail(soup):
    parts = []
    for tr in soup.select("table.ViewTbl tr"):
        th = tr.find("th")
        td = tr.find("td")
        if not th or not td:
            continue
        label = th.get_text(separator=" ", strip=True)
        if ("현황" in label and "위치" in label) or label == "참고사항":
            for mobile_span in td.select("span.mobileTitle, span.show-mobile"):
                mobile_span.decompose()
            text = td.get_text(separator="\n", strip=True)
            if text:
                parts.append(f"[{label}]\n{text}")
    return "\n\n".join(parts)


def extract_sale_object_type(soup):
    for th in soup.find_all("th"):
        if th.get_text(strip=True) == "매각물건":
            td = th.find_next_sibling("td")
            if td:
                td_copy = BeautifulSoup(str(td), "html.parser")
                for mobile_span in td_copy.select("span.mobileTitle, span.show-mobile"):
                    mobile_span.decompose()
                return td_copy.get_text(strip=True)
    return ""


def extract_parcel_rows_pa(soup):
    target_table = None
    for table in soup.find_all("table"):
        header_cells = [th.get_text(strip=True) for th in table.find_all("th")]
        if "번호" in header_cells and "종별(지목)" in header_cells and "비고" in header_cells:
            target_table = table
            break
    if target_table is None:
        return []

    rows = []
    for tr in target_table.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 5:
            continue
        share_col_text = tds[3].get_text(separator=" ", strip=True)
        remark_text = tds[4].get_text(strip=True)
        if not share_col_text and not remark_text:
            continue
        rows.append((share_col_text, remark_text))
    return rows


def extract_parcel_areas_pa(soup):
    """공매 상세 '번호/종별(지목)/면적/지분/비고' 표에서 행마다 면적을 읽는다(v38, 2026-11-28).
    각 행: {"kind": 종별(예: '토지 > 대'), "area": 면적 칸의 첫 ㎡ 값, "total": 지분 칸의 '총면적 N㎡' 값}. 면적을 못 읽은 행은 건너뛴다."""
    target_table = None
    for table in soup.find_all("table"):
        header_cells = [th.get_text(strip=True) for th in table.find_all("th")]
        if "번호" in header_cells and "종별(지목)" in header_cells and "비고" in header_cells:
            target_table = table
            break
    if target_table is None:
        return []
    out = []
    for tr in target_table.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 5:
            continue
        area = _first_number(tds[2].get_text(separator=" ", strip=True))
        if area is None:
            continue
        m_total = re.search(r"총\s*면적\s*([\d,]+(?:\.\d+)?)\s*㎡", tds[3].get_text(separator=" ", strip=True))
        out.append({"kind": tds[1].get_text(separator=" ", strip=True), "area": area,
                    "total": float(m_total.group(1).replace(",", "")) if m_total else None})
    return out


def select_parcel_areas_pa(areas, n_parcels):
    """표 행 수가 필지(주소) 수와 같으면 그대로, 건물 행이 섞여 '토지' 행 수만 같으면 토지 행만 쓴다. 못 맞추면 None."""
    if n_parcels < 2:
        return None
    if len(areas) == n_parcels:
        return areas
    land = [a for a in areas if str(a.get("kind", "")).startswith("토지")]
    return land if len(land) == n_parcels else None


def allocate_parcel_values_pa(data, areas, n_parcels):
    """공매 다중 필지: 필지별 (면적, 감평가, 최저가). 공매 표에는 필지별 감정가가 없어 사건의 최저가·감평가를 면적 비율로 나눈다
    (그래서 단가=최저가/면적은 사건 평균 그대로이고 면적만 필지별로 정확해진다). 면적 합이 사건 면적과 1% 넘게 다르면 None."""
    sel = select_parcel_areas_pa(areas, n_parcels)
    if not sel:
        return None
    total_area = sum(a["area"] for a in sel)
    if total_area <= 0:
        return None
    case_area, case_min, case_apsl = data[5], data[8], data[9]
    if isinstance(case_area, (int, float)) and case_area and abs(total_area - case_area) / case_area > 0.01:
        return None

    def split(total):
        if not (isinstance(total, (int, float)) and total):
            return [total] * n_parcels
        parts, used = [], 0
        for i, a in enumerate(sel):
            v = int(total) - used if i == n_parcels - 1 else int(round(total * a["area"] / total_area))
            used += v
            parts.append(v)
        return parts

    mins, apsls = split(case_min), split(case_apsl)
    return [(a["area"], apsls[i], mins[i]) for i, a in enumerate(sel)]


def is_pa_share_parcel(share_col_text, remark_text=""):
    combined = f"{share_col_text or ''} {remark_text or ''}"
    return ("지분" in combined) or ("분의" in combined)


def extract_notes_from_detail_pa(soup):
    LABELS_TO_INCLUDE = ("이용현황", "기타")
    parts = []
    for tr in soup.select("table.ViewTbl tr"):
        th = tr.find("th")
        td = tr.find("td")
        if not th or not td:
            continue
        label = th.get_text(strip=True)
        if label in LABELS_TO_INCLUDE:
            text = td.get_text(separator="\n", strip=True)
            if text:
                parts.append(f"[{label}]\n{text}")
    return "\n\n".join(parts)


def extract_pa_pdf_url(soup):
    candidates = soup.select("a.btn-fileView[data-filelink]")
    link = None
    for c in candidates:
        if "토지등기" in c.get_text(strip=True):
            link = c
            break
    if link is None:
        for c in candidates:
            if "tp=I" in (c.get("data-filelink") or ""):
                link = c
                break
    if not link:
        return None
    filelink = (link.get("data-filelink") or "").strip()
    if not filelink:
        return None

    query_str = filelink.split("?", 1)[1] if "?" in filelink else ""
    qs = parse_qs(query_str)
    file_path_vals = qs.get("filePath")
    if file_path_vals and file_path_vals[0]:
        raw_path = unquote(file_path_vals[0])
        if not raw_path.startswith("/"):
            raw_path = "/" + raw_path
        return SITE_BASE + raw_path

    if filelink.startswith("http"):
        return filelink
    path = filelink if filelink.startswith("/") else "/pa/" + filelink
    return SITE_BASE + path


def build_pa_parcel_addresses(base_address, parcel_texts, category=None):
    addr = base_address or ""
    if category and addr.endswith(category):
        addr = addr[: -len(category)].strip()
    addr = re.sub(r"\s*외\s*\d+\s*필지\s*$", "", addr).strip()

    prefix = ""
    for p in parcel_texts:
        if p and addr.endswith(p):
            prefix = addr[: -len(p)].strip()
            break

    return [f"{prefix} {p}".strip() if prefix else p for p in parcel_texts]


def split_multi_parcel_address_pa(base_address, category=None):
    addr = (base_address or "").strip()
    if category and addr.endswith(category):
        addr = addr[: -len(category)].strip()
    if not addr:
        return []
    if "," not in addr:
        return [addr]

    parts = [p.strip() for p in addr.split(",") if p.strip()]
    if len(parts) < 2:
        return [addr]

    m = re.search(r"(산?\d+(?:-\d+)?)\s*$", parts[0])
    if not m:
        return [addr]

    prefix = parts[0][: m.start()].strip()
    first_parcel = m.group(1)
    result = [f"{prefix} {first_parcel}".strip() if prefix else first_parcel]
    for p in parts[1:]:
        if re.fullmatch(r"산?\d+(?:-\d+)?", p):
            result.append(f"{prefix} {p}".strip() if prefix else p)
        else:
            result.append(p)
    return result


def fetch_detail_info_pa(driver, tid, chk_no, tot_no):
    detail_url = f"{SITE_BASE}/pa/paView.php?cltrNo={tid}&chkNo={chk_no}&TotNo={tot_no}"
    parcel_texts = []
    parcel_areas = []
    notes_text = ""
    토지등기_요약 = ""
    지분여부 = ""
    original_handle = driver.current_window_handle
    detail_handle = None
    try:
        time.sleep(random.uniform(*DETAIL_PAGE_DELAY))
        detail_handle, html = open_detail_tab(driver, detail_url, tid=tid)
        if not detail_handle:
            return parcel_texts, notes_text, 토지등기_요약, 지분여부, parcel_areas
        print(f"  [{TYPE_B_LABEL}][tid={tid}] 상세페이지(브라우저 탭) 로드 완료, 길이 {len(html)}자")
        soup = BeautifulSoup(html, "html.parser")

        parcel_areas = extract_parcel_areas_pa(soup)
        parcel_rows = extract_parcel_rows_pa(soup)
        if parcel_rows:
            is_jibun = any(is_pa_share_parcel(share, remark) for share, remark in parcel_rows)
            parcel_texts = [
                remark for share, remark in parcel_rows
                if remark and not is_pa_share_parcel(share, remark)
            ]
        else:
            print(f"  [{TYPE_B_LABEL}][tid={tid}] 필지별 표를 찾지 못했습니다.")
            is_jibun = False
        지분여부 = "지분" if is_jibun else ""
        print(f"  [{TYPE_B_LABEL}][tid={tid}] 필지 {len(parcel_rows)}개, 지분여부={'지분' if is_jibun else '아님'}")

        notes_text = extract_notes_from_detail_pa(soup)

        if is_jibun:
            pdf_url = extract_pa_pdf_url(soup)
            if pdf_url:
                print(f"  [{TYPE_B_LABEL}][tid={tid}] 토지등기 PDF URL 확인: {pdf_url}")
                time.sleep(random.uniform(*PDF_DOWNLOAD_DELAY))
                pdf_bytes = fetch_pdf_bytes_via_browser(driver, pdf_url, tid=tid)
                if pdf_bytes:
                    print(f"  [{TYPE_B_LABEL}][tid={tid}] 토지등기 PDF 다운로드 완료 ({len(pdf_bytes)} bytes)")
                    토지등기_요약 = extract_registry_summary_from_pdf(pdf_bytes)
                    if not 토지등기_요약:
                        print(f"  [{TYPE_B_LABEL}][tid={tid}] 토지등기 PDF에서 텍스트를 추출하지 못했습니다.")
                else:
                    print(f"  [{TYPE_B_LABEL}][tid={tid}] 토지등기 PDF 다운로드 실패 (URL: {pdf_url})")
            else:
                print(f"  [{TYPE_B_LABEL}][tid={tid}] 지분 물건인데 토지등기 PDF 링크(data-filelink)를 찾지 못했습니다.")
    except Exception as e:
        print(f"[{TYPE_B_LABEL}][tid={tid}] 상세페이지 처리 중 오류: {e}")
    finally:
        close_detail_tab(driver, detail_handle, original_handle, tid=tid)

    return parcel_texts, notes_text, 토지등기_요약, 지분여부, parcel_areas


def fetch_detail_info(driver, session, tid, chk_no, tot_no, base_address):
    detail_url = f"{SITE_BASE}/ca/caView.php?tid={tid}&chkNo={chk_no}&TotNo={tot_no}"
    parcel_addresses = []
    parcel_details = []
    notes_text = ""
    토지등기_요약 = ""
    지분여부 = ""
    original_handle = driver.current_window_handle
    detail_handle = None
    try:
        time.sleep(random.uniform(*DETAIL_PAGE_DELAY))
        detail_handle, html = open_detail_tab(driver, detail_url, tid=tid)
        if not detail_handle:
            return parcel_addresses, notes_text, 토지등기_요약, 지분여부, parcel_details
        print(f"  [tid={tid}] 상세페이지(브라우저 탭) 로드 완료, 길이 {len(html)}자")
        soup = BeautifulSoup(html, "html.parser")

        parcel_texts = extract_parcel_texts(soup)
        if parcel_texts:
            parcel_addresses = [build_full_parcel_address(base_address, p) for p in parcel_texts]
            parcel_details = extract_parcel_details(soup)
        else:
            print(f"  [tid={tid}] '매각 물건 현황' 표에서 필지 정보를 찾지 못했습니다.")

        notes_text = extract_notes_from_detail(soup)
        if not notes_text:
            print(f"  [tid={tid}] '현황·위치·주변환경'/'참고사항' 텍스트를 찾지 못했습니다.")

        sale_object_type = extract_sale_object_type(soup)
        is_jibun = "지분" in sale_object_type
        지분여부 = "지분" if is_jibun else ""
        if sale_object_type:
            print(f"  [tid={tid}] 매각물건: {sale_object_type} -> 지분여부={'지분' if is_jibun else '아님'}")
        else:
            print(f"  [tid={tid}] 상세페이지에서 '매각물건' 항목을 찾지 못해 지분 여부를 판단하지 못했습니다.")

        if is_jibun:
            pdf_url = click_registry_pdf_link(driver, detail_handle, tid=tid)
            if pdf_url:
                time.sleep(random.uniform(*PDF_DOWNLOAD_DELAY))
                pdf_bytes = fetch_pdf_bytes_via_browser(driver, pdf_url, tid=tid)
                if pdf_bytes:
                    print(f"  [tid={tid}] 토지등기 PDF 다운로드 완료 ({len(pdf_bytes)} bytes)")
                    토지등기_요약 = extract_registry_summary_from_pdf(pdf_bytes)
                    if not 토지등기_요약:
                        print(f"  [tid={tid}] 토지등기 PDF 마지막 페이지에서 텍스트를 추출하지 못했습니다.")
                else:
                    print(f"  [tid={tid}] 토지등기 PDF 다운로드 실패 (URL: {pdf_url})")
            else:
                print(f"  [tid={tid}] 지분 물건인데 토지등기 PDF URL을 얻지 못했습니다.")

    except Exception as e:
        print(f"[tid={tid}] 상세페이지 처리 중 오류: {e}")
    finally:
        close_detail_tab(driver, detail_handle, original_handle, tid=tid)

    return parcel_addresses, notes_text, 토지등기_요약, 지분여부, parcel_details


def click_page_number(driver, target_page):
    buttons = driver.find_elements(By.CSS_SELECTOR, "#paging div.pageBtn")
    for b in buttons:
        if b.text.strip() == str(target_page):
            driver.execute_script("arguments[0].click();", b)
            return True
    return False


def click_next_block(driver):
    buttons = driver.find_elements(By.CSS_SELECTOR, "#paging div.pageBtn")
    for b in buttons:
        if b.text.strip() == "다음":
            driver.execute_script("arguments[0].click();", b)
            return True
    return False


def go_to_page(driver, target_page, prev_first_tid):
    moved = click_page_number(driver, target_page)
    if not moved:
        if not click_next_block(driver):
            return False
        time.sleep(random.uniform(*PAGE_CLICK_DELAY))
        moved = click_page_number(driver, target_page)
        if not moved:
            return False

    try:
        WebDriverWait(
            driver, 15, ignored_exceptions=(StaleElementReferenceException,)
        ).until(lambda d: get_first_tid(d) != prev_first_tid)
    except TimeoutException:
        print(f"경고: {target_page} 페이지로 이동 후 목록 변경을 확인하지 못했습니다.")
    return True


RESUME_TAB_ENV = os.environ.get("RESUME_TAB", "").strip()   # 이어받기: 'latest' 또는 'YYYYMMDD_Wxx_data'


def resolve_resume_tab(value, titles):
    """이어받을 예약 탭 이름. latest = 가장 최신 'YYYYMMDD_Wxx_data'. 해당 탭이 없으면 빈 문자열."""
    weeks = sorted(t for t in titles if WEEK_TAB_PATTERN.match(t))
    if value == "latest":
        return weeks[-1] if weeks else ""
    return value if value in weeks else ""


def main():
    collect_mode = prompt_collect_mode()
    apsl_amt_end_value = prompt_apsl_amt_end()
    login_id, login_pw = LOGIN_ID, LOGIN_PW

    existing_case_numbers = set()
    existing_rows = []

    # 예약(schedule) 실행인지 그 외(수동 실행 등)인지에 따라 완전히 다른 탭을 쓴다.
    # 예약 실행끼리는(type_a/type_b) 서로 같은 주의 같은 탭을 공유해서 누적되지만,
    # 사람이 직접 돌리는 실행은 그 탭을 절대 건드리지 않고 "실행일자" 전용 탭에
    # 따로 쌓는다 - 예약 실행이 아직 진행 중이거나 막 끝난 시점에 수동 실행을 해도,
    # 서로 다른 탭에 쓰기 때문에 한쪽이 다른 쪽을 덮어쓰는 사고 자체가 구조적으로
    # 발생할 수 없다(2026-08-28~29에 실제로 겪은, "나중에 끝난 실행이 시트 전체를
    # 자기 것으로 덮어써서 먼저 쌓인 데이터가 사라지는" 문제의 근본 해결책).
    is_scheduled_run = (TRIGGER_TYPE_ENV == "schedule")

    google_sh = None
    current_week_ws = None
    prev_week_label = None
    current_week_label = None
    run_start_remote_rows = None
    total_runs_so_far = None
    batch_ws = None
    batch_tab_name = None
    if GOOGLE_SHEETS_ENABLED:
        오늘_date = date.today()
        if is_scheduled_run:
            current_week_label = _week_tab_name(오늘_date)
            prev_week_label = _week_tab_name(오늘_date - timedelta(days=7))
            if RESUME_TAB_ENV:
                sh_for_resume = get_google_spreadsheet()
                if sh_for_resume is None:
                    raise SystemExit("이어받기: 구글 시트를 열지 못했습니다.")
                current_week_label = resolve_resume_tab(RESUME_TAB_ENV, [w.title for w in sh_for_resume.worksheets()])
                if not current_week_label:
                    raise SystemExit(f"이어받기: 대상 탭을 찾지 못했습니다({RESUME_TAB_ENV})")
                tab_day = datetime.strptime(current_week_label[:8], "%Y%m%d").date()
                prev_week_label = _week_tab_name(tab_day - timedelta(days=7))
            print(f"\n=== 구글 시트 탭(예약 실행 전용): {current_week_label} ===")
            print(f"이 탭에 이미 있는 사건번호는 상세페이지/PDF 요청 없이 건너뜁니다. "
                  f"지난주 탭({prev_week_label})과 비교해 매각완료로 추정되는 물건 수를 실행이 끝날 때 안내합니다.")
        else:
            current_week_label = _manual_tab_name(오늘_date)
            prev_week_label = _week_tab_name(오늘_date - timedelta(days=7))
            print(f"\n=== 구글 시트 탭(수동 실행 전용): {current_week_label} ===")
            print(f"수동 실행이라 예약 전용 탭과는 별도의 탭에 저장됩니다 - 예약 실행 데이터에는 "
                  f"전혀 영향을 주지 않습니다. 같은 날 다시 수동 실행하면 이 탭에 이어서 누적됩니다.")
        print(f"새 물건 {AUTOSAVE_EVERY_N_ITEMS}건마다 자동으로 중간 저장합니다.")
        if os.path.exists(GOOGLE_CREDENTIALS_PATH):
            print(f"서비스 계정 키 파일: {GOOGLE_CREDENTIALS_PATH} (이 실행 환경에서 찾음)")
        else:
            print(f"경고: 서비스 계정 키 파일을 찾지 못했습니다. GOOGLE_SA_KEY_JSON 시크릿이 "
                  f"올바르게 설정되어 있는지 확인하세요 - 구글 시트 저장이 건너뛰어지고 로컬 xlsx만 저장됩니다.")
        google_sh = get_google_spreadsheet()
        if google_sh is not None:
            current_week_ws = get_or_create_tab(google_sh, current_week_label)
            if current_week_ws is not None:
                ensure_header_row(current_week_ws)
                repair_shifted_data_columns(current_week_ws)
                merge_orphaned_batch_tabs(google_sh, current_week_ws, current_week_label)
                run_start_remote_rows = _get_remote_row_count(current_week_ws)
                total_runs_so_far = count_total_runs(google_sh)
                if total_runs_so_far is not None:
                    print(f"[실행이력] 지금까지 이 프로젝트에서 총 {total_runs_so_far}번 실행됐습니다 "
                          f"(이번 실행이 {total_runs_so_far + 1}번째).")
                if run_start_remote_rows is not None:
                    print(f"[검증] 이번 실행 시작 시점, 대상 탭('{current_week_label}')에는 "
                          f"이미 {run_start_remote_rows}행(헤더 포함)이 있습니다.")

            # 오래되어 방치된(이전에 실행이 중간에 죽어서 정리 못 한) 임시 배치
            # 탭들을 청소한다 - 지금 막 다른 실행이 만든 것은 12시간 미만이라
            # 건드리지 않으므로 안전하다.
            cleanup_orphaned_batch_tabs(google_sh)

            # 이번 실행 전용 임시 배치 탭을 만든다 - 실행 도중의 모든 중간 저장은
            # 공유 탭(current_week_ws)이 아니라 이 격리된 탭에만 이뤄지고, 실행이
            # 끝나고 검증까지 통과한 뒤에야 공유 탭에 딱 한 번 안전하게 반영된다.
            batch_tab_name = _batch_tab_name(current_week_label, 오늘)
            batch_ws = get_or_create_tab(google_sh, batch_tab_name)
            if batch_ws is not None:
                ensure_header_row(batch_ws)
                print(f"[구글시트] 이번 실행 전용 임시 배치 탭: {batch_tab_name} "
                      f"(실행 도중 중간 저장은 전부 여기에만 쌓이고, 완료 후 공유 탭에 합쳐집니다)")
                existing_case_numbers, existing_rows = load_existing_data_from_gsheet(current_week_ws)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "data"
    sheet.append(TEMPLATE_HEADERS)
    if FETCH_DETAIL_DOCS:
        sheet.cell(row=1, column=AC_COL, value="토지등기_요약(지분물건만, 임시)")

    # 로컬 엑셀 파일명은 실제 사용된 탭 이름 그대로 ".xlsx"만 붙인다(탭 이름이
    # current_week_label 하나로 이미 예약/수동 여부까지 반영되어 있으므로).
    # GOOGLE_SHEETS_ENABLED=False라 current_week_label이 없을 때는 실행일자
    # 기준 이름으로 대체한다(하위 호환).
    파일명 = f"{current_week_label or _manual_tab_name(date.today())}.xlsx"
    save_path = os.path.join(SAVE_DIR, 파일명)
    if os.path.exists(save_path):
        base, ext = os.path.splitext(save_path)
        save_path = f"{base}_A{ext}"

    if PNU_BACKFILL_EXISTING:
        prefetch_pnus(rv[PNU_ADDR_COL] for rv, _ac in existing_rows
                      if len(rv) > PNU_COL and not str(rv[PNU_COL] or "").strip())
    for row_values, ac_value in existing_rows:
        append_row_with_format(sheet, row_values, ac_value, dedupe=False)

    # (2026-10-10) 이미 저장된 물건을 건너뛰는 기준을 사건번호에서 물건(tid)으로 바꿨다. 한 사건번호에
    # 물건이 여러 개 걸린 경우가 많아(이번 주 6,931개 tid / 6,556개 사건번호) 사건번호로 건너뛰면 마감에
    # 걸려 일부만 저장된 뒤 이어서 돌릴 때(토요일 보충 수집) 같은 사건번호의 나머지 물건을 빠뜨린다.
    # tid는 목록 행에서 바로 읽을 수 있어서, 이미 저장된 물건은 행 내용을 추출하기 전에 곧바로 건너뛴다
    # (스캔 시간 단축). 기존 행에서 tid를 못 읽는 경우(상세페이지 URL 없음)만 사건번호로 판단한다.
    existing_tids_ca, existing_tids_pa = set(), set()
    existing_tid_case_ca, existing_tid_case_pa = {}, {}
    existing_case_numbers_notid = set()
    for row_values, _ac in existing_rows:
        _t = _tid_from_url(row_values[11]) if len(row_values) > 11 else ""
        _c = str(row_values[1] or "").strip() if len(row_values) > 1 else ""
        if not _t:
            if _c:
                existing_case_numbers_notid.add(_c)
        elif row_values[0] == TYPE_B_LABEL:
            existing_tids_pa.add(_t)
            existing_tid_case_pa[_t] = _c
        else:
            existing_tids_ca.add(_t)
            existing_tid_case_ca[_t] = _c

    if existing_rows:
        기존_출처 = f"이번 주 구글 시트 탭({current_week_label})" if GOOGLE_SHEETS_ENABLED else "이전 파일"
        print(f"{기존_출처}에서 기존 물건 {len(existing_rows)}행을 가져왔습니다 "
              f"(물건 {len(existing_tids_ca) + len(existing_tids_pa)}건, 사건번호 {len(existing_case_numbers)}종). "
              f"이미 저장된 물건(tid)은 상세페이지/PDF 요청 없이 건너뜁니다.")

    gsheet_sync_state = {"synced_rows": 1 + len(existing_rows)}

    print(f"\n검색 조건: 물건종류코드={CTGR_VALUE}, 매각기일={start_date_str}~{end_date_str}, "
          f"최저가상한={int(apsl_amt_end_value):,}원")
    if FETCH_DETAIL_DOCS and pdfplumber is None:
        print("경고: pdfplumber 모듈이 설치되어 있지 않아 PDF 텍스트 추출이 동작하지 않습니다.")
    print()

    driver = RestartableDriver(get_driver)
    seen_tids = set()
    # (2026-10-04) 재수집 회차가 바뀌어도 이미 처리한 tid는 기억한다. 예전에는 회차마다 초기화돼서
    # 재수집 때 이미 저장한 공매 물건을 처음부터 다시 저장했다(같은 물건이 2번씩 저장되던 원인).
    seen_tids_pa = set()
    doc_session = None
    total_new_count = 0
    total_skip_existing = 0

    scanned_case_numbers_ca = set()
    scanned_case_numbers_pa = set()
    ca_scan_complete = False
    pa_scan_complete = False
    ca_expected_total = None   # 사이트가 보여주는 type_a 검색 결과 총 건수
    pa_expected_total = 0      # type_b 자산구분 9개 카테고리 총 건수 합계
    pa_count_missing = False   # 카테고리 중 하나라도 총 건수를 못 읽었으면 True(합계 신뢰 불가)
    # (2026-10-04) 건수검증 기준: 스캔을 마친 직후 총 건수를 다시 읽어 시작 값과 비교한다(크롤링 중
    # 마감/취소된 물건이 있으면 시작 값보다 실제로 볼 수 있는 물건이 줄어들기 때문).
    ca_end_total = None
    ca_expected_effective = None
    pa_end_total = 0
    pa_end_missing = False
    pa_expected_effective = 0
    # (2026-10-24) 같은 물건이 두 자산구분 목록에 동시에 나오면 "자산구분별 총 건수의 합"이 고유 물건 수보다 커져서
    # 누락이 없어도 스캔 건수 부족으로 보인다. 자산구분별로 본 tid 를 기록해 겹친 개수를 기대 건수에서 뺀다.
    pa_tid_categories = {}      # tid -> 그 tid 가 나타난 자산구분 이름 집합
    pa_expected_unique = 0      # 비교 기준(pa_expected_effective)에서 자산구분 간 중복을 뺀 값
    ca_recollect_attempt = 0
    pa_recollect_attempt = 0
    deadline_hit = False
    fatal_note = ""   # 수집 도중 처리하지 못한 예외(있으면 로그에 원인을 남기고 실행을 실패로 표시한다)

    try:
        open_list_page(driver, BASE_URL, "start")
        time.sleep(1)

        if FETCH_DETAIL_DOCS:
            login(driver, login_id, login_pw)
            time.sleep(1)

        try:
            ca_recollect_attempt = 0
            while collect_mode in ("type_a", "both"):
                ca_recollect_attempt += 1
                open_list_page(driver, BASE_URL, f"a{ca_recollect_attempt}")
                time.sleep(1)
                share_tids_ca = set()
                if FETCH_DETAIL_DOCS:
                    print("\n[사전조회] '지분입찰 물건' 필터로 지분 물건 Tid만 먼저 수집합니다 (팝업 없음)...")
                    share_tids_ca = collect_share_tids(driver, apsl_amt_end_value)

                apply_filters(driver, apsl_amt_end_value)
                wait_for_list(driver)
                ca_expected_total = get_total_count(driver)
                if ca_expected_total is not None:
                    print(f"[검증] 사이트 기준 {TYPE_A_LABEL} 검색 결과 총 {ca_expected_total:,}건 확인 "
                          f"(크롤링 완료 후 실제 수집/저장 건수와 비교합니다).")
                set_page_size(driver)
                wait_for_list(driver)

                if FETCH_DETAIL_DOCS:
                    doc_session = build_requests_session(driver)

                page_num = 1
                page_stale_retry = 0
                while page_num <= MAX_PAGES:
                    print(f"현재 {page_num} 페이지 데이터 추출 중...")
                    wait_for_list(driver)
                    time.sleep(0.5)
                    rows = get_rows(driver)

                    if not rows:
                        print("검색 결과가 없습니다. 종료합니다.")
                        break

                    prev_first_tid = rows[0].get_attribute("data-tid")
                    tot_no = len(rows)
                    page_extracted_count = 0
                    page_stale_count = 0
                    page_seen_count = 0   # 이미 처리한 물건(재훑기·같은 페이지 다시 읽기에서 건너뛴 것) - '데이터 없음'으로 오판하지 않기 위해 센다
                    for chk_no, row in enumerate(rows, start=1):
                        check_run_deadline()
                        tid = None
                        cur_case = ""
                        try:
                            tid = row.get_attribute("data-tid")
                            if tid in seen_tids:
                                page_seen_count += 1
                                continue
                            seen_tids.add(tid)
                            if len(seen_tids) % PROGRESS_EVERY == 0:
                                progress_log(TYPE_A_LABEL, page_num, len(seen_tids), ca_expected_total)
                            if tid in existing_tids_ca:
                                # 이미 저장된 물건: 행 내용을 추출하지 않고 바로 건너뛴다(처리한 물건으로는 센다)
                                total_skip_existing += 1
                                page_extracted_count += 1
                                _c = existing_tid_case_ca.get(tid, "")
                                if _c:
                                    scanned_case_numbers_ca.add(_c)
                                continue
                            data = extract_row(row, tid, chk_no=chk_no, tot_no=tot_no)
                            if not data:
                                seen_tids.discard(tid)
                                note_item_failure("A", TYPE_A_LABEL, tid, "", "추출실패", "extract_row가 데이터를 반환하지 않음")
                                continue
                            page_extracted_count += 1

                            사건번호_key = (data[1] or "").strip()
                            cur_case = 사건번호_key
                            if 사건번호_key:
                                scanned_case_numbers_ca.add(사건번호_key)
                            if 사건번호_key and 사건번호_key in existing_case_numbers_notid:
                                total_skip_existing += 1
                                continue

                            base_address = data[2]

                            needs_detail = (tid in share_tids_ca) or is_multi_parcel(base_address)

                            parcel_addrs, 등기요약, parcel_details = [], "", []
                            if FETCH_DETAIL_DOCS and needs_detail and doc_session is not None:
                                parcel_addrs, notes_text, 등기요약, 지분여부_상세, parcel_details = fetch_detail_info(
                                    driver, doc_session, tid, chk_no, tot_no, base_address
                                )
                                if 지분여부_상세:
                                    data[13] = 지분여부_상세
                                elif tid in share_tids_ca:
                                    data[13] = "지분"
                                if notes_text:
                                    if data[3] and data[3] != "-":
                                        data[3] = f"{data[3]}\n\n{notes_text}"
                                    else:
                                        data[3] = notes_text
                            else:
                                if tid in share_tids_ca:
                                    data[13] = "지분"
                                data[14] = base_address

                            note_parcel_shortfall("A", TYPE_A_LABEL, tid, 사건번호_key, base_address, parcel_addrs)
                            total_new_count += 1
                            if len(parcel_addrs) >= 2:
                                # 2026-11-28: 필지별 면적·감평가·최저가(비례)를 넣는다. 못 맞추면 예전처럼 사건 값을 복사한다
                                parcel_values = allocate_parcel_values(data, parcel_details, len(parcel_addrs))
                                if parcel_values is None:
                                    print(f"  [tid={tid}] 필지별 면적·감정가를 표에서 맞추지 못해 사건 값을 그대로 씁니다")
                                for parcel_idx, addr in enumerate(parcel_addrs):
                                    row_data = list(data)
                                    row_data[14] = addr
                                    if parcel_values is not None:
                                        row_data[5], row_data[9], row_data[8] = parcel_values[parcel_idx]
                                    log_row(row_data)
                                    append_row_with_format(sheet, row_data, 등기요약)
                            else:
                                if parcel_addrs:
                                    data[14] = parcel_addrs[0]
                                log_row(data)
                                append_row_with_format(sheet, data, 등기요약)

                            maybe_autosave(sheet, batch_ws, save_path, total_new_count, gsheet_sync_state)
                        except StaleElementReferenceException:
                            # (2026-09-13 수정) 예전에는 이 예외를 그대로 다시 던져서
                            # (raise) 페이지 루프/재시도 루프/main() 전체를 통째로
                            # 중단시켰다 - 실제로 물건 1건만 처리한 채로 전체 실행이
                            # 끝나버리는 사고가 있었다. 물건 하나 처리 중 DOM 요소
                            # 참조가 끊긴 것은 페이지가 그 사이 살짝 갱신됐다는 뜻일
                            # 뿐이라, 다른 오류들과 마찬가지로 "이 물건만 건너뛰고
                            # 계속 진행"하는 편이 훨씬 안전하다 - 이미 있는 재시도
                            # 루프(스캔 건수 부족 시 재수집)가 놓친 물건을 나중에
                            # 다시 채워준다.
                            seen_tids.discard(tid)
                            note_item_failure("A", TYPE_A_LABEL, tid, cur_case, "stale", "")
                            print(f"[tid={tid}] 페이지 요소 참조가 끊겨 이 물건을 건너뜁니다.")
                            page_stale_count += 1
                            continue
                        except Exception as e:
                            seen_tids.discard(tid)
                            note_item_failure("A", TYPE_A_LABEL, tid, cur_case, "예외", f"{type(e).__name__}: {e}")
                            print(f"[tid={tid}] 이 물건 처리 중 오류가 발생해 건너뜁니다: {e}")
                            continue

                    # (2026-09-30) 행이 있었는데(tot_no>0) 전부 stale로 실패한 경우는 "마지막
                    # 페이지"가 아니라 일시적 오류일 가능성이 높다 - 같은 페이지를 다시 읽는다
                    # (페이지를 넘기지 않음). 진짜로 데이터가 없는 마지막 페이지는 위에서 이미
                    # `if not rows` 로 걸러진다.
                    # (2026-11-30) 전부가 아니라 일부만 stale 이어도 그 페이지를 다시 읽는다. 이미 처리한 물건은 건너뛰고 놓친 것만 채운다.
                    # 예전에는 전부 실패한 페이지만 다시 읽어서, 81건이 stale 로 빠진 페이지(W48 41쪽)는 그대로 넘어가 물건이 통째로 누락됐다.
                    if stale_page_needs_retry(page_stale_count, page_stale_retry):
                        page_stale_retry += 1
                        stat_inc("page_retry")
                        print(f"[재시도] {page_num} 페이지에서 {page_stale_count}건이 일시적 오류(stale)로 추출 실패해 "
                              f"같은 페이지를 다시 읽습니다 ({page_stale_retry}/{PAGE_STALE_RETRY_LIMIT}회차)...")
                        time.sleep(1.5)
                        continue
                    page_stale_retry = 0

                    # (2026-11-30) 이미 처리한 물건뿐인 페이지(재훑기)는 끝이 아니다. 예전에는 '추출된 데이터가 없다'며 2쪽에서 재훑기가 끝나
                    # 놓친 물건을 한 건도 못 채웠다(W48: 8,958건 중 8,824건에서 멈춤).
                    if page_has_no_data(page_extracted_count, page_seen_count, page_num):
                        if page_stale_count >= tot_no > 0:
                            # 전부 stale로 실패(재시도 한도 초과)한 페이지는 끝이 아니므로 다음 페이지로 진행한다
                            print(f"[경고] {page_num} 페이지 전체가 stale로 실패했지만 끝이 아니므로 다음 페이지로 넘어갑니다.")
                        else:
                            print("이 페이지에서 추출된 데이터가 없어 종료합니다.")
                            break

                    next_page = page_num + 1
                    if not go_to_page(driver, next_page, prev_first_tid):
                        print("마지막 페이지에 도달했습니다.")
                        break
                    page_num = next_page

                ca_scan_complete = True
                ca_end_total = read_end_total(driver)
                ca_expected_effective = effective_expected(ca_expected_total, ca_end_total, TYPE_A_LABEL)
                if ca_expected_total is not None:
                    print(f"[검증] {TYPE_A_LABEL} 사이트 총 건수: 시작 {ca_expected_total:,} / 끝 "
                          f"{format(ca_end_total, ',') if ca_end_total is not None else '확인불가'} "
                          f"-> 비교 기준 {ca_expected_effective:,}건 (처리한 물건 {len(seen_tids):,}건)")
                if ca_expected_total is None or len(seen_tids) >= ca_expected_effective:
                    break
                if ca_recollect_attempt >= MAX_RECOLLECT_ATTEMPTS:
                    print(f"[검증] ⚠️ {TYPE_A_LABEL} 재시도 한도({MAX_RECOLLECT_ATTEMPTS}회)에 도달해 "
                          f"더 이상 재시도하지 않고 지금까지 수집된 내용으로 진행합니다.")
                    break
                print(f"\n[검증] {TYPE_A_LABEL} 스캔 건수({len(seen_tids):,})가 사이트 총 "
                      f"건수({ca_expected_effective:,})보다 적어, 놓친 물건을 찾기 위해 목록을 처음부터 "
                      f"다시 훑습니다 ({ca_recollect_attempt}/{MAX_RECOLLECT_ATTEMPTS}회차 재시도)...")
        except Exception as e:  # noqa: BLE001  경매가 실패해도 공매는 이어서 수집한다
            if collect_mode != "both":
                raise
            fatal_note = f"{TYPE_A_LABEL} 수집 중 예외 {type(e).__name__}: {str(e)[:200]}"
            print("\n[오류] " + fatal_note)
            print(traceback.format_exc())
            dump_page_diag(driver, "ca_fatal")
            driver.restart()

        pa_recollect_attempt = 0
        while collect_mode in ("type_b", "both"):
            pa_recollect_attempt += 1
            pa_expected_total = 0
            pa_count_missing = False
            pa_end_total = 0
            pa_end_missing = False
            pa_expected_effective = 0
            if collect_mode == "both":
                print(f"\n{TYPE_A_LABEL} 물건 수집 완료 (총 {sheet.max_row - 1}행). {TYPE_B_LABEL} 물건 수집을 시작합니다...")
            else:
                print(f"\n{TYPE_B_LABEL} 물건 수집을 시작합니다...")
            pa_list_ok = True
            try:
                open_list_page(driver, PA_BASE_URL, "b")
                time.sleep(1)
            except Exception as e:
                print(f"{TYPE_B_LABEL} 목록 페이지 접속 실패: {e} - {TYPE_B_LABEL} 수집을 건너뜁니다.")
                pa_list_ok = False

            pa_all_categories_ok = True
            if pa_list_ok:
                for prptdvsn_value, prptdvsn_label in PA_PRPTDVSN_VALUES:
                    try:
                        print(f"\n[{TYPE_B_LABEL}] 자산구분 '{prptdvsn_label}' 검색 시작...")
                        apply_filters_pa(driver, apsl_amt_end_value, prptdvsn_value)
                        wait_for_list(driver)
                        category_total = get_total_count(driver)
                        cat_seen_tids = set()   # 이 자산구분 목록에서 이번 회차에 본 tid(이미 처리한 것 포함)
                        if category_total is not None:
                            pa_expected_total += category_total
                            print(f"[검증] 사이트 기준 [{TYPE_B_LABEL}/{prptdvsn_label}] 총 "
                                  f"{category_total:,}건 확인 (누적 {pa_expected_total:,}건).")
                        else:
                            pa_count_missing = True
                        set_page_size(driver)
                        wait_for_list(driver)

                        pa_page_num = 1
                        pa_page_stale_retry = 0
                        while pa_page_num <= MAX_PAGES:
                            print(f"[{TYPE_B_LABEL}/{prptdvsn_label}] 현재 {pa_page_num} 페이지 데이터 추출 중...")
                            wait_for_list(driver)
                            time.sleep(0.5)
                            rows = get_rows(driver)

                            if not rows:
                                print(f"[{TYPE_B_LABEL}/{prptdvsn_label}] 검색 결과가 없습니다.")
                                break

                            prev_first_tid_pa = rows[0].get_attribute("data-tid")
                            tot_no = len(rows)
                            page_extracted_count = 0
                            page_stale_count = 0
                            page_seen_count = 0
                            for chk_no, row in enumerate(rows, start=1):
                                check_run_deadline()
                                tid = None
                                cur_case = ""
                                try:
                                    tid = row.get_attribute("data-tid")
                                    if tid:
                                        cat_seen_tids.add(tid)
                                        pa_tid_categories.setdefault(tid, set()).add(prptdvsn_label)
                                    if tid in seen_tids_pa:
                                        page_seen_count += 1
                                        continue
                                    seen_tids_pa.add(tid)
                                    if len(seen_tids_pa) % PROGRESS_EVERY == 0:
                                        progress_log(f"{TYPE_B_LABEL}/{prptdvsn_label}", pa_page_num,
                                                     len(seen_tids_pa), pa_expected_total)
                                    if tid in existing_tids_pa:
                                        total_skip_existing += 1
                                        page_extracted_count += 1
                                        _c = existing_tid_case_pa.get(tid, "")
                                        if _c:
                                            scanned_case_numbers_pa.add(_c)
                                        continue
                                    data = extract_row_pa(row, tid, chk_no=chk_no, tot_no=tot_no)
                                    if not data:
                                        seen_tids_pa.discard(tid)
                                        note_item_failure("B", TYPE_B_LABEL, tid, "", "추출실패",
                                                          f"[{prptdvsn_label}] extract_row_pa가 데이터를 반환하지 않음")
                                        continue
                                    page_extracted_count += 1

                                    사건번호_key = (data[1] or "").strip()
                                    cur_case = 사건번호_key
                                    if 사건번호_key:
                                        scanned_case_numbers_pa.add(사건번호_key)
                                    if 사건번호_key and 사건번호_key in existing_case_numbers_notid:
                                        total_skip_existing += 1
                                        continue

                                    base_address = data[2]
                                    needs_detail_pa = (data[13] == "지분")

                                    parcel_addrs = split_multi_parcel_address_pa(
                                        base_address, category=data[4]
                                    )
                                    등기요약 = ""
                                    parcel_areas_pa = []
                                    if FETCH_DETAIL_DOCS and not needs_detail_pa and len(parcel_addrs) >= 2:
                                        # 2026-11-28: 지분이 아니어도 필지가 둘 이상이면 상세 표에서 필지별 면적을 읽는다(주소·참고사항·지분여부는 예전 그대로)
                                        _, _, _, _, parcel_areas_pa = fetch_detail_info_pa(driver, tid, chk_no, tot_no)

                                    if FETCH_DETAIL_DOCS and needs_detail_pa:
                                        parcel_texts_raw, notes_text, 등기요약, 지분여부_상세, parcel_areas_pa = \
                                            fetch_detail_info_pa(driver, tid, chk_no, tot_no)
                                        table_addrs = build_pa_parcel_addresses(
                                            base_address, parcel_texts_raw, category=data[4]
                                        ) if parcel_texts_raw else []
                                        if len(table_addrs) >= 2:
                                            parcel_addrs = table_addrs
                                        elif table_addrs:
                                            parcel_addrs = table_addrs
                                        if 지분여부_상세:
                                            data[13] = 지분여부_상세
                                        if notes_text:
                                            if data[3] and data[3] != "-":
                                                data[3] = f"{data[3]}\n\n{notes_text}"
                                            else:
                                                data[3] = notes_text

                                    note_parcel_shortfall("B", TYPE_B_LABEL, tid, 사건번호_key, base_address, parcel_addrs)
                                    total_new_count += 1
                                    if len(parcel_addrs) >= 2:
                                        parcel_values = allocate_parcel_values_pa(data, parcel_areas_pa, len(parcel_addrs))
                                        if parcel_values is None:
                                            print(f"  [tid={tid}] 필지별 면적을 표에서 맞추지 못해 사건 값을 그대로 씁니다")
                                        for parcel_idx, addr in enumerate(parcel_addrs):
                                            row_data = list(data)
                                            row_data[14] = addr
                                            if parcel_values is not None:
                                                row_data[5], row_data[9], row_data[8] = parcel_values[parcel_idx]
                                            log_row(row_data)
                                            append_row_with_format(sheet, row_data, 등기요약)
                                    else:
                                        if parcel_addrs:
                                            data[14] = parcel_addrs[0]
                                        log_row(data)
                                        append_row_with_format(sheet, data, 등기요약)

                                    maybe_autosave(sheet, batch_ws, save_path, total_new_count, gsheet_sync_state)
                                except StaleElementReferenceException:
                                    seen_tids_pa.discard(tid)
                                    note_item_failure("B", TYPE_B_LABEL, tid, cur_case, "stale", f"[{prptdvsn_label}]")
                                    print(f"[{TYPE_B_LABEL}/{prptdvsn_label}][tid={tid}] 페이지 요소 참조가 "
                                          f"끊겨 이 물건을 건너뜁니다.")
                                    page_stale_count += 1
                                    continue
                                except Exception as e:
                                    seen_tids_pa.discard(tid)
                                    note_item_failure("B", TYPE_B_LABEL, tid, cur_case, "예외",
                                                      f"[{prptdvsn_label}] {type(e).__name__}: {e}")
                                    print(f"[{TYPE_B_LABEL}/{prptdvsn_label}][tid={tid}] 이 물건 처리 중 오류가 발생해 건너뜁니다: {e}")
                                    continue

                            if stale_page_needs_retry(page_stale_count, pa_page_stale_retry):
                                pa_page_stale_retry += 1
                                stat_inc("page_retry")
                                print(f"[재시도][{TYPE_B_LABEL}/{prptdvsn_label}] {pa_page_num} 페이지에서 {page_stale_count}건이 "
                                      f"일시적 오류(stale)로 추출 실패해 같은 페이지를 다시 읽습니다 "
                                      f"({pa_page_stale_retry}/{PAGE_STALE_RETRY_LIMIT}회차)...")
                                time.sleep(1.5)
                                continue
                            pa_page_stale_retry = 0

                            if page_has_no_data(page_extracted_count, page_seen_count, pa_page_num):
                                if page_stale_count >= tot_no > 0:
                                    # 전부 stale로 실패(재시도 한도 초과)한 페이지는 끝이 아니므로 다음 페이지로 진행한다
                                    print(f"[경고][{TYPE_B_LABEL}/{prptdvsn_label}] {pa_page_num} 페이지 전체가 stale로 "
                                          f"실패했지만 끝이 아니므로 다음 페이지로 넘어갑니다.")
                                else:
                                    print(f"[{TYPE_B_LABEL}/{prptdvsn_label}] 이 페이지에서 추출된 데이터가 없어 이 카테고리 수집을 종료합니다.")
                                    break

                            next_page_pa = pa_page_num + 1
                            if not go_to_page(driver, next_page_pa, prev_first_tid_pa):
                                print(f"[{TYPE_B_LABEL}/{prptdvsn_label}] 마지막 페이지에 도달했습니다.")
                                break
                            pa_page_num = next_page_pa

                        cat_end_total = read_end_total(driver)
                        if cat_end_total is None:
                            pa_end_missing = True
                        else:
                            pa_end_total += cat_end_total
                        # 자산구분별 집계 로그: 어느 구분에서 건수가 어긋나는지 바로 보인다
                        if category_total is not None:
                            _diff = category_total - len(cat_seen_tids)
                            print(f"[집계/{TYPE_B_LABEL}/{prptdvsn_label}] 사이트 {category_total:,}건 / 이번 회차에 본 물건 "
                                  f"{len(cat_seen_tids):,}건" + (f" (차이 {_diff:+,}건)" if _diff else ""))

                    except Exception as e:
                        print(f"[{TYPE_B_LABEL}/{prptdvsn_label}] 이 카테고리 처리 중 오류가 발생해 건너뜁니다: {e}")
                        pa_all_categories_ok = False
                        pa_count_missing = True
                        continue

                print(f"\n{TYPE_B_LABEL} 물건 수집 완료 (전체 저장된 행 {sheet.max_row - 1}행).")
                if pa_expected_total > 0 and not pa_count_missing:
                    pa_expected_effective = effective_expected(
                        pa_expected_total, None if pa_end_missing else pa_end_total, TYPE_B_LABEL)
                    print(f"[검증] {TYPE_B_LABEL} 사이트 총 건수(자산구분 합): 시작 {pa_expected_total:,} / 끝 "
                          f"{format(pa_end_total, ',') if not pa_end_missing else '확인불가'} "
                          f"-> 비교 기준 {pa_expected_effective:,}건 (처리한 물건 {len(seen_tids_pa):,}건)")
                else:
                    pa_expected_effective = pa_expected_total

                pa_cross_dup = sum(len(c) - 1 for c in pa_tid_categories.values() if len(c) > 1)
                pa_expected_unique = max(0, pa_expected_effective - pa_cross_dup)
                if pa_cross_dup:
                    print(f"[검증] {TYPE_B_LABEL} 두 자산구분 이상에 동시에 나온 물건 {pa_cross_dup}건 - 자산구분별 건수의 합에서 "
                          f"중복을 빼 고유 물건 기준 {pa_expected_unique:,}건으로 비교합니다.")

                if pa_all_categories_ok:
                    pa_scan_complete = True

            if pa_expected_total <= 0 or pa_count_missing or \
                    len(seen_tids_pa) >= pa_expected_unique:
                break
            if pa_recollect_attempt >= MAX_RECOLLECT_ATTEMPTS:
                print(f"[검증] ⚠️ {TYPE_B_LABEL} 재시도 한도({MAX_RECOLLECT_ATTEMPTS}회)에 도달해 "
                      f"더 이상 재시도하지 않고 지금까지 수집된 내용으로 진행합니다.")
                break
            print(f"\n[검증] {TYPE_B_LABEL} 스캔 건수({len(seen_tids_pa):,})가 사이트 총 "
                  f"건수({pa_expected_unique:,})보다 적어, 놓친 물건을 찾기 위해 목록을 처음부터 "
                  f"다시 훑습니다 ({pa_recollect_attempt}/{MAX_RECOLLECT_ATTEMPTS}회차 재시도)...")

    except KeyboardInterrupt:
        print("사용자가 실행을 중지했습니다.")
    except RunDeadlineReached:
        deadline_hit = True
        print(f"\n[마감] 실행 시간이 {RUN_DEADLINE_MINUTES:g}분에 도달해 수집을 여기서 멈추고, "
              f"지금까지 모은 데이터를 공유 탭에 병합합니다.")
    except StaleElementReferenceException:
        print("페이지 갱신 중 요소 참조가 끊겼습니다. 지금까지 수집된 데이터로 저장합니다.")
    except Exception as e:  # noqa: BLE001
        # 2026-11-27: 예외를 잡지 않아 finally 의 sys.exit(1) 에 가려져 원인이 로그에 없었다. 원인과 화면 상태를 남기고 아래에서 실패로 표시한다.
        fatal_note = f"수집 중 예외 {type(e).__name__}: {str(e)[:200]}"
        print("\n[오류] " + fatal_note)
        print(traceback.format_exc())
        dump_page_diag(driver, "fatal")
    finally:
        # --- 건수 검증: 사이트가 보여준 총 건수 vs 실제로 스캔/저장된 건수 비교 ---
        # (2026-09-12 추가) "크롤링이 끝나면 실제 저장된 행 수가 사이트가 보여준
        # 전체 검색 건수보다 최소한 같거나 많아야 한다"는 사용자 요청을 그대로
        # 코드화했다. 한 물건이 "외 N필지"처럼 여러 필지로 나뉘면 여러 행으로
        # 기록되므로, 정상적으로 전부 수집됐다면 행 수는 항상 물건 수 이상이어야
        # 한다. 여기서는 두 단계로 나눠서 확인한다:
        #   1) "스캔한 고유 물건 수"가 사이트의 총 건수와 정확히 같은지 - 페이지를
        #      끝까지 빠짐없이 넘겼는지에 대한 가장 직접적인 확인.
        #   2) "최종 저장된 행 수"가 사이트의 총 건수 이상인지 - 1번이 참이면
        #      구조상 항상 참이어야 하지만(필지 분할은 행을 늘리기만 함), 혹시
        #      모를 상황(저장 단계 문제 등)까지 이중으로 잡아내기 위해 별도로도
        #      확인한다.
        # 카테고리/페이지를 끝까지 못 돈 경우(ca_scan_complete/pa_scan_complete가
        # False)는 애초에 사이트 총 건수와 비교할 수 없으므로(아직 다 안 봤으니까)
        # 그 종류는 비교 자체를 건너뛴다.
        count_check_notes = []
        count_warn_notes = []   # 허용 범위 이내의 차이(실패로 보지 않음)
        count_check_ok = True

        def _count_rows_by_type(local_sheet, type_label):
            cnt = 0
            for row in local_sheet.iter_rows(min_row=2, values_only=True):
                if row and row[0] == type_label:
                    cnt += 1
            return cnt

        if ca_scan_complete and ca_expected_total is not None:
            # (2026-10-04) 사이트 총 건수는 tid(물건) 단위다. 한 사건번호에 물건이 여러 개 걸린 경우가
            # 많아(실제 7,482건 중 사건번호 7,079개) 사건번호 개수와 비교하면 누락이 없어도 "스캔
            # 건수 부족"으로 오판해 실행이 실패 처리됐다. 그래서 처리한 tid 개수로 비교한다.
            # 비교 기준은 시작/끝 시점 총 건수 중 작은 쪽이다(effective_expected 참고).
            ca_expected_check = ca_expected_effective if ca_expected_effective is not None else ca_expected_total
            ca_unique_scanned = len(seen_tids)
            ca_rows_final = _count_rows_by_type(sheet, TYPE_A_LABEL)
            ca_unresolved = len(FAILED_TIDS["A"] - seen_tids)
            print(f"\n[건수검증/{TYPE_A_LABEL}] 사이트 총 건수: 시작 {ca_expected_total:,} / 끝 "
                  f"{format(ca_end_total, ',') if ca_end_total is not None else '확인불가'} "
                  f"(비교 기준 {ca_expected_check:,}) / 실제 스캔한 물건(tid) 수: {ca_unique_scanned:,} / "
                  f"최종 저장된 행 수: {ca_rows_final:,} / 추출 실패 후 미해결 tid: {ca_unresolved:,}건")
            _fails, _warns = judge_count_shortfall(
                TYPE_A_LABEL, ca_expected_check, ca_unique_scanned, ca_unresolved, ca_rows_final)
            if _fails:
                count_check_ok = False
                count_check_notes.extend(_fails)
            count_warn_notes.extend(_warns)

        if pa_scan_complete and not pa_count_missing and pa_expected_total > 0:
            pa_expected_check = pa_expected_unique if pa_expected_unique > 0 else (
                pa_expected_effective if pa_expected_effective > 0 else pa_expected_total)
            pa_unique_scanned = len(seen_tids_pa)
            pa_rows_final = _count_rows_by_type(sheet, TYPE_B_LABEL)
            pa_unresolved = len(FAILED_TIDS["B"] - seen_tids_pa)
            print(f"[건수검증/{TYPE_B_LABEL}] 사이트 총 건수(9개 자산구분 합): 시작 {pa_expected_total:,} / 끝 "
                  f"{format(pa_end_total, ',') if not pa_end_missing else '확인불가'} "
                  f"(비교 기준 {pa_expected_check:,}) / 실제 스캔한 물건(tid) 수: {pa_unique_scanned:,} / "
                  f"최종 저장된 행 수: {pa_rows_final:,} / 추출 실패 후 미해결 tid: {pa_unresolved:,}건")
            _fails, _warns = judge_count_shortfall(
                TYPE_B_LABEL, pa_expected_check, pa_unique_scanned, pa_unresolved, pa_rows_final)
            if _fails:
                count_check_ok = False
                count_check_notes.extend(_fails)
            count_warn_notes.extend(_warns)

        if count_warn_notes:
            print("[건수검증] ℹ️ 허용 범위 안의 차이(정상 처리): " + " / ".join(count_warn_notes))
        if count_check_notes:
            print("[건수검증] ⚠️ 문제 발견: " + " / ".join(count_check_notes))
        elif count_warn_notes:
            print("[건수검증] ✅ 허용 범위 안의 차이만 있어 정상으로 봅니다.")
        elif ca_expected_total is not None or (pa_expected_total > 0 and not pa_count_missing):
            print("[건수검증] ✅ 사이트 총 건수와 비교했을 때 누락 없이 정상적으로 수집됐습니다.")

        # --- 수집 미완료 판정 (2026-10-10) ---
        # 마감 시각 도달/예외/중단으로 스캔이 끝까지 가지 못하면 위 건수검증은 "비교 대상이 아님"으로
        # 건너뛴다. 그러면 일부만 수집됐는데도 검증결과가 OK로 남아(실제: 경매 7,647건 중 6,931건)
        # 실행이 성공으로 표시되던 문제가 있었다. 미완료는 검증결과에 명시하고 실패로 표시한다.
        incomplete_notes = []
        if collect_mode in ("type_a", "both") and not ca_scan_complete:
            incomplete_notes.append(
                f"{TYPE_A_LABEL} 수집 미완료(처리 {len(seen_tids):,}"
                + (f" / 시작 {ca_expected_total:,}" if ca_expected_total else "") + ")")
        if collect_mode in ("type_b", "both") and not pa_scan_complete:
            incomplete_notes.append(
                f"{TYPE_B_LABEL} 수집 미완료(처리 {len(seen_tids_pa):,}"
                + (f" / 시작 {pa_expected_total:,}" if pa_expected_total > 0 else "") + ")")
        if incomplete_notes and deadline_hit:
            incomplete_notes.insert(0, f"마감 {RUN_DEADLINE_MINUTES:g}분 도달")
        if fatal_note:
            incomplete_notes.insert(0, fatal_note)

        # --- 추출 결과 건강검진 (2026-11-23): 정상일 때 거의 다 채워지는 열이 비었는지 ---
        health_notes = judge_column_health("A") + judge_column_health("B")
        if health_notes:
            print("[컬럼점검] ⚠️ 비정상으로 빈 열 발견: " + " / ".join(health_notes))
            for _hn in health_notes:
                record_issue("A" if _hn.startswith(TYPE_A_LABEL) else "B", "컬럼점검", "", "", "컬럼이상", _hn)
        else:
            print("[컬럼점검] ✅ 주요 열이 모두 정상 비율로 채워졌습니다.")

        # --- 진단 통계 / 문제 물건 목록 만들기 (실패해도 크롤링 결과 저장에는 영향 없음) ---
        run_diag = {}
        issues_final = []
        try:
            _pa_ok = pa_expected_total > 0 and not pa_count_missing
            run_diag = build_run_diag(
                seen_tids, seen_tids_pa,
                ca_expected_total, ca_end_total,
                pa_expected_total if _pa_ok else None,
                pa_end_total if (_pa_ok and not pa_end_missing) else None,
                max(0, ca_recollect_attempt - 1), max(0, pa_recollect_attempt - 1), deadline_hit)
            issues_final = finalize_issues(seen_tids, seen_tids_pa)
        except Exception as e:
            print(f"[진단로그] 진단 통계 계산 실패(치명적이지 않음): {e}")

        verification_result = ""  # GOOGLE_SHEETS_ENABLED가 False인 경우에도 아래에서 안전하게 참조 가능하도록 기본값 설정
        merge_result = ""         # 시트 합치기 자체의 결과(건수검증 문구가 붙기 전). 임시 탭 정리와 실행 실패 판정에 쓴다
        if GOOGLE_SHEETS_ENABLED and current_week_ws is not None:
            sync_ok, remote_before_final, remote_after_final = sync_to_google_sheet(sheet, current_week_ws)

            # --- 검증 결과 문구 결정 ---
            expected_rows = sheet.max_row
            if not sync_ok:
                verification_result = "저장실패(로그 참고)"
            elif remote_after_final is None:
                verification_result = "확인불가(네트워크)"
            elif remote_before_final is not None and remote_after_final == remote_before_final and \
                    remote_before_final >= expected_rows:
                verification_result = "건너뜀(원격이 이미 더 많음, 안전)"
            elif remote_after_final == expected_rows:
                verification_result = "OK"
            else:
                verification_result = f"불일치(예상{expected_rows}/실제{remote_after_final})"

            merge_result = verification_result
            if not count_check_ok:
                verification_result += " / 건수검증실패: " + "; ".join(count_check_notes)
            if count_warn_notes:
                verification_result += " / 건수 경고(허용범위): " + "; ".join(count_warn_notes)
            if incomplete_notes:
                verification_result += " / 미완료: " + "; ".join(incomplete_notes)
            if health_notes:
                verification_result += " / 컬럼이상: " + "; ".join(health_notes)

            # --- 임시 배치 탭 정리 ---
            # (2026-10-24) 판단 기준은 "시트 합치기 결과(merge_result)"뿐이다. 예전에는 건수검증 문구가 붙은
            # verification_result 로 판단해서, 합치기가 정확했는데도 건수가 1건 모자라면 임시 탭이 남았다.
            # 최종 병합이 "OK"(예상한 그대로 정확히 반영됨)일 때만 이번 실행의
            # 임시 배치 탭을 지운다. 그 외의 경우(저장실패/확인불가/불일치/건너뜀)는
            # 혹시 몰라 지우지 않고 그대로 남겨둔다 - 공유 탭에 확실히 반영됐다는
            # 확신이 없는 상태에서 유일한 사본(임시 탭)마저 지워버리면 정말로
            # 데이터를 잃을 수 있기 때문이다. 남겨진 임시 탭은 나중에 사람이 직접
            # 확인해서 수동으로 병합하거나, cleanup_orphaned_batch_tabs()가 12시간
            # 뒤 자동으로 정리해준다(그 사이에 원인을 조사할 시간을 벌어준다).
            if batch_ws is not None:
                if merge_result == "OK":
                    try:
                        google_sh.del_worksheet(batch_ws)
                        print(f"[구글시트] 임시 배치 탭을 정리했습니다 (공유 탭에 안전하게 반영 완료됨).")
                    except Exception as e:
                        print(f"[구글시트] 임시 배치 탭 삭제에 실패했습니다(치명적이지 않음): {e}")
                else:
                    print(f"[구글시트] 시트 합치기 결과가 '{merge_result}'라 임시 배치 탭을 "
                          f"그대로 보존합니다({batch_tab_name}) - 데이터가 유실되지 않았으니 "
                          f"필요하면 직접 확인해주세요.")

            # --- 실행 이력 한 줄 기록 ---
            if google_sh is not None:
                summary_row = {
                    "실행시각(KST)": (datetime.utcnow() + timedelta(hours=9)).strftime("%Y-%m-%d %H:%M:%S"),
                    "트리거": "schedule" if is_scheduled_run else "manual",
                    "수집범위": collect_mode,
                    "대상탭": current_week_label,
                    "시작전_원격행수": run_start_remote_rows if run_start_remote_rows is not None else "",
                    "종료후_원격행수": remote_after_final if remote_after_final is not None else "",
                    "이번실행_신규건수": total_new_count,
                    "이번실행_건너뛴기존건수": total_skip_existing,
                    "검증결과": verification_result,
                    "비고": "" if sync_ok else "구글시트 저장 단계에서 오류 발생 - 로그 확인 필요",
                }
                summary_row.update(run_diag)
                log_run_summary(google_sh, summary_row)
                log_run_issues(google_sh, current_week_label, issues_final)

            if is_scheduled_run and (ca_scan_complete or pa_scan_complete) and google_sh is not None:
                prev_week_ws = get_tab_if_exists(google_sh, prev_week_label)
                prev_ca_set, prev_pa_set = load_case_numbers_by_type_from_gsheet(prev_week_ws)
                sold_out_ca = (prev_ca_set - scanned_case_numbers_ca) if ca_scan_complete else set()
                sold_out_pa = (prev_pa_set - scanned_case_numbers_pa) if pa_scan_complete else set()
                sold_out_total = len(sold_out_ca) + len(sold_out_pa)
                if sold_out_total:
                    print(f"[참고] 지난주 탭({prev_week_label})에는 있었는데 이번 주 스캔 결과에는 보이지 않는 "
                          f"물건 {sold_out_total}건(매각완료 등으로 추정, {TYPE_A_LABEL} {len(sold_out_ca)}건 / "
                          f"{TYPE_B_LABEL} {len(sold_out_pa)}건)이 있습니다.")

            # 오래된 탭 자동 정리 - 트리거 종류별로 자기 몫의 탭만 정리한다(예약
            # 실행은 예약 전용 주차 탭을, 수동 실행은 수동 전용 탭을). 과거 데이터는
            # 필요 없다는 방침에 따라 둘 다 보관 기간을 최소로 유지한다.
            if RESUME_TAB_ENV:
                pass   # 이어받기는 어떤 탭도 지우지 않는다
            elif is_scheduled_run and google_sh is not None:
                # 2026-11-27: 이번 주 탭이 비어 있는데(수집 실패) 지난주 탭을 지워 11,319행이 사라졌다. 이번 주 탭에 데이터가 충분할 때만 지난 탭을 지운다.
                if week_tab_has_enough_data(current_week_ws, google_sh, prev_week_label):
                    cleanup_old_week_tabs(google_sh, GOOGLE_SHEET_WEEK_RETENTION)
                else:
                    print("[구글시트] 이번 주 탭의 데이터가 아직 충분하지 않아(수집 실패·중단 의심) 지난주 탭을 지우지 않고 보존합니다.")
            elif not is_scheduled_run and google_sh is not None:
                cleanup_old_manual_tabs(google_sh, GOOGLE_SHEET_MANUAL_RETENTION)

        # --- Actions 실행 화면 요약 + run_stats.json (백업 아티팩트에 포함) ---
        if run_diag:
            write_run_artifacts(run_diag, {
                "대상탭": current_week_label or _manual_tab_name(date.today()),
                "트리거": "schedule" if is_scheduled_run else "manual",
                "수집범위": collect_mode,
                "이번실행_신규건수": total_new_count,
                "이번실행_건너뛴기존건수": total_skip_existing,
                "검증결과": verification_result,
            }, issues_final, SAVE_DIR)

        workbook.save(save_path)
        print(f"Excel 파일 저장 완료: {save_path} "
              f"(신규 {total_new_count}건 추가, 기존 {total_skip_existing}건 건너뜀, "
              f"전체 저장된 행 {sheet.max_row - 1}건)")
        driver.quit()

        # --- 이상 여부에 따라 GitHub Actions 실행 자체를 실패로 표시 ---
        # (2026-09-12 추가) 지금까지는 데이터 손실 위험을 감지해도(검증 실패, 저장
        # 오류 등) 콘솔에 경고만 남기고 파이썬 프로그램은 예외 없이 끝까지 실행됐다
        # - 그러면 GitHub Actions는 이 실행을 "성공(초록 체크)"으로 표시하고, 알림
        # 이메일도 안 간다. 사용자가 직접 로그를 열어보기 전까지는 문제가 있었는지
        # 전혀 알 수 없었다("로컬은 됐는데 깃은 조용히 안 됐다"는 문제의 핵심 원인).
        # 이제부터는 검증 결과가 "OK"나 "건너뜀(안전)"이 아니면(=실제로 뭔가 잘못됐을
        # 가능성이 있으면) 일부러 0이 아닌 종료 코드로 끝내서 GitHub이 이 실행을
        # "실패(빨간 X)"로 표시하게 만든다 - 저장소 Settings에서 실패 알림 이메일을
        # 켜두셨다면(권장) 사람이 직접 로그를 열어보지 않아도 즉시 알 수 있다.
        # (2026-10-24) 허용 범위 이내의 건수 차이(count_warn_notes)는 실패가 아니다. 실패 조건은 세 가지:
        # 시트 합치기가 안전하지 않음 / 건수검증 실패(미해결 있음 또는 허용 오차 초과) / 수집 미완료.
        safe_results = {"OK", "건너뜀(원격이 이미 더 많음, 안전)", ""}
        if GOOGLE_SHEETS_ENABLED and current_week_ws is not None and \
                (merge_result not in safe_results or not count_check_ok or incomplete_notes):
            if run_should_fail(merge_result, count_check_ok, incomplete_notes, deadline_hit,
                               PARTIAL_OK_IF_DEADLINE, safe_results):
                print(f"\n[종료 코드] 검증 결과가 '{verification_result}'로 안전하지 않아 "
                      f"이번 실행을 실패로 표시합니다 (GitHub Actions에서 실패 알림이 발송되도록). "
                      f"실제 데이터는 유실되지 않았을 수 있으나, 반드시 로그를 확인해주세요.")
                sys.exit(1)
            print(f"\n[종료 코드] 마감({RUN_DEADLINE_MINUTES:g}분) 도달로 일부만 수집했지만(" + "; ".join(incomplete_notes) +
                  ") 시트 합치기·건수검증은 정상이라 실패로 표시하지 않습니다. 이어지는 보충 실행이 나머지를 수집합니다.")
            print("::warning::수집이 마감 시간에 도달해 일부만 수집됨 - 이어지는 보충 실행(토요일 새벽)이 마무리합니다")

        # (2026-12-19) PNU 가 빈 행이 많으면(카카오 연결 실패 등) 알림이 가도록 실패로 표시한다. 데이터는 저장돼 있다.
        # 국내 IP PC 에서 로컬 'PNU 보완' 코드(500_local/52. 경공매 추출/01_3 ...)를 돌리면 시트의 빈 PNU 가 채워진다.
        if GOOGLE_SHEETS_ENABLED and current_week_ws is not None:
            try:
                _blank, _total = pnu_blank_stats(current_week_ws.get_all_values())
                print(f"[PNU 점검] 주소 있는 {_total}행 중 PNU 빈 행 {_blank}건 (카카오 건너뜀 {_kakao_skipped}건, 지번불일치 {_kakao_mismatch}건)")
                if _blank >= PNU_BLANK_ALERT_MIN and _total and _blank / _total >= PNU_BLANK_ALERT_RATIO:
                    print(f"::error::PNU 빈 행 {_blank}/{_total}건 - 카카오 연결 실패 의심. 국내 PC 에서 로컬 PNU 보완 코드를 실행하세요")
                    sys.exit(1)
            except SystemExit:
                raise
            except Exception as _e:
                print(f"[PNU 점검] 확인 실패(무시): {type(_e).__name__}: {_e}")

        # (2026-11-23) 열이 비정상으로 비었으면(화면 구조 변경 의심) 데이터는 저장됐지만 실행을 실패로 표시해 알림이 가게 한다.
        if health_notes:
            print("\n[종료 코드] 추출 결과의 일부 열이 비정상으로 비어 있어 이번 실행을 실패로 표시합니다: " + "; ".join(health_notes))
            print("::error::추출 열 이상(사이트 화면 구조 변경 의심): " + "; ".join(health_notes))
            sys.exit(1)


if __name__ == "__main__":
    main()
