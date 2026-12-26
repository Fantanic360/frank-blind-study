---
name: frank-blind-study
description: >-
  把任意电影拉片或影视片段（抖音/B站/YouTube 链接或本地 MP4）做成 100% 离线、可分享的「逐镜盲猜拉片 HTML」（MUBI 暗调影厅视觉、零剧透纯剧本下一拍、零闪帧单镜点播、一键复制或导出轻量笔记给 Agent 复盘）。当用户发来视频链接/本地视频并要求“做成学习模式 / 逐镜盲猜 HTML / 按模板拆电影镜头 / 拉片手账”时触发。
---

# Frank 电影逐镜盲猜拉片 HTML 生成器（v1.0）

把任何电影片段或拉片解说视频，编译成单文件离线 HTML 盲猜学习册：看当前镜高清首帧（可点右上角零闪帧只播本镜）→ 按「纯剧本下一拍」自己想接法 → 亮出原片镜头语言与导演心法 → 一键导出给任意 Agent 复盘。

核心 CLI：`python3 ~/.agents/skills/frank-blind-study/scripts/blind_study.py`（依赖本机 `ffmpeg`、`ffprobe`、`node`、`python3` + `numpy`/`Pillow`、Chrome）。

---

## 标准 6 步流水线（每步须达验收条件再进入下一步）

### Step 1 · 获取原片
- **B站 / YouTube / 公开直链**：优先用 `yt-dlp --cookies-from-browser chrome` 下载合并音视频为本地 `.mp4`。
- **抖音链接**：若 `yt-dlp` 报 403 / 需新鲜 Cookie，立即改派 `browser` subagent（`Model: "flash"`）打开视频页抓取真实 `douyinvod.com` 视频流 + 音频流直链，用 `curl -H "Referer: https://www.douyin.com/"` 下载后 `ffmpeg` 封装成 `.mp4`（遇验证码立刻停下报给用户，绝不绕过）。
- **本地视频**：直接使用原路径。
- **验收条件**：`ffprobe` 确认本地 `.mp4` 音视频轨完整、时长准确。

### Step 2 · 裁切定框与切点初检
1. 跑裁切探针（带像素 Y 标尺与自动 `cropdetect` 蓝框）：
   ```bash
   python3 ~/.agents/skills/frank-blind-study/scripts/blind_study.py probe \
     --video "<src.mp4>" --out-dir "<work_dir>"
   ```
2. 用 `read_file` 查看 `<work_dir>/crop_probe.jpg`。**关键检查**：不仅裁掉上下黑边，若拉片博主在黑边或画面底部压了黄色/白色解说字幕，必须收紧 `crop=W:H:X:Y` 把字幕彻底裁出，避免字幕变化触发误切与污染画幅。无黑边无字幕则留空。
3. 跑切点初检与缩略图拼图：
   ```bash
   python3 ~/.agents/skills/frank-blind-study/scripts/blind_study.py detect \
     --video "<src.mp4>" --out-dir "<work_dir>" --crop "W:H:X:Y" --threshold 0.14
   ```
- **验收条件**：确定干净 `--crop` 参数，拿到 `<work_dir>/candidates.json` 与拼图。

### Step 3 · 3 路并行原生视频盲审（零漏切、零误切）
- 将视频按时长均分 3 段（每段重叠 1–2 秒边界），**同时派发 3 个独立 `self` 子智能体**并行核验：
  - 每个子智能体用 `read_file` 原生视频模式（`ContentLayers: ["frames", "audio"]`，常规段 `FPS: 3`–`4`，高潮快切区补看 `FPS: 12`）对照 `candidates.json` 核查：
    1. 补出所有 `ffmpeg` 漏掉的切点（尤其是同场景微切、极短 0.3–0.5s 闪切）；
    2. 剔除所有伪切点（镜头内快速摇移、人物擦镜遮挡、亮度突变造成的假切）；
    3. 按真实画面逐镜记清动作与对白（严禁靠解说词脑补画面）。
- 合并 3 段结果写入 `<work_dir>/verified_cuts.json`：纯连续全片写 `{"crop": "W:H:X:Y", "cuts": [0.0, ...]}`；若解说含**参考插片、重复回放或片尾彩蛋**，改写 `{"crop": "W:H:X:Y", "segments": [[t0, t1], ...]}` 自动跳过杂片、只保留纯净原片镜头。
- **验收条件**：从 `0.00` 到片尾连续全覆盖，无漏切、无假切、动作核对到帧。

