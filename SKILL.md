---
name: musicsquare
description: "封装 https://charlespikachu.github.io/musicsquare/（皮卡丘的音乐站 / Pikachu Music）的多源音乐检索能力：按歌名或歌手在网易云、QQ音乐、酷我、JOOX 搜索，解析可播放直链，下载并校验 MP3/FLAC/OGG，抓取 LRC 歌词并转 SRT/TXT，导入导出站点兼容歌单 JSON 与 M3U8。当用户说『用皮卡丘音乐站搜歌』『musicsquare』『搜某首歌的 mp3/flac』『拿音乐直链』『下载酷我/JOOX/网易云歌曲』『找 LRC 歌词/转 SRT』『把歌单转成站点 JSON/M3U8』『检查音乐源是否可用』时使用。"
when_to_use: 用户需要一个可脚本化的音乐检索/取流/下载/歌词/歌单转换工具，尤其是要复用皮卡丘音乐站的四源搜索能力，或指定酷我、JOOX、网易云、QQ音乐中的某个源；也包括排查“为什么某首歌下载不了/只有 320K/歌词没有/酷我解析错歌/QQ 源连不上”。
tags: [musicsquare, 皮卡丘音乐站, 音乐, 搜歌, 下载歌曲, 音乐直链, 歌词, LRC, SRT, 歌单, M3U8, 网易云, 酷我, JOOX, QQ音乐, BGM, skill]
agent_created: true
---

# 皮卡丘的音乐站 · 多源音乐检索 Skill

- **对应站点**：<https://charlespikachu.github.io/musicsquare/>
- **Skill 版本**：1.0.0
- **实现**：Python 3 标准库 CLI（无第三方依赖），可选 ffprobe 做深度校验
- **最后实测**：2026-12-02（Windows / Python 3.13.12 / ffprobe 8.1.2）
- **设计原则**：不驱动浏览器 DOM，直接复用站点背后的公开接口；单源失败不影响整体；所有输出可机读、可校验、可回退。

---

## 1. 用途

把站点里“搜索 → 播放 → 下载 → 歌词 → 歌单”的可用能力，封装成一个稳定、可脚本调用的本地 CLI：

| 能力 | 命令 | 说明 |
|---|---|---|
| 多源搜索 | `search` | 网易云 / QQ / 酷我 / JOOX，按源并发，结果交错排序 |
| 直链解析 | `resolve` | 把搜索结果换成可播放 URL + 歌词 + 匹配置信度 |
| 下载落盘 | `download` | 搜索/解析/下载/校验/写 sidecar 一站式，支持跨源回退 |
| 歌词 | `lyrics` | LRC 原样、转 SRT 字幕、转纯文本 |
| 歌单 | `playlist` | 站点兼容 JSON 导入/导出、M3U8 生成 |
| 体检 | `doctor` / `sources` | 端到端验证各源搜索/解析/试听与环境 |

**它不做什么**：

- 不播放音频（没有扬声器/UI）；播放交给调用方或系统播放器。
- 不模拟页面点击、不处理登录/验证码、不绕过付费或 DRM。
- 不做音乐推荐、曲风分析、BPM/节拍检测。
- 不提供批量爬取/批量分发能力；默认限速，单源最多 30 条。
- 不保证第三方接口长期不变；用 `doctor` 做上线前体检。

---

## 2. 触发条件

### 2.1 应该使用

- “用皮卡丘音乐站 / musicsquare 搜一下《晴天》”
- “帮我找一首温柔治愈的 BGM，能下载 FLAC 最好”
- “把酷我这首歌的直链给我”
- “下载周杰伦《晴天》的 MP3，128K 就行”
- “这首歌的 LRC 转成 SRT”
- “把这个歌单转成站点能导入的 JSON / M3U8”
- “为什么 QQ 音乐源没结果 / 酷我解析出来不是这首 / 下载到的是 HTML”
- “检查一下几个音乐源现在还能不能用”

### 2.2 不应该使用

