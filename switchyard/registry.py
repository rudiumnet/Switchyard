"""Format registry. The data lives in data/formats.json (generated from filetypes.txt)
so formats can be added without touching code."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data" / "formats.json"


@dataclass(frozen=True)
class FormatInfo:
    id: str
    name: str
    categories: tuple[str, ...]
    kind: str
    extensions: tuple[str, ...]
    mime: str
    tier: str
    note: str
    parent: str | None
    labels: tuple[str, ...]
    provenance: str

    @property
    def primary_ext(self) -> str:
        return self.extensions[0] if self.extensions else ""

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "categories": list(self.categories), "kind": self.kind,
                "extensions": list(self.extensions), "mime": self.mime, "tier": self.tier, "note": self.note,
                "parent": self.parent, "labels": list(self.labels), "provenance": self.provenance}


class Registry:
    def __init__(self, path: Path = DATA):
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        self.categories = raw["categories"]
        self.label_index: dict[str, str] = raw["label_index"]
        self.shared_extensions: dict[str, list[str]] = raw["shared_extensions"]
        self._by_id: dict[str, FormatInfo] = {}
        for f in raw["formats"]:
            self._by_id[f["id"]] = FormatInfo(
                id=f["id"], name=f["name"], categories=tuple(f["categories"]), kind=f["kind"],
                extensions=tuple(f["extensions"]), mime=f.get("mime", ""), tier=f.get("tier", "easy"),
                note=f.get("note", ""), parent=f.get("parent"), labels=tuple(f.get("labels", ())),
                provenance=f.get("provenance", "filetypes.txt"))
        self._by_ext: dict[str, list[str]] = {}
        for f in self._by_id.values():
            for e in f.extensions:
                self._by_ext.setdefault(e.lower(), []).append(f.id)

    def __contains__(self, fid: str) -> bool:
        return fid in self._by_id

    def get(self, fid: str) -> FormatInfo:
        try:
            return self._by_id[fid]
        except KeyError:
            raise KeyError(f"unknown format id {fid!r}") from None

    def all(self) -> list[FormatInfo]:
        return list(self._by_id.values())

    def by_extension(self, ext: str) -> list[FormatInfo]:
        """All formats that use this extension. More than one means the extension is ambiguous."""
        return [self._by_id[i] for i in self._by_ext.get(ext.lower().lstrip("."), [])]

    def by_category(self, cat: str) -> list[FormatInfo]:
        return [f for f in self._by_id.values() if cat in f.categories]

    def match_extension(self, filename: str) -> list[FormatInfo]:
        """Longest-suffix match, so 'a.tar.gz' resolves to TAR.GZ and not GZ."""
        parts = Path(filename).name.lower().split(".")
        for n in range(min(3, len(parts) - 1), 0, -1):
            ext = ".".join(parts[-n:])
            hits = self.by_extension(ext)
            if hits:
                return hits
        return []

    def base_name(self, filename: str, fmt_id: str | None) -> str:
        """File name without the format's own extension: 'a.tar.gz' -> 'a', 'x.txt.gz' -> 'x.txt'."""
        name = Path(filename).name
        if fmt_id and fmt_id in self._by_id:
            low = name.lower()
            for e in sorted(self._by_id[fmt_id].extensions, key=len, reverse=True):
                if low.endswith("." + e.lower()):
                    return name[: -(len(e) + 1)] or name
        stem = Path(name).stem
        return stem or name


@lru_cache(maxsize=1)
def load_registry() -> Registry:
    return Registry()
