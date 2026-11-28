# Cloudflare Tunnel 配置指南（NokiaWeb）

> ## ⚠️ 适用前提（2026-09-18 补注，先读这段）
>
> **本指南走的是「自有域名 + 域名 NS 指向 Cloudflare」路线。**
>
> 本项目当前**不满足**这个前提——域名 NS 不指向 Cloudflare，因此实际采用的是
> **免账号免域名的 Quick Tunnel 方案**，操作步骤见 **`docs/公网接入指南.md`**。
>
> 原因是硬性的：Cloudflare 的「已发布应用」必须把 CNAME 建在 CF 托管的 zone 里；
> 而两种「不迁 NS」的机制（CNAME setup / Subdomain setup）分别需要
> Business 与 Enterprise 计划，免费版只有 full setup 一种选择。
>
> **本文件保留**，供将来买了新域名、愿意把该域名的 NS 指向 Cloudflare 之后使用。

- 编写日期：2026-09-18
- **界面版本：已按 2026 年改版后的控制台核对**（官方文档更新于 2026-06-23）
- 目标：把本机 `http://127.0.0.1:8000` 通过已建好的 Cloudflare 隧道暴露到公网，
  让 Nokia 220 4G 上的 Opera Mini 能访问

> ⚠️ **本指南与网上多数教程的界面术语不同**，因为 Cloudflare 在 2026 年改版过：
> 「Public Hostname（公共主机名）」现在叫 **Published application（已发布应用）**，
> 入口从单独的 Zero Trust 后台挪进了主控制台，字段也做了合并。请以本指南为准。

---

## 本机现状（已验证）

| 项 | 值 |
|---|---|
| cloudflared 版本 | 2026.9.1（built 2026-09-10） |
| 运行方式 | Windows 服务 `Cloudflared`，启动类型「自动」，以 LocalSystem 运行 |
| 启动命令 | `tunnel run --token-file C:\ProgramData\cloudflared\token` |
| 管理方式 | **Dashboard 远程管理的隧道**（本地没有 `config.yml`，路由只能在后台配） |
| 连接状态 | 正常，4 条就绪连接，边缘节点 sjc05 / lax12 / lax11 / sjc08（美西） |
| 识别用 connectorId | `62cdf55b-81ec-40ee-8b85-06e0774e1900` |

---

## 零、前置条件（不满足就无法继续）

Cloudflare 官方要求，发布应用路由之前必须：

1. **域名已添加到 Cloudflare 账户**
2. **该域名的 NS 已指向 Cloudflare**

**怎么判断**：走到「Domain」下拉框时看有没有可选项。
- 有 → 直接进第一步
- 空 → 你还没有托管在 Cloudflare 的域名，**先去买一个**
  （任意注册商，约 ¥30~60/年），然后在 Cloudflare 免费添加站点、按提示改 NS，等生效

> `trycloudflare.com` 那种快速隧道（`cloudflared tunnel --url` 临时生成随机域名）
> **不适用于你现在这个服务模式的隧道**，无法在后台配置。

**另外**：如果你的网络防火墙较严，先确认能出站访问 Cloudflare 的 **7844 端口**
（cloudflared 建立隧道用）。本机实测隧道已连通，这一条已满足。

---

## 一、进入隧道配置页

**方式一（推荐，直达）**：

打开 **https://dash.cloudflare.com/?to=/:account/tunnels**

**方式二（从菜单走）**：

1. 打开 **https://dash.cloudflare.com/**（主控制台，不是独立的 Zero Trust 站点）
2. 左侧菜单 → **Networking** → **Tunnels**

> 「Networking」这个名字容易记错成旧的 **Networks**。部分账号在
> **Zero Trust → Networks → Tunnels & Mesh → Cloudflared** 下也能到同一个页面。

进入隧道列表后，**点击你的隧道名称**。

