"""Structured outputs expected from models. Each is validated before use."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


def _as_list(value: object) -> object:
    """Smaller models often return a string or null where a list is expected."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    return value


class VisualDescription(BaseModel):
    index: int = 0
    description: str
    objects: list[str] = Field(default_factory=list)
    people: list[str] = Field(default_factory=list)
    activities: list[str] = Field(default_factory=list)
    setting: str = ""
    visible_text: str = ""

    _lists = field_validator("objects", "people", "activities", mode="before")(_as_list)

    @field_validator("setting", "visible_text", mode="before")
    @classmethod
    def _as_text(cls, value: object) -> object:
        if value is None:
            return ""
        if isinstance(value, list):
            return ", ".join(map(str, value))
        return value

    def searchable_text(self) -> str:
        def joined(items: list[str], separator: str) -> str:
            return separator.join(i.strip().rstrip(".") for i in items)

        parts = [self.description.strip()]
        if self.setting:
            parts.append(f"Setting: {joined([self.setting], '')}.")
        if self.people:
            parts.append(f"People: {joined(self.people, '; ')}.")
        if self.activities:
            parts.append(f"Activities: {joined(self.activities, '; ')}.")
        if self.objects:
            parts.append(f"Objects: {joined(self.objects, ', ')}.")
        if self.visible_text:
            parts.append(f'Visible text: "{self.visible_text}".')
        return " ".join(parts)


class VisualBatch(BaseModel):
    items: list[VisualDescription]


ToolName = Literal[
    "search_media",
    "search_images",
    "search_video_frames",
    "search_audio_transcripts",
    "get_video_context",
    "get_audio_segments",
    "get_media_overview",
    "get_media_metadata",
]

Intent = Literal[
    "answer",
    "locate",
    "compare",
    "overview",
    "metadata",
    "chitchat",
    "delete_media",
    "delete_conversation",
    "export_conversation",
]


class ToolCall(BaseModel):
    tool: ToolName
    query: str | None = None
    media: list[str] = Field(default_factory=list, description="Media aliases such as M1.")
    start: float | None = Field(default=None, description="Window start in seconds.")
    end: float | None = Field(default=None, description="Window end in seconds.")

    _lists = field_validator("media", mode="before")(_as_list)


class QueryPlan(BaseModel):
    intent: Intent = "answer"
    standalone_question: str = Field(description="The question with all references resolved.")
    target_media: list[str] = Field(
        default_factory=list, description="Aliases the question is about. Empty means all."
    )
    needs_clarification: bool = False
    clarification_question: str | None = None
    clarification_options: list[str] = Field(default_factory=list)
    tool_calls: list[ToolCall] = Field(default_factory=list)

    _lists = field_validator("target_media", "clarification_options", "tool_calls", mode="before")(
        _as_list
    )


class Claim(BaseModel):
    text: str
    evidence: list[str] = Field(default_factory=list, description="Evidence ids such as E3.")

    _lists = field_validator("evidence", mode="before")(_as_list)


class AnswerDraft(BaseModel):
    verdict: Literal["answered", "partial", "insufficient"]
    claims: list[Claim] = Field(default_factory=list)
    missing: str | None = Field(
        default=None, description="What could not be determined from the evidence."
    )

    _lists = field_validator("claims", mode="before")(_as_list)
