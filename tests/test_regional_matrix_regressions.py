import pytest
import openpyxl

from sms_brief import parse_brief
from briefing_parser import extract_and_strip_cta


@pytest.mark.parametrize("title", ["GC", "Retention", "Unfamiliar campaign"])
@pytest.mark.parametrize("blank", [None, "", "  "])
def test_sms_variants_stop_at_next_language_and_channel(tmp_path, title, blank):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = title
    sheet.append(["Lang", "SMS", blank, "Lang", "PN", blank])
    sheet.append(["Hindi", "पहला ग्राहक संदेश और ऑफर", "दूसरा ग्राहक संदेश और ऑफर", "English", "Push notification copy", "Another push notification"])
    sheet.append(["Lang", "WA", blank, "Lang", "SMS", blank])
    sheet.append(["Hindi", "WhatsApp customer message", "Another WhatsApp message", "English", "First SMS customer message", "Second SMS customer message"])
    path = tmp_path / "brief.xlsx"
    workbook.save(path)
    result = parse_brief(str(path), path.name)
    assert {(item["cell"], item["language"]) for item in result["candidates"]} == {
        ("B2", "Hindi"), ("C2", "Hindi"), ("E4", "English"), ("F4", "English")
    }


@pytest.mark.parametrize("line,label", [
    ("CTA: Unlock Priority Funds <Link>", "Unlock Priority Funds"),
    ("CTA Unlock my Offer <link>", "Unlock my Offer"),
    ("CTA- {Apply Instantly} <link>", "Apply Instantly"),
    ("CTA: Discover My Offer", "Discover My Offer"),
    ("CTA Button: अभी आवेदन करें [link]", "अभी आवेदन करें"),
    ("CTA: Apply Now https://example.com/apply", "Apply Now"),
])
def test_regional_explicit_cta_retains_label(line, label):
    body = "नमस्ते, आपके लिए खास ऑफर उपलब्ध है।"
    clean, button, url, footer = extract_and_strip_cta(f"{body}\n{line}\nT&Cs लागू")
    assert button == label
    assert clean == f"{body}\nT&Cs लागू"
    assert url == ("https://example.com/apply" if "example.com" in line else "https://www.tatacapital.com/")
    assert footer is None
