"""배음·렌더처럼 오래 걸리는 바깥 프로그램을 돌린다. 작업자를 끄면(STOP) 딸린 프로그램까지 함께 멈춘다."""
import os
import signal
import subprocess
import threading
import time
from typing import List, Optional

STOP = threading.Event()


class Stopped(RuntimeError):
    pass


def run(cmd: List[str], input: Optional[str] = None, want_out: bool = False, limit: float = 0, **kw) -> str:
    """끝날 때까지 기다리고 표준 오류를 돌려준다(ffmpeg 의 검사 결과가 거기에 나온다. want_out 이면 표준 출력). 실패하면 마지막 출력과 함께 RuntimeError.

    limit 초가 지나도 끝나지 않으면 끈다(인터넷에서 받는 일)."""
    began = time.monotonic()
    p = subprocess.Popen(cmd, text=True, stdin=subprocess.DEVNULL if input is None else subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         start_new_session=True, **kw)  # npx → node → Chrome 처럼 자식이 자식을 낳으므로 한 묶음으로 끈다
    while True:
        try:
            out, err = p.communicate(input=input, timeout=1)
            break
        except subprocess.TimeoutExpired:
            input = None  # 이미 건넸다
            if STOP.is_set():
                _kill(p)
                raise Stopped("작업자를 껐습니다")
            if limit and time.monotonic() - began > limit:
                _kill(p)
                raise RuntimeError("%s: %d초가 지나도 끝나지 않음" % (cmd[0], limit))
        except BaseException:  # Ctrl+C 가 여기서 걸려도 딸린 프로그램을 남기지 않는다
            _kill(p)
            raise
    if p.returncode:
        raise RuntimeError("%s: %s" % (cmd[0], (err or out)[-600:]))
    return out if want_out else err


def _kill(p: subprocess.Popen) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(p.pid, sig)
            p.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            continue
        except ProcessLookupError:
            return
