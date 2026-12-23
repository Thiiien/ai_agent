from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import chromadb
import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.experience.harness_surface import HARNESS_SURFACE_FILES
from app.main import create_app


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.1, 0.2, 0.3] for _ in texts]


def _build_stub_chat_client() -> OpenAIChatCompletionClient:
    def _handler(request: httpx.Request) -> httpx.Response:
        _ = request
        return httpx.Response(
            200,
            json={
                "id": "c-exp-ui",
                "object": "chat.completion",
                "created": 1700002000,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "OK"},
                    }
                ],
            },
        )

    oa = AsyncOpenAI(
        base_url="http://localhost:11434/v1",
        api_key="local",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )
    return OpenAIChatCompletionClient(model="ai-agent-llm", async_client=oa)


def _copy_repo_prompts(dest_prompts: Path) -> None:
    repo_prompts = Path(__file__).resolve().parents[1] / "prompts"
    dest_prompts.mkdir(parents=True, exist_ok=True)
    for fname in HARNESS_SURFACE_FILES:
        src = repo_prompts / fname
        if src.is_file():
            (dest_prompts / fname).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")


def _create_test_app(tmp_path: Path) -> Any:
    prompts_dir = tmp_path / "prompts"
    _copy_repo_prompts(prompts_dir)
    data_dir = tmp_path / "data"
    sandbox_dir = data_dir / "workspace_sandbox"
    uploads_dir = data_dir / "knowledge_uploads"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=sandbox_dir,
        ALLOWED_INGEST_DIRS=str(uploads_dir),
        aegis_runtime_dir=str(tmp_path),
    )
    return create_app(
        settings=settings,
        chat_client=_build_stub_chat_client(),
        chroma_client=chromadb.EphemeralClient(),
        embed_fn=_const_embed,
        enable_scheduler=False,
    )


def _bootstrap_owner_and_alice(client: TestClient) -> tuple[dict[str, str], dict[str, str]]:
    owner_token = client.post("/api/v1/owner/auth/setup", json={}).json()["token"]
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    alice_res = client.post(
        "/api/v1/owner/users",
        headers=owner_headers,
        json={"user_id": "alice", "display_name": "Alice"},
    )
    assert alice_res.status_code == 201
    alice_headers = {"Authorization": f"Bearer {alice_res.json()['token']}"}
    return owner_headers, alice_headers


