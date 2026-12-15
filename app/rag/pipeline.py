from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from app.core.reasoning import strip_reasoning_thoughts

logger = logging.getLogger(__name__)

QueryPlannerMode = Literal["direct", "llm_multi_query"]
RerankerMode = Literal["heuristic", "cross_encoder"]

_WORD_SEQ_RE = re.compile(r"[\wÀ-ỹ]{2,}", flags=re.UNICODE)


def _extract_first_json_list(text: str) -> list[Any] | None:
    decoder = json.JSONDecoder()
    pos = 0
    while True:
        idx = text.find("[", pos)
        if idx == -1:
            return None
        try:
            parsed, _ = decoder.raw_decode(text, idx)
            if isinstance(parsed, list):
                return parsed
        except json.JSONDecodeError:
            pass
        pos = idx + 1


@dataclass(slots=True)
class RankedCandidate:
    chunk_id: str
    doc_id: str
    source: str
    section: str
    child_content: str
    parent_id: str
    parent_content: str
    base_score: float

    @property
    def resolved_content(self) -> str:
        return self.parent_content.strip() or self.child_content


async def plan_search_queries(
    query: str,
    *,
    mode: QueryPlannerMode = "direct",
    chat_client: Any = None,
) -> list[str]:
    """Slot 2 (QueryPlanner): 0ms pass-through on CPU ('direct'); optional LLM multi-query on GPU."""
    clean = " ".join((query or "").split()).strip()
    if not clean:
        return []
    if mode != "llm_multi_query" or chat_client is None or len(clean.split()) < 6:
        return [clean]

    instructions = (
        "Break the user's complex question into at most 2 concise search sub-queries "
        "(preserving original language, technical codes, and entity names). "
        "Output ONLY a JSON array of strings, e.g. [\"query 1\", \"query 2\"]."
    )
    try:
        planner = chat_client.as_agent(name="RAGQueryPlanner", instructions=instructions)
        resp = await planner.run(clean)
        raw = strip_reasoning_thoughts(resp.text or "").strip()
        sub_queries: list[str] = []
        parsed_list = _extract_first_json_list(raw)
        if parsed_list is not None:
            sub_queries = [str(x).strip() for x in parsed_list if str(x).strip()]
        else:
            sub_queries = [
                ln.lstrip("-*0123456789.) ").strip()
                for ln in raw.splitlines()
                if ln.strip()
            ]
        out = [clean]
        seen = {clean.lower()}
        for sq in sub_queries:
            if len(sq) >= 3 and sq.lower() not in seen:
                seen.add(sq.lower())
                out.append(sq[:240])
            if len(out) >= 3:
                break
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("RAGQueryPlanner failed, falling back to direct query: %s", exc)
        return [clean]


def deduplicate_parent_candidates(
    candidates: Sequence[RankedCandidate],
) -> list[RankedCandidate]:
    """Collapse sibling child chunks sharing the same (doc_id, parent_id), keeping best child match."""
    best_by_group: dict[tuple[str, str], RankedCandidate] = {}
    for cand in candidates:
        group_key = (cand.doc_id, cand.parent_id or cand.chunk_id)
        prev = best_by_group.get(group_key)
        if prev is None or cand.base_score > prev.base_score:
            best_by_group[group_key] = cand
    return sorted(best_by_group.values(), key=lambda c: c.base_score, reverse=True)


def _extract_bigrams(text: str, stopwords: frozenset[str] | set[str]) -> set[str]:
    words = [
        w.lower()
        for w in _WORD_SEQ_RE.findall(text)
        if not w.isdigit() and w.lower() not in stopwords
    ]
    if len(words) < 2:
        return set()
    return {f"{words[i]} {words[i + 1]}" for i in range(len(words) - 1)}


