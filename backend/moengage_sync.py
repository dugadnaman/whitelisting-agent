"""
MoEngage RCS Template Management Synchronization Service.
Automates template registration directly into MoEngage Settings:
https://dashboard-03.moengage.com/v4/settings-v2/channels/sms-and-rcs/rcs-template-management
Registers Karix approved RCS templates with provider='karix', sender, card title,
body, media URL, and open URL suggestions.

Supports multiple workspaces with credentials resolved per account from encrypted
Auth Sync snapshots and settings, or exact account-specific environment defaults.
There is no cross-account credential fallback.
"""

import base64
import json
import logging
import os
import re
import time
from typing import Any

import requests

from config import _account_prefix, _load_env_file
from cta import resolve_cta_url
from rcs_config import APPAREL_RCS_WORKSPACE_BOTS

logger = logging.getLogger(__name__)

MOENGAGE_API_BASE = "https://dashboard-03.moengage.com"



def get_moengage_config(account: str = "tata") -> dict[str, str]:
    """Resolve only this account's configured workspace and complete session snapshot."""
    from portal_sessions import load_session, load_settings

    _load_env_file()
    acc = account.strip().lower()
    prefix = _account_prefix(acc)
    settings = load_settings(acc, "moengage")
    snapshot = load_session(acc, "moengage")

    def value(suffix: str) -> str:
        key = f"{prefix}_MOENGAGE_{suffix}"
        return settings.get(key, os.environ.get(key, "")).strip()

    base_url = value("BASE_URL").rstrip("/")
    workspace_id = value("WORKSPACE_ID")
    token, cookie, refresh = value("BEARER_TOKEN"), value("COOKIE"), value("REFRESH_TOKEN")
    if snapshot:
        token = snapshot["bearer_token"]
        cookie = snapshot.get("cookie", "")
        refresh = snapshot.get("refresh_token", "")
    return {
        "base_url": base_url, "workspace_id": workspace_id,
        "bearer_token": token, "cookie": cookie, "refresh_token": refresh,
        "sender_id": value("SENDER_ID"), "prefix": prefix,
    }

def _authorized_rcs_workspaces(cfg: dict[str, str]) -> list[dict[str, str]]:
    """Read active destinations owned by the saved anchor's organization."""
    if not re.fullmatch(r"https://dashboard(?:-\d+)?\.moengage\.com", cfg["base_url"]):
        raise ValueError("A configured MoEngage dashboard HTTPS origin is required.")
    if not re.fullmatch(r"[A-Za-z0-9]{24}", cfg["workspace_id"]):
        raise ValueError("Configure the exact Apparel anchor workspace ID.")
    try:
        response = requests.get(
            cfg["base_url"] + "/dash/auth/listApps",
            headers=get_moengage_auth_headers_from_config(cfg),
            timeout=15, allow_redirects=False,
        )
        if not response.ok or 300 <= response.status_code < 400:
            raise ValueError("MoEngage refused the saved session. Reconnect Auth Sync.")
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise ValueError("MoEngage workspace discovery failed. Reconnect Auth Sync.") from exc
    if (not isinstance(data, dict) or data.get("success") is False
            or data.get("status") in ("failed", "failure", "error")
            or str(data.get("code", 200)) != "200"
            or data.get("loggedIn") is False and not (
                str(data.get("code")) == "200" and data.get("status") == "success")):
        raise ValueError("MoEngage rejected the saved session. Reconnect Auth Sync.")
    apps = data.get("data")
    if not isinstance(apps, list) or any(not isinstance(app, dict) for app in apps):
        raise ValueError("MoEngage returned an unrecognized workspace inventory.")
    anchors = [app for app in apps if app.get("id") == cfg["workspace_id"]]
    if (len(anchors) != 1 or anchors[0].get("activated") is not True
            or anchors[0].get("is_test") is not False
            or not isinstance(anchors[0].get("account_id"), str)
            or not anchors[0]["account_id"].strip()):
        raise ValueError("The configured Apparel anchor is not active and authorized.")
    workspaces = []
    for app in apps:
        if (app.get("account_id") != anchors[0]["account_id"]
                or app.get("activated") is not True or app.get("is_test") is not False):
            continue
        if (not isinstance(app.get("id"), str) or not re.fullmatch(r"[A-Za-z0-9]{24}", app["id"])
                or not isinstance(app.get("name"), str) or not app["name"].strip()):
            raise ValueError("MoEngage returned invalid workspace details.")
        workspace = {"id": app["id"], "name": app["name"]}
        if app["id"] in APPAREL_RCS_WORKSPACE_BOTS:
            workspace["bot_id"] = APPAREL_RCS_WORKSPACE_BOTS[app["id"]]
        workspaces.append(workspace)
    if len({app["id"] for app in workspaces}) != len(workspaces):
        raise ValueError("MoEngage returned duplicate workspace identities.")
    return sorted(workspaces, key=lambda app: app["name"].casefold())


