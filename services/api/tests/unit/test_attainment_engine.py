from decimal import Decimal as D

from bluescholar.domain.attainment import engine as e


def _inputs(method="threshold", absent_policy="exclude", indirect=None, marks=None):
    q1 = e.Question("q1", D(10), {"co1": D(1)})
    q2 = e.Question("q2", D(10), {"co1": D("0.5"), "co2": D("0.5")})
    exam = e.Exam("x1", "CIA1", "internal", D(1), D(20), [q1, q2])
    marks = marks or [
        e.Mark("x1", "s1", "q1", D(8)), e.Mark("x1", "s1", "q2", D(9)),
        e.Mark("x1", "s2", "q1", D(4)), e.Mark("x1", "s2", "q2", D(5)),
        e.Mark("x1", "s3", "q1", D(7)), e.Mark("x1", "s3", "q2", D(2)),
    ]
    return e.Inputs(e.Config(method=method, absent_policy=absent_policy), [exam], marks,
                    {"x1": {"s1", "s2", "s3"}}, {"x1": {"s4"}}, [("co1", "CO1"), ("co2", "CO2")],
                    [("po1", "PO1")], {("co1", "po1"): 3, ("co2", "po1"): 1}, indirect or {})


def test_levels():
    cut = (D(70), D(60), D(50))
    assert [e.level_for(D(x), cut) for x in (80, 70, 65, 50, 49.9)] == [3, 3, 2, 1, 0]


def test_threshold_method():
    r = e.compute(_inputs())
    co = {c.co_id: c for c in r.co}
    # co1 per student: s1 (8+4.5)/(10+5)=83%, s2 (4+2.5)/15=43%, s3 (7+1)/15=53% -> 1 of 3 >= 60% -> 33% -> level 0
    assert co["co1"].direct == 0
    # co2: s1 90%, s2 50%, s3 20% -> 33% -> level 0
    assert co["co2"].direct == 0
    assert co["co1"].below_target


def test_average_method_and_po():
    r = e.compute(_inputs(method="average"))
    co = {c.co_id: c for c in r.co}
    # co1 average (83.3 + 43.3 + 53.3) / 3 = 60.0% -> level 2 ; co2 (90 + 50 + 20) / 3 = 53.3% -> level 1
    assert co["co1"].direct == 2 and co["co2"].direct == 1
    [po] = r.po
    # PO1 = (3 * 2 + 1 * 1) / (3 + 1)
    assert po.value == D("1.75") and po.contributing_cos == 2


def test_indirect_blend():
    r = e.compute(_inputs(method="average", indirect={"co1": D(3)}))
    co1 = next(c for c in r.co if c.co_id == "co1")
    assert co1.final == D("0.8") * 2 + D("0.2") * 3


def test_absent_zero_policy_lowers_attainment():
    base = e.compute(_inputs(method="average"))
    zero = e.compute(_inputs(method="average", absent_policy="zero"))
    assert zero.co[0].per_exam["x1"]["students"] == 4
    assert D(zero.co[0].per_exam["x1"]["metric_pct"]) < D(base.co[0].per_exam["x1"]["metric_pct"])


def test_inputs_hash_is_order_independent():
    i = _inputs()
    assert e.inputs_hash(i.marks) == e.inputs_hash(list(reversed(i.marks)))
