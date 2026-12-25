"""Device identity verification gate (v5). Covers the 15 scenarios of the specification at API level, plus unit tests of the comparison rules.

IMPORTANT: provider traffic is a PROTOCOL-LEVEL MOCK (httpx.MockTransport answering in the Gemini response format). The application code never fabricates a reading:
every reading, visual judgement and damage observation below is scripted by the TEST for the exact image bytes it uploads. These tests prove the gate logic, the
persistence and the access control. They do NOT prove that a real Gemini key works or that the real model reads labels correctly."""
import base64
import json
from datetime import date

import httpx
import pytest

from app.ai import identity as I
from app.ai import service
from app.config import settings
from app.database import SessionLocal
from app.models import AuditRecord, Claim, ClaimImage, DamageAssessmentRun, IdentityReview, IdentityVerificationRun
from tests.conftest import login
from tests.helpers_v3 import add_asset_with, approve_evidence, make_img, png, register_login, textured, warped

KEY = "test-gemini-key-NOT-REAL"
SERIAL = "PF3ABC123"


def gemini_ok(payload):
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}, "finishReason": "STOP"}], "usageMetadata": {}})


def field(value=None, raw=None, conf=0.95):
    if value is None:
        return {"raw_text": "", "value": "UNKNOWN", "confidence": 0.0}
    return {"raw_text": raw if raw is not None else value, "value": value, "confidence": conf}


def reading(brand="Lenovo", family="IdeaPad", model="IdeaPad Slim 3", number="82XB", serial=SERIAL, view="back"):
    return {"view_seen": view, "device_type_seen": "laptop", "brand": field(brand), "product_family": field(family), "model_name": field(model), "model_number": field(number),
            "serial_number": field(serial, f"S/N: {serial}" if serial else None), "regulatory_text": [], "characteristics": ["15 inch", "full size keyboard"], "notes": ""}


VIS_OK = {"model_appearance": "consistent", "unit_indicators": "none_visible", "confidence": 0.9, "characteristics": [{"name": "chassis", "result": "consistent", "note": ""}, {"name": "ports", "result": "consistent", "note": ""}], "notes": ""}
VIS_BAD = {"model_appearance": "inconsistent", "unit_indicators": "none_visible", "confidence": 0.9, "characteristics": [{"name": "keyboard_layout", "result": "inconsistent", "note": "different"}], "notes": ""}
VIS_WEAK = {"model_appearance": "cannot_tell", "unit_indicators": "none_visible", "confidence": 0.3, "characteristics": [], "notes": ""}
DMG_SCREEN = {"findings": [{"category": "Cracked display", "confidence": 0.86, "explanation": "A crack runs across the lower left of the screen.", "severity": "moderate", "present_in_registered_photo": "no"}],
              "declared_damage_visible": "yes", "notes": ""}
DMG_NONE = {"findings": [], "declared_damage_visible": "no", "notes": ""}


class Provider:
    """Scripts the provider per image bytes. calls = every request received (kind, bytes)."""

    def __init__(self):
        self.reads, self.visual, self.damage, self.calls, self.fail = {}, {"front": VIS_OK, "back": VIS_OK}, DMG_SCREEN, [], False

    def handler(self, request):
        body = json.loads(request.content)
        parts = body["contents"][0]["parts"]
        prompt = parts[0]["text"]
        imgs = [base64.b64decode(p["inlineData"]["data"]) for p in parts[1:]]
        kind = "read" if '"title": "DeviceReading"' in prompt else "visual" if '"title": "VisualComparison"' in prompt else "damage" if '"title": "DamageObservation"' in prompt else "other"
        self.calls.append((kind, imgs))
        if self.fail:
            return httpx.Response(503)
        if kind == "read":
            return gemini_ok(self.reads.get(imgs[0], reading()))
        if kind == "visual":
            return gemini_ok(self.visual["front" if "of the front of" in prompt else "back"])
        if kind == "damage":
            return gemini_ok(self.damage)
        return httpx.Response(400)

    def n(self, kind):
        return sum(1 for k, _ in self.calls if k == kind)


