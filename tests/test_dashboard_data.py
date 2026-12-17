"""Dashboard must distinguish an empty WABA from an unavailable Karix inventory."""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import api
import db_queue
import rcs_client
import rcs_config


@pytest.fixture
def client(provision_user):
    _, headers = provision_user(tenant="bajaj", role="operator", email="operator@example.com")
    return TestClient(api.app, headers=headers)


@pytest.mark.parametrize("inventory_result", [([], "Karix HTTP 401"), RuntimeError("Karix unavailable")])
def test_dashboard_retains_tenant_local_history_when_inventory_unavailable(client, inventory_result):
    local_entries = [
        {"client": "bajaj", "template_name": "my_pending_template", "status": "submitted", "approval_status": "pending"},
        {"client": "tcl_promo", "template_name": "other_tenant_template", "status": "submitted", "approval_status": "approved"},
    ]
    inventory_patch = (
        patch("submission_client.fetch_template_list", side_effect=inventory_result)
        if isinstance(inventory_result, Exception)
        else patch("submission_client.fetch_template_list", return_value=inventory_result)
    )
    with (
        patch.object(api, "load_log", return_value=local_entries),
        patch.object(api, "get_pending_templates_sla_insights", return_value={"categories": {}}),
        inventory_patch,
    ):
        stats = client.get("/api/stats?account=bajaj&channel=whatsapp")
        templates = client.get("/api/templates?account=bajaj&channel=whatsapp")

    assert stats.status_code == 200
    assert stats.json()["total"] == 1
    assert stats.json()["pending"] == 1
    assert stats.json()["error"]
    assert templates.status_code == 200
    assert [row["template_name"] for row in templates.json()] == ["my_pending_template"]
    assert templates.json()[0]["live"] is False


def test_dashboard_empty_inventory_is_not_reported_as_outage(client):
    with (
        patch.object(api, "load_log", return_value=[]),
        patch.object(api, "get_pending_templates_sla_insights", return_value={"categories": {}}),
        patch("submission_client.fetch_template_list", return_value=([], None)),
    ):
        stats = client.get("/api/stats?account=bajaj&channel=whatsapp")
        templates = client.get("/api/templates?account=bajaj&channel=whatsapp")

    assert stats.json()["total"] == 0
    assert stats.json()["error"] is None
    assert templates.json() == []


def test_dashboard_reports_unavailable_local_history_instead_of_empty_list(client):
    with patch.object(api, "load_log", side_effect=OSError("database unavailable")):
        response = client.get("/api/templates?account=bajaj&channel=whatsapp")

    assert response.status_code == 503
    assert response.json()["detail"] == "Template history is temporarily unavailable."


@pytest.fixture
def rcs_inventory(monkeypatch):
    monkeypatch.setattr(rcs_config, "_load_env_file", lambda: None)
    monkeypatch.setenv("BAJAJ_RCS_BOT_ID", "dashboard-bajaj-bot")
    monkeypatch.setenv("BAJAJ_RCS_BOT_IDS", "dashboard-bajaj-bot")
    rows = [
        {"templateId": "approved-ref", "botId": "dashboard-bajaj-bot", "status": "APPROVED",
         "viTemplate": {"name": "approved_offer"}},
        {"templateId": "pending-ref", "botId": "dashboard-bajaj-bot", "status": "SUBMITTED",
         "viTemplate": {"name": "pending_offer"}},
        {"templateId": "rejected-ref", "botId": "dashboard-bajaj-bot", "status": "REJECTED",
         "viTemplate": {"name": "rejected_offer"}},
        {"templateId": "foreign-ref", "botId": "another-account-bot", "status": "APPROVED",
         "viTemplate": {"name": "private_offer"}},
    ]

    def fetch(*, client):
        assert client == "bajaj"
        return rows

    monkeypatch.setattr(api, "fetch_rcs_templates", fetch)
    return rows


def assert_rcs_summary(client, expected):
    stats = client.get("/api/stats?account=bajaj&channel=rcs")
    templates = client.get("/api/templates?account=bajaj&channel=rcs")
    assert stats.status_code == templates.status_code == 200
    summary, rows = stats.json(), templates.json()
    assert {key: summary[key] for key in expected} == expected
    assert summary["total"] == len(rows)
    for approval in ("approved", "pending", "rejected"):
        assert summary[approval] == sum(row["approval_status"] == approval for row in rows)
    assert summary["error"] is None
    return rows


def test_rcs_summary_counts_live_inventory_without_local_history(client, rcs_inventory):
    rows = assert_rcs_summary(client, {
        "total": 3, "submitted": 3, "approved": 1, "pending": 1, "rejected": 1,
        "failed": 0, "duplicate": 0,
    })
    assert {row["template_name"] for row in rows} == {"approved_offer", "pending_offer", "rejected_offer"}
    assert all(row["live"] and row["bot_id"] == "dashboard-bajaj-bot" for row in rows)
    assert client.get("/api/stats?account=tcl_promo&channel=rcs").status_code == 403
    assert client.get("/api/templates?account=tcl_promo&channel=rcs").status_code == 403


