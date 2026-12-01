"""押さえ方ランカー（placement_ranker.json）の精度を評価する（開発用）

学習済みの重みファイルを読み、正解タブ/追加タブ/追加データに対する
「正しい押さえ方を選べる割合」を出す。学習（worker/train_ranker.py）と
独立に走るので、学習の実行間の揺らぎとデータ追加の効果を切り分けられる。

推論は numpy だけで行う（PyTorch 不要）。エクスポート形式は
2層 MLP（Tanh）で、web/server/core/ranker.ts の計算と同型。

使い方:
    python tests/eval_ranker.py _ref/placement_ranker.baseline.json \\
        _ref/placement_ranker.with_added.json \\
        [--ref _ref/ref_points.json] [--extra-ref _ref/ref_extra.json]
"""
import argparse
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from worker.train_ranker import build_events  # noqa: E402


def load_ensemble(path: str):
    """エクスポート済み重みを (モデル群, mean, std) として読む（v1 単体にも対応）"""
    d = json.load(open(path, encoding="utf-8"))
    mean = np.asarray(d["mean"], dtype=np.float32)
    std = np.asarray(d["std"], dtype=np.float32)
    models = d.get("models") or [
        {"w1": d["w1"], "b1": d["b1"], "w2": d["w2"], "b2": d["b2"]}
    ]
    return models, mean, std


def model_score(m: dict, x: np.ndarray) -> np.ndarray:
    """1モデルのスコア (n_combo,)。x は正規化済み (n_combo, n_feats)"""
    w1 = np.asarray(m["w1"], dtype=np.float32)
    b1 = np.asarray(m["b1"], dtype=np.float32)
    w2 = np.asarray(m["w2"], dtype=np.float32)
    b2 = np.asarray(m["b2"], dtype=np.float32)
    h = np.tanh(x @ w1.T + b1)
    return (h @ w2.T + b2).reshape(-1)


def accuracy(models: list, mean, std, events: list) -> float:
    if not events:
        return float("nan")
    ok = 0
    for feats, y in events:
        x = (feats - mean) / std
        scores = sum(model_score(m, x) for m in models)
        ok += int(np.argmax(scores)) == y
    return ok / len(events)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("weights", nargs="+", help="placement_ranker.json（複数指定で比較）")
    ap.add_argument("--ref", default="_ref/ref_points.json")
    ap.add_argument("--extra-ref", default="_ref/ref_extra.json")
    ap.add_argument("--added-ref", default="_ref/ref_added.json")
    args = ap.parse_args()

    def load_events(path):
        return build_events(json.load(open(path, encoding="utf-8"))) if os.path.exists(path) else []

    sets = {
        "正解タブ": load_events(args.ref),
        "追加タブ": load_events(args.extra_ref),
        "追加データ": load_events(args.added_ref),
    }
    width = max(len(os.path.basename(w)) for w in args.weights)
    print(f"{'重み':<{width}}  " + "  ".join(f"{k}({len(v)})" for k, v in sets.items()))
    for w in args.weights:
        models, mean, std = load_ensemble(w)
        cells = [f"{accuracy(models, mean, std, e):.1%}" if e else "  - " for e in sets.values()]
        print(f"{os.path.basename(w):<{width}}  " + "  ".join(f"{c:>8}" for c in cells))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
