"""Synthetic intake and review. No GGUF, GPU or benchmark files needed."""

import csv
import json
from datetime import date
from threading import Event

import pytest
from fastapi.testclient import TestClient
from test_web import form, project  # noqa: F401

from giwrvu import labels
from giwrvu.catalog import load_catalog
from giwrvu.cli import main
from giwrvu.engine.choices import ReviewError
from giwrvu.extract.reader import Reading
from giwrvu.intake import connect, initialize, intake
from giwrvu.privacy import identifiers
from giwrvu.refdata.ncci import load_ptp_edits, load_unit_limits
from giwrvu.review import Review
from giwrvu.settings import load_settings
from giwrvu.web.app import create_app


@pytest.fixture
def work(project):  # noqa: F811
    root, db = project
    # These acceptance and audit examples have a settled screening answer in the note.
    aliases = root / "catalog/aliases.csv"
    aliases.write_text(
        aliases.read_text().replace(
            "colon,colonoscopy,colon_diagnostic,,,",
            "colon,colonoscopy,colon_diagnostic,screening=none,,",
        )
    )
    initialize(db)
    load_ptp_edits([root / "sample/ptp_edits.csv"], db, "2099Q1")
    load_unit_limits(root / "sample/unit_limits.csv", db, "2099Q1")
    return Review(db, load_catalog(root / "catalog"), load_settings(root))


def add(work, text="colonoscopy", context="colon"):
    return intake(
        text,
        1,
        date(2099, 1, 12),
        context,
        database=work.database,
        catalog=work.catalog,
        settings=work.settings,
        accepted=[i.token for i in identifiers(text)],
    ).case_ids[0]


def row(work, key):
    with connect(work.database) as db:
        return db.execute(
            "SELECT * FROM cases JOIN case_readings USING(case_id) WHERE case_id=?",
            (key,),
        ).fetchone()


def deliver(work, key, *ids, **kwargs):
    with connect(work.database) as db:
        labels.receive(
            db, key, Reading(frozenset(ids), **kwargs), "a" * 64, work.catalog
        )


def test_no_model_saves_matcher_and_acceptance(work):
    key = add(work)
    work.change(key, "confirm")
    r = row(work, key)
    assert r["second_reading"] is None and r["model_version"] is None
    assert len(r["matcher_version"]) == 64 and r["reader_state"] == "unavailable"
    assert json.loads(r["first_reading"]) == {
        "Done": ["colon_diagnostic"],
        "Not done": [],
        "Planned": [],
        "History": [],
    }
    assert (r["outcome"], r["tier"]) == ("accepted", "silver")


@pytest.mark.parametrize(
    "decision,expected",
    [("first", "piece"), ("second", "combine"), ("neither", "piece")],
)
def test_suggestions_do_not_code_until_chosen(work, decision, expected):
    key = add(work, "token")
    deliver(work, key, "combine", history=frozenset(["colon_snare"]))
    r = row(work, key)
    assert "needs:readers_disagree" in json.loads(r["reasons"])
    assert json.loads(r["final_actions"])[0]["action_id"] == "piece"
    with pytest.raises(ReviewError):
        work.change(key, "confirm")
    assert work.confirm_clear(key) == 0
    work.change(key, "reader_choice", decision=decision)
    r = row(work, key)
    assert json.loads(r["first_reading"])["Done"] == ["piece"]
    assert json.loads(r["second_reading"])["History"] == ["colon_snare"]
    assert json.loads(r["final_actions"]) == [{"action_id": expected, "source": "read"}]
    assert "needs:readers_disagree" not in r["reasons"]
    assert r["outcome"] == "answered_disagreement" and r["tier"] == "gold"
    if decision == "second":
        assert json.loads(r["removed"]) == ["piece"]
    with connect(work.database) as db:
        assert (
            db.execute("SELECT action_id FROM case_lines WHERE NOT dropped").fetchone()[
                0
            ]
            == expected
        )


