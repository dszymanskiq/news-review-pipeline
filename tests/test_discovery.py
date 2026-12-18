import gzip
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import closing, redirect_stdout
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from news_review.__main__ import discover_command
from news_review.articles import canonical_url
from news_review.discovery import discover_articles, parse_page_results, select_candidates
from news_review.feeds import (
    collect_candidates,
    discover_page_feed,
    fetch_feed,
    parse_feed,
)
from news_review.settings import FeedSource, PageSource, load_settings

RSS = b"""<rss version="2.0"><channel>
  <item>
    <title>New AI model benchmark</title>
    <link>https://example.com/news?story=1&amp;utm_source=rss#comments</link>
    <description>&lt;b&gt;New results&lt;/b&gt; from the tested model.</description>
    <pubDate>Wed, 16 Dec 2026 22:30:00 GMT</pubDate>
  </item>
  <item>
    <title>Another topic</title><link>https://example.com/other</link>
    <pubDate>Wed, 16 Dec 2026 21:00:00 GMT</pubDate>
  </item>
  <item>
    <title>Outside the window</title><link>https://example.com/today</link>
    <pubDate>Wed, 16 Dec 2026 23:05:00 GMT</pubDate>
  </item>
</channel></rss>"""
ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom" xml:base="https://example.com/blog/">
  <entry>
    <title>Release notes</title><link rel="alternate" href="release"/>
    <published>2026-12-16T19:00:00Z</published><updated>2026-12-17T19:00:00Z</updated>
  </entry>
  <entry>
    <title>An update with no publication date</title><link href="other"/>
    <updated>2026-12-16T18:00:00Z</updated>
  </entry>
</feed>"""
TARGET = date(2026, 12, 16)


class DiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.database = self.root / "news.sqlite3"
        self.config = self.root / "news-review.toml"
        self.source = FeedSource("Example News", "https://example.com/feed.xml")
        self.config.write_text(
            """
[agent]
driver = "command"
command = {command}

[discovery]
timezone = "Europe/Warsaw"

[relevance]
interesting = ["AI benchmarks"]
required = ["A dated event"]
not_interesting = ["Funding rounds"]

[[sources]]
name = "Example News"
feed_url = "https://example.com/feed.xml"

