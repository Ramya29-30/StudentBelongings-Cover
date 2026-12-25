import { useState } from 'react';
import { CheckCircle2, CircleHelp, ShieldAlert } from 'lucide-react';
import { api, errMsg } from '../api';
import type { ClaimV3, IdentityRun, IdentityStatus } from '../types3';
import { Badge, ErrorBox, Notice, Table, TextArea, dt, useAction } from '../ui';

export const STATUS_LABEL: Record<IdentityStatus, string> = {
  VERIFIED: 'Device verified', PARTIALLY_VERIFIED: 'Device partially verified', MISMATCH: 'Device does not match', INSUFFICIENT_EVIDENCE: 'More evidence needed', MANUAL_REVIEW_REQUIRED: 'Manual review required',
};
const pct = (c: number | null | undefined) => (c == null ? 'not available' : `${Math.round(c * 100)}%`);
const CMP_LABEL: Record<string, string> = { MATCH: 'Agrees', DIFFERENT: 'Differs', UNKNOWN: 'Not readable', AMBIGUOUS: 'Needs a person to compare' };
const VERDICT_LABEL: Record<string, string> = { consistent: 'Consistent', inconsistent: 'Different design', weak: 'Too weak to rely on', unavailable: 'Not available' };

export function IdentityStatusBadge({ status }: { status: IdentityStatus }) {
  const ok = status === 'VERIFIED';
  const bad = status === 'MISMATCH';
  const Icon = ok ? CheckCircle2 : bad || status === 'MANUAL_REVIEW_REQUIRED' ? ShieldAlert : CircleHelp;
  return <span className={`badge id-status ${ok ? 'ok' : bad ? 'bad' : 'warn'}`}><Icon size={14} aria-hidden="true" /> {STATUS_LABEL[status]}</span>;
}

