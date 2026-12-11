# PyKigo Finance Dashboard — 夫妻自動化記帳管線設計規格書（v2）

- **狀態**：v2 — 已完成 EGM 四角金魚審查（`egm-design` / `egm-codebase-details` / `egm-implementation-readiness` / `egm-zoom-out`）並收斂全數 P0/P1 決策，**準備進入實作**
- **專案目錄**：`/Users/kigochen/Documents/PyKigoFinanceDashboard`
- **撰寫／修訂日期**：2026-12-11
- **執行環境**：macOS 本機 CLI ＋ `launchd` 排程（`com.kigochen.finance-ingest.plist`）＋本機 `gws` CLI (`v0.22.5`, 雙 Profile 皆純 `gmail.readonly`) ＋ macOS Keychain（Python `keyring`）＋ Supabase (`dev` / `public` Schema，Python 端使用 `SUPABASE_SERVICE_ROLE_KEY`)
- **目標成員**：`Kigo`、`PY`（支援 `Both` 共同分帳）

---

## 1. 背景與問題定義

[PyKigoFinanceDashboard](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/README.md) V2 已具備前端記帳、待確認清單（`is_reviewed = false`）、與夫妻墊付結算（`PY` / `Kigo` / `Both`）功能，但目前所有消費仍仰賴人工貼上文字或手動輸入。經 2026-12-11 對夫妻雙方信箱（`gws-kigo` 與 `gws-py`）近 65–90 天之唯讀盤點，絕大多數信用卡消費、活存異動與電子發票均已自動寄達 Gmail，僅少數無附件帳單（台北富邦信用卡、國泰世華活存）需手動下載 PDF。

本規格定義一套**本機優先、零帳密與原文上雲、PostgreSQL 交易原子化、雙向冪等對帳**的自動化記帳管線，並採**雙人薄垂直切片（Thin Vertical Slice）**分階段交付：先打通 Phase 0 地基（修補既有前端與 DB 缺陷），Phase 1 立刻讓 Kigo + PY 雙方以主力銀行＋財政部發票跑通真實帳單閉環，Phase 2 再補長尾銀行、本機/iCloud 資料夾補件、固定週期房貸與 `launchd` 背景排程。

---

## 2. 目標與非目標（Goals & Non-Goals）

### Goals（已拍板定案）
1. **夫妻雙人 `gws` 直連（最小權限）**：透過 `GOOGLE_WORKSPACE_CLI_CONFIG_DIR` 隔離 `~/.config/gws-kigo` 與 `~/.config/gws-py`，**雙方皆僅要求 `gmail.readonly`**（移除 Google Drive API 寫入權限），決定性歸戶 `paid_by`（`Kigo` / `PY`）並嚴格隔離各自的 Keychain 密碼表。
2. **保留混合對帳（即時通知 ＋ 月結單 ＋ 財政部發票）**：以完整的雙向對帳狀態機、`expense_source_links` 關聯表與單一 PostgreSQL RPC 交易，確保即時刷卡通知、月結單 PDF 與財政部電子發票不論到達順序皆能精準收斂、零重複、且支援外幣匯差校正與跨人載具重複提醒。
3. **無附件帳單走本機／iCloud 同步資料夾**：台北富邦信用卡等無附件 PDF 改讀本機 iCloud Drive 同步資料夾（`~/Library/Mobile Documents/com~apple~CloudDocs/Finance-Inbox/{Kigo,PY}/`），零第三方雲端寫入權限、不寫 Drive 狀態機，且**禁止未知格式原文送往 LLM**。
4. **支援負數刷退／回饋、修正既有前端與 1,000 列截斷**：解除 `expenses.amount >= 0` 限制；修復真實掛載元件 [ExpenseGroups.tsx](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/src/components/expenses/ExpenseGroups.tsx) 的雙負號、缺 `DUP` 徽章與篩選 Bug；新增 PostgreSQL 聚合 RPC 消除 PostgREST 1,000 列截斷算錯分帳餘額的隱患。
5. **資安與 `dev`/`public` 完整同步**：`ingestion_sources` 與 `expense_source_links` 強制啟用 RLS 且不開任何 client policy，Python 管線全程僅以 `SUPABASE_SERVICE_ROLE_KEY` 寫入；`dev` Schema 完整對齊 `public`（含 `expense_categories`、`settlements`、`DELETE` RLS 與 PostgREST expose）。

### Non-Goals（V1 明確排除）
- ❌ 不做網銀爬蟲（RPA）或繞過驗證碼。
- ❌ 不抓中華電信／台灣自來水／台電 e-Bill 通知信（避免出帳早於自動扣款 10–25 天的必然重複記帳；統一由銀行／信用卡月結單實際扣款涵蓋）。
- ❌ 不使用 Google Drive API 搬檔，亦**不提供未知格式 PDF/CSV 送 LLM 解析**（嚴守零個資原文上雲紅線）。
- ❌ 不納入證券對帳單（國泰綜合證券、元大證券）與平台單筆發票（`noreply@uberegui.com`）。
- ❌ 不自動設 `is_reviewed = true`（所有自動匯入一律進待確認清單由人類核可）。
- ❌ 前端 Supabase Auth ＋ 嚴格使用者 RLS 列為獨立後續安全任務（V1 維持現有 `SITE_PASSWORD` 保護前端，但後端中繼表立即鎖給 `service_role`）。

---

## 3. 系統架構與資料流

```mermaid
flowchart TD
    subgraph Sources["資料來源（皆唯讀取得）"]
        G_Kigo["Gmail: Kigo\n(gws-kigo / gmail.readonly)"]
        G_PY["Gmail: PY\n(gws-py / gmail.readonly)"]
        LocalDir["本機 / iCloud 同步資料夾\nFinance-Inbox/Kigo & PY\n(富邦 PDF 等已知格式，Phase 2)"]
    end

    subgraph LocalMac["Mac 本機管線 (CLI / Phase 2 launchd)"]
        Fetch["1. Throttled Fetcher\n(gws CLI, 併發<=2, metadata 先過濾)\n動態水位線 + ingestion_sources 冪等"]
        Decrypt["2. In-Memory Decryptor\n(Python keyring -> pypdf/pdfplumber)\n區分 keychain_locked vs needs_password"]
        Parser["3. Bank & E-Invoice Parsers\n決定性解析 + 互轉前分帳戶 Checksum"]
        Filter["4. Transfer & Card-Pay Filter\n排除自有帳戶互轉 / 卡費扣繳 / 證券交割"]
        Reconcile["5. Bidirectional Reconciler\n嚴格排序 + 雙向收斂\n即時 <-> 月結單 <-> 電子發票"]
        Classify["6. Rules + Gemini Few-Shot Classifier\nrules.yaml -> Gemini 批次 (僅傳去識別化欄位)\n查詢即時 goals / expense_categories"]
        Health["7. Health Logger & Alerts\n~/Library/Logs/finance-ingest/health.json"]
    end

    subgraph DB["Supabase (dev / public 同構，SERVICE_ROLE_KEY 寫入)"]
        RPC["ingest_source_batch() RPC\n單一 DB Transaction 原子落盤"]
        T_Src[("ingestion_sources\n(service_role ONLY)")]
        T_Link[("expense_source_links\n(service_role ONLY)")]
        T_Exp[("expenses\nis_automated=true\nis_reviewed=false")]
        T_Meta[("expense_categories / goals")]
        AggRPC["get_split_settlement_summary()\nDB 端 SUM 聚合免 1000 列截斷"]
    end

    subgraph UI["PyKigoFinanceDashboard (/expenses)"]
        Modal["ExpenseGroups (AllExpensesModal / ExpenseItemCard)\n負項刷退 / DUP / 來源銀行 / 發票品項 / 待確認徽章"]
        Banner["管線異常提醒列 (Phase 2)"]
    end

    G_Kigo --> Fetch
    G_PY --> Fetch
    LocalDir --> Fetch
    Fetch --> Decrypt
    Decrypt --> Parser
    Parser --> Filter
    Filter --> Reconcile
    Reconcile --> Classify
    Classify --> RPC
    RPC --> T_Src
    RPC --> T_Link
    RPC --> T_Exp
    Fetch <--> T_Src
    Classify <--> T_Meta
    Fetch --> Health
    Parser --> Health
    T_Exp --> Modal
    T_Exp --> AggRPC
    AggRPC --> UI
    T_Src --> Banner
```

