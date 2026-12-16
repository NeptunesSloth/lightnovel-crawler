from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from functools import cached_property
import json
import logging
import os
from pathlib import Path
import sys
import time
from typing import Annotated, Any, Callable, Type, TypeVar, cast
import uuid

import dotenv
import typer

from .relocation import LibraryMissing, resolve

T = TypeVar("T")

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).parent.absolute()
# Where the app looks for its data: LNCRAWL_DATA_PATH, or the system's place for
# application data.
BASE_DIR = Path(
    os.getenv("LNCRAWL_DATA_PATH")
    or typer.get_app_dir(
        "LNCrawl",
        force_posix=True,
        roaming=True,
    )
).absolute()


def _data_folder() -> Path:
    """The data folder: ``BASE_DIR``, or where its library was moved to from the app."""
    try:
        return resolve(BASE_DIR)
    except LibraryMissing as error:
        # Starting from BASE_DIR instead would show an empty library and start
        # filling the old drive again. The desktop app has no console to say so.
        if os.name == "nt" and getattr(sys, "frozen", False):
            try:
                import ctypes

                ctypes.windll.user32.MessageBoxW(  # type: ignore[attr-defined]
                    None, str(error), "Lightnovel Crawler", 0x10
                )
            except Exception:
                pass
        raise SystemExit(str(error)) from error


APP_DIR = _data_folder()
DEFAULT_CONFIG_FILE = APP_DIR / "config.json"


def use_data_folder(folder: Path) -> None:
    """From now on the data folder is ``folder``: the library was moved there while the app ran.

    Everything that asks `AppConfig.app_dir` for the folder follows at once.
    `Config.follow_data_folder` brings the settings file and the paths worked
    out from the folder along.
    """
    global APP_DIR, DEFAULT_CONFIG_FILE
    APP_DIR = folder
    DEFAULT_CONFIG_FILE = folder / "config.json"


class Sensitive:
    """Use with `typing.Annotated` on config property return types.

    Properties marked this way are listed in the admin API with `sensitive=True`.
    """


