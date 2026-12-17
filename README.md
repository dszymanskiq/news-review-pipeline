# news-review-pipeline

A Python and SQLite pipeline for AI-assisted news summaries, human review, and detailed research, with pluggable email delivery.

## Initialize the database

With Python 3.11 or newer, run this from the checkout.

```sh
python3 -m news_review init-db --database news.sqlite3
```

The command creates the SQLite file and applies pending migrations. Rerunning it preserves existing rows. The schema stores articles, decisions for both review stages, research jobs, and queued emails. Each email records its delivery driver.

## Run the checks

```sh
python3 -m unittest discover -s tests -v
```

## Discover news

Copy the example configuration to `news-review.toml`. Its first setting, `agent.driver`,
selects the agent that reads news sites and applies your editorial rules.

| Driver | CLI |
| --- | --- |
| `hermes` | `hermes` with its configured model |
| `codex` | `codex exec` in read-only mode |
| `deepseek-harness` | `dsh` with the configured `headless` profile |
| `opencode` | `opencode run` |
| `claude-code` | `claude` in print mode |
| `gemini-cli` | `gemini` in headless mode |
| `command` | Your argv, for example a wrapper around Hades |

Install and authenticate the chosen CLI separately, and enable its web page reader for page
discovery. The page prompt prefers Crawl4AI when available. Use `agent.command` to run a
specific profile with your MCP tools. Custom commands run in a temporary working directory
and receive the prompt on stdin. Their stdout supplies the JSON response.

Edit `interesting`, `required`, and `not_interesting` in the same file. The defaults
come from the n8n article discovery prompt. An article must cover an AI topic and describe
a concrete event. Pure fundraising stories, opinions, and generic explainers are excluded.
For each enabled `page_url`, the agent opens the listing and reads linked articles when
needed to verify publication dates. Python validates the returned dates and URLs and queues
one summary job per canonical URL. For sites that publish through another official domain,
list it in `article_domains`. Set `feed_url` for sources you want Python to read as RSS
or Atom before the agent screens the entries. The search defaults to yesterday in the
configured timezone.

```sh
cp news-review.example.toml news-review.toml
python3 -m news_review discover --config news-review.toml --preview
python3 -m news_review discover --config news-review.toml --database news.sqlite3
```

Preview shows the pages to scan and any dated feed candidates. A regular run stores selected
articles and queues their summary jobs in SQLite. Set `--date YYYY-MM-DD` to search for a
specific publication date.
