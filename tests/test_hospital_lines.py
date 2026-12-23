"""Synthetic hospital CSVs only. Rows outside the mapping never enter SQLite."""

import json
from pathlib import Path

import pytest

from giwrvu.intake import connect, initialize
from giwrvu.refdata.fee_schedule import load_fee_schedule
from giwrvu.reports.hospital_csv import import_lines

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "sample"
CSV = (SAMPLE / "hospital_lines.csv").read_text()
COLUMNS = {
    "service_date": "Service date",
    "code": "Code",
    "modifiers": "Modifiers",
    "units": "Units",
    "wrvu": "Work value",
    "site": "Site",
    "claim_submitted": "Claim submitted",
    "claim_posted": "Claim posted",
    "payment_posted": "Payment posted",
}


@pytest.fixture
def log(tmp_path):
    database = tmp_path / "log.db"
    load_fee_schedule(SAMPLE / "fee_schedule.csv", database, "SAMPLE")
    initialize(database)
    initialize(database)
    with connect(database) as db:
        yield db


def test_mapping_discards_unmapped_and_identifier_values_before_storage(log):
    result = import_lines(log, "\ufeff" + CSV, COLUMNS, "day")
    assert result.count == 4 and result.dropped == ["Account number", "Extra"]
    lines = log.execute("SELECT * FROM hospital_lines").fetchall()
    assert {r["import_id"] for r in lines} == {result.import_id}
    assert lines[2]["billed_code"] == "Z0004" and lines[2]["units"] == 2
    assert json.loads(lines[2]["modifiers"]) == ["XS"]
    assert lines[2]["site"] == "Sample" and lines[2]["wrvu"] == "8.00"
    dump = "\n".join(log.iterdump())
    for private in ("88888", "discard-", "Account number", "Extra"):
        assert private not in dump


@pytest.mark.parametrize(
    "header",
    [
        "Account number",
        "ACCT#",
        "patientName",
        "first_name",
        "Last Name",
        "Name",
        "MRN",
        "MR #",
        "Record No.",
        "medicalRecordID",
        "DoB",
        "Birth_Date",
        "Date of Birth",
        "Pt ID",
        "id",
        "MemberID",
        "Client Identifier",
        "SSN",
        "Encounter ID",
        "Pt. Num",
    ],
)
def test_refuse_mapping_even_when_values_are_innocuous(log, header):
    csv = CSV.replace("Account number", "Unused").replace("Site", header)
    with pytest.raises(ValueError, match="identifier"):
        import_lines(log, csv, {**COLUMNS, "site": header}, "day")
    assert not log.execute("SELECT 1 FROM hospital_imports").fetchone()


@pytest.mark.parametrize(
    "bad",
    [
        CSV.replace("Z0004", "secret-value"),
        CSV.replace("Z0004,XS,2", "Z0004,XS,0"),
        CSV.replace("8.00", "NaN"),
        CSV.replace("2099-01-04", "2099-02-31"),
        CSV.replace("Sample", "12345678"),
        CSV.replace("Extra", "Site"),
        CSV.replace("discard-four", "discard-four,other"),
        CSV.splitlines()[0],
    ],
)
def test_bad_rows_are_atomic_and_errors_do_not_echo_cells(log, bad):
    with pytest.raises(ValueError) as caught:
        import_lines(log, bad, COLUMNS, "day")
    assert "secret-value" not in str(caught.value) and "12345678" not in str(
        caught.value
    )
    assert not log.execute("SELECT 1 FROM hospital_lines").fetchone()
    assert not log.execute("SELECT 1 FROM hospital_imports").fetchone()


def test_mappings_are_explicit_unique_and_restricted(log):
    for field, header in [
        ("code", ""),
        ("wrvu", "Site"),
        ("units", "absent"),
        ("other", "Extra"),
    ]:
        with pytest.raises(ValueError):
            import_lines(log, CSV, {**COLUMNS, field: header}, "day")


@pytest.mark.parametrize(
    "precision,service,posted",
    [
        ("day", "2099-01-02", "2099-02-02"),
        ("month", "2099-01", "2099-02"),
        ("year", "2099", "2099"),
    ],
)
def test_keep_only_mapped_dates_at_configured_precision(
    log, precision, service, posted
):
    result = import_lines(log, CSV, {**COLUMNS, "claim_submitted": ""}, precision)
    row = log.execute("SELECT * FROM hospital_lines ORDER BY line_id").fetchone()
    assert row["service_date"] == service and row["claim_posted"] == posted
    assert row["claim_submitted"] is row["payment_posted"] is None
    assert "Claim submitted" in result.dropped


