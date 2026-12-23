"""Real HTTP boundary tests: only a loopback provider and temporary local media."""
import csv
import io
import json
import threading
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import pytest
import requests
from PIL import Image

import rcs_client
import rcs_config
from rcs_loader import (
    _build_carousel_cards_from_row,
    _build_suggestions_from_row,
    _upload_and_bind_rcs_images,
    check_rcs_image_aspect_ratio,
    load_rcs_from_excel,
    load_rcs_from_list,
    parse_single_cell_card_block,
)
from rcs_models import RcsSubmissionStatus, RcsTemplateSubmission

SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "rcs_templates_sample.csv"


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(rcs_config, "_load_env_file", lambda: None)
    monkeypatch.setenv("TCL_PROMO_RCS_AUTH_TOKEN", "local-test-token")
    monkeypatch.setenv("TCL_PROMO_RCS_BOT_ID", "Uv9tdd0KNADbq3pX")
    monkeypatch.setenv("TCL_PROMO_RCS_ESMEADDR", "72434700000000")
    real_request = requests.Session.request

    def local_request(session, method, url, **kwargs):
        assert urlsplit(url).hostname == "127.0.0.1", "External network is forbidden"
        return real_request(session, method, url, **kwargs)

    monkeypatch.setattr(requests.Session, "request", local_request)


