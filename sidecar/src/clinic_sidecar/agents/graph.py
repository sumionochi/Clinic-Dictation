"""The extraction pipeline as a LangGraph graph.

    extract ─► check ─► verify ─┬─► sweep (once) ─► check ─► verify ─► …
                ▲               │
                └──── retry ◄───┘  (rejected facts, with the reason, at most MAX_RETRIES times)

- extract: the LLM proposes facts, each with quoted evidence.
- check:   deterministic, the quote must really be on the cited line (a miscounted
           line number is corrected when the exact words are on a nearby line).
- verify:  a second LLM call per fact judges it against the cited lines and their
           neighbours. A separate call, so the model is not grading its own answer
           in the same breath.
- retry:   facts that failed go back to the extractor with the reason.
- sweep:   one more call that looks only for medications and allergies missing
           from what was accepted (brand names, drugs known by description,
           over-the-counter, as-needed, stopped, mentioned by a companion). Missed
           medications are the most common and most dangerous gap in an admission
           history; anything it finds goes through check and verify like the rest.
           Before that, plain code drops proposals that name no drug actually said
           on their lines, re-name a recorded drug by its class, or repeat a fact
           of another category (smoking as a "medication").
- finalize: merges duplicates. Facts that still fail are returned as rejected,
           with the reason, never silently dropped.

Contradictions (the same thing stated as present and as past/absent, both with
real evidence) are collected at the check step, before the verifier can reject
one side. The AI never resolves a contradiction; the doctor sees both.
"""

import re
import time
from dataclasses import dataclass, field
from typing import TypedDict

from langgraph.graph import END, StateGraph
from pydantic import Field, create_model

from clinic_sidecar.agents import prompts
from clinic_sidecar.agents.evidence import cited_context, evidence_problems, relocate_evidence
from clinic_sidecar.agents.llm import LLM, LLMError
from clinic_sidecar.agents.schema import Fact, Facts, MedicationFacts, TranscriptLine, Verification

MAX_RETRIES = 1


@dataclass
class Rejected:
    fact: Fact
    reason: str


@dataclass
class Contradiction:
    category: str
    name: str
    assertions: list[str]
    lines: list[int]


@dataclass
class ExtractionResult:
    facts: list[Fact]
    rejected: list[Rejected]
    contradictions: list[Contradiction]
    rounds: int
    seconds: float
    llm_calls: int
    model: str
    log: list[str] = field(default_factory=list)


class State(TypedDict):
    lines: list[TranscriptLine]
    candidates: list[Fact]
    accepted: list[Fact]
    failed: list[tuple[Fact, str]]
    evidenced: list[Fact]  # every fact that passed the evidence check, any round
    retries: int
    swept: bool
    log: list[str]


