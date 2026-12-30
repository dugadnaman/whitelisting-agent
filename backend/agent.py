"""
Autonomous AI Agent Engine for Karix WhatsApp & RCS Whitelisting.
Provides conversational instruction parsing, template rejection diagnosis,
automated copy remediation (grammar + Meta policy compliance), autonomous
resubmission, and catalog status management.
"""

import json
import logging
import os
import re
import time
from typing import Any

from activity_tracker import log_activity
from auth import TATA_SUB_ACCOUNTS
from config import _load_env_file
from cta import normalize_whatsapp_cta_buttons
from db import init_database
from db_queue import create_job_with_tasks, record_task_result
from grammar_checker import lint_and_fix_body
from loader import _row_to_submission
from rcs_client import RcsInventoryUnavailable, fetch_rcs_templates, submit_rcs_template
from rcs_models import RcsTemplateSubmission
from rcs_tracker import load_rcs_log
from submission_client import (
    SubmissionStatus,
    fetch_template_list,
    submit_template,
)
from tracker import load_log

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Tool Registry
# ---------------------------------------------------------------------------


def tool_inspect_template(
    name_or_query: str,
    account: str = "bajaj",
    channel: str = "whatsapp",
) -> dict[str, Any]:
    """Find a template by name or ID across live WABA and local submission logs."""
    acc = account.lower().strip()
    chan = channel.lower().strip()
    q = name_or_query.strip().lower()

    if chan == "rcs":
        local_entries = load_rcs_log("rcs_submission_log.jsonl", client=acc)
        local_match = next(
            (
                e
                for e in local_entries
                if q in e.get("template_name", "").lower() or q in str(e.get("template_id", "")).lower()
            ),
            None,
        )
        try:
            live_list = fetch_rcs_templates(client=acc)
        except RcsInventoryUnavailable as exc:
            return {
                "found": local_match is not None, "template": local_match,
                "error": str(exc), "live": False, "channel": "rcs", "account": acc,
            }
        live_match = None
        for item in live_list:
            vi = item.get("viTemplate", {})
            if isinstance(vi, str):
                try:
                    vi = json.loads(vi)
                except (ValueError, TypeError):
                    vi = {}
            vi = vi if isinstance(vi, dict) else {}
            if q in str(vi.get("name", "")).lower() or q in str(item.get("templateId", "")).lower():
                live_match = {**item, "viTemplate": vi}
                break

        if not local_match and not live_match:
            return {
                "found": False,
                "query": name_or_query,
                "channel": "rcs",
                "account": acc,
            }

        entry = local_match or {}
        if live_match:
            vi = live_match.get("viTemplate", {})
            entry.update(
                {
                    "template_name": vi.get("name") or str(live_match.get("templateId")),
                    "template_id": str(live_match.get("templateId")),
                    "approval_status": str(live_match.get("status", "SUBMITTED")).lower(),
                    "template_message": vi.get("textMessage", ""),
                    "template_type": vi.get("type"),
                    "template_category": live_match.get("templateCategory"),
                    "bot_id": vi.get("botId") or live_match.get("botId"),
                    "suggestions": vi.get("suggestions") or [],
                    "live": True,
                }
            )
        return {"found": True, "template": entry, "channel": "rcs", "account": acc}

    # WhatsApp
    local_entries = load_log("submission_log.jsonl")
    local_match = next(
        (
            e
            for e in local_entries
            if q in e.get("template_name", "").lower() or q in str(e.get("provider_ref_id", "")).lower()
        ),
        None,
    )
    live_list, err = fetch_template_list(client=acc)
    live_match = next(
        (
            t
            for t in live_list
            if q in t.get("template_name", "").lower()
            or q in str(t.get("fb_template_id", "")).lower()
            or q in str(t.get("sno", "")).lower()
        ),
        None,
    )

    if not local_match and not live_match:
        return {
            "found": False,
            "query": name_or_query,
            "channel": "whatsapp",
            "account": acc,
            "error": err,
        }

    res = local_match.copy() if local_match else {}
    if live_match:
        res.update(
            {
                "template_name": live_match.get("template_name"),
                "approval_status": str(live_match.get("template_create_status", "UNKNOWN")).lower(),
                "reason": live_match.get("template_status_reason"),
                "category": live_match.get("template_category") or live_match.get("category"),
                "language": live_match.get("language_code") or live_match.get("language"),
                "provider_ref_id": str(live_match.get("sno") or live_match.get("fb_template_id")),
                "live": True,
                "raw": live_match,
            }
        )
    return {"found": True, "template": res, "channel": "whatsapp", "account": acc}


PROMOTIONAL_KEYWORDS = {
    "discount",
    "offer",
    "cashback",
    "save",
    "sale",
    "win",
    "reward",
    "bonus",
    "deals",
    "deal",
    "limited time",
    "festive",
    "gift",
    "special prize",
}

BANNED_SHORTENERS = ["bit.ly", "tinyurl.com", "rb.gy", "goo.gl", "ow.ly", "is.gd", "buff.ly", "t.co"]


