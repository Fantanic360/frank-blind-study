---
name: frank-blind-study
description: >-
  把任意电影拉片或影视片段（抖音/B站/YouTube 链接或本地 MP4）做成 100% 离线、可分享的「逐镜盲猜拉片 HTML」（MUBI 暗调影厅视觉、原片 100% 完整构图零裁切、零剧透纯剧本下一拍、零闪帧单镜点播、一键复制或导出轻量笔记给 Agent 复盘）。当用户发来视频链接/本地视频并要求“做成学习模式 / 逐镜盲猜 HTML / 按模板拆电影镜头 / 拉片手账”时触发。
---

# Frank 电影逐镜盲猜拉片 HTML 生成器（v2.0 · 满血原画 + 8 维视觉复盘闭环）

把任何电影片段或拉片解说视频，编译成单文件离线 HTML 盲猜学习册：看当前镜完整原画幅首帧（点右上角零闪帧只播本镜）→ 按「纯剧本下一拍」先在脑海构建画面 → 亮出原片镜头语言与导演心法 → 一键导出给任意 Agent 复盘。

核心 CLI：`python3 ~/.agents/skills/frank-blind-study/scripts/blind_study.py`（依赖本机 `ffmpeg`、`ffprobe`、`node`、`python3` + `numpy`/`Pillow`、Chrome）。

---

## 第一铁律：电影画幅神圣不可裁切（只去纯黑边）
- **严禁为了躲解说字幕而向内切掉哪怕 1 像素的电影有效画面！**（拉片看的就是构图、头顶留白与前景边缘关系，切掉底部 40px 就会把关键道具或前景人脸锯残、直接毁掉构图分析。）
- `--crop` **只允许剥离纯粹的上下/左右黑边（letterbox / pillarbox）**；若字幕压在纯黑边里，去黑边时自然顺带去掉；若字幕直接压在电影有效画面内部，**宁留不切**，完整保留原片真实画幅（`2.39:1` / `1.85:1` / `16:9` / `4:3`）。
- 检测与显示已彻底解耦：`detect` 与 `prep` 只在画面顶部 78% 无字幕安全区算切点和 MAD 帧差，输出的高清首帧与内嵌视频 100% 保持完整原始电影画面，前端播放器用 `object-fit: contain` 像素级校准。

---

## 标准 6 步流水线（每步须达验收条件再进入下一步）

### Step 1 · 获取原片
- **B站 / YouTube / 公开直链**：优先用 `yt-dlp --cookies-from-browser chrome` 下载合并为本地 `.mp4`。
- **抖音链接**：若 `yt-dlp` 报 403，改派 `browser` subagent（`Model: "flash"`）打开视频页抓真实 `douyinvod.com` 视频+音频直链，用 `curl -H "Referer: https://www.douyin.com/"` 下载后 `ffmpeg` 封装成 `.mp4`（遇验证码立刻停下报给用户，绝不绕过）。
- **本地视频**：直接使用原路径。
- **验收条件**：`ffprobe` 确认本地 `.mp4` 音视频轨完整。

### Step 2 · 纯黑边定框与极速切点初检
1. 跑裁切探针（输出 5 帧 960px 清晰大字 Y 标尺图 + 自动识别纯电影画面框 `pure_cinema_crop`）：
   ```bash
   python3 ~/.agents/skills/frank-blind-study/scripts/blind_study.py probe \
     --video "<src.mp4>" --out-dir "<work_dir>"
   ```
2. 用 `read_file` 肉眼查看 `<work_dir>/crop_probe.jpg`，核对青色框是否严格贴合**纯电影有效画面四边**（去净纯黑边、且绝不切入电影有效画面哪怕 1px）；满幅无黑边视频传 `--crop ""`。
3. 跑切点初检（内置 480p 降采样 + 顶部 78% 防字幕误切 ROI + 6 线程并行拼图）：
   ```bash
   python3 ~/.agents/skills/frank-blind-study/scripts/blind_study.py detect \
     --video "<src.mp4>" --out-dir "<work_dir>" --crop "W:H:X:Y" --threshold 0.14
   ```
   （长镜头或快摇极多的片子可将 `--threshold` 调到 `0.20` 减少摇移伪切。）
- **验收条件**：拿到经肉眼核对的纯黑边 `--crop`、`<work_dir>/candidates.json` 与拼图。

