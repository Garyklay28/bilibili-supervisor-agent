"""대사를 한 목소리로 읽는다 (VoxCPM2, 별도 환경 ~/.venvs/voxcpm 에서 실행. 비용 없음).

  echo '[{"id": "abc", "say": "存的钱都没了。"}]' | ~/.venvs/voxcpm/bin/python scripts/film_tts.py <기준 음성.wav> <저장 폴더>

같은 기준 음성을 모든 줄에 써서 음색을 같게 하고, 여러 번 읽혀 속도와 높이가 기준에 가장 가까운 것을 고른다
(2026-12-14 실측: 한 번만 읽히면 줄마다 속도가 크게 다르고, 높이가 다른 사람처럼 바뀌는 때가 있다).
합성 음성이므로 완성본에는 늘 'AI 配音' 이라고 적는다.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import mlx.core as mx
import numpy as np
import soundfile as sf
from mlx_audio.tts.utils import load

SEEDS, PACE, GOOD = (3, 11, 29, 5, 17, 41), 4.7, 0.14  # 초당 글자 수의 목표, 이만큼 맞으면 더 읽히지 않는다


def pitch(a, sr):
    a, sr = a[::4], sr // 4
    n, out, floor = int(.04 * sr), [], np.sqrt((a ** 2).mean()) * .5
    for i in range(0, len(a) - 2 * n, int(.01 * sr)):
        w = a[i:i + 2 * n]
        if np.sqrt((w ** 2).mean()) < floor:
            continue
        w = w - w.mean()
        c = np.correlate(w, w, "full")[len(w) - 1:]
        lo, hi = int(sr / 400), int(sr / 65)
        k = lo + int(np.argmax(c[lo:hi]))
        if c[k] > .5 * c[0]:
            out.append(sr / k)
    return float(np.median(out)) if out else 0.0


def weight(t):
    return len(re.findall(r"[一-鿿]", t)) + 1.6 * len(re.findall(r"[A-Za-z]+", t)) + .3


def main():
    ref, folder = sys.argv[1], Path(sys.argv[2])
    a0, sr = sf.read(ref)
    base = pitch(a0 if a0.ndim == 1 else a0[:, 0], sr)
    model = load("mlx-community/VoxCPM2-8bit")
    rows = json.load(sys.stdin)
    for n, row in enumerate(rows, 1):
        best = None
        for seed in SEEDS:
            if best and best[0] < GOOD:
                break
            mx.random.seed(seed)
            a = np.array(next(model.generate(text=row["say"], ref_audio=ref, inference_timesteps=16)).audio).reshape(-1).astype("float32")
            loud = np.where(abs(a) > .02)[0]
            if len(loud) < 4800:
                continue
            rate, hz = weight(row["say"]) / ((loud[-1] - loud[0]) / 48000), pitch(a, 48000) or 1.0
            score = abs(np.log(rate / PACE)) * 1.5 + abs(np.log(hz / base)) * 2 + (5 if (abs(a) > .998).sum() > 20 else 0)
            if best is None or score < best[0]:
                best = (score, a, rate, hz, seed)
        if best is None:
            raise SystemExit("没有声音：" + row["say"])
        raw, out = folder / (row["id"] + ".raw.wav"), folder / (row["id"] + ".wav")
        sf.write(raw, best[1], 48000)
        cut = "silenceremove=start_periods=1:start_threshold=-42dB:start_silence=%s"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(raw), "-af",
                        ",".join([cut % .03, "areverse", cut % .06, "areverse", "highpass=f=70", "loudnorm=I=-15:TP=-1.5:LRA=9"]),
                        "-ar", "48000", "-ac", "1", str(out)], check=True)
        raw.unlink()
        print("%d/%d  %.1f 字/秒  %.0fHz(基准 %.0f)  种子 %d  %s" % (n, len(rows), best[2], best[3], base, best[4], row["say"]), file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
