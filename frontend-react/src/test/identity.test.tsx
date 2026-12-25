import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ADDITIONAL_HELP, BACK_HELP, FRONT_HELP } from '../components/EvidenceUploader';
import { base, calls, mockApi, renderApp } from './harness';

/** XMLHttpRequest stand-in: records every upload (path + form) and reports progress, then answers 201. */
const uploads: { path: string; role: string; name: string }[] = [];
let failWith: { status: number; body: unknown } | null = null;
class FakeXHR {
  upload: { onprogress: ((e: { lengthComputable: boolean; loaded: number; total: number }) => void) | null } = { onprogress: null };
  onload: (() => void) | null = null; onerror: (() => void) | null = null; status = 0; responseText = ''; withCredentials = false; path = '';
  open(_m: string, p: string) { this.path = p; }
  setRequestHeader() { /* csrf */ }
  send(form: FormData) {
    uploads.push({ path: this.path, role: String(form.get('role')), name: (form.get('file') as File).name });
    this.upload.onprogress?.({ lengthComputable: true, loaded: 50, total: 100 });
    setTimeout(() => { this.status = failWith?.status ?? 201; this.responseText = JSON.stringify(failWith?.body ?? { id: 9 }); this.onload?.(); }, 0);
  }
}

const claim = (over: object = {}) => ({ id: 11, claim_number: 'CLM-1', status: 'Submitted', asset_id: 3, asset_name: 'Lenovo IdeaPad', asset_category: 'Laptop', policy_number: 'P1', claimant_name: 'Riya', incident_date: '2026-11-01', incident_type: 'Accidental Damage',
  damage_type: 'Broken screen', description: 'The screen cracked.', estimated_repair_cost: null, images: [], ...over });
const img = (id: number, role: string, name: string) => ({ id, original_name: name, size_bytes: 204800, width: 1280, height: 960, role });
const png = (name = 'front.png', type = 'image/png', size = 2048) => new File([new Uint8Array(size)], name, { type });

const A = (status: string, over: object = {}) => ({
  status, scenario: 'X', headline: status === 'MISMATCH' ? 'The device in the photographs does not match the registered device.' : 'More evidence is needed before the device can be verified.', explanation: ['The brand in the submitted photographs differs from the registered brand.'],
  confidence: { score: null, label: 'Not enough evidence', note: 'n', components: [] },
  registered: { brand: 'Lenovo', model: 'IdeaPad Slim 3', model_number: '82XB', serial_number: '******C123', photographs: [] },
  submitted: { brand: 'Dell', model: 'Inspiron 15', model_number: 'P106F', serial_number: '******Z777', photographs: [] },
  comparisons: { brand: { status: 'DIFFERENT', note: 'Brand differs.' }, model: { status: 'DIFFERENT', note: 'Model differs.' }, model_number: { status: 'DIFFERENT', note: 'n' }, serial: { status: 'DIFFERENT', note: 'Serial differs.' },
    front_photo: { verdict: 'consistent', source: 'vision model', reason: 'ok', registered_photo_available: true, classical_cv: null }, back_photo: { verdict: 'weak', source: 'vision model', reason: 'weak', registered_photo_available: true, classical_cv: null } },
  physical_characteristics: [], limits: ['A matching model does not show that two photographs show the same physical device.'], ...over });
const run = (status: string, d: object = {}, a: object = {}) => ({ id: 21, run: 1, status, scenario: 'X', confidence: null, damage_allowed: false, created_at: '2026-11-02T10:00:00', advisory: 'adv',
  report: { schema: 'identity-report-1', A_identity: A(status, a),
    B_damage: { performed: false, reason: 'Damage was not assessed because the device identity was not verified.', findings: [], advisory: 'AI observations are advisory. A staff assessor makes every insurance decision.' },
    C_evidence: { duplicate_check: { result: 'No duplicates found' }, image_quality: [], quality_result: 'Good', metadata: [], metadata_policy: 'Missing metadata is never treated as a risk indicator.', missing_evidence: [], risk_indicators: [], authenticity_note: 'note' },
    D_next_steps: { summary: 'Fix the back photograph.', actions: [{ code: 'REPLACE_BACK', role: 'back', text: 'Upload a clearer back photograph: the label could not be read.' }], replace_photographs: [{ role: 'back', problem: 'label_unreadable', instruction: 'Upload a clearer back photograph: the label could not be read.' }] } }, ...d });

