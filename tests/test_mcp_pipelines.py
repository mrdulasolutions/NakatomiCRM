"""MCP delete_pipeline and update_pipeline follow the REST rules."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.mcp_server import delete_pipeline, list_pipelines, update_pipeline


class _FakeCtx:
    def __init__(self, api_key: str) -> None:
        request = SimpleNamespace(headers={"authorization": f"Bearer {api_key}"})
        self.request_context = SimpleNamespace(request=request)


def _pipeline(client, headers, *, slug="sales", default=True):
    r = client.post(
        "/pipelines",
        headers=headers,
        json={
            "name": slug.title(),
            "slug": slug,
            "is_default": default,
            "stages": [
                {"name": "Lead", "slug": "lead", "position": 0},
                {"name": "Won", "slug": "won", "position": 1, "is_won": True},
            ],
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def _deal(client, headers, pipeline):
    r = client.post(
        "/deals",
        headers=headers,
        json={
            "name": "Deal",
            "pipeline_id": pipeline["id"],
            "stage_id": pipeline["stages"][0]["id"],
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_mcp_delete_refuses_then_force_and_reassign(client, workspace):
    ctx = _FakeCtx(workspace["api_key"])
    h = workspace["headers"]
    source = _pipeline(client, h, slug="sales", default=True)
    target = _pipeline(client, h, slug="renewals", default=False)
    deal = _deal(client, h, source)

    with pytest.raises(RuntimeError, match="refusing to delete"):
        delete_pipeline(ctx, pipeline_id=source["id"])

    forced = _pipeline(client, h, slug="forced", default=False)
    forced_deal = _deal(client, h, forced)
    result = delete_pipeline(ctx, pipeline_id=forced["id"], force=True)
    assert result["mode"] == "soft"
    assert result["deals_soft_deleted"] == 1
    assert result["stages_retained"] == 2
    listed = list_pipelines(ctx)
    assert forced["id"] not in {p["id"] for p in listed}
    assert client.get(f"/deals/{forced_deal['id']}", headers=h).status_code == 200
    # Soft-deleted deals stay on the hidden pipeline; the list endpoint hides them.
    listed_deals = client.get("/deals", headers=h).json()["items"]
    assert forced_deal["id"] not in {d["id"] for d in listed_deals}

    moved = delete_pipeline(
        ctx,
        pipeline_id=source["id"],
        reassign_pipeline_id=target["id"],
        reassign_stage_id=target["stages"][0]["id"],
    )
    assert moved["mode"] == "hard"
    assert moved["deals_reassigned"] == 1
    assert client.get(f"/deals/{deal['id']}", headers=h).json()["pipeline_id"] == target["id"]
    assert source["id"] not in {p["id"] for p in list_pipelines(ctx)}


def test_mcp_update_pipeline_and_stage_guard(client, workspace):
    ctx = _FakeCtx(workspace["api_key"])
    h = workspace["headers"]
    pipe = _pipeline(client, h, slug="sales", default=False)
    _deal(client, h, pipe)
    lead = pipe["stages"][0]
    won = pipe["stages"][1]

    with pytest.raises(RuntimeError, match="stage_reassignments"):
        update_pipeline(
            ctx,
            pipeline_id=pipe["id"],
            stages=[{"id": won["id"], "position": 0}],
        )

    updated = update_pipeline(
        ctx,
        pipeline_id=pipe["id"],
        name="Enterprise",
        slug="enterprise",
        stages=[
            {"id": won["id"], "name": "Won", "slug": "won", "position": 0, "is_won": True},
            {"name": "New", "slug": "new", "position": 1},
        ],
        stage_reassignments=[{"from_stage_id": lead["id"], "to_stage_slug": "new"}],
    )
    assert updated["name"] == "Enterprise"
    assert updated["slug"] == "enterprise"
    assert {s["slug"] for s in updated["stages"]} == {"won", "new"}


def test_mcp_member_cannot_delete(client, workspace):
    h = workspace["headers"]
    pipe = _pipeline(client, h, slug="sales", default=False)
    minted = client.post(
        "/workspace/api-keys",
        headers=h,
        json={"name": "member", "role": "member"},
    )
    assert minted.status_code == 201, minted.text
    ctx = _FakeCtx(minted.json()["key"])
    renamed = update_pipeline(ctx, pipeline_id=pipe["id"], name="Member rename")
    assert renamed["name"] == "Member rename"
    with pytest.raises(RuntimeError, match="owner"):
        delete_pipeline(ctx, pipeline_id=pipe["id"])
