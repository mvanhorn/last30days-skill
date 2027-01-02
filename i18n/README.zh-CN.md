# /last30days

[English](../README.md) | [Français](README.fr.md) | [Deutsch](README.de.md) | [Español](README.es.md) | [Português (Brasil)](README.pt-BR.md) | [日本語](README.ja.md) | 简体中文 | [繁體中文](README.zh-TW.md) | [العربية](README.ar.md) | [فارسی](README.fa.md) | [Türkçe](README.tr.md) | [Tiếng Việt](README.vi.md) | [Русский](README.ru.md) | [Українська](README.uk.md) | [Bahasa Indonesia](README.id.md) | [한국어](README.ko.md)

<p align="center">
  <img src="../media/pr-assets/last30days-ad.gif" width="720" alt="last30days——排名第一的智能体社交搜索引擎，搜索真实用户而非编辑内容" />
</p>

<p align="center">
  <a href="https://github.com/mvanhorn/last30days-skill">
    <img src="https://img.shields.io/badge/%231-Repository%20Of%20The%20Day-6f42c1?style=for-the-badge&logo=github&label=GITHUB%20TRENDING" alt="GitHub Trending 单日排名第一的仓库" />
  </a>
  <a href="https://github.com/mvanhorn/last30days-skill/stargazers">
    <img src="https://img.shields.io/github/stars/mvanhorn/last30days-skill?style=for-the-badge&logo=github&label=STARS&color=f59e0b" alt="GitHub Stars" />
  </a>
  <br/>
  <a href="https://trendshift.io/repositories/21997" target="_blank">
    <img src="https://trendshift.io/api/badge/repositories/21997" alt="mvanhorn/last30days-skill | Trendshift" style="width: 250px; height: 55px;" width="250" height="55"/>
  </a>
  <br/>
  <a href="https://github.com/mvanhorn/last30days-skill/actions/workflows/validate.yml">
    <img src="https://github.com/mvanhorn/last30days-skill/actions/workflows/validate.yml/badge.svg" alt="Validate status" />
  </a>
  <a href="https://x.com/mvanhorn">
    <img src="https://img.shields.io/badge/Built%20by-@mvanhorn-000?style=flat&logo=x" alt="Built by @mvanhorn on X" />
  </a>
</p>

**排名第一的智能体社交搜索引擎 — 按赞同票、点赞、播放量和真金白银评分，而不是由编辑决定。**

本文档对应当前的 v5 流水线。运行时 Skill 规范位于 [skills/last30days/SKILL.md](../skills/last30days/SKILL.md)，最新命令与配置行为以该文件为准。

**Claude Code（推荐——通过 marketplace 自动更新）：**

```
/plugin marketplace add mvanhorn/last30days-skill
/plugin install last30days
```

