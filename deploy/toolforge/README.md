# Archived Toolforge dispatcher for WikiTechMa V10

WikiTechMa production scheduling runs exclusively on GitHub Actions. The optional dispatcher source is retained for reference. Its installation instructions below refer to the retired daily.yml workflow, which stays disabled. The current production workflow has only GitHub schedules and its manual validation and publish modes.

<details>
<summary>Historical setup</summary>

Toolforge submits a ten-minute UTC tick to the existing GitHub Actions workflow. GitHub Actions owns all collection, Telegram delivery, and private state. The GitHub cron continues to run and uses the same publishing job, concurrency group, and checkpoints. Weekly digests and daily reminders still use Africa/Casablanca.

The dispatcher checks queued and recent runs before sending a tick. It retries transient reads, persists GitHub API cooldowns, and records intent before requesting a run. If GitHub's response is lost, the next tick checks for the previous run and avoids replaying that slot. The job logs run IDs and conclusions, and Toolforge can email the tool maintainers when it fails.

## Install on the Toolforge tool account

1. Use a Toolforge tool account and review any existing jobs with `toolforge jobs list`. Retire any old job that launches `bot.py` directly before enabling the dispatcher. [Toolforge job management](https://wikitech.wikimedia.org/wiki/Help:Toolforge/Jobs_framework)
2. Put the reviewed Git checkout at `$HOME/WikiTechMa_News_Bot`. The scheduled job runs the MIT-licensed code in this directory with Toolforge's Python image. It uses the Python standard library.
3. Create a fine-grained GitHub token scoped to `Derdaki/WikiTechMa_News_Bot` with repository **Actions** set to **Read and write** and automatic **Metadata** read access. Enter the token at the hidden prompt for `toolforge envvars create WIKITECHMA_DISPATCH_TOKEN`. The scheduler uses only this credential. [Create the fine-grained GitHub token](https://github.com/settings/personal-access-tokens/new?name=WikiTechMa%20Toolforge%20dispatch&target_name=Derdaki&actions=write) · [Toolforge environment variables](https://wikitech.wikimedia.org/wiki/Help:Toolforge/Envvars_Service)
4. Verify access from a Toolforge job with `toolforge jobs run wikitechma-v10-check --image python3.13 --command './WikiTechMa_News_Bot/deploy/toolforge/run.sh --check' --wait`. Verify the check job's output, then load the schedule with `toolforge jobs load "$HOME/WikiTechMa_News_Bot/deploy/toolforge/jobs.yaml" --job wikitechma-v10-tick`.
5. Confirm the first GitHub run named `WikiTechMa tick YYYYMMDDTHHMMZ` finished and recorded a private collection report. The check job tests read access, and the first accepted tick confirms write access. Review Toolforge logs with `toolforge jobs logs wikitechma-v10-tick`.

Delete the Toolforge job `wikitechma-v10-tick` to fall back to GitHub scheduling alone. Keep the GitHub workflow enabled.

</details>
