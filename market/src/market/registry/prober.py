"""Endpoint reachability probing for listing registration.

Registration must reject cards whose primary interface URL cannot be reached
("端点不可达必拒"). The prober is a small protocol so tests can inject a fake
without touching the network; the HTTP implementation treats any HTTP response
(including 404/405 on a base URL) as proof that an agent server is listening,
and only transport-level failures (connect errors, timeouts) as unreachable.
"""

from __future__ import annotations

from typing import Protocol

import httpx


class EndpointProber(Protocol):
    def is_reachable(self, url: str) -> bool: ...


class HttpxEndpointProber:
    def __init__(self, timeout_seconds: float) -> None:
        self._timeout = timeout_seconds

    def is_reachable(self, url: str) -> bool:
        try:
            httpx.get(url, timeout=self._timeout, follow_redirects=True)
        except httpx.HTTPError:
            return False
        return True


class FakeProber:
    """Test double with a settable verdict."""

    def __init__(self, reachable: bool = True) -> None:
        self.reachable = reachable
        self.probed: list[str] = []

    def is_reachable(self, url: str) -> bool:
        self.probed.append(url)
        return self.reachable
