#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
哔哩哔哩音频提取脚本（零第三方依赖，仅用 Python 标准库）

用法：
    python3 bili_extract.py "分享文案或链接"
    python3 bili_extract.py https://b23.tv/xxxx --mp3-only
    python3 bili_extract.py BV1xxxxxxxxx --video
    python3 bili_extract.py <链接> --dry-run

原理（2027-01 实测）：
    1. 解析 b23.tv 短链跳转，拿到 BV 号；
    2. 网页和 view 接口会被 412 风控挡住，但 pagelist 接口可用，
       用它拿 cid、标题、时长；
    3. playurl 接口（fnval=16）返回 DASH 音视频流列表，
       选带宽最高的音频流（未登录通常最高约 192–216kbps AAC）；
    4. CDN 对普通 GET 可能返回 403，带 Range 头下载即可；
    5. 原始音频是 AAC（.m4a），再用 ffmpeg 转一份 MP3 方便通用播放。

注意：
    - 转 MP3 / 合并视频需要本机装有 ffmpeg；没有则只保留原始 m4a。
    - 未登录只能拿到有限清晰度；大会员/付费内容不在处理范围。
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

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9",
}


def extract_target(text):
    """从分享文案里抠出 BV 号 / av 号 / b23 链接，返回 (kind, value, page)。"""
    text = text or ""
    page = 1
    m = re.search(r"[?&]p=(\d+)", text)
    if m:
        page = int(m.group(1))
    m = re.search(r"(BV[0-9A-Za-z]{10})", text)
    if m:
        return "bvid", m.group(1), page
    m = re.search(r"\bav(\d+)\b", text, re.I)
    if m:
        return "aid", m.group(1), page
    m = re.search(r"https?://b23\.tv/[0-9A-Za-z]+", text)
    if m:
        return "short", m.group(0), page
    m = re.search(r"https?://(?:www\.)?bilibili\.com/video/[^\s，。；、）】\"'<>]+", text)
    if m:
        return "url", m.group(0), page
    return None, None, page


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def resolve_bvid(text):
    kind, value, page = extract_target(text)
    if kind == "bvid":
        return value, None, page
    if kind == "aid":
        return None, value, page
    if kind in ("short", "url"):
        opener = urllib.request.build_opener(NoRedirect)
        try:
            opener.open(urllib.request.Request(value, headers=HEADERS), timeout=25)
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location") or ""
            kind2, value2, page2 = extract_target(loc)
            if kind2 == "bvid":
                return value2, None, page2 if page2 != 1 else page
            if kind2 == "aid":
                return None, value2, page
        # 兜底：跟随跳转看最终 URL
        with urllib.request.urlopen(
                urllib.request.Request(value, headers=HEADERS), timeout=25) as r:
            kind2, value2, _ = extract_target(r.geturl())
            if kind2 == "bvid":
                return value2, None, page
    raise RuntimeError("没能从输入里解析出 BV/av 号，请确认是哔哩哔哩分享链接。")


def api_get(url, referer):
    headers = dict(HEADERS, Referer=referer)
    with urllib.request.urlopen(
            urllib.request.Request(url, headers=headers), timeout=25) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def sanitize_filename(name, max_len=80):
    name = html.unescape(name or "").strip()
    name = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:max_len].strip(" .") or "哔哩哔哩音频"


def human_size(n):
    if not n:
        return "未知大小"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f}{unit}" if unit != "B" else f"{int(n)}B"
        n /= 1024


def human_duration(sec):
    sec = int(sec or 0)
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


def download(urls, dest, referer):
    """带 Range 头下载（CDN 普通 GET 可能 403），支持 .part 续传与备用链。"""
    part = dest + ".part"
    last_err = None
    for url in urls:
        try:
            done = os.path.getsize(part) if os.path.exists(part) else 0
            headers = dict(HEADERS, Referer=referer, Range=f"bytes={done}-")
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


