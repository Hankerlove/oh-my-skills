#!/usr/bin/env python3
"""mianjing.py - 面经采集与聚合工具

用法:
    # 1) 批量抓取（URL 每行一个）
    python3 mianjing.py fetch --urls urls.txt --out raw.json

    # 2) 带登录态采集（state.json 由 chrome_cookies.py dump 生成）
    python3 mianjing.py fetch --urls urls.txt --out raw.json \
        --state state.json --session mianjing --shot-dir shots/

    # 3) 生成 Markdown 汇总报告（默认只保留近 N 个月）
    python3 mianjing.py report --in raw.json --out report.md --months 24

    # 4) 环境自检（agent-browser + Chrome cookie 能力）
    python3 mianjing.py selfcheck

抓取后端: agent-browser（唯一）；登录态: 本机 Chrome Cookie。
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse


# --------------------------------------------------------------------------
# 平台识别
# --------------------------------------------------------------------------
PLATFORMS = {
    "nowcoder.com": "牛客网",
    "xiaohongshu.com": "小红书",
    "xhscdn.com": "小红书",
    "maimai.cn": "脉脉",
    "juejin.cn": "掘金",
    "csdn.net": "CSDN",
    "cloud.tencent.cn": "腾讯云社区",
    "cloud.tencent.com": "腾讯云社区",
    "mp.weixin.qq.com": "微信公众号",
    "cnblogs.com": "博客园",
    "segmentfault.com": "思否",
    "csdn.net": "CSDN",
    "v2ex.com": "V2EX",
    "github.com": "GitHub",
    "github.io": "GitHub Pages",
}


def detect_platform(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    for key, name in PLATFORMS.items():
        if host == key or host.endswith("." + key) or key in host:
            return name
    return "其他"


# --------------------------------------------------------------------------
# HTML -> 正文
# --------------------------------------------------------------------------
# 只保留「一定是页脚」的强标记；泛词（推荐/分享/收藏）会误切正文
NOISE_MARKERS = [
    "全部评论", "相关推荐", "招聘动态", "全站热榜", "热门推荐", "创作者周榜",
    "正在热议", "推荐阅读", "猜你喜欢", "猜你想看", "移动版", "关于我们",
    "友情链接", "免责声明", "意见反馈", "企业服务", "公司地址", "ICP备",
    "京公网安备", "下载APP", "热搜", "热门话题",
    # 站方交互区（出现在正文之后）
    "邀请牛友回答", "大家都在搜", "送花成功", "一键发评", "快捷表情",
    "分享到微信", "转发到动态", "最近使用", "浏览", "换一批",
    "视频加载中", "加载中", "阅读原文",
]
# 牛客站方 UI 文案，不是作者内容，清理掉再评分
UI_NOISE_RES = [
    r"查看\s*\d+\s*道真题和解析",
    r"暂无评论，快来抢首评",
    r"点赞\s*评论\s*收藏",
    r"#\s*发面经攒人品\s*#",
    r"这条\s*面经\s*对你\s*有帮助吗",
    r"发私信",
    r"取消\s*发送",
    r"已关注\s*取消关注",
    r"内部员工回复",
    r"真题解析",
    r"浏览\s*\d+",
    r"共\s*\d+\s*张，最多还能上传\s*\d+\s*张",
    r"点\s*赞\s*成\s*功[，,]?\s*聊一聊",
]
DROP_TAGS = {"script", "style", "nav", "footer", "header", "noscript",
             "iframe", "svg", "form", "button", "select"}
BLOCK_TAGS = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5",
              "h6", "tr", "section", "article", "pre", "blockquote", "td"}


class _TextExtractor(HTMLParser):
    """标准库 HTML -> 纯文本（lxml 不可用时的兜底）。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._skip = 0
        self._in_code = False

    def handle_starttag(self, tag, attrs):
        if tag in DROP_TAGS:
            self._skip += 1
        if tag in BLOCK_TAGS:
            self.parts.append("\n")
        if tag == "code":
            self._in_code = True

    def handle_endtag(self, tag):
        if tag in DROP_TAGS and self._skip:
            self._skip -= 1
        if tag in BLOCK_TAGS:
            self.parts.append("\n")
        if tag == "code":
            self._in_code = False

    def handle_data(self, data):
        if self._skip:
            return
        self.parts.append(data)

    def text(self):
        return "".join(self.parts)


def _extract_with_lxml(html: str) -> tuple[str, str]:
    from lxml import html as lxml_html

    doc = lxml_html.fromstring(html)
    title = ""
    try:
        t = doc.xpath("//title/text()")
        title = t[0].strip() if t else ""
    except Exception:
        pass
    for bad in doc.xpath("//script|//style|//nav|//footer|//header|"
                         "//noscript|//iframe|//svg|//form|//button"):
        bad.getparent().remove(bad)
    # 优先找语义容器
    candidates = []
    for xp in (
        "//article", "//*[@id='content']", "//*[contains(@class,'post-content')]",
        "//*[contains(@class,'article-content')]", "//*[contains(@class,'rich_media_content')]",
        "//*[contains(@class,'note-content')]", "//*[contains(@class,'Post-RichText')]",
        "//*[contains(@class,'detail-content')]", "//main",
    ):
        try:
            nodes = doc.xpath(xp)
        except Exception:
            continue
        for n in nodes:
            txt = "\n".join(n.itertext())
            if len(txt.strip()) > 300:
                candidates.append(txt)
    if candidates:
        body = max(candidates, key=len)
    else:
        body = "\n".join(doc.itertext())
    return title, body


def html_to_text(html: str) -> tuple[str, str]:
    """返回 (title, body)。优先 lxml，失败退回标准库。"""
    try:
        return _extract_with_lxml(html)
    except Exception:
        p = _TextExtractor()
        try:
            p.feed(html)
        except Exception:
            pass
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
        title = re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
        return title, p.text()