def build_graph(llm: LLM):
    def by_number(state: State) -> dict[int, TranscriptLine]:
        return {ln.line: ln for ln in state["lines"]}

    def extract(state: State) -> dict:
        out = llm.structured(
            "extract", prompts.EXTRACT_SYSTEM, prompts.extract_user(state["lines"]), Facts
        )
        return {"candidates": out.facts, "log": state["log"] + [f"extract: {len(out.facts)} facts"]}

    def retry(state: State) -> dict:
        # At most one corrected fact per rejected one: a small model asked for "the
        # corrected facts" will otherwise pad the list up to the schema maximum.
        limited = create_model(
            "CorrectedFacts", facts=(list[Fact], Field(max_length=len(state["failed"])))
        )
        try:
            out = llm.structured(
                "retry", prompts.EXTRACT_SYSTEM, prompts.retry_user(state["lines"], state["failed"]), limited
            )
        except LLMError as exc:
            # Keep everything already verified; the failed facts stay rejected.
            return {
                "retries": state["retries"] + 1,
                "log": state["log"] + [f"retry {state['retries'] + 1} failed: {exc}"],
            }
        # A fact sent back but not returned stays rejected, with its reason: never
        # silently dropped.
        returned = {_key(f) for f in out.facts}
        return {
            "candidates": out.facts,
            "failed": [(f, why) for f, why in state["failed"] if _key(f) not in returned],
            "retries": state["retries"] + 1,
            "log": state["log"] + [f"retry {state['retries'] + 1}: {len(state['failed'])} sent back, {len(out.facts)} returned"],
        }

    def sweep(state: State) -> dict:
        recorded = [f for f in state["accepted"] if f.category in ("medication", "allergy")]
        try:
            out = llm.structured(
                "sweep", prompts.SWEEP_SYSTEM, prompts.sweep_user(state["lines"], recorded), MedicationFacts
            )
        except LLMError as exc:
            # The sweep only adds; without it the record is what it was before.
            return {"swept": True, "candidates": [], "log": state["log"] + [f"sweep failed: {exc}"]}
        lines = by_number(state)
        new: list[Fact] = []
        dropped: list[str] = []
        for f in (Fact.model_validate(f.model_dump()) for f in out.facts):
            problem = sweep_problem(f, state["accepted"], lines)
            if problem is None:
                if _key(f) not in {_key(n) for n in new}:  # two proposals for one drug count once
                    new.append(f)
            elif problem != "recorded":
                dropped.append(f"  dropped {f.category} '{f.name}' {f.assertion}: {problem}")
        return {
            "swept": True,
            "candidates": new,
            "log": state["log"]
            + [f"sweep: {len(new)} missing medications/allergies proposed, {len(dropped)} dropped"]
            + dropped,
        }

    def check(state: State) -> dict:
        lines = by_number(state)
        passed: list[Fact] = []
        failed = list(state["failed"])
        moved = 0
        for fact in state["candidates"]:
            fact, notes = relocate_evidence(fact, lines)
            moved += len(notes)
            problems = evidence_problems(fact, lines)
            if problems:
                failed.append((fact, "Evidence check: " + "; ".join(problems)))
            else:
                passed.append(fact)
        return {
            "candidates": passed,
            "failed": failed,
            "evidenced": state["evidenced"] + passed,
            "log": state["log"]
            + [f"check: {len(passed)} passed, {len(failed) - len(state['failed'])} bad quotes, {moved} line numbers corrected"],
        }

    def verify(state: State) -> dict:
        lines = by_number(state)
        accepted = list(state["accepted"])
        failed = list(state["failed"])
        for fact in state["candidates"]:
            context = cited_context(fact.evidence, lines)
            try:
                v = llm.structured(
                    "verify", prompts.VERIFY_SYSTEM, prompts.verify_user(context, fact), Verification, max_tokens=400
                )
            except LLMError as exc:
                failed.append((fact, f"Verifier failed: {exc}"))
                continue
            if v.verdict == "supported":
                accepted.append(fact)
            else:
                failed.append((fact, f"Verifier: {v.verdict}: {v.reason}"))
        new_failures = failed[len(state["failed"]) :]
        return {
            "candidates": [],
            "accepted": accepted,
            "failed": failed,
            "log": state["log"]
            + [f"verify: {len(accepted) - len(state['accepted'])} supported, {len(new_failures)} rejected"]
            + [f"  rejected {f.category} '{f.name}' {f.assertion} (lines {[e.line for e in f.evidence]}): {why}" for f, why in new_failures],
        }

    def after_verify(state: State) -> str:
        if state["failed"] and state["retries"] < MAX_RETRIES:
            return "retry"
        return "sweep" if not state["swept"] else END

    graph = StateGraph(State)
    graph.add_node("extract", extract)
    graph.add_node("check", check)
    graph.add_node("verify", verify)
    graph.add_node("retry", retry)
    graph.add_node("sweep", sweep)
    graph.set_entry_point("extract")
    graph.add_edge("extract", "check")
    graph.add_edge("check", "verify")
    graph.add_conditional_edges("verify", after_verify, {"retry": "retry", "sweep": "sweep", END: END})
    graph.add_edge("retry", "check")
    graph.add_edge("sweep", "check")
    return graph.compile()


def _key(f: Fact) -> tuple[str, str]:
    return f.category, f.name.strip().lower()


