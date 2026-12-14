# PyKigo Finance Dashboard

🌐 **Language / 語言**: **繁體中文** | [English](README_en.md)

一個為家庭量身打造的財務戰情室，旨在提供多維度的資產解析與即時 AI 財務洞察。

## 🌟 主要功能

- **互動式財務圖表**：
  - 支援點擊過濾功能。點擊圓餅圖區塊（幣別、資產類型、成員）可即時連動所有圖表。
  - 總資產成長趨勢圖支援堆疊顯示，可觀察特定分類在不同月份的比例變化。
- **AI 財務洞察 (Gemini API)**：
  - 自動讀取當前資產分佈並產生專業財務總結。
  - **回饋機制**：使用者可對 AI 總結提供修正建議，AI 會學習過往回饋進行優化。
- **資產管理與結算 Wizard**：
  - 季度/月份資產快速結算，支援動態新增/移除資產帳戶。
  - 整合台股、美股、日股與匯率即時更新。
- **目標追蹤 (Financial Goals)**：
  - 設定財務目標並關聯特定資產，即時追蹤存錢與獲利進度。
  - **完整管理 (CRUD)**：支援由 UI 直接新增、編輯與刪除目標及關聯資產。
  - 支援「近期大筆開銷」與「長期理財規劃」兩種目標分類。
- **AI 自動化記帳與 分帳結算 模組 (V2.0)**： [NEW]
  - **AI 收件匣 (AI Inbox)**：支援電子載具截圖、PDF 帳單與 LINE 文字批次匯入。Gemini 自動解析內容並實作**智慧去重 (Deduplication)** 與類別建議。
  - **分帳墊付與部分結算**：精確追蹤成員間（PY, Kigo, Both）的代墊款項。提供「淨負債」即時計算、歷史結算紀錄查詢與彈性的部分結算功能。
  - **多帳本/目標連動**：支援「一般帳務」、「新家裝修」等分帳模式，並可將支出直接關聯至財務目標，實時反應預算消耗進度。
  - **可收合式高效 UI**：針對行動端優化的可收合清單設計，確保高頻次核對與報表分析的視覺平衡。
- **行動版介面優化 (Mobile-First Optimization)**：
  - **底部導覽列**：專為手機設計的固定式選單（首頁、目標、結算、報告、策略），支援單手操作。
  - **置頂篩選橫幅**：Dashboard 的互動式篩選橫幅在手機上會自動置頂，方便在滾動查看圖表時隨時清除篩選。
  - **雙端混合佈局 (Strategy Page)**：
    - **電腦版**：維持專業三欄式設計（清單、高階圖表、筆記同時呈現）。
    - **手機版**：自動切換為下拉選單式選取標的，並提供 `600px` 高度大線圖與常置式筆記區塊，極大化小螢幕顯示空間。
  - **觸控友善設計**：加大結算 Wizard 與各頁面按鈕的點擊範圍，優化圖表在窄螢幕的堆疊顯示。
- **站點安全保護 (Site Protection)**：
  - 正式版具備自定義密碼保護頁面，確保真實財務數據不外洩。
  - 使用 Next.js Middleware 與加密 Cookie 實現安全存取。

## 🛠 技術棧

- **Frontend**: Next.js 16 (App Router, Turbopack), Tailwind CSS, Recharts
- **Backend/DB**: Supabase (PostgreSQL), Next.js Server Actions
- **AI**: Google Gemini 2.5 Flash (via `@google/genai`)

## 🎭 Demo 模式

