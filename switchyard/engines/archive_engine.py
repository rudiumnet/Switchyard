"""Archives with the Python standard library only (zipfile, tarfile, gzip, bz2, lzma).

Safety model: nothing is ever extracted to disk. Members are streamed from the input archive straight into the
output archive, so a malicious '../../x' member can never write outside the work directory. Unsafe names,
links and special files are skipped (and reported), encrypted members stop the job, and totals are capped.
"""
from __future__ import annotations

import bz2
import gzip
import hashlib
import lzma
import shutil
import stat
import tarfile
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

from ..model import (Capability, ConversionError, EngineStatus, Finding, LOSSLESS, Option, Preflight, STRUCTURAL,
                     StepResult)
from ..security import safe_member_path
from .base import Engine, JobContext

TAR_CODEC = {"tar": None, "targz": "gz", "tarbz2": "bz2", "tarxz": "xz"}
STREAM_IDS = {"gz", "bz2", "xz"}
CHUNK = 1 << 20


def _open_stream(path: Path, codec: str | None):
    if codec == "gz":
        return gzip.open(path, "rb")
    if codec == "bz2":
        return bz2.open(path, "rb")
    if codec == "xz":
        return lzma.open(path, "rb")
    return open(path, "rb")


@contextmanager
def _open_out(path: Path, codec: str | None, level: int):
    """Writer for a (re)compressed stream. Always closes the file it opens (matters on Windows)."""
    if codec == "gz":
        with open(path, "wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=level, mtime=0) as g:
            yield g
    elif codec == "bz2":
        with bz2.open(path, "wb", compresslevel=level) as f:
            yield f
    elif codec == "xz":
        with lzma.open(path, "wb", preset=level) as f:
            yield f
    else:
        with open(path, "wb") as f:
            yield f


def _sha(path: Path, codec: str | None) -> str:
    h = hashlib.sha256()
    with _open_stream(path, codec) as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _zip_mode(info: zipfile.ZipInfo) -> int:
    return (info.external_attr >> 16) & 0xFFFF


class ArchiveEngine(Engine):
    name = "archive"
    display_name = "Archives (Python standard library)"
    license = "PSF (standard library)"

    def probe(self) -> EngineStatus:
        return EngineStatus(True, version="stdlib", detail="zip, tar, gzip, bzip2, xz")

    def capabilities(self) -> list[Capability]:
        lvl = (Option("level", "Compression level (1 fast – 9 small)", "int", 6, 1, 9),)
        caps: list[Capability] = []
        tars = list(TAR_CODEC)
        for s in tars:
            for d in tars:
                if s != d:
                    caps.append(Capability("archive", s, d, LOSSLESS, 3,
                                           ("Only the compression layer changes; the TAR stream is copied byte for byte.",), lvl))
        for s in STREAM_IDS:
            for d in STREAM_IDS:
                if s != d:
                    caps.append(Capability("archive", s, d, LOSSLESS, 3, ("The data is decompressed and recompressed unchanged.",), lvl))
        for t in tars:
            caps.append(Capability("archive", "zip", t, STRUCTURAL, 8,
                                   ("Symbolic links, special files and encrypted entries are not supported.",
                                    "ZIP timestamps have no time zone; owner and group are not stored in ZIP."), lvl))
            caps.append(Capability("archive", t, "zip", STRUCTURAL, 8,
                                   ("Symbolic links, hard links and special files are skipped.", "Owner and group names are dropped."), lvl))
        return caps

    # ------------------------------------------------------------- scanning
    def _scan(self, path: Path, fmt: str) -> dict:
        """Count what can and cannot be carried across, without reading file data."""
        info = {"files": 0, "dirs": 0, "bytes": 0, "unsafe": 0, "links": 0, "encrypted": 0, "dups": 0}
        seen = set()
        if fmt == "zip":
            try:
                zf = zipfile.ZipFile(path)
            except zipfile.BadZipFile as e:
                raise ConversionError(f"The ZIP file is damaged: {e}")
            with zf:
                for zi in zf.infolist():
                    safe = safe_member_path(zi.filename)
                    if safe is None:
                        info["unsafe"] += 1
                    elif stat.S_ISLNK(_zip_mode(zi)):
                        info["links"] += 1
                    elif zi.flag_bits & 1:
                        info["encrypted"] += 1
                    elif str(safe) in seen:
                        info["dups"] += 1
                    else:
                        seen.add(str(safe))
                        if zi.is_dir():
                            info["dirs"] += 1
                        else:
                            info["files"] += 1
                            info["bytes"] += zi.file_size
        else:
            try:
                tf = tarfile.open(path, "r:*")
            except (tarfile.TarError, OSError) as e:
                raise ConversionError(f"The TAR file is damaged: {e}")
            with tf:
                for ti in tf:
                    safe = safe_member_path(ti.name)
                    if safe is None:
                        info["unsafe"] += 1
                    elif ti.issym() or ti.islnk() or not (ti.isfile() or ti.isdir()):
                        info["links"] += 1
                    elif str(safe) in seen:
                        info["dups"] += 1
                    else:
                        seen.add(str(safe))
                        if ti.isdir():
                            info["dirs"] += 1
                        else:
                            info["files"] += 1
                            info["bytes"] += ti.size
        s = self.settings
        if info["files"] + info["dirs"] > s.max_archive_files:
            raise ConversionError(f"The archive has more than {s.max_archive_files:,} entries; refusing to process it.")
        if info["bytes"] > s.max_archive_bytes:
            raise ConversionError(f"The archive would expand to more than {s.max_archive_bytes / 1024 ** 3:.0f} GiB; refusing to process it.")
        if info["encrypted"]:
            raise ConversionError(f"{info['encrypted']} entr{'y is' if info['encrypted'] == 1 else 'ies are'} password-protected; encrypted archives are not supported.")
        return info

    def _warnings(self, info: dict) -> list[str]:
        w = []
        if info["unsafe"]:
            w.append(f"{info['unsafe']} entr{'y' if info['unsafe'] == 1 else 'ies'} with unsafe paths (absolute or '..') were skipped.")
        if info["links"]:
            w.append(f"{info['links']} link or special file(s) were skipped.")
        if info["dups"]:
            w.append(f"{info['dups']} duplicate name(s) were skipped (the first one is kept).")
        return w

    def preflight(self, cap, src, options):
        self.merge_options(cap, options)
        if cap.src == "zip" or cap.dst == "zip":
            tar_side = cap.src if cap.src != "zip" else cap.dst
            info = self._scan(src, "zip" if cap.src == "zip" else "tar")
            warns = self._warnings(info)
            loss = STRUCTURAL
            return Preflight(loss=loss, warnings=warns, notes=list(cap.notes))
        return Preflight(loss=LOSSLESS, notes=list(cap.notes))

    # ---------------------------------------------------------- conversion
    def convert(self, cap, src, dst, options, ctx: JobContext) -> StepResult:
        opts = self.merge_options(cap, options)
        level = opts["level"]
        if "zip" in (cap.src, cap.dst):
            return self._repack(cap, src, dst, level, ctx)
        s_codec = TAR_CODEC.get(cap.src, cap.src if cap.src in STREAM_IDS else None)
        d_codec = TAR_CODEC.get(cap.dst, cap.dst if cap.dst in STREAM_IDS else None)
        total = max(1, src.stat().st_size)
        done = 0
        try:
            with _open_stream(src, s_codec) as inp, _open_out(dst, d_codec, level) as out:
                while chunk := inp.read(CHUNK):
                    ctx.check_cancel()
                    out.write(chunk)
                    done += len(chunk)
                    ctx.progress(min(0.95, 0.1 + done / (done + total)), "Recompressing")
        except (OSError, EOFError, lzma.LZMAError, zipfile.BadZipFile) as e:
            raise ConversionError(f"The compressed data is damaged or unreadable: {e}")
        return StepResult(str(dst), details={"mode": "recompressed"})

    def _repack(self, cap, src: Path, dst: Path, level: int, ctx: JobContext) -> StepResult:
        info = self._scan(src, "zip" if cap.src == "zip" else "tar")
        warns = self._warnings(info)
        lost = ["owner and group names"] if cap.dst == "zip" else ["ZIP-only metadata (comments, extra fields)"]
        total = max(1, info["bytes"])
        done = 0
        seen: set[str] = set()
        if cap.src == "zip":
            tar_codec = TAR_CODEC[cap.dst]
            mode = {None: "w", "gz": "w:gz", "bz2": "w:bz2", "xz": "w:xz"}[tar_codec]
            kw = {"compresslevel": level} if tar_codec in ("gz", "bz2") else ({"preset": level} if tar_codec == "xz" else {})
            with zipfile.ZipFile(src) as zf, tarfile.open(dst, mode, format=tarfile.PAX_FORMAT, **kw) as tf:
                for zi in zf.infolist():
                    ctx.check_cancel()
                    safe = safe_member_path(zi.filename)
                    if safe is None or stat.S_ISLNK(_zip_mode(zi)) or str(safe) in seen:
                        continue
                    seen.add(str(safe))
                    ti = tarfile.TarInfo(str(safe))
                    ti.mtime = time.mktime(zi.date_time + (0, 0, -1)) if zi.date_time[0] >= 1980 else 0
                    perm = _zip_mode(zi) & 0o777
                    if zi.is_dir():
                        ti.type, ti.mode = tarfile.DIRTYPE, perm or 0o755
                        tf.addfile(ti)
                    else:
                        ti.size, ti.mode = zi.file_size, perm or 0o644
                        with zf.open(zi) as fh:
                            tf.addfile(ti, fh)
                        done += zi.file_size
                        ctx.progress(min(0.95, done / total), "Repacking")
        else:
            with tarfile.open(src, "r:*") as tf, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=level, allowZip64=True) as zf:
                for ti in tf:
                    ctx.check_cancel()
                    safe = safe_member_path(ti.name)
                    if safe is None or not (ti.isfile() or ti.isdir()) or str(safe) in seen:
                        continue
                    seen.add(str(safe))
                    t = time.localtime(max(ti.mtime, 315532800))
                    zi = zipfile.ZipInfo(str(safe) + ("/" if ti.isdir() else ""), date_time=t[:6])
                    zi.external_attr = ((stat.S_IFDIR if ti.isdir() else stat.S_IFREG) | (ti.mode & 0o777)) << 16
                    zi.compress_type = zipfile.ZIP_STORED if ti.isdir() else zipfile.ZIP_DEFLATED
                    if ti.isdir():
                        zf.writestr(zi, b"")
                    else:
                        with tf.extractfile(ti) as fh, zf.open(zi, "w", force_zip64=ti.size >= 2 ** 31) as out:
                            shutil.copyfileobj(fh, out, CHUNK)
                        done += ti.size
                        ctx.progress(min(0.95, done / total), "Repacking")
        return StepResult(str(dst), warns, lost, {"files": info["files"], "dirs": info["dirs"], "mode": "repacked"})

    # -------------------------------------------------------------- verify
    def _manifest(self, path: Path, fmt: str) -> dict[str, tuple]:
        m: dict[str, tuple] = {}
        if fmt == "zip":
            with zipfile.ZipFile(path) as zf:
                for zi in zf.infolist():
                    safe = safe_member_path(zi.filename)
                    if safe is None or stat.S_ISLNK(_zip_mode(zi)) or str(safe) in m:
                        continue
                    if zi.is_dir():
                        m[str(safe)] = ("dir", 0, "")
                    else:
                        h = hashlib.sha256()
                        with zf.open(zi) as fh:
                            while c := fh.read(CHUNK):
                                h.update(c)
                        m[str(safe)] = ("file", zi.file_size, h.hexdigest())
        else:
            with tarfile.open(path, "r:*") as tf:
                for ti in tf:
                    safe = safe_member_path(ti.name)
                    if safe is None or not (ti.isfile() or ti.isdir()) or str(safe) in m:
                        continue
                    if ti.isdir():
                        m[str(safe)] = ("dir", 0, "")
                    else:
                        h = hashlib.sha256()
                        with tf.extractfile(ti) as fh:
                            while c := fh.read(CHUNK):
                                h.update(c)
                        m[str(safe)] = ("file", ti.size, h.hexdigest())
        return m

    def verify(self, cap, src, dst, ctx) -> list[Finding]:
        try:
            if "zip" in (cap.src, cap.dst):
                a = self._manifest(src, "zip" if cap.src == "zip" else "tar")
                b = self._manifest(dst, "zip" if cap.dst == "zip" else "tar")
                if a != b:
                    missing = sorted(set(a) - set(b))[:3]
                    changed = [k for k in a if k in b and a[k] != b[k]][:3]
                    return [Finding("fail", f"Archive contents differ (missing: {missing}, changed: {changed}).")]
                return [Finding("ok", f"All {len(a)} entries match by name, size and SHA-256.")]
            s_codec = TAR_CODEC.get(cap.src, cap.src if cap.src in STREAM_IDS else None)
            d_codec = TAR_CODEC.get(cap.dst, cap.dst if cap.dst in STREAM_IDS else None)
            if _sha(src, s_codec) != _sha(dst, d_codec):
                return [Finding("fail", "Decompressed data differs between input and output.")]
            return [Finding("ok", "Decompressed data is identical (SHA-256).")]
        except Exception as e:
            return [Finding("fail", f"Could not verify archive: {e}")]
