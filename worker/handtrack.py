"""映像の手の追跡（深層学習）: MediaPipe Hands + ByteTrack

押弦手の位置から「何フレット・どの弦を押さえているか」を推定し、
タブ割当（web/server/core/gate.ts → tabassign.ts）の手がかりにする。
検出は MediaPipe Hands（深層学習・21点ランドマーク）、時系列の安定化に
ByteTrack（supervision）を使う。mediapipe / supervision が無い環境では
None を返し、呼び出し側は従来どおりフレーム差分の手がかりにフォールバック
する（パイプラインは壊れない）。

座標系（ここを取り違えると全ヒントが狂うので厳密に）:
  | 名前 | 単位 | 出所 |
  |------|------|------|
  | 正規化フレーム座標 | 0..1 | MediaPipe のランドマーク（原寸比・パディング無し） |
  | 指板マーカー座標 | ピクセル (fmap.w×fmap.h = 480×320) | video.analyze_fret_map の校正空間 |
  | 動作解析座標 | ピクセル (320×240) | video.analyze_play の neck_xs/neck_ys（TS 側で kx/ky 補正） |
本モジュールの出力（hands サンプルの x/y）は正規化フレーム座標。
マーカー座標への変換は `x * fmap.w, y * fmap.h` の1乗算のみ（両者とも原画の
単純な拡大縮小で、パディングが無いため正規化座標はスケール不変）。
"""
import math
import os
import re
import subprocess
import sys

import numpy as np

from . import audio
from . import video


def _import_mediapipe():
    """mediapipe を import する。

    既知の問題: ネイティブのグラフローダはインストールパスが非ASCIIだと
    アセット(.binarypb)を開けず FileNotFoundError になる（UTF-8バイトを
    ANSIパスとして扱うため）。パッケージ位置が非ASCIIの場合は
    %LOCALAPPDATA%\\gat-mp に接続リンク（ジャンクション）を張り、その経由で
    import し直す（管理者権限は不要）。
    """
    import importlib.util

    spec = importlib.util.find_spec("mediapipe")
    if spec and spec.origin:
        try:
            spec.origin.encode("ascii")
            import mediapipe

            return mediapipe
        except UnicodeEncodeError:
            pass
    link_root = os.path.join(os.environ.get("LOCALAPPDATA", os.getcwd()), "gat-mp")
    link = os.path.join(link_root, "mediapipe")
    if spec and spec.origin and not os.path.isdir(link):
        real = os.path.dirname(spec.origin)
        os.makedirs(link_root, exist_ok=True)
        # ジャンクション作成（管理者権限不要）。cmd の mklink は入れ子で
        # 失敗する場合があるため PowerShell の New-Item を使う
        ps = f"New-Item -ItemType Junction -Path '{link}' -Target '{real}' | Out-Null"
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True)
    if os.path.isdir(link):
        sys.path.insert(0, link_root)
        for m in [m for m in list(sys.modules) if m == "mediapipe" or m.startswith("mediapipe.")]:
            del sys.modules[m]
    import mediapipe

    return mediapipe


# 深層学習の利用可否（未導入でも他は動く）
try:
    mp = _import_mediapipe()

    HANDS_AVAILABLE = True
except Exception:  # pragma: no cover - 未導入環境
    mp = None
    HANDS_AVAILABLE = False

try:
    import supervision as sv

    TRACK_AVAILABLE = True
except Exception:  # pragma: no cover - 未導入環境
    sv = None
    TRACK_AVAILABLE = False

HAND_FPS = 12.0         # 手の解析の標本レート
HAND_FRAME_W = 640      # 解析フレーム幅
MAX_HAND_FRAMES = 3600  # 解析フレーム数の上限（長い動画では fps を下げる）
MAX_HAND_GAP = 0.4      # この秒数以下の欠測は線形補間する
PRESS_TIPS = (8, 12, 16, 20)  # 押弦点に使う指先ランドマーク（親指4を除く）
OPEN_MIDI = {1: 64, 2: 59, 3: 55, 4: 50, 5: 45, 6: 40}  # 標準チューニング（低音弦=6）


# --- 純関数（メディア処理なし・単体テスト対象） ---
def inverse_scale_u(r: float) -> float:
    """スケール長比 r からフレット番号（実数）。video._scale_u の逆関数。"""
    return -12.0 * math.log2(1.0 - r)


