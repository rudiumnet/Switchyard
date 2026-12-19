"""Audio and video via FFmpeg / ffprobe, run as separate processes (keeps FFmpeg's LGPL/GPL licence at arm's length).

Key idea: container conversion is not codec conversion. For video -> video the engine inspects the streams
and *copies* them (no quality loss, very fast) whenever the target container can hold the existing codecs;
it only re-encodes what it must, and says so.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from ..model import (Capability, ConversionError, EngineStatus, Finding, LOSSLESS, LOSSY, Option, Preflight,
                     STRUCTURAL, StepResult, UCError)
from ..security import run_subprocess, tail
from .base import Engine, JobContext


@dataclass(frozen=True)
class AudioFmt:
    mux: str
    encoders: tuple[str, ...]
    lossless: bool
    copy: frozenset
    max_channels: int = 8
    default_kbps: int = 192


AUDIO: dict[str, AudioFmt] = {
    "mp3": AudioFmt("mp3", ("libmp3lame",), False, frozenset({"mp3"}), 2),
    "wav": AudioFmt("wav", ("pcm_s16le",), True, frozenset({"pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_u8", "pcm_f32le"})),
    "flac": AudioFmt("flac", ("flac",), True, frozenset({"flac"})),
    "aac": AudioFmt("adts", ("aac",), False, frozenset({"aac"})),
    "ogg": AudioFmt("ogg", ("libvorbis",), False, frozenset({"vorbis"})),
    "opus": AudioFmt("opus", ("libopus",), False, frozenset({"opus"}), 8, 128),
    "aiff": AudioFmt("aiff", ("pcm_s16be",), True, frozenset({"pcm_s16be", "pcm_s24be", "pcm_s32be"})),
    "wma": AudioFmt("asf", ("wmav2",), False, frozenset({"wmav2", "wmav1"}), 2),
    "ac3": AudioFmt("ac3", ("ac3",), False, frozenset({"ac3"}), 6),
}


@dataclass(frozen=True)
class VideoFmt:
    mux: str
    vcopy: frozenset | None       # None = any codec
    acopy: frozenset | None
    vencoders: tuple[str, ...]
    aencoders: tuple[str, ...]
    chapters: bool = False
    faststart: bool = False


VIDEO: dict[str, VideoFmt] = {
    "mp4": VideoFmt("mp4", frozenset({"h264", "hevc", "av1", "mpeg4", "vp9"}), frozenset({"aac", "mp3", "ac3"}),
                    ("libx264", "mpeg4"), ("aac",), True, True),
    "mkv": VideoFmt("matroska", None, None, ("libx264", "mpeg4"), ("aac",), True),
    "webm": VideoFmt("webm", frozenset({"vp8", "vp9", "av1"}), frozenset({"vorbis", "opus"}),
                     ("libvpx-vp9", "libvpx"), ("libopus", "libvorbis")),
    "avi": VideoFmt("avi", frozenset({"mpeg4", "mjpeg", "msmpeg4v3", "mpeg2video"}), frozenset({"mp3", "ac3", "pcm_s16le"}),
                    ("mpeg4",), ("libmp3lame",)),
    "mov": VideoFmt("mov", frozenset({"h264", "hevc", "mpeg4", "prores", "mjpeg"}),
                    frozenset({"aac", "mp3", "ac3", "pcm_s16le", "pcm_s24le", "alac"}), ("libx264", "mpeg4"), ("aac",), True, True),
}


@dataclass
class Plan:
    mode: str                                   # audio | video | extract
    vcopy: bool = True
    acopy: bool = True
    venc: str = ""
    aenc: str = ""
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    lost: list[str] = field(default_factory=list)
    loss: str = LOSSLESS
    scale_h: int = 0
    pix_fmt: str = ""
    downmix: int = 0


def _which(name: str, env: str) -> str:
    from ..paths import find_tool
    return find_tool(name, env)


class FFmpegEngine(Engine):
    name = "ffmpeg"
    display_name = "FFmpeg (audio & video)"
    license = "LGPL 2.1+ / GPL depending on the build (run as a separate process)"

    ffmpeg = ""
    ffprobe = ""

    def probe(self) -> EngineStatus:
        self.ffmpeg, self.ffprobe = _which("ffmpeg", "SWITCHYARD_FFMPEG"), _which("ffprobe", "SWITCHYARD_FFPROBE")
        if not self.ffmpeg or not self.ffprobe:
            return EngineStatus(False, detail="ffmpeg/ffprobe not found on PATH (set SWITCHYARD_FFMPEG / SWITCHYARD_FFPROBE or install FFmpeg)")
        try:
            ver = subprocess.run([self.ffmpeg, "-hide_banner", "-version"], capture_output=True, text=True, timeout=20).stdout.splitlines()[0]
            enc = subprocess.run([self.ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=20).stdout
            mux = subprocess.run([self.ffmpeg, "-hide_banner", "-muxers"], capture_output=True, text=True, timeout=20).stdout
        except (OSError, subprocess.TimeoutExpired, IndexError) as e:
            return EngineStatus(False, detail=f"ffmpeg could not be run: {e}", path=self.ffmpeg)
        encoders = set(re.findall(r"^\s[VAS][\w.]{5}\s+(\S+)", enc, re.M))
        muxers = set(re.findall(r"^\s[D ]E\s+(\S+)", mux, re.M))
        m = re.search(r"version\s+(\S+)", ver)
        return EngineStatus(True, version=m.group(1) if m else ver, path=self.ffmpeg,
                            detail=f"{len(encoders)} encoders, {len(muxers)} muxers",
                            features={"encoders": encoders, "muxers": muxers})

    # ---------------------------------------------------------------- caps
    def _audio_ok(self, fid: str) -> bool:
        f, st = AUDIO[fid], self.status.features
        return f.mux in st["muxers"] and any(e in st["encoders"] for e in f.encoders)

    def _video_ok(self, fid: str) -> bool:
        f, st = VIDEO[fid], self.status.features
        return f.mux in st["muxers"] and any(e in st["encoders"] for e in f.vencoders) and any(e in st["encoders"] for e in f.aencoders)

    def _first(self, names: tuple[str, ...]) -> str:
        enc = self.status.features["encoders"]
        return next((n for n in names if n in enc), "")

    def capabilities(self) -> list[Capability]:
        a_ok = [i for i in AUDIO if self._audio_ok(i)]
        v_ok = [i for i in VIDEO if self._video_ok(i)]
        caps: list[Capability] = []
        for s in a_ok:
            for d in a_ok:
                if s != d:
                    caps.append(Capability("ffmpeg", s, d, LOSSLESS if AUDIO[d].lossless else LOSSY, 10, options=self._audio_opts(d)))
        for s in v_ok:
            for d in a_ok:
                caps.append(Capability("ffmpeg", s, d, LOSSY, 12, notes=("Extracts the audio track; the video is not included.",),
                                       options=self._audio_opts(d)))
            for d in v_ok:
                if s != d:
                    caps.append(Capability("ffmpeg", s, d, LOSSY, 10, options=self._video_opts(d)))
        return caps

    @staticmethod
    def _audio_opts(dst: str) -> tuple[Option, ...]:
        f = AUDIO[dst]
        opts = []
        if not f.lossless:
            opts.append(Option("bitrate_kbps", "Bitrate (kbps)", "int", f.default_kbps, 32, 512, help="Higher is better and larger."))
        opts += [
            Option("sample_rate", "Sample rate", "choice", 0, choices=((0, "Keep original"), (22050, "22.05 kHz"), (32000, "32 kHz"),
                                                                       (44100, "44.1 kHz"), (48000, "48 kHz"), (96000, "96 kHz"))),
            Option("channels", "Channels", "choice", 0, choices=((0, "Keep original"), (1, "Mono"), (2, "Stereo"))),
        ]
        return tuple(opts)

    @staticmethod
    def _video_opts(dst: str) -> tuple[Option, ...]:
        return (
            Option("crf", "Video quality when re-encoding (lower = better, 18–28 typical)", "int", 23, 0, 51),
            Option("max_height", "Limit video height (px, 0 = original)", "int", 0, 0, 4320),
            Option("audio_kbps", "Audio bitrate when re-encoding (kbps)", "int", 160, 32, 512),
            Option("force_reencode", "Always re-encode (never copy streams)", "bool", False),
        )

    # ---------------------------------------------------------------- probe file
    _probe_cache: dict = {}

    def ffprobe_json(self, path: Path) -> dict:
        st = Path(path).stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
        if key in self._probe_cache:
            return self._probe_cache[key]
        if len(self._probe_cache) > 64:
            self._probe_cache.clear()
        data = self._ffprobe_uncached(path)
        self._probe_cache[key] = data
        return data

    def _ffprobe_uncached(self, path: Path) -> dict:
        try:
            r = subprocess.run([self.ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                               capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ConversionError(f"ffprobe failed: {e}")
        if r.returncode != 0:
            raise ConversionError("This file could not be read as media: " + tail(r.stderr, 300))
        try:
            return json.loads(r.stdout)
        except ValueError:
            raise ConversionError("ffprobe returned unreadable output.")

    @staticmethod
    def summarize(probe: dict) -> dict:
        v = [s for s in probe.get("streams", []) if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]
        a = [s for s in probe.get("streams", []) if s.get("codec_type") == "audio"]
        pics = [s for s in probe.get("streams", []) if s.get("disposition", {}).get("attached_pic")]
        subs = [s for s in probe.get("streams", []) if s.get("codec_type") == "subtitle"]
        other = [s for s in probe.get("streams", []) if s.get("codec_type") not in ("video", "audio", "subtitle") and not s.get("disposition", {}).get("attached_pic")]
        dur = probe.get("format", {}).get("duration")
        return {"video": v, "audio": a, "pics": pics, "subs": subs, "other": other,
                "duration": float(dur) if dur not in (None, "N/A") else 0.0,
                "vcodecs": [s.get("codec_name") for s in v], "acodecs": [s.get("codec_name") for s in a]}

    # ---------------------------------------------------------------- plan
    def _plan(self, cap: Capability, probe: dict, opts: dict) -> Plan:
        s = self.summarize(probe)
        src_is_video = cap.src in VIDEO
        if cap.dst in AUDIO:
            return self._plan_audio(cap, s, opts, "extract" if src_is_video else "audio")
        return self._plan_video(cap, s, opts)

    def _plan_audio(self, cap, s, opts, mode) -> Plan:
        f = AUDIO[cap.dst]
        p = Plan(mode=mode)
        if not s["audio"]:
            raise ConversionError("This file has no audio track to convert.")
        p.aenc = self._first(f.encoders)
        a0 = s["audio"][0]
        codec = a0.get("codec_name", "")
        channels = int(a0.get("channels") or 2)
        want_ch = opts.get("channels") or 0
        out_ch = want_ch or channels
        can_copy = (codec in f.copy and not opts.get("sample_rate") and not want_ch and channels <= f.max_channels
                    and not (not f.lossless and opts.get("bitrate_kbps") not in (None, f.default_kbps)))
        p.acopy = can_copy
        if len(s["audio"]) > 1:
            p.warnings.append(f"The file has {len(s['audio'])} audio tracks; only the first is converted.")
            p.lost.append("additional audio tracks")
        if s["pics"] and mode == "audio":
            p.warnings.append("Embedded cover art is not carried over.")
            p.lost.append("cover art")
        if out_ch > f.max_channels:
            p.downmix = f.max_channels
            p.warnings.append(f"{cap.dst.upper()} supports at most {f.max_channels} channels: audio is downmixed.")
            p.lost.append("surround channels")
        if can_copy:
            p.loss = LOSSLESS
            p.notes.append("The audio stream is copied without re-encoding: no quality loss.")
        elif f.lossless:
            p.loss = LOSSLESS
            if codec not in ("flac", "alac", "wavpack", "ape") and not codec.startswith("pcm"):
                p.notes.append("The source audio is already lossy; the lossless output is larger but does not regain quality.")
        else:
            p.loss = LOSSY
            p.warnings.append(f"Re-encoding to {cap.dst.upper()} is lossy.")
        if mode == "extract":
            p.lost.append("video")
            p.loss = LOSSLESS if can_copy else LOSSY
        return p

    def _plan_video(self, cap, s, opts) -> Plan:
        f = VIDEO[cap.dst]
        p = Plan(mode="video")
        if not s["video"] and not s["audio"]:
            raise ConversionError("No video or audio streams found in this file.")
        force = bool(opts.get("force_reencode"))
        max_h = int(opts.get("max_height") or 0)
        vc, ac = s["vcodecs"], s["acodecs"]
        p.vcopy = bool(vc) and not force and not max_h and (f.vcopy is None or all(c in f.vcopy for c in vc))
        p.acopy = bool(ac) and not force and (f.acopy is None or all(c in f.acopy for c in ac))
        p.venc = self._first(f.vencoders)
        p.aenc = self._first(f.aencoders)
        if vc and not p.vcopy:
            p.warnings.append(f"Video ({', '.join(vc)}) is re-encoded with {p.venc}: this is lossy.")
            p.loss = LOSSY
            v0 = s["video"][0]
            if p.venc in ("libx264", "libvpx-vp9", "libvpx") and v0.get("pix_fmt", "yuv420p") not in ("yuv420p", "yuvj420p"):
                p.pix_fmt = "yuv420p"
                p.warnings.append(f"Pixel format {v0.get('pix_fmt')} is converted to 8-bit 4:2:0 for compatibility.")
            if max_h and int(v0.get("height") or 0) > max_h:
                p.scale_h = max_h
                p.warnings.append(f"Video is scaled down to {max_h} px high.")
        elif vc:
            p.notes.append("Video stream is copied without re-encoding: no quality loss.")
        if ac and not p.acopy:
            p.warnings.append(f"Audio ({', '.join(ac)}) is re-encoded with {p.aenc}: this is lossy.")
            p.loss = LOSSY
        elif ac:
            p.notes.append("Audio stream is copied without re-encoding: no quality loss.")
        if s["subs"]:
            p.warnings.append(f"{len(s['subs'])} subtitle track(s) are not carried over (v0.1 converts audio and video only).")
            p.lost.append("subtitle tracks")
            p.loss = max(p.loss, STRUCTURAL, key=lambda x: {"lossless": 0, "structural": 1, "lossy": 2}[x])
        if s["pics"]:
            p.lost.append("cover art")
        if s["other"]:
            p.warnings.append("Data/attachment streams are not carried over.")
            p.lost.append("data streams")
        if not p.vcopy and not p.acopy and vc and ac:
            pass
        return p

    def applicable(self, cap, src, details):
        # an audio-only MP4/MKV can feed audio targets but is pointless for video targets
        if cap.dst in VIDEO and details.get("audio_only"):
            return "This file contains no video track."
        if cap.src in VIDEO and cap.dst in AUDIO and details.get("has_audio") is False:
            return "This file has no audio track."
        return None

    def preflight(self, cap, src, options):
        opts = self.merge_options(cap, options)
        plan = self._plan(cap, self.ffprobe_json(src), opts)
        return Preflight(loss=plan.loss, warnings=plan.warnings, notes=list(cap.notes) + plan.notes)

    # -------------------------------------------------------------- convert
    def convert(self, cap, src, dst, options, ctx: JobContext) -> StepResult:
        opts = self.merge_options(cap, options)
        probe = self.ffprobe_json(src)
        s = self.summarize(probe)
        plan = self._plan(cap, probe, opts)
        cmd = [self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src)]
        if cap.dst in AUDIO:
            f = AUDIO[cap.dst]
            cmd += ["-map", "0:a:0", "-vn", "-sn", "-dn", "-map_metadata", "0"]
            if plan.acopy:
                cmd += ["-c:a", "copy"]
            else:
                cmd += ["-c:a", plan.aenc]
                if cap.dst == "wav" and self._wide(s):
                    cmd[-1] = "pcm_s24le"
                if cap.dst == "aiff" and self._wide(s):
                    cmd[-1] = "pcm_s24be"
                if not f.lossless:
                    cmd += ["-b:a", f"{opts.get('bitrate_kbps', f.default_kbps)}k"]
                if opts.get("sample_rate"):
                    cmd += ["-ar", str(opts["sample_rate"])]
                ch = opts.get("channels") or (plan.downmix or 0)
                if ch:
                    cmd += ["-ac", str(ch)]
            cmd += ["-f", f.mux]
        else:
            f = VIDEO[cap.dst]
            cmd += ["-map", "0:V?", "-map", "0:a?", "-sn", "-dn", "-map_metadata", "0"]
            cmd += ["-map_chapters", "0" if f.chapters else "-1"]
            if s["video"]:
                if plan.vcopy:
                    cmd += ["-c:v", "copy"]
                else:
                    cmd += ["-c:v", plan.venc]
                    crf = opts["crf"]
                    if plan.venc == "libx264":
                        cmd += ["-preset", "medium", "-crf", str(crf)]
                    elif plan.venc == "libvpx-vp9":
                        cmd += ["-crf", str(max(crf, 10) + 9), "-b:v", "0", "-row-mt", "1"]
                    elif plan.venc == "libvpx":
                        cmd += ["-crf", str(max(crf, 4)), "-b:v", "2M"]
                    elif plan.venc == "mpeg4":
                        cmd += ["-q:v", str(max(1, round(crf / 4.5)))]
                    if plan.pix_fmt:
                        cmd += ["-pix_fmt", plan.pix_fmt]
                    if plan.scale_h:
                        cmd += ["-vf", f"scale=-2:min(ih\\,{plan.scale_h})"]
            if s["audio"]:
                if plan.acopy:
                    cmd += ["-c:a", "copy"]
                else:
                    cmd += ["-c:a", plan.aenc, "-b:a", f"{opts['audio_kbps']}k"]
                    if plan.aenc in ("libmp3lame", "wmav2") and any(int(a.get("channels") or 2) > 2 for a in s["audio"]):
                        cmd += ["-ac", "2"]
            if f.faststart:
                cmd += ["-movflags", "+faststart"]
            cmd += ["-f", f.mux]
        cmd += ["-progress", "pipe:1", "-nostats", str(dst)]
        duration = s["duration"] or 0.0

        def on_line(line: str):
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    t = int(line.split("=", 1)[1]) / 1_000_000
                except ValueError:
                    return
                if duration > 0:
                    ctx.progress(min(0.98, t / duration), "Converting")

        ctx.progress(0.02, "Starting FFmpeg")
        rc, out, err = run_subprocess(cmd, timeout=ctx.timeout, cancel=ctx.cancel, cwd=ctx.workdir, on_stdout_line=on_line, label="FFmpeg")
        if rc != 0 or not Path(dst).exists() or Path(dst).stat().st_size == 0:
            raise ConversionError("FFmpeg could not convert this file: " + (tail(err, 500) or f"exit code {rc}"))
        ctx.progress(1.0, "Done")
        mode = "streams copied" if (plan.acopy and (plan.vcopy or not s["video"])) else "re-encoded"
        return StepResult(str(dst), warnings=plan.warnings, lost=plan.lost, details={"mode": mode, "notes": plan.notes})

    @staticmethod
    def _wide(s) -> bool:
        a = s["audio"][0] if s["audio"] else {}
        bits = int(a.get("bits_per_raw_sample") or a.get("bits_per_sample") or 0)
        return bits > 16 or a.get("sample_fmt", "").startswith(("s32", "flt", "dbl"))

    # --------------------------------------------------------------- verify
    def verify(self, cap, src, dst, ctx) -> list[Finding]:
        try:
            out = self.summarize(self.ffprobe_json(dst))
            inp = self.summarize(self.ffprobe_json(src))
        except UCError as e:
            return [Finding("fail", str(e))]
        findings: list[Finding] = []
        if cap.dst in AUDIO and not out["audio"]:
            return [Finding("fail", "The output has no audio stream.")]
        if cap.dst in VIDEO:
            if inp["video"] and not out["video"]:
                findings.append(Finding("fail", "The video stream is missing in the output."))
            if inp["audio"] and not out["audio"]:
                findings.append(Finding("fail", "The audio stream is missing in the output."))
        if inp["duration"] and out["duration"]:
            tol = max(1.0, inp["duration"] * 0.05)
            if abs(inp["duration"] - out["duration"]) > tol:
                findings.append(Finding("fail", f"Duration differs: {inp['duration']:.2f}s → {out['duration']:.2f}s."))
            else:
                findings.append(Finding("ok", f"Duration preserved ({out['duration']:.2f}s)."))
        if not any(f.level == "fail" for f in findings):
            findings.append(Finding("ok", "Output streams are present and readable."))
        return findings
