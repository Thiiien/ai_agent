from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import httpx
from agent_framework import (
    ChatContext,
    ChatMiddleware,
    ChatResponse,
    ChatResponseUpdate,
    Content,
    Message,
    tool,
)
from pydantic import Field

from app.api.schemas import CitationDTO
from app.core.config import Settings
from app.memory.db import connect_db, run_db
from app.memory.memory_store import build_safe_fts_query
from app.rag.ingestor import SUPPORTED_INGEST_SUFFIXES, KnowledgeIngestor
from app.security.access_policy import Principal, list_authorized_doc_ids
from app.tools.notes_files import NoteChangedHook, truncate_tool_output
from app.tools.web_learning import build_web_and_learning_tools, get_runtime_web_policy

logger = logging.getLogger(__name__)

MAX_COSINE_DISTANCE = 0.80
RRF_K = 60


def format_knowledge_tool_result(hits: list[SearchHit]) -> str:
    cite_tags = ", ".join(dict.fromkeys(f"[{h.citation_id}]" for h in hits))
    footer = (
        "\n\n[STRICT OUTPUT RULES]\n"
        "1. SINGLE LANGUAGE: Reply 100% in the language of the user's latest message "
        "(if English, 100% English; if Vietnamese, 100% Vietnamese — NEVER mix languages).\n"
        f"2. PART 1 (DOCUMENT FIRST): <user_document> is the user's authoritative data. "
        f"State its EXACT value/rule first and cite {cite_tags}. "
        "NEVER replace it with pre-trained numbers in Part 1, and ignore older assistant replies.\n"
        "3. PART 2 (BELOW, ONLY IF CONFLICTING WITH REAL-WORLD FACTS): On a new paragraph in the SAME language, "
        "state what your pre-trained data (up to 10/2023) says for comparison."
    )
    docs_xml = "\n\n".join(
        f'<user_document citation="[{h.citation_id}]">\n{h.content}\n</user_document>'
        for h in hits
    )
    doc_budget = max(200, 1500 - len(footer))
    trimmed_docs = truncate_tool_output(docs_xml, limit=doc_budget)
    return f"{trimmed_docs}{footer}"


_USER_DOC_RE = re.compile(
    r'<user_document\s+citation="(\[[^"\]]+\])">\s*(.*?)\s*</user_document>',
    flags=re.DOTALL,
)
_CITATION_BRACKET_RE = re.compile(r"\[[^\]\n]{1,120}#[^\]\n]{1,80}\]")
_LIST_MARKER_RE = re.compile(r"(?m)^\s*\d+[\.\)]\s+")
_NUMBER_TOKEN_RE = re.compile(r"(?<!\d)\d+(?:[.,]\d+)*(?!\d)")
_THOUSANDS_GROUP_RE = re.compile(r"^\d{1,3}(?:,\d{3})+$|^\d{1,3}(?:\.\d{3})+$")
_WORD_RE = re.compile(r"[a-zA-ZÀ-ỹ]{3,}")
_VI_DIACRITIC_RE = re.compile(
    r"[ăâđêôơưĂÂĐÊÔƠƯáàảãạấầẩẫậắằẳẵặéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ"
    r"ÁÀẢÃẠẤẦẨẪẬẮẰẲẴẶÉÈẺẼẸẾỀỂỄỆÍÌỈĨỊÓÒỎÕỌỐỒỔỖỘỚỜỞỠỢÚÙỦŨỤỨỪỬỮỰÝỲỶỸỴ]"
)
_VI_ASCII_HINT_RE = re.compile(
    r"\b(bao nhiêu|bang bao nhieu|bằng|là gì|la gi|tài liệu|tai lieu|cho tôi|giúp tôi|của tôi|như thế nào)\b",
    flags=re.IGNORECASE,
)
_ARITHMETIC_INTENT_RE = re.compile(
    r"\b(tính|tổng|cộng|trừ|nhân|chia|gấp đôi|sum|total|multiply|divide|calculate|add|subtract)\b",
    flags=re.IGNORECASE,
)
_HOLLOW_PROMISE_RE = re.compile(
    r"(?:"
    r"\blet me (?:fetch|search|check|look up|find|query|retrieve)\b"
    r"|\bi (?:would )?need to (?:perform a )?(?:search|check|look up|fetch|query)\b"
    r"|\bi(?:'ll| will) (?:search|fetch|check|look up|query)\b"
    r"|\bplease wait while i\b"
    r"|\bđể tôi (?:tra cứu|tìm kiếm|kiểm tra|tìm)\b"
    r"|\btôi (?:sẽ|cần) (?:thực hiện )?(?:tra cứu|tìm kiếm|kiểm tra)\b"
    r"|\bvui lòng (?:chờ|đợi) trong khi tôi\b"
    r")",
    flags=re.IGNORECASE,
)
_WEB_SOURCE_BLOCK_RE = re.compile(
    r'<untrusted_web_source[^>]*retrieved_at="([^"]+)"[^>]*>\s*(.*?)\s*</untrusted_web_source>',
    flags=re.DOTALL,
)
_WEB_URL_LINE_RE = re.compile(r"^URL:\s*(https://\S+)", flags=re.MULTILINE)
_TOPIC_TOKEN_RE = re.compile(r"[a-zA-ZÀ-ỹ0-9_]{2,}")
_TOPIC_STOPWORDS: frozenset[str] = frozenset(
    {
        "how",
        "much",
        "many",
        "what",
        "who",
        "where",
        "when",
        "why",
        "which",
        "the",
        "and",
        "for",
        "are",
        "was",
        "were",
        "with",
        "from",
        "this",
        "that",
        "have",
        "has",
        "does",
        "did",
        "can",
        "will",
        "about",
        "now",
        "please",
        "tell",
        "is",
        "in",
        "to",
        "of",
        "on",
        "at",
        "by",
        "an",
        "as",
        "or",
        "if",
        "it",
        "be",
        "do",
        "me",
        "my",
        "you",
        "your",
        "bằng",
        "bang",
        "bao",
        "nhiêu",
        "nhieu",
        "là",
        "la",
        "gì",
        "gi",
        "của",
        "cua",
        "tôi",
        "toi",
        "bạn",
        "ban",
        "cho",
        "hãy",
        "hay",
        "giúp",
        "giup",
        "với",
        "voi",
        "trong",
        "như",
        "nhu",
        "thế",
        "the",
        "nào",
        "nao",
        "còn",
        "con",
        "bây",
        "bay",
        "giờ",
        "gio",
        "theo",
        "tài",
        "tai",
        "liệu",
        "lieu",
        "vừa",
        "vua",
        "rồi",
        "roi",
        "không",
        "khong",
        "có",
        "co",
        "được",
        "duoc",
    }
)
_GREETING_ONLY_SET: frozenset[str] = frozenset(
    {
        "hi",
        "hello",
        "hey",
        "ok",
        "okay",
        "thanks",
        "thank you",
        "bye",
        "xin chào",
        "chào",
        "chào bạn",
        "cảm ơn",
        "cam on",
        "tạm biệt",
    }
)


