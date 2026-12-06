# DeskNarrator（桌面旁白君）

<p align="center">
  <img src="source/icon_preview.png" alt="DeskNarrator Icon" width="128" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011%20(64--bit)-0078D6?style=flat-square" alt="Windows 10/11" />
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/Release-v0.3.2-5E6AD2?style=flat-square" alt="v0.3.2" />
  <img src="https://img.shields.io/badge/License-MIT-34D399?style=flat-square" alt="MIT License" />
</p>

<p align="center">
  <strong>一款运行在 Windows 上的轻量级第三人称桌面实时吐槽旁白工具。</strong><br />
  它安静地常驻在你的系统托盘里，基于最近 60 秒的真实桌面操作轨迹观察你的摸鱼、狂删代码、高频切窗与发呆——平时懂得主动闭嘴，抓到破绽时用戏精腔调语音与底部电影字幕优雅补刀，还支持你随时按快捷键和它文字对喷。
</p>

---

## 核心特性

- **7 套高把玩度中文人设 + 自定义人设工坊**
  - 内置 **史丹利的寓言（冷幽默旁白）**、**动物世界（纪录片老教授）**、**王家卫（疏离文艺腔）**、**暴躁电竞解说**、**毒舌损友**、**中二大反派**、**宫斗剧太后（甄嬛体）** 7 套去 AI 味、15–32 字短平快讽刺人设。
  - **自定义人设工坊**：支持新建、以任意内置人设为模板一键复制魔改、编辑与删除；支持配置 1–3 句口癖范例（Few-shot）、语速偏移（`-30%` 到 `+30%`）及三引擎专属语音绑定；保存后主界面与系统托盘子菜单实时热同步。
  - **主动闭嘴（`SKIP`）与智能冷却**：画面平淡时保持沉默，配合全局冷却、连说衰减、摸鱼高优冷却、异常指数退避与近 5 句滑窗防复读，绝不喋喋不休、绝不空耗模型额度。
- **60 秒真实操作轨迹防瞎编**
  - 实时维护最近 60 秒（最多 8 站）真实行为轨迹（跨进程与同进程切标签停留秒数、敲键/退格/滚轮/点击节奏与静止发呆时长），强约束模型只锚定真实发生过的细节吐槽，拒绝凭空脑补。
- **隐私熔断 + 自身控制台自屏蔽 + 摸鱼高优抓包**
  - **隐私熔断黑名单**：命中密码管理器、无痕窗口、网银、支付、验证码等敏感窗口时硬跳过，**严禁截屏、严禁调模型、绝不记入轨迹、立即清空当期键鼠节奏缓冲**，且日志严格脱敏。
  - **自身控制台自屏蔽**：自动识别并屏蔽 DeskNarrator 自身主窗口、反驳框及浏览器兜底页，防止查看 API Key 或编辑规则时误截屏上传。
  - **摸鱼高优黑名单**：命中 B 站、抖音、Steam、微博、小红书、YouTube 等页面时走独立高优冷却通道当场揭穿。
- **快捷键文字对喷（`Ctrl + Alt + R`）**
  - 随时呼出屏幕底部极简暗黑输入框顶嘴反驳，按 `Enter` 发送后自动归还原窗口焦点（点击外部自动收起），旁白会结合最近 60 秒轨迹证据进行单轮毒舌反击。
- **11 家主流 AI 服务商双协议开箱即用**
  - 独立槽位保留各自 Key，切换厂商不覆盖：`DeepSeek`（支持一键关闭思考模式低延迟响应）、`OpenAI`、`Google Gemini`、`Anthropic Claude`（原生 Messages 协议）、`阿里云百炼 Qwen-VL`、`智谱 GLM-4V`、`火山方舟豆包视觉`、`硅基流动`、`OpenRouter`、`本地 Ollama` 及 `自定义中转站`；关闭视觉开关自动降级为纯文本脑补模式（零截屏）。
- **三引擎情感语音 + 单遍多音字纠错（绝不污染字幕）**
  - **Edge-TTS（默认免费开箱即响）**：自动探测 Windows 系统代理并强制 IPv4，按情绪动态调语速/音高；内置单遍最长词优先多音字替音表，**仅作用于语音合成文本，屏幕字幕、日志及其他引擎 100% 保持正确原字**。
  - **Fish Audio**：直连 `s1` 模型，支持自定义 `Reference ID` 与高表现力声线。
  - **OpenAI TTS / 硅基流动 CosyVoice2**：支持按导演生成的 `style_instruction` 动态控制语气（冷笑、叹气、压抑崩溃、先扬后抑）。
- **正式桌面软件体验（免 Python 解压即用）**
  - 纯 Python 3.10+ 架构（零 Node.js / Electron / PyQt），采用 `pywebview`（Edge WebView2）独立子进程隔离原生暗黑主窗口（缺少 WebView2 时自动降级默认浏览器不崩溃）。
  - 独立 **「设置」** 页可按需热显隐隐私词表、多音字表、实时日志、AI 高级参数与故障排查面板（默认保持极简清爽，底层拦截与纠错照常 100% 生效）。
  - 底部电影字幕条支持 Windows DPI 缩放感知、鼠标完全穿透、绝不抢焦点、音画严格同步（语音合成失败绝不弹哑巴字幕）。

