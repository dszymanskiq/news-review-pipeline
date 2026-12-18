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

    research: str = """Write a detailed English report an episode editor can use to cover this story.
Aim for about 1,200 words within a 1,000 to 1,500 word range across the whole report, including
findings, open questions, and sources. Use fewer words when the evidence is limited. Give what
happened and why it matters one short paragraph each. Keep the main findings concise. Use two or
three titled sections for the most important angles and combine related topics under one heading.
Give each point once and keep only open questions that could change the reader's conclusions.

Open the original article. Follow its references to primary sources such as technical reports,
model cards, launch records, and documentation. Seek sources for the exact claims that would
change the takeaway. Use the actual license for licensing terms, deployment docs or measured
tests for system requirements, and independent evaluations with a comparable setup for performance.
An outlet repeating the original claim adds context but does not independently confirm it. If the
original is inaccessible, use credible sources about the same event and state the limitation.
List the sources that best support the key findings first so the auditor can prioritize them.

Choose and combine the angles that fit the story:
- Context and comparisons: explain what existed before, what changed, and how the closest
  alternatives compare. For meaningful benchmarks, give scores, baselines, test conditions, and
  who ran the evaluation. Explain which differences affect the comparison.
- How it works: explain the mechanism, workflow, or design choices and why they matter.
- Practical and business implications: explain who can use it, for which concrete tasks, and
  under what constraints. Include relevant pricing, availability, licensing, or deployment costs.
- Perspectives and trade-offs: explain the strongest evidence for the announcement's significance,
  the strongest caveats, and the circumstances that would change the conclusion. Attribute views
  to their sources. Label your own analysis as an inference.

Develop each angle with specific evidence and explain why it matters. Lead with the strongest
documented or measured findings. Keep vendor claims with clear attribution when they matter to the
conclusion. Consolidate related uncertainties into one short caveat where they affect the takeaway.
Omit unsupported details that would not change it."""

    fact_check: str = """Audit this English research draft written by a different agent.
Prioritize the facts that drive the story, especially numbers, dates, benchmarks, licensing,
prices, and availability. Confirm findings with direct evidence, and flag material problems
with the rest. Leave opinions, analogies, and general context alone."""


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
