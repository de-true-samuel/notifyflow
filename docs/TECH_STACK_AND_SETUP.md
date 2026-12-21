# Tech Stack & Development Environment Setup Checklist

> Single reference for **every host tool, Python package, Docker image, port, and environment variable** required to build and run NotifyFlow — plus exact commands to verify each one on **Windows (PowerShell)** and **macOS/Linux (Bash)**.
>
> **Related docs:** [ARCHITECTURE.md](ARCHITECTURE.md) §1 & §9 · [PLAN.md](PLAN.md) (`T-1`–`T-38`) · [../.env.example](../.env.example) · [decisions/ADR-001](decisions/ADR-001-tech-stack-and-python-runtime.md)

---

## Current Readiness Snapshot (Verified 2026-12-21)

Checked on this Windows workstation against the current repository state (`M0` complete — no `pyproject.toml`, `docker-compose.yml`, or `.venv` yet):

| Check | Status | Observed | Action Needed |
|---|---|---|---|
| `git` | ✅ Ready | `git version 2.53.0.windows.2` | None |
| `gh` (GitHub CLI) | ✅ Ready | `gh version 2.89.0 (2026-03-26)` | Verify login (`gh auth status`) |
| `uv` | ✅ Ready | `uv 0.12.13` | None |
| Python runtime | ⚠️ Decision needed | `CPython 3.14.3` installed; no `3.12` | Confirm **`OQ-1` / `ADR-001`** (`3.12` vs `3.14`); if `3.12`, run `uv python install 3.12` |
| Docker Engine | ✅ Ready | `Docker version 29.9.3` (daemon responding) | None |
| Docker Compose | ✅ Ready | `Docker Compose version v5.7.0` | None |
| `curl.exe` | ✅ Ready | `curl 8.0.1` | Use `curl.exe` in PowerShell (see §9) |
| Port `5432` (PostgreSQL) | ⚠️ **In use** | Host PID `9244` is listening on `0.0.0.0:5432` & `::5432` | Before `T-2`, stop the host service OR map NotifyFlow PG to e.g. `5434:5432` (`routing_engine_db` already uses `5433`) |
| Ports `6379`, `1025`, `8025`, `8000`, `8090`, `9090`, `3000`, `4317` | ✅ Free | No listeners | None |
| `psql` / `redis-cli` (host) | ℹ️ Optional | Not installed on host | Not required — use `docker compose exec` |
| `ruff`, `mypy`, `pytest`, `alembic` | ⏳ Deferred to `T-1`–`T-3` | Not installed globally (correct!) | Will live inside `.venv` via `uv run ...` once `pyproject.toml` is created |
| `.env` file | ⏳ Pending | Only `.env.example` exists | Copy `.env.example` → `.env` and fill dev secrets before `T-2` |

---

## 1. Full Tech Stack Overview

