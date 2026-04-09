import type React from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Pie, PieChart, ResponsiveContainer, Tooltip, Legend, Cell } from 'recharts';
import { portfolioApi } from '../api/portfolio';
import type { ParsedApiError } from '../api/error';
import { getParsedApiError } from '../api/error';
import { ApiErrorAlert, Card, Badge, ConfirmDialog } from '../components/common';
import { toDateInputValue } from '../utils/format';
import type {
  PortfolioAccountItem,
  PortfolioCashDirection,
  PortfolioCashLedgerListItem,
  PortfolioCorporateActionListItem,
  PortfolioCorporateActionType,
  PortfolioCostMethod,
  PortfolioFxRefreshResponse,
  PortfolioImportBrokerItem,
  PortfolioImportCommitResponse,
  PortfolioImportParseResponse,
  PortfolioPositionItem,
  PortfolioRiskResponse,
  PortfolioSide,
  PortfolioSnapshotResponse,
  PortfolioTradeListItem,
} from '../types/portfolio';

const PIE_COLORS = ['#00d4ff', '#00ff88', '#ffaa00', '#ff7a45', '#7f8cff', '#ff4466'];
const DEFAULT_PAGE_SIZE = 20;
const FALLBACK_BROKERS: PortfolioImportBrokerItem[] = [
  { broker: 'huatai', aliases: [], displayName: '华泰' },
  { broker: 'citic', aliases: ['zhongxin'], displayName: '中信' },
  { broker: 'cmb', aliases: ['cmbchina', 'zhaoshang'], displayName: '招商' },
];

type AccountOption = 'all' | number;
type EventType = 'trade' | 'cash' | 'corporate';
type ManualEntryTab = 'on_exchange' | 'otc_fund';
type PositionTab = 'on_exchange' | 'otc_fund';

type FlatPosition = PortfolioPositionItem & {
  accountId: number;
  accountName: string;
};

type PendingDelete =
  | { eventType: 'trade'; id: number; message: string }
  | { eventType: 'cash'; id: number; message: string }
  | { eventType: 'corporate'; id: number; message: string };

type FxRefreshFeedback = {
  tone: 'neutral' | 'success' | 'warning';
  text: string;
};

type FxRefreshContext = {
  viewKey: string;
  requestId: number;
};

function getTodayIso(): string {
  return toDateInputValue(new Date());
}

