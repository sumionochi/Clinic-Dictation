from clinic_sidecar.agents.evidence import cited_context, evidence_problems, relocate_evidence
from clinic_sidecar.agents.graph import extract_facts, finalize, find_contradictions
from clinic_sidecar.agents.llm import CallLog
from clinic_sidecar.agents.llm import LLMError
from clinic_sidecar.agents.schema import Evidence, Fact, Facts, MedicationFacts, TranscriptLine, Verification

LINES = [
    TranscriptLine(line=1, speaker="Doctor", text="Nehmen Sie Medikamente?"),
    TranscriptLine(line=2, speaker="Patient", text="Ja, Ramipril fünf Milligramm morgens."),
    TranscriptLine(line=3, speaker="Doctor", text="Haben Sie Fieber?"),
    TranscriptLine(line=4, speaker="Patient", text="Nein."),
]


def fact(name: str, assertion: str = "present", category: str = "medication", ev=((2, "Ramipril"),), details=None) -> Fact:
    return Fact(
        category=category,
        name=name,
        details=details,
        assertion=assertion,
        evidence=[Evidence(line=n, quote=q) for n, q in ev],
    )


class ScriptedLLM:
    """Answers each call name from a queue; verify answers by fact name. The
    medication sweep finds nothing unless `sweep` says otherwise."""

    model = "scripted"

    def __init__(self, extract: list[list[Fact]], verdicts: dict[str, list[str]], sweep=None) -> None:
        self.extract = list(extract)
        self.verdicts = {k: list(v) for k, v in verdicts.items()}
        self.sweep = sweep or []
        self.log = CallLog()

    def structured(self, name, system, user, schema, max_tokens=4000):
        self.log.calls += 1
        self.log.names.append(name)
        if name == "sweep":
            if isinstance(self.sweep, Exception):
                raise self.sweep
            self.last_sweep_prompt = user
            return MedicationFacts(facts=[f.model_dump() for f in self.sweep])
        if name in ("extract", "retry"):
            return Facts(facts=self.extract.pop(0))
        claim_text = user.split("Claim to check:\n")[1]
        fact_name = next(k for k in self.verdicts if k in claim_text)
        return Verification(verdict=self.verdicts[fact_name].pop(0), reason="scripted")


def test_evidence_check() -> None:
    lines = {ln.line: ln for ln in LINES}
    assert evidence_problems(fact("Ramipril", ev=((2, "ramipril fünf milligramm"),)), lines) == []
    assert "not on line 2" in evidence_problems(fact("Ramipril", ev=((2, "Ramipril 10 mg"),)), lines)[0]
    assert "does not exist" in evidence_problems(fact("Ramipril", ev=((9, "x"),)), lines)[0]


def test_cited_context_includes_the_question() -> None:
    lines = {ln.line: ln for ln in LINES}
    assert [ln.line for ln in cited_context([Evidence(line=4, quote="Nein")], lines)] == [3, 4]


def test_good_facts_pass_in_one_round() -> None:
    fever = fact("Fieber", "absent", "symptom", ev=((3, "Fieber"), (4, "Nein")))
    llm = ScriptedLLM([[fact("Ramipril"), fever]], {"Ramipril": ["supported"], "Fieber": ["supported"]})
    result = extract_facts(LINES, llm)
    assert [f.name for f in result.facts] == ["Ramipril", "Fieber"]
    assert result.rejected == []
    assert result.rounds == 1
    assert llm.log.names == ["extract", "verify", "verify", "sweep"]


def test_made_up_quote_is_sent_back_and_fixed() -> None:
    bad = fact("Ramipril", ev=((2, "Ramipril zehn Milligramm"),))
    good = fact("Ramipril", ev=((2, "Ramipril fünf Milligramm"),))
    llm = ScriptedLLM([[bad], [good]], {"Ramipril": ["supported"]})
    result = extract_facts(LINES, llm)
    assert [f.evidence[0].quote for f in result.facts] == ["Ramipril fünf Milligramm"]
    assert llm.log.names == ["extract", "retry", "verify", "sweep"]


def test_wrong_assertion_retried_then_rejected_with_reason() -> None:
    fever = fact("Fieber", "present", "symptom", ev=((3, "Fieber"), (4, "Nein")))
    llm = ScriptedLLM([[fever], [fever]], {"Fieber": ["wrong_assertion", "wrong_assertion"]})
    result = extract_facts(LINES, llm)
    assert result.facts == []
    assert len(result.rejected) == 1
    assert "wrong_assertion" in result.rejected[0].reason
    assert result.rounds == 2  # one retry, then stop


