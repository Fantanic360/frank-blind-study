#!/usr/bin/env python3
"""
frank-blind-study CLI (v2.2 — Full-Res Cinema + 5-Block Debrief + VideoToolbox Fast Engine)
Zero-crop-violation, full-resolution, zero-flash, zero-spoiler, single-file MUBI/Criterion HTML builder
for director shot-by-shot blind study and 5-block visual debrief.

Core Guarantees:
  - SACRED FRAME ASPECT: Never crop into active movie pixels to hide burned-in subtitles.
    Only strip pure black letterbox/pillarbox bars; decouple detection ROI (top 78% safe zone)
    from full-frame rendering + object-fit:contain player calibration.
  - FAST 4K/HEVC ENGINE: Auto-uses macOS VideoToolbox hardware decode (-hwaccel videotoolbox) +
    -an on scan passes + single-pass thumbnail extraction + contiguous-run merging in trimmed concat.
  - FULL-RES CINEMA CLARITY (never upscales beyond source):
    Default full preset: HD stills up to 1920px wide (q:v 2) + zero-flash video up to 1600px wide (high -bf 0, crf 24, aac 96k).
"""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import html as html_lib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = SKILL_DIR / "assets" / "template.html"
DEBRIEF_TEMPLATE_PATH = SKILL_DIR / "assets" / "debrief_template.html"
BANLIST_PATH = SKILL_DIR / "references" / "spoiler_banlist.json"
CHROME_BIN = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def run_cmd(cmd, capture=True, check=True):
    return subprocess.run(cmd, capture_output=capture, text=True, check=check)


_HWACCEL_CACHE = None


def hwaccel_input_args():
    """Return ['-hwaccel', 'videotoolbox'] on macOS when supported, else []."""
    global _HWACCEL_CACHE
    if _HWACCEL_CACHE is not None:
        return list(_HWACCEL_CACHE)
    if sys.platform == "darwin":
        try:
            r = subprocess.run(["ffmpeg", "-hide_banner", "-hwaccels"], capture_output=True, text=True)
            if "videotoolbox" in r.stdout:
                _HWACCEL_CACHE = ["-hwaccel", "videotoolbox"]
                return list(_HWACCEL_CACHE)
        except Exception:
            pass
    _HWACCEL_CACHE = []
    return []


def probe_video_info(video_path):
    r = run_cmd([
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration:stream=codec_type,width,height,r_frame_rate,avg_frame_rate,codec_name",
        "-of", "json", str(video_path)
    ])
    info = json.loads(r.stdout)
    dur = float(info["format"]["duration"])
    vstream = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    astream = next((s for s in info["streams"] if s.get("codec_type") == "audio"), None)
    if not vstream:
        raise RuntimeError(f"No video stream found in {video_path}")
    return {
        "duration": round(dur, 4),
        "width": int(vstream["width"]),
        "height": int(vstream["height"]),
        "codec": vstream.get("codec_name", ""),
        "r_frame_rate": vstream.get("r_frame_rate"),
        "has_audio": astream is not None,
    }


def fmt_tc(sec):
    m, s = divmod(max(0.0, float(sec)), 60)
    return f"{int(m):02d}:{s:04.1f}"


def parse_crop(crop_str, src_w, src_h):
    if not crop_str:
        return src_w, src_h, 0, 0
    parts = [int(x) for x in crop_str.split(":")]
    if len(parts) != 4:
        raise ValueError(f"Invalid --crop format '{crop_str}', expected W:H:X:Y")
    return tuple(parts)


def even_int(n):
    return max(2, int(round(n / 2.0)) * 2)


def load_ui_font(size=14):
    from PIL import ImageFont
    candidates = [
        "/System/Library/Fonts/Menlo.ttc",
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/SFNSMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    ]
    for fp in candidates:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                pass
    return ImageFont.load_default()


