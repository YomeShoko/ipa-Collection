import json
import os
import re
import time
from datetime import datetime, timezone

import requests
from playwright.sync_api import sync_playwright

TARGET_URL = "https://git.hiwiki.org/zh-CN/platform/ios"
EXTRA_SOURCE_URLS = [
    "https://raw.githubusercontent.com/Sami-Wali/ryP0-repository/main/repo.json",
    "https://raw.githubusercontent.com/bebound/AltGallery/refs/heads/master/all-apps.json",
]
# 额外手动指定的 GitHub 仓库（每次自动抓取最新含 .ipa 的 Release）
EXTRA_GITHUB_REPOS = [
    {"owner": "oilycn", "repo": "Gnoix", "desc": "来自 oilycn/Gnoix GitHub Releases 的最新版本"},
]
# 需要从最终合并结果中排除的 GitHub 仓库（格式：owner/repo，不区分大小写）
EXCLUDE_GH_REPOS = {
    "huzaifahshahid71-ops/strata",
}
OUTPUT_FILE = "YomeShoko_source.json"
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")

GH_HEADERS = {
    "Accept": "application/vnd.github+json",
    "User-Agent": "SideStoreSourceBot/1.0",
}
if GITHUB_TOKEN:
    GH_HEADERS["Authorization"] = f"Bearer {GITHUB_TOKEN}"


def extract_repos_from_payload(text: str) -> list[dict]:
    """直接按 Nuxt 3 (devalue) 的扁平索引结构解析 _payload.json"""
    data = json.loads(text)
    if not isinstance(data, list):
        return []

    def deref(val):
        if isinstance(val, int) and 0 <= val < len(data):
            return data[val]
        return val

    seen = set()
    repos = []

    for item in data:
        if not isinstance(item, dict):
            continue
        if "owner" in item and "repo" in item:
            owner = deref(item.get("owner"))
            repo = deref(item.get("repo"))
            desc = deref(item.get("description"))
            if isinstance(owner, str) and isinstance(repo, str) and owner and repo:
                key = f"{owner}/{repo}".lower()
                if key not in seen:
                    seen.add(key)
                    repos.append({
                        "owner": owner,
                        "repo": repo,
                        "desc": desc if isinstance(desc, str) else "",
                    })

    return repos


def fetch_ios_payload() -> str:
    payload_text = ""

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        )

        def on_response(response):
            nonlocal payload_text
            url = response.url
            if "git.hiwiki.org/zh-CN/platform/ios/_payload.json" in url:
                try:
                    txt = response.text()
                    if len(txt) > len(payload_text):
                        payload_text = txt
                        print(f"已捕获列表页 _payload.json (长度 {len(txt)})")
                except Exception:
                    pass

        page.on("response", on_response)
        page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)
        browser.close()

    return payload_text


def fetch_latest_ipa_release(owner: str, repo: str, fallback_desc: str = "") -> tuple[dict | None, str]:
    api_url = f"https://api.github.com/repos/{owner}/{repo}/releases?per_page=15"
    resp = requests.get(api_url, headers=GH_HEADERS, timeout=15)
    if resp.status_code != 200:
        return None, f"API HTTP {resp.status_code}"

    releases = resp.json()
    if not isinstance(releases, list) or not releases:
        return None, "无任何 Release"

    for data in releases:
        if data.get("draft"):
            continue
        assets = data.get("assets", [])
        ipa_asset = next((a for a in assets if a.get("name", "").lower().endswith(".ipa")), None)
        if ipa_asset:
            raw_tag = data.get("tag_name", "1.0.0")
            clean_version = re.sub(r"^[vV]", "", raw_tag).strip() or "1.0.0"
            desc = fallback_desc or (data.get("body") or f"来自 {owner}/{repo} 的开源版本")
            return {
                "name": repo,
                "bundleIdentifier": f"com.hiwiki.{owner.lower()}.{repo.lower()}",
                "developerName": owner,
                "localizedDescription": desc[:300],
                "iconURL": f"https://github.com/{owner}.png",
                "tintColor": "#007AFF",
                "versions": [
                    {
                        "version": clean_version,
                        "date": data.get("published_at") or datetime.now(timezone.utc).isoformat(),
                        "localizedDescription": f"Release {raw_tag}",
                        "downloadURL": ipa_asset["browser_download_url"],
                        "size": ipa_asset.get("size", 0),
                    }
                ],
            }, "ok"

    return None, "最近 15 个 Release 无 .ipa"


