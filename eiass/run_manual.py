"""
run_manual.py - 사람이 지리참조자로 찍은 기준점(.points)으로 검토대기 사업을 확정한다.

  python run_manual.py                              # manual/ 에 .points 가 있는 사업을 모두(Actions·PC 가 매 실행 처음에 돈다)
  python run_manual.py ND2026D003                   # DB 저장소 eiass/manual/ND2026D003.points 사용
  python run_manual.py ND2026D003 --points 경로.points
  python run_manual.py ND2026D003 --force           # 경고(잔차·면적차·점 간격)를 무시하고 확정
  python run_manual.py HG2026L002 --dismiss         # 검토할 가치가 없는 사업 제외(도면 파일이 없는 사업용. 도면이 있으면 eiass_check plz 에서 파일을 지우면 된다)

요청 꾸러미: figures/{코드}_review.png (+ _review.json). 기준점은 이 PNG 위에서 찍어야 한다.
처리 순서: 점 읽기 -> 검증 -> 닮음변환 맞춤 -> 경계·필지·미리보기·투명 PNG 저장 -> 상태 ok(등급 C) -> .points 를 manual/done/ 으로 보관.
검증(통과해야 확정): 점이 2개 이상이면 서로 가장 먼 두 점의 거리가 PNG 폭의 1/3 이상, 잔차 15m 이하, 계획면적과 ±10% 이내.
실패하면 확정하지 않고 사유를 state.json 의 manual_fail 에 적는다(notify.py 가 이슈에 댓글). 같은 .points 는 다시 처리하지 않는다 -
점을 고쳐 다시 올리면(내용이 바뀌면) 다시 처리한다. 점이 1개면 계획면적에서 구한 축척·회전 0 으로 맞춘다.
"""
import argparse
import hashlib
import json
import math
import shutil
import sys
import traceback
from pathlib import Path

import numpy as np

import run_eiass as R
from core import figure, kakao, manual, store, vworld

MIN_SPREAD = 1 / 3        # 가장 먼 두 점의 거리 / PNG 폭
MAX_RES_M = 15.0
MAX_AREA_DIFF = 10.0


class Rejected(Exception):
    """사람이 고쳐야 하는 문제(확정하지 않고 사유만 남긴다)"""


