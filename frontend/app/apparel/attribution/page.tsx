'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { useTabState } from '@/lib/tab-state';
import Link from 'next/link';
import { useApp } from '@/lib/context';
import {
  ATTRIBUTION_CHANNELS, AttributionApiError, canManageApparelAttribution, canUseApparelAttribution,
  cancelAttributionJob, connectAttributionSheet, downloadAttributionCsv, fetchAttributionGoogleConfig,
  fetchAttributionHealth, fetchAttributionJob, fetchAttributionJobs, fetchAttributionPreview,
  fetchAttributionSession, fetchAttributionSetup, isAttributionJobActive,
  retryFailedAttributionJob, saveAttributionSetup, startAttributionJob,
  uploadAttributionGoogleKey,
} from '@/lib/apparel-attribution';
import type {
  AttributionChannel, AttributionHealth, AttributionJob, AttributionSelection, AttributionSetup,
  CampaignPreview, GoogleConfiguration, MoEngageSession, SheetConnection, StartAttributionJobResponse,
} from '@/lib/apparel-attribution';

const panel = 'workspace-panel min-w-0 p-4 sm:p-5';
const input = 'workspace-input w-full tabular-nums disabled:bg-gray-50 disabled:text-gray-500';
const button = 'workspace-button';
const primary = 'workspace-button-primary';
type Resource = 'health' | 'google' | 'session' | 'jobs' | 'setup';
type WorkspaceTab = 'run' | 'history' | 'setup';
type DatePreset = 'latest' | '7d' | '30d' | 'month' | 'all';

