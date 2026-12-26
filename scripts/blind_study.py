#!/usr/bin/env python3
"""
frank-blind-study CLI
Zero-flash, zero-spoiler, single-file MUBI/Criterion HTML builder for director shot-by-shot blind study.

Subcommands:
  probe   Inspect video metadata, suggest crop, and emit ruler preview JPG for visual crop verification.
  detect  Run ffmpeg scene-change detection on cropped area + generate numbered contact sheets.
  prep    Snap verified cuts to exact 30fps CFR integer frames via pixel MAD, encode zero-B-frame forced-IDR MP4,
          and extract 960px HD true first frames from original video.
  audit   Run strict mechanical spoiler check on shots.json (nextAction must be 100% pure screenplay Action).
  build   Compile 100% offline single-file HTML (runs spoiler audit + zero-CDN check + node --check).
  preview Render desktop (1440x1020) and optional mobile (390x844) headless Chrome screenshots.
"""

import argparse
import base64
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
BANLIST_PATH = SKILL_DIR / "references" / "spoiler_banlist.json"
CHROME_BIN = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def run_cmd(cmd, capture=True, check=True):
    return subprocess.run(cmd, capture_output=capture, text=True, check=check)


def probe_video_info(video_path):
    r = run_cmd([
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration:stream=codec_type,width,height,r_frame_rate,avg_frame_rate",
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


# ---------------------------------------------------------------------------
# Subcommand: probe
# ---------------------------------------------------------------------------
def cmd_probe(args):
    from PIL import Image, ImageDraw

    video = Path(args.video).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = probe_video_info(video)

    # Auto cropdetect on middle 15 seconds
    mid = max(0.0, meta["duration"] * 0.35)
    cd = subprocess.run([
        "ffmpeg", "-ss", f"{mid:.2f}", "-t", "15", "-i", str(video),
        "-vf", "cropdetect=24:2:0", "-f", "null", "-"
    ], capture_output=True, text=True)
    crops = re.findall(r"crop=(\d+:\d+:\d+:\d+)", cd.stderr)
    suggested_crop = max(set(crops), key=crops.count) if crops else f"{meta['width']}:{meta['height']}:0:0"

    # Extract 3 sample frames with Y-coordinate ruler lines every 50px so agent can visually avoid subtitles
    sample_fracs = [0.15, 0.50, 0.80]
    thumbs = []
    for idx, frac in enumerate(sample_fracs):
        t = meta["duration"] * frac
        fp = out_dir / f"_probe_{idx}.jpg"
        subprocess.run([
            "ffmpeg", "-y", "-ss", f"{t:.2f}", "-i", str(video),
            "-frames:v", "1", "-q:v", "3", str(fp)
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        im = Image.open(fp).convert("RGB")
        draw = ImageDraw.Draw(im)
        w, h = im.size
        # Draw horizontal pixel ruler lines every 50px
        for y in range(0, h, 50):
            draw.line([(0, y), (w, y)], fill=(255, 220, 60), width=1)
            draw.rectangle([(4, y + 2), (54, y + 18)], fill=(0, 0, 0))
            draw.text((8, y + 4), f"y={y}", fill=(255, 220, 60))
        # Highlight suggested crop box in cyan
        cw, ch, cx, cy = parse_crop(suggested_crop, w, h)
        draw.rectangle([(cx, cy), (cx + cw - 1, cy + ch - 1)], outline=(0, 220, 255), width=3)
        draw.rectangle([(w - 220, 6), (w - 6, 28)], fill=(0, 0, 0))
        draw.text((w - 214, 10), f"t={fmt_tc(t)} cropdetect={suggested_crop}", fill=(0, 220, 255))
        thumbs.append(im)
        fp.unlink(missing_ok=True)

    # Stack vertically scaled to max 960px wide
    tw = min(960, thumbs[0].width)
    th = int(thumbs[0].height * (tw / thumbs[0].width))
    canvas = Image.new("RGB", (tw, th * len(thumbs)), (15, 15, 15))
    for i, im in enumerate(thumbs):
        canvas.paste(im.resize((tw, th), Image.Resampling.LANCZOS), (0, i * th))
    preview_path = out_dir / "crop_probe.jpg"
    canvas.save(preview_path, quality=88)

    meta["suggested_crop"] = suggested_crop
    meta["preview_image"] = str(preview_path)
    out_json = out_dir / "probe.json"
    out_json.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"OK probe -> {out_json}")
    print(f"Video: {meta['width']}x{meta['height']}, {meta['duration']:.2f}s, audio={meta['has_audio']}")
    print(f"Suggested cropdetect (cyan box): {suggested_crop}")
    print(f"Inspect ruler preview before detect: {preview_path}")


# ---------------------------------------------------------------------------
# Subcommand: detect
# ---------------------------------------------------------------------------
def cmd_detect(args):
    from PIL import Image, ImageDraw

    video = Path(args.video).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = probe_video_info(video)

    vf_parts = []
    if args.crop:
        vf_parts.append(f"crop={args.crop}")
    vf_parts.append(f"select='gt(scene,{args.threshold})',showinfo")
    vf = ",".join(vf_parts)

    r = subprocess.run([
        "ffmpeg", "-i", str(video), "-vf", vf, "-f", "null", "-"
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
        "threshold": args.threshold,
        "min_gap": args.min_gap,
        "duration": meta["duration"],
        "count": len(cuts),
        "cuts": cuts,
    }
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Optional contact sheet for fast visual scan
    sheet_paths = []
    if not args.no_sheet:
        cw, ch, _, _ = parse_crop(args.crop, meta["width"], meta["height"])
        cell_w = 240
        cell_h = even_int(cell_w * ch / cw)
        cols = 5
        per_page = 35
        pages = math.ceil(len(cuts) / per_page)
        crop_vf = f"crop={args.crop}," if args.crop else ""
        for p in range(pages):
            chunk = cuts[p * per_page : (p + 1) * per_page]
            rows = math.ceil(len(chunk) / cols)
            sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (18, 18, 18))
            draw = ImageDraw.Draw(sheet)
            for j, t in enumerate(chunk):
                g_idx = p * per_page + j
                tmp_jpg = out_dir / f"_cand_{g_idx:03d}.jpg"
                subprocess.run([
                    "ffmpeg", "-y", "-ss", f"{t + 0.08:.3f}", "-i", str(video),
                    "-vf", f"{crop_vf}scale={cell_w}:{cell_h}",
                    "-frames:v", "1", "-q:v", "5", str(tmp_jpg)
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                im = Image.open(tmp_jpg).convert("RGB")
                x = (j % cols) * cell_w
                y = (j // cols) * cell_h
                sheet.paste(im, (x, y))
                draw.rectangle([(x, y), (x + 115, y + 18)], fill=(0, 0, 0))
                draw.text((x + 4, y + 3), f"#{g_idx+1:02d} {fmt_tc(t)}", fill=(255, 220, 120))
                tmp_jpg.unlink(missing_ok=True)
            sp = out_dir / f"candidates_sheet_{p+1}.jpg"
            sheet.save(sp, quality=84)
            sheet_paths.append(str(sp))

    print(f"OK detect -> {out_json} ({len(cuts)} candidate cuts, threshold={args.threshold})")
    for sp in sheet_paths:
        print(f"  sheet: {sp}")


# ---------------------------------------------------------------------------
# Subcommand: prep
# ---------------------------------------------------------------------------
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

    cw, ch, _, _ = parse_crop(crop_str, meta["width"], meta["height"])
    fps = args.fps

    # Step 1: Pixel-MAD exact integer frame snapping at target CFR fps
    mad_w = 160
    mad_h = even_int(mad_w * ch / cw)
    vf_mad = f"fps={fps}," + (f"crop={crop_str}," if crop_str else "") + f"scale={mad_w}:{mad_h}"

    proc = subprocess.Popen([
        "ffmpeg", "-i", str(video),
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

    win = args.snap_window
    total_dur = round(n_frames / float(fps), 4)

    def snap_time(t, min_f=0):
        if t <= 0.04:
            return 0
        center = int(round(t * fps))
        lo = max(min_f, center - win)
        hi = min(n_frames - 2, center + win)
        if lo >= hi:
            return min(n_frames - 1, max(min_f, center))
        return lo + int(np.argmax(diffs[lo : hi + 1])) + 1

    if has_segments:
        exact_frame_starts = []
        exact_segments = []
        for seg in raw_segments:
            s_t, e_t = float(seg[0]), float(seg[1])
            f0 = snap_time(s_t, 0)
            f1 = snap_time(e_t, f0 + 4) if e_t < total_dur - 0.1 else n_frames
            exact_frame_starts.append(f0)
            exact_segments.append([round(f0 / float(fps), 4), round(f1 / float(fps), 4)])
        exact_cuts = [seg[0] for seg in exact_segments]
    else:
        exact_frame_starts = [0]
        for t in approx_cuts[1:]:
            exact_frame_starts.append(snap_time(t, exact_frame_starts[-1] + 4))
        exact_cuts = [round(f / float(fps), 4) for f in exact_frame_starts]
        exact_segments = [
            [exact_cuts[i], exact_cuts[i + 1] if i + 1 < len(exact_cuts) else total_dur]
            for i in range(len(exact_cuts))
        ]

    # Step 2: Re-encode 30fps CFR, ZERO B-frames (-bf 0), forced IDR keyframe at every exact cut!
    vid_w = even_int(args.video_width)
    vid_h = even_int(vid_w * ch / cw)
    mp4_out = out_dir / "clean_zero_flash.mp4"
    vf_enc = f"fps={fps}," + (f"crop={crop_str}," if crop_str else "") + f"scale={vid_w}:{vid_h}"
    kf_expr = ",".join(f"{t:.4f}" for t in exact_cuts)

    enc_cmd = [
        "ffmpeg", "-y", "-i", str(video),
        "-vf", vf_enc,
        "-c:v", "libx264", "-preset", "medium", "-crf", str(args.crf),
        "-profile:v", "baseline", "-bf", "0", "-pix_fmt", "yuv420p",
        "-force_key_frames", kf_expr,
    ]
    if meta["has_audio"]:
        enc_cmd += ["-c:a", "aac", "-ac", "1", "-b:a", "48k"]
    else:
        enc_cmd += ["-an"]
    enc_cmd += ["-movflags", "+faststart", str(mp4_out)]
    subprocess.run(enc_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)

    # Step 3: Extract 960px HD true first frames directly from original source video
    still_w = even_int(args.still_width)
    still_h = even_int(still_w * ch / cw)
    vf_still = (f"crop={crop_str}," if crop_str else "") + f"scale={still_w}:{still_h}"
    for idx, f_idx in enumerate(exact_frame_starts):
        t_img = (f_idx + 0.5) / float(fps)
        out_jpg = stills_dir / f"shot_{idx+1:03d}.jpg"
        subprocess.run([
            "ffmpeg", "-y", "-ss", f"{t_img:.4f}", "-i", str(video),
            "-vf", vf_still, "-frames:v", "1", "-q:v", "3", str(out_jpg)
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

    manifest = {
        "source_video": str(video),
        "crop": crop_str,
        "fps": fps,
        "n_frames": n_frames,
        "total_dur": total_dur,
        "shot_count": len(exact_cuts),
        "video_width": vid_w,
        "video_height": vid_h,
        "still_width": still_w,
        "still_height": still_h,
        "mp4_path": str(mp4_out),
        "stills_dir": str(stills_dir),
        "frame_starts": exact_frame_starts,
        "cuts": exact_cuts,
        "segments": exact_segments,
    }
    manifest_path = out_dir / "prep_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    mb = mp4_out.stat().st_size / (1024 * 1024)
    print(f"OK prep -> {manifest_path}")
    print(f"  {len(exact_cuts)} exact cuts snapped at {fps}fps CFR ({total_dur:.2f}s)")
    print(f"  Zero-flash MP4: {mp4_out} ({mb:.2f} MB, {vid_w}x{vid_h})")
    print(f"  HD stills: {stills_dir} ({still_w}x{still_h})")


# ---------------------------------------------------------------------------
# Spoiler Audit Helper & Subcommand
# ---------------------------------------------------------------------------
def run_spoiler_audit(shots_list, banlist_path=BANLIST_PATH):
    ban = json.loads(Path(banlist_path).read_text(encoding="utf-8"))
    terms = ban["forbidden_terms"]
    violations = []
    for idx, item in enumerate(shots_list):
        act = item.get("nextAction") or ""
        for w in terms:
            if w in act:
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
        f"你现在是我的实战派电影导演教练。请结合我在这份《{film_title}》{shot_count} 镜盲猜记录里写的接镜思路与原片对照"
        "（见下方记录或 HTML 内的 JSON），说人话、直接给硬核复盘：\n"
        "1. 挑毛病：指出我写过的镜头里有哪些越轴、跳切生硬、空间断层、站桩平视或节奏泄气的硬伤；\n"
        "2. 提优化：不逼我照搬原片，顺着我的调度直觉给出怎么改机位、景别、声画先入或切点能拍得更狠；\n"
        f"3. 找差异：对比我和{who}在视点、压迫感、信息差与节奏控制上的核心不同，总结我的个人视角倾向与短板。"
    )


def cmd_build(args):
    manifest = json.loads(Path(args.manifest).resolve().read_text(encoding="utf-8"))
    shots_in = json.loads(Path(args.shots_json).resolve().read_text(encoding="utf-8"))
    meta_in = json.loads(Path(args.meta_json).resolve().read_text(encoding="utf-8"))

    cuts = manifest["cuts"]
    segments = manifest.get("segments")
    total_dur = manifest["total_dur"]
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

    # Assemble shots payload with embedded HD first frames
    pad_width = 2 if len(shots_in) < 100 else 3
    shots_payload = []
    for idx, item in enumerate(shots_in):
        if segments:
            t0, t1 = float(segments[idx][0]), float(segments[idx][1])
        else:
            t0 = cuts[idx]
            t1 = cuts[idx + 1] if idx + 1 < len(cuts) else total_dur
        # Support both 3-digit (prep default) and 2-digit legacy still filenames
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
    dur_str = fmt_tc(total_dur).split(".")[0]
    creator = meta_in.get("creator", "原视频素材")
    source_url = meta_in.get("sourceUrl", "").strip()
    director = meta_in.get("director", "").strip()
    agent_prompt = meta_in.get("agentPrompt") or build_default_prompt(title, shot_count, director)

    credit_html = f"原拉片：<strong>{html_lib.escape(creator)}</strong>（{dur_str} · {shot_count} 镜）"
    if source_url:
        source_link_html = f'<a href="{html_lib.escape(source_url, quote=True)}" target="_blank" rel="noopener noreferrer">网页看原视频 ↗</a>'
    else:
        source_link_html = ""

    export_title = f"{title} {shot_count} 镜（00:00—{dur_str}）"
    safe_file_stem = re.sub(r'[\\/:*?"<>|\s]+', "", title)
    export_filename = f"拉片笔记_给Agent复盘_{safe_file_stem}_{shot_count}镜.html"

    client_meta = {
        "storageKey": f"blind_study_{subtitle_slug}_{shot_count}_v1",
        "exportTitle": export_title,
        "exportFilename": export_filename,
        "sourceUrl": source_url,
    }

    tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
    replacements = {
        "__PAGE_TITLE__": html_lib.escape(f"{title} · {shot_count} 镜拉片册"),
        "__HEADING_TITLE__": html_lib.escape(title),
        "__FIRST_CHAP__": html_lib.escape(shots_payload[0]["chap"]),
        "__SHOT_COUNT__": str(shot_count),
        "__ASPECT_RATIO__": f"{manifest['still_width']} / {manifest['still_height']}",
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

    # Guardrails: zero unreplaced placeholders, zero external assets, valid JS syntax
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
    print(f"  {shot_count} shots | aspect {manifest['still_width']}:{manifest['still_height']} | 0 spoilers | 0 external links | node --check PASS")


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
    p = argparse.ArgumentParser(description="frank-blind-study CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("probe", help="Inspect video & emit Y-ruler crop preview JPG")
    sp.add_argument("--video", required=True)
    sp.add_argument("--out-dir", required=True)
    sp.set_defaults(func=cmd_probe)

    sd = sub.add_parser("detect", help="Detect candidate scene cuts + contact sheets")
    sd.add_argument("--video", required=True)
    sd.add_argument("--out-dir", required=True)
    sd.add_argument("--crop", default="", help="W:H:X:Y crop box")
    sd.add_argument("--threshold", type=float, default=0.14)
    sd.add_argument("--min-gap", type=float, default=0.35)
    sd.add_argument("--no-sheet", action="store_true")
    sd.set_defaults(func=cmd_detect)

    sr = sub.add_parser("prep", help="MAD-snap cuts, encode zero-flash CFR MP4, extract 960px HD stills")
    sr.add_argument("--video", required=True)
    sr.add_argument("--cuts-json", required=True, help="JSON list of cut seconds or {cuts: [...], crop: ...}")
    sr.add_argument("--out-dir", required=True)
    sr.add_argument("--crop", default="", help="W:H:X:Y crop box")
    sr.add_argument("--fps", type=int, default=30)
    sr.add_argument("--snap-window", type=int, default=10, help="±frames search window for pixel MAD snap")
    sr.add_argument("--video-width", type=int, default=640, help="Embedded video width (use 480 for >6min clips)")
    sr.add_argument("--crf", type=int, default=28)
    sr.add_argument("--still-width", type=int, default=960)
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

    sv = sub.add_parser("preview", help="Headless Chrome screenshot verification")
    sv.add_argument("--html", required=True)
    sv.add_argument("--out-png", required=True)
    sv.add_argument("--size", default="1440x1020")
    sv.set_defaults(func=cmd_preview)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
