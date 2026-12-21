"""LastFrame QC — local checks for video exports. Python 3.10+, FFmpeg and ffprobe."""
from __future__ import annotations

import argparse
import html
import json
import math
import re
import shutil
import subprocess
import sys
import webbrowser
from collections import deque
from fractions import Fraction
from pathlib import Path
from string import Template
from urllib.parse import quote


def clock(seconds: float) -> str:
    minutes, ms = divmod(round(1000 * seconds), 60_000)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{ms // 1000:02}.{ms % 1000:03}"


def finding(kind, title, start, end, details):
    return dict(kind=kind, title=title, start=round(start, 6),
                end=round(end, 6), details=details)


def binary(name):
    path = shutil.which(name)
    if not path:
        raise ValueError(f"Install FFmpeg and put {name} on your PATH.")
    return path


def probe(path):
    entries = ("stream=index,codec_name,codec_type,duration,width,height,avg_frame_rate,start_time"
               ":stream_disposition=attached_pic:stream_side_data=rotation:format=duration,start_time")
    result = subprocess.run(
        [binary("ffprobe"), "-v", "error", "-protocol_whitelist", "file",
         "-show_entries", entries, "-of", "json", str(path)],
        capture_output=True, encoding="utf-8", errors="replace", timeout=60,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Could not read the export.")
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if not video:
        raise ValueError("No video stream found. Choose a video export.")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    container = data.get("format", {})
    origin = float(container.get("start_time", 0))
    offset = max(0, float(video.get("start_time", origin)) - origin)
    duration = (offset + float(video["duration"]) if video.get("duration")
                else float(container.get("duration", 0)))
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Can't determine the video duration.")
    try:
        fps = float(Fraction(video.get("avg_frame_rate", "0/1")))
    except (ValueError, ZeroDivisionError):
        fps = 0
    width, height = video["width"], video["height"]
    if any(abs(item.get("rotation", 0)) % 180 == 90 for item in video.get("side_data_list", [])):
        width, height = height, width
    info = dict(name=path.name, duration=duration, width=width, height=height,
                fps=round(fps, 3), codec=video.get("codec_name", "unknown"),
                audio=audio.get("codec_name", "unknown") if audio else None)
    return info, video, audio, origin


# Read frame metadata instead of the blackdetect summary. The latter can give
# the last frame's start as its end, turning a final black frame into 0 seconds.
EVENT = re.compile(
    r"^\[(?:Parsed_)?(?:a?metadata|silencedetect)(?:_\d+)? @ [^]]+\]\s+"
    r"(?:lavfi\.)?(black_start|black_end|silence_start|silence_end)[:=]\s*"
    r"([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)"
)


def intervals(lines, duration):
    active = {}
    for line in lines:
        match = EVENT.match(line)
        if not match:
            continue
        kind, edge = match[1].split("_")
        time = min(duration, max(0, float(match[2])))
        if edge == "start":
            active.setdefault(kind, time)
        elif kind in active:
            start = active.pop(kind)
            if time > start:
                yield kind, start, time
    for kind, start in active.items():
        if start < duration:
            yield kind, start, duration


def scan(path, info, video, audio, origin, silence, db):
    args = [binary("ffmpeg"), "-nostdin", "-hide_banner", "-nostats", "-xerror",
            "-protocol_whitelist", "file", "-i", str(path), "-map", f"0:{video['index']}",
            "-vf", "blackdetect=d=0:pic_th=0.98:pix_th=0.10,"
            "metadata=mode=print:key=lavfi.black_start,metadata=mode=print:key=lavfi.black_end"]
    if audio:
        args += ["-map", f"0:{audio['index']}", "-af", f"silencedetect=n={db}dB:d={silence}"]
    args += ["-f", "null", "-"]
    duration = info["duration"]
    tail = deque(maxlen=8)
    findings = []

    def log_lines(stream):
        for line in stream:
            tail.append(line)
            yield line

    with subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                          encoding="utf-8", errors="replace") as process:
        for kind, start, end in intervals(log_lines(process.stderr), duration):
            if kind == "black":
                title = ("Entire video is black" if start == 0 and end == duration else
                         "Black ending" if end == duration else
                         "Black opening" if start == 0 else "Black frames")
                detail = "Check for an uncovered cut, a dip to black or a deliberate fade."
            else:
                title = "Silence"
                detail = f"Audio stayed below {db:g} dB. Check the mix or an intentional pause."
            findings.append(finding(kind, title, start, end, detail))
        if process.wait():
            raise ValueError("FFmpeg could not finish the scan.\n" + "".join(tail).strip())
    if not audio:
        findings.append(finding("silence", "No audio track", 0, duration,
                                "Confirm this version is intended to be silent."))
    else:
        start = max(0, float(audio.get("start_time", origin)) - origin)
        if start >= silence:
            findings.append(finding("silence", "Audio starts late", 0, min(start, duration),
                                    "The audio stream begins after the video starts."))
        if audio.get("duration"):
            end = start + float(audio["duration"])
            if duration - end >= silence:
                findings.append(finding("silence", "Audio ends early", end, duration,
                                        "The video continues after the audio stream ends."))
    return findings


STAMP = r"(\d{2,}):([0-5]\d):([0-5]\d)[,.](\d{3})"
TIMING = re.compile(STAMP + r"\s*-->\s*" + STAMP + r"(?:\s+.*)?")


def timestamp(parts):
    h, m, s, ms = map(int, parts)
    return ((h * 60 + m) * 60 + s) + ms / 1000


def captions(text, duration, cps):
    """Read UTF-8 SubRip, retaining only timing and issue descriptions in reports."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    blocks = re.split(r"\n[ \t]*\n+", text)
    findings = []
    furthest_end, previous = 0, 0
    for number, block in enumerate(blocks, 1):
        lines = block.splitlines()
        if lines and lines[0].strip().isdigit():
            lines.pop(0)
        match = TIMING.fullmatch(lines.pop(0).strip()) if lines else None
        if not match or any("-->" in line for line in lines):
            raise ValueError(f"Malformed SRT block {number}. Check timestamps and blank lines.")
        start = timestamp(match.groups()[:4])
        end = timestamp(match.groups()[4:])
        content = re.sub(r"<[^>]*>", "", " ".join(lines))
        count = len(" ".join(html.unescape(content).split()))
        problems = []
        if end <= start:
            problems.append("End time must be after the start.")
        elif count > (end - start) * cps + 1e-6:
            problems.append(f"{count / (end - start):.1f} characters/sec exceeds {cps:g}.")
        if count == 0:
            problems.append("Caption is empty.")
        if start < previous:
            problems.append("Start time is out of order.")
        elif start < furthest_end:
            problems.append("Overlaps an earlier caption.")
        if max(start, end) > duration + 0.001:
            problems.append("Extends beyond the video.")
        if problems:
            findings.append(finding("caption", f"Caption {number}", start, max(start, end),
                                    " ".join(problems)))
        previous, furthest_end = start, max(furthest_end, end)
    return findings, len(blocks)


def analyse(path, srt=None, silence=1.5, db=-45, cps=20):
    path = Path(path).resolve(strict=True)
    if not path.is_file():
        raise ValueError("Choose a local video file.")
    if not (0.01 <= silence <= 86400 and -120 <= db < 0 and 0 < cps <= 1000):
        raise ValueError("Use 0.01–86400 seconds, -120 to below 0 dB and 0–1000 CPS (above 0).")
    info, video, audio, origin = probe(path)
    issues, count = [], None
    if srt:
        issues, count = captions(Path(srt).read_text(encoding="utf-8-sig"), info["duration"], cps)
    issues.extend(scan(path, info, video, audio, origin, silence, db))
    return dict(video=info, captions=count, settings=dict(silence=silence, db=db, cps=cps),
                issues=sorted(issues, key=lambda item: (item["start"], item["kind"])))


def render(report, beside_video=False):
    info, issues, settings = report["video"], report["issues"], report["settings"]
    duration = info["duration"]
    kinds = {"black": "Picture", "silence": "Audio", "caption": "Captions"}
    counts = {kind: 0 for kind in kinds}
    marks = {kind: [] for kind in kinds}
    rows = []
    for index, item in enumerate(issues):
        kind, start, end = item["kind"], item["start"], item["end"]
        counts[kind] += 1
        left = min(99.7, 100 * start / duration)
        width = min(100 - left, max(0.3, 100 * (end - start) / duration))
        title = html.escape(item["title"])
        label = f"{title} at {clock(start)}"
        marks[kind].append(f'<button title="{label}" aria-label="{label}" data-index="{index}" '
                           f'style="left:{left:.5f}%;width:{width:.5f}%"></button>')
        rows.append(
            f'<button class="row {kind}" data-at="{start}" data-kind="{kind}">'
            f'<span class="when">{clock(start)}</span><span class="issue"><b>{title}</b>'
            f'<small>{html.escape(item["details"])}</small></span>'
            f'<span class="length">{end - start:.3f} s</span><span class="arrow">↗</span></button>'
        )
    lanes = "".join(f'<div class="lane {key}"><span>{label}</span>'
                    f'<div class="track">{"".join(marks[key])}</div></div>'
                    for key, label in kinds.items())
    template = Template(Path(__file__).with_name("report.html").read_text(encoding="utf-8"))
    return template.substitute(
        name=html.escape(info["name"]), duration=clock(duration), width=info["width"],
        height=info["height"], fps=f'{info["fps"]:g}' if info["fps"] else "Unknown",
        codec=html.escape(info["codec"].upper()), audio=html.escape((info["audio"] or "None").upper()),
        source="./" + quote(info["name"], safe="") if beside_video else "",
        total=len(rows), summary=("1 item to review" if len(rows) == 1 else
                                 f"{len(rows)} items to review" if rows else "No issues flagged"),
        lanes=lanes, rows="\n".join(rows), **counts,
        subtitles="No SRT supplied" if report["captions"] is None else f'{report["captions"]} cues checked',
        limit=f'{settings["db"]:g} dB · {settings["silence"]:g} s',
        cps=f'{settings["cps"]:g}',
    )


def save_report(report, path, output=None):
    path = path.resolve()
    i = 1
    while True:
        suffix = "" if i == 1 else f"-{i}"
        target = output or path.with_name(f"{path.stem}.qc{suffix}.html")
        if target.suffix.lower() != ".html":
            raise ValueError("Choose an .html output filename.")
        page = render(report, target.resolve().parent == path.parent)
        try:
            with target.open("x", encoding="utf-8") as f:
                f.write(page)
            return target.resolve()
        except FileExistsError:
            if output:
                raise ValueError("Output already exists. Choose a new report filename.") from None
            i += 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path, nargs="?", help="Local export (opens a picker if omitted)")
    parser.add_argument("--srt", type=Path, help="Optional UTF-8 SubRip captions")
    parser.add_argument("--silence", type=float, default=1.5, help="Minimum silence in seconds (1.5)")
    parser.add_argument("--db", type=float, default=-45, help="Silence threshold in dB (-45)")
    parser.add_argument("--cps", type=float, default=20, help="Maximum characters per second (20)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path, help="Write to a new .html file")
    mode.add_argument("--json", action="store_true", help="Print JSON instead of creating HTML")
    parser.add_argument("--fail-on-findings", action="store_true", help="Exit 1 for review items")
    parser.add_argument("--open", action="store_true", help="Open the HTML report after scanning")
    args = parser.parse_args(argv)
    picker = args.video is None
    if args.json and (args.open or picker):
        parser.error("--json needs a video path and cannot be combined with --open")
    if picker:
        try:
            import tkinter as tk
            from tkinter import filedialog, messagebox
        except ImportError:
            parser.error("Tk unavailable. Pass the path to your video on the command line.")
        try:
            root = tk.Tk()
            root.withdraw()
            chosen = filedialog.askopenfilename(title="LastFrame QC • Choose a video export")
            if not chosen:
                return 0
            args.video = Path(chosen)
            if not args.srt:
                args.srt = filedialog.askopenfilename(
                    title="Optional • Choose captions or cancel to skip",
                    filetypes=[("SubRip", "*.srt")], initialdir=args.video.parent) or None
        except tk.TclError:
            parser.error("No graphical display. Pass the video path on the command line.")
    try:
        print("Scanning local export…", file=sys.stderr)
        report = analyse(args.video, args.srt, args.silence, args.db, args.cps)
        if args.json:
            print(json.dumps(report, indent=2, allow_nan=False))
        else:
            output = save_report(report, args.video, args.output)
            print(f'{len(report["issues"])} review item(s) | {output}')
            if picker or args.open:
                webbrowser.open(output.as_uri())
        return int(args.fail_on_findings and bool(report["issues"]))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        if picker:
            messagebox.showerror("LastFrame QC", str(exc))
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
