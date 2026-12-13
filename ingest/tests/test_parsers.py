from datetime import date
from decimal import Decimal
import logging

import pytest

from finance_ingest.config import RecurringRule
from finance_ingest.parsers.base import build_recurring_fingerprint, log_layout_mismatch, parse_roc_or_ad_date
from finance_ingest.parsers.mof_einvoice import parse_mof_einvoice_bytes
from finance_ingest.parsers.sinopac import (
    parse_sinopac_cc_instant_html,
    parse_sinopac_dawho_tx_html,
    parse_sinopac_cc_stmt_text,
    parse_sinopac_bank_stmt_text,
    parse_sinopac_autodebit_html,
)
from finance_ingest.parsers.hsbc import (
    parse_hsbc_cc_instant_html,
    parse_hsbc_stmt_text,
)
from finance_ingest.parsers.taishin import (
    parse_taishin_cc_stmt_text,
    parse_taishin_bank_stmt_text,
)
from finance_ingest.parsers.sc import (
    parse_sc_transfer_tx_html,
    parse_sc_bank_stmt_text,
    parse_sc_cc_stmt_text,
)
from finance_ingest.parsers.dbs import parse_dbs_cc_stmt_text
from finance_ingest.parsers.cathay import parse_cathay_cc_stmt_text
from finance_ingest.parsers.landbank import parse_landbank_bank_stmt_text
from finance_ingest.parsers.fubon import is_fubon_cc_pdf_text, parse_fubon_cc_stmt_text
from finance_ingest.parsers.ctbc import (
    generate_recurring_mortgage_transactions,
    parse_ctbc_mortgage_event_html,
)
from finance_ingest.router import route_gmail_message


def test_mof_einvoice_parses_headers_items_and_voided():
    raw = (
        "M|手機條碼|/TEST001|20261115|12345678|全聯福利中心示範店|AB12345678|884|開立\r\n"
        "D|AB12345678|699.00|幫寶適拉拉褲\r\n"
        "D|AB12345678|185.00|義美鮮乳\r\n"
        "M|手機條碼|/TEST001|20261116|87654321|星巴克示範門市|CD87654321|150|作廢\r\n"
    ).encode("utf-8")
    res = parse_mof_einvoice_bytes(raw, owner="Kigo")
    assert len(res.transactions) == 2
    t0 = res.transactions[0]
    assert t0.date == "2026-11-15"
    assert t0.amount == Decimal("884")
    assert t0.einvoice_id == "AB12345678"
    assert len(t0.items) == 2
    assert t0.raw_flags.get("is_voided") is False

    t1 = res.transactions[1]
    assert t1.einvoice_id == "CD87654321"
    assert t1.raw_flags.get("is_voided") is True


def test_sinopac_cc_instant_html():
    html = """
    <html><body>
    您永豐信用卡/簽帳金融卡末四碼 1234 於 2026-11-24 11:15 消費台幣1,268，商店名稱:SPOTIFY TESTORDER01，實際商店名稱請以信用卡帳單列示為準。
    </body></html>
    """
    res = parse_sinopac_cc_instant_html(html, owner="Kigo")
    assert len(res.transactions) == 1
    tx = res.transactions[0]
    assert tx.date == "2026-11-24"
    assert tx.amount == Decimal("1268")
    assert tx.account_or_card_last4 == "1234"
    assert tx.store_name == "SPOTIFY TESTORDER01"
    assert tx.source_type == "cc_instant"


def test_sinopac_dawho_tx_html():
    html = """
    <html><body>
    <p>交易序號：20260101000000000001</p>
    <table>
      <tr><th>交易日期</th><td>2026/10/16 22:56:15</td></tr>
      <tr><th>收款對象戶名</th><td>王○明</td></tr>
      <tr><th>轉入帳號</th><td>812-00000000002222</td></tr>
      <tr><th>轉出帳戶</th><td>營業部DAWHO活期儲蓄存款<br/>000-000-00XXX00-X</td></tr>
      <tr><th>轉出金額</th><td>40,000</td></tr>
      <tr><th>手續費</th><td>0</td></tr>
      <tr><th>轉帳說明-給自己</th><td>台新</td></tr>
    </table>
    </body></html>
    """
    res = parse_sinopac_dawho_tx_html(html, owner="Kigo")
    assert len(res.transactions) == 1
    tx = res.transactions[0]
    assert tx.date == "2026-10-16"
    assert tx.amount == Decimal("40000")
    assert tx.counterparty_name == "王○明"
    assert tx.counterparty_account == "81200000000002222"


def test_hsbc_cc_instant_html():
    html = """
    <html><body>
    親愛的卡友您好， 您於2026/12/10新增刷卡消費，匯豐提供優惠分期利率。
    本次新增消費金額 NT$12,340 消費商店名稱 AIRBNB * TESTBOOKING01 最高可申辦分期期數 30期
    </body></html>
    """
    res = parse_hsbc_cc_instant_html(html, owner="PY")
    assert len(res.transactions) == 1
    tx = res.transactions[0]
    assert tx.date == "2026-12-10"
    assert tx.amount == Decimal("12340")
    assert "AIRBNB" in tx.store_name
    assert tx.bank == "滙豐銀行"


