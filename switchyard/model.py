"""Plain data types shared by every layer. No logic that touches the file system."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Callable

# Loss classes, ordered from best to worst.
LOSSLESS = "lossless"      # content is carried over unchanged (remux, rewrap, lossless recode)
STRUCTURAL = "structural"  # content kept, but layout/features/formatting may change
LOSSY = "lossy"            # information is discarded (re-encode, flatten, drop sheets...)
LOSS_ORDER = {LOSSLESS: 0, STRUCTURAL: 1, LOSSY: 2}


def worst_loss(*losses: str) -> str:
    return max(losses, key=lambda x: LOSS_ORDER[x]) if losses else LOSSLESS


class UCError(Exception):
    """Base class for errors that are shown to the user as-is."""


class ConversionError(UCError):
    pass


class Cancelled(UCError):
    pass


class DependencyMissing(UCError):
    pass


@dataclass(frozen=True)
class Option:
    """A user-tunable setting. The UI only shows options that belong to the chosen route."""
    id: str
    label: str
    type: str                     # int | float | bool | choice
    default: Any = None
    min: float | None = None
    max: float | None = None
    choices: tuple = ()           # for type == choice: tuple of (value, label)
    help: str = ""

    def coerce(self, value: Any) -> Any:
        try:
            if self.type == "bool":
                if isinstance(value, str):
                    return value.strip().lower() in ("1", "true", "yes", "on")
                return bool(value)
            if self.type == "int":
                v = int(value)
            elif self.type == "float":
                v = float(value)
            elif self.type == "choice":
                allowed = [c[0] for c in self.choices]
                if value not in allowed and str(value) in [str(a) for a in allowed]:
                    value = allowed[[str(a) for a in allowed].index(str(value))]
                if value not in allowed:
                    raise ValueError(f"must be one of {allowed}")
                return value
            else:
                return value
        except (TypeError, ValueError) as e:
            raise UCError(f"Option '{self.label}': invalid value {value!r} ({e})")
        if self.min is not None and v < self.min or self.max is not None and v > self.max:
            raise UCError(f"Option '{self.label}': {v} is outside {self.min}..{self.max}")
        return v

    def to_dict(self) -> dict:
        d = asdict(self)
        d["choices"] = [list(c) for c in self.choices]
        return d


@dataclass(frozen=True)
class Capability:
    """One directed conversion an engine can perform: src format id -> dst format id."""
    engine: str
    src: str
    dst: str
    loss: str = LOSSY
    cost: int = 10                       # planner weight; lower is preferred
    notes: tuple[str, ...] = ()          # limitations that always apply to this route
    options: tuple[Option, ...] = ()

    @property
    def key(self) -> str:
        return f"{self.engine}:{self.src}>{self.dst}"


@dataclass
class Preflight:
    """What an engine knows about converting THIS file with THIS capability, before running."""
    loss: str
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class EngineStatus:
    available: bool
    version: str = ""
    detail: str = ""           # why unavailable, or what features were found
    path: str = ""
    features: dict[str, Any] = field(default_factory=dict)


@dataclass
class Detection:
    format_id: str | None
    confidence: float                       # 0..1
    method: str = ""                        # signature | container | content | extension | none
    evidence: list[str] = field(default_factory=list)
    candidates: list[tuple[str, float]] = field(default_factory=list)
    extension_matches: bool | None = None   # None if the file has no extension
    warnings: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)   # e.g. codecs

    @property
    def confident(self) -> bool:
        return self.format_id is not None and self.confidence >= 0.8


@dataclass
class Route:
    steps: list[Capability]

    @property
    def src(self) -> str:
        return self.steps[0].src

    @property
    def dst(self) -> str:
        return self.steps[-1].dst

    @property
    def via(self) -> list[str]:
        return [s.dst for s in self.steps[:-1]]

    @property
    def cost(self) -> int:
        return sum(s.cost for s in self.steps)

    @property
    def loss(self) -> str:
        return worst_loss(*[s.loss for s in self.steps])

    @property
    def indirect(self) -> bool:
        return len(self.steps) > 1


@dataclass
class StepResult:
    output: str
    warnings: list[str] = field(default_factory=list)
    lost: list[str] = field(default_factory=list)       # information that could not be preserved
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class Finding:
    level: str      # ok | warn | fail
    message: str


ProgressFn = Callable[[float, str], None]
