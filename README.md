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
selects the agent that evaluates feed candidates against your editorial rules.

| Driver | CLI |
| --- | --- |
| `hermes` | `hermes` with its configured model |
| `codex` | `codex exec` in read-only mode |
| `deepseek-harness` | `dsh` with the configured `headless` profile |
| `opencode` | `opencode run` |
| `claude-code` | `claude` in print mode |
| `gemini-cli` | `gemini` in headless mode |
| `command` | Your argv, for example a wrapper around Hades |

Install and authenticate the chosen CLI separately. Custom commands run without a shell in a
temporary working directory. Use an absolute path for local scripts and configure them to read
the prompt from stdin and write the selection JSON to stdout.

Edit `interesting`, `required`, and `not_interesting` in the same file. The defaults
come from the n8n article discovery prompt. An article must cover an AI topic and describe
a concrete event. Pure fundraising stories, opinions, and generic explainers are excluded.
Add your own topics and enable or disable feeds individually. Feed publication dates are
interpreted in the configured timezone, and the default search date is yesterday.

```sh
cp news-review.example.toml news-review.toml
python3 -m news_review discover --config news-review.toml --preview
python3 -m news_review discover --config news-review.toml --database news.sqlite3
```

Preview shows the dated feed candidates before the agent evaluates them. A regular run stores
selected articles and queues their summary jobs in SQLite. Rerunning the same date preserves
one article and one job per canonical URL. Set `--date YYYY-MM-DD` to look at another day
within the feeds' retained history.
