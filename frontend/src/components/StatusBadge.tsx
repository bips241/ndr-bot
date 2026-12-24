export function stateBadgeClass(state: string, verifiedRescued = false): string {
  if (state === 'HUMAN_TAKEOVER') return 'bg-indigo-100 text-indigo-800 border-indigo-300';
  if (state === 'OPTED_OUT') return 'bg-slate-200 text-slate-800 border-slate-400';
  if (state === 'NEEDS_OPS_RECONCILIATION') return 'bg-red-100 text-red-800 border-red-300';
  if (state === 'ESCALATED_NO_REPLY') return 'bg-orange-100 text-orange-800 border-orange-300';
  if (state === 'CLOSED_ABUSE') return 'bg-rose-100 text-rose-800 border-rose-300';
  if (state === 'RESOLVED' && verifiedRescued) return 'bg-emerald-100 text-emerald-800 border-emerald-300';
  if (state === 'RESOLVED') return 'bg-sky-100 text-sky-800 border-sky-300';
  if (state === 'AWAITING_CONFIRMATION' || state === 'AWAITING_PINCODE_FIX' || state === 'WRITING_BACK') {
    return 'bg-amber-100 text-amber-800 border-amber-300';
  }
  return 'bg-slate-100 text-slate-700 border-slate-300';
}

export function writeStatusClass(status: string): string {
  if (status === 'SUCCEEDED') return 'bg-emerald-50 text-emerald-700 border-emerald-300';
  if (status === 'RECONCILED_SUCCEEDED') return 'bg-teal-50 text-teal-700 border-teal-300';
  if (status === 'REJECTED' || status === 'NEEDS_RECONCILIATION') {
    return 'bg-red-50 text-red-700 border-red-300';
  }
  return 'bg-amber-50 text-amber-700 border-amber-300';
}

export function formatDuration(seconds: number | null): string {
  if (seconds === null) return '—';
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${(seconds / 60).toFixed(1)}m`;
  return `${(seconds / 3600).toFixed(1)}h`;
}

export function shortReason(reason: string): string {
  const map: Record<string, string> = {
    CUSTOMER_NOT_REACHABLE: 'Unreachable',
    ADDRESS_ISSUE: 'Address Issue',
    FUTURE_DELIVERY_REQUESTED: 'Future Slot',
    CUSTOMER_REFUSED: 'Refused',
    COD_NOT_READY: 'COD Not Ready',
  };
  return map[reason] || reason;
}
