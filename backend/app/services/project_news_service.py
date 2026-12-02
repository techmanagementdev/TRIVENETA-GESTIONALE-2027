"""
Shared global news cache + per-project ranking.

Architecture
------------
- RapidAPI Global Economy News is fetched **once per day for all users** into
  ``global_news_items`` (not per user / per project).
- Default budget: 1 category × 1 refresh/day ≈ **30 requests/month** (free tier ≈50).
- Country: ``RAPIDAPI_GLOBAL_NEWS_COUNTRY=it`` (lowercase ISO). There is **no**
  valid ``country=eu`` — Europe coverage uses ``RAPIDAPI_GLOBAL_NEWS_QUERY``
  keywords on the same daily request (no extra spend).
- Project category prefs live in ``project_news_refresh`` as a **subset of
  NEWS_CATEGORY_CATALOG** (AI/heuristic pick; never freeform invented labels);
  ranked slices in ``project_news_items``. Changing prefs only re-filters/
  re-ranks the shared cache — **never** calls RapidAPI.
- Lifecycle: create / title-description update enqueue AI (or heuristic)
  category suggestion + rank; delete cleans ``project_news_*`` (CASCADE +
  explicit).
- UI / GET endpoints read DB only. Stale global cache may enqueue a background
  refresh (daily lock). Project ranking may also enqueue from the shared pool.

Images
------
TrawlingWeb's article payload has no image field (title/url/text/site/…).
We still parse common image keys if a future response includes them. During the
daily global refresh we also fetch each article HTML (short timeout, limited
concurrency) for ``og:image`` / ``twitter:image`` / schema.org / ``image_src``
and persist the resolved URL on ``global_news_items.image_url``. UI refresh
(and RapidAPI error cooldown) also re-enriches ``project_news_items`` directly
when the shared pool is empty. Favicon and publisher-logo URLs (e.g.
``logo-social.png``, apple-touch icons) are rejected. GET endpoints never
scrape; they only read the DB and strip legacy logo/favicon URLs from the
payload. Soft-fail if a site blocks bots. The UI falls back to a small
publisher icon or newspaper placeholder when no real preview exists.

Graceful degradation
--------------------
- No RAPIDAPI_KEY → empty section, status ``disabled``.
- No OPENROUTER_API_KEY → keyword relevance scoring (still caches articles).
"""

from __future__ import annotations

import asyncio
import hashlib
import html as html_lib
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import UUID
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.database import AsyncSessionLocal
from app.models.project import Phase, Project
from app.models.project_news import (
    GlobalNewsItem,
    GlobalNewsRefresh,
    ProjectNewsItem,
    ProjectNewsRefresh,
)
from app.services.ai_usage import openrouter_usage_payload, record_openrouter_usage

logger = logging.getLogger(__name__)

_GLOBAL_REFRESH_LOCK = asyncio.Lock()
_PROJECT_RANK_LOCKS: Dict[str, asyncio.Lock] = {}
_ENQUEUED_GLOBAL = False
_ENQUEUED_PROJECTS: set[str] = set()

_GLOBAL_REFRESH_ID = 1

_TRUSTED_SOURCE_HINTS = (
    "ansa",
    "repubblica",
    "corriere",
    "ilsole24ore",
    "lastampa",
    "rainews",
    "agi",
    "ilfattoquotidiano",
    "bloomberg",
    "reuters",
    "ft.com",
    "financialtimes",
    "wsj",
    "economist",
    "bbc",
    "guardian",
    "politico",
    "euractiv",
    "europa.eu",
)


def project_news_configured() -> bool:
    if not bool(getattr(settings, "PROJECT_NEWS_ENABLED", True)):
        return False
    return bool((getattr(settings, "RAPIDAPI_KEY", "") or "").strip())


