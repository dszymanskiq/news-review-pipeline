from dataclasses import dataclass, fields


@dataclass(frozen=True)
class PromptSettings:
    page_discovery: str = """Open the supplied news listing with your web page reader.
Prefer the Crawl4AI md tool if available. Use the original site URLs and publication dates.
If the listing does not show a date, open the linked article to verify it. For a newest-first
listing, stop at entries older than the target date. Skip entries with unverified dates."""

    feed_selection: str = """Select relevant articles from the supplied feed entries.
Start with the title and snippet. If they leave a plausible match unclear, open that entry's
original article URL with your web page reader and verify the topic and event there."""

    summary: str = """Write a short English preview that helps the reader decide whether to expand this story.
Lead with what changed and choose the strongest supported detail that makes it worth a closer look.
For an AI model, that could be a benchmark with its comparator, a concrete use case, or a trade-off.
Pick the detail that fits the story. Keep figures, baselines, and caveats when they change the takeaway.
Accept clear matches. Exclude only clear conflicts with the editorial rules."""

    research: str = """Research this news story and write a focused English brief for an episode editor.
Open the original article and check its most important claims against the best available evidence.
Prefer primary documents, technical reports, datasets, or original announcements. Seek credible
independent corroboration where it matters. If the article is inaccessible, use credible alternatives
about the same event and state the limitation.
Explain what changed and why it matters in practice. For a benchmark worth including, name the
test, value, comparator and any difference in setup that affects the comparison. Use a concrete
use case or trade-off when it better explains the story. Keep material caveats and open questions."""

    fact_check: str = """Audit this English research draft written by a different agent.
Check only error-prone facts, including numbers, dates, benchmarks, prices, availability,
names, feature names, and quotations. Leave opinions, analogies, and general context alone.
Prefer an official source, the original article if cited, and independent coverage."""


DEFAULT_PROMPTS = PromptSettings()


def load_prompts(value: object) -> PromptSettings:
    if not isinstance(value, dict):
        raise ValueError("prompts must be a TOML table")
    allowed = {field.name for field in fields(PromptSettings)}
    overrides = {}
    for name, instructions in value.items():
        if name not in allowed:
            raise ValueError(f"Unknown prompt setting: prompts.{name}")
        if not isinstance(instructions, str) or not instructions.strip():
            raise ValueError(f"prompts.{name} must be a non-empty string")
        overrides[name] = instructions.strip()
    return PromptSettings(**overrides)