def process(text, out_dir, mp3_only=False, m4a_only=False,
            want_video=False, dry_run=False, bitrate="256k"):
    bvid, aid, page = resolve_bvid(text)
    ident = f"bvid={bvid}" if bvid else f"aid={aid}"
    referer = f"https://www.bilibili.com/video/{bvid or 'av' + str(aid)}"
    print(f"解析：{bvid or 'av' + str(aid)}，第 {page} P")

    pages = api_get(f"https://api.bilibili.com/x/player/pagelist?{ident}", referer)
    if pages.get("code") != 0 or not pages.get("data"):
        raise RuntimeError(f"pagelist 接口失败：{pages.get('message')}")
    plist = pages["data"]
    if page < 1 or page > len(plist):
        raise RuntimeError(f"只有 {len(plist)} P，没有第 {page} P。")
    part = plist[page - 1]
    cid, title, duration = part["cid"], part.get("part") or "哔哩哔哩音频", part.get("duration")
    print(f"  标题：{title}")
    print(f"  时长：{human_duration(duration)}   共 {len(plist)} P")

    play = api_get(
        f"https://api.bilibili.com/x/player/playurl?{ident}&cid={cid}"
        "&qn=0&fnval=16&fnver=0&fourk=1", referer)
    if play.get("code") != 0:
        raise RuntimeError(f"playurl 接口失败：{play.get('message')}")
    dash = (play.get("data") or {}).get("dash") or {}
    audios = dash.get("audio") or []
    if not audios:
        raise RuntimeError("没拿到音频流（可能是付费/大会员内容或接口变更）。")
    best_audio = max(audios, key=lambda a: a.get("bandwidth") or 0)
    print(f"  最高音频流：{best_audio.get('bandwidth', 0) / 1000:.0f}kbps "
          f"{best_audio.get('codecs', '')}（共 {len(audios)} 档）")
    if dry_run:
        print("  [dry-run] 解析成功，未下载。")
        return []

    os.makedirs(out_dir, exist_ok=True)
    base = sanitize_filename(title)
    m4a_path = unique_path(os.path.join(out_dir, base + ".m4a"))
    download([best_audio["baseUrl"]] + (best_audio.get("backupUrl") or []),
             m4a_path, referer)
    print(f"  原始音频已保存：{m4a_path}（{human_size(os.path.getsize(m4a_path))}）")
    results = [m4a_path]

    ffmpeg = shutil.which("ffmpeg")
    if not m4a_only:
        if ffmpeg:
            mp3_path = unique_path(os.path.join(out_dir, base + ".mp3"))
            subprocess.run([ffmpeg, "-y", "-v", "error", "-i", m4a_path,
                            "-codec:a", "libmp3lame", "-b:a", bitrate,
                            "-metadata", f"title={title}", mp3_path], check=True)
            print(f"  MP3 已保存：{mp3_path}（{human_size(os.path.getsize(mp3_path))}）")
            results.append(mp3_path)
            if mp3_only:
                os.remove(m4a_path)
                results.remove(m4a_path)
        else:
            print("  ⚠ 没找到 ffmpeg，跳过 MP3 转换"
                  "（Mac: brew install ffmpeg；Windows: winget install ffmpeg）")

    if want_video:
        videos = dash.get("video") or []
        if not videos:
            print("  ⚠ 没拿到视频流，只保留音频。")
        elif not ffmpeg:
            print("  ⚠ 合并视频需要 ffmpeg，已跳过。")
        else:
            best_video = max(videos, key=lambda v: (v.get("height") or 0,
                                                     v.get("bandwidth") or 0))
            print(f"  最高视频流：{best_video.get('width')}x{best_video.get('height')}")
            v_tmp = os.path.join(out_dir, base + ".video.m4s")
            download([best_video["baseUrl"]] + (best_video.get("backupUrl") or []),
                     v_tmp, referer)
            mp4_path = unique_path(os.path.join(out_dir, base + ".mp4"))
            subprocess.run([ffmpeg, "-y", "-v", "error", "-i", v_tmp,
                            "-i", m4a_path, "-c", "copy", mp4_path], check=True)
            os.remove(v_tmp)
            print(f"  视频已保存：{mp4_path}（{human_size(os.path.getsize(mp4_path))}）")
            results.append(mp4_path)
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description="哔哩哔哩音频提取")
    ap.add_argument("text", nargs="*", help="分享链接/文案/BV号，可多个")
    ap.add_argument("-o", "--output", default="bili_downloads", help="输出目录")
    ap.add_argument("--mp3-only", action="store_true", help="只要 MP3")
    ap.add_argument("--m4a-only", action="store_true", help="只要原始 m4a")
    ap.add_argument("--video", action="store_true", help="同时合并出 MP4 视频")
    ap.add_argument("--dry-run", action="store_true", help="只解析不下载")
    ap.add_argument("--bitrate", default="256k", help="MP3 码率，默认 256k")
    args = ap.parse_args(argv)

    inputs = args.text
    if not inputs:
        print("把哔哩哔哩分享文案或链接粘贴进来，回车确认：")
        inputs = [input("> ").strip()]
    if not any(inputs):
        print("没有输入。")
        return 2

    failed = 0
    for text in inputs:
        try:
            process(text, args.output, args.mp3_only, args.m4a_only,
                    args.video, args.dry_run, args.bitrate)
        except Exception as e:
            failed += 1
            print(f"✗ 失败：{e}")
    print("全部完成。" if not failed else f"完成，但有 {failed} 条失败。")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
