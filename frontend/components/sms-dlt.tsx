'use client';

import { useEffect, useRef, useState } from 'react';
import { useApp } from '@/lib/context';
import { useTabState, setTabState, clearTabState } from '@/lib/tab-state';
import {
  fetchSmsDltSession, saveSmsDltSession, fetchSmsDltOptions, previewSmsDltDrafts,
  submitSmsDltDrafts, previewFile, getSampleCsvUrl, fetchJob, identifyTemplates, parseSmsDltBrief,
  type SmsDltDraft, type SmsDltOptions, type SmsDltSession, type SmsDltSubmission,
  type TemplatePreview, type JobTask, type IdentificationReport, type SmsBriefExtraction, type SmsBriefDecision,
} from '@/lib/api';
import { formatError } from '@/lib/format';
import { prepareSmsBriefDrafts, applySmsBriefDecisions, smsBriefReady, editSmsBriefDraft, prepareSmsDltDrafts, applySmsDltSettings, knownSmsBriefDecision } from '@/lib/sms-brief';
import KarixAuthSync from '@/components/KarixAuthSync';
import { useWhitelistingConnection } from '@/components/connection-workflow';
import { templateOutcome } from '@/lib/template-status';

const inputClass = 'workspace-input';
const buttonClass = 'workspace-button-primary';
const emptyOptions: SmsDltOptions = { categories: [], headers: [], brands: [] };
const typeLabels = { '1': 'Promotional', '2': 'Transactional', '3': 'Service' };


export function SmsDltSessionForm({ account, onDirty }: { account: string; onDirty?: (dirty: boolean) => void }) {
  const [session, setSession] = useState<SmsDltSession | null>(null);
  const [cookie, setCookie] = useState('');
  const [entityId, setEntityId] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);
  const active = useRef(true);
  useEffect(() => {
    active.current = true;
    if (account !== 'tata') { setLoading(false); return; }
    fetchSmsDltSession(account).then((value) => {
      if (!active.current) return;
      setSession(value); setEntityId(value.entity_id || '');
    }).catch((err) => { if (active.current) setError(formatError(err)); })
      .finally(() => { if (active.current) setLoading(false); });
    return () => { active.current = false; };
  }, [account]);
  const dirty = Boolean(cookie || entityId !== (session?.entity_id || ''));
  useEffect(() => {
    onDirty?.(dirty);
    return () => onDirty?.(false);
  }, [dirty, onDirty]);
  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (account !== 'tata' || !cookie.trim() || !entityId.trim() || saving) return;
    setSaving(true); setError(''); setSaved(false);
    try {
      const result = await saveSmsDltSession(account, cookie.trim(), entityId.trim());
      if (!active.current) return;
      setSession(result); setEntityId(result.entity_id || entityId.trim()); setCookie(''); setSaved(true);
    } catch (err) { if (active.current) setError(formatError(err)); }
    finally { if (active.current) setSaving(false); }
  }
  if (account !== 'tata') return <p role="alert" className="text-sm text-amber-900">SMS DLT whitelisting is not integrated for this account. Select Tata Capital (tata) and SMS in Whitelisting for. Tata portal credentials are never used for another account.</p>;
  return <div className="space-y-4">
    <KarixAuthSync account={account} integration="sms" />
    <details className="rounded-xl border border-gray-200 bg-white p-4">
      <summary className="cursor-pointer text-xs font-medium">Manual portal-session override</summary>
      <form onSubmit={save} className="mt-4 space-y-4">
    <h2 className="text-sm font-medium text-gray-900">Tata Capital · VILPOWER DLT portal session</h2>
    <p className="text-xs text-gray-600">Template registration only. This does not send SMS, enable a paid API, or change the portal account.</p>
    <p role="status" className="text-xs font-medium">{loading ? 'Loading saved session…' : session?.configured ? (session.expired || session.validation_state === 'expired' ? 'Saved session expired. Replace it below.' : 'A portal session is saved. It will be checked when used.') : 'No portal session is configured.'}</p>
    <ol className="list-decimal pl-5 text-xs text-gray-600 space-y-1">
      <li>Sign in to the VILPOWER portal as the Tata Capital entity. Verify the entity ID there.</li>
      <li>Open browser DevTools → Network, then open or refresh Content Templates in the portal.</li>
      <li>Select that portal request → Headers → Request Headers → Cookie. Copy the complete Cookie value, not response Set-Cookie headers or a WhatsApp/Karix token.</li>
      <li>Paste it below. Validation reads the portal without registering a template. Sessions expire: repeat these steps and save a fresh cookie when authentication fails.</li>
    </ol>
    <label className="block text-xs font-medium">Tata DLT principal entity ID
      <span className="mt-1 block font-normal text-gray-500">Expected entity: TATA CAPITAL LIMITED · 1101637310000019220. Enter the ID explicitly from the portal.</span>
      <input required autoComplete="off" className={`${inputClass} mt-1`} value={entityId} onChange={(e) => { setEntityId(e.target.value); setSaved(false); }} disabled={loading || saving} />
    </label>
    <label className="block text-xs font-medium">New VILPOWER request Cookie
      <input required type="password" autoComplete="new-password" spellCheck={false} className={`${inputClass} mt-1 font-mono`} value={cookie} onChange={(e) => { setCookie(e.target.value); setSaved(false); }} disabled={saving} />
    </label>
    <p className="text-xs text-gray-500">The cookie is masked, sent only to the server for validation and encrypted storage, and never persisted in browser storage or returned to this form.</p>
    {error && <p role="alert" className="text-xs text-red-700">{error}</p>}
    {saved && <p role="status" className="text-xs text-green-800">Session validated and saved for Tata Capital.</p>}
    <button type="submit" disabled={loading || saving || !cookie.trim() || !entityId.trim()} className={buttonClass}>{saving ? 'Validating…' : 'Validate and save portal session'}</button>
      </form>
    </details>
  </div>;
}

export function smsDltDraft(value: { template_name: string; text: string } & Partial<SmsDltDraft>): SmsDltDraft {
  return { template_type: '', category_id: '', header_id: '', header: '', message_type: '', sample_message: '', ...value };
}