def test_sc_transfer_tx_html():
    html = """
    <html><body>
    <table>
      <tr><td>交易時間</td><td>2026/12/02 12:44:44</td></tr>
      <tr><td>台幣轉出帳號</td><td>00000●●●●●3333</td></tr>
      <tr><td>台幣轉入銀行</td><td>812</td></tr>
      <tr><td>台幣轉入帳號</td><td>00000●●●●●2222</td></tr>
      <tr><td>轉入戶名</td><td>王○明</td></tr>
      <tr><td>轉帳金額</td><td>23,000</td></tr>
      <tr><td>附言欄：</td><td>台新</td></tr>
    </table>
    </body></html>
    """
    res = parse_sc_transfer_tx_html(html, owner="Kigo")
    assert len(res.transactions) == 1
    tx = res.transactions[0]
    assert tx.date == "2026-12-02"
    assert tx.amount == Decimal("23000")
    assert tx.counterparty_name == "王○明"
    assert tx.counterparty_account == "812:00000●●●●●2222"

    scheduled_html = """
    <html><body>
    <table>
      <tr><td>交易時間：</td><td>週期性預約交易 2026/12/02 08:44:39</td></tr>
      <tr><td>台幣轉出帳號：</td><td>00000*****4444</td></tr>
      <tr><td>轉入銀行：</td><td>807</td></tr>
      <tr><td>台幣轉入帳號：</td><td>99000*****12</td></tr>
      <tr><td>轉帳金額：</td><td>50,000</td></tr>
      <tr><td>附言欄：</td><td>轉永豐房子</td></tr>
    </table>
    </body></html>
    """
    res_sched = parse_sc_transfer_tx_html(scheduled_html, owner="PY")
    assert len(res_sched.transactions) == 1
    assert res_sched.transactions[0].counterparty_account == "807:99000*****12"
    assert res_sched.transactions[0].store_name == "轉永豐房子"


def test_cc_stmt_parsers_handle_refunds_and_checksum():
    sinopac_text = """
    2026年11月份信用卡電子帳單
    本期新增款項 1,850
    115/11/02 115/11/04 全聯福利中心示範店 1,200
    115/11/05 115/11/06 SPOTIFY 700
    115/11/06 115/11/06 國外交易手續費 10
    115/11/10 115/11/11 現金回饋折抵 -60
    """
    res = parse_sinopac_cc_stmt_text(sinopac_text, owner="Kigo")
    assert res.checksum_ok is True
    assert len(res.transactions) == 4
    assert sum(t.amount for t in res.transactions) == Decimal("1850")
    assert res.transactions[-1].amount == Decimal("-60")

    taishin_text = """
    台新信用卡電子帳單 2026年11月
    本期新增消費 2,400
    115/11/01 115/11/03 壽司郎示範店 1,500
    115/11/08 115/11/10 宜家家居示範店 900
    """
    res_ts = parse_taishin_cc_stmt_text(taishin_text, owner="PY")
    assert res_ts.checksum_ok is True
    assert len(res_ts.transactions) == 2

    # HSBC consolidated statement containing BOTH credit card & checking subaccounts
    hsbc_text = """
    滙豐(台灣)商業銀行電子對帳單 2026/12
    本期新增消費總額 3,100
    2026/11/15 2026/11/17 星巴克示範門市 350
    2026/11/20 2026/11/22 好市多示範店 2,750
    期初餘額 50,000
    2026/11/18 自動扣繳 支出 2,000 餘額 48,000 電信費
    期末餘額 48,000
    """
    res_hsbc = parse_hsbc_stmt_text(hsbc_text, owner="PY")
    assert res_hsbc.checksum_ok is True
    assert len(res_hsbc.checksums) == 2
    assert len(res_hsbc.transactions) == 3


def test_bank_stmt_parsers_verify_balance_checksum_and_extract_outflows():
    sinopac_bank_text = """
    永豐銀行 2026年11月份電子綜合對帳單
    台幣活期儲蓄存款
    期初餘額 100,000
    115/11/05 跨行轉帳 支出 22,000 餘額 78,000 快樂托嬰中心
    115/11/10 薪資轉入 存入 50,000 餘額 128,000 薪轉
    115/11/15 自動扣繳 支出 1,200 餘額 126,800 中華電信
    期末餘額 126,800
    """
    res = parse_sinopac_bank_stmt_text(sinopac_bank_text, owner="Kigo")
    assert res.checksum_ok is True
    assert len(res.transactions) == 2
    assert sum(t.amount for t in res.transactions) == Decimal("23200")

    sc_bank_text = """
    渣打銀行 115年11月綜合月結單
    期初餘額 80,000
    115/11/03 網銀轉帳 支出 15,000 餘額 65,000 管理費
    115/11/20 利息存入 存入 200 餘額 65,200 活存息
    期末餘額 65,200
    """
    res_sc = parse_sc_bank_stmt_text(sc_bank_text, owner="PY")
    assert res_sc.checksum_ok is True
    assert len(res_sc.transactions) == 1
    assert res_sc.transactions[0].amount == Decimal("15000")


# ---------------------------------------------------------------------------
# R1 Fixes: base diagnostic, HSBC Format B + FX skip, SinoPac FX/DAWHO, Router
# ---------------------------------------------------------------------------


