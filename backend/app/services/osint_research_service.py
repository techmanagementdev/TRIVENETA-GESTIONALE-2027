"""
Deep OSINT web research for contact dossier generation.

Layers (in priority order):
  1. SpiderFoot passive/investigate scans (when SPIDERFOOT_ENABLED + instance reachable)
  2. Wikipedia full extract + cited external links
  3. Tavily advanced search (budget-limited, when TAVILY_API_KEY is set)
  4. DuckDuckGo investigative queries (free fallback)
  5. Full-text fetch of top article pages
"""

from __future__ import annotations

import asyncio
import logging
import re
import urllib.parse
from typing import Dict, List, Optional, Set, Tuple

import httpx
from bs4 import BeautifulSoup

from app.core.config import settings

logger = logging.getLogger(__name__)

_DDG_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120 Safari/537.36",
    "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
}

# Priority domains for full-text fetch (investigative value)
_PRIORITY_DOMAINS = (
    "wikipedia.org", "repubblica.it", "corriere.it", "ilmanifesto.it",
    "unionesarda.it", "lanuovasardegna.it", "sardiniapost.it", "ilfattoquotidiano.it",
    "ansa.it", "agi.it", "ilsole24ore.com", "lastampa.it", "ilgiornale.it",
    "archivio.unita.news", "rainews.it", "europeo.it",
)

_SKIP_URL_PATTERNS = (
    "facebook.com", "instagram.com", "twitter.com", "x.com",
    "youtube.com", "tiktok.com", "goodreads.com", "amazon.",
    "linkedin.com/in",  # often login-walled; keep search snippets only
)

_OSINT_QUERY_TEMPLATES = [
    '"{name}"',
    '"{name}" wikipedia OR biografia OR curriculum vitae',
    '"{name}" processo OR condanna OR arresto OR inchiesta OR tribunale',
    '"{name}" bancarotta OR fallimento OR crac OR frode',
    '"{name}" società OR partecipazioni OR amministratore OR CDA OR holding',
    '"{name}" politica OR governo OR partito OR giunta OR elezioni',
    '"{name}" diffamazione OR radiato OR ordine giornalisti',
    '"{name}" libri OR pubblicazioni OR opere OR autore',
    '"{name}" intervista OR articolo OR cronaca',
    '"{name}" patrimonio OR immobili OR società offshore OR Londra',
]

_MAX_DDG_RESULTS = 8
_MAX_SOURCES = 40
_MAX_PAGE_CHARS = 6000
_MAX_WIKI_CHARS = 12000
_MAX_TOTAL_CONTEXT = 50000
_MAX_TAVILY_RESULTS = 8

_TAVILY_COMPREHENSIVE_QUERY = (
    '"{name}" biografia carriera formazione processi condanne arresto '
    "bancarotta società partecipazioni relazioni politiche inchiesta giudiziaria"
)
_TAVILY_JUDICIAL_QUERY = (
    '"{name}" processo tribunale condanna bancarotta frode inchiesta penale'
)


async def _ddg_search(query: str, max_results: int = _MAX_DDG_RESULTS) -> List[dict]:
    try:
        encoded = urllib.parse.quote_plus(query)
        url = f"https://html.duckduckgo.com/html/?q={encoded}"
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=8.0, read=15.0)) as client:
            r = await client.get(url, headers=_DDG_HEADERS)
            if r.status_code != 200:
                return []
            soup = BeautifulSoup(r.text, "html.parser")
            results = []
            for item in soup.select(".result")[:max_results]:
                title_el = item.select_one(".result__a")
                snippet_el = item.select_one(".result__snippet")
                if not title_el:
                    continue
                href = title_el.get("href", "")
                if "uddg=" in href:
                    m = re.search(r"uddg=([^&]+)", href)
                    if m:
                        href = urllib.parse.unquote(m.group(1))
                results.append({
                    "title": title_el.get_text(strip=True),
                    "snippet": snippet_el.get_text(strip=True) if snippet_el else "",
                    "url": href,
                })
            return results
    except Exception as e:
        logger.warning("osint_research ddg query=%r failed: %s", query, e)
        return []


