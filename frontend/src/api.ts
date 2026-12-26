import type {
  BrandConfigItem,
  ConversationDetail,
  ConversationSummary,
  OpsMetrics,
  RevealedPII,
} from './types';

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

const API_BASE = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/+$/, '');

async function req<T>(
  path: string,
  token: string,
  init: RequestInit = {}
): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
      ...(init.headers || {}),
    },
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      detail = data.detail || data.error || detail;
    } catch {
      // ignore non-JSON body
    }
    throw new ApiError(res.status, detail);
  }
  return res.json();
}

export const opsApi = {
  whoami: (token: string) => req<{ role: 'operator' | 'admin' }>('/api/ops/whoami', token),

  getMetrics: (token: string) => req<OpsMetrics>('/api/ops/metrics', token),

  listConversations: (
    token: string,
    params: {
      status?: string;
      state?: string;
      reason_code?: string;
      brand?: string;
      language?: string;
      attempt_no?: string;
      human_takeover?: string;
      q?: string;
      page?: number;
      per_page?: number;
    }
  ) => {
    const qs = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && String(v).trim()) qs.set(k, String(v).trim());
    });
    if (!params.per_page) qs.set('per_page', '25');
    return req<{ data: ConversationSummary[]; total: number; page: number; per_page: number }>(
      `/api/ops/conversations?${qs.toString()}`,
      token
    );
  },

  syncLiveTMS: (token: string, maxPages = 1) =>
    req<{ ingested: number; duplicates: number; last_page: number }>(
      `/api/ops/sync?max_pages=${maxPages}`,
      token,
      { method: 'POST' }
    ),

  listUncontactedNDRs: (token: string) =>
    req<{
      data: Array<{
        awb: string;
        brand_name: string;
        status: string;
        city: string | null;
        pincode: string | null;
        attempt_no: number | null;
        cod_amount: number | null;
        preferred_language: string | null;
      }>;
    }>('/api/ops/uncontacted-ndrs?limit=50', token),

  startForAWB: (token: string, awb: string) =>
    req<{ conversation_id: string; state: string; messages: Array<{ text: string }> }>(
      `/api/ops/conversations/start/${encodeURIComponent(awb)}`,
      token,
      { method: 'POST' }
    ),

  getDetail: (token: string, id: string) =>
    req<ConversationDetail>(`/api/ops/conversations/${id}`, token),

  toggleTakeover: (token: string, id: string, active: boolean, operator: string) =>
    req(`/api/ops/conversations/${id}/takeover`, token, {
      method: 'POST',
      body: JSON.stringify({ active, operator }),
    }),

  sendOperatorMessage: (token: string, id: string, text: string, operator: string) =>
    req(`/api/ops/conversations/${id}/messages`, token, {
      method: 'POST',
      body: JSON.stringify({ text, operator }),
    }),

  revealPII: (token: string, id: string, operator: string, reason: string) =>
    req<RevealedPII>(`/api/ops/conversations/${id}/reveal-pii`, token, {
      method: 'POST',
      body: JSON.stringify({ operator, reason }),
    }),

  simulateTimeout: (token: string, id: string) =>
    req(`/api/ops/conversations/${id}/simulate-timeout`, token, { method: 'POST' }),

  startVoiceCall: (token: string, id: string, operator: string) =>
    req<{
      conversation_id: string;
      call_id: string;
      provider: string;
      language: string;
      bcp47_lang: string;
      state: string;
      messages: Array<{ text: string }>;
    }>(`/api/ops/conversations/${id}/voice-call/start`, token, {
      method: 'POST',
      body: JSON.stringify({ operator }),
    }),

  sendVoiceTurn: (token: string, id: string, text: string, operator: string) =>
    req<{
      conversation_id: string;
      state: string;
      outcome: string | null;
      messages: Array<{ text: string }>;
    }>(`/api/ops/conversations/${id}/voice-call/turn`, token, {
      method: 'POST',
      body: JSON.stringify({ text, operator }),
    }),

  endVoiceCall: (token: string, id: string, operator: string, reason: string) =>
    req<{ conversation_id: string; state: string; outcome: string | null }>(
      `/api/ops/conversations/${id}/voice-call/end`,
      token,
      { method: 'POST', body: JSON.stringify({ operator, reason }) }
    ),

  manualAction: (
    token: string,
    id: string,
    body: { action: string; payload: Record<string, unknown>; operator: string; reason: string }
  ) =>
    req<{
      idempotency_key: string;
      status: string;
      deduplicated: boolean;
      attempts: number;
      http_status: number | null;
      error_code: string | null;
    }>(`/api/ops/conversations/${id}/actions`, token, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  listBrands: (token: string) => req<{ data: BrandConfigItem[] }>('/api/ops/brands', token),

  updateBrand: (
    token: string,
    brandName: string,
    body: {
      tone: string;
      allowed_actions: string[];
      languages: string[];
      default_language: string;
      max_reminders: number;
      ops_contact_label: string;
      operator: string;
    }
  ) =>
    req<{ updated: boolean; brand_name: string }>(
      `/api/ops/brands/${encodeURIComponent(brandName)}`,
      token,
      { method: 'PUT', body: JSON.stringify(body) }
    ),
};
