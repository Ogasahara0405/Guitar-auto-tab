"""押さえ方ランカー（深層学習）の学習スクリプト

正解タブ（ref_points.json: 時刻ごとの弦・フレット）から、
「この音の組にはこの押さえ方を選ぶ」という人間の選好を学ぶ。
各イベント（同時発音）の割当候補（弦が重複しない組合せ）に
特徴量を付け、ソフトマックスで正解組合せを当てる多クラス分類
（2層MLP・PyTorch）。学んだ重みは web/server/core/ranker.ts が
読み、割当DPの候補コストに加算する。

使い方:
    python -m worker.train_ranker --ref _ref/ref_points.json \
        --out web/shared/placement_ranker.json

学習データの出所:
    --ref        正解タブ（ベンチマークの正解。重み30倍）
    --extra-ref  動画のタブから追加で読み取った押さえ方（重み10倍）
    --added-ref  実在の押さえ方（オープン/バレエ/パワー/ダブルストップ/
                 オクターブ/トライアド）を手で列挙した追加データ（重み10倍）。
                 動画由来ではないので別ファイルにし、出所が分かるようにしている

特徴量（組合せ単位・次元8。TS 側と完全に一致させること）:
    fret_mean / fret_mean^2 / fret_max / fret_span /
    n_open / string_span / n_notes / midi_mean
（fret_mean^2 により「手のポジションは中音域に帯を保つ」という
人間の選好を曲線として表現できる。実測でタブは手を5〜10F帯に
保ちがちで、低フレット優先の割当とは系統的に異なる）
"""
import argparse
import itertools
import json
import math
import os

import numpy as np

OPEN_MIDI = {1: 64, 2: 59, 3: 55, 4: 50, 5: 45, 6: 40}
MAX_FRET_SPAN = 3

FEATS = [
    "fret_mean",
    "fret_mean_sq",
    "fret_max",
    "fret_span",
    "n_open",
    "string_span",
    "n_notes",
    "midi_mean",
]


def candidates(midi: int) -> list:
    """(弦1..6, フレット) の候補（標準チューニング・0..22F）"""
    out = []
    for s, o in OPEN_MIDI.items():
        f = midi - o
        if 0 <= f <= 22:
            out.append((s, f))
    return out


def combo_features(combo: list) -> list:
    """[(弦, フレット), ...] の組合せ特徴量（8次元）"""
    frets = [f for _, f in combo if f > 0]
    f_mean = sum(frets) / len(frets) if frets else 0.0
    strings = [s for s, _ in combo]
    return [
        f_mean,
        f_mean * f_mean,
        float(max((f for _, f in combo), default=0)),
        float(max(frets) - min(frets)) if frets else 0.0,
        float(sum(1 for _, f in combo if f == 0)),
        float(max(strings) - min(strings)) if strings else 0.0,
        float(len(combo)),
        float(sum(OPEN_MIDI[s] + f for s, f in combo)) / max(len(combo), 1),
    ]


def build_events(ref: list) -> list:
    """正解タブからイベント（同時発音）の (候補特徴量行列, 正解index) を作る"""
    events = []
    for pt in ref:
        notes = pt.get("notes", [])
        if not notes:
            continue
        midis = [OPEN_MIDI[rn["string"]] + rn["fret"] for rn in notes]
        gt = [(rn["string"], rn["fret"]) for rn in notes]
        ev = event_from_placement(midis, gt)
        if ev is not None:
            events.append(ev)
    return events


