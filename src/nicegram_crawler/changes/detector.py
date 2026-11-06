"""Generic normalized-structure and binary artifact comparison."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from nicegram_crawler.changes.models import ChangeKind, ComparisonResult, ItemChange
from nicegram_crawler.core.exceptions import ChangeDetectionError


def compare_structured(
    previous: Mapping[str, Any] | None, current: Mapping[str, Any] | None
) -> ComparisonResult:
    """Compare normalized mappings by key; nested values are compared as units."""
    if previous is None and current is None:
        return ComparisonResult()
    old = previous or {}
    new = current or {}
    try:
        added = [ItemChange(key=key, current=new[key]) for key in sorted(new.keys() - old.keys())]
        removed = [
            ItemChange(key=key, previous=old[key]) for key in sorted(old.keys() - new.keys())
        ]
        modified = [
            ItemChange(key=key, previous=old[key], current=new[key])
            for key in sorted(old.keys() & new.keys())
            if old[key] != new[key]
        ]
    except (TypeError, AttributeError) as exc:
        raise ChangeDetectionError(
            f"Structured comparison requires mappings with sortable keys: {exc}"
        ) from exc
    return ComparisonResult(added=added, modified=modified, removed=removed)


@dataclass(frozen=True, slots=True)
class BinaryArtifact:
    sha256: str
    size_bytes: int
    metadata: Mapping[str, Any]


def compare_binary(
    previous: BinaryArtifact | None, current: BinaryArtifact | None
) -> ComparisonResult:
    """Compare binary fingerprints and metadata without reading artifact contents."""
    if previous is None and current is None:
        return ComparisonResult()
    if previous is None:
        assert current is not None
        return ComparisonResult(added=[ItemChange(key="artifact", current=asdict(current))])
    if current is None:
        return ComparisonResult(removed=[ItemChange(key="artifact", previous=asdict(previous))])
    if previous.sha256 == current.sha256 and previous.size_bytes == current.size_bytes:
        if dict(previous.metadata) == dict(current.metadata):
            return ComparisonResult()
    return ComparisonResult(
        modified=[
            ItemChange(
                key="artifact",
                previous={
                    **previous.metadata,
                    "sha256": previous.sha256,
                    "size_bytes": previous.size_bytes,
                },
                current={
                    **current.metadata,
                    "sha256": current.sha256,
                    "size_bytes": current.size_bytes,
                },
            )
        ]
    )


def event_items(result: ComparisonResult) -> dict[str, list[ItemChange]]:
    """Return event-compatible item fields; unchanged results have empty lists."""
    if result.kind == ChangeKind.UNCHANGED:
        return {"added_items": [], "modified_items": [], "removed_items": []}
    return {
        "added_items": result.added,
        "modified_items": result.modified,
        "removed_items": result.removed,
    }
