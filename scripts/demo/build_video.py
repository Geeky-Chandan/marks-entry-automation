"""Cut the recorded scenes into the final demo video, chapters and README GIF.

  python scripts/demo/build_video.py --rec <record_demo --out folder> --out demo-video

Writes <out>/marks-entry-automation-demo.mp4 (1920x1080, H.264, 30 fps),
<out>/CHAPTERS.md (YouTube chapters) and, with --gif, docs/media/demo.gif.
"""
import argparse
import json
import re
import subprocess
from pathlib import Path

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont

FF = imageio_ffmpeg.get_ffmpeg_exe()
ROOT = Path(__file__).resolve().parents[2]
VW, VH, FPS = 1920, 1080, 30
ENC = ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(FPS), "-an"]
REPO = "github.com/Geeky-Chandan/marks-entry-automation"

ap = argparse.ArgumentParser()
ap.add_argument("--rec", required=True)
ap.add_argument("--out", default=str(ROOT / "demo-video"))
ap.add_argument("--gif", default="", help="scene:start:end[,scene:start:end...] in output seconds of each scene clip")
args = ap.parse_args()
REC, OUT = Path(args.rec).resolve(), Path(args.out).resolve()
WORK = OUT / "work"
WORK.mkdir(parents=True, exist_ok=True)


def run(cmd):
    r = subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", *cmd], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(r.stderr[-2000:])


