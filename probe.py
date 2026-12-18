"""通过本地代理探测站点是否可达。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Callable

CURL = shutil.which("curl") or "/usr/bin/curl"
CREATE_NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
CURL_ERRORS = {
    "6": "DNS 解析失败",
    "7": "连接被拒绝",
    "28": "超时",
    "35": "TLS 握手失败",
    "52": "服务器无响应",
    "56": "连接中断",
    "60": "证书校验失败",
}


@dataclass
class ProbeResult:
    state: str    # ok 可访问 / limited 连得上但被风控或服务异常 / fail 不可达
    detail: str   # 状态码与耗时，或失败原因


def probe(url: str, proxy_port: int, timeout: int = 15) -> ProbeResult:
    command = [
        CURL, "-sS", "-L", "--max-redirs", "5",
        "--connect-timeout", "8", "--max-time", str(timeout),
        "--proxy", f"http://127.0.0.1:{proxy_port}",
        "-A", BROWSER_UA,
        "-H", "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "-H", "Accept-Language: en-US,en;q=0.9",
        "-o", os.devnull, "-w", "%{http_code} %{time_total}", url,
    ]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, errors="replace",
                              timeout=timeout + 5, creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return ProbeResult("fail", "超时")
    code, _, cost = proc.stdout.strip().partition(" ")
    if proc.returncode != 0 or not code.isdigit() or code == "000":
        return ProbeResult("fail", _reason(proc.stderr))
    detail = f"{code} · {round(float(cost or 0) * 1000)} ms"
    return ProbeResult("ok" if code[0] in "23" else "limited", detail)


def probe_all(sites: list[dict], proxy_port: int,
              on_result: Callable[[dict, ProbeResult], None], workers: int = 8) -> None:
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(probe, site["url"], proxy_port): site for site in sites}
        for future in as_completed(futures):
            on_result(futures[future], future.result())


def _reason(stderr: str) -> str:
    """把 curl 的报错压成一句短话，按钮里放得下。"""
    match = re.search(r"\((\d+)\)", stderr)
    if match and match.group(1) in CURL_ERRORS:
        return CURL_ERRORS[match.group(1)]
    line = stderr.strip().splitlines()[0] if stderr.strip() else "连接失败"
    return line.removeprefix("curl: ").strip()