# ------------------------------------------------------------------ #
#                            Utilitites                              #
# ------------------------------------------------------------------ #
def _serialize(obj: object) -> Any:
    if isinstance(obj, (str, int, float, bool, type(None))):
        return obj
    if isinstance(obj, (list, tuple, set)):
        return [_serialize(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _serialize(v) for k, v in obj.items()}
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    return str(obj)  # fallback for unknown types


def _deserialize(val: Any, typ: Type[T]) -> T:
    if val is None:
        return cast(T, None)
    if typ in (str, int, float, bool):
        return typ(val)  # type: ignore
    if typ == Decimal:
        return cast(T, Decimal(val))
    if typ == datetime:
        return cast(T, datetime.fromisoformat(val))
    if typ in (list, tuple, set):
        seq = json.loads(val) if isinstance(val, str) else val
        return cast(T, typ(seq))  # type: ignore
    if typ is dict:
        return cast(T, json.loads(val) if isinstance(val, str) else val)
    return cast(T, val)


def _traverse(obj: object) -> None:
    for name in dir(obj):
        if name.startswith("_"):
            continue
        attr = getattr(type(obj), name, None)
        if isinstance(attr, property) and attr.fset:
            value = getattr(obj, name)
            setattr(obj, name, value)
        elif isinstance(attr, cached_property):
            value = getattr(obj, name)
            if isinstance(value, _Section):
                _traverse(value)


def _merge(target: dict, source: dict) -> None:
    """Merge source into target, overriding existing values."""
    for key, value in source.items():
        if isinstance(target.get(key), dict) and isinstance(value, dict):
            _merge(target[key], value)
        else:
            target[key] = value


def _update(target: dict, source: dict) -> dict:
    """Update target with source, returning deprecated values."""
    deprecated = {}
    for key, value in source.items():
        if key in target:
            if isinstance(target[key], dict) and isinstance(value, dict):
                inner = _update(target[key], value)
                if inner:
                    deprecated[key] = inner
            elif type(value) is type(target[key]):
                target[key] = value
            else:
                deprecated[key] = value
        else:
            deprecated[key] = value
    return deprecated


# ------------------------------------------------------------------ #
#                             Root Config                            #
# ------------------------------------------------------------------ #
class Config(object):
    def __init__(self) -> None:
        dotenv.load_dotenv()
        self.config_file: Path | None = None
        self._data: dict[str, Any] = {}
        _traverse(self)
        self._defaults = self._data.copy()

    @cached_property
    def app(self):
        """Application Settings."""
        return AppConfig(self)

    @cached_property
    def db(self):
        """Database Settings."""
        return DatabaseConfig(self)

    @cached_property
    def crawler(self):
        """Crawler Settings."""
        return CrawlerConfig(self)

    @cached_property
    def server(self):
        """Server Settings."""
        return ServerConfig(self)

    @cached_property
    def mail(self):
        """Mail Settings."""
        return MailConfig(self)

    @cached_property
    def lsp(self):
        """LSP Server Settings."""
        return PythonLanguageServerConfig(self)

    @cached_property
    def translator(self):
        """Translator Settings."""
        return TranslatorConfig(self)

    @cached_property
    def calibre(self):
        """Calibre Conversion Settings."""
        return CalibreConfig(self)

    @cached_property
    def notify(self):
        """Notification Settings."""
        return NotificationConfig(self)

    # -------------------------------------------------------------- #

    def load(self, file: Path | None = None) -> None:
        """
        Loads configurations from given file, env var or default config.

        - Loads from param `file` if provided
        - Loads from `LNCRAWL_CONFIG` env var if available
        - Loads from default config file otherwise
        """
        env_file = os.getenv("LNCRAWL_CONFIG")
        if not file and env_file:
            file = Path(env_file)

        file = file or DEFAULT_CONFIG_FILE
        if file == self.config_file:
            return

        if file.is_file():
            try:
                source = json.loads(file.read_text(encoding="utf-8"))
                assert isinstance(source, dict)

                self.config_file = None
                self._data = self._defaults.copy()
                old_deprecated = source.pop("__deprecated__", {})
                new_deprecated = _update(self._data, source)
                _merge(new_deprecated, old_deprecated)

                if new_deprecated:
                    self._data["__deprecated__"] = new_deprecated
            except Exception:
                logger.error(f"Failed to load config file: {file}", exc_info=True)
                return

        self.config_file = file
        logger.info(f"Config file: {file}")

        self.save()

    def follow_data_folder(self, old: Path) -> None:
        """After `use_data_folder`: keep the settings, and the paths made from the folder, in it.

        A settings file someone chose elsewhere (``LNCRAWL_CONFIG``) stays where it is.
        """
        if self.config_file is not None and os.path.normcase(
            os.path.abspath(self.config_file.parent)
        ) == os.path.normcase(os.path.abspath(old)):
            self.config_file = DEFAULT_CONFIG_FILE
        for name in ("user_sources", "user_index_file"):
            self.crawler.__dict__.pop(name, None)
        self.db.url  # noqa: B018 -- a stored address of the old file is written as the new one
        self.save()

    def save(self) -> None:
        if not self.config_file:
            return
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        tid = time.thread_time_ns() % 1000
        tmp = self.config_file.with_suffix(f".json.tmp{tid}")
        content = json.dumps(self._data, indent=2, ensure_ascii=False)
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, self.config_file)

    # -------------------------------------------------------------- #

    def get(self, section: str, key: str, default: T | Callable[[], T] | None = None) -> Any:
        sub: dict = self._data.setdefault(section, {})
        if key not in sub:
            if callable(default):
                sub[key] = default()
            elif default is not None:
                sub[key] = default
            else:
                raise ValueError(f"{section}.{key} is not set")
        return _deserialize(sub[key], type(sub[key]))

    def set(self, section: str, key: str, value: Any) -> None:
        sub: dict = self._data.setdefault(section, {})
        if sub.get(key) is not None:
            value = _deserialize(value, type(sub[key]))
        sub[key] = _serialize(value)
        self.save()


# ------------------------------------------------------------------ #
#                            Section Base                            #
# ------------------------------------------------------------------ #
class _Section(object):
    section: str

    def __init__(self, parent: Config) -> None:
        self.root = parent
        if not self.section:
            raise ValueError(f"section is not defined for {self}")

    def _get(self, key: str, default: T | Callable[[], Any]) -> T:
        return self.root.get(self.section, key, default)

    def _set(self, key: str, value: Any) -> None:
        self.root.set(self.section, key, value)