beforeEach(() => { uploads.length = 0; failWith = null; vi.stubGlobal('XMLHttpRequest', FakeXHR); vi.stubGlobal('createImageBitmap', async () => ({ width: 1280, height: 960, close() { /* */ } })); vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: () => 'blob:x', revokeObjectURL: () => undefined })); });
afterEach(() => vi.unstubAllGlobals());

describe('claim evidence upload', () => {
  it('shows three separate sections with the required instructions and blocks submission until front and back exist', async () => {
    mockApi({ ...base('student'), 'GET /v2/claims/11': claim(), 'GET /v2/ai/capabilities': { effective_mode: 'vision_language_model', note: '' } });
    renderApp('/student/claims/11');
    const front = await screen.findByRole('region', { name: /Front photograph/ });
    const back = screen.getByRole('region', { name: /Back photograph/ });
    const extra = screen.getByRole('region', { name: /Additional photographs/ });
    expect(within(front).getByText(FRONT_HELP)).toBeInTheDocument();
    expect(within(back).getByText(BACK_HELP)).toBeInTheDocument();
    expect(within(extra).getByText(ADDITIONAL_HELP)).toBeInTheDocument();
    expect(within(front).getByText('Required')).toBeInTheDocument();
    expect(within(extra).getByText(/Optional, maximum 6/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Submit claim for verification/ })).toBeDisabled();
    expect(screen.getByText(/front and back photographs are both required/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/serial/i)).toBeNull(); // the student is never asked to re-enter registration data
  });

  it('uploads a photograph into its slot with progress, then shows it with name, size and replace/remove controls', async () => {
    let images: unknown[] = [];
    mockApi({ ...base('student'), 'GET /v2/claims/11': () => claim({ images }), 'GET /v2/ai/capabilities': null, 'DELETE /v2/claims/11/images/5': { id: 5, removed: true } });
    renderApp('/student/claims/11');
    const front = await screen.findByRole('region', { name: /Front photograph/ });
    const user = userEvent.setup();
    images = [img(5, 'front', 'front.png')];
    await user.upload(within(front).getByLabelText('Front photograph', { selector: 'input' }), png('front.png'));
    await waitFor(() => expect(uploads).toEqual([{ path: '/api/v2/claims/11/images', role: 'front', name: 'front.png' }]));
    expect(await within(front).findByRole('img', { name: 'Uploaded front.png' })).toBeInTheDocument();
    expect(within(front).getByText(/200 KB, 1280 x 960 pixels/)).toBeInTheDocument();
    expect(within(front).getByText(/Replace front photograph/)).toBeInTheDocument();
    images = [];
    await user.click(within(front).getByRole('button', { name: /Remove front photograph front.png/ }));
    await waitFor(() => expect(calls.some(c => c.method === 'DELETE' && c.path === '/v2/claims/11/images/5')).toBe(true));
  });

  it('never discards a refused file silently: wrong type, too large and too small each show a specific message and nothing is uploaded', async () => {
    mockApi({ ...base('student'), 'GET /v2/claims/11': claim(), 'GET /v2/ai/capabilities': null });
    renderApp('/student/claims/11');
    const back = await screen.findByRole('region', { name: /Back photograph/ });
    const input = within(back).getByLabelText('Back photograph', { selector: 'input' });
    const user = userEvent.setup({ applyAccept: false });
    await user.upload(input, new File(['x'], 'scan.gif', { type: 'image/gif' }));
    expect(await within(back).findByText(/scan.gif: only JPEG and PNG photographs are accepted/)).toBeInTheDocument();
    await user.upload(input, png('huge.png', 'image/png', 9 * 1024 * 1024));
    expect(await within(back).findByText(/huge.png: the file is 9.0 MB. The limit is 8 MB/)).toBeInTheDocument();
    vi.stubGlobal('createImageBitmap', async () => ({ width: 200, height: 150, close() { /* */ } }));
    await user.upload(input, png('tiny.png'));
    expect(await within(back).findByText(/tiny.png: the image is too small \(200 x 150 pixels\)/)).toBeInTheDocument();
    expect(uploads).toEqual([]);
    expect(within(back).getAllByText(/was not uploaded/).length).toBeGreaterThan(0);
  });

  it('shows the server refusal for an upload and keeps the message visible', async () => {
    failWith = { status: 422, body: { detail: 'Photo: the image is too small (300 x 200 pixels).' } };
    mockApi({ ...base('student'), 'GET /v2/claims/11': claim(), 'GET /v2/ai/capabilities': null });
    renderApp('/student/claims/11');
    const extra = await screen.findByRole('region', { name: /Additional photographs/ });
    await userEvent.setup().upload(within(extra).getByLabelText('Additional photographs', { selector: 'input' }), [png('a.png'), png('b.png')]);
    expect(await within(extra).findAllByText(/the image is too small \(300 x 200 pixels\)/)).toHaveLength(2);
  });

  it('limits additional photographs to six and tells the student which files were not added', async () => {
    mockApi({ ...base('student'), 'GET /v2/claims/11': claim({ images: [1, 2, 3, 4, 5].map(i => img(i, 'additional', `x${i}.png`)) }), 'GET /v2/ai/capabilities': null });
    renderApp('/student/claims/11');
    const extra = await screen.findByRole('region', { name: /Additional photographs/ });
    expect(within(extra).getByText('5 of 6 added.')).toBeInTheDocument();
    await userEvent.setup().upload(within(extra).getByLabelText('Additional photographs', { selector: 'input' }), [png('y1.png'), png('y2.png')]);
    expect(await screen.findByText(/Only 1 more additional photograph can be added; 1 not added: y2.png/)).toBeInTheDocument();
    await waitFor(() => expect(uploads.map(u => u.name)).toEqual(['y1.png']));
  });

  it('enables submission once front and back exist and posts the verification request', async () => {
    mockApi({ ...base('student'), 'GET /v2/claims/11': claim({ images: [img(1, 'front', 'f.png'), img(2, 'back', 'b.png')] }), 'GET /v2/ai/capabilities': null, 'POST /v2/claims/11/verify': { id: 11 } });
    renderApp('/student/claims/11');
    const btn = await screen.findByRole('button', { name: /Submit claim for verification/ });
    expect(btn).toBeEnabled();
    await userEvent.setup().click(btn);
    await waitFor(() => expect(calls.some(c => c.method === 'POST' && c.path === '/v2/claims/11/verify')).toBe(true));
  });
});

