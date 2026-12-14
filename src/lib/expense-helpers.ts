import type {
    Expense,
    IngestionAnomaly,
    IngestionAnomalyStatus,
} from "../types/expenses.ts";

export interface CategoryChartDatum {
    name: string;
    amount: number;
    color: string;
}

export interface PartitionedCategoryChart {
    pieData: CategoryChartDatum[];
    positiveTotal: number;
    creditTotal: number;
    netTotal: number;
    hasAnyData: boolean;
}

export function formatSignedTwd(
    amount: number,
    options?: { expenseSign?: boolean }
): string {
    const num = Number(amount) || 0;
    const absStr = Math.abs(num).toLocaleString();
    if (Object.is(num, -0) || num === 0) {
        return "NT$ 0";
    }
    if (options?.expenseSign) {
        return num < 0 ? `+NT$ ${absStr}` : `-NT$ ${absStr}`;
    }
    return num < 0 ? `-NT$ ${absStr}` : `NT$ ${absStr}`;
}

export function formatSignedCurrency(amount: number, symbol: string = "$"): string {
    const num = Number(amount) || 0;
    const absStr = Math.abs(num).toLocaleString();
    if (Object.is(num, -0) || num === 0) {
        return `${symbol}0`;
    }
    return num < 0 ? `-${symbol}${absStr}` : `${symbol}${absStr}`;
}

export function parseAndValidateExpenseAmount(raw: unknown): number {
    if (raw === null || raw === undefined) {
        throw new Error("無效金額");
    }
    const str = typeof raw === "string" ? raw.replace(/,/g, "").trim() : String(raw).trim();
    if (!str) {
        throw new Error("無效金額");
    }
    const parsed = Number(str);
    if (!Number.isFinite(parsed)) {
        throw new Error("無效金額");
    }
    if (parsed === 0) {
        throw new Error("金額不可為 0");
    }
    return parsed;
}

export function partitionCategoryChartData(
    data: CategoryChartDatum[] | null | undefined
): PartitionedCategoryChart {
    if (!data || data.length === 0) {
        return {
            pieData: [],
            positiveTotal: 0,
            creditTotal: 0,
            netTotal: 0,
            hasAnyData: false,
        };
    }

    const pieData: CategoryChartDatum[] = [];
    let positiveTotal = 0;
    let creditTotal = 0;
    let netTotal = 0;

    for (const item of data) {
        const amt = Number(item.amount) || 0;
        netTotal += amt;
        if (amt > 0) {
            pieData.push({ ...item, amount: amt });
            positiveTotal += amt;
        } else if (amt < 0) {
            creditTotal += amt;
        }
    }

    return {
        pieData,
        positiveTotal,
        creditTotal,
        netTotal,
        hasAnyData: true,
    };
}

export function clampProgressPercent(value: number): number {
    if (!Number.isFinite(value)) return 0;
    return Math.max(0, Math.min(100, value));
}

export function computePercentChange(current: number, previous: number): number {
    if (!Number.isFinite(previous) || previous === 0) return 0;
    const raw = ((current - previous) / Math.abs(previous)) * 100;
    return parseFloat(raw.toFixed(1));
}

export function buildYearRange(currentYear: number, startYear: number = 2024): number[] {
    const start = Math.min(startYear, currentYear);
    const end = currentYear + 1;
    const years: number[] = [];
    for (let y = start; y <= end; y++) {
        years.push(y);
    }
    return years;
}

const PARSER_LABELS: Record<string, string> = {
    sinopac_cc_instant: "永豐信用卡即時通知",
    sinopac_cc_stmt: "永豐信用卡月結帳單",
    sinopac_dawho_tx: "永豐 DAWHO 活存交易通知",
    sinopac_bank_stmt: "永豐銀行綜合月對帳單",
    sinopac_autodebit: "永豐銀行代扣繳結果通知",
    hsbc_cc_instant: "滙豐信用卡即時通知",
    hsbc_cc_local: "滙豐信用卡月結單（本機 PDF）",
    hsbc_stmt: "滙豐銀行綜合對帳單",
    taishin_cc_stmt: "台新信用卡月結帳單",
    taishin_bank_stmt: "台新銀行綜合對帳單",
    sc_bank_stmt: "渣打銀行綜合月結單",
    sc_cc_stmt: "渣打信用卡月結帳單",
    sc_transfer_tx: "渣打網銀轉帳通知",
    dbs_cc_stmt: "星展信用卡電子對帳單",
    cathay_cc_stmt: "國泰世華信用卡電子帳單",
    cathay_bank_stmt: "國泰世華綜合對帳單",
    landbank_bank_stmt: "土地銀行數位存款交易明細",
    fubon_cc_local: "台北富邦信用卡帳單",
    ctbc_mortgage: "中國信託房貸／事件通知",
    mof_einvoice: "財政部電子發票彙整",
    notified_reminder: "無附件對帳單／帳單提醒",
};

