
# WikiTechMa V10 production cutover

Use exactly one publishing scheduler and one authoritative state. During preparation, keep V9 publishing until the replacement can load the authoritative history and run a credential-free preview.

## Preflight

- Toolforge is preferred for ten-minute polling. Confirm that a Wikimedia developer account can SSH to Toolforge and can act as the bot's tool account. Confirm persistent state storage and protected Telegram environment variables on the tool account. Run deploy/toolforge/run.sh in dry-run mode before creating a scheduled job. [Toolforge Jobs framework](https://wikitech.wikimedia.org/wiki/Help:Toolforge/Jobs_framework)
- GitHub Actions is the alternative. Confirm repository secrets TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID exist. Configure WIKITECHMA_STATE_REPOSITORY and WIKITECHMA_STATE_TOKEN for a private checkpoint repository. The separate administrator chat is optional. Keep WIKITECHMA_V10_LIVE unset until the switch. [Workflow and state configuration](../README.md#github-actions)
- For either backend, verify the exact reviewed commit with all tests and a dry run. Review candidate reasons and previews, the WDQS web and query observations, and the public Phabricator source row. Preview files and historical template fixtures are for operator review.

## Switch in this order

1. Disable the V9 GitHub Actions workflow on the default branch. Review queued and running jobs. Wait for any publisher already in progress to finish and checkpoint its delivery history. Confirm no V9 run can still publish.
2. Fetch the latest default-branch seen.json after the last V9 job. Record its source commit and SHA-256. Make a backup and copy the exact file to the selected V10 runtime. Confirm the copied checksum matches and preview V10 against that copy. A live run refuses an absent or empty seed.
3. For Toolforge, confirm the GitHub production workflow remains disabled. Verify that no other Toolforge job publishes to the channel. Enable live settings and load the single reviewed job. Use Toolforge jobs list to verify it. For GitHub Actions, keep Toolforge unscheduled. On the default branch, promote the reviewed changes without replacing seen.json, then set WIKITECHMA_V10_LIVE and re-enable the workflow. The public source repository runs the code and the private state repository receives the checkpoints.
4. Check the first production run end to end. Confirm the selected scheduler, verified deployed commit, publication counts, and the private report. For Toolforge, inspect wiki-tech-ma-report.json under the persistent state directory. For GitHub Actions, inspect latest-collection-report.json in the private state repository. A successful collection can have zero Telegram messages.
5. Compare any confirmed message IDs with the channel. Leave uncertain deliveries quarantined until reconciled. Preserve each checkpoint before sending again.

## Recovery

Pause the active V10 scheduler before switching to any backup publisher. Preserve the latest V10 state and reconcile any uncertain messages before doing so. V9 does not understand the V10 queue or receipt schema. Resuming V9 from its pre-cutover backup risks replaying V10 posts. An operator should prefer resuming the compatible V10 code against its latest checkpoint.