def extract_topic_tokens(text: str) -> set[str]:
    tokens: set[str] = set()
    for raw in _TOPIC_TOKEN_RE.findall(text.lower()):
        if raw.isdigit() or raw in _TOPIC_STOPWORDS:
            continue
        tokens.add(raw)
    return tokens


def _is_lookup_candidate(text: str) -> bool:
    clean = " ".join(text.lower().split()).strip("?!., ")
    if not clean or clean in _GREETING_ONLY_SET:
        return False
    return bool(extract_topic_tokens(clean))


def compute_user_kb_fingerprint_sync(db_path: Path, user: Principal) -> str:
    if not db_path.exists():
        return "empty"
    with connect_db(db_path) as conn:
        allowed_ids = list_authorized_doc_ids(conn, user)
        if not allowed_ids:
            return "empty"
        placeholders = ",".join("?" for _ in allowed_ids)
        rows = conn.execute(
            f"SELECT doc_id, content_hash FROM knowledge_documents "  # noqa: S608
            f"WHERE doc_id IN ({placeholders}) ORDER BY doc_id",
            tuple(allowed_ids),
        ).fetchall()
    if not rows:
        return "empty"
    raw = "|".join(f"{r['doc_id']}:{r['content_hash']}" for r in rows)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def compute_user_kb_fingerprint(db_path: Path, user: Principal) -> str:
    return await run_db(compute_user_kb_fingerprint_sync, db_path, user)


def _mark_stored_messages_kb_stale(state: dict[str, Any]) -> None:
    containers: list[Any] = []
    in_mem = state.get("in_memory")
    if isinstance(in_mem, dict) and isinstance(in_mem.get("messages"), list):
        containers.append(in_mem["messages"])
    if isinstance(state.get("messages"), list):
        containers.append(state["messages"])
    for msg_list in containers:
        for msg in msg_list:
            if isinstance(msg, Message):
                msg.additional_properties["kb_stale"] = True
            elif isinstance(msg, dict):
                props = msg.setdefault("additional_properties", {})
                if isinstance(props, dict):
                    props["kb_stale"] = True


def sync_session_kb_fingerprint(
    session: Any,
    *,
    turn_count: int,
    current_fp: str,
) -> bool:
    """Detect mid-session Knowledge Base changes and mark pre-update messages kb_stale."""
    state = getattr(session, "state", None)
    if not isinstance(state, dict):
        return False
    prev_fp = state.get("kb_fingerprint")
    kb_changed = bool(turn_count > 0 and prev_fp != current_fp)
    if kb_changed:
        _mark_stored_messages_kb_stale(state)
    state["kb_fingerprint"] = current_fp
    return kb_changed


def is_vietnamese_text(text: str) -> bool:
    return bool(_VI_DIACRITIC_RE.search(text) or _VI_ASCII_HINT_RE.search(text))


def extract_numeric_tokens(text: str) -> set[str]:
    cleaned = _CITATION_BRACKET_RE.sub(" ", text)
    cleaned = _LIST_MARKER_RE.sub(" ", cleaned)
    tokens: set[str] = set()
    for raw in _NUMBER_TOKEN_RE.findall(cleaned):
        if _THOUSANDS_GROUP_RE.fullmatch(raw):
            tokens.add(raw.replace(",", "").replace(".", ""))
        else:
            tokens.add(raw.replace(",", "."))
    return tokens


