from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from pathlib import Path

import gspread
from google.oauth2.service_account import Credentials
from openpyxl.utils.cell import get_column_letter

from app.config.settings import atomic_private_write, spreadsheet_identity
from app.models.report import CampaignMetrics, CampaignRow
from app.services.excel_service import ExcelService, WorkbookValidationError
from app.utils.excel_utils import (
    normalize_campaign_type,
    normalize_channel,
    parse_optional_number,
    parse_campaign_date,
    parse_tracking_range,
)


SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
]


def previous_completed_week(reference_date: date | None = None) -> tuple[date, date]:
    """Return the previous Monday-through-Sunday period."""
    reference_date = reference_date or date.today()
    start = reference_date - timedelta(days=reference_date.weekday() + 7)
    return start, start + timedelta(days=6)

def campaign_identity(row: CampaignRow) -> tuple:
    return (row.campaign_date, row.brand.casefold(), row.channel, row.campaign_type,
            row.campaign_id, row.campaign_name, row.start_date, row.end_date)


def has_complete_metrics(row: CampaignRow) -> bool:
    required = [row.existing_unique_users, row.existing_revenue]
    if row.campaign_type in {"Online", "Overall"}:
        required.extend((row.existing_online_unique_users, row.existing_online_revenue))
    if row.campaign_type in {"Offline", "Overall"}:
        required.extend((row.existing_offline_unique_users, row.existing_offline_revenue))
    return row.campaign_type in {"Online", "Offline", "Overall"} and all(value is not None for value in required)


async def finish_thread_call(function, *arguments):
    """A cancelled Google RPC must finish before another job may write."""
    task = asyncio.create_task(asyncio.to_thread(function, *arguments))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


_EMAIL_COLUMNS = {
    "send date": "Date",
    "brand": "Brand",
    "campaign name": "Campaign Name",
    "track goal": "Track Goals for",
    "campaign purchased customers online ( click through conversion )": "Campaign Purchased Customers - Online",
    "revenue online ( click through conversion )": "Influenced Revenue - Online",
}


