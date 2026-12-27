from __future__ import annotations

import ipaddress
import re
import socket
import threading
import time
import warnings
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

with warnings.catch_warnings():
    # trafilatura imports its own downloader, which warns about SOCKS support JARVIS does not use.
    warnings.filterwarnings("ignore", message="SOCKS support")
    import trafilatura

MAX_PAGE_BYTES = 1024 * 1024
MAX_PAGE_CHARS = 6000
_DNS_SLOTS = threading.BoundedSemaphore(2)


class SearchCancelledError(Exception):
    pass


def check_cancelled(cancelled: Callable[[], bool]) -> None:
    if cancelled():
        raise SearchCancelledError


def public_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return bool(
        address.is_global and not address.is_multicast and not address.is_reserved
        and not address.is_loopback and not address.is_link_local
        and not getattr(address, "ipv4_mapped", None)
        and not getattr(address, "sixtofour", None)
        and not getattr(address, "teredo", None)
    )


def public_web_url(value: str) -> str:
    if len(value) > 4096 or re.search(r"[\x00-\x20\x7f\\]", value):
        raise ValueError("invalid web URL")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("public HTTP(S) URL required")
    if parsed.port not in {None, 80 if parsed.scheme == "http" else 443}:
        raise ValueError("nonstandard web port")
    host = parsed.hostname.rstrip(".").encode("idna").decode("ascii").lower()
    if "%" in host or host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".home", ".lan")):
        raise ValueError("local destination")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if "." not in host or not re.fullmatch(r"[a-z0-9.-]+", host):
            raise ValueError("invalid public hostname") from None
    else:
        if not public_address(host):
            raise ValueError("nonpublic destination")
    authority = f"[{host}]" if ":" in host else host
    return urlunsplit((parsed.scheme, authority, parsed.path or "/", parsed.query, ""))


# Removed before extraction, because trafilatura's fallback for short pages keeps them. Hidden
# text is where a page puts instructions meant for a model.
_STYLE = "translate(@style, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ ', 'abcdefghijklmnopqrstuvwxyz')"
_DROPPED = " | ".join([
    "//script", "//style", "//noscript", "//template", "//svg", "//nav", "//footer", "//aside",
    "//*[@hidden]",
    "//*[translate(@aria-hidden, 'TRUE', 'true') = 'true']",
    f"//*[contains({_STYLE}, 'display:none') or contains({_STYLE}, 'visibility:hidden')]",
])


def readable_text(page: str | bytes) -> str:
    """Return a page's main content as Markdown, without menus, footers or hidden text."""
    tree = trafilatura.load_html(page)
    if tree is None:
        return ""
    for element in tree.xpath(_DROPPED):
        if element.getparent() is not None:
            element.drop_tree()

    def extract(favor_recall: bool) -> str | None:
        return trafilatura.extract(
            tree, output_format="markdown", include_tables=True, include_comments=False,
            favor_recall=favor_recall,
        )

    return (extract(False) or extract(True) or "").strip()


@dataclass(frozen=True, slots=True)
class PageResult:
    url: str
    status: str
    text: str = ""
    reason: str | None = None