def duration(path):
    r = subprocess.run([FF, "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0.0


def font(size, bold=False):
    for name in (["segoeuib.ttf", "arialbd.ttf"] if bold else ["segoeui.ttf", "arial.ttf"]):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def card(path, lines, sub=None):
    img = Image.new("RGB", (VW, VH))
    d = ImageDraw.Draw(img)
    for y in range(VH):  # vertical gradient, deep green to near black
        t = y / VH
        d.line([(0, y), (VW, y)], fill=(int(12 + 8 * t), int(58 - 34 * t), int(48 - 22 * t)))
    d.rectangle([0, VH - 10, VW, VH], fill=(220, 160, 40))
    y = VH // 2 - 40 * len(lines)
    for i, (text, size, bold, color) in enumerate(lines):
        f = font(size, bold)
        w = d.textlength(text, font=f)
        d.text(((VW - w) / 2, y), text, font=f, fill=color)
        y += int(size * 1.45)
    if sub:
        f = font(30)
        w = d.textlength(sub, font=f)
        d.text(((VW - w) / 2, VH - 110), sub, font=f, fill=(190, 215, 205))
    img.save(path)


def card_clip(png, seconds, dest):
    run(["-loop", "1", "-t", str(seconds), "-i", str(png), "-vf", f"fps={FPS},format=yuv420p", *ENC, str(dest)])


FIT = f"scale={VW}:{VH}:force_original_aspect_ratio=decrease,pad={VW}:{VH}:(ow-iw)/2:(oh-ih)/2:color=0x0f172a,setsar=1"


def scene_clip(sc, dest):
    if dest.exists():
        return
    marks = sc["marks"]
    if sc.get("files"):  # extension: portal | popup side by side
        a, b = (REC / f for f in sc["files"])
        src = ["-i", str(a), "-i", str(b)]
        off = sc.get("offset", 0)
        base = f"[0:v]trim=start={off},setpts=PTS-STARTPTS[pl];[pl][1:v]hstack=inputs=2:shortest=1[base];"
    else:
        src = ["-i", str(REC / sc["file"])]
        base = "[0:v]null[base];"
    total = duration(REC / (sc["files"][1] if sc.get("files") else sc["file"]))
    parts, labels = [], []
    segs = []
    for (t, sp), (t2, _) in zip(marks, marks[1:]):
        start = max(t, 0.6 if t == 0 else t)  # skip the blank first frames
        end = min(t2, total)
        if end - start > 0.2 and sp:
            segs.append((start, end, sp))
    split = f"[base]split={len(segs)}" + "".join(f"[s{i}]" for i in range(len(segs))) + ";"
    for i, (start, end, sp) in enumerate(segs):
        parts.append(f"[s{i}]trim=start={start}:end={end},setpts=(PTS-STARTPTS)/{sp}[v{i}];")
        labels.append(f"[v{i}]")
    graph = base + split + "".join(parts) + "".join(labels) + f"concat=n={len(segs)}:v=1:a=0,{FIT},fps={FPS}[out]"
    run([*src, "-filter_complex", graph, "-map", "[out]", *ENC, str(dest)])


data = json.loads((REC / "scenes.json").read_text())
scenes = data["scenes"]
STEP = {
    "landing": "Website tour", "master": "Master data", "spreadsheet": "Spreadsheet upload",
    "paper": "Paper sheets, read offline", "dryrun": "Automation: dry run under chaos",
    "extension": "Chrome extension", "live": "Live submission + reconciliation",
    "engine": "Inside the engine", "ops": "Console, profiles, reports, audit",
    "portal": "The university portal",
}

clips, chapters, t = [], [], 0.0
intro = WORK / "intro.png"
card(intro, [("Marks Entry Automation", 92, True, (255, 255, 255)),
             ("Spreadsheet or paper sheet  ->  validated  ->  typed into a portal with no API", 40, False, (215, 235, 225)),
             ("Playwright engine  |  Chrome MV3 extension  |  offline OCR  |  FastAPI + React", 34, False, (240, 200, 110))])
card_clip(intro, 3.5, WORK / "00_intro.mp4")
clips.append(WORK / "00_intro.mp4")
first = True
for i, sc in enumerate(scenes, 1):
    title = STEP.get(sc["name"], sc["title"])
    png = WORK / f"{i:02d}_card.png"
    card(png, [(f"{i:02d}", 54, True, (240, 200, 110)), (title, 76, True, (255, 255, 255))], sc["title"])
    cclip = WORK / f"{i:02d}_a_card.mp4"
    card_clip(png, 1.6, cclip)
    vclip = WORK / f"{i:02d}_b_{sc['name']}.mp4"
    scene_clip(sc, vclip)
    chapters.append((0.0 if first else t, title))
    first = False
    clips += [cclip, vclip]
    t += (3.5 if i == 1 else 0) + duration(cclip) + duration(vclip)
    print(f"{sc['name']}: {duration(vclip):.1f} s", flush=True)

end = WORK / "end.png"
card(end, [("Marks Entry Automation", 72, True, (255, 255, 255)), (REPO, 44, False, (240, 200, 110)),
           ("Python  ·  Playwright  ·  FastAPI  ·  SQLAlchemy  ·  React + TypeScript  ·  Chrome MV3  ·  RapidOCR / OpenCV", 30, False, (215, 235, 225))])
card_clip(end, 4, WORK / "zz_end.mp4")
clips.append(WORK / "zz_end.mp4")

lst = WORK / "list.txt"
lst.write_text("".join(f"file '{c.as_posix()}'\n" for c in clips))
final = OUT / "marks-entry-automation-demo.mp4"
run(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(final)])
total = duration(final)

lines = ["# Demo video chapters", "", "Paste into the YouTube description.", ""]
for t0, title in chapters:
    lines.append(f"{int(t0 // 60):02d}:{int(t0 % 60):02d} {title}")
(OUT / "CHAPTERS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"VIDEO {final} {total:.1f} s {final.stat().st_size / 1e6:.1f} MB")
print("\n".join(lines[4:]))

if args.gif:
    parts = []
    for j, spec in enumerate(args.gif.split(",")):
        name, a, b = spec.split(":")
        src = next(WORK.glob(f"*_b_{name}.mp4"))
        piece = WORK / f"gif_{j}.mp4"
        run(["-ss", a, "-to", b, "-i", str(src), "-vf", f"fps={FPS}", *ENC, str(piece)])
        parts.append(piece)
    gl = WORK / "gif_list.txt"
    gl.write_text("".join(f"file '{c.as_posix()}'\n" for c in parts))
    joined = WORK / "gif_joined.mp4"
    run(["-f", "concat", "-safe", "0", "-i", str(gl), "-c", "copy", str(joined)])
    gif = ROOT / "docs" / "media" / "demo.gif"
    pal = WORK / "palette.png"
    vf = "fps=12,scale=960:-1:flags=lanczos"
    run(["-i", str(joined), "-vf", f"{vf},palettegen=max_colors=128:stats_mode=diff", str(pal)])
    run(["-i", str(joined), "-i", str(pal), "-lavfi", f"{vf}[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle", str(gif)])
    print(f"GIF {gif} {gif.stat().st_size / 1e6:.1f} MB")
