"""Pydantic request/response schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models import DealStatus, EntityType, MemberRole, TaskStatus

T = TypeVar("T")


class ORMBase(BaseModel):
    model_config = ConfigDict(from_attributes=True, use_enum_values=True)


class Page(BaseModel, Generic[T]):
    items: list[T]
    next_cursor: str | None = None
    count: int


# ---------- Auth ----------
class SignupRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)
    display_name: str | None = None
    workspace_name: str
    workspace_slug: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$")


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    workspace_id: str
    workspace_slug: str
    expires_in_seconds: int


class UserOut(ORMBase):
    id: str
    email: str
    display_name: str | None
    is_active: bool


# ---------- Workspace / members ----------
class WorkspaceOut(ORMBase):
    id: str
    name: str
    slug: str
    data: dict
    created_at: datetime


class WorkspaceUpdate(BaseModel):
    name: str | None = None
    data: dict | None = None


class InviteRequest(BaseModel):
    email: EmailStr
    role: MemberRole = MemberRole.member


class MembershipOut(ORMBase):
    id: str
    user_id: str
    role: MemberRole


# ---------- API keys ----------
class ApiKeyCreate(BaseModel):
    name: str
    role: MemberRole = MemberRole.member
    expires_at: datetime | None = None
    user_id: str | None = None
    rate_limit_per_minute: int | None = Field(
        default=None,
        ge=1,
        description="override the global API_KEY_RATE_LIMIT_PER_MINUTE for this key",
    )
    scopes: list[str] | None = Field(
        default=None,
        description=(
            "capability scopes (e.g. contacts:write, email:send, *). "
            "Omit to default from role: owner/admin → ['*'], member → agent defaults "
            "(write without hard-delete/email:send), readonly → read-only."
        ),
    )


class ApiKeyOut(ORMBase):
    id: str
    name: str
    prefix: str
    role: MemberRole
    scopes: list[str] | None = None
    last_used_at: datetime | None
    expires_at: datetime | None
    revoked_at: datetime | None
    rate_limit_per_minute: int | None
    created_at: datetime


class ApiKeyCreatedOut(ApiKeyOut):
    key: str  # shown exactly once


# ---------- Contact ----------
class ContactIn(BaseModel):
    external_id: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    title: str | None = None
    company_id: str | None = None
    tags: list[str] = []
    data: dict = {}


class ContactPatch(BaseModel):
    external_id: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    title: str | None = None
    company_id: str | None = None
    tags: list[str] | None = None
    data: dict | None = None


class ContactOut(ORMBase):
    id: str
    external_id: str | None
    first_name: str | None
    last_name: str | None
    email: str | None
    phone: str | None
    title: str | None
    company_id: str | None
    tags: list[str]
    data: dict
    created_at: datetime
    updated_at: datetime


# ---------- Company ----------
class CompanyIn(BaseModel):
    external_id: str | None = None
    name: str
    domain: str | None = None
    website: str | None = None
    industry: str | None = None
    employee_count: int | None = None
    annual_revenue: float | None = None
    description: str | None = None
    parent_company_id: str | None = None
    tags: list[str] = []
    data: dict = {}


class CompanyPatch(BaseModel):
    external_id: str | None = None
    name: str | None = None
    domain: str | None = None
    website: str | None = None
    industry: str | None = None
    employee_count: int | None = None
    annual_revenue: float | None = None
    description: str | None = None
    parent_company_id: str | None = None
    tags: list[str] | None = None
    data: dict | None = None


class CompanyOut(ORMBase):
    id: str
    external_id: str | None
    name: str
    domain: str | None
    website: str | None
    industry: str | None
    employee_count: int | None
    annual_revenue: float | None
    description: str | None
    parent_company_id: str | None = None
    tags: list[str]
    data: dict
    created_at: datetime
    updated_at: datetime


# ---------- Pipeline / Stage ----------
class StageIn(BaseModel):
    name: str
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    position: int = 0
    probability: float = 0
    is_won: bool = False
    is_lost: bool = False


class StageOut(ORMBase):
    id: str
    name: str
    slug: str
    position: int
    probability: float
    is_won: bool
    is_lost: bool


class PipelineIn(BaseModel):
    name: str
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    is_default: bool = False
    stages: list[StageIn] = []
    data: dict = {}


_SLUG = r"^[a-z0-9][a-z0-9_-]*$"


class StageWrite(BaseModel):
    """One stage in a pipeline update.

    Pass ``id`` to update an existing stage (required when renaming its slug).
    Without ``id``, ``slug`` matches an existing stage; if nothing matches, the
    entry is added and ``name`` plus ``slug`` are required. Omitted fields on
    an existing stage stay as they are.
    """

    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=255)
    slug: str | None = Field(default=None, pattern=_SLUG, max_length=64)
    position: int | None = None
    probability: float | None = None
    is_won: bool | None = None
    is_lost: bool | None = None


class StageReassignment(BaseModel):
    """Where deals go when ``stages`` drops a stage that still has deals.

    Identify the removed stage with ``from_stage_id`` or its current
    ``from_stage_slug``. Send the deals to a stage that remains on this
    pipeline (``to_stage_id`` or ``to_stage_slug``, including a stage this
    request is adding) or to another pipeline (``to_pipeline_id`` plus
    ``to_stage_id`` or ``to_stage_slug``).
    """

    model_config = ConfigDict(extra="forbid")

    from_stage_id: str | None = None
    from_stage_slug: str | None = None
    to_stage_id: str | None = None
    to_stage_slug: str | None = Field(default=None, pattern=_SLUG, max_length=64)
    to_pipeline_id: str | None = None

    def check(self) -> None:
        if not self.from_stage_id and not self.from_stage_slug:
            raise ValueError("stage reassignment needs from_stage_id or from_stage_slug")
        if not self.to_stage_id and not self.to_stage_slug:
            raise ValueError("stage reassignment needs to_stage_id or to_stage_slug")


class PipelinePatch(BaseModel):
    """Partial pipeline update. Omitted fields stay unchanged.

    ``stages``, when sent, is the full set of stages to keep. Stages left
    out are removed. A removed stage that still has deals (including
    soft-deleted deals) is refused unless ``stage_reassignments`` says
    where those deals go. ``data``, when sent, replaces the object.
    ``slug`` must be unique among pipelines in the workspace, including
    soft-deleted ones.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=255)
    slug: str | None = Field(default=None, pattern=_SLUG, max_length=64)
    is_default: bool | None = None
    data: dict | None = None
    stages: list[StageWrite] | None = None
    stage_reassignments: list[StageReassignment] | None = None


