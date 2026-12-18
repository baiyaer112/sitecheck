"""订阅拉取与解析。

mihomo 的 proxy-provider 只吃 Clash YAML，所以这里做两件事：
- 订阅本身就是 Clash YAML：原样落盘，交给 mihomo 解析；
- 订阅是 base64 / 纯文本的分享链接列表：逐条转成 Clash 节点，写成 JSON（JSON 也是合法 YAML）。
"""

from __future__ import annotations

import base64
import http.client
import json
import re
import time
import urllib.parse
import urllib.request

USER_AGENT = "clash-verge/v2.2.3"


class SubscriptionError(Exception):
    """订阅下载或解析失败。"""


class UnsupportedNode(Exception):
    """单条节点用了本工具不支持的特性。"""


def fetch(url: str, timeout: int = 30, attempts: int = 3) -> tuple[bytes, bool]:
    """下载订阅，返回 (内容, 是否完整)。

    连接被提前掐断时会重试；仍然掐断，就问服务器要总大小，对得上、或者内容看着完整，
    才按现有内容用，并把第二个返回值标成 False。
    """
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    partial, error = b"", None
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read(), True
        except http.client.IncompleteRead as exc:
            partial, error = exc.partial, exc
        except Exception as exc:
            partial, error = b"", exc
        if attempt < attempts - 1:
            time.sleep(1)

    if partial:
        size = _content_length(url, timeout)
        if size is not None:
            if len(partial) == size:
                return partial, False
            raise SubscriptionError(f"订阅下载不完整：收到 {len(partial)} 字节，服务器说共 {size} 字节")
        if _looks_complete(partial):
            return partial, False
        raise SubscriptionError(f"订阅下载不完整：只收到 {len(partial)} 字节")
    raise SubscriptionError(f"订阅下载失败：{error}")


def _content_length(url: str, timeout: int) -> int | None:
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.headers["Content-Length"]) if response.status == 200 else None
    except Exception:
        return None


def _looks_complete(data: bytes) -> bool:
    """服务器不给总大小时的兜底判断：多行内容必须以换行结尾。

    单行 base64 没法判断是否被截断，宁可报错也不拿半截订阅去用。
    """
    return bool(data.strip()) and b"\n" in data and data.endswith(b"\n")


def parse(content: bytes) -> tuple[list[dict] | None, bytes, list[str]]:
    """返回 (节点列表, 原样内容, 被跳过的节点说明)。

    订阅是 Clash YAML 时节点列表为 None，内容原样交给 mihomo 解析；
    是分享链接时逐条转成 Clash 节点，调用方可以按需剔除其中某一条。
    """
    text = _maybe_b64(content.decode("utf-8", "replace").strip())
    if re.search(r"^proxies\s*:", text, re.MULTILINE):
        return None, text.encode(), []

    proxies, skipped = [], []
    for uri in (line.strip() for line in text.splitlines() if "://" in line):
        scheme = uri.split("://", 1)[0].lower()
        parser = _PARSERS.get(scheme)
        if parser is None:
            skipped.append(f"{scheme}:// 不支持的协议")
            continue
        try:
            proxies.append(parser(uri))
        except UnsupportedNode as exc:
            skipped.append(f"{scheme}:// {exc}")
        except Exception:
            skipped.append(f"{scheme}:// 解析失败")
    if not proxies:
        raise SubscriptionError("订阅里没有可用的节点" + ("：" + "；".join(skipped[:3]) if skipped else ""))
    return _dedupe_names(proxies), b"", skipped


def dump(nodes: list[dict]) -> bytes:
    """把节点列表写成 mihomo 认的 provider 文件（JSON 也是合法 YAML）。"""
    return json.dumps({"proxies": nodes}, ensure_ascii=False, indent=1).encode()


def _maybe_b64(text: str) -> str:
    """订阅常常是 base64 包着的 YAML 或链接列表，解开一层。"""
    if "://" in text or re.search(r"^proxies\s*:", text, re.MULTILINE):
        return text
    try:
        return _b64decode(text).decode("utf-8", "replace").strip()
    except Exception as exc:
        raise SubscriptionError("订阅内容既不是 Clash YAML，也不是 base64 分享链接") from exc