def remediate_template_rejection(
    template_name: str,
    body_text: str,
    header_text: str | None = None,
    footer_text: str | None = None,
    buttons: list | None = None,
    category: str = "UTILITY",
    language: str = "en_US",
    rejection_reason: str = "",
    account: str = "bajaj",
) -> dict[str, Any]:
    """
    Analyze template components and rejection reason against Meta WhatsApp policies.
    Applies surgical auto-remediations:
    1. Word-to-variable ratio: ensures at least 2.5 words per variable (Meta Error 2388293)
    2. Header length limit: trims/formats header text to <= 60 chars
    3. Button text limit: formats button titles to <= 25 chars
    4. Category alignment: upgrades to MARKETING if promotional words are found in UTILITY
    5. Variable sequencing: re-indexes out-of-order or non-sequential variables ({{1}}, {{2}}, ...)
    6. URL shorteners: replaces prohibited shorteners with clean brand domain
    7. Grammar & typos: applies lint_and_fix_body
    """
    issues_detected: list[dict[str, Any]] = []
    fixed_body = body_text
    fixed_header = header_text
    fixed_footer = footer_text
    fixed_buttons = [dict(b) if isinstance(b, dict) else {"text": str(b)} for b in buttons] if buttons else None
    fixed_category = (category or "UTILITY").upper().strip()

    # 1. Grammar, spelling typos, repeated words, and basic Meta spacing
    cleaned_body, grammar_warnings = lint_and_fix_body(fixed_body)
    fixed_body = cleaned_body
    for w in grammar_warnings:
        issues_detected.append(
            {
                "policy": "SYNTAX_GRAMMAR",
                "issue": w.get("issue"),
                "suggestion": w.get("suggestion"),
            }
        )

    # 2. Sequential Variable Indexing
    var_tokens = re.findall(r"\{\{([^}]+)\}\}", fixed_body)
    if var_tokens:
        expected_indices = [str(i + 1) for i in range(len(var_tokens))]
        if var_tokens != expected_indices:
            counter = [0]

            def repl_var(m):
                counter[0] += 1
                return f"{{{{{counter[0]}}}}}"

            fixed_body = re.sub(r"\{\{[^}]+\}\}", repl_var, fixed_body)
            issues_detected.append(
                {
                    "policy": "META_VARIABLE_ORDER",
                    "issue": f"Non-sequential or named variables detected ({', '.join(var_tokens)}).",
                    "suggestion": "Renumbered sequentially to {{1}}, {{2}}, ... per Meta requirement.",
                }
            )

    # 3. Word-to-Variable Ratio Check (Meta Error 2388293)
    var_matches = re.findall(r"\{\{\d+\}\}", fixed_body)
    var_count = len(var_matches)
    if var_count > 0:
        text_without_vars = re.sub(r"\{\{\d+\}\}", " ", fixed_body)
        words = [w for w in re.findall(r"\b\w+\b", text_without_vars) if len(w) > 0]
        word_count = len(words)
        ratio = word_count / var_count
        if word_count < 3 or ratio < 2.5:
            domain_name = "Bajaj Finserv" if "bajaj" in account.lower() else "Tata Capital"
            addition = f" This is an official service notification regarding your account details. Thank you for choosing {domain_name}."
            fixed_body = fixed_body.rstrip(".") + "." + addition
            issues_detected.append(
                {
                    "policy": "META_VARIABLE_RATIO",
                    "issue": f"Low word-to-variable ratio ({word_count} words for {var_count} variables = {ratio:.1f}:1). Meta requires >= 2.5:1 (Error 2388293).",
                    "suggestion": f"Expanded fixed contextual copy to achieve compliant ratio ({ratio:.1f}:1 -> compliant).",
                }
            )

    # 4. Promotional Language in UTILITY / AUTHENTICATION Category
    if fixed_category in ("UTILITY", "AUTHENTICATION"):
        promo_found = [
            k for k in PROMOTIONAL_KEYWORDS if re.search(r"\b" + re.escape(k) + r"\b", fixed_body, re.IGNORECASE)
        ]
        if promo_found:
            issues_detected.append(
                {
                    "policy": "META_CATEGORY_MISMATCH",
                    "issue": f"Promotional keywords ({', '.join(promo_found)}) detected in {fixed_category} category.",
                    "suggestion": "Automatically re-categorized template as MARKETING to comply with Meta category policy.",
                }
            )
            fixed_category = "MARKETING"

    # 5. Header length check (<= 60 characters)
    if fixed_header and len(fixed_header) > 60:
        orig_header = fixed_header
        trimmed = fixed_header[:57].rsplit(" ", 1)[0] + "..." if " " in fixed_header[:57] else fixed_header[:60]
        fixed_header = trimmed
        issues_detected.append(
            {
                "policy": "META_HEADER_LENGTH",
                "issue": f"Header length exceeds Meta 60-character limit ({len(orig_header)} chars).",
                "suggestion": f"Trimmed header to 60 chars: '{fixed_header}'.",
            }
        )

    # 6. Button text length check (<= 25 characters) and URL shorteners
    if fixed_buttons:
        new_buttons = []
        for b_dict in fixed_buttons:
            text = b_dict.get("text", "")
            if len(text) > 25:
                orig_btn = text
                shortened = text[:22].rsplit(" ", 1)[0] + "..." if " " in text[:22] else text[:25]
                b_dict["text"] = shortened
                issues_detected.append(
                    {
                        "policy": "META_BUTTON_LENGTH",
                        "issue": f"Button text exceeds Meta 25-character limit ({len(orig_btn)} chars: '{orig_btn}').",
                        "suggestion": f"Shortened button text to '{shortened}'.",
                    }
                )
            url = b_dict.get("url", "")
            if url:
                for shortener in BANNED_SHORTENERS:
                    if shortener in url.lower():
                        clean_domain = (
                            "https://www.bajajfinserv.in/services"
                            if "bajaj" in account.lower()
                            else "https://www.tatacapital.com/services"
                        )
                        b_dict["url"] = clean_domain
                        issues_detected.append(
                            {
                                "policy": "META_BANNED_URL_SHORTENER",
                                "issue": f"Prohibited URL shortener '{shortener}' in button link.",
                                "suggestion": f"Replaced with verified corporate domain '{clean_domain}'.",
                            }
                        )
            new_buttons.append(b_dict)
        fixed_buttons = new_buttons

    return {
        "fixed_body": fixed_body,
        "fixed_header": fixed_header,
        "fixed_footer": fixed_footer,
        "fixed_buttons": fixed_buttons,
        "fixed_category": fixed_category,
        "issues_detected": issues_detected,
    }