@pytest.fixture()
def prov(monkeypatch):
    p = Provider()
    monkeypatch.setattr(settings, "AI_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", KEY)
    monkeypatch.setattr(settings, "GEMINI_MODEL", "gemini-test-model")
    monkeypatch.setattr(settings, "AI_MAX_RETRIES", 0)
    monkeypatch.setattr(settings, "AI_VERIFY_MODE", "auto")
    monkeypatch.setattr(settings, "IDENTITY_GATE", "on")
    monkeypatch.setattr(service, "_TRANSPORT", httpx.MockTransport(p.handler))
    monkeypatch.setattr(service, "_sleep", lambda s: None)
    return p


class Case:
    """A registered Lenovo laptop (serial PF3ABC123) with front and back registration photographs, an active policy and an open claim."""

    def __init__(self, client, username="tester", seed=11):
        self.client = client
        self.h = register_login(client, username)
        self.reg_front, self.reg_back = png(textured(seed, "LENOVO")), png(textured(seed + 1, "82XB"))
        r = add_asset_with(client, self.h, self.reg_front, self.reg_back, invoice=make_img(5), brand="Lenovo", model="IdeaPad Slim 3", serial=SERIAL if username == "tester" else "ZX8QRS456")
        assert r.status_code == 201, r.text
        self.asset = r.json()
        assert approve_evidence(client, self.asset["id"]).status_code == 200
        p = client.post(f"/api/v2/assets/{self.asset['id']}/purchase", json={"accept_terms": True}, headers=self.h)
        assert p.status_code == 201, p.text
        c = client.post("/api/v2/claims", json={"asset_id": self.asset["id"], "incident_date": str(date.today()), "incident_type": "Accidental Damage", "damage_type": "Broken screen",
                                                "description": "My laptop fell off the desk and the screen cracked badly."}, headers=self.h)
        assert c.status_code == 201, c.text
        self.cid = c.json()["id"]
        self.front, self.back = png(warped(textured(seed, "LENOVO"), 8, 0.9)), png(warped(textured(seed + 1, "82XB"), 6, 0.92))

    def up(self, role, data, name=None):
        return self.client.post(f"/api/v2/claims/{self.cid}/images", files={"file": (name or f"{role}.png", data, "image/png")}, data={"role": role}, headers=self.h)

    def upload(self, front=True, back=True, extra=()):
        if front:
            assert self.up("front", self.front).status_code == 201
        if back:
            assert self.up("back", self.back).status_code == 201
        for i, d in enumerate(extra):
            assert self.up("additional", d, f"extra{i}.png").status_code == 201

    def verify(self):
        r = self.client.post(f"/api/v2/claims/{self.cid}/verify", headers=self.h)
        assert r.status_code == 200, r.text
        return r.json()

    def identity(self, claim=None):
        return (claim or self.client.get(f"/api/v2/claims/{self.cid}", headers=self.h).json())["identity"]


def match_reads(p, c):
    for d in (c.reg_front, c.reg_back):
        p.reads[d] = reading(view="back" if d == c.reg_back else "front")
    p.reads[c.front] = reading(number=None, serial=None, view="front")
    p.reads[c.back] = reading()


@pytest.fixture()
def case(client, prov):
    c = Case(client)
    match_reads(prov, c)
    return c


def status_of(claim):
    return claim["identity"]["status"]


# 1 ------------------------------------------------------------------------------------------------------------------------------------------------------------
def test_1_same_registered_device_front_and_back_is_verified(case, prov):
    case.upload()
    d = case.verify()
    assert status_of(d) == "VERIFIED" and d["identity"]["damage_allowed"] is True
    A = d["identity"]["report"]["A_identity"]
    assert A["comparisons"]["serial"]["status"] == "MATCH" and A["comparisons"]["brand"]["status"] == "MATCH"
    assert A["comparisons"]["front_photo"]["verdict"] == "consistent" and A["comparisons"]["back_photo"]["verdict"] == "consistent"
    assert A["scenario"] == "SAME_REGISTERED_DEVICE" and A["confidence"]["score"] >= 0.85
    assert prov.n("damage") >= 1  # damage is assessed only after identity
    first_damage = next(i for i, (k, _) in enumerate(prov.calls) if k == "damage")
    assert all(k != "damage" for k, _ in prov.calls[:first_damage]) and first_damage > 0
    assert d["status"] == "Exceptional Review Required" and d["awaiting_staff_confirmation"] is True  # a person still confirms; the AI never settles