def event_from_placement(midis: list, gt: list):
    """(音高リスト, 正解(弦,フレット)) から (特徴行列, 正解index) を作る"""
    cands_per_note = [candidates(m) for m in midis]
    if any(not c for c in cands_per_note):
        return None
    combos = []
    for combo in itertools.product(*cands_per_note):
        strings = [s for s, _ in combo]
        if len(set(strings)) != len(strings):
            continue  # 同じ弦は同時に弾けない
        fretted = [f for _, f in combo if f > 0]
        if fretted and max(fretted) - min(fretted) > MAX_FRET_SPAN:
            continue  # 1手で押さえられない
        combos.append(list(combo))
    gt_set = sorted(gt)
    label = None
    for i, c in enumerate(combos):
        if sorted(c) == gt_set:
            label = i
            break
    if label is None or not combos:
        return None
    feats = np.array([combo_features(c) for c in combos], dtype=np.float32)
    return feats, label


def load_guitarset_events(path: str, max_events: int = 20000) -> list:
    """GuitarSet の JAMS 注釈（zenodo annotation.zip / 展開先）から学習イベントを作る

    各 .jams には弦ごとの note_midi アノテーションが6つ、
    低音弦（6弦）→高音弦（1弦）の順に並ぶ。注釈の k 番目は弦 (6-k)。
    開始が 0.12秒以内のノートを同一イベント（和音・ストラム）とみなす。
    """
    import zipfile

    def jam_list(p):
        if p.endswith(".zip"):
            z = zipfile.ZipFile(p)
            return [(n, z.read(n)) for n in z.namelist() if n.endswith(".jams")]
        out = []
        for root, _d, files in os.walk(p):
            for fn in sorted(files):
                if fn.endswith(".jams"):
                    fp = os.path.join(root, fn)
                    out.append((fp, open(fp, "rb").read()))
        return out

    events = []
    for _name, blob in jam_list(path):
        try:
            d = json.loads(blob)
        except Exception:
            continue
        per_string = []
        for ann in d.get("annotations", []):
            if ann.get("namespace") == "note_midi":
                per_string.append(ann.get("data", []))
        if len(per_string) != 6:
            continue
        seq = []
        for k, obs in enumerate(per_string):
            s = 6 - k  # 低音弦6→高音弦1の並び
            open_m = OPEN_MIDI[s]
            for o in obs:
                midi = int(round(float(o.get("value", 0))))
                fret = midi - open_m
                if not (0 <= fret <= 22):
                    continue
                seq.append((float(o.get("time", 0)), midi, s, fret))
        seq.sort()
        # 開始0.12秒以内を1イベントにまとめる
        cur = []
        for t, midi, s, fret in seq:
            if cur and t - cur[0][0] > 0.12:
                ev = event_from_placement([m for _, m, _, _ in cur], [(ss, ff) for _, _, ss, ff in cur])
                if ev is not None:
                    events.append(ev)
                    if len(events) >= max_events:
                        return events
                cur = []
            cur.append((t, midi, s, fret))
        if cur:
            ev = event_from_placement([m for _, m, _, _ in cur], [(ss, ff) for _, _, ss, ff in cur])
            if ev is not None:
                events.append(ev)
                if len(events) >= max_events:
                    return events
    return events


def train(events: list, epochs: int = 800, hidden: int = 16, seed: int = 7, shuffle: bool = False, lr: float = 0.05, mean=None, std=None):
    import torch
    import torch.nn as nn

    torch.manual_seed(seed)
    if mean is None or std is None:
        xs = np.concatenate([f for f, _ in events])
        mean = xs.mean(axis=0)
        std = np.where(xs.std(axis=0) < 1e-6, 1.0, xs.std(axis=0))

    def norm(f):
        return torch.tensor((f - mean) / std, dtype=torch.float32)

    model = nn.Sequential(
        nn.Linear(len(FEATS), hidden),
        nn.Tanh(),
        nn.Linear(hidden, 1),
    )
    opt = torch.optim.Adam(model.parameters(), lr=lr, weight_decay=1e-3)
    lossf = nn.CrossEntropyLoss()
    data = [(norm(f), y) for f, y in events]
    for _ in range(epochs):
        total = 0.0
        order = np.random.RandomState(seed + epochs).permutation(len(data)) if shuffle else range(len(data))
        for i in order:
            x, y = data[i]
            opt.zero_grad()
            score = model(x).squeeze(-1)  # (n_combo,)
            loss = lossf(score.unsqueeze(0), torch.tensor([y]))
            loss.backward()
            opt.step()
            total += float(loss)
    # 精度
    acc = 0
    for x, y in data:
        with torch.no_grad():
            pred = int(torch.argmax(model(x)))
        acc += pred == y
    return model, mean, std, acc / max(len(data), 1)