const VALID_ANOMALY_STATUSES = new Set<IngestionAnomalyStatus>([
    "needs_password",
    "checksum_mismatch",
    "failed",
    "notified_reminder",
]);

function buildAnomalyActionHint(parserId: string, status: IngestionAnomalyStatus): string {
    switch (status) {
        case "needs_password":
            if (parserId === "taishin_cc_stmt") {
                return "請檢查本機 Keychain（taishin_cc 密碼）後執行 --reprocess-failed";
            }
            if (parserId === "dbs_cc_stmt") {
                return "請檢查本機 Keychain（dbs_cc 密碼）後執行 --reprocess-failed";
            }
            if (parserId === "hsbc_stmt" || parserId === "hsbc_cc_local") {
                return "請檢查本機 Keychain（hsbc_stmt / id_upper 密碼）後執行 --reprocess-failed";
            }
            return "請檢查本機 Keychain（id_upper 密碼）後執行 --reprocess-failed";
        case "checksum_mismatch":
            return "帳單總額驗算不一致，請於本機核對來源後以 --source-id 放行或重新匯入";
        case "notified_reminder":
            if (parserId === "fubon_cc_local") {
                return "收到台北富邦帳單通知，請將 PDF 放入本機 Finance-Inbox 資料夾自動匯入";
            }
            if (parserId === "cathay_bank_stmt") {
                return "收到國泰世華綜合對帳單通知，請至信箱查閱或手動下載 PDF 留存";
            }
            if (parserId === "ctbc_mortgage") {
                return "收到中國信託房貸／利率通知，請至信箱查閱並依需要更新固定週期規則";
            }
            if (parserId === "notified_reminder") {
                return "收到無附件帳單提醒，請至信箱查閱或將 PDF 放入本機 Finance-Inbox 匯入";
            }
            return "收到無附件對帳單提醒，請至信箱查閱或放入本機 Finance-Inbox 匯入";
        case "failed":
        default:
            if (parserId === "fubon_cc_local") {
                return "本機資料夾 PDF 格式無法識別，請確認為台北富邦或滙豐信用卡帳單後重試";
            }
            if (parserId === "hsbc_cc_local") {
                return "本機資料夾滙豐信用卡 PDF 解析失敗，請確認格式後執行 --reprocess-failed 重試";
            }
            return "解析或處理失敗，請查看本機管線日誌並執行 --reprocess-failed 重試";
    }
}

function parseTimestampMs(raw: unknown): number | null {
    if (typeof raw !== "string" || !raw.trim()) return null;
    const ms = Date.parse(raw);
    return Number.isFinite(ms) ? ms : null;
}

export interface RawAnomalyRow {
    id?: unknown;
    owner?: unknown;
    parser_id?: unknown;
    channel?: unknown;
    status?: unknown;
    source_date?: unknown;
    processed_at?: unknown;
    [key: string]: unknown;
}

export interface ResolvedLocalDocRow {
    owner?: unknown;
    processed_at?: unknown;
}

