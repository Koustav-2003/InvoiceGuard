# InvoiceGuard

InvoiceGuard is a local invoice-processing agent that works independently of the browser. It extracts invoice fields, reconciles each invoice with a mock purchase order, posts eligible invoices to a simulated ERP ledger, and sends the remaining cases to a human reviewer. Every decision is persisted with an audit trail.

**This is a portfolio simulation. It never makes payments, contacts a real ERP, or moves money.** Use synthetic data and run it on your own computer. API and UI bind to loopback by default.

## Run it on Windows

1. Extract the ZIP. Open PowerShell in the folder containing `start.py` and `requirements.txt`.
2. Install dependencies using your existing Python 3.12 installation.
3. Start all three local services.

```powershell
python --version
python -m pip install -r requirements.txt
python start.py
```

Open **http://localhost:8501** in your browser. The API documentation is at http://127.0.0.1:8000/docs.

Click **Load demo invoices**, wait for the next worker scan, then click **Refresh dashboard**. The worker scans immediately on startup and once every 60 seconds afterward. A new file copied into the inbox is eligible once its modification time is at least two seconds old. Closing the browser does not stop the worker. Keep the terminal and machine running. Press **Ctrl+C** in that terminal to stop the API, worker and UI. If a port is occupied, change `API_PORT` and `UI_PORT` in `.env` (defaults are 8000 and 8501).

There is no Docker, virtual environment requirement, external database or additional server to install.

### Optional Gemini extraction

Every supplied sample uses deterministic extraction and works without a key. For free-form documents:

```powershell
Copy-Item .env.example .env
notepad .env
```

