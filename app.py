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

FONT_FAMILY = {"darwin": "Helvetica Neue", "win32": "Microsoft YaHei UI"}.get(sys.platform, "TkDefaultFont")
BG = "#f5f5f7"
CARD = "#ffffff"
BORDER = "#e5e5ea"
TEXT = "#1d1d1f"
SUBTLE = "#6e6e73"
ACCENT = "#0071e3"
STATE_COLORS = {
    "idle": ("#eef0f3", "#6e6e73"),
    "ok": ("#34c759", "#ffffff"),
    "limited": ("#ff9f0a", "#ffffff"),
    "fail": ("#ff3b30", "#ffffff"),
}
STATE_LABELS = {"ok": "可访问", "limited": "受限", "fail": "不可达"}
GROUP_TITLES = {"ai": "AI 服务", "common": "常用网站"}


def font(size: int, bold: bool = False) -> tuple:
    return (FONT_FAMILY, size, "bold") if bold else (FONT_FAMILY, size)


class FlatButton(tk.Label):
    """macOS 原生按钮不理会 bg，所以用 Label 做按钮，方便统一上色。"""

    def __init__(self, master, text: str, command, primary: bool = False):
        self._command = command
        self._primary = primary
        self._enabled = True
        super().__init__(master, text=text, font=font(13, primary), padx=16, pady=7, cursor="hand2")
        self.set_enabled(True)
        self.bind("<Button-1>", self._click)

    def _click(self, _event) -> None:
        if self._enabled:
            self._command()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        if enabled:
            bg, fg = (ACCENT, "#ffffff") if self._primary else ("#e9e9ea", TEXT)
        else:
            bg, fg = ("#a1a1a6", "#ffffff") if self._primary else ("#f2f2f7", "#aeaeb2")
        self.configure(bg=bg, fg=fg, cursor="hand2" if enabled else "arrow")


