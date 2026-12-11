"""Propose a query (metrics×entities) or a single release from one utterance.

Host searches the catalog (progress streamed to the footer), local Qwen only
picks among returned hits / emits a search plan — never invents ids.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Optional, Sequence

from ..client import JSTDataClient
from ..ops import discovery as disc
from .local_llm import complete_free_json, model_available, resolve_llama_cli

ProgressFn = Callable[[str], None]
CancelFn = Callable[[], bool]

_PLAN_PROMPT = (
    "You plan a Jefferson Street catalog lookup. Reply with ONE JSON object only. "
    "Choose kind query (metrics for an entity) or release (one filing/release). "
    "Examples:\n"
    '{"kind":"query","title":"Pakistan macro","entity_query":"pakistan",'
    '"metric_queries":["gdp","inflation","exchange rate"]}\n'
    '{"kind":"query","title":"Air Products","entity_query":"air products",'
    '"metric_queries":["revenues","assets","share price"]}\n'
    '{"kind":"release","title":"NVIDIA latest filing","release_query":"nvidia 10-k"}\n'
    '{"kind":"clarify","message":"…"}\n'
    "Use short search phrases, not invented catalog ids. "
    "For companies keep the full company name in entity_query (not a ticker guess). "
    "kind=release only when the user asked for a filing/10-K/10-Q/8-K/release."
)

_STOP = frozenset(
    {
        "i",
        "want",
        "wanna",
        "show",
        "see",
        "get",
        "a",
        "an",
        "the",
        "to",
        "on",
        "for",
        "me",
        "please",
        "latest",
        "rundown",
        "state",
        "of",
        "right",
        "now",
        "about",
        "look",
        "up",
        "find",
        "and",
        "with",
        "from",
    }
)

_RELEASE_STOP = frozenset(
    {
        "latest",
        "filing",
        "filings",
        "release",
        "releases",
        "10k",
        "10q",
        "8k",
        "edgar",
        "stock",
        "price",
        "prices",
        "yfinance",
        "yahoo",
    }
)

_MACRO_DEFAULTS = ["gdp", "inflation", "unemployment", "exchange rate"]
_COMPANY_DEFAULTS = ["revenues", "assets", "net income", "share price"]
_PRICE_HINTS = (
    "stock price",
    "share price",
    "closing price",
    "close price",
    "daily close",
    "equity price",
    "yfinance",
)


def _tokens(text: str) -> list[str]:
    return [
        t
        for t in re.split(r"\W+", (text or "").lower())
        if t and t not in _STOP and len(t) > 1
    ]


def _row_id_label(row: Any) -> tuple[str, str]:
    if isinstance(row, dict):
        rid = str(row.get("id") or "").strip()
        label = str(row.get("label") or row.get("name") or rid).strip()
        return rid, label or rid
    rid = str(getattr(row, "id", "") or "").strip()
    label = str(
        getattr(row, "label", None)
        or getattr(row, "name", None)
        or rid
    ).strip()
    return rid, label or rid


def _entity_score(query: str, rid: str, label: str) -> tuple[int, int, int, int]:
    """Higher is better. Prefer multi-token label overlap over bare tickers."""
    q_tokens = _tokens(query)
    hay = f"{label} {rid}".lower()
    hay_tokens = _tokens(f"{label} {rid}")
    if not q_tokens:
        return (0, 0, 0, 0)
    overlap = sum(1 for t in q_tokens if t in hay)
    # Contiguous phrase bonus when the full query appears in the label.
    phrase = " ".join(q_tokens)
    phrase_hit = 1 if phrase and phrase in label.lower() else 0
    # Exact ticker id match only when query is that ticker / single token.
    ticker_exact = 1 if rid.lower() == f"ticker:{query.strip().lower()}" else 0
    # Prefer CIK / named companies over short ticker shells when query is multi-word.
    cik_bonus = 1 if rid.startswith("cik:") and overlap >= max(1, len(q_tokens) - 1) else 0
    # Penalize ticker:XXX when query has 2+ tokens and label is just the ticker.
    short_ticker_penalty = 0
    if (
        rid.startswith("ticker:")
        and len(q_tokens) >= 2
        and len(hay_tokens) <= 1
        and overlap < len(q_tokens)
    ):
        short_ticker_penalty = -3
    return (
        phrase_hit * 5 + overlap + cik_bonus + ticker_exact + short_ticker_penalty,
        overlap,
        phrase_hit,
        len(label),
    )


def _pick_best_entity(
    query: str,
    candidates: list[tuple[str, str]],
    *,
    exclude_ids: Optional[Sequence[str]] = None,
) -> Optional[tuple[str, str]]:
    blocked = {str(x) for x in (exclude_ids or ()) if x}
    pool = [p for p in candidates if p[0] not in blocked]
    if not pool:
        return None
    ranked = sorted(
        pool,
        key=lambda pair: _entity_score(query, pair[0], pair[1]),
        reverse=True,
    )
    best = ranked[0]
    score = _entity_score(query, best[0], best[1])
    # Require at least one token overlap unless the API only returned one hit.
    if score[1] < 1 and len(pool) > 1:
        # Fall back to first API hit only if nothing overlaps — still return it
        # so the caller can clarify later if needed.
        pass
    return best


def rejection_hint(op: dict[str, Any]) -> str:
    """Short human label for a rejected proposal (``not X`` on retry)."""
    kind = op.get("op")
    if kind == "release.propose":
        return str(op.get("label") or op.get("release_id") or "that release")
    if kind == "query.propose":
        labels = op.get("labels") if isinstance(op.get("labels"), dict) else {}
        entities = [str(e) for e in (op.get("entity") or []) if e]
        if entities:
            return ", ".join(str(labels.get(e, e)) for e in entities)
        title = str(op.get("title") or "").strip()
        if title:
            return title
        return "that query"
    return str(op.get("op") or "that suggestion")


def rejection_bundle(ops: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Accumulate excluded ids + ``not X`` hints from prior proposals."""
    entity_ids: list[str] = []
    release_ids: list[str] = []
    metric_ids: list[str] = []
    hints: list[str] = []
    for op in ops:
        if not isinstance(op, dict):
            continue
        hint = rejection_hint(op)
        if hint and hint not in hints:
            hints.append(hint)
        kind = op.get("op")
        if kind == "release.propose":
            rid = str(op.get("release_id") or "").strip()
            if rid and rid not in release_ids:
                release_ids.append(rid)
        elif kind == "query.propose":
            for eid in op.get("entity") or []:
                s = str(eid).strip()
                if s and s not in entity_ids:
                    entity_ids.append(s)
            for mid in op.get("metric") or []:
                s = str(mid).strip()
                if s and s not in metric_ids:
                    metric_ids.append(s)
    return {
        "entity_ids": entity_ids,
        "release_ids": release_ids,
        "metric_ids": metric_ids,
        "hints": hints,
    }


