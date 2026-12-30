<p align="center"><img src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/assets/logo.png" alt="obsidian-wiki logo" width="96" height="96"></p>
<h1 align="center">obsidian-wiki</h1>
<!-- mcp-name: io.github.Ar9av/obsidian-wiki -->

<p align="center"><b>一個由 AI agent 陪你一起養大的數位大腦。</b></p>

<p align="center">
  它會記住你弄懂的事，把新知識連到你已經知道的內容，<br>
  並在你提問時回答。
</p>

<p align="center">
  <a href="https://pypi.org/project/obsidian-wiki/"><img src="https://img.shields.io/pypi/v/obsidian-wiki?color=blue" alt="PyPI" /></a>
  <a href="https://github.com/ar9av/obsidian-wiki/pulls"><img src="https://img.shields.io/badge/PRs-welcome-brightgreen.svg" alt="PRs Welcome" /></a>
  <a href="https://x.com/_ar9av"><img src="https://img.shields.io/badge/@__ar9av-black?logo=x&logoColor=white" alt="X" /></a>
  <a href="https://discord.gg/FH2PRX754c"><img src="https://img.shields.io/badge/Discord-join-5865F2?logo=discord&logoColor=white" alt="Discord" /></a>
</p>

<p align="center">
  <picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-ask-dark.png"><img width="900" alt="obsidian-wiki 網頁檢視器：Ask 以附引用連結的方式，從 vault 回答問題" src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-ask.png" /></picture>
  <br><sub>Ask：在本機網頁檢視器中，從範例 vault 得到附引用的答案。</sub>
</p>

<p align="center">
  <a href="https://github.com/Ar9av/obsidian-wiki/blob/main/README.md">English</a> | 繁體中文
</p>

---

你在某個星期二解掉一個難題。三個月後，在另一個 repo 裡，你又從頭解了一次，因為答案躺在一份你永遠找不到的對話紀錄裡。

這個專案解決那個問題。指定一個資料夾，告訴你的 agent 要記住什麼，它就會把你學到的東西編譯成彼此連結、而且屬於你自己的 markdown。這個模式來自 Andrej Karpathy 的 [LLM Wiki gist](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)：把知識編譯一次並持續維護，而不是每次都問 LLM 同樣的問題，或每次都重新跑 RAG。

**你的第二大腦；AI agent 是你讓它成長的方式。**

這裡每個 skill 都是一個 markdown 檔案，任何 agent 都能讀取並執行，包括 Claude Code、Cursor、Codex、Windsurf、Gemini CLI，以及[另外十幾種](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/agents.md)。沒有 runtime、沒有 API key、不綁任何廠商。

## 60 秒上手

```bash
pip install obsidian-wiki
obsidian-wiki setup --vault ~/brain
```

這同時也會註冊兩個 session hook：每個新 session 一開始就知道你是誰、有哪些事還沒做完，結束時則會把值得留下的內容擷取起來。加上 `--no-hooks` 可以略過。

setup 也會在這台電腦上各個 agent 的全域指示檔（`~/.claude/CLAUDE.md`、`~/.codex/AGENTS.md` 等）加入一小段規則，讓它們不用你開口，就會先查 wiki，並把完成的工作、決定和修正存進去。加上 `--no-rules` 可以略過，之後也能執行 `obsidian-wiki rules remove` 移除。如果某個 agent 沒有這種檔案，就把 `obsidian-wiki rules show` 的輸出貼給它。

