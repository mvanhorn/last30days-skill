# /last30days

[English](../README.md) | Français | [Deutsch](README.de.md) | [Español](README.es.md) | [Português (Brasil)](README.pt-BR.md) | [日本語](README.ja.md) | [简体中文](README.zh-CN.md) | [繁體中文](README.zh-TW.md) | [العربية](README.ar.md) | [فارسی](README.fa.md) | [Türkçe](README.tr.md) | [Tiếng Việt](README.vi.md) | [Русский](README.ru.md) | [Українська](README.uk.md) | [Bahasa Indonesia](README.id.md) | [한국어](README.ko.md)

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

**Le moteur de recherche sociale agentique n° 1 — classé par upvotes, likes, vues et argent réel, pas par des rédacteurs.**

Ce README décrit le pipeline v5 actuel. La spécification d'exécution de la skill se trouve dans [skills/last30days/SKILL.md](../skills/last30days/SKILL.md), qui fait référence pour le comportement des commandes et de la configuration.

**Claude Code (recommandé — mises à jour automatiques via la marketplace) :**
```
/plugin marketplace add mvanhorn/last30days-skill
/plugin install last30days
```

**Codex, Cursor, Copilot, Gemini CLI, ou l'un des 50+ hôtes [Agent Skills](https://agentskills.io) :**
```
npx skills add mvanhorn/last30days-skill -g
```
(`-g` installe la skill globalement pour votre utilisateur, donc disponible dans tous vos projets. Omettez ce flag pour une installation limitée au projet.)

