#!/bin/bash
# Run as an admin user:   sudo -u gregory bash ~gregory/current/setup/set-api-key.sh <backend>
# Stores the API key for one `openai-chat` backend (dir 700, file 600). Nothing is printed.
# `backend` is the name of its table under [backends] in config.toml.
#   Key: create one at the provider of the model, with a spending limit of its own.
set -euo pipefail
[ "$(id -u)" != 0 ] || { echo "ABORT: run as the service user, not as root"; exit 1; }
cd ~
umask 077
B=${1:-}
case "$B" in *[!a-z0-9-]*|"") echo "ABORT: name the backend: lowercase letters, digits and dashes"; exit 1;; esac
D=${XDG_CONFIG_HOME:-$HOME/.config}/gregory/$B
mkdir -p "$D"
read -rsp "API key for $B: " KEY; echo
[ -n "$KEY" ] || { echo "ABORT: the key is empty, nothing was stored"; exit 1; }
case "$KEY" in *[!A-Za-z0-9._~+/=-]*) echo "ABORT: the key contains unexpected characters, nothing was stored"; exit 1;; esac
[ "${#KEY}" -ge 20 ] || { echo "ABORT: the key is shorter than 20 characters, nothing was stored"; exit 1; }
printf '%s' "$KEY" > "$D/token"
chmod 700 "$D"; chmod 600 "$D/token"
echo "Stored in $D (length: ${#KEY} characters)."
