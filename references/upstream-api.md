# 上游接口契约（维护手册）

本文件记录 `musicsquare` skill 依赖的公开接口、参数、返回字段与已知坑。接口随时可能变更；改完代码后先跑 `doctor`。

所有请求默认带浏览器 UA；网易云额外带 `Referer: https://music.163.com/`。除特别说明外均为 `GET`。

---

## 1. 网易云

### 1.1 主搜索（站点同款，当前返回空）

```
GET https://api.qijieya.cn/meting/?type=search&id=<关键词>&limit=<N>&server=netease
```

返回 JSON 数组（空时 `[]`）：

```json
[
  {
    "name": "愿与愁",
    "artist": "林俊杰",
    "url": "https://music.163.com/song/media/outer/url?id=2041026502.mp3",
    "pic": "https://...jpg",
    "lrc": "https://api.qijieya.cn/meting/?server=netease&type=lrc&id=2041026502"
  }
]
```

站点从 `url` 的 query 里取 `id` 作为 `songid`。

**实测（2026-12-02）**：多个关键词均返回 `[]`，HTTP 200。不要把它当作唯一搜索源。

### 1.2 官方搜索回退（当前可用）

```
GET https://music.163.com/api/search/get/web?s=<关键词>&type=1&limit=<N>&offset=0
Referer: https://music.163.com/
```

```json
{
  "result": {
    "songCount": 289,
    "songs": [
      {
        "id": 2041026502,
        "name": "愿与愁",
        "artists": [{"name": "林俊杰"}],
        "album": {"name": "愿与愁", "picUrl": null},
        "duration": 231586,
        "fee": 1
      }
    ]
  }
}
```

- `duration` 是毫秒。
- `album.picUrl` 经常缺失。
- `fee` 可提示付费，但不保证取流结果。

### 1.3 官方取流

```
GET https://music.163.com/api/song/enhance/player/url?ids=[<songid>]&br=320000
Referer: https://music.163.com/
```

```json
{
  "data": [
    {
      "id": 1330348068,
      "url": "http://m801.music.126.net/.../xxx.mp3",
      "br": 320000,
      "size": 13037236,
      "type": "mp3",
      "code": 200
    }
  ]
}
```

- `url == null` + `code == -110`：VIP/版权受限，**不可重试**，换源。
- `code == 404`：歌曲不存在/下架。
- 返回的 `url` 是 http 直链，带头效签名。
- 站点原逻辑用 `song/media/outer/url?id=`，实测多数返回 404 HTML，不作为主路径。

### 1.4 官方歌词

```
GET https://music.163.com/api/song/lyric?id=<songid>&lv=1&kv=1&tv=-1
Referer: https://music.163.com/
```

```json
{"lrc": {"version": 44, "lyric": "[00:00.000] 作词 : ..."}}
```

### 1.5 官方歌曲详情（补全 id-only 查询）

```
GET https://music.163.com/api/song/detail?ids=[<songid>]
Referer: https://music.163.com/
```

取 `songs[0].name / artists[].name / album.name / album.picUrl / duration`。本 skill 在标题为空时调用。

### 1.6 qijieya 歌词兜底

```
GET https://api.qijieya.cn/meting/?server=netease&type=lrc&id=<songid>
```

返回 `text/plain` LRC，或 JSON `{lrc|lyric|data.lrc}`。实测可用。

---

## 2. QQ 音乐（当前网络不可达）

### 2.1 搜索

```
GET https://tang.api.s01s.cn/music_open_api.php?msg=<关键词>&type=json
```

返回数组，或 `{ "data": [...] }`：

```json
[
  {
    "song_mid": "0039MnYb0qxYhV",
    "song_title": "晴天",
    "singer_name": "周杰伦",
    "pay": "付费"
  }
]
```

站点只取 `song_mid`，详情再用同一个 `msg` 请求。

### 2.2 详情 / 取流 / 歌词

```
GET https://tang.api.s01s.cn/music_open_api.php?msg=<关键词>&type=json&mid=<song_mid>
```

关键字段：

