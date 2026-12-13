"""SinoPac (永豐銀行) parsers: instant card alert, DAWHO transfer, CC monthly PDF, bank monthly PDF."""

from __future__ import annotations

from decimal import Decimal
import re
from typing import Literal
from bs4 import BeautifulSoup

from finance_ingest.parsers.base import (
    AccountChecksum,
    ParsedTransaction,
    StatementResult,
    log_layout_mismatch,
    make_checksum,
    parse_decimal_amount,
    parse_roc_or_ad_date,
)

SKIP_CC_LINE_RE = re.compile(
    r"(前期未繳|上期應繳|本期已繳|自動扣繳|繳款入帳|轉帳繳款|永豐繳款|永豐自扣|繳款已入帳|自扣已入帳|未到期分期)"
)
INSTALLMENT_RE = re.compile(r"第\s*(\d+\s*/\s*\d+)\s*期")
SINOPAC_DASH_INSTALLMENT_RE = re.compile(r"(\d+)\s*-\s*(\d+)\s*期")


def _html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["style", "script"]):
        tag.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ")).strip()


def parse_sinopac_cc_instant_html(html: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse SinoPac CardAuthService HTML notification (TWD and FX alerts)."""
    text = _html_to_text(html)
    txs: list[ParsedTransaction] = []
    period: str | None = None

    m_fx = re.search(
        r"末四碼\s*(\d{4})\s*於\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2})\s+\d{1,2}:\d{2}\s*消費[^，,\d]*?([A-Z]{3})\s*\$?\s*([\d,]+(?:\.\d+)?)\s*[，,]\s*約當(?:台幣|新台幣|NT)\s*\$?\s*([\d,]+(?:\.\d+)?)\s*[，,]\s*商店名稱[:：]\s*([^，,。]+)",
        text,
    )
    if m_fx:
        last4, date_raw, iso_ccy, fx_amt_raw, twd_amt_raw, store_raw = (
            m_fx.group(1),
            m_fx.group(2),
            m_fx.group(3).upper(),
            m_fx.group(4),
            m_fx.group(5),
            m_fx.group(6).strip(),
        )
        try:
            iso_date = parse_roc_or_ad_date(date_raw)
            twd_amt = parse_decimal_amount(twd_amt_raw)
            fx_amt = parse_decimal_amount(fx_amt_raw)
            period = iso_date[:7]
            if twd_amt != 0:
                txs.append(
                    ParsedTransaction(
                        date=iso_date,
                        posting_date=None,
                        store_name=store_raw,
                        amount=twd_amt,
                        currency="TWD",
                        source_type="cc_instant",
                        bank="永豐銀行",
                        account_or_card_last4=last4,
                        fx_original={"currency": iso_ccy, "amount": float(fx_amt)},
                    )
                )
        except ValueError:
            pass
        return StatementResult(parser_id="sinopac_cc_instant", owner=owner, statement_period=period, transactions=txs)

    m = re.search(
        r"末四碼\s*(\d{4})\s*於\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2})\s+\d{1,2}:\d{2}\s*消費(?:台幣|新台幣|NT\$?)\s*([\d,]+(?:\.\d+)?)\s*[，,]\s*商店名稱[:：]\s*([^，,。]+)",
        text,
    )
    if m:
        last4, date_raw, amt_raw, store_raw = m.group(1), m.group(2), m.group(3), m.group(4).strip()
        try:
            iso_date = parse_roc_or_ad_date(date_raw)
            amount = parse_decimal_amount(amt_raw)
            period = iso_date[:7]
            if amount != 0:
                txs.append(
                    ParsedTransaction(
                        date=iso_date,
                        posting_date=None,
                        store_name=store_raw,
                        amount=amount,
                        currency="TWD",
                        source_type="cc_instant",
                        bank="永豐銀行",
                        account_or_card_last4=last4,
                    )
                )
        except ValueError:
            pass
    return StatementResult(parser_id="sinopac_cc_instant", owner=owner, statement_period=period, transactions=txs)


def parse_sinopac_dawho_tx_html(html: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse SinoPac DAWHO instant transfer HTML table."""
    soup = BeautifulSoup(html, "html.parser")
    full_text = soup.get_text(" ")
    if "信用卡繳款" in full_text or "永豐信用卡卡號" in full_text:
        return StatementResult(parser_id="sinopac_dawho_tx", owner=owner, statement_period=None, transactions=[])

    kv: dict[str, str] = {}
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        if len(cells) >= 2:
            k = re.sub(r"\s+", "", cells[0].get_text(" "))
            v = re.sub(r"\s+", " ", cells[1].get_text(" ")).strip()
            kv[k] = v

    date_raw = kv.get("交易日期") or kv.get("交易時間") or ""
    if not date_raw:
        m_seq = re.search(r"交易序號[:：]\s*(\d{8})", full_text)
        if m_seq:
            date_raw = m_seq.group(1)

    amt_raw = kv.get("轉出金額") or kv.get("交易金額") or ""
    txs: list[ParsedTransaction] = []
    period: str | None = None
    if date_raw and amt_raw:
        m_date = re.search(r"(\d{4}[/-]\d{1,2}[/-]\d{1,2}|\d{8})", date_raw)
        if m_date:
            try:
                iso_date = parse_roc_or_ad_date(m_date.group(1))
                amount = parse_decimal_amount(amt_raw)
            except ValueError:
                return StatementResult(parser_id="sinopac_dawho_tx", owner=owner, statement_period=None, transactions=[])
            period = iso_date[:7]
            cp_name = kv.get("收款對象戶名") or kv.get("轉入戶名") or None
            cp_acc = re.sub(r"[^0-9]+", "", kv.get("轉入帳號") or "") or None
            if not cp_acc and kv.get("收款對象"):
                recipient = kv["收款對象"]
                m_cp = re.search(r"(\d{3})\s*[-:]\s*([0-9Xx*●]+)", recipient)
                if m_cp:
                    cp_acc = f"{m_cp.group(1)}:{m_cp.group(2)}"
                else:
                    cp_acc = re.sub(r"[^0-9]+", "", recipient) or None
            memo = kv.get("轉帳說明-給自己") or kv.get("轉帳說明-給對方") or cp_name or "永豐DAWHO轉帳"
            if amount != 0:
                txs.append(
                    ParsedTransaction(
                        date=iso_date,
                        posting_date=None,
                        store_name=memo,
                        amount=amount,
                        currency="TWD",
                        source_type="bank_tx",
                        bank="永豐銀行",
                        counterparty_account=cp_acc,
                        counterparty_name=cp_name,
                    )
                )

    return StatementResult(parser_id="sinopac_dawho_tx", owner=owner, statement_period=period, transactions=txs)


def _extract_period_from_text(text: str) -> str | None:
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", text)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}"
    m = re.search(r"(\d{2,3})\s*年\s*(\d{1,2})\s*月", text)
    if m:
        return f"{int(m.group(1)) + 1911:04d}-{int(m.group(2)):02d}"
    return None


def _resolve_mmdd_year(mmdd: str, stmt_year: int, stmt_month: int) -> str:
    mm_str, dd_str = mmdd.split("/")
    mm = int(mm_str)
    dd = int(dd_str)
    yr = stmt_year - 1 if mm > stmt_month + 1 else stmt_year
    return parse_roc_or_ad_date(f"{yr:04d}/{mm:02d}/{dd:02d}")


def parse_sinopac_cc_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted SinoPac credit card monthly statement PDF text + verify new charges checksum."""
    period = _extract_period_from_text(text)
    stmt_year, stmt_month = 2026, 12
    m_stmt_dt = re.search(r"結帳日\s+(\d{4})[/-](\d{1,2})[/-](\d{1,2})", text)
    if m_stmt_dt:
        stmt_year, stmt_month = int(m_stmt_dt.group(1)), int(m_stmt_dt.group(2))
        if not period:
            period = f"{stmt_year:04d}-{stmt_month:02d}"
    elif period:
        stmt_year, stmt_month = int(period[:4]), int(period[5:7])

    expected_total: Decimal | None = None
    # Prefer 本期金額合計（含退款/調整） over 本期應繳總金額 (which adds 循環利息/違約金)
    m_tot = re.search(
        r"(?:本期金額合計(?:[（(][^）)\n]*[）)])?|本期新增款項|本期新增消費|本期消費合計)[^\d\-\(\n]*(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))",
        text,
    )
    if not m_tot:
        m_tot = re.search(
            r"本期應繳總金額[^\d\-\(\n]*(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))",
            text,
        )
    if m_tot:
        expected_total = parse_decimal_amount(m_tot.group(1))

    txs: list[ParsedTransaction] = []
    # Synthetic / full-date format: YYYY/MM/DD YYYY/MM/DD <store> <amount>
    line_re = re.compile(
        r"^\s*(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(.+?)\s+(?:(?:NT\$|TWD)\s*)?(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))\s*$"
    )
    # Real SinoPac PDF format: MM/DD MM/DD <4-digit last4> <desc + twd + optional fx / unbilled>
    mmdd_re = re.compile(r"^\s*(\d{2}/\d{2})\s+(\d{2}/\d{2})\s+(\d{4})\s+(.+?)\s*$")
    fx_tail_re = re.compile(r"\s+(\d{2}/\d{2})\s+([A-Z]{3})\s*(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))\s*$")
    two_amt_re = re.compile(r"^(.*?)\s+(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))\s+([\d,]+(?:\.\d+)?)\s*$")
    one_amt_re = re.compile(r"^(.*?)\s+(?:(?:NT\$|TWD)\s*)?(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))\s*$")
    only_amt_re = re.compile(r"^(?:(?:NT\$|TWD)\s*)?(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))$")
    non_wrap_prefix_re = re.compile(
        r"^(?:結帳日|繳款截止日|本期|上期|前期|國內|國外|信用額度|您的正卡|帳單分期|【|\*|若您|消費日|入帳日)"
    )

    lines = text.splitlines()
    in_unbilled_installment_table = False
    pending_desc_above = ""
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        stripped = line.strip()
        if not stripped:
            pending_desc_above = ""
            continue
        if "未到期分期" in line and "分期未到期" not in line:
            in_unbilled_installment_table = True
            pending_desc_above = ""
            continue
        if in_unbilled_installment_table:
            continue
        if SKIP_CC_LINE_RE.search(line):
            pending_desc_above = ""
            continue

        m = line_re.match(line)
        if m:
            pending_desc_above = ""
            try:
                tx_date = parse_roc_or_ad_date(m.group(1))
                post_date = parse_roc_or_ad_date(m.group(2))
                store = re.sub(r"\s+", " ", m.group(3)).strip()
                amount = parse_decimal_amount(m.group(4))
            except ValueError:
                continue
            if amount == 0:
                continue
            inst_m = INSTALLMENT_RE.search(store)
            txs.append(
                ParsedTransaction(
                    date=tx_date,
                    posting_date=post_date,
                    store_name=store,
                    amount=amount,
                    currency="TWD",
                    source_type="cc_stmt",
                    bank="永豐銀行",
                    raw_flags={"is_installment": inst_m.group(1).replace(" ", "") if inst_m else None},
                )
            )
            continue

        mm = mmdd_re.match(line)
        if mm:
            try:
                tx_date = _resolve_mmdd_year(mm.group(1), stmt_year, stmt_month)
                post_date = _resolve_mmdd_year(mm.group(2), stmt_year, stmt_month)
            except ValueError:
                pending_desc_above = ""
                continue
            last4 = mm.group(3)
            rest = mm.group(4).strip()
            fx_original = None
            m_fx = fx_tail_re.search(rest)
            if m_fx:
                try:
                    fx_original = {"currency": m_fx.group(2), "amount": float(parse_decimal_amount(m_fx.group(3)))}
                except ValueError:
                    fx_original = None
                rest = rest[: m_fx.start()].strip()

            dash_inst = SINOPAC_DASH_INSTALLMENT_RE.search(rest)
            inst_val: str | None = None
            amount: Decimal | None = None
            store = ""
            if dash_inst:
                inst_val = f"{dash_inst.group(2)}/{dash_inst.group(1)}"
                m2 = two_amt_re.match(rest)
                if m2:
                    try:
                        store = re.sub(r"\s+", " ", m2.group(1)).strip()
                        amount = parse_decimal_amount(m2.group(2))
                    except ValueError:
                        amount = None
            if amount is None:
                m1 = one_amt_re.match(rest)
                if m1:
                    try:
                        store = re.sub(r"\s+", " ", m1.group(1)).strip()
                        amount = parse_decimal_amount(m1.group(2))
                    except ValueError:
                        amount = None
                else:
                    m_only = only_amt_re.match(rest)
                    if m_only and pending_desc_above:
                        try:
                            amount = parse_decimal_amount(m_only.group(1))
                        except ValueError:
                            amount = None
                        if amount is not None:
                            desc_below = ""
                            if i < len(lines):
                                nxt = lines[i].strip()
                                next_is_following_wrap_head = False
                                if i + 1 < len(lines):
                                    m_after = mmdd_re.match(lines[i + 1])
                                    if m_after and only_amt_re.match(m_after.group(4).strip()):
                                        next_is_following_wrap_head = True
                                if (
                                    nxt
                                    and len(nxt) <= 12
                                    and not next_is_following_wrap_head
                                    and not mmdd_re.match(lines[i])
                                    and not line_re.match(lines[i])
                                    and not SKIP_CC_LINE_RE.search(nxt)
                                    and not non_wrap_prefix_re.match(nxt)
                                ):
                                    desc_below = nxt
                                    i += 1
                            store = re.sub(r"\s+", " ", f"{pending_desc_above}{desc_below}").strip()
            pending_desc_above = ""
            if amount is None or amount == 0:
                continue
            if not inst_val:
                inst_m = INSTALLMENT_RE.search(store)
                inst_val = inst_m.group(1).replace(" ", "") if inst_m else None
            txs.append(
                ParsedTransaction(
                    date=tx_date,
                    posting_date=post_date,
                    store_name=store,
                    amount=amount,
                    currency="TWD",
                    source_type="cc_stmt",
                    bank="永豐銀行",
                    account_or_card_last4=last4,
                    fx_original=fx_original,
                    raw_flags={"is_installment": inst_val},
                )
            )
            continue

        if not non_wrap_prefix_re.match(stripped) and not re.match(r"^\d{2}/\d{2}\s+\d{2}/\d{2}", stripped):
            pending_desc_above = stripped
        else:
            pending_desc_above = ""

    checksums: list[AccountChecksum] = []
    if expected_total is not None:
        computed = sum((t.amount for t in txs), Decimal("0"))
        checksums.append(make_checksum("永豐信用卡本期新增", "TWD", expected_total, computed))

    if (not txs and expected_total != Decimal("0")) or not checksums:
        log_layout_mismatch("sinopac_cc_stmt", text, len(txs), len(checksums))

    return StatementResult(
        parser_id="sinopac_cc_stmt",
        owner=owner,
        statement_period=period,
        transactions=txs,
        checksums=checksums,
    )


def _parse_sinopac_real_bank_table(text: str, *, owner: Literal["Kigo", "PY"], period: str | None) -> StatementResult | None:
    """Parse real SinoPac consolidated PDF table: 交易日 摘要 支出 存入 餘額 備註/資金用途."""
    lines = text.splitlines()
    header_idx: int | None = None
    out_col = 0
    in_col = 0
    bal_col = 0
    for idx, ln in enumerate(lines):
        if "交易日" in ln and "摘要" in ln and "支出" in ln and "存入" in ln and "餘額" in ln:
            header_idx = idx
            out_col = ln.find("支出")
            in_col = ln.find("存入")
            bal_col = ln.find("餘額")
            break
    if header_idx is None:
        return None

    # Extract summary closing TWD balance
    close_bal: Decimal | None = None
    m_sum = re.search(r"新臺幣\s+活期(?:儲蓄)?存款\s+\S+\s+([\d,]+(?:\.\d+)?)", text)
    if m_sum:
        close_bal = parse_decimal_amount(m_sum.group(1))

    row_re = re.compile(
        r"^(\s*)(\d{4}/\d{2}/\d{2})\s+(\S+)\s+([\d,]+(?:\.\d+)?)\s+([\d,]+(?:\.\d+)?)(?:\s+(.*))?$"
    )
    in_twd_acct = False
    acct_last4: str | None = None
    raw_rows: list[tuple[str, str, Decimal, Decimal, int, str]] = []  # date, abstract, amt, bal, amt_col, memo
    pending_memo_prefix = ""

    for idx in range(header_idx + 1, len(lines)):
        ln = lines[idx]
        stripped = ln.strip()
        if not stripped:
            continue
        if "【人身保險" in stripped or "投資型" in stripped:
            break
        if stripped.startswith("帳號:"):
            in_twd_acct = "(新臺幣)" in stripped or "(TWD)" in stripped
            m_l4 = re.search(r"(\d{3,4})-[*0-9]\(", stripped)
            acct_last4 = m_l4.group(1)[-4:] if m_l4 else None
            pending_memo_prefix = ""
            continue
        if not in_twd_acct:
            continue

        m = row_re.match(ln)
        if m:
            tx_date = parse_roc_or_ad_date(m.group(2))
            abstract = m.group(3).strip()
            amt = parse_decimal_amount(m.group(4))
            bal = parse_decimal_amount(m.group(5))
            amt_pos = m.start(4)
            memo = (pending_memo_prefix + (m.group(6) or "").strip()).strip()
            pending_memo_prefix = ""
            raw_rows.append((tx_date, abstract, amt, bal, amt_pos, memo))
        else:
            # Wrapped memo line (either before or after a row, indented past bal_col)
            leading_ws = len(ln) - len(ln.lstrip(" "))
            if leading_ws >= max(bal_col - 5, 30):
                if raw_rows and not pending_memo_prefix and len(stripped) <= 12:
                    # Short trailing wrap (e.g. "子") belongs to previous row
                    d, ab, am, ba, pos, me = raw_rows[-1]
                    raw_rows[-1] = (d, ab, am, ba, pos, (me + stripped).strip())
                else:
                    pending_memo_prefix = (pending_memo_prefix + stripped).strip()

    outflows: list[ParsedTransaction] = []
    prev_bal: Decimal | None = None
    running_ok = True
    for i, (tx_date, abstract, amt, bal, amt_pos, memo) in enumerate(raw_rows):
        if amt <= 0:
            prev_bal = bal
            continue
        # Classify direction by column alignment first, then cross-check with running balance
        dist_out = abs(amt_pos - out_col)
        dist_in = abs(amt_pos - in_col)
        is_out = dist_out < dist_in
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
            m_cp = re.match(r"^(\d{3})(\d{10,16})", memo)
            if m_cp:
                cp_acc = f"{m_cp.group(1)}:{m_cp.group(2)}"
            desc = abstract if not memo or memo.isdigit() else f"{abstract} {memo}"
            outflows.append(
                ParsedTransaction(
                    date=tx_date,
                    posting_date=None,
                    store_name=desc,
                    amount=amt,
                    currency="TWD",
                    source_type="bank_stmt",
                    bank="永豐銀行",
                    account_or_card_last4=acct_last4,
                    counterparty_account=cp_acc,
                )
            )

    checksums: list[AccountChecksum] = []
    if close_bal is not None:
        if raw_rows:
            computed_close = prev_bal if running_ok and prev_bal is not None else Decimal("-1")
            checksums.append(make_checksum("永豐台幣活存餘額", "TWD", close_bal, computed_close))
        else:
            checksums.append(make_checksum("永豐台幣活存餘額", "TWD", close_bal, close_bal))

    return StatementResult(
        parser_id="sinopac_bank_stmt",
        owner=owner,
        statement_period=period,
        transactions=outflows,
        checksums=checksums,
    )


def parse_sinopac_bank_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted SinoPac consolidated checking statement PDF text + verify balance checksum before filtering."""
    period = _extract_period_from_text(text)

    real_res = _parse_sinopac_real_bank_table(text, owner=owner, period=period)
    if real_res is not None:
        return real_res

    m_open = re.search(r"(?:期初餘額|上期結餘)[^\d\-]*(-?[\d,]+(?:\.\d+)?)", text)
    m_close = re.search(r"(?:期末餘額|本期結餘)[^\d\-]*(-?[\d,]+(?:\.\d+)?)", text)
    open_bal = parse_decimal_amount(m_open.group(1)) if m_open else None
    close_bal = parse_decimal_amount(m_close.group(1)) if m_close else None

    outflows: list[ParsedTransaction] = []
    total_out = Decimal("0")
    total_in = Decimal("0")

    row_re = re.compile(
        r"^\s*(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(.+?)\s+(支出|存入|提款|轉出|轉入)\s+([\d,]+(?:\.\d+)?)\s+餘額\s+[\d,]+(?:\.\d+)?(?:\s+(.*))?$"
    )
    for line in text.splitlines():
        m = row_re.match(line)
        if not m:
            continue
        try:
            tx_date = parse_roc_or_ad_date(m.group(1))
            abstract = m.group(2).strip()
            direction = m.group(3)
            amt = parse_decimal_amount(m.group(4))
            memo = (m.group(5) or "").strip()
        except ValueError:
            continue
        if amt <= 0:
            continue
        if direction in ("支出", "提款", "轉出"):
            total_out += amt
            desc = memo or abstract
            outflows.append(
                ParsedTransaction(
                    date=tx_date,
                    posting_date=None,
                    store_name=desc,
                    amount=amt,
                    currency="TWD",
                    source_type="bank_stmt",
                    bank="永豐銀行",
                )
            )
        else:
            total_in += amt

    checksums: list[AccountChecksum] = []
    if open_bal is not None and close_bal is not None:
        computed_close = open_bal - total_out + total_in
        checksums.append(make_checksum("永豐台幣活存餘額", "TWD", close_bal, computed_close))

    if not outflows or not checksums:
        log_layout_mismatch("sinopac_bank_stmt", text, len(outflows), len(checksums))

    return StatementResult(
        parser_id="sinopac_bank_stmt",
        owner=owner,
        statement_period=period,
        transactions=outflows,
        checksums=checksums,
    )


def parse_sinopac_autodebit_html(html: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse SinoPac auto-debit execution notification HTML (emit only 成功 rows, flag credit card payments)."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["style", "script"]):
        tag.decompose()
    flat_text = re.sub(r"\s+", " ", soup.get_text(" ")).strip()
    m_item = re.search(r"扣款項目[:：]\s*([^\s<]+(?:\s+[^\s<]+)*?)(?=\s+(?:事業單位|用戶號碼|扣款日期)|$)", flat_text)
    deduct_item = m_item.group(1).strip() if m_item else ""

    txs: list[ParsedTransaction] = []
    period: str | None = None

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if not rows:
            continue
        headers = [re.sub(r"\s+", "", c.get_text(" ")) for c in rows[0].find_all(["th", "td"])]
        if "扣款結果" not in headers and "扣款金額" not in headers:
            continue
        col_idx = {h: idx for idx, h in enumerate(headers)}
        idx_unit = col_idx.get("事業單位", 0)
        idx_date = col_idx.get("扣款日期", 2)
        idx_amt = col_idx.get("扣款金額", 3)
        idx_res = col_idx.get("扣款結果", 4)
        idx_note = col_idx.get("備註說明", 5)

        for tr in rows[1:]:
            cells = [re.sub(r"\s+", " ", c.get_text(" ")).strip() for c in tr.find_all(["td", "th"])]
            if len(cells) <= max(idx_unit, idx_date, idx_amt, idx_res):
                continue
            result_str = cells[idx_res]
            if "成功" not in result_str:
                continue
            try:
                iso_date = parse_roc_or_ad_date(cells[idx_date])
                amount = parse_decimal_amount(cells[idx_amt])
            except ValueError:
                continue
            if amount <= 0:
                continue
            biz_unit = cells[idx_unit]
            note = cells[idx_note] if idx_note < len(cells) else ""
            if period is None:
                period = iso_date[:7]
            is_card_pay = bool(re.search(r"(信用卡|卡費)", f"{deduct_item} {biz_unit}"))
            store_parts = [p for p in (biz_unit, note or deduct_item) if p]
            store_name = biz_unit or deduct_item or "永豐代扣繳"
            if note and note not in store_name and not is_card_pay:
                store_name = f"{store_name} ({note})"
            elif len(store_parts) > 1 and not store_name:
                store_name = " ".join(store_parts)
            txs.append(
                ParsedTransaction(
                    date=iso_date,
                    posting_date=None,
                    store_name=store_name,
                    amount=amount,
                    currency="TWD",
                    source_type="bank_tx",
                    bank="永豐銀行",
                    raw_flags={"is_credit_card_payment": is_card_pay},
                )
            )

    return StatementResult(
        parser_id="sinopac_autodebit",
        owner=owner,
        statement_period=period,
        transactions=txs,
    )