def test_base_recurring_fingerprint_and_zero_pii_layout_mismatch(caplog):
    assert build_recurring_fingerprint("ctbc_mortgage", "PY", "2026-12") == "v1:recurring:ctbc_mortgage:PY:2026-12"

    secret_text = "秘密商店名稱 SECRETSTORE 99999\n第二行 CONFIDENTIAL_AMT 12345"
    with caplog.at_level(logging.WARNING):
        log_layout_mismatch("test_parser", secret_text, tx_count=0, checksum_count=0)

    assert len(caplog.records) == 1
    msg = caplog.records[0].getMessage()
    assert "test_parser" in msg
    assert "tx_count=0" in msg
    assert "checksum_count=0" in msg
    assert "lines=2" in msg
    assert "SECRETSTORE" not in msg
    assert "CONFIDENTIAL_AMT" not in msg
    assert "99999" not in msg
    assert "12345" not in msg


def test_hsbc_cc_instant_format_b_twd_and_fx_skip(caplog):
    html_twd = """
    <html><body>
    <p>您的匯豐現金回饋御璽卡末四碼5678，於2026/11/28，有一筆測試百貨公司網路消費，刷卡金額<新臺幣 TWD>3,450元。實際商店名稱請以日後帳單所顯示為準</p>
    </body></html>
    """
    res_twd = parse_hsbc_cc_instant_html(html_twd, owner="PY")
    assert len(res_twd.transactions) == 1
    tx = res_twd.transactions[0]
    assert tx.date == "2026-11-28"
    assert tx.amount == Decimal("3450")
    assert tx.currency == "TWD"
    assert tx.account_or_card_last4 == "5678"
    assert tx.store_name == "測試百貨公司"

    html_ntd_variant = """
    <html><body>
    <p>您的匯豐卡末四碼9012，於2026/12/01，有一筆測試咖啡店消費，刷卡金額&lt;NT$&gt;280元。實際商店名稱請以日後帳單所顯示為準</p>
    </body></html>
    """
    res_ntd = parse_hsbc_cc_instant_html(html_ntd_variant, owner="Kigo")
    assert len(res_ntd.transactions) == 1
    assert res_ntd.transactions[0].amount == Decimal("280")
    assert res_ntd.transactions[0].account_or_card_last4 == "9012"

    html_fx = """
    <html><body>
    <p>您的匯豐卡末四碼5678，於2026/12/02，有一筆測試曼谷商店消費，刷卡金額<泰銖 THB>1,500元。實際商店名稱請以日後帳單所顯示為準</p>
    </body></html>
    """
    with caplog.at_level(logging.WARNING):
        res_fx = parse_hsbc_cc_instant_html(html_fx, owner="PY")
    assert len(res_fx.transactions) == 0
    assert any("THB" in r.getMessage() for r in caplog.records)
    assert all("測試曼谷商店" not in r.getMessage() and "1,500" not in r.getMessage() for r in caplog.records)


def test_sinopac_cc_instant_fx_alert():
    html_fx = """
    <html><body>
    您永豐信用卡末四碼 4321 於 2026-12-04 09:30 消費美元USD$ 25.50，約當台幣$ 825，商店名稱:TEST SAAS SERVICE，實際商店名稱請以信用卡帳單列示為準。
    </body></html>
    """
    res = parse_sinopac_cc_instant_html(html_fx, owner="Kigo")
    assert len(res.transactions) == 1
    tx = res.transactions[0]
    assert tx.date == "2026-12-04"
    assert tx.amount == Decimal("825")
    assert tx.currency == "TWD"
    assert tx.account_or_card_last4 == "4321"
    assert tx.store_name == "TEST SAAS SERVICE"
    assert tx.fx_original == {"currency": "USD", "amount": 25.5}


def test_sinopac_dawho_card_payment_guard_and_counterparty_fallback():
    card_pay_html = """
    <html><body>
    <h3>信用卡繳款交易即時通知</h3>
    <table>
      <tr><th>扣款帳號</th><td>807-000-00XXX11-1</td></tr>
      <tr><th>永豐信用卡卡號</th><td>1234-XXXX-XXXX-5678</td></tr>
      <tr><th>繳款金額</th><td>15,000</td></tr>
      <tr><th>交易時間</th><td>2026/12/05 10:00:00</td></tr>
    </table>
    </body></html>
    """
    res_card = parse_sinopac_dawho_tx_html(card_pay_html, owner="Kigo")
    assert len(res_card.transactions) == 0

    fallback_html = """
    <html><body>
    <table>
      <tr><th>交易時間</th><td>2026/12/06 14:20:00</td></tr>
      <tr><th>收款對象</th><td>台新銀行812-000000XXXX2222</td></tr>
      <tr><th>收款對象戶名</th><td>王○明</td></tr>
      <tr><th>轉出帳戶</th><td>807-000-00XXX11-1</td></tr>
      <tr><th>轉出金額</th><td>12,000</td></tr>
      <tr><th>手續費</th><td>0</td></tr>
      <tr><th>轉帳說明-給自己</th><td>轉台新</td></tr>
    </table>
    </body></html>
    """
    res_fb = parse_sinopac_dawho_tx_html(fallback_html, owner="Kigo")
    assert len(res_fb.transactions) == 1
    assert res_fb.transactions[0].counterparty_account == "812:000000XXXX2222"


