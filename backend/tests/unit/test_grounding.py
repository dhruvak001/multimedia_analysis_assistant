from __future__ import annotations

from app.agent.citations import build_citations, check_draft
from app.agent.state import EvidenceItem
from app.services.llm.contracts import AnswerDraft, Claim
from app.services.retrieval.retriever import fuse


def evidence(eid: str, text: str, start: float | None = None, end: float | None = None):
    return EvidenceItem(
        eid=eid, segment_id=f"seg_{eid}", media_id="m1", filename="rec.mp3", sha256="x",
        type="audio", label="speech", text=text, start=start, end=end,
    )  # fmt: skip


ITEMS = [
    evidence("E1", "The project deadline is Friday, March twelfth.", 73, 77),
    evidence("E2", "Priya will own the testing plan.", 80, 82),
]


def draft(*claims: Claim) -> AnswerDraft:
    return AnswerDraft(verdict="answered", claims=list(claims))


def check(text: str, ids: list[str]):
    return check_draft(draft(Claim(text=text, evidence=ids)), ITEMS)


def test_unknown_ids_are_dropped_and_reported() -> None:
    result = check("The deadline is Friday.", ["E1", "E9"])
    assert result.claims[0].evidence == ["E1"] and result.problems


def test_claims_without_real_evidence_are_removed() -> None:
    assert check("Something happened.", []).claims == []
    assert check("Something happened.", ["E7"]).claims == []


def test_quotes_must_appear_in_the_cited_evidence() -> None:
    assert check('They said "deadline is Friday".', ["E1"]).claims
    assert not check('They said "deadline is Monday".', ["E1"]).claims
    assert not check('They said "project deadline".', ["E2"]).claims


def test_times_must_fall_inside_the_cited_span() -> None:
    assert check("At 1:14 the deadline is mentioned.", ["E1"]).claims
    assert not check("At 2:30 the deadline is mentioned.", ["E1"]).claims


def test_inline_markers_are_stripped_from_prose() -> None:
    assert check("Priya owns testing [E2].", ["[E2]"]).claims[0].text == "Priya owns testing."


def test_citations_are_numbered_by_first_use() -> None:
    result = check_draft(
        draft(Claim(text="b", evidence=["E2"]), Claim(text="a", evidence=["E1", "E2"])), ITEMS
    )
    blocks, citations = build_citations(result.claims, ITEMS)
    assert [c.evidence_id for c in citations] == ["seg_E2", "seg_E1"]
    assert blocks[1].refs == [1, 2]
    assert citations[1].start == 73 and citations[1].end == 77


def test_rank_fusion_rewards_agreement() -> None:
    scores = fuse([["a", "b", "c"], ["b", "d"]])
    assert max(scores, key=scores.__getitem__) == "b"