def extract_gh_repo_key(app: dict) -> str | None:
    """从应用的 downloadURL 中提取 GitHub 仓库标识 owner/repo（用于跨源去重和排除）"""
    urls = []
    if app.get("downloadURL"):
        urls.append(str(app["downloadURL"]))
    for v in app.get("versions", []):
        if isinstance(v, dict) and v.get("downloadURL"):
            urls.append(str(v["downloadURL"]))

    for u in urls:
        m = re.search(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", u, re.I)
        if m:
            owner, repo = m.group(1), m.group(2).replace(".git", "")
            return f"{owner}/{repo}".lower()
    return None


def fetch_extra_sources(urls: list[str]) -> list[dict]:
    """拉取外部源，内置重试机制与 jsDelivr 备用镜像（兼容 refs/heads/ 路径）"""
    extra_apps = []
    req_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept": "application/json,text/plain,*/*",
    }

    for url in urls:
        candidates = [url]
        m = re.match(r"https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/(?:refs/heads/)?([^/]+)/(.+)", url)
        if m:
            owner, repo, branch, path = m.groups()
            candidates.append(f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{branch}/{path}")

        success = False
        for target in candidates:
            for attempt in range(1, 4):
                try:
                    resp = requests.get(target, headers=req_headers, timeout=30)
                    print(f"外部源请求 [{attempt}/3]: HTTP {resp.status_code} | {target}")
                    if resp.status_code in (429, 500, 502, 503, 504):
                        time.sleep(3 * attempt)
                        continue
                    resp.raise_for_status()
                    data = resp.json()

                    if isinstance(data, dict):
                        apps = data.get("apps", [])
                    elif isinstance(data, list):
                        apps = data
                    else:
                        apps = []

                    if isinstance(apps, list) and apps:
                        print(f"已从外部源拉取 {len(apps)} 款应用: {target}")
                        extra_apps.extend(apps)
                        success = True
                        break
                except Exception as e:
                    print(f"[重试提示] 第 {attempt} 次拉取失败 ({target}): {e}")
                    time.sleep(3 * attempt)
            if success:
                break

        if not success:
            print(f"[警告] 所有地址均拉取失败: {url}")

    return extra_apps


def merge_and_deduplicate(extra_apps: list[dict], custom_apps: list[dict], hiwiki_apps: list[dict]) -> list[dict]:
    """合并外部源、自定义仓库与 hiwiki 源，优先保留外部源；排除黑名单仓库并按 bundleID 和 GitHub 仓库去重"""
    merged = []
    seen_bundles = set()
    seen_gh_keys = set()
    dup_count = 0
    excluded_count = 0

    def try_add(app: dict, source_label: str):
        nonlocal dup_count, excluded_count
        if not isinstance(app, dict):
            return

        bundle_id = str(app.get("bundleIdentifier", "")).strip().lower()
        gh_key = extract_gh_repo_key(app)

        if gh_key and gh_key in EXCLUDE_GH_REPOS:
            excluded_count += 1
            print(f"[黑名单移除] ({source_label}) {app.get('name')} [{gh_key}]")
            return

        is_dup = (
            (bundle_id and bundle_id in seen_bundles)
            or (gh_key and gh_key in seen_gh_keys)
        )
        if is_dup:
            dup_count += 1
            print(f"[去重跳过] ({source_label}) {app.get('name')} [{bundle_id or gh_key}]")
            return

        if bundle_id:
            seen_bundles.add(bundle_id)
        if gh_key:
            seen_gh_keys.add(gh_key)

        merged.append(app)

    for app in extra_apps:
        try_add(app, "external")

    for app in custom_apps:
        try_add(app, "custom")

    for app in hiwiki_apps:
        try_add(app, "hiwiki")

    print(
        f"合并去重完成：外部源 {len(extra_apps)} 款 + 自定义仓库 {len(custom_apps)} 款 + hiwiki {len(hiwiki_apps)} 款 "
        f"-> 黑名单移除 {excluded_count} 款，去重 {dup_count} 款，最终保留 {len(merged)} 款"
    )
    return merged


def main():
    # 1. 拉取外部源（ryP0-repository、AltGallery）
    extra_apps = fetch_extra_sources(EXTRA_SOURCE_URLS)

    # 2. 抓取额外手动指定的 GitHub 仓库（如 oilycn/Gnoix 最新 Release）
    custom_apps = []
    for item in EXTRA_GITHUB_REPOS:
        app_entry, status = fetch_latest_ipa_release(item["owner"], item["repo"], item.get("desc", ""))
        if app_entry:
            custom_apps.append(app_entry)
            print(f"[自定义仓库成功] {item['owner']}/{item['repo']} -> {app_entry['versions'][0]['version']}")
        else:
            print(f"[自定义仓库跳过] {item['owner']}/{item['repo']} ({status})")

    # 3. 抓取 hiwiki 列表页数据
    hiwiki_apps = []
    print(f"正在捕获列表页数据: {TARGET_URL}")
    payload_text = fetch_ios_payload()

    if payload_text:
        repos = extract_repos_from_payload(payload_text)
        print(f"从 _payload.json 成功解析出 {len(repos)} 个去重后的 GitHub 项目！")

        for idx, item in enumerate(repos, start=1):
            app_entry, status = fetch_latest_ipa_release(item["owner"], item["repo"], item.get("desc", ""))
            if app_entry:
                hiwiki_apps.append(app_entry)
                print(f"[{idx}/{len(repos)}] [成功] {item['owner']}/{item['repo']} -> {app_entry['versions'][0]['version']}")
            else:
                print(f"[{idx}/{len(repos)}] [跳过] {item['owner']}/{item['repo']} ({status})")
    else:
        print("[警告] 未能捕获到 _payload.json，本次仅保留外部源和自定义仓库内容")

    # 4. 合并并去重
    apps = merge_and_deduplicate(extra_apps, custom_apps, hiwiki_apps)

    repo_slug = os.environ.get("GITHUB_REPOSITORY", "YomeShoko/ipa-Collection")
    source_data = {
        "name": "YomeShoko ipa-Collection",
        "identifier": "org.hiwiki.ios.sidestore",
        "subtitle": f"自动合并 hiwiki、ryP0、AltGallery 与 Gnoix（去重后共 {len(apps)} 款应用）",
        "sourceURL": f"https://raw.githubusercontent.com/{repo_slug}/main/{OUTPUT_FILE}",
        "website": TARGET_URL,
        "tintColor": "#007AFF",
        "apps": apps,
        "news": [],
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(source_data, f, ensure_ascii=False, indent=2)

    print(f"已写入 {OUTPUT_FILE}，最终共收录 {len(apps)} 款应用。")


if __name__ == "__main__":
    main()