def test_second_choice_runs_defaults_but_does_not_use_them_as_gold(work):
    key = add(work, "ercp", "ercp")
    deliver(work, key, "ring", planned=frozenset(["ercp_stone_removal"]))
    work.change(key, "reader_choice", decision="second")
    r = row(work, key)
    assert json.loads(r["second_reading"])["Planned"] == ["ercp_stone_removal"]
    assert labels.written(r) == {"ring"}
    assert {x["action_id"]: x["source"] for x in json.loads(r["final_actions"])} == {
        "ring": "read",
        "ercp_image_interpretation": "default",
    }
    other = add(work, "ercp", "ercp")
    deliver(work, other, not_done=frozenset(["ercp_diagnostic"]))
    work.change(other, "reader_choice", decision="second")
    assert not json.loads(row(work, other)["final_actions"])


def test_plain_exam_hidden_for_agreement(work):
    while True:
        key = add(work, "colonoscopy | token")
        if not labels.sample(key, "audit"):
            break
    before = row(work, key)
    deliver(work, key, "colon_diagnostic", "piece")
    r = row(work, key)
    assert r["reader_state"] == "agreed" and r["reasons"] == before["reasons"]
    assert r["model_version"] == "a" * 64
    assert json.loads(r["second_reading"])["Done"] == ["piece"]


@pytest.mark.parametrize("answer", ["yes", "edit"])
def test_hash_audit_requires_agreement_and_answer(work, answer):
    key = next(i for i in range(1, 500) if labels.sample(i, "audit"))
    assert labels.sample(key, "audit")
    for _ in range(key):
        number = add(work)
    assert key == number
    deliver(work, key, "colon_diagnostic")
    assert "check:reader_audit" in row(work, key)["reasons"]
    with pytest.raises(ReviewError):
        work.change(key, "confirm")
    work.change(key, "reader_audit", decision=answer)
    if answer == "edit":
        work.change(key, "add", action="piece")
    work.change(key, "confirm")
    assert row(work, key)["outcome"] == (
        "audit_confirmed" if answer == "yes" else "audit_corrected"
    )
    assert row(work, key)["tier"] == "gold"


def test_written_alias_holdout_deletion_and_frozen_first(work):
    key = next(i for i in range(1, 200) if labels.sample(i, "holdout"))
    for _ in range(key):
        n = add(work, "token | indigo")
    assert key == n
    work.change(key, "add", action="stamp")
    r = row(work, key)
    assert r["holdout"] == 1 and r["outcome"] == "edited"
    assert {"action_id": "stamp", "source": "manual", "written": False} in json.loads(
        r["final_actions"]
    )
    assert labels.written(r) == {"piece"}
    with pytest.raises(ReviewError):
        work.change(key, "remember_phrase", action="stamp", phrase="indigo")
    work.change(key, "written", action="stamp", decision="yes")
    with pytest.raises(ReviewError):
        work.change(key, "remember_phrase", action="stamp", phrase="other")
    work.change(key, "remember_phrase", action="stamp", phrase="indigo")
    r = row(work, key)
    assert r["holdout"] == 1 and labels.written(r) == {"piece", "stamp"}
    assert json.loads(r["first_reading"])["Done"] == ["piece"]
    second = add(work, "indigo")
    assert json.loads(row(work, second)["first_reading"])["Done"] == ["stamp"]
    assert row(work, second)["matcher_version"] != r["matcher_version"]
    with connect(work.database) as db:
        alias = db.execute("SELECT * FROM personal_aliases").fetchone()
        assert alias["from_holdout"]
    with TestClient(create_app(work.database, root=work.database.parent)) as web:
        assert "indigo" in web.get("/settings?section=coding").text
        assert (
            web.post(f"/settings/aliases/{alias['alias_id']}/delete").status_code == 200
        )
    third = add(work, "indigo")
    assert "stamp" not in row(work, third)["first_reading"]
    work.change(second, "add", action="piece")
    assert labels.written(row(work, second)) == {"stamp"}
    with connect(work.database) as db:
        line = db.execute(
            "SELECT line_id FROM case_lines WHERE case_id=? AND action_id='stamp'",
            (key,),
        ).fetchone()
    work.change(key, "remove", line_id=line[0])
    assert "stamp" in json.loads(row(work, key)["removed"])


