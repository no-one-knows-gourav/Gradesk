"""API-level access rules against a seeded database (BS_INTEGRATION=1)."""

from tests.conftest import OFFERING_A, as_


async def test_me(client):
    r = await client.get("/v1/me", headers=as_("faculty"))
    assert r.status_code == 200 and r.json()["roles"] == ["faculty"]


async def test_other_college_sees_nothing(client):
    r = await client.get(f"/v1/offerings/{OFFERING_A}/exams", headers=as_("admin_b"))
    assert r.status_code == 200 and r.json() == []
    r = await client.get("/v1/offerings", headers=as_("admin_b"))
    assert all(o["id"] != OFFERING_A for o in r.json())


async def test_unassigned_faculty_cannot_create_exam(client):
    r = await client.post(f"/v1/offerings/{OFFERING_A}/exams", headers=as_("unassigned"),
                          json={"name": "should fail", "max_marks": 10})
    assert r.status_code in (403, 404, 422)


async def test_exam_cell_cannot_open_review_or_settings(client):
    exams = (await client.get(f"/v1/offerings/{OFFERING_A}/exams", headers=as_("faculty"))).json()
    if exams:
        r = await client.get(f"/v1/exams/{exams[0]['id']}/review", headers=as_("examcell"))
        assert r.status_code == 403
    assert (await client.get("/v1/settings/llm", headers=as_("examcell"))).status_code == 403


async def test_faculty_cannot_lock(client):
    r = await client.post(f"/v1/offerings/{OFFERING_A}/exams", headers=as_("faculty"),
                          json={"name": "lock-test", "max_marks": 5})
    if r.status_code == 409:   # left over from an earlier run
        return
    eid = r.json()["id"]
    assert (await client.post(f"/v1/exams/{eid}:lock", headers=as_("faculty"))).status_code == 403


async def test_api_key_is_never_returned(client):
    r = await client.get("/v1/settings/llm", headers=as_("admin"))
    assert r.status_code == 200
    assert all("key_ciphertext" not in c and "wrapped_dek" not in c for c in r.json())