def _b64decode(text: str) -> bytes:
    text = re.sub(r"\s+", "", text).replace("-", "+").replace("_", "/")
    return base64.b64decode(text + "=" * (-len(text) % 4))


def _query(raw: str) -> dict[str, str]:
    return {key: values[0] for key, values in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}


def _name(scheme: str, server: str, port: int, fragment: str) -> str:
    return urllib.parse.unquote(fragment).strip() or f"{scheme}-{server}:{port}"


def _split_hostport(raw: str) -> tuple[str, int]:
    if raw.startswith("["):
        host, _, port = raw[1:].partition("]")
        port = port.lstrip(":")
    else:
        host, _, port = raw.rpartition(":")
    if not host or not port.isdigit():
        raise ValueError("地址不完整")
    return host, int(port)


def _dedupe_names(proxies: list[dict]) -> list[dict]:
    """mihomo 要求 provider 内节点名唯一。"""
    names: set[str] = set()
    for proxy in proxies:
        base, index = proxy["name"], 1
        while proxy["name"] in names:
            index += 1
            proxy["name"] = f"{base} ({index})"
        names.add(proxy["name"])
    return proxies


def _apply_transport(proxy: dict, network: str, path: str = "", host: str = "", service_name: str = "") -> None:
    network = (network or "tcp").lower()
    if network in ("tcp", "none"):
        return
    if network == "ws":
        options = {"path": path or "/"}
        if host:
            options["headers"] = {"Host": host}
        proxy.update(network="ws", **{"ws-opts": options})
    elif network == "h2":
        options = {"path": path or "/"}
        if host:
            options["host"] = [host]
        proxy.update(network="h2", **{"h2-opts": options})
    elif network == "grpc":
        proxy.update(network="grpc", **{"grpc-opts": {"grpc-service-name": service_name or path}})
    elif network == "http":
        options = {"path": [path or "/"]}
        if host:
            options["headers"] = {"Host": [host]}
        proxy.update(network="http", **{"http-opts": options})
    else:
        raise UnsupportedNode(f"不支持的传输层 {network}")


def _parse_ss(uri: str) -> dict:
    body = uri[len("ss://"):]
    name = query = ""
    if "#" in body:
        body, name = body.split("#", 1)
    if "?" in body:
        body, query = body.split("?", 1)
    if "@" in body:
        userinfo, hostport = body.rsplit("@", 1)
        try:
            decoded = _b64decode(userinfo).decode("utf-8", "replace")
        except Exception:
            decoded = ""
        userinfo = decoded if ":" in decoded else urllib.parse.unquote(userinfo)
    else:
        userinfo, hostport = _b64decode(body).decode("utf-8", "replace").rsplit("@", 1)
    cipher, password = userinfo.split(":", 1)
    server, port = _split_hostport(hostport)
    if "plugin=" in query:
        raise UnsupportedNode("带插件的 ss 节点")
    return {"name": _name("ss", server, port, name), "type": "ss", "server": server, "port": port,
            "cipher": cipher, "password": password, "udp": True}


def _parse_vmess(uri: str) -> dict:
    data = json.loads(_b64decode(uri[len("vmess://"):]).decode("utf-8", "replace"))
    server, uuid = data.get("add"), data.get("id")
    port = int(data.get("port"))
    if not server or not uuid:
        raise ValueError("缺少 add/id")
    host, path = data.get("host") or "", data.get("path") or ""
    proxy = {"name": _name("vmess", server, port, data.get("ps") or ""), "type": "vmess", "server": server,
             "port": port, "uuid": uuid, "alterId": int(data.get("aid") or 0),
             "cipher": data.get("scy") or "auto", "udp": True}
    if data.get("tls") == "tls":
        proxy["tls"] = True
        if data.get("sni") or host:
            proxy["servername"] = data.get("sni") or host
    _apply_transport(proxy, data.get("net") or "tcp", path, host)
    return proxy


