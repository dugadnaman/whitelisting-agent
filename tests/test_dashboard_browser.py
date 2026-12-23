"""Exercise the real dashboard, pure helpers, and API transport in a local browser."""

import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
WORKSPACES = [
    {"id": "0123456789abcdef01234567", "name": "RB_IN", "bot_id": "bot-one"},
    {"id": "89abcdef0123456789abcdef", "name": "RB_SECOND", "bot_id": "bot-two"},
]


def template(name, reference, bot="bot-one"):
    return {
        "source_ref": f"{bot}:{reference}", "template_name": name, "template_id": reference,
        "provider_ref_id": reference, "sender_ids": [bot], "bot_id": bot,
        "template_type": "richcard", "card_title": name,
        "template_message": "Approved customer message", "status": "submitted",
        "approval_status": "approved", "retry_count": 0,
        "submitted_at": "2026-12-17T12:00:00Z", "submitted_by": "Operator",
        "client": "apparel", "channel": "rcs", "live": True,
    }


@pytest.fixture(scope="module")
def dashboard_modules():
    script = """
        const ts = require('typescript'), fs = require('node:fs');
        const modules = {};
        for (const [id, file] of Object.entries({
            '@/lib/campaign-name': 'lib/campaign-name.ts',
            '@/lib/connection-check': 'lib/connection-check.ts',
            '@/lib/api': 'lib/api.ts', '@/lib/format': 'lib/format.ts',
            '@/lib/cta': 'lib/cta.ts', '@/lib/template-status': 'lib/template-status.ts',
            '@/page': 'app/page.tsx'
        })) {
            const compiled = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
                fileName: file, reportDiagnostics: true,
                compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022,
                    jsx: ts.JsxEmit.ReactJSX}
            });
            if (compiled.diagnostics?.length) throw new Error('Dashboard transpilation failed: ' + file);
            modules[id] = compiled.outputText;
        }
        process.stdout.write(JSON.stringify(modules));
    """
    return json.loads(subprocess.run(
        ["node", "-e", script], cwd=FRONTEND, check=True, capture_output=True, text=True,
    ).stdout)


