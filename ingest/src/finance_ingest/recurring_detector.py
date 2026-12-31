"""Recurring / fixed bill frequency detection and non-destructive upsert planner."""

from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
import hashlib
import re
import statistics
from typing import Any, Literal

from finance_ingest.reconciler import _canonicalize_tw_merchant

BillGroup = Literal["housing_transfer", "living", "installment", "card_funding"]
Cadence = Literal["monthly", "bimonthly", "quarterly", "semiannual", "annual"]

CADENCE_MONTHS: dict[Cadence, int] = {
    "monthly": 1,
    "bimonthly": 2,
    "quarterly": 3,
    "semiannual": 6,
    "annual": 12,
}

SOURCE_LABELS: dict[str, str] = {
    "sinopac_cc_stmt": "永豐信用卡",
    "sinopac_cc_instant": "永豐信用卡",
    "taishin_cc_stmt": "台新信用卡",
    "hsbc_cc_instant": "滙豐信用卡",
    "hsbc_cc_stmt": "滙豐信用卡",
    "hsbc_cc_local": "滙豐信用卡",
    "hsbc_stmt": "滙豐銀行",
    "dbs_cc_stmt": "星展信用卡",
    "cathay_cc_stmt": "國泰世華信用卡",
    "sc_cc_stmt": "渣打信用卡",
    "fubon_cc_local": "富邦信用卡",
    "sc_transfer_tx": "渣打網銀轉帳",
    "sinopac_dawho_tx": "永豐DAWHO轉帳",
    "sinopac_autodebit": "永豐自動代扣",
    "sc_bank_stmt": "渣打活存",
    "sinopac_bank_stmt": "永豐活存",
    "taishin_bank_stmt": "台新活存",
    "taishin_richart_xls": "台新Richart活存",
    "landbank_bank_stmt": "土銀數存",
    "utility_ebill": "電子帳單事件",
    "public_db": "歷史帳目",
}

NOISE_MERCHANT_RE = re.compile(
    r"(國外交易服務費|國外交易手續費|循環利息|違約金|"
    r"^(?:優步|優食)[－\-]|^連加[＊*]|^全支付[－\-](?:全聯|全家|7-11|統一超商)|"
    r"全家便利商店|統一超商|7-11|7-eleven|全聯|大全聯|小北百貨|屈臣氏|康是美|寶雅|"
    r"富邦momo|momo|蝦皮|shopee|coupang(?!.*(?:會員|wow))|酷澎(?!.*(?:會員|wow))|"
    r"麥當勞|星巴克|路易莎|停車|城市車旅|日月亭|youparking|etag|悠遊卡自動加值|"
    r"加油|中油|快充|電能|高鐵|台鐵|車隊|uber\s*\*?trip|grab|百貨|outlet|餐廳|餐盒|便當|燒臘|牛肉麵|雞排|蒸餃)",
    re.IGNORECASE,
)

PLAIN_OWN_TRANSFER_MEMO_RE = re.compile(r"^(?:台新|大戶|轉匯豐|轉台新|轉大戶\d*|溫馨提醒|渣打網銀轉帳)$")
ONE_OFF_TRANSFER_RE = re.compile(r"(頭期|訂金|尾款|裝潢|工程|搬家|律師|買相機)")
CARD_FUNDING_MEMO_RE = re.compile(r"(卡費|信用卡|轉匯豐|轉台新|轉大戶|借台新|^台新$|^大戶$|^台$)")
CHILDCARE_MEMO_RE = re.compile(r"(學費|托嬰|幼兒園|保母)")
HOA_MEMO_RE = re.compile(r"(管理費|管理委員會)")
HOUSING_MEMO_RE = re.compile(r"(房貸|房子)")