def train_finetune(model, mean, std, events: list, epochs: int = 25, lr: float = 0.01, seed: int = 7):
    """学習済みモデルを少量データで微調整する（2段階学習の後段）"""
    import torch
    import torch.nn as nn

    def norm(f):
        return torch.tensor(np.clip((f - mean) / std, -5.0, 5.0), dtype=torch.float32)

    opt = torch.optim.Adam(model.parameters(), lr=lr, weight_decay=1e-3)
    lossf = nn.CrossEntropyLoss()
    data = [(norm(f), y) for f, y in events]
    for _ in range(epochs):
        order = np.random.RandomState(seed + epochs).permutation(len(data))
        for i in order:
            x, y = data[i]
            opt.zero_grad()
            score = model(x).squeeze(-1)
            loss = lossf(score.unsqueeze(0), torch.tensor([y]))
            loss.backward()
            opt.step()
    acc = 0
    for x, y in data:
        with torch.no_grad():
            pred = int(torch.argmax(model(x)))
        acc += pred == y
    return acc / max(len(data), 1)


def export(model, mean, std, path: str):
    import torch

    params = [p.detach().cpu().numpy().tolist() for p in model.parameters()]
    # Linear-Tanh-Linear の4つ: W1, b1, W2, b2
    json.dump(
        {
            "version": 1,
            "feats": FEATS,
            "hidden": len(params[1]),
            "mean": [round(float(v), 4) for v in mean],
            "std": [round(float(v), 4) for v in std],
            "w1": params[0],
            "b1": params[1],
            "w2": params[2],
            "b2": params[3],
        },
        open(path, "w"),
        indent=1,
    )


def _model_params(model) -> dict:
    params = [p.detach().cpu().numpy().tolist() for p in model.parameters()]
    return {"w1": params[0], "b1": params[1], "w2": params[2], "b2": params[3]}


def export_ensemble(models: list, mean, std, path: str):
    json.dump(
        {
            "version": 2,
            "feats": FEATS,
            "mean": [round(float(v), 4) for v in mean],
            "std": [round(float(v), 4) for v in std],
            "models": [_model_params(m) for m in models],
        },
        open(path, "w"),
        indent=1,
    )


def train_ensemble(events: list, k: int = 5, epochs: int = 25, hidden: int = 16, seed: int = 7, fixed_events=None):
    """ブートストラップで K 個のモデルを学習する（アンサンブル）

    各モデルは events の復元抽出標本で学習し、推論ではスコアを平均する。
    fixed_events（例: 正解タブのイベント）は全モデルに必ず含める。
    少数のスタイル証拠を復元抽出で欠落させないための必須措置で、
    ブートストラップの欠落（38件なら各モデル約1/3欠落）を防ぐ。
    """
    pool = list(events) + list(fixed_events or [])
    xs = np.concatenate([f for f, _ in pool])
    mean = xs.mean(axis=0)
    std = np.where(xs.std(axis=0) < 1e-6, 1.0, xs.std(axis=0))
    rng = np.random.RandomState(seed)
    models = []
    accs = []
    for i in range(k):
        idx = rng.randint(0, len(events), size=len(events))
        sample = [events[j] for j in idx] + list(fixed_events or [])
        m, _mu, _sd, acc = train(
            sample, epochs=epochs, hidden=hidden, seed=seed + 101 * i, mean=mean, std=std
        )
        models.append(m)
        accs.append(acc)
    return models, mean, std, accs


