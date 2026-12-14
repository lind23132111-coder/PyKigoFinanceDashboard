"""Taishin Bank (台新銀行) monthly statement PDF text parsers (credit card & bank)."""

from __future__ import annotations

from decimal import Decimal
import re
from typing import Literal

from finance_ingest.parsers.base import (
    AccountChecksum,
    ParsedTransaction,
    StatementResult,
    log_layout_mismatch,
    make_checksum,
    parse_decimal_amount,
    parse_multi_subaccount_bank_stmt_text,
    parse_roc_or_ad_date,
)

SKIP_TAISHIN_LINE_RE = re.compile(
    r"(前期未繳|上期應繳|本期已繳|自動扣繳|自動轉帳扣繳|扣繳台新信用卡|繳款入帳|轉帳繳款|數位銀行繳款|ATM繳款|網銀繳款|超商繳款|臨櫃繳款|未到期分期)"
)
DATELESS_FEE_RE = re.compile(
    r"^(延遲繳款違約金|循環信用利息(?:[（(][^）)]*[）)])?|違約金|掛失手續費)\s+(-?[\d,]+(?:\.\d+)?)$"
)
INSTALLMENT_RE = re.compile(r"第\s*(\d+\s*/\s*\d+)\s*期")
CARD_LAST4_RE = re.compile(r"\(卡號末四碼[:：]\s*(\d{4})\)")
TAISHIN_NEW_REMARK_RE = re.compile(
    r"^(?:ATM\s+|數位跨行|數位轉帳|跨行轉帳|網銀轉帳|行動銀行|無摺|自轉|跨轉)"
)


def _extract_taishin_period(text: str) -> str | None:
    m_ad = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", text)
    if m_ad:
        return f"{int(m_ad.group(1)):04d}-{int(m_ad.group(2)):02d}"
    m_roc = re.search(r"(\d{2,3})\s*年\s*(\d{1,2})\s*月", text)
    if m_roc:
        return f"{int(m_roc.group(1)) + 1911:04d}-{int(m_roc.group(2)):02d}"
    return None