# ------------------------------------------------------------------ #
#                             App Section                            #
# ------------------------------------------------------------------ #
class AppConfig(_Section):
    section = "app"
    name = "Lightnovel Crawler"

    @cached_property
    def version(self) -> str:
        return (ROOT_DIR / "VERSION").read_text(encoding="utf8").strip()

    @cached_property
    def build(self) -> str:
        """Build identifier (commit + time) stamped at package time, else 'dev'."""
        build_file = ROOT_DIR / "BUILD"
        if build_file.is_file():
            return build_file.read_text(encoding="utf8").strip()
        return "dev"

    @property
    def app_dir(self) -> Path:
        # read each time: the library can move to another folder while the app runs
        return APP_DIR

    @property
    def base_dir(self) -> Path:
        """Where the app starts looking; the same as `app_dir` unless the library was moved."""
        return BASE_DIR

    @property
    def openai_key(self) -> Annotated[str, Sensitive]:
        """OpenAI API Key.

        Your key for OpenAI or compatible APIs. Leave empty if you do not use those features.
        """
        return self._get("openai_api_key", "")

    @openai_key.setter
    def openai_key(self, v: str) -> None:
        self._set("openai_api_key", v)

    @property
    def github_token(self) -> Annotated[str, Sensitive]:
        """Github Token.

        Github token for creating automatic pull requests for sources.
        You can get one from here: https://github.com/settings/personal-access-tokens
        """
        return self._get("github_token", "")

    @github_token.setter
    def github_token(self, v: str) -> None:
        self._set("github_token", v)

    @property
    def keep_manga_ebooks(self) -> bool:
        """Keep E-book Copies of Manga.

        A manga's pages are in the library already; an e-book of it (a CBZ or EPUB)
        is the same pages a second time. When false, an imported manga file is not
        kept beside its pages; an e-book is made when one is asked for. Default `true`.
        """
        return self._get("keep_manga_ebooks", True)

    @property
    def pages_as_webp(self) -> bool:
        """Store New Manga Pages as WebP.

        The same picture in a quarter to a third less space. Turned on when the
        whole library's pages are converted (Tools → Space). Default `false`.
        """
        return self._get("pages_as_webp", False)

    @pages_as_webp.setter
    def pages_as_webp(self, v: bool) -> None:
        self._set("pages_as_webp", v)

    @keep_manga_ebooks.setter
    def keep_manga_ebooks(self, v: bool) -> None:
        self._set("keep_manga_ebooks", v)

    @property
    def admin_email(self) -> str:
        """Admin Email.

        Sign-in email for the built-in administrator account (for example in the web interface).
        The default is `"admin"`.
        """
        return self._get("admin_email", "admin")

    @admin_email.setter
    def admin_email(self, v: str) -> None:
        self._set("admin_email", v)

    @property
    def admin_password(self) -> Annotated[str, Sensitive]:
        """Admin Password.

        Password for the built-in administrator. Defaults to `"admin"`; choose a strong password
        on any shared or public setup.
        """
        return self._get("admin_password", "admin")

    @admin_password.setter
    def admin_password(self, v: str) -> None:
        self._set("admin_password", v)


# ------------------------------------------------------------------ #
#                         Translator Section                         #
# ------------------------------------------------------------------ #
class TranslatorConfig(_Section):
    section = "translator"

    @property
    def microsoft_translator_key(self) -> Annotated[str, Sensitive]:
        """Microsoft Translator API Key.

        Azure Cognitive Services key for the Translator resource. Free tier allows
        2,000,000 characters per month. Get one from: https://portal.azure.com
        """
        return self._get("microsoft_translator_key", "")

    @microsoft_translator_key.setter
    def microsoft_translator_key(self, v: str) -> None:
        self._set("microsoft_translator_key", v)

    @property
    def microsoft_translator_region(self) -> str:
        """Microsoft Translator Region.

        Azure region of your Translator resource, e.g. `eastus`. Required when using a
        multi-service or regional key; leave empty for global keys.
        """
        return self._get("microsoft_translator_region", "")

    @microsoft_translator_region.setter
    def microsoft_translator_region(self, v: str) -> None:
        self._set("microsoft_translator_region", v)

    @property
    def baidu_app_id(self) -> Annotated[str, Sensitive]:
        """Baidu Translate App ID.

        App ID for the Baidu Fanyi (translation) API. Particularly strong for Chinese,
        Japanese, and Korean. Register at: https://fanyi-api.baidu.com
        """
        return self._get("baidu_app_id", "")

    @baidu_app_id.setter
    def baidu_app_id(self, v: str) -> None:
        self._set("baidu_app_id", v)

    @property
    def baidu_secret_key(self) -> Annotated[str, Sensitive]:
        """Baidu Translate Secret Key.

        Secret key that pairs with your Baidu Translate App ID.
        """
        return self._get("baidu_secret_key", "")

    @baidu_secret_key.setter
    def baidu_secret_key(self, v: str) -> None:
        self._set("baidu_secret_key", v)

    @property
    def llm_model(self) -> str:
        """AI Translation Model.

        Chat model used for high-quality LLM translation (far better than the
        Google/Bing engines). Requires an OpenAI API key (App Settings → OpenAI
        Key). Used only when a key is set; otherwise the classic engines are used.
        Default is `gpt-4o-mini`. Set blank to disable LLM translation.
        """
        return self._get("llm_model", "gpt-4o-mini")

    @llm_model.setter
    def llm_model(self, v: str) -> None:
        self._set("llm_model", v)

    @property
    def llm_base_url(self) -> str:
        """AI Translation API Base URL.

        Base URL for an OpenAI-compatible endpoint (leave blank for OpenAI). Set
        this to use a local or alternative provider (e.g. an Ollama/LM Studio
        server) with the same OpenAI key field.
        """
        return self._get("llm_base_url", "")

    @llm_base_url.setter
    def llm_base_url(self, v: str) -> None:
        self._set("llm_base_url", v)