**怎么确认是哪个隧道**：详情页会列出连接器（Connector），
ID 应为 `62cdf55b-81ec-40ee-8b85-06e0774e1900`，状态 `Healthy`。

---

## 二、添加 Published application 路由（核心步骤）

> 这一步在旧界面叫「Add a public hostname」，现在叫「Add route → Published application」。

1. 在隧道详情页顶部，点 **Routes** 标签
2. 点 **Add route**，在弹出的类型里选 **Published application**
3. 按下表填写：

| 字段 | 填什么 | 说明 |
|---|---|---|
| **Subdomain** | 自定，例如一串随机字符 | **建议用不好猜的随机串**，见第五节 |
| **Domain** | 下拉选你托管在 Cloudflare 的域名 | 为空 = 前置条件没满足 |
| **Path** | **留空** | 我们不需要路径前缀 |
| **Service URL** | **`http://127.0.0.1:8000`** | 注意下一行的说明 |

4. 点 **Add route**

### ⚠️ 关于 Service URL 的两个坑

**坑一：必须带 `http://` 前缀。** 旧界面是「Type 下拉框 + URL 输入框」两个字段，
现在合并成一个 `Service URL`。**只写 `127.0.0.1:8000` 或 `localhost:8000` 会返回 502**，
必须写成完整的 `http://127.0.0.1:8000`。

**坑二：必须用 `http://` 而不是 `https://`。** 我们的服务是纯 HTTP，没有 TLS 证书。
写 `https://` 的话 cloudflared 会尝试对 `127.0.0.1:8000` 做 TLS 握手，必然失败。

安全性不受影响：**浏览器到 Cloudflare 边缘这一段仍然是 HTTPS**，
只有 cloudflared 到你本机那一段（不出机器的回环网络）是明文。

### ⚠️ 子域名不要用多级

例如 `ai.example.com` 是单级 ✅，但 `a.b.example.com` 是多级 ❌。
官方明确：**多级子域名需要单独订购 Advanced Certificate**，否则会出现
「This site can't provide a secure connection」之类的证书错误。

---

## 三、保存后自动发生的事

- Cloudflare **自动创建 DNS 记录**：`CNAME <subdomain>.<你的域名>` → `<隧道ID>.cfargotunnel.com`
- 该记录**必须是 Proxied（橙色云朵）**。改成 DNS only（灰色）隧道就失效
- 路由列表底部会出现一条**内置的兜底规则 `http_status:404`** —— 这是正常的，
  用来处理没匹配上的请求，**不要删**
- 全互联网即可通过 `https://<subdomain>.<你的域名>` 访问

---

## 四、验证

**第 1 步：本地服务必须在跑**

最省事的方式是**双击项目根目录的 `start.bat`**。它会先杀掉占用 8000 端口的旧进程
（以及其它遗留的 NokiaWeb 实例），再启动服务，并让服务跑在独立控制台窗口里——
这样不会变成孤儿进程，日志也一直可见。

也可以手工启动：

```bash
cd /d E:\Projects\NokiaWeb\chat-nokia
python src\app.py --host 127.0.0.1 --port 8000
```

**第 2 步：先确认本地通**

```bash
python tools\operamini_probe.py http://127.0.0.1:8000/
```
应输出「结论：违规 0 …… 合格」。

**第 3 步：再从公网访问你配的域名**

用浏览器打开 `https://<subdomain>.<你的域名>`，**应该看到口令输入页**（因为已启用 `access_code`）。
输入口令后进入对话页，说明整条链路通了。

命令行也可以验：

```bash
curl -I https://<subdomain>.<你的域名>
```
期望 HTTP **200**（口令页），且响应头里有 `server: cloudflare` 和 `cf-ray`
（有这两个头说明请求确实走的 Cloudflare，而不是直连源站）。

---

## 五、⚠️ 两个必须注意的安全点

### 1. 不要给这个域名加 Access 策略

Cloudflare 可以在 Access 里给应用加身份验证，但**这个场景下千万不要加**。

