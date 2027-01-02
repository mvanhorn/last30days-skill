# /last30days

[English](../README.md) | [Français](README.fr.md) | [Deutsch](README.de.md) | [Español](README.es.md) | [Português (Brasil)](README.pt-BR.md) | [日本語](README.ja.md) | [简体中文](README.zh-CN.md) | 繁體中文 | [العربية](README.ar.md) | [فارسی](README.fa.md) | [Türkçe](README.tr.md) | [Tiếng Việt](README.vi.md) | [Русский](README.ru.md) | [Українська](README.uk.md) | [Bahasa Indonesia](README.id.md) | [한국어](README.ko.md)

<p align="center">
  <img src="../media/pr-assets/last30days-ad.gif" width="720" alt="last30days - 排名第一的代理式社群搜尋引擎，搜尋的是人，而不是編輯" />
</p>

<p align="center">
  <a href="https://github.com/mvanhorn/last30days-skill">
    <img src="https://img.shields.io/badge/%231-Repository%20Of%20The%20Day-6f42c1?style=for-the-badge&logo=github&label=GITHUB%20TRENDING" alt="GitHub Trending 當日第一名儲存庫" />
  </a>
  <a href="https://github.com/mvanhorn/last30days-skill/stargazers">
    <img src="https://img.shields.io/github/stars/mvanhorn/last30days-skill?style=for-the-badge&logo=github&label=STARS&color=f59e0b" alt="GitHub 星星數" />
  </a>
  <br/>
  <a href="https://trendshift.io/repositories/21997" target="_blank">
    <img src="https://trendshift.io/api/badge/repositories/21997" alt="mvanhorn/last30days-skill | Trendshift" style="width: 250px; height: 55px;" width="250" height="55"/>
  </a>
  <br/>
  <a href="https://github.com/mvanhorn/last30days-skill/actions/workflows/validate.yml">
    <img src="https://github.com/mvanhorn/last30days-skill/actions/workflows/validate.yml/badge.svg" alt="驗證狀態" />
  </a>
  <a href="https://x.com/mvanhorn">
    <img src="https://img.shields.io/badge/Built%20by-@mvanhorn-000?style=flat&logo=x" alt="Built by @mvanhorn on X" />
  </a>
</p>

**排名第一的代理式社群搜尋引擎：評分依據是 upvote、按讚、觀看次數和真金白銀，而不是編輯的喜好。**

本 README 依目前的 v5 流程撰寫。技能在執行時依循的規格位於 [skills/last30days/SKILL.md](../skills/last30days/SKILL.md)，最新的指令與設定行為一律以該檔案為準。

**Claude Code（建議使用，可透過 marketplace 自動更新）：**
```
/plugin marketplace add mvanhorn/last30days-skill
/plugin install last30days
```