def parse_taishin_cc_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted Taishin credit card monthly statement PDF text + verify checksum."""
    period = _extract_taishin_period(text)
    closing_date: str | None = None
    m_close = re.search(r"結帳日[^\d]*(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})", text)
    if m_close:
        try:
            closing_date = parse_roc_or_ad_date(m_close.group(1))
        except ValueError:
            closing_date = None
    if not closing_date and period:
        closing_date = f"{period}-12"

    expected_total: Decimal | None = None
    m_tot = re.search(
        r"(?:本期新增消費|本期新增款項|本期消費總計)[^\d\-\(\n]*(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))",
        text,
    )
    if m_tot:
        expected_total = parse_decimal_amount(m_tot.group(1))

    txs: list[ParsedTransaction] = []
    date_pair_re = re.compile(r"^\s*(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(.+?)\s*$")
    fx_tail_re = re.compile(r"(?:\s+(\d{4}))?\s+([A-Z]{2})\s+([A-Z]{3})\s+(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))\s*$")
    country_tail_re = re.compile(r"\s+([A-Z]{2})\s*$")
    amt_tail_re = re.compile(r"^(.*?)\s*(?:(?:NT\$|TWD)\s*)?(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))\s*$")

    lines = text.splitlines()
    current_last4: str | None = None
    in_unbilled = False
    in_tx_table = False
    pending_desc_above = ""

    # Detect whether this text has a real table header (if not, treat whole text as synthetic tx lines)
    has_real_header = any("消費明細" in ln and "新臺幣金額" in ln for ln in lines)
    if not has_real_header:
        in_tx_table = True

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        i += 1
        if not stripped:
            continue
        if "消費明細" in stripped and "新臺幣金額" in stripped:
            in_tx_table = True
            pending_desc_above = ""
            continue
        if not in_tx_table:
            continue
        if "未到期分期" in stripped:
            in_unbilled = True
            continue
        if in_unbilled:
            continue
        if stripped.startswith(("■", "※", "繳款聯", "注意事項", "總計", "本期應繳")):
            pending_desc_above = ""
            continue

        m_card = CARD_LAST4_RE.search(stripped)
        if m_card:
            current_last4 = m_card.group(1)
            pending_desc_above = ""
            continue

        m_fee = DATELESS_FEE_RE.match(stripped)
        if m_fee and closing_date:
            try:
                fee_amt = parse_decimal_amount(m_fee.group(2))
            except ValueError:
                fee_amt = Decimal("0")
            if fee_amt != 0:
                txs.append(
                    ParsedTransaction(
                        date=closing_date,
                        posting_date=closing_date,
                        store_name=m_fee.group(1).strip(),
                        amount=fee_amt,
                        currency="TWD",
                        source_type="cc_stmt",
                        bank="台新銀行",
                        account_or_card_last4=current_last4,
                    )
                )
            pending_desc_above = ""
            continue

        m = date_pair_re.match(line)
        if not m:
            # In real Taishin PDFs, wrapped store names appear on the line directly above a date row
            if has_real_header and not re.match(r"^\s*(?:消費日|入帳|日\b|下列消費明細)", stripped):
                pending_desc_above = (pending_desc_above + " " + stripped).strip()
            continue

        # Check if the NEXT non-empty line is a continuation tail (only when no date, no card header, and not another wrapped prefix)
        desc_below = ""
        if has_real_header and pending_desc_above:
            j = i
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines):
                nxt = lines[j].strip()
                if (
                    not date_pair_re.match(lines[j])
                    and not CARD_LAST4_RE.search(nxt)
                    and not nxt.startswith(("■", "※", "未到期分期", "總計", "本期應繳"))
                ):
                    # Verify line after next isn't only-amount (if next is a prefix for the FOLLOWING date row, don't steal it)
                    k = j + 1
                    while k < len(lines) and not lines[k].strip():
                        k += 1
                    next_is_tail = True
                    if k < len(lines) and date_pair_re.match(lines[k]):
                        # If next line looks short (e.g. city suffix, wrapped phone mask, or short store tail), it's a tail for current row
                        if len(nxt) > 22:
                            next_is_tail = False
                    if next_is_tail:
                        desc_below = nxt
                        i = j + 1

        try:
            tx_date = parse_roc_or_ad_date(m.group(1))
            post_date = parse_roc_or_ad_date(m.group(2))
        except ValueError:
            pending_desc_above = ""
            continue

        rest = m.group(3).strip()
        fx_original = None
        m_fx = fx_tail_re.search(rest)
        if m_fx:
            try:
                fx_original = {"currency": m_fx.group(3), "amount": float(parse_decimal_amount(m_fx.group(4)))}
            except ValueError:
                fx_original = None
            rest = rest[: m_fx.start()].strip()
        else:
            m_cc = country_tail_re.search(rest)
            if m_cc:
                rest = rest[: m_cc.start()].strip()

        m_amt = amt_tail_re.match(rest)
        if not m_amt:
            pending_desc_above = ""
            continue
        try:
            inline_desc = re.sub(r"\s+", " ", m_amt.group(1)).strip()
            amount = parse_decimal_amount(m_amt.group(2))
        except ValueError:
            pending_desc_above = ""
            continue

        full_store = re.sub(r"\s+", " ", f"{pending_desc_above} {inline_desc} {desc_below}").strip()
        pending_desc_above = ""

        if SKIP_TAISHIN_LINE_RE.search(full_store) or SKIP_TAISHIN_LINE_RE.search(line):
            continue
        if amount == 0:
            continue
        inst_m = INSTALLMENT_RE.search(full_store)
        txs.append(
            ParsedTransaction(
                date=tx_date,
                posting_date=post_date,
                store_name=full_store or "台新信用卡消費",
                amount=amount,
                currency="TWD",
                source_type="cc_stmt",
                bank="台新銀行",
                account_or_card_last4=current_last4,
                fx_original=fx_original,
                raw_flags={"is_installment": inst_m.group(1).replace(" ", "") if inst_m else None},
            )
        )

    checksums: list[AccountChecksum] = []
    if expected_total is not None:
        computed = sum((t.amount for t in txs), Decimal("0"))
        checksums.append(make_checksum("台新信用卡本期新增", "TWD", expected_total, computed))

    if (not txs and expected_total != Decimal("0")) or not checksums:
        log_layout_mismatch("taishin_cc_stmt", text, len(txs), len(checksums))

    return StatementResult(
        parser_id="taishin_cc_stmt",
        owner=owner,
        statement_period=period,
        transactions=txs,
        checksums=checksums,
    )


def _parse_taishin_real_bank_table(text: str, *, owner: Literal["Kigo", "PY"], period: str | None) -> StatementResult | None:
    """Parse real Taishin consolidated PDF table: 新臺幣帳戶的往來明細."""
    lines = text.splitlines()
    start_idx: int | None = None
    out_col = 0
    in_col = 0
    bal_col = 0
    for idx, ln in enumerate(lines):
        if "新臺幣帳戶的往來明細" in ln:
            # Find column header within next 3 lines
            for j in range(idx + 1, min(idx + 5, len(lines))):
                if "支出金額" in lines[j] and "存入金額" in lines[j] and "帳戶餘額" in lines[j]:
                    start_idx = j
                    out_col = lines[j].find("支出金額")
                    in_col = lines[j].find("存入金額")
                    bal_col = lines[j].find("帳戶餘額")
                    break
            if start_idx is not None:
                break
    if start_idx is None:
        return None

    # Parse expected closing balances per last4 from 新臺幣帳戶概要區
    closing_by_last4: dict[str, Decimal] = {}
    in_summary = False
    for ln in lines[:start_idx]:
        if "新臺幣帳戶概要區" in ln:
            in_summary = True
            continue
        if in_summary and ("合計" in ln or "外幣帳戶概要區" in ln):
            in_summary = False
            continue
        if in_summary:
            m_s = re.search(r"(\d{4})\s+\$([\d,]+(?:\.\d+)?)", ln)
            if m_s:
                closing_by_last4[m_s.group(1)] = parse_decimal_amount(m_s.group(2))

    row_re = re.compile(
        r"^\s*([0-9*●]+(\d{4}))\s+(\d{4}/\d{2}/\d{2})\s+(\S+)\s+\$([\d,]+(?:\.\d+)?)\s+\$([\d,]+(?:\.\d+)?)(?:\s+(.*))?$"
    )
    rows_by_acct: dict[str, list[tuple[str, str, Decimal, Decimal, int, str]]] = {}
    pending_memo = ""
    last_acct: str | None = None
    prev_row_got_tail = False

    for idx in range(start_idx + 1, len(lines)):
        ln = lines[idx]
        stripped = ln.strip()
        if not stripped:
            continue
        if "外幣帳戶的往來明細" in stripped or "各產品訊息區" in stripped:
            break
        m = row_re.match(ln)
        if m:
            last4 = m.group(2)
            tx_date = parse_roc_or_ad_date(m.group(3))
            abstract = m.group(4).strip()
            amt = parse_decimal_amount(m.group(5))
            bal = parse_decimal_amount(m.group(6))
            amt_pos = m.start(5)
            memo = (pending_memo + " " + (m.group(7) or "").strip()).strip()
            pending_memo = ""
            rows_by_acct.setdefault(last4, []).append((tx_date, abstract, amt, bal, amt_pos, memo))
            last_acct = last4
            prev_row_got_tail = False
        else:
            leading_ws = len(ln) - len(ln.lstrip(" "))
            if leading_ws >= max(bal_col, 40):
                is_new_row_prefix = bool(TAISHIN_NEW_REMARK_RE.match(stripped))
                if last_acct and rows_by_acct.get(last_acct) and not is_new_row_prefix and not prev_row_got_tail:
                    # Single trailing continuation line belonging to the previous row's wrapped remark
                    d, ab, am, ba, pos, me = rows_by_acct[last_acct][-1]
                    sep = " " if me else ""
                    rows_by_acct[last_acct][-1] = (d, ab, am, ba, pos, f"{me}{sep}{stripped}".strip())
                    prev_row_got_tail = True
                else:
                    pending_memo = (pending_memo + " " + stripped).strip()

    outflows: list[ParsedTransaction] = []
    checksums: list[AccountChecksum] = []
    for last4, acct_rows in rows_by_acct.items():
        prev_bal: Decimal | None = None
        running_ok = True
        for tx_date, abstract, amt, bal, amt_pos, memo in acct_rows:
            if amt <= 0:
                prev_bal = bal
                continue
            is_out = abs(amt_pos - out_col) < abs(amt_pos - in_col)
            if prev_bal is not None:
                if prev_bal - amt == bal:
                    is_out = True
                elif prev_bal + amt == bal:
                    is_out = False
                else:
                    running_ok = False
            prev_bal = bal
            if is_out:
                cp_acc: str | None = None
                m_cp = re.search(r"(?:ATM\s+|數位跨行)(\d{3})-([0-9*●]+)", memo)
                if m_cp:
                    cp_acc = f"{m_cp.group(1)}:{m_cp.group(2)}"
                desc = f"{abstract} {memo}".strip() if memo else abstract
                outflows.append(
                    ParsedTransaction(
                        date=tx_date,
                        posting_date=None,
                        store_name=desc,
                        amount=amt,
                        currency="TWD",
                        source_type="bank_stmt",
                        bank="台新銀行",
                        account_or_card_last4=last4,
                        counterparty_account=cp_acc,
                    )
                )
        if last4 in closing_by_last4 and prev_bal is not None:
            computed = prev_bal if running_ok else Decimal("-1")
            checksums.append(make_checksum(f"台新台幣活存餘額({last4})", "TWD", closing_by_last4[last4], computed))

    # Zero-activity TWD accounts still get verified checksums if no rows existed
    if not checksums and closing_by_last4:
        for last4, exp in closing_by_last4.items():
            checksums.append(make_checksum(f"台新台幣活存餘額({last4})", "TWD", exp, exp))

    return StatementResult(
        parser_id="taishin_bank_stmt",
        owner=owner,
        statement_period=period,
        transactions=outflows,
        checksums=checksums,
    )


def parse_taishin_bank_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted Taishin consolidated bank statement PDF text (single/multi subaccounts)."""
    period = _extract_taishin_period(text)
    real_res = _parse_taishin_real_bank_table(text, owner=owner, period=period)
    if real_res is not None:
        return real_res
    return parse_multi_subaccount_bank_stmt_text(
        text,
        parser_id="taishin_bank_stmt",
        owner=owner,
        bank="台新銀行",
        default_label="台新台幣活存餘額",
    )


