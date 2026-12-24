"""Only synthetic examples from the physician's M6b-3 specification."""

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.extract.display import displayed
from giwrvu.extract.matcher import Matcher
from giwrvu.reports.review_sheet import _summary

CAT = load_catalog()
MATCHER = Matcher(CAT)


def read(context, text):
    result = MATCHER.match(text, context)
    return result, displayed(result, CAT)


@pytest.mark.parametrize(
    ("context", "text", "done", "history"),
    [
        ("egd", "Barrett esophagus sp RFA", "upper_ablation", ""),
        ("egd", "gastroparesis s/p G-POEM", "gpoem", ""),
        ("colon", "Colonoscopy | sp EMR", "colon_emr", ""),
        ("egd", "EGD with endoflip | sp POEM", "endoflip", "poem"),
        ("colon", "colonoscopy surveillance | sp EMR", "colon_diagnostic", "colon_emr"),
        (
            "ercp",
            "biliary dilation | ERCP | Placement | sp sphincterotomy previously",
            "ercp_stent_place",
            "ercp_sphincterotomy",
        ),
        (
            "ercp",
            "anastomotic stricture s/p balloon dilation and PD stent placement | ERCP | dilated to 8 mm",
            "ercp_dilation ercp_stent_place",
            "",
        ),
        ("egd", "Hx of Zenker, dysphagia | septotomy", "zenker_septotomy", ""),
    ],
)
def test_sp(context, text, done, history):
    raw, p = read(context, text)
    assert p.actions == set(done.split())
    assert p.history == set(history.split())
    assert ("check:history_mention" in raw.flags) == bool(history)
    assert ("check:sp_read_as_done" in raw.flags) == (not history and "Hx" not in text)
    assert not p.history & p.actions
    for key in p.actions:
        assert sum(a.action_id == key for a in raw.actions) == 1


@pytest.mark.parametrize(
    ("context", "text", "done", "negative"),
    [
        ("egd", "EndoFLIP done | no outlet obstruction", "endoflip", ""),
        (
            "egd",
            "hx of esophageal cancer | no Barrett. balloon dilation",
            "upper_dilation_balloon",
            "",
        ),
        ("egd", 'Barrett | Barrx-90 using the "no clean" method', "upper_ablation", ""),
        (
            "egd",
            "esophageal stricture | covered stent placed. Suturing not attempted (close to UES)",
            "upper_stent",
            "endoscopic_suturing",
        ),
        ("eus", "EGD, EUS | no stone", "eus_exam", ""),
        (
            "eus",
            "EGD, EUS | collection not organized to drain",
            "eus_exam",
            "eus_cyst_drainage",
        ),
        ("eus", "GB mass, unable to bx", "eus_exam", "eus_fna"),
        (
            "ercp",
            "chronic pancreatitis | ERCP | Exchange | Sweep | No",
            "ercp_stent_exchange ercp_stone_removal",
            "",
        ),
        ("ercp", "pancreatic cancer | ERCP | Exchange | No", "ercp_stent_exchange", ""),
        (
            "ercp",
            "choledocholithiasis | ERCP | failed cannulation",
            "",
            "ercp_diagnostic",
        ),
    ],
)
def test_boundaries(context, text, done, negative):
    raw, p = read(context, text)
    assert p.actions == set(done.split())
    assert p.not_done == set(negative.split())
    assert ("check:negated_or_attempted" in raw.flags) == (
        negative == "ercp_diagnostic"
    )
    assert not (p.not_done and "check:diagnosis_only" in raw.flags)


def test_planned():
    raw, p = read("colon", "large polyp, EMR done. can discuss FTRD if it recurs")
    assert p.actions == {"colon_emr"}
    assert p.planned == {"full_thickness_resection"}
    assert "check:planned_mention" in raw.flags
    assert [s.split(" — ")[0] for s in _summary(raw, CAT).splitlines()] == [
        "Done",
        "Not done",
        "Planned",
        "History",
    ]
    _, p = read("eus", "ampullary mass | too big -> surgery")
    assert p.actions == {"eus_exam"} and not p.planned