function SmsDltEditor({ draft, onChange, disabled, onReady, settingsOnly = false }: {
  draft: SmsDltDraft; onChange: (draft: SmsDltDraft) => void; disabled: boolean; onReady: (ready: boolean, category?: string) => void; settingsOnly?: boolean;
}) {
  const { connected, reconnect } = useWhitelistingConnection();
  const [options, setOptions] = useState<SmsDltOptions>(emptyOptions);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const loadedOptions = useRef<{ key: string; loaded: boolean }>({ key: '', loaded: false });
  useEffect(() => {
    const key = JSON.stringify([draft.template_type, draft.category_id, draft.service_type, revision]);
    // Ordinary preflight checks must not invalidate successfully loaded routing options.
    if (loadedOptions.current.key === key && loadedOptions.current.loaded) return;
    loadedOptions.current = { key, loaded: false };
    const controller = new AbortController();
    setLoading(true); setError(''); onReady(false);
    if (!connected) { setOptions(emptyOptions); setLoading(false); return () => controller.abort(); }
    if (!draft.template_type) { setOptions(emptyOptions); setLoading(false); return () => controller.abort(); }
    fetchSmsDltOptions('tata', draft, '', controller.signal).then((result) => {
      if (!controller.signal.aborted) { loadedOptions.current = { key, loaded: true }; setOptions(result); setLoading(false); }
    }).catch((err) => { if (!controller.signal.aborted) { setOptions(emptyOptions); setError(formatError(err)); setLoading(false); } });
    return () => controller.abort();
    // Copy edits do not change portal routing options.
  }, [draft.template_type, draft.category_id, draft.service_type, revision, connected]);
  useEffect(() => {
    if (!error) return;
    // A portal session may be renewed in another tab while this draft stays open.
    const retry = () => setRevision((value) => value + 1);
    window.addEventListener('focus', retry);
    return () => window.removeEventListener('focus', retry);
  }, [error]);
  const valid = !loading && !error && options.categories.some((option) => option.id === draft.category_id)
    && options.headers.some((option) => option.id === draft.header_id && option.text === draft.header)
    && (!draft.brand_id || options.brands.some((option) => option.id === draft.brand_id))
    && (draft.template_type !== '3' || !options.service_types?.length || Boolean(draft.service_type && options.service_types.some((option) => option.id === draft.service_type)));
  useEffect(() => { onReady(valid, options.categories.find((option) => option.id === draft.category_id)?.text || ''); }, [valid, onReady, options.categories, draft.category_id]);
  function update(patch: Partial<SmsDltDraft>) { onChange(editSmsBriefDraft(draft, patch)); }
  const providerFields = <div className="grid gap-3 sm:grid-cols-2">
    <label className="text-xs font-medium">Template type<select className={`${inputClass} mt-1`} value={draft.template_type} onChange={(e) => update({ template_type: e.target.value as SmsDltDraft['template_type'], category_id: '', header_id: '', header: '', brand_id: '', service_type: '' })}><option value="">Choose template type</option>{Object.entries(typeLabels).map(([id, text]) => <option key={id} value={id}>{text}</option>)}</select></label>
    {draft.template_type === '3' && Boolean(options.service_types?.length) && <label className="text-xs font-medium">Service type<select className={`${inputClass} mt-1`} value={draft.service_type || ''} onChange={(e) => update({ service_type: e.target.value, category_id: '', header_id: '', header: '', brand_id: '' })}><option value="">Choose service type</option>{options.service_types?.map((option) => <option key={option.id} value={option.id}>{option.text}</option>)}</select></label>}
    <label className="text-xs font-medium">DLT category<select className={`${inputClass} mt-1`} value={draft.category_id} onChange={(e) => update({ category_id: e.target.value, header_id: '', header: '', brand_id: '' })} disabled={loading || Boolean(error) || !draft.template_type || !options.categories.length}><option value="">{!draft.template_type ? 'Choose template type first' : loading ? 'Loading categories…' : error ? 'Categories unavailable' : 'Choose category'}</option>{options.categories.map((option) => <option key={option.id} value={option.id}>{option.text}</option>)}</select></label>
    <label className="text-xs font-medium">Sender header<select className={`${inputClass} mt-1`} value={draft.header_id} onChange={(e) => update({ header_id: e.target.value, header: options.headers.find((option) => option.id === e.target.value)?.text || '' })} disabled={loading || Boolean(error) || !draft.category_id || !options.headers.length}><option value="">{!draft.category_id ? 'Choose category first' : loading ? 'Loading headers…' : error ? 'Headers unavailable' : !options.headers.length ? 'No headers for this selection' : 'Choose header'}</option>{options.headers.map((option) => <option key={option.id} value={option.id}>{option.text}</option>)}</select></label>
    <label className="text-xs font-medium">Brand (optional)<select className={`${inputClass} mt-1`} value={draft.brand_id || ''} onChange={(e) => update({ brand_id: e.target.value })} disabled={loading || Boolean(error)}><option value="">No brand selected</option>{options.brands.map((option) => <option key={option.id} value={option.id}>{option.text}</option>)}</select></label>
    <label className="text-xs font-medium">Message encoding<select className={`${inputClass} mt-1`} value={draft.message_type} onChange={(e) => update({ message_type: e.target.value as SmsDltDraft['message_type'] })}><option value="">{settingsOnly ? 'Automatic for each message' : 'Choose message encoding'}</option><option value="1">ASCII / English</option><option value="2">Unicode (including English with ₹)</option></select></label>
  </div>;
  return <fieldset disabled={disabled} className="rounded-xl border border-gray-200 p-4 space-y-3">
    <legend className="px-1 text-sm font-medium">{settingsOnly ? 'Shared DLT settings' : draft.template_name || 'Unnamed template'}</legend>
    {!settingsOnly && <p className="break-words text-xs text-gray-500">Source: {[draft.source_file, draft.source_ref, draft.language].filter(Boolean).join(' · ') || 'No source reference supplied'}</p>}
    {loading && <p role="status" className="text-sm text-gray-500">Loading Tata portal options. Message copy and source decisions remain editable.</p>}
    {!connected && <p className="text-xs text-amber-900">Edit your messages now. <button type="button" onClick={reconnect} className="underline">Reconnect Tata Capital · SMS here</button> to load DLT options and verify inventory before registration.</p>}
    {error && <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
      <p className="font-medium">Could not load VILPOWER categories and sender headers.</p>
      <p className="mt-1">{error}</p>
      <div className="mt-2 flex flex-wrap gap-3">
        <button type="button" onClick={reconnect} className="underline">Reconnect Tata Capital · SMS here</button>
        <button type="button" className="font-medium underline" onClick={() => setRevision((value) => value + 1)}>Retry options</button>
      </div>
    </div>}
    {!settingsOnly && draft.brief && <div className="space-y-3 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs">
      <p className="font-medium">Client brief provenance · {draft.source_file}</p>
      <p className="break-words">{draft.source_ref}</p>
      {draft.brief.sources.map((source, index) => <div key={index} className="space-y-2 border-t border-amber-200 pt-2">
        <p className="font-medium">{source.sheet}!{source.cell}</p>
        <div className="grid gap-2 sm:grid-cols-3">{(['campaign', 'segment', 'language'] as const).map((field) => <label key={field} className="capitalize">{field}<input className={`${inputClass} mt-1`} value={source[field]} onChange={(event) => update({ brief: { ...draft.brief!, sources: draft.brief!.sources.map((item, idx) => idx === index ? { ...item, [field]: event.target.value } : item) } })} /></label>)}</div>
      </div>)}
      {draft.brief.warnings.map((warning, index) => <p key={index} className="text-amber-900">{warning}</p>)}
      <p className="font-medium">Immutable original client copy</p>
      <pre className="whitespace-pre-wrap break-words font-mono">{draft.brief.original_text}</pre>
      <p>Decide each occurrence independently. Bracketed text may be literal. Samples must be supplied by you; applying decisions changes only these occurrences, never the surrounding copy.</p>
      {draft.brief.variables.map((decision, index) => <div key={index} className="grid gap-2 rounded border border-amber-200 p-2 sm:grid-cols-3">
        <p className="break-words font-mono">Occurrence {index + 1}: {decision.token}</p>
        <label>Interpretation<select className={`${inputClass} mt-1`} value={decision.kind} onChange={(event) => update({ brief: { ...draft.brief!, variables: draft.brief!.variables.map((item, idx) => idx === index ? { ...item, kind: event.target.value as SmsBriefDecision['kind'] } : item) } })}>
          <option value="">Choose literal or variable</option><option value="literal">Keep exact literal text</option><option value="num">num · numeric · max 40</option><option value="alp">alp · mixed text · max 40</option><option value="urg">urg · website URL · max 120</option><option value="uro">uro · app / OTT download URL · max 120</option><option value="cbn">cbn · callback number · 3–14 digits</option><option value="eml">eml · email · max 40</option>
        </select></label>
        {decision.kind && decision.kind !== 'literal' && <label>Explicit sample value<input className={`${inputClass} mt-1`} value={decision.sample} onChange={(event) => update({ brief: { ...draft.brief!, variables: draft.brief!.variables.map((item, idx) => idx === index ? { ...item, sample: event.target.value } : item) } })} /></label>}
      </div>)}
      <button type="button" className={buttonClass} disabled={!applySmsBriefDecisions(draft.brief)} onClick={() => {
        const generated = applySmsBriefDecisions(draft.brief!);
        if (generated && (draft.text === draft.brief!.original_text || window.confirm('Apply decisions from the immutable original? This replaces the current edited body and sample.'))) update(generated);
      }}>Apply occurrence decisions to body and sample</button>
      <p>You may edit the final body and sample below. The original and every matching source remain visible; review again after any edit. Use Unicode encoding for non-ASCII characters, including ₹ and smart punctuation, even in English copy.</p>
    </div>}
    {settingsOnly ? providerFields : <>
    <details className="rounded-lg border border-gray-200 p-3 text-sm">
      <summary className="cursor-pointer font-medium">Template settings · {draft.header || 'Use batch settings above'} · {draft.message_type === '2' ? 'Unicode' : draft.message_type === '1' ? 'ASCII' : 'Encoding not set'}</summary>
      <div className="mt-3 space-y-3">
        <label className="block font-medium">Template name<input className={`${inputClass} mt-1`} value={draft.template_name} onChange={(e) => update({ template_name: e.target.value })} /></label>
        {providerFields}
      </div>
    </details>
    <label className="block text-sm font-medium">Message<textarea rows={4} className={`${inputClass} mt-1 font-mono`} value={draft.text} onChange={(e) => update({ text: e.target.value })} /></label>
    <label className="block text-sm font-medium">Filled sample<textarea rows={3} className={`${inputClass} mt-1 font-mono`} value={draft.sample_message} onChange={(e) => update({ sample_message: e.target.value })} /></label>
    {draft.brief && <label className="flex gap-2 text-xs font-medium"><input type="checkbox" checked={draft.brief.acknowledged} disabled={!applySmsBriefDecisions(draft.brief)} onChange={(event) => onChange({ ...draft, brief: { ...draft.brief!, acknowledged: event.target.checked } })} />I reviewed every source, campaign, language, warning and token decision, and the exact final body and explicit sample. These selected sources are intended for SMS; no month or approval status was inferred.</label>}
    {!loading && !error && !valid && <p className="text-xs text-amber-800">Apply shared DLT settings above, or open Template settings for this message.</p>}
    </>}
  </fieldset>;
}