def normalize_counterparty_account(raw: str | None) -> str:
    """Normalize bank counterparty account into canonical `bank:*tail4` (never persists full digits).

    Handles:
    - Masked bank:acct (`822:00000*****1111`, `822-00000●●●●●1111`, `822:00000XXXX1111`)
    - Unmasked bank:acct (`822:00000123451111`)
    - Unseparated 13+ digit bank+account (`81200000000002222` from DAWHO `轉入帳號`)
    """
    s = (raw or "").strip()
    if not s:
        return ""
    m_bank = re.match(r"^\s*(\d{3})\s*[-:]\s*(.+)$", s)
    if m_bank:
        bank = m_bank.group(1)
        rest = m_bank.group(2)
        digits = re.sub(r"\D+", "", rest)
        if not digits:
            return ""
        tail = digits[-4:] if len(digits) >= 4 else digits
        return f"{bank}:*{tail}"
    digits = re.sub(r"\D+", "", s)
    if len(digits) >= 13:
        bank = digits[:3]
        acct_digits = digits[3:]
        tail = acct_digits[-4:] if len(acct_digits) >= 4 else acct_digits
        return f"{bank}:*{tail}"
    if len(digits) >= 4:
        return f"acct:*{digits[-4:]}"
    return ""


@dataclass(frozen=True)
class RecurringEvent:
    owner: str
    source: str
    merchant: str
    date: str  # ISO YYYY-MM-DD
    amount: Decimal
    counterparty_account: str = ""
    counterparty_name: str = ""
    installment: str | None = None
    category_id: str | None = None


@dataclass(frozen=True)
class DetectedBill:
    fingerprint: str
    name: str
    owner: str
    bill_group: BillGroup
    cadence: Cadence
    expected_amount: Decimal
    amount_min: Decimal
    amount_max: Decimal
    amount_cv: float
    payment_method: str
    anchor_day: int
    observed_count: int
    median_gap_days: float | None
    first_seen_date: str
    last_seen_date: str
    next_expected_date: str
    end_date: str | None = None
    category_id: str | None = None
    notes: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


def _add_months(iso_date: str, months: int) -> str:
    d = date.fromisoformat(iso_date)
    total_m = (d.year * 12 + (d.month - 1)) + months
    yr = total_m // 12
    mo = (total_m % 12) + 1
    day = min(d.day, calendar.monthrange(yr, mo)[1])
    return date(yr, mo, day).isoformat()


def compute_next_expected_date(last_seen_date: str, cadence: Cadence) -> str:
    """Add cadence interval months to last_seen_date with month-end clamping."""
    return _add_months(last_seen_date, CADENCE_MONTHS[cadence])


def _make_fingerprint(owner: str, canonical_key: str) -> str:
    digest = hashlib.sha256(f"{owner}|{canonical_key}".encode("utf-8")).hexdigest()[:16]
    return f"v1:fixed:{owner}:{digest}"


