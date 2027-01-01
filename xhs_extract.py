#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
小红书视频 / 音频提取脚本（零第三方依赖，仅用 Python 标准库）

用法：
    python3 xhs_extract.py "分享文案或链接"
    python3 xhs_extract.py https://xhslink.com/o/xxxx --audio-only
    python3 xhs_extract.py            # 不带参数时交互粘贴
    python3 xhs_extract.py <链接> --dry-run   # 只解析不下载

原理：
    1. 解析 xhslink 短链的 302 跳转，拿到笔记 ID 与 xsec_token；
    2. 依次尝试 rednote / xiaohongshu 的 discovery、explore 页面
       （不带 Cookie，带 Cookie 反而容易跳登录页）；
    3. 从服务端渲染页面源码的 __INITIAL_STATE__ / og:video 中
       提取 CDN 的 masterUrl 直链；
    4. 直接下载原始 MP4，再用 ffmpeg 抽 MP3 音频。

注意：
    - 提取音频需要本机装有 ffmpeg；没有则只下视频并给出提示。
    - 分享令牌可能过期；若全部页面都跳登录，重新从 App 分享一次链接。
    - 仅供个人保存自己有权访问的内容。
"""

import argparse
import html
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
}
# 实测桌面 UA 有时被风控跳登录页、移动 UA 反而能过（但码率可能低一档），
# 所以先桌面（画质优先）、再移动（成功率优先）轮换尝试。
UA_PROFILES = [
    HEADERS,
    {
        "User-Agent": "Mozilla/5.0 (Linux; Android 13; Pixel 7) "
                      "AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36",
        "Accept-Language": "zh-CN",
    },
]


# ---------------------------------------------------------------- 基础工具

def extract_urls(text):
    """从分享文案里抠出小红书链接（可直接粘贴整段分享文字）。"""
    found = re.findall(r"https?://[^\s，。；、）】」\"'<>]+", text or "")
    urls = []
    for u in found:
        u = u.rstrip(".,;:!?，。；：！？")
        host = urllib.parse.urlparse(u).netloc.lower()
        if any(k in host for k in ("xhslink", "xiaohongshu", "rednote")):
            if u not in urls:
                urls.append(u)
    return urls


def sanitize_filename(name, max_len=80):
    name = html.unescape(name or "").strip()
    name = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    return (name[:max_len].strip(" .") or "小红书视频")


def human_size(n):
    if not n:
        return "未知大小"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f}{unit}" if unit != "B" else f"{int(n)}B"
        n /= 1024


def human_duration(sec):
    if not sec:
        return "未知时长"
    sec = int(round(sec))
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


# ---------------------------------------------------------------- 解析链接

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def resolve_note(url):
    """返回 (note_id, xsec_token, resolved_url)。令牌只在内部使用，不打印。"""
    note_id, token, resolved = None, None, url

    def parse(u):
        nonlocal note_id, token
        m = re.search(r"/(?:discovery/item|explore)/([0-9a-fA-F]{24})", u)
        if m:
            note_id = m.group(1)
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(u).query)
        if qs.get("xsec_token"):
            token = qs["xsec_token"][0]

    parse(url)
    if note_id and token:
        return note_id, token, resolved

    # 短链：先看 302 的 Location，不跟随到登录页
    opener = urllib.request.build_opener(NoRedirect)
    try:
        opener.open(urllib.request.Request(url, headers=HEADERS), timeout=25)
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location")
        if loc:
            resolved = urllib.parse.urljoin(url, loc)
            parse(resolved)
    except Exception:
        pass

    if not note_id:
        # 兜底：正常跟随跳转，看最终 URL
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers=HEADERS), timeout=25
            ) as r:
                resolved = r.geturl()
                parse(resolved)
        except Exception as e:
            raise RuntimeError(f"链接解析失败：{e}") from e

    if not note_id:
        raise RuntimeError("没能从链接里解析出笔记 ID，请确认是小红书视频分享链接。")
    return note_id, token, resolved


def candidate_pages(note_id, token, resolved):
    pages = []
    if token:
        t = urllib.parse.quote(token, safe="")
        pages += [
            # 实测最稳：rednote discovery + app_share + 不带 Cookie
            f"https://www.rednote.com/discovery/item/{note_id}?xsec_token={t}&xsec_source=app_share&type=video",
            f"https://www.rednote.com/discovery/item/{note_id}?xsec_token={t}&xsec_source=pc_share",
            f"https://www.rednote.com/explore/{note_id}?xsec_token={t}&xsec_source=app_share&type=video",
            f"https://www.xiaohongshu.com/discovery/item/{note_id}?xsec_token={t}&xsec_source=app_share&type=video",
            f"https://www.xiaohongshu.com/explore/{note_id}?xsec_token={t}&xsec_source=pc_share",
        ]
    if resolved and resolved not in pages:
        pages.append(resolved)
    return pages


def fetch_page(url, headers=None):
    # 不带 Cookie 是关键，带了反而容易跳登录页
    req = urllib.request.Request(url, headers=headers or HEADERS)
    with urllib.request.urlopen(req, timeout=25) as r:
        final_path = urllib.parse.urlparse(r.geturl()).path
        data = r.read().decode("utf-8", "ignore")
    if "/login" in final_path:
        return None
    if "masterUrl" not in data and "og:video" not in data:
        return None
    return data


def unescape_url(u):
    u = html.unescape(u)
    u = u.replace("\\u002F", "/").replace("\\/", "/").replace("\\u0026", "&")
    if u.startswith("//"):
        u = "https:" + u
    if u.startswith("http://"):
        u = "https://" + u[len("http://"):]
    return u


def parse_streams(page):
    """提取全部候选视频流，按文件大小/分辨率选最高清的一条。"""
    streams, seen = [], set()
    for m in re.finditer(r'"masterUrl"\s*:\s*"([^"]+)"', page):
        url = unescape_url(m.group(1))
        if url in seen or ".mp4" not in url:
            continue
        seen.add(url)
        snippet = page[m.start(): m.start() + 3000]

        def num(key):
            mm = re.search(rf'"{key}"\s*:\s*(\d+)', snippet)
            return int(mm.group(1)) if mm else 0

        backups = []
        bm = re.search(r'"backupUrls"\s*:\s*\[(.*?)\]', snippet, re.S)
        if bm:
            backups = [unescape_url(x) for x in re.findall(r'"([^"]+\.mp4[^"]*)"', bm.group(1))]
        streams.append({
            "url": url,
            "backups": backups,
            "size": num("size"),
            "width": num("width"),
            "height": num("height"),
            "bitrate": num("avgBitrate") or num("videoBitrate"),
            "duration_ms": num("duration"),
        })

    if not streams:
        m = re.search(r'<meta[^>]+property="og:video"[^>]+content="([^"]+)"', page)
        if m:
            streams.append({"url": unescape_url(m.group(1)), "backups": [],
                            "size": 0, "width": 0, "height": 0,
                            "bitrate": 0, "duration_ms": 0})
    streams.sort(key=lambda s: (s["size"], s["width"] * s["height"], s["bitrate"]),
                 reverse=True)
    return streams


def parse_title(page):
    m = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]*)"', page)
    if not m:
        m = re.search(r"<title>(.*?)</title>", page, re.S)
    title = html.unescape(m.group(1)).strip() if m else "小红书视频"
    title = re.sub(r"\s*[-–]\s*(rednote|小红书).*$", "", title, flags=re.I)
    return title or "小红书视频"


def parse_duration(page, stream):
    if stream.get("duration_ms"):
        return stream["duration_ms"] / 1000
    m = re.search(r'og:videotime"\s+content="(\d+):(\d+)(?::(\d+))?"', page)
    if m:
        a, b, c = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        return a * 3600 + b * 60 + c if m.group(3) else a * 60 + b
    return 0


def resolve_stream(url):
    note_id, token, resolved = resolve_note(url)
    last_err = None
    for page_url in candidate_pages(note_id, token, resolved):
        page = None
        for headers in UA_PROFILES:  # 桌面 UA 优先，移动 UA 兜底
            try:
                page = fetch_page(page_url, headers)
            except Exception as e:
                last_err, page = e, None
            if page:
                break
        if not page:
            continue
        streams = parse_streams(page)
        if streams:
            best = streams[0]
            return {
                "note_id": note_id,
                "title": parse_title(page),
                "duration": parse_duration(page, best),
                "stream": best,
            }
    raise RuntimeError(
        "所有页面都跳到了登录页或没找到视频流。分享令牌可能已过期，"
        "请从小红书 App 重新分享一次链接再试。"
        + (f"（最后错误：{last_err}）" if last_err else "")
    )


# ---------------------------------------------------------------- 下载与抽音频

def download(urls, dest, expected_size=0):
    """下载到 dest，支持 .part 断点续传；主链失败自动换备用链。"""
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
                if done and r.status != 206:  # 服务器不支持续传，从头来
                    done = 0
                total = expected_size or (
                    done + int(r.headers.get("Content-Length") or 0))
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
            if expected_size and os.path.getsize(part) != expected_size:
                raise IOError(
                    f"文件大小不符（{os.path.getsize(part)} != {expected_size}），"
                    "已保留 .part，重跑可续传。")
            os.replace(part, dest)
            return dest
        except Exception as e:
            last_err = e
            print(f"\n  这条直链失败（{e}），换备用链…")
    raise RuntimeError(f"下载失败：{last_err}")


def extract_audio(video_path, mp3_path, title, bitrate="128k"):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    cmd = [ffmpeg, "-y", "-v", "error", "-i", video_path, "-vn",
           "-codec:a", "libmp3lame", "-b:a", bitrate,
           "-metadata", f"title={title}", mp3_path]
    subprocess.run(cmd, check=True)
    return mp3_path


# ---------------------------------------------------------------- 主流程

def process(url, out_dir, audio_only=False, video_only=False,
            dry_run=False, bitrate="128k"):
    print(f"解析链接：{urllib.parse.urlparse(url).netloc}/…")
    info = resolve_stream(url)
    s = info["stream"]
    print(f"  标题：{info['title']}")
    print(f"  时长：{human_duration(info['duration'])}   "
          f"分辨率：{s['width']}x{s['height']}   大小：{human_size(s['size'])}")
    if dry_run:
        print("  [dry-run] 解析成功，未下载。")
        return []

    os.makedirs(out_dir, exist_ok=True)
    base = sanitize_filename(info["title"])
    video_path = os.path.join(out_dir, base + ".mp4")
    mp3_path = os.path.join(out_dir, base + ".mp3")
    results = []

    if audio_only and not shutil.which("ffmpeg"):
        raise RuntimeError("只提取音频需要 ffmpeg，但本机没找到。"
                           "Mac: brew install ffmpeg；Windows: winget install ffmpeg")

    # 已有同名同大小文件则跳过下载
    if os.path.exists(video_path) and s["size"] and \
            os.path.getsize(video_path) == s["size"]:
        print(f"  视频已存在，跳过下载：{video_path}")
    else:
        if os.path.exists(video_path):
            video_path = unique_path(video_path)
            mp3_path = os.path.splitext(video_path)[0] + ".mp3"
        download([s["url"]] + s["backups"], video_path, s["size"])
        print(f"  视频已保存：{video_path}（{human_size(os.path.getsize(video_path))}）")

    if not video_only:
        mp3 = extract_audio(video_path, unique_path(mp3_path)
                            if os.path.exists(mp3_path) else mp3_path,
                            info["title"], bitrate)
        if mp3:
            print(f"  音频已保存：{mp3}（{human_size(os.path.getsize(mp3))}）")
            results.append(mp3)
        else:
            print("  ⚠ 没找到 ffmpeg，音频未提取。装好后重跑即可"
                  "（Mac: brew install ffmpeg；Windows: winget install ffmpeg）")

    if audio_only:
        os.remove(video_path)
        print("  已按 --audio-only 删除视频，只保留 MP3。")
    else:
        results.insert(0, video_path)
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description="小红书视频/音频提取")
    ap.add_argument("text", nargs="*", help="分享链接或整段分享文案，可多个")
    ap.add_argument("-o", "--output", default="xhs_downloads", help="输出目录")
    ap.add_argument("--audio-only", action="store_true", help="只要 MP3")
    ap.add_argument("--video-only", action="store_true", help="只要 MP4")
    ap.add_argument("--dry-run", action="store_true", help="只解析不下载")
    ap.add_argument("--bitrate", default="128k", help="MP3 码率，默认 128k")
    args = ap.parse_args(argv)

    urls = extract_urls(" ".join(args.text))
    if not urls:
        print("把小红书分享文案或链接粘贴进来，回车确认：")
        urls = extract_urls(input("> ").strip())
    if not urls:
        print("没找到小红书链接。")
        return 2

    failed = 0
    for url in urls:
        try:
            process(url, args.output, args.audio_only, args.video_only,
                    args.dry_run, args.bitrate)
        except Exception as e:
            failed += 1
            print(f"✗ 失败：{e}")
    print("全部完成。" if not failed else f"完成，但有 {failed} 条失败。")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