@pytest.fixture
def dashboard(dashboard_modules):
    rows = [template("rcs_winter_18thdec", "winter"), template("nahur_19thdec", "nahur")]
    stats = {"total": 2, "submitted": 2, "approved": 2, "pending": 0, "failed": 0,
             "rejected": 0, "duplicate": 0, "error": None, "source": "live"}
    state = {"rows": rows, "stored_rows": None, "stats": stats, "stored_stats": None,
             "stats_http": 200, "templates_http": 200, "sync": [], "fail": set(), "unconfirmed": {},
             "paused": False, "pending": [], "inventory_requests": [], "bot_inventory_http": {}}

    def serve(route):
        request = route.request
        url = urlsplit(request.url)
        if (url.scheme, url.netloc) != ("http", "127.0.0.1:4173"):
            route.abort()
            return
        query = parse_qs(url.query)
        if url.path == "/":
            route.fulfill(content_type="text/html", body='<!doctype html><div id="root"></div>')
            return
        status = 200
        if url.path in ("/api/templates", "/api/stats"):
            state["inventory_requests"].append((url.path, query))
        if url.path == "/api/templates":
            search_value = query.get("search", [""])[0].lower()
            status_filter = query.get("status", [""])[0]
            bot_id = query.get("bot_id", [""])[0]
            source = state["stored_rows"] if query.get("live") == ["false"] else None
            if source is None:
                source = state["rows"]
            body = [row for row in source if search_value in row["template_name"].lower()
                    and (not status_filter or row["approval_status"] == status_filter)
                    and (not bot_id or row["bot_id"] == bot_id)]
            status = state["bot_inventory_http"].get(bot_id, state["templates_http"])
            if status != 200:
                body = {"detail": "Inventory unavailable"}
        elif url.path == "/api/stats":
            stored = query.get("live") == ["false"]
            body = state["stored_stats"] if stored else None
            if body is None:
                body = state["stats"]
            body = {**body, "source": "stored" if stored else "live"}
            status = state["stats_http"]
        elif url.path == "/api/moengage/rcs/workspaces":
            body = {"workspaces": WORKSPACES}
        elif url.path == "/api/moengage/rcs/sync":
            row = request.post_data_json
            state["sync"].append(row)
            if row["template_name"] in state["fail"]:
                status, body = 503, {"detail": "Provider temporarily unavailable"}
            else:
                body = {"ok": True, "name": row["template_name"], "template_id": row["template_id"],
                        "moengage_id": "moe-" + row["template_name"],
                        "workspace_id": row.get("workspace_id", "default")}
                body.update(state["unconfirmed"].get(row["template_name"], {}))
            if state["paused"]:
                state["pending"].append((route, status, body))
                return
        elif url.path.startswith("/api/activity"):
            body = {"recent_activities": [], "user_activity": [], "total_actions": 0, "total_users": 0} if "stats" in url.path else []
        else:
            status, body = 404, {"detail": "Unknown test endpoint"}
        route.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={"width": 1440, "height": 1100}, service_workers="block")
        context.route("**/*", serve)
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        try:
            page.goto("http://127.0.0.1:4173/")
            page.add_script_tag(path=str(FRONTEND / "node_modules/react/umd/react.development.js"))
            page.add_script_tag(path=str(FRONTEND / "node_modules/react-dom/umd/react-dom.development.js"))
            page.add_script_tag(content="""
                const intervals = window.setInterval.bind(window);
                window.setInterval = (callback, delay, ...args) => {
                    if (delay >= 15000 && delay <= 120000) window.refreshDashboard = callback;
                    return intervals(callback, delay, ...args);
                };
                window.dashboardScope = {account: 'apparel', channel: 'rcs', user: 'Operator',
                    mounted: true, getAccountLabel: account => account === 'apparel' ? 'Apparel' : account};
                window.modules = {
                    react: React,
                    'react/jsx-runtime': {
                        jsx: (type, props, key) => React.createElement(type, {...props, key}),
                        jsxs: (type, props, key) => React.createElement(type, {...props, key}),
                        Fragment: React.Fragment
                    },
                    'next/link': {default: ({children, ...props}) => React.createElement('a', props, children)},
                    '@/lib/context': {useApp: () => window.dashboardScope},
                    '@/components/connection-workflow': {useWhitelistingConnection: () => ({reconnect: () => {}})}
                };
                window.require = (name, from) => {
                    const id = name.startsWith('./') ? from.slice(0, from.lastIndexOf('/') + 1) + name.slice(2) : name;
                    if (!window.modules[id]) throw new Error('Unexpected module: ' + id);
                    return window.modules[id];
                };
            """)
            for name, code in dashboard_modules.items():
                page.add_script_tag(content=(
                    "(() => {const exports = {}; const require = name => window.require(name, "
                    + json.dumps(name) + ");\n" + code
                    + "\nwindow.modules[" + json.dumps(name) + "] = exports;})();"
                ))
            page.add_script_tag(content="""
                window.dashboardRoot = ReactDOM.createRoot(document.getElementById('root'));
                window.renderDashboard = () => dashboardRoot.render(React.createElement(modules['@/page'].default));
                renderDashboard();
            """)
            assert not page_errors, page_errors
            expect(page.get_by_title("Select rcs_winter_18thdec", exact=True)).to_be_visible()
            choose_workspace(page, "RB_IN")
            yield SimpleNamespace(page=page, state=state)
            assert not page_errors, page_errors
        finally:
            context.close()
            browser.close()


def choose_workspace(page, name):
    button = page.get_by_role("button", name=re.compile(r"^" + re.escape(name) + r"\b"))
    button.click()
    expect(button).to_have_attribute("aria-pressed", "true")


def summary_card(page, label):
    return page.get_by_role("button", name=re.compile(r"^" + re.escape(label) + r"(?:\s|[0-9—])"))


def change_account(flow, account="bajaj", channel="rcs"):
    flow.page.evaluate("scope => {dashboardScope = {...dashboardScope, ...scope}; renderDashboard();}",
                       {"account": account, "channel": channel})
    expect(flow.page.get_by_title("Select rcs_winter_18thdec", exact=True)).to_be_visible()
    expect(summary_card(flow.page, "Approved")).to_contain_text("2")