- 只要“推荐歌单/分析曲风/写乐评”——这是内容理解任务，不是检索任务。
- 要求“批量下载整个歌手/整个平台”“绕过 VIP”“去 DRM”“商用分发”——拒绝，并说明版权限制。
- 只要“播放这首歌”——CLI 不发声；应把 `stream.url` 交给播放器，或先下载。
- 需要稳定 SLA 的生产级音乐 API——这是公开接口封装，无 SLA。

---

## 3. 站点能力分析（结论）

站点是单页静态应用（约 117 KB HTML，逻辑全内联），**没有自有后端**；搜索/取流/歌词全部由浏览器直接请求第三方公开接口，歌单只存在 `localStorage`。因此本 skill 选择“复刻接口调用”，而不是浏览器自动化。

| 源 | 搜索 | 取流 | 歌词 | 当前状态（2026-12-02） |
|---|---|---|---|---|
| 网易云 | 站点接口返回空，回退官方 web 搜索 | 官方 `player/url`，部分免费曲可用 | 官方 + qijieya | ⚠️ 条件可用，VIP 曲 `code=-110` |
| QQ音乐 | `tang.api.s01s.cn` | 同接口 `mid` | 详情字段 | ❌ 本机 TLS 握手失败 |
| 酷我 | `oiapi.net/api/Kuwo` | 详情 `n + br` | 无 | ✅ 主力可用，FLAC/MP3/OGG/AAC |
| JOOX | `apicx.asia` + token（仓库不内置，需配置） | 详情 `播放链接` 多档 | 详情 `歌词内容` | ✅ 可用，直链短时效 |

站点交互全貌（搜索栏、播放器、歌单、快捷键、localStorage 结构、四源数据流、已知坑）见 [`references/site-analysis.md`](references/site-analysis.md)。上游接口契约见 [`references/upstream-api.md`](references/upstream-api.md)。

**站点能力与 skill 的映射**：

| 站点交互 | skill 对应 | 差异 |
|---|---|---|
| 四源搜索 + 每源 5/10/20/30 | `search --source --limit` | 默认跳过当前不可达的 QQ；`--source all` 可强制 |
| 点击结果播放 | `resolve` | 返回直链，不播放 |
| 下载按钮（新窗口打开） | `download` | 真正落盘 + SHA256 + ffprobe |
| 歌词高亮 | `lyrics` | 只输出 LRC/SRT/TXT，不做视觉特效 |
| 收藏/自建歌单/导入导出 | `playlist` | 以 JSON 文件为交换，不维护浏览器状态 |
| 语言/粒子/快捷键 | 不封装 | 展示层 |

---

## 4. 快速开始

以下命令在仓库根目录执行。若 skill 安装在别处，把 `SKILL_DIR` 换成 `SKILL.md` 所在目录。

```bash
SKILL_DIR="$(pwd)"
PY="python"

# 1) 体检：先确认哪些源现在可用
"$PY" "$SKILL_DIR/scripts/musicsquare.py" doctor --format table

# 2) 搜索（默认 netease,kuwo,joox；每源 10 条）
"$PY" "$SKILL_DIR/scripts/musicsquare.py" search "林俊杰" --limit 5 --format table

# 3) 一站式下载（默认 kuwo,joox，自动回退）
"$PY" "$SKILL_DIR/scripts/musicsquare.py" download "林俊杰 江南" \
  --quality 128 --out-dir "D:/bgm/inbox" --with-lyrics --format table

# 4) 精确复用：先存结果，再按 uid 解析/下载
"$PY" "$SKILL_DIR/scripts/musicsquare.py" search "林俊杰" --source kuwo \
  --limit 5 --json-out "D:/bgm/search.json" >/dev/null
"$PY" "$SKILL_DIR/scripts/musicsquare.py" resolve \
  --from "D:/bgm/search.json" --uid "kuwo-MUSIC_93157" --quality lossless --format table

# 5) 歌词转 SRT
"$PY" "$SKILL_DIR/scripts/musicsquare.py" lyrics --source netease --id 1330348068 \
  --lyric-format srt --out "D:/bgm/起风了.srt"

# 6) 歌单 JSON → M3U8（不写直链则只是元数据）
"$PY" "$SKILL_DIR/scripts/musicsquare.py" playlist m3u \
  --in "D:/bgm/playlist.json" --out "D:/bgm/list.m3u8" --format table
```