def add_case(
    db,
    day,
    code,
    amount,
    *,
    adjusted=None,
    status="confirmed",
    units=1,
    modifiers=(),
    dropped=False,
):
    case = db.execute(
        """INSERT INTO cases(service_date,site_id,raw_text,status,flag_level,release,credit_mode)
           VALUES (?,1,'hidden shape',?,'clear','SAMPLE','full')""",
        (day, status),
    ).lastrowid
    db.execute(
        """INSERT INTO case_lines(
            case_id,code,modifiers,units,wrvu_full,wrvu_adjusted,release,
            origin,action_id,label,flag_level,dropped,drop_reason)
           VALUES (?,?,?,?,?,?,'SAMPLE','edited','test','shape','clear',?,?)""",
        (
            case,
            code,
            json.dumps(modifiers),
            units,
            amount,
            adjusted or amount,
            dropped,
            "example" if dropped else None,
        ),
    )
    return case


def test_four_discrepancies_use_only_confirmed_active_lines_and_selected_credit(log):
    from giwrvu.contract import Contract
    from giwrvu.reports.hospital_lines import discrepancies

    add_case(log, "2099-01-01", "Z0001", "1.00")
    add_case(log, "2099-01-02", "Z0002", "2.00", status="draft")
    add_case(log, "2099-01-02", "Z0002", "2.00", status="review_later")
    add_case(log, "2099-01-02", "Z0002", "2.00", dropped=True)
    add_case(log, "2099-01-03", "Z0002", "2.00")
    add_case(log, "2099-01-04", "Z0004", "4.00", adjusted="2.00")
    add_case(log, "2099-01-05", "Z0001", "1.00")
    add_case(log, "2099-02-01", "Z0001", "1.00")
    contract = Contract(fee_schedule_release="SAMPLE", credit_mode="modifier_adjusted")
    assert discrepancies(log, "2099-01", contract) is None
    import_lines(log, CSV, COLUMNS, "day")
    latest = import_lines(log, CSV, COLUMNS, "day")
    result = discrepancies(log, "2099-01", contract)
    assert result.import_id == latest.import_id and result.total_lines == 4
    assert result.matched == 1
    assert [group.effect for group in result.groups] == [-2, 1, -1, -6]
    hospital, local, different, changed = [
        item for group in result.groups for item in group.items
    ]
    assert hospital.local is None and hospital.hospital.code == "Z0002"
    assert local.hospital is None and local.local.code == "Z0001"
    assert different.local.code == "Z0002" and different.hospital.code == "Z0003"
    assert changed.hospital.units == 2 and changed.hospital.modifiers == ("XS",)
    assert changed.local.amount == 2
    assert "hidden shape" not in repr(result)


def test_repeated_codes_match_exact_rows_first_regardless_of_modifier_order(log):
    from giwrvu.contract import Contract
    from giwrvu.reports.hospital_lines import discrepancies

    data = CSV.splitlines()
    extra = data[3].replace(",XS,", ',"XS,59",')
    import_lines(log, "\n".join([data[0], data[3], extra]), COLUMNS, "day")
    add_case(log, "2099-01-04", "Z0004", "8", units=2, modifiers=("59", "XS"))
    add_case(log, "2099-01-04", "Z0004", "8", units=2)
    add_case(log, "2099-01-06", "Z0010", None)
    result = discrepancies(log, "2099-01", Contract(fee_schedule_release="SAMPLE"))
    assert result.matched == 1
    assert [len(g.items) for g in result.groups] == [0, 1, 0, 1]
    assert result.groups[-1].items[0].hospital.modifiers == ("XS",)
    assert result.groups[-1].effect == 0
    assert result.groups[1].effect is None


def test_different_units_alone_and_different_code_share_a_day(log):
    from giwrvu.contract import Contract
    from giwrvu.reports.hospital_lines import discrepancies

    import_lines(
        log, CSV.replace("2099-01-03,Z0003", "2099-01-02,Z0003"), COLUMNS, "day"
    )
    add_case(log, "2099-01-02", "Z0001", "1")
    add_case(log, "2099-01-02", "Z0003", "6", units=2)
    result = discrepancies(log, "2099-01", Contract(fee_schedule_release="SAMPLE"))
    assert result.groups[2].items[0].hospital.code == "Z0002"
    assert result.groups[3].items[0].hospital.code == "Z0003"
    assert result.groups[3].effect == 3