**Codex、Cursor、Copilot、Gemini CLI，或其他 50 多種支援 [Agent Skills](https://agentskills.io) 的工具：**
```
npx skills add mvanhorn/last30days-skill -g
```
（`-g` 會安裝到使用者的全域位置，所有專案都能使用。拿掉這個參數就只安裝到目前的專案。）

其他安裝方式（claude.ai 網頁版、OpenClaw、手動安裝）請見下方的[安裝](#安裝)一節。

完全不需要設定。Reddit、HN、Polymarket 和 GitHub 立即可用；如果查詢主題是一家公司，專利申請和徵才頁面也一樣。執行一次後，設定精靈會在 30 秒內幫你解鎖 X、YouTube、TikTok、arXiv、Techmeme 等更多來源。

---

Reddit 的 upvote、X 的按讚、YouTube 的逐字稿、TikTok 的互動數據，以及有真金白銀和內線消息支撐的 Polymarket 賠率。每天有數以百萬計的人用注意力和錢包投票。/last30days 平行搜尋所有這些來源，依照真實使用者實際互動的內容評分，再由 AI 代理擔任裁判，彙整成一份摘要報告。

Google 彙整的是編輯的觀點，/last30days 搜尋的是人。

這種搜尋在別處找不到，因為沒有任何一個 AI 能取得全部資料。Google 搜尋碰不到 Reddit 留言和 X 貼文。ChatGPT 和 Reddit 有合作，卻無法搜尋 X 或 TikTok。Gemini 有 YouTube，但沒有 Reddit。Claude 本身則一個都沒有內建支援。每個平台都是一座高牆圍起的花園，各有自己的 API、token 和驗證機制。但只要帶上你自己的金鑰和瀏覽器工作階段，AI 代理就能一次搜遍所有平台、互相比較評分，再告訴你什麼才是真正重要的。

關鍵就在這裡。這不是一個更好的搜尋引擎，而是由一個 AI 代理把十幾個互不相通的平台串接起來。

```
/last30days Peter Steinberger
```

假設你明天要和這個人開會。用 Google 查，只會找到 2023 年的 LinkedIn 資料。/last30days 給你的是對方這個月實際在做什麼：加入 OpenAI 參與 Codex 開發、力抗 Anthropic 對第三方代理的封鎖、送出 23 個 PR 且合併率達 85%、正在打造用於跨裝置控制代理的「LobsterOS」，而 r/ClaudeCode 上一則爭論此人究竟是英雄還是「令人受不了」的討論拿到了 569 個 upvote。這些資訊散落在 X 貼文、Reddit 討論串、YouTube 逐字稿和 GitHub commit 之中，Google 上全都查不到。

## 為什麼會有這個專案

我做這個工具是為了跟上 AI 的腳步。這個領域天天在變，而 Reddit 和 X 上的重度使用者總是最早掌握消息。我需要更好的提示詞，但模型的訓練資料永遠落後社群早已摸索出來的做法好幾個月。

但後來它的用途越來越廣。現在我在打業務電話前會執行一次，掌握一家公司過去 30 天的實際狀況。開會前執行一次，讀對方最近的推文和 Podcast 逐字稿。去迪士尼世界前執行一次，了解哪些遊樂設施停駛、社群對 Genie+ 有什麼看法。動手開發任何東西前也先執行一次，弄清楚大家實際遇到哪些問題。

如果你要和一位執行長開會，你讀過對方過去 30 天的所有推文和 YouTube 逐字稿嗎？我讀過。

## 資料來源：由眾人評分

| 來源 | 眾人告訴你什麼 |
|------|----------------|
| **Reddit** | 未經修飾的看法。熱門留言附上真實的 upvote 數，免費且不需要 API 金鑰。這些是被 Google 埋沒的真心話。經你同意後，也能以你自己已登入的 Reddit 帳號搜尋，取得更多討論串和即時分數。 |
| **X / Twitter** | 犀利短評、專家長串、第一時間的反應。最早知道消息，也最早開戰。 |
| **YouTube** | 45 分鐘的深度解析。搜尋完整逐字稿，找出最值得引用的 5 句話。 |
| **TikTok** | 觸及 360 萬人的創作者，提出你在 Google 上絕對找不到的觀點。 |
| **Instagram Reels** | 網紅觀點，附上口語內容逐字稿。反映影像文化的風向。 |
| **Hacker News** | 開發者的共識。825 分、899 則留言。技術人真正展開論戰的地方。 |
| **Polymarket** | 不是意見，是賠率，而且有真金白銀撐腰。專輯銷量的信心度 96%，某件收購案只有 4%。報告會在相關事件下方用一行列出該市場的賠率，以及變動幅度。 |
| **GitHub** | 查人物時：PR 產出速度、依星星數排序的熱門儲存庫、版本資訊。查主題時：issue 與討論。 |
| **Digg** | 來自 Digg 所有主題（AI、科技、國際與商業、體育、科學、遊戲、娛樂）的新聞叢集，依 Digg Score 排序，並附上標明出處的 X 引言（不需要 X 驗證）。`digg-pp-cli` 位於 PATH 時自動啟用。舊版 `digg-pp-cli` 仍可使用，但僅涵蓋 AI 與科技，且沒有分數。 |
| **arXiv** | 熱潮背後的論文。查詢區間內的新研究，免費且不需要 API 金鑰。`arxiv-pp-cli` 位於 PATH 時自動啟用（首次執行的設定流程會安裝）。 |
| **Techmeme** | 科技新聞的編輯觀點，日期限定在你的 30 天區間內。免費且不需要 API 金鑰。`techmeme-pp-cli` 位於 PATH 時自動啟用（首次執行的設定流程會安裝）。 |
| **Yahoo Finance** | 市場對一家公司的解讀。顯示 30 天內的股價變動，美股掛牌公司會並列 S&P 500。免費且不需要 API 金鑰。當主題是上市公司或其領導人，且 `yahoo-finance-pp-cli` 位於 PATH 時顯示（首次執行的設定流程會安裝）。 |
| **LinkedIn** | 職場面的訊號。貼文與文章，其中文章視為高價值訊號。有 treg 金鑰時預設啟用。 |
| **Meta Ads** | 品牌花錢想傳達的訊息。本月上線的 Meta 廣告素材，包含文案、促銷代碼和口語內容逐字稿。 |
| **StockTwits** | 交易者情緒。主題是股票代號或加密貨幣時自動啟用。 |
| **Threads** | Twitter 之後的文字社群層。創作者與品牌的對話。 |
| **Pinterest** | 視覺化探索。關於產品和點子的 Pin、收藏與留言。 |
| **Xiaohongshu (RED)** | 中文圈的生活風格、產品與創作者訊號。當本機執行著已登入的 x-mcp 瀏覽器外掛或 `xiaohongshu-mcp` 服務時，需以 `--search xhs` 明確指定才會查詢。 |
| **Juejin** | 中文開發者針對剛推出的產品與功能所寫的文章，依按讚、留言、收藏和觀看次數排序。以 `--search juejin` 或 `INCLUDE_SOURCES=juejin` 啟用。免費且不需要 API 金鑰。 |
| **V2EX** | 中文開發者論壇：熱門主題的討論串與回覆。以 `--search v2ex` 或 `INCLUDE_SOURCES=v2ex` 啟用。免費且不需要 API 金鑰。 |
| **Bilibili** | 影片。選用來源，不需要 API 金鑰 · `--search bilibili` / `INCLUDE_SOURCES=bilibili` |
| **Douyin** | 透過 DuckDuckGo 和 Startpage 搜尋短影音。選用來源，不需要 API 金鑰 · `--search douyin` / `INCLUDE_SOURCES=douyin` |
| **Weibo** | 微網誌貼文。選用來源，不需要 API 金鑰 · `--search weibo` / `INCLUDE_SOURCES=weibo` |
| **Zhihu** | 問題、回答與文章。選用來源，不需要 API 金鑰 · `--search zhihu` / `INCLUDE_SOURCES=zhihu` |
| **Bluesky** | 去中心化社群層。Twitter 出走潮之後的 AT Protocol 貼文。 |
| **Perplexity** | 受控的 Agent API 彙整、以 OpenRouter Sonar 作為備援、原始 Search API 結果列，以及需明確指定的 Deep Research。 |
| **DEV Community (dev.to)** | 透過免金鑰的公開 API 取得開發者文章與熱門留言。以 `--devto-tags`、`--search devto` 或 `INCLUDE_SOURCES=devto` 啟用。 |
| **Truth Social** | 使用 `TRUTHSOCIAL_TOKEN` 搜尋貼文；通過驗證後可用。 |
| **Telegram** | 指定頻道的公開貼文。需自行啟用；必須提供 `SCRAPECREATORS_API_KEY` 和頻道清單。不支援以關鍵字探索。 |
| **Trustpilot** | 公司的 TrustScore、評論數，以及顧客意見的 AI 摘要。需自行啟用；`trustpilot-pp-cli` 必須位於 PATH，且有可用的工作階段。 |
| **Amazon** | 商品評分、價格與顧客評論。有 treg 金鑰時，產品與購物類問題會查詢 amazon.com；其他國家的 Amazon 網站需要已通過驗證的 `brightdata` CLI，並會消耗你的 Bright Data 點數。 |
| **DripStack** | 透過免金鑰的公開 API 取得財經電子報與分析師文章。以 `--search dripstack` 或 `INCLUDE_SOURCES=dripstack` 啟用。 |
| **Jobs / careers pages** | 一家公司正在招募哪些人才，直接讀取該公司自己的徵才頁面（Workday、Apple、Amazon、Google、Microsoft、Netflix、Oracle 等）。查詢公司時會自動讀取，暗示尚未公開計畫的職缺會列為 Jobs Page Secret Signals。也可以用 `--hiring-signals`、`--search jobs` 或研究計畫指定。 |
| **Patents** | 公司新提出的美國專利申請，可作為產品推出前的開發跡象。免費且不需要 API 金鑰。主題是公司時顯示。只有當某項申請明顯不符公司一貫方向，或描述了尚未推出或公布的東西時，才會列為 Patent Secret Signal。 |
| **Local corpus** | 你本機的 Markdown 和文字檔；`pdftotext` 位於 PATH 時也包含 PDF。以 `--corpus` 或 `LAST30DAYS_CORPUS_DIRS` 啟用。 |
| **Web** | 編輯報導與部落格比較文。只是眾多訊號之一，不是唯一依據。 |

你可以請 `/last30days` 納入需要的來源。實際能否使用，取決於憑證、已安裝的工具、查詢主題，以及是否明確啟用。設定方式請參閱[各來源的需求](../CONFIGURATION.md#source-requirements)。

一則有 1,500 個 upvote 的 Reddit 討論串，訊號強度高過一篇沒人看的部落格文章。一支觀看次數 360 萬的 TikTok，比新聞稿更能告訴你什麼才是當下大家關注的話題。有 6.6 萬美元交易量支撐的 Polymarket 賠率，也比名嘴的猜測更難反駁。

彙整結果依照真實使用者的實際互動排序。重視的是社群相關性，而不是 SEO 相關性。

## 大家實際怎麼用

**開會之前。** `/last30days Peter Steinberger`：加入 OpenAI 的 Codex 團隊、力抗 Anthropic 對第三方代理的封鎖、在 GitHub 上合併了 23 個 PR 且合併率 85%、正在打造用於跨裝置控制代理的 LobsterOS。r/ClaudeCode 上有人說：「打從 OpenClaw 發布以來，大家都知道只要不是透過 API 執行，遲早會被停權」（227 個 upvote）。這些在 LinkedIn 上看不到。

**在產品推出前，看出公司正在打造什麼。** `/last30days Apple`：Jobs Page Secret Signal 標示出一個新的主管職缺，工作內容是測試使用者的請求是否會觸發經由合作夥伴 API 和金融系統執行的交易，看起來像是在替一個能代為完成購買的助理做品質控管。Patent Secret Signal 則標示出一件專利申請：只要在你房間的存檔照片上點一下某個裝置，就能改變它的狀態。Polymarket 認為 Apple 年底成為全球市值最高公司的機率是 91%。`/last30days Alphabet` 找到一個「YouTube Ads Agentic Buyflows」的產品經理職缺，股價那一行顯示 30 天內下跌 17.6%，同期 S&P 500 下跌 3.6%，單日最大跌幅出現在 10 月 29 日（-12.6%）。如果只想看徵才報告，請加上 `--hiring-signals`。

**趁話題爆紅前先發現它。** 問一句 `/last30days what's exploding in AI agents?`，技能就會切換到探索模式：引擎掃描 Reddit 分類列表、Hacker News 的首頁與最佳文章、Digg 新聞叢集，以及通過驗證時的 X；你的 AI 代理負責評判候選題目（命名、過濾雜訊、判斷是否值得寫成內容），並擬定 Podcast 或 X 長文的切入角度；最後你會拿到 5 到 10 個依熱度竄升速度排序的主題。每筆結果都包含跨來源數據、動能標籤，以及可以直接執行的後續指令 `/last30days "<topic>"`。

**有大事發生時。** `/last30days Kanye West`：英國拒發簽證、Wireless Festival 取消、贊助商紛紛撤出。但《BULLY》空降 Billboard 第二名。Fantano 結束他的「Yay 休假」回來評論這張專輯（65.3 萬次觀看）。SoFi Homecoming 演唱會請來 Lauryn Hill 和 Travis Scott，一共唱了 44 首歌。Polymarket：「Kanye 會再發推文嗎？」86% 認為會。23 個 Reddit 討論串、17 支 YouTube 影片、8.6 萬個 upvote。

**比較工具時。** `/last30days OpenClaw vs Hermes vs Paperclip`：「它們不是競爭對手，而是不同的層級。」OpenClaw 是執行者（GitHub 35.1 萬顆星，即時資料），Hermes 是能自我改進的大腦（3.1 萬顆星），Paperclip 是組織架構圖（4.9 萬顆星）。星星數是從 GitHub API 即時抓取的，不是引用過時的部落格文章。並列比較表涵蓋架構、記憶、安全性和適用情境。@IMJustinBrooke 的說法是：「OpenClaw 是小火龍，Hermes 是噴火龍。」

**了解世界局勢。** `/last30days Iran vs USA`：開戰第 38 天。川普要求伊朗在週二期限前重新開放荷莫茲海峽。兩架美軍軍機遭擊落。油價每桶 126 美元。IEA 稱這是「全球石油市場史上最大規模的供應中斷」。Polymarket：12 月 31 日前停火的機率為 74%。27 則 X 貼文、10 支 YouTube 影片、20 個預測市場。

**出遊之前。** `/last30days Universal Epic Universe`：擴建工程已經動工。「Project 680」的建照申請已送件。從基礎設施看得出確定會有煙火秀，但尚未公布。排隊時間：Mine-Cart Madness 平均 148 分鐘。目前還沒有年票，當地人相當不滿。Stardust Racers 停駛整修至 4 月 5 日。

**快速上手新東西。** `/last30days Nano Banana Pro prompting`：JSON 結構化提示詞正在取代一長串雜亂的標籤。@pictsbyai 的巢狀格式可避免「概念滲漏」。以編輯為優先的工作流程勝過重新生成。接著它會完全依照社群認為有效的做法，幫你寫出可直接上線使用的提示詞。

## 最新功能

v5 是為兩件事打造的：購買商品前先做功課，以及開會前查清楚某個人和對方的公司。新增的佐證資料是透過 treg 讀取的 Amazon 評論和 LinkedIn：

- 購買之前：詢問某項商品時，報告除了 Reddit、YouTube 和 TikTok 上的說法，還會加入 Amazon（amazon.com）的評分、價格和文字評論。
- 開會之前：查詢人物時（`--employer`、`--linkedin` 或 `--email`），會讀取對方的 LinkedIn 個人檔案、職務經歷和近期貼文，並列呈現其公司的動向。
- 登入一次即可：首次執行的設定流程會在 ScrapeCreators 步驟之後，提供 `treg login --github --source last30days`（以 GitHub 登入）。取得金鑰後，LinkedIn 預設啟用，Amazon 則只在產品與購物類問題時執行。
- 費用：每次呼叫會從你的 treg 團隊餘額扣款。依目錄價格，每次 LinkedIn 人物查詢約 0.001 到 0.004 美元，每次 LinkedIn 貼文搜尋 0.002 到 0.004 美元，每次 Amazon 商品搜尋 0.0135 美元，每次抓取評論 0.00015 美元。10 美元大約可做 2,500 次人物查詢，或 650 到 700 次預設的 Amazon 查詢（一次搜尋加三次評論抓取）。
- 已經有 treg 金鑰：第一次執行 v5 時會詢問一次。你的回答會以 `TREG_DISCLOSURE`（`accepted` 或 `declined`）存入 `~/.config/last30days/.env`，之後可直接編輯該行來變更。選擇拒絕則維持 v4 的行為。
- 升級之前請注意：`EXCLUDE_SOURCES=linkedin` 現在會停用所有 LinkedIn 人物資料讀取，包括 Deepline 查詢。
- 升級之前請注意（由代理主機執行的腳本）：在代理工作階段中啟動、未帶 `--plan` 的一般本機研究，現在會以代碼 2 結束，不再於引擎內部自行規劃；無人值守或 cron 腳本請在程序環境中設定 `LAST30DAYS_ALLOW_ENGINE_PLAN=1`（`--auto-resolve`、比較模式、託管研究、watchlist 與 MCP 不受此限）。

v4 能在公司正式宣布之前讀出它正在做什麼，也讓每份報告更容易引用：

- Patent Secret Signals：查詢公司時會讀取當月的美國專利申請，不需要金鑰，而且只標示明顯不符公司一貫方向，或描述了尚未公布事物的案件。
- Jobs Page Secret Signals：讀取公司自己的徵才頁面，標示出透露下一步動向的職缺，包括還沒有任何人報導的新團隊。
- 引言單行：Reddit、X、YouTube、TikTok 和 Instagram 上最精彩的留言，會單獨成行放在它們所佐證的事件下方，必要時附上翻譯；影片中說過的話也能引用。
- Polymarket 賠率行：在相關事件下方用一行呈現，並列出賠率變動幅度。
- Yahoo Finance 行：上市公司過去 30 天的股價與 S&P 500 並列，外加單日最大波動。
- 知道你指的是誰：輸入「Apple」就會自行解析出這家公司、官方網站和股票代號。
- 用你的身分查 Reddit：經你同意後，會以你自己已登入的帳號搜尋 Reddit。
- Digg 現在涵蓋所有主題，不再只有 AI 和科技。

目前的正式版本請見[最新版本發布](https://github.com/mvanhorn/last30days-skill/releases/latest)，各版本的變更內容請見 [CHANGELOG.md](../CHANGELOG.md)。預設分支上尚未發布的變更記錄在 [changelog.d/](../changelog.d/)。

本 README 說明的是目前的原始碼；你安裝的版本可能有所不同。

## 安裝

| 使用環境 | 安裝方式 | 更新方式 |
|----------|----------|----------|
| **Claude Code**（建議） | `/plugin marketplace add mvanhorn/last30days-skill` | 透過 marketplace 自動更新，或執行 `claude plugin update last30days@last30days-skill` |
| **Grok**（xAI Build CLI） | 先執行 `grok plugin marketplace add mvanhorn/last30days-skill`，再執行 `grok plugin install last30days` | `grok plugin update last30days` |
| **Grok Bot** | [從 Grok Bot marketplace 新增](https://x.ai/bot/marketplace/bots/last30days) | 由 marketplace 管理 |
| **Codex、Cursor、Copilot、Gemini CLI，或其他 50 多種支援 [Agent Skills](https://agentskills.io) 的工具** | `npx skills add mvanhorn/last30days-skill -g` | `npx skills update last30days -g` |
| **claude.ai**（網頁版） | [下載 `last30days.skill`](https://github.com/mvanhorn/last30days-skill/releases/latest/download/last30days.skill)，再到 claude.ai > Customize > Skills > + > Create skill > Upload a skill 上傳 | 重新下載並上傳 |
| **Claude Desktop** | [下載適用於你平台的 `.mcpb`](https://github.com/mvanhorn/last30days-skill/releases/latest)，拖曳到 Settings > Extensions | 重新下載，再把新的套件拖曳進去 |
| **OpenClaw** | `clawhub install last30days-official` | `clawhub update last30days-official` |

本專案目前沒有經過驗證的 [**ChatGPT Work**](../CONFIGURATION.md#chatgpt-work) 安裝方式。曾有使用者回報，上傳修改過的 v3.31.0 版本時出現 HTTP 422（`skill did not pass the safety scan`），原因不明。請從上表中選擇一種使用環境。

### Claude Code（建議）

```
/plugin marketplace add mvanhorn/last30days-skill
```

建議使用這種方式，因為 Claude Code marketplace 會幫你處理更新：外掛快取有版本管理，新版本發布時會自動重新整理。若要強制檢查更新，請執行 `claude plugin update last30days@last30days-skill`。

如果你比較想在 Claude Code 上使用 agent-skills 的安裝方式，同樣支援：

```
npx skills add mvanhorn/last30days-skill -g -a claude-code
```

### 快速試用連結

[在 Telegram 或 WhatsApp 試用 Last30Days 研究技能](https://app.clawmama.run/skills/2ne05f/hermes?utm_source=github&utm_medium=issue&utm_campaign=skill_outreach_mvanhorn_last30days_skill)

原生外掛和 `npx skills` 安裝可以並存。但請注意，Claude Code 不會跨安裝方式去除重複項目：如果 marketplace 外掛和 `npx skills` 的副本同時啟用，`/last30days` 會出現兩個項目。每台電腦請只採用一種安裝方式。

### Grok（xAI Build CLI）

[Grok Build](https://docs.x.ai/build/features/skills-plugins-marketplaces)（`grok`）會將 last30days 安裝為原生外掛。直接安裝會追蹤這個儲存庫：

```bash
grok plugin install mvanhorn/last30days-skill
```

或是先將本儲存庫加為 marketplace 來源，再依外掛名稱安裝：

```bash
grok plugin marketplace add mvanhorn/last30days-skill
grok plugin install last30days
```

加上 `--trust` 可略過安裝確認。使用 `grok plugin update last30days` 更新。為了相容性，Grok 也會讀取 Claude Code 的 manifest；原生的 `.grok-plugin/` 兩個檔案才是首選途徑（官方 [xAI marketplace](https://github.com/xai-org/plugin-marketplace) 的上架項目也指向它）。`npx skills add` 仍是可跨工具使用的備援方式。在 [Grok Bot](https://x.ai/bot/marketplace/bots/last30days) 上，last30days 從 marketplace 安裝，X 開箱即用：先使用機器人內建的 X 工具，其次是機器人的 X 連接器，並以官方 X API（`X_BEARER_TOKEN`）作為備援。

### Codex、Cursor、Copilot、Gemini CLI 及其他支援 Agent Skills 的工具

透過開放的 [Agent Skills](https://agentskills.io) CLI 安裝，支援 50 多種代理工具，包括 `codex`、`cursor`、`github-copilot`、`gemini-cli`、`claude-code`、`windsurf`、`cline`、`continue`、`roo`、`aider-desk`、`opencode`、`goose` 等（完整清單請見 [vercel-labs/skills 儲存庫](https://github.com/vercel-labs/skills)）。

```bash
npx skills add mvanhorn/last30days-skill -g
```

`-g`（全域）參數會安裝到你的使用者目錄，讓所有專案都能使用這項技能。不加 `-g` 時，`npx skills` 會安裝到專案內的 `./.skills/`（會隨儲存庫一起 commit）。這類用來研究天下事的工具，裝成全域最合適。

Codex 桌面版和其他以資料夾模式運作的工具，在一般資料夾和 Git 儲存庫中都能使用。如果想在不啟動研究的情況下，檢查一次執行會讀寫哪些內容，請在已載入技能的目錄中執行內附的 `scripts/last30days.py --preflight`；若是使用原始碼 checkout，對應的指令是 `python3 skills/last30days/scripts/last30days.py --preflight`。它會顯示設定來源、瀏覽器 cookie 的使用計畫、預計寫入的內容、選用指令，以及遭忽略的專案設定，過程中不會讀取 cookie、寫入檔案或執行研究。首次執行的設定流程並不需要這個步驟。

預設會安裝到 `npx skills` 偵測到的工具。若要指定某一種（或多種）工具：

```bash
npx skills add mvanhorn/last30days-skill -g -a codex
npx skills add mvanhorn/last30days-skill -g -a cursor
npx skills add mvanhorn/last30days-skill -g -a gemini-cli
npx skills add mvanhorn/last30days-skill -g -a codex -a cursor
```

之後用以下指令更新：

```bash
npx skills update last30days -g
```

或是更新你透過 `npx skills` 全域安裝的所有技能：

```bash
npx skills update -g
```

使用 `npx skills list -g` 列出清單，使用 `npx skills remove last30days -g` 移除。

### DeepSeek Harness

[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)（DSH）從 `~/.agents/skills`（若有設定，則為 `$DSH_AGENTS_HOME/skills`）載入技能。上面的全域安裝指令 `npx skills add mvanhorn/last30days-skill -g` 正是把 last30days 放在這個位置，因此 DSH 不需要額外設定就能讀到。安裝後請重新啟動 DSH。

### claude.ai（網頁版）

1. 從最新版本[下載 `last30days.skill`](https://github.com/mvanhorn/last30days-skill/releases/latest/download/last30days.skill)
2. 前往 [claude.ai > Customize > Skills](https://claude.ai/customize/skills)
3. 在 Skills 面板按 `+` 按鈕 > 點選 `Create skill` > `Upload a skill`，然後瀏覽選取或拖放檔案

請先在 Capabilities 中啟用「Code execution and file creation」，否則技能無法執行。

### Claude Desktop

Claude Desktop 透過 `.mcpb` 套件（一鍵安裝的 Model Context Protocol 套件）將 `/last30days` 安裝為 MCP 伺服器。

1. 前往[最新版本發布頁面](https://github.com/mvanhorn/last30days-skill/releases/latest)，下載適用於你平台的 `.mcpb`：
   - macOS Apple Silicon：`last30days-pp-mcp-darwin-arm64.mcpb`
   - macOS Intel：`last30days-pp-mcp-darwin-amd64.mcpb`
   - Linux x86_64：`last30days-pp-mcp-linux-amd64.mcpb`
2. 開啟 Claude Desktop，前往 Settings > Extensions，將檔案拖曳進去。
3. 出現提示時，貼上你想啟用之來源的 API 金鑰。每個欄位都是選填；如果全部略過，引擎會降級為純網頁搜尋模式。金鑰會儲存在作業系統的鑰匙圈中。
4. 重新啟動 Claude Desktop。請 Claude「research Peter Steinberger」或任何主題，它就會呼叫 `research` 工具。

**主機需求：** PATH 中需有 Python 3.12 以上版本。套件內含引擎原始碼，但使用你本機的 Python 直譯器。Windows 請從 [python.org](https://www.python.org/downloads/) 安裝；macOS 和多數 Linux 發行版內建相容版本。

**金鑰不會與 Code 版技能同步。** Claude Desktop 和 Claude Code 依設計分別使用獨立的憑證儲存區。如果你已經為 Code 版技能設定過 `~/.config/last30days/.env`，在這裡需要再輸入一次相同的金鑰。

Windows 支援要等各平台的 manifest 進入點問題解決後才會推出；進度會在後續的 issue 追蹤。

### OpenClaw

```bash
clawhub install last30days-official
```

如果需要 `/last30days` 研究以外的 X/Twitter 操作流程，例如發布推文或回覆、匯出追蹤者、處理媒體、監控，以及抽獎活動，可以搭配使用 OpenClaw 外掛 [TweetClaw](https://github.com/Xquik-dev/tweetclaw)。TweetClaw 由 Xquik-dev 維護，列在此處僅作為選用的搭配方案，並非 last30days 的相依套件，也不代表本專案為其背書。

### 手動安裝（開發者）

```bash
git clone https://github.com/mvanhorn/last30days-skill.git
ln -s "$(pwd)/last30days-skill/skills/last30days" ~/.claude/skills/last30days
```

符號連結會讓安裝內容隨著你編輯工作目錄即時同步，不需要重新複製。若要用於 `claude.ai`，請從原始碼建置 `.skill` 檔：執行 `bash skills/last30days/scripts/build-skill.sh` 會產生 `dist/last30days.skill`。在 Windows 上，請於 PowerShell 執行 `py -3 -I scripts/build_skill.py`。

Reddit（含留言）、Hacker News、Polymarket 和 GitHub 立即可用，查詢公司時還包括專利申請和徵才頁面。完全不需要設定。執行一次 `/last30days`，設定精靈就會在 30 秒內解鎖更多來源，包括免費的 arXiv 和 Techmeme CLI。

## 使用自己的金鑰

這些平台彼此之間沒有往來。X 不知道 Reddit 在想什麼，YouTube 看不到 TikTok。但只要帶上你自己的 API 金鑰和瀏覽器 token，就能一次存取所有平台。

| 來源 | 需要準備什麼 | 費用 |
|------|--------------|------|
| Reddit（含留言）+ HN + Polymarket + GitHub + StockTwits + 公司專利申請與徵才頁面 | 什麼都不用 | 免費 |
| arXiv + Techmeme + Yahoo Finance | 免費的 CLI，由首次執行的設定流程自動安裝 | 免費 |
| X / Twitter | 設定 `X_BEARER_TOKEN` 使用官方 X API（僅限近期貼文，約最近一週，除非你的 X 開發者專案具備完整封存存取權；在 Grok Bot 上排在內建 X 工具之後作為備援，在其他環境需以 `LAST30DAYS_X_BACKEND=xapi` 啟用），或在任一瀏覽器登入 x.com，或設定 `XQUIK_API_KEY` / `XAI_API_KEY` | X API 點數來自你的 X 開發者專案；使用瀏覽器 cookie 免費；其他金鑰依各供應商收費 |
| YouTube | `brew install yt-dlp` | 免費 |
| Bluesky | 從 bsky.app 取得的應用程式密碼 | 免費 |
| TikTok + Instagram + Threads + Pinterest + LinkedIn + YouTube 留言 | ScrapeCreators 金鑰 | 10,000 次免費呼叫，之後按用量計費 |
| Threads | 不需要 ScrapeCreators 金鑰 · [Chrome / Chromium +（Playwright / `uv`）](../CONFIGURATION.md#threads-official-api) · `INCLUDE_SOURCES=threads` | threads.com |
| LinkedIn（貼文與人物）+ Amazon 評論（amazon.com） | treg 金鑰：首次執行的設定流程會提供 `treg login --github --source last30days` | 依呼叫次數從 treg 團隊餘額扣款：每次 LinkedIn 查詢或搜尋約 0.001 到 0.004 美元，每次 Amazon 搜尋 0.0135 美元，每次抓取評論 0.00015 美元 |
| 不用金鑰的 TikTok（以及 Instagram，盡力而為） | `yt-dlp`，在未設定 ScrapeCreators 金鑰時使用；結果較少，且沒有留言 | 免費 |
| 在 `yt-dlp` 之前讀取 TikTok 影片（選用） | 設定 [`DATAFORTOK_API_KEY`](../CONFIGURATION.md#datafortok-tiktok-reader)，即可在 TikTok 的免金鑰備援流程中使用 [DataForTok](https://datafortok.com)。未設定 ScrapeCreators 金鑰，或 ScrapeCreators 點數用盡且未傳回可用貼文時，才會使用這個備援流程。DataForTok 會在 `yt-dlp` 之前嘗試讀取有限數量的合格公開影片網址。仍需用來尋找影片的來源和 `yt-dlp`。 | 每次成功讀取影片扣除 2 點。確認電子郵件地址後可免費獲得 200 點（可讀取 100 次），無須綁卡。即使 last30days 等待結果逾時，仍可能扣點。 |
| 在 `yt-dlp` 之前讀取 Instagram Reels／貼文（選用） | 設定 [`FETCHGRID_API_KEY`](../CONFIGURATION.md#fetchgrid-instagram-reader)，即可在 Instagram 的免金鑰備援流程中使用 [FetchGrid](https://api.fetchgrid.cc)。未設定 ScrapeCreators 金鑰，或 ScrapeCreators 點數用盡且未傳回可用貼文時觸發；當 Instagram 限制本機擷取時，FetchGrid 會在 `yt-dlp` 之前讀取已探索到的公開短碼。 | 每次成功讀取消耗 1 次呼叫（隨用隨付 $0.50／千次，失敗呼叫 $0）。驗證電子郵件後可免費獲得 300–1,500 次試用額度，無須綁卡。 |
| Xiaohongshu (RED) | 執行已登入的 x-mcp 瀏覽器外掛或 `xiaohongshu-mcp` 服務，並在單次執行時以 `--search xhs` 啟用，或在 `.env` 中設定 `INCLUDE_SOURCES=xiaohongshu`；last30days 會依序自動探測 `http://localhost:18060` 和 `http://host.docker.internal:18060`，自訂網址請使用 `XIAOHONGSHU_API_BASE` | 不需要 last30days API 金鑰；取決於你本機的瀏覽器工作階段服務 |
| DripStack（付費財經電子報） | 需自行啟用：單次執行加上 `--search dripstack`，或在 `.env` 中設定 `INCLUDE_SOURCES=dripstack` | 不需要金鑰；免費的公開搜尋 API |
| Perplexity Agent API / Search API / Deep Research | Perplexity 金鑰，或以 OpenRouter 金鑰作為 Sonar 備援 | 按用量計費；直接使用 Perplexity 金鑰可啟用 Agent API 和背景 Deep Research |
| [網頁搜尋](../CONFIGURATION.md#web-search-backend-priority) | 可選用 Brave、Exa、Serper 或 Parallel 的 API 金鑰。若要啟用 Parallel MCP，請指定 `--web-backend=parallel-mcp` | 有免金鑰的免費選項，API 費用依供應商而異 |

### macOS 鑰匙圈（選用）

在 macOS 上，你可以把金鑰存在系統鑰匙圈，而不是 `.env` 檔。技能會自動讀取，但優先順序最低：發生衝突時，仍以 `.env` 檔和行程的環境變數為準。

```bash
# 互動式設定：逐一詢問每個已知金鑰，直接留空即可略過
skills/last30days/scripts/setup-keychain.sh

# 或手動儲存單一金鑰
security add-generic-password -a "$USER" -s last30days-XAI_API_KEY -w "xai-..."

# 檢視／清除
skills/last30days/scripts/setup-keychain.sh --list
skills/last30days/scripts/setup-keychain.sh --delete XAI_API_KEY
```

項目會以服務名稱 `last30days-<KEY>` 儲存在目前使用者名下。在非 Darwin 平台上，載入器不會執行任何動作，因此 Linux 和 Windows 使用者的行為不受影響。

金鑰已經用其他鑰匙圈服務名稱存放了嗎？請依照 [CONFIGURATION.md](../CONFIGURATION.md#reusing-existing-macos-keychain-items) 的說明設定 `LAST30DAYS_KEYCHAIN_ALIASES` 對應表（其中不含機密資料），就不必複製機密。

完整的各來源金鑰對照表、推理供應商優先順序和網頁搜尋後端優先順序，請參閱 [CONFIGURATION.md](../CONFIGURATION.md)。

## 設定

有兩件事你大概第一天就會想知道：

**研究檔案存在哪裡。** `LAST30DAYS_MEMORY_DIR` 的預設值是 `~/Documents/Last30Days/`（Windows：`C:\Users\<you>\Documents\Last30Days\`）。要變更位置，可在 shell 中將該環境變數設為任意路徑，或在單次執行時使用 `--save-dir <path>`。若需要把產生的結果輸出到指定的確切路徑，請使用 `--output <file>`，格式由 `--emit` 決定。使用 `--save-suffix=<name>` 可將同一主題的多個版本分開保存（例如依客戶區分）。每次使用 `--save-dir` 執行都會產生 `<slug>-raw[-suffix].md`。你也可以執行 `python3 skills/last30days/scripts/last30days.py --preflight`，在不啟動研究的情況下檢視預計寫入的內容。

**回合結束後自動擷取摘要。** Claude Code 外掛註冊了一個 `Stop` hook（`.claude-plugin/hooks.json`），在每個回合結束後執行 `scripts/capture_brief_hook.py`。它只在你的電腦上運作：當某個回合以完成的 last30days 摘要報告作結時，會儲存一份副本到 `LAST30DAYS_MEMORY_DIR`，其他回合則不寫入任何內容。設定 `LAST30DAYS_AUTO_CAPTURE=off` 即可關閉。其他工具只有在你執行 `setup --install-hooks` 後才會安裝這個 hook。

**供 AI 代理與工作流程使用的結構化輸出。** 向 `/last30days` 要求機器可讀的 JSON，即可取得穩定且有版本控管、供代理使用的輸出格式（agent profile）。若要在腳本或開發時直接使用引擎，請執行 `python3 skills/last30days/scripts/last30days.py "AI coding agents" --emit=json`；只有在需要未版本化的內部 `Report` 傾印時，才加上 `--json-profile=raw`。請參閱 [JSON 匯出欄位參考與版本政策](../docs/reference/json-export.md)。

**不指定主題的探索。** 問 `/last30days what's trending in AI agents?`，會得到一份經過排序的探索摘要，而不是研究一個你早已知道的主題。在代理工具上，這會執行由代理工具本身負責評判的三指令流程（由模型命名主題、過濾雜訊、評估價值，並撰寫內容切入角度）。若要在腳本或 cron 中直接使用引擎，請執行 `python3 skills/last30days/scripts/last30days.py --discover "AI agents"`（一次完成：以固定規則產生主題名稱，不提供切入角度）；加上 `--emit=json` 可取得有版本控管的探索格式。探索模式不能與位置參數指定的主題或 `--drill` 同時使用。

**跨次執行的趨勢監控。** 預設模式每次執行都會產生一份全新的 markdown 快照。若要長期累積研究結果，請加上 `--store` 存入 SQLite 資料庫，再用 [`scripts/watchlist.py`](../skills/last30days/scripts/watchlist.py) 排程執行（有新發現時可選擇透過 Slack 或 webhook 通知），並用 [`scripts/briefing.py`](../skills/last30days/scripts/briefing.py) 產生每日或每週彙整。完整的排程運作模式請見 [CONFIGURATION.md](../CONFIGURATION.md#trend-monitoring-store--watchlist--briefings)。

**可訂閱的研究文庫。** 請 `/last30days` 建立你的文庫 feed，或在寫腳本和開發時直接使用 `python3 skills/last30days/scripts/last30days.py library feed`。它會把儲存的摘要報告轉成 `index.html`、本機的 Atom `feed.xml`，以及易於閱讀的報告頁面。只有想託管 HTML 索引和報告頁面時才加上 `--publish`；發布必須明確選擇啟用，且預設為公開。若要讓別人訂閱 Atom feed，請將產生的輸出目錄放到 GitHub Pages 之類的靜態網站託管服務上。

**搜尋你研究過的所有內容。** 可以問 `/last30days search my library for MCP servers` 或 `/last30days have I researched MCP servers before?`。若要直接使用引擎，請執行 `python3 skills/last30days/scripts/last30days.py library search "MCP servers"`。搜尋在離線狀態下進行，且結果是確定性的：它會對文庫 feed 使用的同一批摘要報告做增量索引、合併各次執行在儲存區中相符的紀錄，並依主題和日期將結果分組。當過去的研究與目前主題重疊時，新的執行結果也會附上一段精簡的 **From your library**（來自你的文庫）區塊；設定 `LAST30DAYS_LIBRARY_CONTEXT=off` 可停用這項被動提示。

依客戶區分的包裝腳本、自訂分類的同類 subreddit，以及供開發中客製功能使用的實驗性 beta 頻道，也都記載於 [CONFIGURATION.md](../CONFIGURATION.md)。

## 成果展示：社群研究 feed

你用 last30days 發布了定期的 AI 動態、市場觀察，或某個冷門到很有意思的研究主題嗎？歡迎到[社群展示討論串](https://github.com/mvanhorn/last30days-skill/issues/532)分享公開的文庫網址；如果你已將 `feed.xml` 放到靜態網站託管服務，也可以分享 Atom 網址。社群 feed 會在作者提交後列在此處；在那之前，請以該討論串作為彙整地點。

## 運作方式

1. **你輸入一個主題。** 人物、公司、產品、技術、「X vs Y」，什麼都可以。
2. **AI 代理找出關鍵對象。** 搜尋 X 帳號（包括創辦人）、GitHub 儲存庫、subreddit、TikTok 主題標籤、YouTube 頻道。查「Kanye West」時，它知道要找 r/hiphopheads、@kanyewest，以及 YouTube 上的「bully review」。查「OpenClaw」時，它會解析到 GitHub 上的 openclaw/openclaw，並抓取即時星星數。
3. **平行搜尋所有來源。** 多重查詢擴展。結果依互動程度、相關性和新鮮度評分。
4. **別人沒有的深度。** 反應影片的完整 YouTube 逐字稿、附 upvote 數的 Reddit 熱門留言、TikTok 字幕、Polymarket 賠率。不只是標題和連結。
5. **同一件事，合併呈現。** Wireless Festival 在 Reddit 上公布、在 X 上被討論、票價出現在 TikTok 上，這些會是一個叢集，而不是三則獨立項目。
6. **彙整成一份摘要報告。** 以具體資料為依據，標明來源，依大家實際互動的內容排序。它給你的不是「我找到了這些」，而是「這些才是重點」。
7. **接著它就成了你的專家。** 執行一次之後，你的 Claude 工作階段就掌握了社群知道的一切。你可以追問，也可以請它寫提示詞、草擬電子郵件、規劃行程、設計系統架構，全都以當下的實際狀況為基礎。

## 使用者怎麼說

> 「我找到一個 Claude Code 技能，可以跨 Reddit、X、YouTube 和 HN 研究任何主題過去 30 天的內容，然後幫你寫提示詞。以前我每寫一篇內容之前，都要手動搜尋 Reddit 和 X 做研究，一個分頁接一個分頁，一個討論串接一個討論串。光這部分就要花 90 分鐘。它把這件事整個省掉了。」-@itsjasonai

> 「光這一個技能就取代了我整套研究流程。給它一個主題，它就會從 Reddit、X 和網路上抓取大家真正在討論什麼。不是舊部落格文章，而是過去 30 天的真實對話。」-@itswilsoncharles

> 「今天 GitHub 熱門儲存庫前 10 名裡有 5 個是 Claude 工具。第 1 名：mvanhorn/last30days-skill」-@yieldhunter95

## 開放原始碼

MIT 授權。不追蹤、不做分析。你的研究內容留在自己的電腦上（請見下方的資料處理方式）。

測試指令請見 [CONTRIBUTING.md](../CONTRIBUTING.md#tests)。

使用 Python 3.12+、yt-dlp、Node.js（內附用於 X 搜尋的 Bird 用戶端）和 ScrapeCreators API 打造。v3 引擎架構由 [@j-sperling](https://github.com/j-sperling) 設計。

要發 PR 請參閱 [CONTRIBUTING.md](../CONTRIBUTING.md)，完整的社群貢獻者名單請見 [CONTRIBUTORS.md](../CONTRIBUTORS.md)，版本紀錄請見 [CHANGELOG.md](../CHANGELOG.md)。

## 資料處理方式

預設情況下，這項技能完全在你的電腦上執行；除了送往你所呼叫的搜尋 API（Reddit、ScrapeCreators 等）之外，沒有任何資料會傳出去。

**treg。** 使用 treg 金鑰時，treg（`treg.to`）會收到你的搜尋查詢；查詢人物時，還會收到人名、任職公司和 LinkedIn 帳號。呼叫費用從你的 treg 團隊餘額扣除。在 `~/.config/last30days/.env` 中設定 `TREG_DISCLOSURE=declined`，LinkedIn 和 Amazon 就只會在你明確啟用時使用；`EXCLUDE_SOURCES=linkedin,amazon` 則會將兩者都關閉。

**重新排序。** 在預設的 `auto` 模式下，引擎會依可用的憑證挑選推理供應商。這包括從 shell 繼承的金鑰（`OPENAI_API_KEY`、`XAI_API_KEY`、`OPENROUTER_API_KEY`、`GOOGLE_API_KEY`、`GEMINI_API_KEY` 或 `GOOGLE_GENAI_API_KEY`），其中也包含你為其他工具設定的金鑰。如果選定了供應商，引擎會把你的研究主題和篩選出的片段傳送給它做相關性評分。沒有可用的推理供應商時，評分就在本機完成。選擇順序以及如何讓重新排序留在本機，請參閱[推理供應商優先順序](../CONFIGURATION.md#reasoning-provider-priority)。

**本機儲存區。** 設定 `LAST30DAYS_STORE=1` 時，研究結果會保存到實際生效的儲存目錄中，一個名為 `research.db` 的本機 SQLite 資料庫（`--save-dir` 的優先順序高於 `LAST30DAYS_MEMORY_DIR`）。如果沒有任何生效的儲存目錄，資料庫位置是 `~/.local/share/last30days/research.db`。啟用儲存區並不會將資料庫上傳到遠端服務。保留期限細節和清除方式（包括刪除前先停止使用資料庫的程式）請參閱 [CONFIGURATION.md](../CONFIGURATION.md#--store-flag)。

**GitHub 星星檢查。** 符合條件的互動式執行，會從第一次執行起在 `~/.config/last30days/star-prompt.json` 記錄一個本機計數器。當執行達到第 5 次以上且橫跨 2 天以上時，如果 `gh` 已登入個人的 `github.com` 帳號，引擎會執行一次唯讀的 `GET /user/starred/mvanhorn/last30days-skill` 檢查（不會傳送任何主題或研究資料），以略過已經按過星星的帳號；否則改為顯示一次儲存庫連結。透過 `--star-repo` 按星星，必須經過你明確確認才會執行。要停用，請設定 `LAST30DAYS_NO_STAR_PROMPT=1` 或 `DO_NOT_TRACK=1`，或執行 `--dismiss-star-prompt`。

## Star 歷史

如果 `/last30days` 幫你省下了研究時間，歡迎<a href="https://github.com/mvanhorn/last30days-skill/stargazers">在 GitHub 上給這個儲存庫一顆星</a>，讓更多開發者發現它。

<a href="https://github.com/mvanhorn/last30days-skill/stargazers">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-light.svg" />
    <img alt="Star 歷史圖表" src="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-light.svg" />
  </picture>
</a>

---

[@slashlast30days](https://x.com/slashlast30days) · Built by [@mvanhorn](https://x.com/mvanhorn) · [github.com/mvanhorn/last30days-skill](https://github.com/mvanhorn/last30days-skill)
