# Architecture and data flow

## Component ownership

| Component | Receives | Produces / responsibility |
|---|---|---|
| Streamlit | Uploads, review clicks, API responses | Multipart document requests, JSON approval/rejection payloads, tables, PDF image preview and audit display |
| FastAPI | Local HTTP requests | Validated requests, source storage, review transactions and read-only dashboard data |
| APScheduler | Interval and heartbeat triggers | Runs worker scan independent of UI; recovery and claim loop |
| SQLite | Source bytes, claim token, fields, proposed decisions | Durable queue, original documents, immutable ledger operations through the service, mock POs, audit events |
| LangGraph | One claimed invoice record | Extract -> reconcile -> conditional post or review |
| Deterministic extraction | JSON bytes or five labeled lines from TXT/PDF | Candidate fields (vendor, number, PO, amount, currency) |
| Gemini | Free-form invoice text or PDF | Structured candidate fields, nullable when uncertain. No posting authority |
| Pydantic | Candidate fields and review request | Valid schema and numeric money constraints, or specific validation errors |
| Reconciliation | Parsed fields, PO, ledger spend and existing invoice identity | Hard blockers plus review flags |
| Commit / review service | Extraction, claim or human review request | Final atomic policy check, ledger entry or review/rejection, audit events |

## Data movement for a single invoice

```mermaid
sequenceDiagram
    participant U as User / folder
    participant DB as SQLite queue
    participant W as Worker
    participant G as LangGraph
    participant M as Gemini optional
    U->>DB: source bytes + filename + SHA-256
    W->>DB: claim oldest eligible row in transaction
    DB-->>W: invoice ID + source + claim token
    W->>G: claimed row
    alt Complete local template
        G->>G: parse five fields
    else Free-form invoice
        G->>M: text or inline PDF + JSON schema
        M-->>G: candidate fields or error
    end
    G->>DB: fetch PO, existing identity and remaining budget
    DB-->>G: policy facts
    G->>G: Pydantic validation + decision rules
    G->>DB: fenced transaction, recheck + final state
    DB-->>U: status, review flags, ledger or review item through API
```

Example: an uploaded invoice for INR 12,500 and PO-1001 is stored as a BLOB with a unique SHA-256 hash. The graph receives its claim token and reads the vendor and invoice identifiers. Pydantic converts the exact decimal amount to 1,250,000 minor units. The reconciler checks that Northstar Office Supplies owns the PO, currency is INR, no existing ledger entry has that invoice identity, and the budget can accommodate another 1,250,000 minor units. At the final transaction, the same checks run again. Because the amount fits the PO's 2,500,000-minor-unit auto-post ceiling, the ledger gains one row and the invoice status becomes POSTED.

## Worker lifecycle

```mermaid
stateDiagram-v2
    [*] --> QUEUED
    QUEUED --> PROCESSING: atomic claim
    RETRY --> PROCESSING: next eligible scan
    PROCESSING --> RETRY: transient error or expired lease
    PROCESSING --> REVIEW: hard blocker / high value / Gemini
    PROCESSING --> REVIEW: exhausted attempts
    PROCESSING --> POSTED: atomic checks pass
    REVIEW --> POSTED: approval with fresh checks
    REVIEW --> REVIEW: approval blocked
    REVIEW --> REJECTED: reject
    POSTED --> [*]
    REJECTED --> [*]
```

The claim attempt count increments on claim, not on every graph node. A failed provider call stores a sanitized error and the next eligible timestamp. A new worker recovers expired claims before selecting records. Bounded retries prevent an unavailable API from being called indefinitely. The claim token and lease make delayed writers fail their finalization check.

## Spending and concurrency

Imagine two INR 60,000 review items against the same INR 100,000 PO. Both could initially be within budget. The first accepted approval commits INR 60,000. The second approval begins its own serialized write transaction, now sees only INR 40,000 remaining, and fails. The blocked attempt is also audited. This is why checking the balance only in a Streamlit form or before the model call would be unsafe.

Ledger and invoice status are changed within one transaction. If a transaction fails, both changes roll back. There is no external payment to coordinate. Real financial integration would need an outbox and downstream idempotency keys as well as authentication and authorization.

## Interview explanation

The system is a bounded autonomous workflow. It wakes without user interaction, classifies exceptions, schedules retries, reconciles real persisted state and performs an action against a mock ERP, under deterministic guardrails. A person is required for any successful Gemini extraction or high-value invoice. Model outputs are proposals, and the application controls actions. Explain that the persistent queue is implemented in SQLite, while LangGraph provides node routing; this version does not serialize intermediate graph state across restarts. Training/fine-tuning and vector retrieval are not part of this project.