使用 `uv` 或 `pipx`？`uv tool install obsidian-wiki` 與 `pipx install obsidian-wiki` 的效果相同。（不要用 `uvx`，原因見[安裝說明](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/installation.md#install-via-pip-uv-or-pipx-recommended)。）

然後在你的 agent 裡打開任何專案，說 **「set up my wiki」**。

不想碰終端機？把下面這行交給你的 agent，它會全部處理好：

```text
https://github.com/Ar9av/obsidian-wiki — set up my wiki
```

使用 Claude Code？也可以改用 plugin 安裝，不需要 Python：

```text
/plugin marketplace add Ar9av/obsidian-wiki
/plugin install obsidian-wiki@obsidian-wiki
```

Plugin 裡的 skill 會加上命名空間（`/obsidian-wiki:wiki-ingest`），而且 plugin 只包含 skill，不包含 session hook 與 `obsidian-wiki` CLI。

其他安裝方式（`git clone`、Claude Code plugin、Skills CLI、多個 vault）請見 **[安裝說明](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/installation.md)**（英文）

## 你實際會做的事

<p align="center">
  <picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/assets/loop-dark.svg"><img width="800" alt="循環：餵養它、編譯成互相連結的頁面、向它提問、保持正確；每個 session 都從上一次留下的地方開始" src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/assets/loop.svg" /></picture>
</p>

**先從三個開始。** `/wiki-setup` 執行一次，`/wiki-capture` 把剛想通的事存起來，`/wiki-query` 把它找回來。以下其他功能，需要時再用。

**餵養它。** 任何文字形式的東西：文件、PDF、聊天匯出、會議逐字稿、截圖、網址。

```text
/wiki-ingest ~/research
/wiki-update                        # 蒸餾你目前所在的這個 repo（支持使用 codegraph 增強程式碼結構解析）
/wiki-capture                       # 把這段對話存下來
/wiki-history-ingest claude         # 挖出你問過 Claude 的所有東西
```

手邊沒有終端機？可以在[網頁檢視器的 Inbox](#在瀏覽器中操作) 拖入檔案、貼上筆記或加入連結。它們會留在 `_raw/`，等下一次 ingest 處理。

**問它。** 回答會附上 `[[wikilink]]` 引用，而不是憑感覺。

```text
/wiki-query what do I know about rate limiting?
/wiki-narrate MCP security          # 針對一個主題產生有引用的簡報
/wiki-digest week                   # 我這週學到了什麼？
```

**找出那個你叫不出名字的 session。**

```bash
obsidian-wiki sessions-build
obsidian-wiki sessions-query "the auth bug with the weird retry loop"
```

**維持它的品質。** vault 自己會變亂，這些 skill 負責整理。

```text
/wiki-lint            # 壞掉的連結、孤兒頁面、互相矛盾的內容
/wiki-dedup           # 「RSC」和「React Server Components」現在是同一頁了
/cross-linker         # 把新頁面編織進知識圖譜
/wiki-status          # 已匯入什麼、還有什麼待處理、樞紐頁面在哪
```

全部 42 個 skill 請見 **[Skills Reference](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/skills.md)**（英文）

## 看見它

在 Obsidian 打開 vault，然後開啟 graph view（Cmd/Ctrl+P，然後選「Open graph view」）。說 **「color my graph」**，它就會依照 tag、category 或 visibility 為節點上色。

想先看看再動手？[`examples/demo-vault/`](https://github.com/Ar9av/obsidian-wiki/tree/main/examples/demo-vault) 是一個 18 頁的範例 vault，主題是打造可靠的 LLM agent，已經依資料夾上好顏色。Clone 這個 repo，在 Obsidian 選 *Open folder as vault*，再選那個資料夾即可。

<p align="center">
  <img width="900" alt="obsidian-wiki graph view" src="https://github.com/user-attachments/assets/f2980840-4b5b-438a-8264-5ad1de42f483" />
</p>

你也可以把整個圖譜匯出成 `graph.json`、GraphML（Gephi/yEd）、Neo4j Cypher、Postgres SQL，或一個自帶所有資源的互動式 `graph.html`。

## 在瀏覽器中操作

不需要 Obsidian。vault 附帶一個本機網頁檢視器：

```bash
pip install 'obsidian-wiki[server]'   # Python 3.10 以上
obsidian-wiki ui                      # 開啟 http://127.0.0.1:3114/ui
```

它不只是閱讀器：

- **Ask。** 答案來自你自己的頁面，附引用，並列出它遇到的缺口（「Worth adding」）。網路搜尋預設開啟，用來補上這些缺口，你可以在 Settings 或每次提問時關閉它。它可以透過 Claude Code 使用你的 Claude 訂閱，或使用你在 Settings 儲存的 Anthropic API key。相關摘錄（以及任何搜尋查詢）會送給你選的模型，vault 的其餘內容都留在你的電腦上。
- **Inbox。** 在任何地方拖入檔案、貼上筆記或螢幕截圖、加入連結。一切都會留在 `_raw/`，等下一次 ingest，或直接按 **Ingest now**。
- **Actions。** 接下來該做什麼（未整理的檔案、lint 發現、過期的事項），並可一鍵執行 ingest、lint、cross-linker、synthesize 與 digest。
- **Insights。** 連結圖譜中的 hub、橋接頁、群集與盲點，以及值得提出的問題。
- **Vault 切換器。** 在你用 `/wiki-switch` 設定的 vault 之間切換。
- 還有閱讀功能：搜尋、含反向連結與屬性的渲染頁面、圖譜、活動紀錄、個人檔案與未完成事項、hot cache，以及 vault 健康狀態。

它只監聽 loopback。用 `--vault` 指定 vault，用 `--port` 更改連接埠。

<table>
  <tr>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-overview-dark.png"><img width="440" alt="obsidian-wiki 網頁檢視器：含下一步行動的總覽" src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-overview.png" /></picture></td>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-inbox-dark.png"><img width="440" alt="obsidian-wiki 網頁檢視器：Inbox" src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-inbox.png" /></picture></td>
  </tr>
  <tr>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-insights-dark.png"><img width="440" alt="obsidian-wiki 網頁檢視器：Insights" src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-insights.png" /></picture></td>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-page-dark.png"><img width="440" alt="obsidian-wiki 網頁檢視器：含反向連結的頁面" src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-page.png" /></picture></td>
  </tr>
</table>

**把任何 agent 接上它。** 在側邊欄打開 **Connect an agent**：

1. 選擇你的 agent（Claude Code、Codex、Cursor、Claude Desktop、Gemini CLI、VS Code、Windsurf 或任何 MCP client）並複製設定。stdio 不需要執行伺服器；HTTP 則連到託管的 vault。
2. 讓它自動儲存。同一個分頁會給你 `obsidian-wiki setup` 指令（這台電腦上的 Claude Code、Codex 和 Gemini CLI），或一小段規則，貼進 agent 每個 session 都會載入的檔案（其他 agent，以及所有透過 HTTP 連線的 agent）。之後完成的工作不用你開口就會存起來。
3. 驗證：請 agent 呼叫 `memory_recap`。

<p align="center">
  <picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-connect-dark.png"><img width="900" alt="obsidian-wiki 網頁檢視器：連接 agent" src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-connect.png" /></picture>
</p>

更多：**[Web viewer](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/deployment.md#web-viewer)**（英文）

## 用 Python 直接使用

```python
from obsidian_wiki import Memory

memory = Memory("~/brain")
memory.remember("stack", "Python, FastAPI", confidence=0.9)
memory.add("選 Postgres 而不是 MySQL，是為了 partial index。")
memory.search("postgres")
memory.recap()                       # 在 session 開始時注入
```

不需要 API key、不需要 embedding 模型、不需要向量資料庫、不需要連網——vault 就是磁碟上的 markdown，所以 agent 記住的每件事你都能讀、能 grep、能 diff。`user_id` 會隔離「關於某個人」的記憶，知識本身則仍然共享。

更多：**[Python API](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/python-api.md)**（英文）

## 它會跨 session 記住

一個 session 開始時，vault 的記憶就已經在 context 裡了——你是誰、有哪些未完成的線索、最近改了什麼——並在結束時，趁 context 關閉前把值得留下的內容擷取起來。

`index.md`、`log.md`、`hot.md`，以及 `_meta/` 底下的擁有者檔案與待辦索引，全都經由同一個 writer 寫入；它會取得 lock 並以 atomic 方式寫檔，所以平行執行的 agent 不會蓋掉彼此的更新。

更多：**[Memory Surface](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/memory.md)**

## 為什麼不是一個筆記資料夾就好

- **它會編譯，而不是堆積。** 新知識會合併進既有頁面，矛盾會被標記出來，內容不會重複。
- **它只讀有變動的部分。** manifest 追蹤每個匯入過的來源，所以第二次執行只處理差異，而不是重跑整個資料庫。
- **你分得出哪些是知識、哪些是猜測。** 每個陳述都會標記為 `extracted`、`^[inferred]` 或 `^[ambiguous]`，lint 會標出開始偏向臆測的頁面。
- **查詢成本不隨規模爆炸。** 先讀標題、tag 和 summary，需要時才打開頁面內容。20 頁或 2000 頁，成本差不多。
- **它是你的。** 就是資料夾裡的純 markdown。推到私人 repo、用 Obsidian 打開、用 grep 搜、直接刪掉都行。沒有服務、沒有鎖定，什麼都不會離開你的機器。
- **它會把脈絡帶到下一個 session。** 擁有者檔案、未完成的線索，以及一份滾動的快照，會在 session 開始時注入，你不用再把自己重新介紹一遍。
- **在你原本工作的地方就能用。** 一個 `skills/` 目錄，symlink 到你使用的每一個 agent。

**它不是什麼**

- **不是逐字稿錄音機。** 除非你或某個 skill 判斷值得保留，否則什麼都不會被存下來。session 結束時的 hook 只會建議做一次 capture。
- **不是同步服務，也不是備份。** 它就是一個資料夾。放進 git 或你自己的同步工具。
- **不是神諭。** 頁面的品質取決於來源。推論出來的陳述會被標記，lint 會標出開始偏向臆測的頁面。
- **不是檔案轉換器。** 你的 agent 會自己讀文字、PDF 和圖片。音訊和影片會被略過，Office 檔案則取決於你的 agent。[每種輸入實際會得到什麼](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/architecture.md#what-each-input-actually-gets)（英文）

更多細節請見 **[Architecture](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/architecture.md)**（英文）

## 和其他做法比較

| | obsidian-wiki | 桌面版 LLM-wiki 應用 | MCP 記憶伺服器 | 單一 skill 的 LLM wiki |
|---|---|---|---|---|
| **知識存在哪裡** | 你 Obsidian vault 裡的 Markdown | 由應用程式管理的資料夾 | 資料庫或事件紀錄 | 一個 Markdown 資料夾 |
| **能搭配哪些工具** | Claude Code、Codex、Cursor、Gemini CLI，以及另外十多種 | 只有該應用程式本身 | 任何 MCP 用戶端 | 通常只有一種 agent |
| **你要安裝什麼** | Markdown skill；Python CLI 可選 | 桌面應用程式加上 LLM API key | 一個伺服器程序 | 一個 skill |
| **能挖掘過去的 agent session** | Claude、Codex、Copilot、Hermes、OpenClaw、Pi | 不行 | 只能擷取新的 session | 不行 |
| **會自我整理** | Lint、去重、交叉連結、標籤分類 | 視產品而定 | 不適用 | 頂多有 lint |

## 真的有幫助嗎？

結構性問題——「X 和 Y 是怎麼連起來的」、「哪些頁面撐住了整個 vault」、「刪掉這頁會壞掉什麼」——正是一般 agent 最不擅長的。它每一次都得 grep 過所有檔案，再自己把連結圖重建一遍。

同一個模型、同一個 vault、同樣的問題，唯一的差別是有沒有裝 `obsidian-wiki`：

| | 一般 agent | 裝了 obsidian-wiki |
|---|---|---|
| **回答耗時** | 81 秒 | **19 秒** — 快 4.4 倍 |
| **答對比例** | 44% | **83%** |
| **使用的工具呼叫次數** | 9.9 | **4.6** |
| **API 成本** | $0.202 | $0.208 — 沒有變化 |

| 問題 | 一般 agent | 裝了 obsidian-wiki |
|---|---|---|
| 「X 和 Y 是怎麼連起來的？」 | 122 秒 | 18 秒 |
| 「我有哪些主題叢集？」 | 117 秒 | 21 秒 |
| 「哪些頁面撐住了整個 vault？」 | 61 秒 | 12 秒 |
| 「刪掉 X 會壞掉什麼？」 | 26 秒 | 24 秒 |

正確率的差距不是誤差。被要求追出一條連結路徑時，一般 agent 會繞過 `index.md`——那頁連到*每一個*頁面，所以它「找到」了一條毫無意義的短路徑。兩次執行都犯了同樣的錯，而且還把 `index` 說成 vault 裡最重要的頁面之一。這些 skill 查詢的圖已經排除了記帳用的檔案，所以那種答案根本不會出現。

<details>
<summary>方法，以及這個測試無法證明的事</summary>

使用 Claude Sonnet，以 headless 模式在一個真實的 38 頁 vault 上執行。問題都用一般口語提出，沒有另外說明圖的定義——一般 agent 有 `Read`/`Grep`/`Glob`/`Bash`，得自己想辦法（它做得不錯，甚至自己寫了一份中心性演算法，而不是隨便猜）。4 個問題 × 2 種條件 × 2 次重複，序列執行，避免互搶 CPU。

基準答案來自 **networkx**，而不是本專案自己的程式碼：betweenness 在每個節點上的誤差都在 3.5e-18 以內，630 組最短路徑也全部一致。

這是個小規模測試——每格 n=2，只用了一個 38 頁的 vault——所以確切的百分比僅供參考。時間差距（3～6 倍）遠大於各次執行之間的波動；正確率的數字則建立在較少的樣本上。「裝了」那一欄有一次執行完全失敗：模型沒有使用 CLI，自己 grep，然後答錯了。

完整資料、每次執行的紀錄與規模測試結果都在 [PR #175](https://github.com/Ar9av/obsidian-wiki/pull/175)。

</details>

## 文件

以下文件目前為英文版本。

| | |
|---|---|
| **[Installation](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/installation.md)** | pip、clone、由 agent 設定、多個 vault |
| **[Skills Reference](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/skills.md)** | 全部 42 個 skill 與其 slash command |
| **[Agent Compatibility](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/agents.md)** | 完整相容性表格與各 agent 手動設定 |
| **[CLI Reference](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/cli.md)** | 每一個 `obsidian-wiki` 子命令 |
| **[Configuration](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/configuration.md)** | 設定變數、QMD 語意搜尋、`_raw/` 暫存區、GitHub 同步 |
| **[Architecture](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/architecture.md)** | 四個匯入階段、vault 結構、我們在 Karpathy 模式上加了什麼 |
| **[Python API](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/python-api.md)** | `from obsidian_wiki import Memory`——把 vault 當成 agent 記憶使用 |
| **[Memory Surface](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/memory.md)** | index、log、hot cache、擁有者檔案與待辦索引 |
| **[Session Brain](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/session-brain.md)** | 建立在 agent session 歷史之上的主題圖譜 |
| **[Decision layer](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/decisions.md)** | 選用功能，預設關閉：把相關性判斷、ingest 分流與矛盾篩檢這類小決策交給決策模型（TypeSafe Jev）。失敗時回到原本結果（fail open），且從不寫入 |
| **[Browser Extension](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/browser-extension.md)** | 將網頁擷取進 vault，並用 vault 內容填寫網頁表單 |
| **[Deployment](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/deployment.md)** | 本機網頁檢視器、透過 MCP 連接 agent，以及自架 vault（Docker 或 `obsidian-wiki serve`），支援 TLS、唯讀金鑰與 git 同步 |
| **[Contributing](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/contributing.md)** | 新增 skill、維持兩份 README 同步 |

## 參與貢獻

這個專案還很早期。skills 是能用的，但還有很多空間讓這個大腦變得更聰明：更好的交叉引用、更精準的去重、支撐更大的 vault、更多匯入來源。如果你有一個工作流程適合做成 skill，[歡迎送 PR](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/contributing.md)。

會說其他語言嗎？翻譯這份 README 很適合當作第一個 PR，而且完全不用寫程式：請見 [Adding a README translation](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/contributing.md#adding-a-readme-translation)（英文）。

## 授權

[MIT](https://github.com/Ar9av/obsidian-wiki/blob/main/LICENSE)