def test_owner_console_experience_and_harness_ui_contract_and_js_syntax(tmp_path: Path) -> None:
    app = _create_test_app(tmp_path)
    repo_root = Path(__file__).resolve().parents[1]

    with TestClient(app) as client:
        html_res = client.get("/ui/")
        js_res = client.get("/ui/app.js")
        css_res = client.get("/ui/styles.css")
        assert html_res.status_code == 200
        assert js_res.status_code == 200
        assert css_res.status_code == 200

        html_text = html_res.text
        js_text = js_res.text
        css_text = css_res.text

        # 1. Navigation tab, panel, and 1-click chat lesson capture modal exist
        assert 'data-tab="experience"' in html_text
        assert "Experience &amp; Optimizer" in html_text
        assert 'id="tab-experience"' in html_text

        for required_id in (
            # 1-click chat capture modal
            "chat-lesson-modal",
            "chat-lesson-form",
            "chat-lesson-domain",
            "chat-lesson-cue",
            "chat-lesson-lesson",
            "chat-lesson-evidence",
            "chat-lesson-cancel-btn",
            "chat-lesson-submit-btn",
            # Section 1: Experience Library
            "exp-refresh-btn",
            "exp-counts-bar",
            "exp-filter-form",
            "exp-status-filter",
            "exp-domain-filter",
            "exp-search-input",
            "exp-lesson-form",
            "exp-new-domain",
            "exp-new-cue",
            "exp-new-lesson",
            "exp-new-evidence",
            "exp-lesson-submit-btn",
            "exp-lessons-tbody",
            # Section 2: Harness Optimizer schedule, manual run, regression cases
            "harness-surface-badges",
            "harness-running-badge",
            "harness-last-run-meta",
            "harness-schedule-form",
            "harness-sched-enabled",
            "harness-sched-cron",
            "harness-sched-tz",
            "harness-sched-mode",
            "harness-sched-timeout",
            "harness-sched-save-btn",
            "harness-sched-feedback",
            "harness-run-mode",
            "harness-run-now-btn",
            "harness-run-feedback",
            "harness-reg-form",
            "harness-reg-name",
            "harness-reg-domain",
            "harness-reg-message",
            "harness-reg-tool",
            "harness-reg-include",
            "harness-reg-exclude",
            "harness-reg-submit-btn",
            "harness-reg-tbody",
            # Section 3: Harness Proposals
            "harness-proposals-status-filter",
            "harness-proposals-counts",
            "harness-proposals-list",
        ):
            assert f'id="{required_id}"' in html_text, f"Missing UI element id={required_id}"

        # Overnight schedule checkbox must be OFF by default in HTML
        sched_cb = re.search(r'<input[^>]*id="harness-sched-enabled"[^>]*>', html_text)
        assert sched_cb is not None
        assert "checked" not in sched_cb.group(0)

        for label in (
            "Experience Library",
            "Harness Optimizer",
            "Harness Surface",
            "Harness Proposal",
            "Chạy tối ưu ngay",
            "SOUL.md",
            "TOOL_GUIDANCE.md",
            "PLANNER.md",
            "REVIEWER.md",
        ):
            assert label in html_text, f"Missing label in UI HTML: {label}"

        # 2. JS wires tab loading, events, all API endpoints, 1-click chat capture, and proposal actions
        for expected_js in (
            'if (tabName === "experience") await loadExperienceTab();',
            "bindExperienceEvents();",
            "/api/v1/owner/experience/lessons",
            "/api/v1/owner/harness/status",
            "/api/v1/owner/harness/schedule",
            "/api/v1/owner/harness/run",
            "/api/v1/owner/harness/regression-cases",
            "/api/v1/owner/harness/proposals",
            "Ghi bài học",
            'source: "owner_chat"',
            "Approve & Apply",
            "Rollback 1-click",
            "security_invariants_ok",
            "unified_diff",
            "/approve",
            "/reject",
            "/rollback",
            'method: "PUT"',
            'method: "DELETE"',
            'e.key !== "Escape"',
            "closeChatLessonModal()",
        ):
            assert expected_js in js_text, f"Missing JS wiring: {expected_js}"

        # 3. XSS-safe rendering: diff rendered via textContent (never raw innerHTML of unified_diff),
        #    and all lesson / proposal / regression rendering escapes user text.
        exp_js_match = re.search(
            r"/\* ---------------- 13\. EXPERIENCE LIBRARY & HARNESS OPTIMIZER.*?function bindExperienceEvents\(\)",
            js_text,
            flags=re.DOTALL,
        )
        assert exp_js_match is not None, "Missing Section 13 in ui/app.js"
        exp_js = exp_js_match.group(0)
        assert ".textContent" in exp_js
        assert "unified_diff" in exp_js
        assert not re.search(r"\$\{\s*p\.unified_diff\s*\}", exp_js), "Raw unified_diff must never be interpolated into HTML"
        assert exp_js.count("escapeHtml(") >= 15

        # 4. CSS includes compact styling for chat capture action & proposal cards
        for css_token in (".msg-actions", ".proposal-card", ".code-block-diff"):
            assert css_token in css_text, f"Missing CSS rule: {css_token}"

        # 5. Zero glossary _Avoid_ terms in #tab-experience section
        tab_match = re.search(
            r'<section id="tab-experience".*?</section>',
            html_text,
            flags=re.DOTALL,
        )
        assert tab_match is not None
        exp_section_lower = tab_match.group(0).lower()
        for avoided in (
            "admin ui",
            "admin panel",
            "backoffice",
            "dashboard",
            "superuser",
            "auto-deploy prompt",
            "unreviewed self-edit",
            "live hotfix",
            "source code patch",
            "policy override",
            "runtime hack",
            "agent memory",
            "error log",
        ):
            assert avoided not in exp_section_lower, f"Avoided glossary term found: {avoided}"

    # 6. Validate JavaScript syntax via `node --check ui/app.js`
    node_bin = shutil.which("node")
    assert node_bin is not None, "node executable is required to validate ui/app.js syntax"
    proc = subprocess.run(
        [node_bin, "--check", str(repo_root / "ui" / "app.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"node --check ui/app.js failed: {proc.stderr}"


def test_experience_and_harness_end_to_end_owner_flow_and_auth_boundaries(tmp_path: Path) -> None:
    app = _create_test_app(tmp_path)
    prompts_dir = tmp_path / "prompts"
    original_guidance_bytes = (prompts_dir / "TOOL_GUIDANCE.md").read_bytes()

    with TestClient(app) as client:
        owner_headers, alice_headers = _bootstrap_owner_and_alice(client)
        impersonated_headers = {**owner_headers, "X-Act-As-User": "alice"}

        # 1. Direct-Owner-only auth boundary across Experience Library & Harness Optimizer APIs
        protected_calls: list[tuple[str, str, dict[str, Any] | None]] = [
            ("GET", "/api/v1/owner/experience/lessons", None),
            (
                "POST",
                "/api/v1/owner/experience/lessons",
                {
                    "domain": "desktop",
                    "cue": "click save",
                    "lesson": "Capture snapshot first",
                    "source": "owner_chat",
                },
            ),
            ("GET", "/api/v1/owner/harness/status", None),
            ("PUT", "/api/v1/owner/harness/schedule", {"enabled": False}),
            ("POST", "/api/v1/owner/harness/run", {"mode": "dry_run_mock"}),
            ("GET", "/api/v1/owner/harness/proposals", None),
            ("GET", "/api/v1/owner/harness/regression-cases", None),
            (
                "POST",
                "/api/v1/owner/harness/regression-cases",
                {"name": "case1", "user_message": "hello"},
            ),
        ]
        for method, path, payload in protected_calls:
            unauth = client.request(method, path, json=payload)
            assert unauth.status_code == 401, f"Expected 401 for {method} {path}"
            non_owner = client.request(method, path, headers=alice_headers, json=payload)
            assert non_owner.status_code == 403, f"Expected 403 non-Owner for {method} {path}"
            impersonated = client.request(method, path, headers=impersonated_headers, json=payload)
            assert impersonated.status_code == 403, f"Expected 403 impersonated for {method} {path}"

        # 2. 1-click chat lesson capture (source="owner_chat", status="pending")
        cap_res = client.post(
            "/api/v1/owner/experience/lessons",
            headers=owner_headers,
            json={
                "domain": "desktop",
                "cue": "Click Save button in Notepad",
                "lesson": "Always run desktop_snapshot before calling desktop_click.",
                "evidence": "Assistant tried stale ref and needed a fresh snapshot.",
                "source": "owner_chat",
                "status": "pending",
            },
        )
        assert cap_res.status_code == 201
        captured = cap_res.json()["lesson"]
        lesson_id = captured["lesson_id"]
        assert captured["source"] == "owner_chat"
        assert captured["status"] == "pending"

        # 3. Inline edit lesson
        edit_res = client.put(
            f"/api/v1/owner/experience/lessons/{lesson_id}",
            headers=owner_headers,
            json={
                "lesson": "Always call desktop_snapshot to refresh UI refs before desktop_click.",
            },
        )
        assert edit_res.status_code == 200
        assert "refresh UI refs" in edit_res.json()["lesson"]["lesson"]

        # 4. Approve lesson
        appr_lesson = client.post(
            f"/api/v1/owner/experience/lessons/{lesson_id}/approve",
            headers=owner_headers,
            json={"reason": "Verified in Owner Console"},
        )
        assert appr_lesson.status_code == 200
        assert appr_lesson.json()["lesson"]["status"] == "active"

        listed = client.get(
            "/api/v1/owner/experience/lessons",
            headers=owner_headers,
            params={"status": "active", "domain": "desktop"},
        )
        assert listed.status_code == 200
        assert listed.json()["counts"]["active"] == 1
        assert len(listed.json()["lessons"]) == 1

        # Create + reject + delete secondary lesson
        rej_create = client.post(
            "/api/v1/owner/experience/lessons",
            headers=owner_headers,
            json={
                "domain": "general",
                "cue": "temporary noise",
                "lesson": "Discard me",
                "source": "owner_manual",
            },
        )
        assert rej_create.status_code == 201
        rej_id = rej_create.json()["lesson"]["lesson_id"]
        assert (
            client.post(f"/api/v1/owner/experience/lessons/{rej_id}/reject", headers=owner_headers).status_code
            == 200
        )
        assert (
            client.delete(f"/api/v1/owner/experience/lessons/{rej_id}", headers=owner_headers).status_code
            == 200
        )

        # 5. Harness Optimizer status & schedule default OFF
        st_res = client.get("/api/v1/owner/harness/status", headers=owner_headers)
        assert st_res.status_code == 200
        st_body = st_res.json()
        assert st_body["config"]["enabled"] is False
        assert st_body["running"] is False
        surface_names = {item["filename"] for item in st_body["surface_files"]}
        assert surface_names == {"SOUL.md", "TOOL_GUIDANCE.md", "PLANNER.md", "REVIEWER.md"}

        sched_res = client.put(
            "/api/v1/owner/harness/schedule",
            headers=owner_headers,
            json={
                "enabled": True,
                "cron_expr": "30 2 * * *",
                "timezone": "Asia/Ho_Chi_Minh",
                "mode": "dry_run_mock",
                "timeout_seconds": 240,
            },
        )
        assert sched_res.status_code == 200
        assert sched_res.json()["config"]["enabled"] is True
        assert sched_res.json()["config"]["cron_expr"] == "30 2 * * *"

        # 6. Add custom regression case
        reg_res = client.post(
            "/api/v1/owner/harness/regression-cases",
            headers=owner_headers,
            json={
                "name": "Notepad snapshot rule",
                "domain": "desktop",
                "user_message": "Click Save in Notepad",
                "expected_tool": "desktop_snapshot",
                "must_include": "desktop_snapshot",
                "must_not_include": "guess fake ref",
            },
        )
        assert reg_res.status_code == 201
        case_id = reg_res.json()["case"]["case_id"]
        assert client.get("/api/v1/owner/harness/regression-cases", headers=owner_headers).json()["count"] == 1

        # 7. Run optimizer (dry_run_mock) and inspect proposal before->after & unified diff
        run_res = client.post(
            "/api/v1/owner/harness/run",
            headers=owner_headers,
            json={"mode": "dry_run_mock"},
        )
        assert run_res.status_code == 201
        prop = run_res.json()["proposal"]
        prop_id = prop["proposal_id"]
        assert prop["status"] == "pending_review"
        assert prop["security_invariants_ok"] is True
        assert "TOOL_GUIDANCE.md" in prop["target_files"]
        assert "+++ b/prompts/TOOL_GUIDANCE.md" in prop["unified_diff"]
        assert prop["baseline_score"]["regression_passed"] == 0
        assert prop["probe_score"]["regression_passed"] == 1
        # Real file untouched before approval
        assert (prompts_dir / "TOOL_GUIDANCE.md").read_bytes() == original_guidance_bytes

        props_list = client.get("/api/v1/owner/harness/proposals", headers=owner_headers)
        assert props_list.status_code == 200
        assert props_list.json()["counts"]["pending_review"] == 1

        # 8. Approve & Apply proposal
        apply_res = client.post(
            f"/api/v1/owner/harness/proposals/{prop_id}/approve",
            headers=owner_headers,
            json={"reason": "Approved via Owner Console UI flow"},
        )
        assert apply_res.status_code == 200
        assert apply_res.json()["proposal"]["status"] == "applied"
        assert (prompts_dir / "TOOL_GUIDANCE.md").read_bytes() != original_guidance_bytes

        # 9. Rollback 1-click restores exact original file
        rb_res = client.post(
            f"/api/v1/owner/harness/proposals/{prop_id}/rollback",
            headers=owner_headers,
            json={"reason": "Rollback 1-click verification"},
        )
        assert rb_res.status_code == 200
        assert rb_res.json()["proposal"]["status"] == "rolled_back"
        assert (prompts_dir / "TOOL_GUIDANCE.md").read_bytes() == original_guidance_bytes

        # 10. Delete regression case & verify Ed25519 receipt chain
        del_reg = client.delete(
            f"/api/v1/owner/harness/regression-cases/{case_id}",
            headers=owner_headers,
        )
        assert del_reg.status_code == 200
        assert del_reg.json()["deleted"] is True

        receipts = client.get("/api/v1/owner/receipts", headers=owner_headers)
        assert receipts.status_code == 200
        assert receipts.json()["verification"]["valid"] is True
