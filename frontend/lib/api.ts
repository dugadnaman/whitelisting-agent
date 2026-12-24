import { requireCampaignName } from './campaign-name';
import { invalidateConnectionChecks } from './connection-check';

export type Account = string;
export type Channel = "whatsapp" | "rcs" | "sms";

export type AccountItem = {
  id: string;
  name: string;
  is_builtin?: boolean;
  entity?: string;
  type?: string;
  group?: string;
  headers?: string[];
  portal_username?: string;
  rcs_username?: string;
  rcs_bot_id?: string;
  rcs_bot_name?: string;
  channels?: string[];
  description?: string;
};

export type AuthUser = {
  id: string;
  email: string;
  name: string;
  tenant_id: string;
  role: string;
  requested_tenant_id?: string | null;
  created_at?: string;
  last_login?: string;
};

export type AuthResponse = {
  user: AuthUser;
  token: string;
};

export type GoogleSignInStart = { enabled: false } | {
  enabled: true;
  client_id: string;
  nonce: string;
};

export type RequestedTenant = "bajaj" | "tata" | "apparel";

const TATA_ACCOUNTS = ["tata", "tcl_promo", "tcl_trans", "tchfl", "wealth", "moneyfy"];

export function accountOrganization(account: string): string {
  return TATA_ACCOUNTS.includes(account) ? "tata" : account;
}

export function isPendingUser(user: AuthUser | null): boolean {
  return Boolean(user && user.role !== "superadmin" && (
    user.tenant_id === "unassigned" || user.tenant_id === "all"
  ));
}

export function canAccessAccount(user: AuthUser | null, account: string): boolean {
  if (!user || isPendingUser(user)) return false;
  const target = account.toLowerCase().trim();
  if (!target || target === "unassigned") return false;
  if (user.role === "superadmin") return true;
  if (target === "all") return false;
  return target === user.tenant_id || (
    user.tenant_id === "tata" && accountOrganization(target) === "tata"
  );
}

export function authorizedAccount(user: AuthUser, savedAccount: string | null): string {
  if (isPendingUser(user)) return "";
  const saved = savedAccount?.toLowerCase().trim();
  if (saved && canAccessAccount(user, saved)) return saved;
  return user.role === "superadmin" ? "all" : user.tenant_id === "tata" ? "tcl_promo" : user.tenant_id;
}

export type UserItem = {
  id: string;
  name: string;
  email?: string;
  tenant_id?: string;
  role?: string;
  created_at?: string;
  last_active?: string;
  actions_count?: number;
};
export type Template = {
  source_ref: string;
  template_name: string;
  task_id?: string;
  status: "pending" | "processing" | "submitted" | "failed" | "duplicate" | "blocked_aspect_ratio" | "blocked";
  provider_ref_id?: string | null;
  approval_status?: "pending" | "approved" | "rejected" | "unknown" | "blocked" | "blocked_aspect_ratio";
  approval_reason?: string | null;
  error?: string | null;
  retry_count: number;
  submitted_at: string;
  submitted_by?: string | null;
  source_file?: string | null;
  live?: boolean;
  exists_on_waba?: boolean;
  updated_at?: string | null;
  provider_response?: Record<string, unknown> | null;
  registration_outcome?: "unknown" | "verified" | "failed";
  client?: string;
  channel?: string;
  template_id?: string;
  template_type?: string;
  bot_id?: string;
  sender_ids?: string[];
  template_message_type?: string;
  template_message?: string;
  entity_id?: string;
  card_title?: string;
  media_url?: string;
  cta_text?: string;
  cta_url?: string;
  carousel_cards?: Array<Record<string, unknown>>;
  is_carousel?: boolean;
  width?: string;
  height?: string;
};

export type KarixHealth = {
  status: 'optimal' | 'moderate' | 'degraded' | 'throttled';
  avg_latency_sec: number;
  error_rate: number;
  optimal_workers: number;
  pacing_delay_sec: number;
  sample_count: number;
};
export type SlaInsight = {
  template_name?: string;
  category_tier?: string;
  category_label?: string;
  age_sec?: number;
  estimated_remaining_sec?: number;
  is_due_for_poll?: boolean;
};

export type SlaInsights = {
  pending_count: number;
  due_for_poll_count: number;
  categories: Record<string, number>;
  next_recommended_poll_sec: number;
  templates_status?: SlaInsight[];
};

export type Stats = {
  total: number;
  submitted: number;
  failed: number;
  pending: number;
  approved: number;
  rejected: number;
  duplicate: number;
  error?: string | null;
  source?: string;
  karix_health?: KarixHealth;
  sla_insights?: SlaInsights;
};
export type AspectRatioWarning = {
  component: string;
  original_size: string;
  current_ratio: string;
  recommended_ratio: string;
  action: string;
  error?: string;
  blocked?: boolean;
};

export type GrammarWarning = {
  type: string;
  issue: string;
  suggestion: string;
  original: string;
  replacement: string;
  component?: string;
};
export type ComplianceWarning = {
  type: string;
  severity: 'error' | 'warning';
  issue: string;
  recommendation: string;
  component?: string;
};
export type AccountDetection = {
  detected_account_id: string;
  detected_account_name: string;
  confidence: number;
  matched_reasons: string[];
  is_mismatch: boolean;
  current_account: string;
};

export type DraftWarnings = {
  aspect_ratio_warnings?: AspectRatioWarning[];
  aspect_ratio_blocked?: boolean;
  aspect_ratio_block_reason?: string;
  grammar_warnings?: GrammarWarning[];
  compliance_warnings?: ComplianceWarning[];
  duplicate_warning?: {
    template_name: string;
    message: string;
  };
};

export type TemplatePreview = DraftWarnings & {
  template_name: string;
  sms_dlt?: SmsDltDraft;
  inventory_status?: 'verified' | 'unverified';
  inventory_error?: string | null;
  submission_ready?: boolean;
  import_notes?: string[];
  category?: string;
  language?: string;
  language_review_required?: boolean;
  language_review_message?: string | null;
  client?: string;
  channel?: string;
  waba_id?: string;
  source_ref?: string;
  source_file?: string;
  source_sheet?: string;
  source_cell?: string;
  already_exists_on_waba?: boolean | null;
  exists_on_waba?: boolean | null;
  account_detection?: AccountDetection;
  components?: Array<{
    type: string;
    text?: string;
    format?: string;
    suggested_text?: string;
    [key: string]: unknown;
  }>;
  // RCS preview fields
  template_id?: string;
  template_type?: string;
  text_message?: string;
  card_title?: string;
  card_description?: string;
  media_url?: string;
  suggestions?: Array<Record<string, unknown>>;
  carousel_cards?: Array<Record<string, unknown>>;
  sender_ids?: string[];
  template_message_type?: string;
  template_message?: string;
  entity_id?: string;
};

export type UploadTemplatePatch = Partial<Pick<TemplatePreview,
  'template_name' | 'category' | 'language' | 'components' | 'template_type' |
  'text_message' | 'card_title' | 'card_description' | 'media_url' | 'suggestions' | 'carousel_cards'>>;
export type UploadTemplateOverrides = Record<string, UploadTemplatePatch>;

export type ActivityLog = {
  id: string;
  timestamp: string;
  user: string;
  action: string;
  account: Account;
  channel: Channel;
  status: string;
  details: {
    filename?: string;
    count?: number;
    templates?: string[];
    successful?: number;
    failed?: number;
    checked_count?: number;
    keys_updated?: string[];
    message?: string;
    valid?: boolean;
    [key: string]: unknown;
  };
  ip_address?: string;
};

export type ActivityStats = {
  total_actions: number;
  total_users: number;
  total_templates_submitted: number;
  top_user: string;
  user_activity: Array<{ user: string; actions: number; templates: number }>;
  action_breakdown: Record<string, number>;
  recent_activities: ActivityLog[];
};
export function getApiUrl(path: string): string {
  if (typeof window !== "undefined") {
    // In browser: relative URL (proxied by the Next.js API route to backend)
    return path;
  }
  const base = process.env.BACKEND_INTERNAL_URL || "http://127.0.0.1:8000";
  return `${base}${path}`;
}

function delay(ms: number, signal?: AbortSignal | null): Promise<void> {
  signal?.throwIfAborted();
  const { promise, resolve, reject } = Promise.withResolvers<void>();
  const timer = setTimeout(() => {
    signal?.removeEventListener("abort", onAbort);
    resolve();
  }, ms);
  function onAbort() {
    clearTimeout(timer);
    signal?.removeEventListener("abort", onAbort);
    reject(signal?.reason);
  }
  signal?.addEventListener("abort", onAbort, { once: true });
  return promise;
}

export function getAuthToken(): string | null {
  if (typeof window === "undefined") return null;
  return localStorage.getItem("karix_jwt_token");
}

export function setAuthToken(token: string): void {
  invalidateConnectionChecks();
  if (typeof window !== "undefined") {
    localStorage.setItem("karix_jwt_token", token);
    profileRequest = null;
    prefetchedOpsDashboard = null;
  }
}

export function clearAuthToken(): void {
  invalidateConnectionChecks();
  if (typeof window !== "undefined") {
    localStorage.removeItem("karix_jwt_token");
    localStorage.removeItem("karix_user_profile");
    profileRequest = null;
    prefetchedOpsDashboard = null;
  }
}

