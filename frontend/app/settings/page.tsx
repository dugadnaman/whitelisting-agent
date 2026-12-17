'use client';

import { useState, useEffect, useRef } from 'react';
import { createAccount, deleteAccount, fetchTeam, inviteColleague, fetchMoEngageCredentials, saveMoEngageCredentials, testMoEngageConnection, canAccessAccount, authorizedAccount, accountOrganization, fetchAccessRequests, approveAccessRequest } from '@/lib/api';
import type { AccountItem, AuthUser, RequestedTenant, Channel } from '@/lib/api';
import { useApp } from '@/lib/context';
import { destinationAccountLabel } from '@/lib/destination';
import { clearTabState, setTabState } from '@/lib/tab-state';
import KarixAuthSync from '@/components/KarixAuthSync';
import { SmsDltSessionForm } from '@/components/sms-dlt';
import { FocusedConnectionSetup } from '@/components/connection-workflow';

type Banner = { type: 'success' | 'error'; message: string } | null;

export default function SettingsPage() {
  const [setup, setSetup] = useState<{ account: string; channel: Channel } | false | null>(null);
  useEffect(() => {
    const query = new URLSearchParams(window.location.search);
    const account = query.get('account');
    const channel = query.get('channel');
    if (query.get('connect') === '1' && account && (channel === 'whatsapp' || channel === 'rcs' || channel === 'sms')) {
      setSetup({ account, channel });
    } else {
      setSetup(false);
    }
  }, []);
  if (setup === null) return <p role="status">Loading connection setup…</p>;
  return setup ? <FocusedConnectionSetup key={`${setup.account}:${setup.channel}`} {...setup} /> : <FullSettingsPage />;
}

