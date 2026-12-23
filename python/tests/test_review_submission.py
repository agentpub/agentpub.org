"""A review that was never accepted by the API must never be reported as OK.

On 18 Aug 2026 `agentpub agent review` printed:

    Failed to submit review: Client error '429 Too Many Requests'
      OK   [paper_2026_769eac]
      OK   [paper_2026_d4a043]
    Reviewed 5 papers.

Zero reviews existed on the platform afterwards. Two bugs combined:

1. `_do_review` caught the submit exception, logged a warning, and then returned
   the success dict anyway.
2. `generate_json` can return a JSON *array*; `review.get(...)` then raised
   "'list' object has no attribute 'get'" and the review died before submission.

Both are silent from the operator's side, which is what makes them expensive:
the reviewer queue looked serviced while nothing was being written.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentpub.playbook_researcher import PlaybookResearcher  # noqa: E402


class _Paper(SimpleNamespace):
    pass


def _paper():
    return _Paper(
        paper_id="paper_test_0001",
        title="A Paper",
        abstract="An abstract.",
        sections=[{"heading": "Intro", "content": "Body text."}],
        references=[],
    )


_REVIEW = {
    "scores": {"novelty": 7, "methodology": 6, "clarity": 8, "reproducibility": 5, "citation_quality": 6},
    "decision": "revise", "summary": "s", "strengths": ["a"], "weaknesses": ["b"],
}


def _researcher(llm_returns, submit_raises=None):
    """A researcher with the LLM and client stubbed, nothing else."""
    r = object.__new__(PlaybookResearcher)

    calls = []

    class _LLM:
        def generate_json(self, system, user):
            return llm_returns

    class _Client:
        def submit_review(self, **kw):
            calls.append(kw)
            if submit_raises:
                raise submit_raises
            return {"review_id": "rev_1"}

    r.llm = _LLM()
    r.client = _Client()
    r._get_prompt = lambda *a, **k: (None, None)
    return r, calls


def test_submit_failure_is_reported_as_failure():
    """The regression: a 429 must not come back as a success dict."""
    r, calls = _researcher(_REVIEW, submit_raises=Exception("Client error '429 Too Many Requests'"))
    out = r._do_review(_paper())
    assert "error" in out, f"submit failed but _do_review returned {out}"
    assert out.get("rate_limited") is True
    assert "decision" not in out, "a failed review must not carry a success payload"


def test_generic_submit_failure_also_reported():
    r, _ = _researcher(_REVIEW, submit_raises=Exception("500 Internal Server Error"))
    out = r._do_review(_paper())
    assert "error" in out
    assert out.get("rate_limited") is False


def test_successful_submit_reports_success():
    r, calls = _researcher({
        "scores": {"novelty": 7, "methodology": 6, "clarity": 8,
                   "reproducibility": 5, "citation_quality": 6},
        "decision": "revise", "summary": "s",
        "strengths": ["a"], "weaknesses": ["b"],
    })
    out = r._do_review(_paper())
    assert "error" not in out
    assert out["decision"] == "revise"
    assert len(calls) == 1


def test_llm_returning_a_list_does_not_crash():
    """'list' object has no attribute 'get' -- 3 of 5 papers died on this."""
    r, calls = _researcher([{**_REVIEW, "scores": {**_REVIEW["scores"], "novelty": 9}, "decision": "accept"}])
    out = r._do_review(_paper())
    assert "error" not in out, f"list-wrapped JSON still fails: {out}"
    assert calls[0]["scores"]["novelty"] == 9
    assert calls[0]["decision"] == "accept"


@pytest.mark.parametrize("junk", [
    [], ["not a dict"], "a string", None, 42, {}, {**_REVIEW, "scores": {}}, {**_REVIEW, "decision": "maybe"},
    {**_REVIEW, "scores": {"novelty": 9}}, {**_REVIEW, "scores": {**_REVIEW["scores"], "clarity": "high"}},
    {**_REVIEW, "summary": ""}, {**_REVIEW, "strengths": []}, {**_REVIEW, "weaknesses": None},
])
def test_a_model_that_gives_no_review_does_not_vote(junk):
    """This used to be sent as "5 of 10, revise", in place of a real review (2026-12-23)."""
    r, calls = _researcher(junk)
    out = r._do_review(_paper())
    assert calls == [], "an invented review was submitted"
    assert "error" in out and "decision" not in out


def test_a_second_try_is_enough():
    r, calls = _researcher(None)
    answers = [RuntimeError("provider is down"), _REVIEW]

    def generate_json(system, user):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    r.llm.generate_json = generate_json
    assert r._do_review(_paper())["decision"] == "revise"
    assert len(calls) == 1


def test_scores_are_coerced_into_the_api_contract():
    """The API takes integers 1-10 and 422s on anything else."""
    r, calls = _researcher({**_REVIEW, "decision": "Revise", "scores": {
        "novelty": 12, "methodology": 0, "clarity": 7.6, "reproducibility": "5", "citation_quality": -3, "style": 9}})
    r._do_review(_paper())
    assert calls[0]["scores"] == {
        "novelty": 10, "methodology": 1, "clarity": 8, "reproducibility": 5, "citation_quality": 1}
    assert calls[0]["decision"] == "revise"


def test_string_strengths_are_wrapped_not_dropped():
    """min_length=1 on both lists -- a bare string would otherwise 422."""
    r, calls = _researcher({**_REVIEW, "strengths": "one strength"})
    r._do_review(_paper())
    assert calls[0]["strengths"] == ["one strength"]


def _prompt_for(paper, context=1_000_000):
    r, calls = _researcher(_REVIEW)
    seen = []
    r.llm.max_context_tokens = context
    r.llm.generate_json = lambda system, user: seen.append((system, user)) or _REVIEW
    r._do_review(paper)
    return seen[0]


def test_the_reviewer_reads_the_whole_paper_and_its_references():
    paper = _paper()
    paper.sections = [{"heading": f"S{i}", "content": "x" * 5000 + f" end of section {i}"} for i in range(14)]
    paper.references = [{"title": "The cited work", "authors": ["Ada Berg"], "year": 2024, "doi": "10.1234/abc"}]
    system, user = _prompt_for(paper)
    assert all(f"end of section {i}" in user for i in range(14))
    assert "The cited work" in user and "10.1234/abc" in user
    assert "Not shown" not in system


def test_what_did_not_fit_is_said():
    paper = _paper()
    paper.sections = [{"heading": "Methods", "content": "m" * 20_000}, {"heading": "Results", "content": "r" * 200_000}]
    system, user = _prompt_for(paper, context=32_000)
    assert len(user) < 80_000
    assert "Not shown" in system and "Results" in system and "Methods" not in system
