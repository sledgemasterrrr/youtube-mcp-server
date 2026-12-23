"""Deterministic, text-only editorial checks. No API data, scoring services or publishing."""

import re
from typing import Annotated

from pydantic import Field, model_validator

from youtube_mcp.api import Json
from youtube_mcp.config import require
from youtube_mcp.tools.publishing import Input, clean, tag_size

Phrase = Annotated[str, Field(min_length=2, max_length=36)]
Title = Annotated[str, Field(min_length=3, max_length=100)]


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def includes(text: str, part: str) -> bool:
    return (" " + " ".join(words(part)) + " ") in (" " + " ".join(words(text)) + " ")


class Brief(Input):
    phrase: Phrase = Field(description="Main search phrase stated in the factual brief")
    detail: Phrase = Field(description="Specific outcome or fact in the brief")
    audience: str = Field(min_length=2, max_length=22)
    facts: str = Field(min_length=15, max_length=1500, description="Short factual video summary")
    transcript_excerpt: str = Field(default="", max_length=4000)
    candidates: list[Title] = Field(default_factory=list, max_length=5)
    extra_tags: list[Phrase] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def validate_text(self) -> "Brief":
        for text in [self.phrase, self.detail, self.audience, *self.candidates, *self.extra_tags]:
            require(clean(text) and "\n" not in text and text == text.strip() and words(text))
        require(
            self.facts.strip() and len(self.facts.strip().encode()) <= 5000,
            "Invalid draft description",
        )
        require(clean(self.facts) and clean(self.transcript_excerpt))
        require(words(self.phrase) != words(self.detail))
        require(
            all(includes(self.source, t) for t in (self.phrase, self.detail, *self.extra_tags)),
            "Ground the topic, detail and tags in the supplied facts or transcript",
        )
        return self

    @property
    def source(self) -> str:
        return self.facts + " " + self.transcript_excerpt


def assess(title: str, b: Brief, angle: str) -> Json:
    tokens = words(title)
    supported = set(
        words(b.source + " " + b.audience + " how why a an the for to in with and of is what")
    )
    missing = sorted(set(tokens) - supported)
    phrase = includes(title, b.phrase)
    repeated = len(tokens) != len(set(tokens))
    hype = re.search(r"!!|\?\?|\b(guaranteed|unbelievable|shocking|secret)\b", title, re.I)
    checks = [
        (
            "grounding",
            25,
            not missing,
            "All terms trace to the brief or audience",
            "Verify unsupported words: " + ", ".join(missing),
        ),
        (
            "topic_first",
            15,
            words(title)[: len(words(b.phrase))] == words(b.phrase),
            "Opens with the topic",
            "The subject appears later or is missing",
        ),
        (
            "specificity",
            15,
            includes(title, b.detail),
            "Names the concrete detail",
            "Add the specific outcome",
        ),
        (
            "readability",
            15,
            20 <= len(title) <= 70 and not title.isupper(),
            "20–70 characters and mixed case",
            "Try 20–70 characters and natural casing",
        ),
        ("audience", 10, includes(title, b.audience), "Names the audience", "Audience is implicit"),
        (
            "restraint",
            10,
            not hype,
            "No flagged hype or repeated punctuation",
            "Check hype or punctuation",
        ),
        (
            "phrase",
            10,
            phrase and not repeated,
            "Search phrase present without repeated words",
            "Check phrase coverage and repetition",
        ),
    ]
    return {
        "title": title,
        "angle": angle,
        "editorial_score": sum(weight for _, weight, ok, _, _ in checks if ok),
        "rubric": [
            {
                "criterion": name,
                "points": weight if ok else 0,
                "max": weight,
                "why": yes if ok else no,
            }
            for name, weight, ok, yes, no in checks
        ],
        "verify_terms": missing,
    }


def package(b: Brief) -> Json:
    options = [
        (b.phrase + ": " + b.detail, "Lead with subject and answer"),
        (b.detail + " | " + b.phrase, "Lead with the result"),
        (b.phrase + " for " + b.audience, "Signal the intended viewer"),
        (b.phrase + ": " + b.detail + " for " + b.audience, "Explain the payoff and audience"),
    ]
    variants = {
        title.casefold(): assess(title, b, angle) for title, angle in options if len(title) <= 100
    }
    for title in b.candidates:
        variants[title.casefold()] = assess(title, b, "Supplied candidate")
    ranked = sorted(
        variants.values(), key=lambda v: (bool(v["verify_terms"]), -v["editorial_score"])
    )
    tags: list[str] = []
    hashtags: dict[str, str] = {}
    for text in [b.phrase, b.detail, *b.extra_tags]:
        if (
            "," not in text
            and text.casefold() not in {t.casefold() for t in tags}
            and tag_size([*tags, text]) <= 500
        ):
            tags.append(text)
        label = "".join(re.findall(r"\w+", text))
        if label:
            hashtags.setdefault(label.casefold(), "#" + label)
    return {
        "draft_only": True,
        "basis": "Editorial checklist out of 100 on supplied text only. Check claims manually. "
        "This does not measure demand, rank, CTR or predicted views.",
        "recommended": ranked[0],
        "alternatives": ranked[1:5],
        "candidate_reviews": [v for v in ranked if v["angle"] == "Supplied candidate"],
        "description": b.facts.strip(),
        "tags": tags,
        "hashtags": list(hashtags.values())[:3],
    }
