"""QA scenarios. Each test asserts the CORRECT behaviour, so a failure is a defect to fix."""
import io
import re
import uuid
from datetime import datetime, timedelta

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.config import settings
from app.database import SessionLocal, init_db
from app.main import app
from app.models.operations import CustomerPricingRule, LoadRecord
from app.services.quotation_automation import classify_customer_response

init_db()
KEY = {"X-API-Key": "qa-key"}
client = TestClient(app, raise_server_exceptions=False, headers=KEY)
anonymous_client = TestClient(app, raise_server_exceptions=False)
SENT: list = []


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    import app.routers.operations as ops
    import app.routers.quotations as quotes
    import app.routers.rfq as rfq
    import app.services.freight_engine.vehicle as vehicle

    from app.models.operations import LaneRateHistory
    with SessionLocal() as db:  # isolate tests from imported rates
        db.query(LaneRateHistory).delete()
        db.commit()
    SENT.clear()
    monkeypatch.setattr(settings, "API_SECRET_KEY", "qa-key")

    def fake(to, subject, body, **kw):
        SENT.append((to, subject, body))
        return {"message_id": f"<{uuid.uuid4()}@qa>"}

    for module in (ops, quotes, rfq):
        monkeypatch.setattr(module, "send_email", fake, raising=False)
    # never let a test overwrite the real master data
    copy = tmp_path / "vehicles.csv"
    copy.write_bytes(vehicle.VEHICLE_MASTER_CSV.read_bytes())
    monkeypatch.setattr(vehicle, "VEHICLE_MASTER_CSV", copy)


def csv_file(text):
    return {"file": ("data.csv", io.BytesIO(text.encode()), "text/csv")}


def new_quote(email=None, weight="30000", auto="false"):
    email = email or f"{uuid.uuid4().hex[:8]}@shipper.test"
    text = (
        "customer_name,customer_email,customer_phone,origin_city,origin_state,origin_zip,"
        "destination_city,destination_state,destination_zip,pickup_date,equipment_type,commodity,weight_lbs\n"
        f"Pat,{email},312-555-0100,Chicago,IL,60601,Dallas,TX,75201,2027-01-15,Dry Van,Paper,{weight}\n"
    )
    res = client.post("/api/v1/rfq/upload-csv-and-send", files=csv_file(text), data={"auto_send": auto})
    assert res.status_code == 201, res.text
    return res.json()["results"][0]


def approved_quote(**kw):
    q = new_quote(**kw)
    res = client.post(f"/api/quotations/{q['quotation_id']}/approve", headers=KEY)
    assert res.status_code == 200, res.text
    return q


def new_load():
    q = approved_quote()
    res = client.post(f"/api/v1/loads/from-quote/{q['quotation_id']}")
    assert res.status_code == 201, res.text
    return q, res.json()["id"]


def carrier():
    return client.post("/api/v1/carriers", json={"name": "C", "mc_number": uuid.uuid4().hex[:8]}).json()["id"]


# ---------------- API sweep ----------------
def routes():
    out = []

    def walk(items):
        for r in items:
            if isinstance(r, APIRoute):
                out.extend((m, r.path) for m in r.methods)
            elif hasattr(r, "original_router"):
                walk(r.original_router.routes)

    walk(app.routes)
    # the RFQ router is mounted under API_V1_STR
    return [(m, "/api/v1" + p if p == "/rfq" or p.startswith("/rfq/") else p) for m, p in out]


PUBLIC = {"/health", "/api/health", "/api/v1/leads", "/api/v1/trial-terms", "/api/v1/tools/roi-calculator",
          "/api/v1/tools/rfq-checklist", "/api/v1/tools/rfq-checklist.txt", "/api/v1/demo/run-synthetic"}
ALL = routes()


def fill(path):
    return re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)


@pytest.mark.parametrize("method,path", [r for r in ALL if r[1] not in PUBLIC])
def test_auth_required(method, path):
    res = anonymous_client.request(method, fill(path))
    assert res.status_code in (401, 403), f"anonymous request got {res.status_code}"


@pytest.mark.parametrize("method,path", ALL)
def test_no_crash(method, path):
    res = client.request(method, fill(path), headers={**KEY, "X-User-Role": "ADMIN"}, json={})
    assert res.status_code < 500 or res.status_code in (502, 503), res.text[:200]


# ---------------- Approval and margin ----------------
def test_auto_send_flag_sends_nothing():
    assert new_quote(auto="true")["sent"] is False and not SENT


def test_approve_then_send_once():
    q = approved_quote()
    assert client.post(f"/api/quotations/{q['quotation_id']}/send", headers=KEY).status_code == 200
    assert client.post(f"/api/quotations/{q['quotation_id']}/send", headers=KEY).status_code == 409
    assert len(SENT) == 1


