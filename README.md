# InvoiceGuard

InvoiceGuard is an AI-assisted invoice processing agent that checks invoices against purchase orders and routes them for automatic posting or human review.

**Live demo:** [invoiceguard-demo.onrender.com](https://invoiceguard-demo.onrender.com)

## How it works

```mermaid
flowchart TD
    A[Upload an invoice or add it to the monitored folder] --> B[Background worker picks up the invoice]
    B --> C[Extract invoice fields]
    C --> D{Structured document?}
    D -->|Yes| E[Deterministic parsing]
    D -->|No| F[Gemini extraction, if configured]
    E --> G[Validate fields and match purchase order]
    F --> G
    G --> H{Valid, low value and no AI verification needed?}
    H -->|Yes| I[Post to simulated ERP ledger]
    H -->|No| J[Send to human review]
    J --> K[Approve or reject]
    K --> L[Recheck validation and spending limits]
    I --> M[Record decision in audit log]
    L --> M
```

## Features

- Accepts PDF, TXT and JSON invoices.
- Monitors an invoice folder using a background worker.
- Extracts fields using deterministic parsing or Gemini for unstructured documents.
- Checks purchase orders, vendors, currencies and spending limits.
- Detects duplicate invoices.
- Posts eligible invoices to a simulated ERP ledger.
- Routes high-value, uncertain or mismatched invoices to a review queue.
- Requires human verification for Gemini-extracted fields.
- Records decisions, processing status and audit history.
- Includes bounded retries and restart recovery.

## Tech stack

| Technology | Purpose |
|---|---|
| Python | Application logic |
| FastAPI | Backend API |
| Streamlit | Dashboard and review interface |
| LangGraph | Workflow orchestration |
| Gemini API | Structured extraction from unstructured invoices |
| APScheduler | Background processing |
| SQLite | Invoice, ledger and audit storage |
| Pydantic | Data validation |
| PyMuPDF | PDF processing |

## Try the demo

1. Open the [live demo](https://invoiceguard-demo.onrender.com).
2. Click **Load demo invoices**.
3. Wait up to a minute and click **Refresh**.
4. Explore the processing status, review queue, simulated ledger and audit logs.

The demo is public and shared. **Use synthetic invoices only.** Data may be deleted when the free service restarts, and processing pauses while the service is asleep. Gemini is not configured in the public demo; the supplied structured sample invoices work without an API key.

## Run locally

### Requirements

- Python 3.12
- pip

### Setup

```powershell
git clone https://github.com/Koustav-2003/InvoiceGuard.git
cd InvoiceGuard
python -m pip install -r requirements.txt
python start.py
```

Open [http://localhost:8501](http://localhost:8501).

The API documentation is available at [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

Press **Ctrl+C** in the terminal to stop the services.

### Optional Gemini setup

The sample invoices work without an API key. To enable Gemini extraction locally:

1. Copy `.env.example` to `.env`:

   ```powershell
   Copy-Item .env.example .env
   ```

2. Add your Gemini API key to `.env`:

   ```env
   GEMINI_API_KEY=your_api_key_here
   GEMINI_MODEL=gemini-3.5-flash-lite
   ```

3. Restart the application.

Model availability, quotas and costs depend on your Gemini account. Keep `.env` private and never commit API keys.

## Run tests

```powershell
python -m unittest discover -s tests -v
```

## Limitations

- The ERP ledger is simulated; the application does not execute payments.
- Reconciliation is at the invoice level and does not check line items or goods receipts.
- Gemini-generated fields require human verification.
- The public demo uses temporary storage and is intended for synthetic data.
- Free hosting may pause background processing when the app is idle.