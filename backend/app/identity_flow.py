"""Orchestration of device identity verification and the advisory damage assessment that may follow it.

Order of work for a claim (the order is the point of the feature):
  1. run_gate()        read the registered and the submitted photographs, compare, decide VERIFIED / PARTIALLY_VERIFIED / MISMATCH / INSUFFICIENT_EVIDENCE / MANUAL_REVIEW_REQUIRED
  2. damage_stage()    ONLY if the gate allows it: advisory damage observations (never for an unverified device)
  3. persist()         one immutable IdentityVerificationRun (+ DamageAssessmentRun); earlier runs are never overwritten

Nothing here approves, rejects, prices or settles a claim. Student-facing views contain masked identifiers only; raw readings are staff-only.
"""
from __future__ import annotations

import time
from datetime import date

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import evidence as EV
from . import services as S
from .ai import identity as I
from .ai import service, vision
from .config import settings
from .models import (Asset, AssetEvidence, Claim, ClaimImage, DamageAssessmentRun, IdentityExtraction, IdentityReview, IdentityVerificationRun, User)

ROLES = ("front", "back", "additional")
ROLE_LABEL = {"front": "Front photograph", "back": "Back photograph", "additional": "Additional photograph"}
ADVISORY = "AI observations are advisory. A staff assessor makes every insurance decision."


# ------------------------------------------------------------------ loading
def _read(stored: str) -> bytes | None:
    p = (settings.UPLOAD_DIR / stored).resolve()
    return p.read_bytes() if settings.UPLOAD_DIR.resolve() in p.parents and p.is_file() else None


def active_images(db: Session, claim: Claim) -> list[ClaimImage]:
    return list(db.scalars(select(ClaimImage).where(ClaimImage.claim_id == claim.id, ClaimImage.superseded_at.is_(None)).order_by(ClaimImage.id)))


def claim_slots(images: list[ClaimImage]) -> dict:
    out = {"front": None, "back": None, "additional": []}
    for im in images:
        if im.role in ("front", "back"):
            out[im.role] = im  # the newest wins; older ones were superseded when it was uploaded
        else:
            out["additional"].append(im)
    return out


def registered_slots(db: Session, asset: Asset) -> dict:
    items = EV.rows(db, asset.id)
    EV.ensure_fingerprints(db, items)
    out = {"front": None, "back": None, "extra": [], "all": []}
    for e in items:
        if e.kind not in EV.PHOTO_KINDS or e.review_status == "Rejected":
            continue
        out["all"].append(e)
        if e.kind == "front_photo":
            out["front"] = e
        elif e.kind == "back_photo":
            out["back"] = e
        else:
            out["extra"].append(e)
    return out


def _vision_model() -> str:
    return (settings.GEMINI_MODEL if settings.AI_PROVIDER == "gemini" else settings.AI_VISION_MODEL) or ""


# ------------------------------------------------------------------ cached readings
def _reading(db: Session, source: str, sid: int, sha: str, data: bytes, mime: str, category: str, st: dict) -> dict:
    """Return {"ok", "reading", "cached", "error", "extraction_id"}. A provider failure is reported, never replaced by invented values."""
    model = _vision_model()
    row = db.scalar(select(IdentityExtraction).where(IdentityExtraction.sha256 == sha, IdentityExtraction.prompt_version == I.PROMPT_VERSION, IdentityExtraction.model == model))
    if row:
        return {"ok": True, "reading": row.result, "cached": True, "error": None, "extraction_id": row.id}
    if st["left"] <= 0:
        return {"ok": False, "reading": None, "cached": False, "error": "the per-run limit of provider reads was reached", "extraction_id": None}
    st["left"] -= 1
    st["calls"] += 1
    try:
        cleaned, meta = I.extract(data, mime, category)
    except service.AIUnavailable as e:
        st["errors"].append(str(e)[:200])
        return {"ok": False, "reading": None, "cached": False, "error": str(e)[:200], "extraction_id": None}
    sv = cleaned["fields"]["serial_number"]
    row = IdentityExtraction(source=source, source_id=sid, sha256=sha, prompt_version=I.PROMPT_VERSION, provider=meta.get("provider", ""), model=model,
                             result=cleaned | {"meta": {"latency_ms": meta.get("latency_ms"), "attempts": meta.get("attempts")}},
                             serial_fingerprint=I.fingerprint(sv["value"]) if sv["status"] == "READ" else "")
    db.add(row)
    db.flush()
    return {"ok": True, "reading": row.result, "cached": False, "error": None, "extraction_id": row.id}


