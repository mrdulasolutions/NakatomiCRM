from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import Principal, enforce_resource_scope, get_principal, require_role
from app.models import MemberRole, Pipeline, Stage
from app.schemas import PipelineDeleteOut, PipelineIn, PipelineOut, PipelinePatch
from app.services.pipelines import (
    active_pipelines,
)
from app.services.pipelines import (
    delete_pipeline as delete_pipeline_record,
)
from app.services.pipelines import (
    update_pipeline as update_pipeline_record,
)

router = APIRouter(
    prefix="/pipelines",
    tags=["pipelines"],
    dependencies=[Depends(enforce_resource_scope("pipelines"))],
)


@router.get("", response_model=list[PipelineOut])
def list_pipelines(db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    rows = db.scalars(active_pipelines(p.workspace.id)).all()
    return [PipelineOut.model_validate(r) for r in rows]


@router.post("", response_model=PipelineOut, status_code=201)
def create_pipeline(
    payload: PipelineIn,
    db: Session = Depends(get_db),
    p: Principal = Depends(require_role(MemberRole.owner, MemberRole.admin, MemberRole.member)),
) -> PipelineOut:
    pipe = Pipeline(
        workspace_id=p.workspace.id,
        name=payload.name,
        slug=payload.slug,
        is_default=payload.is_default,
        data=payload.data,
    )
    db.add(pipe)
    db.flush()
    for s in payload.stages:
        db.add(Stage(pipeline_id=pipe.id, **s.model_dump()))
    if payload.is_default:
        # clear other defaults
        others = db.scalars(
            select(Pipeline).where(Pipeline.workspace_id == p.workspace.id, Pipeline.id != pipe.id)
        ).all()
        for o in others:
            o.is_default = False
    db.commit()
    db.refresh(pipe)
    return PipelineOut.model_validate(pipe)


@router.get("/{pipeline_id}", response_model=PipelineOut)
def get_pipeline(pipeline_id: str, db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    pipe = db.get(Pipeline, pipeline_id)
    if not pipe or pipe.workspace_id != p.workspace.id or pipe.deleted_at is not None:
        raise HTTPException(status_code=404, detail="not found")
    return PipelineOut.model_validate(pipe)


@router.patch("/{pipeline_id}", response_model=PipelineOut)
def patch_pipeline(
    pipeline_id: str,
    payload: PipelinePatch,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    p: Principal = Depends(require_role(MemberRole.owner, MemberRole.admin, MemberRole.member)),
) -> PipelineOut:
    pipe = update_pipeline_record(db, p, pipeline_id, payload, background=background)
    db.commit()
    db.refresh(pipe)
    return PipelineOut.model_validate(pipe)


@router.delete("/{pipeline_id}", response_model=PipelineDeleteOut)
def delete_pipeline(
    pipeline_id: str,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    p: Principal = Depends(require_role(MemberRole.owner, MemberRole.admin)),
    force: bool = Query(
        False,
        description=(
            "Soft-delete the pipeline and its active deals when deal rows still "
            "reference it. Stage rows are kept so those deals can be recovered. "
            "The slug stays reserved. Ignored when the pipeline has no deals "
            "(the pipeline and its stages are hard-deleted either way). "
            "Do not combine with reassign_pipeline_id."
        ),
    ),
    reassign_pipeline_id: str | None = Query(
        None,
        description="Move every deal row (including soft-deleted deals) here, then hard-delete the pipeline and its stages.",
    ),
    reassign_stage_id: str | None = Query(
        None,
        description="Stage on reassign_pipeline_id that receives the moved deals. Required with reassign_pipeline_id.",
    ),
) -> PipelineDeleteOut:
    result = delete_pipeline_record(
        db,
        p,
        pipeline_id,
        force=force,
        reassign_pipeline_id=reassign_pipeline_id,
        reassign_stage_id=reassign_stage_id,
        background=background,
    )
    db.commit()
    return PipelineDeleteOut.model_validate(result)
