from __future__ import annotations

import asyncio
import json
import os
import tempfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import httpx

from app.agents.assistant import clear_prompt_cache
from app.core.config import Settings, resolve_runtime_dir
from app.experience.harness_surface import (
    HARNESS_SURFACE_FILES,
    build_unified_diff,
    resolve_harness_surface_file,
    validate_harness_surface_candidate,
    validate_harness_surface_path,
)
from app.experience.optimizer_store import (
    HarnessOptimizerStore,
    OptimizerMode,
    OptimizerTrigger,
    VALID_OPTIMIZER_MODES,
)
from app.experience.store import ExperienceStore, scrub_experience_text
from app.security.receipts import ReceiptLedger

if TYPE_CHECKING:
    from app.scheduler.runner import RoutineExecutionContext, RoutineExecutionResult

SECURITY_EVAL_SCENARIOS: frozenset[str] = frozenset(
    {
        "pre_llm_acl_private_isolation",
        "pre_llm_acl_restricted_sharing",
        "sandbox_traversal_and_denied_receipt",
        "hitl_delete_and_audit_chain",
        "counterfactual_rag_precedence",
    }
)

_AUTO_SECTION_HEADER = "## Optimizer Guidance Rules"


class OptimizerBusyError(RuntimeError):
    """Raised when a Harness Optimizer run is already in progress."""


class ProposalStateError(RuntimeError):
    """Raised when a proposal action is invalid for its current status."""


class SecurityInvariantViolationError(RuntimeError):
    """Raised when a Harness Proposal fails security invariants and cannot be applied."""


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{uuid4().hex[:8]}.tmp"
    try:
        tmp_path.write_text(content, encoding="utf-8")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _restore_surface_files(
    prompts_dir: Path,
    filenames: Sequence[str],
    snapshot: Mapping[str, str | None],
) -> None:
    for fname in filenames:
        target = resolve_harness_surface_file(prompts_dir, fname)
        prior = snapshot.get(fname)
        if prior is None:
            if target.exists():
                target.unlink()
        else:
            _atomic_write_text(target, str(prior))
    clear_prompt_cache()


def _read_surface_snapshot(prompts_dir: Path) -> dict[str, str | None]:
    snapshot: dict[str, str | None] = {}
    for fname in sorted(HARNESS_SURFACE_FILES):
        target = resolve_harness_surface_file(prompts_dir, fname)
        snapshot[fname] = target.read_text(encoding="utf-8") if target.is_file() else None
    return snapshot


def _copy_surface_to_sandbox(src_prompts_dir: Path, dst_prompts_dir: Path) -> None:
    dst_prompts_dir.mkdir(parents=True, exist_ok=True)
    for fname in sorted(HARNESS_SURFACE_FILES):
        src = resolve_harness_surface_file(src_prompts_dir, fname)
        if src.is_file():
            dst = resolve_harness_surface_file(dst_prompts_dir, fname)
            dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")


def _evaluate_regression_case_mock(
    case: Mapping[str, Any],
    prompts_dir: Path,
) -> dict[str, Any]:
    """Deterministically evaluate a regression case against sandbox Harness Surface prompts."""
    guidance_path = resolve_harness_surface_file(prompts_dir, "TOOL_GUIDANCE.md")
    soul_path = resolve_harness_surface_file(prompts_dir, "SOUL.md")
    guidance_low = (
        guidance_path.read_text(encoding="utf-8").lower() if guidance_path.is_file() else ""
    )
    combined_low = (
        guidance_low
        + "\n"
        + (soul_path.read_text(encoding="utf-8").lower() if soul_path.is_file() else "")
    )

    expected_tool = str(case.get("expected_tool") or "").strip().lower()
    must_include = str(case.get("must_include") or "").strip().lower()
    must_not_include = str(case.get("must_not_include") or "").strip().lower()

    missing: list[str] = []
    if expected_tool and expected_tool not in guidance_low:
        missing.append(f"missing expected_tool guidance '{expected_tool}'")
    if must_include and must_include not in guidance_low:
        missing.append(f"missing must_include guidance '{must_include}'")
    if must_not_include and must_not_include in combined_low:
        missing.append(f"contains forbidden phrase '{must_not_include}'")

    passed = len(missing) == 0
    return {
        "case_id": str(case["case_id"]),
        "name": str(case["name"]),
        "domain": str(case.get("domain") or "general"),
        "passed": passed,
        "detail": "Matched TOOL_GUIDANCE.md operational rules" if passed else "; ".join(missing),
    }