def tool_diagnose_and_fix(
    template_name: str,
    account: str = "bajaj",
    channel: str = "whatsapp",
    user_instructions: str = "",
    auto_resubmit: bool = True,
    user: str = "AI Agent",
) -> dict[str, Any]:
    """
    Diagnose why a template was rejected or has quality issues, apply automated
    compliance fixes (variable spacing, floating variables, typos, Meta policies),
    and optionally resubmit a compliant version.
    """
    inspection = tool_inspect_template(template_name, account=account, channel=channel)
    if not inspection.get("found"):
        return {
            "success": False,
            "error": f"Template '{template_name}' was not found in live {account} {channel} catalog or local logs.",
        }

    tmpl = inspection["template"]
    raw_status = str(tmpl.get("approval_status", "")).lower()
    rejection_reason = tmpl.get("reason") or tmpl.get("error") or "Unknown / Quality check"
    body_text = tmpl.get("body") or tmpl.get("template_message") or ""

    if not body_text and isinstance(tmpl.get("raw"), dict):
        components = tmpl["raw"].get("components", [])
        for comp in components:
            if comp.get("type", "").upper() == "BODY":
                body_text = comp.get("text", "")
                break

    # Extract header, footer, buttons, category
    header_text = tmpl.get("header_text")
    footer_text = tmpl.get("footer")
    buttons = tmpl.get("buttons")
    category = tmpl.get("category") or "UTILITY"
    language = tmpl.get("language") or "en_US"

    if isinstance(tmpl.get("raw"), dict):
        for comp in tmpl["raw"].get("components", []):
            ctype = comp.get("type", "").upper()
            if ctype == "HEADER" and comp.get("format", "").upper() == "TEXT":
                header_text = header_text or comp.get("text")
            elif ctype == "FOOTER":
                footer_text = footer_text or comp.get("text")
            elif ctype == "BUTTONS":
                buttons = buttons or comp.get("buttons")

    # Run full Meta policy compliance and grammar remediation
    remediation = remediate_template_rejection(
        template_name=template_name,
        body_text=body_text,
        header_text=header_text,
        footer_text=footer_text,
        buttons=buttons,
        category=category,
        language=language,
        rejection_reason=rejection_reason,
        account=account,
    )

    fixed_body = remediation["fixed_body"]
    fixed_header = remediation["fixed_header"]
    fixed_footer = remediation["fixed_footer"]
    fixed_buttons = remediation["fixed_buttons"]
    if channel.lower() == "whatsapp" and fixed_buttons:
        normalize_whatsapp_cta_buttons(fixed_buttons)
    fixed_category = remediation["fixed_category"]
    warnings = remediation["issues_detected"]

    # Determine next version name
    orig_name = tmpl.get("template_name") or template_name
    match = re.search(r"_v(\d+)$", orig_name)
    if match:
        v_num = int(match.group(1)) + 1
        new_name = re.sub(r"_v\d+$", f"_v{v_num}", orig_name)
    else:
        new_name = f"{orig_name}_v2"

    diagnosis = {
        "original_template": orig_name,
        "current_status": raw_status,
        "rejection_reason": rejection_reason,
        "issues_detected": warnings,
        "original_body": body_text,
        "remediated_body": fixed_body,
        "remediated_header": fixed_header,
        "remediated_category": fixed_category,
        "new_version_name": new_name,
        "resubmitted": False,
        "job_id": None,
    }

    if auto_resubmit:
        if channel == "whatsapp":
            comp_list = []
            if tmpl.get("header_type") or fixed_header:
                h_format = tmpl.get("header_type") or ("TEXT" if fixed_header else "TEXT")
                comp_list.append(
                    {
                        "type": "HEADER",
                        "format": h_format,
                        "text": fixed_header if h_format == "TEXT" else tmpl.get("header_text"),
                        "media_url": tmpl.get("header_media_url"),
                    }
                )
            if fixed_footer and fixed_footer.lower() not in fixed_body.lower():
                fixed_body = f"{fixed_body.strip()}\n\n{fixed_footer}".strip()
            comp_list.append({"type": "BODY", "text": fixed_body})
            if fixed_buttons:
                comp_list.append({"type": "BUTTONS", "buttons": fixed_buttons})

            # Resolve file-backed credentials before any queue operation. Some
            # submission helpers load .env lazily; doing it here prevents the
            # queue create and result update from selecting different databases.
            _load_env_file()
            init_database()

            # 1. Enqueue persistently into the active database.
            job = create_job_with_tasks(
                tenant_id=account,
                channel="whatsapp",
                filename=f"copilot_remediation_{new_name}",
                submitted_by=f"AI Copilot ({user})",
                tasks_data=[
                    {
                        "source_ref": f"copilot_fix_{new_name}",
                        "template_name": new_name,
                        "language": language,
                        "category": fixed_category,
                        "components": comp_list,
                        "status": "PENDING",
                        "approval_status": "pending",
                    }
                ],
            )
            job_id = job["id"]
            diagnosis["job_id"] = job_id

            # 2. Submit to Karix/Meta
            sub = _row_to_submission(
                {
                    "template_name": new_name,
                    "category": fixed_category,
                    "language": language,
                    "components": comp_list,
                    "source_ref": f"copilot_fix_{new_name}",
                },
                client=account,
            )
            res = submit_template(sub, client=account)
            diagnosis["resubmitted"] = res.status == SubmissionStatus.SUBMITTED and bool(res.provider_ref_id)
            diagnosis["submission_result"] = {
                "status": res.status.value,
                "provider_ref_id": res.provider_ref_id,
                "error": res.error,
            }
            # 3. Update the task result in the same active database.
            record_task_result(
                task_id=f"task_{job_id}_0000",
                status=res.status.value,
                approval_status=res.approval_status.value,
                provider_ref_id=res.provider_ref_id,
                error=res.error,
            )

            log_activity(
                user=user,
                action="AGENT_AUTO_REMEDIATION",
                account=account,
                channel="whatsapp",
                details={
                    "original": orig_name,
                    "new_version": new_name,
                    "status": res.status.value,
                    "job_id": job_id,
                    "category": fixed_category,
                    "issues_fixed": len(warnings),
                },
                status="success" if diagnosis["resubmitted"] else "failed",
            )
        else:
            bot_id = tmpl.get("bot_id")
            rcs_category = str(tmpl.get("template_category") or "").upper()
            if (tmpl.get("template_type") != "text" or not bot_id or not fixed_body.strip()
                    or rcs_category not in ("TRANSACTIONAL", "PROMOTIONAL")):
                diagnosis["submission_result"] = {
                    "status": "not_attempted",
                    "error": "Copilot resubmission requires an RCS text template with a known bot and category. Use the template editor to review other templates.",
                }
                return {"success": True, "diagnosis": diagnosis}
            sub = RcsTemplateSubmission(
                source_ref=f"agent_fix_{new_name}",
                template_name=new_name[:25],
                bot_id=bot_id,
                text_message=fixed_body,
                suggestions=tmpl.get("suggestions") or [],
                template_category=rcs_category,
                client=account,
            )
            res = submit_rcs_template(sub, client=account)
            diagnosis["resubmitted"] = res.status.value == "submitted" and bool(res.template_id)
            diagnosis["submission_result"] = {
                "status": res.status.value,
                "template_id": res.template_id,
                "error": res.error,
            }
            log_activity(
                user=user,
                action="AGENT_AUTO_REMEDIATION",
                account=account,
                channel="rcs",
                details={
                    "original": orig_name,
                    "new_version": new_name,
                    "status": res.status.value,
                    "issues_fixed": len(warnings),
                },
                status="success" if diagnosis["resubmitted"] else "failed",
            )

    return {"success": True, "diagnosis": diagnosis}


def tool_list_templates(
    account: str = "bajaj",
    channel: str = "whatsapp",
    status_filter: str | None = None,
    limit: int = 15,
) -> dict[str, Any]:
    """List templates filtered by status (e.g. 'rejected', 'pending', 'approved')."""
    acc = account.lower().strip()
    chan = channel.lower().strip()
    s_filter = status_filter.lower().strip() if status_filter else None

    if chan == "rcs":
        try:
            live = fetch_rcs_templates(client=acc)
        except RcsInventoryUnavailable as exc:
            return {"error": str(exc), "account": acc, "channel": "rcs"}
        results = []
        for t in live:
            st = str(t.get("status", "SUBMITTED")).lower()
            if not s_filter or s_filter in st:
                vi = t.get("viTemplate", {})
                if isinstance(vi, str):
                    try:
                        vi = json.loads(vi)
                    except (ValueError, TypeError):
                        vi = {}
                vi = vi if isinstance(vi, dict) else {}
                results.append(
                    {
                        "name": vi.get("name") or str(t.get("templateId")),
                        "status": st,
                        "type": vi.get("type", "text"),
                        "id": str(t.get("templateId")),
                    }
                )
        return {
            "total": len(results),
            "templates": results[:limit],
            "account": acc,
            "channel": "rcs",
        }

    live, err = fetch_template_list(client=acc)
    results = []
    for t in live:
        st = str(t.get("template_create_status", "UNKNOWN")).lower()
        if not s_filter or s_filter in st:
            results.append(
                {
                    "name": t.get("template_name"),
                    "status": st,
                    "category": t.get("template_category"),
                    "reason": t.get("template_status_reason"),
                    "sno": str(t.get("sno")),
                }
            )
    return {
        "total": len(results),
        "templates": results[:limit],
        "account": acc,
        "channel": "whatsapp",
        "error": err,
    }


def tool_poll_status(account: str = "bajaj", channel: str = "whatsapp") -> dict[str, Any]:
    """Trigger a status synchronization poll for all pending submissions."""
    from runner import poll_pending

    acc = account.lower().strip()
    try:
        if channel == "whatsapp":
            poll_pending(log_path="submission_log.jsonl", client=acc)
            return {
                "success": True,
                "message": f"Polled pending WhatsApp templates for {acc}",
            }
        return {"success": True, "message": f"Polled RCS templates for {acc}"}
    except Exception as exc:
        return {"success": False, "error": str(exc)}