| 字段 | 含义 |
|---|---|
| `song_title` / `song_name` | 歌名 |
| `singer_name` | 歌手 |
| `album_name` / `album_title` | 专辑 |
| `album_pic` | 封面 |
| `song_lyric` / `lyric` | 歌词 |
| `song_h5_url` | 页面链接 |
| `song_play_url_sq` | SQ 无损 |
| `song_play_url_pq` | PQ 无损 |
| `song_play_url_accom` | 伴奏/高码率 |
| `song_play_url_hq` | HQ |
| `song_play_url_standard` | 标准 |
| `song_play_url_fq` | 低码率 |
| `kbps_sq` 等 | 对应码率 |

### 2.3 实测故障

2026-12-02 在本机测试：

- `curl`（schannel）→ `(35) failed to receive handshake, SSL/TLS connection failed`
- Python `urllib` → `SSL: UNEXPECTED_EOF_WHILE_READING`
- `--tls-max 1.2`、`-k`、HTTP、直连/代理均失败
- 结论：端点或网络侧不可达，不是参数/证书问题。`doctor` 会标记 `down`。

代码保留完整适配，端点恢复后无需改动即可使用。

---

## 3. 酷我（主力可用源）

### 3.1 搜索

```
GET https://oiapi.net/api/Kuwo?msg=<关键词>&page=1&limit=<N>
```

```json
{
  "code": 1,
  "message": "1. 江南 ...",
  "data": {
    "items": [
      {
        "song": "江南-《你很》电影片头曲",
        "singer": "林俊杰",
        "album": "第二天堂",
        "time": "267",
        "rid": "MUSIC_93157",
        "picture": "https://img2.kuwo.cn/...jpg",
        "types": [
          {"level": "ff", "bitrate": "2000", "format": "flac", "size": "29.93Mb"},
          {"level": "p", "bitrate": "320", "format": "mp3", "size": "10.22Mb"},
          {"level": "h", "bitrate": "128", "format": "mp3", "size": "4.09Mb"}
        ]
      }
    ]
  }
}
```

- `time` 是秒。
- `limit` 上限约 30；可能返回少于请求数。
- `page` 参数实测不可靠，本 skill 只用第 1 页。

### 3.2 详情 / 取流

```
GET https://oiapi.net/api/Kuwo?msg=<关键词>&n=<序号>&br=<码率参数>
```

`n` 是**该关键词搜索结果中的 1-based 序号**，不是 `rid`。传 `rid` 会报“歌曲搜索失败”。

```json
{
  "code": 1,
  "data": {
    "song": "江南-《你很》电影片头曲",
    "singer": "林俊杰",
    "album": "第二天堂",
    "time": "267",
    "rid": "MUSIC_93157",
    "picture": "https://...",
    "url": "http://kw-er.kuwo.cn/...flac?...",
    "format": "flac",
    "bitrate": "2000",
    "level": "ff",
    "size": "29.93Mb",
    "types": [...]
  }
}
```

`br` 映射（实测）：

| br | 返回 |
|---|---|
| 0 | MP3 320K |
| 1 | FLAC 2000K |
| 2 | OGG 300K |
| 3 | OGG 100K |
| 4 | MP3 320K（与 0 重复） |
| 5 | AAC 48K |
| 6 | MP3 128K |

- `code != 1` 或 `data == null`：搜索失败/序号越界/版权受限。
- `url` 带签名，时效短。
- 详情不返回歌词；`m.kuwo.cn` 的歌词接口实测 `status:301`，不可用。

### 3.3 序号漂移风险

详情是“用同一关键词重新搜索，再取第 n 条”。如果两次搜索之间结果排序变化，可能解析到别的歌。因此：

- 搜索后立即解析；
- 用 `--from` 固定 `keyword + index`；
- 解析结果与标题比对，低置信度写 `RESOLUTION_MISMATCH` 警告；
- 需要严格时加 `--strict-match`。

---

## 4. JOOX

### 4.1 搜索

```
GET https://apicx.asia/api/joox_music?msg=<关键词>&token=<token>&br=4
```

