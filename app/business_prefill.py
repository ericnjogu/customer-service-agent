"""Build optional Meta business data from the current organization's saved profile."""

import ipaddress
from urllib.parse import urlsplit

from pydantic import HttpUrl, TypeAdapter, ValidationError

SOCIAL_KINDS = {
    "facebook",
    "instagram",
    "linkedin",
    "tiktok",
    "x",
    "twitter",
    "youtube",
    "whatsapp",
    "google_maps",
    "other",
}


def public_website(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if "://" not in value:
        value = "https://" + value
    try:
        url = TypeAdapter(HttpUrl).validate_python(value)
        host = url.host or ""
        if url.username or url.password or "." not in host:
            return None
        try:
            ipaddress.ip_address(host.strip("[]"))
        except ValueError:
            pass
        else:
            return None
        if any(not part or part.startswith("-") or part.endswith("-") for part in host.split(".")):
            return None
        if urlsplit(value).fragment:
            value = value.split("#", 1)[0]
        return str(TypeAdapter(HttpUrl).validate_python(value))
    except (ValidationError, ValueError):
        return None


def business_setup(session, *, fallback_url: str | None = None) -> dict:
    profile = session.business_profile
    if profile is None:
        return {}
    business = {}
    if profile.business_name.strip():
        business["name"] = profile.business_name.strip()[:75]
    if profile.business_email.strip():
        business["email"] = profile.business_email.strip()
    website = public_website(
        str(profile.website_url) if profile.website_url else session.website_url
    )
    if not website:
        website = next(
            (
                url
                for contact in session.contact_info
                if contact.kind.lower() in SOCIAL_KINDS
                if (url := public_website(contact.url))
            ),
            None,
        )
    website = website or public_website(fallback_url)
    if website:
        business["website"] = website
    # Location is free text today; never invent a country or use the admin's identity.
    return {"business": business} if business else {}
