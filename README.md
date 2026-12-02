# musicsquare-skill

[![tests](https://github.com/PZEHONG/musicsquare-skill/actions/workflows/test.yml/badge.svg)](https://github.com/PZEHONG/musicsquare-skill/actions/workflows/test.yml)

把 [皮卡丘的音乐站 / Pikachu Music](https://charlespikachu.github.io/musicsquare/) 的多源音乐检索能力封装成一个可脚本调用的 CLI / WorkBuddy Skill。

不驱动浏览器、不依赖站点 DOM，直接复用站点背后的公开接口：搜索、解析直链、下载校验、歌词、歌单 JSON/M3U8、源健康检查。

> **非官方项目**，与站点作者无关。仅用于个人学习、试听与创作参考；音乐版权归各平台与权利人所有。不得再分发、商用或用于绕过平台付费/版权限制。

---

## 功能

- **四源搜索**：网易云、QQ 音乐、酷我、JOOX，单源失败不影响整体（partial success）。未配置 JOOX token 时，默认搜索/下载会自动跳过 JOOX。
- **直链解析**：返回可播放 URL、音质、歌词、标题匹配置信度。
- **下载校验**：落盘后做容器头识别 + SHA256 + 可选 ffprobe；自动写 sidecar。
- **跨源回退**：`download` 默认从候选列表逐条尝试，VIP/版权/直链失效时自动换源。
- **歌词**：LRC 原样、SRT 字幕、纯文本。
- **歌单**：站点兼容 JSON 导入/导出、M3U8（可选写入实时直链）。
- **体检**：`doctor` 对每个源做“搜索 → 解析 → Range 试听”三级探测。

## 当前实测状态

> 2026-12-02，Windows / Python 3.13 / ffprobe 8.1.2。公开接口会变，使用前先跑 `doctor`。

| 源 | 搜索 | 取流 | 歌词 | 备注 |
|---|---|---|---|---|
| 酷我 | ✅ | ✅ FLAC/MP3/OGG/AAC | ❌ | 主力可用源；详情按 `keyword + index` 重查 |
| JOOX | ✅ | ✅ 多档含 FLAC | ✅ | 需配置 token；直链带 `vkey`，短时效 |
| 网易云 | ⚠️ | ⚠️ 部分免费曲 | ✅ | 站点搜索接口返回空时回退官方 web 搜索；VIP 曲 `-110` |
| QQ 音乐 | ❌ | ❌ | 代码已实现 | `tang.api.s01s.cn` 在当前网络 TLS 握手失败 |

## 环境要求

- Python 3.11+（CI 覆盖 3.11 / 3.12 / 3.13）
- 仅标准库；无第三方依赖
- 可选：`ffprobe`（FFmpeg），用于实测码率/时长；没有也能下载，只是 `quality_verified=false`

## 安装为 WorkBuddy Skill

```bash
git clone https://github.com/PZEHONG/musicsquare-skill.git
```

把仓库目录放到以下任一位置，并确保目录名为 `musicsquare`：

```text
# 项目级
<project>/.workbuddy/skills/musicsquare/

# 用户级
~/.workbuddy/skills/musicsquare/
```

目录结构必须包含 `SKILL.md`、`scripts/musicsquare.py`、`references/`。WorkBuddy 重载后会自动发现。

## 命令行使用

```bash
# 体检
python scripts/musicsquare.py doctor --format table

# 搜索
python scripts/musicsquare.py search "林俊杰" --source kuwo,joox --limit 5 --format table

# 一站式下载（默认 kuwo,joox，自动回退）
python scripts/musicsquare.py download "林俊杰 江南" \
  --quality lossless --out-dir "./downloads" --with-lyrics --format table

# 精确复用：保存结果 → 按 uid 解析
python scripts/musicsquare.py search "林俊杰" --source kuwo \
  --limit 5 --json-out search.json
python scripts/musicsquare.py resolve --from search.json \
  --uid kuwo-MUSIC_93157 --quality lossless --format table

# 歌词转 SRT
python scripts/musicsquare.py lyrics --source netease --id 1330348068 \
  --lyric-format srt --out song.srt

# 站点歌单 JSON → M3U8
python scripts/musicsquare.py playlist m3u --in playlist.json --out list.m3u8
```

## 命令

| 命令 | 作用 |
|---|---|
| `search` | 多源搜索，返回归一化 track + `locator` |
| `resolve` | 解析直链 + 歌词 + 匹配置信度 |
| `download` | 搜索/解析/下载/校验/回退 |
| `lyrics` | LRC / SRT / TXT |
| `playlist export\|import\|m3u` | 站点兼容歌单与 M3U8 |
| `doctor` | 端到端源体检 |
| `sources` | 静态源能力矩阵 |

所有命令输出统一 JSON envelope：

```json
{
  "ok": true,
  "command": "search",
  "data": {},
  "error": null,
  "warnings": [],
  "meta": {"skill": "musicsquare", "version": "1.0.0"}
}
```

完整参数、输出 schema、错误码与调用约定见 [`SKILL.md`](SKILL.md) 和 [`references/schemas.md`](references/schemas.md)。

## 配置

优先级：命令行 > 环境变量 > `~/.musicsquare/config.json` > 默认值。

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

常用环境变量：

| 变量 | 说明 |
|---|---|
| `MUSICSQUARE_JOOX_TOKEN` | 覆盖 JOOX token |
| `MUSICSQUARE_TIMEOUT` | 单请求超时秒数 |
| `MUSICSQUARE_OUT` | 默认下载目录 |
| `MUSICSQUARE_MAX_BYTES` | 单文件大小上限 |
| `MUSICSQUARE_FFPROBE` | ffprobe 路径 |

> `joox_token` 需要自行提供：它由站点前端使用，仓库不内置第三方 token。可在站点源码中搜索 `JOOX_TOKEN`，或从浏览器 Network 面板的 `joox_music` 请求中取 `token` 参数。未配置时 JOOX 源会明确报 `E_CONFIG`，酷我/网易云不受影响。

## 设计要点

1. **locator 而不是 track id**：酷我/JOOX/QQ 的详情接口按 `keyword + index` 重新搜索，必须原样保留搜索结果里的 `locator`；翻页/改 limit 会让序号漂移。
2. **不缓存直链**：各源直链都带签名，解析后应立即下载或播放。
3. **音质以实测为准**：站点/上游的 `320K` 标签可能只是扩展名推断；下载后用 `quality_verified` 与 ffprobe 复核。
4. **单源隔离**：搜索并发、源级 catch；一个源 TLS 失败不会拖垮整体。
5. **可回退**：`download` 默认逐条尝试；`--no-fallback` 可关闭。

更完整的站点交互分析见 [`references/site-analysis.md`](references/site-analysis.md)，上游接口契约见 [`references/upstream-api.md`](references/upstream-api.md)。

## 开发与测试

```bash
python -m unittest discover -s tests -v
python scripts/musicsquare.py --version
python scripts/musicsquare.py doctor --quick
```

GitHub Actions 只跑离线单元测试，不访问第三方音乐接口。

## 目录

```text
.
├── SKILL.md
├── README.md
├── LICENSE
├── scripts/musicsquare.py
├── references/
│   ├── site-analysis.md
│   ├── upstream-api.md
│   └── schemas.md
├── examples/
└── tests/
```

## 使用限制

- 仅限个人学习、试听、创作参考；不得再分发或商用。
- 不绕过 VIP、付费、DRM；上游返回空直链时本工具只会报错或换源。
- 公开接口无 SLA，可能限流、改字段、封 IP；`doctor` 只能证明当下可用。
- 默认每 host 最小间隔 0.35s，单源最多 30 条；请勿高并发批量抓取。
- 本项目不提供音频播放器、UI、歌词特效或浏览器 localStorage 同步。

## License

[MIT](LICENSE) © 2026 PZEHONG

第三方音乐内容、平台接口与商标归各自权利人所有；本项目仅包含代码与文档。