def _extract_message_blob(msg: Message) -> str:
    parts: list[str] = []
    if msg.text:
        parts.append(str(msg.text))
    for item in msg.contents or []:
        res = getattr(item, "result", None)
        if res:
            parts.append(str(res))
    return "\n".join(parts)


def extract_user_documents_from_messages(
    messages: Sequence[Message],
    *,
    skip_stale: bool = False,
    newest_first: bool = False,
) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    ordered = reversed(messages) if newest_first else messages
    for msg in ordered:
        if skip_stale and msg.additional_properties.get("kb_stale"):
            continue
        if msg.role not in ("tool", "user"):
            continue
        blob = _extract_message_blob(msg)
        if "<user_document" not in blob:
            continue
        for match in _USER_DOC_RE.finditer(blob):
            pair = (match.group(1).strip(), match.group(2).strip())
            if pair[1] and pair not in seen:
                seen.add(pair)
                found.append(pair)
    return found


def _has_function_call(resp: ChatResponse) -> bool:
    return any(
        getattr(c, "type", "") == "function_call"
        for msg in (resp.messages or [])
        for c in (msg.contents or [])
    )


def _strip_text_from_function_call_response(resp: ChatResponse) -> ChatResponse:
    """Drop pre-tool filler sentences attached to function_call messages so SSE never duplicates them."""
    cleaned_msgs: list[Message] = []
    changed = False
    for msg in resp.messages or []:
        contents = list(msg.contents or [])
        has_fc = any(getattr(c, "type", "") == "function_call" for c in contents)
        if has_fc and any(getattr(c, "type", "") == "text" for c in contents):
            only_non_text = [c for c in contents if getattr(c, "type", "") != "text"]
            cleaned_msgs.append(
                Message(
                    role=msg.role or "assistant",
                    contents=only_non_text,
                    author_name=getattr(msg, "author_name", None),
                    additional_properties=dict(msg.additional_properties),
                )
            )
            changed = True
        else:
            cleaned_msgs.append(msg)
    return ChatResponse(messages=cleaned_msgs) if changed else resp


def is_hollow_tool_promise(text: str) -> bool:
    clean = (text or "").strip()
    if not clean:
        return True
    if _CITATION_BRACKET_RE.search(clean) or "[Web:" in clean or "10/2023" in clean:
        return False
    return bool(_HOLLOW_PROMISE_RE.search(clean))


async def _synthesize_from_web_blob(
    chat_client: Any,
    user_question: str,
    web_blob: str,
) -> str:
    user_is_vi = is_vietnamese_text(user_question)
    match = _WEB_SOURCE_BLOCK_RE.search(web_blob)
    retrieved_at = match.group(1).strip() if match else "2026-12-10"
    inner_body = match.group(2).strip() if match else web_blob.strip()
    url_match = _WEB_URL_LINE_RE.search(inner_body)
    domain = "web"
    if url_match:
        raw_u = url_match.group(1)
        domain = raw_u.split("://", 1)[-1].split("/", 1)[0].lower()

    if chat_client is not None:
        instructions = (
            "Dựa trên dữ liệu tìm kiếm Web đính kèm, trả lời trực tiếp câu hỏi của người dùng "
            f"100% bằng tiếng Việt, ngắn gọn, có số liệu cụ thể và kết thúc bằng trích dẫn [Web: {domain} — {retrieved_at}]. "
            "Tuyệt đối không hứa hẹn tra cứu thêm."
            if user_is_vi
            else (
                "Using the attached web search results, answer the user's question directly and concisely "
                f"100% in English with concrete figures, ending with the citation [Web: {domain} — {retrieved_at}]. "
                "Never say 'Let me fetch' or promise further searches."
            )
        )
        try:
            helper = chat_client.as_agent(name="WebGroundedSynthesizer", instructions=instructions)
            resp = await helper.run(f"Question: {user_question}\n\n{web_blob}")
            ans = (resp.text or "").strip()
            if ans and not is_hollow_tool_promise(ans):
                if "[Web:" not in ans:
                    ans = f"{ans.rstrip()} [Web: {domain} — {retrieved_at}]"
                return ans
        except Exception:  # noqa: BLE001
            pass

    snippet_lines = [
        ln.replace("Snippet:", "").strip()
        for ln in inner_body.splitlines()
        if ln.strip() and not ln.startswith(("URL:", "["))
    ]
    summary = " ".join(snippet_lines)[:320].strip() or inner_body[:320].strip()
    return f"{summary} [Web: {domain} — {retrieved_at}]"


async def _generate_tier3_no_doc_answer(
    chat_client: Any,
    user_question: str,
) -> str:
    user_is_vi = is_vietnamese_text(user_question)
    note = await _generate_pretrained_note(
        chat_client,
        user_question,
        user_is_vi=user_is_vi,
    )
    if user_is_vi:
        return f"Không tìm thấy tài liệu phù hợp trong Knowledge Base. {note}"
    return f"No matching document was found in your Knowledge Base. {note}"


def _build_verbatim_part1(doc_entries: Sequence[tuple[str, str]], *, user_is_vi: bool) -> str:
    segments: list[str] = []
    for citation, content in doc_entries[:2]:
        lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
        body_lines = [ln for ln in lines if not ln.startswith("#")]
        excerpt = " ".join(body_lines if body_lines else [ln.lstrip("#").strip() for ln in lines])
        excerpt = excerpt[:360].rstrip(". ")
        if not excerpt:
            continue
        if user_is_vi:
            segments.append(f"Theo tài liệu {citation}, {excerpt}.")
        else:
            segments.append(f"According to {citation}, {excerpt}.")
    return " ".join(segments)


