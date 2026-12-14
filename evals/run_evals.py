"""Grading eval: run the grading prompt + validator + tiering over a fixed set of
answers with known faculty marks, and report agreement. Run on every prompt or
model change (AI workflow tech.md -> "Evals").

    python evals/run_evals.py --dataset evals/datasets/sample.jsonl            # offline fake provider
    python evals/run_evals.py --provider google --model gemini-2.5-flash \
        --api-key-env GEMINI_DEV_API_KEY --dataset evals/datasets/sample.jsonl  # synthetic data only

Each JSONL line: {"id", "question": {"label", "body", "max_marks"}, "rubric": {...},
"answer_text" | "image_paths": [...], "faculty_marks": n}. `answer_text` is drawn
onto a page image so a synthetic set needs no scans. Never put real student
scripts or names in a dataset that is sent to a free-tier key.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "api" / "src"))

from bluescholar.ai.gateway.adapters.base import ImageInput, ProviderRequest  # noqa: E402
from bluescholar.ai import tracing  # noqa: E402
from bluescholar.ai.prompts.registry import render  # noqa: E402
from bluescholar.ai.schemas import GradeSuggestion, Rubric  # noqa: E402
from bluescholar.domain.review.tiering import InvalidOutput, combine, tolerance, validate_pass  # noqa: E402


PROVIDER = "fake"


def text_image(text: str) -> bytes:
    import fitz

    doc = fitz.open()
    page = doc.new_page(width=595, height=420)
    page.insert_textbox(fitz.Rect(30, 30, 565, 400), text or " ", fontsize=14)
    return page.get_pixmap(dpi=110).tobytes("png")


async def grade(adapter, model: str, item: dict, pass_no: int):  # noqa: ANN001, ANN201
    rubric = Rubric.model_validate(item["rubric"])
    criteria = list(rubric.criteria) if pass_no == 1 else list(reversed(rubric.criteria))
    images = ([ImageInput(Path(p).read_bytes(), "image/png") for p in item["image_paths"]] if item.get("image_paths")
              else [ImageInput(text_image(item.get("answer_text", "")), "image/png")])
    prompt = render("grading_pass", question=item["question"], graded_label=None, criteria=criteria,
                    deductions=rubric.deductions, model_answer=rubric.model_answer, anchors=[], step=rubric.step,
                    n_images=len(images))
    for _ in range(2):
        resp = await tracing.traced_llm_call(
            adapter, ProviderRequest(model, prompt.system, prompt.user, GradeSuggestion, images),
            provider=PROVIDER, purpose="eval_grading_pass", prompt_version=prompt.version_id,
            metadata={"eval_item": item["id"], "pass_no": pass_no})
        out = resp.output if isinstance(resp.output, dict) else json.loads(resp.output)
        try:
            return validate_pass(GradeSuggestion.model_validate(out), rubric, Decimal(str(item["question"]["max_marks"])))
        except (InvalidOutput, ValueError):
            continue
    return None


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default=str(Path(__file__).parent / "datasets" / "sample.jsonl"))
    ap.add_argument("--provider", default="fake")
    ap.add_argument("--model", default="fake")
    ap.add_argument("--api-key-env", default="")
    ap.add_argument("--min-within-tol", type=float, default=0.0, help="fail (exit 1) below this share")
    args = ap.parse_args()

    global PROVIDER
    PROVIDER = args.provider
    if args.provider == "fake":
        os.environ["LLM_FAKE"] = "true"
    from bluescholar.config import reset_settings
    from bluescholar.ai.gateway.keys import make_adapter

    reset_settings()
    adapter = make_adapter(args.provider, os.environ.get(args.api_key_env, "") if args.api_key_env else "")
    items = [json.loads(line) for line in Path(args.dataset).read_text().splitlines() if line.strip()]
    rows = []
    for item in items:
        mx = Decimal(str(item["question"]["max_marks"]))
        passes = await asyncio.gather(grade(adapter, args.model, item, 1), grade(adapter, args.model, item, 2))
        v = combine(list(passes), mx, Decimal(str(item["rubric"].get("step", 0.5))))
        fac = Decimal(str(item["faculty_marks"]))
        err = abs((v.suggested_total if v.suggested_total is not None else Decimal(0)) - fac)
        rows.append({"id": item["id"], "ai": v.suggested_total, "faculty": fac, "tier": v.tier,
                     "err": err, "within": err <= tolerance(mx)})
        print(f"{item['id']:>12}  ai={v.suggested_total!s:>5}  faculty={fac!s:>5}  tier={v.tier:<6}  err={err}")

    n = len(rows)
    within = sum(r["within"] for r in rows) / n
    high = [r for r in rows if r["tier"] == "high"]
    print(f"\n{n} answers  MAE={statistics.mean(float(r['err']) for r in rows):.2f}  within tolerance={within:.0%}  "
          f"high-tier={len(high)}  high-tier agreement={(sum(r['within'] for r in high) / len(high)) if high else 0:.0%}")
    return 0 if within >= args.min_within_tol else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
