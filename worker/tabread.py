"""タブ譜付き「弾いてみた」動画のフレームから押さえ方イベントを読み取る

タブ譜では**同じ x に縦に積もった数字が同時発音**になる。したがって
カーソルの位置を追わなくても、フレーム1枚のタブ全体を読めば
（時刻の無い）押さえ方イベントが何件も取れる。押さえ方ランカーの
学習（worker/train_ranker.py）は t を使わないのでこれで十分。

手順:
  1. 画面下部から数字らしい連結成分を切り出す
     （弦線は横に長いので形態学で消す。「10」など桁数の多い数は
       近接する字を1つに束ねる）
  2. **数字の無い x 範囲**で弦線（細い横線）を探す。線は白地に対し
     11程度しか暗くないので、上下3pxとの差の**割合**で判定する
  3. 最も「等間隔に連続する」候補列を弦線6本とみなす
  4. 弦線の内側に切り詰めて数字を切り出し直し（これで直下の符尾と
     連結しない）、最も近い弦行に割り当てる
  5. x 区間が重なる数字を列（=同時発音）にまとめ、1列を1イベントに
  6. 各数を rapidocr で1字ずつ読む（余白を敷いて文字領域として見せる）

使い方:
    python -m worker.tabread _ref/cand/xxx.png [more.png ...]
    python -m worker.tabread --json _ref/cand/*.png > events.json
"""
from __future__ import annotations

import argparse
import json
import sys

import cv2
import numpy as np

# 数字らしい連結成分の大きさ（ピクセル）。動画解像度が720p前提の目安。
GLYPH_H = (8, 26)
GLYPH_W = (3, 24)
GLYPH_AREA = 22

# ギターの実用範囲。これを外れる読み取りは OCR の誤りとして捨てる。
MAX_FRET = 22

_OCR = None


def _get_ocr():
    global _OCR
    if _OCR is None:
        from rapidocr_onnxruntime import RapidOCR

        _OCR = RapidOCR()
    return _OCR