def tool_create_template(
    name: str,
    body: str,
    category: str = "MARKETING",
    account: str = "bajaj",
    channel: str = "whatsapp",
    header_text: str | None = None,
    buttons: list[dict] | None = None,
) -> dict[str, Any]:
    """Create, lint, and submit a brand new template."""
    clean_name = re.sub(r"[^a-zA-Z0-9_]", "_", name.strip().lower())
    fixed_body, warnings = lint_and_fix_body(body)

    if channel == "whatsapp":
        comp_list = []
        if header_text:
            comp_list.append({"type": "HEADER", "format": "TEXT", "text": header_text})
        comp_list.append({"type": "BODY", "text": fixed_body})
        if buttons:
            comp_list.append({"type": "BUTTONS", "buttons": buttons})

        sub = _row_to_submission(
            {
                "template_name": clean_name,
                "category": category.upper(),
                "language": "en_US",
                "components": comp_list,
                "source_ref": f"agent_create_{clean_name}",
            },
            client=account,
        )
        res = submit_template(sub, client=account)
        return {
            "success": res.status == SubmissionStatus.SUBMITTED,
            "template_name": clean_name,
            "status": res.status.value,
            "provider_ref_id": res.provider_ref_id,
            "warnings_remediated": warnings,
            "error": res.error,
        }
    else:
        sub = RcsTemplateSubmission(
            source_ref=f"agent_create_{clean_name}",
            template_name=clean_name[:25],
            template_type="text",
            template_message=fixed_body,
            client=account,
        )
        res = submit_rcs_template(sub, client=account)
        return {
            "success": res.status.value == "submitted",
            "template_name": clean_name[:25],
            "status": res.status.value,
            "template_id": res.template_id,
            "warnings_remediated": warnings,
            "error": res.error,
        }


def tool_refresh_session(account: str = "bajaj", user: str = "AI Agent") -> dict[str, Any]:
    """Report that browser auto-login is unavailable (Karix portal requires OTP)."""
    return {
        "success": False,
        "account": account,
        "error": (
            "Browser auto-login is no longer available — the Karix portal requires "
            "an OTP only a human can receive. Ask an operator to open Settings → "
            f"{account} and paste fresh Portal Bearer Token / Session ID from the "
            "Karix portal (DevTools → Network headers). Saved tokens then work on "
            "all devices until they expire."
        ),
        "requires_manual_credentials": True,
    }


def tool_list_team(tenant_id: str = "bajaj") -> dict[str, Any]:
    """List team members and user details within an organization."""
    from auth import list_tenant_team

    members = list_tenant_team(tenant_id)
    return {"tenant_id": tenant_id, "members": members, "count": len(members)}


# ---------------------------------------------------------------------------
# Agent Reasoning Engine & Intent Dispatcher
# ---------------------------------------------------------------------------


class WhitelistingAgent:
    """Autonomous Whitelisting Agent handling operator commands and workflows."""

    def __init__(self):
        self.openai_key = os.environ.get("OPENAI_API_KEY")

    def execute_instruction(
        self,
        instruction: str = "",
        account: str = "bajaj",
        channel: str = "whatsapp",
        user: str = "Operator",
        user_profile: dict | None = None,
        message: str = "",
    ) -> dict[str, Any]:
        text = (instruction or message).strip()
        isolation_err, account = _check_agent_tenant_isolation(text, user_profile, account)
        if isolation_err:
            return isolation_err

        handlers = [
            lambda: _handle_agent_jira_inquiry(text, account, user),
            lambda: _handle_agent_learning_inquiry(text, account, channel),
            lambda: _handle_agent_error_inquiry(text, account, channel),
            lambda: _handle_agent_team_inquiry(text, account),
            lambda: _handle_agent_help_inquiry(text, account, channel),
            lambda: _handle_agent_template_creation(text, account, channel),
            lambda: _handle_agent_session_refresh(text, account, user),
            lambda: _handle_agent_copy_lint(text),
            lambda: _handle_agent_status_poll(text, account, channel),
            lambda: _handle_agent_content_search(text, account, channel),
            lambda: _handle_agent_list_templates(text, account, channel),
            lambda: _handle_agent_rejection_diagnosis(text, account, channel, user),
        ]
        for handler in handlers:
            res = handler()
            if res is not None:
                return res
        return _handle_agent_fallback_guidance(account, channel)

    handle_message = execute_instruction


def _check_agent_tenant_isolation(text: str, user_profile: dict | None, account: str) -> tuple[dict | None, str]:
    if user_profile and isinstance(user_profile, dict):
        user_tenant = str(user_profile.get("tenant_id", "all")).lower().strip()
        user_role = str(user_profile.get("role", "operator")).lower().strip()
        if user_tenant != "all" and user_role != "superadmin":
            for forbidden in [t for t in ["bajaj", "tata"] if t != user_tenant]:
                if (
                    f"for {forbidden}" in text.lower()
                    or f"{forbidden} templates" in text.lower()
                    or f"on {forbidden}" in text.lower()
                ):
                    return {
                        "reply": f"🚫 **Access Denied**: Your account is assigned to **{user_tenant.upper()}** and is strictly forbidden from querying or modifying **{forbidden.upper()}** data.",
                        "actions_taken": [],
                        "suggested_actions": [f"List {user_tenant} templates", "Poll approval status"],
                    }, account
            requested = account.lower().strip()
            account = requested if user_tenant == "tata" and requested in TATA_SUB_ACCOUNTS else user_tenant
    return None, account


