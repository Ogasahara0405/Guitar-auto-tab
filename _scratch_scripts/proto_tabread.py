"""タブ映像フレームからカーソル位置の押さえ方を読み取る試作（v2）

手順:
  1. タブ帯（画面下部・弦線が並ぶ帯）の検出
  2. 弦線のy座標（等間隔 n 本）の検出
  3. カーソル（細い茶色の縦線）のx検出
  4. 横線を除去して数字の連結成分を切り出す
  5. 1字ずつ rapidocr で読む → y位置から弦を割り当て

検証: 手書き注釈（_ref/ocr_tab*.json）と突き合わせる。

使い方:
    python -I _scratch_scripts/proto_tabread.py _ref/tab22_frames _ref/ocr_tab22.json
"""
import json
import sys
from pathlib import Path

import cv2
import numpy as np

OCR = None


def get_ocr():
    global OCR
    if OCR is None:
        from rapidocr_onnxruntime import RapidOCR

        OCR = RapidOCR()
    return OCR


# ---------- 1+2. タブ帯と弦線 ----------
def string_rows(a: np.ndarray, n: int):
    """画面下部で『横に長く連続する明るい線』を y 昇順に n 本返す。

    タブの弦線は画面幅いっぱいに走るので、各行の最長の横ランで判定する。
    （文字・符尾は横に短いので、演奏映像や記号を拾わない）
    """
    h, w = a.shape[:2]
    y_lo = int(h * 0.55)
    light = a.max(axis=2) > 45
    runs = []
    for y in range(y_lo, h):
        row = light[y]
        best = cur = 0
        for v in row:
            cur = cur + 1 if v else 0
            if cur > best:
                best = cur
        runs.append((y, best))
    thr = max(60.0, w * 0.12)
    cand = [y for y, b in runs if b >= thr]
    if not cand:
        return []
    groups = [[cand[0]]]
    for y in cand[1:]:
        if y - groups[-1][-1] <= 3:
            groups[-1].append(y)
        else:
            groups.append([y])
    ys = [int(np.mean(g)) for g in groups]
    if len(ys) > n:
        best, best_err = None, None
        for i in range(len(ys) - n + 1):
            seg = ys[i : i + n]
            d = np.diff(seg)
            err = float(np.std(d))
            if best_err is None or err < best_err:
                best, best_err = seg, err
        ys = best
    return ys


def tab_band(a: np.ndarray, ys):
    """弦線の並びから帯の (y0, y1) を決める"""
    if not ys:
        h = a.shape[0]
        return int(h * 0.55), h - 1
    gap = float(np.median(np.diff(ys))) if len(ys) > 1 else 12.0
    return int(ys[0] - gap * 1.2), int(ys[-1] + gap * 1.2)


# ---------- 3. カーソル ----------
def cursor_x(a: np.ndarray, y0: int, y1: int):
    """細い茶色の縦線。R-max(G,B) が帯の縦方向に続く列"""
    r, g, b = a[..., 0].astype(int), a[..., 1].astype(int), a[..., 2].astype(int)
    sat = r - np.maximum(g, b)
    band = sat[y0 : y1 + 1]
    score = (band > 7).sum(axis=0).astype(float)
    if score.max() < max(6, (y1 - y0) * 0.10):
        return None
    x = int(np.argmax(score))
    lo, hi = max(0, x - 3), min(a.shape[1], x + 4)
    w = score[lo:hi]
    return int(round((np.arange(lo, hi) * w).sum() / w.sum())) if w.sum() > 0 else x


