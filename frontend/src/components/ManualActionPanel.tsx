import { useState } from 'react';
import { Wrench } from 'lucide-react';
import { opsApi } from '../api';
import type { ConversationDetail } from '../types';

interface Props {
  token: string;
  detail: ConversationDetail;
  operatorName: string;
  onSuccess: (msg: string) => Promise<void>;
  onError: (msg: string) => void;
}

export function ManualActionPanel({ token, detail, operatorName, onSuccess, onError }: Props) {
  const [open, setOpen] = useState(false);
  const [action, setAction] = useState<'reattempt' | 'address_update' | 'prepaid' | 'rto' | 'opt_out'>('reattempt');
  const [dateStr, setDateStr] = useState('');
  const [slot, setSlot] = useState<'morning' | 'afternoon' | 'evening'>('morning');
  const [line1, setLine1] = useState('');
  const [landmark, setLandmark] = useState('');
  const [city, setCity] = useState(detail.shipment.city || '');
  const [pincode, setPincode] = useState(detail.shipment.pincode || '');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (reason.trim().length < 2) return;
    let payload: Record<string, unknown> = {};
    if (action === 'reattempt') {
      if (!dateStr) {
        onError('Select a valid IST delivery date (today..+3d, Mon–Sat).');
        return;
      }
      payload = { date: dateStr, slot, note: 'Operator confirmed manual action' };
    } else if (action === 'address_update') {
      payload = { line1, landmark, city: city || detail.shipment.city || '', pincode };
    } else if (action === 'prepaid') {
      payload = { mode: 'prepaid' };
    } else if (action === 'rto') {
      payload = { reason: reason.trim() };
    } else if (action === 'opt_out') {
      payload = {};
    }

    setBusy(true);
    try {
      const res = await opsApi.manualAction(token, detail.conversation_id, {
        action,
        payload,
        operator: operatorName,
        reason: reason.trim(),
      });
      setOpen(false);
      setReason('');
      await onSuccess(
        `Manual ${action}: ${res.status}${res.deduplicated ? ' (deduplicated)' : ''} · key ${res.idempotency_key.slice(0, 20)}...`
      );
    } catch (err) {
      onError(err instanceof Error ? err.message : 'Manual TMS action failed');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="border border-slate-200 rounded-md p-3 space-y-2">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="w-full flex items-center justify-between text-xs font-bold uppercase tracking-wide text-slate-700"
      >
        <span className="flex items-center gap-1.5">
          <Wrench className="w-3.5 h-3.5" /> Manual TMS Override
        </span>
        <span className="text-[10px] text-indigo-700">{open ? 'Close' : 'Open'}</span>
      </button>

      {open && (
        <form onSubmit={handleSubmit} className="space-y-2 pt-1 text-xs">
          <select
            aria-label="Manual TMS action"
            value={action}
            onChange={(e) => setAction(e.target.value as typeof action)}
            className="w-full px-2 py-1 border border-slate-300 rounded bg-white"
          >
            <option value="reattempt">Schedule Re-attempt</option>
            <option value="address_update">Update Address</option>
            <option value="prepaid">Switch to Prepaid</option>
            <option value="rto" disabled={detail.shipment.opted_out}>
              Confirm RTO {detail.shipment.opted_out ? '(Blocked: Opted Out)' : ''}
            </option>
            <option value="opt_out">Mark Opt-Out</option>
          </select>

          {action === 'reattempt' && (
            <div className="grid grid-cols-2 gap-1.5">
              <input
                type="date"
                value={dateStr}
                onChange={(e) => setDateStr(e.target.value)}
                required
                className="px-2 py-1 border border-slate-300 rounded"
              />
              <select
                value={slot}
                onChange={(e) => setSlot(e.target.value as typeof slot)}
                className="px-2 py-1 border border-slate-300 rounded bg-white"
              >
                <option value="morning">morning</option>
                <option value="afternoon">afternoon</option>
                <option value="evening">evening</option>
              </select>
            </div>
          )}

          {action === 'address_update' && (
            <div className="space-y-1.5">
              <input
                type="text"
                placeholder="House/Flat No. & Street"
                value={line1}
                onChange={(e) => setLine1(e.target.value)}
                required
                className="w-full px-2 py-1 border border-slate-300 rounded"
              />
              <input
                type="text"
                placeholder="Landmark"
                value={landmark}
                onChange={(e) => setLandmark(e.target.value)}
                required
                className="w-full px-2 py-1 border border-slate-300 rounded"
              />
              <div className="grid grid-cols-2 gap-1.5">
                <input
                  type="text"
                  placeholder="City"
                  value={city}
                  onChange={(e) => setCity(e.target.value)}
                  required
                  className="px-2 py-1 border border-slate-300 rounded"
                />
                <input
                  type="text"
                  placeholder="6-digit Pincode"
                  value={pincode}
                  onChange={(e) => setPincode(e.target.value)}
                  required
                  className="px-2 py-1 border border-slate-300 rounded"
                />
              </div>
            </div>
          )}

          <input
            type="text"
            placeholder="Mandatory audit reason"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            required
            className="w-full px-2 py-1 border border-slate-300 rounded"
          />

          <button
            type="submit"
            disabled={busy || reason.trim().length < 2}
            className="w-full py-1.5 font-semibold rounded bg-slate-900 text-white hover:bg-slate-800 disabled:bg-slate-300"
          >
            {busy ? 'Executing via ActionExecutor...' : 'Submit Verified TMS Action'}
          </button>
          <p className="text-[10px] text-slate-500">
            Runs through the idempotent ActionExecutor + audit log. Never bypasses opt-out rules.
          </p>
        </form>
      )}
    </div>
  );
}