# ---------- 2. 数字ブロブ ----------
def digit_boxes(a: np.ndarray, y_range=None) -> list[tuple[int, int, int, int]]:
    """(x, y, w, h) を y昇順で返す。弦線などの横長成分は取り除く。

    y_range を渡すと、その縦範囲だけを見る。弦線の間隔が狭い動画では
    数字が直下の音価記号（符尾）と連結して塊が巨大化するため、
    弦線の内側へ切り詰めてから切り出すのが要る。
    """
    h, w = a.shape[:2]
    # 既定は画面下部の広めの範囲。タブ帯の検出に弦線検出を使うと
    # 循環になるため、ここでは決め打ちにしておく。
    y_lo, y_hi = (int(h * 0.42), h) if y_range is None else (int(y_range[0]), int(y_range[1]))
    sub = a[max(0, y_lo) : min(h, y_hi)]
    lum = sub.max(axis=2)
    # 背景の推定は常に画面下部全体で行う。切り詰めた範囲で推定すると
    # 2値化の閾値が変わり、同じ数字が1桁に割れたり逆に検出されたりする。
    bg = float(np.median(a[int(h * 0.42) :].max(axis=2)))
    if bg >= 128:
        bw = (lum < bg - 45).astype(np.uint8) * 255  # 白地に黒文字
    else:
        bw = (lum > bg + 45).astype(np.uint8) * 255  # 黒地に白文字

    # 弦線・横罫は数字よりずっと横に長いので開で拾って引く
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(15, w // 8), 1))
    ruled = cv2.morphologyEx(bw, cv2.MORPH_OPEN, hk)
    bw = cv2.subtract(bw, ruled)

    n, _lab, stats, _ = cv2.connectedComponentsWithStats(bw, 8)
    out = []
    for i in range(1, n):
        x, y, cw, ch, area = stats[i]
        if not (GLYPH_H[0] <= ch <= GLYPH_H[1] and GLYPH_W[0] <= cw <= GLYPH_W[1]):
            continue
        if area < GLYPH_AREA:
            continue
        out.append((int(x), y_lo + int(y), int(cw), int(ch)))
    out.sort(key=lambda b: (b[1], b[0]))
    return out


# ---------- 3. 弦行 ----------
def staff_rows(a: np.ndarray, boxes, n: int = 6):
    """弦線（タブの横線）の y を n 本返す。上が string 1。

    弦線は画面幅いっぱいに走るので、**数字の無い x 範囲だけ**を見れば
    数字と混ざらずに拾える。最も等間隔に連続する候補列を弦線とみなす。
    n 本そろわない場合は空を返す（何本かしか見えないと、その列が
    弦のどの段かが決まらず、弦番号がずれた誤ったラベルになるため）。
    """
    h, w = a.shape[:2]
    lum = a.max(axis=2).astype(np.int16)
    mask = np.ones(w, bool)
    for x, y, bw, bh in boxes:
        mask[max(0, x - 5) : x + bw + 5] = False
    # 弦線は白地に対し11程度しか暗くない細線。上下3pxとの差をとって
    # 「割合」で判定する（最長ランだと線の濃淡むらで千切れてしまう）。
    lo_y = int(h * 0.42)
    cands = []
    for y in range(lo_y + 3, h - 3):
        ref = (lum[y - 3] + lum[y + 3]) / 2.0
        dev = np.abs(lum[y] - ref) > 5
        dev = dev[mask] if mask.sum() > 50 else dev
        if dev.size >= 50 and float(dev.mean()) > 0.55:
            cands.append(y)
    if not cands:
        return []
    groups = [[cands[0]]]
    for y in cands[1:]:
        (groups[-1].append(y) if y - groups[-1][-1] <= 3 else groups.append([y]))
    ys = [float(np.mean(g)) for g in groups]
    if len(ys) < 2:
        return ys

    # 最も「等間隔に連続する」候補列を弦線とみなす。
    # グリッド原点を全列挙して採点する方法は、外れた原点が偶然
    # 高く評価されることがあった。連続する列を選ぶほうが頑健。
    best_seg, best_score = [ys[0]], -1.0
    for i in range(len(ys)):
        for j in range(i + 1, len(ys) + 1):
            seg = ys[i:j]
            if len(seg) < 2:
                continue
            d = float(np.median(np.diff(seg)))
            if d <= 2:
                continue
            spread = float(np.std(np.diff(seg)) / d)
            score = len(seg) - spread * 3
            if score > best_score:
                best_seg, best_score = seg, score
    d = float(np.median(np.diff(best_seg))) if len(best_seg) > 1 else 12.0
    # 見えた線の並びから n 本ぶんのグリッドを起こす。末尾が足りない
    # （=n 本そろわない）ときは弦の段が特定できないので空を返す。
    out = [best_seg[0] + k * d for k in range(n)]
    return out if out[-1] <= best_seg[-1] + d * 0.6 else []


def _cluster_y(boxes, gap: float = 7.0):
    if not boxes:
        return []
    groups = [[boxes[0]]]
    for b in boxes[1:]:
        if b[1] + b[3] / 2 - np.mean([g[1] + g[3] / 2 for g in groups[-1]]) <= gap:
            groups[-1].append(b)
        else:
            groups.append([b])
    return [(float(np.mean([b[1] + b[3] / 2 for b in g])), g) for g in groups]


# ---------- 3.5 桁の結合 ----------
def merge_digits(boxes, gap: float = 5.0):
    """同じ行で近接する数字の塊を1つの数に束ねる。

    連結成分では「10」が「1」と「0」に分かれるため、行をまたいで
    まとめる前に x が近い数字を1つの数として扱う。
    """
    out = []
    for grp in _cluster_y(boxes, gap=4.0):
        items = sorted(grp[1], key=lambda b: b[0])
        cur = [items[0]]
        for b in items[1:]:
            prev = cur[-1]
            if b[0] - (prev[0] + prev[2]) <= gap:
                cur.append(b)
            else:
                out.append(_union(cur))
                cur = [b]
        out.append(_union(cur))
    out.sort(key=lambda b: (b[1], b[0]))
    return out


def _union(boxes):
    x = min(b[0] for b in boxes)
    y = min(b[1] for b in boxes)
    x2 = max(b[0] + b[2] for b in boxes)
    y2 = max(b[1] + b[3] for b in boxes)
    return (x, y, x2 - x, y2 - y)


# ---------- 4. 列（同時発音） ----------
def columns(boxes, tol: float = 7.0):
    """x が重なる数字を1列（=同時発音）にまとめる → [[box, ...], ...] x昇順

    中心距離ではなく x 区間の重なりで見る。「10」は2桁で幅が広く、
    1桁の数字より中心がずれるため、中心比較だと1つのコードが
    複数の列に分裂する。
    """
    if not boxes:
        return []
    items = sorted(boxes, key=lambda b: b[0])
    groups = [[items[0]]]
    right = items[0][0] + items[0][2]
    for b in items[1:]:
        if b[0] <= right + tol * 0.35:
            groups[-1].append(b)
            right = max(right, b[0] + b[2])
        else:
            groups.append([b])
            right = b[0] + b[2]
    return groups


# ---------- 5. 1字OCR ----------
def read_number(a: np.ndarray, box):
    """数字1字を読む。

    rapidocr は文字領域検出→認識の2段なので、1字だけの小さな断片では
    検出段が何も返さない。そこで周囲に余白を敷いて「文字がある領域」
    として見せる。1回で確信が取れない場合は拡大率と余白を変えて
    読み直し、最も確信の高い結果を採る。確信が高ければその場で抜ける。
    """
    best = None
    for scale, pad in ((4, 8), (6, 10), (4, 14), (3, 6), (8, 8)):
        v, conf = _read_once(a, box, scale, pad)
        if v is None:
            continue
        if best is None or conf > best[1]:
            best = (v, conf)
        if conf >= 0.98:
            break
    return best if best is not None else (None, 0.0)


def _read_once(a: np.ndarray, box, scale: int, pad: int):
    x, y, w, h = box
    crop = a[max(0, y - 2) : y + h + 2, max(0, x - 2) : x + w + 2]
    if crop.size == 0:
        return None, 0.0
    canvas = np.full((crop.shape[0] + pad * 2, crop.shape[1] + pad * 2, 3), 255, np.uint8)
    canvas[pad : pad + crop.shape[0], pad : pad + crop.shape[1]] = crop
    up = cv2.resize(canvas, None, fx=scale, fy=scale, interpolation=cv2.INTER_LANCZOS4)
    res, _ = _get_ocr()(cv2.cvtColor(up, cv2.COLOR_RGB2BGR))
    if not res:
        return None, 0.0
    txt, conf = max(((r[1], r[2]) for r in res), key=lambda t: t[1])
    t = str(txt).strip()
    if not (t.isdigit() and len(t) <= 2):
        return None, float(conf)
    v = int(t)
    # 6/9 は字形の上下の偏りで決める方が OCR より頼りになる。
    # 6 は丸い部分が下（下寄り）、9 は上。8 まで含めた3値判定は
    # かえって誤りを増やしたので、ここは 6 と 9 の見分けだけにする。
    # 2桁と出たが字幅が1桁ぶんしかない場合も、同じ判定に落とす。
    if v in (6, 9) or (len(t) == 2 and w < 12):
        r = _ink_ratio(a, box)
        if r is not None:
            if r > 1.15:
                v = 6
            elif r < 0.87:
                v = 9
    return v, float(conf)


def _ink_ratio(a: np.ndarray, box):
    """グリフの下半分/上半分の墨量比。6 は下寄り、9 は上寄り。

    弦線が字を横切るので取り除いてから測る（実測で 6 は 2.3〜3.2、
    9 は 0.4〜0.7）。重心では分離できなかった。
    """
    x, y, w, h = box
    crop = a[y : y + h, x : x + w]
    if crop.size == 0 or h < 4:
        return None
    lum = crop.max(axis=2)
    bg = float(np.median(lum))
    ink = ((lum < bg - 40) if bg >= 128 else (lum > bg + 40)).astype(np.uint8)
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(5, w // 2), 1))
    ink = cv2.subtract(ink, cv2.morphologyEx(ink, cv2.MORPH_OPEN, hk))
    rows = ink.sum(axis=1).astype(float)
    top = float(rows[: h // 2].sum())
    bot = float(rows[h // 2 :].sum())
    return None if top <= 0 else bot / top


# ---------- 組み立て ----------
def read_frame(a: np.ndarray, n_strings: int = 6) -> list[dict]:
    """フレーム1枚から押さえ方イベントの列を返す（x昇順=演奏順）"""
    if a.ndim == 2:
        a = cv2.cvtColor(a, cv2.COLOR_GRAY2RGB)
    # 1段目: 弦線の位置をざっくり掴む
    rough = merge_digits(digit_boxes(a))
    if not rough:
        return []
    staff = staff_rows(a, rough, n_strings)
    if not staff:
        return []
    gap = float(np.median(np.diff(staff))) if len(staff) > 1 else 12.0
    # 2段目: 弦線の内側だけに切り詰めて数字を切り出す。
    # これで直下の符尾との連結が起きない。
    boxes = merge_digits(digit_boxes(a, y_range=(staff[0] - gap * 0.7, staff[-1] + gap * 0.7)))
    if not boxes:
        return []
    keep = []
    for b in boxes:
        cy = b[1] + b[3] / 2
        k = int(np.argmin([abs(cy - y) for y in staff]))
        if abs(cy - staff[k]) <= gap * 0.55:
            keep.append((k + 1, b))
    if not keep:
        return []
    by_box = {b: s for s, b in keep}
    events = []
    for col in columns([b for _s, b in keep], tol=gap * 0.5):
        notes = []
        for b in col:
            s = by_box[b]
            fret, _conf = read_number(a, b)
            if fret is None or fret > MAX_FRET or any(n["string"] == s for n in notes):
                continue
            notes.append({"string": int(s), "fret": int(fret)})
        if notes:
            notes.sort(key=lambda n: n["string"])
            events.append({"notes": notes, "x": round(float(np.mean([_cx(b) for b in col])), 1)})
    events.sort(key=lambda e: e["x"])
    return events


def _cx(b):
    return b[0] + b[2] / 2


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("images", nargs="+")
    ap.add_argument("--json", action="store_true", help="結果をJSONで標準出力する")
    args = ap.parse_args()

    all_events = []
    for p in args.images:
        a = cv2.cvtColor(cv2.imread(p), cv2.COLOR_BGR2RGB)
        ev = read_frame(a)
        all_events.append({"frame": p, "events": ev})
        if not args.json:
            print(f"{p}: {len(ev)} イベント")
            for e in ev:
                print("   ", e["notes"])
    if args.json:
        json.dump(all_events, sys.stdout, ensure_ascii=False)
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