def _classify_event_key(ev: RecurringEvent) -> tuple[str, str, BillGroup, bool, Cadence | None] | None:
    """Return (canonical_key, display_name, bill_group, is_known_fixed_domain, forced_cadence) or None."""
    m = (ev.merchant or "").strip()
    if not m or ev.amount <= 0:
        return None
    src = ev.source

    # 1. Housing / mortgage transfers (explicitly tracked in housing_transfer group)
    if src in ("sc_transfer_tx", "sinopac_dawho_tx") or any(k in m for k in ("房貸", "轉永豐房子")):
        if any(k in m for k in ("頭期", "裝潢", "工程", "尾款")):
            return None
        if any(k in m for k in ("房貸", "房子")):
            norm_cp = re.sub(r"[●*＊]+", "*", ev.counterparty_account or "")
            cp_digits = re.sub(r"\D+", "", norm_cp)
            cp_suffix = cp_digits[-4:] if len(cp_digits) >= 4 else cp_digits[-2:]
            key = f"housing::{norm_cp or m}"
            label = f"{m}" + (f" (帳號尾碼 {cp_suffix})" if cp_suffix and cp_suffix not in m else "")
            return key, label, "housing_transfer", True, "monthly"

    # 2. Fixed multi-period installments (e.g. 114年度綜所稅款 第06/12期, or SinoPac 6- 4 期 : 遠東百貨...)
    inst_str = ev.installment
    if not inst_str:
        m_inst = re.search(r"第\s*(\d+)\s*/\s*(\d+)\s*期", m)
        if m_inst:
            inst_str = f"{m_inst.group(1)}/{m_inst.group(2)}"
        else:
            m_dash = re.search(r"(\d+)\s*-\s*(\d+)\s*期", m)
            if m_dash:
                inst_str = f"{m_dash.group(2)}/{m_dash.group(1)}"
    if inst_str and "/" in inst_str:
        try:
            _, total_p = (int(x.strip()) for x in inst_str.split("/", 1))
        except ValueError:
            total_p = 0
        if total_p >= 6:
            base_name = re.sub(r"^\d+\s*-\s*\d+\s*期\s*[:：]?\s*", "", m).strip()
            base_name = re.sub(r"\s*第\s*\d+\s*/\s*\d+\s*期.*$", "", base_name).strip()
            base_name = re.sub(r"\s*/TW\s*$", "", base_name, flags=re.IGNORECASE).strip()
            return f"installment::{base_name}", f"{base_name} ({total_p}期分期)", "installment", True, "monthly"

    # 3. Skip plain own-account transfers (liquidity shuffling)
    if src in ("sc_transfer_tx", "sinopac_dawho_tx"):
        if PLAIN_OWN_TRANSFER_MEMO_RE.match(m):
            return None
        if any(k in m or k in ev.counterparty_name for k in ("學費", "托嬰", "幼兒園", "保母")):
            return f"transfer::childcare::{ev.counterparty_account or 'school'}", "托嬰／學費轉帳", "living", True, "monthly"
        if "管理費" in m or "管理委員會" in ev.counterparty_name:
            return f"transfer::hoa::{ev.counterparty_account or 'hoa'}", "社區管理費", "living", True, None
        # Other transfers: only consider if repeating with known counterparty and not one-off memo
        if ev.counterparty_account:
            return f"transfer::{ev.counterparty_account}", m[:24], "living", False, None
        return None

    # 4. Known fixed utility / telecom / subscription / donation / insurance domains
    m_power = re.search(r"台電(?:公司)?電費\s*([0-9A-Za-z*xX]+)", m)
    if m_power:
        tail = m_power.group(1)[-3:]
        return f"util::taipower::{tail}", f"台電電費 (電號尾碼 {tail})", "living", True, "bimonthly"

    m_water = re.search(r"(?:台水水費|自來水(?:公司)?水費)\s*([0-9A-Za-z*xX]+)", m)
    if m_water:
        tail = m_water.group(1)[-3:]
        return f"util::water::{tail}", f"自來水水費 (水號尾碼 {tail})", "living", True, "bimonthly"

    if "瓦斯" in m:
        return "util::gas", "欣中瓦斯費", "living", True, "bimonthly"

    if "中華電信" in m:
        return "telco::cht", "中華電信電信費", "living", True, "monthly"

    if re.search(r"繳交.*電話費", m):
        return "telco::mobile_autodebit", "手機電話費代繳", "living", True, "monthly"

    if "訊聯生物科技" in m:
        return "childcare::bionet", "訊聯生物科技", "living", True, "monthly"

    if "無國界醫生" in m:
        return "charity::msf", "無國界醫生基金會 (定期捐款)", "living", True, "monthly"
    if "聯合勸募" in m:
        return "charity::unitedway", "中華社會福利聯合勸募協會 (定期捐款)", "living", True, "monthly"

    upper = m.upper()
    if "YOUTUBE" in upper:
        return "sub::youtube", "YouTube Premium", "living", True, "monthly"
    if "GOOGLE ONE" in upper:
        return "sub::google_one", "Google One", "living", True, None
    if "ANTHROPIC" in upper or "CLAUDE" in upper:
        return "sub::claude", "Anthropic Claude", "living", True, "monthly"
    if "OPENAI" in upper or "CHATGPT" in upper:
        return "sub::openai", "OpenAI / ChatGPT", "living", True, "monthly"
    if "SPOTIFY" in upper:
        return "sub::spotify", "Spotify", "living", True, "monthly"
    if "NETFLIX" in upper:
        return "sub::netflix", "Netflix", "living", True, "monthly"
    if "酷澎" in m and ("會員" in m or "WOW" in upper or "ＷＯＷ" in m):
        return "sub::coupang_wow", "酷澎 WOW 會員", "living", True, "monthly"
    if "優食台灣" in m and ev.amount in (Decimal("120"), Decimal("129"), Decimal("199"), Decimal("1200")):
        return "sub::uber_one", "Uber One 會員", "living", True, "monthly"
    if "台灣特斯拉" in m and ev.amount in (Decimal("199"), Decimal("200"), Decimal("300")):
        return "sub::tesla_conn", "Tesla 頂級連線", "living", True, "monthly"

    if any(k in m for k in ("火險", "地震險")):
        return "ins::mortgage_fire", "住宅火險＋地震險", "living", True, "annual"
    if any(k in m for k in ("人壽", "產物保險")):
        # Exclude short-term travel/event policies unless observed >= 2 or clearly life/home insurance
        canon_ins = _canonicalize_tw_merchant(m, {})
        short_ins = re.sub(r"\d+", "", canon_ins).strip()[:12]
        return f"ins::{short_ins}", f"{short_ins} (保險)", "living", True, None

    # 5. Reject known variable retail / food delivery / FX fee noise
    if NOISE_MERCHANT_RE.search(m):
        return None

    # 6. Generic recurring merchant fallback (strictly requires >=3 cycles and low CV)
    canon = _canonicalize_tw_merchant(m, {})
    if len(canon) < 3:
        return None
    return f"generic::{canon[:20]}", m[:28], "living", False, None


