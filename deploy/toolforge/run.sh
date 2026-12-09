
#!/bin/sh
set -eu
cd "$HOME/WikiTechMa_News_Bot"
export STATE_FILE="$HOME/wiki-tech-ma-state/seen.json"
export REPORT_FILE="$HOME/wiki-tech-ma-state/wiki-tech-ma-report.json"
umask 077
exec .venv/bin/python bot.py --quiet