@pytest.mark.parametrize(
    ("context", "text", "done"),
    [
        ("egd", "Lift with EMR", "upper_emr"),
        ("ercp", "liver mass, dilation duct | ERCP | Placement", "ercp_stent_place"),
        (
            "ercp",
            "ERCP | Stent | Balloon | Cholangioscopy",
            "ercp_stent_place ercp_stone_removal ercp_cholangioscopy",
        ),
        ("eus", "pancreatic cyst | EUS | AXIOS", "eus_cyst_drainage"),
        ("eus", "gastric bypass | EUS | LAMS", "edge_access"),
        ("egd", "outlet obstruction | AXIOS", "upper_stent"),
        ("egd", "related | EndoFLIP", "endoflip"),
        ("eus", "EGD, EUS", "eus_exam"),
        ("ercp", "EGD, ERCP", "ercp_diagnostic"),
        ("eus", "EUS with ERCP", "eus_exam ercp_diagnostic"),
    ],
)
def test_specificity(context, text, done):
    assert read(context, text)[1].actions == set(done.split())


@pytest.mark.parametrize(
    ("c", "s", "base", "flag"),
    [
        ("eus", "pancreatic cyst", "eus_exam", True),
        ("eus", "pancreatic cyst | EUS | normal", "eus_exam", False),
        ("colon", "Colonoscopy | GI bleed", "colon_diagnostic", True),
    ],
)
def test_exam_only(c, s, base, flag):
    r, p = read(c, s)
    assert p.actions == {base}
    assert ("check:diagnosis_only" in r.flags) == flag


def coded(text, context="ercp", **options):
    from giwrvu.engine.coding import code_match
    from giwrvu.settings import CodingSettings

    return code_match(
        MATCHER.match(text, context),
        CAT,
        CodingSettings(ercp_image_interpretation_default=False, **options),
    )


@pytest.mark.parametrize(
    "technique", ["savary", "bougie", "savary bougie", "wire guided savary"]
)
def test_one_named_dilation_covers_the_whole_phrase(technique):
    phrase = f"{technique} dilation"
    text = f"EGD with {phrase}"
    raw, reading = read(None, text)
    assert reading.actions == {"upper_dilation_wire"}
    (wire,) = [a for a in raw.actions if a.action_id == "upper_dilation_wire"]
    assert text[slice(*wire.span)] == phrase
    assert not raw.extra and not wire.flags
    assert len(coded(text, "egd").lines) == 1


@pytest.mark.parametrize(
    "steps",
    [
        "savary dilation of a ring and balloon dilation of the pylorus",
        "balloon dilation after savary dilation",
    ],
)
def test_separate_dilations_both_survive(steps):
    raw, reading = read("egd", steps)
    assert reading.actions == {"upper_dilation_wire", "upper_dilation_balloon"}
    assert sum(a.action_id in reading.actions for a in raw.actions) == 2
    assert read("egd", "dilation")[1].actions == {"upper_dilation_balloon"}


@pytest.mark.parametrize("wire", ["Savary", "bougie"])
@pytest.mark.parametrize(
    "words",
    [
        "dilation, {wire} 15 mm",
        "{wire} 15 mm, dilation",
        "dilation of a stricture with {wire}",
        "{wire} with dilation of a stricture",
        "esophageal dilation using {wire} dilators over a wire",
        "{wire} dilators over a wire for esophageal dilation",
        "esophageal dilation and {wire} dilation of the esophagus",
        "{wire} dilation of the esophagus and esophageal dilation",
        "dilation of the pylorus, {wire}",
        "{wire}, dilation of the pylorus",
    ],
)
def test_one_wire_dilation_across_phrases(wire, words):
    text = "EGD with " + words.format(wire=wire)
    raw, reading = read(None, text)
    assert reading.actions == {"upper_dilation_wire"}
    assert not raw.unmapped and not raw.not_coded and not raw.extra
    (action,) = [a for a in raw.actions if a.action_id in reading.actions]
    if "dilators" in text:
        assert "dilators" in text[slice(*action.span)]
    if "15 mm" in text:
        assert [s.text for s in action.size_notes] == ["15 mm"]
    assert len(coded(text, "egd").lines) == 1


