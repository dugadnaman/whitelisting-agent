"""Duplicate-registration regressions against the production transport and upload flow."""
import pytest
from tests.test_whatsapp_media_transport import (isolated, provider, portal_credentials, submission, submit, create_calls)
from models import SubmissionStatus

@pytest.mark.parametrize("portal", [False, True])
@pytest.mark.parametrize("message", [
    "Template already exists",
    "There is already English content for this template. You can create a new template and try again.",
])
@pytest.mark.parametrize("same_content", [False, True])
def test_unverified_duplicate_preserves_provider_conflict_without_claiming_registration(provider, monkeypatch, portal, message, same_content):
    if portal:
        portal_credentials(monkeypatch)
    response = {"status": "failure", "reason": message}
    provider.routes["/portal/create" if portal else "/official/local-TCL_PROMO-waba"] = (409, response)
    # Identical content under another name is not this template's registration either.
    rows = [{"template_name": "another_offer", "language": "en", "fb_template_id": "other-id",
             "template_create_status": "APPROVED", "components": [{"type": "BODY", "text": "Your offer is ready."}]}] if same_content else []
    provider.routes["/portal/getAllTemplates"] = (200, {"Success": {"templates": rows}})
    provider.routes[("GET", "/official/local-TCL_PROMO-waba")] = (200, {"templates": rows})
    result = submit(submission())
    assert result.status == SubmissionStatus.FAILED
    assert result.provider_ref_id is None
    assert result.approval_status.value == "unknown"
    assert "Your new template is not confirmed as registered" in result.error
    assert "We could not find this template name with a provider ID" in result.error
    assert ("'another_offer' has the same message body" in result.error) == same_content
    assert ("because it reported duplicate message content" in result.error) == ("content" in message)
    if same_content and "content" not in message:
        assert "Karix did not say whether this content match caused the rejection" in result.error
    assert "We cannot force Karix to approve it" in result.error
    assert f"Provider message: {message}" in result.error
    assert result.provider_response == response
    assert len(create_calls(provider)) == 1


@pytest.mark.parametrize("different", [
    {"waba_id": "other-account"}, {"esmeaddr": "other-account"}, {"language": "hi"},
    {"fb_template_id": None}, {"components": [{"type": "BODY", "text": "A different offer."}]},
])
def test_duplicate_explanation_does_not_claim_unverified_content_matches(provider, different):
    provider.routes["/official/local-TCL_PROMO-waba"] = (409, {"reason": "Duplicate template content"})
    row = {"template_name": "other_offer", "language": "en", "fb_template_id": "other-id",
           "components": [{"type": "BODY", "text": "Your offer is ready."}], **different}
    provider.routes[("GET", "/official/local-TCL_PROMO-waba")] = (200, {"templates": [row]})
    result = submit(submission())
    assert result.status == SubmissionStatus.FAILED
    if "waba_id" in different:
        assert "live list is unavailable" in result.error
    else:
        assert "We could not verify an exact message-body match" in result.error
    assert "'other_offer'" not in result.error
    assert result.provider_ref_id is None
    assert len(create_calls(provider)) == 1


@pytest.mark.parametrize("portal", [False, True])
@pytest.mark.parametrize("accepted", [False, True])
def test_echoed_duplicate_words_do_not_override_the_provider_outcome(provider, monkeypatch, portal, accepted):
    if portal:
        portal_credentials(monkeypatch)
    response = {
        "status": "success" if accepted else "failure",
        "template_name": "att_duplicate_template",
        "components": [{"type": "BODY", "text": "Your account already exists."}],
    }
    if accepted:
        response["templateId"] = "real-created-id"
    else:
        response["error"] = "Invalid category"
    provider.routes["/portal/create" if portal else "/official/local-TCL_PROMO-waba"] = (200, response)
    result = submit(submission())
    assert result.status == (SubmissionStatus.SUBMITTED if accepted else SubmissionStatus.FAILED)
    assert result.provider_ref_id == ("real-created-id" if accepted else None)
    assert result.error == (None if accepted else "Invalid category")
    assert len(create_calls(provider)) == 1


@pytest.mark.parametrize("portal", [False, True])
@pytest.mark.parametrize("account", ["tcl_promo", "tchfl"])
def test_unverified_nested_duplicate_stays_failed_for_each_destination(provider, monkeypatch, portal, account):
    if portal:
        portal_credentials(monkeypatch, account.upper())
    path = "/portal/create" if portal else f"/official/local-{account.upper()}-waba"
    response = {"response": {"error": {"error_subcode": 2388043,
                "error_user_msg": "There is already English content for this template."}}}
    provider.routes[path] = (400, response)
    provider.routes["/portal/getAllTemplates"] = (200, {"Success": {"templates": []}})
    provider.routes[("GET", f"/official/local-{account.upper()}-waba")] = (200, {"templates": []})
    result = submit(submission(account=account, template_name=f"new_{account}_offer"))
    assert result.status == SubmissionStatus.FAILED
    assert result.client == account
    assert result.provider_ref_id is None
    assert result.approval_status.value == "unknown"
    assert "because it reported duplicate message content" in result.error
    assert "Your new template is not confirmed as registered" in result.error
    assert "Provider message: There is already English content" in result.error
    assert result.provider_response == response
    assert len(create_calls(provider)) == 1


