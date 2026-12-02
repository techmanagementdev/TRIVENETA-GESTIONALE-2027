"""Unit tests for project news helpers (no network / no DB)."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.project import Phase, Project
from app.services.project_news_service import (
    article_matches_categories,
    build_topic_query,
    enrich_articles_with_preview_images,
    extract_preview_image_from_html,
    favicon_image_url,
    fetch_rapidapi_news,
    global_fetch_catalog_ids,
    infer_catalog_category,
    is_likely_favicon_url,
    keyword_relevance_score,
    normalize_categories,
    normalize_category_id,
    normalize_rapidapi_articles,
    resolve_display_image_url,
    to_rapidapi_category,
)


def test_normalize_rapidapi_nested_results():
    payload = {
        "response": {
            "data": {
                "results": [
                    {
                        "title": "BCE e tassi",
                        "url": "https://www.ilsole24ore.com/art/bce",
                        "site": "ilsole24ore.com",
                        "text": "La BCE mantiene i tassi.",
                        "published": "2026-07-20T10:00:00Z",
                        "image": "https://example.com/img.jpg",
                    },
                    {
                        "headline": "Missing url skipped",
                    },
                ]
            }
        }
    }
    arts = normalize_rapidapi_articles(payload)
    assert len(arts) == 1
    assert arts[0]["title"] == "BCE e tassi"
    assert arts[0]["source"] == "ilsole24ore.com"
    assert arts[0]["trusted"] is True
    assert arts[0]["image_url"] == "https://example.com/img.jpg"
    assert isinstance(arts[0]["published_at"], datetime)


def test_normalize_global_economy_news_response_data():
    """Live RapidAPI Global Economy News shape: response.data[] with site/domain/text — no images."""
    payload = {
        "response": {
            "totalResults": 2,
            "next_category": "fiat",
            "next_country": "us",
            "data": [
                {
                    "id": "a63fe1501b9a26512187b35aaf5e01de",
                    "site": "reuters.com",
                    "site_country": "us",
                    "title": "Fed holds rates",
                    "text": "The Federal Reserve kept rates unchanged.",
                    "domain": "reuters.com",
                    "url": "https://www.reuters.com/markets/fed",
                    "published": 1720000000000,
                    "author": "Reuters Staff",
                },
                {
                    "id": "skip-me",
                    "title": "No url skipped",
                    "text": "x",
                    "site": "example.com",
                },
            ],
        }
    }
    arts = normalize_rapidapi_articles(payload)
    assert len(arts) == 1
    assert arts[0]["external_id"] == "a63fe1501b9a26512187b35aaf5e01de"
    assert arts[0]["title"] == "Fed holds rates"
    assert arts[0]["source"] == "reuters.com"
    assert arts[0]["trusted"] is True
    # TrawlingWeb live payload has no image field.
    assert arts[0]["image_url"] is None
    assert isinstance(arts[0]["published_at"], datetime)


def test_normalize_parses_urlToImage_when_present():
    payload = {
        "articles": [
            {
                "title": "With image",
                "url": "https://ansa.it/a",
                "urlToImage": "https://cdn.example.com/a.jpg",
                "site": "ansa.it",
            }
        ]
    }
    arts = normalize_rapidapi_articles(payload)
    assert arts[0]["image_url"] == "https://cdn.example.com/a.jpg"


def test_favicon_and_display_image_fallback():
    assert favicon_image_url("https://www.reuters.com/markets/fed") == (
        "https://www.google.com/s2/favicons?domain=reuters.com&sz=128"
    )
    assert resolve_display_image_url(
        "https://cdn.example.com/photo.jpg", "https://reuters.com/x"
    ) == "https://cdn.example.com/photo.jpg"
    # Missing / favicon-only URLs stay null — UI applies favicon as last resort.
    assert resolve_display_image_url(None, "https://www.bloomberg.com/news/a") is None
    assert (
        resolve_display_image_url(
            "https://www.google.com/s2/favicons?domain=bloomberg.com&sz=128",
            "https://www.bloomberg.com/news/a",
        )
        is None
    )
    assert is_likely_favicon_url(
        "https://www.google.com/s2/favicons?domain=reuters.com&sz=128"
    )
    assert not is_likely_favicon_url("https://cdn.example.com/photo.jpg")
    # Publisher logos / touch icons must not be treated as article heroes.
    assert is_likely_favicon_url(
        "https://www.lastampastatic.it/cless/lastampa/2021-v1/img/logo-social.png"
    )
    assert is_likely_favicon_url(
        "https://www.lastampastatic.it/cless/lastampa/2021-v1/img/apple-touch-icon-152.png"
    )
    assert is_likely_favicon_url("https://cdn.example.com/icons/android-chrome-192x192.png")
    assert is_likely_favicon_url("https://i2.res.24o.it/img2015/Logo_Il_Sole_24_Ore.png")
    assert (
        resolve_display_image_url(
            "https://www.lastampastatic.it/cless/lastampa/2021-v1/img/logo-social.png",
            "https://www.lastampa.it/a",
        )
        is None
    )
    # Real article heroes (large dims / photo paths) stay accepted.
    assert not is_likely_favicon_url(
        "https://www.gedistatic.it/content/gnn/img/lastampa/2026/07/23/hero-1200x630.jpg"
    )


def test_extract_preview_image_prefers_og_image():
    html = """
    <html><head>
      <meta property="og:title" content="Title"/>
      <meta property="og:image" content="https://cdn.example.com/hero.jpg"/>
      <meta name="twitter:image" content="https://cdn.example.com/tw.jpg"/>
      <link rel="image_src" href="https://cdn.example.com/link.jpg"/>
    </head></html>
    """
    assert (
        extract_preview_image_from_html(html, "https://www.example.com/a")
        == "https://cdn.example.com/hero.jpg"
    )


def test_extract_preview_image_twitter_then_image_src():
    html_tw = """
    <html><head>
      <meta name="twitter:image" content="https://cdn.example.com/tw.jpg"/>
    </head></html>
    """
    assert extract_preview_image_from_html(html_tw) == "https://cdn.example.com/tw.jpg"

    html_link = """
    <html><head>
      <link rel="image_src" href="/media/preview.png"/>
    </head></html>
    """
    assert (
        extract_preview_image_from_html(html_link, "https://news.example.com/story")
        == "https://news.example.com/media/preview.png"
    )


def test_extract_preview_image_skips_favicon_and_data_uri():
    html = """
    <html><head>
      <meta property="og:image" content="data:image/png;base64,aaa"/>
      <meta name="twitter:image" content="https://example.com/favicon.ico"/>
      <link rel="image_src" href="https://cdn.example.com/real.jpg"/>
    </head></html>
    """
    assert extract_preview_image_from_html(html) == "https://cdn.example.com/real.jpg"
    assert extract_preview_image_from_html("") is None
    assert extract_preview_image_from_html("<html></html>") is None


def test_extract_preview_image_rejects_logo_og_image():
    """Section pages often set og:image to the publisher logo — skip it."""
    html = """
    <html><head>
      <meta property="og:image"
        content="https://www.lastampastatic.it/cless/lastampa/2021-v1/img/logo-social.png"/>
      <meta name="twitter:image"
        content="https://cdn.example.com/article-hero.jpg"/>
    </head></html>
    """
    assert extract_preview_image_from_html(html) == "https://cdn.example.com/article-hero.jpg"

    logo_only = """
    <html><head>
      <meta property="og:image"
        content="https://www.lastampastatic.it/cless/lastampa/2021-v1/img/logo-social.png"/>
    </head></html>
    """
    assert extract_preview_image_from_html(logo_only) is None


def test_extract_preview_image_jsonld_imageobject():
    html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@type": "NewsArticle",
        "headline": "Story",
        "image": {
          "@type": "ImageObject",
          "url": "https://cdn.example.com/schema-hero.jpg"
        }
      }
      </script>
    </head></html>
    """
    assert (
        extract_preview_image_from_html(html) == "https://cdn.example.com/schema-hero.jpg"
    )


