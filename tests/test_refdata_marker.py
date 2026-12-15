from pathlib import Path
from shutil import copyfile

import pytest

pytest_plugins = ["pytester"]


@pytest.mark.parametrize(
    ("filename", "skipped"),
    [
        (None, 1),
        ("", 1),
        ("README.txt", 1),
        ("RVU99A.zip", 0),
        ("q1/PPRRVU99.CSV", 0),
        ("PPRRVU99.txt", 0),
        ("CCIPRA-v999r0-f1.txt", 0),
    ],
)
def test_only_refdata_tests_need_medicare_files(pytester, filename, skipped):
    root = Path(__file__).resolve().parents[1]
    copyfile(root / "pyproject.toml", pytester.path / "pyproject.toml")
    copyfile(root / "tests/conftest.py", pytester.path / "conftest.py")
    if filename is not None:
        refdata = pytester.path / "private/refdata"
        refdata.mkdir(parents=True)
        if filename:
            path = refdata / filename
            path.parent.mkdir(exist_ok=True)
            path.touch()

    tests = pytester.makepyfile(
        """
        import pytest

        def test_sample():
            pass

        @pytest.mark.refdata
        def test_medicare():
            pass
        """
    )
    result = pytester.runpytest("-q", tests)
    result.assert_outcomes(passed=2 - skipped, skipped=skipped)