def clean_text(text: str) -> str:
    text = text.replace("\u00a0", " ").replace("\u200b", "")
    text = re.sub(r"[ \t]+", " ", text)
    lines = [ln.strip() for ln in text.split("\n")]
    out, blank = [], 0
    for ln in lines:
        if not ln:
            blank += 1
            if blank > 1:
                continue
        else:
            blank = 0
        out.append(ln)
    text = "\n".join(out).strip()
    for pat in UI_NOISE_RES:
        text = re.sub(pat, "", text)
    # 在「最早出现的强页脚标记」处截断：这些词只会出现在正文结束之后
    idxs = [i for i in (text.find(m) for m in NOISE_MARKERS) if i > 300]
    if idxs:
        text = text[:min(idxs)]
    return text.strip()


_OPENERS = ("【", "[", "（", "(", "《", '"', "'", "“")


GENERIC_TITLES = {"脉脉", "小红书", "知乎", "牛客网", "牛客", "腾讯云社区",
                 "腾讯云", "CSDN", "掘金", "博客园", "微信公众号", "思否", ""}
NAV_TOKENS = {"关注", "推荐", "热榜", "职言", "短剧", "首页", "消息", "社区",
              "招聘", "企业号", "商业服务", "品牌号", "好友", "同事圈", "返回",
              "打开用户菜单", "切换深色模式", "我", "新", "看点评", "理财",
              "情感", "更多", "取消", "发送", "分享", "评论", "点赞", "收藏"}


def _is_nav_line(line: str) -> bool:
    toks = [t for t in re.split(r"[\s|·,，]+", line) if t]
    if len(toks) < 3:
        return False
    hit = sum(1 for t in toks if t in NAV_TOKENS)
    return hit / len(toks) >= 0.6


def derive_title_from_body(body: str) -> str:
    """站点标题只给站名时（脉脉等），从正文里推导真实标题。"""
    for ln in (body or "").splitlines():
        t = ln.strip()
        if not (8 <= len(t) <= 90):
            continue
        if _is_nav_line(t):
            continue
        if re.search(r"ICP|营业执照|版权|举报|版权所有", t):
            continue
        if re.search(r"^\d{1,2}-\d{1,2}\s*[·|]|^\d{4}-\d{2}-\d{2}", t):
            continue
        if re.match(r"^[\w\u4e00-\u9fa5]{1,12}$", t):   # 作者名
            continue
        return t if len(t) <= 46 else t[:45].rstrip() + "…"
    return ""


def strip_before_title(body: str, title: str) -> str:
    """砍掉正文中标题之前的作者栏/导航噪声。"""
    if not body or not title:
        return body
    probe = re.sub(r"[\s\W_]+", "", title)[:14]
    if len(probe) < 6:
        return body
    flat = re.sub(r"[\s\W_]+", "", body)
    idx = flat.find(probe)
    if idx <= 0:
        return body
    # 把 flat 的偏移映射回原文
    seen = 0
    for i, ch in enumerate(body):
        if re.sub(r"[\s\W_]+", "", ch):
            seen += 1
        if seen == idx + 1:
            start = i
            while start > 0 and body[start - 1] in _OPENERS:
                start -= 1
            return body[start:].lstrip("\n ")
    return body


def strip_site_suffix(title: str) -> str:
    return re.split(r"\s*[_\-|]\s*(牛客网|小红书|知乎|腾讯云|CSDN|掘金)\s*$", title)[0].strip()


# --------------------------------------------------------------------------
# 抓取
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# agent-browser 统一抓取层（唯一抓取后端）
# --------------------------------------------------------------------------
AB_BIN = "agent-browser"

# 在页面内执行的抽取脚本：优先取「正文容器」，退化到全文块级文本
EXTRACT_JS = r"""
(()=>{
  const BLOCK=new Set(['P','DIV','SECTION','ARTICLE','LI','TR','H1','H2','H3','H4',
                       'H5','H6','BLOCKQUOTE','PRE','BR','TABLE','UL','OL','DD','DT']);
  const norm=(s)=>s.replace(/[ \t\u00a0]+/g,' ').replace(/\n[ ]*/g,'\n')
                     .replace(/\n{3,}/g,'\n\n').trim();
  const walk=(n,out)=>{
    for(const c of n.childNodes){
      if(c.nodeType===3){const t=c.textContent;if(t&&t.trim())out.push(t.trim());}
      else if(c.nodeType===1){
        const tag=c.tagName;
        if(tag==='SCRIPT'||tag==='STYLE'||tag==='NOSCRIPT'||tag==='SVG'||
           tag==='IFRAME'||tag==='PATH'||tag==='CANVAS') continue;
        const b=BLOCK.has(tag);
        if(b) out.push('\n');
        walk(c,out);
        if(b) out.push('\n');
      }
    }
  };
  const textOf=(root)=>{const out=[];walk(root,out);return norm(out.join(' '));};
  const FULL=textOf(document.body);
  const sels=['.post-content','[class*=post-content]','[class*=article-content]',
              '[class*=RichText]','.Post-RichText','[class*=note-content]',
              '[class*=detail-content]','article','main'];
  let best='',bl=0;
  for(const s of sels){
    for(const e of document.querySelectorAll(s)){
      const t=textOf(e);
      if(t.length>bl){bl=t.length;best=t;}
    }
  }
  if(bl>=400 && bl>=FULL.length*0.25) return best;
  return FULL;
})()
"""

# 小红书图文笔记：正文在图里，需要截图后交给视觉识别
VISION_PLATFORMS = {"小红书"}


