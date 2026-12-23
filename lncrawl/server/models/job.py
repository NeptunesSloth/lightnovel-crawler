from typing import List, Optional

from pydantic import BaseModel, Field, HttpUrl

from ...dao import LanguageCode, OutputFormat


class FetchNovelsRequest(BaseModel):
    urls: List[HttpUrl] = Field(description="List of urls to fetch")
    full: bool = Field(default=False, description="To fetch all contents")


class BulkDownloadRequest(BaseModel):
    urls: List[HttpUrl] = Field(description="Novels to download every chapter of")


class FetchVolumesRequest(BaseModel):
    volumes: List[str] = Field(description="List of volume ids to fetch")


class FetchChaptersRequest(BaseModel):
    chapters: List[str] = Field(description="List of chapter ids to fetch")


class FetchImagesRequest(BaseModel):
    images: List[str] = Field(description="List of image ids to fetch")


class MakeArtifactsRequest(BaseModel):
    novel_id: str = Field(description="The novel id")
    formats: List[OutputFormat] = Field(description="List of formats")
    language: Optional[LanguageCode] = Field(default=None, description="Target language code")


class TranslateNovelsRequest(BaseModel):
    novel_ids: List[str] = Field(description="List of novel ids to translate")
    language: LanguageCode = Field(description="Target language code")
    full: bool = Field(default=False, description="Also translate all volumes and chapters")


class TranslateVolumesRequest(BaseModel):
    volumes: List[str] = Field(description="List of volume ids to translate")
    language: LanguageCode = Field(description="Target language code")


class TranslateChaptersRequest(BaseModel):
    chapters: List[str] = Field(description="List of chapter ids to translate")
    language: LanguageCode = Field(description="Target language code")


class FetchMissingChaptersRequest(BaseModel):
    novel_id: str = Field(description="The novel id")
    rebuild_epub: bool = Field(
        default=True, description="Rebuild EPUB after repairing all chapter gaps"
    )


class FetchLatestRequest(BaseModel):
    novel_id: str = Field(description="The novel id")


class SearchSourceRequest(BaseModel):
    query: str = Field(description="Search query", min_length=2, max_length=50)
    domain: Optional[str] = Field(default=None, description="Search in a specific source only")
    domains: Optional[List[str]] = Field(
        default=None,
        description="Search only these sources (all searchable ones when empty)",
    )
    results_only: bool = Field(
        default=False,
        description="Only list what the sources return; do not add every result to the library",
    )


class DiscoverSourceRequest(BaseModel):
    url: HttpUrl = Field(description="The source website/base URL to discover novels from")
    full: bool = Field(default=False, description="To fetch all contents of every novel found")


