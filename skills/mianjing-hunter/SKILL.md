---
name: mianjing-hunter
description: 搜集并汇总全网（牛客网、小红书、脉脉、微信公众号、技术社区）针对某一岗位关键词的求职面经，覆盖近两年，自动剔除营销引流贴与题库稿，输出按公司分组的面经要点、高频考点排行、手撕代码题清单与可信度分级报告。当用户要求找面经、搜集面试经验、汇总某岗位/某公司的面试真题、了解目标岗位面试考什么、准备面试考点、整理求职面经，或直接给出岗位关键词（如「Agent 开发」「后端」「算法」「产品经理」）要求整理面经时使用。
---

# 面经猎手（mianjing-hunter）

## 用途

给定一个**岗位关键词**（如「Agent 开发」「后端」「数据开发」），从全网公开面经中采集近两年的真实面试记录，剔除营销/引流/题库稿，输出：按公司分组的逐篇要点、高频考点排行、手撕代码题清单、可信度分级与被剔除项说明。

## 前置依赖

**唯一必需的抓取工具是 `agent-browser`（真实浏览器自动化 CLI）。未安装必须先装：**

```bash
npm install -g agent-browser     # 1. 安装 CLI
agent-browser install            # 2. 下载浏览器二进制（首次必装）
agent-browser --version          # 3. 校验，应输出形如 0.39.1
agent-browser doctor             # 4. 环境体检；有问题跑 agent-browser doctor --fix
```

Linux 缺系统依赖时用 `agent-browser install --with-deps`。

| 依赖 | 用途 | 缺失后果 |
| - | - | - |
| **agent-browser** | 全部抓取（唯一后端） | 完全不可用，必须先装 |
| `openssl` | 解密 Chrome cookie | 无法导出登录态，只能采无需登录的站 |
| `security`（macOS） | 读取 Chrome Safe Storage 密钥 | 同上 |
| `lxml` | 正文解析质量 | 退回标准库解析，抽取质量下降 |
| Chrome | 提供登录态 | 小红书/脉脉等登录站无法访问 |

安装完成后跑一次自检，确认抓取与登录态能力都在：

```bash
$PY $SCRIPTS/mianjing.py selfcheck
```

> 下文命令中，`$PY` 指任意可用的 Python 3 解释器（优先选已装 `lxml` 的那个），`$SCRIPTS` 指本 skill 的 `scripts/` 目录。

## 已支持平台

| 平台 | 登录态 | 状态 | 说明 |
| - | - | - | - |
| **牛客网** | 可选 | ✅ 主力 | 正文最全，含每题答案与代码；两种详情路由都支持 |
| **小红书** | 必须 | ✅ | 站内搜索可发现；正文多为图文笔记，需截图做视觉识别 |
| **脉脉** | 必须 | ✅ | 详情页可取；站内搜索不可用，发现靠 `site:maimai.cn` |
| 腾讯云开发者社区 | 不需要 | ✅ | 技术号整理稿，多为二手 |
| CSDN / 掘金 / 博客园 / 思否 | 不需要 | ✅ | 二手居多，可信度偏低 |
| 微信公众号 | 不需要 | ✅ | `mp.weixin.qq.com` |

新增平台的做法见 `references/platforms.md`，统一走 `open → wait → eval` 链路。

## 架构：单一工具链

```
chrome_cookies.py    →  state.json   →   agent-browser       →   mianjing.py
读 Chrome 的 Cookie     storageState     单 session: open→wait→eval   抽取/打分/报告
```

三条操作约束：

1. **`read <url>` 不携带登录态**（走 HTTP）。要读登录后才可见的页面，必须 `open` + `eval` 读当前 tab 的 DOM。
2. **不要用 `--profile`**：它会把整份 Chrome profile 复制一份，体积大、启动慢，实际不可用。登录态一律走 cookie 导出。
3. **小红书正文大量是图片**（图文笔记，`1/3` 图集），DOM 里只有标题和标签，正文需截图后做视觉识别。

## 工作流

### 阶段 0：登录态准备（每个平台一次）

