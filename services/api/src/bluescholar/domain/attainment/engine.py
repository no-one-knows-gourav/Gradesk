"""Attainment engine (HLD module 6), pure functions over Decimal.

    p(s,c,e) = Σ_q w(q,c)·m(s,q) / Σ_q w(q,c)·M(q)      over leaves q tagged c that s attempted in e
    f(c,e)   = |{s ∈ S(c,e) : p(s,c,e) ≥ T}| / |S(c,e)|   (threshold method) -> level L(c,e) via cut-offs
    A(c)     = β · Σ_e α_e L(c,e) / Σ_e α_e + (1-β) · I(c)
    PO(j)    = Σ_c μ(c,j) A(c) / Σ_c μ(c,j)

Rules: unattempted choice-group questions leave numerator and denominator;
external exams with total marks only use total/max for every CO of the course;
results keep full precision (stored at 2 decimals). Reads final marks only.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

ZERO = Decimal(0)
HUNDRED = Decimal(100)


@dataclass
class Config:
    method: str = "threshold"                    # threshold | average
    target_pct: Decimal = Decimal(60)
    level_cutoffs: tuple[Decimal, Decimal, Decimal] = (Decimal(70), Decimal(60), Decimal(50))
    internal_weight: Decimal = Decimal(40)
    external_weight: Decimal = Decimal(60)
    direct_weight: Decimal = Decimal(80)
    absent_policy: str = "exclude"               # exclude | zero
    target_level: Decimal = Decimal(2)           # below this final value a CO needs an "action taken"


@dataclass
class Question:
    id: str
    max_marks: Decimal
    co_weights: dict[str, Decimal]               # co_id -> weight (sum to 1)


@dataclass
class Exam:
    id: str
    name: str
    kind: str                                    # internal | external
    weight: Decimal
    max_marks: Decimal
    questions: list[Question] = field(default_factory=list)
    total_only: bool = False                     # external exam imported as totals


@dataclass
class Mark:
    exam_id: str
    student_id: str
    question_id: str | None                      # None = total-only external mark
    marks: Decimal
    attempted: bool = True


@dataclass
class Inputs:
    config: Config
    exams: list[Exam]
    marks: list[Mark]
    participants: dict[str, set[str]]            # exam_id -> students who sat it (scripts not absent / have marks)
    absent: dict[str, set[str]]                  # exam_id -> enrolled students marked absent / without marks
    course_outcomes: list[tuple[str, str]]       # (co_id, code)
    outcomes: list[tuple[str, str]]              # (outcome_id, code)
    matrix: dict[tuple[str, str], int]           # (co_id, outcome_id) -> strength 1..3
    indirect: dict[str, Decimal] = field(default_factory=dict)


@dataclass
class CoResult:
    co_id: str
    per_exam: dict[str, dict]
    direct: Decimal
    indirect: Decimal | None
    final: Decimal
    below_target: bool


@dataclass
class PoResult:
    outcome_id: str
    value: Decimal
    contributing_cos: int


@dataclass
class Result:
    co: list[CoResult]
    po: list[PoResult]
    detail: dict
    inputs_hash: bytes


def level_for(pct: Decimal, cutoffs: tuple[Decimal, Decimal, Decimal]) -> int:
    l3, l2, l1 = cutoffs
    if pct >= l3:
        return 3
    if pct >= l2:
        return 2
    if pct >= l1:
        return 1
    return 0


def inputs_hash(marks: list[Mark]) -> bytes:
    lines = sorted(f"{m.exam_id}|{m.student_id}|{m.question_id or '*'}|{m.marks:.2f}|{int(m.attempted)}"
                   for m in marks)
    return hashlib.sha256("\n".join(lines).encode()).digest()


def student_co_percentages(exam: Exam, marks: list[Mark], co_ids: list[str]) -> dict[str, dict[str, Decimal]]:
    """{co_id: {student_id: p}} for one exam (p as a fraction 0..1)."""
    out: dict[str, dict[str, Decimal]] = defaultdict(dict)
    if exam.total_only:
        for m in marks:
            if m.question_id is None and exam.max_marks > 0:
                p = m.marks / exam.max_marks
                for c in co_ids:
                    out[c][m.student_id] = p
        return out

    by_q = {q.id: q for q in exam.questions}
    num: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
    den: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
    for m in marks:
        q = by_q.get(m.question_id or "")
        if q is None or not m.attempted:
            continue                              # unattempted choice question: out of both sums
        for c, w in q.co_weights.items():
            num[(c, m.student_id)] += w * m.marks
            den[(c, m.student_id)] += w * q.max_marks
    for (c, s), d in den.items():
        if d > 0:
            out[c][s] = num[(c, s)] / d
    return out


def compute(inp: Inputs) -> Result:
    cfg = inp.config
    co_ids = [c for c, _ in inp.course_outcomes]
    target = cfg.target_pct / HUNDRED
    marks_by_exam: dict[str, list[Mark]] = defaultdict(list)
    for m in inp.marks:
        marks_by_exam[m.exam_id].append(m)

    # α_e: internal exams share internal_weight by exam.weight; externals share external_weight.
    kinds = {e.kind for e in inp.exams}
    alpha: dict[str, Decimal] = {}
    for kind, share in (("internal", cfg.internal_weight), ("external", cfg.external_weight)):
        exams = [e for e in inp.exams if e.kind == kind]
        tot = sum((e.weight for e in exams), ZERO)
        for e in exams:
            alpha[e.id] = (share if len(kinds) > 1 else HUNDRED) * (e.weight / tot if tot else Decimal(1) / len(exams))

    levels: dict[str, dict[str, int]] = defaultdict(dict)       # co -> exam -> level
    per_exam: dict[str, dict[str, dict]] = defaultdict(dict)
    detail: dict[str, dict] = {}
    for e in inp.exams:
        pcts = student_co_percentages(e, marks_by_exam[e.id], co_ids)
        detail[e.id] = {c: {s: str(p) for s, p in sp.items()} for c, sp in pcts.items()}
        for c in co_ids:
            sp = dict(pcts.get(c, {}))
            if not sp:
                continue                                         # CO not assessed in this exam
            if cfg.absent_policy == "zero":
                for s in inp.absent.get(e.id, set()):
                    sp.setdefault(s, ZERO)
            n = len(sp)
            if cfg.method == "average":
                metric = sum(sp.values(), ZERO) / n * HUNDRED
            else:
                metric = Decimal(sum(1 for p in sp.values() if p >= target)) / n * HUNDRED
            lvl = level_for(metric, cfg.level_cutoffs)
            levels[c][e.id] = lvl
            per_exam[c][e.id] = {"exam": e.name, "students": n, "metric_pct": str(metric.quantize(Decimal("0.01"))),
                                 "level": lvl}

    beta = cfg.direct_weight / HUNDRED
    co_results: list[CoResult] = []
    finals: dict[str, Decimal] = {}
    for c in co_ids:
        if not levels.get(c):
            continue
        a_sum = sum((alpha[e] for e in levels[c]), ZERO)
        direct = sum((alpha[e] * levels[c][e] for e in levels[c]), ZERO) / a_sum if a_sum else ZERO
        ind = inp.indirect.get(c)
        final = beta * direct + (1 - beta) * ind if ind is not None else direct
        finals[c] = final
        co_results.append(CoResult(c, per_exam[c], direct, ind, final, final < cfg.target_level))

    po_results: list[PoResult] = []
    for o, _code in inp.outcomes:
        pairs = [(Decimal(inp.matrix[(c, o)]), finals[c]) for c in finals if (c, o) in inp.matrix]
        if not pairs:
            continue
        mu = sum((m for m, _ in pairs), ZERO)
        po_results.append(PoResult(o, sum((m * a for m, a in pairs), ZERO) / mu, len(pairs)))

    return Result(co_results, po_results, {"p_by_exam": detail, "alpha": {k: str(v) for k, v in alpha.items()}},
                  inputs_hash(inp.marks))