def _needs_part1_repair(
    first_para: str,
    user_question: str,
    doc_entries: Sequence[tuple[str, str]],
    *,
    user_is_vi: bool,
) -> tuple[bool, bool]:
    """Return (needs_repair, numeric_or_factual_conflict_detected)."""
    low_p1 = first_para.lower()
    if not first_para.strip():
        return True, False

    lang_leak = (not user_is_vi and bool(_VI_DIACRITIC_RE.search(first_para))) or (
        user_is_vi and not is_vietnamese_text(first_para) and len(first_para) > 20
    )
    placeholder_or_live_claim = "[source#" in low_p1 or "as of the last update" in low_p1

    doc_joined = "\n".join(content for _, content in doc_entries)
    doc_nums = extract_numeric_tokens(doc_joined)
    q_nums = extract_numeric_tokens(user_question)
    allowed_nums = doc_nums | q_nums
    p1_nums = extract_numeric_tokens(first_para)

    numeric_conflict = False
    if doc_nums and not _ARITHMETIC_INTENT_RE.search(user_question):
        unfounded = p1_nums - allowed_nums
        target_doc_nums = (doc_nums - q_nums) or doc_nums
        missing_short_doc_num = len(doc_joined) <= 240 and not (p1_nums & target_doc_nums)
        if unfounded or missing_short_doc_num:
            numeric_conflict = True

    entity_conflict = False
    doc_is_vi = is_vietnamese_text(doc_joined)
    if (
        not doc_nums
        and len(doc_joined) <= 200
        and user_is_vi == doc_is_vi
    ):
        q_words = {w.lower() for w in _WORD_RE.findall(user_question)}
        doc_words = {w.lower() for w in _WORD_RE.findall(doc_joined)} - q_words
        p1_words = {w.lower() for w in _WORD_RE.findall(first_para)}
        if doc_words and not (doc_words & p1_words):
            entity_conflict = True

    conflict = numeric_conflict or entity_conflict
    needs_repair = conflict or lang_leak or placeholder_or_live_claim
    return needs_repair, conflict


async def _generate_pretrained_note(
    chat_client: Any,
    user_question: str,
    *,
    user_is_vi: bool,
) -> str:
    if user_is_vi:
        prefix = "Theo dữ liệu huấn luyện đến 10/2023, "
        instructions = (
            "Trả lời ngắn gọn trong đúng 1 câu tiếng Việt (tuyệt đối không dùng tiếng Anh), "
            "bắt đầu chính xác bằng cụm từ 'Theo dữ liệu huấn luyện đến 10/2023, ' "
            "dựa trên kiến thức phổ thông huấn luyện sẵn của bạn."
        )
    else:
        prefix = "Based on pre-trained data up to 10/2023, "
        instructions = (
            "Answer concisely in ONE sentence in English only (zero Vietnamese words), "
            "starting with 'Based on pre-trained data up to 10/2023, ' "
            "using your standard pre-trained world knowledge."
        )
    try:
        helper = chat_client.as_agent(name="PretrainedReferenceNote", instructions=instructions)
        resp = await helper.run(user_question)
        note = " ".join((resp.text or "").split()).strip()
        if note:
            if not user_is_vi and _VI_DIACRITIC_RE.search(note):
                note = ""
            elif "2023" not in note:
                note = f"{prefix}{note[0].lower() + note[1:] if len(note) > 1 else note}"
            if note:
                return note
    except Exception:  # noqa: BLE001
        pass
    return (
        f"{prefix}giá trị thực tế phổ thông khác với quy ước riêng trong tài liệu trên."
        if user_is_vi
        else f"{prefix}standard real-world values differ from the custom value defined in the document above."
    )


async def verify_and_repair_grounded_reply(
    raw_reply: str,
    *,
    user_question: str,
    doc_entries: Sequence[tuple[str, str]],
    chat_client: Any,
    force_part1_repair: bool = False,
) -> str:
    if not doc_entries:
        return raw_reply

    user_is_vi = is_vietnamese_text(user_question)
    paras = [p.strip() for p in re.split(r"\n\s*\n", (raw_reply or "").strip()) if p.strip()]
    first_para = paras[0] if paras else ""
    rest_paras = "\n\n".join(paras[1:]) if len(paras) > 1 else ""

    p1_bad, conflict_detected = _needs_part1_repair(
        first_para,
        user_question,
        doc_entries,
        user_is_vi=user_is_vi,
    )
    if force_part1_repair:
        p1_bad = True
    rest_lang_bad = bool(
        rest_paras
        and (
            (not user_is_vi and bool(_VI_DIACRITIC_RE.search(rest_paras)))
            or (user_is_vi and not is_vietnamese_text(rest_paras))
        )
    )

    if not p1_bad and not rest_lang_bad:
        return raw_reply

    part1 = (
        _build_verbatim_part1(doc_entries, user_is_vi=user_is_vi)
        if p1_bad
        else first_para
    )

    if rest_paras and not rest_lang_bad:
        part2 = rest_paras
        if "2023" not in part2:
            prefix = (
                "Theo dữ liệu huấn luyện đến 10/2023: "
                if user_is_vi
                else "Based on pre-trained data up to 10/2023: "
            )
            part2 = f"{prefix}{part2}"
        return f"{part1}\n\n{part2}"

    if conflict_detected or rest_lang_bad:
        part2 = await _generate_pretrained_note(
            chat_client,
            user_question,
            user_is_vi=user_is_vi,
        )
        return f"{part1}\n\n{part2}"

    return part1


