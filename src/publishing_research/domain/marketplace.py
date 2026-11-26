"""Recognise marketplace web addresses.

This is a safety net, not a complete list. The main protection is that nothing is
sent to an LLM unless its permission was explicitly recorded.
"""

import re

_MARKETPLACE_DOMAINS = (
    "a.co",
    "amzn.com",
    "amzn.to",
    "barnesandnoble.com",
    "creativefabrica.com",
    "creativemarket.com",
    "etsy.com",
    "etsy.me",
    "redbubble.com",
    "teacherspayteachers.com",
    "walmart.com",
)
# Marketplaces that operate under many country domains, e.g. amazon.de or ebay.co.uk.
_COUNTRY_DOMAINS = re.compile(r"(^|\.)(amazon|ebay)\.(com|[a-z]{2}|(com|co)\.[a-z]{2})$")
_DOMAIN_IN_TEXT = re.compile(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", re.IGNORECASE)


def is_marketplace_host(host: str) -> bool:
    host = host.strip().lower().rstrip(".")
    if _COUNTRY_DOMAINS.search(host):
        return True
    return any(host == domain or host.endswith(f".{domain}") for domain in _MARKETPLACE_DOMAINS)


def mentions_marketplace(text: str) -> bool:
    """True if free text contains a marketplace link or domain name."""
    return any(is_marketplace_host(match) for match in _DOMAIN_IN_TEXT.findall(text))
