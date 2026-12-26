# 电影逐镜盲猜拉片器（frank-blind-study）

把任意一段电影或拉片视频，变成一个**一镜一猜的离线学习网页**——双击就能练，发微信/飞书就能直接分享给朋友。

![界面预览](docs/preview.jpg)

---

## 这是干嘛的？

平时直接刷拉片视频，很容易“看懂了，但轮到自己拍还是不会”。

这个小工具（AI Skill）把看片改成**先想再看**：
1. **先看当前画面**：只亮出当前这一镜，点右上角可以单独播放这一镜，绝不往后多放一秒；
2. **读纯剧本自己想**：下面只给下一拍“发生了什么事、说了什么词”，**完全隐藏原片机位和剪法**，逼自己先想一遍怎么拍；
3. **亮出原片对比**：写完（或直接回车）亮出原片下一镜和导演手法，一眼看出自己和原片的差距；
4. **一键让 AI 复盘**：练完点底部按钮，一键复制或导出轻量笔记，丢给任意 AI 帮你挑毛病、找视角短板。

---

## 怎么装、怎么用？（全程只要跟 AI 说话）

支持 Claude Code、Antigravity、Codex、Cursor 等任意支持 Agent Skill 的工具。

### 第 1 步：让你的 AI 帮你装好
不用自己敲命令，直接把这句话复制发给你的 AI 助手就行：

> 帮我安装 `https://github.com/Fantanic360/frank-blind-study` 这个 skill，顺手检查一下我电脑装没装好运行环境。

### 第 2 步：丢视频给它，直接出网页
装好后，以后只要发一条**抖音 / B站 / YouTube 链接**，或者直接拖一个**本地 MP4** 给 AI，说一句：

> 用 `frank-blind-study` 把这个视频做成逐镜盲猜 HTML

等它跑完，会直接吐给你一个**单文件 `.html`**——不联网、不用装任何软件，电脑和手机双击都能直接打开看、直接发给朋友一起练。

---

## 和普通拉片有什么不一样？

- **绝不提前剧透**：亮原片前，系统会自动检查文案，把“反打、俯拍、特写、移焦”这类机位剧透词全部拦掉，只留纯剧本动作。
- **点哪镜播哪镜，不闪黑屏**：右上角播放按钮只放当前这一镜，播完即停，不会一不小心晃出下一镜的画面。
- **自动去掉解说杂音与重复回放**：拿拉片博主的视频做素材时，会自动跳过插播的其它电影片段、重复回放和片尾广告，只留干净原片。
- **影厅暗调阅读体验**：默认像私密放映厅一样的暗调排版，也支持右上角一键切回暖纸面阅读；练完支持把笔记剥离视频体积，导出几十 KB 的小文件直接喂给 AI 复盘。

---

<details>
<summary>开发者手动安装 & 运行环境说明（普通用户可忽略）</summary>

### 手动安装
```bash
# 方式 A：使用 skills CLI
npx skills add Fantanic360/frank-blind-study

# 方式 B：直接克隆到个人 Skill 目录
git clone https://github.com/Fantanic360/frank-blind-study.git ~/.agents/skills/frank-blind-study
```

### 本机依赖（macOS 示例）
```bash
brew install ffmpeg node yt-dlp
pip3 install numpy pillow
```
（还需安装 Google Chrome 用于生成预览验收图。）

### 文件结构
- `SKILL.md`：AI 执行的 6 步工作流说明
- `scripts/blind_study.py`：视频裁切探针、切点初检、零闪帧转码、剧透检查、HTML 编译与截图预览 CLI
- `assets/template.html`：单文件离线放映页母版
- `references/spoiler_banlist.json`：53 个机位/剪辑违禁词表

</details>

## License

MIT