def fret_from_norm(x: float, y: float, fmap: dict | None) -> int | None:
    """正規化フレーム座標をフレット番号に変換する。

    クランプ規則は web/server/core/gate.ts の fretAt と同一
    （0 < r < 0.75、0 <= n <= 22、範囲外は None）。
    """
    if not fmap or not fmap.get("b"):
        return None
    w = float(fmap.get("w") or 480)
    h = float(fmap.get("h") or 320)
    xm, ym = x * w, y * h
    cx, cy = fmap.get("cx"), fmap.get("cy")
    dx, dy = fmap.get("dx"), fmap.get("dy")
    if cx is not None and dx is not None and dy is not None:
        u = (xm - cx) * dx + (ym - (cy if cy is not None else 0.0)) * dy
    else:
        u = xm
    r = (u - fmap["a"]) / fmap["b"]
    if not (0.0 < r < 0.75):
        return None
    n = inverse_scale_u(r)
    if not (0.0 <= n <= 22.0):
        return None
    return int(round(n))


def perp_offset(x: float, y: float, fmap: dict | None) -> float:
    """指板軸に垂直なオフセット（マーカー座標ピクセル）。弦の並びに相当する。

    軸が無い場合は y 座標（マーカー座標）で代用する。
    """
    if not fmap:
        return y * 320.0
    w = float(fmap.get("w") or 480)
    h = float(fmap.get("h") or 320)
    xm, ym = x * w, y * h
    cx, cy = fmap.get("cx"), fmap.get("cy")
    dx, dy = fmap.get("dx"), fmap.get("dy")
    if cx is not None and dx is not None and dy is not None:
        return (xm - cx) * (-dy) + (ym - (cy if cy is not None else 0.0)) * dx
    return ym


def cluster_lanes(values: list, max_lanes: int = 6) -> list:
    """画面上の並びが等間隔に近いレーン中心へ1次元値を束ねる（gate.ts laneRanks 同流儀）"""
    vals = sorted(float(v) for v in values if v is not None and math.isfinite(v))
    if len(vals) < 2:
        return []
    span = vals[-1] - vals[0]
    merge = max(span / 10.0, 2.0)
    groups = [[vals[0]]]
    for v in vals[1:]:
        if v - groups[-1][-1] <= merge:
            groups[-1].append(v)
        else:
            groups.append([v])
    while len(groups) > max_lanes:
        # 最も近い隣接グループ同士を統合
        gaps = [groups[i + 1][0] - groups[i][-1] for i in range(len(groups) - 1)]
        i = int(np.argmin(gaps))
        groups[i:i + 2] = [groups[i] + groups[i + 1]]
    centers = [sum(g) / len(g) for g in groups]
    return centers if len(centers) >= 2 else []


def lane_rank_of(v: float, centers: list) -> list | None:
    """値 v を最も近いレーン中心に割り当てる → [順位, レーン数]"""
    if not centers:
        return None
    j = min(range(len(centers)), key=lambda i: abs(v - centers[i]))
    return [j, len(centers)]


def gap_fill(samples: list, fps: float, max_gap: float = MAX_HAND_GAP) -> list:
    """両側に実測がある ≤max_gap 秒の欠測を、フレーム格子上に線形補間する。

    補間点の conf は 0.8 倍。fret は補間した座標から再計算できるので
    呼び出し側で埋める（ここでは座標と conf のみ補間する）。
    """
    if len(samples) < 2 or fps <= 0:
        return list(samples)
    out = list(samples)
    for i in range(len(samples) - 1):
        a, b = samples[i], samples[i + 1]
        dt = b["t"] - a["t"]
        if dt <= 1.6 / fps or dt > max_gap:
            continue
        n = int(dt * fps)
        for k in range(1, n):
            t = a["t"] + k / fps
            rec = {"t": round(t, 3), "fretting": None, "picking": None}
            for role in ("fretting", "picking"):
                oa, ob = a.get(role), b.get(role)
                if not oa or not ob:
                    continue
                w = (k / fps) / dt
                rec[role] = {
                    "x": oa["x"] + (ob["x"] - oa["x"]) * w if oa.get("x") is not None and ob.get("x") is not None else None,
                    "y": oa["y"] + (ob["y"] - oa["y"]) * w,
                    "fret": None,
                    "string_lane": None,
                    "string_lanes": None,
                    "conf": round(min(oa["conf"], ob["conf"]) * 0.8, 3),
                }
            if rec["fretting"] or rec["picking"]:
                out.append(rec)
    out.sort(key=lambda s: s["t"])
    return out