### Step 3 · 3 路并行原生视频盲审（零漏切、零误切）
- **2K/4K 或 HEVC（H.265）原片前置代理**：先用 `ffmpeg` 转一份轻量 720p H.264 审片副本（保留原字幕方便核对解说，约 10–15 秒）给 3 路子智能体 `read_file` 看片；后续 Step 4 `prep` 仍直接用原始高清源片抽图转码。
- 将视频均分 3 段（边界各重叠 2 秒），**同时派发 3 个独立 `self` 子智能体**用 `read_file` 原生视频模式（`ContentLayers: ["frames", "audio"]`，常规 `FPS: 3–4`，快切高潮区 `FPS: 10–12`）核验：
  1. 补齐漏切（尤其是 `0.2–0.5s` 闪切、同场景微切）；
  2. 剔除伪切（快摇、擦镜、闪光、烟雾）；
  3. **剔除非纯净原片杂片**：参考电影插片、重复/慢放回放、定格画红框/箭头标注、画面正中巨型 `x10加速中` 贴字、倒叙前置剧透引子、片尾彩蛋与口播告别；
  4. **真/伪长镜头原则**：含暗墙/柱子擦除隐藏剪辑点的长镜头保留完整单镜，不在暗墙模糊帧硬切，留到亮后 `note` 揭秘隐藏切点。
- **主控合并核查**：合并 3 段结果时，重点复核两处分段交界 `±5s` 是否存在跨段慢放回放或人物误认。纯连续全片写 `{"crop": "...", "cuts": [...]}`；有跳段则写 `{"crop": "...", "segments": [[t0, t1], ...]}`（按时间单调递增）。
- **验收条件**：覆盖全片所有有效镜头，零漏切、零杂片。

### Step 4 · 满血零闪帧转码 + 视网膜高清首帧 + 全量首帧排雷
运行媒体预处理（内置顶部安全区自适应 MAD 整数帧吸附 + 防吸进纯黑帧 + 自动剔除跳过废段净片拼接 + `-bf 0` 满血强制关键帧编码 + 并行直抽视网膜高清首帧 + 全量首帧拼图 `stills_verify_sheet.jpg`）：
```bash
python3 ~/.agents/skills/frank-blind-study/scripts/blind_study.py prep \
  --video "<src.mp4>" --cuts-json "<work_dir>/verified_cuts.json" \
  --out-dir "<work_dir>/media" --crop "W:H:X:Y"
```
- **满血默认画质（绝不强行放大虚糊）**：默认首帧最高 **`1920px`**（`q:v 2`）、点播视频最高 **`1600px`**（`high -bf 0` / `crf 24` / `aac 96k`）；遇到 720p 源片自动按原片 `1280px` 无缩水直出，首帧与播放画面像素级咬合、清晰度零落差。仅在超长片（`> 8 min`）需要控体积分享时才手动加 `--video-width 1080 --still-width 1440 --crf 26`。
- **快切片提示**：经 12 FPS 精核过切点的快切密集片，可直接传 `--snap-window 2` 防大动作镜吸偏。
- **强制全量首帧排雷**：用 `read_file` 肉眼扫一眼 `<work_dir>/media/stills_verify_sheet.jpg`，确认每一镜首帧零黑帧、零错帧、零误切画面！
- **验收条件**：`prep_manifest.json` 齐全，且 `stills_verify_sheet.jpg` 肉眼确认全镜首帧无吸偏。

### Step 5 · 写纯剧本分镜数据 + 编译单文件 HTML
1. 编写 `<work_dir>/shots.json`（数组长度严格等于 `prep_manifest.json` 的 `shot_count`）：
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
   - **纯剧本零剧透铁律**：`nextAction` 只写人物动作、表情状态与对白；一切景别、机位、视角、切法、运镜、配乐全放进亮后的 `title` 和 `note`（违禁词表见 [`references/spoiler_banlist.json`](references/spoiler_banlist.json)）。多组盘点类视频跨组衔接可用 `【转场 · 第X组：场景】` 纯剧本提示换场。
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
  --out-png "<work_dir>/preview_1440.png" --size 1440x1180