def list_moengage_rcs_workspaces(account: str) -> list[dict[str, str]]:
    if account.strip().lower() != "apparel":
        raise ValueError("Workspace selection is available for Apparel RCS sync only.")
    return _authorized_rcs_workspaces(get_moengage_config(account))


def _rcs_workspace_context(account: str, workspace_id: str | None = None):
    apparel = account.strip().lower() == "apparel"
    if apparel and not workspace_id:
        raise ValueError("Select a destination MoEngage workspace before syncing.")
    if not apparel and workspace_id is not None:
        raise ValueError("Workspace selection is available for Apparel RCS sync only.")
    cfg = get_moengage_config(account)
    if apparel:
        if workspace_id not in {app["id"] for app in _authorized_rcs_workspaces(cfg)}:
            raise ValueError("Select an active workspace in the configured Apparel organization.")
        bound = check_moengage_session(
            account, bearer_token=cfg["bearer_token"], refresh_token=cfg["refresh_token"],
            cookie=cfg["cookie"], base_url=cfg["base_url"], workspace_id=workspace_id,
        )
        if bound.get("workspace_id") != workspace_id:
            raise ValueError("MoEngage authorized a different destination workspace.")
        if workspace_id != cfg["workspace_id"]:
            cfg["sender_id"] = ""
        cfg = {**cfg, **bound}
        bot_id = APPAREL_RCS_WORKSPACE_BOTS.get(workspace_id)
        if bot_id:
            cfg = {**cfg, "bot_id": bot_id, "sender_id": bot_id}
    return cfg, get_moengage_auth_headers_from_config(cfg)




def check_moengage_session(
    account: str, *, bearer_token: str, refresh_token: str, cookie: str,
    base_url: str, workspace_id: str, bind_workspace: bool = True,
) -> dict[str, str]:
    """Authorize the configured workspace, then bind the saved bearer to that exact app."""
    if not re.fullmatch(r"https://dashboard(?:-\d+)?\.moengage\.com", base_url):
        raise ValueError("A configured MoEngage dashboard HTTPS origin is required.")
    if not re.fullmatch(r"[A-Za-z0-9]{24}", workspace_id):
        raise ValueError("Configure the MoEngage dashboard workspace's exact 24-character alphanumeric ID.")
    headers = {
        "authorization": f"Bearer {bearer_token}", "refreshtoken": refresh_token,
        "cookie": cookie, "accept": "application/json", "origin": base_url,
    }
    try:
        response = requests.get(
            base_url + "/dash/auth/listApps", headers=headers, timeout=15, allow_redirects=False,
        )
        if not response.ok or 300 <= response.status_code < 400:
            raise ValueError("MoEngage refused the captured session.")
        data = response.json()
        if not isinstance(data, dict) or data.get("success") is False or data.get("status") in ("failed", "failure", "error"):
            raise ValueError("MoEngage rejected the captured session.")
        code = data.get("code")
        if code is not None and str(code) != "200":
            raise ValueError("MoEngage rejected the captured session.")
        if data.get("loggedIn") is False and not (str(code) == "200" and data.get("status") == "success"):
            raise ValueError("MoEngage session is not logged in.")
        apps = data.get("data")
        if not isinstance(apps, list):
            raise ValueError("MoEngage returned an unrecognized workspace inventory.")
        matches = [app for app in apps if isinstance(app, dict) and app.get("id") == workspace_id
                   and app.get("activated") is True and app.get("is_test") is False]
        if len(matches) != 1:
            raise ValueError("The configured workspace is not active and authorized by this MoEngage session.")
        if not bind_workspace:
            return {
                "bearer_token": bearer_token, "refresh_token": refresh_token, "cookie": cookie,
                "base_url": base_url, "workspace_id": workspace_id,
            }
        switched = requests.get(
            base_url + "/dash/auth/changeApp", headers=headers,
            params={"sls_enabled": "true", "app_id": workspace_id},
            timeout=15, allow_redirects=False,
        )
        if not switched.ok or 300 <= switched.status_code < 400:
            raise ValueError("MoEngage refused access to the configured workspace.")
        result = switched.json()
        if not isinstance(result, dict):
            raise ValueError("MoEngage returned an invalid workspace authorization.")
        selected = result.get("data") if isinstance(result, dict) else None
        token = selected.get("bearer") if isinstance(selected, dict) else None
        renewed = selected.get("refresh_token") if isinstance(selected, dict) else None
        if (result.get("code") != 200 or result.get("status") != "success"
                or not isinstance(token, str) or not token.strip()
                or selected.get("app_access_details") != "ALLOWED"):
            raise ValueError("MoEngage did not grant access to the configured workspace.")
        token = re.sub(r"^Bearer\s+", "", token.strip(), flags=re.IGNORECASE)
        if not token or any(ord(character) < 32 or ord(character) == 127 for character in token):
            raise ValueError("MoEngage returned invalid workspace credentials.")
        if renewed is not None and (not isinstance(renewed, str) or not renewed.strip()
                or any(ord(character) < 32 or ord(character) == 127 for character in renewed)):
            raise ValueError("MoEngage returned an invalid workspace refresh token.")
        return {
            "bearer_token": token, "refresh_token": renewed or refresh_token, "cookie": cookie,
            "base_url": base_url, "workspace_id": workspace_id,
        }
    except requests.RequestException as exc:
        raise ValueError("MoEngage session verification failed; reconnect this workspace.") from exc