def classify_roles(tracks: dict, fmap: dict | None, neck_norm: tuple | None) -> dict:
    """各トラックを押弦手/ピッキング手に分類する。

    指板へ有効に投影できるフレーム数の多い方を押弦手とする
    （鏡像・左手弾きでも MediaPipe の利き手ラベルに依存しない）。
    """
    scores = {}
    for tid, pts in tracks.items():
        valid = sum(1 for p in pts if fret_from_norm(p["x"], p["y"], fmap) is not None)
        in_neck = 0
        if neck_norm:
            in_neck = sum(1 for p in pts if neck_norm[0] <= p["x"] <= neck_norm[1])
        scores[tid] = (valid, in_neck, len(pts))
    if not scores:
        return {}
    fret_tid = max(scores, key=lambda t: scores[t])
    return {tid: ("fretting" if tid == fret_tid else "picking") for tid in scores}


# --- メディア処理（ffmpeg / MediaPipe / ByteTrack） ---
def _probe_size(src: str):
    """動画のピクセルサイズ (w, h)"""
    try:
        ff = audio.get_ffmpeg_exe()
        res = subprocess.run([ff, "-hide_banner", "-i", src], capture_output=True, text=True)
        m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", res.stderr)
        if m:
            return int(m.group(1)), int(m.group(2))
    except Exception:
        pass
    return None


def _iter_frames(src: str, fps: float, w: int, h: int):
    """ffmpeg で RGB フレームを逐次デコードする（パディング無しの単純拡大縮小）"""
    ff = audio.get_ffmpeg_exe()
    cmd = [ff, "-i", src, "-vf", f"fps={fps:.4f},scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=10 ** 8)
    try:
        while True:
            buf = proc.stdout.read(w * h * 3)
            if not buf or len(buf) < w * h * 3:
                break
            yield np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 3)
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
        try:
            proc.kill()
        except Exception:
            pass


def _detect_hands(src: str, fps: float, w: int, h: int) -> tuple:
    """フレームごとの手検出（正規化座標の押弦点・ボックス・信頼度）"""
    hands = mp.solutions.hands.Hands(
        static_image_mode=False,
        max_num_hands=2,
        model_complexity=1,
        min_detection_confidence=0.5,
        min_tracking_confidence=0.5,
    )
    frames_dets = []
    t = 0.0
    try:
        for frame in _iter_frames(src, fps, w, h):
            res = hands.process(frame)
            dets = []
            if res.multi_hand_landmarks:
                handed = res.multi_handedness or []
                for i, lms in enumerate(res.multi_hand_landmarks):
                    pts = [(float(p.x), float(p.y)) for p in lms.landmark]
                    tips = [pts[k] for k in PRESS_TIPS if k < len(pts)]
                    if tips:
                        arr = np.array(tips, dtype=float)
                        px, py = (float(v) for v in np.median(arr, axis=0))
                    else:
                        px, py = pts[0]
                    xs = [p[0] for p in pts]
                    ys = [p[1] for p in pts]
                    tips = [[pts[k][0], pts[k][1]] for k in (4, 8, 12, 16, 20) if k < len(pts)]
                    conf = 0.5
                    if i < len(handed):
                        # バージョンにより ClassificationList 包み（classification[0].score）
                        # と単一 Classification の両方が返る
                        c = handed[i]
                        if hasattr(c, "classification") and len(c.classification):
                            conf = float(c.classification[0].score)
                        else:
                            conf = float(getattr(c, "score", 0.5))
                    dets.append({
                        "x": px, "y": py,
                        "tips": [[round(a, 5), round(b, 5)] for a, b in tips],
                        "box": [min(xs), min(ys), max(xs), max(ys)],
                        "conf": conf,
                    })
            frames_dets.append((t, dets))
            t += 1.0 / fps
    finally:
        try:
            hands.close()
        except Exception:
            pass
    return frames_dets