def _quality_issues(data: bytes) -> list[str]:
    try:
        _im, bgr = vision.decode(data)
    except vision.ImageError as e:
        return [str(e)]
    return vision.assess_quality(bgr)["issues"]


def _reuse(claim_img: ClaimImage, regs: list[AssetEvidence]) -> str | None:
    for e in regs:
        if e.sha256 and e.sha256 == claim_img.sha256:
            return e.original_name
        if e.phash and claim_img.phash and vision.hamming(e.phash, claim_img.phash) <= settings.DUP_DHASH_MAX_DISTANCE and \
                (not (e.phash_dct and claim_img.phash_dct) or vision.hamming(e.phash_dct, claim_img.phash_dct) <= settings.DUP_PHASH_MAX_DISTANCE):
            return e.original_name
    return None


def _serial_risks(db: Session, asset: Asset, claim: Claim, sub_serial: str) -> list[dict]:
    """Identifier reuse across students: the same serial registered for someone else's item, or read in someone else's claim photographs."""
    n = I.fold_serial(sub_serial)
    if len(n) < 5:
        return []
    out = []
    for oid, ser in db.execute(select(Asset.owner_id, Asset.serial_number).where(Asset.owner_id != asset.owner_id, Asset.serial_number != "").limit(5000)):
        if I.fold_serial(ser) == n:
            out.append({"code": "ID-SERIAL-REUSED", "severity": "high", "text": "The serial number read from the claim photographs is also registered for another student's item. A person should review both records."})
            break
    fp = I.fingerprint(sub_serial)
    if fp and not out:
        rows = db.execute(select(IdentityExtraction.source, IdentityExtraction.source_id).where(IdentityExtraction.serial_fingerprint == fp)).all()
        for src, sid in rows:
            owner = db.scalar(select(ClaimImage.student_id).where(ClaimImage.id == sid)) if src == "claim" else db.scalar(select(Asset.owner_id).join(AssetEvidence, AssetEvidence.asset_id == Asset.id).where(AssetEvidence.id == sid))
            if owner is not None and owner != claim.claimant_id:
                out.append({"code": "ID-SERIAL-REUSED", "severity": "high", "text": "The same serial number was read in photographs submitted by another student. A person should review both records."})
                break
    return out


