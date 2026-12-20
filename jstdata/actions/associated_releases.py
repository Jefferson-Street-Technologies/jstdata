"""Collect release ids associated with an entity or metric via ``/query``."""

from __future__ import annotations

from typing import Optional, Sequence

from ..client import JSTDataClient
from ..models import Release


def collect_associated_releases(
    client: JSTDataClient,
    *,
    entity: Optional[Sequence[str]] = None,
    metric: Optional[Sequence[str]] = None,
    limit: int = 40,
) -> list[Release]:
    """Return distinct releases seen on recent observations for the resource.

    ``GET /release`` cannot filter by entity/metric, so we page ``/query``
    (tail=1) and resolve each distinct ``release_id``.
    """
    entities = [e for e in (entity or []) if e]
    metrics = [m for m in (metric or []) if m]
    if not entities and not metrics:
        return []
    try:
        rows = client.query(
            entity=entities or None,
            metric=metrics or None,
            tail=1,
            limit=limit,
        )
    except Exception:  # noqa: BLE001
        return []
    ordered: list[str] = []
    for series in rows or []:
        for obs in getattr(series, "observations", None) or []:
            rid = str(getattr(obs, "release_id", "") or "").strip()
            if rid and rid not in ordered:
                ordered.append(rid)
    out: list[Release] = []
    for rid in ordered[:24]:
        try:
            out.append(client.get_release(rid))
        except Exception:  # noqa: BLE001
            # Keep a stub so the id is still browsable if the detail call fails.
            from datetime import date

            out.append(
                Release(id=rid, label=rid, release_date=date.today(), source="")
            )
    return out
