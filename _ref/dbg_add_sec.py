"""Stage5 の「副次音を追加しない」決定を1つずつ再現し、どのチェックで拒否されるか特定する（開発用）"""
import json
import sys

import numpy as np
import librosa

sys.path.insert(0, ".")
from worker import audio  # noqa: E402
from worker import melody as M  # noqa: E402

# (セグメント開始, 主音midi, 拾ってほしいmidi)
TARGETS = [
    (13.01, 57, 61), (15.41, 64, 66), (29.66, 47, 59), (30.97, 52, 59),
    (33.69, 64, 61), (49.05, 52, 47), (50.06, 64, 47), (76.75, 52, 56),
    (93.52, 51, 47), (112.96, 47, 45), (114.19, 52, 61), (115.86, 64, 61),
    (147.43, 47, 60), (148.97, 57, 53), (234.86, 57, 53), (236.99, 60, 53),
]

y, sr = audio.load_audio("_ref/percwork/guitar_mono.wav")
y_h = librosa.effects.hpss(y)[0]
mags = np.abs(librosa.stft(y_h, n_fft=M._N_FFT, hop_length=M._HOP_MF))
mf_times = librosa.frames_to_time(np.arange(mags.shape[1]), sr=sr, hop_length=M._HOP_MF)
mf_hop = M._HOP_MF / sr
cand_mids, cand_idx = M._build_cand_index(sr, M._N_FFT)
spec_floor = float(np.median(mags)) + 1e-9

perc = json.load(open("_ref/dspcheck/perception.json", encoding="utf-8"))


def row_for(f):
    b = int(round(f * M._N_FFT / sr))
    ks = np.arange(1, M._HARMONICS + 1)
    offs = np.arange(-M._PEAK_BINS, M._PEAK_BINS + 1)
    idx = b * ks[:, None] + offs[None, :]
    return np.clip(idx, 1, M._N_FFT // 2 - 1)


def is_sim(f_a, f_b, frames):
    if frames.size == 0:
        return False, "no-frames"
    fa = M._frame_salience(mags[:, frames], row_for(f_a))
    fb = M._frame_salience(mags[:, frames], row_for(f_b))
    ref = max(float(fa.max()), float(fb.max()), 1e-12)
    act_a = fa >= M._SIM_LEVEL * ref
    act_b = fb >= M._SIM_LEVEL * ref
    both = act_a & act_b
    need = 2 if frames.size >= 4 else 1
    if int(both.sum()) < need:
        return False, f"both={int(both.sum())}/{need}"
    if act_b.sum() and both.sum() / act_b.sum() < M._SIM_SEC_IN_PRIM:
        return False, f"sec-in-prim={both.sum() / act_b.sum():.2f}"
    if act_a.sum() and both.sum() / act_a.sum() < M._SIM_PRIM_IN_SEC:
        return False, f"prim-in-sec={both.sum() / act_a.sum():.2f}"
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
    S_seg = np.median(mags[:, frames], axis=1) if frames.size else None
    if S_seg is None:
        print(f"!! no frames t={t0}")
        continue
    f_prim = 440.0 * 2.0 ** ((seg["midi"] - 69.0) / 12.0)
    f_w = 440.0 * 2.0 ** ((want - 69.0) / 12.0)
    sal_prim = float(M._salience(S_seg, row_for(f_prim)))

    # --- add_secondary の各チェックを順に再現 ---
    reasons = []
    if abs(f_w - f_prim) / max(f_prim, 1e-9) < 0.04:
        reasons.append("same-as-primary")
    if abs(12.0 * np.log2(f_w / max(f_prim, 1e-9))) < M._SEC_NEAR_ST:
        reasons.append("near-primary(<2.5st)")
    ok_sim, why_sim = is_sim(f_prim, f_w, frames)
    if not ok_sim:
        reasons.append(f"sim:{why_sim}")
    env = M._frame_salience(mags[:, frames], row_for(f_w))
    span = M._trim_span(env, mf_times[frames], mf_hop, seg["start"], seg["end"])
    if span is None:
        reasons.append(f"span-none(env={env.max():.3f})")

    # --- ピック順位（マスク法）で want が何番目に来るか ---
    S_work = S_seg.copy()
    M._mask_harmonics(S_work, f_prim, sr, M._N_FFT)
    peaks = S_work[cand_idx].max(axis=2)
    sal = peaks @ M._HARM_W
    ratio_w = float(M._salience(S_work, row_for(f_w)) / max(sal_prim, 1e-9))
    order = np.argsort(sal)[::-1]
    rank = None
    for i, k in enumerate(order):
        if abs(cand_mids[k] - want) < 0.5:
            rank = i + 1
            break
    top = [(int(round(float(cand_mids[k]))), round(float(sal[k] / max(sal_prim, 1e-9)), 2)) for k in order[:6]]

    # --- マスク幅の影響: 主音マスクが want の何本の倍音を消すか ---
    eaten = 0
    for k in range(1, M._MASK_HARMONICS + 1):
        b_prim = int(round(f_prim * k * M._N_FFT / sr))
        for j in range(1, M._HARMONICS + 1):
            b_w = int(round(f_w * j * M._N_FFT / sr))
            if abs(b_w - b_prim) <= M._MASK_BINS:
                eaten += 1
    print(
        f"t~{t0} seg{seg['midi']}({seg['start']:.2f}-{seg['end']:.2f}) want={want} "
        f"ratio={ratio_w:.2f} rank={rank} mask-eaten-harmonics={eaten}/{M._HARMONICS}"
    )
    print(f"   reject: {reasons or ['NONE → ピック順位/他で漏れる']}  top6={top}")
