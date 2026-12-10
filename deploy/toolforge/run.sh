#!/bin/sh
# SPDX-License-Identifier: MIT
set -eu
umask 077
cd "$HOME/WikiTechMa_News_Bot"
exec python3 deploy/toolforge/dispatch.py "$@"
