"""Deterministic worker regressions. No real accounts, Google RPCs or campaigns.

Run from Backend with python -m unittest discover -s tests -p 'test_*.py'.
The private key below is generated afresh for validation tests, never a deployed key.
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from openpyxl import Workbook
from openpyxl.utils.cell import range_boundaries
from pydantic import ValidationError

# Never read operator/deployment credentials or persistent state while importing tests.
with tempfile.TemporaryDirectory() as import_directory, patch.dict(os.environ, {
    "APPAREL_ATTRIBUTION_STORAGE_DIR": import_directory,
    "APPAREL_GOOGLE_SERVICE_ACCOUNT_JSON": "", "APPAREL_GOOGLE_SERVICE_ACCOUNT_FILE": "",
    "APPAREL_GOOGLE_SPREADSHEET_URL": "", "APPAREL_GOOGLE_WORKSHEET_NAME": "Mastersheet",
}):
    from app import main as worker_main
    from app.api import routes
    from app.config.settings import (
        Settings,
        spreadsheet_identity,
        strong_token,
        validate_ui_config,
    )
    from app.core import dependencies
    from app.core.local_storage import private_directory, private_file, worker_storage_lock
    from app.main import app
    from app.models.report import CampaignMetrics, JobState, ReportJob, RowResult, SheetConnection
    from app.schemas.report_schema import SetupRequest, StartJobRequest
    from app.services.excel_service import ExcelService
    from app.services.google_sheet_service import GoogleSheetService, finish_thread_call
    from app.services.moengage_service import MoEngageError, MoEngageService
    from app.services.report_service import ReportService
    from app.utils.excel_utils import parse_tracking_range


TOKEN = "7aP9!xD3#uF6@qR1$sT8%vW2&yZ5*bC0"
SHEET_ID = "approved_apparel_sheet_identity_1234567890"
SHEET_URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit"
UI = {"workspace_map": {"Aldo": "AL_IN"}}


def assert_private_path(test, path: Path, *, directory: bool = False):
    if os.name != "nt":
        test.assertEqual(path.stat().st_mode & 0o777, 0o700 if directory else 0o600)
        return
    # Query the actual Windows DACL, not chmod's read-only flag. PowerShell is
    # included in Windows 10/11; no profile or operator configuration is loaded.
    script = """
    $acl = Get-Acl -LiteralPath $env:APPAREL_TEST_ACL_PATH
    $rules = @($acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier]) | ForEach-Object {
        @{sid=$_.IdentityReference.Value; allow=($_.AccessControlType -eq 'Allow'); inherited=$_.IsInherited; full=($_.FileSystemRights -eq 'FullControl')}
    })
    @{protected=$acl.AreAccessRulesProtected; owner=$acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value; rules=$rules} | ConvertTo-Json -Depth 3 -Compress
    """
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "APPAREL_TEST_ACL_PATH": str(path)},
        check=True, capture_output=True, text=True, timeout=15,
    )
    acl = json.loads(result.stdout)
    test.assertTrue(acl["protected"])
    test.assertEqual({rule["sid"] for rule in acl["rules"]}, {acl["owner"], "S-1-5-18"})
    test.assertTrue(all(rule["allow"] and rule["full"] and not rule["inherited"] for rule in acl["rules"]))


class LocalStorageRegressionTests(unittest.TestCase):
    def test_private_helpers_create_without_truncating_and_restrict_existing_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "private"
            private_directory(directory)
            path = directory / "secret.bin"
            private_file(path)
            path.write_bytes(b"synthetic private bytes")
            if os.name != "nt":
                directory.chmod(0o755)
                path.chmod(0o644)
            private_directory(directory)
            private_file(path)
            self.assertEqual(path.read_bytes(), b"synthetic private bytes")
            assert_private_path(self, directory, directory=True)
            assert_private_path(self, path)

    def test_second_process_refused_and_lock_released_after_success_and_error(self):
        child = (
            "import sys; from pathlib import Path; "
            "from app.core.local_storage import worker_storage_lock\n"
            "try:\n"
            " with worker_storage_lock(Path(sys.argv[1])): pass\n"
            "except RuntimeError:\n"
            " sys.exit(23)\n"
        )
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            def attempt():
                return subprocess.run(
                    [sys.executable, "-c", child, folder],
                    check=False, capture_output=True, timeout=15,
                ).returncode
            with worker_storage_lock(directory):
                self.assertEqual(attempt(), 23)
            self.assertEqual(attempt(), 0)
            with self.assertRaisesRegex(ValueError, "synthetic failure"):
                with worker_storage_lock(directory):
                    raise ValueError("synthetic failure")
            self.assertEqual(attempt(), 0)

    def test_lifespan_rejected_worker_never_shuts_down_owner_and_shutdown_errors_release_lock(self):
        async def scenario(directory):
            shutdown = AsyncMock()
            configured = Settings(storage_dir=directory, machine_token=TOKEN)
            with patch.object(worker_main, "settings", configured), patch.object(
                worker_main, "get_report_service", return_value=SimpleNamespace(shutdown=shutdown),
            ):
                async with worker_main.lifespan(app):
                    with self.assertRaisesRegex(RuntimeError, "Only one worker"):
                        async with worker_main.lifespan(app):
                            self.fail("second worker admitted")
                    shutdown.assert_not_awaited()
                self.assertEqual(shutdown.await_count, 1)
                shutdown.side_effect = RuntimeError("synthetic shutdown failure")
                with self.assertRaisesRegex(RuntimeError, "synthetic shutdown failure"):
                    async with worker_main.lifespan(app):
                        pass
                with worker_storage_lock(directory):
                    pass
        with tempfile.TemporaryDirectory() as folder:
            asyncio.run(scenario(Path(folder)))


class WorksheetFixture:
    def __init__(self):
        self.sheet = Workbook().active
        self.sheet.title = "Mastersheet"
        self.headers = list(ExcelService.INPUT_HEADERS) + [
            "Campaign Purchased Customers", "Campaign Purchased Customers - Online",
            "Campaign Purchased Customers - Offline", "Influenced Revenue",
            "Influenced Revenue - Online", "Influenced Revenue - Offline",
        ]
        self.sheet.append(self.headers)
        self.sheet.append(["01/08/2026", "WhatsApp", "Aldo", "Completed", "Online", "1 Aug", "complete", 7, 7, "", 450, 450, ""])
        self.sheet.append(["01/08/2026", "SMS", "Aldo", "Incomplete", "Overall", "1 Aug", "incomplete", "", "", "", "", "", ""])
        self.sheet["AA2"] = "unrelated customer data"
        self.writes = []

    def get(self, cell_range, **_kwargs):
        if cell_range == "A:AF":
            return list(self.sheet.iter_rows(max_col=32, values_only=True))
        left, top, right, bottom = range_boundaries(cell_range)
        return list(self.sheet.iter_rows(min_row=top, max_row=bottom, min_col=left, max_col=right, values_only=True))

    def batch_update(self, updates, **_kwargs):
        self.writes.append(updates)
        for update in updates:
            self.sheet[update["range"]] = update["values"][0][0]


class WorkerRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Fresh synthetic RSA key validates the real google-auth parser without a network call.
        result = subprocess.run([
            "openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
        ], check=True, capture_output=True)
        cls.key = json.dumps({
            "type": "service_account", "project_id": "synthetic-test-project",
            "client_email": "test@synthetic-test-project.iam.gserviceaccount.com",
            "private_key": result.stdout.decode(), "token_uri": "https://oauth2.googleapis.com/token",
        }).encode()

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.directory = Path(self.folder.name)
        self.settings = Settings(
            storage_dir=self.directory, machine_token=TOKEN,
            google_service_account_file=self.directory / "google-service-account.json",
            google_spreadsheet_url=SHEET_URL, moengage_ui_config=json.loads(json.dumps(UI)),
        )
        self.service = ReportService(self.settings)
        self.service.moengage.status = AsyncMock(return_value=("connected", "HTTP session verified"))
        self.service.google.install_credentials(self.key)
        self.worksheet = WorksheetFixture()
        self.service.google._worksheet_cache[(SHEET_ID, "Mastersheet")] = self.worksheet
        rows, _ = self.service.google._read_worksheet(self.worksheet)
        self.connection = SheetConnection(
            "connection", SHEET_ID, SHEET_URL, "Synthetic sheet", "Mastersheet", len(rows),
            ["Aldo"], ["WhatsApp", "SMS"], ["Online", "Overall"], [date(2026, 8, 1)], [], campaigns=rows,
        )
        self.service.sheet_connections[self.connection.id] = self.connection
        app.dependency_overrides[dependencies.get_report_service] = lambda: self.service
        self.token_patch = patch.object(dependencies.settings, "machine_token", TOKEN)
        self.token_patch.start()
        self.client = TestClient(app)
        self.headers = {"X-Apparel-Attribution-Token": TOKEN, "X-Apparel-Actor": "verified-id|operator@corporate.test"}

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()
        self.token_patch.stop()
        self.folder.cleanup()

    def test_private_routes_require_exact_machine_token_and_public_health_is_minimal(self):
        self.assertEqual(self.client.get("/healthz").json(), {"status": "ok"})
        for path in ["/api/health", "/api/google/config", "/api/setup", "/api/jobs", "/api/moengage/session"]:
            self.assertEqual(self.client.get(path).status_code, 401)
            self.assertEqual(self.client.get(path, headers={"X-Apparel-Attribution-Token": TOKEN + "wrong"}).status_code, 401)
        self.assertEqual(self.client.get("/api/google/config", headers=self.headers).status_code, 200)
        for path in ["/", "/docs", "/redoc", "/openapi.json", "/api/upload", "/assets/anything"]:
            self.assertEqual(self.client.get(path, headers=self.headers).status_code, 404)
        with patch.object(dependencies.settings, "machine_token", ""):
            self.assertEqual(self.client.get("/api/google/config", headers=self.headers).status_code, 503)
        self.assertFalse(strong_token("a" * 40))
        self.assertFalse(strong_token("0123456789abcdef" * 3))
        self.assertTrue(strong_token(TOKEN))

    def test_verified_actor_and_safe_config_no_password_or_upload_routes(self):
        unaudited = self.client.put("/api/setup", json={"spreadsheet_url": SHEET_URL, "worksheet_name": "Mastersheet", "ui_config": UI}, headers={"X-Apparel-Attribution-Token": TOKEN})
        self.assertEqual(unaudited.status_code, 400)
        with self.assertRaises(ValidationError):
            StartJobRequest(upload_id="workbook", brands=["Aldo"], channels=["SMS"], sent_date="2026-08-01")
        with self.assertRaises(ValidationError):
            StartJobRequest(sheet_connection_id="connection", brands=[" "], channels=["SMS"], sent_date="2026-08-01")
        with self.assertRaises(ValidationError):
            StartJobRequest(sheet_connection_id="connection", brands=["Aldo"], channels=["SMS"], sent_date_from="2025-01-01", sent_date_to="2026-08-01")

    def test_setup_persists_restart_and_upload_does_not_override_sealed_key(self):
        changed_url = SHEET_URL.replace(SHEET_ID, "updated_approved_identity_123456789012345")
        response = self.client.put("/api/setup", headers=self.headers, json={
            "spreadsheet_url": changed_url, "worksheet_name": "Approved Apparel – परीक्षण", "ui_config": UI,
        })
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("private_key", response.text)
        assert_private_path(self, self.settings.setup_path)
        with patch.dict(os.environ, {
            "APPAREL_ATTRIBUTION_STORAGE_DIR": str(self.directory),
            "APPAREL_GOOGLE_SERVICE_ACCOUNT_JSON": "", "APPAREL_GOOGLE_SERVICE_ACCOUNT_FILE": "",
            "APPAREL_GOOGLE_SPREADSHEET_URL": SHEET_URL, "APPAREL_GOOGLE_WORKSHEET_NAME": "Old value",
        }):
            restored = Settings.from_env()
        self.assertEqual(restored.google_spreadsheet_url, changed_url)
        self.assertEqual(restored.google_worksheet_name, "Approved Apparel – परीक्षण")
        self.assertEqual(restored.moengage_ui_config, UI)
        restored_service = ReportService(restored)
        self.assertTrue(restored_service.google.configured)
        self.assertEqual(restored_service.google.service_account_email(), "test@synthetic-test-project.iam.gserviceaccount.com")
        assert_private_path(self, restored.google_service_account_file)
        self.settings.sealed_google_credentials = True
        before = self.settings.google_service_account_file.read_bytes()
        rejected = self.client.post("/api/google/credentials", headers=self.headers, files={"credential": ("credential.json", self.key, "application/json")})
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(self.settings.google_service_account_file.read_bytes(), before)

    def test_setup_save_and_google_upload_keep_old_state_when_protection_or_write_fails(self):
        self.settings.persist_setup(SHEET_URL, "Mastersheet", UI)
        setup_before = self.settings.setup_path.read_bytes()
        credential_before = self.settings.google_service_account_file.read_bytes()
        memory_before = dict(self.service.google.credential_info)
        replacement = json.loads(self.key)
        replacement["client_email"] = "replacement@synthetic-test-project.iam.gserviceaccount.com"
        replacement = json.dumps(replacement).encode()
        for target in [
            "app.config.settings.private_directory",
            "app.config.settings.private_file",
            "app.config.settings.os.fsync",
            "pathlib.Path.replace",
        ]:
            with self.subTest(target=target), patch(target, side_effect=PermissionError("synthetic storage failure")):
                saved = self.client.put("/api/setup", headers=self.headers, json={
                    "spreadsheet_url": SHEET_URL, "worksheet_name": "Changed", "ui_config": UI,
                })
                self.assertEqual(saved.status_code, 503)
                uploaded = self.client.post("/api/google/credentials", headers=self.headers, files={
                    "credential": ("credential.json", replacement, "application/json"),
                })
                self.assertEqual(uploaded.status_code, 503)
                self.assertNotIn("private_key", uploaded.text)
            self.assertEqual(self.settings.setup_path.read_bytes(), setup_before)
            self.assertEqual(self.settings.google_worksheet_name, "Mastersheet")
            self.assertEqual(self.settings.google_service_account_file.read_bytes(), credential_before)
            self.assertEqual(self.service.google.credential_info, memory_before)
            self.assertEqual(list(self.directory.glob("*.tmp")), [])
        accepted = self.client.post("/api/google/credentials", headers=self.headers, files={
            "credential": ("credential.json", replacement, "application/json"),
        })
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(self.settings.google_service_account_file.read_bytes(), replacement)
        assert_private_path(self, self.settings.google_service_account_file)

    def test_invalid_config_and_key_fail_closed_and_approved_sheet_cannot_switch(self):
        for config in [{"mode": "mock"}, {"workflow": "recorded_behavior", "query_url_map": {"Aldo": "http://localhost/private"}}, {"workflow": "api"}]:
            response = self.client.put("/api/setup", headers=self.headers, json={"spreadsheet_url": SHEET_URL, "worksheet_name": "Mastersheet", "ui_config": config})
            self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.post("/api/google/connect", headers=self.headers, json={"spreadsheet_url": "https://evil.test/spreadsheets/d/" + SHEET_ID, "worksheet_name": "Mastersheet"}).status_code, 422)
        self.assertEqual(self.client.post("/api/google/connect", headers=self.headers, json={"spreadsheet_url": SHEET_URL.replace(SHEET_ID, "another_sheet_identity_1234567890"), "worksheet_name": "Mastersheet"}).status_code, 403)
        self.assertEqual(self.client.post("/api/google/connect", headers=self.headers, json={"spreadsheet_url": SHEET_URL, "worksheet_name": "Other"}).status_code, 403)
        self.assertEqual(self.client.post("/api/google/connect", headers=self.headers, json={"spreadsheet_url": SHEET_URL, "worksheet_name": "Email"}).status_code, 403)
        previous = self.settings.google_service_account_file.read_bytes()
        key = json.loads(self.key)
        key["token_uri"] = "http://169.254.169.254/secret"
        response = self.client.post("/api/google/credentials", headers=self.headers, files={"credential": ("credential.json", json.dumps(key), "application/json")})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(previous, self.settings.google_service_account_file.read_bytes())
        invalid = GoogleSheetService(self.directory / "missing.json", '{"private_key":"invalid"}')
        self.assertFalse(invalid.configured)


    def test_job_admission_is_atomic_across_authentication(self):
        async def scenario():
            authentication_started = asyncio.Event()
            release_authentication = asyncio.Event()
            hold_processing = asyncio.Event()

            async def authenticate():
                authentication_started.set()
                await release_authentication.wait()

            async def read_campaigns(*_arguments):
                await hold_processing.wait()
                return self.connection.campaigns, []

            self.service.moengage.ensure_authenticated = authenticate
            self.service.google.read_campaigns = read_campaigns
            request = StartJobRequest(sheet_connection_id="connection", brands=["Aldo"], channels=["WhatsApp"], sent_date="2026-08-01")
            first = asyncio.create_task(routes.start_job(request, self.service))
            await authentication_started.wait()
            second = asyncio.create_task(routes.start_job(request, self.service))
            await asyncio.sleep(0)
            self.assertEqual(len(self.service.jobs), 0)
            release_authentication.set()
            admitted = await first
            with self.assertRaises(HTTPException) as rejected:
                await second
            self.assertEqual(rejected.exception.status_code, 409)
            self.assertEqual(len(self.service.jobs), 1)
            self.assertTrue(self.service.has_active_work())
            await self.service.cancel_job(admitted.job_id)
            self.assertFalse(self.service.has_active_work())
        asyncio.run(scenario())

    def test_cancel_finishes_google_rpc_before_new_admission(self):
        async def scenario():
            started = threading.Event()
            release = threading.Event()
            finished = threading.Event()

            def actual_rpc():
                started.set()
                release.wait(timeout=5)
                finished.set()

            task = asyncio.create_task(finish_thread_call(actual_rpc))
            self.service.jobs["running"] = ReportJob("running", "connection", "Synthetic", state=JobState.PROCESSING)
            self.service.tasks["running"] = task
            while not started.is_set():
                await asyncio.sleep(0)
            cancellation = asyncio.create_task(routes.cancel_job("running", self.service))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertFalse(cancellation.done())
            self.assertTrue(self.service.has_active_work())
            self.assertTrue(self.service.admission_lock.locked())
            release.set()
            response = await cancellation
            self.assertTrue(finished.is_set())
            self.assertEqual(response.status, "cancelled")
            self.assertFalse(self.service.has_active_work())
        asyncio.run(scenario())

    def test_completed_rows_and_unrelated_cells_preserved_and_retry_only_failed_rows(self):
        async def scenario():
            async def authenticated():
                return None

            async def fixture_metrics(row):
                self.assertEqual(row.excel_row, 3)
                return CampaignMetrics(7, 450, 5, 2, 300, 150)

            self.service.moengage.ensure_authenticated = authenticated
            self.service.moengage.fetch_metrics = fixture_metrics
            job = self.service.create_sheet_job("connection", False, None, ["Aldo"], ["WhatsApp"], date(2026, 8, 1))
            await self.service.tasks[job.id]
            self.assertEqual(job.results[0].status, "skipped")
            self.assertEqual(self.worksheet.writes, [])
            self.assertEqual(self.worksheet.sheet["H2"].value, 7)
            self.assertEqual(self.worksheet.sheet["AA2"].value, "unrelated customer data")
            original = ReportJob("original", "connection", "Synthetic", state=JobState.FAILED)
            original.results = [
                RowResult(2, "Aldo", "WhatsApp", "Online", "complete", "Completed", "2026-08-01 → 2026-08-01", status="success"),
                RowResult(3, "Aldo", "SMS", "Overall", "incomplete", "Incomplete", "2026-08-01 → 2026-08-01", status="failed"),
            ]
            self.service.jobs[original.id] = original
            original.campaigns = list(self.connection.campaigns)
            retry = self.service.retry_failed_sheet_job(original.id)
            await self.service.tasks[retry.id]
            self.assertEqual([result.excel_row for result in retry.results], [3])
            self.assertEqual(retry.results[0].status, "success")
            self.assertEqual(self.worksheet.sheet["H2"].value, 7)
            self.assertEqual(self.worksheet.sheet["AA2"].value, "unrelated customer data")
            self.assertEqual([self.worksheet.sheet.cell(3, column).value for column in range(8, 14)], [7, 5, 2, 450, 300, 150])
            self.assertTrue(all(update["range"].endswith("3") for write in self.worksheet.writes for update in write))
            response = self.client.get(f"/api/jobs/{retry.id}/results.csv", headers=self.headers)
            self.assertEqual(response.status_code, 200)
            self.assertIn("attachment", response.headers["content-disposition"])
            self.assertIn("Incomplete,incomplete,Aldo,SMS,Overall", response.text)
            self.assertIn(",7,5,2,450,300,150,", response.text)
        asyncio.run(scenario())

    def test_crocs_no_brief_uses_seven_inclusive_days_only_for_crocs(self):
        self.worksheet.title = "Mastersheet"
        self.worksheet.sheet.append(["29/08/2026", "SMS", "Crocs", "No brief campaign", "Offline", "No Brief", "crocs-id"])
        self.worksheet.sheet.append(["29/08/2026", "SMS", "Aldo", "No brief campaign", "Offline", "No Brief", "aldo-id"])
        self.worksheet.sheet.append(["29/08/2026", "SMS", "Crocs", "Explicit brief", "Offline", "1 - 2 Sep", "explicit-id"])
        with patch.object(self.service.google, "_client") as client:
            spreadsheet = client.return_value.open_by_key.return_value
            spreadsheet.worksheet.return_value = self.worksheet
            connection = asyncio.run(self.service.connect_sheet(SHEET_URL, "Mastersheet"))
        self.assertIn("Crocs", connection.brands)
        self.assertEqual(connection.row_count, 4)
        self.assertEqual(
            {row.campaign_id: (row.start_date, row.end_date) for row in connection.campaigns if row.brand == "Crocs"},
            {"crocs-id": (date(2026, 8, 29), date(2026, 9, 4)),
             "explicit-id": (date(2026, 9, 1), date(2026, 9, 2))},
        )

    def test_approved_email_tab_previews_and_writes_only_click_metrics(self):
        from app.config.settings import DEFAULT_SPREADSHEET_URL, spreadsheet_identity

        self.service.settings.google_spreadsheet_url = DEFAULT_SPREADSHEET_URL
        email = WorksheetFixture()
        email.sheet.delete_rows(1, email.sheet.max_row)
        email.title = "Email"
        email.sheet.append([
            "Send Date", "Brand", "Campaign Name", "Email Subject", "Track goal",
            "Goal 1 (Purchase) Converted Users", " Total Revenue",
            "Campaign Purchased Customers Online ( Click Through Conversion )",
            "Revenue Online  ( Click Through Conversion )",
        ])
        email.sheet.append(["25-Nov-2026", "Aldo", "November email", "Offer", "Track goals from 25h till 26th Nov",
                            88, 5500])
        email.sheet.append(["24-Dec-2026", "Aldo", "December email", "Offer", "24th 25th Dec", 65, 4000, 7, 120])
        email.sheet.append(["24-Dec-2026", "Aldo", "Unbriefed email", "Offer", "No brief"])
        email.sheet.append(["24-Dec-2026", "BBW", "Missing window", "Offer", ""])
        self.service.google._worksheet_cache[(spreadsheet_identity(DEFAULT_SPREADSHEET_URL), "Email")] = email
        self.service.moengage.ensure_authenticated = AsyncMock()
        fetch = AsyncMock(return_value=CampaignMetrics(3, 200, online_unique_users=3, online_revenue=200))
        self.service.moengage.fetch_metrics = fetch

        async def scenario():
            connected = await routes.connect_google_sheet(
                routes.SheetConnectRequest(spreadsheet_url=DEFAULT_SPREADSHEET_URL, worksheet_name="Email"), self.service,
            )
            preview = await routes.preview_google_sheet_campaigns(
                connected.connection_id, brands=["Aldo"], channels=["Email"], sent_date=None,
                sent_date_from=date(2026, 11, 25), sent_date_to=date(2026, 12, 24), limit=100, service=self.service,
            )
            self.assertEqual(connected.channels, ["Email"])
            self.assertEqual(connected.brands, ["Aldo", "BBW"])
            self.assertEqual(len(preview.warnings), 2)
            self.assertEqual([(r["excel_row"], r["date_range"]) for r in preview.preview], [
                (2, "2026-11-25 → 2026-11-26"), (3, "2026-12-24 → 2026-12-25"),
            ])
            started = await routes.start_job(StartJobRequest(
                sheet_connection_id=connected.connection_id, brands=["Aldo"], channels=["Email"],
                sent_date_from=date(2026, 11, 25), sent_date_to=date(2026, 12, 24),
            ), self.service)
            await self.service.tasks[started.job_id]
            self.assertEqual([result.status for result in self.service.jobs[started.job_id].results], ["success", "skipped"])

        with patch.object(self.service.google, "_client") as client:
            spreadsheet = client.return_value.open_by_key.return_value
            spreadsheet.id = spreadsheet_identity(DEFAULT_SPREADSHEET_URL)
            spreadsheet.title = "Approved Apparel workbook"
            spreadsheet.worksheet.return_value = email
            asyncio.run(scenario())
        fetch.assert_awaited_once()
        [row] = fetch.call_args.args
        self.assertEqual((row.campaign_name, row.campaign_id, row.campaign_type), ("November email", "", "Online"))
        self.assertEqual(email.writes, [[{"range": "H2", "values": [[3]]}, {"range": "I2", "values": [[200]]}]])
        self.assertEqual((email.sheet["F2"].value, email.sheet["G2"].value), (88, 5500))

    def test_unmapped_agipl_target_is_not_offered_or_admitted(self):
        self.settings.moengage_ui_config = {
            "workspace_map": {"Aldo": "AL_IN", "BenSherman": "BenSherman_IN", "AGIPL": "AGIPL_Master_DB"},
            "agipl_attribution_brand_values": {"Aldo": "AL"},
        }
        health = self.client.get("/api/health", headers=self.headers).json()
        self.assertIn("BenSherman", health["configured_brands"])
        self.assertEqual(health["agipl_targets"], ["Aldo"])
        response = self.client.post("/api/jobs", headers=self.headers, json={
            "sheet_connection_id": "connection", "brands": ["AGIPL"], "channels": ["WhatsApp"],
            "sent_date": "2026-08-01", "agipl_attribution_brand": "BenSherman",
        })
        self.assertEqual(response.status_code, 422)
        self.assertIn("supported attribution brand", response.json()["detail"])
        self.assertFalse(self.service.jobs)

    def test_email_preview_and_job_use_name_without_requiring_campaign_id(self):
        self.worksheet.sheet.append(["02/08/2026", " email ", "Aldo", "August Email", "Online", "2 - 3 Aug", ""])
        self.worksheet.sheet.append(["02/08/2026", "Email", "Aldo", "", "Online", "2 - 3 Aug", ""])
        self.worksheet.sheet.append(["02/08/2026", "SMS", "Aldo", "Missing ID", "Online", "2 - 3 Aug", ""])
        sent = date(2026, 8, 2)

        async def scenario():
            preview = await routes.preview_google_sheet_campaigns(
                "connection", brands=["Aldo"], channels=["Email"], sent_date=sent,
                sent_date_from=None, sent_date_to=None, limit=100, service=self.service,
            )
            self.assertEqual(preview.row_count, 1)
            self.assertEqual((preview.preview[0]["campaign_name"], preview.preview[0]["date_range"]),
                             ("August Email", "2026-08-02 → 2026-08-03"))
            self.assertEqual(preview.warnings, [
                "Row 5: blank required cell(s): Campaign Name",
                "Row 6: blank required cell(s): Campaign ID",
            ])
            self.service.moengage.ensure_authenticated = AsyncMock()
            fetch = AsyncMock(return_value=CampaignMetrics(3, 200, online_unique_users=3, online_revenue=200))
            self.service.moengage.fetch_metrics = fetch
            started = await routes.start_job(StartJobRequest(
                sheet_connection_id="connection", brands=["Aldo"],
                channels=["WhatsApp", "SMS", "RCS", "Email"], sent_date=sent,
            ), self.service)
            await self.service.tasks[started.job_id]
            fetch.assert_awaited_once()
            [row] = fetch.call_args.args
            self.assertEqual((row.channel, row.campaign_name, row.campaign_id), ("Email", "August Email", ""))
            self.assertEqual(self.service.jobs[started.job_id].results[0].status, "success")
            self.assertEqual([self.worksheet.sheet.cell(4, column).value for column in range(8, 14)],
                             [3, 3, None, 200, 200, None])
            self.assertEqual(self.worksheet.sheet["H2"].value, 7)
        asyncio.run(scenario())

    def test_month_boundaries_currency_and_finance_policy_remain_repaired(self):
        self.assertEqual(parse_tracking_range("31 - 1 Feb", date(2026, 1, 31)), (date(2026, 1, 31), date(2026, 2, 1)))
        self.assertEqual(parse_tracking_range("31 - 1 Jan", date(2025, 12, 31)), (date(2025, 12, 31), date(2026, 1, 1)))
        combined = MoEngageService._combine_metrics(
            MoEngageService._typed_metrics("Online", 5, 300), MoEngageService._typed_metrics("Offline", 2, 150), 6,
        )
        self.assertEqual(combined, CampaignMetrics(6, 450, 5, 2, 300, 150))
        with self.assertRaises(MoEngageError):
            MoEngageService._typed_metrics("Online", 0, 450)

    def test_overall_rejects_impossible_union_counts(self):
        online = MoEngageService._typed_metrics("Online", 5, 300)
        offline = MoEngageService._typed_metrics("Offline", 2, 150)
        for total in (4, 8, 6.5, True, float("nan"), float("inf")):
            with self.subTest(total=total), self.assertRaises(MoEngageError):
                MoEngageService._combine_metrics(online, offline, total)


if __name__ == "__main__":
    unittest.main()
