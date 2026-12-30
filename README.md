# ReqogniLoom

**AI-native requirements and test management for systems engineering.**

## What is ReqogniLoom?

ReqogniLoom is an AI-integrated requirements management and test case tracking system designed for organizations ranging from simple project management to complex systems engineering workflows. Built on Django, React 19, and PostgreSQL, ReqogniLoom provides scalable artifact-based traceability, workflow automation, and intelligent integration points for large language models.

Whether you're managing a small backlog or orchestrating a multi-level systems architecture with MBSE-style decomposition, ReqogniLoom adapts to your rigor level and integrates seamlessly with your LLM tools.

## Deploy This (For AI Agents)

> Human reader? Skip to [How to Start](#how-to-start) for the annotated walkthrough. This block is self-contained — an agent that reads only this section can deploy the system unattended.

This runs published GHCR images directly. **A full `git clone` is not required** — every service
in the production compose file runs a stock upstream or published `ghcr.io/popoboxxo/...` image
with nothing repo-tracked bind-mounted in, so a consumer only needs 2 files:

```bash
mkdir reqogniloom && cd reqogniloom
RAW=https://raw.githubusercontent.com/Popoboxxo/ReqogniLoom/main

mkdir deploy
curl -fsSL -o deploy/docker-compose.yml "$RAW/deploy/docker-compose.yml"
curl -fsSL -o .env.example "$RAW/.env.example"
cp .env.example .env

# Required — production mode refuses to start without these (no defaults):
#   SECRET_KEY, AUTH_JWT_SECRET, FIELD_ENCRYPTION_KEY, DB_PASSWORD, DB_APP_PASSWORD
python3 -c "import secrets; print(secrets.token_urlsafe(64))"                                # → SECRET_KEY, AUTH_JWT_SECRET (run twice, once per value)
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"   # → FIELD_ENCRYPTION_KEY
# Edit .env: paste the 3 generated values, set DB_PASSWORD/DB_APP_PASSWORD, and set
# SYSTEM_ADMIN_PASSWORD if you want an admin user auto-created on first start (optional).

docker compose -f deploy/docker-compose.yml --project-directory . up -d
docker compose -f deploy/docker-compose.yml --project-directory . ps       # wait for "healthy"
curl -sf http://localhost:8001/health/                                    # {"status":"ok",...} = fully up
curl -s http://localhost:8001/health/ | jq .advisory.django_env           # != "production" = dev overlay active
```

Facts, not narrative:
- No build step, no application source, no repo bind-mounts at all: every service pulls a
  prebuilt image — `ghcr.io/popoboxxo/reqogniloom-backend`/`-frontend` for our own two, stock
  `pgvector/pgvector:pg16`/`redis:8-alpine` (and, if the `honcho` profile is enabled,
  `ghcr.io/plastic-labs/honcho`) for the rest. The pgvector extension the `postgres` service needs
  is created by the app's own `migrate` step (Django migration `0024_requirement_embedding.py`,
  run as the Postgres superuser), not by a mounted init script — nothing to fetch for it. A full
  `git clone` is only useful for local development (hot-reload) or modifying the code — see
  [How to Start](#how-to-start) below for that path.
- Need the slim variant (no Celery worker/beat, no backup sidecar, no Honcho)? Fetch
  `deploy/docker-compose.minimal.yml` instead of `docker-compose.yml` — same 2-file rule applies.
  Default to the full stack above unless a minimal deployment was explicitly requested.
- The compose file itself lives in `deploy/`, not the repo root you created above — run every
  `docker compose` call from that root directory with `--project-directory .`, which pins `.env`
  lookup to it. Full rationale: [`deploy/README.md`](deploy/README.md#required-flag---project-directory-).
- Endpoints after startup: Frontend `http://localhost:5173` (`FRONTEND_PORT`, default `5173`) · Backend REST/MCP `http://localhost:8001` (`BACKEND_PORT`, default `8001`). Both are overridable in `.env` — set them to distinct values when running a second instance on the same host.
- Default admin login: username `admin`, password = the `SYSTEM_ADMIN_PASSWORD` you set in `.env` before the **first** start. Provisioning is create-only — changing it later and re-running `up -d` does not reset an existing admin's password.
- `.env` is read at container **creation**, not live. `docker compose restart <service>` does **not** pick up a changed `.env` — re-run `up -d` instead (it recreates containers whose resolved config changed).
- Full command reference (dev hot-reload overlay via a full clone, Honcho memory backend, troubleshooting, production hardening, reverse-proxy config): **[`deploy/README.md`](deploy/README.md)** (also written to be followed unattended by an AI agent) and the [Production Deployment](#production-deployment) section below.

## Features

### Core Capabilities
- **Requirements Management** — Create, organize, and manage requirements with workflow states and categorization
- **Architecture Elements** — Model systems engineering structures (MBSE-compatible)
- **Testcase Management** — Attach test cases to requirements and track coverage
- **Traceability** — Automatic and manual linking between requirements, architecture elements, and test cases (11 core link types: derives-from, decomposes, refines, allocated-to, verifies, mitigates, satisfies, realizes, decides, references, diagram-ref; tenant-extensible catalog)
- **Baselines & Snapshots** — Capture and compare system states across time
- **Visual Artifact Diff** — Side-by-side and unified field-level change highlighting for requirements, architecture elements, and test cases
- **History Endpoint** — Full audit trail per artifact (GET /api/v1/requirements/{id}/history/)
- **PDF Report Export** — Generate Requirement Documents and Traceability Matrices as PDF with metadata
- **Test Run Tracking** — Test-Run-Protokollierung with bulk result ingestion via REST and MCP
- **CSV Bulk Import** — Atomic CSV import for Requirements, ArchitectureElements, and TestCases
- **API-Key Management** — Create, list, and revoke API keys for CI/CD integration
- **Workflow Automation** — Configurable requirement states and transitions
- **Editable Document View** — `/documents/:id` renders a Document's Markdown body as numbered chapters with a table of contents, marks each field editable or locked, and saves either one field (`If-Match` optimistic lock) or a collected batch (all-or-nothing, up to 100 entries). `?format=markdown` exports exactly the reading state; a print stylesheet keeps the page usable on paper. Limits and the per-field write rules: [`docs/features/document-reading-view.md`](docs/features/document-reading-view.md)
- **Connection View: Two Trees** — `/connections` shows the requirement tree and the architecture tree side by side with one allocation edge per requirement, a text label on every row, keyboard allocation, and a filter bar — `docs/features/connection-view-trees.md`

### AI Integration
- **MCP Server** — native Model Context Protocol server; 52 tool-group prefixes (admin, adr, ai_derivation, allocation, architecture, artifact, attribute_catalog, attribute_definition, attribute_migration, audit, baseline, change_request, comment, context, create_form_definition, diagram, document, events, glossary, goal, group, icd, interview, issue, link_type, main_goal, memory, metrics, milestone, needs, permissions, preference, prompt_template, prompt_variable, quality, reaction_rule, requirement, requirement_bundle, review, risk, saved_view, suggestion, summary, test, test_plan, tool, traceability, tree_display_config, user, work_item, workspace, workflow_default), 380 individual tools — measured from `tools/list`; see `docs/api/MCP-SURFACE.md` for the count and how to re-derive it, and `docs/agent-templates/tool-manifest.json` for the machine-readable manifest. For Claude Desktop, Cursor, and other MCP-capable LLM platforms
- **LLM Adapter** — Pluggable providers: Anthropic, OpenAI, Ollama (local), Azure OpenAI, opencode_go, or mock mode (default, no external calls)
- **AI Derivation** — Configurable prompts to intelligently decompose Stakeholder Needs into System Requirements
- **Semantic Glossary & Linking** — Intelligent requirement matching and terminology suggestions
- **AI Long-Term Memory** — Two-tier memory (per-workspace + per-user tenant-wide) consolidated from interview interactions; self-hosted by default (in-process `sentence-transformers` embeddings, Postgres/pgvector storage), with Ollama/OpenAI embeddings and an external Honcho backend as opt-in alternatives. Cross-workspace search scope and a semantic (RRF-fused) search pass round out the existing full-text search. Managed via a per-workspace on/off toggle (Workspace Settings) and the `memory.query`/`memory.list`/`memory.forget` MCP tools — no system-wide admin dashboard for browsing individual memory entries yet (v1 scope, see `docs/superpowers/plans/2026-08-24-ai-memory-and-search.md`)

### Enterprise Features
- **Multi-Tenancy** — Row-level security with automatic tenant isolation
- **Configurable Rigor** — 3 presets (minimal, standard, extended) adapt complexity to your team
- **Terminology Profiles** — Switch between dev-mode and systems engineering terminology
- **Audit Logging** — Complete activity history for compliance and debugging
- **Internationalization** — German and English interfaces
- **System & Workspace Banners** — Dismissible, Markdown-rendered notice banners at global (System Admin) and per-workspace (Workspace/System Admin) scope, with 4 severity levels and session-scoped dismissal; also shown on the login page

### Developer Experience
- **REST API** — Full-featured /api/v1/ with JWT authentication, 20+ ViewSets/APIViews, OpenAPI 3.0 schema (drf-spectacular)
- **Type-Safe Frontend** — React 19 + TypeScript (strict) + Vite; unified page-header/list-toolbar/artifact-row/empty-state pattern across artifact types, shared `Dialog` primitive (focus-trap, keyboard nav), Trace-Spine derivation-chain navigator, ARIA-compliant virtualized tree — see [`docs/UI_KONZEPT.md`](docs/UI_KONZEPT.md) for the design system rationale
- **Comprehensive Tests** — pytest backend suite (1260 test files) + Vitest frontend unit tests (504 test files) + Playwright E2E suite (103 spec files, 4 CI shards)
- **Docker Compose** — self-hosted stack (ADR-08) with dedicated migrate/backup services

## System Architecture

ReqogniLoom follows a strict **Single-Entry-Point Pattern** (ADR-01): both the REST API and the native MCP server are thin transport adapters that call into the *same* Layer 2 `application/` domain services — there is no parallel business logic. Layer 0 (`persistence`, `auth_tenancy`, `presets`, `audit`) provides tenant-isolated storage (Row-Level Security, ADR-03); Layer 1 hosts the core engines (LLM adapter, traceability, workflow, baseline, diagram/ICD).

```mermaid
graph TD
    subgraph FE["Frontend — React 19 + TypeScript SPA"]
        UI["components/ (pages, Trace-Spine, Dialog)"]
        CTX["context/ (state)"]
        APICLIENT["api/ (Axios client, JWT injection)"]
        UI --> CTX --> APICLIENT
    end

    EXT["AI Assistant<br/>(Claude Desktop, Cursor, ...)<br/>or CI Pipeline"]

    subgraph L3["Layer 3 — Integration (transport only)"]
        REST["REST API<br/>DRF, 20+ ViewSets/APIViews<br/>JWT Auth + OpenAPI"]
        MCP["MCP Server<br/>JSON-RPC 2.0<br/>52 tool-group prefixes, 380 tools"]
    end

    subgraph L2["Layer 2 — Application (Single Entry Point, ADR-01)"]
        APP["application/ domain services<br/>Requirement, Architecture, TestCase,<br/>TraceLink, Baseline, Workflow, ..."]
    end

    subgraph L1["Layer 1 — Core Engines"]
        LLM["llm_adapter"]
        TRACE["traceability"]
        WF["workflow"]
        BASE["baseline"]
        DIAG["diagram / icd / se_metrics"]
    end

    subgraph L0["Layer 0 — Foundation"]
        PERSIST["persistence (PostgreSQL / Django ORM)"]
        AUTH["auth_tenancy (JWT, RBAC, Row-Level Security)"]
        PRESET["presets (Rigor: minimal/standard/extended)"]
        AUDIT["audit (Audit Log)"]
    end

    APICLIENT -->|"HTTPS + JWT"| REST
    EXT -->|"JSON-RPC 2.0 + X-API-Key: reqlo_..."| MCP

    REST --> APP
    MCP --> APP
    APP --> LLM
    APP --> TRACE
    APP --> WF
    APP --> BASE
    APP --> DIAG
    APP -.->|"reads rigor config"| PRESET
    LLM --> PERSIST
    TRACE --> PERSIST
    WF --> PERSIST
    BASE --> PERSIST
    PERSIST --> AUTH
    PERSIST --> AUDIT
```

**V-Model Traceability:** ReqogniLoom follows a V-Model decomposition (L0 stakeholder needs → L1 system requirements → L2 subsystems → L3 components → L4 presentation), with full REQ traceability from stakeholder needs down to test cases.

**Feature catalog:** [`docs/FEATURE_CATALOG.md`](docs/FEATURE_CATALOG.md) — every artifact type, function area, REST route, MCP tool and UI route on one generated page, so a human or an agent can verify a single function with one lookup. It is rendered from the code by `scripts/generate_feature_catalog.py` and drift-gated in CI (`--check`), so it cannot go stale silently.

### Integration Data Flow

How an external AI assistant (via MCP) and a CI pipeline (via REST) reach the same application layer and database:

```mermaid
sequenceDiagram
    participant Assistant as AI Assistant (Claude Desktop / Cursor)
    participant CI as CI Pipeline / curl script
    participant MCP as MCP Server (/mcp/)
    participant REST as REST API (/api/v1/)
    participant APP as Application Services (Layer 2)
    participant DB as PostgreSQL (tenant-scoped via RLS)

    Assistant->>MCP: JSON-RPC 2.0 call, header X-API-Key: reqlo_...
    MCP->>APP: invoke domain service method
    APP->>DB: query / write (tenant context active)
    DB-->>APP: result
    APP-->>MCP: domain object
    MCP-->>Assistant: JSON-RPC 2.0 result

    CI->>REST: POST /api/v1/auth/login/ (username + password)
    REST-->>CI: JWT token
    CI->>REST: GET/POST ... (Authorization: Bearer token)
    REST->>APP: invoke domain service method
    APP->>DB: query / write (tenant context active)
    DB-->>APP: result
    APP-->>REST: domain object
    REST-->>CI: JSON response
```

**Services (production `deploy/docker-compose.yml`):** `postgres` (PostgreSQL 16 + pgvector) · `postgres-backup` (scheduled `pg_dump`) · `redis` (Celery broker/cache) · `migrate` (one-shot migrations + self-init: admin user, base workspace, default workflows) · `backend` (Django, container :8000, host :8001) · `celery` (async worker) · `celery-beat` (periodic tasks) · `frontend` (React + nginx, published on :80). `deploy/docker-compose.override.yml` swaps `frontend`/`backend` into hot-reload dev mode (via `make up`, see below). Only need Postgres + Django + Frontend (no async tasks, no backup)? Use `deploy/docker-compose.minimal.yml` instead. Want the optional Honcho memory backend too? Add `--profile honcho` to the full-stack command (starts nothing extra without the flag).

All deployment-example compose files live under [`deploy/`](deploy/) — see **[`deploy/README.md`](deploy/README.md)** for the exact, copy-pasteable commands (also written to be followed unattended by an AI agent doing an automated deployment). The walkthrough below is the human-readable long form of the same thing.

## How to Start

### Prerequisites
- Docker Desktop or Docker Engine, with Docker Compose >= 2.24.4
  (`docker compose version`) — the dev overlay needs the `!override` merge tag
- Node.js 18+ (for E2E tests only; Vite dev server runs in container)
- Git
- 4+ GB available RAM

### 1. Clone and Build

```bash
git clone https://github.com/Popoboxxo/ReqogniLoom.git
cd ReqogniLoom
make build
```

### 2. Configure Secrets (REQUIRED)

The repository ships a setup script for this step — it copies `.env.example` to `.env`, fills in
every `CHANGE-ME` placeholder (`SECRET_KEY`, `AUTH_JWT_SECRET`, `DB_PASSWORD`, `DB_APP_PASSWORD`,
`SYSTEM_ADMIN_PASSWORD`, `FIELD_ENCRYPTION_KEY`), sets the file to mode 600 and prints only the
**names** of the generated keys, never a value:

```bash
bash scripts/setup.sh --check-ports
```

`--check-ports` also verifies that `BACKEND_PORT` (default 8001) and `FRONTEND_PORT` (default 5173)
are free and exits with code 2 (naming the port) if another stack already holds one — override the
port in `.env` and run it again. Re-running the script is safe: it only replaces values that still
carry the `CHANGE-ME` marker, so anything you edited by hand stays untouched. If it has to modify an
existing `.env`, the backup is written **outside** the repository
(`${XDG_STATE_HOME:-$HOME/.local/state}/reqogniloom/env-backups/`), never as a `.env.bak` next to it.

**Manual alternative** (if you prefer to generate the values yourself):

```bash
cp .env.example .env

# Generate SECRET_KEY (Django)
python3 -c "import secrets; print(secrets.token_urlsafe(64))"

# Generate AUTH_JWT_SECRET (JWT signing)
python3 -c "import secrets; print(secrets.token_urlsafe(64))"

# Generate FIELD_ENCRYPTION_KEY (encrypts stored LLM API keys at rest)
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

# Edit .env and fill in all three (plus DB_PASSWORD / DB_APP_PASSWORD / SYSTEM_ADMIN_PASSWORD):
# SECRET_KEY=<value-from-above>
# AUTH_JWT_SECRET=<value-from-above>
# FIELD_ENCRYPTION_KEY=<value-from-above>
vim .env
```

**Why this is required:** `SECRET_KEY`, `AUTH_JWT_SECRET`, and `FIELD_ENCRYPTION_KEY` are critical for security and are not defaulted in production (production is the `settings.py` default when `DJANGO_ENV` is unset; the dev overlay sets `DJANGO_ENV=development`). `DB_PASSWORD`/`DB_APP_PASSWORD` also need real values before first start. `SYSTEM_ADMIN_PASSWORD` is different — leaving it empty does not stop the stack from starting, it only skips auto-creating the admin user (see step 5) — but set it too unless you plan to create the admin another way (see `.env.example` for the full annotated list).

### 3. Start the Stack

```bash
make up
```

(`make up` starts the full stack with the dev hot-reload override applied. For the plain
production stack without hot-reload, or the slim minimal stack, see
[`deploy/README.md`](deploy/README.md) for the exact `docker compose` invocations.)

The one-shot `migrate` service runs first (`backend`/`celery`/`celery-beat` wait for it via `depends_on: service_completed_successfully`). It applies migrations **and** self-initializes a fresh database on first run: base tenant, base workspace, admin user, and default workflow/permission definitions (`application/self_init.py`, triggered via a `post_migrate` signal) — no manual `migrate`/seed step is needed for a first start. Wait for `backend` and `frontend` to report healthy; open a new terminal for the next step.

### 4. Verify the Database Was Initialized

```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . ps
# migrate should show "Exited (0)"; postgres/redis/backend/celery/celery-beat/frontend should show "Up (healthy)"
```

If you ever need to (re-)run migrations manually (e.g. after pulling new model changes without recreating the stack):

```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . run --rm migrate
```

### 5. Access with Default Admin User

Self-init creates the admin user automatically on first start if `SYSTEM_ADMIN_PASSWORD` is set (uses `SYSTEM_ADMIN_USERNAME`/`SYSTEM_ADMIN_EMAIL` defaults otherwise). Provisioning is create-only — an admin who later changes their password via the UI keeps it across restarts.

**Default credentials** (if not overridden in `.env`):
- **Username:** `admin`
- **Email:** `admin@demo.local`
- **Password:** Set via `SYSTEM_ADMIN_PASSWORD` in `.env`. If left empty on a fresh database, admin provisioning is skipped (logged, not fatal — the stack still starts) until you set it and re-run `migrate`

To override the default admin credentials, edit `.env` before starting the stack:

```bash
# In .env (before `make up`)
SYSTEM_ADMIN_USERNAME=my_admin
SYSTEM_ADMIN_EMAIL=my_admin@example.com
SYSTEM_ADMIN_PASSWORD=my_secure_password
```

The bootstrap process is idempotent — it creates the admin user only if it does not exist. Subsequent restarts do not modify the password.

### 6. (Optional) Seed Demo Data

To provision the demo tenant, workspace and admin user (plus their default workflow and
attribute definitions) with example requirements, architecture elements and test cases:

```bash
# Provisions demo tenant/workspace/admin (idempotent — safe to re-run)
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . exec backend python3 manage.py seed_demo
```

`seed_demo` uses the password from `SYSTEM_ADMIN_PASSWORD` (or the legacy `DEMO_ADMIN_PASSWORD`).
Its built-in demo password is only used with the explicit opt-in
`SEED_DEMO_ALLOW_DEFAULT_PASSWORD=1` — regardless of `DEBUG`, so a dev stack cannot silently fall
back to a known credential; without an env password and without the opt-in the command refuses to
run. The opt-in is **test only** and is never set by the production compose file.

**Override demo admin password** (for development only):
```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . exec -e SYSTEM_ADMIN_PASSWORD="new-password" backend python3 manage.py seed_demo --reset-password
```

Re-running `seed_demo` is safe (idempotent); it skips artifacts that already exist.

### 7. Access the Application

- **Frontend:** http://localhost:5173
  - **Default credentials:** username=`admin`, password: set via `SYSTEM_ADMIN_PASSWORD` environment variable (or as configured in `.env` via `SYSTEM_ADMIN_*`)
- **API:** http://localhost:8001/api/v1/ (`BACKEND_PORT`, default `8001`)
  - **Log in:** `POST /api/v1/auth/login/` sets the httpOnly cookies
    `reqogniloom_access` and `reqogniloom_refresh` plus a `csrftoken` cookie. The
    tokens are deliberately not readable from JavaScript, and the `token` field
    the body still carries is **deprecated** (#696) — do not store it.
    ```bash
    curl -s -c cookies.txt -X POST http://localhost:8001/api/v1/auth/login/ \
      -H "Content-Type: application/json" \
      -d '{"username":"admin","password":"your-password"}'
    # → {"user": {...}, "tenant_id": "...", "roles": ["admin"], ...}
    #   + Set-Cookie: reqogniloom_access / reqogniloom_refresh / csrftoken
    ```
  - **Two-step login (MFA):** with `MFA_STAFF_ENFORCEMENT=required` (or
    `optional` plus an enrolled device) the call above authenticates nothing and
    sets no cookie — it answers
    `{"mfa_required": true, "mfa_challenge": "<signed challenge>", "methods": ["totp", "recovery_code"]}`.
    Finish it with the challenge and a TOTP code (or a `recovery_code`):
    ```bash
    curl -s -c cookies.txt -X POST http://localhost:8001/api/v1/auth/login/mfa/ \
      -H "Content-Type: application/json" \
      -d '{"mfa_challenge":"<from step 1>","code":"123456"}'
    ```
  - **Use the session:** send the cookies, and on unsafe methods the CSRF token
    as `X-CSRFToken` (read from the `csrftoken` cookie):
    ```bash
    CSRF=$(awk '$6 == "csrftoken" {print $7}' cookies.txt)
    curl -s -b cookies.txt -H "X-CSRFToken: $CSRF" \
      http://localhost:8001/api/v1/workspaces/
    ```
    > **Note:** `tenant_id` identifies the tenant (RLS isolation boundary), it is
    > **not** the `workspace_id` most CRUD endpoints require as a query parameter.
    > Fetch available workspaces via `GET /api/v1/workspaces/` and use the
    > returned `id` as `workspace_id`.
  - **Validate session:** `GET /api/v1/auth/me/` returns the authenticated user
  - **OpenAPI:** schema at http://localhost:8001/api/schema/ (YAML; JSON via the
    `Accept` header or `GET /openapi.json`), Swagger UI at
    http://localhost:8001/api/schema/swagger-ui/, ReDoc at
    http://localhost:8001/api/schema/redoc/
- **Admin Panel:** http://localhost:8001/admin/
  - Same credentials as frontend

### 8. (Optional) Configure LLM Provider

By default, ReqogniLoom runs in **mock mode** (no actual LLM calls). To enable AI features:

```bash
# Stop the running stack
make down

# Set environment variables and restart
LLM_PROVIDER=anthropic LLM_API_KEY=sk-ant-... make up
```

**Supported Providers** (`backend/llm_adapter/providers.py`):
- `anthropic` — Claude API (set `LLM_API_KEY`, `LLM_MODEL`)
- `openai` — OpenAI API (set `LLM_API_KEY`, `LLM_MODEL`)
- `ollama` — Local Ollama instance (set `LLM_BASE_URL`, default `http://localhost:11434`, and `LLM_MODEL`)
- `azure` — Azure OpenAI (set `LLM_API_KEY`, `LLM_BASE_URL` to the resource endpoint, `LLM_MODEL` to the deployment name)
- `opencode_go` — opencode/go-backed provider (see `.env.example` for its variables)
- `mock` — Dry-run mode, no API calls (default)

See `.env.example` for all available configuration options and per-provider examples.

#### `opencode_go` — the required `x-opencode-session` header

The **Zen-Go / `opencode_go`** endpoint is not a plain OpenAI-compatible API: it
rejects every server-side request that does not carry the mandatory
`x-opencode-session` header, answering

```
400 {"type":"error","error":{"type":"MissingSessionID","message":"Request is missing x-opencode-session …"}}
```

The header value comes from the `LLM_OPENCODE_SESSION` environment variable
(read in `backend/llm_adapter/providers.py`). **If that variable is unset, the
provider sends no header and every LLM call fails** — decomposition, validation,
the consistency check and the memory dialectic all return a permanent 4xx with
nothing retried, while `/health`, the UI and deterministic memory reads stay
green. This is exactly the "healthy deployment, dead AI" trap: the failure is
invisible except at the provider boundary.

```bash
# .env — required for LLM_PROVIDER=opencode_go; use a STABLE per-deployment id
LLM_PROVIDER=opencode_go
LLM_OPENCODE_SESSION=reqogniloom-<instance>   # never leave empty / the .env.example placeholder
# Follow with `up -d`, NOT `restart`: .env is read at container creation.
```

`manage.py check` reports the missing variable as `llm_adapter.W003`, and the
unauthenticated readiness envelope surfaces it as `advisory.llm_provider_env =
"missing"` (HTTP 200 — one feature is dead, the service is not). The
container-level runbook, including the Honcho engine-module derivation of the
same header (#1050/#1051), is in
[`docs/DEPLOY_RUNBOOK.md § 3`](docs/DEPLOY_RUNBOOK.md#3-llm-provider-including-x-opencode-session-1050-1051).

### 8a. (Optional) Configure AI Memory & Embeddings

By default, ReqogniLoom runs fully self-hosted: `sentence-transformers` computes embeddings in-process inside the `backend`/`celery` containers (no extra service, no external API call), and memory entries are stored in this project's own Postgres via `pgvector`. No configuration is required to use the memory feature at its default settings.

```bash
# Optional: use Ollama for embeddings instead of the bundled sentence-transformers model
EMBEDDING_PROVIDER=ollama OLLAMA_BASE_URL=http://ollama:11434 make up

# Optional: use an external Honcho instance as the memory backend
MEMORY_BACKEND=honcho HONCHO_BASE_URL=https://your-honcho-instance.example.com make up
```

**Supported `EMBEDDING_PROVIDER`** (`backend/llm_adapter/embedding_service.py`): `sentence-transformers` (default, 384-dim) | `ollama` (768-dim) | `openai` (1536-dim) | `mock` (384-dim)
**Supported `MEMORY_BACKEND`** (`backend/memory/backends.py`): `pgvector` (default) | `honcho` (optional; `query`/`list`/`forget` are not yet implemented for this backend — `upsert` only)

⚠️ **Embedding dimension is part of the schema.** All pgvector columns default to `vector(384)`, sized from the `EMBEDDING_VECTOR_DIMENSIONS` environment variable (default `384`, matching the default provider). Selecting a provider with a different native width (`ollama` 768, `openai` 1536) **silently disables** embedding writes and semantic search for those columns until the schema is resized — the width guard skips them rather than erroring (this was issue #794). `manage.py check` reports the mismatch as `llm_adapter.W001`, and the first skipped write logs at WARNING.

To switch provider and width together (issue #826):

```bash
# .env
EMBEDDING_PROVIDER=ollama
EMBEDDING_VECTOR_DIMENSIONS=768      # sentence-transformers=384, ollama=768, openai=1536

python3 manage.py makemigrations      # emits AlterField for all five embedding columns
python3 manage.py migrate
python3 manage.py backfill_embeddings # pgvector cannot cast between widths
```

`manage.py verify_embedding_dimensions` compares the live DB columns against the configured provider and exits non-zero on a mismatch — a useful pre-deploy gate. Because pgvector cannot cast between widths, resizing discards existing vectors; the backfill regenerates them.

⚠️ `EMBEDDING_PROVIDER` is fixed per deployment for v1 — switching it later does not re-embed existing data. Use `python3 manage.py backfill_embeddings` (optionally `--force`) to (re)generate `Requirement`/`TraceLink`/`Icd` embeddings for rows that already exist; they are otherwise only written on create/update.

See `.env.example` for all variables and `deploy/docker-compose.override.example.yml` for the matching optional-service Compose stubs.

### 8b. Verify Installation

Check all services are running:

```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . ps
```

All containers should show `Up (healthy)` or `Up`.

### 9. Connect an MCP Client

ReqogniLoom exposes its MCP server over two transports: Streamable HTTP at
`/mcp/` (preferred when the client speaks it natively) and SSE at `/mcp/sse/`.
**Important:** you need an active API key (see Step 5 above). The credential is
always a `reqlo_` API key — never a JWT.

> **Per-client, one-command installs (German + English):** see
> [`docs/clients/`](docs/clients/README.md) — generated from
> `clients/registry.yaml` for Claude Code, Codex, OpenCode (V1 and V2), Kimi
> Code, Antigravity and Hermes. Each page carries the exact install command,
> the full configuration, the verification command and the pitfalls for the
> tested client version.

The shipped, verified configuration shape for the SSE clients is this
`.mcp.json` fragment — it is exactly what the Claude Code plugin ships:

```json
{
  "mcpServers": {
    "reqogniloom": {
      "type": "sse",
      "url": "${REQOGNILOOM_MCP_URL}/mcp/sse/",
      "headers": {
        "X-API-Key": "${REQOGNILOOM_API_KEY}"
      }
    }
  }
}
```

`${VAR}` is expanded by the client at config load, so the key never lands in
the file. Placeholder syntax differs per client (OpenCode uses `{env:VAR}`,
Codex `bearer_token_env_var`, Kimi Code `bearerTokenEnvVar`); the comparison
table is in
[`docs/clients/README.md`](docs/clients/README.md#placeholder-forms).

**stdio-only clients.** Claude Desktop and Cursor do not speak HTTP/SSE
natively; bridge them with `mcp-remote`, pinned to **0.16.0** (verified against
a live server on 2026-11-03; versions before 0.1.16 are affected by
CVE-2025-6514):

```json
{
  "mcpServers": {
    "reqogniloom": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote@0.16.0",
        "${REQOGNILOOM_MCP_URL}/mcp/",
        "--header",
        "X-API-Key:${REQOGNILOOM_API_KEY}"
      ]
    }
  }
}
```

## Manual MCP Test (curl)

Verify the MCP server responds correctly to tool calls:

```bash
# 1. Log in (cookie session — the body token is deprecated, see step 7 above)
curl -s -c cookies.txt -X POST http://localhost:8001/api/v1/auth/login/ \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"your-password"}'
# With MFA enforced this answers {"mfa_required": true, "mfa_challenge": ...};
# complete it via POST /api/v1/auth/login/mfa/ before continuing.

# 2. Create an API key for MCP
CSRF=$(awk '$6 == "csrftoken" {print $7}' cookies.txt)
API_KEY=$(curl -s -b cookies.txt -X POST http://localhost:8001/api/v1/api-keys/ \
  -H "X-CSRFToken: $CSRF" \
  -H "Content-Type: application/json" \
  -d '{"name":"manual-test"}' | jq -r .key)

# 3. List your workspaces (read tool, no Admin needed)
WORKSPACE_ID=$(curl -s -X POST http://localhost:8001/mcp/ \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $API_KEY" \
  -d '{"jsonrpc":"2.0","id":1,"method":"workspace.get_context","params":{}}' \
  | jq -r .result.workspaces[0].id)

# 4. Query requirements
curl -X POST http://localhost:8001/mcp/ \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $API_KEY" \
  -d "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"requirement.query\",\"params\":{\"workspace_id\":\"$WORKSPACE_ID\",\"limit\":5}}"

# 5. Server health check (no auth)
curl http://localhost:8001/mcp/
# → {"server":"ReqogniLoom MCP Server","protocol":"JSON-RPC 2.0","transports":["http","sse"],"version":"<VERSION>"}
# (HTTP status / liveness: `curl -sf http://localhost:8001/health/` — trailing slash required)
```

## Running Tests

ReqogniLoom has **1,400+ tests** across 4 layers. Run them based on what you need to verify.

### Quick Reference (Makefile)

The root `Makefile` provides single-command targets. `make test`/`make test-backend`/
`make test-frontend` run in their **own isolated Compose project** (`reqogniloom-test`) with
dedicated, disposable `postgres-test`/`redis-test` services — they do **not** need `make up` and
never touch a running dev/production stack (see #1387). Drop the test containers afterwards with
`make test-down`.

```bash
make test            # Backend (pytest) + Frontend (vitest) — the standard dev check. NO E2E.
make test-backend    # Backend unit + integration tests only (pytest)
make test-frontend   # Frontend unit tests only (vitest)
make test-down       # Remove the isolated test stack (postgres-test/redis-test)
make test-e2e        # Playwright E2E — SEPARATE, MANUAL ONLY (see warning below)
```

> **`make test` never runs E2E.** Playwright is intentionally excluded from `make test` (not even
> as a dependency). Unit + integration tests are fast and safe to run on every change; E2E is slow,
> resource-intensive, and must be triggered explicitly. See [End-to-End Tests](#end-to-end-tests-playwright).

The sections below document each layer manually (without Docker/Make) for fine-grained control.

### Prerequisites

```bash
# Database: ReqogniLoom tests require PostgreSQL.
# Option A (recommended): Use the running Docker stack's Postgres
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . up -d postgres
export DB_HOST=localhost   # Linux/macOS
# Windows PowerShell: $env:DB_HOST="localhost"

# Option B: Local PostgreSQL with a 'reqogniloom' database
createdb reqogniloom
export DB_HOST=localhost   # Linux/macOS
# Windows PowerShell: $env:DB_HOST="localhost"
```

### Backend Tests (pytest)

```bash
cd backend

# ALL backend tests (Django + pytest)
pytest -q

# With coverage report
pytest --cov=. --cov-report=term-missing --cov-report=html
# → open htmlcov/index.html

# By module (fast feedback during development)
pytest auth_tenancy -q          # RBAC, API-Key, Item-Permission, Tenant-Context
pytest mcp_server -q            # MCP tools, protocol, registry
pytest admin_ops -q             # Disaster Recovery
pytest application -q           # 16 ApplicationServices
pytest persistence -q           # Models, Tenancy, Migrations
pytest workflow -q              # Workflow + State-Lifecycle
pytest baseline -q              # Baseline + Diff

# Skip slow performance tests
pytest -m "not slow"

# Only the new MCP E2E suite (added 2026-06-28, 150+ tests)
pytest mcp_server/tests/test_e2e_all_tools.py -v
pytest mcp_server/tests/test_e2e_audit.py -v
pytest mcp_server/tests/test_e2e_sse_transport.py -v

# Single test by name
pytest -k "test_login_success" -v

# Reuse existing test database to speed up subsequent test runs (Recommended)
pytest --keepdb

# With Django check
python3 manage.py check && pytest -q
```

> **Warning:** It is highly discouraged to run `pytest` against the actual development database, as tests will truncate tables and delete your data. `pytest` automatically creates a separate `test_reqogniloom` database. Use `--keepdb` to persist this test database between runs.
> For End-to-End Tests (Playwright), the tests *do* run against the actual development environment.

**Status:** 7,100+ backend tests + 1,363 frontend tests passing; 274 E2E tests via Playwright (last verified 2026-09-10).

### Prompt Regression (promptfoo)

The rendered prompt of every entry in the prompt-slot registry is pinned by a
scenario in `backend/application/prompt_testing/cases/<slot>.yaml`. Regenerate
or validate the promptfoo configs (LLM-free, provider `echo`):

```bash
cd backend
python3 manage.py export_promptfoo_configs --check      # validate only, no writes
python3 manage.py export_promptfoo_configs --out /tmp/pf   # write one config per slot
```

`--check` is the gate that CI runs; it exits non-zero if a slot has no case
file, a declared placeholder stays unresolved, or a `{memory_context}` slot has
no filled-memory scenario. `--deep` additionally exports `llm-rubric`
assertions and is refused whenever `CI` is set — it needs a real provider, so
run it deliberately and locally. A new prompt slot must ship its case file in
the same PR; never merge a red case.

### Frontend Unit Tests (Vitest)

```bash
cd frontend
npm install                  # first time only
npm test                     # run tests (Vitest)
```

**Note:** If you encounter `Invalid URL` errors for API calls during tests, you may need to configure a base URL in your test environment or provide a mocked fetch setup.

### End-to-End Tests (Playwright)

> **⚠️ Separate, opt-in test layer.** E2E tests are **not** part of `make test` and never run
> automatically. They drive a real browser against the full running stack, take minutes to complete,
> and consume significant CPU/RAM. Run them **only** when you deliberately want to verify UI flows —
> e.g. before a release or after touching UI-critical code.

Wir nutzen Playwright im Frontend für robuste UI-Tests und zur Bereitstellung eines MCP-Servers (Model Context Protocol), damit LLMs die UI testen können. Die UI ist mit über 400 `data-testid`-Attributen extrem LLM-freundlich aufgebaut.

**Prerequisite:** the full stack must be running (`make up`), seeded with `seed_demo`
(see [6. (Optional) Seed Demo Data](#6-optional-seed-demo-data) above) **and** with the
`seed_toothbrush` fixture workspace, which `tests/toothbrush-syseng.spec.ts` requires — that spec
seeds a large ("Zahnbürste SysEng Demo") multi-level SysEng workspace (~880 requirements,
architecture tree, ICDs, test cases, ...) used to exercise the UI at realistic scale. Without it,
that spec fails fast with a clear "workspace not found" error naming the exact command to run:

```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . exec backend python3 manage.py seed_toothbrush   # idempotent, safe to re-run
```

CI (`.github/workflows/playwright.yml`) already runs this alongside `seed_demo` before every E2E
job; it is only missing when seeding a local dev stack by hand.

**Third prerequisite — global attribute definitions.** Every artifact editor renders its fields
from the tenant's `GlobalAttributeDefinition` rows; without them a run fails with "No global
attribute definition for `<ItemType>/<preset>`" on every editor spec (issue #947). `manage.py
bootstrap_attribute_definitions` seeds them, and `manage.py migrate` normally does it for you via
the REQ-188 `post_migrate` self-init (see `backend/application/self_init.py`) — that hook
provisions the tenant itself and then bootstraps its definitions in the same pass, so a correctly
configured stack has them automatically.

Two cases are why `CI` and `make test-e2e-reseed` still run the command explicitly:

- **No `SYSTEM_ADMIN_PASSWORD`.** The self-init only provisions when it may create the admin; with
  no password on a fresh database it logs "Self-init skipped ..." and returns early, so no tenant —
  and therefore no definitions — is created.
- **A swallowed failure.** The hook's own bootstrap call is wrapped in a `try/except` that only
  *logs* (it runs inside `post_migrate`, where raising would abort the whole migrate), so a green
  `migrate` does not by itself prove the definitions landed. The explicit, idempotent run makes the
  outcome observable instead of inferred.

It is also the recovery path for a database that predates the attribute-definition migrations (or a
restored stale dump):

```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . exec backend python3 manage.py bootstrap_attribute_definitions   # idempotent
```

All three prerequisites in one go: `make test-e2e-reseed`.

> **How to tell whether you need it:** if the editors render their fields, the definitions are
> there — nothing to do. The Playwright preconditions guard reports the miss explicitly either way
> (see below), so guessing is not necessary.

Playwright itself verifies the prerequisites before the first test
(`e2e/helpers/global-setup.ts` → `e2e/helpers/preconditions.ts`): frontend/backend reachability,
the `seed_demo` workspace, and the attribute definitions (the `seed_toothbrush` fixture only
produces a warning — `toothbrush-syseng.spec.ts` skips itself when it is absent). If one of the
three hard prerequisites is missing, the run aborts immediately with the exact command to fix it
instead of cascading into unrelated red specs. Nothing is seeded implicitly — the check only
reports.

#### Seed once, then run as often as you like

The suite is **idempotent against a persistently seeded stack** (issue #947): specs create their own
fixtures and clean them up, so repeated runs need no re-seed and nothing re-seeds behind your back.
Seeding is therefore an explicit step, never a hidden one — a `reseed` folded into every run would
mask exactly the state-dependency this suite was hardened against, and make a red run hard to
reproduce.

```bash
# ONCE, after `make up` (or whenever you want the three prerequisites re-applied):
make test-e2e-reseed

# AS OFTEN AS YOU LIKE — no re-seed between runs:
make test-e2e
```

`make test-e2e-reseed` runs `seed_demo`, `seed_toothbrush` and
`bootstrap_attribute_definitions` (all idempotent) and then smoke-tests the stack with one small
spec, so a broken seed surfaces there instead of mid-suite. The individual commands behind it:

```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . exec backend python3 manage.py seed_demo                    # idempotent
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . exec backend python3 manage.py seed_toothbrush              # idempotent
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . exec backend python3 manage.py bootstrap_attribute_definitions   # idempotent
```

CI (`.github/workflows/playwright.yml`) runs the same three commands before every E2E job. It calls
`bootstrap_attribute_definitions` explicitly as belt-and-braces rather than relying on `migrate`'s
`post_migrate` hook — that hook does normally seed the rows here (CI sets `SYSTEM_ADMIN_PASSWORD`),
but it also stays silent about its own failures by design, so the explicit idempotent call makes the
outcome observable (see the third prerequisite above).

> **Two more local-only pitfalls that read like app bugs but aren't** (found while triaging
> docs/SYSTEMAUDIT_2026-08-18.md BUG-17/B-SRCH-001 — both traced back to these, not to the app):
>
> 1. **Admin password mismatch.** `e2e/helpers/auth.ts` logs in as `admin` /
>    `admin12345` — the `seed_demo` default. If your local `.env` sets its own
>    `SYSTEM_ADMIN_PASSWORD` (as the production hardening guidance above recommends), every E2E
>    login fails with a plain 401 *before* the test's actual assertion ever runs — the symptom
>    (whatever the test was checking) looks unrelated to auth. Fix: either re-seed with the E2E
>    default (`docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml
>    --project-directory . exec -e SYSTEM_ADMIN_PASSWORD=admin12345 backend python3 manage.py
>    seed_demo --reset-password`), or set `E2E_ADMIN_PASSWORD=<your .env password>` when running
>    Playwright so `auth.ts` uses it instead.
> 2. **Backend port mismatch (fixed).** `deploy/docker-compose.yml` publishes the backend on host port
>    `8001`. The E2E helpers/specs' `BACKEND_URL` default now matches (`http://localhost:8001`),
>    so a local run no longer needs to pass it explicitly — only override it if your stack maps
>    the backend to a different host port (e.g. a local-only compose override to avoid port
>    clashes with other running stacks).

```bash
make test-e2e-reseed         # ONCE after `make up` (or if the stack drifted) — idempotent
make test-e2e                # full suite via Makefile (installs deps + runs Playwright)

# Or manually (BACKEND_URL only needed if your stack doesn't use the default 8001 — see pitfall 2 above):
cd e2e
npm install                  # first time only
npx playwright test          # full suite (~3 min)
npx playwright test tests/<spec>.ts   # one spec only (what a fix loop actually needs)
npm run test:e2e:ui          # interactive UI mode
npm run mcp:playwright       # starte Playwright MCP Server für LLM-Agenten
```

**Status:** Playwright Setup & MCP integriert.

#### Two modes: the reference run and the sharded speed run

There are exactly two ways to run the suite, and they are not interchangeable:

| Target | Mode | What it does |
|---|---|---|
| `make test-e2e` | **Reference / certification** | One stack, one serial Playwright invocation (`workers: 1`). This is the run that *decides* whether a change is green — it is what you quote in a release or a bug report. |
| `make test-e2e-sharded` | **Speed harness** | Starts `E2E_SHARDS` disposable stacks (default 2, hard cap 4), seeds each, and runs one `--shard=i/N` per stack in parallel, then tears every stack down. |

```bash
make test-e2e                                  # reference: ~86 min for the full suite
make test-e2e-sharded                          # 2 shards, whole suite
E2E_SHARDS=3 make test-e2e-sharded             # 3 shards (needs the RAM)
make test-e2e-sharded E2E_ONLY="tests/user-profile.spec.ts tests/search.spec.ts"
make test-e2e-sharded-clean                    # remove leftovers after a Ctrl-C
```

Why the sharded run is *not* the authority: each shard drives its **own** seeded
stack (`reqogniloom-shard-<i>-<runid>`, own ports `1811x`/`1911x`, own database
`reqogniloom_shard_<i>`). A spec that silently depends on state another spec
created earlier in the same stack would pass in the reference run and fail here,
or vice versa. Treat the sharded run as the fast feedback loop and the reference
run as the verdict.

**Sharding semantics (`--shard=i/N`).** Playwright distributes **test files**, not
individual tests, balanced by recorded file timings; each shard then runs its
share in file order with `workers: 1`. Two consequences:

- a suite of fewer files than shards cannot be split — shards beyond the file
  count are empty;
- an empty shard is a *false green*, not a pass. `scripts/e2e-sharded.sh` fails
  loudly on one (`EMPTY SHARD — no test was assigned`) instead of reporting
  success for work that never ran.

Guardrails the script enforces before starting anything: it refuses to run while
a previous run's `reqogniloom-shard-*` project is still up (clean it explicitly
with `E2E_SHARD_CLEAN=1` or `make test-e2e-sharded-clean`), it checks every host
port it wants, it estimates RAM against `MemAvailable` and refuses a run that
does not fit, and it never calls `docker system prune`. On **every** exit path —
success, failing test, Ctrl-C, SIGTERM — its trap removes exactly the projects
it created (by compose project label), drops this run's databases, and stops the
seed cluster, so no shard containers, networks or databases are left behind.

**Demo passwords.** Each seeded shard gets the repository's *public* demo admin
and MFA passwords. The runner does not restate them: it reads them from
`testing/e2e-shard.env.example` (their single documented origin, the same values
`seed_demo`, the compose files and `.env.example` use). An exported
`E2E_SHARD_ADMIN_PASSWORD` / `E2E_SHARD_MFA_PASSWORD` always wins, and the compose
files interpolate the same two variables — so the seeded rows and Playwright can
never disagree. Point the runner at a different file with
`E2E_SHARD_ENV_FILE`; remove that file and it fails loudly instead of guessing.

> **The seed is cached, not repeated.** `migrate` + `seed_demo` +
> `seed_toothbrush` (~880 artifacts) + `bootstrap_attribute_definitions` costs
> ~13 min per stack and parallel shards only *overlap* it, so it used to be the
> wall-clock floor of every run. Instead it is paid **once** into a template
> database, and each shard's database is a cluster-level copy
> (`CREATE DATABASE reqogniloom_shard_<i> TEMPLATE reqogniloom_e2e_seed_template`,
> measured **1–2 s** for a 36 MB template):
>
> | | wall clock |
> |---|---|
> | first run (builds the template) | one-off ~12–13 min + the shard work |
> | every later run | the shard work only |
>
> The template lives in its own long-lived project
> (`testing/docker-compose.e2e-seed.yml`, volume `reqogniloom-e2e-seed-data`) and
> is reused only while its stored **fingerprint** still matches the working tree:
> a sha256 over every `*/migrations/*.py` (path + content), the three seed
> command modules, and the demo admin/MFA passwords (they are baked into the
> seeded rows). Add a migration, edit a seed command or change the password and
> the next run rebuilds automatically — a stale fixture can never masquerade as
> a green run.
>
> ```bash
> E2E_SEED_TEMPLATE_REBUILD=1 make test-e2e-sharded   # rebuild even if it matches
> make test-e2e-sharded-drop-template                 # delete the cache (~13 min next run)
> E2E_SEED_TEMPLATE=0 make test-e2e-sharded           # bypass: full seed per shard
> ```
>
> Isolation is unchanged where it matters: one database per shard (a private
> copy), one compose project per shard, one redis per shard, one set of host
> ports per shard. What is shared is the database *server* process — the price of
> a 1 s clone instead of a 13 min seed.

> **Known gap:** E2E tests always run against a fixed `localhost` URL with a
> fresh login per test, so they can't catch bugs caused by a stale browser
> tab, a changed LAN IP (DHCP drift), or a tab left open across a backend
> restart. See [`e2e/TESTING.md`](e2e/TESTING.md#known-gap-stale-host--session-drift)
> for the symptom pattern and how to tell it apart from a real auth bug.

### Continuous Integration

**GitHub Actions is the only CI system** — there is no second pipeline (no
Woodpecker file in the repository). Definitions live in `.github/workflows/`.

`ci.yml` runs on every push and pull request with twelve jobs: `lint` (ESLint +
TypeScript), `backend-test` (pytest in four path-based sets — core, REST API,
MCP server, cross-cutting), `requirements-drift-check`, `agent-templates-test`,
`hermes-plugin-test`, `frontend-test` (Vitest), `dependency-audit` (npm +
pip-audit), `prompt-regression` (promptfoo), `workflow-lint` (actionlint),
`restore-smoke` (ADR-012), `nginx-headers-smoke`, and `secret-scan` (gitleaks,
working tree + full history + PR diff). E2E runs separately in `playwright.yml`
on four shards; images are published by `docker-publish.yml`.

`dependency-audit` is a dedicated job (one scan, one threshold, one place to
change it) running with `permissions: contents: read`:

- **Frontend:** `npm audit --audit-level=high` reads `frontend/package-lock.json`
  only (no `npm ci`, so no install-time lifecycle script runs). Critical/high
  advisories fail the job; moderate and below are reported in the job summary
  but do not block.
- **Backend:** a pinned `pip-audit` (`PIP_AUDIT_VERSION: 2.10.1`) is installed
  into a throwaway venv and runs `pip-audit -r backend/requirements.txt
  --strict` — the venv is never part of the audited set, and `--strict` turns an
  unresolvable dependency into a failure (fail-closed). Any finding fails; a
  moderate/low-only advisory is waived explicitly with `--ignore-vuln <ID>` plus
  a one-line justification, never with `|| true`.

Both JSON reports are uploaded as the `dependency-audit-reports` artifact even
when the gate is red (audit trail).

## Production Deployment

ReqogniLoom is designed for self-hosted deployment on Linux/Unix servers using Docker Compose. This section covers hardening the stack for production use.

### Prerequisites

- Docker >= 24.0 and Docker Compose >= 2.24.4 (the development overlay
  `deploy/docker-compose.override.yml` uses the `!override` merge tag)
- A Linux server (amd64) or macOS
- 8+ GB available RAM
- HTTPS reverse proxy (nginx, Traefik, etc.) or cloud load balancer

### Quick Start

1. **Clone and prepare:**

   ```bash
   git clone https://github.com/Popoboxxo/ReqogniLoom.git
   cd ReqogniLoom
   cp .env.example .env
   ```

2. **Configure .env** — critical for production:

   ```bash
   # Generate a strong Django SECRET_KEY:
   python3 -c "import secrets; print(secrets.token_hex(50))"
   
   # Edit .env and fill ALL CHANGE-ME fields:
   vim .env
   ```

   Key variables (see `.env.example` for the full annotated list):
   - `SECRET_KEY`, `AUTH_JWT_SECRET`, `FIELD_ENCRYPTION_KEY` — generate with Python (see [How to Start](#2-configure-secrets-required) above)
   - `DEBUG=False`, `DJANGO_ENV=production` — disable debug mode (production is the `settings.py` default; pin it if you want it explicit)
   - `ALLOWED_HOSTS` — your server hostname(s)
   - `CORS_ALLOWED_ORIGINS` — your exact frontend origin(s), never `*`
   - `DB_PASSWORD`, `DB_APP_PASSWORD` — strong passwords (32+ chars, random)
   - `SYSTEM_ADMIN_PASSWORD` — required for the admin account to be created on first start. For `seed_demo`, the production path is a set `SYSTEM_ADMIN_PASSWORD`; the only alternative is the test-only `SEED_DEMO_ALLOW_DEFAULT_PASSWORD=1` opt-in, which the production compose file deliberately never sets.
   - `LLM_PROVIDER` — leave as `mock` for core features without AI

3. **Build and start:**

   Production runs `deploy/docker-compose.yml` **without** the dev override — every command
   below needs `--project-directory .` since the compose files no longer live in the repo root
   (pins `.env` lookup and relative bind-mounts like `./backend`, `./docker/...` to the repo
   root instead of `deploy/`'s own directory). See [`deploy/README.md`](deploy/README.md) for
   the exact command reference.

   ```bash
   docker compose -f deploy/docker-compose.yml --project-directory . build
   docker compose -f deploy/docker-compose.yml --project-directory . up -d
   ```

4. **Database initialization is automatic:**

   The one-shot `migrate` service runs migrations and self-initializes the base tenant, workspace, admin user, and default workflows (`application/self_init.py`) before `backend`/`celery`/`celery-beat` start — no manual step needed. Optionally seed demo data afterwards:

   ```bash
   docker compose -f deploy/docker-compose.yml --project-directory . exec backend python3 manage.py seed_demo
   ```

5. **Verify all services:**

   ```bash
   docker compose -f deploy/docker-compose.yml --project-directory . ps
   # migrate: Exited (0); postgres/postgres-backup/redis/backend/celery/celery-beat/frontend: Up (healthy) or Up
   ```

### Architecture

```mermaid
graph LR
    subgraph Host["Docker Host"]
        FE["frontend<br/>React + nginx<br/>host :80 → container :8080"]
        BE["backend<br/>Django REST + MCP<br/>host :8001 → container :8000"]
        MIG["migrate (one-shot)<br/>migrations + self-init"]
        CEL["celery<br/>worker: default, llm, events queues"]
        BEAT["celery-beat<br/>periodic tasks"]
        PG["postgres<br/>pgvector/pgvector:pg16<br/>host :5432 (internal use)"]
        PGB["postgres-backup<br/>scheduled pg_dump"]
        RD["redis<br/>8-alpine, host :6379 (internal use)"]
    end

    FE -->|HTTPS/HTTP + JWT| BE
    BE --> PG
    BE --> RD
    MIG -->|runs first| PG
    BE -.->|depends_on: migrate completed| MIG
    CEL --> PG
    CEL --> RD
    BEAT --> PG
    BEAT --> RD
    PGB -->|pg_dump| PG
```

**Services** (`deploy/docker-compose.yml`):
- **postgres** — `pgvector/pgvector:pg16` (PostgreSQL 16 with the pgvector extension, created by the app's own `migrate` step on first start — see [PostgreSQL with pgvector](#postgresql-with-pgvector) below)
- **postgres-backup** — `pgvector/pgvector:pg16` sidecar; dump/prune logic inlined into its `command:` (no bind-mounted script), runs every `BACKUP_INTERVAL` seconds (default 24h), retains `BACKUP_RETENTION` (default 7) gzip dumps
- **redis** — `redis:8-alpine` (Celery broker + cache, `appendonly` persistence, default 192mb `maxmemory`, env-tunable)
- **migrate** — one-shot; runs the `cleanup_workflow_orphans` preamble (a documented no-op on a clean database), then `python3 manage.py migrate` and the `post_migrate` self-init signal; `backend`/`celery`/`celery-beat` wait for it via `service_completed_successfully`
- **backend** — Django REST API + MCP server (container `:8000`, published on host `:8001`), connects as the least-privilege `DB_APP_USER` role (RLS-enforced)
- **celery** — async worker consuming the `default`, `llm`, `events` queues
- **celery-beat** — periodic task scheduler (`django_celery_beat.schedulers:DatabaseScheduler`)
- **frontend** — React build served by nginx, container port `8080`, published on host `:80`

**Data Persistence:**
- `postgres_data` — named volume, PostgreSQL data directory
- `postgres_backup_data` — named volume, retained `pg_dump` archives
- `backend_dr_backups` — named volume, `admin.backup_create`/`restore` JSON files (`/app/backups`)

### Reverse Proxy Setup (nginx example)

> **Note:** `deploy/docker-compose.yml` publishes `frontend` on host port `80` by default (container listens on `8080`). If you front the stack with your own reverse proxy on `80`/`443` (recommended for TLS), either remove the `ports:` mapping on the `frontend` service and let the proxy reach it via the Docker network, or rebind it to a non-conflicting host port (e.g. `"3000:8080"`) and adjust the `upstream frontend` block below accordingly.

```nginx
# /etc/nginx/sites-available/reqogniloom
upstream backend {
    server localhost:8001;  # backend host port (BACKEND_PORT, default 8001)
}

upstream frontend {
    server localhost:3000;
}

server {
    listen 80;
    server_name your-domain.com;
    
    # Redirect HTTP → HTTPS
    return 301 https://$server_name$request_uri;
}

server {
    listen 443 ssl http2;
    server_name your-domain.com;
    
    ssl_certificate /etc/letsencrypt/live/your-domain.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/your-domain.com/privkey.pem;
    
    # Frontend (React)
    location / {
        proxy_pass http://frontend;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
    
    # Backend API
    location /api/ {
        proxy_pass http://backend;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_redirect off;
    }
    
    # MCP Server
    location /mcp/ {
        proxy_pass http://backend;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        # For SSE (Server-Sent Events):
        proxy_http_version 1.1;
        proxy_set_header Connection "";
    }
    
    # Admin interface
    location /admin/ {
        proxy_pass http://backend;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

### Environment-Specific Configuration

**For Development:**

By default, `deploy/docker-compose.yml` is production-focused. To restore development conveniences:

```bash
# deploy/docker-compose.override.yml enables hot-reload, dev server, and weak
# defaults (already included in the repository) — it does NOT auto-merge the
# way a root-level docker-compose.override.yml would, because the compose
# files live under deploy/, not the repo root. `make up` bakes in both the
# -f flags and --project-directory . for you; see Makefile / deploy/README.md
# for the equivalent raw docker compose command.

make up
# Stack runs in dev mode with hot-reload
```

**For Production:**

Just omit the override file from the command — `deploy/docker-compose.override.yml` only
applies when explicitly passed via `-f`:

```bash
docker compose -f deploy/docker-compose.yml --project-directory . up -d
```

### PostgreSQL with pgvector

The postgres service uses the `pgvector/pgvector:pg16` image, which ships the pgvector extension for vector-based semantic search.

`CREATE EXTENSION vector` requires **superuser** rights. The application's runtime services (`backend`/`celery`/`celery-beat`) connect as the least-privilege, `NOSUPERUSER` role `DB_APP_USER` (default `reqogniloom_app`, REQ-L2-PL-010) and could not create it — but `migrate` always connects as the actual Postgres superuser (`DB_USER`), and `persistence/migrations/0024_requirement_embedding.py` already runs `CREATE EXTENSION IF NOT EXISTS vector` directly against `${DB_NAME}` the first time `migrate` applies it. No separate init script or bind-mount is needed: a superuser connection can create the extension on a freshly created database with nothing pre-seeded, and the same holds for Django's ephemeral `test_*` databases (`testing/docker-compose.test.yml`'s `backend-test` also always connects as the superuser — verified empirically, not just by inspection).

No manual setup is required, for a fresh volume or otherwise.

**Retrofitting an old deployment:** if you're running a database created before this migration-based approach (formerly a `docker-entrypoint-initdb.d` bind-mount, which only ran once against a completely empty data directory) and it somehow still lacks the extension, fix it without recreating the volume or losing data:

```bash
./scripts/enable_pgvector.sh
```

### Monitoring & Logs

```bash
# Check all services
docker compose -f deploy/docker-compose.yml --project-directory . ps

# View logs
docker compose -f deploy/docker-compose.yml --project-directory . logs -f backend      # Django logs
docker compose -f deploy/docker-compose.yml --project-directory . logs -f celery       # Async task logs
docker compose -f deploy/docker-compose.yml --project-directory . logs -f postgres     # Database logs
docker compose -f deploy/docker-compose.yml --project-directory . logs -f redis        # Cache/broker logs
docker compose -f deploy/docker-compose.yml --project-directory . logs -f frontend     # Frontend server logs

# Follow all logs
docker compose -f deploy/docker-compose.yml --project-directory . logs -f
```

### Backup & Restore

**One source of truth (ADR-012):** the `postgres-backup` sidecar is the **only**
backup producer. It runs `pg_dump` on a schedule (`BACKUP_INTERVAL`) and retains
the newest `BACKUP_RETENTION` dumps as `.sql.gz` in the named volume
`postgres_backup_data` — no manual cron job needed. The former
`scripts/backup.sh` / `scripts/restore.sh` operator scripts were removed: they
could never succeed (dead legacy path, never copied the dump into the container)
and their in-place `--clean --if-exists` restore was not atomic.

The **format/location contract**, retention tuning, off-host export and the
**atomic restore procedure** (restore into an isolated target database inside a
single transaction; the live database is never overwritten) live in
[`docs/DEPLOY_RUNBOOK.md`](docs/DEPLOY_RUNBOOK.md) §6.

Verify the backup **and** that it restores (isolated throwaway target, 15/15
tables, 0 errors, rollback on an injected error):

```bash
deploy/verify-restore.sh
```

**Manual backup** (ad-hoc only — the sidecar remains the scheduled producer):

```bash
docker compose -f deploy/docker-compose.yml --project-directory . exec postgres pg_dump -U reqogniloom reqogniloom > backup.sql
```

Never restore a `.sql` dump into the live database in place; see the runbook for
the atomic isolated-target procedure.

There is also an application-level Disaster Recovery mechanism (`admin.backup_create`/`admin.backup_list`/`admin.restore` MCP tools, Admin role + `X-Captcha: RESTORE` header) that snapshots artifacts as JSON into the `backend_dr_backups` volume — a separate, artifact-level complement to the raw Postgres dumps above.

### Scaling Considerations

- **Multiple Celery workers:** Copy the `celery` service and rename each (celery-1, celery-2, etc.)
- **External Redis:** Configure `CELERY_BROKER_URL` and `CELERY_RESULT_BACKEND` to point to external Redis
- **External PostgreSQL:** Configure `DB_HOST`, `DB_USER`, `DB_PASSWORD` to point to managed RDS/Cloud SQL
- **Load balancing:** Use Traefik, Kubernetes, or cloud load balancers in front of the running stack

### Security Checklist

> Binding TLS/HSTS/CSP checklist (proxy headers, cookie flags, preload preconditions, check ids): [`docs/runbooks/production-hardening.md`](docs/runbooks/production-hardening.md).

- [ ] `.env` file with strong `SECRET_KEY` and `DB_PASSWORD`
- [ ] `.env` added to `.gitignore` (do NOT commit secrets)
- [ ] `DEBUG=False` in production
- [ ] `ALLOWED_HOSTS` set to your actual hostnames
- [ ] HTTPS enforced via reverse proxy or load balancer
- [ ] SSH key pair for server access (no password login)
- [ ] Firewall rules restrict ports (only 80/443 from internet, 5432/6379 from internal only)
- [ ] Regular backups of `postgres_data` volume
- [ ] Log aggregation configured (optional but recommended)

### Troubleshooting Deployment

```bash
# Check if stack is healthy
docker compose -f deploy/docker-compose.yml --project-directory . ps
# Look for: Up (healthy)

# View error logs
docker compose -f deploy/docker-compose.yml --project-directory . logs --tail 50

# Restart a service
docker compose -f deploy/docker-compose.yml --project-directory . restart backend

# Rebuild and restart all
docker compose -f deploy/docker-compose.yml --project-directory . down
docker compose -f deploy/docker-compose.yml --project-directory . build --no-cache
docker compose -f deploy/docker-compose.yml --project-directory . up -d

# Reset database (⚠️ WARNING: Deletes all data)
docker compose -f deploy/docker-compose.yml --project-directory . down
docker volume rm reqogniloom_postgres_data
docker compose -f deploy/docker-compose.yml --project-directory . up -d
docker compose -f deploy/docker-compose.yml --project-directory . exec backend python3 manage.py migrate
```

### Test Coverage & Known Gaps

**Coverage:** 7,100+ pytest unit and integration tests (auth, models, API, workflows, traceability) + 1,363 Vitest frontend tests + 274 Playwright E2E tests (UI flows, MCP tooling).

**Known gaps (by design):**

- **CSRF/Cross-Origin enforcement** — pytest's `APIRequestFactory` and `django.test.Client` disable CSRF checks by default (`enforce_csrf_checks=False`), so CSRF token validation is rarely triggered in automated tests. Playwright API tests using the `request.post` fixture send no `Origin` header (triggering no CSRF origin check), and Playwright UI tests ran against `localhost:5173`, which is already whitelisted in the default `CSRF_TRUSTED_ORIGINS` (so no rejection is visible).
  - **Concrete example:** REQ-138 identified a missing `CSRF_TRUSTED_ORIGINS` entry that blocked all cross-origin POST/PATCH/DELETE from the frontend in production, but passed 38+ automated tests undetected.
  - **Fix:** REQ-139 adds a targeted regression test using `Client(enforce_csrf_checks=True)`.
  - **Test infrastructure:** See `backend/reqogniloom/settings_test.py` for test-specific Django settings.

**Recommendation:** After release-critical changes to auth or cross-origin handling, manually verify CSRF rejection with a real browser or add targeted tests using strict CSRF enforcement.

### Troubleshooting Tests

```bash
# Tests can't connect to Postgres
export DB_HOST=localhost          # or 'postgres' if running inside docker
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . ps  # verify postgres is running

# Tests fail with "DISABLE_SERVER_SIDE_CURSORS"
# → Known Django+psycopg2 issue; pinned in test setup

# Migrations needed
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . exec backend python3 manage.py migrate

# Stale __pycache__
find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null
```

## MCP Server

ReqogniLoom ships a native MCP (Model Context Protocol) server alongside the REST API. The server exposes **52 tool-group prefixes** (380 individual tools — see `docs/agent-templates/tool-manifest.json` for the current count) for requirements engineering, stakeholder needs, architecture, test management, traceability, ADRs, risks, issues, glossary, change requests, goals, diagrams, AI derivation, workspace administration, permissions, backups, audit, and user management. Several prefixes share one underlying tool-group implementation (e.g. `traceability`/`artifact`/`context` all route to `CrossCuttingToolGroup`, `audit`/`events` to `AuditToolGroup`, `summary` to `SummaryToolGroup`) — see `backend/mcp_server/tool_registry.py` for the full prefix → implementation map.

### Transport Endpoints

`/mcp/` is the **canonical** transport path — every shipped client config points
at it. `/api/v1/mcp/` is a deprecated alias that still answers the same requests
(its responses carry `Deprecation`/`Sunset`/`Link` headers, removal scheduled for
`2027-04-01`); do not use it for new integrations.

| Endpoint | Method | Transport | Authentication |
|----------|--------|-----------|----------------|
| `/mcp/` | POST | HTTP/JSON-RPC 2.0 | `X-API-Key: reqlo_<key>` header, or `Authorization: Bearer reqlo_<key>` |
| `/mcp/sse/` | GET | SSE — opens the event stream | `X-API-Key: reqlo_<key>` header, or `Authorization: Bearer reqlo_<key>` |
| `/mcp/messages/?session_id=<id>` | POST | SSE — sends JSON-RPC into an open stream | Session-bound; the key is **not** accepted in this URL |
| `/mcp/` | GET | — | Server info / health check (no auth required) |
| (stdio) | — | stdio (local pipe) | `params.api_key` argument |

**Authentication matrix.** Full detail (and the canonical-path notice) lives in
[`docs/api/MCP-SURFACE.md`](docs/api/MCP-SURFACE.md#9-canonical-path-and-authentication-1292).
In short — the credential is always an API key, never a JWT:

| Header | Form | Result |
|--------|------|--------|
| `X-API-Key` | `X-API-Key: reqlo_…` | ✓ accepted — **preferred** (a proxy/access log redacts a dedicated header more reliably than `Authorization`) |
| `Authorization` | `Authorization: Bearer reqlo_…` | ✓ accepted |
| `Authorization` | `Authorization: Bearer <JWT>` | ✗ `401` `bearer_not_supported` (intentional — MCP is API-key-only, REQ-L2-MC-006) |
| query string | `?api_key=reqlo_…` | ✗ never accepted (leaks into logs/history) |

**Choosing a transport.** HTTP and SSE are two independent, equally supported
transports — not two stages of one handshake. `POST /mcp/` is a complete
Streamable-HTTP JSON-RPC endpoint: `initialize`, `tools/list` and `tools/call`
all work over it with a single request/response round-trip, without ever
touching `/mcp/sse/`. Use it for scripts, CI jobs and any client that just wants
to call a tool (the [Manual MCP Test](#manual-mcp-test-curl) above is plain
`curl` against this endpoint). Use `/mcp/sse/` when your MCP client expects a
long-lived event stream — most desktop MCP clients (Claude Desktop, Cursor) do,
which is why the shipped client configs point at it. The server advertises what
it actually implements: `GET /mcp/` (no auth) returns
`{"transports": ["http", "sse"], ...}`, so a client can discover the
available transports instead of assuming one.

**SSE requires an ASGI server.** The SSE view streams asynchronously; a WSGI
server (including `manage.py runserver`) cannot serve it — Django buffers the
whole async iterator, so the request never returns. Both the production image
(`gunicorn -k reqogniloom.worker.BoundedUvicornWorker`) and the dev stack
(`uvicorn --reload`, see `deploy/docker-compose.override.yml`) run ASGI.

### SSE Sessions and Reconnecting

The SSE handshake (`GET /mcp/sse/`) mints a `session_id`, binds your API key to
it server-side, and delivers the message endpoint in the first `endpoint` event.
That binding lives in Redis with a bounded TTL (8 h, `SESSION_TTL_SECONDS`) and
also disappears if Redis restarts or evicts the key.

Once the binding is gone, `POST /mcp/messages/` answers **HTTP 401** with a
`SESSION_EXPIRED` error envelope — deliberately distinct from `AUTH_FAILED`:

```json
{
  "jsonrpc": "2.0",
  "id": 7,
  "error": {
    "error_code": "SESSION_EXPIRED",
    "message": "MCP SSE session '…' is unknown or has expired. This is NOT an authentication failure — …",
    "data": {
      "reconnect_endpoint": "/mcp/sse/",
      "session_ttl_seconds": 28800,
      "retryable": true
    }
  }
}
```

**Expected client behaviour:** on `SESSION_EXPIRED`, re-open `GET /mcp/sse/`,
take the fresh `session_id` from the new `endpoint` event and retry the call.
Do **not** rotate or re-issue the API key — it is still valid. Clients that do
not reconnect automatically need a manual reconnect (in Claude Code:
`/mcp reconnect`). Passing the previous `session_id` as a `?session_id=` query
parameter on the handshake resumes the same replay buffer when the binding is
still alive; an expired one simply yields a new session.

### Authentication

MCP tools authenticate via API keys prefixed with `reqlo_`. To create one:

```bash
# 1. Log in — the credential lands in the httpOnly reqogniloom_access cookie
TOKEN_JAR=cookies.txt
curl -s -c "$TOKEN_JAR" -X POST http://localhost:8001/api/v1/auth/login/ \
  -H "Content-Type: application/json" \
  -d '{"username":"alice","password":"•••"}'
# With MFA enforced: {"mfa_required": true, "mfa_challenge": ...} and no cookie;
# then POST /api/v1/auth/login/mfa/ with {"mfa_challenge": "...", "code": "..."}.

# 2. Create a new API key (unsafe method → CSRF header from the csrftoken cookie)
CSRF=$(awk '$6 == "csrftoken" {print $7}' "$TOKEN_JAR")
curl -s -b "$TOKEN_JAR" -X POST http://localhost:8001/api/v1/api-keys/ \
  -H "X-CSRFToken: $CSRF" \
  -H "Content-Type: application/json" \
  -d '{"name":"claude-desktop"}'
# Response: {"id":7, "key":"reqlo_…", ...}
```

The plaintext key is returned **once** at creation. Store it securely.

### Quickstart — Call a Tool

```bash
curl -X POST http://localhost:8001/mcp/ \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $REQOGNILOOM_API_KEY" \
  -d '{
    "jsonrpc":"2.0",
    "id":1,
    "method":"tools/call",
    "params":{
      "name":"requirement.query",
      "arguments":{"workspace_id":1,"limit":5}
    }
  }'
```

### Client Configuration Examples

Shipped, version-pinned client configurations live in
[`docs/clients/`](docs/clients/README.md) — one page per client (DE/EN) with
the config artifact, install command and verification. The canonical SSE
shape (`.mcp.json`) is shown in
[Step 9](#9-connect-an-mcp-client); `POST /mcp/` with `X-API-Key` is the
Streamable-HTTP alternative in
[Quickstart — Call a Tool](#quickstart--call-a-tool).

For clients that speak only stdio, use the verified `mcp-remote@0.16.0`
bridge in [Step 9](#9-connect-an-mcp-client).

### Tool Groups (52 prefixes)

| Prefix | Purpose | Example tools | Role required |
|--------|---------|---------------|---------------|
| `requirement` | Read, create, update, decompose, validate, derive requirements | `get`, `query`, `create`, `update`, `decompose`, `validate`, `derive` | Member |
| `needs` | Stakeholder Needs CRUD + trace/derive to requirements | `read`, `create`, `update`, `get_traces`, `derive_requirements` | Member |
| `architecture` | Read, create, update, link, decompose architecture artifacts | `get`, `query`, `create`, `update`, `link`, `decompose` | Member |
| `test` | Read, create, link, run tests, report results, derive from requirement | `get`, `query`, `create`, `update`, `link`, `run_create`, `run_get`, `run_report_results`, `derive_from_requirement` | Member |
| `traceability` / `artifact` / `context` | Cross-cutting traceability, artifact tree/search, workspace context (one shared `CrossCuttingToolGroup`) | `traceability.query`, `artifact.search`, `artifact.get_tree`, `workspace.get_context` | Member |
| `tool` | Catalogue introspection: every tool group with its tool count — always visible, never narrowed by an API key's `tool_groups` | `list_groups` | Member |
| `adr` / `risk` / `issue` / `glossary` / `change_request` / `test_plan` | Generic CRUD for ADRs, risks, issues, glossary terms, change requests, test plans | `read`, `create`, `update`, `delete` | Member |
| `goal` / `main_goal` | Goal and MainGoal CRUD (workflow-backed) | `get`, `query`, `create`, `update` | Member |
| `diagram` | Diagram generation and CRUD | `get`, `create`, `update` | Member |
| `create_form_definition` | Create-dialog form definition per artifact type (visible fields, order, requiredness, defaults; 3 levels: user/workspace/global) | `get`, `set`, `export`, `import` | Member (user), Admin (workspace/global) |
| `custom_field` | Custom field definitions | `get`, `list` | Member |
| `review` | Review workflow tools | `get`, `create` | Member |
| `saved_view` | Saved table views per workspace (own + shared): list and server-side run, read-only | `list`, `apply` | Member |
| `suggestion` | ADR-019 durable proposal inbox (accept delegates to the existing domain path) | `list`, `accept`, `reject` | Member |
| `baseline` | Baseline capture, diff, restore (wraps `BaselineFacade`) | `create`, `get`, `diff` | Member |
| `prompt_template` | Read configurable AI derivation prompts | `get` | Member |
| `ai_derivation` | AI-assisted derivation of requirements/architecture/decomposition | `derive_requirements_from_need`, `suggest_architecture_for_requirement`, `decompose_requirement_next_level` | Member |
| `workspace` | **Admin** — close, reactivate, delete workspaces (falls through non-lifecycle `workspace.*` to `context`) | `get_context`, `close`, `reactivate`, `delete` | Admin |
| `permissions` | **Admin** — RBAC rule management | `set_rule`, `list`, `revoke`, `check` | Admin |
| `admin` | **Admin** — Backup & restore (Captcha `RESTORE` required) | `backup_create`, `backup_list`, `restore` | Admin |
| `audit` / `events` | Audit log query + Domain-Event Dead-Letter Queue (one shared `AuditToolGroup`) | `audit.query`, `events.dlq_list`, `events.dlq_replay` | Member (own scope) / Admin (all) |
| `user` | **Admin** — User & role management | `create`, `assign_role`, `list`, `deactivate` | Admin |

### Security Notes

- **Never commit API keys.** The `reqlo_` prefix is intentional so secrets-scanners can grep for it.
- **Keys inherit the creator's roles.** Creating a key as Admin gives it Admin scope; there is no separate key-role system.
- **All calls are audit-logged** (`actor`, `operation`, `workspace`, `params` summary, `timestamp`).
- **Workspace lifecycle (close/reactivate/delete)** and **permissions mutations** require Admin role; attempts return `PERMISSION_DENIED`.
- **Backup restore** requires the literal Captcha header `X-Captcha: RESTORE` in addition to Admin role.

See [`docs/CODEBASE_OVERVIEW.md`](docs/CODEBASE_OVERVIEW.md) for the complete tool reference and architecture overview.

## REST API

ReqogniLoom provides a RESTful API for programmatic access to all features.

### Quick Start

```bash
# Authenticate: the credential lands in the httpOnly reqogniloom_access cookie
# (the `token` field in the body is deprecated — see "Access the Application")
curl -s -c cookies.txt -X POST http://localhost:8001/api/v1/auth/login/ \
  -H "Content-Type: application/json" \
  -d '{"username": "admin", "password": "your-password"}'
# → {"user": {...}, "tenant_id": "...", "roles": ["admin"], ...} + Set-Cookie
# With MFA enforced the body is {"mfa_required": true, "mfa_challenge": ...} and
# no cookie is set; complete it via POST /api/v1/auth/login/mfa/.

# tenant_id != workspace_id: tenant_id is the RLS isolation boundary, while most
# CRUD endpoints below expect a workspace_id query parameter (a preset/config
# scope within the tenant). Look up workspace IDs via GET /api/v1/workspaces/.

# Send the cookies (and the CSRF token on unsafe methods) with every request
CSRF=$(awk '$6 == "csrftoken" {print $7}' cookies.txt)
curl -s -b cookies.txt -H "X-CSRFToken: $CSRF" \
  http://localhost:8001/api/v1/requirements/
```

### API Endpoints

31 router collections plus the explicit routes back `/api/v1/`, covering every
artifact type plus cross-cutting concerns. Selected resources (the complete,
generated list is [`docs/FEATURE_CATALOG.md`](docs/FEATURE_CATALOG.md) §5):

| Resource | Endpoint |
|----------|----------|
| Requirements | `GET/POST /api/v1/requirements/`, `GET/PATCH/DELETE /api/v1/requirements/{id}/` |
| Stakeholder Needs | `GET/POST /api/v1/needs/` |
| Architecture Elements | `GET/POST /api/v1/architecture/` |
| Test Cases | `GET/POST /api/v1/test-cases/` (legacy alias `/api/v1/testcases/`) |
| Test Runs | `GET/POST /api/v1/test-runs/` (legacy alias `/api/v1/testruns/`) |
| Traceability Links | `GET/POST /api/v1/trace-links/` (legacy alias `/api/v1/tracelinks/`) |
| Baselines | `GET/POST /api/v1/baselines/` |
| Workflow Definitions | `GET/POST /api/v1/workflows/` |
| Goals / Main Goals | `GET/POST /api/v1/goals/`, `GET/POST /api/v1/main-goals/` |
| ADRs / Risks / Issues / Change Requests | `GET/POST /api/v1/adrs/`, `/risks/`, `/issues/`, `/change-requests/` |
| Glossary Terms | `GET/POST /api/v1/glossary/` |
| ICDs (Interface Control Documents) | `GET/POST /api/v1/icds/` |
| Documents / Work Items | `GET/POST /api/v1/documents/`, `/work-items/` |
| Interviews / Milestones | `GET/POST /api/v1/interviews/`, `/milestones/` |
| Workspaces | `GET/POST /api/v1/workspaces/` |
| API Keys | `GET/POST /api/v1/api-keys/` |
| Diagrams | `GET/POST /api/v1/diagrams/` |
| SE Metrics | `GET /api/v1/metrics/`, `GET /api/v1/metrics/catalog/` |

OpenAPI 3.0 (drf-spectacular) is the authoritative endpoint reference: schema at
http://localhost:8001/api/schema/ (JSON at `/openapi.json`), Swagger UI at
http://localhost:8001/api/schema/swagger-ui/.

## Android App

A native Android client lives in [`android/`](android/README.md) — Kotlin + Jetpack Compose,
JDK 17 (or 21), Android SDK 35, Gradle 8.11.1 pinned in the wrapper configuration. It is a
**second client on the existing feature set**, not a second backend: it talks to the same
`/api/v1/` REST surface as the web client.

What it does today: quick capture into the suggestion inbox (`POST /suggestions/capture/`
with a dedicated `reqlo_*` capture key), multi-kind interviews with resume and an offline
turn queue, and search. Modules: `app/`, `core/{network,auth,queue,speech}`,
`feature/{capture,interview,search,car}`.

```bash
cd android
gradle :app:assembleDebug     # the wrapper jar is not committed — see android/README.md
```

- **CI:** [`.github/workflows/android.yml`](.github/workflows/android.yml) builds and uploads
  both APKs for a pull request (non-required check);
  [`.github/workflows/android-release.yml`](.github/workflows/android-release.yml) builds the
  signed pair on a `v*` tag and attaches **only the release APK**
  (`reqogniloom-android-<VERSION>-release.apk`) to that GitHub release. The debug APK is a CI
  artifact only — it is debuggable and permits cleartext to every host, so it is never attached
  to a release.
- **Car surface:** `feature/car` targets Android Automotive OS (AAOS); projection/head-unit
  remains unverified.
- **Status:** P1–P4 are green locally (2026-12-04); P5 — device matrix, web-UI acceptance and a
  real microphone — is open. Build details, signing, emulator setup, the two-credential model
  and the deliberate gaps: [`android/README.md`](android/README.md) and
  [`docs/android-testumgebung.md`](docs/android-testumgebung.md).

## Technology Stack

| Layer | Technology | Version |
|-------|-----------|---------|
| **Backend** | Django | 6.1.3+ (`>=6.1.3,<6.2`) |
| | Django REST Framework | 3.18.3+ (`<4.0`) |
| | drf-spectacular (OpenAPI 3.0) | 0.30+ |
| | PostgreSQL (via pgvector image, Django ORM) | 16 |
| | Celery | 5.7+ (`<6.0`) |
| | Redis | 8.2+ (`redis:8-alpine` in compose) |
| **Frontend** | React | 19 (`^19.2.8`) |
| | TypeScript (strict mode) | 5.5+ (`^5.5.0`) |
| | Vite | 8 (`^8.3.8`) |
| | TanStack Query | 5 (`^5.108.4`) |
| | CSS Modules / Design Tokens | Native |
| **Testing** | pytest | 9.2+ (`<10.0`) |
| | Vitest | 5 (`^5.1.2`) |
| | Playwright | 1.65+ (`^1.65.2`) |
| **Infrastructure** | Docker | 24+ |
| | Docker Compose | 2.24.4+ |
| **AI / LLM Integration** | Native MCP server | JSON-RPC 2.0 (HTTP, SSE, stdio) |
| | LLM Adapters | Anthropic, OpenAI, Ollama, Azure OpenAI, opencode_go, mock (default) |

## Development Workflow

### Branch Strategy

Use feature branches for all development:

```bash
# Create a feature branch
git checkout -b feat/your-feature

# Or bugfix
git checkout -b fix/your-bugfix
```

### Code Conventions

- **Python:** PEP 8, type hints, docstrings for public functions
- **TypeScript:** ESLint config, Prettier for formatting
- **Commits:** Conventional Commits format: `feat(REQ-123): description` or `fix: description`

### Hot Reload

During development, changes to Python and TypeScript code trigger automatic reload:

```bash
# Backend auto-reloads on .py changes
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . logs -f backend

# Frontend (Vite) auto-reloads on src/ changes
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . logs -f frontend
```

## Configuration

### Environment Variables

Key variables (discrete vars, not a single `DATABASE_URL` — see `.env.example` for the full annotated list):

```bash
# Database (postgres superuser role, used only by the `migrate` service)
DB_NAME=reqogniloom
DB_USER=reqogniloom
DB_PASSWORD=<strong-password>
# Least-privilege runtime role used by backend/celery/celery-beat (RLS-enforced)
DB_APP_USER=reqogniloom_app
DB_APP_PASSWORD=<strong-password>

# Redis (used via CELERY_BROKER_URL / CELERY_RESULT_BACKEND, composed in deploy/docker-compose.yml)
REDIS_PASSWORD=

# LLM Provider
LLM_PROVIDER=mock  # or: anthropic, openai, ollama, azure, opencode_go
LLM_API_KEY=...    # if not using mock

# Application secrets (all REQUIRED in production — see "Configure Secrets" above)
DEBUG=False
ALLOWED_HOSTS=localhost,127.0.0.1
SECRET_KEY=<generate-with-python-secrets>
AUTH_JWT_SECRET=<generate-with-python-secrets>
FIELD_ENCRYPTION_KEY=<generate-with-python-cryptography-fernet>

# Tenancy
DEFAULT_TENANT_ID=1
```

### Presets & Rigor Levels

Configure complexity via workspace settings:

- **Minimal** — Requirements + basic workflow
- **Standard** — + Architecture elements, testcases, traceability
- **Extended** — + Baselines, advanced workflow, audit logging

### Terminology Profile

Switch requirement terminology:

- **dev_mode** — Developer-friendly labels (feature, epic, story)
- **se_mode** — Systems engineering terminology (requirement, specification, design element)

## Troubleshooting

### Services won't start

```bash
# Check logs
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . logs backend
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . logs frontend

# Rebuild images
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . build --no-cache
make up
```

### Database migration fails

```bash
# Check the one-shot migrate service's own logs first — it runs before backend/celery
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . logs migrate

# Reset database (⚠️ deletes all data)
make down
docker volume rm reqogniloom_postgres_data
make up
# migrate runs automatically; to re-run it manually:
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . run --rm migrate
```

### Frontend blank page

- Clear browser cache (Ctrl+Shift+Delete / Cmd+Shift+Delete)
- Check frontend logs: `docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory . logs frontend`
- Verify API is accessible: `curl http://localhost:8001/health/`

### E2E tests fail

```bash
# Ensure stack is running
make up

# Reinstall dependencies
cd e2e && npm install

# Run with debug output
DEBUG=pw:api npx playwright test
```

## Roadmap

### Known Limitations

- **Workflow Admin UI coverage:** the workflow engine itself supports configurable state machines end-to-end for all artifact types (backed cleanly for Goal/MainGoal), but the Workflow Admin UI currently only lists 7 of the ~13 configurable entity types — tracked in issues #332/#333. Configuring workflows for the remaining entity types requires the REST/MCP API directly.

### UI-Konzept Vollrollout (Implemented — 2026-08-01)
- ✅ Unified page-header / list-toolbar / artifact-row / empty-state pattern across all artifact types
- ✅ Shared `Dialog` primitive with focus-trap and full keyboard handling
- ✅ Trace-Spine — visual derivation-chain navigator, wired into most artifact detail views, backed by a tenant-scoped backend `resolve` endpoint
- ✅ ARIA-compliant keyboard navigation + virtualization on the shared tree component
- ✅ Documented theming system — see [`docs/UI_KONZEPT.md`](docs/UI_KONZEPT.md)

### v1.1 (Implemented — 2026-06-27)
- ✅ PDF-Report-Export (Requirement Documents + Traceability Matrix)
- ✅ Test-Run-Protokollierung with bulk ingestion via REST and MCP
- ✅ CSV-Bulk-Import for Requirements / ArchitectureElements / TestCases
- ✅ Visual Artifact Diff (field-level change highlighting)
- ✅ History-Endpoint for full audit trail
- ✅ API-Key Management (list / create / revoke)
- ✅ Visual Baselines (existing) & Visual Baseline Diff
- ✅ Workspace-Lifecycle-Management (REQ-L1-042)
- ✅ Item-Level-RBAC (REQ-L1-039)
- ✅ Disaster Recovery (REQ-L1-046)

### v2.0 (Next)
- ReqIF import/export for tool interoperability
- Comment threads and collaborative annotations with @Mention
- Semantic search with RAG (requires LLM)
- WebSocket-based real-time collaboration
- Embedded diagram editor (SysML, UML blocks)
- Automated compliance reporting (for safety standards like IEC 61508, DO-178B)

### Changelog Highlights

Detailed requirement and architecture specifications: [`docs/se/`](docs/se/)

| Release | Date | Highlights |
|---------|------|------------|
| **v1.7.0** | 2026-08-23 | System & Workspace Banners (global + per-workspace, Markdown, 4 severity levels); 7-group bugfix batch (RBAC/API-key permissions, MCP XSS-sanitization regression, LLM key precedence, baseline scope validation, editor race conditions, System Health UI, minor UI fixes); 4 dependency updates. See [`CHANGELOG.md`](CHANGELOG.md) and [`docs/archive/audits/UMSETZUNGSPLAN_POST-1.7.0-BACKLOG.md`](docs/archive/audits/UMSETZUNGSPLAN_POST-1.7.0-BACKLOG.md) for details. |
| **v1.1.1 — Session 2026-06-28** | 2026-06-28 | 7 new waves: Workspace-Lifecycle MCP (REQ-L1-042), Item-Level-RBAC (REQ-L1-039), Disaster Recovery (REQ-L1-046), MCP wrappers for Audit/DLQ/User-Management. ~277 new tests. |
| **v1.1 — Session 2026-06-27** | 2026-06-27 | 1,130 pytest / 111 E2E tests; 9 L1 REQs decomposed (SE-Phases 1-6); 6 leaf REQs in Pipeline B (3 implemented); 3 continue REQs for v2.0 (ReqIF, Comments, RAG) |
| **v1.0 — Greenfield** | 2026-06-25 | 1,042 pytest tests; 16 L2 subsystems; 12 L2 architectures terminal; full SE-Kaskade L0→L2 |

## AI-Readable E2E Test Output

ReqogniLoom utilizes Playwright for end-to-end testing and provides two scripts that produce compact, AI-readable output. Because LLM context windows are limited, standard test outputs are too noisy. These scripts generate minimal, highly readable logs that a developer can paste into an AI assistant for failure analysis.

**These scripts are always triggered manually by the developer — never run autonomously by AI agents.**

### Available scripts
1. **Single Test / Module Execution:**
   `npm run test:e2e:ai -- tests/<name>.spec.ts`
   Uses the `--reporter=line` flag and provides a compact pass/fail list.
2. **Failure Analysis:**
   Playwright appends the DOM snapshot and stacktrace to the output for failed tests. The developer can hand this output to an AI assistant to identify a broken selector or state and propose a fix.
3. **Mass-Execution (Whole Suite):**
   `npm run test:e2e:ai-mass`
   Uses the `dot` reporter for a condensed summary, surfacing only regressions without flooding the output.

## License

[To be defined — add license file if applicable]

## Support & Contributing

For issues, feature requests, or contributions:

1. Check existing GitHub Issues
2. Open a new issue with context (error log, reproduction steps)
3. For PRs: ensure all tests pass and CODEBASE_OVERVIEW.md is updated

See `CONTRIBUTING.md` for detailed contribution guidelines.

---

**Built for teams that care about traceability.**
