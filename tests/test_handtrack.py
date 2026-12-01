"""worker/handtrack.py のテスト（純関数・フォールバック）

MediaPipe / supervision が無くても実行できる（純関数とフォールバックを確認）。
手の実検出の精度はベンチマーク（tests/compare_tab.py）で評価する。
"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from worker import handtrack, video  # noqa: E402

# 斜めネック（25度）の校正フィクスチャ（gate.spec.ts のものと同型）
FMAP = {
    "a": 100.0,
    "b": 300.0,
    "w": 480,
    "h": 320,
    "cx": 80.0,
    "cy": 80.0,
    "dx": 0.9063,
    "dy": 0.4226,
    "inliers": 9,
    "residual": 0.3,
}


def point_at(u: float, v: float = 0.0):
    """指板軸上の座標 u（ピクセル）と垂直オフセット v から正規化フレーム座標を作る"""
    xm = FMAP["cx"] + FMAP["dx"] * u - FMAP["dy"] * v
    ym = FMAP["cy"] + FMAP["dy"] * u + FMAP["dx"] * v
    return xm / FMAP["w"], ym / FMAP["h"]


def test_transforms():
    # 逆スケールが video._scale_u の逆になっている
    for n in (0, 3, 7, 12, 17, 22):
        r = video._scale_u(n)
        assert abs(handtrack.inverse_scale_u(r) - n) < 1e-9, f"逆変換が不一致: {n}"

    # フレット位置を正確に打つとそのフレットが返る
    for n in (3, 7, 12, 17):
        u = FMAP["a"] + FMAP["b"] * video._scale_u(n)
        x, y = point_at(u)
        got = handtrack.fret_from_norm(x, y, FMAP)
        assert got == n, f"フレット {n} の推定が不一致: {got}"

    # 範囲外（ナットより前 / スケール長の75%超 / フレット22超）は None
    x, y = point_at(FMAP["a"] - 10.0)
    assert handtrack.fret_from_norm(x, y, FMAP) is None, "ナットより前を弾けていない"
    x, y = point_at(FMAP["a"] + 0.80 * FMAP["b"])
    assert handtrack.fret_from_norm(x, y, FMAP) is None, "ブリッジ寄りを弾けていない"
    assert handtrack.fret_from_norm(0.5, 0.5, None) is None, "fmap 無しでフレットを出した"
    print("test_transforms OK")


def test_lanes():
    # 6本の弦（等間隔の垂直オフセット）が6レーンに束ねられる
    vals = [10.0 * i + (0.4 if i % 2 else -0.4) for i in range(6)]
    centers = handtrack.cluster_lanes(vals)
    assert len(centers) == 6, f"レーン数が不正: {centers}"
    for i, v in enumerate(vals):
        rank = handtrack.lane_rank_of(v, centers)
        assert rank == [i, 6], f"レーン順位が不一致: {v} -> {rank}"
    assert handtrack.lane_rank_of(999.0, centers)[0] == 5, "端のレーン割当が不正"
    assert handtrack.cluster_lanes([5.0]) == [], "1点からレーンを作った"
    print("test_lanes OK")


def test_gap_fill():
    samples = [
        {"t": 0.000, "fretting": {"x": 0.2, "y": 0.3, "fret": 5, "string_lane": 1, "string_lanes": 6, "conf": 0.9}, "picking": None},
        {"t": 0.375, "fretting": {"x": 0.4, "y": 0.5, "fret": 7, "string_lane": 2, "string_lanes": 6, "conf": 0.9}, "picking": None},
        {"t": 1.250, "fretting": {"x": 0.6, "y": 0.7, "fret": 9, "string_lane": 3, "string_lanes": 6, "conf": 0.9}, "picking": None},
    ]
    out = handtrack.gap_fill(samples, fps=8.0)
    ts = [s["t"] for s in out]
    # 0.375秒の短いギャップ（0.125, 0.25）は補間される
    assert 0.125 in ts and 0.25 in ts, f"短い欠測が補間されていない: {ts}"
    # 0.875秒の長いギャップは補間されない
    assert all(abs(t - 0.5) > 0.01 for t in ts), f"長い欠測まで補間した: {ts}"
    mid = next(s for s in out if abs(s["t"] - 0.125) < 0.01)
    assert 0.2 < mid["fretting"]["x"] < 0.35, f"補間値が不正: {mid}"
    assert mid["fretting"]["conf"] < 0.9, "補間点の conf が減衰していない"
    print("test_gap_fill OK")


def test_classify_roles():
    # 指板へ投影できる観測が多いトラックが押弦手になる
    def pt(x, y):
        return {"t": 0.0, "x": x, "y": y, "conf": 0.8}

    u = FMAP["a"] + FMAP["b"] * video._scale_u(7)
    fx, fy = point_at(u)
    tracks = {
        1: [pt(fx, fy) for _ in range(5)],          # 押弦手（指板上）
        2: [pt(0.05, 0.95) for _ in range(5)],      # ピッキング手（指板外）
    }
    roles = handtrack.classify_roles(tracks, FMAP, None)
    assert roles == {1: "fretting", 2: "picking"}, f"役割分類が不正: {roles}"
    # fmap が無くてもクラッシュせず分類する
    roles = handtrack.classify_roles(tracks, None, (0.3, 0.6))
    assert set(roles.values()) == {"fretting", "picking"}
    print("test_classify_roles OK")


def test_fallback():
    # mediapipe 未導入・解析不能時は None を返し、パイプラインを壊さない
    saved = handtrack.HANDS_AVAILABLE
    try:
        handtrack.HANDS_AVAILABLE = False
        assert handtrack.analyze_hands("no_such_file.mp4", FMAP, None) is None, "未導入時に None を返さない"
    finally:
        handtrack.HANDS_AVAILABLE = saved
    # 映像で無い入力も None
    assert handtrack.analyze_hands("requirements.txt", FMAP, None) is None, "映像外で None を返さない"
    # video.analyze_play の戻り値に hands キーが在る（無ければ None）
    import numpy as np
    import soundfile as sf
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        wav = os.path.join(td, "t.wav")
        sr = 22050
        t = np.arange(sr) / sr
        sf.write(wav, 0.2 * np.sin(2 * np.pi * 440 * t), sr)
        play = video.analyze_play(wav)
    if play is not None:
        assert "hands" in play, "play に hands キーが無い"
    print("test_fallback OK")


def test_fit_fret_map():
    # 既知の校正（a=100, b=300, 25度の軸）から合成した観測で復元できる
    import numpy as np

    rng = np.random.default_rng(7)
    a0, b0 = 100.0, 300.0
    th = np.deg2rad(25.0)
    d = (np.cos(th), np.sin(th))
    c = (240.0, 120.0)
    pairs = []
    notes = []
    frets_true = []
    opens = {1: 64, 2: 59, 3: 55, 4: 50, 5: 45, 6: 40}
    t = 0.0
    for _ in range(90):
        s = int(rng.integers(1, 7))
        f = int(rng.integers(1, 16))
        midi = opens[s] + f
        u = a0 + b0 * (1 - 2 ** (-f / 12)) + rng.normal(0, 2.0)
        v = rng.normal(0, 4.0)
        xm = c[0] + d[0] * u - d[1] * v
        ym = c[1] + d[1] * u + d[0] * v
        pairs.append((xm / 480.0, ym / 320.0, midi))
        frets_true.append(f)
        notes.append({"start": t, "end": t + 0.3, "midi": midi, "tone": 1.0})
        t += 0.5
    hands = {
        "fps": 8,
        "frames": 100,
        "samples": [
            {"t": n["start"] + 0.05, "fretting": {"x": p[0], "y": p[1], "fret": None,
             "string_lane": None, "string_lanes": None, "conf": 0.9}, "picking": None}
            for n, p in zip(notes, pairs)
        ],
    }
    fmap = handtrack.fit_fret_map(hands, notes)
    assert fmap is not None, "自己校正が失敗した"
    assert abs(fmap["b"] - b0) < 35, f"スケール長が不正: {fmap['b']}"
    assert fmap["inliers"] >= 60, f"インライアが少ない: {fmap['inliers']}"
    assert fmap["residual"] < 0.5, f"残差が大きい: {fmap['residual']}"
    assert abs(fmap["dx"] - np.cos(th)) < 0.05, f"軸方向が不正: {fmap['dx']}, {fmap['dy']}"
    # ラウンドトリップ: 校正済み座標系で合成したフレットが元の値に戻る
    # （a は PCA 中心基準の座標なので、絶対値ではなく復元精度で確認する）
    hits = 0
    for (x, y, midi), f_true in zip(pairs, frets_true):
        got = handtrack.fret_from_norm(x, y, fmap)
        if got is not None and abs(got - f_true) <= 1:
            hits += 1
    assert hits >= int(0.8 * len(pairs)), f"復元できたフレットが少ない: {hits}/{len(pairs)}"

    # ノイズのみの観測では None（誤った校正で割当を壊さない）
    junk = {
        "fps": 8,
        "frames": 100,
        "samples": [
            {"t": i * 0.5, "fretting": {"x": float(rng.random()), "y": float(rng.random()),
             "fret": None, "string_lane": None, "string_lanes": None, "conf": 0.9}, "picking": None}
            for i in range(60)
        ],
    }
    jnotes = [{"start": i * 0.5, "end": i * 0.5 + 0.3, "midi": int(rng.integers(40, 88)), "tone": 1.0}
              for i in range(60)]
    assert handtrack.fit_fret_map(junk, jnotes) is None, "ノイズで校正を作った"
    print("test_fit_fret_map OK")


if __name__ == "__main__":
    test_transforms()
    test_lanes()
    test_gap_fill()
    test_classify_roles()
    test_fallback()
    test_fit_fret_map()
    print("すべての handtrack テストに合格しました")