def test_finalize_merges_duplicates() -> None:
    a = fact("Metformin", "present", ev=((2, "Ramipril"),))
    b = fact("metformin", "present", ev=((1, "Medikamente"),))
    c = fact("Metformin", "past", ev=((4, "Nein"),))
    facts = finalize([a, b, c])
    assert len(facts) == 2
    assert len(facts[0].evidence) == 2
    contradictions = find_contradictions([a, b, c])
    assert contradictions[0].assertions == ["past", "present"]
    assert contradictions[0].lines == [1, 2, 4]


def test_miscounted_line_is_corrected() -> None:
    lines = {ln.line: ln for ln in LINES}
    fixed, notes = relocate_evidence(fact("Fieber", "absent", "symptom", ev=((3, "Nein"),)), lines)
    assert fixed.evidence[0].line == 4
    assert notes == ["'Nein' moved from line 3 to 4"]
    # Made-up words stay where they are and fail the check.
    fixed, notes = relocate_evidence(fact("Ramipril", ev=((2, "Ramipril zehn mg"),)), lines)
    assert notes == [] and evidence_problems(fixed, lines)


def test_contradiction_survives_verifier_rejecting_one_side() -> None:
    stopped = fact("Metoprolol", "past", ev=((2, "Ramipril"),))
    taking = fact("Metoprolol", "present", ev=((4, "Nein"),))
    llm = ScriptedLLM([[stopped, taking], []], {"Metoprolol": ["wrong_assertion", "supported"]})
    result = extract_facts(LINES, llm)
    assert [c.name for c in result.contradictions] == ["Metoprolol"]


def test_retry_cannot_pad_the_list() -> None:
    fever = fact("Fieber", "present", "symptom", ev=((3, "Fieber"),))
    seen_limits = []

    class Spy(ScriptedLLM):
        def structured(self, name, system, user, schema, max_tokens=4000):
            if name == "retry":
                seen_limits.append(schema.model_json_schema()["properties"]["facts"]["maxItems"])
            return super().structured(name, system, user, schema, max_tokens)

    extract_facts(LINES, Spy([[fever], [fever]], {"Fieber": ["unsupported", "unsupported"]}))
    assert seen_limits == [1]


def test_failed_retry_keeps_verified_facts() -> None:
    from clinic_sidecar.agents.llm import LLMError

    class RetryFails(ScriptedLLM):
        def structured(self, name, system, user, schema, max_tokens=4000):
            if name == "retry":
                raise LLMError("cut off")
            return super().structured(name, system, user, schema, max_tokens)

    fever = fact("Fieber", "present", "symptom", ev=((3, "Fieber"), (4, "Nein")))
    llm = RetryFails([[fact("Ramipril"), fever]], {"Ramipril": ["supported"], "Fieber": ["wrong_assertion"]})
    result = extract_facts(LINES, llm)
    assert [f.name for f in result.facts] == ["Ramipril"]
    assert [r.fact.name for r in result.rejected] == ["Fieber"]
    assert any("retry 1 failed" in line for line in result.log)


# ── Medication sweep ─────────────────────────────────────────────────────────

MED_LINES = LINES + [
    TranscriptLine(line=5, speaker="Companion", text="Und das Spray für die Lunge, das Spiriva."),
    TranscriptLine(line=6, speaker="Patient", text="Gegen Penicillin bin ich allergisch."),
]


def test_sweep_adds_a_missed_medication_after_verification() -> None:
    spiriva = fact("Spiriva", ev=((5, "das Spiriva"),))
    llm = ScriptedLLM([[fact("Ramipril")]], {"Ramipril": ["supported"], "Spiriva": ["supported"]}, sweep=[spiriva])
    result = extract_facts(MED_LINES, llm)
    assert [f.name for f in result.facts] == ["Ramipril", "Spiriva"]
    assert llm.log.names == ["extract", "verify", "sweep", "verify"]
    assert "Ramipril" in llm.last_sweep_prompt  # it is told what is already recorded


def test_sweep_findings_face_the_same_checks() -> None:
    made_up = fact("Penicillin", category="allergy", ev=((6, "Penicillin macht Ausschlag"),))
    rejected_by_verifier = fact("Spiriva", "absent", ev=((5, "das Spiriva"),))
    # Both go back once in the retry, which returns nothing: they stay rejected with their reasons.
    llm = ScriptedLLM(
        [[fact("Ramipril")], []], {"Ramipril": ["supported"], "Spiriva": ["wrong_assertion"]},
        sweep=[made_up, rejected_by_verifier],
    )
    result = extract_facts(MED_LINES, llm)
    assert [f.name for f in result.facts] == ["Ramipril"]
    reasons = {r.fact.name: r.reason for r in result.rejected}
    assert reasons["Penicillin"].startswith("Evidence check")
    assert reasons["Spiriva"].startswith("Verifier")