### 執行技術棧與 `gws` 最小權限
- **Python 執行環境**：於 `ingest/.venv` 建立獨立虛擬環境，優先使用本機 Python 3.12 / 3.13（若僅有已安裝之 `/opt/homebrew/bin/python3.14`，於 Phase 0 驗證 `pypdf`、`pdfplumber`、`keyring`、`httpx`、`rapidfuzz`、`google-genai`、`pyyaml` 皆可正常安裝與執行；無預編譯 wheel 時安裝 `brew install python@3.13`）。
- **Google API 存取**：直接呼叫 `/opt/homebrew/bin/gws` (`v0.22.5`)：
  - `gws-kigo` 與 `gws-py` 均已完成認證；Phase 0 建議將 `gws-kigo` 降權重登為純 `gmail.readonly`（移除多餘的 `drive` 全權限），並於重登後清除 `~/.config/gws-kigo/token_cache.json` 避免殘留舊快取。
  - **限流保護**（實測 12 併發會觸發 `403 rateLimitExceeded`）：每帳號併發上限 `<= 2`，先以 `format=metadata` 抓 `From`/`Subject`/`Date` 過濾，命中已知銀行或發票才抓 `format=full` 與附件，遇 `403`/`429` 採指數退避重試（`2s / 4s / 8s`）。
- **PDF 解密**：使用 Python `keyring` 直接透過 macOS `Security.framework` 存取 Keychain（**禁止**將密碼放進 `security -w <pwd>` 命令列參數），全程於 `io.BytesIO` 記憶體內由 `pypdf`／`pdfplumber` 解密抽取，絕不落盤解密檔。

---

## 4. 已盤點資料來源與解析器矩陣（分 Phase 交付）

以下皆為 2026-12-11 實際唯讀盤點 Kigo（`gws-kigo`）與 PY（`gws-py`）近 65–90 天信箱所驗證：

### 4.1 信用卡帳單與刷卡通知

| Phase | Parser ID | 銀行 / 類型 | 匹配條件（寄件者 / 主旨） | 格式與密碼 Key | 交易角色 |
| :---: | :--- | :--- | :--- | :--- | :--- |
| **P1** | `sinopac_cc_instant` | 永豐 網路消費即時通知 | `CardAuthService@sinopac.com`<br>`永豐銀行信用卡/簽帳金融卡.*消費通知` | 純 HTML 免密碼 | `provisional` |
| **P1** | `sinopac_cc_stmt` | 永豐 信用卡月結帳單 | `ebillservice@newebill.banksinopac.com.tw`<br>`永豐銀行信用卡.*電子帳單` | 加密 PDF（`{owner}_id_upper`） | 月結真相 |
| **P1** | `hsbc_cc_instant` | 滙豐 刷卡消費即時通知 | `noreply@messaging.hsbc.com.tw`<br>`(網路刷卡消費通知\|大筆消費通知\|匯豐卡消費通知)`（排除 `繳款入帳通知`） | 純 HTML 免密碼 | `provisional` |
| **P1** | `taishin_cc_stmt` | 台新 信用卡月結帳單 | `webmaster@bhurecv.taishinbank.com.tw`<br>`台新信用卡電子帳單` | 加密 PDF（`{owner}_taishin_cc`：身分證後2碼＋`MMDD`） | 月結真相 |
| **P2** | `dbs_cc_stmt` | 星展 DBS 信用卡月結帳單 | `eservicetw@dbs.com`<br>`星展銀行.*信用卡電子對帳單` | 加密 PDF（`{owner}_dbs_cc`：身分證後4碼＋`MMDD`） | 月結真相 |
| **P2** | `sc_cc_stmt` | 渣打 信用卡月結帳單 | `scbebill@tw-standardchartered.com.tw`<br>`渣打信用卡.*電子月結單` | 加密 PDF（`{owner}_id_upper`） | 月結真相 |
| **P2** | `cathay_cc_stmt` | 國泰世華 信用卡月結帳單 | `service@pxbillrc01.cathaybk.com.tw`<br>`國泰世華銀行信用卡.*電子帳單` | 加密 PDF（`{owner}_id_upper`） | 月結真相 |
| **P2** | `fubon_cc_local` | 台北富邦 信用卡月結帳單 | 本機/iCloud 資料夾 `Finance-Inbox/{Kigo,PY}/`（PDF 內文含 `台北富邦`） | 加密 PDF（`{owner}_id_upper`）；Gmail `rs@cf.taipeifubon.com.tw` 標 `notified_reminder` 觸發提醒 | 月結真相 |

> **刻意移除 `sinopac_cc_daily`**：永豐已有即時 HTML＋月結 PDF，每日彙整 PDF 完全冗餘，於 V1 直接排除。

### 4.2 銀行活存／綜合月對帳單與轉帳通知

| Phase | Parser ID | 銀行 / 類型 | 匹配條件 | 格式與密碼 Key | 備註 |
| :---: | :--- | :--- | :--- | :--- | :--- |
| **P1** | `sinopac_dawho_tx` | 永豐 DAWHO 即時轉帳 | `mma@sinopac.com` / `DAWHO交易即時訊息通知` | 純 HTML 免密碼 | 過濾自有互轉後入 `provisional` |
| **P1** | `sinopac_bank_stmt` | 永豐 綜合月對帳單 | `ebillservice@newebill.banksinopac.com.tw`<br>`永豐銀行.*電子綜合對帳單` | 加密 PDF（`{owner}_id_upper`） | 分幣別/子帳戶 Checksum；抽活存支出 |
| **P1** | `hsbc_stmt` | 滙豐 綜合電子對帳單 | `HSBC@notification.hsbc.com.tw`<br>`滙豐.*電子對帳單` | 加密 PDF（`{owner}_hsbc_stmt`：`DDMMYY`＋身分證前6碼） | 同檔可能同時含活存與信用卡區塊，採多子帳戶 Checksum |
| **P1** | `sc_bank_stmt` | 渣打 綜合月結單 | `scbebill@tw-standardchartered.com.tw`<br>`渣打銀行.*綜合月結單` | 加密 PDF（`{owner}_id_upper`；PY 已有，Kigo 開通即自動） | 分帳戶 Checksum；抽活存支出 |
| **P1** | `sc_transfer_tx` | 渣打 網銀台幣轉帳通知 | `SCBTW.TW@sc.com`<br>`渣打銀行網路銀行【台幣存款轉帳】` | 純 HTML 免密碼 | 過濾自有互轉後入 `provisional` |
| **P2** | `taishin_bank_stmt` | 台新 銀行綜合對帳單 | `webmaster@bhurecv.taishinbank.com.tw`<br>`台新銀行綜合對帳單` | 加密 PDF（`{owner}_id_upper`） | 分帳戶 Checksum；抽活存支出 |
| **P2** | `landbank_bank_stmt` | 土地銀行 數位存款交易明細 | `services@cpmail.landbank.com.tw`<br>`臺灣土地銀行數位存款帳戶交易明細` | 加密 PDF（`{owner}_id_upper`） | 分帳戶 Checksum；抽活存支出 |
| **P2** | `sinopac_autodebit` | 永豐 代扣繳結果通知 | `Service@sinopac.com` / `代扣繳服務扣款結果通知` | 純 HTML 免密碼 | 排除卡費自動扣繳 |