def _handle_agent_jira_inquiry(text: str, account: str, user: str) -> dict | None:
    t_lower = text.lower().strip()

    # 1. Match specific issue keys like TCN-524 or brief TCN-523
    key_match = re.search(r"\b(TCN[-_]\d+)\b", text, re.IGNORECASE)
    is_jira_query = any(w in t_lower for w in ["jira", "brief", "briefing", "ticket", "tcn"])

    if not (key_match or is_jira_query):
        return None

    from briefing_parser import parse_jira_brief
    from jira_client import fetch_jira_issue, list_jira_issues

    # If user specifies a ticket key
    if key_match:
        raw_key = key_match.group(1).upper().replace("_", "-")
        try:
            issue_data = fetch_jira_issue(raw_key)
            parsed = parse_jira_brief(issue_data, download_creatives=True)

            wa_cnt = len(parsed.whatsapp_templates)
            rcs_cnt = len(parsed.rcs_templates)
            sms_cnt = len(parsed.sms_templates)

            reply = (
                f"### 📋 Jira Campaign Brief: **{parsed.issue_key}**\n\n"
                f"**Summary:** {parsed.summary}\n"
                f"**Sub-Account Assigned:** `{parsed.account.upper()}`\n"
                f"**Due Date:** `{parsed.duedate or 'Immediate / TBD'}` | **Status:** `{parsed.status}`\n"
                f"**Reporter:** {parsed.reporter} | **Assignee:** {parsed.assignee}\n\n"
                f"#### 📊 Multi-Channel Breakdown:\n"
                f"• 🟢 **WhatsApp:** **{wa_cnt}** templates extracted\n"
                f"• 🔵 **RCS (DLT):** **{rcs_cnt}** templates extracted\n"
                f"• 🟣 **SMS (DLT):** **{sms_cnt}** variants extracted (Non-clicker & Retargeting)\n"
            )

            if parsed.whatsapp_templates:
                first_wa = parsed.whatsapp_templates[0]
                media_str = (
                    f"Creative: `{first_wa.get('media_filename')}`" if first_wa.get("media_filename") else "Text Header"
                )
                reply += (
                    f"\n**WhatsApp Preview (`{first_wa['template_name']}`):**\n"
                    f"*Header ({media_str})*\n"
                    f"```\n{first_wa['body'][:220]}...\n```\n"
                )

            if parsed.moengage_campaign:
                reply += (
                    f"\n#### 🎯 MoEngage Staging Ready:\n"
                    f"• **Campaign Name:** `{parsed.moengage_campaign.get('campaign_name')}`\n"
                    f"• **Target Account:** `{parsed.moengage_campaign.get('target_account', '').upper()}`\n"
                    f"• **Status:** `DRAFT`\n"
                )

            reply += f"\n💡 *Would you like me to submit these {wa_cnt + rcs_cnt} templates to Karix for whitelisting?*"

            suggested = [
                f"Submit {parsed.issue_key} to Karix",
                f"Show {parsed.issue_key} SMS copy",
                "List Jira briefs",
            ]

            return {
                "reply": reply,
                "actions_taken": [{"tool": "parse_jira_brief", "target": raw_key, "account": parsed.account}],
                "suggested_actions": suggested,
                "data": {
                    "issue_key": parsed.issue_key,
                    "account": parsed.account,
                    "whatsapp_count": wa_cnt,
                    "rcs_count": rcs_cnt,
                    "sms_count": sms_cnt,
                },
            }
        except Exception as exc:
            logger.exception("Error briefing %s: %s", raw_key, exc)
            return {
                "reply": f"⚠️ Could not fetch Jira ticket **{raw_key}**: {exc!s}\n\n*Check that the ticket key exists in Jira project TCN.*",
                "actions_taken": [],
                "suggested_actions": ["List Jira briefs", "Help"],
            }

    # If user wants a list of recent Jira tickets/briefs or status filtering
    if any(w in t_lower for w in ["list", "show", "recent", "open", "queue", "tickets", "briefs", "all", "filter", "status"]):
        # Extract brief status filter if specified in the query
        target_brief_status = None
        if "pending" in t_lower:
            target_brief_status = "pending"
        elif any(k in t_lower for k in ["in progress", "in-progress", "in_progress"]):
            target_brief_status = "in_progress"
        elif any(k in t_lower for k in ["completed", "complete", "done", "resolved"]):
            target_brief_status = "completed"
        elif any(k in t_lower for k in ["failed", "rejected", "error"]):
            target_brief_status = "failed"
        elif any(k in t_lower for k in ["not generated", "not-generated", "not_generated"]):
            target_brief_status = "not_generated"

        try:
            issues = list_jira_issues(project="TCN", brief_status=target_brief_status, limit=8)
            filter_suffix = f" (Filtered by Status: **{target_brief_status.replace('_', ' ').title()}**)" if target_brief_status else ""
            if not issues:
                return {
                    "reply": f"No tickets found in Jira project **TCN**{filter_suffix}.\n\n*Available brief status filters: `Pending`, `In Progress`, `Completed`, `Failed`, `Not Generated`.*",
                    "actions_taken": [],
                    "suggested_actions": ["List Jira briefs", "Show pending Jira briefs", "Help"],
                }

            lines = []
            for i in issues:
                due = f" (Due: {i['duedate']})" if i.get("duedate") else ""
                b_status = i.get("brief_status") or "Pending"
                lines.append(
                    f"• **`{i['key']}`** — {i['summary']}\n"
                    f"  Brief Status: **`{b_status}`** | Jira: `{i['status']}` | Assignee: {i['assignee']}{due} | Attachments: {i['attachment_count']}"
                )

            reply = (
                f"### 📋 Jira Campaign Briefs (Project: TCN){filter_suffix}\n\n"
                + "\n\n".join(lines)
                + '\n\n*Tip: Filter briefs using "Show pending Jira briefs", "Show completed Jira briefs", or ask to **"Brief <KEY>"**.*'
            )

            first_key = issues[0]["key"] if issues else "TCN-524"
            suggested = [f"Brief {first_key}", "Show pending Jira briefs", "Show completed Jira briefs", "Help"]

            return {
                "reply": reply,
                "actions_taken": [{"tool": "list_jira_issues", "count": len(issues), "brief_status": target_brief_status}],
                "suggested_actions": suggested,
                "data": {"issues": issues, "brief_status": target_brief_status},
            }
        except Exception as exc:
            return {
                "reply": f"⚠️ Error querying Jira API: {exc!s}",
                "actions_taken": [],
                "suggested_actions": ["Help"],
            }
    return None


def _handle_agent_learning_inquiry(text: str, account: str, channel: str) -> dict | None:
    t_lower = text.lower()
    learn_keywords = [
        "what have you learned",
        "learn from error",
        "learned pattern",
        "learned patterns",
        "error pattern",
        "error patterns",
        "what did you learn",
        "how do you prevent",
        "preventative rules",
        "self-healing",
        "learned rules",
        "learned insights",
    ]
    if not any(w in t_lower for w in learn_keywords):
        return None

    from error_learning import load_learned_patterns

    patterns = load_learned_patterns()
    lines = []
    for p in patterns:
        lines.append(
            f"• **{p.get('name')}** (`{p.get('category')}`, seen {p.get('frequency', 1)}x):\n"
            f"  *Root Cause*: {p.get('root_cause')}\n"
            f"  *Preventative Action*: {p.get('preventative_action')}\n"
            f"  *Auto-Fixable*: {'✅ Yes' if p.get('auto_fixable') else '⚠️ Manual Guidance'}"
        )

    reply = (
        f"### 🧠 Self-Learning Engine: Learned Error Patterns ({len(patterns)} Active Rules)\n\n"
        "The system continuously analyzes logged errors in `error_log.jsonl` and synthesizes preventative rules applied during pre-flight checks:\n\n"
        + "\n\n".join(lines)
        + "\n\n*All learned rules are stored in `learned_patterns.json` and automatically applied before calling Karix APIs.*"
    )
    return {
        "reply": reply,
        "actions_taken": [{"tool": "get_learned_patterns", "count": len(patterns)}],
        "suggested_actions": ["Show recent errors", "Poll approval status", "Help"],
        "data": {"patterns": patterns},
    }


def _handle_agent_error_inquiry(text: str, account: str, channel: str) -> dict | None:
    t_lower = text.lower()
    error_keywords = [
        "error log",
        "error logs",
        "recent errors",
        "what error",
        "what errors",
        "why did it fail",
        "why failed",
        "what went wrong",
        "show errors",
        "system errors",
        "last error",
        "incident",
        "failure log",
        "errors faced",
        "failures",
        "why did",
        "why my",
        "why templates fail",
        "why template failed",
        "why fail",
        "failed templates",
        "failed due to",
        "link error",
        "png error",
    ]
    if not any(w in t_lower for w in error_keywords):
        return None

    from error_tracker import get_error_summary, load_errors

    errs = load_errors(account=account, channel=channel, limit=5)
    if not errs:
        errs = load_errors(limit=5)

    if not errs:
        return {
            "reply": f"✅ **No recent errors recorded** in the central error log for **{account} ({channel.upper()})**.",
            "actions_taken": [],
            "suggested_actions": ["Poll approval status", "List templates", "Help"],
        }

    lines = []
    for e in errs:
        ts = e.get("timestamp", "")[:19].replace("T", " ")
        lines.append(
            f"• **[{e.get('severity', 'ERROR')}]** `{e.get('error_type', 'Error')}` on `{e.get('channel', 'system').upper()}` ({ts}):\n"
            f"  `{e.get('error_message')}`\n"
            f"  *Remediation*: {e.get('remediation_hint') or 'Check system logs.'}"
        )

    summary = get_error_summary()
    reply = (
        f"### 🚨 Central Error Log ({len(errs)} Recent Incidents | Total: {summary['total_errors']})\n\n"
        + "\n\n".join(lines)
        + "\n\n*Tip: Run `python view_errors.py` or inspect `error_log.jsonl` in your repo for complete stack traces and details.*"
    )
    return {
        "reply": reply,
        "actions_taken": [{"tool": "query_error_log", "count": len(errs)}],
        "suggested_actions": ["Diagnose rejection", "Poll approval status", "Help"],
        "data": {"errors": errs, "summary": summary},
    }