def decode_moengage_token_expiry(token: str | None) -> dict[str, Any]:
    """Decode MoEngage JWT exp/iat claims into a human-readable expiry summary."""
    clean = (token or "").strip()
    if not clean:
        return {"present": False, "expired": True, "expires_at": None, "remaining_sec": 0}
    if clean.lower().startswith("bearer "):
        clean = clean[7:].strip()

    try:
        payload_b64 = clean.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64))
        exp = int(payload.get("exp", 0))
        now = int(time.time())
        return {
            "present": True,
            "expired": now >= exp,
            "expires_at": exp,
            "iat": int(payload.get("iat", 0)),
            "remaining_sec": max(0, exp - now),
            "remaining_min": round(max(0, exp - now) / 60, 1),
        }
    except Exception:
        # Token not in standard JWT form — treat as present but unknown expiry
        return {"present": True, "expired": False, "expires_at": None, "remaining_sec": None, "remaining_min": None}


def get_moengage_credentials(account: str = "tata") -> dict[str, Any]:
    """Return the current MoEngage credential state for an account including token expiry."""
    cfg = get_moengage_config(account)
    token = cfg["bearer_token"]
    expiry = decode_moengage_token_expiry(token)
    return {
        "account": account,
        "base_url": cfg["base_url"],
        "sender_id": cfg["sender_id"],
        "workspace_id": cfg["workspace_id"],
        "bearer_token": token,
        "cookie": cfg["cookie"],
        "refresh_token": cfg["refresh_token"],
        "has_token": bool(token),
        "has_cookie": bool(cfg["cookie"]),
        "has_refresh_token": bool(cfg["refresh_token"]),
        **expiry,
    }


