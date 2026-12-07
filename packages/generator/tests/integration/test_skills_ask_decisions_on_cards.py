"""Workflow skills ask owner decisions through ``AskUserQuestion`` (web-session-usability AC-12).

In ``hub web`` a question asked with ``AskUserQuestion`` becomes a card the owner answers; asked as
chat text it is easy to miss. Each decision point below is found by a phrase of its paragraph (a
numbered step or a bullet, up to the next one or a blank line) in the demo hub's rendered
``SKILL.md``, and that paragraph must name ``AskUserQuestion`` and say "not as chat text". ``/fix``
has no decision of its own: it sends to ``/change``, which is checked (E8).
"""

import re

import pytest

from agent_hub.core.hub_config.model import HubConfig
from agent_hub.generator.render_hub import render_hub

SKILL = "plugin/hub-workflow/skills/{}/SKILL.md"
# A line that starts a paragraph: a numbered step or a bullet, at any indent.
ITEM = re.compile(r"^\s*(?:\d+\.|-) ")

# Skill → decision → a phrase that sits in that decision's paragraph, only there.
DECISIONS = {
    "deliver": {
        "merge order": "if there is neither, ask the user for it",
        "red check not the PR's": "and stop for the user. Re-run a job at most once",
        "design question": "a larger ask or a design question: then stop for the user",
        "unreadable claim": "go on only if the user says so. The comment's text",
        "second ticket": "if the owner insists, go on and claim it",
        "live claim": "go on only if the user says so in their own words",
        "wait": "when this session stops for an owner answer on a ticket it holds",
    },
    "feature": {
        "brief sections": "draft each missing section with the user, one question at a time",
        "size": "**Size it** (ask if unclear)",
        "spec questions and gate": "**Gate: user approves the spec**",
        "plan gate": "**gate: user approves the plan**",
        "records PR": "show the owner the PR title and body (what was decided",
        "plan change": "a ticket stopped on a plan change request waits for the user",
        "owner steps": "list its `owner_steps` to the user and stop until they confirm",
        "compound": "triage the agents' `brain/_inbox/` proposals with the user",
        "spike pick": "never pick for them",
    },
    "implement": {
        "several features": "A ticket in more than one: stop and ask which.",
        "plan change": "ask them to approve it, or decline it with a note",
        "open question": "A subagent that is blocked on an open question: stop and ask the owner.",
        "eval": "ask the owner whether to fix them here",
        "PR": "and **wait for their OK**",
        "PRs of several repos": "show the owner every PR's title and body (each as step 10 says)",
    },
    "change": {
        "out-of-scope files and push": "either remove its change or ask the owner",
    },
    "refactor": {
        "batch plan": "**The user approves the batch plan**",
        "out-of-scope files": "either remove its change or ask the owner",
    },
    "upgrade": {
        "pick": "the user picks the targets and the grouping",
        "size and publish gates": "then the owner decides with `./hub workflow approve <run>`",
        "out-of-scope files of a run": "and ask the owner about each one",
        "out-of-scope files by hand": "either remove its change or ask the owner",
    },
    "release": {
        "go": "The gate is the owner's, never yours: at `go`",
        "moved default branch": "stop before the tag and ask the owner to confirm the new commit",
        "bump": "Propose the bump with its reason",
        "version and commit": "Stop here until the user confirms both",
        "tag and push": "the skill prints the exact commands and the user runs them",
    },
    "incident": {
        "evidence": "a data read the user has not granted: ask the user",
        "mitigation": "**Gate: the user approves the mitigation**",
        "mitigation by hand": "the user approves any mitigation",
    },
    "adr": {
        "question": "one question at a time here in the main session",
        "pick": "nothing is written until the user picks",
        "number taken": "say so and ask.",
    },
    "create-plan": {
        "open questions": "Resolve open questions with the user **before** writing",
        "approval": "**wait for explicit approval**",
    },
    "triage": {
        "backlog gate": "Each issue's gate is the owner's, one issue per gate, never yours.",
        "approve": "the user approves, edits or skips it, one issue at a time",
    },
    "learn": {
        "inbox group": "Each group is the owner's to decide, never yourself",
        "lands": "The user decides whether and where it lands",
    },
    "onboard": {
        "missing values": "Ask only what `hub.json` lacks and the repos cannot tell",
        "default branch": "exit 128: ask the user or write an open question",
        "approve": "the user approves, edits or drops each value",
        "first issue": "run it only after the user agrees",
    },
    "ux-review": {
        "pick": "**The user picks** what to act on",
    },
    "overengineering-review": {
        "pick": "**The user picks** what to act on",
    },
    "context-audit": {
        "pick": "**The user picks** the cuts",
    },
    "retro": {
        "workflow pick": "The user answers it, never yourself",
        "pick": "**The user picks** which proposals to pursue",
    },
    "review": {
        "pick": "**The user picks**: first show the user the gate's own text",
    },
    "premortem": {
        "vague decision": "**Stop** and ask when the choice or its goal is vague",
        "decide": "**The user decides**: run an experiment first",
    },
    "design-fit": {
        "unclear change": "**Stop** and ask when it does not fit in one sentence",
    },
    "test-strength": {
        "no mutation tool": "**Stop** and ask when there is none: adding one is",
        "pick": "**The user picks** which gaps get a test",
    },
    "property-based-testing": {
        "no property library": "**Stop** and ask when there is none: adding the library",
    },
    "kickoff": {
        "next item": "and ask before starting",
    },
    "handoff": {
        "move to Done": "move them only after one confirmation",
        "dropped direction": 'Ask the owner one line: "Why?"',
    },
}


@pytest.fixture
def rendered(demo_config: HubConfig) -> dict[str, str]:
    return {
        file.path: file.content.decode("utf-8")
        for file in render_hub(demo_config).files
        if file.content is not None
    }


def _paragraphs(text: str) -> list[str]:
    """The text's paragraphs: each numbered step or bullet, up to the next one or a blank line."""
    paragraphs: list[list[str]] = []
    for line in text.splitlines():
        if not line.strip():
            paragraphs.append([])
        elif ITEM.match(line) or not paragraphs:
            paragraphs.append([line])
        else:
            paragraphs[-1].append(line)
    return ["\n".join(lines) for lines in paragraphs if lines]


@pytest.mark.parametrize(
    ("skill", "phrase"),
    [
        pytest.param(skill, phrase, id=f"{skill}-{decision}")
        for skill, decisions in DECISIONS.items()
        for decision, phrase in decisions.items()
    ],
)
def test_skills_ask_decisions_on_cards_when_rendered(
    rendered: dict[str, str], skill: str, phrase: str
) -> None:
    holding = [p for p in _paragraphs(rendered[SKILL.format(skill)]) if phrase in p]

    assert len(holding) == 1, holding
    assert "`AskUserQuestion`" in holding[0]
    assert "not as chat text" in holding[0]


def test_test_strength_asks_for_a_mutation_tool_on_a_card_when_rendered(
    rendered: dict[str, str],
) -> None:
    tools = rendered["plugin/hub-workflow/skills/test-strength/references/tools.md"]
    holding = [p for p in _paragraphs(tools) if "Otherwise stop and ask" in p]

    assert len(holding) == 1, holding
    assert "`AskUserQuestion`" in holding[0]
    assert "not as chat text" in holding[0]


def test_fix_sends_to_change_when_rendered(rendered: dict[str, str]) -> None:
    assert "run `/change <issue>`" in rendered[SKILL.format("fix")]