def test_pdf_parsers_emit_layout_mismatch_on_unrecognized_text(caplog):
    unrecognized = "測試無法辨識格式\n沒有任何交易列\n"
    with caplog.at_level(logging.WARNING):
        res_hsbc = parse_hsbc_stmt_text(unrecognized, owner="Kigo")
        res_sc_cc = parse_sinopac_cc_stmt_text(unrecognized, owner="Kigo")
        res_sc_bk = parse_sinopac_bank_stmt_text(unrecognized, owner="Kigo")
        res_ts_cc = parse_taishin_cc_stmt_text(unrecognized, owner="PY")
        res_sc = parse_sc_bank_stmt_text(unrecognized, owner="PY")

    assert all(len(r.transactions) == 0 for r in [res_hsbc, res_sc_cc, res_sc_bk, res_ts_cc, res_sc])
    msgs = [r.getMessage() for r in caplog.records]
    for pid in ["hsbc_stmt", "sinopac_cc_stmt", "sinopac_bank_stmt", "taishin_cc_stmt", "sc_bank_stmt"]:
        assert any(pid in m for m in msgs)
    assert all("測試無法辨識格式" not in m for m in msgs)


def test_router_phase2_and_real_mailbox_exclusions():
    assert route_gmail_message("Service@sinopac.com", "代扣繳服務扣款結果通知", []) == "sinopac_autodebit"
    assert route_gmail_message("mma@sinopac.com", "DAWHO交易即時訊息通知--信用卡交易", []) == "excluded_list"
    assert route_gmail_message("cardbatchemail@sinopac.com", "永豐銀行信用卡-扣款完成Email通知", []) == "excluded_list"
    assert route_gmail_message("webmaster@bhurecv.taishinbank.com.tw", "台新信用卡行動帳單 2026年11月", []) == "excluded_list"
    assert route_gmail_message("SCBTW.TW@sc.com", "渣打銀行網路銀行【成功登入】通知", []) == "excluded_list"
    assert route_gmail_message("service@mhu.tssco.com.tw", "台新證券電子對帳單", ["sec.pdf"]) == "excluded_list"
    assert route_gmail_message("service@mhu.taipeifubon.com.tw", "台北富邦信用卡繳款截止日提醒", []) == "excluded_list"

    # Cathay checking reminder vs CC statement
    assert route_gmail_message("service@pxbillrc01.cathaybk.com.tw", "國泰世華銀行115年11月綜合對帳單", []) == "notified_reminder"
    assert route_gmail_message("service@pxbillrc01.cathaybk.com.tw", "國泰世華銀行信用卡2026年11月電子帳單", []) == "cathay_cc_stmt"

    # Fubon reminder compatibility when attachment_names=[]
    assert route_gmail_message("rs@cf.taipeifubon.com.tw", "台北富邦銀行2026年12月信用卡帳單", []) == "notified_reminder"

    # CTBC mortgage events & exclusions
    assert route_gmail_message("bank.csc@inib.ctbcbank.com", "火險地震險投保及扣款通知", []) == "ctbc_mortgage"
    assert route_gmail_message("bank.csc@inib.ctbcbank.com", "房貸撥款通知", []) == "notified_reminder"
    assert route_gmail_message("bank.csc@inib.ctbcbank.com", "貸款利率調整通知", []) == "notified_reminder"
    assert route_gmail_message("bank.csc@inib.ctbcbank.com", "登入成功通知", []) == "excluded_list"


# ---------------------------------------------------------------------------
# R2 Phase 2 Parsers
# ---------------------------------------------------------------------------


def test_sinopac_autodebit_html_only_emits_success_and_flags_card_payment():
    html = """
    <html><body>
    <p>扣款項目：信用卡自動扣繳</p>
    <table>
      <tr><th>事業單位</th><th>用戶號碼</th><th>扣款日期</th><th>扣款金額</th><th>扣款結果</th><th>備註說明</th></tr>
      <tr><td>永豐商業銀行信用卡</td><td>1234****5678</td><td>115/12/05</td><td>12,345</td><td>扣款成功</td><td>自動扣款</td></tr>
    </table>
    </body></html>
    """
    res_card = parse_sinopac_autodebit_html(html, owner="Kigo")
    assert res_card.parser_id == "sinopac_autodebit"
    assert len(res_card.transactions) == 1
    assert res_card.transactions[0].bank == "永豐銀行"
    assert res_card.transactions[0].source_type == "bank_tx"
    assert res_card.transactions[0].amount == Decimal("12345")
    assert res_card.transactions[0].raw_flags.get("is_credit_card_payment") is True

    html_mixed = """
    <html><body>
    <p>扣款項目：公用事業代扣繳</p>
    <table>
      <tr><th>事業單位</th><th>用戶號碼</th><th>扣款日期</th><th>扣款金額</th><th>扣款結果</th><th>備註說明</th></tr>
      <tr><td>測試電力公司</td><td>00-1122-33</td><td>2026/12/06</td><td>1,480</td><td>成功</td><td>電費</td></tr>
      <tr><td>測試水公司</td><td>99-8877-66</td><td>2026/12/06</td><td>320</td><td>扣款失敗</td><td>餘額不足</td></tr>
    </table>
    </body></html>
    """
    res_util = parse_sinopac_autodebit_html(html_mixed, owner="PY")
    assert len(res_util.transactions) == 1
    assert res_util.transactions[0].amount == Decimal("1480")
    assert res_util.transactions[0].raw_flags.get("is_credit_card_payment") is False