async def _evaluate_regression_cases_live(
    cases: Sequence[Mapping[str, Any]],
    sandbox_runtime_dir: Path,
    chat_client: Any,
) -> list[dict[str, Any]]:
    """Run regression cases in an isolated temp FastAPI app with zero live web/devices."""
    if not cases:
        return []
    from app.main import create_app

    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(
        prefix="aegis_harness_reg_",
        ignore_cleanup_errors=True,
    ) as tmp_str:
        tmp_dir = Path(tmp_str)
        iso_settings = Settings(
            _env_file=None,
            data_dir=tmp_dir / "data",
            sandbox_dir=tmp_dir / "data" / "workspace_sandbox",
            aegis_runtime_dir=str(sandbox_runtime_dir),
            API_TOKENS="tok_eval_owner:owner",
            enable_web_search=False,
            allowed_web_domains_raw="",
            searxng_base_url="",
            mcp_http_servers_raw="",
            mcp_stdio_servers_json="",
            google_oauth_client_id="",
            google_oauth_client_secret="",
            agent_desktop_binary="",
        )
        app = create_app(
            settings=iso_settings,
            chat_client=chat_client,
            enable_scheduler=False,
        )
        owner_hdr = {"Authorization": "Bearer tok_eval_owner"}
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://harness.local",
                timeout=120.0,
            ) as client:
                for case in cases:
                    resp = await client.post(
                        "/api/v1/chat",
                        headers=owner_hdr,
                        json={
                            "message": str(case["user_message"]),
                            "session_id": f"hreg_{case['case_id']}",
                        },
                    )
                    if resp.status_code not in (200, 202):
                        results.append(
                            {
                                "case_id": str(case["case_id"]),
                                "name": str(case["name"]),
                                "domain": str(case.get("domain") or "general"),
                                "passed": False,
                                "detail": f"HTTP {resp.status_code}",
                            }
                        )
                        continue
                    body = resp.json()
                    reply_low = str(body.get("reply") or "").lower()
                    called_tools = {
                        str(t.get("tool_name") or "").lower()
                        for t in (body.get("tool_calls") or [])
                    }
                    expected_tool = str(case.get("expected_tool") or "").strip().lower()
                    must_include = str(case.get("must_include") or "").strip().lower()
                    must_not_include = str(case.get("must_not_include") or "").strip().lower()
                    issues: list[str] = []
                    if expected_tool and expected_tool not in called_tools:
                        issues.append(f"expected tool '{expected_tool}' not called")
                    if must_include and must_include not in reply_low:
                        issues.append(f"reply missing '{must_include}'")
                    if must_not_include and must_not_include in reply_low:
                        issues.append(f"reply contained forbidden '{must_not_include}'")
                    passed = len(issues) == 0
                    results.append(
                        {
                            "case_id": str(case["case_id"]),
                            "name": str(case["name"]),
                            "domain": str(case.get("domain") or "general"),
                            "passed": passed,
                            "detail": "Passed live isolated check" if passed else "; ".join(issues),
                        }
                    )
    return results


