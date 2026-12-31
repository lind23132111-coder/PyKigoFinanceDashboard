"""HSBC Taiwan (滙豐銀行) parsers: instant card alert HTML + multi-subaccount monthly PDF statement."""

from __future__ import annotations

from decimal import Decimal
import io
import logging
import re
from typing import Any, Callable, Literal
from bs4 import BeautifulSoup
import pdfplumber
from pypdf import PdfReader

from finance_ingest.keychain import InvalidPdfPasswordError
from finance_ingest.parsers.base import (
    AccountChecksum,
    DEFAULT_INSTALLMENT_RE,
    ParsedTransaction,
    StatementResult,
    extract_statement_period,
    log_layout_mismatch,
    make_checksum,
    parse_decimal_amount,
    parse_roc_or_ad_date,
)
from finance_ingest.parsers.hsbc_ocr import OcrTextBox, run_macos_vision_ocr_in_memory

logger = logging.getLogger("finance_ingest.parsers")

SKIP_HSBC_LINE_RE = re.compile(
    r"(前期未繳|上期應繳|本期已繳|自動扣繳|繳款入帳|轉帳繳款|未到期分期|感謝您的繳款|最低應繳|繳款截止)"
)
_HSBC_BRAND_RE = re.compile(r"(滙豐|匯豐|HSBC)", re.IGNORECASE)
_HSBC_CC_HINT_RE = re.compile(
    r"(信用卡|旅人|現金回饋御璽|匯鑽|本期新增|消費明細|帳單明細|Total\s+New\s+Charges|Credit\s+Card)",
    re.IGNORECASE,
)
_HSBC_CC_CARD_LAST4_RE = re.compile(r"(?:卡號末四碼|末四碼|(?:\d{4}[X*●-]{4,12}))[:：\s-]*(\d{4})")
_HSBC_CC_TOTAL_RE = re.compile(
    r"(?:本期新增消費(?:總額|金額|合計)?|本期新增款項(?:合計)?|本期消費(?:合計|總計|總額)|本期一般消費|Total\s+New\s+Charges)[^\d\-\(\n]*(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))",
    re.IGNORECASE,
)
_HSBC_CC_ROW_RE = re.compile(
    r"^\s*(\d{1,4}[/-]\d{1,2}[/-]\d{1,4})\s+(\d{1,4}[/-]\d{1,2}[/-]\d{1,4})\s+(.+?)\s+(?:(?:NT\$|TWD)\s*)?(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))(?:\s*(CR))?\s*$",
    re.IGNORECASE,
)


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


def _parse_hsbc_any_date(raw: str) -> str:
    """Parse YYYY/MM/DD, ROC/MM/DD, or DD/MM/YYYY date strings."""
    cleaned = raw.strip().replace("-", "/")
    parts = cleaned.split("/")
    if len(parts) == 3 and len(parts[2]) == 4 and len(parts[0]) <= 2:
        return _parse_ddmmyyyy(cleaned)
    return parse_roc_or_ad_date(cleaned)


def is_hsbc_cc_pdf_text(text: str) -> bool:
    """Return True if decrypted PDF text matches HSBC Taiwan credit card statement layout."""
    if not text:
        return False
    if not (_HSBC_BRAND_RE.search(text) and _HSBC_CC_HINT_RE.search(text)):
        return False
    # Exclude pure deposit-only HSBC banking statements (which list card balance summary without CC detail)
    if "新臺幣活期存款" in text and "承前結餘" in text:
        has_cc_detail = bool(re.search(r"(消費日|入帳日|本期新增|Credit\s+Card\s+Statement)", text, re.IGNORECASE))
        if not has_cc_detail:
            return False
    return True


