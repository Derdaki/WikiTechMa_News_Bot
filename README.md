
# WikiTechMa News Bot 10.0

WikiTechMa tracks Wikimedia technical changes, service incidents, and opportunities useful to Moroccan contributors. It preserves the publication history from V9. The current branch is intended for review.

## Run a preview

Requires Python 3.11 or later. Create a virtual environment, install the requirements, and run the commands below with its Python interpreter.

    python -m venv .venv
    python -m pip install -r requirements.txt
    python -m unittest discover -s tests -v
    python bot.py --mode all --dry-run --quiet
    python -m tests.sample_messages TELEGRAM_SAMPLES.md

With an active virtual environment, omitting --quiet from the preview command returns the full internal report and Telegram preview. Set REPORT_FILE to a separate writable file to save it. A dry run reads any existing state, ignores Telegram credentials, and keeps collection and queue changes in memory. Modes are auto, all, incidents, news, events, reminders, and digest.

## Timing and limits

| Task | Default | Environment variable |
| --- | --- | --- |
| Official incidents, maintenance and urgent release channels | 10 minutes | INCIDENT_INTERVAL_MINUTES |
| Technical news | 120 minutes | NEWS_INTERVAL_MINUTES |
| Events and opportunities | 360 minutes | EVENT_INTERVAL_MINUTES |
| Deadline reminders | Daily at 09:00 Morocco time | REMINDER_HOUR |
| Weekly digest | Sunday at 18:00 Morocco time | DIGEST_HOUR |
| Ordinary publications | 6 per Morocco calendar day | MAX_ITEMS_PER_DAY |

