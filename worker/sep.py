"""音源分離（Demucs）: ミックスからギター成分を取り出す

Demucs(htdemucs_6s・無料OSS)で6成分（drums/bass/vocals/guitar/piano/other）に
分離し、guitarステムを採譜に使う。バックの原曲（ボーカル・ベース等）による
誤検出を防ぐ。torch/demucs未導入・分離失敗時はNoneを返し、
呼び出し側は元音声で処理を続行する（完全無料・外部API不使用）。
"""
import os

from . import audio

SAMPLERATE = 44100

# --- 再現性の確保（決定的実行） ---
# demucs.api.Separator の既定は shifts=1（入力をランダムに時間ずらし）で、
# 実行ごとに異なる分離結果になる。同一入力でもステムが最大約1割変わり、
# 採譜ノートが毎回異なり計測がブレるため、shifts=0 と乱数シードで決定的にする。
# スレッド数も明示的に固定（既定=論理CPU数）。固定数なら並列リデュースの
# 順序も毎回同じで、3回連続でビット単位一致を確認済み。
# GAT_TORCH_THREADS=1 でシングルスレッド（最優先で確実）、0 で固定解除。
TORCH_THREADS = int(os.environ.get("GAT_TORCH_THREADS", str(os.cpu_count() or 1)))
if TORCH_THREADS > 0:
    for _var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        os.environ[_var] = str(TORCH_THREADS)
    os.environ.setdefault("OMP_SCHEDULE", "STATIC")


def demucs_available() -> bool:
    try:
        import demucs.api  # noqa: F401
        import torch  # noqa: F401

        return True
    except Exception:
        return False


def separate_guitar(src: str, outdir: str) -> str | None:
    """src（音声/動画ファイル）からギター成分を分離し、wavパスを返す。失敗時None"""
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    try:
        import soundfile as sf
        import torch
        from demucs.api import Separator
    except Exception:
        return None

    # 並列実行の揺れを無くす（上記 env 固定と併せて決定性を保証）
    if TORCH_THREADS > 0:
        torch.set_num_threads(TORCH_THREADS)
        try:
            torch.set_num_interop_threads(1)  # 二回目以降の呼出では例外 → 無視
        except Exception:
            pass
    torch.use_deterministic_algorithms(True, warn_only=True)
    import random

    random.seed(0)
    torch.manual_seed(0)

    os.makedirs(outdir, exist_ok=True)
    try:
        # Demucsは44.1kHzステレオを想定（同梱ffmpegでデコード）
        src44 = os.path.join(outdir, "sep_input.wav")
        audio.ensure_wav(src, src44, sr=SAMPLERATE, channels=2)
        data, _ = sf.read(src44, dtype="float32")
        wav = torch.from_numpy(data.T.copy())  # [channels, samples]
        sep = Separator(model="htdemucs_6s", device="cpu", progress=False, shifts=0)
        _, stems = sep.separate_tensor(wav)
        out = os.path.join(outdir, "guitar_stem.wav")
        sf.write(out, stems["guitar"].numpy().T, int(sep.samplerate))
    except Exception:
        return None
    return out if os.path.exists(out) else None
