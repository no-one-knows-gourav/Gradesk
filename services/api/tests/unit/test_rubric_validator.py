from bluescholar.ai.graphs.rubric_draft.graph import check_sum, route

Q = {"label": "Q1", "body": "", "max_marks": 5}


def _rubric(*marks):
    return {"criteria": [{"id": f"c{i}", "description": "x", "marks": m} for i, m in enumerate(marks, 1)]}


def test_valid_rubric_ok():
    out = check_sum({"question": Q, "rubric": _rubric(2, 3), "attempts": 1, "step": 0.5})
    assert out["status"] == "ok"


def test_wrong_sum_retries_then_fails():
    first = check_sum({"question": Q, "rubric": _rubric(2, 2), "attempts": 1, "step": 0.5})
    assert first["status"] == "retry" and "sum to 4" in first["feedback"]
    assert route({**first}) == "draft"
    assert check_sum({"question": Q, "rubric": _rubric(2, 2), "attempts": 2, "step": 0.5})["status"] == "failed"


def test_step_multiple_enforced():
    out = check_sum({"question": Q, "rubric": _rubric(2.25, 2.75), "attempts": 2, "step": 0.5})
    assert out["status"] == "failed" and "multiple" in out["feedback"]
