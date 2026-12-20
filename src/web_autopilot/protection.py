"""Name the bot-protection product a site uses, from cookie and request-header names. Informational only:
for logs and block reports. Values are never read."""
import re

VENDORS = [
    ("F5 BIG-IP ASM / Bot Defense", re.compile(r"^(TS[0-9a-f]{6,}|TSPD_\w+|BIGipServer\w*|f5avr\w*|f5_cspm|F5_ST)$")),
    ("F5 BIG-IP APM", re.compile(r"^(LastMRH_Session|MRHSession|F5_fullWT|F5_HT_shrinked)$")),
    ("Akamai Bot Manager", re.compile(r"^(_abck|bm_sz|bm_sv|bm_mi|ak_bmsc)$")),
    ("Imperva", re.compile(r"^(reese84|incap_ses_\w+|visid_incap_\w+|nlbi_\w+)$")),
    ("PerimeterX / HUMAN", re.compile(r"^(_px\w*|_pxhd|_pxvid)$")),
    ("DataDome", re.compile(r"^datadome$")),
    ("Kasada", re.compile(r"^(x-kpsdk-\w+|KP_UIDz\w*)$", re.I)),
    ("Cloudflare", re.compile(r"^(__cf_bm|cf_clearance|__cflb)$")),
]
SHAPE_HEADER = re.compile(r"^x-[a-z0-9]{8}-([a-z])$", re.I)     # F5 Distributed Cloud / Shape


def header_label(name):
    """'x-…-a' for a Shape-style request header name, or None."""
    return SHAPE_HEADER.sub(r"x-…-\1", name).lower() if SHAPE_HEADER.match(name) else None


def identify(cookie_names, header_labels=()):
    """{vendor: [names]}; long hex endings are shortened to '…'."""
    found = {}
    for vendor, pattern in VENDORS:
        hits = sorted({re.sub(r"[0-9a-f]{6,}$", "…", n) for n in cookie_names if pattern.match(n)})
        if hits:
            found[vendor] = hits
    if header_labels:
        found["F5 Distributed Cloud / Shape"] = sorted(set(header_labels))
    return found


def describe(found):
    return "; ".join(f"{vendor}: {', '.join(names)}" for vendor, names in found.items()) or "none recognised"