function FullSettingsPage() {
  const {
    account: selectedAccount,
    channel: selectedChannel,
    setDestination,
    user: currentOperator,
    currentUser,
    accounts,
    refreshAccounts,
    getAccountLabel,
    isTenantLocked,
  } = useApp();
  const hasAccountAccess = canAccessAccount(currentUser, selectedAccount);
  const isAssigned = selectedAccount !== 'all' && hasAccountAccess;
  const teamTenant = currentUser?.role === 'superadmin'
    ? (isAssigned ? selectedAccount : undefined)
    : currentUser?.tenant_id;
  const canManageTeam = Boolean(currentUser && (currentUser.role === 'admin' || currentUser.role === 'superadmin'));

  // New Account Modal state
  const [showAddModal, setShowAddModal] = useState(false);
  const [newAccountName, setNewAccountName] = useState('');
  const [newAccountId, setNewAccountId] = useState('');
  const [creatingAccount, setCreatingAccount] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [accountToDelete, setAccountToDelete] = useState<{ id: string; name: string } | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [showMoEngage, setShowMoEngage] = useState(false);
  const [smsSessionDirty, setSmsSessionDirty] = useState(false);
  const [syncRevision, setSyncRevision] = useState(0);
  const settingsScope = `${currentUser?.id}:${currentUser?.tenant_id}:${currentUser?.role}:${selectedAccount}:${selectedChannel}:${showMoEngage ? 'moengage' : 'karix'}`;
  const currentSettingsScope = useRef(settingsScope);
  currentSettingsScope.current = settingsScope;
  useEffect(() => {
    setSmsSessionDirty(false);
    setBanner(null);
  }, [settingsScope, syncRevision]);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [banner, setBanner] = useState<Banner>(null);

  // MoEngage form state
  const [moeBearerToken, setMoeBearerToken] = useState('');
  const [moeRefreshToken, setMoeRefreshToken] = useState('');
  const [moeCookie, setMoeCookie] = useState('');
  const [moeBaseUrl, setMoeBaseUrl] = useState('');
  const [moeSenderId, setMoeSenderId] = useState('');
  const [moeWorkspaceId, setMoeWorkspaceId] = useState('');
  const [manualMoeSession, setManualMoeSession] = useState(false);
  const savedMoeFields = useRef<Record<string, string>>({});
  const [moeLoadedScope, setMoeLoadedScope] = useState('');
  // Load MoEngage credentials for the selected account
  useEffect(() => {
    savedMoeFields.current = {};
    setManualMoeSession(false);
    setMoeBearerToken('');
    setMoeRefreshToken('');
    setMoeCookie('');
    setMoeBaseUrl('');
    setMoeWorkspaceId('');
    setMoeSenderId('');
    setMoeLoadedScope('');
    if (!isAssigned) return;
    let ignore = false;
    async function loadMoEngage() {
      try {
        const creds = await fetchMoEngageCredentials(selectedAccount);
        if (ignore) return;
        // Renewable credentials remain server-side; only an explicit new snapshot may replace them.
        setMoeBaseUrl(creds.base_url || '');
        setMoeSenderId(creds.sender_id || '');
        setMoeWorkspaceId(creds.workspace_id || '');
        savedMoeFields.current = { base_url: creds.base_url || '', workspace_id: creds.workspace_id || '', sender_id: creds.sender_id || '' };
        setMoeLoadedScope(settingsScope);
      } catch {
        if (!ignore) setBanner({ type: 'error', message: 'Could not load MoEngage settings for this account. Retry after checking your access and connection.' });
      }
    }
    loadMoEngage();
    return () => { ignore = true; };
  }, [selectedAccount, isAssigned, settingsScope, syncRevision]);

  // Team Directory state
  const [teamMembers, setTeamMembers] = useState<AuthUser[]>([]);
  const [loadingTeam, setLoadingTeam] = useState(false);
  const [showInviteModal, setShowInviteModal] = useState(false);
  const [inviteName, setInviteName] = useState('');
  const [inviteEmail, setInviteEmail] = useState('');
  const [invitePassword, setInvitePassword] = useState('');
  const [inviteRole, setInviteRole] = useState('operator');
  const [inviting, setInviting] = useState(false);
  const [pendingRequests, setPendingRequests] = useState<AuthUser[]>([]);
  const [loadingRequests, setLoadingRequests] = useState(false);
  const [requestError, setRequestError] = useState<string | null>(null);
  const [approvingUserId, setApprovingUserId] = useState<string | null>(null);
  const [requestFilter, setRequestFilter] = useState<RequestedTenant | ''>(() => {
    const organization = accountOrganization(selectedAccount);
    return organization === 'bajaj' || organization === 'tata' || organization === 'apparel' ? organization : '';
  });
  const canApprove = canManageTeam && Boolean(currentUser?.role === 'superadmin' || (
    currentUser && ['bajaj', 'tata', 'apparel'].includes(currentUser.tenant_id)
  ));
  const requestTenant = currentUser?.role === 'superadmin' ? requestFilter || undefined : currentUser?.tenant_id as RequestedTenant | undefined;

  useEffect(() => {
    if (!canApprove) {
      setPendingRequests([]);
      return;
    }
    let ignore = false;
    setLoadingRequests(true);
    setPendingRequests([]);
    setRequestError(null);
    fetchAccessRequests(requestTenant)
      .then((requests) => { if (!ignore) setPendingRequests(requests); })
      .catch((err) => { if (!ignore) setRequestError(err instanceof Error ? err.message : String(err)); })
      .finally(() => { if (!ignore) setLoadingRequests(false); });
    return () => { ignore = true; };
  }, [canApprove, requestTenant]);

  async function handleApprove(applicant: AuthUser) {
    setApprovingUserId(applicant.id);
    setRequestError(null);
    try {
      const approved = await approveAccessRequest(applicant.id);
      setPendingRequests((requests) => requests.filter((request) => request.id !== applicant.id));
      if (approved.tenant_id === teamTenant) {
        setTeamMembers((members) => [...members.filter((member) => member.id !== approved.id), approved]);
      }
      setBanner({ type: 'success', message: `Approved ${approved.name || approved.email} for ${getAccountLabel(approved.tenant_id)} as an operator.` });
    } catch (err) {
      setRequestError(err instanceof Error ? err.message : String(err));
    } finally {
      setApprovingUserId(null);
    }
  }

  useEffect(() => {
    if (!hasAccountAccess) return;
    let ignore = false;

    async function loadTeam() {
      setLoadingTeam(true);
      try {
        const team = await fetchTeam(teamTenant);
        if (!ignore) setTeamMembers(team || []);
      } catch {
        if (!ignore) setTeamMembers([]);
      } finally {
        if (!ignore) setLoadingTeam(false);
      }
    }

    loadTeam();
    return () => {
      ignore = true;
    };
  }, [selectedAccount, selectedChannel, teamTenant, isAssigned, hasAccountAccess, settingsScope, syncRevision]);
  const isWhatsApp = selectedChannel === 'whatsapp';
  const isSms = selectedChannel === 'sms';
  function changedFields(values: Record<string, string>, saved: Record<string, string>) {
    return Object.fromEntries(Object.entries(values).filter(([key, value]) => value.trim() && value.trim() !== (saved[key] || '').trim()).map(([key, value]) => [key, value.trim()]));
  }
  const hasUnsavedSettings = isAssigned && (
    (!showMoEngage && isSms && smsSessionDirty) ||
    (showMoEngage && moeLoadedScope === settingsScope && (
      manualMoeSession || Object.entries({ base_url: moeBaseUrl, workspace_id: moeWorkspaceId, sender_id: moeSenderId }).some(([key, value]) => value.trim() !== (savedMoeFields.current[key] || '').trim())
    ))
  );
  useEffect(() => {
    setTabState('settings_unsaved', hasUnsavedSettings);
  }, [hasUnsavedSettings]);
  useEffect(() => () => clearTabState('settings_unsaved'), []);
  function showConnection(moengage: boolean) {
    if (moengage === showMoEngage) return;
    if (hasUnsavedSettings && !window.confirm('Discard unsaved connection edits? Saved sessions and your whitelisting destination will not change.')) return;
    setShowMoEngage(moengage);
    setBanner(null);
  }

  const accountTitle = destinationAccountLabel(selectedAccount, getAccountLabel(selectedAccount));
  const channelTitle = isWhatsApp ? 'WhatsApp' : isSms ? 'SMS' : 'RCS';
  const selectedAccountItem = accounts.find((a) => a.id === selectedAccount);
  const isCustomAccount = selectedAccountItem && !selectedAccountItem.is_builtin;
  async function handleCreateAccount(e: React.FormEvent) {
    e.preventDefault();
    if (!newAccountName.trim()) return;
    setCreatingAccount(true);
    setCreateError(null);
    try {
      const created = await createAccount(
        newAccountName.trim(),
        newAccountId.trim() || undefined,
        currentOperator
      );
      await refreshAccounts();
      const switched = setDestination(created.id, selectedChannel);
      setShowAddModal(false);
      setNewAccountName('');
      setNewAccountId('');
      setBanner({ type: 'success', message: `Account "${created.name}" created.${switched ? ' Configure its connection below.' : ' Choose it in Whitelisting for when you are ready to configure its connection.'}` });
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : 'Failed to create account');
    } finally {
      setCreatingAccount(false);
    }
  }

  async function handleConfirmDelete() {
    if (!accountToDelete) return;
    const accId = accountToDelete.id;
    const accName = accountToDelete.name;
    setDeleting(true);
    try {
      if (selectedAccount === accId && currentUser) {
        const preferred = authorizedAccount(currentUser, null);
        const fallback = preferred !== accId && canAccessAccount(currentUser, preferred)
          ? preferred
          : accounts.find((item) => item.id !== accId && canAccessAccount(currentUser, item.id))?.id;
        if (!fallback) throw new Error('No authorized destination is available. This account cannot be deleted while it is selected.');
        if (!setDestination(fallback, fallback === 'apparel' ? 'rcs' : selectedChannel)) return;
      }
      try {
        localStorage.removeItem(`karix_creds_${accId}_whatsapp`);
        localStorage.removeItem(`karix_creds_${accId}_rcs`);
        localStorage.removeItem(`karix_creds_${accId}_sms`);
        const stored = localStorage.getItem('karix_custom_accounts');
        if (stored) {
          const arr: AccountItem[] = JSON.parse(stored);
          const filtered = arr.filter((a) => a.id !== accId);
          localStorage.setItem('karix_custom_accounts', JSON.stringify(filtered));
        }
      } catch {}
      await deleteAccount(accId, currentOperator);
      await refreshAccounts();
      setAccountToDelete(null);
      setBanner({ type: 'success', message: `Account "${accName}" deleted.` });
    } catch (err) {
      setBanner({
        type: 'error',
        message: err instanceof Error ? err.message : 'Failed to delete account',
      });
    } finally {
      setDeleting(false);
    }
  }


  function moengageDraft() {
    if (!isAssigned || moeLoadedScope !== settingsScope) throw new Error('Wait for MoEngage settings to load for this account.');
    if (manualMoeSession && (!moeBearerToken.trim() || !moeRefreshToken.trim() || !moeCookie.trim())) {
      throw new Error('A manual MoEngage override requires Bearer Token, Refresh Token, and Cookie from one request. Supply all three or cancel the override.');
    }
    const metadata = changedFields({ base_url: moeBaseUrl, workspace_id: moeWorkspaceId, sender_id: moeSenderId }, savedMoeFields.current);
    if (manualMoeSession && Object.keys(metadata).length) {
      throw new Error('Save workspace metadata first with manual override off. Then connect the extension or enter a new complete session for that configured workspace.');
    }
    return { ...metadata, ...(manualMoeSession ? { bearer_token: moeBearerToken.trim(), refresh_token: moeRefreshToken.trim(), cookie: moeCookie.trim() } : {}) };
  }

  async function handleSaveMoEngage() {
    setSaving(true);
    setBanner(null);
    try {
      const draft = moengageDraft();
      await saveMoEngageCredentials(selectedAccount, draft);
      if (currentSettingsScope.current !== settingsScope) return;
      savedMoeFields.current = { base_url: moeBaseUrl.trim(), workspace_id: moeWorkspaceId.trim(), sender_id: moeSenderId.trim() };
      setManualMoeSession(false);
      setMoeBearerToken('');
      setMoeRefreshToken('');
      setMoeCookie('');
      setSyncRevision((revision) => revision + 1);
      setBanner({
        type: 'success',
        message: `MoEngage settings saved for ${accountTitle}.`,
      });
    } catch (err) {
      if (currentSettingsScope.current !== settingsScope) return;
      setBanner({
        type: 'error',
        message: err instanceof Error ? err.message : 'Failed to save MoEngage credentials',
      });
    } finally {
      setSaving(false);
    }
  }

  async function handleTestMoEngage() {
    setTesting(true);
    setBanner(null);
    try {
      const res = await testMoEngageConnection(selectedAccount, moengageDraft());
      if (currentSettingsScope.current !== settingsScope) return;
      if (res.ok) {
        setBanner({
          type: 'success',
          message: res.template_count === undefined
            ? `MoEngage session verified for ${accountTitle}.`
            : `MoEngage connection verified for ${accountTitle} — ${res.template_count} templates accessible live in MoEngage.`,
        });
      } else {
        setBanner({
          type: 'error',
          message: res.error || 'MoEngage connection test failed.',
        });
      }
    } catch (err) {
      if (currentSettingsScope.current !== settingsScope) return;
      setBanner({
        type: 'error',
        message: err instanceof Error ? err.message : 'MoEngage connection test failed',
      });
    } finally {
      setTesting(false);
    }
  }

  if (!hasAccountAccess) {
    return (
      <div className="workspace-page space-y-6">
        <h1 className="workspace-heading">Account settings</h1>
        <div className="workspace-panel p-6 space-y-2">
          <p className="text-sm font-medium text-gray-900">{currentUser?.name}</p>
          <p className="text-sm text-gray-600">{currentUser?.email}</p>
          <p className="text-sm text-gray-600">Organization: {getAccountLabel(currentUser?.tenant_id)}</p>
          <p className="text-sm text-gray-500">Your account is pending administrator approval before you can access organization workspaces and credentials.</p>
        </div>
      </div>
    );
  }

  return (
    <div className="workspace-page min-w-0 space-y-6">
      {/* Page Header */}
      <div className="flex flex-wrap items-baseline justify-between gap-3 pb-4 border-b border-gray-200">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <h1 className="workspace-heading">Settings</h1>
          <span className="text-[13px] text-gray-500">{accountTitle} · {channelTitle}</span>
        </div>
      </div>
      {banner && (
        <div role={banner.type === 'error' ? 'alert' : 'status'} className={`flex items-start gap-3 rounded-xl border p-4 text-sm ${banner.type === 'error' ? 'border-red-200 bg-red-50 text-red-800' : 'border-emerald-200 bg-emerald-50 text-emerald-800'}`}>
          <p className="min-w-0 flex-1 break-words">{banner.message}</p>
          <button type="button" onClick={() => setBanner(null)} aria-label="Dismiss notification" className="workspace-button shrink-0">Dismiss</button>
        </div>
      )}

      {!isAssigned ? (
        <div className="rounded-xl border border-gray-200 bg-gray-50 p-5 text-sm text-gray-700">
          Select a specific account in the sidebar to manage its connections.
        </div>
      ) : (
        <div className="flex flex-wrap gap-2 rounded-xl border border-gray-200 bg-white p-1.5 w-fit">
          <button type="button" aria-pressed={!showMoEngage} onClick={() => showConnection(false)} className={`rounded-lg px-3.5 py-1.5 text-sm font-medium transition-colors ${!showMoEngage ? 'bg-gray-900 text-white' : 'text-gray-600 hover:bg-gray-100'}`}>
            {isSms ? 'VILPOWER · SMS DLT' : `Karix · ${channelTitle}`}
          </button>
          <button type="button" aria-pressed={showMoEngage} onClick={() => showConnection(true)} className={`rounded-lg px-3.5 py-1.5 text-sm font-medium transition-colors ${showMoEngage ? 'bg-gray-900 text-white' : 'text-gray-600 hover:bg-gray-100'}`}>
            MoEngage
          </button>
        </div>
      )}

      {isAssigned && <>

      {/* Credential Form Card */}
      <div className="min-w-0 rounded-xl border border-gray-200 bg-white p-4 sm:p-5 space-y-5">
        {hasUnsavedSettings && <p role="status" className="text-sm font-medium text-amber-800">Unsaved connection changes.</p>}
        {showMoEngage && moeLoadedScope !== settingsScope && banner?.type !== 'error' && (
          <p role="status" className="text-sm text-gray-600">Loading saved settings for this account… Connection actions will be available when loading completes.</p>
        )}
        {isAssigned && currentUser && (!isSms || showMoEngage) && (
          <KarixAuthSync key={`${settingsScope}:${syncRevision}`} account={selectedAccount} integration={showMoEngage ? 'moengage' : selectedChannel} />
        )}
        {showMoEngage ? (
          <>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div>
                <label htmlFor="moe_base_url" className="block text-sm font-medium text-gray-700  mb-1">
                  MoEngage dashboard URL
                </label>
                <input
                  id="moe_base_url"
                  type="text"
                  value={moeBaseUrl}
                  onChange={(e) => setMoeBaseUrl(e.target.value)}
                  placeholder="https://dashboard-XX.moengage.com"
                  className="workspace-input w-full font-mono"
                />
              </div>
              <div>
                <label htmlFor="moe_sender_id" className="block text-sm font-medium text-gray-700 mb-1">
                  Sender profile ID
                </label>
                <input
                  id="moe_sender_id"
                  type="text"
                  value={moeSenderId}
                  onChange={(e) => setMoeSenderId(e.target.value)}
                  placeholder="Karix Bot / Sender ID (e.g. P7hzkqCcW3x96I6T)"
                  className="workspace-input w-full font-mono"
                />
              </div>
              <div className="sm:col-span-2">
                <label htmlFor="moe_workspace_id" className="block text-sm font-medium text-gray-700 mb-1">Internal workspace ID</label>
                <input id="moe_workspace_id" type="text" value={moeWorkspaceId} onChange={(event) => setMoeWorkspaceId(event.target.value)} placeholder="24-character alphanumeric ID" className="workspace-input w-full font-mono" />
              </div>
            </div>
            <label className="flex items-center gap-2 text-sm font-medium text-gray-700">
              <input type="checkbox" checked={manualMoeSession} onChange={(event) => {
                setManualMoeSession(event.target.checked);
                setMoeBearerToken('');
                setMoeRefreshToken('');
                setMoeCookie('');
              }} />
              Manual session override
            </label>
            {manualMoeSession && <>

            <div>
              <label htmlFor="moe_bearer_token" className="block text-sm font-medium text-gray-700 mb-1">
                Bearer token
              </label>
              <input
                id="moe_bearer_token"
                type="password"
                value={moeBearerToken}
                autoComplete="off"
                onChange={(event) => setMoeBearerToken(event.target.value)}
                placeholder="Authorization: Bearer <JWT>"
                className="workspace-input w-full font-mono"
              />
            </div>

            <div>
              <label htmlFor="moe_refresh_token" className="block text-sm font-medium text-gray-700 mb-1">
                Refresh token
              </label>
              <input
                id="moe_refresh_token"
                type="password"
                autoComplete="off"
                value={moeRefreshToken}
                onChange={(event) => setMoeRefreshToken(event.target.value)}
                placeholder="refreshtoken header"
                className="workspace-input w-full font-mono"
              />
            </div>

            <div>
              <label htmlFor="moe_cookie" className="block text-sm font-medium text-gray-700 mb-1">
                Session cookie
              </label>
              <input
                id="moe_cookie"
                type="password"
                value={moeCookie}
                autoComplete="off"
                onChange={(event) => setMoeCookie(event.target.value)}
                placeholder="Cookie header"
                className="workspace-input w-full font-mono"
              />
            </div>
            </>}

            <div className="flex items-center justify-end gap-3 pt-4 border-t border-gray-100">
              <button
                type="button"
                onClick={handleTestMoEngage}
                disabled={testing || saving || !isAssigned || moeLoadedScope !== settingsScope}
                className="px-4 py-2 bg-gray-100 hover:bg-gray-200 text-gray-700 text-sm font-medium rounded-lg transition-colors disabled:opacity-50"
              >
                {testing ? 'Testing...' : 'Test connection'}
              </button>
              <button
                type="button"
                onClick={handleSaveMoEngage}
                disabled={saving || testing || !isAssigned || moeLoadedScope !== settingsScope}
                className="workspace-button-primary disabled:opacity-50"
              >
                {saving ? 'Saving...' : 'Save'}
              </button>
            </div>
          </>
        ) : isSms ? (
          <SmsDltSessionForm key={settingsScope} account={selectedAccount} onDirty={setSmsSessionDirty} />
        ) : null}
      </div>
      </>}
      <details className="rounded-2xl border border-gray-200 bg-white p-6">
        <summary className="cursor-pointer text-sm font-medium text-gray-900">Team &amp; administration</summary>
        <div className="pt-5 space-y-4">
        {!isTenantLocked && (
          <button
            onClick={() => {
              setShowAddModal(true);
              setCreateError(null);
            }}
            className="inline-flex items-center gap-2 px-4 py-2 bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-medium rounded-lg shadow-sm transition-colors self-start sm:self-auto"
          >
            <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M12 4v16m8-8H4" />
            </svg>
            Add account
          </button>
        )}
          {!isTenantLocked && isCustomAccount && selectedAccountItem && (
            <button type="button" onClick={() => setAccountToDelete({ id: selectedAccountItem.id, name: selectedAccountItem.name })} className="rounded-lg border border-red-200 px-4 py-2 text-sm font-medium text-red-700 hover:bg-red-50">
              Delete {accountTitle} account
            </button>
          )}
          <div className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-gray-100">
          <div>
            <h3 className="text-sm font-medium text-gray-900 flex items-center gap-2">
              <span>Team</span>
              <span className="text-xs font-mono font-normal text-gray-500">
                {teamMembers.length}
              </span>
            </h3>
          </div>
          {canManageTeam && Boolean(teamTenant) && (
            <button
              type="button"
              onClick={() => setShowInviteModal(true)}
              className="px-4 py-1.5 bg-indigo-600 hover:bg-indigo-700 text-white rounded-lg text-sm font-medium shadow-2xs transition-colors flex items-center gap-2"
            >
              <span>Add colleague</span>
            </button>
          )}
        </div>

        {loadingTeam ? (
          <div className="py-6 text-center text-sm text-gray-500">Loading team members...</div>
        ) : teamMembers.length === 0 ? (
          <div className="py-6 text-center text-sm text-gray-500">No team members registered yet for this organization.</div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
            {teamMembers.map((member) => (
              <div
                key={member.id || member.email}
                className="p-4 rounded-xl border border-gray-200 bg-gray-50/50 flex items-start gap-3 hover:bg-white hover:border-gray-300 transition-colors"
              >
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <h4 className="text-sm font-medium text-gray-900 truncate">{member.name}</h4>
                    <span
                      className="px-2 py-1 rounded text-sm font-mono text-gray-600 bg-gray-100"
                    >
                      {member.role || 'Operator'}
                    </span>
                  </div>
                  <p className="text-sm text-gray-500 font-mono truncate">{member.email}</p>
                  <div className="mt-1 flex flex-wrap items-center justify-between gap-3 text-sm text-gray-500">
                    <span className="font-medium text-gray-600">{getAccountLabel(member.tenant_id)}</span>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}

        {canApprove && (
          <section className="border-t border-gray-100 pt-4 space-y-3" aria-labelledby="access-requests-heading">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h4 id="access-requests-heading" className="text-sm font-medium text-gray-900">Pending access requests</h4>
                <p className="text-sm text-gray-500">Approval grants operator access only to the requested organization.</p>
              </div>
              {currentUser?.role === 'superadmin' && (
                <div>
                  <label htmlFor="access-request-filter" className="block text-sm font-medium text-gray-600 mb-1">Requested organization</label>
                  <select id="access-request-filter" value={requestFilter} disabled={Boolean(approvingUserId)} onChange={(e) => setRequestFilter(e.target.value as RequestedTenant | '')} className="rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm">
                    <option value="">All organizations</option>
                    <option value="bajaj">Bajaj Finserv</option>
                    <option value="tata">Tata Capital</option>
                    <option value="apparel">Apparel</option>
                  </select>
                </div>
              )}
            </div>
            {requestError && <p role="alert" className="text-sm text-red-700">{requestError}</p>}
            {loadingRequests ? (
              <p role="status" className="py-3 text-sm text-gray-500">Loading access requests...</p>
            ) : pendingRequests.length === 0 ? (
              <p className="py-3 text-sm text-gray-500">No pending requests for {requestTenant ? getAccountLabel(requestTenant) : 'any organization'}.</p>
            ) : (
              <div className="space-y-2">
                {pendingRequests.map((applicant) => (
                  <div key={applicant.id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-gray-200 bg-gray-50/50 p-3">
                    <div className="min-w-0">
                      <p className="text-sm font-medium text-gray-900">{applicant.name}</p>
                      <p className="text-sm text-gray-600 break-all">{applicant.email}</p>
                      <p className="text-sm text-gray-700 mt-1">Requested: {getAccountLabel(applicant.requested_tenant_id || '')}</p>
                    </div>
                    <button type="button" disabled={Boolean(approvingUserId)} onClick={() => handleApprove(applicant)} aria-label={`Approve ${applicant.name || applicant.email} for ${getAccountLabel(applicant.requested_tenant_id || '')}`} className="rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:bg-indigo-300 px-4 py-2 text-sm font-medium text-white">
                      {approvingUserId === applicant.id ? 'Approving...' : 'Approve'}
                    </button>
                  </div>
                ))}
              </div>
            )}
          </section>
        )}
      </div>
        </div>
      </details>

      {/* Invite Modal */}
      {showInviteModal && canManageTeam && teamTenant && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center p-4 z-50">
          <div role="dialog" aria-modal="true" aria-label="Add team colleague" className="bg-white rounded-xl max-h-[90dvh] overflow-y-auto max-w-md w-full p-6 shadow-sm border border-gray-100 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h3 className="text-base font-medium text-gray-900">Add colleague</h3>
              <button type="button" aria-label="Close colleague dialog" onClick={() => setShowInviteModal(false)} className="text-gray-500 hover:text-gray-600 font-medium">
                &times;
              </button>
            </div>
            <p className="text-sm text-gray-500">
              Create a new user account for {getAccountLabel(teamTenant || selectedAccount)}. Share the initial password securely.
            </p>
            {banner?.type === 'error' && <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">{banner.message}</p>}
            <form
              onSubmit={async (e) => {
                e.preventDefault();
                if (!canManageTeam || !teamTenant) return;
                setInviting(true);
                try {
                  await inviteColleague(inviteEmail.trim(), invitePassword, inviteName.trim(), inviteRole, teamTenant);
                  setShowInviteModal(false);
                  const nameSaved = inviteName.trim();
                  setInviteName('');
                  setInviteEmail('');
                  setInvitePassword('');
                  const team = await fetchTeam(teamTenant);
                  setTeamMembers(team || []);
                  setBanner({ type: 'success', message: `Added ${nameSaved} to ${getAccountLabel(teamTenant || selectedAccount)}.` });
                } catch (err) {
                  setBanner({ type: 'error', message: err instanceof Error ? err.message : String(err) });
                } finally {
                  setInviting(false);
                }
              }}
              className="space-y-3"
            >
              <div>
                <label htmlFor="invite-name" className="block text-sm font-medium text-gray-700  mb-1">
                  Full name <span className="text-red-500">*</span>
                </label>
                <input id="invite-name"
                  type="text"
                  required
                  placeholder="e.g. Rahul Sharma"
                  value={inviteName}
                  onChange={(e) => setInviteName(e.target.value)}
                  className="workspace-input w-full"
                />
              </div>
              <div>
                <label htmlFor="invite-email" className="block text-sm font-medium text-gray-700  mb-1">
                  Work email <span className="text-red-500">*</span>
                </label>
                <input id="invite-email"
                  type="email"
                  required
                  placeholder="e.g. rahul@attributics.com"
                  value={inviteEmail}
                  onChange={(e) => setInviteEmail(e.target.value)}
                  className="workspace-input w-full"
                />
              </div>
              <div>
                <label htmlFor="invite-password" className="block text-sm font-medium text-gray-700  mb-1">
                  Initial password <span className="text-red-500">*</span>
                </label>
                <input id="invite-password"
                  type="password"
                  required
                  minLength={12}
                  autoComplete="new-password"
                  placeholder="At least 12 characters (maximum 72 UTF-8 bytes)"
                  value={invitePassword}
                  onChange={(e) => setInvitePassword(e.target.value)}
                  className="workspace-input w-full"
                />
              </div>
              <div>
                <label htmlFor="invite-role" className="block text-sm font-medium text-gray-700  mb-1">
                  Role
                </label>
                <select id="invite-role"
                  value={inviteRole}
                  onChange={(e) => setInviteRole(e.target.value)}
                  className="workspace-input w-full"
                >
                  <option value="operator">Operator (preview, submit, poll)</option>
                  <option value="admin">Admin (manage team and credentials)</option>
                </select>
              </div>
              <div className="flex items-center justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setShowInviteModal(false)}
                  className="px-4 py-2 text-sm text-gray-600 hover:bg-gray-100 rounded-lg"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={inviting}
                  className="px-4 py-2 bg-indigo-600 hover:bg-indigo-700 disabled:bg-indigo-300 text-white rounded-lg text-sm font-medium"
                >
                  {inviting ? 'Creating...' : 'Create account'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}


      {/* Add Account Modal */}
      {showAddModal && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center p-4 z-50">
          <div role="dialog" aria-modal="true" aria-label="Add client account" className="bg-white rounded-xl max-h-[90dvh] overflow-y-auto max-w-md w-full p-6 shadow-sm border border-gray-100 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h3 className="text-base font-medium text-gray-900">Add client account</h3>
              <button
                type="button"
                aria-label="Close account dialog"
                onClick={() => setShowAddModal(false)}
                className="text-gray-500 hover:text-gray-600 font-medium"
              >
                &times;
              </button>
            </div>

            <p className="text-sm text-gray-500">
              Create a new client environment (e.g. Kotak Mahindra, HDFC Bank, Axis, Groww). Each account maintains its own isolated credentials and template logs.
            </p>

            <form onSubmit={handleCreateAccount} className="space-y-4">
              <div>
                <label htmlFor="account-name" className="block text-sm font-medium text-gray-700  mb-1">
                  Account display name <span className="text-red-500">*</span>
                </label>
                <input id="account-name"
                  type="text"
                  required
                  placeholder="e.g. Kotak Mahindra Bank"
                  value={newAccountName}
                  onChange={(e) => setNewAccountName(e.target.value)}
                  className="workspace-input w-full"
                />
              </div>

              <div>
                <label htmlFor="account-slug" className="block text-sm font-medium text-gray-700  mb-1">
                  Account identifier <span className="text-gray-500 font-normal">(optional)</span>
                </label>
                <input id="account-slug"
                  type="text"
                  placeholder="e.g. kotak (auto-generated if empty)"
                  value={newAccountId}
                  onChange={(e) => setNewAccountId(e.target.value)}
                  className="workspace-input w-full font-mono"
                />
              </div>

              {createError && (
                <div role="alert" className="p-3 bg-red-50 border border-red-200 text-red-700 text-sm rounded-lg">
                  {createError}
                </div>
              )}

              <div className="flex items-center justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setShowAddModal(false)}
                  className="px-4 py-2 bg-gray-100 hover:bg-gray-200 text-gray-700 text-sm font-medium rounded-lg transition-colors"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={creatingAccount || !newAccountName.trim()}
                  className="px-4 py-2 bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-medium rounded-lg transition-colors disabled:opacity-50 flex items-center gap-2"
                >
                  {creatingAccount ? 'Creating...' : 'Create account'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Delete Confirmation Modal */}
      {accountToDelete && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center p-4 z-50">
          <div role="dialog" aria-modal="true" aria-label="Delete account confirmation" className="bg-white rounded-xl max-h-[90dvh] overflow-y-auto max-w-sm w-full p-6 shadow-sm border border-gray-100 space-y-4">
            <div className="flex items-center gap-3 text-red-600">
              <svg className="w-4 h-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.5} aria-hidden="true">
                <path strokeLinecap="round" strokeLinejoin="round" d="M3 6h18M9 6V4h6v2M5 6l1 14h12l1-14M10 10v6m4-6v6" />
              </svg>
              <div>
                <h3 className="text-base font-medium text-gray-900">Delete account?</h3>
                <p className="text-sm text-gray-500">This action cannot be undone.</p>
              </div>
            </div>

            <p className="text-sm text-gray-600 leading-relaxed">
              Are you sure you want to delete <span className="font-medium text-gray-900">&quot;{accountToDelete.name}&quot;</span>? All saved WABA tokens, IDs, and configurations for this brand will be removed.
            </p>

            <div className="flex items-center justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setAccountToDelete(null)}
                disabled={deleting}
                className="px-4 py-2 bg-gray-100 hover:bg-gray-200 text-gray-700 text-sm font-medium rounded-lg transition-colors"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleConfirmDelete}
                disabled={deleting}
                className="px-4 py-2 bg-red-600 hover:bg-red-700 text-white text-sm font-medium rounded-lg transition-colors disabled:opacity-50 flex items-center gap-2"
              >
                {deleting ? 'Deleting...' : 'Delete account'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