class PipelineDeleteOut(BaseModel):
    ok: bool = True
    message: str = "deleted"
    id: str
    mode: str
    force: bool
    was_default: bool
    deals_reassigned: int = 0
    deals_soft_deleted: int = 0
    stages_removed: int = 0
    stages_retained: int = 0
    reassign_pipeline_id: str | None = None
    reassign_stage_id: str | None = None


class PipelineOut(ORMBase):
    id: str
    name: str
    slug: str
    is_default: bool
    stages: list[StageOut]
    data: dict
    created_at: datetime


# ---------- Deal ----------
class DealIn(BaseModel):
    external_id: str | None = None
    name: str
    pipeline_id: str | None = None
    stage_id: str | None = None
    status: DealStatus = DealStatus.open
    amount: float | None = None
    currency: str = "USD"
    expected_close_date: datetime | None = None
    primary_contact_id: str | None = None
    company_id: str | None = None
    owner_user_id: str | None = None
    tags: list[str] = []
    data: dict = {}


class DealPatch(BaseModel):
    external_id: str | None = None
    name: str | None = None
    stage_id: str | None = None
    status: DealStatus | None = None
    amount: float | None = None
    currency: str | None = None
    expected_close_date: datetime | None = None
    primary_contact_id: str | None = None
    company_id: str | None = None
    owner_user_id: str | None = None
    tags: list[str] | None = None
    data: dict | None = None


class DealOut(ORMBase):
    id: str
    external_id: str | None
    name: str
    pipeline_id: str
    stage_id: str
    status: DealStatus
    amount: float | None
    currency: str
    expected_close_date: datetime | None
    closed_at: datetime | None
    primary_contact_id: str | None
    company_id: str | None
    owner_user_id: str | None
    tags: list[str]
    data: dict
    created_at: datetime
    updated_at: datetime