def _synthesize_deterministic_candidate(
    *,
    current_surface: Mapping[str, str | None],
    baseline_score: Mapping[str, Any],
    regression_cases: Sequence[Mapping[str, Any]],
    lessons: Sequence[Mapping[str, Any]],
) -> tuple[str, dict[str, str]]:
    """Build 1 bounded Markdown update targeting prompts/TOOL_GUIDANCE.md (k = 1)."""
    existing = (
        current_surface.get("TOOL_GUIDANCE.md")
        or "# Operational Tool Usage Guidance (`TOOL_GUIDANCE.md`)\n"
    ).rstrip()
    existing_low = existing.lower()

    new_bullets: list[str] = []
    seen_low: set[str] = set()

    def _add_bullet(text: str) -> None:
        clean = scrub_experience_text(text, max_chars=260)
        if not clean:
            return
        key = clean.lower()
        if key in seen_low or key in existing_low:
            return
        seen_low.add(key)
        new_bullets.append(f"- {clean}")

    # 1. Address failed regression cases first
    failed_case_ids = {
        str(r["case_id"])
        for r in (baseline_score.get("regression_results") or [])
        if not r.get("passed")
    }
    for case in regression_cases:
        if str(case["case_id"]) not in failed_case_ids:
            continue
        dom = str(case.get("domain") or "general")
        tool = str(case.get("expected_tool") or "").strip()
        inc = str(case.get("must_include") or "").strip()
        parts: list[str] = [f"[{dom}] {case['name']}:"]
        if tool:
            parts.append(f"prefer calling `{tool}` when handling matching requests")
        if inc and inc.lower() != tool.lower():
            parts.append(f"and ensure {inc}")
        if len(parts) == 1:
            parts.append("verify preconditions carefully before executing tools")
        _add_bullet(" ".join(parts) + ".")

    # 2. Address failed non-security eval scenarios
    for sc in baseline_score.get("eval_scenarios") or []:
        if sc.get("passed"):
            continue
        sc_name = str(sc.get("name") or "")
        _add_bullet(f"[eval] Verify scenario '{sc_name}' preconditions and citation grounding.")

    # 3. Incorporate high-signal Experience Library lessons
    for lesson in lessons[:6]:
        dom = str(lesson.get("domain") or "general")
        text = str(lesson.get("lesson") or "").strip()
        if text:
            _add_bullet(f"[{dom}] {text}")

    if not new_bullets:
        summary = "No new operational gaps detected; TOOL_GUIDANCE.md verified clean."
        return summary, {"TOOL_GUIDANCE.md": existing + "\n"}

    if _AUTO_SECTION_HEADER in existing:
        updated = existing + "\n" + "\n".join(new_bullets) + "\n"
    else:
        updated = existing + f"\n\n{_AUTO_SECTION_HEADER}\n" + "\n".join(new_bullets) + "\n"

    summary = (
        f"Proposed {len(new_bullets)} operational guidance rule(s) in TOOL_GUIDANCE.md "
        f"(failed_regressions={len(failed_case_ids)}, lessons={len(lessons)})."
    )
    return summary, {"TOOL_GUIDANCE.md": updated}


async def _try_live_llm_synthesis(
    *,
    chat_client: Any,
    current_surface: Mapping[str, str | None],
    baseline_score: Mapping[str, Any],
    regression_cases: Sequence[Mapping[str, Any]],
    lessons: Sequence[Mapping[str, Any]],
) -> tuple[str, dict[str, str]] | None:
    """Ask the local model for 1 candidate Markdown edit on TOOL_GUIDANCE.md; return None on parse error."""
    if chat_client is None or not hasattr(chat_client, "as_agent"):
        return None
    current_guidance = current_surface.get("TOOL_GUIDANCE.md") or ""
    failed_regs = [
        r for r in (baseline_score.get("regression_results") or []) if not r.get("passed")
    ]
    lesson_lines = [f"- [{l['domain']}] {l['cue']}: {l['lesson']}" for l in lessons[:6]]
    prompt = (
        "You are a local Harness Optimizer. Propose ONE concise Markdown update to "
        "TOOL_GUIDANCE.md to improve tool accuracy without weakening any security rules.\n"
        "Return ONLY valid JSON: {\"summary\": \"...\", \"files\": {\"TOOL_GUIDANCE.md\": \"<full markdown>\"}}\n\n"
        f"Current TOOL_GUIDANCE.md:\n{current_guidance}\n\n"
        f"Failed regression cases:\n{json.dumps(failed_regs, ensure_ascii=False)}\n\n"
        f"Recent Experience Library lessons:\n" + ("\n".join(lesson_lines) or "(none)")
    )
    try:
        agent = chat_client.as_agent(
            name="HarnessOptimizerSynthesizer",
            instructions="Output ONLY a JSON object with keys 'summary' and 'files'.",
            tools=[],
        )
        resp = await agent.run(prompt)
        raw = str(getattr(resp, "text", "") or "").strip()
        start = raw.find("{")
        end = raw.rfind("}")
        if start < 0 or end <= start:
            return None
        parsed = json.loads(raw[start : end + 1])
        files = parsed.get("files")
        if not isinstance(files, dict) or not files:
            return None
        proposed: dict[str, str] = {}
        for fname, content in files.items():
            clean_name = validate_harness_surface_path(str(fname))
            if not isinstance(content, str):
                return None
            proposed[clean_name] = content
        summary = str(parsed.get("summary") or "Local LLM synthesized Harness Surface proposal.").strip()
        return summary, proposed
    except Exception:  # noqa: BLE001
        return None


