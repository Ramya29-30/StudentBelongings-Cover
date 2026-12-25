# Gemini configuration and verification paths

## Settings (backend `.env`, never the frontend)

```
AI_PROVIDER=gemini
AI_VERIFY_MODE=auto
GEMINI_API_KEY=<your key, kept private>
GEMINI_MODEL=<a model name from Google's current documentation>
```

Copy `.env.example` to `.env` and fill in the key. The key is read only by the backend, sent in the `x-goog-api-key` header, and scrubbed from logs and errors.

## How configuration is resolved

1. A variable already set in the process environment (for example a Windows user or system variable) wins over `.env`.
2. Otherwise `backend/.env` is used, then `<project>/.env`.
3. If a name appears more than once in one file, the **last** value wins and a warning is logged.
4. Overrides are reported by variable name only (never values) in the startup log and in `config_warnings` of the admin AI capabilities response.

Windows check: run `echo %AI_VERIFY_MODE%` and `echo %GEMINI_API_KEY%` in the shell that starts the backend. If either prints something unexpected, remove the variable (`setx AI_VERIFY_MODE ""` and open a new terminal) so `.env` applies.

## Root cause of "simulation results in the main pipeline"

The shipped `.env.example` set `AI_VERIFY_MODE=dev_simulation`. A copied `.env` therefore contained that line plus a later `AI_VERIFY_MODE=auto`, and the old loader kept the **first** value. The pipeline then ran in development simulation (damage assumed from the claim form) while the separate assessor button, which calls Gemini directly, kept working.

## The two paths (kept separate)

| | Main verification (`POST /api/v2/claims/{id}/verify`) | Assessor analysis (`POST /api/v2/claims/{id}/images/{iid}/gemini-analysis`) |
|---|---|---|
| Who | the claimant (student) | assessor or admin only |
| Gemini input | up to 3 usable claim photos, image bytes sent inline | the one selected photo |
| Writes | verification report, status, rules, review routing | one audit entry, nothing else |
| Authority | evidence report only; a person decides | advisory only, never changes status, decision or payout |

If Gemini fails (timeout, rate limit, bad response, rejected key), the report says the provider could not analyse the photos, the mode is `limited`, no damage is invented, and the claim goes to staff review.

## Live test

Not performed in the delivery environment (no key and no access to Google). After setting your key, sign in as admin and use the existing AI "Test connection" action, then submit a claim with a real photo and confirm the report mode is `vision_language_model` and the model name is shown.