def refresh(flow):
    flow.page.evaluate("() => refreshDashboard()")


def search(flow, value):
    flow.page.locator("#inventory-search").fill(value)
    expect(flow.page.get_by_title("Select " + value, exact=True)).to_be_visible()
    expect(flow.page.locator("tbody input[type=checkbox]")).to_have_count(1)


def sync_button(page, count, destination="RB_IN"):
    return page.get_by_role("button", name=re.compile(
        rf"^Sync selected to {re.escape(destination)} \({count}\)$", re.I))


def select_two_across_searches(flow):
    search(flow, "rcs_winter_18thdec")
    flow.page.get_by_title("Select rcs_winter_18thdec", exact=True).check()
    search(flow, "nahur_19thdec")
    flow.page.get_by_title("Select nahur_19thdec", exact=True).check()


def test_syncs_all_cross_search_selections_and_reports_actual_batch(dashboard):
    flow = dashboard
    select_two_across_searches(flow)
    expect(flow.page.get_by_text("2 selected", exact=False)).to_be_visible()
    expect(flow.page.get_by_text("1 visible", exact=False)).to_be_visible()
    sync_button(flow.page, 2).click()
    expect(flow.page.get_by_text("Synced 2 of 2 selected RCS template(s) to RB_IN.", exact=True)).to_be_visible()
    assert [row["template_name"] for row in flow.state["sync"]] == ["rcs_winter_18thdec", "nahur_19thdec"]
    assert all(row["account"] == "apparel" and row["sender_id"] == "bot-one"
               and row["workspace_id"] == WORKSPACES[0]["id"] for row in flow.state["sync"])
    expect(sync_button(flow.page, 2)).to_have_count(0)


def test_select_all_preserves_hidden_selections_and_toggles_only_visible_rows(dashboard):
    flow = dashboard
    search(flow, "rcs_winter_18thdec")
    flow.page.get_by_title("Select all visible templates").check()
    search(flow, "nahur_19thdec")
    expect(flow.page.get_by_title("Select all visible templates")).not_to_be_checked()
    flow.page.get_by_title("Select all visible templates").check()
    expect(sync_button(flow.page, 2)).to_be_visible()
    flow.page.get_by_title("Select all visible templates").uncheck()
    expect(sync_button(flow.page, 1)).to_be_visible()
    expect(flow.page.get_by_title("Select all visible templates")).not_to_be_checked()
    sync_button(flow.page, 1).click()
    expect(flow.page.get_by_text("Synced 1 of 1 selected RCS template(s) to RB_IN.", exact=True)).to_be_visible()
    assert [row["template_name"] for row in flow.state["sync"]] == ["rcs_winter_18thdec"]


@pytest.mark.parametrize("failure", ["provider-outage", "not-ok", "missing-id", "empty-id"])
def test_failed_templates_remain_selected_and_other_templates_still_sync(dashboard, failure):
    flow = dashboard
    if failure == "provider-outage":
        flow.state["fail"].add("rcs_winter_18thdec")
    else:
        flow.state["unconfirmed"]["rcs_winter_18thdec"] = {
            "not-ok": {"ok": False}, "missing-id": {"moengage_id": None}, "empty-id": {"moengage_id": ""},
        }[failure]
    select_two_across_searches(flow)
    sync_button(flow.page, 2).click()
    feedback = flow.page.get_by_text(re.compile(r"Synced 1 of 2 selected RCS template\(s\) to RB_IN.*1 failed and remain selected"))
    expect(feedback).to_be_visible()
    expect(feedback.locator("..")).to_have_class(re.compile(r"\bbg-red-50\b"))
    assert [row["template_name"] for row in flow.state["sync"]] == ["rcs_winter_18thdec", "nahur_19thdec"]
    expect(sync_button(flow.page, 1)).to_be_visible()
    search(flow, "rcs_winter_18thdec")
    expect(flow.page.get_by_title("Select rcs_winter_18thdec", exact=True)).to_be_checked()
    flow.state["fail"].clear()
    flow.state["unconfirmed"].clear()
    sync_button(flow.page, 1).click()
    expect(flow.page.get_by_text("Synced 1 of 1 selected RCS template(s) to RB_IN.", exact=True)).to_be_visible()
    assert [row["template_name"] for row in flow.state["sync"]] == ["rcs_winter_18thdec", "nahur_19thdec", "rcs_winter_18thdec"]