def _track(frames_dets: list, fps: float) -> dict:
    """ByteTrack で手を時系列追跡し、トラックIDごとの観測列を作る"""
    if not TRACK_AVAILABLE:
        # 追跡なしのフォールバック: 各フレームの検出をそのまま連続トラック扱い
        tracks = {}
        for t, dets in frames_dets:
            for j, d in enumerate(dets):
                tid = j  # フレーム内の並び順で同一視（精度は落ちるが動く）
                tracks.setdefault(tid, []).append({"t": t, "x": d["x"], "y": d["y"], "conf": d["conf"], "tips": d.get("tips")})
        return tracks

    tracker = sv.ByteTrack(
        track_activation_threshold=0.25,
        minimum_matching_threshold=0.8,
        lost_track_buffer=int(max(2, round(fps * 1.2))),
        frame_rate=int(round(fps)),
    )
    tracks = {}
    for t, dets in frames_dets:
        if dets:
            xyxy = np.array([d["box"] for d in dets], dtype=np.float32)
            conf = np.array([d["conf"] for d in dets], dtype=np.float32)
            det = sv.Detections(xyxy=xyxy, confidence=conf)
        else:
            det = sv.Detections.empty()
        tracked = tracker.update_with_detections(det)
        ids = tracked.tracker_id if tracked.tracker_id is not None else []
        for i, tid in enumerate(ids):
            d = dets[i]
            tracks.setdefault(int(tid), []).append({"t": t, "x": d["x"], "y": d["y"], "conf": d["conf"], "tips": d.get("tips")})
    # 信頼度・観測数の多い2トラックに絞る（両手を超えることは無い）
    if len(tracks) > 2:
        ranked = sorted(tracks.items(), key=lambda kv: -sum(p["conf"] for p in kv[1]))
        tracks = dict(ranked[:2])
    return tracks


def analyze_hands(src: str, fmap: dict | None, neck_norm: tuple | None = None) -> dict | None:
    """映像から手の軌跡を解析し、押弦/ピッキングの観測列を返す。失敗時 None。

    戻り値: {"fps": ..., "frames": ..., "samples": [{t, fretting, picking}, ...]}
      fretting/picking = {x, y, fret, string_lane, string_lanes, conf} | None
      x/y は正規化フレーム座標（0..1）。fret は fmap があるときのみ。
    """
    if not HANDS_AVAILABLE:
        return None
    if not video.has_video(src):
        return None
    size = _probe_size(src)
    if not size:
        return None
    dur = video._probe_duration(src)
    if dur <= 0:
        return None
    fps = HAND_FPS
    if dur * fps > MAX_HAND_FRAMES:
        fps = max(4.0, MAX_HAND_FRAMES / dur)
    w = HAND_FRAME_W
    h = int(round(w * size[1] / size[0] / 2.0)) * 2
    if h <= 0:
        return None

    try:
        frames_dets = _detect_hands(src, fps, w, h)
    except Exception:
        return None
    if not any(dets for _, dets in frames_dets):
        return None
    tracks = _track(frames_dets, fps)
    if not tracks:
        return None
    roles = classify_roles(tracks, fmap, neck_norm)

    # 弦レーン: 指板軸に垂直なオフセットをレーン中心へ束ねる
    v_fret = [perp_offset(p["x"], p["y"], fmap) for tid, pts in tracks.items() if roles.get(tid) == "fretting" for p in pts]
    v_pick = [perp_offset(p["x"], p["y"], fmap) for tid, pts in tracks.items() if roles.get(tid) == "picking" for p in pts]
    centers = cluster_lanes(v_fret) or cluster_lanes(v_pick)

    by_t: dict = {}
    for tid, pts in tracks.items():
        role = roles.get(tid)
        if role not in ("fretting", "picking"):
            continue
        for p in pts:
            key = round(p["t"], 3)
            slot = by_t.setdefault(key, {"t": key, "fretting": None, "picking": None})
            v = perp_offset(p["x"], p["y"], fmap)
            slot[role] = {
                "x": round(p["x"], 5),
                "y": round(p["y"], 5),
                "tips": p.get("tips"),
                "fret": fret_from_norm(p["x"], p["y"], fmap),
                "string_lane": lane_rank_of(v, centers)[0] if lane_rank_of(v, centers) else None,
                "string_lanes": lane_rank_of(v, centers)[1] if lane_rank_of(v, centers) else None,
                "conf": round(min(1.0, max(0.0, p["conf"])), 3),
            }

    samples = gap_fill([by_t[k] for k in sorted(by_t)], fps)
    # 補間されたサンプルは fret/lane が未計算なので、座標から埋める
    for s in samples:
        for role in ("fretting", "picking"):
            ob = s.get(role)
            if ob and ob.get("fret") is None and ob.get("x") is not None:
                ob["fret"] = fret_from_norm(ob["x"], ob["y"], fmap)
                lr = lane_rank_of(perp_offset(ob["x"], ob["y"], fmap), centers)
                if lr:
                    ob["string_lane"], ob["string_lanes"] = lr
    return {"fps": round(fps, 3), "frames": len(frames_dets), "samples": samples}