def test_1b_student_report_never_contains_the_full_serial_or_raw_text(case, prov):
    case.upload()
    d = case.verify()
    txt = json.dumps(d)
    assert SERIAL not in txt and "S/N" not in txt and "staff" not in d["identity"]
    assert d["identity"]["report"]["A_identity"]["registered"]["serial_number"].endswith("C123") and "PF3A" not in d["identity"]["report"]["A_identity"]["registered"]["serial_number"]
    with SessionLocal() as db:
        logged = json.dumps([a.detail for a in db.query(AuditRecord).all()])
        assert SERIAL not in logged and KEY not in logged


# 2 ------------------------------------------------------------------------------------------------------------------------------------------------------------
def test_2_same_brand_different_model_is_a_mismatch_and_skips_damage(case, prov):
    prov.reads[case.back] = reading(family="IdeaPad", model="IdeaPad Gaming 3", number="82K1", serial=None)
    case.upload()
    d = case.verify()
    assert status_of(d) == "MISMATCH" and d["identity"]["report"]["A_identity"]["scenario"] == "SAME_BRAND_DIFFERENT_MODEL"
    assert prov.n("damage") == 0 and d["identity"]["report"]["B_damage"]["performed"] is False and d["report"]["damage_detection"]["status"] == "Not run"
    assert d["status"] == "Exceptional Review Required" and d["payable_amount"] is None


# 3 ------------------------------------------------------------------------------------------------------------------------------------------------------------
def test_3_dell_image_for_a_registered_lenovo(case, prov):
    dell = reading(brand="Dell", family="Inspiron", model="Inspiron 15 3520", number="P106F", serial="DL9XYZ777")
    prov.reads[case.back] = dell
    prov.reads[case.front] = reading(brand="Dell", family="Inspiron", model="Inspiron 15 3520", number=None, serial=None, view="front")
    case.upload()
    d = case.verify()
    assert status_of(d) == "MISMATCH" and d["identity"]["report"]["A_identity"]["scenario"] == "DIFFERENT_BRAND"
    assert "brand" in " ".join(d["identity"]["report"]["A_identity"]["explanation"]).lower() and prov.n("damage") == 0


# 4 ------------------------------------------------------------------------------------------------------------------------------------------------------------
def test_4_same_model_conflicting_serial_goes_to_manual_review(case, prov):
    prov.reads[case.back] = reading(serial="PF3XYZ999")
    case.upload()
    d = case.verify()
    A = d["identity"]["report"]["A_identity"]
    assert status_of(d) == "MANUAL_REVIEW_REQUIRED" and A["scenario"] == "SAME_MODEL_DIFFERENT_DEVICE" and A["comparisons"]["serial"]["status"] == "DIFFERENT"
    assert "matching model does not show" in " ".join(A["explanation"]) and prov.n("damage") == 0 and d["status"] == "Exceptional Review Required"


# 5 ------------------------------------------------------------------------------------------------------------------------------------------------------------
def test_5_unreadable_model_label_asks_for_a_clearer_back_photograph(case, prov):
    prov.reads[case.back] = reading(number=None, serial=None, model=None, family=None)
    case.upload()
    d = case.verify()
    A = d["identity"]["report"]
    assert status_of(d) == "INSUFFICIENT_EVIDENCE" and d["status"] == "More Evidence Required"
    steps = A["D_next_steps"]["replace_photographs"]
    assert steps and steps[0]["role"] == "back" and steps[0]["problem"] == "label_unreadable" and prov.n("damage") == 0


# 6, 7 ---------------------------------------------------------------------------------------------------------------------------------------------------------
def test_6_missing_front_photograph_is_requested_without_calling_the_provider(case, prov):
    case.upload(front=False)
    d = case.verify()
    assert status_of(d) == "INSUFFICIENT_EVIDENCE" and d["identity"]["report"]["D_next_steps"]["replace_photographs"][0] == {"role": "front", "problem": "missing", "instruction": "Upload the front photograph. It is required."}
    assert prov.calls == [] and d["identity"]["report"]["C_evidence"]["missing_evidence"]


