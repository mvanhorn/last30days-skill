# /last30days

[English](../README.md) | [Français](README.fr.md) | [Deutsch](README.de.md) | [Español](README.es.md) | [Português (Brasil)](README.pt-BR.md) | [日本語](README.ja.md) | [简体中文](README.zh-CN.md) | [繁體中文](README.zh-TW.md) | [العربية](README.ar.md) | [فارسی](README.fa.md) | [Türkçe](README.tr.md) | [Tiếng Việt](README.vi.md) | [Русский](README.ru.md) | [Українська](README.uk.md) | [Bahasa Indonesia](README.id.md) | 한국어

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

**1위 에이전트형 소셜 검색 엔진 — 편집자가 아니라 추천 수, 좋아요, 조회수, 그리고 실제로 걸린 돈이 순위를 정합니다.**

이 README는 현재 v5 파이프라인을 기준으로 설명합니다. 실행 시 스킬이 따르는 명세는 [skills/last30days/SKILL.md](../skills/last30days/SKILL.md)에 있으며, 최신 명령어와 설정 방법은 이 문서를 기준으로 삼으세요.

**Claude Code (권장 — 마켓플레이스를 통해 자동 업데이트):**
```
/plugin marketplace add mvanhorn/last30days-skill
/plugin install last30days
```