# --- フレット尺度の自己校正（指板マーカーが見えない動画用） ---
def _collect_pairs(hands: dict, notes: list, role: str = "fretting") -> list:
    """ノート時刻の押弦手位置と音高の組 [(x, y, midi), ...] を作る

    校正には単音の瞬間だけを使う。コードは押弦点が構成音のどれかの
    フレット位置に一致せず外れ値になりやすいため（後のヒント生成では
    コードも普通に使うので、ここでの除外は校正の質だけの問題）。
    role は押弦手として扱う観測の種類（分類が入れ替わっている場合の
    再試行用に "picking" も指定できる）。
    """
    pairs = []
    samples = hands.get("samples") or []
    ordered = sorted(notes, key=lambda n: float(n["start"]))
    # 校正に使えるノートだけ先に残す。残渣（副次音・断片等）を先に落とさないと、
    # 単音判定の隣接チェックが残渣ごと巻き込んで候補を潰す（実測で確認）
    usable = []
    for n in ordered:
        midi = int(round(float(n.get("midi", -1))))
        if midi < 40 or midi > 88:
            continue
        if midi in OPEN_MIDI.values():
            # 開放弦と同じ音高は「開放で弾いた（手は別の場所）」の可能性が
            # あり、押弦位置の情報を持たない → 校正には使えない
            continue
        if float(n.get("evidence", 1.0)) < 0.999:
            continue  # 副次音は押弦点が特定の指に対応しない
        if float(n.get("end", 0)) - float(n.get("start", 0)) < 0.07:
            continue  # 断片は位置が信用できない
        if float(n.get("tone", 1.0)) < 0.35:
            continue
        usable.append(n)
    for idx, n in enumerate(usable):
        midi = int(round(float(n.get("midi", -1))))
        t0 = float(n["start"])
        if any(
            j != idx and abs(float(m["start"]) - t0) <= 0.15
            for j, m in enumerate(usable)
        ):
            continue  # 同時に鳴る声がある（コード・ダブルストップ）
        pts = []
        for s in samples:
            if s["t"] < t0 - 0.25 or s["t"] > t0 + 0.15:
                continue
            ob = s.get(role)
            if ob and ob.get("conf", 0) >= 0.5 and ob.get("x") is not None:
                pts.append((ob["x"], ob["y"]))
        if pts:
            arr = np.array(pts, dtype=float)
            mx, my = (float(v) for v in np.median(arr, axis=0))
            pairs.append((mx, my, midi))
    return pairs


def _axis_from_points(pts: np.ndarray) -> tuple:
    """押弦点の散布から指板軸（主成分方向）を復元する → (cx, cy, dx, dy)"""
    c = pts.mean(axis=0)
    cov = np.cov((pts - c).T)
    eigvals, eigvecs = np.linalg.eigh(cov)
    d = eigvecs[:, int(np.argmax(eigvals))]
    if d[0] < 0:
        d = -d
    return float(c[0]), float(c[1]), float(d[0]), float(d[1])