def _unwrap_eval(out: str) -> str:
    """agent-browser eval 输出是 JSON 字符串，解包。"""
    t = (out or "").strip()
    if t.startswith('"'):
        try:
            return json.loads(t)
        except Exception:
            return t.strip('"')
    return t


class Browser:
    """单 session 复用：open → wait → eval，一条链路覆盖所有平台。"""

    def __init__(self, session: str = "mianjing", state: str | None = None):
        self.session = session
        self.state = state
        self._started = False

    def _run(self, *args, max_output: int = 400000, timeout: int = 240):
        cmd = [AB_BIN, "--session", self.session,
               "--max-output", str(max_output), *[str(a) for a in args]]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            return r.stdout or "", r.stderr or "", r.returncode
        except subprocess.TimeoutExpired:
            return "", "timeout", -1
        except FileNotFoundError:
            return "", "agent-browser not installed", -2

    def _reset_daemon(self):
        """daemon 卡死时自愈：清掉所有会话再重来。"""
        try:
            subprocess.run([AB_BIN, "close", "--all"],
                           capture_output=True, text=True, timeout=60)
        except Exception:  # noqa: BLE001
            pass

    def start(self) -> str | None:
        err = ""
        for attempt in range(3):
            out, e, rc = self._run("open")
            if rc == 0:
                break
            err = (e or out).strip()
            if attempt < 2:
                print(f"[fetch] 浏览器启动异常，重置 daemon 后重试({attempt + 1}/2)",
                      file=sys.stderr)
                self._reset_daemon()
                time.sleep(3)
        else:
            return f"启动浏览器失败: {err[:160]}"
        if self.state:
            _o, e, r = self._run("state", "load", self.state)
            if r != 0:
                return f"载入登录态失败: {e.strip()[:120]}"
        self._started = True
        return None

    def goto(self, url: str, wait_ms: int = 1200) -> tuple[str, str | None]:
        out, err, rc = self._run("open", url)
        if rc != 0:
            return "", f"open 失败: {err.strip()[:100]}"
        if wait_ms:
            self._run("wait", str(wait_ms))
        return out, None

    def title(self) -> str:
        out, _e, _r = self._run("eval", "document.title")
        return _unwrap_eval(out)

    def extract(self) -> str:
        out, _e, _r = self._run("eval", EXTRACT_JS)
        return _unwrap_eval(out)

    def screenshot(self, path: str) -> bool:
        _o, _e, rc = self._run("screenshot", path)
        return rc == 0 and Path(path).exists()

    def close(self):
        self._run("close", timeout=60)


def _title_from_open(out: str) -> str:
    for line in (out or "").splitlines():
        s = line.strip()
        if s and not s.startswith(("✓", "[agent-browser]", "http")):
            return s
    return ""


# --------------------------------------------------------------------------
# 时间 / 公司 / 手撕题 抽取
# --------------------------------------------------------------------------
def _norm_date(s: str) -> str | None:
    m = re.search(r"(20\d{2})[-/年.](\d{1,2})[-/月.](\d{1,2})", s or "")
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        return None
    return f"{y:04d}-{mo:02d}-{d:02d}"


def date_from_html(html: str) -> str | None:
    """从原始 HTML 的元信息取发布日期，比正文启发式可靠得多。"""
    if not html:
        return None
    # 1) 牛客作者栏：<span class="time-text">2025-12-20 09:20</span>
    m = re.search(r'class="time-text"[^>]*>\s*(20\d{2}-\d{2}-\d{2})', html)
    if m:
        return _norm_date(m.group(1))
    # 2) 各种 meta 时间字段
    for tag in re.finditer(r"<meta[^>]+>", html, re.I):
        t = tag.group(0)
        if re.search(r"published_time|publish_date|pubdate|release_date|"
                     r"datePublished|article:modified", t, re.I):
            d = _norm_date(t)
            if d:
                return d
    # 3) <time datetime="...">
    m = re.search(r'<time[^>]+datetime=["\']([^"\']+)', html)
    if m:
        d = _norm_date(m.group(1))
        if d:
            return d
    # 4) JSON-LD / 内联 JSON
    m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', html)
    if m:
        d = _norm_date(m.group(1))
        if d:
            return d
    # 5) 注意：页面里的 createdAt/createTime 常混入侧栏「相关推荐」，
    #    常混入侧栏推荐导致串帖，宁可返回 None 交给人判断。
    return None


def parse_publish_date(text: str, now: datetime | None = None) -> str | None:
    """从正文头部窗口兜底抽日期。找不到就返回 None，宁缺毋错。"""
    now = now or datetime.now()
    head = text[:800]
    # 0) 面经里显式写的面试时间，比发帖时间更有价值
    m = re.search(r"面试时间[:：]?\s*(20\d{2})[/\-年](\d{1,2})[/\-月](\d{1,2})", head)
    if m:
        return _norm_date(m.group(0).split("：")[-1])
    # 1) 完整年月日
    d = _norm_date(head)
    if d:
        return d
    # 2) 相对日期必须带时间，避免正文里「今天直接把…」这类误判
    if re.search(r"(今天|昨天|前天)\s*\d{1,2}:\d{2}", head):
        for word, delta in (("前天", 2), ("昨天", 1), ("今天", 0)):
            if re.search(word + r"\s*\d{1,2}:\d{2}", head):
                return (now - timedelta(days=delta)).strftime("%Y-%m-%d")
    # 2.5) MM-DD · 城市（脉脉发帖时间形态：10-13 · 北京）
    m = re.search(r"(?<!\d)(\d{1,2})[-/](\d{1,2})\s*[·|]\s*[\u4e00-\u9fa5]{2,6}", head)
    if m:
        mo, d2 = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12 and 1 <= d2 <= 31:
            year = now.year
            try:
                cand = datetime(year, mo, d2)
                if cand > now + timedelta(days=1):
                    year -= 1
            except ValueError:
                year = now.year
            return f"{year:04d}-{mo:02d}-{d2:02d}"

    # 3) MM-DD HH:MM，排除「发布于 01-07 14:28」这类评论时间
    for m in re.finditer(r"(?<!\d)(\d{1,2})[-/](\d{1,2})\s+(\d{1,2}:\d{2})", head):
        before = head[max(0, m.start() - 8): m.start()]
        if "发布于" in before or "回复" in before:
            continue
        mo, d2 = int(m.group(1)), int(m.group(2))
        if not (1 <= mo <= 12 and 1 <= d2 <= 31):
            continue
        year = now.year
        try:
            cand = datetime(year, mo, d2)
            if cand > now + timedelta(days=1):
                year -= 1
        except ValueError:
            continue
        return f"{year:04d}-{mo:02d}-{d2:02d}"
    return None