export async function fetchWithRetry(
  input: RequestInfo | URL,
  init?: RequestInit,
  retries = 2,
  delayMs = 800,
  timeoutMs = 60000
): Promise<Response> {
  let lastError: unknown;
  for (let i = 0; i <= retries; i++) {
    init?.signal?.throwIfAborted();
    const controller = new AbortController();
    const timeoutId = setTimeout(() => {
      controller.abort(new Error(`Request timed out after ${Math.round(timeoutMs / 1000)} seconds. The server may still be processing your batch.`));
    }, timeoutMs);

    try {
      const headers = new Headers(init?.headers || {});
      const token = getAuthToken();
      if (token && !headers.has("Authorization")) {
        headers.set("Authorization", `Bearer ${token}`);
      }

      const customInit: RequestInit = {
        ...init,
        headers,
        signal: init?.signal ? AbortSignal.any([init.signal, controller.signal]) : controller.signal,
      };

      const res = await fetch(input, customInit);
      clearTimeout(timeoutId);
      // If server returned 500/502/503/504 (cold start, proxy blip, or temporary container swap), retry
      if ((res.status === 500 || res.status === 502 || res.status === 503 || res.status === 504) && i < retries) {
        await delay(delayMs * Math.pow(1.5, i), init?.signal);
        continue;
      }
      return res;
    } catch (err) {
      clearTimeout(timeoutId);
      if (init?.signal?.aborted) throw init.signal.reason;
      if (controller.signal.aborted) {
        lastError =
          controller.signal.reason instanceof Error
            ? controller.signal.reason
            : new Error(`Request timed out after ${Math.round(timeoutMs / 1000)} seconds. The server may still be processing your batch.`);
      } else {
        lastError = err;
      }
      if (i < retries) {
        await delay(delayMs * Math.pow(1.5, i), init?.signal);
        continue;
      }
    }
  }
  throw lastError instanceof Error ? lastError : new Error(String(lastError || "Network request timed out or failed"));
}

export async function getErrorMessage(res: Response): Promise<string> {
  // Read the body ONCE — calling res.json() then res.text() on a failed
  // parse consumes the stream and loses the real server error.
  const text = await res.text().catch(() => "");
  if (!text) return `Request failed (${res.status})`;
  try {
    const data = JSON.parse(text);
    if (typeof data === "string") return data;
    if (data?.detail) {
      if (typeof data.detail === "string") return data.detail;
      if (Array.isArray(data.detail)) {
        return data.detail.map((d: { msg?: string }) => d.msg || JSON.stringify(d)).join(", ");
      }
      return JSON.stringify(data.detail);
    }
    if (data?.message) return String(data.message);
    return JSON.stringify(data);
  } catch {
    if (text.startsWith('<!DOCTYPE') || text.startsWith('<html') || (text.includes('<title>') && text.includes('</title>'))) {
      const titleMatch = text.match(/<title>([^<]+)<\/title>/i);
      const code = titleMatch ? titleMatch[1].trim() : String(res.status);
      return `Server is restarting or temporarily unavailable (${code}). Please try again in a few moments.`;
    }
    return text;
  }
}


