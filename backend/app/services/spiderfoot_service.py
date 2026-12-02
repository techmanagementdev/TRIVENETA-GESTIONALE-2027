"""
SpiderFoot OSINT integration (https://github.com/smicallef/spiderfoot).

Calls a running SpiderFoot instance via its REST API (default :5001).
SpiderFoot must be deployed separately — e.g. `python3 ./sf.py -l 127.0.0.1:5001`
or the official Docker image.

When enabled, runs passive/investigate scans on contact-derived targets
(name, email, company domain) and merges findings into dossier research.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

_TERMINAL_STATUSES = frozenset({"FINISHED", "ABORTED", "ERROR-FAILED", "ABORT-REQUESTED"})

_FREE_EMAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.it", "hotmail.com",
    "outlook.com", "live.com", "icloud.com", "me.com", "aol.com",
    "libero.it", "virgilio.it", "tin.it", "alice.it", "fastwebnet.it",
    "proton.me", "protonmail.com", "gmx.com", "gmx.net", "mail.com",
})

# Event types most useful for person/entity dossiers
_PRIORITY_EVENT_TYPES = (
    "EMAILADDR",
    "PHONE_NUMBER",
    "HUMAN_NAME",
    "USERNAME",
    "SOCIAL_MEDIA",
    "ACCOUNT_EXTERNAL_OWNED",
    "ACCOUNT_EXTERNAL_USER_SHARED",
    "COMPANY_NAME",
    "DOMAIN_NAME",
    "INTERNET_NAME",
    "AFFILIATE_INTERNET_NAME",
    "AFFILIATE_EMAILADDR",
    "AFFILIATE_DOMAIN_NAME",
    "LINKED_URL_EXTERNAL",
    "LINKED_URL_INTERNAL",
    "GEOINFO",
    "RAW_RIR_DATA",
    "BREACH",
    "LEAKSITE_CONTENT",
    "DARKNET_MENTION",
    "MALICIOUS_AFFILIATE",
    "MALICIOUS_EMAILADDR",
    "SIMILAR_ACCOUNT_EXTERNAL",
    "PROVIDER_HOSTING",
    "TCP_PORT_OPEN",
    "SSL_CERTIFICATE_ISSUED",
)

_EVENT_TYPE_LABELS = {
    "EMAILADDR": "Email",
    "PHONE_NUMBER": "Telefono",
    "HUMAN_NAME": "Nome",
    "USERNAME": "Username",
    "SOCIAL_MEDIA": "Social media",
    "ACCOUNT_EXTERNAL_OWNED": "Account",
    "ACCOUNT_EXTERNAL_USER_SHARED": "Account condiviso",
    "COMPANY_NAME": "Società",
    "DOMAIN_NAME": "Dominio",
    "INTERNET_NAME": "Host/dominio",
    "AFFILIATE_INTERNET_NAME": "Dominio affiliato",
    "AFFILIATE_EMAILADDR": "Email affiliata",
    "AFFILIATE_DOMAIN_NAME": "Dominio affiliato",
    "LINKED_URL_EXTERNAL": "URL",
    "LINKED_URL_INTERNAL": "URL interno",
    "GEOINFO": "Geolocalizzazione",
    "RAW_RIR_DATA": "WHOIS/RIR",
    "BREACH": "Data breach",
    "LEAKSITE_CONTENT": "Leak site",
    "DARKNET_MENTION": "Dark web",
    "SIMILAR_ACCOUNT_EXTERNAL": "Account simile",
    "PROVIDER_HOSTING": "Hosting",
    "TCP_PORT_OPEN": "Porta aperta",
    "SSL_CERTIFICATE_ISSUED": "Certificato SSL",
}


def _sf_settings() -> Tuple[bool, str, str, int, int, Optional[str], Optional[str]]:
    enabled = bool(getattr(settings, "SPIDERFOOT_ENABLED", False))
    base_url = (getattr(settings, "SPIDERFOOT_BASE_URL", "") or "").strip().rstrip("/")
    usecase = (getattr(settings, "SPIDERFOOT_USECASE", "passive") or "passive").strip().lower()
    timeout = max(30, int(getattr(settings, "SPIDERFOOT_TIMEOUT_SEC", 180) or 180))
    max_targets = max(1, min(4, int(getattr(settings, "SPIDERFOOT_MAX_TARGETS", 2) or 2)))
    user = (getattr(settings, "SPIDERFOOT_USERNAME", "") or "").strip() or None
    password = (getattr(settings, "SPIDERFOOT_PASSWORD", "") or "").strip() or None
    if usecase not in ("passive", "investigate", "footprint", "all"):
        usecase = "passive"
    return enabled and bool(base_url), base_url, usecase, timeout, max_targets, user, password


def spiderfoot_available() -> bool:
    ok, _, _, _, _, _, _ = _sf_settings()
    return ok


def _auth(user: Optional[str], password: Optional[str]):
    if user and password:
        return httpx.DigestAuth(user, password)
    return None


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _domain_from_email(email: str) -> Optional[str]:
    email = email.strip().lower()
    if "@" not in email:
        return None
    domain = email.rsplit("@", 1)[-1]
    if domain in _FREE_EMAIL_DOMAINS:
        return None
    if re.match(r"^[a-z0-9.-]+\.[a-z]{2,}$", domain):
        return domain
    return None


def _extract_domain(text: str) -> Optional[str]:
    text = _clean(text)
    if not text:
        return None
    m = re.search(r"(?:https?://)?(?:www\.)?([a-z0-9.-]+\.[a-z]{2,})", text, re.I)
    if not m:
        return None
    domain = m.group(1).lower()
    if domain in _FREE_EMAIL_DOMAINS:
        return None
    return domain


def derive_spiderfoot_targets(
    contact_name: str,
    contact_profile: Optional[Dict[str, Any]] = None,
    max_targets: int = 2,
) -> List[Tuple[str, str]]:
    """
    Build SpiderFoot scan targets from contact data.
    Returns list of (target_value, target_type_hint) — type is informational;
    SpiderFoot auto-detects via targetTypeFromString.
    """
    profile = contact_profile or {}
    targets: List[Tuple[str, str]] = []
    seen: Set[str] = set()

    def add(value: str, hint: str) -> None:
        v = _clean(value)
        if not v or v.lower() in seen:
            return
        seen.add(v.lower())
        targets.append((v, hint))

    name = _clean(contact_name)
    if name and len(name) >= 3:
        add(name, "HUMAN_NAME")

    for key in ("email",):
        add(str(profile.get(key) or ""), "EMAILADDR")

    basic = profile.get("basic_info") or {}
    if isinstance(basic, dict):
        add(str(basic.get("email") or ""), "EMAILADDR")
        add(str(basic.get("phone") or ""), "PHONE_NUMBER")

    add(str(profile.get("phone") or ""), "PHONE_NUMBER")

    email = _clean(str(profile.get("email") or basic.get("email") or ""))
    domain = _domain_from_email(email) if email else None
    if domain:
        add(domain, "INTERNET_NAME")

    for we in (profile.get("work_experiences") or [])[:3]:
        if not isinstance(we, dict):
            continue
        company = _clean(we.get("company") or "")
        if company:
            add(company, "COMPANY_NAME")
        for field in ("website", "url", "domain"):
            d = _extract_domain(str(we.get(field) or ""))
            if d:
                add(d, "INTERNET_NAME")

    for hint in (profile.get("osint_hints") or []):
        if isinstance(hint, str):
            d = _extract_domain(hint)
            if d:
                add(d, "INTERNET_NAME")

    return targets[:max_targets]


class SpiderFootClient:
    """Minimal async client for SpiderFoot web API."""

    def __init__(
        self,
        base_url: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        timeout: float = 30.0,
    ):
        self.base_url = base_url.rstrip("/")
        self._auth = _auth(username, password)
        self._timeout = timeout

    def _headers(self) -> Dict[str, str]:
        return {"Accept": "application/json"}

    async def ping(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=self._timeout, auth=self._auth) as client:
                r = await client.get(f"{self.base_url}/ping", headers=self._headers())
                if r.status_code != 200:
                    return False
                data = r.json()
                return isinstance(data, list) and len(data) >= 1 and data[0] == "SUCCESS"
        except Exception as e:
            logger.warning("spiderfoot ping failed url=%s: %s", self.base_url, e)
            return False

    async def start_scan(
        self,
        scan_name: str,
        scan_target: str,
        usecase: str = "passive",
    ) -> Optional[str]:
        params = {
            "scanname": scan_name[:120],
            "scantarget": scan_target,
            "usecase": usecase,
            "modulelist": "",
            "typelist": "",
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout, auth=self._auth) as client:
                r = await client.get(
                    f"{self.base_url}/startscan",
                    params=params,
                    headers=self._headers(),
                )
                if r.status_code != 200:
                    logger.warning("spiderfoot startscan HTTP %s target=%r", r.status_code, scan_target)
                    return None
                data = r.json()
                if isinstance(data, list) and len(data) >= 2 and data[0] == "SUCCESS":
                    return str(data[1])
                logger.warning("spiderfoot startscan rejected target=%r response=%s", scan_target, data)
                return None
        except Exception as e:
            logger.warning("spiderfoot startscan failed target=%r: %s", scan_target, e)
            return None

    async def scan_status(self, scan_id: str) -> Optional[str]:
        try:
            async with httpx.AsyncClient(timeout=self._timeout, auth=self._auth) as client:
                r = await client.get(
                    f"{self.base_url}/scanstatus",
                    params={"id": scan_id},
                    headers=self._headers(),
                )
                if r.status_code != 200:
                    return None
                data = r.json()
                if isinstance(data, list) and len(data) >= 6:
                    return str(data[5])
        except Exception as e:
            logger.debug("spiderfoot scanstatus id=%s: %s", scan_id, e)
        return None

    async def stop_scan(self, scan_id: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=self._timeout, auth=self._auth) as client:
                await client.get(
                    f"{self.base_url}/stopscan",
                    params={"id": scan_id},
                    headers=self._headers(),
                )
        except Exception as e:
            logger.debug("spiderfoot stopscan id=%s: %s", scan_id, e)

    async def export_results(self, scan_id: str) -> List[Dict[str, Any]]:
        try:
            async with httpx.AsyncClient(timeout=max(self._timeout, 60.0), auth=self._auth) as client:
                r = await client.get(
                    f"{self.base_url}/scanexportjsonmulti",
                    params={"ids": scan_id},
                    headers=self._headers(),
                )
                if r.status_code != 200:
                    return []
                data = r.json()
                if isinstance(data, list):
                    return [x for x in data if isinstance(x, dict)]
        except Exception as e:
            logger.warning("spiderfoot export failed id=%s: %s", scan_id, e)
        return []


def _parse_results(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_type: Dict[str, List[Dict[str, str]]] = {}
    emails: List[str] = []
    phones: List[str] = []
    domains: List[str] = []
    social: List[str] = []
    companies: List[str] = []
    urls: List[str] = []
    breaches: List[str] = []
    network_nodes: List[Dict[str, str]] = []

    seen_data: Set[str] = set()

    for ev in events:
        if str(ev.get("false_positive", "0")) in ("1", "true", "True"):
            continue
        event_type = _clean(ev.get("event_type") or ev.get("type"))
        data = _clean(ev.get("data"))
        module = _clean(ev.get("module"))
        source = _clean(ev.get("source_data"))
        if not data or data.lower() in seen_data:
            continue
        seen_data.add(data.lower())

        by_type.setdefault(event_type, []).append({
            "data": data,
            "module": module,
            "source": source,
        })

        low = data.lower()
        if event_type == "EMAILADDR" and "@" in data:
            emails.append(data)
        elif event_type == "PHONE_NUMBER":
            phones.append(data)
        elif event_type in ("DOMAIN_NAME", "INTERNET_NAME", "AFFILIATE_INTERNET_NAME", "AFFILIATE_DOMAIN_NAME"):
            domains.append(data)
        elif event_type in ("SOCIAL_MEDIA", "ACCOUNT_EXTERNAL_OWNED", "SIMILAR_ACCOUNT_EXTERNAL", "USERNAME"):
            social.append(data)
        elif event_type == "COMPANY_NAME":
            companies.append(data)
            network_nodes.append({"label": data, "rel": "Società (SpiderFoot)", "sector": "Impresa"})
        elif event_type in ("LINKED_URL_EXTERNAL", "LINKED_URL_INTERNAL") and data.startswith("http"):
            urls.append(data)
        elif event_type in ("BREACH", "LEAKSITE_CONTENT", "DARKNET_MENTION"):
            breaches.append(f"{event_type}: {data}")

        if event_type in ("AFFILIATE_EMAILADDR",) and "@" in data:
            emails.append(data)

    def uniq(items: List[str], limit: int = 30) -> List[str]:
        return list(dict.fromkeys(items))[:limit]

    return {
        "event_count": len(seen_data),
        "by_type": {k: v[:20] for k, v in by_type.items()},
        "emails": uniq(emails),
        "phones": uniq(phones),
        "domains": uniq(domains),
        "social_profiles": uniq(social),
        "companies": uniq(companies),
        "urls": uniq(urls, 40),
        "breaches": uniq(breaches, 15),
        "network_nodes": network_nodes[:12],
    }


def _format_context_block(
    contact_name: str,
    scans: List[Dict[str, Any]],
    parsed: Dict[str, Any],
) -> str:
    lines = [
        f"RICERCA SPIDERFOOT OSINT per \"{contact_name}\":",
        f"Scansioni completate: {len(scans)} | Eventi unici: {parsed.get('event_count', 0)}",
        "",
    ]

    for scan in scans:
        lines.append(
            f"- Scan \"{scan.get('name')}\" → target {scan.get('target')} "
            f"({scan.get('status')}, {scan.get('event_count', 0)} eventi)"
        )
    lines.append("")

    sections = [
        ("EMAILADDR", parsed.get("emails")),
        ("PHONE_NUMBER", parsed.get("phones")),
        ("SOCIAL_MEDIA / ACCOUNT", parsed.get("social_profiles")),
        ("COMPANY_NAME", parsed.get("companies")),
        ("DOMAIN / HOST", parsed.get("domains")),
        ("BREACH / LEAK", parsed.get("breaches")),
        ("URL", parsed.get("urls")),
    ]

    for title, items in sections:
        if not items:
            continue
        lines.append(f"#### {title}")
        for item in items[:25]:
            lines.append(f"- {item}")
        lines.append("")

    by_type = parsed.get("by_type") or {}
    other_types = [
        t for t in sorted(by_type.keys())
        if t not in {x.split()[0] for x, _ in sections}
        and t in _PRIORITY_EVENT_TYPES
    ]
    for etype in other_types[:8]:
        label = _EVENT_TYPE_LABELS.get(etype, etype)
        entries = by_type.get(etype) or []
        if not entries:
            continue
        lines.append(f"#### {label} ({etype})")
        for entry in entries[:15]:
            mod = entry.get("module")
            suffix = f" [modulo: {mod}]" if mod else ""
            lines.append(f"- {entry.get('data')}{suffix}")
        lines.append("")

    return "\n".join(lines).strip()


async def _run_single_scan(
    client: SpiderFootClient,
    scan_name: str,
    target: str,
    usecase: str,
    poll_interval: float,
    deadline: float,
) -> Tuple[Optional[str], List[Dict[str, Any]], str]:
    scan_id = await client.start_scan(scan_name, target, usecase=usecase)
    if not scan_id:
        return None, [], "FAILED"

    status = "STARTING"
    while time.monotonic() < deadline:
        await asyncio.sleep(poll_interval)
        status = await client.scan_status(scan_id) or status
        if status in _TERMINAL_STATUSES:
            break

    if status not in _TERMINAL_STATUSES:
        await client.stop_scan(scan_id)
        status = "TIMEOUT-PARTIAL"

    events = await client.export_results(scan_id)
    return scan_id, events, status


async def run_spiderfoot_research(
    contact_name: str,
    contact_profile: Optional[Dict[str, Any]] = None,
) -> Tuple[str, List[dict], Dict[str, Any]]:
    """
    Run SpiderFoot scans for a contact when configured.
    Returns (context_text, sources_list, structured_payload).
    """
    empty: Tuple[str, List[dict], Dict[str, Any]] = ("", [], {})

    ok, base_url, usecase, timeout_sec, max_targets, user, password = _sf_settings()
    if not ok:
        return empty

    targets = derive_spiderfoot_targets(contact_name, contact_profile, max_targets=max_targets)
    if not targets:
        logger.info("spiderfoot: no targets for contact %r", contact_name)
        return empty

    client = SpiderFootClient(base_url, username=user, password=password, timeout=30.0)
    if not await client.ping():
        logger.warning("spiderfoot unreachable at %s — skipping", base_url)
        return empty

    poll_interval = 4.0
    per_scan_budget = max(45.0, timeout_sec / max(len(targets), 1))
    overall_deadline = time.monotonic() + timeout_sec

    all_events: List[Dict[str, Any]] = []
    scan_meta: List[Dict[str, Any]] = []
    sources: List[dict] = []

    for idx, (target, hint) in enumerate(targets):
        remaining = overall_deadline - time.monotonic()
        if remaining < 20:
            logger.info("spiderfoot: timeout budget exhausted after %d scans", idx)
            break

        scan_deadline = min(overall_deadline, time.monotonic() + per_scan_budget)
        safe_target = re.sub(r"[^\w\s@.-]", "", target)[:80]
        scan_name = f"OSINT {contact_name[:40]} — {safe_target[:40]}"

        scan_id, events, status = await _run_single_scan(
            client,
            scan_name=scan_name,
            target=target,
            usecase=usecase,
            poll_interval=poll_interval,
            deadline=scan_deadline,
        )

        if not scan_id:
            continue

        all_events.extend(events)
        scan_meta.append({
            "id": scan_id,
            "name": scan_name,
            "target": target,
            "target_hint": hint,
            "status": status,
            "event_count": len(events),
            "usecase": usecase,
        })
        sources.append({
            "label": f"SpiderFoot: {target} ({status})",
            "url": f"{base_url}/scaninfo?id={scan_id}",
        })

        logger.info(
            "spiderfoot scan id=%s target=%r status=%s events=%d",
            scan_id, target, status, len(events),
        )

    if not all_events and not scan_meta:
        return empty

    parsed = _parse_results(all_events)
    context = _format_context_block(contact_name, scan_meta, parsed)
    structured = {
        "enabled": True,
        "base_url": base_url,
        "usecase": usecase,
        "last_run_at": datetime.now(timezone.utc).isoformat(),
        "scans": scan_meta,
        **parsed,
    }

    logger.info(
        "spiderfoot name=%r scans=%d events=%d emails=%d social=%d",
        contact_name,
        len(scan_meta),
        parsed.get("event_count", 0),
        len(parsed.get("emails") or []),
        len(parsed.get("social_profiles") or []),
    )
    return context, sources, structured


def merge_spiderfoot_into_profile(
    profile: Dict[str, Any],
    spiderfoot: Dict[str, Any],
) -> Dict[str, Any]:
    """Merge SpiderFoot structured findings into contact profile_data."""
    if not spiderfoot or not spiderfoot.get("enabled"):
        return profile

    base = profile
    base["osint_spiderfoot"] = spiderfoot

    dashboard = base.get("osint_dashboard") or {}
    if not isinstance(dashboard, dict):
        dashboard = {}

    power = list(dashboard.get("power_network") or [])
    existing_labels = {str(n.get("label", "")).lower() for n in power if isinstance(n, dict)}

    for node in spiderfoot.get("network_nodes") or []:
        if not isinstance(node, dict):
            continue
        label = _clean(node.get("label"))
        if label and label.lower() not in existing_labels:
            power.append({
                "label": label,
                "rel": _clean(node.get("rel")) or "SpiderFoot",
                "sector": _clean(node.get("sector")) or "Impresa",
                "initials": "".join(w[0] for w in label.split()[:2]).upper()[:2],
            })
            existing_labels.add(label.lower())

    for company in (spiderfoot.get("companies") or [])[:6]:
        c = _clean(company)
        if c and c.lower() not in existing_labels:
            power.append({
                "label": c,
                "rel": "Entità collegata (SpiderFoot)",
                "sector": "Impresa",
                "initials": "".join(w[0] for w in c.split()[:2]).upper()[:2],
            })
            existing_labels.add(c.lower())

    if power:
        dashboard["power_network"] = power[:16]
        base["osint_dashboard"] = dashboard

    risks = list(base.get("risks_weaknesses") or [])
    for breach in (spiderfoot.get("breaches") or [])[:5]:
        b = _clean(breach)
        if b and b not in risks:
            risks.append(b)
    if risks:
        base["risks_weaknesses"] = risks

    return base