export function SmsDltReview({ initialDrafts, storageKey, onClose }: {
  initialDrafts: SmsDltDraft[]; storageKey: string; onClose?: () => void;
}) {
  const { account, channel, user, currentUser } = useApp();
  const destination = JSON.stringify([currentUser?.id, currentUser?.tenant_id, account, channel]);
  const { ensureConnected, reconnect } = useWhitelistingConnection();
  const [drafts, setDrafts] = useTabState<SmsDltDraft[]>(`${storageKey}_drafts`, initialDrafts);
  const [batch, setBatch] = useTabState<SmsDltSubmission | null>(`${storageKey}_job`, null);
  const [ready, setReady] = useState<Record<number, boolean>>({});
  const [categoryLabels, setCategoryLabels] = useTabState<Record<number, string>>(`${storageKey}_category_labels`, {});
  const [reviewed, setReviewed] = useTabState<{ signature: string; previews: TemplatePreview[] } | null>(`${storageKey}_reviewed`, null);
  const [preparation, setPreparation] = useTabState<{ signature: string; drafts: SmsDltDraft[] } | null>(`${storageKey}_preparation`, null);
  const [confirmed, setConfirmed] = useTabState(`${storageKey}_confirmed`, false);
  const [submissionUncertain, setSubmissionUncertain] = useTabState(`${storageKey}_submission_uncertain`, false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useTabState(`${storageKey}_error`, '');
  const [checkingInventory, setCheckingInventory] = useState(false);
  const [showReview, setShowReview] = useTabState(`${storageKey}_show_review`, false);
  const [tasks, setTasks] = useState<JobTask[]>([]);
  const [jobStatus, setJobStatus] = useState('');
  const [pollRevision, setPollRevision] = useState(0);
  const [refreshingStatus, setRefreshingStatus] = useState(false);
  const [sharedSettings, setSharedSettings] = useTabState(`${storageKey}_shared_settings`, smsDltDraft({ template_name: 'Batch settings', text: '' }));
  const [sharedSettingsReady, setSharedSettingsReady] = useState(false);
  const [sharedDecisions, setSharedDecisions] = useTabState<Record<string, { kind: SmsBriefDecision['kind']; sample: string }>>(`${storageKey}_shared_decisions`, {});
  const [batchNotice, setBatchNotice] = useTabState(`${storageKey}_batch_notice`, '');
  const uniqueBriefTokens = Array.from(new Set(drafts.flatMap((draft) => draft.brief?.variables.map((v) => v.token) || [])));
  useEffect(() => {
    if (!uniqueBriefTokens.length) return;
    setSharedDecisions((current) => {
      let changed = false;
      const next = { ...current };
      for (const token of uniqueBriefTokens) {
        if (!next[token]) {
          const known = knownSmsBriefDecision(token);
          next[token] = known || { kind: '', sample: '' };
          changed = true;
        }
      }
      return changed ? next : current;
    });
  }, [uniqueBriefTokens.join('\0')]);
  const active = useRef(true);
  const requestVersion = useRef(0);
  const jobRequest = useRef(false);
  const signature = JSON.stringify(drafts);
  const scope = useRef({ account, channel, signature, destination });
  scope.current = { account, channel, signature, destination };
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);
  const previousDestination = useRef(destination);
  useEffect(() => {
    if (previousDestination.current === destination) return;
    previousDestination.current = destination;
    requestVersion.current++; setBusy(false); setCheckingInventory(false); setReviewed(null); setShowReview(false);
  }, [destination]);
  const destinationValid = account === 'tata' && channel === 'sms';
  const reviewedCurrent = reviewed?.signature === signature;
  const hasErrors = reviewedCurrent && reviewed?.previews.some((preview) => preview.compliance_warnings?.some((warning) => warning.severity === 'error'));
  const inventoryUnavailable = !reviewedCurrent || reviewed?.previews.some((preview) => preview.inventory_status !== 'verified');
  const submissionUnavailable = checkingInventory || inventoryUnavailable || reviewed?.previews.some((preview) => preview.submission_ready === false);
  const fieldsValid = drafts.length > 0 && drafts.length <= 500 && drafts.every((draft, index) => ready[index]
    && draft.template_type && draft.message_type && draft.template_name.trim() && draft.text.trim()
    && (!draft.text.includes('{#') || draft.sample_message.trim()) && smsBriefReady(draft));
  const previousSignature = useRef(signature);
  useEffect(() => {
    if (previousSignature.current === signature) return;
    previousSignature.current = signature;
    setConfirmed(false);
    requestVersion.current++;
    setCheckingInventory(false);
  }, [signature]);
  useEffect(() => {
    if (!batch?.job_id || !destinationValid || previousDestination.current !== destination) return;
    let cancelled = false;
    let timer: NodeJS.Timeout | undefined;
    let needsRefresh = true;
    const requestedAccount = account;
    const requestedChannel = channel;
    const current = () => !cancelled && active.current
      && scope.current.account === requestedAccount && scope.current.channel === requestedChannel && scope.current.destination === destination;
    async function poll() {
      clearTimeout(timer);
      if (!current() || document.visibilityState !== 'visible' || !needsRefresh) return;
      if (jobRequest.current) { timer = setTimeout(poll, 250); return; }
      jobRequest.current = true;
      setRefreshingStatus(true);
      try {
        const snapshot = await fetchJob(batch!.job_id!);
        if (!current()) return;
        setTasks(snapshot.tasks); setJobStatus(snapshot.job.status);
        if (snapshot.job.error_message) setError(snapshot.job.error_message);
        const terminal = ['COMPLETED', 'PARTIALLY_COMPLETED', 'FAILED'].includes(snapshot.job.status);
        needsRefresh = !terminal || snapshot.tasks.some((task) => !templateOutcome(task).unknown
          && ['SUBMITTED', 'DUPLICATE'].includes(task.status)
          && !['approved', 'rejected', 'blocked_aspect_ratio'].includes(task.approval_status));
        if (needsRefresh && document.visibilityState === 'visible') timer = setTimeout(poll, terminal ? 10000 : 2500);
      } catch (err) { if (current()) setError(`Job status unavailable: ${formatError(err)}. The batch is unchanged; do not resubmit it. Open History or retry status.`); }
      finally { jobRequest.current = false; if (current()) setRefreshingStatus(false); }
    }
    const visibilityChanged = () => { clearTimeout(timer); if (document.visibilityState === 'visible') void poll(); };
    void poll();
    document.addEventListener('visibilitychange', visibilityChanged);
    return () => { cancelled = true; clearTimeout(timer); document.removeEventListener('visibilitychange', visibilityChanged); };
  }, [batch?.job_id, destinationValid, destination, pollRevision]);
  async function review() {
    if (!destinationValid || !fieldsValid || busy || checkingInventory || batch) return;
    const requested = signature;
    const requestedDrafts = drafts;
    const version = ++requestVersion.current;
    const current = () => active.current && version === requestVersion.current
      && scope.current.destination === destination && scope.current.account === 'tata' && scope.current.channel === 'sms' && scope.current.signature === requested;
    setCheckingInventory(true); setError(''); setShowReview(true);
    if (!reviewedCurrent) setConfirmed(false);
    setReviewed((previous) => ({
      ...previous, signature: requested,
      previews: (previous?.signature === requested ? previous.previews : requestedDrafts.map((draft) => ({ template_name: draft.template_name })))
        .map((preview) => ({ ...preview, inventory_status: 'unverified' as const, submission_ready: false })),
    }));
    try {
      if (!await ensureConnected()) {
        if (current()) setError('The Tata Capital · SMS session is not connected. Reconnect here, then retry inventory; your drafts and source decisions are retained.');
        return;
      }
      if (!current()) return;
      const previews = await previewSmsDltDrafts(account, requestedDrafts);
      if (!current()) return;
      if (previews.length !== requestedDrafts.length || previews.some((preview, index) =>
        preview.template_name !== requestedDrafts[index].template_name
        || (preview.sms_dlt && (preview.sms_dlt.text !== requestedDrafts[index].text
          || preview.sms_dlt.source_ref !== requestedDrafts[index].source_ref)))) {
        throw new Error('Inventory returned different drafts. Your edited messages are retained. Retry inventory for the current drafts.');
      }
      setReviewed((previous) => previous?.signature === requested ? { ...previous, previews } : previous);
      if (previews.some((preview) => preview.inventory_status !== 'verified')) setError(
        previews.find((preview) => preview.inventory_error)?.inventory_error || 'VILPOWER inventory is unavailable. Existing templates are unknown, not missing. Retry inventory; reconnect only if the session has expired.');
    } catch (err) { if (current()) setError(formatError(err)); }
    finally { if (current()) setCheckingInventory(false); }
  }
  async function submit() {
    if (!destinationValid || !fieldsValid || !reviewedCurrent || !confirmed || hasErrors || submissionUnavailable || busy || batch || submissionUncertain) return;
    const requested = signature;
    const version = ++requestVersion.current;
    setBusy(true); setError('');
    try {
      if (!await ensureConnected()) return;
      if (!active.current || version !== requestVersion.current || scope.current.destination !== destination || scope.current.account !== 'tata' || scope.current.channel !== 'sms' || scope.current.signature !== requested) return;
      setSubmissionUncertain(true);
      const result = await submitSmsDltDrafts(account, drafts, user);
      if (!active.current || version !== requestVersion.current || scope.current.destination !== destination || scope.current.account !== 'tata' || scope.current.channel !== 'sms' || scope.current.signature !== requested) return;
      setBatch(result); setJobStatus(result.status); setSubmissionUncertain(false);
    } catch (err) { if (active.current && version === requestVersion.current) { setError(`${formatError(err)} Drafts are retained. If the request timed out, check History before retrying: the queue may already contain this batch.`); setConfirmed(false); } }
    finally { if (active.current && version === requestVersion.current) setBusy(false); }
  }
  if (!destinationValid) return <p role="alert" className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs text-amber-900">SMS DLT whitelisting requires the explicit Tata Capital (tata) · SMS destination. Select it in Whitelisting for. Other accounts are not integrated and cannot use Tata credentials.</p>;
  return <section className="space-y-4 rounded-xl border border-gray-200 bg-white p-5">
    <div className="workspace-toolbar justify-between"><h2 className="text-lg font-medium">SMS whitelisting</h2><a href="/" className="text-sm font-medium text-brand-700 underline">History &amp; approval status</a></div>
    <p className="workspace-description">Tata Capital · VILPOWER. Apply DLT settings once, review each message, then confirm. This registers templates; it never sends SMS.</p>
    {!batch && <details className="rounded-lg border border-gray-200 p-3 text-xs">
      <summary className="cursor-pointer font-medium">VILPOWER variable types and limits</summary>
      <div className="mt-3 overflow-x-auto"><table className="w-full text-left">
        <caption className="mb-2 text-left text-gray-600">Limits apply to each filled variable value, not the full SMS. Surrounding message copy must stay identical in the sample.</caption>
        <thead><tr><th scope="col" className="p-2">Variable tag</th><th scope="col" className="p-2">Purpose / usage</th><th scope="col" className="p-2">Length</th></tr></thead>
        <tbody>{[
          ['{#num#}', 'Strictly numeric: OTPs, amounts and counts; no special characters.', '1–40 digits'],
          ['{#alp#}', 'Mixed text: reference IDs, ticket / booking numbers and addresses. www, http and https are restricted.', '1–40 characters'],
          ['{#urg#}', 'Website URLs, such as tracking links or portals.', '1–120 characters'],
          ['{#uro#}', 'OTT or mobile application download links.', '1–120 characters'],
          ['{#cbn#}', 'Callback or support contact numbers.', '3–14 digits'],
          ['{#eml#}', 'Email addresses mentioned in the SMS.', '1–40 characters'],
        ].map(([tag, purpose, length]) => <tr key={tag} className="border-t border-gray-100"><th scope="row" className="p-2 font-mono">{tag}</th><td className="p-2">{purpose}</td><td className="whitespace-nowrap p-2">{length}</td></tr>)}</tbody>
      </table></div>
    </details>}
      {!batch && <div className="space-y-3 rounded-lg border border-gray-200 bg-gray-50 p-3 text-xs">
        <p className="font-medium">Need to prepare imported messages?</p>
        <p>Preview fixes for known name/link placeholders, pre-approved phrases (any case, with or without a dash) as alphanumeric variables, filled samples, encoding and duplicate names. Exact surrounding copy stays unchanged; nothing is applied or submitted automatically.</p>
        <button type="button" disabled={busy} className={buttonClass} onClick={() => setPreparation({ signature, drafts: prepareSmsDltDrafts(drafts) })}>Prepare messages for review</button>
        {preparation?.signature === signature && <>
          {preparation.drafts.every((draft, index) => draft === drafts[index]) ? <p role="status">No preparation changes needed. Validate the drafts below.</p> : <>
            {preparation.drafts.map((draft, index) => draft === drafts[index] ? null : <div key={index} className="space-y-2 rounded border border-gray-200 bg-white p-3">
              <p className="font-medium">Row {index + 1} · {draft.template_name}</p>
              {(['template_name', 'text', 'sample_message', 'message_type'] as const).map((field) => draft[field] === drafts[index][field] ? null : <div key={field}>
                <p className="font-medium">{field === 'message_type' ? 'Encoding (1 = ASCII, 2 = Unicode)' : field.replaceAll('_', ' ')}</p>
                <pre className="whitespace-pre-wrap break-words text-gray-500">Before: {drafts[index][field] || '(empty)'}</pre>
                <pre className="whitespace-pre-wrap break-words">After: {draft[field]}</pre>
              </div>)}
            </div>)}
            <p>Generated names and sample values are suggestions, not customer data or approved URLs. Applying does not submit anything; edit the results if needed, then validate and confirm every exact body and sample.</p>
            <button type="button" disabled={busy} className={buttonClass} onClick={() => { setDrafts(preparation.drafts); setPreparation(null); setReviewed(null); setConfirmed(false); }}>Apply suggested changes</button>
          </>}
        </>}
      </div>}
    {!batch && <>
      <details className="space-y-3 rounded-xl border border-gray-200 p-4" open>
        <summary className="cursor-pointer text-sm font-medium">1. DLT settings for all messages</summary>
        <p className="text-sm text-gray-600">Choose these once for this batch. Applying fills shared DLT routing, known placeholders and sample decisions across all messages without needing card-by-card clicks.</p>
        <SmsDltEditor settingsOnly draft={sharedSettings} disabled={busy} onChange={setSharedSettings} onReady={(value) => setSharedSettingsReady(value)} />
        {uniqueBriefTokens.length > 0 && <div className="space-y-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs">
          <p className="font-medium">Shared placeholder decisions for all {drafts.length} messages</p>
          <p>Known name/link tokens are pre-filled; decide any remaining placeholders once here before clicking Apply.</p>
          {uniqueBriefTokens.map((token) => {
            const choice = sharedDecisions[token] || knownSmsBriefDecision(token) || { kind: '', sample: '' };
            return <div key={token} className="grid gap-2 rounded border border-amber-200 bg-white p-2 sm:grid-cols-3">
              <p className="break-words font-mono self-center">{token}</p>
              <label>Interpretation<select className={`${inputClass} mt-1`} value={choice.kind} onChange={(e) => setSharedDecisions((prev) => ({ ...prev, [token]: { kind: e.target.value as SmsBriefDecision['kind'], sample: prev[token]?.sample ?? choice.sample } }))}>
                <option value="">Choose literal or variable</option><option value="literal">Keep exact literal text</option><option value="num">num · numeric · max 40</option><option value="alp">alp · mixed text · max 40</option><option value="urg">urg · website URL · max 120</option><option value="uro">uro · app / OTT download URL · max 120</option><option value="cbn">cbn · callback number · 3–14 digits</option><option value="eml">eml · email · max 40</option>
              </select></label>
              {choice.kind && choice.kind !== 'literal' && <label>Explicit sample value<input className={`${inputClass} mt-1`} value={choice.sample} onChange={(e) => setSharedDecisions((prev) => ({ ...prev, [token]: { kind: prev[token]?.kind || choice.kind, sample: e.target.value } }))} /></label>}
            </div>;
          })}
        </div>}
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" className={buttonClass} disabled={busy || !sharedSettingsReady} onClick={() => {
            const updated = applySmsDltSettings(drafts, sharedSettings, sharedDecisions);
            setDrafts(updated);
            setReviewed(null); setConfirmed(false);
            const unresolved = updated.filter((item) => !smsBriefReady(item)).length;
            setBatchNotice(unresolved
              ? `Applied DLT settings to ${updated.length} messages. Fill the remaining undecided placeholder(s) above or in the ${unresolved} highlighted message(s).`
              : `Applied DLT settings, placeholders, and samples to all ${updated.length} messages. Ready for Review & whitelist.`);
          }}>Apply settings to all {drafts.length} messages</button>
          {batchNotice && <p role="status" className="text-xs font-medium text-blue-900">{batchNotice}</p>}
        </div>
      </details>
      <h3 className="text-sm font-medium">2. Review messages ({drafts.length})</h3>
    </>}
    {!batch && drafts.map((draft, index) => <SmsDltEditor key={index} draft={draft} disabled={busy} onReady={(value, category = '') => {
      setReady((prev) => prev[index] === value ? prev : { ...prev, [index]: value });
      setCategoryLabels((prev) => prev[index] === category ? prev : { ...prev, [index]: category });
    }} onChange={(value) => { setReviewed(null); setDrafts((prev) => prev.map((item, idx) => idx === index ? value : item)); }} />)}
    {error && <div role="alert" className="rounded-lg bg-red-50 p-3 text-xs text-red-800"><p>{error}</p><p className="mt-1">For portal authentication errors, <button type="button" onClick={reconnect} className="underline">reconnect Tata Capital · SMS here</button>. Check <a href="/" className="underline">History</a> before retrying a submission.</p></div>}
    {!batch && submissionUncertain && <div role="alert" className="space-y-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
      <p>A submission was started, but its response is not confirmed. Check History: this batch may already be queued. Reconnecting never submits it again.</p>
      <a href="/" className="underline">Check History</a>
      <button type="button" disabled={busy} className="ml-3 underline" onClick={() => { if (window.confirm('Have you checked History and confirmed that this batch was not queued?')) { setSubmissionUncertain(false); setConfirmed(false); } }}>I checked: this batch was not queued</button>
    </div>}
    {!batch && <>
      <div className="sticky bottom-4 z-10 flex flex-wrap items-center gap-3 rounded-xl border border-gray-200 bg-white p-3 sm:pr-44 shadow-sm">
        <button type="button" disabled={busy || checkingInventory || !fieldsValid} onClick={review} className={buttonClass}>{checkingInventory ? 'Checking inventory…' : busy ? 'Submitting…' : `Review & whitelist (${drafts.length})`}</button>
        {!fieldsValid && <p className="text-xs text-gray-600">Complete DLT settings, message samples and any source decisions to continue.</p>}
        {onClose && <button type="button" disabled={busy} onClick={onClose} className="text-xs font-medium text-gray-600 underline">Back to source</button>}
      </div>
      {showReview && reviewedCurrent && <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true" aria-labelledby="sms-confirmation-title">
        <div className="max-h-[85vh] w-full max-w-3xl overflow-y-auto rounded-xl bg-white p-5 space-y-4">
        <h3 id="sms-confirmation-title" className="font-medium">3. Confirm SMS whitelisting</h3>
        <p className="text-xs font-medium">Destination: Tata Capital · SMS · VILPOWER</p>
        {(checkingInventory || inventoryUnavailable) && <div role={checkingInventory ? 'status' : 'alert'} className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
          <p>{checkingInventory ? 'Checking live inventory in the background. Return to editing at any time; registration waits for verification of these exact drafts.' : 'VILPOWER inventory is not verified. Your drafts are retained, but registration is blocked; existing templates are unknown, not missing.'}</p>
          <p>{error || reviewed.previews.find((preview) => preview.inventory_error)?.inventory_error}</p>
          <button type="button" disabled={checkingInventory} onClick={review} className="underline disabled:opacity-50">Retry inventory check</button>
          <button type="button" onClick={reconnect} className="ml-3 underline">Reconnect Tata Capital · SMS here</button>
        </div>}
        {drafts.map((draft, index) => <div key={index} className="space-y-2 rounded-lg border border-gray-200 bg-white p-3 text-xs">
          <p className="font-medium">{draft.template_name} · {draft.template_type ? typeLabels[draft.template_type] : ''}</p>
          <p>Header: {draft.header} · Category: {categoryLabels[index]} · Encoding: {draft.message_type === '1' ? 'ASCII' : 'Unicode'}</p>
          <p className="break-words text-gray-500">{[draft.source_file, draft.source_ref, draft.language].filter(Boolean).join(' · ')}</p>
          <details className="text-gray-500"><summary className="cursor-pointer">Provider IDs</summary><p className="mt-1 break-all">Header ID: {draft.header_id} · Category ID: {draft.category_id}{draft.service_type ? ` · Service type: ${draft.service_type}` : ''}{draft.brand_id ? ` · Brand ID: ${draft.brand_id}` : ''}</p></details>
          {draft.brief && <div className="space-y-1"><p className="font-medium">Sources: {draft.source_file} · {draft.source_ref}</p>{draft.brief.sources.map((source, idx) => <p key={idx}>{source.sheet}!{source.cell} · Campaign: {source.campaign || 'Not specified'} · Segment: {source.segment || 'Not specified'} · Language: {source.language || 'Not specified'}</p>)}{draft.brief.warnings.map((warning, idx) => <p key={idx} className="text-amber-800">{warning}</p>)}</div>}
          <p className="font-medium">Exact body</p><pre className="whitespace-pre-wrap break-words font-mono">{draft.text}</pre>
          <p className="font-medium">Sample message</p><pre className="whitespace-pre-wrap break-words font-mono">{draft.sample_message || '(No variables; no sample supplied)'}</pre>
          {reviewed.previews[index]?.already_exists_on_waba && <p className="text-amber-800">Already registered; duplicate skipping is enabled.</p>}
          {reviewed.previews[index]?.compliance_warnings?.map((warning, idx) => <p key={idx} role={warning.severity === 'error' ? 'alert' : undefined} className={warning.severity === 'error' ? 'text-red-700' : 'text-amber-800'}>{warning.severity}: {warning.issue}</p>)}
        </div>)}
        <label className="flex gap-2 text-xs font-medium"><input type="checkbox" checked={confirmed} disabled={busy || hasErrors || submissionUnavailable} onChange={(e) => setConfirmed(e.target.checked)} />I reviewed the destination, DLT settings, and every message and filled sample. Register these templates; do not send SMS.</label>
        {submissionUncertain && <p role="alert" className="text-amber-900">The last submission response is unconfirmed. Go back to editing and check History before retrying.</p>}
        <div className="flex flex-wrap gap-3">
          <button type="button" disabled={busy} onClick={() => setShowReview(false)} className="rounded-lg border border-gray-300 px-4 py-2 text-xs font-medium">Back to editing</button>
          <button type="button" className={buttonClass} disabled={busy || submissionUncertain || hasErrors || submissionUnavailable || !confirmed || !fieldsValid} onClick={submit}>Confirm &amp; whitelist</button>
        </div>
      </div></div>}
    </>}
    {batch && <div className="space-y-3 text-xs">
      <p role="status" className="font-medium">Tata Capital · VILPOWER · Queue: {jobStatus || batch.status}{tasks.some((task) => templateOutcome(task).unknown) ? ' · Outcome unknown' : ''}{batch.job_id ? ` · Job ${batch.job_id}` : ''}</p>
      <p>Registration and DLT approval are separate. Unknown is not rejection. Stored approval updates refresh automatically while this page is visible, without registering again. Unresolved registrations must not be resubmitted. <button type="button" onClick={reconnect} className="underline text-brand-700">Reconnect Tata Capital · SMS here</button> for an expired portal session.</p>
      <button type="button" disabled={refreshingStatus} className="underline text-brand-700 disabled:opacity-50" onClick={() => { setError(''); setPollRevision((value) => value + 1); }}>{refreshingStatus ? 'Reading stored status…' : 'Refresh job status'}</button>
      <div className="overflow-x-auto"><table className="w-full text-left">
        <thead><tr><th className="p-2">Template</th><th className="p-2">Registration / queue</th><th className="p-2">DLT approval</th><th className="p-2">DLT template ID</th><th className="p-2">Error / reason</th></tr></thead>
        <tbody>{tasks.length ? tasks.map((task) => <tr key={task.id} className="border-t border-gray-100">
          <td className="p-2">{task.template_name}</td>
          <td className="p-2">{templateOutcome({ ...task, approval_status: undefined }).label}</td>
          <td className="p-2">{templateOutcome(task).label}</td>
          <td className="p-2 font-mono">{task.provider_ref_id || '—'}</td>
          <td className={`p-2 ${templateOutcome(task).unknown ? 'text-amber-800' : task.error ? 'text-red-700' : 'text-gray-600'}`}>{task.error || task.approval_reason || '—'}</td>
        </tr>) : batch.results.map((result, index) => <tr key={result.task_id || index} className="border-t border-gray-100">
          <td className="p-2">{result.template_name}</td>
          <td className="p-2">{templateOutcome({ ...result, approval_status: undefined }).label}</td>
          <td className="p-2">{templateOutcome(result).label}</td>
          <td className="p-2 font-mono">{result.provider_ref_id || '—'}</td>
          <td className={`p-2 ${templateOutcome(result).unknown ? 'text-amber-800' : result.error ? 'text-red-700' : 'text-gray-600'}`}>{result.error || result.approval_reason || '—'}</td>
        </tr>)}</tbody>
      </table></div>
      {onClose && <button type="button" className="underline" onClick={onClose}>Return to source drafts</button>}
    </div>}
  </section>;
}