D'autres options d'installation (claude.ai web, OpenClaw, manuelle) dans la section [Installation](#installation) ci-dessous.

Zéro configuration. Reddit, HN, Polymarket et GitHub fonctionnent immédiatement, tout comme les dépôts de brevets et les pages carrières quand votre sujet est une entreprise. Lancez la skill une fois : l'assistant de configuration débloque X, YouTube, TikTok, arXiv, Techmeme et d'autres sources en 30 secondes.

---

Les upvotes de Reddit. Les likes de X. Les transcriptions YouTube. L'engagement TikTok. Les cotes Polymarket, adossées à de l'argent réel et à des informations d'initiés. Ce sont des millions de personnes qui votent chaque jour avec leur attention et leur portefeuille. /last30days interroge tout cela en parallèle, classe les résultats selon ce avec quoi les gens interagissent vraiment, et un agent IA joue le rôle de juge pour en tirer un seul brief.

Google agrège des rédactions. /last30days interroge les gens.

Cette recherche est introuvable ailleurs, parce qu'aucune IA n'a accès à l'ensemble. Google ne touche ni aux commentaires Reddit ni aux posts X. ChatGPT a un accord avec Reddit mais ne sait chercher ni sur X ni sur TikTok. Gemini a YouTube mais pas Reddit. Claude n'a nativement accès à aucun des trois. Chaque plateforme est un jardin clos, avec son API, ses tokens et son authentification. Mais vous pouvez apporter vos propres clés et vos sessions de navigateur : d'un coup, un agent IA peut toutes les interroger en même temps, les comparer entre elles et vous dire ce qui compte vraiment.

C'est ça, le déclic. Pas un meilleur moteur de recherche. Une douzaine de plateformes cloisonnées, reliées par un agent.

```
/last30days Peter Steinberger
```

Vous avez une réunion demain. Vous cherchez la personne sur Google. Vous tombez sur son LinkedIn de 2023. /last30days vous donne ce qu'elle fait vraiment ce mois-ci : elle a rejoint OpenAI pour travailler sur Codex, elle conteste l'interdiction des agents tiers décrétée par Anthropic, elle a livré 23 PR avec un taux de merge de 85 %, elle construit « LobsterOS » pour piloter des agents entre appareils, et un fil r/ClaudeCode a atteint 569 upvotes en débattant de savoir si elle est un héros ou « insupportable ». Le tout dispersé entre des posts X, des fils Reddit, des transcriptions YouTube et des commits GitHub. Rien de tout ça n'était sur Google.

## Pourquoi ce projet existe

Je l'ai construit pour suivre le rythme de l'IA. Tout change chaque jour, et les passionnés de Reddit et de X sont toujours au courant les premiers. J'avais besoin de meilleurs prompts, et les données d'entraînement avaient toujours plusieurs mois de retard sur ce que la communauté avait déjà compris.

Mais c'est devenu quelque chose de plus large. Aujourd'hui je le lance avant un rendez-vous commercial, pour connaître la vérité des 30 derniers jours sur une entreprise. Avant une réunion, pour lire les tweets récents et les transcriptions de podcasts de mon interlocuteur. Avant un séjour à Disney World, pour savoir quelles attractions sont fermées et ce que la communauté pense de Genie+. Avant de construire quoi que ce soit, pour savoir sur quels problèmes les gens butent réellement.

Si vous rencontrez un PDG, avez-vous lu tous ses tweets et toutes ses transcriptions YouTube des 30 derniers jours ? Moi, oui.

## Les sources, classées par les gens

| Source | Ce que les gens vous disent |
|--------|--------------------------|
| **Reddit** | L'avis brut. Les meilleurs commentaires avec leur vrai nombre d'upvotes, gratuit, sans clé API. Les vraies opinions que Google enterre. Avec votre accord, il peut aussi chercher avec votre propre compte Reddit connecté, pour plus de fils et des scores en direct. |
| **X / Twitter** | La réaction à chaud, le fil d'expert, la première réaction à l'actualité. Premiers informés, premiers à débattre. |
| **YouTube** | L'analyse approfondie de 45 minutes. Des transcriptions complètes, fouillées pour en extraire les 5 phrases citables qui comptent. |
| **TikTok** | Le créateur qui touche 3,6 millions de personnes avec un angle que vous ne trouverez jamais sur Google. |
| **Instagram Reels** | Le regard des influenceurs, avec la transcription de ce qui est dit. Le signal de la culture visuelle. |
| **Hacker News** | Le consensus des développeurs. 825 points, 899 commentaires. Là où les gens techniques débattent vraiment. |
| **Polymarket** | Pas des opinions. Des cotes. Adossées à de l'argent réel. 96 % de probabilité sur des ventes d'album. 4 % sur une acquisition. Le rapport place les cotes d'un marché sur une ligne sous l'histoire concernée, avec l'ampleur de leur variation. |
| **GitHub** | Pour les personnes : rythme des PR, meilleurs dépôts par étoiles, notes de version. Pour les sujets : issues et discussions. |
| **Digg** | Des groupes d'articles issus de tous les sujets de Digg (IA, tech, monde et économie, sport, science, jeux vidéo, divertissement), classés par Digg Score, avec des citations attribuables de X intégrées (sans authentification X). Activé automatiquement quand `digg-pp-cli` est présent dans le PATH. Une version plus ancienne de `digg-pp-cli` fonctionne toujours, sur l'IA et la tech uniquement et sans scores. |
| **arXiv** | Les articles scientifiques derrière le battage médiatique. La recherche publiée dans la fenêtre, gratuit, sans clé API. Activé automatiquement quand `arxiv-pp-cli` est présent dans le PATH (la configuration initiale l'installe). |
| **Techmeme** | La couche éditoriale de l'actu tech, restreinte à votre fenêtre de 30 jours. Gratuit, sans clé API. Activé automatiquement quand `techmeme-pp-cli` est présent dans le PATH (la configuration initiale l'installe). |
| **Yahoo Finance** | Le verdict du marché sur une entreprise. La variation du cours de l'action sur vos 30 jours, à côté du S&P 500 pour les sociétés cotées aux États-Unis. Gratuit, sans clé API. S'affiche quand votre sujet est une société cotée ou la personne qui la dirige et que `yahoo-finance-pp-cli` est présent dans le PATH (la configuration initiale l'installe). |
| **LinkedIn** | Le signal professionnel. Posts et articles, les articles étant pondérés comme signal fort. Actif par défaut avec une clé treg. |
| **Meta Ads** | Ce qu'une marque paie pour dire. Les créations publicitaires Meta lancées ce mois-ci, avec le texte, les codes promo et les transcriptions. |
| **StockTwits** | Le sentiment des traders. S'active automatiquement quand votre sujet est un ticker ou une crypto. |
| **Threads** | La couche texte de l'après-Twitter. Les conversations des créateurs et des marques. |
| **Pinterest** | La découverte visuelle. Épingles, enregistrements et commentaires sur des produits et des idées. |
| **Xiaohongshu (RED)** | Les signaux chinois sur le lifestyle, les produits et les créateurs. À demander explicitement avec `--search xhs` quand un plugin de navigateur x-mcp connecté ou un service `xiaohongshu-mcp` tourne en local. |
| **Juejin** | Articles de développeurs chinois sur ce qui vient de sortir, classés par likes, commentaires, sauvegardes et vues. Activation avec `--search juejin` ou `INCLUDE_SOURCES=juejin`. Gratuit, sans clé d'API. |
| **V2EX** | Le forum chinois des développeurs : fils et réponses des sujets phares. Activation avec `--search v2ex` ou `INCLUDE_SOURCES=v2ex`. Gratuit, sans clé d'API. |
| **Bilibili** | Vidéos. Activation facultative sans clé API · `--search bilibili` / `INCLUDE_SOURCES=bilibili` |
| **Douyin** | Vidéos courtes via DuckDuckGo et Startpage. Activation facultative sans clé API · `--search douyin` / `INCLUDE_SOURCES=douyin` |
| **Weibo** | Billets courts. Activation facultative sans clé API · `--search weibo` / `INCLUDE_SOURCES=weibo` |
| **Zhihu** | Questions, réponses et articles. Activation facultative sans clé API · `--search zhihu` / `INCLUDE_SOURCES=zhihu` |
| **Bluesky** | La couche sociale décentralisée. Les posts AT Protocol issus de la migration post-Twitter. |
| **Perplexity** | Une synthèse contrôlée avec l’Agent API, un repli Sonar via OpenRouter, les résultats bruts de la Search API et Deep Research explicite. |
| **DEV Community (dev.to)** | Articles de développeurs et meilleurs commentaires via l'API publique, sans clé. Activation avec `--devto-tags`, `--search devto` ou `INCLUDE_SOURCES=devto`. |
| **Truth Social** | Recherche de publications avec `TRUTHSOCIAL_TOKEN` ; disponible après authentification. |
| **Telegram** | Publications de canaux publics nommés. Sur activation ; nécessite `SCRAPECREATORS_API_KEY` et une liste de canaux. Pas de découverte par mots-clés. |
| **Trustpilot** | TrustScore de l'entreprise, nombre d'avis et résumé des retours clients par IA. Sur activation ; nécessite `trustpilot-pp-cli` dans le PATH et une session utilisable. |
| **Amazon** | Notes, prix et avis clients sur les produits. Avec une clé treg, amazon.com est interrogé pour les questions sur des produits ou des achats ; les autres boutiques nécessitent une CLI `brightdata` authentifiée et utilisent vos crédits Bright Data. |
| **DripStack** | Newsletters financières et analyses via une API publique, sans clé. Activation avec `--search dripstack` ou `INCLUDE_SOURCES=dripstack`. |
| **Offres d'emploi / carrières** | Ce que recrute une entreprise, lu sur sa propre page carrières (Workday, Apple, Amazon, Google, Microsoft, Netflix, Oracle et d'autres). Un run sur une entreprise la lit automatiquement, et les postes qui laissent entrevoir quelque chose de non annoncé deviennent des Jobs Page Secret Signals. Aussi sélectionnée avec `--hiring-signals`, `--search jobs` ou le plan de recherche. |
| **Brevets** | Les nouveaux dépôts de brevets américains d'une entreprise, comme indice de ce qu'elle construit avant de le lancer. Gratuit, sans clé d'API. Apparaît quand votre sujet est une entreprise. Un dépôt ne devient un Patent Secret Signal que s'il sort de l'ordinaire pour l'entreprise ou décrit quelque chose qu'elle n'a ni lancé ni annoncé. |
| **Corpus local** | Vos fichiers Markdown et texte locaux, ainsi que les PDF si `pdftotext` est dans le PATH. Activation avec `--corpus` ou `LAST30DAYS_CORPUS_DIRS`. |
| **Web** | La couverture éditoriale, les comparatifs de blogs. Un signal parmi d'autres, pas le seul. |

Demandez à `/last30days` d'inclure les sources dont vous avez besoin. Leur disponibilité dépend des identifiants, des outils installés, du sujet et des activations explicites. Consultez les [prérequis des sources](../CONFIGURATION.md#source-requirements) pour les configurer.

Un fil Reddit à 1 500 upvotes est un signal plus fort qu'un billet de blog que personne n'a lu. Un TikTok à 3,6 millions de vues en dit plus sur ce qui compte culturellement qu'un communiqué de presse. Des cotes Polymarket adossées à 66 000 $ de volume sont plus difficiles à contester que l'intuition d'un éditorialiste.

La synthèse classe selon ce avec quoi de vraies personnes ont vraiment interagi. La pertinence sociale, pas la pertinence SEO.

## Ce que les gens en font vraiment

**Avant une réunion.** `/last30days Peter Steinberger` — a rejoint l'équipe Codex d'OpenAI, conteste l'interdiction des agents tiers décrétée par Anthropic, 23 PR mergées avec un taux de merge de 85 % sur GitHub, construit LobsterOS pour piloter des agents entre appareils. r/ClaudeCode : « Depuis la sortie d'OpenClaw, tout le monde savait que si vous passiez par autre chose que l'API, vous finiriez par être banni » (227 upvotes). Ça, ce n'est pas sur LinkedIn.

**Pour voir ce qu'une entreprise construit avant de le lancer.** `/last30days Apple` — le Jobs Page Secret Signal a repéré un poste de directeur testant si des requêtes déclenchent des transactions passant par des API partenaires et des systèmes financiers, ce qui ressemble à du contrôle qualité pour un assistant qui finalise des achats. Le Patent Secret Signal a repéré une demande de brevet pour changer l'état d'un appareil en le touchant sur une photo enregistrée de votre pièce. Polymarket donnait Apple à 91 % pour être la plus grande entreprise du monde en fin d'année. `/last30days Alphabet` a trouvé un poste de chef de produit pour "YouTube Ads Agentic Buyflows", et sa ligne boursière affichait -17,6 % sur 30 jours alors que le S&P 500 reculait de 3,6 %, avec la pire séance le Oct 29 (-12,6 %). Pour un rapport limité au recrutement, ajoutez `--hiring-signals`.

**Pour repérer un sujet avant son pic.** Demandez `/last30days what's exploding in AI agents?` et la skill bascule en mode découverte : le moteur balaie les listings de catégories Reddit, la une et les meilleures histoires de Hacker News, les articles de Digg, et X si vous êtes authentifié ; votre agent évalue les candidats (noms, filtrage du bruit, intérêt réel) et rédige des angles pour un podcast ou un article X ; vous obtenez ensuite 5 à 10 sujets classés par vélocité. Chaque résultat comprend des chiffres multi-sources, une étiquette de momentum et une commande `/last30days "<topic>"` prête à lancer.

**Quand quelque chose sort.** `/last30days Kanye West` — le Royaume-Uni a bloqué son visa, le Wireless Festival est annulé, les sponsors ont fui. Mais BULLY est entré n° 2 au Billboard. Fantano est revenu de son « Yay sabbatical » pour le chroniquer (653 000 vues). SoFi Homecoming a fait monter Lauryn Hill et Travis Scott sur scène pour 44 titres. Polymarket : « Kanye tweetera-t-il de nouveau ? » 86 % de oui. 23 fils Reddit, 17 vidéos YouTube, 86 000 upvotes.

**Pour comparer des outils.** `/last30days OpenClaw vs Hermes vs Paperclip` — « Ce ne sont pas des concurrents, ce sont des couches. » OpenClaw est la couche d'exécution (351 000 étoiles GitHub, en production), Hermes est le cerveau qui s'améliore tout seul (31 000 étoiles), Paperclip est l'organigramme (49 000 étoiles). Nombres d'étoiles récupérés en direct via l'API GitHub, pas repris de billets de blog périmés. Tableau comparatif avec architecture, mémoire, sécurité et cas d'usage idéal. Selon @IMJustinBrooke : « OpenClaw = Salamèche, Hermes = Dracaufeu. »

**Pour comprendre le monde.** `/last30days Iran vs USA` — 38e jour de guerre. Ultimatum de Trump, fixé à mardi, pour que l'Iran rouvre le détroit d'Ormuz. Deux avions de combat américains abattus. Le pétrole à 126 $ le baril. L'AIE parle de « la plus grande perturbation d'approvisionnement de l'histoire du marché pétrolier mondial ». Polymarket : cessez-le-feu avant le 31 décembre à 74 %. 27 posts X, 10 vidéos YouTube, 20 marchés de prédiction.

**Avant un voyage.** `/last30days Universal Epic Universe` — l'extension est déjà en construction. Permis « Project 680 » déposé. Spectacle de feux d'artifice confirmé par les travaux mais toujours pas annoncé. Temps d'attente : Mine-Cart Madness à 148 minutes en moyenne. Toujours pas de pass annuel, et les habitants s'agacent. Stardust Racers fermé pour rénovation jusqu'au 5 avril.

**Pour apprendre vite.** `/last30days Nano Banana Pro prompting` — les prompts structurés en JSON remplacent l'empilement de tags. Le format imbriqué de @pictsbyai évite le « concept bleeding ». Mieux vaut éditer que régénérer. Et ensuite, la skill vous écrit un prompt de production en appliquant exactement ce que la communauté a validé.

## Nouveautés

La v5 sert deux usages : vérifier un produit avant de l'acheter, et se renseigner sur une personne et son entreprise avant un rendez-vous. Les nouvelles preuves viennent des avis Amazon et de LinkedIn, lus via treg :

- Avant d'acheter : posez une question sur un produit et le rapport ajoute les notes, les prix et les avis écrits d'Amazon (amazon.com) à ce que disent Reddit, YouTube et TikTok.
- Avant un rendez-vous : une recherche sur une personne (`--employer`, `--linkedin` ou `--email`) lit son profil LinkedIn, son parcours et ses posts récents, à côté de ce que fait son entreprise.
- Une seule connexion : la configuration initiale propose `treg login --github --source last30days` (connexion avec GitHub) juste après l'étape ScrapeCreators. Avec cette clé, LinkedIn est actif par défaut, et Amazon ne tourne que pour les questions sur des produits ou des achats.
- Coût : les appels sont facturés sur le solde de votre équipe treg. Aux prix du catalogue, environ 0,001-0,004 $ par recherche de personne LinkedIn, 0,002-0,004 $ par recherche de posts LinkedIn, 0,0135 $ par recherche de produit Amazon et 0,00015 $ par lecture d'avis. 10 $ couvrent environ 2 500 recherches de personnes, ou 650-700 recherches Amazon par défaut (une recherche plus trois lectures d'avis).
- Vous avez déjà une clé treg : votre premier lancement de la v5 pose la question une fois. La réponse est enregistrée dans `TREG_DISCLOSURE` (`accepted` ou `declined`) dans `~/.config/last30days/.env` ; modifiez cette ligne pour changer d'avis. Refuser conserve le comportement de la v4.
- Avant la mise à jour : `EXCLUDE_SOURCES=linkedin` arrête désormais toute lecture LinkedIn sur une personne, y compris les recherches Deepline.
- Avant la mise à jour (scripts lancés depuis un agent) : les recherches locales ordinaires lancées sans `--plan` dans une session d'agent se terminent désormais avec le code 2 au lieu de planifier en interne ; définissez `LAST30DAYS_ALLOW_ENGINE_PLAN=1` dans l'environnement du processus pour les scripts headless ou cron (`--auto-resolve`, les comparaisons, la recherche hébergée, la watchlist et MCP sont exemptés).