def _infer_cadence(dates_sorted: list[date], forced: Cadence | None, is_known_annual_like: bool) -> tuple[Cadence | None, float | None, int]:
    uniq: list[date] = []
    for d in dates_sorted:
        if not uniq or (d - uniq[-1]).days >= 10:
            uniq.append(d)
    if len(uniq) < 2:
        if forced:
            return forced, None, len(uniq)
        if is_known_annual_like:
            return "annual", None, len(uniq)
        return None, None, len(uniq)

    gaps = [(uniq[i] - uniq[i - 1]).days for i in range(1, len(uniq))]
    med = float(statistics.median(gaps))
    if 22 <= med <= 38:
        return "monthly", round(med, 1), len(uniq)
    if 48 <= med <= 72:
        return "bimonthly", round(med, 1), len(uniq)
    if 75 <= med <= 115:
        return "quarterly", round(med, 1), len(uniq)
    if 150 <= med <= 240:
        return "semiannual", round(med, 1), len(uniq)
    if 320 <= med <= 400:
        return "annual", round(med, 1), len(uniq)
    if forced:
        return forced, round(med, 1), len(uniq)
    return None, round(med, 1), len(uniq)


def _pick_account_label(
    acct_key: str,
    memos: list[str],
    bill_group: BillGroup,
    role: str,
) -> str:
    """Choose a clean human-readable label for a counterparty-account recurring stream."""
    acct_badge = acct_key.replace(":*", "-*")
    if role == "housing":
        preferred = [m for m in memos if HOUSING_MEMO_RE.search(m)]
        base = max(preferred, key=len) if preferred else "房貸／房屋專戶"
        return f"{base} ({acct_badge})"
    if role == "childcare":
        preferred = [m for m in memos if CHILDCARE_MEMO_RE.search(m)]
        base = preferred[-1] if preferred else "托嬰／學費轉帳"
        return f"{base} ({acct_badge})"
    if role == "hoa":
        return f"社區管理費 ({acct_badge})"
    if role == "card_funding":
        preferred = [m for m in memos if "卡費" in m or "信用卡" in m]
        if not preferred:
            preferred = [m for m in memos if len(m) >= 2]
        base = preferred[-1] if preferred else "卡費／帳戶調撥"
        return f"{base} ({acct_badge})"
    base = memos[-1][:20] if memos else "定期轉帳"
    return f"{base} ({acct_badge})"


def _compute_ytd_telemetry(evs: list[RecurringEvent], ref_date: date) -> dict[str, Any]:
    """Compute exact current-year cumulative spend & count from observed events."""
    yr_prefix = f"{ref_date.year:04d}-"
    ytd_evs = [e for e in evs if (e.date or "").startswith(yr_prefix) and e.amount > 0]
    ytd_total = round(sum(float(e.amount) for e in ytd_evs), 2)
    return {
        "ytd_year": ref_date.year,
        "ytd_total": ytd_total,
        "ytd_count": len(ytd_evs),
    }


