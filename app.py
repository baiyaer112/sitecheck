#!/usr/bin/env python3
"""站点可及性检测：拉订阅节点 → 本地起代理 → 探测 Google / ChatGPT / Gemini 等站点。"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import webbrowser
from collections import Counter
from pathlib import Path

import tkinter as tk
from tkinter import messagebox, ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))

from engine import Engine  # noqa: E402


def _data_dir() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "sitecheck"
    return Path.home() / "Library" / "Application Support" / "sitecheck"


DATA_DIR = _data_dir()
SETTINGS = DATA_DIR / "settings.json"
SITES_FILE = Path(__file__).resolve().parent / "sites.json"

GROUP_TITLES = {"ai": "AI 服务", "common": "常用网站"}
COLORS = {
    "idle": ("#e9e9ea", "#1d1d1f"),
    "ok": ("#34c759", "#ffffff"),
    "limited": ("#ff9f0a", "#ffffff"),
    "fail": ("#ff3b30", "#ffffff"),
}


class SiteButton(tk.Label):
    """macOS 原生按钮不理会 bg，所以用 Label 做一个能上色的按钮。"""

    def __init__(self, master, site: dict, on_click):
        super().__init__(master, width=18, height=2, relief="solid", bd=1, cursor="hand2",
                         anchor="center", justify="center", bg=COLORS["idle"][0], fg=COLORS["idle"][1])
        self.site = site
        self.state = "idle"
        self.set_result("idle", "")
        self.bind("<Button-1>", lambda _event: on_click(self.site))

    def set_result(self, state: str, detail: str) -> None:
        self.state = state
        bg, fg = COLORS[state]
        if len(detail) > 18:
            detail = detail[:17] + "…"
        text = f"{self.site['name']}\n{detail}" if detail else self.site["name"]
        self.configure(text=text, bg=bg, fg=fg)


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.engine = Engine(DATA_DIR)
        self.events: queue.Queue = queue.Queue()
        self.engine.emit = lambda kind, payload: self.events.put((kind, payload))
        self.busy = False
        self.delays: dict[str, int | None] = {}
        self.sites = json.loads(SITES_FILE.read_text(encoding="utf-8"))
        self.site_buttons: dict[str, SiteButton] = {}

        root.title("站点可及性检测")
        root.geometry("1000x700")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        root.after(80, self._drain)

        saved = self._load_settings().get("subscription_url")
        if saved:
            self.url_var.set(saved)
            self.fetch_nodes()

    def _build(self) -> None:
        top = ttk.Frame(self.root, padding=(12, 10, 12, 4))
        top.pack(fill="x")
        ttk.Label(top, text="VPN 订阅地址").pack(side="left")
        self.url_var = tk.StringVar()
        ttk.Entry(top, textvariable=self.url_var).pack(side="left", fill="x", expand=True, padx=8)
        self.fetch_btn = ttk.Button(top, text="获取节点", command=self.fetch_nodes)
        self.fetch_btn.pack(side="left")
        ttk.Label(self.root, padding=(12, 0, 12, 8),
                  text="支持 Clash YAML 与 base64 订阅（ss / vmess / vless / trojan / hysteria2 / tuic）").pack(fill="x")

        body = ttk.Frame(self.root, padding=(12, 0, 12, 8))
        body.pack(fill="both", expand=True)

        nodes = ttk.LabelFrame(body, text="节点", padding=8)
        nodes.pack(side="left", fill="y")
        self.tree = ttk.Treeview(nodes, columns=("delay", "state"), show="tree headings",
                                 height=24, selectmode="browse")
        self.tree.heading("#0", text="节点")
        self.tree.heading("delay", text="延迟")
        self.tree.heading("state", text="状态")
        self.tree.column("#0", width=230)
        self.tree.column("delay", width=70, anchor="e")
        self.tree.column("state", width=60, anchor="center")
        scrollbar = ttk.Scrollbar(nodes, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        sites = ttk.Frame(body)
        sites.pack(side="left", fill="both", expand=True, padx=(12, 0))
        for group in dict.fromkeys(site["group"] for site in self.sites):
            box = ttk.LabelFrame(sites, text=GROUP_TITLES.get(group, group), padding=8)
            box.pack(fill="x", pady=(0, 10))
            members = [site for site in self.sites if site["group"] == group]
            for index, site in enumerate(members):
                button = SiteButton(box, site, self._open_site)
                button.grid(row=index // 3, column=index % 3, padx=4, pady=4, sticky="nsew")
                self.site_buttons[site["name"]] = button
            for column in range(3):
                box.columnconfigure(column, weight=1)

        bottom = ttk.Frame(self.root, padding=(12, 0, 12, 12))
        bottom.pack(fill="x")
        self.test_btn = ttk.Button(bottom, text="测试可及性", command=self.test_sites)
        self.test_btn.pack(side="left")
        self.respeed_btn = ttk.Button(bottom, text="重新测速", command=self.respeed)
        self.respeed_btn.pack(side="left", padx=8)
        self.progress = ttk.Progressbar(bottom, length=140)
        self.progress.pack(side="left", padx=8)
        self.status_var = tk.StringVar(value="请填写订阅地址，然后点击「获取节点」")
        ttk.Label(bottom, textvariable=self.status_var).pack(side="left", fill="x", expand=True)

    # ---- 动作 ----

    def fetch_nodes(self) -> None:
        url = self.url_var.get().strip()
        if not url.startswith(("http://", "https://")):
            self.status_var.set("请先填写 http(s) 开头的订阅地址")
            return
        self._save_settings(url)
        self._reset_sites()
        self._run(self.engine.load, url)

    def respeed(self) -> None:
        if self.engine.nodes:
            self._run(self.engine.screen_nodes)

    def test_sites(self) -> None:
        selection = self.tree.selection()
        if not selection:
            self.status_var.set("请先在左侧选一个节点")
            return
        self._reset_sites()
        self._run(self.engine.test_sites, selection[0], self.sites)

    def close(self) -> None:
        self.engine.kernel.stop()
        self.root.destroy()

    def _run(self, func, *args) -> None:
        if self.busy:
            return
        self._set_busy(True)

        def target():
            try:
                func(*args)
            except Exception as exc:
                self.events.put(("error", str(exc)))
            finally:
                self.events.put(("idle", None))

        threading.Thread(target=target, daemon=True).start()

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        for button in (self.fetch_btn, self.respeed_btn, self.test_btn):
            button.configure(state="disabled" if busy else "normal")
        self.progress.stop()
        if busy:
            self.progress.configure(mode="indeterminate")
            self.progress.start(12)
        else:
            self.progress.configure(mode="determinate", value=0)

    def _reset_sites(self) -> None:
        for button in self.site_buttons.values():
            button.set_result("idle", "")

    def _open_site(self, site: dict) -> None:
        webbrowser.open(site["url"])

    # ---- 后台事件 ----

    def _drain(self) -> None:
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            getattr(self, f"_on_{kind}")(payload)
        self.root.after(80, self._drain)

    def _on_status(self, text: str) -> None:
        self.status_var.set(text)

    def _on_progress(self, payload: tuple[int, int]) -> None:
        done, total = payload
        if total:
            self.progress.stop()
            self.progress.configure(mode="determinate", maximum=total, value=done)

    def _on_nodes(self, names: list[str]) -> None:
        self.delays.clear()
        self.tree.delete(*self.tree.get_children())
        for name in names:
            self.tree.insert("", "end", iid=name, text=name, values=("…", "待测"))

    def _on_node(self, payload: tuple[str, int | None]) -> None:
        name, delay = payload
        self.delays[name] = delay
        if self.tree.exists(name):
            self.tree.item(name, values=(f"{delay} ms" if delay else "—", "可用" if delay else "不可用"))

    def _on_screened(self, _payload: None) -> None:
        order = sorted(self.delays, key=lambda name: (self.delays[name] is None, self.delays[name] or 0))
        for name in order:
            self.tree.move(name, "", "end")
        usable = [name for name in order if self.delays[name]]
        if usable:
            self.tree.selection_set(usable[0])
            self.tree.see(usable[0])
        summary = f"共 {len(self.delays)} 个节点，可用 {len(usable)} 个"
        self.status_var.set(summary + (f"，已选中最快的「{usable[0]}」" if usable else "，没有可用节点"))

    def _on_site(self, payload: tuple[str, object]) -> None:
        name, result = payload
        self.site_buttons[name].set_result(result.state, result.detail)
        counts = Counter(button.state for button in self.site_buttons.values())
        if counts["ok"] + counts["limited"] + counts["fail"] == len(self.site_buttons):
            self.status_var.set(f"测试完成：{counts['ok']} 个可访问，{counts['limited']} 个受限，"
                                f"{counts['fail']} 个不可达")

    def _on_error(self, text: str) -> None:
        self.status_var.set(text.splitlines()[0])
        messagebox.showerror("出错了", text)

    def _on_idle(self, _payload: None) -> None:
        self._set_busy(False)

    # ---- 本地设置 ----

    def _load_settings(self) -> dict:
        try:
            return json.loads(SETTINGS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_settings(self, url: str) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps({"subscription_url": url}, ensure_ascii=False), encoding="utf-8")
        SETTINGS.chmod(0o600)


def main() -> None:
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