def _parse_vless(uri: str) -> dict:
    parts = urllib.parse.urlsplit(uri)
    uuid, server, port = urllib.parse.unquote(parts.username or ""), parts.hostname, parts.port
    if not uuid or not server or not port:
        raise ValueError("缺少 uuid 或地址")
    query = _query(parts.query)
    security = (query.get("security") or "").lower()
    host = query.get("host", "")
    proxy = {"name": _name("vless", server, port, parts.fragment), "type": "vless", "server": server,
             "port": port, "uuid": uuid, "udp": True}
    if security in ("tls", "reality"):
        proxy["tls"] = True
        if query.get("sni") or host:
            proxy["servername"] = query.get("sni") or host
        if query.get("allowInsecure") == "1":
            proxy["skip-cert-verify"] = True
    if security == "reality":
        try:
            valid_key = len(_b64decode(query.get("pbk", ""))) == 32
        except Exception:
            valid_key = False
        if not valid_key:
            raise UnsupportedNode("reality 公钥无效")
        proxy["reality-opts"] = {"public-key": query["pbk"], "short-id": query.get("sid", "")}
        if query.get("fp"):
            proxy["client-fingerprint"] = query["fp"]
    if query.get("flow"):
        proxy["flow"] = query["flow"]
    if query.get("alpn"):
        proxy["alpn"] = query["alpn"].split(",")
    _apply_transport(proxy, query.get("type", "tcp"), query.get("path", ""), host, query.get("serviceName", ""))
    return proxy


def _parse_trojan(uri: str) -> dict:
    parts = urllib.parse.urlsplit(uri)
    password, server, port = urllib.parse.unquote(parts.username or ""), parts.hostname, parts.port
    if not password or not server or not port:
        raise ValueError("缺少密码或地址")
    query = _query(parts.query)
    proxy = {"name": _name("trojan", server, port, parts.fragment), "type": "trojan", "server": server,
             "port": port, "password": password, "udp": True}
    if query.get("sni") or query.get("peer"):
        proxy["sni"] = query.get("sni") or query["peer"]
    if query.get("allowInsecure") == "1":
        proxy["skip-cert-verify"] = True
    if query.get("alpn"):
        proxy["alpn"] = query["alpn"].split(",")
    _apply_transport(proxy, query.get("type", "tcp"), query.get("path", ""), query.get("host", ""),
                     query.get("serviceName", ""))
    return proxy


def _parse_hysteria2(uri: str) -> dict:
    parts = urllib.parse.urlsplit(uri)
    server, port = parts.hostname, parts.port
    query = _query(parts.query)
    password = urllib.parse.unquote(parts.username or query.get("auth") or "")
    if not password or not server or not port:
        raise ValueError("缺少密码或地址")
    proxy = {"name": _name("hy2", server, port, parts.fragment), "type": "hysteria2", "server": server,
             "port": port, "password": password, "udp": True}
    if query.get("sni"):
        proxy["sni"] = query["sni"]
    if query.get("insecure") == "1":
        proxy["skip-cert-verify"] = True
    if query.get("obfs"):
        proxy["obfs"] = query["obfs"]
        proxy["obfs-password"] = query.get("obfs-password", "")
    return proxy


def _parse_tuic(uri: str) -> dict:
    parts = urllib.parse.urlsplit(uri)
    server, port = parts.hostname, parts.port
    uuid, password = urllib.parse.unquote(parts.username or ""), urllib.parse.unquote(parts.password or "")
    if not uuid or not password or not server or not port:
        raise ValueError("缺少 uuid、密码或地址")
    query = _query(parts.query)
    proxy = {"name": _name("tuic", server, port, parts.fragment), "type": "tuic", "server": server, "port": port,
             "uuid": uuid, "password": password, "udp": True}
    if query.get("sni"):
        proxy["sni"] = query["sni"]
    if query.get("allow_insecure") == "1" or query.get("insecure") == "1":
        proxy["skip-cert-verify"] = True
    if query.get("alpn"):
        proxy["alpn"] = query["alpn"].split(",")
    if query.get("congestion_control"):
        proxy["congestion-controller"] = query["congestion_control"]
    if query.get("udp_relay_mode"):
        proxy["udp-relay-mode"] = query["udp_relay_mode"]
    return proxy


_PARSERS = {
    "ss": _parse_ss,
    "vmess": _parse_vmess,
    "vless": _parse_vless,
    "trojan": _parse_trojan,
    "hysteria2": _parse_hysteria2,
    "hy2": _parse_hysteria2,
    "tuic": _parse_tuic,
}