def _detect_counterparty_account_bills(
    transfer_events: list[RecurringEvent],
    *,
    ref_date: date,
) -> list[DetectedBill]:
    """Aggregate transfer events across owners & source banks by normalized counterparty account, summing per month."""
    by_acct: dict[str, list[RecurringEvent]] = defaultdict(list)
    for ev in transfer_events:
        acct_key = normalize_counterparty_account(ev.counterparty_account)
        if acct_key and ev.amount > 0:
            by_acct[acct_key].append(ev)

    detected: list[DetectedBill] = []
    for acct_key, raw_evs in sorted(by_acct.items()):
        # Drop explicit one-off lump-sum / renovation / downpayment transfers inside the bucket
        evs = [
            e
            for e in raw_evs
            if not ONE_OFF_TRANSFER_RE.search(e.merchant or "")
            and not ONE_OFF_TRANSFER_RE.search(e.counterparty_name or "")
        ]
        if not evs:
            continue

        all_memos = [(e.merchant or "").strip() for e in evs if (e.merchant or "").strip()]
        all_cp_names = [(e.counterparty_name or "").strip() for e in evs if (e.counterparty_name or "").strip()]
        combined_text = " ".join(all_memos + all_cp_names)

        # Classify semantic role of this recipient account
        bill_group: BillGroup
        role: str
        is_known = True
        forced_cadence: Cadence | None = "monthly"

        if HOUSING_MEMO_RE.search(combined_text):
            bill_group, role = "housing_transfer", "housing"
        elif CHILDCARE_MEMO_RE.search(combined_text):
            bill_group, role = "living", "childcare"
        elif HOA_MEMO_RE.search(combined_text):
            bill_group, role, forced_cadence = "living", "hoa", None
        elif CARD_FUNDING_MEMO_RE.search(combined_text):
            # Credit card payoffs & liquidity shuffles are liability offsets (card spend is already in CC statements)
            continue
        else:
            bill_group, role, is_known, forced_cadence = "living", "generic_transfer", False, None

        # Preserve all genuine transfer tranches (including same-day split tranches of identical amount)
        unique_evs = sorted(evs, key=lambda x: (x.date, x.owner))

        by_month: dict[str, list[RecurringEvent]] = defaultdict(list)
        for e in unique_evs:
            by_month[e.date[:7]].append(e)

        months_sorted = sorted(by_month.keys())
        monthly_totals: list[Decimal] = []
        monthly_anchor_dates: list[date] = []
        monthly_breakdown: list[dict[str, Any]] = []

        for ym in months_sorted:
            m_evs = by_month[ym]
            m_sum = sum((e.amount for e in m_evs), Decimal("0"))
            monthly_totals.append(m_sum)
            last_dt = max(date.fromisoformat(e.date) for e in m_evs)
            monthly_anchor_dates.append(last_dt)
            monthly_breakdown.append(
                {
                    "month": ym,
                    "total": float(m_sum),
                    "tx_count": len(m_evs),
                    "owners": sorted({e.owner for e in m_evs}),
                }
            )

        cadence, med_gap, n_cycles = _infer_cadence(monthly_anchor_dates, forced_cadence, False)
        if not cadence:
            continue
        # Monthly-forced domains (housing/childcare/card_funding) stay monthly even if one month was paid elsewhere
        if forced_cadence == "monthly" and cadence == "bimonthly" and (med_gap is None or med_gap < 75):
            cadence = "monthly"

        amts = [float(t) for t in monthly_totals if t > 0]
        if not amts:
            continue
        avg_amt = statistics.mean(amts)
        med_amt = Decimal(str(round(statistics.median(amts), 2)))
        cv = (statistics.stdev(amts) / avg_amt) if len(amts) >= 2 and avg_amt > 0 else 0.0

        if not is_known:
            if n_cycles < 3 or cv > 0.20:
                continue
        elif role != "hoa" and n_cycles < 2:
            continue

        payers = sorted({e.owner for e in unique_evs if e.owner in ("Kigo", "PY")})
        owner_val = "Both" if len(payers) > 1 else (payers[0] if payers else "Both")
        sources_sorted = sorted({e.source for e in unique_evs})
        pay_methods = " / ".join(SOURCE_LABELS.get(s, s) for s in sources_sorted)

        anchor_day = int(round(statistics.median([d.day for d in monthly_anchor_dates])))
        last_ev_date = max(e.date for e in unique_evs)
        first_ev_date = min(e.date for e in unique_evs)
        next_exp = compute_next_expected_date(last_ev_date, cadence)
        cat_id = next((e.category_id for e in reversed(unique_evs) if e.category_id), None)
        ckey = f"acct::{bill_group}::{acct_key}"

        detected.append(
            DetectedBill(
                fingerprint=_make_fingerprint("acct", ckey),
                name=_pick_account_label(acct_key, all_memos, bill_group, role),
                owner=owner_val,
                bill_group=bill_group,
                cadence=cadence,
                expected_amount=med_amt,
                amount_min=Decimal(str(round(min(amts), 2))),
                amount_max=Decimal(str(round(max(amts), 2))),
                amount_cv=round(cv, 3),
                payment_method=pay_methods,
                anchor_day=max(1, min(31, anchor_day)),
                observed_count=n_cycles,
                median_gap_days=med_gap,
                first_seen_date=first_ev_date,
                last_seen_date=last_ev_date,
                next_expected_date=next_exp,
                end_date=None,
                category_id=cat_id,
                metadata={
                    "canonical_key": ckey,
                    "counterparty_account": acct_key,
                    "payers": payers,
                    "source_types": sources_sorted,
                    "aggregation_mode": "counterparty_account_monthly_sum",
                    "monthly_breakdown": monthly_breakdown[-6:],
                    **_compute_ytd_telemetry(unique_evs, ref_date),
                },
            )
        )

    return detected


