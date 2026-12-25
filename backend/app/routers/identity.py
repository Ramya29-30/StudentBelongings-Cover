"""Device identity verification API: reports (student-safe or staff), manual identity review and staff-requested damage assessment.

Students see only their own claims and only the redacted report (masked identifiers, no raw readings). Staff see the full report.
Nothing here approves, rejects, prices or settles a claim: the existing review endpoint, with its policy rules, remains the only decision path.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import identity_flow as F
from .. import services as S
from .. import v3
from ..ai import service
from ..config import settings
from ..database import get_db
from ..limits import enforce
from ..models import AuditRecord, Claim, DamageAssessmentRun, IdentityReview, IdentityVerificationRun, User
from ..security import current_user, require_roles
from .insure import claim_access

router = APIRouter(prefix="/api")
STAFF = ("assessor", "admin")


def _run(db: Session, c: Claim, rid: int) -> IdentityVerificationRun:
    r = db.get(IdentityVerificationRun, rid)
    if not r or r.claim_id != c.id:
        raise HTTPException(404, "Identity verification run not found")
    return r


@router.get("/v2/claims/{cid}/identity-runs")
def list_runs(cid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """History of identity verification runs for a claim, newest first. Earlier runs are never overwritten."""
    c = claim_access(db, cid, user)
    rows = db.scalars(select(IdentityVerificationRun).where(IdentityVerificationRun.claim_id == c.id).order_by(IdentityVerificationRun.id.desc())).all()
    return [{"id": r.id, "run": r.run, "status": r.status, "scenario": r.scenario, "confidence": None if r.confidence is None else float(r.confidence), "damage_allowed": r.damage_allowed,
             "created_at": S.iso(r.created_at), "headline": r.report["public"]["A_identity"]["headline"]} for r in rows]


@router.get("/v2/claims/{cid}/identity-runs/{rid}")
def get_run(cid: int, rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = claim_access(db, cid, user)
    r = _run(db, c, rid)
    staff = user.role in STAFF
    if staff:
        S.audit(db, "identity_run", r.id, "identity_report_viewed_by_staff", {"run": r.run}, user, claim_id=c.id)
        db.commit()
    reviews = list(db.scalars(select(IdentityReview).where(IdentityReview.run_id == r.id).order_by(IdentityReview.id))) if staff else None
    dmg = list(db.scalars(select(DamageAssessmentRun).where(DamageAssessmentRun.identity_run_id == r.id).order_by(DamageAssessmentRun.id))) if staff else None
    return F.run_view(r, staff, reviews, dmg)


class IdentityReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: int | None = None
    decision: str
    note: str = Field(min_length=5, max_length=1000)

    @field_validator("decision")
    @classmethod
    def _d(cls, v):
        if v not in ("confirm_identity", "reject_identity", "request_new_photos"):
            raise ValueError("decision must be confirm_identity, reject_identity or request_new_photos")
        return v


@router.post("/v2/claims/{cid}/identity-review")
def identity_review(cid: int, body: IdentityReviewIn, user: User = Depends(require_roles(*STAFF)), db: Session = Depends(get_db)):
    """A person's determination about the device identity. It never approves, rejects or pays the claim:
    confirm_identity / reject_identity are recorded for the claim review; request_new_photos reopens the claim so the student can replace photographs."""
    c = claim_access(db, cid, user)
    if c.status != "Exceptional Review Required":
        raise HTTPException(409, f"Identity can be reviewed only while the claim is in 'Exceptional Review Required' (current: '{c.status}').")
    r = _run(db, c, body.run_id) if body.run_id else F.latest_run(db, c.id)
    if r is None:
        raise HTTPException(409, "This claim has no identity verification run to review.")
    row = IdentityReview(claim_id=c.id, run_id=r.id, reviewer_id=user.id, decision=body.decision, note=body.note.strip())
    db.add(row)
    S.audit(db, "identity_run", r.id, "identity_review_recorded", {"decision": body.decision, "run": r.run, "ai_status": r.status, "note": body.note.strip()[:300]}, user, claim_id=c.id)
    if body.decision == "request_new_photos":
        v3.set_status(db, c, "More Evidence Required", f"A staff member asked for new photographs: {body.note.strip()}", user)
        c.decision_reason = f"A staff member asked for new photographs: {body.note.strip()}"
    db.commit(); db.refresh(c)
    return v3.claim_v2(db, c, detail=True, staff=True)


@router.post("/v2/claims/{cid}/damage-assessment", status_code=201)
def staff_damage_assessment(cid: int, user: User = Depends(require_roles(*STAFF)), db: Session = Depends(get_db)):
    """Advisory damage observations. Refused (409) unless identity was verified or a staff member confirmed it. Writes a new run; changes no claim state."""
    c = claim_access(db, cid, user)
    r = F.latest_run(db, c.id)
    if r is None:
        raise HTTPException(409, "This claim has no identity verification run, so damage cannot be assessed.")
    if not (r.damage_allowed or F.staff_confirmed(db, r.id)):
        raise HTTPException(409, "Damage cannot be assessed: the device identity is not verified for this claim and no staff member has confirmed it.")
    if not service.status()["vision_available"]:
        raise HTTPException(503, "No vision provider is configured.")
    enforce(db, AuditRecord.user_id, user.id, AuditRecord.created_at, settings.IDENTITY_RUNS_PER_HOUR, 60, "damage assessments", AuditRecord.action == "damage_assessment_run_by_staff")
    row = F.staff_damage_assessment(db, c, r, user)
    db.commit()
    return {"id": row.id, "run": row.run, "status": row.status, "identity_basis": row.identity_basis, "result": row.result, "advisory_only": True, "advisory": F.ADVISORY}


@router.get("/v2/claims/{cid}/damage-assessments")
def list_damage_assessments(cid: int, user: User = Depends(require_roles(*STAFF)), db: Session = Depends(get_db)):
    c = claim_access(db, cid, user)
    rows = db.scalars(select(DamageAssessmentRun).where(DamageAssessmentRun.claim_id == c.id).order_by(DamageAssessmentRun.id.desc())).all()
    return [{"id": x.id, "run": x.run, "identity_run_id": x.identity_run_id, "status": x.status, "identity_basis": x.identity_basis, "trigger": x.trigger, "created_at": S.iso(x.created_at), "result": x.result} for x in rows]