def _clean(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


# App catalog ids (Title Case) with Italian UI labels.
# Project prefs + AI selection MUST stay inside this fixed set — never invent
# freeform slugs (those would not map cleanly to RapidAPI and confuse filters).
#
# RapidAPI Global Economy News expects lowercase ``category`` query values
# (e.g. fiat, economy, market) — see ``to_rapidapi_category``.
# Daily global fetch uses only ``PROJECT_NEWS_GLOBAL_FETCH_CATEGORIES`` (default
# Economy → ``category=economy``), capped by ``PROJECT_NEWS_MAX_DAILY_API_REQUESTS``.
# Articles are then retagged into catalog buckets via ``infer_catalog_category``.
NEWS_CATEGORY_CATALOG: List[Dict[str, str]] = [
    {"id": "Economy", "label": "Economia"},
    {"id": "Business", "label": "Business"},
    {"id": "Markets", "label": "Mercati"},
    {"id": "Finance", "label": "Finanza"},
    {"id": "Banking", "label": "Banche"},
    {"id": "Energy", "label": "Energia"},
    {"id": "Fiat", "label": "Valute fiat"},
    {"id": "Trade", "label": "Commercio"},
    {"id": "Startup", "label": "Startup"},
    {"id": "Politics", "label": "Politica"},
    {"id": "Technology", "label": "Tecnologia"},
    {"id": "World", "label": "Mondo"},
    {"id": "Science", "label": "Scienza"},
    {"id": "Health", "label": "Salute"},
]

_CATALOG_IDS = {c["id"] for c in NEWS_CATEGORY_CATALOG}
_CATALOG_IDS_LOWER = {c.lower(): c for c in _CATALOG_IDS}
_MAX_CATEGORIES = 8

# Catalog id / aliases → RapidAPI ``category`` query slug (lowercase).
# Native API set includes: banking, business, currency, defi, economy, energy,
# fiat, finance, fund, insurance, job, market, realestate, startup, tax, trade,
# transport, venturecapital (and similar). Unsupported UI ids map to the closest.
_RAPIDAPI_CATEGORY_SLUGS: Dict[str, str] = {
    "economy": "economy",
    "business": "business",
    "markets": "market",
    "market": "market",
    "finance": "finance",
    "banking": "banking",
    "energy": "energy",
    "fiat": "fiat",
    "trade": "trade",
    "startup": "startup",
    "currency": "currency",
    "defi": "defi",
    "fund": "fund",
    "insurance": "insurance",
    "job": "job",
    "tax": "tax",
    "transport": "transport",
    "realestate": "realestate",
    "real_estate": "realestate",
    "venturecapital": "venturecapital",
    "venture_capital": "venturecapital",
    # Soft mappings for political/OSINT UI categories without a dedicated API bucket.
    "politics": "economy",
    "technology": "startup",
    "world": "trade",
    "science": "economy",
    "health": "insurance",
}

# Heuristic keyword → catalog id (AI preferred; this is only the offline fallback).
_CATEGORY_HINTS: Dict[str, Tuple[str, ...]] = {
    "Economy": ("econom", "gdp", "pil", "inflaz", "crescita", "export", "import"),
    "Business": ("business", "impresa", "aziend", "imprend", "corporate", "b2b"),
    "Markets": ("market", "borsa", "stock", "equity", "trading", "mercati", "quotaz"),
    "Finance": ("finanz", "credit", "invest", "private equity", "fondo", "capital"),
    "Banking": ("banca", "bank", "creditiz", "prestito", "mutuo"),
    "Energy": (
        "energ",
        "idrogen",
        "renewab",
        "rinnovabil",
        "solar",
        "fotovolt",
        "gas",
        "oil",
        "nucleare",
        "grid",
    ),
    "Fiat": ("fiat", "valut", "euro", "dollaro", "currency", "fx ", "cambio"),
    "Trade": ("commercio", "export", "import", "dazi", "tariff", "supply chain"),
    "Startup": ("startup", "scaleup", "venture", "incubator"),
    "Politics": (
        "politic",
        "govern",
        "parlament",
        "elezion",
        "minister",
        "regione",
        "policy",
        "lobby",
        "pubblic",
    ),
    "Technology": ("tech", "digital", "software", "ai ", "intelligenza artificiale", "cyber", "it "),
    "World": ("internazional", "geopolit", "europa", "ue ", "nato", "global", "estero"),
    "Science": ("ricerca", "scien", "lab", "innovaz", "universit", "brevet"),
    "Health": ("salut", "sanit", "pharma", "ospedal", "medical", "biotech"),
}


def default_news_categories() -> List[str]:
    """Blind fallback only when no project text exists (never used as primary)."""
    raw = _clean(getattr(settings, "RAPIDAPI_GLOBAL_NEWS_CATEGORY", "")) or "Economy"
    primary = raw.strip("/").split("/")[0] or "Economy"
    return normalize_categories([primary], fill_default=False) or ["Economy"]


def heuristic_categories_from_context(
    *,
    project_name: str = "",
    project_description: str = "",
    phase_names: Optional[Sequence[str]] = None,
    max_categories: int = 4,
) -> List[str]:
    """
    Deterministic (non-random) category pick from project text when AI is unavailable.
    Scores catalog ids by keyword overlap — never shuffles.
    """
    blob = " ".join(
        [
            _clean(project_name),
            _clean(project_description),
            " ".join(_clean(p) for p in (phase_names or [])[:12]),
        ]
    ).lower()
    if not blob.strip():
        return default_news_categories()[:max_categories]

    scores: List[Tuple[int, str]] = []
    for cid, hints in _CATEGORY_HINTS.items():
        score = 0
        for h in hints:
            if h in blob:
                score += 2 if len(h) >= 6 else 1
        if score:
            scores.append((score, cid))
    scores.sort(key=lambda x: (-x[0], x[1]))
    picked = [cid for _, cid in scores[: max(1, max_categories)]]
    if not picked:
        # Thin context: prefer Politics+Economy for HUMINT projects, still deterministic.
        return normalize_categories(["Politics", "Economy", "Business"], fill_default=False)
    # Always keep a primary economic/policy lens if nothing market-like matched strongly.
    if "Economy" not in picked and "Politics" not in picked and "Business" not in picked:
        picked = (picked + ["Economy"])[:max_categories]
    return picked


def normalize_category_id(raw: Any) -> Optional[str]:
    """
    Map to a fixed catalog id (case-insensitive). Rejects freeform / invented
    labels so project prefs and article tags stay inside NEWS_CATEGORY_CATALOG.
    """
    s = _clean(raw)
    if not s:
        return None
    return _CATALOG_IDS_LOWER.get(s.lower())


def to_rapidapi_category(raw: Any) -> str:
    """
    Map an app catalog id to the RapidAPI ``category`` query parameter.
    Always returns a lowercase slug the API accepts. Unknown values → economy.
    """
    cid = normalize_category_id(raw) or _clean(raw)
    if not cid:
        return "economy"
    key = cid.lower().replace(" ", "").replace("-", "")
    if key in _RAPIDAPI_CATEGORY_SLUGS:
        return _RAPIDAPI_CATEGORY_SLUGS[key]
    # Already a known RapidAPI slug (e.g. from api_category column).
    if key in _RAPIDAPI_CATEGORY_SLUGS.values():
        return key
    return "economy"


def normalize_categories(raw: Any, *, fill_default: bool = True) -> List[str]:
    """Keep only catalog ids (deduped, capped). Drops invented freeform labels."""
    if raw is None:
        return default_news_categories() if fill_default else []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return default_news_categories() if fill_default else []
    out: List[str] = []
    for item in raw:
        cid = normalize_category_id(item)
        if cid and cid not in out:
            out.append(cid)
        if len(out) >= _MAX_CATEGORIES:
            break
    if out:
        return out
    return default_news_categories() if fill_default else []


def catalog_with_custom(enabled: Sequence[str]) -> List[Dict[str, Any]]:
    """
    Full fixed catalog with ``enabled`` flags for prefs UI expand/toggle.
    View filter chips should use ``categories`` (the project subset), not this
    full list. No freeform/custom ids — only NEWS_CATEGORY_CATALOG.
    """
    enabled_ids = set(normalize_categories(list(enabled), fill_default=False))
    return [
        {**c, "enabled": c["id"] in enabled_ids, "custom": False}
        for c in NEWS_CATEGORY_CATALOG
    ]


def resolve_enabled_categories(refresh: Optional[ProjectNewsRefresh]) -> List[str]:
    """Return stored categories only — empty means AI selection is still pending."""
    if refresh is None:
        return []
    cats = getattr(refresh, "categories", None)
    if not cats:
        return []
    return normalize_categories(cats, fill_default=False)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _cache_ttl() -> timedelta:
    hours = float(getattr(settings, "PROJECT_NEWS_CACHE_TTL_HOURS", 24.0) or 24.0)
    return timedelta(hours=max(1.0, hours))


def _max_items() -> int:
    return max(1, min(40, int(getattr(settings, "PROJECT_NEWS_MAX_ITEMS", 24) or 24)))


def _max_fetch() -> int:
    return max(_max_items(), min(120, int(getattr(settings, "PROJECT_NEWS_MAX_FETCH", 60) or 60)))


def _max_fetch_per_category() -> int:
    return max(5, min(40, _max_fetch()))


def _max_daily_api_requests() -> int:
    return max(1, min(10, int(getattr(settings, "PROJECT_NEWS_MAX_DAILY_API_REQUESTS", 1) or 1)))


def global_fetch_catalog_ids() -> List[str]:
    """
    Catalog ids to hit on the daily global refresh, capped by the daily request budget.
    Distinct RapidAPI slugs collapse so Politics+Economy don't double-spend.
    """
    raw = _clean(getattr(settings, "PROJECT_NEWS_GLOBAL_FETCH_CATEGORIES", ""))
    if not raw:
        raw = _clean(getattr(settings, "RAPIDAPI_GLOBAL_NEWS_CATEGORY", "")) or "Economy"
    parts = [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]
    wanted = normalize_categories(parts, fill_default=False) or ["Economy"]
    cap = _max_daily_api_requests()
    out: List[str] = []
    seen_slugs: set[str] = set()
    for cid in wanted:
        slug = to_rapidapi_category(cid)
        if slug in seen_slugs:
            continue
        seen_slugs.add(slug)
        out.append(cid)
        if len(out) >= cap:
            break
    return out or ["Economy"]


def _project_rank_lock(project_id: UUID) -> asyncio.Lock:
    key = str(project_id)
    lock = _PROJECT_RANK_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _PROJECT_RANK_LOCKS[key] = lock
    return lock


def build_topic_query(
    project: Project,
    phases: Sequence[Phase],
    *,
    max_terms: int = 8,
) -> str:
    """Build a compact boolean-ish query from project context for ranking."""
    parts: List[str] = []
    for raw in (project.name, project.description):
        t = _clean(raw)
        if t:
            parts.append(t)
    for ph in sorted(phases, key=lambda p: (p.phase_order or 0, str(p.id)))[:6]:
        t = _clean(ph.name)
        if t:
            parts.append(t)

    stop = {
        "il", "lo", "la", "i", "gli", "le", "un", "una", "di", "da", "in", "su",
        "per", "con", "a", "e", "o", "the", "and", "of", "to", "for", "on", "in",
        "project", "progetto", "fase", "phase", "task",
    }
    tokens: List[str] = []
    seen = set()
    for part in parts:
        for tok in re.findall(r"[A-Za-zÀ-ÿ0-9]{3,}", part):
            low = tok.lower()
            if low in stop or low in seen:
                continue
            seen.add(low)
            tokens.append(tok)
            if len(tokens) >= max_terms:
                break
        if len(tokens) >= max_terms:
            break

    if not tokens:
        return "economia OR markets OR policy"
    return " OR ".join(tokens[:max_terms])


def _pick(d: Dict[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None


def _extract_image_url(raw: Dict[str, Any]) -> str:
    """
    Best-effort image URL from common RapidAPI / CMS shapes.

    Note: live Global Economy News / TrawlingWeb articles do **not** include an
    image field (see TrwArticle: title/url/text/site/…). Kept for forward-compat.
    """
    direct = _pick(
        raw,
        "image",
        "image_url",
        "imageUrl",
        "urlToImage",
        "thumbnail",
        "thumb",
        "media",
        "img",
        "og_image",
        "cover",
        "photo",
    )
    def _accept(candidate: str) -> str:
        cleaned = _clean(candidate)
        if cleaned.startswith(("http://", "https://")) and not is_likely_favicon_url(
            cleaned
        ):
            return cleaned
        return ""

    if isinstance(direct, str):
        accepted = _accept(direct)
        if accepted:
            return accepted
    if isinstance(direct, dict):
        nested = _pick(direct, "url", "src", "href", "link", "original", "large", "medium")
        if isinstance(nested, str):
            accepted = _accept(nested)
            if accepted:
                return accepted
    for key in ("images", "media", "photos"):
        arr = raw.get(key)
        if isinstance(arr, list) and arr:
            first = arr[0]
            if isinstance(first, str):
                accepted = _accept(first)
                if accepted:
                    return accepted
            if isinstance(first, dict):
                nested = _pick(first, "url", "src", "href", "link")
                if isinstance(nested, str):
                    accepted = _accept(nested)
                    if accepted:
                        return accepted
    return ""


# Browser-like UA — many publishers (Cloudflare / bot walls) 403 a custom bot UA.
_ARTICLE_FETCH_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Prefer Open Graph, then Twitter Card, then schema.org, then legacy image_src.
_OG_IMAGE_PROPS = ("og:image", "og:image:secure_url", "og:image:url")
_TWITTER_IMAGE_NAMES = ("twitter:image", "twitter:image:src")

# Publisher logos / touch icons often appear as og:image on section pages
# (e.g. La Stampa logo-social.png) — never treat these as article heroes.
_ICON_NAME_RE = re.compile(
    r"(?:^|/)(?:"
    r"favicon|apple[_-]?touch[_-]?icon|android[_-]?chrome|mstile|ms[_-]?icon|"
    r"safari[_-]?pinned[_-]?tab|site[_-]?icon|touch[_-]?icon"
    r")(?:[-._/]|$)",
    re.I,
)
_LOGO_FILE_RE = re.compile(
    r"(?:^|/)(?:logo|logo[_-]?(?:social|header|brand|site|publisher|default|mark))"
    r"[^/]*\.(?:png|jpe?g|webp|gif|svg|ico)$"
    r"|[_-]logo\.(?:png|jpe?g|webp|gif|svg|ico)$",
    re.I,
)
_ICON_SIZE_RE = re.compile(r"(?:^|[-_/.\s])(\d{2,3})x(\d{2,3})(?:[-_/.]|$)", re.I)
# Icon-sized hints only — article heroes often use 1200x630 etc.
_MAX_ICON_EDGE_PX = 256


def favicon_image_url(article_url: str) -> Optional[str]:
    """Lightweight publisher icon when no article preview image is available."""
    domain = _source_from_url(article_url)
    if not domain or domain == "Fonte":
        return None
    return f"https://www.google.com/s2/favicons?domain={domain}&sz=128"


def is_likely_favicon_url(url: Optional[str]) -> bool:
    """
    True for favicons, apple-touch icons, and publisher logo assets — not
    article hero / og preview photos. Used to reject bad enrichment and to
    strip legacy DB rows from API responses.
    """
    s = _clean(url).lower()
    if not s:
        return False
    if "google.com/s2/favicons" in s or "gstatic.com/favicon" in s:
        return True
    try:
        path = urlparse(s).path.lower()
    except Exception:
        path = s
    if not path:
        return False
    if path.endswith(".ico") or "/favicon" in path:
        return True
    if _ICON_NAME_RE.search(path):
        return True
    if _LOGO_FILE_RE.search(path):
        return True
    for match in _ICON_SIZE_RE.finditer(path):
        try:
            w, h = int(match.group(1)), int(match.group(2))
        except ValueError:
            continue
        if max(w, h) <= _MAX_ICON_EDGE_PX:
            return True
    return False


def _absolute_http_url(candidate: str, base_url: str = "") -> Optional[str]:
    s = html_lib.unescape(_clean(candidate)).strip().strip("\"'")
    if not s or s.lower().startswith("data:"):
        return None
    if base_url and not s.startswith(("http://", "https://")):
        s = urljoin(base_url, s)
    if not s.startswith(("http://", "https://")):
        return None
    if is_likely_favicon_url(s):
        return None
    return s


def _jsonld_image_urls(soup: BeautifulSoup) -> List[str]:
    """Collect image URLs from schema.org JSON-LD (NewsArticle / ImageObject)."""
    out: List[str] = []

    def _walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                _walk(item)
            return
        if not isinstance(node, dict):
            return
        typ = node.get("@type") or node.get("type")
        types = (
            [str(t).lower() for t in typ]
            if isinstance(typ, list)
            else [str(typ).lower()]
            if typ
            else []
        )
        img = node.get("image") or node.get("thumbnailUrl") or node.get("thumbnail")
        if img is None and "imageobject" in types:
            img = node.get("url") or node.get("contentUrl")
        if isinstance(img, str):
            out.append(img)
        elif isinstance(img, dict):
            for key in ("url", "contentUrl", "@id"):
                val = img.get(key)
                if isinstance(val, str):
                    out.append(val)
                    break
        elif isinstance(img, list):
            for item in img:
                if isinstance(item, str):
                    out.append(item)
                elif isinstance(item, dict):
                    for key in ("url", "contentUrl", "@id"):
                        val = item.get(key)
                        if isinstance(val, str):
                            out.append(val)
                            break
        for val in node.values():
            if isinstance(val, (dict, list)):
                _walk(val)

    for script in soup.find_all("script", attrs={"type": True}):
        typ = (script.get("type") or "").lower()
        if "ld+json" not in typ:
            continue
        raw = script.string or script.get_text() or ""
        raw = raw.strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        _walk(data)
    return out


def extract_preview_image_from_html(html: str, base_url: str = "") -> Optional[str]:
    """
    Pull the main/preview image URL from article HTML.

    Order: og:image* → twitter:image* → schema.org ImageObject/NewsArticle
    image → link[rel=image_src]. Rejects favicon / logo-only URLs.
    """
    if not html or not _clean(html):
        return None
    # Cap parse work on huge pages (meta tags are almost always in <head>).
    snippet = html if len(html) <= 250_000 else html[:250_000]
    try:
        soup = BeautifulSoup(snippet, "html.parser")
    except Exception:
        return None

    def _meta_content(*keys: str) -> Optional[str]:
        for key in keys:
            tag = soup.find("meta", property=key) or soup.find(
                "meta", attrs={"name": key}
            )
            if tag is None:
                continue
            content = tag.get("content")
            if content:
                return str(content)
        return None

    candidates: List[str] = []
    for raw in (
        _meta_content(*_OG_IMAGE_PROPS),
        _meta_content(*_TWITTER_IMAGE_NAMES),
    ):
        if raw:
            candidates.append(raw)
    candidates.extend(_jsonld_image_urls(soup))

    for link in soup.find_all("link", href=True):
        rel = link.get("rel")
        if isinstance(rel, str):
            rel_parts = rel.lower().split()
        elif isinstance(rel, (list, tuple)):
            rel_parts = [str(r).lower() for r in rel]
        else:
            continue
        # Only legacy image_src — bare "image" / icon rels are too noisy.
        if "image_src" not in rel_parts:
            continue
        candidates.append(str(link.get("href") or ""))

    for raw in candidates:
        abs_url = _absolute_http_url(raw, base_url)
        if abs_url:
            return abs_url
    return None


async def fetch_article_preview_image(
    article_url: str,
    *,
    client: httpx.AsyncClient,
) -> Optional[str]:
    """
    GET article HTML and extract og/twitter preview image. Soft-fails on errors,
    timeouts, non-HTML, or bot blocks (no exception raised to caller).
    """
    url = _clean(article_url)
    if not url.startswith(("http://", "https://")):
        return None
    try:
        r = await client.get(
            url,
            headers={
                "User-Agent": _ARTICLE_FETCH_UA,
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
            },
            follow_redirects=True,
        )
        if r.status_code >= 400:
            return None
        ctype = (r.headers.get("content-type") or "").lower()
        if ctype and "html" not in ctype and "text/" not in ctype and "xml" not in ctype:
            return None
        final_url = str(r.url) if r.url else url
        return extract_preview_image_from_html(r.text, final_url)
    except Exception as e:
        logger.debug("preview image fetch failed for %s: %s", url[:120], e)
        return None


async def enrich_articles_with_preview_images(
    articles: List[Dict[str, Any]],
    *,
    concurrency: Optional[int] = None,
    timeout_sec: Optional[float] = None,
) -> int:
    """
    For articles missing a *real* ``image_url`` (or holding a favicon/logo),
    fetch HTML meta preview images in parallel.

    Mutates ``articles`` in place. Clears favicon/logo URLs before fetch so a
    failed scrape does not re-persist a bad hero. Returns how many images were
    newly resolved. Does **not** call RapidAPI.
    """
    timeout = float(
        timeout_sec
        if timeout_sec is not None
        else getattr(settings, "PROJECT_NEWS_PREVIEW_IMAGE_TIMEOUT_SEC", 8.0) or 8.0
    )
    timeout = max(2.0, min(20.0, timeout))
    conc = int(
        concurrency
        if concurrency is not None
        else getattr(settings, "PROJECT_NEWS_PREVIEW_IMAGE_CONCURRENCY", 5) or 5
    )
    conc = max(1, min(10, conc))

    need: List[Dict[str, Any]] = []
    for art in articles:
        existing = _clean(art.get("image_url"))
        if existing.startswith(("http://", "https://")) and not is_likely_favicon_url(
            existing
        ):
            continue
        # Drop cached favicon/logo so we re-enrich (or store null) on this pass.
        if existing:
            art["image_url"] = None
        if _clean(art.get("url")).startswith(("http://", "https://")):
            need.append(art)
    if not need:
        return 0

    sem = asyncio.Semaphore(conc)
    resolved = 0
    resolved_lock = asyncio.Lock()

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout, connect=min(4.0, timeout)),
        follow_redirects=True,
        headers={"User-Agent": _ARTICLE_FETCH_UA},
    ) as client:

        async def _one(art: Dict[str, Any]) -> None:
            nonlocal resolved
            async with sem:
                img = await fetch_article_preview_image(
                    _clean(art.get("url")), client=client
                )
            if not img or is_likely_favicon_url(img):
                return
            art["image_url"] = img
            async with resolved_lock:
                resolved += 1

        await asyncio.gather(*(_one(a) for a in need), return_exceptions=True)

    return resolved


def resolve_display_image_url(
    image_url: Optional[str], article_url: str = ""
) -> Optional[str]:
    """
    Prefer a real article/API image URL for cards.

    Does not inject favicon/logo URLs into the API payload — the frontend falls
    back to a publisher favicon (or placeholder) when this returns None.
    """
    img = _clean(image_url)
    if img.startswith(("http://", "https://")) and not is_likely_favicon_url(img):
        return img
    # Legacy rows may have stored a Google favicon or site logo; treat as missing.
    _ = article_url  # kept for call-site compatibility
    return None


def _parse_published_at(raw: Any) -> Optional[datetime]:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        ts = float(raw)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    s = _clean(raw)
    if not s:
        return None
    for candidate in (s, s.replace("Z", "+00:00"), s[:19] + "+00:00"):
        try:
            dt = datetime.fromisoformat(candidate)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            continue
    return None


def _source_from_url(url: str) -> str:
    try:
        host = urlparse(url).netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        return host or "Fonte"
    except Exception:
        return "Fonte"


def _is_trusted_source(source: str, url: str) -> bool:
    blob = f"{source} {url}".lower()
    return any(h in blob for h in _TRUSTED_SOURCE_HINTS)


def infer_catalog_category(
    *,
    title: str,
    summary: str = "",
    fallback: str = "Economy",
) -> str:
    """
    Tag an article with the best catalog id from title/summary keywords.
    Lets a single RapidAPI category feed multiple UI filters.
    """
    blob = f"{_clean(title)} {_clean(summary)}".lower()
    if not blob.strip():
        return normalize_category_id(fallback) or "Economy"
    scores: List[Tuple[int, str]] = []
    for cid, hints in _CATEGORY_HINTS.items():
        score = 0
        for h in hints:
            if h in blob:
                score += 2 if len(h) >= 6 else 1
        if score:
            scores.append((score, cid))
    if not scores:
        return normalize_category_id(fallback) or "Economy"
    scores.sort(key=lambda x: (-x[0], x[1]))
    return scores[0][1]


def normalize_rapidapi_articles(payload: Any) -> List[Dict[str, Any]]:
    """
    Normalize Global Economy News / TrawlingWeb response shapes into a flat list.

    Live shape (subscribed RapidAPI product)::

        {"response": {"data": [{title, url, site, text, ...}, ...], "totalResults": N}}

    Images: the live article struct has no image URL field.
    """
    results: List[Any] = []
    if isinstance(payload, list):
        results = payload
    elif isinstance(payload, dict):
        for key in ("results", "data", "articles", "news", "items"):
            val = payload.get(key)
            if isinstance(val, list):
                results = val
                break
            if isinstance(val, dict):
                for key2 in ("results", "data", "articles", "news", "items"):
                    inner = val.get(key2)
                    if isinstance(inner, list):
                        results = inner
                        break
            if results:
                break
        if not results and isinstance(payload.get("response"), dict):
            return normalize_rapidapi_articles(payload["response"])

    out: List[Dict[str, Any]] = []
    seen_urls: set[str] = set()
    for raw in results:
        if not isinstance(raw, dict):
            continue
        title = _clean(_pick(raw, "title", "headline", "name"))
        url = _clean(_pick(raw, "url", "link", "canonical_url", "webUrl", "uri", "href"))
        if not title or not url:
            continue
        if not url.startswith(("http://", "https://")):
            continue
        if url in seen_urls:
            continue
        seen_urls.add(url)

        source = _clean(
            _pick(
                raw,
                "site",
                "domain",
                "source",
                "publisher",
                "source_name",
                "author",
            )
        ) or _source_from_url(url)
        image = _extract_image_url(raw)
        summary = _clean(
            _pick(raw, "text", "summary", "description", "snippet", "body", "content")
        )
        if len(summary) > 600:
            summary = summary[:597].rstrip() + "…"

        published = _parse_published_at(
            _pick(
                raw,
                "published",
                "published_at",
                "publishedAt",
                "date",
                "ts",
                "timestamp",
                "crawled",
                "published_date",
            )
        )
        ext = _clean(_pick(raw, "id", "_id", "uuid", "hash")) or hashlib.sha1(
            url.encode("utf-8")
        ).hexdigest()[:32]

        out.append(
            {
                "external_id": ext[:512],
                "title": title[:1000],
                "url": url,
                "source": source[:255],
                "image_url": image or None,
                "summary": summary or None,
                "published_at": published,
                "trusted": _is_trusted_source(source, url),
            }
        )
    return out


def keyword_relevance_score(article: Dict[str, Any], query: str) -> float:
    """Cheap fallback when OpenRouter is unavailable."""
    q_tokens = {t.lower() for t in re.findall(r"[A-Za-zÀ-ÿ0-9]{3,}", query)}
    if not q_tokens:
        return 0.35
    blob = " ".join(
        _clean(article.get(k)) for k in ("title", "summary", "source")
    ).lower()
    hits = sum(1 for t in q_tokens if t in blob)
    base = min(0.95, 0.15 + 0.12 * hits)
    if article.get("trusted"):
        base = min(1.0, base + 0.08)
    pub = article.get("published_at")
    if isinstance(pub, datetime):
        age_h = max(0.0, (_now() - pub.astimezone(timezone.utc)).total_seconds() / 3600.0)
        if age_h < 24:
            base = min(1.0, base + 0.05)
        elif age_h > 14 * 24:
            base = max(0.05, base - 0.1)
    return round(base, 4)


def article_matches_categories(
    article_category: Optional[str],
    enabled: Sequence[str],
    *,
    api_category: Optional[str] = None,
) -> bool:
    """Match by catalog id or shared RapidAPI slug (Politics ↔ Economy → economy)."""
    if not enabled:
        return True
    enabled_ids = set(normalize_categories(list(enabled), fill_default=False))
    enabled_slugs = {to_rapidapi_category(c) for c in enabled_ids}
    cid = normalize_category_id(article_category)
    if cid and cid in enabled_ids:
        return True
    slug = _clean(api_category).lower() or (to_rapidapi_category(cid) if cid else "")
    if slug and slug in enabled_slugs:
        return True
    return False


async def _openrouter_rank(
    *,
    project_name: str,
    project_description: str,
    phase_names: Sequence[str],
    articles: Sequence[Dict[str, Any]],
) -> Optional[List[Dict[str, Any]]]:
    api_key = _clean(getattr(settings, "OPENROUTER_API_KEY", ""))
    if not api_key or not articles:
        return None

    from app.services.meeting_analysis_service import _openrouter_models, _extract_json_dict_from_text

    base = (_clean(getattr(settings, "OPENROUTER_BASE_URL", "")) or "https://openrouter.ai/api/v1").rstrip("/")
    models = _openrouter_models()
    if not models:
        return None

    compact = [
        {
            "i": idx,
            "title": a["title"][:180],
            "source": (a.get("source") or "")[:80],
            "summary": ((a.get("summary") or "")[:220]),
        }
        for idx, a in enumerate(articles[:_max_fetch()])
    ]
    system = (
        "Sei un analista OSINT. Valuti la rilevanza di notizie economiche/politiche "
        "rispetto a un progetto. Rispondi SOLO con JSON valido, senza markdown."
    )
    prompt = {
        "project": {
            "name": project_name,
            "description": (project_description or "")[:800],
            "phases": list(phase_names)[:8],
        },
        "articles": compact,
        "instructions": (
            "Assegna a ogni articolo uno score 0..1 (rilevanza per il progetto e il settore). "
            "Preferisci fonti affidabili e temi di policy/economia/industria coerenti. "
            "Restituisci: {\"ranked\":[{\"i\":0,\"score\":0.0,\"reason\":\"breve\"}, ...]}. "
            "Includi tutti gli indici; ordina per score decrescente."
        ),
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    site = _clean(getattr(settings, "OPENROUTER_SITE_URL", ""))
    app_name = _clean(getattr(settings, "OPENROUTER_APP_NAME", "")) or "OSINT Project News"
    if site:
        headers["HTTP-Referer"] = site
    if app_name:
        headers["X-Title"] = app_name

    timeout = max(20, int(getattr(settings, "MEETING_ANALYSIS_TIMEOUT_SEC", 140) or 140))
    async with httpx.AsyncClient(timeout=timeout) as client:
        for model in models:
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
                ],
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
                **openrouter_usage_payload(),
            }
            try:
                t0 = time.monotonic()
                r = await client.post(f"{base}/chat/completions", headers=headers, json=payload)
                if r.status_code >= 400:
                    logger.warning("project_news OpenRouter %s status=%s", model, r.status_code)
                    continue
                body = r.json()
                choices = body.get("choices") if isinstance(body, dict) else None
                if not isinstance(choices, list) or not choices:
                    continue
                await record_openrouter_usage(
                    model=model,
                    usage=body.get("usage") if isinstance(body, dict) else None,
                    module="project_news",
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )
                message = choices[0].get("message") if isinstance(choices[0], dict) else {}
                content = message.get("content") if isinstance(message, dict) else ""
                if isinstance(content, list):
                    content = "\n".join(
                        _clean(part.get("text"))
                        for part in content
                        if isinstance(part, dict) and _clean(part.get("text"))
                    )
                parsed = _extract_json_dict_from_text(_clean(content))
                if not isinstance(parsed, dict):
                    continue
                ranked = parsed.get("ranked")
                if not isinstance(ranked, list):
                    continue
                out: List[Dict[str, Any]] = []
                for row in ranked:
                    if not isinstance(row, dict):
                        continue
                    try:
                        i = int(row.get("i"))
                        score = float(row.get("score"))
                    except (TypeError, ValueError):
                        continue
                    if i < 0 or i >= len(articles):
                        continue
                    score = max(0.0, min(1.0, score))
                    out.append({"i": i, "score": score, "reason": _clean(row.get("reason"))[:200]})
                if out:
                    return out
            except Exception:
                logger.exception("project_news OpenRouter ranking failed for model=%s", model)
                continue
    return None


