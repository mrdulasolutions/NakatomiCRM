"""Pipeline update and delete: REST routes, deal guards, audit."""

from __future__ import annotations

import uuid

from sqlalchemy import select

from app.db import SessionLocal
from app.models import ApiKey, Deal, MemberRole, Membership, Pipeline, Stage, User, Workspace
from app.security import generate_api_key, hash_password


def _headers(client, workspace, *, role: str) -> dict:
    r = client.post(
        "/workspace/api-keys",
        headers=workspace["headers"],
        json={"name": f"{role}-key", "role": role},
    )
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['key']}"}


def _other_workspace() -> dict:
    db = SessionLocal()
    try:
        user = User(
            email=f"other-{uuid.uuid4().hex[:8]}@example.com",
            password_hash=hash_password("testtest1234"),
            display_name="Other",
        )
        ws = Workspace(name="Other", slug=f"other-{uuid.uuid4().hex[:6]}")
        db.add_all([user, ws])
        db.flush()
        db.add(Membership(workspace_id=ws.id, user_id=user.id, role=MemberRole.owner))
        full, prefix, digest = generate_api_key()
        db.add(
            ApiKey(
                workspace_id=ws.id,
                user_id=user.id,
                name="other",
                prefix=prefix,
                key_hash=digest,
                role=MemberRole.owner,
                scopes=["*"],
            )
        )
        db.commit()
        return {"headers": {"Authorization": f"Bearer {full}"}, "workspace_id": ws.id}
    finally:
        db.close()


def _pipeline(client, headers, *, name="Sales", slug="sales", default=True, stages=None):
    if stages is None:
        stages = [
            {"name": "Lead", "slug": "lead", "position": 0, "probability": 10},
            {"name": "Qualified", "slug": "qualified", "position": 1, "probability": 40},
            {"name": "Won", "slug": "won", "position": 2, "probability": 100, "is_won": True},
        ]
    r = client.post(
        "/pipelines",
        headers=headers,
        json={"name": name, "slug": slug, "is_default": default, "stages": stages},
    )
    assert r.status_code == 201, r.text
    return r.json()


def _deal(client, headers, pipeline, *, name="Acme", stage_slug="lead"):
    stage = next(s for s in pipeline["stages"] if s["slug"] == stage_slug)
    r = client.post(
        "/deals",
        headers=headers,
        json={"name": name, "pipeline_id": pipeline["id"], "stage_id": stage["id"], "amount": 100},
    )
    assert r.status_code == 201, r.text
    return r.json()


def _stage_rows(pipeline_id: str) -> list[Stage]:
    db = SessionLocal()
    try:
        return list(db.scalars(select(Stage).where(Stage.pipeline_id == pipeline_id)).all())
    finally:
        db.close()