class PublicPageReader:
    def __init__(self, timeout_s: float = 8.0) -> None:
        self.timeout_s = timeout_s

    def _resolve(self, host: str, port: int, cancelled: Callable[[], bool]) -> list[str]:
        # OS DNS calls cannot be interrupted. Bound both the caller wait and
        # outstanding resolver workers; abandoned calls retain their slot.
        if not _DNS_SLOTS.acquire(blocking=False):
            raise TimeoutError("DNS resolver busy")
        done = threading.Event()
        addresses: list[str] = []
        errors: list[Exception] = []

        def resolve() -> None:
            try:
                addresses.extend(sorted({str(item[4][0]) for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}))
            except Exception as exc:
                errors.append(exc)
            finally:
                _DNS_SLOTS.release()
                done.set()

        threading.Thread(target=resolve, name="public-page-dns", daemon=True).start()
        deadline = time.monotonic() + self.timeout_s
        while not done.wait(0.05):
            check_cancelled(cancelled)
            if time.monotonic() >= deadline:
                raise TimeoutError("DNS resolution timed out")
        if errors:
            raise errors[0]
        return addresses

    def read(self, url: str, *, cancelled: Callable[[], bool]) -> PageResult:
        current = url
        try:
            for redirect in range(4):
                check_cancelled(cancelled)
                current = public_web_url(current)
                parsed = urlsplit(current)
                host = parsed.hostname or ""
                port = 443 if parsed.scheme == "https" else 80
                addresses = self._resolve(host, port, cancelled)
                if not addresses or not all(public_address(address) for address in addresses):
                    raise ValueError("DNS resolved to a nonpublic destination")
                check_cancelled(cancelled)
                # Pin the connection to the validated IP; Host and SNI retain origin identity.
                target = httpx.URL(current).copy_with(host=addresses[0])
                with (
                    httpx.Client(trust_env=False, follow_redirects=False, timeout=self.timeout_s) as client,
                    client.stream(
                    "GET", target,
                    headers={"Host": host, "Accept": "text/html,text/plain", "Accept-Encoding": "gzip, deflate"},
                    extensions={"sni_hostname": host},
                    ) as response,
                ):
                    check_cancelled(cancelled)
                    if response.status_code in {301, 302, 303, 307, 308}:
                        if redirect == 3 or not response.headers.get("location"):
                            raise ValueError("redirect limit or missing destination")
                        destination = urljoin(current, response.headers["location"])
                        if parsed.scheme == "https" and urlsplit(destination).scheme != "https":
                            raise ValueError("insecure redirect")
                        current = destination
                        continue
                    response.raise_for_status()
                    media = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    if media not in {"text/html", "text/plain"}:
                        return PageResult(current, "unsupported", reason="HTML or plain text required")
                    body = self._read_body(response, cancelled)
                    if media == "text/html":
                        # Without a charset header, the page's own declaration decides.
                        charset = response.charset_encoding
                        text = readable_text(body.decode(charset, errors="replace") if charset else body)
                    else:
                        text = " ".join(body.decode(response.encoding or "utf-8", errors="replace").split())
                    text = text[:MAX_PAGE_CHARS]
                    return PageResult(current, "success" if text else "empty", text)
        except SearchCancelledError:
            raise
        except ValueError as exc:
            return PageResult(url, "blocked", reason=str(exc))
        except Exception as exc:
            return PageResult(url, "unavailable", reason=f"page unavailable ({type(exc).__name__})")
        return PageResult(url, "unavailable", reason="page unavailable")

    @staticmethod
    def _read_body(response: httpx.Response, cancelled: Callable[[], bool]) -> bytes:
        encoding = response.headers.get("content-encoding", "identity").lower()
        if encoding not in {"identity", "gzip", "deflate"}:
            raise ValueError("unsupported content encoding")
        if encoding == "identity":
            body = bytearray()
            for chunk in response.iter_raw(chunk_size=16384):
                check_cancelled(cancelled)
                body.extend(chunk)
                if len(body) > MAX_PAGE_BYTES:
                    raise ValueError("page exceeds size limit")
            return bytes(body)
        raw_chunks = bytearray()
        for chunk in response.iter_raw(chunk_size=16384):
            check_cancelled(cancelled)
            raw_chunks.extend(chunk)
            if len(raw_chunks) > MAX_PAGE_BYTES:
                raise ValueError("page exceeds size limit")
        raw = bytes(raw_chunks)
        wbits_candidates = (31,) if encoding == "gzip" else (15, -15)
        for index, wbits in enumerate(wbits_candidates):
            decoder = zlib.decompressobj(wbits)
            try:
                decoded = decoder.decompress(raw, MAX_PAGE_BYTES + 1)
                if len(decoded) > MAX_PAGE_BYTES or decoder.unconsumed_tail:
                    raise ValueError("decoded page exceeds size limit")
                decoded += decoder.flush()
                if len(decoded) > MAX_PAGE_BYTES:
                    raise ValueError("decoded page exceeds size limit")
                if not decoder.eof or decoder.unused_data:
                    raise ValueError("invalid compressed page")
                return decoded
            except zlib.error as exc:
                if index + 1 == len(wbits_candidates):
                    raise ValueError("invalid compressed page") from exc
        raise ValueError("invalid compressed page")
