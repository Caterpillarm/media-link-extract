#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
抖音视频 / 音频提取脚本（零第三方依赖，仅用 Python 标准库）

用法：
    python3 douyin_extract.py "分享文案或链接"
    python3 douyin_extract.py https://v.douyin.com/xxxx --audio-only
    python3 douyin_extract.py <链接> --watermark   # 要带水印的原始流
    python3 douyin_extract.py <链接> --dry-run

原理（2027-01 实测）：
    1. 解析 v.douyin.com 短链跳转，拿到作品 ID（aweme_id）；
    2. 用移动端 UA 打开 iesdouyin.com/share/video/<ID> 分享页，
       页面源码的 window._ROUTER_DATA 里有完整的作品 JSON；
    3. video.play_addr.url_list 是带水印的播放地址（路径含 playwm），
       把 playwm 换成 play 即为无水印流（时长为作品本身，
       带水印版通常多约 3 秒片尾、码率略高）；
    4. 直接下载 MP4，再用 ffmpeg 抽 MP3。图文笔记则下载图片。

注意：
    - 提取音频需要本机装有 ffmpeg；没有则只下视频并给出提示。
    - 私密/付费/已删除作品拿不到数据。
    - 仅供个人保存自己有权访问的内容。
"""

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
             "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Safari/604.1")
HEADERS = {"User-Agent": MOBILE_UA, "Accept-Language": "zh-CN"}


def extract_urls(text):
    found = re.findall(r"https?://[^\s，。；、）】」\"'<>]+", text or "")
    urls = []
    for u in found:
        u = u.rstrip(".,;:!?，。；：！？")
        host = urllib.parse.urlparse(u).netloc.lower()
        if "douyin" in host and u not in urls:
            urls.append(u)
    return urls


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def resolve_aweme(url):
    """返回 (aweme_id, resolved_url)。"""
    m = re.search(r"/(?:video|note)/(\d{15,})", url)
    if m:
        return m.group(1), url
    opener = urllib.request.build_opener(NoRedirect)
    try:
        opener.open(urllib.request.Request(url, headers=HEADERS), timeout=25)
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location") or ""
        m = re.search(r"/(?:video|note)/(\d{15,})", loc)
        if m:
            return m.group(1), loc
    # 兜底：跟随跳转看最终 URL
    with urllib.request.urlopen(
            urllib.request.Request(url, headers=HEADERS), timeout=25) as r:
        m = re.search(r"/(?:video|note)/(\d{15,})", r.geturl())
        if m:
            return m.group(1), r.geturl()
    raise RuntimeError("没能从链接里解析出作品 ID，请确认是抖音分享链接。")


def find_item(obj):
    """在 _ROUTER_DATA 里递归找作品对象（含 aweme_id 与 video/images）。"""
    if isinstance(obj, dict):
        if obj.get("aweme_id") and (obj.get("video") or obj.get("images")):
            return obj
        for v in obj.values():
            found = find_item(v)
            if found:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = find_item(v)
            if found:
                return found
    return None


def fetch_item(aweme_id, resolved_url):
    candidates = [
        f"https://www.iesdouyin.com/share/video/{aweme_id}/",
        f"https://www.iesdouyin.com/share/note/{aweme_id}/",
    ]
    if resolved_url and resolved_url not in candidates:
        candidates.append(resolved_url)
    last_err = None
    for url in candidates:
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=25) as r:
                page = r.read().decode("utf-8", "ignore")
        except Exception as e:
            last_err = e
            continue
        m = re.search(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})</script>", page, re.S)
        if not m:
            continue
        try:
            item = find_item(json.loads(m.group(1)))
        except Exception as e:
            last_err = e
            continue
        if item:
            return item
    raise RuntimeError(
        "分享页里没找到作品数据（可能是私密/已删除作品，或平台改版）。"
        + (f"（最后错误：{last_err}）" if last_err else ""))


def sanitize_filename(name, max_len=80):
    name = html.unescape(name or "").strip()
    name = re.sub(r"#\S+", "", name)  # 去掉话题标签
    name = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:max_len].strip(" .") or "抖音视频"


def human_size(n):
    if not n:
        return "未知大小"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f}{unit}" if unit != "B" else f"{int(n)}B"
        n /= 1024


def human_duration(sec):
    sec = int(round(sec or 0))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def unique_path(path):
    if not os.path.exists(path):
        return path
    root, ext = os.path.splitext(path)
    i = 1
    while os.path.exists(f"{root} ({i}){ext}"):
        i += 1
    return f"{root} ({i}){ext}"


def download(urls, dest):
    part = dest + ".part"
    last_err = None
    for url in urls:
        try:
            done = os.path.getsize(part) if os.path.exists(part) else 0
            headers = dict(HEADERS)
            if done:
                headers["Range"] = f"bytes={done}-"
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as r:
                if done and r.status != 206:
                    done = 0
                total = done + int(r.headers.get("Content-Length") or 0)
                mode = "ab" if done else "wb"
                start, last_print = time.time(), 0
                with open(part, mode) as f:
                    while True:
                        chunk = r.read(1024 * 256)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        now = time.time()
                        if now - last_print >= 0.5:
                            last_print = now
                            speed = done / max(now - start, 0.01)
                            pct = f"{done / total * 100:5.1f}%" if total else "  ?  "
                            sys.stdout.write(
                                f"\r  下载中 {pct}  {human_size(done)}"
                                f" / {human_size(total)}  {human_size(speed)}/s   ")
                            sys.stdout.flush()
            sys.stdout.write("\n")
            os.replace(part, dest)
            return dest
        except Exception as e:
            last_err = e
            print(f"\n  这条直链失败（{e}），换备用链…")
    raise RuntimeError(f"下载失败：{last_err}")


def process(url, out_dir, audio_only=False, video_only=False,
            watermark=False, dry_run=False, bitrate="128k"):
    aweme_id, resolved = resolve_aweme(url)
    item = fetch_item(aweme_id, resolved)
    author = (item.get("author") or {}).get("nickname") or ""
    desc = item.get("desc") or "抖音视频"
    title = f"{author} {desc}".strip() if author else desc
    print(f"  标题：{desc}")
    if author:
        print(f"  作者：{author}")

    video = item.get("video") or {}
    play_urls = ((video.get("play_addr") or {}).get("url_list")) or []
    images = item.get("images") or []

    if not play_urls and images:
        print(f"  图文笔记，共 {len(images)} 张图")
        if dry_run:
            print("  [dry-run] 解析成功，未下载。")
            return []
        os.makedirs(out_dir, exist_ok=True)
        base = sanitize_filename(title)
        results = []
        for i, img in enumerate(images, 1):
            urls = img.get("url_list") or []
            if not urls:
                continue
            ext = os.path.splitext(urllib.parse.urlparse(urls[0]).path)[1] or ".jpg"
            if ext.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
                ext = ".jpg"
            dest = unique_path(os.path.join(out_dir, f"{base}_{i:02d}{ext}"))
            download(urls, dest)
            print(f"  图片已保存：{dest}")
            results.append(dest)
        return results

    if not play_urls:
        raise RuntimeError("作品里没有可下载的视频流。")

    duration = (video.get("duration") or 0) / 1000
    print(f"  时长：{human_duration(duration)}   "
          f"源分辨率：{video.get('width')}x{video.get('height')}")
    if dry_run:
        print("  [dry-run] 解析成功，未下载。")
        return []

    # playwm = 带水印，play = 无水印；默认无水印，失败自动换另一条
    wm_urls = play_urls
    nowm_urls = [u.replace("/playwm/", "/play/") for u in play_urls]
    urls = (wm_urls + nowm_urls) if watermark else (nowm_urls + wm_urls)

    os.makedirs(out_dir, exist_ok=True)
    base = sanitize_filename(title)
    video_path = unique_path(os.path.join(out_dir, base + ".mp4"))
    download(urls, video_path)
    print(f"  视频已保存：{video_path}（{human_size(os.path.getsize(video_path))}）"
          + ("（带水印）" if watermark else "（无水印）"))
    results = [video_path]

    if not video_only:
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            mp3_path = unique_path(os.path.join(out_dir, base + ".mp3"))
            subprocess.run([ffmpeg, "-y", "-v", "error", "-i", video_path,
                            "-vn", "-codec:a", "libmp3lame", "-b:a", bitrate,
                            "-metadata", f"title={desc}",
                            "-metadata", f"artist={author}", mp3_path], check=True)
            print(f"  音频已保存：{mp3_path}（{human_size(os.path.getsize(mp3_path))}）")
            results.append(mp3_path)
            if audio_only:
                os.remove(video_path)
                results.remove(video_path)
        else:
            print("  ⚠ 没找到 ffmpeg，音频未提取"
                  "（Mac: brew install ffmpeg；Windows: winget install ffmpeg）")
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description="抖音视频/音频提取")
    ap.add_argument("text", nargs="*", help="分享链接或整段分享文案，可多个")
    ap.add_argument("-o", "--output", default="douyin_downloads", help="输出目录")
    ap.add_argument("--audio-only", action="store_true", help="只要 MP3")
    ap.add_argument("--video-only", action="store_true", help="只要 MP4")
    ap.add_argument("--watermark", action="store_true",
                    help="下载带水印原始流（码率略高、多约3秒片尾）")
    ap.add_argument("--dry-run", action="store_true", help="只解析不下载")
    ap.add_argument("--bitrate", default="128k", help="MP3 码率，默认 128k")
    args = ap.parse_args(argv)

    urls = extract_urls(" ".join(args.text))
    if not urls:
        print("把抖音分享文案或链接粘贴进来，回车确认：")
        urls = extract_urls(input("> ").strip())
    if not urls:
        print("没找到抖音链接。")
        return 2

    failed = 0
    for url in urls:
        try:
            process(url, args.output, args.audio_only, args.video_only,
                    args.watermark, args.dry_run, args.bitrate)
        except Exception as e:
            failed += 1
            print(f"✗ 失败：{e}")
    print("全部完成。" if not failed else f"完成，但有 {failed} 条失败。")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
