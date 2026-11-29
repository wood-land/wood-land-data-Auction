"""
run_contour.py - 도면(A4 쪽)에서 사업 경계를 자동으로 다시 뽑아 요청 꾸러미(figures/{코드}_review.json)의 경계(contour_page_px)에 넣는다.

쓰는 때: 검토대기 사업이 "경계 면적이 계획면적과 -96% 차이"처럼 **점은 맞는데 자동 경계가 사업지의 일부만 잡아서** 확정되지 않을 때.
방법: 토지이용계획도처럼 사업지 안이 색으로 칠해져 있으면 **채도가 있는 영역**을 이어 붙여(빈틈 메우기) 그 바깥 윤곽을 경계로 쓴다. 떨어진 섬 같은 조각은 따로 고리로 둔다.
범례·그림 틀 밖의 색(왼쪽 위 범례 등)은 --exclude 로 지운다. 결과 면적을 계획면적과 비교해 보여 주므로 ±10% 안인지 반영 전에 알 수 있다.

  python run_contour.py ME2026M002 --exclude 0,0,680,900 --exclude 0,0,1698,330      # 미리 보기(--dry)와 같이 쓰면 저장하지 않는다
  python run_contour.py ME2026M002 --exclude 0,0,680,900 --exclude 0,0,1698,330 --dry
  옵션: --sat 38(채도 기준) --close 15(빈틈 메우기 px) --min-ratio 0.02(가장 큰 조각 대비 이보다 작은 조각은 버림) --overlay 파일.png(눈으로 확인용)

저장하면 원래 자동 경계는 contour_auto_page_px 에 한 번만 보관하고 contour_manual 에 'color' 를 적는다. 기준점 파일(manual/{코드}.points)이 있으면 같은 점이어도
다시 처리되도록 '# contour 해시' 줄을 적어 둔다. 이어서 run_manual.py(또는 run_georef.py)가 확정한다.
"""
import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def trace_rings(img_bgr, exclude=(), sat=38, close_r=15, min_ratio=0.02, eps=1.5):
    """도면(BGR)에서 채도가 있는 영역을 이어 붙인 바깥 윤곽들 -> [N x 2 np.array(PNG px), ...] (큰 순서). exclude: [(x0, y0, x1, y1), ...] 는 지운다."""
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    m = (hsv[:, :, 1] > sat).astype(np.uint8) * 255
    for x0, y0, x1, y1 in exclude:
        m[int(y0):int(y1), int(x0):int(x1)] = 0
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * close_r + 1, 2 * close_r + 1))
    c = cv2.morphologyEx(m, cv2.MORPH_CLOSE, k)
    cnts, _ = cv2.findContours(c, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(c)
    cv2.drawContours(filled, cnts, -1, 255, thickness=cv2.FILLED)
    cs, _ = cv2.findContours(filled, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cs = sorted(cs, key=cv2.contourArea, reverse=True)
    if not cs:
        return []
    biggest = cv2.contourArea(cs[0])
    out = []
    for c0 in cs:
        if cv2.contourArea(c0) < biggest * min_ratio:
            continue
        a = cv2.approxPolyDP(c0, eps, True).reshape(-1, 2).astype(float)
        if len(a) >= 3:
            out.append(a)
    return out


def ring_area(r):
    return abs(cv2.contourArea(np.asarray(r, np.float32)))


def estimate_scale(cd, req):
    """기준점 파일이 있으면 쪽 px -> m 배율(닮음변환)을 구해 돌려준다. 없으면 None."""
    from core import manual, store
    pp = store.DATA / "manual" / f"{cd}.points"
    if not pp.exists():
        return None
    try:
        crs_s, pts = manual.parse_points(pp)
        epsg = manual.epsg_of(crs_s) or 5186
        k = req["png_scale"]
        rot = req.get("georef_rot") or 0
        if rot and req.get("georef_orig_wh"):
            wo, ho = req["georef_orig_wh"]
            pts = [(*manual.rot_to_orig(rot, sx, sy, wo, ho), X, Y) for sx, sy, X, Y in pts]
        from pyproj import Transformer
        tr = Transformer.from_crs(epsg, 5186, always_xy=True).transform
        pairs = [(sx / k, sy / k, *tr(X, Y)) for sx, sy, X, Y in pts]
        if len(pairs) < 2:
            return None
        A, _ = manual.fit_similarity(pairs)
        return float(np.hypot(A[0, 0], A[1, 0]))
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("code")
    ap.add_argument("--exclude", action="append", default=[], help="x0,y0,x1,y1 (PNG px) 범위의 색을 지움(범례 등). 여러 번 쓸 수 있다")
    ap.add_argument("--sat", type=int, default=38)
    ap.add_argument("--close", type=int, default=15)
    ap.add_argument("--min-ratio", type=float, default=0.02)
    ap.add_argument("--dry", action="store_true", help="저장하지 않고 결과만 보여 준다")
    ap.add_argument("--overlay", default="", help="추출한 경계를 도면 위에 그려 저장(눈으로 확인용, 반 크기)")
    a = ap.parse_args()

    from core import store
    store.ensure_dirs()
    rp = store.DATA / "figures" / f"{a.code}_review.json"
    pp = store.DATA / "figures" / f"{a.code}_review.png"
    if not rp.exists() or not pp.exists():
        print(f"{a.code}: 요청 꾸러미({rp.name}, {pp.name})가 없음"); return 1
    req = json.loads(rp.read_text(encoding="utf-8"))
    img = cv2.imdecode(np.fromfile(str(pp), np.uint8), cv2.IMREAD_COLOR)
    exclude = [tuple(float(v) for v in e.split(",")) for e in a.exclude]
    rings = trace_rings(img, exclude, a.sat, a.close, a.min_ratio)
    if not rings:
        print("경계를 찾지 못했습니다(색 영역 없음). --sat 를 낮추거나 --exclude 를 확인하세요"); return 1
    k = float(req["png_scale"])
    plan = req.get("plan_m2")
    scale = estimate_scale(a.code, req)         # m / 쪽 px (기준점 닮음변환)
    if scale:
        scale = scale / k                       # -> m / PNG px (PNG px = 쪽 px x k)
    print(f"{a.code}: 고리 {len(rings)}개, PNG px² " + ", ".join(f"{ring_area(r):,.0f}" for r in rings))
    if scale:
        tot = sum(ring_area(r) for r in rings) * scale ** 2
        print(f"  기준점으로 구한 축척 {scale:.3f} m/px -> 경계 면적 약 {tot:,.0f}㎡" + (f" (계획 {plan:,.0f}㎡ 대비 {(tot / plan - 1) * 100:+.1f}%)" if plan else ""))
        if len(rings) > 1:
            main_only = ring_area(rings[0]) * scale ** 2
            print(f"  (가장 큰 조각만이면 {main_only:,.0f}㎡" + (f", 계획 대비 {(main_only / plan - 1) * 100:+.1f}%" if plan else "") + ")")
    else:
        print("  기준점 파일이 없어 면적 비교는 못 함(점을 찍은 뒤 다시 실행하면 비교해 줍니다)")
    if a.overlay:
        out = img.copy()
        cv2.polylines(out, [np.int32(np.round(r)) for r in rings], True, (255, 0, 255), 4)
        cv2.imencode(".png", cv2.resize(out, None, fx=0.5, fy=0.5))[1].tofile(a.overlay)
        print(f"  확인용 그림: {a.overlay}")
    if a.dry:
        print("  (--dry: 저장하지 않음)"); return 0
    page_rings = [[[round(float(x) / k, 1), round(float(y) / k, 1)] for x, y in r] for r in rings]
    if "contour_auto_page_px" not in req:
        req["contour_auto_page_px"] = req.get("contour_page_px")
    req["contour_page_px"] = page_rings[0] if len(page_rings) == 1 else page_rings
    req["contour_manual"] = "color"
    rp.write_text(json.dumps(req, ensure_ascii=False), encoding="utf-8")
    h = hashlib.md5(json.dumps(page_rings).encode()).hexdigest()[:12]
    mp = store.DATA / "manual" / f"{a.code}.points"
    if mp.exists():
        keep = [ln for ln in mp.read_text(encoding="utf-8").splitlines() if not ln.startswith("# contour ")]
        i = 1 if keep and keep[0].startswith("#CRS") else 0
        keep.insert(i, f"# contour {h}")
        mp.write_text("\n".join(keep) + "\n", encoding="utf-8")
        print(f"  기준점 파일에 '# contour {h}' 를 적어 같은 점이어도 다시 처리되게 함")
    print("저장했습니다. 이어서 python run_manual.py 또는 run_georef.py 로 확정하세요.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