---

## 快速上手（免 Python 绿色便携版）

适用于任意 **64 位 Windows 10 / 11** 电脑，无需安装 Python：

1. 前往本仓库右侧 **Releases** 页面，下载最新便携压缩包（如 `DeskNarrator_v0.3.2_Win64_Portable.zip`）。
2. 将压缩包解压到任意文件夹（保持 `DeskNarrator.exe` 与 `_internal` 文件夹在同一目录下）。
3. 双击 **`DeskNarrator.exe`** 启动程序：
   - *首次运行提示*：因个人开源软件未购买付费商业代码签名证书，Windows Defender / SmartScreen 可能弹出“Windows 已保护你的电脑”蓝色提醒；本仓库全部源码完全公开透明，点 **「更多信息」→「仍要运行」** 即可（也可按下方开发者指南直接用源码运行或自行打包）。
   - 首次运行会自动在同级目录生成默认 `config.json`，并弹出原生暗黑主窗口与右下角系统托盘图标。
4. 在主窗口点击 **「立即配置」**（或左侧 **「AI 服务商」**）：
   - 选择常用模型服务商（如 `DeepSeek`、`阿里云百炼`、`OpenAI`、`Gemini`、`Claude` 或本地 `Ollama`）；
   - 填入对应的 `API Key`（本地 Ollama 免填），点击 **「保存并热生效」**。
5. 点击主窗口右上角 **`X`** 即可自动隐藏退居系统托盘后台静默运行；切换到任意其他窗口，按下 **`Ctrl + Alt + N`** 即可试听第一句旁白吐槽。
6. 如需彻底退出程序，请右键右下角托盘图标选择 **「退出 DeskNarrator」**，或点主窗口顶栏 **「退出程序」**。

---

## 全局快捷键速查

| 快捷键 | 功能说明 |
| :--- | :--- |
| **`Ctrl + Alt + N`** | 无视冷却立刻看屏吐槽一次（仍受隐私熔断与防自拍保护） |
| **`Ctrl + Alt + R`** | 弹出极简暗黑输入框与旁白单轮文字对喷（`Enter` 发送 / `Esc` 或点击外部取消） |
| **`Ctrl + Alt + M`** | 暂停 / 恢复旁白（暂停时立刻静音、停止截屏并更新托盘角标） |

---

## 高表现力语音引擎配置指南

在主窗口 **「语音引擎」** 中可随时热切换以下 3 种引擎（亦可在 **「人设工坊」** 中为单个人设绑定专属音色）：

1. **Edge-TTS（默认免费）**
   - 无需 API Key，开箱即响；代理模式默认 `auto`（自动跟随 Windows 系统代理），也可手动填 `none` 直连或指定代理地址。
   - 如需增改中文多音字读音规则，可先在左侧 **「设置」** 开启 **「显示 Edge-TTS 多音字 / 同音词替换表」**，再前往 **「语音引擎」** 编辑（如 `一行 → 一航`、`重装 → 虫装`）。
2. **Fish Audio**
   - 注册 Fish Audio 获取 `API Key` 与音色 `Reference ID`，在控制台切换至 `Fish Audio` 填入并保存即可（默认模型 `s1`）。
3. **硅基流动 CosyVoice2 / OpenAI TTS**
   - **硅基流动 CosyVoice2**：`Base URL` 填 `https://api.siliconflow.cn/v1`，模型 `FunAudioLLM/CosyVoice2-0.5B`，开启 **“注入 CosyVoice2 语气提示前缀”** 即可按每句语气指令动态变腔调。
   - **OpenAI `gpt-4o-mini-tts`**：`Base URL` 填 `https://api.openai.com/v1`，模型 `gpt-4o-mini-tts`，关闭上述前缀开关（自动改走原生 `instructions` 参数）。

---

## 隐私与安全边界

- **绝不记录按键内容**：键鼠监听仅统计客观节奏（敲键/删除/滚轮/点击频次与空闲时长），绝不读取、保存或上传任何具体按键字符；进入隐私窗口或自身控制台时立即清空当期键鼠节奏缓冲。
- **隐私熔断与自身控制台自屏蔽**：命中 `privacy_blacklist` 或前台为 DeskNarrator 自身窗口时直接阻断截屏、帧差、模型调用与 60 秒轨迹记录，防止误将 API Key 或隐私词表截屏上传。
- **本地控制台安全防护**：本地 FastAPI 服务仅绑定 `127.0.0.1`，每次启动生成独立 256 位随机会话 Token，强制校验 `Host`、`Origin`、`Sec-Fetch-Site`、`Referer` 与 `HttpOnly; SameSite=Strict` Cookie，并配置 `Cache-Control: no-store`，阻断跨站请求伪造（CSRF）、DNS 重绑定与未授权本地读取。
- **按需传图与暂停零截屏**：暂停/静音、未配 Key 或纯文本模式下完全停止截屏；视觉模式下仅在通过注意力门控准备吐槽时才编码低清压缩画面（≤640px JPEG）发往你自己配置的模型接口，不会后台录屏或向任何第三方服务器上报数据。
- **数据完全本地化**：`config.json`（原子写入防损坏）、轮转错误日志 `logs/latest_error.txt` 与临时音频（播完即删）均保存在程序同级目录；不写开机自启动，不改系统注册表。