```bash
# 1) 体检：哪些平台已登录、哪些需要登录（会直接打印登录链接）
$PY $SCRIPTS/chrome_cookies.py status

# 2) 若提示缺少平台，把链接给用户，请他在 Chrome 里登录后重跑
$PY $SCRIPTS/chrome_cookies.py login-urls

# 3) 导出登录态给 agent-browser 用
$PY $SCRIPTS/chrome_cookies.py dump --out /tmp/mianjing/state.json
```

`status` 输出示例：

```
平台          Cookie数  登录态   说明
牛客网              16  已登录   关键项命中: NOWCODERUID, NOWCODERCLINETID
小红书              18  已登录   关键项命中: web_session, id_token
脉脉                26  已登录   关键项命中: access_token

```

**登录态缺失时的标准动作**：把 `login-urls` 打出的链接原样交给用户，说明「在 Chrome 登录一次即可，只读取本机已存的 Cookie，不接触账号密码」。不要尝试绕过验证码，不要索取账号密码。

### 阶段 1：构建检索词表

按四维扩展，详见 `references/query-templates.md`：

| 维度 | 示例（岗位 = Agent 开发） |
| - | - |
| 岗位同义词 | Agent开发、AI Agent、大模型应用开发、LLM应用、智能体开发 |
| 公司 | 字节、腾讯、阿里、百度、美团、快手、小红书、月之暗面、携程、虾皮 |
| 轮次/形态 | 一面、二面、三面、HR面、leader面、秋招、暑期实习 |
| 配套词 | 面经、面试真题、面试题目、凉经、攒人品、复盘 |

### 阶段 2：发现候选链接

用 `web_search`（站内搜索页是 JS 渲染，抓不到列表）：

```
site:nowcoder.com <岗位同义词> 面经
site:nowcoder.com <公司> <岗位同义词> 一面
site:xiaohongshu.com <岗位同义词> 面经
site:maimai.cn <岗位同义词> 面经
```

- 标题或链接含 `discuss/<id>`、`feed/main/detail/<id>` 的是牛客帖，优先收。
- 小红书链接**必须是从站内复制、带 `xsec_token` 的完整链接**；裸 `/explore/<id>` 一律 404。
- 脉脉链接形如 `/community/feed-detail/<id>?efid=<签名>&fid=<id>`，`efid` 必须原样保留。
- 每批 URL 追加到 `/tmp/mianjing/urls.txt`（每行一个，`#` 开头为注释）。

**小红书站内搜索加速通道**（登录态具备后效率远高于搜索引擎）：

```bash
agent-browser --session mianjing --state /tmp/mianjing/state.json \
  open "https://www.xiaohongshu.com/search_result?keyword=<URL编码的岗位+面经>"
agent-browser --session mianjing wait 5000
agent-browser --session mianjing --max-output 200000 eval \
  '(()=>{const o=[];for(const a of document.querySelectorAll("a[href*=xsec_token]")){const h=a.getAttribute("href");if(h&&!o.includes(h))o.push(h);}return JSON.stringify(o.slice(0,20));})()'
```

把得到的 `/search_result/<id>?xsec_token=...` 补全域名即为可采集链接。

### 阶段 3：批量采集

```bash
$PY $SCRIPTS/mianjing.py fetch \
    --urls /tmp/mianjing/urls.txt \
    --out  /tmp/mianjing/raw.json \
    --state /tmp/mianjing/state.json \
    --session mianjing \
    --shot-dir /tmp/mianjing/shots
```

单 session 顺序 open→wait→eval，脚本负责：

- 正文抽取：优先正文容器（`.post-content` 等），退化到全文档块级文本，再裁掉标题前的作者栏/导航与正文后的评论/分享区
- 抽取字段：标题、发布时间、公司、轮次、考点、手撕题号
- 可信度打分、去重
- **图文笔记自动识别**：小红书正文过短时截图存 `--shot-dir`，标记 `needs_vision`，不计为抓取失败

控制台逐条输出 `OK / IMG / FAIL` 与正文字符数，失败会打印原因（登录墙、风控、图文笔记）。