[[sources]]
name = "Disabled feed"
feed_url = "https://example.com/disabled.xml"
enabled = false
""".format(command=json.dumps([sys.executable, str(self.root / "stub.py")])),
            encoding="utf-8",
        )
        self.settings = load_settings(self.config)
        self.items = parse_feed(RSS, self.source, self.source.feed_url)

    def test_atom_uses_original_publication_date_and_resolves_links(self) -> None:
        items = parse_feed(ATOM, self.source, self.source.feed_url)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].source_url, "https://example.com/blog/release")
        self.assertEqual(items[0].published_at.date(), TARGET)

    def test_atom_uses_inline_content_when_summary_is_missing_or_blank(self) -> None:
        feed = b"""<feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>Introducing Nova</title><link href="https://example.com/nova"/>
            <published>2026-12-16T19:00:00Z</published>
            <content type="html">Nova is a new &lt;strong&gt;AI model.&lt;/strong&gt;</content>
          </entry>
          <entry>
            <title>Introducing Atlas</title><link href="https://example.com/atlas"/>
            <published>2026-12-16T19:00:00Z</published>
            <summary type="html">&lt;p&gt; &lt;/p&gt;</summary>
            <content type="xhtml">
              <div xmlns="http://www.w3.org/1999/xhtml">
                <p>Atlas launched today.</p><p>It includes <em>new AI tools.</em></p>
              </div>
            </content>
          </entry>
          <entry>
            <title>Introducing Vega</title><link href="https://example.com/vega"/>
            <published>2026-12-16T19:00:00Z</published>
            <summary>Vega has a new benchmark.</summary>
            <content>Here are the full details.</content>
          </entry>
        </feed>"""

        items = parse_feed(feed, self.source, self.source.feed_url)

        self.assertEqual(
            [item.snippet for item in items],
            [
                "Nova is a new AI model.",
                "Atlas launched today. It includes new AI tools.",
                "Vega has a new benchmark.",
            ],
        )

    def test_canonical_url_keeps_story_parameter_and_removes_tracking(self) -> None:
        self.assertEqual(
            canonical_url(
                "HTTPS://EXAMPLE.COM:443/news?story=1&utm_source=rss#comments"
            ),
            "https://example.com/news?story=1",
        )
        self.assertEqual(self.items[0].snippet, "New results from the tested model.")

    def test_reads_gzip_encoded_feeds(self) -> None:
        response = io.BytesIO(gzip.compress(RSS))
        response.headers = {"Content-Encoding": "gzip"}
        response.url = self.source.feed_url
        with patch("news_review.feeds.urlopen", return_value=response):
            self.assertEqual(fetch_feed(self.source), self.items)

    def test_rss_uses_encoded_content_when_description_is_empty(self) -> None:
        feed = RSS.replace(
            b"<description>&lt;b&gt;New results&lt;/b&gt; from the tested model.</description>",
            b'<description/><content:encoded xmlns:content="http://purl.org/rss/1.0/modules/content/">'
            b"<![CDATA[<p>New results from the tested model.</p>]]></content:encoded>",
        )

        self.assertEqual(
            parse_feed(feed, self.source, self.source.feed_url), self.items
        )

    def test_discovers_relative_atom_and_rss_links_in_the_page_head(self) -> None:
        source = PageSource("Example News", "https://example.com/news")
        response = io.BytesIO(b"""<html><head>
          <base href="/public/">
          <link rel="alternate" type="application/atom+xml" href="https://[broken/">
          <link rel="alternate" type="application/rss+xml" href="https://other.example/feed">
          <link rel="alternate" type="application/atom+xml" href="atom.xml">
          <link rel="alternate" type="application/rss+xml" href="/rss.xml">
        </head><body>
          <link rel="alternate" type="application/rss+xml" href="/unrelated.xml">
        </body></html>""")
        response.headers = {"Content-Type": "text/html; charset=utf-8"}
        response.url = "https://example.com/news/"
        with (
            patch("news_review.feeds.urlopen", return_value=response),
            patch(
                "news_review.feeds.fetch_feed",
                side_effect=[ValueError("Invalid feed"), self.items],
            ) as fetch,
        ):
            items = discover_page_feed(source)

        self.assertEqual(items, self.items)
        self.assertEqual(
            [call.args[0].feed_url for call in fetch.call_args_list],
            ["https://example.com/public/atom.xml", "https://example.com/rss.xml"],
        )

    def test_prefers_configured_feed_and_sends_its_entries_to_the_agent(self) -> None:
        self.config.write_text(
            self.config.read_text(encoding="utf-8").replace(
                'name = "Example News"',
                'name = "Example News"\npage_url = "https://example.com/news"',
                1,
            )
            + '\n[prompts]\nfeed_selection = "Prefer benchmarks with a reported baseline."\n',
            encoding="utf-8",
        )
        (self.root / "stub.py").write_text(
            """import json, sys
