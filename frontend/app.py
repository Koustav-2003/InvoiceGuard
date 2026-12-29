"""Dashboard for InvoiceGuard. All business decisions remain in the backend."""
import os
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import httpx
import streamlit as st
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
BASE = os.getenv("BACKEND_URL", f"http://127.0.0.1:{os.getenv('API_PORT', '8000')}").rstrip("/")

st.set_page_config(page_title="InvoiceGuard", page_icon="🛡️", layout="wide")
if os.getenv("INVOICEGUARD_CLOUD_DEMO") == "1":
    st.warning("Public demo: everyone shares this data, which may be erased on restart. Use synthetic invoices only.")
st.markdown("""
<style>
.stApp {background:#0b1020;color:#e8edff}
header[data-testid="stHeader"] {background:#0b1020}
.block-container {max-width:1220px;padding:2rem 2rem 4rem}
[data-testid="stToolbar"] {visibility:hidden}
[data-testid="stMetric"] {background:#151e31;border:1px solid #2a3650;border-radius:14px;padding:1rem 1.15rem}
div[data-testid="stForm"] {background:#121a2c;border:1px solid #2a3650;border-radius:14px;padding:1rem}
div[data-testid="stExpander"] {background:#121a2c;border:1px solid #2a3650;border-radius:10px}
.hero-title {font-size:clamp(2rem,4.7vw,3.4rem);font-weight:760;line-height:1.1;letter-spacing:-.045em;color:#f4f6ff;margin:0.2rem 0 .4rem}
.brand {color:#a99bf9;text-transform:uppercase;font-size:.83rem;letter-spacing:.14em;font-weight:700}
.sub {color:#a9b6d1;font-size:1.04rem;margin-bottom:1.3rem}
.stTabs [data-baseweb="tab-list"] {gap:1rem}
</style>
""", unsafe_allow_html=True)


def call(method, path, *, binary=False, **kwargs):
    try:
        response = httpx.request(method, BASE + path, timeout=20, trust_env=False, **kwargs)
        if response.is_error:
            try:
                detail = response.json().get("detail", response.reason_phrase)
            except ValueError:
                detail = response.reason_phrase
            st.error(str(detail))
            return None
        return response.content if binary else response.json()
    except (httpx.RequestError, ValueError):
        st.error("Cannot reach the local API. Check the terminal running start.py.")
        return None


def timestamp(value):
    return datetime.fromtimestamp(value).strftime("%d %b %Y · %H:%M:%S") if value else "—"


def money(minor, currency):
    return f"{currency} {Decimal(minor) / 100:,.2f}"


def amount(row):
    fields = row["fields"]
    return f"{fields.get('currency') or '—'} {fields.get('amount') or '—'}"


LABELS = {"QUEUED": "Queued", "PROCESSING": "Processing", "RETRY": "Retry scheduled",
          "REVIEW": "Needs review", "POSTED": "Posted", "REJECTED": "Rejected"}


def invoice_label(row):
    return f"#{row['id']} · {row['fields'].get('invoice_number') or row['filename']} · {LABELS[row['status']]}"


def status_table(rows):
    if not rows:
        st.info("No invoices in this view.")
        return
    st.dataframe([{"ID": r["id"], "Invoice": r["fields"].get("invoice_number") or r["filename"],
                   "Vendor": r["fields"].get("vendor") or "—", "PO": r["fields"].get("po_number") or "—",
                   "Amount": amount(r), "Status": LABELS[r["status"]],
                   "Attempts": r["attempts"], "Updated": timestamp(r["updated_at"])} for r in rows],
                 hide_index=True, width="stretch")


def details(row):
    fields = row["fields"]
    st.write(f"**{row['filename']}**")
    st.caption(f"#{row['id']} · {LABELS[row['status']]} · {row['origin']} · created {timestamp(row['created_at'])}")
    left, right = st.columns(2)
    left.write("Vendor")
    left.write(fields.get("vendor") or "—")
    right.write("Invoice number")
    right.write(fields.get("invoice_number") or "—")
    left.write("Purchase order")
    left.write(fields.get("po_number") or "—")
    right.write("Amount")
    right.write(amount(row))
    st.caption(f"Extraction: {row['method'] or 'Pending'}" + (f" · {row['model']}" if row["model"] else ""))
    if row["hard"]:
        st.error("Hard blockers: " + ", ".join(x.replace("_", " ").title() for x in row["hard"]))
    if row["review"]:
        st.warning("Review flags: " + ", ".join(x.replace("_", " ").title() for x in row["review"]))
    if row["error"]:
        st.caption(row["error"])
    if row["status"] == "RETRY":
        st.info(f"Next eligible attempt: {timestamp(row['next_attempt'])}")
    if row["reviewer"]:
        st.caption(f"Reviewer: {row['reviewer']} · {row['review_note']}")


