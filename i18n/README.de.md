# /last30days

[English](../README.md) | [Français](README.fr.md) | Deutsch | [Español](README.es.md) | [Português (Brasil)](README.pt-BR.md) | [日本語](README.ja.md) | [简体中文](README.zh-CN.md) | [繁體中文](README.zh-TW.md) | [العربية](README.ar.md) | [فارسی](README.fa.md) | [Türkçe](README.tr.md) | [Tiếng Việt](README.vi.md) | [Русский](README.ru.md) | [Українська](README.uk.md) | [Bahasa Indonesia](README.id.md) | [한국어](README.ko.md)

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

**Die agentische Social-Suchmaschine Nr. 1 — gewichtet nach Upvotes, Likes, Aufrufen und echtem Geld, nicht nach Redaktionen.**

Dieses README beschreibt die aktuelle v5-Pipeline. Die Laufzeitspezifikation der Skill liegt in [skills/last30days/SKILL.md](../skills/last30days/SKILL.md) und ist maßgeblich für das aktuelle Verhalten von Befehlen und Setup.

**Claude Code (empfohlen – automatische Updates über den Marketplace):**
```
/plugin marketplace add mvanhorn/last30days-skill
/plugin install last30days
```

**Codex, Cursor, Copilot, Gemini CLI oder einer von 50+ [Agent Skills](https://agentskills.io)-Hosts:**
```
npx skills add mvanhorn/last30days-skill -g
```
(`-g` installiert global für deinen Benutzer, also in allen Projekten verfügbar. Lass das Flag weg, wenn du die Installation auf ein Projekt beschränken willst.)

Weitere Installationswege (claude.ai im Browser, OpenClaw, manuell) findest du unten im Abschnitt [Installation](#installation).

Null Konfiguration. Reddit, HN, Polymarket und GitHub funktionieren sofort, ebenso Patentanmeldungen und Karriereseiten, wenn dein Thema ein Unternehmen ist. Führe die Skill einmal aus, und der Setup-Assistent schaltet X, YouTube, TikTok, arXiv, Techmeme und mehr in 30 Sekunden frei.

---

Upvotes von Reddit. Likes von X. YouTube-Transkripte. TikTok-Engagement. Polymarket-Quoten, gedeckt durch echtes Geld und Insiderwissen. Das sind Millionen Menschen, die jeden Tag mit ihrer Aufmerksamkeit und ihrem Geldbeutel abstimmen. /last30days durchsucht all das parallel, gewichtet nach dem, womit echte Menschen tatsächlich interagieren, und ein KI-Agent fasst es als Juror zu einem einzigen Briefing zusammen.

Google aggregiert Redaktionen. /last30days durchsucht Menschen.

Diese Suche bekommst du nirgendwo sonst, weil keine einzelne KI Zugriff auf alles hat. Google erfasst weder Reddit-Kommentare noch X-Beiträge. ChatGPT hat einen Deal mit Reddit, kann aber weder X noch TikTok durchsuchen. Gemini hat YouTube, aber kein Reddit. Claude hat nichts davon nativ. Jede Plattform ist ein abgeschotteter Garten mit eigener API, eigenen Tokens, eigener Authentifizierung. Aber du kannst deine eigenen Schlüssel und Browser-Sessions mitbringen – und plötzlich durchsucht ein KI-Agent alle gleichzeitig, wägt sie gegeneinander ab und sagt dir, was wirklich zählt.

Das ist der eigentliche Durchbruch. Keine bessere Suchmaschine, sondern ein Dutzend getrennter Plattformen, die ein Agent miteinander verbindet.

```
/last30days Peter Steinberger
```

Du hast morgen ein Meeting. Du googelst die Person. Du bekommst ihr LinkedIn-Profil von 2023. /last30days zeigt dir, was sie diesen Monat wirklich macht: bei OpenAI eingestiegen, um an Codex zu arbeiten, kämpft gegen Anthropics Verbot von Drittanbieter-Agenten, hat 23 PRs mit 85 % Merge-Rate geliefert, baut „LobsterOS“ für geräteübergreifende Agentensteuerung – und ein Thread in r/ClaudeCode kam auf 569 Upvotes bei der Frage, ob sie ein Held oder „unerträglich“ ist. Verteilt über X-Beiträge, Reddit-Threads, YouTube-Transkripte und GitHub-Commits. Nichts davon stand bei Google.

## Warum es das gibt

Ich habe es gebaut, um bei KI Schritt zu halten. Alles ändert sich täglich, und die Nerds auf Reddit und X wissen es immer zuerst. Ich brauchte bessere Prompts, und die Trainingsdaten lagen immer Monate hinter dem, was die Community längst herausgefunden hatte.

Daraus wurde etwas Größeres. Heute lasse ich es vor einem Sales-Call laufen, um die Wahrheit der letzten 30 Tage über ein Unternehmen zu kennen. Vor einem Meeting, um die aktuellen Tweets und Podcast-Transkripte meines Gegenübers zu lesen. Vor einer Reise nach Disney World, um zu wissen, welche Attraktionen geschlossen sind und was die Community über Genie+ sagt. Bevor ich irgendetwas baue, um zu wissen, an welchen Problemen die Leute wirklich hängen.

Wenn du dich mit einem CEO triffst: Hast du alle Tweets und YouTube-Transkripte der letzten 30 Tage gelesen? Ich schon.

## Quellen, gewichtet von den Menschen

| Quelle | Was dir die Menschen sagen |
|--------|--------------------------|
| **Reddit** | Die ungefilterte Meinung. Top-Kommentare mit echten Upvote-Zahlen, kostenlos, ohne API-Schlüssel. Die echten Meinungen, die Google vergräbt. Mit deinem OK kann es auch als dein eigener angemeldeter Reddit-Account suchen, für mehr Threads und Live-Scores. |
| **X / Twitter** | Die spontane Einschätzung, der Experten-Thread, die erste Reaktion auf eine Eilmeldung. Zuerst informiert, zuerst am Streiten. |
| **YouTube** | Die 45-minütige Tiefenanalyse. Vollständige Transkripte, durchsucht nach den 5 zitierfähigen Sätzen, auf die es ankommt. |
| **TikTok** | Der Creator, der 3,6 Millionen Menschen mit einer Sichtweise erreicht, die du bei Google nie findest. |
| **Instagram Reels** | Die Perspektive der Influencer, inklusive Transkript des Gesprochenen. Das Signal der visuellen Kultur. |
| **Hacker News** | Der Konsens der Entwickler. 825 Punkte, 899 Kommentare. Wo technische Leute wirklich streiten. |
| **Polymarket** | Keine Meinungen. Quoten. Gedeckt durch echtes Geld. 96 % Wahrscheinlichkeit bei Albumverkäufen. 4 % bei einer Übernahme. Der Bericht setzt die Quoten eines Marktes in eine Zeile unter die Story, auf die sie sich beziehen, samt ihrer Bewegung. |
| **GitHub** | Für Personen: PR-Tempo, Top-Repos nach Sternen, Release Notes. Für Themen: Issues und Discussions. |
| **Digg** | Story-Cluster aus allen Digg-Themen (KI, Tech, Welt und Wirtschaft, Sport, Wissenschaft, Gaming, Unterhaltung), sortiert nach Digg Score, mit zuordenbaren Inline-Zitaten von X und ganz ohne X-Authentifizierung. Wird automatisch aktiv, sobald `digg-pp-cli` im PATH liegt. Eine ältere `digg-pp-cli` funktioniert weiterhin, aber nur für KI und Tech und ohne Scores. |
| **arXiv** | Die Fachartikel hinter dem Hype. Neue Forschung im Zeitfenster, kostenlos, ohne API-Schlüssel. Wird automatisch aktiv, sobald `arxiv-pp-cli` im PATH liegt (das Erst-Setup installiert es). |
| **Techmeme** | Die redaktionelle Ebene der Tech-News, begrenzt auf dein 30-Tage-Fenster. Kostenlos, ohne API-Schlüssel. Wird automatisch aktiv, sobald `techmeme-pp-cli` im PATH liegt (das Erst-Setup installiert es). |
| **Yahoo Finance** | Wie der Markt ein Unternehmen bewertet. Die Kursveränderung der Aktie in deinem 30-Tage-Fenster, bei US-Notierungen neben dem S&P 500. Kostenlos, ohne API-Schlüssel. Erscheint, wenn dein Thema ein börsennotiertes Unternehmen oder die Person an seiner Spitze ist und `yahoo-finance-pp-cli` im PATH liegt (das Erst-Setup installiert es). |
| **LinkedIn** | Das berufliche Signal. Beiträge und Artikel, wobei Artikel als starkes Signal gewichtet werden. Mit einem treg-Schlüssel standardmäßig aktiv. |
| **Meta Ads** | Wofür eine Marke bezahlt. Diesen Monat gestartete Meta-Werbemittel mit Anzeigentext, Gutscheincodes und Transkripten. |
| **StockTwits** | Die Stimmung der Trader. Aktiviert sich automatisch, wenn dein Thema ein Ticker oder eine Kryptowährung ist. |
| **Threads** | Die Textebene nach Twitter. Gespräche von Creators und Marken. |
| **Pinterest** | Visuelle Entdeckung. Pins, gespeicherte Beiträge und Kommentare zu Produkten und Ideen. |
| **Xiaohongshu (RED)** | Chinesische Signale zu Lifestyle, Produkten und Creators. Wird ausdrücklich mit `--search xhs` angefordert, wenn lokal ein eingeloggtes x-mcp-Browser-Plugin oder ein `xiaohongshu-mcp`-Dienst läuft. |
| **Juejin** | Chinesische Entwicklerartikel zu frisch Veröffentlichtem, gewichtet nach Likes, Kommentaren, Speicherungen und Aufrufen. Aktivierung mit `--search juejin` oder `INCLUDE_SOURCES=juejin`. Kostenlos, ohne API-Schlüssel. |
| **V2EX** | Das chinesische Entwicklerforum: Threads und Antworten aus den Top-Themen. Aktivierung mit `--search v2ex` oder `INCLUDE_SOURCES=v2ex`. Kostenlos, ohne API-Schlüssel. |
| **Bilibili** | Videos. Optional ohne API-Schlüssel · `--search bilibili` / `INCLUDE_SOURCES=bilibili` |
| **Douyin** | Kurzvideos über DuckDuckGo und Startpage. Optional ohne API-Schlüssel · `--search douyin` / `INCLUDE_SOURCES=douyin` |
| **Weibo** | Kurzbeiträge. Optional ohne API-Schlüssel · `--search weibo` / `INCLUDE_SOURCES=weibo` |
| **Zhihu** | Fragen, Antworten und Artikel. Optional ohne API-Schlüssel · `--search zhihu` / `INCLUDE_SOURCES=zhihu` |
| **Bluesky** | Die dezentrale soziale Ebene. AT-Protocol-Beiträge aus der Abwanderung nach Twitter. |
| **Perplexity** | Gesteuerte Agent-API-Synthese, OpenRouter-Sonar-Fallback, Rohtreffer der Search API und explizite Deep Research. |
| **DEV Community (dev.to)** | Entwicklerartikel und Top-Kommentare über die öffentliche API ohne Schlüssel. Aktivierung mit `--devto-tags`, `--search devto` oder `INCLUDE_SOURCES=devto`. |
| **Truth Social** | Beitragssuche mit `TRUTHSOCIAL_TOKEN`; nach Authentifizierung verfügbar. |
| **Telegram** | Öffentliche Beiträge aus benannten Kanälen. Optional; benötigt `SCRAPECREATORS_API_KEY` und eine Kanalliste. Keine Suche nach neuen Kanälen über Stichwörter. |
| **Trustpilot** | TrustScore des Unternehmens, Anzahl der Bewertungen und eine KI-Zusammenfassung des Kundenfeedbacks. Optional; benötigt `trustpilot-pp-cli` im PATH und eine nutzbare Sitzung. |
| **Amazon** | Produktbewertungen, Preise und Kundenrezensionen. Mit einem treg-Schlüssel läuft amazon.com bei Fragen zu Produkten und Käufen; andere Shops brauchen eine authentifizierte `brightdata`-CLI und verbrauchen deine Bright-Data-Credits. |
| **DripStack** | Finanznewsletter und Analystenberichte über eine öffentliche API ohne Schlüssel. Aktivierung mit `--search dripstack` oder `INCLUDE_SOURCES=dripstack`. |
| **Jobs / Karriereseiten** | Wofür ein Unternehmen einstellt, gelesen von seiner eigenen Karriereseite (Workday, Apple, Amazon, Google, Microsoft, Netflix, Oracle und mehr). Ein Unternehmenslauf liest sie automatisch, und Stellen, die auf etwas Unangekündigtes hindeuten, werden zu Jobs Page Secret Signals. Auch auswählbar mit `--hiring-signals`, `--search jobs` oder im Rechercheplan. |
| **Patente** | Neue US-Patentanmeldungen eines Unternehmens als Beleg dafür, woran es arbeitet, bevor es etwas ausliefert. Kostenlos, ohne API-Schlüssel. Erscheint, wenn dein Thema ein Unternehmen ist. Eine Anmeldung wird nur dann zu einem Patent Secret Signal, wenn sie untypisch für das Unternehmen ist oder etwas beschreibt, das es noch nicht ausgeliefert oder angekündigt hat. |
| **Lokaler Korpus** | Deine lokalen Markdown- und Textdateien sowie PDFs, wenn `pdftotext` im PATH ist. Aktivierung mit `--corpus` oder `LAST30DAYS_CORPUS_DIRS`. |
| **Web** | Die redaktionelle Berichterstattung, die Blog-Vergleiche. Ein Signal von vielen, nicht das einzige. |

Bitte `/last30days`, die benötigten Quellen einzubeziehen. Ihre Verfügbarkeit hängt von Zugangsdaten, installierten Werkzeugen, dem Thema und der ausdrücklichen Aktivierung ab. Details findest du unter [Voraussetzungen der Quellen](../CONFIGURATION.md#source-requirements).

Ein Reddit-Thread mit 1.500 Upvotes ist ein stärkeres Signal als ein Blogbeitrag, den niemand gelesen hat. Ein TikTok mit 3,6 Millionen Aufrufen sagt mehr darüber aus, was kulturell relevant ist, als jede Pressemitteilung. Polymarket-Quoten mit 66.000 $ Handelsvolumen dahinter lassen sich schwerer wegdiskutieren als die Vermutung eines Kommentators.

Die Synthese sortiert nach dem, womit echte Menschen tatsächlich interagiert haben. Soziale Relevanz, nicht SEO-Relevanz.

## Wofür die Leute es wirklich nutzen

**Vor einem Meeting.** `/last30days Peter Steinberger` – beim Codex-Team von OpenAI eingestiegen, kämpft gegen Anthropics Verbot von Drittanbieter-Agenten, 23 PRs mit 85 % Merge-Rate auf GitHub gemergt, baut LobsterOS für geräteübergreifende Agentensteuerung. r/ClaudeCode: „Seit OpenClaw erschienen ist, war allgemein bekannt: Wer es über etwas anderes als die API laufen lässt, fliegt irgendwann raus“ (227 Upvotes). Das steht so nicht auf LinkedIn.

**Um zu sehen, was ein Unternehmen baut, bevor es ausliefert.** `/last30days Apple` – das Jobs Page Secret Signal markierte eine neue Director-Stelle, die testet, ob Anfragen Transaktionen auslösen, die über Partner-APIs und Finanzsysteme laufen, was nach Qualitätskontrolle für einen Assistenten klingt, der Käufe abschließt. Das Patent Secret Signal markierte eine Anmeldung zum Ändern des Zustands eines Geräts durch Antippen in einem gespeicherten Foto deines Raums. Polymarket sah Apple bei 91 % als größtes Unternehmen der Welt zum Jahresende. `/last30days Alphabet` fand eine Product-Manager-Stelle für „YouTube Ads Agentic Buyflows“, und die Aktienzeile lautete minus 17,6 % über 30 Tage während der S&P 500 um 3,6 % fiel, mit dem schlechtesten Tag am Oct 29 (-12.6%). Für einen reinen Hiring-Bericht ergänze `--hiring-signals`.

**Um ein Thema vor seinem Höhepunkt zu finden.** Frag `/last30days what's exploding in AI agents?`, und die Skill wechselt in den Discovery-Modus: Die Engine durchkämmt Reddit-Kategorielisten, die Front- und Best-Stories von Hacker News, Digg-Stories und X, sofern du authentifiziert bist. Dein Agent bewertet die Vorschläge (Namen, Müllfilterung, inhaltliche Relevanz) und schreibt Podcast- und X-Artikel-Ansätze. Am Ende bekommst du 5 bis 10 nach Velocity sortierte Themen. Jedes Ergebnis enthält quellenübergreifende Zahlen, ein Momentum-Label und einen startklaren Folgebefehl `/last30days "<topic>"`.

**Wenn etwas erscheint.** `/last30days Kanye West` – Großbritannien hat sein Visum blockiert, das Wireless Festival wurde abgesagt, die Sponsoren sind abgesprungen. Aber BULLY stieg auf Platz 2 der Billboard-Charts ein. Fantano kam aus seinem „Yay sabbatical“ zurück, um es zu rezensieren (653.000 Aufrufe). Beim SoFi Homecoming holte er Lauryn Hill und Travis Scott für 44 Songs auf die Bühne. Polymarket: „Wird Kanye wieder twittern?“ 86 % Ja. 23 Reddit-Threads, 17 YouTube-Videos, 86.000 Upvotes.

**Um Tools zu vergleichen.** `/last30days OpenClaw vs Hermes vs Paperclip` – „Das sind keine Konkurrenten, das sind Schichten.“ OpenClaw ist die ausführende Ebene (351.000 GitHub-Sterne, produktiv), Hermes ist das sich selbst verbessernde Gehirn (31.000 Sterne), Paperclip ist das Organigramm (49.000 Sterne). Die Sternzahlen kommen live aus der GitHub-API, nicht aus veralteten Blogbeiträgen. Vergleichstabelle mit Architektur, Speicher, Sicherheit und idealem Einsatzzweck. Laut @IMJustinBrooke: „OpenClaw = Glumanda, Hermes = Glurak.“

**Um die Welt zu verstehen.** `/last30days Iran vs USA` – Tag 38 des Krieges. Trumps Ultimatum bis Dienstag, damit der Iran die Straße von Hormus wieder öffnet. Zwei US-Kampfjets abgeschossen. Öl bei 126 $ pro Barrel. Die IEA nannte es „die größte Versorgungsstörung in der Geschichte des globalen Ölmarkts“. Polymarket: Waffenstillstand bis zum 31. Dezember bei 74 %. 27 X-Beiträge, 10 YouTube-Videos, 20 Prognosemärkte.

**Vor einer Reise.** `/last30days Universal Epic Universe` – die Erweiterung ist bereits im Bau. Baugenehmigung „Project 680“ eingereicht. Eine Feuerwerksshow ist über die Infrastruktur belegt, aber noch nicht angekündigt. Wartezeiten: Mine-Cart Madness im Schnitt 148 Minuten. Noch keine Jahreskarte, und die Einheimischen sind genervt. Stardust Racers steht bis zum 5. April wegen Renovierung still.

**Um schnell etwas zu lernen.** `/last30days Nano Banana Pro prompting` – JSON-strukturierte Prompts lösen den Tag-Wildwuchs ab. Das verschachtelte Format von @pictsbyai verhindert „Concept Bleeding“. Bearbeiten schlägt neu generieren. Und danach schreibt dir die Skill einen produktionsreifen Prompt, der genau das umsetzt, was die Community als funktionierend beschrieben hat.

## Was neu ist

v5 ist für zwei Aufgaben gebaut: ein Produkt prüfen, bevor du es kaufst, und eine Person samt ihrer Firma nachschlagen, bevor du sie triffst. Die neuen Belege sind Amazon-Rezensionen und LinkedIn, gelesen über treg:

- Vor dem Kauf: Frag nach einem Produkt, und der Bericht ergänzt Bewertungen, Preise und schriftliche Rezensionen von Amazon (amazon.com) zu dem, was Reddit, YouTube und TikTok sagen.
- Vor einem Termin: Ein Personenlauf (`--employer`, `--linkedin` oder `--email`) liest das LinkedIn-Profil, den Werdegang und die letzten Beiträge der Person, neben dem, was ihre Firma tut.
- Eine Anmeldung: Die Ersteinrichtung bietet direkt nach dem ScrapeCreators-Schritt `treg login --github --source last30days` an (Anmeldung mit GitHub). Mit diesem Schlüssel ist LinkedIn standardmäßig aktiv, und Amazon läuft nur bei Fragen zu Produkten und Käufen.
- Kosten: Aufrufe werden vom Guthaben deines treg-Teams abgerechnet. Zu Katalogpreisen ungefähr 0,001-0,004 $ pro LinkedIn-Personensuche, 0,002-0,004 $ pro LinkedIn-Beitragssuche, 0,0135 $ pro Amazon-Produktsuche und 0,00015 $ pro Abruf von Rezensionen. 10 $ reichen für etwa 2.500 Personensuchen oder 650-700 Amazon-Abfragen in Standardtiefe (eine Suche plus drei Rezensionsabrufe).
- Du hast schon einen treg-Schlüssel: Dein erster v5-Lauf fragt einmal nach. Die Antwort wird als `TREG_DISCLOSURE` (`accepted` oder `declined`) in `~/.config/last30days/.env` gespeichert; ändere diese Zeile, um sie zu ändern. Ablehnen behält das Verhalten von v4.
- Vor dem Update: `EXCLUDE_SOURCES=linkedin` stoppt jetzt jeden LinkedIn-Abruf zu einer Person, auch Deepline-Abfragen.
- Vor dem Update (Skripte in Agent-Sitzungen): normale lokale Recherchen, die ohne `--plan` aus einer Agent-Sitzung gestartet werden, beenden sich jetzt mit Code 2 statt intern zu planen; setze `LAST30DAYS_ALLOW_ENGINE_PLAN=1` in der Prozessumgebung für Headless-/Cron-Skripte (`--auto-resolve`, Vergleiche, gehostete Recherche, Watchlist und MCP sind ausgenommen).

v4 liest, was ein Unternehmen vorhat, bevor es es ankündigt, und macht jeden Bericht leichter zitierbar:

- Patent Secret Signals: Ein Unternehmenslauf liest die US-Patentanmeldungen des Monats, ohne Schlüssel, und markiert nur die, die untypisch sind oder etwas Unangekündigtes beschreiben.
- Jobs Page Secret Signals: Es liest die eigene Karriereseite des Unternehmens und markiert die Stellen, die verraten, was kommt, einschließlich neuer Teams, über die noch niemand berichtet hat.
- Zitatzeilen: Die besten Kommentare von Reddit, X, YouTube, TikTok und Instagram stehen in einer eigenen Zeile unter der Story, die sie stützen, bei Bedarf übersetzt, und auch ein in einem Video gesprochener Satz kann zitiert werden.
- Polymarket-Quotenzeile: eine Zeile unter der Story, auf die sie sich bezieht, mit der Bewegung der Quoten.
- Yahoo Finance-Zeile: der Aktienkurs eines börsennotierten Unternehmens der letzten 30 Tage neben dem S&P 500, dazu die größte Tagesbewegung.
- Weiß, wen du meinst: „Apple“ wird von selbst auf das Unternehmen, seine Website und sein Kürzel aufgelöst.
- Reddit als du: Mit deinem OK sucht Reddit als dein eigener angemeldeter Account.
- Digg deckt jetzt jedes Thema ab, nicht nur KI und Tech.

Die [neueste Veröffentlichung](https://github.com/mvanhorn/last30days-skill/releases/latest) zeigt die aktuell veröffentlichte Version; [CHANGELOG.md](../CHANGELOG.md) enthält die Änderungen je Version. Noch nicht veröffentlichte Änderungen auf dem Standardbranch stehen in [changelog.d/](../changelog.d/).

Dieses README beschreibt den aktuellen Quellcode; deine installierte Version kann davon abweichen.

## Installation

| Umgebung | Installation | Updates |
|---------|---------|---------|
| **Claude Code** (empfohlen) | `/plugin marketplace add mvanhorn/last30days-skill` | Automatisch über den Marketplace, oder `claude plugin update last30days@last30days-skill` |
| **Grok** (xAI Build CLI) | `grok plugin marketplace add mvanhorn/last30days-skill`, dann `grok plugin install last30days` | `grok plugin update last30days` |
| **Grok Bot** | [Über den Grok-Bot-Marketplace hinzufügen](https://x.ai/bot/marketplace/bots/last30days) | Wird vom Marketplace verwaltet |
| **Codex, Cursor, Copilot, Gemini CLI oder einer von 50+ [Agent Skills](https://agentskills.io)-Hosts** | `npx skills add mvanhorn/last30days-skill -g` | `npx skills update last30days -g` |
| **claude.ai** (Browser) | [`last30days.skill` herunterladen](https://github.com/mvanhorn/last30days-skill/releases/latest/download/last30days.skill) und über claude.ai > Customize > Skills > + > Create skill > Upload a skill hochladen | Neu herunterladen und erneut hochladen |
| **Claude Desktop** | [Die `.mcpb` für deine Plattform herunterladen](https://github.com/mvanhorn/last30days-skill/releases/latest) und in Settings > Extensions ziehen | Neu herunterladen und das neue Bundle hineinziehen |
| **OpenClaw** | `clawhub install last30days-official` | `clawhub update last30days-official` |

Das Projekt hat bisher keine Installationsmethode für [**ChatGPT Work**](../CONFIGURATION.md#chatgpt-work) bestätigt. Ein Nutzer meldete beim Hochladen einer angepassten Kopie von v3.31.0 den Fehler HTTP 422 (`skill did not pass the safety scan`). Die Ursache ist unbekannt. Wähle eine Plattform aus der Tabelle oben.

### Claude Code (empfohlen)

```
/plugin marketplace add mvanhorn/last30days-skill
```

Empfohlen, weil der Claude-Code-Marketplace die Updates für dich übernimmt: Der Plugin-Cache ist versioniert und aktualisiert sich automatisch, sobald ein neues Release erscheint. Mit `claude plugin update last30days@last30days-skill` erzwingst du eine Prüfung.

Wenn du lieber den Agent-Skills-Installationsweg unter Claude Code nutzt, wird auch der unterstützt:

```
npx skills add mvanhorn/last30days-skill -g -a claude-code
```

### Schnell-Testlink

[Last30Days Research Skill in Telegram oder WhatsApp ausprobieren](https://app.clawmama.run/skills/2ne05f/hermes?utm_source=github&utm_medium=issue&utm_campaign=skill_outreach_mvanhorn_last30days_skill)

Das native Plugin und die `npx skills`-Installation können nebeneinander existieren. Beachte aber: Claude Code dedupliziert nicht über Installationsmethoden hinweg. Wenn sowohl das Marketplace-Plugin als auch die `npx skills`-Kopie aktiv sind, taucht `/last30days` doppelt auf. Nutze pro Rechner eine Installationsmethode.

### Grok (xAI Build CLI)

[Grok Build](https://docs.x.ai/build/features/skills-plugins-marketplaces) (`grok`) installiert last30days als natives Plugin. Die direkte Installation folgt dem Repository:

```bash
grok plugin install mvanhorn/last30days-skill
```

Oder füge dieses Repository als Marketplace-Quelle hinzu und installiere anschließend über den Plugin-Namen:

```bash
grok plugin marketplace add mvanhorn/last30days-skill
grok plugin install last30days
```

Mit `--trust` überspringst du die Installationsbestätigung. Aktualisieren kannst du mit `grok plugin update last30days`. Grok liest aus Kompatibilitätsgründen auch die Claude-Code-Manifeste; das native `.grok-plugin/`-Paar ist der bevorzugte Weg – und genau darauf verweist ein offizieller Eintrag im [xAI-Marketplace](https://github.com/xai-org/plugin-marketplace). `npx skills add` bleibt ein gültiger Fallback über alle Hosts hinweg. Auf [Grok Bot](https://x.ai/bot/marketplace/bots/last30days), wo last30days aus dem Marketplace installiert wird, funktioniert X sofort über die eingebauten X-Tools des Bots, danach über den X-Connector des Bots, mit der offiziellen X-API (`X_BEARER_TOKEN`) als Fallback.

### Codex, Cursor, Copilot, Gemini CLI und weitere Agent-Skills-Hosts

Installiere über die offene [Agent Skills](https://agentskills.io)-CLI – sie unterstützt 50+ Hosts, darunter `codex`, `cursor`, `github-copilot`, `gemini-cli`, `claude-code`, `windsurf`, `cline`, `continue`, `roo`, `aider-desk`, `opencode`, `goose` und weitere (vollständige Liste im [Repository vercel-labs/skills](https://github.com/vercel-labs/skills)).

```bash
npx skills add mvanhorn/last30days-skill -g
```

Das Flag `-g` (global) installiert in dein Benutzerverzeichnis, sodass die Skill in allen Projekten verfügbar ist. Ohne `-g` installiert `npx skills` projektlokal nach `./.skills/` (und wird mit dem Repository eingecheckt). Für ein Werkzeug, mit dem du die ganze Welt recherchierst, willst du die globale Installation.

Codex Desktop und andere Hosts, die auf Ordnerebene arbeiten, funktionieren sowohl in gewöhnlichen Ordnern als auch in Git-Repositories. Um zu prüfen, was ein Lauf lesen und schreiben würde, ohne eine Recherche zu starten, führe das mitgelieferte `scripts/last30days.py --preflight` aus dem geladenen Skill-Verzeichnis aus; in einem Checkout des Quellcodes lautet der entsprechende Befehl `python3 skills/last30days/scripts/last30days.py --preflight`. Er zeigt dir, woher die Konfiguration stammt, welche Browser-Cookies gelesen würden, welche Dateien geschrieben würden, welche optionalen Befehle es gibt und welche Projektkonfiguration ignoriert wird – ohne Cookies zu lesen, Dateien zu schreiben oder eine Recherche zu starten. Die Ersteinrichtung braucht das nicht.

Standardmäßig wird für den Host installiert, den `npx skills` erkennt. Um gezielt einen (oder mehrere) anzusprechen:

```bash
npx skills add mvanhorn/last30days-skill -g -a codex
npx skills add mvanhorn/last30days-skill -g -a cursor
npx skills add mvanhorn/last30days-skill -g -a gemini-cli
npx skills add mvanhorn/last30days-skill -g -a codex -a cursor
```

Später aktualisieren mit:

```bash
npx skills update last30days -g
```

Oder aktualisiere alles, was du global über `npx skills` installiert hast:

```bash
npx skills update -g
```

Auflisten und entfernen kannst du mit `npx skills list -g` und `npx skills remove last30days -g`.

### DeepSeek Harness

[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) (DSH) lädt Skills aus `~/.agents/skills` (oder `$DSH_AGENTS_HOME/skills`, falls gesetzt). Genau dort legt die globale Installation mit `npx skills add mvanhorn/last30days-skill -g` last30days ab, DSH findet den Skill also ohne weitere Einrichtung. Starte DSH nach der Installation neu.

### claude.ai (Browser)

1. [`last30days.skill` herunterladen](https://github.com/mvanhorn/last30days-skill/releases/latest/download/last30days.skill) – aus dem neuesten Release
2. Geh zu [claude.ai > Customize > Skills](https://claude.ai/customize/skills)
3. Klicke im Skills-Panel auf `+`, dann auf `Create skill` > `Upload a skill`, und wähle die Datei aus oder zieh sie hinein

Aktiviere vorher unter Capabilities die Option „Code execution and file creation“ – ohne sie laufen Skills nicht.

### Claude Desktop

Claude Desktop installiert `/last30days` als MCP-Server über ein `.mcpb`-Bundle (ein Model-Context-Protocol-Paket zum Ein-Klick-Installieren).

1. Öffne das [neueste Release](https://github.com/mvanhorn/last30days-skill/releases/latest) und lade die `.mcpb` für deine Plattform herunter:
   - macOS Apple Silicon: `last30days-pp-mcp-darwin-arm64.mcpb`
   - macOS Intel: `last30days-pp-mcp-darwin-amd64.mcpb`
   - Linux x86_64: `last30days-pp-mcp-linux-amd64.mcpb`
2. Öffne Claude Desktop, geh zu Settings > Extensions und zieh die Datei hinein.
3. Füge auf Nachfrage die API-Schlüssel für die Quellen ein, die du aktivieren willst. Jedes Feld ist optional – überspringst du alle, fällt die Engine auf den reinen Web-Modus zurück. Die Schlüssel landen im Schlüsselbund deines Betriebssystems.
4. Starte Claude Desktop neu. Bitte Claude, „zu Peter Steinberger zu recherchieren“ oder zu einem beliebigen anderen Thema, und es ruft das Tool `research` auf.

**Voraussetzung auf dem Host:** Python 3.12+ im PATH. Das Bundle bringt den Quellcode der Engine mit, nutzt aber deinen lokalen Python-Interpreter. Unter Windows installierst du ihn von [python.org](https://www.python.org/downloads/); macOS und die meisten Linux-Distributionen bringen bereits eine kompatible Version mit.

**Die Schlüssel werden nicht mit der Claude-Code-Skill geteilt.** Claude Desktop und Claude Code halten bewusst getrennte Speicher für Zugangsdaten. Wenn du `~/.config/last30days/.env` bereits für die Claude-Code-Skill eingerichtet hast, gibst du dieselben Schlüssel hier einmalig erneut ein.

Windows-Unterstützung ist zurückgestellt, bis die plattformspezifischen Einstiegspunkte im Manifest geklärt sind; verfolgt wird das in einem eigenen Issue.

### OpenClaw

```bash
clawhub install last30days-official
```

Für X/Twitter-Aktionen außerhalb der `/last30days`-Recherche – Tweets oder
Antworten posten, Follower exportieren, Medien verwalten, Accounts beobachten
und Verlosungen auswerten – nutzt du [TweetClaw](https://github.com/Xquik-dev/tweetclaw)
als ergänzendes OpenClaw-Plugin. TweetClaw wird von Xquik-dev gepflegt und ist
hier nur als optionale Ergänzung aufgeführt, nicht als Abhängigkeit oder
Empfehlung von last30days.

### Manuell (für Entwickler)

```bash
git clone https://github.com/mvanhorn/last30days-skill.git
ln -s "$(pwd)/last30days-skill/skills/last30days" ~/.claude/skills/last30days
```

Der Symlink hält die Installation beim Bearbeiten mit deinem Arbeitsverzeichnis synchron – erneutes Kopieren entfällt. Für `claude.ai` baust du die `.skill`-Datei aus dem Quellcode: `bash skills/last30days/scripts/build-skill.sh` erzeugt `dist/last30days.skill`. Unter Windows führst du `py -3 -I scripts/build_skill.py` in PowerShell aus.

Reddit (mit Kommentaren), Hacker News, Polymarket und GitHub funktionieren sofort, dazu Patentanmeldungen und Karriereseiten bei einem Unternehmensthema. Null Konfiguration. Führe `/last30days` einmal aus, und der Setup-Assistent schaltet in 30 Sekunden weitere Quellen frei, darunter die kostenlosen CLIs für arXiv und Techmeme.

## Bring deine eigenen Schlüssel mit

Diese Plattformen haben nichts miteinander zu tun. X weiß nicht, was Reddit denkt. YouTube sieht TikTok nicht. Aber du kannst deine eigenen API-Schlüssel und Browser-Tokens mitbringen – und hast auf einen Schlag Zugriff auf alle gleichzeitig.

| Quellen | Was du brauchst | Kosten |
|---------|---------------|------|
| Reddit (mit Kommentaren) + HN + Polymarket + GitHub + StockTwits + Patentanmeldungen und Karriereseiten von Unternehmen | Nichts | Kostenlos |
| arXiv + Techmeme + Yahoo Finance | Kostenlose CLIs, die das Erst-Setup automatisch installiert | Kostenlos |
| X / Twitter | `X_BEARER_TOKEN` für die offizielle X-API setzen (aktuelle Posts, etwa die letzte Woche, sofern dein X-Entwicklerprojekt keinen Vollarchiv-Zugang hat; auf Grok Bot ein Fallback nach den eingebauten X-Tools des Bots, anderswo per Opt-in mit `LAST30DAYS_X_BACKEND=xapi`), oder in einem beliebigen Browser bei x.com anmelden, oder `XQUIK_API_KEY` / `XAI_API_KEY` setzen | X-API-Guthaben stammt aus deinem X-Entwicklerprojekt; Browser-Cookies sind kostenlos; andere Schlüssel hängen vom Anbieter ab |
| YouTube | `brew install yt-dlp` | Kostenlos |
| Bluesky | App-Passwort von bsky.app | Kostenlos |
| TikTok + Instagram + Threads + Pinterest + LinkedIn + YouTube-Kommentare | Ein ScrapeCreators-Schlüssel | 10.000 kostenlose Aufrufe, danach nutzungsabhängig |
| Threads | Ohne ScrapeCreators-Schlüssel · [Chrome / Chromium + (Playwright / `uv`)](../CONFIGURATION.md#threads-official-api) · `INCLUDE_SOURCES=threads` | threads.com |
| LinkedIn (Beiträge und Personen) + Amazon-Rezensionen (amazon.com) | Ein treg-Schlüssel: Die Ersteinrichtung bietet `treg login --github --source last30days` an | Pro Aufruf vom Guthaben deines treg-Teams: etwa 0,001-0,004 $ pro LinkedIn-Suche, 0,0135 $ pro Amazon-Suche, 0,00015 $ pro Rezensionsabruf |
| TikTok (und Instagram, eingeschränkt) ohne Schlüssel | `yt-dlp`, genutzt, wenn kein ScrapeCreators-Schlüssel gesetzt ist; weniger Ergebnisse, keine Kommentare | Kostenlos |
| TikTok-Videoabrufe vor `yt-dlp` (optional) | Mit [`DATAFORTOK_API_KEY`](../CONFIGURATION.md#datafortok-tiktok-reader) nutzt der schlüssellose TikTok-Fallback [DataForTok](https://datafortok.com). Er greift, wenn kein ScrapeCreators-Schlüssel eingerichtet ist oder ScrapeCreators keine Credits mehr hat und keine brauchbaren Beiträge liefert. DataForTok versucht vor `yt-dlp`, eine begrenzte Zahl geeigneter öffentlicher Video-URLs abzurufen. Eine Quelle für die Videosuche und `yt-dlp` bleiben erforderlich. | 2 Credits pro erfolgreichem Videoabruf. Nach bestätigter E-Mail-Adresse gibt es 200 kostenlose Credits (100 Abrufe), ohne dass eine Karte nötig ist. Ein Abruf kann auch dann Credits kosten, wenn last30days das Zeitlimit erreicht. |
| Instagram-Reel-/Beitragsabrufe vor `yt-dlp` (optional) | Mit [`FETCHGRID_API_KEY`](../CONFIGURATION.md#fetchgrid-instagram-reader) nutzt der schlüssellose Instagram-Fallback [FetchGrid](https://api.fetchgrid.cc). Er greift, wenn kein ScrapeCreators-Schlüssel eingerichtet ist oder ScrapeCreators keine Credits mehr hat und keine brauchbaren Beiträge liefert. FetchGrid liest gefundene öffentliche Reel-/Beitrags-Shortcodes vor `yt-dlp`, wenn Instagram den lokalen Abruf blockiert. | 1 Abruf pro erfolgreichem Beitrag ($0,50/1.000 PAYG, $0 bei Fehlern). 300–1.500 kostenlose Testabrufe nach E-Mail-Bestätigung, ohne Karte. |
| Xiaohongshu (RED) | Ein eingeloggtes x-mcp-Browser-Plugin oder einen `xiaohongshu-mcp`-Dienst laufen lassen und die Quelle mit `--search xhs` pro Durchlauf oder `INCLUDE_SOURCES=xiaohongshu` in `.env` zuschalten; last30days probiert automatisch `http://localhost:18060` und danach `http://host.docker.internal:18060`, oder du setzt `XIAOHONGSHU_API_BASE` für eine eigene URL | Kein last30days-API-Schlüssel nötig; hängt von deinem lokalen Browser-Session-Dienst ab |
| DripStack (Premium-Finanznewsletter) | Zuschaltbar: `--search dripstack` pro Durchlauf, oder `INCLUDE_SOURCES=dripstack` in `.env` | Kein Schlüssel; kostenlose öffentliche Such-API |
| Perplexity Agent API / Search API / Deep Research | Ein Perplexity-Schlüssel, oder ein OpenRouter-Schlüssel als Sonar-Fallback | Nutzungsabhängig; ein direkter Schlüssel aktiviert Agent API und Deep Research im Hintergrund |
| [Websuche](../CONFIGURATION.md#web-search-backend-priority) | Optional: ein API-Schlüssel für Brave, Exa, Serper oder Parallel. Parallel MCP aktivierst du mit `--web-backend=parallel-mcp` | Kostenlose Optionen ohne Schlüssel; API-Preise variieren |

### macOS Keychain (optional)

Unter macOS kannst du Schlüssel im System-Schlüsselbund statt in einer `.env`-Datei ablegen. Die Skill liest sie automatisch aus, allerdings mit der niedrigsten Priorität – bei einer Kollision gewinnen weiterhin `.env`-Dateien und die Prozessumgebung.

```bash
# Interactive setup — prompts for each known key, skip with empty input
skills/last30days/scripts/setup-keychain.sh

# Or store a single key by hand
security add-generic-password -a "$USER" -s last30days-XAI_API_KEY -w "xai-..."

# Inspect / clean up
skills/last30days/scripts/setup-keychain.sh --list
skills/last30days/scripts/setup-keychain.sh --delete XAI_API_KEY
```

Die Einträge werden für den aktuellen Benutzer unter dem Dienstnamen `last30days-<KEY>` gespeichert. Auf Nicht-Darwin-Plattformen tut der Loader nichts, für Linux- und Windows-Nutzer ändert sich also am Verhalten nichts.

Du hast bereits Schlüssel unter anderen Keychain-Dienstnamen? Dann setz das nicht geheime Mapping `LAST30DAYS_KEYCHAIN_ALIASES`, das in [CONFIGURATION.md](../CONFIGURATION.md#reusing-existing-macos-keychain-items) beschrieben ist, statt Geheimnisse zu kopieren.

Die vollständige Schlüsselmatrix pro Quelle, die Priorität der Reasoning-Anbieter und die Priorität der Websuche-Backends stehen in [CONFIGURATION.md](../CONFIGURATION.md).

## Konfiguration

Zwei Dinge, die du vermutlich schon am ersten Tag wissen willst:

**Wo die Rechercheergebnisse landen.** `LAST30DAYS_MEMORY_DIR` zeigt standardmäßig auf `~/Documents/Last30Days/` (unter Windows: `C:\Users\<you>\Documents\Last30Days\`). Überschreib das, indem du die Umgebungsvariable in deiner Shell auf einen beliebigen Pfad setzt, oder mit `--save-dir <path>` pro Durchlauf. Nutze `--output <file>`, wenn du das gerenderte Ergebnis an einem exakten Pfad brauchst – im Format, das `--emit` vorgibt. Mit `--save-suffix=<name>` hältst du mehrere Varianten desselben Themas auseinander (etwa pro Kunde). Jeder Durchlauf mit `--save-dir` erzeugt `<slug>-raw[-suffix].md`. Optional zeigt `python3 skills/last30days/scripts/last30days.py --preflight`, welche Dateien geschrieben würden, ohne eine Recherche zu starten.

**Brief-Erfassung nach jedem Zug.** Das Claude-Code-Plugin registriert einen `Stop`-Hook (`.claude-plugin/hooks.json`), der nach jedem Zug `scripts/capture_brief_hook.py` ausführt. Er bleibt auf deinem Rechner: Endet ein Zug mit einem fertigen last30days-Brief, speichert er eine Kopie in `LAST30DAYS_MEMORY_DIR`; bei anderen Zügen schreibt er nichts. Mit `LAST30DAYS_AUTO_CAPTURE=off` schaltest du ihn ab. Andere Hosts bekommen den Hook nur über `setup --install-hooks`.

**Strukturierte Ausgabe für Agenten und Workflows.** Bitte `/last30days` um maschinenlesbares JSON, dann bekommst du das stabile, versionierte Agentenprofil. Für den direkten Einsatz der Engine in Skripten oder in der Entwicklung führst du `python3 skills/last30days/scripts/last30days.py "AI coding agents" --emit=json` aus; `--json-profile=raw` brauchst du nur, wenn du den unversionierten internen `Report`-Dump willst. Siehe die [Feldreferenz des JSON-Exports samt Versionierungsrichtlinie](../docs/reference/json-export.md).

**Discovery ohne festes Thema.** Frag `/last30days what's trending in AI agents?`, um ein sortiertes Discovery-Briefing zu bekommen, statt ein Thema zu recherchieren, das du ohnehin kennst. Auf einem Agenten-Host läuft dafür das dreistufige, vom Host bewertete Protokoll (das Modell benennt Themen, filtert Müll heraus, bewertet ihre Relevanz und schreibt die inhaltlichen Ansätze). Für den direkten Einsatz der Engine in Skripten oder per Cron führst du `python3 skills/last30days/scripts/last30days.py --discover "AI agents"` aus (einmaliger Lauf: deterministische Themennamen, keine Ansätze); mit `--emit=json` bekommst du den versionierten Discovery-Vertrag. Discovery schließt ein positionsbasiertes Thema und `--drill` gegenseitig aus.

**Trendbeobachtung über mehrere Durchläufe.** Der Standardmodus erzeugt pro Durchlauf einen frischen Markdown-Snapshot. Um Erkenntnisse über die Zeit zu sammeln, hängst du `--store` an, damit sie in einer SQLite-Datenbank landen, und nutzt dann [`scripts/watchlist.py`](../skills/last30days/scripts/watchlist.py) für geplante Durchläufe (auf Wunsch mit Zustellung per Slack oder Webhook bei neuen Funden) sowie [`scripts/briefing.py`](../skills/last30days/scripts/briefing.py) für tägliche oder wöchentliche Zusammenfassungen. Das vollständige Taktmuster steht in [CONFIGURATION.md](../CONFIGURATION.md#trend-monitoring-store--watchlist--briefings).

**Eine abonnierbare Recherche-Bibliothek.** Bitte `/last30days`, deinen Bibliotheks-Feed zu bauen, oder nutze für Skripting und Entwicklung direkt `python3 skills/last30days/scripts/last30days.py library feed`. Das verwandelt gespeicherte Briefings in eine `index.html`, ein lokales Atom-`feed.xml` und lesbare Briefing-Seiten. Hänge `--publish` nur an, wenn der HTML-Index und die Briefing-Seiten gehostet werden sollen; das Veröffentlichen ist eine bewusste Entscheidung und standardmäßig öffentlich. Damit der Atom-Feed wirklich abonnierbar wird, hoste das erzeugte Ausgabeverzeichnis bei einem statischen Anbieter wie GitHub Pages.

**Durchsuche alles, was du schon recherchiert hast.** Frag `/last30days search my library for MCP servers` oder `/last30days have I researched MCP servers before?`. Für den direkten Einsatz der Engine führst du `python3 skills/last30days/scripts/last30days.py library search "MCP servers"` aus. Die Suche läuft offline und deterministisch: Sie indexiert nach und nach dieselben gespeicherten Briefings, die auch der Bibliotheks-Feed nutzt, führt passende Treffer aus dem Store je Durchlauf zusammen und gruppiert die Ergebnisse nach Thema und Datum. Neue Durchläufe blenden außerdem einen kompakten Abschnitt **From your library** („aus deiner Bibliothek“) ein, wenn frühere Recherchen das aktuelle Thema überschneiden; mit `LAST30DAYS_LIBRARY_CONTEXT=off` schaltest du diesen passiven Kontext ab.

Wrapper-Skripte pro Kunde, eigene Kategorie-Subreddits und der experimentelle Beta-Kanal für Anpassungen in Arbeit sind ebenfalls in [CONFIGURATION.md](../CONFIGURATION.md) dokumentiert.

## Showcase: Recherche-Feeds aus der Community

Du hast mit last30days ein wiederkehrendes KI-Update, eine Marktbeobachtung oder eine herrlich spezielle Obsession veröffentlicht? Teil die URL deiner öffentlichen Bibliothek – oder die Atom-URL, sobald `feed.xml` bei einem statischen Anbieter liegt – im [Showcase-Thread der Community](https://github.com/mvanhorn/last30days-skill/issues/532). Community-Feeds werden hier verlinkt, sobald ihre Besitzer sie einreichen; bis dahin ist der Thread die Sammelstelle.

## So funktioniert es

1. **Du tippst ein Thema ein.** Person, Unternehmen, Produkt, Technologie, „X vs Y“. Alles ist möglich.
2. **Der Agent klärt, wer zählt.** Er findet X-Handles (auch die von Gründerinnen und Gründern), GitHub-Repos, Subreddits, TikTok-Hashtags und YouTube-Kanäle. Bei „Kanye West“ weiß er, dass r/hiphopheads, @kanyewest und „bully review“ auf YouTube dazugehören. Bei „OpenClaw“ löst er openclaw/openclaw auf GitHub auf und holt die aktuellen Sternzahlen.
3. **Alle Quellen werden parallel durchsucht.** Erweiterung über mehrere Suchanfragen. Ergebnisse gewichtet nach Engagement, Relevanz und Aktualität.
4. **Die Tiefe, die sonst niemand hat.** Vollständige YouTube-Transkripte aus Reaktionsvideos. Die besten Reddit-Kommentare samt Upvote-Zahlen. TikTok-Captions. Polymarket-Quoten. Nicht nur Titel und Links.
5. **Dieselbe Geschichte, zusammengeführt.** Das Wireless Festival auf Reddit angekündigt, auf X diskutiert, Ticketpreise auf TikTok – das ergibt einen Cluster, nicht drei getrennte Einträge.
6. **Zu einem Briefing verdichtet.** Auf konkreten Daten fußend. Nach Quelle belegt. Sortiert nach dem, womit Menschen wirklich interagieren. Nicht „hier ist, was ich gefunden habe“, sondern „hier ist, was zählt“.
7. **Danach wird es dein Experte.** Nach einem einzigen Durchlauf weiß deine Claude-Sitzung alles, was die Community weiß. Stell Rückfragen. Lass sie Prompts schreiben, E-Mails entwerfen, Reisen planen, Systeme entwerfen – immer verankert in dem, was gerade wirklich stimmt.

## Was die Leute sagen

> „Ich habe eine Claude-Code-Skill gefunden, die zu jedem Thema die letzten 30 Tage auf Reddit, X, YouTube und HN recherchiert. Und dann schreibt sie dir die Prompts. Vor jedem Text, den ich schreibe, habe ich das bisher von Hand auf Reddit und X gemacht. Tab für Tab. Thread für Thread. Genau das ist der Teil, der 90 Minuten frisst. Der fällt jetzt weg.“ – @itsjasonai

> „Diese eine Skill hat meinen kompletten Recherche-Workflow ersetzt. Du gibst ihr ein Thema, sie holt sich von Reddit, X und dem Web, worüber die Leute wirklich reden. Keine alten Blogbeiträge. Echte Gespräche aus den letzten 30 Tagen.“ – @itswilsoncharles

> „5 der 10 Trending-Repos heute auf GitHub sind Claude-Tools. Nummer 1: mvanhorn/last30days-skill“ – @yieldhunter95

## Open Source

MIT-Lizenz. Kein Tracking. Keine Analytics. Deine Recherche bleibt auf deinem Rechner (siehe Datenschutzhinweise unten).

Die Testbefehle stehen in [CONTRIBUTING.md](../CONTRIBUTING.md#tests).

Gebaut mit Python 3.12+, yt-dlp, Node.js (mitgelieferter Bird-Client für die X-Suche) und der ScrapeCreators-API. Architektur der v3-Engine von [@j-sperling](https://github.com/j-sperling).

Wie du einen PR aufmachst, steht in [CONTRIBUTING.md](../CONTRIBUTING.md), die vollständige Liste der Community-Beitragenden in [CONTRIBUTORS.md](../CONTRIBUTORS.md) und die Versionshistorie in [CHANGELOG.md](../CHANGELOG.md).

## Datenschutzhinweise

Standardmäßig läuft das Tool vollständig auf deinem Rechner — keine Daten verlassen dein Gerät, außer an die von dir genutzten Such-APIs (Reddit, ScrapeCreators usw.).

**treg.** Mit einem treg-Schlüssel erhält treg (`treg.to`) deine Suchanfragen und bei Personenläufen Namen, Arbeitgeber und LinkedIn-Handles. Aufrufe werden vom Guthaben deines treg-Teams abgerechnet. `TREG_DISCLOSURE=declined` in `~/.config/last30days/.env` lässt LinkedIn und Amazon nur auf ausdrücklichen Wunsch laufen, und `EXCLUDE_SOURCES=linkedin,amazon` schaltet beide ab.

**Reranking.** Im standardmäßigen `auto`-Modus nutzt die Engine verfügbare Zugangsdaten, um einen Reasoning-Provider auszuwählen. Das umfasst aus der Shell geerbte Schlüssel (`OPENAI_API_KEY`, `XAI_API_KEY`, `OPENROUTER_API_KEY`, `GOOGLE_API_KEY`, `GEMINI_API_KEY` oder `GOOGLE_GENAI_API_KEY`), einschließlich solcher, die für ein anderes Tool gesetzt wurden. Wird ein Provider ausgewählt, sendet die Engine dein Recherchethema und vorausgewählte Inhaltsausschnitte zur Relevanzbewertung an ihn. Ist kein Reasoning-Provider verfügbar, bleibt das Scoring lokal. Siehe [Priorität der Reasoning-Provider](../CONFIGURATION.md#reasoning-provider-priority) für die Auswahlreihenfolge und wie du das Reranking lokal hältst.

**Lokaler Speicher.** Mit `LAST30DAYS_STORE=1` werden Ergebnisse in einer lokalen SQLite-Datenbank namens `research.db` im verwendeten Speicherverzeichnis gespeichert (`--save-dir` hat Vorrang vor `LAST30DAYS_MEMORY_DIR`). Wenn kein Speicherverzeichnis verwendet wird, liegt die Datenbank unter `~/.local/share/last30days/research.db`. Das Aktivieren des Speichers lädt die Datenbank nicht zu einem Remote-Dienst hoch. Einzelheiten zur Aufbewahrung und zum Löschen findest du in [CONFIGURATION.md](../CONFIGURATION.md#--store-flag), einschließlich des vorherigen Beendens aller Prozesse, die die Datenbank verwenden.

**GitHub-Star-Prüfung.** Qualifizierende interaktive Läufe zählen ab dem ersten Lauf lokal in `~/.config/last30days/star-prompt.json`. Ab dem 5. Lauf über 2+ Tage führt die Engine, falls `gh` bei einem persönlichen `github.com`-Konto angemeldet ist, einmalig schreibgeschützt `GET /user/starred/mvanhorn/last30days-skill` aus (ohne Themen- oder Forschungsdaten zu senden), um Konten mit vorhandenem Star zu überspringen; sonst zeigt sie einmalig einen Link. `--star-repo` läuft nur nach ausdrücklicher Bestätigung. Mit `LAST30DAYS_NO_STAR_PROMPT=1`, `DO_NOT_TRACK=1` oder `--dismiss-star-prompt` deaktivierbar.

## Sternverlauf

Wenn dir `/last30days` Recherchezeit gespart hat, <a href="https://github.com/mvanhorn/last30days-skill/stargazers">vergib einen Star auf GitHub</a>, damit andere Entwickler es finden.

<a href="https://github.com/mvanhorn/last30days-skill/stargazers">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-light.svg" />
    <img alt="Star History Chart" src="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-light.svg" />
  </picture>
</a>

---

[@slashlast30days](https://x.com/slashlast30days) · Built by [@mvanhorn](https://x.com/mvanhorn) · [github.com/mvanhorn/last30days-skill](https://github.com/mvanhorn/last30days-skill)