| Category | Tool / Package / Image | Role in NotifyFlow | Introduced In | Priority | ADR / Gate |
|---|---|---|---|---|---|
| **VCS** | `git` | Branching, commits, diff review | `M0` | MUST | — |
| **GitHub CLI** | `gh` | Repo/PR/CI inspection | `M0` | SHOULD | — |
| **Package Mgr** | `uv` | Deterministic installs, lockfile (`uv.lock`), script runner | `T-1` | MUST | `ADR-001` |
| **Language** | Python `3.12` *(default)* or `3.14` | Runtime | `T-1` | MUST | **`OQ-1` / `ADR-001`** |
| **Containers** | Docker Engine + Docker Compose | Local PG, Redis, Mailpit, workers, monitoring | `T-2` | MUST | `ADR-001` |
| **Web API** | `fastapi` + `uvicorn[standard]` | Async REST API + OpenAPI docs | `T-1` | MUST | `ADR-001` |
| **Validation/Config** | `pydantic` (v2) + `pydantic-settings` | DTO validation + `.env` settings loading | `T-1` | MUST | `ADR-001` |
| **ORM & Migrations** | `sqlalchemy[asyncio]` + `asyncpg` + `alembic` | Async PostgreSQL ORM, `SKIP LOCKED`, schema migrations | `T-2` / `T-3` | MUST | `ADR-001` |
| **Redis Client** | `redis` (`redis.asyncio`) | Redis Streams (`XADD`, `XREADGROUP`, `XAUTOCLAIM`, `XACK`) + Lua rate limiting | `T-2` | MUST | `ADR-002` |
| **Rules Parsing** | `pyyaml` | Load `config/rules/default.yaml` (`yaml.safe_load`) | `T-9` | MUST | `ADR-001` |
| **Templates** | `jinja2` | `SandboxedEnvironment`, `StrictUndefined`, autoescape | `T-11` | MUST | `ADR-009` |
| **HTTP Client** | `httpx` (`AsyncClient`) | Outbound webhooks (strict timeouts, no auto-redirects) + `TestClient` | `T-1` (dev) / `T-24` (rt) | MUST | `ADR-007` |
| **SMTP Client** | `aiosmtplib` *(requires approval before `T-16`)* | Async SMTP delivery to Mailpit | `T-16` | MUST | `ADR-007` |
| **Crypto** | `cryptography` (`Fernet`) | Encrypt webhook signing secrets at rest | `T-22` | MUST | `ADR-008` |
| **IDs** | Stdlib ULID *or* `python-ulid` *(confirm in `T-1`)* | Prefixed time-sortable IDs (`evt_`, `ntf_`, `att_`, `whk_`, `tpl_`) | `T-1` | MUST | — |
| **Metrics** | `prometheus-client` | Expose `/metrics` text exposition format | `T-30` | MUST | `ADR-001` |
| **Tracing** | `opentelemetry-*` *(optional)* | W3C `traceparent` propagation (`OTEL_ENABLED=true`) | `T-31` | SHOULD | — |
| **Test Framework** | `pytest` + `pytest-asyncio` | Unit, integration, and failure-injection suites | `T-1` / `T-2` | MUST | `ADR-001` |
| **Lint & Format** | `ruff` | Fast linting + formatting check | `T-1` | MUST | `ADR-001` |
| **Type Check** | `mypy` (+ `types-PyYAML` when `pyyaml` added) | Strict static typing on `src/` | `T-1` / `T-9` | MUST | `ADR-001` |
| **Database** | `postgres:16-alpine` (Docker) | Durable ACID state, JSONB, partial indexes, row locking | `T-2` | MUST | `ADR-001` |
| **Broker** | `redis:7-alpine` (Docker) | Redis Streams broker + rate limiting + provider health | `T-2` | MUST | `ADR-002` |
| **Local SMTP** | `axllent/mailpit` (Docker) | Real SMTP capture + web UI/API (`:8025`) | `T-2` | MUST | `ADR-007` |
| **Monitoring** | `prom/prometheus` + `grafana/grafana` (Docker) | Optional `--profile monitoring` dashboards | `T-30` | SHOULD | — |
| **CI** | GitHub Actions (`.github/workflows/ci.yml`) | Runs `ruff`, `mypy`, `pytest` on every push/PR | `T-1` | MUST | `NFR-10` |

> **Important rule (`AGENTS.md`):** Do **not** install Python packages globally or add packages to `pyproject.toml` outside the active `T-x` task without owner approval. In particular, **`aiosmtplib`** (`T-16`), **`cryptography`** (`T-22`), and **`python-ulid`** (if chosen over stdlib in `T-1`) must be explicitly confirmed before adding.

---

## 2. Part 1 — Host / System Tools (Checks & Expected Output)

Run these **before starting `M1` (`T-1`)**.

### 2.1 `git`

**Why:** Version control, short-lived feature branches (`feat/t-x-short-name`), diff review, safe reverts.

```powershell
# PowerShell
git --version
git config user.name
git config user.email
git remote -v
git status --short --branch
```

```bash
# Bash (macOS / Linux)
git --version
git config user.name
git config user.email
git remote -v
git status --short --branch
```