def detect_pure_cinema_bounds(frames_rgb):
    """
    Detect true active movie bounds (stripping ONLY pure black letterbox/pillarbox bars),
    using left/right 15% side strips so centered subtitles floating in bottom black bars
    NEVER trick the detector into thinking black bars are active picture!
    """
    import numpy as np

    # Stack median across sampled frames so transient dark shots don't shrink bounds
    stack = np.stack(frames_rgb, axis=0)  # (N, H, W, 3)
    h, w = stack.shape[1], stack.shape[2]
    # Max brightness across sample frames at each pixel (any bright scene lights up true cinema area)
    bright_map = stack.max(axis=0).mean(axis=2)  # (H, W)

    # Side strips (0..18% and 82%..100%) avoid centered subtitles in bottom black bars
    side_l = bright_map[:, : max(10, int(w * 0.18))]
    side_r = bright_map[:, min(w - 10, int(w * 0.82)) :]
    side_row_mean = 0.5 * (side_l.mean(axis=1) + side_r.mean(axis=1))

    # Full-width column mean for pillarbox detection (use middle 60% rows)
    mid_col_mean = bright_map[int(h * 0.2) : int(h * 0.8), :].mean(axis=0)

    thr = 12.0
    active_rows = np.where(side_row_mean > thr)[0]
    active_cols = np.where(mid_col_mean > thr)[0]

    if len(active_rows) < int(h * 0.3):
        y0, y1 = 0, h
    else:
        y0 = int(active_rows[0])
        y1 = int(active_rows[-1]) + 1

    if len(active_cols) < int(w * 0.3):
        x0, x1 = 0, w
    else:
        x0 = int(active_cols[0])
        x1 = int(active_cols[-1]) + 1

    # Snap cleanly to even pixel dimensions without cutting active picture
    x0 = (x0 // 2) * 2
    y0 = (y0 // 2) * 2
    cw = min(w - x0, even_int(x1 - x0))
    ch = min(h - y0, even_int(y1 - y0))
    return cw, ch, x0, y0


# ---------------------------------------------------------------------------
# Subcommand: probe
# ---------------------------------------------------------------------------
def cmd_probe(args):
    import numpy as np
    from PIL import Image, ImageDraw

    video = Path(args.video).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = probe_video_info(video)
    src_w, src_h = meta["width"], meta["height"]

    # Sample 5 timestamps across the video so dark shots or local double-line subtitles are caught
    sample_fracs = [0.10, 0.30, 0.50, 0.70, 0.88]
    raw_imgs = []
    sample_ts = []
    for idx, frac in enumerate(sample_fracs):
        t = meta["duration"] * frac
        sample_ts.append(t)
        fp = out_dir / f"_probe_{idx}.jpg"
        subprocess.run([
            "ffmpeg", "-y", "-ss", f"{t:.2f}", "-i", str(video),
            "-frames:v", "1", "-q:v", "3", str(fp)
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        raw_imgs.append(Image.open(fp).convert("RGB"))
        fp.unlink(missing_ok=True)

    # Pure black-bar detection (ignores centered subtitles in bottom black bar, NEVER cuts active movie!)
    cw, ch, cx, cy = detect_pure_cinema_bounds([np.array(im) for im in raw_imgs])
    pure_crop = f"{cw}:{ch}:{cx}:{cy}"
    is_full_frame = (cw >= src_w - 4 and ch >= src_h - 4)

    # Scale to 960px FIRST, then draw crisp readable 13px Y-rulers showing ORIGINAL pixel Y!
    tw = 960
    scale = tw / float(src_w)
    th = even_int(src_h * scale)
    font = load_ui_font(13)

    # Pick clear step in original pixels (100px for 4K, 50px for 720p/1080p)
    y_step = 200 if src_h >= 1800 else (100 if src_h >= 1000 else 50)

    rendered = []
    for im, t in zip(raw_imgs, sample_ts):
        small = im.resize((tw, th), Image.Resampling.LANCZOS)
        draw = ImageDraw.Draw(small)
        for orig_y in range(0, src_h, y_step):
            sy = int(round(orig_y * scale))
            draw.line([(0, sy), (tw, sy)], fill=(255, 220, 60), width=1)
            label = f"y={orig_y}"
            draw.rectangle([(4, sy + 2), (68, sy + 18)], fill=(0, 0, 0))
            draw.text((7, sy + 2), label, fill=(255, 220, 60), font=font)
        # Draw cyan pure-cinema box (letterbox-only crop)
        sx0, sy0 = int(round(cx * scale)), int(round(cy * scale))
        sx1, sy1 = int(round((cx + cw) * scale)) - 1, int(round((cy + ch) * scale)) - 1
        draw.rectangle([(sx0, sy0), (sx1, sy1)], outline=(0, 225, 255), width=2)
        if is_full_frame:
            tag = f"t={fmt_tc(t)}  FULL FRAME (crop=\"\", {src_w}x{src_h} {src_w/src_h:.2f}:1)"
        else:
            tag = f"t={fmt_tc(t)}  pure_cinema={pure_crop} ({cw/ch:.2f}:1)"
        draw.rectangle([(tw - 450, 4), (tw - 4, 24)], fill=(0, 0, 0))
        draw.text((tw - 444, 6), tag, fill=(0, 225, 255), font=font)
        rendered.append(small)

    canvas = Image.new("RGB", (tw, th * len(rendered)), (15, 15, 15))
    for i, small in enumerate(rendered):
        canvas.paste(small, (0, i * th))
    preview_path = out_dir / "crop_probe.jpg"
    canvas.save(preview_path, quality=88)

    meta["pure_cinema_crop"] = "" if is_full_frame else pure_crop
    meta["pure_cinema_aspect"] = round((src_w / float(src_h)) if is_full_frame else (cw / float(ch)), 3)
    meta["preview_image"] = str(preview_path)
    out_json = out_dir / "probe.json"
    out_json.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"OK probe -> {out_json}")
    print(f"Video: {src_w}x{src_h} ({meta['codec']}), {meta['duration']:.2f}s, audio={meta['has_audio']}")
    if is_full_frame:
        print(f"Pure cinema crop: \"\" (FULL FRAME {src_w}x{src_h}, {src_w/src_h:.2f}:1 — DO NOT CROP!)")
    else:
        print(f"Pure cinema crop (ONLY strips black bars, NEVER cuts active frame): {pure_crop} ({cw/ch:.2f}:1)")
    print(f"Inspect readable 960px ruler preview: {preview_path}")


# ---------------------------------------------------------------------------
# Subcommand: detect
# ---------------------------------------------------------------------------
def cmd_detect(args):
    from PIL import Image, ImageDraw

    video = Path(args.video).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = probe_video_info(video)

    cw, ch, cx, cy = parse_crop(args.crop, meta["width"], meta["height"])

    # Decouple detection ROI from output crop + hardware decode (-hwaccel videotoolbox) + -an:
    # 1) Pre-scale to 480px wide BEFORE scene score
    # 2) Compute scene score ONLY on top 78% of active movie frame so burned-in bottom subtitles
    #    never trigger false scene cuts — while output frame stays 100% uncropped!
    roi_h = even_int(ch * args.detect_top_ratio)
    roi_crop = f"{cw}:{roi_h}:{cx}:{cy}"
    vf = f"crop={roi_crop},scale=480:-2,select='gt(scene,{args.threshold})',showinfo"
    hw = hwaccel_input_args()

    r = subprocess.run([
        "ffmpeg", *hw, "-i", str(video), "-an", "-vf", vf, "-f", "null", "-"
    ], capture_output=True, text=True)
    if r.returncode != 0 and hw:
        r = subprocess.run([
            "ffmpeg", "-i", str(video), "-an", "-vf", vf, "-f", "null", "-"
        ], capture_output=True, text=True)

    raw_pts = [float(m) for m in re.findall(r"pts_time:([\d\.]+)", r.stderr)]
    cuts = [0.0]
    for t in sorted(raw_pts):
        if t - cuts[-1] >= args.min_gap and meta["duration"] - t >= args.min_gap:
            cuts.append(round(t, 3))

    out_json = out_dir / "candidates.json"
    payload = {
        "video": str(video),
        "crop": args.crop or "",
        "detect_roi": roi_crop,
        "threshold": args.threshold,
        "min_gap": args.min_gap,
        "duration": meta["duration"],
        "count": len(cuts),
        "cuts": cuts,
    }
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Fast single-pass contact-sheet extraction (1 hardware-decoded pass instead of 100+ 4K seeks!)
    sheet_paths = []
    if not args.no_sheet and cuts:
        import numpy as np

        cell_w = 240
        cell_h = even_int(cell_w * ch / cw)
        crop_vf = f"crop={args.crop}," if args.crop else ""
        font = load_ui_font(12)

        # Decode once at 10fps tiny RGB pipe (hardware decoded!) and index exact candidate frames directly
        thumb_fps = 10
        proc = subprocess.Popen([
            "ffmpeg", *hw, "-i", str(video), "-an",
            "-vf", f"fps={thumb_fps},{crop_vf}scale={cell_w}:{cell_h}",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"
        ], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        raw_t = proc.stdout.read()
        proc.wait()
        fb = cell_w * cell_h * 3
        nt = len(raw_t) // fb
        thumbs = {}
        if nt > 0:
            arr_t = np.frombuffer(raw_t[: nt * fb], dtype=np.uint8).reshape((nt, cell_h, cell_w, 3))
            for g_idx, t in enumerate(cuts):
                fi = min(nt - 1, max(0, int(round((t + 0.08) * thumb_fps))))
                thumbs[g_idx] = Image.fromarray(arr_t[fi])

        cols = 5
        per_page = 35
        pages = math.ceil(len(cuts) / per_page)
        for p in range(pages):
            chunk = cuts[p * per_page : (p + 1) * per_page]
            rows = math.ceil(len(chunk) / cols)
            sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (18, 18, 18))
            draw = ImageDraw.Draw(sheet)
            for j, t in enumerate(chunk):
                g_idx = p * per_page + j
                x = (j % cols) * cell_w
                y = (j // cols) * cell_h
                if g_idx in thumbs:
                    sheet.paste(thumbs[g_idx], (x, y))
                draw.rectangle([(x, y), (x + 115, y + 18)], fill=(0, 0, 0))
                draw.text((x + 4, y + 2), f"#{g_idx+1:02d} {fmt_tc(t)}", fill=(255, 220, 120), font=font)
            sp = out_dir / f"candidates_sheet_{p+1}.jpg"
            sheet.save(sp, quality=84)
            sheet_paths.append(str(sp))

    print(f"OK detect -> {out_json} ({len(cuts)} candidate cuts, 480p top-{int(args.detect_top_ratio*100)}% ROI, threshold={args.threshold})")
    for sp in sheet_paths:
        print(f"  sheet: {sp}")


# ---------------------------------------------------------------------------
# Subcommand: prep
# ---------------------------------------------------------------------------
def build_verify_sheet(stills_dir, frame_starts, segments, fps, cw, ch, out_jpg):
    from PIL import Image, ImageDraw

    n = len(frame_starts)
    cell_w = 240
    cell_h = even_int(cell_w * ch / cw)
    cols = 5
    rows = math.ceil(n / cols)
    sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (14, 14, 14))
    draw = ImageDraw.Draw(sheet)
    font = load_ui_font(12)

    for idx in range(n):
        fp = stills_dir / f"shot_{idx+1:03d}.jpg"
        im = Image.open(fp).convert("RGB").resize((cell_w, cell_h), Image.Resampling.LANCZOS)
        x = (idx % cols) * cell_w
        y = (idx // cols) * cell_h
        sheet.paste(im, (x, y))
        t0, t1 = segments[idx]
        draw.rectangle([(x, y), (x + 148, y + 18)], fill=(0, 0, 0))
        draw.text((x + 4, y + 2), f"#{idx+1:02d} {fmt_tc(t0)} ({t1-t0:.1f}s)", fill=(240, 200, 120), font=font)
    sheet.save(out_jpg, quality=84)


def cmd_prep(args):
    import numpy as np

    video = Path(args.video).resolve()
    cuts_file = Path(args.cuts_json).resolve()
    out_dir = Path(args.out_dir).resolve()
    stills_dir = out_dir / "stills_hd"
    out_dir.mkdir(parents=True, exist_ok=True)
    stills_dir.mkdir(parents=True, exist_ok=True)

    meta = probe_video_info(video)
    raw_cuts_data = json.loads(cuts_file.read_text(encoding="utf-8"))
    has_segments = isinstance(raw_cuts_data, dict) and "segments" in raw_cuts_data
    if has_segments:
        raw_segments = raw_cuts_data["segments"]
        if not raw_segments:
            raise RuntimeError("Empty segments list")
    else:
        approx_cuts = raw_cuts_data["cuts"] if isinstance(raw_cuts_data, dict) else raw_cuts_data
        if not approx_cuts:
            raise RuntimeError("Empty cuts list")
        if approx_cuts[0] > 0.05:
            approx_cuts = [0.0] + list(approx_cuts)

    crop_str = args.crop
    if not crop_str and isinstance(raw_cuts_data, dict):
        crop_str = raw_cuts_data.get("crop", "")

    cw, ch, cx, cy = parse_crop(crop_str, meta["width"], meta["height"])
    fps = args.fps

    # Step 1: Pixel-MAD exact integer frame snapping on TOP 78% safe ROI (hardware decoded + -an!)
    mad_w = 160
    roi_h = even_int(ch * 0.78)
    mad_h = even_int(mad_w * roi_h / cw)
    vf_mad = f"fps={fps},crop={cw}:{roi_h}:{cx}:{cy},scale={mad_w}:{mad_h}"
    hw = hwaccel_input_args()

    proc = subprocess.Popen([
        "ffmpeg", *hw, "-i", str(video), "-an",
        "-vf", vf_mad, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"
    ], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    raw_bytes = proc.stdout.read()
    proc.wait()

    frame_bytes = mad_w * mad_h * 3
    n_frames = len(raw_bytes) // frame_bytes
    if n_frames < 10:
        raise RuntimeError("Failed to decode frames for MAD snapping")
    frames = np.frombuffer(raw_bytes[:n_frames * frame_bytes], dtype=np.uint8).reshape((n_frames, mad_h, mad_w, 3)).astype(np.float32)
    diffs = np.mean(np.abs(frames[1:] - frames[:-1]), axis=(1, 2, 3))
    frame_luma = np.mean(frames, axis=(1, 2, 3))

    base_win = args.snap_window
    total_dur = round(n_frames / float(fps), 4)

    def snap_time(t, min_f=0, max_win=None, avoid_black=False):
        if t <= 0.04:
            return 0
        w = base_win if max_win is None else min(base_win, max_win)
        center = int(round(t * fps))
        if w <= 0:
            return min(n_frames - 1, max(min_f, center))
        lo = max(min_f, center - w)
        hi = min(n_frames - 2, center + w)
        if lo >= hi:
            return min(n_frames - 1, max(min_f, center))
        window_diffs = diffs[lo : hi + 1].copy()
        if avoid_black:
            # Penalize snapping onto a pure-black frame when the shot itself isn't pure black
            for offset in range(len(window_diffs)):
                cand_frame = lo + offset + 1
                if cand_frame < n_frames and frame_luma[cand_frame] < 4.0 and frame_luma[min(n_frames - 1, center)] >= 8.0:
                    window_diffs[offset] *= 0.1
        return lo + int(np.argmax(window_diffs)) + 1

    if has_segments:
        exact_frame_starts = []
        exact_frame_ends = []
        exact_segments = []
        for seg in raw_segments:
            s_t, e_t = float(seg[0]), float(seg[1])
            seg_frames = max(3, int(round((e_t - s_t) * fps)))
            # Adaptive clamp: never snap more than 30% of shot duration (protects 0.15s-0.5s micro-cuts!)
            dyn_win = max(1, min(base_win, int(seg_frames * 0.30)))
            f0 = snap_time(s_t, 0, max_win=dyn_win, avoid_black=True)
            f1 = snap_time(e_t, f0 + 3, max_win=dyn_win, avoid_black=False) if e_t < total_dur - 0.1 else n_frames
            exact_frame_starts.append(f0)
            exact_frame_ends.append(f1)
            exact_segments.append([round(f0 / float(fps), 4), round(f1 / float(fps), 4)])
        exact_cuts = [seg[0] for seg in exact_segments]
    else:
        exact_frame_starts = [0]
        for idx_c, t in enumerate(approx_cuts[1:], 1):
            prev_t = approx_cuts[idx_c - 1]
            next_t = approx_cuts[idx_c + 1] if idx_c + 1 < len(approx_cuts) else total_dur
            min_adj = min(t - prev_t, next_t - t)
            dyn_win = max(1, min(base_win, int(min_adj * fps * 0.30)))
            exact_frame_starts.append(snap_time(t, exact_frame_starts[-1] + 3, max_win=dyn_win, avoid_black=True))
        exact_frame_ends = exact_frame_starts[1:] + [n_frames]
        exact_cuts = [round(f / float(fps), 4) for f in exact_frame_starts]
        exact_segments = [
            [exact_cuts[i], exact_cuts[i + 1] if i + 1 < len(exact_cuts) else total_dur]
            for i in range(len(exact_cuts))
        ]

    # Step 2: Re-encode 30fps CFR, ZERO B-frames (-bf 0), forced IDR keyframe at every exact cut!
    # Never upscale beyond original active-movie width cw; keep EXACT active-movie aspect ratio!
    vid_w = even_int(min(args.video_width, cw))
    vid_h = even_int(vid_w * ch / cw)
    mp4_out = out_dir / "clean_zero_flash.mp4"

    net_frames = sum(max(1, f1 - f0) for f0, f1 in zip(exact_frame_starts, exact_frame_ends))
    skipped_ratio = 1.0 - (net_frames / float(max(1, n_frames)))
    use_concat_trim = has_segments and skipped_ratio > 0.05

    base_vf = f"fps={fps}," + (f"crop={crop_str}," if crop_str else "") + f"scale={vid_w}:{vid_h}:flags=lanczos,setsar=1"

    if use_concat_trim:
        # Merge adjacent contiguous shots (f0 == prev_f1) into contiguous runs so 136 shots with 6 gaps
        # becomes split=7 + concat=7 instead of a 136-branch monster filtergraph (zero audio clicks, low RAM!)
        runs = []
        for f0, f1 in zip(exact_frame_starts, exact_frame_ends):
            if runs and f0 == runs[-1][1]:
                runs[-1][1] = f1
            else:
                runs.append([f0, f1])

        play_segments = []
        play_cuts = []
        cum_f = 0
        for f0, f1 in zip(exact_frame_starts, exact_frame_ends):
            p0 = round(cum_f / float(fps), 4)
            cum_f += (f1 - f0)
            p1 = round(cum_f / float(fps), 4)
            play_cuts.append(p0)
            play_segments.append([p0, p1])

        n_runs = len(runs)
        if n_runs == 1:
            r0, r1 = runs[0]
            t0_src, t1_src = r0 / float(fps), r1 / float(fps)
            fc_lines = [f"[0:v]{base_vf},trim=start_frame={r0}:end_frame={r1},setpts=PTS-STARTPTS[vout]"]
            if meta["has_audio"]:
                fc_lines.append(f"[0:a]atrim=start={t0_src:.4f}:end={t1_src:.4f},asetpts=PTS-STARTPTS[aout]")
        else:
            fc_lines = [f"[0:v]{base_vf},split={n_runs}" + "".join(f"[vin{i}]" for i in range(n_runs))]
            if meta["has_audio"]:
                fc_lines.append(f"[0:a]asplit={n_runs}" + "".join(f"[ain{i}]" for i in range(n_runs)))
            concat_inputs = []
            for i, (r0, r1) in enumerate(runs):
                t0_src, t1_src = r0 / float(fps), r1 / float(fps)
                fc_lines.append(f"[vin{i}]trim=start_frame={r0}:end_frame={r1},setpts=PTS-STARTPTS[v{i}]")
                if meta["has_audio"]:
                    fc_lines.append(f"[ain{i}]atrim=start={t0_src:.4f}:end={t1_src:.4f},asetpts=PTS-STARTPTS[a{i}]")
                    concat_inputs.append(f"[v{i}][a{i}]")
                else:
                    concat_inputs.append(f"[v{i}]")
            a_flag = 1 if meta["has_audio"] else 0
            out_maps = "[vout][aout]" if meta["has_audio"] else "[vout]"
            fc_lines.append("".join(concat_inputs) + f"concat=n={n_runs}:v=1:a={a_flag}{out_maps}")

        fc_path = out_dir / "_concat_filter.txt"
        fc_path.write_text(";\n".join(fc_lines), encoding="utf-8")

        kf_expr = ",".join(f"{t:.4f}" for t in play_cuts)
        enc_cmd = [
            "ffmpeg", "-y", *hw, "-i", str(video),
            "-filter_complex_script", str(fc_path),
            "-map", "[vout]",
        ]
        if meta["has_audio"]:
            enc_cmd += ["-map", "[aout]", "-c:a", "aac", "-ac", "1", "-b:a", "96k"]
        else:
            enc_cmd += ["-an"]
        enc_cmd += [
            "-c:v", "libx264", "-preset", "medium", "-crf", str(args.crf),
            "-profile:v", "high", "-bf", "0", "-pix_fmt", "yuv420p",
            "-force_key_frames", kf_expr,
            "-movflags", "+faststart", str(mp4_out)
        ]
        subprocess.run(enc_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
        fc_path.unlink(missing_ok=True)
    else:
        n_runs = 1
        play_cuts = exact_cuts
        play_segments = exact_segments
        kf_expr = ",".join(f"{t:.4f}" for t in play_cuts)
        enc_cmd = [
            "ffmpeg", "-y", *hw, "-i", str(video),
            "-vf", base_vf,
            "-c:v", "libx264", "-preset", "medium", "-crf", str(args.crf),
            "-profile:v", "high", "-bf", "0", "-pix_fmt", "yuv420p",
            "-force_key_frames", kf_expr,
        ]
        if meta["has_audio"]:
            enc_cmd += ["-c:a", "aac", "-ac", "1", "-b:a", "96k"]
        else:
            enc_cmd += ["-an"]
        enc_cmd += ["-movflags", "+faststart", str(mp4_out)]
        subprocess.run(enc_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)

    # Step 3: Extract full-res HD true first frames in parallel (hardware decoded!)
    still_w = even_int(min(args.still_width, cw))
    still_h = even_int(still_w * ch / cw)
    vf_still = (f"crop={crop_str}," if crop_str else "") + f"scale={still_w}:{still_h}:flags=lanczos"

    def extract_still(pair):
        idx, f_idx = pair
        t_img = (f_idx + 0.5) / float(fps)
        out_jpg = stills_dir / f"shot_{idx+1:03d}.jpg"
        subprocess.run([
            "ffmpeg", "-y", *hw, "-ss", f"{t_img:.4f}", "-i", str(video), "-an",
            "-vf", vf_still, "-frames:v", "1", "-q:v", "2", str(out_jpg)
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

    with ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(extract_still, enumerate(exact_frame_starts)))

    # Step 4: Emit full stills verification contact sheet so agent catches any mis-snap in 2 seconds!
    verify_sheet = out_dir / "stills_verify_sheet.jpg"
    build_verify_sheet(stills_dir, exact_frame_starts, play_segments, fps, cw, ch, verify_sheet)

    net_dur = round(sum(max(0.0, seg[1] - seg[0]) for seg in play_segments), 4)
    manifest = {
        "source_video": str(video),
        "crop": crop_str,
        "active_width": cw,
        "active_height": ch,
        "fps": fps,
        "n_frames": n_frames,
        "total_dur": total_dur,
        "net_dur": net_dur,
        "trimmed_concat": use_concat_trim,
        "concat_runs": n_runs,
        "shot_count": len(play_cuts),
        "video_width": vid_w,
        "video_height": vid_h,
        "still_width": still_w,
        "still_height": still_h,
        "mp4_path": str(mp4_out),
        "stills_dir": str(stills_dir),
        "verify_sheet": str(verify_sheet),
        "frame_starts": exact_frame_starts,
        "source_segments": exact_segments,
        "cuts": play_cuts,
        "segments": play_segments,
    }
    manifest_path = out_dir / "prep_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    mb = mp4_out.stat().st_size / (1024 * 1024)
    trim_note = f" (skipped inserts trimmed via {n_runs} merged runs!)" if use_concat_trim else ""
    print(f"OK prep -> {manifest_path}")
    print(f"  {len(play_cuts)} exact cuts snapped at {fps}fps CFR (net={net_dur:.2f}s, source={total_dur:.2f}s){trim_note}")
    print(f"  Zero-flash MP4: {mp4_out} ({mb:.2f} MB, {vid_w}x{vid_h}, crf={args.crf})")
    print(f"  HD stills: {stills_dir} ({still_w}x{still_h}) | verify sheet: {verify_sheet}")


# ---------------------------------------------------------------------------
# Spoiler Audit Helper & Subcommand
# ---------------------------------------------------------------------------
def run_spoiler_audit(shots_list, banlist_path=BANLIST_PATH):
    ban = json.loads(Path(banlist_path).read_text(encoding="utf-8"))
    terms = ban["forbidden_terms"]
    allowed = ban.get("allowed_phrases", [])
    violations = []
    for idx, item in enumerate(shots_list):
        act = item.get("nextAction") or ""
        cleaned = act
        for phrase in allowed:
            cleaned = cleaned.replace(phrase, "")
        for w in terms:
            if w in cleaned:
                violations.append({"shot": idx + 1, "word": w, "nextAction": act})
    return violations


def cmd_audit(args):
    shots = json.loads(Path(args.shots_json).read_text(encoding="utf-8"))
    violations = run_spoiler_audit(shots)
    if violations:
        print(f"SPOILER AUDIT FAILED ({len(violations)} leaks in nextAction):", file=sys.stderr)
        for v in violations[:20]:
            print(f"  Shot {v['shot']:02d} leaked '{v['word']}': {v['nextAction']}", file=sys.stderr)
        sys.exit(1)
    print(f"OK spoiler audit: 0 camera/editing leaks across {len(shots)} shots.")


# ---------------------------------------------------------------------------
# Subcommand: build
# ---------------------------------------------------------------------------
def build_default_prompt(film_title, shot_count, director_hint=""):
    who = f"原片导演{director_hint}" if director_hint else "原片导演"
    return (
        f"你现在是我的实战派电影导演教练。请结合我在这份《{film_title}》{shot_count} 镜盲猜记录里写的原文接法（见下方记录或 HTML 内的 JSON），"
        "用 frank-blind-study 的 debrief 模式生成一份「带满血原片画面 + 可单镜点播的导演视觉复盘报告 HTML」。\n"
        "严格要求（对标 references/debrief_example.md 标准范本）：\n"
        "1. 必须原生看原片视频+听原声：写任何分水岭镜头前，先亲眼核实来光方向、明暗反差、运镜微晃、精确秒数、配乐/静默与表演停顿，绝不凭印象瞎猜；\n"
        "2. 全篇说大白话、零影评腔：像懂行的导演坐在旁边指着屏幕陪看讲戏，只聚焦讨论当前这一镜，不扯空泛的“为后文铺垫/伏笔”；\n"
        "3. 同屏保留我的原文原话 + 先评我科不科学：每镜左边保留我当时的原话，右边直说「对的地方」「不科学处」和 1 句大白话「顺着你思路怎么救」（不要长篇 AI 复制指令）；\n"
        "4. 固定 5 大块深拆当前镜头（每块写 2 句话：1 句真实画面/声音事实 + 1 句为什么这么拍的导演思考）："
        "① 景别、机位与构图 ② 光影与色调 ③ 运镜、时长与切点 ④ 声音与音乐 ⑤ 人物表演；\n"
        f"5. 顶部给出 5 大视听维度评分、全片时长节拍图、我相对{who}的真实强项与高频手癖，底部开出 2–3 条下期专项刻意练习处方。"
    )


def cmd_build(args):
    manifest = json.loads(Path(args.manifest).resolve().read_text(encoding="utf-8"))
    shots_in = json.loads(Path(args.shots_json).resolve().read_text(encoding="utf-8"))
    meta_in = json.loads(Path(args.meta_json).resolve().read_text(encoding="utf-8"))

    cuts = manifest["cuts"]
    segments = manifest.get("segments")
    total_dur = manifest["total_dur"]
    net_dur = manifest.get("net_dur") or total_dur
    stills_dir = Path(manifest["stills_dir"])
    mp4_path = Path(manifest["mp4_path"])

    expected_count = len(segments) if segments else len(cuts)
    if len(shots_in) != expected_count:
        print(f"ERROR: shots count ({len(shots_in)}) != manifest cuts count ({expected_count})", file=sys.stderr)
        sys.exit(1)

    if not args.allow_skip_spoiler_check:
        violations = run_spoiler_audit(shots_in)
        if violations:
            print(f"BUILD BLOCKED — SPOILER LEAK ({len(violations)} violations in nextAction):", file=sys.stderr)
            for v in violations[:20]:
                print(f"  Shot {v['shot']:02d} leaked '{v['word']}': {v['nextAction']}", file=sys.stderr)
            sys.exit(1)

    pad_width = 2 if len(shots_in) < 100 else 3
    shots_payload = []
    for idx, item in enumerate(shots_in):
        if segments:
            t0, t1 = float(segments[idx][0]), float(segments[idx][1])
        else:
            t0 = cuts[idx]
            t1 = cuts[idx + 1] if idx + 1 < len(cuts) else total_dur
        cand3 = stills_dir / f"shot_{idx+1:03d}.jpg"
        cand2 = stills_dir / f"shot_{idx+1:02d}.jpg"
        img_path = cand3 if cand3.exists() else cand2
        if not img_path.exists():
            raise FileNotFoundError(f"Missing HD still for shot {idx+1}: {cand3}")
        b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
        shots_payload.append({
            "num": f"{idx+1:0{pad_width}d}",
            "t0": round(t0, 4),
            "t1": round(t1, 4),
            "start": fmt_tc(t0),
            "end": fmt_tc(t1),
            "dur": f"{(t1 - t0):.1f}s",
            "chap": item["chap"],
            "title": item["title"],
            "note": item["note"],
            "nextAction": item.get("nextAction"),
            "img": f"data:image/jpeg;base64,{b64}",
        })

    mp4_b64 = base64.b64encode(mp4_path.read_bytes()).decode("ascii")

    title = meta_in["title"]
    subtitle_slug = meta_in.get("slug") or re.sub(r"[^a-zA-Z0-9]+", "_", title).strip("_") or "film"
    shot_count = len(shots_payload)
    dur_str = fmt_tc(net_dur).split(".")[0]
    creator = meta_in.get("creator", "原视频素材")
    source_url = meta_in.get("sourceUrl", "").strip()
    director = meta_in.get("director", "").strip()
    agent_prompt = meta_in.get("agentPrompt") or build_default_prompt(title, shot_count, director)

    credit_html = f"原拉片：<strong>{html_lib.escape(creator)}</strong>（{dur_str} · {shot_count} 镜）"
    if source_url:
        source_link_html = f'<a href="{html_lib.escape(source_url, quote=True)}" target="_blank" rel="noopener noreferrer">网页看原视频 ↗</a>'
    else:
        source_link_html = ""

    export_title = f"{title} {shot_count} 镜（{dur_str}）"
    safe_file_stem = re.sub(r'[\\/:*?"<>|\s]+', "", title)
    export_filename = f"拉片笔记_给Agent复盘_{safe_file_stem}_{shot_count}镜.html"

    client_meta = {
        "storageKey": f"blind_study_{subtitle_slug}_{shot_count}_v1",
        "exportTitle": export_title,
        "exportFilename": export_filename,
        "sourceUrl": source_url,
    }

    ar_w = manifest.get("active_width") or manifest["still_width"]
    ar_h = manifest.get("active_height") or manifest["still_height"]
    tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
    replacements = {
        "__PAGE_TITLE__": html_lib.escape(f"{title} · {shot_count} 镜拉片册"),
        "__HEADING_TITLE__": html_lib.escape(title),
        "__FIRST_CHAP__": html_lib.escape(shots_payload[0]["chap"]),
        "__SHOT_COUNT__": str(shot_count),
        "__ASPECT_RATIO__": f"{ar_w} / {ar_h}",
        "__AGENT_PROMPT__": html_lib.escape(agent_prompt),
        "__CREDIT_HTML__": credit_html,
        "__SOURCE_LINK_HTML__": source_link_html,
        "__META_JSON__": json.dumps(client_meta, ensure_ascii=False).replace("</", "<\\/"),
        "__SHOTS_JSON__": json.dumps(shots_payload, ensure_ascii=False).replace("</", "<\\/"),
        "__MP4_B64__": mp4_b64,
    }
    html_out = tpl
    for k, v in replacements.items():
        html_out = html_out.replace(k, v)

    leftovers = re.findall(r"__[A-Z0-9_]+__", html_out)
    if leftovers:
        raise RuntimeError(f"Unreplaced template placeholders: {set(leftovers)}")
    if "<script src=" in html_out or "<link " in html_out:
        raise RuntimeError("External CDN/link tag detected; HTML must be 100% offline!")

    scripts = re.findall(r"<script>(.*?)</script>", html_out, re.S)
    with tempfile.NamedTemporaryFile(suffix=".js", mode="w", encoding="utf-8", delete=False) as tf:
        tf.write("\n".join(scripts))
        js_tmp = tf.name
    try:
        chk = subprocess.run(["node", "--check", js_tmp], capture_output=True, text=True)
        if chk.returncode != 0:
            raise RuntimeError(f"JS syntax check failed:\n{chk.stderr}")
    finally:
        os.unlink(js_tmp)

    out_path = Path(args.out_html).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_out, encoding="utf-8")
    mb = out_path.stat().st_size / (1024 * 1024)
    print(f"OK build -> {out_path} ({mb:.2f} MB)")
    print(f"  {shot_count} shots | aspect {manifest['still_width']}:{manifest['still_height']} | net {dur_str} | 0 spoilers | 0 external links | node --check PASS")


# ---------------------------------------------------------------------------
# Subcommand: debrief (Visual Director Debrief HTML with full-res frames + playable video)
# ---------------------------------------------------------------------------
def cmd_debrief(args):
    manifest = json.loads(Path(args.manifest).resolve().read_text(encoding="utf-8"))
    debrief_in = json.loads(Path(args.debrief_json).resolve().read_text(encoding="utf-8"))
    meta_in = json.loads(Path(args.meta_json).resolve().read_text(encoding="utf-8"))

    cuts = manifest["cuts"]
    segments = manifest.get("segments")
    total_dur = manifest["total_dur"]
    net_dur = manifest.get("net_dur") or total_dur
    stills_dir = Path(manifest["stills_dir"])
    mp4_path = Path(manifest["mp4_path"])

    shots_orig = json.loads(Path(args.shots_json).resolve().read_text(encoding="utf-8")) if getattr(args, "shots_json", None) else None
    shots_in = debrief_in["shots"]
    expected_count = len(segments) if segments else len(cuts)
    if len(shots_in) != expected_count:
        print(f"ERROR: debrief shots ({len(shots_in)}) != manifest cuts ({expected_count})", file=sys.stderr)
        sys.exit(1)

    pad_width = 2 if len(shots_in) < 100 else 3
    shots_out = []
    for idx, item in enumerate(shots_in):
        if segments:
            t0, t1 = float(segments[idx][0]), float(segments[idx][1])
        else:
            t0 = cuts[idx]
            t1 = cuts[idx + 1] if idx + 1 < len(cuts) else total_dur
        cand3 = stills_dir / f"shot_{idx+1:03d}.jpg"
        cand2 = stills_dir / f"shot_{idx+1:02d}.jpg"
        img_path = cand3 if cand3.exists() else cand2
        if not img_path.exists():
            raise FileNotFoundError(f"Missing HD still for shot {idx+1}: {cand3}")
        b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
        # Auto-align action from shots_orig[idx-1].nextAction when --shots-json is passed
        action_txt = item.get("action")
        if (not action_txt) and shots_orig and idx > 0:
            action_txt = shots_orig[idx - 1].get("nextAction") or ""
        shots_out.append({
            "num": f"{idx+1:0{pad_width}d}",
            "t0": round(t0, 4),
            "t1": round(t1, 4),
            "start": fmt_tc(t0),
            "end": fmt_tc(t1),
            "dur": f"{(t1 - t0):.1f}s",
            "chap": item["chap"],
            "title": item["title"],
            "action": action_txt or "",
            "myIdeaClean": item.get("myIdeaClean", ""),
            "myIdeaRaw": item.get("myIdeaRaw", ""),
            "origNote": item.get("origNote", ""),
            "evalGood": item.get("evalGood", ""),
            "evalBad": item.get("evalBad", ""),
            "evalFix": item.get("evalFix", ""),
            "category": item.get("category", "std"),
            "isKey": bool(item.get("isKey", False)),
            "blocks": item.get("blocks", []),
            "dimensions": item.get("dimensions", []),
            "quickNote": item.get("quickNote", ""),
            "img": f"data:image/jpeg;base64,{b64}",
        })

    report_payload = {
        "executiveVerdict": debrief_in["executiveVerdict"],
        "dimensions": debrief_in["dimensions"],
        "strengths": debrief_in["strengths"],
        "weaknesses": debrief_in["weaknesses"],
        "prescriptions": debrief_in["prescriptions"],
        "shots": shots_out,
    }

    mp4_b64 = base64.b64encode(mp4_path.read_bytes()).decode("ascii")
    title = meta_in["title"]
    dur_str = fmt_tc(net_dur).split(".")[0]
    creator = meta_in.get("creator", "原视频素材")
    source_url = meta_in.get("sourceUrl", "").strip()
    ar_w = manifest.get("active_width") or manifest["still_width"]
    ar_h = manifest.get("active_height") or manifest["still_height"]
    key_count = sum(1 for s in shots_out if s["isKey"])

    credit_html = f"原片参照：<strong>{html_lib.escape(creator)}</strong>（{dur_str} · {len(shots_out)} 镜 · {key_count} 镜深度精讲）"
    source_link_html = (
        f'<a href="{html_lib.escape(source_url, quote=True)}" target="_blank" rel="noopener noreferrer">网页看原视频 ↗</a>'
        if source_url else ""
    )

    tpl = DEBRIEF_TEMPLATE_PATH.read_text(encoding="utf-8")
    replacements = {
        "__PAGE_TITLE__": html_lib.escape(f"{title} · 导演视觉复盘报告"),
        "__HEADING_TITLE__": html_lib.escape(f"{title} · 导演视觉复盘"),
        "__SUBTITLE__": html_lib.escape(debrief_in.get("subtitle", f"共完成 {len(shots_out)-1} 镜盲猜实战，按 8 大导演维度对照原片满血画面逐镜精析；每镜点右上角可单镜点播。")),
        "__ASPECT_RATIO__": f"{ar_w} / {ar_h}",
        "__CREDIT_HTML__": credit_html,
        "__SOURCE_LINK_HTML__": source_link_html,
        "__REPORT_JSON__": json.dumps(report_payload, ensure_ascii=False).replace("</", "<\\/"),
        "__MP4_B64__": mp4_b64,
    }
    html_out = tpl
    for k, v in replacements.items():
        html_out = html_out.replace(k, v)

    leftovers = re.findall(r"__[A-Z0-9_]+__", html_out)
    if leftovers:
        raise RuntimeError(f"Unreplaced debrief placeholders: {set(leftovers)}")
    if "<script src=" in html_out or "<link " in html_out:
        raise RuntimeError("External CDN/link tag detected in debrief HTML!")

    scripts = re.findall(r"<script>(.*?)</script>", html_out, re.S)
    with tempfile.NamedTemporaryFile(suffix=".js", mode="w", encoding="utf-8", delete=False) as tf:
        tf.write("\n".join(scripts))
        js_tmp = tf.name
    try:
        chk = subprocess.run(["node", "--check", js_tmp], capture_output=True, text=True)
        if chk.returncode != 0:
            raise RuntimeError(f"Debrief JS syntax check failed:\n{chk.stderr}")
    finally:
        os.unlink(js_tmp)

    out_path = Path(args.out_html).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_out, encoding="utf-8")
    mb = out_path.stat().st_size / (1024 * 1024)
    print(f"OK debrief -> {out_path} ({mb:.2f} MB)")
    print(f"  {len(shots_out)} shots ({key_count} deep watershed dives) | aspect {ar_w}:{ar_h} | 0 external links | node --check PASS")


# ---------------------------------------------------------------------------
# Subcommand: preview
# ---------------------------------------------------------------------------
def cmd_preview(args):
    html_path = Path(args.html).resolve()
    out_png = Path(args.out_png).resolve()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    if not Path(CHROME_BIN).exists():
        print(f"ERROR: Chrome not found at {CHROME_BIN}", file=sys.stderr)
        sys.exit(1)

    w, h = args.size.split("x")
    subprocess.run([
        CHROME_BIN, "--headless=new", "--disable-gpu", "--no-sandbox",
        f"--window-size={w},{h}", "--virtual-time-budget=2500",
        f"--screenshot={out_png}", f"file://{html_path}"
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    print(f"OK preview ({w}x{h}) -> {out_png}")


def main():
    p = argparse.ArgumentParser(description="frank-blind-study CLI v2.2 (Full-Res Cinema + VideoToolbox)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("probe", help="Inspect video & emit readable 960px Y-ruler preview (letterbox-only crop)")
    sp.add_argument("--video", required=True)
    sp.add_argument("--out-dir", required=True)
    sp.set_defaults(func=cmd_probe)

    sd = sub.add_parser("detect", help="Fast 480p top-78%-ROI scene detection + parallel contact sheets")
    sd.add_argument("--video", required=True)
    sd.add_argument("--out-dir", required=True)
    sd.add_argument("--crop", default="", help="Pure-cinema W:H:X:Y crop box (black bars ONLY, never active frame)")
    sd.add_argument("--threshold", type=float, default=0.14)
    sd.add_argument("--min-gap", type=float, default=0.35)
    sd.add_argument("--detect-top-ratio", type=float, default=0.78, help="Top fraction of active frame used for scene score")
    sd.add_argument("--no-sheet", action="store_true")
    sd.set_defaults(func=cmd_detect)

    sr = sub.add_parser("prep", help="Adaptive MAD snap, full-res zero-flash MP4 (auto-trims skipped inserts), Retina HD stills + verify sheet")
    sr.add_argument("--video", required=True)
    sr.add_argument("--cuts-json", required=True, help="JSON list of cuts or {cuts/segments: [...], crop: ...}")
    sr.add_argument("--out-dir", required=True)
    sr.add_argument("--crop", default="", help="Pure-cinema W:H:X:Y crop box (black bars ONLY, never active frame)")
    sr.add_argument("--fps", type=int, default=30)
    sr.add_argument("--snap-window", type=int, default=8, help="Max ±frames search window (auto-clamped to 30% of shot length)")
    sr.add_argument("--video-width", type=int, default=1600, help="Max embedded video width (never upscales source; default 1600 full-res)")
    sr.add_argument("--crf", type=int, default=24, help="H.264 CRF quality (default 24 full-res high -bf 0)")
    sr.add_argument("--still-width", type=int, default=1920, help="Max HD first-frame still width (never upscales source; default 1920)")
    sr.set_defaults(func=cmd_prep)

    sa = sub.add_parser("audit", help="Run mechanical spoiler banlist check on shots.json")
    sa.add_argument("--shots-json", required=True)
    sa.set_defaults(func=cmd_audit)

    sb = sub.add_parser("build", help="Compile 100% offline single-file HTML")
    sb.add_argument("--manifest", required=True, help="prep_manifest.json from prep")
    sb.add_argument("--shots-json", required=True)
    sb.add_argument("--meta-json", required=True)
    sb.add_argument("--out-html", required=True)
    sb.add_argument("--allow-skip-spoiler-check", action="store_true")
    sb.set_defaults(func=cmd_build)

    sdb = sub.add_parser("debrief", help="Compile visual director debrief HTML with full-res frames & playable clips")
    sdb.add_argument("--manifest", required=True, help="prep_manifest.json from prep")
    sdb.add_argument("--debrief-json", required=True, help="8-dimension director debrief JSON")
    sdb.add_argument("--meta-json", required=True)
    sdb.add_argument("--shots-json", default="", help="Optional original shots.json to auto-align shots[i-1].nextAction")
    sdb.add_argument("--out-html", required=True)
    sdb.set_defaults(func=cmd_debrief)

    sv = sub.add_parser("preview", help="Headless Chrome screenshot verification")
    sv.add_argument("--html", required=True)
    sv.add_argument("--out-png", required=True)
    sv.add_argument("--size", default="1440x1180")
    sv.set_defaults(func=cmd_preview)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