prompt = sys.stdin.read()
assert "Feed entries:" in prompt
assert prompt.startswith("Prefer benchmarks with a reported baseline.")
assert "New AI model benchmark" in prompt
assert "https://example.com/news?story=1" in prompt
print(json.dumps({'selected_ids': [1]}))
""",
            encoding="utf-8",
        )
        args = Namespace(
            config=self.config, database=self.database, date=TARGET, preview=False
        )
        with (
            patch("news_review.feeds.fetch_feed", return_value=self.items) as fetch,
            patch("news_review.feeds.discover_page_feed") as discover_feed,
            redirect_stdout(io.StringIO()) as stdout,
        ):
            discover_command(args)

        fetch.assert_called_once_with(self.source)
        discover_feed.assert_not_called()
        self.assertIn(
            "2 feed candidates, 0 page matches, 1 selected, 1 new articles",
            stdout.getvalue(),
        )

    def test_collection_applies_configured_timezone_and_disabled_sources(self) -> None:
        with patch("news_review.feeds.fetch_feed", return_value=self.items) as fetch:
            items, pages, failures = collect_candidates(self.settings, TARGET)

        fetch.assert_called_once_with(self.source)
        self.assertEqual(pages, [])
        self.assertEqual(failures, [])
        self.assertEqual(
            [item.title for item in items], ["New AI model benchmark", "Another topic"]
        )

    def test_callable_defaults_to_yesterday_in_the_configured_timezone(self) -> None:
        with (
            patch("news_review.discovery.datetime") as clock,
            patch("news_review.feeds.fetch_feed", return_value=self.items),
            patch("news_review.discovery.run_agent") as agent,
        ):
            clock.now.return_value = datetime(
                2026, 12, 17, 0, 30, tzinfo=self.settings.timezone
            )
            result = discover_articles(self.database, self.settings, preview=True)

        clock.now.assert_called_once_with(self.settings.timezone)
        agent.assert_not_called()
        self.assertEqual(result.target_date, TARGET)
        self.assertEqual(len(result.feed_candidates), 2)
        self.assertFalse(self.database.exists())

    def test_callable_queues_articles_for_an_explicit_publication_date(self) -> None:
        target = date(2026, 12, 17)
        with (
            patch("news_review.feeds.fetch_feed", return_value=self.items),
            patch("news_review.discovery.run_agent", return_value='{"selected_ids":[1]}') as agent,
        ):
            result = discover_articles(self.database, self.settings, target_date=target)

        self.assertEqual(result.target_date, target)
        self.assertEqual(result.inserted, 1)
        self.assertEqual([article.title for article in result.articles], ["Outside the window"])
        self.assertIn(target.isoformat(), agent.call_args.args[1])
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(
                connection.execute("SELECT kind, status FROM research_jobs").fetchall(),
                [("summarize", "queued")],
            )

    def test_custom_agent_gets_editorial_rules_and_rerun_does_not_duplicate_jobs(
        self,
    ) -> None:
        (self.root / "stub.py").write_text(
            """import json, sys
prompt = sys.stdin.read()
for value in ('AI benchmarks', 'A dated event', 'Funding rounds', 'New AI model benchmark'):
    assert value in prompt, value
print(json.dumps({'selected_ids': [1]}))
""",
            encoding="utf-8",
        )
        args = Namespace(
            config=self.config, database=self.database, date=TARGET, preview=False
        )
        with (
            patch("news_review.feeds.fetch_feed", return_value=self.items),
            redirect_stdout(io.StringIO()) as stdout,
        ):
            discover_command(args)
            discover_command(args)

        self.assertIn(
            "2 feed candidates, 0 page matches, 1 selected, 1 new articles",
            stdout.getvalue(),
        )
        self.assertIn(
            "2 feed candidates, 0 page matches, 1 selected, 0 new articles",
            stdout.getvalue(),
        )
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT title, source_name, canonical_url FROM articles"
                ).fetchall(),
                [
                    (
                        "New AI model benchmark",
                        "Example News",
                        "https://example.com/news?story=1",
                    )
                ],
            )
            self.assertEqual(
                connection.execute("SELECT kind, status FROM research_jobs").fetchall(),
                [("summarize", "queued")],
            )

    def test_sends_each_enabled_page_to_agent_and_queues_one_job_per_article(
        self,
    ) -> None:
        self.config.write_text(
            self.config.read_text(encoding="utf-8").replace("feed_url", "page_url")
            + '\n[[sources]]\nname = "Second listing"\npage_url = "https://example.com/ai"\n'
            + '\n[prompts]\npage_discovery = "Verify headlines in the news listing."\n',
            encoding="utf-8",
        )
        (self.root / "stub.py").write_text(
            """import json, sys
prompt = sys.stdin.read()
for value in ('2026-12-16', 'AI benchmarks', 'A dated event', 'Funding rounds'):
    assert value in prompt, value