def test_7_missing_back_photograph_is_requested(case, prov):
    case.upload(back=False)
    d = case.verify()
    assert status_of(d) == "INSUFFICIENT_EVIDENCE" and [r["role"] for r in d["identity"]["report"]["D_next_steps"]["replace_photographs"]] == ["back"] and prov.calls == []


# 8 ------------------------------------------------------------------------------------------------------------------------------------------------------------
def test_8_low_resolution_is_refused_with_an_explanation_and_blur_asks_for_replacement(case, prov):
    r = case.up("front", make_img(3, size=(200, 150)))
    assert r.status_code == 422 and "too small" in r.json()["detail"] and "320" in r.json()["detail"]  # explicit refusal, never a silent discard
    blurry = case.up("front", make_img(4, blur=True))
    assert blurry.status_code == 201 and blurry.json()["quality"]["usable"] is False and blurry.json()["quality"]["issues"]
    case.upload(front=False)
    d = case.verify()
    steps = d["identity"]["report"]["D_next_steps"]["replace_photographs"]
    assert status_of(d) == "INSUFFICIENT_EVIDENCE" and steps[0]["role"] == "front" and steps[0]["problem"] == "quality" and prov.n("damage") == 0


# 9 ------------------------------------------------------------------------------------------------------------------------------------------------------------
def test_9_registration_photo_resubmitted_as_claim_evidence_is_not_independent_proof(client, prov):
    c = Case(client)
    c.front = c.reg_front  # byte-identical to the registration photograph
    match_reads(prov, c)
    c.upload()
    d = c.verify()
    assert status_of(d) == "INSUFFICIENT_EVIDENCE"
    steps = d["identity"]["report"]["D_next_steps"]["replace_photographs"]
    assert steps[0]["problem"] == "reused_registration_photo" and steps[0]["role"] == "front"
    dup = d["identity"]["report"]["C_evidence"]["duplicate_check"]
    assert dup and "No duplicate" not in json.dumps(dup)  # the existing SHA-256 / perceptual duplicate check flags it too


def test_9b_duplicate_across_claims_is_reported(client, prov):
    c = Case(client)
    match_reads(prov, c)
    c.upload(extra=[make_img(77)])
    c.verify()
    c2 = Case(client, "second", seed=41)
    match_reads(prov, c2)
    c2.upload(extra=[make_img(77)])  # same bytes as in the first student's claim
    d = c2.verify()
    assert "duplicate" in json.dumps(d["identity"]["report"]["C_evidence"]["duplicate_check"]).lower() or any("identical" in r["text"] for r in d["identity"]["report"]["C_evidence"]["risk_indicators"])


# 10, 11 -------------------------------------------------------------------------------------------------------------------------------------------------------
def test_10_same_device_with_visible_screen_damage_gets_findings(case, prov):
    case.upload()
    d = case.verify()
    B = d["identity"]["report"]["B_damage"]
    assert B["performed"] is True and B["findings"]
    f = B["findings"][0]
    assert f["category"] == "Cracked display" and 0 < f["confidence"] <= 1 and f["image_name"] and f["explanation"] and f["severity"] == "moderate"
    assert "advisory" in B["advisory"].lower() and "%" not in json.dumps([x for x in B["findings"]]).replace(f"{f['confidence']}", "")
    assert d["report"]["damage_detection"]["status"] == "Detected"
    with SessionLocal() as db:
        assert db.query(DamageAssessmentRun).filter_by(claim_id=case.cid).count() == 1


def test_10b_no_visible_damage_is_not_invented(case, prov):
    prov.damage = DMG_NONE
    case.upload()
    d = case.verify()
    B = d["identity"]["report"]["B_damage"]
    assert B["performed"] is True and B["findings"] == [] and any(a["code"] == "ADD_DAMAGE_PHOTOS" for a in d["identity"]["report"]["D_next_steps"]["actions"])


def test_11_different_device_with_visible_screen_damage_gets_no_damage_assessment(case, prov):
    prov.reads[case.back] = reading(brand="Dell", family="Latitude", model="Latitude 5420", number="P147G", serial="DLQ555000")
    case.upload()
    d = case.verify()
    assert status_of(d) == "MISMATCH" and prov.n("damage") == 0
    assert d["identity"]["report"]["B_damage"]["performed"] is False and d["identity"]["report"]["B_damage"]["findings"] == []
    with SessionLocal() as db:
        assert db.query(DamageAssessmentRun).filter_by(claim_id=case.cid).count() == 0