# ------------------------------------------------------------------ #
#                          Calibre Section                           #
# ------------------------------------------------------------------ #
class CalibreConfig(_Section):
    section = "calibre"

    @property
    def command(self) -> str:
        """Ebook Convert Command.

        Name (or full path) of Calibre's `ebook-convert` executable used for local
        conversion of EPUB into other formats. Default is `ebook-convert`.
        """
        return self._get("command", "ebook-convert")

    @command.setter
    def command(self, v: str) -> None:
        self._set("command", v)

    @property
    def api_enabled(self) -> bool:
        """Enable Calibre API Service.

        When true, conversions are first attempted through a remote `ebook-convert-api`
        service (see `api_url`) instead of requiring Calibre to be installed locally.
        Off by default.
        """
        return self._get("api_enabled", False)

    @api_enabled.setter
    def api_enabled(self, v: bool) -> None:
        self._set("api_enabled", v)

    @property
    def api_url(self) -> str:
        """Calibre API URL.

        Base URL of the `ebook-convert-api` service (no trailing slash). When running the
        full docker compose stack use `http://calibre-api:8000`; for a host-mapped service
        the default is `http://localhost:8182`.
        """
        return self._get("api_url", "http://localhost:8182").rstrip("/")

    @api_url.setter
    def api_url(self, v: str) -> None:
        self._set("api_url", v)

    @property
    def api_fallback_to_local(self) -> bool:
        """Fallback to Local on API Failure.

        When the API service is enabled but a conversion through it fails, fall back to
        running the local `ebook-convert` command. Disable to fail the conversion outright
        instead of retrying locally. Enabled by default.
        """
        return self._get("api_fallback_to_local", True)

    @api_fallback_to_local.setter
    def api_fallback_to_local(self, v: bool) -> None:
        self._set("api_fallback_to_local", v)


# ------------------------------------------------------------------ #
#                          Database Section                          #
# ------------------------------------------------------------------ #
def _left_behind(url: str) -> str | None:
    """This data folder's database, when ``url`` names the one a moved folder left behind.

    The default database address is written into config.json with the data
    folder's full path. With the folder moved to another drive and
    LNCRAWL_DATA_PATH pointed there, the app kept opening the old path, which
    no longer existed, and would not start. A database by the default name in
    another folder, while this folder has its own, is that case; any other
    address was chosen by someone and is kept.
    """
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        return None
    named = Path(url[len(prefix) :])
    own = APP_DIR / "sqlite.db"
    if named.name != own.name or not own.is_file():
        return None
    if os.path.normcase(os.path.abspath(named.parent)) == os.path.normcase(str(APP_DIR)):
        return None
    return f"{prefix}{own.resolve().as_posix()}"


class DatabaseConfig(_Section):
    section = "database"

    def __url(self) -> str:
        env_url = os.getenv("DATABASE_URL")
        sqlite_url = f"sqlite:///{(APP_DIR / 'sqlite.db').resolve().as_posix()}"
        return env_url or sqlite_url

    @property
    def url(self) -> Annotated[str, Sensitive]:
        """Database URL.

        Where the app stores its data. If you omit this, it looks for a standard database
        environment variable first, then uses a small file-based database in your app data folder.

        Examples:
        - `sqlite:////full/path/to/sqlite.db`
        - `postgresql+psycopg://pguser:pgpass@postgres:5432/lncrawl`
        - `mysql+pymysql://user:password@mysql:3306/lncrawl`
        """
        url: str = self._get("url", self.__url)
        own = _left_behind(url)
        if own:
            self._set("url", own)  # written down, so config.json says where it is now
            return own
        return url

    @url.setter
    def url(self, v: str) -> None:
        self._set("url", v)

    @property
    def pool_size(self) -> int:
        """Connection Pool Size.

        How many database connections the app keeps ready at once. Higher can help under load.
        Default is `10`.
        """
        return self._get("pool_size", 10)

    @pool_size.setter
    def pool_size(self, v: int) -> None:
        self._set("pool_size", v)

    @property
    def pool_timeout(self) -> int:
        """Pool Connection Timeout.

        How many seconds to wait for a free database connection before giving up.
        Default is `30`.
        """
        return self._get("pool_timeout", 30)

    @pool_timeout.setter
    def pool_timeout(self, v: int) -> None:
        self._set("pool_timeout", v)

    @property
    def pool_recycle(self) -> int:
        """Pool Recycle Interval.

        After this many seconds, an old connection is replaced with a fresh one so dropped or idle
        links do not cause errors. Default is one hour (`3600`).
        """
        return self._get("pool_recycle", 3600)

    @pool_recycle.setter
    def pool_recycle(self, v: int) -> None:
        self._set("pool_recycle", v)

    @property
    def connect_timeout(self) -> int:
        """Database Connect Timeout.

        How long to wait when first connecting to the database, in seconds. Default is `10`.
        """
        return self._get("connect_timeout", 10)

    @connect_timeout.setter
    def connect_timeout(self, v: int) -> None:
        self._set("connect_timeout", v)


