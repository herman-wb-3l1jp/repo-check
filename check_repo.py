#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键查询 GitHub 仓库状态（默认 github/github-mcp-server）。

链路：读取 ~/.workbuddy/mcp.json 中的 GitHub PAT -> MCP initialize/tools/list
      -> tools/call 取仓库概览、最新 Release、最近提交 -> 汇总打印。
MCP 失败时自动回退 GitHub REST API。无第三方依赖，token 不打印、不落盘。

用法：
    python check_repo.py
    python check_repo.py --repo owner/repo --commits 10
    python check_repo.py --json
    python check_repo.py --rest          # 强制走 REST，跳过 MCP
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

MCP_URL = "https://api.githubcopilot.com/mcp/"
API_URL = "https://api.github.com"
CONFIG = os.path.join(os.path.expanduser("~"), ".workbuddy", "mcp.json")
DEFAULT_REPO = "github/github-mcp-server"
PROTOCOL = "2025-06-18"


def load_token():
    """从 WorkBuddy MCP 配置读取 PAT，避免硬编码。"""
    if not os.path.isfile(CONFIG):
        fail("未找到 MCP 配置：" + CONFIG)
    try:
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
        auth = cfg["mcpServers"]["github"]["headers"]["Authorization"]
    except (KeyError, TypeError, json.JSONDecodeError) as e:
        fail("mcp.json 缺少 github.headers.Authorization：%s" % e)
    if not auth.startswith("Bearer "):
        fail("Authorization 格式异常（应为 Bearer <PAT>）")
    token = auth.split(" ", 1)[1].strip()
    if len(token) < 20:
        fail("PAT 长度异常")
    return token


def fail(msg, code=2):
    print("[FAIL] " + msg, file=sys.stderr)
    sys.exit(code)


def parse_sse(raw):
    """解析 text/event-stream，返回最后一条 JSON-RPC 消息。"""
    out = None
    for line in raw.decode("utf-8", "replace").splitlines():
        if line.startswith("data: "):
            try:
                out = json.loads(line[6:])
            except json.JSONDecodeError:
                pass
    if out is None:
        try:
            out = json.loads(raw.decode("utf-8", "replace"))
        except json.JSONDecodeError:
            pass
    return out


def content_to_obj(result):
    """把 tools/call 的 content 转成 Python 对象；非 JSON 文本原样返回。"""
    parts = []
    for c in result.get("content", []):
        if c.get("type") == "text":
            parts.append(c.get("text", ""))
    text = "\n".join(parts)
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return text


