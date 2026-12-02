# ReqogniLoom — Developer Task Runner
#
# Deployment-example compose files live in deploy/ (docker-compose.yml =
# full stack, docker-compose.minimal.yml = slim), test overlay lives in
# testing/ (docker-compose.test.yml) — see README.md "Deployment" section.
# Neither is in the repo root, so every invocation needs `--project-directory
# .` (pins .env lookup + relative bind-mount paths, e.g. ./backend, to the
# repo root instead of deploy/'s own directory) — the *_COMPOSE variables
# below bake that in so you never have to type it.
#
# Test targets build dedicated, source-mounted `backend-test`/`frontend-test`
# services (testing/docker-compose.test.yml). That file is a STANDALONE Compose
# project with its own `name:` (`<project>-test`) and its own ephemeral
# `postgres-test`/`redis-test` services (#1387): the suite therefore does NOT
# need `make up` and can never reconcile or mutate the containers of the
# running dev/production stack (a shared project name plus a different file set
# was exactly what relabelled postgres/redis and pointed them at this
# checkout). The test containers stay up between runs for inspection — drop
# them with: make test-down
#
# The project name is PINNED with a CLI `-p` (TEST_PROJECT below), because that
# is the only level that outranks everything else. Compose precedence is
# `-p` > `COMPOSE_PROJECT_NAME` (process env or .env) > `name:` in the file >
# directory basename. Without the `-p`, an exported
# `COMPOSE_PROJECT_NAME=reqogniloom` would resolve `make test-down` to the
# PRODUCTION project and run `down --volumes --remove-orphans` against it —
# exactly the blast radius #1387 exists to close. The dev/minimal/wipe stacks
# follow the same rule since #2134 (DEV_PROJECT below; `make wipe` is `down -v`).
#
# WHY NOT `exec` INTO backend/frontend DIRECTLY: those services may be
# running a prebuilt registry image with no source mount (see
# testing/docker-compose.test.yml header) — `docker compose exec backend
# pytest` would then collect 0 tests instead of failing loudly, or with
# tests missing entirely from the image, `.dockerignore` already strips
# them on purpose.
#
# IMPORTANT: `make test` runs unit + integration tests only (backend pytest +
# frontend vitest). It NEVER runs Playwright E2E tests — those are resource-
# and time-intensive and must be invoked explicitly via `make test-e2e`.

COMPOSE ?= docker-compose

# One project name for the dev/minimal/wipe stacks, pinned with `-p` (#2134).
# `-p` is the only precedence level above COMPOSE_PROJECT_NAME (process env or
# .env), so an exported `COMPOSE_PROJECT_NAME` can no longer re-point `make up`,
# `make minimal` or `make wipe` at another checkout's stack. `make wipe` runs
# `down -v`: un-pinned it deleted the volumes of whatever project the name
# resolved to. Compose interpolates `${COMPOSE_PROJECT_NAME}` from the RESOLVED
# project name, so the dev override's locally built images
# (`${COMPOSE_PROJECT_NAME}-backend:dev`) keep matching their project: with
# `-p reqogniloom` exported and COMPOSE_PROJECT_NAME=eviscerate in the
# environment, `config` still resolves `reqogniloom-backend:dev`.
# DEV_PROJECT is the deliberate override knob (command line or env) for a second
# checkout; COMPOSE_PROJECT_NAME is not, and must stay without effect here.
DEV_PROJECT ?= reqogniloom
DEV_COMPOSE := $(COMPOSE) -p $(DEV_PROJECT) -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml --project-directory .
MINIMAL_COMPOSE := $(COMPOSE) -p $(DEV_PROJECT) -f deploy/docker-compose.minimal.yml --project-directory .
# Standalone: the test stack must NOT load deploy/docker-compose.yml (#1387).
# Loading it made Compose resolve the same project name with a different file
# set, which reconciled (relabelled/recreated) the running stack's
# postgres/redis. `--project-directory .` keeps paths/env lookup at the repo
# root.
#
# `-p` is mandatory, not cosmetic: it is the only precedence level above
# COMPOSE_PROJECT_NAME (see header), so it guarantees the test stack can never
# be redirected onto the dev/production project. Keep it in sync with the
# file's `name:` fallback (`<project>-test`).
TEST_PROJECT := $(if $(COMPOSE_PROJECT_NAME),$(COMPOSE_PROJECT_NAME)-test,reqogniloom-test)
TEST_COMPOSE := $(COMPOSE) -p $(TEST_PROJECT) -f testing/docker-compose.test.yml --project-directory .