def test_extract_preview_image_unescapes_entities():
    html = """
    <meta property="og:image"
      content="https://cdn.example.com/a.jpg?x=1&amp;y=2"/>
    """
    assert (
        extract_preview_image_from_html(html)
        == "https://cdn.example.com/a.jpg?x=1&y=2"
    )


@pytest.mark.asyncio
async def test_enrich_articles_with_preview_images_fills_missing():
    arts = [
        {
            "title": "Has image",
            "url": "https://example.com/a",
            "image_url": "https://cdn.example.com/a.jpg",
        },
        {
            "title": "Needs image",
            "url": "https://example.com/b",
            "image_url": None,
        },
        {
            "title": "Blocked",
            "url": "https://example.com/c",
            "image_url": None,
        },
    ]

    html_ok = (
        '<html><head><meta property="og:image" '
        'content="https://cdn.example.com/b-hero.jpg"/></head></html>'
    )

    class FakeResp:
        def __init__(self, status_code: int, text: str = "", url: str = ""):
            self.status_code = status_code
            self.text = text
            self.url = url
            self.headers = {"content-type": "text/html"}

    async def fake_get(url, **_kwargs):
        if "example.com/b" in url:
            return FakeResp(200, html_ok, url)
        return FakeResp(403, "forbidden", url)

    mock_client = AsyncMock()
    mock_client.get = AsyncMock(side_effect=fake_get)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)

    with patch(
        "app.services.project_news_service.httpx.AsyncClient",
        return_value=mock_client,
    ):
        n = await enrich_articles_with_preview_images(
            arts, concurrency=2, timeout_sec=3.0
        )

    assert n == 1
    assert arts[0]["image_url"] == "https://cdn.example.com/a.jpg"
    assert arts[1]["image_url"] == "https://cdn.example.com/b-hero.jpg"
    assert arts[2]["image_url"] is None
    # Existing image URL was not re-fetched.
    assert mock_client.get.await_count == 2