class Mcp:
    def __init__(self, token):
        self.token = token
        self.session = None
        self.rid = 0
        self.server_info = ""
        self.tool_count = 0

    def _post(self, method, params):
        self.rid += 1
        headers = {
            "Authorization": "Bearer " + self.token,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        payload = json.dumps({"jsonrpc": "2.0", "id": self.rid,
                              "method": method, "params": params}).encode()
        req = urllib.request.Request(MCP_URL, data=payload, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as r:
            self.session = r.headers.get("mcp-session-id") or self.session
            msg = parse_sse(r.read())
        if not msg:
            raise RuntimeError("MCP 返回为空或不可解析")
        if "error" in msg:
            raise RuntimeError("MCP error: " + json.dumps(msg["error"], ensure_ascii=False)[:300])
        return msg.get("result", {})

    def connect(self):
        init = self._post("initialize", {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "workbuddy-repo-check", "version": "1.0"},
        })
        self.server_info = init.get("serverInfo", {}).get("version", "?")
        tools = self._post("tools/list", {})
        self.tool_count = len(tools.get("tools", []))
        return self

    def call(self, name, args):
        return content_to_obj(self._post("tools/call", {"name": name, "arguments": args}))


def rest(token, path):
    req = urllib.request.Request(API_URL + path, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "User-Agent": "workbuddy-repo-check",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def pick_repo(obj, full_name):
    """从 search_repositories 结果里取回目标仓库对象。"""
    if isinstance(obj, dict) and "items" in obj:
        for it in obj["items"]:
            if it.get("full_name", "").lower() == full_name.lower():
                return it
        return obj["items"][0] if obj["items"] else None
    if isinstance(obj, dict) and "full_name" in obj:
        return obj
    return None


def fmt_time(s):
    return (s or "-").replace("T", " ").replace("Z", " UTC")


def main():
    ap = argparse.ArgumentParser(description="一键查询 GitHub 仓库状态")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="owner/repo，默认 " + DEFAULT_REPO)
    ap.add_argument("--commits", type=int, default=5, help="最近提交条数，默认 5")
    ap.add_argument("--releases", type=int, default=1, help="最新 Release 条数，默认 1")
    ap.add_argument("--json", action="store_true", help="输出原始 JSON")
    ap.add_argument("--rest", action="store_true", help="强制走 REST API，跳过 MCP")
    a = ap.parse_args()

    if "/" not in a.repo:
        fail("--repo 需为 owner/repo 格式")
    owner, repo = a.repo.split("/", 1)
    token = load_token()
    mcp = None
    source = "REST API"
    if not a.rest:
        try:
            mcp = Mcp(token).connect()
            source = "MCP tools/call"
        except Exception as e:
            print("[WARN] MCP 不可用，回退 REST：%s" % str(e)[:200], file=sys.stderr)

    data = {"repo": a.repo, "source": source}
    if mcp:
        data["mcp"] = {"server": mcp.server_info, "tools": mcp.tool_count,
                       "session": bool(mcp.session)}
        overview = pick_repo(mcp.call("search_repositories",
                                      {"query": "repo:" + a.repo, "perPage": 1}), a.repo)
        data["overview"] = overview
        try:
            data["release"] = mcp.call("get_latest_release", {"owner": owner, "repo": repo})
        except Exception as e:
            data["release"] = {"error": str(e)[:200]}
        try:
            data["commits"] = mcp.call("list_commits",
                                       {"owner": owner, "repo": repo, "perPage": a.commits})
        except Exception as e:
            data["commits"] = {"error": str(e)[:200]}
    else:
        data["mcp"] = {"skipped": True}
        data["overview"] = rest(token, "/repos/" + a.repo)
        try:
            data["release"] = rest(token, "/repos/%s/releases/latest" % a.repo)
        except urllib.error.HTTPError:
            data["release"] = {"error": "no release"}
        data["commits"] = rest(token, "/repos/%s/commits?per_page=%d" % (a.repo, a.commits))

    if a.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return

    out = []
    m = data["mcp"]
    if m.get("skipped"):
        out.append("=== MCP 自检 ===\n已跳过（--rest）")
    else:
        out.append("=== MCP 自检 ===\nserver=%s | 工具数=%s | session=%s"
                   % (m["server"], m["tools"], "OK" if m["session"] else "MISSING"))
    r = data["overview"]
    if isinstance(r, dict) and r.get("full_name"):
        out.append("=== 仓库概览 %s ===" % r.get("full_name"))
        out.append("stars=%s | forks=%s | open_issues=%s | lang=%s | branch=%s | updated=%s"
                   % (r.get("stargazers_count"), r.get("forks_count"),
                      r.get("open_issues_count"), r.get("language"),
                      r.get("default_branch"), fmt_time(r.get("updated_at"))))
        out.append("desc=%s" % (r.get("description") or "-"))
        out.append("url=%s" % r.get("html_url"))
    else:
        out.append("=== 仓库概览 ===\n[FAIL] 未取到仓库数据：%s" % str(r)[:200])

    rel = data["release"]
    out.append("=== 最新 Release ===")
    if isinstance(rel, dict) and rel.get("tag_name"):
        out.append("%s | %s | %s" % (rel.get("tag_name"), rel.get("name"),
                                     fmt_time(rel.get("published_at"))))
    elif isinstance(rel, dict) and rel.get("error"):
        out.append("[WARN] " + rel["error"])
    else:
        out.append(str(rel)[:500])

    cs = data["commits"]
    out.append("=== 最近 %d 次提交 ===" % a.commits)
    items = cs.get("items") if isinstance(cs, dict) else None
    if items is None and isinstance(cs, list):
        items = cs
    if isinstance(items, list) and items:
        for c in items[:a.commits]:
            if isinstance(c, dict):
                sha = (c.get("sha") or c.get("oid") or "")[:7]
                msg = (c.get("message") or c.get("commit", {}).get("message") or "").splitlines()[0]
                date = c.get("date") or c.get("commit", {}).get("author", {}).get("date") or ""
                out.append("%s  %s  %s" % (sha, fmt_time(date)[:16], msg[:90]))
            else:
                out.append(str(c)[:160])
    else:
        out.append(str(cs)[:600])

    out.append("=== 校验 ===\n数据源=%s | 认证=Bearer ghp_***（%d 位，未输出明文） | 退出码=0"
               % (source, len(token)))
    print("\n".join(out))


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as e:
        fail("HTTP %s：%s" % (e.code, e.read().decode("utf-8", "replace")[:300]))
    except Exception as e:
        fail("%s: %s" % (type(e).__name__, str(e)[:300]))
