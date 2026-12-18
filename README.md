<h1 align="center">News Review Pipeline</h1>

<p align="center">Find relevant news, skim a short email, and get a fact-checked report on the stories you choose.</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#configure-discovery-and-prompts">Configuration</a> ·
  <a href="#email-delivery">Email delivery</a> ·
  <a href="#run-on-a-schedule">Scheduling</a> ·
  <a href="#architecture">Architecture</a>
</p>

Choose the publications you follow, the topics that matter to you, and the
stories to skip. The pipeline looks for yesterday’s news by default and emails
a short English preview of each match. **Interested** queues a detailed report.
**Not interested** closes the story. Your browser records either choice
automatically when you open the link.

### A summary in your inbox

```text
Subject: Example Labs adds offline transcription to its desktop app

Example Labs added offline transcription for English audio on macOS.
Audio stays on the device. Windows support is still in preview.

https://publisher.example/news/offline-transcription

Interested:     https://review.example.com/review/<token>/interested
Not interested: https://review.example.com/review/<token>/not-interested
```

The detailed report arrives by email after a separate fact-check pass. The
default research prompt aims for 1,000–1,500 words when the evidence supports
that length. **Verified** findings cite evidence confirmed in the audit.
**Reported claim** attributes a statement to its source, such as a vendor’s
benchmark. **Uncertain** flags a point the available evidence leaves open.

## Quick start

You’ll need Python 3.11 or later. To generate summaries and reports, install
and configure one of the supported agent CLIs on the machine running the pipeline.

```sh
git clone https://github.com/dszymanskiq/news-review-pipeline.git
cd news-review-pipeline
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
test -f news-review.toml || cp news-review.example.toml news-review.toml
test -f .env || cp .env.example .env
```

In `news-review.toml`, set `[agent].driver` to the CLI you use. The example uses
Hermes. Keep the sources you want to follow. Preview discovery first to see the
feed candidates and the pages the agent would read. This fetches feeds without
starting the agent, queuing summaries, or sending email.

```sh
news-review discover --config news-review.toml --preview
```

For a one-story trial, set `[discovery].max_candidates = 1`. Replace the date
below with a publication date covered by your sources. Use a fresh SQLite file
for each trial so it starts with an empty queue.

```sh
NEWS_REVIEW_MAIL_DRIVER=console news-review run \
  --config news-review.toml --database trial.sqlite3 \
  --to reader@example.com --date 2026-07-01
```

Leave the runner active and open a second terminal in the same directory.
Once the runner logs that it processed a summary, print the email and open the
local **Interested** link. After the research finishes, preview the report.

```sh
source .venv/bin/activate
NEWS_REVIEW_MAIL_DRIVER=console news-review deliver --database trial.sqlite3 --stage summary
# After clicking Interested and waiting for research to finish
NEWS_REVIEW_MAIL_DRIVER=console news-review deliver --database trial.sqlite3 --stage detail
```

## Configure discovery and prompts

| Setting | What it controls |
| --- | --- |
| `[agent]` | CLI driver and timeout for each invocation. |
| `[discovery]` | Timezone for publication dates and daily scheduling, plus the maximum number of candidates selected in a run. |
| `[relevance]` | An article must match at least one `interesting` topic, meet every `required` rule, and avoid every `not_interesting` rule. |
| `[[sources]]` | Add a `feed_url`, a `page_url`, or both. Use `enabled = false` to pause a source and `article_domains` to allow articles on additional publisher domains. |
| `[prompts]` | Override the instructions for `page_discovery`, `feed_selection`, `summary`, `research`, and `fact_check`. |
| `NEWS_REVIEW_SUMMARY_MAX_CHARS` | Preview character limit passed to the agent and checked before saving. Defaults to `320`. |

Python tries the configured RSS or Atom feed and can discover a feed advertised
by a publisher page. When no usable feed is available and a page is configured,
the agent reads the listing. It also picks relevant feed entries from their
titles and snippets, opening the source when more evidence is needed.

Pass `--date YYYY-MM-DD` to `discover` to search a specific publication date.
Python callers can pass `target_date` to `discover_articles()`. The defaults and
override examples are in [news-review.example.toml](news-review.example.toml) and
[news_review/prompts.py](news_review/prompts.py).