# ------------------------------------------------------------------ the gate
def run_gate(db: Session, claim: Claim) -> dict:
    """Returns the in-memory gate result. Only the provider-reading cache is written to the database here."""
    t0 = time.perf_counter()
    asset = claim.asset
    category = asset.category
    imgs = active_images(db, claim)
    slots = claim_slots(imgs)
    reg = registered_slots(db, asset)
    prov = service.status()
    st = {"left": settings.IDENTITY_MAX_EXTRACTIONS, "calls": 0, "errors": []}
    have = {"front": slots["front"] is not None, "back": slots["back"] is not None}
    data = {}
    for key, im in (("front", slots["front"]), ("back", slots["back"])):
        data[key] = _read(im.stored_name) if im else None
        if im and data[key] is None:
            have[key] = False
    quality = {s: (_quality_issues(data[s]) if have[s] else []) for s in ("front", "back")}
    reused = {s: (_reuse(slots[s], reg["all"]) if have[s] else None) for s in ("front", "back")}
    provider_ok = bool(prov["vision_available"])
    readings = []  # [{"side","source","image_id","name","sha256","result"}]
    sub_reads, reg_reads, errors = [], [], []
    extra_claim = slots["additional"][:2]
    plan = [("claim", "back", slots["back"]), ("claim", "front", slots["front"]), ("registration", "back", reg["back"]), ("registration", "front", reg["front"])]
    plan += [("claim", "additional", im) for im in extra_claim] + [("registration", "extra", e) for e in reg["extra"][:1]]
    usable_claim = {"front": have["front"] and not quality["front"] and not reused["front"], "back": have["back"] and not quality["back"] and not reused["back"]}
    can_read = provider_ok and all(usable_claim.values())
    if can_read:
        for src, side, obj in plan:
            if obj is None:
                continue
            if src == "claim" and side in ("front", "back") and not usable_claim[side]:
                continue
            path = obj.stored_name
            raw = data.get(side) if src == "claim" and side in ("front", "back") else _read(path)
            if raw is None:
                continue
            r = _reading(db, src, obj.id, obj.sha256 or vision.sha256(raw), raw, obj.content_type, category, st)
            rec = {"side": side, "source": src, "image_id": obj.id, "name": obj.original_name, "sha256": obj.sha256 or vision.sha256(raw), "ok": r["ok"], "cached": r["cached"], "error": r["error"],
                   "extraction_id": r["extraction_id"], "result": r["reading"]}
            readings.append(rec)
            if r["ok"]:
                (sub_reads if src == "claim" else reg_reads).append(r["reading"])
            else:
                errors.append(f"{src} {side}: {r['error']}")
    claim_core_ok = any(x["ok"] and x["source"] == "claim" and x["side"] == "back" for x in readings) and any(x["ok"] and x["source"] == "claim" and x["side"] == "front" for x in readings)
    provider = {"available": provider_ok and (claim_core_ok or not can_read), "error": (errors[0] if errors else None) if provider_ok else "no vision provider is configured"}
    if can_read and not claim_core_ok:
        provider["available"] = False
    merged_sub, merged_reg = I.merge_readings(sub_reads), I.merge_readings(reg_reads)
    form = {"brand": asset.brand, "model": asset.model_name or asset.make_model, "serial": asset.serial_number}
    comp = I.build_comparisons({"form": form, "merged": merged_reg}, {"form": {}, "merged": merged_sub})
    # visual comparison (front against front, back against back)
    visual, visual_detail, pcalls = {}, {}, 0
    for side in ("front", "back"):
        ref = reg[side]
        if not have[side] or not usable_claim[side]:
            visual[side] = {"verdict": "unavailable", "source": "none", "reason": "The photograph is missing or not usable."}
            continue
        if ref is None:
            visual[side] = I.visual_verdict(None, None)
            continue
        rraw = _read(ref.stored_name)
        if rraw is None:
            visual[side] = I.visual_verdict(None, None)
            continue
        try:
            _a, sub_bgr = vision.decode(data[side])
            _b, ref_bgr = vision.decode(rraw)
            cvr = I.cv_compare(sub_bgr, ref_bgr)
        except vision.ImageError:
            cvr = None
        gem = None
        if provider["available"] and can_read:
            try:
                gem, meta = I.gemini_visual((rraw, ref.content_type), (data[side], getattr(slots[side], "content_type")), side, category)
                pcalls += 1
            except service.AIUnavailable as e:
                errors.append(f"visual {side}: {str(e)[:160]}")
                pcalls += 1
        visual[side] = I.visual_verdict(gem, cvr)
        visual_detail[side] = {"cv": cvr, "vision_model": gem, "registered_image": ref.id, "registered_name": ref.original_name, "claim_image": slots[side].id, "claim_name": slots[side].original_name}
    back_label = merged_sub["serial_number"]["value"] != I.UNKNOWN or merged_sub["model_number"]["value"] != I.UNKNOWN
    dec = I.decide(have=have, quality=quality, reused=reused, provider=provider, comp=comp, visual=visual, back_label_readable=back_label,
                   registered_sides={"front": reg["front"] is not None, "back": reg["back"] is not None})
    conf = I.confidence(comp, visual) if provider["available"] and can_read else {"score": None, "label": "Not enough evidence", "components": [], "note": "No comparison could be made."}
    risks = _serial_risks(db, asset, claim, merged_sub["serial_number"]["value"]) if merged_sub["serial_number"]["value"] != I.UNKNOWN else []
    refs = [{"role": r, "source": "claim", "image_id": slots[r].id, "sha256": slots[r].sha256, "name": slots[r].original_name} for r in ("front", "back") if slots[r]]
    refs += [{"role": "additional", "source": "claim", "image_id": im.id, "sha256": im.sha256, "name": im.original_name} for im in slots["additional"]]
    refs += [{"role": {"front_photo": "front", "back_photo": "back"}.get(e.kind, "additional"), "source": "registration", "image_id": e.id, "sha256": e.sha256, "name": e.original_name} for e in reg["all"]]
    return {"decision": dec, "comparisons": comp, "visual": visual, "visual_detail": visual_detail, "confidence": conf, "merged": {"submitted": merged_sub, "registered": merged_reg}, "form": form,
            "readings": readings, "image_refs": refs, "provider_calls": st["calls"] + pcalls, "errors": errors, "quality": quality, "reused": reused, "risks": risks, "slots": slots, "reg": reg,
            "have": have, "processing_ms": round((time.perf_counter() - t0) * 1000),
            "model_info": {"provider": settings.AI_PROVIDER, "vision_model": _vision_model() or None, "prompt_version": I.PROMPT_VERSION, "visual_method": "ORB + RANSAC and a global descriptor (classical CV, not a learned embedding), plus vision-model design comparison"}}


