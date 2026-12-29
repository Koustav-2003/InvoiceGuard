import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.app.config import Settings, ROOT
from backend.app.extraction import extract, Extraction, RetryableExtraction
from backend.app.main import create_app
from backend.app.models import ReviewRequest
from backend.app.store import Conflict, Store
from backend.worker import Worker


def fields(**changes):
    return {"vendor": "Northstar Office Supplies", "invoice_number": "TEST-01",
            "po_number": "PO-1001", "amount": "1000.01", "currency": "INR", **changes}


def source(**changes):
    return json.dumps(fields(**changes)).encode()


class InvoiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = Settings(data_dir=Path(self.temp.name), gemini_key="", interval=1, retry_base=1)
        self.worker = Worker(self.settings)
        self.store = self.worker.store

    def add(self, **changes):
        return self.store.ingest("invoice.json", source(**changes), "test")["id"]

    def row(self, id_):
        return next(r for r in self.store.invoices() if r["id"] == id_)

    def approve(self, id_, verified=True):
        return self.store.review_action(id_, ReviewRequest(reviewer="Tester", note="Checked source", verified=verified), "approve")

    def test_sample_data_without_key(self):
        for f in sorted((ROOT / "sample_invoices").iterdir()):
            self.store.ingest(f.name, f.read_bytes(), "sample")
        with patch("backend.app.extraction.gemini_extract") as model:
            self.worker.tick()
            model.assert_not_called()
        self.assertEqual(len(self.store.ledger()), 2)
        rows = {r["filename"][:2]: r for r in self.store.invoices()}
        self.assertEqual(rows["01"]["status"], "POSTED")
        self.assertIn("DUPLICATE_INVOICE", rows["02"]["hard"])
        self.assertIn("VENDOR_MISMATCH", rows["03"]["hard"])
        self.assertEqual(rows["04"]["review"], ["HIGH_VALUE"])
        self.assertIn("SPENDING_LIMIT", rows["05"]["hard"])
        self.assertEqual(rows["06"]["status"], "POSTED")
        self.assertIn("MISSING_PO", rows["07"]["hard"])
        self.assertIn("INVALID_AMOUNT", rows["08"]["hard"])
        self.assertIn("CURRENCY_MISMATCH", rows["09"]["hard"])
        self.assertEqual(rows["04"]["method"], "template_pdf")

    def test_exact_bytes_idempotent(self):
        data = source()
        first = self.store.ingest("a.json", data, "test")
        second = self.store.ingest("b.json", data, "test")
        self.assertTrue(second["duplicate_file"])
        self.assertEqual(first["id"], second["id"])
        self.worker.tick()
        self.worker.tick()
        self.assertEqual(len(self.store.ledger()), 1)
        self.assertIn("DUPLICATE_FILE", [e["event"] for e in self.store.history()])

    def test_semantic_duplicate_case_and_whitespace(self):
        a = self.add(invoice_number="T- 01")
        b = self.add(invoice_number=" t-01 ", vendor="northstar  OFFICE supplies")
        self.worker.tick()
        self.assertEqual(self.row(a)["status"], "POSTED")
        self.assertIn("DUPLICATE_INVOICE", self.row(b)["hard"])
        with self.assertRaises(Conflict):
            self.approve(b)
        self.assertEqual(len(self.store.ledger()), 1)

    def test_hard_rules_survive_human_approval(self):
        changes = [{ "amount": "-5" }, {"vendor":"Impostor"}, {"po_number":"PO-UNKNOWN"},
                   {"currency":"USD"}, {"amount":"100000.01"}, {"amount":"0"},
                   {"amount":"NaN"}, {"amount":"2.345"}, {"amount":True}]
        ids = [self.add(invoice_number=f"BAD-{n}", **change) for n, change in enumerate(changes)]
        self.worker.tick()
        for i in ids:
            with self.assertRaises(Conflict):
                self.approve(i)
            self.assertEqual(self.row(i)["status"], "REVIEW")
        self.assertEqual(self.store.ledger(), [])

    def test_high_value_rechecks_budget_after_other_approval(self):
        a = self.add(invoice_number="H1", amount="60000")
        b = self.add(invoice_number="H2", amount="60000")
        self.worker.tick()
        self.assertEqual(self.approve(a), "POSTED")
        with self.assertRaises(Conflict):
            self.approve(b)
        self.assertIn("SPENDING_LIMIT", self.row(b)["hard"])
        self.assertEqual(self.store.orders()[0]["remaining_minor"], 4_000_000)

    def test_concurrent_approval_cannot_overspend(self):
        ids = [self.add(invoice_number=f"R{i}", amount="60000") for i in range(2)]
        self.worker.tick()
        def attempt(id_):
            try:
                return self.approve(id_)
            except Conflict:
                return "BLOCKED"
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, ids))
        self.assertCountEqual(results, ["POSTED", "BLOCKED"])
        self.assertEqual(len(self.store.ledger()), 1)

    def test_duplicate_pending_high_value(self):
        a = self.add(amount="30000", invoice_number="H-1")
        b = self.add(amount="31000", invoice_number="h-1")
        self.worker.tick()
        self.assertIn("DUPLICATE_INVOICE", self.row(b)["hard"])
        self.assertEqual(self.approve(a), "POSTED")
        with self.assertRaises(Conflict):
            self.approve(b)

    def test_gemini_requires_verification_and_no_auto_post(self):
        receipt = self.store.ingest("unstructured.txt", b"An informal invoice", "test")
        with patch("backend.app.workflow.extract", return_value=Extraction(fields(), "gemini", model="mock")):
            self.worker.tick()
        i = receipt["id"]
        self.assertEqual(self.row(i)["status"], "REVIEW")
        self.assertEqual(self.store.ledger(), [])
        with self.assertRaises(Conflict):
            self.approve(i, verified=False)
        self.assertEqual(self.approve(i), "POSTED")
        self.assertEqual(self.row(i)["verified"], 1)
        with self.assertRaises(Conflict):
            self.approve(i)
        self.assertEqual(len(self.store.ledger()), 1)

    def test_invalid_gemini_fields_cannot_be_approved(self):
        self.store.ingest("unstructured.txt", b"Informal", "test")
        with patch("backend.app.workflow.extract", return_value=Extraction(fields(amount="999999"), "gemini")):
            self.worker.tick()
        with self.assertRaises(Conflict):
            self.approve(1)
        self.assertEqual(self.store.ledger(), [])

    def test_retry_exhausted(self):
        i = self.add()
        with patch("backend.app.workflow.extract", side_effect=RetryableExtraction("Gemini HTTP 503.")):
            for j in range(3):
                self.worker.tick()
                if j < 2:
                    self.assertEqual(self.row(i)["status"], "RETRY")
                    with self.store.connect(write=True) as db:
                        db.execute("UPDATE invoices SET next_attempt=0 WHERE id=?", (i,))
        self.assertEqual(self.row(i)["status"], "REVIEW")
        self.assertEqual(self.row(i)["attempts"], 3)
        self.assertIn("ATTEMPTS_EXHAUSTED", self.row(i)["hard"])
        with self.assertRaises(Conflict):
            self.approve(i)
        self.worker.tick()
        self.assertEqual(self.row(i)["attempts"], 3)

    def test_restart_recovers_expired_claim_and_fences_old_worker(self):
        i = self.add()
        old = self.store.recover_and_claim()
        with self.store.connect(write=True) as db:
            db.execute("UPDATE invoices SET lease_until=0 WHERE id=?", (i,))
        restarted = Worker(self.settings)
        job = restarted.store.recover_and_claim()
        self.assertNotEqual(old["claim_token"], job["claim_token"])
        with self.assertRaises(Conflict):
            self.store.finalize(i, old["claim_token"], Extraction(fields(),"json"), "post")
        restarted.graph.invoke({"job": job})
        self.assertEqual(self.row(i)["status"], "POSTED")
        self.assertEqual(len(self.store.ledger()), 1)
        self.assertIn("RECOVERED", [r["event"] for r in self.store.history()])

    def test_source_reject_and_persistence(self):
        i = self.add(amount="33333")
        self.worker.tick()
        self.assertEqual(self.store.review_action(i, ReviewRequest(reviewer="Tester",note="Rejected by reviewer"),"reject"), "REJECTED")
        store = Store(self.settings)
        store.initialize()
        self.assertEqual(store.source(i)[1], source(amount="33333"))
        self.assertEqual(store.invoices()[0]["status"], "REJECTED")
        self.assertEqual(store.ledger(), [])

    def test_api_upload_preview_review_and_errors(self):
        with TestClient(create_app(self.settings)) as client:
            self.assertEqual(client.get("/health").status_code, 200)
            self.assertEqual(client.get("/invoices/999/source").status_code, 404)
            self.assertEqual(client.post("/invoices", files={"file": ("bad.exe", b"foo")}).status_code, 400)
            self.assertEqual(client.post("/invoices", files={"file": ("empty.json", b"")}).status_code, 400)
            res = client.post("/invoices", files={"file": ("high.json", source(amount="50000"))})
            self.assertEqual(res.status_code, 202)
            i = res.json()["id"]
            self.assertEqual(client.get(f"/invoices/{i}/source").content, source(amount="50000"))
            self.assertEqual(client.get(f"/invoices/{i}/preview").json()["kind"], "text")
            self.worker.tick()
            self.assertEqual(client.post(f"/invoices/{i}/approve", json={"reviewer":"A","note":"Checked","override": True}).status_code, 422)
            self.assertEqual(client.post(f"/invoices/{i}/approve", json={"reviewer":"A","note":"Checked"}).status_code, 200)
            self.assertEqual(client.post(f"/invoices/{i}/approve", json={"reviewer":"A","note":"Again"}).status_code, 409)
            self.assertEqual(len(client.get("/ledger").json()), 1)
            self.assertEqual(client.get("/dashboard").status_code, 200)
            self.assertEqual(client.get("/health", headers={"Origin":"https://example.com"}).status_code, 403)

    def test_pdf_preview_api(self):
        with TestClient(create_app(self.settings)) as client:
            pdf = ROOT / "sample_invoices/04_high_value.pdf"
            i = client.post("/invoices", files={"file":(pdf.name,pdf.read_bytes(),"application/pdf")}).json()["id"]
            self.assertEqual(client.get(f"/invoices/{i}/preview").json()["pages"], 1)
            self.assertTrue(client.get(f"/invoices/{i}/pages/1").content.startswith(b"\x89PNG"))
            self.assertEqual(client.get(f"/invoices/{i}/pages/2").status_code, 422)

    def test_json_duplicate_keys_are_not_silently_repaired(self):
        inv = b'{"vendor":"test","vendor":"changed"}'
        self.assertTrue(extract(self.settings,"bad.json",inv).issue)
        with patch("backend.app.extraction.gemini_extract") as fn:
            self.assertTrue(extract(self.settings,"bad.json",inv).issue)
            fn.assert_not_called()

    def test_free_form_without_key_goes_to_review(self):
        i = self.store.ingest("note.txt", b"Please bill for some materials.", "test")["id"]
        self.worker.tick()
        self.assertEqual(self.row(i)["status"], "REVIEW")
        self.assertIn("EXTRACTION_UNRESOLVED", self.row(i)["hard"])

    def test_gemini_protocol_mock(self):
        settings = Settings(data_dir=self.settings.data_dir, gemini_key="fake")
        response = httpx.Response(200, json={"modelVersion":"mock-version","candidates":[
            {"finishReason":"STOP","content":{"parts":[{"text":json.dumps(fields())}]}}]})
        with patch("backend.app.extraction.httpx.post", return_value=response) as http:
            got = extract(settings,"loose.txt",b"Pay invoice please.")
            self.assertEqual(got.method, "gemini")
            self.assertEqual(got.fields, fields())
            call = http.call_args
            self.assertIn("gemini-3.5-flash-lite:generateContent", call.args[0])
            self.assertEqual(call.kwargs["headers"]["x-goog-api-key"], "fake")
            self.assertEqual(call.kwargs["json"]["generationConfig"]["responseMimeType"], "application/json")
        with patch("backend.app.extraction.httpx.post", return_value=httpx.Response(429)):
            with self.assertRaises(RetryableExtraction):
                extract(settings,"loose.txt",b"Pay invoice please.")


if __name__ == "__main__":
    unittest.main()
