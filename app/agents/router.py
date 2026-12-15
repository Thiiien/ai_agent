from __future__ import annotations

import ast
import math
import re
from decimal import Decimal, InvalidOperation, localcontext
from typing import Literal

ExecutionMode = Literal["fast", "workflow_plan"]
RequestedMode = Literal["auto", "fast", "plan"]

MIN_AUTO_PLAN_CHARS = 120
_MAX_MATH_AST_NODES = 64
_MAX_MATH_EXPONENT = 1000
_MAX_MATH_LOG10 = 300.0

_BARE_DATE_RE = re.compile(
    r"^\s*(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{2,4}|(?:0?[1-9]|1[0-2])/(?:19|20)\d{2})\s*[.?!]?\s*$"
)
_VI_CHAR_RE = re.compile(
    r"[ăâđêôơưĂÂĐÊÔƠƯáàảãạấầẩẫậắằẳẵặéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ"
    r"ÁÀẢÃẠẤẦẨẪẬẮẰẲẪẶÉÈẺẼẸẾỀỂỄỆÍÌỈĨỊÓÒỎÕỌỐỒỔỖỘỚỜỞỠỢÚÙỦŨỤỨỪỬỮỰÝỲỶỸỴ]"
)
_VI_MATH_HINT_RE = re.compile(
    r"\b(tính|tinh|bằng|bang|bao|nhiêu|nhieu|mấy|may|cộng|cong|trừ|tru|nhân|nhan|chia|mũ|mu|kết|ket|quả|qua)\b",
    flags=re.IGNORECASE,
)
_ALPHA_WORD_RE = re.compile(r"[a-zA-ZÀ-ÖØ-öø-ỹ_']+")
_MULT_X_RE = re.compile(r"(?<=[\d)])\s*[xX]\s*(?=[\d(])")
_SPOKEN_OP_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:multiplied\s+by|nhân\s+với|nhan\s+voi|times|nhân|nhan)\b", re.IGNORECASE), " * "),
    (re.compile(r"\b(?:divided\s+by|chia\s+cho|chia)\b", re.IGNORECASE), " / "),
    (re.compile(r"\b(?:to\s+the\s+power\s+of|mũ|mu)\b", re.IGNORECASE), " ^ "),
    (re.compile(r"\b(?:phần\s+trăm|phan\s+tram|percent)\s+(?:của|cua|of)\b", re.IGNORECASE), "% * "),
    (re.compile(r"\b(?:phần\s+trăm|phan\s+tram|percent)\b", re.IGNORECASE), "%"),
    (re.compile(r"%\s*(?:of|của|cua)\b", re.IGNORECASE), "% * "),
    (re.compile(r"\b(?:cộng\s+với|cong\s+voi|plus|cộng|cong)\b", re.IGNORECASE), " + "),
    (re.compile(r"\b(?:trừ\s+đi|tru\s+di|minus|trừ|tru)\b", re.IGNORECASE), " - "),
)
_ALLOWED_MATH_WORDS: frozenset[str] = frozenset(
    {
        # English math framing & spoken operators
        "what",
        "what's",
        "whats",
        "is",
        "are",
        "equal",
        "equals",
        "to",
        "the",
        "value",
        "result",
        "of",
        "calculate",
        "compute",
        "solve",
        "evaluate",
        "how",
        "much",
        "does",
        "make",
        "please",
        "hey",
        "hi",
        "aegis",
        "can",
        "you",
        "tell",
        "me",
        "plus",
        "minus",
        "times",
        "multiplied",
        "by",
        "divided",
        "power",
        "percent",
        # Vietnamese math framing & spoken operators (with & without diacritics)
        "tính",
        "tinh",
        "toán",
        "toan",
        "giải",
        "giai",
        "cho",
        "tôi",
        "toi",
        "mình",
        "minh",
        "em",
        "anh",
        "chị",
        "chi",
        "bạn",
        "ban",
        "biết",
        "biet",
        "hỏi",
        "hoi",
        "kết",
        "ket",
        "quả",
        "qua",
        "giá",
        "gia",
        "trị",
        "tri",
        "của",
        "cua",
        "phép",
        "phep",
        "biểu",
        "bieu",
        "thức",
        "thuc",
        "là",
        "la",
        "bằng",
        "bang",
        "bao",
        "nhiêu",
        "nhieu",
        "mấy",
        "may",
        "nhỉ",
        "nhi",
        "nhé",
        "nhe",
        "nha",
        "ạ",
        "a",
        "vậy",
        "vay",
        "thế",
        "the",
        "ơi",
        "oi",
        "giúp",
        "giup",
        "với",
        "voi",
        "đi",
        "di",
        "nhanh",
        "thử",
        "thu",
        "cộng",
        "cong",
        "trừ",
        "tru",
        "nhân",
        "nhan",
        "chia",
        "mũ",
        "mu",
        "phần",
        "phan",
        "trăm",
        "tram",
    }
)
_SAFE_PY_EXPR_RE = re.compile(r"^[0-9.+\-*/() ]+$")
_NUM_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")