def test_phase2_cc_stmt_parsers_dbs_cathay_sc_and_fubon():
    dbs_text = """
    星展銀行(台灣)信用卡電子對帳單-2026年11月份
    本期新增消費 4,350
    2026/11/02 2026/11/04 測試超商 150
    2026/11/05 2026/11/07 測試電商 第 2/6 期 4,500
    2026/11/10 2026/11/12 刷卡金回饋 -300
    本期已繳款項 -10,000
    未到期分期總額彙整表
    2026/11/05 2026/11/07 測試電商 18,000
    """
    res_dbs = parse_dbs_cc_stmt_text(dbs_text, owner="Kigo")
    assert res_dbs.parser_id == "dbs_cc_stmt"
    assert res_dbs.statement_period == "2026-11"
    assert res_dbs.checksum_ok is True
    assert len(res_dbs.transactions) == 3
    assert res_dbs.transactions[0].bank == "星展銀行"
    assert res_dbs.transactions[1].raw_flags.get("is_installment") == "2/6"
    assert res_dbs.transactions[2].amount == Decimal("-300")

    cathay_text = """
    國泰世華銀行信用卡2026年11月電子帳單
    本期新增消費 2,100
    115/11/03 115/11/05 測試餐飲店 1,200
    115/11/09 115/11/11 測試量販店 第 1/3 期 1,000
    115/11/15 115/11/16 現金回饋折抵 -100
    自動扣繳 -5,000
    """
    res_cathay = parse_cathay_cc_stmt_text(cathay_text, owner="Kigo")
    assert res_cathay.parser_id == "cathay_cc_stmt"
    assert res_cathay.checksum_ok is True
    assert len(res_cathay.transactions) == 3
    assert res_cathay.transactions[0].bank == "國泰世華銀行"
    assert res_cathay.transactions[1].raw_flags.get("is_installment") == "1/3"

    sc_cc_text = """
    渣打信用卡115年11月電子月結單
    本期新增款項 1,900
    115/11/04 115/11/06 測試百貨 2,000
    115/11/12 115/11/14 刷退 -100
    繳款入帳 -8,000
    """
    res_sc_cc = parse_sc_cc_stmt_text(sc_cc_text, owner="PY")
    assert res_sc_cc.parser_id == "sc_cc_stmt"
    assert res_sc_cc.checksum_ok is True
    assert len(res_sc_cc.transactions) == 2
    assert res_sc_cc.transactions[0].bank == "渣打銀行"

    fubon_text = """
    台北富邦銀行 2026年11月信用卡帳單
    本期新增消費 3,250
    115/11/02 115/11/04 測試藥局 850
    115/11/08 115/11/10 測試家電 第 3/12 期 2,400
    未到期分期
    115/11/08 115/11/10 測試家電 21,600
    """
    assert is_fubon_cc_pdf_text(fubon_text) is True
    assert is_fubon_cc_pdf_text("其他銀行未知格式文件") is False
    res_fubon = parse_fubon_cc_stmt_text(fubon_text, owner="Kigo")
    assert res_fubon.parser_id == "fubon_cc_local"
    assert res_fubon.checksum_ok is True
    assert len(res_fubon.transactions) == 2
    assert res_fubon.transactions[0].bank == "台北富邦銀行"
    assert res_fubon.transactions[1].raw_flags.get("is_installment") == "3/12"


def test_phase2_bank_stmt_parsers_taishin_and_landbank_multi_subaccount_and_fx_skip(caplog):
    taishin_text = """
    台新銀行綜合對帳單 2026年11月份
    台幣活期儲蓄存款
    期初餘額 100,000
    115/11/05 網銀轉帳 支出 20,000 餘額 80,000 測試幼兒園 轉入帳號 812-0000002222
    115/11/12 薪資入帳 存入 40,000 餘額 120,000 薪水
    期末餘額 120,000
    美元活期存款 (USD)
    期初餘額 1,000.00
    115/11/18 外幣轉出 支出 100.00 餘額 900.00 測試外幣支出
    期末餘額 900.00
    """
    with caplog.at_level(logging.WARNING):
        res_ts = parse_taishin_bank_stmt_text(taishin_text, owner="Kigo")
    assert res_ts.parser_id == "taishin_bank_stmt"
    assert res_ts.checksum_ok is True
    assert len(res_ts.checksums) == 2
    assert len(res_ts.transactions) == 1
    assert res_ts.transactions[0].bank == "台新銀行"
    assert res_ts.transactions[0].currency == "TWD"
    assert res_ts.transactions[0].amount == Decimal("20000")
    assert res_ts.transactions[0].counterparty_account == "812:0000002222"
    assert any("USD" in r.getMessage() for r in caplog.records)

    landbank_text = """
    臺灣土地銀行數位存款帳戶交易明細 2026年11月
    台幣數位存款
    期初餘額 60,000
    115/11/03 跨行轉出 支出 5,000 餘額 55,000 轉入帳號 005-000011112222 測試費用
    115/11/15 利息 存入 100 餘額 55,100 活存息
    期末餘額 55,100
    """
    res_lb = parse_landbank_bank_stmt_text(landbank_text, owner="PY")
    assert res_lb.parser_id == "landbank_bank_stmt"
    assert res_lb.checksum_ok is True
    assert len(res_lb.transactions) == 1
    assert res_lb.transactions[0].bank == "土地銀行"
    assert res_lb.transactions[0].amount == Decimal("5000")
    assert res_lb.transactions[0].counterparty_account == "005:000011112222"


