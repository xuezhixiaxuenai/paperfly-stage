#!/usr/bin/env python3
"""把上游仓库的 GitHub Release（含 APK 资产）镜像到本仓库。

- 上游用匿名 API 读（公开仓库，只调用 1 次列表接口，不占配额）
- 本仓库用 GITHUB_TOKEN 写
- 已存在的同名 tag 的 release 直接跳过（可重复执行）
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UPSTREAM = "businiaoyo/paperfly-stage"
FORK = os.environ["GITHUB_REPOSITORY"]          # xuezhixiaxuenai/paperfly-stage
TOKEN = os.environ["GH_TOKEN"]
API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"
UA = "paperfly-release-mirror"


def call(url, method="GET", data=None, headers=None, expect=(200, 201, 204), tries=4, timeout=120):
    h = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
    if headers:
        h.update(headers)
    body = None
    if data is not None:
        if isinstance(data, (dict, list)):
            body = json.dumps(data).encode()
            h["Content-Type"] = "application/json"
        else:
            body = data
    last = None
    for i in range(tries):
        req = urllib.request.Request(url, data=body, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.status not in expect:
                    raise RuntimeError("HTTP %s" % r.status)
                return json.loads(raw.decode()) if raw and r.headers.get("Content-Type", "").startswith("application/json") else raw
        except urllib.error.HTTPError as e:
            if e.code in expect:
                return None
            last = "HTTP %d %s" % (e.code, e.read()[:200])
            if e.code in (404, 422):
                break
        except Exception as e:      # 网络抖动
            last = repr(e)
        time.sleep(2 * (i + 1))
    raise RuntimeError("%s %s -> %s" % (method, url, last))


def auth():
    return {"Authorization": "Bearer " + TOKEN}


def list_upstream_releases():
    out, page = [], 1
    while True:
        # 带上 token：匿名调 API 只有 60 次/小时（runner 的出口 IP 是共享的，
        # 夜里就被别人打爆 → 403 rate limit）。GITHUB_TOKEN 读公开仓库没问题。
        d = call("%s/repos/%s/releases?per_page=100&page=%d" % (API, UPSTREAM, page),
                 headers=auth())
        out += d
        if len(d) < 100:
            return out
        page += 1


def existing_tags():
    tags, page = set(), 1
    while True:
        d = call("%s/repos/%s/releases?per_page=100&page=%d" % (API, FORK, page), headers=auth())
        tags |= {x["tag_name"] for x in d}
        if len(d) < 100:
            return tags
        page += 1


def download(url):
    """匿名下载（公开资源，避免把 token 带到对象存储）"""
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for i in range(4):
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return r.read()
        except Exception:
            time.sleep(3 * (i + 1))
    raise RuntimeError("download failed: " + url)


def main():
    ups = [r for r in list_upstream_releases() if not r["draft"]]
    have = existing_tags()
    todo = [r for r in ups if r["tag_name"] not in have]
    print("上游 release %d 个，本仓库已有 %d 个，待搬 %d 个" % (len(ups), len(have), len(todo)))
    created = 0
    new_tags = []
    for r in todo:
        tag = r["tag_name"]
        payload = {
            "tag_name": tag,
            "name": r.get("name") or tag,
            "body": r.get("body") or "",
            "draft": False,
            "prerelease": bool(r.get("prerelease")),
        }
        try:
            rel = call("%s/repos/%s/releases" % (API, FORK), method="POST", data=payload, headers=auth(), expect=(201,))
        except Exception as e:
            print("  [失败] 创建 release %s: %s" % (tag, e))
            continue
        rid = rel["id"]
        ok_assets, fail_assets = 0, 0
        for a in r.get("assets", []):
            name = a["name"]
            try:
                blob = download(a["browser_download_url"])
                q = urllib.parse.urlencode({"name": name})
                call("%s/repos/%s/releases/%d/assets?%s" % (UPLOADS, FORK, rid, q),
                     method="POST", data=blob,
                     headers={**auth(), "Content-Type": "application/octet-stream"},
                     expect=(201,), timeout=600)
                ok_assets += 1
                print("  [ok] %s -> %s (%.1f MB)" % (tag, name, len(blob) / 1048576))
            except Exception as e:
                fail_assets += 1
                print("  [失败] 上传资产 %s/%s: %s" % (tag, name, e))
        created += 1
        new_tags.append(tag)
        if fail_assets:
            print("  !! %s 有 %d 个资产没传上" % (tag, fail_assets))
    print("完成：新建 %d 个 release" % created)
    if new_tags:
        # 供邮件通知读取：这次新增了哪些版本
        with open("new_releases.txt", "w", encoding="utf-8") as f:
            f.write("\n".join(new_tags) + "\n")


if __name__ == "__main__":
    main()
