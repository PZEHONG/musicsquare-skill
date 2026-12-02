# 皮卡丘的音乐站：站点能力与交互分析

- 站点：<https://charlespikachu.github.io/musicsquare/>
- 标题：`皮卡丘的音乐站 - Pikachu Music`
- 作者标注：`Zhenchao Jin + GPT 5.1`
- 分析日期：2026-12-02
- 页面形态：单页静态站，`index.html` 约 117 KB，样式与全部逻辑内联；无自有后端、无构建产物、无 Service Worker。
- 结论先行：**它本质是一个“多源公开音乐 API 的浏览器客户端”**。搜索、取流、歌词都发生在浏览器里，站点只负责 UI、播放队列和 localStorage 歌单。因此复用其能力不需要浏览器自动化，直接复刻它的接口调用更稳定。

---

## 1. 页面结构与核心交互

### 1.1 顶栏

| 元素 | 行为 |
|---|---|
| 皮卡丘头像 + 标题 | 装饰；头像来自同目录 `pikachu.gif` |
| 中 / EN 切换 | 全站文案切换，写入 `localStorage["pikachu-music-lang"]` |
| 快捷键提示 / ⌨️ 按钮 | 打开快捷键说明弹窗 |
| 背景粒子 canvas | 装饰性动画，与业务无关 |

### 1.2 左栏：歌曲搜索

| 元素 | 行为 |
|---|---|
| 搜索框 | 回车或点“搜索”触发；`/` 聚焦 |
| 源复选框 | 网易云、QQ、酷我、JOOX；默认前三项勾选，JOOX 默认关闭 |
| 每源条数 | 5 / 10 / 20 / 30，默认 10 |
| 加载更多 | 每个源页码 +1，追加结果 |
| 状态行 | 搜索中 / 完成 / 无源 / 结果数 |
| 结果列表 | 迷你列表，点击即播放；源之间**交错排序**（netease → qq → kuwo → joox 轮询） |

搜索不是“一个聚合 API”，而是四个独立请求并发/顺序发出，结果写入同一个 `state.searchResults`，按 `displayIndex` 分组后交错。

### 1.3 中栏：播放器

| 元素 | 行为 |
|---|---|
| 封面 / 占位唱片 | 有 `cover` 显示封面，否则显示 CSS 唱片 |
| 歌名 / 歌手 / 源标签 / 音质标签 | 音质标签为 `LOSSLESS` 或 `320K`，**由文件扩展名推断，不是实测码率** |
| 收藏 ❤ / 下载 ⬇ | 收藏写入 localStorage；下载只是 `window.open(audioUrl)`，不在站内落盘 |
| 播放 / 暂停 | `HTMLAudioElement`；空格键 |
| 上一首 / 下一首 | `N` / `P`；支持列表循环、单曲循环、随机 |
| 进度条 | 点击/拖动 seek；左右方向键 ±5s |
| 音量 | 滑块；上下方向键 ±0.05；`M` 静音 |
| 歌词区 | LRC 解析、按时间高亮、平滑滚动；`L` 切换另一种霓虹样式 |
| 状态胶囊 | Idle / Loading audio / Playing / Paused |

播放流程：点击结果 → `ensureTrackDetails(track)` 按源补全 `audioUrl` / `lrc` → `audio.src=...` → `audio.play()`。若没有 `audioUrl`，Toast 报“播放失败”。

### 1.4 右栏：播放列表

三个 tab：

1. **搜索结果**：当前搜索的聚合列表。
2. **我的收藏**：localStorage 中的 `favorites`。
3. **自建歌单**：可新建、删除、选择歌单、把当前歌曲加入、导入/导出 JSON。

播放模式：列表循环 / 单曲循环 / 随机。播放上下文记录 `{type, index, playlistId}`，上一首/下一首在该上下文内移动。

### 1.5 快捷键

`Space` 播放/暂停、`←/→` 前后 5 秒、`↑/↓` 音量、`N/P` 切歌、`F` 收藏、`L` 歌词特效、`M` 静音、`/` 聚焦搜索、`Esc` 关闭弹窗。

### 1.6 本地持久化

| Key | 内容 |
|---|---|
| `pikachu-music-library-v1` | `{version:1, savedAt, favorites:[], playlists:[{id,name,tracks:[]}]}` |
| `pikachu-music-lang` | `zh` / `en` |

歌单导出文件名：`pikachu-music-playlists-YYYY-MM-DD.json`。导入时按 `uid` 合并去重；`source === "migu"` 的旧数据会被丢弃。

---

## 2. 数据流：四个源各自怎么工作

| 源 | 搜索 | 取流 | 歌词 | 站点实现要点 |
|---|---|---|---|---|
| 网易云 | `api.qijieya.cn/meting` 的 `type=search` | 同服务 `type=url&id=` | 同服务 `type=lrc&id=` | 搜索结果的 `url` 里带 `id`，站点从中解析 `songid`；详情阶段只补歌词与音质标签 |
| QQ音乐 | `tang.api.s01s.cn/music_open_api.php?msg=&type=json` | 同接口 `&mid=` 返回 `song_play_url_*` | 详情字段 `song_lyric` | 搜索只拿 `song_mid` 列表；详情按 `msg + mid` 再请求 |
| 酷我 | `oiapi.net/api/Kuwo?msg=&page=1&limit=` | 同接口 `&n=<序号>&br=` | 无 | 详情接口**按关键词重新搜索并取第 n 条**，不是按 rid 查询 |
| JOOX | `apicx.asia/api/joox_music?msg=&token=&br=4` | 同接口 `&n=<序号>` 的 `播放链接` 字典 | 详情字段 `歌词内容` | token 由站点前端提供；详情按 `msg + n` 重新搜索 |