async def _openrouter_suggest_categories(
    *,
    project_name: str,
    project_description: str,
    phase_names: Sequence[str],
) -> Optional[List[str]]:
    """Ask OpenRouter which catalog categories fit this project (3–5 ids)."""
    api_key = _clean(getattr(settings, "OPENROUTER_API_KEY", ""))
    if not api_key:
        return None

    from app.services.meeting_analysis_service import _openrouter_models, _extract_json_dict_from_text

    base = (_clean(getattr(settings, "OPENROUTER_BASE_URL", "")) or "https://openrouter.ai/api/v1").rstrip("/")
    models = _openrouter_models()
    if not models:
        return None

    catalog = [{"id": c["id"], "label": c["label"]} for c in NEWS_CATEGORY_CATALOG]
    system = (
        "Sei un analista OSINT. Scegli le categorie di notizie più rilevanti per un progetto. "
        "Rispondi SOLO con JSON valido, senza markdown."
    )
    prompt = {
        "project": {
            "name": project_name,
            "description": (project_description or "")[:1200],
            "phases": list(phase_names)[:12],
        },
        "catalog": catalog,
        "instructions": (
            "Seleziona da 3 a 5 id dal catalogo (campo id esatto) che meglio coprono "
            "settore, stakeholder e temi del progetto. Niente id inventati. "
            "Ordina per priorità. "
            'Rispondi: {"categories":["Economy","Politics"],"reason":"breve"}.'
        ),
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    site = _clean(getattr(settings, "OPENROUTER_SITE_URL", ""))
    app_name = _clean(getattr(settings, "OPENROUTER_APP_NAME", "")) or "OSINT Project News"
    if site:
        headers["HTTP-Referer"] = site
    if app_name:
        headers["X-Title"] = app_name

    timeout = max(20, int(getattr(settings, "MEETING_ANALYSIS_TIMEOUT_SEC", 140) or 140))
    async with httpx.AsyncClient(timeout=timeout) as client:
        for model in models:
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
                ],
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
                **openrouter_usage_payload(),
            }
            try:
                t0 = time.monotonic()
                r = await client.post(f"{base}/chat/completions", headers=headers, json=payload)
                if r.status_code >= 400:
                    logger.warning(
                        "project_news category suggest OpenRouter %s status=%s",
                        model,
                        r.status_code,
                    )
                    continue
                body = r.json()
                choices = body.get("choices") if isinstance(body, dict) else None
                if not isinstance(choices, list) or not choices:
                    continue
                await record_openrouter_usage(
                    model=model,
                    usage=body.get("usage") if isinstance(body, dict) else None,
                    module="project_news_categories",
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )
                message = choices[0].get("message") if isinstance(choices[0], dict) else {}
                content = message.get("content") if isinstance(message, dict) else ""
                if isinstance(content, list):
                    content = "\n".join(
                        _clean(part.get("text"))
                        for part in content
                        if isinstance(part, dict) and _clean(part.get("text"))
                    )
                parsed = _extract_json_dict_from_text(_clean(content))
                if not isinstance(parsed, dict):
                    continue
                raw_cats = parsed.get("categories")
                if not isinstance(raw_cats, list):
                    continue
                # Catalog-only: drop any invented labels the model may return.
                picked = normalize_categories(raw_cats, fill_default=False)[:5]
                if picked:
                    return picked
            except Exception:
                logger.exception(
                    "project_news category suggest failed for model=%s", model
                )
                continue
    return None