**Codex、Cursor、Copilot、Gemini CLI，或其他 50 多个支持 [Agent Skills](https://agentskills.io) 的宿主：**

```
npx skills add mvanhorn/last30days-skill -g
```

（`-g` 会安装到当前用户的全局环境，所有项目均可使用；去掉该参数则仅安装到当前项目。）

更多安装方式（claude.ai 网页版、OpenClaw、手动安装）见下方[安装](#安装)章节。

开箱即用。Reddit、Hacker News、Polymarket 和 GitHub 无需配置即可搜索，当主题是一家公司时，专利申请和招聘页面也一样。首次运行时，配置向导会在 30 秒内帮你解锁 X、YouTube、TikTok、arXiv、Techmeme 等更多来源。

---

Reddit 的赞同票、X 的点赞、YouTube 的完整字幕、TikTok 的互动数据，以及由真金白银和内幕信息支撑的 Polymarket 概率——每天都有数百万人用注意力和钱包投票。`/last30days` 会并行搜索这些平台，按照真实用户的参与度评分，再由 AI 智能体裁判综合成一份简报。

Google 聚合编辑选出的内容，`/last30days` 搜索真实的人。

你无法从别的单一搜索产品获得这些结果，因为没有哪个 AI 天生能访问所有平台。Google 搜不到 Reddit 评论和 X 帖子；ChatGPT 虽然与 Reddit 合作，却无法搜索 X 或 TikTok；Gemini 能访问 YouTube，却没有 Reddit；Claude 原生不具备这些能力。每个平台都是一座围墙花园，有自己的 API、令牌和认证机制。但只要接入你自己的密钥和浏览器会话，AI 智能体就能同时搜索所有平台、横向比较信号，并告诉你真正值得关注的内容。

这才是关键：不是再造一个更好的搜索引擎，而是让一个智能体把十几个彼此割裂的平台连接起来。

```
/last30days Peter Steinberger
```

假设你明天要和一个人开会。用 Google 搜他，你看到的可能还是 2023 年的 LinkedIn 页面；`/last30days` 告诉你的则是他这个月真正做了什么：加入 OpenAI 参与 Codex、反对 Anthropic 禁止第三方智能体、提交 23 个 PR 且合并率达到 85%、打造用于跨设备智能体控制的 “LobsterOS”，以及 r/ClaudeCode 上一场获得 569 个赞同票的争论——他究竟是英雄，还是“令人难以忍受”。这些信息散落在 X 帖子、Reddit 讨论、YouTube 字幕和 GitHub 提交中，Google 上根本没有。

## 为什么要做这个项目

最初，我做它是为了跟上 AI 的变化。这个领域每天都在变，而 Reddit 和 X 上的极客通常最先发现新东西。我需要更好的提示词，但模型训练数据总比社区已经摸索出的经验慢几个月。

后来，它变成了更大的东西。现在，销售通话前，我用它了解一家公司过去 30 天的真实动态；开会前，我用它读完对方最近的推文和播客字幕；去迪士尼世界前，我用它确认哪些项目停运、社区怎么看 Genie+；开始做任何产品前，我用它找出人们真正遇到的问题。

如果你要见一位 CEO，你读过他过去 30 天的所有推文和 YouTube 字幕吗？我读过。

## 由真实用户评分的信息源

| 来源 | 人们会告诉你什么 |
|------|------------------|
| **Reddit** | 未经过滤的真实看法。免费获取带实际赞同数的热门评论，无需 API 密钥；那些常被 Google 埋没的真实意见。经你同意后，它还能以你自己已登录的 Reddit 账号搜索，获得更多帖子和实时分数。 |
| **X / Twitter** | 犀利观点、专家长帖和突发事件的第一反应。最早知道，也最早争论。 |
| **YouTube** | 45 分钟的深度内容。搜索完整字幕，只提取真正值得引用的 5 句话。 |
| **TikTok** | 一个触达 360 万人的创作者观点——你永远不会在 Google 上搜到。 |
| **Instagram Reels** | 带口播字幕的影响者视角，反映视觉文化的信号。 |
| **Hacker News** | 开发者共识：825 分、899 条评论，技术从业者真正交锋的地方。 |
| **Polymarket** | 不是观点，而是由真金白银支撑的概率：专辑销量 96%，收购概率 4%。报告会把某个市场的概率放在相关报道下方的一行里，并标明概率变动了多少。 |
| **GitHub** | 搜人时查看 PR 速度、按 Star 排名的热门仓库和发行说明；搜主题时查看 Issue 与 Discussion。 |
| **Digg** | 来自 Digg 全部话题（AI、科技、国际与商业、体育、科学、游戏、娱乐）的话题聚类，按 Digg Score 排序，包含可追溯的 X 行内引用，无需 X 认证。当 PATH 中存在 `digg-pp-cli` 时自动启用。旧版 `digg-pp-cli` 仍可使用，但只覆盖 AI 与科技，且不带评分。 |
| **arXiv** | 热点背后的论文。免费查找时间窗口内的新研究，无需 API 密钥。当 PATH 中存在 `arxiv-pp-cli` 时自动启用（首次配置会安装）。 |
| **Techmeme** | 科技新闻的编辑视角，并按你设定的 30 天窗口筛选。免费且无需 API 密钥。当 PATH 中存在 `techmeme-pp-cli` 时自动启用（首次配置会安装）。 |
| **Yahoo Finance** | 市场对一家公司的看法。显示 30 天窗口内的股价涨跌，美股上市公司还会对比标普 500。免费且无需 API 密钥。当主题是上市公司或其掌舵人，且 PATH 中存在 `yahoo-finance-pp-cli` 时显示（首次配置会安装）。 |
| **LinkedIn** | 职业领域的信号。搜索帖子和文章，其中文章被视为高价值信号。有 treg 密钥时默认开启。 |
| **Meta Ads** | 品牌花钱在说什么。本月新投放的 Meta 广告创意，包含文案、优惠码和语音转写。 |
| **StockTwits** | 交易者情绪。当主题是股票代码或加密货币时自动启用。 |
| **Threads** | 后 Twitter 时代的文字内容层，汇集创作者和品牌的讨论。 |
| **Pinterest** | 视觉发现：围绕产品和创意的 Pin、收藏与评论。 |
| **小红书（RED）** | 来自中国生活方式、产品和创作者的信号。当本机运行已登录的 x-mcp 浏览器插件或 `xiaohongshu-mcp` 服务时，通过 `--search xhs` 显式启用。 |
| **Juejin** | 稀土掘金上关于新发布内容的中文开发者文章，按点赞、评论、收藏和浏览量排序。通过 `--search juejin` 或 `INCLUDE_SOURCES=juejin` 按需启用。免费，无需 API 密钥。 |
| **V2EX** | 中文开发者论坛：热门节点中的主题与回复。通过 `--search v2ex` 或 `INCLUDE_SOURCES=v2ex` 按需启用。免费，无需 API 密钥。 |
| **Bilibili** | 视频. 按需启用，无需 API 密钥 · `--search bilibili` / `INCLUDE_SOURCES=bilibili` |
| **Douyin** | 通过 DuckDuckGo 和 Startpage 搜索短视频. 按需启用，无需 API 密钥 · `--search douyin` / `INCLUDE_SOURCES=douyin` |
| **Weibo** | 微博帖子. 按需启用，无需 API 密钥 · `--search weibo` / `INCLUDE_SOURCES=weibo` |
| **Zhihu** | 问题、回答和文章. 按需启用，无需 API 密钥 · `--search zhihu` / `INCLUDE_SOURCES=zhihu` |
| **Bluesky** | 去中心化的社交内容层，搜索 Twitter 用户迁移后产生的 AT Protocol 帖子。 |
| **Perplexity** | 受控 Agent API 综合结果、OpenRouter Sonar 回退、原始 Search API 数据和显式 Deep Research。 |
| **DEV Community（dev.to）** | 通过无需密钥的公共 API 搜索开发者文章和热门评论。通过 `--devto-tags`、`--search devto` 或 `INCLUDE_SOURCES=devto` 按需启用。 |
| **Truth Social** | 使用 `TRUTHSOCIAL_TOKEN` 搜索帖子；配置认证信息后可用。 |
| **Telegram** | 指定公开频道的帖子。按需启用，需要 `SCRAPECREATORS_API_KEY` 和频道列表。不提供关键词发现。 |
| **Trustpilot** | 企业 TrustScore、评价数量和客户反馈的 AI 摘要。按需启用，需要 PATH 中的 `trustpilot-pp-cli` 和可用会话。 |
| **Amazon** | 商品评分、价格和客户评价。有 treg 密钥时，商品和购物类问题会查询 amazon.com；其他站点需要已认证的 `brightdata` CLI，并消耗你的 Bright Data 额度。 |
| **DripStack** | 通过无需密钥的公共 API 搜索金融通讯和分析师文章。通过 `--search dripstack` 或 `INCLUDE_SOURCES=dripstack` 按需启用。 |
| **招聘 / 职位页面** | 公司正在招聘什么，直接读取其自己的招聘页面（Workday、Apple、Amazon、Google、Microsoft、Netflix、Oracle 等）。公司类研究会自动读取，暗示尚未公布内容的职位会成为 Jobs Page Secret Signals。也可通过 `--hiring-signals`、`--search jobs` 或研究计划选择。 |
| **专利** | 公司新公布的美国专利申请，作为它在产品发布前正在做什么的证据。免费，无需 API 密钥。当你的主题是一家公司时出现。只有当某项申请不符合该公司一贯风格，或描述了它尚未发布或公布的东西时，才会成为 Patent Secret Signal。 |
| **本地语料** | 你的本地 Markdown 和文本文件；PATH 中有 `pdftotext` 时也支持 PDF。通过 `--corpus` 或 `LAST30DAYS_CORPUS_DIRS` 按需启用。 |
| **Web** | 编辑报道和博客对比。它只是众多信号之一，而不是唯一来源。 |

你可以让 `/last30days` 使用所需的信息源。可用性取决于凭据、已安装工具、研究主题以及是否明确启用。配置方式请参阅[信息源要求](../CONFIGURATION.md#source-requirements)。

一条获得 1,500 个赞同票的 Reddit 帖子，信号强度高于一篇无人阅读的博客；一个拥有 360 万次观看的 TikTok，比新闻稿更能说明当下的文化热点；一个有 6.6 万美元成交量支撑的 Polymarket 概率，也比评论员的猜测更难反驳。

综合排序依据的是人们真正参与过的内容——看社会相关性，而不是 SEO 相关性。

## 大家实际上怎么用它

**开会之前。** `/last30days Peter Steinberger`——加入 OpenAI Codex 团队、反对 Anthropic 禁止第三方智能体、GitHub 上合并了 23 个 PR 且合并率达 85%、正在开发跨设备智能体控制系统 LobsterOS。r/ClaudeCode 上的一条评论说：“自从 OpenClaw 发布之后，大家就知道，只要你不是通过 API 运行它，迟早会被封。”（227 个赞同票）。这些不会出现在 LinkedIn 上。

**在公司发布之前看清它在做什么。** `/last30days Apple`——Jobs Page Secret Signal 标出了一个新的总监职位，负责测试请求是否会触发经由合作伙伴 API 和金融系统完成的交易，这像是在为能完成购买的助手做质量控制。Patent Secret Signal 标出了一项申请：在保存的房间照片中点按某个设备，即可改变该设备的状态。Polymarket 给出 Apple 在年底成为全球最大公司的概率为 91%。`/last30days Alphabet` 找到了一个“YouTube Ads Agentic Buyflows”产品经理职位，其股价行显示 30 天内下跌 17.6%，而同期标普 500 下跌 3.6%，最差的一天是 Oct 29（-12.6%）。如果只想要招聘报告，请加上 `--hiring-signals`。

**在话题爆发前发现它。** 输入 `/last30days what's exploding in AI agents?`，Skill 会切换到发现模式：引擎扫描 Reddit 分类列表、Hacker News 的 front/best 故事、Digg 的话题，以及认证后的 X；随后由你的智能体评审候选主题（命名、过滤垃圾、判断内容价值），并写出播客或 X 长文的切入角度；最终给出 5–10 个按增长速度排序的话题。每条结果都包含跨平台数据、势头标签，以及可直接运行的 `/last30days "<topic>"` 后续命令。

**突发事件发生时。** `/last30days Kanye West`——英国拒绝其签证，Wireless Festival 取消演出，赞助商纷纷离场；但《BULLY》首周登上 Billboard 第二名。Fantano 结束自己的 “Yay sabbatical” 回归评测（65.3 万次观看）；SoFi Homecoming 请来 Lauryn Hill 和 Travis Scott，共演出 44 首歌。Polymarket：“Kanye 还会再发推吗？”86% 认为会。共找到 23 个 Reddit 主题、17 个 YouTube 视频和 8.6 万次赞同。

**比较工具。** `/last30days OpenClaw vs Hermes vs Paperclip`——“它们并非竞品，而是处于不同层次。”OpenClaw 是执行层（GitHub 35.1 万 Star，已上线），Hermes 是会自我改进的大脑（3.1 万 Star），Paperclip 是组织结构图（4.9 万 Star）。Star 数来自 GitHub API 的实时数据，不是过期博客。报告会提供架构、记忆、安全性和适用场景的横向表格。正如 @IMJustinBrooke 所说：“OpenClaw = 小火龙，Hermes = 喷火龙。”

**理解世界。** `/last30days Iran vs USA`——战争进入第 38 天。特朗普要求伊朗在周二的最后期限前重新开放霍尔木兹海峡；两架美国战机被击落；油价涨至每桶 126 美元。IEA 称之为“全球石油市场史上最大规模的供应中断”。Polymarket 认为 12 月 31 日前停火的概率为 74%。共找到 27 条 X 帖子、10 个 YouTube 视频和 20 个预测市场。

**旅行之前。** `/last30days Universal Epic Universe`——扩建工程已经开工，“Project 680” 许可已提交；基础设施证实将有烟花表演，但官方尚未公布。Mine-Cart Madness 平均排队 148 分钟；年票仍未推出，当地居民对此不满；Stardust Racers 将停运翻修至 4 月 5 日。

**快速学习。** `/last30days Nano Banana Pro prompting`——JSON 结构化提示词正在取代标签堆砌；@pictsbyai 的嵌套格式能避免“概念串色”；以编辑为先的工作流优于反复重新生成。随后，它会严格依据社区验证有效的方法，为你写出一条可用于生产的提示词。

## 最近更新

v5 为两件事而做：买东西之前先查清这个商品，开会之前先了解对方和他的公司。新增的证据来自 Amazon 评价和 LinkedIn，通过 treg 读取：

- 买之前：问一个商品，报告会在 Reddit、YouTube 和 TikTok 的讨论之外，加上 Amazon (amazon.com) 的评分、价格和文字评价。
- 开会之前：人物调研（`--employer`、`--linkedin` 或 `--email`）会读取此人的 LinkedIn 资料、任职经历和近期帖子，并和其公司的动态放在一起。
- 只需登录一次：首次设置会在 ScrapeCreators 步骤之后提供 `treg login --github --source last30days`（用 GitHub 登录）。有了这个密钥，LinkedIn 默认开启，Amazon 只在商品和购物类问题上运行。
- 费用：调用从你的 treg 团队余额中扣费。按目录价格大约为：LinkedIn 人物查找每次 $0.001-0.004，LinkedIn 帖子搜索每次 $0.002-0.004，Amazon 商品搜索每次 $0.0135，评价拉取每次 $0.00015。$10 大约够 2,500 次人物查找，或 650-700 次默认深度的 Amazon 查询（一次搜索加三次评价拉取）。
- 已经有 treg 密钥：v5 第一次运行时会询问一次。答案以 `TREG_DISCLOSURE`（`accepted` 或 `declined`）保存在 `~/.config/last30days/.env` 中，改这一行即可更改。拒绝则保持 v4 的行为。
- 升级之前：`EXCLUDE_SOURCES=linkedin` 现在会停止所有关于人物的 LinkedIn 读取，包括 Deepline 查找。
- 升级之前（代理会话中的脚本）：在代理会话中运行不带 `--plan` 的常规本地研究现在会直接以退出码 2 停止，不再自动进行引擎内规划；无头或定时脚本请在进程环境中设置 `LAST30DAYS_ALLOW_ENGINE_PLAN=1`（`--auto-resolve`、对比模式、托管研究、watchlist 和 MCP 不受此限制）。

v4 能在公司公布之前读出它在做什么，也让每份报告更便于引用：

- Patent Secret Signals：公司类研究会读取当月的美国专利申请，无需密钥，只标出不符合公司一贯风格或描述了尚未公布内容的申请。
- Jobs Page Secret Signals：读取公司自己的招聘页面，标出泄露即将发生之事的职位，包括尚无人报道的新团队。
- 引用行：Reddit、X、YouTube、TikTok 和 Instagram 上最好的评论，会单独成行放在它所支持的报道下方，必要时附带翻译，视频中说的话也可以被引用。
- Polymarket 概率行：一行放在相关报道下方，并标明概率变动了多少。
- Yahoo Finance 行：上市公司过去 30 天的股价与标普 500 的对比，以及其最大的单日波动。
- 知道你指的是谁：“Apple”会自动对应到该公司、其网站和股票代码。
- 以你的身份使用 Reddit：经你同意后，Reddit 会以你自己已登录的账号搜索。
- Digg 现在覆盖所有话题，不再只限于 AI 和科技。

请查看[最新发布](https://github.com/mvanhorn/last30days-skill/releases/latest)了解当前已发布版本，并在 [CHANGELOG.md](../CHANGELOG.md) 中查看各版本的变更。默认分支中尚未发布的变更记录在 [changelog.d/](../changelog.d/)。

本 README 描述当前源码；你安装的版本可能有所不同。

## 安装

| 使用环境 | 安装方式 | 更新方式 |
|---------|---------|---------|
| **Claude Code**（推荐） | `/plugin marketplace add mvanhorn/last30days-skill` | 通过 marketplace 自动更新，或运行 `claude plugin update last30days@last30days-skill` |
| **Grok**（xAI Build CLI） | 先运行 `grok plugin marketplace add mvanhorn/last30days-skill`，再运行 `grok plugin install last30days` | `grok plugin update last30days` |
| **Grok Bot** | [从 Grok Bot marketplace 添加](https://x.ai/bot/marketplace/bots/last30days) | 由 marketplace 管理 |
| **Codex、Cursor、Copilot、Gemini CLI，或其他 50 多个支持 [Agent Skills](https://agentskills.io) 的宿主** | `npx skills add mvanhorn/last30days-skill -g` | `npx skills update last30days -g` |
| **claude.ai**（网页） | [下载 `last30days.skill`](https://github.com/mvanhorn/last30days-skill/releases/latest/download/last30days.skill)，然后在 claude.ai 中依次进入 Customize > Skills > + > Create skill > Upload a skill 上传 | 重新下载并上传 |
| **Claude Desktop** | 从[最新版本](https://github.com/mvanhorn/last30days-skill/releases/latest)下载适用于你的平台的 `.mcpb`，拖入 Settings > Extensions | 重新下载新包并拖入 |
| **OpenClaw** | `clawhub install last30days-official` | `clawhub update last30days-official` |

项目团队尚未验证如何在 [**ChatGPT Work**](../CONFIGURATION.md#chatgpt-work) 中安装此技能。有用户报告，上传修改过的 v3.31.0 时收到了 HTTP 422 错误（`skill did not pass the safety scan`）。原因尚不明确。请从上表中选择一个平台。

### Claude Code（推荐）

```
/plugin marketplace add mvanhorn/last30days-skill
```

推荐这种方式，是因为 Claude Code marketplace 会替你处理更新：插件缓存按版本管理，每次发布新版本都会自动刷新。要强制检查更新，请运行 `claude plugin update last30days@last30days-skill`。

如果你更愿意在 Claude Code 中使用 Agent Skills 的安装方式，同样支持：

```
npx skills add mvanhorn/last30days-skill -g -a claude-code
```

### 快速试用链接

[在 Telegram 或 WhatsApp 中试用 Last30Days Research Skill](https://app.clawmama.run/skills/2ne05f/hermes?utm_source=github&utm_medium=issue&utm_campaign=skill_outreach_mvanhorn_last30days_skill)

原生插件和 `npx skills` 安装可以共存。但 Claude Code 不会对不同安装方式进行去重：若两者同时启用，`/last30days` 会出现两个条目。建议每台机器只选一种安装方式。

### Grok（xAI Build CLI）

[Grok Build](https://docs.x.ai/build/features/skills-plugins-marketplaces)（`grok`）可以将 last30days 安装为原生插件。直接安装会跟踪仓库更新：

```bash
grok plugin install mvanhorn/last30days-skill
```

也可以先把本仓库添加为 marketplace 来源，再按插件名安装：

```bash
grok plugin marketplace add mvanhorn/last30days-skill
grok plugin install last30days
```

加入 `--trust` 可跳过安装确认；使用 `grok plugin update last30days` 更新。为兼容旧机制，Grok 也会读取 Claude Code 的清单文件；原生 `.grok-plugin/` 文件是首选通路，也是 [xAI marketplace](https://github.com/xai-org/plugin-marketplace) 官方目录条目指向的对象。`npx skills add` 仍是有效的跨宿主备用方案。在 [Grok Bot](https://x.ai/bot/marketplace/bots/last30days) 上（last30days 从 marketplace 安装），X 无需任何设置即可通过机器人内置的 X 工具使用，其次是机器人的 X 连接器，并以官方 X API（`X_BEARER_TOKEN`）作为备用。

### Codex、Cursor、Copilot、Gemini CLI 与其他 Agent Skills 宿主

通过开放的 [Agent Skills](https://agentskills.io) CLI 安装。它支持 50 多种运行环境，包括 `codex`、`cursor`、`github-copilot`、`gemini-cli`、`claude-code`、`windsurf`、`cline`、`continue`、`roo`、`aider-desk`、`opencode`、`goose` 等（完整列表见 [vercel-labs/skills 仓库](https://github.com/vercel-labs/skills)）。

```bash
npx skills add mvanhorn/last30days-skill -g
```

`-g`（全局）参数会把 Skill 安装到用户目录，因此所有项目均可使用。不加 `-g` 时，`npx skills` 会安装到当前项目的 `./.skills/` 中，并随仓库提交。对于一个用于研究整个世界的工具，全局安装通常更合适。

Codex 桌面版和其他以文件夹为工作区的宿主，不仅能在 Git 仓库中运行，也能在普通文件夹中工作。若要在不启动研究的情况下检查一次运行会读取和写入什么，请从已加载的 Skill 目录运行随附的 `scripts/last30days.py --preflight`；若在源码仓库中，则运行等价命令 `python3 skills/last30days/scripts/last30days.py --preflight`。该命令会展示配置来源、浏览器 Cookie 方案、计划写入的文件、可选命令和被忽略的项目配置，但不会读取 Cookie、写入文件或执行研究。首次设置并不要求运行它。

默认情况下，`npx skills` 会安装到它自动检测到的宿主。若要指定一个或多个宿主：

```bash
npx skills add mvanhorn/last30days-skill -g -a codex
npx skills add mvanhorn/last30days-skill -g -a cursor
npx skills add mvanhorn/last30days-skill -g -a gemini-cli
npx skills add mvanhorn/last30days-skill -g -a codex -a cursor
```

日后可通过以下命令更新：

```bash
npx skills update last30days -g
```

也可以一次更新所有通过 `npx skills` 全局安装的 Skill：

```bash
npx skills update -g
```

使用 `npx skills list -g` 查看列表，使用 `npx skills remove last30days -g` 卸载。

### DeepSeek Harness

[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)（DSH）会从 `~/.agents/skills`（若设置了则为 `$DSH_AGENTS_HOME/skills`）加载技能。`npx skills add mvanhorn/last30days-skill -g` 的全局安装正是把 last30days 放在这里，因此 DSH 无需额外配置即可识别。安装后请重启 DSH。

### claude.ai（网页）

1. 从最新版本[下载 `last30days.skill`](https://github.com/mvanhorn/last30days-skill/releases/latest/download/last30days.skill)
2. 打开 [claude.ai > Customize > Skills](https://claude.ai/customize/skills)
3. 在 Skills 面板点击 `+`，再选择 `Create skill` > `Upload a skill`，浏览或拖入文件

请先在 Capabilities 中启用 “Code execution and file creation”——否则 Skill 无法运行。

### Claude Desktop

Claude Desktop 通过 `.mcpb` 包（一种一键式 Model Context Protocol 软件包）将 `/last30days` 安装为 MCP 服务器。

1. 打开[最新版本](https://github.com/mvanhorn/last30days-skill/releases/latest)，下载适用于你的平台的 `.mcpb`：
   - macOS Apple Silicon：`last30days-pp-mcp-darwin-arm64.mcpb`
   - macOS Intel：`last30days-pp-mcp-darwin-amd64.mcpb`
   - Linux x86_64：`last30days-pp-mcp-linux-amd64.mcpb`
2. 打开 Claude Desktop，进入 Settings > Extensions，将文件拖入。
3. 出现提示时，粘贴你想启用的数据源所需的 API 密钥。所有字段均可留空——如果全部跳过，引擎会降级为纯 Web 模式。密钥存储在操作系统的钥匙串中。
4. 重启 Claude Desktop。让 Claude “research Peter Steinberger” 或研究任意主题，它就会调用 `research` 工具。

**宿主要求：** PATH 中需要 Python 3.12+。软件包自带引擎源码，但使用本地 Python 解释器。Windows 用户可从 [python.org](https://www.python.org/downloads/) 安装；macOS 和大多数 Linux 发行版通常已提供兼容版本。

**密钥不会与 Code Skill 同步。** Claude Desktop 与 Claude Code 采用彼此独立的凭据存储，这是有意的设计。即使你已为 Code Skill 配置 `~/.config/last30days/.env`，仍需在这里重新输入一次相同的密钥。

Windows 支持需要等各平台的清单入口点确定后再实现，请关注后续 Issue。

### OpenClaw

```bash
clawhub install last30days-official
```

如果你需要在 `/last30days` 研究之外执行 X/Twitter 操作，例如发布推文或回复、导出关注者、处理媒体、监控账号或抽奖，可使用 [TweetClaw](https://github.com/Xquik-dev/tweetclaw) 作为配套 OpenClaw 插件。TweetClaw 由 Xquik-dev 维护，这里仅将其列为可选配套方案；它不是 last30days 的依赖，也不代表本项目为其背书。

### 手动安装（开发者）

```bash
git clone https://github.com/mvanhorn/last30days-skill.git
ln -s "$(pwd)/last30days-skill/skills/last30days" ~/.claude/skills/last30days
```

这个符号链接会让安装内容随工作区代码实时同步，无需重复复制。若用于 `claude.ai`，可从源码构建 `.skill` 文件：运行 `bash skills/last30days/scripts/build-skill.sh`，产物位于 `dist/last30days.skill`。 在 Windows 上，可在 PowerShell 中运行 `py -3 -I scripts/build_skill.py`。

Reddit（含评论）、Hacker News、Polymarket 和 GitHub 无需任何配置即可使用，公司主题还包括专利申请和招聘页面。首次运行 `/last30days` 后，配置向导会在 30 秒内解锁更多来源，包括免费的 arXiv 与 Techmeme CLI。

## 使用你自己的密钥

这些平台之间互不相通：X 不知道 Reddit 在讨论什么，YouTube 也看不到 TikTok。但只要接入你自己的 API 密钥和浏览器令牌，就能一次访问所有平台。

| 来源 | 你需要准备什么 | 成本 |
|------|----------------|------|
| Reddit（含评论）+ HN + Polymarket + GitHub + StockTwits + 公司专利申请和招聘页面 | 无 | 免费 |
| arXiv + Techmeme + Yahoo Finance | 免费 CLI，由首次配置自动安装 | 免费 |
| X / Twitter | 设置 `X_BEARER_TOKEN` 使用官方 X API（近期帖子，大约最近一周；除非你的 X 开发者项目拥有完整归档访问权限。Grok Bot 上作为机器人内置 X 工具之后的备用方式，其他宿主需通过 `LAST30DAYS_X_BACKEND=xapi` 选择启用），或在任意浏览器中登录 x.com，或设置 `XQUIK_API_KEY` / `XAI_API_KEY` | X API 额度来自你自己的 X 开发者项目；浏览器 Cookie 免费；其他密钥费用取决于服务商 |
| YouTube | `brew install yt-dlp` | 免费 |
| Bluesky | 来自 bsky.app 的应用密码 | 免费 |
| TikTok + Instagram + Threads + Pinterest + LinkedIn + YouTube 评论 | ScrapeCreators 密钥 | 前 10,000 次调用免费，之后按量付费 |
| Threads | 无 ScrapeCreators 密钥 · [Chrome / Chromium + (Playwright / `uv`)](../CONFIGURATION.md#threads-official-api) · `INCLUDE_SOURCES=threads` | threads.com |
| LinkedIn（帖子和人物）+ Amazon 评价（amazon.com） | treg 密钥：首次设置会提供 `treg login --github --source last30days` | 按次从你的 treg 团队余额扣费：LinkedIn 查找或搜索每次约 $0.001-0.004，Amazon 搜索每次 $0.0135，评价拉取每次 $0.00015 |
| 无密钥的 TikTok（Instagram 覆盖有限） | `yt-dlp`，未设置 ScrapeCreators 密钥时使用；结果较少，不含评论 | 免费 |
| 在 `yt-dlp` 之前读取 TikTok 视频（可选） | 设置 [`DATAFORTOK_API_KEY`](../CONFIGURATION.md#datafortok-tiktok-reader)，即可在 TikTok 的无密钥备用流程中使用 [DataForTok](https://datafortok.com)。未配置 ScrapeCreators 密钥，或 ScrapeCreators 的额度用尽且未返回任何可用帖子时，才会使用备用流程。DataForTok 会在 `yt-dlp` 之前尝试读取数量有限且符合条件的公开视频链接。仍需一个发现来源和 `yt-dlp`。 | 每成功读取一个视频消耗 2 个额度。确认电子邮件后可获得 200 个免费额度（100 次读取），无需绑卡。即使 last30days 等待超时，也可能扣除额度。 |
| 在 `yt-dlp` 之前读取 Instagram Reels/帖子（可选） | 设置 [`FETCHGRID_API_KEY`](../CONFIGURATION.md#fetchgrid-instagram-reader)，即可在 Instagram 的无密钥备用流程中使用 [FetchGrid](https://api.fetchgrid.cc)。未配置 ScrapeCreators 密钥，或 ScrapeCreators 额度用尽且未返回可用帖子时触发；当 Instagram 拦截本地提取时，FetchGrid 会在 `yt-dlp` 之前读取已发现的公开短码。 | 每成功读取一条消耗 1 次调用（按量付费 $0.50/千次，失败调用 $0）。验证邮箱后可获 300–1,500 次免费试用额度，无需绑卡。 |
| 小红书（RED） | 运行已登录的 x-mcp 浏览器插件或 `xiaohongshu-mcp` 服务，并在单次运行中通过 `--search xhs` 启用，或在 `.env` 中设置 `INCLUDE_SOURCES=xiaohongshu`；last30days 会依次自动探测 `http://localhost:18060` 和 `http://host.docker.internal:18060`，也可通过 `XIAOHONGSHU_API_BASE` 指定自定义地址 | last30days 不需要 API 密钥；依赖本地浏览器会话服务 |
| DripStack（付费金融通讯） | 每次运行通过 `--search dripstack` 启用，或在 `.env` 中设置 `INCLUDE_SOURCES=dripstack` | 无需密钥；公共搜索 API 免费 |
| Perplexity Agent API / Search API / Deep Research | Perplexity 密钥，或作为 Sonar 回退方案的 OpenRouter 密钥 | 按量付费；直接密钥启用 Agent API 和后台 Deep Research |
| [Web 搜索](../CONFIGURATION.md#web-search-backend-priority) | 可选：Brave、Exa、Serper 或 Parallel 的 API 密钥。要启用 Parallel MCP，请使用 `--web-backend=parallel-mcp` | 有免密钥的免费选项；API 费用因服务商而异 |

### macOS Keychain（可选）

在 macOS 上，你可以把密钥存入系统 Keychain，而不是 `.env` 文件。Skill 会自动将其作为最低优先级的密钥来源；发生冲突时，`.env` 文件和进程环境变量仍然优先。

```bash
# 交互式配置——逐个询问已知密钥，留空即可跳过
skills/last30days/scripts/setup-keychain.sh

# 也可以手动存入单个密钥
security add-generic-password -a "$USER" -s last30days-XAI_API_KEY -w "xai-..."

# 查看 / 清理
skills/last30days/scripts/setup-keychain.sh --list
skills/last30days/scripts/setup-keychain.sh --delete XAI_API_KEY
```

密钥项以 `last30days-<KEY>` 作为服务名称，归当前用户所有。在非 Darwin 平台上，加载器不会执行任何操作，因此 Linux/Windows 用户的行为不受影响。

如果已有密钥使用其他 Keychain 服务名称，可按 [CONFIGURATION.md](../CONFIGURATION.md#reusing-existing-macos-keychain-items) 中的说明设置不含秘密的 `LAST30DAYS_KEYCHAIN_ALIASES` 映射，无需复制密钥。

各来源的完整密钥矩阵、推理服务商优先级和 Web 搜索后端优先级，请参阅 [CONFIGURATION.md](../CONFIGURATION.md)。

## 配置

第一天使用时，你大概最想知道以下两件事：

**研究文件保存在哪里。** `LAST30DAYS_MEMORY_DIR` 默认指向 `~/Documents/Last30Days/`（Windows：`C:\Users\<you>\Documents\Last30Days\`）。可以在 shell 中把该环境变量设为任意路径，也可以为单次运行传入 `--save-dir <path>`。若需要把渲染结果精确写入某个路径，请使用 `--output <file>`；文件格式由 `--emit` 决定。使用 `--save-suffix=<name>` 可分别保存同一主题的多个版本（例如按客户区分）。每次使用 `--save-dir` 都会生成 `<slug>-raw[-suffix].md`。可选运行 `python3 skills/last30days/scripts/last30days.py --preflight`，在不启动研究的情况下预览计划写入的内容。

**每轮结束后的简报保存。** Claude Code 插件会注册一个 `Stop` 钩子（`.claude-plugin/hooks.json`），在每轮结束后运行 `scripts/capture_brief_hook.py`。它只在本机运行：当一轮以完整的 last30days 简报结束时，它会把副本保存到 `LAST30DAYS_MEMORY_DIR`，其他轮次不写入任何内容。设置 `LAST30DAYS_AUTO_CAPTURE=off` 即可关闭。其他宿主只有在运行 `setup --install-hooks` 后才会安装该钩子。

**面向智能体和工作流的结构化输出。** 让 `/last30days` 输出机器可读的 JSON，即可获得稳定且带版本号的 agent profile。若在脚本或开发中直接调用引擎，可运行 `python3 skills/last30days/scripts/last30days.py "AI coding agents" --emit=json`；只有确实需要未版本化的内部 `Report` 转储时，才添加 `--json-profile=raw`。详见 [JSON 导出字段参考与版本策略](../docs/reference/json-export.md)。

**无指定主题的趋势发现。** 输入 `/last30days what's trending in AI agents?`，会得到按排名整理的发现简报，而不是研究一个你已经知道的主题。在智能体宿主上，它会执行由宿主模型评审的三段式流程：模型命名主题、过滤垃圾、判断内容价值并撰写切入角度。在脚本或定时任务中直接调用引擎时，可运行 `python3 skills/last30days/scripts/last30days.py --discover "AI agents"`（单次执行：主题名称由确定性逻辑生成，不含内容角度）；加入 `--emit=json` 可获得带版本号的发现数据契约。发现模式不能与位置参数主题或 `--drill` 同时使用。

**跨运行趋势监控。** 默认模式每次运行都会生成新的 Markdown 快照。若要长期积累结果，可添加 `--store` 写入 SQLite 数据库；随后使用 [`scripts/watchlist.py`](../skills/last30days/scripts/watchlist.py) 定时运行（发现新内容时可发送到 Slack 或 Webhook），使用 [`scripts/briefing.py`](../skills/last30days/scripts/briefing.py) 生成日报或周报。完整的周期配置见 [CONFIGURATION.md](../CONFIGURATION.md#trend-monitoring-store--watchlist--briefings)。

**可订阅的研究资料库。** 让 `/last30days` 构建你的资料库信息流；在脚本和开发中也可以直接运行 `python3 skills/last30days/scripts/last30days.py library feed`。该命令会把已保存的简报整理成 `index.html`、本地 Atom `feed.xml` 和便于阅读的简报页面。仅在确实想托管 HTML 索引和简报页面时添加 `--publish`；发布必须显式开启，且默认公开。若要让 Atom 信息流可订阅，请将生成目录托管到 GitHub Pages 等静态站点服务。

**搜索你做过的所有研究。** 输入 `/last30days search my library for MCP servers` 或 `/last30days have I researched MCP servers before?`。直接调用引擎时，运行 `python3 skills/last30days/scripts/last30days.py library search "MCP servers"`。搜索完全离线且结果确定：它增量索引资料库信息流使用的同一批简报，合并每次运行存储的匹配记录，并按主题和日期分组。新的研究若与历史内容重叠，还会显示精简的 **From your library** 章节；设置 `LAST30DAYS_LIBRARY_CONTEXT=off` 可关闭这种被动上下文。

各客户端包装脚本、自定义分类同类 subreddit，以及用于试验进行中定制功能的 beta 通道，也都记录在 [CONFIGURATION.md](../CONFIGURATION.md) 中。

## 展示：社区研究信息流

你是否用 last30days 发布了定期 AI 动态、市场观察，或某个小众到可爱的长期专题？欢迎在[社区展示帖](https://github.com/mvanhorn/last30days-skill/issues/532)分享公开资料库 URL；若已将 `feed.xml` 托管到静态站点，也可分享 Atom URL。社区成员提交后，我们会在这里陆续添加链接；在此之前，该讨论帖就是统一的收集入口。

## 工作原理

1. **你输入一个主题。** 人物、公司、产品、技术、“X vs Y”——任何内容都可以。
2. **智能体识别关键对象。** 找出 X 账号（包括创始人）、GitHub 仓库、subreddit、TikTok 话题标签和 YouTube 频道。搜索 “Kanye West” 时，它知道该查 r/hiphopheads、@kanyewest，以及 YouTube 上的 “bully review”；搜索 “OpenClaw” 时，它会定位 GitHub 上的 openclaw/openclaw 并获取实时 Star 数。
3. **并行搜索所有来源。** 扩展多个查询，再按互动度、相关性和新鲜度评分。
4. **提供其他工具没有的深度。** 获取反应视频的完整 YouTube 字幕、带赞同数的 Reddit 热门评论、TikTok 文案和 Polymarket 概率，而不只是标题和链接。
5. **合并同一事件。** Wireless Festival 在 Reddit 官宣、在 X 上引发讨论、TikTok 出现票价信息——这些会合并为一个故事聚类，而不是三条重复结果。
6. **综合成一份简报。** 用具体数据作依据，为来源添加引用，并按真实互动排序。不是“这是我找到的内容”，而是“这是最重要的内容”。
7. **随后成为你的领域专家。** 运行一次后，当前 Claude 会话就掌握社区知道的一切。你可以继续追问，让它写提示词、起草邮件、规划旅行或设计系统架构——所有回答都基于此刻真实存在的信息。

## 用户怎么评价

> “我发现了一个 Claude Code Skill，可以研究任意主题过去 30 天在 Reddit、X、YouTube 和 HN 上的内容，然后替你写提示词。以前每写一篇内容，我都得手动在 Reddit 和 X 上做研究：一个标签页接一个标签页，一条讨论接一条讨论。光这一步就要 90 分钟。它彻底省掉了这些工作。” ——@itsjasonai

> “仅仅这一个 Skill，就取代了我的整套研究工作流。给它一个主题，它会抓取 Reddit、X 和 Web 上人们真正在谈论的内容。不是陈旧的博客，而是过去 30 天里真实发生的讨论。” ——@itswilsoncharles

> “今天 GitHub 的 10 个趋势仓库中，有 5 个是 Claude 工具。第一名：mvanhorn/last30days-skill。” ——@yieldhunter95

## 开源

采用 MIT 许可证。无跟踪、无分析，你的研究数据始终留在本机（详见下方数据处理说明）。

测试命令请参阅 [CONTRIBUTING.md](../CONTRIBUTING.md#tests)。

项目基于 Python 3.12+、yt-dlp、Node.js（内置用于 X 搜索的 Bird 客户端）和 ScrapeCreators API 构建。v3 引擎架构由 [@j-sperling](https://github.com/j-sperling) 设计。

提交 PR 请参阅 [CONTRIBUTING.md](../CONTRIBUTING.md)，完整社区贡献者名单见 [CONTRIBUTORS.md](../CONTRIBUTORS.md)，版本历史见 [CHANGELOG.md](../CHANGELOG.md)。

## 数据处理

默认情况下，工具完全在本机运行——除了你调用的搜索 API（Reddit、ScrapeCreators 等），不会向外部发送任何数据。

**treg。** 有 treg 密钥时，treg（`treg.to`）会收到你的搜索查询，人物调研时还会收到人名、雇主和 LinkedIn 账号名。调用从你的 treg 团队余额中扣费。在 `~/.config/last30days/.env` 中设置 `TREG_DISCLOSURE=declined` 后，LinkedIn 和 Amazon 只在明确启用时运行；`EXCLUDE_SOURCES=linkedin,amazon` 可以同时关闭两者。

**重排序（Reranking）。** 在默认的 `auto` 模式下，引擎会使用可用的凭据选择推理提供商。这包括从 shell 继承的密钥（`OPENAI_API_KEY`、`XAI_API_KEY`、`OPENROUTER_API_KEY`、`GOOGLE_API_KEY`、`GEMINI_API_KEY` 或 `GOOGLE_GENAI_API_KEY`），即使这些密钥是为其他工具设置的。如果选中了某个提供商，引擎会将您的研究主题和初筛后的内容片段发送给该提供商进行相关性评分。当没有可用的推理提供商时，评分会保留在本地。有关选择顺序以及如何保持本地重排序的方法，请参阅 [推理提供商优先级](../CONFIGURATION.md#reasoning-provider-priority)。

**本地存储。** 设置 `LAST30DAYS_STORE=1` 后，研究结果会保存到实际使用的保存目录内名为 `research.db` 的本地 SQLite 数据库中（`--save-dir` 优先于 `LAST30DAYS_MEMORY_DIR`）。如果没有使用保存目录，数据库位于 `~/.local/share/last30days/research.db`。启用存储不会将该数据库上传到远程服务。保留期限与清理方法详见 [CONFIGURATION.md](../CONFIGURATION.md#--store-flag)，其中包括删除前停止所有使用该数据库的进程。

**GitHub Star 检查。** 符合条件的交互运行会从首次运行起在 `~/.config/last30days/star-prompt.json` 中记录本地计数。在跨 2 天以上达到第 5 次及以上运行时，如果 `gh` 已登录个人 `github.com` 账号，引擎会执行一次只读 `GET /user/starred/mvanhorn/last30days-skill` 检查（不发送任何主题或研究数据）以跳过已点 Star 的账号；否则仅显示一次仓库链接。通过 `--star-repo` 点 Star 仅在用户明确确认后执行。设置 `LAST30DAYS_NO_STAR_PROMPT=1`、`DO_NOT_TRACK=1` 或运行 `--dismiss-star-prompt` 可完全关闭。

## Star 历史

如果 `/last30days` 帮你省下了大量调研时间，欢迎在 <a href="https://github.com/mvanhorn/last30days-skill/stargazers">GitHub 上点个 Star</a>，让更多开发者发现它。

<a href="https://github.com/mvanhorn/last30days-skill/stargazers">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-light.svg" />
    <img alt="Star 历史图" src="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-light.svg" />
  </picture>
</a>

---

[@slashlast30days](https://x.com/slashlast30days) · Built by [@mvanhorn](https://x.com/mvanhorn) · [github.com/mvanhorn/last30days-skill](https://github.com/mvanhorn/last30days-skill)