# 12 -----------------------------------------------------------------------------------------------------------------------------------------------------------
def test_12_provider_failure_is_reported_never_fabricated(case, prov):
    prov.fail = True
    case.upload()
    d = case.verify()
    assert status_of(d) == "MANUAL_REVIEW_REQUIRED" and d["status"] == "Exceptional Review Required"
    A = d["identity"]["report"]["A_identity"]
    assert A["submitted"]["serial_number"] == "UNKNOWN" and A["submitted"]["brand"] == "UNKNOWN" and A["confidence"]["score"] is None
    assert d["identity"]["report"]["B_damage"]["performed"] is False and d["identity"]["damage_allowed"] is False


def test_12b_no_provider_configured_goes_to_manual_review(client, monkeypatch):
    monkeypatch.setattr(settings, "AI_PROVIDER", "none"); monkeypatch.setattr(settings, "IDENTITY_GATE", "on"); monkeypatch.setattr(settings, "AI_VERIFY_MODE", "auto")
    c = Case(client)
    c.upload()
    d = c.verify()
    assert status_of(d) == "MANUAL_REVIEW_REQUIRED" and "no vision provider" in " ".join(d["identity"]["report"]["A_identity"]["explanation"])


# 13 -----------------------------------------------------------------------------------------------------------------------------------------------------------
def test_13_student_cannot_use_assessor_endpoints_or_see_other_claims(case, prov, client):
    case.upload()
    case.verify()
    other = register_login(client, "other")
    runs = client.get(f"/api/v2/claims/{case.cid}/identity-runs", headers=case.h).json()
    rid = runs[0]["id"]
    for method, url, body in (("post", f"/api/v2/claims/{case.cid}/identity-review", {"decision": "confirm_identity", "note": "looks fine to me"}),
                              ("post", f"/api/v2/claims/{case.cid}/damage-assessment", None), ("get", f"/api/v2/claims/{case.cid}/damage-assessments", None)):
        r = getattr(client, method)(url, headers=case.h, **({"json": body} if body else {}))
        assert r.status_code == 403, (url, r.status_code)
    assert client.get(f"/api/v2/claims/{case.cid}/identity-runs/{rid}", headers=other).status_code == 404
    assert client.get(f"/api/v2/claims/{case.cid}/identity-runs", headers=other).status_code == 404
    assert client.post(f"/api/v2/claims/{case.cid}/images", files={"file": ("x.png", make_img(2), "image/png")}, data={"role": "additional"}, headers=other).status_code == 404
    assert client.delete(f"/api/v2/claims/{case.cid}/images/1", headers=other).status_code == 404
    assert "staff" not in client.get(f"/api/v2/claims/{case.cid}/identity-runs/{rid}", headers=case.h).json()
    client.cookies.clear()
    assert client.get(f"/api/v2/claims/{case.cid}/identity-runs/{rid}").status_code in (401, 403)


# 14 -----------------------------------------------------------------------------------------------------------------------------------------------------------
def test_14_assessor_manual_review_then_advisory_damage_assessment(case, prov, assessor, client):
    prov.reads[case.back] = reading(serial="PF3XYZ999")
    case.upload()
    d = case.verify()
    assert status_of(d) == "MANUAL_REVIEW_REQUIRED"
    pre = client.post(f"/api/v2/claims/{case.cid}/damage-assessment", headers=assessor)
    assert pre.status_code == 409  # not verified, not confirmed
    full = client.get(f"/api/v2/claims/{case.cid}", headers=assessor).json()["identity"]
    assert full["staff"]["readings"] and any(SERIAL.lower() in json.dumps(x["result"]).lower() for x in full["staff"]["readings"])  # staff see the raw readings
    r = client.post(f"/api/v2/claims/{case.cid}/identity-review", json={"decision": "confirm_identity", "note": "Compared the label photograph by eye: same unit."}, headers=assessor)
    assert r.status_code == 200 and r.json()["status"] == "Exceptional Review Required" and r.json()["payable_amount"] is None  # recorded, nothing decided
    dm = client.post(f"/api/v2/claims/{case.cid}/damage-assessment", headers=assessor)
    assert dm.status_code == 201 and dm.json()["identity_basis"] == "STAFF_CONFIRMED" and dm.json()["advisory_only"] is True
    with SessionLocal() as db:
        assert db.query(IdentityReview).filter_by(claim_id=case.cid).count() == 1
        assert db.get(Claim, case.cid).status == "Exceptional Review Required"
        assert db.query(AuditRecord).filter_by(claim_id=case.cid, action="identity_review_recorded").count() == 1