La v4 lit ce que fait une entreprise avant qu'elle ne l'annonce, et rend chaque rapport plus facile à citer :

- Patent Secret Signals : un run sur une entreprise lit les dépôts de brevets américains du mois, sans clé, et ne signale que ceux qui sortent de l'ordinaire ou décrivent quelque chose de non annoncé.
- Jobs Page Secret Signals : il lit la page carrières de l'entreprise et signale les postes qui trahissent ce qui arrive, y compris de nouvelles équipes dont personne n'a encore parlé.
- Lignes de citation : les meilleurs commentaires Reddit, X, YouTube, TikTok et Instagram figurent sur leur propre ligne sous l'histoire qu'ils appuient, traduits si besoin, et une phrase dite dans une vidéo peut aussi être citée.
- Ligne de cotes Polymarket : une ligne sous l'histoire concernée, avec l'ampleur de la variation des cotes.
- Ligne Yahoo Finance : le cours d'une entreprise cotée sur les 30 derniers jours face au S&P 500, plus sa plus forte variation sur une seule séance.
- Il sait de qui vous parlez : "Apple" renvoie de lui-même à l'entreprise, à son site et à son ticker.
- Reddit en votre nom : avec votre accord, Reddit est interrogé avec votre propre compte connecté.
- Digg couvre désormais tous les sujets, pas seulement l'IA et la tech.

