"""Grade real API workflows against scripted provider responses and durable readback."""

import json
import re
from contextlib import closing, contextmanager

import pytest
from fastapi.testclient import TestClient
from requests import Response, Session

import agent
import api
import moengage_sync
from models import ApprovalStatus, SubmissionResult, SubmissionStatus
from rcs_models import RcsSubmissionResult, RcsSubmissionStatus


@pytest.fixture
def workspace(tmp_path, monkeypatch, provision_user):
    # Keep file-backed history and credentials out of the agent's working directory.
    monkeypatch.chdir(tmp_path)

    def unexpected_request(_session, method, url, **_):
        pytest.fail(f"Unexpected provider request: {method} {url}")

    monkeypatch.setattr(Session, "request", unexpected_request)

    @contextmanager
    def client(tenant):
        _, headers = provision_user(tenant=tenant)
        # Exercise request handling without starting background schedulers.
        with closing(TestClient(api.app, headers=headers)) as client:
            yield client

    return client


@pytest.mark.parametrize("outcome", ["review", "accepted", "rejected", "unconfirmed", "wrong-account"])
def test_copilot_rejection_workflow(workspace, monkeypatch, outcome):
    name = "att_repayment_notice"
    url = "https://payments.example.invalid/repay"
    body = f"Dear {{{{1}}}}, your repayment of INR 1500 for loan {{{{2}}}} is due at Bajaj Finserv. Visit {url}."
    header = "Important Notice Regarding Your Upcoming Bajaj Finserv Loan Repayment Schedule"
    reads, submissions = [], []

    def inventory(*, client):
        reads.append(client)
        return [{
            "template_name": name, "template_create_status": "REJECTED", "sno": "karix-original",
            "template_status_reason": "Header exceeds 60 characters", "template_category": "UTILITY",
            "components": [{"type": "HEADER", "format": "TEXT", "text": header}, {"type": "BODY", "text": body}],
        }], None

    def submit(template, *, client):
        submissions.append((client, template))
        confirmed = outcome == "accepted"
        return SubmissionResult(
            source_ref=template.source_ref, template_name=template.template_name, client=client,
            status=SubmissionStatus.SUBMITTED if confirmed else SubmissionStatus.FAILED,
            approval_status=ApprovalStatus.PENDING if confirmed else ApprovalStatus.UNKNOWN,
            provider_ref_id="karix-created" if confirmed else None,
            error={"rejected": "Provider rejected the request",
                   "unconfirmed": "No valid provider template ID returned"}.get(outcome),
        )

    monkeypatch.setattr(agent, "fetch_template_list", inventory)
    monkeypatch.setattr(agent, "submit_template", submit)
    account = "tata" if outcome == "wrong-account" else "bajaj"
    message = f"Diagnose template {name}; do not resubmit it" if outcome == "review" else f"Fix and resubmit {name}"
    with workspace("bajaj") as client:
        response = client.post("/api/agent/chat", json={"message": message, "account": account, "channel": "whatsapp"})
        if outcome == "wrong-account":
            assert response.status_code == 403, response.text
            assert reads == submissions == []
            return

        assert response.status_code == 200, response.text
        result = response.json()
        assert [(action["tool"], action.get("target")) for action in result["actions_taken"]] == [
            ("diagnose_and_fix", name),
        ], result["reply"]
        diagnosis = result["data"]["diagnosis"]
        assert reads and set(reads) == {"bajaj"}
        assert diagnosis["rejection_reason"] == "Header exceeds 60 characters"
        assert len(diagnosis["remediated_header"]) <= 60
        assert "META_HEADER_LENGTH" in {issue["policy"] for issue in diagnosis["issues_detected"]}
        assert diagnosis["remediated_category"] == "UTILITY"
        copy = diagnosis["remediated_body"]
        assert re.findall(r"\{\{\d+\}\}", copy) == ["{{1}}", "{{2}}"]
        assert "INR 1500 for loan {{2}}" in copy and "Bajaj Finserv" in copy and url in copy
        if outcome == "review":
            assert submissions == []
            assert diagnosis["job_id"] is None and not diagnosis["resubmitted"]
            assert "Would you like me to submit" in result["reply"]
            return

        [(destination, submitted)] = submissions
        assert destination == submitted.client == "bajaj"
        assert submitted.template_name == "att_repayment_notice_v2"
        assert [c.text for c in submitted.components if c.type == "BODY"] == [copy]
        job = client.get(f"/api/jobs/{diagnosis['job_id']}")
        assert job.status_code == 200, job.text
        persisted = job.json()
        assert persisted["job"]["tenant_id"] == "bajaj"
        assert persisted["job"]["channel"] == "whatsapp"
        [task] = persisted["tasks"]
        assert task["template_name"] == "att_repayment_notice_v2"
        assert task["status"] == ("SUBMITTED" if outcome == "accepted" else "FAILED")
        assert task["approval_status"] == ("pending" if outcome == "accepted" else "unknown")
        assert task["provider_ref_id"] == ("karix-created" if outcome == "accepted" else None)
        assert diagnosis["resubmitted"] is (outcome == "accepted")
        if outcome == "accepted":
            assert "submitted as" in result["reply"]
        else:
            assert "not confirmed" in result["reply"].lower()
            assert "submitted as" not in result["reply"]


