"""The rubric of the detect judge, read from ``rubric.yaml``, and the arithmetic that turns the
judge's levels into the score, the band and whether the finding passes."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

RUBRIC_FILE = Path(__file__).with_name("rubric.yaml")
MAX_LEVEL = 4


@dataclass(frozen=True)
class Dimension:
    name: str
    weight: float
    question: str
    levels: dict[int, str]


@dataclass(frozen=True)
class Score:
    score: float
    points: dict[str, float]
    band: str
    passed: bool
    unmet: list[str]


@dataclass(frozen=True)
class Rubric:
    dimensions: list[Dimension]
    min_score: float
    require: dict[str, int]
    bands: list[tuple[float, str]]
    sha256: str
    """``sha256:`` and the hex digest of the rubric file, so results from different rubrics are told apart."""

    def render(self) -> str:
        """The rubric as the judge's prompt shows it."""
        out = [
            f"Rate each dimension with one level from 0 to {MAX_LEVEL}. The evaluator computes the score as the "
            f"sum of weight x level / {MAX_LEVEL} (0-100) and decides whether the finding passes; you only give "
            "the levels.",
        ]
        for d in self.dimensions:
            out += ["", f"### {d.name} (weight {d.weight:g})", "", d.question, ""]
            out += [f"- **{k}**: {d.levels[k]}" for k in sorted(d.levels)]
        return "\n".join(out)

    def score(self, levels: dict[str, int]) -> Score:
        points = {d.name: d.weight * levels[d.name] / MAX_LEVEL for d in self.dimensions}
        total = round(sum(points.values()), 2)
        unmet = [f"{name} < {level}" for name, level in self.require.items() if levels[name] < level]
        if total < self.min_score:
            unmet.insert(0, f"score < {self.min_score:g}")
        band = next((label for low, label in self.bands if total >= low), self.bands[-1][1])
        return Score(total, {k: round(v, 2) for k, v in points.items()}, band, not unmet, unmet)


def load_rubric(path: Path = RUBRIC_FILE) -> Rubric:
    """Read and check a rubric file.

    Raises:
        ValueError: If the weights do not sum to 100, a dimension does not define every level, or the
            pass rule names a dimension the rubric does not have.
    """
    raw = path.read_bytes()
    data: dict[str, Any] = yaml.safe_load(raw)
    dims = [
        Dimension(
            name=str(d["name"]),
            weight=float(d["weight"]),
            question=" ".join(str(d.get("question", "")).split()),
            levels={int(k): " ".join(str(v).split()) for k, v in d["levels"].items()},
        )
        for d in data["dimensions"]
    ]
    names = [d.name for d in dims]
    problems: list[str] = []
    if len(set(names)) != len(names):
        problems.append("duplicate dimension names")
    if abs(sum(d.weight for d in dims) - 100) > 1e-6:
        problems.append(f"weights sum to {sum(d.weight for d in dims):g}, not 100")
    problems += [
        f"{d.name}: levels must be exactly 0..{MAX_LEVEL}"
        for d in dims
        if sorted(d.levels) != list(range(MAX_LEVEL + 1))
    ]
    rule = data.get("pass") or {}
    require = {str(k): int(v) for k, v in (rule.get("require") or {}).items()}
    problems += [f"pass.require names unknown dimension {k!r}" for k in require if k not in names]
    bands = sorted(
        ((float(b["min"]), str(b["label"])) for b in data.get("bands") or [{"min": 0, "label": "miss"}]), reverse=True
    )
    if problems:
        raise ValueError(f"{path}: " + "; ".join(problems))
    return Rubric(dims, float(rule.get("min_score", 60)), require, bands, "sha256:" + hashlib.sha256(raw).hexdigest())
