import { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  CloudDownload,
  Eye,
  Hand,
  LogOut,
  PhoneCall,
  Play,
  RefreshCw,
  Search,
  Send,
  ShieldAlert,
  ShieldCheck,
  Store,
} from 'lucide-react';
import { ApiError, opsApi } from './api';
import { BrandsView } from './components/BrandsView';
import { ManualActionPanel } from './components/ManualActionPanel';
import { MetricsBar } from './components/MetricsBar';
import { shortReason, stateBadgeClass, writeStatusClass } from './components/StatusBadge';
import { VoiceSimulatorModal } from './components/VoiceSimulatorModal';
import type {
  BrandConfigItem,
  ConversationDetail,
  ConversationSummary,
  OpsMetrics,
  RevealedPII,
} from './types';

const TOKEN_STORAGE_KEY = 'ndr_ops_bearer_token';
const OPERATOR_STORAGE_KEY = 'ndr_ops_operator_name';
const PER_PAGE = 25;

type UncontactedNDR = {
  awb: string;
  brand_name: string;
  status: string;
  city: string | null;
  pincode: string | null;
  attempt_no: number | null;
  cod_amount: number | null;
  preferred_language: string | null;
};

export default function App() {
  const [token, setToken] = useState<string>(() => sessionStorage.getItem(TOKEN_STORAGE_KEY) || '');
  const [role, setRole] = useState<'operator' | 'admin' | null>(null);
  const [operatorName, setOperatorName] = useState<string>(
    () => sessionStorage.getItem(OPERATOR_STORAGE_KEY) || 'fatima'
  );
  const [loginInput, setLoginInput] = useState('');
  const [loginErr, setLoginErr] = useState('');
  const [authChecking, setAuthChecking] = useState(false);
  const [tab, setTab] = useState<'queue' | 'inbox' | 'brands'>('queue');

  const [metrics, setMetrics] = useState<OpsMetrics | null>(null);
  const [items, setItems] = useState<ConversationSummary[]>([]);
  const [uncontacted, setUncontacted] = useState<UncontactedNDR[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [brands, setBrands] = useState<BrandConfigItem[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ConversationDetail | null>(null);

  const [filters, setFilters] = useState({
    status: '',
    state: '',
    reason_code: '',
    language: '',
    brand: '',
    attempt_no: '',
    q: '',
  });

  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [syncNotice, setSyncNotice] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionNotice, setActionNotice] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  const [replyText, setReplyText] = useState('');
  const [revealOpen, setRevealOpen] = useState(false);
  const [revealReason, setRevealReason] = useState('');
  const [revealedPII, setRevealedPII] = useState<RevealedPII | null>(null);
  const [showTraces, setShowTraces] = useState(false);
  const [voiceSession, setVoiceSession] = useState<{
    conversationId: string;
    awb: string;
    callId: string;
    bcp47Lang: string;
    language: string;
    initialState: string;
    initialGreeting: string;
  } | null>(null);

  const handleAuthError = useCallback((err: unknown) => {
    if (err instanceof ApiError && err.status === 401) {
      sessionStorage.removeItem(TOKEN_STORAGE_KEY);
      setToken('');
      setRole(null);
      setLoginErr('Session token rejected (401). Please sign in again.');
      return true;
    }
    return false;
  }, []);

  const refreshQueue = useCallback(async () => {
    if (!token) return;
    setListLoading(true);
    setListError(null);
    try {
      // Gate data fetches on whoami so stale/invalid tokens fail once instead of firing 5x 401s
      const me = await opsApi.whoami(token);
      setRole(me.role);
      const [m, list, b, unc] = await Promise.all([
        opsApi.getMetrics(token),
        opsApi.listConversations(token, { ...filters, page, per_page: PER_PAGE }),
        opsApi.listBrands(token),
        opsApi.listUncontactedNDRs(token),
      ]);
      setMetrics(m);
      setItems(list.data);
      setTotal(list.total);
      setBrands(b.data);
      setUncontacted(unc.data);
      if (!selectedId && list.data.length > 0) {
        setSelectedId(list.data[0].conversation_id);
      }
    } catch (err) {
      if (!handleAuthError(err)) {
        setListError(err instanceof Error ? err.message : 'Failed to load queue');
      }
    } finally {
      setListLoading(false);
    }
  }, [token, filters, page, selectedId, handleAuthError]);

  const refreshDetail = useCallback(
    async (id: string) => {
      if (!token) return;
      setDetailLoading(true);
      setDetailError(null);
      try {
        const d = await opsApi.getDetail(token, id);
        setDetail(d);
      } catch (err) {
        if (!handleAuthError(err)) {
          setDetailError(err instanceof Error ? err.message : 'Failed to load conversation');
        }
      } finally {
        setDetailLoading(false);
      }
    },
    [token, handleAuthError]
  );

  useEffect(() => {
    refreshQueue();
  }, [refreshQueue]);

  useEffect(() => {
    setRevealedPII(null);
    setRevealOpen(false);
    setActionNotice(null);
    if (selectedId) {
      refreshDetail(selectedId);
    } else {
      setDetail(null);
    }
  }, [selectedId, refreshDetail]);

  const updateFilter = (key: keyof typeof filters, value: string) => {
    setPage(1);
    setFilters((f) => ({ ...f, [key]: value }));
  };

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = loginInput.trim();
    if (!cleaned) {
      setLoginErr('Enter your OPS_API_KEY or OPS_ADMIN_KEY Bearer token.');
      return;
    }
    setAuthChecking(true);
    setLoginErr('');
    try {
      const me = await opsApi.whoami(cleaned);
      sessionStorage.setItem(TOKEN_STORAGE_KEY, cleaned);
      sessionStorage.setItem(OPERATOR_STORAGE_KEY, operatorName.trim() || 'operator');
      setRole(me.role);
      setToken(cleaned);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setLoginErr('Session token rejected (401). Please sign in again.');
      } else {
        setLoginErr(err instanceof Error ? err.message : 'Unable to verify token');
      }
    } finally {
      setAuthChecking(false);
    }
  };

  const handleLogout = () => {
    sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    setToken('');
    setRole(null);
    setDetail(null);
    setSelectedId(null);
  };

  const handleSyncTMS = async () => {
    setSyncing(true);
    setSyncNotice(null);
    try {
      const res = await opsApi.syncLiveTMS(token, 1);
      setSyncNotice({
        kind: 'ok',
        text: `Synced TMS: ${res.ingested} new, ${res.duplicates} deduped (page ${res.last_page}).`,
      });
      await refreshQueue();
    } catch (err) {
      if (!handleAuthError(err)) {
        setSyncNotice({
          kind: 'err',
          text: err instanceof Error ? err.message : 'TMS sync failed',
        });
      }
    } finally {
      setSyncing(false);
    }
  };

  const handleStartForAWB = async (awb: string) => {
    setSyncing(true);
    setSyncNotice(null);
    try {
      const res = await opsApi.startForAWB(token, awb);
      setTab('queue');
      setSelectedId(res.conversation_id);
      await refreshQueue();
    } catch (err) {
      if (!handleAuthError(err)) {
        setSyncNotice({
          kind: 'err',
          text: err instanceof Error ? err.message : 'Could not start outreach',
        });
      }
    } finally {
      setSyncing(false);
    }
  };

  const handleTakeover = async (active: boolean) => {
    if (!detail) return;
    setActionBusy(true);
    setActionNotice(null);
    try {
      await opsApi.toggleTakeover(token, detail.conversation_id, active, operatorName);
      setActionNotice({
        kind: 'ok',
        text: active
          ? 'Human takeover active — AI automation paused.'
          : 'AI automation resumed by operator.',
      });
      await Promise.all([refreshDetail(detail.conversation_id), refreshQueue()]);
    } catch (err) {
      if (!handleAuthError(err)) {
        setActionNotice({
          kind: 'err',
          text: err instanceof Error ? err.message : 'Takeover update failed',
        });
      }
    } finally {
      setActionBusy(false);
    }
  };

  const handleSendReply = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!detail || !replyText.trim()) return;
    setActionBusy(true);
    setActionNotice(null);
    try {
      await opsApi.sendOperatorMessage(token, detail.conversation_id, replyText.trim(), operatorName);
      setReplyText('');
      await Promise.all([refreshDetail(detail.conversation_id), refreshQueue()]);
    } catch (err) {
      if (!handleAuthError(err)) {
        setActionNotice({
          kind: 'err',
          text: err instanceof Error ? err.message : 'Reply blocked',
        });
      }
    } finally {
      setActionBusy(false);
    }
  };

  const handleRevealPII = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!detail || revealReason.trim().length < 3) return;
    setActionBusy(true);
    setActionNotice(null);
    try {
      const data = await opsApi.revealPII(
        token,
        detail.conversation_id,
        operatorName,
        revealReason.trim()
      );
      setRevealedPII(data);
      setRevealOpen(false);
      setRevealReason('');
      await refreshDetail(detail.conversation_id);
    } catch (err) {
      if (!handleAuthError(err)) {
        setActionNotice({
          kind: 'err',
          text:
            err instanceof ApiError && err.status === 403
              ? 'Admin role required to reveal customer PII.'
              : err instanceof Error
              ? err.message
              : 'Reveal failed',
        });
      }
    } finally {
      setActionBusy(false);
    }
  };

  const handleSimulateTimeout = async () => {
    if (!detail) return;
    setActionBusy(true);
    setActionNotice(null);
    try {
      await opsApi.simulateTimeout(token, detail.conversation_id);
      await Promise.all([refreshDetail(detail.conversation_id), refreshQueue()]);
    } catch (err) {
      if (!handleAuthError(err)) {
        setActionNotice({
          kind: 'err',
          text: err instanceof Error ? err.message : 'Timeout simulation unavailable',
        });
      }
    } finally {
      setActionBusy(false);
    }
  };

  const handleStartVoiceCall = async () => {
    if (!detail) return;
    setActionBusy(true);
    setActionNotice(null);
    try {
      const res = await opsApi.startVoiceCall(token, detail.conversation_id, operatorName);
      setVoiceSession({
        conversationId: detail.conversation_id,
        awb: detail.awb,
        callId: res.call_id,
        bcp47Lang: res.bcp47_lang,
        language: res.language,
        initialState: res.state,
        initialGreeting: res.messages.map((m) => m.text).join(' '),
      });
    } catch (err) {
      if (!handleAuthError(err)) {
        setActionNotice({
          kind: 'err',
          text: err instanceof Error ? err.message : 'Could not start voice call',
        });
      }
    } finally {
      setActionBusy(false);
    }
  };

  const totalPages = Math.max(1, Math.ceil(total / PER_PAGE));

  if (!token) {
    return (
      <main className="min-h-screen flex items-center justify-center bg-slate-100 p-4">
        <form
          onSubmit={handleLogin}
          className="w-full max-w-md bg-white border border-slate-300 rounded-lg shadow-sm p-6 space-y-4"
        >
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-6 h-6 text-slate-800" />
            <div>
              <h1 className="text-lg font-bold text-slate-900">Dellivery NDR Rescue</h1>
              <p className="text-xs text-slate-500">Gurugram Operations Console — Sign In</p>
            </div>
          </div>
          {loginErr && (
            <div className="p-2.5 text-xs bg-red-50 border border-red-200 text-red-700 rounded">
              {loginErr}
            </div>
          )}
          <div>
            <label htmlFor="ops-operator-name" className="block text-xs font-medium text-slate-700 mb-1">
              Operator Name
            </label>
            <input
              id="ops-operator-name"
              name="operator_name"
              type="text"
              autoComplete="username"
              value={operatorName}
              onChange={(e) => setOperatorName(e.target.value)}
              className="w-full px-3 py-2 text-sm border border-slate-300 rounded focus:outline-none focus:ring-2 focus:ring-slate-500"
              placeholder="e.g. fatima"
            />
          </div>
          <div>
            <label htmlFor="ops-bearer-token" className="block text-xs font-medium text-slate-700 mb-1">
              Ops Bearer Token (Operator or Admin)
            </label>
            <input
              id="ops-bearer-token"
              name="ops_token"
              type="password"
              autoComplete="current-password"
              value={loginInput}
              onChange={(e) => setLoginInput(e.target.value)}
              className="w-full px-3 py-2 text-sm border border-slate-300 rounded focus:outline-none focus:ring-2 focus:ring-slate-500"
              placeholder="Paste OPS_API_KEY or OPS_ADMIN_KEY"
            />
          </div>
          <button
            type="submit"
            disabled={authChecking}
            className="w-full py-2 text-sm font-semibold bg-slate-900 text-white rounded hover:bg-slate-800 disabled:bg-slate-500"
          >
            {authChecking ? 'Verifying...' : 'Open Ops Console'}
          </button>
        </form>
      </main>
    );
  }

  return (
    <div className="min-h-screen flex flex-col bg-slate-100">
      {/* Header */}
      <header className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 bg-slate-900 text-white">
        <div className="flex items-center gap-4">
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-5 h-5 text-emerald-400" />
            <span className="font-bold text-sm tracking-tight">Dellivery NDR Rescue</span>
            <span className="text-[11px] px-1.5 py-0.5 rounded bg-slate-700 text-slate-200 uppercase">
              {role || 'ops'}
            </span>
          </div>
          <nav className="flex gap-1 text-xs">
            <button
              onClick={() => setTab('queue')}
              className={`px-2.5 py-1 rounded ${
                tab === 'queue'
                  ? 'bg-white text-slate-900 font-semibold'
                  : 'text-slate-300 hover:bg-slate-800'
              }`}
            >
              Conversations ({total})
            </button>
            <button
              onClick={() => setTab('inbox')}
              className={`px-2.5 py-1 rounded ${
                tab === 'inbox'
                  ? 'bg-white text-slate-900 font-semibold'
                  : 'text-slate-300 hover:bg-slate-800'
              }`}
            >
              Uncontacted NDRs ({uncontacted.length})
            </button>
            <button
              onClick={() => setTab('brands')}
              className={`px-2.5 py-1 rounded flex items-center gap-1 ${
                tab === 'brands'
                  ? 'bg-white text-slate-900 font-semibold'
                  : 'text-slate-300 hover:bg-slate-800'
              }`}
            >
              <Store className="w-3.5 h-3.5" /> Brands ({brands.length})
            </button>
          </nav>
        </div>
        <div className="flex items-center gap-2 text-xs">
          <span className="text-slate-300 hidden sm:inline">Operator: {operatorName}</span>
          <button
            onClick={handleSyncTMS}
            disabled={syncing}
            className="flex items-center gap-1 px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-700 disabled:bg-slate-700 font-medium"
            title="Poll live open NDRs from Dellivery TMS"
          >
            <CloudDownload className="w-3.5 h-3.5" />
            {syncing ? 'Syncing...' : 'Sync Live TMS'}
          </button>
          <button
            onClick={refreshQueue}
            className="flex items-center gap-1 px-2 py-1 rounded bg-slate-800 hover:bg-slate-700"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${listLoading ? 'animate-spin' : ''}`} />
            Refresh
          </button>
          <button
            onClick={handleLogout}
            className="flex items-center gap-1 px-2 py-1 rounded bg-slate-800 hover:bg-red-700"
          >
            <LogOut className="w-3.5 h-3.5" /> Sign Out
          </button>
        </div>
      </header>

      {syncNotice && (
        <div
          className={`px-4 py-1.5 text-xs border-b flex items-center justify-between ${
            syncNotice.kind === 'ok'
              ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
              : 'bg-red-50 border-red-200 text-red-700'
          }`}
        >
          <span>{syncNotice.text}</span>
          <button onClick={() => setSyncNotice(null)} className="text-[11px] underline">
            Dismiss
          </button>
        </div>
      )}

      <MetricsBar metrics={metrics} loading={listLoading} />

      {tab === 'brands' ? (
        <BrandsView
          token={token}
          brands={brands}
          role={role}
          operatorName={operatorName}
          onUpdated={refreshQueue}
        />
      ) : tab === 'inbox' ? (
        <main className="p-4 flex-1 overflow-auto">
          <div className="bg-white border border-slate-200 rounded-lg overflow-hidden">
            <div className="px-4 py-2.5 bg-slate-50 border-b border-slate-200 flex items-center justify-between">
              <h2 className="text-xs font-bold uppercase text-slate-700">
                Synced Live NDRs Not Yet Contacted
              </h2>
              <span className="text-[11px] text-slate-500">
                Click "Sync Live TMS" above to pull fresh NDRs
              </span>
            </div>
            {uncontacted.length === 0 ? (
              <div className="p-8 text-center text-xs text-slate-500">
                No uncontacted NDRs in queue. Sync from the live TMS to pull real shipments.
              </div>
            ) : (
              <table className="w-full text-left text-xs">
                <thead className="bg-slate-50 border-b border-slate-200 text-slate-600 uppercase text-[10px]">
                  <tr>
                    <th className="px-4 py-2">AWB</th>
                    <th className="px-4 py-2">Brand</th>
                    <th className="px-4 py-2">City / Pin</th>
                    <th className="px-4 py-2">Attempt</th>
                    <th className="px-4 py-2">COD</th>
                    <th className="px-4 py-2">Pref Lang</th>
                    <th className="px-4 py-2 text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200">
                  {uncontacted.map((u) => (
                    <tr key={u.awb} className="hover:bg-slate-50">
                      <td className="px-4 py-2 font-mono font-semibold">{u.awb}</td>
                      <td className="px-4 py-2">{u.brand_name}</td>
                      <td className="px-4 py-2">
                        {u.city} ({u.pincode})
                      </td>
                      <td className="px-4 py-2">#{u.attempt_no ?? '—'}</td>
                      <td className="px-4 py-2">₹{u.cod_amount ?? '—'}</td>
                      <td className="px-4 py-2 uppercase">{u.preferred_language || 'auto'}</td>
                      <td className="px-4 py-2 text-right">
                        <button
                          disabled={syncing}
                          onClick={() => handleStartForAWB(u.awb)}
                          className="px-2.5 py-1 text-[11px] font-semibold bg-slate-900 text-white rounded hover:bg-slate-800 disabled:bg-slate-300"
                        >
                          Start Outreach
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </main>
      ) : (
        <main className="flex-1 grid grid-cols-1 lg:grid-cols-12 min-h-0 overflow-hidden">
          {/* LEFT: Queue & Filters */}
          <section className="lg:col-span-3 flex flex-col border-r border-slate-200 bg-white min-h-0">
            <div className="p-2.5 border-b border-slate-200 space-y-2 bg-slate-50">
              <div className="relative">
                <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-2.5" />
                <input
                  id="filter-search-awb"
                  name="q"
                  aria-label="Search AWB"
                  type="text"
                  value={filters.q}
                  onChange={(e) => updateFilter('q', e.target.value)}
                  placeholder="Search AWB..."
                  className="w-full pl-8 pr-2 py-1.5 text-xs border border-slate-300 rounded bg-white"
                />
              </div>
              <div className="grid grid-cols-2 gap-1.5">
                <select
                  id="filter-status"
                  name="status"
                  aria-label="Filter shipment status"
                  value={filters.status}
                  onChange={(e) => updateFilter('status', e.target.value)}
                  className="text-[11px] px-1.5 py-1 border border-slate-300 rounded bg-white"
                >
                  <option value="">All TMS Status</option>
                  <option value="NDR">NDR</option>
                  <option value="REATTEMPT_SCHEDULED">Reattempt Scheduled</option>
                  <option value="RTO_CONFIRMED">RTO Confirmed</option>
                </select>
                <select
                  id="filter-state"
                  name="state"
                  aria-label="Filter resolution state"
                  value={filters.state}
                  onChange={(e) => updateFilter('state', e.target.value)}
                  className="text-[11px] px-1.5 py-1 border border-slate-300 rounded bg-white"
                >
                  <option value="">All States</option>
                  <option value="GREETING_SENT">Greeting Sent</option>
                  <option value="COLLECTING">Collecting</option>
                  <option value="AWAITING_PINCODE_FIX">Pincode Fix</option>
                  <option value="AWAITING_CONFIRMATION">Awaiting Confirm</option>
                  <option value="RESOLVED">Resolved</option>
                  <option value="REMINDER_SENT">Reminder Sent</option>
                  <option value="ESCALATED_NO_REPLY">Escalated</option>
                  <option value="NEEDS_OPS_RECONCILIATION">Needs Reconcile</option>
                  <option value="HUMAN_TAKEOVER">Human Takeover</option>
                  <option value="OPTED_OUT">Opted Out</option>
                  <option value="CLOSED_ABUSE">Closed (Abuse)</option>
                </select>
                <select
                  id="filter-reason-code"
                  name="reason_code"
                  aria-label="Filter reason code"
                  value={filters.reason_code}
                  onChange={(e) => updateFilter('reason_code', e.target.value)}
                  className="text-[11px] px-1.5 py-1 border border-slate-300 rounded bg-white"
                >
                  <option value="">All Reasons</option>
                  <option value="CUSTOMER_NOT_REACHABLE">Unreachable</option>
                  <option value="ADDRESS_ISSUE">Address Issue</option>
                  <option value="FUTURE_DELIVERY_REQUESTED">Future Slot</option>
                  <option value="CUSTOMER_REFUSED">Refused</option>
                  <option value="COD_NOT_READY">COD Not Ready</option>
                </select>
                <select
                  id="filter-language"
                  name="language"
                  aria-label="Filter language"
                  value={filters.language}
                  onChange={(e) => updateFilter('language', e.target.value)}
                  className="text-[11px] px-1.5 py-1 border border-slate-300 rounded bg-white"
                >
                  <option value="">All Languages</option>
                  <option value="en">English</option>
                  <option value="hinglish">Hinglish</option>
                  <option value="hi">Hindi (HI)</option>
                  <option value="ta">Tamil (TA)</option>
                </select>
                <select
                  id="filter-brand"
                  name="brand"
                  aria-label="Filter brand"
                  value={filters.brand}
                  onChange={(e) => updateFilter('brand', e.target.value)}
                  className="text-[11px] px-1.5 py-1 border border-slate-300 rounded bg-white"
                >
                  <option value="">All Brands</option>
                  {brands.map((b) => (
                    <option key={b.brand_name} value={b.brand_name}>
                      {b.brand_name}
                    </option>
                  ))}
                </select>
                <select
                  id="filter-attempt-no"
                  name="attempt_no"
                  aria-label="Filter attempt number"
                  value={filters.attempt_no}
                  onChange={(e) => updateFilter('attempt_no', e.target.value)}
                  className="text-[11px] px-1.5 py-1 border border-slate-300 rounded bg-white"
                >
                  <option value="">All Attempts</option>
                  <option value="1">Attempt 1</option>
                  <option value="2">Attempt 2</option>
                </select>
              </div>
            </div>

            <div className="flex-1 overflow-y-auto divide-y divide-slate-200 max-h-[calc(100vh-300px)]">
              {listError ? (
                <div className="p-4 text-center space-y-2">
                  <AlertTriangle className="w-5 h-5 text-red-600 mx-auto" />
                  <p className="text-xs text-red-700">{listError}</p>
                  <button
                    onClick={refreshQueue}
                    className="px-3 py-1 text-xs bg-slate-900 text-white rounded"
                  >
                    Retry
                  </button>
                </div>
              ) : listLoading && items.length === 0 ? (
                <div className="p-4 text-xs text-slate-500">Loading NDR queue...</div>
              ) : items.length === 0 ? (
                <div className="p-6 text-center text-xs text-slate-500">
                  No matching NDR conversations found.
                </div>
              ) : (
                items.map((item) => {
                  const selected = item.conversation_id === selectedId;
                  return (
                    <button
                      key={item.conversation_id}
                      onClick={() => setSelectedId(item.conversation_id)}
                      className={`w-full text-left p-2.5 hover:bg-slate-50 transition ${
                        selected
                          ? 'bg-slate-100 border-l-4 border-slate-900'
                          : 'border-l-4 border-transparent'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-1">
                        <span className="font-mono text-xs font-bold text-slate-900">
                          {item.awb}
                        </span>
                        <span className="text-[10px] font-medium px-1.5 py-0.5 rounded bg-slate-200 text-slate-700 uppercase">
                          {item.language}
                        </span>
                      </div>
                      <div className="text-[11px] text-slate-600 mt-0.5">
                        {item.brand_name} · {shortReason(item.reason_code)}
                      </div>
                      <div className="flex flex-wrap gap-1 mt-1.5">
                        <span
                          className={`text-[10px] px-1.5 py-0.5 rounded border font-medium ${stateBadgeClass(
                            item.state,
                            item.verified_rescued
                          )}`}
                        >
                          {item.human_takeover ? 'HUMAN TAKEOVER' : item.state.replace(/_/g, ' ')}
                        </span>
                        {item.latest_write && (
                          <span
                            className={`text-[10px] px-1.5 py-0.5 rounded border ${writeStatusClass(
                              item.latest_write.status
                            )}`}
                          >
                            TMS: {item.latest_write.status}
                          </span>
                        )}
                      </div>
                    </button>
                  );
                })
              )}
            </div>

            {/* Pagination Footer */}
            <div className="px-2.5 py-2 border-t border-slate-200 bg-slate-50 flex items-center justify-between text-[11px] text-slate-600">
              <span>
                Page {page}/{totalPages} ({total})
              </span>
              <div className="flex gap-1">
                <button
                  disabled={page <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  className="p-1 border border-slate-300 rounded bg-white disabled:opacity-40"
                >
                  <ChevronLeft className="w-3.5 h-3.5" />
                </button>
                <button
                  disabled={page >= totalPages}
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  className="p-1 border border-slate-300 rounded bg-white disabled:opacity-40"
                >
                  <ChevronRight className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          </section>

          {/* CENTER: Conversation Detail */}
          <section className="lg:col-span-5 flex flex-col border-r border-slate-200 bg-slate-50 min-h-0">
            {detailError ? (
              <div className="p-6 text-center space-y-2">
                <AlertTriangle className="w-6 h-6 text-red-600 mx-auto" />
                <p className="text-xs text-red-700">{detailError}</p>
                {selectedId && (
                  <button
                    onClick={() => refreshDetail(selectedId)}
                    className="px-3 py-1 text-xs bg-slate-900 text-white rounded"
                  >
                    Retry
                  </button>
                )}
              </div>
            ) : detailLoading && !detail ? (
              <div className="p-6 text-xs text-slate-500">Loading conversation...</div>
            ) : !detail ? (
              <div className="p-6 text-xs text-slate-500">
                Select an NDR conversation from the queue.
              </div>
            ) : (
              <>
                {detail.human_takeover && (
                  <div className="px-3 py-2 bg-indigo-700 text-white text-xs font-semibold flex items-center justify-between">
                    <span className="flex items-center gap-1.5">
                      <Hand className="w-4 h-4" />
                      HUMAN TAKEOVER ACTIVE — AI automation paused ({detail.assigned_operator})
                    </span>
                    <button
                      disabled={actionBusy}
                      onClick={() => handleTakeover(false)}
                      className="px-2 py-1 bg-white text-indigo-800 rounded text-[11px] font-bold hover:bg-indigo-50 flex items-center gap-1"
                    >
                      <Play className="w-3 h-3" /> Resume AI
                    </button>
                  </div>
                )}
                {detail.state === 'NEEDS_OPS_RECONCILIATION' && (
                  <div className="px-3 py-2 bg-red-700 text-white text-xs font-semibold flex items-center gap-1.5">
                    <ShieldAlert className="w-4 h-4" />
                    TMS WRITE UNCERTAIN — Outcome NOT verified yet. Do NOT treat as rescued!
                  </div>
                )}
                {detail.shipment.opted_out && (
                  <div className="px-3 py-2 bg-slate-800 text-white text-xs font-semibold flex items-center gap-1.5">
                    <AlertTriangle className="w-4 h-4 text-amber-400" />
                    CUSTOMER OPTED OUT — Outbound messages & RTO permanently blocked.
                  </div>
                )}

                <div className="px-3 py-2.5 bg-white border-b border-slate-200 flex items-center justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-mono font-bold text-sm">{detail.awb}</span>
                      <span
                        className={`text-[10px] px-1.5 py-0.5 rounded border font-semibold ${stateBadgeClass(
                          detail.state,
                          detail.verified_rescued
                        )}`}
                      >
                        {detail.verified_rescued ? 'VERIFIED RESCUED' : detail.state}
                      </span>
                    </div>
                    <div className="text-[11px] text-slate-500">
                      {detail.brand_name} · {shortReason(detail.reason_code)} · lang:{' '}
                      {detail.language} · reminders: {detail.reminder_count}/1
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5">
                    {!detail.human_takeover &&
                      !detail.shipment.opted_out &&
                      ['ESCALATED_NO_REPLY', 'REMINDER_SENT'].includes(detail.state) && (
                        <button
                          disabled={actionBusy}
                          onClick={handleStartVoiceCall}
                          className="px-2.5 py-1.5 text-xs font-semibold rounded bg-amber-600 text-white hover:bg-amber-700 flex items-center gap-1"
                          title="Launch outbound voice simulator (Web Speech STT/TTS) for non-responder"
                        >
                          <PhoneCall className="w-3.5 h-3.5" /> Voice Call
                        </button>
                      )}
                    {!detail.human_takeover && !detail.shipment.opted_out && (
                      <button
                        disabled={actionBusy}
                        onClick={() => handleTakeover(true)}
                        className="px-2.5 py-1.5 text-xs font-semibold rounded bg-indigo-600 text-white hover:bg-indigo-700 flex items-center gap-1"
                      >
                        <Hand className="w-3.5 h-3.5" /> Take Over
                      </button>
                    )}
                    {!detail.shipment.opted_out &&
                      !detail.human_takeover &&
                      [
                        'GREETING_SENT',
                        'COLLECTING',
                        'AWAITING_CONFIRMATION',
                        'AWAITING_PINCODE_FIX',
                        'REMINDER_SENT',
                      ].includes(detail.state) && (
                        <button
                          disabled={actionBusy}
                          onClick={handleSimulateTimeout}
                          className="px-2 py-1.5 text-[11px] rounded border border-slate-300 bg-white hover:bg-slate-50 flex items-center gap-1"
                        >
                          <Clock className="w-3 h-3" /> Sim Timeout
                        </button>
                      )}
                  </div>
                </div>

                {actionNotice && (
                  <div
                    className={`mx-3 mt-2 px-2.5 py-1.5 text-xs rounded border ${
                      actionNotice.kind === 'ok'
                        ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
                        : 'bg-red-50 border-red-200 text-red-700'
                    }`}
                  >
                    {actionNotice.text}
                  </div>
                )}

                {detail.state === 'AWAITING_CONFIRMATION' && detail.pending_summary_masked && (
                  <div className="mx-3 mt-2 px-2.5 py-1.5 text-xs rounded border bg-amber-50 border-amber-300 text-amber-900">
                    <strong>Pending Customer Confirmation:</strong> {detail.pending_summary_masked}{' '}
                    (not written to TMS yet)
                  </div>
                )}

                <div className="flex-1 overflow-y-auto p-3 space-y-2 max-h-[calc(100vh-370px)]">
                  {detail.messages.map((m) => {
                    const isCust = m.role === 'customer';
                    const isHuman = m.role === 'human';
                    return (
                      <div key={m.id} className={`flex ${isCust ? 'justify-start' : 'justify-end'}`}>
                        <div
                          className={`max-w-[85%] rounded-lg px-3 py-2 text-xs shadow-sm border ${
                            isCust
                              ? 'bg-white border-slate-200 text-slate-900'
                              : isHuman
                              ? 'bg-indigo-600 border-indigo-700 text-white'
                              : 'bg-emerald-50 border-emerald-200 text-slate-900'
                          }`}
                        >
                          <div className="text-[10px] font-semibold opacity-75 mb-0.5 uppercase flex items-center gap-1.5">
                            <span>
                              {isCust ? 'Customer' : isHuman ? 'Human Operator' : 'AI Agent'} · #
                              {m.turn_no}
                            </span>
                            {m.channel === 'voice_sim' && (
                              <span className="px-1 py-0 rounded bg-amber-200 text-amber-900 text-[9px] font-bold">
                                VOICE
                              </span>
                            )}
                          </div>
                          <div className="whitespace-pre-wrap leading-relaxed">{m.text}</div>
                        </div>
                      </div>
                    );
                  })}
                </div>

                <form
                  onSubmit={handleSendReply}
                  className="p-2.5 bg-white border-t border-slate-200 flex gap-2"
                >
                  <input
                    type="text"
                    value={replyText}
                    onChange={(e) => setReplyText(e.target.value)}
                    disabled={!detail.human_takeover || detail.shipment.opted_out || actionBusy}
                    placeholder={
                      detail.shipment.opted_out
                        ? 'Blocked — customer opted out'
                        : detail.human_takeover
                        ? 'Type operator message...'
                        : 'Click "Take Over" above to reply as human'
                    }
                    className="flex-1 px-3 py-1.5 text-xs border border-slate-300 rounded disabled:bg-slate-100 disabled:text-slate-400"
                  />
                  <button
                    type="submit"
                    disabled={
                      !detail.human_takeover ||
                      detail.shipment.opted_out ||
                      !replyText.trim() ||
                      actionBusy
                    }
                    className="px-3 py-1.5 text-xs font-semibold rounded bg-indigo-600 text-white disabled:bg-slate-300 flex items-center gap-1"
                  >
                    <Send className="w-3.5 h-3.5" /> Send
                  </button>
                </form>
              </>
            )}
          </section>

          {/* RIGHT: Context, Manual Override, Ledger, Timeline & PII-Masked Traces */}
          <aside className="lg:col-span-4 bg-white overflow-y-auto p-3 space-y-4 max-h-[calc(100vh-160px)]">
            {!detail ? (
              <div className="text-xs text-slate-500 p-2">Shipment context will appear here.</div>
            ) : (
              <>
                <div className="border border-slate-200 rounded-md p-3 space-y-2">
                  <div className="flex items-center justify-between">
                    <h2 className="text-xs font-bold uppercase tracking-wide text-slate-700">
                      {revealedPII
                        ? 'Shipment & Customer (Revealed — Audited)'
                        : 'Shipment & Customer (Masked)'}
                    </h2>
                    {!revealedPII && role === 'admin' && (
                      <button
                        onClick={() => setRevealOpen((v) => !v)}
                        className="text-[11px] text-indigo-700 hover:underline flex items-center gap-1"
                      >
                        <Eye className="w-3 h-3" /> Reveal PII
                      </button>
                    )}
                    {!revealedPII && role !== 'admin' && (
                      <span className="text-[10px] text-slate-400">Admin only</span>
                    )}
                  </div>
                  <div className="grid grid-cols-2 gap-1.5 text-xs">
                    <div>
                      <span className="text-slate-500">TMS Status:</span>{' '}
                      <strong>{detail.shipment.status}</strong>
                    </div>
                    <div>
                      <span className="text-slate-500">Payment:</span>{' '}
                      <strong>{detail.shipment.payment_mode}</strong>
                    </div>
                    <div>
                      <span className="text-slate-500">COD Amount:</span>{' '}
                      <strong>₹{detail.shipment.cod_amount ?? '—'}</strong>
                    </div>
                    <div>
                      <span className="text-slate-500">Attempt #:</span>{' '}
                      <strong>{detail.shipment.attempt_no ?? '—'}</strong>
                    </div>
                    <div>
                      <span className="text-slate-500">City/Pin:</span>{' '}
                      <strong>
                        {detail.shipment.city} ({detail.shipment.pincode})
                      </strong>
                    </div>
                    <div>
                      <span className="text-slate-500">Next Slot:</span>{' '}
                      <strong>
                        {detail.shipment.next_attempt_date
                          ? `${detail.shipment.next_attempt_date} ${detail.shipment.next_attempt_slot}`
                          : '—'}
                      </strong>
                    </div>
                  </div>
                  <div className="text-[11px] text-slate-600 border-t border-slate-100 pt-1.5 space-y-0.5">
                    <div>
                      Name:{' '}
                      <strong>
                        {revealedPII
                          ? revealedPII.customer_name
                          : detail.shipment.customer_name_masked}
                      </strong>
                    </div>
                    <div>
                      Phone:{' '}
                      <strong className="font-mono">
                        {revealedPII
                          ? revealedPII.customer_phone
                          : detail.shipment.customer_phone_masked}
                      </strong>
                    </div>
                    <div>
                      Address:{' '}
                      <strong>
                        {revealedPII
                          ? [
                              revealedPII.address_line1,
                              revealedPII.address_landmark,
                              [revealedPII.city, revealedPII.pincode].filter(Boolean).join(' '),
                            ]
                              .filter(Boolean)
                              .join(', ')
                          : detail.shipment.address_masked}
                      </strong>
                    </div>
                    {detail.shipment.payment_link && (
                      <div className="truncate">
                        Pay Link:{' '}
                        <span className="font-mono text-indigo-700">
                          {detail.shipment.payment_link}
                        </span>
                      </div>
                    )}
                  </div>

                  {revealOpen && (
                    <form
                      onSubmit={handleRevealPII}
                      className="pt-2 border-t border-slate-200 space-y-1.5"
                    >
                      <input
                        type="text"
                        value={revealReason}
                        onChange={(e) => setRevealReason(e.target.value)}
                        placeholder="Mandatory audit reason (logged permanently)"
                        className="w-full px-2 py-1 text-xs border border-slate-300 rounded"
                      />
                      <button
                        type="submit"
                        disabled={revealReason.trim().length < 3 || actionBusy}
                        className="px-2.5 py-1 text-[11px] font-semibold bg-amber-600 text-white rounded disabled:bg-slate-300"
                      >
                        Log Audit & Reveal
                      </button>
                    </form>
                  )}
                </div>

                <ManualActionPanel
                  token={token}
                  detail={detail}
                  operatorName={operatorName}
                  onSuccess={async (msg) => {
                    setActionNotice({ kind: 'ok', text: msg });
                    await Promise.all([refreshDetail(detail.conversation_id), refreshQueue()]);
                  }}
                  onError={(msg) => setActionNotice({ kind: 'err', text: msg })}
                />

                <div className="border border-slate-200 rounded-md p-3 space-y-2">
                  <h2 className="text-xs font-bold uppercase tracking-wide text-slate-700">
                    TMS Write-Back & Idempotency ({detail.idempotency_ledger.length})
                  </h2>
                  {detail.idempotency_ledger.length === 0 ? (
                    <div className="text-xs text-slate-500">No TMS mutations attempted yet.</div>
                  ) : (
                    <div className="space-y-1.5">
                      {detail.idempotency_ledger.map((led) => (
                        <div
                          key={led.idempotency_key}
                          className={`p-2 rounded border text-[11px] ${writeStatusClass(led.status)}`}
                        >
                          <div className="flex items-center justify-between font-semibold">
                            <span className="flex items-center gap-1">
                              {(led.status === 'SUCCEEDED' ||
                                led.status === 'RECONCILED_SUCCEEDED') && (
                                <CheckCircle2 className="w-3.5 h-3.5" />
                              )}
                              {led.action} → {led.status}
                            </span>
                            <span>
                              HTTP {led.last_http_status ?? '—'} · {led.attempts}x
                            </span>
                          </div>
                          <div className="font-mono text-[10px] opacity-80 truncate mt-0.5">
                            Key: {led.idempotency_key}
                          </div>
                          {led.last_error_code && (
                            <div className="text-[10px] mt-0.5">Error: {led.last_error_code}</div>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                <div className="border border-slate-200 rounded-md p-3 space-y-2">
                  <h2 className="text-xs font-bold uppercase tracking-wide text-slate-700">
                    Shipment Timeline ({detail.timeline.length})
                  </h2>
                  <ol className="space-y-1.5 border-l-2 border-slate-200 pl-3">
                    {detail.timeline.map((ev) => (
                      <li key={ev.id} className="text-[11px]">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-semibold text-slate-800">{ev.event_type}</span>
                          <span className="text-[10px] text-slate-400 uppercase">{ev.source}</span>
                        </div>
                        <div className="text-slate-600">{ev.detail}</div>
                        <div className="text-[10px] text-slate-400">
                          {new Date(ev.occurred_at).toLocaleString()} · {ev.actor}
                        </div>
                      </li>
                    ))}
                  </ol>
                </div>

                <div className="border border-slate-200 rounded-md p-3 space-y-2">
                  <button
                    onClick={() => setShowTraces((v) => !v)}
                    className="w-full flex items-center justify-between text-xs font-bold uppercase tracking-wide text-slate-700"
                  >
                    <span>PII-Masked NLU/LLM Traces ({detail.llm_traces.length})</span>
                    <span className="text-[10px] text-indigo-700">
                      {showTraces ? 'Hide' : 'Inspect'}
                    </span>
                  </button>
                  {showTraces && (
                    <div className="space-y-1.5">
                      {detail.llm_traces.map((tr) => (
                        <div
                          key={tr.id}
                          className="p-2 rounded bg-slate-50 border border-slate-200 text-[10px] font-mono"
                        >
                          <div className="font-semibold text-slate-700">
                            {tr.provider}/{tr.model} · ₹{tr.cost_inr.toFixed(4)}
                          </div>
                          <div className="text-slate-600 break-words mt-0.5">
                            Prompt: {tr.prompt_masked}
                          </div>
                          <div className="text-slate-500 break-words mt-0.5">
                            Out: {JSON.stringify(tr.response_json)}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </>
            )}
          </aside>
        </main>
      )}

      {voiceSession && (
        <VoiceSimulatorModal
          token={token}
          conversationId={voiceSession.conversationId}
          awb={voiceSession.awb}
          operatorName={operatorName}
          initialCallId={voiceSession.callId}
          bcp47Lang={voiceSession.bcp47Lang}
          language={voiceSession.language}
          initialState={voiceSession.initialState}
          initialGreeting={voiceSession.initialGreeting}
          onClose={() => {
            const cid = voiceSession.conversationId;
            setVoiceSession(null);
            void Promise.all([refreshDetail(cid), refreshQueue()]);
          }}
        />
      )}
    </div>
  );
}
