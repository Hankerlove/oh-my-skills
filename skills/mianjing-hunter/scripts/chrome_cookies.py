#!/usr/bin/env python3
"""chrome_cookies.py - 从本机 Chrome 提取登录 Cookie，供 agent-browser 复用

用法:
    python3 chrome_cookies.py status                      # 各平台登录态体检
    python3 chrome_cookies.py dump --out /tmp/state.json  # 导出登录态（全部目标平台）
    python3 chrome_cookies.py dump --out s.json --domains xiaohongshu.com,maimai.cn
    python3 chrome_cookies.py login-urls                  # 打印需要登录的平台的登录链接

原理（macOS）:
    Chrome 的 Cookies 是 SQLite，值用 AES-128-CBC 加密，密钥由 Keychain 条目
    「Chrome Safe Storage」经 PBKDF2-HMAC-SHA1(salt="saltysalt", 1003 轮, 16 字节)
    派生。Chrome 130+ 的明文前会附加 32 字节 host hash，需要剥掉。

输出格式: Playwright storageState JSON，可直接喂给 `agent-browser --state <file>`
或 `agent-browser state load <file>`。
"""

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

# 目标平台：域名匹配、登录链接、判定登录的关键 cookie
PLATFORMS = [
    {
        "name": "牛客网",
        "match": ["nowcoder.com"],
        "login_url": "https://www.nowcoder.com/login",
        "keys": ["NOWCODERUID", "NOWCODERCLINETID"],
    },
    {
        "name": "小红书",
        "match": ["xiaohongshu.com"],
        "login_url": "https://www.xiaohongshu.com",
        "keys": ["web_session", "id_token"],
    },
    {
        "name": "脉脉",
        "match": ["maimai.cn"],
        "login_url": "https://maimai.cn/login",
        "keys": ["access_token", "uid", "sessionid"],
    },
]

CHROME_ROOTS = [
    Path.home() / "Library/Application Support/Google/Chrome",   # macOS
    Path.home() / ".config/google-chrome",                        # Linux
    Path.home() / ".config/chromium",
]


# --------------------------------------------------------------------------
# 密钥
# --------------------------------------------------------------------------
def get_chrome_key() -> bytes | None:
    """取 Chrome Safe Storage 口令并派生 AES 密钥。"""
    pwd = None
    if sys.platform == "darwin":
        r = subprocess.run(
            ["security", "find-generic-password", "-w",
             "-s", "Chrome Safe Storage", "-a", "Chrome"],
            capture_output=True, text=True)
        if r.returncode == 0:
            pwd = r.stdout.strip()
    elif sys.platform.startswith("linux"):
        for cmd in (["secret-tool", "lookup", "application", "chrome"],
                    ["secret-tool", "lookup", "application", "chromium"]):
            try:
                r = subprocess.run(cmd, capture_output=True, text=True)
                if r.returncode == 0 and r.stdout.strip():
                    pwd = r.stdout.strip()
                    break
            except FileNotFoundError:
                continue
        if pwd is None:
            pwd = "peanuts"  # Linux 旧版默认口令
    if not pwd:
        return None
    return hashlib.pbkdf2_hmac("sha1", pwd.encode(), b"saltysalt", 1003, 16)


IV = b" " * 16


def decrypt_value(enc: bytes, key: bytes) -> str | None:
    """解密单条 Chrome cookie 值。"""
    if not enc:
        return None
    if enc[:3] not in (b"v10", b"v11", b"v20"):
        try:
            return enc.decode("utf-8")
        except UnicodeDecodeError:
            return None
    r = subprocess.run(
        ["openssl", "enc", "-aes-128-cbc", "-d", "-nopad",
         "-K", key.hex(), "-iv", IV.hex()],
        input=enc[3:], capture_output=True)
    pt = r.stdout
    if not pt:
        return None
    pad = pt[-1]
    if 1 <= pad <= 16 and pt[-pad:] == bytes([pad]) * pad:
        pt = pt[:-pad]
    try:
        return pt.decode("utf-8")
    except UnicodeDecodeError:
        # Chrome 130+ 明文前有 32 字节 host hash
        try:
            return pt[32:].decode("utf-8")
        except UnicodeDecodeError:
            return None


# --------------------------------------------------------------------------
# Chrome 数据库
# --------------------------------------------------------------------------
def find_chrome_root() -> Path | None:
    for root in CHROME_ROOTS:
        if root.exists():
            return root
    return None


def find_profiles(root: Path) -> list[Path]:
    """返回含 Cookies 的 profile 目录，Default 优先。"""
    out = []
    d = root / "Default"
    if (d / "Cookies").exists():
        out.append(d)
    for p in sorted(root.glob("Profile *")):
        if (p / "Cookies").exists():
            out.append(p)
    return out


def read_cookies(profile: Path) -> list[dict]:
    """读某 profile 的 Cookies 表（复制一份避免锁库）。"""
    src = profile / "Cookies"
    tmp = Path(os.environ.get("TMPDIR", "/tmp")) / f"ck_{os.getpid()}_{time.time_ns()}.db"
    try:
        tmp.write_bytes(src.read_bytes())
        con = sqlite3.connect(tmp)
        rows = con.execute(
            "SELECT host_key,name,encrypted_value,path,expires_utc,"
            "is_secure,is_httponly,samesite FROM cookies").fetchall()
        con.close()
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 读取 {src} 失败: {e}", file=sys.stderr)
        return []
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass

    ss = {-1: "Lax", 0: "None", 1: "Lax", 2: "Strict"}
    out = []
    for host, name, enc, path, exp, sec, http, sm in rows:
        out.append({
            "host": host, "name": name, "_enc": enc, "path": path or "/",
            "expires_utc": exp or 0, "secure": bool(sec),
            "httpOnly": bool(http), "sameSite": ss.get(sm, "Lax"),
        })
    return out


