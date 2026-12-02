from __future__ import annotations

import functools

import yaml

from ..config import settings


@functools.lru_cache(maxsize=1)
def _load() -> dict:
    return yaml.safe_load((settings.curated_dir / "departments.yaml").read_text(encoding="utf-8"))


def all_departments() -> list[dict]:
    return _load()["departments"]


def university() -> dict:
    return _load()["university"]


def department(dep_id: str | None) -> dict | None:
    return next((d for d in all_departments() if d["id"] == dep_id), None)


def name(dep_id: str | None) -> str:
    d = department(dep_id)
    return d["name"] if d else (dep_id or "General enquiries")


def verified_contact(dep_id: str) -> dict:
    d = department(dep_id) or {}
    out = {}
    for k in ("email", "phone", "hours", "location"):
        if d.get(k) and (d.get(f"{k}_verified") or k == "location"):
            out[k] = d[k]
    return out