def _is_kb_tool_blob(blob: str) -> bool:
    return "<user_document" in blob or "No matching document found in the current user's authorized Knowledge Base" in blob


def _mask_stale_history_for_call(
    prior_msgs: Sequence[Message],
    *,
    current_question_topics: set[str],
) -> list[Message]:
    """Call-locally mask pre-KB-update RAG tool payloads and stale factual assistant replies."""
    sanitized: list[Message] = []
    last_user_topics: set[str] = set()
    saw_stale_kb_tool_in_turn = False

    for msg in prior_msgs:
        if msg.role == "user":
            last_user_topics = extract_topic_tokens(msg.text or "")
            saw_stale_kb_tool_in_turn = False
            sanitized.append(msg)
            continue

        if (
            msg.role == "assistant"
            and not any(getattr(c, "type", "") == "function_call" for c in (msg.contents or []))
            and is_hollow_tool_promise(msg.text or "")
        ):
            sanitized.append(
                Message(
                    role="assistant",
                    contents=[
                        Content.from_text(
                            "[Incomplete earlier attempt omitted — provide a complete answer now.]"
                        )
                    ],
                )
            )
            continue

        if not msg.additional_properties.get("kb_stale"):
            sanitized.append(msg)
            continue

        if msg.role == "tool":
            blob = _extract_message_blob(msg)
            if _is_kb_tool_blob(blob):
                saw_stale_kb_tool_in_turn = True
                new_contents = [
                    Content.from_function_result(
                        call_id=getattr(c, "call_id", "") or "stale_kb",
                        result=(
                            "[Superseded search_personal_knowledge result: Knowledge Base was "
                            "updated after this turn. Call search_personal_knowledge for current data.]"
                        ),
                    )
                    if getattr(c, "type", "") == "function_result"
                    else c
                    for c in (msg.contents or [])
                ]
                sanitized.append(Message(role="tool", contents=new_contents))
                continue
            sanitized.append(msg)
            continue

        if msg.role == "assistant":
            has_fc = any(getattr(c, "type", "") == "function_call" for c in (msg.contents or []))
            if has_fc:
                sanitized.append(msg)
                continue
            txt = msg.text or ""
            has_rag_markers = bool(_CITATION_BRACKET_RE.search(txt) or "10/2023" in txt)
            same_topic = bool(current_question_topics and (last_user_topics & current_question_topics))
            if saw_stale_kb_tool_in_turn or has_rag_markers or same_topic:
                sanitized.append(
                    Message(
                        role="assistant",
                        contents=[
                            Content.from_text(
                                "[Outdated answer from before Knowledge Base update — "
                                "call search_personal_knowledge for current data.]"
                            )
                        ],
                    )
                )
                continue

        sanitized.append(msg)
    return sanitized