COMPANIES = [
    "字节", "字节跳动", "抖音", "飞书", "TikTok", "腾讯", "微信", "阿里", "阿里巴巴",
    "淘天", "蚂蚁", "支付宝", "百度", "美团", "快手", "小红书", "拼多多", "京东",
    "滴滴", "网易", "华为", "小米", "携程", "虾皮", "Shopee", "Shein", "SHEIN",
    "月之暗面", "Moonshot", "智谱", "MiniMax", "百川", "零一万物", "阶跃星辰",
    "DeepSeek", "深度求索", "商汤", "旷视", "科大讯飞", "讯飞", "作业帮", "猿辅导",
    "B站", "bilibili", "哔哩哔哩", "滴滴出行", "蔚来", "理想", "小鹏", "得物",
    "米哈游", "便利蜂", "boss直聘", "BOSS直聘", "58同城", "58", "去哪儿", "唯品会",
    "荣耀", "OPPO", "vivo", "中兴", "联想", "微软", "Apple", "苹果", "英伟达", "NVIDIA",
    "大疆", "奇安信", "绿盟", "深信服", "平安", "招银", "建信", "中国人寿",
]


def extract_company(title: str, text: str) -> list[str]:
    """抽公司。优先显式标注 > 标题 > 正文中最早出现，最多 2 个。"""
    # 1) 「面试公司：X」这类显式字段最可靠
    m = re.search(r"面试公司[:：]\s*([^\n｜|，,]{2,12})", text or "")
    if m:
        cand = m.group(1).strip()
        for c in COMPANIES:
            if c in cand:
                return [c]

    def _pick(blob: str):
        hits = [c for c in COMPANIES if c in blob]
        uniq = sorted(set(hits), key=len, reverse=True)
        kept = []
        for c in uniq:
            if not any(c != k and c in k for k in kept):
                kept.append(c)
        return kept

    # 2) 标题命中最可信
    from_title = _pick(title or "")
    if from_title:
        return from_title[:2]
    # 3) 正文中最早出现的公司（group by 首次位置，避免「相关推荐」里的无关公司）
    body = (text or "")[:3000]
    pos = [(body.find(c), c) for c in COMPANIES if c in body]
    if not pos:
        return []
    pos.sort()
    first = pos[0][1]
    out = [c for c in COMPANIES if c in first or first in c]
    out = sorted(set(out), key=len, reverse=True)[:1]
    # 补一个同段落内的次公司（如「字节 飞书」）
    window = body[max(0, pos[0][0] - 60): pos[0][0] + 60]
    for c in _pick(window):
        if c not in out:
            out.append(c)
    return out[:2]


ROUND_WORDS = ["一面", "二面", "三面", "四面", "终面", "HR面", "hr面", "leader面",
               "Leader面", "主管面", "交叉面", "加面", "技术面", "群面", "笔试"]


def extract_rounds(text: str) -> list[str]:
    found = []
    for w in ROUND_WORDS:
        if w in text:
            found.append(w.replace("hr面", "HR面"))
    return sorted(set(found), key=ROUND_WORDS.index)


CODE_PATTERNS = [
    (r"leetcode\s*[#\-]?\s*(\d{1,4})\s*[.、:：]?\s*([^\n，。；]{0,20})", re.I),
    (r"\blc\s*[#\-]?\s*(\d{1,4})\b", re.I),
    (r"力扣\s*[#\-]?\s*(\d{1,4})\s*[.、:：]?\s*([^\n，。；]{0,20})", 0),
    (r"第\s*(\d{1,4})\s*题\s*[.、:：]?\s*([^\n，。；]{0,20})", 0),
]


def extract_code_questions(text: str) -> list[str]:
    out = []
    for pat, flags in CODE_PATTERNS:
        for m in re.finditer(pat, text, flags):
            num = m.group(1)
            extra = ""
            if m.lastindex and m.lastindex >= 2:
                extra = (m.group(2) or "").strip(" .、:：")
                if len(extra) > 12 or re.search(r"没|答|不会|不会做", extra):
                    extra = ""
            # 过滤明显不是题号的情况（年份、日期片段）
            if len(num) == 4 and num.startswith("20"):
                continue
            out.append(f"LC{num}" + (f"({extra})" if extra and not extra.isdigit() else ""))
    for m in re.finditer(r"手撕[:：]\s*([^\n，。；]{2,24})", text):
        name = re.sub(r"^[\d\s.、:：)）]+", "", m.group(1).strip())
        if name:
            out.append("手撕:" + name)
    seen, res = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            res.append(x)
    return res[:12]