def test_rcs_empty_inventory_is_authoritative(client, rcs_inventory):
    rcs_inventory.clear()
    assert assert_rcs_summary(client, {
        "total": 0, "submitted": 0, "approved": 0, "pending": 0, "rejected": 0,
        "failed": 0, "duplicate": 0,
    }) == []


def test_rcs_summary_uses_same_live_and_local_history_as_table(client, rcs_inventory):
    db_queue.create_job_with_tasks("bajaj", "rcs", "history.csv", "Tester", [
        {"template_name": "approved_offer", "status": "submitted", "approval_status": "pending",
         "provider_ref_id": "approved-ref", "bot_id": "dashboard-bajaj-bot"},
        {"template_name": "failed_attempt", "status": "failed", "approval_status": "unknown",
         "bot_id": "dashboard-bajaj-bot"},
        {"template_name": "duplicate_attempt", "status": "duplicate", "approval_status": "pending",
         "bot_id": "dashboard-bajaj-bot"},
    ])
    db_queue.create_job_with_tasks("tcl_promo", "rcs", "private.csv", "Tester", [
        {"template_name": "private_history", "status": "submitted", "approval_status": "approved"},
    ])
    rows = assert_rcs_summary(client, {
        "total": 5, "submitted": 3, "approved": 1, "pending": 2, "rejected": 1,
        "failed": 1, "duplicate": 1,
    })
    assert "private_history" not in {row["template_name"] for row in rows}


def test_rcs_summary_outage_is_unavailable_and_recovers(client, rcs_inventory, monkeypatch):
    fetch = api.fetch_rcs_templates
    assert_rcs_summary(client, {"total": 3, "approved": 1})

    def unavailable(*, client):
        raise rcs_client.RcsInventoryUnavailable("Provider inventory unavailable")

    monkeypatch.setattr(api, "fetch_rcs_templates", unavailable)
    for endpoint in ("stats", "templates"):
        response = client.get(f"/api/{endpoint}?account=bajaj&channel=rcs")
        assert response.status_code == 503
        assert response.json()["detail"]

    monkeypatch.setattr(api, "fetch_rcs_templates", fetch)
    assert_rcs_summary(client, {"total": 3, "approved": 1})


def test_rcs_summary_local_history_failure_is_unavailable(client, rcs_inventory, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError("database unavailable")

    monkeypatch.setattr(api, "load_rcs_log", unavailable)
    for endpoint in ("stats", "templates"):
        assert client.get(f"/api/{endpoint}?account=bajaj&channel=rcs").status_code == 503


@pytest.mark.parametrize("channel", ["", "&channel=whatsapp", "&channel=rcs"])
def test_apparel_stored_summary_keeps_explicit_destination_without_provider(
    provision_user, monkeypatch, channel,
):
    _, headers = provision_user("apparel")
    client = TestClient(api.app, headers=headers)
    for destination, approval in (("whatsapp", "approved"), ("rcs", "pending")):
        db_queue.create_job_with_tasks("apparel", destination, "stored.csv", "Tester", [
            {"template_name": f"stored_{destination}", "status": "submitted", "approval_status": approval},
        ])
    db_queue.create_job_with_tasks("bajaj", "rcs", "private.csv", "Tester", [
        {"template_name": "private_history", "status": "submitted", "approval_status": "approved"},
    ])

    def deny_provider(*args, **kwargs):
        pytest.fail("Stored readback must not contact a provider")

    monkeypatch.setattr(api, "_fetch_rcs_inventory", deny_provider)
    monkeypatch.setattr(api, "_fetch_whatsapp_inventory", deny_provider)
    stats = client.get(f"/api/stats?account=apparel&live=false{channel}")
    templates = client.get(f"/api/templates?account=apparel&live=false{channel}")
    assert stats.status_code == templates.status_code == 200
    destination = "rcs" if channel == "&channel=rcs" else "whatsapp"
    assert [row["template_name"] for row in templates.json()] == [f"stored_{destination}"]
    summary = stats.json()
    assert summary["total"] == 1
    assert summary["approved"] == (destination == "whatsapp")
    assert summary["pending"] == (destination == "rcs")
    assert summary["source"] == "stored"
    assert summary["inventory_status"] == "not_requested"
    assert summary["provider_synced"] is False
    for endpoint in ("stats", "templates"):
        assert client.get(f"/api/{endpoint}?account=apparel&live=false&channel=invalid").status_code == 400
        assert client.get(f"/api/{endpoint}?account=bajaj&live=false&channel=rcs").status_code == 403
