from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePosixPath

from . import Capability, SourceAdapter, Tool, require_zh_user_text


@dataclass(frozen=True, slots=True)
class AdapterRegistry:
    adapters: tuple[SourceAdapter, ...]

    def __post_init__(self) -> None:
        occupied: set[str] = set()
        suffix_owners: dict[str, str] = {}
        for adapter in self.adapters:
            if adapter.key in occupied:
                raise ValueError(f"duplicate source adapter key: {adapter.key!r}")
            occupied.add(adapter.key)
            for capability in adapter.capabilities:
                require_zh_user_text(capability.title, f"capability {capability.key!r} title")
            if set(adapter.suffix_languages) != set(adapter.suffixes):
                raise ValueError(f"source adapter {adapter.key!r} must label every declared suffix")
            for suffix, language in adapter.suffix_languages.items():
                if suffix != suffix.lower() or not suffix.startswith("."):
                    raise ValueError(f"invalid source suffix: {suffix!r}")
                if not language:
                    raise ValueError(f"empty language label for source suffix: {suffix!r}")
                owner = suffix_owners.get(suffix)
                if owner is not None:
                    raise ValueError(
                        f"source suffix {suffix!r} is declared by {owner!r} and {adapter.key!r}"
                    )
                suffix_owners[suffix] = adapter.key

    @property
    def suffixes(self) -> frozenset[str]:
        return frozenset(suffix for adapter in self.adapters for suffix in adapter.suffixes)

    @property
    def suffix_languages(self) -> dict[str, str]:
        return {
            suffix: language
            for adapter in self.adapters
            for suffix, language in adapter.suffix_languages.items()
        }

    def language_for_path(self, path: str) -> str | None:
        return self.suffix_languages.get(PurePosixPath(path).suffix.lower())

    @property
    def capabilities(self) -> tuple[Capability, ...]:
        return tuple(capability for adapter in self.adapters for capability in adapter.capabilities)

    @property
    def tools(self) -> tuple[Tool, ...]:
        by_key: dict[str, Tool] = {}
        for adapter in self.adapters:
            for tool in adapter.tools:
                by_key.setdefault(tool.key, tool)
        return tuple(sorted(by_key.values(), key=lambda item: (item.order, item.key)))


@lru_cache(maxsize=1)
def builtin_registry() -> AdapterRegistry:
    from .configuration import CONFIGURATION_ADAPTER
    from .go import GO_ADAPTER
    from .html import HTML_ADAPTER
    from .java import JAVA_ADAPTER
    from .javascript_typescript import JAVASCRIPT_TYPESCRIPT_ADAPTER
    from .python import PYTHON_ADAPTER
    from .shell import SHELL_ADAPTER
    from .sql import SQL_ADAPTER

    # Adding a language is intentionally one adapter plus one registry entry.
    return AdapterRegistry(
        (
            JAVA_ADAPTER,
            PYTHON_ADAPTER,
            JAVASCRIPT_TYPESCRIPT_ADAPTER,
            HTML_ADAPTER,
            SHELL_ADAPTER,
            GO_ADAPTER,
            CONFIGURATION_ADAPTER,
            SQL_ADAPTER,
        )
    )