### 2.1 站点自身的音质选择

- 酷我：`br=1` 请求无损；详情返回 `format/bitrate/level`。
- JOOX：`br=4`；详情返回多档 `播放链接`（母带、无损、Hi-Res、Atmos、OGG/MP3/AAC 各码率）。站点按固定顺序挑第一个能被 `HEAD` 或 `Range` 探活的链接。
- 网易云：搜索结果 URL 的后缀决定 `LOSSLESS` / `320K` 标签；没有真实码率校验。
- QQ：按 `sq → pq → accom → hq → standard → fq` 优先级取第一个非空 URL。

**关键陷阱**：站点的“320K”只是“扩展名不是 flac/wav/ape/alac/aiff”时的默认文案。一个 128K MP3 也会显示 320K。复用时应以 ffprobe 实测为准。

---

## 3. 实测可用性（2026-12-02，当前网络）

| 能力 | 网易云 | QQ音乐 | 酷我 | JOOX |
|---|---|---|---|---|
| 搜索 | ✅ 站点接口返回 `[]`，官方 web 搜索可回退 | ❌ TLS 握手失败 | ✅ | ✅ |
| 取流 | ⚠️ 部分免费曲可；大量 `code=-110` | ❌ 不可达 | ✅ FLAC/MP3/OGG/AAC | ✅ 多档，含 FLAC |
| 歌词 | ✅ 官方接口 / qijieya 均可 | 代码已实现，当前不可达 | ❌ 接口不返回 | ✅ |
| 音频探测 | — | — | Range 206，`audio/x-flac` | Range 206，`audio/flac` / `audio/mpeg` |

补充观察：

- `api.qijieya.cn` 的网易云搜索对多个关键词均返回 `[]`（HTTP 200），但 `type=lrc` 仍可用；官方 `music.163.com/api/search/get/web` 可用。
- 网易云 `song/media/outer/url` 对多数歌曲返回 404 页面；官方 `song/enhance/player/url` 能返回真实 URL，但 VIP/版权曲为 `null`。
- QQ 域名 `tang.api.s01s.cn` 在本机无论走代理还是直连、curl 还是 Python，均 `TLS: UNEXPECTED_EOF_WHILE_READING` / `schannel handshake failed`；HTTP 则为空响应。判断为端点/网络侧不可达，不是本 skill 的参数问题。
- 酷我搜索的 `limit` 上限约 30；请求 30 有时只返回 18 条。详情 `n` 超过实际列表长度时 `data` 为 `null`。
- JOOX 搜索最多约 16 条（与 `limit` 无关）；无结果时返回 **HTTP 500 + JSON `code:500`**，不是空数组。
- JOOX 直链是带 `vkey` 的短时效 URL；酷我直链也带签名。解析后应立即下载，不能缓存。
- 站点导出歌单不含 `audioUrl`，只含 `uid/source/keyword/displayIndex/songid/...`；重新播放时必须重新解析。

---

## 4. 为什么封装成 CLI 而不是浏览器自动化

1. **站点没有自有后端**：所有能力等价于几个公开 HTTP 接口，直接调用比驱动 DOM 更稳定、更省资源。
2. **无登录、无验证码、无 WebSocket**：不需要浏览器会话。
3. **UI 状态不是复用重点**：收藏/自建歌单是 localStorage，跨设备无同步；真正可复用的是“搜索 → 解析 → 下载/歌词 → 歌单 JSON”。
4. **可验证性**：CLI 能对下载文件做 SHA256、容器头、ffprobe 校验；浏览器点击无法给出这些证据。
5. **可回退**：单源失败可降级到其他源，浏览器页面只能 Toast 报错。

因此本 skill 暴露的是**站点能力的无界面版本**，而不是“模拟点击”。

---

## 5. 未被封装的站点交互（有意为之）

| 站点交互 | 原因 | 替代方式 |
|---|---|---|
| 实际播放音频 | CLI 无音频输出，且服务端/无头环境不可靠 | 把 `resolve` 返回的 `stream.url` 交给播放器；或先 `download` |
| 歌词高亮/霓虹特效 | 纯前端视觉 | 只输出 LRC/SRT/TXT |
| 收藏/自建歌单的浏览器本地状态 | 无服务端，无法跨会话稳定读取 | 用 `playlist export/import` 的站点兼容 JSON 作为交换格式 |
| 粒子背景、语言切换、快捷键 | 展示层 | 与复用无关 |
| “加载更多”深分页 | 详情接口按 `keyword + 序号` 重查，翻页后序号会漂移，站点自身也可能解析到错误歌曲 | 每源最多取 30 条，用 `--from` 固定 locator |

---

## 6. 对 skill 设计的直接影响

1. **必须携带 locator**：酷我/JOOX/QQ 的详情接口不接受 track id，只接受 `keyword + index`。因此搜索结果里必须保存 `locator`，调用方必须原样回传。
2. **必须做源级隔离**：一个源 TLS 失败不能让整个搜索失败；返回 partial success + warnings。
3. **必须做直链即时性**：签名 URL 不能缓存，`resolve` 与 `download` 要尽量连续执行。
4. **必须做音质复核**：站点标签不可信，下载后用容器头 + ffprobe 复核。
5. **必须保留站点歌单格式**：这样用户可以继续把 JSON 导回站点，形成闭环。
6. **必须提供 doctor**：公开接口随时可能变更，调用前用固定关键词做一次端到端体检。
