from decimal import Decimal

from finance_ingest.parsers.mof_einvoice import parse_mof_einvoice_bytes
from finance_ingest.parsers.sinopac import (
    parse_sinopac_cc_instant_html,
    parse_sinopac_dawho_tx_html,
    parse_sinopac_cc_stmt_text,
    parse_sinopac_bank_stmt_text,
)
from finance_ingest.parsers.hsbc import (
    parse_hsbc_cc_instant_html,
    parse_hsbc_stmt_text,
)
from finance_ingest.parsers.taishin import parse_taishin_cc_stmt_text
from finance_ingest.parsers.sc import (
    parse_sc_transfer_tx_html,
    parse_sc_bank_stmt_text,
)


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
