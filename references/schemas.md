# 输出契约与数据结构

所有命令都输出一个 JSON envelope 到 stdout；诊断/日志只写 stderr。`--format table` 只用于人读，**不要**让程序解析。

---

## 1. Envelope

```json
{
  "ok": true,
  "command": "search",
  "data": {},
  "error": null,
  "warnings": [],
  "meta": {
    "skill": "musicsquare",
    "version": "1.0.0",
    "site": "https://charlespikachu.github.io/musicsquare/",
    "generated_at": "2026-12-02T09:40:00+09:00",
    "elapsed_ms": 1234,
    "config_source": "defaults"
  }
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `ok` | bool | 命令是否成功。搜索只要有一个源返回结果即为 true |
| `command` | string | `search` / `resolve` / `download` / `lyrics` / `playlist` / `doctor` / `sources` |
| `data` | object \| null | 成功时的载荷；失败为 null |
| `error` | object \| null | 失败时的结构化错误 |
| `warnings` | array | 非致命问题；即使 `ok=true` 也应读取 |
| `meta` | object | skill 版本、时间、耗时、配置来源 |

### 1.1 Warning

```json
{
  "code": "SOURCE_UNAVAILABLE",
  "message": "QQ音乐不可用：tang.api.s01s.cn 连接失败：...",
  "source": "qq",
  "hint": "稍后重试；若持续失败，先运行 doctor。"
}
```

常见 warning code：`SOURCE_UNAVAILABLE`、`SOURCE_DEGRADED`、`SOURCE_EMPTY`、`LIMIT_CLAMPED`、`DEDUPED`、`RESOLUTION_MISMATCH`、`QUALITY_FALLBACK`、`QUALITY_MISMATCH`、`DURATION_MISMATCH`、`FFPROBE_MISSING`、`LYRICS_UNAVAILABLE`、`TRACKS_SKIPPED`、`JSON_OUT_FAILED`。

### 1.2 Error

```json
{
  "ok": false,
  "command": "resolve",
  "data": null,
  "error": {
    "code": "E_TRACK_UNAVAILABLE",
    "message": "网易云未返回可播放地址（上游 code=-110，通常是 VIP/版权受限）",
    "retryable": false,
    "hint": "换一个源（kuwo/joox）或换一首歌。",
    "details": {"upstream_code": -110, "track_id": "2041026502"}
  },
  "warnings": [],
  "meta": {}
}
```

---

## 2. Track

搜索结果是归一化 track：

```json
{
  "uid": "kuwo-MUSIC_93157",
  "source": "kuwo",
  "source_label": "酷我",
  "track_id": "MUSIC_93157",
  "title": "江南-《你很》电影片头曲",
  "artist": "林俊杰",
  "album": "第二天堂",
  "duration_sec": 267,
  "cover_url": "https://img2.kuwo.cn/...jpg",
  "quality_hint": "flac",
  "quality_label": "LOSSLESS",
  "quality_verified": false,
  "playable": "unknown",
  "lyrics_available": false,
  "locator": {"keyword": "林俊杰", "index": 1},
  "extra": {"available_qualities": []}
}
```

| 字段 | 说明 |
|---|---|
| `uid` | 稳定标识，`<source>-<track_id>`；跨命令回传的首选键 |
| `source` | `netease` / `qq` / `kuwo` / `joox` |
| `track_id` | 源内 id。kuwo 是 `MUSIC_xxx`，joox 是 `songmid`，qq 是 `song_mid`，netease 是数字 id |
| `duration_sec` | 秒；未知为 0 |
| `quality_hint` | 搜索阶段的格式提示（kuwo 为 `flac`/`mp3`/`ogg`；其他可能为 null） |
| `quality_label` | 搜索阶段的标签；**未验证**，不要当实测码率 |
| `quality_verified` | 搜索阶段恒为 false；下载后才可能为 true |
| `playable` | 搜索阶段 `unknown`，解析成功后 `yes` |
| `lyrics_available` | `true/false/null`；null 表示未探测 |
| `locator` | **关键**：详情接口需要的 `keyword + index`；必须原样回传 |
| `extra` | 源特有字段（`available_qualities`、`pay`、`joox_song_id`、`page_url` 等） |

### 2.1 locator 规则

- `keyword`：产生该结果的搜索词，不是歌名。
- `index`：该结果在**该源该关键词**结果中的 1-based 序号。
- 酷我 / JOOX / QQ 的详情接口按 `keyword + index`（QQ 另加 mid）重新搜索；序号漂移会解析到错误歌曲。
- 翻页/改 limit 会改变序号，所以不要跨批次复用 locator。

---

## 3. Search 输出

```json
{
  "ok": true,
  "command": "search",
  "data": {
    "keyword": "林俊杰",
    "count": 6,
    "results": [ /* Track[]，按 netease→qq→kuwo→joox 交错 */ ],
    "sources": [
      {
        "source": "kuwo",
        "label": "酷我",
        "status": "ok",
        "count": 3,
        "elapsed_ms": 587,
        "via": "oiapi",
        "note": null
      }
    ],
    "deduped": 0
  },
  "warnings": []
}
```

`status`：`ok` / `empty` / `down`。`via` 记录实际使用的上游（如 `qijieya`、`netease-web`、`oiapi`、`apicx`、`tang`）。

---

## 4. Resolve 输出

```json
{
  "ok": true,
  "command": "resolve",
  "data": {
    "track": { /* 已补全 title/artist/album/duration */ },
    "stream": {
      "url": "https://...",
      "host": "kw-er.kuwo.cn",
      "format": "flac",
      "bitrate_kbps": 2000,
      "declared_quality": "LOSSLESS",
      "quality_verified": false,
      "expires_hint": "酷我直链带签名与时效，解析后应立即使用。",
      "size_bytes": "29.93Mb",
      "level": "ff"
    },
    "lyrics": {
      "format": "lrc",
      "text": "[00:00.000] ...",
      "source": "kuwo"
    },
    "match": {
      "confidence": "high",
      "expected_title": "江南-《你很》电影片头曲",
      "resolved_title": "江南-《你很》电影片头曲"
    }
  }
}
```

- `stream.url` 是临时直链，**不要持久化/分享**。
- `declared_quality` 来自上游；`quality_verified` 在 resolve 阶段为 false。
- `match.confidence`：`high` / `low` / `unknown`。`low` 表示详情返回的标题与搜索标题不匹配，建议 `--strict-match` 或换条。
- JOOX 的 `stream` 可能额外有 `quality_name`、`attempts`；酷我有 `level`；网易云有 `size_bytes`。

---

## 5. Download 输出

```json
{
  "ok": true,
  "command": "download",
  "data": {
    "file": "D:\\bgm\\林俊杰 - 江南.flac",
    "sidecar": "D:\\bgm\\林俊杰 - 江南.flac.musicsquare.json",
    "lyrics_file": null,
    "bytes": 31386542,
    "sha256": "26016a...",
    "content_type": "audio/x-flac",
    "format": "flac",
    "duration_sec": 267.95,
    "bit_rate_kbps": 937,
    "declared_quality": "LOSSLESS",
    "verified_quality": "LOSSLESS",
    "quality_verified": true,
    "track": { /* Track */ },
    "warnings": [],
    "attempts": [
      {
        "uid": "netease-2041026502",
        "source": "netease",
        "error": {"code": "E_TRACK_UNAVAILABLE", "message": "..."}
      }
    ]
  }
}
```

- `attempts` 记录回退过程中的失败项（默认 `--fallback` 开启）。
- `quality_verified=true` 表示 ffprobe 成功且容器/码率与声明不矛盾。
- `duration_sec` / `bit_rate_kbps` 来自 ffprobe；没有 ffprobe 时为 null。
- `--dry-run` 时 `data.dry_run=true`，只有 `planned_file`，没有文件。

### 5.1 Sidecar

下载完成后在音频旁写 `<file>.musicsquare.json`：

```json
{
  "skill": "musicsquare",
  "version": "1.0.0",
  "downloaded_at": "2026-12-02T09:40:00+09:00",
  "source": "kuwo",
  "uid": "kuwo-MUSIC_93157",
  "track": {"title": "...", "artist": "...", "album": "...", "duration_sec": 267, "track_id": "MUSIC_93157"},
  "file": {"name": "...", "bytes": 31386542, "sha256": "...", "content_type": "audio/x-flac"},
  "quality": {"declared": "LOSSLESS", "verified": "LOSSLESS", "format": "flac", "bit_rate_kbps": 937, "quality_verified": true},
  "stream": {"host": "kw-er.kuwo.cn", "resolved_at": "...", "expires_hint": "..."},
  "license": "仅限个人学习、试听与创作参考；..."
}
```

Sidecar 不保存完整直链，避免泄露签名 URL。

---

## 6. Lyrics 输出

```json
{
  "ok": true,
  "command": "lyrics",
  "data": {
    "track": { /* Track */ },
    "lyrics": {
      "format": "srt",
      "text": "1\n00:00:00,000 --> 00:00:01,000\n...",
      "line_count": 68,
      "source": "netease"
    },
    "out": "D:\\bgm\\song.srt"
  }
}
```

`--lyric-format`：`lrc`（原始）、`srt`（字幕）、`txt`（纯文本）。SRT 结束时间取下一行起点，最长 6 秒；最后一行 +4 秒。

---

## 7. Playlist 输出

### 7.1 export

```json
{
  "ok": true,
  "command": "playlist",
  "data": {
    "out": "D:\\bgm\\playlist.json",
    "name": "书评 BGM",
    "favorite": false,
    "count": 12,
    "version": 1,
    "site_compatible": true
  }
}
```

生成的文件可直接被站点“导入歌单”读取。

### 7.2 import

```json
{
  "ok": true,
  "command": "playlist",
  "data": {
    "favorites": [],
    "playlists": [{"id": "pl-...", "name": "...", "tracks": []}],
    "count": 12,
    "warning_count": 0,
    "out": "D:\\bgm\\normalized.json"
  }
}
```

### 7.3 m3u

```json
{
  "ok": true,
  "command": "playlist",
  "data": {
    "out": "D:\\bgm\\list.m3u8",
    "count": 12,
    "resolved": 12,
    "urls_included": true,
    "expires_hint": "M3U 中的直链会过期，建议播放前重新生成。"
  }
}
```

`--resolve` 会把实时直链写进 M3U8；不写则只有 `# UID:` 注释，不可直接播放。

