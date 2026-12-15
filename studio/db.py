"""MongoDB access (pymongo). Documents use string ids (uuid hex) so they travel as JSON as-is."""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
from uuid import uuid4

from studio.settings import settings


def new_id() -> str:
    return uuid4().hex[:16]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@lru_cache
def database():
    from pymongo import MongoClient
    client = MongoClient(settings().mongo_url, serverSelectionTimeoutMS=3000)
    db = client[settings().mongo_db]
    db.drawings.create_index("project_id")
    db.screens.create_index([("drawing_id", 1), ("index", 1)])
    db.screen_versions.create_index([("screen_id", 1), ("version", -1)])
    return db


def col(name: str):
    return database()[name]


def ping() -> bool:
    try:
        database().client.admin.command("ping")
        return True
    except Exception:
        return False


def out(doc: dict | None) -> dict | None:
    """Mongo document -> API JSON (id instead of _id)."""
    if doc is None:
        return None
    d = dict(doc)
    d["id"] = d.pop("_id")
    return d
