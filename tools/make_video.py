"""Slaydlardan silliq video (Reels / Telegram video) yasaydi: musiqa bilan, titramasdan.

Foydalanish:  python tools/make_video.py spec.json chiqish_papkasi/
spec.json: {"slides": [ ...render.py slaydlari... ], "seconds_per_slide": 5}
Natija: chiqish_papkasi/video.mp4 (1080x1920, 30 fps, musiqa bilan).

Titramaslik uchun: har bir slayd 3 baravar katta o'lchamda chiziladi, zoom shu katta
rasmda qilinib, keyin 1080x1920 ga kichraytiriladi (piksel sakrashi bo'lmaydi).
O'tishlar — ffmpeg xfade (yumshoq fade). Musiqa — tools/music.py yaratgan mualliflik
huquqisiz fon kuyi.
"""
import json
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import music  # noqa: E402
import render  # noqa: E402

FPS = 30
W, H = 1080, 1920
FADE = 0.8


def run(cmd):
    subprocess.run(cmd, check=True, capture_output=True)


def make(spec, out_dir):
    out = pathlib.Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    per = float(spec.get("seconds_per_slide", 5))
    with tempfile.TemporaryDirectory() as td:
        td = pathlib.Path(td)
        render.render({"size": "reel", "slides": spec["slides"]}, td)
        n = len(spec["slides"])
        clips = []
        for i in range(1, n + 1):
            clip = td / f"c{i}.mp4"
            frames = int(round((per + FADE) * FPS))
            # Juft-toq slaydlarda zoom yo'nalishi almashadi (ichkariga / tashqariga)
            z = f"1.0+0.035*on/{frames}" if i % 2 else f"1.035-0.035*on/{frames}"
            run(["ffmpeg", "-y", "-loop", "1", "-i", str(td / f"{i}.png"), "-vf",
                 f"scale={W*3}:{H*3}:flags=lanczos,"
                 f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},"
                 "format=yuv420p",
                 "-frames:v", str(frames), "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", str(clip)])
            clips.append(clip)
        # xfade bilan ulash
        inputs, filt, last = [], [], "[0:v]"
        for c in clips:
            inputs += ["-i", str(c)]
        offset = 0.0
        for i in range(1, n):
            offset += per
            label = f"[v{i}]"
            filt.append(f"{last}[{i}:v]xfade=transition=fade:duration={FADE}:offset={offset:.3f}{label}")
            last = label
        total = per * n + FADE
        silent = td / "silent.mp4"
        if n > 1:
            run(["ffmpeg", "-y", *inputs, "-filter_complex", ";".join(filt), "-map", last,
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", str(silent)])
        else:
            silent = clips[0]
        wav = td / "music.wav"
        music.make(wav, seconds=total, seed=spec.get("music_seed", 1))
        dst = out / "video.mp4"
        run(["ffmpeg", "-y", "-i", str(silent), "-i", str(wav), "-map", "0:v", "-map", "1:a",
             "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(dst)])
    return dst


if __name__ == "__main__":
    print(make(json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")), sys.argv[2]))