- **Expected:** `git version 2.x+`, name/email configured, `origin` points to `https://github.com/de-true-samuel/notifyflow.git`.
- **Install if missing:** [git-scm.com](https://git-scm.com/downloads) (Windows: `winget install Git.Git`).

### 2.2 `gh` (GitHub CLI — Optional / Recommended)

**Why:** Inspect CI runs, create PRs, verify repo settings from terminal.

```powershell
gh --version
gh auth status
```

- **Expected:** `gh version 2.x+` and `Logged in to github.com`.
- **Install if missing:** `winget install GitHub.cli` (macOS: `brew install gh`).

### 2.3 `uv` (Python Package & Environment Manager)

**Why:** Manages `.python-version`, `.venv`, `pyproject.toml`, `uv.lock`, and runs project tools (`uv run pytest`, `uv run ruff`, `uv run mypy`, `uv run alembic`).

```powershell
uv --version
```

- **Expected:** `uv 0.5+` (current machine has `0.12.13`).
- **Install if missing:**
  - Windows (PowerShell): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
  - macOS/Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`

### 2.4 Python Runtime (`3.12` Recommended Default vs `3.14`)

**Why:** Executes the API, workers, Alembic, and test suite. `ADR-001` recommends **`3.12`** for broadest wheel compatibility (`asyncpg`, `cryptography`, `opentelemetry-*`), while `3.14.3` is currently installed on this machine.

```powershell
# See all Python interpreters visible to uv
uv python list --only-installed

# Check default Python on PATH
python --version
```

- **If you confirm Python `3.12` (`OQ-1`):**
  ```powershell
  uv python install 3.12
  uv python list --only-installed   # confirm 3.12 appears
  ```
- **If you confirm Python `3.14` (`OQ-1`):** verify every wheel builds cleanly during `uv sync` / `docker compose build` (watch `asyncpg` and `cryptography`).
- **After `T-1` creates `.python-version`:**
  ```powershell
  Get-Content .python-version       # PowerShell (macOS/Linux: cat .python-version)
  uv run python --version           # Must match .python-version
  ```

### 2.5 Docker Engine & Docker Compose

**Why:** Runs PostgreSQL 16, Redis 7, Mailpit, API, independent channel workers, `webhook-sink`, and optional Prometheus/Grafana stack with a single command (`NFR-9`).

```powershell
docker --version
docker info --format "Server: {{.ServerVersion}} | OS: {{.OSType}} | Mem: {{.MemTotal}}"
docker compose version
```

- **Expected:**
  - `docker --version` prints `Docker version 24+` (current: `29.9.3`).
  - `docker info` succeeds **without** `Cannot connect to the Docker daemon` / pipe errors (proves Docker Desktop / daemon is actually running).
  - `docker compose version` prints `Docker Compose version v2+` or `v5+` (current: `v5.7.0`).
- **Install if missing:** Docker Desktop (Windows/macOS) or Docker Engine + Compose plugin (Linux).

### 2.6 `curl` (HTTP Smoke Testing)

**Why:** Manual checks against `/health`, `/ready`, `/events`, `/metrics`, and Mailpit API.

- **Windows PowerShell Gotcha:** Plain `curl` is an alias for `Invoke-WebRequest` in PowerShell 5.1. Always use **`curl.exe`** for standard curl flags (`-i`, `-H`, `-d`).
  ```powershell
  curl.exe --version
  ```
- **macOS/Linux:**
  ```bash
  curl --version
  ```

### 2.7 Optional Host CLI Tools (`psql`, `redis-cli`)

Not required on the host OS because you can run them inside the Docker containers once `T-2` is up:

```powershell
# Equivalent without installing host CLIs:
docker compose exec postgres psql -U notifyflow -d notifyflow -c "SELECT version();"
docker compose exec redis redis-cli PING
```

If you still want host CLIs for convenience:
- `psql`: `winget install PostgreSQL.PostgreSQL.16` (or `brew install libpq`)
- `redis-cli`: via WSL or Docker (`docker run --rm -it redis:7-alpine redis-cli -h host.docker.internal PING`)

---

## 3. Part 2 — Python Packages (Introduced Progressively via `uv`)

> Do **not** install these manually right now. They are added incrementally per task in `pyproject.toml` and locked in `uv.lock`.

### 3.1 Exact Package List by Task

**Core Runtime Dependencies:**
- `T-1`: `fastapi`, `uvicorn[standard]`, `pydantic-settings` *(pulls `pydantic` v2, `starlette`)*
- `T-2`: `sqlalchemy[asyncio]`, `asyncpg`, `redis`
- `T-3`: `alembic` *(plus `greenlet` if required by SQLAlchemy async on your platform)*
- `T-9`: `pyyaml`
- `T-11`: `jinja2`
- `T-16`: `aiosmtplib` *(confirm dependency approval before adding)*
- `T-22`: `cryptography` *(for `Fernet` secret encryption)*
- `T-24`: `httpx` *(promote from dev to runtime for `HttpWebhookProvider`)*
- `T-30`: `prometheus-client`
- `T-31` *(optional / Should)*: `opentelemetry-api`, `opentelemetry-sdk`, `opentelemetry-exporter-otlp`, `opentelemetry-instrumentation-fastapi`

**Dev / QA Dependencies (`[dependency-groups] dev`):**
- `T-1`: `pytest`, `httpx` *(FastAPI `TestClient`)*, `ruff`, `mypy`
- `T-2`: `pytest-asyncio`
- `T-9`: `types-PyYAML` *(for `mypy` strict typing)*

### 3.2 How to Verify Installed Packages (After `T-1+`)

```powershell
# 1. Confirm lockfile and virtual env are in sync (fails if stale)
uv sync --locked

# 2. Inspect installed versions and dependency tree
uv tree --depth 1
uv pip list

# 3. Verify package imports (only run checks for packages added by your current T-x+)
uv run python -c @"
import importlib
for mod in [
    'notifyflow', 'fastapi', 'uvicorn', 'pydantic', 'pydantic_settings',
    'sqlalchemy', 'asyncpg', 'alembic', 'redis', 'yaml', 'jinja2',
    'httpx', 'aiosmtplib', 'cryptography', 'prometheus_client',
]:
    try:
        m = importlib.import_module(mod)
        print(f'OK      {mod:20s} {getattr(m, \"__version__\", \"(installed)\")}')
    except ImportError:
        print(f'PENDING {mod:20s} (not added yet)')
"@
```

### 3.3 How to Verify Dev Tooling (`T-1+` Quality Gates)

```powershell
# Individual checks
uv run ruff --version
uv run mypy --version
uv run pytest --version
uv run alembic --version        # T-3+

# Standard repo verification command (from AGENTS.md)
uv run pytest && uv run ruff check . && uv run ruff format --check . && uv run mypy src tests
```

- **Expected:** All four commands exit with code `0` and zero errors.
- **Note:** Always run `uv run ...` so commands use the project `.venv`, never a stray global interpreter.

### 3.4 Verify `notifyflow` Package Layout & Import Rule

```powershell
uv run python -c "import notifyflow; print(notifyflow.__file__)"
```

- **Expected:** Path ends in `...\src\notifyflow\__init__.py` (proving `src` layout editable install works and imports use `notifyflow.*`, never `src.notifyflow.*`).

---

## 4. Part 3 — Docker Services & Infrastructure Checks (`T-2+`)

Once `docker-compose.yml` exists (`T-2`, extended through `M7`), use these exact checks to verify each service is healthy and speaking the right protocol.

### 4.1 Stack Health Overview

```powershell
docker compose ps
docker compose logs --tail=50 api postgres redis mailpit
```

### 4.2 PostgreSQL (`postgres:16-alpine`, default port `5432`)

```powershell
# 1. Container readiness probe
docker compose exec postgres pg_isready -U notifyflow -d notifyflow

# 2. Version & query check
docker compose exec postgres psql -U notifyflow -d notifyflow -c "SELECT version(); SELECT now() AT TIME ZONE 'UTC';"

# 3. Verify Alembic migrations & tables (T-3+)
uv run alembic current
docker compose exec postgres psql -U notifyflow -d notifyflow -c "\dt"
```

- **Expected:** `accepting connections`, `PostgreSQL 16.x`, tables include `events`, `outbox_events`, `notifications`, `delivery_attempts`, `templates`, `user_preferences`, `webhook_endpoints`, `api_keys`.

### 4.3 Redis (`redis:7-alpine`, default port `6379`)

```powershell
# 1. Liveness & version
docker compose exec redis redis-cli PING
docker compose exec redis redis-cli INFO server | Select-String "redis_version"

# 2. Inspect streams & consumer groups (T-8 / T-14+)
docker compose exec redis redis-cli XINFO STREAM events:ingest
docker compose exec redis redis-cli XINFO GROUPS events:ingest
docker compose exec redis redis-cli XLEN notifications:dlq
```

- **Expected:** `PONG`, `redis_version:7.x`. *(Note: `XINFO STREAM` errors with `no such key` until the first message or `MKSTREAM` group creation — that's normal before `T-8`/`T-14`.)*

### 4.4 Mailpit (`axllent/mailpit`, SMTP `1025`, Web UI & API `8025`)

```powershell
# Check Mailpit HTTP API responds
curl.exe -sf http://localhost:8025/api/v1/messages | Select-Object -First 1

# Or inspect in browser:
# http://localhost:8025
```

- **Expected:** JSON object (`{"total":...,"messages":[...]}`).

### 4.5 NotifyFlow API (`api`, port `8000`)

```powershell
# Liveness (T-1+) — public
curl.exe -i http://localhost:8000/health

# Readiness (T-2+) — checks PostgreSQL + Redis
curl.exe -i http://localhost:8000/ready

# Prometheus metrics (T-30+)
curl.exe -sf http://localhost:8000/metrics | Select-Object -First 20

# OpenAPI schema (T-1+)
curl.exe -sf http://localhost:8000/openapi.json | Select-Object -First 1
```

- **Expected:**
  - `/health` → `200 {"status":"ok","version":"0.1.0"}`
  - `/ready` → `200` when both DB and Redis are reachable, `503` if either is down

### 4.6 Local Webhook Sink (`webhook-sink`, port `8090`, `dev`/`test` profile, `T-25+`)

```powershell
docker compose --profile dev up -d webhook-sink
curl.exe -i http://localhost:8090/health
```

### 4.7 Prometheus & Grafana (`--profile monitoring`, `T-30+`)

```powershell
docker compose --profile monitoring up -d prometheus grafana

# Prometheus liveness & scrape targets
curl.exe -i http://localhost:9090/-/healthy
curl.exe -sf http://localhost:9090/api/v1/targets

# Grafana liveness
curl.exe -i http://localhost:3000/api/health
```

- **Expected:** Prometheus `200 Prometheus Server is Healthy.` with `api` target `health: "up"`; Grafana `200 {"database":"ok",...}` (UI at `http://localhost:3000`).

---

## 5. Part 4 — Port Map & Conflict Check

| Port | Service | Profile | Required From | Current Status (2026-12-21) |
|---|---|---|---|---|
| `5432` | PostgreSQL | default | `T-2` | ⚠️ **Occupied** (host PID `9244`) |
| `5433` | *(Other project)* `routing_engine_db` | — | — | Occupied (leave untouched) |
| `6379` | Redis 7 | default | `T-2` | ✅ Free |
| `1025` | Mailpit SMTP | default | `T-2` | ✅ Free |
| `8025` | Mailpit Web UI / API | default | `T-2` | ✅ Free |
| `8000` | NotifyFlow FastAPI | default | `T-1` / `T-2` | ✅ Free |
| `8090` | `webhook-sink` | `dev`/`test` | `T-25` | ✅ Free |
| `9090` | Prometheus | `monitoring` | `T-30` | ✅ Free |
| `3000` | Grafana | `monitoring` | `T-30` | ✅ Free |
| `4317` | OpenTelemetry OTLP gRPC | optional | `T-31` | ✅ Free |

**Check all NotifyFlow ports:**

```powershell
# PowerShell
foreach ($p in @(5432, 6379, 1025, 8025, 8000, 8090, 9090, 3000, 4317)) {
  $conn = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue
  if ($conn) {
    $pids = ($conn.OwningProcess | Select-Object -Unique) -join ","
    Write-Host "BUSY  :$p (PID: $pids)" -ForegroundColor Yellow
  } else {
    Write-Host "FREE  :$p" -ForegroundColor Green
  }
}
```

```bash
# Bash (Linux / macOS)
for p in 5432 6379 1025 8025 8000 8090 9090 3000 4317; do
  if lsof -iTCP:$p -sTCP:LISTEN -t >/dev/null 2>&1 || ss -ltn | grep -q ":$p "; then
    echo "BUSY  :$p"
  else
    echo "FREE  :$p"
  fi
done
```

**Handling the detected `:5432` conflict (before `T-2`):**
- Option A: Stop the local PostgreSQL Windows service (`services.msc` → `postgresql-x64-*` → Stop) if you don't need it while developing NotifyFlow.
- Option B *(safer if other apps use `:5432`)*: In `docker-compose.yml` (`T-2`), expose host port `5434:5432` (or use `${POSTGRES_HOST_PORT:-5432}:5432`) and set `DATABASE_URL=postgresql+asyncpg://notifyflow:notifyflow_dev_password@localhost:5434/notifyflow` in your local `.env`. Container-to-container traffic stays on `postgres:5432`.

---

## 6. Part 5 — Environment Variables & Secrets Readiness (`.env`)

Full variable reference lives in [../.env.example](../.env.example). Never commit `.env` or real secrets.

### 6.1 Create & Verify `.env`

```powershell
# PowerShell (run once before T-2)
Copy-Item .env.example .env

# Confirm Git ignores .env (MUST print .gitignore line!)
git check-ignore -v .env
```

```bash
# Bash
cp .env.example .env
git check-ignore -v .env
```

### 6.2 Generate Local Dev Secrets

```powershell
# Generate ADMIN_API_KEY_BOOTSTRAP
uv run python -c "import secrets; print('nf_live_' + secrets.token_urlsafe(32))"

# Generate WEBHOOK_SECRET_ENCRYPTION_KEY (requires cryptography, T-22+)
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

### 6.3 Required Env Vars by Milestone

| Milestone / Task | Env Vars That Must Be Valid |
|---|---|
| `T-1` | Defaults work (`APP_ENV`, `APP_NAME`, `LOG_LEVEL`) |
| `T-2` / `T-3` | `DATABASE_URL`, `REDIS_URL` |
| `T-4` | `ADMIN_API_KEY_BOOTSTRAP` (only used by bootstrap script) |
| `T-9` | `RULES_CONFIG_PATH` (default `config/rules/default.yaml`) |
| `T-10` | `DEFAULT_PREFERENCE_MISSING_POLICY` |
| `T-16` | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USE_TLS`, `EMAIL_FROM_ADDRESS` |
| `T-22` / `T-24` | `WEBHOOK_SECRET_ENCRYPTION_KEY` (valid Fernet key!), `WEBHOOK_ALLOWED_PRIVATE_HOSTS` (empty in prod!) |
| `T-30` | `PROMETHEUS_ENABLED`, `PROMETHEUS_METRICS_PATH` |
| `T-31` | `OTEL_ENABLED`, `OTEL_SERVICE_NAME`, `OTEL_EXPORTER_OTLP_ENDPOINT` |

---

## 7. Part 6 — All-in-One Environment Check Scripts

### 7.1 Windows (PowerShell)

Run from the repository root (`c:\Users\user\Documents\artifacts\notifyflow`):

```powershell
Write-Host "=== NotifyFlow Dev Environment Check ===" -ForegroundColor Cyan

# 1. Host tools
foreach ($t in @("git", "gh", "uv", "python", "docker", "curl.exe")) {
  $cmd = Get-Command $t -ErrorAction SilentlyContinue
  if ($cmd) {
    $ver = (& $cmd.Source --version 2>&1 | Select-Object -First 1)
    Write-Host "[OK]   $t -> $ver" -ForegroundColor Green
  } else {
    Write-Host "[MISS] $t" -ForegroundColor Red
  }
}

# 2. Docker daemon & Compose
$dcVer = docker compose version 2>&1
$dServer = docker info --format "{{.ServerVersion}}" 2>&1
if ($LASTEXITCODE -eq 0) {
  Write-Host "[OK]   docker daemon -> $dServer | $dcVer" -ForegroundColor Green
} else {
  Write-Host "[FAIL] docker daemon not running: $dServer" -ForegroundColor Red
}

# 3. Installed Python versions via uv
Write-Host "`n--- uv Python runtimes ---"
uv python list --only-installed

# 4. Ports
Write-Host "`n--- Port availability ---"
foreach ($p in @(5432, 6379, 1025, 8025, 8000, 8090, 9090, 3000, 4317)) {
  $busy = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue
  if ($busy) { Write-Host "[BUSY] :$p" -ForegroundColor Yellow }
  else       { Write-Host "[FREE] :$p" -ForegroundColor Green }
}

# 5. Repo files & project checks (skip gracefully before T-1/T-2)
Write-Host "`n--- Project state ---"
if (Test-Path .env) {
  Write-Host "[OK]   .env exists" -ForegroundColor Green
  git check-ignore -q .env
  if ($LASTEXITCODE -eq 0) { Write-Host "[OK]   .env is gitignored" -ForegroundColor Green }
  else { Write-Host "[FAIL] .env is NOT gitignored!" -ForegroundColor Red }
} else {
  Write-Host "[INFO] .env not created yet (copy .env.example before T-2)" -ForegroundColor Yellow
}

if (Test-Path pyproject.toml) {
  Write-Host "[OK]   pyproject.toml found — running tool check" -ForegroundColor Green
  uv run ruff --version
  uv run mypy --version
  uv run pytest --version
} else {
  Write-Host "[INFO] pyproject.toml not created yet (expected until T-1)" -ForegroundColor Yellow
}
```

### 7.2 macOS / Linux (Bash)

```bash
#!/usr/bin/env bash
set -u
echo "=== NotifyFlow Dev Environment Check ==="

for t in git gh uv python3 docker curl; do
  if command -v "$t" >/dev/null 2>&1; then
    echo "[OK]   $t -> $($t --version 2>&1 | head -n1)"
  else
    echo "[MISS] $t"
  fi
done

if docker info >/dev/null 2>&1; then
  echo "[OK]   docker daemon -> $(docker info --format '{{.ServerVersion}}') | $(docker compose version)"
else
  echo "[FAIL] docker daemon not running"
fi

echo "--- uv Python runtimes ---"
uv python list --only-installed

echo "--- Port availability ---"
for p in 5432 6379 1025 8025 8000 8090 9090 3000 4317; do
  if lsof -iTCP:"$p" -sTCP:LISTEN -t >/dev/null 2>&1 || ss -ltn 2>/dev/null | grep -q ":$p "; then
    echo "[BUSY] :$p"
  else
    echo "[FREE] :$p"
  fi
done

echo "--- Project state ---"
if [ -f .env ]; then
  git check-ignore -q .env && echo "[OK]   .env exists and is gitignored" || echo "[FAIL] .env is NOT gitignored!"
else
  echo "[INFO] .env not created yet (copy .env.example before T-2)"
fi

if [ -f pyproject.toml ]; then
  uv run ruff --version && uv run mypy --version && uv run pytest --version
else
  echo "[INFO] pyproject.toml not created yet (expected until T-1)"
fi
```

---

## 8. Milestone Readiness Gates

Quick check before starting each milestone:

- **Before `M1` (`T-1`):** `git`, `uv`, Docker running, Python version decided (`OQ-1` / `ADR-001`), confirm `ADR-002`, `ADR-003`, `ADR-011`.
- **Before `T-2` (Docker Compose):** Port `5432` conflict resolved (or alternate host port mapped), `6379`/`1025`/`8025`/`8000` free, `.env` created & gitignored.
- **Before `T-9` (Rules):** Confirm `pyyaml` + `types-PyYAML` in `pyproject.toml`.
- **Before `T-16` (Email SMTP):** Confirm `aiosmtplib` dependency; Mailpit healthy on `:1025` / `:8025`.
- **Before `T-22` (Webhooks CRUD):** Confirm `cryptography` dependency; real Fernet key in `WEBHOOK_SECRET_ENCRYPTION_KEY`; confirm `OQ-7`.
- **Before `T-30` (Observability):** Ports `9090` and `3000` free; `prometheus-client` installed.
- **Before `T-31` (OpenTelemetry):** Decide whether to include `opentelemetry-*` deps (optional `[SHOULD]`).
- **Before `M8` / `T-32` (Failure tests):** Real PostgreSQL, Redis, Mailpit, and `webhook-sink` reachable from `pytest`.

---

## 9. Common Setup Gotchas & Fixes

| Symptom | Cause | Fix |
|---|---|---|
| `curl -i` fails in PowerShell (`A parameter cannot be found`) | `curl` aliases `Invoke-WebRequest` | Use `curl.exe` instead of `curl` |
| `docker compose up` fails on `port 5432 already allocated` | Local PostgreSQL or another container holds `:5432` | Stop host PG service, OR map `5434:5432` in Compose & update `DATABASE_URL` in `.env` |
| `ModuleNotFoundError: No module named 'notifyflow'` | Running `python` / `pytest` outside `uv` or missing `src` install | Always use `uv run ...`; verify `uv sync` installs editable `notifyflow` |
| `No module named 'src.notifyflow'` | Wrong import path | Always import as `notifyflow.*`, never `src.notifyflow.*` |
| `asyncpg` or `cryptography` fails to build wheel on Python `3.14` | Pre-release wheel lag for newest Python minor | Use Python `3.12` via `uv python install 3.12` (`ADR-001`) |
| `mypy` complains `Library stubs not installed for "yaml"` | Missing stub package | Add `types-PyYAML` to `dev` deps in `T-9` |
| `Cannot connect to the Docker daemon` | Docker Desktop isn't started | Launch Docker Desktop and wait for engine status green |
| `XINFO STREAM` returns `ERR no such key` | Stream not created yet | Expected before first `XADD` or `XGROUP CREATE ... MKSTREAM` |
| Git warnings: `LF will be replaced by CRLF` | Windows default `core.autocrlf=true` | Harmless; keep CI scripts LF-clean (optional `.gitattributes` if desired) |