async def _fetch_wikipedia_bundle(name: str) -> Tuple[str, Optional[dict], List[str]]:
    """Fetch Wikipedia extract + external reference URLs for the person."""
    for wiki_lang in ("it", "en"):
        try:
            search_url = (
                f"https://{wiki_lang}.wikipedia.org/w/api.php?"
                f"action=opensearch&search={urllib.parse.quote(name)}&limit=3&format=json"
            )
            async with httpx.AsyncClient(timeout=15.0) as client:
                sr = await client.get(search_url, headers=_DDG_HEADERS)
                if sr.status_code != 200:
                    continue
                data = sr.json()
                if len(data) < 4 or not data[1]:
                    continue
                title = data[1][0]
                page_url = (
                    data[3][0] if data[3]
                    else f"https://{wiki_lang}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
                )

                extract_url = (
                    f"https://{wiki_lang}.wikipedia.org/w/api.php?"
                    f"action=query&prop=extracts&explaintext=true&titles={urllib.parse.quote(title)}"
                    f"&format=json&redirects=1"
                )
                er = await client.get(extract_url, headers=_DDG_HEADERS)
                if er.status_code != 200:
                    continue
                pages = er.json().get("query", {}).get("pages", {})
                extract = ""
                for _pid, page in pages.items():
                    extract = (page.get("extract") or "").strip()
                if len(extract) < 200:
                    continue
                if len(extract) > _MAX_WIKI_CHARS:
                    extract = extract[:_MAX_WIKI_CHARS] + "\n[... troncato ...]"

                # External links cited in the article (high-value investigative sources)
                ext_urls: List[str] = []
                parse_url = (
                    f"https://{wiki_lang}.wikipedia.org/w/api.php?"
                    f"action=parse&page={urllib.parse.quote(title)}&prop=externallinks&format=json"
                )
                pr = await client.get(parse_url, headers=_DDG_HEADERS)
                if pr.status_code == 200:
                    links = pr.json().get("parse", {}).get("externallinks", []) or []
                    for link in links:
                        if isinstance(link, str) and link.startswith("http"):
                            low = link.lower()
                            if any(skip in low for skip in _SKIP_URL_PATTERNS):
                                continue
                            ext_urls.append(link)

                return extract, {"label": f"Wikipedia ({wiki_lang}): {title}", "url": page_url}, ext_urls[:12]
        except Exception as e:
            logger.warning("osint_research wikipedia name=%r lang=%s failed: %s", name, wiki_lang, e)
    return "", None, []


def _should_fetch_full_page(url: str) -> bool:
    if not url or not url.startswith("http"):
        return False
    low = url.lower()
    if any(p in low for p in _SKIP_URL_PATTERNS):
        return False
    return any(d in low for d in _PRIORITY_DOMAINS)


async def _fetch_page_text(url: str) -> str:
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=8.0, read=12.0),
            follow_redirects=True,
        ) as client:
            r = await client.get(url, headers=_DDG_HEADERS)
            if r.status_code != 200 or "text/html" not in r.headers.get("content-type", ""):
                return ""
            soup = BeautifulSoup(r.text, "html.parser")
            for tag in soup(["script", "style", "nav", "footer", "header", "aside", "form", "iframe"]):
                tag.decompose()
            # Prefer article/main content
            main = soup.select_one("article") or soup.select_one("main") or soup.select_one("#mw-content-text") or soup.body
            if not main:
                return ""
            text = re.sub(r"\n{3,}", "\n\n", main.get_text("\n", strip=True))
            if len(text) > _MAX_PAGE_CHARS:
                text = text[:_MAX_PAGE_CHARS] + "\n[... troncato ...]"
            return text
    except Exception as e:
        logger.debug("osint_research page fetch url=%s failed: %s", url, e)
        return ""


def _tavily_settings() -> Tuple[str, int, str]:
    api_key = (getattr(settings, "TAVILY_API_KEY", "") or "").strip()
    max_searches = max(0, int(getattr(settings, "TAVILY_MAX_SEARCHES_PER_RUN", 2) or 2))
    depth = (getattr(settings, "TAVILY_SEARCH_DEPTH", "advanced") or "advanced").strip().lower()
    if depth not in ("basic", "advanced"):
        depth = "advanced"
    return api_key, max_searches, depth


def _tavily_available() -> bool:
    try:
        import tavily  # noqa: F401
        return True
    except ImportError:
        return False


def _tavily_search_sync(
    query: str,
    api_key: str,
    search_depth: str,
    max_results: int = _MAX_TAVILY_RESULTS,
) -> Tuple[List[dict], str]:
    """Run one Tavily search (sync — called via asyncio.to_thread)."""
    try:
        from tavily import TavilyClient
    except ImportError:
        logger.warning("osint_research: tavily-python not installed — skipping Tavily")
        return [], ""

    client = TavilyClient(api_key=api_key)
    response = client.search(
        query=query,
        search_depth=search_depth,
        max_results=max_results,
        include_answer=True,
        include_raw_content=False,
    )
    answer = (response.get("answer") or "").strip()
    results: List[dict] = []
    for item in response.get("results") or []:
        if not isinstance(item, dict):
            continue
        url = (item.get("url") or "").strip()
        title = (item.get("title") or "").strip() or url
        content = (item.get("content") or "").strip()
        if not url:
            continue
        results.append({
            "title": title,
            "snippet": content[:600],
            "url": url,
            "full_text": content if len(content) > 200 else "",
            "is_tavily": True,
            "tavily_score": item.get("score"),
        })
    return results, answer


