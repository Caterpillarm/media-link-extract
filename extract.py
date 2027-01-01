#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
统一入口：粘贴分享文案/链接，自动识别平台并提取。

    python3 extract.py "分享文案或链接"          # 小红书/抖音出 MP4+MP3，B站出 m4a+MP3
    python3 extract.py <链接> --audio-only      # 只要音频
    python3 extract.py                          # 交互粘贴

平台专属选项（--video、--watermark 等）请直接用各平台脚本。
"""

import argparse
import re
import sys

import bili_extract
import douyin_extract
import xhs_extract


def detect(text):
    if re.search(r"xhslink\.com|xiaohongshu\.com|rednote\.com", text or "", re.I):
        return "xhs"
    if re.search(r"b23\.tv|bilibili\.com|\bBV[0-9A-Za-z]{10}\b|\bav\d+\b",
                 text or "", re.I):
        return "bili"
    if re.search(r"douyin\.com", text or "", re.I):
        return "douyin"
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="分享链接视频/音频提取（自动识别平台）")
    ap.add_argument("text", nargs="*", help="分享链接或整段分享文案")
    ap.add_argument("-o", "--output", default="downloads", help="输出目录")
    ap.add_argument("--audio-only", action="store_true", help="只要音频")
    ap.add_argument("--dry-run", action="store_true", help="只解析不下载")
    args = ap.parse_args(argv)

    text = " ".join(args.text).strip()
    if not text:
        print("把小红书、哔哩哔哩或抖音的分享文案/链接粘贴进来，回车确认：")
        text = input("> ").strip()

    platform = detect(text)
    try:
        if platform == "xhs":
            urls = xhs_extract.extract_urls(text)
            for url in urls:
                xhs_extract.process(url, args.output,
                                    audio_only=args.audio_only,
                                    dry_run=args.dry_run)
        elif platform == "douyin":
            for url in douyin_extract.extract_urls(text):
                douyin_extract.process(url, args.output,
                                       audio_only=args.audio_only,
                                       dry_run=args.dry_run)
        elif platform == "bili":
            bili_extract.process(text, args.output,
                                 mp3_only=args.audio_only,
                                 dry_run=args.dry_run)
        else:
            print("没识别出平台。目前支持小红书（xhslink）、"
                  "哔哩哔哩（b23.tv/BV号）和抖音（v.douyin.com）链接。")
            return 2
    except Exception as e:
        print(f"✗ 失败：{e}")
        return 1
    print("全部完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