def test_ctbc_mortgage_event_and_recurring_generator():
    event_html = """
    <html><body>
    <p>親愛的客戶您好，您的房屋貸款已於2026/12/05自貸款自動扣繳帳戶扣繳保費$3,600完成，特此通知。</p>
    </body></html>
    """
    res_ev = parse_ctbc_mortgage_event_html(event_html, owner="PY")
    assert res_ev.parser_id == "ctbc_mortgage"
    assert len(res_ev.transactions) == 1
    assert res_ev.transactions[0].bank == "中國信託銀行"
    assert res_ev.transactions[0].date == "2026-12-05"
    assert res_ev.transactions[0].amount == Decimal("3600")
    assert res_ev.transactions[0].source_type == "bank_tx"

    rate_html = """
    <html><body><p>通知您房貸利率調整如下，自下期起適用新利率。</p></body></html>
    """
    res_rate = parse_ctbc_mortgage_event_html(rate_html, owner="PY")
    assert len(res_rate.transactions) == 0

    disabled_rule = RecurringRule(
        id="ctbc_mortgage", enabled=False, owner="PY", paid_for="Both",
        day_of_month=15, store_name="中國信託房貸月付", amount=0, start_month="2026-12",
    )
    assert generate_recurring_mortgage_transactions(disabled_rule, as_of_date=date(2027, 3, 20)) == []

    active_rule = RecurringRule(
        id="ctbc_mortgage", enabled=True, owner="PY", paid_for="Both",
        day_of_month=31, store_name="中國信託房貸月付", amount=42000,
        category="房貸利息", goal_name="買房", start_month="2027-01",
    )
    results = generate_recurring_mortgage_transactions(active_rule, as_of_date=date(2027, 3, 15))
    # Jan 31 <= Mar 15, Feb 28 (clamped) <= Mar 15, Mar 31 > Mar 15 (not emitted yet)
    assert len(results) == 2
    assert results[0].parser_id == "ctbc_mortgage"
    assert results[0].statement_period == "2027-01"
    assert results[0].transactions[0].date == "2027-01-31"
    assert results[0].transactions[0].source_type == "recurring"
    assert results[0].transactions[0].amount == Decimal("42000")
    assert results[0].transactions[0].raw_flags == {
        "rule_id": "ctbc_mortgage",
        "paid_for": "Both",
        "category": "房貸利息",
        "goal_name": "買房",
    }
    assert results[1].statement_period == "2027-02"
    assert results[1].transactions[0].date == "2027-02-28"


def test_parse_roc_or_ad_date_rejects_invalid_calendar_dates_and_allows_valid_leap():
    assert parse_roc_or_ad_date("113/02/29") == "2024-02-29"
    assert parse_roc_or_ad_date("2024/02/29") == "2024-02-29"

    for bad in ("115/02/29", "2026/02/29", "115/04/31", "2026-04-31", "1150229", "20260431"):
        with pytest.raises(ValueError):
            parse_roc_or_ad_date(bad)

    # Statement parser skips malformed-date lines cleanly without crashing
    stmt_with_bad_date = """
    星展銀行(台灣)信用卡電子對帳單-2026年02月份
    本期新增消費 500
    115/02/29 115/03/01 錯誤日期列 999
    115/02/28 115/03/01 正常消費列 500
    """
    res = parse_dbs_cc_stmt_text(stmt_with_bad_date, owner="Kigo")
    assert res.checksum_ok is True
    assert len(res.transactions) == 1
    assert res.transactions[0].date == "2026-02-28"


def test_cc_stmt_parenthesized_negative_refunds_sinopac_taishin_and_hsbc():
    sinopac_text = """
    2026年11月份信用卡電子帳單
    本期新增款項 940
    115/11/02 115/11/04 測試超市 1,000
    115/11/10 115/11/11 現金回饋折抵 (60)
    """
    res_sp = parse_sinopac_cc_stmt_text(sinopac_text, owner="Kigo")
    assert res_sp.checksum_ok is True
    assert len(res_sp.transactions) == 2
    assert res_sp.transactions[1].amount == Decimal("-60")

    taishin_text = """
    台新信用卡電子帳單 2026年11月
    本期新增消費 800
    115/11/01 115/11/03 測試商店 2,000
    115/11/08 115/11/10 刷退折讓 (1,200)
    """
    res_ts = parse_taishin_cc_stmt_text(taishin_text, owner="PY")
    assert res_ts.checksum_ok is True
    assert len(res_ts.transactions) == 2
    assert res_ts.transactions[1].amount == Decimal("-1200")

    hsbc_text = """
    滙豐(台灣)商業銀行電子對帳單 2026/12
    本期新增消費總額 450
    2026/11/15 2026/11/17 測試咖啡 500
    2026/11/20 2026/11/22 刷卡金折抵 (50)
    """
    res_hsbc = parse_hsbc_stmt_text(hsbc_text, owner="PY")
    assert res_hsbc.checksum_ok is True
    assert len(res_hsbc.transactions) == 2
    assert res_hsbc.transactions[1].amount == Decimal("-50")


