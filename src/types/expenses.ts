export type ReconciliationStatus =
    | 'none'
    | 'provisional'
    | 'reconciled'
    | 'statement_only'
    | 'invoice_only';

export type IngestionAnomalyStatus =
    | 'needs_password'
    | 'checksum_mismatch'
    | 'failed'
    | 'notified_reminder';

export interface IngestionAnomaly {
    id: string;
    owner: 'Kigo' | 'PY';
    parser_id: string;
    channel: 'gmail' | 'local_folder' | 'recurring';
    status: IngestionAnomalyStatus;
    label: string;
    action_hint: string;
    occurred_at: string;
}

export interface ExpenseLineItem {
    name: string;
    subtotal: number;
}

export interface ExpenseMetadata {
    schema_version?: number;
    source_type?: string;
    parser_id?: string;
    bank?: string;
    account_or_card_last4?: string;
    statement_period?: string;
    posting_date?: string;
    gmail_message_id?: string;
    is_refund_or_credit?: boolean;
    invoice_voided?: boolean;
    installment?: string;
    fx_original?: {
        currency: string;
        amount: number;
        fee_twd?: number;
    };
    items?: ExpenseLineItem[];
    reconciled_sources?: Array<Record<string, unknown>>;
    classification?: {
        method?: string;
        confidence?: number;
        paid_for_reason?: string;
        model?: string;
        pattern?: string;
        rule_id?: string;
    };
    duplicate_of_id?: string | null;
    auto_approved?: boolean;
    auto_approve_reason?: string;
    auto_approve_blocked_reason?: string;
    [key: string]: unknown;
}

export interface Expense {
    id: string;
    date: string; // YYYY-MM-DD
    store_name: string;
    amount: number;
    currency: string;
    category_id?: string | null;
    project_label: string;
    goal_id?: string | null;
    paid_by: string;   // 'PY' | 'Kigo'
    paid_for: string;  // 'Both' | 'PY' | 'Kigo'
    is_reviewed: boolean;
    is_automated: boolean;
    is_duplicate: boolean;
    is_dismissed?: boolean;
    reconciliation_status?: ReconciliationStatus;
    einvoice_id?: string | null;
    metadata?: ExpenseMetadata;
    categories?: ExpenseCategory;
    created_at: string;
}

export interface ExpenseCategory {
    id: string;
    name: string;
    icon?: string;
    color?: string;
}

export interface AASettlement {
    total_py_paid: number;
    total_kigo_paid: number;
    py_owes_kigo: number;
    kigo_owes_py: number;
    net_settlement: {
        from: string;
        to: string;
        amount: number;
    };
}

export interface Settlement {
    id: string;
    settlement_date: string;
    amount: number;
    payer: string;   // 'PY', 'Kigo'
    payee: string;   // 'PY', 'Kigo'
    project_label: string;
    goal_id?: string | null;
    notes?: string;
    created_at: string;
}

export type RecurringBillGroup = 'housing_transfer' | 'living' | 'installment' | 'card_funding';

export type RecurringCadence = 'monthly' | 'bimonthly' | 'quarterly' | 'semiannual' | 'annual';

export type RecurringBillStatus = 'candidate' | 'confirmed' | 'paused' | 'dismissed';

export interface RecurringBill {
    id: string;
    fingerprint: string;
    name: string;
    owner: 'Kigo' | 'PY' | 'Both';
    bill_group: RecurringBillGroup;
    cadence: RecurringCadence;
    status: RecurringBillStatus;
    expected_amount: number;
    amount_min?: number | null;
    amount_max?: number | null;
    amount_cv?: number | null;
    payment_method?: string | null;
    category_id?: string | null;
    anchor_day?: number | null;
    observed_count: number;
    median_gap_days?: number | null;
    first_seen_date?: string | null;
    last_seen_date?: string | null;
    next_expected_date?: string | null;
    end_date?: string | null;
    notes?: string | null;
    metadata?: Record<string, unknown>;
    created_at: string;
    updated_at: string;
}

export type ClassificationRuleTarget = 'merchant' | 'item';
export type ClassificationRuleMatchType = 'exact' | 'contains' | 'regex';
export type ClassificationRuleOrigin = 'seed' | 'user_locked' | 'auto_learned';

export interface ClassificationRule {
    id: string;
    rule_key: string;
    match_target: ClassificationRuleTarget;
    match_type: ClassificationRuleMatchType;
    pattern: string;
    display_label?: string | null;
    category_id: string;
    paid_for: 'Both' | 'Kigo' | 'PY';
    goal_id?: string | null;
    auto_approve: boolean;
    max_auto_amount?: number | null;
    origin: ClassificationRuleOrigin;
    priority: number;
    enabled: boolean;
    hit_count: number;
    last_matched_at?: string | null;
    notes?: string | null;
    created_at: string;
    updated_at: string;
}