@pytest.mark.parametrize("outcome", ["confirmed", "unconfirmed", "unsupported-card"])
def test_copilot_rcs_resubmission_confirmation(workspace, monkeypatch, outcome):
    writes = []
    provider_id = "rcs-created" if outcome == "confirmed" else None

    def submit(template, *, client):
        writes.append((client, template.template_name, template.bot_id, template.template_category, template.text_message))
        return RcsSubmissionResult(
            source_ref=template.source_ref, template_name=template.template_name, client=client,
            status=RcsSubmissionStatus.SUBMITTED if provider_id else RcsSubmissionStatus.FAILED,
            template_id=provider_id, error=None if provider_id else "Registration outcome unknown",
        )

    monkeypatch.setattr(agent, "fetch_rcs_templates", lambda *, client: [{
        "templateId": "rcs-original", "status": "rejected", "templateCategory": "TRANSACTIONAL",
        "viTemplate": {
            "name": "att_repayment_rcs", "botId": "tata-bot",
            **({"type": "richcard", "standaloneCard": {"cardDescription": "Your payment is due."}}
               if outcome == "unsupported-card" else {"type": "text", "textMessage": "Your payment is due."}),
        },
    }] if client == "tcl_trans" else [])
    monkeypatch.setattr(agent, "submit_rcs_template", submit)
    with workspace("tata") as client:
        response = client.post("/api/agent/chat", json={
            "message": "Fix and resubmit att_repayment_rcs", "account": "tcl_trans", "channel": "rcs",
        })
    assert response.status_code == 200, response.text
    result = response.json()
    if outcome == "unsupported-card":
        assert writes == []
        assert result["data"]["diagnosis"]["resubmitted"] is False
        assert "submission not attempted" in result["reply"].lower()
        return
    assert writes == [("tcl_trans", "att_repayment_rcs_v2", "tata-bot", "TRANSACTIONAL", "Your payment is due.")]
    assert result["data"]["diagnosis"]["resubmitted"] is bool(provider_id)
    assert ("submitted as" in result["reply"]) is bool(provider_id)
    assert ("not confirmed" in result["reply"].lower()) is (provider_id is None)


@pytest.mark.parametrize("outcome", ["accepted", "expired-session", "wrong-bot", "wrong-account", "unconfirmed"])
def test_moengage_registration_workflow(workspace, monkeypatch, outcome):
    token = "header.eyJleHAiOjF9.signature" if outcome == "expired-session" else "transactional-fixture-session"
    config_reads, provider_calls = [], []

    def config(account):
        config_reads.append(account)
        return {
            "base_url": "https://transactional-workspace.example.invalid", "bearer_token": token,
            "cookie": "", "refresh_token": "", "sender_id": "", "workspace_id": "a" * 24,
        }

    def provider_request(_session, method, url, *, headers, **kwargs):
        provider_calls.append((method.upper(), url, headers["authorization"], kwargs.get("json")))
        if method.upper() == "GET" and url.endswith("/v2/settings/sms?api=1"):
            data = {"rcs_sender_settings": {"karix": {"moe-sender": {"sender_id": "transactional-bot"}}}}
        elif method.upper() == "POST" and url.endswith("/template_metadata"):
            data = {"status": True, "data": {"id": "moe-created"} if outcome == "accepted" else {}}
        else:
            pytest.fail(f"Unexpected provider request: {method} {url}")
        response = Response()
        response.status_code = 200
        response._content = json.dumps(data).encode()
        return response

    monkeypatch.setattr(moengage_sync, "get_moengage_config", config)
    monkeypatch.setattr(Session, "request", provider_request)
    with workspace("bajaj" if outcome == "wrong-account" else "tata") as client:
        response = client.post("/api/moengage/rcs/sync", json={
            "account": "tcl_trans", "template_name": "repayment_rcs", "template_id": "karix-original",
            "card_title": "Repayment notice", "card_description": "Dear [1], your INR 1500 payment is due.",
            "sender_id": "unrelated-bot" if outcome == "wrong-bot" else "transactional-bot",
        })

    if outcome == "wrong-account":
        assert response.status_code == 403, response.text
        assert config_reads == provider_calls == []
        return

    assert config_reads and set(config_reads) == {"tcl_trans"}
    if outcome == "expired-session":
        assert response.status_code >= 400 and "expired" in response.text.lower()
        assert provider_calls == []
        return

    base = "https://transactional-workspace.example.invalid"
    assert provider_calls[0] == ("GET", base + "/v2/settings/sms?api=1", "Bearer " + token, None)
    if outcome == "wrong-bot":
        assert response.status_code >= 400 and "sender" in response.text.lower()
        assert len(provider_calls) == 1
        return

    [_, registration] = provider_calls
    assert registration[:3] == ("POST", base + "/template_metadata", "Bearer " + token)
    payload = registration[3]
    assert payload["name"] == payload["meta_data"]["template_id"] == "repayment_rcs"
    assert payload["meta_data"]["sender_ids"] == ["moe-sender"]
    assert payload["meta_data"]["data"]["description"] == "Dear {{1}}, your INR 1500 payment is due."
    if outcome == "accepted":
        assert response.status_code == 200, response.text
        assert response.json().get("ok") is True and response.json().get("moengage_id") == "moe-created"
        assert response.json()["workspace_id"] == "a" * 24
    else:
        assert response.status_code >= 400 and "did not confirm" in response.text.lower(), response.text