def test_export_scans_even_accepted_identifiers_and_excludes_drafts(
    work, tmp_path, capsys
):
    good = add(work)
    deliver(work, good, "piece")
    work.change(good, "reader_choice", decision="first")
    work.change(good, "confirm")
    bad = add(work, "colonoscopy | 12345678")
    work.change(bad, "confirm")
    add(work, "triangle")
    out = tmp_path / "new" / "labels.csv"
    assert main(["export-labels", "--db", str(work.database), "--out", str(out)]) == 0
    output = capsys.readouterr().out
    assert (
        str(bad) in output and "12345678" not in output and "colonoscopy" not in output
    )
    with out.open(encoding="utf-8-sig") as f:
        exported = list(csv.DictReader(f))
    assert len(exported) == 1 and exported[0]["text"] == "colonoscopy"
    assert {
        "procedure_type",
        "first_reading",
        "second_reading",
        "final_actions",
        "outcome",
        "tier",
        "holdout",
        "model_version",
        "matcher_version",
        "alias_from_holdout",
    } <= exported[0].keys()
    assert (
        not {"service_date", "contract", "site", "note", "case_id"} & exported[0].keys()
    )
    assert "2099" not in out.read_text() and "12345678" not in out.read_text()
    assert out.stat().st_mode & 0o077 == 0


class Fake:
    version = "1" * 64

    def __init__(self, answer):
        self.answer = answer
        self.calls = []
        self.wait = Event()

    def read(self, text, context):
        self.calls.append((text, context))
        if self.answer == "slow":
            self.wait.wait(2)
            return Reading(frozenset(["piece"]))
        return self.answer


@pytest.mark.parametrize("answer", ["slow", None, Reading(frozenset(["uncatalogued"]))])
def test_async_timeout_and_unusable_responses(work, answer):
    reader = Fake(answer)
    app = create_app(
        work.database,
        root=work.database.parent,
        second_reader=reader,
        reader_timeout=0.08,
    )
    with TestClient(app) as web:
        web.post("/add", data=form("colonoscopy"))
        app.state.reader.drain()
        r = row(work, 1)
        assert r["reader_state"] == "unavailable" and r["second_reading"] is None
        assert r["flag_level"] == "clear" and not reader.wait.is_set()
        reader.wait.set()
        assert reader.calls == [("colonoscopy", "colon")]
        assert web.post("/review/1/confirm").status_code == 200


def test_web_disagreement_and_accuracy(work):
    app = create_app(
        work.database,
        root=work.database.parent,
        second_reader=Fake(Reading(frozenset(["stamp"]))),
    )
    with TestClient(app) as web:
        web.post("/add", data=form("token"))
        app.state.reader.drain()
        card = web.get("/review").text
        assert all(
            s in card
            for s in (
                "Which is right?",
                "<b>A</b>",
                "<b>B</b>",
                "Neither",
                "Piece",
                "Stamp",
            )
        )
        assert "the AI" not in card
        assert (
            web.post("/review/1/reader_choice", data={"decision": "second"}).status_code
            == 200
        )
        assert web.post("/review/1/screening", data={"screening": "none"}).is_success
        assert web.post("/review/1/confirm").status_code == 200
        page = web.get("/accuracy")
        assert "2099-01" in page.text and "Holdout" in page.text
        with connect(work.database) as db:
            stats = labels.accuracy(db)[0]
        assert stats["second_only"] == 1 and stats["paired"] == 1


def test_split_visits_submit_per_entry_and_previews_never_enqueue(work):
    fake = Fake(None)
    app = create_app(work.database, root=work.database.parent, second_reader=fake)
    with TestClient(app) as web:
        data = {**form("eus shape | ercp removal"), "context": "eus"}
        web.post("/add", data={**data, "action": "preview"})
        assert not fake.calls
        web.post("/add", data=data)
        app.state.reader.drain()
        assert [c for _, c in fake.calls] == ["eus", "ercp"]


