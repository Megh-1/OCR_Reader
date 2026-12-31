export class ApiValidationError extends Error {
  constructor(status, detail) {
    super(`Request failed (${status})`);
    this.status = status;
    this.detail = detail;
  }
}

/**
 * Normalizes whatever shape the backend's error body actually has into
 * readable lines. FastAPI/Pydantic validation failures (bad bbox range,
 * x1<x2, zero anchors) come back as `{"detail": [{"loc":[...], "msg":...}]}`
 * - a list, not a single message - so that's handled explicitly rather
 * than just stringifying the whole body.
 */
export function formatErrorDetail(detail) {
  if (Array.isArray(detail)) {
    return detail.map((item) => {
      const loc = Array.isArray(item?.loc) ? item.loc.join('.') : String(item?.loc ?? '');
      return `${loc}: ${item?.msg ?? JSON.stringify(item)}`;
    });
  }
  if (typeof detail === 'string') return [detail];
  if (detail && typeof detail === 'object') {
    return [detail.message ?? JSON.stringify(detail)];
  }
  return ['Unknown error'];
}

export function errorLines(err) {
  if (err instanceof ApiValidationError) return formatErrorDetail(err.detail);
  return [String(err?.message ?? err)];
}

// The session is an HttpOnly cookie the browser sends by itself. Changes also carry the session's CSRF token, which is only kept in memory.
let csrfToken = '';
export const SIGNED_OUT_EVENT = 'idp:signed-out';

async function requestJson(url, options = {}) {
  const unsafe = options.method && options.method !== 'GET';
  const res = await fetch(url, unsafe && csrfToken ? { ...options, headers: { ...options.headers, 'X-CSRF-Token': csrfToken } } : options);
  const body = res.status === 204 ? null : await res.json().catch(() => null);

  if (res.status === 401 && !url.startsWith('/auth/')) window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
  if (!res.ok) {
    throw new ApiValidationError(res.status, body?.detail ?? body);
  }
  return body;
}

// --- sign-in -------------------------------------------------------------------------
const remember = (me) => {
  csrfToken = me.csrf_token;
  return me;
};
export const getMe = () => requestJson('/auth/me').then(remember);
export const signIn = (username, password) =>
  requestJson('/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  }).then(remember);
export const signOut = () => requestJson('/auth/logout', { method: 'POST' });

// --- templates (Modules 3/4) ---------------------------------------------------------
export function createTemplate(payload) {
  return requestJson('/templates', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}
/** The template scan of the boxes being drawn, run on the sample image they are drawn on (nothing is stored). */
export function testTemplateAssign(imageBlob, fields, baseSchema) {
  const form = new FormData();
  form.append('file', imageBlob, 'sample.png');
  form.append('fields', JSON.stringify(fields));
  if (baseSchema) form.append('base_schema', baseSchema);
  return requestJson('/templates/test-assign', { method: 'POST', body: form });
}
export const listTemplates = () => requestJson('/templates');
export const getTemplate = (templateId) => requestJson(`/templates/${encodeURIComponent(templateId)}`);
export const listTemplateVersions = (templateId) => requestJson(`/templates/${encodeURIComponent(templateId)}/versions`);
export const getTemplateVersion = (templateId, version) =>
  requestJson(`/templates/${encodeURIComponent(templateId)}/versions/${version}`);

// --- results (Module 8) --------------------------------------------------------------
export const listResults = (limit = 60, setAside = null) =>
  requestJson(`/results?limit=${limit}${setAside === null ? '' : `&set_aside=${setAside}`}`);
export const getExtractionResult = (resultId) => requestJson(`/results/${resultId}`);
export const resultImageUrl = (resultId) => `/results/${resultId}/image`;
export const resultOriginalUrl = (resultId) => `/results/${resultId}/original`;
export const getResultPage = (resultId) => requestJson(`/results/${resultId}/page`);
export const locateResultField = (resultId, fieldId) => requestJson(`/results/${resultId}/locate?field_id=${encodeURIComponent(fieldId)}`);

export function correctResultField(resultId, fieldId, value) {
  return requestJson(`/results/${resultId}/fields/${encodeURIComponent(fieldId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ value }),
  });
}

// --- review queue (Module 9) ---------------------------------------------------------
export const listReviewQueue = (status = 'pending', batchId = null) =>
  requestJson(`/review?status=${encodeURIComponent(status)}${batchId ? `&batch_id=${encodeURIComponent(batchId)}` : ''}`);

export function resolveFieldReview(queueId, confirmedValue) {
  return requestJson(`/review/${queueId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ confirmed_value: confirmedValue }),
  });
}

export function resolveNewTemplateNeeded(queueId, createdTemplateId) {
  return requestJson(`/review/${queueId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ created_template_id: createdTemplateId }),
  });
}

// --- batch ---------------------------------------------------------------------------
/** Multipart, not JSON - no Content-Type header on purpose, so the browser sets the boundary. */
export function submitBatch(files, typeHint, readAllPages = false) {
  const formData = new FormData();
  for (const file of files) formData.append('files', file);
  if (readAllPages) formData.append('read_all_pages', 'true');
  if (typeHint) formData.append('type_hint', typeHint);
  return requestJson('/documents/batch', { method: 'POST', body: formData });
}
export const getBatchStatus = (batchId) => requestJson(`/documents/batch/${batchId}/status`);

// --- rule editor ---------------------------------------------------------------------
export const suggestChecks = (templateId) =>
  requestJson('/templates/suggest-checks', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ template_id: templateId }),
  });
export const testCheck = (templateId, check) =>
  requestJson('/templates/test-check', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ template_id: templateId, check }),
  });
export const getReviewGroups = (by, { batchId = null, includeRejected = false, limit = 50, offset = 0 } = {}) =>
  requestJson(
    `/review/groups?by=${by}&limit=${limit}&offset=${offset}${batchId ? `&batch_id=${encodeURIComponent(batchId)}` : ''}${includeRejected ? '&include_rejected=true' : ''}`,
  );

const postJson = (url, body) => requestJson(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
/** One typed value for every entry of a group; the server holds a random sample back and checks the field's format rule. */
export const bulkCorrect = (entryIds, correctedValue) => postJson('/review/bulk-correct', { entry_ids: entryIds, corrected_value: correctedValue });
/** What the vision model read and an independent check backed: the server picks them, the client only asks how many. */
export const getAgreed = (batchId = null) => requestJson(`/review/agreed${batchId ? `?batch_id=${encodeURIComponent(batchId)}` : ''}`);
export const acceptAgreed = (batchId = null) => postJson('/review/accept-agreed', batchId ? { batch_id: batchId } : {});
/** Permanent deletes; the server refuses without confirm. Resolved review entries (the trust evidence) are kept. */
export const clearReviewQueue = (batchId = null, fieldId = null) =>
  postJson('/review/clear', { confirm: true, ...(batchId ? { batch_id: batchId } : {}), ...(fieldId ? { field_id: fieldId } : {}) });
export const clearHistory = () => postJson('/documents/history/clear', { confirm: true });
export const bulkAccept = (entryIds, auditFraction) =>
  requestJson('/review/bulk', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ entry_ids: entryIds, ...(auditFraction ? { audit_fraction: auditFraction } : {}) }),
  });
export const getReviewEvidence = () => requestJson('/review/evidence');
export const listBatches = (limit = 12) => requestJson(`/documents/batch?limit=${limit}`);
