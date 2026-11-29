"""未検出ノートが音源（Demucsステム / ミックス）に実在するかを計測する（開発用）

分類:
  IN_STEM      ステムに十分な強度で存在 → パイプラインの取りこぼし
  DEMUCS_LOSS  ミックスにはあるがステムには弱い → 音源分離の損失
  ABSENT       どちらにもほぼ無い → 録音・タブの食い違い等（修復不能）
"""
import json
import sys

import numpy as np
import librosa

sys.path.insert(0, ".")
from worker import audio  # noqa: E402
from worker import melody as M  # noqa: E402

CASES = [
    (12.0, 61), (18.0, 66), (30.0, 59), (32.0, 61), (48.0, 59),
    (52.0, 47), (80.0, 56), (94.0, 47), (116.0, 61), (132.0, 59),
    (150.0, 60), (150.0, 53), (200.0, 59), (222.0, 56), (236.0, 53),
]
WIN = 1.2  # 参照時刻の前後（秒）

cand_mids, cand_idx = M._build_cand_index(22050, M._N_FFT)

_cache = {}


def _mags(path: str):
    if path not in _cache:
        y, sr = audio.load_audio(path)
        y_h = librosa.effects.hpss(y)[0] if "guitar" in path else y
        mags = np.abs(librosa.stft(y_h, n_fft=M._N_FFT, hop_length=M._HOP_MF))
        times = librosa.frames_to_time(np.arange(mags.shape[1]), sr=sr, hop_length=M._HOP_MF)
        _cache[path] = (mags, times)
    return _cache[path]


def salience_map(path: str, t: float, midi: int):
    mags, times = _mags(path)
    i0 = max(0, int(np.searchsorted(times, t - WIN)))
    i1 = min(mags.shape[1], int(np.searchsorted(times, t + WIN)))
    if i1 - i0 < 3:
        return 0.0, 0.0
    S = np.percentile(mags[:, i0:i1], 75, axis=1)
    sal_all = M._salience(S, cand_idx)
    k = int(np.argmin(np.abs(cand_mids - midi)))
    best = float(sal_all.max())
    return float(sal_all[k]), best


for t, midi in CASES:
    f = 440.0 * 2.0 ** ((midi - 69.0) / 12.0)
    row = []
    for path in ("_ref/percwork/guitar_mono.wav", "_ref/percwork/mix.wav"):
        s, best = salience_map(path, t, midi)
        row.append(s / best if best > 0 else 0.0)
    stem_r, mix_r = row
    if stem_r >= 0.25:
        tag = "IN_STEM"
    elif mix_r >= 0.25:
        tag = "DEMUX_LOSS"
    else:
        tag = "ABSENT"
    print(f"t={t:6.1f} midi={midi:3d}  stem={stem_r:.3f}  mix={mix_r:.3f}   {tag}")