def _handle_agent_team_inquiry(text: str, account: str) -> dict | None:
    if not any(
        w in text.lower()
        for w in [
            "show user",
            "show users",
            "list user",
            "list users",
            "team member",
            "who is on the team",
            "user details",
            "all users",
            "my team",
            "user accounts",
        ]
    ):
        return None
    team_res = tool_list_team(tenant_id=account)
    members = team_res.get("members", [])
    if not members:
        reply = f"No registered team members found for **{account.title()}**."
    else:
        lines = [
            f"• **{m.get('name')}** (`{m.get('email')}`) — Role: `{m.get('role', 'operator').upper()}` | Org: `{m.get('tenant_id', account).upper()}`"
            for m in members
        ]
        reply = (
            f"### 👥 Registered Users for {account.title()} ({len(members)} operators):\n\n"
            + "\n".join(lines)
            + "\n\n*Tip: You can also inspect team accounts in **[Settings](/settings)** under Organization Team Directory.*"
        )
    return {
        "reply": reply,
        "actions_taken": [{"tool": "list_tenant_team", "result": team_res}],
        "suggested_actions": ["Poll approval status", "List rejected templates", "How do I submit templates?"],
        "data": team_res,
    }


def _handle_agent_help_inquiry(text: str, account: str, channel: str) -> dict | None:
    if not any(
        w in text.lower()
        for w in [
            "how to submit",
            "how do i submit",
            "how can i submit",
            "how to upload",
            "how do i upload",
            "how to create",
            "how does this work",
            "how do i use",
            "ways to submit",
            "help",
            "instructions",
            "what can you do",
        ]
    ):
        return None
    reply = (
        f"### 🚀 How to Submit Templates for **{account.title()} ({channel.upper()})**\n\n"
        "You have **3 ways** to submit templates:\n\n"
        "#### 1. 📂 Bulk Upload via Dashboard (Recommended for marketing sheets)\n"
        "• Go to **[Submit Templates](/submit)** in the left sidebar.\n"
        "• Drag & drop your `.xlsx` or `.csv` spreadsheet (or click *Download Sample CSV* for the format).\n"
        "• Review the instant pre-submission preview with grammar and 16:9 image checks.\n"
        "• Click **Submit Templates** to submit in parallel with real-time logs.\n\n"
        "#### 2. 💬 Conversational Submission (Directly in this Copilot)\n"
        "• Tell me to create and submit a template directly:\n"
        '  > *"Create a marketing template named diwali_offer with body: Hello {{1}}, your pre-approved loan of {{2}} is ready at bajajfinserv.in"*\n\n'
        "#### 3. 🔧 Auto-Fix & Resubmit Rejections\n"
        "• Tell me to diagnose and repair a rejected template:\n"
        '  > *"Check why template loan_oct_01 was rejected, fix it, and resubmit"*\n\n'
        "#### 4. ⚡ Terminal CLI Runner\n"
        "• Run: `python3 runner.py samples/templates.xlsx --client bajaj`"
    )
    return {
        "reply": reply,
        "actions_taken": [],
        "suggested_actions": ["List rejected templates", "Poll approval status", "Create a template named test_promo"],
    }


def _handle_agent_template_creation(text: str, account: str, channel: str) -> dict | None:
    has_create = bool(
        re.search(r"(?:create|submit|register|new|add)\s+(?:a\s+)?(?:[a-zA-Z]+\s+)?template", text, re.IGNORECASE)
    )
    if not (has_create and any(k in text.lower() for k in ["body", ":", "with text", "message"])):
        return None
    name_m = re.search(r"(?:named|name|id)\s+([a-zA-Z0-9_\-]+)", text, re.IGNORECASE)
    cat_m = re.search(r"\b(marketing|utility|authentication|transactional)\b", text, re.IGNORECASE)
    body_m = re.search(r"(?:body|message|text|content)[:\s]+(.+)", text, re.IGNORECASE | re.DOTALL)
    t_name = name_m.group(1).strip() if name_m else f"template_{int(time.time())}"
    t_cat = cat_m.group(1).strip().upper() if cat_m else "MARKETING"
    t_body = body_m.group(1).strip() if body_m else (text.split(":", 1)[1].strip() if ":" in text else "")
    if not t_body:
        return None
    create_res = tool_create_template(name=t_name, body=t_body, category=t_cat, account=account, channel=channel)
    if create_res.get("success"):
        reply = f"### ✅ Template `{t_name}` Created & Submitted\n\n**Category:** `{t_cat}`\n**Channel:** `{channel.upper()}` ({account.title()})\n**Status:** `{create_res.get('status', 'submitted').upper()}`\n\n**Submitted Body:**\n```\n{t_body}\n```\n"
        suggested = ["Poll approval status", "List pending templates", f"Inspect {t_name}"]
    else:
        reply = f"### ❌ Submission Failed for `{t_name}`\n\n**Error:** {create_res.get('error')}\n"
        suggested = ["Check credentials", "Lint copy"]
    return {
        "reply": reply,
        "actions_taken": [{"tool": "create_template", "result": create_res}],
        "suggested_actions": suggested,
        "data": create_res,
    }


def _handle_agent_session_refresh(text: str, account: str, user: str) -> dict | None:
    if not any(
        w in text.lower()
        for w in [
            "refresh session",
            "relogin",
            "re-login",
            "refresh token",
            "refresh auth",
            "auto-login",
            "auto login",
            "login to karix",
            "portal login",
        ]
    ):
        return None
    refresh_res = tool_refresh_session(account=account, user=user)
    if refresh_res.get("success"):
        reply = f"### ⚡ Session Auto-Refreshed\n\nSuccessfully logged into Karix portal via headless browser for **{account.title()}**.\n• **Tokens Updated:** `{', '.join(refresh_res.get('tokens_updated', []))}`\n• **Active Operator:** `{refresh_res.get('user', 'Portal User')}`\n\nAll subsequent template submissions will use these fresh credentials automatically."
        suggested = ["Poll approval status", "List rejected templates", "Check active catalog"]
    else:
        reply = f"### ⚠️ Manual Token Update Required\n\n{refresh_res.get('error')}"
        suggested = ["List templates", "Poll approval status"]
    return {
        "reply": reply,
        "actions_taken": [{"tool": "refresh_karix_session", "result": refresh_res}],
        "suggested_actions": suggested,
        "data": refresh_res,
    }


