"""Synthetic review IDs and examples supplied for M6b-3."""

import csv

from giwrvu.cli import main
from giwrvu.reports.review_sheet import HEADERS


def test_real_notes_refuses_another_source(tmp_path, capsys):
    assert (
        main(
            ["bench", "real-notes", "--input", "private/review/fresh.csv"],
            root=tmp_path,
        )
        == 1
    )
    assert "review" in capsys.readouterr().err.lower()


def test_confirmed_uses_stored_reading(tmp_path, capsys):
    import shutil
    from pathlib import Path

    shutil.copytree(Path("catalog"), tmp_path / "catalog")
    private = tmp_path / "private/review"
    private.mkdir(parents=True)
    with (private / "review_sheet_12_17.csv").open("w") as f:
        w = csv.writer(f)
        w.writerow(HEADERS)
        w.writerow([1, "EGD", "Barrett esophagus sp RFA", "", "Y", "", ""])
        w.writerow([888, "EGD", "balloon dilation", "", "N", "", ""])
        w.writerow([3, "EUS", "pancreatic cyst", "", "?", "", ""])
    (private / "review_gold_overrides.csv").write_text(
        "row_id,use_for_scoring,gold_text_actions,category\n888,yes,upper_dilation_wire,technique_or_bundling\n3,no,,uncertain\n"
    )
    (private / "real_notes_predictions.csv").write_text(
        "row_id,reader,predicted_done\n1,matcher_displayed,upper_diagnostic\n1,model,upper_ablation\n888,model,upper_dilation_balloon\n"
    )
    assert main(["bench", "real-notes", "--reader", "model"], root=tmp_path) == 0
    out = capsys.readouterr().out
    assert "1/2" in out and "0/1" in out and "Barrett" not in out and "Agreement" in out


def test_before_and_after_new_label_and_distractor(tmp_path):
    from giwrvu.catalog import load_catalog
    from giwrvu.extract.reader import Reading
    from giwrvu.reports.real_notes import score_review

    folder = tmp_path / "private/review"
    folder.mkdir(parents=True)
    with (folder / "review_sheet_12_17.csv").open("w") as f:
        w = csv.writer(f)
        w.writerow(HEADERS)
        w.writerow([1, "EGD", "balloon dilation", "", "N", "", ""])
    (folder / "review_gold_overrides.csv").write_text(
        "row_id,use_for_scoring,gold_text_actions,category\n1,yes,NEW:upper_dilation_balloon,missing_procedure\n"
    )
    (folder / "real_notes_predictions.csv").write_text(
        "row_id,reader,predicted_done,predicted_planned\n1,matcher_displayed,upper_dilation_balloon,\n1,matcher_as_coded,upper_dilation_balloon,\n1,model,upper_dilation_balloon,upper_dilation_balloon\n"
    )
    catalog = load_catalog()
    assert "Overall  0/1" in score_review(tmp_path, catalog, before=True)
    assert "Overall  1/1" in score_review(tmp_path, catalog)
    assert "Overall  0/1" in score_review(tmp_path, catalog, "model")

    class Reader:
        def read(self, text, context):
            assert context == "egd"
            return Reading(frozenset({"upper_dilation_balloon"}))

    assert "Agreement  1/1" in score_review(tmp_path, catalog, Reader())