def file_hash(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()[:12]


def apply_one(cd, points_path, state, force=False):
    req_p = store.DATA / "figures" / f"{cd}_review.json"
    if not req_p.exists():
        raise Rejected(f"요청 꾸러미({req_p.name})가 없음 - 자동 추출이 검토대기로 만든 사업이어야 함")
    req = json.loads(req_p.read_text(encoding="utf-8"))
    if not req.get("contour_page_px"):
        raise Rejected("자동 경계 윤곽이 없음(도면에서 경계를 못 찾은 사업) - 경계를 QGIS 에서 직접 그려 projects/%s.geojson 으로 넣어 주세요" % cd)
    crs_s, pts = manual.parse_points(points_path)
    epsg = manual.epsg_of(crs_s) or 5186
    if len(pts) < 1:
        raise Rejected("쓸 수 있는 기준점이 없음(.points 에 켜 둔 점이 없음)")
    k = req["png_scale"]
    png_w = req["page_size_hw"][1] * k
    rot = req.get("georef_rot") or 0
    if rot and req.get("georef_orig_wh"):     # 북쪽이 위가 되게 돌려 만든 도면에서 찍은 점 -> 원래 그림 좌표
        wo, ho = req["georef_orig_wh"]
        pts = [(*manual.rot_to_orig(rot, sx, sy, wo, ho), X, Y) for sx, sy, X, Y in pts]
    problems = []
    if len(pts) >= 2:
        far = max(math.hypot(a[0] - b[0], a[1] - b[1]) for a in pts for b in pts)
        if far < png_w * MIN_SPREAD:
            problems.append(f"기준점이 서로 너무 가까움(가장 먼 두 점 {far:.0f}px < PNG 폭의 1/3 = {png_w * MIN_SPREAD:.0f}px) - 도면 양끝 쪽 점을 더해 주세요")
    from pyproj import Transformer
    tr = Transformer.from_crs(epsg, 5186, always_xy=True).transform
    pairs = []
    for sx, sy, X, Y in pts:
        X5, Y5 = tr(X, Y)
        pairs.append((sx / k, sy / k, X5, Y5))             # PNG px -> 쪽 px
    rings = figure.rings_of(req["contour_page_px"])      # 고리 하나 또는 여러 개(본 구역 + 떨어진 섬)
    plan = req.get("plan_m2")
    fixed = None
    if len(pairs) == 1:
        # 쪽 px 하나의 지상 길이: 계획면적 / 경계 폴리곤 px 면적
        import cv2
        a_px = sum(cv2.contourArea(r.astype(np.float32)) for r in rings)
        fixed = math.sqrt(plan / a_px) if plan else None
        if fixed is None:
            raise Rejected("점이 1개인데 계획면적이 없어 축척을 정할 수 없음 - 점을 2개 이상 찍어 주세요")
    A, res = manual.fit_similarity(pairs, fixed)
    from shapely.ops import unary_union
    poly = unary_union([R.to5186(A, r, 5186) for r in rings])
    diff = (poly.area / plan - 1) * 100 if plan else None
    scale = float(np.hypot(A[0, 0], A[1, 0]))
    print(f"  {cd}: 기준점 {len(pairs)}개 / 잔차 {['%.1f' % r for r in res]} m / 축척 {scale:.3f} m/px / 면적 {poly.area:.0f}㎡"
          + (f" (계획 대비 {diff:+.1f}%)" if diff is not None else ""), flush=True)
    if len(pairs) >= 2 and max(res) > MAX_RES_M:
        problems.append(f"기준점 잔차가 큼(최대 {max(res):.0f}m > {MAX_RES_M:.0f}m) - 어긋난 점이 있는지 확인해 주세요")
    if diff is not None and abs(diff) > MAX_AREA_DIFF:
        problems.append(f"경계 면적이 계획면적과 {diff:+.0f}% 차이(±{MAX_AREA_DIFF:.0f}% 초과) - 점 위치나 점 사이 거리를 확인해 주세요")
    if problems and not force:
        raise Rejected("; ".join(problems))
    if problems:
        print("  ※ 경고를 무시하고 확정:", "; ".join(problems))
    old = {}
    pj = store.DATA / "review" / f"{cd}.json"
    if pj.exists():
        old = json.loads(pj.read_text(encoding="utf-8"))
    meta = {k_: req.get(k_) for k_ in ("biz_nm", "location", "eiass_url")}
    meta = {**{k_: old.get(k_) for k_ in ("biz_cd", "biz_nm", "biz_type", "location", "choan_period", "plan_m2", "report_file", "report_file_seq", "eiass_url")},
            **{k_: v for k_, v in meta.items() if v}, "biz_cd": cd, "extracted": R.TODAY}
    meta.update({"area_m2": round(poly.area, 1), "area_diff_pct": round(diff, 2) if diff is not None else None,
                 "accuracy_m": f"약 {max(3, max(res) if len(pairs) >= 2 else 20):.0f}",
                 "georef": f"수동 지리참조 {len(pairs)}점(잔차 최대 {max(res):.1f}m)", "grade": "C",
                 "src": f"{old.get('file', '')} {(req.get('page') or 0) + 1}쪽"})
    page_img = R_img(cd, req)
    fig_png = figure.write_site_png(page_img, rings, A, 5186, store.DATA / "figures" / f"{cd}_site.png") if page_img is not None else None
    if fig_png:
        meta["figure_png"] = f"figures/{cd}_site.png"
    from shapely.ops import transform
    store.write_project(cd, meta, transform(Transformer.from_crs(5186, 4326, always_xy=True).transform, poly))
    if vworld.available():
        rows = R.pnu_rows(poly)
    elif kakao.KEY:
        rows, _, _ = kakao.pnu_grid(poly)
    else:
        rows = []
    store.write_parcels(cd, rows)
    R.preview(poly, store.DATA / "preview" / f"{cd}.jpg")
    for f in (store.DATA / "review").glob(f"{cd}.*"):
        f.unlink()
    store.clear_approx(cd)
    store.clear_georef_request(cd)
    st = state.setdefault(cd, {})
    st.update({"status": "ok", "note": f"수동 지리참조 {len(pairs)}점", "need": None, "manual": True, "manual_fail": None, "date": R.TODAY})
    print(f"  저장: 필지 {len(rows)}건")


def import_georef_points(state=None):
    """QGIS 지리참조자가 전체 도면 옆에 저장한 'eiass_check plz/{코드}_..._도면.png.points' 를 manual/{코드}.points 로 가져온다.
    사람이 이름을 바꿔 옮기지 않아도 된다. 이미 처리해 보관한(같은 내용) 점은 건너뛰고, 원본은 지울 수 있으면 지운다."""
    gdir = store.check_path()
    mdir = store.DATA / "manual"
    n = 0
    for src in sorted(gdir.glob("*_도면.png.points")):
        cd = src.name.split("_")[0]
        if state and (state.get(cd) or {}).get("status") in ("ok", "skip"):
            continue                          # 이미 확정·제외된 사업의 남은 점(sweep_check_dir 이 지운다)
        done = mdir / "done" / f"{cd}.points"
        if done.exists() and file_hash(done) == file_hash(src):
            continue
        mdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, mdir / f"{cd}.points")
        print(f"  기준점 가져옴: {src.name} -> manual/{cd}.points")
        n += 1
    return n


