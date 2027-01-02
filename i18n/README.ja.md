# /last30days

[English](../README.md) | [Français](README.fr.md) | [Deutsch](README.de.md) | [Español](README.es.md) | [Português (Brasil)](README.pt-BR.md) | 日本語 | [简体中文](README.zh-CN.md) | [繁體中文](README.zh-TW.md) | [العربية](README.ar.md) | [فارسی](README.fa.md) | [Türkçe](README.tr.md) | [Tiếng Việt](README.vi.md) | [Русский](README.ru.md) | [Українська](README.uk.md) | [Bahasa Indonesia](README.id.md) | [한국어](README.ko.md)

<p align="center">
  <img src="../media/pr-assets/last30days-ad.gif" width="720" alt="last30days - the #1 agentic social search engine that searches people, not editors" />
</p>

<p align="center">
  <a href="https://github.com/mvanhorn/last30days-skill">
    <img src="https://img.shields.io/badge/%231-Repository%20Of%20The%20Day-6f42c1?style=for-the-badge&logo=github&label=GITHUB%20TRENDING" alt="GitHub Trending #1 Repository Of The Day" />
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

**No.1のエージェント型ソーシャル検索エンジン — 編集者ではなく、アップボート・いいね・再生数・実際に動いたお金でランク付けします。**

このREADMEは現行のv5パイプラインについて説明しています。実行時のスキル仕様は [skills/last30days/SKILL.md](../skills/last30days/SKILL.md) にあり、コマンドとセットアップの挙動についてはそちらが最新かつ正式なものです。

**Claude Code(推奨 — マーケットプレイス経由で自動更新):**
```
/plugin marketplace add mvanhorn/last30days-skill
/plugin install last30days
```