### Choose an agent

| Driver | Executable |
| --- | --- |
| `hermes` | `hermes` |
| `codex` | `codex` |
| `deepseek-harness` | `dsh` |
| `opencode` | `opencode` |
| `claude-code` | `claude` |
| `gemini-cli` | `gemini` |
| `command` | A command you supply. |

Give the runner access to the executable, provider credentials, and web tools
the agent needs to read articles and verify citations. For Hades or another
harness, use `driver = "command"` and set `command = ["/absolute/path/to/wrapper"]`.
The wrapper can read the prompt on standard input and return the requested JSON
on standard output. [Agent command definitions](news_review/agents.py)

## Email delivery

Set `NEWS_REVIEW_MAIL_DRIVER` and fill in the selected driver’s settings in
`.env`. Source the file with auto-export enabled before running `run` or
`deliver`. [Environment variable examples](.env.example)

| Driver | Delivery method |
| --- | --- |
| `console` | Print queued messages with `deliver`. The runner keeps them queued. |
| `n8n` | POST the message to an n8n workflow. |
| `gmail` | Gmail API with a current OAuth access token scoped to `gmail.send`. |
| `outlook` | Microsoft Graph with a current OAuth access token that has `Mail.Send`. |
| `smtp` | SMTP server or relay, with optional authentication over TLS. |

### Use an n8n workflow

Configure the workflow webhook to accept a JSON `POST` with these fields. Map
`recipient`, `subject`, and `html_body` to the send node and check `password`
against the workflow secret. Return a JSON response with the provider’s message
ID in `id`, for example `{"id":"message-id"}`. The Gmail Send node returns that
field in its result. [Webhook settings](.env.example)

```json
{
  "recipient": "reader@example.com",
  "subject": "Example news story",
  "html_body": "<p>The story summary and decision links go here.</p>",
  "password": "<workflow-secret>"
}
```

## Run on a schedule

Keep `news-review run` active under a service manager so it can process review
clicks between discovery runs. The runner serves review links and polls the
SQLite queues. For email opened on another device, use an HTTPS origin reachable
by the recipient and forward `/review/` requests to `127.0.0.1:8765` through
your reverse proxy. Keep the tokenized paths out of proxy access logs.

```sh
set -a
source .env
set +a

news-review run --config news-review.toml --database news.sqlite3 \
  --to reader@example.com --review-base-url https://review.example.com \
  --discover-at 03:00
```

The example timezone is `Europe/Warsaw`, so `03:00` follows Warsaw local time
year-round. If you omit `--discover-at`, the runner uses `08:00` in the configured
timezone. Scheduled discovery records completion by publication date in SQLite.
With `--date`, it works on that date and stays available for decisions.

## Architecture

```mermaid
flowchart LR
    Sources["RSS, Atom, and publisher pages"] --> Discovery["Discover relevant stories"]
    Discovery --> Summary["Write preview and queue email"]
    Summary --> Decision{"Email decision"}
    Decision -->|Interested| Research["Research and fact-check"]
    Decision -->|Not interested| Closed["Close story"]
    Research --> Report["Queue detailed report email"]
```

SQLite stores articles, decisions, queued jobs, and the email outbox. The Python
runner processes those queues and calls the configured agent for editorial work.

| Path | What to look for |
| --- | --- |
| [discovery.py](news_review/discovery.py) and [feeds.py](news_review/feeds.py) | Source discovery, feed parsing, and article selection. |
| [runner.py](news_review/runner.py) and [migrations.py](news_review/migrations.py) | Daily scheduling, queue processing, and the SQLite schema. |
| [summaries.py](news_review/summaries.py) and [reviews.py](news_review/reviews.py) | Short emails, review links, and recorded decisions. |
| [research.py](news_review/research.py) and [fact_check.py](news_review/fact_check.py) | Research drafts, source checks, and final reports. |
| [mail_drivers/](news_review/mail_drivers/) | Provider-specific email delivery. |

## Checks

```sh
python -m unittest discover -s tests -v
news-review --help
```