def test_same_named_templates_on_different_bots_are_independent(dashboard):
    flow = dashboard
    flow.state["rows"] = [template("same_name", "one", "bot-one"), template("same_name", "two", "bot-two")]
    refresh(flow)
    flow.page.get_by_role("button", name=re.compile(r"^All bots \(")).click()
    selectors = flow.page.get_by_title("Select same_name", exact=True)
    expect(selectors).to_have_count(2)
    selectors.nth(0).check()
    expect(selectors.nth(1)).not_to_be_checked()
    sync_button(flow.page, 1).click()
    expect(flow.page.get_by_text("Synced 1 of 1 selected RCS template(s) to RB_IN.", exact=True)).to_be_visible()
    expect(selectors.nth(1)).not_to_be_checked()
    choose_workspace(flow.page, "RB_SECOND")
    expect(selectors).to_have_count(1)
    expect(selectors).not_to_be_checked()
    selectors.check()
    sync_button(flow.page, 1, "RB_SECOND").click()
    expect(flow.page.get_by_text("Synced 1 of 1 selected RCS template(s) to RB_SECOND.", exact=True)).to_be_visible()
    assert [(row["sender_id"], row["workspace_id"]) for row in flow.state["sync"]] == [
        ("bot-one", WORKSPACES[0]["id"]), ("bot-two", WORKSPACES[1]["id"]),
    ]


def test_mismatched_bot_destination_rejects_whole_selected_batch(dashboard):
    flow = dashboard
    flow.state["rows"] = [template("same_name", "one", "bot-one"), template("same_name", "two", "bot-two")]
    refresh(flow)
    flow.page.get_by_role("button", name=re.compile(r"^All bots \(")).click()
    expect(flow.page.get_by_title("Select same_name", exact=True)).to_have_count(2)
    flow.page.locator("#inventory-search").fill("same_name")
    expect(flow.page.locator("tbody input[type=checkbox]")).to_have_count(2)
    flow.page.get_by_title("Select all visible templates").check()
    sync_button(flow.page, 2).click()
    expect(flow.page.get_by_text(re.compile(r"No templates synced to RB_IN: 1 selected template\(s\).*bot-two|No templates synced to RB_IN: 1 selected template\(s\).*bot-one"))).to_be_visible()
    assert flow.state["sync"] == []
    expect(sync_button(flow.page, 2)).to_be_visible()
    expect(flow.page.get_by_title("Select same_name", exact=True).nth(0)).to_be_checked()
    expect(flow.page.get_by_title("Select same_name", exact=True).nth(1)).to_be_checked()


def test_workspace_controls_lock_during_sync_and_new_destination_clears_selection(dashboard):
    flow = dashboard
    select_two_across_searches(flow)
    flow.state["paused"] = True
    with flow.page.expect_request("**/api/moengage/rcs/sync?*"):
        sync_button(flow.page, 2).click()
    expect(flow.page.get_by_role("button", name=re.compile(r"^RB_SECOND\b"))).to_be_disabled()
    expect(flow.page.locator("#rcs-bot-filter")).to_be_disabled()
    expect(flow.page.get_by_title("Select nahur_19thdec", exact=True)).to_be_disabled()
    flow.state["paused"] = False
    route, status, body = flow.state["pending"].pop()
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))
    expect(flow.page.get_by_text("Synced 2 of 2 selected RCS template(s) to RB_IN.", exact=True)).to_be_visible()
    flow.page.get_by_title("Select nahur_19thdec", exact=True).check()
    choose_workspace(flow.page, "RB_SECOND")
    expect(sync_button(flow.page, 1, "RB_SECOND")).to_have_count(0)
    assert len(flow.state["sync"]) == 2
    assert all(row["workspace_id"] == WORKSPACES[0]["id"] for row in flow.state["sync"])