/** Sections A to D of the verification report. Students receive masked identifiers only; staff additionally see the raw readings (see StaffIdentityPanel). */
export function IdentityReport({ run }: { run: IdentityRun }) {
  const { A_identity: A, B_damage: B, C_evidence: C, D_next_steps: D } = run.report;
  const cmp = A.comparisons;
  return (
    <div className="identity-report">
      <section className="card" aria-labelledby="idA-h">
        <h2 id="idA-h" style={{ marginTop: 0 }}>A. Device identity verification</h2>
        <p><IdentityStatusBadge status={A.status} /> <span className="muted">Run {run.run}, {dt(run.created_at)}</span></p>
        <p><strong>{A.headline}</strong></p>
        <ul>{A.explanation.map(x => <li key={x}>{x}</li>)}</ul>
        <div className="cmp-grid">
          <dl className="kv" aria-label="Registered product information"><dt>Registered brand</dt><dd>{A.registered.brand || 'UNKNOWN'}</dd><dt>Registered model</dt><dd>{A.registered.model || 'UNKNOWN'}</dd>
            <dt>Registered model number</dt><dd>{A.registered.model_number}</dd><dt>Registered serial or device ID</dt><dd>{A.registered.serial_number}</dd></dl>
          <dl className="kv" aria-label="Submitted product information"><dt>Submitted brand</dt><dd>{A.submitted.brand}</dd><dt>Submitted model</dt><dd>{A.submitted.model}</dd>
            <dt>Submitted model number</dt><dd>{A.submitted.model_number}</dd><dt>Submitted serial or device ID</dt><dd>{A.submitted.serial_number}</dd></dl>
        </div>
        <Table caption="Identity comparison" head={['Check', 'Result', 'Detail']}>
          {([['Brand', cmp.brand], ['Model', cmp.model], ['Model number', cmp.model_number], ['Serial or device identifier', cmp.serial]] as const).map(([n, c]) =>
            <tr key={n}><td>{n}</td><td><Badge text={CMP_LABEL[c.status] === 'Agrees' ? 'Accepted' : c.status === 'DIFFERENT' ? 'Rejected' : 'Pending'} /> {CMP_LABEL[c.status] ?? c.status}</td><td>{c.note}</td></tr>)}
          {([['Front photograph', cmp.front_photo], ['Back photograph', cmp.back_photo]] as const).map(([n, c]) =>
            <tr key={n}><td>{n}</td><td>{VERDICT_LABEL[c.verdict] ?? c.verdict}</td><td>{c.reason} <span className="muted">({c.source})</span></td></tr>)}
        </Table>
        <p><strong>Identity confidence:</strong> {A.confidence.score == null ? A.confidence.label : `${A.confidence.label} (${pct(A.confidence.score)})`}. <span className="muted">{A.confidence.note}</span></p>
        {A.physical_characteristics.length > 0 && <details><summary>Physical characteristics compared</summary>
          <ul>{A.physical_characteristics.map((c, i) => <li key={i}>{c.side}: {c.name.replace(/_/g, ' ')} - {c.result.replace(/_/g, ' ')}{c.note ? ` (${c.note})` : ''}</li>)}</ul></details>}
        <details><summary>What this check can and cannot show</summary><ul>{A.limits.map(x => <li key={x}>{x}</li>)}</ul></details>
      </section>

      <section className="card" aria-labelledby="idB-h">
        <h2 id="idB-h" style={{ marginTop: 0 }}>B. Damage assessment</h2>
        {!B.performed && <Notice kind="info">{B.reason ?? B.explanation ?? 'Damage was not assessed.'}</Notice>}
        {B.partial_identity_note && <Notice kind="warn">{B.partial_identity_note}</Notice>}
        {B.performed && (B.findings.length === 0 ? <p>{B.explanation}</p> : (
          <Table caption="Damage findings" head={['Category', 'Confidence', 'Photograph', 'Severity', 'What is visible']} numCols={[1]}>
            {B.findings.map((f, i) => <tr key={i}><td>{f.category}</td><td className="num">{pct(f.confidence)}</td><td>{f.image_role}: {f.image_name}</td><td>{f.severity.replace(/_/g, ' ')}</td><td>{f.explanation}</td></tr>)}
          </Table>))}
        <p className="hint">{B.advisory} Confidence values are reported by the model and are not calibrated.</p>
      </section>

      <section className="card" aria-labelledby="idC-h">
        <h2 id="idC-h" style={{ marginTop: 0 }}>C. Evidence and authenticity</h2>
        <dl className="kv">
          <dt>Duplicate detection</dt><dd>{(C.duplicate_check as { note?: string; result?: string }).result ?? 'Not run'}{(C.duplicate_check as { note?: string }).note ? `. ${(C.duplicate_check as { note?: string }).note}` : ''}</dd>
          <dt>Image quality</dt><dd>{C.quality_result ?? 'Not run'}{C.image_quality.some(q => q.issues.length) ? `: ${C.image_quality.flatMap(q => q.issues.map(i => `${q.image} ${i}`)).join('; ')}` : ''}</dd>
          <dt>Metadata</dt><dd>{C.metadata.length ? C.metadata.map(m => `${m.image}: camera data ${m.camera_data_present ? 'present' : 'absent'}`).join('; ') : 'None'}. {C.metadata_policy}</dd>
          <dt>Missing evidence</dt><dd>{C.missing_evidence.length ? C.missing_evidence.join(' ') : 'None'}</dd>
        </dl>
        {C.risk_indicators.length > 0 ? <ul>{C.risk_indicators.map((r, i) => <li key={i}><Badge text={r.severity === 'high' ? 'Rejected' : 'Pending'} /> {r.text}</li>)}</ul> : <p>No risk indicators were raised.</p>}
        <p className="hint">{C.authenticity_note}</p>
      </section>

      <section className="card" aria-labelledby="idD-h">
        <h2 id="idD-h" style={{ marginTop: 0 }}>D. Next steps</h2>
        <p><strong>{D.summary}</strong></p>
        <ul>{D.actions.map((a, i) => <li key={i} data-code={a.code}>{a.text}</li>)}</ul>
      </section>
    </div>
  );
}

