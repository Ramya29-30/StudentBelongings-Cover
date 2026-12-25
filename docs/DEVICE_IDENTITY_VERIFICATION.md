# Device identity verification (v5)

A claim is first checked against the device that was registered. Only if identity is sufficiently established is the damage assessed. AI never approves, rejects, prices or settles a claim: the existing review endpoint and policy rules remain the only decision path, and a staff member confirms every claim unless `AUTO_APPROVAL=verified_only` is deliberately enabled (which now also requires status `VERIFIED`).

## Flow
1. The student uploads a **front photograph** (required), a **back photograph** (required) and up to 6 **additional photographs** (optional). Re-uploading a front or back photograph replaces the active one; the earlier file is kept (marked superseded) because earlier reports reference it. Removing a photograph also keeps the file and record.
2. `POST /api/v2/claims/{id}/verify` runs the gate (`backend/app/identity_flow.py`, rules in `backend/app/ai/identity.py`):
   * registration evidence is loaded from the asset (brand, model, serial, front/back/extra photographs); the student re-enters nothing;
   * the vision provider (existing `ai/service.py`, Gemini by default) reads each photograph **independently**: brand, product family, model name, model number, serial, regulatory text, visible characteristics. Raw text, normalised value, confidence and the source image are stored. A reading that is unreadable, below `IDENTITY_MIN_FIELD_CONFIDENCE`, or not supported by its own raw text becomes `UNKNOWN`;
   * identifiers are compared after normalisation (case, separators, `S/N` prefixes; look-alike characters such as 0/O fold to a match; a one-character difference is `AMBIGUOUS` and goes to a person);
   * front is compared with front and back with back: ORB keypoints with RANSAC and a global colour/structure descriptor (classical computer vision, **not** a learned embedding) plus a vision-model comparison of chassis, keyboard layout, ports, hinges, camera placement and body design, told to ignore damage, angle and lighting;
   * a registration photograph re-submitted as claim evidence is not independent evidence (`reused_registration_photo`).
3. The gate returns one of five states.

| Status | Meaning | Damage assessment | Claim route |
|---|---|---|---|
| `VERIFIED` | brand, model and serial agree exactly; front and back are visually consistent | allowed (advisory) | staff confirms |
| `PARTIALLY_VERIFIED` | model agrees and visuals are consistent, but the unit is not confirmed (serial unreadable on one side, or a registered side is missing) | allowed, labelled provisional | staff must confirm identity |
| `MISMATCH` | brand or model clearly differs | **not performed** | manual review |
| `INSUFFICIENT_EVIDENCE` | missing/unusable/reused photograph, unreadable label, weak visual comparison | **not performed** | More Evidence Required, with exactly which photograph to replace |
| `MANUAL_REVIEW_REQUIRED` | conflicting identification (serial differs or is ambiguous, records disagree, visuals contradict labels) or the provider is unavailable | **not performed** | manual review |

A matching model name never produces `VERIFIED`; only an exact serial agreement can. ORB agreement alone is never identity proof. Identity confidence is a transparent weighted agreement score (`CONFIDENCE_WEIGHTS`), capped at 0.7 without a serial match and at 0.3 if any comparison disagrees; it is not a calibrated probability.

Interpretation to confirm: `PARTIALLY_VERIFIED` is treated as "sufficient to show advisory damage observations" but never as sufficient to proceed without a person. If you prefer damage assessment only after `VERIFIED`, change `DAMAGE_ALLOWED` in `ai/identity.py`.

## Damage assessment (advisory)
After the gate allows it, one vision call per submitted photograph (up to `IDENTITY_MAX_DAMAGE_IMAGES`, with the registered photograph as reference) returns findings: category (broken screen, cracked display, cracked body, damaged hinges, dents, broken ports, visible external damage), confidence, image reference, visual explanation, severity (`not_determinable` when the evidence does not support one) and whether the mark is already in the registered photograph. No damage percentages are produced. Nothing is invented if the provider fails. Staff can request another assessment (`POST /api/v2/claims/{id}/damage-assessment`) only when identity was verified or a staff member confirmed it.

## Report
`public` (students): A Device identity verification, B Damage assessment, C Evidence and authenticity, D Next steps. Serial numbers appear masked (last characters only); raw OCR text is never included. `staff` (assessor/admin only): raw readings per image, merged readings, visual detail, provider errors, image references. Audit entries and logs contain statuses and masked values only.

## Data and history
Tables (migration `0007`): `identity_verification_runs` (immutable, one per verification), `identity_reviews`, `damage_assessment_runs`, `identity_extractions` (cache of readings keyed by file hash, prompt version and model), and columns `role`, `superseded_at`, `superseded_reason` on `claim_images`. Existing claim photographs become role `additional`. The migration only adds; existing SQLite data is untouched and the file is backed up before upgrade.

## API
| Method and path | Who | Purpose |
|---|---|---|
| POST `/v2/claims/{id}/images` (`role`: front, back, additional) | claimant | upload; front/back replace the active photograph |
| DELETE `/v2/claims/{id}/images/{iid}` | claimant | remove from the evidence set (record kept) |
| GET `/v2/claims/{id}` | claimant (own), staff | includes `identity` (student-safe or full) |
| GET `/v2/claims/{id}/identity-runs`, `/identity-runs/{rid}` | claimant (own), staff | run history; staff view adds raw readings and is audited |
| POST `/v2/claims/{id}/identity-review` | assessor, admin | `confirm_identity`, `reject_identity` or `request_new_photos`; never decides the claim |
| POST `/v2/claims/{id}/damage-assessment`, GET `/damage-assessments` | assessor, admin | advisory; refused unless identity verified or staff-confirmed |

## Configuration
See the v5 block in `.env.example`. `IDENTITY_GATE=off` exists only for isolating older pipeline tests and is refused in production. With `AI_VERIFY_MODE=dev_simulation` (demo only, refused in production) the gate is skipped and every screen is labelled as simulation.

## Limits
* A vision model can misread characters or misjudge appearance; unreadable fields are reported, never guessed, and a person decides.
* The visual descriptors are classical and uncalibrated; thresholds are heuristic.
* Serial reuse across students is checked against registered serials and cached readings, not against any external database.
* The provider receives the photographs (including any serial visible in them). Do not enable it if that is unacceptable.
* Tests use a protocol-level mock of the provider; no live Gemini call was made during development of this change.