### 阶段 4：处理图文笔记（视觉识别）

`IMG` 的条目正文在图里。对每个 `screenshot` 路径：

1. 用 `read_image` 读取截图（视觉能力直接识字）；
2. 把识别到的面试题按原有结构写回该条目的正文；
3. 再归入考点统计（否则这批面经会被静默丢掉）。

若截图是图集（`1/N`），只截到首页；需要时逐张翻页截图：

```bash
agent-browser --session mianjing eval 'document.querySelector(".swiper-button-next")?.click()'
```

### 阶段 5：生成报告

```bash
$PY $SCRIPTS/mianjing.py report --in /tmp/mianjing/raw.json \
    --out /tmp/mianjing/report.md --months 24 --position "Agent开发"
```

### 阶段 6：人工校验与交付

1. **抽查 A 级**：确认标题对应目标岗位，公司归属正确。
2. **复核 C 级**：确认剔除理由成立，见 `references/credibility.md` 的边界案例。
3. **图文笔记必须补完**，否则考点统计会偏低。
4. **保留原文链接**，每条可追溯；日期未知就写「日期未知」，不补猜。
5. **交付**：默认 Markdown 文件；要沉淀到飞书就用 `lark-doc` / `lark-markdown`，本地只留链接。

## 命令速查

| 场景 | 命令 |
| - | - |
| 登录态体检 | `$PY $SCRIPTS/chrome_cookies.py status` |
| 打印登录链接 | `$PY $SCRIPTS/chrome_cookies.py login-urls` |
| 导出登录态 | `$PY $SCRIPTS/chrome_cookies.py dump --out state.json` |
| 只看某站登录态 | `... dump --out s.json --domains xiaohongshu.com` |
| 环境自检 | `$PY $SCRIPTS/mianjing.py selfcheck` |
| 批量采集 | `$PY $SCRIPTS/mianjing.py fetch --urls ... --out ... --state ...` |
| 出报告 | `$PY $SCRIPTS/mianjing.py report --in ... --out ...` |

## 资源索引

| 文件 | 何时读 |
| - | - |
| `references/platforms.md` | 各平台取数细节、失败表象、登录态注入、兜底命令 |
| `references/query-templates.md` | 构造检索词表与 query，含岗位词表 |
| `references/credibility.md` | 判营销贴/真面经，含正负信号、边界案例、V 级图文笔记 |
| `references/taxonomy.md` | 调整考点分类或报告结构 |
| `scripts/mianjing.py` | 采集与报告 |
| `scripts/chrome_cookies.py` | 从 Chrome 提取登录态 |

## 常见坑

| 现象 | 原因 | 处理 |
| - | - | - |
| `启动浏览器失败 / Invalid response` | daemon 残留 | 已内置自愈（自动 `close --all` 重试）；仍失败则手动 `agent-browser close --all` |
| `载入登录态失败: No such file` | state 文件路径错或已删 | 重跑 `chrome_cookies.py dump` |
| 正文里混着「发私信」「分享到微信」 | 站点交互 UI | 已内置 UI 清理与前缀裁剪；新增站点可扩充 `UI_NOISE_RES` |
| 小红书只有标题+标签 | 图文笔记 | 走截图 + `read_image` 视觉识别 |
| 小红书 404 | 缺 `xsec_token` | 用站内复制的完整分享链接，并确认已登录 |
| 脉脉标题显示「脉脉」 | `document.title` 只有站名 | 脚本已从正文推导标题 |
| 脉脉站内搜索页只有壳 | 结果需真实交互才渲染 | 不要依赖站内搜索，用 `site:maimai.cn` 搜链接 |
| 牛客返回「精简页」（只剩站点导航） | IP 级限流 | 停手冷却数分钟或换网络，降速重跑 |
| 日期串到别的帖 | 页面时间戳混入侧栏推荐 | 脚本已改用标题/作者栏时间 |
| `--max-output` 截断长正文 | 默认输出上限 | 脚本已设 400000；手工命令记得加 `--max-output` |
| 多开 session 抢 profile | profile 独占 | 只用单 session |