# ---------- Email / Calendar ----------
class EmailConfigIn(BaseModel):
    """Either or both halves can be filled. Leave a half blank to skip
    that direction (e.g. SMTP-only for agents that send but don't poll)."""

    imap_host: str | None = None
    imap_port: int | None = None
    imap_user: str | None = None
    imap_password: str | None = None
    imap_folder: str = "INBOX"
    imap_use_ssl: bool = True
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_use_tls: bool = True
    from_address: str | None = None
    from_name: str | None = None
    is_active: bool = True


class EmailConfigOut(ORMBase):
    id: str
    imap_host: str | None
    imap_port: int | None
    imap_user: str | None
    imap_folder: str
    imap_use_ssl: bool
    smtp_host: str | None
    smtp_port: int | None
    smtp_user: str | None
    smtp_use_tls: bool
    from_address: str | None
    from_name: str | None
    is_active: bool
    last_polled_at: datetime | None


class EmailSendRequest(BaseModel):
    to: list[str]
    cc: list[str] = []
    bcc: list[str] = []
    subject: str
    body: str
    body_html: str | None = None
    contact_id: str | None = None
    deal_id: str | None = None


class EmailSendResponse(BaseModel):
    activity_id: str
    sent_at: datetime
    to: list[str]
    subject: str


class CalendarFeedIn(BaseModel):
    name: str
    ics_url: str = Field(min_length=1)
    is_active: bool = True


class CalendarFeedPatch(BaseModel):
    name: str | None = None
    ics_url: str | None = None
    is_active: bool | None = None


class CalendarFeedOut(ORMBase):
    id: str
    name: str
    ics_url: str
    is_active: bool
    last_polled_at: datetime | None


# ---------- Product / Deal Line Item ----------
class ProductIn(BaseModel):
    external_id: str | None = None
    name: str
    sku: str | None = None
    description: str | None = None
    unit_price: float | None = None
    currency: str = "USD"
    is_active: bool = True
    tags: list[str] = []
    data: dict = {}


class ProductPatch(BaseModel):
    external_id: str | None = None
    name: str | None = None
    sku: str | None = None
    description: str | None = None
    unit_price: float | None = None
    currency: str | None = None
    is_active: bool | None = None
    tags: list[str] | None = None
    data: dict | None = None


class ProductOut(ORMBase):
    id: str
    external_id: str | None
    name: str
    sku: str | None
    description: str | None
    unit_price: float | None
    currency: str
    is_active: bool
    tags: list[str]
    data: dict
    created_at: datetime
    updated_at: datetime


class DealLineItemIn(BaseModel):
    """Either supply ``product_id`` to snapshot from the catalog, or pass
    ``name`` + ``unit_price`` directly for an ad-hoc line."""

    product_id: str | None = None
    name: str | None = None
    sku: str | None = None
    quantity: float = 1
    unit_price: float | None = None
    currency: str | None = None
    position: int = 0
    data: dict = {}


class DealLineItemPatch(BaseModel):
    name: str | None = None
    sku: str | None = None
    quantity: float | None = None
    unit_price: float | None = None
    currency: str | None = None
    position: int | None = None
    data: dict | None = None


class DealLineItemOut(ORMBase):
    id: str
    deal_id: str
    product_id: str | None
    name: str
    sku: str | None
    quantity: float
    unit_price: float
    currency: str
    position: int
    data: dict
    created_at: datetime
    updated_at: datetime


# ---------- Activity / Note / Task ----------
class ActivityIn(BaseModel):
    external_id: str | None = None
    kind: str
    subject: str | None = None
    body: str | None = None
    occurred_at: datetime | None = None
    entity_type: EntityType | None = None
    entity_id: str | None = None
    data: dict = {}


class ActivityOut(ORMBase):
    id: str
    external_id: str | None
    kind: str
    subject: str | None
    body: str | None
    occurred_at: datetime
    entity_type: EntityType | None
    entity_id: str | None
    actor_user_id: str | None
    data: dict
    created_at: datetime


class NoteIn(BaseModel):
    entity_type: EntityType
    entity_id: str
    body: str
    data: dict = {}


class NoteOut(ORMBase):
    id: str
    entity_type: EntityType
    entity_id: str
    body: str
    author_user_id: str | None
    data: dict
    created_at: datetime
    updated_at: datetime