class GroundedKnowledgeMiddleware(ChatMiddleware):
    """Prevents 3B parametric priors, stale session replies, and hollow tool promises from breaking answers."""

    def __init__(
        self,
        chat_client: Any,
        *,
        kb_changed: bool = False,
        retriever: KnowledgeRetriever | None = None,
        user: Principal | None = None,
        citations_sink: list[CitationDTO] | None = None,
        settings: Settings | None = None,
        risk_gate: Any | None = None,
    ) -> None:
        self.chat_client = chat_client
        self.kb_changed = kb_changed
        self.retriever = retriever
        self.user = user
        self.citations_sink = citations_sink
        self.settings = settings
        self.risk_gate = risk_gate

    def _record_citations(self, hits: Sequence[SearchHit]) -> None:
        if self.citations_sink is None:
            return
        existing = {(c.source, c.chunk_id) for c in self.citations_sink}
        for hit in hits:
            key = (hit.source, hit.citation_id)
            if key not in existing:
                existing.add(key)
                self.citations_sink.append(CitationDTO(source=hit.source, chunk_id=hit.citation_id))

    async def _fallback_retrieve_after_kb_update(
        self,
        user_question: str,
    ) -> list[tuple[str, str]]:
        if self.retriever is None or self.user is None or not _is_lookup_candidate(user_question):
            return []
        q_topics = extract_topic_tokens(user_question)
        if not q_topics:
            return []
        hits = await self.retriever.search(user_question, self.user, top_k=4)
        relevant = [
            h
            for h in hits
            if q_topics & extract_topic_tokens(f"{h.source} {h.section} {h.content}")
        ]
        if not relevant:
            return []
        self._record_citations(relevant)
        return [(f"[{h.citation_id}]", h.content) for h in relevant]

    async def process(
        self,
        context: ChatContext,
        call_next: Callable[[], Awaitable[None]],
    ) -> None:
        msgs = list(context.messages)
        user_indices = [i for i, m in enumerate(msgs) if m.role == "user"]
        if not user_indices:
            await call_next()
            return

        last_user_idx = user_indices[-1]
        user_question = (msgs[last_user_idx].text or "").strip()
        prior_msgs = msgs[:last_user_idx]
        has_stale_kb = self.kb_changed or any(
            m.additional_properties.get("kb_stale") for m in prior_msgs
        )
        has_prior_hollow = any(
            m.role == "assistant"
            and not any(getattr(c, "type", "") == "function_call" for c in (m.contents or []))
            and is_hollow_tool_promise(m.text or "")
            for m in prior_msgs
        )

        current_turn_tail = msgs[last_user_idx:]
        current_turn_docs = extract_user_documents_from_messages(current_turn_tail)
        current_turn_searched_kb = any(
            m.role == "tool" and _is_kb_tool_blob(_extract_message_blob(m))
            for m in current_turn_tail
        )
        current_turn_web_blobs = [
            _extract_message_blob(m)
            for m in current_turn_tail
            if m.role == "tool" and "<untrusted_web_source" in _extract_message_blob(m)
        ]
        current_turn_searched_web = bool(current_turn_web_blobs)
        current_turn_attempted_web = current_turn_searched_web or any(
            m.role == "tool"
            and (
                "No matching HTTPS Web Source results" in _extract_message_blob(m)
                or "External source" in _extract_message_blob(m)
                or "Web search is disabled" in _extract_message_blob(m)
            )
            for m in current_turn_tail
        )

        earlier_docs = (
            []
            if (current_turn_docs or current_turn_searched_kb)
            else extract_user_documents_from_messages(
                prior_msgs,
                skip_stale=True,
                newest_first=True,
            )
        )

        # Isolate post-tool synthesis from stale assistant answers and avoid ordering repeat KB calls
        if (current_turn_docs or current_turn_searched_kb or current_turn_searched_web) and last_user_idx > 0:
            system_msgs = [m for m in prior_msgs if m.role == "system"]
            prior_questions = [
                (m.text or "").strip()[:200]
                for m in prior_msgs
                if m.role == "user" and (m.text or "").strip()
            ][-3:]
            context_bridge: list[Message] = []
            if prior_questions:
                joined_q = "\n".join(f"- {q}" for q in prior_questions)
                context_bridge.append(
                    Message(
                        role="system",
                        contents=[f"[Earlier user questions in this session]\n{joined_q}"],
                    )
                )
            context.messages = [*system_msgs, *context_bridge, *current_turn_tail]
        elif (has_stale_kb or has_prior_hollow) and last_user_idx > 0:
            masked_prior = _mask_stale_history_for_call(
                prior_msgs,
                current_question_topics=extract_topic_tokens(user_question),
            )
            extra_sys: list[Message] = []
            if has_stale_kb:
                extra_sys.append(
                    Message(
                        role="system",
                        contents=[
                            "[KNOWLEDGE BASE UPDATED]: Documents in the user's Knowledge Base were "
                            "added, modified, or removed after earlier turns in this session. "
                            "Never reuse earlier factual/document answers; call search_personal_knowledge "
                            "to fetch current data."
                        ],
                    )
                )
            sys_head = [m for m in masked_prior if m.role == "system"]
            convo_head = [m for m in masked_prior if m.role != "system"]
            context.messages = [*sys_head, *extra_sys, *convo_head, *current_turn_tail]

        def _resolve_active_docs(reply_text: str) -> list[tuple[str, str]]:
            if current_turn_docs:
                return current_turn_docs
            if not earlier_docs or not reply_text:
                return []
            cited = [pair for pair in earlier_docs if pair[0] in reply_text]
            if cited:
                return cited
            q_tokens = {t.lower() for t in re.findall(r"[a-zA-ZÀ-ỹ0-9]{2,}", user_question)}
            matched: list[tuple[str, str]] = []
            for pair in earlier_docs:
                d_tokens = {t.lower() for t in re.findall(r"[a-zA-ZÀ-ỹ0-9]{2,}", pair[1])}
                if len(q_tokens & d_tokens) >= 2:
                    matched.append(pair)
            return matched

        async def _resolve_no_doc_fallback(raw_txt: str) -> str:
            hollow = is_hollow_tool_promise(raw_txt)
            if current_turn_searched_web:
                if hollow:
                    return await _synthesize_from_web_blob(
                        self.chat_client,
                        user_question,
                        current_turn_web_blobs[-1],
                    )
                return raw_txt

            if (
                self.settings is not None
                and not current_turn_attempted_web
                and (current_turn_searched_kb or hollow)
                and _is_lookup_candidate(user_question)
            ):
                policy = await get_runtime_web_policy(
                    self.settings.data_dir / "ai_agent.db",
                    self.settings,
                )
                taint_clear = self.risk_gate is None or self.risk_gate.can_auto_fallback_web()
                if policy.enable_web_search and taint_clear:
                    actor = self.user or Principal.from_user_id("owner")
                    web_tool = build_web_and_learning_tools(
                        actor,
                        self.settings,
                        web_transport=self.settings._web_transport,
                        dns_resolver=self.settings._dns_resolver,
                    )[0]
                    try:
                        web_blob = (
                            await self.risk_gate.execute_fallback_web_search(web_tool, user_question)
                            if self.risk_gate is not None
                            else str(await web_tool.invoke(arguments={"query": user_question, "max_results": 4}))
                        )
                        if "<untrusted_web_source" in web_blob:
                            return await _synthesize_from_web_blob(
                                self.chat_client,
                                user_question,
                                web_blob,
                            )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Tier-2 web fallback unavailable, falling back to Tier 3: %s", exc)

            if hollow and self.chat_client is not None:
                return await _generate_tier3_no_doc_answer(self.chat_client, user_question)
            return raw_txt

        can_fallback = bool(
            not current_turn_docs
            and not current_turn_searched_kb
            and has_stale_kb
            and self.retriever is not None
            and self.user is not None
        )
        should_guard_stream = bool(
            current_turn_docs
            or earlier_docs
            or can_fallback
            or current_turn_searched_kb
            or current_turn_searched_web
            or self.settings is not None
        )

        if should_guard_stream and context.stream:
            context.stream_buffer_updates = True
            context.stream_result_to_updates = lambda r: [
                ChatResponseUpdate(role=m.role or "assistant", contents=list(m.contents or []))
                for m in (r.messages or [])
            ]

            async def _transform_stream_final(resp: ChatResponse) -> ChatResponse:
                if _has_function_call(resp):
                    return _strip_text_from_function_call_response(resp)
                raw_txt = resp.text or ""
                active_docs = _resolve_active_docs(raw_txt)
                used_fallback = False
                if not active_docs and can_fallback:
                    active_docs = await self._fallback_retrieve_after_kb_update(user_question)
                    used_fallback = bool(active_docs)
                if active_docs:
                    fixed = await verify_and_repair_grounded_reply(
                        raw_txt,
                        user_question=user_question,
                        doc_entries=active_docs,
                        chat_client=self.chat_client,
                        force_part1_repair=used_fallback,
                    )
                else:
                    fixed = await _resolve_no_doc_fallback(raw_txt)
                if fixed == raw_txt:
                    return resp
                return ChatResponse(
                    messages=[Message(role="assistant", contents=[Content.from_text(fixed)])]
                )

            context.stream_result_transforms.append(_transform_stream_final)
            await call_next()
            return

        await call_next()
        if isinstance(context.result, ChatResponse):
            if _has_function_call(context.result):
                context.result = _strip_text_from_function_call_response(context.result)
                return
            raw_txt = context.result.text or ""
            active_docs = _resolve_active_docs(raw_txt)
            used_fallback = False
            if not active_docs and can_fallback:
                active_docs = await self._fallback_retrieve_after_kb_update(user_question)
                used_fallback = bool(active_docs)
            if active_docs:
                fixed = await verify_and_repair_grounded_reply(
                    raw_txt,
                    user_question=user_question,
                    doc_entries=active_docs,
                    chat_client=self.chat_client,
                    force_part1_repair=used_fallback,
                )
            else:
                fixed = await _resolve_no_doc_fallback(raw_txt)
            if fixed != raw_txt:
                context.result = ChatResponse(
                    messages=[Message(role="assistant", contents=[Content.from_text(fixed)])]
                )


