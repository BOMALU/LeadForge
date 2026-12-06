"""Check website availability: SSRF-safe DNS, SSL, HTTP status, redirects, and response time."""

import ipaddress
import socket
import ssl
import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import dns.resolver
import httpx

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

BLOCKED_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost"})


def _is_forbidden_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_public_http_url(url: str, resolve_dns: bool = True) -> tuple[bool, str | None]:
    """Validate URL is public http(s) and does not target private/loopback/link-local IPs."""
    parsed = urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"}:
        return False, f"SSRF blocked: unsupported scheme '{parsed.scheme}'"
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "SSRF blocked: missing hostname"
    if host in BLOCKED_HOSTNAMES or host.endswith((".local", ".internal", ".localhost")):
        return False, f"SSRF blocked: forbidden hostname '{host}'"

    # Check literal IP
    try:
        ipaddress.ip_address(host)
        if _is_forbidden_ip(host):
            return False, f"SSRF blocked: forbidden IP '{host}'"
        return True, None
    except ValueError:
        pass

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, None)
            for info in infos:
                addr = str(info[4][0])
                if _is_forbidden_ip(addr):
                    return False, f"SSRF blocked: host '{host}' resolved to forbidden IP '{addr}'"
        except Exception as exc:
            logger.debug("DNS resolution check failed during SSRF validation", extra={"extra_fields": {"host": host, "error": str(exc)}})

    return True, None


@dataclass
class AvailabilityResult:
    url: str
    final_url: str
    dns_resolved: bool
    http_status: int | None
    redirect_count: int
    ssl_valid: bool | None
    response_time_ms: float | None
    html: str
    error: str | None = None


def check_dns(domain: str) -> bool:
    """Verify domain resolves via A or AAAA DNS record."""
    try:
        dns.resolver.resolve(domain, "A", lifetime=3.0)
        return True
    except Exception as exc:
        logger.debug("dnspython A lookup failed", extra={"extra_fields": {"domain": domain, "error": str(exc)}})
        try:
            socket.gethostbyname(domain)
            return True
        except Exception:
            return False


def check_ssl_cert(domain: str, port: int = 443) -> bool:
    """Check whether TLS certificate is valid and non-expired."""
    ctx = ssl.create_default_context()
    try:
        with (
            socket.create_connection((domain, port), timeout=5.0) as sock,
            ctx.wrap_socket(sock, server_hostname=domain),
        ):
            return True
    except Exception as exc:
        logger.debug("SSL check failed", extra={"extra_fields": {"domain": domain, "error": str(exc)}})
        return False


async def check_availability(
    url: str,
    domain: str | None = None,
    client: httpx.AsyncClient | None = None,
    skip_network_dns_ssl: bool = False,
    max_redirects: int = 5,
    max_html_bytes: int = 512 * 1024,
) -> AvailabilityResult:
    """Run SSRF-safe DNS, SSL, and HTTP availability checks with bounded response size."""
    settings = get_settings()
    ok, ssrf_err = validate_public_http_url(url, resolve_dns=not skip_network_dns_ssl)
    if not ok:
        return AvailabilityResult(
            url=url,
            final_url=url,
            dns_resolved=False,
            http_status=None,
            redirect_count=0,
            ssl_valid=None,
            response_time_ms=0.0,
            html="",
            error=ssrf_err,
        )

    dns_ok = True if skip_network_dns_ssl else (check_dns(domain) if domain else True)
    ssl_ok: bool | None = None
    if url.startswith("https://"):
        ssl_ok = True if skip_network_dns_ssl else (check_ssl_cert(domain) if domain else None)

    owns_client = client is None
    http = client or httpx.AsyncClient(
        timeout=15.0,
        follow_redirects=False,
        headers={"User-Agent": settings.user_agent},
    )
    start = time.perf_counter()
    current_url = url
    redirects = 0

    try:
        for _ in range(max_redirects + 1):
            async with http.stream("GET", current_url, follow_redirects=False) as resp:
                if resp.status_code in {301, 302, 303, 307, 308} and "location" in resp.headers:
                    next_url = urljoin(current_url, resp.headers["location"])
                    ok_redir, redir_err = validate_public_http_url(next_url, resolve_dns=not skip_network_dns_ssl)
                    if not ok_redir:
                        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
                        return AvailabilityResult(
                            url=url,
                            final_url=next_url,
                            dns_resolved=dns_ok,
                            http_status=None,
                            redirect_count=redirects,
                            ssl_valid=ssl_ok,
                            response_time_ms=elapsed_ms,
                            html="",
                            error=redir_err,
                        )
                    current_url = next_url
                    redirects += 1
                    continue

                ct = resp.headers.get("content-type", "text/html")
                html = ""
                if "text/html" in ct:
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in resp.aiter_bytes(chunk_size=8192):
                        remaining = max_html_bytes - total
                        if remaining <= 0:
                            break
                        chunks.append(chunk[:remaining])
                        total += len(chunks[-1])
                        if total >= max_html_bytes:
                            break
                    html = b"".join(chunks).decode(resp.encoding or "utf-8", errors="replace")

                elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
                return AvailabilityResult(
                    url=url,
                    final_url=current_url,
                    dns_resolved=dns_ok,
                    http_status=resp.status_code,
                    redirect_count=redirects,
                    ssl_valid=ssl_ok if current_url.startswith("https://") else False,
                    response_time_ms=elapsed_ms,
                    html=html,
                )

        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return AvailabilityResult(
            url=url,
            final_url=current_url,
            dns_resolved=dns_ok,
            http_status=None,
            redirect_count=redirects,
            ssl_valid=ssl_ok,
            response_time_ms=elapsed_ms,
            html="",
            error="Too many redirects",
        )
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return AvailabilityResult(
            url=url,
            final_url=current_url,
            dns_resolved=dns_ok,
            http_status=None,
            redirect_count=redirects,
            ssl_valid=ssl_ok,
            response_time_ms=elapsed_ms,
            html="",
            error=str(exc),
        )
    finally:
        if owns_client:
            await http.aclose()