def source_view(row, scope):
    i = row["id"]
    with st.expander("Original document", expanded=True):
        preview = call("GET", f"/invoices/{i}/preview")
        if preview:
            if preview["kind"] == "pdf":
                page = st.number_input("Page", min_value=1, max_value=preview["pages"],
                                       value=1, step=1, key=f"page-{scope}-{i}")
                data = call("GET", f"/invoices/{i}/pages/{page}", binary=True)
                if data:
                    st.image(data, width="stretch")
            else:
                st.code(preview["text"], language="json" if row["filename"].lower().endswith(".json") else "text")
        if st.button("Prepare original download", key=f"prepare-{scope}-{i}"):
            data = call("GET", f"/invoices/{i}/source", binary=True)
            if data is not None:
                st.session_state[f"download-{scope}-{i}"] = data
        data = st.session_state.get(f"download-{scope}-{i}")
        if data is not None:
            st.download_button("Download source", data, file_name=row["filename"], mime="application/octet-stream",
                               key=f"download-btn-{scope}-{i}")


st.markdown('<div class="brand">INVOICEGUARD</div><div class="hero-title">Invoices, under control.</div>'
            '<div class="sub">Automated purchase-order reconciliation and human review.</div>', unsafe_allow_html=True)

if "notice" in st.session_state:
    st.success(st.session_state.pop("notice"))

top1, top2 = st.columns([4, 1])


@st.fragment(run_every=5)
def heartbeat():
    worker = call("GET", "/worker")
    if worker:
        if worker["online"]:
            st.success(f"Worker online · {worker['phase'].title()} · scans every {worker['scan_interval']}s")
        else:
            st.warning("Worker offline or heartbeat stale. Start the worker to process invoices.")
        st.caption(f"Last heartbeat {timestamp(worker['heartbeat'])}  |  Last scan {timestamp(worker['last_scan'])}")


with top1:
    heartbeat()
with top2:
    st.button("Refresh dashboard", width="stretch")
data = call("GET", "/dashboard")
if data is None:
    st.stop()
invoices, orders, ledger = data["invoices"], data["orders"], data["ledger"]
worker = data["worker"]
metric = st.columns(4)
metric[0].metric("Received", len(invoices))
metric[1].metric("In progress", sum(r["status"] in ("QUEUED", "PROCESSING", "RETRY") for r in invoices))
metric[2].metric("Needs review", sum(r["status"] == "REVIEW" for r in invoices))
metric[3].metric("Ledger entries", len(ledger))

overview, review, po_tab, ledger_tab, audit_tab = st.tabs(["Invoices", "Review queue", "Purchase orders", "Ledger", "Audit log"])
with overview:
    st.subheader("Receive invoices")
    left, right = st.columns([2, 1])
    with left:
        with st.form("upload"):
            files = st.file_uploader("Upload PDF, TXT or JSON", type=["pdf", "txt", "json"], accept_multiple_files=True)
            st.caption("Files are stored locally and queued for the worker. 10 MB per document.")
            if st.form_submit_button("Queue invoices", type="primary", width="stretch"):
                if not files:
                    st.warning("Select at least one document.")
                else:
                    accepted = []
                    for file in files:
                        result = call("POST", "/invoices", files={"file": (file.name, file.getvalue(), file.type)})
                        if result:
                            accepted.append(result)
                    if accepted:
                        fresh = sum(not r["duplicate_file"] for r in accepted)
                        st.session_state.notice = f"{fresh} new invoices queued · {len(accepted)-fresh} identical files already received."
                        st.rerun()
    with right:
        with st.container(border=True):
            st.markdown("**Folder monitoring**")
            st.code("data/inbox/", language="text")
            st.caption("Drop invoices here. The worker keeps running with this browser closed.")
            if st.button("Load demo invoices", width="stretch"):
                loaded = call("POST", "/samples")
                if loaded is not None:
                    st.session_state.notice = f"Demo loaded · {sum(not r['duplicate_file'] for r in loaded)} new documents queued."
                    st.rerun()
            st.caption("Synthetic examples require no API key.")
    st.info("Simulated ERP only. No bank connections or real payments.")
    if worker["gemini_configured"]:
        st.caption(f"Gemini enabled · {worker['gemini_model']}. Free-form documents may be sent to Google for extraction. Use synthetic data.")
    else:
        st.caption("Gemini disabled. Complete JSON and labeled templates work locally. Other documents enter review.")
    st.subheader("Processing history")
    selected_status = st.selectbox("Filter status", ["All", *LABELS], format_func=lambda s: LABELS.get(s,s))
    rows = [r for r in invoices if selected_status == "All" or r["status"] == selected_status]
    status_table(rows)
    if rows:
        by_id = {r["id"]: r for r in rows}
        selected = st.selectbox("Inspect invoice", list(by_id), format_func=lambda i: invoice_label(by_id[i]))
        a, b = st.columns([1, 1.15])
        with a:
            details(by_id[selected])
        with b:
            source_view(by_id[selected], "all")