# ------------------------------------------------------------------ damage stage (advisory; only after the gate)
def damage_stage(gate: dict, declared_damage: str, category: str, basis: str | None = None) -> dict | None:
    """None when the gate does not allow damage assessment. Otherwise the assessment dict (which may say 'Unable to assess')."""
    if not gate["decision"]["damage_allowed"]:
        return None
    if not service.status()["vision_available"]:
        return {"status": "Unable to assess", "findings": [], "errors": [], "images_analysed": 0, "declared_damage_visible": "cannot_tell", "notes": "", "method": None,
                "explanation": "No vision provider is configured, so damage cannot be assessed automatically."}
    slots, reg = gate["slots"], gate["reg"]
    order = [("front", slots["front"], reg["front"]), ("back", slots["back"], reg["back"])] + [("additional", im, reg["front"] or reg["back"]) for im in slots["additional"]]
    items = []
    for role, im, ref in order:
        if im is None or len(items) >= settings.IDENTITY_MAX_DAMAGE_IMAGES:
            continue
        raw = _read(im.stored_name)
        if raw is None or _quality_issues(raw):
            continue
        rraw = _read(ref.stored_name) if ref is not None else None
        items.append({"role": role, "image_id": im.id, "name": im.original_name, "image": {"bytes": raw, "mime": im.content_type}, "ref": {"bytes": rraw, "mime": ref.content_type} if rraw else None})
    out = I.assess_damage(items, declared_damage, category)
    out["identity_basis"] = basis or gate["decision"]["status"]
    out["images_considered"] = [{"role": i["role"], "image_id": i["image_id"], "name": i["name"]} for i in items]
    return out


def damage_for_verification(assessment: dict | None, allowed: list[str], files: list[dict], image_ids: list[int]) -> dict | None:
    """Adapt the advisory assessment to the structure the policy pipeline already uses (damage_detection). None = use the legacy detector path."""
    if assessment is None:
        return None
    if assessment["status"] == "Unable to assess":
        return {"status": "Unable to verify", "method": assessment.get("method") or "vision model (request failed)", "detections": [], "provider_error": bool(assessment.get("errors")),
                "capability_missing": not assessment.get("errors"), "images_analysed": 0, "explanation": assessment["explanation"]}
    fam = {}
    for a in allowed:
        fam.setdefault(__import__("app.ai.verification", fromlist=["family"]).family(a), a)
    det, unmapped = [], []
    for f in assessment["findings"]:
        target = fam.get(I.damage_family(f["category"]))
        idx = image_ids.index(f["image_id"]) if f["image_id"] in image_ids else 0
        if target:
            det.append({"damage_type": target, "confidence": f["confidence"], "box": None, "image_index": idx, "location": f["explanation"][:100], "source": f["source"]})
        else:
            unmapped.append(f["category"])
    best = {}
    for d in det:
        if d["damage_type"] not in best or d["confidence"] > best[d["damage_type"]]["confidence"]:
            best[d["damage_type"]] = d
    det = sorted(best.values(), key=lambda x: -x["confidence"])
    return {"status": "Detected" if det else "No damage detected", "method": assessment["method"], "detections": det, "images_analysed": assessment["images_analysed"], "notes": assessment.get("notes", ""),
            "explanation": assessment["explanation"] + (f" Observed but not a claimable type under this policy: {', '.join(sorted(set(unmapped)))}." if unmapped else "")}