def test_14b_assessor_can_reopen_the_claim_for_new_photographs(case, prov, assessor, client):
    prov.reads[case.back] = reading(brand="Dell", family="Inspiron", model="Inspiron 15 3520", number="P106F", serial="DL9XYZ777")
    case.upload()
    case.verify()
    r = client.post(f"/api/v2/claims/{case.cid}/identity-review", json={"decision": "request_new_photos", "note": "Please photograph your own laptop."}, headers=assessor)
    assert r.status_code == 200 and r.json()["status"] == "More Evidence Required"
    assert client.post(f"/api/v2/claims/{case.cid}/identity-review", json={"decision": "confirm_identity", "note": "x" * 6}, headers=assessor).status_code == 409  # no longer in review


# 15 -----------------------------------------------------------------------------------------------------------------------------------------------------------
def test_15_history_is_preserved_when_photographs_are_replaced_and_verification_is_rerun(case, prov, client):
    case.upload(back=False)
    first = case.verify()
    assert status_of(first) == "INSUFFICIENT_EVIDENCE"
    run1 = client.get(f"/api/v2/claims/{case.cid}/identity-runs/{first['identity']['id']}", headers=case.h).json()
    assert case.up("back", case.back).status_code == 201
    # replacing the front photograph keeps the old file and record
    new_front = png(warped(textured(11, "LENOVO"), 10, 0.88))
    prov.reads[new_front] = reading(number=None, serial=None, view="front")
    r = case.up("front", new_front)
    assert r.status_code == 201 and len(r.json()["replaced"]) == 1
    second = case.verify()
    assert status_of(second) == "VERIFIED"
    runs = client.get(f"/api/v2/claims/{case.cid}/identity-runs", headers=case.h).json()
    assert [r_["run"] for r_ in runs] == [2, 1] and runs[1]["status"] == "INSUFFICIENT_EVIDENCE"
    assert client.get(f"/api/v2/claims/{case.cid}/identity-runs/{first['identity']['id']}", headers=case.h).json() == run1  # the earlier report is unchanged
    with SessionLocal() as db:
        old = db.get(ClaimImage, r.json()["replaced"][0])
        assert old.superseded_at is not None and old.superseded_reason == "replaced" and (settings.UPLOAD_DIR / old.stored_name).is_file()
        assert db.query(IdentityVerificationRun).filter_by(claim_id=case.cid).count() == 2


# extra behaviour ---------------------------------------------------------------------------------------------------------------------------------------------
def test_registration_readings_are_cached_between_claims_and_images_are_sent_as_bytes(case, prov):
    case.upload()
    case.verify()
    reads_first = prov.n("read")
    sent = [imgs[0] for k, imgs in prov.calls if k == "read"]
    assert case.back in sent and case.reg_back in sent  # real image bytes reach the provider
    assert reads_first == 4


def test_additional_photographs_are_limited_and_removal_keeps_the_record(case, client):
    for i in range(6):
        assert case.up("additional", make_img(100 + i), f"a{i}.png").status_code == 201
    r = case.up("additional", make_img(120))
    assert r.status_code == 409 and "at most 6" in r.json()["detail"]
    iid = client.get(f"/api/v2/claims/{case.cid}", headers=case.h).json()["images"][0]["id"]
    assert client.delete(f"/api/v2/claims/{case.cid}/images/{iid}", headers=case.h).status_code == 200
    assert len(client.get(f"/api/v2/claims/{case.cid}", headers=case.h).json()["images"]) == 5
    assert case.up("additional", make_img(121)).status_code == 201
    with SessionLocal() as db:
        assert db.get(ClaimImage, iid).superseded_reason == "removed"
    assert case.up("sideways", make_img(5)).status_code == 422