---

## 开发者指南（源码运行与一键打包）

全部源码位于 `source/` 目录，纯 Python 3.10+ 零前端构建：

```text
DeskNarrator/
├── README.md
├── VERSIONING.md               # 小版本迭代规范与变更记录
├── LICENSE                     # MIT 开源协议
├── THIRD_PARTY_NOTICES.md      # 第三方开源组件许可声明
└── source/
    ├── main.py                 # 主入口：双进程分发、防多开互斥锁与全局热键调度
    ├── version.py              # 唯一版本号定义源
    ├── config.py               # 路径隔离、多服务商预设、7 套内置/自定义人设与原子落盘
    ├── watcher.py              # ctypes 前台感知、60 秒真实轨迹、隐私熔断与自身自屏蔽
    ├── attention.py            # 注意力门控（冷却、连说衰减、失败指数退避、防复读）
    ├── narrator.py             # 双协议（openai_compat / anthropic）导演大脑与事实锚定
    ├── speaker.py              # 三引擎情感语音、音画同步与单遍多音字替音
    ├── overlay.py              # tkinter DPI 感知鼠标穿透字幕条与暗黑反驳输入框
    ├── reply.py                # Ctrl+Alt+R 单轮文字反驳对喷协调器
    ├── tray.py                 # Windows 系统托盘（动态人设子菜单与图标缓存）
    ├── app_window.py           # pywebview 原生主窗口（独立子进程隔离 + 浏览器兜底）
    ├── web_panel.py / panel.html  # FastAPI + uvicorn 本地安全控制台
    ├── generate_icon.py        # 1024px 超采样原创矢量多尺寸图标生成器
    ├── DeskNarrator.spec       # PyInstaller --onedir --noconsole 打包配置
    └── install.bat / start.bat / build_exe.bat
```

1. **安装虚拟环境**：进入 `source/` 双击 `install.bat`，自动创建 `.venv` 并安装 `requirements.txt` 全部依赖。
2. **源码调试运行**：双击 `source/start.bat`（保留终端窗口查看实时分段 `[耗时]` 与调试日志）。
3. **自行构建独立 `.exe`**：参考 [VERSIONING.md](VERSIONING.md)，双击 `source/build_exe.bat` 即可生成洁净的独立运行目录与便携 `.zip`。

---

## 常见问题排查

- **看不到错误日志或遇到接口报错？**
  - 先在左侧 **「设置」** 中打开 **「显示故障排查与错误日志面板」**，再点左侧 **「故障排查」** 即可查看并一键复制 `logs/latest_error.txt`。
- **精简版 Windows 10 无法打开原生主窗口？**
  - 若系统缺少 Edge WebView2 运行时，程序会自动降级使用系统默认浏览器打开控制台，语音、字幕与托盘均不受影响。
- **Edge-TTS 合成超时或延迟偏高？**
  - 检查 **「语音引擎 → 代理模式」**（默认 `auto` 自动探测系统代理，也可切换 `none` 直连测试），或改用国内直连的硅基流动 CosyVoice2 / Fish Audio 引擎。

---

## 开源协议、第三方许可与免责声明

- **本项目开源协议**：本项目原创源代码采用 [MIT License](LICENSE) 开源。
- **第三方依赖声明**：本项目及便携分发包使用了 `pygame`（LGPL-2.1）、`edge-tts` / `pystray` / `pynput`（LGPL-3.0）及 `PyInstaller` 等优秀开源组件，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- **开发方式说明**：本项目由作者主导产品策划、交互打磨与真机验收，并借助 AI 编程助手协作完成代码实现、多轮安全审计与自动化回归测试；欢迎提交 Issue 或 PR 共同改进。
- **创意致敬与免责声明**：
  - 本项目内置的人设风格名称与文案仅作风格化创意致敬，与《The Stanley Parable》官方及其他任何影视作品、创作者或品牌无隶属或授权关系；
  - 本项目**不包含、不分发**任何受版权保护的游戏素材或配音员声音样本；
  - 请自行遵守所接入大模型 API 及第三方语音服务（含 Edge-TTS、Fish Audio、CosyVoice2 等）的各自使用条款与当地法律法规。

---

## 致谢与灵感来源

本项目的交互理念受到以下优秀开源项目的启发（全部代码均为针对 Windows 桌面体验的独立原创实现）：
- [Alradyin/wallie-V2](https://github.com/Alradyin/wallie-V2)（注意力沉默门控 `SKIP`、停顿检测与防复读思路）
- [buddyh/narrator](https://github.com/buddyh/narrator)（屏幕视觉旁白流水线与多风格人设）
- [FerryCorleone/Hunter](https://github.com/FerryCorleone/Hunter)（前台黑名单抓包、口语清洗与反驳对喷交互）
- [cbh123/narrator](https://github.com/cbh123/narrator)（短平快滚动旁白节奏）