def test_moengage_connection(
    account: str = "tata",
    token_override: str | None = None,
    cookie_override: str | None = None,
    base_url_override: str | None = None,
    sender_id_override: str | None = None,
) -> dict[str, Any]:
    """Verify MoEngage token validity for an account by querying MoEngage template metadata."""
    clean_token = (token_override or "").strip()
    if clean_token:
        expiry = decode_moengage_token_expiry(clean_token)
        cfg = get_moengage_config(account)
        creds = {
            "account": account,
            "base_url": (base_url_override or cfg["base_url"]).rstrip("/"),
            "sender_id": (sender_id_override or cfg["sender_id"]).strip(),
            "bearer_token": clean_token,
            "cookie": (cookie_override or cfg["cookie"]).strip(),
            "has_token": True,
            "has_cookie": bool(cookie_override or cfg["cookie"]),
            **expiry,
        }
        if expiry.get("expired") is True:
            return {
                "ok": False,
                "error": f"MoEngage Bearer token expired for {account}. Paste a fresh token (Settings -> MoEngage).",
                **creds,
            }
        auth_val = clean_token if clean_token.lower().startswith("bearer ") else f"Bearer {clean_token}"
        headers = {
            "authorization": auth_val,
            "content-type": "application/json",
            "origin": creds["base_url"],
            "page": "whatsapp/create/one-time",
            "accept": "application/json",
            "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0.0.0 Safari/537.36",
        }
        if creds["cookie"]:
            headers["cookie"] = creds["cookie"]
        try:
            url = f"{creds['base_url']}/template_metadata?template_type=whatsapp"
            resp = requests.get(url, headers=headers, timeout=15)
            if not resp.ok:
                raise RuntimeError(f"MoEngage API rejected credentials ({resp.status_code}): {resp.text[:150]}")
            templates = resp.json().get("data", [])
            return {
                "ok": True,
                "template_count": len(templates),
                **creds,
            }
        except Exception as exc:
            return {
                "ok": False,
                "error": str(exc),
                **creds,
            }

    creds = get_moengage_credentials(account)
    if creds.get("expired") is True:
        return {
            "ok": False,
            "error": f"MoEngage Bearer token expired for {account}. Paste a fresh token (Settings -> MoEngage).",
            **creds,
        }
    if not creds.get("has_token"):
        return {
            "ok": False,
            "error": f"Missing MoEngage Bearer token for {account}. Configure it in Settings -> MoEngage.",
            **creds,
        }

    try:
        templates = (list_moengage_rcs_templates(account, creds["workspace_id"])
                     if account.strip().lower() == "apparel" else list_moengage_rcs_templates(account))
        return {
            "ok": True,
            "template_count": len(templates),
            **creds,
        }
    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            **creds,
        }


def get_moengage_auth_headers(account: str = "tata") -> dict[str, str]:
    """Build MoEngage request headers for an account's workspace."""
    return get_moengage_auth_headers_from_config(get_moengage_config(account))


def get_moengage_auth_headers_from_config(cfg: dict[str, str]) -> dict[str, str]:
    """Build headers from request-local credentials without persisting them."""
    token = cfg["bearer_token"]

    if not token:
        raise OSError("Missing MoEngage Bearer token. Reconnect Auth Sync.")

    expiry = decode_moengage_token_expiry(token)
    if expiry.get("expired") is True:
        raise OSError("MoEngage Bearer token has expired. Reconnect Auth Sync.")

    auth_val = token if token.lower().startswith("bearer ") else f"Bearer {token}"
    headers = {
        "authorization": auth_val,
        "content-type": "application/json",
        "origin": cfg["base_url"],
        "page": "settings-v2/channels/sms-and-rcs/rcs-template-management/create",
        "accept": "application/json",
        "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36",
    }
    if cfg["cookie"]:
        headers["cookie"] = cfg["cookie"]
    if cfg["refresh_token"]:
        headers["refreshtoken"] = cfg["refresh_token"]
    return headers


def list_moengage_rcs_templates(
    account: str = "tata", workspace_id: str | None = None, *, _context=None,
) -> list[dict[str, Any]]:
    """Fetch registered templates using the destination's bound session."""
    cfg, headers = _context or _rcs_workspace_context(account, workspace_id)
    url = f"{cfg['base_url']}/template_metadata?template_type=rcs"
    resp = requests.get(url, headers=headers, timeout=20)
    if not resp.ok:
        raise RuntimeError(f"MoEngage template_metadata list failed ({resp.status_code}): {resp.text[:200]}")
    data = resp.json()
    return data.get("data", [])


