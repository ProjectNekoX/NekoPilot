"""Loopback-only Local Admin Control Plane API (127.0.0.1:8766) for Wails Desktop Client."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.parse import urlencode

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from nekopilot.runtime import RuntimeState
from nekopilot.security.auth import verify_admin_secret
from nekopilot.security.device_trust import PendingApproval
from nekopilot.security.gui_guard import GuiGuard


def create_admin_app(runtime: RuntimeState) -> Starlette:
    """Build the isolated loopback-only Admin API Starlette application."""

    def _auth_guard(request: Request) -> JSONResponse | None:
        # Reject requests carrying reverse-proxy forwarding headers
        if request.headers.get("x-forwarded-for") or request.headers.get("cf-connecting-ip"):
            return JSONResponse(
                {"error": "ADMIN_PROXY_FORBIDDEN"},
                status_code=403,
            )
        # Anti-DNS-rebinding Host & Origin check: Admin Plane only serves loopback / Wails desktop callers
        from urllib.parse import urlparse as _urlparse
        from nekopilot.security.browser_guard import is_loopback_or_unspecified_host

        raw_host = (request.headers.get("host") or "").strip().lower()
        if raw_host:
            host_only = raw_host.split(":", 1)[0] if not raw_host.startswith("[") else raw_host.split("]", 1)[0].lstrip("[")
            if host_only not in ("testserver", "testclient") and not is_loopback_or_unspecified_host(host_only):
                return JSONResponse(
                    {"error": "ADMIN_HOST_FORBIDDEN"},
                    status_code=403,
                )
        raw_origin = (request.headers.get("origin") or "").strip()
        if raw_origin:
            parsed_origin = _urlparse(raw_origin)
            orig_scheme = (parsed_origin.scheme or "").lower()
            orig_host = (parsed_origin.hostname or "").lower()
            if orig_scheme != "wails" and not is_loopback_or_unspecified_host(orig_host):
                return JSONResponse(
                    {"error": "ADMIN_ORIGIN_FORBIDDEN"},
                    status_code=403,
                )
        if not verify_admin_secret(request.headers.get("x-admin-secret")):
            return JSONResponse(
                {"error": "ADMIN_UNAUTHORIZED"},
                status_code=401,
            )
        return None

    async def health(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        return JSONResponse(runtime.snapshot_health())

    async def panic(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        reason = "Triggered by Wails Desktop Panic Switch"
        try:
            body = await request.json()
            if isinstance(body, dict) and body.get("reason"):
                reason = str(body["reason"])
        except Exception:
            pass
        result = runtime.trigger_panic(reason=reason)
        return JSONResponse(result)

    async def resume(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        return JSONResponse(runtime.resume_from_panic())

    async def add_allowed_host(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        host = str(body.get("host", "")).strip()
        if not host:
            return JSONResponse({"error": "MISSING_HOST"}, status_code=400)
        runtime.add_dynamic_host(host)
        return JSONResponse({"allowed_hosts": sorted(runtime.effective_allowed_hosts())})

    async def set_ui_theme(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        theme = str(body.get("theme", "light")).strip().lower()
        from nekopilot.modules.gui_indicator import set_gui_indicator_theme

        applied = set_gui_indicator_theme(theme, cache_dir=runtime.cache_dir)
        return JSONResponse({"theme": applied})

    async def vision_reload(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        from nekopilot.modules.image_utils import reload_vision_bridge_from_dotenv

        env_dir = runtime.config_path.parent if runtime.config_path is not None else runtime.config.base_dir
        env_path = env_dir / ".env"
        status = reload_vision_bridge_from_dotenv(env_path)
        runtime.audit.record_sync(
            client_id="admin",
            module="security",
            tool="vision_bridge_reload",
            args={
                "provider": status["provider"],
                "model": status["model"],
                "configured": status["configured"],
            },
            decision="ALLOW",
            status="OK",
            duration_ms=0.0,
            message=(
                f"Hot-reloaded Vision Bridge config ({status['provider']} / {status['model']}, "
                f"configured={status['configured']})."
            ),
        )
        return JSONResponse(status)

    async def vision_test(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
            if not isinstance(body, dict):
                body = {}
        except Exception:
            body = {}
        from nekopilot.modules.image_utils import test_vision_bridge_connection

        res = await asyncio.to_thread(
            test_vision_bridge_connection,
            provider=str(body.get("provider", "") or ""),
            base_url=str(body.get("base_url", "") or ""),
            api_key=str(body.get("api_key", "") or ""),
            model=str(body.get("model", "") or ""),
            timeout_sec=20.0,
        )
        return JSONResponse(res)

    async def vision_models(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
            if not isinstance(body, dict):
                body = {}
        except Exception:
            body = {}
        from nekopilot.modules.image_utils import list_vision_bridge_models

        res = await asyncio.to_thread(
            list_vision_bridge_models,
            provider=str(body.get("provider", "") or ""),
            base_url=str(body.get("base_url", "") or ""),
            api_key=str(body.get("api_key", "") or ""),
            timeout_sec=15.0,
        )
        return JSONResponse(res)

    async def discover_windows(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        guard = GuiGuard(runtime.config)
        discovered = await asyncio.to_thread(guard.discover_all_windows)
        windows = [w.to_dict() for w in discovered]
        return JSONResponse({"windows": windows})

    async def oauth_state(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        return JSONResponse(runtime.oauth.snapshot_admin_state(device_trust=runtime.device_trust))

    async def oauth_rotate_passcode(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        runtime.oauth.rotate_passcode(keep_grace=False)
        runtime.audit.record_sync(
            client_id="admin",
            module="security",
            tool="oauth_rotate_passcode",
            args={},
            decision="ALLOW",
            status="ROTATED",
            duration_ms=0.0,
            message="Rotated OAuth 6-digit approval passcode from desktop console.",
        )
        return JSONResponse(runtime.oauth.snapshot_admin_state(device_trust=runtime.device_trust))

    async def oauth_revoke(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        token_id = str(body.get("token_id", "")).strip()
        if not token_id:
            return JSONResponse({"error": "MISSING_TOKEN_ID"}, status_code=400)
        revoked = runtime.oauth.revoke_by_id(token_id)
        if revoked:
            runtime.audit.record_sync(
                client_id="admin",
                module="security",
                tool="oauth_revoke",
                args={"token_id": token_id},
                decision="DENY",
                status="REVOKED",
                duration_ms=0.0,
                message=f"Revoked OAuth session {token_id} from desktop console.",
            )
        return JSONResponse({"revoked": revoked, "token_id": token_id})

    def _build_oauth_approve_url(req: PendingApproval) -> str:
        p = req.oauth_payload
        if not p or not p.get("client_id") or not p.get("redirect_uri"):
            return ""
        auth_code = runtime.oauth.create_auth_code(
            client_id=str(p["client_id"]),
            redirect_uri=str(p["redirect_uri"]),
            code_challenge=str(p.get("code_challenge", "")),
            code_challenge_method=str(p.get("code_challenge_method", "S256")),
            allowed_modules=list(
                p.get("allowed_modules") or runtime.config.modules.enabled_module_names()
            ),
            device_key=req.device_key,
        )
        q = {"code": auth_code.code}
        if p.get("state"):
            q["state"] = str(p["state"])
        sep = "&" if "?" in str(p["redirect_uri"]) else "?"
        return f"{p['redirect_uri']}{sep}{urlencode(q)}"

    def _build_oauth_deny_url(req: PendingApproval) -> str:
        p = req.oauth_payload
        if not p or not p.get("redirect_uri"):
            return ""
        q = {
            "error": "access_denied",
            "error_description": "Local desktop user denied new device approval",
        }
        if p.get("state"):
            q["state"] = str(p["state"])
        sep = "&" if "?" in str(p["redirect_uri"]) else "?"
        return f"{p['redirect_uri']}{sep}{urlencode(q)}"

    async def devices_state(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        return JSONResponse(runtime.device_trust.snapshot_admin_state())

    async def devices_approve(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        approval_id = str(body.get("approval_id", "")).strip()
        if not approval_id:
            return JSONResponse({"error": "MISSING_APPROVAL_ID"}, status_code=400)
        req = runtime.device_trust.approve_pending(
            approval_id,
            oauth_code_builder=_build_oauth_approve_url,
        )
        if req is None:
            return JSONResponse(
                {"error": "APPROVAL_NOT_FOUND_OR_EXPIRED", "approval_id": approval_id},
                status_code=404,
            )
        runtime.audit.record_sync(
            client_id="admin",
            module="security",
            tool="device_trust",
            args={
                "approval_id": approval_id,
                "device_key": req.device_key,
                "label": req.label,
                "remote_ip": req.remote_ip,
            },
            decision="ALLOW",
            status="DEVICE_TRUSTED",
            duration_ms=0.0,
            message=f"Approved and trusted device '{req.label}' ({req.remote_ip}) from desktop console.",
        )
        return JSONResponse(
            {
                "approved": True,
                "approval": req.to_admin_dict(),
                "state": runtime.device_trust.snapshot_admin_state(),
            }
        )

    async def devices_deny(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        approval_id = str(body.get("approval_id", "")).strip()
        if not approval_id:
            return JSONResponse({"error": "MISSING_APPROVAL_ID"}, status_code=400)
        req = runtime.device_trust.deny_pending(
            approval_id,
            deny_url_builder=_build_oauth_deny_url,
        )
        if req is None:
            return JSONResponse(
                {"error": "APPROVAL_NOT_FOUND_OR_EXPIRED", "approval_id": approval_id},
                status_code=404,
            )
        runtime.audit.record_sync(
            client_id="admin",
            module="security",
            tool="device_trust",
            args={
                "approval_id": approval_id,
                "device_key": req.device_key,
                "label": req.label,
                "remote_ip": req.remote_ip,
            },
            decision="DENY",
            status="DEVICE_DENIED",
            duration_ms=0.0,
            message=f"Denied new device '{req.label}' ({req.remote_ip}) from desktop console.",
        )
        return JSONResponse(
            {
                "denied": True,
                "approval": req.to_admin_dict(),
                "state": runtime.device_trust.snapshot_admin_state(),
            }
        )

    async def devices_remove(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        device_key = str(body.get("device_key", "")).strip()
        if not device_key:
            return JSONResponse({"error": "MISSING_DEVICE_KEY"}, status_code=400)
        removed = runtime.device_trust.remove_trusted_device(device_key)
        revoked_tokens = runtime.oauth.revoke_by_device_key(device_key) if removed else 0
        if removed:
            runtime.audit.record_sync(
                client_id="admin",
                module="security",
                tool="device_trust",
                args={"device_key": device_key, "revoked_tokens": revoked_tokens},
                decision="DENY",
                status="DEVICE_REVOKED",
                duration_ms=0.0,
                message=f"Removed trusted device '{device_key}' (revoked {revoked_tokens} OAuth sessions).",
            )
        return JSONResponse(
            {
                "removed": removed,
                "device_key": device_key,
                "revoked_tokens": revoked_tokens,
                "state": runtime.device_trust.snapshot_admin_state(),
            }
        )

    async def devices_rename(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        device_key = str(body.get("device_key", "")).strip()
        if not device_key:
            return JSONResponse({"error": "MISSING_DEVICE_KEY"}, status_code=400)
        alias = str(body.get("alias", ""))
        dev = runtime.device_trust.rename_trusted_device(device_key, alias)
        if dev is None:
            return JSONResponse(
                {"error": "DEVICE_NOT_FOUND", "device_key": device_key},
                status_code=404,
            )
        runtime.audit.record_sync(
            client_id="admin",
            module="security",
            tool="device_trust",
            args={"device_key": device_key, "device_id": dev.machine_id, "alias": dev.alias},
            decision="ALLOW",
            status="DEVICE_RENAMED",
            duration_ms=0.0,
            message=f"Updated alias for device '{dev.machine_id}' to '{dev.alias or '(cleared)'}'.",
        )
        return JSONResponse(
            {
                "renamed": True,
                "device_key": device_key,
                "alias": dev.alias,
                "state": runtime.device_trust.snapshot_admin_state(),
            }
        )

    async def audit_dates(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        return JSONResponse(
            {
                "today": runtime.audit.today_str(),
                "dates": runtime.audit.list_dates(),
            }
        )

    async def audit_recent(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            limit = int(request.query_params.get("limit", "100"))
        except ValueError:
            limit = 100
        limit = max(1, min(limit, 2000))
        module = request.query_params.get("module") or None
        decision = request.query_params.get("decision") or None
        date_str = request.query_params.get("date") or None
        try:
            events = await asyncio.to_thread(
                runtime.audit.recent,
                limit=limit,
                module=module,
                decision=decision,
                date=date_str,
            )
        except ValueError as exc:
            return JSONResponse({"error": "INVALID_DATE", "detail": str(exc)}, status_code=400)
        today = runtime.audit.today_str()
        return JSONResponse(
            {
                "events": events,
                "date": (date_str or today),
                "today": today,
            }
        )

    async def changes_recent(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            limit = int(request.query_params.get("limit", "100"))
        except ValueError:
            limit = 100
        limit = max(1, min(limit, 200))
        return JSONResponse({"changes": runtime.changes.list_changes(limit=limit)})

    async def changes_diff(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        change_id = str(request.query_params.get("id", "")).strip()
        if not change_id:
            return JSONResponse({"error": "MISSING_CHANGE_ID"}, status_code=400)
        diff_data = await asyncio.to_thread(runtime.changes.get_diff, change_id)
        if diff_data is None:
            return JSONResponse({"error": "CHANGE_NOT_FOUND", "id": change_id}, status_code=404)
        return JSONResponse(diff_data)

    async def changes_rollback(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        change_id = str(body.get("id", "")).strip()
        if not change_id:
            return JSONResponse({"error": "MISSING_CHANGE_ID"}, status_code=400)
        try:
            res = await asyncio.to_thread(runtime.changes.rollback_change, change_id)
        except KeyError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        except (ValueError, FileNotFoundError, FileExistsError, PermissionError, OSError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        runtime.audit.record_sync(
            client_id="admin",
            module="filesystem",
            tool="change_rollback",
            args={"id": change_id, "path": res["record"].get("path", "")},
            decision="ALLOW",
            status="ROLLED_BACK",
            duration_ms=0.0,
            message=res.get("detail", f"Rolled back file change {change_id}."),
        )
        return JSONResponse(res)

    async def changes_review(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        change_id = str(body.get("id", "")).strip()
        if not change_id:
            return JSONResponse({"error": "MISSING_CHANGE_ID"}, status_code=400)
        reviewed = bool(body.get("reviewed", True))
        try:
            res = runtime.changes.review_change(change_id, reviewed=reviewed)
        except KeyError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        runtime.audit.record_sync(
            client_id="admin",
            module="filesystem",
            tool="change_review",
            args={"id": change_id, "path": res["record"].get("path", ""), "reviewed": reviewed},
            decision="ALLOW",
            status="REVIEWED" if reviewed else "UNREVIEWED",
            duration_ms=0.0,
            message=res.get("detail", ""),
        )
        return JSONResponse(res)

    async def changes_review_all(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        res = runtime.changes.review_all_pending()
        if res.get("reviewed_count", 0) > 0:
            runtime.audit.record_sync(
                client_id="admin",
                module="filesystem",
                tool="change_review_all",
                args={"reviewed_count": res["reviewed_count"]},
                decision="ALLOW",
                status="REVIEWED_ALL",
                duration_ms=0.0,
                message=res.get("detail", ""),
            )
        return JSONResponse(res)

    async def trash_list(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        roots = runtime.config.resolved_allowed_roots()
        items = await asyncio.to_thread(runtime.changes.list_trash_items, roots)
        return JSONResponse({"items": items})

    async def trash_restore(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        trash_path = str(body.get("trash_path", "")).strip()
        if not trash_path:
            return JSONResponse({"error": "MISSING_TRASH_PATH"}, status_code=400)
        roots = runtime.config.resolved_allowed_roots()
        from nekopilot.security.path_guard import PathGuard

        try:
            res = await asyncio.to_thread(
                runtime.changes.restore_trash_item,
                trash_path,
                roots,
                path_guard=PathGuard(runtime.config),
            )
        except PermissionError as exc:
            return JSONResponse({"error": str(exc)}, status_code=403)
        except FileNotFoundError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        except (ValueError, FileExistsError, OSError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        runtime.audit.record_sync(
            client_id="admin",
            module="filesystem",
            tool="trash_restore",
            args={"original_path": res["original_path"]},
            decision="ALLOW",
            status="RESTORED",
            duration_ms=0.0,
            message=f"Restored soft-deleted file to {res['original_path']}.",
        )
        return JSONResponse(res)

    async def trash_delete(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        trash_path = str(body.get("trash_path", "")).strip()
        if not trash_path:
            return JSONResponse({"error": "MISSING_TRASH_PATH"}, status_code=400)
        roots = runtime.config.resolved_allowed_roots()
        try:
            res = await asyncio.to_thread(runtime.changes.delete_trash_item, trash_path, roots)
        except PermissionError as exc:
            return JSONResponse({"error": str(exc)}, status_code=403)
        except FileNotFoundError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        except OSError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        runtime.audit.record_sync(
            client_id="admin",
            module="filesystem",
            tool="trash_delete",
            args={"trash_path": res["trash_path"], "freed_bytes": res["freed_bytes"]},
            decision="ALLOW",
            status="DELETED",
            duration_ms=0.0,
            message=f"Permanently deleted trash item ({res['freed_bytes']} bytes freed).",
        )
        return JSONResponse(res)

    async def trash_empty(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        roots = runtime.config.resolved_allowed_roots()
        res = await asyncio.to_thread(runtime.changes.empty_trash, roots)
        if res["removed_items"] > 0:
            runtime.audit.record_sync(
                client_id="admin",
                module="filesystem",
                tool="trash_empty",
                args={
                    "removed_items": res["removed_items"],
                    "freed_bytes": res["freed_bytes"],
                    "skipped_items": res["skipped_items"],
                },
                decision="ALLOW",
                status="EMPTIED",
                duration_ms=0.0,
                message=(
                    f"Emptied trash: {res['removed_items']} item(s) permanently deleted "
                    f"({res['freed_bytes']} bytes freed)."
                ),
            )
        return JSONResponse(res)

    async def audit_stream(request: Request):
        if err := _auth_guard(request):
            return err

        audit_queue = runtime.audit.subscribe()
        device_queue = runtime.device_trust.subscribe()
        shutdown_ev = runtime.register_shutdown_event()

        async def event_generator():
            audit_task: asyncio.Task[dict[str, Any]] | None = None
            device_task: asyncio.Task[dict[str, Any]] | None = None
            shutdown_task: asyncio.Task[bool] | None = None
            try:
                if runtime.is_shutting_down:
                    return
                # Send an initial hello event with health snapshot
                init_payload = json.dumps(runtime.snapshot_health(), ensure_ascii=False)
                yield f"event: health\ndata: {init_payload}\n\n"
                shutdown_task = asyncio.create_task(shutdown_ev.wait())
                while not runtime.is_shutting_down:
                    if await request.is_disconnected():
                        break
                    if audit_task is None:
                        audit_task = asyncio.create_task(audit_queue.get())
                    if device_task is None:
                        device_task = asyncio.create_task(device_queue.get())
                    done, _ = await asyncio.wait(
                        {audit_task, device_task, shutdown_task},
                        timeout=15.0,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if shutdown_task in done or runtime.is_shutting_down:
                        break
                    if not done:
                        yield ": keepalive\n\n"
                        continue
                    if audit_task in done:
                        event = audit_task.result()
                        audit_task = None
                        payload = json.dumps(event, ensure_ascii=False)
                        yield f"event: audit\ndata: {payload}\n\n"
                    if device_task in done:
                        dev_event = device_task.result()
                        device_task = None
                        payload = json.dumps(dev_event, ensure_ascii=False)
                        yield f"event: device_approval\ndata: {payload}\n\n"
            except asyncio.CancelledError:
                return
            finally:
                pending: list[asyncio.Task[Any]] = []
                for t in (audit_task, device_task, shutdown_task):
                    if t is not None and not t.done():
                        t.cancel()
                        pending.append(t)
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                runtime.unregister_shutdown_event(shutdown_ev)
                runtime.audit.unsubscribe(audit_queue)
                runtime.device_trust.unsubscribe(device_queue)

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    async def tasks_list(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        status = request.query_params.get("status", "").strip()
        try:
            limit = int(request.query_params.get("limit", "50"))
        except ValueError:
            limit = 50
        data = runtime.task_manager.list_tasks(status=status, limit=limit)
        wf_data = runtime.task_manager.list_workflows()
        return JSONResponse(
            {
                "count": data["count"],
                "tasks": data["tasks"],
                "workflows": wf_data["workflows"],
                "automation": runtime.automation.snapshot(),
            }
        )

    async def task_detail(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        task_id = str(request.path_params.get("task_id") or "").strip()
        if not task_id:
            return JSONResponse({"error": "MISSING_TASK_ID"}, status_code=400)
        include_events = request.query_params.get("include_events", "true").lower() not in ("0", "false", "no")
        try:
            detail = runtime.task_manager.get_task(task_id, include_events=include_events)
        except FileNotFoundError:
            return JSONResponse({"error": "TASK_NOT_FOUND"}, status_code=404)
        return JSONResponse(detail)

    async def task_cancel(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        task_id = str(request.path_params.get("task_id") or "").strip()
        if not task_id:
            return JSONResponse({"error": "MISSING_TASK_ID"}, status_code=400)
        reason = "Cancelled from NekoPilot Desktop"
        try:
            body = await request.json()
            if isinstance(body, dict) and body.get("reason"):
                reason = str(body["reason"]).strip()
        except Exception:
            pass
        try:
            res = runtime.task_manager.cancel_task(task_id, reason=reason)
        except FileNotFoundError:
            return JSONResponse({"error": "TASK_NOT_FOUND"}, status_code=404)
        runtime.audit.record_sync(
            client_id="admin",
            module="gui",
            tool="admin_task_cancel",
            args={"task_id": task_id, "reason": reason},
            decision="ALLOW",
            status="OK",
            duration_ms=0.0,
            message=f"Cancelled task '{task_id}' from Desktop ({reason}).",
        )
        return JSONResponse(res)

    async def task_resume(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        task_id = str(request.path_params.get("task_id") or "").strip()
        if not task_id:
            return JSONResponse({"error": "MISSING_TASK_ID"}, status_code=400)
        confirm_irreversible = False
        timeout_sec = None
        try:
            body = await request.json()
            if isinstance(body, dict):
                confirm_irreversible = bool(body.get("confirm_irreversible", False))
                timeout_sec = body.get("timeout_sec")
        except Exception:
            pass
        try:
            res = runtime.task_manager.resume_task(
                task_id,
                confirm_irreversible=confirm_irreversible,
                wait_for_completion=False,
                timeout_sec=timeout_sec,
            )
        except FileNotFoundError:
            return JSONResponse({"error": "TASK_NOT_FOUND"}, status_code=404)
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error": "INVALID_RESUME_OPTIONS", "message": str(exc)}, status_code=400)
        runtime.audit.record_sync(
            client_id="admin",
            module="gui",
            tool="admin_task_resume",
            args={"task_id": task_id, "confirm_irreversible": confirm_irreversible, "timeout_sec": timeout_sec},
            decision="ALLOW",
            status="OK",
            duration_ms=0.0,
            message=(
                f"Resumed task '{task_id}' from Desktop "
                f"(confirm_irreversible={confirm_irreversible})."
            ),
        )
        return JSONResponse(res)

    async def task_trace(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        task_id = str(request.path_params.get("task_id") or "").strip()
        if not task_id:
            return JSONResponse({"error": "MISSING_TASK_ID"}, status_code=400)
        phase = request.query_params.get("phase", "").strip()
        try:
            limit = int(request.query_params.get("limit", "100"))
        except ValueError:
            limit = 100
        try:
            trace = runtime.agent_runtime.get_trace(task_id, limit=limit, phase=phase)
        except FileNotFoundError:
            return JSONResponse({"error": "TASK_NOT_FOUND"}, status_code=404)
        return JSONResponse(trace)

    async def task_confirm(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        task_id = str(request.path_params.get("task_id") or "").strip()
        if not task_id:
            return JSONResponse({"error": "MISSING_TASK_ID"}, status_code=400)
        step_id = ""
        approve = True
        reason = ""
        try:
            body = await request.json()
            if isinstance(body, dict):
                step_id = str(body.get("step_id") or "").strip()
                approve = bool(body.get("approve", True))
                reason = str(body.get("reason") or "").strip()
        except Exception:
            pass
        try:
            res = runtime.agent_runtime.confirm_action(
                task_id,
                step_id=step_id,
                approve=approve,
                reason=reason,
                wait_for_completion=False,
            )
        except FileNotFoundError:
            return JSONResponse({"error": "TASK_NOT_FOUND"}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"error": "INVALID_CONFIRMATION", "message": str(exc)}, status_code=400)
        runtime.audit.record_sync(
            client_id="admin",
            module="gui",
            tool="admin_task_confirm",
            args={"task_id": task_id, "step_id": step_id, "approve": approve, "reason": reason},
            decision="ALLOW",
            status="OK",
            duration_ms=0.0,
            message=f"{'Approved' if approve else 'Denied'} confirmation for task '{task_id}' step '{step_id or 'current'}' from Desktop.",
        )
        return JSONResponse(res)

    async def workflow_run(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
            if not isinstance(body, dict):
                return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        workflow_id = str(body.get("workflow_id") or "").strip()
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        if not workflow_id:
            return JSONResponse({"error": "MISSING_WORKFLOW_ID"}, status_code=400)
        try:
            res = runtime.task_manager.run_workflow(
                workflow_id,
                params=params,
                wait_for_completion=False,
            )
        except FileNotFoundError as exc:
            return JSONResponse({"error": "WORKFLOW_NOT_FOUND", "message": str(exc)}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"error": "INVALID_ARGUMENT", "message": str(exc)}, status_code=400)
        return JSONResponse(res)

    async def game_addons_status(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        return JSONResponse(runtime.game_addons.get_status())

    async def game_addons_install(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
            if not isinstance(body, dict):
                return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        addon_id = str(body.get("addon_id") or "").strip()
        enable_after = bool(body.get("enable_after", True))
        use_china_mirror = bool(body.get("use_china_mirror", False))
        timeout_sec = body.get("timeout_sec")
        try:
            res = runtime.game_addons.start_install(
                addon_id,
                enable_after=enable_after,
                use_china_mirror=use_china_mirror,
                timeout_sec=float(timeout_sec) if timeout_sec is not None else None,
            )
        except (ValueError, TypeError) as exc:
            return JSONResponse({"error": "UNKNOWN_ADDON", "message": str(exc)}, status_code=400)
        status_code = 500 if res.get("error") == "CONFIG_PERSIST_FAILED" else 200
        return JSONResponse(res, status_code=status_code)

    async def game_addons_cancel(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
            if not isinstance(body, dict):
                return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        addon_id = str(body.get("addon_id") or "").strip()
        try:
            res = runtime.game_addons.cancel_install(addon_id)
        except ValueError as exc:
            return JSONResponse({"error": "UNKNOWN_ADDON", "message": str(exc)}, status_code=400)
        return JSONResponse(res)

    async def game_addons_toggle(request: Request) -> JSONResponse:
        if err := _auth_guard(request):
            return err
        try:
            body = await request.json()
            if not isinstance(body, dict):
                return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        except Exception:
            return JSONResponse({"error": "INVALID_JSON"}, status_code=400)
        addon_id = str(body.get("addon_id") or "").strip()
        enabled = bool(body.get("enabled", False))
        try:
            res = runtime.game_addons.toggle_addon(addon_id, enabled)
        except ValueError as exc:
            return JSONResponse({"error": "UNKNOWN_ADDON", "message": str(exc)}, status_code=400)
        status_code = 500 if res.get("error") == "CONFIG_PERSIST_FAILED" else 200
        return JSONResponse(res, status_code=status_code)

    routes = [
        Route("/admin/health", health, methods=["GET"]),
        Route("/admin/panic", panic, methods=["POST"]),
        Route("/admin/resume", resume, methods=["POST"]),
        Route("/admin/allowed-hosts", add_allowed_host, methods=["POST"]),
        Route("/admin/ui-theme", set_ui_theme, methods=["POST"]),
        Route("/admin/vision/reload", vision_reload, methods=["POST"]),
        Route("/admin/vision/test", vision_test, methods=["POST"]),
        Route("/admin/vision/models", vision_models, methods=["POST"]),
        Route("/admin/windows/discover", discover_windows, methods=["GET"]),
        Route("/admin/oauth/state", oauth_state, methods=["GET"]),
        Route("/admin/oauth/rotate-passcode", oauth_rotate_passcode, methods=["POST"]),
        Route("/admin/oauth/revoke", oauth_revoke, methods=["POST"]),
        Route("/admin/devices/state", devices_state, methods=["GET"]),
        Route("/admin/devices/approve", devices_approve, methods=["POST"]),
        Route("/admin/devices/deny", devices_deny, methods=["POST"]),
        Route("/admin/devices/remove", devices_remove, methods=["POST"]),
        Route("/admin/devices/rename", devices_rename, methods=["POST"]),
        Route("/admin/audit/dates", audit_dates, methods=["GET"]),
        Route("/admin/audit/recent", audit_recent, methods=["GET"]),
        Route("/admin/audit/stream", audit_stream, methods=["GET"]),
        Route("/admin/changes/recent", changes_recent, methods=["GET"]),
        Route("/admin/changes/diff", changes_diff, methods=["GET"]),
        Route("/admin/changes/rollback", changes_rollback, methods=["POST"]),
        Route("/admin/changes/review", changes_review, methods=["POST"]),
        Route("/admin/changes/review-all", changes_review_all, methods=["POST"]),
        Route("/admin/trash/list", trash_list, methods=["GET"]),
        Route("/admin/trash/restore", trash_restore, methods=["POST"]),
        Route("/admin/trash/delete", trash_delete, methods=["POST"]),
        Route("/admin/trash/empty", trash_empty, methods=["POST"]),
        Route("/admin/tasks", tasks_list, methods=["GET"]),
        Route("/admin/tasks/{task_id}", task_detail, methods=["GET"]),
        Route("/admin/tasks/{task_id}/cancel", task_cancel, methods=["POST"]),
        Route("/admin/tasks/{task_id}/resume", task_resume, methods=["POST"]),
        Route("/admin/tasks/{task_id}/trace", task_trace, methods=["GET"]),
        Route("/admin/tasks/{task_id}/confirm", task_confirm, methods=["POST"]),
        Route("/admin/workflows/run", workflow_run, methods=["POST"]),
        Route("/admin/game/addons", game_addons_status, methods=["GET"]),
        Route("/admin/game/addons/install", game_addons_install, methods=["POST"]),
        Route("/admin/game/addons/cancel", game_addons_cancel, methods=["POST"]),
        Route("/admin/game/addons/toggle", game_addons_toggle, methods=["POST"]),
    ]
    return Starlette(routes=routes)
