"""Pure-Python conversions with no external dependencies: text subtitles and delimited data.

Subtitles go through one neutral model (list of Cue) so every pair of formats shares the same parsers/writers.
"""
from __future__ import annotations

import csv
import html
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..model import (Capability, ConversionError, EngineStatus, Finding, LOSSLESS, LOSSY, STRUCTURAL, Preflight,
                     StepResult, Option, worst_loss)
from .base import Engine, JobContext


# --------------------------------------------------------------------- text IO
def read_text(path: Path) -> tuple[str, str, bool]:
    """-> (text, encoding, guessed). Never silently replaces characters."""
    raw = path.read_bytes()
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if raw.startswith(bom):
            return raw.decode(enc), enc, False
    try:
        return raw.decode("utf-8"), "utf-8", False
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace"), "cp1252", True


# ------------------------------------------------------------------- subtitles
@dataclass
class Cue:
    start: float            # seconds
    end: float
    text: str               # plain text with <i>, <b>, <u> only; '\n' for line breaks
    settings: str = ""      # positioning etc. from the source (dropped on write)


@dataclass
class Parsed:
    cues: list[Cue]
    dropped: set[str] = field(default_factory=set)   # kinds of information not representable in the neutral model


TS_SRT = re.compile(r"(\d{1,2}):(\d\d):(\d\d)[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d\d):(\d\d)[,.](\d{1,3})(.*)")
TS_VTT = re.compile(r"(?:(\d{1,3}):)?(\d\d):(\d\d)\.(\d{1,3})\s*-->\s*(?:(\d{1,3}):)?(\d\d):(\d\d)\.(\d{1,3})(.*)")


def _sec(h, m, s, ms) -> float:
    ms = (ms + "00")[:3]
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def _fmt(t: float, sep: str) -> str:
    t = max(0.0, t)
    total_ms = int(round(t * 1000))
    h, rem = divmod(total_ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def parse_srt(text: str) -> Parsed:
    cues, dropped = [], set()
    blocks = re.split(r"\r?\n\s*\r?\n", text.replace("\ufeff", "").strip())
    for b in blocks:
        lines = b.splitlines()
        i = 0
        if lines and re.fullmatch(r"\s*\d+\s*", lines[0]):
            i = 1
        if i >= len(lines):
            continue
        m = TS_SRT.match(lines[i].strip())
        if not m:
            continue
        g = m.groups()
        body = "\n".join(lines[i + 1:])
        if re.search(r"<font\b|\{\\an\d\}", body, re.I):
            dropped.add("font colours / positioning tags")
        body = re.sub(r"</?font[^>]*>", "", body, flags=re.I)
        body = re.sub(r"\{\\[^}]*\}", "", body)
        cues.append(Cue(_sec(g[0], g[1], g[2], g[3]), _sec(g[4], g[5], g[6], g[7]), body.strip("\n"), g[8].strip()))
        if g[8].strip():
            dropped.add("cue positioning")
    return Parsed(cues, dropped)


def parse_vtt(text: str) -> Parsed:
    cues, dropped = [], set()
    text = text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", text.strip())
    for b in blocks:
        lines = b.split("\n")
        if lines[0].startswith("WEBVTT"):
            continue
        if lines[0].startswith(("NOTE", "STYLE", "REGION")):
            dropped.add("NOTE/STYLE/REGION blocks")
            continue
        i = 0
        if "-->" not in lines[0] and len(lines) > 1:
            i = 1  # cue identifier
        m = TS_VTT.match(lines[i].strip())
        if not m:
            continue
        g = m.groups()
        body = "\n".join(lines[i + 1:])
        if g[8].strip():
            dropped.add("cue settings (position/alignment)")
        if re.search(r"<c[.>]|<v[ .]|<\d\d:\d\d|<ruby|<lang", body):
            dropped.add("voice/class/karaoke tags")
        body = re.sub(r"<v[^>]*>", "", body)
        body = re.sub(r"</?(c|v|lang|ruby|rt)[^>]*>", "", body)
        body = re.sub(r"<\d\d:\d\d[:.\d]*>", "", body)
        cues.append(Cue(_sec(g[0], g[1], g[2], g[3]), _sec(g[4], g[5], g[6], g[7]), html.unescape(body) if "&" in body else body, g[8].strip()))
    return Parsed(cues, dropped)


def parse_ass(text: str) -> Parsed:
    cues, dropped = [], set()
    fields: list[str] = []
    in_events = False
    for line in text.replace("\ufeff", "").splitlines():
        s = line.strip()
        if s.lower().startswith("[events]"):
            in_events = True
            continue
        if s.startswith("[") and s.endswith("]"):
            in_events = False
            continue
        if not in_events:
            continue
        if s.lower().startswith("format:"):
            fields = [f.strip().lower() for f in s.split(":", 1)[1].split(",")]
        elif s.lower().startswith("dialogue:") and fields:
            parts = s.split(":", 1)[1].lstrip().split(",", len(fields) - 1)
            if len(parts) < len(fields):
                continue
            d = dict(zip(fields, parts))
            mm = lambda t: re.match(r"(\d+):(\d\d):(\d\d)[.](\d{1,2})", t.strip())
            a, b = mm(d.get("start", "")), mm(d.get("end", ""))
            if not a or not b:
                continue
            body = d.get("text", "")
            if "{" in body:
                dropped.add("ASS styling, positioning and effects")
            body = re.sub(r"\{[^}]*\}", "", body).replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
            cues.append(Cue(_sec(a[1], a[2], a[3], a[4].ljust(2, "0") + "0"), _sec(b[1], b[2], b[3], b[4].ljust(2, "0") + "0"), body))
    if cues and any(d.get("style", "Default") not in ("Default", "*Default") for d in [{}]):
        pass
    cues.sort(key=lambda c: (c.start, c.end))
    return Parsed(cues, dropped)


def write_srt(cues: list[Cue]) -> str:
    out = []
    for i, c in enumerate(cues, 1):
        out.append(f"{i}\n{_fmt(c.start, ',')} --> {_fmt(c.end, ',')}\n{c.text}\n")
    return "\n".join(out)


def write_vtt(cues: list[Cue]) -> str:
    out = ["WEBVTT\n"]
    for c in cues:
        text = re.sub(r"&(?!(amp|lt|gt|nbsp|lrm|rlm);)", "&amp;", c.text)
        out.append(f"{_fmt(c.start, '.')} --> {_fmt(c.end, '.')}\n{text}\n")
    return "\n".join(out)


def write_ass(cues: list[Cue]) -> str:
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 384\nPlayResY: 288\nWrapStyle: 0\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
            "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,1,2,10,10,10,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")

    def ts(t):
        cs = int(round(t * 100))
        h, rem = divmod(cs, 360000)
        m, rem = divmod(rem, 6000)
        s, c = divmod(rem, 100)
        return f"{h}:{m:02d}:{s:02d}.{c:02d}"

    lines = []
    for c in cues:
        t = c.text.replace("\n", "\\N")
        for tag, code in (("i", "i"), ("b", "b"), ("u", "u")):
            t = re.sub(fr"<{tag}>", "{\\\\" + code + "1}", t, flags=re.I)
            t = re.sub(fr"</{tag}>", "{\\\\" + code + "0}", t, flags=re.I)
        lines.append(f"Dialogue: 0,{ts(c.start)},{ts(c.end)},Default,,0,0,0,,{t}")
    return head + "\n".join(lines) + "\n"


