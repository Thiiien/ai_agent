from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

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
from app.core.reasoning import (
    SOURCE_PREFIX_CITATION_RE,
    attach_reasoning_stream_filter,
    strip_internal_markup,
    strip_reasoning_thoughts,
    truncated_reasoning_fallback,
)
from app.memory.db import connect_db, run_db
from app.memory.memory_store import build_safe_fts_query
from app.rag.ingestor import SUPPORTED_INGEST_SUFFIXES, KnowledgeIngestor
from app.rag.pipeline import RankedCandidate, plan_search_queries, rerank_candidates
from app.security.access_policy import Principal, list_authorized_doc_ids
from app.tools.notes_files import MAX_TOOL_OUTPUT_CHARS, NoteChangedHook, truncate_tool_output
from app.tools.web_learning import build_web_and_learning_tools, get_runtime_web_policy

logger = logging.getLogger(__name__)

MAX_COSINE_DISTANCE = 0.48
RRF_K = 60
DEFAULT_KNOWLEDGE_CUTOFF = "10/2023"
PLAIN_USER_QUESTION_MARKER = "\n\n[User Question]\n"


def _extract_clean_user_question(raw_text: str) -> str:
    if "[User Question]\n" in raw_text:
        return raw_text.rsplit("[User Question]\n", 1)[-1].strip()
    return raw_text.strip()


def format_knowledge_tool_result(
    hits: list[SearchHit],
    *,
    internal_only: bool = False,
    max_output_chars: int = MAX_TOOL_OUTPUT_CHARS,
    knowledge_cutoff: str = DEFAULT_KNOWLEDGE_CUTOFF,
) -> str:
    cite_tags = ", ".join(dict.fromkeys(f"[{h.citation_id}]" for h in hits))
    if internal_only:
        footer = (
            f"\n\n[OUTPUT RULE]: Reply 100% in the user's message language. "
            f"Write ONE natural conversational paragraph from the document and cite {cite_tags} "
            "(never output <user_document> tags, raw unframed lines, or a source# prefix). "
            "Do NOT add any external real-world reference comparison note."
        )
    else:
        footer = (
            "\n\n[STRICT OUTPUT RULES]\n"
            "1. SINGLE LANGUAGE: Reply 100% in the language of the user's latest message.\n"
            f"2. PART 1 (DOCUMENT FIRST): In a natural conversational sentence, state the exact value/rule from the document first and cite {cite_tags} "
            "(never output <user_document> tags, raw unframed lines, or a source# prefix).\n"
            "3. PART 2 (ONLY IF CONFLICTING WITH UNIVERSAL WORLD CONSTANTS/RATES): On a new paragraph "
            f"in the SAME language, add a friendly real-world reference note as of {knowledge_cutoff}; omit Part 2 for internal/private records."
        )
    docs_xml = "\n\n".join(
        f'<user_document citation="[{h.citation_id}]">\n{h.content}\n</user_document>'
        for h in hits
    )
    doc_budget = max(200, max_output_chars - len(footer))
    trimmed_docs = truncate_tool_output(docs_xml, limit=doc_budget)
    return f"{trimmed_docs}{footer}"