> Windows 下如果 `python` 不在 PATH，用 `py -3` 或绝对路径。脚本只依赖标准库。

---

## 5. 命令与参数

所有选项写在**子命令之后**。例如 `... search "关键词" --format json`。

### 5.1 全局选项（每个子命令都支持）

| 选项 | 默认 | 说明 |
|---|---|---|
| `--format json\|table` | `json` | `table` 只给人看；程序必须用 `json` |
| `--compact` | off | JSON 单行输出 |
| `--verbose` | off | 把诊断信息打到 stderr |
| `--timeout SEC` | 15 | 单请求超时，覆盖配置 |
| `--config PATH` | `~/.musicsquare/config.json`（若存在） | 配置文件 |
| `--json-out PATH` | 无 | 把完整 envelope 另存为文件（自动建父目录） |

### 5.2 `search` — 多源搜索

```
search <keyword> [--source LIST] [--limit N] [--dedupe]
```

| 参数 | 说明 |
|---|---|
| `keyword` | 必填，歌名/歌手/组合 |
| `--source` | 逗号分隔：`netease,qq,kuwo,joox`，或 `all`；默认 `netease,kuwo,joox`（未配置 JOOX token 时自动跳过 JOOX） |
| `--limit` | 每源条数 1–30，默认 10；超过 30 会收敛并给 `LIMIT_CLAMPED` |
| `--dedupe` | 按“标题+歌手”去重（跨源），默认保留重复版本 |

输出：`data.keyword/count/results/sources/deduped`。`sources[].status` 为 `ok/empty/down`。

### 5.3 `resolve` — 解析直链

```
resolve (--from FILE [--uid UID] | --uid UID | --source S --id ID | --source S --keyword K --index N)
        [--quality best|lossless|320|128] [--no-lyrics] [--strict-match]
```

| 参数 | 说明 |
|---|---|
| `--from` | `search --json-out` 的结果文件；可配 `--uid` 精确定位 |
| `--uid` | 如 `kuwo-MUSIC_93157`；可从 uid 推断 source/id |
| `--source` + `--id` | 已知源内 id（网易云数字 id、kuwo `MUSIC_xxx`、joox `songmid`、qq `song_mid`） |
| `--keyword` + `--index` | 酷我/JOOX 可直接用“关键词+序号”解析，不必先搜索 |
| `--quality` | `best`（默认）/ `lossless` / `320` / `128` |
| `--no-lyrics` | 不取歌词，少一次请求 |
| `--strict-match` | 标题不匹配时直接失败，适合批量入库 |

输出：`track + stream + lyrics + match`。`stream.url` 是临时直链，解析后立即用。

### 5.4 `download` — 下载与校验

```
download [keyword] [--keyword K] [--source LIST] [--pick N] [--limit N] [--quality Q]
         [--out-dir DIR] [--name TEMPLATE] [--overwrite] [--dry-run]
         [--with-lyrics] [--no-fallback] [--strict-match]
         [--uid UID | --from FILE | --source S --id ID]
```

| 参数 | 说明 |
|---|---|
| `keyword` | 位置参数；不传时用 `--uid/--from/--id`。用 `--uid` 下载酷我/JOOX 时，仍需提供产生该结果的搜索词（位置参数或 `--keyword`） |
| `--keyword` | 精确模式下的搜索词别名；与位置参数二选一 |
| `--source` | 关键词模式下可多源（默认 `kuwo,joox`；未配置 JOOX token 时自动跳过 joox）；精确模式下必须单源 |
| `--pick` | 从聚合结果第 N 条开始尝试，默认 1；失败会继续下一条 |
| `--out-dir` | 默认 `./musicsquare-downloads`；建议传绝对路径 |
| `--name` | 文件名模板，默认 `{artist} - {title}`；可用 `{album}`、`{source}`、`{quality}`、`{ext}`、`{track_id}`、`{uid}` |
| `--overwrite` | 覆盖同名；默认自动加 ` (2)` |
| `--dry-run` | 只解析并返回计划路径，不写文件 |
| `--with-lyrics` | 同时写 `.lrc`（酷我无歌词，会带 warning） |
| `--no-fallback` | 首条失败即停 |
| `--strict-match` | 标题不匹配的候选直接跳过 |