def test_delete_empty_pipeline_removes_stages_and_writes_audit(client, workspace):
    h = workspace["headers"]
    pipe = _pipeline(client, h)
    r = client.delete(f"/pipelines/{pipe['id']}", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["mode"] == "hard"
    assert body["was_default"] is True
    assert body["stages_removed"] == 3
    assert body["stages_retained"] == 0
    assert client.get(f"/pipelines/{pipe['id']}", headers=h).status_code == 404
    assert _stage_rows(pipe["id"]) == []

    audit = client.get(
        "/audit",
        headers=h,
        params={"action": "pipeline.deleted", "entity_type": "pipeline", "entity_id": pipe["id"]},
    )
    assert audit.status_code == 200, audit.text
    assert audit.json()["items"][0]["payload"]["mode"] == "hard"
    timeline = client.get(f"/timeline/pipeline/{pipe['id']}", headers=h)
    assert timeline.status_code == 200, timeline.text
    assert any(e["event_type"] == "pipeline.deleted" for e in timeline.json()["items"])


def test_delete_refuses_when_deals_remain(client, workspace):
    h = workspace["headers"]
    pipe = _pipeline(client, h)
    deal = _deal(client, h, pipe)
    r = client.delete(f"/pipelines/{pipe['id']}", headers=h)
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert "refusing to delete" in detail
    assert "reassign_pipeline_id" in detail
    assert "force=true" in detail
    assert deal["id"] in detail
    assert client.get(f"/pipelines/{pipe['id']}", headers=h).status_code == 200


def test_delete_refuses_when_only_soft_deleted_deals_remain(client, workspace):
    h = workspace["headers"]
    pipe = _pipeline(client, h)
    deal = _deal(client, h, pipe)
    assert client.delete(f"/deals/{deal['id']}", headers=h).status_code == 200
    r = client.delete(f"/pipelines/{pipe['id']}", headers=h)
    assert r.status_code == 409, r.text
    assert "already soft-deleted" in r.json()["detail"]


def test_reassign_moves_active_and_soft_deleted_deals_then_hard_deletes(client, workspace):
    h = workspace["headers"]
    source = _pipeline(client, h, name="Sales", slug="sales", default=True)
    target = _pipeline(
        client,
        h,
        name="Renewals",
        slug="renewals",
        default=False,
        stages=[{"name": "Open", "slug": "open", "position": 0, "probability": 20}],
    )
    active = _deal(client, h, source, name="Active")
    soft = _deal(client, h, source, name="Soft", stage_slug="qualified")
    assert client.delete(f"/deals/{soft['id']}", headers=h).status_code == 200

    r = client.delete(
        f"/pipelines/{source['id']}",
        headers=h,
        params={"reassign_pipeline_id": target["id"], "reassign_stage_id": target["stages"][0]["id"]},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "hard"
    assert body["deals_reassigned"] == 2
    assert body["reassign_stage_id"] == target["stages"][0]["id"]
    assert client.get(f"/pipelines/{source['id']}", headers=h).status_code == 404
    assert _stage_rows(source["id"]) == []

    moved = client.get(f"/deals/{active['id']}", headers=h).json()
    assert moved["pipeline_id"] == target["id"]
    assert moved["stage_id"] == target["stages"][0]["id"]
    events = client.get(f"/timeline/deal/{active['id']}", headers=h).json()["items"]
    assert any(e["event_type"] == "deal.stage_changed" for e in events)

    db = SessionLocal()
    try:
        soft_row = db.get(Deal, soft["id"])
        assert soft_row is not None
        assert soft_row.deleted_at is not None
        assert soft_row.pipeline_id == target["id"]
        assert soft_row.stage_id == target["stages"][0]["id"]
    finally:
        db.close()


def test_force_soft_deletes_deals_and_pipeline_and_keeps_stages(client, workspace):
    h = workspace["headers"]
    pipe = _pipeline(client, h, name="Sales", slug="sales", default=True)
    other = _pipeline(
        client,
        h,
        name="Other",
        slug="other",
        default=False,
        stages=[{"name": "Open", "slug": "open", "position": 0}],
    )
    deal = _deal(client, h, pipe)
    r = client.delete(f"/pipelines/{pipe['id']}", headers=h, params={"force": "true"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "soft"
    assert body["deals_soft_deleted"] == 1
    assert body["stages_removed"] == 0
    assert body["stages_retained"] == 3
    assert body["was_default"] is True
    assert client.get(f"/pipelines/{pipe['id']}", headers=h).status_code == 404
    listed = client.get("/pipelines", headers=h).json()
    assert [p["id"] for p in listed] == [other["id"]]
    assert _stage_rows(pipe["id"])
    assert all(s.deleted_at is None for s in _stage_rows(pipe["id"]))

    db = SessionLocal()
    try:
        row = db.get(Pipeline, pipe["id"])
        assert row is not None and row.deleted_at is not None
        assert row.is_default is False
        deal_row = db.get(Deal, deal["id"])
        assert deal_row is not None and deal_row.deleted_at is not None
        assert deal_row.pipeline_id == pipe["id"]
    finally:
        db.close()

    # New deals must not land on the hidden pipeline.
    created = client.post("/deals", headers=h, json={"name": "Next", "amount": 5})
    assert created.status_code == 201, created.text
    assert created.json()["pipeline_id"] == other["id"]

    # The slug stays reserved, including against a rename.
    conflict = client.patch(f"/pipelines/{other['id']}", headers=h, json={"slug": "sales"})
    assert conflict.status_code == 409, conflict.text
    assert "soft-deleted" in conflict.json()["detail"]

    events = client.get(f"/timeline/deal/{deal['id']}", headers=h).json()["items"]
    deleted = next(e for e in events if e["event_type"] == "deal.deleted")
    assert deleted["payload"]["hard"] is False
    assert deleted["payload"]["force"] is True


def test_force_and_reassign_together_rejected(client, workspace):
    h = workspace["headers"]
    pipe = _pipeline(client, h)
    other = _pipeline(client, h, name="Other", slug="other", default=False)
    r = client.delete(
        f"/pipelines/{pipe['id']}",
        headers=h,
        params={
            "force": "true",
            "reassign_pipeline_id": other["id"],
            "reassign_stage_id": other["stages"][0]["id"],
        },
    )
    assert r.status_code == 422, r.text
    assert "not both" in r.json()["detail"]


def test_reassign_target_must_be_same_workspace(client, workspace):
    h = workspace["headers"]
    pipe = _pipeline(client, h)
    _deal(client, h, pipe)
    other = _other_workspace()
    foreign = _pipeline(client, other["headers"], name="Foreign", slug="foreign", default=True)
    r = client.delete(
        f"/pipelines/{pipe['id']}",
        headers=h,
        params={
            "reassign_pipeline_id": foreign["id"],
            "reassign_stage_id": foreign["stages"][0]["id"],
        },
    )
    assert r.status_code == 422, r.text
    hidden = client.delete(f"/pipelines/{pipe['id']}", headers=other["headers"])
    assert hidden.status_code == 404
    assert client.get(f"/pipelines/{pipe['id']}", headers=h).status_code == 200


def test_member_can_update_but_not_delete(client, workspace):
    h = workspace["headers"]
    pipe = _pipeline(client, h, default=False)
    member = _headers(client, workspace, role="member")
    renamed = client.patch(f"/pipelines/{pipe['id']}", headers=member, json={"name": "Renamed"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Renamed"
    denied = client.delete(f"/pipelines/{pipe['id']}", headers=member)
    assert denied.status_code == 403
    assert "owner" in denied.json()["detail"]


def test_update_renames_slug_reorders_and_swaps_stage_slugs(client, workspace):
    h = workspace["headers"]
    pipe = _pipeline(client, h, default=False)
    lead = next(s for s in pipe["stages"] if s["slug"] == "lead")
    qualified = next(s for s in pipe["stages"] if s["slug"] == "qualified")
    won = next(s for s in pipe["stages"] if s["slug"] == "won")
    r = client.patch(
        f"/pipelines/{pipe['id']}",
        headers=h,
        json={
            "name": "Enterprise",
            "slug": "enterprise",
            "stages": [
                {
                    "id": won["id"],
                    "name": "Won",
                    "slug": "won",
                    "position": 2,
                    "probability": 100,
                    "is_won": True,
                },
                {"id": lead["id"], "name": "Lead", "slug": "qualified", "position": 1},
                {
                    "id": qualified["id"],
                    "name": "Qualified",
                    "slug": "lead",
                    "position": 0,
                    "probability": 40,
                },
            ],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "Enterprise"
    assert body["slug"] == "enterprise"
    by_id = {s["id"]: s for s in body["stages"]}
    assert by_id[lead["id"]]["slug"] == "qualified"
    assert by_id[qualified["id"]]["slug"] == "lead"
    assert by_id[qualified["id"]]["position"] == 0
    assert by_id[lead["id"]]["probability"] == 10  # omitted field kept
    timeline = client.get(f"/timeline/pipeline/{pipe['id']}", headers=h).json()["items"]
    updated = next(e for e in timeline if e["event_type"] == "pipeline.updated")
    assert updated["payload"]["changes"]["slug"]["to"] == "enterprise"


def test_duplicate_slug_rejected(client, workspace):
    h = workspace["headers"]
    _pipeline(client, h, name="Sales", slug="sales", default=True)
    other = _pipeline(client, h, name="Other", slug="other", default=False)
    r = client.patch(f"/pipelines/{other['id']}", headers=h, json={"slug": "sales"})
    assert r.status_code == 409, r.text
    assert "already exists" in r.json()["detail"]


def test_removing_stage_with_deals_requires_reassignment(client, workspace):
    h = workspace["headers"]
    pipe = _pipeline(client, h, default=False)
    deal = _deal(client, h, pipe, stage_slug="lead")
    qualified = next(s for s in pipe["stages"] if s["slug"] == "qualified")
    won = next(s for s in pipe["stages"] if s["slug"] == "won")
    blocked = client.patch(
        f"/pipelines/{pipe['id']}",
        headers=h,
        json={
            "stages": [
                {"id": qualified["id"], "position": 0},
                {"id": won["id"], "position": 1},
            ]
        },
    )
    assert blocked.status_code == 409, blocked.text
    assert "stage_reassignments" in blocked.json()["detail"]
    assert client.get(f"/deals/{deal['id']}", headers=h).json()["stage_id"] == next(
        s["id"] for s in pipe["stages"] if s["slug"] == "lead"
    )

    moved = client.patch(
        f"/pipelines/{pipe['id']}",
        headers=h,
        json={
            "stages": [
                {"id": qualified["id"], "position": 0},
                {"name": "Proposal", "slug": "proposal", "position": 1, "probability": 60},
                {"id": won["id"], "position": 2},
            ],
            "stage_reassignments": [{"from_stage_slug": "lead", "to_stage_slug": "proposal"}],
        },
    )
    assert moved.status_code == 200, moved.text
    slugs = {s["slug"] for s in moved.json()["stages"]}
    assert "lead" not in slugs
    assert "proposal" in slugs
    proposal = next(s for s in moved.json()["stages"] if s["slug"] == "proposal")
    assert client.get(f"/deals/{deal['id']}", headers=h).json()["stage_id"] == proposal["id"]


def test_unknown_stage_field_rejected(client, workspace):
    h = workspace["headers"]
    pipe = _pipeline(client, h, default=False)
    r = client.patch(
        f"/pipelines/{pipe['id']}",
        headers=h,
        json={"stages": [{"id": pipe["stages"][0]["id"], "color": "red"}]},
    )
    assert r.status_code == 422, r.text
