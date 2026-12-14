"""대사를 한 목소리로 읽는다 (VoxCPM2, 별도 환경 ~/.venvs/voxcpm 에서 실행. 비용 없음).

  echo '[{"id": "abc", "say": "存的钱都没了。"}]' | ~/.venvs/voxcpm/bin/python scripts/film_tts.py <기준 음성.wav> <저장 폴더>

2026-12-14 실측(같은 대사 32마디): 줄마다 처음부터 읽히면 이웃한 줄의 높이가 12.6 반음까지 튀고, 바로 앞줄에 이어 읽히면
높이는 고르지만 음색이 점점 다른 사람이 된다. 그래서 늘 기준 음성에 이어 읽히고, 여러 번 읽혀 높이·음색·속도가 기준에 가장 가까운 것을 고른다.
말 사이의 긴 공백은 줄이고, 크기는 한 배수로만 맞춘다(짧은 줄에 자동 압축을 걸면 크기가 출렁인다).
합성 음성이므로 완성본에는 늘 'AI 配音' 이라고 적는다.
"""
import json
import re
import sys
from pathlib import Path

import mlx.core as mx
import numpy as np
import soundfile as sf
from mlx_audio.tts.utils import load

REF_TEXT = "存的钱都没了，地板下还剩五千美元。它到底有什么用？三分钟，给你讲清楚。"  # 기준 음성 8개가 모두 읽은 말
SEEDS, PACE, GOOD = (3, 11, 29, 5, 17, 41, 53, 7), 5.2, 1.0  # 초당 글자 수의 목표, 점수가 이 아래면 더 읽히지 않는다
SR, HOP, PAUSE, LOUD = 48000, 480, 0.26, 0.11               # 말 사이에 남기는 공백(초), 말소리의 크기(RMS)


def pitch(a):
    """10ms 마다의 높이(Hz). 소리가 또렷하지 않은 곳은 뺀다."""
    a, sr = a[::4], SR // 4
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
    return np.array(out)


def timbre(a):
    """음색: 말소리가 있는 곳의 MFCC 평균"""
    a, sr, n = a[::3], SR // 3, 400
    fr = np.stack([a[i:i + n] * np.hanning(n) for i in range(0, len(a) - n, 160)])
    e = np.sqrt((fr ** 2).mean(1))
    power = abs(np.fft.rfft(fr[e > e.mean() * .5], 512)) ** 2
    mel = np.linspace(2595 * np.log10(1 + 80 / 700), 2595 * np.log10(1 + 7600 / 700), 28)
    b = np.floor(513 * 700 * (10 ** (mel / 2595) - 1) / sr).astype(int)
    bank = np.zeros((26, 257))
    for i in range(26):
        up, down = np.arange(b[i], b[i + 1]), np.arange(b[i + 1], b[i + 2])
        bank[i, up], bank[i, down] = (up - b[i]) / max(b[i + 1] - b[i], 1), (b[i + 2] - down) / max(b[i + 2] - b[i + 1], 1)
    dct = np.cos(np.pi / 26 * (np.arange(26) + .5)[None] * np.arange(1, 14)[:, None])
    return (np.log(power @ bank.T + 1e-8) @ dct.T).mean(0)


def tidy(a):
    """앞뒤 조용한 곳을 자르고, 말 사이의 공백을 PAUSE 초로 줄이고, 크기를 맞춘다."""
    a = a - a.mean()
    level = lambda x: np.array([np.sqrt((x[i:i + HOP] ** 2).mean()) for i in range(0, len(x) - HOP + 1, HOP)])  # noqa: E731
    e = level(a)
    gain = LOUD / np.sqrt((e[e > e.max() * .12] ** 2).mean())
    a, on = a * gain, e * gain > .006
    idx = np.where(on)[0]
    i, stop, keep = max(idx[0] - 3, 0), min(idx[-1] + 8, len(e)), []
    while i < stop:
        j = i
        while j < stop and on[j] == on[i]:
            j += 1
        half = int(PAUSE * 50)
        keep += [(i, j)] if on[i] or j - i <= 2 * half else [(i, i + half), (j - half, j)]
        i = j
    out, last, n = [], None, 240
    up = np.linspace(0, 1, n)
    for p, q in keep:
        x = a[p * HOP:q * HOP].copy()
        if out and p != last:  # 잘라 붙인 자리에서 딱 소리가 나지 않게
            x[:n] = x[:n] * up + out[-1][-n:] * (1 - up)
            out[-1] = out[-1][:-n]
        out.append(x)
        last = q
    a = np.concatenate(out)
    a[:n] *= up
    a[-n:] *= up[::-1]
    return np.where(abs(a) > .8, np.sign(a) * (.8 + .19 * np.tanh((abs(a) - .8) / .19)), a).astype("float32")


def weight(t):
    return len(re.findall(r"[一-鿿]", t)) + 1.6 * len(re.findall(r"[A-Za-z]+", t)) + .3


def judge(a, say, base, tone):
    """기준과 얼마나 다른가(작을수록 좋다): 높이, 줄 안에서의 변화, 속도, 음색"""
    hz = pitch(a)
    if len(hz) < 12:
        return None
    semi = 12 * np.log2(hz / base)
    thirds = [np.median(x) for x in np.array_split(semi, 3)]
    rate, color = weight(say) / (len(a) / SR), float(np.linalg.norm(timbre(a) - tone))
    parts = {"높이": abs(np.median(semi)) / 1.5, "줄 안": max(np.ptp(thirds) - 2.5, 0) / 3, "속도": abs(np.log(rate / PACE)) * 3, "음색": max(color - 12, 0) / 8}
    return {"score": sum(parts.values()), "semi": float(np.median(semi)), "rate": rate, "color": color}


def main():
    ref, folder = sys.argv[1], Path(sys.argv[2])
    a0, sr = sf.read(ref, dtype="float32")
    a0 = tidy((a0 if a0.ndim == 1 else a0[:, 0]) if sr == SR else np.repeat(a0, SR // sr))
    base, tone = float(np.median(pitch(a0))), timbre(a0)
    model = load("mlx-community/VoxCPM2-8bit")
    rows = json.load(sys.stdin)
    for n, row in enumerate(rows, 1):
        best, tried = None, 0
        for seed in SEEDS:
            if best and best[0]["score"] < GOOD:
                break
            tried += 1
            mx.random.seed(seed)
            a = np.array(next(model.generate(text=row["say"], ref_audio=ref, prompt_audio=ref, prompt_text=REF_TEXT, inference_timesteps=16)).audio).reshape(-1).astype("float32")
            if (abs(a) > .02).sum() < 4800:
                continue
            a = tidy(a)
            mark = judge(a, row["say"], base, tone) or {"score": 9.0, "semi": 0.0, "rate": 0.0, "color": 0.0}  # 너무 짧아 잴 수 없는 말도 버리지 않는다
            if (best is None or mark["score"] < best[0]["score"]):
                best = (mark, a)
        if best is None:
            raise SystemExit("没有声音：" + row["say"])
        sf.write(folder / (row["id"] + ".wav"), best[1], SR)
        print("%d/%d  점수 %.2f  %+.1f반음  %.1f 字/秒  음색 %.1f  %d번째까지  %s" % (n, len(rows), best[0]["score"], best[0]["semi"], best[0]["rate"], best[0]["color"], tried, row["say"]), file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
