"""What the route modules share with app.py."""
from collections.abc import Callable
from dataclasses import dataclass

from fastapi.templating import Jinja2Templates

from ..settings import Settings


@dataclass(frozen=True)
class Context:
    settings: Settings
    templates: Jinja2Templates
    get_db: Callable
    current: Callable
    same_origin: Callable
    check_csrf: Callable
    page: Callable