function formatMoney(value: number | undefined | null, currency = 'CNY'): string {
  if (value == null || Number.isNaN(value)) return '--';
  return `${currency} ${Number(value).toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

function formatPct(value: number | undefined | null): string {
  if (value == null || Number.isNaN(value)) return '--';
  return `${value.toFixed(2)}%`;
}

function formatSideLabel(value: PortfolioSide): string {
  return value === 'buy' ? '买入' : '卖出';
}

function formatCashDirectionLabel(value: PortfolioCashDirection): string {
  return value === 'in' ? '流入' : '流出';
}

function formatCorporateActionLabel(value: PortfolioCorporateActionType): string {
  return value === 'cash_dividend' ? '现金分红' : '拆并股调整';
}

function formatBrokerLabel(value: string, displayName?: string): string {
  if (displayName && displayName.trim()) return `${value}（${displayName.trim()}）`;
  if (value === 'huatai') return 'huatai（华泰）';
  if (value === 'citic') return 'citic（中信）';
  if (value === 'cmb') return 'cmb（招商）';
  return value;
}

function buildFxRefreshFeedback(data: PortfolioFxRefreshResponse): FxRefreshFeedback {
  if (data.refreshEnabled === false) {
    return {
      tone: 'neutral',
      text: '汇率在线刷新已被禁用。',
    };
  }

  if (data.pairCount === 0) {
    return {
      tone: 'neutral',
      text: '当前范围无可刷新的汇率对。',
    };
  }

  if (data.updatedCount > 0 && data.staleCount === 0 && data.errorCount === 0) {
    return {
      tone: 'success',
      text: `汇率已刷新，共更新 ${data.updatedCount} 对。`,
    };
  }

  const summary = `更新 ${data.updatedCount} 对，仍过期 ${data.staleCount} 对，失败 ${data.errorCount} 对。`;
  if (data.staleCount > 0) {
    return {
      tone: 'warning',
      text: `已尝试刷新，但仍有部分货币对使用 stale/fallback 汇率。${summary}`,
    };
  }

  return {
    tone: 'warning',
    text: `在线刷新未完全成功。${summary}`,
  };
}

const PortfolioPage: React.FC = () => {
  // Set page title
  useEffect(() => {
    document.title = '持仓分析 - DSA';
  }, []);

  const [accounts, setAccounts] = useState<PortfolioAccountItem[]>([]);
  const [selectedAccount, setSelectedAccount] = useState<AccountOption>('all');
  const [showCreateAccount, setShowCreateAccount] = useState(false);
  const [pendingDeleteAccountId, setPendingDeleteAccountId] = useState<number | null>(null);
  const [accountDeleting, setAccountDeleting] = useState(false);
  const [accountCreating, setAccountCreating] = useState(false);
  const [accountCreateError, setAccountCreateError] = useState<string | null>(null);
  const [accountCreateSuccess, setAccountCreateSuccess] = useState<string | null>(null);
  const [accountForm, setAccountForm] = useState({
    name: '',
    broker: 'Demo',
    market: 'cn' as 'cn' | 'hk' | 'us',
    baseCurrency: 'CNY',
  });
  const [costMethod, setCostMethod] = useState<PortfolioCostMethod>('fifo');
  const [snapshot, setSnapshot] = useState<PortfolioSnapshotResponse | null>(null);
  const [risk, setRisk] = useState<PortfolioRiskResponse | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [fxRefreshing, setFxRefreshing] = useState(false);
  const [fxRefreshFeedback, setFxRefreshFeedback] = useState<FxRefreshFeedback | null>(null);
  const [error, setError] = useState<ParsedApiError | null>(null);
  const [riskWarning, setRiskWarning] = useState<string | null>(null);
  const [writeWarning, setWriteWarning] = useState<string | null>(null);

  const [brokers, setBrokers] = useState<PortfolioImportBrokerItem[]>([]);
  const [selectedBroker, setSelectedBroker] = useState('huatai');
  const [csvFile, setCsvFile] = useState<File | null>(null);
  const [csvDryRun, setCsvDryRun] = useState(true);
  const [csvParsing, setCsvParsing] = useState(false);
  const [csvCommitting, setCsvCommitting] = useState(false);
  const [csvParseResult, setCsvParseResult] = useState<PortfolioImportParseResponse | null>(null);
  const [csvCommitResult, setCsvCommitResult] = useState<PortfolioImportCommitResponse | null>(null);
  const [brokerLoadWarning, setBrokerLoadWarning] = useState<string | null>(null);

  const [eventType, setEventType] = useState<EventType>('trade');
  const [eventDateFrom, setEventDateFrom] = useState('');
  const [eventDateTo, setEventDateTo] = useState('');
  const [eventSymbol, setEventSymbol] = useState('');
  const [eventSide, setEventSide] = useState<'' | PortfolioSide>('');
  const [eventDirection, setEventDirection] = useState<'' | PortfolioCashDirection>('');
  const [eventActionType, setEventActionType] = useState<'' | PortfolioCorporateActionType>('');
  const [eventPage, setEventPage] = useState(1);
  const [eventTotal, setEventTotal] = useState(0);
  const [eventLoading, setEventLoading] = useState(false);
  const [tradeEvents, setTradeEvents] = useState<PortfolioTradeListItem[]>([]);
  const [cashEvents, setCashEvents] = useState<PortfolioCashLedgerListItem[]>([]);
  const [corporateEvents, setCorporateEvents] = useState<PortfolioCorporateActionListItem[]>([]);
  const [pendingDelete, setPendingDelete] = useState<PendingDelete | null>(null);
  const [deleteLoading, setDeleteLoading] = useState(false);

  const [tradeForm, setTradeForm] = useState({
    symbol: '',
    tradeDate: getTodayIso(),
    side: 'buy' as PortfolioSide,
    quantity: '',
    price: '',
    fee: '',
    tax: '',
    tradeUid: '',
    note: '',
  });

  const [manualEntryTab, setManualEntryTab] = useState<ManualEntryTab>('on_exchange');
  const [positionTab, setPositionTab] = useState<PositionTab>('on_exchange');
  const [fundQuery, setFundQuery] = useState('');
  const [fundSuggestions, setFundSuggestions] = useState<{ fundCode: string; fundName: string }[]>([]);
  const [fundSuggestionOpen, setFundSuggestionOpen] = useState(false);
  const [fundSnapshotLoading, setFundSnapshotLoading] = useState(false);
  const [fundSnapshotError, setFundSnapshotError] = useState<string | null>(null);
  const [otcFundForm, setOtcFundForm] = useState({
    fundCode: '',
    fundName: '',
    currentAmount: '',
    holdingProfitLoss: '',
    purchaseDate: getTodayIso(),
    latestNav: '',
    purchaseFeeRate: '',
    holdingSharesOverride: '',
    costNavOverride: '',
  });
  const [otcSubmitLoading, setOtcSubmitLoading] = useState(false);
  const [otcSubmitFeedback, setOtcSubmitFeedback] = useState<string | null>(null);
  const [otcImageFile, setOtcImageFile] = useState<File | null>(null);
  const [otcImageExtractLoading, setOtcImageExtractLoading] = useState(false);
  const [otcImageExtractError, setOtcImageExtractError] = useState<string | null>(null);
  const [otcImageExtractItems, setOtcImageExtractItems] = useState<any[]>([]);
  const [cashForm, setCashForm] = useState({
    eventDate: getTodayIso(),
    direction: 'in' as PortfolioCashDirection,
    amount: '',
    currency: '',
    note: '',
  });
  const [corpForm, setCorpForm] = useState({
    symbol: '',
    effectiveDate: getTodayIso(),
    actionType: 'cash_dividend' as PortfolioCorporateActionType,
    cashDividendPerShare: '',
    splitRatio: '',
    note: '',
  });

  const queryAccountId = selectedAccount === 'all' ? undefined : selectedAccount;
  const refreshViewKey = `${selectedAccount === 'all' ? 'all' : `account:${selectedAccount}`}:cost:${costMethod}`;
  const refreshContextRef = useRef<FxRefreshContext>({ viewKey: refreshViewKey, requestId: 0 });
  const hasAccounts = accounts.length > 0;
  const writableAccount = selectedAccount === 'all' ? undefined : accounts.find((item) => item.id === selectedAccount);
  const writableAccountId = writableAccount?.id;
  const writeBlocked = !writableAccountId;
  const totalEventPages = Math.max(1, Math.ceil(eventTotal / DEFAULT_PAGE_SIZE));
  const currentEventCount = eventType === 'trade'
    ? tradeEvents.length
    : eventType === 'cash'
      ? cashEvents.length
      : corporateEvents.length;

  const isActiveRefreshContext = (requestedViewKey: string, requestedRequestId: number) => {
    return (
      refreshContextRef.current.viewKey === requestedViewKey
      && refreshContextRef.current.requestId === requestedRequestId
    );
  };

  const loadAccounts = useCallback(async () => {
    try {
      const response = await portfolioApi.getAccounts(false);
      const items = response.accounts || [];
      setAccounts(items);
      setSelectedAccount((prev) => {
        if (items.length === 0) return 'all';
        if (prev !== 'all' && !items.some((item) => item.id === prev)) return items[0].id;
        return prev;
      });
      if (items.length === 0) setShowCreateAccount(true);
    } catch (err) {
      setError(getParsedApiError(err));
    }
  }, []);

  const loadBrokers = useCallback(async () => {
    try {
      const response = await portfolioApi.listImportBrokers();
      const brokerItems = response.brokers || [];
      if (brokerItems.length === 0) {
        setBrokers(FALLBACK_BROKERS);
        setBrokerLoadWarning('券商列表接口返回为空，已回退为内置券商列表（华泰/中信/招商）。');
        if (!FALLBACK_BROKERS.some((item) => item.broker === selectedBroker)) {
          setSelectedBroker(FALLBACK_BROKERS[0].broker);
        }
        return;
      }
      setBrokers(brokerItems);
      setBrokerLoadWarning(null);
      if (!brokerItems.some((item) => item.broker === selectedBroker)) {
        setSelectedBroker(brokerItems[0].broker);
      }
    } catch {
      setBrokers(FALLBACK_BROKERS);
      setBrokerLoadWarning('券商列表接口不可用，已回退为内置券商列表（华泰/中信/招商）。');
      if (!FALLBACK_BROKERS.some((item) => item.broker === selectedBroker)) {
        setSelectedBroker(FALLBACK_BROKERS[0].broker);
      }
    }
  }, [selectedBroker]);

  const loadSnapshotAndRisk = useCallback(async () => {
    setIsLoading(true);
    setRiskWarning(null);
    try {
      const snapshotData = await portfolioApi.getSnapshot({
        accountId: queryAccountId,
        costMethod,
      });
      setSnapshot(snapshotData);
      setError(null);

      try {
        const riskData = await portfolioApi.getRisk({
          accountId: queryAccountId,
          costMethod,
        });
        setRisk(riskData);
      } catch (riskErr) {
        setRisk(null);
        const parsed = getParsedApiError(riskErr);
        setRiskWarning(parsed.message || '风险数据获取失败，已降级为仅展示快照数据。');
      }
    } catch (err) {
      setSnapshot(null);
      setRisk(null);
      setError(getParsedApiError(err));
    } finally {
      setIsLoading(false);
    }
  }, [queryAccountId, costMethod]);

  const handleDeleteAccount = useCallback(async () => {
    if (!pendingDeleteAccountId) return;
    try {
      setAccountDeleting(true);
      await portfolioApi.deleteAccount(pendingDeleteAccountId);
      setPendingDeleteAccountId(null);
      await loadAccounts();
      await loadSnapshotAndRisk();
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setAccountDeleting(false);
    }
  }, [loadAccounts, loadSnapshotAndRisk, pendingDeleteAccountId]);

  const loadEventsPage = useCallback(async (page: number) => {
    setEventLoading(true);
    try {
      if (eventType === 'trade') {
        const response = await portfolioApi.listTrades({
          accountId: queryAccountId,
          dateFrom: eventDateFrom || undefined,
          dateTo: eventDateTo || undefined,
          symbol: eventSymbol || undefined,
          side: eventSide || undefined,
          page,
          pageSize: DEFAULT_PAGE_SIZE,
        });
        setTradeEvents(response.items || []);
        setEventTotal(response.total || 0);
      } else if (eventType === 'cash') {
        const response = await portfolioApi.listCashLedger({
          accountId: queryAccountId,
          dateFrom: eventDateFrom || undefined,
          dateTo: eventDateTo || undefined,
          direction: eventDirection || undefined,
          page,
          pageSize: DEFAULT_PAGE_SIZE,
        });
        setCashEvents(response.items || []);
        setEventTotal(response.total || 0);
      } else {
        const response = await portfolioApi.listCorporateActions({
          accountId: queryAccountId,
          dateFrom: eventDateFrom || undefined,
          dateTo: eventDateTo || undefined,
          symbol: eventSymbol || undefined,
          actionType: eventActionType || undefined,
          page,
          pageSize: DEFAULT_PAGE_SIZE,
        });
        setCorporateEvents(response.items || []);
        setEventTotal(response.total || 0);
      }
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setEventLoading(false);
    }
  }, [
    eventActionType,
    eventDateFrom,
    eventDateTo,
    eventDirection,
    eventSide,
    eventSymbol,
    eventType,
    queryAccountId,
  ]);

  const loadEvents = useCallback(async () => {
    await loadEventsPage(eventPage);
  }, [eventPage, loadEventsPage]);

  const refreshPortfolioData = useCallback(async (page = eventPage) => {
    await Promise.all([loadSnapshotAndRisk(), loadEventsPage(page)]);
  }, [eventPage, loadEventsPage, loadSnapshotAndRisk]);

  useEffect(() => {
    void loadAccounts();
    void loadBrokers();
  }, [loadAccounts, loadBrokers]);

  useEffect(() => {
    void loadSnapshotAndRisk();
  }, [loadSnapshotAndRisk]);

  useEffect(() => {
    void loadEvents();
  }, [loadEvents]);

  useEffect(() => {
    refreshContextRef.current = {
      viewKey: refreshViewKey,
      requestId: refreshContextRef.current.requestId + 1,
    };
    setFxRefreshing(false);
    setFxRefreshFeedback(null);
  }, [refreshViewKey]);

  useEffect(() => {
    setEventPage(1);
  }, [eventType, queryAccountId, eventDateFrom, eventDateTo, eventSymbol, eventSide, eventDirection, eventActionType]);

  useEffect(() => {
    if (!writeBlocked) {
      setWriteWarning(null);
    }
  }, [writeBlocked]);

  const positionRows: FlatPosition[] = useMemo(() => {
    if (!snapshot) return [];
    const rows: FlatPosition[] = [];
    for (const account of snapshot.accounts || []) {
      for (const position of account.positions || []) {
        rows.push({
          ...position,
          accountId: account.accountId,
          accountName: account.accountName,
        });
      }
    }
    rows.sort((a, b) => Number(b.marketValueBase || 0) - Number(a.marketValueBase || 0));
    return rows;
  }, [snapshot]);

  const isOtcFundSymbol = (symbol: string) => String(symbol || '').toUpperCase().startsWith('FUND');
  const positionRowsOnExchange = useMemo(
    () => positionRows.filter((row) => !isOtcFundSymbol(row.symbol)),
    [positionRows],
  );
  const positionRowsOtc = useMemo(
    () => positionRows.filter((row) => isOtcFundSymbol(row.symbol)),
    [positionRows],
  );

  const otcComputed = useMemo(() => {
    const amount = Number(otcFundForm.currentAmount);
    const pnl = Number(otcFundForm.holdingProfitLoss);
    const nav = Number(otcFundForm.latestNav);
    if (!Number.isFinite(amount) || !Number.isFinite(pnl)) {
      return { holdingCost: null, returnRate: null, shares: null, costNav: null };
    }
    const sharesOv = Number(otcFundForm.holdingSharesOverride);
    const costOv = Number(otcFundForm.costNavOverride);

    // If user provides overrides (e.g. Alipay detail page), prefer them for consistency.
    if (Number.isFinite(sharesOv) && sharesOv > 0 && Number.isFinite(costOv) && costOv > 0) {
      const holdingCost = sharesOv * costOv;
      const pnl2 = amount - holdingCost;
      const returnRate = holdingCost !== 0 ? (pnl2 / holdingCost) * 100 : 0;
      return { holdingCost, returnRate, shares: sharesOv, costNav: costOv };
    }

    const holdingCost = amount - pnl;
    const returnRate = holdingCost !== 0 ? (pnl / holdingCost) * 100 : 0;
    if (Number.isFinite(nav) && nav > 0) {
      const shares = amount / nav;
      const costNav = shares !== 0 ? holdingCost / shares : 0;
      return { holdingCost, returnRate, shares, costNav };
    }
    return { holdingCost, returnRate, shares: null, costNav: null };
  }, [otcFundForm.currentAmount, otcFundForm.holdingProfitLoss, otcFundForm.latestNav]);

  const handleFundQueryChange = useCallback((value: string) => {
    setFundQuery(value);
    setFundSuggestionOpen(Boolean(value.trim()));
  }, []);

  useEffect(() => {
    let cancelled = false;
    const q = fundQuery.trim();
    if (!q) {
      setFundSuggestions([]);
      return () => {};
    }
    const timer = setTimeout(() => {
      portfolioApi.searchFunds(q, 20)
        .then((res) => {
          if (cancelled) return;
          setFundSuggestions(res.items || []);
        })
        .catch(() => {
          if (cancelled) return;
          setFundSuggestions([]);
        });
    }, 350);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [fundQuery]);

  const applySelectedFund = useCallback((fundCode: string, fundName: string) => {
    setOtcFundForm((prev) => ({ ...prev, fundCode, fundName }));
    setFundQuery(`${fundCode} ${fundName}`.trim());
    setFundSuggestionOpen(false);
  }, []);

  const handleFetchFundSnapshot = useCallback(async () => {
    const code = (otcFundForm.fundCode || '').trim();
    if (!code) {
      setFundSnapshotError('请先选择基金代码/名称');
      return;
    }
    try {
      setFundSnapshotError(null);
      setFundSnapshotLoading(true);
      const snap = await portfolioApi.getFundSnapshot(code);
      setOtcFundForm((prev) => ({
        ...prev,
        fundName: prev.fundName || (snap.fundName ? String(snap.fundName) : ''),
        latestNav: snap.latestNav != null ? String(snap.latestNav) : prev.latestNav,
      }));
    } catch (err) {
      const parsed = getParsedApiError(err);
      setFundSnapshotError(parsed.message || '基金快照获取失败');
    } finally {
      setFundSnapshotLoading(false);
    }
  }, [otcFundForm.fundCode, otcFundForm.fundName]);

  const handleOtcFundSubmit = useCallback(async (e: React.FormEvent) => {
    e.preventDefault();
    if (!writableAccountId) {
      setWriteWarning('请先在右上角选择具体账户，再进行录入或导入提交。');
      return;
    }
    const codeOrName = otcFundForm.fundCode || otcFundForm.fundName || fundQuery.trim();
    if (!codeOrName.trim()) {
      setOtcSubmitFeedback('请填写基金代码/名称');
      return;
    }
    try {
      setWriteWarning(null);
      setOtcSubmitFeedback(null);
      setOtcSubmitLoading(true);
      const payload = await portfolioApi.submitOtcFundHolding({
        accountId: writableAccountId,
        fundCodeOrName: codeOrName.trim(),
        currentAmount: Number(otcFundForm.currentAmount),
        holdingProfitLoss: Number(otcFundForm.holdingProfitLoss),
        purchaseDate: otcFundForm.purchaseDate || undefined,
        latestNavOverride: otcFundForm.latestNav ? Number(otcFundForm.latestNav) : undefined,
        purchaseFeeRate: otcFundForm.purchaseFeeRate ? Number(otcFundForm.purchaseFeeRate) : undefined,
        holdingSharesOverride: otcFundForm.holdingSharesOverride ? Number(otcFundForm.holdingSharesOverride) : undefined,
        costNavOverride: otcFundForm.costNavOverride ? Number(otcFundForm.costNavOverride) : undefined,
      });
      const warn = (payload as any)?.warning as string | undefined;
      setOtcSubmitFeedback(warn ? `提交成功（降级）：${warn}` : '提交成功');
      await refreshPortfolioData();
      setOtcFundForm((prev) => ({ ...prev, currentAmount: '', holdingProfitLoss: '', holdingSharesOverride: '', costNavOverride: '' }));
    } catch (err) {
      const parsed = getParsedApiError(err);
      setOtcSubmitFeedback(parsed.message || '提交失败');
    } finally {
      setOtcSubmitLoading(false);
    }
  }, [fundQuery, otcFundForm, refreshPortfolioData, writableAccountId]);

  const handleExtractOtcFromImage = useCallback(async () => {
    if (!otcImageFile) return;
    setOtcImageExtractLoading(true);
    setOtcImageExtractError(null);
    try {
      const res = await portfolioApi.extractOtcFundHoldingsFromImage(otcImageFile);
      const items = Array.isArray((res as any)?.items) ? (res as any).items : [];
      setOtcImageExtractItems(items);
      if (items.length === 0) {
        setOtcImageExtractError((res as any)?.error ? String((res as any).error) : '未识别到基金条目（可换一张更清晰的截图）');
      }
    } catch (err) {
      const parsed = getParsedApiError(err);
      setOtcImageExtractError(parsed.message || '识别失败');
    } finally {
      setOtcImageExtractLoading(false);
    }
  }, [otcImageFile]);

  const handleImportExtractedOtc = useCallback(async () => {
    if (!writableAccountId) {
      setWriteWarning('请先在右上角选择具体账户，再进行录入或导入提交。');
      return;
    }
    const items = Array.isArray(otcImageExtractItems) ? otcImageExtractItems : [];
    if (items.length === 0) return;
    setOtcSubmitLoading(true);
    setOtcSubmitFeedback(null);
    try {
      let ok = 0;
      let fail = 0;
      for (const it of items) {
        const fundCode = String(it?.fundCode || '').trim();
        const fundName = typeof it?.fundName === 'string' ? it.fundName.trim() : '';
        const fundKey = fundName ? `${fundCode} ${fundName}` : fundCode;
        const currentAmount = Number(it?.currentAmount);
        const holdingProfitLoss = Number(it?.holdingProfitLoss);
        if (!fundCode || !Number.isFinite(currentAmount) || currentAmount <= 0 || !Number.isFinite(holdingProfitLoss)) {
          fail += 1;
          continue;
        }
        const holdingSharesOverride = Number(it?.holdingShares);
        const costNavOverride = Number(it?.costNav);
        try {
          await portfolioApi.submitOtcFundHolding({
            accountId: writableAccountId,
            fundCodeOrName: fundKey,
            currentAmount,
            holdingProfitLoss,
            holdingSharesOverride: Number.isFinite(holdingSharesOverride) && holdingSharesOverride > 0 ? holdingSharesOverride : undefined,
            costNavOverride: Number.isFinite(costNavOverride) && costNavOverride > 0 ? costNavOverride : undefined,
          });
          ok += 1;
        } catch {
          fail += 1;
        }
      }
      setOtcSubmitFeedback(`图片识别导入完成：成功 ${ok} 条，失败 ${fail} 条`);
      await refreshPortfolioData();
    } finally {
      setOtcSubmitLoading(false);
    }
  }, [otcImageExtractItems, refreshPortfolioData, writableAccountId]);

  const sectorPieData = useMemo(() => {
    const sectors = risk?.sectorConcentration?.topSectors || [];
    return sectors
      .slice(0, 6)
      .map((item) => ({
        name: item.sector,
        value: Number(item.weightPct || 0),
      }))
      .filter((item) => item.value > 0);
  }, [risk]);

  const positionFallbackPieData = useMemo(() => {
    if (!risk?.concentration?.topPositions?.length) {
      return [];
    }
    return risk.concentration.topPositions
      .slice(0, 6)
      .map((item) => ({
        name: item.symbol,
        value: Number(item.weightPct || 0),
      }))
      .filter((item) => item.value > 0);
  }, [risk]);

  const concentrationPieData = sectorPieData.length > 0 ? sectorPieData : positionFallbackPieData;
  const concentrationMode = sectorPieData.length > 0 ? 'sector' : 'position';

  const handleTradeSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!writableAccountId) {
      setWriteWarning('请先在右上角选择具体账户，再进行录入或导入提交。');
      return;
    }
    try {
      setWriteWarning(null);
      await portfolioApi.createTrade({
        accountId: writableAccountId,
        symbol: tradeForm.symbol,
        tradeDate: tradeForm.tradeDate,
        side: tradeForm.side,
        quantity: Number(tradeForm.quantity),
        price: Number(tradeForm.price),
        fee: Number(tradeForm.fee || 0),
        tax: Number(tradeForm.tax || 0),
        tradeUid: tradeForm.tradeUid || undefined,
        note: tradeForm.note || undefined,
      });
      await refreshPortfolioData();
      setTradeForm((prev) => ({ ...prev, symbol: '', tradeUid: '', note: '' }));
    } catch (err) {
      setError(getParsedApiError(err));
    }
  };

  const handleCashSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!writableAccountId) {
      setWriteWarning('请先在右上角选择具体账户，再进行录入或导入提交。');
      return;
    }
    try {
      setWriteWarning(null);
      await portfolioApi.createCashLedger({
        accountId: writableAccountId,
        eventDate: cashForm.eventDate,
        direction: cashForm.direction,
        amount: Number(cashForm.amount),
        currency: cashForm.currency || undefined,
        note: cashForm.note || undefined,
      });
      await refreshPortfolioData();
      setCashForm((prev) => ({ ...prev, note: '' }));
    } catch (err) {
      setError(getParsedApiError(err));
    }
  };

  const handleCorporateSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!writableAccountId) {
      setWriteWarning('请先在右上角选择具体账户，再进行录入或导入提交。');
      return;
    }
    try {
      setWriteWarning(null);
      await portfolioApi.createCorporateAction({
        accountId: writableAccountId,
        symbol: corpForm.symbol,
        effectiveDate: corpForm.effectiveDate,
        actionType: corpForm.actionType,
        cashDividendPerShare: corpForm.cashDividendPerShare ? Number(corpForm.cashDividendPerShare) : undefined,
        splitRatio: corpForm.splitRatio ? Number(corpForm.splitRatio) : undefined,
        note: corpForm.note || undefined,
      });
      await refreshPortfolioData();
      setCorpForm((prev) => ({ ...prev, symbol: '', note: '' }));
    } catch (err) {
      setError(getParsedApiError(err));
    }
  };

  const handleParseCsv = async () => {
    if (!csvFile) return;
    try {
      setCsvParsing(true);
      const parsed = await portfolioApi.parseCsvImport(selectedBroker, csvFile);
      setCsvParseResult(parsed);
      setCsvCommitResult(null);
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setCsvParsing(false);
    }
  };

  const handleCommitCsv = async () => {
    if (!csvFile) return;
    if (!writableAccountId) {
      setWriteWarning('请先在右上角选择具体账户，再进行录入或导入提交。');
      return;
    }
    try {
      setWriteWarning(null);
      setCsvCommitting(true);
      const committed = await portfolioApi.commitCsvImport(writableAccountId, selectedBroker, csvFile, csvDryRun);
      setCsvCommitResult(committed);
      if (!csvDryRun) {
        await refreshPortfolioData();
      }
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setCsvCommitting(false);
    }
  };

  const openDeleteDialog = (item: PendingDelete) => {
    if (!writableAccountId) {
      setWriteWarning('请先在右上角选择具体账户，再进行删除修正。');
      return;
    }
    setPendingDelete(item);
  };

  const handleConfirmDelete = async () => {
    if (!pendingDelete || deleteLoading) return;
    if (!writableAccountId) {
      setWriteWarning('请先在右上角选择具体账户，再进行删除修正。');
      setPendingDelete(null);
      return;
    }

    const nextPage = currentEventCount === 1 && eventPage > 1 ? eventPage - 1 : eventPage;
    try {
      setDeleteLoading(true);
      setWriteWarning(null);
      if (pendingDelete.eventType === 'trade') {
        await portfolioApi.deleteTrade(pendingDelete.id);
      } else if (pendingDelete.eventType === 'cash') {
        await portfolioApi.deleteCashLedger(pendingDelete.id);
      } else {
        await portfolioApi.deleteCorporateAction(pendingDelete.id);
      }
      setPendingDelete(null);
      if (nextPage !== eventPage) {
        setEventPage(nextPage);
      }
      await refreshPortfolioData(nextPage);
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setDeleteLoading(false);
    }
  };

  const handleCreateAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    const name = accountForm.name.trim();
    if (!name) {
      setAccountCreateError('账户名称不能为空。');
      setAccountCreateSuccess(null);
      return;
    }
    try {
      setAccountCreating(true);
      setAccountCreateError(null);
      setAccountCreateSuccess(null);
      const created = await portfolioApi.createAccount({
        name,
        broker: accountForm.broker.trim() || undefined,
        market: accountForm.market,
        baseCurrency: accountForm.baseCurrency.trim() || 'CNY',
      });
      await loadAccounts();
      setSelectedAccount(created.id);
      setShowCreateAccount(false);
      setWriteWarning(null);
      setAccountForm({
        name: '',
        broker: 'Demo',
        market: accountForm.market,
        baseCurrency: accountForm.baseCurrency,
      });
      setAccountCreateSuccess('账户创建成功，已自动切换到该账户。');
    } catch (err) {
      const parsed = getParsedApiError(err);
      setAccountCreateError(parsed.message || '创建账户失败，请稍后重试。');
      setAccountCreateSuccess(null);
    } finally {
      setAccountCreating(false);
    }
  };

  const handleRefresh = async () => {
    await Promise.all([loadAccounts(), loadSnapshotAndRisk(), loadEvents(), loadBrokers()]);
  };

  const reloadSnapshotAndRiskForScope = useCallback(async (
    requestedViewKey: string,
    requestedRequestId: number,
    requestedAccountId: number | undefined,
    requestedCostMethod: PortfolioCostMethod,
  ): Promise<boolean> => {
    if (!isActiveRefreshContext(requestedViewKey, requestedRequestId)) {
      return false;
    }

    setRiskWarning(null);

    try {
      const snapshotData = await portfolioApi.getSnapshot({
        accountId: requestedAccountId,
        costMethod: requestedCostMethod,
      });
      if (!isActiveRefreshContext(requestedViewKey, requestedRequestId)) {
        return false;
      }
      setSnapshot(snapshotData);
      setError(null);

      try {
        const riskData = await portfolioApi.getRisk({
          accountId: requestedAccountId,
          costMethod: requestedCostMethod,
        });
        if (!isActiveRefreshContext(requestedViewKey, requestedRequestId)) {
          return false;
        }
        setRisk(riskData);
        setRiskWarning(null);
      } catch (riskErr) {
        if (!isActiveRefreshContext(requestedViewKey, requestedRequestId)) {
          return false;
        }
        setRisk(null);
        const parsed = getParsedApiError(riskErr);
        setRiskWarning(parsed.message || '风险数据获取失败，已降级为仅展示快照数据。');
      }
      return true;
    } catch (err) {
      if (!isActiveRefreshContext(requestedViewKey, requestedRequestId)) {
        return false;
      }
      setSnapshot(null);
      setRisk(null);
      setError(getParsedApiError(err));
      return false;
    }
  }, []);

  const handleRefreshFx = async () => {
    if (!hasAccounts || isLoading || fxRefreshing) {
      return;
    }

    const requestedViewKey = refreshViewKey;
    const requestedAccountId = queryAccountId;
    const requestedCostMethod = costMethod;
    const requestedRequestId = refreshContextRef.current.requestId + 1;
    refreshContextRef.current = {
      viewKey: requestedViewKey,
      requestId: requestedRequestId,
    };

    try {
      setFxRefreshing(true);
      setFxRefreshFeedback(null);
      const result = await portfolioApi.refreshFx({
        accountId: requestedAccountId,
      });
      if (!isActiveRefreshContext(requestedViewKey, requestedRequestId)) {
        return;
      }
      const reloaded = await reloadSnapshotAndRiskForScope(
        requestedViewKey,
        requestedRequestId,
        requestedAccountId,
        requestedCostMethod,
      );
      if (!reloaded || !isActiveRefreshContext(requestedViewKey, requestedRequestId)) {
        return;
      }
      setFxRefreshFeedback(buildFxRefreshFeedback(result));
    } catch (err) {
      if (!isActiveRefreshContext(requestedViewKey, requestedRequestId)) {
        return;
      }
      setError(getParsedApiError(err));
    } finally {
      if (isActiveRefreshContext(requestedViewKey, requestedRequestId)) {
        setFxRefreshing(false);
      }
    }
  };

  return (
    <div className="min-h-screen p-4 md:p-6 space-y-4">
      <section className="space-y-3">
        <div className="space-y-2">
          <h1 className="text-xl md:text-2xl font-semibold text-foreground">持仓管理</h1>
          <p className="text-xs md:text-sm text-secondary">
            组合快照、手工录入、CSV 导入与风险分析（支持全组合 / 单账户切换）
          </p>
        </div>
        {hasAccounts ? (
          <div className="rounded-xl border border-white/10 bg-white/[0.02] p-3">
            <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_220px_280px] gap-2 items-end">
              <div>
                <p className="text-xs text-secondary mb-1">账户视图</p>
                <select
                  value={String(selectedAccount)}
                  onChange={(e) => setSelectedAccount(e.target.value === 'all' ? 'all' : Number(e.target.value))}
                  className="input-terminal text-sm w-full"
                >
                  <option value="all">全部账户</option>
                  {accounts.map((account) => (
                    <option key={account.id} value={account.id}>
                      {account.name}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <p className="text-xs text-secondary mb-1">成本口径</p>
                <select
                  value={costMethod}
                  onChange={(e) => setCostMethod(e.target.value as PortfolioCostMethod)}
                  className="input-terminal text-sm w-full"
                >
                  <option value="fifo">先进先出（FIFO）</option>
                  <option value="avg">均价成本（AVG）</option>
                </select>
              </div>
              <div className="flex gap-2">
                <button
                  type="button"
                  className="btn-secondary text-sm flex-1"
                  onClick={() => {
                    setShowCreateAccount((prev) => !prev);
                    setAccountCreateError(null);
                    setAccountCreateSuccess(null);
                  }}
                >
                  {showCreateAccount ? '收起新建' : '新建账户'}
                </button>
                <button
                  type="button"
                  className="btn-secondary text-sm flex-1"
                  disabled={selectedAccount === 'all' || accountDeleting}
                  onClick={() => {
                    if (selectedAccount === 'all') {
                      setWriteWarning('请先选择一个具体账户，再执行删除。');
                      return;
                    }
                    setPendingDeleteAccountId(Number(selectedAccount));
                  }}
                >
                  {accountDeleting ? '删除中...' : '删除账户'}
                </button>
                <button
                  type="button"
                  onClick={() => void handleRefresh()}
                  disabled={isLoading || fxRefreshing}
                  className="btn-secondary text-sm flex-1"
                >
                  {isLoading ? '刷新中...' : '刷新数据'}
                </button>
              </div>
            </div>
          </div>
        ) : (
          <div className="text-xs text-amber-300 rounded-lg border border-amber-400/30 bg-amber-400/10 px-3 py-2 inline-block">
            还没有可用账户，请先创建账户后再录入交易或导入 CSV。
          </div>
        )}
      </section>

      {error ? <ApiErrorAlert error={error} onDismiss={() => setError(null)} /> : null}
      {riskWarning ? (
        <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 px-4 py-3 text-amber-100 text-sm">
          风险模块降级：{riskWarning}
        </div>
      ) : null}
      {writeWarning ? (
        <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 px-4 py-3 text-amber-100 text-sm">
          操作提示：{writeWarning}
        </div>
      ) : null}

      {(showCreateAccount || !hasAccounts) ? (
        <Card padding="md">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-foreground">新建账户</h2>
            {hasAccounts ? (
              <button
                type="button"
                className="btn-secondary text-xs px-3 py-1"
                onClick={() => {
                  setShowCreateAccount(false);
                  setAccountCreateError(null);
                  setAccountCreateSuccess(null);
                }}
              >
                收起
              </button>
            ) : (
              <span className="text-xs text-secondary">创建后自动切换到该账户</span>
            )}
          </div>
          {accountCreateError ? (
            <div className="mt-2 text-xs text-red-300 rounded-lg border border-red-400/30 bg-red-400/10 px-2 py-1">
              {accountCreateError}
            </div>
          ) : null}
          {accountCreateSuccess ? (
            <div className="mt-2 text-xs text-emerald-300 rounded-lg border border-emerald-400/30 bg-emerald-400/10 px-2 py-1">
              {accountCreateSuccess}
            </div>
          ) : null}
          <form className="mt-3 grid grid-cols-1 md:grid-cols-2 gap-2" onSubmit={handleCreateAccount}>
            <input
              className="input-terminal text-sm md:col-span-2"
              placeholder="账户名称（必填）"
              value={accountForm.name}
              onChange={(e) => setAccountForm((prev) => ({ ...prev, name: e.target.value }))}
            />
            <input
              className="input-terminal text-sm"
              placeholder="券商（可选，如 Demo/华泰）"
              value={accountForm.broker}
              onChange={(e) => setAccountForm((prev) => ({ ...prev, broker: e.target.value }))}
            />
            <input
              className="input-terminal text-sm"
              placeholder="基准币（如 CNY/USD/HKD）"
              value={accountForm.baseCurrency}
              onChange={(e) => setAccountForm((prev) => ({ ...prev, baseCurrency: e.target.value.toUpperCase() }))}
            />
            <select
              className="input-terminal text-sm"
              value={accountForm.market}
              onChange={(e) => setAccountForm((prev) => ({ ...prev, market: e.target.value as 'cn' | 'hk' | 'us' }))}
            >
              <option value="cn">市场：A 股（cn）</option>
              <option value="hk">市场：港股（hk）</option>
              <option value="us">市场：美股（us）</option>
            </select>
            <button type="submit" className="btn-secondary text-sm" disabled={accountCreating}>
              {accountCreating ? '创建中...' : '创建账户'}
            </button>
          </form>
        </Card>
      ) : null}

      <section className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3">
        <Card variant="gradient" padding="md">
          <p className="text-xs text-secondary">总权益</p>
          <p className="mt-1 text-xl font-semibold text-foreground">{formatMoney(snapshot?.totalEquity, snapshot?.currency || 'CNY')}</p>
        </Card>
        <Card variant="gradient" padding="md">
          <p className="text-xs text-secondary">总市值</p>
          <p className="mt-1 text-xl font-semibold text-foreground">{formatMoney(snapshot?.totalMarketValue, snapshot?.currency || 'CNY')}</p>
        </Card>
        <Card variant="gradient" padding="md">
          <p className="text-xs text-secondary">总现金</p>
          <p className="mt-1 text-xl font-semibold text-foreground">{formatMoney(snapshot?.totalCash, snapshot?.currency || 'CNY')}</p>
        </Card>
        <Card variant="gradient" padding="md">
          <div className="flex items-start justify-between gap-3">
            <p className="text-xs text-secondary">汇率状态</p>
            <button
              type="button"
              className="btn-secondary !px-3 !py-1 !text-xs shrink-0"
              onClick={() => void handleRefreshFx()}
              disabled={!hasAccounts || isLoading || fxRefreshing}
            >
              {fxRefreshing ? '刷新中...' : '刷新汇率'}
            </button>
          </div>
          <div className="mt-2">{snapshot?.fxStale ? <Badge variant="warning">过期</Badge> : <Badge variant="success">最新</Badge>}</div>
          {fxRefreshFeedback ? (
            <p
              className={`mt-2 text-xs ${
                fxRefreshFeedback.tone === 'success'
                  ? 'text-emerald-200'
                  : fxRefreshFeedback.tone === 'warning'
                    ? 'text-amber-100'
                    : 'text-secondary'
              }`}
            >
              {fxRefreshFeedback.text}
            </p>
          ) : null}
        </Card>
      </section>

      <ConfirmDialog
        isOpen={pendingDeleteAccountId != null}
        title="删除账户"
        message="将停用该账户（不会物理删除数据）。确定继续？"
        confirmText={accountDeleting ? '删除中...' : '确认删除'}
        cancelText="取消"
        onCancel={() => setPendingDeleteAccountId(null)}
        onConfirm={() => void handleDeleteAccount()}
        isDanger
      />

      <section className="grid grid-cols-1 xl:grid-cols-3 gap-3">
        <Card className="xl:col-span-2" padding="md">
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-sm font-semibold text-foreground">持仓明细</h2>
            <span className="text-xs text-secondary">
              共 {(positionTab === 'otc_fund' ? positionRowsOtc.length : positionRowsOnExchange.length)} 项
            </span>
          </div>
          <div className="mb-3 flex items-center gap-2">
            <button
              type="button"
              className={`btn-secondary !px-3 !py-1 !text-xs ${positionTab === 'on_exchange' ? '' : 'opacity-70'}`}
              onClick={() => setPositionTab('on_exchange')}
            >
              场内持仓
            </button>
            <button
              type="button"
              className={`btn-secondary !px-3 !py-1 !text-xs ${positionTab === 'otc_fund' ? '' : 'opacity-70'}`}
              onClick={() => setPositionTab('otc_fund')}
            >
              场外持仓
            </button>
          </div>

          {(positionTab === 'otc_fund' ? positionRowsOtc : positionRowsOnExchange).length === 0 ? (
            <p className="text-sm text-muted py-6 text-center">当前无持仓数据</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-xs text-secondary border-b border-white/10">
                  <tr>
                    <th className="text-left py-2 pr-2">账户</th>
                    <th className="text-left py-2 pr-2">{positionTab === 'otc_fund' ? '基金代码' : '代码'}</th>
                    <th className="text-right py-2 pr-2">{positionTab === 'otc_fund' ? '持有份额' : '数量'}</th>
                    <th className="text-right py-2 pr-2">{positionTab === 'otc_fund' ? '成本净值' : '均价'}</th>
                    <th className="text-right py-2 pr-2">{positionTab === 'otc_fund' ? '最新净值' : '现价'}</th>
                    <th className="text-right py-2 pr-2">{positionTab === 'otc_fund' ? '当前市值' : '市值'}</th>
                    <th className="text-right py-2">{positionTab === 'otc_fund' ? '持有收益' : '未实现盈亏'}</th>
                  </tr>
                </thead>
                <tbody>
                  {(positionTab === 'otc_fund' ? positionRowsOtc : positionRowsOnExchange).map((row) => (
                    <tr key={`${row.accountId}-${row.symbol}-${row.market}`} className="border-b border-white/5">
                      <td className="py-2 pr-2 text-secondary">{row.accountName}</td>
                      <td className="py-2 pr-2 font-mono text-foreground">
                        {positionTab === 'otc_fund' ? row.symbol.replace(/^FUND/i, '') : row.symbol}
                      </td>
                      <td className="py-2 pr-2 text-right">{row.quantity.toFixed(2)}</td>
                      <td className="py-2 pr-2 text-right">{row.avgCost.toFixed(4)}</td>
                      <td className="py-2 pr-2 text-right">{row.lastPrice.toFixed(4)}</td>
                      <td className="py-2 pr-2 text-right">{formatMoney(row.marketValueBase, row.valuationCurrency)}</td>
                      <td className={`py-2 text-right ${row.unrealizedPnlBase >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                        {formatMoney(row.unrealizedPnlBase, row.valuationCurrency)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>

        <Card padding="md">
          <h2 className="text-sm font-semibold text-foreground mb-3">{concentrationMode === 'sector' ? '行业集中度分布' : '行业数据暂不可用，当前展示个股集中度'}</h2>
          {concentrationPieData.length > 0 ? (
            <div className="h-64">
              <ResponsiveContainer width="100%" height="100%">
                <PieChart>
                  <Pie data={concentrationPieData} dataKey="value" nameKey="name" cx="50%" cy="50%" outerRadius={90}>
                    {concentrationPieData.map((entry, index) => (
                      <Cell key={`cell-${entry.name}`} fill={PIE_COLORS[index % PIE_COLORS.length]} />
                    ))}
                  </Pie>
                  <Tooltip formatter={(value) => `${Number(value).toFixed(2)}%`} />
                  <Legend />
                </PieChart>
              </ResponsiveContainer>
            </div>
          ) : (
            <p className="text-sm text-muted py-8 text-center">暂无集中度数据</p>
          )}
          <div className="mt-3 text-xs text-secondary space-y-1">
            <div>展示口径: {concentrationMode === 'sector' ? '行业维度' : '个股维度（降级显示）'}</div>
            <div>板块集中度告警: {risk?.sectorConcentration?.alert ? '是' : '否'}</div>
            <div>Top1 权重: {formatPct(risk?.sectorConcentration?.topWeightPct ?? risk?.concentration?.topWeightPct)}</div>
          </div>
        </Card>
      </section>

      {writeBlocked && hasAccounts ? (
        <div className="text-xs text-amber-300 rounded-lg border border-amber-400/30 bg-amber-400/10 px-3 py-2">
          当前处于“全部账户”视图。为避免误写，请先选择一个具体账户后再进行手工录入或 CSV 提交。
        </div>
      ) : null}

      <section className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-2">回撤监控</h3>
          <div className="text-xs text-secondary space-y-1">
            <div>最大回撤: {formatPct(risk?.drawdown?.maxDrawdownPct)}</div>
            <div>当前回撤: {formatPct(risk?.drawdown?.currentDrawdownPct)}</div>
            <div>告警: {risk?.drawdown?.alert ? '是' : '否'}</div>
          </div>
        </Card>
        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-2">止损接近预警</h3>
          <div className="text-xs text-secondary space-y-1">
            <div>触发数: {risk?.stopLoss?.triggeredCount ?? 0}</div>
            <div>接近数: {risk?.stopLoss?.nearCount ?? 0}</div>
            <div>告警: {risk?.stopLoss?.nearAlert ? '是' : '否'}</div>
          </div>
        </Card>
        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-2">口径</h3>
          <div className="text-xs text-secondary space-y-1">
            <div>账户数: {snapshot?.accountCount ?? 0}</div>
            <div>计价币种: {snapshot?.currency || 'CNY'}</div>
            <div>成本法: {(snapshot?.costMethod || costMethod).toUpperCase()}</div>
          </div>
        </Card>
      </section>

      <section className="grid grid-cols-1 xl:grid-cols-3 gap-3">
        <Card padding="md">
          <div className="flex items-center justify-between mb-3">
            <h3 className="text-sm font-semibold text-foreground">手工录入</h3>
            <div className="flex items-center gap-2">
              <button
                type="button"
                className={`btn-secondary !px-3 !py-1 !text-xs ${manualEntryTab === 'on_exchange' ? '' : 'opacity-70'}`}
                onClick={() => setManualEntryTab('on_exchange')}
              >
                场内交易
              </button>
              <button
                type="button"
                className={`btn-secondary !px-3 !py-1 !text-xs ${manualEntryTab === 'otc_fund' ? '' : 'opacity-70'}`}
                onClick={() => setManualEntryTab('otc_fund')}
              >
                场外基金
              </button>
            </div>
          </div>

          {manualEntryTab === 'on_exchange' ? (
            <form className="space-y-2" onSubmit={handleTradeSubmit}>
              <input className="input-terminal w-full text-sm" placeholder="股票代码（例如 600519）" value={tradeForm.symbol}
                onChange={(e) => setTradeForm((prev) => ({ ...prev, symbol: e.target.value }))} required />
              <div className="grid grid-cols-2 gap-2">
                <input className="input-terminal text-sm" type="date" value={tradeForm.tradeDate}
                  onChange={(e) => setTradeForm((prev) => ({ ...prev, tradeDate: e.target.value }))} required />
                <select className="input-terminal text-sm" value={tradeForm.side}
                  onChange={(e) => setTradeForm((prev) => ({ ...prev, side: e.target.value as PortfolioSide }))}>
                  <option value="buy">买入</option>
                  <option value="sell">卖出</option>
                </select>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <input className="input-terminal text-sm" type="number" min="0" step="0.0001" placeholder="数量（必填）" value={tradeForm.quantity}
                  onChange={(e) => setTradeForm((prev) => ({ ...prev, quantity: e.target.value }))} required />
                <input className="input-terminal text-sm" type="number" min="0" step="0.0001" placeholder="成交价（必填）" value={tradeForm.price}
                  onChange={(e) => setTradeForm((prev) => ({ ...prev, price: e.target.value }))} required />
              </div>
              <div className="grid grid-cols-2 gap-2">
                <input className="input-terminal text-sm" type="number" min="0" step="0.0001" placeholder="手续费（可选）" value={tradeForm.fee}
                  onChange={(e) => setTradeForm((prev) => ({ ...prev, fee: e.target.value }))} />
                <input className="input-terminal text-sm" type="number" min="0" step="0.0001" placeholder="税费（可选）" value={tradeForm.tax}
                  onChange={(e) => setTradeForm((prev) => ({ ...prev, tax: e.target.value }))} />
              </div>
              <p className="text-xs text-secondary">手续费和税费可留空，系统将按 0 处理。</p>
              <button type="submit" className="btn-secondary w-full" disabled={!writableAccountId}>提交交易</button>
            </form>
          ) : (
            <form className="space-y-2" onSubmit={handleOtcFundSubmit}>
              <div className="rounded-lg border border-white/10 p-2 space-y-2">
                <div className="text-xs text-secondary">
                  支持从持仓截图自动识别场外基金（例如支付宝“持有”列表或“资产详情”页）。识别后可一键导入到当前账户（仍为手动触发，无轮询）。
                </div>
                <div className="flex flex-wrap gap-2 items-center">
                  <label className="btn-secondary !px-3 !py-1 !text-xs cursor-pointer">
                    选择截图
                    <input
                      type="file"
                      accept="image/*"
                      className="hidden"
                      onChange={(e) => setOtcImageFile(e.target.files && e.target.files[0] ? e.target.files[0] : null)}
                    />
                  </label>
                  <button
                    type="button"
                    className="btn-secondary !px-3 !py-1 !text-xs"
                    disabled={!otcImageFile || otcImageExtractLoading}
                    onClick={() => void handleExtractOtcFromImage()}
                  >
                    {otcImageExtractLoading ? '识别中...' : '识别'}
                  </button>
                  <button
                    type="button"
                    className="btn-secondary !px-3 !py-1 !text-xs"
                    disabled={!writableAccountId || otcSubmitLoading || !Array.isArray(otcImageExtractItems) || otcImageExtractItems.length === 0}
                    onClick={() => void handleImportExtractedOtc()}
                  >
                    一键导入
                  </button>
                  <div className="text-xs text-secondary truncate max-w-[240px]">
                    {otcImageFile ? otcImageFile.name : '未选择文件'}
                  </div>
                </div>
                {otcImageExtractError ? (
                  <div className="text-xs text-amber-200 rounded-lg border border-amber-400/30 bg-amber-400/10 px-2 py-1">
                    {otcImageExtractError}
                  </div>
                ) : null}
                {Array.isArray(otcImageExtractItems) && otcImageExtractItems.length > 0 ? (
                  <div className="text-xs text-secondary rounded-lg border border-white/10 p-2 space-y-1">
                    <div>识别到 {otcImageExtractItems.length} 条（预览前 6 条）：</div>
                    {otcImageExtractItems.slice(0, 6).map((it, idx) => (
                      <div key={idx} className="font-mono">
                        {String(it?.fundCode || '--')} {String(it?.fundName || '')}
                        {' | '}市值 {it?.currentAmount ?? '--'}
                        {' | '}收益 {it?.holdingProfitLoss ?? '--'}
                        {' | '}份额 {it?.holdingShares ?? '--'}
                        {' | '}成本 {it?.costNav ?? '--'}
                      </div>
                    ))}
                    {otcImageExtractItems.length > 6 ? <div>…</div> : null}
                  </div>
                ) : null}
              </div>

              <div className="relative">
                <input
                  className="input-terminal w-full text-sm"
                  placeholder="基金代码/名称（例如 018957 或 中航机遇领航混合C）"
                  value={fundQuery}
                  onChange={(e) => handleFundQueryChange(e.target.value)}
                  onFocus={() => setFundSuggestionOpen(Boolean(fundQuery.trim()))}
                />
                {fundSuggestionOpen && fundSuggestions.length > 0 && (
                  <div className="absolute z-20 mt-1 w-full rounded-lg border border-white/10 bg-black/90 p-1 max-h-56 overflow-auto">
                    {fundSuggestions.slice(0, 20).map((it) => (
                      <button
                        key={`${it.fundCode}-${it.fundName}`}
                        type="button"
                        className="w-full text-left px-2 py-1 text-xs text-foreground hover:bg-white/5 rounded"
                        onClick={() => applySelectedFund(it.fundCode, it.fundName)}
                      >
                        <span className="font-mono">{it.fundCode}</span>
                        <span className="ml-2 text-secondary">{it.fundName}</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>

              <div className="grid grid-cols-2 gap-2">
                <input className="input-terminal text-sm" placeholder="基金代码（自动）" value={otcFundForm.fundCode}
                  onChange={(e) => setOtcFundForm((prev) => ({ ...prev, fundCode: e.target.value.trim() }))} required />
                <input className="input-terminal text-sm" placeholder="基金名称（自动/可改）" value={otcFundForm.fundName}
                  onChange={(e) => setOtcFundForm((prev) => ({ ...prev, fundName: e.target.value }))} />
              </div>

              <div className="grid grid-cols-2 gap-2">
                <input className="input-terminal text-sm" type="number" min="0" step="0.01" placeholder="持有金额（当前市值）"
                  value={otcFundForm.currentAmount}
                  onChange={(e) => setOtcFundForm((prev) => ({ ...prev, currentAmount: e.target.value }))} required />
                <input className="input-terminal text-sm" type="number" step="0.01" placeholder="持有收益（浮盈/浮亏）"
                  value={otcFundForm.holdingProfitLoss}
                  onChange={(e) => setOtcFundForm((prev) => ({ ...prev, holdingProfitLoss: e.target.value }))} required />
              </div>

              <div className="grid grid-cols-2 gap-2">
                <input className="input-terminal text-sm" type="date" value={otcFundForm.purchaseDate}
                  onChange={(e) => setOtcFundForm((prev) => ({ ...prev, purchaseDate: e.target.value }))} />
                <div className="flex gap-2">
                  <input className="input-terminal text-sm flex-1" type="number" min="0" step="0.0001" placeholder="最新净值（自动/可改）"
                    value={otcFundForm.latestNav}
                    onChange={(e) => setOtcFundForm((prev) => ({ ...prev, latestNav: e.target.value }))} />
                  <button type="button" className="btn-secondary !px-3 !py-1 !text-xs"
                    onClick={() => void handleFetchFundSnapshot()}
                    disabled={fundSnapshotLoading || !otcFundForm.fundCode}
                  >
                    {fundSnapshotLoading ? '获取中' : '拉取'}
                  </button>
                </div>
              </div>

              <input className="input-terminal w-full text-sm" type="number" min="0" step="0.0001" placeholder="申购费率（可选）"
                value={otcFundForm.purchaseFeeRate}
                onChange={(e) => setOtcFundForm((prev) => ({ ...prev, purchaseFeeRate: e.target.value }))} />

              <div className="grid grid-cols-2 gap-2">
                <input
                  className="input-terminal text-sm"
                  type="number"
                  min="0"
                  step="0.01"
                  placeholder="持有份额（可选，用于对齐支付宝）"
                  value={otcFundForm.holdingSharesOverride}
                  onChange={(e) => setOtcFundForm((prev) => ({ ...prev, holdingSharesOverride: e.target.value }))}
                />
                <input
                  className="input-terminal text-sm"
                  type="number"
                  min="0"
                  step="0.0001"
                  placeholder="持仓成本价/成本净值（可选）"
                  value={otcFundForm.costNavOverride}
                  onChange={(e) => setOtcFundForm((prev) => ({ ...prev, costNavOverride: e.target.value }))}
                />
              </div>
              <p className="text-xs text-secondary">
                若你填写了“持有份额 + 成本价”，系统会优先按这两项计算持仓成本与盈亏（用于与支付宝口径对齐）。
              </p>

              {fundSnapshotError ? (
                <div className="text-xs text-amber-200 rounded-lg border border-amber-400/30 bg-amber-400/10 px-2 py-1">
                  {fundSnapshotError}
                </div>
              ) : null}

              <div className="text-xs text-secondary rounded-lg border border-white/10 p-2 space-y-1">
                <div>持仓成本: {otcComputed.holdingCost == null ? '--' : `${otcComputed.holdingCost.toFixed(2)} 元`}</div>
                <div>持有收益率: {otcComputed.returnRate == null ? '--' : `${otcComputed.returnRate.toFixed(2)}%`}</div>
                <div>持有份额: {otcComputed.shares == null ? '--' : `${otcComputed.shares.toFixed(2)} 份`}</div>
                <div>成本净值: {otcComputed.costNav == null ? '--' : `${otcComputed.costNav.toFixed(4)}`}</div>
              </div>

              {otcSubmitFeedback ? (
                <div className="text-xs text-secondary rounded-lg border border-white/10 px-2 py-1">
                  {otcSubmitFeedback}
                </div>
              ) : null}

              <button type="submit" className="btn-secondary w-full" disabled={!writableAccountId || otcSubmitLoading}>
                {otcSubmitLoading ? '提交中...' : '提交基金持仓'}
              </button>
            </form>
          )}
        </Card>

        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-3">手工录入：资金流水</h3>
          <form className="space-y-2" onSubmit={handleCashSubmit}>
            <div className="grid grid-cols-2 gap-2">
              <input className="input-terminal text-sm" type="date" value={cashForm.eventDate}
                onChange={(e) => setCashForm((prev) => ({ ...prev, eventDate: e.target.value }))} required />
              <select className="input-terminal text-sm" value={cashForm.direction}
                onChange={(e) => setCashForm((prev) => ({ ...prev, direction: e.target.value as PortfolioCashDirection }))}>
                <option value="in">流入</option>
                <option value="out">流出</option>
              </select>
            </div>
            <input className="input-terminal w-full text-sm" type="number" min="0" step="0.0001" placeholder="金额"
              value={cashForm.amount} onChange={(e) => setCashForm((prev) => ({ ...prev, amount: e.target.value }))} required />
            <input className="input-terminal w-full text-sm" placeholder={`币种（可选，默认 ${writableAccount?.baseCurrency || '账户基准币'}）`} value={cashForm.currency}
              onChange={(e) => setCashForm((prev) => ({ ...prev, currency: e.target.value }))} />
            <button type="submit" className="btn-secondary w-full" disabled={!writableAccountId}>提交资金流水</button>
          </form>
        </Card>

        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-3">手工录入：公司行为</h3>
          <form className="space-y-2" onSubmit={handleCorporateSubmit}>
            <input className="input-terminal w-full text-sm" placeholder="股票代码" value={corpForm.symbol}
              onChange={(e) => setCorpForm((prev) => ({ ...prev, symbol: e.target.value }))} required />
            <div className="grid grid-cols-2 gap-2">
              <input className="input-terminal text-sm" type="date" value={corpForm.effectiveDate}
                onChange={(e) => setCorpForm((prev) => ({ ...prev, effectiveDate: e.target.value }))} required />
              <select className="input-terminal text-sm" value={corpForm.actionType}
                onChange={(e) => setCorpForm((prev) => ({ ...prev, actionType: e.target.value as PortfolioCorporateActionType }))}>
                <option value="cash_dividend">现金分红</option>
                <option value="split_adjustment">拆并股调整</option>
              </select>
            </div>
            {corpForm.actionType === 'cash_dividend' ? (
              <input className="input-terminal w-full text-sm" type="number" min="0" step="0.000001" placeholder="每股分红"
                value={corpForm.cashDividendPerShare}
                onChange={(e) => setCorpForm((prev) => ({ ...prev, cashDividendPerShare: e.target.value, splitRatio: '' }))} required />
            ) : (
              <input className="input-terminal w-full text-sm" type="number" min="0" step="0.000001" placeholder="拆并股比例"
                value={corpForm.splitRatio}
                onChange={(e) => setCorpForm((prev) => ({ ...prev, splitRatio: e.target.value, cashDividendPerShare: '' }))} required />
            )}
            <button type="submit" className="btn-secondary w-full" disabled={!writableAccountId}>提交企业行为</button>
          </form>
        </Card>
      </section>

      <section className="grid grid-cols-1 xl:grid-cols-2 gap-3">
        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-3">券商 CSV 导入</h3>
          <div className="space-y-2">
            {brokerLoadWarning ? (
              <div className="text-xs text-amber-300 rounded-lg border border-amber-400/30 bg-amber-400/10 px-2 py-1">
                {brokerLoadWarning}
              </div>
            ) : null}
            <div className="grid grid-cols-2 gap-2">
              <select className="input-terminal text-sm" value={selectedBroker} onChange={(e) => setSelectedBroker(e.target.value)}>
                {brokers.length > 0 ? (
                  brokers.map((item) => <option key={item.broker} value={item.broker}>{formatBrokerLabel(item.broker, item.displayName)}</option>)
                ) : (
                  <option value="huatai">huatai（华泰）</option>
                )}
              </select>
              <label className="input-terminal text-sm flex items-center justify-center cursor-pointer">
                选择 CSV
                <input type="file" accept=".csv" className="hidden"
                  onChange={(e) => setCsvFile(e.target.files && e.target.files[0] ? e.target.files[0] : null)} />
              </label>
            </div>
            <div className="flex items-center gap-2 text-xs text-secondary">
              <input id="csv-dry-run" type="checkbox" checked={csvDryRun} onChange={(e) => setCsvDryRun(e.target.checked)} />
              <label htmlFor="csv-dry-run">仅预演（不写入）</label>
            </div>
            <div className="flex gap-2">
              <button type="button" className="btn-secondary flex-1" disabled={!csvFile || csvParsing} onClick={() => void handleParseCsv()}>
                {csvParsing ? '解析中...' : '解析文件'}
              </button>
              <button type="button" className="btn-secondary flex-1"
                disabled={!csvFile || !writableAccountId || csvCommitting} onClick={() => void handleCommitCsv()}>
                {csvCommitting ? '提交中...' : '提交导入'}
              </button>
            </div>
            {csvParseResult ? (
              <div className="text-xs text-secondary rounded-lg border border-white/10 p-2">
                解析结果：有效 {csvParseResult.recordCount} 条，跳过 {csvParseResult.skippedCount} 条，错误 {csvParseResult.errorCount} 条
              </div>
            ) : null}
            {csvCommitResult ? (
              <div className="text-xs text-secondary rounded-lg border border-white/10 p-2">
                提交结果：写入 {csvCommitResult.insertedCount} 条，重复 {csvCommitResult.duplicateCount} 条，失败 {csvCommitResult.failedCount} 条
              </div>
            ) : null}
          </div>
        </Card>

        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-3">事件记录</h3>
          <div className="space-y-2">
            <div className="grid grid-cols-2 gap-2">
              <select className="input-terminal text-sm" value={eventType} onChange={(e) => setEventType(e.target.value as EventType)}>
                <option value="trade">交易流水</option>
                <option value="cash">资金流水</option>
                <option value="corporate">公司行为</option>
              </select>
              <button type="button" className="btn-secondary text-sm" onClick={() => void loadEvents()} disabled={eventLoading}>
                {eventLoading ? '加载中...' : '刷新流水'}
              </button>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <input className="input-terminal text-sm" type="date" value={eventDateFrom} onChange={(e) => setEventDateFrom(e.target.value)} />
              <input className="input-terminal text-sm" type="date" value={eventDateTo} onChange={(e) => setEventDateTo(e.target.value)} />
            </div>
            {(eventType === 'trade' || eventType === 'corporate') ? (
              <input className="input-terminal text-sm w-full" placeholder="按股票代码筛选" value={eventSymbol}
                onChange={(e) => setEventSymbol(e.target.value)} />
            ) : null}
            {eventType === 'trade' ? (
              <select className="input-terminal text-sm w-full" value={eventSide} onChange={(e) => setEventSide(e.target.value as '' | PortfolioSide)}>
                <option value="">全部买卖方向</option>
                <option value="buy">买入</option>
                <option value="sell">卖出</option>
              </select>
            ) : null}
            {eventType === 'cash' ? (
              <select className="input-terminal text-sm w-full" value={eventDirection}
                onChange={(e) => setEventDirection(e.target.value as '' | PortfolioCashDirection)}>
                <option value="">全部资金方向</option>
                <option value="in">流入</option>
                <option value="out">流出</option>
              </select>
            ) : null}
            {eventType === 'corporate' ? (
              <select className="input-terminal text-sm w-full" value={eventActionType}
                onChange={(e) => setEventActionType(e.target.value as '' | PortfolioCorporateActionType)}>
                <option value="">全部公司行为</option>
                <option value="cash_dividend">现金分红</option>
                <option value="split_adjustment">拆并股调整</option>
              </select>
            ) : null}
            <div className="text-[11px] text-secondary">
              {writeBlocked ? '删除修正仅在单账户视图可用。请先选择具体账户后再删除错误流水。' : '如有错误流水，可直接删除后重新录入。'}
            </div>
            <div className="max-h-64 overflow-auto rounded-lg border border-white/10 p-2">
              {eventType === 'trade' && tradeEvents.map((item) => (
                <div key={`t-${item.id}`} className="flex items-start justify-between gap-3 border-b border-white/5 py-2 text-xs text-secondary">
                  <div className="min-w-0">
                    {item.tradeDate} {formatSideLabel(item.side)} {item.symbol} 数量={item.quantity} 价格={item.price}
                  </div>
                  {!writeBlocked ? (
                    <button
                      type="button"
                      className="btn-secondary shrink-0 !px-3 !py-1 !text-[11px]"
                      onClick={() => openDeleteDialog({
                        eventType: 'trade',
                        id: item.id,
                        message: `确认删除 ${item.tradeDate} 的${formatSideLabel(item.side)}流水 ${item.symbol}（数量 ${item.quantity}，价格 ${item.price}）吗？`,
                      })}
                    >
                      删除
                    </button>
                  ) : null}
                </div>
              ))}
              {eventType === 'cash' && cashEvents.map((item) => (
                <div key={`c-${item.id}`} className="flex items-start justify-between gap-3 border-b border-white/5 py-2 text-xs text-secondary">
                  <div className="min-w-0">
                    {item.eventDate} {formatCashDirectionLabel(item.direction)} {item.amount} {item.currency}
                  </div>
                  {!writeBlocked ? (
                    <button
                      type="button"
                      className="btn-secondary shrink-0 !px-3 !py-1 !text-[11px]"
                      onClick={() => openDeleteDialog({
                        eventType: 'cash',
                        id: item.id,
                        message: `确认删除 ${item.eventDate} 的资金流水（${formatCashDirectionLabel(item.direction)} ${item.amount} ${item.currency}）吗？`,
                      })}
                    >
                      删除
                    </button>
                  ) : null}
                </div>
              ))}
              {eventType === 'corporate' && corporateEvents.map((item) => (
                <div key={`ca-${item.id}`} className="flex items-start justify-between gap-3 border-b border-white/5 py-2 text-xs text-secondary">
                  <div className="min-w-0">
                    {item.effectiveDate} {formatCorporateActionLabel(item.actionType)} {item.symbol}
                  </div>
                  {!writeBlocked ? (
                    <button
                      type="button"
                      className="btn-secondary shrink-0 !px-3 !py-1 !text-[11px]"
                      onClick={() => openDeleteDialog({
                        eventType: 'corporate',
                        id: item.id,
                        message: `确认删除 ${item.effectiveDate} 的公司行为 ${formatCorporateActionLabel(item.actionType)}（${item.symbol}）吗？`,
                      })}
                    >
                      删除
                    </button>
                  ) : null}
                </div>
              ))}
              {!eventLoading
                && ((eventType === 'trade' && tradeEvents.length === 0)
                  || (eventType === 'cash' && cashEvents.length === 0)
                  || (eventType === 'corporate' && corporateEvents.length === 0)) ? (
                    <p className="text-xs text-muted text-center py-3">暂无流水</p>
                  ) : null}
            </div>
            <div className="flex items-center justify-between text-xs text-secondary">
              <span>第 {eventPage} / {totalEventPages} 页</span>
              <div className="flex gap-2">
                <button type="button" className="btn-secondary text-xs px-3 py-1" disabled={eventPage <= 1}
                  onClick={() => setEventPage((prev) => Math.max(1, prev - 1))}>
                  上一页
                </button>
                <button type="button" className="btn-secondary text-xs px-3 py-1" disabled={eventPage >= totalEventPages}
                  onClick={() => setEventPage((prev) => Math.min(totalEventPages, prev + 1))}>
                  下一页
                </button>
              </div>
            </div>
          </div>
        </Card>
      </section>
      <ConfirmDialog
        isOpen={Boolean(pendingDelete)}
        title="删除错误流水"
        message={pendingDelete?.message || '确认删除这条流水吗？'}
        confirmText={deleteLoading ? '删除中...' : '确认删除'}
        cancelText="取消"
        isDanger
        onConfirm={() => void handleConfirmDelete()}
        onCancel={() => {
          if (!deleteLoading) {
            setPendingDelete(null);
          }
        }}
      />
    </div>
  );
};

export default PortfolioPage;
