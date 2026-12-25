"""Root-cause regressions for the Gemini integration: .env precedence, the main verification pipeline's real vision path, and the separate
assessor analysis endpoint. Provider traffic is a MOCK (httpx.MockTransport); these tests do not prove a real Gemini key works."""
import base64
import json

import httpx
import pytest

import app.config as config
from app.ai import service, verification
from app.config import settings
from app.database import SessionLocal
from app.models import AuditRecord, Claim, ClaimImage
from tests.helpers_v3 import file_claim, insured, make_img, register_login

KEY = "test-gemini-key-NOT-REAL"
OBS = {"asset_seen": "Laptop", "asset_confidence": 0.9, "visible_damage": [{"damage_type": "Broken screen", "confidence": 0.8, "location": "centre"}], "notes": "cracks"}


def gemini_ok(payload):
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}, "finishReason": "STOP"}], "usageMetadata": {}})


@pytest.fixture()
def gemini(monkeypatch):
    calls = []
    state = {"respond": lambda n, r: gemini_ok(OBS)}

    def handler(request):
        calls.append(request)
        return state["respond"](len(calls), request)
    monkeypatch.setattr(settings, "AI_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", KEY)
    monkeypatch.setattr(settings, "GEMINI_MODEL", "gemini-test-model")
    monkeypatch.setattr(settings, "AI_MAX_RETRIES", 0)
    monkeypatch.setattr(service, "_TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(service, "_sleep", lambda s: None)
    return calls, state


# ---------------------------------------------------------------- .env precedence
def test_duplicate_env_names_last_value_wins_and_is_reported(tmp_path, monkeypatch):
    (tmp_path / "backend").mkdir()
    (tmp_path / ".env").write_text("AI_VERIFY_MODE=dev_simulation\nGEMINI_MODEL=m1\nAI_VERIFY_MODE=auto\n", encoding="utf-8")
    for k in ("AI_VERIFY_MODE", "GEMINI_MODEL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(config, "BASE_DIR", tmp_path / "backend")
    monkeypatch.setattr(config, "CONFIG_WARNINGS", [])
    config._load_dotenv()
    import os
    assert os.environ["AI_VERIFY_MODE"] == "auto"
    assert any("AI_VERIFY_MODE" in w and "more than once" in w for w in config.CONFIG_WARNINGS)
    monkeypatch.delenv("AI_VERIFY_MODE", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)


def test_process_environment_override_is_reported_without_values(tmp_path, monkeypatch):
    (tmp_path / "backend").mkdir()
    (tmp_path / ".env").write_text("AI_VERIFY_MODE=auto\nGEMINI_API_KEY=file-secret-value\n", encoding="utf-8")
    monkeypatch.setenv("AI_VERIFY_MODE", "dev_simulation")  # e.g. a stale Windows user variable
    monkeypatch.setenv("GEMINI_API_KEY", "os-secret-value")
    monkeypatch.setattr(config, "BASE_DIR", tmp_path / "backend")
    monkeypatch.setattr(config, "CONFIG_WARNINGS", [])
    config._load_dotenv()
    import os
    assert os.environ["AI_VERIFY_MODE"] == "dev_simulation"
    assert any("AI_VERIFY_MODE" in w and "process environment" in w for w in config.CONFIG_WARNINGS)
    assert not any("secret-value" in w for w in config.CONFIG_WARNINGS)


# ---------------------------------------------------------------- main pipeline vision path
def _raw(n):
    return [(i, make_img(10 + i), "image/png") for i in range(n)]


def test_pipeline_sends_each_usable_image_bytes_to_gemini_up_to_the_cap(gemini):
    calls, _ = gemini
    raw = _raw(5)
    out = verification.detect_damage("Laptop", "Broken screen", ["Broken screen"], [], raw, "x", "screen cracked")
    assert len(calls) == verification.VLM_MAX_IMAGES == 3 and out["images_analysed"] == 3
    sent = [json.loads(c.content)["contents"][0]["parts"][1]["inlineData"]["data"] for c in calls]
    assert sent == [base64.b64encode(r[1]).decode() for r in raw[:3]]
    assert out["status"] == "Detected" and "vision-language model gemini-test-model" in out["method"]
    assert len(out["detections"]) == 1  # merged to one entry per damage type
    assert all(KEY not in c.content.decode() and KEY not in str(c.url) for c in calls)


def test_pipeline_provider_failure_is_reported_never_fabricated(gemini):
    calls, state = gemini
    state["respond"] = lambda n, r: httpx.Response(503)
    out = verification.detect_damage("Laptop", "Broken screen", ["Broken screen"], [], _raw(2), "x", "screen cracked")
    assert out["status"] == "Unable to verify" and out["detections"] == [] and out["provider_error"] is True and out["images_analysed"] == 0


def test_provider_failure_report_mode_is_limited_not_vision(client, gemini, monkeypatch):
    calls, state = gemini
    state["respond"] = lambda n, r: httpx.Response(503)
    monkeypatch.setattr(settings, "AI_VERIFY_MODE", "auto")
    h = register_login(client)
    a, _p = insured(client, h)
    c = file_claim(client, h, a["id"]).json()
    r = client.post(f"/api/v2/claims/{c['id']}/verify", headers=h)
    assert r.status_code == 200, r.text
    rep = r.json()["report"]
    assert rep["mode"] == "limited" and rep["is_simulated"] is False and rep["damage_detection"]["status"] == "Unable to verify"
    assert r.json()["status"] == "Exceptional Review Required"


# ---------------------------------------------------------------- separate assessor analysis endpoint
def _exceptional_claim(client, monkeypatch):
    monkeypatch.setattr(settings, "AI_VERIFY_MODE", "dev_simulation")
    h = register_login(client)
    a, _p = insured(client, h)
    c = file_claim(client, h, a["id"]).json()
    r = client.post(f"/api/v2/claims/{c['id']}/verify", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "Exceptional Review Required", r.text
    with SessionLocal() as db:
        iid = db.query(ClaimImage).filter_by(claim_id=c["id"]).first().id
    return h, c["id"], iid


def test_assessor_analysis_sends_stored_bytes_is_advisory_and_audited(client, gemini, assessor, monkeypatch):
    calls, _ = gemini
    h, cid, iid = _exceptional_claim(client, monkeypatch)
    with SessionLocal() as db:
        before = db.get(Claim, cid)
        snap = (before.status, before.payable_amount, before.decision_reason)
        stored = db.get(ClaimImage, iid).stored_name
    r = client.post(f"/api/v2/claims/{cid}/images/{iid}/gemini-analysis", headers=assessor)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["advisory_only"] is True and d["provider"] == "gemini" and d["asset_seen"] == "Laptop" and KEY not in r.text
    sent = json.loads(calls[-1].content)["contents"][0]["parts"][1]["inlineData"]["data"]
    assert base64.b64decode(sent) == (settings.UPLOAD_DIR / stored).read_bytes()
    with SessionLocal() as db:
        after = db.get(Claim, cid)
        assert (after.status, after.payable_amount, after.decision_reason) == snap  # no status change, no payout, no decision
        assert db.query(AuditRecord).filter_by(claim_id=cid, action="gemini_image_analysis").count() == 1


def test_assessor_analysis_requires_staff_role_and_own_claim_access(client, gemini, student2, monkeypatch):
    calls, _ = gemini
    h, cid, iid = _exceptional_claim(client, monkeypatch)
    assert client.post(f"/api/v2/claims/{cid}/images/{iid}/gemini-analysis", headers=h).status_code == 403  # the claimant is a student
    assert client.post(f"/api/v2/claims/{cid}/images/{iid}/gemini-analysis", headers=student2).status_code == 403
    assert client.post(f"/api/v2/claims/{cid}/images/{iid}/gemini-analysis").status_code in (401, 403)
    assert calls == []  # nothing reached the provider


def test_assessor_analysis_provider_failure_is_503_audited_and_changes_nothing(client, gemini, assessor, monkeypatch):
    calls, state = gemini
    state["respond"] = lambda n, r: httpx.Response(503)
    h, cid, iid = _exceptional_claim(client, monkeypatch)
    r = client.post(f"/api/v2/claims/{cid}/images/{iid}/gemini-analysis", headers=assessor)
    assert r.status_code == 503
    with SessionLocal() as db:
        assert db.get(Claim, cid).status == "Exceptional Review Required"
        assert db.query(AuditRecord).filter_by(claim_id=cid, action="gemini_image_analysis_failed").count() == 1