Consultez la [dernière version](https://github.com/mvanhorn/last30days-skill/releases/latest) pour connaître la version publiée actuelle et [CHANGELOG.md](../CHANGELOG.md) pour les changements de chaque version. Les changements de la branche par défaut qui ne sont pas encore publiés figurent dans [changelog.d/](../changelog.d/).

Ce README décrit le code source actuel ; votre version installée peut être différente.

## Installation

| Environnement | Installation | Mises à jour |
|---------|---------|---------|
| **Claude Code** (recommandé) | `/plugin marketplace add mvanhorn/last30days-skill` | Automatiques via la marketplace, ou `claude plugin update last30days@last30days-skill` |
| **Grok** (xAI Build CLI) | `grok plugin marketplace add mvanhorn/last30days-skill` puis `grok plugin install last30days` | `grok plugin update last30days` |
| **Grok Bot** | [Ajoutez-le depuis la marketplace Grok Bot](https://x.ai/bot/marketplace/bots/last30days) | Géré par la marketplace |
| **Codex, Cursor, Copilot, Gemini CLI, ou l'un des 50+ hôtes [Agent Skills](https://agentskills.io)** | `npx skills add mvanhorn/last30days-skill -g` | `npx skills update last30days -g` |
| **claude.ai** (web) | [Téléchargez `last30days.skill`](https://github.com/mvanhorn/last30days-skill/releases/latest/download/last30days.skill) et envoyez-le via claude.ai > Customize > Skills > + > Create skill > Upload a skill | Retélécharger et renvoyer |
| **Claude Desktop** | [Téléchargez le `.mcpb` de votre plateforme](https://github.com/mvanhorn/last30days-skill/releases/latest) et glissez-le dans Settings > Extensions | Retélécharger et glisser le nouveau bundle |
| **OpenClaw** | `clawhub install last30days-official` | `clawhub update last30days-official` |

L'équipe du projet n'a encore validé aucune méthode d'installation dans [**ChatGPT Work**](../CONFIGURATION.md#chatgpt-work). Un utilisateur a signalé une erreur HTTP 422 (`skill did not pass the safety scan`) lors de l'envoi d'une copie modifiée de la version v3.31.0. La cause reste inconnue. Choisissez une plateforme dans le tableau ci-dessus.

### Claude Code (recommandé)

```
/plugin marketplace add mvanhorn/last30days-skill
```

Recommandé parce que la marketplace Claude Code gère les mises à jour pour vous : le cache du plugin est versionné et se rafraîchit automatiquement à chaque nouvelle version publiée. Lancez `claude plugin update last30days@last30days-skill` pour forcer une vérification.

Si vous préférez passer par le chemin d'installation Agent Skills sur Claude Code, c'est également pris en charge :

```
npx skills add mvanhorn/last30days-skill -g -a claude-code
```

### Lien d'essai rapide

[Essayer la compétence Last30Days Research dans Telegram ou WhatsApp](https://app.clawmama.run/skills/2ne05f/hermes?utm_source=github&utm_medium=issue&utm_campaign=skill_outreach_mvanhorn_last30days_skill)

Le plugin natif et l'installation `npx skills` peuvent coexister. Attention : Claude Code ne déduplique pas entre méthodes d'installation. Si le plugin de la marketplace et la copie `npx skills` sont actifs tous les deux, `/last30days` apparaîtra en double. Utilisez une seule méthode d'installation par machine.

### Grok (xAI Build CLI)

[Grok Build](https://docs.x.ai/build/features/skills-plugins-marketplaces) (`grok`) installe last30days comme plugin natif. L'installation directe suit le dépôt :

```bash
grok plugin install mvanhorn/last30days-skill
```

Ou ajoutez ce dépôt comme source de marketplace, puis installez par nom de plugin :

```bash
grok plugin marketplace add mvanhorn/last30days-skill
grok plugin install last30days
```

Ajoutez `--trust` pour sauter la confirmation d'installation. Mettez à jour avec `grok plugin update last30days`. Grok lit aussi les manifestes Claude Code par compatibilité ; la paire native `.grok-plugin/` reste la voie principale, et c'est elle que pointe une entrée officielle dans la [marketplace xAI](https://github.com/xai-org/plugin-marketplace). `npx skills add` reste une solution de repli valable, tous hôtes confondus. Sur [Grok Bot](https://x.ai/bot/marketplace/bots/last30days), où last30days s'installe depuis la marketplace, X fonctionne sans configuration grâce aux outils X intégrés du bot, puis au connecteur X du bot, avec l'API X officielle (`X_BEARER_TOKEN`) en secours.

### Codex, Cursor, Copilot, Gemini CLI et autres hôtes Agent Skills

Installez via la CLI ouverte [Agent Skills](https://agentskills.io) — elle prend en charge 50+ hôtes, dont `codex`, `cursor`, `github-copilot`, `gemini-cli`, `claude-code`, `windsurf`, `cline`, `continue`, `roo`, `aider-desk`, `opencode`, `goose` et d'autres (liste complète sur le [dépôt vercel-labs/skills](https://github.com/vercel-labs/skills)).

```bash
npx skills add mvanhorn/last30days-skill -g
```

Le flag `-g` (global) installe dans votre répertoire utilisateur, ce qui rend la skill disponible dans tous vos projets. Sans `-g`, `npx skills` installe localement dans `./.skills/` (versionné avec le dépôt). Pour un outil qui sert à explorer le monde entier, c'est bien l'installation globale que vous voulez.

Codex desktop et les autres hôtes qui travaillent au niveau du dossier fonctionnent aussi bien dans un dossier ordinaire que dans un dépôt Git. Pour inspecter ce qu'une exécution lirait et écrirait sans lancer de recherche, lancez le `scripts/last30days.py --preflight` fourni depuis le répertoire de la skill chargée ; dans un clone du dépôt source, la commande équivalente est `python3 skills/last30days/scripts/last30days.py --preflight`. Elle affiche l'origine de la configuration, le plan de lecture des cookies de navigateur, les fichiers qui seront écrits, les commandes optionnelles et la configuration projet ignorée — sans lire de cookies, sans écrire de fichier et sans lancer de recherche. La configuration du premier lancement n'en a pas besoin.

Par défaut, l'installation cible l'hôte que `npx skills` détecte. Pour en viser un en particulier (ou plusieurs) :

```bash
npx skills add mvanhorn/last30days-skill -g -a codex
npx skills add mvanhorn/last30days-skill -g -a cursor
npx skills add mvanhorn/last30days-skill -g -a gemini-cli
npx skills add mvanhorn/last30days-skill -g -a codex -a cursor
```

Pour mettre à jour plus tard :

```bash
npx skills update last30days -g
```

Ou mettez à jour tout ce que vous avez installé globalement via `npx skills` :

```bash
npx skills update -g
```

Listez et désinstallez avec `npx skills list -g` et `npx skills remove last30days -g`.

### DeepSeek Harness

[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) (DSH) charge les skills depuis `~/.agents/skills` (ou `$DSH_AGENTS_HOME/skills` si défini). C'est là que l'installation globale `npx skills add mvanhorn/last30days-skill -g` place last30days, donc DSH le trouve sans configuration supplémentaire. Redémarrez DSH après l'installation.

### claude.ai (web)

1. [Téléchargez `last30days.skill`](https://github.com/mvanhorn/last30days-skill/releases/latest/download/last30days.skill) depuis la dernière version publiée
2. Allez sur [claude.ai > Customize > Skills](https://claude.ai/customize/skills)
3. Cliquez sur le bouton `+` du panneau Skills, puis sur `Create skill` > `Upload a skill`, et déposez le fichier

Activez d'abord « Code execution and file creation » dans Capabilities — sans cela, les skills ne s'exécutent pas.

### Claude Desktop

Claude Desktop installe `/last30days` comme serveur MCP via un bundle `.mcpb` (un paquet Model Context Protocol en un clic).

1. Ouvrez la [dernière version publiée](https://github.com/mvanhorn/last30days-skill/releases/latest) et téléchargez le `.mcpb` correspondant à votre plateforme :
   - macOS Apple Silicon : `last30days-pp-mcp-darwin-arm64.mcpb`
   - macOS Intel : `last30days-pp-mcp-darwin-amd64.mcpb`
   - Linux x86_64 : `last30days-pp-mcp-linux-amd64.mcpb`
2. Ouvrez Claude Desktop, allez dans Settings > Extensions et glissez-y le fichier.
3. Quand l'application vous les demande, collez les clés API des sources que vous voulez activer. Tous les champs sont facultatifs : si vous les ignorez tous, le moteur se rabat sur le mode web uniquement. Les clés sont stockées dans le trousseau de votre système.
4. Redémarrez Claude Desktop. Demandez à Claude de « faire des recherches sur Peter Steinberger », ou sur n'importe quel sujet, et il appellera l'outil `research`.

**Prérequis côté hôte :** Python 3.12+ dans le PATH. Le bundle embarque le code du moteur mais utilise votre interpréteur Python local. Installez-le depuis [python.org](https://www.python.org/downloads/) sous Windows ; macOS et la plupart des distributions Linux fournissent déjà une version compatible.

**Les clés ne sont pas partagées avec la skill Claude Code.** Claude Desktop et Claude Code maintiennent délibérément des stockages d'identifiants distincts. Si vous avez déjà configuré `~/.config/last30days/.env` pour la skill Claude Code, il faudra ressaisir les mêmes clés ici, une fois.

La prise en charge de Windows est reportée le temps de régler les points d'entrée par plateforme dans le manifeste ; le suivi se fait dans une issue dédiée.

### OpenClaw

```bash
clawhub install last30days-official
```

Pour les workflows d'action sur X/Twitter en dehors des recherches `/last30days` —
publier des tweets ou des réponses, exporter des abonnés, gérer les médias,
surveiller des comptes, organiser des tirages au sort — utilisez
[TweetClaw](https://github.com/Xquik-dev/tweetclaw), le plugin OpenClaw
complémentaire. TweetClaw est maintenu par Xquik-dev et n'est mentionné que comme
option complémentaire : ce n'est ni une dépendance ni une recommandation de last30days.

### Installation manuelle (développeurs)

```bash
git clone https://github.com/mvanhorn/last30days-skill.git
ln -s "$(pwd)/last30days-skill/skills/last30days" ~/.claude/skills/last30days
```

Le lien symbolique garde l'installation synchronisée avec votre copie de travail au fil de vos modifications — inutile de recopier quoi que ce soit. Pour `claude.ai`, construisez le fichier `.skill` depuis les sources : `bash skills/last30days/scripts/build-skill.sh` produit `dist/last30days.skill`. Sous Windows, exécutez `py -3 -I scripts/build_skill.py` dans PowerShell.

Reddit (avec les commentaires), Hacker News, Polymarket et GitHub fonctionnent immédiatement, plus les dépôts de brevets et les pages carrières pour un sujet d'entreprise. Zéro configuration. Lancez `/last30days` une fois : l'assistant de configuration débloque d'autres sources en 30 secondes, dont les CLI gratuites arXiv et Techmeme.

## Apportez vos propres clés

Ces plateformes n'ont aucune relation entre elles. X ignore ce que pense Reddit. YouTube ne voit pas TikTok. Mais vous pouvez apporter vos propres clés API et vos tokens de navigateur, et vous avez soudain accès à toutes en même temps.

| Sources | Ce qu'il vous faut | Coût |
|---------|---------------|------|
| Reddit (avec les commentaires) + HN + Polymarket + GitHub + StockTwits + dépôts de brevets et pages carrières d'entreprises | Rien | Gratuit |
| arXiv + Techmeme + Yahoo Finance | Des CLI gratuites, installées automatiquement à la configuration initiale | Gratuit |
| X / Twitter | Définissez `X_BEARER_TOKEN` pour l'API X officielle (posts récents, environ la dernière semaine, sauf si votre projet développeur X dispose de l'accès aux archives complètes ; en secours sur Grok Bot après les outils X intégrés du bot, en opt-in ailleurs avec `LAST30DAYS_X_BACKEND=xapi`), ou connectez-vous à x.com dans n'importe quel navigateur, ou définissez `XQUIK_API_KEY` / `XAI_API_KEY` | Les crédits de l'API X proviennent de votre projet développeur X ; les cookies de navigateur sont gratuits ; les autres clés dépendent du fournisseur |
| YouTube | `brew install yt-dlp` | Gratuit |
| Bluesky | Un mot de passe d'application depuis bsky.app | Gratuit |
| TikTok + Instagram + Threads + Pinterest + LinkedIn + commentaires YouTube | Une clé ScrapeCreators | 10 000 appels gratuits, puis paiement à l'usage |
| Threads | Sans clé ScrapeCreators · [Chrome / Chromium + (Playwright / `uv`)](../CONFIGURATION.md#threads-official-api) · `INCLUDE_SOURCES=threads` | threads.com |
| LinkedIn (posts et personnes) + avis Amazon (amazon.com) | Une clé treg : la configuration initiale propose `treg login --github --source last30days` | Facturé à l'appel sur le solde de votre équipe treg : environ 0,001-0,004 $ par recherche LinkedIn, 0,0135 $ par recherche Amazon, 0,00015 $ par lecture d'avis |
| TikTok (et Instagram, couverture limitée) sans clé | `yt-dlp`, utilisé quand aucune clé ScrapeCreators n'est définie ; moins de résultats, sans commentaires | Gratuit |
| Lectures de vidéos TikTok avant `yt-dlp` (facultatif) | Utilisez [`DATAFORTOK_API_KEY`](../CONFIGURATION.md#datafortok-tiktok-reader) avec [DataForTok](https://datafortok.com) dans le mode de secours de TikTok sans clé. Il intervient si aucune clé ScrapeCreators n’est configurée ou si ce service épuise ses crédits sans renvoyer de publications exploitables. DataForTok tente de lire un nombre limité d’URL admissibles de vidéos publiques avant `yt-dlp`. Une source de découverte et `yt-dlp` restent nécessaires. | 2 crédits par lecture réussie. 200 crédits gratuits (100 lectures) après confirmation de l’adresse e-mail, sans carte bancaire. Des crédits peuvent être débités même si last30days atteint le délai limite. |
| Lectures de Reels/publications Instagram avant `yt-dlp` (facultatif) | Utilisez [`FETCHGRID_API_KEY`](../CONFIGURATION.md#fetchgrid-instagram-reader) avec [FetchGrid](https://api.fetchgrid.cc) dans le mode de repli Instagram sans clé. Il s'active lorsqu'aucune clé ScrapeCreators n'est configurée ou lorsque ScrapeCreators n'a plus de crédits et ne renvoie aucune publication exploitable. FetchGrid lit les shortcodes publics découverts avant `yt-dlp` lorsque Instagram bloque l'extraction locale. | 1 appel par lecture réussie (0,50 $/1 000 en PAYG, 0 $ en cas d'échec). 300 à 1 500 appels d'évaluation gratuits après vérification de l'e-mail, sans carte. |
| Xiaohongshu (RED) | Faites tourner un plugin de navigateur x-mcp connecté ou un service `xiaohongshu-mcp`, puis activez la source avec `--search xhs` pour une exécution ou `INCLUDE_SOURCES=xiaohongshu` dans `.env` ; last30days teste automatiquement `http://localhost:18060` puis `http://host.docker.internal:18060`, ou utilisez `XIAOHONGSHU_API_BASE` pour une URL personnalisée | Aucune clé API last30days ; dépend de votre service local de session de navigateur |
| DripStack (newsletters financières premium) | Sur activation : `--search dripstack` pour une exécution, ou `INCLUDE_SOURCES=dripstack` dans `.env` | Aucune clé ; API de recherche publique et gratuite |
| Perplexity Agent API / Search API / Deep Research | Une clé Perplexity, ou une clé OpenRouter en repli pour Sonar | Paiement à l'usage ; une clé directe active l’Agent API et Deep Research en arrière-plan |
| [Recherche web](../CONFIGURATION.md#web-search-backend-priority) | Facultatif : une clé API Brave, Exa, Serper ou Parallel. Pour activer Parallel MCP, utilisez `--web-backend=parallel-mcp` | Options gratuites sans clé ; tarifs variables selon l’API |

### Trousseau macOS (facultatif)

Sous macOS, vous pouvez stocker vos clés dans le trousseau système plutôt que dans un fichier `.env`. La skill les récupère automatiquement, comme source de plus faible priorité : en cas de conflit, les fichiers `.env` et les variables d'environnement du processus l'emportent toujours.

```bash
# Interactive setup — prompts for each known key, skip with empty input
skills/last30days/scripts/setup-keychain.sh

# Or store a single key by hand
security add-generic-password -a "$USER" -s last30days-XAI_API_KEY -w "xai-..."

# Inspect / clean up
skills/last30days/scripts/setup-keychain.sh --list
skills/last30days/scripts/setup-keychain.sh --delete XAI_API_KEY
```

Les entrées sont enregistrées sous le nom de service `last30days-<KEY>` pour l'utilisateur courant. Sur les plateformes non Darwin, le chargeur ne fait rien : aucun changement de comportement pour les utilisateurs Linux et Windows.

Vous avez déjà des clés sous d'autres noms de service dans le trousseau ? Définissez la correspondance non secrète `LAST30DAYS_KEYCHAIN_ALIASES` décrite dans [CONFIGURATION.md](../CONFIGURATION.md#reusing-existing-macos-keychain-items), plutôt que de recopier vos secrets.

Voir [CONFIGURATION.md](../CONFIGURATION.md) pour la matrice complète des clés par source, l'ordre de priorité des fournisseurs de raisonnement et celui des backends de recherche web.

## Configuration

Deux choses que vous voudrez sans doute savoir dès le premier jour :

**Où sont enregistrés les fichiers de recherche.** `LAST30DAYS_MEMORY_DIR` vaut par défaut `~/Documents/Last30Days/` (sous Windows : `C:\Users\<you>\Documents\Last30Days\`). Redéfinissez cette variable d'environnement dans votre shell pour pointer ailleurs, ou passez `--save-dir <path>` sur une exécution. Utilisez `--output <file>` quand vous voulez le résultat rendu à un chemin précis, dans le format choisi par `--emit`. Utilisez `--save-suffix=<name>` pour garder séparées plusieurs variantes d'un même sujet (par client, par exemple). Chaque exécution avec `--save-dir` produit `<slug>-raw[-suffix].md`. Vous pouvez lancer `python3 skills/last30days/scripts/last30days.py --preflight` pour vérifier les écritures prévues sans lancer de recherche.

**Capture des briefs après chaque tour.** Le plugin Claude Code enregistre un hook `Stop` (`.claude-plugin/hooks.json`) qui lance `scripts/capture_brief_hook.py` après chaque tour. Il reste sur votre machine : quand un tour se termine par un brief last30days complet, il en enregistre une copie dans `LAST30DAYS_MEMORY_DIR`, et il n'écrit rien lors des autres tours. Définissez `LAST30DAYS_AUTO_CAPTURE=off` pour le désactiver. Les autres hôtes n'ont ce hook que si vous lancez `setup --install-hooks`.

**Sortie structurée pour les agents et les workflows.** Demandez à `/last30days` du JSON exploitable par une machine pour obtenir le profil d'agent stable et versionné. Pour un usage direct du moteur en script ou en développement, lancez `python3 skills/last30days/scripts/last30days.py "AI coding agents" --emit=json` ; n'ajoutez `--json-profile=raw` que si vous avez besoin du dump interne non versionné de `Report`. Voir la [référence des champs de l'export JSON et la politique de versionnement](../docs/reference/json-export.md).

**Découverte sans sujet imposé.** Demandez `/last30days what's trending in AI agents?` pour obtenir un brief de découverte classé, au lieu de rechercher un sujet que vous connaissez déjà. Sur un hôte agentique, cela déclenche le protocole en trois commandes arbitré par l'hôte (le modèle propose les sujets, écarte le bruit, note leur intérêt et rédige les angles éditoriaux). Pour un usage direct du moteur en script ou en cron, lancez `python3 skills/last30days/scripts/last30days.py --discover "AI agents"` (en une passe : noms de sujets déterministes, sans angles) ; ajoutez `--emit=json` pour le contrat de découverte versionné. La découverte est incompatible avec un sujet positionnel et avec `--drill`.

**Suivi des tendances d'une exécution à l'autre.** Le mode par défaut produit un instantané Markdown à chaque exécution. Pour accumuler les résultats dans le temps, ajoutez `--store` afin de les conserver dans une base SQLite, puis utilisez [`scripts/watchlist.py`](../skills/last30days/scripts/watchlist.py) pour les exécutions planifiées (avec envoi facultatif sur Slack ou via webhook à chaque nouveau résultat) et [`scripts/briefing.py`](../skills/last30days/scripts/briefing.py) pour des synthèses quotidiennes ou hebdomadaires. Le schéma de cadence complet est dans [CONFIGURATION.md](../CONFIGURATION.md#trend-monitoring-store--watchlist--briefings).

**Une bibliothèque de recherche à laquelle s'abonner.** Demandez à `/last30days` de générer le flux de votre bibliothèque, ou utilisez directement `python3 skills/last30days/scripts/last30days.py library feed` pour vos scripts et vos développements. La commande transforme les briefs enregistrés en un `index.html`, un `feed.xml` Atom local et des pages de brief lisibles. N'ajoutez `--publish` que si vous voulez héberger l'index HTML et les pages de brief ; la publication est un choix explicite, et publique par défaut. Pour rendre le flux Atom réellement abonnable, hébergez le répertoire de sortie généré sur un hébergeur statique comme GitHub Pages.

**Cherchez dans tout ce que vous avez déjà recherché.** Demandez `/last30days search my library for MCP servers` ou `/last30days have I researched MCP servers before?`. Pour un usage direct du moteur, lancez `python3 skills/last30days/scripts/last30days.py library search "MCP servers"`. La recherche est hors ligne et déterministe : elle indexe au fil de l'eau les mêmes briefs enregistrés que le flux de bibliothèque, y fusionne les occurrences correspondantes conservées dans le store, et regroupe les résultats par sujet et par date. Les nouvelles exécutions affichent aussi une section compacte **From your library** (« depuis votre bibliothèque ») quand des recherches antérieures recoupent le sujet en cours ; définissez `LAST30DAYS_LIBRARY_CONTEXT=off` pour désactiver ce contexte passif.

Les scripts d'encapsulation par client, les subreddits de catégorie personnalisés et le canal bêta expérimental pour les personnalisations en cours sont également documentés dans [CONFIGURATION.md](../CONFIGURATION.md).

## Vitrine : les flux de recherche de la communauté

Vous avez publié une veille IA récurrente, un suivi de marché ou une obsession merveilleusement pointue avec last30days ? Partagez l'URL de votre bibliothèque publique — ou l'URL Atom une fois `feed.xml` hébergé sur un hébergeur statique — dans [le fil vitrine de la communauté](https://github.com/mvanhorn/last30days-skill/issues/532). Les flux communautaires seront listés ici au fur et à mesure que leurs auteurs les proposeront ; en attendant, le fil sert de point de collecte.

## Comment ça marche

1. **Vous saisissez un sujet.** Une personne, une entreprise, un produit, une technologie, « X vs Y ». N'importe quoi.
2. **L'agent identifie qui compte.** Il trouve les comptes X (y compris ceux des fondateurs), les dépôts GitHub, les subreddits, les hashtags TikTok, les chaînes YouTube. Pour « Kanye West », il sait qu'il faut r/hiphopheads, @kanyewest et « bully review » sur YouTube. Pour « OpenClaw », il identifie openclaw/openclaw sur GitHub et récupère le nombre d'étoiles en direct.
3. **Toutes les sources interrogées en parallèle.** Expansion multi-requêtes. Résultats classés selon l'engagement, la pertinence et la fraîcheur.
4. **Une profondeur que personne d'autre n'a.** Les transcriptions YouTube complètes des vidéos de réaction. Les meilleurs commentaires Reddit avec leur nombre d'upvotes. Les légendes TikTok. Les cotes Polymarket. Pas seulement des titres et des liens.
5. **Une même histoire, fusionnée.** Le Wireless Festival annoncé sur Reddit, commenté sur X, avec le prix des billets sur TikTok : un seul cluster, pas trois entrées distinctes.
6. **Synthétisé en un seul brief.** Ancré dans des données précises. Sourcé. Classé selon ce avec quoi les gens interagissent vraiment. Pas « voilà ce que j'ai trouvé », mais « voilà ce qui compte ».
7. **Ensuite, la skill devient votre experte.** Après une seule exécution, votre session Claude sait tout ce que sait la communauté. Posez vos questions de suivi. Faites-lui écrire des prompts, rédiger des e-mails, planifier des voyages, concevoir des architectures — le tout ancré dans la réalité du moment.

## Ce que les gens en disent

> « J'ai trouvé une skill Claude Code qui fait des recherches sur n'importe quel sujet à travers Reddit, X, YouTube et HN sur les 30 derniers jours. Et elle écrit les prompts à votre place. Avant chaque contenu que j'écris, je faisais ces recherches à la main sur Reddit et X. Onglet par onglet. Fil par fil. C'est la partie qui prend 90 minutes. Elle disparaît. » — @itsjasonai

> « Cette seule skill a remplacé tout mon workflow de recherche. Vous lui donnez un sujet, elle récupère sur Reddit, X et le web ce dont les gens parlent vraiment. Pas de vieux billets de blog. De vraies conversations des 30 derniers jours. » — @itswilsoncharles

> « 5 des 10 dépôts tendance du jour sur GitHub sont des outils Claude. N° 1 : mvanhorn/last30days-skill » — @yieldhunter95

## Open source

Licence MIT. Aucun tracking. Aucune analytics. Vos recherches restent sur votre machine (voir Gestion des données ci-dessous).

Consultez [CONTRIBUTING.md](../CONTRIBUTING.md#tests) pour les commandes de test.

Construit avec Python 3.12+, yt-dlp, Node.js (client Bird intégré pour la recherche X) et l'API ScrapeCreators. Architecture du moteur v3 par [@j-sperling](https://github.com/j-sperling).

Voir [CONTRIBUTING.md](../CONTRIBUTING.md) pour ouvrir une PR, [CONTRIBUTORS.md](../CONTRIBUTORS.md) pour la liste complète des contributeurs de la communauté, et [CHANGELOG.md](../CHANGELOG.md) pour l'historique des versions.

## Gestion des données

Par défaut, l'outil fonctionne entièrement sur votre machine — aucune donnée ne quitte votre appareil, sauf vers les API de recherche que vous appelez (Reddit, ScrapeCreators, etc.).

**treg.** Avec une clé treg, treg (`treg.to`) reçoit vos requêtes de recherche et, pour les recherches sur une personne, les noms, les employeurs et les identifiants LinkedIn. Les appels sont facturés sur le solde de votre équipe treg. `TREG_DISCLOSURE=declined` dans `~/.config/last30days/.env` garde LinkedIn et Amazon sur activation uniquement, et `EXCLUDE_SOURCES=linkedin,amazon` désactive les deux.

**Reclassement (reranking).** En mode `auto` par défaut, le moteur utilise les identifiants disponibles pour sélectionner un fournisseur de raisonnement. Cela inclut les clés héritées de votre shell (`OPENAI_API_KEY`, `XAI_API_KEY`, `OPENROUTER_API_KEY`, `GOOGLE_API_KEY`, `GEMINI_API_KEY` ou `GOOGLE_GENAI_API_KEY`), y compris celles configurées pour un autre outil. Si un fournisseur est sélectionné, le moteur lui envoie votre sujet de recherche et les extraits présélectionnés pour le scoring de pertinence. Lorsqu'aucun fournisseur de raisonnement n'est disponible, le scoring reste local. Consultez [la priorité des fournisseurs de raisonnement](../CONFIGURATION.md#reasoning-provider-priority) pour l'ordre de sélection et la façon de garder le reclassement local.

**Stockage local.** Avec `LAST30DAYS_STORE=1`, les résultats sont enregistrés dans une base SQLite locale nommée `research.db`, dans le répertoire de sauvegarde utilisé (`--save-dir` prend le pas sur `LAST30DAYS_MEMORY_DIR`). Si aucun répertoire de sauvegarde n'est utilisé, la base se trouve dans `~/.local/share/last30days/research.db`. Activer le stockage n'envoie pas sa base de données à un service distant. Consultez [CONFIGURATION.md](../CONFIGURATION.md#--store-flag) pour les détails de conservation et les instructions de purge, notamment l'arrêt des processus qui utilisent la base avant sa suppression.

**Vérification d'étoile GitHub.** Les exécutions interactives éligibles incrémentent un compteur local dans `~/.config/last30days/star-prompt.json` dès la première exécution. À partir de la 5e exécution sur 2+ jours, si `gh` est connecté à un compte personnel `github.com`, le moteur effectue une vérification en lecture seule `GET /user/starred/mvanhorn/last30days-skill` (sans envoyer de sujet ni de données) pour ignorer les comptes ayant déjà mis une étoile ; sinon il affiche un lien unique. `--star-repo` ne s'exécute qu'après confirmation explicite. Définissez `LAST30DAYS_NO_STAR_PROMPT=1`, `DO_NOT_TRACK=1` ou exécutez `--dismiss-star-prompt` pour désactiver.

## Évolution des étoiles

Si `/last30days` vous a fait gagner du temps, <a href="https://github.com/mvanhorn/last30days-skill/stargazers">ajoutez une étoile sur GitHub</a> pour aider d'autres développeurs à le découvrir.

<a href="https://github.com/mvanhorn/last30days-skill/stargazers">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-light.svg" />
    <img alt="Star History Chart" src="https://raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-light.svg" />
  </picture>
</a>

---

[@slashlast30days](https://x.com/slashlast30days) · Built by [@mvanhorn](https://x.com/mvanhorn) · [github.com/mvanhorn/last30days-skill](https://github.com/mvanhorn/last30days-skill)
