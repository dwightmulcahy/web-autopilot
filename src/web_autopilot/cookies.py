"""Import a login from another browser."""
import json

_SAMESITE = {"no_restriction": "None", "none": "None", "strict": "Strict"}


def parse_cookies(raw, domain):
    """Cookies for `domain` and its subdomains, from a Playwright storage_state.json or a browser
    extension's JSON export. Use them as BrowserConfig(cookies=...)."""
    data = json.loads(raw)
    cookies = data.get("cookies") if isinstance(data, dict) else data
    if not isinstance(cookies, list):
        raise ValueError("expected a storage_state.json or a JSON array of cookies")
    found = []
    for c in cookies:
        host = str(c.get("domain", "")).lstrip(".").lower() if isinstance(c, dict) else ""
        if host != domain and not host.endswith("." + domain):
            continue
        expires = c.get("expires", c.get("expirationDate"))
        found.append({
            "name": str(c["name"]), "value": str(c.get("value", "")), "domain": c["domain"],
            "path": c.get("path") or "/", "expires": -1 if c.get("session") or expires is None else float(expires),
            "httpOnly": bool(c.get("httpOnly")), "secure": bool(c.get("secure")),
            "sameSite": _SAMESITE.get(str(c.get("sameSite", "lax")).lower(), "Lax")})
    if not found:
        raise ValueError(f"no cookies for {domain} in that file")
    return found