def detect_recurring_bills(
    events: list[RecurringEvent],
    *,
    as_of_date: date | None = None,
) -> list[DetectedBill]:
    """Group historical events, infer billing cadences, and return clean recurring bill candidates."""
    ref_date = as_of_date or date.today()
    acct_transfer_events: list[RecurringEvent] = []
    other_events: list[RecurringEvent] = []

    for ev in events:
        if ev.source in ("sc_transfer_tx", "sinopac_dawho_tx") and normalize_counterparty_account(ev.counterparty_account):
            acct_transfer_events.append(ev)
        else:
            other_events.append(ev)

    detected: list[DetectedBill] = _detect_counterparty_account_bills(acct_transfer_events, ref_date=ref_date)

    grouped: dict[tuple[str, str], list[tuple[RecurringEvent, str, BillGroup, bool, Cadence | None]]] = defaultdict(list)

    for ev in other_events:
        classified = _classify_event_key(ev)
        if not classified:
            continue
        ckey, display_name, group, is_known, forced = classified
        grouped[(ev.owner, ckey)].append((ev, display_name, group, is_known, forced))
    for (owner, ckey), items in sorted(grouped.items()):
        # Deduplicate overlapping sources on same (date, amount)
        dedup: dict[tuple[str, Decimal], tuple[RecurringEvent, str, BillGroup, bool, Cadence | None]] = {}
        for item in items:
            ev = item[0]
            dedup[(ev.date, ev.amount.quantize(Decimal("0.01")))] = item
        ordered = sorted(dedup.values(), key=lambda x: x[0].date)

        evs = [x[0] for x in ordered]
        display_name = ordered[-1][1]
        bill_group = ordered[-1][2]
        is_known = ordered[-1][3]
        forced_cadence = ordered[-1][4]

        dts = [date.fromisoformat(e.date) for e in evs]
        is_annual_like = ckey.startswith("ins::")
        cadence, med_gap, n_cycles = _infer_cadence(dts, forced_cadence, is_annual_like)
        if not cadence:
            continue

        # Minimum evidence thresholds to eliminate false positives
        amts = [float(e.amount) for e in evs if e.amount > 0]
        if not amts:
            continue
        avg_amt = statistics.mean(amts)
        med_amt = Decimal(str(round(statistics.median(amts), 2)))
        cv = (statistics.stdev(amts) / avg_amt) if len(amts) >= 2 and avg_amt > 0 else 0.0

        if not is_known:
            # Generic merchants require >= 3 regular cycles AND stable amount (CV <= 0.15)
            if n_cycles < 3 or cv > 0.15:
                continue
        elif bill_group == "housing_transfer":
            # Housing transfers must recur at least twice (exclude one-off lump sum entries)
            if n_cycles < 2:
                continue
        elif bill_group == "living" and not is_annual_like and ckey != "util::gas" and not ckey.startswith("transfer::hoa::"):
            # Standard monthly/bimonthly living bills need >= 2 observations
            if n_cycles < 2:
                continue

        # Compute installment end_date if applicable
        end_date: str | None = None
        last_ev = evs[-1]
        if bill_group == "installment":
            inst_raw = last_ev.installment
            if not inst_raw:
                m_i = re.search(r"第\s*(\d+)\s*/\s*(\d+)\s*期", last_ev.merchant)
                if m_i:
                    inst_raw = f"{m_i.group(1)}/{m_i.group(2)}"
            if inst_raw and "/" in inst_raw:
                cur_p, tot_p = (int(x.strip()) for x in inst_raw.split("/", 1))
                rem = max(0, tot_p - cur_p)
                end_date = _add_months(last_ev.date, rem)

        anchor_day = int(round(statistics.median([d.day for d in dts])))
        next_exp = compute_next_expected_date(last_ev.date, cadence)
        pay_method = SOURCE_LABELS.get(last_ev.source, last_ev.source)
        cat_id = next((e.category_id for e in reversed(evs) if e.category_id), None)

        detected.append(
            DetectedBill(
                fingerprint=_make_fingerprint(owner, ckey),
                name=display_name,
                owner=owner if owner in ("Kigo", "PY", "Both") else "Both",
                bill_group=bill_group,
                cadence=cadence,
                expected_amount=med_amt,
                amount_min=Decimal(str(round(min(amts), 2))),
                amount_max=Decimal(str(round(max(amts), 2))),
                amount_cv=round(cv, 3),
                payment_method=pay_method,
                anchor_day=max(1, min(31, anchor_day)),
                observed_count=n_cycles,
                median_gap_days=med_gap,
                first_seen_date=evs[0].date,
                last_seen_date=last_ev.date,
                next_expected_date=next_exp,
                end_date=end_date,
                category_id=cat_id,
                metadata={
                    "canonical_key": ckey,
                    "source_types": sorted({e.source for e in evs}),
                    **_compute_ytd_telemetry(evs, ref_date),
                },
            )
        )

    detected.sort(key=lambda b: (b.bill_group, b.cadence, -b.expected_amount, b.name))
    return detected


