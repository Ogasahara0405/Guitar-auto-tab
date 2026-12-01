"""候補リストから YouTube の短い区間を取得し、フレームを抜く

- 1曲につき2か所（25%と60%の地点）から8秒だけ取得する
- 既に取得済みのものは飛ばすので、中断しても再開できる
- ffmpeg は imageio-ffmpeg 同梱のものを使う（システムffmpeg不要）

使い方: python -I _scratch_scripts/batch_fetch.py _ref/pool/selected.txt
"""
import subprocess
import sys
from pathlib import Path

import imageio_ffmpeg

FF = imageio_ffmpeg.get_ffmpeg_exe()
OUT = Path("_ref/pool/vids")
FRAMES = Path("_ref/pool/frames")


def main() -> int:
    # -I は PYTHON* 環境変数を無視するので、ここで出力だけ UTF-8 にする
    # （曲名に en dash 等が含まれると cp932 で落ちる）
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    OUT.mkdir(parents=True, exist_ok=True)
    FRAMES.mkdir(parents=True, exist_ok=True)
    rows = []
    for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
        p = line.split("|")
        if len(p) == 3:
            rows.append((p[0], int(p[1]), p[2]))
    print(f"対象 {len(rows)} 曲")
    done = 0
    for i, (vid, dur, title) in enumerate(rows):
        clips = [int(dur * 0.25), int(dur * 0.60)]
        have = all((FRAMES / f"{vid}_s{k}.jpg").exists() for k in range(len(clips)))
        if have:
            done += 1
            continue
        for k, t in enumerate(clips):
            mp4 = OUT / f"{vid}_s{k}.mp4"
            png = FRAMES / f"{vid}_s{k}.jpg"
            if png.exists():
                continue
            if not mp4.exists():
                r = subprocess.run(
                    [sys.executable, "-m", "yt_dlp", "--no-warnings", "-q",
                     "--ffmpeg-location", FF,
                     "--download-sections", f"*{max(0, t)}-{max(0, t) + 8}",
                     "--force-keyframes-at-cuts",
                     "-f", "bv*[height<=720]+ba/b[height<=720]",
                     "--merge-output-format", "mp4",
                     "-o", str(mp4), f"https://www.youtube.com/watch?v={vid}"],
                    capture_output=True, timeout=300,
                )
                if r.returncode != 0 or not mp4.exists():
                    print(f"  [{i+1}/{len(rows)}] {vid} 取得失敗")
                    continue
            subprocess.run(
                [FF, "-y", "-ss", "3", "-i", str(mp4), "-frames:v", "1", str(png)],
                capture_output=True,
            )
        ok = sum(1 for k in range(len(clips)) if (FRAMES / f"{vid}_s{k}.jpg").exists())
        done += 1
        if (i + 1) % 5 == 0 or ok == 0:
            print(f"  [{i+1}/{len(rows)}] {vid} {title[:40]}  フレーム{ok}枚")
    print(f"完了 {done}/{len(rows)}  フレーム総数 {len(list(FRAMES.glob('*.jpg')))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
