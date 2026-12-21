# Workflow evaluations

The harness checks how the Attributics dashboard and Copilot behave when Karix or MoEngage accepts a request, refuses it, or returns an incomplete result. It grades observable actions and state, not how convincing a reply sounds. There is no model judge or provider credential requirement.

## What is evaluated

| Scenario | Pass condition |
| --- | --- |
| RCS selection across searches | Every selected record is attempted once, including rows hidden by the current filter. Select all toggles only visible rows. |
| Partial or unconfirmed registration | The UI counts only confirmed registrations and keeps unsuccessful rows selected. A MoEngage response without a usable registration ID is not recorded as a successful sync. |
| Inventory outage or stored-only refresh | Known counts and rows survive a failure or a refresh that returns only local history. Unknown counts are not zero; a confirmed empty inventory is zero. |
| Account, workspace, or bot changes | Unauthorized accounts or mismatched bots cannot register templates. Changing destination cannot carry an old selection into the new destination. |
| Expired MoEngage session | The request surfaces an expiry error and makes no provider registration call. |
| Review-only Copilot diagnosis | The diagnosis identifies the rejection reason and preserves the amount, brand, URL, and placeholders. No template is submitted. |
| Copilot resubmission | The provider call keeps the selected account. WhatsApp job readback reflects the outcome. The reply confirms submission only when the provider returns an ID; submission is not approval. |
| RCS Copilot resubmission | The source text, bot, and category are retained for a verified text template. Unsupported card resubmission stops before a write. |

[Browser scenarios](../tests/test_dashboard_browser.py) mount the production React dashboard in Chromium with intercepted requests. [API scenarios](../tests/test_workflow_evals.py) use real FastAPI routes and authenticated test identities, disposable SQLite and history files, and scripted provider responses. They check the provider calls and the API or UI result independently.

## Run locally

Use Python 3.11 and Node.js 22 from the repository root:

```sh
python -m pip install -r requirements.txt pytest
npm ci --prefix frontend
python -m playwright install chromium
sh scripts/run-workflow-evals.sh --junitxml=/tmp/workflow-evals.xml
```

Replay a single scenario with pytest selection:

```sh
sh scripts/run-workflow-evals.sh -k expired-session
sh scripts/run-workflow-evals.sh -k cross_search
```

Each scenario has a named pass/fail result. A failure exits nonzero; the JUnit XML records the scenario and assertion. Start with the first failing assertion, then compare the expected destination, attempted calls, provider response, and recorded outcome. To add coverage, add a named scenario to the relevant suite and specify which actions must happen and which must not.

## CI and Render

The [Template upload and whitelisting safeguards](../.github/workflows/template-upload-regressions.yml) workflow runs on pull requests and pushes to `main`. Its **workflow-eval-results** artifact contains the JUnit report whenever the evaluation step reaches pytest. Render runs the same [safeguards script](../scripts/check-template-safeguards.sh) when building the production image. An eval failure fails the build; the existing release stays in service.

## Verify the deployed app

1. Check that Render marks the intended commit **Live**. Compare the commit to `revision` in [production health](https://whitelisting-agent.onrender.com/api/health).
2. Check that the public origin serves both the UI and API:

   ```sh
   KARIX_PRODUCTION_SMOKE_URL=https://whitelisting-agent.onrender.com \
     python -m pytest tests/test_production_smoke.py -m live_deployment -q
   ```

3. In an authorized session, select **Tata Capital · Transactional · RCS**. Compare the dashboard counts with the account's inventory, then select templates in separate searches. Confirm the selection count includes the hidden row; clear the selection without syncing.
4. If checking Copilot, diagnose an existing template and explicitly say **do not resubmit it**. Check that the selected account stays in scope and the result offers review, not a submission confirmation. Verify the saved MoEngage connection independently in Settings.

The offline suite proves workflow behavior for the tested scenarios. The live smoke proves deployment, routing, and whichever read-only actions were exercised. Neither proves that MoEngage registered a new template or that a carrier approved one. Verify a real registration only with authorization for the specific template and destination; reconcile an unknown outcome before retrying.
