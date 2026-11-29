# Web Linux System Center v2.0（網頁版 Linux 系統管理中心）

整合 **Linux 原生系統遙測與歷史趨勢**、**監聽埠檢視**、**行程與 `systemd` 服務監管**、**`journalctl` 日誌檢索**、**Docker 容器生命週期控制與日誌**、**沙盒檔案總管（Sandboxed File Manager）**、**Web PTY 互動終端機與高擬真 Mock Shell**，以及 **安全稽核日誌（Audit）與能力探索（Capabilities）** 的輕量、零外部 CDN 依賴、生產級加固全端系統管理中心。

---

## 目錄

- [架構總覽](#架構總覽)
- [v2.0 核心功能模組](#v20-核心功能模組)
- [快速啟動（Windows / Linux / macOS）](#快速啟動windows--linux--macos)
- [離線 Vendor 資產與完整性校驗](#離線-vendor-資產與完整性校驗)
- [安全模型與縱深防禦](#安全模型與縱深防禦)
- [環境變數設定一覽](#環境變數設定一覽)
- [API 與 WebSocket 端點](#api-與-websocket-端點)
- [生產環境部署指南](#生產環境部署指南)
- [自動化測試](#自動化測試)

---

## 架構總覽

```text
  Browser UI (Zero external CDN, pure DOM / textContent, local vendor Chart.js & xterm.js)
         │
         ├── HTTPS REST (/api/v1/*) ──────────────────────┐
         ├── WSS Telemetry (/ws/v1/telemetry) ────────────┼──▶ Caddy TLS Proxy (CSP / HSTS / Origin)
         └── WSS PTY (/ws/v1/terminal?ticket=...) ────────┘          │
                                                                     ▼
                                                        FastAPI App (app.main:create_app)
                                                         ├── BackgroundTelemetryPoller ──▶ LinuxNativeProvider / MockLinuxProvider
                                                         ├── SystemControlProvider     ──▶ LinuxControlProvider / MockControlProvider
                                                         ├── FileManagerProvider       ──▶ LinuxFileProvider / MockFileProvider
                                                         ├── TerminalSessionManager    ──▶ LinuxPtySession / MockTerminalSession
                                                         ├── TicketStoreBase           ──▶ MemoryTicketStore / RedisTicketStore (GETDEL)
                                                         └── AuditLogStore             ──▶ In-memory Ring Buffer + Optional JSONL
```

### 核心設計原則

1. **Provider 抽象與跨平台開發**：所有系統子系統（遙測、控制、檔案總管、終端機）均提供 `linux`（真實宿主機）與 `mock`（跨平台記憶體模擬）雙實作，可在 Windows / macOS / CI 直接預覽與測試完整功能。
2. **內網離線優先（Air-gapped First）**：`frontend/index.html` 零外部 CDN 連線，且透過 `scripts/fetch-vendor-assets.py`（或 `.sh`）下載並驗證 SHA-256 後即可於純內網離線使用完整圖表與 VT100/ANSI 終端機。
3. **極簡無多餘依賴**：後端檔案上傳採用 JSON Base64（`content_base64`），不引入 `python-multipart` 等額外解析依賴，降低供應鏈與請求解析攻擊面。

---

## v2.0 核心功能模組

### 1. 系統遙測、監聽埠與歷史趨勢（Telemetry / Ports / History）

- **核心遙測採集（`LinuxNativeProvider` / `MockLinuxProvider`）**：
  - 解析 `/proc/stat`、`/proc/meminfo`、`/proc/loadavg`、`/proc/uptime`、`/proc/mounts` + `os.statvfs`（預設過濾虛擬檔案系統，支援 `include_virtual=true`）、`/proc/net/dev` 與 `/sys/class/net/*/operstate`。
  - **v2.0 新增主機感測資訊**：讀取 `/proc/sys/kernel/hostname`、`/proc/cpuinfo`（`cpu_model`）與 `/sys/class/thermal/thermal_zone*/temp`（`temperature_c`），在容器或精簡環境缺少上述檔案時可安全降級為 `None`。
- **共享背景採集與歷史緩衝區（`BackgroundTelemetryPoller`）**：
  - 由單一背景任務定時取樣（`TELEMETRY_POLL_INTERVAL` / `TELEMETRY_CACHE_TTL`），避免多客戶端同時請求造成 `/proc/stat` 與網路速率差值視窗失真。
  - 內建環狀歷史緩衝區（`TELEMETRY_HISTORY_SIZE`，預設 `120` 筆），透過 `GET /api/v1/system/history` 提供 CPU、記憶體、網路 RX/TX 速率與 1 分鐘負載趨勢。
- **監聽埠檢視（Listening Ports）**：
  - 透過 `GET /api/v1/system/ports` 解析 `/proc/net/tcp`、`/proc/net/tcp6`、`/proc/net/udp`、`/proc/net/udp6` 聆聽狀態 Socket，回傳協定、本地位址、埠號與 inode（缺少對應 `/proc/net/*` 時安全降級）。
- **即時 WebSocket 串流控制（`/ws/v1/telemetry`）**：
  - 支援連線查詢參數 `?interval=`（`1.0` ~ `60.0` 秒）以及連線後透過 JSON 控制訊息動態調整推送頻率或暫停恢復：
    - `{"type": "set_interval", "interval": 2.0}`
    - `{"type": "pause", "paused": true}`（或省略 `paused` 切換狀態）

### 2. 行程、Systemd 服務、Journalctl 日誌與 Docker 容器

- **行程監控與訊號控制**：透過 `ps` 取得 PID、PPID、使用者、狀態、CPU%、記憶體與指令列；僅允許 `SIGTERM`、`SIGKILL`、`SIGHUP`，並嚴格禁止對 PID `1`、自身行程（`os.getpid()`）、核心執行緒（PPID `2` 或方括號核心程序）發送訊號（受 `CONTROL_ALLOW_PROCESS_KILL` 控制）。
- **Systemd 服務監管**：透過 `systemctl list-units` 與 `systemctl <start|stop|restart|reload> -- <unit>` 管理服務，嚴格驗證單元名稱正則並支援 `CONTROL_ALLOWED_UNITS` 白名單與 `CONTROL_ALLOW_SERVICE_MUTATIONS` 政策開關。
- **`journalctl` 結構化日誌檢索**：支援依 `unit`、系統層級 `priority`、`lines`（1~500）與 `since` 過濾查詢，安全解碼二進位陣列訊息。
- **Docker 容器檢視、操作與日誌（v2.0 擴充）**：
  - `GET /api/v1/control/containers` 列出容器狀態與埠號對應。
  - `POST /api/v1/control/containers/{container_id}/action` 支援 `start`、`stop`、`restart`（受 `CONTROL_ALLOW_CONTAINER_MUTATIONS` 控制與容器 ID 嚴格校驗）。
  - `GET /api/v1/control/containers/{container_id}/logs?tail=100` 檢視容器最新 stdout/stderr 日誌（1~500 行）。

### 3. 沙盒檔案總管（Sandboxed File Manager）

透過 `LinuxFileProvider` 與 `MockFileProvider` 提供嚴格監獄（Jail）限制的目錄瀏覽、文字編輯與檔案傳輸：

- **允許根目錄沙盒（`FILE_MANAGER_ROOTS`）**：預設為 `/etc,/var/log,/opt,/tmp`，所有路徑皆經 `resolve(strict=False)` 驗證必須位於授權根目錄之內。
- **路徑穿越與符號連結逃逸防護**：拒絕任何包含 `..` 路徑片段或 NUL 位元組（`\x00`）的請求；拒絕刪除、改名或覆寫授權根目錄本身；刪除符號連結時僅移除連結本身而不遞迴目標目錄。
- **容量防護**：
  - 文字讀取與儲存受 `FILE_MAX_EDIT_BYTES`（預設 `1048576` bytes = 1 MiB）限制。
  - 二進位下載與 Base64 上傳受 `FILE_MAX_TRANSFER_BYTES`（預設 `10485760` bytes = 10 MiB）限制。
- **原子寫入與唯讀模式**：寫入與上傳皆先建立同目錄臨時檔（`tempfile.mkstemp`）寫入完成後保留原檔權限再以 `os.replace` 原子替換；設定 `CONTROL_ALLOW_FILE_MUTATIONS=false` 即可切換為全唯讀檢視模式。

### 4. Web PTY 終端機與高擬真 Mock Shell

- **原生 Linux PTY（`LinuxPtySession`）**：
  - 使用 `pty.openpty`、`os.setsid`、`TIOCSCTTY` 與 `TIOCSWINSZ` 建立完整控制終端與動態視窗縮放（支援 `vim`、`htop`、`less` 等全螢幕 TUI）。
  - 採用最小化隔離環境變數（僅保留 `TERM`、`COLORTERM`、`PATH`、`HOME`、`USER`、`LANG`、`LC_ALL`），絕不將伺服器 `API_TOKEN` 或 `REDIS_URL` 洩漏至子 Shell。
  - 採增量 UTF-8 解碼與有界佇列進行背壓控制，避免高輸出時發生亂碼或記憶體暴漲。
- **多分頁 Session 生命週期管理**：
  - 透過 `TERMINAL_MAX_SESSIONS` 限制同時開啟的終端機數量（配額滿時回傳 WebSocket `1013` 並寫入稽核）。
  - `GET /api/v1/terminal/sessions` 檢視目前活躍終端機工作階段；`DELETE /api/v1/terminal/sessions/{session_id}` 可由管理員強制終止特定 Session。
  - 閒置超時（`TERMINAL_IDLE_TIMEOUT_SECONDS`）自動回收並以 WebSocket `4000` 關閉；`ping`/`pong` 心跳不延長閒置計時。
- **高擬真跨平台 Mock Shell（`MockTerminalSession`）**：
  - 內建虛擬 POSIX 檔案系統（`/home/admin`、`/etc`、`/var/log`、`/opt`、`/tmp`）。
  - 支援 **28 個常用指令**：`ls`（含 `-l`/`-a`）、`cd`、`pwd`、`cat`、`head`、`tail`、`grep`、`wc`、`mkdir`、`touch`、`rm`、`echo`、`env`、`uname`、`hostname`、`whoami`、`id`、`uptime`、`free`、`df`、`ps`、`ss`、`stty`、`date`、`history`、`clear`、`help`、`exit`。
  - 支援管線串接（`|`）、**Tab 鍵指令與路徑自動補全**、**方向鍵上下瀏覽指令歷史**、左右/Home/End/Delete 游標編輯，以及 `Ctrl+C`、`Ctrl+D`、`Ctrl+L` 控制鍵。

### 5. 安全稽核與能力探索（Audit & Capabilities）

- **安全稽核日誌（`AuditLogStore`）**：
  - 執行緒安全的記憶體環狀緩衝區（`AUDIT_LOG_MAX_ENTRIES`，預設 `500` 筆），並可透過 `AUDIT_LOG_PATH` 追加寫入 JSONL 稽核紀錄檔（磁碟異常不影響主服務運行）。
  - 自動紀錄 Bearer 認證失敗、終端機票證拒絕/配額拒絕/管理員強制中斷、行程訊號、服務控制、容器操作與檔案異動事件，可經 `GET /api/v1/control/audit` 依 `category` 過濾查詢。
- **能力探索端點（`GET /api/v1/control/capabilities`）**：
  - 回傳版本號、各項 Provider 模式（`provider_mode`、`control_mode`、`terminal_mode`、`file_manager_mode`、`ticket_store`）與安全策略旗標（`allow_process_kill`、`allow_service_mutations`、`allowed_units`、`allow_container_mutations`、`allow_file_mutations`、`file_manager_roots`、`terminal_allowed_shells`、`terminal_max_sessions`），供前端與維運腳本動態調整介面與操作選項。

---

## 快速啟動（Windows / Linux / macOS）

### 方式一：一鍵本機預覽（全 Mock 模式，跨平台）

預覽啟動腳本會自動偵測專案 `.venv`（若無則退回系統 Python），以完整模擬模式啟動（`PROVIDER_MODE=mock`、`CONTROL_MODE=mock`、`TERMINAL_MODE=mock`、`FILE_MANAGER_MODE=mock`），並在未設定 `API_TOKEN` 時預設使用 `dev-token-123`：

- **Windows PowerShell**：
  ```powershell
  .\scripts\dev-preview.ps1
  # 可選參數：
  # .\scripts\dev-preview.ps1 -BindHost 127.0.0.1 -Port 8080 -Reload
  ```
- **Linux / macOS / Git Bash**：
  ```bash
  ./scripts/dev-preview.sh
  # 可選環境變數或 uvicorn 參數：
  # PORT=8080 ./scripts/dev-preview.sh --reload
  ```

啟動後開啟 `http://127.0.0.1:8000`，點擊右上角「設定 API Token」並輸入 `dev-token-123` 即可操作控制面板、沙盒檔案總管與模擬終端機。

### 方式二：手動安裝與啟動

```bash
python -m venv .venv
# Windows: .venv\Scripts\pip install -r requirements.txt
# Linux  : .venv/bin/pip install -r requirements.txt

# Linux/macOS 手動啟動 Mock 模式：
PYTHONPATH=backend API_TOKEN="dev-token-123" \
  PROVIDER_MODE=mock CONTROL_MODE=mock TERMINAL_MODE=mock FILE_MANAGER_MODE=mock \
  uvicorn app.main:app --host 127.0.0.1 --port 8000
```

---

## 離線 Vendor 資產與完整性校驗

本專案將 Chart.js 4.4.4、xterm.js 5.5.0 與 xterm-addon-fit 0.10.0 存放於 `frontend/assets/vendor/`，並附帶 `SHA256SUMS`。

- **僅驗證現有本地 Vendor 檔案 SHA-256 校驗碼（離線可用）**：
  ```powershell
  # Windows
  .\.venv\Scripts\python.exe .\scripts\fetch-vendor-assets.py --verify-only
  ```
  ```bash
  # Linux / macOS
  python3 ./scripts/fetch-vendor-assets.py --verify-only
  ```
- **重新下載並產生 `SHA256SUMS`（需連網，具內建 Pin 校驗）**：
  ```bash
  python3 ./scripts/fetch-vendor-assets.py
  # 或使用既有 Bash 腳本：
  ./scripts/fetch-vendor-assets.sh
  ```

---

## 安全模型與縱深防禦

| 安全層面 | 防護機制 |
| :--- | :--- |
| **API 身份認證** | 所有 `/api/v1/control/*`、`/api/v1/files/*`、`/api/v1/terminal/*` 端點強制驗證 `Authorization: Bearer <API_TOKEN>`，並以 `hmac.compare_digest` 防止時序側信道攻擊；若未設定 `API_TOKEN` 則回傳 `503` 拒絕開啟敏感控制面。 |
| **遙測鑑權開關** | `REQUIRE_TELEMETRY_AUTH` 預設 `false` 以相容監控整合；對外曝露環境可設為 `true` 使 `/api/v1/system/*` 同樣受 Bearer Token 保護（`/api/v1/health` 維持健康檢查可用）。 |
| **WebSocket 單次票證** | 終端機連線先以 Bearer Token 向 `POST /api/v1/terminal/tickets` 申請短期單次票證（預設 TTL 30 秒），連線 `/ws/v1/terminal?ticket=...` 時立即消費作廢；多 Worker 部署可切換 `RedisTicketStore` 以 `GETDEL`（或原子 Lua）保證不重放。 |
| **CSWSH 與 CORS 防護** | HTTP CORS 與 WebSocket 握手強制檢查 `Origin` 標頭必須符合 `ALLOWED_ORIGINS` 白名單，否則以 `1008` 拒絕。 |
| **XSS 與 CSP 加固** | 前端僅使用 `textContent` / DOM API 渲染資料，嚴禁 `.innerHTML`、`insertAdjacentHTML` 與 `eval`；HTTP 回應與 Caddy 均強制下發嚴格 CSP（`default-src 'self'; connect-src 'self' wss: ws:; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:`）及 `X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`。 |
| **指令注入與路徑逃逸防護** | 系統控制一律使用 `subprocess.run(..., shell=False)` 參數陣列與 `--` 旗標終止符；檔案管理採用 `FILE_MANAGER_ROOTS` 雙重路徑檢查與原子寫入。 |
| **安全稽核軌跡** | 所有高風險操作與認證/配額拒絕事件均寫入 `AuditLogStore`，支援唯讀查詢與 JSONL 落地留存。 |

---

## 環境變數設定一覽

完整範本請見 [`.env.example`](.env.example)：

| 變數名稱 | 預設值 | 說明 |
| :--- | :--- | :--- |
| `API_TOKEN` | `""`（必填） | 控制面、檔案總管與終端機票證之 Bearer Token 密鑰 |
| `REQUIRE_TELEMETRY_AUTH` | `false` | 是否對 `/api/v1/system/*` 遙測 REST 端點強制要求 Bearer Token |
| `ALLOWED_ORIGINS` | `http://localhost:8000,http://127.0.0.1:8000` | 逗號分隔之 CORS 與 WebSocket `Origin` 白名單 |
| `PROVIDER_MODE` | `linux` | 遙測提供者模式（`linux` 或 `mock`） |
| `CONTROL_MODE` | 繼承 `PROVIDER_MODE` | 控制層提供者模式（`linux` 或 `mock`） |
| `TERMINAL_MODE` | 繼承 `PROVIDER_MODE` | 終端機提供者模式（`linux` 或 `mock`） |
| `FILE_MANAGER_MODE` | 繼承 `CONTROL_MODE` | 檔案總管提供者模式（`linux` 或 `mock`） |
| `HOST_PROC_PATH` / `HOST_SYS_PATH` / `OS_RELEASE_PATH` | `/proc` / `/sys` / `/etc/os-release` | 容器掛載宿主機系統資訊路徑覆寫 |
| `TELEMETRY_POLL_INTERVAL` / `TELEMETRY_CACHE_TTL` | `1.0` / `0.75` | 背景共享採集週期與快取存活秒數 |
| `TELEMETRY_HISTORY_SIZE` | `120` | 記憶體保留歷史取樣點上限（最小 `10`） |
| `TICKET_STORE_BACKEND` | `memory`（若設 `REDIS_URL` 則自動 `redis`） | 單次票證庫後端（`memory` 或 `redis`） |
| `REDIS_URL` / `REDIS_KEY_PREFIX` | `""` / `lsc:ticket:` | Redis 連線字串與票證 Key 前綴 |
| `CONTROL_ALLOW_PROCESS_KILL` | `true` | 是否允許發送行程訊號 |
| `CONTROL_ALLOW_SERVICE_MUTATIONS` | `true` | 是否允許 `systemctl` 啟停/重載操作 |
| `CONTROL_ALLOWED_UNITS` | `""`（空表示不限單元名） | 逗號分隔允許操作的 `systemd` 單元白名單 |
| `CONTROL_ALLOW_CONTAINER_MUTATIONS` | `true` | 是否允許 Docker 容器 `start`/`stop`/`restart` |
| `CONTROL_ALLOW_FILE_MUTATIONS` | `true` | 是否允許檔案寫入、建立目錄、改名、刪除與上傳 |
| `FILE_MANAGER_ROOTS` | `/etc,/var/log,/opt,/tmp` | 逗號分隔允許存取的沙盒根目錄 |
| `FILE_MAX_EDIT_BYTES` | `1048576` | 文字檔案讀寫大小上限（位元組，最小 `1024`） |
| `FILE_MAX_TRANSFER_BYTES` | `10485760` | 檔案下載與 Base64 上傳大小上限（位元組，最小 `1024`） |
| `COMMAND_TIMEOUT_SECONDS` | `5.0` | 控制命令執行逾時秒數 |
| `TERMINAL_DEFAULT_SHELL` | `/bin/bash` | 終端機預設啟動 Shell |
| `TERMINAL_ALLOWED_SHELLS` | `/bin/bash,/bin/sh` | 允許開啟的 Shell 執行檔白名單 |
| `TERMINAL_MAX_SESSIONS` | `4` | 同時允許開啟的終端機工作階段上限 |
| `TERMINAL_IDLE_TIMEOUT_SECONDS` | `600` | 終端機閒置自動回收秒數 |
| `TERMINAL_TICKET_TTL_SECONDS` | `30` | 終端機單次票證有效秒數 |
| `TERMINAL_MAX_INPUT_BYTES` | `4096` | 單一 WebSocket 輸入訊框大小上限（位元組） |
| `AUDIT_LOG_MAX_ENTRIES` | `500` | 記憶體保留之最新稽核事件數上限（最小 `10`） |
| `AUDIT_LOG_PATH` | `""`（空停用磁碟寫入） | 可選 JSONL 稽核日誌檔案路徑（例：`/var/log/linux-system-center/audit.jsonl`） |

---

## API 與 WebSocket 端點

| 群組 | 方法 / 協定 | 路徑 | 鑑權 | 說明 |
| :--- | :--- | :--- | :--- | :--- |
| **健康與遙測** | `GET` | `/api/v1/health` | 開放 | 服務狀態、Provider、Ticket Store 與 Poller 狀態 |
| | `GET` | `/api/v1/system/overview` | 選配 | 主機資訊（含 `cpu_model`、`temperature_c`）、CPU、記憶體、磁碟與網路即時快照 |
| | `GET` | `/api/v1/system/disks?include_virtual=false` | 選配 | 磁碟空間清單 |
| | `GET` | `/api/v1/system/network` | 選配 | 網路介面累計流量與即時速率 |
| | `GET` | `/api/v1/system/history?limit=60` | 選配 | 歷史趨勢序列（1~500 筆） |
| | `GET` | `/api/v1/system/ports` | 選配 | TCP/TCP6/UDP/UDP6 監聽埠清單 |
| | `WS` | `/ws/v1/telemetry?interval=2.0` | Origin | 即時遙測推送與 `set_interval` / `pause` 控制 |
| **系統控制與稽核** | `GET` | `/api/v1/control/processes` | Bearer | 行程列表查詢（`limit`、`search`） |
| | `POST` | `/api/v1/control/processes/{pid}/signal` | Bearer | 發送 `SIGTERM` / `SIGKILL` / `SIGHUP` |
| | `GET` | `/api/v1/control/services` | Bearer | `systemd` 單元狀態列表 |
| | `POST` | `/api/v1/control/services/{unit}/action` | Bearer | 執行 `start` / `stop` / `restart` / `reload` |
| | `GET` | `/api/v1/control/logs` | Bearer | `journalctl` 日誌查詢（`unit`、`priority`、`lines`、`since`） |
| | `GET` | `/api/v1/control/containers` | Bearer | Docker 容器清單 |
| | `POST` | `/api/v1/control/containers/{id}/action` | Bearer | Docker 容器 `start` / `stop` / `restart` |
| | `GET` | `/api/v1/control/containers/{id}/logs` | Bearer | Docker 容器最近日誌 |
| | `GET` | `/api/v1/control/audit` | Bearer | 安全與控制稽核紀錄（`limit`、`category`） |
| | `GET` | `/api/v1/control/capabilities` | Bearer | 查詢伺服器運行模式與安全策略能力 |
| **沙盒檔案總管** | `GET` | `/api/v1/files/roots` | Bearer | 取得允許存取之根目錄清單 |
| | `GET` | `/api/v1/files/list?path=...` | Bearer | 列出目錄內容 |
| | `GET` | `/api/v1/files/read?path=...` | Bearer | 讀取 UTF-8 文字檔案 |
| | `POST` | `/api/v1/files/write` | Bearer | 原子寫入文字檔案 |
| | `POST` | `/api/v1/files/mkdir` | Bearer | 建立新目錄 |
| | `POST` | `/api/v1/files/rename` | Bearer | 改名或於沙盒內移動路徑 |
| | `DELETE` | `/api/v1/files?path=...` | Bearer | 刪除檔案、目錄或符號連結 |
| | `GET` | `/api/v1/files/download?path=...` | Bearer | 下載檔案二進位內容 |
| | `POST` | `/api/v1/files/upload` | Bearer | 以 JSON Base64（`content_base64`）上傳檔案 |
| **Web 終端機** | `POST` | `/api/v1/terminal/tickets` | Bearer | 核發單次 WebSocket 連線票證 |
| | `GET` | `/api/v1/terminal/sessions` | Bearer | 列出目前開啟之終端機工作階段 |
| | `DELETE` | `/api/v1/terminal/sessions/{session_id}` | Bearer | 管理員強制關閉特定終端機工作階段 |
| | `WS` | `/ws/v1/terminal?ticket=...` | 票證 + Origin | 雙向 PTY I/O、`resize`、`ping`/`pong` 與結束碼回報 |

---

## 生產環境部署指南

### 1. Docker Compose 加固部署

容器映像採用 `python:3.11-slim` 並附帶精簡系統診斷套件（`procps`、`iproute2`）、非 root 使用者 `lsc`（UID `10001`）與內建 `HEALTHCHECK`；`docker-compose.yml` 預設啟用 `read_only: true`、`cap_drop: ALL`、`no-new-privileges: true` 與 `tmpfs` `/tmp`：

```bash
cp .env.example .env
# 請務必修改 .env 內的 API_TOKEN（以及 ALLOWED_ORIGINS）

# 單機唯讀監控部署（預設 127.0.0.1:8000）
docker compose up -d --build

# 啟用 Redis HA 票證庫（修改 .env：TICKET_STORE_BACKEND=redis 與 REDIS_URL=redis://redis:6379/0）
docker compose --profile ha up -d --build
```

- **掛載宿主機檔案供沙盒總管檢視**：可在 `docker-compose.yml` 取消註解 `/etc:/host/etc:ro`、`/var/log:/host/var/log:ro`，並設定 `FILE_MANAGER_ROOTS=/host/etc,/host/var/log,/tmp` 與 `CONTROL_ALLOW_FILE_MUTATIONS=false`。
- **啟用磁碟稽核日誌**：因容器根目錄為唯讀，若設定 `AUDIT_LOG_PATH=/var/log/linux-system-center/audit.jsonl`，請同時掛載可寫入之磁碟區（如 `./data/audit:/var/log/linux-system-center:rw`）並確保 UID `10001` 具備寫入權限。
- **Docker Socket 風險提示**：預設不掛載 `/var/run/docker.sock`。僅在明確評估風險後再行取消註解；唯讀檢視容器與日誌請使用 `:ro`，若需執行容器 `start`/`stop`/`restart` 則須掛載 `:rw`。

### 2. 原生宿主機部署（systemd + Caddy HTTPS/WSS）

適用於需要直接管理宿主機 `systemd` 服務、真實 Host PTY 與宿主機檔案的環境：

```bash
sudo ./deploy/install-native.sh
```

安裝腳本會建立系統帳號 `lsc`、於 `/opt/linux-system-center/.venv` 安裝相依套件、自動產生隨機 `API_TOKEN` 至 `/etc/linux-system-center/env`（權限 `0600`），並註冊啟動 `linux-system-center.service`。

後續建議檢查項目：
1. **設定網域白名單**：編輯 `/etc/linux-system-center/env`，將對外網域加入 `ALLOWED_ORIGINS`（例如 `https://ops.example.com`）。
2. **調整 `systemd` 寫入權限**：[`deploy/systemd/linux-system-center.service`](deploy/systemd/linux-system-center.service) 預設啟用 `ProtectSystem=strict` 與 `ReadWritePaths=/var/log/linux-system-center`。
   - 若啟用 `AUDIT_LOG_PATH=/var/log/linux-system-center/audit.jsonl`，預設即可直接寫入。
   - 若需透過檔案總管在特定路徑執行編輯或上傳，請將該目標目錄明確加入 `ReadWritePaths=`（或將 `CONTROL_ALLOW_FILE_MUTATIONS` 設為 `false` 維持唯讀檢視）。
3. **Caddy TLS 反向代理**：參考 [`deploy/caddy/Caddyfile`](deploy/caddy/Caddyfile) 啟用自動 Let's Encrypt HTTPS/WSS、HSTS、CSP 與選用的內部 LAN/VPN CIDR 來源限制，避免將 Port 8000 直接曝露於公網。

---

## 自動化測試

### Windows（PowerShell）

```powershell
$env:PYTHONPATH = "D:\linux-system-center\backend"
D:\linux-system-center\.venv\Scripts\python.exe -m pytest -v D:\linux-system-center\backend\tests
```

### Linux / macOS

```bash
PYTHONPATH=backend .venv/bin/python -m pytest -v backend/tests
```

> 註：在 Windows 環境下，依賴 Linux `pty`/`fcntl`/`termios` 之原生 PTY 單元測試會自動標記為 `SKIPPED`，完整原生 PTY 測試可於 Linux 宿主機或容器內執行驗證。
