"""知识库专用受限 HTTP 客户端（HTTPS + 主机白名单重定向 + 响应体积硬上限）。

三个客户端（GameData / PRTS / MAA 作业站）共用本模块，对齐 ``maa/provision.py`` 的安全水位：
* 重定向处理器拒绝降级到 HTTP 或跳到白名单外的主机；
* 先校验 ``Content-Length``，再按 ``read(max_bytes + 1)`` 读取，超限立即拒绝，避免 OOM。
"""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Set
from typing import Any

__all__ = [
    "ResponseTooLargeError",
    "HostNotAllowedError",
    "build_kb_opener",
    "fetch_limited",
]


class ResponseTooLargeError(ValueError):
    """响应体积超出单文件硬上限。"""


class HostNotAllowedError(ValueError):
    """目标或重定向 URL 不满足 HTTPS / 主机白名单要求。"""


class _StrictRedirectHandler(urllib.request.HTTPRedirectHandler):
    """只允许 https 且目标主机在白名单内的重定向。"""

    def __init__(self, allowed_hosts: Set[str]) -> None:
        super().__init__()
        self._allowed = frozenset(h.lower() for h in allowed_hosts)

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        parsed = urllib.parse.urlparse(newurl)
        host = (parsed.hostname or "").lower()
        if parsed.scheme.lower() != "https" or host not in self._allowed:
            raise HostNotAllowedError(f"拒绝重定向到非白名单目标: {parsed.scheme}://{host}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def build_kb_opener(
    *,
    allowed_hosts: Set[str],
    use_env_proxy: bool,
) -> urllib.request.OpenerDirector:
    handlers: list[Any] = [_StrictRedirectHandler(allowed_hosts)]
    if not use_env_proxy:
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def fetch_limited(
    opener: urllib.request.OpenerDirector,
    req: urllib.request.Request,
    *,
    max_bytes: int,
    timeout: float,
    allowed_hosts: Set[str] | None = None,
    enforce_https: bool = True,
) -> tuple[bytes, Mapping[str, str], str]:
    """发一次 GET 请求并在 ``max_bytes`` 硬上限内读取响应体。

    返回 ``(body_bytes, headers_dict, final_url)``。
    """
    parsed = urllib.parse.urlparse(req.full_url)
    host = (parsed.hostname or "").lower()
    if enforce_https:
        if parsed.scheme.lower() != "https":
            raise HostNotAllowedError(f"拒绝非 HTTPS 请求: {parsed.scheme}")
        if allowed_hosts is not None and host not in {h.lower() for h in allowed_hosts}:
            raise HostNotAllowedError(f"拒绝非白名单主机: {host}")

    cap = max(1, int(max_bytes))
    with opener.open(req, timeout=timeout) as resp:
        final_url = str(getattr(resp, "url", "") or req.full_url)
        if enforce_https and allowed_hosts is not None:
            fp = urllib.parse.urlparse(final_url)
            fhost = (fp.hostname or "").lower()
            if fp.scheme.lower() != "https" or fhost not in {h.lower() for h in allowed_hosts}:
                raise HostNotAllowedError(f"重定向后落点不在白名单: {fp.scheme}://{fhost}")

        raw_headers = getattr(resp, "headers", None)
        headers_dict: dict[str, str] = {}
        if raw_headers is not None:
            for k, v in raw_headers.items():
                headers_dict[str(k)] = str(v)
            cl = raw_headers.get("Content-Length")
            if cl is not None:
                try:
                    declared = int(str(cl).strip())
                except ValueError:
                    declared = -1
                if declared > cap:
                    raise ResponseTooLargeError(f"Content-Length {declared} 超出上限 {cap}")

        body = bytes(resp.read(cap + 1))
        if len(body) > cap:
            raise ResponseTooLargeError(f"响应体超过上限 {cap} 字节")
        return body, headers_dict, final_url