本專案支援 Demo 模式，使用假資料展示完整功能。您可以在此預覽：[Demo 展示版](https://py-kigo-finance-dashboard-demo.vercel.app/)。

### 本機開啟 Demo 模式

在 `.env.local` 新增：
```text
NEXT_PUBLIC_DEMO_MODE=true
```
重啟 dev server 即生效。

### 部署兩個版本（真實 + Demo）

在 Vercel 上從同一個 repo 建立兩個 Project，分別設定環境變數：

| 環境變數 | 真實版 (Real) | 演示版 (Demo) |
|---|---|---|
| `NEXT_PUBLIC_DEMO_MODE` | `false` | `true` |
| `SITE_PASSWORD` | ✅ 填入 (存取密碼) | ❌ 不需要 |
| `NEXT_PUBLIC_SUPABASE_URL` | ✅ 填入 | ❌ 不需要 |
| `NEXT_PUBLIC_SUPABASE_ANON_KEY` | ✅ 填入 | ❌ 不需要 |
| `SUPABASE_SERVICE_ROLE_KEY` | ✅ 填入（僅 Server Action 讀取管線異常摘要） | ❌ 不需要 |
| `GEMINI_API_KEY` | ✅ 填入 | ❌ 不需要 |

兩個 Project 共用同一份程式碼，GitHub Push 一次即同步完成兩端部署。注意 Demo 版會自動跳過密碼驗證頁面，方便公開分享。

### 🔐 環境配置 (Environment Configuration)

本專案採用 **Schema Sandbox** 機制實現本機開發與生產環境的分離，共用同一個 Supabase 專案但保證資料庫完全隔離：

1.  **正式生產環境 (`public` schema)**：
    *   預設 Vercel 部署連線至 `public` Schema。
    *   受 `SITE_PASSWORD` 保護。

2.  **本地開發環境 (`dev` schema)**：
    *   在 `.env.local` 加上 `NEXT_PUBLIC_DB_SCHEMA=dev` 切換至開發專用 Schema。
    *   可自由增刪測試資料，不會影響正式環境數據。
    *   使用 `schema.sql` 與 `setup_dev_schema.sql` 進行初始化結構，使用 `dev_demo_mirror.sql` 載入完整測試數據。

---

## 🚀 快速開始 (Quick Start)

### 1. 安裝依賴
```bash
npm install
```

### 2. 設定環境變數 (`.env.local`)
```text
NEXT_PUBLIC_SUPABASE_URL=your_supabase_url
NEXT_PUBLIC_SUPABASE_ANON_KEY=your_supabase_anon_key
GEMINI_API_KEY=your_gemini_api_key

# 站點存取密碼 (非 Demo 模式下必須)
SITE_PASSWORD=pydash2026

# 可選：開啟 Demo 模式（使用假資料，會自動跳過密碼頁面）
# NEXT_PUBLIC_DEMO_MODE=true
```

### 3. 資料庫初始化
專案使用 Supabase 進行存儲。主要資料表結構位於 `supabase/schema.sql`。

### 4. 啟動開發伺服器
```bash
npm run dev
```

### 5. 更新市場與匯率 (Market Sync)
手動執行腳本更新股票價格與匯率：
```bash
node market_updater.mjs
```
或透過 GitHub Actions 自動定時執行（see `.github/workflows/market_updater.yml`）。

---

## 🤖 自動化記帳管線 (`ingest/`)

本機優先（Local-First）、零憑證上雲的雙人自動化記帳管線，整合 Gmail 唯讀（`gws`）、iCloud 本機資料夾 PDF（`local_folder`）與週期規則（`recurring`），經雙向對帳、V5 保守自動確認規則（Conservative Auto-Lock）與原子 RPC（`ingest_source_batch`）入帳；預設切帳日為 `2026-04-01`（AA 分帳與自動記帳均自 4 月起算，3 月底前維持手動已結清歷史）。

### 核心安全邊界
- **唯讀最小權限**：`gws` 雙帳號僅使用 `gmail.readonly`，不執行任何 Google Drive 寫入／搬移。
- **記憶體內解密**：PDF 密碼與 API 金鑰存於 macOS Keychain（`com.kigochen.finance-ingest`），透過 Python `keyring` 讀取並在記憶體內解密，絕不落盤明碼或寫入 Git（`ingest/config/accounts.yaml` 已列入 `.gitignore`）。
- **零原文送 LLM 與保守自動鎖定**：原始銀行 PDF、CSV、未知格式本機 PDF、完整帳號與身分證字號**絕不送往 Gemini**；所有 Gemini 預測、刷退負項、疑似重複、模糊銀行扣款與高於 `NT$3,000` 之消費（水電居住／已確認固定週期除外）一律維持 `is_reviewed = false` 待人工於 `/expenses` 確認。
- **RLS 保護**：`ingestion_sources` 與 `expense_source_links` 僅允許 `service_role` 存取；前端僅透過去識別化 Server Action 顯示管線異常提醒。

### 快速指令
完整設定與 Keychain／`accounts.yaml`／`rules.yaml` 說明請見 [ingest/README.md](ingest/README.md)：

```bash
cd ingest
.venv/bin/finance-ingest setup-keychain --owner system|kigo|py
.venv/bin/finance-ingest run --schema dev --owner all --dry-run
.venv/bin/finance-ingest run --schema public --owner all --channel all
.venv/bin/finance-ingest detect-recurring --schema public --owner all
.venv/bin/finance-ingest apply-rules --schema public --seed --learn
.venv/bin/finance-ingest status --schema public [--json]

# macOS launchd 排程安裝（預設僅渲染驗證，需顯式加 --load 才會載入 launchctl）
./launchd/install.sh
./launchd/status.sh public
```

## 📁 專案目錄與架構文件（EGM）

- [docs/README.md](docs/README.md): 架構設計規格書（`docs/designs/`）、2026 獨立稽核紀錄與 EGM 漂移報告（`docs/audits/`）
- [src/README.md](src/README.md): Next.js 16 App Router、Server Actions、`/expenses` 三分頁 UI、AA `2026-04-01` 切帳與單元測試
- [supabase/README.md](supabase/README.md): 資料庫 Migration 總表（V1–V5.3）、RPC 清單、RLS 安全邊界與 `dev`/`public` 同步
- [ingest/README.md](ingest/README.md): 本機自動化記帳管線（Python CLI、解析器、對帳引擎、`launchd` 腳本與 `pytest` 測試）

---
Created by **pykao**.
