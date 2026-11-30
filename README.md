# STRATA Live — free-tier deployment

STRATA Live is a personal OSINT collection and structured-analysis dashboard. It collects public source items, preserves provenance, routes keyword matches to a human review queue, and stores analyst-entered ten-domain STRATA assessments for six geopolitical theatres.

**It is not a classified feed, an autonomous intelligence agency, a predictive war model, or an event-verification system.** Machine-collected items remain `Unreviewed`; headlines do not automatically change the STRATA score.

## Free architecture

- **GitHub Actions:** scheduled collection cycle every 15 minutes, plus manual workflow dispatch.
- **Supabase Free:** PostgreSQL database (the application creates its tables automatically at startup).
- **Streamlit Community Cloud:** browser dashboard.
- **Telegram Bot API:** optional priority-review notifications and scheduled inbound intake.
- **GDELT + RSS:** free public discovery sources; optional X, ACLED and NASA FIRMS connectors require their respective access credentials.

The scheduled collector is not a continuously running daemon. GitHub Actions starts a short-lived worker every 15 minutes. GitHub may delay scheduled workflows during periods of high load; do not treat the cron interval as a guarantee of real-time alerting. Telegram intake is polled each scheduled run in this free setup, not every five seconds. Streamlit Community Cloud may sleep when unused; collection continues independently through GitHub Actions.

## Repository structure

- `app.py` — Streamlit dashboard.
- `strata/` — database models, collectors, scoring and scheduled worker.
- `config.yaml` — six theatre queries, feeds, scoring domains and collection intervals.
- `.github/workflows/collect.yml` — 15-minute scheduled collector.
- `.github/workflows/tests.yml` — compile and unit tests.
- `requirements.txt` — Python dependencies.

## 1. Supabase database setup

1. Create a Supabase project on the Free plan.
2. In the project dashboard select **Connect**.
3. Select **Session pooler** (not Direct connection and not Transaction pooler).
4. Copy the PostgreSQL URI. It should use the shared pooler host and port `5432`, with a username in the form `postgres.<project-ref>`.
5. Replace the password placeholder locally. Do not commit this URI or send it in chat.
6. Use the full URI as the GitHub repository secret `DATABASE_URL` and as the Streamlit app secret `DATABASE_URL`.

The shared session pooler is IPv4-compatible, which is useful for hosted runners. This app uses SQLAlchemy + psycopg and requires TLS (`sslmode=require` is added by the database client configuration).

**Tables are created automatically** by `init_db()` when the dashboard or collector starts. No manual SQL script is required for this release.

## 2. GitHub repository secrets

In the GitHub repository open **Settings → Secrets and variables → Actions → New repository secret**.

Required:

- `DATABASE_URL` — Supabase shared session-pooler URI.

Optional (leave unset initially):

- `X_BEARER_TOKEN` — official X API bearer token; API access and pricing are controlled by X.
- `ACLED_USERNAME` and `ACLED_PASSWORD` — myACLED credentials with API access.
- `FIRMS_MAP_KEY` — free NASA FIRMS MAP_KEY.
- `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALERT_CHAT_ID` — outbound Telegram alerts.
- `TELEGRAM_INGEST_ENABLED` — `true` only if enabling the inbound bot intake.
- `TELEGRAM_ALLOWED_CHAT_IDS` — comma-separated allowlist of chat IDs.

Do not create secrets for services you are not using. Never put credentials in `config.yaml`, a committed `.env`, README, screenshots or source code.

## 3. Enable GitHub Actions

1. Push all application files to the repository's `main` branch.
2. Open the repository's **Actions** tab.
3. If GitHub asks to enable workflows, enable them.
4. Open **STRATA scheduled collection** and select **Run workflow** to test a manual run.
5. Inspect the log. The job must connect to Supabase and finish successfully. The scheduled workflow runs every 15 minutes on the default branch.

The workflow uses GitHub-hosted standard runners. GitHub documents standard runner use as free for public repositories. Scheduled workflows can be delayed and only run from the default branch.

## 4. Deploy the dashboard to Streamlit Community Cloud