class _MathBoundsError(ValueError):
    """Raised when an arithmetic expression exceeds safe CPU/digit bounds."""


def _format_decimal_result(val: Decimal) -> str:
    if val == 0:
        return "0"
    if val == val.to_integral_value():
        return str(int(val))
    txt = format(val.normalize(), "f")
    if "." in txt:
        txt = txt.rstrip("0").rstrip(".")
    return txt or "0"


def _eval_decimal_ast(node: ast.AST) -> Decimal:
    if isinstance(node, ast.Expression):
        return _eval_decimal_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float) and not isinstance(node.value, bool):
        return Decimal(str(node.value))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.UAdd | ast.USub):
        operand = _eval_decimal_ast(node.operand)
        return operand if isinstance(node.op, ast.UAdd) else -operand
    if isinstance(node, ast.BinOp):
        left = _eval_decimal_ast(node.left)
        right = _eval_decimal_ast(node.right)
        if isinstance(node.op, ast.Add):
            res = left + right
        elif isinstance(node.op, ast.Sub):
            res = left - right
        elif isinstance(node.op, ast.Mult):
            res = left * right
        elif isinstance(node.op, ast.Div):
            if right == 0:
                raise ZeroDivisionError
            res = left / right
        elif isinstance(node.op, ast.Pow):
            if abs(right) > _MAX_MATH_EXPONENT:
                raise _MathBoundsError("exponent too large")
            if right == right.to_integral_value():
                exp_int = int(right)
                if left == 0 and exp_int < 0:
                    raise ZeroDivisionError
                abs_left = abs(left)
                if abs_left > 1 and (abs(exp_int) * math.log10(float(abs_left))) > _MAX_MATH_LOG10:
                    raise _MathBoundsError("power exceeds digit bound")
                res = left**exp_int
            else:
                if left < 0 or abs(right) > 100:
                    raise _MathBoundsError("fractional power out of bounds")
                res = Decimal(str(math.pow(float(left), float(right))))
        else:
            raise ValueError("Unsupported operator")
        if res.is_nan() or res.is_infinite() or (res != 0 and res.adjusted() > int(_MAX_MATH_LOG10)):
            raise _MathBoundsError("result exceeds digit bound")
        return res
    raise ValueError("Unsupported AST node")