```json
{
  "code": 200,
  "data": {
    "count": 16,
    "songs": [
      {
        "序号": 1,
        "歌曲名称": "修煉愛情",
        "歌手": "林俊傑",
        "专辑": "因你 而在",
        "时长": "04:47",
        "歌曲ID": "490713631",
        "songmid": "ZB28D3A11FCEF8"
      }
    ]
  }
}
```

- 最多约 16 条，`limit` 参数无效。
- 无结果时返回 **HTTP 500**，body 仍是 JSON：`{"code":500,"msg":"未搜索到相关歌曲"}`。
- token 由站点前端提供；本仓库不内置第三方 token，请通过 `MUSICSQUARE_JOOX_TOKEN` 或配置文件传入。

### 4.2 详情 / 取流 / 歌词

```
GET https://apicx.asia/api/joox_music?msg=<关键词>&n=<序号>&token=<token>&br=4
```

```json
{
  "code": 200,
  "data": {
    "歌曲名称": "修煉愛情",
    "歌手": "林俊傑",
    "专辑": "因你 而在",
    "时长": "04:47",
    "歌曲ID": "490713631",
    "songmid": "ZB28D3A11FCEF8",
    "歌词状态": "已获取",
    "歌词内容": "[ti:修煉愛情]...",
    "播放链接": {
      "母带无损": "https://hk.stream.music.joox.com/AIM0....flac?...",
      "无损FLAC": "https://hk.stream.music.joox.com/F000....flac?...",
      "Hi-Res无损": "https://...",
      "OGG 320": "https://...",
      "MP3 320": "https://...",
      "MP3 128": "https://..."
    }
  }
}
```

- `n` 同样是搜索结果序号。
- 用 `songmid` 直接当 `msg` 会返回 HTTP 500；必须带原关键词。
- `播放链接` 的 key 因曲而异；站点顺序：Atmos → 无损FLAC → Hi-Res → 母带 → OGG 320 → MP3 320 → AAC 192 → OGG 192 → MP3 128 → AAC 96 → AAC 48。
- 本 skill 的顺序：无损FLAC → 母带 → Hi-Res → Atmos → OGG 320 → MP3 320 → …（BGM 场景优先真无损）。
- 每个候选都要用 `Range: bytes=0-1023` 探活；部分链接会 403/过期。
- 直链带 `vkey`，通常几分钟内失效。

---

## 5. 站点本地格式（歌单交换）

站点 `localStorage["pikachu-music-library-v1"]` 与导出 JSON 同构：

```json
{
  "version": 1,
  "savedAt": "2026-12-02T09:00:00.000Z",
  "favorites": [],
  "playlists": [
    {
      "id": "pl-...",
      "name": "歌单名",
      "tracks": [
        {
          "uid": "kuwo-MUSIC_93157",
          "source": "kuwo",
          "displayIndex": 1,
          "keyword": "林俊杰",
          "songid": "MUSIC_93157",
          "title": "江南",
          "artist": "林俊杰",
          "album": "第二天堂",
          "cover": "https://...",
          "quality": "flac",
          "qualityLabel": "LOSSLESS",
          "detailsLoaded": false,
          "audioUrl": null,
          "lrc": null,
          "lrcUrl": null
        }
      ]
    }
  ]
}
```

- `uid` 是合并去重键，必须保留。
- `source` 必须是 `netease|qq|kuwo|joox`；`migu` 会被站点丢弃。
- 站点序列化时不保存 `audioUrl`，重新播放要重新解析。
- 本 skill 额外写入 `duration_sec`，站点会忽略，不影响导入。

---

## 6. 变更检查清单

接口改动时按顺序验证：

1. `doctor --source <源>`：搜索是否 200、是否有结果。
2. 取第一条解析：`resolve --from search.json --uid ...`。
3. `probe_audio` 是否 206 + `audio/*`。
4. 下载 128K 小文件，`ffprobe` 是否识别。
5. 歌词接口是否返回 LRC。
6. 更新本文件与 `SKILL.md` 的“已验证状态”。