def _strip_inline(cues: list[Cue]) -> list[Cue]:
    return cues


SUB_PARSERS = {"srt": parse_srt, "vtt": parse_vtt, "ass": parse_ass}
SUB_WRITERS = {"srt": write_srt, "vtt": write_vtt, "ass": write_ass}


class BuiltinEngine(Engine):
    name = "builtin"
    display_name = "Built-in (subtitles, CSV/TSV)"
    license = "Part of this project"

    def probe(self) -> EngineStatus:
        return EngineStatus(True, version="0.1", detail="pure Python, no dependencies")

    def capabilities(self) -> list[Capability]:
        caps = []
        for s in ("srt", "vtt", "ass"):
            for d in ("srt", "vtt", "ass"):
                if s == d:
                    continue
                loss = STRUCTURAL
                notes = []
                if s == "ass":
                    loss = LOSSY
                    notes.append("ASS styling, fonts, positioning and effects cannot be represented and are removed.")
                if d == "ass":
                    notes.append("Written with one default style; timing is rounded to 10 ms.")
                if s == "vtt":
                    notes.append("Cue positioning and styling blocks are dropped.")
                caps.append(Capability("builtin", s, d, loss, 5, tuple(notes)))
        caps.append(Capability("builtin", "csv", "tsv", LOSSLESS, 5, ("Parsed and rewritten as UTF-8 with tab separators.",),
                               (Option("delimiter", "Input delimiter", "choice", "auto", choices=(("auto", "Detect"), (",", "Comma"), (";", "Semicolon"), ("|", "Pipe"))),)))
        caps.append(Capability("builtin", "tsv", "csv", LOSSLESS, 5, ("Parsed and rewritten as UTF-8 with comma separators.",)))
        return caps

    def preflight(self, cap, src, options):
        self.merge_options(cap, options)
        warns: list[str] = []
        loss = cap.loss
        text, enc, guessed = read_text(src)
        if guessed:
            warns.append("The file is not valid UTF-8; it is read as Windows-1252. Check accents in the result.")
        if cap.src in SUB_PARSERS:
            parsed = SUB_PARSERS[cap.src](text)
            if not parsed.cues:
                raise ConversionError("No subtitle cues were found in this file.")
            for d in sorted(parsed.dropped):
                if cap.dst == "ass" and d.startswith("font"):
                    continue
                warns.append(f"Not carried over: {d}.")
            if cap.dst == "ass":
                warns.append("Timing is rounded to 10 ms (ASS precision).")
            loss = worst_loss(LOSSLESS if not parsed.dropped else STRUCTURAL, STRUCTURAL if cap.src != "ass" else LOSSY)
            if cap.src == "ass" and not parsed.dropped:
                loss = STRUCTURAL
        return Preflight(loss=loss, warnings=warns, notes=list(cap.notes))

    def convert(self, cap, src, dst, options, ctx: JobContext) -> StepResult:
        opts = self.merge_options(cap, options)
        text, enc, guessed = read_text(src)
        warns: list[str] = []
        lost: list[str] = []
        if guessed:
            warns.append("The file is not valid UTF-8; it was read as Windows-1252.")
        ctx.progress(0.2, "Parsing")
        if cap.src in SUB_PARSERS:
            parsed = SUB_PARSERS[cap.src](text)
            if not parsed.cues:
                raise ConversionError("No subtitle cues were found in this file.")
            for d in sorted(parsed.dropped):
                if cap.dst == "ass" and d.startswith("font"):
                    pass
                warns.append(f"Not carried over: {d}.")
                lost.append(d)
            if cap.dst == "ass":
                warns.append("Timing is rounded to 10 ms (ASS precision).")
            out = SUB_WRITERS[cap.dst](parsed.cues)
            Path(dst).write_text(out, encoding="utf-8", newline="\n")
            return StepResult(str(dst), warns, lost, {"cues": len(parsed.cues)})
        # csv <-> tsv
        rows, delim = self._read_rows(text, cap.src, opts.get("delimiter", "auto"))
        if cap.src == "csv" and delim != ",":
            warns.append(f"The CSV used {'a semicolon' if delim == ';' else repr(delim)} as separator; it was detected automatically.")
        with open(dst, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, delimiter="\t" if cap.dst == "tsv" else ",", lineterminator="\n")
            w.writerows(rows)
        ctx.progress(1.0, "Done")
        return StepResult(str(dst), warns, lost, {"rows": len(rows), "columns": max((len(r) for r in rows), default=0)})

    @staticmethod
    def _read_rows(text: str, fmt: str, delim_opt: str) -> tuple[list[list[str]], str]:
        text = text.lstrip("\ufeff")
        if fmt == "tsv":
            delim = "\t"
        elif delim_opt != "auto":
            delim = delim_opt
        else:
            try:
                delim = csv.Sniffer().sniff(text[:20000], delimiters=",;|").delimiter
            except csv.Error:
                delim = ","
        csv.field_size_limit(1 << 27)
        try:
            rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delim))
        except csv.Error as e:
            raise ConversionError(f"The data could not be parsed: {e}")
        return rows, delim

    def verify(self, cap, src, dst, ctx) -> list[Finding]:
        try:
            s_text, _, _ = read_text(src)
            d_text, _, _ = read_text(dst)
            if cap.src in SUB_PARSERS:
                a, b = SUB_PARSERS[cap.src](s_text).cues, SUB_PARSERS[cap.dst](d_text).cues
                if len(a) != len(b):
                    return [Finding("fail", f"Cue count changed ({len(a)} → {len(b)}).")]
                tol = 0.011 if cap.dst == "ass" else 0.0011
                bad = [i for i, (x, y) in enumerate(zip(a, b)) if abs(x.start - y.start) > tol or abs(x.end - y.end) > tol]
                if bad:
                    return [Finding("fail", f"Timing differs in {len(bad)} cue(s), first at #{bad[0] + 1}.")]
                return [Finding("ok", f"All {len(a)} cues present with matching timing.")]
            a_rows, _ = self._read_rows(s_text, cap.src, "auto")
            b_rows, _ = self._read_rows(d_text, cap.dst, "auto")
            if a_rows != b_rows:
                return [Finding("fail", "Table contents differ between input and output.")]
            return [Finding("ok", f"All {len(a_rows)} rows and their values are identical.")]
        except Exception as e:
            return [Finding("fail", f"Could not verify output: {e}")]