The scheduler tracks when each collection was attempted. GitHub Actions wakes it every ten minutes away from the top of the hour, plus a Sunday digest tick in Africa/Casablanca. GitHub may delay or drop scheduled jobs. A delayed Sunday digest can run on Monday morning. Shortening a poll interval also requires a corresponding scheduler cadence. Morocco time follows the IANA time zone for local clock changes. Confirmed incidents, relevant official security bulletins and the digest have dedicated delivery priority. Ordinary posts and reminders share the daily limit and per-source limits. [GitHub schedule behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

## Source coverage

| Source | How V10 uses it |
| --- | --- |
| [Wikimedia Tech News](https://meta.wikimedia.org/wiki/Tech/News/Latest) | One Meta-Wiki parse request that follows the latest-issue redirect. The issue number identifies recurring editions. |
| [Wikimedia Status API](https://www.wikimediastatus.net/api) and [Wikitech incident documentation](https://wikitech.wikimedia.org/wiki/Incident_documentation) | Official incident and maintenance timelines, with linked operator notices where an explicit lifecycle state can be confirmed. |
| [Public Wikimedia-Incident project](https://phabricator.wikimedia.org/tag/wikimedia-incident/) | Checks the project's own open-task query, then inspects up to three Sev1 or Sev2 records. Incident dates and explicit evidence govern administrative reporting. [Corto lifecycle](https://wikitech.wikimedia.org/wiki/Corto) · [SRE severity definitions](https://wikitech.wikimedia.org/wiki/Incident_response/Incident_Severities) |
| [Diff](https://diff.wikimedia.org/feed/), [Wikimedia Foundation news](https://wikimediafoundation.org/news/feed/), [Wikimedia Technical Blog](https://techblog.wikimedia.org/) and [Wikimedia Developer Portal](https://developer.wikimedia.org/community/updates/) | Diff and Foundation feeds. The old tech-blog feed now redirects to Diff. The Developer Portal links to that blog, so the streams share a collector. |
| [MediaWiki releases](https://lists.wikimedia.org/hyperkitty/list/mediawiki-announce@lists.wikimedia.org/feed/) and [Wikimedia API changelog](https://www.mediawiki.org/wiki/API:REST_API/Changelog) | Versioned official announcements, including advance security notices, and estimated publication windows for monthly changelog entries. A wiki page's edit timestamp does not become a press date. |
| [Toolforge changelog](https://wikitech.wikimedia.org/wiki/Portal:Toolforge/Changelog) and [Wikimedia Cloud Services announcements](https://lists.wikimedia.org/hyperkitty/list/cloud-announce@lists.wikimedia.org/feed/) | Dated Toolforge entries and moderated Toolforge/Cloud VPS operator announcements. An outage on the mailing list needs a linked official incident record or corroborating task for a public incident post. |
| [Wikidata mailing list](https://lists.wikimedia.org/hyperkitty/list/wikidata@lists.wikimedia.org/feed/) and [WDQS backend updates](https://www.wikidata.org/wiki/Wikidata:SPARQL_query_service/WDQS_backend_update) | Dated, technical changes and operational notices. Discussion replies and generic summaries are filtered. |
| [Wikifunctions updates](https://www.wikifunctions.org/wiki/Wikifunctions:Status_updates) and [Abstract Wikipedia list](https://lists.wikimedia.org/hyperkitty/list/abstract-wikipedia@lists.wikimedia.org/feed/) | Dated editions and substantive announcements. |
| [Commons technical board](https://commons.wikimedia.org/wiki/Commons:Village_pump/Technical) and [Incubator community portal](https://incubator.wikimedia.org/wiki/Incubator:Community_Portal) | Dated technical announcements and source health. A forum thread requires corroborating official documentation before publication. |
| [Wikimedia Event Center](https://meta.wikimedia.org/wiki/Special:AllEvents), [Meta-Wiki calendar export](https://meta.wikimedia.org/wiki/Events_calendar/ICalendar?action=raw&templates=expand), [technical events](https://www.mediawiki.org/wiki/Events) and [Wikimedia Hackathon](https://www.mediawiki.org/wiki/Wikimedia_Hackathon) | Bounded discovery up to 12 months ahead, with Meta search and verification of the linked organizer, registration, and funding pages. [Diff's calendar migration announcement](https://diff.wikimedia.org/2026/03/11/movement-events-on-the-move-diff-event-calendar-transitions-to-meta-wiki/) |
| [Wikimedia Morocco list](https://lists.wikimedia.org/hyperkitty/list/wikimedia-ma@lists.wikimedia.org/feed/) and [WikiTechMa initiative](https://meta.wikimedia.org/wiki/WikiTechMa_%E2%80%94_Wikimedia_Morocco_Technical_Initiative) | Direct technical news and dated initiatives. Landing page edits do not create announcements. |
| [QuickStatements 3](https://github.com/wikimediabrasil/quickstatements3/blob/main/CHANGELOG.md) and [OpenRefine Wikimedia integration](https://openrefine.org/docs/manual/wikibase/overview) | QuickStatements' maintainer changelog and officially published [OpenRefine releases](https://api.github.com/repos/OpenRefine/OpenRefine/releases), filtered to Wikimedia-related changes. |

All source requests use a named user agent, a shared HTTP session, bounded retries, conditional caching and host cooldowns. HTTP 429 and retryable MediaWiki errors use Retry-After when provided. The calendar parser repairs malformed time-only durations such as P1H to PT1H before parsing. [Wikimedia API etiquette](https://www.mediawiki.org/wiki/API:Etiquette) · [Wikimedia rate limits](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits)

Connectivity checks from a single runner are administrative observations. They cover Wikipedia, MediaWiki API, Wikidata, WDQS, Commons, Toolforge, a Cloud VPS-hosted endpoint, Phabricator, Wikifunctions, Wikisource, Incubator and Wikimedia login. Public incident posts require verified official status or an operator announcement. Significant public Phabricator records appear in administrative reporting and can corroborate public updates. WDQS web reachability and SPARQL execution are tracked separately. A fixed single-triple lookup checks v2 every ten minutes and v1 every thirty minutes and verifies a recent server-side execution timestamp. Each probe makes one bounded attempt and respects host cooldowns. Single-runner failures do not establish a global outage. [WDQS endpoint documentation](https://www.wikidata.org/wiki/Wikidata:SPARQL_query_service/API)

## Editorial decisions

The score records importance (25), practical usefulness (30), eligibility or accessibility (20), freshness (15), and source reliability/completeness (10). Scores of 80 or above are high priority. A score of 60–79 still requires concrete user-facing value. Verified incident changes and relevant official security notices receive priority. The report includes the scores, reasons, translation holds, and per-source errors.

Event start, end and deadline evidence is kept in separate fields. An official registration page can refine a deadline. Event status or verified deadline changes supersede old queued announcements. Publishable events need official evidence of geographic access or a verified remote contribution path. Scholarships, funding and a hybrid label carry no eligibility weight by themselves. An explicitly open remote task board may be promoted with in-person eligibility shown as unconfirmed. Opportunities and reminders require confirmation for the applicable registration or funding route. An exact time is printed only when the source supplies a time zone. Unconfirmed eligibility, fees and funding remain labeled as such. Reminders run on the seventh and first local calendar days before a checked deadline when the application URL is verified.

English output uses evidence selected from the official text and category-specific templates. Arabic, French and other languages can enter the same relevance pipeline. Add a reviewed English translation via TRANSLATION_FILE using the report's translation_key, with exact fields such as title, text, and any nonempty structured evidence fields listed in validators/translation.py. An optional self-hosted LibreTranslate-compatible endpoint can also supply translations. The bot checks that version and date numbers survive. Unsupported or unavailable translations stay in review, represented as held decisions. No paid service is required.

## Deployment after review

Use exactly one production scheduler pointing to one authoritative state. Follow the [cutover checklist](docs/production-cutover.md) before enabling live delivery. Before switching, let the V9 workflow finish and stop its recurring runs. Take the latest V9 seen.json from the default branch after the final V9 run. Preserve a backup and seed the V10 runtime with that file before the first publish operation. V10 migrates recognized legacy fields in place and stops on malformed state.

### GitHub Actions

1. Create a private Git repository and branch for runtime state. Commit the latest V9 seen.json there. Action concurrency covers production jobs in the bot repository. Remote state checkpoints are required before each Telegram submission and after its result.
2. Set WIKITECHMA_STATE_REPOSITORY to owner/repo and, if needed, WIKITECHMA_STATE_BRANCH. Store a scoped contents read/write token for the state repository as WIKITECHMA_STATE_TOKEN. The public bot repository only needs read access in this workflow.
3. Keep TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in repository secrets. Optionally set TELEGRAM_ADMIN_CHAT_ID to a separate chat. The publisher also verifies the resolved chat IDs before sending an administrator alert.
4. Run state-preflight on the development branch before stopping V9. Follow the cutover checklist to promote the reviewed revision, enable WIKITECHMA_V10_LIVE, and start a controlled publish run.

Manual runs default to preview. State-preflight verifies private read and write access and runs a dry collection against the seed. Manual publish requires the default branch and the same live gate and concurrency group as scheduled publishing. Workflow logs contain totals and health labels. Detailed audit data stays with the private runtime state. The private runtime repository also receives latest-collection-report.json. A failed or rejected Git state push stops the run.

### Toolforge

Use a Toolforge tool account. Place the reviewed checkout at $HOME/WikiTechMa_News_Bot, create its .venv with the Python image used by the job, and install requirements. Create $HOME/wiki-tech-ma-state, restrict its permissions to the tool account, and place the latest V9 history at $HOME/wiki-tech-ma-state/seen.json. Store the Telegram settings through Toolforge envvars. Leave DRY_RUN at its default for validation, then set it to false after approval and load deploy/toolforge/jobs.yaml through the Toolforge Jobs CLI. The wrapper writes the private report to that same state directory. Treat a restored backup as authoritative only when no other publisher has advanced the state. [Toolforge Jobs framework](https://wikitech.wikimedia.org/wiki/Help:Toolforge/Jobs_framework)

### Interrupted delivery

Each Telegram message has a separate queue entry and a durable send intent. A successful response must include a Telegram message ID. A timeout after submission or a process interrupted after saving intent leaves the entry uncertain. Confirm the result in the destination before recovery. With production settings and the authoritative state, use one of these forms after stopping concurrent publishers:

    python bot.py --reconcile QUEUE_KEY --outcome sent --message-id TELEGRAM_ID
    python bot.py --reconcile QUEUE_KEY --outcome retry

Use retry only after confirming the channel did not receive the message. Uncertainty retains its daily slot until reconciled. Explicit rate-limit rejections release the reserved slot and can be retried after the reported delay. Keep the state lock and runtime file on persistent storage.

## V9 log review

Eight recent scheduled runs were inspected after authenticated GitHub access was available. Each reported MediaWiki HTTP 429 errors and the invalid calendar duration P1H. All eight showed a successful workflow conclusion, and seven also reported no relevant news despite the collector errors. The intervals between the latest 12 scheduled starts ranged from 6 hours 41 minutes to 14 hours 13 minutes against the configured two-hour cadence. [V9 Actions history](https://github.com/Derdaki/WikiTechMa_News_Bot/actions/workflows/daily.yml)

## Maintenance and limits

- The report includes last successful collection, HTTP errors, candidate decisions, duplicates, pending and uncertain deliveries, verified deadlines and active incidents. A failed source is distinguished from a healthy run with no news.
- Event discovery is bounded and depends on public indexes and stable organizer pages. Pages behind sign-in, unsupported application hosts and ambiguous dates can reduce coverage. Public festival calendars can have incomplete or inaccurate metadata.
- The HTTP and Telegram clients and scheduling logic have automated fixtures and live-source dry-run coverage. Workflow behavior under production repository permissions and actual Telegram delivery require testing after review.
- Telegram does not provide a client-supplied idempotency key for sendMessage. The queue and operator reconciliation provide conservative recovery when the answer is unknown.