assert prompt.startswith("Verify headlines in the news listing.")
assert 'https://example.com/disabled.xml' not in prompt
url = 'https://example.com/nova'
if 'https://example.com/ai' in prompt:
    url += '?utm_source=second'
else:
    assert 'https://example.com/feed.xml' in prompt
print(json.dumps({
    'status': 'ok',
    'articles': [{'url': url, 'title': 'Introducing Nova', 'date': '2026-12-16'}],
}))
""",
            encoding="utf-8",
        )
        args = Namespace(
            config=self.config, database=self.database, date=TARGET, preview=False
        )
        with (
            patch("news_review.feeds.fetch_feed") as fetch,
            patch(
                "news_review.feeds.discover_page_feed", return_value=None
            ) as feed_lookup,
            redirect_stdout(io.StringIO()) as stdout,
        ):
            discover_command(args)

        fetch.assert_not_called()
        self.assertEqual(feed_lookup.call_count, 2)
        self.assertIn("Agent read 2 of 2 configured pages", stdout.getvalue())
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT title, source_name, published_at FROM articles"
                ).fetchall(),
                [("Introducing Nova", "Example News", "2026-12-16")],
            )
            self.assertEqual(
                connection.execute("SELECT kind FROM research_jobs").fetchall(),
                [("summarize",)],
            )

    def test_invalid_prompt_overrides_fail_when_loading_configuration(self) -> None:
        original = self.config.read_text(encoding="utf-8")
        for override, error in (
            ('summaries = "Custom text"', "Unknown prompt setting: prompts.summaries"),
            ('summary = "  "', "prompts.summary must be a non-empty string"),
            ("research = 12", "prompts.research must be a non-empty string"),
        ):
            with self.subTest(override=override):
                self.config.write_text(
                    original + f"\n[prompts]\n{override}\n", encoding="utf-8"
                )
                with self.assertRaisesRegex(ValueError, error):
                    load_settings(self.config)

    def test_page_results_reject_wrong_date_and_unrelated_url(self) -> None:
        source = PageSource("Example News", "https://example.com/news")
        for date_value, url in (
            ("2026-12-17", "https://example.com/story"),
            ("2026-12-16", "https://other.example/story"),
            ("2026-12-16", "https://example.com/news"),
        ):
            answer = {
                "status": "ok",
                "articles": [{"url": url, "title": "News", "date": date_value}],
            }
            with self.subTest(date=date_value, url=url), self.assertRaises(ValueError):
                parse_page_results(json.dumps(answer), source, TARGET, 30)

    def test_page_results_allow_a_configured_publisher_domain(self) -> None:
        source = PageSource(
            "Example News", "https://example.com/news", ("other.example",)
        )
        answer = {
            "status": "ok",
            "articles": [
                {
                    "url": "https://other.example/story",
                    "title": "News",
                    "date": "2026-12-16",
                }
            ],
        }

        articles = parse_page_results(json.dumps(answer), source, TARGET, 30)

        self.assertEqual(articles[0].canonical_url, "https://other.example/story")

    def test_unknown_or_malformed_agent_selection_is_rejected(self) -> None:
        for response in (
            "not JSON",
            '{"selected_ids": [99]}',
            '{"selected_ids": [true]}',
        ):
            with (
                self.subTest(response=response),
                patch("news_review.discovery.run_agent", return_value=response),
                self.assertRaises(ValueError),
            ):
                select_candidates(self.settings, TARGET, self.items)

    def test_feed_selection_gives_the_agent_article_urls_and_web_access(self) -> None:
        sparse_entry = replace(self.items[0], snippet="")
        with patch(
            "news_review.discovery.run_agent", return_value='{"selected_ids": [1]}'
        ) as agent:
            selected = select_candidates(self.settings, TARGET, [sparse_entry])

        self.assertEqual(selected, [sparse_entry])
        self.assertTrue(agent.call_args.kwargs["browse"])
        self.assertIn(sparse_entry.source_url, agent.call_args.args[1])
