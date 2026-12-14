"""Step 10 (output validation) and step 11 (confidence tiering), pure functions.

Tolerance = max(0.5, 10% of max). Suggested mark = mean of passes rounded to step.
High:   passes within tolerance, no flags, self_confidence >= 0.7
Medium: passes within 2x tolerance, or one non-blocking flag
Low:    larger gap, a blocking flag, or failed validation
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from bluescholar.ai.schemas import GradeSuggestion, Rubric
from bluescholar.ai.schemas.grade_suggestion import BLOCKING_FLAGS


def D(x: float | int | str | Decimal) -> Decimal:
    return x if isinstance(x, Decimal) else Decimal(str(x))


def round_step(value: Decimal, step: Decimal) -> Decimal:
    return ((value / step).quantize(Decimal(1), rounding=ROUND_HALF_UP) * step).quantize(Decimal("0.01"))


def tolerance(max_marks: Decimal) -> Decimal:
    return max(Decimal("0.5"), D(max_marks) * Decimal("0.1"))


@dataclass
class ValidatedPass:
    total: Decimal
    criteria: list[dict]
    flags: list[str]
    self_confidence: Decimal
    transcript: str
    reasoning: str


class InvalidOutput(ValueError):
    pass


def validate_pass(out: GradeSuggestion, rubric: Rubric, max_marks: Decimal) -> ValidatedPass:
    """Award <= criterion max, total equals the sum, round to step, clamp to [0, max]."""
    step = D(rubric.step or 0.5)
    by_id = {c.id: c for c in rubric.criteria}
    seen = set()
    criteria = []
    for a in out.criteria:
        if a.id not in by_id:
            raise InvalidOutput(f"unknown criterion {a.id}")
        if a.id in seen:
            raise InvalidOutput(f"criterion {a.id} awarded twice")
        seen.add(a.id)
        awarded = min(D(a.awarded), D(by_id[a.id].marks))
        criteria.append({"id": a.id, "awarded": str(round_step(awarded, step)), "max": str(by_id[a.id].marks),
                         "evidence": a.evidence})
    for cid in by_id.keys() - seen:  # missing criteria count as 0
        criteria.append({"id": cid, "awarded": "0", "max": str(by_id[cid].marks), "evidence": ""})
    deductions = sum((D(d.marks) for d in out.deductions), Decimal(0))
    computed = sum((D(a.awarded) for a in out.criteria), Decimal(0)) + deductions
    if abs(computed - D(out.total)) > Decimal("0.01"):
        raise InvalidOutput(f"total {out.total} does not equal the sum of awards {computed}")
    total = round_step(sum((D(c["awarded"]) for c in criteria), Decimal(0)) + deductions, step)
    total = min(max(total, Decimal(0)), D(max_marks))
    return ValidatedPass(total, criteria, list(dict.fromkeys(out.flags)), D(out.self_confidence),
                         out.transcript, out.reasoning)


@dataclass
class Verdict:
    suggested_total: Decimal | None
    suggested_criteria: list[dict] | None
    tier: str
    pass_gap: Decimal | None
    flags: list[str] = field(default_factory=list)


def combine(passes: list[ValidatedPass | None], max_marks: Decimal, step: Decimal) -> Verdict:
    """Combine one or two validated passes (None = failed validation twice)."""
    valid = [p for p in passes if p is not None]
    flags = sorted({f for p in valid for f in p.flags})
    if not valid or len(valid) < len(passes):
        mean = round_step(sum((p.total for p in valid), Decimal(0)) / len(valid), step) if valid else None
        return Verdict(mean, valid[0].criteria if valid else None, "low", None, flags)

    totals = [p.total for p in valid]
    gap = max(totals) - min(totals)
    mean = round_step(sum(totals, Decimal(0)) / len(totals), step)
    criteria = _mean_criteria(valid, step)
    tol = tolerance(D(max_marks))
    min_conf = min(p.self_confidence for p in valid)
    blocking = [f for f in flags if f in BLOCKING_FLAGS]
    non_blocking = [f for f in flags if f not in BLOCKING_FLAGS]

    if blocking or gap > 2 * tol:
        tier = "low"
    elif gap <= tol and not flags and min_conf >= Decimal("0.7"):
        tier = "high"
    elif gap <= 2 * tol or len(non_blocking) == 1:
        tier = "medium"
    else:
        tier = "low"
    return Verdict(mean, criteria, tier, gap, flags)


def _mean_criteria(passes: list[ValidatedPass], step: Decimal) -> list[dict]:
    ids = [c["id"] for c in passes[0].criteria]
    out = []
    for cid in sorted(ids):
        vals = [D(next(c["awarded"] for c in p.criteria if c["id"] == cid)) for p in passes]
        mx = next(c["max"] for c in passes[0].criteria if c["id"] == cid)
        out.append({"id": cid, "awarded": str(round_step(sum(vals, Decimal(0)) / len(vals), step)), "max": mx})
    return out
