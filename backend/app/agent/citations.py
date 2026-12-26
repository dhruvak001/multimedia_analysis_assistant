"""Deterministic grounding checks. The model proposes citations; code decides.

A claim survives only if every evidence id it names was actually retrieved, and
any quotation or clock time it states is present in that evidence. These checks
prove a citation is real and consistent; they do not prove semantic entailment.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.agent.state import EvidenceItem
from app.models.domain import AnswerBlock, Citation
from app.services.llm.contracts import AnswerDraft

_QUOTE = re.compile(r'"([^"]{4,})"|“([^”]{4,})”')
_CLOCK = re.compile(r"(?<![\d:])(?:(\d{1,2}):)?(\d{1,2}):([0-5]\d)(?![\d:])")
_INLINE_ID = re.compile(r"\s*[\[(]\s*E\d+(?:\s*[,;]\s*E\d+)*\s*[\])]")
_TIME_TOLERANCE = 2.0


@dataclass
class CheckedClaim:
    text: str
    evidence: list[str]


@dataclass
class Check:
    claims: list[CheckedClaim] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _normalise(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def _times_supported(claim: str, cited: list[EvidenceItem]) -> bool:
    for match in _CLOCK.finditer(claim):
        hours, minutes, seconds = match.groups()
        value = int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds)
        in_range = any(
            e.start is not None
            and e.start - _TIME_TOLERANCE <= value <= (e.end or e.start) + _TIME_TOLERANCE
            for e in cited
        )
        # A clock time can also be content, e.g. "the sign says 10:30".
        if not in_range and not any(match.group(0) in e.text for e in cited):
            return False
    return True


def check_draft(draft: AnswerDraft, evidence: list[EvidenceItem]) -> Check:
    by_id = {e.eid: e for e in evidence}
    result = Check()
    for number, claim in enumerate(draft.claims, start=1):
        text = _INLINE_ID.sub("", claim.text).strip()
        if not text:
            continue
        ids = list(dict.fromkeys(i.strip("[] ").upper() for i in claim.evidence))
        unknown = [i for i in ids if i not in by_id]
        known = [i for i in ids if i in by_id]
        if unknown:
            result.problems.append(f"Claim {number} cites ids that do not exist: {unknown}.")
        if not known:
            result.problems.append(f"Claim {number} has no valid evidence.")
            continue
        cited = [by_id[i] for i in known]
        material = _normalise(" ".join(f"{e.text} {e.filename}" for e in cited))
        quotes = [a or b for a, b in _QUOTE.findall(text)]
        if any(_normalise(q) not in material for q in quotes):
            result.problems.append(f"Claim {number} quotes words not found in its evidence.")
            continue
        if not _times_supported(text, cited):
            result.problems.append(f"Claim {number} states a time outside its evidence.")
            continue
        result.claims.append(CheckedClaim(text, known))
    return result


def build_citations(
    claims: list[CheckedClaim], evidence: list[EvidenceItem]
) -> tuple[list[AnswerBlock], list[Citation]]:
    """Numbers only the evidence actually used, in order of first use."""
    by_id = {e.eid: e for e in evidence}
    numbers: dict[str, int] = {}
    citations: list[Citation] = []
    blocks: list[AnswerBlock] = []
    for claim in claims:
        refs = []
        for eid in claim.evidence:
            if eid not in numbers:
                numbers[eid] = len(citations) + 1
                item = by_id[eid]
                citations.append(
                    Citation(
                        ref=numbers[eid],
                        evidence_id=item.segment_id,
                        type=item.type,
                        media_id=item.media_id,
                        filename=item.filename,
                        sha256=item.sha256,
                        start=item.start,
                        end=item.end,
                        thumbnail_id=item.thumbnail_id,
                        snippet=item.text[:320],
                        speaker=item.speaker,
                    )
                )
            refs.append(numbers[eid])
        blocks.append(AnswerBlock(text=claim.text, refs=sorted(set(refs))))
    return blocks, citations