# --------------------------------------------------------------------------
# 考点分类
# --------------------------------------------------------------------------
TAXONOMY = {
    "项目拷打": ["项目拷打", "拷打", "简历", "你负责", "为什么这么设计", "难点",
             "亮点", "重新做一遍", "贡献", "分工", "项目整体架构"],
    "Agent架构": ["ReAct", "Agent 和", "Agent和", "Workflow", "workflow", "多 Agent",
              "多Agent", "子 Agent", "中心调度", "路由", "Harness", "harness",
              "LangGraph", "LangChain", "LlamaIndex", "终止条件", "死循环", "Agent Loop"],
    "上下文与记忆": ["上下文", "token", "Token", "记忆", "压缩", "摘要", "上下文窗口",
               "token 预算", "长期记忆", "短期记忆", "召回历史", "上下文管理"],
    "工具调用MCP-Skill": ["MCP", "Skill", "skill", "Function Calling", "工具调用",
                      "tool", "Tool", "schema", "参数校验", "progressive", "工具变多"],
    "RAG": ["RAG", "rag", "向量", "embedding", "Embedding", "rerank", "Rerank",
            "切片", "chunk", "Milvus", "FAISS", "向量库", "知识库", "召回率", "BM25",
            "检索"],
    "模型基础": ["Transformer", "Attention", "注意力", "LoRA", "KV cache", "kv cache",
             "SFT", "DPO", "PPO", "GRPO", "微调", "预训练", "归一化", "位置编码"],
    "幻觉与评测": ["幻觉", "评测集", "benchmark", "Benchmark", "bad case", "Bad case",
              "groundedness", "忠实度", "评测", "拒答"],
    "工程与性能": ["并发", "延迟", "吞吐", "GPU", "显存", "资源调度", "分布式锁",
              "消息队列", "限流", "熔断", "缓存策略", "索引优化", "高并发",
              "多线程", "多进程", "性能优化", "超时", "重试"],
    "AI-Coding": ["Claude Code", "Codex", "Cursor", "AI coding", "AI Coding",
                  "copilot", "SDD", "AI 辅助"],
    "业务与产品": ["业务价值", "业务痛点", "用户群体", "上线了吗", "规模多大", "价值观",
              "审核标准", "降本", "提效", "业务方", "需求方", "商业化"],
    "操作系统与并发": ["进程", "线程", "死锁", "内存管理", "虚拟内存", "页表", "调度算法",
                "原子操作", "互斥", "信号量", "自旋锁", "IPC", "进程间通信", "系统调用",
                "冯诺依曼", "线程池", "上下文切换", "页置换", "belady"],
    "C++/语言基础": ["C++", "虚函数", "虚函数表", "纯虚函数", "多态", "继承", "模板", "智能指针",
                "移动语义", "右值", "malloc", "new/delete", "引用和指针", "stl", "STL",
                "构造函数", "析构函数", "友元", "内存布局", "深拷贝", "浅拷贝",
                "String 为什么不可变", "equals", "hashCode", "重写", "重载",
                "泛型", "HashMap", "ArrayList", "集合", "final", "static"],
    "计算机网络": ["TCP", "tcp", "UDP", "HTTP", "https", "HTTPS", "三次握手", "四次挥手",
              "网络分层", "socket", "拥塞", "IP ", "路由表", "DNS"],
    "音视频与图像": ["YUV", "编解码", "H.264", "H264", "码率", "帧率", "播放器", "渲染管线",
                "图像处理", "ISP", "DMA", "相机", "图像质量", "曝光", "白平衡", "对焦",
                "音频", "音视频", "美颜", "滤镜", "降噪"],
    "嵌入式与驱动": ["驱动", "内核", "设备树", "总线", "寄存器", "HAL", "功耗", "中断处理",
                "字符设备", "Linux 内核", "linux 内核", "内核态", "用户态"],
    "三维重建与视觉": ["3dgs", "3DGS", "高斯球", "lidar", "点云", "SLAM", "三维重建", "重建",
                "occupancy", "occ", "NeRF", "nerf", "相机标定", "位姿"],
    "数据库与缓存": ["MySQL", "mysql", "InnoDB", "innodb", "索引", "B+树", "事务", "MVCC",
                "脏读", "幻读", "分库分表", "Redis", "redis", "缓存", "分布式锁",
                "大表", "慢查询", "连接池", "持久化", "主从"],
    "前端基础": ["JavaScript", "javascript", "JS ", "this 的指向", "原型", "原型链", "闭包",
              "Promise", "防抖", "节流", "深浅拷贝", "深拷贝", "浅拷贝", "事件循环",
              "React", "Vue", "虚拟DOM", "跨域", "CSS", "浏览器", "==", "===", "new 操作符"],
    "系统设计与场景题": ["场景题", "高并发", "限流", "降级", "兜底", "幂等", "削峰", "熔断",
                  "重试", "消息队列", "分布式", "架构设计", "竞态", "1000w", "容灾"],
    "手撕代码": ["手撕", "算法题", "代码题", "写代码", "leetcode", "LeetCode"],
    "反问": ["反问"],
}


def classify(text: str) -> list[str]:
    hits = []
    for cat, kws in TAXONOMY.items():
        score = sum(1 for k in kws if k in text)
        if score >= 2 or (cat == "反问" and score >= 1):
            hits.append(cat)
    return hits