export function SmsDltUpload() {
  const { account, channel, currentUser } = useApp();
  const destination = JSON.stringify([currentUser?.id, currentUser?.tenant_id, account, channel]);
  const { reconnect } = useWhitelistingConnection();
  const [drafts, setDrafts] = useTabState<SmsDltDraft[] | null>('submit_sms_dlt_source', null);
  const [filename, setFilename] = useTabState('submit_sms_dlt_filename', '');
  const [error, setError] = useState('');
  const [retainedFile, setRetainedFile] = useState<{ file: File; kind: 'brief' | 'drafts' } | null>(null);
  const [inventoryNotice, setInventoryNotice] = useTabState('submit_sms_dlt_inventory_notice', '');
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useTabState('submit_sms_dlt_revision', 0);
  const [identification, setIdentification] = useTabState<IdentificationReport | null>('submit_sms_dlt_identification', null);
  const [brief, setBrief] = useTabState<SmsBriefExtraction | null>('submit_sms_dlt_brief', null);
  const [selectedSources, setSelectedSources] = useTabState<string[]>('submit_sms_dlt_brief_selected', []);
  const [sheetFilter, setSheetFilter] = useTabState('submit_sms_dlt_brief_sheet', '');
  const [scopeFilter, setScopeFilter] = useTabState('submit_sms_dlt_brief_scope', '');
  const [campaignFilter, setCampaignFilter] = useTabState('submit_sms_dlt_brief_campaign', '');
  const scope = useRef({ account, channel, destination });
  scope.current = { account, channel, destination };
  const requestVersion = useRef(0);
  useEffect(() => () => { requestVersion.current++; }, []);
  useEffect(() => { requestVersion.current++; setBusy(false); setError(''); setRetainedFile(null); }, [destination]);
  async function uploadBrief(file: File) {
    if (account !== 'tata' || channel !== 'sms' || busy || drafts) return;
    const version = ++requestVersion.current;
    setBusy(true); setError('');
    setRetainedFile({ file, kind: 'brief' });
    try {
      if (!/\.(csv|xlsx|xls)$/i.test(file.name)) throw new Error('Choose a native .csv, .xlsx or .xls client brief.');
      if (file.size > 20 * 1024 * 1024) throw new Error('Client workbooks must be no larger than 20 MiB.');
      const result = await parseSmsDltBrief(file, account);
      if (version !== requestVersion.current || scope.current.destination !== destination || scope.current.account !== 'tata' || scope.current.channel !== 'sms') return;
      setBrief(result); setSelectedSources([]); setSheetFilter(''); setScopeFilter(''); setCampaignFilter('');
    } catch (err) { if (version === requestVersion.current) setError(formatError(err)); }
    finally { if (version === requestVersion.current) setBusy(false); }
  }
  async function upload(file: File) {
    if (account !== 'tata' || channel !== 'sms' || busy || drafts) return;
    const version = ++requestVersion.current;
    setBusy(true); setError('');
    setRetainedFile({ file, kind: 'drafts' });
    try {
      const previews = await previewFile(file, account, 'sms', { verifyInventory: false });
      if (version !== requestVersion.current || scope.current.destination !== destination || scope.current.account !== 'tata' || scope.current.channel !== 'sms') return;
      if (!previews.length || previews.some((preview) => !preview.sms_dlt)) throw new Error('The file did not return DLT drafts. Use the SMS DLT sample columns; no recipient phone numbers are needed.');
      setInventoryNotice('Live inventory has not been checked. Edit and prepare these drafts now; Review & whitelist checks the current messages before registration.');
      setDrafts(previews.map((preview) => smsDltDraft(preview.sms_dlt!))); setFilename(file.name); setRevision((value) => value + 1);
      setTabState('submit_state', { step: 'previewed', previews });
    } catch (err) { if (version === requestVersion.current) setError(formatError(err)); }
    finally { if (version === requestVersion.current) setBusy(false); }
  }
  async function identify(file: File) {
    if (account !== 'tata' || channel !== 'sms' || busy) return;
    const version = ++requestVersion.current;
    setBusy(true); setError('');
    try {
      const result = await identifyTemplates(file, account, 'sms');
      if (version !== requestVersion.current || scope.current.destination !== destination || scope.current.account !== 'tata' || scope.current.channel !== 'sms') return;
      setIdentification(result);
    } catch (err) { if (version === requestVersion.current) setError(formatError(err)); }
    finally { if (version === requestVersion.current) setBusy(false); }
  }
  if (account !== 'tata' || channel !== 'sms') return <div className="rounded-xl border border-amber-200 bg-amber-50 p-5 text-sm text-amber-900">SMS DLT whitelisting is available only for Tata Capital (tata) · SMS. Select it in Whitelisting for. Other accounts are not integrated; Tata credentials cannot be reused.</div>;
  return <div className="workspace-page min-w-0 space-y-6">
    <header className="workspace-toolbar items-start justify-between border-b border-gray-200 pb-6"><div><p className="workspace-eyebrow mb-2">Template library · SMS</p><h1 className="workspace-heading">SMS DLT whitelisting</h1><p className="workspace-description">Tata Capital · VILPOWER. Register exact templates, not messages to recipients.</p></div><a href={getSampleCsvUrl('sms')} download className="workspace-button">Download sample CSV</a></header>
    <details className="workspace-guide"><summary className="cursor-pointer font-medium text-gray-800">Start with your connection and source file</summary><p className="mt-3">Upload CSV or Excel to read drafts. Template Name / SMS columns and regional language matrices are supported. <button type="button" onClick={reconnect} className="text-brand-700 underline">Reconnect Tata Capital · SMS here</button> to verify duplicates and register without leaving your drafts. Choose missing DLT fields during review. No phone numbers, automatic grammar corrections or silent placeholder substitutions.</p></details>
    {!drafts && <label className="block rounded-xl border-2 border-dashed border-gray-300 bg-white p-6 sm:p-8 text-sm font-medium">Upload DLT CSV / Excel<input type="file" accept=".csv,.xlsx,.xls" disabled={busy} className="mt-3 block max-w-full text-sm" onChange={(e) => { const file = e.target.files?.[0]; if (file) void upload(file); e.target.value = ''; }} /></label>}
    {!drafts && <section className="space-y-4 rounded-xl border border-gray-200 bg-white p-5">
      <h2 className="text-sm font-medium">Import native client brief · choose SMS source candidates</h2>
      <p className="text-xs text-gray-600">Upload the original CSV or multi-sheet .xlsx / .xls workbook without reshaping it. Extraction is offline: no portal session, registration or SMS sending. Historical and matching sources stay visible; nothing is selected automatically, and neither current month nor approval is inferred.</p>
      <label className="block text-xs font-medium">Upload client brief workbook<input type="file" accept=".csv,.xlsx,.xls" disabled={busy} className="mt-2 block" onChange={(event) => { const file = event.target.files?.[0]; if (file) void uploadBrief(file); event.target.value = ''; }} /></label>
      {brief && <>
        <p className="text-xs font-medium">Workbook: {brief.filename} · {brief.candidates.length} candidates · {selectedSources.length} selected (maximum 500)</p>
        {brief.warnings.map((warning, index) => <p key={index} role="status" className="text-xs text-amber-900">{warning}</p>)}
        <p className="text-xs text-gray-600">{brief.sheets.map((sheet) => `${sheet.name}: ${sheet.candidate_count}`).join(' · ')}</p>
        <div className="grid gap-3 sm:grid-cols-3">
          <label className="text-xs">Sheet<select className={`${inputClass} mt-1`} disabled={busy} value={sheetFilter} onChange={(event) => setSheetFilter(event.target.value)}><option value="">All sheets</option>{brief.sheets.map((sheet) => <option key={sheet.name} value={sheet.name}>{sheet.name} ({sheet.candidate_count})</option>)}</select></label>
          <label className="text-xs">Campaign scope<select className={`${inputClass} mt-1`} disabled={busy} value={scopeFilter} onChange={(event) => setScopeFilter(event.target.value)}><option value="">All scopes</option>{[...new Set(brief.candidates.map((candidate) => candidate.scope).filter(Boolean))].map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
          <label className="text-xs">Campaign<select className={`${inputClass} mt-1`} disabled={busy} value={campaignFilter} onChange={(event) => setCampaignFilter(event.target.value)}><option value="">All campaigns</option>{[...new Set(brief.candidates.map((candidate) => candidate.campaign).filter(Boolean))].map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
        </div>
        {(sheetFilter || scopeFilter || campaignFilter) && <div className="workspace-toolbar" aria-label="Active source filters">
          {sheetFilter && <button type="button" disabled={busy} className="workspace-filter-chip" onClick={() => setSheetFilter('')}>Sheet: {sheetFilter} ×</button>}
          {scopeFilter && <button type="button" disabled={busy} className="workspace-filter-chip" onClick={() => setScopeFilter('')}>Scope: {scopeFilter} ×</button>}
          {campaignFilter && <button type="button" disabled={busy} className="workspace-filter-chip" onClick={() => setCampaignFilter('')}>Campaign: {campaignFilter} ×</button>}
          <button type="button" disabled={busy} className="workspace-button" onClick={() => { setSheetFilter(''); setScopeFilter(''); setCampaignFilter(''); }}>Reset filters</button>
        </div>}
        <p className="text-xs text-gray-600">Filters do not change selections. Only explicitly selected, exact-body duplicates with compatible type hints are grouped; all selected references and warnings are retained.</p>
        <button type="button" className="text-xs underline" disabled={busy || !selectedSources.length} onClick={() => setSelectedSources([])}>Clear all source selections</button>
        <div className="max-h-[36rem] space-y-3 overflow-y-auto">
          {brief.candidates.filter((candidate) => (!sheetFilter || candidate.sheet === sheetFilter) && (!scopeFilter || candidate.scope === scopeFilter) && (!campaignFilter || candidate.campaign === campaignFilter)).map((candidate) => <label key={candidate.id} className="flex gap-3 rounded-lg border border-gray-200 p-3 text-xs">
            <input type="checkbox" className="mt-1" checked={selectedSources.includes(candidate.id)} disabled={busy || (selectedSources.length >= 500 && !selectedSources.includes(candidate.id))} onChange={(event) => {
              const checked = event.target.checked;
              setSelectedSources((previous) => checked ? (previous.includes(candidate.id) || previous.length >= 500 ? previous : [...previous, candidate.id]) : previous.filter((id) => id !== candidate.id));
            }} />
            <div className="min-w-0 space-y-2"><p className="font-medium">{candidate.sheet}!{candidate.cell} · {candidate.source_kind || 'SMS candidate'}</p>
              <p>Scope: {candidate.scope || 'Not specified'} · Campaign: {candidate.campaign || 'Not specified'} · Segment: {candidate.segment || 'Not specified'} · Language: {candidate.language || 'Not specified'}</p>
              <p>Source template type hint: {candidate.suggested_template_type ? typeLabels[candidate.suggested_template_type] : 'None; choose explicitly during review'}</p>
              <pre className="whitespace-pre-wrap break-words font-mono">{candidate.text}</pre>
              {candidate.warnings.map((warning, index) => <p key={index} className="text-amber-900">{warning}</p>)}
            </div>
          </label>)}
        </div>
        <button type="button" className={buttonClass} disabled={busy || !selectedSources.length || selectedSources.length > 500} onClick={() => {
          if (account !== 'tata' || channel !== 'sms') return;
          try {
            const prepared = prepareSmsBriefDrafts(brief.candidates, selectedSources, brief.filename);
            requestVersion.current++;
            setDrafts(prepared); setFilename(brief.filename); setRevision((value) => value + 1); setError('');
            setTabState('submit_state', { step: 'previewed', previews: [] });
          } catch (err) { setError(formatError(err)); }
        }}>Prepare DLT review from {selectedSources.length} selected source candidates</button>
      </>}
    </section>}
    {busy && <p role="status" className="text-xs">Reading DLT templates…</p>}
    {error && <div role="alert" className="space-y-2 text-xs text-red-700"><p>{error}</p>{!drafts && retainedFile && <button type="button" disabled={busy} className="underline" onClick={() => void (retainedFile.kind === 'brief' ? uploadBrief(retainedFile.file) : upload(retainedFile.file))}>Retry retained DLT file</button>}<button type="button" onClick={reconnect} className="ml-3 underline">Reconnect Tata Capital · SMS here</button></div>}
    {drafts && inventoryNotice && <p role="status" className="rounded-lg border border-gray-200 bg-gray-50 p-3 text-xs text-gray-600">{inventoryNotice}</p>}
    {drafts && <><p className="text-xs font-medium">Source file: {filename}</p><SmsDltReview key={revision} initialDrafts={drafts} storageKey={`submit_sms_dlt_${revision}`} onClose={() => { if (!window.confirm('Clear this review? Any queued batch remains available in History.')) return; clearTabState(`submit_sms_dlt_${revision}`); setDrafts(null); setInventoryNotice(''); setTabState('submit_state', { step: 'idle' }); }} /></>}
    <details className="rounded-xl border border-gray-200 bg-white p-4 text-xs">
      <summary className="cursor-pointer font-medium">Identify templates against Tata VILPOWER inventory</summary>
      <p className="mt-3 text-gray-600">Read-only comparison of exact SMS text and typed variables. This does not register or send messages.</p>
      <label className="mt-3 block font-medium">Upload DLT CSV / Excel to compare<input type="file" accept=".csv,.xlsx,.xls" disabled={busy} className="mt-2 block" onChange={(event) => { const file = event.target.files?.[0]; if (file) void identify(file); event.target.value = ''; }} /></label>
      {identification && <div className="mt-4 space-y-3">
        <p>{identification.summary_notes}</p>
        <p>{identification.whitelisted_count} approved / whitelisted · {identification.pending_count} pending · {identification.rejected_count} rejected · {identification.missing_count} missing · {identification.drift_count} different</p>
        <button type="button" className={buttonClass} disabled={busy || Boolean(drafts) || identification.missing_templates.length === 0} onClick={() => {
          const missing = identification.missing_templates.map((row) => smsDltDraft({
            template_name: typeof row.template_name === 'string' ? row.template_name : '',
            text: typeof row.text === 'string' ? row.text : '',
            template_type: row.template_type === '1' || row.template_type === '2' || row.template_type === '3' ? row.template_type : '',
            message_type: row.message_type === '1' || row.message_type === '2' ? row.message_type : '',
            category_id: typeof row.category_id === 'string' ? row.category_id : '',
            header_id: typeof row.header_id === 'string' ? row.header_id : '',
            header: typeof row.header === 'string' ? row.header : '',
            brand_id: typeof row.brand_id === 'string' ? row.brand_id : '',
            service_type: typeof row.service_type === 'string' ? row.service_type : '',
            sample_message: typeof row.sample_message === 'string' ? row.sample_message : '',
          }));
          setDrafts(prepareSmsDltDrafts(missing)); setFilename('Missing templates from DLT identification'); setRevision((value) => value + 1);
          setTabState('submit_state', { step: 'previewed', previews: [] });
        }}>Review missing DLT templates ({identification.missing_templates.length})</button>
        {drafts && identification.missing_templates.length > 0 && <p className="text-gray-500">Clear the current review before loading missing templates. Queued jobs remain in History.</p>}
        <div className="overflow-x-auto"><table className="w-full text-left"><thead><tr><th className="p-2">Template</th><th className="p-2">Status</th><th className="p-2">DLT ID</th><th className="p-2">Details</th></tr></thead><tbody>{identification.items.map((item, index) => <tr key={index} className="border-t"><td className="p-2">{item.template_name}</td><td className="p-2">{item.status}</td><td className="p-2 font-mono">{item.live_fb_id || '—'}</td><td className="p-2">{item.diff_summary}</td></tr>)}</tbody></table></div>
      </div>}
    </details>
  </div>;
}
