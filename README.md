# frank-blind-study · 电影逐镜盲猜拉片 HTML 生成器

把任意电影拉片或影视片段（抖音 / B站 / YouTube 链接或本地 MP4），一键做成 **100% 离线、单文件、可分享给朋友** 的「逐镜盲猜拉片手账 HTML」。

核心训练逻辑：**只看当前镜首帧 → 按零剧透纯剧本「下一拍」自己想接法 → 亮出原片镜头语言与导演心法 → 一键复制/导出笔记给任意 AI Agent 做导演复盘。**

---

## 核心特性

- **影厅级视觉母版**：MUBI / Criterion 暗调影厅美学（暖黑丝绒底 + 35mm 胶片微噪 + 拉丝黄铜金 + 一键切换「纸面」阅读模式），顶部自适应 N 镜刻度尺，支持单镜放映与全片时间线切换。
- **零剧透纯剧本下一拍**：亮前「下一拍」只写人物动作、表演与对白；内置 `spoiler_banlist.json`（53 个景别/机位/剪辑/配乐违禁词）机械硬检，亮后才揭晓完整镜头语言。
- **零闪帧单镜点播**：通过像素 MAD 自动把切点吸附到 30fps 整数帧，重压 `-bf 0` 零 B 帧强制关键帧内嵌 MP4 + 原片直抽 960px 高清首帧；右上角点播仅播本镜，彻底杜绝黑帧、跳帧与串镜。
- **自动剔除插片与回放**：支持 `segments` 非连续区间，自动跳过解说视频里的参考插片、重复回放与片尾彩蛋。
- **双轨 AI 复盘导出**：底部提供「一键复制复盘指令」与「导出轻量笔记 HTML 给 Agent」（自动剥离音视频 base64，生成约 30 KB 结构化笔记 + JSON，直接拖给任意 AI Agent 挑毛病、提优化、找视角差异）。

---

## 安装方式

### 方式 1：Git 直接克隆到个人 Skill 目录（推荐）
```bash
git clone https://github.com/Fantanic360/frank-blind-study.git ~/.agents/skills/frank-blind-study
```
（如使用 Claude Code / Antigravity / Codex 对应目录，可按需建软链或克隆到对应 `skills/` 目录。）

### 方式 2：使用 `skills` CLI 安装
```bash
npx skills add Fantanic360/frank-blind-study
```

---

## 环境依赖

- `python3`（需 `numpy`、`Pillow`）
- `ffmpeg`、`ffprobe`
- `node`（用于内嵌 JS 语法自检）
- `yt-dlp`（可选，用于 B站 / YouTube 下载）
- Google Chrome（可选，用于 `preview` 无头截图验收）

---

## 怎么用

安装完成后，在支持 Agent Skills 的工具里直接发一条视频链接或本地 MP4 路径，说一句：

> 用 `frank-blind-study` 把这条视频做成逐镜盲猜拉片 HTML

Agent 会自动按 [SKILL.md](SKILL.md) 走完 6 步流水线：取片 → Y 标尺去字幕定框 → 3 路并行原生视频盲审 → 零闪帧转码抽 960px 首帧 → 纯剧本防剧透编译 → 无头 Chrome 截图验收。

也可直接单独调用 CLI：
```bash
python3 scripts/blind_study.py --help
```

---

## 目录结构

```text
frank-blind-study/
├── SKILL.md                         # Agent 执行总控规范（6 步流水线）
├── scripts/blind_study.py           # 统一 CLI（probe / detect / prep / audit / build / preview）
├── assets/template.html             # MUBI/Criterion 暗调影厅通用单文件模板
├── references/spoiler_banlist.json  # 53 词零剧透硬检词表与改写示例
├── README.md
└── LICENSE
```

## License

MIT