**Codex、Cursor、Copilot、Gemini CLI、その他50以上の [Agent Skills](https://agentskills.io) ホスト:**
```
npx skills add mvanhorn/last30days-skill -g
```
(`-g` を付けるとユーザー単位でグローバルにインストールされ、すべてのプロジェクトで使えます。プロジェクト単位に限定したい場合はこのフラグを外してください。)

その他のインストール方法(claude.aiのウェブ版、OpenClaw、手動)は下の [インストール](#インストール) セクションにあります。

設定は不要です。Reddit、HN、Polymarket、GitHub はすぐに使えます。トピックが企業なら、特許出願と採用ページも同様です。一度実行すれば、セットアップウィザードが30秒で X、YouTube、TikTok、arXiv、Techmeme などを有効にします。

---

Reddit のアップボート。X のいいね。YouTube の文字起こし。TikTok のエンゲージメント。実際のお金とインサイダー情報に裏打ちされた Polymarket のオッズ。つまり、毎日何百万人もの人が自分の注意と財布で投票しているということです。/last30days はそのすべてを並行して検索し、実際に人々が反応したかどうかでスコアを付け、AIエージェントが判定役となって1本のブリーフにまとめます。

Google は編集者を束ねます。/last30days は人を検索します。

この検索は他のどこでも手に入りません。単独のAIがすべてにアクセスできないからです。Google の検索は Reddit のコメントにも X の投稿にも届きません。ChatGPT は Reddit と提携していますが、X も TikTok も検索できません。Gemini には YouTube がありますが Reddit がありません。Claude はそのどれもネイティブには持っていません。どのプラットフォームも、独自のAPI・独自のトークン・独自の認証を備えた閉じた庭です。しかし自分のキーとブラウザセッションを持ち込めば、AIエージェントが一度にすべてを検索し、互いに突き合わせてスコアを付け、本当に重要なことを教えてくれるようになります。

そこが突破口です。優れた検索エンジンが1つ増えるという話ではありません。断絶していた十数のプラットフォームを、エージェントが橋渡しするのです。

```
/last30days Peter Steinberger
```

明日、打ち合わせがあるとします。その人を Google で調べると、出てくるのは2023年の LinkedIn です。/last30days なら、その人が今月実際にやっていることが分かります。Codex に取り組むため OpenAI に参加し、サードパーティ製エージェントを禁じた Anthropic の方針と争い、23本のPRをマージ率85%で送り、デバイスをまたいでエージェントを操作する「LobsterOS」を作っていて、さらに r/ClaudeCode では彼が英雄なのか「鼻につく」のかという議論が569アップボートを集めている。それらは X の投稿、Reddit のスレッド、YouTube の文字起こし、GitHub のコミットに散らばっていて、どれも Google には出てきませんでした。

## なぜ作ったのか

AIの動きに追いつくために作りました。何もかもが日々変わり、Reddit と X の濃い人たちがいつも真っ先に把握しています。もっと良いプロンプトが必要でしたが、学習データはコミュニティがすでに突き止めたことより常に数か月遅れていました。

ただ、そこからもっと大きなものになりました。今では商談の前に走らせて、その会社について直近30日間の実情を押さえます。打ち合わせの前には、相手の最近のツイートやポッドキャストの文字起こしを読むために。ディズニー・ワールドに行く前には、どのアトラクションが休止中で、Genie+ についてコミュニティが何と言っているかを知るために。何かを作り始める前には、人々が実際にどんな問題にぶつかっているかを知るために。

CEOと会うとして、直近30日間のツイートと YouTube の文字起こしを全部読んできましたか。私は読んでいます。

## 人々がスコアを付けた情報源

| 情報源 | 人々が教えてくれること |
|--------|--------------------------|
| **Reddit** | フィルターのかかっていない本音。実際のアップボート数付きのトップコメントが、無料・APIキーなしで手に入ります。Google が埋もれさせてしまう本当の意見です。ご自身のログイン済み Reddit アカウントとして検索することもでき（許可した場合のみ）、より多くのスレッドとリアルタイムのスコアが得られます。 |
| **X / Twitter** | 勢いのある一言、専門家のスレッド、速報への最初の反応。誰よりも早く知り、誰よりも早く議論が始まります。 |
| **YouTube** | 45分の掘り下げ。文字起こし全文を検索し、引用に値する5つの文だけを取り出します。 |
| **TikTok** | Google では絶対に見つからない切り口で360万人に届いているクリエイター。 |
| **Instagram Reels** | 話した内容の文字起こし付きで届く、インフルエンサーの視点。ビジュアル文化のシグナルです。 |
| **Hacker News** | 開発者の総意。825ポイント、899コメント。技術寄りの人たちが本気で議論している場所です。 |
| **Polymarket** | 意見ではなく、オッズ。実際のお金が裏付けています。アルバムの売上に96%、買収に4%といった具合です。レポートは、関連するストーリーの下に市場のオッズを1行で示し、どれだけ動いたかも添えます。 |
| **GitHub** | 人物について: PRの勢い、スター数の多いリポジトリ、リリースノート。トピックについて: Issue と Discussion。 |
| **Digg** | Digg のすべてのトピック(AI、テック、世界とビジネス、スポーツ、科学、ゲーム、エンタメ)から集めたストーリークラスター。Digg Score の順に並び、X の投稿を出典をたどれるインライン引用として付け、X の認証は不要です。`digg-pp-cli` が PATH にあると自動的に有効になります。古い `digg-pp-cli` も引き続き動作しますが、対象は AI とテックのみで、スコアは付きません。 |
| **arXiv** | 話題の裏側にある論文。対象期間に出た新しい研究が、無料・APIキーなしで手に入ります。`arxiv-pp-cli` が PATH にあると自動的に有効になります(初回セットアップでインストールされます)。 |
| **Techmeme** | テックニュースの編集レイヤーを、対象の30日間に絞って取得します。無料・APIキーなし。`techmeme-pp-cli` が PATH にあると自動的に有効になります(初回セットアップでインストールされます)。 |
| **Yahoo Finance** | 企業に対する市場の評価。対象の30日間の株価の変動を、米国上場銘柄では S&P 500 と並べて示します。無料・APIキーなし。トピックが上場企業またはその経営トップで、`yahoo-finance-pp-cli` が PATH にあるときに表示されます(初回セットアップでインストールされます)。 |
| **LinkedIn** | ビジネス面のシグナル。投稿と記事を拾い、記事は強いシグナルとして重み付けします。treg のキーがあれば既定で有効です。 |
| **Meta Ads** | ブランドが費用を払って発信しているメッセージ。今月配信を開始した Meta 広告のコピー、プロモコード、音声の書き起こしを拾います。 |
| **StockTwits** | トレーダーの温度感。調べる対象が銘柄コードや暗号資産のときに自動で有効になります。 |
| **Threads** | Twitter 以後のテキストの層。クリエイターやブランドの会話です。 |
| **Pinterest** | ビジュアル起点の発見。プロダクトやアイデアに対するピン・保存・コメント。 |
| **Xiaohongshu(RED)** | 中国のライフスタイル・プロダクト・クリエイターのシグナル。ログイン済みの x-mcp ブラウザプラグイン、または `xiaohongshu-mcp` サービスがローカルで動いているときに、`--search xhs` で明示的に指定して使います。 |
| **Juejin** | リリースされたばかりの話題を扱う中国の開発者記事。いいね・コメント・保存・閲覧数で順位付けします。`--search juejin` または `INCLUDE_SOURCES=juejin` で有効にします。無料で、API キーは不要です。 |
| **V2EX** | 中国の開発者フォーラム。主要トピックのスレッドと返信を取得します。`--search v2ex` または `INCLUDE_SOURCES=v2ex` で有効にします。無料で、API キーは不要です。 |
| **Bilibili** | 動画. API キー不要、任意で有効化 · `--search bilibili` / `INCLUDE_SOURCES=bilibili` |
| **Douyin** | DuckDuckGo と Startpage で短い動画を検索. API キー不要、任意で有効化 · `--search douyin` / `INCLUDE_SOURCES=douyin` |
| **Weibo** | 短文投稿. API キー不要、任意で有効化 · `--search weibo` / `INCLUDE_SOURCES=weibo` |
| **Zhihu** | 質問、回答、記事. API キー不要、任意で有効化 · `--search zhihu` / `INCLUDE_SOURCES=zhihu` |
| **Bluesky** | 分散型のソーシャル層。Twitter 以後の移住で生まれた AT Protocol の投稿です。 |
| **Perplexity** | 制御された Agent API の統合、OpenRouter の Sonar フォールバック、Search API の生の結果、明示的な Deep Research。 |
| **DEV Community (dev.to)** | 公開 API で開発者の記事とトップコメントを検索します。キーは不要です。`--devto-tags`、`--search devto`、または `INCLUDE_SOURCES=devto` で有効にします。 |
| **Truth Social** | `TRUTHSOCIAL_TOKEN` で投稿を検索します。認証情報の設定後に利用できます。 |
| **Telegram** | 指定した公開チャンネルの投稿。任意で有効にし、`SCRAPECREATORS_API_KEY` とチャンネル一覧が必要です。キーワードによるチャンネル発見は行いません。 |
| **Trustpilot** | 企業の TrustScore、レビュー件数、顧客の声の AI 要約。任意で有効にし、PATH 上の `trustpilot-pp-cli` と利用可能なセッションが必要です。 |
| **Amazon** | 商品の評価、価格、カスタマーレビュー。treg のキーがあれば、商品や買い物に関する質問で amazon.com を調べます。ほかのストアには認証済みの `brightdata` CLI が必要で、Bright Data のクレジットを使用します。 |
| **DripStack** | 公開 API で金融ニュースレターとアナリストの記事を検索します。キーは不要です。`--search dripstack` または `INCLUDE_SOURCES=dripstack` で有効にします。 |
| **求人 / 採用ページ** | 企業が何を採用しているかを、その企業自身の採用ページから読み取ります(Workday、Apple、Amazon、Google、Microsoft、Netflix、Oracle など)。企業トピックでは自動的に読み込まれ、未発表の何かを匂わせる職種は Jobs Page Secret Signals になります。`--hiring-signals`、`--search jobs`、または調査計画でも選択できます。 |
| **特許** | 企業が出願した米国特許の新規公開を、製品が出る前に何を作っているかを示す根拠として扱います。無料、API キー不要。トピックが企業のときに表示されます。出願が Patent Secret Signal になるのは、その企業らしくない場合、またはまだ出荷も発表もしていないものを説明している場合だけです。 |
| **ローカルコーパス** | ローカルの Markdown・テキストファイル。`pdftotext` が PATH 上にあれば PDF も対象です。`--corpus` または `LAST30DAYS_CORPUS_DIRS` で有効にします。 |
| **Web** | 編集記事や、ブログの比較記事。数あるシグナルの1つであって、唯一のものではありません。 |

必要な情報源を含めるよう `/last30days` に依頼してください。利用できる情報源は、認証情報、インストール済みのツール、調査対象、明示的な有効化によって異なります。設定方法は[情報源の要件](../CONFIGURATION.md#source-requirements)を参照してください。

1,500アップボートの Reddit スレッドは、誰にも読まれなかったブログ記事よりも強いシグナルです。360万回再生の TikTok は、プレスリリースよりも「今、文化的に何が効いているか」を語ります。6.6万ドルの出来高に裏打ちされた Polymarket のオッズは、評論家の当て推量よりも反論しにくいものです。

この統合処理は、実在の人々が実際に反応したかどうかで順位を付けます。SEO上の関連性ではなく、社会的な関連性です。

## みんなが実際に使っている場面

**打ち合わせの前に。** `/last30days Peter Steinberger` — OpenAI の Codex チームに参加、サードパーティ製エージェントを禁じた Anthropic の方針と対立、GitHub で23本のPRをマージ率85%でマージ、デバイスをまたいでエージェントを操作する LobsterOS を開発中。r/ClaudeCode では「OpenClaw が出てからずっと、API 以外の経路で動かせばいずれBANされると広く知られていた」(227アップボート)。これは LinkedIn には載っていません。

**製品が出る前に企業が何を作っているかを見るために。** `/last30days Apple` — Jobs Page Secret Signal は、リクエストがパートナー API や金融システムを通る取引を引き起こすかをテストする新しいディレクターの職を検出しました。購入まで完了するアシスタントの品質管理のように読めます。Patent Secret Signal は、部屋の保存写真の中の機器をタップして、その機器の状態を変える出願を検出しました。Polymarket は、Apple が年末に世界最大の企業になる確率を91%としました。`/last30days Alphabet` では「YouTube Ads Agentic Buyflows」のプロダクトマネージャー職が見つかり、株価の行は30日間で17.6%下落(同期間のS&P 500は3.6%下落)、最悪の日は Oct 29(-12.6%)でした。採用のみのレポートにしたい場合は `--hiring-signals` を追加してください。

**ピークを迎える前の話題を見つけるために。** `/last30days what's exploding in AI agents?` と尋ねると、スキルはディスカバリーモードに切り替わります。エンジンが Reddit のカテゴリー一覧、Hacker News のフロントページとベストストーリー、Digg のストーリー、そして認証済みであれば X を横断してさらいます。次にエージェントが候補を審査し(名前の妥当性、ノイズの除去、記事になるか)、ポッドキャストや X 記事の切り口を書きます。最後に、勢いの強さで並べた5〜10件のトピックが返ってきます。各結果には情報源をまたいだ数値、モメンタムのラベル、そしてそのまま実行できる `/last30days "<topic>"` が付いてきます。

**何かが出たとき。** `/last30days Kanye West` — イギリスがビザを却下、Wireless Festival は中止、スポンサーは離脱。それでも BULLY は Billboard 初登場2位。Fantano は「Yay sabbatical」から復帰してレビューを公開(65.3万回再生)。SoFi Homecoming では Lauryn Hill と Travis Scott を迎えて44曲を披露。Polymarket では「Kanye はまたツイートするか?」が「はい」86%。Reddit のスレッド23件、YouTube の動画17本、アップボート8.6万件。

**ツールを比べるために。** `/last30days OpenClaw vs Hermes vs Paperclip` — 「これらは競合ではなくレイヤーだ」。OpenClaw は実行を担うレイヤー(GitHub スター35.1万、稼働中)、Hermes は自己改善する頭脳(スター3.1万)、Paperclip は組織図(スター4.9万)。スター数は古いブログ記事からではなく GitHub API からその場で取得しています。アーキテクチャ、メモリ、セキュリティ、向いている用途を並べた比較表付き。@IMJustinBrooke いわく「OpenClaw = ヒトカゲ、Hermes = リザードン」。

**世界の動きを理解するために。** `/last30days Iran vs USA` — 開戦から38日目。トランプ大統領はイランに対し、ホルムズ海峡の再開について火曜日を期限とする最後通告。米軍機2機が撃墜。原油は1バレル126ドル。IEA はこれを「世界の石油市場の歴史上最大の供給途絶」と呼びました。Polymarket では12月31日までの停戦が74%。X の投稿27件、YouTube の動画10本、予測市場20件。

**旅行の前に。** `/last30days Universal Epic Universe` — 拡張エリアはすでに着工済み。「Project 680」の建設許可が申請されています。花火ショーはインフラの痕跡から確認できるものの、まだ発表はありません。待ち時間は Mine-Cart Madness が平均148分。年間パスはまだ出ておらず、地元の人たちは不満を漏らしています。Stardust Racers は4月5日まで改修で運休。

**手早く学ぶために。** `/last30days Nano Banana Pro prompting` — JSON で構造化したプロンプトが、タグの寄せ集めに取って代わりつつあります。@pictsbyai の入れ子形式は「コンセプトの混線」を防ぎます。作り直すより、編集を前提にしたワークフローのほうが結果が出ます。そのうえで、コミュニティが「これは効く」と言った内容をそのまま使って、実運用向けのプロンプトを書いてくれます。

## 最近の変更

v5 は 2 つの用途のために作りました。買う前に商品を確かめること、そして会う前に相手とその会社を調べることです。新しく加わる根拠は Amazon のレビューと LinkedIn で、treg 経由で読み取ります。

- 買う前に: 商品について尋ねると、Reddit、YouTube、TikTok の声に加えて、Amazon (amazon.com) の評価、価格、レビュー本文がレポートに入ります。
- 会う前に: 人物の調査 (`--employer`、`--linkedin`、`--email`) では、その人の LinkedIn プロフィール、職歴、最近の投稿を、会社の動きと並べて読み取ります。
- サインインは 1 回: 初回セットアップで、ScrapeCreators の手順のすぐ後に `treg login --github --source last30days` (GitHub でのサインイン) を提案します。このキーがあれば LinkedIn は既定で有効になり、Amazon は商品や買い物に関する質問のときだけ実行されます。
- 費用: 呼び出しは treg のチーム残高から請求されます。カタログ価格でおおよそ、LinkedIn の人物検索 1 回 $0.001-0.004、LinkedIn の投稿検索 1 回 $0.002-0.004、Amazon の商品検索 1 回 $0.0135、レビュー取得 1 回 $0.00015 です。$10 で人物検索なら約 2,500 回、既定の深さの Amazon 調査 (検索 1 回とレビュー取得 3 回) なら 650-700 回ほどです。
- すでに treg のキーをお持ちの場合: v5 の初回実行で一度だけ確認します。回答は `~/.config/last30days/.env` に `TREG_DISCLOSURE` (`accepted` または `declined`) として保存され、その行を書き換えれば変更できます。断った場合は v4 の挙動のままです。
- アップグレードの前に: `EXCLUDE_SOURCES=linkedin` は、Deepline での検索も含め、人物に関する LinkedIn の読み取りをすべて止めるようになりました。
- アップグレードの前に (エージェント経由のスクリプト): エージェントセッション内から `--plan` なしで通常のローカル調査を実行すると、内部プランニングを行わず終了コード 2 で停止するようになりました。ヘッドレスや cron スクリプトではプロセス環境変数に `LAST30DAYS_ALLOW_ENGINE_PLAN=1` を設定してください (`--auto-resolve`、比較、ホスト実行、watchlist、MCP は対象外です)。

v4 は、企業が発表する前にその動きを読み取り、すべてのレポートをより引用しやすくします。

- Patent Secret Signals: 企業トピックではその月の米国特許出願をキーなしで読み取り、その企業らしくないもの、または未発表のものを説明している出願だけを検出します。
- Jobs Page Secret Signals: 企業自身の採用ページを読み取り、これから起こることを示す職種(まだ誰も報じていない新チームを含む)を検出します。
- 引用行: Reddit、X、YouTube、TikTok、Instagram の最良のコメントが、それが裏付けるストーリーの下に独立した行として並びます。必要に応じて翻訳され、動画の中で語られた一言も引用できます。
- Polymarket のオッズ行: 関連するストーリーの下に1行で、オッズがどれだけ動いたかを添えて表示します。
- Yahoo Finance の行: 上場企業の直近30日間の株価を S&P 500 と並べて表示し、1日で最も大きく動いた日も添えます。
- 誰のことかを理解: 「Apple」は、その企業、サイト、ティッカーに自動的に解決されます。
- あなたとしての Reddit: 許可すると、Reddit をご自身のログイン済みアカウントとして検索します。
- Digg は AI とテックだけでなく、すべてのトピックをカバーします。

現在公開されているバージョンは[最新リリース](https://github.com/mvanhorn/last30days-skill/releases/latest)、各バージョンの変更内容は [CHANGELOG.md](../CHANGELOG.md) を参照してください。デフォルトブランチの未リリースの変更は [changelog.d/](../changelog.d/) に記録されています。

この README は現在のソースコードを説明しています。インストール済みのバージョンとは異なる場合があります。

## インストール

| 環境 | インストール | 更新 |
|---------|---------|---------|
| **Claude Code**(推奨) | `/plugin marketplace add mvanhorn/last30days-skill` | マーケットプレイス経由で自動、または `claude plugin update last30days@last30days-skill` |
| **Grok**(xAI Build CLI) | `grok plugin marketplace add mvanhorn/last30days-skill` のあとに `grok plugin install last30days` | `grok plugin update last30days` |
| **Grok Bot** | [Grok Bot マーケットプレイスから追加](https://x.ai/bot/marketplace/bots/last30days) | マーケットプレイスが管理 |
| **Codex、Cursor、Copilot、Gemini CLI、その他50以上の [Agent Skills](https://agentskills.io) ホスト** | `npx skills add mvanhorn/last30days-skill -g` | `npx skills update last30days -g` |
| **claude.ai**(ウェブ) | [`last30days.skill` をダウンロード](https://github.com/mvanhorn/last30days-skill/releases/latest/download/last30days.skill)し、claude.ai > Customize > Skills > + > Create skill > Upload a skill からアップロード | ダウンロードし直してアップロードし直す |
| **Claude Desktop** | [お使いのプラットフォーム向けの `.mcpb` をダウンロード](https://github.com/mvanhorn/last30days-skill/releases/latest)し、Settings > Extensions にドラッグ | ダウンロードし直して新しいバンドルをドラッグ |
| **OpenClaw** | `clawhub install last30days-official` | `clawhub update last30days-official` |

本プロジェクトでは、[**ChatGPT Work**](../CONFIGURATION.md#chatgpt-work) へのインストール方法をまだ確認できていません。v3.31.0 に変更を加えてアップロードした利用者から、HTTP 422（`skill did not pass the safety scan`）が返されたとの報告がありました。原因は不明です。上の表から利用するプラットフォームを選んでください。

### Claude Code(推奨)

```
/plugin marketplace add mvanhorn/last30days-skill
```

Claude Code のマーケットプレイスが更新を代わりにやってくれるため、これが推奨です。プラグインのキャッシュはバージョン管理されていて、新しいリリースが公開されると自動で更新されます。`claude plugin update last30days@last30days-skill` を実行すれば、その場で確認を強制できます。

Claude Code で Agent Skills 経由のインストールを使いたい場合も、それはそれで対応しています。

```
npx skills add mvanhorn/last30days-skill -g -a claude-code
```

### クイック試用リンク

[Telegram または WhatsApp で Last30Days Research Skill を試す](https://app.clawmama.run/skills/2ne05f/hermes?utm_source=github&utm_medium=issue&utm_campaign=skill_outreach_mvanhorn_last30days_skill)

ネイティブプラグインと `npx skills` でのインストールは共存できます。ただし Claude Code はインストール方法をまたいだ重複排除を行いません。マーケットプレイス版のプラグインと `npx skills` のコピーを両方とも有効にしていると、`/last30days` が2件表示されます。1台につきインストール方法は1つにしてください。

### Grok(xAI Build CLI)

[Grok Build](https://docs.x.ai/build/features/skills-plugins-marketplaces)(`grok`)は last30days をネイティブプラグインとしてインストールします。直接インストールする場合はリポジトリを追跡します。

```bash
grok plugin install mvanhorn/last30days-skill
```

あるいは、このリポジトリをマーケットプレイスのソースとして追加してから、プラグイン名でインストールすることもできます。

```bash
grok plugin marketplace add mvanhorn/last30days-skill
grok plugin install last30days
```

インストール時の確認を省きたい場合は `--trust` を付けてください。更新は `grok plugin update last30days` です。Grok は互換性のために Claude Code のマニフェストも読みますが、第一の経路はネイティブの `.grok-plugin/` のペアで、[xAI のマーケットプレイス](https://github.com/xai-org/plugin-marketplace)への公式掲載もこちらを指しています。`npx skills add` は、どのホストでも使える代替手段として引き続き有効です。[Grok Bot](https://x.ai/bot/marketplace/bots/last30days)(last30days はマーケットプレイスからインストールされます)では、X は設定不要でボットの組み込み X ツールを通じて動作し、次にボットの X コネクタ、公式 X API（`X_BEARER_TOKEN`）がバックアップになります。

### Codex、Cursor、Copilot、Gemini CLI、その他の Agent Skills ホスト

オープンな [Agent Skills](https://agentskills.io) の CLI からインストールします。`codex`、`cursor`、`github-copilot`、`gemini-cli`、`claude-code`、`windsurf`、`cline`、`continue`、`roo`、`aider-desk`、`opencode`、`goose` など50以上のホストに対応しています(全一覧は [vercel-labs/skills リポジトリ](https://github.com/vercel-labs/skills)にあります)。

```bash
npx skills add mvanhorn/last30days-skill -g
```

`-g`(グローバル)フラグを付けるとユーザーディレクトリにインストールされ、スキルをすべてのプロジェクトで使えます。`-g` を付けない場合、`npx skills` はプロジェクト内の `./.skills/` にインストールし、リポジトリと一緒にコミットされます。世界中を調べるためのツールなので、通常はグローバルが向いています。

Codex のデスクトップ版など、フォルダ単位で動くホストは、Git リポジトリでも普通のフォルダでも動作します。調査を始めずに読み書き予定を確認するには、読み込み済みのスキルディレクトリから同梱の `scripts/last30days.py --preflight` を実行してください。ソースをチェックアウトしている場合、同等のコマンドは `python3 skills/last30days/scripts/last30days.py --preflight` です。設定の取得元、ブラウザのクッキーをどう扱う予定か、どのファイルを書き込む予定か、任意で使えるコマンド、無視されるプロジェクト設定を表示します。クッキーの読み取りもファイルの書き込みも調査の実行もしません。初回セットアップでは必須ではありません。

既定では、`npx skills` が検出したホスト向けにインストールされます。特定のホスト(または複数)を指定するには次のようにします。

```bash
npx skills add mvanhorn/last30days-skill -g -a codex
npx skills add mvanhorn/last30days-skill -g -a cursor
npx skills add mvanhorn/last30days-skill -g -a gemini-cli
npx skills add mvanhorn/last30days-skill -g -a codex -a cursor
```

あとから更新するには次のようにします。

```bash
npx skills update last30days -g
```

`npx skills` でグローバルに入れたものをまとめて更新することもできます。

```bash
npx skills update -g
```

一覧表示と削除は `npx skills list -g` と `npx skills remove last30days -g` で行えます。

### DeepSeek Harness

[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)（DSH）は `~/.agents/skills`（設定されていれば `$DSH_AGENTS_HOME/skills`）からスキルを読み込みます。`npx skills add mvanhorn/last30days-skill -g` によるグローバルインストールは last30days をこの場所に置くため、追加設定なしで DSH から使えます。インストール後に DSH を再起動してください。

### claude.ai(ウェブ)

1. 最新リリースから [`last30days.skill` をダウンロード](https://github.com/mvanhorn/last30days-skill/releases/latest/download/last30days.skill)します
2. [claude.ai > Customize > Skills](https://claude.ai/customize/skills) を開きます
3. Skills パネルの `+` ボタンをクリックし、`Create skill` > `Upload a skill` と進んで、ファイルを選択するかドロップします

先に Capabilities で「Code execution and file creation」を有効にしてください。これがないとスキルは動きません。

### Claude Desktop

Claude Desktop では、`.mcpb` バンドル(ワンクリック版の Model Context Protocol パッケージ)を使って `/last30days` を MCP サーバーとしてインストールします。

1. [最新リリース](https://github.com/mvanhorn/last30days-skill/releases/latest)を開き、お使いのプラットフォーム向けの `.mcpb` をダウンロードします:
   - macOS Apple Silicon: `last30days-pp-mcp-darwin-arm64.mcpb`
   - macOS Intel: `last30days-pp-mcp-darwin-amd64.mcpb`
   - Linux x86_64: `last30days-pp-mcp-linux-amd64.mcpb`
2. Claude Desktop を開き、Settings > Extensions に移動して、ファイルをドラッグします。
3. 求められたら、有効にしたい情報源のAPIキーを貼り付けます。どの項目も任意です。すべて省略した場合、エンジンはウェブのみのモードに切り替わります。キーはOSのキーチェーンに保存されます。
4. Claude Desktop を再起動します。Claude に「Peter Steinberger について調べて」などと頼めば、`research` ツールが呼び出されます。

**ホスト側の要件:** PATH の通った Python 3.12以上。バンドルにはエンジンのソースが含まれますが、実行にはローカルの Python インタプリタを使います。Windows では [python.org](https://www.python.org/downloads/) からインストールしてください。macOS とたいていの Linux ディストリビューションには、対応するバージョンが最初から入っています。

**キーは Claude Code のスキルとは共有されません。** Claude Desktop と Claude Code は、設計上それぞれ別に認証情報を保管しています。Claude Code のスキル用にすでに `~/.config/last30days/.env` を設定していても、ここで同じキーをもう一度だけ入力する必要があります。

Windows のサポートは、マニフェストのプラットフォーム別エントリーポイントが整理されるまで見送りとなっており、専用のIssueで追跡しています。

### OpenClaw

```bash
clawhub install last30days-official
```

`/last30days` の調査以外で X/Twitter を操作したい場合 — ツイートや返信の投稿、
フォロワーのエクスポート、メディアの扱い、モニタリング、プレゼント企画の抽選など —
には、OpenClaw の補助プラグインとして [TweetClaw](https://github.com/Xquik-dev/tweetclaw)
を使ってください。TweetClaw は Xquik-dev が管理しており、ここでは任意の補助的な
選択肢として挙げているだけです。last30days の依存でも推奨でもありません。

### 手動インストール(開発者向け)

```bash
git clone https://github.com/mvanhorn/last30days-skill.git
ln -s "$(pwd)/last30days-skill/skills/last30days" ~/.claude/skills/last30days
```

シンボリックリンクにしておけば、編集するたびに作業ツリーとインストール先が同期するので、コピーし直す必要はありません。`claude.ai` 用には、ソースから `.skill` ファイルをビルドしてください。`bash skills/last30days/scripts/build-skill.sh` で `dist/last30days.skill` が生成されます。 Windows では PowerShell で `py -3 -I scripts/build_skill.py` を実行してください。

Reddit(コメント込み)、Hacker News、Polymarket、GitHub はすぐに使えます。企業トピックでは特許出願と採用ページも同様です。設定は不要です。`/last30days` を一度実行すれば、セットアップウィザードが30秒でさらに多くの情報源を有効にします。無料の arXiv と Techmeme の CLI も含まれます。

## 自分のキーを持ち込む

これらのプラットフォーム同士には何のつながりもありません。X は Reddit が何を考えているかを知りませんし、YouTube に TikTok は見えていません。しかし自分のAPIキーとブラウザのトークンを持ち込めば、それらすべてに一度にアクセスできるようになります。

| 情報源 | 必要なもの | 費用 |
|---------|---------------|------|
| Reddit(コメント込み)+ HN + Polymarket + GitHub + StockTwits + 企業の特許出願と採用ページ | 不要 | 無料 |
| arXiv + Techmeme + Yahoo Finance | 無料のCLI。初回セットアップが自動でインストールします | 無料 |
| X / Twitter | 公式 X API 用に `X_BEARER_TOKEN` を設定（最近の投稿、およそ直近 1 週間分。X 開発者プロジェクトにフルアーカイブ検索のアクセスがある場合を除く。Grok Bot ではボットの組み込み X ツールの次のバックアップ、それ以外のホストでは `LAST30DAYS_X_BACKEND=xapi` でオプトイン）するか、任意のブラウザで x.com にログインするか、`XQUIK_API_KEY` / `XAI_API_KEY` を設定 | X API のクレジットはご自身の X 開発者プロジェクトから消費。ブラウザのクッキーは無料。その他のキーの料金は提供元によります |
| YouTube | `brew install yt-dlp` | 無料 |
| Bluesky | bsky.app のアプリパスワード | 無料 |
| TikTok + Instagram + Threads + Pinterest + LinkedIn + YouTube のコメント | ScrapeCreators のキー | 1万リクエストまで無料、以降は従量課金 |
| Threads | ScrapeCreators キーなし · [Chrome / Chromium + (Playwright / `uv`)](../CONFIGURATION.md#threads-official-api) · `INCLUDE_SOURCES=threads` | threads.com |
| LinkedIn (投稿と人物) + Amazon レビュー (amazon.com) | treg のキー: 初回セットアップで `treg login --github --source last30days` を提案 | treg のチーム残高から呼び出しごとに請求: LinkedIn の検索 1 回約 $0.001-0.004、Amazon の検索 1 回 $0.0135、レビュー取得 1 回 $0.00015 |
| キーなしの TikTok（Instagram は限定的） | `yt-dlp`。ScrapeCreators のキーがないときに使われます。取得件数は少なめで、コメントは取得しません | 無料 |
| `yt-dlp` の前に行う TikTok 動画の読み取り（任意） | TikTok のキー不要のフォールバックで [DataForTok](https://datafortok.com) を使用するには、[`DATAFORTOK_API_KEY`](../CONFIGURATION.md#datafortok-tiktok-reader) を設定します。ScrapeCreators のキーが未設定の場合か、クレジットを使い切って利用できる投稿を取得できなかった場合に、この経路を使います。DataForTok は対象となる公開動画 URL の一部を、`yt-dlp` より先に件数を制限して取得します。検索用のソースと `yt-dlp` は引き続き必要です。 | 動画の取得に成功すると、1 件につき 2 クレジットを消費します。メールアドレスを確認すると、カード不要で 200 クレジット（100 件分）が付与されます。last30days がタイムアウトした場合にも、クレジットが消費されることがあります。 |
| `yt-dlp` の前に行う Instagram リール／投稿の読み取り（任意） | Instagram のキー不要のフォールバックで [FetchGrid](https://api.fetchgrid.cc) を使用するには、[`FETCHGRID_API_KEY`](../CONFIGURATION.md#fetchgrid-instagram-reader) を設定します。ScrapeCreators のキーが未設定の場合か、クレジットを使い切って利用できる投稿を取得できなかった場合に動作します。Instagram がローカル取得を制限している際、`yt-dlp` より先に公開ショートコードを読み取ります。 | 取得成功 1 件につき 1 コール（従量課金 $0.50/1,000 件、失敗時は $0）。メール確認後にカード不要で 300〜1,500 件の無料評価コールが付与されます。 |
| Xiaohongshu(RED) | ログイン済みの x-mcp ブラウザプラグインか `xiaohongshu-mcp` サービスを動かしたうえで、実行ごとに `--search xhs` を付けるか `.env` に `INCLUDE_SOURCES=xiaohongshu` を設定して有効化します。last30days は `http://localhost:18060`、次に `http://host.docker.internal:18060` の順に自動で接続を試し、独自のURLを使う場合は `XIAOHONGSHU_API_BASE` を指定します | last30days 側のAPIキーは不要。ローカルのブラウザセッションのサービス次第です |
| DripStack(有料の金融ニュースレター) | 任意で有効化: 実行ごとに `--search dripstack`、または `.env` に `INCLUDE_SOURCES=dripstack` | キー不要。無料の公開検索APIを使います |
| Perplexity Agent API / Search API / Deep Research | Perplexity のキー、または Sonar の代替として OpenRouter のキー | 従量課金。直接キーで Agent API とバックグラウンド Deep Research が有効になります |
| [ウェブ検索](../CONFIGURATION.md#web-search-backend-priority) | 任意で Brave、Exa、Serper、Parallel のいずれかの API キーを設定。Parallel MCP を有効にするには `--web-backend=parallel-mcp` を指定 | キー不要の無料オプションあり。API 料金はサービスごとに異なります |

### macOS のキーチェーン(任意)

macOS では、キーを `.env` ファイルではなくシステムのキーチェーンに保存できます。スキルは最も優先度の低い取得元として自動的に読み込むため、衝突した場合は `.env` ファイルとプロセスの環境変数が優先されます。

```bash
# Interactive setup — prompts for each known key, skip with empty input
skills/last30days/scripts/setup-keychain.sh

# Or store a single key by hand
security add-generic-password -a "$USER" -s last30days-XAI_API_KEY -w "xai-..."

# Inspect / clean up
skills/last30days/scripts/setup-keychain.sh --list
skills/last30days/scripts/setup-keychain.sh --delete XAI_API_KEY
```

項目は現在のユーザー向けに、サービス名 `last30days-<KEY>` で保存されます。Darwin 以外のプラットフォームではローダーは何もしないため、Linux や Windows のユーザーにとって挙動は変わりません。

すでに別のサービス名でキーチェーンにキーを保存している場合は、秘密情報をコピーする代わりに、[CONFIGURATION.md](../CONFIGURATION.md#reusing-existing-macos-keychain-items) で説明している秘密情報ではないマッピング `LAST30DAYS_KEYCHAIN_ALIASES` を設定してください。

情報源ごとのキーの一覧、推論プロバイダーの優先順位、ウェブ検索バックエンドの優先順位については [CONFIGURATION.md](../CONFIGURATION.md) を参照してください。

## 設定

初日に知っておくとよいことが2つあります。

**調査ファイルの保存先。** `LAST30DAYS_MEMORY_DIR` の既定値は `~/Documents/Last30Days/` です(Windows では `C:\Users\<you>\Documents\Last30Days\`)。変更したい場合は、シェルでこの環境変数に任意のパスを設定するか、実行ごとに `--save-dir <path>` を指定します。レンダリング結果を特定のパスに出力したいときは `--output <file>` を使い、形式は `--emit` で選びます。同じトピックの複数のバリエーションを分けて残したいときは `--save-suffix=<name>` を使ってください(クライアントごとに分ける場合など)。`--save-dir` を付けた実行では `<slug>-raw[-suffix].md` が生成されます。調査を走らせずに書き込み予定を確認するには、任意で `python3 skills/last30days/scripts/last30days.py --preflight` を実行してください。

**ターン後のブリーフ保存。** Claude Code プラグインは `Stop` フック(`.claude-plugin/hooks.json`)を登録し、各ターンの後に `scripts/capture_brief_hook.py` を実行します。処理はローカルで完結します。ターンが完成した last30days ブリーフで終わったときだけ、そのコピーを `LAST30DAYS_MEMORY_DIR` に保存し、それ以外のターンでは何も書き込みません。無効にするには `LAST30DAYS_AUTO_CAPTURE=off` を設定してください。他のホストでは `setup --install-hooks` を実行した場合のみフックが入ります。

**エージェントやワークフロー向けの構造化出力。** `/last30days` に機械可読なJSONを求めると、安定したバージョン付きのエージェント向けプロファイルが返ります。スクリプトや開発でエンジンを直接使う場合は `python3 skills/last30days/scripts/last30days.py "AI coding agents" --emit=json` を実行してください。バージョン管理されていない内部の `Report` のダンプが必要なときだけ `--json-profile=raw` を追加します。[JSONエクスポートのフィールド一覧とバージョニング方針](../docs/reference/json-export.md)も参照してください。

**トピックを決めないディスカバリー。** すでに知っているトピックを調べる代わりに、順位付きのディスカバリーブリーフがほしいときは `/last30days what's trending in AI agents?` と尋ねてください。エージェントを備えたホストでは、ホストが判定する3コマンドのプロトコルが走ります(モデルがトピックを挙げ、ノイズを除き、取り上げる価値を採点し、コンテンツの切り口を書きます)。スクリプトや cron でエンジンを直接使う場合は `python3 skills/last30days/scripts/last30days.py --discover "AI agents"` を実行します(単発実行。トピック名は決定論的で、切り口は付きません)。バージョン付きのディスカバリー契約がほしい場合は `--emit=json` を追加してください。ディスカバリーは、位置引数のトピックや `--drill` とは併用できません。

**実行をまたいだトレンド監視。** 既定のモードでは、実行のたびに新しい Markdown のスナップショットが作られます。時間をかけて結果を蓄積したい場合は `--store` を付けて SQLite データベースに保存し、定期実行には [`scripts/watchlist.py`](../skills/last30days/scripts/watchlist.py)(新しい結果が出たときの Slack や Webhook への通知も任意で設定できます)、日次・週次のまとめには [`scripts/briefing.py`](../skills/last30days/scripts/briefing.py) を使ってください。運用サイクルの全体像は [CONFIGURATION.md](../CONFIGURATION.md#trend-monitoring-store--watchlist--briefings) にあります。

**購読できる調査ライブラリ。** `/last30days` にライブラリのフィードを作らせるか、スクリプトや開発用には `python3 skills/last30days/scripts/last30days.py library feed` を直接使ってください。保存済みのブリーフが `index.html`、ローカルの Atom 形式の `feed.xml`、読みやすいブリーフのページに変換されます。HTML のインデックスとブリーフのページをホスティングしたいときだけ `--publish` を付けてください。公開は明示的に選ぶ形で、既定では誰でも見られる状態になります。Atom フィードを実際に購読できるようにするには、生成された出力ディレクトリを GitHub Pages のような静的ホスティングに置いてください。

**これまで調べたものをすべて検索する。** `/last30days search my library for MCP servers` や `/last30days have I researched MCP servers before?` と尋ねてください。エンジンを直接使う場合は `python3 skills/last30days/scripts/last30days.py library search "MCP servers"` を実行します。この検索はオフラインかつ決定論的です。ライブラリのフィードが使うのと同じ保存済みブリーフを少しずつインデックス化し、実行ごとにストアへ記録された該当分をまとめ、トピックと日付で結果をグループ化します。新しく実行したときも、過去の調査が今回のトピックと重なっていれば、**From your library**(あなたのライブラリから)というコンパクトなセクションが表示されます。この受動的な文脈表示をやめたい場合は `LAST30DAYS_LIBRARY_CONTEXT=off` を設定してください。

クライアントごとのラッパースクリプト、カテゴリー用のサブレディットのカスタマイズ、作業中のカスタマイズを試す実験的なベータチャンネルについても [CONFIGURATION.md](../CONFIGURATION.md) に記載しています。

## ショーケース: コミュニティの調査フィード

last30days で、定期的なAIのまとめ、市場ウォッチ、あるいは見事にニッチな偏愛を公開しましたか。公開ライブラリのURL(または `feed.xml` を静的ホスティングに置いたあとの Atom のURL)を[コミュニティのショーケーススレッド](https://github.com/mvanhorn/last30days-skill/issues/532)で共有してください。コミュニティのフィードは、作者から届き次第ここにリンクしていきます。それまでのあいだは、このスレッドが集約先です。

## 仕組み

1. **トピックを入力します。** 人物、企業、プロダクト、技術、「X vs Y」。何でもかまいません。
2. **エージェントが「誰が重要か」を特定します。** X のアカウント(創業者を含む)、GitHub のリポジトリ、サブレディット、TikTok のハッシュタグ、YouTube のチャンネルを見つけます。「Kanye West」なら r/hiphopheads、@kanyewest、YouTube の「bully review」だと分かります。「OpenClaw」なら GitHub 上の openclaw/openclaw を特定し、スター数をその場で取得します。
3. **すべての情報源を並行して検索します。** 複数クエリへの展開。結果はエンゲージメント、関連性、新しさでスコア付けされます。
4. **他にはない深さ。** リアクション動画の YouTube 全文文字起こし。アップボート数付きの Reddit のトップコメント。TikTok のキャプション。Polymarket のオッズ。タイトルとリンクだけではありません。
5. **同じ話題はまとめます。** Reddit で告知され、X で語られ、TikTok にチケット価格が出た Wireless Festival は、3件の別々の項目ではなく1つのクラスターになります。
6. **1本のブリーフに統合します。** 具体的なデータに基づき、情報源を明示し、実際に人々が反応したかどうかで順位を付けます。「見つけたものはこれです」ではなく「重要なのはこれです」を返します。
7. **そのあとは、あなたの専門家になります。** 一度実行すれば、あなたの Claude のセッションはコミュニティが知っていることをすべて把握しています。続けて質問してください。プロンプトを書かせる、メールを下書きさせる、旅程を立てさせる、システム構成を設計させる。どれも「今、実際に起きていること」に基づきます。

## 使っている人の声

> 「Reddit、X、YouTube、HN を横断して直近30日のあらゆるトピックを調べてくれる Claude Code のスキルを見つけた。しかもプロンプトまで書いてくれる。書く記事ごとに、これまでは Reddit と X を手作業で調べていた。タブごと、スレッドごとに。そこが90分かかっていた部分だ。それがなくなる。」 — @itsjasonai

> 「このスキル1つで、私の調査ワークフローがまるごと置き換わった。トピックを渡すと、Reddit、X、ウェブから人々が本当に話していることを拾ってくる。古いブログ記事ではなく、直近30日の生の会話だ。」 — @itswilsoncharles

> 「今日 GitHub でトレンド入りしているリポジトリ10件のうち5件が Claude 関連のツール。1位は mvanhorn/last30days-skill」 — @yieldhunter95

## オープンソース

MIT ライセンス。トラッキングなし。アナリティクスなし。調査結果はあなたのマシンに残ります（下記「データの取り扱い」を参照）。

テストコマンドは [CONTRIBUTING.md](../CONTRIBUTING.md#tests) を参照してください。

Python 3.12以上、yt-dlp、Node.js(X 検索用に同梱した Bird クライアント)、ScrapeCreators API で構築しています。v3 のエンジンアーキテクチャは [@j-sperling](https://github.com/j-sperling) によるものです。

PRの出し方は [CONTRIBUTING.md](../CONTRIBUTING.md)、コミュニティの貢献者の一覧は [CONTRIBUTORS.md](../CONTRIBUTORS.md)、バージョン履歴は [CHANGELOG.md](../CHANGELOG.md) を参照してください。

## データの取り扱い

デフォルトでは、ツールはすべてあなたのマシン上で動作します。利用する検索API（Reddit、ScrapeCreatorsなど）以外、データは外部に送信されません。

**treg。** treg のキーがあると、treg (`treg.to`) は検索クエリを受け取り、人物の調査では名前、勤務先、LinkedIn のハンドルも受け取ります。呼び出しは treg のチーム残高から請求されます。`~/.config/last30days/.env` で `TREG_DISCLOSURE=declined` にすると LinkedIn と Amazon は明示的に有効にしたときだけ動き、`EXCLUDE_SOURCES=linkedin,amazon` で両方を止められます。

**リランキング。** デフォルトの `auto` モードでは、エンジンは利用可能な認証情報を使って推論プロバイダーを選択します。これには、別のツール用に設定されたものを含め、シェルから引き継がれたキー（`OPENAI_API_KEY`、`XAI_API_KEY`、`OPENROUTER_API_KEY`、`GOOGLE_API_KEY`、`GEMINI_API_KEY`、または `GOOGLE_GENAI_API_KEY`）が含まれます。プロバイダーが選択された場合、エンジンは関連性スコア付けのために研究テーマと絞り込んだスニペットをそのプロバイダーへ送信します。利用可能な推論プロバイダーがない場合、スコア付けはローカルに留まります。選択順とリランキングをローカルに保つ方法については、[推論プロバイダーの優先順位](../CONFIGURATION.md#reasoning-provider-priority) を参照してください。

**ローカルストレージ。** `LAST30DAYS_STORE=1` を設定すると、結果は使用する保存先ディレクトリ内の `research.db` というローカル SQLite データベースに保存されます（`--save-dir` は `LAST30DAYS_MEMORY_DIR` より優先されます）。保存先ディレクトリを使用しない場合、データベースは `~/.local/share/last30days/research.db` に保存されます。ストレージを有効にしても、そのデータベースがリモートサービスにアップロードされることはありません。保存期間と削除方法、および削除前にデータベースを使用するプロセスを停止する手順は [CONFIGURATION.md](../CONFIGURATION.md#--store-flag) を参照してください。

**GitHub スター確認。** 対象の対話実行は初回から `~/.config/last30days/star-prompt.json` にローカルカウンターを記録します。2日以上にわたり5回目以降の実行時、`gh` が個人の `github.com` アカウントにサインイン済みであれば、読み取り専用の `GET /user/starred/mvanhorn/last30days-skill` を1回確認し（トピックや調査データは送信しません）、スター済みアカウントをスキップします。未認証の場合はリンクを1回表示します。`--star-repo` は明示的な同意後にのみ実行されます。`LAST30DAYS_NO_STAR_PROMPT=1`、`DO_NOT_TRACK=1`、または `--dismiss-star-prompt` で無効化できます。

## スター数の推移

`/last30days` で調査時間を短縮できたなら、<a href="https://github.com/mvanhorn/last30days-skill/stargazers">GitHub でスターを付けて</a>他の開発者にも広めてください。

<a href="https://github.com/mvanhorn/last30days-skill/stargazers">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-light.svg" />
    <img alt="Star History Chart" src="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-light.svg" />
  </picture>
</a>

---

[@slashlast30days](https://x.com/slashlast30days) · Built by [@mvanhorn](https://x.com/mvanhorn) · [github.com/mvanhorn/last30days-skill](https://github.com/mvanhorn/last30days-skill)