# `make wipe` (plan D3.3, #792 point 13): the off-host overlay is mandatory for
# a wipe, because `down -v` also deletes `postgres_backup_data` — only the copy
# exported to BACKUP_OFFHOST_DIR survives.
WIPE_COMPOSE := $(COMPOSE) -p $(DEV_PROJECT) -f deploy/docker-compose.yml -f deploy/docker-compose.offhost.yml --project-directory .
# `make` does not read .env, but the off-host destination normally lives there.
# Command line/env wins; otherwise take the last uncommented value from .env so
# the verification step inspects the same directory Compose writes to.
BACKUP_OFFHOST_DIR ?= $(shell sed -n 's/^BACKUP_OFFHOST_DIR=//p' .env 2>/dev/null | tail -n 1 | tr -d '\r')

.PHONY: up down wipe minimal minimal-down honcho qdrant qdrant-down build release-bump test test-backend test-frontend test-down test-e2e test-e2e-sharded test-e2e-sharded-clean test-e2e-sharded-drop-template test-e2e-reseed help

## up: Start the full dev stack (hot-reload override applied)
up:
	$(DEV_COMPOSE) up -d

## down: Stop the full dev stack
down:
	$(DEV_COMPOSE) down

## wipe: DESTRUCTIVE — take a fresh off-host backup, verify it, then `down -v`. Requires CONFIRM=yes and BACKUP_OFFHOST_DIR
wipe:
	@if [ "$(CONFIRM)" != "yes" ]; then \
		echo "refusing to wipe: pass CONFIRM=yes — this deletes the postgres/redis/honcho/qdrant volumes" >&2; \
		exit 1; \
	fi
	@if [ -z "$(BACKUP_OFFHOST_DIR)" ]; then \
		echo "refusing to wipe: BACKUP_OFFHOST_DIR is not set — set it in .env or pass it on the command line" >&2; \
		exit 1; \
	fi
	$(WIPE_COMPOSE) run --rm -e BACKUP_ONCE=true -e BACKUP_INITIAL_DELAY=0 postgres-backup
	./deploy/check-offhost-backup.sh "$(BACKUP_OFFHOST_DIR)"
	$(WIPE_COMPOSE) --profile honcho --profile qdrant down -v

## minimal: Start the minimal stack (postgres, redis, backend, migrate, frontend)
minimal:
	$(MINIMAL_COMPOSE) up -d

## minimal-down: Stop the minimal stack
minimal-down:
	$(MINIMAL_COMPOSE) down

## honcho: Add the optional Honcho memory backend to the running dev stack
honcho:
	$(DEV_COMPOSE) --profile honcho up -d

## qdrant: Add the optional Qdrant vector backend to the running dev stack (ADR-020; opt-in only, pgvector stays the default — also set MEMORY_BACKEND=qdrant + QDRANT_BASE_URL=http://qdrant:6333 in .env)
qdrant:
	$(DEV_COMPOSE) --profile qdrant up -d

## qdrant-down: Stop just the qdrant service (leaves the rest of the stack running)
qdrant-down:
	$(DEV_COMPOSE) --profile qdrant stop qdrant

## build: Build images with real version/commit/build-time stamped in (scripts/build.sh)
build:
	./scripts/build.sh