def test_account_change_cannot_continue_old_batch_or_modify_new_selections(dashboard):
    flow = dashboard
    select_two_across_searches(flow)
    flow.state["paused"] = True
    with flow.page.expect_request("**/api/moengage/rcs/sync?*"):
        sync_button(flow.page, 2).click()
    expect(flow.page.get_by_title("Select nahur_19thdec", exact=True)).to_be_disabled()
    assert len(flow.state["pending"]) == 1
    change_account(flow)
    next_selection = flow.page.get_by_title("Select rcs_winter_18thdec", exact=True)
    expect(next_selection).to_be_disabled()
    route, status, body = flow.state["pending"].pop()
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))
    flow.state["paused"] = False
    expect(next_selection).to_be_enabled()
    expect(next_selection).not_to_be_checked()
    next_selection.check()
    sync_button(flow.page, 1, "MoEngage").click()
    expect(flow.page.get_by_text("Synced 1 of 1 selected RCS template(s) to MoEngage.", exact=True)).to_be_visible()
    assert [row["account"] for row in flow.state["sync"]] == ["apparel", "bajaj"]
    assert [row["template_name"] for row in flow.state["sync"]] == ["rcs_winter_18thdec", "rcs_winter_18thdec"]
    assert "workspace_id" not in flow.state["sync"][1]


@pytest.mark.parametrize("failure", ["error-envelope", "http-outage"])
def test_summary_retains_last_good_counts_during_failure_and_recovers(dashboard, failure):
    flow = dashboard
    change_account(flow, channel="whatsapp")
    approved = summary_card(flow.page, "Approved")
    pending = summary_card(flow.page, "Pending Review")
    original = flow.state["stats"]
    flow.state["stats"] = {**original, "total": 0, "approved": 0, "error": "Inventory unavailable"}
    if failure == "http-outage":
        flow.state["stats_http"] = 503
        flow.state["stats"] = {"detail": "Inventory unavailable"}
    refresh(flow)
    expect(flow.page.get_by_text("Inventory unavailable", exact=False)).to_be_visible(timeout=10000)
    expect(approved).to_contain_text("2")
    expect(pending).to_contain_text("0")
    expect(flow.page.locator("tbody input[type=checkbox]")).to_have_count(2)
    flow.state["stats_http"] = 200
    flow.state["rows"] = [*flow.state["rows"], template("third_template", "third")]
    flow.state["stats"] = {**original, "total": 3, "submitted": 3, "approved": 3}
    refresh(flow)
    expect(approved).to_contain_text("3")
    expect(pending).to_contain_text("0")
    expect(flow.page.locator("tbody input[type=checkbox]")).to_have_count(3)
    expect(flow.page.get_by_text("Inventory unavailable", exact=False)).to_have_count(0)


def test_missing_summary_is_not_zero_but_valid_empty_inventory_is(dashboard):
    flow = dashboard
    original = flow.state["stats"]
    flow.state["stats"] = {**original, "total": 0, "approved": 0, "error": "Inventory unavailable"}
    flow.page.evaluate("() => {dashboardScope = {...dashboardScope, account: 'bajaj', channel: 'whatsapp'}; renderDashboard();}")
    approved = summary_card(flow.page, "Approved")
    expect(approved).to_contain_text("—")
    expect(flow.page.locator("tbody input[type=checkbox]")).to_have_count(2)
    flow.state["stats"] = {**original, "total": 0, "submitted": 0, "approved": 0}
    flow.state["rows"] = []
    flow.page.get_by_role("button", name="Retry inventory", exact=True).click()
    expect(approved).to_contain_text("0")
    expect(flow.page.locator("tbody input[type=checkbox]")).to_have_count(0)


def test_rcs_failed_full_inventory_retry_retains_last_good_counts_and_table(dashboard):
    flow = dashboard
    change_account(flow)
    approved = summary_card(flow.page, "Approved")
    total = summary_card(flow.page, "Total Templates")
    flow.state["templates_http"] = 503
    refresh(flow)
    retry = flow.page.get_by_role("button", name="Retry inventory", exact=True)
    expect(retry).to_be_enabled(timeout=10000)
    flow.state["stats_http"] = 503
    flow.state["stats"] = {"detail": "Inventory unavailable"}
    requests_before = len(flow.state["inventory_requests"])
    retry.click()
    expect(retry).to_be_disabled()
    expect(retry).to_be_enabled(timeout=10000)
    expect(approved).to_contain_text("2")
    expect(total).to_contain_text("2")
    expect(flow.page.locator("tbody input[type=checkbox]")).to_have_count(2)
    expect(flow.page.get_by_text("Inventory unavailable", exact=True)).to_be_visible()
    full_reads = flow.state["inventory_requests"][requests_before:]
    assert {path for path, _ in full_reads} == {"/api/stats", "/api/templates"}
    assert all(query.get("live") != ["false"] for _, query in full_reads)


