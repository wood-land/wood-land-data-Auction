# -*- coding: utf-8 -*-
"""DB 파일 하나를 비공개 DB 저장소에 올린다. 작업 폴더·HEAD·색인은 건드리지 않는다.

`git pull --rebase` 는 다른 지역 job 이 먼저 push 해 두면 작업 폴더의 DB 파일을 지웠다 다시 쓴다.
열려 있는 SQLite 연결은 그 순간부터 'attempt to write a readonly database' 로 죽는다(2026-11-29~12-04 모든 예약 실행 실패).
그래서 원격 최신 커밋 위에 이 파일만 바꾼 커밋을 임시 색인으로 만들어 바로 push 한다.

사용: python db_push.py <DB 파일> <커밋 메시지>
"""
import os
import random
import subprocess
import sys
import tempfile
import time

_BOT = ["-c", "user.name=github-actions[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com"]
_LAST = "refs/db-push/last"  # 이 작업 폴더에서 마지막으로 올린 커밋


def _git(cwd, *args, env=None, check=True, timeout=180):
    r = subprocess.run(["git", "-C", cwd, *_BOT, *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, env=env)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {args[0]} 실패: {r.stderr.strip()[-200:]}")
    return r.stdout.strip() if r.returncode == 0 else ""


def push_file(path, message, tries=6, wait=(5, 15)):
    """-> True(올림) / False(원격과 같아 올릴 것 없음). 끝내 못 올리면 RuntimeError."""
    path = os.path.abspath(path)
    root = _git(os.path.dirname(path), "rev-parse", "--show-toplevel")
    rel = os.path.relpath(os.path.realpath(path), os.path.realpath(root)).replace(os.sep, "/")
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    err = ""
    for i in range(tries):
        try:
            _git(root, "fetch", "-q", "origin", branch)
            base = _git(root, "rev-parse", "FETCH_HEAD")
            blob = _git(root, "hash-object", "-w", "--", rel)
            remote = _git(root, "rev-parse", "-q", "--verify", f"{base}:{rel}", check=False)
            if blob == remote:
                return False
            # 원격의 이 파일이 처음 받은 것도, 우리가 올린 것도 아니면 다른 곳에서 바꾼 것이라 덮어쓰지 않는다
            ours = {_git(root, "rev-parse", "-q", "--verify", f"{r}:{rel}", check=False) for r in ("HEAD", _LAST)}
            if remote not in ours:
                raise PermissionError(f"원격의 {rel} 이 다른 곳에서 바뀌어 덮어쓰지 않음")
            with tempfile.TemporaryDirectory() as tmp:
                env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, "index"))
                _git(root, "read-tree", base, env=env)
                _git(root, "update-index", "--add", "--cacheinfo", f"100644,{blob},{rel}", env=env)
                tree = _git(root, "write-tree", env=env)
            commit = _git(root, "commit-tree", tree, "-p", base, "-m", message)
            _git(root, "push", "-q", "origin", f"{commit}:refs/heads/{branch}")
            _git(root, "update-ref", _LAST, commit)
            return True
        except PermissionError as e:
            raise RuntimeError(str(e)) from e
        except Exception as e:  # noqa: BLE001 - 동시 push 거절·일시 장애는 다시 시도
            err = str(e)[:200]
            if i < tries - 1:
                time.sleep(random.uniform(*wait))
    raise RuntimeError(f"push 실패: {err}")


if __name__ == "__main__":
    if not os.path.isfile(sys.argv[1]):
        print("DB 없음")
        sys.exit(0)
    try:
        print("올림" if push_file(sys.argv[1], sys.argv[2]) else "변경 없음")
    except Exception as e:  # noqa: BLE001
        print(f"::error::{e}")
        sys.exit(1)