# ------------------------------------------------------------------ report
def _next_steps(dec: dict, damage: dict | None, completeness: dict) -> dict:
    acts = []
    for r in dec.get("replace", []):
        code = {"missing": "UPLOAD_" + r["role"].upper(), "quality": "REPLACE_" + r["role"].upper(), "reused_registration_photo": "REPLACE_" + r["role"].upper(),
                "label_unreadable": "UPLOAD_LABEL", "weak_visual_comparison": "ADD_CLEARER_" + r["role"].upper(), "identification_incomplete": "UPLOAD_LABEL"}.get(r["problem"], "REPLACE_" + r["role"].upper())
        acts.append({"code": code, "role": r["role"], "text": r["instruction"]})
    st = dec["status"]
    if st in (I.MISMATCH, I.MANUAL):
        acts.append({"code": "WAIT_MANUAL_REVIEW", "role": None, "text": "Wait for manual review. A staff member will compare the photographs and may ask you for new ones. This is not a rejection and not a finding of fraud."})
    if st in (I.VERIFIED, I.PARTIAL) and damage and damage["status"] == "Assessed" and not damage["findings"]:
        acts.append({"code": "ADD_DAMAGE_PHOTOS", "role": "additional", "text": "No damage was visible in the photographs analysed. Add close-up photographs of the damaged area and a wider shot of the whole device."})
    if st == I.PARTIAL:
        acts.append({"code": "WAIT_MANUAL_REVIEW", "role": None, "text": "A staff member will confirm that this is your registered device before any decision."})
    if st == I.VERIFIED and not acts:
        acts.append({"code": "NONE", "role": None, "text": "Nothing more is needed from you now. A staff member will review the claim."})
    return {"summary": dec["headline"], "actions": acts, "replace_photographs": dec.get("replace", [])}