### 4.3 電子發票、固定房貸與排除清單

| Phase | Parser ID | 來源 | 匹配條件 | 處理策略 |
| :---: | :--- | :--- | :--- | :--- |
| **P1** | `mof_einvoice` | 財政部電子發票每月彙整 | `einvoice@einvoice.nat.gov.tw`<br>`消費發票彙整通知` | **未加密 UTF-8 `\|` 分隔檔**（雙方皆已開通）。`M` 表頭列 9 欄（索引 `0=M, 1=載具名, 2=載具號, 3=YYYYMMDD, 4=統編, 5=店名, 6=發票號, 7=總金額, 8=狀態`）；`D` 明細列 4 欄（`0=D, 1=發票號, 2=小計, 3=品項名`）。狀態 `開立` 走雙向對帳；遇 **`作廢` 列**則查既有 `einvoice_id`，若已存在則標記 `metadata.invoice_voided = true` 並提醒覆核。 |
| **P2** | `ctbc_mortgage` | 中信房貸固定週期 ＋ 事件監控 | `config/rules.yaml` 之 `recurring_rules` ＋ `bank.csc@inib.ctbcbank.com`（火險地震險扣款／貸款權益變動） | 每月約定日產生固定房貸（`paid_by: PY`）；抓到火險扣款自動入帳，抓到利率變動標 `notified_reminder` 觸發提醒。PY 他行轉進中信由自有白名單過濾。 |
| **P1** | `excluded_list` | 排除清單 | 證券對帳單（國泰證券／元大證券）、登入通知、反詐騙推播、繳款入帳通知（永豐／滙豐）、繳款提醒（含 `COLM_EMAIL@dfm.taipeifubon.com.tw`）、`noreply@uberegui.com`、公用事業帳單通知（中華電信／台水／台電 e-Bill） | 直接標記 `ingestion_sources.status = 'skipped_excluded'`，零 LLM 成本。 |

---

## 5. Parser 基礎契約（`parsers/base.py`）與 Checksum 規則

### 5.1 資料結構契約
```python
@dataclass(frozen=True)
class ParsedTransaction:
    date: str                   # ISO YYYY-MM-DD（一律取「交易／消費日」）
    posting_date: str | None    # ISO YYYY-MM-DD（入帳日，存於 metadata）
    store_name: str             # NFKC 正規化後店名
    amount: Decimal             # 支出 > 0；刷退／現金回饋折抵 < 0；禁止 == 0
    currency: str               # 'TWD' | 'USD' | 'JPY' | ...
    source_type: str            # 'cc_instant' | 'cc_stmt' | 'bank_tx' | 'bank_stmt' | 'mof_einvoice' | 'recurring'
    bank: str | None            # e.g., '永豐銀行'
    account_or_card_last4: str | None
    einvoice_id: str | None     # 僅 mof_einvoice 填寫
    items: list[dict]           # [{"name": str, "subtotal": float}]
    fx_original: dict | None    # {"currency": "USD", "amount": 20.0}
    raw_category_hint: str | None
    counterparty_account: str | None  # 活存轉帳之轉入帳號（供 Transfer Filter，不寫入 DB）
    counterparty_name: str | None     # 活存轉帳之轉入戶名（供 Transfer Filter，不寫入 DB）
    raw_flags: dict             # {"is_credit_card_payment": bool, "is_installment": str | None, "is_voided": bool}

@dataclass(frozen=True)
class AccountChecksum:
    account_label: str          # e.g., 'TWD活存', '信用卡本期新增', 'USD外幣活存'
    currency: str
    expected_total: Decimal     # 帳單標示之本期新增總額 或 期末餘額
    computed_total: Decimal     # 解析列加總 或 期初 - 原始總支出 + 原始總存入
    tolerance: Decimal          # TWD: Decimal('1'), 非 TWD: Decimal('0.01')
    passed: bool

@dataclass
class StatementResult:
    parser_id: str
    owner: Literal['Kigo', 'PY']
    statement_period: str | None        # 'YYYY-MM'
    transactions: list[ParsedTransaction]
    checksums: list[AccountChecksum]    # 空陣列表示非月結單（即時通知／發票）
    @property
    def checksum_ok(self) -> bool | None:
        return None if not self.checksums else all(c.passed for c in self.checksums)
```

### 5.2 台灣帳單特殊列處理矩陣（消除 Parser 實作歧義）

| 帳單項目 | 是否計入 Checksum | 是否寫入 `expenses` | 備註 |
| :--- | :---: | :---: | :--- |
| 一般消費／當期分期請款（如 `第 2/6 期`） | ✅ | ✅（正數） | `metadata.installment = "2/6"` |
| 國外交易手續費（1.5%） | ✅ | ✅（維持獨立正數列） | 歸類「其他」（`category_id = null`）或規則匹配 |
| 刷退／現金回饋折抵／刷卡金／紅利折抵 | ✅（負數） | ✅（負數） | `metadata.is_refund_or_credit = true` |
| 年費／掛失費／循環息／違約金 | ✅ | ✅（正數） | 屬真實財務支出 |
| 前期未繳餘額／本期已繳款項／自動扣繳入帳 | ❌（不計入「本期新增款項」） | ❌ | 繳卡費本身不是消費 |
| 帳單末段「未到期分期總額彙整表」 | ❌ | ❌ | 僅參考資訊，避免與當期分期重複 |
| 活存月結單之自有互轉／卡費扣款／薪資存入 | ✅（**於 Transfer Filter 前**驗算 `期初 - 總支出 + 總存入 == 期末`） | ❌（於 Checksum 通過後由 Transfer Filter 濾除） | 確保餘額驗算 100% 嚴謹 |

---

## 6. 資安與憑證管理設計

| 敏感資料 | 存放位置 | 權限與保護措施 | 嚴禁事項 |
| :--- | :--- | :--- | :--- |
| Gmail OAuth Token（Kigo / PY） | `~/.config/gws-kigo/` 與 `~/.config/gws-py/` | 雙方皆僅 `gmail.readonly`；OS Keyring 加密；重登若遇 403 須清除對應目錄之 `token_cache.json` | 禁止明碼 `credentials.json`；禁止申請 Drive 寫入權限 |
| 夫妻 PDF 解密密碼 | macOS Keychain（service: `com.kigochen.finance-ingest`） | 透過 Python `keyring`（直呼 Security.framework）於執行期讀取，用完即釋放 | **嚴禁**傳入 `security -w` argv、寫入 repo / `.env` / log / LLM prompt |
| `SUPABASE_SERVICE_ROLE_KEY` / `GEMINI_API_KEY` | macOS Keychain（優先）或 `.env.local`（`chmod 600`） | Python 管線統一以 `SUPABASE_SERVICE_ROLE_KEY` 寫入（因 `ingestion_sources` 與 `expense_source_links` 鎖死 `service_role`） | 禁止 commit 至 Git；禁止暴露於 `NEXT_PUBLIC_*` |
| 帳單原文 / 完整帳號 / 身分證字號 | 僅於本機記憶體解析 | `expenses.metadata` 僅存遮罩後末 4 碼；`counterparty_*` 僅存記憶體供濾轉帳後丟棄 | **嚴禁**將整份 PDF、活存 CSV 原文、完整帳號或身分證送往 Gemini API |

