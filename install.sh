#!/bin/bash
set -eu
if [ "$(uname -s)" != Darwin ]; then
  echo "Autobot Gemini requires a logged-in Mac running macOS 13 or later." >&2
  exit 1
fi
if [ ! -x /usr/bin/ruby ]; then
  echo "This installer requires the system Ruby at /usr/bin/ruby." >&2
  exit 1
fi
dir=$(cd "$(dirname "$0")" && pwd -P)
exec /usr/bin/ruby "$dir/harness.rb" install "$@"
