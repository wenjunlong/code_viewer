from __future__ import annotations

from functools import lru_cache
from importlib.resources import files

import yaml

from .source_adapters import require_zh_user_text


@lru_cache(maxsize=1)
def unsupported_capabilities() -> tuple[dict[str, str], ...]:
    resource = files("a_system").joinpath("unsupported.yaml")
    document = yaml.safe_load(resource.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("version") != 1:
        raise ValueError("unsupported.yaml version must be 1")
    entries = document.get("capabilities", [])
    if not isinstance(entries, list):
        raise ValueError("unsupported.yaml capabilities must be a list")

    capabilities: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("unsupported.yaml capability entries must be mappings")
        key = entry.get("key")
        title = entry.get("title")
        status = entry.get("status")
        limitation = entry.get("limitation")
        values = (key, title, status, limitation)
        if not all(isinstance(value, str) and value.strip() for value in values):
            raise ValueError("unsupported.yaml capability entries require non-empty string fields")
        if status != "unsupported":
            raise ValueError("unsupported.yaml may only declare unsupported capabilities")
        if key in seen:
            raise ValueError(f"duplicate unsupported capability: {key}")
        seen.add(key)
        require_zh_user_text(title, f"unsupported capability {key!r} title")
        require_zh_user_text(limitation, f"unsupported capability {key!r} limitation")
        capabilities.append(
            {"key": key, "title": title, "status": status, "limitation": limitation}
        )
    return tuple(capabilities)