export function sanitizeIngestionAnomalies(
    rows: RawAnomalyRow[] | null | undefined,
    resolvedLocalDocs?: ResolvedLocalDocRow[] | null
): IngestionAnomaly[] {
    if (!Array.isArray(rows) || rows.length === 0) return [];

    const latestFubonByOwner = new Map<string, number>();
    if (Array.isArray(resolvedLocalDocs)) {
        for (const doc of resolvedLocalDocs) {
            const ownerRaw = typeof doc?.owner === "string" ? doc.owner.trim() : "";
            const owner =
                ownerRaw.toLowerCase() === "kigo"
                    ? "Kigo"
                    : ownerRaw.toLowerCase() === "py"
                      ? "PY"
                      : null;
            const ms = parseTimestampMs(doc?.processed_at);
            if (!owner || ms === null) continue;
            const prev = latestFubonByOwner.get(owner);
            if (prev === undefined || ms > prev) {
                latestFubonByOwner.set(owner, ms);
            }
        }
    }

    const sanitized: IngestionAnomaly[] = [];

    for (const row of rows) {
        if (!row || typeof row !== "object") continue;

        const id = typeof row.id === "string" ? row.id : String(row.id ?? "");
        if (!id) continue;

        const ownerRaw = typeof row.owner === "string" ? row.owner.trim() : "";
        const owner: "Kigo" | "PY" | null =
            ownerRaw.toLowerCase() === "kigo"
                ? "Kigo"
                : ownerRaw.toLowerCase() === "py"
                  ? "PY"
                  : null;
        if (!owner) continue;

        const statusRaw = typeof row.status === "string" ? row.status.trim() : "";
        if (!VALID_ANOMALY_STATUSES.has(statusRaw as IngestionAnomalyStatus)) continue;
        const status = statusRaw as IngestionAnomalyStatus;

        const parserId = typeof row.parser_id === "string" ? row.parser_id.trim() : "";
        if (!parserId) continue;

        const channelRaw = typeof row.channel === "string" ? row.channel.trim() : "gmail";
        const channel: "gmail" | "local_folder" | "recurring" =
            channelRaw === "local_folder" || channelRaw === "recurring" ? channelRaw : "gmail";

        const refTimestamp =
            typeof row.source_date === "string" && row.source_date.trim()
                ? row.source_date
                : typeof row.processed_at === "string"
                  ? row.processed_at
                  : "";

        if (status === "notified_reminder" && parserId === "fubon_cc_local") {
            const resolvedMs = latestFubonByOwner.get(owner);
            const reminderMs = parseTimestampMs(refTimestamp);
            if (resolvedMs !== undefined && reminderMs !== null && resolvedMs >= reminderMs) {
                continue;
            }
        }

        const occurredAt = refTimestamp ? refTimestamp.slice(0, 10) : "";
        const label = PARSER_LABELS[parserId] || "自動化帳單來源";
        const actionHint = buildAnomalyActionHint(parserId, status);

        sanitized.push({
            id,
            owner,
            parser_id: parserId,
            channel,
            status,
            label,
            action_hint: actionHint,
            occurred_at: occurredAt,
        });
    }

    return sanitized;
}

export function sanitizeExpenseUpdatePayload(
    updates: Omit<Partial<Expense>, "amount"> & {
        amount?: number | string | null;
        [key: string]: unknown;
    }
): Partial<Expense> {
    const out: Record<string, unknown> = { ...updates };

    if ("amount" in updates && updates.amount !== undefined) {
        out.amount = parseAndValidateExpenseAmount(updates.amount);
    }

    if ("goal_id" in updates) {
        if (updates.goal_id === undefined) {
            delete out.goal_id;
        } else {
            const sanitizedGoalId = updates.goal_id === "" ? null : updates.goal_id;
            out.goal_id = sanitizedGoalId;
            out.project_label = sanitizedGoalId ? "goal" : "general";
        }
    }

    if ("category_id" in updates) {
        if (updates.category_id === undefined) {
            delete out.category_id;
        } else {
            out.category_id = updates.category_id === "" ? null : updates.category_id;
        }
    }

    return out as Partial<Expense>;
}

export function getClassificationMethodHint(
    method: string | null | undefined
): string | null {
    const normalized = typeof method === "string" ? method.trim().toLowerCase() : "";
    if (!normalized) return null;
    if (normalized === "db_rule") {
        return "商戶規則";
    }
    if (normalized === "item_rule") {
        return "品項規則";
    }
    if (normalized === "confirmed_recurring") {
        return "已確認固定";
    }
    if (normalized === "rule" || normalized === "rules" || normalized === "rules_yaml") {
        return "規則";
    }
    if (
        normalized === "gemini" ||
        normalized === "gemini_batch" ||
        normalized === "llm" ||
        normalized === "ai"
    ) {
        return "AI";
    }
    if (normalized === "recurring_rule" || normalized === "recurring") {
        return "固定週期";
    }
    return null;
}

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

export function resolveSettlementStartDate(startDate?: string | null): string | null {
    if (startDate === undefined || startDate === null) {
        return null;
    }
    const trimmed = String(startDate).trim();
    if (!trimmed) {
        return null;
    }
    if (!ISO_DATE_RE.test(trimmed)) {
        throw new Error(`無效起始日期: ${trimmed}`);
    }
    return trimmed;
}

export interface SettlementAggregateRow {
    py_credit: number;
    py_debit: number;
    settled_by_py: number;
    settled_by_kigo: number;
}

export interface SplitSettlementSummaryPayload {
    py_credit: number;
    py_debit: number;
    net_balance: number;
    base_balance: number;
    settled_total: number;
    summary: string;
    balance_status: string;
    abs_balance: number;
    cutover_date: string | null;
}