def _resolve_rcs_sender(
    account: str, cfg: dict[str, str], headers: dict[str, str], sender_id: str | None,
) -> str:
    """Resolve a bot ID, sender name or record ID against this workspace's Karix senders."""
    from rcs_config import get_rcs_bot_id

    if cfg.get("bot_id") and sender_id and sender_id.strip() != cfg["bot_id"]:
        raise ValueError("The source RCS bot does not match the destination workspace.")

    selected = (cfg["sender_id"] or sender_id or get_rcs_bot_id(account)).strip()
    resp = requests.get(f"{cfg['base_url']}/v2/settings/sms?api=1", headers=headers, timeout=20)
    if not resp.ok:
        raise RuntimeError(f"MoEngage RCS sender lookup failed (HTTP {resp.status_code})")
    senders = resp.json().get("rcs_sender_settings", {}).get("karix", {})
    if not isinstance(senders, dict):
        raise ValueError("MoEngage returned invalid Karix RCS sender settings")
    if selected in senders:
        return selected
    matches = [
        record_id for record_id, sender in senders.items()
        if isinstance(sender, dict) and (
            sender.get("sender_id") == selected
            or str(sender.get("sender_name") or "").casefold() == selected.casefold()
        )
    ]
    if len(matches) != 1:
        raise ValueError(
            f"MoEngage RCS sender '{selected}' is missing or ambiguous for '{account}'. "
            "Configure this account's MOENGAGE_SENDER_ID with a sender name or record ID."
        )
    return matches[0]


def _normalize_rcs_placeholders(text: str) -> str:
    """Convert Karix [variables], preserving existing MoEngage tags and Markdown links."""
    return re.sub(
        r"\{\{[\s\S]*?\}\}|\[([^\[\]\r\n]+)\](?!\()",
        lambda match: "{{" + match[1].strip() + "}}" if match[1] is not None else match[0],
        text,
    )


def _moengage_rcs_suggestions(raw_suggestions: list[dict], account: str, default_url: str) -> list[dict]:
    suggestions = []
    for suggestion in raw_suggestions:
        kind = suggestion.get("suggestionType") or suggestion.get("type") or (
            "url_action" if suggestion.get("url") else
            "dialer_action" if suggestion.get("phoneNumber") or suggestion.get("phone_number") else "reply"
        )
        text = (suggestion.get("text") or suggestion.get("postbackData") or suggestion.get("postback_data") or "Explore")[:25]
        action = {
            "type": "REPLY",
            "text": text,
            "postback_data": suggestion.get("postbackData") or suggestion.get("postback_data") or text,
        }
        if kind in ("url_action", "OPEN_URL"):
            url = resolve_cta_url(suggestion.get("url") or default_url, account)
            if not url:
                continue
            action.update(
                type="OPEN_URL",
                url=url,
                application="BROWSER",
                webview_view_mode="",
            )
        elif kind in ("dialer_action", "DIAL_PHONE"):
            action.update(
                type="DIAL_PHONE",
                phone_number=suggestion.get("phoneNumber") or suggestion.get("phone_number") or "+919999999999",
            )
        suggestions.append(action)
    return suggestions


