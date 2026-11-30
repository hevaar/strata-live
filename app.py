from __future__ import annotations
import hmac
import os
from datetime import datetime, timezone, date, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

# Streamlit Community Cloud stores credentials in st.secrets. Copy simple root-level
# values into the environment before importing strata.db (which creates its engine
# at import time). Locally, ordinary environment variables continue to work.
st.set_page_config(page_title="STRATA Live", page_icon="◈", layout="wide")
try:
    for _key, _value in st.secrets.items():
        if isinstance(_value, (str, int, float, bool)):
            os.environ.setdefault(str(_key), str(_value))
except Exception:
    # No secrets file is normal during local development; APP_PASSWORD validation
    # below will explain if a required setting is absent.
    pass

from strata.config import load_config
from strata.db import SessionLocal, init_db, Article, Assessment, AssessmentOverride, SourceHealth
from strata.scoring import score_assessments, risk_label, apply_override, OVERRIDE_RULES

CFG = load_config()
THEATRES = CFG.get("theatres", [])
DOMAINS = CFG.get("domains", [])
THEATRE_NAMES = {t["id"]: t["name"] for t in THEATRES}
DOMAIN_NAMES = {d["id"]: d["name"] for d in DOMAINS}
BAGHDAD = ZoneInfo("Asia/Baghdad")


def authenticate() -> bool:
    expected = os.getenv("APP_PASSWORD", "")
    if not expected:
        st.error("STRATA is not protected yet. Set APP_PASSWORD in your cloud environment before exposing this dashboard.")
        st.stop()
    if st.session_state.get("authenticated"):
        return True
    st.title("STRATA Live")
    st.caption("Private geopolitical intelligence monitoring workspace")
    with st.form("login_form"):
        entered = st.text_input("Dashboard password", type="password")
        submitted = st.form_submit_button("Sign in", type="primary")
    if submitted:
        if hmac.compare_digest(entered.encode("utf-8"), expected.encode("utf-8")):
            st.session_state["authenticated"] = True
            st.rerun()
        st.error("Incorrect password.")
    st.stop()


authenticate()
init_db()


def get_session():
    return SessionLocal()


def local_time(value):
    if not value:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(BAGHDAD).strftime("%Y-%m-%d %H:%M") + " AST"


def get_latest_assessment(session, theatre_id: str):
    latest_date = session.query(Assessment.assessment_date).filter(
        Assessment.theatre_id == theatre_id
    ).order_by(Assessment.assessment_date.desc()).first()
    if not latest_date:
        return None, []
    selected_date = latest_date[0]
    records = session.query(Assessment).filter(
        Assessment.theatre_id == theatre_id,
        Assessment.assessment_date == selected_date
    ).all()
    return selected_date, records


def theatre_score(session, theatre_id: str):
    assess_date, records = get_latest_assessment(session, theatre_id)
    if not records:
        return assess_date, score_assessments(DOMAINS, [])
    return assess_date, score_assessments(DOMAINS, records)


def article_to_dict(a):
    return {
        "ID": a.id,
        "Collected (Baghdad)": local_time(a.collected_at),
        "Source time (Baghdad)": local_time(a.published_at),
        "Source": a.source_name,
        "Type": a.source_type,
        "Headline / observation": a.title,
        "Theatres": ", ".join(THEATRE_NAMES.get(x, x) for x in (a.theatre_tags or [])),
        "Review": a.review_status,
        "Confidence": a.confidence,
        "Priority review": "YES" if a.priority_review else "No",
        "URL": a.url or "",
    }


with get_session() as session:
    articles_total = session.query(Article).count()
    unreviewed_total = session.query(Article).filter(Article.review_status == "Unreviewed").count()
    priority_total = session.query(Article).filter(Article.priority_review.is_(True), Article.review_status == "Unreviewed").count()
    latest_collected = session.query(Article.collected_at).order_by(Article.collected_at.desc()).first()
    latest_collected = latest_collected[0] if latest_collected else None