@pytest.mark.parametrize("precision", ["day", "month"])
def test_selected_credit_date_moves_matched_case_once_and_keeps_unmatched_visible(
    log, precision
):
    from giwrvu.catalog import load_catalog
    from giwrvu.contract import available_bases, read_contract, save_contract
    from giwrvu.reports.month import month_report
    from giwrvu.settings import load_settings

    catalog = load_catalog(SAMPLE / "catalog")
    settings = load_settings(ROOT, example=True)
    day = "2099-01-02" if precision == "day" else "2099-01"
    add_case(log, day, "Z0002", "2")
    add_case(log, day, "Z0009", "0.50")
    add_case(log, day, "Z0003", "3", status="draft")
    assert available_bases(log) == {"service_date"}
    import_lines(log, CSV, COLUMNS, precision)
    assert available_bases(log) == {"service_date", "claim_posted", "claim_submitted"}
    with pytest.raises(ValueError):
        save_contract(log, settings, {"credit_date_basis": "payment_posted"})
    contract = save_contract(
        log, settings, {"credit_date_basis": "claim_posted", "start_month": "2"}
    )
    assert contract == read_contract(log, settings)
    jan = month_report(log, "2099-01", contract, catalog)
    feb = month_report(log, "2099-02", contract, catalog)
    assert jan.month.case_count == 1 and str(jan.month.cases) == "0.50"
    assert (
        len(jan.fallback_lines) == 1 and not feb.fallback_lines and len(jan.drafts) == 1
    )
    assert feb.month.case_count == 1 and feb.ytd.cases == feb.month.cases == 2
    assert feb.by_type[0].current.cases == 1 and feb.top[0].code == "Z0002"
    assert (
        log.execute("SELECT service_date FROM cases WHERE case_id=1").fetchone()[0]
        == day
    )
    original = save_contract(log, settings, {"credit_date_basis": "service_date"})
    assert month_report(log, "2099-01", original, catalog).month.case_count == 2


def split_case(db):
    # Force repricing so an erroneous per-month recalculation would give 2 + 4, not 1 + 4.
    key = add_case(db, "2099-01-02", "Z0002", "2")
    second = add_case(db, "2099-01-02", "Z0004", "4")
    db.execute(
        "UPDATE case_lines SET case_id=?,wrvu_adjusted=NULL WHERE case_id IN (?,?)",
        (key, key, second),
    )
    db.execute("DELETE FROM cases WHERE case_id=?", (second,))
    return key


@pytest.mark.parametrize("start_month", [1, 2])
def test_split_case_preserves_adjustments_and_contract_year_boundaries(
    log, start_month
):
    from giwrvu.catalog import load_catalog
    from giwrvu.contract import Contract
    from giwrvu.reports.hospital import save_month
    from giwrvu.reports.month import month_report

    catalog = load_catalog(SAMPLE / "catalog")
    split_case(log)
    contract = Contract(
        fee_schedule_release="SAMPLE",
        credit_date_basis="claim_posted",
        credit_mode="modifier_adjusted",
        start_month=start_month,
    )
    data = CSV.replace(
        "2099-01-04,Z0004,XS,2,8.00", "2099-01-02,Z0004,,1,4.00"
    ).replace("2099-02-02", "2099-01-18")
    import_lines(log, data, COLUMNS, "day")
    save_month(log, "2099-01", "1", "1")
    save_month(log, "2099-02", "1", "4")
    jan = month_report(log, "2099-01", contract, catalog)
    feb = month_report(log, "2099-02", contract, catalog)
    assert jan.service_total == 5 and feb.service_total == 0
    assert jan.month.total == 1 and feb.month.total == 4
    assert jan.month.full + feb.month.full == 6
    assert jan.month.modifier_adjusted + feb.month.modifier_adjusted == 5
    assert jan.top[0].code == "Z0002" and feb.top[0].code == "Z0004"
    assert feb.ytd.total == (4 if start_month == 2 else 5)
    assert feb.ytd.case_count == 1
    assert feb.hospital.ytd.modifier_adjusted.gap == 0
    assert feb.hospital.ytd.log_cases == 1
    assert not jan.date_conflicts and not feb.date_conflicts


