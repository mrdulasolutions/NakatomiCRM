# MCP (Model Context Protocol) usage

Nakatomi exposes an MCP server at `/mcp` using streamable HTTP transport.

**Auth is required at the HTTP layer.** Unauthenticated `POST /mcp` returns
**401** with `WWW-Authenticate` (and OAuth protected-resource metadata). Clients
that support OAuth should prompt a login; clients that use static keys must send
`Authorization: Bearer nk_…` on every request.

**Two auth modes, pick the one your client supports:**

- **OAuth 2.1** — what Claude Desktop's "Add Custom Connector" GUI and
  ChatGPT's Custom Connectors do. The client discovers our auth server via
  `/.well-known/oauth-authorization-server`, runs the PKCE authorization-code
  flow in the browser, and gets back an access token + refresh token.
- **Static bearer API key** — what Claude Code, Cursor, Grok (manual headers),
  and raw MCP clients use. Paste `Authorization: Bearer nk_...` in the MCP
  client config. If the UI never asks for auth, it is not discovering OAuth —
  you must supply the header yourself.

## Tools

| Tool | Purpose |
| --- | --- |
| `search_contacts` | Substring or field-exact search |
| `get_contact` | Single contact by id |
| `create_contact` | Create a new contact |
| `update_contact` | Patch an existing contact |
| `search_companies` | Substring or domain search |
| `get_company` | Single company by id |
| `create_company` | Create a new company |
| `update_company` | Patch an existing company |
| `list_pipelines` | List active pipelines + stages (soft-deleted pipelines are omitted) |
| `create_pipeline` | Create a pipeline and its stages in one call (for fresh installs or HubSpot-style imports) |
| `update_pipeline` | Rename a pipeline, change its slug, or add, rename, reorder, and remove stages |
| `delete_pipeline` | Delete a pipeline. Refuses while deals remain unless you reassign them or pass `force` |
| `search_deals` | Search deals by name and filters (status, company, pipeline, stage) |
| `get_deal` | Single deal by id — use for "what's the status of the Acme deal?" after `search_deals` |
| `create_deal` | Create a deal; picks default pipeline + first stage if unspecified |
| `move_deal_stage` | Move a deal to a stage by slug (auto-sets status on won/lost stages) |
| `update_deal` | Partial deal edit (name, amount, currency, dates, contact/company/owner, tags, status, `data`); `data` merges by default, `null` removes a key, `merge_data=false` replaces; `clear_fields` nulls fields |
| `add_line_item` | Add a line to a deal (snapshots from a `product_id` or accepts ad-hoc `name`+`unit_price`) |
| `list_line_items` | Return the lines on a deal in display order |
| `update_line_item` | Partial edit of a deal line item (quantity, price, name, position, `data`) |
| `create_product` | Add a product to the workspace catalog |
| `search_products` | Find products by substring on name/sku/description, exact SKU, or active flag |
| `update_product` | Partial edit of a catalog product (existing line items keep their snapshot) |
| `forecast` | Period rollup (`2026Q2`, `2026-04`, or `custom:from:to`) — totals + by-stage + by-owner |
| `log_activity` | Log a call/meeting/email/etc. on any entity |
| `send_email` | Send via the workspace's configured SMTP; persists an `email_outbound` activity |
| `add_calendar_feed` | Subscribe the workspace to an iCal `.ics` URL (Google, Microsoft, Fastmail, etc.) |
| `sync_calendar_feed` | Run an on-demand sync of one feed; returns `events_touched` |
| `add_note` | Markdown note on any entity |
| `update_note` | Edit a note's body and/or `data` |
| `create_task` | Task on any entity |
| `list_tasks` | Filter tasks by status and assignee |
| `complete_task` | Mark a task done |
| `update_task` | Partial task edit (title, description, status, due date, assignee, `data`) |
| `relate` | Add a typed edge between two entities (relationship graph) |
| `timeline` | Recent events for one entity |
| `describe_schema` | Return the full entity/field/event manifest |
| `memory_list_connectors` | Enabled memory connectors on this deployment |
| `memory_recall` | Fan-out recall across DocDeploy / Supermemory / GBrain / … |
| `memory_link` | Cross-link a memory id with a CRM entity |
| `memory_trace` | List all memories linked to one CRM entity |
| `ingest` | Normalize CSV / JSON / vCard / text and land it as CRM rows |

