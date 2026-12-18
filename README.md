<div align="center">

<img src="docs/icon.png" width="96" alt="sitecheck 图标">

# 站点可及性检测 · sitecheck

订阅里的节点到底能不能上 ChatGPT / Gemini / Google？拉下来测一遍，绿色按钮就是能用的。

</div>

![界面截图](docs/screenshot.png)

> 截图是演示数据：三个节点是本地占位节点，订阅地址是示例地址。

## 工作原理

```mermaid
flowchart LR
    A[订阅链接] --> B[解析节点<br/>YAML 或分享链接]
    B --> C[mihomo 内核<br/>本地随机端口]
    C --> D[并发测速<br/>自动选最快]
    D --> E[curl 走代理<br/>逐个探测站点]
    E --> F{结果}
    F -->|2xx / 3xx| G[绿色 可访问]
    F -->|4xx / 5xx| H[橙色 连得上但被风控]
    F -->|连不上| I[红色 不可达]
```

只做检测，不改系统代理，浏览器不会跟着走。

## 快速开始

### macOS（`main` 分支）

1. 双击 `sitecheck.app`（或者终端里 `python3 app.py`）
2. 粘贴订阅地址，点「开始检测」

点一次就够：自动拉节点、测速、挑最快的节点，再把清单里的站点全测一遍。每个节点的结果会分别记住：点另一个节点，站点全部置灰；点回测过的节点，会显示它上次的結果。要重新测某个节点，直接双击它（或者选中后点「用所选节点重测」）。

首次运行会从 MetaCubeX 官方 Release 下载 mihomo 内核（约 20 MB，校验 sha256），存到 `~/Library/Application Support/sitecheck/`。

### Windows（`windows` 分支）

```bash
git clone https://github.com/baiyaer112/sitecheck.git
cd sitecheck
git switch windows
```

1. 安装 Python 3.9 以上，安装时勾选 tcl/tk
2. 双击 `sitecheck.bat`

`pythonw` 不显示报错，双击没反应时在终端里跑 `python app.py` 看报错。

## 按钮颜色

| 颜色 | 含义 | 典型情况 |
| --- | --- | --- |
| 绿色 | 可访问，HTTP 2xx / 3xx | Google、ChatGPT、Gemini |
| 橙色 | 连得上，但被风控或服务异常，HTTP 4xx / 5xx | Claude、Perplexity 对 curl 返回 403，浏览器里通常能开 |
| 红色 | 连不上：超时、TLS 握手失败、连接被拒 | 节点不支持这个站点 |

点按钮会用浏览器打开对应网站。

## 支持的订阅

- Clash / Clash.Meta 的 YAML：原样交给 mihomo 解析
- base64 或纯文本的分享链接：`ss`、`vmess`、`vless`、`trojan`、`hysteria2`、`tuic`

不支持的协议（`ssr`、带插件的 `ss`、kcp 等）会跳过，状态栏会提示跳过了几个。分享链接订阅里被内核拒绝的坏节点，会按报错里的下标自动剔除后重试；YAML 订阅是原样交给 mihomo 的，遇到坏节点会直接报错。

## 自定义站点

站点清单就是 `sites.json`，加一条、删一条都行，保存后界面自动刷新，不用重启。每条需要 `name` 和 `url`，`group` 决定放在哪一栏（`ai` 或 `common`）：

```json
{"name": "ChatGPT", "url": "https://chatgpt.com", "group": "ai"}
```

格式写错时状态栏会提示，界面保持原来的清单不动。

## 目录结构

```
app.py            界面（tkinter）
engine.py         订阅 → 内核 → 探测 的流水线
kernel.py         mihomo 下载、启动、外部控制接口
probe.py          用 curl 走本地代理探测站点
subscription.py   订阅解析与节点转换
sites.json        站点清单
sitecheck.app     macOS 双击启动
sitecheck.bat     Windows 双击启动（windows 分支）
```

## 常见问题

- **第一次获取节点很慢**：在下载内核。
- **提示订阅下载不完整**：连接被提前掐断。程序会重试，再和服务器给的总大小核对，对得上就按现有内容继续，节点可能不全；重新点一次「开始检测」通常就好了。
- **提示「订阅里没有可用节点」**：订阅格式不在支持范围内，或者节点全被内核拒绝。
- **很多站点是橙色 403**：Cloudflare 拦 curl，不是节点不通，换浏览器打开试试。
- **订阅地址会不会泄露**：只存在本机的 `settings.json`（权限 0600），仓库里没有任何订阅地址。