## release-bump: Bump every version carrier (incl. Hermes plugins), re-render docs and run the release gates. Usage: make release-bump NEW_VERSION=1.8.0-beta.22 (release branch only)
release-bump:
	python scripts/bump_version.py --version "$(NEW_VERSION)"

## test: Run backend (pytest) + frontend (vitest) tests — NO E2E
test: test-backend test-frontend

## test-backend: Run backend unit + integration tests (pytest)
test-backend:
	$(TEST_COMPOSE) run --rm backend-test

## test-frontend: Run frontend unit tests (vitest)
test-frontend:
	$(TEST_COMPOSE) run --rm frontend-test

## test-down: Remove the isolated test stack (postgres-test/redis-test + test containers)
test-down:
	$(TEST_COMPOSE) down --volumes --remove-orphans

# ---------------------------------------------------------------------------
# E2E (Playwright) — see README.md "End-to-End Tests (Playwright)"
#
# MODEL: seed ONCE, then run as often as you like. The suite is built to be
# idempotent against a persistently seeded stack (#947) — specs create their own
# fixtures and clean them up, so repeated runs do not need a re-seed and must not
# get one implicitly: a `reseed` folded into `test-e2e` would paper over exactly
# the state-dependency this suite was hardened against, and make a red run
# unreproducible.
#
# So seeding stays an explicit target. Run it once after `make up`, or whenever
# the checks below say the stack drifted.
# ---------------------------------------------------------------------------

# Commands inside the backend container (not host shell), so they work the same
# on Windows and Linux.
E2E_SEED_CMD := $(DEV_COMPOSE) exec -T backend python manage.py

## test-e2e: REFERENCE/CERTIFICATION E2E run — one stack, one serial Playwright pass (workers: 1). Manual only. Assumes a seeded stack; see test-e2e-reseed
test-e2e:
	cd e2e && npm install && npx playwright test

## test-e2e-sharded: Speed mode — run the suite as N shards against N isolated disposable stacks in parallel (E2E_SHARDS=2 default, cap 4). Not the certification run.
test-e2e-sharded:
	E2E_SHARDS="$(E2E_SHARDS)" E2E_ONLY="$(E2E_ONLY)" E2E_GREP="$(E2E_GREP)" \
		E2E_EXTRA_ARGS="$(E2E_EXTRA_ARGS)" E2E_ALLOW_TIGHT_RAM="$(E2E_ALLOW_TIGHT_RAM)" \
		E2E_SEED_TEMPLATE="$(E2E_SEED_TEMPLATE)" \
		E2E_SEED_TEMPLATE_REBUILD="$(E2E_SEED_TEMPLATE_REBUILD)" \
		bash scripts/e2e-sharded.sh

## test-e2e-sharded-drop-template: Delete the cached seed template (forces the next sharded run to re-seed once, ~13 min)
test-e2e-sharded-drop-template:
	bash scripts/e2e-sharded.sh --drop-template

## test-e2e-sharded-clean: Remove leftover reqogniloom-shard-* projects from an interrupted sharded run (touches ONLY those projects)
# Delegates to the script's leftovers-only mode: it removes by exact compose
# project label and never starts a stack, so it is safe to run at any time.
test-e2e-sharded-clean:
	bash scripts/e2e-sharded.sh --clean-leftovers

## test-e2e-reseed: Re-seed the E2E prerequisites (seed_demo + seed_toothbrush + global attribute definitions) and smoke-test the stack. Idempotent.
test-e2e-reseed:
	@echo "==> seeding E2E prerequisites (all three commands are idempotent)"
	$(E2E_SEED_CMD) seed_demo
	$(E2E_SEED_CMD) seed_toothbrush
	$(E2E_SEED_CMD) bootstrap_attribute_definitions
	@echo "==> smoke-testing the stack with the same precondition guard Playwright uses"
	cd e2e && npm install && npx playwright test tests/needs-cross-boundary.spec.ts

## help: List available targets
help:
	@grep -E '^## ' $(MAKEFILE_LIST) | sed 's/^## //'
