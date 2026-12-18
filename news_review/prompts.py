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

    research: str = """Write an in-depth English report an episode editor can use to cover this story.
Lead with what happened and why it matters. Follow with the main facts and develop the important
angles in separate sections. Aim for roughly 1,800 to 2,500 words when the evidence supports it.
Use fewer words when the evidence is limited. Every section should add information.

Open the original article. Follow its references to primary sources such as technical reports,
model cards, documentation, datasets, or announcements. Look for credible independent evaluations
or coverage where they can corroborate, qualify, or challenge the original story. If the original
is inaccessible, use credible sources about the same event and state the limitation. List the
sources most important to checking the report first.

Choose the sections that fit the story:
- Context and comparisons: explain what existed before, what changed, and how the closest
  alternatives compare. For meaningful benchmarks, give scores, baselines, test conditions, and
  who ran the evaluation. Explain which differences affect the comparison.
- How it works: explain the mechanism, workflow, or design choices and why they matter.
- Practical and business implications: explain who can use it, for which concrete tasks, and
  under what constraints. Include relevant pricing, availability, licensing, or deployment costs.
- Perspectives and trade-offs: explain the strongest evidence for the announcement's significance,
  the strongest caveats, and the circumstances that would change the conclusion. Attribute views
  to their sources. Label your own analysis as an inference.

Develop each angle with specific evidence and explain why it matters. Cover material limitations,
missing measurements, and open questions without guessing or padding the report."""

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