# unit tests of the rules -------------------------------------------------------------------------------------------------------------------------------------
def test_serial_normalisation_and_ambiguity():
    assert I.compare_serial(["PF3ABC123"], "S/N: pf3-abc 123")["status"] == "MATCH"
    assert I.compare_serial(["PF3ABC123"], "PF3A8C123")["method"] == "ocr_lookalike"
    assert I.compare_serial(["PF3ABC123"], "PF3ABC124")["status"] == "AMBIGUOUS"
    assert I.compare_serial(["PF3ABC123"], "ZZ9QQ7788")["status"] == "DIFFERENT"
    assert I.compare_serial(["PF3ABC123"], "UNKNOWN")["status"] == "UNKNOWN"
    assert I.mask_identifier("PF3ABC123") == "******C123" and "PF3A" not in I.mask_identifier("PF3ABC123")


def test_model_family_alone_does_not_confirm_or_contradict_a_model():
    assert I.compare_model_names(["ThinkPad E14"], ["ThinkPad"], "lenovo")["status"] == "UNKNOWN"
    assert I.compare_model_names(["ThinkPad E14"], ["ThinkPad T14"], "lenovo")["status"] == "DIFFERENT"
    assert I.compare_model_names(["IdeaPad Slim 3"], ["Lenovo IdeaPad Slim 3 15IAH8"], "lenovo")["status"] == "MATCH"


def test_readings_not_supported_by_raw_text_or_low_confidence_become_unknown():
    r = I.DeviceReading.model_validate(reading(number="82XB") | {"model_number": {"raw_text": "MT 9999", "value": "82XB", "confidence": 0.99}, "serial_number": field("PF3ABC123", conf=0.3)})
    c = I.clean_reading(r)
    assert c["fields"]["model_number"]["value"] == "UNKNOWN" and "not supported" in c["fields"]["model_number"]["note"]
    assert c["fields"]["serial_number"]["value"] == "UNKNOWN" and "below the minimum" in c["fields"]["serial_number"]["note"]


def test_matching_model_without_serial_is_only_partially_verified_and_never_verified():
    comp = I.build_comparisons({"form": {"brand": "Lenovo", "model": "IdeaPad Slim 3", "serial": ""}, "merged": I.merge_readings([])},
                               {"form": {}, "merged": I.merge_readings([I.clean_reading(I.DeviceReading.model_validate(reading(serial=None)))])})
    vis = {"front": {"verdict": "consistent", "source": "x", "reason": ""}, "back": {"verdict": "consistent", "source": "x", "reason": ""}}
    d = I.decide(have={"front": True, "back": True}, quality={}, reused={}, provider={"available": True, "error": None}, comp=comp, visual=vis, back_label_readable=True, registered_sides={"front": True, "back": True})
    assert d["status"] == "PARTIALLY_VERIFIED" and d["scenario"] == "SAME_MODEL_UNIT_NOT_CONFIRMED" and "alone does not show" in " ".join(d["reasons"])
    weak = dict(vis, back={"verdict": "weak", "source": "x", "reason": ""})
    d2 = I.decide(have={"front": True, "back": True}, quality={}, reused={}, provider={"available": True, "error": None}, comp=comp, visual=weak, back_label_readable=True, registered_sides={"front": True, "back": True})
    assert d2["status"] == "INSUFFICIENT_EVIDENCE" and d2["replace"][0]["role"] == "back"


def test_orb_alone_is_never_identity_proof():
    v = I.visual_verdict(None, {"orb_supports": True})
    assert v["verdict"] == "consistent" and "only" in v["source"]
    comp = {"brand": {"status": "MATCH", "note": ""}, "model": {"status": "MATCH", "note": ""}, "model_number": {"status": "UNKNOWN", "note": ""}, "serial": {"status": "UNKNOWN", "note": ""}, "registration_conflicts": []}
    d = I.decide(have={"front": True, "back": True}, quality={}, reused={}, provider={"available": True, "error": None}, comp=comp, visual={"front": v, "back": v}, back_label_readable=True, registered_sides={"front": True, "back": True})
    assert d["status"] != "VERIFIED"
