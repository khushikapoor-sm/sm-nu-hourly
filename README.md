# sm-nu-hourly
Self-contained hourly New-User (NU) report for Stable Money, read from self-hosted PostHog.
Run: `python3 nu_cloud.py <POSTHOG_API_KEY>` -> prints a Slack-ready message to stdout.
No credentials are stored in this repo; the PostHog key is passed as an argument at runtime.
Used by a cloud scheduled task that posts the output to the private Slack channel #hourly-nu.