# ------------------------------------------------------------------ #
#                           Crawler Section                          #
# ------------------------------------------------------------------ #
class CrawlerConfig(_Section):
    section = "crawler"

    @cached_property
    def local_sources(self) -> Path:
        for dir in [ROOT_DIR, ROOT_DIR.parent]:
            folder = dir / "sources"
            if folder.is_dir():
                return folder
        raise ValueError("No local sources")

    @cached_property
    def local_index_file(self) -> Path:
        return self.local_sources / "_index.json"

    @cached_property
    def user_sources(self) -> Path:
        return APP_DIR / "sources"

    @cached_property
    def user_index_file(self) -> Path:
        return self.user_sources / "_index.json"

    @property
    def can_use_browser(self) -> bool:
        """Browser Crawling.

        Allow crawlers to drive a real browser for sites that need JavaScript. Turn off if you want
        to avoid browser automation entirely. On by default.
        """
        return self._get("can_use_browser", True)

    @can_use_browser.setter
    def can_use_browser(self, v: bool) -> None:
        self._set("can_use_browser", v)

    @property
    def use_headless_mode(self) -> bool:
        """Browser Headless Mode.

        Run the browser in headless mode (no visible window) when doing browser-based crawling.
        Off by default — a visible window is less likely to be detected as a bot and can handle
        interactive challenges. Enable this on servers or in any environment where a display is
        not available.
        """
        return self._get("use_headless_mode", False)

    @use_headless_mode.setter
    def use_headless_mode(self, v: bool) -> None:
        self._set("use_headless_mode", v)

    @property
    def selenium_grid(self) -> str:
        """Selenium Grid URL.

        Address of your Selenium Grid or remote browser hub, if you run browsers on another machine.
        You can set this here or leave it blank and define it in the environment instead.
        """
        return self._get("selenium_grid", os.getenv("SELENIUM_GRID", ""))

    @selenium_grid.setter
    def selenium_grid(self, url: str) -> None:
        self._set("selenium_grid", url)

    @property
    def index_file_download_url(self) -> str:
        """Sources Index Download URL.

        Where the app downloads the official list of site sources from. This is built in and does
        not appear in your settings file.
        """
        return "https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/sources/_index.zip"

    @property
    def ignore_images(self) -> bool:
        """Ignore Images When Crawling.

        Skip pictures and other images while downloading chapters to save space and time. Off by
        default.
        """
        return self._get("ignore_images", False)

    @ignore_images.setter
    def ignore_images(self, v: bool) -> None:
        self._set("ignore_images", v)

    @property
    def runner_concurrency(self) -> int:
        """Runner Concurrency.

        How many crawl jobs may run at the same time. Default is `5`.
        """
        return self._get("runner_concurrency", 5)

    @runner_concurrency.setter
    def runner_concurrency(self, v: int) -> None:
        self._set("runner_concurrency", v)

    @property
    def download_concurrency(self) -> int:
        """Download Concurrency.

        How many chapters (or images, or chapter translations) one download fetches at the same
        time. Raise it for a site that answers slowly but tolerates more requests at once; the
        per-site request rate still applies. Default is `4`.
        """
        return max(1, int(self._get("download_concurrency", 4)))

    @download_concurrency.setter
    def download_concurrency(self, v: int) -> None:
        self._set("download_concurrency", max(1, int(v)))

    @property
    def worker_processes(self) -> int:
        """Download Worker Processes.

        Separate processes that download chapters, so downloads from different sites use different
        CPU cores and the web interface stays responsive. Each one uses about 175 MB of memory while
        it runs and stops after five idle minutes. `0` downloads in the main process only; `-1`
        (the default) picks one fewer than the number of CPU cores, at most three.
        """
        return int(self._get("worker_processes", -1))

    @worker_processes.setter
    def worker_processes(self, v: int) -> None:
        self._set("worker_processes", int(v))

    @property
    def runner_cooldown(self) -> int:
        """Runner Cooldown.

        Short pause in seconds between scheduler checks so the system is not constantly busy.
        Default is `1`.
        """
        return self._get("runner_cooldown", 1)

    @runner_cooldown.setter
    def runner_cooldown(self, v: int) -> None:
        self._set("runner_cooldown", v)

    @property
    def disk_size_limit(self) -> int:
        """Disk Size Limit.

        Cap on how much disk space downloaded novels may use, measured in bytes. Zero means no limit.
        Default is `0`.
        """
        mb = self._get("disk_size_limit_mb", 0)
        return mb * 1024 * 1024

    @disk_size_limit.setter
    def disk_size_limit(self, bytes_val: int) -> None:
        mb = None if bytes_val is None else bytes_val // (1024 * 1024)
        self._set("disk_size_limit_mb", mb)

    @property
    def scrubber_cooldown(self) -> int:
        """Scrubber Cooldown.

        Minimum time in seconds between background cleanup passes. Default is half an hour
        (`1800` seconds).
        """
        return self._get("cleaner_cooldown", 30 * 60)

    @scrubber_cooldown.setter
    def scrubber_cooldown(self, v: int) -> None:
        self._set("cleaner_cooldown", v)

    @property
    def runner_reset_interval(self) -> int:
        """Runner Reset Interval.

        Legacy setting, retained for configuration compatibility. Active jobs are no longer
        periodically cancelled: doing so left exports marked running without a worker.
        Recovery happens at startup; explicit Stop cancels a job.
        """
        return self._get("runner_reset_interval", 4 * 3600)

    @runner_reset_interval.setter
    def runner_reset_interval(self, v: int) -> None:
        self._set("runner_reset_interval", v)

    @property
    def proxy_urls(self) -> str:
        """Proxy URLs to route crawler requests through.

        Comma-separated list of proxy URLs. Can also be set via the PROXY_URLS
        environment variable. Each entry is one of:

        - A plain proxy URL (e.g. http://host:port or socks5://host:port/).
        - A Tor entry in the form tor;<host>;<port>;<control_port>;<control_password>
          which is expanded to a SOCKS5 Tor proxy with control-port support.

        Blank entries are ignored.
        """
        return self._get("proxy_urls", os.getenv("PROXY_URLS") or "")

    @proxy_urls.setter
    def proxy_urls(self, v: str) -> None:
        self._set("proxy_urls", v)

    @property
    def enable_proxy(self) -> bool:
        """Enable Proxy.

        When enabled, crawler requests are routed through the URLs listed in
        `proxy_urls`. Disable to pass all traffic through a direct connection,
        even if proxy URLs are configured. Enabled by default.
        """
        return self._get("enable_proxy", True)

    @enable_proxy.setter
    def enable_proxy(self, v: bool) -> None:
        self._set("enable_proxy", v)

    @property
    def allow_fallback_on_proxy_miss(self) -> bool:
        """Fallback to Direct on Proxy Miss.

        When proxy URLs are configured but none can be reached, allow the scraper
        to fall back to a direct (localhost) connection instead of failing outright.
        Enabled by default - disable if you want to hide your IP behind proxy.
        """
        return self._get("allow_fallback_on_proxy_miss", True)

    @allow_fallback_on_proxy_miss.setter
    def allow_fallback_on_proxy_miss(self, v: bool) -> None:
        self._set("allow_fallback_on_proxy_miss", v)

    @property
    def requests_per_sec(self) -> float:
        """Request Rate Limit.

        How fast to send requests to any one site, in requests per second. The
        scraper spaces requests per host, so this is what actually sets download
        speed — more download workers cannot send sooner, they only wait.

        `0` (the default) means no deliberate spacing: as fast as the site
        answers. A site that starts throttling is still backed away from
        automatically, and a source export can set its own rate for the run.
        Lower it (1, or 0.25 for somewhere strict) if a site blocks you.
        """
        return max(0.0, float(self._get("requests_per_sec", 0.0)))

    @requests_per_sec.setter
    def requests_per_sec(self, v: float) -> None:
        self._set("requests_per_sec", max(0.0, float(v)))