1. Sign in at https://share.streamlit.io using GitHub.
2. Select **Create app**.
3. Repository: your GitHub repository.
4. Branch: `main`.
5. Main file path: `app.py`.
6. Open **Advanced settings → Secrets** and add:

```toml
DATABASE_URL = "postgresql://...your Supabase session-pooler URI..."
APP_PASSWORD = "...a long unique dashboard password..."
```

Use the full connection URI from Supabase, including the real password; do not paste secrets into GitHub files. The Streamlit app reads these values from `st.secrets` before initialising the database connection.

7. Deploy. The app is publicly addressable at a `streamlit.app` URL but requires the dashboard password. This is a basic single-user password gate, not enterprise identity management. Do not share the URL/password publicly.

## 5. Collection cadence

- GDELT: every workflow run (nominally 15 minutes), using a rolling one-hour discovery window.
- RSS: every workflow run.
- X Recent Search: every workflow run when a valid bearer token is configured.
- ACLED: at most every four hours, when credentials are configured; actual source update cadence is slower than 15 minutes.
- NASA FIRMS: at most hourly, when a MAP_KEY is configured.
- Telegram inbound: once per workflow run when enabled and the bot has access to the relevant chats.
- Telegram outbound alerts: sent after each run for keyword-triggered items, explicitly marked `UNVERIFIED — PRIORITY REVIEW`.

These are polling intervals, not guarantees that a source publishes new material at that frequency.

## 6. Six theatres

1. Middle East
2. United States–China
3. Russia–Europe
4. Global geopolitics
5. Iran–Israel–Turkey
6. Iraq–Kurdistan

Items can carry multiple theatre tags. URL deduplication prevents identical GDELT/RSS/X stories from being stored multiple times because queries overlap. Provider-native identifiers are used for ACLED, FIRMS and Telegram records.

## 7. Verification and scoring discipline

The worker stores new material as `Unreviewed`. The Review queue allows the analyst to mark items Single-source, Corroborated, Verified or Debunked; record source quality; assign severity and a STRATA domain; list independent corroborating URLs/source families; manually group reports about the same event; and write alternative explanations. Reposts of one original report are not independent corroboration.

Only the STRATA Assessments page changes the ten-domain composite score. Headlines do not automatically change the score. Confidence factors are High 1.00; Medium 0.80; Low 0.55; Unverified 0.25. The score is withheld until at least 60% of domain weight has been assessed. Blank means unknown, not safe. A zero means the analyst checked the domain and found baseline conditions.

The first version does not implement automated semantic event clustering, automatic confidence assignment, or automatic event-to-domain severity scoring. Event grouping is manual. That separation is deliberate: collection and prioritisation are automated; verification and strategic judgement remain human tasks.

## 8. Free-tier limitations and data care

- Supabase Free projects have a 500 MB database limit and may pause after a period of inactivity. The 15-minute collector should keep the database active when successful, but monitor the Supabase dashboard and database size.
- Streamlit Community Cloud apps can sleep after inactivity. The collector does not depend on the dashboard being awake.
- GitHub scheduled workflows can be delayed or skipped during high load; use the Actions page to inspect job history and failures.
- Public repository code is visible to everyone. GitHub Actions secrets and Streamlit app secrets are separate secure settings and must never be committed.
- This release does not include automatic data-retention deletion. Export data and monitor database capacity before it approaches the Free limit.

## 9. Local checks

```bash
python -m compileall -q app.py strata tests
pip install -r requirements-dev.txt
pytest -q tests
```

## Official documentation

- Supabase PostgreSQL connection modes: https://supabase.com/docs/guides/database/connecting-to-postgres
- GitHub scheduled workflows: https://docs.github.com/actions/using-workflows/events-that-trigger-workflows#schedule
- GitHub Actions billing: https://docs.github.com/billing/managing-billing-for-your-products/managing-billing-for-github-actions/about-billing-for-github-actions
- Streamlit Community Cloud deployment: https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy
- Streamlit app secrets: https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/secrets-management
- ACLED API: https://acleddata.com/api-documentation/getting-started
- NASA FIRMS API: https://firms.modaps.eosdis.nasa.gov/api/
- X Recent Search: https://docs.x.com/x-api/posts/search/introduction
- Telegram Bot API: https://core.telegram.org/bots/api
