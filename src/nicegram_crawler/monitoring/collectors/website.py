"""Robots-aware public HTML collector with conditional HTTP requests."""

import asyncio
import hashlib
import ipaddress
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

from nicegram_crawler.core.config.settings import SourceConfig
from nicegram_crawler.core.exceptions import SourceError
from nicegram_crawler.monitoring.collectors.base import CollectedDocument

MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_ROBOTS_BYTES = 512 * 1024
USER_AGENT = "NicegramCrawler/0.1"


class WebsiteCollector:
    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        timeout_seconds: float = 20,
    ) -> None:
        if timeout_seconds < 1 or timeout_seconds > 120:
            raise ValueError("Website request timeout must be between 1 and 120 seconds.")
        self.client = client
        self.timeout_seconds = timeout_seconds

    async def collect(
        self, source: SourceConfig, previous: dict[str, Any] | None = None
    ) -> CollectedDocument:
        page_url = str(source.url)
        parsed = urlparse(page_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or not _public_url(page_url)
        ):
            raise SourceError("Website source must be an absolute HTTP or HTTPS URL.")
        prior_cache = (previous or {}).get("_cache", {})
        if not isinstance(prior_cache, dict):
            prior_cache = {}
        cache: dict[str, dict[str, Any]] = {}
        client = self.client
        close_client = client is None
        if client is None:
            client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout_seconds, connect=min(8.0, self.timeout_seconds)),
                follow_redirects=False,
                headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
            )
        try:
            robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
            robots_response = await self._fetch(
                client, robots_url, prior_cache, cache, MAX_ROBOTS_BYTES
            )
            if robots_response["status"] in {401, 403}:
                raise SourceError(
                    "The site does not permit crawler access to its robots.txt resource."
                )
            if robots_response["status"] >= 500:
                raise SourceError(
                    "robots.txt returned a server error; collection is stopped fail-closed."
                )
            if robots_response["status"] < 400:
                robots_parser = RobotFileParser()
                robots_parser.set_url(robots_url)
                robots_parser.parse(str(robots_response["body"]).splitlines())
                if not robots_parser.can_fetch(USER_AGENT, page_url):
                    raise SourceError("robots.txt disallows this page for NicegramCrawler.")
                delay = robots_parser.crawl_delay(USER_AGENT) or robots_parser.crawl_delay("*")
                if delay is not None:
                    try:
                        delay_seconds = float(delay)
                    except ValueError:
                        delay_seconds = 0.0
                    if delay_seconds > 0:
                        await asyncio.sleep(min(delay_seconds, 30.0))
            response = await self._fetch(
                client,
                page_url,
                prior_cache,
                cache,
                min(MAX_PAGE_BYTES, source.max_response_bytes),
            )
            if response["status"] >= 400:
                raise SourceError(f"Website returned HTTP {response['status']}.")
            mime_type = response["content_type"] or "text/html"
            if "html" not in mime_type.lower() and "xml" not in mime_type.lower():
                raise SourceError(f"Website response is not HTML or XML ({mime_type}).")
            html_text = str(response["body"])
            html_parser = _PageParser(page_url)
            html_parser.feed(html_text)
            normalized = html_parser.result()
            canonical = normalize_public_url(page_url)
            data = {
                "url": canonical,
                "status": response["status"],
                "title": normalized["title"],
                "metadata": normalized["metadata"],
                "text": normalized["text"],
                "links": normalized["links"],
                "resources": normalized["resources"],
                "robots_sha256": hashlib.sha256(str(robots_response["body"]).encode()).hexdigest()
                if robots_response["body"]
                else None,
            }
            return CollectedDocument(
                data=data,
                cache=cache,
                mime_type=mime_type,
                metadata={
                    "source_url": page_url,
                    "etag": response.get("etag"),
                    "last_modified": response.get("last_modified"),
                },
            )
        finally:
            if close_client:
                await client.aclose()

    async def _fetch(
        self,
        client: httpx.AsyncClient,
        url: str,
        prior_cache: dict[str, Any],
        cache: dict[str, dict[str, Any]],
        byte_limit: int,
    ) -> dict[str, Any]:
        prior = prior_cache.get(url)
        headers: dict[str, str] = {}
        if isinstance(prior, dict):
            if isinstance(prior.get("etag"), str):
                headers["If-None-Match"] = str(prior["etag"])
            if isinstance(prior.get("last_modified"), str):
                headers["If-Modified-Since"] = str(prior["last_modified"])
        for attempt in range(3):
            try:
                request_url = url
                for redirect in range(6):
                    async with client.stream("GET", request_url, headers=headers) as response:
                        if response.status_code in {301, 302, 303, 307, 308}:
                            location = response.headers.get("location")
                            if not location or redirect == 5:
                                raise SourceError("Website redirect limit was exceeded.")
                            request_url = urljoin(request_url, location)
                            if not _public_url(request_url):
                                raise SourceError(
                                    "Website redirected to a non-public network host."
                                )
                            continue
                        if response.status_code in {429, 500, 502, 503, 504} and attempt < 2:
                            delay = _retry_delay(response.headers.get("retry-after"), attempt)
                            await asyncio.sleep(min(delay, 3.0))
                            continue
                        return await self._read_response(response, url, prior, cache, byte_limit)
                raise SourceError("Website redirect limit was exceeded.")
            except SourceError:
                raise
            except (httpx.HTTPError, ValueError) as exc:
                if attempt == 2:
                    raise SourceError(f"Website request failed ({type(exc).__name__}).") from exc
                await asyncio.sleep(0.25 * (2**attempt))
        raise SourceError("Website request retry limit exhausted.")

    async def _read_response(
        self,
        response: httpx.Response,
        url: str,
        prior: Any,
        cache: dict[str, dict[str, Any]],
        byte_limit: int,
    ) -> dict[str, Any]:
        if response.status_code == 304 and isinstance(prior, dict):
            cached = dict(prior)
            cache[url] = cached
            return cached
        length = response.headers.get("content-length")
        if length and int(length) > byte_limit:
            raise SourceError(f"Response exceeded the {byte_limit}-byte size limit.")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > byte_limit:
                raise SourceError(f"Response exceeded the {byte_limit}-byte size limit.")
        encoding = response.encoding or "utf-8"
        try:
            text = bytes(body).decode(encoding, errors="replace")
        except LookupError:
            text = bytes(body).decode("utf-8", errors="replace")
        cached = {
            "status": response.status_code,
            "body": text,
            "content_type": response.headers.get("content-type"),
            "etag": response.headers.get("etag"),
            "last_modified": response.headers.get("last-modified"),
            "final_url": str(response.url),
        }
        cache[url] = cached
        return cached