@pytest.mark.asyncio
async def test_enrich_reenriches_logo_image_url():
    """Cached publisher logos are cleared and re-fetched on the next enrich pass."""
    arts = [
        {
            "title": "Logo cached",
            "url": "https://example.com/story",
            "image_url": (
                "https://www.lastampastatic.it/cless/lastampa/2021-v1/img/logo-social.png"
            ),
        },
    ]
    html_ok = (
        '<html><head><meta property="og:image" '
        'content="https://cdn.example.com/real-hero.jpg"/></head></html>'
    )

    class FakeResp:
        def __init__(self, status_code: int, text: str = "", url: str = ""):
            self.status_code = status_code
            self.text = text
            self.url = url
            self.headers = {"content-type": "text/html"}

    mock_client = AsyncMock()
    mock_client.get = AsyncMock(return_value=FakeResp(200, html_ok, arts[0]["url"]))
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)

    with patch(
        "app.services.project_news_service.httpx.AsyncClient",
        return_value=mock_client,
    ):
        n = await enrich_articles_with_preview_images(
            arts, concurrency=1, timeout_sec=3.0
        )

    assert n == 1
    assert arts[0]["image_url"] == "https://cdn.example.com/real-hero.jpg"
    assert mock_client.get.await_count == 1


def test_needs_preview_image_helper():
    from app.services.project_news_service import _needs_preview_image

    assert _needs_preview_image(None) is True
    assert _needs_preview_image("") is True
    assert (
        _needs_preview_image(
            "https://www.google.com/s2/favicons?domain=reuters.com&sz=128"
        )
        is True
    )
    assert (
        _needs_preview_image(
            "https://www.lastampastatic.it/cless/lastampa/2021-v1/img/logo-social.png"
        )
        is True
    )
    assert _needs_preview_image("https://cdn.example.com/hero-1200x630.jpg") is False