def heuristic_rerank(
    query: str,
    candidates: Sequence[RankedCandidate],
    *,
    top_k: int,
    extract_topics_fn: Callable[[str], set[str]],
    extract_nums_fn: Callable[[str], set[str]],
    stopwords: frozenset[str] | set[str] = frozenset(),
) -> list[tuple[RankedCandidate, float]]:
    """Slot 4a (CPU Default Reranker): < 2ms lexical, phrase, heading, and code/number precision boost."""
    if not candidates:
        return []
    q_topics = extract_topics_fn(query)
    q_nums = extract_nums_fn(query)
    q_bigrams = _extract_bigrams(query, stopwords)

    scored: list[tuple[RankedCandidate, float]] = []
    for cand in candidates:
        score = cand.base_score
        child_low = " ".join(cand.child_content.lower().split())
        child_topics = extract_topics_fn(f"{cand.source} {cand.section} {cand.child_content}")
        matched = q_topics & child_topics

        if q_topics:
            coverage = len(matched) / len(q_topics)
            score += 0.045 * coverage

        if q_bigrams and any(bg in child_low for bg in q_bigrams):
            score += 0.030

        sec_topics = extract_topics_fn(f"{cand.source} {cand.section.replace('-', ' ')}")
        if q_topics and (q_topics & sec_topics):
            score += 0.018

        has_exact_code_or_num = bool(
            any(len(t) >= 7 for t in matched)
            or (q_nums and (q_nums & extract_nums_fn(cand.child_content)))
        )
        if has_exact_code_or_num:
            score += 0.025

        scored.append((cand, round(score, 6)))

    scored.sort(key=lambda pair: pair[1], reverse=True)
    return scored[:top_k]


async def rerank_candidates(
    query: str,
    candidates: Sequence[RankedCandidate],
    *,
    top_k: int,
    mode: RerankerMode = "heuristic",
    reranker_url: str = "",
    reranker_model: str = "BAAI/bge-reranker-v2-m3",
    extract_topics_fn: Callable[[str], set[str]],
    extract_nums_fn: Callable[[str], set[str]],
    stopwords: frozenset[str] | set[str] = frozenset(),
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[tuple[RankedCandidate, float]]:
    """Slot 4 (Pluggable Reranker): switches between < 2ms CPU heuristic and GPU /v1/rerank HTTP endpoint."""
    deduped = deduplicate_parent_candidates(candidates)
    if not deduped:
        return []

    clean_url = reranker_url.strip()
    if mode == "cross_encoder" and clean_url and len(deduped) > 1:
        payload = {
            "model": reranker_model,
            "query": query,
            "documents": [c.child_content for c in deduped],
            "top_n": min(top_k, len(deduped)),
        }
        try:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=httpx.Timeout(8.0, connect=3.0),
            ) as client:
                resp = await client.post(clean_url, json=payload)
                resp.raise_for_status()
                data = resp.json()

            raw_items = data.get("results", data) if isinstance(data, dict) else data
            if isinstance(raw_items, list) and raw_items:
                ranked_pairs: list[tuple[RankedCandidate, float]] = []
                seen_idx: set[int] = set()
                for item in raw_items:
                    if not isinstance(item, dict):
                        continue
                    idx = int(item.get("index", -1))
                    rel = float(item.get("relevance_score", item.get("score", 0.0)))
                    if 0 <= idx < len(deduped) and idx not in seen_idx:
                        seen_idx.add(idx)
                        ranked_pairs.append((deduped[idx], round(rel, 6)))
                if ranked_pairs:
                    ranked_pairs.sort(key=lambda pair: pair[1], reverse=True)
                    return ranked_pairs[:top_k]
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Cross-encoder reranker at '%s' unavailable, falling back to heuristic reranker: %s",
                clean_url,
                exc,
            )

    return heuristic_rerank(
        query,
        deduped,
        top_k=top_k,
        extract_topics_fn=extract_topics_fn,
        extract_nums_fn=extract_nums_fn,
        stopwords=stopwords,
    )
