"""把订阅、内核、探测串成一条流水线，进度通过 emit 回调交给界面。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import probe
import subscription
from kernel import Kernel, ProviderError

MAX_DROPPED = 50


class Engine:
    def __init__(self, data_dir: Path):
        self.kernel = Kernel(data_dir)
        self.provider_file = data_dir / "run" / "sub.yaml"
        self.nodes: list[str] = []
        self.delays: dict[str, int | None] = {}
        self.truncated = False
        self.emit: Callable[[str, object], None] = lambda kind, payload: None

    def load(self, url: str) -> None:
        """下载订阅、启动内核、列出节点并测速。"""
        self.emit("status", "正在下载订阅…")
        content, complete = subscription.fetch(url)
        self.truncated = not complete
        nodes, raw, skipped = subscription.parse(content)
        self.provider_file.parent.mkdir(parents=True, exist_ok=True)

        self.emit("status", "正在准备内核…")
        self.kernel.ensure_binary(progress=lambda done, total: self.emit("progress", (done, total)))

        # mihomo 遇到一个坏节点就会拒绝整个 provider，所以按它报的下标逐个剔除后重试
        dropped = 0
        while True:
            self.provider_file.write_bytes(raw if nodes is None else subscription.dump(nodes))
            try:
                self.kernel.start(self.provider_file)
                break
            except ProviderError as exc:
                index = exc.bad_index()
                if nodes is None or index is None or index >= len(nodes) or dropped >= MAX_DROPPED:
                    raise
                nodes.pop(index)
                dropped += 1

        self.nodes = self.kernel.nodes()
        if self.nodes == ["COMPATIBLE"]:
            raise subscription.SubscriptionError("订阅里没有可用节点")
        self.emit("nodes", list(self.nodes))
        if skipped or dropped:
            self.emit("status", f"有 {len(skipped)} 个节点不支持、{dropped} 个被内核拒绝，已跳过")
        self.screen_nodes()

    def screen_nodes(self, timeout_ms: int = 5000) -> None:
        """测速所有节点，逐个发 node 事件。"""
        self.emit("status", f"正在测速 {len(self.nodes)} 个节点…")
        delays = self.kernel.delays(timeout_ms)
        self.delays = {name: delays.get(name) for name in self.nodes}
        for name, delay in self.delays.items():
            self.emit("node", (name, delay))
        self.emit("screened", None)

    def fastest(self) -> str | None:
        """测速结果里延迟最低的节点，没有可用的返回 None。"""
        usable = [name for name in self.nodes if self.delays.get(name)]
        return min(usable, key=lambda name: self.delays[name]) if usable else None

    def test_sites(self, node: str, sites: list[dict]) -> None:
        """把内核切到指定节点，再逐个探测站点。"""
        self.kernel.select(node)
        self.emit("testing", node)
        self.emit("status", f"正在通过「{node}」测试 {len(sites)} 个站点…")
        probe.probe_all(sites, self.kernel.http_port,
                        lambda site, result: self.emit("site", (site["name"], result)))
