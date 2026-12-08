export class ApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

function getCsrfCookie(): string {
  const match = document.cookie.match(/(?:^|;\s*)dealpilot_csrf=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : "";
}

async function apiRequest<T>(
  path: string,
  options: RequestInit & { idempotencyKey?: string } = {},
): Promise<T> {
  const method = (options.method || "GET").toUpperCase();
  const headers = new Headers(options.headers);
  headers.set("Accept", "application/json");
  if (options.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (method !== "GET" && method !== "HEAD") {
    const csrf = getCsrfCookie();
    if (csrf) {
      headers.set("X-CSRF-Token", csrf);
    }
  }
  if (options.idempotencyKey) {
    headers.set("Idempotency-Key", options.idempotencyKey);
  }

  const res = await fetch(path, {
    ...options,
    method,
    headers,
    credentials: "same-origin",
  });

  if (!res.ok) {
    let code = `HTTP_${res.status}`;
    let message = `요청 실패 (${res.status})`;
    try {
      const data = (await res.json()) as {
        detail?: { code?: string; message?: string } | string;
      };
      if (typeof data.detail === "string") {
        message = data.detail;
      } else if (data.detail) {
        code = data.detail.code || code;
        message = data.detail.message || message;
      }
    } catch {
      // ignore non-JSON body
    }
    throw new ApiError(res.status, code, message);
  }

  return (await res.json()) as T;
}

export interface AuthMeResponse {
  id: string;
  login: string;
  role?: "admin" | "guest";
  csrf_token: string;
}

export interface DashboardResponse {
  mode: "mock" | "live";
  simulation_mode: boolean;
  global_pause: { paused: boolean; reason: string };
  counts: {
    candidates_total: number;
    candidates_needs_review: number;
    candidates_verified: number;
    posts_review: number;
    posts_scheduled: number;
    posts_published: number;
    posts_unknown: number;
    posts_failed: number;
  };
  revenue: null | { expected_krw: number | null; confirmed_krw: number | null };
  worker: {
    name: string;
    status: string;
    last_heartbeat_at: string | null;
    last_trend_scan_at: string | null;
    stale: boolean;
  };
  safety: {
    app_env: string;
    provider_mode: "mock" | "live";
    simulation_mode: boolean;
    live_publish: boolean;
    auto_collect: boolean;
    trend_import_enabled: boolean;
    auto_publish: boolean;
    trend_inbox_configured: boolean;
    trend_poll_seconds: number;
    worker_poll_seconds: number;
    toss_live_enabled: boolean;
    toss_local_rps: number;
    toss_daily_link_limit: number;
    toss_daily_product_limit: number;
  };
  trend: {
    status: string;
    last_observed_at: string | null;
    last_received_at: string | null;
    last_scan_at: string | null;
    next_slot_at: string | null;
    stale: boolean;
    discovered_count: number;
  };
}

export interface TrendObservationItem {
  observation_id: string;
  keyword: string;
  normalized_keyword: string;
  rank: number | null;
  rank_delta: number | null;
  movement: string;
  observed_at: string;
  candidate_count: number;
}

export interface TrendsResponse {
  run: null | {
    id: string;
    mode: string;
    slot_at_utc: string;
    observed_at_utc: string;
    received_at_utc: string;
    status: string;
    keyword_count: number;
  };
  items: TrendObservationItem[];
}

export interface TrendFileItem {
  id: string;
  mode: string;
  basename: string;
  slot_at_utc: string | null;
  received_at_utc: string;
  status: string;
  sanitized_error: string | null;
}

export interface CandidateItem {
  id: string;
  source_id: string;
  source_key: string;
  source_ref: string;
  normalized_url: string | null;
  title: string;
  price_krw: number | null;
  original_price_krw: number | null;
  conditions: string | null;
  sold_out: boolean | null;
  taca_id: string | null;
  taca_item_id: string | null;
  status: string;
  score: number;
  score_breakdown: Record<string, unknown>;
  seen_at: string;
}

export interface ProductItem {
  id: string;
  taca_item_id: string;
  taca_id: string | null;
  name: string;
  price_krw: number | null;
  verified_at: string | null;
  links: Array<{
    id: string;
    short_url: string;
    origin_type: string;
    subtag_key: string;
  }>;
}

export interface PostItem {
  id: string;
  product_id: string;
  product_name: string;
  link_id: string;
  short_url: string;
  status: string;
  draft_text: string | null;
  version: number;
  approved_version: number | null;
  approved_at: string | null;
  scheduled_at: string | null;
  container_id: string | null;
  thread_id: string | null;
  permalink: string | null;
  published_at: string | null;
  last_error: string | null;
  updated_at: string;
}

export interface DrivePdfSource {
  id: string;
  label: string;
  path: string;
  enabled: boolean;
}

export interface DriveConfigResponse {
  oauth_configured: boolean;
  accounts_file_name: string;
  active_account: string;
  accounts: Array<{ email: string; display_name: string; connected_at: string }>;
  sources: DrivePdfSource[];
}

export interface DriveSyncResponse {
  account: string;
  use_mock: boolean;
  total_created: number;
  results: Array<{
    id: string;
    label: string;
    path: string;
    status: string;
    date_folder?: string;
    file_name?: string;
    parsed_count: number;
    created_count: number;
    error?: string;
  }>;
}

export interface DriveExtractLogItem {
  id: string;
  synced_at: string;
  status: string;
  label: string;
  path: string;
  section: string | null;
  date_folder: string | null;
  file_name: string | null;
  parsed_count: number;
  created_count: number;
  account: string;
  mock: boolean;
  error: string | null;
}

export interface CuratedCandidateItem extends CandidateItem {
  section?: string | null;
  section_weight?: number;
  curated_score?: number;
  reasons?: string[];
  suggested_slot_kst?: string;
  matched_trends?: Array<{ keyword: string; rank: number | null; movement: string }>;
}

export interface RecommendationsResponse {
  top10: CuratedCandidateItem[];
  daily5: CuratedCandidateItem[];
  trend_matched: CuratedCandidateItem[];
  hot_sections: CuratedCandidateItem[];
  hot_section_summary: Array<{ section: string; count: number }>;
  latest_trend_keywords: Array<{ keyword: string; rank: number | null; movement: string }>;
}

export interface PriceCheckResponse {
  status: string;
  detail?: string;
  basis?: string;
  toss_unit_krw?: number | null;
  market_median_unit_krw?: number | null;
  diff_pct?: number | null;
  note?: string;
  samples: Array<{
    title: string;
    mall: string;
    lprice: number;
    per_item_krw: number | null;
    link: string;
  }>;
}

export const api = {
  me: () => apiRequest<AuthMeResponse>("/api/v1/auth/me"),
  login: (login: string, password: string) =>
    apiRequest<AuthMeResponse>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ login, password }),
    }),
  guestLogin: () => apiRequest<AuthMeResponse>("/api/v1/auth/guest", { method: "POST" }),
  logout: () => apiRequest<{ status: string }>("/api/v1/auth/logout", { method: "POST" }),
  dashboard: () => apiRequest<DashboardResponse>("/api/v1/dashboard"),
  trends: () => apiRequest<TrendsResponse>("/api/v1/trends"),
  trendFiles: () => apiRequest<{ items: TrendFileItem[] }>("/api/v1/trends/files"),
  importTrend: (raw_json: string, label: string) =>
    apiRequest<{ id: string; status: string; basename: string }>("/api/v1/trends/import", {
      method: "POST",
      body: JSON.stringify({ raw_json, label }),
    }),
  scanTrends: () =>
    apiRequest<{ status: string; processed_count: number }>("/api/v1/trends/scan", {
      method: "POST",
    }),
  discoverTrend: (observationId: string) =>
    apiRequest<{ observation_id: string; candidates: Array<{ id: string; title: string }> }>(
      `/api/v1/trends/${observationId}/discover`,
      { method: "POST" },
    ),
  candidates: (status?: string) =>
    apiRequest<{ items: CandidateItem[] }>(
      status ? `/api/v1/candidates?status=${encodeURIComponent(status)}` : "/api/v1/candidates",
    ),
  candidateRecommendations: () =>
    apiRequest<RecommendationsResponse>("/api/v1/candidates/recommendations"),
  createCandidate: (payload: {
    title: string;
    price_krw?: number | null;
    original_price_krw?: number | null;
    taca_item_id?: string | null;
    url?: string | null;
    conditions?: string | null;
  }) =>
    apiRequest<CandidateItem>("/api/v1/candidates", {
      method: "POST",
      body: JSON.stringify(payload),
      idempotencyKey: crypto.randomUUID(),
    }),
  verifyCandidate: (
    candidateId: string,
    payload: {
      verified_item_id: string;
      price_krw: number;
      original_price_krw?: number | null;
      sold_out?: boolean;
      conditions?: string | null;
    },
  ) =>
    apiRequest<{ candidate: CandidateItem; product: { id: string } }>(
      `/api/v1/candidates/${candidateId}/verify`,
      { method: "POST", body: JSON.stringify(payload) },
    ),
  bulkVerifyCandidates: (payload: { candidate_ids?: string[]; all_pending?: boolean }) =>
    apiRequest<{
      moved_count: number;
      skipped_count: number;
      moved_ids: string[];
      skipped: Array<{ id: string; title: string; reason: string }>;
    }>("/api/v1/candidates/bulk-verify", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  products: () => apiRequest<{ items: ProductItem[] }>("/api/v1/products"),
  issueLink: (productId: string) =>
    apiRequest<{ id: string; short_url: string }>(`/api/v1/products/${productId}/links`, {
      method: "POST",
      body: JSON.stringify({ publisher_id: "mock-publisher", subtag_key: "threads" }),
    }),
  registerManualLink: (
    productId: string,
    payload: { short_url: string; evidence: string; publisher_id?: string; subtag_key?: string },
  ) =>
    apiRequest<{ id: string; short_url: string; origin_type: string }>(
      `/api/v1/products/${productId}/links/manual`,
      { method: "POST", body: JSON.stringify(payload) },
    ),
  checkConnection: (provider: string) =>
    apiRequest<{
      provider: string;
      mode: string;
      live_enabled: boolean;
      credentials_configured: boolean;
      health_ok: boolean;
      read_capability: boolean | null;
      write_capability: boolean | null;
      status: string;
      detail: string;
    }>(`/api/v1/connections/${encodeURIComponent(provider)}/check`, { method: "POST" }),
  posts: (status?: string) =>
    apiRequest<{ items: PostItem[] }>(
      status ? `/api/v1/posts?status=${encodeURIComponent(status)}` : "/api/v1/posts",
    ),
  createPost: (product_id: string, link_id: string) =>
    apiRequest<PostItem>("/api/v1/posts", {
      method: "POST",
      body: JSON.stringify({ product_id, link_id }),
      idempotencyKey: crypto.randomUUID(),
    }),
  updatePost: (postId: string, version: number, text: string) =>
    apiRequest<PostItem>(`/api/v1/posts/${postId}`, {
      method: "PATCH",
      body: JSON.stringify({ version, text }),
    }),
  approvePost: (postId: string, version: number, ack_policy: boolean) =>
    apiRequest<PostItem>(`/api/v1/posts/${postId}/approve`, {
      method: "POST",
      body: JSON.stringify({ version, ack_policy }),
    }),
  schedulePost: (postId: string, version: number, scheduled_at: string) =>
    apiRequest<{ post: PostItem; job_id: string }>(`/api/v1/posts/${postId}/schedule`, {
      method: "POST",
      body: JSON.stringify({ version, scheduled_at }),
    }),
  cancelPost: (postId: string, version: number, reason: string) =>
    apiRequest<PostItem>(`/api/v1/posts/${postId}/cancel`, {
      method: "POST",
      body: JSON.stringify({ version, reason }),
    }),
  reconcilePost: (postId: string, resolution: "MARK_FAILED" | "MARK_PUBLISHED", evidence: string) =>
    apiRequest<PostItem>(`/api/v1/posts/${postId}/reconcile`, {
      method: "POST",
      body: JSON.stringify({ resolution, evidence }),
    }),
  runWorkerOnce: () =>
    apiRequest<{ jobs_processed: number; heartbeat_at: string }>("/api/v1/worker/run-once", {
      method: "POST",
    }),
  settings: () =>
    apiRequest<{
      safety: DashboardResponse["safety"];
      global_pause: { paused: boolean; reason: string };
    }>("/api/v1/settings"),
  setPause: (pause: boolean, reason: string) =>
    apiRequest<{ paused: boolean; reason: string }>("/api/v1/settings/pause", {
      method: "POST",
      body: JSON.stringify({ pause, reason }),
    }),
  driveConfig: () => apiRequest<DriveConfigResponse>("/api/v1/drive/config"),
  updateDriveConfig: (payload: { active_account?: string; sources?: DrivePdfSource[] }) =>
    apiRequest<DriveConfigResponse>("/api/v1/drive/config", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  startDriveOAuth: () =>
    apiRequest<{ authorize_url: string }>("/api/v1/drive/oauth/start", { method: "POST" }),
  deleteDriveAccount: (email: string) =>
    apiRequest<{ active_account: string; accounts: DriveConfigResponse["accounts"] }>(
      `/api/v1/drive/accounts/${encodeURIComponent(email)}`,
      { method: "DELETE" },
    ),
  syncDrivePdfs: (use_mock = false) =>
    apiRequest<DriveSyncResponse>("/api/v1/drive/sync", {
      method: "POST",
      body: JSON.stringify({ use_mock }),
    }),
  driveLogs: (limit = 50) =>
    apiRequest<{ items: DriveExtractLogItem[] }>(`/api/v1/drive/logs?limit=${limit}`),
  priceCheckCandidate: (candidateId: string) =>
    apiRequest<PriceCheckResponse>(`/api/v1/candidates/${candidateId}/price-check`, {
      method: "POST",
    }),
  purgeCache: () =>
    apiRequest<Record<string, number>>("/api/v1/worker/purge-cache", { method: "POST" }),
};

export function formatKst(isoUtc: string | null | undefined): string {
  if (!isoUtc) return "-";
  const date = new Date(isoUtc);
  if (Number.isNaN(date.getTime())) return "-";
  return new Intl.DateTimeFormat("ko-KR", {
    timeZone: "Asia/Seoul",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}