**Codex, Cursor, Copilot, Gemini CLI 등 50개 이상의 [Agent Skills](https://agentskills.io) 호스트:**
```
npx skills add mvanhorn/last30days-skill -g
```
(`-g`를 붙이면 사용자 단위로 전역 설치되어 모든 프로젝트에서 쓸 수 있습니다. 프로젝트 단위로만 설치하려면 빼세요.)

그 밖의 설치 방법(claude.ai 웹, OpenClaw, 수동 설치)은 아래 [설치](#설치) 섹션에 있습니다.

따로 설정할 것이 없습니다. Reddit, HN, Polymarket, GitHub는 설치하자마자 쓸 수 있고, 기업을 조사하면 특허 출원과 채용 페이지도 함께 봅니다. 처음 한 번 실행하면 설정 마법사가 30초 만에 X, YouTube, TikTok, arXiv, Techmeme 등을 추가로 연결해 줍니다.

---

Reddit 추천 수. X 좋아요. YouTube 자막. TikTok 반응. 실제 돈과 내부 정보가 걸린 Polymarket 예측 확률. 매일 수백만 명이 관심과 지갑으로 투표하고 있는 셈입니다. /last30days는 이 모든 것을 동시에 검색하고, 실제 사람들이 얼마나 반응했는지로 점수를 매긴 뒤, AI 에이전트가 심사위원이 되어 하나의 브리핑으로 정리합니다.

Google은 편집자가 쓴 글을 모읍니다. /last30days는 사람들의 목소리를 검색합니다.

이런 검색은 다른 곳에서는 할 수 없습니다. 이 모든 플랫폼에 접근할 수 있는 AI가 하나도 없기 때문입니다. Google 검색은 Reddit 댓글이나 X 게시물을 다루지 않습니다. ChatGPT는 Reddit과 제휴했지만 X나 TikTok은 검색하지 못합니다. Gemini는 YouTube는 있지만 Reddit은 없습니다. Claude는 기본적으로 어느 것에도 접근하지 못합니다. 플랫폼마다 API도, 토큰도, 인증 방식도 따로인 폐쇄적인 생태계입니다. 하지만 내 키와 브라우저 세션을 연결하면, AI 에이전트가 이 모두를 한 번에 검색하고, 서로 비교해 점수를 매기고, 정말 중요한 게 무엇인지 알려 줄 수 있습니다.

바로 이게 핵심입니다. 더 나은 검색 엔진 하나를 만든 게 아닙니다. 서로 단절된 열두 개 플랫폼을 에이전트가 이어 준 것입니다.

```
/last30days Peter Steinberger
```

내일 미팅이 있습니다. 상대를 Google에 검색해 봅니다. 2023년에 멈춘 LinkedIn 프로필이 나옵니다. /last30days는 그 사람이 이번 달에 실제로 무엇을 하고 있는지 알려 줍니다. Codex 작업을 위해 OpenAI에 합류했고, 서드파티 에이전트를 막은 Anthropic의 조치에 맞서고 있고, GitHub에서 PR 23개를 머지했고(머지율 85%), 기기 간 에이전트 제어를 위한 "LobsterOS"를 만들고 있으며, r/ClaudeCode에서는 그가 영웅인지 "밉상"인지를 두고 벌어진 논쟁이 추천 569개를 받았습니다. 모두 X 게시물, Reddit 스레드, YouTube 자막, GitHub 커밋에 흩어져 있던 내용이고, Google에서는 하나도 찾을 수 없었습니다.

## 왜 만들었나

AI 소식을 따라잡으려고 만들었습니다. AI 판은 매일 바뀌고, 가장 먼저 알아채는 건 늘 Reddit과 X의 고인물들입니다. 더 좋은 프롬프트가 필요했는데, 모델의 학습 데이터는 커뮤니티가 이미 알아낸 것보다 늘 몇 달씩 뒤처져 있었습니다.

그런데 쓰다 보니 활용 범위가 훨씬 넓어졌습니다. 이제는 영업 미팅 전에 돌려서 최근 30일간 그 회사에 실제로 어떤 일이 있었는지 파악합니다. 미팅 전에는 상대의 최근 트윗과 팟캐스트 녹취록을 훑습니다. 디즈니 월드에 가기 전에는 어떤 놀이기구가 운휴 중인지, Genie+에 대해 커뮤니티가 뭐라고 하는지 확인합니다. 무언가를 만들기 전에는 사람들이 실제로 어떤 문제를 겪고 있는지 알아봅니다.

CEO를 만나기 전에 그 사람의 최근 30일 치 트윗과 YouTube 영상 자막을 전부 읽어 보셨나요? 저는 읽었습니다.

## 사람들의 반응으로 점수를 매기는 소스

| 소스 | 여기서 들을 수 있는 이야기 |
|--------|--------------------------|
| **Reddit** | 거르지 않은 날것의 의견. 실제 추천 수가 붙은 상위 댓글을 API 키 없이 무료로 가져옵니다. Google 검색에서는 묻혀 버리는 진짜 의견들입니다. 허락하면 로그인된 내 Reddit 계정으로 검색해 더 많은 스레드와 실시간 점수를 가져올 수도 있습니다. |
| **X / Twitter** | 논쟁을 부르는 한마디, 전문가의 스레드, 속보에 대한 즉각적인 반응. 소식도 가장 빠르고, 논쟁도 가장 먼저 붙습니다. |
| **YouTube** | 45분짜리 심층 분석 영상. 전체 자막을 검색해 인용할 만한 핵심 문장 5개를 뽑아냅니다. |
| **TikTok** | Google에서는 절대 찾을 수 없는 의견으로 360만 명에게 닿는 크리에이터들. |
| **Instagram Reels** | 인플루언서의 시선을 음성 자막과 함께 가져옵니다. 비주얼 트렌드를 읽는 신호입니다. |
| **Hacker News** | 개발자들의 여론. 825점, 댓글 899개. 개발자들이 실제로 치열하게 토론하는 곳입니다. |
| **Polymarket** | 의견이 아니라 확률입니다. 실제 돈이 걸린 확률이죠. 앨범 판매량 예측에는 96%, 기업 인수 예측에는 4%. 리포트는 시장의 예측 확률과 그 변동 폭을 관련 항목 바로 아래 한 줄로 보여 줍니다. |
| **GitHub** | 인물을 조사하면 PR 속도, 스타 수 상위 저장소, 릴리스 노트를, 주제를 조사하면 이슈와 토론을 봅니다. |
| **Digg** | 모든 Digg 토픽(AI, 테크, 세계와 비즈니스, 스포츠, 과학, 게임, 엔터테인먼트)의 기사 묶음을 Digg Score 순으로 보여 주고, 출처가 달린 X 인용도 함께 보여 줍니다(X 인증 불필요). `digg-pp-cli`가 PATH에 있으면 자동으로 활성화됩니다. 이전 버전의 `digg-pp-cli`도 동작하지만, AI와 테크 토픽만 점수 없이 지원합니다. |
| **arXiv** | 화제의 배경이 되는 논문. 기간 내 새로 나온 연구를 API 키 없이 무료로 가져옵니다. `arxiv-pp-cli`가 PATH에 있으면 자동으로 활성화됩니다(첫 실행 설정에서 설치). |
| **Techmeme** | 편집자가 고른 테크 뉴스를 최근 30일 범위로 가져옵니다. 무료, API 키 없음. `techmeme-pp-cli`가 PATH에 있으면 자동으로 활성화됩니다(첫 실행 설정에서 설치). |
| **Yahoo Finance** | 기업에 대한 시장의 평가. 최근 30일간의 주가 흐름을 보여 주고, 미국 상장사는 S&P 500과 비교해 줍니다. 무료, API 키 없음. 주제가 상장 기업이거나 그 기업을 이끄는 인물이고 `yahoo-finance-pp-cli`가 PATH에 있을 때 표시됩니다(첫 실행 설정에서 설치). |
| **LinkedIn** | 업계 사람들의 목소리. 게시물과 아티클을 가져오며, 아티클에 더 높은 가중치를 둡니다. treg 키가 있으면 기본으로 켜집니다. |
| **Meta Ads** | 브랜드가 돈을 내고 하는 말. 이번 달에 시작해 지금도 게재 중인 Meta 광고 소재를 문구, 프로모션 코드, 광고 속 음성을 옮긴 텍스트와 함께 가져옵니다. |
| **StockTwits** | 트레이더들의 심리. 주제가 종목 티커나 암호화폐일 때 자동으로 켜집니다. |
| **Threads** | 트위터 이후 등장한 텍스트 중심 SNS. 크리에이터와 브랜드의 대화를 가져옵니다. |
| **Pinterest** | 눈으로 발견하는 트렌드. 제품과 아이디어에 대한 핀, 저장 수, 댓글을 가져옵니다. |
| **Xiaohongshu (RED)** | 중국의 라이프스타일, 제품, 크리에이터 트렌드. 로그인된 x-mcp 브라우저 플러그인이나 `xiaohongshu-mcp` 서비스가 로컬에서 실행 중일 때 `--search xhs`로 명시적으로 요청합니다. |
| **Juejin** | 갓 출시된 제품과 기능을 다룬 중국 개발자들의 글을 좋아요, 댓글, 저장, 조회수를 기준으로 순위를 매겨 보여 줍니다. `--search juejin` 또는 `INCLUDE_SOURCES=juejin`으로 켤 수 있습니다. 무료, API 키 없음. |
| **V2EX** | 중국 개발자 포럼. 인기 토픽의 스레드와 답글을 가져옵니다. `--search v2ex` 또는 `INCLUDE_SOURCES=v2ex`로 켤 수 있습니다. 무료, API 키 없음. |
| **Bilibili** | 동영상. API 키 없이 선택적으로 활성화 · `--search bilibili` / `INCLUDE_SOURCES=bilibili` |
| **Douyin** | DuckDuckGo와 Startpage를 통한 짧은 동영상 검색. API 키 없이 선택적으로 활성화 · `--search douyin` / `INCLUDE_SOURCES=douyin` |
| **Weibo** | 마이크로블로그 게시물. API 키 없이 선택적으로 활성화 · `--search weibo` / `INCLUDE_SOURCES=weibo` |
| **Zhihu** | 질문, 답변 및 기사. API 키 없이 선택적으로 활성화 · `--search zhihu` / `INCLUDE_SOURCES=zhihu` |
| **Bluesky** | 탈중앙화 SNS. 트위터를 떠나 넘어온 사람들의 AT Protocol 게시물을 가져옵니다. |
| **Perplexity** | Agent API로 만든 종합 답변, 대체 경로인 OpenRouter Sonar, Search API 원본 결과, 그리고 따로 요청하면 실행하는 Deep Research. |
| **DEV Community (dev.to)** | 키 없이 쓰는 공개 API로 개발자 아티클과 상위 댓글을 가져옵니다. `--devto-tags`, `--search devto`, 또는 `INCLUDE_SOURCES=devto`로 켤 수 있습니다. |
| **Truth Social** | `TRUTHSOCIAL_TOKEN`으로 게시물을 검색합니다. 인증되어 있을 때만 쓸 수 있습니다. |
| **Telegram** | 지정한 채널의 공개 게시물. 기본으로 꺼져 있으며 `SCRAPECREATORS_API_KEY`와 채널 목록이 필요합니다. 키워드로 채널을 찾는 기능은 없습니다. |
| **Trustpilot** | 기업의 TrustScore, 리뷰 수, 고객 피드백 AI 요약. 기본으로 꺼져 있으며 PATH에 있는 `trustpilot-pp-cli`와 유효한 세션이 필요합니다. |
| **Amazon** | 제품 평점, 가격, 고객 리뷰. treg 키가 있으면 제품과 쇼핑 질문에서 amazon.com을 조회합니다. 다른 스토어는 인증된 `brightdata` CLI가 필요하고, Bright Data 크레딧이 차감됩니다. |
| **DripStack** | 키 없이 쓰는 공개 API로 금융 뉴스레터와 애널리스트 리포트를 가져옵니다. `--search dripstack` 또는 `INCLUDE_SOURCES=dripstack`으로 켤 수 있습니다. |
| **Jobs / careers pages** | 기업이 어떤 사람을 뽑고 있는지 그 기업의 채용 페이지(Workday, Apple, Amazon, Google, Microsoft, Netflix, Oracle 등)에서 직접 읽어 옵니다. 기업을 조사하면 자동으로 읽고, 아직 발표하지 않은 무언가를 암시하는 직무는 Jobs Page Secret Signal로 표시합니다. `--hiring-signals`, `--search jobs`, 또는 리서치 계획으로도 선택됩니다. |
| **Patents** | 기업이 새로 낸 미국 특허 출원. 출시 전에 무엇을 만들고 있는지 보여 주는 단서입니다. 무료, API 키 없음. 주제가 기업일 때 표시됩니다. 평소 그 기업의 행보와 다르거나 아직 출시·발표하지 않은 것을 다루는 출원만 Patent Secret Signal로 표시합니다. |
| **Local corpus** | 내 컴퓨터의 Markdown과 텍스트 파일, 그리고 `pdftotext`가 PATH에 있으면 PDF까지 검색합니다. `--corpus` 또는 `LAST30DAYS_CORPUS_DIRS`로 켤 수 있습니다. |
| **Web** | 언론 보도와 블로그 비교 글. 여러 신호 중 하나일 뿐, 전부가 아닙니다. |

원하는 소스가 있으면 `/last30days`에 포함해 달라고 요청하세요. 쓸 수 있는 소스는 인증 정보, 설치된 도구, 주제, 그리고 직접 켰는지 여부에 따라 달라집니다. 설정 방법은 [소스 요구 사항](../CONFIGURATION.md#source-requirements)을 참고하세요.

추천 1,500개를 받은 Reddit 스레드는 아무도 읽지 않은 블로그 글보다 훨씬 강한 신호입니다. 조회수 360만의 TikTok 영상은 보도자료보다 지금 무엇이 문화적으로 뜨는지 더 잘 보여 줍니다. 6만 6천 달러가 거래된 Polymarket 확률은 평론가의 추측보다 반박하기 어렵습니다.

종합 결과는 사람들이 실제로 반응한 것을 기준으로 순위를 매깁니다. SEO가 아니라 사람들의 반응이 기준입니다.

## 이렇게 씁니다

**미팅 전에.** `/last30days Peter Steinberger` - OpenAI Codex 팀 합류, 서드파티 에이전트를 막은 Anthropic의 조치에 반발, GitHub에서 PR 23개 머지(머지율 85%), 기기 간 에이전트 제어를 위한 LobsterOS 개발 중. r/ClaudeCode: "OpenClaw 나온 뒤로 API 말고 다른 방식으로 돌리면 결국 밴 먹는다는 건 다들 알고 있었음" (추천 227개). LinkedIn에서는 볼 수 없는 내용입니다.

**기업이 출시 전에 뭘 만드는지 알아보려고.** `/last30days Apple` - Jobs Page Secret Signal은 요청이 파트너 API와 금융 시스템을 거쳐 실제 거래로 이어지는지 검증하는 신설 디렉터 직무를 찾아냈습니다. 구매까지 대신 해 주는 어시스턴트의 품질 관리 업무로 보입니다. Patent Secret Signal은 저장해 둔 방 사진 속 기기를 탭해서 그 기기의 상태를 바꾸는 특허 출원을 찾아냈습니다. Polymarket은 Apple이 연말에 세계 시가총액 1위일 확률을 91%로 봤습니다. `/last30days Alphabet`은 "YouTube Ads Agentic Buyflows" 프로덕트 매니저 채용 공고를 찾아냈고, 주가는 30일간 17.6% 떨어져 같은 기간 S&P 500(-3.6%)보다 크게 빠졌습니다. 가장 많이 떨어진 날은 10월 29일(-12.6%)이었습니다. 채용 신호만 담은 리포트를 원하면 `--hiring-signals`를 추가하세요.

**화제가 정점에 오르기 전에 포착하려고.** `/last30days what's exploding in AI agents?`처럼 물으면 스킬이 탐색 모드로 바뀝니다. 엔진이 Reddit 카테고리 목록, Hacker News 프런트/베스트 글, Digg 기사, 그리고 인증되어 있으면 X까지 훑고, 에이전트가 후보를 심사해(이름 정리, 잡음 제거, 콘텐츠 가치 판단) 팟캐스트 / X 아티클용 기획 포인트를 씁니다. 그 결과 상승세가 가파른 순으로 주제 5-10개를 받게 됩니다. 결과마다 여러 소스를 아우르는 수치, 상승세를 보여 주는 라벨, 바로 실행할 수 있는 `/last30days "<topic>"` 후속 명령이 붙습니다.

**신작이 나왔을 때.** `/last30days Kanye West` - 영국은 비자를 거부했고, Wireless Festival은 취소됐고, 스폰서들은 등을 돌렸습니다. 그런데 BULLY는 Billboard 2위로 데뷔했습니다. Fantano는 "Yay 안식년"을 끝내고 돌아와 리뷰를 올렸습니다(조회수 65.3만). SoFi Homecoming 공연에는 Lauryn Hill과 Travis Scott이 게스트로 나왔고, 공연은 무려 44곡으로 채워졌습니다. Polymarket: "Kanye가 다시 트윗할까?" Yes 86%. Reddit 스레드 23개, YouTube 영상 17개, 추천 8.6만 개.

**도구를 비교하려고.** `/last30days OpenClaw vs Hermes vs Paperclip` - "셋은 경쟁 관계가 아니라 서로 다른 계층이다." OpenClaw는 실행 담당(GitHub 스타 35.1만, 실시간 집계), Hermes는 스스로 발전하는 두뇌(스타 3.1만), Paperclip은 조직도 역할(스타 4.9만)입니다. 스타 수는 오래된 블로그 글이 아니라 GitHub API에서 실시간으로 가져온 값입니다. 아키텍처, 메모리, 보안, 추천 용도를 나란히 비교한 표도 나옵니다. @IMJustinBrooke 왈: "OpenClaw = 파이리, Hermes = 리자몽."

**세상을 이해하려고.** `/last30days Iran vs USA` - 전쟁 38일째. 트럼프가 이란에 호르무즈 해협을 다시 열라며 제시한 화요일 시한. 미군 전투기 2대 격추. 유가 배럴당 126달러. IEA는 이를 "세계 석유 시장 역사상 최대 규모의 공급 차질"이라고 했습니다. Polymarket: 12월 31일까지 휴전할 확률 74%. X 게시물 27개, YouTube 영상 10개, 예측 시장 20개.

**여행 전에.** `/last30days Universal Epic Universe` - 확장 공사가 이미 진행 중. "Project 680" 인허가 신청 완료. 설치 중인 시설로 보아 불꽃놀이 쇼는 확정이지만 아직 공식 발표 전. 대기 시간: Mine-Cart Madness 평균 148분. 연간 이용권이 아직 없어 현지 주민들은 불만입니다. Stardust Racers는 정비 때문에 4월 5일까지 운휴.

**무언가를 빨리 배우려고.** `/last30days Nano Banana Pro prompting` - 키워드만 나열하던 프롬프트 대신 JSON 구조의 프롬프트가 대세가 되고 있습니다. @pictsbyai의 중첩 형식은 "개념 번짐"(서로 다른 요소의 특징이 의도치 않게 섞이는 현상)을 막아 줍니다. 처음부터 다시 생성하기보다 기존 이미지를 편집하는 방식이 더 낫습니다. 그리고 커뮤니티가 효과를 본 바로 그 방법으로 실전용 프롬프트까지 써 줍니다.

## 새로운 기능

v5는 두 가지 일을 위해 만들었습니다. 사기 전에 제품을 확인하는 일, 그리고 만나기 전에 상대와 그 회사를 알아보는 일입니다. 새로 더해지는 근거는 Amazon 리뷰와 LinkedIn이며, treg를 통해 읽습니다:

- 사기 전에: 제품을 물어보면 Reddit, YouTube, TikTok의 반응에 더해 Amazon(amazon.com)의 평점, 가격, 리뷰 본문이 리포트에 들어갑니다.
- 만나기 전에: 인물 조사(`--employer`, `--linkedin`, `--email`)는 그 사람의 LinkedIn 프로필, 경력, 최근 게시물을 회사의 최근 움직임과 함께 읽어 옵니다.
- 로그인은 한 번: 첫 설정에서 ScrapeCreators 단계 바로 다음에 `treg login --github --source last30days`(GitHub 로그인)를 제안합니다. 이 키가 있으면 LinkedIn은 기본으로 켜지고, Amazon은 제품과 쇼핑 질문에서만 실행됩니다.
- 비용: 호출은 treg 팀 잔액에서 청구됩니다. 카탈로그 가격으로 대략 LinkedIn 인물 조회 1회 $0.001-0.004, LinkedIn 게시물 검색 1회 $0.002-0.004, Amazon 제품 검색 1회 $0.0135, 리뷰 가져오기 1회 $0.00015입니다. $10이면 인물 조회 약 2,500회, 또는 기본 깊이의 Amazon 조회(검색 1회와 리뷰 가져오기 3회) 650-700회 정도입니다.
- 이미 treg 키가 있다면: v5를 처음 실행할 때 한 번 묻습니다. 답은 `~/.config/last30days/.env`에 `TREG_DISCLOSURE`(`accepted` 또는 `declined`)로 저장되며, 그 줄을 고치면 바꿀 수 있습니다. 거절하면 v4 동작이 유지됩니다.
- 업그레이드 전에: `EXCLUDE_SOURCES=linkedin`은 이제 Deepline 조회를 포함해 인물에 대한 모든 LinkedIn 읽기를 멈춥니다.
- 업그레이드 전에 (에이전트 세션 스크립트): 에이전트 세션에서 `--plan` 없이 일반 로컬 조사를 실행하면 내부 계획 대신 종료 코드 2로 중단됩니다. 헤드리스/크론 스크립트는 프로세스 환경에 `LAST30DAYS_ALLOW_ENGINE_PLAN=1`을 설정하세요 (`--auto-resolve`, 비교, 호스팅 조사, watchlist, MCP는 예외입니다).

v4는 기업이 발표하기 전에 무엇을 준비하는지 읽어 내고, 리포트를 훨씬 인용하기 쉽게 만들었습니다:

- Patent Secret Signals: 기업을 조사하면 그달의 미국 특허 출원을 키 없이 읽고, 평소 행보와 다르거나 아직 발표하지 않은 것을 다루는 출원만 골라 알려 줍니다.
- Jobs Page Secret Signals: 기업의 채용 페이지를 직접 읽고, 아직 아무도 보도하지 않은 신설 팀을 포함해 앞으로 나올 것을 암시하는 직무를 골라 알려 줍니다.
- 인용 한 줄: Reddit, X, YouTube, TikTok, Instagram의 베스트 댓글을 그 댓글이 뒷받침하는 항목 바로 아래 한 줄로 인용합니다. 필요하면 번역하고, 영상 속 발언도 인용할 수 있습니다.
- Polymarket 확률 한 줄: 예측 확률과 그 변동 폭을 관련 항목 아래 한 줄에 표시합니다.
- Yahoo Finance 한 줄: 상장 기업의 최근 30일 주가를 S&P 500과 비교해 보여 주고, 하루 기준 가장 큰 등락 폭도 함께 알려 줍니다.
- 무엇을 말하는지 알아듣습니다: "Apple"이라고만 입력해도 그 기업, 웹사이트, 종목 티커를 알아서 찾습니다.
- 내 계정으로 Reddit 검색: 허락하면 로그인된 내 계정으로 Reddit을 검색합니다.
- Digg는 이제 AI와 테크뿐 아니라 모든 토픽을 다룹니다.

현재 배포된 버전은 [최신 릴리스](https://github.com/mvanhorn/last30days-skill/releases/latest)에서, 버전별 변경 사항은 [CHANGELOG.md](../CHANGELOG.md)에서 확인하세요. 기본 브랜치의 아직 릴리스되지 않은 변경 사항은 [changelog.d/](../changelog.d/)에 기록됩니다.

이 README는 저장소의 현재 소스 코드를 기준으로 작성했습니다. 설치한 버전에 따라 실제 동작은 다를 수 있습니다.

## 설치

| 환경 | 설치 | 업데이트 |
|---------|---------|---------|
| **Claude Code** (권장) | `/plugin marketplace add mvanhorn/last30days-skill` | 마켓플레이스에서 자동 업데이트, 또는 `claude plugin update last30days@last30days-skill` |
| **Grok** (xAI Build CLI) | `grok plugin marketplace add mvanhorn/last30days-skill` 다음 `grok plugin install last30days` | `grok plugin update last30days` |
| **Grok Bot** | [Grok Bot 마켓플레이스에서 추가](https://x.ai/bot/marketplace/bots/last30days) | 마켓플레이스에서 관리 |
| **Codex, Cursor, Copilot, Gemini CLI 등 50개 이상의 [Agent Skills](https://agentskills.io) 호스트** | `npx skills add mvanhorn/last30days-skill -g` | `npx skills update last30days -g` |
| **claude.ai** (웹) | [`last30days.skill` 다운로드](https://github.com/mvanhorn/last30days-skill/releases/latest/download/last30days.skill) 후 claude.ai > Customize > Skills > + > Create skill > Upload a skill에서 업로드 | 다시 다운로드해서 다시 업로드 |
| **Claude Desktop** | [플랫폼에 맞는 `.mcpb` 다운로드](https://github.com/mvanhorn/last30days-skill/releases/latest) 후 Settings > Extensions로 드래그 | 다시 다운로드해서 새 번들을 드래그 |
| **OpenClaw** | `clawhub install last30days-official` | `clawhub update last30days-official` |

프로젝트 팀은 [**ChatGPT Work**](../CONFIGURATION.md#chatgpt-work)에 이 스킬을 설치하는 방법을 아직 검증하지 못했습니다. 한 사용자가 v3.31.0을 수정해 업로드할 때 HTTP 422 오류(`skill did not pass the safety scan`)가 발생했다고 보고했습니다. 원인은 아직 밝혀지지 않았습니다. 위 표에서 사용할 호스트를 선택하세요.

### Claude Code (권장)

```
/plugin marketplace add mvanhorn/last30days-skill
```

Claude Code 마켓플레이스가 업데이트를 알아서 처리해 주기 때문에 이 방법을 권장합니다. 플러그인 캐시는 버전별로 관리되며 새 릴리스가 나오면 자동으로 갱신됩니다. 바로 업데이트를 확인하려면 `claude plugin update last30days@last30days-skill`을 실행하세요.

Claude Code에서 agent-skills 설치 방식을 쓰고 싶다면 그것도 지원합니다:

```
npx skills add mvanhorn/last30days-skill -g -a claude-code
```

### 바로 써 보기 링크

[Telegram이나 WhatsApp에서 Last30Days Research Skill 써 보기](https://app.clawmama.run/skills/2ne05f/hermes?utm_source=github&utm_medium=issue&utm_campaign=skill_outreach_mvanhorn_last30days_skill)

네이티브 플러그인과 `npx skills` 설치는 함께 쓸 수 있습니다. 다만 Claude Code는 설치 방식이 다르면 같은 스킬이라도 따로 취급합니다. 마켓플레이스 플러그인과 `npx skills` 사본이 둘 다 켜져 있으면 `/last30days`가 두 개 보이니, 한 컴퓨터에서는 설치 방식을 하나만 쓰세요.

### Grok (xAI Build CLI)

[Grok Build](https://docs.x.ai/build/features/skills-plugins-marketplaces) (`grok`)는 last30days를 네이티브 플러그인으로 설치합니다. 직접 설치하면 이 저장소의 최신 상태를 그대로 따라갑니다:

```bash
grok plugin install mvanhorn/last30days-skill
```

또는 이 저장소를 마켓플레이스 소스로 추가한 뒤 플러그인 이름으로 설치합니다:

```bash
grok plugin marketplace add mvanhorn/last30days-skill
grok plugin install last30days
```

설치 확인을 건너뛰려면 `--trust`를 추가하세요. 업데이트는 `grok plugin update last30days`로 합니다. Grok은 호환성을 위해 Claude Code 매니페스트도 읽지만, 기본 경로는 네이티브 `.grok-plugin/` 파일 쌍입니다(공식 [xAI 마켓플레이스](https://github.com/xai-org/plugin-marketplace) 등록도 이 파일을 가리킵니다). 다른 호스트와 마찬가지로 `npx skills add`로 설치해도 됩니다. 마켓플레이스에서 last30days를 설치하는 [Grok Bot](https://x.ai/bot/marketplace/bots/last30days)에서는 별도 설정 없이 X를 쓸 수 있습니다. 봇의 내장 X 도구를 먼저 쓰고, 그다음 봇의 X 커넥터를 쓰며, 공식 X API(`X_BEARER_TOKEN`)는 예비용입니다.

### Codex, Cursor, Copilot, Gemini CLI 및 기타 Agent Skills 호스트

오픈 소스 [Agent Skills](https://agentskills.io) CLI로 설치합니다. `codex`, `cursor`, `github-copilot`, `gemini-cli`, `claude-code`, `windsurf`, `cline`, `continue`, `roo`, `aider-desk`, `opencode`, `goose` 등 50개 이상의 에이전트 도구를 지원합니다(전체 목록은 [vercel-labs/skills 저장소](https://github.com/vercel-labs/skills) 참고).

```bash
npx skills add mvanhorn/last30days-skill -g
```

`-g`(전역) 플래그를 붙이면 사용자 디렉터리에 설치되어 모든 프로젝트에서 스킬을 쓸 수 있습니다. `-g`가 없으면 `npx skills`는 프로젝트 안의 `./.skills/`에 설치합니다(저장소와 함께 커밋됨). 무엇이든 조사하는 도구이니 전역 설치를 권장합니다.

Codex 데스크톱처럼 폴더 단위로 동작하는 호스트에서는 Git 저장소가 아닌 일반 폴더에서도 쓸 수 있습니다. 실제 리서치를 시작하기 전에 무엇을 읽고 어떤 파일을 쓸지 미리 확인하려면, 호스트가 불러온 스킬 디렉터리에서 함께 들어 있는 `scripts/last30days.py --preflight`를 실행하세요. 소스 체크아웃에서는 `python3 skills/last30days/scripts/last30days.py --preflight`가 같은 명령입니다. 쿠키를 읽거나 파일을 쓰거나 리서치를 실행하지 않고, 설정을 어디서 읽는지, 어떤 브라우저 쿠키를 쓸 예정인지, 어떤 파일을 쓸 예정인지, 선택적으로 쓰는 명령, 무시되는 프로젝트 설정을 보여 줍니다. 첫 실행 설정 때 꼭 해야 하는 것은 아닙니다.

기본적으로는 `npx skills`가 감지한 에이전트 도구에 설치됩니다. 특정 도구를 하나 또는 여러 개 지정하려면:

```bash
npx skills add mvanhorn/last30days-skill -g -a codex
npx skills add mvanhorn/last30days-skill -g -a cursor
npx skills add mvanhorn/last30days-skill -g -a gemini-cli
npx skills add mvanhorn/last30days-skill -g -a codex -a cursor
```

나중에 업데이트하려면:

```bash
npx skills update last30days -g
```

또는 `npx skills`로 전역 설치한 모든 것을 업데이트하려면:

```bash
npx skills update -g
```

목록 확인과 제거는 `npx skills list -g`와 `npx skills remove last30days -g`로 합니다.

### DeepSeek Harness

[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) (DSH)는 `~/.agents/skills`(설정되어 있으면 `$DSH_AGENTS_HOME/skills`)에서 스킬을 불러옵니다. 위에서 설명한 전역 설치 `npx skills add mvanhorn/last30days-skill -g`가 last30days를 바로 그 위치에 설치하므로, DSH는 추가 설정 없이 스킬을 인식합니다. 설치 후 DSH를 재시작하세요.

### claude.ai (웹)

1. 최신 릴리스에서 [`last30days.skill`을 다운로드](https://github.com/mvanhorn/last30days-skill/releases/latest/download/last30days.skill)합니다
2. [claude.ai > Customize > Skills](https://claude.ai/customize/skills)로 이동합니다
3. Skills 패널에서 `+` 버튼, `Create skill`, `Upload a skill`을 차례로 클릭한 뒤 파일을 선택하거나 끌어다 놓습니다

먼저 Capabilities에서 "Code execution and file creation"을 켜 두세요. 이 설정이 꺼져 있으면 스킬이 실행되지 않습니다.

### Claude Desktop

Claude Desktop은 `.mcpb` 번들(원클릭 Model Context Protocol 패키지)을 통해 `/last30days`를 MCP 서버로 설치합니다.

1. [최신 릴리스](https://github.com/mvanhorn/last30days-skill/releases/latest)로 가서 플랫폼에 맞는 `.mcpb`를 다운로드합니다:
   - macOS Apple Silicon: `last30days-pp-mcp-darwin-arm64.mcpb`
   - macOS Intel: `last30days-pp-mcp-darwin-amd64.mcpb`
   - Linux x86_64: `last30days-pp-mcp-linux-amd64.mcpb`
2. Claude Desktop을 열고 Settings > Extensions로 가서 파일을 끌어다 놓습니다.
3. 안내가 나오면 사용할 소스의 API 키를 붙여 넣습니다. 모든 항목은 선택 사항이며, 전부 건너뛰면 웹 검색만 하는 모드로 동작합니다. 키는 OS 키체인에 저장됩니다.
4. Claude Desktop을 재시작합니다. Claude에게 "research Peter Steinberger"처럼 아무 주제나 조사해 달라고 하면 `research` 도구가 호출됩니다.

**호스트 요구 사항:** PATH에 Python 3.12+가 있어야 합니다. 번들에는 엔진 소스가 들어 있지만 로컬 Python 인터프리터를 사용합니다. Windows에서는 [python.org](https://www.python.org/downloads/)에서 설치하세요. macOS와 대부분의 Linux 배포판에는 호환되는 버전이 기본으로 들어 있습니다.

**키는 Code 스킬과 동기화되지 않습니다.** Claude Desktop과 Claude Code는 의도적으로 별도의 자격 증명 저장소를 사용합니다. Code 스킬용으로 이미 `~/.config/last30days/.env`를 설정했다면, 여기서 같은 키를 한 번 다시 입력해야 합니다.

Windows 지원은 플랫폼별 매니페스트 진입점 문제가 정리될 때까지 보류 중이며, 진행 상황은 후속 이슈에서 다룰 예정입니다.

### OpenClaw

```bash
clawhub install last30days-official
```

트윗이나 답글 게시, 팔로워 목록 내보내기, 미디어 처리, 모니터링, 경품 추첨처럼
`/last30days` 리서치가 아닌 X/Twitter 작업이 필요하다면
[TweetClaw](https://github.com/Xquik-dev/tweetclaw) OpenClaw 플러그인을 함께 쓸 수 있습니다.
TweetClaw는 Xquik-dev가 관리하며, 함께 쓸 수 있는 선택지로 소개할 뿐
last30days가 의존하거나 공식적으로 추천하는 도구는 아닙니다.

### 수동 설치 (개발자용)

```bash
git clone https://github.com/mvanhorn/last30days-skill.git
ln -s "$(pwd)/last30days-skill/skills/last30days" ~/.claude/skills/last30days
```

심볼릭 링크를 쓰면 코드를 고치는 즉시 설치본에도 반영되므로 다시 복사할 필요가 없습니다. `claude.ai`용 `.skill` 파일을 소스에서 빌드하려면 `bash skills/last30days/scripts/build-skill.sh`를 실행하세요. 결과 파일은 `dist/last30days.skill`입니다. Windows를 쓴다면 PowerShell에서 `py -3 -I scripts/build_skill.py`를 실행하세요.

Reddit(댓글 포함), Hacker News, Polymarket, GitHub는 바로 쓸 수 있고, 기업을 조사하면 특허 출원과 채용 페이지도 함께 봅니다. 따로 설정할 것이 없습니다. `/last30days`를 한 번 실행하면 설정 마법사가 무료 arXiv, Techmeme CLI를 비롯해 더 많은 소스를 30초 만에 연결해 줍니다.

## 내 키 연결하기

이 플랫폼들은 서로 연결되어 있지 않습니다. X는 Reddit 여론을 모르고, YouTube는 TikTok을 보지 못합니다. 하지만 내 API 키와 브라우저 토큰을 연결하면, 이 모두를 한 번에 검색할 수 있게 됩니다.

| 소스 | 필요한 것 | 비용 |
|---------|---------------|------|
| Reddit (댓글 포함) + HN + Polymarket + GitHub + StockTwits + 기업 특허 출원과 채용 페이지 | 필요 없음 | 무료 |
| arXiv + Techmeme + Yahoo Finance | 첫 실행 설정이 자동으로 설치하는 무료 CLI | 무료 |
| X / Twitter | 공식 X API용 `X_BEARER_TOKEN` 설정(최근 게시물, 약 최근 1주일분. X 개발자 프로젝트에 전체 아카이브 접근 권한이 있으면 예외. Grok Bot에서는 봇 내장 X 도구 다음의 예비 수단이고, 다른 곳에서는 `LAST30DAYS_X_BACKEND=xapi`로 직접 켜야 함), 또는 아무 브라우저에서 x.com에 로그인, 또는 `XQUIK_API_KEY` / `XAI_API_KEY` 설정 | X API 크레딧은 내 X 개발자 프로젝트에서 차감; 브라우저 쿠키는 무료; 그 밖의 키는 제공자마다 다름 |
| YouTube | `brew install yt-dlp` | 무료 |
| Bluesky | bsky.app의 앱 비밀번호 | 무료 |
| TikTok + Instagram + Threads + Pinterest + LinkedIn + YouTube 댓글 | ScrapeCreators 키 | 10,000회 무료 호출, 이후 사용한 만큼 과금 |
| Threads | ScrapeCreators 키 없이 · [Chrome / Chromium + (Playwright / `uv`)](../CONFIGURATION.md#threads-official-api) · `INCLUDE_SOURCES=threads` | threads.com |
| LinkedIn(게시물과 인물) + Amazon 리뷰(amazon.com) | treg 키: 첫 설정에서 `treg login --github --source last30days`를 제안 | 호출마다 treg 팀 잔액에서 청구: LinkedIn 조회·검색 1회 약 $0.001-0.004, Amazon 검색 1회 $0.0135, 리뷰 가져오기 1회 $0.00015 |
| 키 없이 TikTok (Instagram은 가능한 범위에서) | ScrapeCreators 키가 없을 때 `yt-dlp` 사용; 결과가 적고 댓글 없음 | 무료 |
| `yt-dlp` 전에 TikTok 영상 읽기 (선택) | 키가 필요 없는 TikTok 대체 경로에서 [DataForTok](https://datafortok.com)를 사용하려면 [`DATAFORTOK_API_KEY`](../CONFIGURATION.md#datafortok-tiktok-reader)를 설정하세요. ScrapeCreators 키가 없거나, 크레딧을 모두 사용해 이용할 수 있는 게시물이 하나도 반환되지 않았을 때 이 경로를 사용합니다. DataForTok은 조건을 충족하는 공개 영상 URL에서 제한된 수만 골라 `yt-dlp`보다 먼저 읽기를 시도합니다. 탐색 소스와 `yt-dlp`는 여전히 필요합니다. | 영상 읽기에 성공하면 건당 2크레딧이 차감됩니다. 이메일 확인 후 카드 없이 200크레딧(100건)을 무료로 받을 수 있습니다. last30days에서 대기 시간이 초과되어도 크레딧이 차감될 수 있습니다. |
| `yt-dlp` 전에 Instagram 릴스/게시물 읽기 (선택) | 키가 필요 없는 Instagram 대체 경로에서 [FetchGrid](https://api.fetchgrid.cc)를 사용하려면 [`FETCHGRID_API_KEY`](../CONFIGURATION.md#fetchgrid-instagram-reader)를 설정하세요. ScrapeCreators 키가 없거나 크레딧이 소진되어 사용할 수 있는 게시물이 반환되지 않을 때 동작하며, Instagram이 로컬 추출을 제한할 때 `yt-dlp`보다 먼저 공개 숏코드를 읽습니다. | 성공한 게시물 읽기당 1회 호출(PAYG $0.50/1,000회, 실패 시 $0). 이메일 인증 후 카드 없이 무료 평가 호출 300~1,500회가 제공됩니다. |
| Xiaohongshu (RED) | 로그인된 x-mcp 브라우저 플러그인이나 `xiaohongshu-mcp` 서비스를 실행하고, 실행할 때마다 `--search xhs`를 붙이거나 `.env`에 `INCLUDE_SOURCES=xiaohongshu`를 넣어 켬; last30days가 `http://localhost:18060`, 그다음 `http://host.docker.internal:18060`을 자동으로 확인하며, 사용자 지정 URL은 `XIAOHONGSHU_API_BASE`로 지정 | last30days API 키 불필요; 로컬 브라우저 세션 서비스에 의존 |
| DripStack (프리미엄 금융 뉴스레터) | 직접 켜야 함: 실행할 때마다 `--search dripstack`, 또는 `.env`에 `INCLUDE_SOURCES=dripstack` | 키 불필요; 무료 공개 검색 API |
| Perplexity Agent API / Search API / Deep Research | Perplexity 키, 또는 Sonar를 쓰기 위한 OpenRouter 키 | 사용한 만큼 과금; Perplexity 키가 있으면 Agent API와 백그라운드 Deep Research 사용 가능 |
| [웹 검색](../CONFIGURATION.md#web-search-backend-priority) | 선택 사항: Brave, Exa, Serper 또는 Parallel API 키. Parallel MCP를 사용하려면 `--web-backend=parallel-mcp` 옵션을 지정하세요 | 키 없이 무료로 사용 가능한 옵션이 있으며 API 요금은 제공업체별로 다름 |

### macOS 키체인 (선택)

macOS에서는 `.env` 파일 대신 시스템 키체인에 키를 저장할 수 있습니다. 스킬이 키체인을 자동으로 읽지만 우선순위는 가장 낮아서, 같은 키가 있으면 `.env` 파일과 환경 변수의 값이 우선합니다.

```bash
# Interactive setup — prompts for each known key, skip with empty input
skills/last30days/scripts/setup-keychain.sh

# Or store a single key by hand
security add-generic-password -a "$USER" -s last30days-XAI_API_KEY -w "xai-..."

# Inspect / clean up
skills/last30days/scripts/setup-keychain.sh --list
skills/last30days/scripts/setup-keychain.sh --delete XAI_API_KEY
```

항목은 현재 사용자의 `last30days-<KEY>` 서비스 이름으로 저장됩니다. macOS(Darwin)가 아닌 플랫폼에서는 이 기능이 아무 일도 하지 않으므로, Linux/Windows 사용자에게는 달라지는 것이 없습니다.

이미 다른 서비스 이름으로 키체인에 키를 저장해 두셨나요? 키 값을 복사할 필요 없이, [CONFIGURATION.md](../CONFIGURATION.md#reusing-existing-macos-keychain-items)에 설명된 `LAST30DAYS_KEYCHAIN_ALIASES` 매핑(키 값이 아닌 이름만 담는 설정)을 지정하세요.

소스별로 필요한 키 전체 목록, 추론 모델 제공자 우선순위, 웹 검색 백엔드 우선순위는 [CONFIGURATION.md](../CONFIGURATION.md)를 참고하세요.

## 설정

처음 쓸 때 알아 두면 좋은 내용:

**리서치 파일이 저장되는 위치.** `LAST30DAYS_MEMORY_DIR`의 기본값은 `~/Documents/Last30Days/`입니다(Windows: `C:\Users\<you>\Documents\Last30Days\`). 셸에서 이 환경 변수를 원하는 경로로 바꾸거나, 특정 실행에서만 바꾸려면 `--save-dir <path>`를 쓰세요. 결과를 정해진 경로에 저장해야 한다면 `--output <file>`을 쓰세요. 파일 형식은 `--emit`으로 고른 형식을 따릅니다. 같은 주제를 여러 버전으로 나눠 보관하려면(예: 고객별) `--save-suffix=<name>`을 쓰세요. `--save-dir`로 실행할 때마다 `<slug>-raw[-suffix].md` 파일이 생깁니다. 리서치를 시작하지 않고 어떤 파일을 쓸지만 미리 보려면 `python3 skills/last30days/scripts/last30days.py --preflight`를 실행하세요.

**응답이 끝난 뒤 브리핑 자동 저장.** Claude Code 플러그인은 응답이 끝날 때마다 `scripts/capture_brief_hook.py`를 실행하는 `Stop` 훅(`.claude-plugin/hooks.json`)을 등록합니다. 이 훅은 내 컴퓨터 안에서만 동작합니다. 응답이 완성된 last30days 브리핑으로 끝나면 사본을 `LAST30DAYS_MEMORY_DIR`에 저장하고, 그 밖의 응답에서는 아무것도 저장하지 않습니다. 끄려면 `LAST30DAYS_AUTO_CAPTURE=off`를 설정하세요. 다른 호스트는 `setup --install-hooks`를 실행해야 훅이 설치됩니다.

**에이전트와 워크플로를 위한 구조화된 출력.** `/last30days`에 JSON 출력을 요청하면 구조가 고정되어 있고 버전별로 관리되는 에이전트용 JSON 프로필을 받을 수 있습니다. 스크립트나 개발에서 엔진을 직접 쓸 때는 `python3 skills/last30days/scripts/last30days.py "AI coding agents" --emit=json`을 실행하세요. 버전 관리가 되지 않는 내부 `Report` 원본이 꼭 필요할 때만 `--json-profile=raw`를 추가하세요. [JSON 내보내기 필드 레퍼런스와 버전 정책](../docs/reference/json-export.md)을 참고하세요.

**주제를 정하지 않고 탐색하기.** 이미 아는 주제를 조사하는 대신, 지금 뜨는 주제를 순위별로 정리한 브리핑을 받으려면 `/last30days what's trending in AI agents?`처럼 물어보세요. 에이전트 호스트에서는 명령 세 개로 이루어진 절차가 실행되고, 판단은 호스트의 모델이 맡습니다(모델이 주제 이름을 정하고, 잡음을 거르고, 다룰 가치가 있는지 평가하고, 콘텐츠 기획 포인트를 씁니다). 스크립트나 cron에서 엔진을 직접 쓸 때는 `python3 skills/last30days/scripts/last30days.py --discover "AI agents"`를 실행하세요(한 번에 끝나는 방식으로, 주제 이름은 항상 같은 규칙으로 정해지고 기획 포인트는 없습니다). 버전이 관리되는 탐색 결과 형식을 받으려면 `--emit=json`을 추가하세요. 탐색 모드는 주제 인자나 `--drill`과 함께 쓸 수 없습니다.

**여러 실행에 걸친 트렌드 모니터링.** 기본 모드는 실행할 때마다 그 시점의 결과를 새 마크다운 파일로 만듭니다. 결과를 계속 쌓아 가려면 `--store`를 추가해 SQLite 데이터베이스에 저장하고, 정기 실행에는 [`scripts/watchlist.py`](../skills/last30days/scripts/watchlist.py)를(새 결과가 생기면 Slack / 웹훅으로 알림 가능), 일간 / 주간 요약에는 [`scripts/briefing.py`](../skills/last30days/scripts/briefing.py)를 쓰세요. 정기 실행 구성 방법은 모두 [CONFIGURATION.md](../CONFIGURATION.md#trend-monitoring-store--watchlist--briefings)에 있습니다.

**구독할 수 있는 리서치 라이브러리.** `/last30days`에 라이브러리 피드를 만들어 달라고 하거나, 스크립트나 개발 용도라면 `python3 skills/last30days/scripts/last30days.py library feed`를 직접 실행하세요. 저장된 브리핑을 `index.html`, 로컬 Atom `feed.xml`, 읽기 편한 브리핑 페이지로 만들어 줍니다. HTML 인덱스와 브리핑 페이지를 웹에 올리고 싶을 때만 `--publish`를 추가하세요. 게시는 직접 요청할 때만 이루어지며, 게시하면 기본적으로 공개됩니다. Atom 피드를 구독 가능하게 하려면 생성된 출력 디렉터리를 GitHub Pages 같은 정적 호스트에 올리세요.

**지금까지 조사한 내용 검색.** `/last30days search my library for MCP servers`나 `/last30days have I researched MCP servers before?`라고 물어보세요. 엔진을 직접 쓸 때는 `python3 skills/last30days/scripts/last30days.py library search "MCP servers"`를 실행합니다. 검색은 오프라인으로 동작하며, 저장된 데이터와 검색어가 같으면 결과도 항상 같습니다. 라이브러리 피드가 쓰는 저장된 브리핑을 새로 추가되거나 바뀐 부분만 색인하고, 실행별 저장 기록에서 일치하는 항목을 찾아 합친 뒤, 주제와 날짜별로 묶어 보여 줍니다. 새로 조사할 때도 예전 리서치가 현재 주제와 겹치면 짧은 **From your library** 섹션이 함께 나옵니다. 이렇게 자동으로 붙는 내용을 끄려면 `LAST30DAYS_LIBRARY_CONTEXT=off`를 설정하세요.

고객별 래퍼 스크립트, 카테고리별 비교용 서브레딧 지정, 개발 중인 기능을 먼저 써 보는 실험용 베타 채널도 [CONFIGURATION.md](../CONFIGURATION.md)에 정리되어 있습니다.

## 쇼케이스: 커뮤니티 리서치 피드

last30days로 정기 AI 소식, 시장 동향, 혹은 아주 마니악한 관심사를 정리해 공개하고 계신가요? 공개 라이브러리 URL(또는 `feed.xml`을 정적 호스트에 올린 Atom URL)을 [커뮤니티 쇼케이스 스레드](https://github.com/mvanhorn/last30days-skill/issues/532)에 공유해 주세요. 커뮤니티 피드는 운영자가 제출하는 대로 여기에 링크할 예정이며, 그전까지는 이 스레드에 모읍니다.

## 작동 방식

1. **주제를 입력합니다.** 인물, 기업, 제품, 기술, "X vs Y". 무엇이든 됩니다.
2. **에이전트가 어디를 봐야 할지 찾습니다.** X 계정(창업자 포함), GitHub 저장소, 서브레딧, TikTok 해시태그, YouTube 채널을 찾아냅니다. "Kanye West"라면 r/hiphopheads, @kanyewest, YouTube의 "bully review" 검색을 떠올립니다. "OpenClaw"라면 GitHub의 openclaw/openclaw를 찾아 실시간 스타 수를 가져옵니다.
3. **모든 소스를 동시에 검색합니다.** 여러 검색어로 검색 범위를 넓히고, 결과마다 반응, 관련성, 최신성을 기준으로 점수를 매깁니다.
4. **다른 곳에서는 볼 수 없는 깊이.** 리액션 영상의 YouTube 전체 자막. 추천 수가 붙은 Reddit 상위 댓글. TikTok 캡션. Polymarket 예측 확률. 제목과 링크만 모아 오는 게 아닙니다.
5. **같은 이야기는 하나로 묶습니다.** Reddit에 올라온 Wireless Festival 발표, X에서 오간 이야기, TikTok의 티켓 가격 이야기 = 따로 노는 세 항목이 아니라 하나의 이야기입니다.
6. **하나의 브리핑으로 정리합니다.** 구체적인 데이터를 근거로, 출처를 밝혀 인용하고, 사람들이 실제로 많이 반응한 것을 기준으로 순위를 매깁니다. "이런 걸 찾았습니다"가 아니라 "중요한 건 이겁니다"를 말해 줍니다.
7. **그다음엔 나만의 전문가가 됩니다.** 한 번 실행하고 나면 Claude 세션은 커뮤니티가 아는 것을 전부 알게 됩니다. 이어서 질문해 보세요. 프롬프트 작성, 이메일 초안, 여행 계획, 시스템 설계까지 - 모두 지금 실제로 벌어지는 일을 바탕으로 맡길 수 있습니다.

## 사용자 후기

> "어떤 주제든 최근 30일 치 Reddit, X, YouTube, HN을 뒤져 주는 Claude Code 스킬을 찾았어. 프롬프트까지 써 줘. 지금까지는 글 하나 쓸 때마다 Reddit이랑 X를 직접 뒤졌거든. 탭 하나하나, 스레드 하나하나. 그게 90분씩 걸리는 일인데, 이걸로 그 시간이 통째로 사라져." -@itsjasonai

> "이 스킬 하나가 내 리서치 과정을 통째로 대신해. 주제만 던지면 Reddit, X, 웹에서 사람들이 실제로 하는 이야기를 긁어 와. 철 지난 블로그 글이 아니라 최근 30일의 진짜 대화야." -@itswilsoncharles

> "오늘 GitHub 트렌딩 상위 저장소 10개 중 5개가 Claude 도구야. 1위는 mvanhorn/last30days-skill" -@yieldhunter95

## 오픈 소스

MIT 라이선스. 추적도, 사용 통계 수집도 없습니다. 리서치 내용은 내 컴퓨터에만 남습니다(아래 데이터 처리 참고).

테스트 명령은 [CONTRIBUTING.md](../CONTRIBUTING.md#tests)를 참고하세요.

Python 3.12+, yt-dlp, Node.js(X 검색용으로 함께 들어 있는 Bird 클라이언트), ScrapeCreators API로 만들었습니다. v3 엔진 아키텍처는 [@j-sperling](https://github.com/j-sperling)이 설계했습니다.

PR을 열려면 [CONTRIBUTING.md](../CONTRIBUTING.md)를, 커뮤니티 기여자 전체 목록은 [CONTRIBUTORS.md](../CONTRIBUTORS.md)를, 버전 기록은 [CHANGELOG.md](../CHANGELOG.md)를 참고하세요.

## 데이터 처리

기본적으로 스킬은 전부 내 컴퓨터에서 실행됩니다. 사용하는 검색 API(Reddit, ScrapeCreators 등)로 보내는 요청 외에는 어떤 데이터도 밖으로 나가지 않습니다.

**treg.** treg 키가 있으면 treg(`treg.to`)는 검색어를 받고, 인물 조사에서는 이름, 소속 회사, LinkedIn 핸들도 받습니다. 호출은 treg 팀 잔액에서 청구됩니다. `~/.config/last30days/.env`에서 `TREG_DISCLOSURE=declined`로 두면 LinkedIn과 Amazon은 명시적으로 켰을 때만 실행되고, `EXCLUDE_SOURCES=linkedin,amazon`으로 둘 다 끌 수 있습니다.

**결과 재정렬(리랭킹).** 기본 `auto` 모드에서 엔진은 쓸 수 있는 키를 보고 추론 모델 제공자를 고릅니다. 여기에는 셸 환경에 이미 있는 키(`OPENAI_API_KEY`, `XAI_API_KEY`, `OPENROUTER_API_KEY`, `GOOGLE_API_KEY`, `GEMINI_API_KEY`, 또는 `GOOGLE_GENAI_API_KEY`)도 포함되며, 다른 도구 때문에 설정해 둔 키도 해당됩니다. 제공자가 정해지면 엔진은 관련성 점수를 매기기 위해 리서치 주제와 추려 낸 발췌문을 그 제공자에게 보냅니다. 쓸 수 있는 제공자가 없으면 점수는 내 컴퓨터에서 매깁니다. 선택 순서와 리랭킹을 내 컴퓨터에서만 하도록 설정하는 방법은 [추론 모델 제공자 우선순위](../CONFIGURATION.md#reasoning-provider-priority)를 참고하세요.

**로컬 저장소.** `LAST30DAYS_STORE=1`이 설정되어 있으면 결과는 저장 디렉터리 안의 `research.db`라는 로컬 SQLite 데이터베이스에 저장됩니다(`--save-dir`이 `LAST30DAYS_MEMORY_DIR`보다 우선합니다). 저장 디렉터리가 지정되지 않았다면 데이터베이스는 `~/.local/share/last30days/research.db`에 만들어집니다. 저장 기능을 켜도 데이터베이스가 외부 서비스로 업로드되지는 않습니다. 보존 기간과 삭제 방법(삭제 전에 데이터베이스를 쓰는 프로세스를 먼저 종료하는 방법 포함)은 [CONFIGURATION.md](../CONFIGURATION.md#--store-flag)를 참고하세요.

**GitHub 스타 확인.** 조건에 맞는 대화형 실행은 첫 실행부터 `~/.config/last30days/star-prompt.json`에 로컬 카운터를 기록합니다. 2일 이상에 걸쳐 5회 이상 실행 시 `gh`가 개인 `github.com` 계정에 로그인되어 있으면 읽기 전용 `GET /user/starred/mvanhorn/last30days-skill`을 1회 확인해(주제나 데이터 전송 없음) 이미 스타를 누른 계정은 건너뛰며, 그렇지 않으면 저장소 링크를 1회 표시합니다. `--star-repo`는 명시적 동의 후에만 실행됩니다. `LAST30DAYS_NO_STAR_PROMPT=1`, `DO_NOT_TRACK=1` 또는 `--dismiss-star-prompt`로 비활성화할 수 있습니다.

## 스타 추이

`/last30days`가 리서치 시간을 줄여 주었다면 <a href="https://github.com/mvanhorn/last30days-skill/stargazers">GitHub에서 스타를 눌러</a> 다른 개발자들도 찾을 수 있게 도와주세요.

<a href="https://github.com/mvanhorn/last30days-skill/stargazers">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-light.svg" />
    <img alt="Star History Chart" src="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-light.svg" />
  </picture>
</a>

---

[@slashlast30days](https://x.com/slashlast30days) · Built by [@mvanhorn](https://x.com/mvanhorn) · [github.com/mvanhorn/last30days-skill](https://github.com/mvanhorn/last30days-skill)