# ------------------------------------------------------------------ #
#                           Server Section                           #
# ------------------------------------------------------------------ #
class ServerConfig(_Section):
    section = "server"

    @property
    def base_url(self) -> str:
        """Server Base URL.

        The address users and other services should use to reach the app (no trailing slash).
        Important for correct links and sign-in redirects. Local default is
        `http://localhost:8181`.
        """
        return self._get("base_url", "http://localhost:8181").strip("/")

    @base_url.setter
    def base_url(self, v: str) -> None:
        self._set("base_url", v)

    @property
    def other_devices(self) -> bool:
        """Let Other Devices In.

        When true, the desktop app can be opened from phones and other computers on the same
        network. Off by default: only this computer can reach the library. Takes effect the
        next time the app starts. Default `false`.
        """
        return self._get("other_devices", False)

    @other_devices.setter
    def other_devices(self, v: bool) -> None:
        self._set("other_devices", v)

    @property
    def token_secret(self) -> Annotated[str, Sensitive]:
        """JWT Token Secret.

        Private value used to sign login sessions. If you do not set one, the app generates and
        remembers a random value for you; set it yourself if several servers must agree on the
        same secret.
        """
        return self._get("token_secret", lambda: str(uuid.uuid4()))

    @token_secret.setter
    def token_secret(self, v: str) -> None:
        self._set("token_secret", v)

    @property
    def token_algo(self) -> str:
        """JWT Signing Algorithm.

        Cryptographic method used to sign session tokens. The usual default `HS256` is fine for
        most deployments.
        """
        return self._get("token_algorithm", "HS256")

    @token_algo.setter
    def token_algo(self, v: str) -> None:
        self._set("token_algorithm", v)

    @property
    def token_expiry(self) -> int:
        """JWT Token Expiry.

        How long a sign-in stays valid, in minutes. Default is one week (`10080` minutes).
        """
        return self._get("token_expiry_minutes", lambda: 7 * 24 * 60)

    @token_expiry.setter
    def token_expiry(self, v: int) -> None:
        self._set("token_expiry_minutes", v)

    @property
    def enable_browse_route(self) -> bool:
        """Enable Browse.

        This is just a proof-of-concept implementation. Not safe to use.
        """
        return self._get("enable_browse_route", False)

    @enable_browse_route.setter
    def enable_browse_route(self, v: bool) -> None:
        self._set("enable_browse_route", v)


