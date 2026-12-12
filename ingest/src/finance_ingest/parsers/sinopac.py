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
    r"(前期未繳|上期應繳|本期已繳|自動扣繳|繳款入帳|轉帳繳款|未到期分期|分期未到期)"
)
INSTALLMENT_RE = re.compile(r"第\s*(\d+\s*/\s*\d+)\s*期")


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


def parse_sinopac_cc_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted SinoPac credit card monthly statement PDF text + verify new charges checksum."""
    period = _extract_period_from_text(text)
    expected_total: Decimal | None = None
    m_tot = re.search(
        r"(?:本期新增款項|本期新增消費|本期消費合計|本期應繳總金額)[^\d\-\(\n]*(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))",
        text,
    )
    if m_tot:
        expected_total = parse_decimal_amount(m_tot.group(1))

    txs: list[ParsedTransaction] = []
    line_re = re.compile(
        r"^\s*(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(.+?)\s+(?:(?:NT\$|TWD)\s*)?(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))\s*$"
    )

    in_unbilled_installment_table = False
    for line in text.splitlines():
        if "未到期分期" in line:
            in_unbilled_installment_table = True
            continue
        if in_unbilled_installment_table:
            continue
        if SKIP_CC_LINE_RE.search(line):
            continue
        m = line_re.match(line)
        if not m:
            continue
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

    checksums: list[AccountChecksum] = []
    if expected_total is not None:
        computed = sum((t.amount for t in txs), Decimal("0"))
        checksums.append(make_checksum("永豐信用卡本期新增", "TWD", expected_total, computed))

    if not txs or not checksums:
        log_layout_mismatch("sinopac_cc_stmt", text, len(txs), len(checksums))

    return StatementResult(
        parser_id="sinopac_cc_stmt",
        owner=owner,
        statement_period=period,
        transactions=txs,
        checksums=checksums,
    )


def parse_sinopac_bank_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted SinoPac consolidated checking statement PDF text + verify balance checksum before filtering."""
    period = _extract_period_from_text(text)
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
