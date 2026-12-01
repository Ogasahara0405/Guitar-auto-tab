"""抽出フレームから押さえ方ランカーの学習データを組み立てる

- フレームごとに worker.tabread でタブを読む
- **読めない動画（イベントが極端に少ない）を除外する**
  （丸囲み数字などの未対応書式がそのまま混ざるのを防ぐ）
- 同じ曲内の重複（同じ押さえ方の繰り返し）は1件にまとめる
  （1曲の同じコードが何十回も出て学習を支配するのを防ぐ）
- train_ranker が読める形式（t と notes）で書き出す

使い方:
    python -I _scratch_scripts/assemble.py _ref/pool/frames _ref/ref_added.json
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from worker.tabread import read_frame  # noqa: E402
from worker.train_ranker import OPEN_MIDI, build_events  # noqa: E402

MIN_EVENTS = 6  # これを下回る動画は書式が読めないとみなして捨てる


def key(notes):
    return tuple(sorted((int(n["string"]), int(n["fret"])) for n in notes))


def main() -> int:
    frames_dir = Path(sys.argv[1])
    out_path = Path(sys.argv[2])
    per_video = defaultdict(set)
    bad = []
    files = sorted(frames_dir.glob("*.jpg"))
    print(f"フレーム {len(files)} 枚")
    for i, fp in enumerate(files):
        vid = fp.stem.rsplit("_s", 1)[0]
        a = cv2.cvtColor(cv2.imread(str(fp)), cv2.COLOR_BGR2RGB)
        for e in read_frame(a):
            k = key(e["notes"])
            if all(1 <= s <= 6 and 0 <= f <= 22 for s, f in k):
                per_video[vid].add(k)
        if (i + 1) % 25 == 0:
            print(f"  {i+1}/{len(files)} 処理済み")

    kept = {v: ks for v, ks in per_video.items() if len(ks) >= MIN_EVENTS}
    # イベントが1件も取れなかった曲も「読めない書式」として数える
    seen = {fp.stem.rsplit("_s", 1)[0] for fp in files}
    for v in sorted(seen):
        if v not in kept:
            bad.append((v, len(per_video.get(v, ()))))
    print(f"採用した曲: {len(kept)} / 除外: {len(bad)}（全 {len(seen)} 曲中）")
    print(f"除外した曲（読めない書式）: {bad[:12]}")

    events = []
    for v, ks in sorted(kept.items()):
        for k in sorted(ks):
            events.append({"t": 0.0, "notes": [{"string": s, "fret": f} for s, f in k]})
    out_path.write_text(json.dumps(events, ensure_ascii=False, indent=1), encoding="utf-8")
    uniq = len({key(e["notes"]) for e in events})
    print(f"書き出し: {out_path}  {len(events)} 件（曲内の重複を除いた一意 {uniq}）")
    print(f"build_events で採用される件数: {len(build_events(events))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
