"""Stage5（同時発音検出）が対象ノートを拾わない理由を切り分けるデバッグ（開発用）"""
import json
import sys

import numpy as np
import librosa

sys.path.insert(0, ".")
from worker import audio  # noqa: E402
from worker import melody as M  # noqa: E402

# (セグメント開始時刻, 主音midi) と 拾ってほしいmidi
TARGETS = [
    (12.82, 50, 61), (13.01, 57, 61),
    (15.41, 64, 66), (17.39, 55, 66),
    (29.66, 47, 59), (30.97, 52, 59),
    (33.69, 64, 61),
    (49.05, 52, 47), (50.06, 64, 47),
    (76.75, 52, 56),
    (93.52, 51, 47),
    (112.96, 47, 45), (114.19, 52, 61), (115.86, 64, 61),
    (147.43, 47, 60), (148.97, 57, 53),
    (234.86, 57, 53), (236.99, 60, 53),
]

y, sr = audio.load_audio("_ref/percwork/guitar_mono.wav")
y_h = librosa.effects.hpss(y)[0]
mags = np.abs(librosa.stft(y_h, n_fft=M._N_FFT, hop_length=M._HOP_MF))
mf_times = librosa.frames_to_time(np.arange(mags.shape[1]), sr=sr, hop_length=M._HOP_MF)
cand_mids, cand_idx = M._build_cand_index(sr, M._N_FFT)
spec_floor = float(np.median(mags)) + 1e-9

perc = json.load(open("_ref/dspcheck/perception.json", encoding="utf-8"))


def cand_idx_row_for(f: float) -> np.ndarray:
    b = int(round(f * M._N_FFT / sr))
    ks = np.arange(1, M._HARMONICS + 1)
    offs = np.arange(-M._PEAK_BINS, M._PEAK_BINS + 1)
    idx = b * ks[:, None] + offs[None, :]
    return np.clip(idx, 1, M._N_FFT // 2 - 1)


def frame_sal(mags, f, frames):
    return M._frame_salience(mags[:, frames], cand_idx_row_for(f))


def is_sim(f_a, f_b, frames):
    if frames.size == 0:
        return False, "no-frames"
    fa = frame_sal(mags, f_a, frames)
    fb = frame_sal(mags, f_b, frames)
    ref = max(float(fa.max()), float(fb.max()), 1e-12)
    act_a = fa >= M._SIM_LEVEL * ref
    act_b = fb >= M._SIM_LEVEL * ref
    both = act_a & act_b
    need = 2 if frames.size >= 4 else 1
    if int(both.sum()) < need:
        return False, f"both={int(both.sum())}/{need}"
    if act_b.sum() and both.sum() / act_b.sum() < M._SIM_SEC_IN_PRIM:
        return False, "sec-in-prim"
    if act_a.sum() and both.sum() / act_a.sum() < M._SIM_PRIM_IN_SEC:
        return False, "prim-in-sec"
    return True, "ok"


for t0, pmidi, want in TARGETS:
    seg = min(
        (n for n in perc["notes"] if abs(n["start"] - t0) < 0.05 and n["midi"] == pmidi),
        key=lambda n: abs(n["start"] - t0),
        default=None,
    )
    if seg is None:
        print(f"!! seg not found t~{t0} midi={pmidi}")
        continue
    frames = np.where((mf_times >= seg["start"]) & (mf_times < seg["end"]))[0]
    if frames.size == 0:
        print(f"!! no frames t={seg['start']} midi={pmidi}")
        continue
    S_seg = np.median(mags[:, frames], axis=1)
    f_prim = 440.0 * 2.0 ** ((seg["midi"] - 69.0) / 12.0)
    sal_prim = float(M._salience(S_seg, cand_idx_row_for(f_prim)))
    f_w = 440.0 * 2.0 ** ((want - 69.0) / 12.0)

    S_work = S_seg.copy()
    M._mask_harmonics(S_work, f_prim, sr, M._N_FFT)
    sal_w = float(M._salience(S_work, cand_idx_row_for(f_w)))
    fund = M._peak(S_seg, f_w, sr, M._N_FFT)
    a = [M._peak(S_seg, f_w * k, sr, M._N_FFT) for k in range(1, 7)]
    support = M._support_count(S_work, f_w, sr, M._N_FFT, spec_floor)
    sim, why = is_sim(f_prim, f_w, frames)

    peaks = S_work[cand_idx].max(axis=2)
    sal = peaks @ M._HARM_W
    top = np.argsort(sal)[::-1][:5]
    tops = [(int(round(float(cand_mids[k]))), round(float(sal[k] / max(sal_prim, 1e-9)), 2)) for k in top]

    print(
        f"seg t={seg['start']:.2f} midi={seg['midi']} ({seg['start']:.2f}-{seg['end']:.2f}) "
        f"want={want} ratio={sal_w / max(sal_prim, 1e-9):.2f} "
        f"fund={fund / spec_floor:.1f}x fundVsHarm={a[0] / max(max(a[1:]), 1e-9):.2f} "
        f"sup={support} sim={sim}({why})"
    )
    print(f"   top-after-mask: {tops}")
