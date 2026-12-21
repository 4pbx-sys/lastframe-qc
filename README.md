# LastFrame QC

Check a video export for black frames, unexpected silence and caption timing problems before you send it for review.

LastFrame QC runs [FFmpeg](https://ffmpeg.org/) locally and produces an interactive HTML report. Click a coloured timeline mark or a review item to pause at that moment in the video. A cut to black, a dramatic pause or two speakers sharing the screen may be intentional. You decide what to change.

## Get started

1. Install [Python 3.10 or newer](https://www.python.org/downloads/) and a current [FFmpeg build](https://ffmpeg.org/download.html) that includes `ffprobe`. Make sure both `ffmpeg -version` and `ffprobe -version` work in your terminal.
2. Download this repository via **Code → Download ZIP** and extract it. Keep `lastframe.py` and `report.html` together. No Python packages are needed.
3. Open the extracted folder in a terminal and run the command below. On macOS and Linux, use `python3` if needed.

```sh
python lastframe.py
```

Choose your exported video, then select a UTF-8 SRT file or cancel the second picker to skip captions. The report opens in your browser when the scan finishes. The picker requires Tk. You can also supply the files directly.

```sh
python lastframe.py "final cut.mp4" --srt "final cut.srt" --open
```

This writes `final cut.qc.html` next to your video. Existing reports are preserved with a numbered suffix. If your browser blocks local playback, click **Choose video** and pick the same file. For unsupported codecs, use the timestamps in your editor.

## What gets checked

| Track | Review items | Default |
| --- | --- | --- |
| Picture | Black openings, internal gaps and endings, including a single final frame | At least 98% of pixels at or below FFmpeg's 0.10 black threshold |
| Audio | Missing track, silence, late start or early finish | 1.5 seconds below −45 dB for silence, 1.5 seconds for missing sections |
| Captions | Overlaps, out-of-order or reversed timing, empty text, fast reading speed and cues beyond the video | 20 characters per second |

**Example from a synthetic 25 fps clip**

| Start | Duration | Finding |
| --- | --- | --- |
| 00:00:01.000 | 0.040 s | Black frames |
| 00:00:02.020 | 1.980 s | Silence |
| 00:00:03.600 | 0.400 s | Black ending |

FFmpeg's end-of-file black detection summary can report a zero-length interval when only the last frame is black. LastFrame reads frame metadata and closes an unfinished interval at the video duration.

## Adjust the scan

```sh
python lastframe.py reel.mp4 --srt reel.srt --silence 0.8 --db -50 --cps 17 --output review.html
python lastframe.py reel.mp4 --json --fail-on-findings > review.json
python lastframe.py --help
```

- `--json` prints a report with `video`, `captions` (cue count or null), `settings` and `issues`. Each issue has a kind, title, start and end in seconds, and details.
- The default exit code is 0 on a completed scan. Use `--fail-on-findings` for exit code 1 when there are review items. Input or scan errors return 2.
- The scanner decodes the full export. Long 4K files may take time. It reads the first video stream excluding cover art and the first audio stream.
- Times use elapsed milliseconds, not SMPTE timecode. Duration falls back to the container when the video stream has no duration. Stream offsets and variable frame rates can affect precision. Check the source around flagged times.
- Captions are checked from an external SRT only. Reading speed counts Unicode code points after stripping tags and normalising whitespace. The tool does not inspect burned-in text, caption accuracy or placement.

## Privacy

Use trusted local video exports. No account, upload or network connection is required for a scan. Reports include the original filename, media properties, settings and timing details. They do not embed video, audio or caption text. Review filenames before sharing reports. The source video stays unchanged.

## Development

```sh
python -m unittest -v
```

The integration tests generate short clips in a temporary directory using FFmpeg's built-in sources, MPEG-4 video and AAC audio. They skip if FFmpeg or ffprobe is missing. No client footage is needed. For a bug report, include your Python and FFmpeg versions, the command, expected timing and a minimal synthetic example. Keep private material out of issues and pull requests.

## Licence

[MIT](LICENSE). FFmpeg is installed separately and covered by its [own licence](https://ffmpeg.org/legal.html).