_WORD = re.compile(r"\w+")


def _named_in(name: str, text: str) -> bool:
    """Whether `text` names the drug `name`, allowing for German compounds and
    descriptions: "Spiriva" in "das Spiriva", "Blutdrucktablette" for "die Tablette
    für den Blutdruck", "Zopiclone" for "Zopiclon"."""
    n, t = name.lower(), text.lower()
    if any(tok in t for tok in _WORD.findall(n) if len(tok) >= 4):
        return True
    return any(word in n for word in _WORD.findall(t) if len(word) >= 5)


def _mentions(text: str | None, name: str) -> bool:
    return bool(text) and re.search(rf"(?<!\w){re.escape(name.strip().lower())}(?!\w)", text.lower()) is not None


def sweep_problem(fact: Fact, accepted: list[Fact], lines: dict[int, TranscriptLine]) -> str | None:
    """Plain-code checks on a medication-sweep proposal, before any model sees it.
    The sweep looks for what is missing, which tempts a small model to invent:
    denied drugs nobody named ("Blutverdünner?" → "Heparin: absent"), a drug class
    for a drug already recorded ("Blutverdünner" = ASS), or smoking as a medication.
    Returns why to drop it, "recorded" for a plain repeat, or None to keep it."""
    if _key(fact) in {_key(f) for f in accepted}:
        return "recorded"
    name = fact.name.strip().lower()
    same_name = next((f for f in accepted if f.name.strip().lower() == name), None)
    if same_name is not None:
        return f"already recorded as {same_name.category}"
    for f in accepted:
        if f.category in ("medication", "allergy") and len(f.name.strip()) >= 3:
            if _mentions(fact.name, f.name) or _mentions(fact.details, f.name):
                return f"the same drug as the recorded '{f.name}'"
    said = " ".join(
        [e.quote for e in fact.evidence] + [lines[e.line].text for e in fact.evidence if e.line in lines]
    )
    if not _named_in(fact.name, said):
        return "not named on the lines it cites"
    return None


def find_contradictions(facts: list[Fact]) -> list[Contradiction]:
    """The same thing with different assertions, e.g. Metoprolol "abgesetzt" and
    later "nehme ich noch". Shown to the doctor, never resolved here."""
    groups: dict[tuple[str, str], list[Fact]] = {}
    for f in facts:
        groups.setdefault(_key(f), []).append(f)
    return [
        Contradiction(
            category=group[0].category,
            name=group[0].name,
            assertions=sorted({f.assertion for f in group}),
            lines=sorted({e.line for f in group for e in f.evidence}),
        )
        for group in groups.values()
        if len({f.assertion for f in group}) > 1
    ]


def finalize(accepted: list[Fact]) -> list[Fact]:
    """Merge facts stated twice, keeping all their evidence."""
    merged: dict[tuple[str, str, str], Fact] = {}
    for f in accepted:
        k = (*_key(f), f.assertion)
        if k in merged:
            seen = {(e.line, e.quote) for e in merged[k].evidence}
            merged[k].evidence.extend(e for e in f.evidence if (e.line, e.quote) not in seen)
            merged[k].details = merged[k].details or f.details
        else:
            merged[k] = f.model_copy(deep=True)
    return list(merged.values())


def extract_facts(lines: list[TranscriptLine], llm: LLM) -> ExtractionResult:
    start = time.monotonic()
    calls_before = llm.log.calls
    state = build_graph(llm).invoke(
        {
            "lines": lines,
            "candidates": [],
            "accepted": [],
            "failed": [],
            "evidenced": [],
            "retries": 0,
            "swept": False,
            "log": [],
        }
    )
    facts = finalize(state["accepted"])
    contradictions = find_contradictions(state["evidenced"])
    return ExtractionResult(
        facts=facts,
        rejected=[Rejected(f, reason) for f, reason in state["failed"]],
        contradictions=contradictions,
        rounds=state["retries"] + 1,
        seconds=round(time.monotonic() - start, 2),
        llm_calls=llm.log.calls - calls_before,
        model=llm.model,
        log=state["log"],
    )
