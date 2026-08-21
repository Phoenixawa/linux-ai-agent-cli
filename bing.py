# -*- coding: utf-8 -*-
"""
Bing 搜索抓取器
===========================
用法：
    python bing.py <搜索词> [条数]

通过 curl 抓取 cn.bing.com 搜索结果页，解析 HTML 提取前 N 条结果，
输出规范格式：
    共获取到 X 条内容
    [网页名称]
    [网页url]
    [简介]
    ------
    ...（每条之间用 ------ 分隔）
"""
import html
import re
import subprocess
import sys
import urllib.parse

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def fetch_html(query: str, count: int = 10) -> str:
    """用 curl 抓取 Bing 搜索结果页 HTML。"""
    url = "https://cn.bing.com/search?q=" + quote(query)
    curl_cmd = [
        "curl", "-s", "--compressed",
        "-H", f"User-Agent: {UA}",
        "-H", "Accept-Language: zh-CN,zh;q=0.9",
        "-H", "Accept: text/html,application/xhtml+xml",
        url,
        "--max-time", "20",
    ]
    try:
        result = subprocess.run(
            curl_cmd, capture_output=True, text=True, timeout=25,
        )
        return result.stdout
    except FileNotFoundError:
        print("[错误] 未找到 curl，请先安装。")
        sys.exit(1)
    except subprocess.TimeoutExpired:
        print("[错误] 抓取超时。")
        sys.exit(1)


def quote(s: str) -> str:
    """URL 编码（用 urllib.parse.quote 处理中文等非 ASCII 字符）。"""
    return urllib.parse.quote(s, safe="")


def parse_results(html_text: str, limit: int = 10):
    """解析 Bing 搜索结果 HTML，提取 (标题, url, 简介) 列表。"""
    results = []
    # 用正则按 b_algo 区块切分，再逐条提取
    blocks = re.findall(r'<li class="b_algo".*?</li>', html_text, re.DOTALL)
    if not blocks:
        return results

    for block in blocks[:limit]:
        # 标题 + 真实 URL
        m = re.search(r'<h2[^>]*><a[^>]*href="([^"]*)"[^>]*>(.*?)</a>', block, re.DOTALL)
        if not m:
            continue
        url = m.group(1)
        title = strip_tags(m.group(2))
        # 简介
        m2 = re.search(r'<p[^>]*>(.*?)</p>', block, re.DOTALL)
        snippet = strip_tags(m2.group(1)) if m2 else ""
        results.append((title, url, snippet))

    return results


def strip_tags(s: str) -> str:
    """去掉 HTML 标签、解实体、压缩空白。"""
    s = re.sub(r'<[^>]+>', '', s)
    s = html.unescape(s)
    # 去掉残留的 &ensp; &#0183; 等由 unescape 后仍存在的
    s = re.sub(r'&\w+;', '', s)
    return re.sub(r'\s+', ' ', s).strip()


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    query = " ".join(sys.argv[1:])
    count = 10
    # 允许最后一项是数字作为条数
    if query.isdigit():
        query = ""
    match = re.fullmatch(r"(.+)\s+(\d+)\s*", " ".join(sys.argv[1:]))
    if match:
        query = match.group(1)
        count = int(match.group(2))

    # 命令行解析：python bing.py 关键词 [条数]
    args = sys.argv[1:]
    if len(args) >= 2 and args[-1].isdigit():
        count = int(args[-1])
        query = " ".join(args[:-1])
    else:
        query = " ".join(args)
    if count < 1:
        count = 1
    if count > 20:
        count = 20

    print(f"[抓取中] Bing 搜索: {query} ...", file=sys.stderr)
    html_text = fetch_html(query, count)
    results = parse_results(html_text, count)

    if not results:
        print("[未获取到结果] 可能被反爬拦截或搜索调整。")
        sys.exit(1)

    print(f"\n共获取到 {len(results)} 条内容\n")
    for i, (title, url, snippet) in enumerate(results, 1):
        print(f"[{i}] {title}")
        print(url)
        print(snippet if snippet else "(无简介)")
        if i < len(results):
            print("------")


if __name__ == "__main__":
    main()
