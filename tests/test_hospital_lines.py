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