def test_missing_mapped_date_is_per_line_and_falls_back_to_service(log):
    from giwrvu.catalog import load_catalog
    from giwrvu.contract import Contract
    from giwrvu.reports.month import month_report

    catalog = load_catalog(SAMPLE / "catalog")
    split_case(log)
    contract = Contract(fee_schedule_release="SAMPLE", credit_date_basis="claim_posted")
    data = CSV.replace("2099-01-04,Z0004", "2099-01-02,Z0004").replace("2099-02-04", "")
    import_lines(log, data, COLUMNS, "day")
    jan = month_report(log, "2099-01", contract, catalog)
    feb = month_report(log, "2099-02", contract, catalog)
    assert jan.month.total == 4 and feb.month.total == 2
    assert [line.code for line in jan.fallback_lines] == ["Z0004"]
    assert not feb.fallback_lines and feb.ytd.total == 6


def test_conflicting_dates_credit_once_at_earliest_and_list_all_dates(log):
    from giwrvu.catalog import load_catalog
    from giwrvu.contract import Contract
    from giwrvu.reports.month import month_report

    catalog = load_catalog(SAMPLE / "catalog")
    case_id = add_case(log, "2099-01-02", "Z0002", "2")
    contract = Contract(fee_schedule_release="SAMPLE", credit_date_basis="claim_posted")
    data = (
        CSV
        + CSV.splitlines()[1].replace("2099-02-02", "2099-02-01")
        + "\n"
        + CSV.splitlines()[1].replace("2099-02-02", "2099-03-02")
    )
    import_lines(log, data, COLUMNS, "day")
    feb = month_report(log, "2099-02", contract, catalog)
    assert feb.month.total == feb.ytd.total == 2
    (conflict,) = feb.date_conflicts
    assert conflict.case_id == case_id and conflict.code == "Z0002"
    assert conflict.dates == ("2099-02-01", "2099-02-02", "2099-03-02")
    assert month_report(log, "2099-03", contract, catalog).month.total == 0


def test_same_day_repeated_code_dates_match_modifiers_without_reusing_hospital_rows(
    log,
):
    from giwrvu.catalog import load_catalog
    from giwrvu.contract import Contract
    from giwrvu.reports.month import month_report

    catalog = load_catalog(SAMPLE / "catalog")
    for units in (1, 2, 3):
        add_case(
            log,
            "2099-01-04",
            "Z0004",
            str(4 * units),
            units=units,
            modifiers=("XS",) if units == 2 else (),
        )
    data = CSV + CSV.splitlines()[3].replace(",XS,2,8.00", ",,1,4.00").replace(
        "2099-02-04", "2099-03-02"
    )
    import_lines(log, data, COLUMNS, "day")
    contract = Contract(fee_schedule_release="SAMPLE", credit_date_basis="claim_posted")
    jan, feb, mar = [
        month_report(log, "2099-0" + str(m), contract, catalog) for m in (1, 2, 3)
    ]
    assert [r.month.total for r in (jan, feb, mar)] == [12, 8, 4]
    assert len(jan.fallback_lines) == 1 and not feb.date_conflicts
    assert mar.ytd.total == 24


def test_settings_show_only_dates_present_and_month_uses_selected_dates(tmp_path):
    import shutil

    from fastapi.testclient import TestClient

    from giwrvu.web.app import create_app

    shutil.copytree(SAMPLE, tmp_path / "sample")
    shutil.copytree(SAMPLE / "catalog", tmp_path / "catalog")
    database = tmp_path / "app.db"
    with TestClient(create_app(database, root=tmp_path)) as browser:
        with connect(database) as db:
            add_case(db, "2099-01", "Z0002", "2")
            import_lines(db, CSV, COLUMNS, "month")
        options = browser.get("/settings").text
        assert '<option value="claim_posted">Claim posted' in options
        assert "disabled>Payment posted" in options
        assert (
            browser.post(
                "/settings/contract", data={"credit_date_basis": "payment_posted"}
            ).status_code
            == 400
        )
        assert browser.post(
            "/settings/contract", data={"credit_date_basis": "claim_posted"}
        ).is_success
        page = browser.get("/month")
        assert page.context["month"] == "2099-02" and "Claim posted" in page.text
        assert page.context["report"].month.total == 2


