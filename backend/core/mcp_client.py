"""SewaSetu Citizen & Officer SSE MCP Client with 8s timeout, event-loop safety, and SQLite fallback."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import re
import time
from typing import Any, Callable, Coroutine, TypeVar
import uuid

from mcp import ClientSession
from mcp.client.sse import sse_client

from backend.config import Settings, get_settings
from backend.core.fsm import SqliteMcpGateway
from backend.core.models import (
    ApplyPensionInput,
    CheckStatusInput,
    McpCallTrace,
    SewaSetuApplication,
    mask_bank_account,
)
from backend.db import Database, utc_now_iso

_T = TypeVar("_T")
_AADHAAR_INLINE_RE = re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b")
_APP_ID_TOKEN_RE = re.compile(r"\b(SSP\d+|SS-[A-Z0-9-]+)\b")
_STATUS_TOKEN_RE = re.compile(
    r"\b(PENDING|UNDER_VERIFICATION|DEEMED_APPROVED|APPROVED|REJECTED|WITHDRAWN)\b",
    re.IGNORECASE,
)


def parse_list_applications_raw_text(raw_text: str) -> list[dict[str, Any]]:
    """Parse multi-line SewaSetu list_my_applications text into structured application dicts."""
    clean = (raw_text or "").strip()
    if not clean:
        return []

    blocks: list[list[str]] = []
    current_block: list[str] = []

    for raw_line in clean.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        has_app_id = bool(_APP_ID_TOKEN_RE.search(line))
        has_bullet_record = bool(
            re.match(r"^(?:[-•*]|\d+[.)])\s+.*?\(ID:\s*\d+\)", line, re.IGNORECASE)
        )
        if has_app_id or has_bullet_record:
            if current_block:
                blocks.append(current_block)
            current_block = [line]
        elif current_block:
            current_block.append(line)

    if current_block:
        blocks.append(current_block)

    applications: list[dict[str, Any]] = []
    for blk in blocks:
        header = blk[0]
        joined_blk = "\n".join(blk)
        id_m = _APP_ID_TOKEN_RE.search(header) or re.search(
            r"\bID[:\s]+([A-Z0-9-]+)", header, re.IGNORECASE
        )
        if not id_m:
            continue
        app_id = id_m.group(1)

        status_m = _STATUS_TOKEN_RE.search(joined_blk)
        status = status_m.group(1).upper() if status_m else "PENDING"

        rec_m = re.search(r"\(ID:\s*(\d+)\)", joined_blk, re.IGNORECASE)
        scheme_m = re.search(r"(?im)^\s*Scheme:\s*(.+?)\s*$", joined_blk)
        applicant_m = re.search(r"(?im)^\s*Applicant(?:\s*Name)?:\s*(.+?)\s*$", joined_blk)
        submitted_m = re.search(r"(?im)^\s*Submitted(?:\s*at)?:\s*(.+?)\s*$", joined_blk)
        block_m = re.search(r"\bBlock:\s*([^,\n|]+)", joined_blk, re.IGNORECASE)
        village_m = re.search(r"\bVillage:\s*([^,\n|]+)", joined_blk, re.IGNORECASE)

        scheme_name = scheme_m.group(1).strip() if scheme_m else ""
        if not scheme_name and "|" in header:
            for part in (p.strip(" •-*") for p in header.split("|")):
                if (
                    part
                    and app_id not in part
                    and not _STATUS_TOKEN_RE.fullmatch(part)
                    and not re.fullmatch(r"ID:\s*\d+", part, re.IGNORECASE)
                ):
                    scheme_name = part
                    break

        entry: dict[str, Any] = {
            "application_id": app_id,
            "status": status,
        }
        if rec_m:
            entry["record_id"] = rec_m.group(1)
        if scheme_name:
            entry["scheme_name_en"] = scheme_name
        if applicant_m:
            entry["applicant_name"] = applicant_m.group(1).strip()
        if submitted_m:
            entry["submitted_at"] = submitted_m.group(1).strip()
        if block_m:
            entry["block"] = block_m.group(1).strip()
        if village_m:
            entry["village"] = village_m.group(1).strip()

        applications.append(entry)

    return applications


def _run_coro_safely(coro_factory: Callable[[], Coroutine[Any, Any, _T]]) -> _T:
    """Execute an async coroutine safely from both sync contexts and running event loops."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_factory())

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(lambda: asyncio.run(coro_factory()))
        return future.result(timeout=12.0)