### 送往 Gemini LLM 的最小化去識別化 Payload
僅傳送下列欄位（每批 ≤ 30 筆）：
`{ "tx_id", "date", "store_name", "amount", "currency", "paid_by", "source_hint", "items" }`

### Keychain Account Key 清單（service: `com.kigochen.finance-ingest`）
- 系統密鑰：`supabase_url`、`supabase_service_role_key`、`gemini_api_key`
- Kigo 密碼組：`kigo_id_upper`、`kigo_taishin_cc`、`kigo_dbs_cc`、`kigo_hsbc_stmt`
- PY 密碼組：`py_id_upper`、`py_taishin_cc`、`py_hsbc_stmt`

---

## 7. 資料庫 Schema、Migration 與原子 RPC 設計

### 7.1 盤點之既有 Schema 漂移與一次修齊策略
經金魚審查核對實碼，發現 [setup_dev_schema.sql](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/supabase/setup_dev_schema.sql#L132-L188) 與正式環境存在 4 項致命漂移：① 缺 `dev.expense_categories` 表與 seed；② `dev.expenses` 仍為 V1 結構（缺 `store_name` 等 10 欄）；③ `dev.settlements` 仍為 V1 結構（`receiver`/`date` 而非 `payee`/`settlement_date`）；④ `dev.*` RLS 迴圈漏建 `DELETE` Policy。此外，[20260309_phase2_expenses_v2.sql](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/supabase/migrations/20260309_phase2_expenses_v2.sql#L16-L33) 重建表時漏掉 `is_duplicate`。

**處置**：提供兩支冪等 SQL：
1. `supabase/migrations/20261211_auto_bookkeeping_v3.sql`（套用於 `public` Schema）。
2. `supabase/scripts/sync_dev_schema_v3.sql`（`DROP + 重建` `dev.expense_categories`、`dev.expenses`、`dev.settlements` 為 V2+V3 同構結構、seed 預設分類、補齊全表 `SELECT/INSERT/UPDATE/DELETE` Policy，並執行 PostgREST expose 指令）：
   ```sql
   ALTER ROLE authenticator SET pgrst.db_schemas = 'public, dev';
   NOTIFY pgrst, 'reload config';
   ```

### 7.2 V3 Migration SQL（`public` 與 `dev` 共用核心結構）

```sql
-- 1. 確保 is_duplicate 與 is_dismissed 存在，並動態移除所有舊版 amount >= 0 CHECK 約束
ALTER TABLE expenses
  ADD COLUMN IF NOT EXISTS is_duplicate BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS is_dismissed BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS reconciliation_status TEXT NOT NULL DEFAULT 'none'
    CHECK (reconciliation_status IN ('none', 'provisional', 'reconciled', 'statement_only', 'invoice_only'));

DO $$
DECLARE
  r RECORD;
BEGIN
  FOR r IN
    SELECT conname FROM pg_constraint
    WHERE conrelid = 'expenses'::regclass
      AND contype = 'c'
      AND pg_get_constraintdef(oid) ILIKE '%amount%'
  LOOP
    EXECUTE format('ALTER TABLE expenses DROP CONSTRAINT IF EXISTS %I', r.conname);
  END LOOP;
END $$;

ALTER TABLE expenses
  ADD CONSTRAINT expenses_amount_nonzero CHECK (amount <> 0),
  ADD CONSTRAINT expenses_paid_by_valid CHECK (paid_by IN ('Kigo', 'PY')),
  ADD CONSTRAINT expenses_einvoice_nonempty CHECK (einvoice_id IS NULL OR einvoice_id <> '');

CREATE INDEX IF NOT EXISTS idx_expenses_duplicate ON expenses(is_duplicate);
CREATE INDEX IF NOT EXISTS idx_expenses_dismissed ON expenses(is_dismissed);
CREATE INDEX IF NOT EXISTS idx_expenses_reconciliation_status ON expenses(reconciliation_status);
CREATE INDEX IF NOT EXISTS idx_expenses_date_amount_payer ON expenses(date, amount, paid_by);

-- 2. 來源處理紀錄表（鎖定僅 service_role 可讀寫，前端 anon 無法存取）
CREATE TABLE IF NOT EXISTS ingestion_sources (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    channel TEXT NOT NULL CHECK (channel IN ('gmail', 'local_folder', 'recurring')),
    owner TEXT NOT NULL CHECK (owner IN ('Kigo', 'PY')),
    external_id TEXT NOT NULL,                 -- Gmail message_id / 本地檔路徑或 recurring key
    attachment_index INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT,                         -- 檔案 SHA-256（防同檔重丟本地資料夾）
    parser_id TEXT NOT NULL,
    source_date TIMESTAMPTZ,
    subject_or_filename TEXT,
    status TEXT NOT NULL CHECK (status IN (
        'processed', 'skipped_excluded', 'skipped_transfer', 'skipped_duplicate',
        'notified_reminder', 'needs_password', 'checksum_mismatch', 'failed'
    )),
    parsed_count INTEGER NOT NULL DEFAULT 0,
    inserted_count INTEGER NOT NULL DEFAULT 0,
    reconciled_count INTEGER NOT NULL DEFAULT 0,
    checksum_ok BOOLEAN,
    checksum_details JSONB DEFAULT '[]'::jsonb, -- 多子帳戶/多幣別驗算明細
    error_message TEXT,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (channel, owner, external_id, attachment_index)
);

CREATE INDEX IF NOT EXISTS idx_ingestion_sources_status ON ingestion_sources(status);
CREATE INDEX IF NOT EXISTS idx_ingestion_sources_owner_hash ON ingestion_sources(owner, content_hash);

-- 3. 跨來源指紋關聯表（解決即時通知 + 月結單 + 電子發票合併後的永久冪等）
CREATE TABLE IF NOT EXISTS expense_source_links (
    source_fingerprint TEXT PRIMARY KEY,
    expense_id UUID NOT NULL REFERENCES expenses(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL,
    source_id UUID REFERENCES ingestion_sources(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_expense_source_links_expense_id ON expense_source_links(expense_id);

-- 4. 嚴格鎖定中繼表 RLS（不開任何 anon/authenticated policy，僅 service_role 可存取）
ALTER TABLE ingestion_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE expense_source_links ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON ingestion_sources FROM anon, authenticated;
REVOKE ALL ON expense_source_links FROM anon, authenticated;

-- 5. PostgreSQL 聚合 RPC：消除 PostgREST 1,000 列上限造成夫妻結算靜默算錯
CREATE OR REPLACE FUNCTION get_split_settlement_summary(
    p_project_label TEXT DEFAULT NULL,
    p_goal_id UUID DEFAULT NULL
) RETURNS TABLE (
    py_credit NUMERIC,
    py_debit NUMERIC,
    settled_by_py NUMERIC,
    settled_by_kigo NUMERIC
) LANGUAGE sql STABLE AS $$
  WITH exp_agg AS (
    SELECT
      COALESCE(SUM(CASE
        WHEN UPPER(paid_by) = 'PY' AND UPPER(paid_for) = 'KIGO' THEN amount
        WHEN UPPER(paid_by) = 'PY' AND UPPER(paid_for) = 'BOTH' THEN amount * 0.5
        ELSE 0 END), 0) AS py_credit,
      COALESCE(SUM(CASE
        WHEN UPPER(paid_by) = 'KIGO' AND UPPER(paid_for) = 'PY' THEN amount
        WHEN UPPER(paid_by) = 'KIGO' AND UPPER(paid_for) = 'BOTH' THEN amount * 0.5
        ELSE 0 END), 0) AS py_debit
    FROM expenses
    WHERE is_reviewed = TRUE AND is_dismissed = FALSE
  ),
  setl_agg AS (
    SELECT
      COALESCE(SUM(CASE WHEN UPPER(payer) = 'PY' THEN amount ELSE 0 END), 0) AS settled_by_py,
      COALESCE(SUM(CASE WHEN UPPER(payer) = 'KIGO' THEN amount ELSE 0 END), 0) AS settled_by_kigo
    FROM settlements
    WHERE (p_project_label IS NULL OR p_project_label = 'all' OR project_label = p_project_label)
      AND (p_goal_id IS NULL OR goal_id = p_goal_id)
  )
  SELECT e.py_credit, e.py_debit, s.settled_by_py, s.settled_by_kigo
  FROM exp_agg e CROSS JOIN setl_agg s;
$$;

-- 6. 單一來源原子寫入 RPC（僅供 service_role 呼叫）
CREATE OR REPLACE FUNCTION ingest_source_batch(
    p_source JSONB,
    p_inserts JSONB,
    p_reconciles JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE
  v_source_id UUID;
  v_item JSONB;
  v_exp_id UUID;
  v_inserted INT := 0;
  v_reconciled INT := 0;
BEGIN
  -- 1. Upsert ingestion_sources 紀錄（支援 --reprocess-failed 覆寫原列）
  INSERT INTO ingestion_sources (
    channel, owner, external_id, attachment_index, content_hash, parser_id,
    source_date, subject_or_filename, status, parsed_count, checksum_ok, checksum_details, error_message, processed_at
  ) VALUES (
    p_source->>'channel', p_source->>'owner', p_source->>'external_id',
    COALESCE((p_source->>'attachment_index')::INT, 0), p_source->>'content_hash', p_source->>'parser_id',
    (p_source->>'source_date')::TIMESTAMPTZ, p_source->>'subject_or_filename', p_source->>'status',
    COALESCE((p_source->>'parsed_count')::INT, 0), (p_source->>'checksum_ok')::BOOLEAN,
    COALESCE(p_source->'checksum_details', '[]'::jsonb), p_source->>'error_message', NOW()
  )
  ON CONFLICT (channel, owner, external_id, attachment_index) DO UPDATE SET
    content_hash = EXCLUDED.content_hash,
    status = EXCLUDED.status,
    parsed_count = EXCLUDED.parsed_count,
    checksum_ok = EXCLUDED.checksum_ok,
    checksum_details = EXCLUDED.checksum_details,
    error_message = EXCLUDED.error_message,
    processed_at = NOW()
  RETURNING id INTO v_source_id;

  -- 2. 寫入新交易（依 expense_source_links 與 einvoice_id 冪等略過已存在者）
  FOR v_item IN SELECT * FROM jsonb_array_elements(COALESCE(p_inserts, '[]'::jsonb)) LOOP
    IF EXISTS (SELECT 1 FROM expense_source_links WHERE source_fingerprint = v_item->>'source_fingerprint') THEN
      CONTINUE;
    END IF;
    IF (v_item->>'einvoice_id') IS NOT NULL AND EXISTS (SELECT 1 FROM expenses WHERE einvoice_id = v_item->>'einvoice_id') THEN
      CONTINUE;
    END IF;

    INSERT INTO expenses (
      date, store_name, amount, currency, category_id, project_label, goal_id,
      paid_by, paid_for, is_reviewed, is_automated, is_duplicate, einvoice_id,
      reconciliation_status, metadata
    ) VALUES (
      (v_item->>'date')::DATE, v_item->>'store_name', (v_item->>'amount')::NUMERIC,
      COALESCE(v_item->>'currency', 'TWD'), NULLIF(v_item->>'category_id', '')::UUID,
      COALESCE(v_item->>'project_label', 'general'), NULLIF(v_item->>'goal_id', '')::UUID,
      v_item->>'paid_by', COALESCE(v_item->>'paid_for', 'Both'),
      FALSE, TRUE, COALESCE((v_item->>'is_duplicate')::BOOLEAN, FALSE),
      NULLIF(v_item->>'einvoice_id', ''), COALESCE(v_item->>'reconciliation_status', 'none'),
      COALESCE(v_item->'metadata', '{}'::jsonb)
    ) RETURNING id INTO v_exp_id;

    INSERT INTO expense_source_links (source_fingerprint, expense_id, source_type, source_id)
    VALUES (v_item->>'source_fingerprint', v_exp_id, v_item->>'source_type', v_source_id)
    ON CONFLICT (source_fingerprint) DO NOTHING;

    v_inserted := v_inserted + 1;
  END LOOP;

  -- 3. 局部更新既有列（不覆蓋使用者已填之 category_id / paid_for / goal_id）
  FOR v_item IN SELECT * FROM jsonb_array_elements(COALESCE(p_reconciles, '[]'::jsonb)) LOOP
    IF EXISTS (SELECT 1 FROM expense_source_links WHERE source_fingerprint = v_item->>'source_fingerprint') THEN
      CONTINUE;
    END IF;

    v_exp_id := (v_item->>'target_expense_id')::UUID;
    UPDATE expenses SET
      amount = COALESCE((v_item->>'new_amount')::NUMERIC, amount),
      einvoice_id = COALESCE(NULLIF(v_item->>'einvoice_id', ''), einvoice_id),
      reconciliation_status = COALESCE(v_item->>'new_status', reconciliation_status),
      category_id = CASE WHEN is_reviewed = FALSE AND NULLIF(v_item->>'suggested_category_id', '') IS NOT NULL
                         THEN (v_item->>'suggested_category_id')::UUID ELSE category_id END,
      metadata = COALESCE(metadata, '{}'::jsonb) || COALESCE(v_item->'metadata_patch', '{}'::jsonb),
      updated_at = NOW()
    WHERE id = v_exp_id;

    INSERT INTO expense_source_links (source_fingerprint, expense_id, source_type, source_id)
    VALUES (v_item->>'source_fingerprint', v_exp_id, v_item->>'source_type', v_source_id)
    ON CONFLICT (source_fingerprint) DO NOTHING;

    v_reconciled := v_reconciled + 1;
  END LOOP;

  UPDATE ingestion_sources
  SET inserted_count = v_inserted, reconciled_count = v_reconciled
  WHERE id = v_source_id;

  RETURN jsonb_build_object('source_id', v_source_id, 'inserted', v_inserted, 'reconciled', v_reconciled);
END;
$$;
REVOKE ALL ON FUNCTION ingest_source_batch(JSONB, JSONB, JSONB) FROM anon, authenticated;
```

---

## 8. 雙向混合對帳、指紋公式與過濾規則

### 8.1 確切 `source_fingerprint` 公式
```text
v1:{parser_id}:{owner}:{period_or_ext}:{date}:{amount_cents}:{norm_store_hash8}:{seq_index}
```
- `amount_cents`：`int(round(amount * 100))`（保留正負號）。
- `norm_store`：`unicodedata.normalize("NFKC", store_name).lower()`，去空白與全半形標點；`norm_store_hash8 = sha256(norm_store)[:8]`。
- `seq_index`：同一份帳單／檔案內相同 `(date, amount_cents, norm_store_hash8)` 依文件原始出現順序編號 `0, 1, ...`（同日買兩杯同價星巴克不會相撞）。
- 固定週期規則：`v1:recurring:{rule_id}:{owner}:{YYYY-MM}`。

### 8.2 嚴格處理順序（消除亂序重複）
每次執行先撈出待處理來源，強制依 **`(source_date ASC, source_priority ASC)`** 排序處理：
1. `provisional`（即時刷卡／DAWHO／渣打轉帳）
2. `cc_stmt` / `bank_stmt`（月結真相）
3. `mof_einvoice`（電子發票彙整）
4. `recurring`（固定週期房貸）

### 8.3 雙向狀態機與配對契約（與 `einvoice_id` 解耦）

| 進場來源 | 查詢目標（`is_dismissed = false`） | 精準配對條件（皆須 `sign(a) == sign(b)`） | 動作與新 `reconciliation_status` |
| :--- | :--- | :--- | :--- |
| **`provisional`**（即時／轉帳） | 同 `paid_by` 之 `reconciled` 或 `statement_only` | 若已被月結單涵蓋（同銀行、日差 ≤ 5 天、台幣一致或外幣容差內＋`token_set_ratio >= 60`） | 僅寫入 `expense_source_links` 關聯既有關聯列，不重複建列；否則新建 `provisional` |
| **`cc_stmt`**（信用卡月結真相） | 同 `paid_by` 之 **`provisional` 與 `invoice_only`**（1-to-1 消耗配對） | 同銀行（若目標為 `provisional`）＋日差 ≤ 5 天（對 `invoice_only` 為 ≤ 3 天）＋（台幣差 `<= 1` **或** 外幣 `abs(diff) <= max(50, 0.05 * abs(stmt))` 且 `rapidfuzz.fuzz.token_set_ratio >= 60`） | **命中 `provisional` 或 `invoice_only`**：就地升級為 **`reconciled`**，保留既有 `einvoice_id`／`items[]`。若目標原為 `is_reviewed = false` 則更新為實付金額；若原已 `is_reviewed = true` 且外幣匯差 `> 1`，**不把原列退回未確認**，改新增一筆獨立「`匯差調整`」差額列（保留原核帳金額不動）。<br>**未命中**：新建 **`statement_only`**。 |
| **`bank_stmt`**（活存月結真相） | 同 `paid_by` 之 `provisional`（`sinopac_dawho_tx` / `sc_transfer_tx`） | 同銀行＋日差 ≤ 2 天＋金額一致 | 命中升級 **`reconciled`**；未命中新建 **`statement_only`** |
| **`mof_einvoice`**（`開立`） | 1. 先查同 `paid_by` 之 `provisional` / `statement_only` / `reconciled`（`einvoice_id IS NULL`）<br>2. 未命中再軟查**另一半** | 日差 ≤ 3 天 ＋ **金額完全一致** ＋ 店名正規化或別名表命中（`token_set_ratio >= 60`） | **同人命中**：就地填入 `einvoice_id` 與 `metadata.items[]`，**維持原 `reconciliation_status` 不變**（讓 `provisional` 月底仍可被月結單升為 `reconciled`！）；若 `is_reviewed = false` 則以品項重跑分類。<br>**跨人軟命中**：新建 `invoice_only` 並標 `is_duplicate = true` + `metadata.duplicate_of_id` 交人工確認。<br>**皆未命中**：新建 **`invoice_only`**（現金／行動支付）。 |
| **`mof_einvoice`**（`作廢`） | 查既有 `einvoice_id` | 精準相等 | 不新建列；標記既有列 `metadata.invoice_voided = true`，交人工於收件匣覆核 |

- **多候選平手排序**：依 `(abs(date_diff), abs(amount_diff), -token_set_ratio)` 升冪取最優 1 筆消耗配對。
- **低信心疑似重複（防線 4）**：若金額一致、日差 ≤ 2 天但 `token_set_ratio < 60`（例如 `ECPAY*XXXX` 對發票實際店名），不強制合併，照常寫入並標記 `is_duplicate = true`、`metadata.duplicate_of_id`。
- **部分退款（Partial Refund）**：因強制 `sign(a) == sign(b)`，所有刷退／折抵皆獨立為負數列，絕不覆寫原消費。

### 8.4 自有互轉與非支出過濾（於 Checksum 通過後執行）
命中下列任一即濾除（不寫入 `expenses`）：
1. 轉入帳號命中 `accounts.yaml` 夫妻自有帳號白名單（含 Kigo 永豐／台新／渣打／滙豐／國泰；PY 永豐／渣打／土地銀行／滙豐／**中國信託房貸扣款戶**），或轉入戶名命中遮罩本人／配偶姓名。
2. 摘要命中卡費繳款關鍵字（`信用卡費`、`卡費`、`信用卡自動扣繳`、`繳納信用卡款`）或轉入各銀行卡費虛擬帳號。
3. 摘要命中證券／投資交割（`證券交割`、`國泰證券`、`元大證券`、`複委託`）。

---

## 9. 分類（`category_id`）、目標（`goal_id`）與 `paid_for` 預測引擎

依金魚審查簡化為**高效兩層架構**（月成本 < NT\$1，徹底移除易被綜合電商污染的 Tier 1 統計鎖死）：

1. **Layer 1 — `config/rules.yaml` 決定性規則覆寫**：
   - 收斂既有 [src/components/expenses/utils.tsx](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/src/components/expenses/utils.tsx#L16-L43) 的 20 條商家關鍵字＋夫妻明確規則（如個人 SaaS → `paid_for: Kigo`、中信房貸 → `paid_for: Both`、特定裝修商家 → 對應 `goal_name`）。
   - 依規則順序由上而下首條命中；查無對應 `category_name` 或 `goal_name` 時安全降級為 `null`，絕不自動建類。
2. **Layer 2 — Gemini 批次分類器（附動態歷史 Few-Shot）**：
   - 模型由 `INGEST_GEMINI_MODEL` 控制（預設 `gemini-2.5-flash`），每批 ≤ 30 筆。
   - 查詢近 180 天 `is_reviewed = true` 且**排除 `multi_category_merchants`**（蝦皮／Momo／PChome／全聯／Costco／7-11／LINE Pay）的 Top 50 常見 `(store_name -> category, paid_for, goal_name)`，連同即時 `expense_categories` 與 `goals (id, name)` 清單注入 System Prompt。
   - **目標欄位對齊實碼**：若命中某筆 `goal` → 寫入 `goal_id = <uuid>`、`project_label = 'goal'`；否則 `goal_id = null`、`project_label = 'general'`（廢棄 `project_label = 'new_home'`）。
   - **降級保護**：API 失敗或幻覺未知分類時安全 fallback 為 `category_id = null`、`paid_for = 'Both'`、`goal_id = null`、`project_label = 'general'`，不阻斷入帳。

---

## 10. `PyKigoFinanceDashboard` 前端與 Server Actions 必改清單（核對實碼）

| 檔案路徑 | 實碼現況缺陷 | 確切修改規格 |
| :--- | :--- | :--- |
| [src/components/expenses/ExpenseGroups.tsx](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/src/components/expenses/ExpenseGroups.tsx#L43-L547) | 1. L145 寫死 `-NT$ {item.amount}` 遇負數變 **`-NT$ -500`**<br>2. 未顯示 `DUP` 徽章、來源銀行、待對帳標籤、發票 `items[]`<br>3. `showUnconfirmedOnly` 仍套用當月日期篩選會藏掉上月帳單<br>4. L305-308 選日常會把 `'general'` 傳進 UUID `goal_id` | 1. 抽出共用 `formatSignedTwd(amount)`：負數顯示翡翠綠 `+NT$ ${Math.abs(amount).toLocaleString()}` ＋ `刷退/回饋` 徽章。<br>2. `ExpenseItemCard` 補上紅色 `DUP` 徽章、`metadata.bank` 來源標籤、`provisional` 待對帳標籤、可展開 `metadata.items[]`。<br>3. `showUnconfirmedOnly === true` 時不傳 `startDate`/`endDate`。<br>4. 修正 `'general'` 改設 `project_label='general', goal_id=undefined`。 |
| [src/app/expenses/page.tsx](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/src/app/expenses/page.tsx#L282-L420) & [src/hooks/useExpenses.ts](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/src/hooks/useExpenses.ts#L124-L176) | 1. `page.tsx:364` 日常支出拿 `limit: 24` 且未濾 `is_reviewed` 的清單計算<br>2. `unreviewed` 未在 `loadData()` 刷新且主頁無徽章<br>3. 年份下拉寫死 `[2024, 2025, 2026]` | 1. 日常支出金額改用 `getExpenseStats`（已濾 `is_reviewed=true`、無 24 筆截斷）。<br>2. `loadData()` 同步刷新 `unreviewed` 筆數，在「管理交易明細」按鈕顯示待確認紅點數字。<br>3. 年份改動態範圍 `[2024 .. currentYear + 1]`；使用共用 `formatSignedTwd`。 |
| [src/app/actions/expenses.ts](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/src/app/actions/expenses.ts#L175-L760) | 1. `getSplitSettlement` (L311) 無分頁撈全表，>1000 筆必算錯<br>2. `createExpenses` (L452) 有 `Math.max(0, ...)`、`processAIImport` (L504) 有 `Math.abs`<br>3. `createExpense`/`updateExpense` 未攔截 `amount === 0`<br>4. `getExpenseStats` (L749) 負 `prevTotal` 百分比反號<br>5. `cleanUnreviewedExpenses` (L216) 硬刪會與 `ingestion_sources` 脫節 | 1. `getSplitSettlement` 改呼叫 DB RPC `get_split_settlement_summary`。<br>2. 移除 `Math.max(0, ...)` 與 `Math.abs(...)`，`createExpense`/`updateExpense` 加入 `amount === 0` 錯誤提示。<br>3. `getExpenseStats` 改用 `Math.abs(prevTotal)` 並濾除 `is_dismissed = true`。<br>4. `deleteExpense` / `cleanUnreviewedExpenses` 對 `is_automated = true` 改為軟忽略（`is_dismissed = true`），保留冪等軌跡。 |
| [src/components/expenses/ExpenseCategoryChart.tsx](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/src/components/expenses/ExpenseCategoryChart.tsx#L37-L124) | 負數類別會弄壞 `<Pie>`，且全負數月若過濾後無資料會誤顯示「無分類數據」 | 分開計算 `pieData = data.filter(d => d.amount > 0)`（供 `<Pie>` 與百分比分母）與 `netTotal`（所有類別含負數總和）；全負數月仍顯示淨折抵卡片而不顯示空狀態。 |
| [SettlementSummary.tsx](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/src/components/expenses/SettlementSummary.tsx#L76)、[StatCard.tsx](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/src/components/expenses/StatCard.tsx#L67)、[ExpenseModals.tsx](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/src/components/expenses/ExpenseModals.tsx#L280)、[goals.ts](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/src/app/actions/goals.ts#L80) | 負數格式 `$-500`、進度條缺 `Math.max(0, ...)` 下限、`ExpenseModals` 未攔截 `0` | 統一 `formatSignedTwd`、補 `Math.max(0, Math.min(progress, 100))`、`ExpenseModals` 攔截 `Number(amount) === 0`。 |
| [src/types/expenses.ts](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/src/types/expenses.ts#L1-L19) & 孤兒檔清理 | 缺少 `is_dismissed`、`reconciliation_status` 與 `ExpenseMetadata` 型別；舊孤兒檔易混淆 | 補齊型別定義；於 Phase 0 清理或標記棄用未掛載的 `ReviewItem.tsx`、`ai-inbox.ts`、`einvoice.ts`。 |
| [.gitignore](file:///Users/kigochen/Documents/PyKigoFinanceDashboard/.gitignore) | 未忽略 Python 虛擬環境與帳號設定檔 | 補入 `ingest/.venv/`、`ingest/config/accounts.yaml`、`**/__pycache__/`、`*.pyc`。 |

---

## 11. 專案結構、CLI 契約與 `launchd` 維運硬化

### 11.1 模組結構（高階分層）
```text
PyKigoFinanceDashboard/
├── docs/designs/auto-bookkeeping-pipeline.md
├── supabase/
│   ├── migrations/20261211_auto_bookkeeping_v3.sql
│   └── scripts/sync_dev_schema_v3.sql
└── ingest/
    ├── pyproject.toml
    ├── config/
    │   ├── accounts.example.yaml   # 見附錄 A
    │   └── rules.yaml              # 見附錄 B
    ├── src/finance_ingest/
    │   ├── cli.py                  # setup-keychain / audit-gmail / run / status / replay
    │   ├── keychain.py             # Python keyring 封裝（區分 locked vs missing）
    │   ├── gws_client.py           # Throttled gws CLI（<=2 workers, backoff, 分頁）
    │   ├── parsers/                # Phase 1: base, mof_einvoice, sinopac, hsbc, taishin, sc; Phase 2: dbs, cathay, landbank, fubon, ctbc
    │   ├── transfer_filter.py      # 自有互轉／卡費／證券過濾
    │   ├── reconciler.py           # 嚴格排序＋雙向狀態機＋source_fingerprint
    │   ├── classifier.py           # rules.yaml + Gemini Few-Shot 批次分類
    │   ├── supabase_repo.py        # PostgREST RPC (dev/public, SERVICE_ROLE_KEY)
    │   └── health.py               # health.json + osascript 告警
    ├── launchd/com.kigochen.finance-ingest.plist.template
    └── tests/                      # pytest 去識別化單元測試（無真實個資）
```

### 11.2 統一 CLI 子指令與錯誤處理契約
```bash
finance-ingest setup-keychain --owner kigo|py|system       # 互動隱藏輸入寫入 Keychain
finance-ingest audit-gmail --owner kigo|py --days 65       # 唯讀盤點寄件者與附件
finance-ingest run --schema dev|public --owner all|kigo|py [--since YYYY-MM-DD] [--dry-run] [--with-llm] [--reprocess-failed]
finance-ingest run --schema dev|public --source-id <UUID> --allow-checksum-mismatch   # 僅允許單筆指定放行
finance-ingest status --schema dev|public                  # 印出近 30 天各來源狀態、異常與水位線
finance-ingest replay --schema dev|public --source-id <UUID>  # 僅回滾未確認 (is_reviewed=false) 列後重跑
```
- **`--dry-run` 契約**：不寫入 DB、不寫 `health.json`、不發系統通知、**不打 Gemini API**（除非額外帶 `--with-llm`）。
- **錯誤隔離與 Exit Code**：每個 `(owner, channel)` 與每封信件獨立 `try/except` 隔離；`0`＝全部成功（含搶鎖跳過）、`1`＝部分來源失敗／鎖屏跳過、`2`＝致命設定錯誤。
- **動態水位線**：未指定 `--since` 時，查詢 `ingestion_sources` 各 `(channel, owner)` 最後成功時間 `max(source_date)`，取 `min(now - 14d, last_ok - 7d)`（上限 90 天），徹底防範出國 > 14 天漏單。

### 11.3 `launchd` 硬化規格（Phase 2 啟用）
- **鎖檔與環境**：鎖檔置於 `~/Library/Caches/finance-ingest/ingest.lock`（非阻塞 `fcntl.flock(LOCK_EX | LOCK_NB)`，搶不到記錄 `skipped_locked` 並 exit 0）；`plist` 明確設定 `EnvironmentVariables.PATH` 含 `/opt/homebrew/bin` 與絕對路徑 `gws`。
- **Keychain 鎖屏防呆**：捕獲 macOS `errSecInteractionNotAllowed (-25308)` 時標記為暫時性 `keychain_locked`（**不落盤 `needs_password`**），待下次解鎖排程自動補跑。
- **`health.json` Schema**（`~/Library/Logs/finance-ingest/health.json`）：
  `{ "last_run_at", "status": "ok|partial_failure|auth_error|skipped_locked|fatal", "gws_auth_ok": {"kigo": bool, "py": bool}, "keychain_locked": bool, "sources_processed": int, "expenses_inserted": int, "expenses_reconciled": int, "failures": [...] }`
- **通知觸發條件**：① `gws` 認證失敗／`needs_password`／`checksum_mismatch`；② 無附件帳單通知（富邦卡／國泰活存）或中信利率變動通知；③ 本次執行至少處理 1 份 `*_stmt` 月結單且 `expenses_inserted >= 1`。

---

## 12. 分階段實作與驗收計畫（Thin Vertical Slice）

### Phase 0：地基修補與雙 Schema 對齊
- ✅ 已完成：`gws-kigo` 與 `gws-py` 雙 Profile 認證與夫妻雙方 90 天 Gmail 盤點（建議將 `gws-kigo` 降回純 `gmail.readonly`）。
- 套用 `20261211_auto_bookkeeping_v3.sql`（`public`）與 `sync_dev_schema_v3.sql`（`dev`），驗證 PostgREST `Accept-Profile: dev` 讀寫與 `get_split_settlement_summary` RPC 正常。
- 完成第 10 節前端與 Server Actions 修正（`ExpenseGroups.tsx`、`page.tsx`、`useExpenses.ts`、`ExpenseCategoryChart.tsx`、`expenses.ts` 等）、清理孤兒檔、更新 `.gitignore`。
- **驗收**：`npm run build` 與 `npm run lint` 通過；在 `dev` schema 手動建立負數刷退與 0 元驗證皆符合預期，分帳與圓餅圖無異常。

### Phase 1：V1 雙人薄垂直切片（Kigo + PY 同步上線）
- 實作核心管線（`keychain`、`gws_client`、`transfer_filter`、`reconciler`、`classifier`、`supabase_repo`、`cli`）＋ **7 支主力 Parser**：
  1. `mof_einvoice`（雙人發票＋品項明細）
  2. `sinopac`（永豐即時刷卡＋永豐信用卡月結＋DAWHO 轉帳＋永豐綜合月結）
  3. `hsbc`（滙豐即時刷卡＋滙豐綜合月對帳單）
  4. `taishin`（台新信用卡月結）
  5. `sc`（渣打綜合月結＋渣打網銀轉帳）
- 以去識別化合成 fixtures 跑通全套 `pytest`（覆蓋每支 parser、Checksum、互轉過濾、雙向亂序對帳、外幣匯差、跨人載具、負項結算、RPC 冪等重跑）。
- 在 `--schema dev` 對 Kigo + PY 最近 60 天真實信件跑 `--dry-run` → 真實寫入 `dev` → 夫妻於 `/expenses` 實際核對並驗收 **Checksum 100% 通過、互轉 0 誤入、分帳正確** → 切入 `--schema public`。

### Phase 2：長尾銀行、本地/iCloud 資料夾、中信房貸與 `launchd` 排程
- 依 Phase 1 實跑 1 個月後的真實需求補齊：星展卡（`dbs`）、國泰卡（`cathay`）、渣打卡（`sc_cc_stmt`）、台新綜合（`taishin_bank_stmt`）、土地銀行（`landbank`）、富邦本地/iCloud PDF（`fubon`）、中信房貸 `recurring_rules`＋事件監控（`ctbc`）。
- 啟用 `com.kigochen.finance-ingest.plist`（每日 2 次）並於 `/expenses` 頂部加入管線異常提醒列（選配）。

---

## 附錄 A：`ingest/config/accounts.example.yaml` Schema
```yaml
schema_version: 1
owners:
  Kigo:
    gws_config_dir: "~/.config/gws-kigo"
    local_inbox_dir: "~/Library/Mobile Documents/com~apple~CloudDocs/Finance-Inbox/Kigo"
    keychain_keys:
      id_upper: "kigo_id_upper"
      taishin_cc: "kigo_taishin_cc"
      dbs_cc: "kigo_dbs_cc"
      hsbc_stmt: "kigo_hsbc_stmt"
    own_accounts:
      - { bank_code: "807", last4: "0000", label: "永豐DAWHO" }
      - { bank_code: "812", last4: "0000", label: "台新" }
      - { bank_code: "052", last4: "0000", label: "渣打" }
      - { bank_code: "081", last4: "0000", label: "滙豐" }
      - { bank_code: "013", last4: "0000", label: "國泰世華" }
    masked_names: ["陳○緁", "陳*緁"]
  PY:
    gws_config_dir: "~/.config/gws-py"
    local_inbox_dir: "~/Library/Mobile Documents/com~apple~CloudDocs/Finance-Inbox/PY"
    keychain_keys:
      id_upper: "py_id_upper"
      taishin_cc: "py_taishin_cc"
      hsbc_stmt: "py_hsbc_stmt"
    own_accounts:
      - { bank_code: "807", last4: "0000", label: "永豐DAWHO" }
      - { bank_code: "052", last4: "0000", label: "渣打" }
      - { bank_code: "005", last4: "0000", label: "土地銀行" }
      - { bank_code: "081", last4: "0000", label: "滙豐" }
      - { bank_code: "822", last4: "0000", label: "中國信託房貸戶" }
    masked_names: ["高○憶", "高*憶"]
```

## 附錄 B：`ingest/config/rules.yaml` Schema
```yaml
schema_version: 1
store_aliases:
  "統一超商": "7-eleven"
  "全家便利商店": "全家"
  "全聯實業": "全聯"
  "好市多": "costco"
multi_category_merchants:
  - "蝦皮"
  - "momo"
  - "pchome"
  - "全聯"
  - "costco"
  - "7-eleven"
  - "line pay"
classification_rules:           # 由上而下首條命中；match_items=true 時亦檢查發票品項
  - { pattern: "幫寶適|卡多摩|丁丁藥局|尿布|奶粉", match_items: true, category: "育兒用品", paid_for: "Both" }
  - { pattern: "中華電信|台灣自來水|台灣電力|台電|欣中", match_items: false, category: "水電瓦斯", paid_for: "Both" }
  - { pattern: "anthropic|google cloud|openai|cursor", match_items: false, category: null, paid_for: "Kigo" }
  - { pattern: "宜家|ikea|特力屋", match_items: false, category: "軟裝家具", paid_for: "Both" }
recurring_rules:                # Phase 2 啟用；day_of_month 遇小月自動夾緊至月底
  - id: "ctbc_mortgage"
    enabled: false              # 填入實際扣款日與金額後改 true
    owner: "PY"
    paid_for: "Both"
    day_of_month: 15
    store_name: "中國信託房貸月付"
    amount: 0
    category: null
    start_month: "2026-12"
```