def build_report(gate: dict, damage: dict | None, ver: dict, claim: Claim) -> dict:
    """The structured A to D report. `public` is safe for the student (masked identifiers, no raw text); `staff` adds the raw readings and technical detail."""
    dec, comp = gate["decision"], gate["comparisons"]
    ms, mr = gate["merged"]["submitted"], gate["merged"]["registered"]
    form = gate["form"]
    val = lambda m, k: (m[k]["value"] if m[k]["value"] != I.UNKNOWN else I.UNKNOWN)  # noqa: E731
    reg_serial = form.get("serial") or (mr["serial_number"]["value"] if mr["serial_number"]["value"] != I.UNKNOWN else "")
    photos = lambda src: [{"role": r["role"], "name": r["name"]} for r in gate["image_refs"] if r["source"] == src]  # noqa: E731
    side_cmp = {}
    for s in ("front", "back"):
        v = gate["visual"][s]
        d = gate["visual_detail"].get(s, {})
        side_cmp[s + "_photo"] = {"verdict": v["verdict"], "source": v["source"], "reason": v["reason"], "registered_photo_available": gate["reg"][s] is not None,
                                  "classical_cv": None if not d.get("cv") else {"enough_detail": d["cv"]["enough_detail"], "orb_supports": d["cv"]["orb_supports"], "inliers": d["cv"]["inliers"], "global_similarity": d["cv"]["global_similarity"]}}
    chars = [{"side": s, "name": c["name"], "result": c["result"], "note": c["note"]} for s in ("front", "back") for c in ((gate["visual_detail"].get(s, {}).get("vision_model") or {}).get("characteristics") or [])]
    A = {"status": dec["status"], "scenario": dec["scenario"], "headline": dec["headline"], "explanation": dec["reasons"], "confidence": gate["confidence"],
         "registered": {"brand": form.get("brand") or val(mr, "brand"), "model": form.get("model") or val(mr, "model_name"), "model_number": val(mr, "model_number"), "serial_number": I.mask_identifier(reg_serial), "photographs": photos("registration")},
         "submitted": {"brand": val(ms, "brand"), "model": val(ms, "model_name") if val(ms, "model_name") != I.UNKNOWN else val(ms, "product_family"), "model_number": val(ms, "model_number"),
                       "serial_number": I.mask_identifier(ms["serial_number"]["value"]) if ms["serial_number"]["value"] != I.UNKNOWN else I.UNKNOWN, "photographs": photos("claim")},
         "comparisons": {k: {"status": comp[k]["status"], "note": comp[k]["note"]} for k in ("brand", "model", "model_number", "serial")} | side_cmp, "physical_characteristics": chars,
         "limits": ["A matching model does not show that two photographs show the same physical device; only an exact serial number or identifier agreement can do that.",
                    "Visual agreement is supporting evidence only. It is never proof of identity.", "Readings from photographs can be wrong; unreadable fields are reported as UNKNOWN, never guessed."]}
    if damage is None:
        B = {"performed": False, "reason": "Damage was not assessed because the device identity was not verified." if dec["status"] != I.INSUFFICIENT else "Damage will be assessed once the device identity can be verified.",
             "findings": [], "advisory": ADVISORY}
    else:
        B = {"performed": damage["status"] == "Assessed", "status": damage["status"], "identity_basis": damage.get("identity_basis"), "explanation": damage["explanation"], "declared_damage_visible": damage["declared_damage_visible"],
             "findings": [{"category": f["category"], "confidence": f["confidence"], "image_role": f["image_role"], "image_name": f["image_name"], "image_id": f["image_id"], "explanation": f["explanation"], "severity": f["severity"],
                           "already_in_registered_photo": f["present_in_registered_photo"]} for f in damage["findings"]], "images_analysed": damage.get("images_analysed", 0), "method": damage.get("method"), "advisory": ADVISORY,
             "partial_identity_note": "The device identity is only partially verified, so these observations are provisional until a staff member confirms the device." if dec["status"] == I.PARTIAL else None}
    q = ver.get("quality", {})
    auth = ver.get("authenticity", {})
    risks = list(ver.get("risk_indicators", [])) + [r for r in gate["risks"] if r["text"] not in {x["text"] for x in ver.get("risk_indicators", [])}]
    C = {"duplicate_check": ver.get("duplicate_check", {}), "image_quality": q.get("images", []), "quality_result": q.get("result"),
         "metadata": [{"image": im["image"], "camera_data_present": im["exif"]["present"], "editing_software_named": im["exif"]["editing_software"]} for im in auth.get("images", [])],
         "metadata_policy": "Missing metadata is never treated as a risk indicator. Metadata can be removed by messaging apps and screenshots.",
         "missing_evidence": [r["instruction"] if "instruction" in r else r["text"] for r in dec.get("replace", []) if r["problem"] == "missing"], "risk_indicators": risks,
         "authenticity_note": "No sign of manipulation was found by these checks does not mean a photograph is authentic: the checks cannot detect every edit.", "provider_errors_present": bool(gate["errors"])}
    D = _next_steps(dec, damage, ver.get("evidence_completeness", {}))
    public = {"schema": "identity-report-1", "A_identity": A, "B_damage": B, "C_evidence": C, "D_next_steps": D}
    staff = {"readings": [{"side": r["side"], "source": r["source"], "image_id": r["image_id"], "name": r["name"], "sha256": r["sha256"], "cached": r["cached"], "ok": r["ok"], "error": r["error"], "extraction_id": r["extraction_id"], "result": r["result"]}
                          for r in gate["readings"]],
             "merged_submitted": gate["merged"]["submitted"], "merged_registered": gate["merged"]["registered"], "visual_detail": gate["visual_detail"], "errors": gate["errors"], "image_refs": gate["image_refs"],
             "decision_trace": {k: dec[k] for k in ("conflicts", "notes", "replace") if k in dec}, "model_info": gate["model_info"], "damage_raw": damage}
    return {"public": public, "staff": staff}


# ------------------------------------------------------------------ persistence and views
def persist(db: Session, claim: Claim, gate: dict, damage: dict | None, ver: dict, user: User | None, run: int, trigger: str = "student_submit") -> IdentityVerificationRun:
    rep = build_report(gate, damage, ver, claim)
    dec = gate["decision"]
    r = IdentityVerificationRun(claim_id=claim.id, asset_id=claim.asset_id, run=run, trigger=trigger, status=dec["status"], scenario=dec["scenario"], confidence=gate["confidence"]["score"],
                                damage_allowed=dec["damage_allowed"], image_refs=gate["image_refs"], report=rep, model_info=gate["model_info"], provider_calls=gate["provider_calls"],
                                processing_ms=gate["processing_ms"], created_by=user.id if user else None)
    db.add(r)
    db.flush()
    if damage is not None:
        db.add(DamageAssessmentRun(claim_id=claim.id, identity_run_id=r.id, run=(db.scalar(select(func.count()).select_from(DamageAssessmentRun).where(DamageAssessmentRun.claim_id == claim.id)) or 0) + 1,
                                   trigger="student_submit" if trigger == "student_submit" else "staff", status=damage["status"], identity_basis=damage.get("identity_basis", dec["status"]),
                                   result=damage, model_info=gate["model_info"], created_by=user.id if user else None))
    # audit: statuses and masked values only, never a raw identifier
    S.audit(db, "identity_run", r.id, "identity_verification_completed",
            {"run": run, "status": dec["status"], "scenario": dec["scenario"], "confidence": gate["confidence"]["score"], "damage_assessed": damage is not None and damage["status"] == "Assessed",
             "provider_calls": gate["provider_calls"], "serial_submitted": rep["public"]["A_identity"]["submitted"]["serial_number"], "serial_registered": rep["public"]["A_identity"]["registered"]["serial_number"]}, user, claim_id=claim.id)
    return r