def test_disagreement_can_be_parked_but_never_bulk_accepted(work):
    key = add(work)
    deliver(work, key, "piece")
    assert row(work, key)["flag_level"] == "needs"
    work.change(key, "later", reason="later")
    assert row(work, key)["status"] == "review_later"
    with pytest.raises(ReviewError):
        work.change(key, "confirm")


def test_audit_skipped_silver_and_no_early_estimate(work):
    for i in range(1, 500):
        key = add(work)
        if labels.sample(key, "audit"):
            break
    deliver(work, key, "colon_diagnostic")
    work.change(key, "reader_audit", decision="skip")
    r = row(work, key)
    assert r["status"] == "confirmed" and r["outcome"] == "accepted"
    assert r["tier"] == "silver" and r["audit_skipped"]
    with connect(work.database) as db:
        stats = labels.accuracy(db)[0]
        assert stats["skipped"] == 1 and stats["audited"] == 0 and stats["cases"] == 1
        assert labels.estimate([stats]) is None


def test_weighted_estimates_use_paired_prevalence_not_audit_fraction():
    from collections import Counter
    from decimal import Decimal

    month = Counter(
        paired=100, agreed=80, audited=19, audit_right=15, first_only=5, second_only=12
    )
    assert labels.estimate([month]) is None
    month["audited"] = 20
    estimate = labels.estimate([month])
    assert estimate["first"] == Decimal("0.65") and estimate["second"] == Decimal(
        "0.72"
    )


def test_census_counts_needs_by_type(work):
    from io import StringIO

    from giwrvu.reports.coverage import measure

    source = StringIO("sheet,year,text\nColonoscopy,2099,colonoscopy\nERCP,2099,ercp\n")
    report = measure(
        source,
        work.catalog,
        database=work.database,
        release="SAMPLE",
        second_done={"1": ["piece"], "2": ["ercp_diagnostic"]},
    )
    assert report.disagreements == {"colon": 1}
    assert report.flags.total.flags["needs:readers_disagree"] == 1
    assert report.flags.sheets["Colonoscopy"].levels["needs"] == 1


def test_unwritten_addition_cannot_hide_written_exam_or_count_as_error(work):
    key = add(work)
    work.change(key, "add", action="stamp")
    saved = row(work, key)
    assert labels.written(saved) == {"colon_diagnostic"}
    assert json.loads(saved["removed"]) == []
    work.change(key, "written", action="stamp", decision="yes")
    assert labels.written(row(work, key)) == {"stamp"}
    assert not json.loads(row(work, key)["removed"])


def test_context_chosen_later_compares_two_typed_readings(work):
    fake = Fake(Reading(frozenset(["piece"])))
    app = create_app(work.database, root=work.database.parent, second_reader=fake)
    with TestClient(app) as web:
        web.post("/add", data={**form("token"), "context": ""})
        assert not fake.calls
        web.post("/review/1/context", data={"context": "colon"})
        app.state.reader.drain()
        assert fake.calls == [("token", "colon")]
        assert row(work, 1)["reader_state"] == "agreed"


def test_settings_hash_and_no_server_when_missing(work, tmp_path):
    import hashlib

    from giwrvu.extract.local_reader import MODEL

    app = create_app(work.database, root=work.database.parent)
    with TestClient(app) as web:
        assert (
            web.post("/settings/reader", data={"folder": "relative"}).status_code == 400
        )
        web.post("/settings/reader", data={"folder": str(tmp_path)})
        web.post("/add", data=form("token"))
        assert row(work, 1)["reader_state"] == "unavailable"
        (tmp_path / MODEL).write_bytes(b"synthetic")
        web.post("/settings/reader", data={"folder": str(tmp_path)})
        app.state.reader.drain()
        assert (
            hashlib.sha256(b"synthetic").hexdigest()
            in web.get("/settings?section=medicare").text
        )
        web.post("/settings/reader", data={"folder": ""})
        assert (
            hashlib.sha256(b"synthetic").hexdigest()
            not in web.get("/settings?section=medicare").text
        )