# ------------------------------------------------------------------ #
#                            Mail Section                            #
# ------------------------------------------------------------------ #
class MailConfig(_Section):
    section = "mail"

    @property
    def smtp_enabled(self) -> bool:
        """Enable SMTP Sending.

        Set to true to allow the server to send outbound emails (OTP, password reset,
        invitations, job notifications). When false all outbound mail is silently skipped —
        useful for local development or when only the IMAP inbox listener is needed.
        """
        return self._get("smtp_enabled", False)

    @smtp_enabled.setter
    def smtp_enabled(self, v: bool) -> None:
        self._set("smtp_enabled", v)

    @property
    def smtp_server(self) -> str:
        """SMTP Server.

        Host name or IP of the machine that sends your email. `localhost` is common when testing
        with a local mail catcher.
        """
        return self._get("smtp_server", "localhost")

    @smtp_server.setter
    def smtp_server(self, v: str) -> None:
        self._set("smtp_server", v)

    @property
    def smtp_port(self) -> int:
        """SMTP Port.

        Network port for mail submission. `1025` matches many simple local test setups; production
        often uses `587` or `465`.
        """
        return self._get("smtp_port", 1025)

    @smtp_port.setter
    def smtp_port(self, v: int) -> None:
        self._set("smtp_port", v)

    @property
    def smtp_username(self) -> str:
        """SMTP Username.

        Login name for your mail provider, if it requires authentication. Leave empty when the
        server does not ask for a user.
        """
        return self._get("smtp_username", "")

    @smtp_username.setter
    def smtp_username(self, v: str) -> None:
        self._set("smtp_username", v)

    @property
    def smtp_password(self) -> Annotated[str, Sensitive]:
        """SMTP Password.

        Password that goes with the mail login, when your provider needs one. Leave empty if not
        required.
        """
        return self._get("smtp_password", "")

    @smtp_password.setter
    def smtp_password(self, v: str) -> None:
        self._set("smtp_password", v)

    @property
    def smtp_sender(self) -> str:
        """SMTP Sender Address.

        The From address recipients see, for example `no-reply@example.com`. Some providers
        require this to match an allowed sender.
        """
        return self._get("smtp_sender", "")

    @smtp_sender.setter
    def smtp_sender(self, v: str) -> None:
        self._set("smtp_sender", v)

    @property
    def smtp_starttls(self) -> bool:
        """SMTP Use TLS.

        Set to true to upgrade a plain connection to TLS via the STARTTLS command after
        the initial server greeting.
        """
        return self._get("smtp_starttls", True)

    @smtp_starttls.setter
    def smtp_starttls(self, v: bool) -> None:
        self._set("smtp_starttls", v)

    @property
    def imap_enabled(self) -> bool:
        """Enable IMAP Inbox Listener.

        When true the server listens for incoming emails via IMAP IDLE and automatically
        sends an invitation to any sender who is not yet a registered user. Requires
        `imap_username` and `imap_password` to be set.

        If both `smtp_enabled` and `imap_enabled` are true, SMTP handles outbound mail
        and IMAP handles inbound mail — the recommended full-service setup.
        """
        return self._get("imap_enabled", False)

    @imap_enabled.setter
    def imap_enabled(self, v: bool) -> None:
        self._set("imap_enabled", v)

    @property
    def imap_server(self) -> str:
        """IMAP Server.

        Host name or IP of the IMAP server. `localhost` is the default for a local
        ProtonMail Bridge or similar proxy.
        """
        return self._get("imap_server", "localhost")

    @imap_server.setter
    def imap_server(self, v: str) -> None:
        self._set("imap_server", v)

    @property
    def imap_port(self) -> int:
        """IMAP Port.

        Network port for the IMAP server. `1143` is the default port used by the local
        ProtonMail Bridge.
        """
        return self._get("imap_port", 1143)

    @imap_port.setter
    def imap_port(self, v: int) -> None:
        self._set("imap_port", v)

    @property
    def imap_username(self) -> str:
        """IMAP Username.

        Login name for the IMAP server. When using ProtonMail Bridge this is usually
        the same credential used for SMTP.
        """
        return self._get("imap_username", "")

    @imap_username.setter
    def imap_username(self, v: str) -> None:
        self._set("imap_username", v)

    @property
    def imap_password(self) -> Annotated[str, Sensitive]:
        """IMAP Password.

        Password for the IMAP login. Treated as sensitive and redacted in the admin API.
        """
        return self._get("imap_password", "")

    @imap_password.setter
    def imap_password(self, v: str) -> None:
        self._set("imap_password", v)

    @property
    def imap_folder(self) -> str:
        """IMAP Folder.

        Mailbox folder to monitor for new messages.
        """
        return self._get("imap_folder", "INBOX")

    @imap_folder.setter
    def imap_folder(self, v: str) -> None:
        self._set("imap_folder", v)

    @property
    def imap_starttls(self) -> bool:
        """IMAP Use TLS.

        Set to true to upgrade a plain connection to TLS via the STARTTLS command after
        the initial server greeting.
        """
        return self._get("imap_starttls", True)

    @imap_starttls.setter
    def imap_starttls(self, v: bool) -> None:
        self._set("imap_starttls", v)


