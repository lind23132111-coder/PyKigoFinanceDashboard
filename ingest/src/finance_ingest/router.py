"""Deterministic Gmail message router (Phase 1 parsers, reminders, and exclusion list)."""

from __future__ import annotations

import re


def route_gmail_message(sender: str, subject: str, attachment_names: list[str]) -> str:
    """Route a Gmail message by sender + subject + attachments to a parser_id."""
    s_from = (sender or "").lower()
    subj = subject or ""
    has_pdf = any(fn.lower().endswith(".pdf") for fn in (attachment_names or []))

    # 1. Explicit exclusions (securities, noise, utilities, single-platform invoices, card-pay receipts)
    excluded_domains = (
        "cathaysec.com.tw",
        "yuanta.com",
        "uberegui.com",
        "cht.com.tw",
        "taipower.com.tw",
        "water.gov.tw",
        "inedm.ctbcbank.com",
        "dfm.taipeifubon.com.tw",
        "tssco.com.tw",
        "mhu.taipeifubon.com.tw",
    )
    if any(dom in s_from for dom in excluded_domains):
        return "excluded_list"

    excluded_subject_patterns = (
        r"登入成功",
        r"成功登入",
        r"反詐騙推播",
        r"繳款入帳通知",
        r"繳款提醒",
        r"第一次繳款通知",
        r"國泰綜合證券",
        r"元大證券",
        r"定期登入",
        r"帳戶安全保護重要提醒",
        r"e point兌換",
    )
    if any(re.search(pat, subj) for pat in excluded_subject_patterns):
        return "excluded_list"

    # SinoPac daily PDF summary & card-batch payment receipts intentionally excluded
    if "spendservice@sinopac.com" in s_from or "cardbatchemail@sinopac.com" in s_from:
        return "excluded_list"

    # 2. MOF E-Invoice monthly aggregation
    if "einvoice@einvoice.nat.gov.tw" in s_from and "發票彙整" in subj:
        return "mof_einvoice"

    # 3. SinoPac (永豐)
    if "cardauthservice@sinopac.com" in s_from and "消費通知" in subj:
        return "sinopac_cc_instant"
    if "ebillservice@newebill.banksinopac.com.tw" in s_from:
        if "信用卡" in subj and "電子帳單" in subj:
            return "sinopac_cc_stmt"
        if "電子綜合對帳單" in subj:
            return "sinopac_bank_stmt"
    if "mma@sinopac.com" in s_from and "DAWHO交易即時訊息通知" in subj:
        if "信用卡交易" in subj:
            return "excluded_list"
        return "sinopac_dawho_tx"
    if "service@sinopac.com" in s_from and "代扣繳服務扣款結果通知" in subj:
        return "sinopac_autodebit"

    # 4. HSBC (滙豐)
    if "noreply@messaging.hsbc.com.tw" in s_from:
        if re.search(r"(網路刷卡消費通知|大筆消費通知|匯豐卡消費通知)", subj):
            return "hsbc_cc_instant"
        return "excluded_list"
    if "cards@estatements.hsbc.com.tw" in s_from and (
        "信用卡帳單" in subj
        or "電子帳單" in subj
        or "月結單" in subj
        or "對帳單" in subj
        or "Statement" in subj
        or has_pdf
    ):
        return "hsbc_cc_stmt"
    if "hsbc@notification.hsbc.com.tw" in s_from and ("電子對帳單" in subj or "Statement" in subj):
        return "hsbc_stmt"

    # 5. Taishin (台新 & Richart)
    if "richart@richart.tw" in s_from:
        if "帳務明細" in subj:
            return "taishin_richart_xls"
        return "excluded_list"
    if "webmaster@bhurecv.taishinbank.com.tw" in s_from:
        if "台新信用卡行動帳單" in subj:
            return "excluded_list"
        if "台新信用卡電子帳單" in subj:
            return "taishin_cc_stmt"
        if "台新銀行綜合對帳單" in subj:
            return "taishin_bank_stmt"

    # 6. Standard Chartered (渣打)
    if "scbebill@tw-standardchartered.com.tw" in s_from:
        if "渣打信用卡" in subj and "電子月結單" in subj:
            return "sc_cc_stmt"
        if "綜合月結單" in subj:
            return "sc_bank_stmt"
    if "scbtw.tw@sc.com" in s_from and ("台幣存款轉帳" in subj or "台幣轉帳預約通知" in subj):
        return "sc_transfer_tx"

    # 7. Phase 2 banks (routed cleanly so audit/runner recognizes them)
    if "eservicetw@dbs.com" in s_from and "信用卡電子對帳單" in subj:
        return "dbs_cc_stmt"
    if "service@pxbillrc01.cathaybk.com.tw" in s_from:
        if re.search(r"國泰世華.*綜合對帳單", subj):
            return "notified_reminder"
        if "信用卡" in subj and "電子帳單" in subj:
            return "cathay_cc_stmt"
    if "services@cpmail.landbank.com.tw" in s_from and "數位存款帳戶交易明細" in subj:
        return "landbank_bank_stmt"
    if "bank.csc@inib.ctbcbank.com" in s_from:
        if re.search(r"(火險|地震險)", subj):
            return "ctbc_mortgage"
        if re.search(r"(房貸撥款|房貸利率|貸款利率|利率調整|貸款權益)", subj):
            return "notified_reminder"

    # 8. No-attachment bill reminders (Fubon web-captcha bill)
    if "rs@cf.taipeifubon.com.tw" in s_from and "信用卡帳單" in subj and not has_pdf:
        return "notified_reminder"

    return "unknown"