### Step 4 · 零闪帧转码 + 960px 高清首帧
运行媒体预处理（内置像素 MAD 30fps 整数帧吸附 + `-bf 0` 零 B 帧强制关键帧编码 + 原片直抽 960px 高清首帧）：
```bash
python3 ~/.agents/skills/frank-blind-study/scripts/blind_study.py prep \
  --video "<src.mp4>" --cuts-json "<work_dir>/verified_cuts.json" \
  --out-dir "<work_dir>/media" --crop "W:H:X:Y"
```
- **体积自适应**：片长 `≤ 5 min` 默认 `--video-width 640 --crf 28`（单文件 HTML 约 10–15 MB）；片长 `5–10 min` 改用 `--video-width 480 --crf 30` 控在 18 MB 以内便于微信/飞书分享。
- **验收条件**：生成 `<work_dir>/media/prep_manifest.json`、`clean_zero_flash.mp4` 与数量完全一致的 `stills_hd/shot_XXX.jpg`。

### Step 5 · 写纯剧本分镜数据 + 编译单文件 HTML
1. 编写 `<work_dir>/shots.json`（数组长度必须严格等于 `prep_manifest.json` 里的 `shot_count`）：
   ```json
   [
     {
       "chap": "一 · 章节名",
       "title": "亮出后显示的景别/机位/调度标题",
       "note": "亮出后显示的 1-2 句大白话导演心法与情绪作用",
       "nextAction": "亮出前显示的下一拍纯剧本动作与台词（末镜填 null）"
     }
   ]
   ```
   - **纯剧本零剧透铁律**：`nextAction` 是亮出下一镜**之前**给用户盲猜的剧本，**只能写人物动作、表情状态与对白**；一切景别、机位、视角、切法、运镜、配乐全放进亮后的 `title` 和 `note`。违禁词库与改写示例见 [`references/spoiler_banlist.json`](references/spoiler_banlist.json)。
2. 编写 `<work_dir>/meta.json`：
   ```json
   {
     "title": "片名 · 场次名",
     "slug": "english_slug",
     "creator": "平台 · 原博主名（无博主则写片名原片）",
     "director": "原片导演名（选填，用于复盘指令）",
     "sourceUrl": "原视频网页直链（本地片留空）"
   }
   ```
3. 编译单文件 HTML（自动运行剧透词表硬检 + 零外链检查 + `node --check` JS 语法检查）：
   ```bash
   python3 ~/.agents/skills/frank-blind-study/scripts/blind_study.py build \
     --manifest "<work_dir>/media/prep_manifest.json" \
     --shots-json "<work_dir>/shots.json" \
     --meta-json "<work_dir>/meta.json" \
     --out-html "<目标路径/片名_N镜逐镜盲猜.html>"
   ```
- **验收条件**：`build` 返回 0，输出 `0 spoilers | 0 external links | node --check PASS`。

### Step 6 · 无头 Chrome 截图肉眼验收
```bash
python3 ~/.agents/skills/frank-blind-study/scripts/blind_study.py preview \
  --html "<目标路径/片名_N镜逐镜盲猜.html>" \
  --out-png "<work_dir>/preview_1440.png" --size 1440x1020
```
用 `read_file` 亲眼查看 `<work_dir>/preview_1440.png`，确认：
- 影厅暗底质感、顶部刻度尺不溢出、首帧画幅清晰无黑边/字幕残留；
- 首屏「下一拍」清晰易读、无剧透词、底部仅 2 个按钮（`一键复制复盘指令` + `导出笔记 HTML 给 Agent`）+ 1 行原视频链接。
- **验收条件**：截图肉眼无硬伤后，给用户提供可点击 HTML 文件路径与极简总结。

---

## 踩坑红线（不可省略）
1. **绝不直接拿原视频时间戳切播**：必须经过 `prep` 的像素 MAD 整数帧吸附 + `-bf 0` 强制关键帧重压，否则浏览器 seek 必出黑帧或闪出下一镜画面。
2. **高清首帧必须从原片抽**：不要从 640px 嵌入式 mp4 截封面，`prep` 已内置原片直抽 960px 封面。
3. **不跳过剧透硬检**：`build` 报剧透词时立刻把违禁词改写成纯动作/对白，绝不加 `--allow-skip-spoiler-check` 绕过。
4. **单文件默认只出最终版**：直接产出到用户指定目录或当前工作区，临时文件全放进 scratch/工作目录，不弄脏用户目录。
