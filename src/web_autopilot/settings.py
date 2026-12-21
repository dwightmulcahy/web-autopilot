"""App settings from environment variables (WA_*), the data folder and the secret key."""
import os
import secrets
import stat
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PREFIX = "WA_"


class SettingsError(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def _bool(name: str, raw: str) -> bool:
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name} must be true or false, not {raw!r}")


def _int(name: str, raw: str, lo: int, hi: int) -> int:
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name} must be a whole number, not {raw!r}") from None
    if not lo <= value <= hi:
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return value


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path("data")
    host: str = "127.0.0.1"
    port: int = 8080
    cookie_secure: bool = True          # cookies only over https; false only for plain-http LAN use
    session_hours: int = 12
    timezone: str = "UTC"
    log_level: str = "INFO"
    log_retention_days: int = 14
    browser_headless: bool = False      # False: a real window on a virtual display (Xvfb)
    browser_sandbox: bool = True
    browser_executable: str | None = None
    unknown: tuple[str, ...] = field(default=(), compare=False)    # WA_* names this version doesn't know

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Settings":
        """Read WA_* variables; raises SettingsError listing every problem at once."""
        env = dict(os.environ if env is None else env)
        problems: list[str] = []
        values: dict = {}

        def take(key: str, convert):
            raw = env.get(PREFIX + key)
            if raw is None or raw == "":
                return
            try:
                values[key.lower()] = convert(PREFIX + key, raw)
            except ValueError as e:
                problems.append(str(e))
        take("DATA_DIR", lambda n, r: Path(r))
        take("HOST", lambda n, r: r.strip())
        take("PORT", lambda n, r: _int(n, r, 1, 65535))
        take("COOKIE_SECURE", _bool)
        take("BROWSER_HEADLESS", _bool)
        take("BROWSER_SANDBOX", _bool)
        take("BROWSER_EXECUTABLE", lambda n, r: r.strip())
        take("SESSION_HOURS", lambda n, r: _int(n, r, 1, 24 * 30))
        take("LOG_RETENTION_DAYS", lambda n, r: _int(n, r, 1, 3650))

        def zone(n: str, r: str) -> str:
            try:
                ZoneInfo(r)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError(f"{n} must be an IANA time zone such as America/Costa_Rica, not {r!r}") from None
            return r
        take("TIMEZONE", zone)

        def level(n: str, r: str) -> str:
            if r.upper() not in ("DEBUG", "INFO", "WARNING", "ERROR"):
                raise ValueError(f"{n} must be DEBUG, INFO, WARNING or ERROR")
            return r.upper()
        take("LOG_LEVEL", level)
        if problems:
            raise SettingsError(problems)
        known = {PREFIX + f.upper() for f in cls.__dataclass_fields__ if f != "unknown"}
        unknown = tuple(sorted(k for k in env if k.startswith(PREFIX) and k not in known))
        return cls(**values, unknown=unknown)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def secret_key_path(self) -> Path:
        return self.data_dir / "secret.key"


def prepare_data_dir(path: Path) -> list[str]:
    """Create the data folder owner-only (0700) and tighten it if it's open to others. Returns warnings."""
    warnings = []
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        try:
            path.chmod(0o700)
            warnings.append(f"{path} was readable by others (mode {mode:o}); changed to 700")
        except OSError:
            warnings.append(f"{path} is readable by others (mode {mode:o}) and can't be changed")
    return warnings


def secret_key(path: Path) -> bytes:
    """The app's secret key: 32 random bytes in an owner-only file, made on first use."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            path.chmod(0o600)
        key = bytes.fromhex(path.read_text().strip())
        if len(key) != 32:
            raise ValueError(f"{path} doesn't hold a 32-byte key") from None
        return key
    key = secrets.token_bytes(32)
    with os.fdopen(fd, "w") as f:
        f.write(key.hex() + "\n")
    return key