def merge_detected_with_existing(
    detected: list[DetectedBill],
    existing_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Produce idempotent upsert payloads that NEVER overwrite user status or user_edited fields."""
    by_fp = {str(r["fingerprint"]): r for r in existing_rows if r.get("fingerprint")}
    payloads: list[dict[str, Any]] = []

    for b in detected:
        prev = by_fp.get(b.fingerprint)
        prev_meta = (prev.get("metadata") or {}) if prev else {}
        user_edited = bool(prev_meta.get("user_edited"))

        row: dict[str, Any] = {
            "fingerprint": b.fingerprint,
            "name": str(prev["name"]) if (prev and user_edited and prev.get("name")) else b.name,
            "owner": str(prev["owner"]) if (prev and user_edited and prev.get("owner")) else b.owner,
            "bill_group": str(prev["bill_group"]) if (prev and user_edited and prev.get("bill_group")) else b.bill_group,
            "cadence": str(prev["cadence"]) if (prev and user_edited and prev.get("cadence")) else b.cadence,
            "status": str(prev["status"]) if (prev and prev.get("status")) else "candidate",
            "expected_amount": float(prev["expected_amount"]) if (prev and user_edited and prev.get("expected_amount") is not None) else float(b.expected_amount),
            "amount_min": float(b.amount_min),
            "amount_max": float(b.amount_max),
            "amount_cv": float(b.amount_cv),
            "payment_method": str(prev["payment_method"]) if (prev and user_edited and prev.get("payment_method")) else b.payment_method,
            "category_id": prev.get("category_id") if (prev and prev.get("category_id")) else b.category_id,
            "anchor_day": int(prev["anchor_day"]) if (prev and user_edited and prev.get("anchor_day")) else b.anchor_day,
            "observed_count": max(int(prev.get("observed_count") or 0), b.observed_count) if prev else b.observed_count,
            "median_gap_days": b.median_gap_days,
            "first_seen_date": min(str(prev["first_seen_date"]), b.first_seen_date) if (prev and prev.get("first_seen_date")) else b.first_seen_date,
            "last_seen_date": max(str(prev["last_seen_date"]), b.last_seen_date) if (prev and prev.get("last_seen_date")) else b.last_seen_date,
            "next_expected_date": compute_next_expected_date(
                max(str(prev["last_seen_date"]), b.last_seen_date) if (prev and prev.get("last_seen_date")) else b.last_seen_date,
                (str(prev["cadence"]) if (prev and user_edited and prev.get("cadence")) else b.cadence),  # type: ignore[arg-type]
            ),
            "end_date": prev.get("end_date") if (prev and user_edited) else b.end_date,
            "metadata": {**prev_meta, **b.metadata},
        }
        payloads.append(row)
    return payloads
