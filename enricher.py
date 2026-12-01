"""Core logic for the 'B2B Decision-Maker & Email Enricher' Actor. Standard library only, so it is testable offline.

Principles (also in README): only data a company itself published on its own website; emails must be on the company's
own domain; NO guessed/pattern-generated emails; NO LinkedIn or login-walled scraping; robots.txt respected.
"""
from __future__ import annotations

import ipaddress
import json
import re
import urllib.parse
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser

UA = "NextSkillUpEnricher/1.0 (+mailto:nextskillup.in@gmail.com)"
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ROLE_RE = re.compile(r"(?i)\b(co-?founder|founder|owner|ceo|chief executive|managing director|director|head of [a-z ]{3,25}|vp [a-z ]{3,25}|president|principal|partner|cto|cfo|coo|cmo)\b")
PAGES = ["/", "/contact", "/contact-us", "/about", "/about-us", "/team", "/leadership"]
PUBLIC_MAIL = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com"}


def normalize_domain(u: str) -> str:
    u = (u or "").strip().lower()
    u = re.sub(r"^https?://", "", u).split("/")[0].split("?")[0].split("#")[0]
    return re.sub(r":\d+$", "", u).removeprefix("www.")


def is_safe_domain(d: str) -> bool:
    if not d or len(d) > 253:
        return False
    try:
        ipaddress.ip_address(d)
        return False
    except ValueError:
        pass
    if re.search(r"(^|\.)(localhost|local|internal|intranet|lan|home|corp|test|invalid|onion)$", d):
        return False
    return bool(re.fullmatch(r"([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", d))


def extract_emails(html: str, domain: str) -> list[str]:
    root = ".".join(domain.split(".")[-2:])
    text = re.sub(r"&#64;|&commat;|\[at\]", "@", html, flags=re.I)
    out = []
    for m in EMAIL_RE.findall(text):
        e = m.lower()
        if e.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js")) or "sentry" in e or "example." in e:
            continue
        if e.split("@")[1].endswith(root) and e not in out:
            out.append(e)
    return out


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.chunks, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.skip += 1
        if tag in ("br", "p", "div", "li", "h1", "h2", "h3", "h4", "tr", "section"):
            self.chunks.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self.skip:
            self.skip -= 1

    def handle_data(self, d):
        if not self.skip and d.strip():
            self.chunks.append(d.strip() + " ")


def people_from_jsonld(html: str) -> list[dict]:
    out = []
    for m in re.finditer(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", html, re.S | re.I):
        try:
            data = json.loads(m.group(1))
        except Exception:
            continue
        stack = [data]
        while stack:
            n = stack.pop()
            if isinstance(n, list):
                stack.extend(n); continue
            if not isinstance(n, dict):
                continue
            t = n.get("@type", [])
            t = [t] if isinstance(t, str) else t
            if "Person" in t and n.get("name") and n.get("jobTitle"):
                out.append({"name": str(n["name"]), "title": str(n["jobTitle"]), "source": "json-ld"})
            for k in ("@graph", "employee", "founder", "member", "author"):
                if k in n:
                    stack.append(n[k])
    return out


NAME_RE = r"[A-Z][a-z]+(?:[ '-][A-Z][a-z]+){1,2}"


def people_from_text(html: str) -> list[dict]:
    """'Jane Doe, CEO' / 'Jane Doe - Founder' / 'Jane Doe\\nManaging Director' on a company's own team/about page. Heuristic: label says so."""
    p = _Text(); p.feed(html)
    lines = [l.strip() for l in "".join(p.chunks).split("\n") if l.strip()]
    out = []
    for i, l in enumerate(lines):
        m = re.fullmatch(rf"({NAME_RE})\s*[,\-–|:]\s*(.{{3,60}})", l)
        if m and ROLE_RE.search(m.group(2)):
            out.append({"name": m.group(1), "title": m.group(2).strip(), "source": "page-text"})
        elif re.fullmatch(NAME_RE, l) and i + 1 < len(lines) and len(lines[i + 1]) < 60 and ROLE_RE.search(lines[i + 1]):
            out.append({"name": l, "title": lines[i + 1], "source": "page-text"})
    seen, uniq = set(), []
    for x in out:
        if x["name"] not in seen:
            seen.add(x["name"]); uniq.append(x)
    return uniq[:10]


def mx_from_doh(j: dict) -> dict:
    mx = [str(a.get("data", "")).strip() for a in (j or {}).get("Answer", []) if a.get("type") == 15]
    return {"valid": bool(j) and j.get("Status") == 0 and bool(mx), "records": mx}


def enrich(domain: str, fetch, doh) -> dict:
    """fetch(url)->html or raises; doh(domain)->dict. Both injected so tests need no network."""
    pages, texts = [], []
    robots = urllib.robotparser.RobotFileParser()
    try:
        robots.parse(fetch(f"https://{domain}/robots.txt").splitlines())
    except Exception:
        robots = None
    for path in PAGES:
        url = f"https://{domain}{path}"
        if robots is not None and not robots.can_fetch(UA, url):
            continue
        try:
            texts.append(fetch(url)); pages.append(path)
        except Exception:
            continue
        if len(pages) >= 4:
            break
    html = "\n".join(texts)
    people = people_from_jsonld(html) + [p for p in people_from_text(html) if p["name"] not in {q["name"] for q in people_from_jsonld(html)}]
    emails = extract_emails(html, domain)
    return {"domain": domain, "pages_read": pages, "emails": emails, "people": people[:10], "mx": mx_from_doh(doh(domain)),
            "confidence": "high" if emails and people else "medium" if emails or people else "low",
            "note": "Published by the company on its own site. Not guessed. Not guaranteed complete."}


def http_fetch(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(500_000).decode(r.headers.get_content_charset() or "utf-8", "replace")


def http_doh(domain: str) -> dict:
    req = urllib.request.Request(f"https://cloudflare-dns.com/dns-query?name={urllib.parse.quote(domain)}&type=MX", headers={"accept": "application/dns-json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())