@pytest.mark.parametrize("live_fields,skip_existing", [
    ({}, True), ({"language": "hi"}, False), ({"language": None}, False),
    ({"fb_template_id": None}, False), ({"waba_id": "different-waba"}, False),
])
def test_duplicate_submission_skipping(provision_user, live_fields, skip_existing):
    """
    Verify that when skip_duplicates is enabled, templates already active on WABA
    are filtered into DUPLICATE status without hitting Karix/Meta create endpoints.
    """
    import io
    import tempfile
    from unittest.mock import patch

    from fastapi.testclient import TestClient

    import api
    from models import SubmissionStatus

    client = TestClient(api.app)
    _, H = provision_user("tata")

    # A normalized live template must be skipped without a second create.
    mock_live = [
        {"template_name": "att_existing_template_1", "language": "en",
         "template_create_status": "APPROVED", "fb_template_id": "999888", **live_fields}
    ]

    csv_content = (
        "template_name,template_category,header_type,header_text,body_text\n"
        "att_existing_template_1,MARKETING,TEXT,Header,Hello {{1}}\n"
        "att_brand_new_template_2,MARKETING,TEXT,Header,Hello {{1}}\n"
    )

    def accept_template(submission, **kwargs):
        from models import SubmissionResult, SubmissionStatus

        return SubmissionResult(
            source_ref=submission.source_ref, template_name=submission.template_name,
            status=SubmissionStatus.SUBMITTED, provider_ref_id="fake_123", client=kwargs["client"],
        )

    with (
        patch("api.fetch_whatsapp_templates", return_value=mock_live),
        patch("runner.submit_template", side_effect=accept_template) as provider,
    ):
        r = client.post(
            "/api/submit?account=tchfl&channel=whatsapp&expected_account=tchfl&expected_channel=whatsapp&skip_duplicates=true",
            files={"file": ("test.csv", io.BytesIO(csv_content.encode()), "text/csv")},
            headers=H,
        )
    assert r.status_code == 200, f"Expected 200, got {r.status_code}: {r.text}"
    data = r.json()
    results = data.get("results", [])
    assert len(results) == 2, f"Expected 2 results, got {len(results)}"

    # Check duplicate entry was safely skipped
    dupe_row = next((x for x in results if x.get("template_name") == "att_existing_template_1"), None)
    assert dupe_row is not None
    assert dupe_row.get("status") == (
        SubmissionStatus.DUPLICATE.value if skip_existing else SubmissionStatus.SUBMITTED.value
    )
    assert sorted(call.args[0].template_name for call in provider.call_args_list) == (
        ["att_brand_new_template_2"] if skip_existing else ["att_brand_new_template_2", "att_existing_template_1"]
    )

    print("✓ test_duplicate_submission_skipping passed!")


@pytest.mark.parametrize("last_language", ["en", "hi"])
def test_in_batch_duplicate_skipping_and_row_order(provision_user, last_language):
    """
    Verify that duplicate template names within the same uploaded batch/spreadsheet
    are deduplicated in-batch without sending duplicate requests to Karix/Meta,
    and that results maintain exact row order matching the input spreadsheet.
    """
    import io
    from unittest.mock import patch

    from fastapi.testclient import TestClient

    import api
    from models import SubmissionResult, SubmissionStatus

    client = TestClient(api.app)
    _, H = provision_user("tchfl")

    # 3 rows: row 1 and row 3 have the identical template name
    csv_content = (
        "template_name,template_category,header_type,header_text,body_text,language\n"
        "att_hfl_patp_qcst_030926,MARKETING,TEXT,Header,First copy,en\n"
        "att_hfl_patp_new_unique_1,MARKETING,TEXT,Header,Unique template,en\n"
        f"att_hfl_patp_qcst_030926,MARKETING,TEXT,Header,Duplicate copy,{last_language}\n"
    )

    submitted_names = []

    def accept_template(submission, **kwargs):
        tname = submission.template_name
        submitted_names.append(tname)
        return SubmissionResult(
            source_ref=submission.source_ref, template_name=tname,
            status=SubmissionStatus.SUBMITTED, provider_ref_id=f"ref_{tname}", client=kwargs["client"],
        )

    with patch("api.fetch_whatsapp_templates", return_value=[]), patch("runner.submit_template", side_effect=accept_template):
        r = client.post(
            "/api/submit?account=tchfl&channel=whatsapp&expected_account=tchfl&expected_channel=whatsapp&skip_duplicates=true",
            files={"file": ("batch.csv", io.BytesIO(csv_content.encode()), "text/csv")},
            headers=H,
        )
    assert r.status_code == 200
    data = r.json()
    results = data.get("results", [])
    assert len(results) == 3, f"Expected 3 results, got {len(results)}"

    assert results[0]["template_name"] == "att_hfl_patp_qcst_030926"
    assert results[0]["status"] == "submitted"

    assert results[1]["template_name"] == "att_hfl_patp_new_unique_1"
    assert results[1]["status"] == "submitted"

    assert results[2]["template_name"] == "att_hfl_patp_qcst_030926"
    assert results[2]["status"] == ("duplicate" if last_language == "en" else "submitted")
    assert len(submitted_names) == (2 if last_language == "en" else 3)