async def suggest_categories_for_project(
    *,
    project_name: str,
    project_description: str,
    phase_names: Sequence[str],
) -> Tuple[List[str], str]:
    """
    Returns (categories, origin) where origin is ``ai`` or ``heuristic``.
    Never random — AI first, then deterministic keyword heuristic.
    """
    ai = await _openrouter_suggest_categories(
        project_name=project_name,
        project_description=project_description,
        phase_names=phase_names,
    )
    if ai:
        return ai, "ai"
    return (
        heuristic_categories_from_context(
            project_name=project_name,
            project_description=project_description,
            phase_names=phase_names,
        ),
        "heuristic",
    )


def global_news_query() -> str:
    """
    Optional shared RapidAPI ``query`` for the daily global fetch.

    Use keywords (Italia / Europa / UE) for European coverage in the *same*
    request as ``country=it``. There is **no** valid ``country=eu`` on this API —
    extra ISO countries would each cost another monthly request.
    """
    return _clean(getattr(settings, "RAPIDAPI_GLOBAL_NEWS_QUERY", ""))


async def fetch_rapidapi_news(
    query: str = "",
    *,
    category: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Call RapidAPI Global Economy News (global refresh only — not per project).

    Subscribed product shape::

        GET https://global-economy-news.p.rapidapi.com/?category=fiat&country=it

    ``country`` must be a lowercase ISO code from the API list (``it``, ``de``,
    ``es``, …). ``eu`` is **not** valid — use ``query`` keywords for Europe.
    """
    api_key = _clean(getattr(settings, "RAPIDAPI_KEY", ""))
    if not api_key:
        return []

    host = (
        _clean(getattr(settings, "RAPIDAPI_GLOBAL_NEWS_HOST", ""))
        or "global-economy-news.p.rapidapi.com"
    )
    cat = (
        normalize_category_id(category)
        or normalize_category_id(getattr(settings, "RAPIDAPI_GLOBAL_NEWS_CATEGORY", ""))
        or "Economy"
    )
    api_category = to_rapidapi_category(cat)
    country = _clean(getattr(settings, "RAPIDAPI_GLOBAL_NEWS_COUNTRY", "")).lower()
    # Guard against invalid Europe pseudo-codes (not in RapidAPI country list).
    if country in ("eu", "europe", "europa", "eurozone"):
        logger.warning(
            "RAPIDAPI_GLOBAL_NEWS_COUNTRY=%r is not a valid ISO country; using 'it'",
            country,
        )
        country = "it"
    timeout = float(getattr(settings, "PROJECT_NEWS_REQUEST_TIMEOUT_SEC", 25.0) or 25.0)

    url = f"https://{host}/"
    params: Dict[str, str] = {"category": api_category}
    if country:
        params["country"] = country
    # Shared global fetch: optional Europe keywords from settings; never per-project.
    q = _clean(query) or global_news_query()
    if q:
        params["query"] = q

    headers = {
        "Content-Type": "application/json",
        "x-rapidapi-key": api_key,
        "x-rapidapi-host": host,
        "Accept": "application/json",
    }

    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout)) as client:
        r = await client.get(url, headers=headers, params=params)
        if r.status_code >= 400:
            raise RuntimeError(
                f"RapidAPI news HTTP {r.status_code}: {_clean(r.text)[:300]}"
            )
        try:
            payload = r.json()
        except Exception as e:
            raise RuntimeError(f"RapidAPI news invalid JSON: {e}") from e

    articles = normalize_rapidapi_articles(payload)
    for art in articles:
        art["api_category"] = api_category
        art["category"] = infer_catalog_category(
            title=art.get("title") or "",
            summary=art.get("summary") or "",
            fallback=cat,
        )
        art["trusted"] = bool(art.get("trusted"))
    articles.sort(
        key=lambda a: (
            0 if a.get("trusted") else 1,
            -(
                a["published_at"].timestamp()
                if isinstance(a.get("published_at"), datetime)
                else 0.0
            ),
        )
    )
    return articles[:_max_fetch_per_category()]


def _is_expired(expires_at: Optional[datetime], now: Optional[datetime] = None) -> bool:
    if expires_at is None:
        return True
    now = now or _now()
    exp = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
    return exp <= now


def _is_rapidapi_auth_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return (
        "rapidapi news http 401" in msg
        or "rapidapi news http 403" in msg
        or "unauthorized" in msg
        or "forbidden" in msg
    )


async def _get_global_refresh(db: AsyncSession) -> Optional[GlobalNewsRefresh]:
    return await db.get(GlobalNewsRefresh, _GLOBAL_REFRESH_ID)


async def _load_global_articles(
    db: AsyncSession,
    *,
    categories: Optional[Sequence[str]] = None,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    rows = (
        await db.execute(
            select(GlobalNewsItem).order_by(
                GlobalNewsItem.published_at.desc().nullslast(),
                GlobalNewsItem.fetched_at.desc(),
            )
        )
    ).scalars().all()
    enabled = normalize_categories(list(categories), fill_default=False) if categories else []
    out: List[Dict[str, Any]] = []
    for row in rows:
        if enabled and not article_matches_categories(
            row.category, enabled, api_category=row.api_category
        ):
            continue
        out.append(
            {
                "external_id": row.external_id,
                "title": row.title,
                "url": row.url,
                "source": row.source,
                "image_url": row.image_url,
                "summary": row.summary,
                "category": row.category,
                "api_category": row.api_category,
                "published_at": row.published_at,
                "trusted": _is_trusted_source(row.source or "", row.url or ""),
            }
        )
        if limit is not None and len(out) >= limit:
            break
    return out


async def refresh_global_news(*, force: bool = False) -> Dict[str, Any]:
    """
    Fetch RapidAPI into the shared global table (at most once per TTL unless force).
    Uses a process-wide lock so concurrent lazy/worker triggers share one refresh.

    When the last attempt failed (e.g. monthly RapidAPI quota) and ``expires_at``
    is still in the future, returns ``cooldown`` without calling RapidAPI so UI
    refresh can still re-enrich preview images from existing project rows.
    """
    global _ENQUEUED_GLOBAL
    if not bool(getattr(settings, "PROJECT_NEWS_ENABLED", True)):
        return {"status": "disabled", "count": 0, "requests": 0}

    async with _GLOBAL_REFRESH_LOCK:
        async with AsyncSessionLocal() as db:
            meta = await _get_global_refresh(db)
            now = _now()
            if (
                not force
                and meta is not None
                and meta.status == "ok"
                and not _is_expired(meta.expires_at, now)
            ):
                return {
                    "status": "fresh",
                    "count": 0,
                    "requests": 0,
                    "fetched_at": meta.fetched_at.isoformat() if meta.fetched_at else None,
                }
            # Soft-extended error window (quota / 429): skip RapidAPI until expires_at.
            if (
                not force
                and meta is not None
                and meta.status == "error"
                and meta.expires_at is not None
                and not _is_expired(meta.expires_at, now)
            ):
                return {
                    "status": "cooldown",
                    "count": 0,
                    "requests": 0,
                    "error": meta.error_message,
                    "fetched_at": meta.fetched_at.isoformat() if meta.fetched_at else None,
                    "expires_at": meta.expires_at.isoformat(),
                }

            categories = global_fetch_catalog_ids()
            shared_query = global_news_query()
            if not project_news_configured():
                if meta is None:
                    meta = GlobalNewsRefresh(id=_GLOBAL_REFRESH_ID)
                    db.add(meta)
                meta.status = "disabled"
                meta.error_message = "RAPIDAPI_KEY non configurata"
                meta.categories_fetched = categories
                meta.request_count = 0
                meta.fetched_at = now
                meta.expires_at = now + _cache_ttl()
                meta.updated_at = now
                await db.commit()
                return {"status": "disabled", "count": 0, "requests": 0, "categories": categories}

            merged: Dict[str, Dict[str, Any]] = {}
            errors: List[str] = []
            request_count = 0
            for cat in categories:
                try:
                    # Shared pool only — optional RAPIDAPI_GLOBAL_NEWS_QUERY for IT+EU
                    # keywords; never per-project query strings.
                    batch = await fetch_rapidapi_news(shared_query, category=cat)
                    request_count += 1
                except Exception as e:
                    request_count += 1
                    if _is_rapidapi_auth_error(e):
                        logger.warning(
                            "global_news disabled because RapidAPI rejected the key: %s",
                            e,
                        )
                        if meta is None:
                            meta = GlobalNewsRefresh(id=_GLOBAL_REFRESH_ID)
                            db.add(meta)
                        meta.status = "disabled"
                        meta.error_message = _clean(e)[:500]
                        meta.categories_fetched = categories
                        meta.request_count = request_count
                        meta.fetched_at = now
                        meta.expires_at = now + timedelta(hours=24)
                        meta.updated_at = now
                        await db.commit()
                        return {
                            "status": "disabled",
                            "count": 0,
                            "requests": request_count,
                            "error": meta.error_message,
                            "categories": categories,
                        }
                    logger.warning("global_news category=%s fetch failed: %s", cat, e)
                    errors.append(f"{cat}: {_clean(e)[:120]}")
                    continue
                for art in batch:
                    url = _clean(art.get("url")).lower()
                    if not url:
                        continue
                    prev = merged.get(url)
                    if prev is None:
                        merged[url] = art
                        continue
                    prev_ts = (
                        prev["published_at"].timestamp()
                        if isinstance(prev.get("published_at"), datetime)
                        else 0.0
                    )
                    art_ts = (
                        art["published_at"].timestamp()
                        if isinstance(art.get("published_at"), datetime)
                        else 0.0
                    )
                    if (art.get("trusted") and not prev.get("trusted")) or art_ts > prev_ts:
                        merged[url] = art

            if not merged and errors:
                if meta is None:
                    meta = GlobalNewsRefresh(id=_GLOBAL_REFRESH_ID)
                    db.add(meta)
                meta.status = "error"
                meta.error_message = "; ".join(errors[:3])[:500]
                meta.categories_fetched = categories
                meta.request_count = request_count
                meta.updated_at = now
                # Soft-extend so we don't burn the monthly quota on a broken key.
                meta.expires_at = now + timedelta(hours=6)
                if meta.fetched_at is None:
                    meta.fetched_at = now
                await db.commit()
                return {
                    "status": "error",
                    "count": 0,
                    "requests": request_count,
                    "error": meta.error_message,
                    "categories": categories,
                }

            articles = list(merged.values())
            articles.sort(
                key=lambda a: (
                    0 if a.get("trusted") else 1,
                    -(
                        a["published_at"].timestamp()
                        if isinstance(a.get("published_at"), datetime)
                        else 0.0
                    ),
                )
            )
            articles = articles[:_max_fetch()]

            # Resolve og:image / twitter:image from article HTML (not RapidAPI).
            # Soft-fail per URL; results are cached on global_news_items.image_url.
            try:
                preview_count = await enrich_articles_with_preview_images(articles)
            except Exception as e:
                logger.warning("global_news preview image enrichment failed: %s", e)
                preview_count = 0

            await db.execute(delete(GlobalNewsItem))
            for art in articles:
                db.add(
                    GlobalNewsItem(
                        external_id=art.get("external_id"),
                        title=art["title"],
                        url=art["url"],
                        source=art.get("source"),
                        image_url=art.get("image_url"),
                        summary=art.get("summary"),
                        category=normalize_category_id(art.get("category")),
                        api_category=_clean(art.get("api_category"))[:64] or None,
                        published_at=art.get("published_at"),
                        fetched_at=now,
                    )
                )

            if meta is None:
                meta = GlobalNewsRefresh(id=_GLOBAL_REFRESH_ID)
                db.add(meta)
            meta.status = "ok"
            meta.error_message = None
            meta.categories_fetched = categories
            meta.request_count = request_count
            meta.fetched_at = now
            meta.expires_at = now + _cache_ttl()
            meta.updated_at = now
            await db.commit()

            logger.info(
                "global_news refreshed: items=%s requests=%s categories=%s preview_images=%s",
                len(articles),
                request_count,
                categories,
                preview_count,
            )
            return {
                "status": "ok",
                "count": len(articles),
                "requests": request_count,
                "categories": categories,
                "preview_images": preview_count,
            }


def enqueue_global_news_refresh(*, force: bool = False) -> bool:
    """Fire-and-forget global RapidAPI refresh (deduped)."""
    global _ENQUEUED_GLOBAL
    if _ENQUEUED_GLOBAL:
        return False
    if not bool(getattr(settings, "PROJECT_NEWS_ENABLED", True)):
        return False
    _ENQUEUED_GLOBAL = True

    async def _run() -> None:
        global _ENQUEUED_GLOBAL
        try:
            result = await refresh_global_news(force=force)
            status = result.get("status")
            # After a successful global refresh, re-rank projects so UIs update.
            if status == "ok":
                await refresh_stale_project_rankings(limit=50)
            elif status in ("fresh", "cooldown", "error"):
                # No RapidAPI spend — still fill missing og:image on cached rows
                # (including project_news_items when the global pool is empty).
                await reenrich_global_preview_images()
        finally:
            _ENQUEUED_GLOBAL = False

    try:
        asyncio.get_running_loop().create_task(_run(), name="global-news-refresh")
    except RuntimeError:
        _ENQUEUED_GLOBAL = False
        return False
    return True


def _needs_preview_image(image_url: Optional[str]) -> bool:
    existing = _clean(image_url)
    if not existing.startswith(("http://", "https://")):
        return True
    return is_likely_favicon_url(existing)


async def reenrich_global_preview_images() -> Dict[str, Any]:
    """
    Re-fetch og/twitter images for rows that lack a real preview
    (missing or favicon/logo). Does **not** call RapidAPI.

    Enriches ``global_news_items`` when present, and always covers distinct
    ``project_news_items`` URLs that still need a hero — so UI refresh works
    even when the shared global pool is empty (RapidAPI quota / error).
    """
    async with AsyncSessionLocal() as db:
        global_rows = (await db.execute(select(GlobalNewsItem))).scalars().all()
        project_rows = (await db.execute(select(ProjectNewsItem))).scalars().all()

        # Prefer a non-logo image_url when the same URL appears in both tables.
        by_url: Dict[str, Dict[str, Any]] = {}
        for row in list(global_rows) + list(project_rows):
            url = _clean(row.url)
            if not url.startswith(("http://", "https://")):
                continue
            prev = by_url.get(url)
            img = row.image_url
            if prev is None:
                by_url[url] = {
                    "url": url,
                    "image_url": img,
                    "title": getattr(row, "title", None),
                }
                continue
            # Keep a real hero if we already have one; otherwise allow upgrade.
            if _needs_preview_image(prev.get("image_url")) and not _needs_preview_image(img):
                prev["image_url"] = img

        need = [a for a in by_url.values() if _needs_preview_image(a.get("image_url"))]
        if not need and not global_rows and not project_rows:
            return {"status": "ok", "resolved": 0, "cleared": 0, "examined": 0}

        try:
            resolved = await enrich_articles_with_preview_images(need) if need else 0
        except Exception as e:
            logger.warning("global_news image re-enrich failed: %s", e)
            return {
                "status": "error",
                "resolved": 0,
                "cleared": 0,
                "examined": len(by_url),
                "error": str(e)[:200],
            }

        enriched = {a["url"]: a for a in need}
        cleared = 0
        updated_urls: Dict[str, Optional[str]] = {}

        def _apply_row(row: Any) -> None:
            nonlocal cleared
            art = enriched.get(row.url)
            if not art:
                return
            new_img = _clean(art.get("image_url")) or None
            old_img = _clean(row.image_url) or None
            if new_img == old_img:
                return
            if old_img and is_likely_favicon_url(old_img) and not new_img:
                cleared += 1
            row.image_url = new_img
            updated_urls[row.url] = new_img

        for row in global_rows:
            _apply_row(row)
        for row in project_rows:
            _apply_row(row)

        await db.commit()
        logger.info(
            "news image re-enrich: examined=%s need=%s resolved=%s updated=%s cleared=%s "
            "(global=%s project=%s)",
            len(by_url),
            len(need),
            resolved,
            len(updated_urls),
            cleared,
            len(global_rows),
            len(project_rows),
        )
        return {
            "status": "ok",
            "examined": len(by_url),
            "need": len(need),
            "resolved": resolved,
            "updated": len(updated_urls),
            "cleared": cleared,
        }


async def _load_project_context(
    db: AsyncSession, project_id: UUID
) -> Tuple[Project, List[Phase], str]:
    project = await db.get(Project, project_id)
    if not project:
        raise ValueError("Project not found")
    phases = (
        await db.execute(
            select(Phase).where(Phase.project_id == project_id).order_by(Phase.phase_order.asc())
        )
    ).scalars().all()
    query = build_topic_query(project, list(phases))
    return project, list(phases), query


async def _persist_project_ranked(
    db: AsyncSession,
    *,
    project_id: UUID,
    query: str,
    ranked_articles: Sequence[Dict[str, Any]],
    categories: Optional[Sequence[str]] = None,
    status: str = "ok",
    error_message: Optional[str] = None,
) -> None:
    now = _now()
    expires = now + _cache_ttl()
    enabled = normalize_categories(categories) if categories is not None else None

    await db.execute(delete(ProjectNewsItem).where(ProjectNewsItem.project_id == project_id))

    for order, art in enumerate(ranked_articles):
        db.add(
            ProjectNewsItem(
                project_id=project_id,
                external_id=art.get("external_id"),
                title=art["title"],
                url=art["url"],
                source=art.get("source"),
                image_url=art.get("image_url"),
                summary=art.get("summary"),
                category=normalize_category_id(art.get("category")),
                published_at=art.get("published_at"),
                relevance_score=float(art.get("relevance_score") or 0.0),
                is_featured=bool(art.get("is_featured")),
                rank_order=order,
                fetched_at=now,
            )
        )

    refresh = await db.get(ProjectNewsRefresh, project_id)
    if refresh is None:
        refresh = ProjectNewsRefresh(project_id=project_id)
        db.add(refresh)
    refresh.topic_query = query
    if enabled is not None:
        refresh.categories = enabled
    refresh.status = status
    refresh.error_message = error_message
    refresh.fetched_at = now
    refresh.expires_at = expires
    refresh.updated_at = now
    await db.commit()


async def refresh_project_news(project_id: UUID) -> Dict[str, Any]:
    """
    Rank shared global cache for a project (NO RapidAPI call).
    Ensures global cache is fresh first (may enqueue / await daily refresh).
    """
    if not bool(getattr(settings, "PROJECT_NEWS_ENABLED", True)):
        return {"status": "disabled", "count": 0}

    # Ensure shared pool exists before ranking (may spend the day's RapidAPI budget).
    global_meta = await refresh_global_news(force=False)
    if global_meta.get("status") == "disabled":
        async with AsyncSessionLocal() as db:
            try:
                project, phases, query = await _load_project_context(db, project_id)
            except ValueError:
                return {"status": "error", "count": 0, "error": "project_not_found"}
            await _persist_project_ranked(
                db,
                project_id=project_id,
                query=query,
                ranked_articles=[],
                categories=default_news_categories(),
                status="disabled",
                error_message="RAPIDAPI_KEY non configurata",
            )
        return {"status": "disabled", "count": 0}

    async with _project_rank_lock(project_id):
        async with AsyncSessionLocal() as db:
            try:
                project, phases, query = await _load_project_context(db, project_id)
            except ValueError:
                return {"status": "error", "count": 0, "error": "project_not_found"}

            refresh_row = await db.get(ProjectNewsRefresh, project_id)
            categories = resolve_enabled_categories(refresh_row)
            categories_origin = "user"
            if not categories:
                categories, categories_origin = await suggest_categories_for_project(
                    project_name=project.name or "",
                    project_description=project.description or "",
                    phase_names=[p.name for p in phases if p.name],
                )
                if refresh_row is None:
                    refresh_row = ProjectNewsRefresh(project_id=project_id, status="empty")
                    db.add(refresh_row)
                refresh_row.categories = categories
                refresh_row.updated_at = _now()
                await db.commit()
                logger.info(
                    "project_news categories for %s via %s: %s",
                    project_id,
                    categories_origin,
                    categories,
                )

            articles = await _load_global_articles(
                db, categories=categories, limit=_max_fetch()
            )
            # Soft fallback: if filters match nothing, rank the whole shared pool.
            if not articles:
                articles = await _load_global_articles(db, categories=None, limit=_max_fetch())

            if not articles:
                # Keep an existing good cache when the shared pool is empty
                # (e.g. RapidAPI monthly quota) so refresh does not blank the UI.
                existing_count = (
                    await db.execute(
                        select(ProjectNewsItem.id).where(
                            ProjectNewsItem.project_id == project_id
                        )
                    )
                ).scalars().all()
                if refresh_row is not None and refresh_row.status == "ok" and existing_count:
                    logger.info(
                        "project_news keep cache for %s: global empty (status=%s) items=%s",
                        project_id,
                        global_meta.get("status"),
                        len(existing_count),
                    )
                    return {
                        "status": "ok",
                        "count": len(existing_count),
                        "query": query,
                        "categories": categories,
                        "global": global_meta.get("status"),
                        "kept_cache": True,
                    }
                await _persist_project_ranked(
                    db,
                    project_id=project_id,
                    query=query,
                    ranked_articles=[],
                    categories=categories,
                    status="ok",
                )
                return {
                    "status": "ok",
                    "count": 0,
                    "query": query,
                    "categories": categories,
                    "global": global_meta.get("status"),
                }

            ranked_meta = await _openrouter_rank(
                project_name=project.name or "",
                project_description=project.description or "",
                phase_names=[p.name for p in phases if p.name],
                articles=articles,
            )

            scored: List[Dict[str, Any]] = []
            if ranked_meta:
                by_i = {row["i"]: row for row in ranked_meta}
                for i, art in enumerate(articles):
                    meta = by_i.get(i)
                    score = float(meta["score"]) if meta else keyword_relevance_score(art, query)
                    scored.append({**art, "relevance_score": score})
            else:
                for art in articles:
                    scored.append(
                        {**art, "relevance_score": keyword_relevance_score(art, query)}
                    )

            scored = [a for a in scored if float(a.get("relevance_score") or 0) >= 0.2]
            scored.sort(key=lambda a: float(a.get("relevance_score") or 0), reverse=True)
            top = scored[:_max_items()]
            for i, art in enumerate(top):
                art["is_featured"] = i == 0

            await _persist_project_ranked(
                db,
                project_id=project_id,
                query=query,
                ranked_articles=top,
                categories=categories,
                status="ok",
            )
            return {
                "status": "ok",
                "count": len(top),
                "query": query,
                "categories": categories,
                "global": global_meta.get("status"),
            }


def enqueue_project_news_refresh(project_id: UUID) -> bool:
    """Fire-and-forget project re-rank from shared cache (no RapidAPI by itself)."""
    key = str(project_id)
    if key in _ENQUEUED_PROJECTS:
        return False
    if not bool(getattr(settings, "PROJECT_NEWS_ENABLED", True)):
        return False

    _ENQUEUED_PROJECTS.add(key)

    async def _run() -> None:
        try:
            await refresh_project_news(project_id)
        finally:
            _ENQUEUED_PROJECTS.discard(key)

    try:
        asyncio.get_running_loop().create_task(_run(), name=f"project-news-{key[:8]}")
    except RuntimeError:
        _ENQUEUED_PROJECTS.discard(key)
        return False
    return True


async def cleanup_project_news(
    db: AsyncSession,
    project_id: UUID,
) -> None:
    """
    Delete per-project news prefs + ranked items.

    Safe to call before project delete; DB FKs also ``ON DELETE CASCADE``.
    Does not touch the shared ``global_news_*`` pool.
    """
    await db.execute(
        delete(ProjectNewsItem).where(ProjectNewsItem.project_id == project_id)
    )
    await db.execute(
        delete(ProjectNewsRefresh).where(ProjectNewsRefresh.project_id == project_id)
    )
    _ENQUEUED_PROJECTS.discard(str(project_id))


async def seed_project_news_on_create(project_id: UUID) -> bool:
    """
    After project create: AI/heuristic category suggestion + re-rank from shared
    cache. No RapidAPI call by itself (may enqueue global refresh if cache stale).
    """
    if not bool(getattr(settings, "PROJECT_NEWS_ENABLED", True)):
        return False
    return enqueue_project_news_refresh(project_id)


async def resuggest_project_news_categories(
    db: AsyncSession,
    project_id: UUID,
) -> bool:
    """
    Clear stored category prefs so the next rank pass re-runs AI/heuristic
    suggestion from current title/description. Re-ranks shared cache only —
    does **not** call RapidAPI.
    """
    if not bool(getattr(settings, "PROJECT_NEWS_ENABLED", True)):
        return False
    refresh = await db.get(ProjectNewsRefresh, project_id)
    if refresh is None:
        refresh = ProjectNewsRefresh(project_id=project_id, status="empty")
        db.add(refresh)
    refresh.categories = []
    refresh.expires_at = _now() - timedelta(seconds=1)
    refresh.updated_at = _now()
    await db.flush()
    return enqueue_project_news_refresh(project_id)


async def update_project_news_categories(
    db: AsyncSession,
    project_id: UUID,
    categories: Sequence[Any],
    *,
    trigger_refresh: bool = True,
) -> Dict[str, Any]:
    """
    Persist enabled catalog categories and enqueue a re-rank from the shared
    global cache. Does **not** call RapidAPI — filter/rank only.
    """
    enabled = normalize_categories(categories, fill_default=False)
    if not enabled:
        raise ValueError(
            "Almeno una categoria del catalogo news è obbligatoria "
            "(Economy, Business, Markets, …)"
        )
    refresh = await db.get(ProjectNewsRefresh, project_id)
    if refresh is None:
        refresh = ProjectNewsRefresh(project_id=project_id, status="empty")
        db.add(refresh)
    prev = normalize_categories(getattr(refresh, "categories", None) or [], fill_default=False)
    refresh.categories = enabled
    refresh.updated_at = _now()
    refresh.expires_at = _now() - timedelta(seconds=1)
    await db.commit()

    changed = prev != enabled
    if trigger_refresh and changed and project_news_configured():
        enqueue_project_news_refresh(project_id)

    return await get_cached_project_news(
        db, project_id, trigger_refresh_if_stale=False, category_filter=None
    )


def _serialize_item(it: ProjectNewsItem) -> Dict[str, Any]:
    return {
        "id": str(it.id),
        "title": it.title,
        "url": it.url,
        "source": it.source,
        "image_url": resolve_display_image_url(it.image_url, it.url),
        "summary": it.summary,
        "category": it.category,
        "published_at": it.published_at.isoformat() if it.published_at else None,
        "relevance_score": it.relevance_score,
        "is_featured": bool(it.is_featured),
        "rank_order": it.rank_order,
    }


async def get_cached_project_news(
    db: AsyncSession,
    project_id: UUID,
    *,
    trigger_refresh_if_stale: bool = True,
    category_filter: Optional[str] = None,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Read-only project cache for the UI. May enqueue:
    - global RapidAPI refresh when the shared daily cache is expired
    - project re-rank from the shared pool when project cache is stale
    Never calls RapidAPI in-request.
    """
    refresh = await db.get(ProjectNewsRefresh, project_id)
    enabled = resolve_enabled_categories(refresh)
    items_q = (
        select(ProjectNewsItem)
        .where(ProjectNewsItem.project_id == project_id)
        .order_by(ProjectNewsItem.rank_order.asc())
    )
    cat_filter = normalize_category_id(category_filter) if category_filter else None
    if cat_filter:
        items_q = items_q.where(ProjectNewsItem.category == cat_filter)
    items = (await db.execute(items_q)).scalars().all()
    if limit is not None and limit > 0:
        items = list(items)[:limit]

    now = _now()
    stale = True
    status = "empty"
    fetched_at = None
    expires_at = None
    topic_query = None
    error_message = None

    if refresh is not None:
        status = refresh.status or "empty"
        fetched_at = refresh.fetched_at
        expires_at = refresh.expires_at
        topic_query = refresh.topic_query
        error_message = refresh.error_message
        stale = _is_expired(expires_at, now)

    global_meta = await _get_global_refresh(db)
    global_stale = global_meta is None or _is_expired(
        getattr(global_meta, "expires_at", None), now
    )
    if global_stale:
        stale = True

    configured = project_news_configured()
    if not configured and status != "disabled":
        status = "disabled"

    if trigger_refresh_if_stale and configured:
        if global_stale:
            enqueue_global_news_refresh(force=False)
        should_rank = False
        if refresh is None or len(items) == 0:
            should_rank = True
        elif stale:
            should_rank = True
        elif not getattr(refresh, "categories", None):
            should_rank = True
        if should_rank:
            enqueue_project_news_refresh(project_id)

    return {
        "project_id": str(project_id),
        "status": status if items or status in ("disabled", "error") else "empty",
        "stale": stale,
        "configured": configured,
        "topic_query": topic_query,
        "fetched_at": fetched_at.isoformat() if fetched_at else None,
        "expires_at": expires_at.isoformat() if expires_at else None,
        "error_message": error_message if status == "error" else None,
        "categories": enabled,
        "catalog": catalog_with_custom(enabled),
        "active_category": cat_filter,
        "items": [_serialize_item(it) for it in items],
    }


async def get_aggregated_project_news(
    db: AsyncSession,
    user_id: UUID,
    *,
    project_id: Optional[UUID] = None,
    category_filter: Optional[str] = None,
    limit: int = 60,
    trigger_refresh_if_stale: bool = True,
) -> Dict[str, Any]:
    """
    Aggregate cached news across projects the user can access.
    Reads DB only; may enqueue global refresh + project re-ranks.
    """
    from app.services.project_access import project_accessible_filter

    configured = project_news_configured()
    if trigger_refresh_if_stale and configured:
        global_meta = await _get_global_refresh(db)
        if global_meta is None or _is_expired(getattr(global_meta, "expires_at", None)):
            enqueue_global_news_refresh(force=False)

    projects = (
        await db.execute(
            select(Project)
            .where(project_accessible_filter(user_id))
            .order_by(Project.name.asc())
        )
    ).scalars().all()

    if project_id is not None:
        projects = [p for p in projects if p.id == project_id]

    project_summaries: List[Dict[str, Any]] = []
    merged: Dict[str, Dict[str, Any]] = {}
    any_stale = False
    enabled_union: List[str] = []
    cat_filter = normalize_category_id(category_filter) if category_filter else None

    for proj in projects:
        cached = await get_cached_project_news(
            db,
            proj.id,
            trigger_refresh_if_stale=trigger_refresh_if_stale,
            category_filter=None,
            limit=None,
        )
        if cached.get("stale"):
            any_stale = True
        for cid in cached.get("categories") or []:
            if cid not in enabled_union:
                enabled_union.append(cid)
        project_summaries.append(
            {
                "id": str(proj.id),
                "name": proj.name or "Progetto",
                "item_count": len(cached.get("items") or []),
                "categories": list(cached.get("categories") or []),
            }
        )
        for it in cached.get("items") or []:
            if not isinstance(it, dict):
                continue
            if cat_filter and normalize_category_id(it.get("category")) != cat_filter:
                continue
            url = _clean(it.get("url")).lower()
            if not url:
                continue
            row = {
                **it,
                "project_id": str(proj.id),
                "project_name": proj.name or "Progetto",
            }
            prev = merged.get(url)
            if prev is None:
                merged[url] = row
                continue
            if float(row.get("relevance_score") or 0) > float(prev.get("relevance_score") or 0):
                merged[url] = row

    items = list(merged.values())

    def _pub_ts(a: Dict[str, Any]) -> float:
        raw = a.get("published_at")
        if not isinstance(raw, str) or not raw:
            return 0.0
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        except Exception:
            return 0.0

    items.sort(
        key=lambda a: (-float(a.get("relevance_score") or 0), -_pub_ts(a))
    )
    if limit > 0:
        items = items[:limit]
    if items:
        items[0]["is_featured"] = True
        for it in items[1:]:
            it["is_featured"] = False

    status = "ok" if items else ("disabled" if not configured else "empty")
    return {
        "status": status,
        "stale": any_stale,
        "configured": configured,
        "categories": enabled_union,
        "catalog": catalog_with_custom(enabled_union),
        "active_category": cat_filter,
        "active_project_id": str(project_id) if project_id else None,
        "projects": project_summaries,
        "items": items,
    }


async def refresh_stale_project_rankings(*, limit: int = 20) -> Dict[str, Any]:
    """Re-rank projects whose local cache is missing/expired (from shared global pool)."""
    if not bool(getattr(settings, "PROJECT_NEWS_ENABLED", True)):
        return {"ranked": 0, "skipped": 0, "reason": "disabled"}
    if not project_news_configured():
        return {"ranked": 0, "skipped": 0, "reason": "no_api_key"}

    now = _now()
    async with AsyncSessionLocal() as db:
        projects = (await db.execute(select(Project.id))).scalars().all()
        refreshes = {
            r.project_id: r
            for r in (await db.execute(select(ProjectNewsRefresh))).scalars().all()
        }

    due: List[UUID] = []
    for pid in projects:
        meta = refreshes.get(pid)
        if meta is None or meta.expires_at is None or _is_expired(meta.expires_at, now):
            due.append(pid)
        if len(due) >= limit:
            break

    ranked = 0
    for pid in due:
        try:
            result = await refresh_project_news(pid)
            if result.get("status") in ("ok", "disabled"):
                ranked += 1
        except Exception:
            logger.exception("project_news ranking failed project=%s", pid)

    return {"ranked": ranked, "due": len(due)}


# Back-compat alias used by older imports / tests.
async def refresh_stale_project_news(*, limit: int = 20) -> Dict[str, Any]:
    return await refresh_stale_project_rankings(limit=limit)


async def project_news_worker_loop(interval_sec: float = 86400.0) -> None:
    """
    Daily worker: refresh shared global cache when expired, then re-rank projects.
    Interval defaults to 24h, matching PROJECT_NEWS_CACHE_TTL_HOURS — one fetch/day,
    not a continuous refresh loop.
    """
    interval = max(300.0, float(interval_sec or 86400.0))
    await asyncio.sleep(min(30.0, interval / 100.0))
    while True:
        try:
            global_stats = await refresh_global_news(force=False)
            rank_stats = {"ranked": 0, "skipped": 0, "reason": "idle"}
            if global_stats.get("status") == "disabled":
                rank_stats = {"ranked": 0, "skipped": 0, "reason": "disabled"}
            elif global_stats.get("status") in ("ok", "fresh", "cooldown"):
                rank_stats = await refresh_stale_project_rankings()
            # Always try image re-enrich on cooldown/fresh ticks (no RapidAPI).
            if global_stats.get("status") in ("fresh", "cooldown", "error"):
                try:
                    await reenrich_global_preview_images()
                except Exception:
                    logger.exception("project_news worker image re-enrich failed")
            logger.info(
                "project_news worker tick: global=%s ranks=%s",
                global_stats,
                rank_stats,
            )
        except Exception:
            logger.exception("project_news worker iteration failed")
        await asyncio.sleep(interval)