def test_real_taiwan_bank_pdf_layouts_synthetic_regression():
    """Anonymized regression tests matching real decrypted layouts across all 7 Taiwan banks."""
    # 1. SinoPac CC: MM/DD dates, 4-digit last4, FX tail, dash installment, 本期金額合計
    sp_cc = """
                               2026年11月 信用卡電子帳單
     結帳日                          2026/11/18
     本期金額合計（含退款/調整）                 4,850
     循環利息                            100
     本期應繳總金額                        4,950
      10/16 10/19    永豐繳款已入帳，謝謝   MB           -50,000
      07/19 10/21 1111 6- 4 期 : 示範百貨 999999 1,000                   2,000
      10/17 10/20 1111 TEST HOTEL NL 3,600 10/17 THB3,700.00
      10/26 10/28 1111 示範超市                   250
      11/02 11/02 1111 回饋入帳戶 10 元           0
    """
    r_sp_cc = parse_sinopac_cc_stmt_text(sp_cc, owner="Kigo")
    assert r_sp_cc.checksum_ok is True
    assert r_sp_cc.statement_period == "2026-11"
    assert len(r_sp_cc.transactions) == 3
    assert r_sp_cc.transactions[0].raw_flags["is_installment"] == "4/6"
    assert r_sp_cc.transactions[1].fx_original == {"currency": "THB", "amount": 3700.0}

    # 2. SinoPac Bank: column-aligned 支出/存入 + closing balance from summary
    sp_bank = """
                                2026年11月綜合對帳單
       新臺幣    活期儲蓄存款        000-01*-**12345-*                500           0
        交易日       摘要         支出         存入         餘額          備註/資金用途
       帳號:000-01*-**12345-*(新臺幣)
       2026/11/02 跨行轉帳                     1,000       1,000 0520001111000001234測試
       2026/11/15 示範支出          500                    500 測試扣款
    """
    r_sp_b = parse_sinopac_bank_stmt_text(sp_bank, owner="Kigo")
    assert r_sp_b.checksum_ok is True
    assert len(r_sp_b.transactions) == 1
    assert r_sp_b.transactions[0].amount == Decimal("500")

    # 3. Taishin CC: ROC spacing, wrapped multi-line store, card last4, country/FX suffix
    ts_cc = """
                                          115年  11月 信用卡電子帳單
        +本期新增款項          1,640
           消費日 入帳起息日消費明細                  新臺幣金額  外幣折算日   消費地  幣別  外幣金額
                      台新銀行帳戶自動轉帳扣繳台新信用
          115/11/02 115/11/02                -40,000
                      卡款
                      示範卡 (卡號末四碼:1234)
                      示範超商－測試門市
          115/11/08 115/11/10                  140        TW
                      TAICHU
          115/11/09 115/11/11 DEMO SHOP TOKYO 1,500 1110 JP JPY 7,500.00
    """
    r_ts_cc = parse_taishin_cc_stmt_text(ts_cc, owner="PY")
    assert r_ts_cc.checksum_ok is True
    assert r_ts_cc.statement_period == "2026-11"
    assert len(r_ts_cc.transactions) == 2
    assert "示範超商" in r_ts_cc.transactions[0].store_name
    assert r_ts_cc.transactions[1].fx_original == {"currency": "JPY", "amount": 7500.0}

    # 4. Taishin Bank: 新臺幣帳戶概要區 + 新臺幣帳戶的往來明細
    ts_bank = """
                                  台 新 銀 行 綜  合 對 帳 單                   2026年10月
       新臺幣帳戶概要區
       新臺幣活存_母帳戶     000000****1234                             $4,000  Richart
       合計                                                      $4,000
       新臺幣帳戶的往來明細
          帳號       日期     摘要   支票號碼  支出金額     存入金額     帳戶餘額         備註
       000000****1234 2026/10/01 CD提款   $5,000            $10,000 ATM/跨行交易
       000000****1234 2026/10/10 媒體轉帳   $6,000            $4,000 示範卡費
       外幣帳戶的往來明細
    """
    r_ts_b = parse_taishin_bank_stmt_text(ts_bank, owner="Kigo")
    assert r_ts_b.checksum_ok is True
    assert len(r_ts_b.transactions) == 2

    # 5. HSBC Banking Statement: DD/MM/YYYY + 承前結餘 + /CCP/ card payment flag
    hsbc_real = """
                                            對帳單日期                        09/12/2026
         新臺幣活期存款                      000-00XXXX-123
        日期    交易明細                                   存入         支出           結餘
       09/11/2026 承前結餘                                                      100,000
       17/11/2026 /CCP/400000XXXXXX1234
              REF B000-00001                                   20,000      80,000
              結餘                                                            80,000
              交易總額                                  0    20,000
       .F
    """
    r_hsbc = parse_hsbc_stmt_text(hsbc_real, owner="PY")
    assert r_hsbc.checksum_ok is True
    assert r_hsbc.statement_period == "2026-12"
    assert len(r_hsbc.transactions) == 1
    assert r_hsbc.transactions[0].raw_flags["is_credit_card_payment"] is True

    # 6. Landbank: ROC dot dates + explicit 支出金額/存入金額
    lb_real = """
                                           數位存款帳戶交易明細
            數位存帳號：0 0 0 0* * * *1 2 3 4( T W D) 交易期間：    115.11.01 - 115.11.30
            日期      摘要            支出金額           存入金額           餘額               備註
           115.11.21 存款息                     0.00           0.00            0.00
    """
    r_lb = parse_landbank_bank_stmt_text(lb_real, owner="PY")
    assert r_lb.checksum_ok is True
    assert r_lb.statement_period == "2026-11"
    assert r_lb.transactions == []

    # 7. Cathay CC: 115年1月 + 正卡本期消費 + MM/DD MM/DD desc amt last4
    ct_real = """
                                信用卡帳單    115年1月
    您本月消費明細如下：
      01/15 01/17 示範餐廳                 850 1234
                正卡本期消費                     850
                -----------------END-----------------
    """
    r_ct = parse_cathay_cc_stmt_text(ct_real, owner="Kigo")
    assert r_ct.checksum_ok is True
    assert r_ct.statement_period == "2026-01"
    assert len(r_ct.transactions) == 1

    # 8. DBS CC: zero-new-charges 5-column summary row
    dbs_zero = """
      2026年11月信用卡帳單
    帳務明細
         500              0             0                500            500
       您本期的消費明細如下
    """
    r_dbs = parse_dbs_cc_stmt_text(dbs_zero, owner="Kigo")
    assert r_dbs.checksum_ok is True
    assert r_dbs.transactions == []

    # 9. Standard Chartered /Type3 PDF: ASCII columns + running balance checksum
    sc_real = """
                                                               2026/10/21~2026/11/20
     2026/10/20                                                           10,000.00
                 00000*****1234   5,000.00          TWD  2026/10/25        15,000.00
                 00000*****1234           3,000.00 TWD 2026/10/29      12,000.00
     2026/11/20                  5,000.00 3,000.00                 12,000.00
    """
    r_sc = parse_sc_bank_stmt_text(sc_real, owner="Kigo")
    assert r_sc.checksum_ok is True
    assert r_sc.statement_period == "2026-11"
    assert len(r_sc.transactions) == 1
    assert r_sc.transactions[0].amount == Decimal("3000.00")