输出：`file/sidecar/lyrics_file/bytes/sha256/format/duration_sec/bit_rate_kbps/declared_quality/verified_quality/quality_verified/track/attempts`。

### 5.5 `lyrics` — 歌词

```
lyrics (--from FILE [--uid UID] | --uid UID | --source S --id ID | --source S --keyword K --index N)
       [--lyric-format lrc|srt|txt] [--out FILE]
```

- 网易云：官方 `song/lyric` → qijieya 兜底。
- JOOX：详情 `歌词内容`。
- QQ：详情 `song_lyric`（当前网络不可达）。
- 酷我：接口不返回歌词，抛 `E_LYRICS_UNAVAILABLE`（站点同样没有）。

### 5.6 `playlist` — 歌单

```
playlist export --from FILE [--name NAME] --out FILE [--favorite]
playlist import --in FILE [--out FILE]
playlist m3u --in FILE --out FILE [--resolve] [--quality Q]
```

- `export` 生成站点可导入的 `{version:1, favorites, playlists:[{id,name,tracks}]}`。
- `import` 读取站点导出 JSON，归一化为内部 track；保留 `uid/locator`。
- `m3u` 默认只写 `#EXTINF` + `# UID` 注释；`--resolve` 才写实时直链（会过期）。

### 5.7 `doctor` / `sources`

```
doctor [--quick] [--keyword "林俊杰"] [--source LIST]
sources
```

- `doctor` 对每个源做“搜索 → 解析 → Range 试听”三级探测，并报告 Python/ffprobe/输出目录。
- `--quick` 只测搜索。
- `overall`：`healthy`（所选源全部 ok）/ `degraded`（部分 ok）/ `down`（0 源 ok）；`mode=quick` 时 `ok` 仅代表搜索可用。
- `sources` 不联网，打印静态能力矩阵。

---

## 6. 调用流程

### 6.1 探索式（人找歌）

```
doctor → search "关键词" → 看 results/uid → resolve --from + --uid → 把 stream.url 交给播放器
```

适合“先看看有哪些版本，再决定下哪首”。

### 6.2 精确复用（推荐给 Agent/批处理）

```
search --json-out search.json
  → 读取 data.results[i].uid / locator
  → resolve --from search.json --uid <uid> --quality <q>
  → 立即 download（或直接用 stream.url）
```

`search.json` 里保存了 `locator`，这是酷我/JOOX/QQ 详情接口的必需参数。**不要只传 uid 而丢掉 keyword/index**，除非该源是网易云（按 id）。

### 6.3 一步下载（最省事）

```
download "歌手 歌名" --source kuwo,joox --quality lossless --out-dir D:/bgm --with-lyrics
```

内部自动完成“搜索 → 交错排序 → 逐条解析 → 下载 → 校验”。失败会回退到下一条；`attempts` 记录原因。

### 6.4 歌单迁移

```
站点导出 JSON → playlist import --in export.json --out normalized.json
  → 需要播放列表：playlist m3u --in export.json --out list.m3u8 --resolve
  → 需要回站：playlist export --from search.json --name "..." --out site.json
```

### 6.5 失败回退决策树

```
resolve/download 失败
├─ E_SOURCE_UNAVAILABLE（TLS/超时/5xx）
│   ├─ 跑一次 doctor
│   ├─ 换 kuwo / joox
│   └─ 仍失败 → 稍后重试（不要高频）
├─ E_TRACK_UNAVAILABLE（VIP/版权/无直链）
│   ├─ 当前条不重试
│   ├─ download 默认自动下一条
│   └─ 仍失败 → 换关键词（加歌手/版本）
├─ E_VERIFY_FAILED（HTML/JSON/损坏）
│   ├─ 直链过期 → 重新 resolve 再下载
│   └─ 仍失败 → 换源
└─ E_LYRICS_UNAVAILABLE
    └─ 酷我常态；换 netease/joox，或接受无歌词
```

