"""HSBC Taiwan (滙豐銀行) parsers: instant card alert HTML + multi-subaccount monthly PDF statement."""

from __future__ import annotations

from decimal import Decimal
import logging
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

logger = logging.getLogger("finance_ingest.parsers")

SKIP_HSBC_LINE_RE = re.compile(r"(前期未繳|上期應繳|本期已繳|自動扣繳|繳款入帳|轉帳繳款|未到期分期)")


def _html_to_text(html: str) -> str:
    # Preserve literal <TWD> / <NT$> / <泰銖 THB> pseudo-tags after 刷卡金額 or 消費 before html.parser sees them
    safe_html = re.sub(
        r"(刷卡金額|(?:網路)?消費)\s*<([^<>]{1,24})>",
        lambda m: f"{m.group(1)}&lt;{m.group(2)}&gt;",
        html or "",
    )
    soup = BeautifulSoup(safe_html, "html.parser")
    for tag in soup(["style", "script"]):
        tag.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ")).strip()


def parse_hsbc_cc_instant_html(html: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse HSBC instant credit card notification HTML (Format A installment & Format B instant/large/online)."""
    text = _html_to_text(html)
    m_last4 = re.search(r"末四碼\s*(\d{4})", text)
    last4 = m_last4.group(1) if m_last4 else None

    m_date = re.search(r"於\s*(\d{4}[/-]\d{1,2}[/-]\d{1,2})", text)

    # Format B:
    #   - 刷卡金額<新臺幣 TWD>3,450元 / 刷卡金額<NT$>280元 / 刷卡金額<泰銖 THB>1,500元
    #   - 有一筆KKday網路消費<新臺幣 TWD>5,588元(...)
    m_fmt_b_amt = re.search(
        r"(?:刷卡金額|(?:網路)?消費)\s*<\s*([^<>]+?)\s*>\s*([\d,]+(?:\.\d+)?)\s*元?",
        text,
    )
    hsbc_alert_kind = "realtime_auth"
    if m_fmt_b_amt:
        ccy_tag = m_fmt_b_amt.group(1).strip()
        is_twd = bool(re.search(r"(?:TWD|NT\$|新台幣|新臺幣)", ccy_tag, re.IGNORECASE))
        if not is_twd:
            m_iso = re.search(r"\b([A-Z]{3})\b", ccy_tag)
            ccy_code = m_iso.group(1) if m_iso else "NON_TWD"
            logger.warning("hsbc_cc_instant non-TWD unconverted alert skipped (currency=%s)", ccy_code)
            return StatementResult(parser_id="hsbc_cc_instant", owner=owner, statement_period=None, transactions=[])
        amt_raw = m_fmt_b_amt.group(2)
    else:
        m_amt = re.search(
            r"(?:本次新增消費金額|消費金額|刷卡金額)\s*(?:NT\$|TWD|新台幣|新臺幣)?\s*([\d,]+(?:\.\d+)?)\s*元?",
            text,
        )
        amt_raw = m_amt.group(1) if m_amt else None
        if "分期" in text or "本次新增消費金額" in text:
            hsbc_alert_kind = "installment_offer"

    # Format B (`有一筆<STORE>(?:網路)?消費`) first so trailing `實際商店名稱請以...` does not hijack Format A
    m_store = re.search(
        r"有一筆\s*(.+?)\s*(?:網路)?消費(?:\s*[，,<]|(?=\s*刷卡金額))",
        text,
    )
    if not m_store:
        m_store = re.search(
            r"(?:消費商店名稱|特約商店|(?<!實際)商店名稱)\s*[:：]?\s*(.+?)(?:\s+(?:最高可申辦|分期|卡號|授權|此為系統)|[。，]|$)",
            text,
        )

    txs: list[ParsedTransaction] = []
    period: str | None = None
    if m_date and amt_raw:
        try:
            iso_date = parse_roc_or_ad_date(m_date.group(1))
            amount = parse_decimal_amount(amt_raw)
            store = m_store.group(1).strip() if m_store else "滙豐刷卡消費"
            period = iso_date[:7]
            if amount != 0:
                txs.append(
                    ParsedTransaction(
                        date=iso_date,
                        posting_date=None,
                        store_name=store,
                        amount=amount,
                        currency="TWD",
                        source_type="cc_instant",
                        bank="滙豐銀行",
                        account_or_card_last4=last4,
                        raw_flags={"hsbc_alert_kind": hsbc_alert_kind},
                    )
                )
        except ValueError:
            pass
    return StatementResult(parser_id="hsbc_cc_instant", owner=owner, statement_period=period, transactions=txs)


def _parse_ddmmyyyy(raw: str) -> str:
    dd, mm, yyyy = raw.split("/")
    return parse_roc_or_ad_date(f"{yyyy}/{mm}/{dd}")


def _parse_hsbc_real_banking_stmt(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult | None:
    """Parse real HSBC Taiwan 運籌理財對帳單 (DD/MM/YYYY, 新臺幣活期存款, 承前結餘/結餘/交易總額)."""
    if "新臺幣活期存款" not in text or "承前結餘" not in text:
        return None

    m_stmt_dt = re.search(r"對帳單日期\s+(\d{2})/(\d{2})/(\d{4})", text)
    period = f"{m_stmt_dt.group(3)}-{m_stmt_dt.group(2)}" if m_stmt_dt else None

    lines = text.splitlines()
    in_twd_section = False
    open_bal: Decimal | None = None
    close_bal: Decimal | None = None
    in_col = 0
    out_col = 0
    acct_last4: str | None = None

    cur_date: str | None = None
    cur_desc_parts: list[str] = []
    prev_bal: Decimal | None = None
    total_in = Decimal("0")
    total_out = Decimal("0")
    outflows: list[ParsedTransaction] = []

    date_start_re = re.compile(r"^\s*(\d{2}/\d{2}/\d{4})\s+(.*)$")
    amt_bal_re = re.compile(r"^(.*?)\s+([\d,]+(?:\.\d+)?)\s+([\d,]+(?:\.\d+)?)\s*$")

    for ln in lines:
        stripped = ln.strip()
        if not stripped:
            continue
        if "新臺幣活期存款" in stripped:
            in_twd_section = True
            m_a = re.search(r"(\d{3,4})\s*$", stripped)
            acct_last4 = m_a.group(1) if m_a else None
            continue
        if not in_twd_section:
            continue
        if stripped == ".F" or "外幣綜合存款" in stripped:
            break
        if "日期" in stripped and "存入" in stripped and "支出" in stripped and "結餘" in stripped:
            in_col = ln.find("存入")
            out_col = ln.find("支出")
            continue
        if "承前結餘" in stripped:
            m_ob = re.search(r"承前結餘\s+(-?[\d,]+(?:\.\d+)?)", stripped)
            if m_ob:
                open_bal = parse_decimal_amount(m_ob.group(1))
                prev_bal = open_bal
            continue
        if stripped.startswith("結餘"):
            m_cb = re.search(r"結餘\s+(-?[\d,]+(?:\.\d+)?)", stripped)
            if m_cb:
                close_bal = parse_decimal_amount(m_cb.group(1))
            continue
        if stripped.startswith(("交易總額", "交易次數", "新臺幣")):
            continue

        m_dt = date_start_re.match(ln)
        if m_dt:
            cur_date = _parse_ddmmyyyy(m_dt.group(1))
            cur_desc_parts = [m_dt.group(2).strip()]
            # Check if amount + balance are on this same line
            m_ab = amt_bal_re.match(ln)
            if not m_ab:
                continue
            amt = parse_decimal_amount(m_ab.group(2))
            bal = parse_decimal_amount(m_ab.group(3))
            amt_pos = m_ab.start(2)
        else:
            if not cur_date:
                continue
            m_ab = amt_bal_re.match(ln)
            if not m_ab:
                cur_desc_parts.append(stripped)
                continue
            prefix_txt = m_ab.group(1).strip()
            if prefix_txt:
                cur_desc_parts.append(prefix_txt)
            amt = parse_decimal_amount(m_ab.group(2))
            bal = parse_decimal_amount(m_ab.group(3))
            amt_pos = m_ab.start(2)

        # Finalize transaction block
        is_out = abs(amt_pos - out_col) < abs(amt_pos - in_col)
        if prev_bal is not None:
            if prev_bal - amt == bal:
                is_out = True
            elif prev_bal + amt == bal:
                is_out = False
        prev_bal = bal

        full_desc = " ".join(p for p in cur_desc_parts if p and not p.startswith("REF "))
        if is_out:
            total_out += amt
            is_ccp = "/CCP/" in full_desc
            cp_acc: str | None = None
            m_fm = re.search(r"(?:FM|TO)\s+(\d{3})\s+([0-9*●]+)", full_desc)
            if m_fm:
                cp_acc = f"{m_fm.group(1)}:{m_fm.group(2)}"
            outflows.append(
                ParsedTransaction(
                    date=cur_date,
                    posting_date=None,
                    store_name=full_desc or "滙豐活存支出",
                    amount=amt,
                    currency="TWD",
                    source_type="bank_stmt",
                    bank="滙豐銀行",
                    account_or_card_last4=acct_last4,
                    counterparty_account=cp_acc,
                    raw_flags={"is_credit_card_payment": is_ccp},
                )
            )
        else:
            total_in += amt

        cur_date = None
        cur_desc_parts = []

    checksums: list[AccountChecksum] = []
    if open_bal is not None and close_bal is not None:
        computed_close = open_bal - total_out + total_in
        checksums.append(make_checksum("滙豐台幣活存餘額", "TWD", close_bal, computed_close))

    return StatementResult(
        parser_id="hsbc_stmt",
        owner=owner,
        statement_period=period,
        transactions=outflows,
        checksums=checksums,
    )


def parse_hsbc_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted HSBC monthly statement PDF text (supports BOTH CC and checking subaccounts)."""
    real_res = _parse_hsbc_real_banking_stmt(text, owner=owner)
    if real_res is not None:
        return real_res

    m_period = re.search(r"(\d{4})[/-](\d{1,2})", text)
    period = f"{int(m_period.group(1)):04d}-{int(m_period.group(2)):02d}" if m_period else None

    expected_cc: Decimal | None = None
    m_tot = re.search(
        r"(?:本期新增消費總額|本期新增款項|Total New Charges)[^\d\-\(\n]*(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))",
        text,
        re.IGNORECASE,
    )
    if m_tot:
        expected_cc = parse_decimal_amount(m_tot.group(1))

    m_open = re.search(r"(?:期初餘額|上期結餘)[^\d\-]*(-?[\d,]+(?:\.\d+)?)", text)
    m_close = re.search(r"(?:期末餘額|本期結餘)[^\d\-]*(-?[\d,]+(?:\.\d+)?)", text)
    open_bal = parse_decimal_amount(m_open.group(1)) if m_open else None
    close_bal = parse_decimal_amount(m_close.group(1)) if m_close else None

    cc_txs: list[ParsedTransaction] = []
    bank_outflows: list[ParsedTransaction] = []
    total_bank_out = Decimal("0")
    total_bank_in = Decimal("0")

    cc_line_re = re.compile(
        r"^\s*(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(.+?)\s+(?:(?:NT\$|TWD)\s*)?(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))\s*$"
    )
    bank_line_re = re.compile(
        r"^\s*(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(.+?)\s+(支出|存入|提款|轉出|轉入)\s+([\d,]+(?:\.\d+)?)\s+餘額\s+[\d,]+(?:\.\d+)?(?:\s+(.*))?$"
    )

    for line in text.splitlines():
        mb = bank_line_re.match(line)
        if mb:
            try:
                tx_date = parse_roc_or_ad_date(mb.group(1))
                abstract = mb.group(2).strip()
                direction = mb.group(3)
                amt = parse_decimal_amount(mb.group(4))
                memo = (mb.group(5) or "").strip()
            except ValueError:
                continue
            if amt > 0:
                if direction in ("支出", "提款", "轉出"):
                    total_bank_out += amt
                    bank_outflows.append(
                        ParsedTransaction(
                            date=tx_date,
                            posting_date=None,
                            store_name=memo or abstract,
                            amount=amt,
                            currency="TWD",
                            source_type="bank_stmt",
                            bank="滙豐銀行",
                        )
                    )
                else:
                    total_bank_in += amt
            continue

        if SKIP_HSBC_LINE_RE.search(line):
            continue

        mc = cc_line_re.match(line)
        if mc:
            try:
                tx_date = parse_roc_or_ad_date(mc.group(1))
                post_date = parse_roc_or_ad_date(mc.group(2))
                store = re.sub(r"\s+", " ", mc.group(3)).strip()
                amount = parse_decimal_amount(mc.group(4))
            except ValueError:
                continue
            if amount != 0:
                cc_txs.append(
                    ParsedTransaction(
                        date=tx_date,
                        posting_date=post_date,
                        store_name=store,
                        amount=amount,
                        currency="TWD",
                        source_type="cc_stmt",
                        bank="滙豐銀行",
                    )
                )

    checksums: list[AccountChecksum] = []
    if expected_cc is not None:
        computed_cc = sum((t.amount for t in cc_txs), Decimal("0"))
        checksums.append(make_checksum("滙豐信用卡本期新增", "TWD", expected_cc, computed_cc))
    if open_bal is not None and close_bal is not None:
        computed_close = open_bal - total_bank_out + total_bank_in
        checksums.append(make_checksum("滙豐台幣活存餘額", "TWD", close_bal, computed_close))

    all_txs = [*cc_txs, *bank_outflows]
    if not all_txs or not checksums:
        log_layout_mismatch("hsbc_stmt", text, len(all_txs), len(checksums))

    return StatementResult(
        parser_id="hsbc_stmt",
        owner=owner,
        statement_period=period,
        transactions=all_txs,
        checksums=checksums,
    )