async def _tavily_search(
    query: str,
    api_key: str,
    search_depth: str,
) -> Tuple[List[dict], str]:
    try:
        return await asyncio.to_thread(
            _tavily_search_sync, query, api_key, search_depth, _MAX_TAVILY_RESULTS,
        )
    except Exception as e:
        logger.warning("osint_research tavily query=%r failed: %s", query, e)
        return [], ""


async def _run_tavily_phase(
    name: str,
    extra_hints: Optional[List[str]],
    wiki_text: str,
) -> Tuple[List[dict], int]:
    """
    Budget-aware Tavily searches. Returns (results, credits_used_estimate).
    Advanced = 2 credits, basic = 1 credit per search.
    """
    api_key, max_searches, depth = _tavily_settings()
    if not api_key or max_searches <= 0 or not _tavily_available():
        return [], 0

    credit_per_search = 2 if depth == "advanced" else 1
    queries: List[str] = [_TAVILY_COMPREHENSIVE_QUERY.format(name=name)]

    # Second search only when budget allows and Wikipedia is thin or hints exist
    wiki_thin = len(wiki_text) < 800
    if max_searches >= 2 and (wiki_thin or extra_hints):
        if extra_hints:
            hint = extra_hints[0].strip()
            queries.append(f'"{name}" {hint} processo società inchiesta')
        else:
            queries.append(_TAVILY_JUDICIAL_QUERY.format(name=name))

    queries = queries[:max_searches]
    all_results: List[dict] = []
    credits_used = 0

    for q in queries:
        batch, answer = await _tavily_search(q, api_key, depth)
        credits_used += credit_per_search
        # Usage accounting: 1 event per search, priced in Tavily credits.
        from app.services.ai_usage import record_ai_usage, tavily_cost_per_credit_usd

        await record_ai_usage(
            provider="tavily",
            model=f"tavily-search-{depth}",
            module="osint_web_research",
            request_units=float(credit_per_search),
            cost_usd=credit_per_search * tavily_cost_per_credit_usd(),
            cost_source="pricing_table",
            extra={"query": q[:200]},
        )
        if answer:
            all_results.append({
                "title": f"Tavily sintesi: {q[:60]}",
                "snippet": answer[:800],
                "url": "",
                "full_text": answer,
                "is_tavily": True,
                "is_tavily_answer": True,
            })
        all_results.extend(batch)

    logger.info(
        "osint_research tavily name=%r searches=%d depth=%s credits~%d results=%d",
        name, len(queries), depth, credits_used, len(all_results),
    )
    return all_results, credits_used


def _extract_followup_terms(snippets: List[str], name: str) -> List[str]:
    """Pull company/person names from snippets for targeted follow-up searches."""
    terms: Set[str] = set()
    name_parts = set(name.lower().split())
    # Capitalized multi-word phrases (Italian proper nouns)
    for text in snippets:
        for m in re.finditer(r"\b([A-Z][a-zàèéìòù]+(?:\s+[A-Z][a-zàèéìòù]+){0,3})\b", text):
            phrase = m.group(1).strip()
            words = phrase.lower().split()
            if any(w in name_parts for w in words):
                continue
            if len(phrase) > 4 and phrase not in ("Unione Sarda", "La Nuova", "Il Manifesto"):
                terms.add(phrase)
        # Company-like tokens
        for m in re.finditer(r"\b([A-Z][A-Za-z0-9]+(?:\s+[A-Z][A-Za-z0-9]+)*)\s+(?:srl|SpA|S\.p\.A\.|Srl)\b", text):
            terms.add(m.group(0))
    return list(terms)[:4]


