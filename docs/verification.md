# Verification

## Build environment

The release was tested on Python 3.12.16 in a Linux environment using the installed dependencies (FastAPI 0.141.1, Streamlit 1.69.0, LangGraph 1.3.6, APScheduler 3.11.4 and Pydantic 2.13.4). The project targets your existing Windows Python 3.12 installation and contains Windows process-group shutdown handling.

## Automated checks

Command:

```powershell
python -m unittest discover -s tests -v
```

**18 tests passed.** The suite covers:

- All nine synthetic files and their expected decisions, with no Gemini key.
- Repeated exact bytes, normalized invoice-identity duplicates and duplicate pending review items.
- Invalid amounts, vendor, PO and currency checks, including attempts to manually approve invalid invoices.
- Cumulative spending limits and concurrent approvals.
- Mocked Gemini structured requests, response parsing, verification requirement and a transient 429 response.
- Bounded retries and exhausted attempts.
- Expired claim recovery, fencing of a stale worker, audit events, persistence and rejection.
- FastAPI uploads, source retrieval, PDF page rendering, invalid requests and repeated approval.
- Real APScheduler worker running in a separate process without any UI/API server, receiving a file after startup.

## Full application smoke test

Command:

```powershell
python tests/smoke_application.py
```

**Passed.** It launches the actual three processes with `start.py`, uses temporary data and ports, then:

1. Checks both HTTP servers and the worker heartbeat.
2. Executes Streamlit's Python UI harness (AppTest) connected to the live FastAPI service.
3. Clicks the actual Load demo invoices button, waits for two ledger posts and seven review items.
4. Selects the high-value review item, loads the PDF preview, and uses the reviewer form to approve it.
5. Submits a real multipart HTTP upload to FastAPI and confirms the worker posts it.
6. Drops a fresh text invoice into the watched folder without further UI activity and confirms it is posted.
7. Sends an interrupt to the launcher, confirms a successful shutdown and checks both listening ports are closed.

The smoke test used a two-second scan interval to keep the test short. The default interval remains 60 seconds. The packaged source has no test-generated database or credentials.

## Not verified

- Native Windows execution and Windows Ctrl+C process-group behavior were not exercised on a Windows machine.
- The live Gemini model was not called. Its request/response handling was tested with mocked responses. Your model access, visual PDF extraction accuracy, quotas and billing remain to be verified.
- A real browser rendering check was attempted, but the test environment's Chromium executable was unavailable. Streamlit's AppTest executed the UI and interacted with the live backend. Pixel-level browser layout, file chooser and actual browser download behavior remain unverified.
- Real invoices, real ERP systems, authentication, adversarial document robustness, high load, long-running production operation and real financial compliance are outside this simulation's scope.

The tests measure functional behavior of the application, not extraction accuracy on a representative real-invoice benchmark.