---

## 7. 输入约定

### 7.1 关键词

- 建议“歌手 + 歌名”，如 `林俊杰 江南`；只给歌名容易搜到翻唱/现场。
- 繁简体/英文都可能影响结果；JOOX 对繁体更友好，酷我对简体更友好。
- 搜索是模糊匹配，可能返回无关结果；下载时用 `--strict-match` 或人工看 `match.confidence`。

### 7.2 uid

格式固定为 `<source>-<track_id>`：

| 源 | 示例 |
|---|---|
| `netease` | `netease-1330348068` |
| `qq` | `qq-0039MnYb0qxYhV` |
| `kuwo` | `kuwo-MUSIC_93157` |
| `joox` | `joox-ZB28D3A11FCEF8` |

uid 只用于定位；酷我/JOOX/QQ 真正解析还需要 `locator`。

### 7.3 locator

```json
{"keyword": "林俊杰", "index": 1}
```

- `keyword` 必须是产生该结果的搜索词。
- `index` 是该源该关键词下的 1-based 序号。
- 换关键词、换 limit、翻页都会让 index 漂移；跨批次请重新搜索。

### 7.4 `--from` 文件

接受以下任一结构：

- `search --json-out` 的完整 envelope（读 `data.results`）；
- `{"results":[...]}` / `{"tracks":[...]}` / 裸数组；
- 站点导出的 `{favorites, playlists}`（自动展开）。

### 7.5 音质

| 值 | 行为 |
|---|---|
| `best` | 源最高；酷我 FLAC，JOOX 优先真无损 |
| `lossless` | 尽量 FLAC；JOOX 可能回退 320K 并给 `QUALITY_MISMATCH` |
| `320` | 酷我 `br=0`；JOOX 优先 MP3/OGG 320 |
| `128` | 酷我 `br=6`；JOOX 优先 MP3 128 |

---

## 8. 输出契约

完整 schema、字段说明与示例见 [`references/schemas.md`](references/schemas.md)。这里只列调用方必须知道的：

### 8.1 统一 envelope

```json
{"ok": true, "command": "search", "data": {}, "error": null, "warnings": [], "meta": {}}
```

- 先看 `ok`，再看 `error.code`，最后读 `warnings`。
- `warnings` 即使 `ok=true` 也可能影响结果（源降级、音质不符、标题不匹配）。
- `meta.version` 用于兼容性判断；当前 `1.0.0`。

### 8.2 Track 必读字段

- `uid`：后续命令的定位键。
- `source` / `track_id`。
- `locator.keyword/index`：酷我/JOOX/QQ 解析必需。
- `quality_label`：**未验证**；不要据此宣称 320K/无损。
- `playable`：搜索阶段 `unknown`，解析后 `yes`。
- `lyrics_available`：`null` 表示未探测。

### 8.3 Resolve 必读字段

- `stream.url`：临时直链，不缓存、不分享。
- `stream.declared_quality` vs `stream.quality_verified`。
- `match.confidence`：`high/low/unknown`；`low` 时建议 `--strict-match`。
- `lyrics.text`：LRC 原文。

### 8.4 Download 必读字段

- `file` / `sidecar`：绝对路径。
- `sha256` / `bytes`：完整性证据。
- `quality_verified` + `verified_quality`：是否经过 ffprobe 复核。
- `warnings`：`QUALITY_FALLBACK`、`QUALITY_MISMATCH`、`DURATION_MISMATCH`、`FFPROBE_MISSING`、`LYRICS_UNAVAILABLE`。
- `attempts`：回退过程中失败的源/原因。

---

## 9. 错误处理

### 9.1 错误码