def match_platform(host: str) -> list[dict]:
    return [p for p in PLATFORMS if any(m in host for m in p["match"])]


def has_platform(host: str) -> bool:
    return bool(match_platform(host))


# --------------------------------------------------------------------------
# 命令
# --------------------------------------------------------------------------
def cmd_status(_args):
    root = find_chrome_root()
    if not root:
        print("[FAIL] 未找到 Chrome 数据目录（macOS 应在 ~/Library/Application Support/Google/Chrome）")
        return 1
    profiles = find_profiles(root)
    if not profiles:
        print("[FAIL] 未找到任何 Chrome profile 的 Cookies 库")
        return 1
    print(f"Chrome 数据目录: {root}")
    print(f"Profile: {', '.join(p.name for p in profiles)}")

    key = get_chrome_key()
    if key is None:
        print("[FAIL] 取不到 Chrome 加密密钥（Keychain 可能被拒绝）")
        return 1
    print("[OK] Chrome 加密密钥已获取")

    # 汇总所有 profile
    all_cookies: list[dict] = []
    for p in profiles:
        all_cookies.extend(read_cookies(p))
    print(f"[OK] Cookies 总数: {len(all_cookies)}\n")

    print(f"{'平台':<10} {'Cookie数':>8}  {'登录态':<8} 说明")
    print("-" * 62)
    missing = []
    for plat in PLATFORMS:
        rows = [c for c in all_cookies if has_platform(c["host"])
                and any(m in c["host"] for m in plat["match"])]
        names = {c["name"] for c in rows}
        hit = [k for k in plat["keys"] if k in names]
        if hit:
            state = "已登录"
        elif rows:
            state = "有痕迹"
            missing.append(plat)
        else:
            state = "无 Cookie"
            missing.append(plat)
        note = f"关键项命中: {', '.join(hit)}" if hit else "需在 Chrome 登录一次"
        print(f"{plat['name']:<10} {len(rows):>8}  {state:<8} {note}")

    if missing:
        print("\n需登录的平台（在 Chrome 里打开下面链接登录，然后重跑本命令）:")
        for plat in missing:
            print(f"  - {plat['name']}: {plat['login_url']}")
    return 0


def cmd_dump(args):
    root = find_chrome_root()
    if not root:
        print("[FAIL] 未找到 Chrome 数据目录", file=sys.stderr)
        return 1
    key = get_chrome_key()
    if key is None:
        print("[FAIL] 取不到 Chrome 加密密钥", file=sys.stderr)
        return 1

    only = [d.strip() for d in (args.domains or "").split(",") if d.strip()]

    cookies, seen = [], set()
    for prof in find_profiles(root):
        for c in read_cookies(prof):
            host = c["host"]
            if only and not any(d in host for d in only):
                continue
            if not only and not has_platform(host):
                continue
            if c["expires_utc"]:
                unix = c["expires_utc"] / 1e6 - 11644473600
                if unix < time.time():  # 已过期
                    continue
            else:
                unix = -1
            val = decrypt_value(c["_enc"], key)
            if not val:
                continue
            rec = {
                "name": c["name"], "value": val, "domain": host,
                "path": c["path"], "expires": unix,
                "httpOnly": c["httpOnly"], "secure": c["secure"],
                "sameSite": c["sameSite"],
            }
            sig = (rec["domain"], rec["name"], rec["path"], rec["value"])
            if sig in seen:
                continue
            seen.add(sig)
            cookies.append(rec)

    if not cookies:
        print("[FAIL] 没有可导出的 cookie（Chrome 未登录目标平台？）", file=sys.stderr)
        for plat in PLATFORMS:
            print(f"  {plat['name']}: {plat['login_url']}", file=sys.stderr)
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"cookies": cookies, "origins": []},
                              ensure_ascii=False), encoding="utf-8")
    os.chmod(out, 0o600)
    doms = sorted({c["domain"] for c in cookies})
    print(f"[OK] 导出 {len(cookies)} 条 cookie -> {out}")
    print(f"     域名: {', '.join(doms)}")
    return 0


def cmd_login_urls(_args):
    root = find_chrome_root()
    logged = set()
    if root:
        for prof in find_profiles(root):
            for c in read_cookies(prof):
                for plat in match_platform(c["host"]):
                    if c["name"] in plat["keys"]:
                        logged.add(plat["name"])
    need = [p for p in PLATFORMS if p["name"] not in logged]
    if not need:
        print("所有平台均已有登录 Cookie。")
        return 0
    print("请在 Chrome 中登录以下平台，完成后重新运行 dump：")
    for p in need:
        print(f"  {p['name']}: {p['login_url']}")
    return 0


def main():
    ap = argparse.ArgumentParser(description="从 Chrome 提取登录 Cookie")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("status", help="检查各平台登录态")
    s.set_defaults(func=cmd_status)

    d = sub.add_parser("dump", help="导出 storageState JSON")
    d.add_argument("--out", required=True)
    d.add_argument("--domains", default="",
                   help="只导出这些域名（逗号分隔），默认导出全部目标平台")
    d.set_defaults(func=cmd_dump)

    l = sub.add_parser("login-urls", help="打印需登录平台的链接")
    l.set_defaults(func=cmd_login_urls)

    args = ap.parse_args()
    sys.exit(args.func(args) or 0)


if __name__ == "__main__":
    main()