def _ladder_fit(u: np.ndarray, midi: np.ndarray):
    """(指板軸座標 u, 音高) の組からナット位置 a とスケール長 b を推定する。

    6本の弦は u = a + b·(1-2^(-(midi-開放弦)/12)) の曲線群（梯子）になるので、
    粗い格子探索で当てはまりの多い (a, b) を見つけ、
    弦の割当を固定して最小二乗で精密化する（ICP的な反復）。
    戻り値: (a, b, inlier数, 平均フレット誤差, 使用弦集合) または None
    """
    if len(u) < 20:
        return None
    span = float(max(u.max() - u.min(), 1.0))
    opens = np.array([OPEN_MIDI[s] for s in sorted(OPEN_MIDI)], dtype=float)  # (6,)

    def assign(a, b):
        f = midi[None, :] - opens[:, None]                     # (6, N)
        w = 1.0 - 2.0 ** (-np.clip(f, 0, 22) / 12.0)
        valid = (f >= 0) & (f <= 22)
        err = np.abs(u[None, :] - (a + b * w))
        err = np.where(valid, err, np.inf)
        s_best = np.argmin(err, axis=0)
        return s_best, err[s_best, np.arange(len(u))], f[s_best, np.arange(len(u))]

    best = None
    for b in np.linspace(1.2 * span, 4.0 * span, 24):
        tol = 0.02 * b
        # a は開放弦（フレット0）の位置。観測の最小 u 付近〜少し手前にある
        for a in np.linspace(u.min() - 0.6 * b, u.min() + 0.15 * b, 28):
            _s, e, _f = assign(a, b)
            ok = e <= tol
            n_in = int(ok.sum())
            if n_in < 20:
                continue
            # カバレッジ: インライアが u の狭い範囲に偏る解は、
            # 低フレットだけを説明する縮退解なので選ばない
            cov = float(u[ok].max() - u[ok].min()) / span if n_in > 1 else 0.0
            if cov < 0.5:
                continue
            if best is None or n_in > best[0]:
                best = (n_in, a, b)
    if best is None:
        return None
    if best is None:
        return None
    a, b = float(best[1]), float(best[2])

    for _ in range(4):
        s_best, e, f_as = assign(a, b)
        tol = 0.02 * b
        ok = e <= tol
        if int(ok.sum()) < 20:
            return None
        w = 1.0 - 2.0 ** (-np.clip(f_as, 0, 22) / 12.0)
        A = np.stack([np.ones(int(ok.sum())), w[ok]], axis=1)
        sol, *_ = np.linalg.lstsq(A, u[ok], rcond=None)
        a, b = float(sol[0]), float(sol[1])
        if b <= 0:
            return None

    s_best, e, f_as = assign(a, b)
    tol = 0.02 * b
    ok = e <= tol
    n_in = int(ok.sum())
    if n_in < 20:
        return None
    # 平均フレット誤差（実数フレットとの差）
    r = (u[ok] - a) / b
    r = np.clip(r, 1e-6, 1 - 1e-6)
    f_real = -12.0 * np.log2(1.0 - r)
    resid = float(np.mean(np.abs(f_real - f_as[ok])))
    strings_used = sorted({int(s) + 1 for s in s_best[ok]})
    return a, b, n_in, resid, strings_used


def fit_fret_map(hands: dict, notes: list, w: int = 480, h: int = 320) -> dict | None:
    """手の軌跡と音高から指板校正（fret_map）を自己推定する。

    指板のマーカーが見えない動画で、analyze_fret_map の代替になる。
    戻り値の形は analyze_fret_map と同一（a, b, w, h, cx, cy, dx, dy,
    inliers, residual）なので、gate.ts の fretAt がそのまま使える。
    品質が基準に満たない場合は None（誤った校正で割当を壊さない）。
    役割分類（押弦手/ピッキング手）が入れ替わっている場合に備え、
    両方の観測列で当てはめ、良い方を採る。
    """
    best = None
    best_role = "fretting"
    for role in ("fretting", "picking"):
        pairs = _collect_pairs(hands, notes, role=role)
        if len(pairs) < 20:
            continue
        pts = np.array([[p[0] * w, p[1] * h] for p in pairs], dtype=float)
        midis = np.array([p[2] for p in pairs], dtype=float)
        cx, cy, dx, dy = _axis_from_points(pts)
        for sign in (1.0, -1.0):
            d = (dx * sign, dy * sign)
            u = (pts[:, 0] - cx) * d[0] + (pts[:, 1] - cy) * d[1]
            res = _ladder_fit(u, midis)
            if not res:
                continue
            a, b, n_in, resid, strings_used = res
            # 品質ゲート: 誤った校正で割当を壊さない（候補ごとに適用し、
            # インライア数が最も多いだけで質の悪い解が残らないようにする）
            if n_in < max(25, int(0.35 * len(pairs))):
                continue
            if resid > 0.5:
                continue
            if b < 200.0 or len(strings_used) < 2:
                continue
            cand = (n_in, a, b, cx, cy, d[0], d[1], resid)
            if best is None or cand[0] > best[0]:
                best = cand
                best_role = role
    if not best:
        return None
    n_in, a, b, cx, cy, dx, dy, resid = best

    # 役割分類が逆転していた場合は元に戻す（fretting スロットに
    # 実際の押弦手が入る状態に正規化する。分類は手が無い環境でも
    # 後段のヒント生成が正しい手を使うように）
    if best_role == "picking":
        for s in hands.get("samples", []):
            s["fretting"], s["picking"] = s.get("picking"), s.get("fretting")

    return {
        "a": round(a, 2),
        "b": round(b, 2),
        "w": w,
        "h": h,
        "cx": round(cx, 2),
        "cy": round(cy, 2),
        "dx": round(dx, 5),
        "dy": round(dy, 5),
        "inliers": n_in,
        "residual": round(resid, 3),
    }