@pytest.fixture
def provider(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        routes = {
            "/save": (200, {"status": "success", "templateId": "local-provider-ref"}),
            "/upload": (200, None),
            "/inventory": (200, {"templateInfo": []}),
        }
        calls = []
        media = []
        def do_GET(self):
            self.send_response(405)
            self.end_headers()


        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.calls.append((self.path, body, dict(self.headers)))
            route = self.routes[self.path]
            status, payload = route(json.loads(body)) if callable(route) else route
            if self.path == "/upload":
                message = BytesParser(policy=policy.default).parsebytes(
                    b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + body
                )
                part = next(part for part in message.iter_parts() if part.get_param("name", header="content-disposition") == "file")
                filename, content = part.get_filename(), part.get_payload(decode=True)
                self.media.append((filename, content))
                if payload is None:
                    payload = {"fileName": filename}
            elif self.path == "/save":
                cards = json.loads(body)["viTemplate"].get("carouselCard", [])
                names = [card["fileName"] for card in cards if card.get("fileName")]
                if len(names) != len(set(names)):
                    status, payload = 400, {"error": "Media files provided in form-data must have unique names"}
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload if isinstance(payload, bytes) else json.dumps(payload).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(rcs_client, "KARIX_RCS_SAVE_URL", base + "/save")
    monkeypatch.setattr(rcs_client, "KARIX_RCS_MEDIA_UPLOAD_URL", base + "/upload")
    monkeypatch.setattr(rcs_client, "KARIX_RCS_FETCH_TEMPLATES_URL", base + "/inventory")
    try:
        yield Handler
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def text_submission():
    with SAMPLE.open(newline="") as stream:
        row = list(csv.DictReader(stream))[1]
    return load_rcs_from_list([row], client="tcl_promo")[0]


def image_bytes(color="red"):
    stream = io.BytesIO()
    Image.new("RGB", (160, 90), color).save(stream, format="PNG")
    return stream.getvalue()


@pytest.mark.parametrize("name", ["Loan_Offer", "ATT_Loan_Offer", "att_Loan_Offer"])
def test_new_rcs_identity_matches_preview_provider_and_result(provider, name):
    submission = load_rcs_from_list([{
        "template_name": name, "body": "Your statement is ready.", "source_ref": "sheet:2",
    }], client="tcl_promo")[0]
    assert submission.template_name == "att_Loan_Offer"
    result = rcs_client.submit_rcs_template(submission)
    assert result.status == RcsSubmissionStatus.SUBMITTED
    assert json.loads(provider.calls[0][1])["viTemplate"]["name"] == result.template_name == submission.template_name
    assert result.source_ref == "sheet:2"


@pytest.mark.parametrize("length,expected", [(21, RcsSubmissionStatus.SUBMITTED), (22, RcsSubmissionStatus.FAILED)])
def test_rcs_prefix_counts_toward_provider_name_limit(provider, length, expected):
    payload = text_submission()
    payload.template_name = "x" * length
    result = rcs_client.submit_rcs_template(payload)
    assert result.status == expected
    assert len(provider.calls) == (1 if expected == RcsSubmissionStatus.SUBMITTED else 0)


@pytest.mark.parametrize("response", [
    {}, {"status": "success", "message": "Template Added"}, [], b"<html>login</html>",
    {"id": True}, {"id": []}, {"id": {}}, {"id": "  "}, {"id": "null"},
    {"id": 0}, {"id": "0"}, {"id": -1}, {"id": 1.2},
    {"id": "one", "data": {"templateId": "two"}},
])
def test_no_provider_reference_never_reports_submission(provider, response):
    provider.routes["/save"] = (200, response)
    submission = text_submission()
    submission.template_id = "DLT-id-is-not-a-provider-reference"
    result = rcs_client.submit_rcs_template(submission)
    assert result.status == RcsSubmissionStatus.FAILED
    assert result.outcome_uncertain
    assert result.provider_ref_id is None
    assert len(provider.calls) == 1


@pytest.mark.parametrize("response,reference", [
    ({"templateId": "actual-ref"}, "actual-ref"),
    ({"data": {"id": 123}}, "123"),
])
def test_real_reference_is_required_and_preserved(provider, response, reference):
    provider.routes["/save"] = (200, response)
    result = rcs_client.submit_rcs_template(text_submission())
    assert result.status == RcsSubmissionStatus.SUBMITTED
    assert result.provider_ref_id == reference
    body = json.loads(provider.calls[0][1])
    assert body["esmeAddr"] == 72434700000000
    assert body["viTemplate"]["botId"] == "Uv9tdd0KNADbq3pX"
    assert body["viTemplate"]["textMessage"].startswith("Dear [1]")


@pytest.mark.parametrize("http,response,expected,uncertain", [
    (200, {"status": "error", "message": "Template already exists"}, "duplicate", False),
    (409, {"error": "Duplicate template"}, "duplicate", False),
    (401, {"error": "Duplicate authentication session"}, "failed", False),
    (403, {"message": "Template already exists"}, "failed", False),
    (500, {"error": "Duplicate upstream request"}, "failed", True),
    (429, {"error": "Rate limited"}, "failed", True),
    (200, {"success": False, "templateId": "not-accepted"}, "failed", False),
    (200, {"id": "not-accepted", "data": {"errorCode": "AUTH"}}, "failed", False),
    (302, {}, "failed", False),
])
def test_provider_failures_never_replay_save(provider, http, response, expected, uncertain):
    provider.routes["/save"] = (http, response)
    result = rcs_client.submit_rcs_template(text_submission())
    assert str(result.status) == expected
    assert result.outcome_uncertain is uncertain
    assert result.provider_ref_id is None
    assert len(provider.calls) == 1


def test_request_timeout_is_ambiguous_not_retried(monkeypatch):
    calls = []

    def timeout(*args, **kwargs):
        calls.append(args)
        raise requests.ReadTimeout("simulated interrupted response")

    monkeypatch.setattr(rcs_client.requests, "post", timeout)
    result = rcs_client.submit_rcs_template(text_submission())
    assert result.status == RcsSubmissionStatus.FAILED
    assert result.outcome_uncertain
    assert len(calls) == 1


@pytest.mark.parametrize("http,response", [
    (401, {}), (500, {}), (200, {}), (200, b"bad json"),
    (200, {"templateInfo": [None]}), (200, {"success": False, "templateInfo": []}),
])
def test_unavailable_inventory_is_not_an_empty_inventory(provider, http, response):
    provider.routes["/inventory"] = (http, response)
    with pytest.raises(rcs_client.RcsInventoryUnavailable):
        rcs_client.fetch_rcs_templates(client="tcl_promo")


def test_valid_empty_inventory_is_empty(provider):
    assert rcs_client.fetch_rcs_templates(client="tcl_promo") == []
    assert len(provider.calls) == 1


@pytest.fixture
def apparel_bots(monkeypatch):
    monkeypatch.setenv("APPAREL_RCS_AUTH_TOKEN", "apparel-test-token")
    monkeypatch.setenv("APPAREL_RCS_BOT_ID", "apparel-one")
    monkeypatch.setenv("APPAREL_RCS_BOT_IDS", "apparel-one,apparel-two")
    monkeypatch.setenv("APPAREL_RCS_ESMEADDR", "72434700000001")
    return ["apparel-one", "apparel-two"]


def test_healthy_apparel_bot_inventory_survives_another_bot_failure(provider, apparel_bots, provision_user):
    import api
    from fastapi.testclient import TestClient

    def inventory(body):
        if body["senderId"] == "apparel-two":
            return 200, {"status": "failure"}
        assert body["senderId"] == "apparel-one"
        return 200, {"status": "success", "templateInfo": [
            {"templateId": "aldoref", "status": "APPROVED", "viTemplate": {"name": "aldotemplate"}},
        ]}

    provider.routes["/inventory"] = inventory
    _, headers = provision_user(tenant="apparel")
    client = TestClient(api.app, headers=headers)
    path = "/api/templates?account=apparel&channel=rcs"
    assert client.get(path).status_code == 503
    provider.calls.clear()
    response = client.get(path + "&bot_id=apparel-one&search=aldotemplate")
    assert response.status_code == 200
    assert [(row["template_name"], row["bot_id"]) for row in response.json()] == [("aldotemplate", "apparel-one")]
    assert [json.loads(call[1])["senderId"] for call in provider.calls] == ["apparel-one"]
    provider.calls.clear()
    assert client.get(path + "&bot_id=foreign-bot").status_code == 422
    assert provider.calls == []
    assert client.get(path + "&bot_id=apparel-two").status_code == 503

def test_apparel_valid_empty_inventory_is_empty(provider, apparel_bots):
    assert rcs_client.fetch_rcs_templates(client="apparel") == []
    assert {json.loads(call[1])["senderId"] for call in provider.calls} == set(apparel_bots)


def test_apparel_inventory_keeps_bot_annotations_and_per_bot_dedup(provider, apparel_bots):
    row = {"templateId": "same-id", "status": "APPROVED", "viTemplate": {"name": "shared_offer"}}
    provider.routes["/inventory"] = (200, {"templateInfo": [row, row]})
    templates = rcs_client.fetch_rcs_templates(client="apparel")
    assert [(row["templateId"], row["botId"]) for row in templates] == [
        ("same-id", bot) for bot in apparel_bots
    ]
    provider.calls.clear()
    assert rcs_client.fetch_rcs_templates(bot_id="apparel-two", client="apparel") == [row, row]
    assert [json.loads(call[1])["senderId"] for call in provider.calls] == ["apparel-two"]
    provider.calls.clear()
    with pytest.raises(rcs_client.RcsInventoryUnavailable):
        rcs_client.fetch_rcs_templates(bot_id="another-account-bot", client="apparel")
    assert provider.calls == []


@pytest.mark.parametrize("failure", [
    (401, {}), (500, {}), (200, b"bad json"), (200, {}),
    (200, {"success": False, "templateInfo": []}), (200, {"templateInfo": [None]}),
])
def test_apparel_partial_inventory_is_unavailable_until_every_bot_recovers(
    provider, apparel_bots, provision_user, failure,
):
    import api
    from fastapi.testclient import TestClient

    _, headers = provision_user(tenant="apparel")
    client = TestClient(api.app, headers=headers)
    second_response = (200, {"templateInfo": [{
        "templateId": "second-ref", "status": "APPROVED", "viTemplate": {"name": "second_offer"},
    }]})

    def inventory(body):
        assert body["esmeaddr"] == "72434700000001"
        if body["senderId"] == "apparel-two":
            return second_response
        assert body["senderId"] == "apparel-one"
        return 200, {"templateInfo": [{
            "templateId": "first-ref", "status": "APPROVED", "viTemplate": {"name": "first_offer"},
        }]}

    provider.routes["/inventory"] = inventory

    def assert_inventory_count(expected):
        # Apparel uses RCS for both default and explicit WhatsApp-channel requests.
        for channel in ("", "&channel=whatsapp"):
            stats = client.get(f"/api/stats?account=apparel{channel}")
            templates = client.get(f"/api/templates?account=apparel{channel}")
            assert stats.status_code == templates.status_code == 200
            assert stats.json()["total"] == stats.json()["approved"] == expected
            assert stats.json()["total"] == len(templates.json())
            assert {row["bot_id"] for row in templates.json()} <= set(apparel_bots)

    assert_inventory_count(2)
    second_response = failure
    for endpoint in ("stats", "templates"):
        for channel in ("rcs", "whatsapp"):
            assert client.get(f"/api/{endpoint}?account=apparel&channel={channel}").status_code == 503
    second_response = (200, {"templateInfo": []})
    assert_inventory_count(1)
    assert {call[2]["Authorization"] for call in provider.calls} == {"Bearer apparel-test-token"}


@pytest.mark.parametrize("override", [
    {"client": "bajaj"}, {"bot_id": "af2vdbyFh3RX8eee"}, {"esme_addr": "72148300000000"},
])
def test_row_cannot_select_another_account(override):
    with pytest.raises(ValueError, match="selected account"):
        load_rcs_from_list([{"template_name": "safe", "body": "Copy", **override}], client="tcl_promo")


def test_payload_cannot_override_selected_account(provider):
    submission = text_submission()
    submission.bot_id = "af2vdbyFh3RX8eee"
    result = rcs_client.submit_rcs_template(submission)
    assert result.status == RcsSubmissionStatus.FAILED
    assert not provider.calls


def test_credentials_are_explicit_not_another_channel_or_sanitized_account(monkeypatch):
    monkeypatch.delenv("TCL_PROMO_RCS_AUTH_TOKEN")
    monkeypatch.delenv("TCL_PROMO_KARIX_BEARER_TOKEN", raising=False)
    monkeypatch.setenv("TCL_PROMO_WABA_AUTH_TOKEN", "not-rcs")
    monkeypatch.setenv("TCL_PROMO_AUTH_TOKEN", "not-rcs")
    monkeypatch.setenv("BAJAJ_RCS_AUTH_TOKEN", "other-account")
    with pytest.raises(OSError):
        rcs_config.get_rcs_auth_headers("tcl_promo")
    with pytest.raises(ValueError):
        rcs_config.get_rcs_auth_headers("tcl-promo")
    with pytest.raises(ValueError):
        rcs_config.get_rcs_bot_id("")


@pytest.mark.parametrize("column,value", [
    ("suggestions", "{broken"), ("suggestions", '{"text":"bad"}'),
    ("suggestions", '["bad"]'), ("carousel_cards", "[broken"),
    ("carousel_cards", '[null]'),
])
def test_malformed_json_is_not_silently_replaced(column, value):
    with pytest.raises(ValueError):
        load_rcs_from_list([{"template_name": "bad_json", "body": "Copy", column: value}], client="tcl_promo")


def test_carousel_blanks_and_cta_types_stay_with_their_card():
    cards = _build_carousel_cards_from_row({
        "card_title": "First||Third", "body": "One|Two|Three", "media_url": "|https://example.test/two.png|",
        "button_text": "Reply|Call|Open", "button_type": "REPLY|DIALER|URL",
        "button_phone": "|+919999999999|", "button_url": "||https://example.test/three",
    })
    assert [card["cardTitle"] for card in cards] == ["First", "", "Third"]
    assert [card["mediaUrl"] for card in cards] == ["", "https://example.test/two.png", ""]
    assert [card["suggestions"][0]["suggestionType"] for card in cards] == ["reply", "dialer_action", "url_action"]
    assert cards[1]["suggestions"][0]["phoneNumber"] == "+919999999999"
    assert cards[2]["suggestions"][0]["url"] == "https://example.test/three{{1}}"


def test_copy_and_cta_are_not_invented_or_removed():
    card = parse_single_cell_card_block("Dear [Name]\nTap below to apply\nCTA Button: See Offer\nCTA URL: https://example.test/offer")
    assert card["card_title"] == "Dear [Name]"
    assert card["card_description"] == "Dear [Name]\n\nTap below to apply"
    assert card["button_url"] == "https://example.test/offer{{1}}"
    plain = parse_single_cell_card_block("Home loan copy without CTA")
    assert plain["button_text"] == plain["button_url"] == ""
    assert _build_suggestions_from_row(plain) == []


@pytest.mark.parametrize("template_type", ["text", "richcard"])
def test_imported_multi_cta_urls_are_dynamic_and_globally_numbered(template_type):
    suggestions = [
        {"text": "Open", "url": " https://example.test/open "},
        {"suggestionType": "url_action", "text": "Track", "url": "https://example.test/{{tracking}}"},
        {"suggestionType": "reply", "text": "Confirm", "url": "https://example.test/unrelated"},
        {"suggestionType": "dialer_action", "text": "Call", "phoneNumber": "+919999999999"},
    ]
    submission = load_rcs_from_list([{
        "template_name": "dynamic_multi_cta",
        "template_type": template_type,
        "card_title": "Hello {{name}}" if template_type == "richcard" else "",
        "body": "Offer <offer>",
        "file_name": "provider-image" if template_type == "richcard" else "",
        "suggestions": json.dumps(suggestions),
    }], client="tcl_promo")[0]
    assert submission.suggestions[0]["url"] == "https://example.test/open{{1}}"
    assert submission.suggestions[1]["url"] == "https://example.test/{{tracking}}"
    assert submission.suggestions[2:] == suggestions[2:]
    builder = (
        rcs_client._build_rcs_richcard_vi_template if template_type == "richcard"
        else rcs_client._build_rcs_text_vi_template
    )
    template, params = builder(submission, "dynamic_multi_cta", submission.bot_id)
    content = template["standaloneCard"] if template_type == "richcard" else template
    first_cta_index = 3 if template_type == "richcard" else 2
    assert content["suggestions"][0]["url"] == f"https://example.test/open[{first_cta_index}]"
    assert content["suggestions"][1]["url"] == f"https://example.test/[{first_cta_index + 1}]"
    assert params == [str(index) for index in range(1, first_cta_index + 2)]
    assert content["suggestions"][2]["suggestionType"] == "reply"
    assert "url" not in content["suggestions"][2]
    assert content["suggestions"][3]["phoneNumber"] == "+919999999999"


def test_imported_carousel_urls_are_dynamic_across_all_cards_without_duplicates():
    cards = [
        {
            "cardTitle": "Hello {{name}}", "cardDescription": "Offer <offer>",
            "fileName": "provider-first",
            "suggestions": [
                {"text": "Open", "url": "https://example.test/first"},
                {"text": "Track", "url": "https://example.test/[tracking]"},
            ],
        },
        {
            "card_title": "Next {title}", "body": "Details #detail#",
            "fileName": "provider-second", "button_text": "Apply",
            "button_url": "https://example.test/second",
        },
        {"cardTitle": "No CTA", "fileName": "provider-third"},
    ]
    submission = load_rcs_from_list([{
        "template_name": "dynamic_carousel", "template_type": "carousel",
        "carousel_cards": json.dumps(cards),
    }], client="tcl_promo")[0]
    assert submission.carousel_cards[0]["suggestions"][0]["url"] == "https://example.test/first{{1}}"
    assert submission.carousel_cards[0]["suggestions"][1]["url"] == "https://example.test/[tracking]"
    assert submission.carousel_cards[1]["suggestions"][0]["url"] == "https://example.test/second{{1}}"
    assert submission.carousel_cards[2] == cards[2]
    template, params = rcs_client._build_rcs_carousel_vi_template(
        submission, "dynamic_carousel", submission.bot_id
    )
    emitted = template["carouselCard"]
    assert emitted[0]["cardTitle"] == "Hello [1]"
    assert emitted[0]["cardDescription"] == "Offer [2]"
    assert [action["url"] for action in emitted[0]["suggestions"]] == [
        "https://example.test/first[3]", "https://example.test/[4]",
    ]
    assert emitted[1]["cardTitle"] == "Next [5]"
    assert emitted[1]["cardDescription"] == "Details [6]"
    assert emitted[1]["suggestions"][0]["url"] == "https://example.test/second[7]"
    assert emitted[2]["suggestions"] == []
    assert params == [str(index) for index in range(1, 8)]


def test_flat_import_and_single_cell_urls_normalize_idempotently():
    row = {
        "template_name": "flat_dynamic", "body": "Copy",
        "button_type": "URL", "button_text": "Open", "button_url": "https://example.test/apply",
    }
    submission = load_rcs_from_list([row], client="tcl_promo")[0]
    assert submission.suggestions[0]["url"] == "https://example.test/apply{{1}}"
    row["suggestions"] = submission.suggestions
    assert load_rcs_from_list([row], client="tcl_promo")[0].suggestions == submission.suggestions
    card = parse_single_cell_card_block(
        "Offer copy\nCTA Button: Open\nCTA URL: https://example.test/apply"
    )
    assert _build_suggestions_from_row(card)[0]["url"] == "https://example.test/apply{{1}}"


def test_truncated_image_header_is_not_a_valid_image(provider):
    data = image_bytes()[:50]
    assert not check_rcs_image_aspect_ratio(data, "carousel")[0]
    submission = RcsTemplateSubmission(template_name="truncated", template_type="richcard", client="tcl_promo", image_bytes=data)
    result = rcs_client.submit_rcs_template(submission)
    assert result.status == RcsSubmissionStatus.BLOCKED_ASPECT_RATIO
    assert not provider.calls


@pytest.mark.parametrize("upload_media", [False, True])
def test_excel_identical_carousel_media_has_distinct_provider_filenames(provider, tmp_path, monkeypatch, upload_media):
    import openpyxl
    from openpyxl.drawing.image import Image as SheetImage

    identifiers = [UUID(int=1), UUID(int=2)]
    upload_ids = iter(identifiers)
    monkeypatch.setattr(rcs_client, "uuid4", lambda: next(upload_ids))
    with SAMPLE.open(newline="") as stream:
        sample_rows = list(csv.DictReader(stream))
    row = sample_rows[0]
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(list(row))
    row["media_url"] = ""
    sheet.append(list(row.values()))
    for cell in ("E2", "F2"):
        sheet.add_image(SheetImage(io.BytesIO(image_bytes())), cell)
    path = tmp_path / "actual_sample_embedded.xlsx"
    workbook.save(path)
    submissions = load_rcs_from_excel(str(path), client="tcl_promo", upload_media=upload_media)
    submission = submissions[0]
    assert len(submission.carousel_cards) == 2
    assert [call[0] for call in provider.calls] == (["/upload", "/upload"] if upload_media else [])
    assert all(bool(card.get("fileName")) is upload_media for card in submission.carousel_cards)
    assert all(card["image_bytes"] == image_bytes() for card in submission.carousel_cards)
    result = rcs_client.submit_rcs_template(submission)
    assert result.status == RcsSubmissionStatus.SUBMITTED
    assert [call[0] for call in provider.calls] == ["/upload", "/upload", "/save"]
    assert [content for _, content in provider.media] == [image_bytes(), image_bytes()]
    uploaded_names = [name for name, _ in provider.media]
    assert len(set(uploaded_names)) == 2
    assert all(name.endswith(f"_{identifier.hex}.png") for name, identifier in zip(uploaded_names, identifiers, strict=True))
    save = json.loads(provider.calls[-1][1])
    assert [card["fileName"] for card in save["viTemplate"]["carouselCard"]] == uploaded_names
    assert all("mediaUrl" not in card for card in save["viTemplate"]["carouselCard"])


@pytest.mark.parametrize("image_cards", [(), (0,), (1,), (0, 1)])
@pytest.mark.parametrize("name_key", ["fileName", "file_name"])
def test_duplicate_existing_carousel_filenames_require_separate_media(provider, image_cards, name_key):
    cards = [{name_key: "existing-provider.png", "cardTitle": str(index)} for index in range(2)]
    for index in image_cards:
        cards[index].update(image_bytes=image_bytes(), image_filename="unchanged.png")
    sub = RcsTemplateSubmission(
        template_name="existing_media", template_type="carousel", client="tcl_promo", carousel_cards=cards,
    )
    result = rcs_client.submit_rcs_template(sub)
    if not image_cards:
        with pytest.raises(ValueError, match="unique provider fileNames"):
            _upload_and_bind_rcs_images([], [sub], client="tcl_promo")
        assert result.status == RcsSubmissionStatus.FAILED
        assert "unique provider fileNames" in result.error
        assert not provider.calls
        return
    assert result.status == RcsSubmissionStatus.SUBMITTED
    assert [call[0] for call in provider.calls] == ["/upload", "/save"]
    assert provider.media[0][1] == image_bytes()
    emitted = json.loads(provider.calls[-1][1])["viTemplate"]["carouselCard"]
    assert {card["fileName"] for card in emitted} == {"existing-provider.png", provider.media[0][0]}
    assert all(sub.carousel_cards[index]["image_bytes"] == image_bytes() for index in image_cards)


@pytest.mark.parametrize("upload_now", [False, True])
def test_provider_duplicate_media_response_never_reaches_save(provider, upload_now):
    provider.routes["/upload"] = (200, {"fileName": "reused-provider-name.png"})
    sub = RcsTemplateSubmission(
        template_name="duplicate_response", template_type="carousel", client="tcl_promo",
        carousel_cards=[{"cardTitle": "First"}, {"cardTitle": "Second"}],
    )
    media = [("same.png", image_bytes()), ("same.png", image_bytes())]
    if upload_now:
        with pytest.raises(ValueError, match="unique provider fileNames"):
            _upload_and_bind_rcs_images(media, [sub], client="tcl_promo")
    else:
        _upload_and_bind_rcs_images(media, [sub], client="tcl_promo", upload_now=False)
        result = rcs_client.submit_rcs_template(sub)
        assert result.status == RcsSubmissionStatus.FAILED
        assert "duplicate provider fileName" in result.error
    assert [call[0] for call in provider.calls] == ["/upload", "/upload"]
    assert [content for _, content in provider.media] == [image_bytes(), image_bytes()]


def test_cached_previews_do_not_collide_for_same_template_name():
    submissions = []
    for color in ("red", "blue"):
        sub = RcsTemplateSubmission(template_name="identical", template_type="richcard", client="tcl_promo")
        _upload_and_bind_rcs_images([("source.png", image_bytes(color))], [sub], client="tcl_promo", upload_now=False)
        submissions.append(sub)
    assert submissions[0].media_url != submissions[1].media_url
    assert all(sub.file_name is None for sub in submissions)
    assert len(list(Path("media_cache").iterdir())) == 2


def test_spatial_media_is_not_reassigned_to_another_row():
    first = RcsTemplateSubmission(template_name="first", template_type="richcard", client="tcl_promo")
    first._excel_row = 2
    second = RcsTemplateSubmission(template_name="second", template_type="richcard", client="tcl_promo")
    second._excel_row = 3
    _upload_and_bind_rcs_images([("image.png", image_bytes())], [first, second], client="tcl_promo", spatial_images={2: [("image.png", image_bytes())]}, upload_now=False)
    assert first.image_bytes
    assert second.image_bytes is None


@pytest.mark.parametrize("response", [
    {"status": "success"}, {"fileName": 123}, {"fileName": "null"},
    {"fileName": {}}, {"fileName": "  "}, {"status": "failed", "fileName": "not-accepted"},
])
def test_upload_failure_has_no_save_or_guessed_media_fallback(provider, response):
    provider.routes["/upload"] = (200, response)
    sub = RcsTemplateSubmission(template_name="upload_failure", template_type="richcard", client="tcl_promo", image_bytes=image_bytes())
    result = rcs_client.submit_rcs_template(sub)
    assert result.status == RcsSubmissionStatus.FAILED
    assert [call[0] for call in provider.calls] == ["/upload"]
    assert sub.file_name is None


@pytest.mark.parametrize("dimensions", [(1160, 720), (1800, 720)])
def test_documented_short_carousel_dimensions_are_accepted(dimensions):
    stream = io.BytesIO()
    Image.new("RGB", dimensions).save(stream, format="PNG")
    assert check_rcs_image_aspect_ratio(stream.getvalue(), "carousel")[0]


def test_explicit_cta_type_is_not_overridden_by_unrelated_fields():
    reply = _build_suggestions_from_row({"button_type": "REPLY", "button_text": "Confirm", "button_url": "https://example.test", "button_phone": "+919999999999"})
    assert reply == [{"suggestionType": "reply", "text": "Confirm", "postbackData": "Confirm"}]
    link = _build_suggestions_from_row({"button_type": "URL", "button_text": "Open", "button_url": "https://example.test", "button_phone": "+919999999999"})
    assert link[0]["suggestionType"] == "url_action"


def test_http200_auth_error_cannot_be_misclassified_as_duplicate(provider):
    provider.routes["/save"] = (200, {"status": "error", "errorCode": "401", "message": "Duplicate authentication session"})
    result = rcs_client.submit_rcs_template(text_submission())
    assert result.status == RcsSubmissionStatus.FAILED
    assert not result.outcome_uncertain
    assert result.auth_refused
    assert len(provider.calls) == 1


@pytest.mark.parametrize("response", [
    {"id": "not-enough", "status": {}},
    {"id": "not-enough", "success": "maybe"},
    {"id": "not-enough", "data": []},
])
def test_malformed_success_envelope_is_ambiguous(provider, response):
    provider.routes["/save"] = (200, response)
    result = rcs_client.submit_rcs_template(text_submission())
    assert result.status == RcsSubmissionStatus.FAILED
    assert result.outcome_uncertain
    assert result.provider_ref_id is None


@pytest.mark.parametrize("kind", ["rich_card", "RICH_CARD_STANDALONE", "richcard"])
def test_rich_card_type_aliases_do_not_silently_become_text(kind):
    submission = load_rcs_from_list([{
        "template_name": "explicit_card", "template_type": kind,
        "card_title": "Offer", "body": "Customer offer",
    }], client="tcl_promo")[0]
    assert submission.template_type == "richcard"


def test_unknown_template_type_is_rejected_before_submission(provider):
    with pytest.raises(ValueError, match="Unsupported RCS template type"):
        load_rcs_from_list([{
            "template_name": "wrong_type", "template_type": "richcrad", "body": "Customer offer",
        }], client="tcl_promo")
    assert provider.calls == []


@pytest.mark.parametrize("http_status", [401, 403, 500])
def test_upload_only_definitive_auth_decline_sets_refusal(provider, http_status):
    provider.routes["/upload"] = (http_status, {"error": "Provider declined request"})
    sub = RcsTemplateSubmission(template_name="upload_auth", template_type="richcard", client="tcl_promo", image_bytes=image_bytes())
    result = rcs_client.submit_rcs_template(sub)
    assert result.status == RcsSubmissionStatus.FAILED
    assert result.auth_refused is (http_status in (401, 403))
    assert not result.outcome_uncertain
    assert [call[0] for call in provider.calls] == ["/upload"]


@pytest.fixture
def authenticated_provider(provider, monkeypatch):
    import jwt

    key = "local-rcs-credential-regression-only-signing-key-0123456789abcdef"
    token = jwt.encode({"sub": "tcl_promo", "exp": 4000000000}, key, algorithm="HS256")
    original_post = provider.do_POST

    def authenticated_post(handler):
        authorization = handler.headers.get("Authorization", "")
        try:
            scheme, supplied_token = authorization.split(" ", 1)
            claims = jwt.decode(supplied_token, key, algorithms=["HS256"])
            authorized = scheme.lower() == "bearer" and claims.get("sub") == "tcl_promo"
        except (ValueError, jwt.InvalidTokenError):
            authorized = False
        if authorized:
            return original_post(handler)
        handler.rfile.read(int(handler.headers.get("Content-Length", 0)))
        handler.send_response(401)
        handler.send_header("Content-Type", "application/json")
        handler.end_headers()
        handler.wfile.write(b'{"error": "Invalid credentials"}')

    monkeypatch.setattr(provider, "do_POST", authenticated_post)
    provider.routes["/inventory"] = (200, {"templateInfo": [{"name": "Authenticated offer"}]})
    return provider, token


@pytest.mark.parametrize("paste_format", ["{}", "Bearer {}", "Authorization: Bearer {}"])
def test_valid_rcs_token_copied_from_devtools_authenticates(authenticated_provider, monkeypatch, paste_format):
    provider, token = authenticated_provider
    monkeypatch.setenv("TCL_PROMO_RCS_AUTH_TOKEN", paste_format.format(token))
    templates = rcs_client.fetch_rcs_templates(client="tcl_promo")
    assert templates == [{"name": "Authenticated offer"}]
    assert [call[0] for call in provider.calls] == ["/inventory"]


@pytest.mark.parametrize("valid", [True, False])
def test_rcs_connection_checks_entered_token_without_replacing_saved_credentials(
    authenticated_provider, monkeypatch, provision_user, valid,
):
    import os
    import api
    from fastapi.testclient import TestClient

    _, token = authenticated_provider
    _, headers = provision_user(tenant="tata")
    monkeypatch.setattr(api, "_load_env_file", lambda: None)
    supplied = f"Authorization: Bearer {token}" if valid else "invalid-entered-token"
    response = TestClient(api.app, headers=headers).post("/api/test-credentials", json={
        "account": "tcl_promo", "channel": "rcs",
        "rcs_auth_token": supplied, "rcs_bot_id": "Uv9tdd0KNADbq3pX",
    })
    assert response.status_code == 200
    result = response.json()
    assert result["ok"] is valid, result["message"]
    if valid:
        assert result["template_count"] == 1
    else:
        assert "401" in result["message"]
    assert os.environ["TCL_PROMO_RCS_AUTH_TOKEN"] == "local-test-token"

def test_rcs_connection_accepts_token_in_lounge_cookie_field(
    authenticated_provider, monkeypatch, provision_user,
):
    import os
    import api
    from fastapi.testclient import TestClient

    _, token = authenticated_provider
    _, headers = provision_user(tenant="tata")
    monkeypatch.setattr(api, "_load_env_file", lambda: None)
    response = TestClient(api.app, headers=headers).post("/api/test-credentials", json={
        "account": "tcl_promo", "channel": "rcs",
        "lounge_cookie": f"Bearer {token}", "rcs_bot_id": "Uv9tdd0KNADbq3pX",
    })
    assert response.status_code == 200
    result = response.json()
    assert result["ok"] is True
    assert result["template_count"] == 1


def test_rcs_connection_refuses_cross_tenant_credentials_before_contacting_provider(
    authenticated_provider, monkeypatch, provision_user,
):
    import api
    from fastapi.testclient import TestClient

    provider, token = authenticated_provider
    _, headers = provision_user(tenant="bajaj")
    monkeypatch.setattr(api, "_load_env_file", lambda: None)
    response = TestClient(api.app, headers=headers).post("/api/test-credentials", json={
        "account": "tcl_promo", "channel": "rcs", "rcs_auth_token": token,
    })
    assert response.status_code == 403
    assert provider.calls == []


def test_saved_rcs_header_paste_authenticates_inventory_without_changing_another_company(
    authenticated_provider, monkeypatch, provision_user,
):
    import os
    import api
    from fastapi.testclient import TestClient

    _, token = authenticated_provider
    _, headers = provision_user(tenant="tata")
    monkeypatch.setenv("BAJAJ_RCS_AUTH_TOKEN", "bajaj-only-synthetic-token")
    response = TestClient(api.app, headers=headers).put("/api/credentials", json={
        "account": "tcl_promo", "channel": "rcs",
        "rcs_auth_token": f"Authorization: Bearer {token}",
    })
    assert response.status_code == 200
    assert rcs_client.fetch_rcs_templates(client="tcl_promo") == [{"name": "Authenticated offer"}]
    assert os.environ["BAJAJ_RCS_AUTH_TOKEN"] == "bajaj-only-synthetic-token"
    from portal_sessions import load_session
    assert load_session("tcl_promo", "rcs")["bearer_token"] == token
    assert load_session("bajaj", "rcs") is None