def test_unapproved_quote_cannot_send():
    q = new_quote()
    assert client.post(f"/api/quotations/{q['quotation_id']}/send", headers=KEY).status_code == 409


def test_reviewed_price_is_saved():
    q = new_quote()
    url = f"/api/quotations/{q['quotation_id']}"
    client.patch(f"{url}/review", headers=KEY, json={"quote_amount": "9999"})
    saved = client.get(url, headers=KEY).json()["result"]["pricing"]["quote_amount"]
    assert saved == 9999, f"broker price lost, still {saved}"


@pytest.mark.parametrize("change", [{"draft_quote_amount": 99000}, {"customer_email": "other@else.test"}])
def test_edit_after_approval_revokes_approval(change):
    q = approved_quote()
    client.put(f"/api/v1/rfq/{q['rfq_id']}/quote", headers=KEY, json=change)
    res = client.post(f"/api/v1/rfq/{q['rfq_id']}/send-quote", headers=KEY)
    assert res.status_code == 409 and not SENT, f"sent without re-approval: {SENT[:1] and SENT[0][0]}"


def test_customer_margin_floor_applies_on_rfq_send_path():
    email = "vip-floor@shipper.test"
    client.post("/api/v1/customer-rules", json={"customer_email": email, "min_margin_percent": 40})
    q = new_quote(email=email)
    cost = client.get(f"/api/quotations/{q['quotation_id']}", headers=KEY).json()["carrier_cost_amount"]
    res = client.put(f"/api/v1/rfq/{q['rfq_id']}/quote", headers=KEY,
                     json={"draft_quote_amount": round(float(cost) * 1.2, 2), "status": "APPROVED"})
    assert res.status_code == 422, "16.7% margin approved although this customer's floor is 40%"


def test_customer_rule_sets_the_price_that_gets_approved():
    email = "rule-price@shipper.test"
    client.post("/api/v1/customer-rules",
                json={"customer_email": email, "min_margin_percent": 30, "default_markup_percent": 50})
    q = new_quote(email=email)
    res = client.post(f"/api/quotations/{q['quotation_id']}/approve", headers=KEY)
    assert res.status_code == 200, res.json()["detail"]


def test_expired_quote_cannot_be_sent():
    from app.models.quotation import QuotationCalculation
    q = approved_quote()
    with SessionLocal() as db:
        row = db.get(QuotationCalculation, q["quotation_id"])
        result = dict(row.result)
        result["pricing"] = {**result["pricing"], "valid_until": "2020-01-01 00:00 UTC"}
        row.result = result
        db.commit()
    assert client.post(f"/api/quotations/{q['quotation_id']}/send", headers=KEY).status_code == 409


def test_missing_weight_blocks_price_approval():
    q = new_quote(weight="")
    res = client.post(f"/api/quotations/{q['quotation_id']}/approve", headers=KEY)
    assert res.status_code == 422, "approved a quote with no shipment weight"


@pytest.mark.parametrize("reply", [
    "We cannot confirm this.", "This is not approved.", "Can you confirm the pickup time?",
    "We do not accept this rate.", "Please don't book it.",
])
def test_reply_is_not_read_as_acceptance(reply):
    assert classify_customer_response("Re: quote", reply)[0] != "ACCEPTED"


# ---------------- Loads ----------------
def status(load_id, **body):
    return client.patch(f"/api/v1/loads/{load_id}/status", json=body)


def test_cannot_dispatch_without_carrier():
    _, load = new_load()
    assert status(load, status="DISPATCHED").status_code == 409


def test_cannot_dispatch_unverified_carrier_in_two_steps():
    _, load = new_load()
    assert status(load, status="DRAFT", carrier_id=carrier()).status_code == 200
    assert status(load, status="DISPATCHED").status_code == 409


def test_unverified_carrier_blocked_in_one_step():
    _, load = new_load()
    assert status(load, status="DISPATCHED", carrier_id=carrier()).status_code == 409


def test_negative_carrier_rate_rejected():
    _, load = new_load()
    assert status(load, status="DRAFT", carrier_rate=-500).status_code == 422


def test_cannot_skip_to_pod_received():
    _, load = new_load()
    assert status(load, status="POD_RECEIVED").status_code == 409


def test_one_load_per_quote():
    q, _ = new_load()
    assert client.post(f"/api/v1/loads/from-quote/{q['quotation_id']}").status_code == 409


def test_rate_confirmation_needs_verified_carrier():
    _, load = new_load()
    assert client.get(f"/api/v1/loads/{load}/rate-confirmation.pdf").status_code == 409


def test_empty_pod_is_not_accepted():
    _, load = new_load()
    res = client.post(f"/api/v1/loads/{load}/pod", files={"file": ("pod.exe", io.BytesIO(b""), "application/x")})
    assert res.status_code in (400, 415, 422)