| code | exit | 含义 | 调用方动作 |
|---|---|---|---|
| `E_USAGE` | 2 | 参数/文件/uid/source 不合法 | 修参数，不重试 |
| `E_NOT_FOUND` | 3 | 无结果/文件无此 uid/歌单空 | 换关键词/uid |
| `E_SOURCE_UNAVAILABLE` | 4 | 网络/TLS/上游 5xx | 可重试；`doctor`；换源 |
| `E_DOWNLOAD_FAILED` | 5 | HTTP/磁盘/权限/超限 | 检查路径/磁盘；重试 |
| `E_UNSUPPORTED` | 6 | 不支持的源/功能 | 换源，不重试 |
| `E_RATE_LIMITED` | 7 | 429 | 退避，降并发 |
| `E_TRACK_UNAVAILABLE` | 8 | VIP/版权/无直链/序号漂移 | 换源/换条，不原地重试 |
| `E_LYRICS_UNAVAILABLE` | 9 | 无歌词（酷我常态） | 换 netease/joox |
| `E_VERIFY_FAILED` | 10 | 下到 HTML/JSON/损坏 | 重新 resolve |
| `E_CONFIG` | 11 | 配置/目录不可写 | 修配置 |
| `E_INTERNAL` | 1 | 未预期异常 | `--verbose` 报 bug |

### 9.2 部分成功

`search` 只要有一个源返回结果就 `ok=true`；失败源在 `warnings` 和 `data.sources[].status=down` 中。**不要因为 `warnings` 非空就判定整体失败。**

### 9.3 内置重试

- 429/502/503/504：一次退避，最多 5 秒。
- 连接超时/网络错误：一次重试。
- 4xx、`E_TRACK_UNAVAILABLE`、`E_LYRICS_UNAVAILABLE`：不重试。
- 下载失败：不自动重试（签名可能过期），由调用方重新 `resolve`。

### 9.4 回退

- `download` 默认从 `--pick` 开始逐条尝试；`--no-fallback` 关闭。
- 遇到 `E_USAGE/E_CONFIG/E_UNSUPPORTED` 立即停止。
- 默认下载源 `kuwo,joox`（未配置 JOOX token 时自动跳过 joox）；需要网易云时显式 `--source netease,kuwo`。

---

## 10. 使用限制与合规

1. **版权**：站点页脚写明“仅作为学习演示，音乐版权归各平台与原作者所有”。本 skill 仅用于个人学习、试听、创作参考；**不得再分发、商用、批量抓取或用于绕过平台付费/版权限制**。
2. **无 SLA**：上游是公开第三方接口，可能限流、改字段、封 IP、失效。`doctor` 只能证明“当下可用”。
3. **直链短时效**：酷我/JOOX/网易云直链都带签名；`resolve` 后应立即 `download` 或播放，不能存库/写进长期配置。
4. **音质标签不可信**：站点的 `320K` 是扩展名推断；本 skill 的 `quality_label` 也只是上游声明。以 `quality_verified` / `verified_quality`（ffprobe）为准。
5. **搜索深度**：每源最多 30 条；JOOX 实际约 16 条；酷我可能少于请求数。不支持深分页（详情按 keyword+index 重查，会漂移）。
6. **源差异**：酷我无歌词；网易云大量 VIP `-110`；QQ 当前网络不可达；JOOX token 可能过期。
7. **匹配风险**：同名/翻唱/现场/remix 很多；`match.confidence=low` 时不要静默采用。批量入库建议 `--strict-match`。
8. **文件系统**：文件名会清洗 Windows 非法字符；默认自动避让同名；超大文件默认上限 512 MB（`MUSICSQUARE_MAX_BYTES`）。
9. **并发**：默认每 host 最小间隔 0.35 s；不要开高并发批量跑，容易被限流。
10. **不提供**：播放、UI、歌词特效、浏览器 localStorage 同步、DRM 解密、VIP 绕过。

---

## 11. 配置

### 11.1 优先级

命令行参数 > 环境变量 > 配置文件 > 内置默认值。

### 11.2 配置文件

默认读取 `~/.musicsquare/config.json`（不存在则跳过）；也可 `--config PATH` 或 `MUSICSQUARE_CONFIG`。示例见 [`examples/config.example.json`](examples/config.example.json)。

```json
{
  "joox_token": "",
  "timeout": 15,
  "min_interval": 0.35,
  "out_dir": "./musicsquare-downloads",
  "max_bytes": 536870912,
  "ffprobe": "ffprobe"
}
```