@dataclass(slots=True)
class SearchHit:
    chunk_id: str
    doc_id: str
    source: str
    section: str
    content: str
    score: float

    @property
    def citation_id(self) -> str:
        return f"{self.source}#{self.section}"


class KnowledgeRetriever:
    """Hybrid Multilingual Vector (ChromaDB) + Keyword (SQLite FTS5) retriever with Pre-LLM ACL."""

    def __init__(self, ingestor: KnowledgeIngestor) -> None:
        self.ingestor = ingestor
        self.db_path = ingestor.db_path

    async def search(
        self,
        query: str,
        user: Principal,
        top_k: int = 4,
    ) -> list[SearchHit]:
        clean_query = query.strip()
        if not clean_query:
            return []
        safe_k = max(1, min(top_k, 20))

        def _load_allowed_sources() -> dict[str, str]:
            with connect_db(self.db_path) as conn:
                allowed_ids = list_authorized_doc_ids(conn, user)
                if not allowed_ids:
                    return {}
                placeholders = ",".join("?" for _ in allowed_ids)
                rows = conn.execute(
                    f"SELECT doc_id, display_source FROM knowledge_documents "  # noqa: S608
                    f"WHERE doc_id IN ({placeholders})",
                    tuple(allowed_ids),
                ).fetchall()
                return {str(r["doc_id"]): str(r["display_source"]) for r in rows}

        allowed_map = await run_db(_load_allowed_sources)
        if not allowed_map:
            return []

        allowed_list = sorted(allowed_map.keys())
        candidate_limit = safe_k * 3

        # Branch 1: SQLite FTS5 exact/prefix keyword match restricted to allowed_docs
        fts_expr = build_safe_fts_query(clean_query)

        def _fts_search() -> list[tuple[str, str, str, str]]:
            if not fts_expr:
                return []
            placeholders = ",".join("?" for _ in allowed_list)
            with connect_db(self.db_path) as conn:
                rows = conn.execute(
                    f"""
                    SELECT c.chunk_id, c.doc_id, c.section, c.content
                    FROM knowledge_chunks_fts AS f
                    JOIN knowledge_chunks AS c ON c.id = f.rowid
                    WHERE c.doc_id IN ({placeholders}) AND knowledge_chunks_fts MATCH ?
                    ORDER BY bm25(knowledge_chunks_fts)
                    LIMIT ?
                    """,  # noqa: S608
                    (*allowed_list, fts_expr, candidate_limit),
                ).fetchall()
                return [
                    (str(r["chunk_id"]), str(r["doc_id"]), str(r["section"]), str(r["content"]))
                    for r in rows
                ]

        fts_hits = await run_db(_fts_search)

        # Branch 2: ChromaDB cosine vector search restricted to allowed_docs
        vector_hits: list[tuple[str, str, str, str]] = []
        try:
            q_vecs = await self.ingestor._embed_fn([clean_query])
        except httpx.HTTPError as exc:
            logger.warning("Embedding endpoint unavailable during search, using FTS5 only: %s", exc)
            q_vecs = []

        if q_vecs:
            q_vec = q_vecs[0]

            def _vector_search() -> list[tuple[str, str, str, str]]:
                collection = self.ingestor.get_collection()
                total = collection.count()
                if total == 0:
                    return []
                where_filter: dict[str, Any] = (
                    {"doc_id": allowed_list[0]}
                    if len(allowed_list) == 1
                    else {"doc_id": {"$in": allowed_list}}
                )
                res = collection.query(
                    query_embeddings=[q_vec],
                    n_results=min(max(candidate_limit, 4), total),
                    where=where_filter,
                    include=["documents", "metadatas", "distances"],
                )
                ids = (res.get("ids") or [[]])[0]
                docs = (res.get("documents") or [[]])[0]
                metas = (res.get("metadatas") or [[]])[0]
                dists = (res.get("distances") or [[]])[0]
                out: list[tuple[str, str, str, str]] = []
                for cid, content, meta, dist in zip(ids, docs, metas, dists, strict=False):
                    if dist is not None and float(dist) > MAX_COSINE_DISTANCE:
                        continue
                    meta_dict = meta if isinstance(meta, dict) else {}
                    doc_id = str(meta_dict.get("doc_id", ""))
                    section = str(meta_dict.get("section", "section"))
                    if doc_id in allowed_map and content:
                        out.append((str(cid), doc_id, section, str(content)))
                return out

            vector_hits = await run_db(_vector_search)

        # Reciprocal Rank Fusion + Defense-in-depth ACL verification
        scores: dict[str, float] = {}
        payloads: dict[str, tuple[str, str, str]] = {}

        for ranked_list in (vector_hits, fts_hits):
            for rank, (cid, doc_id, section, content) in enumerate(ranked_list, start=1):
                if doc_id not in allowed_map:
                    continue
                scores[cid] = scores.get(cid, 0.0) + (1.0 / (RRF_K + rank))
                payloads[cid] = (doc_id, section, content)

        ranked_ids = sorted(scores.keys(), key=lambda k: scores[k], reverse=True)[:safe_k]
        return [
            SearchHit(
                chunk_id=cid,
                doc_id=payloads[cid][0],
                source=allowed_map[payloads[cid][0]],
                section=payloads[cid][1],
                content=payloads[cid][2],
                score=round(scores[cid], 6),
            )
            for cid in ranked_ids
        ]


