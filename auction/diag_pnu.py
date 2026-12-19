"""러너에서 카카오·VWorld 연결을 시험한다(읽기 전용, 키 값은 출력하지 않음).
DNS 해석 IP, TCP 연결 시간, 카카오 주소검색 반복, VWorld 주소->좌표->필지(PNU) 를 기록한다."""
import json, os, socket, time
import requests

ADDRS = ["충청북도 충주시 중앙탑면 용전리 712-94", "경상남도 밀양시 교동 872-5",
         "강원특별자치도 원주시 문막읍 건등리 1063", "경상북도 영주시 평은면 오운리 1525"]
KK = os.environ.get("KAKAO_REST_API_KEY", "").strip()
VK = os.environ.get("VWORLD_API_KEY", "").strip()
VD = os.environ.get("VWORLD_DOMAIN", "").strip()


def p(*a):
    print(*a, flush=True)


def net():
    try:
        p("러너 외부 IP:", requests.get("https://api.ipify.org", timeout=10).text)
    except Exception as e:
        p("외부 IP 확인 실패:", type(e).__name__)
    for host in ("dapi.kakao.com", "api.vworld.kr"):
        try:
            ips = sorted({x[4][0] for x in socket.getaddrinfo(host, 443, socket.AF_INET)})
            p(f"[DNS] {host} -> {ips}")
        except Exception as e:
            p(f"[DNS] {host} 실패 {type(e).__name__}")
            continue
        for ip in ips:
            t = time.time()
            try:
                s = socket.create_connection((ip, 443), timeout=8)
                s.close()
                p(f"[TCP] {host} {ip} 연결 {time.time()-t:.2f}s")
            except Exception as e:
                p(f"[TCP] {host} {ip} 실패 {type(e).__name__} {time.time()-t:.2f}s")


def kakao(rounds=15):
    ok = fail = 0
    for i in range(rounds):
        a = ADDRS[i % len(ADDRS)]
        t = time.time()
        try:
            r = requests.get("https://dapi.kakao.com/v2/local/search/address.json",
                             headers={"Authorization": f"KakaoAK {KK}"}, params={"query": a}, timeout=10)
            p(f"[카카오 {i+1}] HTTP {r.status_code} {time.time()-t:.2f}s 결과 {len(r.json().get('documents', [])) if r.status_code == 200 else r.text[:80]}")
            ok += r.status_code == 200
        except Exception as e:
            fail += 1
            p(f"[카카오 {i+1}] {type(e).__name__} {time.time()-t:.2f}s")
        time.sleep(1)
    p(f"[카카오] 성공 {ok} / 실패 {fail}")


def vworld():
    """VWorld 주소->좌표->필지. 실패 원인을 알 수 있게 HTTP 상태·응답 앞부분·예외 내용을 모두 찍는다(키는 찍지 않음)."""
    p(f"[VWorld] 키 설정={'있음' if VK else '없음'} 도메인 설정={'있음' if VD else '없음'}")
    variants = [("Referer 있음", {"Referer": VD if VD.startswith("http") else "https://" + VD} if VD else {}),
                ("Referer 없음", {})]
    for label, hdr in variants:
        for a in ADDRS[:2]:
            t = time.time()
            try:
                r = requests.get("https://api.vworld.kr/req/address", headers=hdr, timeout=15, params={
                    "service": "address", "request": "getcoord", "version": "2.0", "crs": "epsg:4326",
                    "address": a, "refine": "true", "simple": "false", "format": "json", "type": "PARCEL", "key": VK})
                body = r.text.replace(VK, "***")[:300] if VK else r.text[:300]
                p(f"[VWorld 주소/{label}] {a} HTTP {r.status_code} {time.time()-t:.2f}s Content-Type={r.headers.get('Content-Type')} 본문={body!r}")
                try:
                    j = r.json().get("response", {})
                except Exception:
                    continue
                res = j.get("result") or {}
                pt = res.get("point")
                st = (res.get("refined") or {}).get("structure")
                p(f"   상태={j.get('status')} 구조={json.dumps(st, ensure_ascii=False)} 좌표={'있음' if pt else '없음'}")
                if pt:
                    r2 = requests.get("https://api.vworld.kr/req/data", headers=hdr, timeout=15, params={
                        "service": "data", "request": "GetFeature", "data": "LP_PA_CBND_BUBUN", "key": VK,
                        "geomFilter": f"POINT({pt['x']} {pt['y']})", "geometry": "false", "size": "1", "format": "json"})
                    feats = (((r2.json().get("response") or {}).get("result") or {}).get("featureCollection") or {}).get("features") or []
                    p(f"   [VWorld 필지] HTTP {r2.status_code} PNU={(feats[0]['properties'].get('pnu') if feats else None)}")
            except Exception as e:
                msg = str(e).replace(VK, "***") if VK else str(e)
                p(f"[VWorld 주소/{label}] {a} {type(e).__name__} {time.time()-t:.2f}s {msg[:300]}")


if __name__ == "__main__":
    net()
    kakao()
    vworld()