@pytest.fixture
def browser(tmp_path):
    import shutil

    from fastapi.testclient import TestClient

    from giwrvu.web.app import create_app

    shutil.copytree(SAMPLE, tmp_path / "sample")
    shutil.copytree(SAMPLE / "catalog", tmp_path / "catalog")
    config = tmp_path / "sample/settings.example.toml"
    config.write_text(
        config.read_text().replace('date_precision = "month"', 'date_precision = "day"')
    )
    database = tmp_path / "web.db"
    with TestClient(create_app(database, root=tmp_path)) as client:
        yield client, database


def upload(client, data=CSV, mapping=COLUMNS):
    from urllib.parse import quote

    return client.post(
        "/month/lines",
        content=data,
        headers={
            "X-Column-Map": quote(json.dumps(mapping)),
            "Content-Type": "text/csv",
        },
    )


def test_web_mapping_preview_import_and_line_report(browser):
    client, db_file = browser
    assert (
        'href="/month/lines?period=2099-01"' in client.get("/month?month=2099-01").text
    )
    assert "Choose a CSV" in client.get("/month/lines?period=2099-01").text
    mapping = client.post("/month/lines/columns", content=CSV.splitlines()[0])
    assert (
        mapping.is_success
        and "Account number" in mapping.text
        and "Extra" in mapping.text
    )
    assert (
        "Dropped columns" in mapping.text
        and 'value="Account number"' not in mapping.text
    )
    with connect(db_file) as db:
        assert not db.execute("SELECT 1 FROM hospital_lines").fetchone()
        add_case(db, "2099-01-01", "Z0001", "1")
        add_case(db, "2099-01-03", "Z0002", "2")
        add_case(db, "2099-01-04", "Z0004", "4")
        add_case(db, "2099-01-05", "Z0001", "1")
    response = upload(client)
    assert response.is_success
    assert (
        "Dropped columns" in response.text
        and "Account number" in response.text
        and "Extra" in response.text
    )
    for page in (response, client.get("/month/lines?period=2099-01")):
        for label in (
            "In the hospital file only",
            "In my log only",
            "Same date, different code",
            "Same code, different units or modifiers",
            "Z0004-XS",
            "-4.00",
            "+1.00",
        ):
            assert label in page.text
        assert not any(
            value in page.text for value in ("discard-one", "88888111", "hidden shape")
        )
    assert "Account number" not in client.get("/month/lines").text
    assert "Z0004-XS" not in client.get("/month/print?month=2099-01").text


def test_web_checks_original_headers_again_and_never_echoes_dropped_cells(browser):
    client, db_file = browser
    result = upload(client, mapping={**COLUMNS, "site": "Account number"})
    assert result.status_code == 400 and "identifier" in result.text
    assert "88888111" not in result.text
    assert upload(client, data=CSV.replace("Site", "Last name")).status_code == 400
    assert (
        upload(client, data=CSV.replace("8.00", "unmapped-sensitive")).status_code
        == 400
    )
    with connect(db_file) as db:
        assert not db.execute("SELECT 1 FROM hospital_imports").fetchone()


def test_month_marks_fallback_lines_conflicts_and_service_date_total(browser):
    client, db_file = browser
    with connect(db_file) as db:
        add_case(db, "2099-01-02", "Z0002", "2")
        add_case(db, "2099-01-02", "Z0009", "0.50")
    data = CSV + CSV.splitlines()[1].replace("2099-02-02", "2099-03-02")
    assert upload(client, data).is_success
    assert client.post(
        "/settings/contract", data={"credit_date_basis": "claim_posted"}
    ).is_success
    jan = client.get("/month?month=2099-01")
    assert (
        "1 line credited by service date because the hospital date is missing"
        in jan.text
    )
    assert "Z0009" in jan.text and "by service date" in jan.text
    feb = client.get("/month?month=2099-02")
    assert (
        "Date conflicts" in feb.text
        and "2099-03-02" in feb.text
        and "2099-02-02" in feb.text
    )
    for page in (jan, feb):
        assert "Total by date of service" in page.text


def test_hospital_lines_use_mixed_saved_releases(log):
    from giwrvu.contract import Contract
    from giwrvu.reports.hospital_lines import discrepancies

    import_lines(log, CSV, COLUMNS, "day")
    add_case(log, "2099-01-02", "Z0002", "8")
    add_case(log, "2099-01-05", "Z0001", "9")
    log.execute("UPDATE case_lines SET release='RVU99B' WHERE code='Z0002'")
    result = discrepancies(log, "2099-01", Contract(fee_schedule_release="SAMPLE"))
    assert result.release == "RVU99B, SAMPLE"
    assert result.matched_effect == 14
