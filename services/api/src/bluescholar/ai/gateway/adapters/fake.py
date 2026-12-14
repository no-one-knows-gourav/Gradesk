"""Deterministic offline provider (LLM_FAKE=true): lets the CLI demo, tests and
local development run every AI step without a key or network. Never used in prod.

Outputs are derived from the prompt and a hash of the images, so both grading
passes over the same answer agree (High tier) unless the answer image differs.
"""

from __future__ import annotations

import hashlib
import re

from bluescholar.ai.gateway.adapters.base import ProviderRequest, ProviderResponse


def _h(*parts: bytes | str) -> int:
    m = hashlib.sha256()
    for p in parts:
        m.update(p if isinstance(p, bytes) else p.encode())
    return int.from_bytes(m.digest()[:8], "big")


class FakeAdapter:
    async def complete(self, req: ProviderRequest) -> ProviderResponse:
        name = req.schema.__name__
        out = getattr(self, f"_{name}")(req)
        return ProviderResponse(out, input_tokens=len(req.system + req.user) // 4 + 800 * len(req.images),
                                output_tokens=120)

    # ------------------------------------------------------------ grading_pass
    def _GradeSuggestion(self, req: ProviderRequest) -> dict:
        step = float(m.group(1)) if (m := re.search(r"steps of (\d+(?:\.\d+)?)", req.system)) else 0.5
        crits = re.findall(r"- \[(\w+)\] .*? — max (\d+(?:\.\d+)?)", req.user)
        if not req.images:
            return {"transcript": "", "criteria": [{"id": c, "awarded": 0, "evidence": ""} for c, _ in crits],
                    "total": 0, "reasoning": "No answer on the page.", "flags": ["blank"], "self_confidence": 0.9}
        img_hash = hashlib.sha256(b"".join(i.data for i in req.images)).hexdigest()
        awards = []
        for cid, mx in crits:
            frac = [1.0, 1.0, 0.75, 0.5, 0.5, 0.0][_h(img_hash, cid) % 6]
            awarded = round(float(mx) * frac / step) * step
            awards.append({"id": cid, "awarded": awarded, "evidence": f"fake evidence for {cid}"})
        total = round(sum(a["awarded"] for a in awards), 2)
        return {"transcript": "(offline provider: no handwriting read)", "criteria": awards, "deductions": [],
                "total": total, "reasoning": "Deterministic offline grade.", "flags": [],
                "self_confidence": 0.85}

    # ------------------------------------------------------------ rubric_draft
    def _Rubric(self, req: ProviderRequest) -> dict:
        mx = float(m.group(1)) if (m := re.search(r"\((\d+(?:\.\d+)?) marks\)", req.user)) else 2.0
        step = 0.5
        first = max(step, round(mx / 2 / step) * step) if mx > step else mx
        criteria = [{"id": "c1", "description": "States the key idea correctly", "marks": first,
                     "partial": f"{step} for a partly correct statement"}]
        if mx - first > 0:
            criteria.append({"id": "c2", "description": "Applies it with correct working", "marks": mx - first,
                             "partial": "half for correct setup only"})
        return {"model_answer": "", "criteria": criteria, "deductions": [], "step": step}

    # ------------------------------------------------------------ paper_extract
    def _QuestionTree(self, req: ProviderRequest) -> dict:
        qs = []
        for label, body, marks in re.findall(r"^\s*(Q?\d+[a-z]?(?:\([ivx]+\))?)[.)]?\s+(.+?)\s*\[(\d+(?:\.\d+)?)\]\s*$",
                                             req.user, flags=re.M):
            qs.append({"label": label if label.startswith("Q") else f"Q{label}", "body": body,
                       "max_marks": float(marks)})
        if not qs:
            qs = [{"label": "Q1", "body": "Question extracted offline", "max_marks": 5.0}]
        return {"questions": qs, "choice_groups": []}

    # ------------------------------------------------------------ mapping_suggest
    def _MappingSuggestion(self, req: ProviderRequest) -> dict:
        sheets = []
        for name, headers in re.findall(r'Sheet "(.+?)", header row \d+: (.*)', req.user):
            cols = [c.strip() for c in headers.split("|")]
            low = [c.lower() for c in cols]
            if any(re.fullmatch(r"po\d+", c) for c in low):
                role = "matrix"
            elif "roll_no" in low or "roll no" in low:
                role = "roster"
            elif any("co" == c or "co code" in c for c in low):
                role = "cos"
            elif "statement" in low:
                role = "outcomes"
            elif "semester" in low:
                role = "courses"
            else:
                role = "ignore"
            sheets.append({"sheet": name, "role": role, "columns": {c.lower().replace(" ", "_"): c for c in cols}})
        return {"sheets": sheets}

    # ------------------------------------------------------------ page_classify
    def _PageClass(self, req: ProviderRequest) -> dict:
        return {"question_label": None, "is_continuation": True, "confidence": 0.5}
