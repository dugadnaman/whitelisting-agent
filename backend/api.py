"""
FastAPI backend for the Karix WhatsApp & RCS template whitelisting tool.

Supports multiple accounts (Bajaj, Tata Capital) and multiple channels (WhatsApp, RCS).
Wraps the existing Python pipelines and exposes REST endpoints consumed by the Next.js frontend.
"""

import asyncio
import collections
import json
import logging
import os
import secrets
import re
import tempfile
import time
import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

import requests as http_client
from fastapi import Body, Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from db_queue import (
    create_job_with_tasks,
    get_job,
    get_job_tasks,
    record_task_result,
    update_template_approval_monotonic,
)
from queue_manager import QUEUE_MANAGER

logger = logging.getLogger(__name__)
from activity_tracker import (
    get_activity_summary,
    load_activities,
    log_activity,
)
from auth import (
    TATA_SUB_ACCOUNTS,
    approve_access_request,
    authenticate_user,
    authenticate_google_user,
    create_access_token,
    get_current_user,
    list_access_requests,
    list_tenant_team,
    register_user,
    request_organization_access,
    require_tenant_access,
    security,
    require_admin,
)
from google_signin import clear_google_challenge, start_google_signin, verify_google_credential
from config import (
    BAJAJ_WABA_ID,
    DEFAULT_ENTITY_IDS,
    DEFAULT_ESMEADDRS,
    DEFAULT_PORTAL_BEARER_TOKENS,
    DEFAULT_PORTAL_SESSIONS,
    DEFAULT_PORTAL_USERS,
    DEFAULT_WABA_AUTH_TOKENS,
    DEFAULT_WABA_IDS,
    GLOBAL_TEMPLATE_NAMESPACE_ID,
    OFFICIAL_TEMPLATE_BASE_URL,
    _account_prefix,
    _load_env_file,
    get_esmeaddr,
    get_template_namespace_id,
    get_waba_id,
)
from error_tracker import log_error
from grammar_checker import lint_and_fix_body, validate_meta_technical_compliance
from loader import load_from_csv, load_from_excel
from models import ApprovalStatus, SubmissionResult, SubmissionStatus
from rcs_client import RcsInventoryUnavailable, fetch_rcs_templates, normalize_rcs_template_name

# RCS pipeline imports
from rcs_config import (
    DEFAULT_RCS_AUTH_TOKENS,
    DEFAULT_RCS_BOT_IDS,
    DEFAULT_RCS_BOT_NAMES,
    DEFAULT_RCS_ESMEADDRS,
    get_rcs_bot_id,
    get_rcs_bot_ids,
    get_rcs_bot_name,
    get_rcs_entity_id,
    get_rcs_esmeaddr,
)
from rcs_loader import load_rcs_from_csv, load_rcs_from_excel
from rcs_models import RcsSubmissionResult, RcsSubmissionStatus
from rcs_runner import rcs_submission_payload, run_rcs
from rcs_tracker import load_rcs_log, log_rcs_result, update_rcs_results
from runner import get_pending_templates_sla_insights, poll_pending, run

# SMS pipeline imports
from sms_client import send_sms, test_sms_connection
from sms_config import (
    get_sms_dlr_auth_token,
    get_sms_dlr_gcm_iv,
    get_sms_dlr_gcm_key,
    get_sms_dlt_entity_id,
    get_sms_sender_id,
)
from sms_crypto import decrypt_dlr_gcm
from sms_loader import (
    _clean_phone_number,
    load_sms_from_csv,
    load_sms_from_excel,
    load_sms_from_list,
    preview_sms_rows,
)
from sms_models import (
    SmsClickReport,
    SmsDlrReport,
    SmsMessage,
    SmsSubmissionResult,
)
from sms_runner import run_sms_file
from sms_tracker import (
    get_sms_stats,
    load_sms_clicks,
    load_sms_dlrs,
    load_sms_submissions,
    log_sms_click,
    log_sms_dlr,
    log_sms_submission,
)
from submission_client import _GOVERNOR, _STATUS_MAP, check_portal_credentials, delete_templates_bulk
from tracker import load_log, log_result, pending_entries
from apparel_attribution import router as apparel_attribution_router
from moengage_click_count import router as moengage_click_count_router

from karix_extension import router as karix_extension_router
from sms_dlt_api import router as sms_dlt_router
app = FastAPI(title="Karix Template Whitelisting API (WhatsApp & RCS)")

cors_origins_env = os.environ.get("ALLOWED_ORIGINS", "")
allowed_origins = [o.strip() for o in cors_origins_env.split(",") if o.strip()]
if not allowed_origins:
    allowed_origins = ["http://localhost:3000", "http://127.0.0.1:3000"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_origin_regex=r"https?://.*" if not cors_origins_env else None,
    allow_methods=["*"],
    allow_headers=["*"],
    allow_credentials=True,
)


@app.middleware("http")
async def authenticate_api_requests(request: Request, call_next):
    """Protect every API handler, including legacy routes without an auth dependency."""
    path, method = request.url.path, request.method
    google_auth_request = method == "POST" and path in ("/api/auth/google/start", "/api/auth/google")
    public = (
        method == "OPTIONS"
        or method in ("GET", "HEAD") and path in ("/api/health", "/healthz")
        or method == "POST" and path in ("/api/auth/login", "/api/auth/signup")
        or google_auth_request
        or method in ("GET", "HEAD") and re.fullmatch(r"/api/media/[^/]+", path)
        or method == "POST" and re.fullmatch(r"/api/webhooks/karix/[a-z0-9_]+", path)
        or method == "POST" and path in ("/api/sms/dlr", "/api/sms/click", "/api/whatsapp-gateway/session/backup", "/api/cron/sla-dispatch")
        or method == "GET" and path in ("/api/moengage/mcp/oauth/callback", "/api/whatsapp-gateway/qr.html", "/api/whatsapp-gateway/status", "/api/whatsapp-gateway/qr", "/api/whatsapp-gateway/session/restore")
        or method == "POST" and path == "/api/whatsapp-gateway/session/backup"
        or method == "POST" and path in ("/api/karix-extension/redeem", "/api/karix-extension/sync")
        or method == "DELETE" and path == "/api/karix-extension/device"
    )
    if (path == "/api" or path.startswith("/api/")) and not public:
        try:
            identity = await get_current_user(request, await security(request))
            request.state.current_user = identity
            pending_identity_route = (
                method == "GET" and path == "/api/auth/me"
                or method == "POST" and path == "/api/auth/access-requests"
            )
            if identity["tenant_id"] == "unassigned" and not pending_identity_route:
                raise HTTPException(status_code=403, detail="Organization access has not been approved.")
            if path == "/api/work-management" or path.startswith("/api/work-management/"):
                require_tenant_access("tata", identity)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers)
    response = await call_next(request)
    if google_auth_request:
        response.headers["Cache-Control"] = "no-store"
    return response
app.include_router(apparel_attribution_router)
app.include_router(moengage_click_count_router)
app.include_router(karix_extension_router)
app.include_router(sms_dlt_router)

LOG_PATH = "submission_log.jsonl"
RCS_LOG_PATH = "rcs_submission_log.jsonl"


@app.get("/api/health")
@app.get("/healthz")
def health_check():
    """Health check endpoint for Render zero-downtime deploys and external uptime monitors."""
    try:
        import asyncio
        from email_notifier import SCHEDULER_STATE, run_scheduler_loop

        if SCHEDULER_STATE.task is None or SCHEDULER_STATE.task.done():
            loop = asyncio.get_event_loop()
            if loop.is_running():
                SCHEDULER_STATE.task = loop.create_task(run_scheduler_loop())
    except Exception:
        pass
    return {
        "status": "ok", "service": "karix-whitelisting-api", "version": "2.1.0",
        "revision": os.environ.get("RENDER_GIT_COMMIT"),
    }


MEDIA_CACHE_DIR = Path("media_cache")
MEDIA_CACHE_DIR.mkdir(exist_ok=True)


def _init_media_cache():
    try:
        from submission_client import _ensure_default_sample_image

        img_p = _ensure_default_sample_image()
        target = MEDIA_CACHE_DIR / "default_sample_header.png"
        if not target.exists() and Path(img_p).exists():
            target.write_bytes(Path(img_p).read_bytes())
    except Exception:
        pass
    # RCS ratio-specific fallbacks per official specs
    try:
        from PIL import Image

        for fname, size in (
            ("default_rcs_3x1.png", (1440, 480)),
            ("default_rcs_2x1.png", (1440, 720)),
            ("default_rcs_3x4.png", (768, 1024)),
            ("default_rcs_16x9.png", (1280, 720)),
        ):
            img_p = MEDIA_CACHE_DIR / fname
            if not img_p.exists():
                Image.new("RGB", size, (0, 120, 242)).save(img_p, format="PNG")
    except Exception:
        pass


@app.api_route("/api/media/{filename}", methods=["GET", "HEAD"])
def get_public_media(filename: str):
    """Serve cached template header images/videos/documents directly to Karix, Meta, and frontend previews."""
    allowed_types = {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".gif": "image/gif", ".webp": "image/webp", ".mp4": "video/mp4", ".pdf": "application/pdf",
    }
    if filename != Path(filename).name or "\\" in filename or Path(filename).suffix.lower() not in allowed_types:
        raise HTTPException(status_code=404, detail="Media not found")
    file_p = MEDIA_CACHE_DIR / filename
    cache_root = MEDIA_CACHE_DIR.resolve()
    if file_p.is_symlink() or file_p.resolve().parent != cache_root:
        raise HTTPException(status_code=404, detail="Media not found")
    if not file_p.is_file():
        # Only these generated legacy sample assets may live outside the media cache.
        if filename not in ("default_sample_header.png", "default_sample_header.mp4", "default_sample_header.pdf"):
            raise HTTPException(status_code=404, detail="Media not found")
        file_p = Path(filename)
        if file_p.is_symlink() or not file_p.is_file():
            raise HTTPException(status_code=404, detail="Media not found")

    # Validate actual content, not a misleading extension on a configuration/source file.
    with file_p.open("rb") as media_file:
        header = media_file.read(16)
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        media_type = "image/png"
    elif header.startswith(b"\xff\xd8\xff"):
        media_type = "image/jpeg"
    elif header.startswith((b"GIF87a", b"GIF89a")):
        media_type = "image/gif"
    elif header.startswith(b"%PDF"):
        media_type = "application/pdf"
    elif len(header) >= 12 and header[4:8] == b"ftyp":
        media_type = "video/mp4"
    elif header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        media_type = "image/webp"
    else:
        raise HTTPException(status_code=404, detail="Media not found")
    return FileResponse(str(file_p), media_type=media_type, headers={"X-Content-Type-Options": "nosniff"})


# ---------------------------------------------------------------------------
# Models & Account Store
# ---------------------------------------------------------------------------

ACCOUNTS_FILE = Path("accounts.json")
DEFAULT_ACCOUNTS = [
    {
        "id": "bajaj",
        "name": "Bajaj Finserv",
        "entity": "Bajaj Finserv",
        "type": "WhatsApp",
        "is_builtin": True,
        "group": "Bajaj",
        "headers": [],
    },
    {
        "id": "tata",
        "name": "Tata Capital (SMS DLT)",
        "entity": "Tata Capital Limited",
        "type": "SMS DLT",
        "is_builtin": True,
        "group": "Tata Capital",
        "channels": ["sms"],
        "headers": [],
        "description": "VILPOWER DLT registration for Tata Capital's principal entity",
    },
    {
        "id": "apparel",
        "name": "Apparel Brand (RCS Sync Only)",
        "entity": "Apparel Brand",
        "type": "RCS Only",
        "is_builtin": True,
        "group": "Apparel",
        "channels": ["rcs"],
        "headers": [],
        "description": "Dedicated Karix RCS to MoEngage sync workspace",
    },
    {
        "id": "tcl_promo",
        "name": "Tata Capital Limited (Promotional)",
        "entity": "Tata Capital Limited",
        "type": "Promotional",
        "is_builtin": True,
        "group": "Tata Capital",
        "headers": ["PLTATA", "TATABL", "ALTATA", "TCLLAP", "Tatacl"],
        "portal_username": "TATACAPPROMO",
        "rcs_username": "TATACAPRCS",
        "rcs_bot_id": "Uv9tdd0KNADbq3pX",
        "rcs_bot_name": "Tata Capital Limited",
    },
    {
        "id": "tcl_trans",
        "name": "Tata Capital Limited (Transactional)",
        "entity": "Tata Capital Limited",
        "type": "Trans",
        "is_builtin": True,
        "group": "Tata Capital",
        "headers": ["TCLLAP", "Tatacl"],
        "portal_username": "TATACAPTRANS",
        "rcs_username": "TATACAPRCS",
        "rcs_bot_id": "Uv9tdd0KNADbq3pX",
        "rcs_bot_name": "Tata Capital Limited",
    },
    {
        "id": "tchfl",
        "name": "Tata Capital Housing Finance Limited",
        "entity": "Tata Capital Housing finance Limited",
        "type": "Promo&trans",
        "is_builtin": True,
        "group": "Tata Capital",
        "headers": ["HLTATA"],
        "portal_username": "TATACAPWABA",
        "rcs_username": "TATACAPRCS2",
        "rcs_bot_id": "G0OedCS9mbsMYBq1",
        "rcs_bot_name": "TCHFL",
    },
    {
        "id": "wealth",
        "name": "Tata Capital Wealth",
        "entity": "Tata Capital Wealth",
        "type": "Promo&trans",
        "is_builtin": True,
        "group": "Tata Capital",
        "headers": ["TATAWL"],
        "portal_username": "TATASEC_MUSKAN",
        "rcs_username": "TATASECRCS",
        "rcs_bot_id": "Wk22bU8IZqDRyIwQ",
        "rcs_bot_name": "Tata Capital Wealth",
    },
    {
        "id": "moneyfy",
        "name": "Tata Capital Moneyfy",
        "entity": "Tata Capital Moneyfy",
        "type": "Promo&trans",
        "is_builtin": True,
        "group": "Tata Capital",
        "headers": ["MONEYFY"],
        "portal_username": "TATASEC_MUSKAN",
        "rcs_username": "TATACAPRCS2",
        "rcs_bot_id": "ouwJCTgIe0QDBPPI",
        "rcs_bot_name": "Moneyfy by Tata Capital",
    },
]