def run_view(r: IdentityVerificationRun, staff: bool, reviews: list[IdentityReview] | None = None, damage_runs: list[DamageAssessmentRun] | None = None) -> dict:
    d = {"id": r.id, "run": r.run, "status": r.status, "scenario": r.scenario, "confidence": None if r.confidence is None else float(r.confidence), "damage_allowed": r.damage_allowed,
         "trigger": r.trigger, "created_at": S.iso(r.created_at), "report": r.report["public"], "advisory": ADVISORY}
    if staff:
        d |= {"staff": r.report.get("staff", {}), "provider_calls": r.provider_calls, "processing_ms": r.processing_ms, "image_refs": r.image_refs, "model_info": r.model_info,
              "reviews": [{"id": x.id, "decision": x.decision, "note": x.note, "reviewer_id": x.reviewer_id, "created_at": S.iso(x.created_at)} for x in (reviews or [])],
              "damage_assessments": [{"id": x.id, "run": x.run, "status": x.status, "identity_basis": x.identity_basis, "trigger": x.trigger, "created_at": S.iso(x.created_at), "result": x.result} for x in (damage_runs or [])]}
    return d


def latest_run(db: Session, claim_id: int) -> IdentityVerificationRun | None:
    return db.scalar(select(IdentityVerificationRun).where(IdentityVerificationRun.claim_id == claim_id).order_by(IdentityVerificationRun.id.desc()))


def claim_identity(db: Session, claim: Claim, staff: bool) -> dict | None:
    r = latest_run(db, claim.id)
    if r is None:
        return None
    reviews = list(db.scalars(select(IdentityReview).where(IdentityReview.run_id == r.id).order_by(IdentityReview.id))) if staff else None
    dmg = list(db.scalars(select(DamageAssessmentRun).where(DamageAssessmentRun.identity_run_id == r.id).order_by(DamageAssessmentRun.id))) if staff else None
    return run_view(r, staff, reviews, dmg)


# ------------------------------------------------------------------ staff: manual identity review and damage assessment after it
def staff_confirmed(db: Session, run_id: int) -> bool:
    last = db.scalar(select(IdentityReview).where(IdentityReview.run_id == run_id).order_by(IdentityReview.id.desc()))
    return bool(last and last.decision == "confirm_identity")


def staff_damage_assessment(db: Session, claim: Claim, run: IdentityVerificationRun, user: User) -> DamageAssessmentRun:
    """Advisory damage observations requested by staff. Allowed only when the identity gate allowed it or a staff member confirmed the device for this run."""
    basis = run.status if run.damage_allowed else "STAFF_CONFIRMED" if staff_confirmed(db, run.id) else None
    if basis is None:
        raise HTTPException(409, "Damage cannot be assessed: the device identity is not verified for this claim and no staff member has confirmed it.")
    fake_gate = {"decision": {"damage_allowed": True, "status": run.status}, "slots": claim_slots(active_images(db, claim)), "reg": registered_slots(db, claim.asset)}
    out = damage_stage(fake_gate, claim.damage_type, claim.asset.category, basis)
    n = (db.scalar(select(func.count()).select_from(DamageAssessmentRun).where(DamageAssessmentRun.claim_id == claim.id)) or 0) + 1
    row = DamageAssessmentRun(claim_id=claim.id, identity_run_id=run.id, run=n, trigger="staff", status=out["status"], identity_basis=basis, result=out, model_info=run.model_info, created_by=user.id)
    db.add(row)
    db.flush()
    S.audit(db, "damage_assessment", row.id, "damage_assessment_run_by_staff", {"status": out["status"], "identity_basis": basis, "findings": len(out["findings"]), "advisory_only": True}, user, claim_id=claim.id)
    return row