class ExportSourceRequest(BaseModel):
    url: HttpUrl = Field(description="The source website/base URL to export every novel from")
    format: OutputFormat = Field(
        default=OutputFormat.epub,
        description="Ebook format to generate for each novel (epub embeds manga images)",
    )
    limit: Optional[int] = Field(
        default=None, ge=1, description="Only export the first N discovered novels"
    )
    retries: int = Field(
        default=3,
        ge=0,
        le=10,
        description="Extra passes to redo novels that failed or came out incomplete",
    )
    urls: Optional[List[HttpUrl]] = Field(
        default=None,
        description="Export only these specific novels (from a browse pick-list) instead of all",
    )
    polite: bool = Field(
        default=False,
        description="Pace requests to avoid a site's rate-limiting / anti-bot blocks",
    )
    dedupe: bool = Field(
        default=True,
        description="Skip novels already in the library from another source (by title)",
    )
    discovery_minutes: int = Field(
        default=10,
        ge=1,
        le=120,
        description="Stop discovering the catalogue after this many minutes",
    )
    max_chapters: int = Field(
        default=0,
        ge=0,
        description="Cap chapters downloaded per novel (0 = no cap); keeps huge series from stalling the run",
    )
    resume: bool = Field(
        default=True,
        description="Reuse novels already fully exported in a prior run instead of redoing them",
    )
    requests_per_sec: float = Field(
        default=0,
        ge=0,
        le=20,
        description="Throttle chapter/image downloads to this rate (0 = polite default when "
        "polite is on, else unlimited); lower it to get past Cloudflare-style anti-bot blocks",
    )
    auto_tune: bool = Field(
        default=True,
        description="Automatically lower the request rate when blocking is detected and raise it "
        "back when clear, so the run finds the fastest rate that isn't blocked",
    )
    until_done: bool = Field(
        default=True,
        description="Keep going until everything that can be downloaded is: wait out blocks "
        "and stalls and try again instead of stopping, so it can be left alone for days",
    )
    library_only: bool = Field(
        default=False,
        description="Only download into the library (read in the Reader); skip making "
        "e-books and the zip",
    )
    zip_only: bool = Field(
        default=False,
        description="Make the zip and keep nothing else: a novel this export adds to the "
        "library is taken out again once its e-book is made. Novels already in the "
        "library stay. Ignored with library_only",
    )
    parallel_novels: int = Field(
        default=2,
        ge=1,
        le=4,
        description="How many novels to download at the same time; they share one request "
        "rate, so this fills the gaps one novel leaves rather than asking the site for more",
    )
    update_only: bool = Field(
        default=False,
        description="Re-check novels finished in a prior run for newly released chapters and "
        "grab just those (with resume on); novels with nothing new are reused as-is",
    )
    most_popular_first: bool = Field(
        default=True,
        description="On a site that ranks its novels (NovelFire, MangaDex, Weeb Central), "
        "find them from its ranking and download them in that order, the most popular first",
    )
    only_kind: str = Field(
        default="",
        description="Only this kind of a site that sorts its series by kind "
        "(Weeb Central: Manga, Manhwa or Manhua); empty for all of them",
    )
    use_sitemap: bool = Field(
        default=True,
        description="Enumerate the catalogue from the site's sitemap as well as its search; "
        "a search only returns one page of results, so turning this off limits an export to "
        "the few dozen novels the seed searches return",
    )
    complete_only: bool = Field(
        default=False,
        description="Only put novels with every chapter downloaded in the zip; partly "
        "downloaded ones stay in the library and out of the zip",
    )
    save_dir: Optional[str] = Field(
        default=None,
        max_length=1024,
        description="Folder on the machine running the app to write the finished zip to, "
        "e.g. a drive with more room (admins only). The zip is written there and nowhere "
        "else; left empty, it is kept in the data folder and copied to the Desktop",
    )


class ListSourceRequest(BaseModel):
    url: HttpUrl = Field(description="The source website/base URL to browse novels from")


class ProxyConfigRequest(BaseModel):
    proxy_urls: str = Field(
        default="",
        description=(
            "Proxy URLs to route crawler traffic through, separated by commas or newlines "
            "(e.g. http://user:pass@host:port or socks5://host:port). Blank = direct connection."
        ),
    )
    enable_proxy: bool = Field(
        default=True,
        description="Route crawler requests through the configured proxies when set",
    )
    allow_fallback_on_proxy_miss: bool = Field(
        default=True,
        description="Fall back to a direct connection if no configured proxy is reachable",
    )


class ProxyConfig(BaseModel):
    proxy_urls: str = Field(description="Current proxy URLs (comma-separated)")
    enable_proxy: bool = Field(description="Whether proxy routing is enabled")
    allow_fallback_on_proxy_miss: bool = Field(
        description="Whether direct fallback is allowed when no proxy is reachable"
    )


class NotifyConfigRequest(BaseModel):
    desktop_toast: bool = Field(
        default=True,
        description="Show a native desktop notification when an export finishes",
    )
    webhook_url: str = Field(
        default="",
        description="Discord/Slack-style webhook to POST a summary to when an export finishes",
    )


class NotifyConfig(BaseModel):
    desktop_toast: bool = Field(description="Whether the desktop finish-notification is on")
    webhook_url: str = Field(description="Current finish-notification webhook URL")