def load_accounts() -> list[dict]:
    """Load accounts from accounts.json, credentials.json, and environment."""
    _load_env_file()
    accounts_map: dict[str, dict] = {d["id"]: dict(d) for d in DEFAULT_ACCOUNTS}

    # 1. From accounts.json
    if ACCOUNTS_FILE.exists():
        try:
            data = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                for a in data:
                    if isinstance(a, dict) and a.get("id"):
                        accounts_map[a["id"]] = a
        except Exception as exc:
            logger.warning("Error reading accounts.json: %s", exc)

    # 2. Auto-discover custom accounts from credentials.json & os.environ
    cred_json_path = Path("credentials.json")
    all_keys = list(os.environ.keys())
    if cred_json_path.exists():
        try:
            saved_creds = json.loads(cred_json_path.read_text(encoding="utf-8"))
            if isinstance(saved_creds, dict):
                all_keys.extend(saved_creds.keys())
        except Exception:
            pass

    for k in all_keys:
        if k.endswith("_WABA_ID") and not k.startswith("BAJAJ_") and not k.startswith("TATA_") and k != "WABA_ID":
            prefix = k[:-8]  # strip _WABA_ID
            acc_id = prefix.lower()
            if acc_id not in accounts_map:
                name = prefix.replace("_", " ").title()
                accounts_map[acc_id] = {"id": acc_id, "name": name, "is_builtin": False}
    accounts = list(accounts_map.values())
    try:
        ACCOUNTS_FILE.write_text(json.dumps(accounts, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass
    return accounts


def save_accounts(accounts: list[dict]) -> None:
    try:
        ACCOUNTS_FILE.write_text(json.dumps(accounts, indent=2) + "\n", encoding="utf-8")
    except Exception as exc:
        logger.error("Failed to write accounts.json: %s", exc)


def get_account_name(account_id: str) -> str:
    accs = load_accounts()
    for a in accs:
        if a.get("id") == account_id.lower():
            return a.get("name", account_id)
    return account_id.replace("_", " ").title()


class AccountCreate(BaseModel):
    name: str
    id: str | None = None




class CredentialUpdate(BaseModel):
    account: str = "bajaj"  # e.g. "bajaj", "tata", "tchfl", etc.
    channel: str = "whatsapp"  # "whatsapp" | "rcs" | "sms"
    waba_auth_token: str | None = None
    waba_id: str | None = None
    esmeaddr: str | None = None
    bearer_token: str | None = None
    session: str | None = None
    user: str | None = None
    user_name: str | None = None  # Who is performing the update
    portal_username: str | None = None
    portal_password: str | None = None
    template_namespace_id: str | None = None
    entity_id: str | None = None
    lounge_cookie: str | None = None
    sms_key: str | None = None
    sms_username: str | None = None
    sms_encryption_key: str | None = None
    sms_sender_id: str | None = None
    sms_dlr_auth_token: str | None = None
    rcs_bot_id: str | None = None
    rcs_auth_token: str | None = None
    rcs_esmeaddr: str | None = None
    gemini_api_key: str | None = None


class GeminiTestRequest(BaseModel):
    api_key: str | None = None


class TemplateValidationRequest(BaseModel):
    body_text: str
    declared_category: str = "MARKETING"
    header_text: str | None = None
    footer_text: str | None = None
    buttons: list[dict] | list[str] | None = None
    header_format: str | None = None
    account: str = "bajaj"
    use_ai: bool = True


# ---------------------------------------------------------------------------
def _clean_error_message(err) -> str | None:
    """Flatten error strings or nested error dictionaries into a clean message."""
    if not err:
        return None
    if isinstance(err, str):
        s = err.strip()
        if s.startswith("HTTP ") and ":" in s:
            prefix, rest = s.split(":", 1)
            cleaned_rest = _clean_error_message(rest.strip())
            if cleaned_rest and cleaned_rest != rest.strip():
                return cleaned_rest
        if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
            try:
                parsed = json.loads(s)
                return _clean_error_message(parsed)
            except Exception:
                pass
        m = re.search(r'"error_user_msg"\s*:\s*"([^"]+)"', s)
        if m:
            return m.group(1)
        m = re.search(r'"message"\s*:\s*"([^"]+)"', s)
        if m and "Invalid parameter" not in m.group(1):
            return m.group(1)
        return err

    if isinstance(err, dict):
        if "error_user_msg" in err:
            return str(err["error_user_msg"])
        if "errorMessage" in err:
            return _clean_error_message(err["errorMessage"])
        if "error" in err:
            return _clean_error_message(err["error"])
        if "message" in err:
            return str(err["message"])
        if "reason" in err:
            return _clean_error_message(err["reason"])
        return str(err)
    return str(err)


def _json_safe(obj):
    """
    Recursively coerce arbitrary values to plain JSON-safe primitives so the
    response encoder can never raise (e.g. a None in a sort key, a datetime,
    an enum, raw bytes, or any exotic nested value from a provider payload).
    """
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, bytes):
        import base64

        return f"base64:{base64.b64encode(obj).decode()}"
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [_json_safe(v) for v in obj]
    import dataclasses

    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return _json_safe(dataclasses.asdict(obj))
    return str(obj)


_wa_inventory_inflight: dict[str, Future] = {}
_wa_inventory_lock = threading.Lock()


def _fetch_whatsapp_inventory(client: str) -> tuple[list[dict], str | None]:
    """Keep Karix's empty-inventory response distinct from a failed fetch."""
    client = client.lower().strip()
    with _wa_inventory_lock:
        flight = _wa_inventory_inflight.get(client)
        leader = flight is None
        if leader:
            flight = Future()
            _wa_inventory_inflight[client] = flight
    if not leader:
        return flight.result()
    try:
        from submission_client import fetch_template_list
        try:
            result = fetch_template_list(client=client)
        except Exception as exc:
            logger.warning("Could not fetch live WhatsApp templates for %s: %s", client, exc)
            result = ([], str(exc))
        flight.set_result(result)
        return result
    finally:
        with _wa_inventory_lock:
            _wa_inventory_inflight.pop(client, None)


def fetch_whatsapp_templates(client: str = "bajaj") -> list[dict]:
    """Fetch live templates directly from Karix WhatsApp API (Portal & Official)."""
    templates, error = _fetch_whatsapp_inventory(client.lower().strip())
    if error:
        raise HTTPException(
            status_code=503,
            detail=f"Karix WhatsApp inventory unavailable: {error}. Reconnect this account in Settings and retry.",
        )
    return templates


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
# Multi-Tenant Authentication Endpoints
# ---------------------------------------------------------------------------


class LoginRequest(BaseModel):
    email: str
    password: str


class AccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: Literal["bajaj", "tata", "apparel"]


class SignupRequest(AccessRequest):
    email: str
    password: str
    name: str

class TeamInviteRequest(BaseModel):
    email: str
    name: str
    password: str
    role: str = "operator"
    tenant_id: str | None = None


@app.post("/api/auth/signup", status_code=201)
def signup_endpoint(body: SignupRequest):
    """Create a password-protected pending identity, never company access or an admin."""
    try:
        user = register_user(
            body.email, body.password, body.name, "unassigned", "operator",
            requested_tenant_id=body.tenant_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    token = create_access_token(user["id"], user["email"], user["tenant_id"], user["role"], user["name"])
    return _json_safe({"user": user, "token": token})


@app.post("/api/auth/login")
def login_endpoint(body: LoginRequest):
    """Authenticate user with email & password, returning signed JWT with tenant claim."""
    auth_res = authenticate_user(body.email, body.password)
    if not auth_res:
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    user_info = auth_res["user"]
    log_activity(
        user=user_info.get("name") or body.email,
        action="USER_LOGIN",
        account=user_info.get("tenant_id", "all"),
        channel="all",
        details={"email": body.email, "tenant": user_info.get("tenant_id")},
        status="success",
    )
    return _json_safe(auth_res)


@app.post("/api/auth/google/start")
def google_start_endpoint(request: Request, response: Response):
    return start_google_signin(request, response)


def _google_login_result(request: Request, credential: str) -> dict:
    # Signing-key HTTP lookup and database access must not block the ASGI event loop.
    verified = verify_google_credential(request, credential)
    auth_res = authenticate_google_user(verified["email"], name=verified.get("name"))
    if not auth_res:
        raise HTTPException(status_code=401, detail="Google sign-in could not be completed. Your account may be inactive or restricted.")
    user = auth_res["user"]
    log_activity(
        user=user.get("name") or user["email"], action="USER_LOGIN",
        account=user["tenant_id"], channel="all",
        details={"email": user["email"], "tenant": user["tenant_id"], "auth_provider": "google"},
        status="success",
    )
    return auth_res


@app.post("/api/auth/google")
async def google_login_endpoint(request: Request, response: Response):
    # Parse explicitly so validation errors never echo an ID credential back to the browser.
    try:
        body = await request.json()
    except (ValueError, UnicodeError, RecursionError):
        raise HTTPException(status_code=400, detail="Submit a Google sign-in credential.") from None
    if (
        not isinstance(body, dict) or set(body) != {"credential"}
        or not isinstance(body["credential"], str) or not 1 <= len(body["credential"]) <= 16384
    ):
        raise HTTPException(status_code=400, detail="Submit only a Google sign-in credential.")
    auth_res = await asyncio.to_thread(_google_login_result, request, body["credential"])
    clear_google_challenge(request, response)
    return _json_safe(auth_res)


@app.get("/api/auth/me")
def get_me_endpoint(current_user: dict = Depends(get_current_user)):
    """Return active user profile and tenant permissions."""
    return _json_safe(current_user)


@app.post("/api/auth/access-requests")
def request_access_endpoint(body: AccessRequest, current_user: dict = Depends(get_current_user)):
    try:
        return _json_safe({"user": request_organization_access(current_user, body.tenant_id)})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/auth/access-requests")
def list_access_requests_endpoint(
    tenant_id: str | None = Query(None), current_user: dict = Depends(get_current_user),
):
    try:
        return _json_safe(list_access_requests(current_user, tenant_id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/auth/access-requests/{user_id}/approve")
def approve_access_request_endpoint(user_id: str, current_user: dict = Depends(get_current_user)):
    return _json_safe({"user": approve_access_request(user_id, current_user)})


@app.get("/api/auth/team")
def get_team_endpoint(
    tenant_id: str | None = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """List members only within an authorized concrete organization."""
    tenant = tenant_id or current_user["tenant_id"]
    require_tenant_access(tenant, current_user)
    if tenant == "all":
        raise HTTPException(status_code=400, detail="Select a concrete organization to view its team.")
    return _json_safe(list_tenant_team(tenant))


@app.post("/api/auth/team/invite")
def invite_team_member(body: TeamInviteRequest, current_user: dict = Depends(get_current_user)):
    """Organization admins can onboard colleagues to their organization."""
    require_admin(current_user)
    tenant = (body.tenant_id or current_user["tenant_id"]).lower().strip()
    if current_user["role"] != "superadmin" and tenant != current_user["tenant_id"]:
        raise HTTPException(status_code=403, detail="Admins may provision only their own organization.")
    if tenant in ("all", "unassigned") or body.role.lower().strip() not in ("operator", "admin"):
        raise HTTPException(status_code=400, detail="Choose a concrete organization and an operator or admin role.")

    try:
        new_user = register_user(
            email=body.email,
            password=body.password,
            name=body.name,
            tenant_id=tenant,
            role=body.role,
        )
        return _json_safe({"user": new_user})
    except ValueError as val_err:
        raise HTTPException(status_code=400, detail=str(val_err)) from val_err


# ---------------------------------------------------------------------------
# Core Tenant Endpoints
# ---------------------------------------------------------------------------


@app.get("/api/stats")
def get_stats(
    account: str = Query("bajaj"),
    channel: str = Query("whatsapp"),
    live: bool = Query(True),
    current_user: dict = Depends(get_current_user),
):
    require_tenant_access(account, current_user)
    acc = account.lower()
    chan = channel.lower() if not live else ("rcs" if acc == "apparel" else channel.lower())
    if not live:
        acc, chan = _explicit_submission_destination(account, channel, current_user)
    try:
        if not live:
            entries = _durable_template_history(acc, chan)
            pending = sum(e.get("approval_status") == "pending" for e in entries)
            return {
                "total": len(entries),
                "submitted": sum(e.get("status") == "submitted" for e in entries),
                "failed": sum(e.get("status") in ("failed", "blocked_aspect_ratio") for e in entries),
                "duplicate": sum(e.get("status") == "duplicate" for e in entries),
                "pending": pending,
                "approved": sum(e.get("approval_status") == "approved" for e in entries),
                "rejected": sum(e.get("approval_status") == "rejected" for e in entries),
                "unknown": sum(e.get("approval_status") == "unknown" for e in entries),
                "error": None,
                "inventory_status": "not_requested",
                "source": "stored",
                "provider_synced": False,
                "sla_insights": {"pending_count": pending, "due_for_poll_count": pending,
                                 "categories": {}, "next_recommended_poll_sec": 60},
            }
        if chan == "sms":
            from sms_dlt import merged_inventory
            entries = merged_inventory(acc)
            pending = sum(e.get("approval_status") == "pending" for e in entries)
            return {
                "total": len(entries),
                "submitted": sum(e.get("status") == "submitted" for e in entries),
                "failed": sum(e.get("status") == "failed" for e in entries),
                "duplicate": sum(e.get("status") == "duplicate" for e in entries),
                "pending": pending,
                "approved": sum(e.get("approval_status") == "approved" for e in entries),
                "rejected": sum(e.get("approval_status") == "rejected" for e in entries),
                "error": None,
                "provider": "vilpower",
                "sla_insights": {"pending_count": pending, "due_for_poll_count": pending,
                                 "categories": {}, "next_recommended_poll_sec": 120},
            }
        elif chan == "rcs":
            merged = _merge_rcs_templates(acc, None, None)
            total = len(merged)
            submitted = sum(1 for e in merged if e.get("status") == "submitted")
            failed = sum(1 for e in merged if e.get("status") in ("failed", "blocked_aspect_ratio"))
            duplicate = sum(1 for e in merged if e.get("status") == "duplicate")
            return {
                "total": total,
                "submitted": submitted,
                "failed": failed,
                "duplicate": duplicate,
                "pending": sum(1 for e in merged if e.get("approval_status") == "pending"),
                "approved": sum(1 for e in merged if e.get("approval_status") == "approved"),
                "rejected": sum(1 for e in merged if e.get("approval_status") == "rejected"),
                "error": None,
                "karix_health": _GOVERNOR.get_health_stats(),
                "sla_insights": {
                    "pending_count": sum(e.get("approval_status") == "pending" for e in merged),
                    "due_for_poll_count": sum(e.get("approval_status") == "pending" for e in merged),
                    "categories": {},
                    "next_recommended_poll_sec": 120,
                },
            }

        # WhatsApp
        local_entries = load_log(LOG_PATH)
        local_entries = [e for e in local_entries if (e.get("client", "bajaj") or "bajaj").lower() == acc]

        live_templates, inventory_error = _fetch_whatsapp_inventory(acc)
        seen_names = set()
        merged = []

        for lt in live_templates:
            name = lt.get("template_name") or str(lt.get("fb_template_id", ""))
            status_str = str(lt.get("template_create_status", "PENDING")).upper()
            approval_val = (
                _STATUS_MAP.get(status_str, ApprovalStatus.UNKNOWN).value
                if status_str in _STATUS_MAP
                else status_str.lower()
            )
            merged.append(
                {
                    "template_name": name,
                    "status": "submitted",
                    "approval_status": approval_val,
                }
            )
            seen_names.add(name.lower())

        for le in local_entries:
            if le.get("template_name", "").lower() not in seen_names:
                merged.append(le)

        total = len(merged)
        submitted = sum(1 for e in merged if str(e.get("status", "")).lower() == "submitted")
        failed = sum(1 for e in merged if str(e.get("status", "")).lower() == "failed")
        pending = sum(1 for e in merged if str(e.get("approval_status", "")).lower() == "pending")
        approved = sum(1 for e in merged if str(e.get("approval_status", "")).lower() == "approved")
        rejected = sum(1 for e in merged if str(e.get("approval_status", "")).lower() == "rejected")
        return {
            "total": total,
            "submitted": submitted,
            "failed": failed,
            "pending": pending,
            "approved": approved,
            "rejected": rejected,
            "duplicate": 0,
            "error": inventory_error,
            "karix_health": _GOVERNOR.get_health_stats(),
            "sla_insights": get_pending_templates_sla_insights(LOG_PATH, client=acc),
        }
    except Exception as exc:
        logger.exception("Error in get_stats for %s (%s): %s", acc, chan, exc)
        if not live or chan == "rcs":
            if isinstance(exc, HTTPException):
                raise
            detail = "Stored template counts are temporarily unavailable." if not live else "Template history is temporarily unavailable."
            raise HTTPException(status_code=503, detail=detail) from exc
        return {
            "total": 0,
            "submitted": 0,
            "failed": 0,
            "pending": 0,
            "approved": 0,
            "rejected": 0,
            "duplicate": 0,
            "error": str(exc),
            "karix_health": _GOVERNOR.get_health_stats(),
            "sla_insights": {
                "pending_count": 0,
                "due_for_poll_count": 0,
                "categories": {},
                "next_recommended_poll_sec": 120,
            },
        }


def _filter_and_sort_templates(entries: list[dict], status: str | None, search: str | None) -> list[dict]:
    res = entries
    if status and isinstance(status, str):
        s_val = status.lower()
        res = [
            e
            for e in res
            if str(e.get("status", "")).lower() == s_val or str(e.get("approval_status", "")).lower() == s_val
        ]
    if search and isinstance(search, str):
        q = search.lower()
        res = [
            e
            for e in res
            if q in str(e.get("template_name", "")).lower()
            or q in str(e.get("template_id", "")).lower()
            or q in str(e.get("source_ref", "")).lower()
            or q in str(e.get("provider_ref_id", "")).lower()
        ]
    res.sort(key=lambda e: e.get("submitted_at") or "", reverse=True)
    return res


def _rcs_approval_status(status) -> str:
    value = str(status or "").strip().lower()
    if value in ("submitted", "pending", "pending_approval", "in_review"):
        return "pending"
    return value if value in ("approved", "rejected") else "unknown"


_rcs_inventory_inflight: dict[tuple[str, str], Future] = {}
_rcs_inventory_lock = threading.Lock()
_rcs_inventory_read_locks: dict[str, threading.Lock] = {}


def _fetch_rcs_inventory(client: str, *, bot_id: str | None = None) -> list[dict]:
    """Share concurrent scope fetches and serialize different bot reads per account."""
    client = str(client or "").lower().strip()
    key = (client, bot_id or ("*" if client == "apparel" else get_rcs_bot_id(client)))
    with _rcs_inventory_lock:
        read_lock = _rcs_inventory_read_locks.setdefault(client, threading.Lock())
        flight = _rcs_inventory_inflight.get(key)
        leader = flight is None
        if leader:
            flight = Future()
            _rcs_inventory_inflight[key] = flight
    if not leader:
        return flight.result()
    try:
        try:
            with read_lock:
                templates = fetch_rcs_templates(client=client, bot_id=bot_id) if bot_id else fetch_rcs_templates(client=client)
        except RcsInventoryUnavailable as exc:
            raise HTTPException(status_code=503, detail=f"RCS inventory unavailable for {client}: {exc}") from exc
        flight.set_result(templates)
        return templates
    except BaseException as exc:
        flight.set_exception(exc)
        raise
    finally:
        with _rcs_inventory_lock:
            _rcs_inventory_inflight.pop(key, None)



def _merge_rcs_templates(
    acc: str, status: str | None, search: str | None, *, scope_bot_id: str | None = None,
) -> list[dict]:
    local_entries = load_rcs_log(RCS_LOG_PATH, client=acc)
    if scope_bot_id:
        local_entries = [entry for entry in local_entries if entry.get("bot_id") == scope_bot_id]
    live_templates = _fetch_rcs_inventory(acc, bot_id=scope_bot_id) if scope_bot_id else _fetch_rcs_inventory(acc)
    bot_id = scope_bot_id or get_rcs_bot_id(acc)
    configured_bots = set(get_rcs_bot_ids(acc))
    merged_entries = []

    for lt in live_templates:
        if not isinstance(lt, dict):
            continue
        vi = lt.get("viTemplate") if isinstance(lt.get("viTemplate"), dict) else {}
        live_bot = str(lt.get("botId") or lt.get("senderId") or vi.get("botId") or "")
        if scope_bot_id and live_bot and live_bot != scope_bot_id:
            raise HTTPException(status_code=503, detail="Karix returned inventory for a different RCS bot.")
        if live_bot and live_bot not in configured_bots:
            continue
        name = vi.get("name") or lt.get("template_name") or str(lt.get("templateId", ""))
        t_type = vi.get("type", "text")

        carousel_cards = vi.get("carouselCard", [])
        card_title = ""
        msg = vi.get("textMessage", "")
        media_url = ""
        cta_text = ""
        cta_url = ""
        suggestions = []

        if carousel_cards:
            t_type = f"carousel ({len(carousel_cards)} cards)"
            card_title = " | ".join([c.get("cardTitle", "") for c in carousel_cards if c.get("cardTitle")])
            msg = " | ".join([c.get("cardDescription", "") for c in carousel_cards if c.get("cardDescription")])
            c0 = carousel_cards[0] if carousel_cards else {}
            media_url = c0.get("mediaUrl") or c0.get("media_url") or ""
            suggestions = c0.get("suggestions") or []
        elif vi.get("standaloneCard"):
            t_type = "richcard"
            sc = vi.get("standaloneCard", {})
            card_title = sc.get("cardTitle", "")
            msg = sc.get("cardDescription", "")
            media_url = sc.get("mediaUrl") or sc.get("media_url") or ""
            suggestions = sc.get("suggestions") or []
        else:
            media_url = vi.get("mediaUrl") or vi.get("media_url") or ""
            suggestions = vi.get("suggestions") or []

        if suggestions and isinstance(suggestions, list):
            s0 = suggestions[0] if suggestions else {}
            cta_text = s0.get("text") or s0.get("postbackData") or s0.get("postback_data") or ""
            cta_url = s0.get("url") or ""

        entry = {
            "source_ref": name,
            "template_name": name,
            "template_id": str(lt.get("templateId") or lt.get("id") or ""),
            "provider_ref_id": str(lt.get("templateId") or lt.get("id") or ""),
            "bot_id": live_bot or bot_id,
            "template_type": t_type,
            "card_title": card_title,
            "template_message": msg,
            "sender_ids": [live_bot] if live_bot else [bot_id],
            "status": "submitted",
            "approval_status": _rcs_approval_status(lt.get("status")),
            "submitted_at": lt.get("createdAt") or lt.get("modifiedAt") or "",
            "provider_response": lt,
            "client": acc,
            "channel": "rcs",
            "submitted_by": None,
            "source_file": None,
            "live": True,
            "exists_on_waba": True,
            "media_url": media_url or None,
            "cta_text": cta_text or None,
            "cta_url": cta_url or None,
            "suggestions": suggestions,
            "carousel_cards": carousel_cards if carousel_cards else None,
            "is_carousel": bool(carousel_cards),
            "width": vi.get("width") or "MEDIUM",
            "height": vi.get("height") or "MEDIUM",
        }
        merged_entries.append(entry)

    by_id = {(entry["bot_id"], entry["provider_ref_id"]): entry for entry in merged_entries if entry["provider_ref_id"]}
    represented = set()
    rows = []
    for local in local_entries:
        entry = {**local, "error": _clean_error_message(local.get("error")), "live": False, "exists_on_waba": False}
        # Never attach history from another bot or a failed/blocked attempt by name.
        live = by_id.get((local.get("bot_id"), str(local.get("provider_ref_id") or "")))
        if live:
            represented.add(id(live))
            approval = local.get("approval_status")
            entry = {**live, **entry, "live": True, "exists_on_waba": True,
                     "approval_status": approval if approval in ("approved", "rejected") else live["approval_status"]}
        rows.append(entry)
    merged_entries = rows + [entry for entry in merged_entries if id(entry) not in represented]

    return _filter_and_sort_templates(merged_entries, status, search)


def _merge_wa_templates(acc: str, status: str | None, search: str | None) -> list[dict]:
    local_entries = [e for e in load_log(LOG_PATH) if (e.get("client", "bajaj") or "bajaj").lower() == acc]
    live_templates, _ = _fetch_whatsapp_inventory(acc)
    seen_names = set()
    merged_entries = []

    for lt in live_templates:
        name = lt.get("template_name") or str(lt.get("fb_template_id", "") or lt.get("sno", ""))
        status_str = str(lt.get("template_create_status") or lt.get("status", "PENDING")).upper()
        approval_val = (
            _STATUS_MAP.get(status_str, ApprovalStatus.UNKNOWN).value
            if status_str in _STATUS_MAP
            else status_str.lower()
        )

        entry = {
            "source_ref": name,
            "template_name": name,
            "status": "submitted" if approval_val in ("approved", "pending", "submitted") else "failed",
            "provider_ref_id": str(lt.get("fb_template_id", "") or lt.get("sno", "")),
            "approval_status": approval_val,
            "approval_reason": lt.get("template_status_reason"),
            "error": None,
            "retry_count": 0,
            "submitted_at": lt.get("created_at") or lt.get("modified_at") or "",
            "updated_at": lt.get("modified_at"),
            "provider_response": lt,
            "client": acc,
            "channel": "whatsapp",
            "submitted_by": None,
            "source_file": None,
            "live": True,
            "exists_on_waba": True,
        }
        merged_entries.append(entry)
        seen_names.add(name.lower())

    for le in local_entries:
        le_name = (le.get("template_name") or "").strip().lower()
        le_clean = dict(le)
        le_clean["error"] = _clean_error_message(le.get("error"))
        if le_name in seen_names:
            for me in merged_entries:
                if me.get("template_name", "").strip().lower() == le_name:
                    me["submitted_by"] = me.get("submitted_by") or le.get("submitted_by")
                    me["source_file"] = me.get("source_file") or le.get("source_file")
                    me["exists_on_waba"] = True
        else:
            le_clean["live"] = False
            le_clean["exists_on_waba"] = False
            merged_entries.append(le_clean)
            seen_names.add(le_name)

    return _filter_and_sort_templates(merged_entries, status, search)


def _merge_sms_templates(acc: str, status: str | None, search: str | None) -> list[dict]:
    from sms_dlt import merged_inventory
    return _filter_and_sort_templates(merged_inventory(acc), status, search)


def _durable_template_history(account: str, channel: str) -> list[dict]:
    """Read exact-scope durable outcomes without contacting a provider."""
    if channel == "sms":
        if account != "tata":
            raise HTTPException(status_code=400, detail="SMS DLT history belongs only to Tata Capital.")
        from sms_dlt import load_history
        entries = load_history(account)
    elif channel == "rcs":
        entries = load_rcs_log(RCS_LOG_PATH, client=account)
    elif channel == "whatsapp":
        from db import get_db
        from tracker import _row_to_entry_dict
        with get_db() as conn:
            rows = conn.execute(
                "SELECT * FROM job_tasks WHERE tenant_id = ? AND channel = 'whatsapp' ORDER BY created_at ASC",
                (account,),
            ).fetchall()
        entries = [_row_to_entry_dict(dict(row)) for row in rows]
    else:
        raise HTTPException(status_code=400, detail="Select a real template channel.")
    return [{**entry, "source": "stored", "inventory_status": "not_requested",
             "provider_synced": False} for entry in entries]


@app.get("/api/templates")
def get_templates(
    account: str = Query("bajaj"),
    channel: str = Query("whatsapp"),
    status: str | None = Query(None),
    search: str | None = Query(None),
    live: bool = Query(True),
    bot_id: str | None = Query(None),
    current_user: dict = Depends(get_current_user),
):
    require_tenant_access(account, current_user)
    acc = account.lower()
    chan = channel.lower() if not live else ("rcs" if acc == "apparel" else channel.lower())
    if not live:
        acc, chan = _explicit_submission_destination(account, channel, current_user)
    if bot_id and (acc != "apparel" or chan != "rcs" or bot_id not in get_rcs_bot_ids(acc)):
        raise HTTPException(status_code=422, detail="Choose a configured Apparel RCS bot.")
    try:
        if not live:
            entries = _durable_template_history(acc, chan)
            if bot_id:
                entries = [entry for entry in entries if entry.get("bot_id") == bot_id]
            entries = _filter_and_sort_templates(entries, status, search)
        elif chan == "sms":
            entries = _merge_sms_templates(acc, status, search)
        elif chan == "rcs":
            entries = _merge_rcs_templates(acc, status, search, scope_bot_id=bot_id)
        else:
            entries = _merge_wa_templates(acc, status, search)
        return [_json_safe(e) for e in entries]
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error in get_templates for %s (%s): %s", acc, chan, exc)
        raise HTTPException(status_code=503, detail="Template history is temporarily unavailable.") from exc


class TemplateContentSearchRequest(BaseModel):
    content: str
    client: str = "bajaj"
    channel: str = "whatsapp"
    min_similarity: float = 0.85


@app.post("/api/templates/search-by-content")
def search_template_by_content_endpoint(
    body: TemplateContentSearchRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Search Karix / Meta live template inventory by message body copy.
    Returns whether the template exists, its exact name, Meta/Karix ID, and approval status.
    """
    require_tenant_access(body.client, current_user)
    from template_identifier import find_template_by_content

    result = find_template_by_content(
        content=body.content,
        client=body.client,
        channel=body.channel,
        min_similarity=body.min_similarity,
    )
    return _json_safe(result.to_dict())


def _inspect_image_aspect_ratio(
    comp: dict,
    aspect_warnings: list[dict],
    channel: str = "whatsapp",
    template_type: str = "richcard",
    component: str = "HEADER (IMAGE)",
) -> None:
    img_bytes = comp.pop("image_bytes", None)
    reason = comp.pop("media_error", None)
    if not img_bytes and not reason:
        return
    w, h, ratio = 0, 0, 0.0
    try:
        import base64
        import io

        from PIL import Image

        if not reason:
            # Validate the actual image independently of channel-specific dimensions.
            with Image.open(io.BytesIO(img_bytes)) as img:
                img.verify()
            with Image.open(io.BytesIO(img_bytes)) as img:
                img.load()
                w, h = img.size
                ratio = w / h
            if channel == "rcs":
                from rcs_loader import check_rcs_image_aspect_ratio

                valid, reason, (w, h), ratio = check_rcs_image_aspect_ratio(img_bytes, template_type)
                maximum = 1024 * 1024 if template_type == "carousel" else 2 * 1024 * 1024
                if valid and len(img_bytes) > maximum:
                    valid, reason = False, f"RCS media exceeds {maximum} bytes"
            else:
                valid = True
            if valid:
                reason = None
            comp["thumbnail_url"] = (
                f"data:{comp.get('file_type') or 'image/png'};base64,{base64.b64encode(img_bytes).decode()}"
            )
    except Exception as exc:
        reason = f"Invalid or unreadable image data ({exc})"
    if reason:
        aspect_warnings.append({
            "component": component,
            "original_size": f"{w}x{h}px" if w and h else "Unavailable",
            "current_ratio": f"{ratio:.2f}:1" if ratio else "Unavailable",
            "recommended_ratio": (
                "16:9, 1:1, 3:4, 8:5, or 5:2" if channel == "rcs" and template_type == "carousel"
                else "2:1, 16:9, 3:4, or 3:1" if channel == "rcs"
                else "Any dimensions (readable image required)"
            ),
            "action": "BLOCKED: Replace the creative before submission. Auto-resizing is disabled.",
            "error": f"{component}: {reason}",
            "blocked": True,
        })


def _inspect_rcs_compliance(item: dict) -> list[dict]:
    """Use Karix's pure payload checks, without applying Meta's variable rules."""
    from rcs_client import _build_rcs_clean_suggestions, _checked_text, normalize_rcs_template_name

    warnings = []

    def check(component, operation):
        try:
            operation()
        except (ValueError, TypeError) as exc:
            warnings.append({
                "type": "RCS_TECHNICAL_COMPLIANCE",
                "severity": "error",
                "component": component,
                "issue": str(exc),
                "recommendation": "Correct this field before submitting to Karix.",
            })

    check("Template name", lambda: normalize_rcs_template_name(item.get("template_name")))
    cards = item.get("carousel_cards") or []
    is_carousel = item.get("template_type") in ("carousel", "carousal") or bool(cards)
    is_richcard = item.get("template_type") in ("richcard", "card", "standalone", "rich_card", "image")
    if is_carousel and not 2 <= len(cards) <= 10:
        warnings.append({
            "type": "RCS_CARD_COUNT", "severity": "error", "component": "Carousel",
            "issue": "RCS carousel must contain 2 to 10 cards.",
            "recommendation": "Add or remove cards before submission.",
        })
    targets = cards if is_carousel else [item]
    for index, target in enumerate(targets):
        component = f"Card {index + 1}" if is_carousel else "Rich card" if is_richcard else "Text message"
        if not isinstance(target, dict):
            check(component, lambda: _checked_text(None, "card", 0, required=True))
            continue
        if is_carousel or is_richcard:
            title = target.get("cardTitle") or target.get("card_title") or ""
            description = target.get("cardDescription") or target.get("card_description") or target.get("body") or target.get("text_message") or ""
            check(f"{component} title", lambda: _checked_text(title, "card title", 200))
            check(f"{component} description", lambda: _checked_text(description, "card description", 2000))
        else:
            text = target.get("text_message") or target.get("template_message") or ""
            check(component, lambda: _checked_text(text, "text message", 3072, required=True))
        suggestions = target.get("suggestions") or []
        maximum = 4 if is_carousel or is_richcard else 11
        if not isinstance(suggestions, list) or len(suggestions) > maximum:
            warnings.append({
                "type": "RCS_SUGGESTION_COUNT", "severity": "error", "component": component,
                "issue": f"{component} allows at most {maximum} suggestions in an array.",
                "recommendation": "Correct the suggestions before submission.",
            })
        if isinstance(suggestions, list):
            for button_index, suggestion in enumerate(suggestions):
                check(
                    f"{component} button {button_index + 1}",
                    lambda: _build_rcs_clean_suggestions([suggestion], 1, [], client=item.get("client", "bajaj")),
                )
    return warnings


def _inspect_single_submission(
    s,
    live_names: set[str],
    account_detection: dict,
    account: str,
    channel: str,
    use_ai: bool = False,
) -> dict:
    from copy import deepcopy

    item = asdict(s) if not isinstance(s, dict) else deepcopy(s)
    tname = (item.get("template_name") or "").strip()
    already_exists = tname.lower() in live_names if tname else False
    item["already_exists_on_waba"] = already_exists
    item["exists_on_waba"] = already_exists
    if already_exists:
        item["duplicate_warning"] = {
            "template_name": tname,
            "message": (
                f"Template '{tname}' already exists on {'RCS bot' if channel == 'rcs' else 'WABA'} for {account.title()}. "
                "The provider may reject duplicate resubmissions. "
                "Please use a new name (e.g. appending '_v2') or edit the existing template."
            ),
        }
    item["account_detection"] = account_detection
    if channel == "whatsapp":
        item["language_review_required"] = not str(item.get("language") or "").strip()
        item["language_review_message"] = (
            "Language could not be determined reliably. Select a supported WhatsApp language before submission."
            if item["language_review_required"] else None
        )

    aspect_warnings = []
    grammar_warnings = []
    components = item.get("components") or []
    for comp in components:
        if not isinstance(comp, dict):
            continue
        ctype = comp.get("type")
        cformat = str(comp.get("format", "")).upper()

        if ctype == "BODY" or (ctype == "HEADER" and cformat == "TEXT"):
            raw_text = comp.get("text", "")
            if raw_text:
                cleaned, g_warns = lint_and_fix_body(raw_text)
                if g_warns:
                    grammar_warnings.extend(g_warns)
                    comp["suggested_text"] = cleaned

        if ctype == "HEADER" and cformat == "IMAGE":
            _inspect_image_aspect_ratio(comp, aspect_warnings)
        elif "image_bytes" in comp:
            comp.pop("image_bytes", None)

    if channel == "rcs":
        for text_field in ("text_message", "template_message", "card_title", "card_description"):
            val = item.get(text_field)
            if val and isinstance(val, str):
                _, g_warns = lint_and_fix_body(val)
                grammar_warnings.extend(g_warns)

        for c_idx, card in enumerate(item.get("carousel_cards") or []):
            if isinstance(card, dict):
                for field in ("card_title", "card_description", "cardTitle", "cardDescription", "body"):
                    if card.get(field):
                        _, g_warns = lint_and_fix_body(card[field])
                        grammar_warnings.extend(
                            {**warning, "component": f"Card {c_idx + 1}"} for warning in g_warns
                        )
                _inspect_image_aspect_ratio(
                    card, aspect_warnings, "rcs", "carousel", f"Card {c_idx + 1} Image"
                )
        _inspect_image_aspect_ratio(item, aspect_warnings, "rcs", "richcard", "Rich Card Image")

    blocked_aspect = [w for w in aspect_warnings if w.get("blocked")]
    item["aspect_ratio_warnings"] = aspect_warnings
    item["aspect_ratio_blocked"] = bool(blocked_aspect) or (
        channel == "rcs" and item.get("aspect_ratio_blocked", False)
    )
    if item["aspect_ratio_blocked"]:
        item["aspect_ratio_block_reason"] = (
            blocked_aspect[0]["error"]
            if blocked_aspect
            else item.get("aspect_ratio_error")
            or "Image is not in recommended aspect ratio. Template will NOT be created."
        )
    else:
        item.pop("aspect_ratio_block_reason", None)
        if channel == "whatsapp":
            item.pop("aspect_ratio_error", None)
    item["grammar_warnings"] = grammar_warnings

    body_text = next(
        (str(c.get("text", "")) for c in components if isinstance(c, dict) and c.get("type") == "BODY"), ""
    )
    header_comp = next((c for c in components if isinstance(c, dict) and c.get("type") == "HEADER"), None)
    footer_text = next(
        (str(c.get("text", "")) for c in components if isinstance(c, dict) and c.get("type") == "FOOTER"), ""
    )
    buttons_list = next(
        (c.get("buttons", []) for c in components if isinstance(c, dict) and c.get("type") == "BUTTONS"), []
    )

    item["compliance_warnings"] = (
        _inspect_rcs_compliance(item)
        if channel == "rcs"
        else validate_meta_technical_compliance(
            body_text=body_text,
            header_text=header_comp.get("text") if header_comp else None,
            footer_text=footer_text,
            buttons=buttons_list,
            header_format=header_comp.get("format") if header_comp else None,
            declared_category=item.get("category", "MARKETING"),
            use_ai=use_ai,
            client=account,
        )
    )
    return item


def _inspect_template_quality_and_warnings(
    submissions: list, channel: str = "whatsapp", account: str = "bajaj", use_ai: bool = False,
    verify_inventory: bool = True,
) -> list[dict]:
    """
    Inspect image dimensions, text grammar/spelling, and cross-reference with live WABA list.
    Attaches aspect ratio warnings, spelling typos, duplicate warnings, and suggested fixes.
    """
    from loader import detect_spreadsheet_account

    acc = account.lower().strip()
    account_detection = detect_spreadsheet_account(submissions, current_account=acc)

    inventory_error = None
    try:
        live_templates = (fetch_whatsapp_templates(client=acc) if channel == "whatsapp" else _fetch_rcs_inventory(acc)) if verify_inventory else []
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        live_templates = []
        inventory_error = str(exc.detail)
    live_names = {
        (lt.get("template_name") or lt.get("viTemplate", {}).get("name") or "").strip().lower()
        for lt in live_templates
        if lt.get("template_name") or lt.get("viTemplate", {}).get("name")
    }
    previews = [
        _json_safe(_inspect_single_submission(s, live_names, account_detection, account, channel, use_ai=use_ai))
        for s in submissions
    ]
    if channel in ("whatsapp", "rcs"):
        for preview in previews:
            preview.update(
                inventory_status="unverified" if inventory_error or not verify_inventory else "verified",
                inventory_error=inventory_error,
                submission_ready=verify_inventory and not bool(inventory_error) and not preview.get("language_review_required", False),
            )
            if inventory_error or not verify_inventory:
                preview["already_exists_on_waba"] = None
                preview["exists_on_waba"] = None
    return previews


def _whatsapp_input_diagnostic(filename: str) -> str:
    return (
        f"Could not detect customer-facing WhatsApp content in '{filename}'. "
        "Upload any CSV/XLS/XLSX layout containing a message, copy, content, or text column; "
        "template name, category, language, header, and CTA fields are optional and inferred when absent."
    )


def _explicit_submission_destination(account: str, channel: str, current_user: dict) -> tuple[str, str]:
    acc, chan = account.lower().strip(), channel.lower().strip()
    if not acc or acc in {"all", "unassigned"}:
        raise HTTPException(status_code=400, detail="Select a real account before previewing or submitting.")
    if chan not in {"whatsapp", "rcs", "sms"}:
        raise HTTPException(status_code=400, detail="Select a real submission channel.")
    require_tenant_access(acc, current_user)
    if acc not in {"tata", *(item["id"] for item in DEFAULT_ACCOUNTS)} and acc not in {item["id"] for item in load_accounts()}:
        raise HTTPException(status_code=400, detail="Unknown submission account.")
    return acc, chan

_WHATSAPP_LANGUAGE_CODES = frozenset({"en", "hi", "mr", "gu", "pa", "bn", "ta", "te", "kn", "ml", "ur", "or", "as"})

from upload_review import parse_template_overrides, apply_template_overrides


def _parse_language_overrides(value: str | None, channel: str) -> dict[str, str]:
    if value is None:
        return {}
    try:
        overrides = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="language_overrides must be a JSON object of source_ref to language code.") from exc
    if not isinstance(overrides, dict) or any(
        not isinstance(source_ref, str) or not source_ref
        or not isinstance(language, str) or language not in _WHATSAPP_LANGUAGE_CODES
        for source_ref, language in overrides.items()
    ):
        raise HTTPException(
            status_code=400,
            detail="language_overrides must map exact source_ref values to supported language codes: en, hi, mr, gu, pa, bn, ta, te, kn, ml, ur, or, as.",
        )
    if overrides and channel != "whatsapp":
        raise HTTPException(status_code=400, detail="language_overrides are only supported for WhatsApp.")
    return overrides


def _apply_language_overrides(submissions: list, overrides: dict[str, str]) -> None:
    source_refs = {submission.source_ref for submission in submissions}
    unknown = overrides.keys() - source_refs
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"language_overrides contains unknown source_ref values: {', '.join(sorted(unknown))}",
        )
    for submission in submissions:
        if submission.source_ref in overrides:
            submission.language = overrides[submission.source_ref]


def _destination_waba_id(account: str, required: bool) -> str | None:
    """Local review may lack configured identity; submission must resolve it."""
    try:
        return str(get_waba_id(account) or "")
    except OSError:
        if required:
            raise
        return None


def _validate_upload_destination(
    path: str, suffix: str, account: str, channel: str, *, require_waba: bool = True,
) -> None:
    """Reject explicit spreadsheet routing fields, including ones a channel loader ignores."""
    channel_aliases = {"wa": "whatsapp", "whatsapp": "whatsapp", "rcs": "rcs", "sms": "sms"}
    import csv
    from loader import _has_whatsapp_table_headers, _whatsapp_import_channel
    from rcs_loader import _has_rcs_table_headers

    has_table_headers = _has_whatsapp_table_headers if channel == "whatsapp" else _has_rcs_table_headers

    def validate(rows, client_brief=False, native_brief=False):
        expected_waba = None
        expected_bot = None
        for index, raw in enumerate(rows, 2):
            row = {str(key).strip().lower().replace(" ", "_"): str(value).strip()
                   for key, value in raw.items() if key and value is not None}
            if client_brief:
                index = row.get("excel_row") or index
                row["channel"] = channel_aliases.get(row.get("channel", "").lower(), row.get("channel", ""))
            if native_brief and row.get("channel") and _whatsapp_import_channel(row["channel"]) != channel:
                continue
            for field in ("client", "account"):
                if row.get(field) and row[field].lower() != account:
                    raise HTTPException(status_code=400, detail=f"Row {index}: account does not match the selected destination.")
            if not native_brief and row.get("channel") and row["channel"].lower() != channel:
                raise HTTPException(status_code=400, detail=f"Row {index}: channel does not match the selected destination.")
            if channel == "whatsapp" and row.get("waba_id"):
                if expected_waba is None:
                    expected_waba = _destination_waba_id(account, require_waba)
                if expected_waba is not None and row["waba_id"] != expected_waba:
                    raise HTTPException(status_code=400, detail=f"Row {index}: WABA does not match the selected account.")
            if channel == "rcs" and row.get("bot_id"):
                if expected_bot is None:
                    expected_bot = str(get_rcs_bot_id(account) or "")
                if row["bot_id"] != expected_bot:
                    raise HTTPException(status_code=400, detail=f"Row {index}: RCS bot ID does not match the selected account.")

    if suffix == ".xlsx":
        from client_brief import read_client_brief_rows

        brief_rows = read_client_brief_rows(path)
        if brief_rows is not None:
            validate(
                (row for row in brief_rows
                 if channel_aliases.get(str(row.get("channel", "")).strip().lower()) == channel),
                client_brief=True,
            )
            return
    if channel == "sms":
        # DLT's loader validates every row's ownership, including legacy XLS files.
        return
    if suffix in (".xlsx", ".xls"):
        from sms_brief import _read_sheets

        for sheet_name, rows in _read_sheets(path, f"upload{suffix}"):
            first = next((index for index, row in enumerate(rows) if any(value is not None and value != "" for value in row)), None)
            if first is None:
                continue
            headers = rows[first]
            native = not has_table_headers(headers)
            sheet_channel = _whatsapp_import_channel(sheet_name)
            if native and sheet_channel and sheet_channel != channel:
                continue
            validate((dict(zip(headers, row)) for row in rows[first + 1:]), native_brief=native)
            if native:
                for row in rows:
                    if len(row) >= 2 and str(row[0] or "").strip().lower() in {"client", "account", "waba_id", "bot_id"}:
                        validate([{row[0]: row[1]}], native_brief=True)
    else:
        with open(path, newline="", encoding="utf-8-sig") as source:
            reader = csv.DictReader(source)
            validate(reader, native_brief=not has_table_headers(reader.fieldnames or []))


@app.post("/api/preview")
async def preview_file(
    file: UploadFile = File(...),
    account: str = Query(...),
    channel: str = Query(...),
    user: str = Query("Anonymous Operator"),
    use_ai: bool = Query(False),
    verify_inventory: bool = Query(True),
    current_user: dict = Depends(get_current_user),
    language_overrides: str | None = Form(None),
    template_overrides: str | None = Form(None),
):
    account, channel = _explicit_submission_destination(account, channel, current_user)
    overrides = _parse_language_overrides(language_overrides, channel)
    edits = parse_template_overrides(template_overrides, channel)
    acc = account
    if acc == "apparel":
        raise HTTPException(
            status_code=400,
            detail="The Apparel account is strictly dedicated to RCS Karix-to-MoEngage sync only. Template creation spreadsheets are disabled for Apparel.",
        )
    chan = channel.lower()
    suffix = Path(file.filename or "upload.csv").suffix.lower()
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name
    try:
        await asyncio.to_thread(
            _validate_upload_destination, tmp_path, suffix, account, chan, require_waba=False,
        )
        import_notes: list[str] = []
        if chan == "sms":
            from sms_dlt import load_drafts, preview_drafts
            drafts = await asyncio.to_thread(load_drafts, tmp_path, account, source_filename=file.filename)
            return await asyncio.to_thread(preview_drafts, drafts, account, verify_inventory=verify_inventory)
        elif chan == "rcs":
            if suffix in (".xlsx", ".xls"):
                submissions = await asyncio.to_thread(
                    load_rcs_from_excel, tmp_path, client=account, upload_media=False,
                    source_name=file.filename, import_notes=import_notes,
                )
            else:
                submissions = await asyncio.to_thread(
                    load_rcs_from_csv, tmp_path, client=account,
                    source_name=file.filename, import_notes=import_notes,
                )
            if not submissions:
                log_activity(
                    user=user,
                    action="TEMPLATE_PREVIEW",
                    account=account,
                    channel="rcs",
                    details={"filename": file.filename or "upload.csv", "count": 0},
                    status="failed",
                )
                raise HTTPException(
                    status_code=400,
                    detail=f"No valid RCS templates found in '{file.filename or 'uploaded file'}'. Please make sure the file contains RCS template definitions.",
                )
            _validate_parsed_destination(submissions, account, "rcs")
            apply_template_overrides(submissions, edits, channel, account)
            log_activity(
                user=user,
                action="TEMPLATE_PREVIEW",
                account=account,
                channel="rcs",
                details={
                    "filename": file.filename or "upload.csv",
                    "count": len(submissions),
                },
                status="success",
            )
            previews = _inspect_template_quality_and_warnings(
                submissions, channel="rcs", account=account, verify_inventory=verify_inventory,
            )
            for preview in previews:
                preview["source_file"] = file.filename or "upload.csv"
                preview["review_edits_active"] = bool(edits)
                preview["grammar_autofix_enabled"] = not bool(edits)
            if import_notes and previews:
                previews[0]["import_notes"] = import_notes
            return previews

        # WhatsApp
        if suffix in (".xlsx", ".xls"):
            submissions = await asyncio.to_thread(
                load_from_excel, tmp_path, client=account, source_name=file.filename, import_notes=import_notes,
            )
        else:
            submissions = await asyncio.to_thread(
                load_from_csv, tmp_path, client=account, source_name=file.filename, import_notes=import_notes,
            )

        if not submissions:
            log_activity(
                user=user,
                action="TEMPLATE_PREVIEW",
                account=account,
                channel="whatsapp",
                details={"filename": file.filename or "upload.csv", "count": 0},
                status="failed",
            )
            raise HTTPException(
                status_code=400,
                detail=_whatsapp_input_diagnostic(file.filename or "uploaded file"),
            )
        _validate_parsed_destination(submissions, account, "whatsapp", require_waba=False)
        _apply_language_overrides(submissions, overrides)
        apply_template_overrides(submissions, edits, channel, account)

        log_activity(
            user=user,
            action="TEMPLATE_PREVIEW",
            account=account,
            channel="whatsapp",
            details={
                "filename": file.filename or "upload.csv",
                "count": len(submissions),
            },
            status="success",
        )
        previews = _inspect_template_quality_and_warnings(
            submissions, channel="whatsapp", account=account,
            use_ai=use_ai and verify_inventory, verify_inventory=verify_inventory,
        )
        for preview in previews:
            preview["source_file"] = file.filename or "upload.csv"
            preview["review_edits_active"] = bool(edits)
            preview["grammar_autofix_enabled"] = not bool(edits)
        if import_notes and previews:
            previews[0]["import_notes"] = import_notes
        return previews
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Preview failed for %s (%s): %s", account, channel, exc)
        log_error(
            message=f"Preview failed for {account} ({channel}): {exc!s}",
            exc=exc,
            account=account,
            channel=channel,
            category="PREVIEW_ERROR",
            module="api.py",
            function="preview_file",
            context={"filename": file.filename},
        )
        raise HTTPException(
            status_code=400,
            detail=f"Preview failed for {channel}: {exc!s}",
        ) from exc
    finally:
        os.unlink(tmp_path)


def _validate_parsed_destination(
    submissions: list, account: str, channel: str, *, require_waba: bool = True,
) -> None:
    expected_waba = _destination_waba_id(account, require_waba) if channel == "whatsapp" else None
    expected_bot = str(get_rcs_bot_id(account) or "") if channel == "rcs" else None
    for submission in submissions:
        if str(submission.client or "").strip().lower() != account or submission.channel != channel:
            raise HTTPException(status_code=400, detail="Template row does not belong to the selected account/channel.")
        if expected_waba is not None and (require_waba or submission.waba_id) and str(submission.waba_id or "") != expected_waba:
            raise HTTPException(status_code=400, detail="Template row WABA does not belong to the selected account.")
        if expected_bot is not None and submission.bot_id and str(submission.bot_id) != expected_bot:
            raise HTTPException(status_code=400, detail="Template row RCS bot does not belong to the selected account.")


async def _submit_rcs_batch(
    tmp_path: str,
    suffix: str,
    acc: str,
    user: str,
    skip_duplicates: bool,
    filename: str,
    current_user: dict,
    template_overrides: dict | None = None,
) -> dict:
    # RCS credentials/media/bot identity must never be rerouted after parsing.
    acc = acc.lower().strip()
    require_tenant_access(acc, current_user)
    QUEUE_MANAGER.bind_event_loop()
    bot_id = get_rcs_bot_id(acc)
    import_notes: list[str] = []
    subs = (
        await asyncio.to_thread(
            load_rcs_from_excel, tmp_path, client=acc, upload_media=False,
            source_name=filename, import_notes=import_notes,
        )
        if suffix in (".xlsx", ".xls")
        else await asyncio.to_thread(
            load_rcs_from_csv, tmp_path, client=acc, source_name=filename, import_notes=import_notes,
        )
    )
    if not subs:
        raise HTTPException(status_code=400, detail=f"No valid RCS templates found in '{filename}' to submit.")
    _validate_parsed_destination(subs, acc, "rcs")
    apply_template_overrides(subs, template_overrides or {}, "rcs", acc)
    if template_overrides:
        for submission in subs:
            review = _inspect_single_submission(submission, set(), {}, acc, "rcs")
            errors = [warning.get("issue", "Invalid RCS template") for warning in review["compliance_warnings"] if warning.get("severity") == "error"]
            if errors:
                raise HTTPException(status_code=400, detail="Edited RCS template: " + "; ".join(errors))

    results_by_index: list[dict | None] = [None] * len(subs)
    preliminary: dict[int, RcsSubmissionResult] = {}
    to_submit = []
    live_map = {}
    if skip_duplicates:
        for template in await asyncio.to_thread(_fetch_rcs_inventory, acc):
            if not isinstance(template, dict):
                continue
            vi = template.get("viTemplate") if isinstance(template.get("viTemplate"), dict) else {}
            live_bot = str(template.get("botId") or vi.get("botId") or "")
            if live_bot and live_bot != bot_id:
                continue
            name = vi.get("name") or template.get("template_name") or ""
            try:
                key = normalize_rcs_template_name(str(name)).lower()
            except ValueError:
                continue
            live_map[key] = template
    seen: set[str] = set()
    for index, submission in enumerate(subs):
        error = None
        status = RcsSubmissionStatus.FAILED
        approval = "unknown"
        provider = None
        ref = None
        if str(submission.client or "").lower().strip() != acc or submission.channel != "rcs":
            error = "RCS template payload does not belong to the selected tenant/channel."
        elif submission.bot_id and submission.bot_id != bot_id:
            error = "RCS template bot does not belong to the selected account."
        else:
            submission.bot_id = bot_id
            try:
                key = normalize_rcs_template_name(str(submission.template_name or "")).lower()
            except ValueError as exc:
                error = str(exc)
            if not error and getattr(submission, "aspect_ratio_blocked", False):
                status = RcsSubmissionStatus.BLOCKED_ASPECT_RATIO
                approval = "blocked_aspect_ratio"
                error = f"BLOCKED (Invalid Aspect Ratio): {submission.aspect_ratio_error or 'Unsupported image aspect ratio.'}"
            if not error:
                provider = live_map.get(key)
                if provider is not None:
                    status = RcsSubmissionStatus.DUPLICATE
                    approval = _rcs_approval_status(provider.get("status"))
                    ref = str(provider.get("templateId") or provider.get("id") or "") or None
                    error = f"RCS template already exists on the selected bot ({approval.upper()}) — skipped duplicate submission."
                elif key in seen:
                    status = RcsSubmissionStatus.DUPLICATE
                    error = "Duplicate RCS template within uploaded file — skipped duplicate submission."
                else:
                    to_submit.append((index, submission))
                seen.add(key)
        if error:
            preliminary[index] = RcsSubmissionResult(
                source_ref=submission.source_ref, template_name=submission.template_name,
                status=status, approval_status=approval, error=error,
                provider_ref_id=ref, provider_response=provider, client=acc,
                bot_id=bot_id, submitted_by=user, source_file=filename,
            )

    job_id = f"job_{uuid.uuid4().hex}"
    create_job_with_tasks(
        tenant_id=acc, channel="rcs", filename=filename, submitted_by=user, job_id=job_id,
        tasks_data=[
            {**rcs_submission_payload(s), "submitted_by": user, "source_file": filename,
             **(asdict(preliminary[index]) if index in preliminary else {"status": "PENDING"})}
            for index, s in enumerate(subs)
        ],
    )
    try:
        for index, result in preliminary.items():
            results_by_index[index] = log_rcs_result(result, RCS_LOG_PATH, task_id=f"task_{job_id}_{index:04d}")
        if to_submit:
            submission_task = asyncio.create_task(asyncio.to_thread(
                run_rcs, [s for _, s in to_submit], RCS_LOG_PATH,
                client=acc, user=user, source_file=filename,
                task_ids=[f"task_{job_id}_{index:04d}" for index, _ in to_submit],
            ))
            cancelled = False
            while True:
                try:
                    entries = await asyncio.shield(submission_task)
                    break
                except asyncio.CancelledError:
                    # A disconnected caller cannot cancel a provider POST, even repeatedly.
                    cancelled = True
                    if submission_task.cancelled():
                        raise RuntimeError("RCS worker cancelled; provider outcome unknown.") from None
            if len(entries) != len(to_submit):
                raise RuntimeError("RCS runner did not return one result for each submitted row")
            for (index, _), entry in zip(to_submit, entries, strict=True):
                results_by_index[index] = entry
            if cancelled:
                raise asyncio.CancelledError
        for entry in results_by_index:
            if entry is None:
                raise RuntimeError("RCS batch contains an unrecorded input row")
            QUEUE_MANAGER.broadcast_event(job_id, "task_update", entry)
    except (Exception, asyncio.CancelledError) as exc:
        from db_queue import fail_unfinished_job
        fail_unfinished_job(job_id, str(exc) or "RCS batch caller cancelled before further dispatch.")
        snapshot = get_job(job_id)
        if snapshot:
            QUEUE_MANAGER.broadcast_event(job_id, "job_status", snapshot)
        raise
    final_job = get_job(job_id)
    if final_job:
        QUEUE_MANAGER.broadcast_event(job_id, "job_status", final_job)
    results = [{**entry, "error": _clean_error_message(entry.get("error"))} for entry in results_by_index]
    duplicates = sum(entry["status"] == "duplicate" for entry in results)
    submitted = sum(entry["status"] == "submitted" for entry in results)
    failed = sum(entry["status"] in ("failed", "blocked_aspect_ratio") for entry in results)
    log_activity(
        user=user, action="TEMPLATE_SUBMISSION", account=acc, channel="rcs",
        details={"filename": filename, "count": len(results), "net_new_submitted": submitted,
                 "duplicates_skipped": duplicates, "successful": submitted + duplicates,
                 "failed": failed, "templates": [entry["template_name"] for entry in results]},
        status="success" if submitted + duplicates else "failed",
    )
    return {
        "account": acc, "channel": "rcs",
        "job_id": job_id, "status": final_job["status"] if final_job else "COMPLETED",
        "total": len(subs), "submitted": submitted, "skipped_duplicates": duplicates,
        "blocked_aspect_ratio": sum(entry["status"] == "blocked_aspect_ratio" for entry in results),
        "results": [_json_safe(entry) for entry in results],
        "import_notes": import_notes,
    }


async def _submit_wa_batch(
    tmp_path: str,
    suffix: str,
    acc: str,
    user: str,
    skip_duplicates: bool,
    fix_grammar: bool,
    filename: str,
    current_user: dict,
    language_overrides: dict[str, str] | None = None,
    template_overrides: dict | None = None,
) -> dict:
    import_notes: list[str] = []
    subs = (
        await asyncio.to_thread(
            load_from_excel, tmp_path, client=acc, source_name=filename, import_notes=import_notes,
        )
        if suffix in (".xlsx", ".xls")
        else await asyncio.to_thread(
            load_from_csv, tmp_path, client=acc, source_name=filename, import_notes=import_notes,
        )
    )
    if not subs:
        raise HTTPException(status_code=400, detail=_whatsapp_input_diagnostic(filename))
    _validate_parsed_destination(subs, acc, "whatsapp")
    _apply_language_overrides(subs, language_overrides or {})
    apply_template_overrides(subs, template_overrides or {}, "whatsapp", acc)
    if template_overrides:
        fix_grammar = False
        for submission in subs:
            _inspect_single_submission(submission, set(), {}, acc, "whatsapp")
    unresolved = [submission.source_ref for submission in subs if not str(submission.language or "").strip()]
    if unresolved:
        raise HTTPException(
            status_code=400,
            detail=f"Language review required before submission for: {', '.join(unresolved)}",
        )


    to_submit = []
    duplicate_entries = []
    seen_in_batch: set[tuple[str, str]] = set()
    results_by_index: list[dict | None] = [None] * len(subs)

    live_map = {}
    if skip_duplicates:
        live_templates = fetch_whatsapp_templates(client=acc)
        expected_waba = str(get_waba_id(acc))
        for template in live_templates:
            name = str(template.get("template_name") or template.get("name") or "").strip().lower()
            language = template.get("language") or template.get("language_code")
            reference = template.get("fb_template_id") or template.get("id")
            if not name or not language or not reference:
                continue
            if any(
                template.get(key) is not None and str(template[key]) != expected_waba
                for key in ("wabaId", "waba_id")
            ):
                continue
            live_map[(name, language)] = template

    for idx, s in enumerate(subs):
        name_key = (s.template_name.strip().lower(), s.language)
        if skip_duplicates and name_key in live_map:
            live_obj = live_map[name_key]
            status_str = str(live_obj.get("template_create_status") or live_obj.get("status", "APPROVED")).upper()
            approval_val = (
                _STATUS_MAP.get(status_str, ApprovalStatus.APPROVED).value
                if status_str in _STATUS_MAP
                else status_str.lower()
            )
            ref_id = str(live_obj.get("fb_template_id", "") or live_obj.get("sno", "") or "")
            dupe_res = SubmissionResult(
                source_ref=s.source_ref,
                template_name=s.template_name,
                status=SubmissionStatus.DUPLICATE,
                provider_ref_id=ref_id,
                error=f"Template already active on WABA ({approval_val.upper()}) — automatically skipped duplicate submission.",
                provider_response=live_obj,
                approval_status=ApprovalStatus(approval_val)
                if approval_val in ("approved", "pending", "rejected")
                else ApprovalStatus.APPROVED,
                client=acc,
                channel="whatsapp",
                submitted_by=user,
                source_file=filename,
            )
            entry_dict = asdict(dupe_res)
            duplicate_entries.append(entry_dict)
            results_by_index[idx] = entry_dict
            seen_in_batch.add(name_key)
        elif name_key in seen_in_batch:
            dupe_res = SubmissionResult(
                source_ref=s.source_ref,
                template_name=s.template_name,
                status=SubmissionStatus.DUPLICATE,
                provider_ref_id="",
                error="Duplicate template within uploaded file — automatically skipped duplicate submission.",
                provider_response=None,
                approval_status=ApprovalStatus.PENDING,
                client=acc,
                channel="whatsapp",
                submitted_by=user,
                source_file=filename,
            )
            entry_dict = asdict(dupe_res)
            duplicate_entries.append(entry_dict)
            results_by_index[idx] = entry_dict
        else:
            seen_in_batch.add(name_key)
            to_submit.append((idx, s))

    job_id = f"job_{uuid.uuid4().hex[:12]}"
    task_payloads = []
    for idx, s in enumerate(subs):
        existing_res = results_by_index[idx]
        task_payloads.append(
            {
                **asdict(s),
                **(existing_res or {}),
                "client": acc,
                "channel": "whatsapp",
                "submitted_by": user,
                "source_file": filename,
                "status": existing_res["status"].upper() if existing_res else "PENDING",
                "approval_status": existing_res.get("approval_status", "pending") if existing_res else "pending",
            }
        )

    create_job_with_tasks(
        tenant_id=acc,
        channel="whatsapp",
        filename=filename,
        submitted_by=user,
        tasks_data=task_payloads,
        job_id=job_id,
    )

    try:
        if to_submit:
            submission_task = asyncio.create_task(asyncio.to_thread(
                run, [asdict(s) for _, s in to_submit], LOG_PATH,
                client=acc, user=user, source_file=filename,
                fix_grammar=fix_grammar,
                task_ids=[f"task_{job_id}_{idx:04d}" for idx, _ in to_submit],
            ))
            cancelled = False
            while True:
                try:
                    entries = await asyncio.shield(submission_task)
                    break
                except asyncio.CancelledError:
                    cancelled = True
                    if submission_task.cancelled():
                        raise RuntimeError("WhatsApp worker cancelled; reconcile provider outcomes before retrying.") from None
            if len(entries) != len(to_submit):
                raise RuntimeError("WhatsApp runner did not return one result for each submitted row")
            if cancelled:
                raise asyncio.CancelledError
        from tracker import _row_to_entry_dict
        cleaned_entries = []
        for task in get_job_tasks(job_id):
            entry = _row_to_entry_dict(task)
            entry["error"] = _clean_error_message(entry.get("error"))
            cleaned_entries.append(entry)
            QUEUE_MANAGER.broadcast_event(job_id, "task_update", {"id": task["id"], **entry})
    except (Exception, asyncio.CancelledError) as exc:
        from db_queue import fail_unfinished_job
        fail_unfinished_job(job_id, str(exc) or "WhatsApp batch caller cancelled before further dispatch.")
        snapshot = get_job(job_id)
        if snapshot:
            QUEUE_MANAGER.broadcast_event(job_id, "job_status", snapshot)
        raise

    final_job = get_job(job_id)
    if final_job:
        QUEUE_MANAGER.broadcast_event(job_id, "job_status", final_job)
    if final_job and final_job["status"] not in ("COMPLETED", "PARTIALLY_COMPLETED", "FAILED"):
        raise RuntimeError("WhatsApp batch has unsettled rows; reconcile provider outcomes before retrying.")

    log_activity(
        user=user,
        action="TEMPLATE_SUBMISSION",
        account=acc,
        channel="whatsapp",
        details={
            "filename": filename,
            "count": len(cleaned_entries),
            "net_new_submitted": len(to_submit),
            "duplicates_skipped": len(duplicate_entries),
            "templates": [e.get("template_name") for e in cleaned_entries],
            "successful": len([e for e in cleaned_entries if e.get("status") in ("submitted", "duplicate")]),
            "failed": len([e for e in cleaned_entries if e.get("status") == "failed"]),
        },
        status="success" if any(e.get("status") in ("submitted", "duplicate") for e in cleaned_entries) else "failed",
    )
    blocked_count = len(
        [
            e
            for e in cleaned_entries
            if e.get("approval_status") == "blocked_aspect_ratio" or e.get("status") == "blocked_aspect_ratio"
        ]
    )
    return {
        "account": acc, "channel": "whatsapp",
        "job_id": job_id,
        "status": final_job.get("status", "COMPLETED") if final_job else "COMPLETED",
        "total": len(subs),
        "submitted": len(to_submit),
        "skipped_duplicates": len(duplicate_entries),
        "blocked_aspect_ratio": blocked_count,
        "results": [_json_safe(e) for e in cleaned_entries],
        "import_notes": import_notes,
    }




@app.post("/api/submit")
async def submit_file(
    file: UploadFile = File(...),
    account: str = Query(...),
    channel: str = Query(...),
    expected_account: str = Query(...),
    expected_channel: str = Query(...),
    user: str = Query("Anonymous Operator"),
    fix_grammar: bool = Query(True),
    skip_duplicates: bool = Query(True),
    expected_rcs_bot_id: str | None = Query(None),
    current_user: dict = Depends(get_current_user),
    language_overrides: str | None = Form(None),
    template_overrides: str | None = Form(None),
):
    acc, chan = _explicit_submission_destination(account, channel, current_user)
    overrides = _parse_language_overrides(language_overrides, chan)
    edits = parse_template_overrides(template_overrides, chan)
    if (expected_account, expected_channel) != (acc, chan):
        raise HTTPException(status_code=409, detail="Destination changed since review. Preview again before submitting.")
    if acc == "apparel":
        raise HTTPException(
            status_code=400,
            detail="The Apparel account is strictly dedicated to RCS Karix-to-MoEngage sync only. Template creation spreadsheets are disabled for Apparel.",
        )
    if chan == "rcs" and expected_rcs_bot_id:
        _verify_rcs_destination(acc, expected_rcs_bot_id)
    suffix = Path(file.filename or "upload.csv").suffix.lower()
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name
    try:
        await asyncio.to_thread(_validate_upload_destination, tmp_path, suffix, acc, chan)
        if chan == "sms":
            from sms_dlt import load_drafts
            from sms_dlt_api import enqueue
            drafts = await asyncio.to_thread(load_drafts, tmp_path, acc, source_filename=file.filename)
            return await enqueue(drafts, acc, current_user["name"], file.filename or "upload.csv", skip_duplicates)
        elif chan == "rcs":
            return await _submit_rcs_batch(
                tmp_path,
                suffix,
                acc,
                user,
                skip_duplicates,
                file.filename or "upload.csv",
                current_user,
                template_overrides=edits,
            )
        return await _submit_wa_batch(
            tmp_path,
            suffix,
            acc,
            user,
            skip_duplicates,
            fix_grammar,
            file.filename or "upload.csv",
            current_user,
            language_overrides=overrides,
            template_overrides=edits,
        )
    except HTTPException as http_exc:
        log_error(
            message=f"Submission failed for {acc} ({chan}): {http_exc.detail}",
            exc=http_exc,
            account=acc,
            channel=chan,
            category="SUBMISSION_HTTP_ERROR",
            module="api.py",
            function="submit_file",
            context={"filename": file.filename, "status_code": http_exc.status_code},
        )
        raise
    except Exception as exc:
        logger.exception("Submission failed for %s (%s): %s", acc, chan, exc)
        log_error(
            message=f"Submission failed for {acc} ({chan}): {exc!s}",
            exc=exc,
            account=acc,
            channel=chan,
            category="SUBMISSION_ERROR",
            module="api.py",
            function="submit_file",
            context={"filename": file.filename},
        )
        raise HTTPException(
            status_code=400,
            detail=f"Submission failed for {acc} ({chan}): {exc!s}",
        ) from exc
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


@app.get("/api/jobs/{job_id}")
def get_job_endpoint(job_id: str, reconcile: bool = Query(False), current_user: dict = Depends(get_current_user)):
    """Fetch status and per-template tasks for an asynchronous ingestion job."""
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
    require_tenant_access(job["tenant_id"], current_user)
    if job["channel"] == "sms":
        from sms_dlt import sms_task_registration_outcome
    if reconcile and job["channel"] == "sms":
        from sms_dlt import reconcile_job
        from vilpower_client import VilpowerUnavailable

        try:
            reconcile_job(job_id, job["tenant_id"])
        except VilpowerUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        job = get_job(job_id)
    tasks = get_job_tasks(job_id)
    return {
        "job": _json_safe(job),
        "tasks": [_json_safe({
            **{key: value for key, value in t.items() if key != "payload_json"},
            **({"registration_outcome": sms_task_registration_outcome(t)} if job["channel"] == "sms" else {}),
        }) for t in tasks],
    }


@app.get("/api/jobs/{job_id}/stream")
async def stream_job_endpoint(job_id: str, current_user: dict = Depends(get_current_user)):
    """Server-Sent Events (SSE) stream yielding real-time per-task progress and job completion events."""
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
    require_tenant_access(job["tenant_id"], current_user)

    return StreamingResponse(
        QUEUE_MANAGER.sse_event_stream(job_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/jobs/{job_id}/resume")
async def resume_job_endpoint(job_id: str, current_user: dict = Depends(get_current_user)):
    """Resume a job currently paused due to auth expiration (PAUSED_FOR_AUTH)."""
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
    require_tenant_access(job["tenant_id"], current_user)
    QUEUE_MANAGER.bind_event_loop()
    resumed = QUEUE_MANAGER.notify_credentials_updated(job["tenant_id"])
    return {"ok": True, "resumed_jobs": resumed}


@app.post("/api/webhooks/karix/{tenant}")
async def karix_webhook_endpoint(
    tenant: str,
    request: Request,
    token: str | None = Query(None),
    x_webhook_token: str | None = Header(None, alias="X-Webhook-Token"),
    x_karix_token: str | None = Header(None, alias="X-Karix-Token"),
    authorization: str | None = Header(None, alias="Authorization"),
):
    """
    Real-time webhook receiver for Karix WhatsApp template status updates.
    Enforces Q12 (A + C):
    1. Validates shared webhook secret token header.
    2. Extracts template_name and verifies ground truth via targeted check_status against Karix official API.
    3. Updates database via monotonic state precedence (APPROVED/REJECTED are immutable).
    """
    clean_tenant = tenant.lower().strip()
    configured_secret = os.environ.get(f"{_account_prefix(clean_tenant)}_WEBHOOK_SECRET") or os.environ.get("KARIX_WEBHOOK_SECRET")

    auth_header = (
        authorization.replace("Bearer ", "").strip()
        if authorization and authorization.startswith("Bearer ")
        else authorization
    )
    incoming_token = x_webhook_token or x_karix_token or auth_header or token
    if not incoming_token:
        raise HTTPException(status_code=401, detail="Invalid webhook authentication token.")
    if not configured_secret:
        raise HTTPException(status_code=503, detail="Configure the account webhook secret before accepting provider callbacks.")
    if not secrets.compare_digest(incoming_token.encode("utf-8"), configured_secret.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Invalid webhook authentication token.")

    try:
        body = await request.json()
    except Exception:
        body = {}

    template_name = str(
        body.get("templateName")
        or body.get("template_name")
        or body.get("name")
        or body.get("data", {}).get("name")
        or body.get("data", {}).get("template_name")
        or ""
    ).strip()

    if not template_name:
        return {"ok": True, "note": "Ignored webhook: missing template_name in payload"}

    from submission_client import check_status

    live_status, live_reason, matched = check_status(template_name, client=clean_tenant)
    official_status = live_status.value if live_status else str(body.get("status", "pending")).lower()
    ref_id = str(matched.get("fb_template_id") or matched.get("sno") or "")

    updated_count = update_template_approval_monotonic(
        tenant_id=clean_tenant,
        template_name=template_name,
        new_approval_status=official_status,
        provider_ref_id=ref_id or None,
        approval_reason=live_reason,
    )

    log_activity(
        user="Karix Webhook",
        action="WEBHOOK_APPROVAL_UPDATE",
        account=clean_tenant,
        channel="whatsapp",
        details={
            "template_name": template_name,
            "status": official_status,
            "verified_upstream": True,
            "tasks_updated": updated_count,
        },
        status="success",
    )

    return {
        "ok": True,
        "template_name": template_name,
        "status": official_status,
        "tasks_updated": updated_count,
    }


_approval_poll_locks: dict[tuple[str, str], threading.Lock] = {}
_approval_poll_lock = threading.Lock()
_approval_refresh_lock = threading.Lock()


def refresh_pending_approvals() -> dict:
    """Scheduler read-only reconciliation: one sequential fetch per pending scope."""
    from db import get_db
    if not _approval_refresh_lock.acquire(blocking=False):
        return {"checked_scopes": 0, "skipped": "already_running"}
    try:
        with get_db() as conn:
            scopes = conn.execute(
                """SELECT DISTINCT tenant_id, channel FROM job_tasks
                WHERE approval_status IN ('pending', 'unknown')
                    AND (status IN ('SUBMITTED', 'DUPLICATE')
                         OR (channel = 'sms' AND tenant_id = 'tata' AND status = 'FAILED'))
                    AND channel IN ('whatsapp', 'rcs', 'sms')
                ORDER BY tenant_id, channel"""
            ).fetchall()
        results = {}
        for row in scopes:
            account, channel = row["tenant_id"], row["channel"]
            if account in ("all", "unassigned") or (channel == "sms" and account != "tata"):
                continue
            try:
                results[f"{account}:{channel}"] = _poll_scoped_approvals(account, channel, "Approval Scheduler")
            except Exception:
                # Preserve pending/unknown outcomes on outage, never submit or replay.
                logger.exception("Approval refresh deferred for %s/%s", account, channel)
                results[f"{account}:{channel}"] = {"error": "provider_unavailable"}
        return {"checked_scopes": len(results), "results": results}
    finally:
        _approval_refresh_lock.release()


@app.post("/api/poll")
def poll(
    account: str = Query("bajaj"),
    channel: str = Query("whatsapp"),
    user: str = Query("Anonymous Operator"),
    current_user: dict = Depends(get_current_user),
):
    require_tenant_access(account, current_user)
    acc = account.lower()
    chan = channel.lower()
    return _poll_scoped_approvals(acc, chan, user)


def _poll_scoped_approvals(acc: str, chan: str, user: str) -> dict:
    with _approval_poll_lock:
        lock = _approval_poll_locks.setdefault((acc, chan), threading.Lock())
    if not lock.acquire(blocking=False):
        return {"checked": 0, "updated": 0, "skipped": "already_running"}
    try:
        if chan == "sms":
            from sms_dlt import poll_approvals
            return poll_approvals(acc)
        if chan == "rcs":
            configured_bots = set(get_rcs_bot_ids(acc))
            pending = [entry for entry in load_rcs_log(RCS_LOG_PATH, client=acc, pending_only=True)
                       if entry.get("bot_id") in configured_bots]
            if not pending:
                return {"checked": 0, "updated": 0}
            inventory = {}
            for bot_id in sorted({entry["bot_id"] for entry in pending}):
                for template in _fetch_rcs_inventory(acc, bot_id=bot_id):
                    if not isinstance(template, dict):
                        continue
                    vi = template.get("viTemplate") if isinstance(template.get("viTemplate"), dict) else {}
                    live_bot = str(template.get("botId") or vi.get("botId") or bot_id)
                    live_esme = template.get("esmeaddr")
                    if live_bot != bot_id or (live_esme is not None and str(live_esme) != str(get_rcs_esmeaddr(acc))):
                        continue
                    ref = str(template.get("templateId") or template.get("id") or "")
                    if ref:
                        inventory.setdefault((bot_id, ref), []).append(template)
            updates = {}
            for entry in pending:
                matches = inventory.get((entry["bot_id"], str(entry["provider_ref_id"])), [])
                if len(matches) != 1:
                    continue
                live = matches[0]
                vi = live.get("viTemplate") if isinstance(live.get("viTemplate"), dict) else {}
                live_name = live.get("templateName") or live.get("template_name") or vi.get("name")
                if live_name and live_name != entry["template_name"]:
                    continue
                approval = _rcs_approval_status(live.get("status"))
                if approval == "unknown":
                    continue
                updates[entry["task_id"]] = {
                    "approval_status": approval,
                    "approval_reason": live.get("reason") or live.get("rejectionReason"),
                    "provider_response": live,
                }
            updated = update_rcs_results(updates, RCS_LOG_PATH, client=acc)
            log_activity(user=user, action="STATUS_POLL", account=acc, channel="rcs",
                         details={"checked_count": len(pending), "updated_count": updated}, status="success")
            return {"checked": len(pending), "updated": updated}
        if chan != "whatsapp":
            return {"checked": 0, "updated": 0}
        matching = pending_entries(LOG_PATH, client=acc)
        poll_res = poll_pending(LOG_PATH, client=acc, inventory_fetch=_fetch_whatsapp_inventory)
        log_activity(
            user=user,
            action="STATUS_POLL",
            account=acc,
            channel=chan,
            details={
                "checked_count": poll_res.get("checked", len(matching)),
                "updated_count": poll_res.get("updated", 0),
            },
            status="success",
        )
        return _json_safe(poll_res)
    except HTTPException:
        raise
    except Exception as exc:
        # Never leak a 500 on Poll — surface a clean, actionable error (e.g. missing credentials).
        logger.exception("Error in poll for %s (%s): %s", acc, chan, exc)
        raise HTTPException(
            status_code=400,
            detail=f"Poll failed for {acc}: {exc!s}",
        ) from exc
    finally:
        lock.release()


class DeleteTemplatesRequest(BaseModel):
    template_names: list[str] | None = None
    delete_all: bool = False


@app.post("/api/templates/delete")
def delete_templates_endpoint(
    body: DeleteTemplatesRequest,
    account: str = Query("bajaj"),
    channel: str = Query("whatsapp"),
    user: str = Query("Anonymous Operator"),
    current_user: dict = Depends(get_current_user),
):
    """Bulk-delete WhatsApp templates by name list, or all templates on the WABA."""
    require_tenant_access(account, current_user)
    acc = account.lower()
    if channel.lower() != "whatsapp":
        raise HTTPException(status_code=400, detail="Template deletion is only supported for WhatsApp.")

    if not body.template_names and not body.delete_all:
        raise HTTPException(status_code=400, detail="Provide template_names or set delete_all=true.")

    result = delete_templates_bulk(
        template_names=body.template_names,
        client=acc,
        delete_all=body.delete_all,
    )
    log_activity(
        user=user,
        action="TEMPLATE_DELETE",
        account=acc,
        channel="whatsapp",
        details={
            "total": result["total"],
            "deleted": len(result["deleted"]),
            "failed": len(result["failed"]),
            "delete_all": body.delete_all,
        },
        status="success" if not result["failed"] else "partial",
    )
    return _json_safe(result)


@app.post("/api/templates/validate")
def validate_template_endpoint(
    body: TemplateValidationRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Validate template grammar, Meta compliance, and TypeSafe AI semantic quality.
    Classifies into UTILITY/MARKETING/AUTHENTICATION and scores Meta rejection risk.
    """
    from grammar_checker import validate_template_pre_submission

    result = validate_template_pre_submission(
        body_text=body.body_text,
        declared_category=body.declared_category,
        header_text=body.header_text,
        footer_text=body.footer_text,
        buttons=body.buttons,
        header_format=body.header_format,
        use_ai=body.use_ai,
        client=body.account,
    )
    return _json_safe(result)


@app.post("/api/templates/delete-file")
async def delete_templates_from_file(
    file: UploadFile = File(...),
    account: str = Query("bajaj"),
    channel: str = Query("whatsapp"),
    user: str = Query("Anonymous Operator"),
    current_user: dict = Depends(get_current_user),
):
    """Delete WhatsApp templates parsed from an uploaded spreadsheet (CSV / XLSX)."""
    require_tenant_access(account, current_user)
    acc = account.lower()
    if channel.lower() != "whatsapp":
        raise HTTPException(status_code=400, detail="File-based template deletion is only supported for WhatsApp.")

    suffix = Path(file.filename or "upload.csv").suffix.lower()
    if suffix not in (".csv", ".xlsx", ".xls"):
        raise HTTPException(status_code=400, detail="Only .csv and .xlsx/.xls files are supported.")

    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name

    try:
        if suffix in (".xlsx", ".xls"):
            subs = await asyncio.to_thread(load_from_excel, tmp_path, client=acc, source_name=file.filename)
        else:
            subs = await asyncio.to_thread(load_from_csv, tmp_path, client=acc, source_name=file.filename)

        if not subs:
            raise HTTPException(status_code=400, detail=_whatsapp_input_diagnostic(file.filename or "uploaded file"))

        # Extract unique template names in order of appearance
        seen = set()
        template_names = []
        for s in subs:
            tname = s.template_name.strip()
            if tname and tname not in seen:
                seen.add(tname)
                template_names.append(tname)

        if not template_names:
            raise HTTPException(status_code=400, detail="No template names extracted from the file.")

        result = await asyncio.to_thread(
            delete_templates_bulk,
            template_names=template_names,
            client=acc,
            delete_all=False,
        )

        log_activity(
            user=user,
            action="TEMPLATE_DELETE_FILE",
            account=acc,
            channel="whatsapp",
            details={
                "filename": file.filename,
                "total_in_file": len(template_names),
                "deleted": len(result["deleted"]),
                "failed": len(result["failed"]),
            },
            status="success" if not result["failed"] else "partial",
        )
        return _json_safe(result)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


@app.post("/api/templates/identify")
async def identify_templates_endpoint(
    file: UploadFile = File(...),
    account: str = Query("bajaj"),
    channel: str = Query("whatsapp"),
    current_user: dict = Depends(get_current_user),
):
    """
    Phase 1: Identify and diff a master template catalog against live Karix WABA templates.
    Classifies each template into WHITELISTED, NOT_WHITELISTED, PENDING, REJECTED, or CONTENT_DRIFT.
    """
    require_tenant_access(account, current_user)
    acc = account.lower()

    suffix = Path(file.filename or "master.csv").suffix.lower()
    if suffix not in (".csv", ".xlsx", ".xls", ".json"):
        raise HTTPException(status_code=400, detail="Only .csv, .xlsx, .xls, and .json files are supported.")

    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name

    try:
        if channel == "sms":
            from sms_dlt import identify_drafts, load_drafts
            rows = json.loads(Path(tmp_path).read_text(encoding="utf-8")) if suffix == ".json" else await asyncio.to_thread(load_drafts, tmp_path, acc, source_filename=file.filename)
            return await asyncio.to_thread(identify_drafts, rows, acc)
        from template_identifier import identify_from_file

        report = await asyncio.to_thread(identify_from_file, tmp_path, client=acc, source_name=file.filename)
        log_activity(
            action="TEMPLATE_IDENTIFICATION",
            account=acc,
            channel="whatsapp",
            user=current_user.get("name", "Operator"),
            details={
                "filename": file.filename,
                "total_master": report.total_master,
                "whitelisted": report.whitelisted_count,
                "missing": report.missing_count,
                "pending": report.pending_count,
                "rejected": report.rejected_count,
                "drift": report.drift_count,
            },
            status="success",
        )
        return _json_safe(report.to_dict())
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


class IdentifyJsonRequest(BaseModel):
    account: str = "bajaj"
    channel: str = "whatsapp"
    templates: list[dict[str, Any]]


@app.post("/api/templates/identify-json")
def identify_templates_json_endpoint(
    body: IdentifyJsonRequest,
    current_user: dict = Depends(get_current_user),
):
    """Run Phase 1 Identification directly on a JSON list of master templates."""
    require_tenant_access(body.account, current_user)
    if body.channel == "sms":
        from sms_dlt import identify_drafts
        return identify_drafts(body.templates, body.account)
    from template_identifier import identify_master_templates

    report = identify_master_templates(body.templates, client=body.account)
    return _json_safe(report.to_dict())


@app.get("/api/postman/rcs-fetch-templates")
def get_postman_rcs_fetch_templates():
    """Return the Postman Collection v2.1 JSON for Karix RCS fetchTemplates."""
    path = Path("docs/postman/Karix_RCS_fetchTemplates.postman_collection.json")
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    raise HTTPException(status_code=404, detail="Postman collection not found")


@app.get("/api/accounts")
def get_accounts(current_user: dict = Depends(get_current_user)):
    accs = load_accounts()
    tenant = str(current_user.get("tenant_id", "all")).lower().strip()
    role = str(current_user.get("role", "operator")).lower().strip()
    if role != "superadmin":
        allowed = TATA_SUB_ACCOUNTS if tenant == "tata" else {tenant}
        accs = [a for a in accs if a.get("id") in allowed]

    # The account store describes labels, not the active RCS destination. Do not
    # write these computed values back to accounts.json or expose credential fields.
    public_fields = (
        "id", "name", "entity", "type", "is_builtin", "group",
        "headers", "channels", "description", "portal_username", "rcs_username",
    )
    visible = []
    for account in accs:
        account_id = account["id"]
        prefix = _account_prefix(account_id)
        info = {key: account[key] for key in public_fields if key in account}
        info["portal_username"] = os.environ.get(f"{prefix}_PORTAL_USER") or info.get("portal_username", "")
        info["rcs_username"] = (
            os.environ.get(f"{prefix}_KARIX_USER")
            or os.environ.get(f"{prefix}_RCS_USERNAME")
            or os.environ.get(f"{prefix}_RCS_USER")
            or info.get("rcs_username", "")
        )
        try:
            bot_id = get_rcs_bot_id(account_id)
        except OSError:
            bot_id = ""
        if bot_id:
            info["rcs_bot_id"] = bot_id
            info["rcs_bot_name"] = get_rcs_bot_name(account_id)
        visible.append(info)
    return visible


def _verify_rcs_destination(account: str, expected_bot_id: str | None) -> None:
    """Refuse to submit if the bot changed since the operator reviewed it."""
    if not expected_bot_id:
        return
    try:
        actual_bot_id = get_rcs_bot_id(account)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"RCS bot is not configured for {account.upper()}.") from exc
    if actual_bot_id != expected_bot_id:
        raise HTTPException(
            status_code=409,
            detail=f"RCS bot for {account.upper()} changed since confirmation. Refresh account settings before submitting.",
        )


@app.post("/api/accounts")
def create_account(body: AccountCreate, current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "superadmin":
        raise HTTPException(status_code=403, detail="Only platform administrators may create organizations.")
    user = current_user["name"]
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Account name is required.")

    if body.id and body.id.strip():
        acc_id = re.sub(r"[^a-z0-9_]", "_", body.id.strip().lower()).strip("_")
    else:
        acc_id = re.sub(r"[^a-z0-9_]", "_", name.lower().strip()).strip("_")

    if not acc_id:
        raise HTTPException(status_code=400, detail="Invalid account ID generated from name.")

    accounts = load_accounts()
    if any(a.get("id") == acc_id for a in accounts):
        raise HTTPException(status_code=400, detail=f"Account with ID '{acc_id}' already exists.")

    new_acc = {"id": acc_id, "name": name, "is_builtin": False}
    accounts.append(new_acc)
    save_accounts(accounts)

    log_activity(
        user=user,
        action="ACCOUNT_CREATE",
        account=acc_id,
        channel="all",
        details={"name": name, "id": acc_id},
        status="success",
    )
    return new_acc


@app.delete("/api/accounts/{account_id}")
def delete_account(account_id: str, current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "superadmin":
        raise HTTPException(status_code=403, detail="Only platform administrators may delete organizations.")
    user = current_user["name"]
    acc_id = account_id.lower().strip()
    if acc_id in ("bajaj", "tata"):
        raise HTTPException(status_code=400, detail=f"Cannot delete built-in account '{acc_id}'.")

    accounts = load_accounts()
    initial_count = len(accounts)
    accounts = [a for a in accounts if a.get("id") != acc_id]
    if len(accounts) == initial_count:
        raise HTTPException(status_code=404, detail=f"Account '{acc_id}' not found.")

    save_accounts(accounts)

    # Scrub any credentials for this account from credentials.json and os.environ
    prefix = _account_prefix(acc_id)
    cred_json_path = Path("credentials.json")
    if cred_json_path.exists():
        try:
            saved_creds = json.loads(cred_json_path.read_text(encoding="utf-8"))
            if isinstance(saved_creds, dict):
                keys_to_del = [k for k in saved_creds if k.startswith(f"{prefix}_")]
                for k in keys_to_del:
                    del saved_creds[k]
                    os.environ.pop(k, None)
                cred_json_path.write_text(json.dumps(saved_creds, indent=2) + "\n", encoding="utf-8")
        except Exception as exc:
            logger.warning("Error scrubbing config store on account delete: %s", exc)
    env_keys_to_del = [k for k in os.environ if k.startswith(f"{prefix}_")]
    for k in env_keys_to_del:
        os.environ.pop(k, None)

    env_path = Path(".env")
    if env_path.exists():
        try:
            lines = []
            for line in env_path.read_text(encoding="utf-8").splitlines():
                if "=" in line and line.strip().split("=")[0].strip().startswith(f"{prefix}_"):
                    continue
                lines.append(line)
            env_path.write_text("\n".join(lines) + "\n")
        except Exception:
            pass

    log_activity(
        user=user,
        action="ACCOUNT_DELETE",
        account=acc_id,
        channel="all",
        details={"deleted_id": acc_id},
        status="success",
    )
    return {"ok": True}


@app.get("/api/credentials")
def get_credentials(
    account: str = Query("bajaj"),
    channel: str = Query("whatsapp"),
    current_user: dict = Depends(get_current_user),
):
    require_tenant_access(account, current_user)
    """
    Return saved credentials from the server so any device/operator on the team
    instantly shares the single source of truth without re-entering keys.
    """
    _load_env_file()
    acc = account.lower().strip()
    chan = channel.lower().strip()
    if chan == "sms":
        if acc != "tata":
            return {"account": acc, "channel": chan, "provider": "unavailable", "is_configured": False}
        from sms_dlt_api import session_status
        state = session_status(acc, current_user)
        return {**state, "account": acc, "channel": chan, "is_configured": state["configured"],
                "extension_session": False}
    prefix = _account_prefix(acc)
    is_tata = acc == "tata"
    is_bajaj = acc == "bajaj"

    w_tok_key = (
        "TATA_WABA_AUTH_TOKEN" if is_tata else ("BAJAJ_WABA_AUTH_TOKEN" if is_bajaj else f"{prefix}_WABA_AUTH_TOKEN")
    )
    w_id_key = "TATA_WABA_ID" if is_tata else ("BAJAJ_WABA_ID" if is_bajaj else f"{prefix}_WABA_ID")
    b_tok_key = (
        "TATA_KARIX_BEARER_TOKEN"
        if is_tata
        else ("BAJAJ_KARIX_BEARER_TOKEN" if is_bajaj else f"{prefix}_KARIX_BEARER_TOKEN")
    )
    s_key = "TATA_KARIX_SESSION" if is_tata else ("BAJAJ_KARIX_SESSION" if is_bajaj else f"{prefix}_KARIX_SESSION")
    u_key = "TATA_KARIX_USER" if is_tata else ("BAJAJ_KARIX_USER" if is_bajaj else f"{prefix}_KARIX_USER")
    e_id_key = "TATA_ENTITY_ID" if is_tata else ("BAJAJ_ENTITY_ID" if is_bajaj else f"{prefix}_ENTITY_ID")
    l_ck_key = (
        "TATA_KARIX_LOUNGE_COOKIE"
        if is_tata
        else ("BAJAJ_KARIX_LOUNGE_COOKIE" if is_bajaj else f"{prefix}_KARIX_LOUNGE_COOKIE")
    )

    account_obj = next((a for a in load_accounts() if a.get("id") == acc), {})

    waba_id = os.environ.get(w_id_key) or DEFAULT_WABA_IDS.get(acc) or (BAJAJ_WABA_ID if is_bajaj else "")
    waba_auth_token = (
        os.environ.get(w_tok_key)
        or (os.environ.get("WABA_AUTH_TOKEN") if is_bajaj else "")
        or DEFAULT_WABA_AUTH_TOKENS.get(acc, "")
    )
    bearer_token = (
        os.environ.get(b_tok_key)
        or (os.environ.get("KARIX_BEARER_TOKEN") if is_bajaj else "")
        or DEFAULT_PORTAL_BEARER_TOKENS.get(acc, "")
    )
    session = (
        os.environ.get(s_key)
        or (os.environ.get("KARIX_SESSION") if is_bajaj else "")
        or DEFAULT_PORTAL_SESSIONS.get(acc, "")
    )
    user = (
        os.environ.get(u_key)
        or (os.environ.get("KARIX_USER") if is_bajaj else "")
        or DEFAULT_PORTAL_USERS.get(acc, "")
    )
    entity_id = (
        os.environ.get(e_id_key)
        or DEFAULT_ENTITY_IDS.get(acc)
        or ""
    )
    lounge_cookie = os.environ.get(l_ck_key) or (os.environ.get("KARIX_LOUNGE_COOKIE") if is_bajaj else "")
    portal_username = os.environ.get(f"{prefix}_PORTAL_USER") or account_obj.get("portal_username") or ""
    portal_password = os.environ.get(f"{prefix}_PORTAL_PASSWORD") or ""
    template_namespace_id = (
        os.environ.get(f"{prefix}_TEMPLATE_NAMESPACE_ID")
        or (os.environ.get("TATA_TEMPLATE_NAMESPACE_ID") if acc in TATA_SUB_ACCOUNTS else "")
        or GLOBAL_TEMPLATE_NAMESPACE_ID
    )
    sms_key = os.environ.get(f"{prefix}_SMS_KEY") or (os.environ.get("KARIX_SMS_KEY") if is_bajaj else "") or ""
    sms_username = (
        os.environ.get(f"{prefix}_SMS_USERNAME")
        or (os.environ.get("KARIX_SMS_USERNAME") if is_bajaj else "")
        or ""
    )
    sms_encryption_key = (
        os.environ.get(f"{prefix}_SMS_ENCRYPTION_KEY") or (os.environ.get("KARIX_SMS_ENCRYPTION_KEY") if is_bajaj else "") or ""
    )
    sms_sender_id = os.environ.get(f"{prefix}_SMS_SENDER_ID") or ("BAJAJF" if is_bajaj else "TATACP")
    sms_dlr_auth_token = (
        os.environ.get(f"{prefix}_SMS_DLR_AUTH_TOKEN") or (os.environ.get("KARIX_SMS_DLR_AUTH_TOKEN") if is_bajaj else "") or ""
    )

    def optional_identity(getter):
        try:
            return getter(acc)
        except OSError as exc:
            if str(exc).startswith("Missing"):
                return ""
            raise
    rcs_bot_id = os.environ.get(f"{prefix}_RCS_BOT_ID") or account_obj.get("rcs_bot_id") or optional_identity(get_rcs_bot_id)
    rcs_auth_token = os.environ.get(f"{prefix}_RCS_AUTH_TOKEN") or DEFAULT_RCS_AUTH_TOKENS.get(acc, "")
    rcs_esmeaddr = (
        os.environ.get(f"{prefix}_RCS_ESMEADDR")
        or DEFAULT_RCS_ESMEADDRS.get(acc)
        or optional_identity(get_rcs_esmeaddr)
        or ""
    )
    esmeaddr = (
        os.environ.get(f"{prefix}_ESMEADDR")
        or DEFAULT_ESMEADDRS.get(acc)
        or optional_identity(get_esmeaddr)
        or ""
    )
    from portal_sessions import session_record
    extension_session = session_record(acc, chan) is not None
    if extension_session:
        # Synced portal secrets stay server-side, not in browser form state.
        bearer_token = session = user = ""

    if chan == "sms":
        is_configured = bool(sms_key or sms_username)
    elif chan == "whatsapp":
        is_configured = bool(waba_id and (waba_auth_token or bearer_token or extension_session))
    elif chan == "rcs":
        is_configured = bool(rcs_bot_id and rcs_auth_token)
    else:
        is_configured = bool(entity_id)

    result = {
        "account": acc,
        "channel": chan,
        "extension_session": extension_session,
        "waba_id": waba_id or "",
        "waba_auth_token": waba_auth_token or "",
        "bearer_token": bearer_token or "",
        "session": session or "",
        "user": user or "",
        "portal_username": portal_username or "",
        "portal_password": portal_password or "",
        "template_namespace_id": template_namespace_id or GLOBAL_TEMPLATE_NAMESPACE_ID,
        "entity_id": entity_id or "",
        "lounge_cookie": lounge_cookie or "",
        "sms_key": sms_key or "",
        "sms_username": sms_username or "",
        "sms_encryption_key": sms_encryption_key or "",
        "sms_sender_id": sms_sender_id or "",
        "sms_dlr_auth_token": sms_dlr_auth_token or "",
        "rcs_bot_id": rcs_bot_id,
        "rcs_bot_ids": get_rcs_bot_ids(acc),
        "rcs_auth_token": rcs_auth_token,
        "rcs_esmeaddr": rcs_esmeaddr,
        "esmeaddr": esmeaddr,
        "gemini_api_key": (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "") if current_user["role"] == "superadmin" else "",
        "is_configured": is_configured,
        "permanent_defaults": {
            "waba_id": DEFAULT_WABA_IDS.get(acc, BAJAJ_WABA_ID if is_bajaj else ""),
            "rcs_bot_id": DEFAULT_RCS_BOT_IDS.get(acc, ""),
            "rcs_bot_ids": get_rcs_bot_ids(acc),
            "esmeaddr": DEFAULT_ESMEADDRS.get(acc, ""),
            "rcs_esmeaddr": DEFAULT_RCS_ESMEADDRS.get(acc, ""),
            "entity_id": DEFAULT_ENTITY_IDS.get(acc, "110100001654" if is_bajaj else "1001490234791338781"),
            "template_namespace_id": GLOBAL_TEMPLATE_NAMESPACE_ID,
            "portal_username": account_obj.get("portal_username", ""),
        },
    }
    from portal_sessions import load_settings
    saved = load_settings(acc, chan)
    suffixes = {
        "waba_auth_token": "WABA_AUTH_TOKEN", "waba_id": "WABA_ID",
        "esmeaddr": "ESMEADDR",
        "template_namespace_id": "TEMPLATE_NAMESPACE_ID", "entity_id": "ENTITY_ID",
        "portal_username": "PORTAL_USER", "portal_password": "PORTAL_PASSWORD",
        "lounge_cookie": "KARIX_LOUNGE_COOKIE", "sms_key": "SMS_KEY",
        "sms_username": "SMS_USERNAME", "sms_encryption_key": "SMS_ENCRYPTION_KEY",
        "sms_sender_id": "SMS_SENDER_ID", "sms_dlr_auth_token": "SMS_DLR_AUTH_TOKEN",
        "rcs_bot_id": "RCS_BOT_ID", "rcs_esmeaddr": "RCS_ESMEADDR",
    }
    for field, suffix in suffixes.items():
        if f"{prefix}_{suffix}" in saved:
            result[field] = saved[f"{prefix}_{suffix}"]
    if chan == "rcs" and saved.get(f"{prefix}_RCS_ENTITY_ID"):
        result["entity_id"] = saved[f"{prefix}_RCS_ENTITY_ID"]
    if chan == "sms" and saved.get(f"{prefix}_SMS_ENTITY_ID"):
        result["entity_id"] = saved[f"{prefix}_SMS_ENTITY_ID"]
    # Renewable secrets are server-side; blank form fields preserve the current snapshot.
    result.update(bearer_token="", session="", user="", rcs_auth_token="", lounge_cookie="", portal_password="")
    if chan == "whatsapp":
        result["is_configured"] = bool(result["waba_id"] and (extension_session or result["waba_auth_token"]))
    elif chan == "rcs":
        result["is_configured"] = bool(result["rcs_bot_id"] and (extension_session or saved.get(f"{prefix}_RCS_AUTH_TOKEN") or rcs_auth_token))
    return result


def _build_wa_credentials_mapping(creds: CredentialUpdate, prefix: str) -> dict:
    fields = {
        "WABA_AUTH_TOKEN": creds.waba_auth_token, "WABA_ID": creds.waba_id,
        "ESMEADDR": creds.esmeaddr,
        "TEMPLATE_NAMESPACE_ID": creds.template_namespace_id, "ENTITY_ID": creds.entity_id,
        "PORTAL_USER": creds.portal_username, "PORTAL_PASSWORD": creds.portal_password,
        "KARIX_LOUNGE_COOKIE": creds.lounge_cookie,
    }
    return {f"{prefix}_{key}": value.strip() for key, value in fields.items() if value and value.strip()}


def _build_sms_credentials_mapping(creds: CredentialUpdate, prefix: str) -> dict:
    mapping = {}
    fields = [
        (creds.sms_key, f"{prefix}_SMS_KEY"),
        (creds.sms_username, f"{prefix}_SMS_USERNAME"),
        (creds.sms_encryption_key, f"{prefix}_SMS_ENCRYPTION_KEY"),
        (creds.sms_sender_id, f"{prefix}_SMS_SENDER_ID"),
        (creds.sms_dlr_auth_token, f"{prefix}_SMS_DLR_AUTH_TOKEN"),
        (creds.entity_id, f"{prefix}_SMS_ENTITY_ID"),
        (creds.lounge_cookie, f"{prefix}_KARIX_LOUNGE_COOKIE"),
    ]
    for val, key in fields:
        if val is not None and str(val).strip():
            v = str(val).strip()
            mapping[key] = v
    return mapping


def _build_rcs_credentials_mapping(creds: CredentialUpdate, prefix: str) -> dict:
    fields = {
        "RCS_BOT_ID": creds.rcs_bot_id, "RCS_ESMEADDR": creds.rcs_esmeaddr,
        "RCS_ENTITY_ID": creds.entity_id,
    }
    return {f"{prefix}_{key}": value.strip() for key, value in fields.items() if value and value.strip()}


@app.put("/api/credentials")
def update_credentials(creds: CredentialUpdate, current_user: dict = Depends(get_current_user)):
    require_tenant_access(creds.account, current_user)
    if creds.gemini_api_key is not None and current_user["role"] != "superadmin":
        raise HTTPException(status_code=403, detail="Only platform administrators may change shared Gemini credentials.")
    from portal_sessions import save_session, save_settings
    from karix_extension import SessionRequest, validate_session

    acc, chan = creds.account.lower().strip(), creds.channel.lower().strip()
    prefix = _account_prefix(acc)
    if chan not in {"whatsapp", "rcs", "sms"}:
        raise HTTPException(status_code=422, detail="Unsupported credential integration.")
    if chan == "whatsapp" and creds.waba_auth_token and creds.waba_auth_token.strip():
        official_draft = CredentialUpdate(
            account=acc, channel=chan, waba_auth_token=creds.waba_auth_token,
            waba_id=creds.waba_id,
        )
        checked = _test_whatsapp_channel(
            acc, acc, prefix, False, acc == "bajaj", official_draft,
            f"{prefix}_WABA_ID", f"{prefix}_WABA_AUTH_TOKEN",
        )
        if not checked["ok"]:
            raise HTTPException(status_code=422, detail=checked["message"])
    raw_bearer = creds.bearer_token if chan == "whatsapp" else creds.rcs_auth_token or creds.bearer_token
    snapshot = None
    if raw_bearer or creds.session or creds.user:
        try:
            body = SessionRequest(
                account=acc, integration=chan, bearer_token=raw_bearer or "",
                session=creds.session, user=creds.user,
                waba_id=creds.waba_id if chan == "whatsapp" else None,
                esmeaddr=creds.rcs_esmeaddr if chan == "rcs" else creds.esmeaddr,
                bot_id=creds.rcs_bot_id if chan == "rcs" else None,
            )
        except ValidationError:
            raise HTTPException(status_code=422, detail="Invalid or incomplete portal credential snapshot.") from None
        snapshot = validate_session(body)
    if chan == "whatsapp":
        mapping = _build_wa_credentials_mapping(creds, prefix)
    elif chan == "rcs":
        mapping = _build_rcs_credentials_mapping(creds, prefix)
    else:
        mapping = _build_sms_credentials_mapping(creds, prefix)
    if snapshot is not None:
        save_session(snapshot, acc, chan)
    if mapping:
        save_settings(acc, chan, mapping)
    if creds.gemini_api_key and creds.gemini_api_key.strip():
        key = creds.gemini_api_key.strip()
        save_settings("platform", "gemini", {"GEMINI_API_KEY": key, "GOOGLE_API_KEY": key})
    log_activity(
        user=current_user["name"], action="CREDENTIALS_UPDATE", account=acc, channel=chan,
        details={"keys_updated": list(mapping), "storage": "encrypted_database"}, status="success",
    )
    QUEUE_MANAGER.notify_credentials_updated(acc)
    return {"ok": True, "storage": "encrypted_database"}




def _test_rcs_channel(acc: str, acc_name: str, creds: CredentialUpdate | None) -> dict:
    token = None
    if creds:
        raw_token = creds.rcs_auth_token or creds.bearer_token or creds.lounge_cookie
        if raw_token and raw_token.strip():
            token = re.sub(r"^(?:Authorization\s*:\s*)?Bearer(?:\s+|$)", "", raw_token.strip(), flags=re.IGNORECASE).strip()
    try:
        templates = fetch_rcs_templates(
            client=acc, bot_id=creds.rcs_bot_id if creds else None, auth_token=token,
        )
        return {
            "ok": True,
            "message": f"RCS connection verified for {acc_name} ({len(templates)} templates accessible).",
            "template_count": len(templates),
        }
    except (RcsInventoryUnavailable, OSError, ValueError) as exc:
        return {"ok": False, "message": f"RCS connection failed for {acc_name}: {exc}"}


def _test_whatsapp_channel(
    acc: str,
    acc_name: str,
    prefix: str,
    is_tata: bool,
    is_bajaj: bool,
    creds: CredentialUpdate | None,
    w_id_key: str,
    w_tok_key: str,
) -> dict:
    saved_portal_token = os.environ.get(f"{prefix}_KARIX_BEARER_TOKEN") or (
        os.environ.get("KARIX_BEARER_TOKEN") if is_bajaj else None
    )
    from portal_sessions import session_record
    saved_portal_token = saved_portal_token or session_record(acc, "whatsapp") is not None
    official_draft = creds.waba_auth_token.strip() if creds and creds.waba_auth_token else None
    manual_portal = creds is not None and any(value is not None for value in (creds.bearer_token, creds.session, creds.user))
    if manual_portal and not all(value and value.strip() for value in (creds.bearer_token, creds.session, creds.user)):
        return {"ok": False, "message": "A manual portal override requires Bearer Token, Session ID, and User from one request. Otherwise leave manual override off and use Connect extension."}
    portal_requested = manual_portal or (not official_draft and bool(saved_portal_token))
    if portal_requested:
        valid, message = check_portal_credentials(
            acc,
            bearer_token=creds.bearer_token if creds else None,
            session_id=creds.session if creds else None,
            portal_user=creds.user if creds else None,
            waba_id=creds.waba_id.strip() if creds and creds.waba_id else None,
        )
        message = f"{acc_name} WhatsApp: {message}"
        log_activity(
            user=creds.user_name if creds and creds.user_name else "Anonymous Operator",
            action="CREDENTIALS_TEST", account=acc, channel="whatsapp",
            details={"message": message, "valid": valid},
            status="success" if valid else "failed",
        )
        return {"ok": valid, "message": message}
    is_ok = False
    try:
        waba_id = (creds.waba_id.strip() if creds and creds.waba_id and creds.waba_id.strip() else None) or get_waba_id(acc)
        from config import get_official_auth_headers
        token = official_draft or get_official_auth_headers(acc)["Authentication"].removeprefix("Bearer ")
        resp = http_client.get(
            f"{OFFICIAL_TEMPLATE_BASE_URL}/{waba_id}",
            headers={"Authentication": f"Bearer {token}"},
            timeout=15,
        )
        if resp.status_code == 200:
            try:
                data = resp.json()
            except ValueError:
                data = None
            envelope = data.get("response", data) if isinstance(data, dict) else data
            templates = envelope.get("templates") if isinstance(envelope, dict) else envelope
            rejected = any(isinstance(value, dict) and (value.get("error") or value.get("Failed") or value.get("success") is False) for value in (data, envelope))
            valid_inventory = isinstance(templates, list) and all(
                isinstance(row, dict) and all(row.get(key) is None or str(row[key]) == str(waba_id) for key in ("wabaId", "waba_id"))
                for row in templates
            )
            if valid_inventory and not rejected:
                is_ok = True
                message = f"{acc_name} WhatsApp: Valid ({len(templates)} templates on WABA {waba_id})"
            else:
                message = f"{acc_name} WhatsApp: The provider did not return this WABA's template inventory; credentials could not be verified."
        elif resp.status_code in (401, 403):
            message = f"{acc_name} WhatsApp: API access refused (HTTP {resp.status_code}). Check the official API token for this WABA. Leave the token field blank to test the saved connection; portal sessions are connected separately through Auth Sync."
        else:
            message = f"{acc_name} WhatsApp: Provider returned HTTP {resp.status_code}. Retry the connection check; saved credentials were not changed."
    except http_client.RequestException as exc:
        message = f"{acc_name} WhatsApp: Provider connection failed ({type(exc).__name__}). Retry the check; saved credentials were not changed."
    except OSError:
        message = f"{acc_name} WhatsApp: No usable saved API token or portal session. Connect Auth Sync and open this WABA's template inventory, or configure the provider-issued official API token once."
    except Exception as exc:
        message = f"{acc_name} WhatsApp: Connection check failed ({type(exc).__name__}). Retry after checking the provider connection."
    log_activity(
        user=(creds.user_name if creds and creds.user_name else "Anonymous Operator"),
        action="CREDENTIALS_TEST", account=acc, channel="whatsapp",
        details={"message": message, "valid": is_ok},
        status="success" if is_ok else "failed",
    )
    return {"ok": is_ok, "message": message}


def _test_sms_channel(acc: str, acc_name: str, creds: CredentialUpdate | None) -> dict:
    conn_info = test_sms_connection(client=acc)
    return {
        "ok": conn_info["configured"],
        "message": conn_info["message"],
        "details": conn_info,
    }


def _connection_failure(message: str, *, auth_expired: bool | None = None) -> dict:
    if auth_expired is None:
        auth_expired = bool(re.search(
            r"HTTP (?:401|403)\b|session (?:expired|refused)|rejected the credentials|"
            r"missing required|no usable saved|not configured|reconnect this account",
            message, re.IGNORECASE,
        ))
    return {"ok": False, "message": message, "inventory_verified": False,
            "error_code": "auth_expired" if auth_expired else "provider_unavailable"}


def _check_saved_connection(acc: str, chan: str) -> dict:
    acc_name = get_account_name(acc)
    if chan == "sms":
        from vilpower_client import VilpowerAuthExpired, VilpowerUnavailable, check_connection
        try:
            check_connection(acc)
            return {"ok": True, "message": "Live Tata Capital VILPOWER identity verified; inventory has not been loaded.",
                    "inventory_verified": False}
        except VilpowerAuthExpired as exc:
            return _connection_failure(str(exc), auth_expired=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (VilpowerUnavailable, OSError) as exc:
            return _connection_failure(str(exc), auth_expired=False)
    if chan == "rcs":
        try:
            # Explicit selected bot avoids the multi-bot aggregate's partial-result fallback.
            templates = _fetch_rcs_inventory(acc, bot_id=get_rcs_bot_id(acc))
            expected_bot, expected_esme = get_rcs_bot_id(acc), get_rcs_esmeaddr(acc)
            for template in templates:
                vi = template.get("viTemplate") if isinstance(template.get("viTemplate"), dict) else {}
                bot = template.get("botId") or vi.get("botId")
                if (bot is not None and str(bot) != str(expected_bot)) or (
                    template.get("esmeaddr") is not None and str(template["esmeaddr"]) != str(expected_esme)
                ):
                    return _connection_failure("The provider returned another RCS account's inventory.", auth_expired=False)
            return {"ok": True, "message": f"Live RCS inventory verified for {acc_name}.",
                    "inventory_verified": True}
        except (HTTPException, RcsInventoryUnavailable, ValueError, OSError) as exc:
            cause = exc.__cause__
            message = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
            return _connection_failure(
                f"RCS connection could not be verified. Retry, or reconnect if the provider refused authentication. {message}",
                auth_expired=True if any(isinstance(error, OSError) and not isinstance(error, http_client.RequestException)
                                         for error in (exc, cause, getattr(cause, "__cause__", None))) else None,
            )
    from config import get_portal_auth_headers
    try:
        get_portal_auth_headers(acc)
        portal_available = True
    except OSError:
        portal_available = False
    if portal_available:
        ok, message = check_portal_credentials(acc)
        if not ok:
            return _connection_failure(message)
        return {"ok": True, "message": f"Live WhatsApp connection verified for {acc_name}; full inventory has not been loaded.",
                "inventory_verified": False}
    prefix = _account_prefix(acc)
    result = _test_whatsapp_channel(acc, acc_name, prefix, acc == "tata", acc == "bajaj", None, "", "")
    if not result["ok"]:
        return _connection_failure(result["message"])
    return {**result, "inventory_verified": True}


@app.get("/api/connection-check")
def connection_check(
    account: str = Query(...),
    channel: str = Query(...),
    current_user: dict = Depends(get_current_user),
):
    acc, chan = _explicit_submission_destination(account, channel, current_user)
    return _check_saved_connection(acc, chan)


@app.post("/api/test-credentials")
def test_credentials(
    account: str = Query("bajaj"),
    channel: str = Query("whatsapp"),
    creds: CredentialUpdate | None = None,
    current_user: dict = Depends(get_current_user),
):
    body_fields = creds.model_fields_set if creds else set()
    acc = (creds.account if creds and "account" in body_fields else account).lower().strip()
    require_tenant_access(acc, current_user)
    chan = (creds.channel if creds and "channel" in body_fields else channel).lower().strip()
    acc_name = get_account_name(acc)
    prefix = _account_prefix(acc)
    is_tata = acc == "tata"
    is_bajaj = acc == "bajaj"
    _load_env_file()
    if chan == "sms":
        from vilpower_client import VilpowerUnavailable, fetch_sms_options
        try:
            fetch_sms_options(client=acc)
            return {"ok": True, "message": "Tata Capital VILPOWER session verified. This connection registers templates; it does not send SMS."}
        except (ValueError, VilpowerUnavailable) as exc:
            return {"ok": False, "message": str(exc)}
    if chan == "rcs":
        return _test_rcs_channel(acc, acc_name, creds)

    w_id_key = "TATA_WABA_ID" if is_tata else ("BAJAJ_WABA_ID" if is_bajaj else f"{prefix}_WABA_ID")
    w_tok_key = (
        "TATA_WABA_AUTH_TOKEN" if is_tata else ("BAJAJ_WABA_AUTH_TOKEN" if is_bajaj else f"{prefix}_WABA_AUTH_TOKEN")
    )
    e_id_key = "TATA_ENTITY_ID" if is_tata else ("BAJAJ_ENTITY_ID" if is_bajaj else f"{prefix}_ENTITY_ID")
    l_ck_key = (
        "TATA_KARIX_LOUNGE_COOKIE"
        if is_tata
        else ("BAJAJ_KARIX_LOUNGE_COOKIE" if is_bajaj else f"{prefix}_KARIX_LOUNGE_COOKIE")
    )

    # Apply any supplied creds directly to environment in memory
    if creds:
        if creds.waba_id and creds.waba_id.strip():
            os.environ[w_id_key] = creds.waba_id.strip()
        if creds.waba_auth_token and creds.waba_auth_token.strip():
            os.environ[w_tok_key] = creds.waba_auth_token.strip()
        if creds.entity_id and creds.entity_id.strip():
            os.environ[e_id_key] = creds.entity_id.strip()
        if creds.lounge_cookie and creds.lounge_cookie.strip():
            os.environ[l_ck_key] = creds.lounge_cookie.strip()

    if chan == "sms":
        return _test_sms_channel(acc, acc_name, creds)
    return _test_whatsapp_channel(acc, acc_name, prefix, is_tata, is_bajaj, creds, w_id_key, w_tok_key)


@app.get("/api/sample-csv")
def get_sample_csv(channel: str = Query("whatsapp")):
    chan = channel.lower()
    if chan == "sms":
        return PlainTextResponse(
            "template_name,text,template_type,category_id,header_id,header,message_type,sample_message\n"
            "example_sms,Your application is being processed.,1,,,,1,Your application is being processed.\n",
            headers={"Content-Disposition": 'attachment; filename="sms_dlt_templates_sample.csv"'},
            media_type="text/csv",
        )
    elif chan == "rcs":
        candidates = [Path("samples/rcs_templates_sample.csv"), Path("rcs_templates_sample.csv")]
        filename = "rcs_templates_sample.csv"
    else:
        candidates = [Path("samples/templates_sample.csv"), Path("templates_sample.csv")]
        filename = "whatsapp_templates_sample.csv"

    for sample_path in candidates:
        if sample_path.exists():
            return FileResponse(
                str(sample_path),
                media_type="text/csv",
                filename=filename,
            )
    return PlainTextResponse("template_name,body\nexample_1,Sample message text\n")


@app.get("/api/activity")
def get_activity_logs(
    user: str = Query("all"),
    action: str = Query("all"),
    account: str = Query("all"),
    channel: str = Query("all"),
    search: str = Query(""),
    date_range: str | None = Query(None),
    start_date: str | None = Query(None),
    end_date: str | None = Query(None),
    limit: int = Query(250),
    current_user: dict = Depends(get_current_user),
):
    tenant = current_user.get("tenant_id", "all")
    if tenant != "all" and current_user.get("role") != "superadmin":
        account = tenant
    records = load_activities(
        user=user if user != "all" else None,
        action=action if action != "all" else None,
        account=account if account != "all" else None,
        channel=channel if channel != "all" else None,
        search=search if search else None,
        date_range=date_range if date_range != "all" else None,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
    )
    return [_json_safe(r) for r in records]


@app.get("/api/users")
def list_users(current_user: dict = Depends(get_current_user)):
    """Return authorized tenant users, not legacy name-only operator identities."""
    if current_user["tenant_id"] == "all":
        raise HTTPException(status_code=400, detail="Select an organization using /api/auth/team?tenant_id=...")
    return _json_safe(list_tenant_team(current_user["tenant_id"]))


@app.get("/api/activity/stats")
def get_activity_stats():
    summary = get_activity_summary()
    return _json_safe(summary)


@app.post("/api/activity")
def record_custom_activity(
    user: str = Query("Anonymous Operator"),
    action: str = Query("CUSTOM_EVENT"),
    account: str = Query("bajaj"),
    channel: str = Query("whatsapp"),
    details: dict = Body(default={}),
):
    rec = log_activity(
        user=user,
        action=action,
        account=account,
        channel=channel,
        details=details,
        status="success",
    )
    return _json_safe(rec)


# ---------------------------------------------------------------------------
# Autonomous Agent Endpoint
# ---------------------------------------------------------------------------

from agent import agent_instance


class AgentChatRequest(BaseModel):
    message: str
    account: str = "bajaj"
    channel: str = "whatsapp"
    user: str = "Operator"
    history: list[dict] = []


@app.post("/api/agent/chat")
def agent_chat_endpoint(req: AgentChatRequest, current_user: dict = Depends(get_current_user)):
    """
    Autonomous Whitelisting Agent endpoint.
    Accepts natural-language commands to diagnose rejections, auto-remediate copy,
    resubmit compliant templates, inspect catalogs, and sync approvals.
    """
    if not req.message or not req.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    require_tenant_access(req.account, current_user)

    res = agent_instance.execute_instruction(
        instruction=req.message,
        account=req.account,
        channel=req.channel,
        user=req.user or current_user.get("name", "Operator"),
        user_profile=current_user,
    )
    return _json_safe(res)


# ---------------------------------------------------------------------------
# Dedicated SMS Endpoints (Send, Preview, Upload, DLR Webhook, Click Webhook)
# ---------------------------------------------------------------------------


class SmsSendApiRequest(BaseModel):
    dest: list[str] | str | None = None
    text: str | None = None
    send: str | None = None
    type: str = "PM"
    dlt_entity_id: str | None = None
    dlt_template_id: str | None = None
    cust_ref: str | None = None
    tag: str | None = None
    tag1: str | None = None
    tag2: str | None = None
    tag3: str | None = None
    tag4: str | None = None
    tag5: str | None = None
    messages: list[dict[str, Any]] | None = None
    account: str = "bajaj"
    user: str = "Operator"
    encrypt_pii: bool = False
    schedule_at: str | None = None


@app.post("/api/sms/send")
def send_sms_api_endpoint(
    req: SmsSendApiRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Send single or batch SMS messages directly via JSON.
    Supports plain or AES-256 PII encrypted payloads, DLT template mapping, and scheduling.
    """
    require_tenant_access(req.account, current_user)
    acc = req.account.lower().strip()

    if req.messages:
        messages = load_sms_from_list(req.messages, client=acc)
    elif req.dest and req.text:
        dests = _clean_phone_number(req.dest)
        messages = [
            SmsMessage(
                dest=dests,
                text=req.text,
                send=req.send or get_sms_sender_id(acc),
                type=req.type,
                dlt_entity_id=req.dlt_entity_id or get_sms_dlt_entity_id(acc),
                dlt_template_id=req.dlt_template_id,
                cust_ref=req.cust_ref,
                tag=req.tag,
                tag1=req.tag1,
                tag2=req.tag2,
                tag3=req.tag3,
                tag4=req.tag4,
                tag5=req.tag5,
            )
        ]
    else:
        raise HTTPException(
            status_code=400,
            detail="Must provide either (dest and text) for single SMS or messages array for batch SMS.",
        )

    resp = send_sms(
        messages=messages,
        client=acc,
        encrypt_pii=req.encrypt_pii,
        schedule_at=req.schedule_at,
    )

    all_dests = []
    for m in messages:
        all_dests.extend(m.dest)

    preview_text = messages[0].text if messages else ""
    if len(preview_text) > 100:
        preview_text = preview_text[:97] + "..."

    status_str = "accepted" if resp.success else "failed"
    sub_res = SmsSubmissionResult(
        client=acc,
        channel="sms",
        ackid=resp.ackid,
        status=status_str,
        status_code=resp.status_code,
        status_desc=resp.status_desc,
        dest_count=len(all_dests),
        recipients=all_dests[:20],
        sender_id=messages[0].send if messages else "",
        message_preview=preview_text,
        dlt_entity_id=messages[0].dlt_entity_id if messages else None,
        dlt_template_id=messages[0].dlt_template_id if messages else None,
        submitted_by=req.user or current_user.get("name", "Operator"),
        encrypted_pii=req.encrypt_pii,
        scheduled_at=req.schedule_at,
        error=resp.error_message,
        raw_response=resp.raw,
    )
    log_sms_submission(sub_res)

    try:
        log_activity(
            user=req.user or current_user.get("name", "Operator"),
            action="SEND_SMS",
            account=acc,
            channel="sms",
            details={
                "ackid": resp.ackid,
                "status_code": resp.status_code,
                "recipient_count": len(all_dests),
                "sender_id": sub_res.sender_id,
                "encrypted": req.encrypt_pii,
            },
            status=status_str,
        )
    except Exception as exc:
        logger.warning("Failed to record SMS activity: %s", exc)

    return _json_safe(resp)


@app.post("/api/sms/preview")
async def preview_sms_file_endpoint(
    file: UploadFile = File(...),
    account: str = Query("bajaj"),
    current_user: dict = Depends(get_current_user),
):
    """Preview SMS messages from uploaded CSV or Excel file."""
    require_tenant_access(account, current_user)
    suffix = Path(file.filename or "sms.csv").suffix.lower()
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name

    try:
        if suffix in (".xlsx", ".xls"):
            messages = await asyncio.to_thread(load_sms_from_excel, tmp_path, client=account)
        else:
            messages = await asyncio.to_thread(load_sms_from_csv, tmp_path, client=account)

        previews = preview_sms_rows(messages, client=account)
        return {
            "filename": file.filename,
            "total_messages": len(messages),
            "total_recipients": sum(len(m.dest) for m in messages),
            "previews": previews,
        }
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


@app.post("/api/sms/upload")
async def upload_and_send_sms_file_endpoint(
    file: UploadFile = File(...),
    account: str = Query("bajaj"),
    user: str = Query("Anonymous Operator"),
    encrypt_pii: bool = Query(False),
    schedule_at: str | None = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Upload CSV or Excel file and send all contained SMS messages via Karix."""
    require_tenant_access(account, current_user)
    suffix = Path(file.filename or "sms.csv").suffix.lower()
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name

    try:
        res = await asyncio.to_thread(
            run_sms_file,
            tmp_path,
            client=account,
            user=user or current_user.get("name", "Operator"),
            encrypt_pii=encrypt_pii,
            schedule_at=schedule_at,
        )
        return _json_safe(res)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def _require_sms_callback_token(account: str, authorization: str | None) -> None:
    if not authorization:
        raise HTTPException(status_code=401, detail="SMS callback authentication required.")
    expected = get_sms_dlr_auth_token(account)
    if not expected:
        raise HTTPException(status_code=503, detail="Configure the account SMS DLR authentication token before accepting callbacks.")
    incoming = authorization[6:].strip() if authorization.lower().startswith("basic ") else authorization.strip()
    if not secrets.compare_digest(incoming.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Invalid SMS callback authentication token.")


@app.post("/api/sms/dlr")
async def receive_sms_dlr_webhook(
    request: Request,
    authorization: str | None = Header(None),
):
    """
    Karix SMS Delivery Report (DLR) Forwarding via HTTPs Callback API.

    Supports both:
    - Plain HTTPs Callback API (JSON Format)
    - Encrypted HTTPs Callback API (AES GCM Mode)
    """
    if not authorization:
        raise HTTPException(status_code=401, detail="SMS callback authentication required.")
    body_bytes = await request.body()
    if not body_bytes:
        raise HTTPException(status_code=400, detail="Empty DLR request body")

    # 1. Parse JSON payload
    try:
        data = json.loads(body_bytes.decode("utf-8"))
    except Exception as exc:
        logger.warning("Invalid JSON received in SMS DLR: %s", exc)
        raise HTTPException(status_code=400, detail=f"Invalid JSON payload: {exc}") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="SMS callback payload must be an object.")

    # 2. Check and decrypt if AES-GCM encrypted
    if isinstance(data, dict) and (data.get("aes_mode") == "GCM" or "payload" in data):
        envelope_account = "tata" if "tata" in str(data.get("acode") or data.get("uname") or "").lower() else "bajaj"
        _require_sms_callback_token(envelope_account, authorization)
        gcm_key = get_sms_dlr_gcm_key(envelope_account)
        gcm_iv = get_sms_dlr_gcm_iv(envelope_account)
        payload_b64 = data.get("payload") or ""
        if not payload_b64 or not gcm_key or not gcm_iv:
            raise HTTPException(status_code=503, detail="Configure the account SMS DLR encryption key and IV before accepting encrypted callbacks.")
        if payload_b64 and gcm_key and gcm_iv:
            try:
                decrypted_text = decrypt_dlr_gcm(payload_b64, gcm_key, gcm_iv)
                data = json.loads(decrypted_text)
            except Exception as exc:
                logger.error("Failed to decrypt GCM DLR payload: %s", exc)
                raise HTTPException(status_code=400, detail=f"Failed to decrypt GCM payload: {exc}") from exc
            if not isinstance(data, dict):
                raise HTTPException(status_code=400, detail="Decrypted SMS callback payload must be an object.")

    # 3. Determine client from account code (acode)
    acode = str(data.get("acode") or data.get("uname") or "").strip()
    client_name = "tata" if "tata" in acode.lower() else "bajaj"

    _require_sms_callback_token(client_name, authorization)

    # 5. Extract DLR parameters
    report = SmsDlrReport(
        acode=acode or None,
        pcode=str(data.get("pcode") or "") or None,
        ackid=str(data.get("ackid") or data.get("fileid") or "") or None,
        mid=str(data.get("mid") or "") or None,
        dest=str(data.get("dest") or "") or None,
        send=str(data.get("send") or "") or None,
        stime=str(data.get("stime") or "") or None,
        dtime=str(data.get("dtime") or "") or None,
        status=str(data.get("status") or "") or None,
        status_flag=str(data.get("Statusflag") or data.get("statusflag") or "") or None,
        reason=str(data.get("reason") or "") or None,
        type=str(data.get("type") or "") or None,
        msg=str(data.get("msg") or "") or None,
        split_msg_no=str(data.get("Splitmsgno") or "") or None,
        split_msg_parts=str(data.get("Splitmsgpatrs") or "") or None,
        operator=str(data.get("operator") or "") or None,
        circle=str(data.get("circle") or "") or None,
        cust_mid=str(data.get("cust_mid") or "") or None,
        tags={k: v for k, v in data.items() if k.startswith("tag") and v},
        raw_payload=data,
        client=client_name,
    )
    log_sms_dlr(report)
    logger.info(
        "Received SMS DLR for ackid=%s, mid=%s, dest=%s: %s (%s)",
        report.ackid,
        report.mid,
        report.dest,
        report.status_flag,
        report.reason,
    )

    return {
        "status": "OK",
        "ackid": report.ackid,
        "mid": report.mid,
        "status_flag": report.status_flag,
        "reason": report.reason,
    }


@app.post("/api/sms/click")
async def receive_sms_click_webhook(request: Request, authorization: str | None = Header(None)):
    """
    Karix SMS Click Report Webhook Callback.
    Logs URL link clicks from shortened URLs in SMS messages.
    """
    if not authorization:
        raise HTTPException(status_code=401, detail="SMS callback authentication required.")
    try:
        data = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON body: {exc}") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="SMS callback payload must be an object.")

    sender_id = str(data.get("senderid") or "")
    client_name = "tata" if "tata" in sender_id.lower() else "bajaj"
    _require_sms_callback_token(client_name, authorization)

    report = SmsClickReport(
        mobile_number=str(data.get("mobile_number") or ""),
        mid=str(data.get("mid") or "") or None,
        clicked_date=str(data.get("clicked_date") or "") or None,
        clicked_time=str(data.get("clicked_time") or "") or None,
        shorturl=str(data.get("shorturl") or "") or None,
        longurl=str(data.get("longurl") or "") or None,
        device_type=str(data.get("device_type") or "") or None,
        operating_system=str(data.get("operating_system") or "") or None,
        browser_name=str(data.get("browser_name") or "") or None,
        browser_version=str(data.get("browser_version") or "") or None,
        platform_version=str(data.get("platform_version") or "") or None,
        campaign_name=str(data.get("campaign_name") or "") or None,
        campaign_type=str(data.get("campaign_type") or "") or None,
        senderid=sender_id or None,
        operator=str(data.get("operator") or "") or None,
        circle=str(data.get("circle") or "") or None,
        raw_payload=data,
        client=client_name,
    )
    log_sms_click(report)
    logger.info("Recorded SMS click event: mid=%s, phone=%s, url=%s", report.mid, report.mobile_number, report.shorturl)

    return {
        "status": "OK",
        "mobile_number": report.mobile_number,
        "mid": report.mid,
    }


@app.get("/api/sms/logs")
def get_sms_logs_endpoint(
    account: str = Query("all"),
    type: str = Query("all"),
    limit: int = Query(100),
    current_user: dict = Depends(get_current_user),
):
    """Query logged SMS submissions, delivery reports (DLR), and click events."""
    require_tenant_access(account, current_user)
    acc = account.lower().strip()
    t = type.lower().strip()

    submissions = load_sms_submissions(client=acc)[:limit] if t in ("all", "submissions") else []
    dlrs = load_sms_dlrs(client=acc)[:limit] if t in ("all", "dlr") else []
    clicks = load_sms_clicks(client=acc)[:limit] if t in ("all", "clicks") else []

    return {
        "account": acc,
        "submissions": [_json_safe(s) for s in submissions],
        "dlrs": [_json_safe(d) for d in dlrs],
        "clicks": [_json_safe(c) for c in clicks],
    }


@app.get("/api/sms/stats")
def get_sms_stats_endpoint(
    account: str = Query("all"),
    current_user: dict = Depends(get_current_user),
):
    """Get consolidated SMS delivery and click rate metrics."""
    require_tenant_access(account, current_user)
    acc = account.lower().strip()
    stats = get_sms_stats(client=acc)
    return _json_safe(stats)


@app.post("/api/sms/test")
def test_sms_endpoint(
    account: str = Query("bajaj"),
    current_user: dict = Depends(get_current_user),
):
    """Verify credentials and test reachability of the SMS integration."""
    require_tenant_access(account, current_user)
    return _json_safe(test_sms_connection(client=account))


@app.get("/api/system/errors")
def get_system_errors(
    account: str = Query("all"),
    channel: str = Query("all"),
    limit: int = Query(50),
    current_user: dict = Depends(get_current_user),
):
    """Retrieve error logs for debugging and agent remediation."""
    require_tenant_access(account, current_user)
    from error_tracker import get_error_summary, load_errors

    return {
        "summary": get_error_summary(),
        "errors": [_json_safe(e) for e in load_errors(account=account, channel=channel, limit=limit)],
    }


# ---------------------------------------------------------------------------
# Jira Briefing Agent Endpoints
# ---------------------------------------------------------------------------


@app.post("/api/gemini/test")
def test_gemini_endpoint(
    payload: GeminiTestRequest | None = None,
    current_user: dict = Depends(get_current_user),
):
    """Test connectivity to Google Gemini 3.1 Flash-Lite AI Studio API."""
    from gemini_intelligence import analyze_template_semantics, get_gemini_api_key

    if payload and payload.api_key and payload.api_key.strip():
        if current_user["role"] != "superadmin":
            raise HTTPException(status_code=403, detail="Only platform administrators may change shared Gemini credentials.")
        key = payload.api_key.strip()
        os.environ["GEMINI_API_KEY"] = key
        os.environ["GOOGLE_API_KEY"] = key
    else:
        key = get_gemini_api_key()
    if not key:
        return _json_safe({"ok": False, "error": "Missing GEMINI_API_KEY. Configure it in Settings."})
    try:
        res = analyze_template_semantics(
            "Dear Customer, get pre-approved Personal Loan of Rs. 50,000 at 8.5% interest rate. Apply: https://u3.mnge.co/",
            summary="Test Connectivity",
        )
        return _json_safe({"ok": True, "model": "gemini-3.1-flash-lite", "result": res})
    except Exception as exc:
        return _json_safe({"ok": False, "error": str(exc)})


def _resolve_jira_creative(path=None, attachment_id=None, filename=None) -> Path:
    """Resolve only Jira's private cache, including attachment cache-miss recovery."""
    from jira_client import MEDIA_CACHE_DIR, download_jira_attachment

    cache_dir = MEDIA_CACHE_DIR.resolve()

    def permitted(candidate):
        resolved = Path(candidate).resolve()
        return resolved if resolved.is_relative_to(cache_dir) and resolved.is_file() else None

    if path:
        for candidate in (Path(path), cache_dir / Path(path).name):
            target = permitted(candidate)
            if target:
                return target
    if attachment_id:
        target = permitted(download_jira_attachment(str(attachment_id), filename or "creative.png"))
        if target:
            return target
    if filename:
        clean_fn = re.sub(r"[^\w\-.]", "_", Path(filename).name)
        for candidate in cache_dir.glob(f"*{clean_fn}"):
            target = permitted(candidate)
            if target:
                return target
    raise FileNotFoundError("Creative file not found in the permitted Jira cache.")


def _jira_whatsapp_components(wa: dict, account: str) -> list[dict]:
    """Build the same footer-merged copy, samples and business CTAs for preview/save."""
    comps = []
    header_type = (wa.get("header_type") or "").upper().strip()
    header_text = (wa.get("header_text") or "").strip()
    if header_type == "IMAGE":
        comps.append({"type": "HEADER", "format": "IMAGE", "media_file": wa.get("media_file")})
    elif (header_type == "TEXT" or not header_type) and header_text:
        comps.append({
            "type": "HEADER", "format": "TEXT", "text": header_text,
            "example": {"header_text": ["Exclusive"]} if re.findall(r"\{\{(\d+)\}\}", header_text) else None,
        })
    body_text = str(wa.get("body") or "").strip()
    footer_text = (wa.get("footer_text") or "").strip()
    if footer_text and footer_text.lower() not in body_text.lower():
        body_text = f"{body_text}\n\n{footer_text}".strip()
    body_vars = wa.get("variables") or re.findall(r"\{\{(\d+)\}\}", body_text)
    sample_vals = [str(v) for v in (wa.get("sample_values") or []) if str(v).strip()]
    if body_vars and not sample_vals:
        from submission_client import normalize_whatsapp_text_variables

        _, sample_vals = normalize_whatsapp_text_variables(body_text, client=account)
        if not sample_vals:
            defaults = ["Rahul", "5,00,000", "9.99%", "24 months", "Exclusive", "Tata Capital"]
            sample_vals = [defaults[i % len(defaults)] for i in range(len(body_vars))]
    comps.append({
        "type": "BODY", "text": body_text, "variables": body_vars,
        "example": {"body_text": [sample_vals]} if sample_vals else None,
    })
    btn_list = [dict(button) for button in wa["buttons"]] if isinstance(wa.get("buttons"), list) and wa["buttons"] else []
    if not btn_list:
        btn_type = (wa.get("button_type") or "NONE").upper().strip()
        btn_text = (wa.get("button_text") or "").strip()
        btn_url = (wa.get("button_url") or "").strip()
        if not btn_url:
            from cta import TATA_CTA_URL

            btn_url = TATA_CTA_URL
        if btn_type == "URL" and (btn_url or btn_text):
            btn_list.append({"type": "URL", "text": btn_text or "Check Offer", "url": btn_url})
        elif btn_type in ("QUICK_REPLY", "QUICKREPLY") and btn_text:
            btn_list.append({"type": "QUICK_REPLY", "text": btn_text})
        elif btn_type in ("PHONE_NUMBER", "PHONE", "CALL") and btn_text:
            btn_list.append({
                "type": "PHONE_NUMBER", "text": btn_text,
                "phone_number": wa.get("phone_number") or wa.get("button_phone") or "+919876543210",
            })
    if btn_list:
        from cta import normalize_whatsapp_cta_buttons

        normalize_whatsapp_cta_buttons(btn_list, account)
        comps.append({"type": "BUTTONS", "buttons": btn_list})
    return comps


def _jira_rcs_suggestions(draft: dict, carousel: bool = False) -> list[dict]:
    from cta import TATA_CTA_URL, ensure_dynamic_cta_url, resolve_cta_url

    if "suggestions" in draft:
        suggestions = [dict(suggestion) for suggestion in draft["suggestions"]]
    else:
        label = draft.get("button_text") or draft.get("action_label") or ("Explore Now" if carousel else None)
        if not label:
            return []
        suggestions = [{
            "suggestionType": "url_action", "text": label, "postbackData": label,
            "url": draft.get("button_url") or draft.get("action_url") or TATA_CTA_URL,
        }]
    for suggestion in suggestions:
        action_type = suggestion.get("suggestionType") or suggestion.get("type", "URL")
        if action_type.upper() in ("URL", "URL_ACTION") and suggestion.get("url"):
            suggestion["url"] = ensure_dynamic_cta_url(resolve_cta_url(suggestion["url"], "tata"))
    return suggestions


def _jira_draft_input(draft: dict, channel: str, account: str) -> dict:
    # Never trust browser warning flags or mutate the operator's draft.
    from loader import normalize_whatsapp_template_name
    from campaign_names import normalize_campaign_name

    item = {
        "template_name": (
            normalize_whatsapp_template_name(draft.get("template_name"))
            if channel == "whatsapp" else normalize_campaign_name(str(draft.get("template_name") or ""))
        ),
        "category": draft.get("category", "MARKETING"),
    }

    def load_media(target, source):
        if source.get("media_pairing_ambiguous") and not any(source.get(field) for field in (
            "media_file", "media_url", "mediaUrl", "media_attachment_id", "attachment_id",
        )):
            target["media_error"] = "Creative mapping is ambiguous: attach the correct image for this message before whitelisting."
            return
        try:
            creative = _resolve_jira_creative(
                source.get("media_file") or source.get("media_url") or source.get("mediaUrl"),
                source.get("media_attachment_id") or source.get("attachment_id"),
                source.get("media_filename"),
            )
            target["image_bytes"] = creative.read_bytes()
            if not target["image_bytes"]:
                target["media_error"] = "Creative file is empty."
        except Exception as exc:
            target["media_error"] = f"Creative could not be inspected: {exc}"

    if channel == "whatsapp":
        item["components"] = _jira_whatsapp_components(draft, account)
        for component in item["components"]:
            if component.get("format") == "IMAGE" and any(
                draft.get(field) for field in (
                    "media_file", "media_url", "mediaUrl", "media_attachment_id", "attachment_id",
                )
            ) or (component.get("format") == "IMAGE" and draft.get("media_pairing_ambiguous")):
                load_media(component, draft)
    else:
        cards = draft.get("carousel_cards") or []
        is_carousel = draft.get("template_type") in ("carousel", "carousal") or len(cards) >= 2
        has_media = bool(draft.get("media_file"))
        item.update({
            "template_type": "carousel" if is_carousel else "richcard" if has_media else "text",
            "text_message": draft.get("body") or "",
            "card_title": draft.get("card_title") or "",
            "card_description": draft.get("body") or "",
            "suggestions": _jira_rcs_suggestions(draft),
        })
        if is_carousel:
            item["carousel_cards"] = []
            for card in cards:
                inspected_card = {
                    "card_title": card.get("card_title") or "Offer",
                    "card_description": card.get("card_description") or card.get("body") or "",
                    "suggestions": _jira_rcs_suggestions(card, carousel=True),
                }
                load_media(inspected_card, card)
                item["carousel_cards"].append(inspected_card)
        elif has_media or draft.get("template_type") in ("richcard", "rich_card", "image"):
            item["template_type"] = "richcard"
            load_media(item, draft)
    return item


def _inspect_jira_draft(draft: dict, channel: str, account: str, live_names=None) -> dict:
    item = _jira_draft_input(draft, channel, account)
    inspected = _inspect_single_submission(item, live_names or set(), {}, account, channel)
    result = dict(draft)
    result["template_name"] = item["template_name"]
    for field in (
        "aspect_ratio_warnings", "aspect_ratio_blocked", "grammar_warnings", "compliance_warnings",
    ):
        result[field] = inspected[field]
    result["aspect_ratio_block_reason"] = inspected.get("aspect_ratio_block_reason")
    result["duplicate_warning"] = inspected.get("duplicate_warning")
    return result


def _jira_live_names(account: str, channel: str) -> set[str]:
    try:
        if channel == "whatsapp":
            from submission_client import fetch_template_list

            templates, _ = fetch_template_list(client=account)
        else:
            templates = _fetch_rcs_inventory(account)
        return {
            str(template.get("template_name") or template.get("viTemplate", {}).get("name") or "").strip().lower()
            for template in templates
        }
    except Exception as exc:
        logger.warning("Jira %s duplicate lookup unavailable for %s: %s", channel, account, exc)
        return set()


def _require_jira_account(account: str, current_user: dict) -> None:
    from auth import TATA_SUB_ACCOUNTS

    _require_tata_jira_access(current_user)
    if account not in TATA_SUB_ACCOUNTS:
        raise HTTPException(status_code=403, detail="Jira briefs cannot be routed to another tenant")
    require_tenant_access(account, current_user)


def _require_tata_jira_access(current_user: dict) -> None:
    """Jira campaign briefs and their creatives belong to Tata, not Bajaj."""
    from auth import TATA_SUB_ACCOUNTS

    if current_user.get("sub") in (None, "usr_anon"):
        raise HTTPException(status_code=401, detail="Authentication required")
    if current_user.get("tenant_id") not in TATA_SUB_ACCOUNTS and not (
        current_user.get("tenant_id") == "all" and current_user.get("role") == "superadmin"
    ):
        raise HTTPException(status_code=403, detail="Tata Jira brief access denied")


@app.get("/api/jira/projects")
def get_jira_brief_projects_endpoint(current_user: dict = Depends(get_current_user)):
    """List available Tata Capital Jira projects for campaign briefs."""
    _require_tata_jira_access(current_user)
    from work_manager import JIRA_PROJECTS_CATALOG

    return _json_safe(JIRA_PROJECTS_CATALOG)


@app.get("/api/jira/issues")
def get_jira_issues_endpoint(
    project: str = Query("TCN"),
    status: str | None = Query(None),
    brief_status: str | None = Query(None),
    search: str | None = Query(None),
    limit: int = Query(25),
    current_user: dict = Depends(get_current_user),
):
    """List campaign brief issues from Jira."""
    _require_tata_jira_access(current_user)
    try:
        from jira_client import list_jira_issues

        issues = list_jira_issues(
            project=project, status=status, brief_status=brief_status, search=search, limit=limit
        )
        return _json_safe({"ok": True, "count": len(issues), "issues": issues})
    except Exception as exc:
        logger.exception("Failed to list Jira issues: %s", exc)
        raise HTTPException(status_code=500, detail=f"Jira API error: {exc!s}") from exc


_PARSED_BRIEF_CACHE: dict[str, tuple[float, Any]] = {}

@app.get("/api/jira/brief/{issue_key}")
def get_jira_brief_endpoint(
    issue_key: str,
    account: str | None = Query(None),
    download_creatives: bool = Query(True),
    current_user: dict = Depends(get_current_user),
):
    """Fetch and parse a Jira campaign brief into multi-channel template drafts."""
    _require_tata_jira_access(current_user)
    try:
        from briefing_parser import parse_jira_brief
        from jira_client import compute_brief_status, fetch_jira_issue

        clean_key = issue_key.strip().upper()
        if clean_key.isdigit():
            for p in ["TCN", "SWCM", "TM", "TAT", "MON", "COL"]:
                try:
                    cand = f"{p}-{clean_key}"
                    test_issue = fetch_jira_issue(cand)
                    if test_issue and test_issue.get("key"):
                        clean_key = cand
                        break
                except Exception:
                    continue
        issue_key = clean_key
        issue_data = fetch_jira_issue(issue_key)
        cache_key = f"{issue_key}_{download_creatives}_{issue_data.get('updated', '')}"
        cached_entry = _PARSED_BRIEF_CACHE.get(cache_key) if issue_data.get("updated") else None
        if cached_entry and (time.time() - cached_entry[0]) < 300:
            parsed = cached_entry[1]
        else:
            parsed = parse_jira_brief(issue_data, download_creatives=download_creatives)
            if issue_data.get("updated"):
                _PARSED_BRIEF_CACHE[cache_key] = (time.time(), parsed)

        # Independent live catalogs must not add their network waits to one another.
        target_client = (account or parsed.account or "tcl_promo").lower().strip()
        _require_jira_account(target_client, current_user)
        live_templates = []
        rcs_live_names = set()
        inventory_errors = {}
        with ThreadPoolExecutor(max_workers=2) as pool:
            wa_inventory = pool.submit(_fetch_whatsapp_inventory, target_client) if parsed.whatsapp_templates else None
            rcs_inventory = pool.submit(_fetch_rcs_inventory, target_client) if parsed.rcs_templates else None
            if wa_inventory:
                live_templates, error = wa_inventory.result()
                if error:
                    inventory_errors["whatsapp"] = error
            if rcs_inventory:
                try:
                    rcs_live_names = {
                        str(template.get("template_name") or template.get("viTemplate", {}).get("name") or "").strip().lower()
                        for template in rcs_inventory.result()
                    }
                except Exception as exc:
                    inventory_errors["rcs"] = str(exc)

        from submission_client import _match_template
        from loader import normalize_whatsapp_template_name

        wa_with_live = []
        for wa in parsed.whatsapp_templates:
            wa_copy = dict(wa)
            wa_copy["template_name"] = normalize_whatsapp_template_name(wa_copy.get("template_name"))
            matched = _match_template(live_templates, wa_copy["template_name"]) if live_templates else None
            if matched:
                wa_copy["exists_on_waba"] = True
                wa_copy["live_status"] = str(
                    matched.get("template_create_status") or matched.get("status", "UNKNOWN")
                ).lower()
                wa_copy["live_ref_id"] = str(matched.get("fb_template_id") or matched.get("sno") or "")
            else:
                wa_copy["exists_on_waba"] = False
                wa_copy["live_status"] = "not_submitted"
                wa_copy["live_ref_id"] = None
            wa_with_live.append(_inspect_jira_draft(
                wa_copy, "whatsapp", target_client,
                {wa_copy["template_name"].lower()} if matched else set(),
            ))
        parsed_dict = {
            "issue_key": parsed.issue_key,
            "summary": parsed.summary,
            "account": parsed.account,
            "status": parsed.status,
            "assignee": parsed.assignee,
            "reporter": parsed.reporter,
            "duedate": parsed.duedate,
            "is_email_campaign": getattr(parsed, "is_email_campaign", False),
            "campaign_type_label": getattr(parsed, "campaign_type_label", "Whitelisting & Messaging"),
            "whatsapp_templates": wa_with_live,
            "rcs_templates": [
                _inspect_jira_draft(draft, "rcs", target_client, rcs_live_names)
                for draft in parsed.rcs_templates
            ],
            "sms_templates": parsed.sms_templates,
            "email_templates": getattr(parsed, "email_templates", []),
            "moengage_campaign": parsed.moengage_campaign,
            "attachments_mapped": parsed.attachments_mapped,
            "comments": getattr(parsed, "comments", []),
            "comment_updates": getattr(parsed, "comment_updates", []),
            "channel_counts": getattr(parsed, "channel_counts", {}),
            "brief_status": compute_brief_status(
                status_raw=parsed.status,
                attachment_count=len(parsed.attachments_mapped or []),
                total_campaigns=getattr(parsed, "channel_counts", {}).get("total", 0),
            ),
        }
        for channel, error in inventory_errors.items():
            logger.warning("Jira %s inventory lookup unavailable for %s: %s", channel, target_client, error)
            for draft in parsed_dict[f"{channel}_templates"]:
                draft["compliance_warnings"].append({
                    "type": "LIVE_INVENTORY_UNAVAILABLE", "severity": "warning",
                    "component": "Live duplicate check",
                    "issue": "Live inventory is unavailable; duplicate and submission status could not be verified.",
                    "recommendation": "Refresh the brief once provider inventory is available before whitelisting.",
                })

        return _json_safe({"ok": True, "brief": parsed_dict})
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Failed to parse Jira brief for %s: %s", issue_key, exc)
        raise HTTPException(status_code=500, detail=f"Failed to parse brief {issue_key}: {exc!s}") from exc


class JiraSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account: str
    expected_rcs_bot_id: str | None = None
    channels: list[str]
    user: str = "Briefing Operator"
    whatsapp_templates: list[dict] | None = None
    rcs_templates: list[dict] | None = None


class JiraPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account: str
    whatsapp_templates: list[dict] = []
    rcs_templates: list[dict] = []


@app.post("/api/jira/preview")
def preview_jira_brief_endpoint(req: JiraPreviewRequest, current_user: dict = Depends(get_current_user)):
    """Reinspect edited drafts and current private creative bytes without submitting."""
    acc = req.account.lower().strip()
    _require_jira_account(acc, current_user)
    wa_names = _jira_live_names(acc, "whatsapp") if req.whatsapp_templates else set()
    rcs_names = _jira_live_names(acc, "rcs") if req.rcs_templates else set()
    return _json_safe({
        "whatsapp_templates": [
            _inspect_jira_draft(draft, "whatsapp", acc, wa_names) for draft in req.whatsapp_templates
        ],
        "rcs_templates": [
            _inspect_jira_draft(draft, "rcs", acc, rcs_names) for draft in req.rcs_templates
        ],
    })

class JiraValidationCommentRequest(JiraPreviewRequest):
    confirmed: StrictBool = False
    expected_comment: str | None = None


def _jira_validation_comment(issue_key: str, req: JiraPreviewRequest) -> str:
    account = req.account.lower().strip()
    sections = []
    for channel, drafts, destination in (
        ("whatsapp", req.whatsapp_templates, account),
        ("rcs", req.rcs_templates, account),
    ):
        for draft in drafts:
            inspected = _inspect_jira_draft(draft, channel, destination)
            errors = []
            for warning in inspected.get("aspect_ratio_warnings", []):
                if warning.get("blocked"):
                    errors.append(
                        f"- {warning.get('component', 'Creative')}: "
                        f"{warning.get('error') or warning.get('action') or inspected.get('aspect_ratio_block_reason')}"
                    )
            if inspected.get("aspect_ratio_blocked") and not errors:
                errors.append(f"- Creative: {inspected.get('aspect_ratio_block_reason') or 'Creative validation failed.'}")
            for warning in inspected.get("compliance_warnings", []):
                if warning.get("severity") == "error":
                    errors.append(f"- {warning.get('type', 'Compliance')}: {warning.get('issue', 'Validation failed.')}")
                    if warning.get("recommendation"):
                        errors.append(f"  Fix: {warning['recommendation']}")
            if errors:
                sections.append(
                    f"{'WhatsApp' if channel == 'whatsapp' else 'RCS'} — "
                    f"{draft.get('template_name') or 'Unnamed template'} ({destination})\n"
                    + "\n".join(errors)
                )
    if not sections:
        raise HTTPException(status_code=400, detail="No current validation errors to report.")
    return (
        f"Pre-whitelisting validation errors for {issue_key}\n\n"
        + "\n\n".join(sections)
        + "\n\nPlease correct these errors before whitelisting. No templates were submitted by this report."
    )


@app.post("/api/jira/validation-comment/{issue_key}")
def post_jira_validation_comment_endpoint(
    issue_key: str,
    req: JiraValidationCommentRequest,
    current_user: dict = Depends(get_current_user),
):
    """Preview errors without writes; post only the exact comment explicitly approved by a human."""
    account = req.account.lower().strip()
    _require_jira_account(account, current_user)
    clean_key = issue_key.strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*-\d+", clean_key):
        raise HTTPException(status_code=400, detail="A valid Jira ticket key is required.")
    comment_text = _jira_validation_comment(clean_key, req)
    if not req.confirmed:
        return {"ok": True, "posted": False, "comment_text": comment_text}
    if req.expected_comment != comment_text:
        raise HTTPException(status_code=409, detail="Validation errors changed or the comment was not reviewed. Review the current comment before confirming.")

    from jira_client import add_jira_comment, fetch_jira_issue

    try:
        issue = fetch_jira_issue(clean_key)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Could not verify the Jira ticket. No comment was posted.") from exc
    if str(issue.get("key") or "").upper() != clean_key:
        raise HTTPException(status_code=404, detail="Jira ticket not found. No comment was posted.")
    try:
        result = add_jira_comment(clean_key, comment_text)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Comment delivery could not be confirmed. Check the Jira ticket before attempting another post.") from exc
    if not result.get("ok"):
        raise HTTPException(status_code=502, detail="Jira refused the comment. No successful delivery was confirmed.")
    if not result.get("comment_id"):
        raise HTTPException(status_code=502, detail="Comment delivery could not be confirmed. Check the Jira ticket before attempting another post.")
    log_activity(
        user=current_user.get("name", "Operator"), action="JIRA_VALIDATION_COMMENT",
        account=account, channel="all",
        details={"issue_key": clean_key, "comment_id": result["comment_id"]}, status="success",
    )
    return {"ok": True, "posted": True, "comment_text": comment_text, "comment_id": result["comment_id"]}



def _jira_submission_result(entry: dict) -> dict:
    """Return the persisted row identity and provider evidence for safe readback."""
    result = {key: entry.get(key) for key in (
        "template_name", "status", "approval_status", "approval_reason", "error",
        "source_ref", "provider_ref_id", "template_id", "provider_response", "updated_at",
    )}
    result["updated_at"] = entry.get("updated_at") or entry.get("submitted_at")
    response = entry.get("provider_response")
    result["registration_outcome"] = (
        response.get("outcome") if isinstance(response, dict) else None
    ) or ("unknown" if entry.get("outcome_uncertain") else None)
    return result


@app.post("/api/jira/submit/{issue_key}")
async def submit_jira_brief_endpoint(
    issue_key: str,
    req: JiraSubmitRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Submit selected WhatsApp/RCS templates and record their outcomes.
    Jira comments are a separate, explicitly human-confirmed action.
    """
    _require_tata_jira_access(current_user)
    if not req.channels or any(channel not in {"whatsapp", "rcs"} for channel in req.channels):
        raise HTTPException(status_code=400, detail="Select explicit WhatsApp or RCS submission channels.")
    from briefing_parser import parse_jira_brief
    from jira_client import fetch_jira_issue
    from models import TemplateComponent, TemplateSubmission
    from rcs_client import submit_rcs_template
    from rcs_models import RcsTemplateSubmission
    from rcs_tracker import log_rcs_result
    from submission_client import submit_template
    from tracker import log_result

    issue_data = await asyncio.to_thread(fetch_jira_issue, issue_key)
    parsed = await asyncio.to_thread(parse_jira_brief, issue_data, download_creatives=True)
    from auth import TATA_SUB_ACCOUNTS

    acc = req.account.lower().strip()
    if acc not in TATA_SUB_ACCOUNTS:
        raise HTTPException(status_code=403, detail="Jira briefs cannot be submitted to another tenant")
    require_tenant_access(acc, current_user)
    rcs_sources = req.rcs_templates if req.rcs_templates is not None else parsed.rcs_templates
    if "rcs" in req.channels and rcs_sources:
        _verify_rcs_destination(acc, req.expected_rcs_bot_id)
    # Validate the actual WhatsApp destination before any remote submission.
    wa_sources = req.whatsapp_templates if req.whatsapp_templates is not None else parsed.whatsapp_templates
    if "whatsapp" in req.channels and wa_sources:
        try:
            from config import get_waba_id

            _ = get_waba_id(acc)
        except Exception as waba_err:
            raise HTTPException(
                status_code=400,
                detail=f"Account '{acc.upper()}' does not have WhatsApp WABA credentials configured ({waba_err!s}).",
            ) from waba_err

    user_name = req.user or current_user.get("name", "Briefing Operator")
    submitted_wa = []
    submitted_rcs = []

    # 1. Submit WhatsApp templates
    if "whatsapp" in req.channels:
        for wa in wa_sources:
            actual = await asyncio.to_thread(_jira_draft_input, wa, "whatsapp", acc)
            wa = {**wa, "template_name": actual["template_name"]}
            quality = _inspect_single_submission(actual, set(), {}, acc, "whatsapp")
            if quality["aspect_ratio_blocked"]:
                res = SubmissionResult(
                    source_ref=f"{issue_key}_{wa['template_name']}",
                    template_name=wa["template_name"],
                    status=SubmissionStatus.BLOCKED_ASPECT_RATIO,
                    approval_status=ApprovalStatus.BLOCKED_ASPECT_RATIO,
                    error=quality["aspect_ratio_block_reason"],
                    client=acc, channel="whatsapp",
                    submitted_by=user_name, source_file=f"Jira: {issue_key}",
                )
                submitted_wa.append(_jira_submission_result(log_result(res, LOG_PATH)))
                continue
            comps = [TemplateComponent(**component) for component in actual["components"]]
            from config import get_waba_id

            submission = TemplateSubmission(
                client=acc,
                channel="whatsapp",
                template_name=wa["template_name"],
                language=wa.get("language", "en"),
                category=wa.get("category", "MARKETING"),
                waba_id=get_waba_id(acc),
                components=comps,
                source_ref=f"{issue_key}_{wa['template_name']}",
            )

            try:
                res = await asyncio.to_thread(submit_template, submission, client=acc)
            except Exception as wa_exc:
                logger.exception("WhatsApp provider outcome unknown for %s: %s", wa["template_name"], wa_exc)
                res = SubmissionResult(
                    source_ref=submission.source_ref, template_name=submission.template_name,
                    status=SubmissionStatus.FAILED, approval_status=ApprovalStatus.UNKNOWN,
                    error="Provider outcome unknown after an interrupted submission. Check the provider inventory before retrying.",
                    provider_response={"outcome": "unknown", "retry_safe": False},
                    client=acc, channel="whatsapp",
                )
            res.submitted_by = user_name
            res.source_file = f"Jira: {issue_key}"
            submitted_wa.append(_jira_submission_result(log_result(res, LOG_PATH)))

    # 2. Submit RCS templates
    if "rcs" in req.channels:
        for rcs in rcs_sources:
            actual = await asyncio.to_thread(_jira_draft_input, rcs, "rcs", acc)
            rcs = {**rcs, "template_name": actual["template_name"]}
            quality = _inspect_single_submission(actual, set(), {}, acc, "rcs")
            if quality["aspect_ratio_blocked"]:
                rcs_res = RcsSubmissionResult(
                    source_ref=f"{issue_key}_{rcs['template_name']}",
                    template_name=rcs["template_name"],
                    status=RcsSubmissionStatus.BLOCKED_ASPECT_RATIO,
                    approval_status="blocked_aspect_ratio",
                    error=quality["aspect_ratio_block_reason"],
                    client=acc, channel="rcs", bot_id=get_rcs_bot_id(acc),
                    submitted_by=user_name, source_file=f"Jira: {issue_key}",
                )
                submitted_rcs.append(_jira_submission_result(log_rcs_result(rcs_res, RCS_LOG_PATH)))
                continue
            suggestions = actual["suggestions"]

            has_media = bool(actual.get("image_bytes"))
            c_cards = rcs.get("carousel_cards") or []
            is_carousel = actual["template_type"] == "carousel"
            if is_carousel:
                rcs_type = "carousel"
                formatted_cards = []
                for card in c_cards:
                    btn_label = card.get("button_text") or card.get("action_label") or "Explore Now"
                    from cta import resolve_cta_url

                    btn_link = resolve_cta_url(card.get("button_url") or card.get("action_url") or "", acc)
                    formatted_cards.append({
                        **card,
                        "card_title": card.get("card_title") or "Offer",
                        "card_description": card.get("card_description") or card.get("body") or "",
                        "media_url": card.get("media_url"),
                        "media_filename": card.get("media_filename"),
                        "button_text": btn_label,
                        "button_url": btn_link,
                        "image_bytes": actual["carousel_cards"][len(formatted_cards)]["image_bytes"],
                        "suggestions": actual["carousel_cards"][len(formatted_cards)]["suggestions"],
                    })
                c_cards = formatted_cards
            elif has_media:
                rcs_type = "richcard"
            else:
                rcs_type = "text"

            card_title = (rcs.get("card_title") or parsed.summary[:32]) if (has_media or is_carousel) else None
            card_desc = rcs["body"] if (has_media or is_carousel) else None
            text_msg = rcs["body"]

            rcs_sub = RcsTemplateSubmission(
                client=acc,
                channel="rcs",
                template_name=rcs["template_name"],
                template_type=rcs_type,
                card_title=card_title,
                card_description=card_desc,
                text_message=text_msg,
                media_url=rcs.get("media_file"),
                image_bytes=actual.get("image_bytes"),
                image_filename=rcs.get("media_filename"),
                suggestions=suggestions,
                carousel_cards=c_cards,
                source_ref=f"{issue_key}_{rcs['template_name']}",
            )
            try:
                rcs_res = await asyncio.to_thread(submit_rcs_template, rcs_sub, client=acc)
            except Exception as rcs_exc:
                logger.exception("RCS provider outcome unknown for %s: %s", rcs["template_name"], rcs_exc)
                rcs_res = RcsSubmissionResult(
                    source_ref=rcs_sub.source_ref, template_name=rcs_sub.template_name,
                    status=RcsSubmissionStatus.FAILED, approval_status="unknown",
                    error="Provider outcome unknown after an interrupted submission. Check the provider inventory before retrying.",
                    provider_response={"outcome": "unknown", "retry_safe": False},
                    client=acc, channel="rcs", bot_id=get_rcs_bot_id(acc), outcome_uncertain=True,
                )
            rcs_res.submitted_by = user_name
            rcs_res.source_file = f"Jira: {issue_key}"
            submitted_rcs.append(_jira_submission_result(log_rcs_result(rcs_res, RCS_LOG_PATH)))
    # Submission never posts a Jira comment; error reports require separate human approval.
    jira_comment_res = {"ok": True, "skipped": True, "message": "No comment posted; validation reports require human confirmation."}
    log_activity(
        user=user_name,
        action="JIRA_BRIEF_SUBMISSION",
        account=acc,
        channel="all",
        details={
            "issue_key": issue_key,
            "whatsapp_count": len(submitted_wa),
            "rcs_count": len(submitted_rcs),
            "jira_comment_posted": False,
        },
        status="success",
    )

    return _json_safe(
        {
            "ok": True,
            "issue_key": issue_key,
            "account": acc,
            "channels": req.channels,
            "whatsapp_submitted": submitted_wa,
            "rcs_submitted": submitted_rcs,
            "jira_comment": jira_comment_res,
        }
    )

@app.get("/api/jira/creative/download")
def download_jira_creative_endpoint(
    path: str | None = Query(None),
    attachment_id: str | None = Query(None),
    filename: str | None = Query(None),
    inline: bool = Query(False),
    current_user: dict = Depends(get_current_user),
):
    """Download or preview a creative attachment from a Jira brief."""
    _require_tata_jira_access(current_user)
    import mimetypes
    from fastapi.responses import FileResponse
    try:
        target_path = _resolve_jira_creative(path, attachment_id, filename)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"Could not load creative: {exc}") from exc

    dl_name = filename or target_path.name
    dl_name = re.sub(r"^(?:jira|custom|zip)_[A-Za-z0-9]+_", "", dl_name)

    mime_type, _ = mimetypes.guess_type(str(target_path))
    mime_type = mime_type or "application/octet-stream"

    if inline:
        return FileResponse(target_path, media_type=mime_type)
    return FileResponse(
        target_path,
        media_type=mime_type,
        filename=dl_name,
        headers={"Content-Disposition": f'attachment; filename="{dl_name}"'},
    )


@app.post("/api/jira/creative/upload")
async def upload_jira_creative_endpoint(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """Upload a modified or replacement creative for a Jira brief template."""
    _require_tata_jira_access(current_user)
    import time
    from jira_client import MEDIA_CACHE_DIR

    MEDIA_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    raw_name = file.filename or "creative.png"
    clean_fn = re.sub(r"[^\w\-.]", "_", Path(raw_name).name)
    ts = int(time.time() * 1000)
    target_path = MEDIA_CACHE_DIR / f"custom_{ts}_{clean_fn}"

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    target_path.write_bytes(content)

    dimensions = None
    aspect_ratio = None
    try:
        import io
        from PIL import Image

        img = Image.open(io.BytesIO(content))
        w, h = img.size
        dimensions = f"{w}x{h}"
        ratio = w / h
        if abs(ratio - (16 / 9)) < 0.08:
            aspect_ratio = "16:9 (Optimal)"
        elif abs(ratio - 1.0) < 0.08:
            aspect_ratio = "1:1 (Square)"
        else:
            aspect_ratio = f"{ratio:.2f}:1"
    except Exception:
        pass

    log_activity(
        user=current_user.get("name", "Operator"),
        action="JIRA_CREATIVE_REPLACE",
        account="tata",
        channel="all",
        details={
            "filename": raw_name,
            "local_path": str(target_path),
            "dimensions": dimensions,
        },
        status="success",
    )

    return _json_safe(
        {
            "ok": True,
            "filename": raw_name,
            "local_path": str(target_path),
            "size": len(content),
            "dimensions": dimensions,
            "aspect_ratio": aspect_ratio,
        }
    )

# ---------------------------------------------------------------------------
# MoEngage RCS Template Management Sync Endpoints
# ---------------------------------------------------------------------------


class MoEngageRcsSyncRequest(BaseModel):
    template_name: str
    template_id: str | None = None
    card_title: str
    card_description: str
    media_url: str | None = None
    cta_text: str | None = None
    cta_url: str | None = None
    sender_id: str | None = None
    account: str | None = None
    workspace_id: str | None = None
    template_type: str | None = None
    carousel_cards: list[dict[str, Any]] | None = None
    width: str | None = "MEDIUM"
    height: str | None = "MEDIUM"
def _require_moengage_account_access(account: str, current_user: dict) -> None:
    if current_user.get("sub") in (None, "usr_anon"):
        raise HTTPException(status_code=401, detail="Authentication required")
    require_tenant_access(account, current_user)

def _require_rcs_sync_workspace(account: str, workspace_id: str | None) -> None:
    if account.strip().lower() == "apparel" and not workspace_id:
        raise HTTPException(status_code=400, detail="Select a destination MoEngage workspace before syncing.")
    if account.strip().lower() != "apparel" and workspace_id is not None:
        raise HTTPException(status_code=400, detail="Workspace selection is available for Apparel RCS sync only.")


@app.get("/api/moengage/rcs/workspaces")
def get_moengage_rcs_workspaces_endpoint(
    account: str = Query("apparel"),
    current_user: dict = Depends(get_current_user),
):
    _require_moengage_account_access(account, current_user)
    from moengage_sync import list_moengage_rcs_workspaces

    try:
        return {"workspaces": list_moengage_rcs_workspaces(account)}
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/moengage/rcs/sync")
async def sync_moengage_rcs_endpoint(
    req: MoEngageRcsSyncRequest,
    account: str = Query("tata"),
    current_user: dict = Depends(get_current_user),
):
    """Register an approved RCS template into MoEngage Settings -> RCS Template Management."""
    target_account = (req.account or account or "tata").lower().strip()
    _require_moengage_account_access(target_account, current_user)
    _require_rcs_sync_workspace(target_account, req.workspace_id)
    from moengage_sync import create_moengage_rcs_template

    try:
        res = await asyncio.to_thread(
            create_moengage_rcs_template,
            template_name=req.template_name,
            template_id=req.template_name,
            card_title=req.card_title,
            card_description=req.card_description,
            media_url=req.media_url,
            cta_text=req.cta_text or ("Visit Store" if target_account == "apparel" else "Explore Now"),
            cta_url=req.cta_url,
            sender_id=req.sender_id,
            account=target_account,
            workspace_id=req.workspace_id,
            template_type=req.template_type or ("carousel" if req.carousel_cards else "card"),
            carousel_cards=req.carousel_cards,
            width=req.width or "MEDIUM",
            height=req.height or "MEDIUM",
        )

        log_activity(
            user=current_user.get("name", "Operator"),
            action="MOENGAGE_RCS_SYNC",
            account=target_account,
            channel="rcs",
            details={
                "template_name": req.template_name,
                "template_id": req.template_id,
                "moengage_id": res.get("moengage_id"),
                "workspace_id": res.get("workspace_id"),
            },
            status="success",
        )
        return _json_safe(res)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to sync RCS template %s to MoEngage for account %s: %s", req.template_name, target_account, exc)
        raise HTTPException(status_code=500, detail=f"MoEngage sync error: {exc!s}") from exc

@app.get("/api/moengage/rcs/templates")
async def get_moengage_rcs_templates_endpoint(
    account: str = Query("tata"),
    workspace_id: str | None = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """List registered RCS templates from MoEngage for the specified account."""
    _require_moengage_account_access(account, current_user)
    _require_rcs_sync_workspace(account, workspace_id)
    from moengage_sync import list_moengage_rcs_templates

    try:
        templates = await asyncio.to_thread(list_moengage_rcs_templates, account, workspace_id)
        return _json_safe({"ok": True, "count": len(templates), "templates": templates})
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to list MoEngage RCS templates: %s", exc)
        raise HTTPException(status_code=500, detail=f"MoEngage API error: {exc!s}") from exc


class MoEngageCredentialUpdate(BaseModel):
    account: str = "tata"
    base_url: str | None = None
    bearer_token: str | None = None
    refresh_token: str | None = None
    cookie: str | None = None
    sender_id: str | None = None
    workspace_id: str | None = None


_TATA_MOENGAGE_ACCOUNTS = {"tata", "tcl_promo", "tcl_trans", "tchfl", "wealth", "moneyfy", "all"}


def _moengage_credential_keys(account: str) -> dict[str, str]:
    """Each account has an independent configured MoEngage identity."""
    prefix = _account_prefix(account.lower().strip())
    return {field: f"{prefix}_MOENGAGE_{suffix}" for field, suffix in {
        "base_url": "BASE_URL", "bearer_token": "BEARER_TOKEN",
        "refresh_token": "REFRESH_TOKEN", "cookie": "COOKIE",
        "sender_id": "SENDER_ID", "workspace_id": "WORKSPACE_ID",
    }.items()}


@app.get("/api/moengage/credentials")
def get_moengage_credentials_endpoint(
    account: str = Query("tata"),
    current_user: dict = Depends(get_current_user),
):
    """Return MoEngage credential state (token, cookie, expiry) for an account."""
    _require_moengage_account_access(account, current_user)
    from moengage_sync import get_moengage_credentials

    creds = get_moengage_credentials(account)
    return _json_safe(
        {
            "ok": True,
            "account": account,
            "base_url": creds.get("base_url"),
            "sender_id": creds.get("sender_id"),
            "has_token": creds.get("has_token", False),
            "has_refresh_token": creds.get("has_refresh_token", False),
            "has_cookie": creds.get("has_cookie", False),
            "bearer_token": "",
            "refresh_token": "",
            "cookie": "",
            "workspace_id": creds.get("workspace_id", ""),
            "expired": creds.get("expired"),
            "expires_at": creds.get("expires_at"),
            "remaining_min": creds.get("remaining_min"),
        }
    )


@app.put("/api/moengage/credentials")
def update_moengage_credentials_endpoint(
    req: MoEngageCredentialUpdate, current_user: dict = Depends(get_current_user),
):
    """Save scoped settings once without plaintext files or Git persistence."""
    _require_moengage_account_access(req.account, current_user)
    if req.base_url and not re.fullmatch(r"https://dashboard(?:-\d+)?\.moengage\.com/?", req.base_url.strip()):
        raise HTTPException(status_code=422, detail="Use the exact HTTPS MoEngage dashboard origin.")
    if req.workspace_id and not re.fullmatch(r"[A-Za-z0-9]{24}", req.workspace_id.strip()):
        raise HTTPException(status_code=422, detail="Use the exact 24-character alphanumeric MoEngage dashboard workspace ID.")
    from portal_sessions import save_settings, save_session
    from karix_extension import SessionRequest, validate_session
    acc = req.account.lower().strip()
    keys = _moengage_credential_keys(acc)
    snapshot = None
    if any((req.bearer_token, req.refresh_token, req.cookie)):
        if not all((req.bearer_token, req.refresh_token, req.cookie)):
            raise HTTPException(status_code=422, detail="Manual MoEngage override requires bearer, refresh token and cookies from one session.")
        try:
            body = SessionRequest(
                account=acc, integration="moengage", bearer_token=req.bearer_token,
                refresh_token=req.refresh_token, cookie=req.cookie,
                base_url=req.base_url, workspace_id=req.workspace_id,
            )
        except ValidationError:
            raise HTTPException(status_code=422, detail="Invalid MoEngage credential snapshot.") from None
        snapshot = validate_session(body)
    mapping = {}
    for field in ("base_url", "workspace_id", "sender_id"):
        value = getattr(req, field)
        if value and value.strip():
            mapping[keys[field]] = value.strip().rstrip("/") if field == "base_url" else value.strip()
    if mapping:
        save_settings(acc, "moengage", mapping)
    if snapshot is not None:
        save_session(snapshot, acc, "moengage")
    return {"ok": True, "account": acc, "updated_keys": list(mapping), "storage": "encrypted_database"}


class MoEngageTestConnectionRequest(BaseModel):
    bearer_token: str | None = None
    cookie: str | None = None
    base_url: str | None = None
    sender_id: str | None = None
    workspace_id: str | None = None
    refresh_token: str | None = None


@app.post("/api/moengage/test")
def test_moengage_connection_endpoint(
    account: str = Query("tata"),
    body: MoEngageTestConnectionRequest | None = None,
    current_user: dict = Depends(get_current_user),
):
    """Test an account's MoEngage token validity by querying live templates."""
    _require_moengage_account_access(account, current_user)
    if body and any((body.bearer_token, body.refresh_token, body.cookie)):
        if not all((body.bearer_token, body.refresh_token, body.cookie)):
            raise HTTPException(status_code=422, detail="Check a complete MoEngage bearer, refresh token and cookie snapshot.")
        from karix_extension import SessionRequest, validate_session
        try:
            snapshot = SessionRequest(
                account=account, integration="moengage", bearer_token=body.bearer_token,
                refresh_token=body.refresh_token, cookie=body.cookie,
                base_url=body.base_url, workspace_id=body.workspace_id,
            )
        except ValidationError:
            raise HTTPException(status_code=422, detail="Invalid MoEngage session snapshot.") from None
        validate_session(snapshot)
        return {"ok": True, "message": "MoEngage session validated for the configured account and workspace."}
    from moengage_sync import test_moengage_connection

    token = (body.bearer_token or "").strip() if body and body.bearer_token else None
    cookie = (body.cookie or "").strip() if body and body.cookie else None
    base_url = (body.base_url or "").strip() if body and body.base_url else None
    sender_id = (body.sender_id or "").strip() if body and body.sender_id else None

    result = test_moengage_connection(
        account,
        token_override=token,
        cookie_override=cookie,
        base_url_override=base_url,
        sender_id_override=sender_id,
    )
    public = {key: result[key] for key in (
        "ok", "account", "base_url", "sender_id", "workspace_id", "has_token", "has_cookie",
        "has_refresh_token", "present", "expired", "expires_at", "iat", "remaining_sec",
        "remaining_min", "template_count",
    ) if key in result}
    if not result.get("ok"):
        if not result.get("has_token"):
            public["error"] = "No saved MoEngage session. Connect Auth Sync for this account and workspace."
        elif result.get("expired"):
            public["error"] = "Saved MoEngage session expired. Reload this workspace in your logged-in dashboard to sync a fresh session."
        else:
            public["error"] = "MoEngage could not read this workspace with the saved session. Check this account's Auth Sync status."
    return _json_safe(public)

@app.post("/api/moengage/rcs/sync-karix")
def sync_karix_rcs_to_moengage_endpoint(
    account: str = Query("tata"),
    semantic_dedup: bool = Query(True),
    resolve_attributes: bool = Query(True),
    workspace_id: str | None = Query(None),
    bot_id: str | None = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Pull approved RCS templates from Karix and register them in an account's MoEngage workspace."""
    _require_moengage_account_access(account, current_user)
    _require_rcs_sync_workspace(account, workspace_id)
    from moengage_sync import sync_karix_rcs_to_moengage

    try:
        result = sync_karix_rcs_to_moengage(
            account=account,
            semantic_dedup=semantic_dedup,
            resolve_attributes=resolve_attributes,
            workspace_id=workspace_id,
            bot_id=bot_id,
        )
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    log_activity(
        user=current_user.get("name", "Operator"),
        action="MOENGAGE_RCS_SYNC_KARIX",
        account=account,
        channel="rcs",
        details={
            "karix_total": result.get("karix_total"),
            "created_count": result.get("created_count"),
            "skipped_count": result.get("skipped_count"),
            "error_count": result.get("error_count"),
            "workspace_id": result.get("workspace_id"),
            "bot_id": bot_id,
        },
        status="success" if result.get("ok") else "failed",
    )

    return _json_safe(result)


class MoEngageAttributeResolveRequest(BaseModel):
    template_text: str
    allow_ai: bool = True


@app.post("/api/moengage/templates/resolve-attributes")
def resolve_moengage_attributes_endpoint(
    body: MoEngageAttributeResolveRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Map positional template variables ({{1}}, {{2}}) to MoEngage personalization tags
    (e.g. {{UserAttribute['first_name']}}, {{UserAttribute['emi_amount']}}).
    """
    from moengage_resolver import resolve_moengage_attributes

    res = resolve_moengage_attributes(body.template_text, allow_ai=body.allow_ai)
    return _json_safe(res.to_dict())


MOENGAGE_OPS_UPLOAD_MAX_BYTES = 20 * 1024 * 1024
_MOENGAGE_OPS_CONFIG_LOCK = threading.Lock()


class MoEngageWorkspaceUpdateRequest(BaseModel):
    workspace_name: str
    vertical: str
    workspace_id: str
    api_key: str | None = None
    data_center: str = "03"
    is_active: StrictBool = True
    original_workspace_name: str | None = None


def _authorize_moengage_ops(current_user: dict = Depends(get_current_user)) -> dict:
    require_tenant_access("tata", current_user)
    return current_user


def _validate_moengage_ops_filters(mode, custom_start, custom_end, workspace):
    from moengage_ops_client import get_date_range_bounds, normalize_ops_workspace_filter

    mode = mode.strip().lower()
    try:
        get_date_range_bounds(mode, custom_start, custom_end)
        workspace = normalize_ops_workspace_filter(workspace)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return mode, workspace


def _public_moengage_ops_workspace(config):
    return {
        "workspace_name": config.workspace_name,
        "vertical": config.vertical,
        "workspace_id": config.workspace_id,
        "api_key": "********" if config.api_key else "",
        "api_key_configured": bool(config.api_key),
        "data_center": config.data_center,
        "is_active": config.is_active,
    }


@app.get("/api/moengage/ops/dashboard")
def get_moengage_ops_dashboard(
    mode: str = Query("last_week"),
    custom_start: str | None = Query(None),
    custom_end: str | None = Query(None),
    workspace: str | None = Query(None),
    current_user: dict = Depends(_authorize_moengage_ops),
):
    """Get cached MoEngage Operations metrics for the selected reporting window."""
    from moengage_ops_client import compute_ops_dashboard_metrics, load_cached_ops_records

    mode, workspace = _validate_moengage_ops_filters(mode, custom_start, custom_end, workspace)
    try:
        records = load_cached_ops_records()
        metrics = compute_ops_dashboard_metrics(
            records, mode=mode, custom_start=custom_start, custom_end=custom_end, workspace_filter=workspace
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _json_safe(metrics)


@app.post("/api/moengage/ops/sync")
async def sync_moengage_ops_endpoint(
    current_user: dict = Depends(_authorize_moengage_ops),
):
    """Trigger live sync across the registered Tata MoEngage workspaces."""
    from moengage_ops_client import compute_ops_dashboard_metrics, sync_all_moengage_ops

    try:
        records = await asyncio.to_thread(sync_all_moengage_ops)
        metrics = compute_ops_dashboard_metrics(records, mode="last_week")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail="MoEngage sync failed; cached data was not replaced.") from exc
    return _json_safe({"ok": True, "total_records": len(records), "metrics": metrics})


@app.get("/api/moengage/ops/export-excel")
def export_moengage_ops_excel_endpoint(
    mode: str = Query("last_week"),
    custom_start: str | None = Query(None),
    custom_end: str | None = Query(None),
    workspace: str | None = Query(None),
    current_user: dict = Depends(_authorize_moengage_ops),
):
    """Download a request-private workbook matching the selected reporting filters."""
    from starlette.background import BackgroundTask
    from moengage_ops_client import export_ops_dashboard_excel

    mode, workspace = _validate_moengage_ops_filters(mode, custom_start, custom_end, workspace)
    with tempfile.NamedTemporaryFile(prefix="moengage-ops-", suffix=".xlsx", delete=False) as tmp:
        out_path = tmp.name
    try:
        export_ops_dashboard_excel(
            output_path=out_path, mode=mode, custom_start=custom_start,
            custom_end=custom_end, workspace_filter=workspace,
        )
        return FileResponse(
            out_path,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename="MoEngage_Ops_Dashboard_Live.xlsx",
            background=BackgroundTask(os.unlink, out_path),
        )
    except Exception as exc:
        os.unlink(out_path)
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        raise


@app.get("/api/moengage/ops/workspaces")
def get_moengage_ops_workspaces(
    current_user: dict = Depends(_authorize_moengage_ops),
):
    """List workspace configuration without returning provider credentials."""
    from moengage_ops_client import load_workspace_configs

    return [_public_moengage_ops_workspace(config) for config in load_workspace_configs()]


@app.post("/api/moengage/ops/workspaces")
def update_moengage_ops_workspace(
    body: MoEngageWorkspaceUpdateRequest,
    current_user: dict = Depends(_authorize_moengage_ops),
):
    """Add or update a workspace; blank or masked keys retain saved credentials."""
    from moengage_ops_client import (
        MoEngageWorkspaceConfig, load_workspace_configs, normalize_ops_workspace_filter, save_workspace_configs,
    )

    name = body.workspace_name.strip()
    workspace_id = body.workspace_id.strip()
    data_center = body.data_center.strip()
    if not name or len(name) > 100 or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise HTTPException(status_code=400, detail="Workspace name must contain 1–100 characters without control characters.")
    if workspace_id and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", workspace_id):
        raise HTTPException(status_code=400, detail="Workspace ID must contain 1–128 letters, digits, underscores or hyphens.")
    if data_center not in {"01", "02", "03", "04", "05", "06", "101"}:
        raise HTTPException(status_code=400, detail="Choose a supported MoEngage data center: 01–06 or 101.")
    try:
        vertical = normalize_ops_workspace_filter(body.vertical)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if vertical is None:
        raise HTTPException(status_code=400, detail="Choose a concrete workspace vertical.")
    key = (body.api_key or "").strip()
    preserve_key = not key or all(char in "*•" for char in key)
    if not preserve_key and (len(key) > 1024 or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in key)):
        raise HTTPException(status_code=400, detail="API key must be at most 1024 characters without whitespace or control characters.")

    with _MOENGAGE_OPS_CONFIG_LOCK:
        configs = load_workspace_configs()
        matches = [
            i for i, config in enumerate(configs)
            if config.workspace_name.strip().casefold() == name.casefold()
            or config.vertical.strip().casefold() == vertical.casefold()
        ]
        if body.original_workspace_name is not None:
            originals = [
                i for i, config in enumerate(configs)
                if config.workspace_name.strip().casefold() == body.original_workspace_name.strip().casefold()
            ]
            if not originals:
                raise HTTPException(status_code=404, detail="Original workspace no longer exists; refresh the workspace list.")
            matches = list(set(matches + originals))
        if len(matches) > 1:
            raise HTTPException(status_code=409, detail="Workspace name and vertical match different configurations.")
        index = matches[0] if matches else None
        previous = configs[index] if index is not None else None
        if workspace_id and any(
            i != index and config.workspace_id.strip().casefold() == workspace_id.casefold()
            for i, config in enumerate(configs)
        ):
            raise HTTPException(status_code=409, detail="Workspace ID is already registered to another vertical.")
        if preserve_key:
            key = previous.api_key if previous is not None else ""
        if body.is_active and (not workspace_id or not key):
            raise HTTPException(status_code=400, detail="Active workspaces require a workspace ID and an API key.")
        config = MoEngageWorkspaceConfig(
            workspace_name=name, vertical=vertical, workspace_id=workspace_id, api_key=key,
            campaign_report_key=previous.campaign_report_key if previous is not None else None,
            data_center=data_center, is_active=body.is_active,
        )
        if index is None:
            configs.append(config)
        else:
            configs[index] = config
        save_workspace_configs(configs)
    return {"ok": True, "workspace": _public_moengage_ops_workspace(config)}


@app.post("/api/moengage/ops/upload-export")
async def upload_moengage_export_endpoint(
    file: UploadFile = File(...),
    vertical: str = Query("TCL"),
    mode: str = Query("last_week"),
    custom_start: str | None = Query(None),
    custom_end: str | None = Query(None),
    workspace_filter: str | None = Query(None),
    current_user: dict = Depends(_authorize_moengage_ops),
):
    """Ingest a bounded MoEngage export and return the selected reporting metrics."""
    from moengage_ops_client import (
        compute_ops_dashboard_metrics, ingest_moengage_export_file, load_cached_ops_records,
        normalize_ops_workspace_filter,
    )

    mode, workspace_filter = _validate_moengage_ops_filters(mode, custom_start, custom_end, workspace_filter)
    try:
        vertical = normalize_ops_workspace_filter(vertical)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if vertical is None:
        raise HTTPException(status_code=400, detail="Choose a concrete upload vertical.")
    filename = Path((file.filename or "").replace("\\", "/")).name
    suffix = Path(filename).suffix.lower()
    if suffix not in {".zip", ".csv", ".tsv", ".xlsx", ".xls"}:
        raise HTTPException(status_code=400, detail="Upload a ZIP, CSV, TSV, XLSX or XLS export.")
    safe_name = re.sub(r"[^A-Za-z0-9_. -]", "_", Path(filename).stem)[:180] + suffix
    try:
        with tempfile.TemporaryDirectory(prefix="moengage-ops-upload-") as directory:
            tmp_path = Path(directory) / safe_name
            with tmp_path.open("wb") as tmp:
                size = 0
                while chunk := await file.read(1024 * 1024):
                    size += len(chunk)
                    if size > MOENGAGE_OPS_UPLOAD_MAX_BYTES:
                        raise HTTPException(status_code=413, detail="MoEngage exports must not exceed 20 MiB.")
                    tmp.write(chunk)
            if not size:
                raise HTTPException(status_code=400, detail="Uploaded file is empty.")
            res = await asyncio.to_thread(ingest_moengage_export_file, tmp_path, default_vertical=vertical)
            records = load_cached_ops_records()
            metrics = compute_ops_dashboard_metrics(
                records, mode=mode, custom_start=custom_start, custom_end=custom_end, workspace_filter=workspace_filter
            )
            return _json_safe({"ok": True, "filename": file.filename, "result": res, "metrics": metrics})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await file.close()

class MoEngageDraftPreviewRequest(BaseModel):
    account: str
    catalog: dict[str, Any]
    row: dict[str, Any] | None = None
    rows: list[Any] | None = None
    brief: dict[str, Any] | None = None
    overrides: dict[str, Any] | None = None


class MoEngageDraftRetryOnceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account: Literal["apparel"]
    row: dict[str, Any]
    expected_payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    acknowledge_duplicate_risk: StrictBool


def _authorize_moengage_preview(account: str, current_user: dict) -> str:
    from moengage_drafts import authorize_draft_account

    if current_user.get("sub") in (None, "usr_anon"):
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        authorize_draft_account(account, current_user)
    except (PermissionError, ValueError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    creator = current_user.get("email")
    if not isinstance(creator, str) or "@" not in creator:
        raise HTTPException(status_code=403, detail="Authenticated creator email required")
    return creator


@app.get("/api/apparel/whatsapp/catalog")
def apparel_whatsapp_catalog_endpoint(
    brand: str | None = Query(None), reference_id: str | None = Query(None),
    current_user: dict = Depends(get_current_user),
):
    from apparel_whatsapp import catalog
    _authorize_moengage_preview("apparel", current_user)
    try:
        return catalog(brand, current_user, reference_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/apparel/whatsapp/media")
async def apparel_whatsapp_media_endpoint(
    brand: str = Form(...), file: UploadFile | None = File(None),
    drive_url: str | None = Form(None), current_user: dict = Depends(get_current_user),
):
    from apparel_whatsapp import upload_image
    _authorize_moengage_preview("apparel", current_user)
    try:
        data = await file.read(5 * 1024 * 1024 + 1) if file else None
        return await asyncio.to_thread(upload_image, brand, content=data,
                                       filename=file.filename if file else "", drive_url=drive_url)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        if file:
            await file.close()


@app.post("/api/apparel/whatsapp/preview")
async def apparel_whatsapp_preview_endpoint(
    options_json: str = Form(...), file: UploadFile | None = File(None),
    spreadsheet_url: str | None = Form(None), current_user: dict = Depends(get_current_user),
):
    from apparel_whatsapp import prepare_source
    _authorize_moengage_preview("apparel", current_user)
    try:
        if len(options_json) > 262144:
            raise ValueError("Review options exceed the supported size")
        options = json.loads(options_json)
        data = await file.read(5 * 1024 * 1024 + 1) if file else None
        return await asyncio.to_thread(prepare_source, file.filename if file else None,
                                       data, spreadsheet_url, options, current_user)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        if file:
            await file.close()


@app.post("/api/apparel/whatsapp/batches")
async def apparel_whatsapp_stage_endpoint(
    options_json: str = Form(...), file: UploadFile | None = File(None),
    spreadsheet_url: str | None = Form(None), current_user: dict = Depends(get_current_user),
):
    from apparel_whatsapp import prepare_source
    _authorize_moengage_preview("apparel", current_user)
    try:
        if len(options_json) > 262144:
            raise ValueError("Review options exceed the supported size")
        options = json.loads(options_json)
        data = await file.read(5 * 1024 * 1024 + 1) if file else None
        return await asyncio.to_thread(prepare_source, file.filename if file else None,
                                       data, spreadsheet_url, options, current_user, stage=True)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        if file:
            await file.close()


@app.post("/api/moengage/drafts/preview")
def preview_moengage_drafts_endpoint(
    body: MoEngageDraftPreviewRequest,
    current_user: dict = Depends(get_current_user),
):
    """Preview JSON rows or an already-parsed Jira brief; no provider reads/writes."""
    from moengage_preview import prepare_batch, rows_from_jira_brief

    creator = _authorize_moengage_preview(body.account, current_user)
    if sum(value is not None for value in (body.row, body.rows, body.brief)) != 1:
        raise HTTPException(status_code=400, detail="Provide exactly one of row, rows, brief")
    try:
        if body.brief is not None:
            rows = rows_from_jira_brief(body.brief, body.overrides or {}, body.account)
            source_type = "jira_export"
        else:
            rows = body.rows if body.rows is not None else [body.row]
            source_type = "json"
        return prepare_batch(rows, body.account, body.catalog, creator, source_type=source_type)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/moengage/drafts/preview-file")
async def preview_moengage_drafts_file_endpoint(
    file: UploadFile = File(...),
    account: str = Form(...),
    catalog_json: str = Form(...),
    current_user: dict = Depends(get_current_user),
):
    """Preview CSV/XLSX rows in memory, preserving their physical source identities."""
    from moengage_preview import prepare_batch, rows_from_file

    creator = _authorize_moengage_preview(account, current_user)
    try:
        catalog = json.loads(catalog_json)
        if not isinstance(catalog, dict):
            raise ValueError("catalog_json must be an object")
        rows = rows_from_file(file.filename or "", await file.read(5 * 1024 * 1024 + 1), account)
        return prepare_batch(rows, account, catalog, creator, source_type="spreadsheet")
    except (ValueError, UnicodeError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc



@app.post("/api/moengage/drafts/preview-upload")
async def preview_moengage_drafts_upload_endpoint(
    file: UploadFile = File(...),
    account: str = Form(...),
    current_user: dict = Depends(get_current_user),
):
    """Preview spreadsheet candidates against this deployment's account catalog."""
    from moengage_draft_creation import load_server_catalog
    from moengage_draft_batches import prepare_routed_batch
    from moengage_preview import rows_from_file

    creator = _authorize_moengage_preview(account, current_user)
    try:
        catalog = load_server_catalog(account)
        rows = rows_from_file(file.filename or "", await file.read(5 * 1024 * 1024 + 1), account)
        return prepare_routed_batch(rows, account, current_user, catalog, source_type="spreadsheet")
    except PermissionError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    except (ValueError, UnicodeError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

@app.get("/api/moengage/drafts/workspaces")
def get_moengage_draft_workspaces_endpoint(
    account: str = Query(...), current_user: dict = Depends(get_current_user),
):
    from moengage_workspaces import list_workspace_choices

    _authorize_moengage_preview(account, current_user)
    try:
        return {"workspaces": list_workspace_choices(account, current_user)}
    except (ValueError, PermissionError) as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc


@app.get("/api/moengage/drafts/catalog")
def get_moengage_drafts_catalog_endpoint(
    account: str = Query(...),
    current_user: dict = Depends(get_current_user),
    workspace: str | None = Query(None),
):
    """Return the verified catalog of segments, senders, platforms, and templates for this account."""
    from moengage_draft_creation import load_server_catalog

    _authorize_moengage_preview(account, current_user)
    try:
        if workspace:
            from moengage_workspaces import workspace_catalog

            return workspace_catalog(account, current_user, workspace)
        return load_server_catalog(account)
    except PermissionError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/moengage/drafts/batches")
async def stage_moengage_draft_batch_endpoint(
    file: UploadFile = File(...),
    account: str = Form(...),
    current_user: dict = Depends(get_current_user),
):
    """Persist every CSV/XLSX row for account-bound, human-reviewed draft creation."""
    from moengage_draft_batches import DraftBatchQueue
    from moengage_draft_creation import load_server_catalog
    from moengage_preview import rows_from_file

    _authorize_moengage_preview(account, current_user)
    try:
        catalog = load_server_catalog(account)
        rows = rows_from_file(file.filename or "", await file.read(5 * 1024 * 1024 + 1), account)
        if not rows:
            raise ValueError("Spreadsheet contains no campaign rows")
        return DraftBatchQueue(account, current_user, catalog).stage(rows, rows[0]["source_ref"])
    except PermissionError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    except (ValueError, UnicodeError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/moengage/drafts/batches/{batch_id}")
def get_moengage_draft_batch_endpoint(
    batch_id: str,
    account: str = Query(...),
    current_user: dict = Depends(get_current_user),
):
    from moengage_draft_batches import BatchAccessDenied, DraftBatchQueue
    from moengage_draft_creation import load_server_catalog

    _authorize_moengage_preview(account, current_user)
    try:
        return DraftBatchQueue(account, current_user, load_server_catalog(account)).get(batch_id)
    except BatchAccessDenied as exc:
        raise HTTPException(status_code=403, detail="Draft batch access denied") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    except (ValueError, UnicodeError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Draft batch not found") from exc


@app.delete("/api/moengage/drafts/batches/{batch_id}")
def archive_moengage_draft_batch_endpoint(
    batch_id: str,
    account: str = Query(...),
    current_user: dict = Depends(get_current_user),
):
    """Remove owned app history only; retain all audit/claim records and remote drafts."""
    from moengage_draft_batches import BatchAccessDenied, DraftBatchQueue
    from moengage_draft_creation import load_server_catalog

    _authorize_moengage_preview(account, current_user)
    try:
        return DraftBatchQueue(account, current_user, load_server_catalog(account)).archive(batch_id)
    except BatchAccessDenied as exc:
        raise HTTPException(status_code=403, detail="Draft batch access denied") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Draft batch not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/moengage/drafts/batches/{batch_id}/rows/{row_id}/create")
def create_moengage_draft_batch_row_endpoint(
    batch_id: str,
    row_id: str,
    account: str = Form(...),
    current_user: dict = Depends(get_current_user),
):
    """Create one selected row; an ambiguous request is never blindly retried."""
    from moengage_draft_batches import BatchAccessDenied, DraftBatchQueue
    from moengage_draft_creation import RateLimitError, load_server_catalog

    _authorize_moengage_preview(account, current_user)
    try:
        return DraftBatchQueue(account, current_user, load_server_catalog(account)).create_row(batch_id, row_id)
    except BatchAccessDenied as exc:
        raise HTTPException(status_code=403, detail="Draft batch access denied") from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Draft batch row not found") from exc
    except ValueError as exc:
        status_code = 409 if "already reserved" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Draft batch state unavailable; inspect the batch before retry")
        raise HTTPException(status_code=503, detail="Draft state unavailable; inspect before retry") from exc


@app.post("/api/moengage/drafts/batches/{batch_id}/rows/{row_id}/reconcile")
def reconcile_moengage_draft_batch_row_endpoint(
    batch_id: str,
    row_id: str,
    account: str = Form(...),
    current_user: dict = Depends(get_current_user),
):
    """Read MoEngage Drafts and reconcile an owned attempt without another create."""
    from moengage_draft_batches import BatchAccessDenied, DraftBatchQueue
    from moengage_draft_creation import load_server_catalog

    _authorize_moengage_preview(account, current_user)
    try:
        return DraftBatchQueue(account, current_user, load_server_catalog(account)).reconcile_row(batch_id, row_id)
    except BatchAccessDenied as exc:
        raise HTTPException(status_code=403, detail="Draft batch access denied") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Draft batch row not found") from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/moengage/drafts/batches/{batch_id}/rows/{row_id}/retry-once")
def retry_moengage_draft_batch_row_once_endpoint(
    batch_id: str,
    row_id: str,
    body: MoEngageDraftRetryOnceRequest,
    current_user: dict = Depends(get_current_user),
):
    """Authorize one audited retry using resolved sender/template IDs, never publishing."""
    from moengage_draft_batches import BatchAccessDenied, DraftBatchQueue
    from moengage_draft_creation import RateLimitError, load_server_catalog

    _authorize_moengage_preview(body.account, current_user)
    if body.acknowledge_duplicate_risk is not True:
        raise HTTPException(status_code=400, detail="Explicit duplicate-risk acknowledgement required")
    try:
        return DraftBatchQueue(body.account, current_user, load_server_catalog(body.account)).retry_row_once(
            batch_id, row_id, body.row, body.expected_payload_hash)
    except BatchAccessDenied as exc:
        raise HTTPException(status_code=403, detail="Draft batch access denied") from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Draft batch row not found") from exc
    except (ValueError, RuntimeError) as exc:
        status_code = 409 if "already reserved" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Draft retry state unavailable; inspect the batch before retry")
        raise HTTPException(status_code=503, detail="Draft state unavailable; inspect before retry") from exc


@app.post("/api/moengage/drafts/batches/{batch_id}/automate-whatsapp")
def automate_moengage_whatsapp_batch_endpoint(
    batch_id: str,
    account: str = Form(...),
    current_user: dict = Depends(get_current_user),
):
    """Create explicitly routed WhatsApp drafts and verify saved fields in that workspace."""
    from moengage_whatsapp_worker import automate_whatsapp_draft_batch

    _authorize_moengage_preview(account, current_user)
    try:
        return automate_whatsapp_draft_batch(batch_id, account, current_user)
    except PermissionError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class MoEngageDraftCreateRequest(BaseModel):
    account: str
    row: dict[str, Any]


@app.post("/api/moengage/drafts/create")
def create_moengage_draft_endpoint(
    body: MoEngageDraftCreateRequest,
    current_user: dict = Depends(get_current_user),
):
    """Create one audited V5 draft; never accept a caller-supplied catalog or payload."""
    from moengage_draft_creation import DraftCreation, RateLimitError

    _authorize_moengage_preview(body.account, current_user)
    try:
        selector = (body.row.get("workspace_id") or body.row.get("workspace")) if str(body.row.get("channel", "")).upper() == "WHATSAPP" else None
        options = {key: str(body.row.get(field) or "") or None for key, field in
                   (("reference_id", "goal_reference_id"), ("template_ref", "whatsapp_template_id"))} if body.account == "apparel" else {}
        return DraftCreation.from_environment(body.account, current_user, workspace_id=selector, **options).create(body.row)
    except RateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    except ValueError as exc:
        status_code = 409 if "already reserved" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Draft persistence unavailable; inspect the row before retry")
        raise HTTPException(status_code=503, detail="Draft state unavailable; inspect before retry") from exc


class MoEngageMcpTokenRequest(BaseModel):
    account: str = "tata"
    access_token: str = ""
    refresh_token: str | None = None
    mcp_url: str | None = None


class MoEngageMcpOAuthStartRequest(BaseModel):
    account: str = "tata"
    redirect_uri: str | None = None
    return_to: str = "/settings"


class MoEngageMcpToolCallRequest(BaseModel):
    account: str = "tata"
    tool_name: str
    arguments: dict = {}


@app.get("/api/moengage/mcp/status")
def get_moengage_mcp_status_endpoint(
    account: str = Query("tata"),
    current_user: dict = Depends(get_current_user),
):
    """Get MoEngage MCP server URL, OAuth status, and generic MCP config JSON."""
    _require_moengage_account_access(account, current_user)
    from moengage_mcp import get_mcp_status

    return _json_safe(get_mcp_status(account))


@app.post("/api/moengage/mcp/token")
def save_moengage_mcp_token_endpoint(
    body: MoEngageMcpTokenRequest,
    current_user: dict = Depends(get_current_user),
):
    """Save MoEngage MCP access/refresh token or server URL."""
    _require_moengage_account_access(body.account, current_user)
    from moengage_mcp import save_mcp_tokens

    status = save_mcp_tokens(
        account=body.account,
        access_token=body.access_token,
        refresh_token=body.refresh_token,
        mcp_url=body.mcp_url,
    )
    return _json_safe({"ok": True, **status})


@app.post("/api/moengage/mcp/oauth/start")
def start_moengage_mcp_oauth_endpoint(
    body: MoEngageMcpOAuthStartRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    """Initiate OAuth 2.0 + PKCE flow against https://moeauth.moengage.com for https://mcp.moengage.com."""
    _require_moengage_account_access(body.account, current_user)
    from moengage_mcp import start_mcp_oauth

    redirect_uri = body.redirect_uri
    if not redirect_uri:
        origin = request.headers.get("origin") or str(request.base_url).rstrip("/")
        redirect_uri = f"{origin.rstrip('/')}/api/moengage/mcp/oauth/callback"

    try:
        res = start_mcp_oauth(
            redirect_uri=redirect_uri,
            account=body.account,
            return_to=body.return_to,
        )
        return _json_safe(res)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/moengage/mcp/oauth/callback")
def moengage_mcp_oauth_callback_endpoint(
    code: str | None = Query(None),
    state: str | None = Query(None),
    error: str | None = Query(None),
    error_description: str | None = Query(None),
):
    """Handle OAuth 2.0 callback from https://moeauth.moengage.com and redirect back to the UI."""
    from fastapi.responses import RedirectResponse
    from moengage_mcp import complete_mcp_oauth

    if error:
        msg = urllib.parse.quote(error_description or error)
        return RedirectResponse(url=f"/settings?mcp_error={msg}")

    if not code or not state:
        return RedirectResponse(url="/settings?mcp_error=Missing+authorization+code+or+state")

    try:
        res = complete_mcp_oauth(code=code, state=state)
        return_to = res.get("return_to") or "/settings"
        sep = "&" if "?" in return_to else "?"
        return RedirectResponse(url=f"{return_to}{sep}mcp_connected=1")
    except Exception as exc:
        msg = urllib.parse.quote(str(exc))
        return RedirectResponse(url=f"/settings?mcp_error={msg}")


@app.post("/api/moengage/mcp/test")
def test_moengage_mcp_endpoint(
    account: str = Query("tata"),
    token: str | None = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Test connectivity with https://mcp.moengage.com and list available tools."""
    from moengage_mcp import test_mcp_connection

    return _json_safe(test_mcp_connection(account=account, token_override=token))


@app.get("/api/moengage/mcp/tools")
def list_moengage_mcp_tools_endpoint(
    account: str = Query("tata"),
    current_user: dict = Depends(get_current_user),
):
    """List all tools exposed by https://mcp.moengage.com for the authenticated workspace."""
    from moengage_mcp import list_mcp_tools

    try:
        tools = list_mcp_tools(account=account)
        return _json_safe({"ok": True, "tools": tools})
    except Exception as exc:
        return _json_safe({"ok": False, "error": str(exc), "tools": []})


@app.post("/api/moengage/mcp/call")
def call_moengage_mcp_tool_endpoint(
    body: MoEngageMcpToolCallRequest,
    current_user: dict = Depends(get_current_user),
):
    """Permit only read-only MCP discovery; draft writes use a separate V5 interface."""
    if current_user.get("sub") in (None, "usr_anon"):
        raise HTTPException(status_code=401, detail="Authentication required")
    require_tenant_access(body.account, current_user)
    if body.tool_name not in {"search_campaigns", "search_flows", "list_segments", "get_campaign_stats"}:
        raise HTTPException(status_code=403, detail="MCP tool is not allowed")
    from moengage_mcp import call_mcp_tool

    try:
        res = call_mcp_tool(body.tool_name, body.arguments, account=body.account)
        return _json_safe(res)
    except Exception as exc:
        return _json_safe({"ok": False, "tool": body.tool_name, "error": str(exc)})


@app.get("/api/moengage/mcp/campaigns")
def search_moengage_mcp_campaigns_endpoint(
    account: str = Query("tata"),
    query: str | None = Query(None),
    channel: str | None = Query(None),
    status: str | None = Query(None),
    limit: int = Query(25),
    current_user: dict = Depends(get_current_user),
):
    """Search campaigns across channels via MoEngage MCP `search_campaigns`."""
    from moengage_mcp import mcp_search_campaigns

    try:
        return _json_safe(mcp_search_campaigns(account=account, query=query, channel=channel, status=status, limit=limit))
    except Exception as exc:
        return _json_safe({"ok": False, "error": str(exc)})


@app.get("/api/moengage/mcp/flows")
def search_moengage_mcp_flows_endpoint(
    account: str = Query("tata"),
    query: str | None = Query(None),
    status: str | None = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Search flows via MoEngage MCP `search_flows`."""
    from moengage_mcp import mcp_search_flows

    try:
        return _json_safe(mcp_search_flows(account=account, query=query, status=status))
    except Exception as exc:
        return _json_safe({"ok": False, "error": str(exc)})


@app.get("/api/moengage/mcp/segments")
def list_moengage_mcp_segments_endpoint(
    account: str = Query("tata"),
    name: str | None = Query(None),
    page: int = Query(1),
    page_size: int = Query(20),
    current_user: dict = Depends(get_current_user),
):
    """Browse segments via MoEngage MCP `list_segments`."""
    from moengage_mcp import mcp_list_segments

    try:
        return _json_safe(mcp_list_segments(account=account, name=name, page=page, page_size=page_size))
    except Exception as exc:
        return _json_safe({"ok": False, "error": str(exc)})
class TicketTransferRequest(BaseModel):
    issue_key: str
    to_account_id: str
    handover_note: str = ""
    transferred_by: str | None = None
    sync_to_jira: bool = True


class BulkTicketTransferRequest(BaseModel):
    issue_keys: list[str]
    to_account_id: str
    handover_note: str = ""
    transferred_by: str | None = None
    sync_to_jira: bool = True


class AiRebalanceRequest(BaseModel):
    prompt: str
    project: str = "TCN"
    auto_execute: bool = False
    sync_to_jira: bool = True

@app.get("/api/work-management/dashboard")
def get_work_management_dashboard_endpoint(
    project: str = Query("TCN"),
    limit: int = Query(100),
    auto_assign_unassigned: bool = Query(False),
    current_user: dict = Depends(get_current_user),
):
    """
    Get real-time work management dashboard connected to Jira Cloud:
    - Status breakdown (Pending, Blocked, Done)
    - Due Date Timeline (Overdue, Today, Tomorrow, Day After, Later)
    - Assignee Capacity metrics (Dnyanesh, Mrunalini, Neel, interns)
    - Filterable work tickets list
    """
    from work_manager import get_work_management_dashboard

    data = get_work_management_dashboard(project=project, limit=limit, auto_assign_unassigned=auto_assign_unassigned)
    return _json_safe(data)


@app.get("/api/work-management/projects")
def get_work_management_projects_endpoint(
    current_user: dict = Depends(get_current_user),
):
    """List available Tata Capital Jira projects for work management."""
    from work_manager import JIRA_PROJECTS_CATALOG

    return _json_safe(JIRA_PROJECTS_CATALOG)


@app.get("/api/work-management/assignees")
def get_work_management_assignees_endpoint(
    project: str = Query("TCN"),
    current_user: dict = Depends(get_current_user),
):
    """List assignable Jira team members with their active capacity metrics."""
    from work_manager import fetch_assignable_jira_users

    users = fetch_assignable_jira_users(project=project)
    return _json_safe([u.to_dict() for u in users])

class TeamAllocationUpdateRequest(BaseModel):
    member_name: str
    is_active: bool


@app.get("/api/work-management/allocation-settings")
def get_team_allocation_settings_endpoint(
    current_user: dict = Depends(get_current_user),
):
    """Retrieve team member allocation eligibility settings."""
    from work_manager import get_all_allocation_settings

    settings = get_all_allocation_settings()
    return _json_safe({"ok": True, "settings": settings})


@app.post("/api/work-management/allocation-settings")
def update_team_allocation_setting_endpoint(
    body: TeamAllocationUpdateRequest,
    current_user: dict = Depends(get_current_user),
):
    """Update team member allocation eligibility (include/exclude from ticket distribution)."""
    from work_manager import set_member_allocation_status

    result = set_member_allocation_status(body.member_name, body.is_active)
    log_activity(
        user=current_user.get("name", "Operator"),
        action="TEAM_ALLOCATION_UPDATE",
        account="tata",
        channel="all",
        details={
            "member_name": body.member_name,
            "is_active_for_allocation": body.is_active,
        },
        status="success",
    )
    return _json_safe(result)

def require_transfer_authorization(user: dict[str, Any]) -> None:
    """
    Authorization policy:
    Only three people have the power to transfer tickets that have their account on Jira:
    Dnyanesh Khawas, Neel Shah, and Mrunalini Gawande (plus superadmin).
    """
    if user.get("role") in ("superadmin", "admin"):
        return

    email = str(user.get("email") or "").lower().strip()
    name = str(user.get("name") or "").lower().strip()

    allowed = ("dnyanesh", "neel", "mrunali", "mrunalini", "naman")
    if any(k in email for k in allowed) or any(k in name for k in allowed):
        return

    raise HTTPException(
        status_code=403,
        detail=(
            "Permission Denied: Only authorized Jira managers (Dnyanesh Khawas, Neel Shah, "
            "and Mrunalini Gawande) have the power to transfer tickets."
        ),
    )


@app.post("/api/work-management/transfer")
def transfer_jira_ticket_endpoint(
    body: TicketTransferRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Transfer/reassign a Jira ticket to another team member or intern.
    Strictly authorized to Dnyanesh, Neel, and Mrunalini.
    """
    require_transfer_authorization(current_user)
    from work_manager import transfer_jira_ticket

    operator = body.transferred_by or current_user.get("name") or "Work Management Operator"
    result = transfer_jira_ticket(
        issue_key=body.issue_key,
        to_account_id=body.to_account_id,
        handover_note=body.handover_note,
        transferred_by=operator,
        sync_to_jira=body.sync_to_jira,
    )
    return _json_safe(result)


@app.post("/api/work-management/bulk-transfer")
def bulk_transfer_jira_tickets_endpoint(
    body: BulkTicketTransferRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Bulk transfer/reassign multiple Jira tickets to another team member or intern.
    Strictly authorized to Dnyanesh, Neel, and Mrunalini.
    """
    require_transfer_authorization(current_user)
    from work_manager import bulk_transfer_jira_tickets

    operator = body.transferred_by or current_user.get("name") or "Work Management Operator"
    result = bulk_transfer_jira_tickets(
        issue_keys=body.issue_keys,
        to_account_id=body.to_account_id,
        handover_note=body.handover_note,
        transferred_by=operator,
        sync_to_jira=body.sync_to_jira,
    )
    return _json_safe(result)


@app.post("/api/work-management/assign-unassigned")
def assign_unassigned_to_neel_endpoint(
    project: str = Query("ALL"),
    current_user: dict = Depends(get_current_user),
):
    """
    Assign all unassigned Jira tickets to Neel Shah directly in Jira Cloud.
    """
    from work_manager import assign_unassigned_tickets_to_neel

    result = assign_unassigned_tickets_to_neel(project=project)
    return _json_safe(result)


@app.post("/api/work-management/ai-rebalance")
def ai_rebalance_workload_endpoint(
    body: AiRebalanceRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Autonomous AI Workload Balancing Agent.
    Evaluates operator workloads and user context (e.g. 'Dnyanesh is overloaded'),
    proposing and optionally executing reassignments to interns/peers.
    """
    from work_manager import ai_rebalance_workload

    operator = current_user.get("name") or "AI Workload Agent"
    result = ai_rebalance_workload(
        context_prompt=body.prompt,
        project=body.project,
        auto_execute=body.auto_execute,
        operator_name=operator,
        sync_to_jira=body.sync_to_jira,
    )
    return _json_safe(result)


@app.get("/api/work-management/turnaround-analytics")
def get_turnaround_analytics_endpoint(
    project: str = Query("SWCM"),
    limit: int = Query(100),
    current_user: dict = Depends(get_current_user),
):
    """
    Get management turnaround analytics:
    - Operator cycle time (turnaround velocity)
    - Bottleneck & roadblock attribution (Tata Capital vs Karix vs Attributics)
    - Stalled tickets with root cause and aging hours
    """
    from work_manager import get_turnaround_and_bottleneck_analytics

    data = get_turnaround_and_bottleneck_analytics(project=project, limit=limit)
    return _json_safe(data)


class DispatchAlertsRequest(BaseModel):
    project: str = "ALL"
    stage: str = "AUTO"  # MORNING, MIDDAY, EOD, AUTO
    dry_run: bool = False
    send_google_chat: bool = True
    send_email: bool = True
    send_whatsapp: bool = True
    google_chat_webhook_url: str | None = None
    whatsapp_gateway_url: str | None = None
    whatsapp_group_name: str | None = None
    whatsapp_group_id: str | None = None
    force: bool = False

class SchedulerToggleRequest(BaseModel):
    enabled: bool


@app.get("/api/work-management/alerts/preview")
def preview_alerts_endpoint(
    project: str = Query("ALL"),
    stage: str = Query("AUTO"),
    current_user: dict = Depends(get_current_user),
):
    """
    Preview daily SLA alert emails for campaigns due today.
    Stages:
    - MORNING (10:00 AM IST): Kickoff stating total campaigns due today.
    - MIDDAY (1:00 PM IST): Progress check stating remaining pending campaigns.
    - EOD (4:00 PM IST): Urgent escalation warning for incomplete campaigns.
    - AUTO: Infers stage from current IST time.
    """
    from email_notifier import preview_due_today_alerts

    data = preview_due_today_alerts(project=project, stage=stage)
    return _json_safe(data)


@app.post("/api/work-management/alerts/dispatch")
def dispatch_alerts_endpoint(
    body: DispatchAlertsRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Dispatch daily SLA alert emails to operators with campaigns due today that are not done.
    """
    from email_notifier import dispatch_due_today_alerts

    operator = current_user.get("name") or "Operator"
    data = dispatch_due_today_alerts(
        project=body.project,
        stage=body.stage,
        dry_run=body.dry_run,
        operator_name=operator,
        send_google_chat=body.send_google_chat,
        send_email=body.send_email,
        send_whatsapp=body.send_whatsapp,
        google_chat_webhook_url=body.google_chat_webhook_url,
        whatsapp_gateway_url=body.whatsapp_gateway_url,
        whatsapp_group_name=body.whatsapp_group_name,
        whatsapp_group_id=body.whatsapp_group_id,
        force=body.force,
    )
    return _json_safe(data)


@app.get("/api/work-management/alerts/scheduler-status")
def scheduler_status_endpoint(
    current_user: dict = Depends(get_current_user),
):
    """
    Get current state of the automated 10am/1pm/4pm IST alert scheduler.
    """
    from email_notifier import SCHEDULER_STATE, determine_current_stage, get_current_ist_time

    ist_now = get_current_ist_time()
    return _json_safe(
        {
            "enabled": SCHEDULER_STATE.enabled,
            "ist_time": ist_now.strftime("%Y-%m-%d %H:%M:%S IST"),
            "current_stage": determine_current_stage(ist_now),
            "last_sent": SCHEDULER_STATE.last_sent,
            "history": SCHEDULER_STATE.history[-10:],
        }
    )


@app.post("/api/work-management/alerts/scheduler-toggle")
def scheduler_toggle_endpoint(
    body: SchedulerToggleRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Enable or disable the automated daily alert scheduler.
    """
    from email_notifier import SCHEDULER_STATE, determine_current_stage, get_current_ist_time

    SCHEDULER_STATE.enabled = body.enabled
    ist_now = get_current_ist_time()
    return _json_safe(
        {
            "enabled": SCHEDULER_STATE.enabled,
            "ist_time": ist_now.strftime("%Y-%m-%d %H:%M:%S IST"),
            "current_stage": determine_current_stage(ist_now),
            "message": f"Automated alert scheduler is now {'ENABLED' if body.enabled else 'DISABLED'}.",
        }
    )


@app.get("/api/whatsapp-gateway/status")
def whatsapp_gateway_status_endpoint(current_user: dict = Depends(get_current_user)):
    """Check status of the self-hosted WhatsApp Gateway."""
    gw_url = os.getenv("WHATSAPP_GATEWAY_URL") or "http://127.0.0.1:5005"
    try:
        r = http_client.get(f"{gw_url.rstrip('/')}/status", timeout=4)
        return r.json()
    except Exception as exc:
        return {"ok": False, "status": "OFFLINE", "connected": False, "error": f"Gateway unreachable at {gw_url}: {exc}"}


@app.get("/api/whatsapp-gateway/qr")
def whatsapp_gateway_qr_endpoint(current_user: dict = Depends(get_current_user)):
    """Get active QR code data and base64 image from WhatsApp gateway for mobile pairing."""
    gw_url = os.getenv("WHATSAPP_GATEWAY_URL") or "http://127.0.0.1:5005"
    try:
        r = http_client.get(f"{gw_url.rstrip('/')}/qr", timeout=4)
        return r.json()
    except Exception as exc:
        return {"ok": False, "status": "OFFLINE", "error": f"Gateway unreachable: {exc}"}


@app.get("/api/whatsapp-gateway/qr.html")
def whatsapp_gateway_qr_html_endpoint():
    """Proxy interactive QR code pairing page from WhatsApp gateway."""
    gw_url = os.getenv("WHATSAPP_GATEWAY_URL") or "http://127.0.0.1:5005"
    try:
        r = http_client.get(f"{gw_url.rstrip('/')}/qr.html", timeout=5)
        return HTMLResponse(content=r.text, status_code=r.status_code)
    except Exception as exc:
        return HTMLResponse(
            content=f"<!DOCTYPE html><html><body style='font-family:-apple-system,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;background:#f8fafc;'><div style='background:white;padding:2rem;border-radius:1rem;text-align:center;box-shadow:0 4px 6px -1px rgb(0 0 0 / 0.1);'><h3 style='margin-top:0;'>WhatsApp Gateway starting up...</h3><p style='font-size:0.85rem;color:#64748b;'>{exc}</p><p style='font-size:0.75rem;color:#94a3b8;'>Auto-refreshing in 4s...</p></div><meta http-equiv='refresh' content='4'></body></html>",
            status_code=503,
        )

@app.get("/api/whatsapp-gateway/groups")
def whatsapp_gateway_groups_endpoint(current_user: dict = Depends(get_current_user)):
    """List WhatsApp groups available on the connected WhatsApp gateway account."""
    gw_url = os.getenv("WHATSAPP_GATEWAY_URL") or "http://127.0.0.1:5005"
    try:
        r = http_client.get(f"{gw_url.rstrip('/')}/groups", timeout=8)
        return r.json()
    except Exception as exc:
        return {"ok": False, "groups": [], "error": f"Gateway unreachable: {exc}"}


@app.post("/api/whatsapp-gateway/session/backup")
def backup_whatsapp_session_endpoint(payload: dict = Body(...)):
    """Backup Baileys auth keys into persistent database."""
    key = payload.get("key")
    value = payload.get("value")
    if key and value:
        from db import save_whatsapp_session_key
        save_whatsapp_session_key(str(key), str(value))
        return {"ok": True}
    return {"ok": False, "error": "Missing key or value"}


@app.get("/api/whatsapp-gateway/session/restore")
def restore_whatsapp_session_endpoint():
    """Restore all backed-up Baileys auth keys from persistent database."""
    from db import get_all_whatsapp_session_data
    data = get_all_whatsapp_session_data()
    return {"ok": True, "count": len(data), "session": data}


@app.post("/api/cron/sla-dispatch")
def cron_sla_dispatch_endpoint(payload: dict = Body(default_factory=dict)):
    """Triggered by scheduled automation to dispatch SLA alerts."""
    from email_notifier import dispatch_due_today_alerts

    stage = payload.get("stage", "AUTO")
    res = dispatch_due_today_alerts(
        project="ALL",
        stage=stage,
        dry_run=False,
        force=False,
        send_whatsapp=True,
        whatsapp_group_name="Internal_TCL<>Att",
        whatsapp_group_id="120363413267146720@g.us",
        send_google_chat=False,
        send_email=False,
    )
    return {"ok": True, "stage": stage, "dispatch_result": res}


@app.get("/api/work-management/alerts/delivery-logs")
def get_delivery_logs_endpoint(
    limit: int = Query(15),
    current_user: dict = Depends(get_current_user),
):
    """Fetch live transactional delivery event logs from Brevo API."""
    from email_notifier import get_brevo_event_logs

    return _json_safe(get_brevo_event_logs(limit=limit))


@app.on_event("startup")
async def start_alert_scheduler_task():
    """Start the background scheduler task for 10am, 1pm, 4pm IST alert runs."""
    from email_notifier import SCHEDULER_STATE, run_scheduler_loop

    if SCHEDULER_STATE.task is None or SCHEDULER_STATE.task.done():
        SCHEDULER_STATE.task = asyncio.create_task(run_scheduler_loop())