def _sanitize_trace_value(key: str, value: Any) -> Any:
    """Recursively mask sensitive PII fields inside MCP request/response trace payloads."""
    lower_key = (key or "").lower()
    if isinstance(value, dict):
        return {k: _sanitize_trace_value(k, v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_trace_value(key, item) for item in value]

    if "password" in lower_key:
        return "********"
    if "bank_account" in lower_key or lower_key == "account":
        return mask_bank_account(str(value))
    if any(tok in lower_key for tok in ("aadhaar", "aadhar", "ekyc", "uid")):
        return "[Aadhaar Redacted]"

    if isinstance(value, str):
        return _AADHAAR_INLINE_RE.sub("[Aadhaar Redacted]", value)
    return value


def sanitize_trace_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a PII-safe copy of a JSON payload for Judge MCP Inspector logs."""
    return {k: _sanitize_trace_value(k, v) for k, v in payload.items()}


def _parse_mcp_call_result(call_result: Any) -> dict[str, Any]:
    """Normalize MCP CallToolResult content into a structured Python dictionary."""
    structured = getattr(call_result, "structuredContent", None)
    text_parts: list[str] = []
    for item in getattr(call_result, "content", []) or []:
        txt = getattr(item, "text", None)
        if txt is not None:
            text_parts.append(str(txt))

    joined = "\n".join(text_parts).strip()

    # Check structuredContent.result first (FastMCP servers wrap string returns in {"result": ...})
    if isinstance(structured, dict):
        inner = structured.get("result")
        if isinstance(inner, str):
            joined = inner.strip() or joined
        elif isinstance(inner, dict):
            return dict(inner)
        elif structured:
            return dict(structured)

    if joined:
        try:
            parsed = json.loads(joined)
            if isinstance(parsed, dict):
                return parsed
            if isinstance(parsed, list):
                return {"items": parsed, "count": len(parsed)}
        except json.JSONDecodeError:
            pass

        result_dict: dict[str, Any] = {"raw_text": joined}
        # Extract application ID or status tokens when server returns human-readable string
        id_match = re.search(
            r"(?:application\s*(?:id|number|no)?[:#\s-]+)([A-Z0-9-]+|\d+)",
            joined,
            re.IGNORECASE,
        ) or _APP_ID_TOKEN_RE.search(joined)
        if id_match:
            result_dict["application_id"] = id_match.group(1)
        status_match = _STATUS_TOKEN_RE.search(joined)
        if status_match:
            result_dict["status"] = status_match.group(1).upper()
        return result_dict

    return {"raw_text": ""}


class SewaSetuMcpClient:
    """Live SewaSetu Citizen & Officer SSE MCP client with 8s timeout and SQLite fallback."""

    def __init__(
        self,
        db: Database,
        settings: Settings | None = None,
        timeout_seconds: float = 8.0,
    ) -> None:
        self.db = db
        self.settings = settings or get_settings()
        self.timeout_seconds = timeout_seconds
        self.fallback = SqliteMcpGateway(db)

    def _call_sse_tool(
        self,
        url: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        """Invoke a remote MCP SSE tool with strict 8-second timeout and event-loop safety."""

        async def _invoke() -> tuple[dict[str, Any], bool]:
            async with sse_client(
                url,
                timeout=self.timeout_seconds,
                sse_read_timeout=self.timeout_seconds,
            ) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    tools_result = await session.list_tools()
                    available = {t.name for t in tools_result.tools}
                    if tool_name not in available:
                        raise RuntimeError(
                            f"Tool {tool_name!r} is not exposed by MCP server at {url}"
                        )
                    call_result = await session.call_tool(tool_name, arguments=arguments)
                    is_err = bool(getattr(call_result, "isError", False))
                    parsed = _parse_mcp_call_result(call_result)
                    return parsed, not is_err

        return _run_coro_safely(
            lambda: asyncio.wait_for(_invoke(), timeout=self.timeout_seconds)
        )

    def apply_for_pension(
        self,
        payload: ApplyPensionInput,
        *,
        session_id: str,
        scheme_id: str,
        scheme_name_en: str,
        state: str,
    ) -> tuple[dict[str, Any], McpCallTrace]:
        """Submit validated pension application to live Citizen MCP or SQLite simulator."""
        if not self.settings.mcp_live:
            return self.fallback.apply_for_pension(
                payload,
                session_id=session_id,
                scheme_id=scheme_id,
                scheme_name_en=scheme_name_en,
                state=state,
            )

        start = time.perf_counter()
        now = utc_now_iso()
        args = payload.to_mcp_payload()
        try:
            parsed, ok = self._call_sse_tool(
                self.settings.effective_citizen_mcp_url,
                "apply_for_pension",
                args,
            )
            if not ok:
                raise RuntimeError(parsed.get("raw_text", "Remote MCP returned error"))

            app_id = str(
                parsed.get("application_id")
                or parsed.get("app_id")
                or f"SS-LIVE-{datetime.now().year}-{uuid.uuid4().hex[:6].upper()}"
            )
            parsed.setdefault("application_id", app_id)
            parsed.setdefault("status", "PENDING")

            # Mirror masked record in SQLite for offline PDF / audit resilience
            if self.db.get_sewasetu_application(app_id) is None:
                self.db.create_sewasetu_application(
                    SewaSetuApplication(
                        application_id=app_id,
                        session_id=session_id,
                        mobile=payload.mobile,
                        scheme_id=scheme_id,
                        scheme_name_en=scheme_name_en,
                        applicant_name=payload.name,
                        dob=payload.dob,
                        gender=payload.gender,
                        marital_status=payload.marital_status,
                        husband_name=payload.husband_name,
                        state=state,
                        block=payload.block,
                        village=payload.village,
                        bank_account_masked=mask_bank_account(payload.bank_account),
                        ifsc=payload.ifsc,
                        ekyc_reference="[Aadhaar Redacted]",
                        status=str(parsed.get("status", "PENDING"))
                        if str(parsed.get("status", "PENDING"))
                        in {"PENDING", "UNDER_VERIFICATION", "APPROVED", "REJECTED"}
                        else "PENDING",
                        status_note_hi=f"आवेदन संख्या {app_id} SewaSetu पोर्टल पर दर्ज हो गया है।",
                        submitted_at=now,
                        updated_at=now,
                    )
                )

            elapsed = int((time.perf_counter() - start) * 1000)
            trace = McpCallTrace(
                session_id=session_id,
                tool_name="apply_for_pension",
                mode="live_mcp",
                request_payload=sanitize_trace_payload(args),
                response_payload=sanitize_trace_payload(parsed),
                success=True,
                latency_ms=elapsed,
                created_at=now,
            )
            return parsed, trace
        except Exception:
            return self.fallback.apply_for_pension(
                payload,
                session_id=session_id,
                scheme_id=scheme_id,
                scheme_name_en=scheme_name_en,
                state=state,
            )

    def check_status(
        self,
        query: CheckStatusInput,
        *,
        session_id: str,
    ) -> tuple[dict[str, Any], McpCallTrace]:
        """Check pension application status via live Citizen MCP or SQLite simulator."""
        if not self.settings.mcp_live:
            return self.fallback.check_status(query, session_id=session_id)

        start = time.perf_counter()
        now = utc_now_iso()
        args = {"mobile": query.mobile, "password": query.password}
        try:
            parsed, ok = self._call_sse_tool(
                self.settings.effective_citizen_mcp_url,
                "check_status",
                args,
            )
            if not ok:
                raise RuntimeError(parsed.get("raw_text", "Remote check_status error"))
            elapsed = int((time.perf_counter() - start) * 1000)
            trace = McpCallTrace(
                session_id=session_id,
                tool_name="check_status",
                mode="live_mcp",
                request_payload=sanitize_trace_payload(args),
                response_payload=sanitize_trace_payload(parsed),
                success=True,
                latency_ms=elapsed,
                created_at=now,
            )
            return parsed, trace
        except Exception:
            return self.fallback.check_status(query, session_id=session_id)

    def list_my_applications(
        self,
        query: CheckStatusInput,
        *,
        session_id: str,
    ) -> tuple[dict[str, Any], McpCallTrace]:
        """List all citizen applications via live Citizen MCP or SQLite simulator."""
        if not self.settings.mcp_live:
            return self.fallback.list_my_applications(query, session_id=session_id)

        start = time.perf_counter()
        now = utc_now_iso()
        args = {"mobile": query.mobile, "password": query.password}
        try:
            parsed, ok = self._call_sse_tool(
                self.settings.effective_citizen_mcp_url,
                "list_my_applications",
                args,
            )
            if not ok:
                raise RuntimeError(
                    parsed.get("raw_text", "Remote list_my_applications error")
                )
            if "applications" not in parsed:
                items = parsed.get("items")
                if isinstance(items, list):
                    parsed["applications"] = items
                    parsed["count"] = len(items)
                else:
                    parsed_apps = parse_list_applications_raw_text(
                        str(parsed.get("raw_text") or "")
                    )
                    for item in parsed_apps:
                        local_rec = self.db.get_sewasetu_application(item["application_id"])
                        if local_rec is not None:
                            item.setdefault("scheme_name_en", local_rec.scheme_name_en)
                            item.setdefault("applicant_name", local_rec.applicant_name)
                            item.setdefault("block", local_rec.block)
                            item.setdefault("village", local_rec.village)
                            item.setdefault("status_note_hi", local_rec.status_note_hi)
                        item.setdefault("scheme_name_en", "Assam Pension Scheme")
                        item.setdefault(
                            "status_note_hi",
                            f"आवेदन संख्या {item['application_id']} की स्थिति '{item['status']}' है।",
                        )
                    parsed["applications"] = parsed_apps
                    parsed["count"] = len(parsed_apps)
            elapsed = int((time.perf_counter() - start) * 1000)
            trace = McpCallTrace(
                session_id=session_id,
                tool_name="list_my_applications",
                mode="live_mcp",
                request_payload=sanitize_trace_payload(args),
                response_payload=sanitize_trace_payload(parsed),
                success=True,
                latency_ms=elapsed,
                created_at=now,
            )
            return parsed, trace
        except Exception:
            return self.fallback.list_my_applications(query, session_id=session_id)

    def get_officer_pending_applications(
        self,
        *,
        block: str = "",
        limit: int = 50,
        offset: int = 0,
        session_id: str = "officer_inspector",
    ) -> tuple[dict[str, Any], McpCallTrace]:
        """Read-only Officer MCP inspector helper for pending review queue."""
        start = time.perf_counter()
        now = utc_now_iso()
        args = {"block": block, "limit": limit, "offset": offset}

        if self.settings.officer_mcp_live:
            try:
                parsed, ok = self._call_sse_tool(
                    self.settings.effective_officer_mcp_url,
                    "list_pending_applications",
                    args,
                )
                if ok:
                    elapsed = int((time.perf_counter() - start) * 1000)
                    trace = McpCallTrace(
                        session_id=session_id,
                        tool_name="list_pending_applications",
                        mode="live_mcp",
                        request_payload=args,
                        response_payload=sanitize_trace_payload(parsed),
                        success=True,
                        latency_ms=elapsed,
                        created_at=now,
                    )
                    return parsed, trace
            except Exception:
                pass

        # SQLite fallback for Officer pending queue
        all_apps = self.db.list_sewasetu_applications()
        filtered = [
            a
            for a in all_apps
            if a.status in {"PENDING", "UNDER_VERIFICATION"}
            and (not block or a.block.lower() == block.strip().lower())
        ]
        page = filtered[offset : offset + limit]
        resp_payload = {
            "count": len(filtered),
            "applications": [
                {
                    "application_id": a.application_id,
                    "applicant_name": a.applicant_name,
                    "scheme_name_en": a.scheme_name_en,
                    "block": a.block,
                    "village": a.village,
                    "status": a.status,
                    "submitted_at": a.submitted_at,
                }
                for a in page
            ],
        }
        elapsed = int((time.perf_counter() - start) * 1000)
        trace = McpCallTrace(
            session_id=session_id,
            tool_name="list_pending_applications",
            mode="sqlite_simulator",
            request_payload=args,
            response_payload=resp_payload,
            success=True,
            latency_ms=elapsed,
            created_at=now,
        )
        return resp_payload, trace

    def get_officer_statistics(
        self,
        *,
        block: str = "",
    ) -> dict[str, Any]:
        """Read-only Officer MCP statistics helper with safe SQLite fallback."""
        start = time.perf_counter()
        args = {"block": block}

        if self.settings.officer_mcp_live:
            try:
                parsed, ok = self._call_sse_tool(
                    self.settings.effective_officer_mcp_url,
                    "get_statistics",
                    args,
                )
                if ok:
                    sanitized = sanitize_trace_payload(parsed)
                    raw_txt = sanitized.get("raw_text")
                    if isinstance(raw_txt, str) and "total" not in sanitized:
                        by_st: dict[str, int] = {}
                        for st_key, st_cnt in re.findall(
                            r"([A-Z_]{3,}):\s*(\d+)", raw_txt
                        ):
                            by_st[st_key] = int(st_cnt)
                        tot_m = re.search(r"Total:\s*(\d+)", raw_txt, re.IGNORECASE)
                        if by_st:
                            sanitized["by_status"] = by_st
                        sanitized["total"] = (
                            int(tot_m.group(1)) if tot_m else sum(by_st.values())
                        )
                    return {
                        "mode": "live_mcp",
                        "tool_name": "get_statistics",
                        "block": block,
                        "stats": sanitized,
                        "latency_ms": int((time.perf_counter() - start) * 1000),
                    }
            except Exception:
                pass

        all_apps = self.db.list_sewasetu_applications()
        if block.strip():
            all_apps = [
                a for a in all_apps if a.block.lower() == block.strip().lower()
            ]
        by_status: dict[str, int] = {}
        by_block: dict[str, int] = {}
        for app in all_apps:
            by_status[app.status] = by_status.get(app.status, 0) + 1
            by_block[app.block] = by_block.get(app.block, 0) + 1

        return {
            "mode": "sqlite_simulator",
            "tool_name": "get_statistics",
            "block": block,
            "stats": {
                "total": len(all_apps),
                "by_status": by_status,
                "by_block": by_block,
            },
            "latency_ms": int((time.perf_counter() - start) * 1000),
        }
