"""Verified, resumable downloads for pinned release assets."""

import os
from urllib.request import HTTPRedirectHandler, Request, build_opener

from giwrvu.extract.local_reader import fingerprint


class SecureRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise ValueError("Invalid download redirect.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url, dest, sha, size, *, opener=None, progress=None):
    if not url.startswith("https://"):
        raise ValueError("Expected an HTTPS download.")
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    part = dest.with_suffix(dest.suffix + ".part")
    if dest.is_symlink() or part.is_symlink():
        raise ValueError("Use regular local files.")
    start = part.stat().st_size if part.exists() else 0
    if start > size:
        part.unlink()
        start = 0
    if start < size:
        fetch = opener or build_opener(SecureRedirect()).open
        headers = {"Range": f"bytes={start}-"} if start else {}
        with fetch(Request(url, headers=headers), timeout=30) as response:
            if response.status == 206:
                if (
                    response.headers.get("Content-Range")
                    != f"bytes {start}-{size - 1}/{size}"
                ):
                    raise ValueError("Unexpected download range.")
            elif response.status == 200:
                start = 0
            else:
                raise ValueError("Download failed.")
            with part.open("ab" if start else "wb") as f:
                while chunk := response.read(1024 * 1024):
                    if f.tell() + len(chunk) > size:
                        raise ValueError("Unexpected file size.")
                    f.write(chunk)
                    if progress:
                        progress(f.tell(), size)
                f.flush()
                os.fsync(f.fileno())
    if part.stat().st_size < size:
        raise OSError("Download interrupted.")
    if fingerprint(part) != sha:
        part.unlink()
        raise ValueError("The download did not match the published file.")
    part.replace(dest)
