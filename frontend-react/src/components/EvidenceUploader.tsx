import { useEffect, useRef, useState } from 'react';
import { Trash2 } from 'lucide-react';
import { api, errMsg, uploadFile } from '../api';
import { checkImage } from '../imageCheck';
import type { ClaimImageV3, ImageRole } from '../types3';
import { ErrorBox } from '../ui';

export const FRONT_HELP = 'Upload a clear photograph of the entire front side of your laptop. The Lenovo branding, model name where available, keyboard, screen and visible damage should be clearly visible.';
export const BACK_HELP = 'Upload a clear photograph of the complete underside or back of your laptop. Make sure the product information label, model number, regulatory information and serial number or device ID are visible.';
export const ADDITIONAL_HELP = 'Optional, up to 6 photographs: a close-up of the damaged screen, damaged corners, broken hinges, keyboard damage, a side profile, or extra photographs of an identification label.';

interface Pending { key: string; role: ImageRole; name: string; size: number; preview: string; state: 'checking' | 'uploading' | 'error'; progress: number; error: string }
const kb = (n: number) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

interface Props { claimId: number; images: ClaimImageV3[]; disabled?: boolean; maxAdditional?: number; maxMb?: number; minSide?: number; onChanged: () => void; problems?: Record<string, string> }

/** Three clearly separated evidence sections. Every selected file is shown with a preview, its name, its size and progress; a refused file shows why. Nothing is dropped silently. */
export function EvidenceUploader({ claimId, images, disabled, maxAdditional = 6, maxMb = 8, minSide = 320, onChanged, problems = {} }: Props) {
  const [pending, setPending] = useState<Pending[]>([]);
  const [err, setErr] = useState('');
  const urls = useRef<string[]>([]);
  useEffect(() => () => urls.current.forEach(u => URL.revokeObjectURL(u)), []);
  const front = images.find(i => i.role === 'front');
  const back = images.find(i => i.role === 'back');
  const extras = images.filter(i => i.role === 'additional');
  const patch = (key: string, p: Partial<Pending>) => setPending(x => x.map(i => (i.key === key ? { ...i, ...p } : i)));

  const send = async (role: ImageRole, files: File[]) => {
    setErr('');
    for (const file of files) {
      const key = `${role}-${file.name}-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
      const preview = URL.createObjectURL(file); urls.current.push(preview);
      setPending(x => [...x.filter(i => !(role !== 'additional' && i.role === role)), { key, role, name: file.name, size: file.size, preview, state: 'checking', progress: 0, error: '' }]);
      const problem = await checkImage(file, { maxMb, minSide });
      if (problem) { patch(key, { state: 'error', error: problem }); continue; }
      patch(key, { state: 'uploading' });
      const form = new FormData(); form.set('file', file); form.set('role', role);
      try {
        await uploadFile(`/v2/claims/${claimId}/images`, form, pct => patch(key, { progress: pct }));
        setPending(x => x.filter(i => i.key !== key));
        onChanged();
      } catch (e) { patch(key, { state: 'error', error: `${file.name}: ${errMsg(e)}` }); }
    }
  };
  const remove = async (im: ClaimImageV3) => {
    setErr('');
    try { await api(`/v2/claims/${claimId}/images/${im.id}`, { method: 'DELETE' }); onChanged(); } catch (e) { setErr(`${im.original_name}: ${errMsg(e)}`); }
  };
  const dismiss = (key: string) => setPending(x => x.filter(i => i.key !== key));

  const slot = (role: 'front' | 'back', title: string, help: string, im: ClaimImageV3 | undefined) => {
    const pend = pending.filter(p => p.role === role);
    const id = `up-${role}`;
    return (
      <section className="card upload-slot" aria-labelledby={`${id}-h`} data-role={role}>
        <h3 id={`${id}-h`} style={{ marginTop: 0 }}>{title} <span className="badge warn">Required</span></h3>
        <p className="muted" id={`${id}-help`}>{help}</p>
        {problems[role] && <div className="alert warn" role="alert">{problems[role]}</div>}
        {im && !pend.length && (
          <div className="upload-item">
            <img src={`/api/v2/claims/${claimId}/images/${im.id}/file`} alt={`Uploaded ${im.original_name}`} />
            <div><strong>{im.original_name}</strong><div className="muted">{kb(im.size_bytes)}, {im.width} x {im.height} pixels</div><div className="muted">Uploaded</div></div>
            <button type="button" className="secondary" disabled={disabled} onClick={() => void remove(im)} aria-label={`Remove ${title.toLowerCase()} ${im.original_name}`}><Trash2 size={14} aria-hidden="true" /> Remove</button>
          </div>)}
        {pend.map(p => <PendingRow key={p.key} p={p} onDismiss={() => dismiss(p.key)} />)}
        <label className="field"><span>{im ? `Replace ${title.toLowerCase()}` : `Choose ${title.toLowerCase()}`}</span>
          <input type="file" accept=".jpg,.jpeg,.png,image/jpeg,image/png" aria-describedby={`${id}-help`} aria-label={title} disabled={disabled} onChange={e => { const f = Array.from(e.target.files ?? []); e.target.value = ''; if (f.length) void send(role, f.slice(0, 1)); }} /></label>
      </section>);
  };
  const room = maxAdditional - extras.length;
  const pendExtra = pending.filter(p => p.role === 'additional');
  return (
    <div className="upload-sections">
      {slot('front', 'Front photograph', FRONT_HELP, front)}
      {slot('back', 'Back photograph', BACK_HELP, back)}
      <section className="card upload-slot" aria-labelledby="up-add-h" data-role="additional">
        <h3 id="up-add-h" style={{ marginTop: 0 }}>Additional photographs <span className="badge">Optional, maximum {maxAdditional}</span></h3>
        <p className="muted" id="up-add-help">{ADDITIONAL_HELP}</p>
        {extras.map(im => (
          <div className="upload-item" key={im.id}>
            <img src={`/api/v2/claims/${claimId}/images/${im.id}/file`} alt={`Uploaded ${im.original_name}`} />
            <div><strong>{im.original_name}</strong><div className="muted">{kb(im.size_bytes)}, {im.width} x {im.height} pixels</div><div className="muted">Uploaded</div></div>
            <button type="button" className="secondary" disabled={disabled} onClick={() => void remove(im)} aria-label={`Remove additional photograph ${im.original_name}`}><Trash2 size={14} aria-hidden="true" /> Remove</button>
          </div>))}
        {pendExtra.map(p => <PendingRow key={p.key} p={p} onDismiss={() => dismiss(p.key)} />)}
        <p className="hint">{extras.length} of {maxAdditional} added.</p>
        <label className="field"><span>Add additional photographs</span>
          <input type="file" multiple accept=".jpg,.jpeg,.png,image/jpeg,image/png" aria-describedby="up-add-help" aria-label="Additional photographs" disabled={disabled || room <= 0}
            onChange={e => {
              const f = Array.from(e.target.files ?? []); e.target.value = '';
              if (f.length && room > 0) void send('additional', f.slice(0, room));
              if (f.length > room) setErr(`Only ${Math.max(room, 0)} more additional photograph${room === 1 ? '' : 's'} can be added; ${f.length - Math.max(room, 0)} not added: ${f.slice(Math.max(room, 0)).map(x => x.name).join(', ')}.`);
            }} /></label>
      </section>
      <ErrorBox message={err} />
    </div>
  );
}

function PendingRow({ p, onDismiss }: { p: Pending; onDismiss: () => void }) {
  return (
    <div className="upload-item" role="group" aria-label={`Selected ${p.name}`}>
      <img src={p.preview} alt={`Selected ${p.name}`} />
      <div>
        <strong>{p.name}</strong><div className="muted">{kb(p.size)}</div>
        {p.state === 'checking' && <div className="muted" role="status">Checking the photograph...</div>}
        {p.state === 'uploading' && <div><progress max={100} value={p.progress} aria-label={`Upload progress for ${p.name}`} /> <span role="status">{p.progress}%</span></div>}
        {p.state === 'error' && <div className="alert error" role="alert">{p.error} This photograph was not uploaded.</div>}
      </div>
      {p.state === 'error' && <button type="button" className="secondary" onClick={onDismiss}>Dismiss</button>}
    </div>
  );
}