class SiteTile(tk.Frame):
    """一个站点一块色块：名字加状态或耗时，点一下用浏览器打开。"""

    def __init__(self, master, site: dict, on_click, on_wheel):
        super().__init__(master, highlightthickness=0, bd=0, cursor="hand2")
        self.site = site
        self.state = "idle"
        self.title_label = tk.Label(self, font=font(13, True), anchor="w", padx=10)
        self.detail_label = tk.Label(self, font=font(11), anchor="w", padx=10)
        self.title_label.pack(fill="x", pady=(6, 0))
        self.detail_label.pack(fill="x", pady=(0, 6))
        for widget in (self, self.title_label, self.detail_label):
            widget.bind("<Button-1>", lambda _event: on_click(self.site))
            widget.bind("<MouseWheel>", on_wheel)
        self.set_result("idle", "")

    def set_result(self, state: str, detail: str) -> None:
        self.state = state
        bg, fg = STATE_COLORS[state]
        if len(detail) > 18:
            detail = detail[:17] + "…"
        self.configure(bg=bg)
        self.title_label.configure(text=self.site["name"], bg=bg, fg=fg)
        self.detail_label.configure(text=detail or "待测", bg=bg, fg=fg)


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.engine = Engine(DATA_DIR)
        self.events: queue.Queue = queue.Queue()
        self.engine.emit = lambda kind, payload: self.events.put((kind, payload))
        self.busy = False
        self.delays: dict[str, int | None] = {}
        self.results: dict[str, tuple[str, str]] = {}
        self.node_results: dict[str, dict[str, tuple[str, str]]] = {}
        self.testing_node: str | None = None
        self.groups: list[tuple[tk.Frame, list[SiteTile]]] = []
        self.tiles: dict[str, SiteTile] = {}

        root.title("站点可及性检测")
        root.geometry("1080x720")
        root.minsize(920, 600)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self._set_icon()

        self._sites_mtime = self._mtime()
        self.sites = self._read_sites() or []
        self._rebuild_sites()
        root.after(80, self._drain)
        root.after(1000, self._watch_sites)

        saved = self._load_settings().get("subscription_url")
        if saved:
            self.url_var.set(saved)
            self.start()

    # ---- 界面 ----

    def _set_icon(self) -> None:
        """运行时也设一次图标：双击 app 启动后进程是 python 本身，不一定认 app 包里的 icns。"""
        icon = SITES_FILE.parent / "docs" / "icon.png"
        if not icon.exists():
            return
        try:
            self._icon = tk.PhotoImage(file=str(icon))
            self.root.iconphoto(True, self._icon)
        except tk.TclError:
            pass

    def _build(self) -> None:
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=20, pady=(16, 10))
        tk.Label(header, text="站点可及性检测", font=font(20, True), bg=BG, fg=TEXT, anchor="w").pack(fill="x")
        tk.Label(header, text="粘贴订阅地址，自动挑最快的节点，测出哪些站点能访问",
                 font=font(12), bg=BG, fg=SUBTLE, anchor="w").pack(fill="x", pady=(2, 0))

        sub = tk.Frame(self.root, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        sub.pack(fill="x", padx=20)
        tk.Label(sub, text="订阅地址", font=font(13), bg=CARD, fg=TEXT).pack(side="left", padx=(14, 10), pady=12)
        self.url_var = tk.StringVar()
        self.url_entry = tk.Entry(sub, textvariable=self.url_var, font=font(13), relief="flat", bd=0,
                                  highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
                                  bg=CARD, fg=TEXT)
        self.url_entry.pack(side="left", fill="x", expand=True, pady=12)
        self.url_entry.bind("<Return>", lambda _event: self.start())
        self.start_btn = FlatButton(sub, "开始检测", self.start, primary=True)
        self.start_btn.pack(side="left", padx=12, pady=8)
        tk.Label(self.root, text="支持 Clash YAML 与 base64 订阅（ss / vmess / vless / trojan / hysteria2 / tuic）",
                 font=font(11), bg=BG, fg=SUBTLE, anchor="w").pack(fill="x", padx=20, pady=(6, 0))

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=20, pady=10)
        self._build_nodes(body)
        self._build_sites(body)

        bar = tk.Frame(self.root, bg=BG)
        bar.pack(fill="x", padx=20, pady=(0, 14))
        self.progress = ttk.Progressbar(bar, length=150)
        self.progress_slot = tk.Frame(bar, bg=BG, width=160, height=12)
        self.progress_slot.pack(side="left")
        self.status_var = tk.StringVar(value="粘贴订阅地址，点「开始检测」")
        tk.Label(bar, textvariable=self.status_var, font=font(12), bg=BG, fg=SUBTLE,
                 anchor="w").pack(side="left", fill="x", expand=True)

    def _build_nodes(self, parent) -> None:
        card = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, width=310)
        card.pack(side="right", fill="y")
        card.pack_propagate(False)
        head = tk.Frame(card, bg=CARD)
        head.pack(fill="x", padx=14, pady=(12, 8))
        tk.Label(head, text="节点", font=font(14, True), bg=CARD, fg=TEXT).pack(side="left")
        self.node_summary = tk.Label(head, text="尚未获取", font=font(12), bg=CARD, fg=SUBTLE)
        self.node_summary.pack(side="right")

        style = ttk.Style()
        style.configure("Nodes.Treeview", font=font(12), rowheight=28, background=CARD, fieldbackground=CARD,
                        foreground=TEXT, borderwidth=0, relief="flat")
        style.configure("Nodes.Treeview.Heading", font=font(11), foreground=SUBTLE, background=CARD, relief="flat")
        style.map("Nodes.Treeview", background=[("selected", "#d6e4ff")], foreground=[("selected", TEXT)])
        style.layout("Nodes.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])

        box = tk.Frame(card, bg=CARD)
        box.pack(fill="both", expand=True, padx=8)
        self.tree = ttk.Treeview(box, style="Nodes.Treeview", columns=("delay",), show="tree headings",
                                 selectmode="browse")
        self.tree.heading("#0", text="节点", anchor="w")
        self.tree.heading("delay", text="延迟", anchor="e")
        self.tree.column("#0", width=200, stretch=True)
        self.tree.column("delay", width=70, anchor="e", stretch=False)
        self.tree.tag_configure("usable", foreground=TEXT)
        self.tree.tag_configure("dead", foreground="#aeaeb2")
        self.tree.tag_configure("pending", foreground=SUBTLE)
        scrollbar = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-Button-1>", lambda _event: self.retest())

        tk.Label(card, text="双击节点，直接用它重测", font=font(11), bg=CARD, fg=SUBTLE,
                 anchor="w").pack(fill="x", padx=14, pady=(6, 0))
        actions = tk.Frame(card, bg=CARD)
        actions.pack(fill="x", padx=12, pady=12)
        self.retest_btn = FlatButton(actions, "用所选节点重测", self.retest)
        self.retest_btn.pack(side="left")
        self.respeed_btn = FlatButton(actions, "重新测速", self.respeed)
        self.respeed_btn.pack(side="left", padx=(8, 0))

    def _build_sites(self, parent) -> None:
        card = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        card.pack(side="left", fill="both", expand=True, padx=(0, 12))
        head = tk.Frame(card, bg=CARD)
        head.pack(fill="x", padx=14, pady=(12, 0))
        tk.Label(head, text="站点可及性", font=font(14, True), bg=CARD, fg=TEXT).pack(side="left")
        self.summary = {}
        for state in ("fail", "limited", "ok"):
            label = tk.Label(head, font=font(12), bg=CARD, fg=STATE_COLORS[state][0])
            label.pack(side="right", padx=(12, 0))
            self.summary[state] = label
        tk.Label(card, text=f"站点清单在 {SITES_FILE.name}，保存后界面自动刷新",
                 font=font(11), bg=CARD, fg=SUBTLE, anchor="w").pack(fill="x", padx=14, pady=(2, 8))

        area = tk.Frame(card, bg=CARD)
        area.pack(fill="both", expand=True, padx=8, pady=(0, 10))
        self.canvas = tk.Canvas(area, bg=CARD, highlightthickness=0, bd=0)
        self.canvas.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(area, orient="vertical", command=self.canvas.yview)
        scrollbar.pack(side="right", fill="y")
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.tile_area = tk.Frame(self.canvas, bg=CARD)
        self._tile_window = self.canvas.create_window((0, 0), window=self.tile_area, anchor="nw")
        self.tile_area.bind("<Configure>", lambda _event: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", self._on_resize)
        self.canvas.bind("<MouseWheel>", self._on_wheel)

    def _on_resize(self, event) -> None:
        self.canvas.itemconfigure(self._tile_window, width=event.width)
        self._layout_tiles(event.width)

    def _on_wheel(self, event) -> None:
        self.canvas.yview_scroll(-3 if event.delta > 0 else 3, "units")

    def _layout_tiles(self, width: int) -> None:
        columns = max(1, width // 170)
        for frame, tiles in self.groups:
            for tile in tiles:
                tile.grid_forget()
            for index, tile in enumerate(tiles):
                tile.grid(row=index // columns, column=index % columns, padx=4, pady=4, sticky="nsew")
            for column in range(columns):
                frame.grid_columnconfigure(column, weight=1, uniform="tile")

    def _rebuild_sites(self) -> None:
        for frame, _tiles in self.groups:
            frame.destroy()
        self.groups.clear()
        self.tiles.clear()
        for group in dict.fromkeys(site["group"] for site in self.sites):
            frame = tk.Frame(self.tile_area, bg=CARD)
            frame.pack(fill="x", padx=6, pady=(2, 8))
            tk.Label(frame, text=GROUP_TITLES.get(group, group), font=font(12, True), bg=CARD, fg=SUBTLE,
                     anchor="w").pack(fill="x", pady=(0, 2))
            grid = tk.Frame(frame, bg=CARD)
            grid.pack(fill="x")
            tiles = []
            for site in (item for item in self.sites if item["group"] == group):
                tile = SiteTile(grid, site, self._open_site, self._on_wheel)
                tiles.append(tile)
                self.tiles[site["name"]] = tile
                if site["name"] in self.results:
                    tile.set_result(*self.results[site["name"]])
            self.groups.append((grid, tiles))
        self._layout_tiles(self.canvas.winfo_width())
        self._update_summary()

    # ---- 站点清单 ----

    @staticmethod
    def _mtime() -> int | None:
        try:
            return SITES_FILE.stat().st_mtime_ns
        except OSError:
            return None

    def _read_sites(self) -> list[dict] | None:
        """读站点清单；读不了或没有可用条目时返回 None，界面保持原样。"""
        try:
            data = json.loads(SITES_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.status_var.set(f"{SITES_FILE.name} 读不了：{exc}")
            return None
        if not isinstance(data, list):
            self.status_var.set(f"{SITES_FILE.name} 应该是一个数组")
            return None
        sites, seen = [], set()
        for item in data:
            if not isinstance(item, dict):
                continue
            name, url = item.get("name"), str(item.get("url", ""))
            if not name or not url.startswith(("http://", "https://")) or name in seen:
                continue
            seen.add(name)
            sites.append({"name": name, "url": url, "group": item.get("group") or "common"})
        if not sites:
            self.status_var.set(f"{SITES_FILE.name} 里没有可用的站点")
            return None
        return sites

    def _watch_sites(self) -> None:
        mtime = self._mtime()
        if mtime != self._sites_mtime and not self.busy:
            self._sites_mtime = mtime
            sites = self._read_sites()
            if sites:
                self.sites = sites
                self._rebuild_sites()
                self.status_var.set(f"站点清单已更新，共 {len(sites)} 个站点")
        self.root.after(1000, self._watch_sites)

    # ---- 动作 ----

    def start(self) -> None:
        url = self.url_var.get().strip()
        if not url.startswith(("http://", "https://")):
            self.status_var.set("请先填写 http(s) 开头的订阅地址")
            return
        self._save_settings(url)
        self.node_results.clear()
        self._show({})
        self._run(self._detect, url)

    def respeed(self) -> None:
        if self.engine.nodes:
            self._run(self.engine.screen_nodes)

    def retest(self) -> None:
        selection = self.tree.selection()
        if not selection:
            self.status_var.set("请先在右侧选一个节点")
            return
        self._show({})
        self._run(self.engine.test_sites, selection[0], self.sites)

    def _detect(self, url: str) -> None:
        """一次跑完：拉订阅、测速、用最快的节点测站点。"""
        self.engine.load(url)
        node = self.engine.fastest()
        if node:
            self.engine.test_sites(node, self.sites)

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
        for button in (self.start_btn, self.respeed_btn, self.retest_btn):
            button.set_enabled(not busy)
        self.progress.stop()
        self.progress.pack_forget()
        self.progress_slot.pack_forget()
        if busy:
            self.progress.configure(mode="indeterminate")
            self.progress.pack(side="left", padx=(0, 10))
            self.progress.start(12)
        else:
            self.progress.configure(mode="determinate", value=0)
            self.progress_slot.pack(side="left")

    def _show(self, results: dict[str, tuple[str, str]]) -> None:
        """把色块换成指定的结果，没有结果的站点置灰。"""
        self.results = dict(results)
        for name, tile in self.tiles.items():
            tile.set_result(*self.results.get(name, ("idle", "")))
        self._update_summary()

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
            self.tree.insert("", "end", iid=name, text=name, values=("…",), tags=("pending",))
        self._update_node_summary()

    def _on_node(self, payload: tuple[str, int | None]) -> None:
        name, delay = payload
        self.delays[name] = delay
        if self.tree.exists(name):
            self.tree.item(name, values=(f"{delay} ms" if delay else "—",),
                           tags=("usable" if delay else "dead",))
        self._update_node_summary()

    def _on_screened(self, _payload: None) -> None:
        order = sorted(self.delays, key=lambda name: (self.delays[name] is None, self.delays[name] or 0))
        for name in order:
            self.tree.move(name, "", "end")
        usable = [name for name in order if self.delays[name]]
        if usable:
            self.tree.selection_set(usable[0])
            self.tree.see(usable[0])
        else:
            self.status_var.set(f"{len(self.delays)} 个节点，没有一个可用")

    def _on_select(self, _event=None) -> None:
        """选中节点时显示它上次的测试结果，没测过的全部置灰。"""
        if self.busy:
            return
        selection = self.tree.selection()
        if not selection:
            return
        node = selection[0]
        self._show(self.node_results.get(node, {}))
        if node in self.node_results:
            self.status_var.set(f"「{node}」上次的测试结果")
        else:
            self.status_var.set(f"「{node}」还没测过，点「用所选节点重测」")

    def _on_testing(self, node: str) -> None:
        self.testing_node = node
        self.node_results[node] = {}

    def _on_site(self, payload: tuple[str, object]) -> None:
        name, result = payload
        self.results[name] = (result.state, result.detail)
        if self.testing_node is not None:
            self.node_results[self.testing_node][name] = (result.state, result.detail)
        tile = self.tiles.get(name)
        if tile is not None:
            tile.set_result(result.state, result.detail)
        self._update_summary()
        counts = Counter(tile.state for tile in self.tiles.values())
        if counts["idle"] == 0:
            summary = f"测试完成：{counts['ok']} 个可访问，{counts['limited']} 个受限，{counts['fail']} 个不可达"
            if self.engine.truncated:
                summary += "；订阅下载不完整，节点可能不全"
            self.status_var.set(summary)

    def _on_error(self, text: str) -> None:
        self.status_var.set(text.splitlines()[0])
        messagebox.showerror("出错了", text)

    def _on_idle(self, _payload: None) -> None:
        self._set_busy(False)
        selection = self.tree.selection()
        if selection and selection[0] != self.testing_node:
            self._on_select()

    def _update_summary(self) -> None:
        counts = Counter(tile.state for tile in self.tiles.values())
        for state, label in STATE_LABELS.items():
            self.summary[state].configure(text=f"● {label} {counts[state]}")

    def _update_node_summary(self) -> None:
        usable = sum(1 for delay in self.delays.values() if delay)
        self.node_summary.configure(text=f"{len(self.delays)} 个 · {usable} 个可用")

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
