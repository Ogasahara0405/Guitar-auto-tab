"""タブ映像フレームの構造を調べる（実現可能性の確認用）

- 下部のタブ帯（暗い横帯）の位置
- 弦を表す横線のy座標
- カーソル（オレンジの縦線）のx座標
- カーソル列のまわりに見えるフレット数字

使い方: python -I _scratch_scripts/probe_tabband.py _ref/tab22_frames/f_0010.jpg
"""
import sys

import numpy as np
from PIL import Image


def probe(path: str) -> None:
    im = Image.open(path).convert("RGB")
    a = np.asarray(im).astype(np.int16)
    h, w, _ = a.shape
    print(f"{path}  {w}x{h}")

    r, g, b = a[..., 0], a[..., 1], a[..., 2]

    # --- カーソル（オレンジ）: R が G/B より明確に大きい縦線 ---
    orange = (r > 140) & (r - g > 60) & (r - b > 60)
    col_hits = orange.sum(axis=0)
    cand = np.where(col_hits > h * 0.15)[0]
    print(f"  カーソル候補 x: {cand.tolist()[:10]} (列ごとのオレンジ画素数 > {int(h*0.15)})")

    # --- タブ帯: 下半分で「暗い行」が続く帯 ---
    dark = (a.max(axis=2) < 110)
    row_dark = dark.mean(axis=1)
    band = np.where(row_dark > 0.45)[0]
    if len(band):
        y0, y1 = int(band.min()), int(band.max())
        print(f"  タブ帯 y: {y0}..{y1} (高さ {y1 - y0 + 1})")
        sub = a[y0 : y1 + 1]
        # 弦線 = 帯の中で明るい画素が横に連続する行
        light = (sub.max(axis=2) > 150)
        runs = light.mean(axis=1)
        lines = [y0 + int(i) for i in np.where(runs > 0.55)[0]]
        # 連続するyを1本にまとめる
        merged = []
        for y in lines:
            if merged and y - merged[-1][-1] <= 2:
                merged[-1].append(y)
            else:
                merged.append([y])
        ys = [int(np.mean(m)) for m in merged]
        print(f"  弦線 y ({len(ys)}本): {ys}")
    else:
        y0 = y1 = 0
        print("  タブ帯: 見つからず")

    # --- カーソル列の数字（簡易: 明るい画素ブロブのbboxを列挙） ---
    if cand.size and y1 > y0:
        cx = int(cand[len(cand) // 2])
        x_lo, x_hi = max(0, cx - 120), min(w, cx + 30)
        strip = a[y0 : y1 + 1, x_lo:x_hi]
        light = (strip.max(axis=2) > 150)
        # 行方向に射影して文字らしい塊を探す
        prof = light.sum(axis=1)
        print(f"  カーソルx={cx}  近傍{x_lo}:{x_hi} の明るさ射影(上位): "
              f"{sorted(enumerate(prof), key=lambda kv: -kv[1])[:8]}")


if __name__ == "__main__":
    for p in sys.argv[1:]:
        probe(p)
