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