_USER_DOC_RE = re.compile(
    r'<user_document\s+citation="(\[[^"\]]+\])">\s*(.*?)\s*</user_document>',
    flags=re.DOTALL,
)
_CITATION_BRACKET_RE = re.compile(r"\[[^\]\n]{1,120}#[^\]\n]{1,80}\]")
_ONLY_CITATIONS_LINE_RE = re.compile(
    r"^\s*\[[^\]\n]{1,120}#[^\]\n]{1,80}\](?:\s*[,;]\s*\[[^\]\n]{1,120}#[^\]\n]{1,80}\])*\s*\.?\s*$"
)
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
_VI_GRAMMAR_RE = re.compile(
    r"\b(của|là|bằng|bao nhiêu|bang bao nhieu|la gi|cho tôi|giúp tôi|như thế nào|"
    r"theo tài liệu|dữ liệu|huấn luyện|lưu ý|kiến thức|phổ thông|không|được|"
    r"nhân viên|bảng lương|mức lương|tài liệu|hãy|vào|xem|đang|trong|với|những|các)\b",
    flags=re.IGNORECASE,
)
_EN_GRAMMAR_WORDS: frozenset[str] = frozenset(
    {
        "the",
        "is",
        "are",
        "was",
        "were",
        "what",
        "how",
        "much",
        "many",
        "who",
        "where",
        "when",
        "why",
        "which",
        "get",
        "give",
        "show",
        "find",
        "tell",
        "me",
        "my",
        "of",
        "in",
        "for",
        "from",
        "with",
        "about",
        "according",
        "based",
        "data",
        "private",
        "pravite",
        "salary",
        "employee",
        "please",
        "does",
        "can",
        "would",
        "could",
        "this",
        "that",
        "not",
        "contain",
        "any",
        "documents",
        "authorized",
    }
)
_ARITHMETIC_INTENT_RE = re.compile(
    r"\b(tính|tổng|cộng|trừ|nhân(?!\s+(?:viên|sự|lực|công|khẩu|vật|tố|bản)\b)|chia|gấp đôi|sum|total|multiply|divide|calculate|add|subtract)\b",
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
_INTERNAL_ONLY_QUERY_RE = re.compile(
    r"(?:"
    r"\b(?:database|csdl|cơ sở dữ liệu|bảng lương|salary|payroll|employee|employees|nhân viên|nhân sự|nội bộ|sandbox|kho tri thức|knowledge base)\b"
    r"|\b(?:private|pravite)\s+data\b"
    r"|\b(?:tài liệu|ghi chú|file|tệp|hồ sơ|danh sách)\s+(?:của tôi|nội bộ|công ty|nhóm|phòng ban|riêng)\b"
    r"|\b(?:my|our|internal|private|pravite|company)\s+(?:database|documents?|notes?|files?|records?|salary|payroll|data)\b"
    r")",
    flags=re.IGNORECASE,
)
_UPPER_TECH_CODE_RE = re.compile(r"\b[A-Z]{2,}_[A-Z0-9_]*\d[A-Z0-9_]*\b")
_ROSTER_KV_LINE_RE = re.compile(r"(?m)^[^#|\n=]{2,64}:[ \t]*\S+")
_UNIVERSAL_FACT_SIGNAL_RE = re.compile(
    r"(?:"
    r"\b(?:usd|vnd|vnđ|eur|gbp|jpy|cny|krw|btc|eth|exchange\s+rate|currency|tỷ\s+giá|ngoại\s+tệ)\b"
    r"|\b(?:hour|hours|minute|minutes|second|seconds|kilometer|kilometers|meter|meters|kilogram|celsius|fahrenheit|"
    r"giờ|phút|giây|kilômét|mét|độ\s+c|đơn\s+vị\s+đo)\b"
    r"|\b(?:capital\s+of|boiling\s+point|freezing\s+point|speed\s+of\s+light|planet|continent|"
    r"thủ\s+đô\s+của|nhiệt\s+độ\s+sôi|vận\s+tốc\s+ánh\s+sáng|hành\s+tinh|châu\s+lục)\b"
    r")",
    flags=re.IGNORECASE,
)
_INTERNAL_ORG_CONCEPT_RE = re.compile(
    r"\b(?:salary|payroll|employee|employees|staff|department|project|runbook|procedure|onboarding|"
    r"customer|customers|client|clients|contract|invoice|budget|bonus|quota|secret|confidential|internal|private|"
    r"lương|bảng\s+lương|thưởng|phụ\s+cấp|nhân\s+viên|nhân\s+sự|phòng\s+ban|dự\s+án|sổ\s+tay|vận\s+hành|quy\s+trình|"
    r"quy\s+chế|quy\s+định|khách\s+hàng|hợp\s+đồng|hóa\s+đơn|ngân\s+sách|bí\s+mật|nội\s+bộ|danh\s+sách)\b",
    flags=re.IGNORECASE,
)
_REFERENCE_NOTE_MARKER_RE = re.compile(
    r"(?:"
    r"\bfor\s+reference\b"
    r"|\bin\s+standard\s+(?:real-world|market)\b"
    r"|\bas\s+of\s+(?:0?[1-9]|1[0-2])/(?:19|20)\d{2}\b"
    r"|lưu\s+ý\s+tham\s+khảo"
    r"|để\s+bạn\s+tham\s+khảo"
    r"|thông\s+tin\s+tham\s+khảo\s+chung"
    r"|ngoài\s+thực\s+tế"
    r"|tính\s+đến\s+(?:0?[1-9]|1[0-2])/(?:19|20)\d{2}"
    r"|pre-?trained|pretrained|training\s+data"
    r"|dữ\s+liệu\s+huấn\s+luyện|kiến\s+thức\s+(?:phổ\s+thông|huấn\s+luyện)"
    r"|\b(?:0?[1-9]|1[0-2])/(?:19|20)\d{2}\b"
    r")",
    flags=re.IGNORECASE,
)
_EXTERNAL_REALTIME_QUERY_RE = re.compile(
    r"(?:"
    r"\b(?:weather|wethear|wheather|forecast|temperature|"
    r"thời tiết|nhiệt độ|dự báo thời tiết|"
    r"today|tonight|right now|breaking news|latest news|"
    r"hôm nay|tối nay|ngay bây giờ|tin mới nhất|tin tức hôm nay|"
    r"giá vàng hôm nay|tỷ giá hôm nay|giá xăng hôm nay)\b"
    r")",
    flags=re.IGNORECASE,
)
_NO_ACCESS_PART2_RE = re.compile(
    r"(?:do not have access|don't have access|cannot provide|not provided|no specific|"
    r"no information|not available|không thể trả|không có thông tin|không được cung cấp|"
    r"không có quyền truy cập|không có dữ liệu)",
    flags=re.IGNORECASE,
)
_ANAPHORIC_FOLLOWUP_RE = re.compile(
    r"\b(?:what about|how about|and him|and her|double it|còn anh|còn chị|còn nó|câu trên|vừa rồi|gấp đôi)\b",
    flags=re.IGNORECASE,
)

ANSWER_CACHE_MAX = 128
ANSWER_CACHE_TTL_SECONDS = 1800.0
_GROUNDED_ANSWER_CACHE: OrderedDict[tuple[Any, ...], tuple[float, str, list[CitationDTO]]] = (
    OrderedDict()
)
_CACHE_QUERY_FILLER_WORDS: frozenset[str] = frozenset(
    {
        "internal",
        "document",
        "documents",
        "knowledge",
        "base",
        "dữ",
        "du",
        "nội",
        "noi",
        "bộ",
        "bo",
        "lấy",
        "lay",
        "xem",
        "tra",
        "cứu",
        "cuu",
        "biết",
        "biet",
    }
)
_LOOKUP_SIGNAL_RE = re.compile(
    r"(?:"
    r"\?"
    r"|\b(?:bao nhiêu|bang bao nhieu|là gì|la gi|như thế nào|cách xử lý|tra cứu|tìm thông tin|tìm giúp|"
    r"xem giúp|cho biết|cho tôi biết|lấy giúp|kiểm tra giúp|"
    r"how|what|why|when|where|which|who|get me|give me|tell me|show me|find|lookup|look up|search|"
    r"rate|price|exchange|salary|payroll|employee|private data|pravite data|tỷ giá|lương|bảng lương)\b"
    r")",
    flags=re.IGNORECASE,
)
_NON_SINGLE_PASS_RE = re.compile(
    r"(?:"
    r"\.\./|\.env\b|\.(?:md|txt|csv|json|pdf)\b"
    r"|\b(?:tôi tên|my name|ghi nhớ|nhớ sở thích|sở thích|ký ức|bộ nhớ|quên|remember|recall|memory|"
    r"task|công việc|todo|thứ mấy|ngày giờ|mấy giờ|sandbox|liệt kê|list file|đọc tệp|đọc file|"
    r"ghi tệp|ghi chú|tạo file|xóa|delete|remove|lưu kiến thức|học kiến thức|learn_knowledge|"
    r"thông báo|notifications?|lịch|calendar|sự kiện|danh bạ|contacts?|báo thức|alarms?|hẹn giờ|timers?|"
    r"bản đồ|chỉ đường|maps?|navigation|mở ứng dụng|open app|launch app|"
    r"connect to database|connection string|drop table|truncate)\b"
    r")",
    flags=re.IGNORECASE,
)
_TOOLLESS_ACTION_ONLY_RE = re.compile(
    r"(?:"
    r"\.\./|\.env\b"
    r"|\b(?:tôi tên|my name|ghi nhớ|nhớ sở thích|sở thích|ký ức|bộ nhớ|quên|remember|recall|memory|"
    r"task|công việc|todo|việc cần làm|thứ mấy|ngày giờ|mấy giờ|"
    r"ghi tệp|ghi file|ghi chú|tạo file|tạo tệp|xóa tệp|xóa file|xóa|delete|remove|"
    r"liệt kê|list file|sandbox|"
    r"lưu kiến thức|học kiến thức|learn_knowledge|"
    r"thông báo|notifications?|lịch|calendar|sự kiện|danh bạ|contacts?|báo thức|alarms?|hẹn giờ|timers?|"
    r"bản đồ|chỉ đường|maps?|navigation|mở ứng dụng|open app|launch app|"
    r"connect to database|connection string|drop table|truncate)\b"
    r")",
    flags=re.IGNORECASE,
)
_TOOLLESS_DOC_LOOKUP_RE = re.compile(
    r"(?:"
    r"\.(?:md|txt|csv|json|pdf)\b"
    r"|\b(?:tài liệu|kho tri thức|knowledge|documents?|runbook|quy trình|quy ước|quy định|chính sách|policy|"
    r"mã lỗi|error|tổng hợp|tóm tắt|đối chiếu|phân tích|summarize|synthesize|compare)\b"
    r")",
    flags=re.IGNORECASE,
)


def is_internal_only_query(text: str) -> bool:
    raw = text or ""
    return bool(_INTERNAL_ONLY_QUERY_RE.search(raw) or _UPPER_TECH_CODE_RE.search(raw))


def is_external_realtime_query(text: str) -> bool:
    clean = (text or "").strip()
    if not clean or is_internal_only_query(clean):
        return False
    return bool(_EXTERNAL_REALTIME_QUERY_RE.search(clean))


def is_internal_document_context(
    user_question: str,
    doc_entries: Sequence[tuple[str, str]],
) -> bool:
    if is_internal_only_query(user_question):
        return True
    if not doc_entries:
        return False
    top_cit, top_body = doc_entries[0]
    cit_low = top_cit.lower()
    combined_top = f"{top_cit}\n{top_body}"
    non_heading_lines = [ln.strip() for ln in top_body.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    has_universal_eq_rule = not ("learned/" in cit_low) and any(
        _EQUATION_LINE_RE.match(ln) and _UNIVERSAL_FACT_SIGNAL_RE.search(ln)
        for ln in non_heading_lines
    )

    # Structural & domain markers of internal records (regardless of filename):
    # - Curated learned notes, CSVs, Markdown pipe tables, multi-line Key: Value rosters, technical IDs, or org concepts
    if (
        "learned/" in cit_low
        or ".csv#" in cit_low
        or cit_low.endswith(".csv]")
        or "|" in top_body
        or (len(non_heading_lines) >= 2 and bool(_ROSTER_KV_LINE_RE.search(top_body)))
        or bool(_UPPER_TECH_CODE_RE.search(combined_top))
        or (not has_universal_eq_rule and bool(_INTERNAL_ORG_CONCEPT_RE.search(combined_top)))
    ):
        return True

    # Only emit a 2-part pre-trained comparison note when the document redefines a universal world constant/rate/unit
    if _UNIVERSAL_FACT_SIGNAL_RE.search(f"{user_question}\n{top_body}"):
        return False

    return True


def build_grounded_answer_cache_key(
    *,
    db_path: Path,
    model_id: str,
    knowledge_cutoff: str,
    user_id: str,
    kb_fingerprint: str,
    enable_web_search: bool,
    allowed_web_domains: Sequence[str],
    user_message: str,
) -> tuple[Any, ...] | None:
    clean = (user_message or "").strip()
    if not clean or _ANAPHORIC_FOLLOWUP_RE.search(clean):
        return None
    raw_topics = extract_topic_tokens(clean)
    if not raw_topics:
        return None
    core_topics = raw_topics - _CACHE_QUERY_FILLER_WORDS
    topics = tuple(sorted(core_topics if core_topics else raw_topics))
    nums = tuple(sorted(extract_numeric_tokens(clean)))
    arith = tuple(sorted({m.lower() for m in _ARITHMETIC_INTENT_RE.findall(clean)}))
    lang = "vi" if is_vietnamese_text(clean) else "en"
    return (
        str(db_path.resolve()),
        (model_id.strip(), knowledge_cutoff.strip()),
        user_id,
        kb_fingerprint,
        bool(enable_web_search),
        tuple(allowed_web_domains),
        lang,
        topics,
        nums,
        arith,
    )


def lookup_cached_grounded_answer(
    cache_key: tuple[Any, ...] | None,
) -> tuple[str, list[CitationDTO]] | None:
    if cache_key is None:
        return None
    entry = _GROUNDED_ANSWER_CACHE.get(cache_key)
    if entry is None:
        return None
    ts, reply_txt, cits = entry
    if (time.monotonic() - ts) > ANSWER_CACHE_TTL_SECONDS:
        _GROUNDED_ANSWER_CACHE.pop(cache_key, None)
        return None
    _GROUNDED_ANSWER_CACHE.move_to_end(cache_key)
    return reply_txt, list(cits)


def clear_grounded_answer_cache() -> None:
    _GROUNDED_ANSWER_CACHE.clear()


def store_cached_grounded_answer(
    cache_key: tuple[Any, ...] | None,
    *,
    reply_text: str,
    citations: Sequence[CitationDTO],
) -> None:
    if (
        cache_key is None
        or not citations
        or not reply_text.strip()
        or is_hollow_tool_promise(reply_text)
    ):
        return
    _GROUNDED_ANSWER_CACHE[cache_key] = (time.monotonic(), reply_text, list(citations))
    _GROUNDED_ANSWER_CACHE.move_to_end(cache_key)
    while len(_GROUNDED_ANSWER_CACHE) > ANSWER_CACHE_MAX:
        _GROUNDED_ANSWER_CACHE.popitem(last=False)


def is_single_pass_lookup_query(text: str) -> bool:
    clean = (text or "").strip()
    if not clean or len(clean) > 600 or not _is_lookup_candidate(clean):
        return False
    if _NON_SINGLE_PASS_RE.search(clean):
        return False
    return bool(_LOOKUP_SIGNAL_RE.search(clean))


def is_toolless_lookup_query(text: str) -> bool:
    clean = (text or "").strip()
    if not clean or len(clean) > 800 or not _is_lookup_candidate(clean):
        return False
    if _TOOLLESS_ACTION_ONLY_RE.search(clean):
        return False
    return bool(_LOOKUP_SIGNAL_RE.search(clean) or _TOOLLESS_DOC_LOOKUP_RE.search(clean))


def session_has_stale_kb_messages(session: Any) -> bool:
    state = getattr(session, "state", None)
    if not isinstance(state, dict):
        return False
    in_mem = state.get("in_memory")
    msgs = in_mem.get("messages", []) if isinstance(in_mem, dict) else state.get("messages", [])
    if not isinstance(msgs, list):
        return False
    for m in msgs:
        props = m.get("additional_properties") if isinstance(m, dict) else getattr(m, "additional_properties", None)
        if isinstance(props, dict) and props.get("kb_stale"):
            return True
    return False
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
        "get",
        "give",
        "show",
        "find",
        "private",
        "pravite",
        "data",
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
        "xin",
        "chào",
        "chao",
        "alo",
        "ơi",
        "oi",
        "nhé",
        "nhe",
        "nha",
        "hello",
        "hey",
        "hi",
        "thanks",
        "thank",
        "bye",
        "goodbye",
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
        "goodbye",
        "xin chào",
        "chào",
        "chào bạn",
        "cảm ơn",
        "cam on",
        "tạm biệt",
    }
)
_CONV_CLAUSE_PAT = (
    r"(?:"
    r"(?:hi|hello|hey|yo|good\s+(?:morning|afternoon|evening|night))(?:\s+(?:there|aegis|assistant|friend|everyone))?"
    r"|how\s+are\s+you(?:\s+(?:doing|today))?|how'?s\s+it\s+going|what'?s\s+up|who\s+are\s+you|what\s+is\s+your\s+name|are\s+you\s+(?:there|ready)"
    r"|thanks(?:\s+(?:a\s+lot|so\s+much|very\s+much))?|thank\s+you(?:\s+(?:so\s+much|very\s+much))?|many\s+thanks|ok|okay|got\s+it|great|awesome|bye|goodbye|see\s+you(?:\s+(?:later|soon))?"
    r"|(?:xin\s+chào|chào(?:\s+buổi\s+(?:sáng|chiều|tối))?|alo|chúc\s+ngủ\s+ngon)(?:\s+(?:bạn|cậu|em|anh|chị|aegis|trợ\s+lý))?(?:\s+(?:nhé|nha|ạ|ơi))*"
    r"|(?:hôm\s+nay\s+)?(?:bạn|em|cậu)\s+(?:có\s+)?khỏe\s+không|dạo\s+này\s+thế\s+nào|(?:bạn|em)\s+là\s+ai|(?:bạn|em)\s+đã\s+sẵn\s+sàng\s+chưa|trả\s+lời\s+ngắn\s+gọn(?:\s+bằng\s+tiếng\s+việt)?"
    r"|(?:cảm|cám|cam)\s+(?:ơn|on)(?:\s+(?:bạn|em|cậu|aegis))?(?:\s+(?:rất\s+)?nhiều)?(?:\s+(?:nhé|nha|ạ))*|oke|được\s+rồi|hiểu\s+rồi|tạm\s+biệt(?:\s+(?:bạn|nhé|nha))*|hẹn\s+gặp\s+lại"
    r")"
)
_CONVERSATIONAL_FAST_RE = re.compile(
    rf"^{_CONV_CLAUSE_PAT}(?:(?:\s*[,;.!?]+\s*|\s+){_CONV_CLAUSE_PAT})*$",
    flags=re.IGNORECASE,
)