# ---------- 4. 数字の連結成分 ----------
def glyph_boxes(a: np.ndarray, y0: int, y1: int, x_lo: int, x_hi: int):
    """横線を除去して数字ブロブの (x, y, w, h) を y昇順で"""
    sub = a[y0 : y1 + 1, x_lo:x_hi]
    gray = sub.max(axis=2)
    bw = (gray > 110).astype(np.uint8) * 255
    # 横線除去（横に長い成分を消す）
    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(9, bw.shape[1] // 6), 1))
    lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, h_kernel)
    bw = cv2.subtract(bw, lines)
    n, lab, stats, cent = cv2.connectedComponentsWithStats(bw, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if area < 8 or h < 5 or h > 30 or w < 2 or w > 26:
            continue
        out.append((x_lo + int(x), y0 + int(y), int(w), int(h)))
    out.sort(key=lambda b: (b[1], b[0]))
    return out


# ---------- 5. 1字OCR ----------
def read_glyph(a: np.ndarray, box, scale: int = 6):
    x, y, w, h = box
    pad = 3
    crop = a[max(0, y - pad) : y + h + pad, max(0, x - pad) : x + w + pad]
    if crop.size == 0:
        return None, 0.0
    up = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_LANCZOS4)
    up = cv2.cvtColor(up, cv2.COLOR_RGB2BGR)
    res, _ = get_ocr()(up)
    if not res:
        return None, 0.0
    # 最も信頼度の高い1件
    best = max(res, key=lambda r: r[2])
    return best[1], float(best[2])


def read_frame(a: np.ndarray, n_strings: int = 7):
    """弦ごとに横帯を切り出し、カーソル直前のフレット数字を読む。

    弦ごとに帯を分けることで、縦に積もった数字（5の上に3等）が
    1つの文字列として結合されるのを防ぐ。
    """
    ys = string_rows(a, n_strings)
    if not ys:
        return None
    y0, y1 = tab_band(a, ys)
    cx = cursor_x(a, y0, y1)
    if cx is None:
        return None
    gap = float(np.median(np.diff(ys))) if len(ys) > 1 else 11.0
    half = max(5, int(round(gap * 0.62)))
    notes = []
    for i, y in enumerate(ys):
        lo, hi = max(0, y - half), min(a.shape[0], y + half + 1)
        strip = a[lo:hi, cx - 60 : cx + 8]
        if strip.size == 0:
            continue
        up = cv2.resize(strip, None, fx=6, fy=6, interpolation=cv2.INTER_LANCZOS4)
        res, _ = get_ocr()(cv2.cvtColor(up, cv2.COLOR_RGB2BGR))
        if not res:
            continue
        for box, txt, conf in res:
            t = txt.strip()
            if not t.isdigit() or len(t) > 2:
                continue
            # カーソルより左（演奏中）の数字だけ採る
            sx = (box[0][0] + box[2][0]) / 2 / 6 + (cx - 60)
            if sx > cx + 2:
                continue
            notes.append(
                {
                    "string": i + 1,
                    "fret": int(t),
                    "conf": round(float(conf), 3),
                    "x": round(float(sx), 1),
                }
            )
    # 各弦について「カーソルに最も近い（手前の）数字」だけ残す
    best = {}
    for n in notes:
        s = n["string"]
        d = cx - n["x"]  # カーソル手前なら正
        if d < -2:
            continue
        if s not in best or abs(d) < abs(best[s][1]):
            best[s] = (n, d)
    out = sorted((v[0] for v in best.values()), key=lambda n: n["string"])
    return {"cursor_x": cx, "strings_y": ys, "notes": out}


def main() -> int:
    frames_dir = Path(sys.argv[1])
    truth = {}
    if len(sys.argv) > 2:
        for e in json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")):
            truth[int(e["n"])] = sorted(
                (int(x["string"]), int(x["fret"])) for x in e["notes"]
            )
    files = sorted(frames_dir.glob("*.jpg"))
    print(f"frames: {len(files)}")
    hit = miss = 0
    for fp in files:
        a = cv2.cvtColor(cv2.imread(str(fp)), cv2.COLOR_BGR2RGB)
        r = read_frame(a)
        n = int(fp.stem.split("_")[-1])
        t = truth.get(n)
        if r is None:
            print(f"  {fp.name}: 検出失敗 truth={t}")
            miss += 1
            continue
        got = sorted((x["string"], x["fret"]) for x in r["notes"])
        ok = t is not None and got == t
        hit += bool(ok)
        miss += not ok
        print(
            f"  {fp.name}: cursor_x={r['cursor_x']} got={got} truth={t} {'OK' if ok else '**NG**'}"
        )
    print(f"\n一致 {hit} / 不一致 {miss}  (一致率 {hit / max(hit + miss, 1):.1%})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