| 键 | 类型 | 说明 |
|---|---|---|
| `joox_token` | string | JOOX 接口 token；默认空，需通过环境变量/配置提供，否则 JOOX 源报 `E_CONFIG`。可从站点源码的 `JOOX_TOKEN` 或 Network 面板的 `joox_music` 请求获取 |
| `timeout` | number | 单请求超时秒数 |
| `min_interval` | number | 同 host 请求最小间隔秒数 |
| `out_dir` | string | 默认下载目录 |
| `max_bytes` | int | 单文件大小上限 |
| `ffprobe` | string | ffprobe 路径；不填则从 PATH 找 |
| `insecure_tls` | bool | 关闭证书校验，仅调试用，**不建议** |

### 11.3 环境变量

| 变量 | 对应 |
|---|---|
| `MUSICSQUARE_JOOX_TOKEN` | `joox_token` |
| `MUSICSQUARE_TIMEOUT` | `timeout` |
| `MUSICSQUARE_MIN_INTERVAL` | `min_interval` |
| `MUSICSQUARE_OUT` | `out_dir` |
| `MUSICSQUARE_MAX_BYTES` | `max_bytes` |
| `MUSICSQUARE_FFPROBE` | `ffprobe` |
| `MUSICSQUARE_CONFIG` | 配置文件路径 |
| `MUSICSQUARE_INSECURE_TLS=1` | `insecure_tls`（调试） |

### 11.4 依赖

- Python 3.11+（实测 3.13.12），仅标准库。
- 可选：ffprobe（FFmpeg）。没有也能下载，只是 `quality_verified=false` 并带 `FFPROBE_MISSING`。
- 不需要浏览器、Node、数据库。

---

## 12. 调用约定（给 Agent / 自动化）

1. **先体检**：同一会话首次使用或批量任务前跑 `doctor`；`overall=down` 时不要继续批量。
2. **只用 JSON**：默认 `--format json`；不要解析 `table`。
3. **按 envelope 分支**：`ok=false` 读 `error.code`；`ok=true` 也要读 `warnings`。
4. **链式调用保留 locator**：`search --json-out` → `resolve/download --from`；不要只传 uid 给酷我/JOOX/QQ。
5. **直链不缓存**：`stream.url` 只在本次调用有效；下载前重新 `resolve`。
6. **绝对输出目录**：`--out-dir` 用绝对路径；不要写进 skill 目录。
7. **校验落盘**：检查 `sha256`、`bytes`、`quality_verified`；批量任务记录 sidecar。
8. **失败不硬重试**：`E_TRACK_UNAVAILABLE` 换源/换条；`E_SOURCE_UNAVAILABLE` 先 `doctor` 再决定。
9. **限速**：默认 0.35 s/host 已内置；不要并发多个 `download` 打同一源（建议 ≤2）。
10. **合规**：向用户转述版权限制；不要用于批量分发/商用。
11. **退出码**：0 成功；2/3/4/... 见错误表；脚本可据此分支。
12. **版本**：`meta.version` 1.0.0；字段变更会升 minor/major，调用方应容忍新增字段。

### 12.1 最小调用模板

```bash
python "<SKILL_DIR>/scripts/musicsquare.py" search "<关键词>" \
  --source kuwo,joox --limit 5 --json-out "<WORK>/search.json" --compact
# 读取 data.results[0].uid / locator
python "<SKILL_DIR>/scripts/musicsquare.py" download \
  --from "<WORK>/search.json" --uid "<uid>" --quality best \
  --out-dir "<WORK>/downloads" --with-lyrics --compact
```

### 12.2 结果判定模板（伪代码）

```text
res = run(cmd)
if not res.ok:
    if res.error.code in ("E_SOURCE_UNAVAILABLE", "E_RATE_LIMITED"):
        run("doctor --quick")
        retry once with fallback source
    elif res.error.code == "E_TRACK_UNAVAILABLE":
        switch source or next candidate
    else:
        report to user
else:
    for w in res.warnings: log(w)
    if res.command == "download":
        assert file exists and sha256 == res.data.sha256
```

---

## 13. 已验证状态与维护

### 13.1 2026-12-02 实测