Lead tools (`create_lead`, `search_leads`, `update_lead`, `convert_lead`) are listed
in [MCP_PARITY.md](./MCP_PARITY.md).

### Update tool conventions

All `update_*` tools added for [#27](https://github.com/mrdulasolutions/NakatomiCRM/issues/27)
(`update_deal`, `update_task`, `update_note`, `update_product`, `update_lead`,
`update_line_item`) share one shape and the same code path as the REST `PATCH` routes
(`app/services/entity_patch.py`):

- Explicit, typed keyword arguments; omitted / `null` arguments are left unchanged.
- `data` is **merged** into the existing object by default; a `null` value removes that
  key. Pass `merge_data=false` to replace the whole object (REST `PATCH` replaces).
- `clear_fields=["amount", …]` sets nullable columns to `null` explicitly.
- Same scopes as REST (`deals:write`, `tasks:write`, `notes:write`, `products:write`,
  `leads:write`; products and line items also require an owner/admin/member key role).
- Emits the same `<entity>.updated` event (timeline + audit log + webhooks) with a
  per-field `changes` diff where REST has one. Line items emit `deal.line_item_updated`.
- `update_deal(status=…)` mirrors REST (sets `closed_at`, emits `deal.won`/`deal.lost`)
  but does not move the stage; use `move_deal_stage` / `advance_deal` for pipeline moves.

`update_contact` / `update_company` keep their original `updates: dict` signature.

### Pipeline delete and update

`update_pipeline` and `delete_pipeline` share their rules with `PATCH /pipelines/{id}` and `DELETE /pipelines/{id}`. Both need `pipelines:write`. Update allows an owner, admin, or member key. Delete allows owner or admin only (the same gate as the existing delete route; it does not require `pipelines:delete`).

`update_pipeline` parameters:

| Parameter | Meaning |
| --- | --- |
| `pipeline_id` | Required. |
| `name`, `slug`, `is_default`, `data` | Omitted values stay unchanged. `slug` must be unique in the workspace, including slugs held by soft-deleted pipelines. `data` replaces the object. `is_default=true` clears the flag on every other pipeline. |
| `stages` | The full set of stages to keep. Each entry may include `id`, `name`, `slug`, `position`, `probability`, `is_won`, `is_lost`. Unknown keys are rejected. |
| `stage_reassignments` | Required only when a removed stage still has deals. |

Stage edits:

- Pass `id` to change an existing stage. That is required when renaming its slug. Without `id`, `slug` matches the current slug, and a slug that matches nothing is added (`name` and `slug` required).
- Omitted fields on an existing stage stay as they are. An omitted `position` on a new stage appends it.
- Stages left out of `stages` are removed.
- A removed stage that still has deals, including already soft-deleted deals, is refused until `stage_reassignments` names where those deals go. Use `from_stage_id` or `from_stage_slug`, plus `to_stage_id` or `to_stage_slug`. Leave `to_pipeline_id` unset to land on a stage that remains on this pipeline (including one added in the same call). Set `to_pipeline_id` to move the deals to another active pipeline in the workspace.
- Active deals moved onto a won or lost stage get the same status and `closed_at` update as `move_deal_stage`.

`delete_pipeline` parameters:

| Parameter | Meaning |
| --- | --- |
| `pipeline_id` | Required. |
| `reassign_pipeline_id`, `reassign_stage_id` | Both required together. Moves every deal row, including already soft-deleted deals, onto that stage, then hard-deletes the pipeline and its stages. |
| `force` | Soft-deletes the pipeline when deal rows still reference it. Do not combine with reassign. |

What `force` does to deals: it does **not** hard-delete them. `deals.pipeline_id` and `deals.stage_id` are `ON DELETE RESTRICT`, so the pipeline row cannot be removed while a deal points at it, and pipelines follow the same soft-delete column as deals.

- No deal rows: the pipeline and its stages are hard-deleted whether or not `force` is set. `mode` is `hard`.
- Deal rows, and neither reassign nor `force`: the call refuses with a count and sample deal ids.
- Reassign: deals move, then the pipeline and stages are hard-deleted. `mode` is `hard`.
- `force=true`: every active deal is soft-deleted (`deleted_at`, plus `deal.deleted` with `hard: false`). The pipeline is soft-deleted and dropped from `list_pipelines`, and `is_default` is cleared. Stage rows stay so those deals can be recovered. `mode` is `soft`. The slug stays reserved until a later reassign-or-empty delete hard-deletes the pipeline.

Neither path promotes a new default. The result includes `was_default` when the deleted pipeline had been the default. Both paths write `pipeline.deleted` or `pipeline.updated` to the timeline and the audit log. Moved deals also get `deal.stage_changed`.

## Downloadable workspace exports

When a human requests a workspace ZIP, call `export_workspace_zip` with the
target `railway`, `vps`, or `local`. Return the browser download URL only to the
intended recipient. It expires after 10 minutes. The tool requires a dedicated
export-enabled credential or explicit owner/admin OAuth consent for `mcp:export`.
Optional attachment bytes require `files:read`.

## Claude Desktop (custom connector, OAuth)

Open *Settings → Connectors → Add custom connector*:

- **Name:** Nakatomi
- **URL:** `https://your-app.up.railway.app/mcp`  
  (trailing slash optional — bare `/mcp` is rewritten server-side so clients
  that skip POST redirects still work)
- **Auth:** `Authorization: Bearer nk_…` (workspace API key from
  `POST /workspace/api-keys` or the welcome/bootstrap flow). JWT alone is not
  enough for MCP tools.
- **Do not** point the connector at the site root (`https://…railway.app/`) —
  that only serves the welcome/discovery page and returns **405** on POST.

Click *Connect*. Claude opens a browser tab, the Nakatomi login page
appears, you sign in with your Nakatomi account, pick a workspace
if you're in more than one, and consent. Claude stores the tokens.

No header to paste — Claude Desktop's connector UI doesn't expose that
field. It discovers our OAuth endpoints via `/.well-known/oauth-authorization-server`
and handles the PKCE flow itself.

## Cursor

Cursor's MCP config lives at `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "nakatomi": {
      "url": "https://your-app.up.railway.app/mcp",
      "headers": {
        "Authorization": "Bearer nk_your_key_here"
      }
    }
  }
}
```

## Claude Code

```json
{
  "mcpServers": {
    "nakatomi": {
      "type": "http",
      "url": "https://your-app.up.railway.app/mcp",
      "headers": {
        "Authorization": "Bearer nk_your_key_here"
      }
    }
  }
}
```

Drop this into `~/.claude/mcp_servers.json` (or the equivalent settings file for
your Claude Code version) and restart.

## Claude Agent SDK

```python
from anthropic import Anthropic

client = Anthropic()
# Connect to Nakatomi via the MCP connector in agent configuration.
# Consult the SDK docs for the current connector config schema.
```

## Local usage (no Railway)

If you're running Nakatomi locally with `docker compose up`, the MCP URL is
`http://localhost:8000/mcp`. Seed a key with `./install.sh --seed you@example.com`
and use it as the bearer.

## Tips

- **Always start with `describe_schema`** if your agent hasn't interacted with
  this workspace before. It returns the authoritative shape of every entity.
- **Prefer `external_id`** for idempotent upserts from automation. Re-runs
  become safe.
- **Use `relate` liberally.** A rich relationship graph means better downstream
  reasoning. Typical edges: `contact --works_at--> company`, `contact
  --decision_maker--> deal`, `company --partner_of--> company`.
- **`timeline` is your memory.** Before acting on an entity, call `timeline`
  and review the last N events. Avoids redundant updates.