def test_taishin_cc_negative_fx_refund_preserves_twd_amount_and_checksum():
    ts_cc = """
                                          115年  10月 信用卡電子帳單
        +本期新增款項          -1,774
           消費日 入帳起息日消費明細                  新臺幣金額  外幣折算日   消費地  幣別  外幣金額
                      示範卡 (卡號末四碼:1234)
          115/09/15 115/09/18 權益類扣回海外回饋－1,819 45
          115/09/15 115/09/18 ACME HOTEL VIENNA -1,819 0917 AT EUR -50.00
    """
    res = parse_taishin_cc_stmt_text(ts_cc, owner="Kigo")
    assert res.checksum_ok is True
    assert len(res.transactions) == 2
    assert res.transactions[1].store_name == "ACME HOTEL VIENNA"
    assert res.transactions[1].amount == Decimal("-1819")
    assert res.transactions[1].fx_original == {"currency": "EUR", "amount": -50.0}


def test_sinopac_cc_wrapped_three_line_fx_fee_and_negative_fx_refund():
    sp_cc = """
                               2026年10月 信用卡電子帳單
     結帳日                          2026/10/18
     本期金額合計（含退款/調整）                 250
      10/05 10/08 1111 ACME RIDE TOKYO JP 345 10/03 JPY1,700.00
      ACME RIDE 國外交易服務
      10/05 10/08 1111 5
      費
      10/06 10/09 1111 ACME REFUND -100 10/05 JPY-500.00
    """
    res = parse_sinopac_cc_stmt_text(sp_cc, owner="Kigo")
    assert res.checksum_ok is True
    assert len(res.transactions) == 3
    assert res.transactions[1].amount == Decimal("5")
    assert "ACME RIDE" in res.transactions[1].store_name
    assert "國外交易服務費" in res.transactions[1].store_name
    assert res.transactions[2].amount == Decimal("-100")
    assert res.transactions[2].fx_original == {"currency": "JPY", "amount": -500.0}


def test_taishin_cc_skips_richart_digital_bank_payment_and_parses_dateless_fees():
    ts_cc = """
                                          115年  07月 信用卡電子帳單
        結帳日 115/07/12
        +本期新增款項          2,090
           消費日 入帳起息日消費明細                  新臺幣金額  外幣折算日   消費地  幣別  外幣金額
          115/07/04 115/07/06 Richart數位銀行繳款 -150,000
          115/07/07 115/07/07 Richart數位銀行繳款 -60,294
          延遲繳款違約金 300
          循環信用利息 682
          循環信用利息（分期期金） 108
                      示範卡 (卡號末四碼:1234)
          115/06/13 115/06/16 示範商店 1,000 TW
    """
    res = parse_taishin_cc_stmt_text(ts_cc, owner="Kigo")
    assert res.checksum_ok is True
    assert len(res.transactions) == 4
    assert [t.amount for t in res.transactions] == [Decimal("300"), Decimal("682"), Decimal("108"), Decimal("1000")]
    assert res.transactions[0].date == "2026-07-12"





