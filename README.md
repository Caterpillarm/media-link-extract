# media-link-extract

把**小红书 / 哔哩哔哩 / 抖音**的分享链接变成本地的视频和音频文件。零第三方依赖，只需要 Python 3；转 MP3、合并视频另外需要 [ffmpeg](https://ffmpeg.org/)。

最初是为两个真实需求写的：娃循环播放的小红书 ABC 字母歌合集要抽音频，以及 B 站录音棚试听视频只要声音。整段分享文案可以直接粘贴，脚本自己抠链接。

## 快速开始

```bash
git clone https://github.com/Caterpillarm/media-link-extract.git
cd media-link-extract

# 统一入口：自动识别平台
python3 extract.py "救命！…… https://xhslink.com/o/xxxx 复制一下，跳转【小红书】……"
python3 extract.py "【陈小春《白日梦醒》百万豪装录音棚大声听-哔哩哔哩】 https://b23.tv/xxxx"
python3 extract.py "0.02 复制打开抖音，看看【李子译的作品】…… https://v.douyin.com/xxxx/ …"

# 不带参数：交互粘贴
python3 extract.py
```

也可以双击启动器粘贴链接：Mac 用 `提取.command`（首次可能要在「系统设置 → 隐私与安全性」里允许打开），Windows 用 `提取.bat`（需已装 Python 3 并勾选 Add to PATH）。

没装 ffmpeg 时：Mac `brew install ffmpeg`，Windows `winget install ffmpeg`。没有 ffmpeg 也能下原始文件，只是跳过 MP3 转换并给出提示。

## 输出什么

| 平台 | 默认输出 | 说明 |
|---|---|---|
| 小红书 | `MP4 + MP3` | MP4 是 CDN 原始流，不转码不压缩；MP3 由 ffmpeg 抽取，默认 128kbps |
| 哔哩哔哩 | `m4a + MP3` | m4a 是 DASH 原始音频流（AAC，未登录最高约 192–216kbps）；MP3 默认 256kbps |
| 抖音 | `MP4 + MP3` | MP4 默认无水印流；MP3 由 ffmpeg 抽取，默认 128kbps；图文笔记下载图片 |

文件默认存到 `downloads/`（统一入口）或各脚本自己的目录，文件名取笔记/视频标题，同名自动加序号不覆盖。大文件中断后重跑同一链接会从 `.part` 断点续传。

## 平台脚本与选项

### 小红书 `xhs_extract.py`

```bash
python3 xhs_extract.py "分享文案或链接"            # MP4 + MP3
python3 xhs_extract.py <链接> --audio-only        # 只要 MP3
python3 xhs_extract.py <链接> --video-only        # 只要 MP4
python3 xhs_extract.py <链接> -o ~/Music          # 指定输出目录
python3 xhs_extract.py <链接> --bitrate 192k      # MP3 码率
python3 xhs_extract.py <链接> --dry-run           # 只解析标题/时长/大小
```

一次粘贴多个链接会逐个处理。

### 哔哩哔哩 `bili_extract.py`

```bash
python3 bili_extract.py "分享文案或链接"           # m4a + MP3
python3 bili_extract.py BV1xxxxxxxxx --mp3-only   # 只要 MP3
python3 bili_extract.py <链接> --m4a-only         # 只要原始音频
python3 bili_extract.py <链接> --video            # 同时合并出 MP4
python3 bili_extract.py "https://www.bilibili.com/video/BVxxxx?p=2"  # 多 P 选集
python3 bili_extract.py <链接> --dry-run
```

### 抖音 `douyin_extract.py`

```bash
python3 douyin_extract.py "分享文案或链接"          # 无水印 MP4 + MP3
python3 douyin_extract.py <链接> --audio-only      # 只要 MP3
python3 douyin_extract.py <链接> --video-only      # 只要 MP4
python3 douyin_extract.py <链接> --watermark       # 带水印原始流（码率略高、多约3秒片尾）
python3 douyin_extract.py <链接> --dry-run
```

## 原理

### 小红书

1. 解析 `xhslink.com` 短链的 302 跳转，拿到笔记 ID 与分享令牌 `xsec_token`（令牌只在内部使用，不打印、不落盘）；
2. 依次尝试 rednote / xiaohongshu 的 discovery、explore 页面——**不带 Cookie**，带了反而容易跳登录页；实测最稳的是 `rednote.com/discovery/item/<ID>?xsec_source=app_share`；
3. 桌面 UA 有时被风控跳登录、移动 UA 反而能过，所以先桌面（画质优先）、再移动（成功率优先）轮换；移动端拿到的流码率可能低一档（同分辨率、文件更小）；
4. 从服务端渲染页面源码的 `__INITIAL_STATE__` / `og:video` 里提取 CDN 直链 `masterUrl`，多条流时选文件最大的一条，主链失败自动换备用链；
5. 直接下载原始 MP4，再用 ffmpeg 抽 MP3。

### 哔哩哔哩

1. 解析 `b23.tv` 短链跳转，拿到 BV 号（也支持直接输入 BV/av 号）；
2. 视频网页和 view 接口在部分网络环境会被 412 风控挡住，但 `x/player/pagelist` 接口可用，用它拿 cid、标题、时长；
3. `x/player/playurl`（`fnval=16`）返回 DASH 音视频流列表，选带宽最高的音频流；
4. CDN 对普通 GET 可能返回 403，**带 `Range` 头下载**即可，同时天然支持断点续传；
5. 原始音频是 AAC（`.m4a`），再用 ffmpeg 转一份 MP3；`--video` 时把最高视频流与音频流无损合并为 MP4。

### 抖音

1. 解析 `v.douyin.com` 短链跳转，拿到作品 ID（aweme_id）；
2. 用移动端 UA 打开 `iesdouyin.com/share/video/<ID>` 分享页，页面源码的 `window._ROUTER_DATA` 里有完整作品 JSON（标题、作者、时长、播放地址）；图文笔记走 `share/note/<ID>`，下载图片；
3. `video.play_addr.url_list` 是带水印播放地址（路径含 `playwm`），把 `playwm` 换成 `play` 即为无水印流——时长为作品本身，带水印版通常多约 3 秒片尾、码率略高，所以默认无水印、`--watermark` 可切回，任一失败自动换另一条；
4. 直接下载 MP4，再用 ffmpeg 抽 MP3。分享页给的宽高是源分辨率，实际流常见为 720p 档。

## 失效时怎么办

- **小红书全部跳登录页**：分享令牌过期或平台改了风控。先从 App 重新分享一次新链接再试。
- **B 站接口报错 / 没音频流**：可能是大会员、付费或地区限制内容，未登录拿不到；也可能是接口变更，看脚本打印的错误信息定位。
- **抖音分享页没作品数据**：私密、已删除或地区限制的作品拿不到；先确认链接在 App 里能正常打开，再重新分享一次。
- **只有原始文件没 MP3**：本机没装 ffmpeg，装好后重跑即可，已下载的文件不会重复下载（小红书）。

## 边界

- 不处理 DRM 加密、付费墙后的内容，不需要也不使用任何账号 Cookie；
- 未登录能拿到的清晰度有限（B 站视频通常最高 720P、音频约 216kbps）；
- 仅供个人保存自己有权访问的内容，请尊重原作者与平台规则。

## 文件一览

| 文件 | 作用 |
|---|---|
| `extract.py` | 统一入口，自动识别平台 |
| `xhs_extract.py` | 小红书提取 |
| `bili_extract.py` | 哔哩哔哩提取 |
| `douyin_extract.py` | 抖音提取 |
| `提取.command` / `提取.bat` | Mac / Windows 双击启动器 |

## License

[MIT](LICENSE)
