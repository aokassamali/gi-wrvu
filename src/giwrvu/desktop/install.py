"""Build an on-device AppleScript application with a local signature."""

import json
import os
import platform
import shlex
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

from giwrvu.desktop import assets
from giwrvu.desktop.reader import prepare_model
from giwrvu.desktop.storage import Store
from giwrvu.desktop.updates import activate


def icon(n):
    """Draw the GI Log checklist at each native icon size."""

    def chunk(tag, data):
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data))
        )

    rows = bytearray()
    for j in range(n):
        rows.append(0)
        y = (j + 0.5) * 100 / n
        for i in range(n):
            x = (i + 0.5) * 100 / n
            if max(0, abs(x - 50) - 24) ** 2 + max(0, abs(y - 50) - 24) ** 2 > 20**2:
                color = (0, 0, 0, 0)
            elif (
                (x - 30) ** 2 + (y - 32) ** 2 < 12
                or (x - 30) ** 2 + (y - 48) ** 2 < 12
                or (40 < x < 73 and (29 < y < 35 or 45 < y < 51))
            ):
                color = (255, 255, 255, 255)
            elif (
                27 < x < 39
                and abs(y - (x + 34)) < 4
                or 38 <= x < 58
                and abs(y - (111 - x)) < 4
                or 58 <= x < 73
                and 63 < y < 69
            ):
                color = (114, 242, 203, 255)
            else:
                color = (22, 117 - int(y * 0.69), 170 - int(y * 0.56), 255)
            rows.extend(color)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def applet(home):
    return f"""property workDir : {json.dumps(str(home), ensure_ascii=False)}
property jobID : ""
on run
    set jobID to do shell script "cd " & quoted form of workDir & " && ( /usr/bin/nohup ./launch </dev/null >/dev/null 2>&1 & echo $! )"
end run
on reopen
    try
        do shell script "cd " & quoted form of workDir & " && ./launch --reopen"
    end try
end reopen
on idle
    if (do shell script "if test -f " & quoted form of (workDir & "/ci-quit") & "; then echo quit; fi") is "quit" then
        quit
    end if
    if jobID is not "" then
        try
            do shell script "kill -0 " & jobID
        on error
            set jobID to ""
            display dialog "GI Log stopped. Open it again or ask for help." buttons {{"OK"}} default button "OK"
            quit
        end try
    end if
    return 3
end idle
on quit
    if jobID is not "" then
        try
            do shell script "kill -TERM " & jobID & " 2>/dev/null || true"
        end try
    end if
    set jobID to ""
    continue quit
end quit
"""


def build_app(home, folder):
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "GI Log.app"
    if target.exists():
        raise FileExistsError("GI Log already exists in Applications.")
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        app = Path(tmp) / target.name
        subprocess.run(
            ["/usr/bin/osacompile", "-s", "-o", app, "-"],
            input=applet(home),
            text=True,
            check=True,
        )
        icons = Path(tmp) / "GI.iconset"
        icons.mkdir()
        for n in [16, 32, 128, 256, 512]:
            for scale, suffix in [(1, ""), (2, "@2x")]:
                (icons / f"icon_{n}x{n}{suffix}.png").write_bytes(icon(n * scale))
        resource = app / "Contents/Resources/applet.icns"
        subprocess.run(
            ["/usr/bin/iconutil", "-c", "icns", "-o", resource, icons], check=True
        )
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", app], check=True)
        subprocess.run(["/usr/bin/codesign", "--verify", app], check=True)
        app.rename(target)
    print(f"Built {target}")


def main():
    home, folder = map(Path, sys.argv[1:3])
    store = Store(home)
    if sys.platform == "darwin":
        assets.server(folder, platform.machine())
    if "--update" in sys.argv:
        prepare_model(store, update=True)
        return
    store.prepare()
    prepare_model(store, update=False)
    fixtures = os.environ.get("GI_LOG_FIXTURES")
    launcher = home / "launch"
    launcher.write_text(
        "#!/bin/bash\nset -eu\numask 077\ncd "
        + shlex.quote(str(home))
        + "\n"
        + ("export GI_LOG_FIXTURES=" + shlex.quote(fixtures) + "\n" if fixtures else "")
        + 'exec "$PWD/current/.venv/bin/python" -I -m giwrvu.desktop.launch "$PWD" "$@"\n'
    )
    launcher.chmod(0o700)
    if sys.platform == "darwin":
        dest = Path("/Applications")
        if fixtures:
            dest = home / "Applications"
        elif not os.access(dest, os.W_OK):
            dest = Path.home() / "Applications"
        build_app(home, dest)
    activate(home, folder)


if __name__ == "__main__":
    main()