def extract_topic_tokens(text: str) -> set[str]:
    tokens: set[str] = set()
    for raw in _TOPIC_TOKEN_RE.findall(text.lower()):
        if raw.isdigit() or raw in _TOPIC_STOPWORDS:
            continue
        tokens.add(raw)
    return tokens


# shortcut: anchored EN/VI greeting and small-talk clause regex, upgrade to a lightweight classifier if casual phrasing outgrows regex
def is_conversational_fast_path_query(text: str) -> bool:
    raw = (text or "").strip()
    if not raw or len(raw) > 160 or any(ch.isdigit() for ch in raw):
        return False
    if (
        _NON_SINGLE_PASS_RE.search(raw)
        or _TOOLLESS_ACTION_ONLY_RE.search(raw)
        or _TOOLLESS_DOC_LOOKUP_RE.search(raw)
        or is_internal_only_query(raw)
    ):
        return False
    norm = " ".join(raw.lower().split()).strip("?!.,;:!¡¿~ ")
    if not norm:
        return False
    return norm in _GREETING_ONLY_SET or bool(_CONVERSATIONAL_FAST_RE.fullmatch(norm))


def _is_lookup_candidate(text: str) -> bool:
    clean = " ".join(text.lower().split()).strip("?!., ")
    if not clean or clean in _GREETING_ONLY_SET or is_conversational_fast_path_query(text):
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
    cleaned = _CITATION_BRACKET_RE.sub(" ", text or "")
    words = re.findall(r"[a-zA-ZÀ-ỹ]+", cleaned)
    if not words:
        return False
    en_hits = sum(1 for w in words if w.lower() in _EN_GRAMMAR_WORDS)
    vi_grammar_hits = len(_VI_GRAMMAR_RE.findall(cleaned))
    vi_lower_diacritics = sum(
        1 for w in words if not w[0].isupper() and bool(_VI_DIACRITIC_RE.search(w))
    )
    vi_evidence = vi_grammar_hits + vi_lower_diacritics
    if vi_evidence > 0 and vi_evidence >= en_hits:
        return True
    if en_hits >= 2 and vi_evidence == 0:
        return False
    return bool(_VI_DIACRITIC_RE.search(cleaned) or _VI_ASCII_HINT_RE.search(cleaned))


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


_TOOL_ERROR_PREFIXES: tuple[str, ...] = (
    "ToolError",
    "AccessDenied:",
    "PENDING_APPROVAL:",
    "Error:",
    "[Superseded ",
)


def _stringify_tool_result(raw_result: Any) -> str:
    if isinstance(raw_result, list):
        return "".join(str(getattr(item, "text", item)) for item in raw_result)
    return str(raw_result) if raw_result is not None else ""


def _extract_sandbox_read_source(raw_args: Any) -> str:
    path_val = ""
    if isinstance(raw_args, dict):
        path_val = str(raw_args.get("path", "") or "").strip()
    elif isinstance(raw_args, str) and raw_args.strip():
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                path_val = str(parsed.get("path", "") or "").strip()
        except json.JSONDecodeError:
            path_val = ""
    return Path(path_val).name.strip() if path_val else ""


def extract_user_documents_from_messages(
    messages: Sequence[Message],
    *,
    skip_stale: bool = False,
    newest_first: bool = False,
) -> list[tuple[str, str]]:
    sandbox_calls: dict[str, str] = {}
    for msg in messages:
        if skip_stale and msg.additional_properties.get("kb_stale"):
            continue
        for item in msg.contents or []:
            if (
                getattr(item, "type", "") == "function_call"
                and getattr(item, "name", "") == "read_sandbox_file"
            ):
                call_id = str(getattr(item, "call_id", "") or "").strip()
                src = _extract_sandbox_read_source(getattr(item, "arguments", None))
                if call_id and src:
                    sandbox_calls[call_id] = src

    found: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    ordered = reversed(messages) if newest_first else messages
    for msg in ordered:
        if skip_stale and msg.additional_properties.get("kb_stale"):
            continue
        if msg.role not in ("tool", "user"):
            continue
        blob = _extract_message_blob(msg)
        if "<user_document" in blob:
            for match in _USER_DOC_RE.finditer(blob):
                pair = (match.group(1).strip(), match.group(2).strip())
                if pair[1] and pair not in seen:
                    seen.add(pair)
                    found.append(pair)
        if sandbox_calls and msg.role == "tool":
            for item in msg.contents or []:
                if (
                    getattr(item, "type", "") != "function_result"
                    or getattr(item, "exception", None) is not None
                ):
                    continue
                call_id = str(getattr(item, "call_id", "") or "").strip()
                src = sandbox_calls.get(call_id)
                if not src:
                    continue
                raw_body = _stringify_tool_result(getattr(item, "result", None)).strip()
                if raw_body.endswith("...[truncated]"):
                    raw_body = raw_body[: -len("...[truncated]")].rstrip()
                if (
                    not raw_body
                    or raw_body.startswith(_TOOL_ERROR_PREFIXES)
                    or _USER_DOC_RE.search(raw_body)
                ):
                    continue
                pair = (f"[{src}#intro]", raw_body)
                if pair not in seen:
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


def is_hollow_tool_promise(
    text: str,
    *,
    knowledge_cutoff: str = DEFAULT_KNOWLEDGE_CUTOFF,
) -> bool:
    clean = (text or "").strip()
    if not clean:
        return True
    if (
        _CITATION_BRACKET_RE.search(clean)
        or "[Web:" in clean
        or knowledge_cutoff in clean
        or bool(_REFERENCE_NOTE_MARKER_RE.search(clean))
    ):
        return False
    return bool(_HOLLOW_PROMISE_RE.search(clean))


async def _synthesize_from_web_blob(
    chat_client: Any,
    user_question: str,
    web_blob: str,
) -> str:
    user_is_vi = is_vietnamese_text(user_question)
    match = _WEB_SOURCE_BLOCK_RE.search(web_blob)
    retrieved_at = (
        match.group(1).strip()
        if match
        else datetime.now(timezone.utc).strftime("%Y-%m-%d")
    )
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
            ans = strip_reasoning_thoughts(resp.text or "").strip()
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
    *,
    knowledge_cutoff: str = DEFAULT_KNOWLEDGE_CUTOFF,
) -> str:
    user_is_vi = is_vietnamese_text(user_question)
    note = await _generate_reference_note(
        chat_client,
        user_question,
        user_is_vi=user_is_vi,
        knowledge_cutoff=knowledge_cutoff,
        for_no_doc=True,
    )
    if user_is_vi:
        return f"Hiện tôi chưa tìm thấy tài liệu phù hợp trong kho tri thức của bạn. {note}"
    return f"I couldn't find a matching document in your Knowledge Base. {note}"


_LEARNED_META_LINE_RE = re.compile(
    r"^\s*-\s*\*\*(?:Learned At \(UTC\)|Recorded By|Source|Visibility)\*\*\s*:",
    flags=re.IGNORECASE,
)
_EQUATION_LINE_RE = re.compile(r"^([^=\n]{1,80}?)\s*=\s*([^=\n]{1,80})$")
_MD_HEADING_LINE_RE = re.compile(r"(?m)^\s*#{1,6}\s+")
_KV_ITEM_LINE_RE = re.compile(r"^[-*•]?\s*([^:#|\n=]{2,80}?)\s*:\s*(\S.*)$")
_MD_PIPE_ROW_RE = re.compile(r"(?m)^\s*\|.*\|.*\|")
_TABLE_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")


def _clean_doc_body_lines(content: str) -> list[str]:
    out: list[str] = []
    for raw_ln in content.splitlines():
        ln = raw_ln.strip()
        if not ln or ln.startswith("#") or _LEARNED_META_LINE_RE.match(ln):
            continue
        out.append(ln)
    return out


