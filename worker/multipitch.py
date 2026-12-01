"""多重F0のニューラル推定（basic-pitch・ONNX）による採譜の補完

melody.py（pyin の単音追跡）は和音・ダブルストップで構成音を
取りこぼすことがある。事前学習済みの多重F0モデル（basic-pitch、
Apache-2.0）で別途ノートを推定し、既存ノートと重複しない音だけを
追加する。追加ノートは evidence を副次音相当（<1.0）にして出力し、
音色フィルタ・クリーニング・映像ゲートは通常どおり通す。

basic-pitch は TensorFlow が無くても ONNX バックエンドで動く
（pip install basic-pitch --no-deps + onnxruntime）。未導入の場合は
None を返し、呼び出し側は melody.py の結果だけで進む。
"""
import glob
import os


def _find_model() -> str | None:
    try:
        import basic_pitch
    except Exception:
        return None
    cands = glob.glob(
        os.path.join(os.path.dirname(basic_pitch.__file__), "saved_models", "*", "nmp.onnx")
    )
    return cands[0] if cands else None


def extract_poly_notes(path: str) -> list | None:
    """basic-pitch で多重F0のノートを推定する。未導入・失敗時は None。

    戻り値: [{"start", "end", "midi", "conf"}, ...]（ギター音域・0.07秒以上）
    """
    model = _find_model()
    if not model:
        return None
    try:
        from basic_pitch.inference import predict

        _midi, _out, events = predict(path, model)
    except Exception:
        return None
    notes = []
    for e in events or []:
        try:
            s, en, m, conf = float(e[0]), float(e[1]), int(e[2]), float(e[3])
        except Exception:
            continue
        if en - s < 0.07 or not (40 <= m <= 88):
            continue
        notes.append({"start": round(s, 3), "end": round(en, 3), "midi": m, "conf": conf})
    return notes


def merge_poly_notes(notes: list, poly: list, near: float = 0.15, semis: float = 0.75) -> list:
    """melody.py のノートに、重複しない多重F0のノートを追加する

    既存ノートと開始が near 秒以内かつ音高差 semis 半音以内のものは
    同一音とみなして追加しない。追加ノートの evidence は confidence から
    0.45〜0.9 に写像する（主音=1.0 ではない＝副次音扱い。ただし
    clean の同時発音の下限 0.28 を確実に超えるようにする）。
    """
    out = list(notes)
    for p in poly:
        if float(p.get("conf", 0.5)) < 0.45:
            continue  # 低信頼度は倍音のゴースト（+12の誤検出等）が多い
        dup = any(
            abs(p["start"] - float(n["start"])) <= near
            and abs(p["midi"] - round(float(n["midi"]))) <= semis
            for n in notes
        )
        if dup:
            continue
        ev = max(0.45, min(0.9, 0.45 + 0.4 * float(p.get("conf", 0.5))))
        out.append(
            {
                "start": p["start"],
                "end": p["end"],
                "midi": p["midi"],
                "evidence": round(ev, 3),
                "sec": True,
            }
        )
    out.sort(key=lambda n: (n["start"], n["midi"]))
    return out
