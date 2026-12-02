"""Pipeline update and delete shared by REST and MCP.

Delete behavior
---------------
``deals.pipeline_id`` and ``deals.stage_id`` are ``ON DELETE RESTRICT`` and
not nullable, and both deals and pipelines use the soft-delete column from
``TimestampMixin``.

* No deal rows reference the pipeline: hard-delete the pipeline. Stages are
  removed with it (ORM ``delete-orphan`` plus ``ON DELETE CASCADE``).
* Deal rows exist and the caller did not pass reassign or ``force``: refuse.
  Already soft-deleted deals still count, because they hold the foreign key.
* ``reassign_pipeline_id`` + ``reassign_stage_id``: move every deal row
  (active and already soft-deleted) onto that stage, then hard-delete the
  pipeline and its stages. Active deals moved onto a won or lost stage get
  the same status update as ``move_deal_stage``.
* ``force``: do not destroy deal rows. Soft-delete every active deal
  (``deleted_at`` plus a ``deal.deleted`` event, ``hard: false``) and
  soft-delete the pipeline (``pipeline.deleted``, ``is_default`` cleared).
  Stage rows stay so the deals can be recovered. The slug stays reserved
  until the pipeline is hard-deleted. ``force`` on a pipeline with no deal
  rows still hard-deletes it; there is nothing to recover.

Update behavior
---------------
``stages``, when provided, is the full desired set. Match existing stages by
``id``, otherwise by current slug. Anything unmatched is added (name and slug
required). Existing stages left out are removed. A removed stage that still
has deals is refused unless ``stage_reassignments`` names a surviving stage
or a stage on another pipeline. Pass ``id`` when renaming a stage slug —
without it, the old slug looks like a removal plus an add.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.deps import Principal
from app.models import Deal, DealStatus, EntityType, MemberRole, Pipeline, Stage
from app.schemas import PipelinePatch, StageReassignment, StageWrite
from app.services.diffs import compute_changes
from app.services.events import emit

_DELETE_ROLES = (MemberRole.owner.value, MemberRole.admin.value)
_UPDATE_ROLES = (MemberRole.owner.value, MemberRole.admin.value, MemberRole.member.value)


def active_pipelines(workspace_id: str):
    """Pipelines an agent can still see and attach deals to."""
    return select(Pipeline).where(
        Pipeline.workspace_id == workspace_id,
        Pipeline.deleted_at.is_(None),
    )


def pipeline_to_dict(pipe: Pipeline) -> dict[str, Any]:
    """JSON shape shared by the pipeline MCP tools."""
    stages = [s for s in pipe.stages if s.deleted_at is None]
    return {
        "id": pipe.id,
        "name": pipe.name,
        "slug": pipe.slug,
        "is_default": pipe.is_default,
        "data": pipe.data or {},
        "stages": [
            {
                "id": s.id,
                "name": s.name,
                "slug": s.slug,
                "position": s.position,
                "probability": float(s.probability or 0),
                "is_won": s.is_won,
                "is_lost": s.is_lost,
            }
            for s in stages
        ],
    }


def delete_pipeline(
    db: Session,
    principal: Principal,
    pipeline_id: str,
    *,
    force: bool = False,
    reassign_pipeline_id: str | None = None,
    reassign_stage_id: str | None = None,
    background: BackgroundTasks | None = None,
) -> dict[str, Any]:
    """Delete a pipeline. Caller commits. See the module docstring."""
    _authorize(principal, allowed=_DELETE_ROLES)
    pipe = _load_active(db, principal.workspace.id, pipeline_id)
    reassign_to = _reassign_target(
        db,
        principal.workspace.id,
        pipe,
        reassign_pipeline_id=reassign_pipeline_id,
        reassign_stage_id=reassign_stage_id,
        force=force,
    )
    deals = list(db.scalars(select(Deal).where(Deal.pipeline_id == pipe.id)).all())
    was_default = bool(pipe.is_default)
    stage_count = len(list(pipe.stages))

    if deals and reassign_to is None and not force:
        active = sum(1 for d in deals if d.deleted_at is None)
        soft = len(deals) - active
        sample = ", ".join(d.id for d in deals[:8])
        raise HTTPException(
            status_code=409,
            detail=(
                f"pipeline {pipe.id} ({pipe.slug}) still has {len(deals)} deal(s) "
                f"({active} active, {soft} already soft-deleted); refusing to delete. "
                "Pass reassign_pipeline_id and reassign_stage_id to move every deal "
                "onto another pipeline, or force=true to soft-delete the pipeline and "
                f"its active deals. deal_ids=[{sample}]"
            ),
        )

    deals_reassigned = 0
    deals_soft_deleted = 0
    mode = "hard"
    stages_removed = 0
    stages_retained = 0

    if reassign_to is not None:
        deals_reassigned = _move_deals(
            db,
            principal,
            deals,
            reassign_to,
            via="delete_pipeline",
            background=background,
        )
        db.flush()
    elif deals and force:
        mode = "soft"
        deals_soft_deleted = _soft_delete_deals(db, principal, deals, pipe.id, background=background)
        stages_retained = stage_count

    if mode == "hard":
        stages_removed = stage_count
        _emit(
            db,
            principal,
            event_type="pipeline.deleted",
            entity_id=pipe.id,
            payload={
                "mode": "hard",
                "force": force,
                "name": pipe.name,
                "slug": pipe.slug,
                "was_default": was_default,
                "deals_reassigned": deals_reassigned,
                "reassign_pipeline_id": reassign_to.pipeline_id if reassign_to else None,
                "reassign_stage_id": reassign_to.id if reassign_to else None,
                "stages_removed": stages_removed,
            },
            background=background,
        )
        # Load stages so the ORM cascade removes them with the pipeline.
        _ = list(pipe.stages)
        db.delete(pipe)
    else:
        pipe.deleted_at = datetime.now(UTC)
        pipe.is_default = False
        _emit(
            db,
            principal,
            event_type="pipeline.deleted",
            entity_id=pipe.id,
            payload={
                "mode": "soft",
                "force": True,
                "name": pipe.name,
                "slug": pipe.slug,
                "was_default": was_default,
                "deals_soft_deleted": deals_soft_deleted,
                "stages_retained": stages_retained,
                "slug_reserved": True,
            },
            background=background,
        )

    return {
        "ok": True,
        "message": "deleted",
        "id": pipe.id,
        "mode": mode,
        "force": force,
        "was_default": was_default,
        "deals_reassigned": deals_reassigned,
        "deals_soft_deleted": deals_soft_deleted,
        "stages_removed": stages_removed,
        "stages_retained": stages_retained,
        "reassign_pipeline_id": reassign_to.pipeline_id if reassign_to else None,
        "reassign_stage_id": reassign_to.id if reassign_to else None,
    }


def update_pipeline(
    db: Session,
    principal: Principal,
    pipeline_id: str,
    patch: PipelinePatch,
    *,
    background: BackgroundTasks | None = None,
) -> Pipeline:
    """Apply a pipeline patch. Caller commits and refreshes."""
    _authorize(principal, allowed=_UPDATE_ROLES)
    pipe = _load_active(db, principal.workspace.id, pipeline_id)
    fields = patch.model_fields_set
    if "stage_reassignments" in fields and "stages" not in fields:
        raise HTTPException(
            status_code=422,
            detail="stage_reassignments is only valid together with stages",
        )
    if "slug" in fields and patch.slug and patch.slug != pipe.slug:
        _ensure_slug_free(db, principal.workspace.id, patch.slug, except_id=pipe.id)
    if "name" in fields and patch.name is not None:
        pipe.name = patch.name
    if "slug" in fields and patch.slug is not None:
        pipe.slug = patch.slug
    if "data" in fields and patch.data is not None:
        pipe.data = patch.data
    cleared_defaults: list[str] = []
    if "is_default" in fields and patch.is_default is not None:
        pipe.is_default = patch.is_default
        if patch.is_default:
            cleared_defaults = _clear_other_defaults(db, principal.workspace.id, pipe.id)
    changes = compute_changes(pipe, ["name", "slug", "is_default", "data"])

    stage_summary: dict[str, Any] | None = None
    if "stages" in fields:
        if patch.stages is None:
            raise HTTPException(
                status_code=422,
                detail="stages cannot be null; omit it to leave stages unchanged, or pass the full list",
            )
        for item in patch.stage_reassignments or []:
            try:
                item.check()
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        stage_summary = _apply_stages(
            db,
            principal,
            pipe,
            patch.stages,
            patch.stage_reassignments or [],
            background=background,
        )

    touched_stages = bool(stage_summary and stage_summary["touched"])
    if changes or touched_stages or cleared_defaults:
        payload: dict[str, Any] = {"changes": changes}
        if cleared_defaults:
            payload["cleared_default_pipeline_ids"] = cleared_defaults
        if stage_summary is not None:
            payload["stages_added"] = stage_summary["added"]
            payload["stages_removed"] = stage_summary["removed"]
            payload["stages_updated"] = stage_summary["updated"]
            payload["deals_moved"] = stage_summary["deals_moved"]
        _emit(
            db,
            principal,
            event_type="pipeline.updated",
            entity_id=pipe.id,
            payload=payload,
            background=background,
        )
    db.expire(pipe, ["stages"])
    return pipe


def _authorize(principal: Principal, *, allowed: tuple[str, ...]) -> None:
    if not principal.can("pipelines:write"):
        raise HTTPException(
            status_code=403,
            detail=(
                "missing scopes: ['pipelines:write']; suggestion: mint a key with pipelines:write or '*'"
            ),
        )
    role = principal.role
    role_v = role.value if isinstance(role, MemberRole) else str(role)
    if role_v not in allowed:
        raise HTTPException(status_code=403, detail=f"requires one of: {list(allowed)}")


def _load_active(db: Session, workspace_id: str, pipeline_id: str) -> Pipeline:
    pipe = db.get(Pipeline, pipeline_id)
    if pipe is None or pipe.workspace_id != workspace_id or pipe.deleted_at is not None:
        raise HTTPException(status_code=404, detail="not found")
    return pipe


def _ensure_slug_free(db: Session, workspace_id: str, slug: str, *, except_id: str) -> None:
    other = db.scalar(
        select(Pipeline).where(
            Pipeline.workspace_id == workspace_id,
            Pipeline.slug == slug,
            Pipeline.id != except_id,
        )
    )
    if other is None:
        return
    if other.deleted_at is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"slug '{slug}' is still held by soft-deleted pipeline {other.id}. "
                "Reassign its deals and delete it without force to free the slug."
            ),
        )
    raise HTTPException(
        status_code=409,
        detail=f"a pipeline with slug '{slug}' already exists in this workspace",
    )


def _clear_other_defaults(db: Session, workspace_id: str, pipeline_id: str) -> list[str]:
    others = db.scalars(
        select(Pipeline).where(Pipeline.workspace_id == workspace_id, Pipeline.id != pipeline_id)
    ).all()
    cleared: list[str] = []
    for other in others:
        if other.is_default:
            other.is_default = False
            cleared.append(other.id)
    return cleared


def _reassign_target(
    db: Session,
    workspace_id: str,
    pipe: Pipeline,
    *,
    reassign_pipeline_id: str | None,
    reassign_stage_id: str | None,
    force: bool,
) -> Stage | None:
    if force and (reassign_pipeline_id or reassign_stage_id):
        raise HTTPException(
            status_code=422,
            detail="pass either force or reassign_pipeline_id and reassign_stage_id, not both",
        )
    if reassign_pipeline_id is None and reassign_stage_id is None:
        return None
    if not reassign_pipeline_id or not reassign_stage_id:
        raise HTTPException(
            status_code=422,
            detail="reassign_pipeline_id and reassign_stage_id are both required to move deals",
        )
    if reassign_pipeline_id == pipe.id:
        raise HTTPException(
            status_code=422,
            detail="reassign_pipeline_id must be a different pipeline",
        )
    target = db.get(Pipeline, reassign_pipeline_id)
    if target is None or target.workspace_id != workspace_id or target.deleted_at is not None:
        raise HTTPException(
            status_code=422,
            detail="reassign_pipeline_id must be an active pipeline in this workspace",
        )
    stage = db.get(Stage, reassign_stage_id)
    if stage is None or stage.pipeline_id != target.id or stage.deleted_at is not None:
        raise HTTPException(
            status_code=422,
            detail="reassign_stage_id must be a stage on reassign_pipeline_id",
        )
    return stage


def _move_deals(
    db: Session,
    principal: Principal,
    deals: list[Deal],
    stage: Stage,
    *,
    via: str,
    background: BackgroundTasks | None,
) -> int:
    moved = 0
    for deal in deals:
        old_stage = deal.stage_id
        old_pipe = deal.pipeline_id
        if old_stage == stage.id and old_pipe == stage.pipeline_id:
            continue
        deal.pipeline_id = stage.pipeline_id
        deal.stage_id = stage.id
        if deal.deleted_at is None:
            if stage.is_won:
                deal.status = DealStatus.won
                deal.closed_at = datetime.now(UTC)
            elif stage.is_lost:
                deal.status = DealStatus.lost
                deal.closed_at = datetime.now(UTC)
        emit(
            db,
            principal,
            event_type="deal.stage_changed",
            entity_type=EntityType.deal,
            entity_id=deal.id,
            payload={
                "from_stage_id": old_stage,
                "to_stage_id": stage.id,
                "from_pipeline_id": old_pipe,
                "to_pipeline_id": stage.pipeline_id,
                "via": via,
            },
            background=background,
        )
        moved += 1
    return moved


def _soft_delete_deals(
    db: Session,
    principal: Principal,
    deals: list[Deal],
    pipeline_id: str,
    *,
    background: BackgroundTasks | None,
) -> int:
    now = datetime.now(UTC)
    count = 0
    for deal in deals:
        if deal.deleted_at is not None:
            continue
        deal.deleted_at = now
        emit(
            db,
            principal,
            event_type="deal.deleted",
            entity_type=EntityType.deal,
            entity_id=deal.id,
            payload={"hard": False, "via": "delete_pipeline", "force": True, "pipeline_id": pipeline_id},
            background=background,
        )
        count += 1
    return count


def _emit(
    db: Session,
    principal: Principal,
    *,
    event_type: str,
    entity_id: str,
    payload: dict,
    background: BackgroundTasks | None,
) -> None:
    emit(
        db,
        principal,
        event_type=event_type,
        entity_type=EntityType.pipeline,
        entity_id=entity_id,
        payload=payload,
        background=background,
    )


def _apply_stages(
    db: Session,
    principal: Principal,
    pipe: Pipeline,
    specs: list[StageWrite],
    reassignments: list[StageReassignment],
    *,
    background: BackgroundTasks | None,
) -> dict[str, Any]:
    existing = {s.id: s for s in pipe.stages if s.deleted_at is None}
    original_slug = {s.id: s.slug for s in existing.values()}
    original = {
        s.id: (
            s.name,
            s.slug,
            s.position,
            float(s.probability or 0),
            s.is_won,
            s.is_lost,
        )
        for s in existing.values()
    }

    ids = [spec.id for spec in specs if spec.id]
    if len(ids) != len(set(ids)):
        raise HTTPException(status_code=422, detail="duplicate stage id in stages")

    matched: list[tuple[Stage, StageWrite]] = []
    claimed: set[str] = set()
    for spec in specs:
        if not spec.id:
            continue
        stage = existing.get(spec.id)
        if stage is None:
            raise HTTPException(status_code=422, detail=f"stage id {spec.id} is not on this pipeline")
        claimed.add(stage.id)
        matched.append((stage, spec))

    remaining_by_slug = {original_slug[s.id]: s for s in existing.values() if s.id not in claimed}
    added_specs: list[StageWrite] = []
    for spec in specs:
        if spec.id:
            continue
        if not spec.slug or not spec.name:
            raise HTTPException(status_code=422, detail="a stage without id needs name and slug")
        stage = remaining_by_slug.pop(spec.slug, None)
        if stage is None:
            added_specs.append(spec)
        else:
            claimed.add(stage.id)
            matched.append((stage, spec))

    removed = [s for s in existing.values() if s.id not in claimed]

    def resulting_slug(stage: Stage, spec: StageWrite) -> str:
        return spec.slug if spec.slug is not None else original_slug[stage.id]

    final_slugs = [resulting_slug(stage, spec) for stage, spec in matched]
    for spec in added_specs:
        if not spec.name or not spec.slug:
            raise HTTPException(status_code=422, detail="new stage requires name and slug")
        final_slugs.append(spec.slug)
    if len(final_slugs) != len(set(final_slugs)):
        raise HTTPException(status_code=422, detail="duplicate stage slug in the resulting pipeline")

    reassignment_for: dict[str, StageReassignment] = {}
    removed_by_id = {s.id: s for s in removed}
    for item in reassignments:
        if item.from_stage_id:
            src = removed_by_id.get(item.from_stage_id)
            if src is None:
                raise HTTPException(
                    status_code=422,
                    detail=f"from_stage_id {item.from_stage_id} is not a stage being removed",
                )
        else:
            matches = [s for s in removed if original_slug[s.id] == item.from_stage_slug]
            if len(matches) != 1:
                raise HTTPException(
                    status_code=422,
                    detail=f"from_stage_slug '{item.from_stage_slug}' is not a stage being removed",
                )
            src = matches[0]
        if src.id in reassignment_for:
            raise HTTPException(status_code=422, detail=f"multiple reassignments for stage {src.id}")
        reassignment_for[src.id] = item

    deals_by_stage: dict[str, list[Deal]] = {}
    for stage in removed:
        rows = list(db.scalars(select(Deal).where(Deal.stage_id == stage.id)).all())
        deals_by_stage[stage.id] = rows
        if rows and stage.id not in reassignment_for:
            active = sum(1 for d in rows if d.deleted_at is None)
            soft = len(rows) - active
            raise HTTPException(
                status_code=409,
                detail=(
                    f"stage '{original_slug[stage.id]}' ({stage.id}) still has {len(rows)} deal(s) "
                    f"({active} active, {soft} already soft-deleted). "
                    "Pass stage_reassignments with from_stage_id and to_stage_id "
                    "(a stage that stays on this pipeline, including one this request adds) "
                    "or to_pipeline_id plus to_stage_id or to_stage_slug."
                ),
            )

    resolved: dict[str, tuple[str, str]] = {}
    for stage in removed:
        item = reassignment_for.get(stage.id)
        if item is None:
            continue
        resolved[stage.id] = _resolve_stage_target(
            db,
            pipe,
            item,
            claimed=claimed,
            matched=matched,
            added_specs=added_specs,
            resulting_slug=resulting_slug,
        )

    for stage in existing.values():
        stage.slug = ("t" + stage.id.replace("-", ""))[:64]
    if existing:
        db.flush()

    updated_slugs: list[str] = []
    for stage, spec in matched:
        if spec.name is not None:
            stage.name = spec.name
        stage.slug = resulting_slug(stage, spec)
        if spec.position is not None:
            stage.position = spec.position
        if spec.probability is not None:
            stage.probability = spec.probability
        if spec.is_won is not None:
            stage.is_won = spec.is_won
        if spec.is_lost is not None:
            stage.is_lost = spec.is_lost
        after = (
            stage.name,
            stage.slug,
            stage.position,
            float(stage.probability or 0),
            stage.is_won,
            stage.is_lost,
        )
        if after != original[stage.id]:
            updated_slugs.append(stage.slug)

    next_pos = max((s.position for s in existing.values()), default=-1) + 1
    new_by_slug: dict[str, Stage] = {}
    added_slugs: list[str] = []
    for spec in added_specs:
        assert spec.name is not None and spec.slug is not None
        position = spec.position if spec.position is not None else next_pos
        if spec.position is None:
            next_pos += 1
        row = Stage(
            pipeline_id=pipe.id,
            name=spec.name,
            slug=spec.slug,
            position=position,
            probability=spec.probability if spec.probability is not None else 0,
            is_won=bool(spec.is_won),
            is_lost=bool(spec.is_lost),
        )
        db.add(row)
        new_by_slug[spec.slug] = row
        added_slugs.append(spec.slug)
    db.flush()

    moved = 0
    for stage in removed:
        target = resolved.get(stage.id)
        if target is None:
            continue
        kind, value = target
        dest = db.get(Stage, value) if kind == "id" else new_by_slug[value]
        if dest is None:
            raise HTTPException(status_code=422, detail="reassignment stage disappeared")
        moved += _move_deals(
            db,
            principal,
            deals_by_stage.get(stage.id, []),
            dest,
            via="update_pipeline",
            background=background,
        )
    if moved:
        db.flush()
    removed_out = [{"id": s.id, "slug": original_slug[s.id]} for s in removed]
    for stage in removed:
        db.delete(stage)
    if removed:
        db.flush()

    return {
        "added": added_slugs,
        "removed": removed_out,
        "updated": updated_slugs,
        "deals_moved": moved,
        "touched": bool(added_slugs or removed_out or updated_slugs),
    }


def _resolve_stage_target(
    db: Session,
    pipe: Pipeline,
    item: StageReassignment,
    *,
    claimed: set[str],
    matched: list[tuple[Stage, StageWrite]],
    added_specs: list[StageWrite],
    resulting_slug: Callable[[Stage, StageWrite], str],
) -> tuple[str, str]:
    if item.to_pipeline_id and item.to_pipeline_id != pipe.id:
        other = db.get(Pipeline, item.to_pipeline_id)
        if other is None or other.workspace_id != pipe.workspace_id or other.deleted_at is not None:
            raise HTTPException(
                status_code=422,
                detail="to_pipeline_id must be an active pipeline in this workspace",
            )
        if item.to_stage_id:
            stage = db.get(Stage, item.to_stage_id)
            if stage is None or stage.pipeline_id != other.id or stage.deleted_at is not None:
                raise HTTPException(status_code=422, detail="to_stage_id must be a stage on to_pipeline_id")
            return ("id", stage.id)
        stage = db.scalar(
            select(Stage).where(
                Stage.pipeline_id == other.id,
                Stage.slug == item.to_stage_slug,
                Stage.deleted_at.is_(None),
            )
        )
        if stage is None:
            raise HTTPException(
                status_code=422,
                detail=f"to_stage_slug '{item.to_stage_slug}' is not on to_pipeline_id",
            )
        return ("id", stage.id)

    if item.to_stage_id:
        if item.to_stage_id not in claimed:
            raise HTTPException(
                status_code=422,
                detail="to_stage_id must be a stage that remains on this pipeline",
            )
        return ("id", item.to_stage_id)

    slug = item.to_stage_slug
    kept_ids = [stage.id for stage, spec in matched if resulting_slug(stage, spec) == slug]
    new_matches = [spec.slug for spec in added_specs if spec.slug == slug]
    if len(kept_ids) + len(new_matches) != 1:
        raise HTTPException(
            status_code=422,
            detail=f"to_stage_slug '{slug}' must match exactly one stage that remains on this pipeline",
        )
    if kept_ids:
        return ("id", kept_ids[0])
    assert new_matches[0] is not None
    return ("new", new_matches[0])
