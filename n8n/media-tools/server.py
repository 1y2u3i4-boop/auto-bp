"""Small HTTP wrapper around ffmpeg for the n8n video pipeline.

All paths must live under MEDIA_ROOT (shared volume with n8n).
Endpoints (POST, JSON in / JSON out):
  /probe       {path}                                   -> stream info
  /analyze     {path, max_duration}                     -> probe + silences + loudness + checks
  /concat      {inputs, output, segments?, subtitles?}  -> one vertical mp4 (optional burned subtitles)
  /frames      {path, count}                            -> JPEG frames as base64
  /audio       {path}                                   -> mono mp3 as base64
  /slideshow   {scenes, output, music?, music_volume?, subtitles?}
                                                        -> template video: one image + voice per scene, slow zoom,
                                                           ducked music, burned subtitles; returns scene timeline
  /save_asset  {kind, path, chunks?|b64?, width?, height?}
                                                        -> save a generated asset: voice (pcm16 chunks -> wav),
                                                           music (mp3 chunks), image/cover (data URL -> fitted jpg)
  /save_b64    {path, b64}                              -> write base64 / data URL to file
  /fit_image   {input, output, width, height}           -> crop/scale image to exact size
  /write_text  {path, text}
  /write_json  {path, data}
  /checksums   {dir}                                    -> sha256 of every file (manifest)
  /mkdir       {paths}                                  -> create release folders
GET /files/<path> serves a file from MEDIA_ROOT (links to videos and covers in n8n forms).
"""
import base64
import hashlib
import json
import mimetypes
import os
import re
import subprocess
import tempfile
import urllib.parse
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.realpath(os.environ.get("MEDIA_ROOT", "/data/media"))
W, H, FPS = 720, 1280, 30


class BadRequest(Exception):
    pass


def safe(path, must_exist=False):
    if not path:
        raise BadRequest("path is required")
    full = os.path.realpath(path if os.path.isabs(path) else os.path.join(ROOT, path))
    if full != ROOT and not full.startswith(ROOT + os.sep):
        raise BadRequest(f"path outside {ROOT}: {path}")
    if must_exist and not os.path.exists(full):
        raise BadRequest(f"file not found: {path}")
    return full


def run(cmd, timeout=900):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {p.stderr[-1500:]}")
    return p


def probe(path):
    full = safe(path, must_exist=True)
    p = run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", full])
    info = json.loads(p.stdout)
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    fps = None
    if v and v.get("avg_frame_rate", "0/0") != "0/0":
        n, d = v["avg_frame_rate"].split("/")
        fps = round(float(n) / float(d), 2) if float(d) else None
    return {
        "path": full,
        "duration": round(float(info.get("format", {}).get("duration", 0) or 0), 3),
        "size_bytes": int(info.get("format", {}).get("size", 0) or 0),
        "has_video": v is not None,
        "has_audio": a is not None,
        "width": v.get("width") if v else None,
        "height": v.get("height") if v else None,
        "fps": fps,
        "vcodec": v.get("codec_name") if v else None,
        "acodec": a.get("codec_name") if a else None,
    }


def analyze(path, max_duration=45):
    info = probe(path)
    silences, mean_db, max_db = [], None, None
    if info["has_audio"]:
        p = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-i", info["path"],
             "-af", "silencedetect=noise=-35dB:d=1.2,volumedetect", "-f", "null", "-"],
            capture_output=True, text=True, timeout=600)
        start = None
        for line in p.stderr.splitlines():
            m = re.search(r"silence_start: ([\d.]+)", line)
            if m:
                start = float(m.group(1))
            m = re.search(r"silence_end: ([\d.]+)", line)
            if m and start is not None:
                silences.append({"start": round(start, 2), "end": round(float(m.group(1)), 2)})
                start = None
            m = re.search(r"mean_volume: (-?[\d.]+) dB", line)
            if m:
                mean_db = float(m.group(1))
            m = re.search(r"max_volume: (-?[\d.]+) dB", line)
            if m:
                max_db = float(m.group(1))
        if start is not None:
            silences.append({"start": round(start, 2), "end": info["duration"]})
    dur = info["duration"]
    inner = [s for s in silences if s["start"] > 0.5 and s["end"] < dur - 0.5]
    checks = [
        {"check": "duration", "ok": 0 < dur <= max_duration, "critical": True,
         "details": f"{dur:.1f} s (limit {max_duration} s)"},
        {"check": "video_stream", "ok": info["has_video"], "critical": True, "details": info["vcodec"]},
        {"check": "audio_stream", "ok": info["has_audio"], "critical": True, "details": info["acodec"]},
        {"check": "vertical_format", "ok": bool(info["height"] and info["width"] and info["height"] > info["width"]),
         "critical": True, "details": f"{info['width']}x{info['height']}"},
        {"check": "audible", "ok": mean_db is not None and mean_db > -40, "critical": True,
         "details": f"mean {mean_db} dB"},
        {"check": "no_clipping", "ok": max_db is None or max_db < -0.1, "critical": False,
         "details": f"max {max_db} dB"},
        {"check": "no_long_silence", "ok": not inner, "critical": False,
         "details": "; ".join(f"{s['start']}-{s['end']} s" for s in inner) or "none"},
    ]
    return {**info, "silences": silences, "mean_volume_db": mean_db, "max_volume_db": max_db,
            "checks": checks,
            "ok": all(c["ok"] for c in checks if c["critical"]),
            "warnings": [c["check"] for c in checks if not c["ok"] and not c["critical"]]}


