#!/usr/bin/env bash
# Serve Mozilla's renderer and worker locally. Opening a private document
# must never require sending it to an external viewer.
set -euo pipefail
target="$(dirname "$0")/static/vendor/pdfjs"
archive="$(mktemp)"
trap 'rm -f "$archive"' EXIT
curl -fsSL --retry 3 https://registry.npmjs.org/pdfjs-dist/-/pdfjs-dist-6.5.438.tgz -o "$archive"
echo "7461aefcd27c4ef0dd76f9ca5760f09466eb6b3f934432670c12132e7b3d6faa  $archive" | sha256sum -c -
mkdir -p "$target"
tar -xzf "$archive" --strip-components=1 -C "$target" \
    package/LICENSE package/build/pdf.min.mjs package/build/pdf.worker.min.mjs \
    package/web/pdf_viewer.css \
    package/cmaps package/standard_fonts package/wasm package/iccs
