#!/bin/sh
# Build the front end without Node.js:
#   1. download the browser libraries pinned in frontend/vendor.lock into app/static/vendor/ (served by the app);
#   2. build app/static/css/app.css with the pinned Tailwind CSS v4 standalone CLI and the daisyUI 5 plugin.
#   frontend/build.sh            one-off build (minified CSS)
#   frontend/build.sh --watch    rebuild the CSS on template/JS changes while developing
# Every download is verified against its SHA-256; the Tailwind binary is cached in ${XDG_CACHE_HOME:-~/.cache}/agd-frontend.
# The Dockerfile's front-end stage runs this same script, so the pins live only here and in vendor.lock.
set -eu

TAILWIND=4.3.3
DAISYUI=5.7.47
SHA_TAILWIND_X64=dc61b3ac6b8c9ca874c0cc4c57b2409791a64c5540404ca5f5367360babc313a
SHA_TAILWIND_ARM64=55fd0b241214eff3de1e8ee4f22796662f2d2e7a49bcfca7477cfd0bac398195
SHA_DAISYUI=85819d3fe86a852237b439b13f481481aac58e562ac47694cd11c3038e994f2a
SHA_DAISYUI_THEME=d92d2f488933dab757f046e81ebd4986e51e9423307798dc3545d09a15542c89

case "$(uname -s)-$(uname -m)" in
    Linux-x86_64) asset=tailwindcss-linux-x64; sha=$SHA_TAILWIND_X64 ;;
    Linux-aarch64 | Linux-arm64) asset=tailwindcss-linux-arm64; sha=$SHA_TAILWIND_ARM64 ;;
    *) echo "build.sh: no pinned Tailwind binary for $(uname -s)-$(uname -m)" >&2; exit 1 ;;
esac

here=$(cd "$(dirname "$0")" && pwd)
cache="${XDG_CACHE_HOME:-$HOME/.cache}/agd-frontend"
mkdir -p "$cache" "$here/vendor"

fetch() {  # url sha256 destination
    if ! echo "$2  $3" | sha256sum -c - >/dev/null 2>&1; then
        echo "Downloading $1"
        if command -v curl >/dev/null 2>&1; then curl -fsSL -o "$3.part" "$1"
        else python3 -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$1" "$3.part"
        fi
        echo "$2  $3.part" | sha256sum -c - >/dev/null || { echo "build.sh: checksum mismatch for $1" >&2; rm -f "$3.part"; exit 1; }
        mv "$3.part" "$3"
    fi
}

vendor="$(cd "$here/.." && pwd)/app/static/vendor"
grep -v '^#' "$here/vendor.lock" | while read -r sha path url; do
    [ -n "$sha" ] || continue
    mkdir -p "$(dirname "$vendor/$path")"
    fetch "$url" "$sha" "$vendor/$path"
done

bin="$cache/$asset-v$TAILWIND"
fetch "https://github.com/tailwindlabs/tailwindcss/releases/download/v$TAILWIND/$asset" "$sha" "$bin"
chmod +x "$bin"
fetch "https://github.com/saadeghi/daisyui/releases/download/v$DAISYUI/daisyui.mjs" "$SHA_DAISYUI" "$here/vendor/daisyui.mjs"
fetch "https://github.com/saadeghi/daisyui/releases/download/v$DAISYUI/daisyui-theme.mjs" "$SHA_DAISYUI_THEME" "$here/vendor/daisyui-theme.mjs"

out="$(cd "$here/.." && pwd)/app/static/css/app.css"
mkdir -p "$(dirname "$out")"
if [ "${1:-}" = "--watch" ]; then
    exec "$bin" -i "$here/app.css" -o "$out" --watch
fi
"$bin" -i "$here/app.css" -o "$out" --minify
echo "Built $out ($(wc -c < "$out") bytes)"
