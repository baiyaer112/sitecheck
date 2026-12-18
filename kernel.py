"""mihomo 内核：下载、启动、外部控制接口。"""

from __future__ import annotations

import gzip
import hashlib
import http.client
import json
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

RELEASE_API = "https://api.github.com/repos/MetaCubeX/mihomo/releases/latest"
GROUP = "SITECHECK"
DELAY_URL = "http://www.gstatic.com/generate_204"
IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0


class KernelError(Exception):
    """内核下载、启动或接口调用失败。"""


class ProviderError(KernelError):
    """订阅里有节点没能被内核加载，mihomo 会因此整个 provider 拒绝掉。"""

    def __init__(self, detail: str):
        super().__init__(f"订阅里有节点无法加载：{detail}")
        self.detail = detail

    def bad_index(self) -> int | None:
        """mihomo 报错里带的下标，即 provider 文件里第几个节点。"""
        match = re.search(r"proxy (\d+) error", self.detail)
        return int(match.group(1)) if match else None


class Kernel:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.bin_path = data_dir / "bin" / ("mihomo.exe" if IS_WINDOWS else "mihomo")
        self.run_dir = data_dir / "run"
        self.http_port = 0
        self.proc: subprocess.Popen | None = None
        self._ctl_port = 0
        self._secret = ""
        self._log = None

    def ensure_binary(self, progress=None) -> Path:
        """没有内核就从官方 Release 下载，校验后放到数据目录。"""
        if self.bin_path.exists():
            return self.bin_path
        try:
            with urllib.request.urlopen(_github(RELEASE_API), timeout=30) as response:
                release = json.loads(response.read())
        except Exception as exc:
            raise KernelError(f"获取内核版本失败：{exc}") from exc
        asset_name = _asset_name(release["tag_name"])
        asset = next((a for a in release["assets"] if a["name"] == asset_name), None)
        if asset is None:
            raise KernelError(f"官方发布包里没有 {asset_name}")

        self.bin_path.parent.mkdir(parents=True, exist_ok=True)
        archive = self.bin_path.with_suffix(".zip" if IS_WINDOWS else ".gz")
        expected = (asset.get("digest") or "").removeprefix("sha256:")
        error = ""
        for attempt in range(3):
            digest = hashlib.sha256()
            try:
                with urllib.request.urlopen(_github(asset["browser_download_url"]), timeout=60) as response, \
                        open(archive, "wb") as out:
                    total = int(response.headers.get("Content-Length") or 0)
                    done = 0
                    while chunk := response.read(1 << 16):
                        out.write(chunk)
                        digest.update(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done, total)
            except Exception as exc:
                error = f"内核下载失败：{exc}"
            else:
                if total and done != total:
                    error = f"内核下载不完整：收到 {done} 字节，应为 {total} 字节"
                elif expected and digest.hexdigest() != expected:
                    error = "内核下载校验失败"
                else:
                    break
            if attempt < 2:
                time.sleep(2)
        else:
            archive.unlink(missing_ok=True)
            raise KernelError(error)

        if IS_WINDOWS:
            with zipfile.ZipFile(archive) as zf:
                member = next((name for name in zf.namelist() if name.lower().endswith(".exe")), None)
                if member is None:
                    raise KernelError("内核压缩包里没有可执行文件")
                with zf.open(member) as src, open(self.bin_path, "wb") as out:
                    shutil.copyfileobj(src, out)
        else:
            with gzip.open(archive, "rb") as src, open(self.bin_path, "wb") as out:
                shutil.copyfileobj(src, out)
        archive.unlink()
        self.bin_path.chmod(0o755)
        try:
            subprocess.run([str(self.bin_path), "-v"], capture_output=True, check=True, timeout=15,
                           creationflags=CREATE_NO_WINDOW)
        except Exception as exc:
            self.bin_path.unlink(missing_ok=True)
            raise KernelError(f"内核无法运行：{exc}") from exc
        return self.bin_path

    def start(self, provider_file: Path) -> None:
        """用给定 provider 文件启动内核，等外部控制接口就绪。"""
        self.stop()
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.http_port, self._ctl_port = _free_ports(2)
        self._secret = secrets.token_hex(16)
        config = {
            "mixed-port": self.http_port,
            "allow-lan": False,
            "bind-address": "127.0.0.1",
            "mode": "rule",
            "log-level": "warning",
            "ipv6": False,
            "find-process-mode": "off",
            "external-controller": f"127.0.0.1:{self._ctl_port}",
            "secret": self._secret,
            "proxy-providers": {"sub": {"type": "file", "path": str(provider_file)}},
            "proxy-groups": [{"name": GROUP, "type": "select", "use": ["sub"]}],
            "rules": [f"MATCH,{GROUP}"],
        }
        config_file = self.run_dir / "config.yaml"
        config_file.write_text(json.dumps(config, ensure_ascii=False, indent=1), encoding="utf-8")

        self._log = open(self.run_dir / "mihomo.log", "wb")
        try:
            self.proc = subprocess.Popen(
                [str(self.bin_path), "-d", str(self.run_dir), "-f", str(config_file)],
                stdout=self._log, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW)
        except OSError as exc:
            raise KernelError(f"内核启动失败：{exc}") from exc

        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise KernelError("内核启动失败：\n" + self._log_tail())
            try:
                self._request("GET", "/version", timeout=2)
            except (OSError, KernelError):
                time.sleep(0.2)
                continue
            # provider 在外部控制接口起来之前就已加载完，日志里有错就是有坏节点
            match = re.search(r"proxy provider \S+ error: (.*)", self._log_text())
            if match:
                raise ProviderError(match.group(1).rstrip('"'))
            return
        self.stop()
        raise KernelError("内核启动超时：\n" + self._log_tail())

    def nodes(self) -> list[str]:
        return list(self._request("GET", f"/proxies/{GROUP}")["all"])

    def delays(self, timeout_ms: int = 5000) -> dict[str, int]:
        """并发测速分组里的所有节点，只返回测通的节点及其延迟（毫秒）。"""
        path = f"/group/{GROUP}/delay?timeout={timeout_ms}&url={urllib.parse.quote(DELAY_URL, safe='')}"
        try:
            data = self._request("GET", path, timeout=timeout_ms / 1000 + 10)
        except KernelError as exc:
            if "all proxies timeout" in str(exc):
                return {}
            raise
        return {name: int(delay) for name, delay in data.items()}

    def select(self, name: str) -> None:
        self._request("PUT", f"/proxies/{GROUP}", {"name": name})

    def stop(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            self.proc = None
        if self._log is not None:
            self._log.close()
            self._log = None

    def _request(self, method: str, path: str, body: dict | None = None, timeout: float = 10):
        connection = http.client.HTTPConnection("127.0.0.1", self._ctl_port, timeout=timeout)
        try:
            connection.request(method, path, body=json.dumps(body) if body is not None else None,
                               headers={"Authorization": f"Bearer {self._secret}",
                                        "Content-Type": "application/json"})
            response = connection.getresponse()
            raw = response.read()
            if response.status >= 400:
                raise KernelError(f"接口返回 {response.status}：{raw.decode('utf-8', 'replace')[:200]}")
            return json.loads(raw) if raw else None
        finally:
            connection.close()

    def _log_text(self) -> str:
        try:
            return (self.run_dir / "mihomo.log").read_text(errors="replace")
        except OSError:
            return ""

    def _log_tail(self, lines: int = 15) -> str:
        return "\n".join(self._log_text().splitlines()[-lines:]) or "（没有日志）"


def _github(url: str) -> urllib.request.Request:
    return urllib.request.Request(url, headers={"User-Agent": "sitecheck", "Accept": "application/vnd.github+json"})


def _asset_name(tag: str) -> str:
    """官方发布包里对应本机平台的文件名。"""
    machine = platform.machine().lower()
    if IS_WINDOWS:
        if machine in ("arm64", "aarch64"):
            arch = "arm64"
        elif machine in ("x86", "i386", "i686"):
            arch = "386"
        else:
            arch = "amd64"
        return f"mihomo-windows-{arch}-{tag}.zip"
    return f"mihomo-darwin-{'arm64' if machine == 'arm64' else 'amd64'}-{tag}.gz"


def _free_ports(count: int) -> list[int]:
    sockets = [socket.socket() for _ in range(count)]
    try:
        for sock in sockets:
            sock.bind(("127.0.0.1", 0))
        return [sock.getsockname()[1] for sock in sockets]
    finally:
        for sock in sockets:
            sock.close()