class TaskIn(BaseModel):
    external_id: str | None = None
    title: str
    description: str | None = None
    status: TaskStatus = TaskStatus.open
    due_at: datetime | None = None
    entity_type: EntityType | None = None
    entity_id: str | None = None
    assignee_user_id: str | None = None
    data: dict = {}


class TaskPatch(BaseModel):
    title: str | None = None
    description: str | None = None
    status: TaskStatus | None = None
    due_at: datetime | None = None
    assignee_user_id: str | None = None
    data: dict | None = None


class TaskOut(ORMBase):
    id: str
    external_id: str | None
    title: str
    description: str | None
    status: TaskStatus
    due_at: datetime | None
    completed_at: datetime | None
    entity_type: EntityType | None
    entity_id: str | None
    assignee_user_id: str | None
    data: dict
    created_at: datetime
    updated_at: datetime


# ---------- Relationships ----------
class RelationshipIn(BaseModel):
    source_type: EntityType
    source_id: str
    target_type: EntityType
    target_id: str
    relation_type: str = Field(min_length=1, max_length=64)
    strength: float = 1.0
    data: dict = {}


class RelationshipOut(ORMBase):
    id: str
    source_type: EntityType
    source_id: str
    target_type: EntityType
    target_id: str
    relation_type: str
    strength: float
    data: dict
    created_at: datetime


# ---------- Timeline ----------
class TimelineEventOut(ORMBase):
    id: int
    entity_type: EntityType
    entity_id: str
    event_type: str
    occurred_at: datetime
    actor_user_id: str | None
    actor_api_key_id: str | None
    actor_label: str | None = None
    payload: dict


# ---------- Webhooks ----------
class WebhookIn(BaseModel):
    name: str
    url: str
    events: list[str] = ["*"]
    is_active: bool = True


class WebhookPatch(BaseModel):
    name: str | None = None
    url: str | None = None
    events: list[str] | None = None
    is_active: bool | None = None


class WebhookOut(ORMBase):
    id: str
    name: str
    url: str
    events: list[str]
    is_active: bool
    failure_count: int
    last_delivery_at: datetime | None
    last_error: str | None
    created_at: datetime


class WebhookCreatedOut(WebhookOut):
    secret: str  # returned once


class WebhookDeliveryOut(ORMBase):
    id: int
    webhook_id: str
    event_type: str
    payload: dict
    status_code: int | None
    response_body: str | None
    error: str | None
    attempts: int
    succeeded: bool
    created_at: datetime


# ---------- Files ----------
class FileOut(ORMBase):
    id: str
    filename: str
    content_type: str
    size_bytes: int
    sha256: str | None
    entity_type: EntityType | None
    entity_id: str | None
    uploaded_by_user_id: str | None
    data: dict
    created_at: datetime


# ---------- Bulk ----------
class BulkUpsertResult(BaseModel):
    created: int
    updated: int
    ids: list[str]


# ---------- Generic responses ----------
class OkResponse(BaseModel):
    ok: bool = True
    message: str | None = None


class ErrorResponse(BaseModel):
    error: str
    suggestion: str | None = None


# ---------- Schema-describing endpoint ----------
class EntitySchemaOut(BaseModel):
    """Agents can GET /schema to introspect available entities and their fields."""

    entity: str
    fields: dict[str, str]
    endpoints: dict[str, str]


class SchemaOut(BaseModel):
    version: str
    entities: list[EntitySchemaOut]
    event_types: list[str]
    # v1.0+ protocol contract block (see app.protocol / docs/PROTOCOL_SLA.md)
    protocols: dict | None = None
    stability: str | None = None
    sunset_notice_days: int | None = None
    scheduled_sunsets: list | None = None
    protocol_policy: str | None = None
    mcp_tools: dict | None = None
    mcp_resources: list | None = None


class AnyEntityOut(BaseModel):
    entity_type: EntityType
    entity_id: str
    record: dict[str, Any]


# ---------- Custom fields ----------
_ALLOWED_FIELD_TYPES = {"string", "text", "number", "bool", "date", "url", "email", "select"}


