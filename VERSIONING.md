# DeskNarrator（桌面旁白君）版本迭代与发布规范

本文档定义 DeskNarrator 后续所有小版本迭代的版本号规则、历史压缩包保护铁律及标准发布流程。

---

## 一、版本号规则（只增小版本，不改大版本）

采用三段式语义化版本号：`v{大版本}.{次版本}.{小版本}`，当前主线锁定为 **`v0.3.x`**：

- **大版本号（`0.3`）保持不变**：日常功能新增（如后续路线图中的 A / B / C）、体验优化、Bug 修复均属于小版本迭代，**一律不改动大版本号**（除非未来明确规划架构级大改版）。
- **小版本号（末位数字）逐次递增**：
  - 当前已归档基线：`DeskNarrator_v0.3_Win64_Portable.zip`（对应代码基线 `0.3.0`）
  - 下一次新增功能或修复后的打包：`0.3.1` → `DeskNarrator_v0.3.1_Win64_Portable.zip`
  - 再下一次迭代：`0.3.2` → `DeskNarrator_v0.3.2_Win64_Portable.zip`
  - 以此类推（`0.3.3`、`0.3.4`……）。
- **唯一版本定义源**：[source/version.py](source/version.py) 中的 `APP_VERSION` 字段，程序日志、控制台界面与打包脚本均自动读取该字段，无需四处手动修改。

---

## 二、成品目录与历史压缩包保护铁律

`release/` 目录严格遵循 **“运行目录滚动更新，历史压缩包只增不删”** 原则：

```text
release/
├── DeskNarrator/                              # 当前最新版可直接双击运行的解压目录（每次打包滚动更新）
│   ├── DeskNarrator.exe
│   ├── _internal/
│   └── README.md
├── DeskNarrator_v0.3_Win64_Portable.zip       # 上一代历史归档包（永久保留，严禁删除或覆盖）
├── DeskNarrator_v0.3.1_Win64_Portable.zip     # 小版本迭代新包
└── DeskNarrator_v0.3.2_Win64_Portable.zip     # 后续迭代持续累积归档
```

1. **绝不删除或覆写历史 `.zip`**：每次打包产出带新小版本号的便携压缩包，上一代及所有历史 `.zip` 均完整保留，方便随时回滚或对比验收。
2. **脚本防误覆盖锁**：`source/build_exe.bat` 打包前会自动检测目标 `DeskNarrator_v{APP_VERSION}_Win64_Portable.zip` 是否已存在；若已存在则直接中止并提示先递增 `source/version.py` 中的小版本号。
3. **分发包洁净要求**：所有成品包内仅包含 `DeskNarrator.exe`、`_internal/` 与 `README.md`，严禁混入开发者的个人 `config.json`、`logs/` 或 `.bat` 脚本。

---

## 三、小版本迭代标准发布流程（4 步）

1. **开发与源码自测**：在 `source/` 目录完成功能新增或修复，通过 `source/start.bat` 完成源码模式验证。
2. **递增小版本号**：打开 `source/version.py`，仅将 `APP_VERSION` 末位数字 `+1`（例如 `"0.3.0"` → `"0.3.1"`），不改 `0.3`。
3. **同步变更记录**：在下方【版本发布记录】表补充本次小版本的日期、压缩包名与核心改动摘要（如有新增用户功能同步微调 `README.md`）。
4. **一键出新包**：双击运行 `source/build_exe.bat`，自动滚动更新 `release/DeskNarrator/` 并生成新的 `release/DeskNarrator_v0.3.x_Win64_Portable.zip`（自动保留所有历史 `.zip`）。

---

## 四、版本发布记录（Changelog）

| 版本 | 归档压缩包 | 发布日期 | 核心变更摘要 |
| :--- | :--- | :--- | :--- |
| `v0.3.2` | `DeskNarrator_v0.3.2_Win64_Portable.zip` | 2026-12-06 | 全量安全与稳定性加固：本地控制台新增 256 位随机 Token 鉴权与 Host/Origin/Fetch Metadata/Referer 防护（阻断 CSRF 与 DNS 重绑定）；新增自身控制台窗口三层隐私自屏蔽；新增无音频/未配 Key 前置拦截、VLM/TTS 失败指数退避与摸鱼 `SKIP` 冷却防空耗；配置支持局部合并保护与原子落盘；暂停/纯文本停截屏与隐私键鼠缓冲清零；同音/多音字升级单遍正则替换严格隔离字幕；原生窗口 `stderr` 异步防死锁、字幕代际防抢藏、Windows 独占端口顺延、错误日志 1 MB 轮转、前端划词保活/托盘 TTS 同步/自定义语速与根 `.gitignore` |
| `v0.3.1` | `DeskNarrator_v0.3.1_Win64_Portable.zip` | 2026-12-05 | 扩充至 7 套内置人设（新增毒舌损友、中二大反派、宫斗剧太后）；新增完整「自定义人设工坊」（支持模板复制、台词范例与专属三引擎语音绑定、托盘动态热同步）；默认隐藏隐私词表/多音字表/AI高级项/排错面板并新增独立「设置」页热显隐；隐私熔断日志全脱敏 |
| `v0.3.0` | `DeskNarrator_v0.3_Win64_Portable.zip` | 2026-12-05 | 正式软件化初版：原创多尺寸图标、`pywebview` 原生暗黑主窗口与双进程隔离、防多开互斥锁、免 Python 独立 `.exe` 打包、60 秒真实轨迹防瞎编、文字反驳对喷、三引擎情感语音与 `README.md` |