@pytest.mark.asyncio
async def test_reenrich_updates_project_items_when_global_empty():
    """UI refresh must enrich project_news_items even if global_news_items is empty."""
    from app.services.project_news_service import reenrich_global_preview_images

    class FakeGlobal:
        pass

    class FakeProject:
        def __init__(self, url: str, image_url=None, title="t"):
            self.url = url
            self.image_url = image_url
            self.title = title

    prow = FakeProject("https://example.com/story", None, "Story")

    html_ok = (
        '<html><head><meta property="og:image" '
        'content="https://cdn.example.com/from-project.jpg"/></head></html>'
    )

    class FakeResp:
        def __init__(self, status_code: int, text: str = "", url: str = ""):
            self.status_code = status_code
            self.text = text
            self.url = url
            self.headers = {"content-type": "text/html"}

    mock_client = AsyncMock()
    mock_client.get = AsyncMock(return_value=FakeResp(200, html_ok, prow.url))
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)

    mock_db = AsyncMock()
    # First execute → global rows (empty); second → project rows.
    global_result = MagicMock()
    global_result.scalars.return_value.all.return_value = []
    project_result = MagicMock()
    project_result.scalars.return_value.all.return_value = [prow]
    mock_db.execute = AsyncMock(side_effect=[global_result, project_result])
    mock_db.commit = AsyncMock()

    mock_session_cm = AsyncMock()
    mock_session_cm.__aenter__ = AsyncMock(return_value=mock_db)
    mock_session_cm.__aexit__ = AsyncMock(return_value=None)

    with patch(
        "app.services.project_news_service.AsyncSessionLocal",
        return_value=mock_session_cm,
    ), patch(
        "app.services.project_news_service.httpx.AsyncClient",
        return_value=mock_client,
    ):
        result = await reenrich_global_preview_images()

    assert result["status"] == "ok"
    assert result["resolved"] == 1
    assert result["updated"] == 1
    assert prow.image_url == "https://cdn.example.com/from-project.jpg"
    mock_db.commit.assert_awaited()


@pytest.mark.asyncio
async def test_refresh_global_news_cooldown_skips_rapidapi():
    """Error + unexpired expires_at must not call RapidAPI (quota protection)."""
    from datetime import timedelta

    from app.services.project_news_service import refresh_global_news

    class FakeMeta:
        status = "error"
        error_message = "quota exceeded"
        expires_at = datetime.now(timezone.utc) + timedelta(hours=3)
        fetched_at = datetime.now(timezone.utc) - timedelta(hours=1)

    mock_db = AsyncMock()
    mock_db.get = AsyncMock(return_value=FakeMeta())
    mock_session_cm = AsyncMock()
    mock_session_cm.__aenter__ = AsyncMock(return_value=mock_db)
    mock_session_cm.__aexit__ = AsyncMock(return_value=None)

    with patch(
        "app.services.project_news_service.AsyncSessionLocal",
        return_value=mock_session_cm,
    ), patch(
        "app.services.project_news_service.fetch_rapidapi_news",
        new_callable=AsyncMock,
    ) as fetch_mock:
        result = await refresh_global_news(force=False)

    assert result["status"] == "cooldown"
    assert result["requests"] == 0
    fetch_mock.assert_not_called()


@pytest.mark.asyncio
async def test_refresh_global_news_marks_disabled_on_rapidapi_401():
    """Unauthorized API keys must disable the news worker without crashing startup."""
    from app.services.project_news_service import refresh_global_news

    mock_db = AsyncMock()
    mock_db.get = AsyncMock(return_value=None)
    mock_db.execute = AsyncMock()
    mock_db.commit = AsyncMock()
    mock_session_cm = AsyncMock()
    mock_session_cm.__aenter__ = AsyncMock(return_value=mock_db)
    mock_session_cm.__aexit__ = AsyncMock(return_value=None)

    with patch(
        "app.services.project_news_service.AsyncSessionLocal",
        return_value=mock_session_cm,
    ), patch(
        "app.services.project_news_service.fetch_rapidapi_news",
        new_callable=AsyncMock,
        side_effect=RuntimeError("RapidAPI news HTTP 401: Unauthorized"),
    ), patch(
        "app.services.project_news_service.project_news_configured",
        return_value=True,
    ):
        result = await refresh_global_news(force=True)

    assert result["status"] == "disabled"
    assert "401" in (result.get("error") or "")


def test_infer_catalog_category_from_keywords():
    assert (
        infer_catalog_category(
            title="Piano idrogeno rinnovabile in Trentino",
            summary="Investimenti energia green",
            fallback="Economy",
        )
        == "Energy"
    )
    assert (
        infer_catalog_category(title="Brief note", summary="", fallback="Economy")
        == "Economy"
    )