class CustomFieldIn(BaseModel):
    entity_type: EntityType
    name: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    label: str
    field_type: str = Field(default="string")
    required: bool = False
    default_value: dict | None = None
    options: list[str] = []
    description: str | None = None

    def _check(self) -> None:
        if self.field_type not in _ALLOWED_FIELD_TYPES:
            raise ValueError(
                f"field_type must be one of: {sorted(_ALLOWED_FIELD_TYPES)}",
            )


class CustomFieldPatch(BaseModel):
    label: str | None = None
    field_type: str | None = None
    required: bool | None = None
    default_value: dict | None = None
    options: list[str] | None = None
    description: str | None = None


class ContactMergeRequest(BaseModel):
    winner_id: str
    loser_id: str
    field_preferences: dict[str, str] | None = None
    dry_run: bool = False


class ContactMergeResponse(BaseModel):
    winner_id: str
    loser_id: str
    changes: dict[str, dict[str, Any]]
    references_rewritten: dict[str, int]
    warnings: list[str]
    dry_run: bool


class ImportRequest(BaseModel):
    doc: dict
    dry_run: bool = False


class ImportResponse(BaseModel):
    created: dict[str, int]
    updated: dict[str, int]
    skipped: dict[str, int]
    warnings: list[str]
    dry_run: bool


class CustomFieldOut(ORMBase):
    id: str
    entity_type: EntityType
    name: str
    label: str
    field_type: str
    required: bool
    default_value: dict
    options: list[str]
    description: str | None
    created_at: datetime
    updated_at: datetime


# ---------- Memory ----------
class MemoryRecallIn(BaseModel):
    query: str
    entity_type: EntityType | None = None
    entity_id: str | None = None
    limit: int = Field(10, ge=1, le=100)
    connectors: list[str] | None = None


class MemoryRecallItem(BaseModel):
    connector: str
    external_id: str
    text: str
    score: float
    metadata: dict
    crm_links: list[str] = []


class MemoryRecallOut(BaseModel):
    items: list[MemoryRecallItem]
    failed_connectors: list[str] = Field(default_factory=list)


class MemoryLinkIn(BaseModel):
    connector: str
    external_id: str
    crm_entity_type: EntityType
    crm_entity_id: str
    note: str | None = None
    data: dict = {}


class MemoryLinkOut(ORMBase):
    id: str
    connector: str
    external_id: str
    crm_entity_type: EntityType
    crm_entity_id: str
    note: str | None
    data: dict
    created_at: datetime


# ---------- Ingest ----------
class IngestIn(BaseModel):
    source: str = Field(description="free-form label: hubspot, apollo, paste, etc.")
    format: str = Field(description="one of: csv, vcard, json, text")
    payload: Any = Field(description="raw data; shape depends on format")
    mapping: dict | None = Field(
        default=None,
        description="optional field map for json/csv: {source_field: target_field}",
    )
    entity: str | None = Field(
        default=None,
        description="optional target entity: contact | company | activity | note",
    )
    dry_run: bool = False


class IngestDiagnostic(BaseModel):
    level: str  # info | warn | error
    message: str
    row: int | None = None
    field: str | None = None


class IngestOut(BaseModel):
    run_id: str
    record_count: int
    created: int
    updated: int
    errors: int
    created_ids: list[str]
    updated_ids: list[str]
    diagnostics: list[IngestDiagnostic]
    job_id: str | None = None
    promoted_async: bool = False


# ---------- Approvals (HITL) ----------
class ApprovalCreate(BaseModel):
    action: str = Field(description="e.g. email.send, deal.won, custom.foo")
    payload: dict = Field(default_factory=dict)
    entity_type: str | None = None
    entity_id: str | None = None
    reason: str | None = None
    expires_at: datetime | None = None
    data: dict = Field(default_factory=dict)


class ApprovalDecide(BaseModel):
    approve: bool
    note: str | None = None
    execute: bool = Field(
        default=True,
        description="if true and action is executable, run it after approve",
    )


class ApprovalOut(ORMBase):
    id: str
    action: str
    payload: dict
    status: str
    requested_by_user_id: str | None
    requested_by_api_key_id: str | None
    decided_by_user_id: str | None
    decided_by_api_key_id: str | None
    decided_at: datetime | None
    expires_at: datetime | None
    entity_type: str | None
    entity_id: str | None
    reason: str | None
    decision_note: str | None
    result: dict
    data: dict
    created_at: datetime
    updated_at: datetime


