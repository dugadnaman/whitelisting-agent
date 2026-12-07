import io

import openpyxl
import pytest
from fastapi.testclient import TestClient

import api
import config
import loader
from sms_brief import parse_brief


def workbook(channel="SMS", table=False):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Unfamiliar campaign"
    sheet.append(["Body", None] if table else ["Lang", channel, None, "Lang", "PN"])
    sheet.append(["Hello customer, your offer is ready.", "Another customer message needing review."] if table else [
        "English", "Hello customer, your offer is ready.", "Another customer message needing review.",
        "English", "Push notification not intended for this channel.",
    ])
    ignored = book.create_sheet("Calendar")
    ignored.append(["Unexpected customer message on a skipped sheet."])
    output = io.BytesIO()
    book.save(output)
    book.close()
    return output.getvalue()


def save(tmp_path, data):
    path = tmp_path / "brief.xlsx"
    path.write_bytes(data)
    return path


def test_sms_audit_reports_skipped_channels_and_worksheets(tmp_path):
    path = save(tmp_path, workbook())
    result = parse_brief(str(path), path.name)
    assert {item["cell"] for item in result["candidates"]} == {"B2", "C2"}
    audit = next(note for note in result["warnings"] if note.startswith("Source coverage") and "Unfamiliar campaign:" in note)
    assert "Unfamiliar campaign!E2" in audit
    assert "Unfamiliar campaign!B2" not in audit
    assert "Unfamiliar campaign!C2" not in audit
    assert any("Calendar!A1" in note for note in result["warnings"])


def test_partial_sms_parse_cannot_hide_unsupported_language_rows(tmp_path):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Regional"
    sheet.append(["Lang", "SMS"])
    sheet.append(["English", "Hello customer, your offer is ready."])
    sheet.append(["Unrecognized language", "A customer message that the matrix cannot route."])
    output = io.BytesIO()
    book.save(output)
    book.close()
    path = save(tmp_path, output.getvalue())
    result = parse_brief(str(path), path.name)
    assert [item["cell"] for item in result["candidates"]] == ["B2"]
    assert any("Regional!B3" in note and "Review required" in note for note in result["warnings"])


@pytest.mark.parametrize("table", [False, True])
def test_whatsapp_audit_reports_unrepresented_sibling_and_skipped_sheet(tmp_path, monkeypatch, table):
    path = save(tmp_path, workbook("WA", table))
    monkeypatch.setattr(loader, "_resolve_row_waba", lambda *args: "test-waba")
    notes = []
    submissions = loader.load_from_excel(str(path), import_notes=notes)
    assert len(submissions) == 1
    audit = next(note for note in notes if note.startswith("Source coverage") and "Unfamiliar campaign:" in note)
    missing = "B2" if table else "C2"
    imported = "A2" if table else "B2"
    assert f"Unfamiliar campaign!{missing}" in audit
    assert f"Unfamiliar campaign!{imported}" not in audit
    assert any("Calendar!A1" in note for note in notes)


def test_empty_whatsapp_result_still_reports_source_coordinates(tmp_path):
    path = save(tmp_path, workbook("SMS"))
    with pytest.raises(ValueError, match=r"Unfamiliar campaign!B2"):
        loader.load_from_excel(str(path))


@pytest.mark.parametrize("channel", ["sms", "whatsapp"])
def test_operator_receives_coverage_warnings_in_upload_response(provision_user, monkeypatch, channel):
    _, headers = provision_user("tata")
    monkeypatch.setattr(api, "_fetch_whatsapp_inventory", lambda client: ([], None))
    monkeypatch.setattr(config, "_load_env_file", lambda: None)
    client = TestClient(api.app, headers=headers)
    url = "/api/sms-dlt/brief?account=tata" if channel == "sms" else "/api/preview?account=tcl_promo&channel=whatsapp"
    response = client.post(url, files={"file": ("brief.xlsx", workbook("SMS" if channel == "sms" else "WA"))})
    assert response.status_code == 200, response.text
    data = response.json()
    notes = data["warnings"] if channel == "sms" else data[0]["import_notes"]
    assert any("Calendar!A1" in note and "Review required" in note for note in notes)
