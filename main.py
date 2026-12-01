"""Apify Actor entry point: B2B Decision-Maker & Email Enricher (Pay-Per-Event)."""
import asyncio

from apify import Actor

from enricher import enrich, http_doh, http_fetch, is_safe_domain, normalize_domain


async def main() -> None:
    async with Actor:
        inp = await Actor.get_input() or {}
        raw = inp.get("companies") or []
        max_items = int(inp.get("maxCompanies") or 100)
        seen = set()
        for item in raw[:max_items]:
            d = normalize_domain(item if isinstance(item, str) else item.get("url", ""))
            if d in seen:
                continue
            seen.add(d)
            if not is_safe_domain(d):
                await Actor.push_data({"domain": d, "error": "not a valid public domain"})
                continue
            res = await asyncio.to_thread(enrich, d, http_fetch, http_doh)
            await Actor.push_data(res)
            if res["emails"] or res["people"]:
                await Actor.charge(event_name="company-enriched")  # charged only when something was actually found


if __name__ == "__main__":
    asyncio.run(main())