---

## 8. Doctor / Sources 输出

### 8.1 doctor

```json
{
  "ok": true,
  "command": "doctor",
  "data": {
    "overall": "degraded",
    "mode": "full",
    "keyword": "林俊杰",
    "sources": [
      {
        "source": "kuwo",
        "label": "酷我",
        "status": "ok",
        "search_ok": true,
        "resolve_ok": true,
        "audio_ok": true,
        "count": 3,
        "elapsed_ms": 587,
        "note": "江南-《你很》电影片头曲 / LOSSLESS",
        "error": null
      }
    ],
    "environment": {
      "python": "3.13.12",
      "platform": "win32",
      "ffprobe": "C:\\Users\\...\\ffprobe.EXE",
      "ffprobe_version": "ffprobe version 8.1.2-full_build...",
      "out_dir": "D:\\...\\musicsquare-downloads",
      "out_dir_writable": true,
      "joox_token_source": "default"
    }
  }
}
```

`overall`：`healthy`（所选源全部 ok）/ `degraded`（部分 ok）/ `down`（0 源 ok）。`doctor` 即使源全挂也返回 `ok=true`——它诊断成功，不是业务成功；看 `data.overall`。`mode=quick` 时只看搜索，`ok` 仅代表搜索可用。

### 8.2 sources

