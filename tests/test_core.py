from types import SimpleNamespace
from strata.config import load_config
from strata.scoring import score_assessments, risk_label
from strata.collectors import _feed_entries, canonical_url


def test_default_theatres_and_weights():
    cfg = load_config()
    assert len(cfg["theatres"]) == 6
    assert sum(d["weight"] for d in cfg["domains"]) == 100


def test_rss_and_atom_parsing():
    rss = """<rss><channel><item><title>Headline</title><link>https://example.org/a</link><description>Summary</description><pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate></item></channel></rss>"""
    item = _feed_entries(rss)[0]
    assert item["title"] == "Headline"
    assert item["link"] == "https://example.org/a"
    atom = """<feed xmlns='http://www.w3.org/2005/Atom'><entry><title>Atom headline</title><link href='https://example.org/b'/><summary>Text</summary><updated>2026-11-30T10:00:00Z</updated></entry></feed>"""
    assert _feed_entries(atom)[0]["link"] == "https://example.org/b"


def test_tracking_parameters_are_removed_from_urls():
    assert canonical_url("https://example.org/a?utm_source=x&ok=1") == "https://example.org/a?ok=1"


def test_confidence_adjusted_score_and_coverage_gate():
    cfg = load_config()
    records = [SimpleNamespace(domain_id=d["id"], severity=2, confidence="Medium", trend="Stable") for d in cfg["domains"]]
    result = score_assessments(cfg["domains"], records)
    assert result["coverage"] == 1.0
    assert result["score"] == 32.0
    assert risk_label(result["score"], result["coverage"]) == "ELEVATED WATCH"
    partial = [SimpleNamespace(domain_id=cfg["domains"][0]["id"], severity=5, confidence="High", trend="Worsening")]
    partial_result = score_assessments(cfg["domains"], partial)
    assert partial_result["score"] is None
    assert risk_label(partial_result["score"], partial_result["coverage"]) == "INSUFFICIENT COVERAGE"


def test_provider_native_ids_prevent_generic_url_deduplication():
    from strata.collectors import fingerprint_for
    first = {"source_name": "ACLED", "url": "https://acleddata.com/", "external_id": "IRQ123"}
    second = {"source_name": "ACLED", "url": "https://acleddata.com/", "external_id": "IRQ124"}
    assert fingerprint_for(first) != fingerprint_for(second)


def test_manual_override_requires_two_independent_sources_and_confirmation():
    from strata.scoring import apply_override
    result = {"score": None, "provisional_score": 32.0, "coverage": 0.5}
    base = SimpleNamespace(
        active=True, analyst_confirmed=True, trigger_id="direct_state_exchange",
        evidence_url="https://example.org/primary", corroboration_sources="https://a.example/report\nhttps://b.example/report",
        qualification="A direct exchange is established by separate evidence and dated official records."
    )
    applied = apply_override(result, base)
    assert applied["override_applied"] is True
    assert applied["effective_score"] == 75.0
    base.corroboration_sources = "https://a.example/report"
    rejected = apply_override(result, base)
    assert rejected["override_applied"] is False
    assert rejected["effective_score"] is None


def test_store_item_uses_external_ids_and_merges_theatre_tags():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from strata.db import Base, Article
    from strata.collectors import store_item

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    LocalSession = sessionmaker(bind=engine)
    with LocalSession() as session:
        common = {"source_name": "ACLED", "source_type": "ACLED", "url": "https://acleddata.com/",
                  "published_at": None, "source_quality": "B", "snippet": "event detail"}
        one, inserted_one = store_item(session, {**common, "external_id": "EVT-1", "title": "Event one", "theatre_tags": ["global"]}, [])
        two, inserted_two = store_item(session, {**common, "external_id": "EVT-2", "title": "Event two", "theatre_tags": ["middle_east"]}, [])
        _, duplicate = store_item(session, {**common, "external_id": "EVT-1", "title": "Event one", "theatre_tags": ["iraq_kurdistan"]}, [])
        session.commit()
        assert inserted_one and inserted_two
        assert not duplicate
        assert session.query(Article).count() == 2
        saved = session.query(Article).filter(Article.title == "Event one").one()
        assert set(saved.theatre_tags) == {"global", "iraq_kurdistan"}



def test_webpage_headline_extraction_respects_path_prefixes():
    from strata.collectors import extract_webpage_entries

    html = """
    <html><body>
      <nav><a href="/dmi-en/activities/categories/news/">All news</a></nav>
      <article>
        <a href="/dmi-en/activities/news-and-press-releases/2026/january/official-announcement/">
          Government announces new regional security coordination agreement
        </a>
        <p>The Department issued a statement about the agreement.</p>
        <time datetime="2026-01-12T10:00:00Z">12 January 2026</time>
      </article>
      <article>
        <a href="https://example.org/unrelated">An unrelated external article with a long enough headline</a>
      </article>
    </body></html>
    """
    page_cfg = {
        "path_prefixes": ["/dmi-en/activities/news-and-press-releases/"]
    }
    entries = extract_webpage_entries(
        html, "https://gov.krd/dmi-en/activities/categories/news/", page_cfg
    )
    assert len(entries) == 1
    assert entries[0]["title"].startswith("Government announces")
    assert entries[0]["link"].startswith("https://gov.krd/dmi-en/")


def test_gdelt_theatre_rotation_returns_one_theatre_and_advances_cursor():
    from strata.worker import select_rotating_theatre

    theatres = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    selected, next_cursor = select_rotating_theatre(theatres, 1)
    assert selected == [{"id": "b"}]
    assert next_cursor == 2
    selected, next_cursor = select_rotating_theatre(theatres, 2)
    assert selected == [{"id": "c"}]
    assert next_cursor == 0
    selected, next_cursor = select_rotating_theatre(theatres, 9)
    assert selected == [{"id": "a"}]
    assert next_cursor == 1
    assert select_rotating_theatre([], 0) == ([], 0)


def test_source_mix_includes_primary_and_state_aligned_provenance_without_mainstream_default_feeds():
    cfg = load_config()
    names = {f["name"] for f in cfg.get("feeds", [])}
    assert "IRNA — English" in names
    assert "Press TV" in names
    assert "RT — English" in names
    assert "Sputnik International" in names
    assert "Xinhua — World" in names
    assert "US Department of Defense — News Releases" in names
    assert not any(name.startswith(("BBC", "Al Jazeera", "The Guardian")) for name in names)
    assert any(p["name"].startswith("Israel Defense Forces") for p in cfg.get("web_pages", []))
    assert any(p["name"].startswith("Kurdistan Regional Government") for p in cfg.get("web_pages", []))



def test_source_credibility_is_left_unassessed_for_analyst_review():
    cfg = load_config()
    for item in cfg.get("feeds", []) + cfg.get("web_pages", []):
        assert item.get("source_quality") == "U"
        assert item.get("source_class")
        assert item.get("origin_country")
        assert item.get("perspective_note")