async def fetch_osint_web_context(
    name: str,
    extra_hints: Optional[List[str]] = None,
    contact_profile: Optional[dict] = None,
) -> Tuple[str, List[dict], dict]:
    """
    Deep web research for OSINT dossier generation.
    Returns (formatted_context_block, sources_list, extras).
    extras may contain {"spiderfoot": {...}} when SpiderFoot is configured.
    """
    from app.services.spiderfoot_service import run_spiderfoot_research

    sf_task = asyncio.create_task(run_spiderfoot_research(name, contact_profile))
    queries = [t.format(name=name) for t in _OSINT_QUERY_TEMPLATES]
    if extra_hints:
        for hint in extra_hints[:3]:
            if hint and hint.strip():
                queries.append(f'"{name}" {hint.strip()}')

    all_results: List[dict] = []
    seen_urls: Set[str] = set()

    # Phase 1: Wikipedia (highest signal — full extract + cited external links)
    wiki_text, wiki_source, wiki_ext_urls = await _fetch_wikipedia_bundle(name)
    if wiki_source and wiki_source["url"] not in seen_urls:
        seen_urls.add(wiki_source["url"])
        all_results.insert(0, {
            "title": wiki_source["label"],
            "snippet": wiki_text[:500] + ("..." if len(wiki_text) > 500 else ""),
            "url": wiki_source["url"],
            "full_text": wiki_text,
            "is_wikipedia": True,
        })

    # Phase 2: Tavily (budget-limited — 1-2 searches per enrichment when configured)
    tavily_results, tavily_credits = await _run_tavily_phase(name, extra_hints, wiki_text)
    for r in tavily_results:
        url = (r.get("url") or "").strip()
        if r.get("is_tavily_answer") or (url and url not in seen_urls):
            if url:
                seen_urls.add(url)
            all_results.append(r)

    # Phase 3: DDG searches (staggered to reduce rate-limiting; skip if Tavily returned well)
    ddg_query_limit = 4 if tavily_results else len(queries)
    for q in queries[:ddg_query_limit]:
        batch = await _ddg_search(q)
        for r in batch:
            url = (r.get("url") or "").strip()
            if url and url not in seen_urls and r.get("title"):
                seen_urls.add(url)
                all_results.append(r)
        await asyncio.sleep(0.35)

    # Phase 4: follow-up DDG searches from entities in snippets
    snippet_texts = [r.get("snippet", "") for r in all_results if r.get("snippet")]
    if wiki_text:
        snippet_texts.append(wiki_text[:3000])
    followup_terms = _extract_followup_terms(snippet_texts, name)
    if followup_terms:
        followup_batches = await asyncio.gather(
            *[_ddg_search(f'"{name}" {term}') for term in followup_terms],
            return_exceptions=True,
        )
        for batch in followup_batches:
            if not isinstance(batch, list):
                continue
            for r in batch:
                url = (r.get("url") or "").strip()
                if url and url not in seen_urls and r.get("title"):
                    seen_urls.add(url)
                    all_results.append(r)

    # Phase 5: fetch Wikipedia-cited articles (often judicial/news sources DDG misses)
    for ext_url in wiki_ext_urls:
        if ext_url not in seen_urls:
            seen_urls.add(ext_url)
            try:
                host = urllib.parse.urlparse(ext_url).netloc.replace("www.", "")
            except Exception:
                host = "fonte esterna"
            all_results.append({
                "title": f"Fonte Wikipedia: {host}",
                "snippet": "",
                "url": ext_url,
            })

    # Phase 6: full-text fetch for priority URLs (skip Wikipedia/Tavily — already have text)
    fetch_candidates = [
        r for r in all_results
        if not r.get("full_text") and _should_fetch_full_page(r.get("url", ""))
    ][:10]

    if fetch_candidates:
        page_texts = await asyncio.gather(
            *[_fetch_page_text(r["url"]) for r in fetch_candidates],
            return_exceptions=True,
        )
        for r, text in zip(fetch_candidates, page_texts):
            if isinstance(text, str) and len(text) > 300:
                r["full_text"] = text

    # Build output
    sources: List[dict] = []
    lines = [f"RICERCA OSINT APPROFONDITA per \"{name}\":", ""]
    total_chars = 0

    for r in all_results[:_MAX_SOURCES]:
        title = r.get("title", "")
        url = r.get("url", "")
        snippet = r.get("snippet", "")
        full = r.get("full_text", "")

        label = title or "Fonte Tavily"
        sources.append({"label": label, "url": url or "(sintesi Tavily)"})

        block = f"### {title}\n"
        if url:
            block += f"URL: {url}\n"
        if full:
            block += f"CONTENUTO COMPLETO:\n{full}\n"
        elif snippet:
            block += f"SNIPPET: {snippet}\n"

        if total_chars + len(block) > _MAX_TOTAL_CONTEXT:
            block = block[: max(0, _MAX_TOTAL_CONTEXT - total_chars)]
            lines.append(block)
            break
        lines.append(block)
        total_chars += len(block)

    if not sources:
        sf_context, sf_sources, sf_data = await sf_task
        extras = {"spiderfoot": sf_data} if sf_data else {}
        if sf_context:
            return sf_context, sf_sources, extras
        return "", [], extras

    sf_context, sf_sources, sf_data = await sf_task
    extras = {"spiderfoot": sf_data} if sf_data else {}

    if sf_context:
        sf_block = f"### SpiderFoot OSINT\n{sf_context}\n"
        lines.insert(1, sf_block)
        total_chars += len(sf_block)
        for s in sf_sources:
            sources.insert(0, s)

    logger.info(
        "osint_research name=%r sources=%d wiki=%s tavily_credits~%d pages_fetched=%d spiderfoot=%s",
        name, len(sources), bool(wiki_text), tavily_credits,
        sum(1 for r in all_results if r.get("full_text") and not r.get("is_wikipedia")),
        bool(sf_data),
    )
    return "\n".join(lines), sources, extras