describe('identity report', () => {
  it('tells the student exactly which photograph to replace and why', async () => {
    mockApi({ ...base('student'), 'GET /v2/claims/11': claim({ status: 'More Evidence Required', decision_reason: 'More evidence is required.', identity: run('INSUFFICIENT_EVIDENCE'), images: [img(1, 'front', 'f.png'), img(2, 'back', 'b.png')] }), 'GET /v2/ai/capabilities': null });
    renderApp('/student/claims/11');
    const back = await screen.findByRole('region', { name: /Back photograph/ });
    expect(within(back).getByRole('alert')).toHaveTextContent('Upload a clearer back photograph: the label could not be read.');
    expect(screen.getByRole('heading', { name: 'A. Device identity verification' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'D. Next steps' })).toBeInTheDocument();
  });

  it('renders sections A to D for a mismatch with masked identifiers, no damage assessment and no staff controls', async () => {
    mockApi({ ...base('student'), 'GET /v2/claims/11': claim({ status: 'Exceptional Review Required', identity: run('MISMATCH') }), 'GET /v2/ai/capabilities': null });
    renderApp('/student/claims/11');
    expect(await screen.findByText('Device does not match')).toBeInTheDocument();
    for (const h of ['A. Device identity verification', 'B. Damage assessment', 'C. Evidence and authenticity', 'D. Next steps']) expect(screen.getByRole('heading', { name: h })).toBeInTheDocument();
    expect(screen.getByText('******C123')).toBeInTheDocument();
    expect(screen.getByText('Damage was not assessed because the device identity was not verified.')).toBeInTheDocument();
    expect(screen.getByRole('table', { name: 'Identity comparison' })).toBeInTheDocument();
    expect(screen.queryByText(/Identity review \(staff\)/)).toBeNull();
    expect(document.body.textContent).not.toMatch(/PF3ABC123/);
  });

  it('lists damage findings with category, confidence, photograph and explanation, marked advisory', async () => {
    const r = run('VERIFIED');
    r.report.B_damage = { performed: true, status: 'Assessed', explanation: 'Visible damage reported.', findings: [{ category: 'Cracked display', confidence: 0.86, image_role: 'front', image_name: 'f.png', image_id: 1, explanation: 'A crack runs across the lower left.', severity: 'moderate', already_in_registered_photo: 'no' }],
      advisory: 'AI observations are advisory. A staff assessor makes every insurance decision.' } as never;
    mockApi({ ...base('student'), 'GET /v2/claims/11': claim({ status: 'Exceptional Review Required', identity: r }), 'GET /v2/ai/capabilities': null });
    renderApp('/student/claims/11');
    const t = await screen.findByRole('table', { name: 'Damage findings' });
    expect(within(t).getByText('Cracked display')).toBeInTheDocument();
    expect(within(t).getByText('86%')).toBeInTheDocument();
    expect(within(t).getByText('front: f.png')).toBeInTheDocument();
    expect(screen.getByText(/AI observations are advisory/)).toBeInTheDocument();
  });

  it('lets an assessor record an identity review with a note and offers the advisory damage assessment only when allowed', async () => {
    const r = { ...run('MANUAL_REVIEW_REQUIRED'), staff: { readings: [], errors: [], image_refs: [{ role: 'front', source: 'claim', image_id: 1, name: 'f.png' }, { role: 'front', source: 'registration', image_id: 8, name: 'reg.png' }] }, reviews: [], damage_assessments: [] };
    mockApi({ ...base('assessor'), 'GET /v2/claims/11': claim({ status: 'Exceptional Review Required', identity: r }), 'GET /v2/ai/capabilities': null, 'POST /v2/claims/11/identity-review': { id: 11 } });
    renderApp('/assessor/reviews/11');
    expect(await screen.findByText('Identity review (staff)')).toBeInTheDocument();
    expect(screen.getByAltText('Registered front photograph reg.png')).toHaveAttribute('src', '/api/v2/assets/3/evidence/8/file');
    expect(screen.queryByRole('button', { name: /advisory damage assessment/ })).toBeNull(); // identity not verified and not confirmed
    const user = userEvent.setup();
    const btn = screen.getByRole('button', { name: 'Record identity review' });
    expect(btn).toBeDisabled();
    await user.type(screen.getByLabelText(/Note \(recorded/), 'Compared the labels by eye.');
    await user.click(btn);
    await waitFor(() => expect(calls.find(c => c.path === '/v2/claims/11/identity-review')?.body).toEqual({ run_id: 21, decision: 'confirm_identity', note: 'Compared the labels by eye.' }));
  });
});