def test_article_matches_categories_by_slug():
    # Politics and Economy share RapidAPI slug "economy".
    assert article_matches_categories("Economy", ["Politics"], api_category="economy")
    assert article_matches_categories("Politics", ["Economy"], api_category="economy")
    assert not article_matches_categories("Markets", ["Energy"], api_category="market")


def test_normalize_dedupes_urls():
    payload = {
        "results": [
            {"title": "A", "url": "https://ansa.it/a", "site": "ansa.it"},
            {"title": "A copy", "url": "https://ansa.it/a", "site": "ansa.it"},
        ]
    }
    assert len(normalize_rapidapi_articles(payload)) == 1


def test_to_rapidapi_category_mapping():
    assert to_rapidapi_category("Fiat") == "fiat"
    assert to_rapidapi_category("Economy") == "economy"
    assert to_rapidapi_category("Markets") == "market"
    assert to_rapidapi_category("Politics") == "economy"
    assert to_rapidapi_category("Technology") == "startup"
    assert to_rapidapi_category("World") == "trade"
    assert to_rapidapi_category(None) == "economy"


def test_global_fetch_catalog_ids_dedupes_slugs_and_caps():
    with patch("app.services.project_news_service.settings") as mock_settings:
        mock_settings.PROJECT_NEWS_GLOBAL_FETCH_CATEGORIES = "Economy,Politics,Markets"
        mock_settings.PROJECT_NEWS_MAX_DAILY_API_REQUESTS = 2
        mock_settings.RAPIDAPI_GLOBAL_NEWS_CATEGORY = "Economy"
        ids = global_fetch_catalog_ids()
    # Politics maps to same slug as Economy → collapsed; Markets is second.
    assert ids[0] == "Economy"
    assert "Markets" in ids
    assert len(ids) == 2


def test_build_topic_query_from_project_and_phases():
    project = Project(name="SIRAM Trentino", description="Politica energetica regionale")
    phases = [
        Phase(name="Phase 1.1 Trentino", phase_order=0),
        Phase(name="Stakeholder mapping", phase_order=1),
    ]
    q = build_topic_query(project, phases)
    assert "SIRAM" in q or "siram" in q.lower() or "Trentino" in q
    assert "OR" in q


def test_keyword_relevance_prefers_overlap_and_trusted():
    query = "SIRAM Trentino energia"
    high = keyword_relevance_score(
        {
            "title": "Energia in Trentino: piano SIRAM",
            "summary": "Investimenti regionali",
            "source": "ansa.it",
            "trusted": True,
            "published_at": datetime.now(timezone.utc),
        },
        query,
    )
    low = keyword_relevance_score(
        {
            "title": "Sport results overnight",
            "summary": "Football scores",
            "source": "random.blog",
            "trusted": False,
            "published_at": None,
        },
        query,
    )
    assert high > low
    assert high >= 0.2


def test_normalize_categories_catalog_only_drops_invented():
    cats = normalize_categories(
        ["economy", "Politics", "economy", "MySector", "!!!"],
        fill_default=False,
    )
    assert cats[0] == "Economy"
    assert "Politics" in cats
    assert "MySector" not in cats
    assert normalize_category_id("MySector") is None
    assert normalize_category_id("!!!") is None
    assert normalize_category_id("markets") == "Markets"
    assert normalize_categories([], fill_default=False) == []
    assert normalize_categories(["InventedOnly"], fill_default=True) == ["Economy"]


def test_catalog_with_custom_is_fixed_catalog_only():
    from app.services.project_news_service import NEWS_CATEGORY_CATALOG, catalog_with_custom

    rows = catalog_with_custom(["Economy", "Energy", "Invented"])
    assert len(rows) == len(NEWS_CATEGORY_CATALOG)
    assert all(not r.get("custom") for r in rows)
    by_id = {r["id"]: r for r in rows}
    assert by_id["Economy"]["enabled"] is True
    assert by_id["Energy"]["enabled"] is True
    assert by_id["Politics"]["enabled"] is False
    assert "Invented" not in by_id