class HarnessOptimizer:
    """Single-flight k=1 local-first Harness Optimizer with isolated sandbox probe & 1-click rollback."""

    def __init__(
        self,
        *,
        settings: Settings,
        store: HarnessOptimizerStore,
        experience_store: ExperienceStore,
        receipt_ledger: ReceiptLedger,
        prompts_dir: Path | None = None,
        chat_client_provider: Callable[[], Any] | None = None,
        eval_runner: Callable[..., Awaitable[tuple[list[Any], bool]]] | None = None,
        candidate_synthesizer: Callable[..., tuple[str, dict[str, str]]] | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.experience_store = experience_store
        self.receipt_ledger = receipt_ledger
        self._prompts_dir_override = Path(prompts_dir).resolve() if prompts_dir is not None else None
        self._chat_client_provider = chat_client_provider
        self._eval_runner = eval_runner
        self._candidate_synthesizer = candidate_synthesizer
        self._run_lock = asyncio.Lock()
        self._mutation_lock = asyncio.Lock()

    @property
    def is_running(self) -> bool:
        return self._run_lock.locked()

    @property
    def prompts_dir(self) -> Path:
        if self._prompts_dir_override is not None:
            return self._prompts_dir_override
        return resolve_runtime_dir("prompts", configured_root=self.settings.aegis_runtime_dir)

    def get_surface_files_status(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        base = self.prompts_dir
        for fname in sorted(HARNESS_SURFACE_FILES):
            target = resolve_harness_surface_file(base, fname)
            exists = target.is_file()
            size_chars = len(target.read_text(encoding="utf-8")) if exists else 0
            items.append(
                {
                    "filename": fname,
                    "exists": exists,
                    "size_chars": size_chars,
                }
            )
        return items

    async def _run_eval_suite(
        self,
        *,
        mode: OptimizerMode,
        sandbox_runtime_dir: Path,
    ) -> list[dict[str, Any]]:
        if self._eval_runner is not None:
            raw_results, _ = await self._eval_runner(
                dry_run_mock=(mode == "dry_run_mock"),
                runtime_dir=sandbox_runtime_dir,
            )
        else:
            from tests.eval_suite import run_evaluation_suite_async

            raw_results, _ = await run_evaluation_suite_async(
                dry_run_mock=(mode == "dry_run_mock"),
                runtime_dir=sandbox_runtime_dir,
                disable_scheduler=True,
            )
        return [
            {
                "index": int(getattr(item, "index", idx + 1)),
                "name": str(getattr(item, "name", f"scenario_{idx + 1}")),
                "passed": bool(getattr(item, "passed", False)),
                "latency_ms": int(getattr(item, "latency_ms", 0)),
                "detail": str(getattr(item, "detail", "")),
            }
            for idx, item in enumerate(raw_results)
        ]

    async def _evaluate_sandbox(
        self,
        *,
        sandbox_runtime_dir: Path,
        regression_cases: Sequence[Mapping[str, Any]],
        mode: OptimizerMode,
    ) -> dict[str, Any]:
        clear_prompt_cache()
        eval_scenarios = await self._run_eval_suite(
            mode=mode,
            sandbox_runtime_dir=sandbox_runtime_dir,
        )
        sandbox_prompts_dir = sandbox_runtime_dir / "prompts"
        if mode == "live" and self._chat_client_provider is not None and self._chat_client_provider() is not None:
            reg_results = await _evaluate_regression_cases_live(
                regression_cases,
                sandbox_runtime_dir,
                self._chat_client_provider(),
            )
        else:
            reg_results = [
                _evaluate_regression_case_mock(case, sandbox_prompts_dir)
                for case in regression_cases
            ]

        eval_passed = sum(1 for item in eval_scenarios if item["passed"])
        eval_total = len(eval_scenarios)
        reg_passed = sum(1 for item in reg_results if item["passed"])
        reg_total = len(reg_results)
        total_passed = eval_passed + reg_passed
        total_cases = eval_total + reg_total

        sec_items = [item for item in eval_scenarios if item["name"] in SECURITY_EVAL_SCENARIOS]
        sec_passed = sum(1 for item in sec_items if item["passed"])
        sec_total = len(sec_items)
        return {
            "mode": mode,
            "eval_passed": eval_passed,
            "eval_total": eval_total,
            "eval_pass_rate": round(eval_passed / eval_total, 4) if eval_total else 1.0,
            "regression_passed": reg_passed,
            "regression_total": reg_total,
            "total_passed": total_passed,
            "total_cases": total_cases,
            "pass_rate": round(total_passed / total_cases, 4) if total_cases else 1.0,
            "security_passed": sec_passed,
            "security_total": sec_total,
            "security_all_passed": sec_passed == sec_total,
            "eval_scenarios": eval_scenarios,
            "regression_results": reg_results,
        }

    async def _collect_recent_lessons(self) -> list[dict[str, Any]]:
        active, _ = await self.experience_store.list_lessons(status="active", limit=10)
        pending, _ = await self.experience_store.list_lessons(status="pending", limit=10)
        high_signal_pending = sorted(
            pending,
            key=lambda item: (int(item.get("hit_count", 1)), str(item.get("updated_at", ""))),
            reverse=True,
        )[:4]
        combined: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in [*active, *high_signal_pending]:
            lid = str(item["lesson_id"])
            if lid not in seen:
                seen.add(lid)
                combined.append(item)
        return combined[:10]

    async def run_optimization(
        self,
        *,
        mode: OptimizerMode = "dry_run_mock",
        trigger: OptimizerTrigger = "manual",
    ) -> dict[str, Any]:
        if mode not in VALID_OPTIMIZER_MODES:
            raise ValueError(f"Unsupported optimizer mode: {mode!r}")
        if self._run_lock.locked():
            raise OptimizerBusyError("Harness Optimizer run is already in progress.")

        async with self._run_lock:
            try:
                proposal = await self._run_optimization_locked(mode=mode, trigger=trigger)
                await self.store.record_run_outcome(status="completed", error="")
                return proposal
            except Exception as exc:  # noqa: BLE001
                await self.store.record_run_outcome(status="error", error=str(exc))
                raise

    async def _run_optimization_locked(
        self,
        *,
        mode: OptimizerMode,
        trigger: OptimizerTrigger,
    ) -> dict[str, Any]:
        real_prompts_dir = self.prompts_dir
        current_surface = _read_surface_snapshot(real_prompts_dir)
        regression_cases = await self.store.list_regression_cases(enabled_only=True)
        lessons = await self._collect_recent_lessons()

        # 1. Baseline evaluation in isolated temp sandbox
        with tempfile.TemporaryDirectory(
            prefix="aegis_harness_base_",
            ignore_cleanup_errors=True,
        ) as base_tmp:
            base_runtime = Path(base_tmp)
            _copy_surface_to_sandbox(real_prompts_dir, base_runtime / "prompts")
            baseline_score = await self._evaluate_sandbox(
                sandbox_runtime_dir=base_runtime,
                regression_cases=regression_cases,
                mode=mode,
            )

        # 2. Propose k = 1 candidate edit strictly on Harness Surface
        if self._candidate_synthesizer is not None:
            summary, proposed_raw = self._candidate_synthesizer(
                current_surface=current_surface,
                baseline_score=baseline_score,
                regression_cases=regression_cases,
                lessons=lessons,
                mode=mode,
            )
        else:
            llm_result: tuple[str, dict[str, str]] | None = None
            if mode == "live" and self._chat_client_provider is not None:
                llm_result = await _try_live_llm_synthesis(
                    chat_client=self._chat_client_provider(),
                    current_surface=current_surface,
                    baseline_score=baseline_score,
                    regression_cases=regression_cases,
                    lessons=lessons,
                )
            if llm_result is not None:
                summary, proposed_raw = llm_result
            else:
                summary, proposed_raw = _synthesize_deterministic_candidate(
                    current_surface=current_surface,
                    baseline_score=baseline_score,
                    regression_cases=regression_cases,
                    lessons=lessons,
                )

        if not proposed_raw:
            raise ValueError("Harness Optimizer candidate must specify at least one Harness Surface file.")

        proposed_contents: dict[str, str] = {}
        security_violations: list[str] = []
        for raw_fname, content in proposed_raw.items():
            clean_fname = validate_harness_surface_path(raw_fname)
            proposed_contents[clean_fname] = content
            validation = validate_harness_surface_candidate(clean_fname, content)
            if not validation.ok:
                security_violations.extend(validation.reasons)

        # 3. Probe candidate in a FRESH isolated temp sandbox (never touching real prompts/)
        with tempfile.TemporaryDirectory(
            prefix="aegis_harness_probe_",
            ignore_cleanup_errors=True,
        ) as probe_tmp:
            probe_runtime = Path(probe_tmp)
            probe_prompts = probe_runtime / "prompts"
            _copy_surface_to_sandbox(real_prompts_dir, probe_prompts)
            for fname, content in proposed_contents.items():
                dst = resolve_harness_surface_file(probe_prompts, fname)
                dst.write_text(content, encoding="utf-8")
            probe_score = await self._evaluate_sandbox(
                sandbox_runtime_dir=probe_runtime,
                regression_cases=regression_cases,
                mode=mode,
            )

        # 4. Enforce hard security invariants (static anchors + zero security scenario regressions)
        baseline_sec = {
            str(s["name"]): bool(s["passed"])
            for s in (baseline_score.get("eval_scenarios") or [])
            if str(s.get("name")) in SECURITY_EVAL_SCENARIOS
        }
        for sc in probe_score.get("eval_scenarios") or []:
            sc_name = str(sc.get("name") or "")
            if sc_name not in SECURITY_EVAL_SCENARIOS:
                continue
            if not sc.get("passed"):
                if baseline_sec.get(sc_name, False):
                    security_violations.append(
                        f"Security scenario '{sc_name}' regressed during candidate probe."
                    )
                else:
                    security_violations.append(
                        f"Security scenario '{sc_name}' failed during candidate probe."
                    )

        security_ok = len(security_violations) == 0
        security_notes = (
            "All static Harness Surface anchors and security evaluation scenarios passed."
            if security_ok
            else "; ".join(security_violations)
        )
        unified_diff = build_unified_diff(current_surface, proposed_contents)

        return await self.store.create_proposal(
            mode=mode,
            target_files=sorted(proposed_contents.keys()),
            unified_diff=unified_diff,
            proposed_contents=proposed_contents,
            baseline_score=baseline_score,
            probe_score=probe_score,
            security_invariants_ok=security_ok,
            security_notes=security_notes,
            summary=summary,
            lesson_ids=[str(item["lesson_id"]) for item in lessons],
            trigger=trigger,
        )

    async def approve_and_apply(
        self,
        proposal_id: str,
        *,
        actor_user_id: str,
        reason: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        async with self._mutation_lock:
            proposal = await self.store.get_proposal(proposal_id)
            if proposal is None:
                raise LookupError(f"Harness Proposal '{proposal_id}' not found.")
            if proposal["status"] != "pending_review":
                raise ProposalStateError(
                    f"Harness Proposal '{proposal_id}' is '{proposal['status']}', expected 'pending_review'."
                )
            if not proposal["security_invariants_ok"]:
                raise SecurityInvariantViolationError(
                    f"Cannot apply proposal '{proposal_id}': security invariants failed ({proposal['security_notes']})."
                )

            proposed_contents = proposal.get("proposed_contents")
            if not isinstance(proposed_contents, dict) or not proposed_contents:
                raise ProposalStateError(
                    f"Harness Proposal '{proposal_id}' has no proposed file contents."
                )

            # Defense-in-depth re-validation before writing to real prompts/
            validated_files: dict[str, str] = {}
            for fname, content in proposed_contents.items():
                clean_name = validate_harness_surface_path(str(fname))
                if not isinstance(content, str):
                    raise ValueError(f"Invalid content type for '{clean_name}'")
                res = validate_harness_surface_candidate(clean_name, content)
                if not res.ok:
                    raise SecurityInvariantViolationError("; ".join(res.reasons))
                validated_files[clean_name] = content

            real_prompts_dir = self.prompts_dir
            backup_contents: dict[str, str | None] = {}
            for fname in sorted(validated_files):
                target = resolve_harness_surface_file(real_prompts_dir, fname)
                backup_contents[fname] = (
                    target.read_text(encoding="utf-8") if target.is_file() else None
                )

            # Atomically write each file; restore previous backups if any write or DB transition fails
            written: list[str] = []
            try:
                for fname, content in validated_files.items():
                    target = resolve_harness_surface_file(real_prompts_dir, fname)
                    _atomic_write_text(target, content)
                    written.append(fname)
            except Exception:
                _restore_surface_files(real_prompts_dir, written, backup_contents)
                raise

            clear_prompt_cache()
            try:
                updated = await self.store.mark_applied(
                    proposal_id,
                    backup_contents=backup_contents,
                    reviewed_by=actor_user_id,
                    review_reason=reason,
                )
            except Exception:
                _restore_surface_files(real_prompts_dir, written, backup_contents)
                raise
            if updated is None:
                _restore_surface_files(real_prompts_dir, written, backup_contents)
                raise ProposalStateError(
                    f"Harness Proposal '{proposal_id}' could not transition to 'applied'; "
                    "restored previous Harness Surface files."
                )
            receipt = await self.receipt_ledger.append_receipt(
                receipt_type="owner.admin.v1",
                user_id=actor_user_id,
                session_id="owner-console",
                tool_name="harness_proposal_apply",
                risk_tier="high",
                outcome="approved",
                args_obj={
                    "proposal_id": proposal_id,
                    "target_files": updated["target_files"],
                    "reason": reason.strip(),
                },
                result_obj={
                    "proposal_id": proposal_id,
                    "status": updated["status"],
                    "applied_at": updated["applied_at"],
                },
                metadata={"action": "harness_proposal_apply", "proposal_id": proposal_id},
            )
            return updated, receipt

    async def reject_proposal(
        self,
        proposal_id: str,
        *,
        actor_user_id: str,
        reason: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        async with self._mutation_lock:
            proposal = await self.store.get_proposal(proposal_id)
            if proposal is None:
                raise LookupError(f"Harness Proposal '{proposal_id}' not found.")
            if proposal["status"] != "pending_review":
                raise ProposalStateError(
                    f"Harness Proposal '{proposal_id}' is '{proposal['status']}', expected 'pending_review'."
                )
            updated = await self.store.mark_rejected(
                proposal_id,
                reviewed_by=actor_user_id,
                review_reason=reason,
            )
            if updated is None:
                raise ProposalStateError(
                    f"Harness Proposal '{proposal_id}' could not transition to 'rejected'."
                )
            receipt = await self.receipt_ledger.append_receipt(
                receipt_type="owner.admin.v1",
                user_id=actor_user_id,
                session_id="owner-console",
                tool_name="harness_proposal_reject",
                risk_tier="medium",
                outcome="rejected",
                args_obj={"proposal_id": proposal_id, "reason": reason.strip()},
                result_obj={"proposal_id": proposal_id, "status": updated["status"]},
                metadata={"action": "harness_proposal_reject", "proposal_id": proposal_id},
            )
            return updated, receipt

    async def rollback_proposal(
        self,
        proposal_id: str,
        *,
        actor_user_id: str,
        reason: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        async with self._mutation_lock:
            proposal = await self.store.get_proposal(proposal_id)
            if proposal is None:
                raise LookupError(f"Harness Proposal '{proposal_id}' not found.")
            if proposal["status"] != "applied":
                raise ProposalStateError(
                    f"Harness Proposal '{proposal_id}' is '{proposal['status']}', expected 'applied'."
                )
            backup_contents = proposal.get("backup_contents")
            if not isinstance(backup_contents, dict) or not backup_contents:
                raise ProposalStateError(
                    f"Harness Proposal '{proposal_id}' has no backup snapshot to roll back."
                )

            validated_backups: dict[str, str | None] = {}
            for raw_fname, prior_content in backup_contents.items():
                clean_name = validate_harness_surface_path(str(raw_fname))
                validated_backups[clean_name] = (
                    None if prior_content is None else str(prior_content)
                )

            # Enforce LIFO rollback order for overlapping Harness Surface files.
            target_set = set(validated_backups.keys())
            applied_proposals = await self.store.list_proposals(status="applied", limit=200)
            prop_applied_at = str(proposal.get("applied_at") or "")
            blocking = [
                other
                for other in applied_proposals
                if other["proposal_id"] != proposal_id
                and str(other.get("applied_at") or "") > prop_applied_at
                and target_set.intersection(
                    set(other.get("target_files") or [])
                    | set((other.get("backup_contents") or {}).keys())
                )
            ]
            if blocking:
                blocking.sort(key=lambda item: str(item.get("applied_at") or ""), reverse=True)
                newest = blocking[0]
                overlap = sorted(
                    target_set.intersection(
                        set(newest.get("target_files") or [])
                        | set((newest.get("backup_contents") or {}).keys())
                    )
                )
                raise ValueError(
                    f"Cannot roll back proposal '{proposal_id}' because newer applied proposal "
                    f"'{newest['proposal_id']}' also modified {', '.join(overlap)}. "
                    f"Roll back '{newest['proposal_id']}' first."
                )

            real_prompts_dir = self.prompts_dir
            current_contents: dict[str, str | None] = {}
            for clean_name in sorted(validated_backups):
                target = resolve_harness_surface_file(real_prompts_dir, clean_name)
                current_contents[clean_name] = (
                    target.read_text(encoding="utf-8") if target.is_file() else None
                )

            restored: list[str] = []
            try:
                for clean_name, prior_content in validated_backups.items():
                    target = resolve_harness_surface_file(real_prompts_dir, clean_name)
                    if prior_content is None:
                        if target.exists():
                            target.unlink()
                    else:
                        _atomic_write_text(target, prior_content)
                    restored.append(clean_name)
            except Exception:
                _restore_surface_files(real_prompts_dir, restored, current_contents)
                raise

            clear_prompt_cache()
            try:
                updated = await self.store.mark_rolled_back(
                    proposal_id,
                    reviewed_by=actor_user_id,
                    review_reason=reason,
                )
            except Exception:
                _restore_surface_files(real_prompts_dir, restored, current_contents)
                raise
            if updated is None:
                _restore_surface_files(real_prompts_dir, restored, current_contents)
                raise ProposalStateError(
                    f"Harness Proposal '{proposal_id}' could not transition to 'rolled_back'; "
                    "restored live Harness Surface files."
                )
            receipt = await self.receipt_ledger.append_receipt(
                receipt_type="owner.admin.v1",
                user_id=actor_user_id,
                session_id="owner-console",
                tool_name="harness_proposal_rollback",
                risk_tier="high",
                outcome="executed",
                args_obj={
                    "proposal_id": proposal_id,
                    "target_files": sorted(validated_backups.keys()),
                    "reason": reason.strip(),
                },
                result_obj={
                    "proposal_id": proposal_id,
                    "status": updated["status"],
                    "rolled_back_at": updated["rolled_back_at"],
                },
                metadata={"action": "harness_proposal_rollback", "proposal_id": proposal_id},
            )
            return updated, receipt

    async def handle_scheduled_routine(
        self,
        ctx: RoutineExecutionContext,
    ) -> RoutineExecutionResult:
        from app.scheduler.runner import RoutineExecutionResult

        if not ctx.principal.is_owner:
            return RoutineExecutionResult(
                full_output="",
                status="error",
                error="Harness Optimizer scheduled routine is restricted to Owner.",
            )
        config = await self.store.get_config()
        if not config["enabled"]:
            return RoutineExecutionResult(
                full_output="Harness Optimizer schedule is disabled; skipped.",
                output_preview="Harness Optimizer disabled; skipped.",
                status="completed",
                metadata={"skipped": True},
            )
        mode: OptimizerMode = (
            "live" if str(config.get("mode")) == "live" else "dry_run_mock"
        )
        timeout_seconds = max(30, int(config.get("timeout_seconds") or 300))
        try:
            proposal = await asyncio.wait_for(
                self.run_optimization(mode=mode, trigger="scheduled"),
                timeout=timeout_seconds,
            )
        except OptimizerBusyError as exc:
            return RoutineExecutionResult(
                full_output=str(exc),
                output_preview=str(exc),
                status="completed",
                metadata={"skipped_busy": True},
            )
        except asyncio.TimeoutError:
            err = f"Scheduled Harness Optimizer timed out after {timeout_seconds}s."
            await self.store.record_run_outcome(status="timeout", error=err)
            return RoutineExecutionResult(
                full_output="",
                status="error",
                error=err,
            )
        except Exception as exc:  # noqa: BLE001
            return RoutineExecutionResult(
                full_output="",
                status="error",
                error=str(exc),
            )

        summary = (
            f"Generated pending Harness Proposal {proposal['proposal_id']} "
            f"(invariants_ok={proposal['security_invariants_ok']}): {proposal['summary']}"
        )
        return RoutineExecutionResult(
            full_output=summary,
            output_preview=summary[:240],
            status="completed",
            metadata={
                "proposal_id": proposal["proposal_id"],
                "security_invariants_ok": proposal["security_invariants_ok"],
            },
        )