原因：Access 会插入一个**交互式登录页**——需要 JavaScript 和多次重定向才能完成认证。
Nokia 220 4G 上的 Opera Mini 只有约 2 秒 JS 预算且随后冻结，
**结果就是页面卡死、完全打不开**。

**我们的 `access_code` 口令闸门已经承担了这个职责**，而且是专门为功能机设计的：
输一次口令，之后靠 URL 里的 sid 维持，全程无 JS 参与。

### 2. 子域名用随机串，并给 DeepSeek 账户设消费限额

服务暴露后，任何知道域名的人都能访问到口令页。虽然进不去，但：
- `ai.example.com` 这种好猜的名字会被扫描器盯上
- 建议用 `ai-<8位随机>.example.com`（单级，符合上文要求）

同时在 DeepSeek 账户侧设置消费限额，作为最后一道兜底。

---

## 六、排错对照表

| 现象 | 原因 | 处理 |
|---|---|---|
| **502 Bad Gateway** | 最可能是 Service URL 没写 `http://` 前缀；其次是本地服务没跑 | 检查 Service URL 是否为 `http://127.0.0.1:8000`；确认 `start.bat` 已启动服务 |
| **1033 Tunnel error** | 隧道连接器掉线 | 查 `netstat -ano \| findstr 20241` 看指标端口在不在；或在「服务」里重启 `Cloudflared` |
| **404** | 路由没配好或没保存成功 | 回隧道详情页 **Routes** 标签确认列表里有该条目 |
| **证书错误 / 无法提供安全连接** | 用了多级子域名但没买 Advanced Certificate | 改成单级子域名 |
| **DNS 记录了但访问不到** | 记录被改成 DNS only（灰云） | 在 DNS 里改回 Proxied（橙云） |
| **一直转圈打不开** | 见下方「已知风险」 | 检查协议兼容性 |
| 其它疑难 | — | 可在路由编辑页展开 **Additional application settings**，里面有三组参数：**HTTP**（自定义 Host 头、禁用分块编码）、**TLS**（源站名、CA、超时、HTTP/2 to origin）、**Connection**（连接超时、keep-alive 等），排错时可用 |

### 已知风险：本服务的 HTTP/1.0 响应

本项目服务端刻意使用 **HTTP/1.0** 响应（老客户端与代理链路上更稳），
而 cloudflared 通常期望 HTTP/1.1。

**大概率没问题**（我们的响应都带了 Content-Length），但如果出现 502 且本地服务明确正常、
Service URL 也确认无误，**这是第一个要看的地方**：

- 首选：把 `src/app.py` 里 `Handler.protocol_version` 从 `"HTTP/1.0"` 改为 `"HTTP/1.1"` 再测
- 或者：在路由的 **Additional application settings → HTTP** 里调整（如禁用分块编码）

---

## 七、配好之后

1. 在 Nokia 220 4G 的 Opera Mini 里打开 `https://<subdomain>.<你的域名>`
2. 输入访问口令，进入对话页
3. 按 `tests/兼容性测试用例.md` 里的 M1 ~ M11 逐条验证

**测完请把服务和隧道都关掉**，不要长期裸奔：

```bash
# 停本地服务：在 start.bat 那个窗口按 Ctrl+C
# 停隧道：以管理员身份执行
net stop Cloudflared
```

---

## 附：文档与界面版本的对应关系

| 本指南用词（2026 新界面） | 旧界面 / 旧教程用词 |
|---|---|
| 主控制台 `dash.cloudflare.com` | 独立的 Zero Trust 后台 `one.dash.cloudflare.com` |
| **Networking → Tunnels** | Networks → Tunnels |
| **Routes → Add route → Published application** | Public Hostname → Add a public hostname |
| **Service URL**（单字段，含协议） | Type 下拉框 + URL 输入框（两个字段） |
| **Add route** | Save hostname |

官方文档：https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/get-started/create-remote-tunnel/