st.sidebar.title("STRATA Live")
st.sidebar.caption("Strategic Tension & Readiness Assessment")
page = st.sidebar.radio("Workspace", ["Overview", "Live intelligence", "Review queue", "STRATA assessments", "Source health", "Methodology & setup"])
st.sidebar.divider()
st.sidebar.write("**System status**")
st.sidebar.metric("Stored source items", f"{articles_total:,}")
st.sidebar.metric("Awaiting review", f"{unreviewed_total:,}")
st.sidebar.metric("Priority review flags", f"{priority_total:,}")
st.sidebar.caption(f"Latest collection: {local_time(latest_collected)}")
if st.sidebar.button("Sign out"):
    st.session_state.pop("authenticated", None)
    st.rerun()

@st.fragment(run_every="60s")
def render_workspace():
    st.title("STRATA Live")
    st.caption("Live source collection · evidence review · analyst-maintained escalation assessments")

    if page == "Overview":
        st.subheader("Theatre overview")
        st.caption("Every theatre is displayed independently. Scores are analyst-entered and are not automatically inferred from headlines.")
        cards = st.columns(3)
        with get_session() as session:
            for i, theatre in enumerate(THEATRES):
                assess_date, result = theatre_score(session, theatre["id"])
                override = session.query(AssessmentOverride).filter(
                    AssessmentOverride.theatre_id == theatre["id"]
                ).one_or_none()
                result = apply_override(result, override)
                label = ("CRITICAL / VERIFIED OVERRIDE" if result["override_applied"]
                         else risk_label(result["score"], result["coverage"]))
                with cards[i % 3]:
                    with st.container(border=True):
                        st.markdown(f"**{theatre['name']}**")
                        effective = result["effective_score"]
                        if effective is None:
                            st.metric("STRATA score", "Insufficient coverage")
                        else:
                            st.metric("STRATA score", f"{effective:.1f}/100",
                                      delta=f"Momentum {result['momentum']:+.2f}" if result["momentum"] is not None else None)
                        st.write(label)
                        st.progress(min(1.0, result["coverage"]))
                        st.caption(f"Coverage {result['coverage']:.0%} · Convergent domains {result['convergent_domains']} · Assessment date {assess_date or '—'}")
                        if result["override_applied"]:
                            st.warning(f"Manual override: {result['override_label']}")
        st.divider()
        left, right = st.columns([1.3, 1])
        with left:
            st.subheader("Latest incoming intelligence")
            with get_session() as session:
                rows = session.query(Article).order_by(Article.collected_at.desc()).limit(15).all()
                if rows:
                    for a in rows:
                        with st.container(border=True):
                            flags = []
                            if a.priority_review: flags.append("PRIORITY REVIEW")
                            flags.append(a.review_status.upper())
                            st.caption(" · ".join(flags) + f" | {a.source_name} | {local_time(a.collected_at)}")
                            st.markdown(f"**{a.title}**")
                            if a.snippet:
                                st.write(a.snippet[:380] + ("…" if len(a.snippet) > 380 else ""))
                            st.caption("Theatres: " + (", ".join(THEATRE_NAMES.get(x, x) for x in (a.theatre_tags or [])) or "Unclassified"))
                            if a.url:
                                st.markdown(f"[Open original source]({a.url})")
                else:
                    st.info("No source items have been collected yet. Start the worker and verify GDELT/RSS source health.")
        with right:
            st.subheader("Collection overview")
            with get_session() as session:
                health = session.query(SourceHealth).order_by(SourceHealth.source_name.asc()).all()
                if health:
                    hdf = pd.DataFrame([{
                        "Connector": h.source_name,
                        "Status": "OK" if h.ok else "ERROR",
                        "Last success": local_time(h.last_success),
                        "New items": h.items_added,
                        "Message": h.message or "",
                    } for h in health])
                    st.dataframe(hdf, use_container_width=True, hide_index=True)
                else:
                    st.info("No connector check-ins yet.")
            st.warning("A green connector status means the last request succeeded. It does not mean the underlying reports were verified.")

    elif page == "Live intelligence":
        st.subheader("Incoming source items")
        theatre_options = {"All theatres": None} | {t["name"]: t["id"] for t in THEATRES}
        c1, c2, c3 = st.columns([1, 1, 1])
        theatre_name = c1.selectbox("Theatre", list(theatre_options.keys()))
        lookback = c2.selectbox("Time window", ["24 hours", "72 hours", "7 days", "30 days", "All stored"], index=2)
        status_filter = c3.selectbox("Review status", ["All", "Unreviewed", "Single-source", "Corroborated", "Verified", "Debunked"])
        cutoff_map = {"24 hours": timedelta(hours=24), "72 hours": timedelta(hours=72), "7 days": timedelta(days=7), "30 days": timedelta(days=30)}
        with get_session() as session:
            q = session.query(Article).order_by(Article.collected_at.desc()).limit(2000)
            rows = q.all()
            if theatre_options[theatre_name]:
                rows = [a for a in rows if theatre_options[theatre_name] in (a.theatre_tags or [])]
            if lookback != "All stored":
                cutoff = datetime.now(timezone.utc) - cutoff_map[lookback]
                rows = [a for a in rows if a.collected_at and (a.collected_at.replace(tzinfo=timezone.utc) if a.collected_at.tzinfo is None else a.collected_at) >= cutoff]
            if status_filter != "All":
                rows = [a for a in rows if a.review_status == status_filter]
            if rows:
                df = pd.DataFrame([article_to_dict(a) for a in rows])
                st.dataframe(df, use_container_width=True, hide_index=True,
                             column_config={"URL": st.column_config.LinkColumn("Original source", display_text="Open")},
                             height=560)
                csv_data = df.to_csv(index=False).encode("utf-8")
                st.download_button("Export filtered items (CSV)", csv_data, "strata_live_items.csv", "text/csv")
            else:
                st.info("No items match this filter.")
            geo = [a for a in rows if a.latitude is not None and a.longitude is not None]
            if geo:
                st.subheader("Geolocated source observations")
                map_df = pd.DataFrame([{"lat": a.latitude, "lon": a.longitude, "title": a.title} for a in geo])
                st.map(map_df, latitude="lat", longitude="lon", size=20)
                st.caption("Map points may include ACLED conflict-event locations and NASA thermal anomalies. These are not automatically verified attacks.")

    elif page == "Review queue":
        st.subheader("Human verification and event triage")
        st.warning("Automated collection never marks a report verified. Review original evidence, confirm dates/locations, and distinguish independent sources from reposts.")
        with get_session() as session:
            rows = session.query(Article).filter(Article.review_status == "Unreviewed").order_by(Article.priority_review.desc(), Article.collected_at.desc()).limit(1000).all()
            if not rows:
                st.success("The review queue is empty.")
            else:
                labels = {f"#{a.id} · {'[PRIORITY] ' if a.priority_review else ''}{a.source_name} · {a.title[:100]}": a.id for a in rows}
                chosen_label = st.selectbox("Select a source item", list(labels.keys()))
                selected = session.get(Article, labels[chosen_label])
                st.markdown(f"### {selected.title}")
                st.write(selected.snippet or "No snippet supplied by source.")
                st.write(f"**Source:** {selected.source_name}  ·  **Type:** {selected.source_type}  ·  **Collected:** {local_time(selected.collected_at)}")
                st.write("**Theatres:** " + (", ".join(THEATRE_NAMES.get(x, x) for x in (selected.theatre_tags or [])) or "Unclassified"))
                if selected.url:
                    st.markdown(f"[Open original source]({selected.url})")
                with st.form("review_form"):
                    status = st.selectbox("Evidence status", ["Unreviewed", "Single-source", "Corroborated", "Verified", "Debunked"], index=0)
                    quality = st.selectbox("Source quality", ["A", "B", "C", "D"], index=["A", "B", "C", "D"].index(selected.source_quality or "C"))
                    confidence = st.selectbox("Assessment confidence", ["Unassessed", "High", "Medium", "Low", "Unverified"])
                    assigned_theatres = st.multiselect("Assign theatre(s)", options=[t["id"] for t in THEATRES],
                        default=selected.theatre_tags or [], format_func=lambda x: THEATRE_NAMES.get(x, x))
                    severity = st.select_slider("Event severity (triage, not STRATA domain score)", options=[0, 1, 2, 3, 4, 5], value=selected.severity if selected.severity is not None else 1)
                    domain_options = ["Not assigned"] + [d["name"] for d in DOMAINS]
                    domain_choice = st.selectbox("Relevant STRATA domain", domain_options,
                        index=(domain_options.index(DOMAIN_NAMES.get(selected.domain, "Not assigned")) if selected.domain and DOMAIN_NAMES.get(selected.domain) in domain_options else 0))
                    notes = st.text_area("What is established? Record evidence, time and location.", value=selected.analyst_notes or "")
                    alternative = st.text_area("Alternative explanation / disconfirming evidence", value=selected.alternative_explanation or "")
                    corroboration = st.text_area("Independent corroborating sources (one URL / source family per line; exclude reposts)", value=selected.corroboration_sources or "")
                    group_id = st.text_input("Manual event-group ID (optional; use the same ID for reports about the same event)", value=selected.event_group_id or "")
                    save = st.form_submit_button("Save review", type="primary")
                if save:
                    selected.review_status = status
                    selected.source_quality = quality
                    selected.confidence = confidence
                    selected.theatre_tags = assigned_theatres
                    selected.severity = int(severity)
                    selected.domain = next((d["id"] for d in DOMAINS if d["name"] == domain_choice), None)
                    selected.analyst_notes = notes
                    selected.alternative_explanation = alternative
                    selected.corroboration_sources = corroboration
                    selected.event_group_id = group_id.strip() or None
                    session.commit()
                    st.success("Review saved.")
                    st.rerun()

    elif page == "STRATA assessments":
        st.subheader("Analyst-maintained escalation assessments")
        st.info("Incoming articles do not automatically change STRATA. Complete the ten-domain assessment using corroborated evidence. Blank domains remain unassessed; zero means you reviewed the domain and found baseline conditions.")
        theatre_by_name = {t["name"]: t["id"] for t in THEATRES}
        chosen_theatre = st.selectbox("Theatre to assess", list(theatre_by_name.keys()))
        theatre_id = theatre_by_name[chosen_theatre]
        with get_session() as session:
            assessment_day = st.date_input("Assessment date", value=date.today())
            prior_records = session.query(Assessment).filter(
                Assessment.theatre_id == theatre_id,
                Assessment.assessment_date == assessment_day
            ).all()
            prior = {r.domain_id: r for r in prior_records}
            with st.form("assessment_form"):
                values = {}
                for d in DOMAINS:
                    existing = prior.get(d["id"])
                    with st.expander(f"{d['name']} — weight {d['weight']}%", expanded=False):
                        include_domain = st.checkbox(
                            "Include this domain in today's assessment (otherwise it remains unknown)",
                            value=existing is not None,
                            key=f"include_{theatre_id}_{assessment_day.isoformat()}_{d['id']}"
                        )
                        severity = st.slider("Severity (0–5)", min_value=0, max_value=5,
                                             value=int(existing.severity) if existing else 0,
                                             key=f"sev_{theatre_id}_{assessment_day.isoformat()}_{d['id']}")
                        confidence_options = ["High", "Medium", "Low", "Unverified"]
                        confidence = st.selectbox("Evidence confidence", confidence_options,
                                                  index=confidence_options.index(existing.confidence) if existing and existing.confidence in confidence_options else 1,
                                                  key=f"conf_{theatre_id}_{assessment_day.isoformat()}_{d['id']}")
                        trend_options = ["Sharp easing", "Easing", "Stable", "Worsening", "Sharp worsening"]
                        trend = st.selectbox("Trend", trend_options,
                                             index=trend_options.index(existing.trend) if existing and existing.trend in trend_options else 2,
                                             key=f"trend_{theatre_id}_{assessment_day.isoformat()}_{d['id']}")
                        summary = st.text_area("Evidence summary", value=existing.evidence_summary or "" if existing else "", key=f"sum_{theatre_id}_{assessment_day.isoformat()}_{d['id']}")
                        links = st.text_input("Evidence URLs / Event IDs", value=existing.evidence_urls or "" if existing else "", key=f"links_{theatre_id}_{assessment_day.isoformat()}_{d['id']}")
                        alternative = st.text_area("Alternative explanation", value=existing.alternative_explanation or "" if existing else "", key=f"alt_{theatre_id}_{assessment_day.isoformat()}_{d['id']}")
                        values[d["id"]] = (include_domain, severity, confidence, trend, summary, links, alternative)
                save_assessment = st.form_submit_button("Save theatre assessment", type="primary")
            if save_assessment:
                for domain_id, entry in values.items():
                    include_domain, severity, confidence, trend, summary, links, alternative = entry
                    row = session.query(Assessment).filter(
                        Assessment.theatre_id == theatre_id,
                        Assessment.domain_id == domain_id,
                        Assessment.assessment_date == assessment_day
                    ).one_or_none()
                    if not include_domain:
                        if row is not None:
                            session.delete(row)
                        continue
                    if row is None:
                        row = Assessment(theatre_id=theatre_id, domain_id=domain_id, assessment_date=assessment_day,
                                         severity=severity, confidence=confidence, trend=trend)
                        session.add(row)
                    row.severity = severity
                    row.confidence = confidence
                    row.trend = trend
                    row.evidence_summary = summary
                    row.evidence_urls = links
                    row.alternative_explanation = alternative
                    row.updated_at = datetime.now(timezone.utc)
                session.commit()
                st.success("Assessment saved.")
                st.rerun()
            current_date, current_records = get_latest_assessment(session, theatre_id)
            result = score_assessments(DOMAINS, current_records)
            override = session.query(AssessmentOverride).filter(
                AssessmentOverride.theatre_id == theatre_id
            ).one_or_none()
            result = apply_override(result, override)
            st.divider()
            st.subheader(f"Current result — {chosen_theatre}")
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("STRATA score", f"{result['effective_score']:.1f}/100" if result["effective_score"] is not None else "Insufficient coverage")
            c2.metric("Coverage", f"{result['coverage']:.0%}")
            c3.metric("Momentum", f"{result['momentum']:+.2f}" if result["momentum"] is not None else "—")
            c4.metric("Convergent domains", result["convergent_domains"])
            st.write("CRITICAL / VERIFIED OVERRIDE" if result["override_applied"] else risk_label(result["score"], result["coverage"]))
            st.dataframe(pd.DataFrame(result["details"]), use_container_width=True, hide_index=True)
            if result["coverage"] < 0.60 and not result["override_applied"]:
                st.warning("Score withheld: less than 60% of domain weighting has been assessed. Unchecked domains remain unknown, not baseline.")
            if result["override_applied"]:
                st.warning(f"Manual override active: {result['override_label']}. This floor is analyst-confirmed and requires documented evidence plus two independent corroborating source references.")

            st.divider()
            st.subheader("Manual exceptional-event override")
            st.caption("Do not use for rumours or a single social-media claim. This is a documented analyst judgement, not an automatic trigger.")
            with st.form(f"override_form_{theatre_id}"):
                trigger_labels = {key: value["label"] for key, value in OVERRIDE_RULES.items()}
                trigger_id = st.selectbox("Exceptional-event trigger", list(trigger_labels.keys()),
                                          format_func=lambda x: f"{trigger_labels[x]} (floor {OVERRIDE_RULES[x]['floor']})",
                                          index=list(trigger_labels.keys()).index(override.trigger_id) if override and override.trigger_id in trigger_labels else 0)
                override_active = st.checkbox("Apply override", value=bool(override.active) if override else False)
                override_confirmed = st.checkbox("I have independently reviewed the evidence and confirm the trigger qualifies", value=bool(override.analyst_confirmed) if override else False)
                override_evidence = st.text_input("Primary evidence URL", value=override.evidence_url or "" if override else "")
                override_corroborators = st.text_area("Two or more independent corroborating source URLs (one per line)", value=override.corroboration_sources or "" if override else "")
                override_qualification = st.text_area("Why does the evidence meet this trigger? Include dates, actors, geography and what is independently established.", value=override.qualification or "" if override else "")
                save_override = st.form_submit_button("Save override configuration")
            if save_override:
                row = session.query(AssessmentOverride).filter(AssessmentOverride.theatre_id == theatre_id).one_or_none()
                if row is None:
                    row = AssessmentOverride(theatre_id=theatre_id, trigger_id=trigger_id)
                    session.add(row)
                row.trigger_id = trigger_id
                row.active = override_active
                row.analyst_confirmed = override_confirmed
                row.evidence_url = override_evidence.strip() or None
                row.corroboration_sources = override_corroborators.strip() or None
                row.qualification = override_qualification.strip() or None
                row.updated_at = datetime.now(timezone.utc)
                session.commit()
                st.success("Override configuration saved. The floor is applied only if all evidence requirements pass.")
                st.rerun()

            st.divider()
            st.subheader("Historical STRATA trend")
            historical = session.query(Assessment).filter(
                Assessment.theatre_id == theatre_id
            ).order_by(Assessment.assessment_date.asc()).all()
            by_day = {}
            for record in historical:
                by_day.setdefault(record.assessment_date, []).append(record)
            history_rows = []
            for day, day_records in sorted(by_day.items()):
                day_result = score_assessments(DOMAINS, day_records)
                if day_result["score"] is not None:
                    history_rows.append({"Date": day, "STRATA score": day_result["score"], "Coverage": day_result["coverage"]})
            if history_rows:
                history_df = pd.DataFrame(history_rows).set_index("Date")
                st.line_chart(history_df[["STRATA score"]])
                st.dataframe(history_df.reset_index(), use_container_width=True, hide_index=True)
            else:
                st.info("Historical trend will appear after you save assessments on multiple dates.")

    elif page == "Source health":
        st.subheader("Connector health and collection latency")
        connector_status = [
            {"Connector": "GDELT DOC API", "Configured": os.getenv("GDELT_ENABLED", "true").lower() in {"1", "true", "yes", "on"}},
            {"Connector": "Configured RSS feeds", "Configured": bool(CFG.get("feeds"))},
            {"Connector": "X API v2", "Configured": bool(os.getenv("X_BEARER_TOKEN"))},
            {"Connector": "ACLED API", "Configured": bool(os.getenv("ACLED_USERNAME") and os.getenv("ACLED_PASSWORD"))},
            {"Connector": "NASA FIRMS", "Configured": bool(os.getenv("FIRMS_MAP_KEY"))},
            {"Connector": "Telegram intake", "Configured": bool(os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_INGEST_ENABLED", "false").lower() in {"1", "true", "yes", "on"} and os.getenv("TELEGRAM_ALLOWED_CHAT_IDS"))},
            {"Connector": "Telegram alerts", "Configured": bool(os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_ALERT_CHAT_ID"))},
        ]
        st.markdown("**Configuration readiness**")
        st.dataframe(pd.DataFrame(connector_status), use_container_width=True, hide_index=True)
        with get_session() as session:
            rows = session.query(SourceHealth).order_by(SourceHealth.source_name.asc()).all()
            if rows:
                df = pd.DataFrame([{
                    "Connector": r.source_name,
                    "Last attempt (Baghdad)": local_time(r.last_attempt),
                    "Last success (Baghdad)": local_time(r.last_success),
                    "Status": "OK" if r.ok else "ERROR",
                    "New items in last run": r.items_added,
                    "Message": r.message or "",
                } for r in rows])
                st.dataframe(df, use_container_width=True, hide_index=True)
            else:
                st.info("The worker has not reported a collection cycle yet.")
        st.markdown("**Expected schedules**")
        st.write(f"GDELT / RSS / X: {CFG['app'].get('poll_interval_seconds', 900) // 60} minutes")
        st.write(f"ACLED: {CFG['app'].get('acled_interval_seconds', 14400) // 3600} hours")
        st.write(f"NASA FIRMS: {CFG['app'].get('firms_interval_seconds', 3600) // 60} minutes")
        st.write("Telegram intake: near-continuous short polling, only when enabled and authorised.")

    else:
        st.subheader("Methodology, connectors and limitations")
        st.markdown("""
    ### Evidence workflow
    1. Collect the original source item and preserve its URL, source name, timestamp and theatre tags.
    2. De-duplicate by canonical URL. Reposts do not count as independent corroboration.
    3. Put keyword matches into a **priority review** queue. This is an attention signal, not a factual verdict.
    4. A reviewer checks the original publication, date, location, imagery/document provenance and independent corroboration.
    5. Only the analyst-maintained ten-domain assessment changes the STRATA score.

    ### Confidence and scoring
    - High = 1.00; Medium = 0.80; Low = 0.55; Unverified = 0.25.
    - Domain contribution = weight × severity/5 × confidence factor.
    - Coverage = assessed domain weight / 100.
    - The composite score is withheld below 60% coverage.
    - The score is not a probability of war and should not be read as a countdown.

    ### Connector limitations
    - **GDELT:** multilingual media discovery, not independent verification. The worker polls overlapping one-hour windows every 15 minutes to reduce gaps and deduplicates exact URLs.
    - **RSS:** publisher-specific feed URLs can change; edit `config.yaml` and monitor Source health.
    - **X:** requires an approved developer app and bearer token. Recent Search only reaches the preceding seven days; commercial terms and limits apply.
    - **ACLED:** requires a myACLED account and OAuth credentials. ACLED's reporting cadence is not equivalent to real-time event detection.
    - **NASA FIRMS:** requires a free MAP_KEY. Thermal anomalies can be fires, industrial activity or other heat sources; they are never automatically classified as attacks.
    - **Telegram:** the bot receives forwarded messages or posts from channels it has access to. It cannot read arbitrary Telegram channels without permission.

    ### Security
    Use a strong unique `APP_PASSWORD`. For stronger protection, put the Render service behind Cloudflare Access or another identity-aware access layer. Never commit API tokens or database credentials to Git.
        """)
        st.markdown("**Official technical documentation**")
        st.markdown("- [GDELT DOC API guide](https://gdeltcloud.com/gdelt-api)")
        st.markdown("- [ACLED API authentication](https://acleddata.com/api-documentation/getting-started)")
        st.markdown("- [NASA FIRMS API](https://firms.modaps.eosdis.nasa.gov/api/)")
        st.markdown("- [X Recent Search](https://docs.x.com/x-api/posts/search/introduction)")
        st.markdown("- [Telegram Bot API](https://core.telegram.org/bots/api)")
        st.markdown("- [Render Blueprint specification](https://render.com/docs/blueprint-spec)")

    st.caption("STRATA Live is an open-source intelligence triage and structured-analysis aid. It is not a classified feed, an autonomous intelligence service, or a substitute for human verification.")


render_workspace()