def test_heuristic_categories_from_energy_project():
    from app.services.project_news_service import heuristic_categories_from_context

    cats = heuristic_categories_from_context(
        project_name="Think Tank SEA",
        project_description="Idrogeno, energia rinnovabile e partnership internazionali",
        phase_names=["Net Zero Hub", "Solydera", "Taqnia"],
    )
    assert "Energy" in cats
    cats2 = heuristic_categories_from_context(
        project_name="Think Tank SEA",
        project_description="Idrogeno, energia rinnovabile e partnership internazionali",
        phase_names=["Net Zero Hub", "Solydera", "Taqnia"],
    )
    assert cats == cats2


@pytest.mark.asyncio
async def test_fetch_rapidapi_news_uses_query_params_not_path():
    """Subscribed curl uses /?category=fiat&country=… — not /{Category} paths."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "response": {
            "data": [
                {
                    "id": "1",
                    "title": "Euro steadies against dollar",
                    "url": "https://www.reuters.com/markets/euro",
                    "site": "reuters.com",
                    "text": "The euro held steady on currency markets.",
                }
            ]
        }
    }

    mock_client = AsyncMock()
    mock_client.get = AsyncMock(return_value=mock_response)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)

    with patch("app.services.project_news_service.settings") as mock_settings, patch(
        "app.services.project_news_service.httpx.AsyncClient", return_value=mock_client
    ):
        mock_settings.RAPIDAPI_KEY = "test-key"
        mock_settings.RAPIDAPI_GLOBAL_NEWS_HOST = "global-economy-news.p.rapidapi.com"
        mock_settings.RAPIDAPI_GLOBAL_NEWS_CATEGORY = "Economy"
        mock_settings.RAPIDAPI_GLOBAL_NEWS_COUNTRY = "us"
        mock_settings.RAPIDAPI_GLOBAL_NEWS_QUERY = ""
        mock_settings.PROJECT_NEWS_REQUEST_TIMEOUT_SEC = 25.0
        mock_settings.PROJECT_NEWS_MAX_FETCH = 60
        mock_settings.PROJECT_NEWS_MAX_ITEMS = 24

        arts = await fetch_rapidapi_news("", category="Fiat")

    assert len(arts) == 1
    assert arts[0]["api_category"] == "fiat"
    # Content heuristic may retag; category is always a catalog id.
    assert arts[0]["category"]
    mock_client.get.assert_awaited_once()
    call_args = mock_client.get.await_args
    assert call_args.args[0] == "https://global-economy-news.p.rapidapi.com/"
    assert call_args.kwargs["params"]["category"] == "fiat"
    assert call_args.kwargs["params"]["country"] == "us"
    assert "query" not in call_args.kwargs["params"]
    headers = call_args.kwargs["headers"]
    assert headers["x-rapidapi-host"] == "global-economy-news.p.rapidapi.com"
    assert headers["x-rapidapi-key"] == "test-key"
    assert headers["Content-Type"] == "application/json"


@pytest.mark.asyncio
async def test_fetch_rapidapi_news_remaps_invalid_eu_country_and_sends_query():
    """country=eu is not in the RapidAPI ISO list — fall back to it + query keywords."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"response": {"data": []}}

    mock_client = AsyncMock()
    mock_client.get = AsyncMock(return_value=mock_response)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)

    with patch("app.services.project_news_service.settings") as mock_settings, patch(
        "app.services.project_news_service.httpx.AsyncClient", return_value=mock_client
    ):
        mock_settings.RAPIDAPI_KEY = "test-key"
        mock_settings.RAPIDAPI_GLOBAL_NEWS_HOST = "global-economy-news.p.rapidapi.com"
        mock_settings.RAPIDAPI_GLOBAL_NEWS_CATEGORY = "Economy"
        mock_settings.RAPIDAPI_GLOBAL_NEWS_COUNTRY = "eu"
        mock_settings.RAPIDAPI_GLOBAL_NEWS_QUERY = "Italia OR Europe OR UE"
        mock_settings.PROJECT_NEWS_REQUEST_TIMEOUT_SEC = 25.0
        mock_settings.PROJECT_NEWS_MAX_FETCH = 60
        mock_settings.PROJECT_NEWS_MAX_ITEMS = 24

        await fetch_rapidapi_news("", category="Economy")

    params = mock_client.get.await_args.kwargs["params"]
    assert params["country"] == "it"
    assert params["query"] == "Italia OR Europe OR UE"
    assert params["category"] == "economy"