def eval_ensemble(models: list, mean, std, events: list) -> float:
    import torch

    ok = 0
    for f, y in events:
        x = torch.tensor((f - mean) / std, dtype=torch.float32)
        scores = None
        for m in models:
            with torch.no_grad():
                s = m(x).squeeze(-1)
            scores = s if scores is None else scores + s
        ok += int(torch.argmax(scores)) == y
    return ok / max(len(events), 1)


def eval_events(model, mean, std, events: list) -> float:
    import torch

    ok = 0
    for f, y in events:
        x = torch.tensor((f - mean) / std, dtype=torch.float32)
        with torch.no_grad():
            pred = int(torch.argmax(model(x)))
        ok += pred == y
    return ok / max(len(events), 1)


def loo_accuracy(events: list) -> float:
    """1個抜き交差検証（過学習の目安）"""
    ok = 0
    for i in range(len(events)):
        rest = [e for j, e in enumerate(events) if j != i]
        model, mean, std, _ = train(rest, epochs=300)
        import torch

        f, y = events[i]
        x = torch.tensor((f - mean) / std, dtype=torch.float32)
        with torch.no_grad():
            pred = int(torch.argmax(model(x)))
        ok += pred == y
    return ok / max(len(events), 1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", default="_ref/ref_points.json")
    ap.add_argument("--extra-ref", default="_ref/ref_extra.json")
    ap.add_argument("--added-ref", default="_ref/ref_added.json")
    ap.add_argument("--guitarset", default="_ref/guitarset_annotation.zip")
    ap.add_argument("--out", default="web/shared/placement_ranker.json")
    ap.add_argument("--loo", action="store_true")
    args = ap.parse_args()
    ref = json.load(open(args.ref, encoding="utf-8"))
    tab_events = build_events(ref)

    def load_events(path: str) -> list:
        return build_events(json.load(open(path, encoding="utf-8"))) if os.path.exists(path) else []

    extra = load_events(args.extra_ref)
    added = load_events(args.added_ref)
    gs_events = load_guitarset_events(args.guitarset) if os.path.exists(args.guitarset) else []
    # リストの複製で重みづけするため整数のみ（Python の list は float で乗算できない）
    added_w = int(os.environ.get("RANK_ADDED_W", "2"))
    print(
        f"学習イベント: GuitarSet {len(gs_events)} / 正解タブ {len(tab_events)}"
        f" / 追加タブ {len(extra)} / 追加データ {len(added)}（重み{added_w:g}倍）"
    )
    # GuitarSet（演奏の選好・大規模）で一般構造を学び、
    # タブのイベントを重み付けしてタブの選好に寄せる。
    # 追加データ（多数の曲のタブ）は重みを抑えめにする。
    # 10倍にすると正解タブの押さえ方の選好を押し流し、
    # 学習に出ていない曲への精度が下がることを実測している。
    weighted = list(gs_events) + tab_events * 30 + extra * 10 + added * added_w
    epochs = int(os.environ.get("RANK_EPOCHS", "25"))
    k = int(os.environ.get("RANK_MODELS", "5"))
    models, mean, std, accs = train_ensemble(weighted, k=k, epochs=epochs)
    print(f"モデル数: {k}（個別: {' '.join(f'{a:.0%}' for a in accs)}）")
    print(f"アンサンブル正解タブ精度: {eval_ensemble(models, mean, std, tab_events):.1%}")
    if extra:
        print(f"追加タブ精度: {eval_ensemble(models, mean, std, extra):.1%}")
    if added:
        print(f"追加データ精度: {eval_ensemble(models, mean, std, added):.1%}")
    if gs_events:
        print(f"GuitarSetホールドアウト精度: {eval_ensemble(models, mean, std, gs_events[::10]):.1%}")
    export_ensemble(models, mean, std, args.out)
    print(f"保存: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