def test_no_reader_when_none_and_export_counts_parked(work, tmp_path, capsys):
    key = add(work)
    work.change(key, "later", reason="Ask later")
    add(work)
    out = tmp_path / "labels.csv"
    assert main(["export-labels", "--db", str(work.database), "--out", str(out)]) == 0
    message = capsys.readouterr().out
    assert "1 drafts" in message and "1 parked" in message
    assert not list(csv.DictReader(out.open(encoding="utf-8-sig")))
    assert main(["export-labels", "--db", str(work.database), "--out", str(out)]) == 1


def test_personal_match_is_exact_and_version_independent_of_note(work):
    with connect(work.database) as db:
        db.execute("""INSERT INTO personal_aliases (context,phrase,action_id,from_holdout)
                      VALUES ('colon','indigo','stamp',1)""")
    a, b = intake(
        "indigo\nindigoo",
        1,
        date(2099, 1, 12),
        "colon",
        database=work.database,
        catalog=work.catalog,
        settings=work.settings,
    ).case_ids
    c = add(work, "token")
    assert "stamp" in row(work, a)["first_reading"]
    assert "stamp" not in row(work, b)["first_reading"]
    assert row(work, a)["matcher_version"] == row(work, c)["matcher_version"]
    assert row(work, a)["alias_from_holdout"] and not row(work, b)["alias_from_holdout"]


def test_audit_includes_flagged_cases_and_stays_skipped_after_reopening(work):
    for n in range(1, 500):
        key = add(work, "colonoscopy | hx emr")
        if labels.sample(n, "audit"):
            break
    deliver(work, key, "colon_diagnostic")
    assert row(work, key)["audit"]
    assert "check:history_mention" in row(work, key)["reasons"]
    work.change(key, "reader_audit", decision="skip")
    work.change(key, "reopen")
    work.change(key, "confirm")
    with connect(work.database) as db:
        m = labels.accuracy(db)[0]
        assert m["skipped"] == 1 and m["audited"] == 0 and m["cases"] == 1


@pytest.mark.parametrize("choice", ["yes", "edit", "skip"])
def test_audit_never_downgrades_or_confirms_an_unresolved_need(work, choice):
    while True:
        key = add(work, "colonoscopy | halt")
        if labels.sample(key, "audit"):
            break
    before = row(work, key)
    assert before["flag_level"] == "needs"
    deliver(work, key, *json.loads(before["first_reading"])["Done"])
    selected = row(work, key)
    assert selected["audit"] and selected["flag_level"] == "needs"
    assert {"needs:incomplete_exam", "check:reader_audit"} <= set(
        json.loads(selected["reasons"])
    )
    work.change(key, "reader_audit", decision=choice)
    after = row(work, key)
    assert after["status"] == "draft" and after["flag_level"] == "needs"
    assert after["audit_skipped"] == (choice == "skip")
    with pytest.raises(ReviewError):
        work.change(key, "confirm")


def test_agreement_sampling_is_independent_of_revision(work):
    for _ in range(22):
        key = add(work)
        work.change(key, "later", reason="Review tomorrow")
        deliver(work, key, "colon_diagnostic")
        assert row(work, key)["audit"] == labels.sample(key, "audit")


def test_accuracy_explains_which_agreements_are_sampled(work):
    with TestClient(create_app(work.database, root=work.database.parent)) as web:
        page = web.get("/accuracy").text
        assert "1 in 20" in page and "including flagged cases" in page


def test_disagreement_choosing_unwritten_work_is_not_a_written_match(work):
    key = add(work)
    deliver(work, key, "stamp")
    work.change(key, "reader_choice", decision="neither")
    work.change(key, "add", action="piece")
    work.change(key, "written", action="piece", decision="yes")
    work.change(key, "confirm")
    with connect(work.database) as db:
        m = labels.accuracy(db)[0]
        assert m["neither"] == 1 and m["first_only"] == m["second_only"] == 0