# --------------------------------------------------------------------------
# 可信度评分（剔除营销/引流/攒题稿）
# --------------------------------------------------------------------------
# (正则, 权重, 原因)
NEGATIVE_RULES = [
    (r"含完整答案|附答案|附详细答案|答案思路", -18, "题库稿：标题主打答案"),
    (r"查看\s*\d+\s*道真题|查看真题和解析|真题和解析", -15, "牛客付费/课程组件引流"),
    (r"公众号|加微信|扫码|加群|私信|知识星球|训练营|简历辅导|付费|咨询我|内推码|投递链接", -22, "引流/变现内容"),
    (r"关注我|点赞收藏|收藏不迷路|持续更新|欢迎\s*Star|点个赞", -8, "涨粉导向"),
    (r"一文讲清|一篇讲透|超全整理|吐血整理|最全|史上最全|全攻略|必备|必问|速成|秒懂", -14, "SEO/营销标题"),
    (r"面经汇总|面经合集|题目汇总|面试宝典", -6, "二手汇总而非亲历"),
    (r"我是.{0,8}(培训|讲师|教练)|辅导过|学员", -20, "教学/招生文"),
]
POSITIVE_RULES = [
    (r"(20\d{2}[-/年])?\d{1,2}[-/月]\d{1,2}.*?(面试|面)", 12, "有明确面试时间"),
    (r"一面|二面|三面|终面|HR面|leader面|主管面", 14, "标明面试轮次"),
    (r"面试官|问了|追问|反问", 12, "有面试现场细节"),
    (r"\d{2,3}\s*(min|分钟)", 6, "标明时长"),
    (r"挂了|凉了|泡池子|已OC|OC了|offer|意向书|人品", 10, "有真实结果/情绪"),
    (r"手撕|算法题|写代码", 8, "含手撕题"),
    (r"我(的)?项目|简历上|实习", 8, "涉及本人经历"),
    (r"自我介绍", 6, "含自我介绍环节"),
]


def score_credibility(title: str, text: str, penalty_short: bool = True) -> dict:
    blob = (title or "") + "\n" + (text or "")
    score = 45
    reasons = []
    for pat, w, why in NEGATIVE_RULES:
        if re.search(pat, blob, re.I):
            score += w
            reasons.append(f"-{abs(w)} {why}")
    for pat, w, why in POSITIVE_RULES:
        if re.search(pat, blob, re.I):
            score += w
            reasons.append(f"+{w} {why}")
    # 正文过短才降级，但「短」不等于抓取失败：能数出 3 行以上题号的短贴是正常精简面经
    n = len(text or "")
    q_lines = len(re.findall(r"(?m)^\s*(?:\d{1,2}\s*[.、)）]|[?？])", text or ""))
    if n < 400 and penalty_short and q_lines < 3:
        score -= 20
        reasons.append("-20 正文过短且无题号(疑似登录墙/抓取失败)")
    score = max(0, min(100, score))
    if score >= 70:
        tier = "A"
    elif score >= 50:
        tier = "B"
    else:
        tier = "C"
    return {"credibility": score, "tier": tier, "score_reasons": reasons}


# --------------------------------------------------------------------------
# fetch
# --------------------------------------------------------------------------
MIN_BODY = 250  # 低于此长度视为未取到正文（登录墙/风控/图文笔记）

WAIT_BY_PLATFORM = {"小红书": 4500, "脉脉": 3000}


def collect_one(url: str, browser: "Browser", shot_dir: str | None = None) -> dict:
    platform = detect_platform(url)
    rec = {
        "url": url, "platform": platform, "title": "", "body": "",
        "published": None, "company": [], "rounds": [], "topics": [],
        "code_questions": [], "fetched_by": f"agent-browser:{browser.session}",
        "date_hint": None, "needs_vision": False, "screenshot": None, "error": None,
    }
    wait_ms = WAIT_BY_PLATFORM.get(platform, 1200)
    open_out, err = browser.goto(url, wait_ms=wait_ms)
    if err:
        rec["error"] = err
        return rec

    title = strip_site_suffix(clean_text(_title_from_open(open_out) or browser.title()))
    txt = browser.extract()
    body = clean_text(txt)
    if title.strip() in GENERIC_TITLES or len(title.strip()) < 4:
        title = derive_title_from_body(body) or title
    # 日期常紧贴在作者栏（标题之前），必须在裁剪前留一份头部
    date_head = body[:1200]
    body = clean_text(strip_before_title(body, title))

    rec["title"] = title
    rec["body"] = body

    # 图文笔记：正文在图里 → 截图交给视觉识别
    if platform in VISION_PLATFORMS and len(body) < MIN_BODY + 200:
        if shot_dir:
            Path(shot_dir).mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^\w.-]", "_", url.split("/")[-1].split("?")[0])[:40]
            path = str(Path(shot_dir) / f"{platform}_{safe}.png")
            if browser.screenshot(path):
                rec["screenshot"] = path
                rec["needs_vision"] = True
                rec["error"] = "图文笔记：正文需视觉识别截图"

    if len(body) < MIN_BODY and not rec["needs_vision"]:
        rec["error"] = f"正文过短({len(body)}字符)，疑似登录墙/风控"

    if rec["body"]:
        rec["published"] = (_norm_date(rec["title"] or "")
                            or parse_publish_date(date_head + "\n" + rec["title"])
                            or parse_publish_date(rec["body"][:600]))
        rec["company"] = extract_company(rec["title"], rec["body"])
        rec["rounds"] = extract_rounds(rec["title"]) or extract_rounds(rec["body"][:600])
        rec["topics"] = classify(rec["body"])
        rec["code_questions"] = extract_code_questions(rec["body"])
    if rec["needs_vision"]:
        rec.update({"credibility": None, "tier": "V", "score_reasons": []})
    else:
        rec.update(score_credibility(rec["title"], rec["body"]))
    return rec




def _title_key(t: str) -> str:
    return re.sub(r"[\s\W_]+", "", (t or "")).lower()


def _shingles(text: str, k: int = 4) -> set:
    t = re.sub(r"[\s\W_]+", "", text or "")
    return {t[i:i + k] for i in range(0, max(0, len(t) - k), 3)}