Set `GEMINI_API_KEY` to a key from [Google AI Studio](https://aistudio.google.com/apikey). The default model ID is `gemini-3.5-flash-lite`. Confirm that it is available to your account. If necessary, change `GEMINI_MODEL` to an appropriate model your account supports. Restart the launcher after editing `.env`.

Gemini calls use Google's REST API with structured JSON output. For free-form TXT, the document text is sent to Google. For free-form PDF, the PDF bytes are sent as inline document input, including scans if the selected model supports them. **A key enables these external calls, so only add it if you are comfortable sending your invoices to that provider.** Availability, quotas, billing and retention depend on your Google account and terms. No live provider call is required for the demo. See [Google's structured-output documentation](https://ai.google.dev/gemini-api/docs/structured-output) and [document processing](https://ai.google.dev/gemini-api/docs/document-processing). The project does not assert that model access or API usage is free.

## Project structure

```text
InvoiceGuard/
    backend/
        app/
            main.py          # FastAPI routes, previews and review actions
            config.py        # Local paths and environment settings
            models.py        # Pydantic invoice and review schemas
            extraction.py    # Local template parsing, optional Gemini API
            rules.py         # Deterministic posting policy
            store.py         # SQLite persistence and transactional guardrails
            workflow.py      # LangGraph nodes and conditional routing
        worker.py            # APScheduler and folder monitoring
    frontend/
        app.py               # Streamlit dashboard and review queue
    data/
        inbox/               # Drop invoices here
    sample_invoices/         # Nine synthetic input files
    tests/                   # Automated logic, API and process tests
    docs/
        architecture.md      # Detailed diagrams and layer-by-layer explanation
        verification.md      # Test results and limits
    .streamlit/config.toml
    .env.example
    .gitignore
    requirements.txt
    start.py                 # Launch and shut down all services
    README.md
```

## Architecture

```mermaid
flowchart TD
    U["Local user"] --> UI["Streamlit · upload and review"]
    UI <-->|"HTTP / JSON, files"| API["FastAPI"]
    API <-->|"Queue, originals, review actions"| DB[("SQLite · invoices, POs, ledger, audit")]
    F["Folder · data/inbox"] --> W["Independent worker · APScheduler"]
    W <-->|"Claim queue, heartbeat, commits"| DB
    W --> G["LangGraph · extract, reconcile, route"]
    G --> P["Deterministic parsers"]
    G <-->|"Optional extraction only"| L["Gemini API"]
    G --> R["Pydantic + business rules"]
    R --> DB
```

The browser can close at any time. APScheduler belongs to the separate worker process. SQLite contains the durable queue and the simulated ERP ledger. No model is allowed to write the ledger directly.

## Processing workflow

```mermaid
flowchart TD
    A["Folder drop or UI upload"] --> B["Store source bytes + SHA-256"]
    B --> C{"Identical file?"}
    C -->|Yes| D["Reuse original invoice ID; audit duplicate"]
    C -->|No| E["Claim queued invoice; increment attempt"]
    E --> F["LangGraph extraction"]
    F -->|Complete JSON or labeled template| G["Local fields"]
    F -->|Free-form text or PDF| H["Gemini if configured"]
    H -->|Temporary failure| I["Retry with backoff"]
    I -->|Limit reached| M["Human review"]
    I -->|Attempts remain| E
    G --> J["Validate fields and reconcile PO"]
    H -->|Success or unresolved| J
    J --> K{"Eligible for automatic posting?"}
    K -->|Yes| L["Atomic recheck + mock ledger post"]
    K -->|No| M
    L -->|New blocker detected| M
    M --> N{"Review action"}
    N -->|Reject| O["Rejected; preserve audit"]
    N -->|Approve| Q["Revalidate + AI field confirmation"]
    Q -->|Hard blocker| M
    Q -->|Valid| S["Atomic human-approved ledger post"]
```

See [architecture.md](docs/architecture.md) for the detailed data passed between layers, worker state machine and accounting safeguards.

## Demo cases

Load demo invoices in the UI or copy the files from `sample_invoices/` into `data/inbox/`. A clean database gives the following outcomes. The worker processes the sorted sample files in order.

| File | Outcome | Why |
|---|---|---|
| 01_office_supplies.json | Posted | Valid INR 12,500, below PO threshold |
| 02_duplicate.txt | Review, blocked | Same normalized vendor and invoice number as #01 |
| 03_vendor_mismatch.json | Review, blocked | Vendor differs from PO owner |
| 04_high_value.pdf | Review, approvable | INR 56,000 above the auto-post ceiling, within budget |
| 05_limit_violation.json | Review, blocked | INR 32,000 exceeds the PO budget of INR 20,000 |
| 06_usd_success.txt | Posted | Valid USD 299.50 |
| 07_missing_po.json | Review, blocked | PO does not exist |
| 08_invalid_amount.json | Review, blocked | Negative amount |
| 09_currency_mismatch.txt | Review, blocked | INR invoice against a USD purchase order |

Expected initial result is **2 posted, 7 awaiting review, and 2 ledger entries**. Approve #04 after checking its PDF and enter a reviewer name and note. The other six review cases must fail approval while their hard blockers remain. You can reject them from the queue. Re-loading samples records identical-file duplicate audit events and does not post again.

### Drop a new invoice into the folder

Create a JSON file using these five keys (the amount is the total payable in the specified currency).

```json
{
  "vendor": "Northstar Office Supplies",
  "invoice_number": "NS-2026-NEW",
  "po_number": "PO-1001",
  "amount": "1550.00",
  "currency": "INR"
}
```

Alternatively make a UTF-8 TXT file or text-readable PDF containing the exact five labels:

```text
INVOICE
Vendor: Northstar Office Supplies
Invoice Number: NS-2026-NEW
PO Number: PO-1001
Amount: 1550.00
Currency: INR
```

Arbitrary layouts are considered free-form, even if some fields are recognizable. The app intentionally avoids guessing the correct amount when multiple totals appear. Gemini results are always reviewed. Invalid structured JSON does not get silently changed by a model. If the invoice lacks required fields or the proposed fields are wrong, reject it and submit a corrected source; no edit-and-override action exists.

## Posting policy

Mock POs support multiple partial invoices up to their total budgets. All amounts are validated in INR or USD to a maximum of two fractional digits, converted into integer minor units, and never added across different currencies. There is no exchange-rate conversion.

| Purchase order | Vendor | Currency | Total limit | Automatic ceiling per invoice |
|---|---|---|---:|---:|
| PO-1001 | Northstar Office Supplies | INR | 100,000 | 25,000 |
| PO-1002 | Vertex IT Services | INR | 150,000 | 25,000 |
| PO-1003 | Apex Logistics | INR | 20,000 | 10,000 |
| PO-1004 | BluePeak Cloud | USD | 3,000 | 500 |

A valid amount at or below the automated ceiling is eligible for automatic posting if it comes from deterministic extraction and all other checks pass. Amounts above the ceiling require approval. A duplicate, invalid field, invalid amount, missing PO, vendor mismatch, currency mismatch or insufficient unspent PO balance blocks posting even with human approval. Gemini output requires an explicit source-verification checkbox.

Each successful post occurs in one SQLite write transaction with the latest validation checks, a ledger insert, status update and audit event. Unique constraints on source file hash, ledger invoice ID and normalized vendor/invoice identity prevent duplicate postings. The system normalizes case and whitespace; it does not claim fuzzy duplicate detection or cross-vendor fraud detection.

The PO matching here is at the header level. It does not model line items, taxes, three-way goods receipt matching or supplier authentication. A valid-looking deterministic document is assumed to be genuine synthetic input.

## Reliability and recovery

- APScheduler's scan job coalesces missed runs and allows only one concurrent scan in the worker. A separate heartbeat runs every five seconds.
- A SQLite transaction claims each invoice with a unique token and expiry time. The original source remains stored before processing. A stale worker cannot finalize a newer claim.
- Temporary provider failures (network, HTTP 408/429/5xx, invalid structured responses) schedule bounded retries. The default is three total attempts, with delays of 60 and 120 seconds before the next eligible attempt. Polling can add additional delay.
- If the process crashes during a claim, the next worker recovers it after the lease expires (default 180 seconds). An exhausted case goes to review. Permanent provider failures and absent keys go directly to review.
- Exact-byte duplicates reuse the original queue record. Semantic duplicates use normalized vendor plus invoice number, regardless of source format. Earlier otherwise-valid review items reserve that identity until resolved.
- Ledger writes, budget checks and audit updates are atomic. Human approvals use the same rules and serialized transaction as automatic posting.
- SQLite stores the original document, extracted fields, attempts, reviewer decisions, timestamps, audit history, mock POs and ledger. The worker archives ingested inbox files to `data/archive/`. An abrupt failure before moving the file can be replayed safely using the hash.
- File-level read or archive errors are logged and the inbox file remains eligible for a future scan. Oversized or empty files are logged and moved to the archive. Files of other extensions are ignored.
- The audit trail is useful for debugging but is not cryptographically tamper-evident. A local owner with SQLite write access can alter the database.

## Test

```powershell
python -m unittest discover -s tests -v
```

Tests use temporary databases and no real Gemini key. The worker integration test starts an actual isolated worker process and adds a file after startup. See [verification.md](docs/verification.md) for the checks performed when building this release.

## Troubleshooting

- **Worker offline:** Keep `python start.py` running. If an old claim is still processing after a crash, wait for its lease to expire. Check audit history and try refreshing.
- **No new invoices:** Use a supported extension, check the worker heartbeat, then wait for the next scan. Do not copy directly to a final file name while it is being written; copy with a temporary extension and rename when complete.
- **API or UI port busy:** Shut down the other local app or change ports in `.env`.
- **Model errors:** HTTP 401/403 usually means access/key issues, 404 may mean model access or model ID, and 429 can indicate quota/rate limits. The app records safe error summaries. Change the key/model and restart. Exhausted or unresolved historical items remain in review. To rerun a failed extraction, reject that item and submit a genuinely corrected document, or use a new isolated demo database.
- **Reset demo:** Stop every process first. Back up the entire `data/` directory, then move it somewhere else and restart. A new database and mock POs are created. This removes existing data from the active instance, so preserve the backup.
- **No browser access:** Navigate to http://localhost:8501 yourself. The launcher prints the URL and does not depend on auto-opening a browser.

## Scope and privacy

The software is intended for one trusted local operator and includes no user authentication or production authorization. Reviewer names are self-reported. Keep both services bound to localhost. Do not expose this app to the internet. The SQLite database and archive are local, unencrypted files. Protect the data folder and do not commit it. API keys stay server-side in `.env`, which is ignored by Git. The models never receive ledger/payment credentials, and there are no real payment integrations.

## Tech stack

Python 3.12, FastAPI, Streamlit, LangGraph, Gemini REST API, APScheduler 3.x, SQLite, Pydantic v2, PyMuPDF, python-dotenv, HTTPX and unittest. The agent demonstrates constrained, unattended orchestration with external model extraction, deterministic policy, human escalation and persistent state. LangGraph is used for conditional node execution, while SQLite provides the durable checkpoint at the invoice lifecycle level. The graph has no separate LangGraph checkpointer.
