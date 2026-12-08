# 平台取数矩阵（agent-browser 统一链路）

> 全部平台走同一条链路：`chrome_cookies.py dump` → `agent-browser --state <json>` → `open` → `wait` → `eval` 抽正文。
> 「登录态」列指在 Chrome 中是否需要登录该站。

## 一、总表

| 平台 | 登录态 | 取数方式 | 状态 |
| - | - | - | - |
| **牛客网** | 不需要（登录更稳） | DOM 正文容器 | ✅ 正文 1.5–17k 字符，含每题答案与代码 |
| **小红书** | **必须** | DOM + 图文笔记走视觉识别 | ✅ 搜索页/笔记页可达；图文笔记需截图识别 |
| **脉脉** | **必须** | DOM（详情页可取） | ✅ 正文约 1k 字符；标题需从正文推导 |
| 腾讯云 / CSDN / 掘金 / 公众号 | 不需要 | DOM | ✅ 长文完整 |

## 二、统一采集命令

```bash
SESSION=mianjing
STATE=/tmp/mianjing/state.json

# 启动 + 注入登录态（只做一次，之后同一 session 复用）
agent-browser --session $SESSION open
agent-browser --session $SESSION state load $STATE

# 打开目标页 → 等渲染 → 抽正文
agent-browser --session $SESSION open "<URL>"
agent-browser --session $SESSION wait 1200
agent-browser --session $SESSION --max-output 400000 eval "$(cat extract.js)"
```

`extract.js` 已内置于 `mianjing.py`（`EXTRACT_JS`），逻辑是：找正文容器（`.post-content` / `[class*=RichText]` / `#detail-desc` 等），容器文本量 ≥ 全文 25% 且 ≥ 400 字符就用容器，否则回退全文档块级文本。

### 关键注意

- **必须加 `--max-output`**：默认约 4000 字符会截断长面经，且被截掉的部分常是正文（小红书把正文 DOM 排在页脚之后）。
- **`read <url>` 不能用**：它走 HTTP 抓取，不携带浏览器登录态，登录站会 403。只有 `read`（不带 URL）才是读当前 tab。
- **单 session**：并发 session 会互相打架；一个 session 顺序跑完所有 URL。

## 三、各平台细节

### 牛客网

- 两种详情路由都可用：`/discuss/<id>`、`/feed/main/detail/<id>`。
- 正文前是作者栏（`RockyDing` / `08-28 00:15` / `发私信` / `关注`），正文后是`分享/微信/QQ/微博/邀请牛友回答/大家都在搜/送花成功`等交互 UI —— 这些都必须在打分前剥掉，否则「发私信」会被误判成引流贴。
- 发布时间取作者栏时间最准（`08-28 00:15`）。
- **IP 级限流**会返回「精简页」：整页只有 `牛客网 / 牛客网在线编程 / 牛客网题解 / 牛客企业服务`。走浏览器同样如此，是 IP 冷却不是工具问题；停手数分钟或换网络。浏览器链路比 curl 耐受得多，但仍会触发。
- 不需要登录就能读；登录后评论区更全。

### 小红书

- **必须是带 `xsec_token` 的完整链接**（站内「分享 → 复制链接」）。裸 `/explore/<id>` 一律跳 404。
- 已登录后**站内搜索可用**，这是最高效的发现通道：
  `https://www.xiaohongshu.com/search_result?keyword=<URL编码>`
  搜索页渲染慢，`wait 5000` 后取 `a[href*=xsec_token]` 即得笔记链接。
- **正文多为图文笔记**：`#detail-desc` 里通常只有话题标签，正文在 `1/3` 图集里。判据是 DOM 文本很短（几百字符）且有 `1/N` 指示。
  - 处理：`agent-browser screenshot <path>` → 用 `read_image` 视觉识别 → 把题目写回正文。
  - 图集翻页：`eval 'document.querySelector(".swiper-button-next")?.click()'`。
- 卡片内容在 `innerText` 里会被 CSS 屏蔽，**必须用 `textContent` 或自写 DOM 遍历**取文本。

### 脉脉

- **必须登录**（关键 cookie `access_token`）。登录后 `status` 显示「已登录」。
- 详情页路由：`https://maimai.cn/community/feed-detail/<id>?efid=<efid>&fid=<id>`
  `efid` 是分享签名，**从搜索结果里原样带过来**，缺了可能打不开。
- 正文可读（约 1k 字符），但有两个坑：
  1. **`document.title` 只有「脉脉」**，真实标题在正文里。脚本会自动从正文推导；
  2. 正文前有 `关注 推荐 热榜 职言 短剧…` 导航行，脚本会按导航词典跳过。
- **站内搜索不可用**：`/web/search_center?query=` 只渲染外壳（含滚动、等待均无结果，需真实键盘交互）。发现链接一律靠 `web_search` 的 `site:maimai.cn <岗位> 面经`。
- 帖子常无独立标题，正文首段即标题；报告里会把长句截断到 46 字符。

## 四、登录态注入（底层机制）

`chrome_cookies.py` 做三件事：

1. 定位 Chrome 数据目录与 profile（`Default` 优先，其次 `Profile *`）。
2. 复制 `Cookies` SQLite（避免锁库），按域名筛出目标平台。
3. 用 Keychain 的「Chrome Safe Storage」口令派生出密钥，`openssl enc -aes-128-cbc` 逐条解密，输出 Playwright storageState JSON。

要点：

- 加密格式 `v10/v11/v20`，AES-128-CBC，IV 为 16 个空格，密钥 `PBKDF2-HMAC-SHA1(password, "saltysalt", 1003, 16)`。
- **Chrome 130+ 会在明文前附加 32 字节 host hash**，需剥离后才能得到真实 cookie 值。
- 过期 cookie 自动跳过；`expires_utc` 是「1601 纪元微秒」，换算：`unix = expires_utc/1e6 - 11644473600`。
- 导出文件权限设为 `0600`。
- 只读本机已存 cookie，**不接触账号密码、不处理验证码**。

若 Keychain 拒绝（返回非 0），提示用户在「钥匙串访问」里允许 `security` 读取「Chrome Safe Storage」，或让用户改用「Chrome 登录一次 + CDP attach」方案。

## 五、失败表象速查

| 表象 | 判定 | 处理 |
| - | - | - |
| 整页只剩「牛客网/牛客网在线编程…」 | 牛客 IP 限流 | 冷却数分钟或换网络 |
| 小红书跳 `/404?error_code=300031` | 缺 `xsec_token` | 用站内完整分享链接 |
| 小红书只有标题 + 话题标签 | 图文笔记 | 截图 + 视觉识别（`read_image`） |
| `载入登录态失败` | state 文件不存在/格式错 | 重跑 `chrome_cookies.py dump` |
| 脉脉标题显示「脉脉」 | document.title 只有站名 | 脚本已从正文推导；检查 `derive_title_from_body` |
| 正文几百字符且含页脚 ICP | 抽取到了壳层 | 检查 `EXTRACT_JS`，或加 `wait` 时间 |
| 正文被截断在中间 | `--max-output` 太小 | 设 `--max-output 400000` |
| `启动浏览器失败 / EOF parsing` | daemon 残留 | `agent-browser close --all` 后重试（脚本已自愈） |