def dismiss_removed(state):
    """사람이 eiass_check plz 에서 도면 파일을 지운 검토대기 사업은 '검토 제외'(skip)로 하고 흔적(대략위치 원·요청 꾸러미)을 모두 지운다.
    요청 도면이 만들어진 적이 있는데(요청 json 에 georef_png) 지금 파일이 없는 경우만 해당한다. 이미 기준점(.points)이 올라온 사업은 건드리지 않는다."""
    cdir = store.check_path()
    gone = []
    for cd, v in state.items():
        if not isinstance(v, dict) or cd.startswith("_") or v.get("status") != "review":
            continue
        rp = store.DATA / "figures" / f"{cd}_review.json"
        if not rp.exists():
            continue
        try:
            gp = json.loads(rp.read_text(encoding="utf-8")).get("georef_png")
        except (OSError, ValueError):
            continue
        if not gp or (store.DATA.parent / gp).exists():
            continue
        if list(cdir.glob(f"{cd}_*.points")) or (store.DATA / "manual" / f"{cd}.points").exists():
            continue
        dismiss_one(state, cd, "사람이 검토 제외함(eiass_check plz 에서 도면 파일을 지움)")
        gone.append(cd)
    return gone


def dismiss_one(state, cd, note):
    """검토대기 사업 하나를 제외(skip)로 하고 대략위치 원·요청 꾸러미·검토 파일을 모두 지운다."""
    v = state.setdefault(cd, {})
    v.update({"status": "skip", "need": None, "dismissed": True, "date": R.TODAY, "note": note})
    store.clear_approx(cd)
    for f in list((store.DATA / "review").glob(f"{cd}.*")) + [store.DATA / "figures" / f"{cd}_review.json", store.DATA / "figures" / f"{cd}_review.png"]:
        f.unlink(missing_ok=True)
    print(f"  {cd}: 검토 제외 - 대략위치 원·요청 파일 삭제")


def sweep_check_dir(state):
    """eiass_check plz 에는 '지금 사람이 해야 할 사업'(검토대기)의 파일만 남긴다. 확정(ok)·제외(skip)된 사업의 파일(도면·QGIS 가 만든 .points·_modified.tif·.aux.xml)은 지운다.
    QGIS 가 열어 둔 파일은 지울 수 없으니 건너뛰고 다음 실행에서 다시 지운다. 지운 파일 수를 돌려준다."""
    import re
    cdir = store.check_path()
    n = 0
    for f in sorted(cdir.glob("*")) if cdir.exists() else []:
        m = re.match(r"^([A-Za-z]{2}\d{4}[A-Za-z]\d{3})_", f.name)
        if not m or not f.is_file():
            continue
        v = state.get(m.group(1))
        if isinstance(v, dict) and v.get("status") in ("ok", "skip"):
            try:
                f.unlink()
                n += 1
            except OSError:
                pass            # QGIS 가 열어 둠 - 다음에
    return n


