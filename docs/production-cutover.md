
# WikiTechMa V10 GitHub Actions cutover

Production uses publish-v10.yml on main and one private state repository. Keep the legacy daily.yml workflow disabled, including its historical runs. The cutover steps below record the earlier V9 migration.

## Prepare and verify access

1. Create the private Derdaki/WikiTechMa_News_Bot_State repository. Configure WIKITECHMA_STATE_REPOSITORY in the bot repository's Actions variables. Set WIKITECHMA_STATE_REPOSITORY_ID to the numeric ID returned by the authenticated GitHub repository API. The job checks both values and confirms anonymous requests cannot access the repository or seen.json before checkout. Keep the existing TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID secrets.
2. Create a fine-grained GitHub personal access token for only WikiTechMa_News_Bot_State, with repository Contents read and write and automatic Metadata read access. Save it directly as WIKITECHMA_STATE_TOKEN in the bot repository's Actions secrets. [Create the fine-grained token](https://github.com/settings/personal-access-tokens/new?name=WikiTechMa%20V10%20state&target_name=Derdaki&contents=write) · [Add the repository secret](https://github.com/Derdaki/WikiTechMa_News_Bot/settings/secrets/actions/new)
3. Back up and provisionally seed the private state repository with the current default branch's seen.json. Dispatch the V10 publishing workflow with mode state-preflight. The run verifies private read and write access using a temporary branch, validates the seed, and previews against it without Telegram. Verify branch CI passes. Keep WIKITECHMA_V10_LIVE unset until the switch.
4. GitHub can delay or drop scheduled runs. The single workflow polls due incidents every ten minutes, news every two hours, events and opportunities every six hours, and reminders daily. Sunday digest time is 18:00 in Africa/Casablanca. The V10 workflow adds two staggered GitHub-native recovery checks per hour. Each run processes only the work due according to the private checkpoint.

## Switch in this order

1. Disable daily.yml while the default branch still runs V9. Confirm queued and running V9 publishers have drained. Allow already-running publishers to finish and checkpoint their deliveries.
2. Fetch the latest default-branch seen.json after the drain. Record its source commit and SHA-256, keep a backup, and verify the exact bytes in the private runtime repository. If the provisional seed has advanced since preparation, update it with the post-drain V9 history. Preserve any unexpected existing runtime state for review.
3. Promote the tested V10 development branch to main without replacing seen.json. On the promoted revision, run the test suite and a production dry run with the exact final seed. Keep the live gate unset during these checks. The V10 job requires a valid seed in the private state repository.
4. Set WIKITECHMA_V10_LIVE to true and enable publish-v10.yml. Dispatch it on the default branch with mode publish for a controlled collection. Manual publish, regular ticks, and recovery checks share the same publishing concurrency group. Mode preview is read-only and is the default.
5. Check the first production run end to end. Verify the scheduled and manual entry points use the same workflow, and compare its private seen.json and latest-collection-report.json checkpoints. Confirm Telegram message IDs when the report shows deliveries. A collection can succeed with zero deliveries. Leave uncertain outcomes quarantined until reconciled.

## Recovery

Disable the V10 publisher before restoring or transferring state. Preserve the latest compatible V10 checkpoint and reconcile uncertain deliveries before resuming. V9 cannot interpret the V10 delivery queue and replaying its pre-cutover history can duplicate posts already delivered by V10.