def test_sweep_does_not_repeat_what_is_recorded() -> None:
    llm = ScriptedLLM([[fact("Ramipril")]], {"Ramipril": ["supported"]}, sweep=[fact("Ramipril")])
    result = extract_facts(MED_LINES, llm)
    assert [f.name for f in result.facts] == ["Ramipril"]
    assert llm.log.names == ["extract", "verify", "sweep"]


def test_a_failed_sweep_keeps_the_record() -> None:
    llm = ScriptedLLM([[fact("Ramipril")]], {"Ramipril": ["supported"]}, sweep=LLMError("timeout"))
    result = extract_facts(MED_LINES, llm)
    assert [f.name for f in result.facts] == ["Ramipril"]
    assert any(line.startswith("sweep failed") for line in result.log)


# The sweep's own plain-code checks, from errors seen in the 3 Dec evaluation run.

SWEEP_LINES = [
    TranscriptLine(line=1, speaker="Doctor", text="Nehmen Sie Blutverdünner, zum Beispiel ASS oder Apixaban?"),
    TranscriptLine(line=2, speaker="Patient", text="Ich nehme ASS hundert Milligramm, aber kein Apixaban."),
    TranscriptLine(line=3, speaker="Doctor", text="Rauchen Sie?"),
    TranscriptLine(line=4, speaker="Patient", text="Ich bin ehemaliger Raucher."),
    TranscriptLine(line=5, speaker="Patient", text="Die kleine weiße Tablette für den Blutdruck, eine am Morgen."),
    TranscriptLine(line=6, speaker="Patient", text="Ramipril fünf Milligramm morgens und Metformin tausend Milligramm."),
]


def test_sweep_drops_invented_drugs_class_names_and_social_history() -> None:
    recorded = [
        fact("ASS", ev=((2, "ASS hundert Milligramm"),)),
        fact("Apixaban", "absent", ev=((2, "kein Apixaban"),)),
        fact("Rauchen", "past", "social", ev=((4, "ehemaliger Raucher"),)),
        fact("Ramipril", ev=((6, "Ramipril fünf Milligramm"),)),
    ]
    sweep = [
        fact("Heparin", "absent", ev=((1, "Nehmen Sie Blutverdünner"),)),  # nobody said Heparin
        fact("Blutverdünner", details="ASS hundert Milligramm", ev=((2, "ASS hundert Milligramm"),)),  # = ASS
        fact("Blutverdünner", "absent", details="Apixaban", ev=((1, "Blutverdünner"), (2, "kein Apixaban"))),
        fact("Rauchen", "past", ev=((4, "ehemaliger Raucher"),)),  # social history, not a drug
        fact("Blutdrucktablette", ev=((5, "weiße Tablette für den Blutdruck"),)),  # described, not named: keep
        fact("Metformin", ev=((6, "Metformin tausend Milligramm"),)),  # on Ramipril's line: keep
    ]
    verdicts = {n: ["supported"] for n in ("Blutdrucktablette", "Metformin", "Apixaban", "Ramipril", "Rauchen", "ASS")}
    llm = ScriptedLLM([recorded], verdicts, sweep=sweep)
    result = extract_facts(SWEEP_LINES, llm)
    names = [(f.category, f.name) for f in result.facts]
    assert ("medication", "Blutdrucktablette") in names and ("medication", "Metformin") in names
    assert not any(n in ("Heparin", "Blutverdünner") for _, n in names)
    assert ("medication", "Rauchen") not in names
    assert llm.log.names.count("verify") == len(recorded) + 2  # dropped proposals never reach the verifier
    dropped = [line for line in result.log if line.startswith("  dropped")]
    assert len(dropped) == 4
    assert any("not named" in d and "Heparin" in d for d in dropped)
    assert any("already recorded as social" in d for d in dropped)
    assert sum("the same drug as the recorded" in d for d in dropped) == 2


def test_named_in_allows_compounds_and_descriptions() -> None:
    from clinic_sidecar.agents.graph import _named_in

    assert _named_in("Spiriva", "Und das Spray für die Lunge, das Spiriva.")
    assert _named_in("Blutdrucktablette", "Die kleine weiße Tablette für den Blutdruck.")
    assert _named_in("Zopiclone", "Ich nehme selbst Zopiclon.")
    assert _named_in("Augentropfen", "Du hast die Augentropfen vergessen.")
    assert not _named_in("Heparin", "Nehmen Sie Blutverdünner, zum Beispiel ASS oder Apixaban?")
    assert not _named_in("Beta-Blocker", "Nehmen Sie Blutverdünner?")