@pytest.mark.parametrize(
    "steps",
    [
        "dilation, wire-guided dilation, esophageal dilation",
        "esophageal dilation, dilation, Savary",
    ],
)
def test_repeated_generic_mentions_stay_linked_to_one_wire_action(steps):
    raw, reading = read("egd", steps)
    assert reading.actions == {"upper_dilation_wire"}
    (wire,) = [a for a in raw.actions if a.action_id in reading.actions]
    assert {steps[slice(*m.span)] for m in wire.markers} == {
        "dilation",
        "esophageal dilation",
    }


@pytest.mark.parametrize("wire", ["Savary", "bougie"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("joiner", [" and ", " then ", " after "])
def test_different_sites_require_the_missing_technique(wire, reverse, joiner):
    steps = [f"{wire} dilation of an esophageal ring", "dilation of the pylorus"]
    text = "EGD with " + joiner.join(steps[::-1] if reverse else steps)
    raw, reading = read(None, text)
    assert reading.actions == {"upper_dilation_wire", "upper_dilation_balloon"}
    (question,) = [a for a in raw.actions if "needs:dilation_technique" in a.flags]
    assert question.action_id == "upper_dilation_balloon"
    assert text[slice(*question.span)] == "dilation of the pylorus"
    case = coded(text, "egd")
    assert len(case.lines) == 2
    assert case.level == "needs" and "needs:dilation_technique" in case.flags


@pytest.mark.parametrize("wire", ["Savary", "bougie"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "named",
    [
        "balloon dilation",
        "TTS dilation",
        "CRE balloon dilation",
        "CRE dilation",
        "through the scope dilation",
        "pneumatic dilation",
        "dilation with balloon",
        "dilation of the pylorus with a balloon",
        "dilation of the pylorus using a balloon",
        "dilation, balloon",
        "dilation using TTS",
        "dilation using CRE",
        "dilation with pneumatic balloon",
        "dilation through the scope",
    ],
)
def test_explicit_balloon_is_separate_from_wire(wire, reverse, named):
    steps = [f"{wire} dilation", named]
    text = "EGD with " + " and ".join(steps[::-1] if reverse else steps)
    raw, reading = read(None, text)
    balloon = (
        "upper_dilation_balloon_large"
        if "pneumatic" in named
        else "upper_dilation_balloon"
    )
    assert reading.actions == {"upper_dilation_wire", balloon}
    assert "needs:dilation_technique" not in raw.flags
    assert len(coded(text, "egd").lines) == 2


@pytest.mark.parametrize("wire", ["Savary", "bougie"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "other,group",
    [
        ("{wire} not used", "not_done"),
        ("{wire} dilators were not used", "not_done"),
        ("{wire} not done", "not_done"),
        ("no {wire}", "not_done"),
        ("{wire} planned", "planned"),
        ("prior {wire}", "history"),
    ],
)
def test_only_a_performed_wire_technique_can_explain_a_dilation(
    wire, reverse, other, group
):
    steps = ["esophageal dilation done", other.format(wire=wire)]
    joiner = " | " if group == "history" else ", "
    text = "EGD with " + joiner.join(steps[::-1] if reverse else steps)
    _, reading = read(None, text)
    assert reading.actions == {"upper_dilation_balloon"}
    assert getattr(reading, group) == {"upper_dilation_wire"}
    (line,) = coded(text, "egd").lines
    assert line.action_ids[0] == "upper_dilation_balloon"


@pytest.mark.parametrize("wire", ["Savary", "bougie"])
@pytest.mark.parametrize(
    "words", ["{wire} planned, dilation", "dilation, {wire} planned"]
)
def test_planned_technique_stays_in_its_clause(wire, words):
    _, reading = read("egd", words.format(wire=wire))
    assert reading.actions == {"upper_dilation_balloon"}
    assert reading.planned == {"upper_dilation_wire"}


@pytest.mark.parametrize(
    "phrase,duct",
    [
        ("biliary stent removal", "biliary"),
        ("plastic stent removal", None),
        ("pancreatic stent removal", "pancreatic"),
        ("removal of biliary stent", "biliary"),
        ("removal of plastic stent", None),
        ("stents removed", None),
        ("removal of a pancreatic duct stent", "pancreatic"),
        ("removal of a bile duct stent", "biliary"),
        ("removal of a prophylactic PD stent", "pancreatic"),
        ("FCSEMS stent removed", None),
    ],
)
def test_stent_removal_is_one_action_with_its_duct(phrase, duct):
    text = f"ERCP with {phrase}"
    raw, reading = read(None, text)
    assert reading.actions == {"ercp_stent_removal"}
    (removal,) = [a for a in raw.actions if a.action_id == "ercp_stent_removal"]
    assert removal.attrs.get("duct") == duct
    assert text[slice(*removal.span)] == phrase
    assert "check:count_and_duct" not in raw.flags


@pytest.mark.parametrize(
    "text,removed,placed",
    [
        ("ERCP with biliary stent removal and metal stent placement", "biliary", None),
        (
            "ERCP, old plastic stent removed, new metal stent placed in the bile duct",
            None,
            "biliary",
        ),
        (
            "ERCP with pancreatic stent removal and biliary stent placement",
            "pancreatic",
            "biliary",
        ),
        (
            "ERCP with biliary stent removal and biliary stent placement",
            "biliary",
            "biliary",
        ),
    ],
)
def test_stent_removal_keeps_a_separate_placement_and_exchange_check(
    text, removed, placed
):
    raw, reading = read(None, text)
    assert not raw.extra
    assert [
        (a.action_id, a.attrs.get("duct"))
        for a in raw.actions
        if a.action_id in reading.actions
    ] == [
        ("ercp_stent_removal", removed),
        ("ercp_stent_place", placed),
    ]
    case = coded(text, ercp_sweep_default=False)
    assert [line.action_ids[0] for line in case.lines] == [
        "ercp_stent_removal",
        "ercp_stent_place",
    ]
    assert "check:removal_plus_placement" in case.flags
    assert ("check:possible_exchange" in case.flags) == (removed == placed)


@pytest.mark.parametrize(
    "steps,duct",
    [
        ("removal of stones and placement of a biliary stent", "biliary"),
        ("biliary stent, removal of sludge", "biliary"),
        ("plastic stent placement after stone removal", None),
        ("stone removal and biliary stent", "biliary"),
    ],
)
def test_material_removal_does_not_take_out_a_stent(steps, duct):
    raw, reading = read(None, f"ERCP with {steps}")
    assert reading.actions == {"ercp_stone_removal", "ercp_stent_place"}
    (placed,) = [a for a in raw.actions if a.action_id == "ercp_stent_place"]
    assert placed.attrs.get("duct") == duct
    (sweep,) = [a for a in raw.actions if a.action_id == "ercp_stone_removal"]
    assert sweep.attrs["debris_found"] is True


@pytest.mark.parametrize(
    "steps",
    [
        "duodenal stent removal",
        "removal of esophageal stent",
        "stents removed",
        "removal of a fully covered stent",
        "WallFlex stent removed",
        "removal of an Agile stent",
        "Hanaro stent removal",
    ],
)
def test_upper_stent_removal_uses_the_existing_retrieval_action(steps):
    assert read("egd", steps)[1].actions == {"upper_foreign_body"}


@pytest.mark.parametrize(
    "phrase",
    [
        "LAMS stent removal",
        "removal of an AXIOS stent",
        "anastomotic LAMS stent removed",
    ],
)
def test_named_device_removal_keeps_its_specific_upper_action(phrase):
    assert read("egd", phrase)[1].actions == {"transmural_stent_removal"}


def test_upper_stent_removal_and_new_placement_are_separate():
    steps = "esophageal stent removal and new esophageal stent placement"
    assert read("egd", steps)[1].actions == {"upper_foreign_body", "upper_stent"}
    assert read("egd", "cystgastro stent removal")[1].actions == {
        "transmural_stent_removal"
    }


@pytest.mark.parametrize("prefix", ["a", "an old"])
def test_specific_removal_keeps_its_catalog_choice(prefix):
    raw, reading = read("egd", f"removal of {prefix} biliary stent")
    expected, original = read("egd", "biliary stent removal")
    assert reading == original
    assert raw.flags == expected.flags


def test_eus_removal_keeps_the_existing_action_for_the_named_device():
    assert (
        read("eus", "cystgastro stent removal")[1]
        == read("eus", "cystgastro removal")[1]
    )


def test_removal_stays_in_its_own_time_and_does_not_cancel_a_placement():
    raw, reading = read("ercp", "prior plastic stent removal | metal stent placement")
    assert reading.history == {"ercp_stent_removal"}
    assert reading.actions == {"ercp_stent_place"}
    assert not raw.unmapped
    _, reading = read("ercp", "no pancreatic stent removal | biliary stent")
    assert reading.not_done == {"ercp_stent_removal"}
    assert reading.actions == {"ercp_stent_place"}


@pytest.mark.parametrize(
    "context,exam,phrase",
    [
        ("colon", "Colonoscopy", "colon stent removal"),
        ("colon", "Colonoscopy", "removal of a colon stent"),
        ("colon", "Colonoscopy", "stents removed"),
        ("colon", "Colonoscopy", "WallFlex stent removal"),
        ("colon", "Colonoscopy", "removal of an uncovered WallFlex stent"),
        ("colon", "Colonoscopy", "WallFlex removed"),
        ("sig", "Flexible sigmoidoscopy", "stent removal"),
        ("eus", "EUS", "stent removal"),
        ("eus", "EUS", "duodenal stent removal"),
        ("eus", "EUS", "enteral stent removal"),
        ("eus", "EUS", "removal of an AXIOS stent"),
        ("eus", "EUS", "LAMS stent removed"),
        ("eus", "EUS", "cystgastrostomy stent removal"),
        ("eus", "EUS", "hepaticogastro stent removal"),
        ("ercp", "ERCP", "removal of cystgastro stent"),
        ("ercp", "ERCP", "cystgastrostomy stent removal"),
        ("ercp", "ERCP", "LAMS removal"),
        ("ercp", "ERCP", "AXIOS removal"),
        ("ercp", "ERCP", "hepaticogastro stent removal"),
        ("egd", "EGD", "hepaticogastric stent removal"),
        ("egd", "EGD", "GJ stent removed"),
    ],
)
def test_unsupported_stent_removal_needs_a_decision_even_with_an_explicit_exam(
    context, exam, phrase
):
    from giwrvu.extract.phrases import BASE

    case = coded(
        f"{exam} with {phrase}",
        context,
        ercp_sweep_default=False,
        ercp_sphincterotomy_default=False,
    )
    assert [gap.text for gap in case.unmapped] == [phrase]
    assert "needs:unmapped" in case.flags
    assert all(line.action_ids == [BASE[context]] for line in case.lines)


def test_unmatched_removal_leaves_a_separate_colon_placement_alone():
    raw, reading = read(
        "colon", "uncovered stent removal and new colon stent placement"
    )
    assert [gap.text for gap in raw.unmapped] == ["uncovered stent removal"]
    assert reading.actions == {"colon_stent"}
    assert sum(a.action_id == "colon_stent" for a in raw.actions) == 1


@pytest.mark.parametrize(
    "phrase,action,status",
    [
        ("biopsies", "sig_biopsy", "unsourced"),
        ("banding", "sig_banding", "sheet"),
        ("hemorrhoid banding", "sig_banding", "sheet"),
        ("tattoo", "sig_submucosal_injection", "unsourced"),
    ],
)
def test_sig_wording_uses_existing_actions_and_review_status(phrase, action, status):
    raw, reading = read(None, f"Flexible sigmoidoscopy with {phrase}")
    assert reading.actions == {action}
    assert not raw.extra and not raw.not_coded
    assert CAT.actions[action][0].status == status
    assert ("check:unreviewed" in coded(phrase, "sig").flags) == (status == "unsourced")


def test_shared_banding_word_requires_context_and_is_no_longer_exclusive_to_egd():
    assert "needs:procedure_type" in read(None, "banding")[0].flags
    assert read(None, "hemorrhoid banding")[1].actions == {"sig_banding"}
    assert read("egd", "banding")[1].actions == {"upper_variceal_banding"}
    assert read("eus", "banding")[1].actions == {"eus_exam"}


@pytest.mark.parametrize(
    "marker",
    [
        "unable to bx",
        "no bx",
        "bx not performed",
        "bx deferred",
        "not suitable for bx",
        "not a good window for bx",
        "attempted bx",
        "failed bx",
        "unsuccessful bx",
        "could not complete bx",
        "aborted bx",
    ],
)
def test_no_provisional(marker):
    result = coded("GB mass, " + marker, "eus")
    assert [line.action_ids[0] for line in result.lines] == ["eus_exam"]
    assert not result.dropped
    assert ("check:attempted" in result.flags) == marker.startswith(
        ("attempted", "failed", "unsuccessful", "could", "aborted")
    )
    assert "check:negated_or_attempted" not in result.flags


def test_defaults():
    result = coded("ERCP")
    assert {l.action_ids[0] for l in result.lines} == {
        "ercp_stone_removal",
        "ercp_sphincterotomy",
    }
    for line in result.lines:
        assert not line.flags
        assert any(r.message == "Added by your default" for r in line.reasons)
        assert any("sludge" in r.message for r in line.reasons)
    assert read("ercp", "ERCP")[1].actions == {"ercp_diagnostic"}
    assert [
        l.action_ids[0]
        for l in coded(
            "ERCP", ercp_sweep_default=False, ercp_sphincterotomy_default=False
        ).lines
    ] == ["ercp_diagnostic"]
    for prefix in ["hx of ERCP", "stent in place", "Exchange", "Removal"]:
        assert "ercp_sphincterotomy" not in {
            a.action_id for a in coded("ERCP | " + prefix).actions
        }
    assert any(
        d.line.action_ids[0] == "ercp_sphincterotomy"
        for d in coded("ERCP | Placement").dropped
    )
    assert "ercp_stone_removal" not in {
        a.action_id for a in coded("ERCP | no stone").actions
    }
    for failed in ["failed cannulation", "aborted"]:
        assert not any(
            r.key == "saved_default"
            for l in coded("ERCP | " + failed).lines
            for r in l.reasons
        )


@pytest.mark.parametrize(
    ("text", "count"), [("EGD, EUS", 1), ("EGD, ERCP", 1), ("EUS with ERCP", 2)]
)
def test_entries(text, count):
    from giwrvu.intake import _read_cases

    cases = list(_read_cases(MATCHER, text, None, []))
    assert len(cases) == count
    assert all("upper_diagnostic" not in displayed(m, CAT).actions for _, m in cases)


def test_egd_biopsy_survives_combination():
    for second, base in [("EUS", "eus_exam"), ("ERCP", "ercp_diagnostic")]:
        assert read(None, "EGD with biopsy and " + second)[1].actions == {
            "upper_biopsy",
            base,
        }
        result, p = read(None, "EGD with " + second)
        assert p.actions == {base}
        assert "check:diagnosis_only" not in result.flags


@pytest.mark.parametrize(
    ("c", "text", "name"),
    [
        ("egd", "outlet obstruction | LAMS", "upper_stent"),
        ("eus", "gastric bypass | AXIOS", "edge_access"),
        ("eus", "pancreatic cyst | LAMS", "eus_cyst_drainage"),
        ("ercp", "dilation balloon", "ercp_dilation"),
        ("ercp", "balloon 8 mm", "ercp_dilation"),
    ],
)
def test_device(c, text, name):
    assert read(c, text)[1].actions == {name}


def test_review_decisions(tmp_path):
    import json

    from giwrvu.intake import connect, intake
    from giwrvu.review import Review
    from giwrvu.settings import load_settings

    db = tmp_path / "log.db"
    settings = load_settings(example=True)
    service = Review(db, CAT, settings)

    def add(text, c):
        return intake(
            text, 1, "2099-01-12", c, database=db, catalog=CAT, settings=settings
        ).case_ids[0]

    def snapshot(i):
        with connect(db) as conn:
            row = conn.execute("SELECT * FROM cases WHERE case_id=?", (i,)).fetchone()
            lines = conn.execute(
                "SELECT action_id,modifiers FROM case_lines WHERE NOT dropped AND case_id=?",
                (i,),
            ).fetchall()
        return json.loads(row["details"]), json.loads(row["reasons"]), dict(lines)

    text = "Colonoscopy | sp EMR"
    i = add(text, "colon")
    actions, flags, _ = snapshot(i)
    assert "check:sp_read_as_done" in flags
    service.change(i, "sp_always", source=next(a["source"] for a in actions if a["sp"]))
    assert "check:sp_read_as_done" not in snapshot(i)[1]
    assert "check:sp_read_as_done" not in snapshot(add(text, "colon"))[1]
    for decision in ("yes", "no"):
        i = add("GB mass, attempted bx", "eus")
        actions, flags, lines = snapshot(i)
        assert "check:attempted" in flags and set(lines) == {"eus_exam"}
        service.change(
            i,
            "attempt",
            source=next(a["source"] for a in actions if a["attempt"]),
            decision=decision,
        )
        _, flags, lines = snapshot(i)
        assert "check:attempted" not in flags
        if decision == "no":
            assert set(lines) == {"eus_exam"}
        else:
            assert "53" in json.loads(lines["eus_fna"])


@pytest.mark.parametrize(
    "text", ["injection with EMR", "Lift with EMR", "EMR with injection"]
)
def test_lift_has_evidence_but_no_question(text):
    result, p = read("egd", text)
    assert p.actions == {"upper_emr"}
    assert not result.flags
    assert any(a.action_id == "_included" for a in result.actions)


def test_attempt_scope_and_whole_exam():
    raw, p = read("colon", "Colonoscopy | aborted EMR")
    assert p.actions == {"colon_diagnostic"} and p.not_done == {"colon_emr"}
    assert "needs:incomplete_exam" not in raw.flags and "check:attempted" in raw.flags
    raw, p = read("colon", "Colonoscopy | aborted")
    assert not p.actions and p.not_done == {"colon_diagnostic"}
    assert "needs:incomplete_exam" in raw.flags


@pytest.mark.parametrize(
    "marker",
    [
        "plan for",
        "will need",
        "consider",
        "referred for",
        "can discuss",
        "->",
        "planned",
    ],
)
def test_planned_scopes(marker):
    raw, p = read("colon", f"large polyp, EMR done. {marker} FTRD if it recurs")
    assert p.actions == {"colon_emr"} and p.planned == {"full_thickness_resection"}
    assert "check:planned_mention" in raw.flags


def test_done_exam_is_not_a_planned_step():
    raw, p = read("eus", "EUS bx planned")
    assert p.actions == {"eus_exam"} and p.planned == {"eus_fna"}
    assert "check:planned_mention" in raw.flags


def test_separate_duct_finding_and_procedure():
    assert read("ercp", "ERCP | stent in place")[1].actions == {"ercp_diagnostic"}
    assert read("ercp", "ERCP | Balloon with dilation")[1].actions == {"ercp_dilation"}
    assert read("ercp", "ERCP | Balloon | dilation")[1].actions == {
        "ercp_dilation",
        "ercp_stone_removal",
    }


def test_two_entries_keep_their_types_on_replay(tmp_path):
    from giwrvu.intake import connect, intake
    from giwrvu.review import Review
    from giwrvu.settings import load_settings

    db = tmp_path / "log.db"
    settings = load_settings(example=True)
    service = Review(db, CAT, settings)
    one, two = intake(
        "EUS with ERCP",
        1,
        "2099-01-12",
        "eus",
        database=db,
        catalog=CAT,
        settings=settings,
    ).case_ids
    service.change(two, "add", action="ercp_stent_place")
    with connect(db) as conn:
        assert dict(conn.execute("SELECT case_id,family FROM cases")) == {
            one: "eus",
            two: "ercp",
        }
    assert read("eus", "EGD with biopsy and EUS")[1].actions == {
        "upper_biopsy",
        "eus_exam",
    }


def test_failed_cannulation_aliases_preserve_the_incomplete_exam():
    # Exercise the supplied wording for the same failed-cannulation example.
    for alias in CAT.aliases:
        if (
            alias.context == "ercp"
            and alias.action_id == "_incomplete"
            and any(
                word.startswith(("cannulat", "canulat"))
                for word in alias.pattern.split()
            )
        ):
            text = "choledocholithiasis | ERCP | failed cannulation".replace(
                "failed cannulation", alias.pattern
            )
            r, p = read("ercp", text)
            assert not p.actions and p.not_done == {"ercp_diagnostic"}
            assert "needs:incomplete_exam" in r.flags
            assert [l.action_ids[0] for l in coded(text).lines] == ["ercp_diagnostic"]