/** Staff only: raw readings, side-by-side photographs, manual identity review and the advisory damage assessment. None of these decide the claim. */
export function StaffIdentityPanel({ claim, run, onChanged }: { claim: ClaimV3; run: IdentityRun; onChanged: () => void }) {
  const [decision, setDecision] = useState('confirm_identity');
  const [note, setNote] = useState('');
  const [err, setErr] = useState('');
  const { run: act, busy } = useAction();
  const inReview = claim.status === 'Exceptional Review Required';
  const claimImgs = run.staff?.image_refs.filter(r => r.source === 'claim') ?? [];
  const regImgs = run.staff?.image_refs.filter(r => r.source === 'registration') ?? [];
  const review = async () => { setErr(''); if (await act(() => api(`/v2/claims/${claim.id}/identity-review`, { method: 'POST', body: { run_id: run.id, decision, note } }), 'Identity review recorded.')) { setNote(''); onChanged(); } };
  const assess = async () => { setErr(''); try { await api(`/v2/claims/${claim.id}/damage-assessment`, { method: 'POST' }); onChanged(); } catch (e) { setErr(errMsg(e)); } };
  const confirmed = (run.reviews ?? []).some(r => r.decision === 'confirm_identity');
  return (
    <section className="card" aria-labelledby="idS-h">
      <h2 id="idS-h" style={{ marginTop: 0 }}>Identity review (staff)</h2>
      <p className="hint">The AI status is advisory. Your identity determination is recorded for the claim review; it does not approve, reject or pay the claim.</p>
      <h3>Registered and submitted photographs</h3>
      <div className="photo-pair">
        {regImgs.map(r => <figure key={`r${r.image_id}`}><img src={`/api/v2/assets/${claim.asset_id}/evidence/${r.image_id}/file`} alt={`Registered ${r.role} photograph ${r.name}`} /><figcaption>Registered {r.role}</figcaption></figure>)}
        {claimImgs.map(r => <figure key={`c${r.image_id}`}><img src={`/api/v2/claims/${claim.id}/images/${r.image_id}/file`} alt={`Submitted ${r.role} photograph ${r.name}`} /><figcaption>Submitted {r.role}</figcaption></figure>)}
      </div>
      <details><summary>Raw readings from each photograph (staff only)</summary>
        <Table caption="Raw readings" head={['Source', 'Photograph', 'Brand', 'Model', 'Model number', 'Serial (raw text)']}>
          {(run.staff?.readings ?? []).map((r, i) => r.ok
            ? <tr key={i}><td>{r.source} {r.side}</td><td>{r.name}</td><td>{r.result.fields.brand.value}</td><td>{r.result.fields.model_name.value}</td><td>{r.result.fields.model_number.value}</td><td>{r.result.fields.serial_number.raw_text || 'UNKNOWN'}</td></tr>
            : <tr key={i}><td>{r.source} {r.side}</td><td>{r.name}</td><td colSpan={4}>Not read: {r.error}</td></tr>)}
        </Table></details>
      {(run.reviews ?? []).length > 0 && <Table caption="Identity reviews" head={['Decision', 'Note', 'When']}>{run.reviews!.map(r => <tr key={r.id}><td>{r.decision.replace(/_/g, ' ')}</td><td>{r.note}</td><td>{dt(r.created_at)}</td></tr>)}</Table>}
      {inReview && (
        <>
          <label className="field"><span>Identity decision</span>
            <select value={decision} onChange={e => setDecision(e.target.value)}>
              <option value="confirm_identity">Confirm this is the registered device</option><option value="reject_identity">Record that this is not the registered device</option><option value="request_new_photos">Ask the student for new photographs</option>
            </select></label>
          <TextArea label="Note (recorded; shown to the student if you ask for new photographs)" value={note} onChange={e => setNote(e.target.value)} />
          <div className="row"><button disabled={busy || note.trim().length < 5} onClick={() => void review()}>Record identity review</button></div>
        </>)}
      {(run.damage_allowed || confirmed) && <div className="row"><button type="button" className="secondary" onClick={() => void assess()}>Run advisory damage assessment</button></div>}
      {(run.damage_assessments ?? []).filter(d => d.trigger === 'staff').map(d => <p key={d.id}>Staff damage assessment {d.run} ({d.identity_basis.replace(/_/g, ' ').toLowerCase()}): {d.result.explanation}</p>)}
      <ErrorBox message={err} />
    </section>
  );
}