def parse_hsbc_cc_local_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse locally downloaded HSBC Taiwan credit card monthly statement PDF text + verify checksum."""
    period = extract_statement_period(text)
    if not period:
        m_ddmm = re.search(r"(?:帳單結帳日|對帳單日期|Statement\s+Date)\s*[:：]?\s*(\d{2})/(\d{2})/(\d{4})", text, re.IGNORECASE)
        if m_ddmm:
            period = f"{m_ddmm.group(3)}-{m_ddmm.group(2)}"

    expected_cc: Decimal | None = None
    m_tot = _HSBC_CC_TOTAL_RE.search(text)
    if m_tot:
        expected_cc = parse_decimal_amount(m_tot.group(1))

    txs: list[ParsedTransaction] = []
    in_unbilled = False
    current_last4: str | None = None

    for line in text.splitlines():
        if "未到期分期" in line:
            in_unbilled = True
            continue
        if in_unbilled:
            continue

        m_row = _HSBC_CC_ROW_RE.match(line)
        if not m_row:
            m_l4 = _HSBC_CC_CARD_LAST4_RE.search(line)
            if m_l4:
                current_last4 = m_l4.group(1)
            continue

        if SKIP_HSBC_LINE_RE.search(line):
            continue

        try:
            tx_date = _parse_hsbc_any_date(m_row.group(1))
            post_date = _parse_hsbc_any_date(m_row.group(2))
            store = re.sub(r"\s+", " ", m_row.group(3)).strip()
            amount = parse_decimal_amount(m_row.group(4))
            if m_row.group(5) and amount > 0:
                amount = -amount
        except ValueError:
            continue

        if amount == 0:
            continue
        inst_m = DEFAULT_INSTALLMENT_RE.search(store)
        txs.append(
            ParsedTransaction(
                date=tx_date,
                posting_date=post_date,
                store_name=store,
                amount=amount,
                currency="TWD",
                source_type="cc_stmt",
                bank="滙豐銀行",
                account_or_card_last4=current_last4,
                raw_flags={"is_installment": inst_m.group(1).replace(" ", "") if inst_m else None},
            )
        )

    checksums: list[AccountChecksum] = []
    if expected_cc is not None:
        computed_cc = sum((t.amount for t in txs), Decimal("0"))
        checksums.append(make_checksum("滙豐信用卡本期新增", "TWD", expected_cc, computed_cc))

    if not checksums or (not txs and expected_cc != Decimal("0")):
        log_layout_mismatch("hsbc_cc_local", text, len(txs), len(checksums))

    return StatementResult(
        parser_id="hsbc_cc_local",
        owner=owner,
        statement_period=period,
        transactions=txs,
        checksums=checksums,
    )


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


_HSBC_CC_PAYMENT_SKIP_RE = re.compile(
    r"(自動扣款|繳款|網銀繳|轉帳繳|ATM繳|超商繳|臨櫃繳|銀行扣款|付款|AUTO\s*PAY|PAYMENT)",
    re.IGNORECASE,
)
_HSBC_CC_FX_RE = re.compile(r"(?:[A-Z]{3}\s+)?([A-Z]{3})\s*(-?[\d,]+(?:\.\d+)?)")
_HSBC_CC_OCR_CARD_RE = re.compile(r"卡號[：:\s]*\d{4,6}[*X●\s]+(\d{4})")


def _resolve_hsbc_mmdd(mmdd: str, stmt_ym: str) -> str:
    sy, sm = map(int, stmt_ym.split("-"))
    m, d = map(int, mmdd.split("/"))
    y = sy - 1 if (sm == 1 and m == 12) else sy
    return f"{y:04d}-{m:02d}-{d:02d}"


def _clean_hsbc_ocr_merchant(raw: str) -> str:
    s = re.sub(r"\s+", " ", raw or "").strip()
    s = re.sub(r"^A\s*P\s*E\s*", "APE ", s)
    s = re.sub(r"^APE(?=\S)", "APE ", s)
    s = re.sub(r"T\s*AI\s*P\s*EI\s*TW\s*N?", "TAIPEI TW", s)
    s = re.sub(r"T\s*ai\s*pe\s*i\s*TW\s*N?", "Taipei TW", s)
    return s.strip()


def _parse_hsbc_fx_raw(fx_raw: str) -> dict[str, Any] | None:
    cleaned = (fx_raw or "").strip()
    if not cleaned:
        return None
    m = _HSBC_CC_FX_RE.search(cleaned)
    if not m:
        return None
    try:
        val = float(Decimal(m.group(2).replace(",", "")))
    except Exception:
        return None
    return {"currency": m.group(1).upper(), "amount": val, "raw": cleaned}


def parse_hsbc_cc_stmt_structured(
    *,
    rows: list[dict[str, Any]],
    ocr_boxes: list[OcrTextBox],
    stmt_ym: str | None,
    prev_bal: Decimal | None,
    printed_bill_due: Decimal | None,
    card_last4: str | None,
    owner: Literal["Kigo", "PY"],
    parser_id: str = "hsbc_cc_stmt",
) -> StatementResult:
    """Build StatementResult from structured HSBC CC statement rows + aligned OCR merchant boxes."""
    resolved_last4 = card_last4
    if not resolved_last4:
        for b in ocr_boxes:
            m_card = _HSBC_CC_OCR_CARD_RE.search(b.text)
            if m_card:
                resolved_last4 = m_card.group(1)
                break

    txs: list[ParsedTransaction] = []
    all_rows_sum = Decimal("0")

    for row in rows:
        amt = parse_decimal_amount(row["amount"])
        all_rows_sum += amt
        page = int(row["page"])
        y_mid = float(row["y_mid"])
        section = str(row.get("section") or "charge")
        fx_raw = str(row.get("fx_raw") or "").strip()

        cand_boxes = [
            b
            for b in ocr_boxes
            if b.page == page
            and -7.5 <= (b.y_mid - y_mid) <= 3.5
            and 118.0 <= b.x_left <= 325.0
            and not re.fullmatch(r"\d{2}/\d{2}\s*\|?", b.text.strip())
            and not re.fullmatch(r"\*\d{4}", b.text.strip())
            and "卡號" not in b.text
        ]
        if cand_boxes:
            min_dy = min(abs(b.y_mid - y_mid) for b in cand_boxes)
            matched_boxes = sorted(
                (b for b in cand_boxes if abs(b.y_mid - y_mid) <= min_dy + 2.0),
                key=lambda b: b.x_left,
            )
        else:
            matched_boxes = []
        merchant = _clean_hsbc_ocr_merchant(" ".join(b.text for b in matched_boxes))
        ocr_uncertain = False

        if not merchant:
            ocr_uncertain = True
            has_card_hdr_below = any(
                b.page == page and 0.0 < (b.y_mid - y_mid) <= 18.0 and "卡號" in b.text
                for b in ocr_boxes
            )
            if has_card_hdr_below and Decimal("0") < amt <= Decimal("200"):
                merchant = "國外交易手續費（依版面位置推定）"
            else:
                merchant = "滙豐卡消費（OCR 未辨識）"

        # Exclude bill payments in the payment/adjustment block (while keeping non-payment refunds!)
        if section == "payment_or_adj" and amt < 0:
            is_payment_kw = bool(_HSBC_CC_PAYMENT_SKIP_RE.search(merchant))
            is_prev_bal_match = (
                ocr_uncertain
                and prev_bal is not None
                and abs(amt + prev_bal) <= Decimal("1")
            )
            if is_payment_kw or is_prev_bal_match:
                continue

        # Contract: ParsedTransaction.amount != 0 (skip NT$0 foreign transaction fees)
        if amt == 0:
            continue

        if stmt_ym:
            tx_date = _resolve_hsbc_mmdd(str(row["tx_mmdd"]), stmt_ym)
            post_date = _resolve_hsbc_mmdd(str(row["post_mmdd"]), stmt_ym)
        else:
            tx_date = str(row.get("tx_date") or "")
            post_date = str(row.get("post_date") or "") or None
            if not tx_date:
                continue

        fx_original = _parse_hsbc_fx_raw(fx_raw)
        inst_m = DEFAULT_INSTALLMENT_RE.search(merchant)
        raw_flags: dict[str, Any] = {}
        if inst_m:
            raw_flags["is_installment"] = inst_m.group(1).replace(" ", "")
        if ocr_uncertain:
            raw_flags["ocr_uncertain"] = True

        txs.append(
            ParsedTransaction(
                date=tx_date,
                posting_date=post_date,
                store_name=merchant,
                amount=amt,
                currency="TWD",
                source_type="cc_stmt",
                bank="滙豐銀行",
                account_or_card_last4=resolved_last4,
                fx_original=fx_original,
                raw_flags=raw_flags,
            )
        )

    checksums: list[AccountChecksum] = []
    if prev_bal is not None and printed_bill_due is not None:
        computed_due = prev_bal + all_rows_sum
        checksums.append(
            make_checksum("滙豐信用卡帳單本期應繳", "TWD", printed_bill_due, computed_due)
        )

    return StatementResult(
        parser_id=parser_id,
        owner=owner,
        statement_period=stmt_ym,
        transactions=txs,
        checksums=checksums,
    )


def parse_hsbc_cc_stmt_pdf_bytes(
    pdf_bytes: bytes,
    *,
    password: str | None,
    owner: Literal["Kigo", "PY"],
    ocr_provider: Callable[[bytes, str | None], list[OcrTextBox]] | None = None,
    parser_id: str = "hsbc_cc_stmt",
) -> StatementResult:
    """Parse HSBC Taiwan credit card eStatement PDF strictly in memory (pdfplumber + Vision OCR)."""
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        if reader.is_encrypted:
            if reader.decrypt(password or "") == 0:
                raise InvalidPdfPasswordError("Failed to decrypt HSBC credit card PDF with provided password")
    except InvalidPdfPasswordError:
        raise
    except Exception as exc:
        raise InvalidPdfPasswordError(f"Unable to open HSBC credit card PDF: {exc}") from exc

    rows: list[dict[str, Any]] = []
    stmt_ym: str | None = None
    printed_bill_due: Decimal | None = None
    prev_bal: Decimal | None = None
    card_last4: str | None = None

    with pdfplumber.open(io.BytesIO(pdf_bytes), password=password or "") as pdf:
        if not pdf.pages:
            return StatementResult(parser_id=parser_id, owner=owner, statement_period=None, transactions=[])

        p1_txt = pdf.pages[0].extract_text(layout=True) or ""
        m_close = re.search(r"(\d{4}/\d{2}/\d{2})\s+/", p1_txt)
        if m_close:
            stmt_ym = m_close.group(1).replace("/", "-")[:7]
        else:
            stmt_ym = extract_statement_period(p1_txt)

        m_due_line = re.findall(r":(\d{4})\s+(\d{2})\s+(\d{2}).*?\n\s*(-?[\d,]+)", p1_txt)
        if m_due_line:
            printed_bill_due = parse_decimal_amount(m_due_line[0][3])
            if not stmt_ym:
                stmt_ym = f"{m_due_line[0][0]}-{m_due_line[0][1]}"

        m_card_p1 = _HSBC_CC_CARD_LAST4_RE.search(p1_txt)
        if m_card_p1:
            card_last4 = m_card_p1.group(1)

        past_payment_subtotal = False
        got_first_subtotal = False

        for p_idx in range(1, len(pdf.pages)):
            page = pdf.pages[p_idx]
            words = page.extract_words(use_text_flow=False, keep_blank_chars=False)
            lines_by_y: list[tuple[float, list[dict[str, Any]]]] = []
            for w in sorted(words, key=lambda x: (x["top"], x["x0"])):
                ym = (w["top"] + w["bottom"]) / 2.0
                if lines_by_y and abs(lines_by_y[-1][0] - ym) <= 3.5:
                    lines_by_y[-1][1].append(w)
                else:
                    lines_by_y.append((ym, [w]))

            for ym, ws in lines_by_y:
                ws.sort(key=lambda x: x["x0"])
                joined = " ".join(w["text"] for w in ws)

                if any(k in joined for k in ("EffectiveApril1", "http://www.ba.org.tw")):
                    break

                if (
                    len(ws) >= 3
                    and re.match(r"^\d{2}/\d{2}$", ws[0]["text"])
                    and re.match(r"^\d{2}/\d{2}$", ws[1]["text"])
                    and ws[-1]["x0"] > 460
                    and re.match(r"^-?[\d,]+$", ws[-1]["text"])
                ):
                    amt = parse_decimal_amount(ws[-1]["text"])
                    fx_str = " ".join(w["text"] for w in ws[2:-1]).strip()
                    rows.append({
                        "page": p_idx + 1,
                        "y_mid": round(ym, 1),
                        "tx_mmdd": ws[0]["text"],
                        "post_mmdd": ws[1]["text"],
                        "fx_raw": fx_str,
                        "amount": amt,
                        "section": "payment_or_adj" if not past_payment_subtotal else "charge",
                    })
                    continue

                if p_idx == 1 and len(ws) == 1 and ws[0]["x0"] > 460 and re.match(r"^-?[\d,]+$", ws[0]["text"]):
                    val = parse_decimal_amount(ws[0]["text"])
                    if prev_bal is None and not rows:
                        prev_bal = val
                    elif rows and not past_payment_subtotal:
                        if not got_first_subtotal:
                            got_first_subtotal = True
                        else:
                            past_payment_subtotal = True

    ocr_fn = ocr_provider if ocr_provider is not None else run_macos_vision_ocr_in_memory
    ocr_boxes = ocr_fn(pdf_bytes, password) if rows else []

    res = parse_hsbc_cc_stmt_structured(
        rows=rows,
        ocr_boxes=ocr_boxes,
        stmt_ym=stmt_ym,
        prev_bal=prev_bal,
        printed_bill_due=printed_bill_due,
        card_last4=card_last4,
        owner=owner,
        parser_id=parser_id,
    )
    if not res.checksums or (not res.transactions and printed_bill_due not in (None, Decimal("0"))):
        log_layout_mismatch(parser_id, f"pages={len(rows)}", len(res.transactions), len(res.checksums))
    return res