class GoogleSheetService:
    INPUT_HEADERS = (
        "Date",
        "Channel",
        "Brand",
        "Campaign Name",
        "Campaign Channel Type",
        "Track Goals for",
        "Campaign ID",
    )

    def __init__(self, credential_file: Path, credential_json: str = ""):
        self.credential_file = credential_file
        self.credential_info = None
        self.credential_error = None
        self._client_instance = None
        self._worksheet_cache = {}
        try:
            if credential_json:
                payload = json.loads(credential_json)
            elif credential_file.exists():
                payload = json.loads(credential_file.read_text())
            else:
                payload = None
            if payload is not None:
                self._validate_credentials(payload)
                self.credential_info = payload
        except (OSError, ValueError, TypeError, KeyError):
            self.credential_error = "Google credentials are invalid; an administrator must install a valid service-account key"

    @staticmethod
    def _validate_credentials(payload) -> None:
        if not isinstance(payload, dict) or payload.get("type") != "service_account":
            raise WorkbookValidationError("This is not a Google service-account key")
        if payload.get("token_uri") not in {
            "https://oauth2.googleapis.com/token", "https://accounts.google.com/o/oauth2/token",
        } or payload.get("universe_domain", "googleapis.com") != "googleapis.com":
            raise WorkbookValidationError("Use an official Google service-account key with Google's token endpoint")
        required = {"client_email", "private_key", "token_uri", "project_id"}
        if any(not payload.get(key) for key in required):
            raise WorkbookValidationError("The Google service-account key is incomplete")
        try:
            Credentials.from_service_account_info(payload, scopes=SCOPES)
        except (ValueError, TypeError) as exc:
            raise WorkbookValidationError("Google service-account key could not be validated") from exc

    @property
    def configured(self) -> bool:
        return self.credential_info is not None and self.credential_error is None

    def service_account_email(self) -> str | None:
        if not self.configured:
            return None
        try:
            payload = self.credential_info or json.loads(self.credential_file.read_text())
            return payload.get("client_email")
        except (OSError, ValueError):
            return None

    def install_credentials(self, content: bytes) -> str:
        if len(content) > 128 * 1024:
            raise WorkbookValidationError("Google credential file is unexpectedly large")
        try:
            payload = json.loads(content)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WorkbookValidationError("Choose a valid Google service-account JSON file") from exc
        self._validate_credentials(payload)
        atomic_private_write(self.credential_file, content)
        self.credential_info = payload
        self.credential_error = None
        self._client_instance = None
        self._worksheet_cache.clear()
        return str(payload["client_email"])

    def _client(self):
        if self.credential_error:
            raise WorkbookValidationError(self.credential_error)
        if not self.configured:
            raise WorkbookValidationError(
                f"Google service-account file not found at {self.credential_file}. "
                "Add the JSON key and share the Google Sheet with its client_email."
            )
        if self._client_instance is not None:
            return self._client_instance
        if self.credential_info is not None:
            credentials = Credentials.from_service_account_info(self.credential_info, scopes=SCOPES)
        else:
            credentials = Credentials.from_service_account_file(self.credential_file, scopes=SCOPES)
        self._client_instance = gspread.authorize(credentials)
        self._client_instance.set_timeout((10, 45))
        return self._client_instance

    def _worksheet(self, spreadsheet_id: str, worksheet_name: str):
        key = (spreadsheet_id, worksheet_name)
        if key not in self._worksheet_cache:
            self._worksheet_cache[key] = (
                self._client().open_by_key(spreadsheet_id).worksheet(worksheet_name)
            )
        return self._worksheet_cache[key]

    @staticmethod
    def spreadsheet_id(value: str) -> str:
        return spreadsheet_identity(value)

    def connect_sync(
        self,
        url: str,
        worksheet_name: str,
        warning_sent_date_from: date | None = None,
        warning_sent_date_to: date | None = None,
    ):
        try:
            spreadsheet = self._client().open_by_key(self.spreadsheet_id(url))
        except PermissionError as exc:
            email = self.service_account_email() or "the service-account email shown in the app"
            raise WorkbookValidationError(
                "Google denied access to this spreadsheet. Open the sheet, click Share, "
                f"add {email} as an Editor, then try Connect sheet again."
            ) from exc
        except gspread.SpreadsheetNotFound as exc:
            raise WorkbookValidationError(
                "The spreadsheet was not found. Check that the Google Sheet URL is correct "
                "and that it has been shared with the service account."
            ) from exc
        try:
            worksheet = spreadsheet.worksheet(worksheet_name)
        except gspread.WorksheetNotFound as exc:
            raise WorkbookValidationError(f"Worksheet {worksheet_name!r} was not found") from exc
        no_brief_brands: set[str] = set()
        rows, warnings = self._read_worksheet(
            worksheet, warning_sent_date_from, warning_sent_date_to,
            no_brief_brands=no_brief_brands, email=worksheet_name == "Email",
        )
        return spreadsheet, worksheet, rows, warnings, no_brief_brands

    async def connect(
        self,
        url: str,
        worksheet_name: str,
        warning_sent_date_from: date | None = None,
        warning_sent_date_to: date | None = None,
    ):
        return await finish_thread_call(
            self.connect_sync,
            url,
            worksheet_name,
            warning_sent_date_from,
            warning_sent_date_to,
        )

    @staticmethod
    def _headers(header_row, *, email: bool = False) -> dict[str, int]:
        headers = {}
        required = set(_EMAIL_COLUMNS.values()) if email else ExcelService.REQUIRED_HEADERS
        for column, value in enumerate(header_row, start=1):
            header = str(value or "").strip()
            if email:
                header = _EMAIL_COLUMNS.get(" ".join(header.casefold().split()), "")
            if not header:
                continue
            if header in headers and header in required:
                raise WorkbookValidationError("Duplicate required column: " + header)
            headers[header] = column
        missing = sorted(required - headers.keys())
        if missing:
            raise WorkbookValidationError("Missing required columns: " + ", ".join(missing))
        return headers

    def _read_worksheet(
        self,
        worksheet,
        warning_sent_date_from: date | None = None,
        warning_sent_date_to: date | None = None,
        *,
        no_brief_brands: set[str] | None = None,
        email: bool = False,
    ) -> tuple[list[CampaignRow], list[str]]:
        values = worksheet.get("A:AF", value_render_option="FORMATTED_VALUE")
        return self._parse_values(
            values, warning_sent_date_from, warning_sent_date_to, no_brief_brands=no_brief_brands, email=email,
        )

    def _parse_values(
        self, values, warning_sent_date_from: date | None = None,
        warning_sent_date_to: date | None = None, *, start_row: int = 2,
        no_brief_brands: set[str] | None = None,
        email: bool = False,
    ) -> tuple[list[CampaignRow], list[str]]:
        if not values:
            raise WorkbookValidationError("Google Sheet is empty")
        headers = self._headers(values[0], email=email)
        campaigns, warnings = [], []

        def cell(row, header):
            index = headers.get(header)
            return row[index - 1] if index is not None and index <= len(row) else ""

        for row_number, row in enumerate(values[1:], start=start_row):
            input_values = {
                header: str(cell(row, header) or "").strip()
                for header in self.INPUT_HEADERS
            }
            if not any(input_values.values()):
                continue
            if email:
                input_values["Channel"] = "Email"
                input_values["Campaign Channel Type"] = "Online"
            goal = input_values["Track Goals for"]
            if (no_brief_brands is not None and input_values["Brand"]
                    and (goal.casefold() == "no brief" or (email and not goal))):
                no_brief_brands.add(input_values["Brand"])
            raw_date = cell(row, "Date")
            warning_in_scope = True
            if warning_sent_date_from and warning_sent_date_to:
                try:
                    warning_date = parse_campaign_date(raw_date)
                    warning_in_scope = (
                        warning_sent_date_from
                        <= warning_date
                        <= warning_sent_date_to
                    )
                except (ValueError, TypeError, OverflowError):
                    # A row without a usable sent date cannot be assigned to the
                    # requested weekly problem window.
                    warning_in_scope = False
            blank_headers = [
                header for header, value in input_values.items()
                if not value and (header != "Campaign ID" or input_values["Channel"].casefold() != "email")
            ]
            if blank_headers:
                if warning_in_scope:
                    warnings.append(
                        f"Row {row_number}: blank required cell(s): "
                        + ", ".join(blank_headers)
                    )
                continue
            campaign_id = input_values["Campaign ID"]
            try:
                campaign_date = parse_campaign_date(raw_date)
                brand = input_values["Brand"]
                channel = normalize_channel(input_values["Channel"])
                campaign_type = normalize_campaign_type(input_values["Campaign Channel Type"])
                tracking_goal = cell(row, "Track Goals for")
                if not email and brand.casefold() == "crocs" and goal.casefold() == "no brief":
                    start_date, end_date = campaign_date, campaign_date + timedelta(days=6)
                else:
                    start_date, end_date = parse_tracking_range(tracking_goal, campaign_date)
                metric_value = lambda header: parse_optional_number(cell(row, header))
                online_users = metric_value("Campaign Purchased Customers - Online")
                online_revenue = metric_value("Influenced Revenue - Online")
                campaigns.append(CampaignRow(
                    excel_row=row_number,
                    campaign_date=campaign_date,
                    brand=brand,
                    channel=channel,
                    campaign_type=campaign_type,
                    campaign_id=campaign_id,
                    campaign_name=cell(row, "Campaign Name").strip(),
                    tracking_goal=tracking_goal,
                    start_date=start_date,
                    end_date=end_date,
                    existing_unique_users=online_users if email else metric_value("Campaign Purchased Customers"),
                    existing_revenue=online_revenue if email else metric_value("Influenced Revenue"),
                    existing_online_unique_users=online_users,
                    existing_offline_unique_users=metric_value("Campaign Purchased Customers - Offline"),
                    existing_online_revenue=online_revenue,
                    existing_offline_revenue=metric_value("Influenced Revenue - Offline"),
                ))
            except (ValueError, TypeError, OverflowError) as exc:
                if warning_in_scope:
                    warnings.append(f"Row {row_number}: {exc}")
        if not campaigns:
            raise WorkbookValidationError("No processable campaign rows were found")
        return campaigns, warnings

    async def read_campaigns(
        self, spreadsheet_id: str, worksheet_name: str,
        warning_sent_date_from: date | None = None, warning_sent_date_to: date | None = None,
    ):
        def read():
            sheet = self._worksheet(spreadsheet_id, worksheet_name)
            return self._read_worksheet(sheet, warning_sent_date_from, warning_sent_date_to, email=worksheet_name == "Email")
        return await finish_thread_call(read)

    async def write_metrics(
        self, spreadsheet_id: str, worksheet_name: str, row: CampaignRow, metrics: CampaignMetrics,
        *, overwrite_existing: bool = False,
    ) -> CampaignRow | None:
        """Return a preserved row, or None after writing. Recheck inputs immediately before the write."""
        email = worksheet_name == "Email"
        values = ExcelService.metric_values(row.campaign_type, metrics)
        if email:
            # These are click-through columns, not the separate MoEngage dashboard totals.
            values = {key: values[key] for key in (
                "Campaign Purchased Customers - Online", "Influenced Revenue - Online",
            )}
        def write():
            worksheet = self._worksheet(spreadsheet_id, worksheet_name)
            header_rows = worksheet.get("A1:AF1", value_render_option="FORMATTED_VALUE")
            if not header_rows:
                raise WorkbookValidationError("Google Sheet is empty")
            headers = self._headers(header_rows[0], email=email)
            current_values = worksheet.get(f"A{row.excel_row}:AF{row.excel_row}", value_render_option="FORMATTED_VALUE")
            if len(current_values) != 1:
                raise WorkbookValidationError("The campaign row moved or was deleted; reconnect and preview before rerunning")
            current, _ = self._parse_values([header_rows[0], current_values[0]], start_row=row.excel_row, email=email)
            if len(current) != 1 or campaign_identity(current[0]) != campaign_identity(row):
                raise WorkbookValidationError("Campaign inputs changed during attribution; no metrics were written. Reconnect and preview again")
            if not overwrite_existing and has_complete_metrics(current[0]):
                return current[0]
            worksheet.batch_update(
                [
                    {"range": f"{get_column_letter(headers[header])}{row.excel_row}", "values": [[value]]}
                    for header, value in values.items()
                ],
                value_input_option="USER_ENTERED",
            )
        return await finish_thread_call(write)