def _metric_matches_query(query: str, rid: str, label: str) -> bool:
    """Entity-scoped metric search often returns unrelated fundamentals — gate it."""
    q_tokens = _tokens(query)
    if not q_tokens:
        return True
    hay = f"{rid} {label}".lower().replace("-", " ")
    # Synonym map for common intents.
    synonyms = {
        "gdp": ("gdp", "gross domestic"),
        "inflation": ("inflation", "cpi", "consumer price"),
        "unemployment": ("unemployment", "jobless"),
        "revenues": ("revenue", "revenues", "sales"),
        "revenue": ("revenue", "revenues", "sales"),
        "assets": ("asset", "assets"),
        "income": ("income", "earnings", "profit"),
        "share": ("share price", "share-price", "stock price"),
        "stock": ("share price", "share-price", "daily close", "daily-close"),
        "price": ("share price", "share-price", "daily close", "daily-close", "close price"),
        "close": ("daily close", "daily-close", "close price"),
    }
    for t in q_tokens:
        if t in hay:
            return True
        for syn in synonyms.get(t, ()):
            if syn in hay:
                return True
    # Multi-token: require majority of tokens (or synonym) to hit.
    hits = 0
    for t in q_tokens:
        if t in hay or any(s in hay for s in synonyms.get(t, ())):
            hits += 1
    return hits >= max(1, (len(q_tokens) + 1) // 2)


def _is_company_entity(entity_id: str) -> bool:
    return entity_id.startswith("cik:") or entity_id.startswith("ticker:")


def _price_intent(text: str) -> bool:
    low = (text or "").lower()
    return any(h in low for h in _PRICE_HINTS) or bool(
        re.search(r"\b(stock|share|equity)\b.*\bprice\b", low)
    )


def _pick_plan(raw: dict[str, Any]) -> dict[str, Any]:
    kind = str(raw.get("kind") or raw.get("op") or "").strip().lower()
    if kind in ("clarify", "unavailable"):
        return {
            "kind": "clarify",
            "message": str(raw.get("message") or "Need more detail."),
        }
    if kind == "release":
        q = str(raw.get("release_query") or raw.get("query") or "").strip()
        if not q:
            return {"kind": "clarify", "message": "Need a release/filing search phrase."}
        title = str(raw.get("title") or q).strip() or q
        return {"kind": "release", "title": title, "release_query": q}
    # default query
    entity_q = str(
        raw.get("entity_query") or raw.get("entity") or raw.get("query") or ""
    ).strip()
    metrics_raw = raw.get("metric_queries") or raw.get("metrics") or []
    if isinstance(metrics_raw, str):
        metric_queries = [metrics_raw.strip()] if metrics_raw.strip() else []
    elif isinstance(metrics_raw, list):
        metric_queries = [str(m).strip() for m in metrics_raw if str(m).strip()]
    else:
        metric_queries = []
    if not entity_q:
        return {"kind": "clarify", "message": "Need an entity to look up (e.g. a country or company)."}
    title = str(raw.get("title") or f"{entity_q} rundown").strip()
    return {
        "kind": "query",
        "title": title,
        "entity_query": entity_q,
        "metric_queries": metric_queries[:6],
    }


def _heuristic_plan(utterance: str) -> dict[str, Any]:
    text = (utterance or "").strip()
    low = text.lower()
    if re.search(r"\b(10-?k|10-?q|8-?k|filing|filings|edgar)\b", low):
        # Strip filler words for release search.
        q = re.sub(
            r"\b(i want|i wanna|show|see|latest|the|a|an|to|on|for|me|please)\b",
            " ",
            low,
            flags=re.I,
        )
        q = re.sub(r"\s+", " ", q).strip() or text
        return {
            "kind": "release",
            "title": text[:48] or "Latest filing",
            "release_query": q,
        }
    # Query-style: use whole phrase as entity hint; strip metric-ish noise for entity.
    entity_q = re.sub(
        r"\b(i want|i wanna|rundown|state of|right now|show|me|a|an|the|on|for|please|"
        r"stock price|share price|closing price|close price|daily close|price|"
        r"revenues?|earnings|gdp|inflation)\b",
        " ",
        low,
        flags=re.I,
    )
    entity_q = re.sub(r"\s+", " ", entity_q).strip() or text
    if _price_intent(text):
        metrics = ["share price", "daily close price", "revenues"]
    else:
        metrics = list(_MACRO_DEFAULTS)
    return {
        "kind": "query",
        "title": text[:48] or "Research query",
        "entity_query": entity_q,
        "metric_queries": metrics,
    }


def _search_entities(
    client: JSTDataClient,
    query: str,
    *,
    app_dir,
    limit: int = 8,
) -> list[tuple[str, str]]:
    result = disc.search_entities(
        client,
        query,
        limit=limit,
        app_dir=app_dir,
        use_cache=True,
    )
    rows = result.data if isinstance(result.data, list) else []
    out: list[tuple[str, str]] = []
    for row in rows:
        rid, label = _row_id_label(row)
        if rid:
            out.append((rid, label))
    return out


def _search_metrics(
    client: JSTDataClient,
    query: str,
    *,
    entity: Optional[Sequence[str]] = None,
    app_dir,
    limit: int = 8,
) -> list[tuple[str, str]]:
    result = disc.search_metrics(
        client,
        query,
        entity=list(entity) if entity else None,
        limit=limit,
        app_dir=app_dir,
        use_cache=True,
    )
    rows = result.data if isinstance(result.data, list) else []
    out: list[tuple[str, str]] = []
    for row in rows:
        rid, label = _row_id_label(row)
        if not rid:
            continue
        if not _metric_matches_query(query, rid, label):
            continue
        out.append((rid, label))
    return out


def _search_releases(
    client: JSTDataClient,
    query: str,
    *,
    limit: int = 80,
) -> list[tuple[str, str]]:
    """Match recent releases; require meaningful token overlap (not soft any-token)."""
    rows = client.list_releases(limit=limit, offset=0, sort_order="desc")
    q = query.lower().strip()
    tokens = [
        t
        for t in re.split(r"\W+", q)
        if t and t not in _RELEASE_STOP and len(t) > 1
    ]
    form_norm: list[str] = []
    for t in re.split(r"\W+", q):
        if t in {"10k", "10-k"}:
            form_norm.append("10-k")
        elif t in {"10q", "10-q"}:
            form_norm.append("10-q")
        elif t in {"8k", "8-k"}:
            form_norm.append("8-k")
    hits: list[tuple[str, str, int]] = []
    for row in rows:
        rid, label = _row_id_label(row)
        if not rid:
            continue
        hay = f"{label} {rid}".lower()
        if not tokens:
            # No substantive tokens → do not match global price dumps.
            continue
        matched = sum(1 for t in tokens if t in hay)
        if matched < max(1, (len(tokens) + 1) // 2):
            continue
        score = matched
        for ft in form_norm:
            if ft in hay:
                score += 2
        hits.append((rid, label, score))
    hits.sort(key=lambda h: h[2], reverse=True)
    return [(rid, label) for rid, label, _ in hits[:12]]


def _company_ticker_for(
    client: JSTDataClient, entity_id: str
) -> Optional[str]:
    """Resolve ticker:XXX from a CIK via has_security when present."""
    if entity_id.startswith("ticker:"):
        return entity_id
    if not entity_id.startswith("cik:"):
        return None
    try:
        rels = client.get_entity_relations(
            entity_id, direction="outgoing", relationship="has_security", limit=10
        )
    except Exception:  # noqa: BLE001
        return None
    for rel in rels or []:
        rid = getattr(rel, "id", None) or (rel.get("id") if isinstance(rel, dict) else None)
        if isinstance(rid, str) and rid.startswith("ticker:"):
            return rid
    return None


def _metric_has_coverage(
    client: JSTDataClient, metric_id: str, entity_ids: Sequence[str]
) -> bool:
    try:
        rows = client.preview(
            metric=[metric_id], entity=list(entity_ids), limit=5
        )
    except Exception:  # noqa: BLE001
        return False
    return bool(rows)


def propose_from_utterance(
    utterance: str,
    *,
    client: JSTDataClient,
    app_dir=None,
    on_progress: Optional[ProgressFn] = None,
    should_cancel: Optional[CancelFn] = None,
    reject: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Return ``query.propose``, ``release.propose``, or ``clarify`` / ``unavailable``.

    ``reject`` (from Ctrl+R) may include ``entity_ids``, ``release_ids``,
    ``metric_ids``, and ``hints`` (``not X`` labels from prior proposals).

    Stages are written to ``~/.jstdata/logs/assistant.log`` (see
    :class:`assistant_trace.AssistantTrace`).
    """
    from .assistant_trace import AssistantTrace

    trace = AssistantTrace(app_dir=app_dir, utterance=utterance, source="propose")

    def progress(msg: str) -> None:
        trace.stage("progress", message=msg)
        if on_progress:
            on_progress(msg)

    def cancelled() -> bool:
        return bool(should_cancel and should_cancel())

    def done(op: dict[str, Any]) -> dict[str, Any]:
        return trace.finish(op) or op

    text = (utterance or "").strip()
    if not text:
        return done({"op": "clarify", "message": "Type what you want to research."})

    reject = dict(reject or {})
    exclude_entities = {str(x) for x in (reject.get("entity_ids") or []) if x}
    exclude_releases = {str(x) for x in (reject.get("release_ids") or []) if x}
    exclude_metrics = {str(x) for x in (reject.get("metric_ids") or []) if x}
    hints = [str(h) for h in (reject.get("hints") or []) if h]
    plan_text = text
    if hints:
        not_clause = "; ".join(f"not {h}" for h in hints)
        plan_text = f"{text}\n({not_clause})"
        progress(f"Avoiding prior pick: {', '.join(hints)}")
        trace.stage(
            "reject",
            hints=hints,
            entity_ids=sorted(exclude_entities),
            release_ids=sorted(exclude_releases),
            metric_ids=sorted(exclude_metrics),
        )

    progress("Planning search…")
    plan: dict[str, Any]
    use_model = bool(
        model_available(app_dir=app_dir) and resolve_llama_cli(app_dir=app_dir)
    )
    trace.stage(
        "plan_begin",
        planner="model" if use_model else "heuristic",
        plan_text=plan_text[:240],
    )
    if use_model:
        planned = complete_free_json(
            plan_text,
            system_prompt=_PLAN_PROMPT,
            app_dir=app_dir,
            max_tokens=180,
        )
        trace.stage(
            "plan_model_raw",
            ok=planned is not None,
            planned=planned,
        )
        plan = _pick_plan(planned) if planned else _heuristic_plan(text)
        if not planned:
            trace.stage("plan_fallback", reason="model_empty_or_invalid")
    else:
        plan = _heuristic_plan(text)
    trace.stage("plan", plan=plan)

    if cancelled():
        return done({"op": "unavailable", "message": "Cancelled."})

    if plan.get("kind") == "clarify":
        return done(
            {"op": "clarify", "message": plan.get("message") or "Need more detail."}
        )

    if plan.get("kind") == "release":
        q = str(plan["release_query"])
        progress(f"Searching releases: {q}…")
        hits = _search_releases(client, q)
        trace.stage("release_search", query=q, hits=len(hits))
        if cancelled():
            return done({"op": "unavailable", "message": "Cancelled."})
        if not hits:
            # Fall back: entity search → company filings via /query release_ids.
            progress(f"No release hit — trying entities for {q!r}…")
            ents = _search_entities(client, q, app_dir=app_dir, limit=5)
            best = (
                _pick_best_entity(q, ents, exclude_ids=exclude_entities)
                if ents
                else None
            )
            if best:
                progress(f"Entity candidates: {best[1]}")
                hits = _releases_for_entity(client, best[0], progress=progress)
                trace.stage(
                    "release_via_entity",
                    entity_id=best[0],
                    entity_label=best[1],
                    hits=len(hits),
                )
        hits = [(rid, lab) for rid, lab in hits if rid not in exclude_releases]
        if not hits:
            avoided = (
                f" (skipped prior: {', '.join(hints)})" if hints else ""
            )
            return done(
                {
                    "op": "clarify",
                    "message": (
                        f"No release matched {q!r}{avoided}. "
                        "Try a company name + filing type."
                    ),
                }
            )
        progress(f"Found {len(hits)} release(s); picking…")
        rid = hits[0][0]
        label = hits[0][1]
        progress(f"Propose release: {label}")
        return done(
            {
                "op": "release.propose",
                "release_id": rid,
                "label": label,
                "title": plan.get("title") or label,
            }
        )

    # query path
    entity_q = str(plan["entity_query"])
    metric_queries = list(plan.get("metric_queries") or [])
    # Prefer the planned entity phrase; also try cleaned utterance if different.
    search_phrases = [entity_q]
    heur_entity = _heuristic_plan(text)["entity_query"]
    if heur_entity and heur_entity.lower() != entity_q.lower():
        search_phrases.append(str(heur_entity))
    trace.stage(
        "entity_search_begin",
        phrases=search_phrases,
        metric_queries=metric_queries,
    )

    entities: list[tuple[str, str]] = []
    for phrase in search_phrases:
        progress(f"Searching entities: {phrase}…")
        found = _search_entities(client, phrase, app_dir=app_dir)
        trace.stage(
            "entity_search",
            phrase=phrase,
            hits=[(rid, lab) for rid, lab in found[:8]],
        )
        for pair in found:
            if pair not in entities:
                entities.append(pair)
        if cancelled():
            return done({"op": "unavailable", "message": "Cancelled."})

    if not entities:
        return done(
            {
                "op": "clarify",
                "message": f"No entity matched {entity_q!r}. Try a clearer name.",
            }
        )

    # Rank against the richest phrase (usually the full company name).
    rank_q = max(search_phrases, key=lambda s: len(_tokens(s))) or entity_q
    progress(
        "Entities: "
        + ", ".join(f"{lab} ({rid})" for rid, lab in entities[:4])
    )
    picked = _pick_best_entity(
        rank_q, entities, exclude_ids=exclude_entities
    )
    if picked is None:
        avoided = f" (not {', '.join(hints)})" if hints else ""
        return done(
            {
                "op": "clarify",
                "message": (
                    f"No other entity matched {entity_q!r}{avoided}. "
                    "Try a clearer name."
                ),
            }
        )
    entity_id, entity_label = picked
    progress(f"Using entity {entity_label} ({entity_id})")
    trace.stage(
        "entity_pick",
        entity_id=entity_id,
        entity_label=entity_label,
        rank_q=rank_q,
        candidates=len(entities),
    )

    if not metric_queries:
        metric_queries = (
            list(_COMPANY_DEFAULTS)
            if _is_company_entity(entity_id)
            else list(_MACRO_DEFAULTS)
        )
    elif _is_company_entity(entity_id) and metric_queries == list(_MACRO_DEFAULTS):
        # Heuristic macro defaults against a company → swap to fundamentals.
        metric_queries = list(_COMPANY_DEFAULTS)

    if _price_intent(text) and "daily close price" not in [
        m.lower() for m in metric_queries
    ]:
        metric_queries = ["daily close price", "share price"] + [
            m for m in metric_queries if "price" not in m.lower()
        ]
    trace.stage("metric_queries", metric_queries=metric_queries)

    # For yfinance daily prices, prefer the security ticker when available.
    query_entities = [entity_id]
    ticker_id = None
    if _price_intent(text) or any("close" in m.lower() or "share" in m.lower() for m in metric_queries):
        ticker_id = _company_ticker_for(client, entity_id)
        if ticker_id and ticker_id not in query_entities:
            query_entities.append(ticker_id)
            progress(f"Linked security {ticker_id}")
            trace.stage("ticker_link", ticker_id=ticker_id)

    metrics: list[str] = []
    labels: dict[str, str] = {entity_id: entity_label}
    if ticker_id:
        labels[ticker_id] = ticker_id.split(":", 1)[-1]

    for mq in metric_queries:
        if cancelled():
            return done({"op": "unavailable", "message": "Cancelled."})
        progress(f"Searching metrics: {mq}…")
        hits = _search_metrics(
            client, mq, entity=[entity_id], app_dir=app_dir
        )
        scoped = True
        if not hits:
            # Scoped search returned nothing matching the phrase — try unscoped,
            # then require coverage on this entity (or its ticker).
            hits = _search_metrics(client, mq, app_dir=app_dir)
            scoped = False
        if not hits:
            progress(f"  no hit for {mq!r}")
            trace.stage("metric_miss", query=mq, scoped=scoped)
            continue
        chosen: Optional[tuple[str, str]] = None
        for mid, mlab in hits:
            cover_as = query_entities
            if _metric_has_coverage(client, mid, cover_as):
                chosen = (mid, mlab)
                break
        if chosen is None:
            # Keep first phrase-matching hit even without preview (macro etc.).
            if not _is_company_entity(entity_id):
                chosen = hits[0]
            else:
                progress(f"  skip {hits[0][1]} — no coverage for {entity_label}")
                trace.stage(
                    "metric_no_coverage",
                    query=mq,
                    first=hits[0][0],
                    scoped=scoped,
                )
                continue
        mid, mlab = chosen
        if mid in exclude_metrics:
            progress(f"  skip {mlab} — rejected on prior try")
            continue
        if mid not in metrics:
            metrics.append(mid)
            labels[mid] = mlab
            progress(f"  + {mlab} ({mid})")
            trace.stage(
                "metric_pick",
                query=mq,
                metric_id=mid,
                label=mlab,
                scoped=scoped,
            )

    if not metrics:
        return done(
            {
                "op": "clarify",
                "message": (
                    f"Found entity {entity_label}, but no metrics for "
                    f"{', '.join(metric_queries)}. Try different themes."
                ),
            }
        )

    # Prefer ticker entity for daily price metrics so /query returns yfinance series.
    final_entities = [entity_id]
    if any(m.startswith("daily-") for m in metrics) and ticker_id:
        final_entities = [ticker_id]
        progress(f"Query entity → {ticker_id} for daily prices")

    title = str(plan.get("title") or f"{entity_label} research").strip()
    progress(f"Ready — {len(metrics)} metric(s) × {entity_label}")
    return done(
        {
            "op": "query.propose",
            "title": title,
            "metric": metrics,
            "entity": final_entities,
            "labels": labels,
        }
    )


def _releases_for_entity(
    client: JSTDataClient,
    entity_id: str,
    *,
    progress: Optional[ProgressFn] = None,
    limit: int = 40,
) -> list[tuple[str, str]]:
    """Collect distinct release ids from recent /query rows for an entity."""
    if progress:
        progress(f"Loading releases for {entity_id}…")
    try:
        rows = client.query(entity=[entity_id], tail=1, limit=limit)
    except Exception:  # noqa: BLE001
        return []
    seen: list[str] = []
    for series in rows or []:
        for obs in getattr(series, "observations", None) or []:
            rid = getattr(obs, "release_id", None) or ""
            rid = str(rid).strip()
            if rid and rid not in seen:
                seen.append(rid)
    out: list[tuple[str, str]] = []
    for rid in seen[:12]:
        label = rid
        try:
            rel = client.get_release(rid)
            label = rel.label or rid
        except Exception:  # noqa: BLE001
            pass
        out.append((rid, label))
    return out


def format_proposal(op: dict[str, Any]) -> str:
    """Human-readable footer text for a pending proposal."""
    kind = op.get("op")
    if kind == "release.propose":
        label = op.get("label") or op.get("release_id")
        return (
            f"[bold]Propose release[/]\n{label}\n"
            f"[dim]id={op.get('release_id')}[/]\n"
            "[green]Enter accept[/] · Ctrl+R skip this · type to revise · Esc dismiss"
        )
    if kind == "query.propose":
        labels = op.get("labels") or {}
        metrics = op.get("metric") or []
        entities = op.get("entity") or []
        m_lines = ", ".join(
            str(labels.get(m, m)) for m in metrics
        )
        e_lines = ", ".join(str(labels.get(e, e)) for e in entities)
        title = op.get("title") or "Query"
        return (
            f"[bold]Propose query[/] {title}\n"
            f"entities: {e_lines}\n"
            f"metrics: {m_lines}\n"
            "[green]Enter accept[/] · Ctrl+R skip this · type to revise · Esc dismiss"
        )
    return str(op)
