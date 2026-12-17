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
