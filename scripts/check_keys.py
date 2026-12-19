"""Fail closed on key material in the Git index. Never display a match."""

import subprocess
import sys

paths = subprocess.check_output(["git", "ls-files", "-z"]).split(b"\0")
unsafe_path = any(
    path.startswith(b"private/")
    or path.endswith((b".key", b".p12", b".pfx", b".keychain-db"))
    for path in paths
)
pattern = r"-----BEGIN ([A-Z0-9 -]+ )?PRIVATE KEY-----|^AGE-SECRET-KEY-1"
matched = subprocess.run(
    ["git", "grep", "--cached", "-q", "-a", "-E", "-e", pattern],
    check=False,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
if unsafe_path or matched.returncode != 1:
    sys.exit("Check failed. Remove any private key or private file from the index.")
