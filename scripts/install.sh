#!/bin/bash
# Install from a tagged source archive. The target computer needs neither Git nor Xcode.
set -euo pipefail
umask 077
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
base="${GI_LOG_HOME:-$HOME/Library/Application Support/GI Log}"
tag="${GI_LOG_TAG:-v0.11.0}"
[[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 2
if [ -L "$base/current" ]; then
    echo "GI Log is already installed. Open it to check for updates."
    exit 0
fi
mkdir -p "$base"
tmp="$(mktemp -d "$base/setup-XXXXXXXX")"
trap 'rm -rf "$tmp"' EXIT
download() {
    curl --proto '=https' --proto-redir '=https' --fail --silent --show-error --location --connect-timeout 12 --max-time 180 --retry 2 "$1" -o "$2"
}
echo "1/4  Preparing Python"
if ! command -v uv >/dev/null || [[ -n "${GI_LOG_FIXTURES:-}" && "${GI_LOG_BOOTSTRAP_UV:-}" == yes ]]; then
    case "$(uname -s)-$(uname -m)" in
        Darwin-arm64) target=aarch64-apple-darwin; digest=77d2906988e8074fd43f2f329ec452ebbf9b0c257ba1c66451c71de70a6baf42 ;;
        Darwin-x86_64) target=x86_64-apple-darwin; digest=69d9f9a00337f25a50dcb13882052da08b8469bac11091c98c5694c3c6721467 ;;
        Linux-x86_64) target=x86_64-unknown-linux-gnu; digest=90b2f223fb69d19db49e117da601f64978593417988530aa733d456141b4bcbb ;;
        *) echo "This installer needs an Intel or Apple silicon Mac."; exit 1 ;;
    esac
    download "https://github.com/astral-sh/uv/releases/download/0.12.1/uv-$target.tar.gz" "$tmp/uv.tar.gz"
    (cd "$tmp" && echo "$digest  uv.tar.gz" | shasum -a 256 -c - && tar xzf uv.tar.gz)
    mkdir -p "$base/tools"
    cp "$tmp/uv-$target/uv" "$base/tools/uv"
    export PATH="$base/tools:$PATH"
fi
command -v uv > "$base/uv-path"
unset UV_PROJECT_ENVIRONMENT VIRTUAL_ENV PYTHONPATH UV_PYTHON
if ! py="$(uv python find --system 3.12 2>/dev/null)"; then
    uv python install 3.12
    py="$(uv python find --system 3.12)"
fi
echo "2/4  Downloading GI Log $tag"
if [ -n "${GI_LOG_FIXTURES:-}" ]; then
    cp "$GI_LOG_FIXTURES/$tag.tar.gz" "$tmp/source.tar.gz"
else
    download "https://codeload.github.com/aokassamali/gi-wrvu/tar.gz/refs/tags/$tag" "$tmp/source.tar.gz"
fi
echo "3/4  Installing the locked environment"
"$py" -I - "$tmp/source.tar.gz" "$tmp/install.py" <<'PY'
import sys,tarfile,pathlib
with tarfile.open(sys.argv[1],"r:gz") as z:
    m,=[m for m in z if m.name.partition("/")[2]=="src/giwrvu/desktop/updates.py" and m.isfile()]
    pathlib.Path(sys.argv[2]).write_bytes(z.extractfile(m).read())
PY
folder="$("$py" -I "$tmp/install.py" "$base" "$tag" "$tmp/source.tar.gz" "$(command -v uv)")"
echo "4/4  Creating GI Log"
"$folder/.venv/bin/python" -I -m giwrvu.desktop.install "$base" "$folder"
echo "GI Log is ready. Open GI Log in Applications to begin."