静态能力矩阵，不联网。字段：`source/label/search/stream/lyrics/note`。

---

## 9. 错误码与退出码

| code | exit | 含义 | 调用方动作 |
|---|---|---|---|
| `E_USAGE` | 2 | 参数/文件/uid/source 不合法 | 修正参数；不要重试 |
| `E_NOT_FOUND` | 3 | 关键词无结果、文件无此 uid、歌单为空 | 换关键词/换 uid |
| `E_SOURCE_UNAVAILABLE` | 4 | 网络/TLS/上游 5xx | 可重试；`doctor`；换源 |
| `E_DOWNLOAD_FAILED` | 5 | HTTP 错误、磁盘/权限、超限 | 检查磁盘/路径；重试 |
| `E_UNSUPPORTED` | 6 | 不支持的源/功能 | 换源；不要重试 |
| `E_RATE_LIMITED` | 7 | 429 | 指数退避；降低并发 |
| `E_TRACK_UNAVAILABLE` | 8 | VIP/版权/无直链/序号漂移 | 换源或换条；不要原地重试 |
| `E_LYRICS_UNAVAILABLE` | 9 | 无歌词（酷我常态） | 换 netease/joox；不要重试 |
| `E_VERIFY_FAILED` | 10 | 下载到 HTML/JSON/损坏文件 | 重新 resolve 拿新直链 |
| `E_CONFIG` | 11 | 配置/输出目录不可写 | 修配置；不要重试 |
| `E_INTERNAL` | 1 | 未预期异常 | 加 `--verbose` 报 bug |

### 9.1 重试策略（内置）

- HTTP 429 / 502 / 503 / 504：一次退避重试（最多 5 秒）。
- 连接超时/网络错误：一次重试。
- `E_TRACK_UNAVAILABLE` / `E_LYRICS_UNAVAILABLE` / 4xx：不重试。
- 下载：不自动重试（签名 URL 可能已过期），由调用方重新 `resolve`。

### 9.2 回退策略

- `search`：四个源相互隔离；部分成功即 `ok=true`，失败源进 `warnings`。
- `download`：默认从 `--pick` 开始逐条尝试，直到成功；`--no-fallback` 关闭。
- 遇到 `E_USAGE` / `E_CONFIG` / `E_UNSUPPORTED` 立即停止（参数问题，换条无意义）。
- 默认下载源 `kuwo,joox`；`--source netease,kuwo` 可显式加入条件源。

---

## 10. 质量枚举

| 值 | 含义 |
|---|---|
| `best` | 源支持的最高音质（酷我默认 FLAC；JOOX 优先真无损） |
| `lossless` | 尽量 FLAC/WAV；JOOX 可能回退到 320K |
| `320` | 320K MP3/OGG；酷我 `br=0`，JOOX 优先 `MP3 320`/`OGG 320` |
| `128` | 128K MP3；酷我 `br=6`，JOOX 优先 `MP3 128` |

`declared_quality` 是上游声明；`verified_quality` 是 ffprobe 实测。二者冲突时以 `verified_quality` 为准，并带 `QUALITY_MISMATCH` warning。
