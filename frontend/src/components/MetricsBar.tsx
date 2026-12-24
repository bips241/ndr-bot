import type { OpsMetrics } from '../types';
import { formatDuration } from './StatusBadge';

interface Props {
  metrics: OpsMetrics | null;
  loading: boolean;
}

export function MetricsBar({ metrics, loading }: Props) {
  if (loading && !metrics) {
    return (
      <div className="grid grid-cols-2 sm:grid-cols-5 lg:grid-cols-10 gap-2 px-4 py-2.5 bg-white border-b border-slate-200">
        {Array.from({ length: 10 }).map((_, i) => (
          <div key={i} className="h-12 bg-slate-100 rounded animate-pulse" />
        ))}
      </div>
    );
  }
  if (!metrics) return null;

  const cards = [
    { label: 'Contacted', value: String(metrics.contacted), tone: 'text-slate-900' },
    {
      label: 'Response %',
      value: `${metrics.response_rate_pct}%`,
      sub: `${metrics.responded_count} replied`,
      tone: 'text-slate-900',
    },
    { label: 'Resolved', value: String(metrics.resolved_count), tone: 'text-sky-700' },
    {
      label: 'Rescued (Verified)',
      value: String(metrics.rescued_count),
      sub: `₹${metrics.freight_saved_inr.toLocaleString()} saved`,
      tone: 'text-emerald-700',
    },
    {
      label: 'Rescue Rate',
      value: `${metrics.rescue_rate_pct}%`,
      sub: `${metrics.rescue_rate_of_contacted_pct}% of all`,
      tone: 'text-emerald-700',
    },
    { label: 'Median TTR', value: formatDuration(metrics.median_ttr_sec), tone: 'text-slate-900' },
    {
      label: 'Escalation %',
      value: `${metrics.escalation_rate_pct}%`,
      sub: `${metrics.escalation_count} no-reply`,
      tone: metrics.escalation_count > 0 ? 'text-orange-700' : 'text-slate-700',
    },
    {
      label: 'Opt-Out %',
      value: `${metrics.opt_out_rate_pct}%`,
      sub: `${metrics.opt_out_count} opted out`,
      tone: 'text-slate-700',
    },
    {
      label: 'TMS Failures',
      value: String(metrics.writeback_failures_count),
      sub: `${metrics.needs_reconciliation_count} uncertain`,
      tone: metrics.writeback_failures_count > 0 ? 'text-red-700' : 'text-emerald-700',
    },
    {
      label: 'Cost / Rescue',
      value: `₹${metrics.cost_per_rescued_inr.toFixed(2)}`,
      sub: `${metrics.double_bookings_count} dup bookings`,
      tone: metrics.cost_per_rescued_inr <= 10 ? 'text-emerald-700' : 'text-red-700',
    },
  ];

  return (
    <div className="grid grid-cols-2 sm:grid-cols-5 lg:grid-cols-10 gap-2 px-4 py-2.5 bg-white border-b border-slate-200">
      {cards.map((c) => (
        <div key={c.label} className="px-2.5 py-1.5 rounded border border-slate-200 bg-slate-50/70">
          <div className="text-[10px] font-medium uppercase tracking-wide text-slate-500">
            {c.label}
          </div>
          <div className={`text-base font-bold leading-tight ${c.tone}`}>{c.value}</div>
          {c.sub && <div className="text-[10px] text-slate-500 truncate">{c.sub}</div>}
        </div>
      ))}
    </div>
  );
}
