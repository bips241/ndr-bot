export interface OpsMetrics {
  contacted: number;
  responded_count: number;
  response_rate_pct: number;
  resolved_count: number;
  rescued_count: number;
  rescue_rate_pct: number;
  rescue_rate_of_contacted_pct: number;
  rto_count: number;
  median_ttr_sec: number | null;
  escalation_count: number;
  escalation_rate_pct: number;
  opt_out_count: number;
  opt_out_rate_pct: number;
  writeback_failures_count: number;
  needs_reconciliation_count: number;
  reconciled_writes_count: number;
  double_bookings_count: number;
  total_cost_inr: number;
  cost_per_rescued_inr: number;
  freight_saved_inr: number;
}

export interface ConversationSummary {
  conversation_id: string;
  awb: string;
  brand_name: string;
  reason_code: string;
  state: string;
  outcome: string | null;
  verified_rescued: boolean;
  language: string;
  human_takeover: boolean;
  assigned_operator: string | null;
  reminder_count: number;
  pending_action: string | null;
  pending_summary_masked: string | null;
  cost_inr: number;
  source: string;
  started_at: string;
  resolved_at: string | null;
  updated_at: string;
  shipment: {
    status: string;
    payment_mode: string;
    cod_amount: number | null;
    city: string | null;
    pincode: string | null;
    attempt_no: number | null;
    opted_out: boolean;
    customer_phone_masked: string | null;
    next_attempt_date: string | null;
    next_attempt_slot: string | null;
  };
  latest_write: {
    action: string;
    status: string;
    attempts: number;
    http_status: number | null;
    error_code: string | null;
  } | null;
}

export interface MessageItem {
  id: string;
  turn_no: number;
  role: 'customer' | 'agent' | 'human' | 'system';
  channel: string;
  text: string;
  language: string | null;
  created_at: string;
}

export interface TimelineItem {
  id: string;
  event_type: string;
  source: string;
  actor: string;
  detail: string;
  metadata: Record<string, unknown>;
  occurred_at: string;
}

export interface LedgerItem {
  idempotency_key: string;
  action: string;
  endpoint: string;
  status: string;
  attempts: number;
  last_http_status: number | null;
  last_error_code: string | null;
  tms_response_sanitized: Record<string, unknown> | null;
  reconciled_at: string | null;
  created_at: string;
}

export interface TraceItem {
  id: string;
  stage: string;
  provider: string;
  model: string;
  prompt_masked: string;
  response_json: Record<string, unknown>;
  input_tokens: number;
  output_tokens: number;
  latency_ms: number;
  cost_inr: number;
  guardrail_triggered: boolean;
  created_at: string;
}

export interface ConversationDetail {
  conversation_id: string;
  awb: string;
  brand_name: string;
  reason_code: string;
  source: string;
  state: string;
  previous_state: string | null;
  outcome: string | null;
  verified_rescued: boolean;
  language: string;
  pending_action: string | null;
  pending_summary_masked: string | null;
  intent_version: number;
  reminder_count: number;
  human_takeover: boolean;
  assigned_operator: string | null;
  cost_usd: number;
  cost_inr: number;
  started_at: string;
  resolved_at: string | null;
  shipment: {
    status: string;
    payment_mode: string;
    payment_link: string | null;
    cod_amount: number | null;
    city: string | null;
    pincode: string | null;
    attempt_no: number | null;
    preferred_language: string | null;
    customer_name_masked: string;
    customer_phone_masked: string | null;
    address_masked: string;
    next_attempt_date: string | null;
    next_attempt_slot: string | null;
    opted_out: boolean;
    last_synced_at: string | null;
  };
  messages: MessageItem[];
  timeline: TimelineItem[];
  idempotency_ledger: LedgerItem[];
  llm_traces: TraceItem[];
}

export interface BrandConfigItem {
  brand_name: string;
  tone: string;
  allowed_actions: string[];
  languages: string[];
  default_language: string;
  max_reminders: number;
  ops_contact_label: string;
  updated_at: string;
}

export interface RevealedPII {
  awb: string;
  customer_name: string | null;
  customer_phone: string | null;
  address_line1: string | null;
  address_landmark: string | null;
  city: string | null;
  pincode: string | null;
}
