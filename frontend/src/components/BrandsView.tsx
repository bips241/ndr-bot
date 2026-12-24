import { useState } from 'react';
import { Pencil, X } from 'lucide-react';
import { ApiError, opsApi } from '../api';
import type { BrandConfigItem } from '../types';

interface Props {
  token: string;
  brands: BrandConfigItem[];
  role: 'operator' | 'admin' | null;
  operatorName: string;
  onUpdated: () => Promise<void>;
}

const ALL_ACTIONS = ['reattempt', 'address_update', 'prepaid', 'rto'];
const ALL_LANGS = ['en', 'hinglish', 'hi', 'ta'];

export function BrandsView({ token, brands, role, operatorName, onUpdated }: Props) {
  const [editing, setEditing] = useState<BrandConfigItem | null>(null);
  const [tone, setTone] = useState('warm_trustworthy');
  const [allowedActions, setAllowedActions] = useState<string[]>([]);
  const [languages, setLanguages] = useState<string[]>([]);
  const [defaultLang, setDefaultLang] = useState('en');
  const [opsContact, setOpsContact] = useState('');
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  const openEdit = (b: BrandConfigItem) => {
    setEditing(b);
    setTone(b.tone);
    setAllowedActions([...b.allowed_actions]);
    setLanguages([...b.languages]);
    setDefaultLang(b.default_language);
    setOpsContact(b.ops_contact_label);
    setNotice(null);
  };

  const toggleItem = (list: string[], val: string, setFn: (next: string[]) => void) => {
    setFn(list.includes(val) ? list.filter((x) => x !== val) : [...list, val]);
  };

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editing) return;
    setBusy(true);
    setNotice(null);
    try {
      await opsApi.updateBrand(token, editing.brand_name, {
        tone,
        allowed_actions: allowedActions,
        languages,
        default_language: defaultLang,
        max_reminders: 1,
        ops_contact_label: opsContact,
        operator: operatorName,
      });
      setNotice({ kind: 'ok', text: `Saved config for ${editing.brand_name}.` });
      setEditing(null);
      await onUpdated();
    } catch (err) {
      setNotice({
        kind: 'err',
        text:
          err instanceof ApiError && err.status === 403
            ? 'Admin role required to edit brand configs.'
            : err instanceof Error
            ? err.message
            : 'Update failed',
      });
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="p-4 flex-1 overflow-auto space-y-3">
      {notice && (
        <div
          className={`px-3 py-2 rounded border text-xs ${
            notice.kind === 'ok'
              ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
              : 'bg-red-50 border-red-200 text-red-700'
          }`}
        >
          {notice.text}
        </div>
      )}

      {editing && (
        <form
          onSubmit={save}
          className="bg-white border border-indigo-300 rounded-lg p-4 space-y-3 text-xs shadow-sm"
        >
          <div className="flex items-center justify-between">
            <h2 className="font-bold text-sm text-slate-900">
              Edit Brand Policy — {editing.brand_name}
            </h2>
            <button type="button" onClick={() => setEditing(null)} className="text-slate-500">
              <X className="w-4 h-4" />
            </button>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div>
              <label className="block font-medium text-slate-600 mb-1">Tone</label>
              <select
                value={tone}
                onChange={(e) => setTone(e.target.value)}
                className="w-full px-2 py-1.5 border border-slate-300 rounded bg-white"
              >
                <option value="friendly_casual">friendly_casual</option>
                <option value="warm_trustworthy">warm_trustworthy</option>
                <option value="crisp_modern">crisp_modern</option>
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-600 mb-1">Default Language</label>
              <select
                value={defaultLang}
                onChange={(e) => setDefaultLang(e.target.value)}
                className="w-full px-2 py-1.5 border border-slate-300 rounded bg-white"
              >
                {ALL_LANGS.map((l) => (
                  <option key={l} value={l}>
                    {l}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-600 mb-1">Ops Contact Label</label>
              <input
                type="text"
                value={opsContact}
                onChange={(e) => setOpsContact(e.target.value)}
                required
                className="w-full px-2 py-1.5 border border-slate-300 rounded"
              />
            </div>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <div className="font-medium text-slate-600 mb-1">Allowed Actions</div>
              <div className="flex flex-wrap gap-2">
                {ALL_ACTIONS.map((a) => (
                  <label key={a} className="flex items-center gap-1 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={allowedActions.includes(a)}
                      onChange={() => toggleItem(allowedActions, a, setAllowedActions)}
                    />
                    <span>{a}</span>
                  </label>
                ))}
              </div>
            </div>
            <div>
              <div className="font-medium text-slate-600 mb-1">Supported Languages</div>
              <div className="flex flex-wrap gap-2">
                {ALL_LANGS.map((l) => (
                  <label key={l} className="flex items-center gap-1 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={languages.includes(l)}
                      onChange={() => toggleItem(languages, l, setLanguages)}
                    />
                    <span>{l}</span>
                  </label>
                ))}
              </div>
            </div>
          </div>
          <div className="flex gap-2">
            <button
              type="submit"
              disabled={busy || allowedActions.length === 0 || languages.length === 0}
              className="px-3 py-1.5 font-semibold bg-slate-900 text-white rounded disabled:bg-slate-300"
            >
              {busy ? 'Saving...' : 'Save Policy'}
            </button>
            <button
              type="button"
              onClick={() => setEditing(null)}
              className="px-3 py-1.5 border border-slate-300 rounded"
            >
              Cancel
            </button>
          </div>
        </form>
      )}

      <div className="bg-white border border-slate-200 rounded-lg overflow-hidden">
        <table className="w-full text-left text-xs">
          <thead className="bg-slate-50 border-b border-slate-200 text-slate-600 uppercase text-[10px]">
            <tr>
              <th className="px-4 py-2.5">Brand</th>
              <th className="px-4 py-2.5">Tone</th>
              <th className="px-4 py-2.5">Allowed Actions</th>
              <th className="px-4 py-2.5">Languages</th>
              <th className="px-4 py-2.5">Default</th>
              <th className="px-4 py-2.5">Ops Contact</th>
              <th className="px-4 py-2.5 text-right">Edit</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-200">
            {brands.map((b) => (
              <tr key={b.brand_name} className="hover:bg-slate-50">
                <td className="px-4 py-2.5 font-semibold text-slate-900">{b.brand_name}</td>
                <td className="px-4 py-2.5">{b.tone}</td>
                <td className="px-4 py-2.5">
                  <div className="flex flex-wrap gap-1">
                    {b.allowed_actions.map((a) => (
                      <span
                        key={a}
                        className="px-1.5 py-0.5 rounded bg-slate-100 border border-slate-200 text-[10px]"
                      >
                        {a}
                      </span>
                    ))}
                  </div>
                </td>
                <td className="px-4 py-2.5">{b.languages.join(', ')}</td>
                <td className="px-4 py-2.5">{b.default_language}</td>
                <td className="px-4 py-2.5 text-slate-600">{b.ops_contact_label}</td>
                <td className="px-4 py-2.5 text-right">
                  {role === 'admin' ? (
                    <button
                      onClick={() => openEdit(b)}
                      className="inline-flex items-center gap-1 px-2 py-1 text-[11px] rounded border border-slate-300 hover:bg-slate-100"
                    >
                      <Pencil className="w-3 h-3" /> Edit
                    </button>
                  ) : (
                    <span className="text-[10px] text-slate-400">Admin only</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </main>
  );
}