class _PageParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.metadata: dict[str, str] = {}
        self.links: set[str] = set()
        self.resources: set[str] = set()
        self._in_title = False
        self._skip_depth = 0
        self._capture_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key.lower(): value for key, value in attrs if value is not None}
        lowered = tag.lower()
        if lowered == "title":
            self._in_title = True
        if self._skip_depth == 0:
            if lowered == "meta":
                key = values.get("name") or values.get("property")
                value = values.get("content")
                if key and value:
                    self.metadata[key.strip().lower()] = _normalize_text(value)
            if lowered == "a" and values.get("href"):
                self.links.add(urljoin(self.base_url, values["href"]))
            if lowered in {"script", "img", "source", "video", "audio"} and values.get("src"):
                self.resources.add(urljoin(self.base_url, values["src"]))
            if lowered == "link" and values.get("href"):
                relation = values.get("rel", "").lower()
                if any(
                    token in relation.split()
                    for token in ("stylesheet", "icon", "preload", "manifest")
                ):
                    self.resources.add(urljoin(self.base_url, values["href"]))
        if lowered in {"script", "style", "noscript", "svg"}:
            self._skip_depth += 1
        if lowered not in {"meta", "link", "img", "source", "br", "hr", "input"}:
            self._capture_depth += 1

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered in {"script", "style", "noscript", "svg"}:
            self._skip_depth = max(0, self._skip_depth - 1)
        if lowered == "title":
            self._in_title = False
        if lowered not in {"meta", "link", "img", "source", "br", "hr", "input"}:
            self._capture_depth = max(0, self._capture_depth - 1)

    def handle_data(self, data: str) -> None:
        cleaned = _normalize_text(data)
        if not cleaned:
            return
        if self._in_title:
            self.title_parts.append(cleaned)
        elif self._skip_depth == 0:
            self.text_parts.append(cleaned)

    def result(self) -> dict[str, Any]:
        text = _normalize_text(" ".join(self.text_parts))[:100_000]
        return {
            "title": _normalize_text(" ".join(self.title_parts))[:500],
            "metadata": dict(sorted(self.metadata.items())),
            "text": text,
            "links": sorted({normalize_public_url(value) for value in self.links}),
            "resources": sorted({normalize_public_url(value) for value in self.resources}),
        }


def normalize_public_url(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return value
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    query = parsed.query
    if parsed.hostname == "telegram.org" and path == "/dl":
        query = urlencode([(key, item) for key, item in parse_qsl(query) if key != "tme"])
    return parsed._replace(fragment="", path=path, query=query).geturl()


def _public_url(value: str) -> bool:
    parsed = urlparse(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        return False
    host = parsed.hostname.lower().rstrip(".")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(
        (".localhost", ".local", ".internal", ".lan", ".home")
    ):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _retry_delay(value: str | None, attempt: int) -> float:
    try:
        return max(0.0, float(value or ""))
    except ValueError:
        return float(0.25 * (2**attempt))
