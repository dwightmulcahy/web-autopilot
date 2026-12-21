"""Web Autopilot. `web_autopilot.core` is the browser framework; the app is built on it (docs/EXTRACTION.md)."""
from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("web-autopilot")
except PackageNotFoundError:     # running from a source checkout
    __version__ = "dev"