def dedupe(records: list[dict]) -> list[dict]:
    seen_titles, kept = {}, []
    kept_shingles = []
    for r in records:
        # 图文笔记的壳文本彼此雷同，不能参与相似度去重（否则会被互删）
        if r.get("needs_vision"):
            kept.append(r)
            kept_shingles.append(None)
            continue
        raw_title = (r.get("title") or "").strip()
        key = _title_key(raw_title)
        if raw_title in GENERIC_TITLES or len(key) < 6:
            key = ""          # 站名/过短标题不可作为去重依据
        if key and key in seen_titles:
            kept[seen_titles[key]]["dup_urls"] = kept[seen_titles[key]].get(
                "dup_urls", []) + [r["url"]]
            continue
        sh = _shingles(r.get("body", ""))
        dup = False
        if len(sh) > 40:
            for i, ks in enumerate(kept_shingles):
                if not ks:
                    continue
                j = len(sh & ks) / len(sh | ks)
                if j > 0.72:
                    kept[i]["dup_urls"] = kept[i].get("dup_urls", []) + [r["url"]]
                    dup = True
                    break
        if dup:
            continue
        if key:
            seen_titles[key] = len(kept)
        kept.append(r)
        kept_shingles.append(sh)
    return kept


def cmd_fetch(args):
    urls = [ln.strip() for ln in Path(args.urls).read_text(encoding="utf-8").splitlines()]
    urls = [u for u in dict.fromkeys(urls) if u and not u.startswith("#")]
    print(f"[fetch] {len(urls)} 个 URL，后端=agent-browser session={args.session}",
          file=sys.stderr)
    if args.state:
        print(f"[fetch] 登录态: {args.state}", file=sys.stderr)

    browser = Browser(session=args.session, state=args.state)
    err = browser.start()
    if err:
        print(f"[fetch] {err}", file=sys.stderr)
        print("[fetch] 请先运行: python3 chrome_cookies.py dump --out <state.json>",
              file=sys.stderr)
        sys.exit(2)

    records = []
    try:
        for i, u in enumerate(urls, 1):
            r = collect_one(u, browser, shot_dir=args.shot_dir)
            flag = "OK  " if (r["body"] and not r["error"]) else (
                "IMG " if r["needs_vision"] else "FAIL")
            print(f"  [{i}/{len(urls)}] {flag} {r['platform']:6s} "
                  f"len={len(r['body']):5d} {u[:66]}", file=sys.stderr)
            if r["error"] and not r["needs_vision"]:
                print(f"         └─ {r['error']}", file=sys.stderr)
            records.append(r)
    finally:
        browser.close()

    before = len(records)
    records = dedupe(records)
    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(records), "deduped": before - len(records),
        "records": records,
    }
    Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                              encoding="utf-8")
    print(f"[fetch] 写入 {args.out}（去重 {payload['deduped']} 条）", file=sys.stderr)


# --------------------------------------------------------------------------
# report
# --------------------------------------------------------------------------
def _within_window(pub: str | None, months: int, now: datetime) -> bool:
    if not pub:
        return True  # 无法判定日期时保留，单独标注
    try:
        d = datetime.strptime(pub, "%Y-%m-%d")
    except ValueError:
        return True
    cutoff = now - timedelta(days=int(months * 30.4))
    return d >= cutoff


def cmd_report(args):
    data = json.loads(Path(args.inp).read_text(encoding="utf-8"))
    recs = data["records"]
    now = datetime.now()
    kept, dropped_time, failed = [], [], []
    for r in recs:
        if r.get("needs_vision"):      # 图文笔记单独成节，不算抓取失败
            kept.append(r)
            continue
        if not r.get("body") or r.get("error"):
            failed.append(r)
            continue
        if not _within_window(r.get("published"), args.months, now):
            dropped_time.append(r)
            continue
        kept.append(r)

    vision = [r for r in kept if r.get("tier") == "V"]
    scored = [r for r in kept if r.get("tier") != "V" and r.get("credibility") is not None]
    good = [r for r in scored if r["tier"] in ("A", "B")
            and r["credibility"] >= args.min_score]
    poor = [r for r in scored if r not in good]
    good.sort(key=lambda r: (r["tier"], -r["credibility"]))

    L = []
    A = L.append
    A(f"# 面经汇总：{args.position or '（未指定岗位）'}")
    A("")
    A(f"> 采集时间：{data.get('generated_at')}　|　时间窗口：近 {args.months} 个月"
      f"（{now.strftime('%Y-%m-%d')} 往前）　|　生成器：mianjing-hunter")
    A("")
    A("## 一、概览")
    A("")
    plats = {}
    for r in recs:
        plats[r["platform"]] = plats.get(r["platform"], 0) + 1
    A(f"- 候选 URL：**{len(recs)}**　抓取成功：**{len(kept) + len(dropped_time)}**"
      f"　窗口内：**{len(kept)}**　剔除（过期）：{len(dropped_time)}　抓取失败：{len(failed)}")
    A(f"- 可信面经（A/B 且分数 ≥ {args.min_score}）：**{len(good)}**　"
      f"低可信（营销/题库/引流）：{len(poor)}")
    if vision:
        A(f"- 图文笔记（正文在图里，需视觉识别）：**{len(vision)}**")
    A(f"- 平台分布：" + "、".join(f"{k} {v}" for k, v in
                              sorted(plats.items(), key=lambda x: -x[1])))
    A("")
    if good:
        A("## 二、可信面经（逐篇要点）")
        A("")
        cur = None
        for r in good:
            comp = "/".join(r["company"]) or "未标注"
            if comp != cur:
                cur = comp
                A(f"### {comp}")
                A("")
            tag = "　".join(x for x in [
                r.get("published") or "日期未知",
                "/".join(r.get("rounds", [])) or "轮次未标",
                f"{r['tier']}级({r['credibility']})",
                r["platform"],
            ] if x)
            A(f"- **{r['title'] or '(无标题)'}**　·　{tag}")
            A(f"  - 链接：{r['url']}")
            if r.get("topics"):
                A(f"  - 考点：{'、'.join(r['topics'])}")
            if r.get("code_questions"):
                A(f"  - 手撕：{'、'.join(r['code_questions'])}")
            snippet = " ".join(r["body"].split())[:260]
            A(f"  - 摘要：{snippet}…")
            A("")

    # 考点频次
    A("## 三、高频考点排行")
    A("")
    freq = {}
    for r in good:
        for t in r.get("topics", []):
            freq[t] = freq.get(t, 0) + 1
    if freq:
        A("| 考点 | 命中篇数 | 占可信面经比例 | 强度 |")
        A("| - | - | - | - |")
        for t, c in sorted(freq.items(), key=lambda x: -x[1]):
            pct = c / max(1, len(good)) * 100
            bar = "█" * max(1, round(pct / 10))
            A(f"| {t} | {c} | {pct:.0f}% | {bar} |")
    else:
        A("_（无可归类考点）_")
    A("")

    # 手撕题
    A("## 四、手撕代码题清单")
    A("")
    cq = {}
    for r in good:
        for q in r.get("code_questions", []):
            cq.setdefault(q, []).append(r["title"][:30])
    if cq:
        for q, titles in sorted(cq.items(), key=lambda x: -len(x[1])):
            A(f"- `{q}`　出现 {len(titles)} 次")
    else:
        A("_（本批面经未提取到明确手撕题号）_")
    A("")

    # 图文笔记
    if vision:
        A("## 四·五、图文笔记（需视觉识别）")
        A("")
        A("小红书等平台的正文常放在图片里，需对截图做视觉识别或人工打开：")
        A("")
        for r in vision:
            A(f"- **{r['title'] or '(无标题)'}**　·　{r['platform']}")
            A(f"  - 链接：{r['url']}")
            if r.get("screenshot"):
                A(f"  - 截图：`{r['screenshot']}`")
        A("")

    # 剔除
    A("## 五、已剔除的低可信度内容")
    A("")
    if poor:
        A("| 分数 | 标题 | 平台 | 判定依据 |")
        A("| - | - | - | - |")
        for r in sorted(poor, key=lambda x: x["credibility"]):
            why = "；".join(r.get("score_reasons", [])[:3]) or "无"
            A(f"| {r['credibility']} | {(r['title'] or '(无标题)')[:42]} | "
              f"{r['platform']} | {why[:70]} |")
    else:
        A("_（无）_")
    A("")

    # 失败清单
    if failed:
        A("## 六、抓取失败（需浏览器兜底或人工打开）")
        A("")
        for r in failed:
            A(f"- {r['url']}　（{r['platform']}）原因：{r.get('error')}")
        A("")

    Path(args.out).write_text("\n".join(L), encoding="utf-8")
    print(f"[report] 写入 {args.out}：可信 {len(good)} 篇 / 剔除 {len(poor)} 篇"
          f" / 失败 {len(failed)} 个", file=sys.stderr)