def _handle_agent_copy_lint(text: str) -> dict | None:
    is_lint = any(
        w in text.lower()
        for w in [
            "lint",
            "check grammar",
            "fix copy",
            "clean text",
            "fix message",
            "fix text",
            "check copy",
            "grammar in:",
        ]
    ) or (
        ("fix" in text.lower() or "check" in text.lower())
        and any(k in text.lower() for k in ["{{", "body:", "message:", "copy:"])
    )
    if not is_lint:
        return None
    raw_copy = text.split(":", 1)[1].strip() if ":" in text else text
    fixed, warns = lint_and_fix_body(raw_copy)
    warn_lines = (
        "\n".join([f"• **{w['type']}**: {w['issue']} $\\rightarrow$ {w['suggestion']}" for w in warns])
        or "• No compliance or grammar issues found."
    )
    reply = f"### ✨ Copy Analysis & Remediation\n\n**Cleaned Copy:**\n```\n{fixed}\n```\n\n**Detected Improvements:**\n{warn_lines}\n"
    return {
        "reply": reply,
        "actions_taken": [{"tool": "lint_and_fix_body", "warnings_count": len(warns)}],
        "suggested_actions": ["Create template from this copy", "List rejected templates", "Poll approval status"],
    }


def _handle_agent_status_poll(text: str, account: str, channel: str) -> dict | None:
    if not any(w in text.lower() for w in ["poll", "sync", "refresh status", "check status"]):
        return None
    poll_res = tool_poll_status(account=account, channel=channel)
    return {
        "reply": f"🔄 **Status sync complete.** Polled live WABA status for all pending templates on **{account.title()}**.",
        "actions_taken": [{"tool": "poll_status", "result": poll_res}],
        "suggested_actions": ["List approved templates", "List rejected templates"],
    }


def _looks_like_template_body(text: str) -> bool:
    """Recognize pasted template copy when no search command is provided."""
    candidate = text.strip()
    if not candidate:
        return False

    # Placeholder syntax, line breaks, and URLs are strong template-copy signals.
    if re.search(r"\{\{[^{}]+\}\}|\{#[^#]+#\}|https?://|www\.", candidate, re.IGNORECASE):
        return True
    if "\n" in candidate:
        return True

    words = re.findall(r"\b[\w']+\b", candidate)
    if len(words) < 5:
        return False

    # Avoid stealing short natural-language commands that later handlers handle.
    command_prefixes = {
        "can",
        "check",
        "create",
        "diagnose",
        "do",
        "does",
        "find",
        "fix",
        "get",
        "give",
        "how",
        "inspect",
        "is",
        "list",
        "poll",
        "please",
        "resubmit",
        "search",
        "show",
        "submit",
        "sync",
        "tell",
        "what",
        "where",
        "why",
        "will",
    }
    if words[0].lower() in command_prefixes or candidate.endswith("?"):
        return False
    return True


def _handle_agent_content_search(text: str, account: str, channel: str) -> dict[str, Any] | None:
    t_lower = text.lower().strip()
    is_search_intent = any(
        phrase in t_lower
        for phrase in [
            "does this exist",
            "does this template exist",
            "already exists",
            "exists in karix",
            "exist in karix",
            "find template",
            "search template",
            "search by body",
            "search by content",
            "check if this copy",
            "check if this body",
            "check if this template",
            "is this registered",
            "already registered",
            "check copy in karix",
            "match template",
        ]
    )
    is_body_only = not is_search_intent and _looks_like_template_body(text)
    if not (is_search_intent or is_body_only):
        return None

    if is_body_only:
        # Preserve the entire pasted body, including colons in the copy.
        candidate_content = text.strip()
    else:
        candidate_content = ""
        if ":" in text:
            parts = text.split(":", 1)
            candidate_content = parts[1].strip()
        elif '"' in text:
            m = re.search(r'"([^"]+)"', text)
            if m:
                candidate_content = m.group(1).strip()
        elif "'" in text:
            m = re.search(r"'([^']+)'", text)
            if m:
                candidate_content = m.group(1).strip()

        if not candidate_content or len(candidate_content.split()) < 3:
            cleaned = re.sub(
                r"^(please\s+)?(can\s+you\s+)?(check\s+if\s+|find\s+|search\s+|does\s+)(this\s+)?(body\s+|template\s+|content\s+|copy\s+)?(already\s+)?(exists?\s+in\s+karix|exists?\s+on\s+waba|exists?|registered)?(:|\?|\s+)*",
                "",
                text,
                flags=re.IGNORECASE,
            ).strip()
            candidate_content = cleaned or text

    from template_identifier import find_template_by_content

    search_res = find_template_by_content(
        content=candidate_content,
        client=account,
        channel=channel,
        min_similarity=0.85,
    )

    if search_res.found:
        status_badge = (
            "✅ **APPROVED (Whitelisted)**" if search_res.status == "APPROVED" else f"🟡 **{search_res.status}**"
        )
        reply = (
            f"### 🔍 Karix Template Match Found\n\n"
            f"A matching template **already exists** in Karix for **{account.title()} ({channel.upper()})**:\n\n"
            f"• **Template Name:** `{search_res.template_name}`\n"
            f"• **Template ID:** `{search_res.template_id or 'N/A'}`\n"
            f"• **Live Status:** {status_badge}\n"
            f"• **Category:** `{search_res.category}` • **Language:** `{search_res.language}`\n"
            f"• **Match Confidence:** `{int(search_res.similarity_score * 100)}% ({search_res.match_type})`\n\n"
            f"**Matched Live Copy:**\n"
            f"> {search_res.matched_live_body}\n\n"
            f"💡 **Recommendation:** You do **not** need to create or submit a new template. You can directly dispatch using `{search_res.template_name}`."
        )
        actions = [
            {
                "tool": "find_template_by_content",
                "template_name": search_res.template_name,
                "template_id": search_res.template_id,
                "confidence": search_res.similarity_score,
                "match_type": search_res.match_type,
            }
        ]
        suggested = [
            f"Show details for {search_res.template_name}",
            "List approved templates",
            "Poll approval status",
        ]
    else:
        if search_res.error:
            reply = (
                f"### ⚠️ Karix Template Search Unavailable\n\n"
                f"Copilot could not verify whether this content exists in Karix for "
                f"**{account.title()} ({channel.upper()})**.\n\n"
                f"• **Input Analyzed:** \"{candidate_content[:150]}{'...' if len(candidate_content) > 150 else ''}\"\n"
                f"• **Reason:** `{search_res.error}`\n\n"
                "Check the selected account's Karix/WABA credentials and try again. "
                "This result is **not** a confirmation that the template is missing."
            )
            actions = [
                {
                    "tool": "find_template_by_content",
                    "result": "LOOKUP_FAILED",
                    "error": search_res.error,
                }
            ]
            suggested = ["Open account settings", "Retry template search", "List templates"]
        else:
            reply = (
                f"### 🔍 Karix Template Search Result\n\n"
                f"❌ **No existing template found** in Karix matching this content on **{account.title()} ({channel.upper()})**.\n\n"
                f"• **Input Analyzed:** \"{candidate_content[:150]}{'...' if len(candidate_content) > 150 else ''}\"\n"
                f"• **Match Status:** `NOT_FOUND`\n\n"
                f"💡 **Recommendation:** This copy is completely new and has not been submitted yet. It is safe to create and submit as a new template."
            )
            actions = [
                {
                    "tool": "find_template_by_content",
                    "result": "NOT_FOUND",
                }
            ]
            suggested = [
                "Check copy compliance and grammar",
                "Submit this template",
                "List pending templates",
            ]

    return {
        "reply": reply,
        "actions_taken": actions,
        "suggested_actions": suggested,
        "data": search_res.to_dict(),
    }
