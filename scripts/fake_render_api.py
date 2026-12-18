"""A fake Render API for a local dress rehearsal of the database swap.

It implements only the endpoints the controller uses. Its "Postgres instances"
are real databases on a local PostgreSQL server, and a "deploy" restarts a real
local backend (uvicorn) with the service's env vars. Like Render's free plan it
allows only one database per workspace.

Run (from the project folder, local PostgreSQL 16 running):
    uvicorn scripts.fake_render_api:app --port 8790

Settings (env vars): FAKE_PG_ADMIN_URL, FAKE_BACKEND_PORT, FAKE_ADMIN_TOKEN.
``POST /fake/fail-next-create`` makes the next create time out after it has
created the database, to rehearse ``resume``.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from itertools import count

import httpx2 as httpx
import psycopg
from fastapi import FastAPI, HTTPException, Response
from sqlalchemy.engine import make_url

PG_ADMIN_URL = os.environ.get("FAKE_PG_ADMIN_URL", "postgresql://localhost:5432/postgres")
BACKEND_PORT = int(os.environ.get("FAKE_BACKEND_PORT", "8770"))
ADMIN_TOKEN = os.environ.get("FAKE_ADMIN_TOKEN", "fake-admin-token")
OWNER = {"id": "tea-fake", "name": "Fake workspace", "email": "fake@example.com", "type": "team"}
SERVICE_ID = "srv-fake"
INITIAL_DB = "dpg-initial"

_ids = count(1)
_postgres: dict[str, dict] = {}
_env: dict[str, str] = {}
_deploys: dict[str, dict] = {}
_backend: subprocess.Popen | None = None
_fail_next_create = False


def _db_name(postgres_id: str) -> str:
    return "fake_" + postgres_id.replace("-", "_")


def _db_url(postgres_id: str) -> str:
    return (
        make_url(PG_ADMIN_URL)
        .set(database=_db_name(postgres_id))
        .render_as_string(hide_password=False)
    )


def _admin_sql(sql: str) -> None:
    with psycopg.connect(PG_ADMIN_URL, autocommit=True) as connection:
        connection.execute(sql)


def _new_instance(postgres_id: str, name: str, ip_allow_list: list[dict]) -> dict:
    now = datetime.now(UTC)
    return {
        "id": postgres_id,
        "name": name,
        "status": "creating",
        "plan": "free",
        "region": "frankfurt",
        "version": "16",
        "owner": OWNER,
        "ipAllowList": ip_allow_list,
        "createdAt": now.isoformat(),
        "expiresAt": (now + timedelta(days=30)).isoformat(),
        "_polls": 0,
    }


def _public(instance: dict) -> dict:
    return {k: v for k, v in instance.items() if not k.startswith("_")}


def _start_backend() -> None:
    global _backend
    if _backend is not None:
        _backend.terminate()
        _backend.wait(timeout=10)
    env = {**os.environ, **_env}
    _backend = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--port", str(BACKEND_PORT)],
        env=env,
    )


def _exists(postgres_id: str) -> bool:
    with psycopg.connect(PG_ADMIN_URL) as connection:
        row = connection.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (_db_name(postgres_id),)
        ).fetchone()
    return row is not None


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """One available database and a running backend, like a fresh Render setup."""
    all_ips = [{"cidrBlock": "0.0.0.0/0", "description": "all"}]
    instance = _new_instance(INITIAL_DB, "tracker-db", all_ips)
    instance["status"] = "available"
    _postgres[INITIAL_DB] = instance
    if not _exists(INITIAL_DB):
        _admin_sql(f'CREATE DATABASE "{_db_name(INITIAL_DB)}"')
    _env.update(DATABASE_URL=_db_url(INITIAL_DB), ADMIN_TOKEN=ADMIN_TOKEN, MAINTENANCE_MODE="false")
    _start_backend()
    yield
    if _backend is not None:
        _backend.terminate()


app = FastAPI(title="Fake Render API", lifespan=lifespan)


# ---- workspaces and services --------------------------------------------------------


@app.get("/v1/owners")
def list_owners() -> list[dict]:
    return [{"owner": OWNER, "cursor": "0"}]


@app.get("/v1/services")
def list_services() -> list[dict]:
    return [{"service": get_service(SERVICE_ID), "cursor": "0"}]


@app.get("/v1/services/{service_id}")
def get_service(service_id: str) -> dict:
    if service_id != SERVICE_ID:
        raise HTTPException(404, "service not found")
    return {"id": SERVICE_ID, "name": "tracker-api", "ownerId": OWNER["id"]}


@app.put("/v1/services/{service_id}/env-vars/{key}")
def set_env_var(service_id: str, key: str, body: dict) -> dict:
    get_service(service_id)
    _env[key] = body["value"]
    return {"key": key, "value": body["value"]}


@app.post("/v1/services/{service_id}/deploys", status_code=201)
def trigger_deploy(service_id: str) -> dict:
    get_service(service_id)
    deploy_id = f"dep-{next(_ids)}"
    _start_backend()
    _deploys[deploy_id] = {"id": deploy_id, "status": "update_in_progress"}
    return _deploys[deploy_id]


@app.get("/v1/services/{service_id}/deploys/{deploy_id}")
async def get_deploy(service_id: str, deploy_id: str) -> dict:
    deploy = _deploys.get(deploy_id)
    if deploy is None:
        raise HTTPException(404, "deploy not found")
    if deploy["status"] != "live":
        try:
            async with httpx.AsyncClient(timeout=2) as client:
                await client.get(f"http://127.0.0.1:{BACKEND_PORT}/health")
            deploy["status"] = "live"
        except httpx.TransportError:
            pass
    return deploy


# ---- Postgres ---------------------------------------------------------------------------


@app.get("/v1/postgres")
def list_postgres() -> list[dict]:
    return [{"postgres": _public(p), "cursor": p["id"]} for p in _postgres.values()]


@app.get("/v1/postgres/{postgres_id}")
def get_postgres(postgres_id: str) -> dict:
    instance = _postgres.get(postgres_id)
    if instance is None:
        raise HTTPException(404, "not found")
    instance["_polls"] += 1
    if instance["status"] == "creating" and instance["_polls"] >= 2:
        instance["status"] = "available"
    return _public(instance)


@app.post("/v1/postgres", status_code=201)
async def create_postgres(body: dict) -> dict:
    global _fail_next_create
    if _postgres:
        raise HTTPException(400, "free tier limit: only one free database per workspace")
    postgres_id = f"dpg-fake{next(_ids)}"
    _admin_sql(f'CREATE DATABASE "{_db_name(postgres_id)}"')
    _postgres[postgres_id] = _new_instance(postgres_id, body["name"], body.get("ipAllowList", []))
    if _fail_next_create:
        _fail_next_create = False
        await asyncio.sleep(30)  # longer than the controller's 15 s timeout
    return _public(_postgres[postgres_id])


@app.delete("/v1/postgres/{postgres_id}", status_code=204)
def delete_postgres(postgres_id: str) -> Response:
    if _postgres.pop(postgres_id, None) is None:
        raise HTTPException(404, "not found")
    _admin_sql(f'DROP DATABASE IF EXISTS "{_db_name(postgres_id)}" WITH (FORCE)')
    return Response(status_code=204)


@app.get("/v1/postgres/{postgres_id}/connection-info")
def connection_info(postgres_id: str) -> dict:
    if postgres_id not in _postgres:
        raise HTTPException(404, "not found")
    url = _db_url(postgres_id)
    return {
        "password": "",
        "internalConnectionString": url,
        "externalConnectionString": url,
        "psqlCommand": f"psql {url}",
    }


# ---- rehearsal controls ------------------------------------------------------------------


@app.post("/fake/fail-next-create")
def fail_next_create() -> dict:
    global _fail_next_create
    _fail_next_create = True
    return {"fail_next_create": True, "at": time.time()}