def make_sandbox_sync_hook(ingestor: KnowledgeIngestor) -> NoteChangedHook:
    """Keep Sandbox Notes synchronized with the Knowledge Base under private visibility."""

    async def _on_note_changed(action: str, user_id: str, target: Path) -> None:
        try:
            if action == "delete":
                await ingestor.remove_document_by_path(user_id, target)
            elif action == "upsert" and target.suffix.lower() in SUPPORTED_INGEST_SUFFIXES:
                await ingestor.ingest_file(
                    target,
                    owner_id=user_id,
                    visibility="private",
                )
        except httpx.HTTPError as exc:
            logger.warning("Deferred RAG sync for '%s' (embedding server unreachable): %s", target.name, exc)

    return _on_note_changed


def build_knowledge_tools(
    user: Principal,
    retriever: KnowledgeRetriever,
    citations_sink: list[CitationDTO] | None = None,
) -> list[Any]:
    @tool(
        description=(
            "Search the user's authorized Knowledge Base (documents and notes) via multilingual "
            "Hybrid Search (Vietnamese & English). Always call this first for factual, numeric, "
            "rate, policy, document, or technical code questions. Retry with a refined query at most once."
        )
    )
    async def search_personal_knowledge(
        query: Annotated[
            str,
            Field(description="Search question or keywords to look up in the Knowledge Base"),
        ],
        top_k: Annotated[
            int,
            Field(description="Maximum excerpts to retrieve (1-8, default 4)"),
        ] = 4,
    ) -> str:
        hits = await retriever.search(query, user, top_k=max(1, min(top_k, 8)))
        if not hits:
            return (
                "No matching document found in the current user's authorized Knowledge Base. "
                "Do NOT call search_personal_knowledge again in this turn. "
                "If web_search is available in your tools, call web_search now; "
                "otherwise answer directly using pre-trained knowledge (stating the 10/2023 cutoff)."
            )

        if citations_sink is not None:
            existing = {(c.source, c.chunk_id) for c in citations_sink}
            for hit in hits:
                key = (hit.source, hit.citation_id)
                if key not in existing:
                    existing.add(key)
                    citations_sink.append(CitationDTO(source=hit.source, chunk_id=hit.citation_id))

        return format_knowledge_tool_result(hits)

    return [search_personal_knowledge]