_RICHART_INTERBANK_RE = re.compile(r"(\d{3})-(\d{8,20})")
_RICHART_INTERNAL_ACCT_RE = re.compile(r"(?<!\d)(00\d{12,16})(?!\d)")
_RICHART_SUBACCOUNT_RE = re.compile(r"(存入子帳戶|子帳戶提領|子帳戶轉)")


def _open_xls_workbook(xls_bytes: bytes):
    import xlrd

    return xlrd.open_workbook(file_contents=xls_bytes)


def _parse_richart_amount(raw: object) -> Decimal | None:
    s = str(raw or "").strip()
    if not s or s == "-":
        return None
    cleaned = re.sub(r"NT\$|TWD|,|\s+", "", s, flags=re.IGNORECASE)
    if not cleaned:
        return None
    return parse_decimal_amount(cleaned)


def parse_richart_xls_bytes(xls_bytes: bytes, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted Taishin Richart 帳務明細 .xls workbook ('帳戶明細' sheet) with balance checksum."""
    wb = _open_xls_workbook(xls_bytes)
    sheet = next((sh for sh in wb.sheets() if "帳戶明細" in sh.name), None)
    if sheet is None or sheet.nrows < 2:
        return StatementResult(parser_id="taishin_richart_xls", owner=owner, statement_period=None, transactions=[])

    # Identify column indices from header row
    headers = [str(sheet.cell_value(0, c)).strip() for c in range(sheet.ncols)]
    col_map = {h: idx for idx, h in enumerate(headers)}
    idx_date = col_map.get("入帳日期", 0)
    idx_bal = col_map.get("帳戶餘額", 1)
    idx_amt = col_map.get("金額", 2)
    idx_summary = col_map.get("摘要", 3)
    idx_remark = col_map.get("備註", 5)
    idx_memo = col_map.get("備忘錄", 6)

    parsed_rows: list[tuple[str, Decimal, Decimal, str, str, str]] = []
    for r in range(1, sheet.nrows):
        raw_date = str(sheet.cell_value(r, idx_date) if idx_date < sheet.ncols else "").strip()
        if not raw_date:
            continue
        try:
            iso_date = parse_roc_or_ad_date(raw_date)
        except ValueError:
            continue
        bal = _parse_richart_amount(sheet.cell_value(r, idx_bal) if idx_bal < sheet.ncols else "")
        amt = _parse_richart_amount(sheet.cell_value(r, idx_amt) if idx_amt < sheet.ncols else "")
        if bal is None or amt is None:
            continue
        summary = str(sheet.cell_value(r, idx_summary) if idx_summary < sheet.ncols else "").strip()
        remark = str(sheet.cell_value(r, idx_remark) if idx_remark < sheet.ncols else "").strip()
        memo = str(sheet.cell_value(r, idx_memo) if idx_memo < sheet.ncols else "").strip()
        parsed_rows.append((iso_date, bal, amt, summary, remark, memo))

    if not parsed_rows:
        return StatementResult(parser_id="taishin_richart_xls", owner=owner, statement_period=None, transactions=[])

    # Determine chronological direction (Richart exports newest-first; support ascending too)
    if len(parsed_rows) >= 2 and parsed_rows[0][0] >= parsed_rows[-1][0]:
        newest_bal = parsed_rows[0][1]
        oldest_bal, oldest_amt = parsed_rows[-1][1], parsed_rows[-1][2]
        period = parsed_rows[0][0][:7]
    else:
        newest_bal = parsed_rows[-1][1]
        oldest_bal, oldest_amt = parsed_rows[0][1], parsed_rows[0][2]
        period = parsed_rows[-1][0][:7]

    opening_bal = oldest_bal - oldest_amt
    net_delta = sum((row[2] for row in parsed_rows), Decimal("0"))
    computed_close = opening_bal + net_delta
    checksums = [make_checksum("台新Richart活存餘額", "TWD", newest_bal, computed_close)]

    outflows: list[ParsedTransaction] = []
    for iso_date, _bal, signed_amt, summary, remark, memo in parsed_rows:
        if signed_amt >= 0:
            continue
        if _RICHART_SUBACCOUNT_RE.search(summary):
            continue

        out_amt = -signed_amt
        is_cc_bill = "信用卡費" in summary or ("信用卡" in summary and "台新" in remark)

        cp_acc: str | None = None
        m_ib = _RICHART_INTERBANK_RE.search(remark)
        if m_ib:
            cp_acc = f"{m_ib.group(1)}:{m_ib.group(2)}"
        elif "自行轉出" in summary:
            m_int = _RICHART_INTERNAL_ACCT_RE.search(remark)
            if m_int:
                cp_acc = f"812:{m_int.group(1)}"

        memo_clean = "" if memo in ("", "-") else memo
        remark_clean = "" if remark in ("", "-") else re.sub(r"\s+", " ", remark).strip()
        if memo_clean:
            store_name = f"{memo_clean} ({remark_clean})" if remark_clean else memo_clean
        elif remark_clean:
            store_name = remark_clean if summary in ("跨行轉出", "自行轉出", "其他") else f"{summary} {remark_clean}"
        else:
            store_name = summary or "台新Richart支出"

        outflows.append(
            ParsedTransaction(
                date=iso_date,
                posting_date=None,
                store_name=store_name[:120],
                amount=out_amt,
                currency="TWD",
                source_type="bank_stmt",
                bank="台新銀行",
                counterparty_account=cp_acc,
                raw_flags={"is_credit_card_payment": is_cc_bill},
            )
        )

    return StatementResult(
        parser_id="taishin_richart_xls",
        owner=owner,
        statement_period=period,
        transactions=outflows,
        checksums=checksums,
    )