export function buildSettlementSummaryPayload(
    row: SettlementAggregateRow,
    options?: { startDate?: string | null; lang?: string }
): SplitSettlementSummaryPayload {
    const cutoverDate = resolveSettlementStartDate(options?.startDate);
    const isEn = options?.lang === "en";
    const pyCredit = Number(row.py_credit) || 0;
    const pyDebit = Number(row.py_debit) || 0;
    const settledByPY = Number(row.settled_by_py) || 0;
    const settledByKigo = Number(row.settled_by_kigo) || 0;

    const baseBalance = pyCredit - pyDebit;
    const currentBalance = baseBalance + settledByPY - settledByKigo;
    const summaryText = isEn
        ? currentBalance > 0
            ? "Kigo owes PY"
            : currentBalance < 0
              ? "PY owes Kigo"
              : "Balanced (No Debt)"
        : currentBalance > 0
          ? "Kigo 應給付 PY"
          : currentBalance < 0
            ? "PY 應給付 Kigo"
            : "雙方互不相欠";

    return {
        py_credit: pyCredit,
        py_debit: pyDebit,
        net_balance: currentBalance,
        base_balance: baseBalance,
        settled_total: settledByPY + settledByKigo,
        summary: summaryText,
        balance_status: isEn
            ? currentBalance === 0
                ? "Settled"
                : "Pending"
            : currentBalance === 0
              ? "已結清"
              : "待結算",
        abs_balance: Math.abs(currentBalance),
        cutover_date: cutoverDate,
    };
}

export interface SplitExpenseInput {
    date: string;
    amount: number;
    paid_by: string;
    paid_for: string;
    is_reviewed?: boolean;
    is_dismissed?: boolean;
}

export interface SplitSettlementInput {
    settlement_date: string;
    amount: number;
    payer: string;
    payee?: string;
}

export function computeSplitSettlementMetrics(
    expenses: SplitExpenseInput[],
    settlements: SplitSettlementInput[],
    options?: { startDate?: string | null; endDate?: string | null; lang?: string }
): SplitSettlementSummaryPayload {
    const startDate = resolveSettlementStartDate(options?.startDate);
    const endDate = options?.endDate?.trim() || null;

    let pyCredit = 0;
    let pyDebit = 0;

    for (const exp of expenses) {
        if (exp.is_reviewed === false || exp.is_dismissed === true) continue;
        if (startDate && exp.date < startDate) continue;
        if (endDate && exp.date > endDate) continue;

        const amount = Number(exp.amount) || 0;
        const pBy = String(exp.paid_by).toUpperCase();
        const pFor = String(exp.paid_for).toUpperCase();

        if (pBy === "PY") {
            if (pFor === "KIGO") pyCredit += amount;
            else if (pFor === "BOTH") pyCredit += amount * 0.5;
        } else if (pBy === "KIGO") {
            if (pFor === "PY") pyDebit += amount;
            else if (pFor === "BOTH") pyDebit += amount * 0.5;
        }
    }

    let settledByPY = 0;
    let settledByKigo = 0;

    for (const s of settlements) {
        if (startDate && s.settlement_date < startDate) continue;
        if (endDate && s.settlement_date > endDate) continue;

        const payer = String(s.payer).toUpperCase();
        const amt = Number(s.amount) || 0;
        if (payer === "PY") settledByPY += amt;
        else if (payer === "KIGO") settledByKigo += amt;
    }

    return buildSettlementSummaryPayload(
        {
            py_credit: pyCredit,
            py_debit: pyDebit,
            settled_by_py: settledByPY,
            settled_by_kigo: settledByKigo,
        },
        { startDate, lang: options?.lang }
    );
}

export interface SettlementHistoryRecord {
    id: string;
    settlement_date: string;
    amount: number;
    payer: string;
    payee: string;
    project_label?: string | null;
    goal_id?: string | null;
    notes?: string | null;
}

export interface SettlementHistoryView<T extends SettlementHistoryRecord> {
    isScopedTab: boolean;
    scopedItems: T[];
    allLedgerItems: T[];
    allItems: T[];
    defaultScope: "tab" | "all";
}

export function resolveSettlementHistoryView<T extends SettlementHistoryRecord>(
    history: T[] | null | undefined,
    activeTab?: string | null
): SettlementHistoryView<T> {
    const items = Array.isArray(history) ? history : [];
    const tab = (activeTab || "all").trim() || "all";
    const allLedgerItems = items.filter(
        (item) => !item.goal_id && (!item.project_label || item.project_label === "all")
    );

    if (tab === "all") {
        return {
            isScopedTab: false,
            scopedItems: items,
            allLedgerItems,
            allItems: items,
            defaultScope: "all",
        };
    }

    const scopedItems =
        tab === "general"
            ? items.filter((item) => !item.goal_id && item.project_label === "general")
            : items.filter((item) => item.goal_id === tab);

    const defaultScope: "tab" | "all" =
        scopedItems.length > 0 ? "tab" : allLedgerItems.length > 0 ? "all" : "tab";

    return {
        isScopedTab: true,
        scopedItems,
        allLedgerItems,
        allItems: items,
        defaultScope,
    };
}