with review:
    st.subheader("Human review")
    queue = [r for r in invoices if r["status"] == "REVIEW"]
    if not queue:
        st.success("Review queue is clear.")
    else:
        status_table(queue)
        by_id = {r["id"]: r for r in queue}
        i = st.selectbox("Choose invoice to review", list(by_id), format_func=lambda x: invoice_label(by_id[x]), key="review_id")
        row = by_id[i]
        a, b = st.columns([1, 1.15])
        with a:
            details(row)
            st.caption("Approval re-checks the PO, duplicate identity and current remaining budget. Hard blockers cannot be overridden. Reject and submit a corrected document if fields are wrong.")
            with st.form(f"review-{i}"):
                reviewer = st.text_input("Reviewer name", max_chars=160)
                note = st.text_area("Decision note", max_chars=1000, placeholder="Why are you approving or rejecting?")
                verified = st.checkbox("I checked all extracted fields against the original source.")
                yes, no = st.columns(2)
                approve = yes.form_submit_button("Approve", type="primary", width="stretch")
                reject = no.form_submit_button("Reject", width="stretch")
                if approve or reject:
                    if not reviewer.strip() or not note.strip():
                        st.error("Reviewer and decision note are required.")
                    elif approve and row["method"] == "gemini" and not verified:
                        st.error("Confirm the source fields before approving AI-extracted invoices.")
                    else:
                        result = call("POST", f"/invoices/{i}/{'approve' if approve else 'reject'}",
                                      json={"reviewer": reviewer, "note": note, "verified": verified})
                        if result:
                            st.session_state.notice = f"Invoice #{i} {LABELS[result['status']].lower()}."
                            st.rerun()
        with b:
            source_view(row, "review")

with po_tab:
    st.subheader("Purchase orders")
    cols = st.columns(2)
    for index, po in enumerate(orders):
        with cols[index % 2]:
            with st.container(border=True):
                st.markdown(f"**{po['po_number']} · {po['vendor']}**")
                st.metric("Remaining budget", money(po["remaining_minor"], po["currency"]))
                st.progress(min(1.0, po["spent_minor"]/po["budget_minor"]))
                st.caption(f"Committed {money(po['spent_minor'], po['currency'])} / {money(po['budget_minor'], po['currency'])}")
                st.caption(f"Auto-post ceiling per invoice · {money(po['auto_limit_minor'], po['currency'])}")
    st.caption("Mock purchase orders are seeded once. Budgets and automatic ceilings are enforced per PO in its currency.")

with ledger_tab:
    st.subheader("Simulated ERP ledger")
    totals = st.columns(2)
    for c, cur in zip(totals, ("INR", "USD")):
        c.metric(f"Posted · {cur}", money(sum(r["amount_minor"] for r in ledger if r["currency"] == cur), cur))
    if ledger:
        st.dataframe([{"Ledger ID": r["id"], "Invoice": r["invoice_number"], "PO": r["po_number"],
                       "Vendor": r["vendor"], "Amount": money(r["amount_minor"], r["currency"]),
                       "Posted by": r["posted_by"], "Posted at": timestamp(r["posted_at"])} for r in ledger],
                     hide_index=True, width="stretch")
    else:
        st.info("No ledger entries yet.")
    st.caption("A ledger entry records a simulated accounts-payable posting. It never transfers money.")

with audit_tab:
    st.subheader("Audit trail")
    events = call("GET", "/audit", params={"limit": 500})
    if events:
        types = st.multiselect("Event types", sorted({e["event"] for e in events}))
        st.dataframe([{"Time": timestamp(e["created_at"]), "Invoice ID": e["invoice_id"], "Event": e["event"],
                       "Actor": e["actor"], "Message": e["message"]} for e in events if not types or e["event"] in types],
                     hide_index=True, width="stretch")
        ev_by_id = {e["id"]: e for e in events}
        eid = st.selectbox("Inspect event details", list(ev_by_id), format_func=lambda id_: f"#{id_} · {ev_by_id[id_]['event']}")
        st.json(ev_by_id[eid]["details"])
    elif events is not None:
        st.info("No audit events yet.")
    st.caption("Latest 500 events shown. All audit entries remain in SQLite.")
