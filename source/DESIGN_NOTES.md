# DeskNarrator（桌面旁白君）设计笔记（v0.1 已修订）

## 一、核心架构借鉴点（Windows 第三人称旁白改造）

1. **注意力门控与 `SKIP` 主动沉默**（`wallie-V2`）：用冷却计时、连说衰减与屏幕变动门槛过滤无效触发，并在 VLM 提示词中强制提供 `SKIP` 逃生舱，无槽点时主动闭嘴。
2. **打字停顿与行为节奏检测**（`wallie-V2`）：用 `pynput` 仅统计节奏（严禁记录按键字符）叠加轻量帧差，支持打字停顿安定、疯狂删改（`FRANTIC_DELETE`）、高频切窗（`RAPID_SWITCH`）与长时发呆（`LONG_IDLE`）。
3. **防复读记忆与短平快节奏**（`wallie-V2` + `cbh123/narrator` + `Hunter`）：维护近 5 句台词滑窗做相似度去重，清洗 URL、角色前缀、emoji 与星号动作，保持 45 字内短平快旁白节奏。
4. **截屏到 VLM 多风格流水线与轻衔接音**（`buddyh/narrator`）：仅在通过门控时缩放主屏至 ≤768px JPEG(70) 并附带窗口信息调用 VLM，内置 4 套中文人设与 Edge-TTS 音色，用标准库 `wave`+`math` 生成极简衔接短音。
5. **Windows 前台感知与双黑名单机制**（`Hunter` + 隐私强化）：用标准库 `ctypes` 读取前台进程与标题，拆分为`privacy_blacklist`（隐私熔断，严禁截屏和调 VLM）与`slacking_blacklist`（摸鱼高优独立冷却通道）。
6. **v0.1 聚焦核心闭环与热键控制**（暂缓 `reply.py` 语音反驳）：本阶段先不引入麦克风 ASR、系统托盘与网页控制台，保留播报期防打断/防回声锁及 `Ctrl+Alt+M`/`Ctrl+Alt+N` 全局热键。

## 二、精简项目目录树（v0.1 核心文件，纯 Python 3.10+）

```text
DeskNarrator/
├── main.py           # 入口：主调度循环、全局热键（Ctrl+Alt+M/N）与异常落盘 logs/latest_error.txt
├── config.py         # 自动生成 config.json、4 套中文人设/Edge-TTS 音色与双黑名单
├── watcher.py        # ctypes 前台窗口感知、pynput 无内容节奏统计与低清截屏帧差
├── attention.py      # 全局冷却、连说衰减、摸鱼高优通道与近 5 句防复读滑窗
├── narrator.py       # OpenAI 兼容视觉模型调用、JSON 容错解析与口语文本清洗
├── speaker.py        # Edge-TTS + pygame.mixer 异步播报、wave/math 衔接短音与播报锁
├── overlay.py        # tkinter 无边框置顶鼠标穿透、不抢焦点的半透明电影字幕条
├── requirements.txt  # 极简 Python 依赖清单（严禁 Node/Electron/PyQt）
└── install.bat / start.bat  # Windows 一键创建 venv 安装依赖与启动脚本
```

## 三、后续路线图备忘（暂缓待排期，当前不实现）

- **A. 长期记仇与“今日摸鱼账本”**：跨时段记录当日切窗/摸鱼黑历史、今日统计与经典毒舌语录墙。
- **B. 按键语音对喷（STT）**：在 `Ctrl+Alt+R` 文字反驳之外，增加按住说话的语音识别反驳通道。
- **C. 桌面剧场沉浸感打磨**：字幕淡入淡出/打字机效果、人设专属短音效等表现力升级。