export async function fetchStats(
  account: Account = "bajaj",
  channel: Channel = "whatsapp",
  options?: { live?: boolean }
): Promise<Stats> {
  const qs = new URLSearchParams({ account, channel, ...(options?.live === false ? { live: "false" } : {}) }).toString();
  const res = await fetchWithRetry(getApiUrl(`/api/stats?${qs}`), undefined, channel === 'sms' ? 0 : 2, 800, channel === 'sms' ? 180000 : 60000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchTemplates(params?: {
  account?: Account;
  channel?: Channel;
  status?: string;
  search?: string;
  live?: boolean;
  botId?: string;
}): Promise<Template[]> {
  const qs = new URLSearchParams();
  qs.set("account", params?.account || "bajaj");
  qs.set("channel", params?.channel || "whatsapp");
  if (params?.status) qs.set("status", params.status);
  if (params?.search) qs.set("search", params.search);
  if (params?.live === false) qs.set("live", "false");
  if (params?.botId) qs.set("bot_id", params.botId);

  const res = await fetchWithRetry(getApiUrl(`/api/templates?${qs.toString()}`), undefined, params?.channel === 'sms' ? 0 : 2, 800, params?.channel === 'sms' ? 180000 : 60000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function previewFile(
  file: File,
  account: Account,
  channel: Channel,
  options?: { verifyInventory?: boolean; languageOverrides?: Record<string, string>; templateOverrides?: UploadTemplateOverrides }
): Promise<TemplatePreview[]> {
  if (!account || account === "all") throw new Error("Select an account before previewing.");
  const form = new FormData();
  form.append("file", file);
  if (options?.languageOverrides) form.append("language_overrides", JSON.stringify(options.languageOverrides));
  if (options?.templateOverrides) form.append("template_overrides", JSON.stringify(options.templateOverrides));
  const qs = new URLSearchParams({ account, channel, ...(options?.verifyInventory === false ? { verify_inventory: "false" } : {}) }).toString();
  const res = await fetchWithRetry(
    getApiUrl(`/api/preview?${qs}`),
    {
      method: "POST",
      body: form,
    },
    1,
    800,
    180000 // 3 minutes timeout for previewing large spreadsheets
  );
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function submitFile(
  file: File,
  account: Account,
  channel: Channel,
  user: string = "Operator",
  fixGrammar: boolean = true,
  skipDuplicates: boolean = true,
  reviewedDestination: { account: Account; channel: Channel },
  expectedRcsBotId?: string,
  languageOverrides?: Record<string, string>,
  templateOverrides?: UploadTemplateOverrides
): Promise<{ account: Account; channel: Channel; submitted: number; skipped_duplicates?: number; results: Template[]; job_id?: string; status?: string }> {
  if (!account || account === "all" || reviewedDestination.account !== account || reviewedDestination.channel !== channel) {
    throw new Error("Destination changed since review. Preview again before submitting.");
  }
  const form = new FormData();
  form.append("file", file);
  if (languageOverrides) form.append("language_overrides", JSON.stringify(languageOverrides));
  if (templateOverrides) form.append("template_overrides", JSON.stringify(templateOverrides));
  const qs = new URLSearchParams({
    account,
    channel,
    user,
    fix_grammar: String(templateOverrides && Object.keys(templateOverrides).length ? false : fixGrammar),
    skip_duplicates: String(skipDuplicates),
    expected_account: reviewedDestination.account,
    expected_channel: reviewedDestination.channel,
  });
  if (expectedRcsBotId) qs.set("expected_rcs_bot_id", expectedRcsBotId);
  const res = await fetchWithRetry(
    getApiUrl(`/api/submit?${qs.toString()}`),
    {
      method: "POST",
      headers: { "X-User": user },
      body: form,
    },
    0, // 0 retries on submit to prevent duplicate batch processing
    800,
    600000 // 10 minutes timeout for batch submissions
  );
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export type IngestionJob = {
  id: string;
  tenant_id: string;
  channel: string;
  filename: string;
  total_count: number;
  submitted_count: number;
  duplicate_count: number;
  failed_count: number;
  status: "QUEUED" | "RUNNING" | "PAUSED_FOR_AUTH" | "COMPLETED" | "PARTIALLY_COMPLETED" | "FAILED";
  submitted_by?: string;
  error_message?: string;
  created_at: string;
  updated_at: string;
};

export type JobTask = {
  id: string;
  job_id: string;
  tenant_id: string;
  channel: string;
  source_ref?: string;
  template_name: string;
  category?: string;
  created_at: string;
  retry_count: number;
  language?: string;
  status: "PENDING" | "PROCESSING" | "SUBMITTED" | "DUPLICATE" | "FAILED" | "BLOCKED_ASPECT_RATIO";
  approval_status: "pending" | "approved" | "rejected" | "unknown" | "blocked_aspect_ratio";
  provider_ref_id?: string;
  error?: string;
  approval_reason?: string;
  registration_outcome?: "unknown" | "verified" | "failed";
};

export async function fetchJob(jobId: string, reconcile = false): Promise<{ job: IngestionJob; tasks: JobTask[] }> {
  const query = reconcile ? '?reconcile=true' : '';
  const res = await fetchWithRetry(getApiUrl(`/api/jobs/${encodeURIComponent(jobId)}${query}`),
    { cache: 'no-store' }, reconcile ? 0 : 2, 800, reconcile ? 180000 : 60000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function* streamJobEvents(
  jobId: string, signal: AbortSignal
): AsyncGenerator<{ event: string; data: string }> {
  const response = await fetchWithRetry(
    getApiUrl(`/api/jobs/${encodeURIComponent(jobId)}/stream`),
    { headers: { Accept: "text/event-stream" }, signal }, 0
  );
  if (!response.ok) throw new Error(await getErrorMessage(response));
  if (!response.body) throw new Error("Job stream has no response body.");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer = (buffer + decoder.decode(value, { stream: true })).replace(/\r\n/g, "\n");
      let end: number;
      while ((end = buffer.indexOf("\n\n")) !== -1) {
        const block = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        let event = "message";
        const data: string[] = [];
        for (const line of block.split("\n")) {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
        }
        if (data.length) yield { event, data: data.join("\n") };
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}

export async function resumeJob(jobId: string): Promise<{ ok: boolean; resumed_jobs?: number }> {
  const res = await fetchWithRetry(getApiUrl(`/api/jobs/${encodeURIComponent(jobId)}/resume`), {
    method: "POST",
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function pollPending(
  account: Account = "bajaj",
  channel: Channel = "whatsapp",
  user: string = "Namann"
): Promise<{ checked: number }> {
  const qs = new URLSearchParams({ account, channel, user }).toString();
  const res = await fetchWithRetry(getApiUrl(`/api/poll?${qs}`), {
    method: "POST",
    headers: { "X-User": user },
  }, channel === 'sms' ? 0 : 2, 800, channel === 'sms' ? 180000 : 60000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchCredentials(
  account: Account = "bajaj",
  channel: Channel = "whatsapp"
): Promise<{
  account: string;
  channel: string;
  waba_id: string;
  waba_auth_token: string;
  bearer_token: string;
  session: string;
  user: string;
  portal_username?: string;
  portal_password?: string;
  template_namespace_id?: string;
  entity_id: string;
  lounge_cookie: string;
  sms_key?: string;
  sms_username?: string;
  sms_encryption_key?: string;
  sms_sender_id?: string;
  sms_dlr_auth_token?: string;
  rcs_bot_id?: string;
  rcs_auth_token?: string;
  esmeaddr?: string;
  rcs_esmeaddr?: string;
  gemini_api_key?: string;
  is_configured: boolean;
}> {
  const qs = new URLSearchParams({ account, channel }).toString();
  const res = await fetchWithRetry(getApiUrl(`/api/credentials?${qs}`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function updateCredentials(creds: {
  account: Account;
  channel: Channel;
  waba_auth_token?: string;
  waba_id?: string;
  bearer_token?: string;
  session?: string;
  user?: string;
  user_name?: string;
  portal_username?: string;
  portal_password?: string;
  template_namespace_id?: string;
  entity_id?: string;
  lounge_cookie?: string;
  sms_key?: string;
  sms_username?: string;
  sms_encryption_key?: string;
  sms_sender_id?: string;
  sms_dlr_auth_token?: string;
  rcs_bot_id?: string;
  rcs_auth_token?: string;
  esmeaddr?: string;
  rcs_esmeaddr?: string;
  gemini_api_key?: string;
}): Promise<{ ok: boolean }> {
  const res = await fetchWithRetry(getApiUrl(`/api/credentials`), {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
      "X-User": creds.user_name || "Namann",
    },
    body: JSON.stringify(creds),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}
export async function testGemini(apiKey?: string): Promise<{
  ok: boolean;
  model?: string;
  result?: Record<string, unknown>;
  error?: string;
}> {
  const res = await fetchWithRetry(getApiUrl("/api/gemini/test"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(apiKey ? { api_key: apiKey } : {}),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}


export async function testCredentials(
  account: Account = "bajaj",
  channel: Channel = "whatsapp",
  creds?: {
    waba_auth_token?: string;
    waba_id?: string;
    bearer_token?: string;
    session?: string;
    user?: string;
    user_name?: string;
    entity_id?: string;
  lounge_cookie?: string;
  sms_key?: string;
  sms_username?: string;
  sms_encryption_key?: string;
  sms_sender_id?: string;
  sms_dlr_auth_token?: string;
  rcs_bot_id?: string;
  rcs_auth_token?: string;
  esmeaddr?: string;
  rcs_esmeaddr?: string;
  }
): Promise<{
  ok: boolean;
  message: string;
}> {
  const qs = new URLSearchParams({ account, channel, user: creds?.user_name || "Namann" }).toString();
  const res = await fetchWithRetry(getApiUrl(`/api/test-credentials?${qs}`), {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-User": creds?.user_name || "Namann",
    },
    body: JSON.stringify({ account, channel, ...creds }),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

/** Verify the live scoped session separately from duplicate/catalog verification. */
export async function checkConnection(account: Account, channel: Channel): Promise<{
  ok: boolean; message: string; inventory_verified: boolean; error_code?: string;
}> {
  const qs = new URLSearchParams({ account, channel });
  const response = await fetchWithRetry(getApiUrl(`/api/connection-check?${qs}`), {
    method: "GET", cache: "no-store",
  }, 0); // Leave room for the hosted agent to wake and run the read-only provider probe.
  if ([502, 503, 504].includes(response.status)) {
    throw new Error("The agent did not answer the connection check. Retry without signing back in to the provider.");
  }
  if (!response.ok) throw new Error(await getErrorMessage(response));
  return response.json();
}

export async function sendSms(payload: {
  dest?: string[] | string;
  text?: string;
  send?: string;
  type?: string;
  dlt_entity_id?: string;
  dlt_template_id?: string;
  messages?: Array<Record<string, unknown>>;
  account?: Account;
  user?: string;
  encrypt_pii?: boolean;
  schedule_at?: string;
}): Promise<{
  ackid: string;
  time: string;
  status_code: string;
  status_desc: string;
  success: boolean;
  raw: Record<string, unknown>;
}> {
  const res = await fetchWithRetry(getApiUrl("/api/sms/send"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchSmsStats(account: Account = "all"): Promise<Record<string, unknown>> {
  const qs = new URLSearchParams({ account }).toString();
  const res = await fetchWithRetry(getApiUrl(`/api/sms/stats?${qs}`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchSmsLogs(params?: {
  account?: Account;
  type?: "submissions" | "dlr" | "clicks" | "all";
  limit?: number;
}): Promise<{
  account: string;
  submissions: Array<Record<string, unknown>>;
  dlrs: Array<Record<string, unknown>>;
  clicks: Array<Record<string, unknown>>;
}> {
  const qs = new URLSearchParams();
  if (params?.account) qs.set("account", params.account);
  if (params?.type) qs.set("type", params.type);
  if (params?.limit) qs.set("limit", String(params.limit));
  const res = await fetchWithRetry(getApiUrl(`/api/sms/logs?${qs.toString()}`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchActivityLogs(params?: {
  user?: string;
  action?: string;
  account?: Account | "all";
  channel?: Channel | "all";
  search?: string;
  date_range?: string;
  start_date?: string;
  end_date?: string;
  limit?: number;
}): Promise<ActivityLog[]> {
  const qs = new URLSearchParams();
  if (params?.user) qs.set("user", params.user);
  if (params?.action) qs.set("action", params.action);
  if (params?.account) qs.set("account", params.account);
  if (params?.channel) qs.set("channel", params.channel);
  if (params?.search) qs.set("search", params.search);
  if (params?.date_range) qs.set("date_range", params.date_range);
  if (params?.start_date) qs.set("start_date", params.start_date);
  if (params?.end_date) qs.set("end_date", params.end_date);
  if (params?.limit) qs.set("limit", String(params.limit));
  const res = await fetchWithRetry(getApiUrl(`/api/activity?${qs.toString()}`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchActivityStats(): Promise<ActivityStats> {
  const res = await fetchWithRetry(getApiUrl(`/api/activity/stats`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export function getSampleCsvUrl(channel: Channel = "whatsapp"): string {
  return `/samples/${channel}_templates_sample.csv`;
}

export type SmsBriefSource = {
  sheet: string;
  cell: string;
  campaign: string;
  segment: string;
  language: string;
};
export type SmsBriefDecision = {
  token: string;
  kind: '' | 'literal' | 'num' | 'alp' | 'urg' | 'uro' | 'cbn' | 'eml';
  sample: string;
};
export type SmsBriefReview = {
  original_text: string;
  sources: SmsBriefSource[];
  warnings: string[];
  variables: SmsBriefDecision[];
  acknowledged: boolean;
};
export type SmsBriefCandidate = SmsBriefSource & {
  id: string;
  text: string;
  scope: string;
  source_kind: string;
  suggested_template_name: string;
  suggested_template_type: '' | '1' | '2' | '3';
  warnings: string[];
  variables: string[];
};
export type SmsBriefExtraction = {
  filename: string;
  sheets: { name: string; candidate_count: number }[];
  warnings: string[];
  candidates: SmsBriefCandidate[];
};
export async function parseSmsDltBrief(file: File, account: string): Promise<SmsBriefExtraction> {
  if (account !== 'tata') throw new Error('Client brief import is supported only for Tata Capital.');
  const body = new FormData();
  body.append('file', file);
  const qs = new URLSearchParams({ account });
  const res = await fetchWithRetry(getApiUrl(`/api/sms-dlt/brief?${qs}`), {
    method: 'POST', body,
  }, 0, 800, 180000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export type SmsDltDraft = {
  template_name: string;
  text: string;
  template_type: '' | '1' | '2' | '3';
  category_id: string;
  header_id: string;
  header: string;
  brand_id?: string;
  message_type: '' | '1' | '2';
  sample_message: string;
  service_type?: string;
  source_ref?: string;
  source_file?: string;
  language?: string;
  brief?: SmsBriefReview;
};
export type SmsDltOption = { id: string; text: string };
export type SmsDltOptions = {
  categories: SmsDltOption[];
  headers: SmsDltOption[];
  brands: SmsDltOption[];
  service_types?: SmsDltOption[];
};
export type SmsDltSession = {
  configured: boolean;
  entity_id: string;
  provider: 'vilpower';
  expired?: boolean;
  validation_state?: string;
  validated_at?: string;
};
export type SmsDltSubmission = {
  job_id?: string;
  status: string;
  account: string;
  channel: Channel;
  total: number;
  results: Template[];
};
export async function fetchSmsDltSession(account: string): Promise<SmsDltSession> {
  const qs = new URLSearchParams({ account });
  const res = await fetchWithRetry(getApiUrl(`/api/sms-dlt/session?${qs}`), { cache: 'no-store' });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}
export async function saveSmsDltSession(account: string, cookie: string, entity_id: string): Promise<SmsDltSession> {
  const res = await fetchWithRetry(getApiUrl('/api/sms-dlt/session'), {
    method: 'PUT', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ account, cookie, entity_id }),
  }, 0);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}
export async function fetchSmsDltOptions(
  account: string, draft: Pick<SmsDltDraft, 'template_type' | 'category_id' | 'service_type'>,
  search = '', signal?: AbortSignal,
): Promise<SmsDltOptions> {
  const qs = new URLSearchParams({ account, template_type: draft.template_type, category_id: draft.category_id, search });
  if (draft.service_type) qs.set('service_type', draft.service_type);
  const res = await fetchWithRetry(getApiUrl(`/api/sms-dlt/options?${qs}`), { signal, cache: 'no-store' });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}
export async function previewSmsDltDrafts(account: string, templates: SmsDltDraft[]): Promise<TemplatePreview[]> {
  const res = await fetchWithRetry(getApiUrl('/api/sms-dlt/preview'), {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ account, templates }),
  }, 0, 800, 180000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}
export async function submitSmsDltDrafts(account: string, templates: SmsDltDraft[], user: string): Promise<SmsDltSubmission> {
  if (account !== 'tata') throw new Error('SMS DLT whitelisting is supported only for Tata Capital.');
  const res = await fetchWithRetry(getApiUrl('/api/sms-dlt/submit'), {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-User': user },
    body: JSON.stringify({ account, expected_account: account, expected_channel: 'sms', templates, skip_duplicates: true, user }),
  }, 0, 800, 600000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchAccounts(): Promise<AccountItem[]> {
  const res = await fetchWithRetry(getApiUrl("/api/accounts"));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function createAccount(name: string, id?: string, user?: string): Promise<AccountItem> {
  const qs = user ? `?user=${encodeURIComponent(user)}` : '';
  const res = await fetchWithRetry(getApiUrl(`/api/accounts${qs}`), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, id }),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function deleteAccount(id: string, user?: string): Promise<{ ok: boolean }> {
  const qs = user ? `?user=${encodeURIComponent(user)}` : '';
  const res = await fetchWithRetry(getApiUrl(`/api/accounts/${encodeURIComponent(id)}${qs}`), {
    method: "DELETE",
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchUsers(): Promise<UserItem[]> {
  const res = await fetchWithRetry(getApiUrl("/api/users"));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}


export type AgentChatAction = {
  tool: string;
  target?: string;
  result?: unknown;
  [key: string]: unknown;
};

export type AgentChatResponse = {
  reply: string;
  actions_taken: AgentChatAction[];
  suggested_actions: string[];
  data?: unknown;
};

export async function sendAgentMessage(
  message: string,
  account: Account = "bajaj",
  channel: Channel = "whatsapp",
  user: string = "Operator",
  history: Array<{ role: string; content: string }> = []
): Promise<AgentChatResponse> {
  const res = await fetchWithRetry(getApiUrl("/api/agent/chat"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, account, channel, user, history }),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}


export async function loginUser(email: string, password: string): Promise<AuthResponse> {
  const res = await fetchWithRetry(getApiUrl("/api/auth/login"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  }, 0);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  const data: AuthResponse = await res.json();
  if (data.token) {
    setAuthToken(data.token);
  }
  return data;
}

export async function startGoogleSignIn(signal?: AbortSignal): Promise<GoogleSignInStart> {
  const res = await fetchWithRetry(getApiUrl("/api/auth/google/start"), {
    method: "POST",
    credentials: "same-origin",
    cache: "no-store",
    signal,
  }, 0);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function loginWithGoogle(credential: string, signal?: AbortSignal): Promise<AuthResponse> {
  const res = await fetchWithRetry(getApiUrl("/api/auth/google"), {
    method: "POST",
    credentials: "same-origin",
    cache: "no-store",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ credential }),
    signal,
  }, 0);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  const data: AuthResponse = await res.json();
  signal?.throwIfAborted();
  if (data.token) setAuthToken(data.token);
  return data;
}

export async function signupUser(
  email: string,
  password: string,
  name: string,
  tenantId: RequestedTenant
): Promise<AuthResponse> {
  const res = await fetchWithRetry(getApiUrl("/api/auth/signup"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password, name, tenant_id: tenantId }),
  }, 0);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  const data: AuthResponse = await res.json();
  if (data.token) setAuthToken(data.token);
  return data;
}

export async function requestCompanyAccess(tenantId: RequestedTenant): Promise<AuthUser> {
  const res = await fetchWithRetry(getApiUrl("/api/auth/access-requests"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tenant_id: tenantId }),
  }, 0);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  const data: { user: AuthUser } = await res.json();
  return data.user;
}

export async function fetchAccessRequests(tenantId?: RequestedTenant): Promise<AuthUser[]> {
  const query = tenantId ? `?tenant_id=${encodeURIComponent(tenantId)}` : "";
  const res = await fetchWithRetry(getApiUrl(`/api/auth/access-requests${query}`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function approveAccessRequest(userId: string): Promise<AuthUser> {
  const res = await fetchWithRetry(getApiUrl(`/api/auth/access-requests/${encodeURIComponent(userId)}/approve`), {
    method: "POST",
  }, 0);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  const data: { user: AuthUser } = await res.json();
  return data.user;
}



let profileRequest: { token: string | null; promise: Promise<AuthUser> } | null = null;

export async function fetchMe(): Promise<AuthUser> {
  const token = getAuthToken();
  if (profileRequest?.token === token) return profileRequest.promise;
  const promise = (async () => {
    const res = await fetchWithRetry(getApiUrl("/api/auth/me"));
    if ((res.status === 401 || res.status === 403) && getAuthToken() === token) clearAuthToken();
    if (!res.ok) throw new Error(await getErrorMessage(res));
    const profile: AuthUser = await res.json();
    if (getAuthToken() !== token) throw new Error("Your session changed. Please sign in again.");
    return profile;
  })();
  profileRequest = { token, promise };
  try {
    return await promise;
  } finally {
    if (profileRequest?.promise === promise) profileRequest = null;
  }
}

export async function fetchTeam(tenantId?: string): Promise<AuthUser[]> {
  const query = tenantId ? `?tenant_id=${encodeURIComponent(tenantId)}` : "";
  const res = await fetchWithRetry(getApiUrl(`/api/auth/team${query}`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function inviteColleague(
  email: string,
  password: string,
  name: string,
  role: string = "operator",
  tenantId?: string
): Promise<AuthUser> {
  const res = await fetchWithRetry(getApiUrl("/api/auth/team/invite"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password, name, role, tenant_id: tenantId }),
  }, 0);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  const data: { user: AuthUser } = await res.json();
  return data.user;
}

export type DeleteTemplatesResult = {
  deleted: Array<{ ok: boolean; template_name: string; detail: string }>;
  failed: Array<{ ok: boolean; template_name: string; detail: string }>;
  total: number;
  error?: string;
};

export async function deleteTemplates(
  templateNames: string[],
  account: Account = "bajaj",
  channel: Channel = "whatsapp",
  user: string = "Operator",
  deleteAll: boolean = false
): Promise<DeleteTemplatesResult> {
  const qs = new URLSearchParams({ account, channel, user });
  const res = await fetchWithRetry(getApiUrl(`/api/templates/delete?${qs}`), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      template_names: deleteAll ? null : templateNames,
      delete_all: deleteAll,
    }),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function deleteTemplatesFromFile(
  file: File,
  account: Account = "bajaj",
  channel: Channel = "whatsapp",
  user: string = "Operator"
): Promise<DeleteTemplatesResult> {
  const form = new FormData();
  form.append("file", file);
  const qs = new URLSearchParams({ account, channel, user });
  const res = await fetchWithRetry(getApiUrl(`/api/templates/delete-file?${qs}`), {
    method: "POST",
    body: form,
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}
// ---------------------------------------------------------------------------
// Jira Briefing Agent Client APIs
// ---------------------------------------------------------------------------
export type JiraChannelCounts = {
  total: number;
  whatsapp: number;
  rcs: number;
  sms: number;
  email: number;
  push: number;
};

export type JiraIssueItem = {
  key: string;
  id: string;
  summary: string;
  status: string;
  assignee: string;
  reporter: string;
  duedate?: string | null;
  attachment_count: number;
  attachments: Array<{
    id: string;
    filename: string;
    size: number;
    mimeType: string;
  }>;
  labels?: string[];
  created?: string;
  updated?: string;
  is_email?: boolean;
  campaign_type?: 'email' | 'messaging';
  channel_counts?: JiraChannelCounts;
  brief_status?: 'Pending' | 'In Progress' | 'Completed' | 'Failed' | 'Not Generated' | string;
};

export type JiraWhatsAppDraft = DraftWarnings & {
  source_ref?: string;
  source_file?: string;
  source_sheet?: string;
  source_cell?: string;
  template_name: string;
  category: string;
  body: string;
  language: string;
  header_type: string;
  header_text?: string | null;
  footer_text?: string | null;
  media_file?: string | null;
  media_filename?: string | null;
  media_attachment_id?: string | null;
  button_type: string;
  button_text?: string | null;
  button_url?: string | null;
  button_phone?: string | null;
  variables: string[];
  sample_values?: string[];
  whatsapp_placeholders?: Record<string, string>;
  buttons?: Array<{ type: string; text: string; url?: string; phone_number?: string }>;
  raw_source: string;
  exists_on_waba?: boolean;
  live_status?: string;
  live_ref_id?: string | null;
};

export type JiraRcsDraft = DraftWarnings & {
  source_ref?: string;
  source_file?: string;
  source_sheet?: string;
  source_cell?: string;
  template_name: string;
  card_title: string;
  body: string;
  media_file?: string | null;
  media_filename?: string | null;
  media_attachment_id?: string | null;
  action_type: string;
  action_label: string;
  action_url: string;
  suggestions?: Array<{ type?: string; label?: string; text?: string; url?: string; phone_number?: string }>;
  variables: string[];
  raw_source: string;
  template_type?: "text" | "richcard" | "carousel" | string;
  carousel_cards?: Array<DraftWarnings & {
    card_title: string;
    card_description: string;
    media_url?: string | null;
    media_filename?: string | null;
    media_attachment_id?: string | null;
    button_text?: string;
    button_url?: string;
  }>;
};

export type JiraSmsDraft = {
  source_ref?: string;
  source_file?: string;
  source_sheet?: string;
  source_cell?: string;
  template_name: string;
  text: string;
  char_count: number;
  variant: string;
  variables: string[];
  raw_source: string;
};

export type JiraBriefData = {
  issue_key: string;
  summary: string;
  account: string;
  status: string;
  assignee: string;
  reporter: string;
  duedate?: string | null;
  is_email_campaign?: boolean;
  campaign_type_label?: string;
  brief_status?: 'Pending' | 'In Progress' | 'Completed' | 'Failed' | 'Not Generated' | string;
  whatsapp_templates: JiraWhatsAppDraft[];
  rcs_templates: JiraRcsDraft[];
  sms_templates: JiraSmsDraft[];
  email_templates?: Array<{
    template_name: string;
    filename?: string;
    file_type?: string;
    body?: string;
    local_path?: string | null;
    attachment_id?: string | null;
    html_content?: string;
    target_channel?: string;
  }>;
  moengage_campaign: {
    campaign_name: string;
    target_account: string;
    workspace_id?: string | null;
    workspace?: string | null;
    scheduled_date?: string | null;
    whatsapp_template?: string | null;
    sms_content?: string | null;
    push_title?: string | null;
    push_body?: string | null;
    status: string;
    email_subject?: string | null;
  };
  attachments_mapped: Array<{
    id: string;
    filename: string;
    local_path?: string | null;
    mime: string;
    target_channel: string;
    included_in_brief?: boolean;
    scope_note?: string;
  }>;
  comments?: Array<{
    id: string;
    author: string;
    created: string;
    updated?: string;
    body_text: string;
  }>;
  comment_updates?: Array<{
    channel: string;
    text: string;
    variant: string;
    source: string;
  }>;
  channel_counts?: JiraChannelCounts;
};

export type JiraProjectItem = {
  key: string;
  name: string;
};

export async function fetchJiraProjects(): Promise<JiraProjectItem[]> {
  try {
    const res = await fetchWithRetry(getApiUrl("/api/jira/projects"));
    if (res.ok) {
      return await res.json();
    }
  } catch {
    // Fall back to static catalog
  }
  return [
    { key: "ALL", name: "All Tata Projects Combined" },
    { key: "TCN", name: "Tata Capital New" },
    { key: "SWCM", name: "TATA Service and wealth Campaign Manager" },
    { key: "TM", name: "Tata Moneyfy" },
    { key: "TAT", name: "Tata Capital Marketing" },
    { key: "MON", name: "Moneyfy Mobile" },
    { key: "COL", name: "Collections & Operations" },
  ];
}

export async function fetchJiraIssues(params?: {
  project?: string;
  status?: string;
  brief_status?: string;
  search?: string;
  limit?: number;
}): Promise<JiraIssueItem[]> {
  const qs = new URLSearchParams();
  if (params?.project) qs.set("project", params.project);
  if (params?.status) qs.set("status", params.status);
  if (params?.brief_status && params.brief_status !== "all") qs.set("brief_status", params.brief_status);
  if (params?.search) qs.set("search", params.search);
  if (params?.limit) qs.set("limit", String(params.limit));
  const res = await fetchWithRetry(getApiUrl(`/api/jira/issues?${qs.toString()}`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  const data = await res.json();
  return data.issues || [];
}

export async function fetchJiraBrief(issueKey: string, account?: string): Promise<JiraBriefData> {
  const cleanKey = encodeURIComponent(issueKey.trim().toUpperCase());
  const qs = account ? `?account=${encodeURIComponent(account)}` : "";
  const res = await fetchWithRetry(getApiUrl(`/api/jira/brief/${cleanKey}${qs}`), undefined, 1, 1000, 120000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  const data = await res.json();
  return data.brief;
}

export type JiraDraftPreviewRequest = {
  account: string;
  whatsapp_templates: JiraWhatsAppDraft[];
  rcs_templates: JiraRcsDraft[];
};

export type JiraDraftPreview = {
  whatsapp_templates: JiraWhatsAppDraft[];
  rcs_templates: JiraRcsDraft[];
};

export async function previewJiraDrafts(params: JiraDraftPreviewRequest, signal?: AbortSignal): Promise<JiraDraftPreview> {
  const res = await fetchWithRetry(getApiUrl("/api/jira/preview"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
    signal,
  }, 0);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  const data = await res.json();
  if (!Array.isArray(data.whatsapp_templates) || !Array.isArray(data.rcs_templates)
      || data.whatsapp_templates.length !== params.whatsapp_templates.length
      || data.rcs_templates.length !== params.rcs_templates.length
      || data.whatsapp_templates.some((draft: JiraWhatsAppDraft) => !draft)
      || data.rcs_templates.some(
        (draft: JiraRcsDraft) => !draft || typeof draft.aspect_ratio_blocked !== "boolean"
      )) {
    throw new Error("Creative validation is unavailable. Please retry before whitelisting.");
  }
  return data;
}

export type JiraValidationCommentResult = {
  ok: boolean;
  posted: boolean;
  comment_text: string;
  comment_id?: string | null;
};

export async function reportJiraValidation(
  issueKey: string,
  params: JiraDraftPreviewRequest & { confirmed: boolean; expected_comment?: string }
): Promise<JiraValidationCommentResult> {
  const cleanKey = encodeURIComponent(issueKey.trim().toUpperCase());
  const res = await fetchWithRetry(getApiUrl(`/api/jira/validation-comment/${cleanKey}`), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  }, 0);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  const data = await res.json();
  if (!data.ok || typeof data.comment_text !== "string" || data.posted !== params.confirmed) {
    throw new Error("The Jira validation comment was not confirmed by the server.");
  }
  return data;
}

export type JiraSubmissionOutcome = {
  template_name: string;
  status: string;
  approval_status?: string;
  error?: string | null;
  source_ref?: string;
  provider_ref_id?: string | null;
  template_id?: string | null;
  provider_response?: Record<string, unknown> | null;
  registration_outcome?: "unknown" | "verified" | "failed";
  updated_at?: string | null;
};

export async function submitJiraBrief(
  issueKey: string,
  channels: Channel[],
  user: string = "Briefing Operator",
  whatsappTemplates: JiraWhatsAppDraft[] | undefined,
  rcsTemplates: JiraRcsDraft[] | undefined,
  account: string,
  expectedRcsBotId?: string
): Promise<{
  ok: boolean;
  issue_key: string;
  account: string;
  channels: Channel[];
  whatsapp_submitted: JiraSubmissionOutcome[];
  rcs_submitted: JiraSubmissionOutcome[];
}> {
  if (!account || account === "all" || !channels.length || channels.some((channel) => channel !== "whatsapp" && channel !== "rcs")) {
    throw new Error("Choose an explicit account and channel before submitting.");
  }
  const cleanKey = encodeURIComponent(issueKey.trim().toUpperCase());
  const res = await fetchWithRetry(getApiUrl(`/api/jira/submit/${cleanKey}`), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      account,
      expected_rcs_bot_id: expectedRcsBotId,
      channels,
      user,
      whatsapp_templates: whatsappTemplates || null,
      rcs_templates: rcsTemplates || null,
    }),
  }, 0, 800, 300000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}
export type JiraCreativeSource = {
  path?: string | null;
  attachmentId?: string | null;
  filename?: string | null;
};

export async function fetchJiraCreativeBlob(params: JiraCreativeSource, signal?: AbortSignal): Promise<Blob> {
  const qs = new URLSearchParams();
  if (params.path) qs.set("path", params.path);
  if (params.attachmentId) qs.set("attachment_id", params.attachmentId);
  if (params.filename) qs.set("filename", params.filename);
  const res = await fetchWithRetry(getApiUrl(`/api/jira/creative/download?${qs.toString()}`), {
    signal,
    cache: "no-store",
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.blob();
}

export async function uploadJiraCreative(file: File): Promise<{
  ok: boolean;
  filename: string;
  local_path: string;
  size: number;
  dimensions?: string | null;
  aspect_ratio?: string | null;
}> {
  const form = new FormData();
  form.append("file", file);
  const res = await fetchWithRetry(getApiUrl("/api/jira/creative/upload"), {
    method: "POST",
    body: form,
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}
export async function syncRcsTemplateToMoEngage(params: {
  template_name: string;
  template_id: string;
  card_title: string;
  card_description: string;
  media_url?: string | null;
  cta_text?: string;
  cta_url?: string;
  sender_id?: string;
  account?: string;
  workspace_id?: string;
  template_type?: string;
  carousel_cards?: Array<Record<string, unknown>>;
  width?: string;
  height?: string;
}) : Promise<{ ok: boolean; name: string; template_id: string; moengage_id: string; workspace_id: string }> {
  const qs = params.account ? `?account=${encodeURIComponent(params.account)}` : "";
  const res = await fetchWithRetry(getApiUrl(`/api/moengage/rcs/sync${qs}`), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  }, 0);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  const result = await res.json();
  if (result?.ok !== true || typeof result.moengage_id !== "string" || !result.moengage_id.trim()) {
    throw new Error("MoEngage did not confirm template registration. Check the destination before retrying.");
  }
  return result;
}


export type MoEngageDraftCandidate = {
  channel: "EMAIL" | "PUSH" | "WHATSAPP";
  basic_details?: {
    name?: string;
    content_type?: string;
    platforms?: string[];
    subscription_category?: string;
  };
  segmentation_details?: {
    included_filters?: {
      filters?: Array<{ filter_type?: string; name?: string; id?: string }>;
    };
  };
  scheduling_details?: { delivery_type?: string; start_time?: string; timezone?: string };
  connector?: { connector_type?: string; connector_name?: string };
  campaign_content?: {
    content?: {
      email?: {
        subject?: string;
        html_content?: string;
        custom_template_id?: string;
        from_address?: string;
      };
      push?: Record<string, {
        basic_details?: {
          title?: string;
          message?: string;
          redirect_url?: string;
          default_click_action_value?: string;
        };
      }>;
      whatsapp?: {
        sender_id?: string;
        sender_name?: string;
        provider?: string;
        template_id?: string;
        template_name?: string;
        body_placeholders?: Record<string, string>;
      };
    };
  };
};

export type MoEngageDraftSourceFields = {
  campaign_name?: string;
  workspace_id?: string;
  workspace?: string;
  workspace_name?: string;
  segment_id?: string;
  segment_name?: string;
  scheduled_at?: string;
  timezone?: string;
  content_type?: string;
  from_address?: string;
  subject?: string;
  html_content?: string;
  email_template_id?: string;
  push_platform?: string;
  push_title?: string;
  push_message?: string;
  click_url?: string;
  whatsapp_sender?: string;
  whatsapp_template_id?: string;
  whatsapp_template_name?: string;
  matched_template_name?: string;
  matched_template_id?: string;
  matched_template_confidence?: string;
  [key: string]: string | undefined;
};

export type MoEngageDraftRow = {
  source_ref: string;
  row_id: string;
  channel: string;
  workspace_id?: string;
  workspace_name?: string;
  status: string;
  issues: string[];
  warnings?: string[];
  candidate_v5_payload?: MoEngageDraftCandidate | null;
  source_fields?: MoEngageDraftSourceFields;
  campaign_id?: string | null;
  issue?: string | null;
  validation_errors?: unknown;
  updated_at?: number;
};

export type MoEngageDraftPreview = {
  account: string;
  workspace_id: string;
  source_type: string;
  catalog_verified: boolean;
  write_eligible: boolean;
  items: MoEngageDraftRow[];
  ready: number;
  blocked: number;
};

export type MoEngageDraftBatch = {
  batch_id: string;
  account: string;
  workspace_id: string;
  source_ref: string;
  created_at?: number;
  items: MoEngageDraftRow[];
  ready: number;
  blocked: number;
};

export type MoEngageDraftReconciliation = MoEngageDraftBatch & {
  reconciliation?: {
    state: "verified" | "not_found" | "ambiguous" | "mismatch";
    message: string;
  };
};

function moEngageDraftForm(file: File, account: string): FormData {
  const form = new FormData();
  form.append("file", file);
  form.append("account", account);
  return form;
}

export class MoEngageDraftRequestError extends Error {
  constructor(message: string, public readonly status: number) {
    super(message);
    this.name = "MoEngageDraftRequestError";
  }
}

async function moEngageDraftRequest<T>(path: string, init?: RequestInit, timeoutMs = 60000): Promise<T> {
  if (!getAuthToken()) throw new Error("Sign in to access MoEngage drafts.");
  // A timed-out write may still have reached MoEngage: never retry POSTs automatically.
  const res = await fetchWithRetry(getApiUrl(path), init, 0, 800, timeoutMs);
  if (!res.ok) throw new MoEngageDraftRequestError(await getErrorMessage(res), res.status);
  return res.json() as Promise<T>;
}

export function previewMoEngageDraftFile(file: File, account: string): Promise<MoEngageDraftPreview> {
  return moEngageDraftRequest("/api/moengage/drafts/preview-upload", {
    method: "POST",
    body: moEngageDraftForm(file, account),
  });
}

export function stageMoEngageDraftBatch(file: File, account: string): Promise<MoEngageDraftBatch> {
  return moEngageDraftRequest("/api/moengage/drafts/batches", {
    method: "POST",
    body: moEngageDraftForm(file, account),
  });
}

export function fetchMoEngageDraftBatch(batchId: string, account: string): Promise<MoEngageDraftBatch> {
  return moEngageDraftRequest(
    `/api/moengage/drafts/batches/${encodeURIComponent(batchId)}?${new URLSearchParams({ account })}`
  );
}

export function reconcileMoEngageDraftRow(batchId: string, rowId: string, account: string): Promise<MoEngageDraftReconciliation> {
  const form = new FormData();
  form.append("account", account);
  return moEngageDraftRequest(
    `/api/moengage/drafts/batches/${encodeURIComponent(batchId)}/rows/${encodeURIComponent(rowId)}/reconcile`,
    { method: "POST", body: form }
  );
}

export function removeMoEngageDraftBatch(batchId: string, account: string): Promise<{
  ok: true;
  batch_id: string;
  archived: true;
}> {
  return moEngageDraftRequest(
    `/api/moengage/drafts/batches/${encodeURIComponent(batchId)}?${new URLSearchParams({ account })}`,
    { method: "DELETE" }
  );
}

export function createMoEngageDraftRow(batchId: string, rowId: string, account: string): Promise<MoEngageDraftBatch> {
  const form = new FormData();
  form.append("account", account);
  return moEngageDraftRequest(
    `/api/moengage/drafts/batches/${encodeURIComponent(batchId)}/rows/${encodeURIComponent(rowId)}/create`,
    { method: "POST", body: form },
    // Fresh provider metadata, durable reservation, save and verification can exceed one minute.
    account === "apparel" ? 180000 : 60000
  );
}
export function createMoEngageDraft(account: string, row: Record<string, unknown>): Promise<{
  account: string;
  workspace_id: string;
  source_ref: string;
  row_id: string;
  state: string;
  campaign_id: string | null;
  issue: string | null;
  validation_errors: Array<{ field?: string; issue?: string }>;
}> {
  requireCampaignName(row.campaign_name);
  return moEngageDraftRequest("/api/moengage/drafts/create", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ account, row }),
  });
}
export type MoEngageCatalogSegment = { id: string; name: string };
export type MoEngageCatalogEmailSender = { from_address: string; sender_name: string; connector_type: string; connector_name: string };
export type MoEngageCatalogPushPlatform = { platform: string; notification_channel?: string };
export type MoEngageWorkspace = { id: string; name: string };
export type MoEngageCatalogWhatsAppSender = { sender_id: string; name: string; number: string; provider: string };
export type MoEngageCatalogWhatsAppTemplate = { id: string; name: string; display_name?: string; body?: string; sender_ids: string[]; provider: string };

export type MoEngageCatalog = {
  account: string;
  workspace_id: string;
  workspace_name?: string;
  whatsapp_workspaces?: MoEngageWorkspace[];
  segments: MoEngageCatalogSegment[];
  email_senders: MoEngageCatalogEmailSender[];
  push_platforms: MoEngageCatalogPushPlatform[];
  whatsapp_senders?: MoEngageCatalogWhatsAppSender[];
  whatsapp_templates?: MoEngageCatalogWhatsAppTemplate[];
  subscription_categories?: string[];
};

export function fetchMoEngageCatalog(account: string, workspace?: string): Promise<MoEngageCatalog> {
  const query = new URLSearchParams({ account });
  if (workspace) query.set("workspace", workspace);
  return moEngageDraftRequest(`/api/moengage/drafts/catalog?${query}`);
}
export function fetchMoEngageDraftWorkspaces(account: string): Promise<{ workspaces: MoEngageWorkspace[] }> {
  return moEngageDraftRequest(`/api/moengage/drafts/workspaces?${new URLSearchParams({ account })}`);
}

export type ApparelWhatsAppCatalog = {
  account: 'apparel';
  brand?: string;
  workspace_id: string;
  workspace_name?: string;
  brands: Array<{ brand: string; workspace_id: string; workspace_name: string; no_goals: boolean; spreadsheet_url?: string }>;
  segments?: Array<{ id: string; name: string }>;
  whatsapp_templates?: MoEngageCatalogWhatsAppTemplate[];
  reference_campaigns?: Array<{ id: string; name: string; status: string; has_goals: boolean }>;
  user_attributes?: string[];
  goal_reference?: { id: string; name: string; conversion: Record<string, unknown> };
  google_service_account_email?: string;
};

export type ApparelWhatsAppOptions = {
  brand: string;
  columns?: string[];
  reference_campaign_id?: string;
  name_attribute?: string;
  overrides?: Record<string, Record<string, string>>;
  expected_source_digest?: string;
};

export type ApparelWhatsAppSource = {
  file?: File;
  spreadsheet_url?: string;
};

export function fetchApparelWhatsAppCatalog(brand?: string, referenceId?: string): Promise<ApparelWhatsAppCatalog> {
  const query = new URLSearchParams();
  if (brand) query.set("brand", brand);
  if (referenceId) query.set("reference_id", referenceId);
  return moEngageDraftRequest(`/api/apparel/whatsapp/catalog${query.size ? `?${query}` : ""}`);
}

function apparelWhatsAppForm(source: ApparelWhatsAppSource, options: ApparelWhatsAppOptions): FormData {
  const form = new FormData();
  if (source.file) form.append("file", source.file);
  else if (source.spreadsheet_url) form.append("spreadsheet_url", source.spreadsheet_url);
  else throw new Error("Select an Apparel brief file or Google Sheet URL.");
  form.append("options_json", JSON.stringify(options));
  return form;
}

export function previewApparelWhatsAppBrief(
  source: ApparelWhatsAppSource,
  options: ApparelWhatsAppOptions
): Promise<MoEngageDraftPreview & { source_digest: string }> {
  return moEngageDraftRequest(
    "/api/apparel/whatsapp/preview",
    { method: "POST", body: apparelWhatsAppForm(source, options) },
    180000
  );
}

export function stageApparelWhatsAppBrief(
  source: ApparelWhatsAppSource,
  options: ApparelWhatsAppOptions
): Promise<MoEngageDraftBatch> {
  return moEngageDraftRequest(
    "/api/apparel/whatsapp/batches",
    { method: "POST", body: apparelWhatsAppForm(source, options) },
    180000
  );
}

export type ApparelWhatsAppImageResult = {
  url?: string;
  files?: Array<{ id: string; name: string; mime_type: string }>;
};

export function uploadApparelWhatsAppImage(
  brand: string,
  source: { file?: File; drive_url?: string }
): Promise<ApparelWhatsAppImageResult> {
  if (Boolean(source.file) === Boolean(source.drive_url)) throw new Error("Select exactly one image file or Google Drive URL.");
  const form = new FormData();
  form.append("brand", brand);
  if (source.file) form.append("file", source.file);
  else if (source.drive_url) form.append("drive_url", source.drive_url);
  return moEngageDraftRequest("/api/apparel/whatsapp/media", { method: "POST", body: form });
}

export type MoEngageCredentials = {
  ok: boolean;
  account: string;
  base_url?: string;
  sender_id?: string;
  workspace_id?: string;
  has_token: boolean;
  has_cookie: boolean;
  has_refresh_token?: boolean;
  bearer_token: string;
  refresh_token: string;
  cookie: string;
  expired?: boolean;
  expires_at?: number | null;
  remaining_min?: number | null;
};

export async function fetchMoEngageCredentials(account: string = "tata"): Promise<MoEngageCredentials> {
  const qs = new URLSearchParams({ account });
  const res = await fetchWithRetry(getApiUrl(`/api/moengage/credentials?${qs}`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export type MoEngageCredentialDraft = {
  base_url?: string;
  workspace_id?: string;
  sender_id?: string;
  bearer_token?: string;
  refresh_token?: string;
  cookie?: string;
};

export async function saveMoEngageCredentials(
  account: string,
  credentials: MoEngageCredentialDraft
): Promise<{ ok: boolean; account: string; updated_keys: string[]; expired?: boolean; remaining_min?: number | null }> {
  const res = await fetchWithRetry(getApiUrl("/api/moengage/credentials"), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ account, ...credentials }),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function testMoEngageConnection(
  account: string = "tata",
  creds?: MoEngageCredentialDraft
): Promise<{
  ok: boolean;
  error?: string;
  template_count?: number;
  expired?: boolean;
  remaining_min?: number | null;
}> {
  const qs = new URLSearchParams({ account }).toString();
  const res = await fetchWithRetry(getApiUrl(`/api/moengage/test?${qs}`), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: creds ? JSON.stringify(creds) : undefined,
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export type RcsSyncWorkspace = { id: string; name: string; bot_id?: string };

export async function fetchRcsSyncWorkspaces(account: string): Promise<RcsSyncWorkspace[]> {
  const res = await fetchWithRetry(getApiUrl(`/api/moengage/rcs/workspaces?account=${encodeURIComponent(account)}`), { cache: "no-store" });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return (await res.json()).workspaces;
}

export async function syncKarixRcsToMoEngage(account: string = "tata", workspaceId?: string, botId?: string): Promise<{
  ok: boolean;
  account: string;
  workspace_id: string;
  error?: string;
  karix_total: number;
  created: Array<{ template_name: string; template_id: string; moengage_id: string }>;
  created_count: number;
  skipped: string[];
  skipped_count: number;
  errors: Array<{ template_name: string; error: string }>;
  error_count: number;
}> {
  const qs = new URLSearchParams({ account });
  if (workspaceId) qs.set("workspace_id", workspaceId);
  if (botId) qs.set("bot_id", botId);
  const res = await fetchWithRetry(getApiUrl(`/api/moengage/rcs/sync-karix?${qs}`), {
    method: "POST",
  }, 0);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

let prefetchedOpsDashboard: { token: string; promise: Promise<unknown>; expiresAt: number } | null = null;

export function prefetchMoEngageOpsDashboard(): void {
  const token = getAuthToken();
  if (!token || (prefetchedOpsDashboard?.token === token && prefetchedOpsDashboard.expiresAt > Date.now())) return;
  const promise = fetchMoEngageOpsDashboard();
  prefetchedOpsDashboard = { token, promise, expiresAt: Infinity };
  // One-shot startup handoff, not a persistent dashboard cache.
  void promise.then(() => {
    if (prefetchedOpsDashboard?.promise === promise) prefetchedOpsDashboard.expiresAt = Date.now() + 5000;
  }, () => {
    if (prefetchedOpsDashboard?.promise === promise) prefetchedOpsDashboard = null;
  });
}

export async function fetchMoEngageOpsDashboard(mode: string = "last_week", customStart?: string, customEnd?: string, workspace?: string, signal?: AbortSignal) {
  const token = getAuthToken();
  if (prefetchedOpsDashboard && prefetchedOpsDashboard.expiresAt <= Date.now()) prefetchedOpsDashboard = null;
  const prefetched = prefetchedOpsDashboard;
  if (mode === "last_week" && !customStart && !customEnd && (!workspace || workspace === "all") && prefetched?.token === token) {
    try {
      signal?.throwIfAborted();
      const metrics = await prefetched.promise;
      signal?.throwIfAborted();
      if (getAuthToken() !== token) throw new Error("Your session changed. Please sign in again.");
      return metrics;
    } finally {
      if (!signal?.aborted && prefetchedOpsDashboard === prefetched) prefetchedOpsDashboard = null;
    }
  }
  const qs = new URLSearchParams({ mode });
  if (customStart) qs.set("custom_start", customStart);
  if (customEnd) qs.set("custom_end", customEnd);
  if (workspace && workspace !== "all") qs.set("workspace", workspace);
  const res = await fetchWithRetry(getApiUrl(`/api/moengage/ops/dashboard?${qs.toString()}`), { signal, cache: "no-store" });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function downloadMoEngageOpsExcel(mode: string, customStart?: string, customEnd?: string, workspace?: string): Promise<void> {
  const qs = new URLSearchParams({ mode });
  if (customStart) qs.set("custom_start", customStart);
  if (customEnd) qs.set("custom_end", customEnd);
  if (workspace && workspace !== "all") qs.set("workspace", workspace);
  const res = await fetchWithRetry(getApiUrl(`/api/moengage/ops/export-excel?${qs.toString()}`), { cache: "no-store" });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = "MoEngage_Ops_Dashboard_Live.xlsx";
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function syncMoEngageOps() {
  const res = await fetchWithRetry(getApiUrl(`/api/moengage/ops/sync`), {
    method: "POST",
  }, 0, 800, 600000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  prefetchedOpsDashboard = null;
  return res.json();
}

export async function fetchMoEngageWorkspaces() {
  const res = await fetchWithRetry(getApiUrl(`/api/moengage/ops/workspaces`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function updateMoEngageWorkspace(data: {
  workspace_name: string;
  vertical: string;
  workspace_id: string;
  api_key?: string;
  original_workspace_name?: string;
  data_center?: string;
  is_active?: boolean;
}) {
  const res = await fetchWithRetry(getApiUrl(`/api/moengage/ops/workspaces`), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  }, 0);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function uploadMoEngageExportFile(
  file: File,
  options?: {
    vertical?: string;
    mode?: string;
    customStart?: string;
    customEnd?: string;
    workspaceFilter?: string;
  }
) {
  const form = new FormData();
  form.append("file", file);

  const qs = new URLSearchParams();
  if (options?.vertical) qs.set("vertical", options.vertical);
  if (options?.mode) qs.set("mode", options.mode);
  if (options?.customStart) qs.set("custom_start", options.customStart);
  if (options?.customEnd) qs.set("custom_end", options.customEnd);
  if (options?.workspaceFilter && options.workspaceFilter !== "all") {
    qs.set("workspace_filter", options.workspaceFilter);
  }

  const res = await fetchWithRetry(getApiUrl(`/api/moengage/ops/upload-export?${qs.toString()}`), {
    method: "POST",
    body: form,
  }, 0);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  prefetchedOpsDashboard = null;
  return res.json();
}

export async function fetchWorkManagementDashboard(project: string = "TCN", limit: number = 100) {
  const qs = new URLSearchParams({ project, limit: limit.toString() });
  const res = await fetchWithRetry(getApiUrl(`/api/work-management/dashboard?${qs.toString()}`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchWorkManagementAssignees(project: string = "TCN") {
  const qs = new URLSearchParams({ project });
  const res = await fetchWithRetry(getApiUrl(`/api/work-management/assignees?${qs.toString()}`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function transferJiraTicket(
  issue_key: string,
  to_account_id: string,
  handover_note?: string,
  transferred_by?: string,
  sync_to_jira: boolean = true
) {
  const res = await fetchWithRetry(getApiUrl(`/api/work-management/transfer`), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ issue_key, to_account_id, handover_note: handover_note || "", transferred_by, sync_to_jira }),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function bulkTransferJiraTickets(
  issue_keys: string[],
  to_account_id: string,
  handover_note?: string,
  transferred_by?: string,
  sync_to_jira: boolean = true
) {
  const res = await fetchWithRetry(getApiUrl(`/api/work-management/bulk-transfer`), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ issue_keys, to_account_id, handover_note: handover_note || "", transferred_by, sync_to_jira }),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}
export async function assignUnassignedTicketsToNeel(project: string = "ALL") {
  const qs = project ? `?project=${encodeURIComponent(project)}` : "";
  const res = await fetchWithRetry(getApiUrl(`/api/work-management/assign-unassigned${qs}`), {
    method: "POST",
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}


export async function aiRebalanceWorkload(
  prompt: string,
  project: string = "TCN",
  auto_execute: boolean = false,
  sync_to_jira: boolean = true
) {
  const res = await fetchWithRetry(getApiUrl(`/api/work-management/ai-rebalance`), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ prompt, project, auto_execute, sync_to_jira }),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchWorkManagementProjects() {
  const res = await fetchWithRetry(getApiUrl(`/api/work-management/projects`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchTurnaroundAnalytics(project: string = "SWCM", limit: number = 100) {
  const qs = new URLSearchParams({ project, limit: limit.toString() });
  const res = await fetchWithRetry(getApiUrl(`/api/work-management/turnaround-analytics?${qs.toString()}`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}
export async function fetchAllocationSettings(): Promise<Record<string, boolean>> {
  const res = await fetchWithRetry(getApiUrl("/api/work-management/allocation-settings"));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  const data = await res.json();
  return data.settings || {};
}

export async function updateAllocationSetting(
  memberName: string,
  isActive: boolean
): Promise<{ ok: boolean; member_name: string; is_active_for_allocation: boolean }> {
  const res = await fetchWithRetry(getApiUrl("/api/work-management/allocation-settings"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ member_name: memberName, is_active: isActive }),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export type TemplateDiscrepancyItem = {
  template_name: string;
  status: 'WHITELISTED' | 'NOT_WHITELISTED' | 'PENDING' | 'REJECTED' | 'CONTENT_DRIFT' | 'PAUSED' | string;
  category: string;
  language: string;
  master_body: string;
  live_body: string;
  match_confidence: number;
  match_method: string;
  diff_summary: string;
  live_fb_id?: string | null;
  live_status_raw?: string | null;
  action_required: 'SUBMIT' | 'REMEDIATE' | 'WAIT' | 'NONE';
};

export type IdentificationReport = {
  account: string;
  total_master: number;
  whitelisted_count: number;
  missing_count: number;
  pending_count: number;
  rejected_count: number;
  drift_count: number;
  summary_notes: string;
  items: TemplateDiscrepancyItem[];
  missing_templates: Array<Record<string, unknown>>;
};

export async function identifyTemplates(file: File, account: string = 'bajaj', channel: Channel = 'whatsapp'): Promise<IdentificationReport> {
  const form = new FormData();
  form.append('file', file);
  const qs = new URLSearchParams({ account, channel });
  const res = await fetchWithRetry(getApiUrl(`/api/templates/identify?${qs.toString()}`), {
    method: 'POST',
    body: form,
  }, channel === 'sms' ? 0 : 2, 800, channel === 'sms' ? 180000 : 60000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function identifyTemplatesJson(templates: Array<Record<string, unknown>>, account: string = 'bajaj', channel: Channel = 'whatsapp'): Promise<IdentificationReport> {
  const res = await fetchWithRetry(getApiUrl('/api/templates/identify-json'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ templates, account, channel }),
  }, channel === 'sms' ? 0 : 2, 800, channel === 'sms' ? 180000 : 60000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export type AlertEmailDraft = {
  stage: 'MORNING' | 'MIDDAY' | 'EOD' | string;
  recipient_email: string;
  recipient_name: string;
  subject: string;
  body_text: string;
  body_html: string;
  pending_count: number;
  ticket_keys: string[];
};

export type SmtpSenderInfo = {
  is_configured: boolean;
  from_email: string;
  smtp_host: string;
  smtp_port: number;
  smtp_user: string;
  mode: 'LIVE_SMTP' | 'SIMULATION' | string;
};

export type AlertsPreviewResponse = {
  ok: boolean;
  project: string;
  stage: string;
  requested_stage?: string;
  ist_time: string;
  scheduled_time?: string;
  window_label?: string;
  google_chat_skipped_weekend?: boolean;
  is_valid_window?: boolean;
  window_warning?: string;
  already_sent_today?: boolean;
  slots_status?: Record<
    string,
    {
      title: string;
      scheduled_time: string;
      window_label: string;
      already_sent: boolean;
      is_current_window: boolean;
    }
  >;
  sender_info?: SmtpSenderInfo;
  total_due_today_incomplete: number;
  recipient_count: number;
  drafts: AlertEmailDraft[];
};
export type AlertsDispatchResponse = {
  ok: boolean;
  stage: string;
  date: string;
  sender_info?: SmtpSenderInfo;
  total_tickets: number;
  recipients_count: number;
  delivered_count: number;
  real_sent_count: number;
  simulated_count: number;
  failed_count: number;
  google_chat_result?: { delivered?: boolean; simulated?: boolean; skipped?: boolean; message?: string; error?: string };
  whatsapp_result?: { delivered?: boolean; simulated?: boolean; skipped?: boolean; recipient?: string; message?: string; error?: string };
  dry_run: boolean;
  dispatched_by: string;
  results: Array<{
    delivered: boolean;
    simulated: boolean;
    recipient: string;
    subject: string;
    message?: string;
    error?: string;
  }>;
};

export type AlertsDispatchOptions = {
  project?: string;
  stage?: string;
  dry_run?: boolean;
  send_google_chat?: boolean;
  send_email?: boolean;
  send_whatsapp?: boolean;
  google_chat_webhook_url?: string;
  whatsapp_gateway_url?: string;
  whatsapp_group_name?: string;
  whatsapp_group_id?: string;
  force?: boolean;
};

export type AlertSchedulerStatusResponse = {
  enabled: boolean;
  ist_time: string;
  current_stage: string;
  last_sent: Record<string, string>;
  history: Array<{
    slot_key: string;
    stage: string;
    date: string;
    dispatched_at: string;
    delivered_count?: number;
    failed_count?: number;
  }>;
};

export async function fetchAlertsPreview(project: string = 'ALL', stage: string = 'AUTO'): Promise<AlertsPreviewResponse> {
  const qs = new URLSearchParams({ project, stage });
  const res = await fetchWithRetry(getApiUrl(`/api/work-management/alerts/preview?${qs.toString()}`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function dispatchAlerts(options: AlertsDispatchOptions = {}): Promise<AlertsDispatchResponse> {
  const res = await fetchWithRetry(getApiUrl('/api/work-management/alerts/dispatch'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(options),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchAlertSchedulerStatus(): Promise<AlertSchedulerStatusResponse> {
  const res = await fetchWithRetry(getApiUrl('/api/work-management/alerts/scheduler-status'));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function toggleAlertScheduler(enabled: boolean): Promise<AlertSchedulerStatusResponse> {
  const res = await fetchWithRetry(getApiUrl('/api/work-management/alerts/scheduler-toggle'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchWhatsAppGatewayStatus(): Promise<{
  ok: boolean;
  status: string;
  connected: boolean;
  user?: { id: string; name: string };
  has_qr?: boolean;
  groups_count?: number;
  error?: string;
}> {
  const res = await fetchWithRetry(getApiUrl('/api/whatsapp-gateway/status'), undefined, 0, 0, 5000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchWhatsAppGatewayQr(): Promise<{
  ok: boolean;
  status: string;
  raw_qr?: string;
  qr_image?: string;
  message?: string;
  error?: string;
}> {
  const res = await fetchWithRetry(getApiUrl('/api/whatsapp-gateway/qr'), undefined, 0, 0, 5000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function fetchWhatsAppGatewayGroups(): Promise<{
  ok: boolean;
  count: number;
  groups: Array<{ id: string; name: string; participants_count: number }>;
  error?: string;
}> {
  const res = await fetchWithRetry(getApiUrl('/api/whatsapp-gateway/groups'), undefined, 0, 0, 10000);
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}
export type MoEngageMcpStatus = {
  account: string;
  mcp_url: string;
  has_token: boolean;
  has_refresh_token: boolean;
  client_id?: string;
  expired?: boolean;
  expires_at?: number | null;
  remaining_min?: number | null;
  mcp_config_json?: {
    mcpServers: {
      moengage: {
        url: string;
      };
    };
  };
};

export async function fetchMoEngageMcpStatus(account: string = 'tata'): Promise<MoEngageMcpStatus> {
  const qs = new URLSearchParams({ account });
  const res = await fetchWithRetry(getApiUrl(`/api/moengage/mcp/status?${qs.toString()}`));
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function saveMoEngageMcpToken(
  account: string,
  accessToken: string,
  refreshToken?: string,
  mcpUrl?: string
): Promise<MoEngageMcpStatus & { ok: boolean }> {
  const res = await fetchWithRetry(getApiUrl('/api/moengage/mcp/token'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      account,
      access_token: accessToken,
      refresh_token: refreshToken,
      mcp_url: mcpUrl,
    }),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function startMoEngageMcpOAuth(
  account: string = 'tata',
  returnTo: string = '/settings'
): Promise<{ ok: boolean; authorize_url: string; client_id: string; state: string }> {
  const redirectUri =
    typeof window !== 'undefined' ? `${window.location.origin}/api/moengage/mcp/oauth/callback` : undefined;
  const res = await fetchWithRetry(getApiUrl('/api/moengage/mcp/oauth/start'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      account,
      redirect_uri: redirectUri,
      return_to: returnTo,
    }),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function testMoEngageMcp(
  account: string = 'tata',
  token?: string
): Promise<{ ok: boolean; mcp_url?: string; tool_count?: number; tools?: string[]; message?: string; error?: string }> {
  const qs = new URLSearchParams({ account });
  if (token) qs.set('token', token);
  const res = await fetchWithRetry(getApiUrl(`/api/moengage/mcp/test?${qs.toString()}`), {
    method: 'POST',
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

export async function callMoEngageMcpTool(
  toolName: string,
  args: Record<string, unknown> = {},
  account: string = 'tata'
): Promise<{ ok: boolean; tool: string; data?: unknown; text?: string; error?: string }> {
  const res = await fetchWithRetry(getApiUrl('/api/moengage/mcp/call'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      account,
      tool_name: toolName,
      arguments: args,
    }),
  });
  if (!res.ok) throw new Error(await getErrorMessage(res));
  return res.json();
}