# ------------------------------------------------------------------ #
#                   PythonLanguageServer Section                             #
# ------------------------------------------------------------------ #


class PythonLanguageServerConfig(_Section):
    section = "lsp"

    @property
    def enabled(self) -> bool:
        """LSP Server Enabled.

        Start a python-lsp-server process alongside the web server so editors
        can connect for code intelligence on crawler sources. Requires the
        `lsp` optional dependency to be installed. Off by default.
        """
        return self._get("enabled", False)

    @enabled.setter
    def enabled(self, v: bool) -> None:
        self._set("enabled", v)

    @property
    def host(self) -> str:
        """LSP Server Host.

        Address the language server binds to. Use `127.0.0.1` (default) to
        allow only local connections, or `0.0.0.0` to accept remote clients.
        Only applies to `tcp` mode; WebSocket mode always binds all interfaces.
        """
        return self._get("host", "127.0.0.1")

    @host.setter
    def host(self, v: str) -> None:
        self._set("host", v)

    @property
    def port(self) -> int:
        """LSP Server Port.

        Network port for the language server. Setting it to 0 will choose
        a random free port. Default is `0`.
        """
        return self._get("port", 0)

    @port.setter
    def port(self, v: int) -> None:
        self._set("port", v)

    @property
    def max_sessions(self) -> int:
        """LSP Max Simultaneous Sessions.

        Maximum number of pylsp processes that may run at the same time.
        Each WebSocket connection spawns one process, so this is effectively
        the concurrent-user cap for the language server. Default is `3`.
        """
        return self._get("max_sessions", 3)

    @max_sessions.setter
    def max_sessions(self, v: int) -> None:
        self._set("max_sessions", v)

    @property
    def idle_timeout(self) -> int:
        """LSP Idle Timeout (seconds).

        Seconds of inactivity after which an LSP session is automatically
        closed. Activity is defined as any message in either direction.
        Default is `1800` (30 minutes).
        """
        return self._get("idle_timeout", 1800)

    @idle_timeout.setter
    def idle_timeout(self, v: int) -> None:
        self._set("idle_timeout", v)


# ------------------------------------------------------------------ #
#                        Notification Section                        #
# ------------------------------------------------------------------ #
class NotificationConfig(_Section):
    section = "notify"

    @property
    def desktop_toast(self) -> bool:
        """Desktop Notification on Finish.

        Show a native desktop notification when a long-running source export
        finishes (the local/desktop app). Best-effort and only fires on the
        machine running the app. Enabled by default.
        """
        return self._get("desktop_toast", True)

    @desktop_toast.setter
    def desktop_toast(self, v: bool) -> None:
        self._set("desktop_toast", v)

    @property
    def webhook_url(self) -> Annotated[str, Sensitive]:
        """Finish Notification Webhook URL.

        When set, a summary is POSTed here when a source export finishes, so
        you can get a ping on your phone while a big run completes unattended.
        Works with Discord and Slack incoming webhooks. Leave blank to disable.
        """
        return self._get("webhook_url", "")

    @webhook_url.setter
    def webhook_url(self, v: str) -> None:
        self._set("webhook_url", v)