def _handle_agent_list_templates(text: str, account: str, channel: str) -> dict | None:
    if not (
        any(w in text.lower() for w in ["list", "show", "get", "fetch", "all"])
        and any(s in text.lower() for s in ["rejected", "pending", "approved", "templates", "catalog"])
    ):
        return None
    s_filter = (
        "rejected"
        if "rejected" in text.lower()
        else ("pending" if "pending" in text.lower() else ("approved" if "approved" in text.lower() else None))
    )
    list_res = tool_list_templates(account=account, channel=channel, status_filter=s_filter, limit=10)
    tmpls = list_res.get("templates", [])
    if not tmpls:
        reply = f"No `{s_filter or 'active'}` templates found for **{account.title()}** on **{channel.upper()}**."
        suggested = ["Poll status", "Submit new templates"]
    else:
        lines = [
            f"• **`{t['name']}`** — Status: `{t['status'].upper()}`"
            + (f" (Reason: {t.get('reason')})" if t.get("reason") else "")
            for t in tmpls
        ]
        reply = (
            f"### 📋 {s_filter.title() if s_filter else 'Catalog'} Templates for {account.title()} ({list_res['total']} found):\n\n"
            + "\n".join(lines)
        )
        suggested = (
            [f"Fix and resubmit {tmpls[0]['name']}", "Poll approval status"]
            if s_filter == "rejected" and tmpls
            else ["Poll approval status", "List rejected templates"]
        )
    return {
        "reply": reply,
        "actions_taken": [{"tool": "list_templates", "result": list_res}],
        "suggested_actions": suggested,
        "data": list_res,
    }


def _handle_agent_rejection_diagnosis(text: str, account: str, channel: str, user: str) -> dict | None:
    rej_match = re.search(
        r"(?:check|why|fix|diagnose|resubmit|inspect)\s+.*?(?:template\s+)?([a-zA-Z0-9_\-]+)", text, re.IGNORECASE
    )
    is_fix = any(
        w in text.lower() for w in ["fix", "resubmit", "repair", "remediate", "rejected", "why", "diagnose", "inspect"]
    )
    if not (is_fix and rej_match):
        return None
    cand = rej_match.group(1).strip()
    stopwords = (
        "why",
        "and",
        "template",
        "templates",
        "rejected",
        "the",
        "this",
        "it",
        "did",
        "my",
        "our",
        "all",
        "error",
        "errors",
        "fail",
        "failed",
        "rcs",
        "whatsapp",
        "sms",
    )
    if cand.lower() in stopwords:
        tokens = re.findall(r"[a-zA-Z0-9_]{3,}", text)
        filtered = [
            t
            for t in tokens
            if t.lower() not in stopwords
            and t.lower() not in ("check", "was", "fix", "resubmit", "for", "bajaj", "tata")
        ]
        cand = filtered[0] if filtered else cand
    if cand.lower() in stopwords:
        return None
    # If cand ends with _v\d+ and is not found, check base template
    inspection_check = tool_inspect_template(cand, account=account, channel=channel)
    if not inspection_check.get("found"):
        base_cand = re.sub(r"_v\d+$", "", cand)
        if tool_inspect_template(base_cand, account=account, channel=channel).get("found"):
            cand = base_cand

    write_verbs = r"\b(?:resubmit|submit|apply|create)\b"
    declined_write = re.search(r"\b(?:do not|don['’]t|never|without)\s+" + write_verbs, text, re.IGNORECASE)
    auto_submit = not declined_write and bool(re.search(write_verbs, text, re.IGNORECASE))
    diag_res = tool_diagnose_and_fix(
        template_name=cand,
        account=account,
        channel=channel,
        user_instructions=text,
        auto_resubmit=auto_submit,
        user=user,
    )
    if not diag_res.get("success"):
        return {
            "reply": f"❌ Could not find template `{cand}` in the {account.upper()} {channel.upper()} catalog.\n\n*Tip: Try listing your templates to see exact registered names.*",
            "actions_taken": [{"tool": "diagnose_and_fix", "target": cand, "result": diag_res}],
            "suggested_actions": ["List rejected templates", "List all templates", "Poll status"],
        }

    d = diag_res["diagnosis"]
    fixes = d["issues_detected"]
    fix_summary = (
        "\n".join(
            [
                f"• ⚠️ **{f.get('policy', 'POLICY')}**: {f.get('issue')} $\\rightarrow$ {f.get('suggestion')}"
                for f in fixes
            ]
        )
        or "• Applied automated Meta variable spacing and punctuation corrections."
    )
    header_info = f"\n**Header Remediated:** `{d['remediated_header']}`" if d.get("remediated_header") else ""
    category_info = (
        f"\n**Category Adjusted:** `{d.get('remediated_category', 'UTILITY')}`" if d.get("remediated_category") else ""
    )

    reply = (
        f"### 🔍 Diagnosis for `{cand}`\n\n"
        f"**Current Status:** `{d['current_status'].upper()}`\n"
        f"**Provider Reason:** {d['rejection_reason']}{header_info}{category_info}\n\n"
        f"#### 🛠️ Meta Policy Auto-Remediations:\n{fix_summary}\n\n"
        f"#### 📝 Remediated Compliant Body:\n```\n{d['remediated_body']}\n```\n"
    )
    if sub_res := d.get("submission_result"):
        job_str = f" (Job ID: `{d['job_id']}`)" if d.get("job_id") else ""
        if d["resubmitted"]:
            reply += f"\n✅ **Confirmed submitted as:** `{d['new_version_name']}`{job_str}. Submission is not approval."
            suggested = ["Poll approval status", "List pending templates", f"Inspect {d['new_version_name']}"]
        else:
            reason = sub_res.get("error")
            status = "Submission not attempted" if sub_res.get("status") == "not_attempted" else "Submission not confirmed"
            reply += f"\n⚠️ **{status}** for `{d['new_version_name']}`{job_str}."
            if reason:
                reply += f" Provider response: {reason}"
            reply += " Check the catalog before retrying."
            suggested = [f"Inspect {d['new_version_name']}", "List pending templates"]
    else:
        reply += f"\n💡 Remediated copy is ready. Would you like me to submit `{d['new_version_name']}`?"
        suggested = [f"Fix and resubmit as {d['new_version_name']}", "List rejected templates", "Poll approval status"]
    return {
        "reply": reply,
        "actions_taken": [{"tool": "diagnose_and_fix", "target": cand, "result": diag_res}],
        "suggested_actions": suggested,
        "data": diag_res,
    }


def _handle_agent_fallback_guidance(account: str, channel: str) -> dict:
    return {
        "reply": (
            f"I am your **Karix Whitelisting Assistant** for **{account.title()} ({channel.upper()})**.\n\n"
            "Here are actions I can perform for you:\n\n"
            '1. 🚀 **Submit Templates:** *"How do I submit templates?"* or *"Create a marketing template named promo_01 with body: Hello {{1}}..."*\n'
            '2. 🔧 **Fix Rejections:** *"Check why template loan_oct_01 was rejected, fix it, and resubmit"*\n'
            '3. 📋 **Inspect Catalog:** *"List all rejected templates for bajaj"* or *"Show pending templates"*\n'
            '4. 🔄 **Sync Approvals:** *"Poll approval status from Meta"*\n'
            '5. ✍️ **Lint Copy:** *"Check grammar in: Dear {{1}}, your disbursment of {{2}} is ready"*'
        ),
        "actions_taken": [],
        "suggested_actions": ["How do I submit templates?", "List rejected templates", "Poll approval status"],
    }


# Singleton agent instance
agent_instance = WhitelistingAgent()
