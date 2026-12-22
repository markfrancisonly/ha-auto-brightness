from __future__ import annotations

import math
from typing import Any, List, Tuple

def parse_number(value: Any) -> float:
    """float() that also refuses nan and inf: neither is a light level."""
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"Not a finite number: {value}")
    return number

def parse_map_string(map_string: str) -> List[Tuple[float, float]]:
    """Parse 'src:dst, src:dst' into sorted (src, dst) float pairs."""
    if not isinstance(map_string, str) or ":" not in map_string:
        raise ValueError("Invalid map string")
    pairs: List[Tuple[float, float]] = []
    for part in map_string.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            raise ValueError(f"Invalid mapping entry '{part}'")
        a, b = part.split(":", 1)
        try:
            src = parse_number(a.strip())
            dst = parse_number(b.strip())
        except Exception as e:
            raise ValueError(f"Invalid number in mapping '{part}': {e}") from e
        pairs.append((src, dst))
    pairs.sort(key=lambda x: x[0])
    if not pairs:
        raise ValueError("Empty mapping")
    return pairs

def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))

def canonical_notify_target(value: str) -> str:
    """Return a notify target as its standard ``notify.<service>`` id.

    Accepts a bare service name ('mobile_app_x'), an already-qualified id
    ('notify.mobile_app_x'), or a stray 'notify.' with whitespace, and always
    yields the fully-qualified form. Empty/invalid input -> ''. Used by BOTH
    the config flow (validation + storage) and the controller so the stored,
    displayed, and called-with values can never disagree."""
    nt = (value or "").strip()
    if nt.startswith("notify."):
        nt = nt[len("notify."):].strip()
    return f"notify.{nt}" if nt else ""

def split_service_target(target: str) -> tuple[str, str]:
    """Split a ``domain.service`` target into (domain, service).

    A bare service name (no dot) is assumed to be a legacy ``notify`` service.
    Mirrors :func:`canonical_notify_target`, which qualifies stored targets."""
    if "." in target:
        domain, service = target.split(".", 1)
        return domain, service
    return "notify", target

def _fmt_num(x: float) -> str:
    """Render a map number without a trailing '.0' for whole values."""
    xi = int(round(x))
    return str(xi) if abs(x - xi) < 1e-9 else f"{x:g}"

def format_map_string(pairs: List[Tuple[float, float]]) -> str:
    """Serialize (src, dst) pairs back to the 'src:dst, src:dst' form."""
    return ", ".join(f"{_fmt_num(s)}:{_fmt_num(d)}" for s, d in pairs)

def upsert_map_point(
    pairs: List[Tuple[float, float]], src: float, dst: float
) -> List[Tuple[float, float]]:
    """Insert or replace a mapping point, keyed by src rounded to an integer.

    Any existing point at the same rounded src is replaced (so re-capturing at
    the same light level retunes rather than piling up duplicates); the
    destination is clamped to the 0-255 brightness scale. Returns a new sorted
    list; the input is not mutated."""
    key = round(src)
    dst = float(int(round(clamp(dst, 0, 255))))
    out = [(s, d) for (s, d) in pairs if round(s) != key]
    out.append((float(key), dst))
    out.sort(key=lambda x: x[0])
    return out

def interpolate_target(source_value: float, pairs: List[Tuple[float, float]]) -> float:
    """Piecewise-linear interpolation; source is NOT clamped; caller clamps destination."""
    if source_value <= pairs[0][0]:
        return pairs[0][1]
    if source_value >= pairs[-1][0]:
        return pairs[-1][1]
    for i in range(1, len(pairs)):
        sx0, ty0 = pairs[i-1]
        sx1, ty1 = pairs[i]
        if sx0 <= source_value <= sx1:
            if sx1 == sx0:
                return (ty0 + ty1) / 2.0
            r = (source_value - sx0) / (sx1 - sx0)
            return ty0 + r * (ty1 - ty0)
    return pairs[-1][1]