# ---------------- Data validation ----------------
RATE_HEAD = "origin_zip,destination_zip,equipment_type,carrier_cost,customer_rate,effective_date\n"


@pytest.mark.parametrize("row", [
    "60601,75201,Dry Van,nan,3000,2026-12-01",
    "60601,75201,Dry Van,inf,3000,2026-12-01",
    "60601,75201,Dry Van,2000,3000,not-a-date",
    ",,Dry Van,2000,3000,2026-12-01",
])
def test_bad_rate_row_rejected(row):
    res = client.post("/api/v1/rates/import-csv", files=csv_file(RATE_HEAD + row + "\n"))
    assert res.status_code < 500 and res.json()["imported_count"] == 0, res.text[:200]


def test_duplicate_rate_rows_skipped():
    row = "11111,22222,Dry Van,2000,2500,2026-12-01\n"
    res = client.post("/api/v1/rates/import-csv", files=csv_file(RATE_HEAD + row + row))
    assert res.json()["imported_count"] == 1


def test_customer_csv_rejects_impossible_margin():
    res = client.post("/api/v1/customers/import-csv",
                      files=csv_file("customer_email,min_margin_percent\nbad@x.test,100\n"))
    imported = res.json()["imported_count"]
    with SessionLocal() as db:
        db.query(CustomerPricingRule).filter_by(customer_email="bad@x.test").delete()
        db.commit()
    assert imported == 0


def test_bad_number_in_rfq_csv_is_a_client_error():
    res = client.post("/api/v1/rfq/upload-csv-and-send", files=csv_file("customer_email,weight_lbs\na@b.test,abc\n"))
    assert res.status_code < 500


@pytest.mark.parametrize("bad", ["nan", "inf"])
def test_bad_rate_row_does_not_break_quoting(bad):
    row = f"60601,75201,Dry Van,{bad},3000,2026-12-01\n"
    client.post("/api/v1/rates/import-csv", files=csv_file(RATE_HEAD + row))
    new_quote()


# ---------------- Retention ----------------
def test_retention_keeps_active_loads_and_customer_rules():
    from app.services.retention import purge_expired_data
    old = datetime.utcnow() - timedelta(days=800)
    with SessionLocal() as db:
        load = LoadRecord(status="IN_TRANSIT", created_at=old, updated_at=datetime.utcnow())
        rule = CustomerPricingRule(customer_email="loyal@x.test", created_at=old)
        db.add_all([load, rule])
        db.commit()
        load_id, rule_id = load.id, rule.id
        purge_expired_data(db)
        db.expire_all()
        assert db.get(LoadRecord, load_id) is not None, "in-transit load deleted"
        assert db.get(CustomerPricingRule, rule_id) is not None, "customer pricing rule deleted"


# ---------------- Tracker acceptance checks ----------------
def test_fr005_outcome_editable():
    q = approved_quote()
    client.post(f"/api/quotations/{q['quotation_id']}/send", headers=KEY)
    res = client.patch(f"/api/v1/rfq/{q['rfq_id']}/outcome", headers=KEY, json={"outcome": "WON"})
    assert res.status_code == 200, res.text


def test_fr025_rate_confirmation_has_parties_lane_rate():
    from app.services.parsers.pdf_parser import PDFParser
    _, load = new_load()
    cid = carrier()
    client.post(f"/api/v1/carriers/{cid}/verify-fmcsa", json={"verification_status": "VERIFIED"})
    status(load, status="TENDERED", carrier_id=cid)
    pdf = client.get(f"/api/v1/loads/{load}/rate-confirmation.pdf").content
    path = settings.UPLOAD_DIR + "/rc.pdf"
    open(path, "wb").write(pdf)
    text = PDFParser.parse_pdf_file(path)["full_text"]
    for part in ("Broker", "Shipper", "Carrier", "Chicago", "Dallas", "Agreed Carrier Rate", "Instructions"):
        assert part in text, part


@pytest.mark.parametrize("pickup", ["2020-01-05", "01/05/2020"])
def test_fr033_late_pickup_surfaced(pickup):
    with SessionLocal() as db:
        load = LoadRecord(status="DISPATCHED", pickup_date=pickup)
        db.add(load)
        db.commit()
        load_id = load.id
    late = client.get("/api/v1/exceptions").json()["late_pickups"]
    assert load_id in [x["load_id"] for x in late]


@pytest.mark.parametrize("term", ["Chicago", "Pat"])
def test_fr038_search_loads_by_lane_and_customer(term):
    _, load = new_load()
    found = client.get("/api/v1/loads", params={"search": term}).json()
    assert load in [x["id"] for x in found]