def create_moengage_rcs_template(
    template_name: str,
    template_id: str,
    card_title: str,
    card_description: str,
    media_url: str | None = None,
    cta_text: str = "Explore Now",
    cta_url: str | None = None,
    sender_id: str | None = None,
    account: str = "tata",
    template_type: str = "card",
    carousel_cards: list[dict[str, Any]] | None = None,
    width: str = "MEDIUM",
    height: str = "MEDIUM",
    workspace_id: str | None = None,
    *,
    suggestions: list[dict[str, Any]] | None = None,
    _context=None,
) -> dict[str, Any]:
    """
    Register an RCS template into an account's MoEngage RCS Template Management:
    POST {base_url}/template_metadata
    """
    cfg, headers = _context or _rcs_workspace_context(account, workspace_id)
    clean_name = re.sub(r"[^\w\-.]", "_", template_name.strip()).strip("_")
    # In MoEngage, template ID and template name are always the exact same
    clean_id = clean_name

    resolved_sender = _resolve_rcs_sender(account, cfg, headers, sender_id)

    resolved_cta_url = resolve_cta_url(cta_url or "", account)
    resolved_cta_text = (cta_text or ("Visit Store" if account.lower() == "apparel" else "Explore Now"))[:25]
    default_suggestions = [{
        "type": "OPEN_URL",
        "text": resolved_cta_text,
        "postback_data": resolved_cta_text[:120],
        "url": resolved_cta_url,
        "application": "BROWSER",
        "webview_view_mode": "",
    }] if resolved_cta_url else []
    standalone_suggestions = (
        _moengage_rcs_suggestions(suggestions, account, resolved_cta_url)
        if suggestions is not None else default_suggestions
    )

    clean_media_url = (media_url or "").strip()
    is_carousel = (template_type or "").lower() == "carousel" or bool(carousel_cards and len(carousel_cards) >= 2)
    if cfg.get("bot_id"):
        if is_carousel:
            if not carousel_cards or any(
                not str(card.get("mediaUrl") or card.get("media_url") or "").strip()
                for card in carousel_cards
            ):
                raise ValueError("Original media is required for every mapped workspace carousel card.")
        elif not clean_media_url:
            raise ValueError("Original media is required for this mapped workspace.")
    if not clean_media_url and not cfg.get("bot_id"):
        if account.lower() == "apparel":
            bot_tag = sender_id or "P7hzkqCcW3x96I6T"
            clean_media_url = f"https://rm.virbm.com/{bot_tag}/d11c5b30238a401da9d653e48936045e.jpeg"
        else:
            clean_media_url = "https://rm.virbm.com/Uv9tdd0KNADbq3pX/816429043c23458ab9edc04a903251d8.jpg"

    if is_carousel and carousel_cards:
        cards_payload = []
        for idx, card in enumerate(carousel_cards, 1):
            c_title = (card.get("cardTitle") or card.get("title") or card.get("card_title") or f"{clean_name} {idx}")[:200]
            c_desc = (card.get("cardDescription") or card.get("description") or card.get("card_description") or card.get("body") or "")[:2000]
            c_media = card.get("mediaUrl") or card.get("media_url") or clean_media_url

            raw_suggs = card.get("suggestions", [])
            card_suggs = (
                _moengage_rcs_suggestions(raw_suggs, account, resolved_cta_url)
                if raw_suggs and isinstance(raw_suggs, list) else default_suggestions
            )

            card_obj = {
                "title": c_title,
                "card_title": c_title,
                "cardTitle": c_title,
                "description": c_desc,
                "card_description": c_desc,
                "cardDescription": c_desc,
                "media": {
                    "content_type": "contenttype",
                    "type": "IMAGE",
                    "source": "URL",
                    "media_type": "STATIC",
                    "media_url": c_media,
                },
                "suggestions": card_suggs[:4],
            }
            cards_payload.append(card_obj)

        payload = {
            "template_type": "rcs",
            "name": clean_name,
            "display_name": clean_name,
            "description": "",
            "meta_data": {
                "rcs_template_type": "carousel",
                "template_id": clean_id,
                "sender_ids": [resolved_sender],
                "provider": "karix",
                "is_multi_button": False,
                "data": {
                    "width": width or "MEDIUM",
                    "card_width": width or "MEDIUM",
                    "height": height or "MEDIUM",
                    "media_height": height or "MEDIUM",
                    "cards": cards_payload,
                    "carouselCard": cards_payload,
                },
            },
        }
    else:
        payload = {
            "template_type": "rcs",
            "name": clean_name,
            "display_name": clean_name,
            "description": "",
            "meta_data": {
                "rcs_template_type": "card",
                "template_id": clean_id,
                "sender_ids": [resolved_sender],
                "provider": "karix",
                "is_multi_button": False,
                "data": {
                    "orientation": "VERTICAL",
                    "height": height or "MEDIUM",
                    "title": (card_title or clean_name)[:200],
                    "description": card_description[:2000],
                    "media": {
                        "content_type": "contenttype",
                        "type": "IMAGE",
                        "source": "URL",
                        "media_type": "STATIC",
                        "media_url": clean_media_url,
                    },
                    "suggestions": standalone_suggestions,
                },
            },
        }

    # All entrypoints (single, selected and inventory sync) share this conversion.
    content = payload["meta_data"]["data"]
    for card in content.get("cards", [content]):
        for field in ("title", "card_title", "cardTitle", "description", "card_description", "cardDescription"):
            if field in card:
                card[field] = _normalize_rcs_placeholders(card[field])
        for suggestion in card.get("suggestions", []):
            for field in ("text", "postback_data", "url"):
                if field in suggestion:
                    suggestion[field] = _normalize_rcs_placeholders(suggestion[field])
    url = f"{cfg['base_url']}/template_metadata"

    logger.info("Registering RCS template '%s' (ID: %s) to MoEngage [%s]...", clean_name, clean_id, account)
    resp = requests.post(url, headers=headers, json=payload, timeout=25)

    if not resp.ok:
        logger.error("MoEngage create template failed (%d): %s", resp.status_code, resp.text[:300])
        raise RuntimeError(f"MoEngage template creation HTTP {resp.status_code}: {resp.text[:300]}")

    data = resp.json()
    if not data.get("status"):
        err_reason = data.get("reason") or str(data)
        raise RuntimeError(f"MoEngage template creation rejected: {err_reason}")

    record = data.get("data")
    moe_id = record.get("id") if isinstance(record, dict) else None
    if not isinstance(moe_id, str) or not moe_id.strip():
        raise RuntimeError("MoEngage did not confirm template registration. Check the destination before retrying.")
    logger.info("RCS template '%s' successfully created in MoEngage (ID: %s)", clean_name, moe_id)
    return {
        "ok": True,
        "name": clean_name,
        "template_id": clean_id,
        "moengage_id": moe_id,
        "workspace_id": cfg["workspace_id"],
        "created_at": record.get("created_at"),
    }


