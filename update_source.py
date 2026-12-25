import json
import os
import re
from datetime import datetime, timezone

import requests
from playwright.sync_api import sync_playwright

TARGET_URL = "https://git.hiwiki.org/zh-CN/platform/ios"
OUTPUT_FILE = "YomeShoko_sourse.json"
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


def main():
    print(f"正在捕获列表页数据: {TARGET_URL}")
    payload_text = fetch_ios_payload()

    if not payload_text:
        print("未能捕获到 _payload.json！")
        return

    repos = extract_repos_from_payload(payload_text)
    print(f"从 _payload.json 成功解析出 {len(repos)} 个去重后的 GitHub 项目！")

    apps = []
    for idx, item in enumerate(repos, start=1):
        app_entry, status = fetch_latest_ipa_release(item["owner"], item["repo"], item.get("desc", ""))
        if app_entry:
            apps.append(app_entry)
            print(f"[{idx}/{len(repos)}] [成功] {item['owner']}/{item['repo']} -> {app_entry['versions'][0]['version']}")
        else:
            print(f"[{idx}/{len(repos)}] [跳过] {item['owner']}/{item['repo']} ({status})")

    repo_slug = os.environ.get("GITHUB_REPOSITORY", "YomeShoko/ghIPA-store")
    source_data = {
        "name": "YomeShoko GitHub Store",
        "identifier": "org.hiwiki.ios.sidestore",
        "subtitle": f"自动同步自 git.hiwiki.org（当前收录 {len(apps)} 款含 IPA 项目）",
        "sourceURL": f"https://raw.githubusercontent.com/{repo_slug}/main/{OUTPUT_FILE}",
        "website": TARGET_URL,
        "tintColor": "#007AFF",
        "apps": apps,
        "news": [],
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(source_data, f, ensure_ascii=False, indent=2)

    print(f"已写入 {OUTPUT_FILE}，共收录 {len(apps)} 款应用。")


if __name__ == "__main__":
    main()