```
（16:9 满幅视频可传 `--size 1440x1320` 确保底部 2 按钮与来源栏一并露全。）
用 `read_file` 亲眼查看 `preview_1440.png`，确认画幅 100% 完整无裁边、顶部刻度尺不溢出、下一拍零剧透、底部双按钮正常，验收通过后交付可点击文件路径。

### Step 7 · 8 维度视觉复盘闭环（收到用户的笔记 HTML 时触发）
当用户练完盲猜册并把导出的轻量笔记 HTML（含 `director-blind-study-export` JSON）交回来复盘时，**严禁只回纯文字**——必须直接回挂本地已有的 `prep_manifest.json` 满血首帧与零闪帧 MP4，对照真实电影画面输出一份「可看图、可单镜点播的导演视觉复盘报告 HTML」：
1. **看真图写实评（反脑补）**：先用 `read_file` 翻看 `<work_dir>/media/stills_verify_sheet.jpg` 及关键分水岭镜的高清首帧，核准原片真实光位、景别、色调、道具与表演微动作；顺手温和纠偏用户语音输入错字（保留原意，并在 `myIdeaRaw` 保留原始口述）。
2. **编写 `<work_dir>/debrief.json`**（必须覆盖 8 大实战导演维度：①景别与切换节奏 ②构图与空间关系 ③机位角度与权力视点 ④运镜与动势剪辑 ⑤光影与色调层次 ⑥人物表演与微动作 ⑦剪辑节奏与声画结构 ⑧AI 导演指令转化精度）：
   ```json
   {
     "subtitle": "一句话副标题",
     "executiveVerdict": "2-3 句直球总评（先点强项，再刀刀见血指出最核心短板）",
     "dimensions": [{"name": "景别与切换节奏", "score": 7.5, "verdict": "一句基于真实镜号的大白话诊断"}],
     "strengths": [{"title": "强项名", "detail": "结合具体镜号的依据", "shots": ["10", "19"]}],
     "weaknesses": [{"title": "手癖/盲区名", "detail": "结合具体镜号的依据与代价", "shots": ["11", "23", "44"]}],
     "prescriptions": [{"title": "下期处方名", "rule": "具体可执行的禁令或加练规矩"}],
     "shots": [
       {
         "chap": "章节", "title": "原片标题", "action": "剧本 Action",
         "myIdeaClean": "纠偏后可读版用户接法", "myIdeaRaw": "原始口述",
         "origNote": "原片实拍与调度意图",
         "category": "master|habit|win|std", "isKey": true,
         "dimensions": [{"label": "光影", "text": "..."}],
         "quickNote": "非分水岭镜的一句话精准点评",
         "aiPromptDemo": "顺着用户直觉升级后的精准 AI 导演指令示范（分水岭镜必填）"
       }
     ]
   }
   ```
   - **编写防坑 3 条**：① `dimensions[].name` 控制在 8 字内、**不加数字序号**（防 4 列卡片折行）；② `debrief.shots[i].action` 是**本镜**剧本动作，对应 `shots.json` 里的 `shots[i-1].nextAction`（可直接给 `debrief` 传 `--shots-json` 自动对齐）；③ 至少精选 **12–16 个分水岭镜头**（`isKey: true`，涵盖高光 `win` / 手癖 `habit` / 大师差距 `master`），每镜 4 或 6 项显微拆解 + 1 句可直接复制喂给 Seedance 的中文导演指令示范，其余镜头统一标 `std` 配简短 `quickNote`。
3. **编译并截图验收**：
   ```bash
   python3 ~/.agents/skills/frank-blind-study/scripts/blind_study.py debrief \
     --manifest "<work_dir>/media/prep_manifest.json" \
     --debrief-json "<work_dir>/debrief.json" \
     --meta-json "<work_dir>/meta.json" \
     --shots-json "<work_dir>/shots.json" \
     --out-html "<目标路径/片名_导演视觉复盘报告.html>"
   ```
   跑 `preview --size 1440x2400` 同时核验顶部 8 维总盘、时长节拍图与首张完整电影画幅卡片后交付。

---

## 踩坑红线（不可省略）
1. **画幅红线**：绝不为了隐藏压在画面内的字幕而裁切电影有效画面（`--crop` 只去纯黑边）。
2. **零闪帧红线**：绝不直接拿原视频时间戳切播，必须经 `prep` 的 MAD 吸附 + `-bf 0` 强制关键帧编码。
3. **防剧透红线**：`build` 报剧透词时立刻改写纯动作/对白，绝不加 `--allow-skip-spoiler-check` 绕过。
4. **目录清洁**：临时文件一律放 scratch/工作目录，用户目录只交付最终单文件 HTML。
