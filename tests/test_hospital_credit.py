import re
from dataclasses import replace
from decimal import Decimal

import pytest
from test_review import add, line, snapshot, work  # noqa: F401
from test_web import client, form, project  # noqa: F401

from giwrvu.contract import read_contract
from giwrvu.intake import connect
from giwrvu.reports.month import month_report
from giwrvu.review import ReviewError


@pytest.fixture
def adjusted(work):  # noqa: F811
    work.settings = replace(work.settings, credit_mode="modifier_adjusted")
    return work


def modified(review, *modifiers, text="token"):
    key = add(review, text)
    review.change(key, "screening", screening="none")
    for mod in modifiers:
        review.change(
            key, "modifier_add", modifier=mod, line_id=line(review, key)["line_id"]
        )
    return key


def answer(review, key, amount, *, save=False):
    review.change(
        key,
        "hospital_value",
        work_rvu=amount,
        line_id=line(review, key)["line_id"],
        remember="on" if save else "",
    )


def test_credit_is_local_to_line_and_rules_only_match_single_modifiers(adjusted):
    review = adjusted
    first = modified(review, "52")
    assert line(review, first)["wrvu_adjusted"] is None
    assert "needs:manual_value" in line(review, first)["reasons"]
    with pytest.raises(ReviewError):
        review.change(first, "confirm")
    for invalid in ("", "-1", "NaN", "10%", "1e50"):
        with pytest.raises(ReviewError):
            answer(review, first, invalid, save=True)
    answer(review, first, ".375", save=True)
    review.change(first, "confirm")
    before = snapshot(review, first)
    second = modified(review, "52")
    assert Decimal(line(review, second)["wrvu_adjusted"]) == Decimal(".375")
    assert Decimal(line(review, second)["wrvu_full"]) == 2
    answer(review, second, "0.6", save=True)
    assert Decimal(line(review, modified(review, "52"))["wrvu_adjusted"]) == Decimal(
        ".6"
    )
    assert snapshot(review, first) == before
    assert line(review, modified(review, "52", text="snare"))["wrvu_adjusted"] is None
    assert line(review, modified(review, "AS"))["wrvu_adjusted"] is None
    for other in ("62", "26", "TC", "53"):
        combo = modified(review, "52", other)
        assert line(review, combo)["wrvu_adjusted"] is None
        with pytest.raises(ReviewError):
            answer(review, combo, "0", save=True)
        answer(review, combo, "0")
        assert Decimal(line(review, combo)["wrvu_adjusted"]) == 0
        review.change(combo, "confirm")


def test_old_automatic_credit_is_not_a_hospital_answer_and_new_release_uses_snapshot(
    adjusted,
):
    key = modified(adjusted, "82")
    with connect(adjusted.database) as db:
        # Reproduce an older confirmation made before the question existed.
        db.execute("UPDATE cases SET status='confirmed', flag_level='clear'")
        db.execute(
            "UPDATE case_lines SET wrvu_adjusted=wrvu_full, reasons='[]', flag_level='clear'"
        )
        contract = read_contract(db, adjusted.settings)
        report = month_report(db, "2099-01", contract, adjusted.catalog)
        assert report.month.full == 2
        assert report.month.total == 0 and len(report.unvalued) == 1
        assert (
            db.execute("SELECT wrvu_adjusted FROM case_lines").fetchone()[0] == "2.00"
        )
    adjusted.change(key, "reopen")
    with pytest.raises(ReviewError):
        adjusted.change(key, "confirm")
    answer(adjusted, key, "0.875")
    adjusted.change(key, "confirm")
    with connect(adjusted.database) as db:
        db.execute("""INSERT INTO fee_schedule
            SELECT 'SECOND',code,modifier,status,'7',pe_fac,pe_nonfac,mp,global,mult_proc,endo_base
            FROM fee_schedule WHERE release='SAMPLE'""")
        for release, expected in (("SECOND", 7), ("MISSING", 0)):
            new = replace(contract, fee_schedule_release=release)
            report = month_report(db, "2099-01", new, adjusted.catalog)
            assert report.month.full == expected
            assert report.month.total == Decimal("0.875")


def test_credit_prompt_contract_change_and_removing_rule(client, project):  # noqa: F811
    client.post("/add", data=form("token"))
    client.post("/review/1/screening", data={"screening": "none"})

    def post_line(operation, **fields):
        with connect(project[1]) as db:
            line_id = db.execute(
                "SELECT line_id FROM case_lines WHERE case_id=1"
            ).fetchone()[0]
        return client.post("/review/1/" + operation, data=dict(fields, line_id=line_id))

    url = "/review/1/hospital_value"
    assert url not in post_line("modifier_add", modifier="AS").text
    assert post_line("hospital_value", work_rvu="1").status_code == 409
    client.post("/settings/contract", data={"credit_mode": "modifier_adjusted"})
    page = client.get("/review")
    assert url in page.text and 'name="remember"' in page.text
    assert "hospital" in page.text and "Z0002-AS" in page.text
    assert client.post("/review/1/confirm").status_code == 409
    client.post("/settings/contract", data={"credit_mode": "full"})
    assert url not in client.get("/review").text
    assert client.post("/review/1/confirm").is_success
    client.post("/settings/contract", data={"credit_mode": "modifier_adjusted"})
    client.post("/review/1/reopen")
    assert url in client.get("/review").text
    assert post_line("hospital_value", work_rvu="0.875", remember="on").is_success
    assert client.post("/review/1/confirm").is_success
    settings = client.get("/settings").text
    assert "Z0002-AS" in settings and "0.875" in settings
    remove = re.search(r'action="(/settings/hospital-values/\d+/delete)"', settings)
    assert remove and "Z0002-AS" not in client.post(remove[1]).text
    report = client.get("/month?month=2099-01").context["report"]
    assert report.month.total == Decimal("0.875") and report.month.full == 2
    assert not report.unlisted and not report.unvalued
    assert "0.88" in client.post("/review/1/reopen").text
    with connect(project[1]) as db:
        assert (
            db.execute("SELECT wrvu_adjusted FROM case_lines").fetchone()[0] == "0.875"
        )