def _extract_rcs_media_url(vi_template: dict[str, Any]) -> str | None:
    """Pull the media URL from a Karix viTemplate standalone/carousel card."""
    card = vi_template.get("standaloneCard") or {}
    if not card and vi_template.get("carouselCard"):
        cards = vi_template.get("carouselCard", [])
        card = cards[0] if cards else {}
    if card.get("mediaUrl"):
        return str(card["mediaUrl"])
    if card.get("media_url"):
        return str(card["media_url"])
    if vi_template.get("mediaUrl"):
        return str(vi_template["mediaUrl"])
    if vi_template.get("media_url"):
        return str(vi_template["media_url"])
    return None

def sync_karix_rcs_to_moengage(
    account: str = "tata",
    semantic_dedup: bool = True,
    resolve_attributes: bool = True,
    workspace_id: str | None = None,
    bot_id: str | None = None,
) -> dict[str, Any]:
    """
    Pull already-approved RCS templates from Karix for an account and register
    them in that account's MoEngage workspace.
    Features:
    - Semantic Duplicate Detection: Skips templates already in MoEngage even if name differs slightly.
    - MoEngage Attribute Resolver: Maps positional {{1}}, {{2}} to verified MoEngage personalization tags.
    """
    from rcs_client import fetch_rcs_templates
    from rcs_config import get_rcs_bot_ids

    if bot_id is not None and bot_id not in get_rcs_bot_ids(account):
        raise ValueError("RCS inventory bot ID does not match the selected account")

    context = _rcs_workspace_context(account, workspace_id) if account.strip().lower() == "apparel" or workspace_id is not None else None
    destination = context[0]["workspace_id"] if context else get_moengage_config(account)["workspace_id"]
    mapped_bot = context[0].get("bot_id") if context else None
    if bot_id and mapped_bot and bot_id != mapped_bot:
        raise ValueError("Source RCS bot does not match the destination workspace.")
    source_bot = bot_id or mapped_bot

    try:
        karix_templates = (fetch_rcs_templates(client=account, bot_id=source_bot)
                           if source_bot else fetch_rcs_templates(client=account))
    except Exception as exc:
        return {
            "ok": False,
            "error": f"Could not read Karix RCS templates for '{account}': {exc}",
            "account": account,
            "workspace_id": destination,
        }

    if not karix_templates:
        return {
            "ok": False,
            "error": f"No RCS templates found in Karix for account '{account}'. Check RCS bot ID / auth token.",
            "account": account,
            "workspace_id": destination,
        }

    existing = (list_moengage_rcs_templates(account, _context=context)
                if context else list_moengage_rcs_templates(account))
    existing_names = {str(t.get("name", "")).strip().lower() for t in existing}
    existing_ids = {str(t.get("meta_data", {}).get("template_id", "")).strip().lower() for t in existing}

    created: list[dict[str, Any]] = []
    skipped: list[str] = []
    errors: list[dict[str, Any]] = []

    for lt in karix_templates:
        vi = lt.get("viTemplate", {})
        name = str(vi.get("name") or lt.get("templateId", "")).strip()
        template_id = str(lt.get("templateId", "")).strip()
        status = str(lt.get("status", "")).upper()
        if source_bot and any(
            source.get(key) is not None and source[key] != source_bot
            for source in (lt, vi) for key in ("botId", "bot_id", "senderId", "sender_id")
        ):
            errors.append({"template_name": name, "error": "Source RCS bot does not match the destination workspace."})
            continue

        # Only sync approved/active templates
        if status in ("REJECTED", "FAILED", "INACTIVE", "REVOKED"):
            skipped.append(f"{name} ({status})")
            continue

        # 1. Skip if exact name/ID already present in MoEngage
        if name.lower() in existing_names or (template_id and template_id.lower() in existing_ids):
            skipped.append(name)
            continue

        carousel_cards = vi.get("carouselCard", [])
        is_carousel = vi.get("type") == "carousel" or (bool(carousel_cards) and len(carousel_cards) >= 2)

        card = vi.get("standaloneCard") or {}
        if not card and carousel_cards:
            card = carousel_cards[0]

        card_title = card.get("cardTitle") or vi.get("textMessage", "")[:100] or name
        card_description = card.get("cardDescription") or vi.get("textMessage", "") or ""
        media_url = _extract_rcs_media_url(vi)
        # 2. Semantic Duplicate Detection via TypeSafe Noul
        if semantic_dedup and existing:
            try:
                from moengage_resolver import find_semantic_duplicate

                dup_res = find_semantic_duplicate(
                    candidate_name=name,
                    candidate_body=card_description,
                    existing_templates=existing,
                    threshold=0.85,
                    allow_ai=True,
                )
                if dup_res.is_duplicate:
                    logger.info(
                        "Skipping RCS template '%s' - semantic duplicate of MoEngage template '%s' (prob: %.2f)",
                        name,
                        dup_res.matched_template_name,
                        dup_res.probability,
                    )
                    skipped.append(f"{name} (Duplicate of '{dup_res.matched_template_name}')")
                    continue
            except Exception as ex:
                logger.debug("Semantic duplicate check bypassed: %s", ex)

        # 3. MoEngage Attribute Personalization Tag Resolver via TypeSafe Choice
        if resolve_attributes:
            if is_carousel and carousel_cards:
                for c in carousel_cards:
                    c_desc = c.get("cardDescription", "")
                    if re.search(r"\{\{\d+\}\}", c_desc) or re.search(r"\[\d+\]", c_desc):
                        try:
                            from moengage_resolver import resolve_moengage_attributes

                            trans = resolve_moengage_attributes(c_desc, allow_ai=True)
                            c["cardDescription"] = trans.translated_text
                        except Exception as ex:
                            logger.debug("MoEngage attribute resolution bypassed: %s", ex)
            elif re.search(r"\{\{\d+\}\}|\[\d+\]", card_description):
                try:
                    from moengage_resolver import resolve_moengage_attributes

                    trans = resolve_moengage_attributes(card_description, allow_ai=True)
                    card_description = trans.translated_text
                except Exception as ex:
                    logger.debug("MoEngage attribute resolution bypassed: %s", ex)

        # CTA from first suggestion if present
        suggestions = card.get("suggestions", []) or vi.get("suggestions", []) or []
        first_sugg = suggestions[0] if (suggestions and isinstance(suggestions, list)) else {}
        cta_text = str(
            first_sugg.get("text")
            or first_sugg.get("postbackData")
            or first_sugg.get("postback_data")
            or ("Visit Store" if account.lower() == "apparel" else "Explore Now")
        )
        cta_url = str(first_sugg.get("url") or "")

        try:
            res = create_moengage_rcs_template(
                template_name=name,
                template_id=name,
                card_title=card_title,
                card_description=card_description,
                media_url=media_url,
                cta_text=cta_text,
                cta_url=cta_url,
                account=account,
                sender_id=source_bot or lt.get("botId") or vi.get("botId"),
                template_type="carousel" if is_carousel else "card",
                carousel_cards=carousel_cards if is_carousel else None,
                width=vi.get("width") or "MEDIUM",
                height=vi.get("height") or "MEDIUM",
                suggestions=suggestions if not is_carousel else None,
                **({"_context": context} if context else {}),
            )
            created.append({
                    "template_name": name,
                    "template_id": template_id,
                    "moengage_id": res.get("moengage_id"),
                    "workspace_id": destination,
                    "resolved_description": card_description,
                }
            )
        except Exception as exc:
            logger.warning("Failed to sync RCS template %s to MoEngage: %s", name, exc)
            errors.append({"template_name": name, "error": str(exc)})

    return {
        "ok": True,
        "account": account,
        "workspace_id": destination,
        "karix_total": len(karix_templates),
        "created": created,
        "created_count": len(created),
        "skipped": skipped,
        "skipped_count": len(skipped),
        "errors": errors,
        "error_count": len(errors),
    }
