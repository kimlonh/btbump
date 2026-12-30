"""Render demo/btbump-demo.mp4 from real btbump output. Needs Pillow and ffmpeg.

python demo/make_video.py
"""

import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONTS = Path("/usr/share/fonts/truetype/dejavu")
MONO = ImageFont.truetype(str(FONTS / "DejaVuSansMono.ttf"), 21)
SANS = ImageFont.truetype(str(FONTS / "DejaVuSans.ttf"), 30)
BIG = ImageFont.truetype(str(FONTS / "DejaVuSans-Bold.ttf"), 50)
W, H, COLS = 1600, 900, 116
BG, FG, DIM = "#10151c", "#dfe6ee", "#8494a7"
COLORS = {"BREAKS": "#ff7b72", "CHANGED": "#f2c14e", "$ ": "#7ee2a8", "You can go": "#7ee2a8"}
frames: list[tuple[Image.Image, float]] = []


def btbump(*args):
    done = subprocess.run([sys.executable, "-m", "btbump", *args], capture_output=True, text=True)
    return done.stdout.rstrip().splitlines()


def color(line):
    return next((c for key, c in COLORS.items() if key in line), FG)


def terminal(lines, caption, seconds):
    image = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(image)
    y = 40
    for line in lines:
        indent = " " * (len(line) - len(line.lstrip()) + 4)
        for part in textwrap.wrap(line, COLS, subsequent_indent=indent, drop_whitespace=False) or [""]:
            draw.text((50, y), part, font=MONO, fill=color(line))
            y += 29
    assert y < 770, f"{caption}: text runs into the caption ({y})"
    draw.line((50, 780, W - 50, 780), fill="#2b3542", width=2)
    for i, part in enumerate(textwrap.wrap(caption, 88)):
        draw.text((50, 798 + i * 42), part, font=SANS, fill=FG)
    frames.append((image, seconds))


def title(head, lines, seconds):
    image = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(image)
    draw.text((120, 230), head, font=BIG, fill="#7ee2a8")
    for i, line in enumerate(lines):
        draw.text((120, 340 + i * 54), line, font=SANS, fill=FG if i == 0 else DIM)
    frames.append((image, seconds))


def run(command, output, caption, seconds):
    terminal([f"$ {command}"], caption, 2)
    terminal([f"$ {command}", ""] + output, caption, seconds)


code = Path("examples/validator.py").read_text().splitlines()
check = btbump("check", "examples", "--to", "11.3.18")
trace = btbump("trace", "examples", "--to", "11.3.18")
split = next(i for i, line in enumerate(trace) if line.startswith("11.3.11"))
pinned = btbump("check", "examples", "--to", "11.3.8")

title("btbump", ["Which of your lines does a bittensor SDK upgrade break or change?",
                 "2026 Bittensor Global Hackathon, Developer Tools & Infrastructure"], 5)  # fmt: skip
terminal(
    code[6:26],
    "A validator script, pinned to bittensor 11.0.2. Dependabot proposes 11.3.18. Is it safe to merge?",
    9,
)
run(
    "btbump check examples",
    check,
    "Two calls break. BurnedRegister still runs, but it now sends a different chain call, with a price tolerance nobody set.",
    15,
)
run(
    "btbump trace examples",
    trace[:split],
    "trace walks every release on PyPI in between and shows where each change starts.",
    9,
)
terminal(
    ["$ btbump trace examples", "..."] + trace[split:],
    "It also names the last release you can take without a break. Here that is 11.3.8.",
    13,
)
run(
    "btbump check examples --to 11.3.8",
    pinned,
    "So this project can move to 11.3.8 today, after a look at the changed lines.",
    9,
)
title("How it works", ["It compares the two wheels from PyPI, and follows your code through both.",
                       "Nothing from the wheels is installed or run.",
                       "There is no hand-written rule list, so it works on a release from this morning."], 9)  # fmt: skip
title("Checked against the real SDKs", ["2,355 signatures compared with inspect.signature: 0 differences.",
                                        "11.0.0 to 11.3.18: 119 of 119 broken calls found in 2,940 random calls,",
                                        "with 0 false alarms."], 8)  # fmt: skip
title("Who it is for", ["Maintainers of subnets, validators and tools that depend on bittensor.",
                        "Go to market: publish on PyPI and the GitHub Marketplace,",
                        "then offer the Action to active subnets with an upgrade pull request open.",
                        "Later: a paid service that watches many repositories for each new release.",
                        "First goal: ten subnet repositories running it."], 13)  # fmt: skip
title("btbump", ["CLI and GitHub Action. Python 3.10+, no dependencies, MIT.",
                 "github.com/kimlonh/btbump",
                 "Built during the hackathon with an AI assistant (Claude)."], 6)  # fmt: skip

with tempfile.TemporaryDirectory() as folder:
    entries = []
    for i, (image, seconds) in enumerate(frames):
        image.save(f"{folder}/{i:02}.png")
        entries.append(f"file '{folder}/{i:02}.png'\nduration {seconds}")
    entries.append(f"file '{folder}/{len(frames) - 1:02}.png'")
    Path(folder, "list.txt").write_text("\n".join(entries))
    if len(sys.argv) > 1:
        for i, (image, _) in enumerate(frames):
            image.save(f"{sys.argv[1]}/{i:02}.png")
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", f"{folder}/list.txt",
         "-vf", "fps=25,format=yuv420p", "-c:v", "libx264", "-crf", "20", "demo/btbump-demo.mp4"],
        check=True,
    )  # fmt: skip
print(sum(s for _, s in frames), "seconds")
