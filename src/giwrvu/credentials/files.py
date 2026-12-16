"""Keep credential attachments beside their database, outside the public tree."""

import os
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from secrets import token_hex

from giwrvu.settings import PROJECT_ROOT

MAX_BYTES = 10 * 1024 * 1024
FORMATS = {
    ".pdf": ("application/pdf", b"%PDF-"),
    ".png": ("image/png", b"\x89PNG\r\n\x1a\n"),
    ".jpg": ("image/jpeg", b"\xff\xd8\xff"),
    ".jpeg": ("image/jpeg", b"\xff\xd8\xff"),
}
TYPES_ERROR = "Choose a PDF, PNG or JPEG with a matching file extension."


@dataclass(frozen=True)
class Attachments:
    database: Path
    root: Path

    def folder(self):
        target = self.database.resolve().parent / "files"
        if target.is_symlink():
            raise ValueError("The files folder cannot be a symbolic link.")
        roots = {PROJECT_ROOT.resolve(), self.root.resolve()}
        for parent in (target, *target.parents):
            git = parent / ".git"
            if git.is_file() or (git / "HEAD").is_file():
                roots.add(parent)
        for repo in roots:
            if target.is_relative_to(repo) and not target.is_relative_to(
                repo / "private"
            ):
                raise ValueError(
                    "Uploads are disabled because the files folder would be inside the repository. "
                    "Use a database under private/ or outside the repository."
                )
        return target

    def path(self, filename):
        if not re.fullmatch(r"[0-9a-f]{32}\.(?:pdf|png|jpe?g)", filename):
            raise ValueError("Invalid attachment name.")
        path = self.folder() / filename
        if path.is_symlink():
            raise ValueError("The attachment cannot be a symbolic link.")
        return path

    @contextmanager
    def copy(self, upload):
        """Roll back the new file if the surrounding database write fails."""
        if upload is None or not upload.filename:
            yield None, None
            return
        folder = self.folder()
        label = upload.filename.replace("\\", "/").split("/")[-1]
        ext = Path(label).suffix.lower()
        if ext not in FORMATS or re.search(r"[\x00-\x1f\x7f]", label):
            raise ValueError(TYPES_ERROR)
        mime, magic = FORMATS[ext]
        data = upload.file.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("Each file must be 10 MB or smaller.")
        if not data.startswith(magic) or upload.content_type not in (
            mime,
            "application/octet-stream",
            None,
        ):
            raise ValueError(TYPES_ERROR)

        folder.mkdir(mode=0o700, exist_ok=True)
        path = self.path(token_hex(16) + ext)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(data)
            yield path.name, label
        except BaseException:
            path.unlink(missing_ok=True)
            raise