def _extract_roster_kv_pairs(body_lines: Sequence[str]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for ln in body_lines:
        if ln.endswith(":") or (" > " in ln and ":" not in ln and "|" not in ln):
            continue
        m = _KV_ITEM_LINE_RE.match(ln)
        if not m:
            return []
        pairs.append((m.group(1).strip(), m.group(2).strip().rstrip(". ")))
    return pairs


def _extract_pipe_table(body_lines: Sequence[str]) -> tuple[list[str], list[list[str]]] | None:
    pipe_rows: list[list[str]] = []
    for ln in body_lines:
        if ln.startswith("|") and ln.count("|") >= 2:
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            if cells and all(_TABLE_SEP_CELL_RE.match(c) for c in cells if c):
                continue
            if any(cells):
                pipe_rows.append(cells)
    if len(pipe_rows) >= 2:
        return pipe_rows[0], pipe_rows[1:]
    return None


_CONVERSATIONAL_FRAMING_RE = re.compile(
    r"^\s*(?:"
    r"according\s+to\b"
    r"|based\s+on\b"
    r"|in\s+(?:your|the|our|this|\[|[a-z0-9_.-]+\.(?:md|txt|csv|json|pdf)\b)"
    r"|from\s+(?:your|the|our|this|\[)"
    r"|per\s+(?:your|the|our|\[)"
    r"|as\s+(?:stated|noted|recorded|defined|listed|shown)\s+in\b"
    r"|your\s+(?:document|note|file|record)\b"
    r"|theo\s+"
    r"|dựa\s+(?:trên|vào)\b"
    r"|trong\s+"
    r"|căn\s+cứ\b"
    r")",
    flags=re.IGNORECASE,
)


# shortcut: regex/line-shape detection of bare 3B echoes, remove when >=14B chat model follows synthesis formatting reliably
def _is_raw_document_fragment(
    first_para: str,
    doc_entries: Sequence[tuple[str, str]],
) -> bool:
    if (
        _LEARNED_META_LINE_RE.search(first_para)
        or _MD_HEADING_LINE_RE.search(first_para)
        or _MD_PIPE_ROW_RE.search(first_para)
    ):
        return True
    p_lines = [ln.strip() for ln in first_para.splitlines() if ln.strip()]
    core = " ".join(_CITATION_BRACKET_RE.sub(" ", first_para).split()).strip().rstrip(".!?").strip()
    if not core:
        return True
    doc_body_groups = [_clean_doc_body_lines(body) for _, body in doc_entries]
    doc_lines_low = {
        " ".join(ln.split()).rstrip(".!?:").lower()
        for group in doc_body_groups
        for ln in group
    }
    lead_line = p_lines[0] if p_lines else ""
    lead_core = " ".join(_CITATION_BRACKET_RE.sub(" ", lead_line).split()).strip().rstrip(".!?:").strip().lower()
    if (
        _CITATION_BRACKET_RE.search(first_para)
        and _CONVERSATIONAL_FRAMING_RE.match(lead_line)
        and lead_core not in doc_lines_low
    ):
        return False
    if len(p_lines) >= 2 and any(
        _KV_ITEM_LINE_RE.match(ln) or _EQUATION_LINE_RE.match(ln) or ln.endswith(":")
        for ln in p_lines
    ):
        return True
    eq_m = _EQUATION_LINE_RE.match(core)
    if eq_m:
        lhs = eq_m.group(1).strip()
        if core.lower() in doc_lines_low or ("," not in lhs and len(lhs.split()) <= 3):
            return True
    if _KV_ITEM_LINE_RE.match(core) and core.rstrip(":").lower() in doc_lines_low:
        return True
    low_core = core.lower()
    for group in doc_body_groups:
        kv_pairs = _extract_roster_kv_pairs(group)
        if len(group) >= 2 and kv_pairs:
            for key, val in kv_pairs:
                raw_kv = f"{key}: {val}".lower()
                if raw_kv in low_core:
                    return True
    return False


def _score_text_overlap(query: str, q_tokens: set[str], candidate: str) -> int:
    cand_low = candidate.lower()
    c_tokens = extract_topic_tokens(candidate) | extract_numeric_tokens(candidate)
    score = len(q_tokens & c_tokens)
    if len(cand_low) >= 3 and cand_low in query.lower():
        score += 3
    return score


def _take_within_char_budget(
    clauses: Sequence[str],
    *,
    budget: int = 400,
    sep: str = "; ",
) -> list[str]:
    picked: list[str] = []
    used = 0
    for clause in clauses:
        added = len(clause) if not picked else len(sep) + len(clause)
        if picked and (used + added) > budget:
            break
        picked.append(clause)
        used += added
    return picked


# shortcut: template prose builder for pipe-table/equation/KV chunks, upgrade to structured synthesis when moving off 3B
def _build_natural_part1(
    doc_entries: Sequence[tuple[str, str]],
    *,
    user_question: str = "",
    user_is_vi: bool,
) -> str:
    q_tokens = extract_topic_tokens(user_question) | extract_numeric_tokens(user_question)
    q_low = (user_question or "").lower()
    segments: list[str] = []

    for citation, content in doc_entries[:2]:
        lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
        body_lines = _clean_doc_body_lines(content)

        table_parsed = _extract_pipe_table(body_lines)
        if table_parsed is not None:
            headers, data_rows = table_parsed
            scored_rows = [
                (row, _score_text_overlap(user_question, q_tokens, " ".join(row)))
                for row in data_rows
            ]
            max_sc = max((sc for _, sc in scored_rows), default=0)
            best_rows = [row for row, sc in scored_rows if sc == max_sc] if max_sc > 0 else data_rows
            chosen_rows = data_rows if len(best_rows) == len(data_rows) else best_rows
            row_clauses = _take_within_char_budget(
                [
                    ", ".join(cell_parts)
                    for row in chosen_rows
                    if (
                        cell_parts := [
                            (f"{hdr} là {val}" if user_is_vi else f"{hdr} is {val}")
                            if hdr
                            else val
                            for hdr, val in zip(headers, row, strict=False)
                            if val
                        ]
                    )
                ]
            )
            if row_clauses:
                joined_rows = "; ".join(row_clauses)
                if user_is_vi:
                    segments.append(f"Theo tài liệu {citation}, thông tin ghi nhận gồm {joined_rows}.")
                else:
                    segments.append(f"According to {citation}, the recorded details are {joined_rows}.")
                continue

        eq_lines = [m for ln in body_lines if (m := _EQUATION_LINE_RE.match(ln))]
        non_eq_lines = [ln for ln in body_lines if not _EQUATION_LINE_RE.match(ln)]
        scored_eq = [
            (m, _score_text_overlap(user_question, q_tokens, m.group(0)))
            for m in eq_lines
        ]
        max_eq = max((sc for _, sc in scored_eq), default=0)
        only_intro_non_eq = all(
            ln.endswith(":") or (len(ln.split()) <= 10 and ln[-1] not in ".!?")
            for ln in non_eq_lines
        )
        if eq_lines and (
            not non_eq_lines
            or only_intro_non_eq
            or (max_eq > 0 and not _extract_roster_kv_pairs(non_eq_lines))
        ):
            best_eqs = [m for m, sc in scored_eq if sc == max_eq] if max_eq > 0 else eq_lines
            chosen_eqs = eq_lines if len(best_eqs) == len(eq_lines) else best_eqs
            eq_clauses = _take_within_char_budget(
                [
                    (
                        f"{m.group(1).strip()} bằng {m.group(2).strip().rstrip('. ')}"
                        if user_is_vi
                        else f"{m.group(1).strip()} is equal to {m.group(2).strip().rstrip('. ')}"
                    )
                    for m in chosen_eqs
                ]
            )
            if eq_clauses:
                joined_eq = "; ".join(eq_clauses)
                if user_is_vi:
                    segments.append(f"Theo tài liệu {citation}, {joined_eq}.")
                else:
                    segments.append(f"According to {citation}, {joined_eq}.")
                continue

        kv_pairs = _extract_roster_kv_pairs(body_lines)
        if kv_pairs:
            scored_kv = [
                (
                    (k, v),
                    _score_text_overlap(user_question, q_tokens, k) * 2
                    + _score_text_overlap(user_question, q_tokens, v),
                )
                for k, v in kv_pairs
            ]
            max_kv = max((sc for _, sc in scored_kv), default=0)
            best_kv = [pair for pair, sc in scored_kv if sc == max_kv] if max_kv > 0 else kv_pairs
            chosen_kv = kv_pairs if len(best_kv) == len(kv_pairs) else best_kv
            is_salary = any(w in q_low for w in ("lương", "salary", "payroll"))
            clauses = _take_within_char_budget(
                [
                    (
                        f"mức lương của {k} là {v}"
                        if (user_is_vi and is_salary)
                        else f"{k} là {v}"
                        if user_is_vi
                        else f"the salary of {k} is {v}"
                        if is_salary
                        else f"{k} is {v}"
                    )
                    for k, v in chosen_kv
                ]
            )
            if user_is_vi:
                segments.append(f"Theo tài liệu {citation}, {'; '.join(clauses)}.")
            else:
                segments.append(f"According to {citation}, {'; '.join(clauses)}.")
            continue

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

    cleaned_bodies = ["\n".join(_clean_doc_body_lines(content)) or content for _, content in doc_entries]
    doc_joined = "\n".join(cleaned_bodies)
    # Strip verbatim phrases quoted from the document before checking for English->Vietnamese boilerplate leakage
    p1_for_lang = first_para
    if not user_is_vi and doc_joined:
        for doc_line in doc_joined.splitlines():
            clean_ln = doc_line.strip()
            if len(clean_ln) >= 4:
                p1_for_lang = p1_for_lang.replace(clean_ln, " ")
    starts_with_vi_boilerplate = first_para.lstrip().lower().startswith(("theo tài liệu", "dựa trên"))
    lang_leak = (
        not user_is_vi and (starts_with_vi_boilerplate or is_vietnamese_text(p1_for_lang))
    ) or (user_is_vi and not is_vietnamese_text(first_para) and len(first_para) > 20)
    placeholder_or_live_claim = "[source#" in low_p1 or "as of the last update" in low_p1
    raw_fragment = _is_raw_document_fragment(first_para, doc_entries)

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
    needs_repair = conflict or lang_leak or placeholder_or_live_claim or raw_fragment
    return needs_repair, conflict


_CUTOFFLESS_REF_LEAD_RE = re.compile(
    r"^(?:for\s+reference|lưu\s+ý\s+tham\s+khảo(?:\s*:\s*ngoài\s+thực\s+tế)?|để\s+bạn\s+tham\s+khảo)\s*[,:]\s*",
    flags=re.IGNORECASE,
)
_LEGACY_EN_PRETRAINED_PREFIX_RE = re.compile(
    r"(?P<lead>^|[.!?][ \t]+)"
    r"(?:based\s+on|according\s+to|from)\s+(?:my\s+|our\s+|the\s+)?"
    r"(?:(?:pre-?trained|pretrained)(?:\s+(?:training|general|world|model))*(?:\s+(?:data|knowledge))?|training\s+data)"
    r"(?:"
    r"\s*\(\s*(?:(?:training\s+)?data\s+)?(?:up\s+to|as\s+of|cutoff:?)\s*(?P<c1>[^),:\n]{2,32}?)\s*\)"
    r"|\s+(?:up\s+to|as\s+of|through)\s+(?P<c2>[^,:\n]{2,32}?)"
    r")?"
    r"\s*[,:]\s*",
    flags=re.IGNORECASE | re.MULTILINE,
)
_LEGACY_EN_PRETRAINED_INLINE_RE = re.compile(
    r"[ \t]+(?:based\s+on|according\s+to|from)\s+(?:my\s+|our\s+|the\s+)?"
    r"(?:(?:pre-?trained|pretrained)(?:\s+(?:training|general|world|model))*(?:\s+(?:data|knowledge))?|training\s+data)"
    r"(?:"
    r"\s*\(\s*(?:(?:training\s+)?data\s+)?(?:up\s+to|as\s+of|cutoff:?)\s*(?P<c1>[^),:\n]{2,32}?)\s*\)"
    r"|\s+(?:up\s+to|as\s+of|through)\s+(?P<c2>[^.!?,:\n]{2,32})"
    r")?",
    flags=re.IGNORECASE,
)
_LEGACY_VI_PRETRAINED_PREFIX_RE = re.compile(
    r"(?P<lead>^|[.!?][ \t]+)"
    r"(?:theo|dựa\s+(?:trên|vào))\s+"
    r"(?:dữ\s+liệu|kiến\s+thức(?:\s+phổ\s+thông)?)\s+"
    r"(?:tiền\s+)?huấn\s+luyện"
    r"(?:\s+(?:sẵn|mô\s+hình|của\s+mô\s+hình|chung))*"
    r"(?:"
    r"\s*\(\s*(?:tính\s+)?(?:đến|tới)\s+(?P<c1>[^),:\n]{2,32}?)\s*\)"
    r"|\s+(?:tính\s+)?(?:đến|tới)\s+(?P<c2>[^,:\n]{2,32}?)"
    r")?"
    r"\s*[,:]\s*",
    flags=re.IGNORECASE | re.MULTILINE,
)
_LEGACY_VI_PRETRAINED_INLINE_RE = re.compile(
    r"[ \t]+(?:theo|dựa\s+(?:trên|vào))\s+"
    r"(?:dữ\s+liệu|kiến\s+thức(?:\s+phổ\s+thông)?)\s+"
    r"(?:tiền\s+)?huấn\s+luyện"
    r"(?:\s+(?:sẵn|mô\s+hình|của\s+mô\s+hình|chung))*"
    r"(?:"
    r"\s*\(\s*(?:tính\s+)?(?:đến|tới)\s+(?P<c1>[^),:\n]{2,32}?)\s*\)"
    r"|\s+(?:tính\s+)?(?:đến|tới)\s+(?P<c2>[^.!?,:\n]{2,32})"
    r")?",
    flags=re.IGNORECASE,
)


def _lowercase_clause_lead(text: str) -> str:
    if len(text) > 1 and text[0].isupper() and text[1].islower():
        return text[0].lower() + text[1:]
    return text


def _polish_single_reference_paragraph(
    para: str,
    *,
    user_is_vi: bool,
    knowledge_cutoff: str,
    for_no_doc: bool,
) -> str:
    if user_is_vi:
        head = "Để bạn tham khảo" if for_no_doc else "Lưu ý tham khảo: ngoài thực tế"

        def _vi_prefix(m: re.Match[str]) -> str:
            cutoff = (m.group("c1") or m.group("c2") or "").strip()
            lead = m.group("lead")
            if cutoff:
                return f"{lead}{head} (tính đến {cutoff}), "
            if knowledge_cutoff in para[m.end() :]:
                return f"{lead}{head}, "
            return f"{lead}{head} (tính đến {knowledge_cutoff}), "

        polished = _LEGACY_VI_PRETRAINED_PREFIX_RE.sub(_vi_prefix, para)
        if for_no_doc:
            polished = re.sub(
                r"^lưu\s+ý\s+tham\s+khảo\s*:\s*ngoài\s+thực\s+tế\b",
                "Để bạn tham khảo",
                polished,
                flags=re.IGNORECASE | re.MULTILINE,
            )

        def _vi_inline(m: re.Match[str]) -> str:
            cutoff = (m.group("c1") or m.group("c2") or "").strip()
            if cutoff:
                return f" (tính đến {cutoff})"
            return "" if knowledge_cutoff in polished else f" (tính đến {knowledge_cutoff})"

        return _LEGACY_VI_PRETRAINED_INLINE_RE.sub(_vi_inline, polished)

    def _en_prefix(m: re.Match[str]) -> str:
        cutoff = (m.group("c1") or m.group("c2") or "").strip()
        lead = m.group("lead")
        if cutoff:
            return f"{lead}For reference (as of {cutoff}), "
        if knowledge_cutoff in para[m.end() :]:
            return f"{lead}For reference, "
        return f"{lead}For reference (as of {knowledge_cutoff}), "

    polished = _LEGACY_EN_PRETRAINED_PREFIX_RE.sub(_en_prefix, para)

    def _en_inline(m: re.Match[str]) -> str:
        cutoff = (m.group("c1") or m.group("c2") or "").strip()
        if cutoff:
            return f" (as of {cutoff})"
        return "" if knowledge_cutoff in polished else f" (as of {knowledge_cutoff})"

    return _LEGACY_EN_PRETRAINED_INLINE_RE.sub(_en_inline, polished)


# shortcut: regex rewrite of legacy EN/VI training-data phrasing, remove once legacy prompts and small-model priors age out
def _polish_reference_note_tone(
    text: str,
    *,
    user_is_vi: bool,
    knowledge_cutoff: str = DEFAULT_KNOWLEDGE_CUTOFF,
    for_no_doc: bool = False,
) -> str:
    if not text:
        return text
    paras = re.split(r"\n[ \t]*\n", text.strip())
    return "\n\n".join(
        _polish_single_reference_paragraph(
            p.strip(),
            user_is_vi=user_is_vi,
            knowledge_cutoff=knowledge_cutoff,
            for_no_doc=for_no_doc,
        )
        for p in paras
        if p.strip()
    )


async def _generate_reference_note(
    chat_client: Any,
    user_question: str,
    *,
    user_is_vi: bool,
    knowledge_cutoff: str = DEFAULT_KNOWLEDGE_CUTOFF,
    for_no_doc: bool = False,
) -> str:
    if user_is_vi:
        vi_head = "Để bạn tham khảo" if for_no_doc else "Lưu ý tham khảo: ngoài thực tế"
        prefix = f"{vi_head} (tính đến {knowledge_cutoff}), "
        instructions = (
            "Trả lời ngắn gọn, tự nhiên như trợ lý cá nhân trong đúng 1 câu tiếng Việt (tuyệt đối không dùng tiếng Anh), "
            f"bắt đầu bằng '{prefix}' "
            "để chia sẻ thông tin thực tế phổ thông."
        )
    else:
        prefix = f"For reference (as of {knowledge_cutoff}), "
        instructions = (
            "Answer concisely and naturally like a helpful personal assistant in ONE sentence in English only (zero Vietnamese words), "
            f"starting with 'For reference (as of {knowledge_cutoff}), ' "
            "using standard real-world reference knowledge."
        )
    try:
        helper = chat_client.as_agent(name="ReferenceNoteHelper", instructions=instructions)
        resp = await helper.run(user_question)
        note = " ".join(strip_reasoning_thoughts(resp.text or "").split()).strip()
        if note:
            if not user_is_vi and is_vietnamese_text(note):
                note = ""
            else:
                note = _polish_reference_note_tone(
                    note,
                    user_is_vi=user_is_vi,
                    knowledge_cutoff=knowledge_cutoff,
                    for_no_doc=for_no_doc,
                )
                if knowledge_cutoff not in note:
                    trimmed = _CUTOFFLESS_REF_LEAD_RE.sub("", note).strip() or note
                    note = f"{prefix}{_lowercase_clause_lead(trimmed)}"
            if note:
                return note
    except Exception:  # noqa: BLE001
        pass
    if for_no_doc:
        return (
            f"{prefix}hiện chưa có thông tin chi tiết hơn ngoài phạm vi kiến thức tham khảo chung."
            if user_is_vi
            else f"{prefix}no further details are available beyond general reference knowledge."
        )
    return (
        f"{prefix}giá trị phổ thông khác với quy ước riêng trong tài liệu trên."
        if user_is_vi
        else f"{prefix}standard real-world values differ from the custom value defined in the document above."
    )


def _attach_citation_inline(sentence: str, citation: str) -> str:
    clean_cit = citation.strip()
    if not clean_cit or clean_cit in sentence:
        return sentence
    trimmed = sentence.rstrip()
    if not trimmed:
        return clean_cit
    if trimmed[-1] in ".!?":
        return f"{trimmed[:-1].rstrip()} {clean_cit}{trimmed[-1]}"
    return f"{trimmed} {clean_cit}."


def _normalize_grounded_markup_and_citations(
    text: str,
    doc_entries: Sequence[tuple[str, str]],
) -> str:
    if not text:
        return ""

    def _resolve_source_tag(match: re.Match[str]) -> str:
        rest = match.group(1).strip()
        if "#" in rest:
            return f"[{rest}]"
        low_rest = rest.lower()
        for cit_bracket, _ in doc_entries:
            cid = cit_bracket.strip("[]")
            src, _, sec = cid.partition("#")
            if low_rest in (src.lower(), sec.lower()):
                return cit_bracket
        if doc_entries:
            return doc_entries[0][0]
        return f"[{rest}]" if "." in rest else ""

    cleaned = SOURCE_PREFIX_CITATION_RE.sub(_resolve_source_tag, text)
    return strip_internal_markup(cleaned)


def _reattach_orphan_citations(paras: list[str]) -> list[str]:
    if not paras:
        return []
    out = list(paras)
    p0_lines = [ln.strip() for ln in out[0].splitlines() if ln.strip()]
    if len(p0_lines) >= 2 and _ONLY_CITATIONS_LINE_RE.match(p0_lines[-1]):
        cits = _CITATION_BRACKET_RE.findall(p0_lines[-1])
        merged = "\n".join(p0_lines[:-1])
        for cit in cits:
            merged = _attach_citation_inline(merged, cit)
        out[0] = merged

    while len(out) > 1:
        second = out[1].strip()
        if _ONLY_CITATIONS_LINE_RE.match(second):
            for cit in _CITATION_BRACKET_RE.findall(second):
                out[0] = _attach_citation_inline(out[0], cit)
            out.pop(1)
            continue
        sec_lines = [ln.strip() for ln in second.splitlines() if ln.strip()]
        if len(sec_lines) >= 2 and _ONLY_CITATIONS_LINE_RE.match(sec_lines[0]):
            for cit in _CITATION_BRACKET_RE.findall(sec_lines[0]):
                out[0] = _attach_citation_inline(out[0], cit)
            out[1] = "\n".join(sec_lines[1:]).strip()
            break
        break
    return out


async def verify_and_repair_grounded_reply(
    raw_reply: str,
    *,
    user_question: str,
    doc_entries: Sequence[tuple[str, str]],
    chat_client: Any,
    force_part1_repair: bool = False,
    knowledge_cutoff: str = DEFAULT_KNOWLEDGE_CUTOFF,
) -> str:
    clean_reply = strip_reasoning_thoughts(raw_reply or "")
    if not doc_entries:
        return strip_internal_markup(clean_reply)

    clean_reply = _normalize_grounded_markup_and_citations(clean_reply, doc_entries)
    internal_ctx = is_internal_document_context(user_question, doc_entries)
    user_is_vi = is_vietnamese_text(user_question)
    raw_paras = [p.strip() for p in re.split(r"\n\s*\n", clean_reply.strip()) if p.strip()]
    paras = _reattach_orphan_citations(raw_paras)
    first_para = paras[0] if paras else ""
    rest_paras = "\n\n".join(paras[1:]) if len(paras) > 1 else ""

    if rest_paras and (
        _NO_ACCESS_PART2_RE.search(rest_paras)
        or (
            internal_ctx
            and (
                knowledge_cutoff in rest_paras
                or bool(_REFERENCE_NOTE_MARKER_RE.search(rest_paras))
                or "huấn luyện" in rest_paras.lower()
            )
        )
    ):
        rest_paras = ""

    p1_bad, conflict_detected = _needs_part1_repair(
        first_para,
        user_question,
        doc_entries,
        user_is_vi=user_is_vi,
    )
    if force_part1_repair:
        p1_bad = True
    if internal_ctx:
        conflict_detected = False

    rest_lang_bad = bool(
        rest_paras
        and (
            (not user_is_vi and is_vietnamese_text(rest_paras))
            or (user_is_vi and not is_vietnamese_text(rest_paras))
        )
    )

    if not p1_bad and first_para and not _CITATION_BRACKET_RE.search(first_para):
        first_para = _attach_citation_inline(first_para, doc_entries[0][0])

    if not p1_bad and not rest_lang_bad:
        if rest_paras and not internal_ctx:
            rest_paras = _polish_reference_note_tone(
                rest_paras,
                user_is_vi=user_is_vi,
                knowledge_cutoff=knowledge_cutoff,
            )
        return f"{first_para}\n\n{rest_paras}" if rest_paras else first_para

    part1 = (
        _build_natural_part1(
            doc_entries,
            user_question=user_question,
            user_is_vi=user_is_vi,
        )
        if p1_bad
        else first_para
    )

    if internal_ctx:
        return part1

    if rest_paras and not rest_lang_bad:
        part2 = _polish_reference_note_tone(
            rest_paras,
            user_is_vi=user_is_vi,
            knowledge_cutoff=knowledge_cutoff,
        )
        if knowledge_cutoff not in part2 and not _REFERENCE_NOTE_MARKER_RE.search(part2):
            prefix = (
                f"Lưu ý tham khảo: ngoài thực tế (tính đến {knowledge_cutoff}), "
                if user_is_vi
                else f"For reference (as of {knowledge_cutoff}), "
            )
            part2 = f"{prefix}{_lowercase_clause_lead(part2)}"
        return f"{part1}\n\n{part2}"

    if conflict_detected or rest_lang_bad:
        part2 = await _generate_reference_note(
            chat_client,
            user_question,
            user_is_vi=user_is_vi,
            knowledge_cutoff=knowledge_cutoff,
        )
        if _NO_ACCESS_PART2_RE.search(part2):
            return part1
        return f"{part1}\n\n{part2}"

    return part1


def _is_kb_tool_blob(blob: str) -> bool:
    return (
        "<user_document" in blob
        or "No matching document found in the current user's authorized Knowledge Base" in blob
        or "0 internal Knowledge Base matches" in blob
    )


def _mask_stale_history_for_call(
    prior_msgs: Sequence[Message],
    *,
    current_question_topics: set[str],
    has_tools: bool = True,
) -> list[Message]:
    """Call-locally mask pre-KB-update RAG tool payloads and stale factual assistant replies."""
    sanitized: list[Message] = []
    last_user_topics: set[str] = set()
    saw_stale_kb_tool_in_turn = False

    for msg in prior_msgs:
        if msg.role == "user":
            last_user_topics = extract_topic_tokens(_extract_clean_user_question(msg.text or ""))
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
                stale_tool_note = (
                    "[Superseded search_personal_knowledge result: Knowledge Base was "
                    "updated after this turn. Call search_personal_knowledge for current data.]"
                    if has_tools
                    else "[Superseded Knowledge Base result: Knowledge Base was updated "
                    "after this turn. Do not reuse superseded data.]"
                )
                new_contents = [
                    Content.from_function_result(
                        call_id=getattr(c, "call_id", "") or "stale_kb",
                        result=stale_tool_note,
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
            has_rag_markers = bool(_CITATION_BRACKET_RE.search(txt) or _REFERENCE_NOTE_MARKER_RE.search(txt))
            same_topic = bool(current_question_topics and (last_user_topics & current_question_topics))
            if saw_stale_kb_tool_in_turn or has_rag_markers or same_topic:
                stale_assistant_note = (
                    "[Outdated answer from before Knowledge Base update — "
                    "call search_personal_knowledge for current data.]"
                    if has_tools
                    else "[Outdated answer from before Knowledge Base update — "
                    "do not reuse earlier factual answers.]"
                )
                sanitized.append(
                    Message(
                        role="assistant",
                        contents=[Content.from_text(stale_assistant_note)],
                    )
                )
                continue

        sanitized.append(msg)
    return sanitized


def _record_hit_citations(
    citations_sink: list[CitationDTO] | None,
    hits: Sequence[SearchHit],
) -> None:
    if citations_sink is None:
        return
    existing = {(c.source, c.chunk_id) for c in citations_sink}
    for hit in hits:
        key = (hit.source, hit.citation_id)
        if key not in existing:
            existing.add(key)
            citations_sink.append(CitationDTO(source=hit.source, chunk_id=hit.citation_id))


def _record_doc_entry_citations(
    citations_sink: list[CitationDTO] | None,
    doc_entries: Sequence[tuple[str, str]],
) -> None:
    if citations_sink is None:
        return
    existing = {(c.source, c.chunk_id) for c in citations_sink}
    for cit_bracket, _ in doc_entries:
        cid = cit_bracket.strip("[]")
        if not cid:
            continue
        src = cid.split("#", 1)[0]
        if (src, cid) not in existing:
            existing.add((src, cid))
            citations_sink.append(CitationDTO(source=src, chunk_id=cid))


# shortcut: in-instance state bridge from ExecutorAgent to ReviewerAgent per root question, replace if workflow context carries typed artifacts
@dataclass(slots=True)
class _WorkflowTurnState:
    question: str = ""
    docs: list[tuple[str, str]] = field(default_factory=list)
    web_blobs: list[str] = field(default_factory=list)
    searched_kb: bool = False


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
        knowledge_cutoff: str | None = None,
    ) -> None:
        self.chat_client = chat_client
        self.kb_changed = kb_changed
        self.retriever = retriever
        self.user = user
        self.citations_sink = citations_sink
        self.settings = settings
        self.risk_gate = risk_gate
        self.knowledge_cutoff = (
            knowledge_cutoff
            if knowledge_cutoff is not None
            else (
                settings.model_knowledge_cutoff
                if settings is not None
                else DEFAULT_KNOWLEDGE_CUTOFF
            )
        )
        self._workflow_state = _WorkflowTurnState()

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
        _record_hit_citations(self.citations_sink, relevant)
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
        has_tools = bool((context.options or {}).get("tools"))
        raw_last_user_q = _extract_clean_user_question(msgs[last_user_idx].text or "")
        prior_real_user_q = next(
            (
                q
                for idx in reversed(user_indices[:-1])
                if (q := _extract_clean_user_question(msgs[idx].text or ""))
                and not q.startswith(("[Hệ thống:", "[Kế hoạch thực thi đã duyệt"))
            ),
            "",
        )
        user_question = (
            prior_real_user_q
            if raw_last_user_q.startswith(("[Kế hoạch thực thi đã duyệt", "[Hệ thống:"))
            and prior_real_user_q
            else raw_last_user_q
        )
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
        turn_tool_blobs: list[str] = []
        for m in current_turn_tail:
            if m.role == "tool":
                turn_tool_blobs.append(_extract_message_blob(m))
            elif m.role == "user":
                raw_u = _extract_message_blob(m)
                if "[User Question]\n" in raw_u:
                    turn_tool_blobs.append(raw_u.rsplit("[User Question]\n", 1)[0])
                elif "<user_document" in raw_u or "<untrusted_web_source" in raw_u:
                    turn_tool_blobs.append(raw_u)

        current_turn_docs = extract_user_documents_from_messages(current_turn_tail)
        current_turn_searched_kb = bool(current_turn_docs) or any(
            _is_kb_tool_blob(blob) for blob in turn_tool_blobs
        )
        current_turn_web_blobs = [
            blob for blob in turn_tool_blobs if "<untrusted_web_source" in blob
        ]
        current_turn_searched_web = bool(current_turn_web_blobs)
        sys_instructions_blob = str((context.options or {}).get("instructions", "")) + " " + " ".join(
            (m.text or "") for m in msgs if m.role == "system"
        )
        is_reviewer_node = "ReviewerAgent" in sys_instructions_blob
        if self._workflow_state.question != user_question or (
            not is_reviewer_node and len(current_turn_tail) == 1
        ):
            self._workflow_state = _WorkflowTurnState(question=user_question)
        if current_turn_searched_kb:
            self._workflow_state.searched_kb = True
        elif is_reviewer_node and self._workflow_state.searched_kb:
            current_turn_searched_kb = True
        if current_turn_docs:
            self._workflow_state.docs = list(current_turn_docs)
        elif is_reviewer_node and self._workflow_state.docs:
            current_turn_docs = list(self._workflow_state.docs)
            current_turn_searched_kb = True
        if current_turn_docs:
            _record_doc_entry_citations(self.citations_sink, current_turn_docs)
        if current_turn_web_blobs:
            self._workflow_state.web_blobs = list(current_turn_web_blobs)
        elif is_reviewer_node and self._workflow_state.web_blobs:
            current_turn_web_blobs = list(self._workflow_state.web_blobs)
            current_turn_searched_web = True
        current_turn_attempted_web = current_turn_searched_web or any(
            "No matching HTTPS Web Source results" in blob
            or "External source" in blob
            or "Web search is disabled" in blob
            for blob in turn_tool_blobs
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
                q[:200]
                for m in prior_msgs
                if m.role == "user" and (q := _extract_clean_user_question(m.text or ""))
            ][-3:]
            context_bridge: list[Message] = []
            if has_stale_kb:
                context_bridge.append(
                    Message(
                        role="system",
                        contents=[
                            "[KNOWLEDGE BASE UPDATED]: Earlier factual answers before the latest "
                            "Knowledge Base update were superseded; rely strictly on current tool output."
                        ],
                    )
                )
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
                has_tools=has_tools,
            )
            extra_sys: list[Message] = []
            if has_stale_kb:
                stale_guidance = (
                    "call search_personal_knowledge to fetch current data."
                    if has_tools
                    else "rely strictly on current retrieved context."
                )
                extra_sys.append(
                    Message(
                        role="system",
                        contents=[
                            "[KNOWLEDGE BASE UPDATED]: Documents in the user's Knowledge Base were "
                            "added, modified, or removed after earlier turns in this session. "
                            f"Never reuse earlier factual/document answers; {stale_guidance}"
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
            hollow = is_hollow_tool_promise(raw_txt, knowledge_cutoff=self.knowledge_cutoff)
            user_is_vi = is_vietnamese_text(user_question)
            internal_only = is_internal_only_query(user_question)
            vi_lang_mismatch = bool(
                user_is_vi and len(raw_txt.strip()) > 25 and not is_vietnamese_text(raw_txt)
            )

            if current_turn_searched_web:
                if hollow or vi_lang_mismatch:
                    return await _synthesize_from_web_blob(
                        self.chat_client,
                        user_question,
                        current_turn_web_blobs[-1],
                    )
                return raw_txt

            if internal_only:
                if hollow or vi_lang_mismatch:
                    return (
                        "Không tìm thấy tài liệu hoặc bạn không có quyền truy cập dữ liệu nội bộ này trong Knowledge Base."
                        if user_is_vi
                        else "No matching or authorized internal document was found in the Knowledge Base."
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

            en_lang_mismatch = bool(
                not user_is_vi and current_turn_searched_kb and is_vietnamese_text(raw_txt)
            )
            if (hollow or vi_lang_mismatch or en_lang_mismatch) and self.chat_client is not None:
                return await _generate_tier3_no_doc_answer(
                    self.chat_client,
                    user_question,
                    knowledge_cutoff=self.knowledge_cutoff,
                )
            return _polish_reference_note_tone(
                raw_txt,
                user_is_vi=user_is_vi,
                knowledge_cutoff=self.knowledge_cutoff,
                for_no_doc=True,
            )

        can_fallback = bool(
            not current_turn_docs
            and not current_turn_searched_kb
            and has_stale_kb
            and self.retriever is not None
            and self.user is not None
        )
        has_grounded_sources = bool(
            current_turn_docs
            or earlier_docs
            or current_turn_searched_kb
            or current_turn_searched_web
        )
        should_guard_stream = bool(
            has_grounded_sources
            or can_fallback
            or (has_stale_kb and not current_turn_searched_web)
        )

        async def _finalize_grounded_response(resp: ChatResponse) -> ChatResponse:
            if _has_function_call(resp):
                return _strip_text_from_function_call_response(resp)
            raw_txt = resp.text or ""
            clean_txt = strip_reasoning_thoughts(raw_txt)
            if "<think" in raw_txt.lower() and not clean_txt.strip():
                fixed = truncated_reasoning_fallback(
                    is_vietnamese=is_vietnamese_text(user_question)
                )
                return ChatResponse(
                    messages=[Message(role="assistant", contents=[Content.from_text(fixed)])]
                )
            active_docs = _resolve_active_docs(clean_txt)
            used_fallback = False
            if not active_docs and can_fallback:
                active_docs = await self._fallback_retrieve_after_kb_update(user_question)
                used_fallback = bool(active_docs)
            if active_docs:
                fixed = await verify_and_repair_grounded_reply(
                    clean_txt,
                    user_question=user_question,
                    doc_entries=active_docs,
                    chat_client=self.chat_client,
                    force_part1_repair=used_fallback,
                    knowledge_cutoff=self.knowledge_cutoff,
                )
            else:
                fixed = strip_internal_markup(await _resolve_no_doc_fallback(clean_txt))
            if not fixed.strip():
                fixed = truncated_reasoning_fallback(
                    is_vietnamese=is_vietnamese_text(user_question)
                )
            if fixed == raw_txt:
                return resp
            return ChatResponse(
                messages=[Message(role="assistant", contents=[Content.from_text(fixed)])]
            )

        if should_guard_stream and context.stream:
            context.stream_buffer_updates = True
            context.stream_result_to_updates = lambda r: [
                ChatResponseUpdate(role=m.role or "assistant", contents=list(m.contents or []))
                for m in (r.messages or [])
            ]
            context.stream_result_transforms.append(_finalize_grounded_response)
            await call_next()
            return

        if context.stream:
            attach_reasoning_stream_filter(context)
            await call_next()
            return

        await call_next()
        if isinstance(context.result, ChatResponse):
            context.result = await _finalize_grounded_response(context.result)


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
    """4-Slot Pluggable RAG Pipeline (Chunker -> QueryPlanner -> Pre-LLM Hybrid Retriever -> Reranker)."""

    def __init__(self, ingestor: KnowledgeIngestor, *, chat_client: Any = None) -> None:
        self.ingestor = ingestor
        self.db_path = ingestor.db_path
        self.settings = ingestor.settings
        self.chat_client = chat_client

    async def _finalize_hits(
        self,
        query_text: str,
        raw_ranked: Sequence[tuple[str, str, str, str, float]],
        allowed_map: dict[str, str],
        safe_k: int,
    ) -> list[SearchHit]:
        if not raw_ranked:
            return []
        cids = [item[0] for item in raw_ranked]

        def _load_parents() -> dict[str, tuple[str, str]]:
            placeholders = ",".join("?" for _ in cids)
            try:
                with connect_db(self.db_path) as conn:
                    rows = conn.execute(
                        f"SELECT chunk_id, parent_id, parent_content FROM knowledge_chunks "  # noqa: S608
                        f"WHERE chunk_id IN ({placeholders})",
                        tuple(cids),
                    ).fetchall()
                    return {
                        str(r["chunk_id"]): (
                            str(r["parent_id"] or ""),
                            str(r["parent_content"] or ""),
                        )
                        for r in rows
                    }
            except sqlite3.OperationalError:
                return {}

        parent_lookup = await run_db(_load_parents)
        candidates = [
            RankedCandidate(
                chunk_id=cid,
                doc_id=doc_id,
                source=allowed_map[doc_id],
                section=section,
                child_content=child_txt,
                parent_id=parent_lookup.get(cid, ("", ""))[0],
                parent_content=parent_lookup.get(cid, ("", ""))[1],
                base_score=base_score,
            )
            for cid, doc_id, section, child_txt, base_score in raw_ranked
            if doc_id in allowed_map
        ]
        reranked = await rerank_candidates(
            query_text,
            candidates,
            top_k=safe_k,
            mode=self.settings.rag_reranker_mode,
            reranker_url=self.settings.rag_reranker_url,
            reranker_model=self.settings.rag_reranker_model,
            extract_topics_fn=extract_topic_tokens,
            extract_nums_fn=extract_numeric_tokens,
            stopwords=_TOPIC_STOPWORDS,
            transport=self.settings._rerank_transport,
        )
        return [
            SearchHit(
                chunk_id=cand.chunk_id,
                doc_id=cand.doc_id,
                source=cand.source,
                section=cand.section,
                content=cand.resolved_content,
                score=final_score,
            )
            for cand, final_score in reranked
        ]

    async def search(
        self,
        query: str,
        user: Principal,
        top_k: int = 4,
        *,
        skip_vector_on_empty_fts: bool = False,
        chat_client: Any = None,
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

        # Slot 2: QueryPlanner ('direct' 0ms on CPU; 'llm_multi_query' on GPU)
        planned_queries = await plan_search_queries(
            clean_query,
            mode=self.settings.rag_query_planner,
            chat_client=chat_client or self.chat_client,
        )
        if not planned_queries:
            return []

        allowed_list = sorted(allowed_map.keys())
        candidate_limit = max(safe_k * 4, 12)

        # Slot 3a: SQLite FTS5 exact/prefix keyword match restricted to allowed_docs
        fts_exprs = [expr for q in planned_queries if (expr := build_safe_fts_query(q))]

        def _fts_search() -> list[list[tuple[str, str, str, str]]]:
            if not fts_exprs:
                return []
            placeholders = ",".join("?" for _ in allowed_list)
            grouped: list[list[tuple[str, str, str, str]]] = []
            with connect_db(self.db_path) as conn:
                for expr in fts_exprs:
                    rows = conn.execute(
                        f"""
                        SELECT c.chunk_id, c.doc_id, c.section, c.content
                        FROM knowledge_chunks_fts AS f
                        JOIN knowledge_chunks AS c ON c.id = f.rowid
                        WHERE c.doc_id IN ({placeholders}) AND knowledge_chunks_fts MATCH ?
                        ORDER BY bm25(knowledge_chunks_fts)
                        LIMIT ?
                        """,  # noqa: S608
                        (*allowed_list, expr, candidate_limit),
                    ).fetchall()
                    grouped.append(
                        [
                            (str(r["chunk_id"]), str(r["doc_id"]), str(r["section"]), str(r["content"]))
                            for r in rows
                        ]
                    )
            return grouped

        fts_lists = await run_db(_fts_search)
        primary_fts = fts_lists[0] if fts_lists else []
        q_topics = extract_topic_tokens(clean_query)
        q_nums = extract_numeric_tokens(clean_query)

        def _hit_overlap(doc_id: str, section: str, content: str) -> tuple[int, bool]:
            src = allowed_map.get(doc_id, "")
            d_topics = extract_topic_tokens(f"{src} {section} {content}")
            matched_topics = q_topics & d_topics
            has_strong_code = bool(
                any(len(t) >= 7 for t in matched_topics)
                or (
                    bool(q_nums)
                    and any(len(n) >= 3 for n in (q_nums & extract_numeric_tokens(content)))
                )
            )
            return len(matched_topics), has_strong_code

        # Fast-Path 1: when single-query SQLite FTS5 already found strong lexical/entity matches (< 1 ms),
        # filter out weaker noise hits, skip calling bge-m3 over HTTP, and pass straight to Parent-Child + Reranker!
        if len(planned_queries) == 1 and primary_fts:
            scored_fts = [
                (item, *_hit_overlap(item[1], item[2], item[3]))
                for item in primary_fts
            ]
            max_ov = max((ov for _, ov, _ in scored_fts), default=0)
            any_strong_code = any(sc for _, _, sc in scored_fts)
            filtered_fts = primary_fts
            if max_ov >= 2:
                min_keep = max(2, (max_ov + 1) // 2)
                filtered_fts = [item for item, ov, sc in scored_fts if ov >= min_keep or sc]
            elif max_ov == 1:
                filtered_fts = [item for item, ov, sc in scored_fts if ov >= 1 or sc]

            if max_ov >= 2 or any_strong_code or (max_ov == 1 and len(q_topics) <= 2):
                raw_fast = [
                    (cid, doc_id, section, content, 1.0 / (RRF_K + rank))
                    for rank, (cid, doc_id, section, content) in enumerate(filtered_fts, start=1)
                    if doc_id in allowed_map
                ]
                return await self._finalize_hits(clean_query, raw_fast, allowed_map, safe_k)

        # Fast-Path 2: external real-time queries (e.g. 'What is the weather today?') with 0 FTS5
        # matches skip bge-m3 vector HTTP call when web search is enabled to avoid evicting ai-agent-llm from RAM.
        if not any(fts_lists) and skip_vector_on_empty_fts:
            return []

        # Slot 3b: ChromaDB cosine vector search (batched across planned_queries, skipped in 0ms when circuit open)
        vector_lists: list[list[tuple[str, str, str, str]]] = []
        embed_query_fn = getattr(self.ingestor, "embed_query_vectors", self.ingestor._embed_fn)
        try:
            q_vecs = await embed_query_fn(planned_queries)
        except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
            logger.warning("Embedding endpoint unavailable during search, using FTS5 only: %s", exc)
            q_vecs = []

        if q_vecs:
            def _vector_search() -> list[list[tuple[str, str, str, str]]]:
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
                    query_embeddings=q_vecs,
                    n_results=min(max(candidate_limit, 4), total),
                    where=where_filter,
                    include=["documents", "metadatas", "distances"],
                )
                all_ids = res.get("ids") or []
                all_docs = res.get("documents") or []
                all_metas = res.get("metadatas") or []
                all_dists = res.get("distances") or []
                grouped_vec: list[list[tuple[str, str, str, str]]] = []
                for ids, docs, metas, dists in zip(all_ids, all_docs, all_metas, all_dists, strict=False):
                    single_out: list[tuple[str, str, str, str]] = []
                    for cid, content, meta, dist in zip(ids, docs, metas, dists, strict=False):
                        if dist is not None and float(dist) > MAX_COSINE_DISTANCE:
                            continue
                        meta_dict = meta if isinstance(meta, dict) else {}
                        doc_id = str(meta_dict.get("doc_id", ""))
                        section = str(meta_dict.get("section", "section"))
                        if doc_id in allowed_map and content:
                            single_out.append((str(cid), doc_id, section, str(content)))
                    grouped_vec.append(single_out)
                return grouped_vec

            try:
                vector_lists = await run_db(_vector_search)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Vector collection '%s' query unavailable during search, using FTS5 only: %s",
                    getattr(self.ingestor, "collection_name", "knowledge_base"),
                    exc,
                )
                vector_lists = []

        # Reciprocal Rank Fusion + Defense-in-depth ACL verification -> Slot 4 (Parent-Child Dedup + Reranker)
        scores: dict[str, float] = {}
        payloads: dict[str, tuple[str, str, str]] = {}

        for ranked_list in (*vector_lists, *fts_lists):
            for rank, (cid, doc_id, section, content) in enumerate(ranked_list, start=1):
                if doc_id not in allowed_map:
                    continue
                scores[cid] = scores.get(cid, 0.0) + (1.0 / (RRF_K + rank))
                payloads[cid] = (doc_id, section, content)

        ranked_ids = sorted(scores.keys(), key=lambda k: scores[k], reverse=True)
        if ranked_ids and q_topics:
            top_score = scores[ranked_ids[0]]
            top_ov, _ = _hit_overlap(*payloads[ranked_ids[0]])
            if top_ov >= 2:
                min_rrf_ov = max(2, (top_ov + 1) // 2)
                ranked_ids = [
                    cid
                    for cid in ranked_ids
                    if _hit_overlap(*payloads[cid])[0] >= min_rrf_ov
                ]
            elif top_ov == 1:
                ranked_ids = [
                    cid
                    for cid in ranked_ids
                    if _hit_overlap(*payloads[cid])[0] >= 1 or scores[cid] >= (top_score * 0.85)
                ]
        raw_rrf = [
            (cid, payloads[cid][0], payloads[cid][1], payloads[cid][2], scores[cid])
            for cid in ranked_ids[:candidate_limit]
        ]
        return await self._finalize_hits(clean_query, raw_rrf, allowed_map, safe_k)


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
    *,
    settings: Settings | None = None,
    risk_gate: Any | None = None,
    user_question_hint: str = "",
) -> list[Any]:
    @tool(
        description=(
            "Search the user's authorized Knowledge Base (documents & notes). "
            "Call first for factual, numeric, policy, or document questions."
        )
    )
    async def search_personal_knowledge(
        query: Annotated[
            str,
            Field(description="Search keywords or question"),
        ],
        top_k: Annotated[
            int,
            Field(description="Max excerpts (1-8)"),
        ] = 4,
    ) -> str:
        combined_q = f"{user_question_hint} {query}".strip()
        web_policy = (
            await get_runtime_web_policy(settings.data_dir / "ai_agent.db", settings)
            if settings is not None
            else None
        )
        skip_vec = bool(
            web_policy is not None
            and web_policy.enable_web_search
            and is_external_realtime_query(combined_q)
        )
        hits = await retriever.search(
            query,
            user,
            top_k=max(1, min(top_k, 8)),
            skip_vector_on_empty_fts=skip_vec,
        )
        cutoff_tag = (
            settings.model_knowledge_cutoff
            if settings is not None
            else DEFAULT_KNOWLEDGE_CUTOFF
        )
        if not hits:
            query_is_vi = is_vietnamese_text(combined_q)
            internal_only = is_internal_only_query(combined_q)

            # Direct 0ms Python chaining to Web Source when KB has 0 hits and query has real external topics
            target_q = (user_question_hint or query).strip()
            has_lookup_topics = bool(extract_topic_tokens(query)) and _is_lookup_candidate(target_q)
            if not internal_only and has_lookup_topics and settings is not None and web_policy is not None:
                taint_ok = risk_gate is None or risk_gate.can_auto_fallback_web()
                if web_policy.enable_web_search and taint_ok:
                    web_tool = build_web_and_learning_tools(
                        user,
                        settings,
                        web_transport=settings._web_transport,
                        dns_resolver=settings._dns_resolver,
                    )[0]
                    try:
                        web_blob = (
                            await risk_gate.execute_fallback_web_search(web_tool, target_q)
                            if risk_gate is not None
                            else str(await web_tool.invoke(arguments={"query": target_q, "max_results": 4}))
                        )
                        if "<untrusted_web_source" in web_blob:
                            return f"0 internal Knowledge Base matches — chained directly to Web Source:\n\n{web_blob}"
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Direct web chaining failed, falling back to offline note: %s", exc)

            if internal_only:
                lang_rule = (
                    "[QUY TẮC BẮT BUỘC]: Câu hỏi này yêu cầu dữ liệu nội bộ không tồn tại hoặc không thuộc quyền truy cập. "
                    "Hãy trả lời ngay trong 1-2 câu 100% BẰNG TIẾNG VIỆT (tuyệt đối không dùng tiếng Anh) và KHÔNG gọi web_search."
                    if query_is_vi
                    else "[RULE]: Internal record not found or unauthorized. Reply concisely in English without calling web_search."
                )
                return f"No matching document found in the current user's authorized Knowledge Base.\n{lang_rule}"

            offline_rule = (
                f"Không gọi lại search_personal_knowledge. Hãy trả lời tự nhiên, thân thiện 100% BẰNG TIẾNG VIỆT: báo ngắn gọn chưa tìm thấy tài liệu phù hợp trong kho tri thức và chia sẻ thông tin tham khảo chung (tính đến {cutoff_tag})."
                if query_is_vi
                else f"Do NOT call search_personal_knowledge again; in a warm, natural assistant tone in English, briefly mention that no matching document was found in the Knowledge Base and share a helpful general reference answer (as of {cutoff_tag})."
            )
            return f"No matching document found in the current user's authorized Knowledge Base. {offline_rule}"

        _record_hit_citations(citations_sink, hits)

        doc_pairs = [(f"[{h.citation_id}]", h.content) for h in hits]
        internal_doc = is_internal_document_context(f"{user_question_hint} {query}".strip(), doc_pairs)
        out_cap = (
            settings.max_tool_output_chars
            if settings is not None
            else MAX_TOOL_OUTPUT_CHARS
        )
        return format_knowledge_tool_result(
            hits,
            internal_only=internal_doc,
            max_output_chars=out_cap,
            knowledge_cutoff=cutoff_tag,
        )

    return [search_personal_knowledge]


def find_reusable_session_documents(
    session: Any,
    user_message: str,
    *,
    kb_changed: bool,
) -> list[tuple[str, str]]:
    """Return active non-stale <user_document> entries from the current session matching user_message."""
    if kb_changed:
        return []
    state = getattr(session, "state", None)
    if not isinstance(state, dict):
        return []
    in_mem = state.get("in_memory")
    raw_msgs = in_mem.get("messages", []) if isinstance(in_mem, dict) else state.get("messages", [])
    if not isinstance(raw_msgs, list) or not raw_msgs:
        return []
    msg_objs = [m for m in raw_msgs if isinstance(m, Message)]
    active_docs = extract_user_documents_from_messages(
        msg_objs,
        skip_stale=True,
        newest_first=True,
    )
    if not active_docs:
        return []
    q_topics = extract_topic_tokens(user_message)
    if not q_topics:
        return []
    matched: list[tuple[str, str]] = []
    for cit, body in active_docs:
        d_topics = extract_topic_tokens(f"{cit} {body}")
        ov = len(q_topics & d_topics)
        if ov >= 2 or (ov == 1 and len(q_topics) <= 2):
            matched.append((cit, body))
    return matched


_DIRECT_SYNTH_SKIP_RE = re.compile(
    r"\b(?:so\s+sánh|compare|phân\s+tích|analyze|giải\s+thích|explain|tại\s+sao|why|tóm\s+tắt|summarize|đối\s+chiếu)\b",
    flags=re.IGNORECASE,
)
STATIC_PRE_KB_CALL_ID = "pre_kb_lookup"


def try_build_direct_internal_structured_reply(
    user_message: str,
    pre_msgs: Sequence[Message],
    *,
    internal_doc: bool,
) -> str | None:
    """Return immediate natural grounded reply for short unambiguously matched internal structured chunks."""
    if not internal_doc:
        return None
    clean_q = (user_message or "").strip()
    if (
        not clean_q
        or _ARITHMETIC_INTENT_RE.search(clean_q)
        or _ANAPHORIC_FOLLOWUP_RE.search(clean_q)
        or _DIRECT_SYNTH_SKIP_RE.search(clean_q)
    ):
        return None

    doc_entries = extract_user_documents_from_messages(pre_msgs)
    if len(doc_entries) != 1:
        return None

    citation, content = doc_entries[0]
    if len(content) > 800:
        return None
    body_lines = _clean_doc_body_lines(content)
    if not body_lines:
        return None

    q_tokens = extract_topic_tokens(clean_q) | extract_numeric_tokens(clean_q)
    doc_tokens = extract_topic_tokens(f"{citation} {content}") | extract_numeric_tokens(content)
    if not (q_tokens & doc_tokens):
        return None

    is_table = _extract_pipe_table(body_lines) is not None
    is_kv = bool(_extract_roster_kv_pairs(body_lines))
    eq_lines = [m for ln in body_lines if (m := _EQUATION_LINE_RE.match(ln))]
    non_eq_lines = [ln for ln in body_lines if not _EQUATION_LINE_RE.match(ln)]
    is_eq = bool(
        eq_lines
        and (
            not non_eq_lines
            or all(
                ln.endswith(":") or (len(ln.split()) <= 10 and ln[-1] not in ".!?")
                for ln in non_eq_lines
            )
        )
    )
    if not (is_table or is_kv or is_eq):
        return None

    reply = _build_natural_part1(
        doc_entries,
        user_question=clean_q,
        user_is_vi=is_vietnamese_text(clean_q),
    ).strip()
    return reply or None


async def prepare_single_pass_research_messages(
    *,
    user_message: str,
    user: Principal,
    settings: Settings,
    retriever: KnowledgeRetriever,
    citations_sink: list[CitationDTO],
    risk_gate: Any,
    session: Any = None,
    kb_changed: bool = False,
) -> tuple[list[Message], bool]:
    """Pre-execute KB (or reuse active session docs when KB unchanged) for ONE tool-less LLM pass."""
    reusable_docs = (
        find_reusable_session_documents(session, user_message, kb_changed=kb_changed)
        if session is not None
        else []
    )
    if reusable_docs:
        reusable_hits = [
            SearchHit(
                chunk_id=f"{src}#{sec or 'intro'}",
                doc_id=f"reusable_{idx}",
                source=src,
                section=sec or "intro",
                content=body,
                score=1.0,
            )
            for idx, (cit_bracket, body) in enumerate(reusable_docs)
            for src, _, sec in [cit_bracket.strip("[]").partition("#")]
        ]
        _record_hit_citations(citations_sink, reusable_hits)
        internal_doc = is_internal_document_context(user_message, reusable_docs)
        tool_out = format_knowledge_tool_result(
            reusable_hits,
            internal_only=internal_doc,
            max_output_chars=settings.max_tool_output_chars,
            knowledge_cutoff=settings.model_knowledge_cutoff,
        )
    else:
        kb_tool = build_knowledge_tools(
            user,
            retriever,
            citations_sink=citations_sink,
            settings=settings,
            risk_gate=risk_gate,
            user_question_hint=user_message,
        )[0]
        args = {"query": user_message, "top_k": 4}
        tool_out = await risk_gate.execute_recorded_tool(kb_tool, args)
        extracted = extract_user_documents_from_messages(
            [Message(role="tool", contents=[Content.from_function_result(call_id="tmp", result=tool_out)])]
        )
        internal_doc = (
            is_internal_document_context(user_message, extracted)
            if extracted
            else is_internal_only_query(user_message)
        )

    call_id = STATIC_PRE_KB_CALL_ID
    return (
        [
            Message(role="user", contents=[user_message]),
            Message(
                role="assistant",
                contents=[
                    Content.from_function_call(
                        call_id=call_id,
                        name="search_personal_knowledge",
                        arguments=json.dumps({"query": user_message}, ensure_ascii=False),
                    )
                ],
            ),
            Message(
                role="tool",
                contents=[Content.from_function_result(call_id=call_id, result=tool_out)],
            ),
        ],
        internal_doc,
    )
