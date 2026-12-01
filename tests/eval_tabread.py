"""タブ読み取り（worker/tabread.py）の精度を、手書きの正解と突き合わせて測る

正解: {"x": ピクセル, "notes": [{"string","fret"},...]} の配列
      （フレーム上のx座標と、上から数えた弦番号）

使い方:
    python tests/eval_tabread.py _ref/cand/xxx.png _ref/gt_xxx.json

出力: イベント一致率・音単位の正答率・弦/フレット別の誤り内訳
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from worker.tabread import read_frame  # noqa: E402

MATCH_TOL = 30  # x の許容差（ピクセル）


def key(notes):
    return tuple(sorted((int(n["string"]), int(n["fret"])) for n in notes))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("truth")
    ap.add_argument("--tol", type=float, default=MATCH_TOL)
    ap.add_argument("--xmax", type=float, default=None,
                    help="正解がこの x までしか無いとき、これより右の読み取りは数えない")
    ap.add_argument("--xmin", type=float, default=None,
                    help="正解がこの x 以降にしか無いとき、これより左の読み取りは数えない")
    args = ap.parse_args()

    a = cv2.cvtColor(cv2.imread(args.image), cv2.COLOR_BGR2RGB)
    got = read_frame(a)
    truth = json.loads(Path(args.truth).read_text(encoding="utf-8"))
    if args.xmin is not None:
        got = [g for g in got if g["x"] >= args.xmin]
    if args.xmax is not None:
        got = [g for g in got if g["x"] <= args.xmax]

    print(f"正解 {len(truth)} イベント / 読み取り {len(got)} イベント")
    # 正解の x は画像からの目測なので正確ではない。両者とも左→右順に
    # 並んでいるので、x ではなく順序で対応付ける。
    ev_ok = 0
    note_tp = note_fp = note_fn = 0
    str_err = fret_err = 0
    for k in range(max(len(truth), len(got))):
        t = truth[k] if k < len(truth) else None
        g = got[k] if k < len(got) else None
        if t is None:
            print(f"  #{k} 余り        読={key(g['notes'])}  x={g['x']}")
            note_fp += len(g["notes"])
            continue
        if g is None:
            print(f"  #{k} 未検出      正={key(t['notes'])}")
            note_fn += len(t["notes"])
            continue
        tk, gk = key(t["notes"]), key(g["notes"])
        if tk == gk:
            ev_ok += 1
            note_tp += len(tk)
            print(f"  #{k} OK          {gk}")
            continue
        print(f"  #{k} NG          読={gk}  正={tk}  (x差 {g['x'] - t['x']:+.0f})")
        tset, gset = set(tk), set(gk)
        note_tp += len(tset & gset)
        note_fp += len(gset - tset)
        note_fn += len(tset - gset)
        t_by_s = {s: f for s, f in tk}
        g_by_s = {s: f for s, f in gk}
        for s in set(t_by_s) & set(g_by_s):
            if t_by_s[s] != g_by_s[s]:
                fret_err += 1
        str_err += len(set(t_by_s) - set(g_by_s))
    print()
    print(f"イベント一致: {ev_ok}/{len(truth)}  ({ev_ok / max(len(truth), 1):.1%})")
    prec = note_tp / max(note_tp + note_fp, 1)
    rec = note_tp / max(note_tp + note_fn, 1)
    print(f"音  正答率: precision {prec:.1%} / recall {rec:.1%}   (TP {note_tp} FP {note_fp} FN {note_fn})")
    print(f"内訳: 弦違い {str_err} / フレット違い {fret_err}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