function formatLocalDate(date: Date): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, '0');
  const d = String(date.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function parseLocalDate(iso: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  if (!match) return null;
  return new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
}

function getPresetRange(preset: DatePreset, sheetMinDate: string, sheetMaxDate: string): [string, string] {
  const anchor = parseLocalDate(sheetMaxDate) || (() => {
    const now = new Date();
    return new Date(now.getFullYear(), now.getMonth(), now.getDate());
  })();
  const clamp = (value: string) => (sheetMinDate && value < sheetMinDate ? sheetMinDate : value);

  if (preset === 'all' && sheetMinDate && sheetMaxDate) {
    return [sheetMinDate, sheetMaxDate];
  }
  const start = new Date(anchor);
  const end = new Date(anchor);
  if (preset === 'latest') {
    if (!sheetMaxDate) {
      start.setDate(start.getDate() - 1);
      end.setDate(end.getDate() - 1);
    }
    return [formatLocalDate(start), formatLocalDate(end)];
  }
  if (preset === '7d') {
    start.setDate(start.getDate() - 6);
    return [clamp(formatLocalDate(start)), formatLocalDate(end)];
  }
  if (preset === '30d') {
    start.setDate(start.getDate() - 29);
    return [clamp(formatLocalDate(start)), formatLocalDate(end)];
  }
  start.setDate(1);
  return [clamp(formatLocalDate(start)), formatLocalDate(end)];
}

function StatusBadge({ value }: { value: string }) {
  const good = ['ok', 'connected', 'completed', 'success', 'configured'].includes(value);
  const bad = ['failed', 'disconnected', 'not_configured', 'unavailable'].includes(value);
  const neutral = value === 'checking';
  return <span className={`inline-flex rounded-md px-2 py-1 text-xs font-medium ${good ? 'bg-emerald-50 text-emerald-700' : bad ? 'bg-red-50 text-red-700' : neutral ? 'bg-gray-100 text-gray-600' : 'bg-amber-50 text-amber-800'}`}>{value.replaceAll('_', ' ')}</span>;
}

export default function ApparelAttributionPage() {
  const { account, currentUser, authLoading, mounted } = useApp();
  if (!mounted || authLoading) return <div className="p-8 text-sm text-gray-500" role="status">Checking your access…</div>;
  if (!canUseApparelAttribution(currentUser, account)) {
    return (
      <div className="mx-auto max-w-3xl p-8">
        <div className={`${panel} border-red-200`}>
          <h1 className="text-xl font-medium text-gray-900">Apparel Attribution access denied</h1>
          <p className="mt-2 text-sm text-gray-600">This workspace is restricted to authorised Apparel operators and admins. A platform superadmin must select Apparel in the account selector before opening it.</p>
          <Link href="/" className="mt-4 inline-block text-sm font-medium text-brand-600">Return to your dashboard</Link>
        </div>
      </div>
    );
  }
  return <AttributionWorkspace key={`${currentUser?.id}:${currentUser?.role}:${account}`} isAdmin={canManageApparelAttribution(currentUser)} />;
}

function AttributionWorkspace({ isAdmin }: { isAdmin: boolean }) {
  const [health, setHealth] = useState<AttributionHealth | null>(null);
  const [google, setGoogle] = useState<GoogleConfiguration | null>(null);
  const [session, setSession] = useState<MoEngageSession | null>(null);
  const [setup, setSetup] = useState<AttributionSetup | null>(null);
  const [resourceErrors, setResourceErrors] = useState<Partial<Record<Resource, string>>>({});
  const [loading, setLoading] = useState(true);
  const [pending, setPending] = useState('');
  const [actionError, setActionError] = useState('');
  const [notice, setNotice] = useState('');
  const [requiresRefresh, setRequiresRefresh] = useState(false);
  const [connection, setConnection] = useState<SheetConnection | null>(null);
  const [activeTab, setActiveTab] = useState<WorkspaceTab>('run');
  const [attemptedPreview, setAttemptedPreview] = useState(false);
  // Null uses the default brands; an empty array is an explicit selection.
  const [savedBrands, setSavedBrands] = useTabState<string[] | null>('attr_brands', null);
  const [channels, setChannels] = useTabState<AttributionChannel[]>('attr_channels', []);
  const [dateFrom, setDateFrom] = useTabState<string>('attr_date_from', '');
  const [dateTo, setDateTo] = useTabState<string>('attr_date_to', '');
  const [rowLimit, setRowLimit] = useTabState<string>('attr_row_limit', '');
  const [agiplTarget, setAgiplTarget] = useTabState<string>('attr_agipl_target', '');
  const [overwrite, setOverwrite] = useTabState<boolean>('attr_overwrite', false);
  const [preview, setPreview] = useState<{ key: string; data: CampaignPreview } | null>(null);
  const [jobs, setJobs] = useState<AttributionJob[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedJob, setSelectedJob] = useState<AttributionJob | null>(null);
  const [accepted, setAccepted] = useState<StartAttributionJobResponse | null>(null);
  const [pollError, setPollError] = useState('');
  const [jobRefresh, setJobRefresh] = useState(0);
  const [setupUrl, setSetupUrl] = useState('');
  const [setupWorksheet, setSetupWorksheet] = useState('');
  const [reportJson, setReportJson] = useState('');
  const [credential, setCredential] = useState<File | null>(null);
  const live = useRef(false);
  const lifetime = useRef<AbortController | null>(null);
  const pendingRef = useRef(false);
  const selectedRef = useRef<string | null>(null);
  const setupLoaded = useRef(false);
  const connectionRef = useRef<SheetConnection | null>(null);

  const selectJob = useCallback((jobId: string) => {
    selectedRef.current = jobId;
    setSelectedId(jobId);
    setSelectedJob((old) => old?.job_id === jobId ? old : null);
    setPollError('');
  }, []);

  const storeJob = useCallback((job: AttributionJob) => {
    setJobs((old) => [job, ...old.filter((item) => item.job_id !== job.job_id)].sort((a, b) => b.created_at.localeCompare(a.created_at)).slice(0, 30));
    if (selectedRef.current === job.job_id) setSelectedJob(job);
    if (!isAttributionJobActive(job.status)) setAccepted((old) => old?.job_id === job.job_id ? null : old);
  }, []);

  const refreshDashboard = useCallback(async (): Promise<boolean> => {
    const controller = lifetime.current;
    if (!controller || controller.signal.aborted) return false;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(60000)]);
    const [healthResult, googleResult, sessionResult, jobsResult, setupResult] = await Promise.allSettled([
      fetchAttributionHealth(signal), fetchAttributionGoogleConfig(signal), fetchAttributionSession(signal),
      fetchAttributionJobs(signal), isAdmin ? fetchAttributionSetup(signal) : Promise.resolve(null),
    ]);
    if (!live.current || controller.signal.aborted) return false;
    const errors: Partial<Record<Resource, string>> = {};
    if (healthResult.status === 'fulfilled') setHealth(healthResult.value);
    else { setHealth(null); errors.health = String(healthResult.reason?.message || healthResult.reason); }
    if (googleResult.status === 'fulfilled') {
      const gValue = googleResult.value;
      setGoogle(gValue);
      if (connectionRef.current && (
        connectionRef.current.spreadsheet_url !== gValue.spreadsheet_url ||
        !gValue.worksheet_names.includes(connectionRef.current.worksheet_title)
      )) {
        connectionRef.current = null;
        setConnection(null);
        setPreview(null);
      }
      if (!connectionRef.current && gValue?.configured && gValue.spreadsheet_url && gValue.worksheet_name) {
        try {
          const connValue = await connectAttributionSheet({
            spreadsheet_url: gValue.spreadsheet_url,
            worksheet_name: gValue.worksheet_name,
          });
          if (live.current) {
            connectionRef.current = connValue;
            setConnection(connValue);
          }
        } catch (err) {
          errors.google = `Could not connect the approved sheet: ${err instanceof Error ? err.message : String(err)}`;
        }
      }
    } else { setGoogle(null); errors.google = String(googleResult.reason?.message || googleResult.reason); }
    if (sessionResult.status === 'fulfilled') {
      setSession(sessionResult.value);
    } else { setSession(null); errors.session = String(sessionResult.reason?.message || sessionResult.reason); }
    if (jobsResult.status === 'fulfilled') {
      const history = jobsResult.value.jobs;
      setJobs(history);
      const active = history.find((job) => isAttributionJobActive(job.status));
      if (active) selectJob(active.job_id);
      else if (!selectedRef.current && history.length) selectJob(history[0].job_id);
      setAccepted((old) => old && history.some((job) => job.job_id === old.job_id && isAttributionJobActive(job.status)) ? old : null);
      setJobRefresh((old) => old + 1);
    } else errors.jobs = String(jobsResult.reason?.message || jobsResult.reason);
    if (setupResult.status === 'fulfilled' && setupResult.value) {
      const value = setupResult.value;
      setSetup(value);
      if (!setupLoaded.current) {
        setSetupUrl(value.spreadsheet_url || '');
        setSetupWorksheet(value.worksheet_name || '');
        setReportJson(JSON.stringify(value.ui_config, null, 2));
        setupLoaded.current = true;
      }
    } else if (setupResult.status === 'rejected') errors.setup = String(setupResult.reason?.message || setupResult.reason);
    setResourceErrors(errors);
    setLoading(false);
    const confirmed = !errors.health && !errors.google && !errors.session && !errors.jobs && (!isAdmin || !errors.setup);
    if (confirmed) setRequiresRefresh(false);
    return confirmed;
  }, [isAdmin, selectJob]);

  useEffect(() => {
    live.current = true;
    const controller = new AbortController();
    lifetime.current = controller;
    void refreshDashboard();
    return () => { live.current = false; controller.abort(); };
  }, [refreshDashboard]);

  // Poll only session readiness; query execution happens over HTTP on the server.
  useEffect(() => {
    if (session?.status === 'connected') return;
    const controller = new AbortController();
    let timer: number | undefined;
    const poll = async () => {
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30000)]);
        const next = await fetchAttributionSession(signal);
        if (controller.signal.aborted || !live.current) return;
        setSession(next);
        setResourceErrors((old) => { const errors = { ...old }; delete errors.session; return errors; });
        if (next.status === 'connected') { void refreshDashboard(); return; }
      } catch (error) {
        if (controller.signal.aborted || !live.current) return;
        setResourceErrors((old) => ({ ...old, session: error instanceof Error ? error.message : String(error) }));
      }
      timer = window.setTimeout(poll, 3000);
    };
    timer = window.setTimeout(poll, 3000);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [session?.status, refreshDashboard]);

  const loseJob = useCallback((jobId: string) => {
    setJobs((old) => old.filter((job) => job.job_id !== jobId));
    setAccepted((old) => old?.job_id === jobId ? null : old);
    if (selectedRef.current === jobId) {
      selectedRef.current = null;
      setSelectedId(null);
      setSelectedJob(null);
    }
    setConnection(null);
    connectionRef.current = null;
    setPreview(null);
    setPollError('');
    setRequiresRefresh(true);
    setNotice('This job is no longer available (the worker may have restarted). Existing sheet writes are kept. Refresh status, reconnect the sheet, and preview again.');
    void refreshDashboard();
  }, [refreshDashboard]);

  const activeHistoryJob = jobs.find((job) => isAttributionJobActive(job.status));
  const pollingId = accepted && isAttributionJobActive(accepted.status) ? accepted.job_id : activeHistoryJob?.job_id || (selectedJob && isAttributionJobActive(selectedJob.status) ? selectedJob.job_id : null);

  useEffect(() => {
    if (!pollingId) return;
    const controller = new AbortController();
    let timer: number | undefined;
    const poll = async () => {
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30000)]);
        const job = await fetchAttributionJob(pollingId, signal);
        if (controller.signal.aborted || !live.current) return;
        storeJob(job);
        setPollError('');
        if (!isAttributionJobActive(job.status)) { void refreshDashboard(); return; }
      } catch (error) {
        if (controller.signal.aborted || !live.current) return;
        if (error instanceof AttributionApiError && error.status === 404) { loseJob(pollingId); return; }
        setPollError(`Lost connection to the active run: ${error instanceof Error ? error.message : String(error)}. Polling continues automatically.`);
      }
      if (!controller.signal.aborted) timer = window.setTimeout(poll, 2500);
    };
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [pollingId, storeJob, refreshDashboard, loseJob]);

  useEffect(() => {
    if (!selectedId || selectedId === pollingId) return;
    const controller = new AbortController();
    const load = async () => {
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30000)]);
        const job = await fetchAttributionJob(selectedId, signal);
        if (!controller.signal.aborted && live.current) { storeJob(job); setPollError(''); }
      } catch (error) {
        if (controller.signal.aborted || !live.current) return;
        if (error instanceof AttributionApiError && error.status === 404) loseJob(selectedId);
        else setPollError(`Could not load this job: ${error instanceof Error ? error.message : String(error)}. Refresh status to try again.`);
      }
    };
    void load();
    return () => controller.abort();
  }, [selectedId, pollingId, jobRefresh, storeJob, loseJob]);

  async function perform(name: string, action: () => Promise<void>, mutating = true) {
    if (pendingRef.current) return;
    pendingRef.current = true;
    setPending(name);
    setActionError('');
    try {
      await action();
    } catch (error) {
      if (!live.current) return;
      const uncertain = mutating && (!(error instanceof AttributionApiError) || error.status >= 500);
      setActionError(`${error instanceof Error ? error.message : String(error)}${uncertain ? ' Request outcome is unconfirmed — refresh status before retrying.' : ''}`);
      if (uncertain) setRequiresRefresh(true);
      if (error instanceof AttributionApiError && error.status === 404) {
        if ((name === 'retry' || name === 'cancel') && selectedRef.current) loseJob(selectedRef.current);
        else if (name === 'run' || name === 'connect') {
          setConnection(null); connectionRef.current = null; setPreview(null);
          setNotice('The sheet connection was lost. Reconnect the sheet and preview again before running.');
        }
      }
      if (error instanceof AttributionApiError && error.status === 409) void refreshDashboard();
    } finally {
      pendingRef.current = false;
      if (live.current) setPending('');
    }
  }

  const supportedBrands = health?.configured_brands || [];
  const supportedSheetBrands = connection?.brands.filter((value) =>
    supportedBrands.some((brand) => brand.toLowerCase() === value.toLowerCase())
  ) ?? [];
  const brands = savedBrands === null
    ? supportedSheetBrands.filter((brand) => brand.toLowerCase() !== 'agipl')
    : savedBrands.filter((brand) => supportedSheetBrands.includes(brand));
  useEffect(() => {
    if (connection && health && savedBrands && brands.length !== savedBrands.length) {
      setSavedBrands(brands);
    }
  }, [connection, health, savedBrands, brands, setSavedBrands]);
  const targetBrands = health?.agipl_targets || [];
  const hasAgipl = brands.some((brand) => brand.toLowerCase() === 'agipl');
  const availableChannels = ATTRIBUTION_CHANNELS.filter((channel) => connection?.channels.includes(channel));
  const selectedChannels = channels.filter((channel) => availableChannels.includes(channel));
  const selection: AttributionSelection = {
    brands, channels: selectedChannels, sent_date_from: dateFrom, sent_date_to: dateTo,
    ...(rowLimit ? { row_limit: Number(rowLimit) } : {}),
    ...(hasAgipl ? { agipl_attribution_brand: agiplTarget } : {}),
  };
  const selectionKey = JSON.stringify([connection?.connection_id, brands, selectedChannels, dateFrom, dateTo, rowLimit, hasAgipl ? agiplTarget : '']);
  const currentPreview = preview?.key === selectionKey ? preview.data : null;
  const stalePreview = Boolean(preview && !currentPreview);

  const selectionErrors: string[] = [];
  if (!connection) selectionErrors.push('Reconnect the approved Google Sheet first.');
  if (!selectedChannels.length) selectionErrors.push('Select at least one channel.');
  if (connection && health && !supportedSheetBrands.length) selectionErrors.push('No brands in the approved sheet have configured MoEngage reports. Ask an Apparel admin to configure them.');
  else if (!brands.length) selectionErrors.push('Select at least one brand.');
  if (!dateFrom || !dateTo) selectionErrors.push('Choose both From and To sent dates.');
  else if (dateFrom > dateTo) selectionErrors.push('The To date must be on or after the From date.');
  else if ((Date.parse(dateTo) - Date.parse(dateFrom)) / 86400000 > 366) selectionErrors.push('Choose a date range of at most 366 days.');
  if (rowLimit && (!Number.isInteger(Number(rowLimit)) || Number(rowLimit) < 1 || Number(rowLimit) > 10000)) selectionErrors.push('Row limit must be a whole number from 1 to 10,000, or left blank.');
  if (hasAgipl && !targetBrands.includes(agiplTarget)) selectionErrors.push('Choose a target brand for AGIPL.');

  const locked = loading || Boolean(pending || pollingId || requiresRefresh || resourceErrors.jobs);
  const ready = Boolean(health && health.moengage_mode === 'api' && google?.configured && session?.status === 'connected' && !resourceErrors.health && !resourceErrors.google && !resourceErrors.session);
  const approvedUrl = google?.spreadsheet_url && /^https:\/\/docs\.google\.com\/spreadsheets\//i.test(google.spreadsheet_url) ? google.spreadsheet_url : null;
  const allChannelsSelected = availableChannels.length > 0 && selectedChannels.length === availableChannels.length;
  const allSupportedBrandsSelected = supportedSheetBrands.length > 0 && supportedSheetBrands.every((b) => brands.includes(b));

  async function connectSheet(worksheetName = connection?.worksheet_title || google?.worksheet_name) {
    if (locked || !google?.configured || !google.spreadsheet_url || !worksheetName || !google.worksheet_names.includes(worksheetName)) return;
    await perform('connect', async () => {
      const value = await connectAttributionSheet({ spreadsheet_url: google.spreadsheet_url, worksheet_name: worksheetName });
      if (!live.current) return;
      if (connectionRef.current?.worksheet_title !== value.worksheet_title) {
        resetFilters();
        if (value.channels.length === 1 && value.channels[0] === 'Email') setChannels(['Email']);
      }
      setPreview(null);
      connectionRef.current = value;
      setConnection(value);
      setResourceErrors((old) => { const next = { ...old }; delete next.google; return next; });
      setNotice(`Connected to ${value.spreadsheet_title} / ${value.worksheet_title}.`);
    });
  }

  async function previewCampaigns() {
    setAttemptedPreview(true);
    if (locked || selectionErrors.length || !connection) return;
    await perform('preview', async () => {
      setPreview(null);
      try {
        const value = await fetchAttributionPreview(connection.connection_id, selection);
        if (live.current) {
          setPreview({ key: selectionKey, data: value });
          setAttemptedPreview(false);
        }
      } catch (error) {
        if (live.current && error instanceof AttributionApiError && error.status === 404) {
          setConnection(null); connectionRef.current = null; setPreview(null);
          setNotice('The sheet connection was lost. Reconnect the approved sheet and preview again.');
        }
        throw error;
      }
    }, false);
  }

  function acceptJob(value: StartAttributionJobResponse) {
    if (!live.current) return;
    setAccepted(value);
    selectJob(value.job_id);
    setNotice('Attribution run started. Sheet rows update as campaigns finish.');
    if (!isAttributionJobActive(value.status)) setJobRefresh((old) => old + 1);
  }

  async function runJob() {
    if (locked || !ready || selectionErrors.length || !currentPreview?.row_count || !connection) return;
    if (overwrite && !window.confirm('Overwrite existing attribution metrics for the selected campaigns? Leave overwrite unchecked to keep completed rows.')) return;
    await perform('run', async () => {
      const history = await fetchAttributionJobs();
      if (!live.current) return;
      setJobs(history.jobs);
      const active = history.jobs.find((job) => isAttributionJobActive(job.status));
      if (active) { selectJob(active.job_id); throw new AttributionApiError('Another attribution run is already active. Wait for it to finish or stop it first.', 409); }
      acceptJob(await startAttributionJob({ ...selection, sheet_connection_id: connection.connection_id, overwrite_existing: overwrite }));
    });
  }

  async function retryFailed() {
    if (locked || !ready || !selectedJob?.failed_rows) return;
    await perform('retry', async () => {
      const history = await fetchAttributionJobs();
      if (!live.current) return;
      setJobs(history.jobs);
      const active = history.jobs.find((job) => isAttributionJobActive(job.status));
      if (active) { selectJob(active.job_id); throw new AttributionApiError('Another attribution run is already active. Wait or stop it before retrying.', 409); }
      acceptJob(await retryFailedAttributionJob(selectedJob.job_id));
    });
  }

  async function saveSetup() {
    if (locked || !isAdmin || !setup) return;
    await perform('setup', async () => {
      let uiConfig: unknown;
      try { uiConfig = JSON.parse(reportJson); }
      catch { throw new AttributionApiError('Enter valid MoEngage report configuration JSON.', 422); }
      if (!uiConfig || typeof uiConfig !== 'object' || Array.isArray(uiConfig)) throw new AttributionApiError('MoEngage report configuration must be a JSON object.', 422);
      const value = await saveAttributionSetup({ spreadsheet_url: setupUrl.trim(), worksheet_name: setupWorksheet.trim(), ui_config: uiConfig as Record<string, unknown> });
      if (!live.current) return;
      setSetup(value);
      setSetupUrl(value.spreadsheet_url);
      setSetupWorksheet(value.worksheet_name);
      setReportJson(JSON.stringify(value.ui_config, null, 2));
      setConnection(null); connectionRef.current = null; setPreview(null); setSavedBrands(null); setAgiplTarget('');
      setNotice('Setup saved. Reconnect the sheet and preview before running.');
      await refreshDashboard();
    });
  }

  function resetFilters() {
    setSavedBrands(null);
    setChannels([]);
    setDateFrom('');
    setDateTo('');
    setRowLimit('');
    setAgiplTarget('');
    setOverwrite(false);
    setAttemptedPreview(false);
  }

  const systemHealthy = !loading && ready && Boolean(connection);
  const systemNeedsAttention = !loading && (!ready || !connection || Object.keys(resourceErrors).length > 0);
  const hasFilterChanges = Boolean(brands.length || channels.length || dateFrom || dateTo || rowLimit || agiplTarget || overwrite);
  const sortedSheetDates = connection?.sent_dates.length ? [...connection.sent_dates].sort() : [];
  const sheetMinDate = sortedSheetDates[0] || '';
  const sheetMaxDate = sortedSheetDates.at(-1) || '';
  const canSelectAllSheetDates = Boolean(sheetMinDate && sheetMaxDate && (Date.parse(sheetMaxDate) - Date.parse(sheetMinDate)) / 86400000 <= 366);
  const datePresets: ReadonlyArray<readonly [DatePreset, string]> = sheetMaxDate
    ? [
        ['latest', 'Latest day'],
        ['7d', 'Last 7 days'],
        ['30d', 'Last 30 days'],
        ...(canSelectAllSheetDates ? [['all', 'All sheet dates'] as const] : [['month', 'Latest month'] as const]),
      ]
    : [
        ['latest', 'Yesterday'],
        ['7d', 'Last 7 days'],
        ['30d', 'Last 30 days'],
        ['month', 'This month'],
      ];
  const effectivePreviewCount = currentPreview
    ? (rowLimit ? Math.min(Number(rowLimit), currentPreview.row_count) : currentPreview.row_count)
    : 0;

  return (
    <div className="workspace-page mx-auto w-full min-w-0 max-w-6xl space-y-4">
      {/* Header + Compact Status Bar */}
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-gray-200 pb-4">
        <div className="min-w-0 flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <h1 className="workspace-heading">Campaign attribution</h1>
          <span className="text-[13px] text-gray-500">Apparel · Reporting</span>
        </div>

        <div className="flex flex-wrap items-center gap-2" aria-label="Integration status">
          <span className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium ${
            loading ? 'border-gray-200 bg-gray-50 text-gray-600'
              : systemHealthy ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                : 'border-amber-200 bg-amber-50 text-amber-900'
          }`}>
            <span className={`h-2 w-2 rounded-full ${loading ? 'bg-gray-400' : systemHealthy ? 'bg-emerald-500' : 'bg-amber-500'}`} />
            {loading ? 'Checking connections…' : systemHealthy ? 'Ready' : 'Action needed'}
          </span>

          {connection ? (
            approvedUrl ? (
              <a href={approvedUrl} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 rounded-full border border-gray-200 bg-white px-3 py-1.5 text-xs font-medium text-indigo-700 hover:bg-gray-50">
                Sheet: {connection.worksheet_title} ({connection.row_count.toLocaleString()} rows) ↗
              </a>
            ) : (
              <span className="inline-flex items-center rounded-full border border-gray-200 bg-white px-3 py-1.5 text-xs text-gray-700">
                Sheet: {connection.worksheet_title} ({connection.row_count.toLocaleString()} rows)
              </span>
            )
          ) : !loading && google?.configured && (
            <button type="button" className="inline-flex items-center rounded-full border border-amber-300 bg-amber-50 px-3 py-1.5 text-xs font-medium text-amber-900 hover:bg-amber-100 disabled:opacity-50" disabled={locked} onClick={() => void connectSheet()}>
              {pending === 'connect' ? 'Connecting sheet…' : 'Reconnect sheet'}
            </button>
          )}

          {session && (
            <span className={`inline-flex items-center rounded-full border px-3 py-1.5 text-xs font-medium ${session.status === 'connected' ? 'border-gray-200 bg-white text-gray-700' : 'border-amber-200 bg-amber-50 text-amber-900'}`}>
              MoEngage: {session.status === 'connected' ? 'Connected' : session.status.replaceAll('_', ' ')}
            </span>
          )}

          <button type="button" className={`${button} px-3 py-1.5 text-xs`} disabled={Boolean(pending)} onClick={() => void perform('refresh', async () => { await refreshDashboard(); }, false)}>
            {pending === 'refresh' ? 'Refreshing…' : 'Refresh'}
          </button>
        </div>
      </header>

      {/* Expandable Issue Banners (only shown when something needs attention) */}
      {Object.entries(resourceErrors).map(([resource, message]) => (
        <div key={resource} role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800">
          <strong className="font-medium">{resource === 'health' ? 'Attribution service' : resource === 'google' ? 'Google Sheet' : resource === 'session' ? 'MoEngage session' : resource === 'jobs' ? 'Run history' : 'Admin setup'}:</strong> {message}
        </div>
      ))}
      {actionError && <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800">{actionError}</div>}
      {notice && <div role="status" className="rounded-xl border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-900">{notice}</div>}
      {requiresRefresh && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <span>Actions are paused until a status refresh confirms the last request.</span>
          <button type="button" className={`${button} text-xs`} disabled={Boolean(pending)} onClick={() => void perform('refresh', async () => { await refreshDashboard(); }, false)}>
            {pending === 'refresh' ? 'Refreshing…' : 'Refresh status'}
          </button>
        </div>
      )}
      {systemNeedsAttention && session && session.status !== 'connected' && !resourceErrors.session && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <div>
            <strong className="font-medium">MoEngage session disconnected.</strong>{' '}
            <span>{session.message || (isAdmin ? 'Reconnect Apparel Auth Sync or update credentials in Settings → MoEngage.' : 'Ask an Apparel admin to reconnect Apparel Auth Sync.')}</span>
          </div>
          {isAdmin && <Link href="/settings" className={`${button} text-xs`}>Open Settings →</Link>}
        </div>
      )}
      {!loading && !connection && google?.configured && !resourceErrors.google && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <span>The approved Google Sheet is not connected. Reconnect to load brands and run attribution.</span>
          <button type="button" className={`${button} text-xs`} disabled={locked || !approvedUrl || !google.worksheet_name} onClick={() => void connectSheet()}>
            {pending === 'connect' ? 'Connecting…' : 'Reconnect sheet'}
          </button>
        </div>
      )}
      {!loading && health && !supportedBrands.length && (
        <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          No brand reports are configured yet. {isAdmin ? 'Configure workspace mappings in the Setup tab.' : 'Ask an Apparel admin to configure brand mappings.'}
        </div>
      )}

      {/* Clean Tab Navigation */}
      <nav aria-label="Attribution views" role="tablist" className="flex gap-1 border-b border-gray-200 overflow-x-auto whitespace-nowrap">
        <button type="button" role="tab" aria-selected={activeTab === 'run'} onClick={() => setActiveTab('run')} className={`px-4 py-2.5 text-sm font-medium border-b-2 transition-colors ${activeTab === 'run' ? 'border-brand-600 text-gray-900' : 'border-transparent text-gray-500 hover:text-gray-800'}`}>
          Run attribution
          {pollingId && <span className="ml-2 inline-block h-2 w-2 rounded-full bg-brand-600" aria-label="Run in progress" />}
        </button>
        <button type="button" role="tab" aria-selected={activeTab === 'history'} onClick={() => setActiveTab('history')} className={`px-4 py-2.5 text-sm font-medium border-b-2 transition-colors ${activeTab === 'history' ? 'border-brand-600 text-gray-900' : 'border-transparent text-gray-500 hover:text-gray-800'}`}>
          Run history
          <span className="ml-1.5 rounded-full bg-gray-100 px-2 py-0.5 text-xs text-gray-700">{jobs.length}</span>
        </button>
        {isAdmin && (
          <button type="button" role="tab" aria-selected={activeTab === 'setup'} onClick={() => setActiveTab('setup')} className={`px-4 py-2.5 text-sm font-medium border-b-2 transition-colors ${activeTab === 'setup' ? 'border-brand-600 text-gray-900' : 'border-transparent text-gray-500 hover:text-gray-800'}`}>
            Setup
            <span className="ml-1.5 rounded-full bg-gray-100 px-2 py-0.5 text-xs text-gray-600">Admin</span>
          </button>
        )}
      </nav>

      {/* TAB 1: RUN ATTRIBUTION */}
      {activeTab === 'run' && (
        <div className="space-y-4">
          {/* Step 1: Select Campaigns */}
          <section className={panel} aria-labelledby="selection-heading">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-2.5">
                <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-brand-600 text-xs font-semibold text-white">1</span>
                <div>
                  <h2 id="selection-heading" className="text-base font-medium text-gray-900">Select campaigns</h2>
                  <p className="text-xs text-gray-500">Filter by channel, brand, and campaign sent date. Each row keeps its own goal window. Email matches clicks by campaign name; other channels match delivery by ID.</p>
                </div>
              </div>
              {hasFilterChanges && (
                <button type="button" className={`${button} px-3 py-1.5 text-xs`} disabled={locked} onClick={resetFilters}>
                  Reset filters
                </button>
              )}
            </div>

            <fieldset disabled={locked} className="mt-4 space-y-3.5">
              {google && google.worksheet_names.length > 1 && (
                <label className="block max-w-xs text-sm font-medium text-gray-700">
                  Worksheet
                  <select className={`${input} mt-1`} value={connection?.worksheet_title || google.worksheet_name}
                    onChange={(event) => void connectSheet(event.target.value)}>
                    {google.worksheet_names.map((name) => <option key={name}>{name}</option>)}
                  </select>
                </label>
              )}
              {/* Channels */}
              <div className="space-y-1.5">
                <div className="flex items-center gap-2.5">
                  <span className="text-sm font-medium text-gray-700">Channels</span>
                  <button
                    type="button"
                    className="text-xs font-medium text-brand-600 hover:underline disabled:opacity-50"
                    disabled={!availableChannels.length}
                    onClick={() => setChannels(allChannelsSelected ? [] : availableChannels)}
                  >
                    {allChannelsSelected ? 'Clear' : 'Select all'}
                  </button>
                </div>
                <div className="flex flex-wrap gap-2">
                  {availableChannels.map((value) => {
                    const active = selectedChannels.includes(value);
                    return (
                      <button
                        key={value}
                        type="button"
                        aria-pressed={active}
                        onClick={() => setChannels((old) => old.includes(value) ? old.filter((item) => item !== value) : [...old, value])}
                        className={`rounded-lg border px-3 py-1.5 text-sm font-medium transition-colors disabled:opacity-50 ${
                          active ? 'border-brand-600 bg-brand-600 text-white' : 'border-gray-300 bg-white text-gray-700 hover:bg-gray-50'
                        }`}
                      >
                        {value}
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* Brands */}
              <div className="space-y-1.5">
                <div className="flex items-center gap-2.5">
                  <span className="text-sm font-medium text-gray-700">Brands</span>
                  {supportedSheetBrands.length > 0 && (
                    <button
                      type="button"
                      className="text-xs font-medium text-brand-600 hover:underline disabled:opacity-50"
                      onClick={() => setSavedBrands(allSupportedBrandsSelected ? [] : supportedSheetBrands)}
                    >
                      {allSupportedBrandsSelected ? 'Clear' : 'Select all'}
                    </button>
                  )}
                </div>
                {connection ? (
                  <div className="flex flex-wrap gap-2">
                    {connection.brands.map((value) => {
                      const supported = supportedSheetBrands.includes(value);
                      const active = brands.includes(value);
                      return (
                        <button
                          key={value}
                          type="button"
                          disabled={!supported}
                          aria-pressed={active}
                          onClick={() => setSavedBrands(active ? brands.filter((item) => item !== value) : [...brands, value])}
                          className={`rounded-lg border px-3 py-1.5 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
                            !supported
                              ? 'border-gray-200 bg-gray-50 text-gray-400'
                              : active
                                ? 'border-brand-600 bg-brand-600 text-white'
                                : 'border-gray-300 bg-white text-gray-700 hover:bg-gray-50'
                          }`}
                        >
                          {value}{!supported && <span className="ml-1 text-xs font-normal">(not configured)</span>}
                        </button>
                      );
                    })}
                  </div>
                ) : (
                  <p className="text-sm text-gray-500">{loading ? 'Loading brands from the approved sheet…' : 'Connect the approved sheet to load brands.'}</p>
                )}
              </div>

              {/* AGIPL target (only shown when AGIPL is selected) */}
              {hasAgipl && (
                <div className="rounded-lg border border-gray-200 bg-gray-50 p-3 space-y-2">
                  <div>
                    <span className="text-sm font-medium text-gray-700">AGIPL attribution target</span>
                    <p className="mt-0.5 text-xs text-gray-500">Choose which brand&apos;s purchases to count inside AGIPL_Master_DB for AGIPL campaigns.</p>
                  </div>
                  <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="AGIPL attribution target">
                    {targetBrands.map((brand) => {
                      const active = agiplTarget === brand;
                      return (
                        <button
                          key={brand}
                          type="button"
                          role="radio"
                          aria-checked={active}
                          onClick={() => setAgiplTarget(brand)}
                          className={`rounded-lg border px-3 py-1.5 text-sm font-medium transition-colors disabled:opacity-50 ${
                            active
                              ? 'border-brand-600 bg-brand-600 text-white'
                              : 'border-gray-300 bg-white text-gray-700 hover:bg-gray-50'
                          }`}
                        >
                          {brand}
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              {/* Sent date range + quick presets */}
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2.5">
                  <span className="text-sm font-medium text-gray-700">Campaign sent date</span>
                  <div className="flex flex-wrap gap-1.5">
                    {datePresets.map(([preset, label]) => (
                      <button
                        key={preset}
                        type="button"
                        onClick={() => {
                          const [from, to] = getPresetRange(preset, sheetMinDate, sheetMaxDate);
                          setDateFrom(from);
                          setDateTo(to);
                        }}
                        className="rounded-md border border-gray-200 bg-gray-50 px-2.5 py-1 text-xs font-medium text-gray-700 hover:bg-gray-100"
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="grid max-w-xl gap-3 sm:grid-cols-2">
                  <label className="text-xs font-medium text-gray-600">
                    From
                    <input type="date" value={dateFrom} onChange={(event) => setDateFrom(event.target.value)} className={`${input} mt-1 py-2`} />
                  </label>
                  <label className="text-xs font-medium text-gray-600">
                    To
                    <input type="date" value={dateTo} min={dateFrom || undefined} onChange={(event) => setDateTo(event.target.value)} className={`${input} mt-1 py-2`} />
                  </label>
                </div>
                {sheetMinDate && sheetMaxDate && (
                  <p className="text-xs text-gray-500">Dates present in sheet: {sheetMinDate} to {sheetMaxDate} (presets anchor to {sheetMaxDate}).</p>
                )}
              </div>

              {/* Collapsed Advanced Options */}
              <details className="rounded-lg border border-gray-200 bg-gray-50 px-3.5 py-2.5 text-sm text-gray-600">
                <summary className="cursor-pointer select-none font-medium text-gray-800">
                  Advanced options <span className="text-xs font-normal text-gray-500">(row limit, overwrite completed rows, metric rules)</span>
                </summary>
                <div className="mt-3 space-y-3 border-t border-gray-200 pt-3">
                  <div className="grid items-start gap-4 sm:grid-cols-2">
                    <label className="text-xs font-medium text-gray-700">
                      Optional row limit
                      <input type="number" min="1" max="10000" step="1" placeholder="All matching rows" value={rowLimit} onChange={(event) => setRowLimit(event.target.value)} className={`${input} mt-1`} />
                    </label>
                    <label className="flex items-start gap-2.5 pt-1 text-sm text-gray-700 sm:pt-5">
                      <input type="checkbox" checked={overwrite} onChange={(event) => setOverwrite(event.target.checked)} className="mt-0.5 h-4 w-4 accent-brand-600" />
                      <span>
                        <span className="font-medium block">Re-run completed rows (overwrite)</span>
                        <span className="mt-0.5 block text-xs text-gray-500">Off by default — existing sheet results are preserved.</span>
                      </span>
                    </label>
                  </div>
                  <div className="rounded-lg border border-gray-200 bg-white p-3 text-xs leading-5 text-gray-600">
                    <div className="font-medium text-gray-800">How customers and revenue are counted</div>
                    <p className="mt-1">Customers are counted once across each row&apos;s goal range. Overall deduplicates Online/Offline overlap, so split counts can add up to more than Overall. Revenue is summed across the range. Crocs is offline-only.</p>
                  </div>
                </div>
              </details>
            </fieldset>

            {attemptedPreview && selectionErrors.length > 0 && (
              <ul role="alert" className="mt-3 list-disc space-y-1 rounded-lg border border-red-200 bg-red-50 px-4 py-3 pl-8 text-xs text-red-800">
                {selectionErrors.map((message) => <li key={message}>{message}</li>)}
              </ul>
            )}

            <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
              <span className="text-xs text-gray-500">{channels.length} channel(s) · {brands.length} brand(s)</span>
              <button type="button" className={primary} disabled={locked || !google?.configured} onClick={() => void previewCampaigns()}>
                {pending === 'preview' ? 'Finding campaigns…' : 'Find matching campaigns'}
              </button>
            </div>
            {pollingId && <p className="mt-2.5 text-xs text-amber-800">A run is currently active. Filters are locked until it finishes or is stopped.</p>}
          </section>

          {/* Step 2: Preview & Run (Primary Run CTA lives right inside the Preview card) */}
          {(currentPreview || stalePreview) && (
            <section className={panel} aria-labelledby="preview-heading">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2.5">
                  <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-brand-600 text-xs font-semibold text-white">2</span>
                  <div>
                    <h2 id="preview-heading" className="text-base font-medium text-gray-900">Preview &amp; run</h2>
                    <p className="text-xs text-gray-500">
                      {currentPreview
                        ? `${currentPreview.row_count.toLocaleString()} matching campaign(s) · ${rowLimit ? `processing up to ${effectivePreviewCount.toLocaleString()}` : 'all matching rows will run'}`
                        : 'Filters changed since your last preview.'}
                    </p>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2.5">
                  {stalePreview && <span className="rounded-full border border-amber-200 bg-amber-50 px-3 py-1 text-xs font-medium text-amber-900">Filters changed — click Find again</span>}
                  <button
                    type="button"
                    className={primary}
                    disabled={locked || !ready || Boolean(selectionErrors.length) || !currentPreview?.row_count}
                    onClick={() => void runJob()}
                  >
                    {pending === 'run'
                      ? 'Starting…'
                      : effectivePreviewCount
                        ? `Run attribution (${effectivePreviewCount.toLocaleString()})`
                        : 'Run attribution'}
                  </button>
                </div>
              </div>

              {currentPreview && currentPreview.warnings?.length > 0 && (
                <div className="mt-4 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                  <strong className="font-medium">Input warnings ({currentPreview.warning_sent_date_from} to {currentPreview.warning_sent_date_to})</strong>
                  <ul className="mt-1.5 list-disc space-y-1 pl-5">{currentPreview.warnings.map((warning, index) => <li key={`${index}:${warning}`}>{warning}</li>)}</ul>
                </div>
              )}

              {currentPreview && !currentPreview.row_count && (
                <p className="workspace-empty mt-4 text-sm">No campaigns match these filters. Try adjusting the dates, brands, or channels.</p>
              )}

              {currentPreview && currentPreview.preview.length > 0 && (
                <div className="mt-4 overflow-x-auto rounded-lg border border-gray-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500" role="region" aria-label="Selected campaign preview table" tabIndex={0}>
                  <table className="w-full text-left text-xs tabular-nums">
                    <caption className="sr-only">Campaigns matching the current selection</caption>
                    <thead className="border-b border-gray-200 bg-gray-50/80 text-[11px] uppercase tracking-wider text-gray-500">
                      <tr>
                        {['Row', 'Campaign', 'Brand', 'Channel', 'Type', 'Sent date', 'Goal range'].map((title) => (
                          <th key={title} scope="col" className={`whitespace-nowrap px-3 py-2.5 font-semibold ${title === 'Row' ? 'text-right' : ''}`}>{title}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {currentPreview.preview.map((row) => (
                        <tr key={row.excel_row} className="border-b border-gray-100 last:border-b-0">
                          <td className="px-3 py-2.5 text-right text-gray-500">{row.excel_row}</td>
                          <td className="min-w-48 px-3 py-2.5 font-medium text-gray-900">
                            {row.campaign_name}
                            <div className="mt-0.5 font-mono font-normal text-gray-500">{row.campaign_id}</div>
                          </td>
                          <td className="px-3 py-2.5">{row.brand}</td>
                          <td className="px-3 py-2.5">{row.channel}</td>
                          <td className="px-3 py-2.5">{row.campaign_type}</td>
                          <td className="whitespace-nowrap px-3 py-2.5">{row.sent_date}</td>
                          <td className="whitespace-nowrap px-3 py-2.5">{row.date_range}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          )}

          {/* Step 3: Live Progress & Results (shown when a run is active or selected) */}
          {(selectedJob || selectedId || pollingId) && (
            <section className={panel} aria-labelledby="job-heading">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2.5">
                  <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-brand-600 text-xs font-semibold text-white">3</span>
                  <div>
                    <h2 id="job-heading" className="text-base font-medium text-gray-900">Run progress &amp; results</h2>
                    {selectedJob && (
                      <p className="text-xs text-gray-500">{selectedJob.filename} · {new Date(selectedJob.created_at).toLocaleString()}</p>
                    )}
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  {selectedJob && <StatusBadge value={selectedJob.status} />}
                  {pollingId && (
                    <button
                      type="button"
                      className={`${button} border-red-200 px-3 py-1.5 text-xs text-red-700 hover:bg-red-50`}
                      disabled={Boolean(pending) || requiresRefresh}
                      onClick={() => {
                        if (!window.confirm('Stop this attribution run? Rows already written to the sheet will remain.')) return;
                        void perform('cancel', async () => {
                          const job = await cancelAttributionJob(pollingId);
                          if (live.current) { storeJob(job); setNotice('Run stopped. Completed sheet writes are kept.'); await refreshDashboard(); }
                        });
                      }}
                    >
                      {pending === 'cancel' ? 'Stopping…' : 'Stop run'}
                    </button>
                  )}
                </div>
              </div>

              {pollError && <p role="alert" className="mt-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">{pollError}</p>}
              {selectedId && !selectedJob && <p role="status" className="mt-3 text-sm text-gray-500">Loading run details…</p>}

              {selectedJob && (
                <>
                  <div className="mt-4 flex items-center gap-3">
                    <progress aria-label="Attribution job progress" value={selectedJob.progress} max="100" className="h-2.5 w-full accent-brand-600" />
                    <span className="workspace-number text-xs font-semibold text-gray-700">{selectedJob.progress}%</span>
                  </div>

                  <dl className="mt-4 grid grid-cols-2 gap-2.5 sm:grid-cols-5">
                    {[['Total', selectedJob.total_rows], ['Processed', selectedJob.processed_rows], ['Successful', selectedJob.successful_rows], ['Failed', selectedJob.failed_rows], ['Skipped', selectedJob.skipped_rows]].map(([label, value]) => (
                      <div key={label} className="rounded-lg border border-gray-200 bg-gray-50 p-3">
                        <dt className="text-xs text-gray-500">{label}</dt>
                        <dd className="workspace-number mt-0.5 text-xl font-medium text-gray-900">{Number(value).toLocaleString()}</dd>
                      </div>
                    ))}
                  </dl>

                  {selectedJob.current_row !== null && (
                    <p role="status" className="mt-3 text-xs text-gray-600">
                      Processing sheet row {selectedJob.current_row}{selectedJob.current_brand ? ` · ${selectedJob.current_brand}` : ''}
                    </p>
                  )}
                  {selectedJob.error && <p role="alert" className="mt-3 rounded-lg bg-red-50 p-3 text-sm text-red-800">{selectedJob.error}</p>}

                  <div className="mt-4 flex flex-wrap gap-2.5">
                    <button type="button" className={`${button} text-xs`} disabled={Boolean(pending) || !selectedJob.results.length || isAttributionJobActive(selectedJob.status)} onClick={() => void perform('download', async () => { await downloadAttributionCsv(selectedJob.job_id); }, false)}>
                      {pending === 'download' ? 'Downloading…' : 'Download results CSV'}
                    </button>
                    {selectedJob.failed_rows > 0 && (
                      <button type="button" className={`${button} text-xs`} disabled={locked || !ready || !['completed', 'failed', 'cancelled'].includes(selectedJob.status)} onClick={() => void retryFailed()}>
                        {pending === 'retry' ? 'Retrying…' : `Retry ${selectedJob.failed_rows} failed`}
                      </button>
                    )}
                  </div>

                  {selectedJob.results.length > 0 ? (
                    <div className="mt-4 overflow-x-auto rounded-lg border border-gray-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500" role="region" aria-label="Attribution row results table" tabIndex={0}>
                      <table className="w-full text-left text-xs tabular-nums">
                        <caption className="sr-only">Latest recorded attribution row results</caption>
                        <thead className="border-b border-gray-200 bg-gray-50/80 text-[11px] uppercase tracking-wider text-gray-500">
                          <tr>
                            {['Row', 'Campaign', 'Brand / channel', 'Goal range', 'Status', 'Users (Tot / On / Off)', 'Revenue (Tot / On / Off)', 'Message'].map((title) => (
                              <th key={title} scope="col" className={`whitespace-nowrap px-3 py-2.5 font-semibold ${['Row', 'Users (Tot / On / Off)', 'Revenue (Tot / On / Off)'].includes(title) ? 'text-right' : ''}`}>{title}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {selectedJob.results.map((row) => (
                            <tr key={`${row.excel_row}:${row.campaign_id}`} className="border-b border-gray-100 last:border-b-0">
                              <td className="px-3 py-2.5 text-right text-gray-500">{row.excel_row}</td>
                              <td className="min-w-44 px-3 py-2.5 font-medium text-gray-900">
                                {row.campaign_name}
                                <div className="mt-0.5 font-mono font-normal text-gray-500">{row.campaign_id}</div>
                              </td>
                              <td className="px-3 py-2.5">{row.brand}<div className="mt-0.5 whitespace-nowrap text-gray-500">{row.channel} / {row.campaign_type}</div></td>
                              <td className="whitespace-nowrap px-3 py-2.5">{row.date_range}</td>
                              <td className="px-3 py-2.5"><StatusBadge value={row.status} /></td>
                              <td className="whitespace-nowrap px-3 py-2.5 text-right">{[row.unique_users, row.online_unique_users, row.offline_unique_users].map((value) => value === null ? '—' : value.toLocaleString()).join(' / ')}</td>
                              <td className="whitespace-nowrap px-3 py-2.5 text-right">{[row.total_revenue, row.online_revenue, row.offline_revenue].map((value) => value === null ? '—' : value.toLocaleString(undefined, { maximumFractionDigits: 2 })).join(' / ')}</td>
                              <td className="min-w-48 px-3 py-2.5 text-gray-600">{row.message || '—'}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : (
                    <p className="mt-3 text-xs text-gray-500">No row results recorded yet.</p>
                  )}
                </>
              )}
            </section>
          )}
        </div>
      )}

      {/* TAB 2: RUN HISTORY */}
      {activeTab === 'history' && (
        <section className={panel} aria-labelledby="history-heading">
          <h2 id="history-heading" className="text-base font-medium text-gray-900">Run history</h2>
          <p className="mt-1 text-xs text-gray-500">Latest 30 runs held in worker memory. Server restarts clear history and CSV downloads, but sheet results stay saved.</p>
          {!jobs.length && !loading && !resourceErrors.jobs ? (
            <p className="workspace-empty mt-4 text-sm">No runs recorded yet. Preview and start a run from the Run attribution tab.</p>
          ) : (
            <div className="mt-4 overflow-x-auto rounded-lg border border-gray-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500" role="region" aria-label="Attribution run history table" tabIndex={0}>
              <table className="w-full text-left text-xs tabular-nums">
                <caption className="sr-only">Latest attribution jobs held in worker memory</caption>
                <thead className="border-b border-gray-200 bg-gray-50/80 text-[11px] uppercase tracking-wider text-gray-500">
                  <tr>
                    {['Created', 'Source / job', 'Status', 'Processed', 'Success / failed / skipped', 'Results'].map((title) => (
                      <th key={title} scope="col" className={`whitespace-nowrap px-3 py-2.5 font-semibold ${['Processed', 'Success / failed / skipped'].includes(title) ? 'text-right' : ''}`}>{title}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {jobs.map((job) => (
                    <tr key={job.job_id} className={`border-b border-gray-100 last:border-b-0 ${selectedId === job.job_id ? 'bg-brand-50/40' : ''}`}>
                      <td className="whitespace-nowrap px-3 py-2.5">{new Date(job.created_at).toLocaleString()}</td>
                      <td className="px-3 py-2.5">
                        {job.filename}
                        <div className="mt-0.5 font-mono text-gray-500">{job.job_id.slice(0, 8)}</div>
                      </td>
                      <td className="px-3 py-2.5"><StatusBadge value={job.status} /></td>
                      <td className="px-3 py-2.5 text-right">{job.processed_rows} / {job.total_rows}</td>
                      <td className="px-3 py-2.5 text-right">{job.successful_rows} / {job.failed_rows} / {job.skipped_rows}</td>
                      <td className="px-3 py-2.5">
                        <button
                          type="button"
                          className={`${button} px-2.5 py-1 text-xs`}
                          disabled={Boolean(pending) || Boolean(pollingId && pollingId !== job.job_id)}
                          onClick={() => { selectJob(job.job_id); setJobRefresh((old) => old + 1); setActiveTab('run'); }}
                        >
                          View results
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {/* TAB 3: ADMIN SETUP */}
      {isAdmin && activeTab === 'setup' && (
        <section className={panel} aria-labelledby="setup-heading">
          <h2 id="setup-heading" className="text-base font-medium text-gray-900">Admin setup</h2>
          <p className="mt-1 text-xs text-gray-500">Apparel-only Google Sheet and MoEngage report mappings. Changes require reconnecting the sheet.</p>
          <div className="mt-5 grid gap-6 md:grid-cols-2">
            <div className="min-w-0 space-y-4 rounded-lg border border-gray-200 p-4">
              <label className="block text-sm font-medium text-gray-700">Approved Google sheet URL<input value={setupUrl} onChange={(event) => setSetupUrl(event.target.value)} disabled={locked} className={`${input} mt-1`} /></label>
              <label className="block text-sm font-medium text-gray-700">Worksheet title<input value={setupWorksheet} onChange={(event) => setSetupWorksheet(event.target.value)} disabled={locked} className={`${input} mt-1`} /></label>
              <label className="block text-sm font-medium text-gray-700">Apparel workspace mappings<textarea value={reportJson} onChange={(event) => setReportJson(event.target.value)} disabled={locked} rows={10} spellCheck={false} className={`${input} mt-1 font-mono text-xs`} /></label>
              <button type="button" className={primary} disabled={locked || !setup} onClick={() => void saveSetup()}>{pending === 'setup' ? 'Saving…' : 'Save approved setup'}</button>
            </div>
            <div className="space-y-5">
              <div className="space-y-3 rounded-lg border border-gray-200 p-4">
                <h3 className="font-medium text-gray-900">Google service account</h3>
                <p className="break-all text-xs text-gray-600">{google?.service_account_email || 'No service account configured'}. Share the approved sheet with this account as Editor.</p>
                <label className="block text-sm font-medium text-gray-700">Google service-account JSON<input type="file" accept=".json,application/json" disabled={locked} onChange={(event) => setCredential(event.target.files?.[0] || null)} className={`${input} mt-2 block file:mr-3 file:rounded-md file:border-0 file:bg-gray-100 file:px-3 file:py-1 file:text-xs file:text-gray-700`} /></label>
                <button type="button" className={button} disabled={locked || !credential} onClick={() => void perform('credentials', async () => {
                  if (!credential) return;
                  await uploadAttributionGoogleKey(credential);
                  if (live.current) { setCredential(null); setConnection(null); connectionRef.current = null; setPreview(null); }
                  await refreshDashboard();
                })}>{pending === 'credentials' ? 'Installing…' : 'Install Google key'}</button>
              </div>
              <div className="space-y-2 rounded-lg border border-gray-200 p-4">
                <h3 className="font-medium text-gray-900">Apparel MoEngage session</h3>
                <p className="text-xs text-gray-500">Use Apparel Auth Sync or update the bearer token, refresh token, and cookie in Settings → MoEngage.</p>
                <Link href="/settings" className="inline-block text-xs font-medium text-indigo-700 hover:underline">Open Apparel settings →</Link>
              </div>
              <p className="text-xs text-amber-800">Crocs is offline-only: Offline rows use all purchases; Overall rows have zero Online metrics and all purchases Offline.</p>
            </div>
          </div>
        </section>
      )}
    </div>
  );
}