# shortcut: whitelisted EN/VI arithmetic framing + bounded 50-digit Decimal AST, upgrade to a dedicated math tool if algebra or unit conversions are needed
def try_solve_pure_arithmetic(message: str) -> str | None:
    """Detect and solve pure arithmetic questions in < 1 ms via safe bounded Decimal AST."""
    raw = (message or "").strip()
    if not raw or len(raw) > 240 or "\n" in raw or _BARE_DATE_RE.match(raw):
        return None

    clean = " ".join(raw.split())
    if not any(ch.isdigit() for ch in clean):
        return None

    is_vi = bool(_VI_CHAR_RE.search(clean) or _VI_MATH_HINT_RE.search(clean))
    with_x_ops = _MULT_X_RE.sub(" * ", clean)
    for word in _ALPHA_WORD_RE.findall(with_x_ops.lower()):
        if word not in _ALLOWED_MATH_WORDS:
            return None

    working = with_x_ops
    for pattern, repl in _SPOKEN_OP_RULES:
        working = pattern.sub(repl, working)

    # Strip remaining framing words and outer question/equals punctuation to isolate the expression
    stripped = _ALPHA_WORD_RE.sub(" ", working)
    stripped = stripped.strip(" ?!.,;:=।")
    display_expr = " ".join(stripped.split())
    if not display_expr or not any(ch.isdigit() for ch in display_expr):
        return None

    py_expr = (
        display_expr.replace("×", "*")
        .replace("÷", "/")
        .replace("−", "-")
        .replace("–", "-")
        .replace("^", "**")
    )
    py_expr = _NUM_PERCENT_RE.sub(r"(\1 / 100)", py_expr)
    while ")%" in py_expr.replace(" ", ""):
        py_expr = re.sub(r"\)\s*%", ") / 100", py_expr, count=1)

    if not _SAFE_PY_EXPR_RE.fullmatch(py_expr):
        return None

    try:
        tree = ast.parse(py_expr, mode="eval")
    except SyntaxError:
        return None

    nodes = list(ast.walk(tree))
    if len(nodes) > _MAX_MATH_AST_NODES or not any(isinstance(n, ast.BinOp) for n in nodes):
        return None

    try:
        with localcontext() as ctx:
            ctx.prec = 50
            result = _eval_decimal_ast(tree)
            formatted = _format_decimal_result(result)
    except ZeroDivisionError:
        return (
            "Không thể thực hiện phép chia cho 0."
            if is_vi
            else "Cannot divide by zero."
        )
    except (_MathBoundsError, InvalidOperation, OverflowError):
        return (
            "Biểu thức có số mũ hoặc giá trị vượt quá giới hạn tính toán an toàn."
            if is_vi
            else "The expression exceeds safe calculation bounds."
        )
    except ValueError:
        return None

    return (
        f"Kết quả của {display_expr} là {formatted}."
        if is_vi
        else f"The result of {display_expr} is {formatted}."
    )

_MULTI_STEP_SIGNALS = (
    "đối chiếu",
    "tổng hợp",
    "lập kế hoạch chi tiết",
    "phân tích toàn bộ",
    "so sánh và",
    "kết hợp từ",
    "synthesize",
    "compare and plan",
)

_CAPABILITY_DOMAINS: tuple[tuple[str, ...], ...] = (
    ("ghi chú", "sandbox", "tệp", "file", ".md", ".txt"),
    ("task", "công việc", "việc cần làm", "todo", "tồn đọng", "tuần tới", "ngày mai"),
    ("tài liệu", "kho tri thức", "knowledge", "pdf", "báo cáo", "trích dẫn"),
    ("ký ức", "hồ sơ", "sở thích", "memory"),
)


def select_execution_mode(
    message: str,
    mode: RequestedMode = "auto",
) -> ExecutionMode:
    """Route chat turns with a CPU-first bias toward single-agent execution."""
    if mode == "fast":
        return "fast"
    if mode == "plan":
        return "workflow_plan"

    clean = " ".join(message.split())
    if len(clean) < MIN_AUTO_PLAN_CHARS:
        return "fast"

    lower = clean.lower()
    if not any(sig in lower for sig in _MULTI_STEP_SIGNALS):
        return "fast"

    matched_domains = sum(
        1 for keywords in _CAPABILITY_DOMAINS if any(kw in lower for kw in keywords)
    )
    return "workflow_plan" if matched_domains >= 2 else "fast"