def archive_points(cd, points_path):
    """확정한 .points 를 manual/done/ 으로 옮겨 다시 처리하지 않게 하고, 나중에 같은 결과를 다시 만들 수 있게 보관한다."""
    done = store.DATA / "manual" / "done"
    done.mkdir(parents=True, exist_ok=True)
    shutil.move(str(points_path), str(done / f"{cd}.points"))


def R_img(cd, req):
    """_site.png 용 원본 쪽 그림: 다시 내려받지 않고 review PNG 를 쪽 px 크기로 되돌려 쓴다(해상도는 PNG 만큼)."""
    import cv2
    p = store.DATA / "figures" / f"{cd}_review.png"
    if not p.exists():
        return None
    im = cv2.imread(str(p))
    if im is None:
        return None
    h, w = req["page_size_hw"]
    return cv2.resize(im, (w, h), interpolation=cv2.INTER_CUBIC)[:, :, ::-1].copy()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("codes", nargs="*")
    ap.add_argument("--points", default="")
    ap.add_argument("--dismiss", action="store_true", help="코드로 지정한 검토대기 사업을 검토 제외(대략위치 원·요청 파일 삭제, gpkg 에서 제외). 도면 파일이 없는 사업용")
    ap.add_argument("--force", action="store_true", help="검증 경고(잔차·면적차·점 간격)를 무시하고 확정")
    a = ap.parse_args()
    store.ensure_dirs()
    state = store.load_state()
    mdir = store.DATA / "manual"
    if a.dismiss:
        done_ = []
        for cd in a.codes:
            if (state.get(cd) or {}).get("status") != "review":
                print(f"{cd}: 검토대기 사업이 아니라 건너뜀"); continue
            dismiss_one(state, cd, "사람이 검토 제외함(run_manual.py --dismiss)"); done_.append(cd)
        store.save_state(state)
        print(f"레이어 사업지구 {store.rebuild_gpkg()}건" if done_ else "제외한 사업 없음")
        return 0
    import_georef_points(state)
    dismissed = [] if a.codes else dismiss_removed(state)
    if dismissed:
        store.save_state(state)
    codes = a.codes or [p.stem for p in sorted(mdir.glob("*.points"))]
    if not codes:
        swept = sweep_check_dir(state)
        if swept:
            print(f"eiass_check plz 정리: 처리 끝난 사업의 파일 {swept}개 삭제")
        if dismissed:
            print(f"레이어 사업지구 {store.rebuild_gpkg()}건")
        else:
            print("처리할 기준점 파일이 없음 (eiass/manual/{코드}.points)")
        return 0
    n_ok = n_fail = n_skip = 0
    for cd in codes:
        pp = Path(a.points) if a.points else mdir / f"{cd}.points"
        if not pp.exists():
            print(f"{cd}: {pp} 없음"); continue
        h = file_hash(pp)
        prev = (state.get(cd) or {}).get("manual_fail") or {}
        if prev.get("hash") == h and not a.force:
            print(f"{cd}: 이미 같은 점으로 실패함({prev.get('reason', '')[:60]}) - 점을 고쳐 다시 올려 주세요"); n_skip += 1; continue
        try:
            apply_one(cd, pp, state, a.force)
            if not a.points:
                archive_points(cd, pp)
            n_ok += 1
        except Rejected as e:
            print(f"  {cd}: 확정하지 않음 - {e}")
            state.setdefault(cd, {})["manual_fail"] = {"reason": str(e), "hash": h, "date": R.TODAY, "commented": False}
            n_fail += 1
        except Exception as e:
            traceback.print_exc()
            state.setdefault(cd, {})["manual_fail"] = {"reason": f"처리 중 오류 {type(e).__name__}: {e}"[:300], "hash": h,
                                                       "date": R.TODAY, "commented": False}
            n_fail += 1
        store.save_state(state)
    swept = sweep_check_dir(state)
    if swept:
        print(f"eiass_check plz 정리: 처리 끝난 사업의 파일 {swept}개 삭제")
    n = store.rebuild_gpkg() if (n_ok or dismissed) else None
    print(f"\n요약 확정 {n_ok} / 확정 안 함 {n_fail} / 이미 실패한 점 {n_skip}" + (f" / 레이어 사업지구 {n}건" if n is not None else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