def _chunks(text, max_words=4, max_chars=26):
    words, out, cur = text.split(), [], []
    for w in words:
        cand = " ".join(cur + [w])
        if cur and (len(cur) >= max_words or len(cand) > max_chars):
            out.append(" ".join(cur))
            cur = [w]
        else:
            cur.append(w)
    if cur:
        out.append(" ".join(cur))
    return out


def _ts(t):
    t = max(t, 0)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def build_ass(segments, durations):
    """segments[i].text is spread over clip i proportionally to chunk length."""
    events, offset = [], 0.0
    for seg, dur in zip(segments, durations):
        chunks = _chunks(seg.get("text", ""))
        a, b = offset + 0.15, offset + max(dur - 0.25, 0.4)
        total = sum(len(c) for c in chunks) or 1
        t = a
        for c in chunks:
            nt = t + (b - a) * len(c) / total
            txt = c.replace("\\", "").replace("{", "(").replace("}", ")")
            events.append(f"Dialogue: 0,{_ts(t)},{_ts(nt)},Sub,,0,0,0,,{txt}")
            t = nt
        offset += dur
    return "\n".join([
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding",
        "Style: Sub,DejaVu Sans,52,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,0,0,1,4,0,2,60,60,300,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events, ""])


def concat(inputs, output, segments=None, subtitles=True):
    if not inputs:
        raise BadRequest("inputs is empty")
    infos = [probe(p) for p in inputs]
    out = safe(output)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    cmd, filters, labels = ["ffmpeg", "-y", "-hide_banner"], [], []
    for info in infos:
        cmd += ["-i", info["path"]]
    extra = len(infos)
    for i, info in enumerate(infos):
        filters.append(f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
                       f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS},format=yuv420p[v{i}]")
        if info["has_audio"]:
            filters.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo[a{i}]")
        else:
            cmd += ["-f", "lavfi", "-t", str(info["duration"]), "-i", "anullsrc=r=48000:cl=stereo"]
            filters.append(f"[{extra}:a]aformat=channel_layouts=stereo[a{i}]")
            extra += 1
        labels.append(f"[v{i}][a{i}]")
    filters.append(f"{''.join(labels)}concat=n={len(infos)}:v=1:a=1[vc][ac]")
    vout = "[vc]"
    tmp = None
    if subtitles and segments:
        tmp = tempfile.NamedTemporaryFile("w", suffix=".ass", delete=False, encoding="utf-8")
        tmp.write(build_ass(segments, [i["duration"] for i in infos]))
        tmp.close()
        filters.append(f"[vc]ass={tmp.name}[vs]")
        vout = "[vs]"
    cmd += ["-filter_complex", ";".join(filters), "-map", vout, "-map", "[ac]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-b:a", "160k",
            "-movflags", "+faststart", out]
    try:
        run(cmd)
    finally:
        if tmp:
            os.unlink(tmp.name)
    return probe(out)


GAP, ZOOM = 0.35, 0.12   # pause after each scene's voice, s; zoom range of the slow camera move


def _motion(i, n):
    """Slow camera move for scene i (zoom in, zoom out, pan right, pan left by turns) over n frames."""
    p = f"on/{max(n - 1, 1)}"
    cx, cy = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    return [(f"1+{ZOOM}*{p}", cx, cy), (f"{1 + ZOOM}-{ZOOM}*{p}", cx, cy),
            (f"{1 + ZOOM}", f"(iw-iw/zoom)*{p}", cy), (f"{1 + ZOOM}", f"(iw-iw/zoom)*(1-{p})", cy)][i % 4]


def slideshow(scenes, output, music=None, music_volume=0.15, subtitles=True):
    """Channel template: each scene = one still image with a slow zoom/pan for the length of its voice-over."""
    if not scenes:
        raise BadRequest("scenes is empty")
    images = [safe(s.get("image"), must_exist=True) for s in scenes]
    voices = [probe(s.get("audio")) for s in scenes]
    durs = [round(v["duration"] + GAP, 3) for v in voices]
    total = round(sum(durs), 3)
    out = safe(output)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    k = len(scenes)
    cmd = ["ffmpeg", "-y", "-hide_banner"]
    for img in images:
        cmd += ["-i", img]
    for v in voices:
        cmd += ["-i", v["path"]]
    if music:
        cmd += ["-stream_loop", "-1", "-i", safe(music, must_exist=True)]
    filters, labels = [], []
    for i, d in enumerate(durs):
        n = max(int(round(d * FPS)), 1)
        z, x, y = _motion(i, n)
        filters.append(f"[{i}:v]scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,crop={W * 2}:{H * 2},setsar=1,"
                       f"zoompan=z='{z}':x='{x}':y='{y}':d={n}:s={W}x{H}:fps={FPS},trim=end_frame={n},"
                       f"setpts=PTS-STARTPTS,format=yuv420p[v{i}]")
        filters.append(f"[{k + i}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                       f"apad=whole_dur={d},atrim=0:{d},asetpts=PTS-STARTPTS[a{i}]")
        labels.append(f"[v{i}][a{i}]")
    filters.append(f"{''.join(labels)}concat=n={k}:v=1:a=1[vc][n0]")
    filters.append("[n0]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[narr]")
    aout = "[narr]"
    if music:
        filters.append(f"[{2 * k}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,atrim=0:{total},"
                       f"asetpts=PTS-STARTPTS,volume={float(music_volume)},afade=t=in:d=0.8,"
                       f"afade=t=out:st={max(total - 1.5, 0)}:d=1.5[mus]")
        filters.append("[narr]asplit=2[nv][sc]")
        filters.append("[mus][sc]sidechaincompress=threshold=0.02:ratio=6:attack=20:release=400[duck]")
        filters.append("[nv][duck]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[mix]")
        aout = "[mix]"
    vout, tmp = "[vc]", None
    if subtitles:
        tmp = tempfile.NamedTemporaryFile("w", suffix=".ass", delete=False, encoding="utf-8")
        tmp.write(build_ass([{"text": s.get("text", "")} for s in scenes], durs))
        tmp.close()
        filters.append(f"[vc]ass={tmp.name}[vs]")
        vout = "[vs]"
    cmd += ["-filter_complex", ";".join(filters), "-map", vout, "-map", aout, "-t", str(total),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", out]
    try:
        run(cmd)
    finally:
        if tmp:
            os.unlink(tmp.name)
    timeline, t = [], 0.0
    for s, d in zip(scenes, durs):
        timeline.append({"idx": s.get("idx"), "start": round(t, 2), "end": round(t + d, 2)})
        t += d
    return {**probe(out), "timeline": timeline}


def save_asset(kind, path, chunks=None, b64=None, width=1080, height=1920, rate=24000):
    """Write a generated asset: voice = raw pcm16 mono chunks -> wav, music = mp3 chunks, image/cover -> fitted jpg."""
    out = safe(path)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    if kind in ("voice", "music"):
        data = b"".join(base64.b64decode(c) for c in chunks or [])
        if not data:
            raise BadRequest("no audio data")
        if kind == "voice":
            raw = out + ".raw.wav"
            with wave.open(raw, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(int(rate))
                w.writeframes(data)
            # TTS models leave silence before and after the line: trim both ends so scenes follow each other tightly
            trim = "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.05"
            try:
                run(["ffmpeg", "-y", "-hide_banner", "-i", raw, "-af", f"{trim},areverse,{trim},areverse", out])
            finally:
                os.unlink(raw)
        else:
            with open(out, "wb") as fh:
                fh.write(data)
        return {"path": out, "duration": probe(out)["duration"], "size_bytes": os.path.getsize(out)}
    if kind in ("image", "cover"):
        if not b64:
            raise BadRequest("no image data")
        raw = out + (".src.jpg" if b64.startswith("data:image/jpeg") else ".src.png")
        save_b64(raw, b64)
        try:
            fit_image(raw, out, width, height)
        finally:
            os.unlink(raw)
        return {"path": out, "size_bytes": os.path.getsize(out)}
    raise BadRequest(f"unknown asset kind: {kind}")


def frames(path, count=6):
    info = probe(path)
    res = []
    with tempfile.TemporaryDirectory() as d:
        for i in range(int(count)):
            t = info["duration"] * (i + 0.5) / int(count)
            f = os.path.join(d, f"{i}.jpg")
            run(["ffmpeg", "-y", "-hide_banner", "-ss", f"{t:.2f}", "-i", info["path"], "-frames:v", "1",
                 "-vf", "scale=480:-2", "-q:v", "4", f])
            with open(f, "rb") as fh:
                res.append({"t": round(t, 2), "b64": base64.b64encode(fh.read()).decode()})
    return {"duration": info["duration"], "frames": res}


def audio(path):
    info = probe(path)
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "a.mp3")
        run(["ffmpeg", "-y", "-hide_banner", "-i", info["path"], "-vn", "-ac", "1", "-ar", "16000",
             "-b:a", "48k", f])
        with open(f, "rb") as fh:
            return {"duration": info["duration"], "format": "mp3", "b64": base64.b64encode(fh.read()).decode()}


def save_b64(path, b64):
    out = safe(path)
    if b64.startswith("data:"):
        b64 = b64.split(",", 1)[1]
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "wb") as fh:
        fh.write(base64.b64decode(b64))
    return {"path": out, "size_bytes": os.path.getsize(out)}


def fit_image(inp, output, width=1080, height=1920):
    src, out = safe(inp, must_exist=True), safe(output)
    run(["ffmpeg", "-y", "-hide_banner", "-i", src, "-vf",
         f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}",
         "-q:v", "2", out])
    return {"path": out, "size_bytes": os.path.getsize(out)}


def write_file(path, content):
    out = safe(path)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(content)
    return {"path": out, "size_bytes": os.path.getsize(out)}


def checksums(dir_):
    base = safe(dir_, must_exist=True)
    files = []
    for root, _, names in os.walk(base):
        for n in sorted(names):
            f = os.path.join(root, n)
            h = hashlib.sha256()
            with open(f, "rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""):
                    h.update(block)
            files.append({"path": os.path.relpath(f, base), "sha256": h.hexdigest(),
                          "size_bytes": os.path.getsize(f)})
    return {"dir": base, "files": files}


def mkdir(paths):
    made = []
    for p in paths or []:
        full = safe(p)
        os.makedirs(full, exist_ok=True)
        made.append(full)
    return {"created": made}


ROUTES = {
    "/probe": lambda b: probe(b.get("path")),
    "/analyze": lambda b: analyze(b.get("path"), float(b.get("max_duration", 45))),
    "/concat": lambda b: concat(b.get("inputs", []), b.get("output"), b.get("segments"), b.get("subtitles", True)),
    "/slideshow": lambda b: slideshow(b.get("scenes", []), b.get("output"), b.get("music") or None,
                                      b.get("music_volume", 0.15), b.get("subtitles", True)),
    "/save_asset": lambda b: save_asset(b.get("kind"), b.get("path"), b.get("chunks"), b.get("b64"),
                                        b.get("width", 1080), b.get("height", 1920), b.get("rate", 24000)),
    "/frames": lambda b: frames(b.get("path"), b.get("count", 6)),
    "/audio": lambda b: audio(b.get("path")),
    "/save_b64": lambda b: save_b64(b.get("path"), b.get("b64", "")),
    "/fit_image": lambda b: fit_image(b.get("input"), b.get("output"), b.get("width", 1080), b.get("height", 1920)),
    "/write_text": lambda b: write_file(b.get("path"), b.get("text", "")),
    "/write_json": lambda b: write_file(b.get("path"), json.dumps(b.get("data"), ensure_ascii=False, indent=2)),
    "/checksums": lambda b: checksums(b.get("dir")),
    "/mkdir": lambda b: mkdir(b.get("paths")),
}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, payload):
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"ok": True, "root": ROOT})
        if self.path.startswith("/files/"):
            return self._file(urllib.parse.unquote(self.path[len("/files/"):].split("?")[0]))
        self._send(404, {"error": "not found"})

    def _file(self, rel):
        try:
            full = safe(rel, must_exist=True)
        except BadRequest as e:
            return self._send(404, {"error": str(e)})
        if not os.path.isfile(full):
            return self._send(404, {"error": "not a file"})
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        size = os.path.getsize(full)
        self.send_response(200)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith(("text/", "application/json")) else ""))
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with open(full, "rb") as fh:
            while chunk := fh.read(1 << 20):
                self.wfile.write(chunk)

    def do_POST(self):
        fn = ROUTES.get(self.path)
        if not fn:
            return self._send(404, {"error": f"unknown endpoint {self.path}"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            self._send(200, fn(body))
        except BadRequest as e:
            self._send(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001 - report any ffmpeg/IO failure to the caller
            self._send(500, {"error": str(e)})

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} {fmt % args}")


if __name__ == "__main__":
    os.makedirs(ROOT, exist_ok=True)
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 8080))), Handler).serve_forever()