# ---------- P2: Leads ----------
class LeadIn(BaseModel):
    external_id: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    title: str | None = None
    company_name: str | None = None
    company_domain: str | None = None
    source: str | None = None
    status: str | None = None
    score: float | None = None
    owner_user_id: str | None = None
    tags: list[str] = []
    data: dict = {}


class LeadPatch(BaseModel):
    first_name: str | None = None
    last_name: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    title: str | None = None
    company_name: str | None = None
    company_domain: str | None = None
    source: str | None = None
    status: str | None = None
    score: float | None = None
    owner_user_id: str | None = None
    tags: list[str] | None = None
    data: dict | None = None


class LeadOut(ORMBase):
    id: str
    external_id: str | None
    first_name: str | None
    last_name: str | None
    email: str | None
    phone: str | None
    title: str | None
    company_name: str | None
    company_domain: str | None
    source: str | None
    status: str
    score: float | None
    owner_user_id: str | None
    converted_contact_id: str | None
    converted_company_id: str | None
    converted_deal_id: str | None
    converted_at: datetime | None
    tags: list[str]
    data: dict
    created_at: datetime
    updated_at: datetime


class LeadConvertRequest(BaseModel):
    create_company: bool = True
    create_deal: bool = False
    deal_name: str | None = None
    pipeline_id: str | None = None
    stage_id: str | None = None
    amount: float | None = None
    link_existing_contact: bool = True


class LeadConvertResponse(BaseModel):
    lead_id: str
    contact_id: str
    company_id: str | None
    deal_id: str | None
    already_converted: bool


# ---------- P2: Deal participants ----------
class DealParticipantIn(BaseModel):
    contact_id: str
    role: str = "other"
    is_primary: bool = False
    data: dict = {}


class DealParticipantOut(ORMBase):
    id: str
    deal_id: str
    contact_id: str
    role: str
    is_primary: bool
    data: dict
    created_at: datetime


# ---------- P2: Quotes ----------
class QuoteLineIn(BaseModel):
    product_id: str | None = None
    name: str | None = None
    sku: str | None = None
    quantity: float = 1
    unit_price: float | None = None
    currency: str = "USD"
    position: int = 0
    data: dict = {}


class QuoteIn(BaseModel):
    deal_id: str
    name: str
    currency: str = "USD"
    valid_until: datetime | None = None
    notes: str | None = None
    external_id: str | None = None
    lines: list[QuoteLineIn] = []
    data: dict = {}


class QuoteStatusPatch(BaseModel):
    status: str
    sync_deal_amount: bool = False


class QuoteLineOut(ORMBase):
    id: str
    quote_id: str
    product_id: str | None
    name: str
    sku: str | None
    quantity: float
    unit_price: float
    currency: str
    position: int
    data: dict


class QuoteOut(ORMBase):
    id: str
    deal_id: str
    external_id: str | None
    name: str
    version: int
    status: str
    currency: str
    subtotal: float
    total: float
    valid_until: datetime | None
    sent_at: datetime | None
    accepted_at: datetime | None
    file_id: str | None
    notes: str | None
    data: dict
    created_at: datetime
    updated_at: datetime
    lines: list[QuoteLineOut] = []


# ---------- P2: Saved views ----------
class SavedViewIn(BaseModel):
    name: str
    slug: str
    entity_type: str
    filters: list[dict] = []
    sort: list[dict] = []
    is_default: bool = False
    data: dict = {}


class SavedViewOut(ORMBase):
    id: str
    name: str
    slug: str
    entity_type: str
    filters: list
    sort: list
    owner_user_id: str | None
    is_default: bool
    data: dict
    created_at: datetime


class CompanyMergeRequest(BaseModel):
    winner_id: str
    loser_id: str
    dry_run: bool = False


class ContactChannelIn(BaseModel):
    channel_type: str  # email | phone | linkedin | other
    value: str
    is_primary: bool = False
    label: str | None = None
    data: dict = {}


class ContactChannelOut(ORMBase):
    id: str
    contact_id: str
    channel_type: str
    value: str
    is_primary: bool
    label: str | None
    data: dict
    created_at: datetime