def test_apparel_selecting_a_healthy_bot_recovers_from_an_all_bots_failure(dashboard):
    flow = dashboard
    flow.state["templates_http"] = 503
    flow.state["stats_http"] = 503
    flow.state["stats"] = {"detail": "Inventory unavailable"}
    flow.state["bot_inventory_http"] = {"bot-one": 200}
    flow.page.get_by_role("button", name=re.compile(r"^All bots \(")).click()
    expect(flow.page.get_by_role("button", name="Retry inventory", exact=True)).to_be_enabled(timeout=10000)
    expect(flow.page.locator("tbody input[type=checkbox]")).to_have_count(0)
    before = len(flow.state["inventory_requests"])
    choose_workspace(flow.page, "RB_IN")
    search(flow, "rcs_winter_18thdec")
    expect(flow.page.get_by_text("Inventory unavailable", exact=True)).not_to_be_visible()
    requests = flow.state["inventory_requests"][before:]
    assert requests and all(path == "/api/templates" and query["bot_id"] == ["bot-one"] for path, query in requests)


def test_rcs_new_scope_with_both_inventory_reads_down_has_unknown_not_zero_counts(dashboard):
    flow = dashboard
    flow.state["templates_http"] = 503
    flow.state["stats_http"] = 503
    flow.state["stats"] = {"detail": "Inventory unavailable"}
    flow.page.evaluate("() => {dashboardScope = {...dashboardScope, account: 'bajaj'}; renderDashboard();}")
    expect(flow.page.get_by_role("button", name="Retry inventory", exact=True)).to_be_enabled(timeout=10000)
    expect(summary_card(flow.page, "Approved")).to_contain_text("—")
    expect(summary_card(flow.page, "Total Templates")).to_contain_text("—")
    expect(flow.page.locator("tbody input[type=checkbox]")).to_have_count(0)


def test_stored_status_subset_updates_approval_without_shrinking_live_inventory(dashboard):
    flow = dashboard
    change_account(flow)
    approved = summary_card(flow.page, "Approved")
    pending = summary_card(flow.page, "Pending")
    total = summary_card(flow.page, "Total Templates")
    expect(total).to_contain_text("2")
    expect(flow.page.locator("tbody input[type=checkbox]")).to_have_count(2)
    live_reads = sum(query.get("live") != ["false"] for _, query in flow.state["inventory_requests"])
    flow.state["stored_rows"] = [{**flow.state["rows"][0], "approval_status": "pending", "live": False}]
    flow.state["stored_stats"] = {**flow.state["stats"], "source": "stored", "total": 1,
                                   "submitted": 1, "approved": 0, "pending": 1}
    requests_before = len(flow.state["inventory_requests"])
    refresh(flow)
    expect(pending).to_contain_text("1")
    expect(approved).to_contain_text("1")
    expect(total).to_contain_text("2")
    expect(flow.page.locator("tbody input[type=checkbox]")).to_have_count(2)
    winter = flow.page.locator("tbody tr").filter(has=flow.page.get_by_title("Select rcs_winter_18thdec", exact=True))
    nahur = flow.page.locator("tbody tr").filter(has=flow.page.get_by_title("Select nahur_19thdec", exact=True))
    expect(winter).to_contain_text("Awaiting approval")
    expect(nahur).to_contain_text("Approved")
    polling_requests = flow.state["inventory_requests"][requests_before:]
    assert {path for path, _ in polling_requests} == {"/api/templates"}
    assert all(query.get("live") == ["false"] for _, query in polling_requests)
    assert sum(query.get("live") != ["false"] for _, query in flow.state["inventory_requests"]) == live_reads