| 场景 | 结果 |
|---|---|
| 酷我搜索 `林俊杰` | ✅ 10/10，含时长、封面、多档格式 |
| 酷我解析序号 1 / 5 / 10 | ✅ FLAC 直链，Range 206 |
| 酷我下载 128K / FLAC | ✅ 4.1 MB / 31.4 MB，ffprobe 128K / FLAC 937 kbps |
| JOOX 搜索 `周杰伦 晴天` | ✅ 3 条，`晴天` 可解析 |
| JOOX 解析 128K/320K | ✅ Range 206，`audio/mpeg` / `audio/ogg` |
| JOOX 下载 128K + 歌词 | ✅ 4.3 MB，`.lrc` 2.6 KB |
| 网易云搜索回退 | ✅ 3 条 |
| 网易云免费曲下载 | ✅ `起风了` 128K + 歌词 |
| 网易云 VIP 曲 | ✅ 正确报 `E_TRACK_UNAVAILABLE`（code=-110） |
| QQ 搜索/解析 | ❌ TLS 握手失败（端点/网络侧，不是参数） |
| 歌单导出→导入→M3U8 | ✅ 3 首，站点兼容 JSON |
| doctor | ✅ degraded（kuwo/joox ok，netease degraded，qq down；所选源并非全部 ok） |

### 13.2 维护步骤

接口变更时：

1. 改 `scripts/musicsquare.py` 对应 `search_*` / `resolve_*` 适配器；不要改 CLI 契约。
2. 跑 `doctor --source <源>`、`search`、`resolve`、`download` 四步。
3. 更新 `references/upstream-api.md` 的字段/参数。
4. 更新本节“已验证状态”和 `SKILL.md` 版本号。
5. 若新增源：在 `SOURCE_ORDER`、`SOURCE_LABELS`、`SEARCHERS`、`RESOLVERS`、`sources` 命令中同步注册。

---

## 14. 故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| `doctor` 全 down | 代理/DNS/断网 | 检查网络；`--timeout 30`；确认能访问 `oiapi.net` / `apicx.asia` |
| QQ 源一直 down | `tang.api.s01s.cn` TLS 不可达 | 不是本 skill 的 bug；用 kuwo/joox；端点恢复后自动可用 |
| 网易云 `-110` | VIP/版权 | 换源；不要重试 |
| JOOX 返回 500 “未搜索到” | 关键词太窄/繁简差异 | 换繁体/加歌手/换关键词 |
| 酷我解析到别的歌 | keyword+index 漂移 | 重新 `search --json-out`，用新 `--from`；加 `--strict-match` |
| 下载到 HTML/JSON | 直链过期/被拒 | 重新 `resolve` 再 `download`；换源 |
| 只有 320K/无损标签但实际 128K | 站点标签不可信 | 看 `quality_verified` / `verified_quality`；以 ffprobe 为准 |
| `E_LYRICS_UNAVAILABLE`（酷我） | 接口不返回歌词 | 换 netease/joox，或接受无歌词 |
| 文件名乱码/过长 | Windows 限制 | `--name "{artist} - {title}"`；仍不行就缩短模板 |
| `--json-out` 失败 | 目录不可写 | 换绝对路径；看 warning `JSON_OUT_FAILED` |
| `E_VERIFY_FAILED` | 文件头不是音频 | 重新解析；检查代理是否返回错误页 |

---

## 15. 文件结构

```text
musicsquare/
├── SKILL.md                      # 本文件：定义、触发、参数、流程、契约、限制
├── scripts/
│   └── musicsquare.py            # 唯一入口，Python 标准库
├── references/
│   ├── site-analysis.md          # 站点 UI/交互/数据流/已知坑
│   ├── upstream-api.md           # 四源接口契约与参数映射
│   └── schemas.md                # envelope/track/stream/error/playlist schema
└── examples/
    ├── config.example.json
    ├── search-result.json
    ├── resolve-result.json
    ├── playlist.json
    └── error.json
```

入口命令：

```bash
python "scripts/musicsquare.py" --version
python "scripts/musicsquare.py" doctor --format table
```