def cmd_selfcheck(_args):
    ok = True
    print("== mianjing-hunter 自检 ==")
    for name in ("agent-browser",):
        r = subprocess.run(["which", name], capture_output=True, text=True)
        if r.returncode == 0:
            print(f"[OK] {name}: {r.stdout.strip()}")
        else:
            print(f"[FAIL] 未找到 {name}（唯一抓取后端，必须安装）")
            ok = False
    # Chrome cookie 能力
    cc = Path(__file__).with_name("chrome_cookies.py")
    if cc.exists():
        r = subprocess.run([sys.executable, str(cc), "status"],
                           capture_output=True, text=True, timeout=120)
        print(r.stdout.strip() or r.stderr.strip()[:300])
        if r.returncode != 0:
            print("[WARN] Chrome cookie 读取不可用，小红书/脉脉等登录站将无法访问")
    else:
        print("[WARN] 缺少 chrome_cookies.py")
    # 解析自测
    demo = ("<html><title>测试_牛客网</title><body><p>" + "正文内容。" * 120 +
            "</p><p>字节一面 2025-11-02 手撕 lc15</p>"
            "<p>全部评论</p><p>广告噪声不该出现</p></body></html>")
    t, b = html_to_text(demo)
    cb = clean_text(b)
    parse_ok = ("字节" in cb) and ("广告噪声" not in cb) and (len(cb) > 400)
    print(f"[{'OK' if parse_ok else 'FAIL'}] 解析自测 body_len={len(cb)} "
          f"噪声已截断={('广告噪声' not in cb)}")
    ok = ok and parse_ok
    print("== 自检完成 ==" if ok else "== 自检有失败项 ==")
    return 0 if ok else 1


def main():
    p = argparse.ArgumentParser(description="面经采集与聚合工具")
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch", help="批量抓取 URL（agent-browser 后端）")
    f.add_argument("--urls", required=True, help="URL 列表文件，每行一个")
    f.add_argument("--out", required=True, help="输出 JSON 路径")
    f.add_argument("--state", default=None,
                   help="登录态 JSON（由 chrome_cookies.py dump 生成）")
    f.add_argument("--session", default="mianjing", help="agent-browser session 名")
    f.add_argument("--shot-dir", default=None,
                   help="图文笔记截图目录（供视觉识别）")
    f.set_defaults(func=cmd_fetch)

    r = sub.add_parser("report", help="生成 Markdown 报告")
    r.add_argument("--in", dest="inp", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--months", type=int, default=24, help="时间窗口（月），默认 24")
    r.add_argument("--min-score", type=int, default=55, help="可信度阈值")
    r.add_argument("--position", default="", help="岗位名，用于报告标题")
    r.set_defaults(func=cmd_report)

    s = sub.add_parser("selfcheck", help="环境自检")
    s.set_defaults(func=cmd_selfcheck)

    args = p.parse_args()
    sys.exit(args.func(args) or 0)


if __name__ == "__main__":
    main()