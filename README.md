# EpubProbe — 轻量级本地 EPUB 可用性批量检测工具

纯本地运行、参考 **dupeGuru** 高密度紧凑交互风格的跨平台（Windows / macOS / Linux）EPUB 批量检测与隔离清理工具。

## 核心特性

1. **双核三档检测引擎（支持官方 EpubCheck 自动在线拉取）**
   - **快速检测（默认）**：内置四级引擎 L1~L3（校验空文件、ZIP 容器、DRM 加密与合法字体混淆区分、`META-INF/container.xml`、OPF `<manifest>` 与 `<spine>` 正文章节完整性），毫秒级判断主流阅读器能否正常打开。
   - **深度检测**：内置 L1~L4（增加全包 ZIP CRC 数据块校验、正文章节乱码/截断解码校验、图片/CSS/目录等静态资源缺失检查）。
   - **严格规范检测 (W3C EpubCheck)**：
     - **未安装自动拉取**：首次使用严格规范检测（或在结果表右键对单书复核）时，若本地尚未安装官方 `epubcheck`，自动从官方 GitHub Release 仓库拉取可用版本列表（**下拉选择，默认选中 `Latest` 最新正式版**），一键下载并解压部署至 `./tools/epubcheck/`，完成后无缝继续检测。
     - 也可随时在 `文件 -> 设置 -> 在线下载/切换版本...` 中升级或切换历史版本（如 `v5.x` / `v4.2.6`）。
2. **双窗口 / 单窗口自由切换**
   - **单窗口整合模式**：目录栏与高密度结果表格上下同屏，一屏完成拖入、扫描与处置。
   - **经典 dupeGuru 双窗口模式**：独立的「目录选择窗口 (Directories)」+「结果列表窗口 (Results)」，通过菜单 `视图(V)` 或 `设置` 随时无损切换，已添加目录、扫描结果与勾选状态完整保留。
3. **安全批量处置（Mark & Action）**
   - 支持直接拖拽文件夹或 `.epub` 文件导入、目录级「正常扫描 / 排除」规则、`Space` 空格键批量勾选、一键标记所有「损坏」或「损坏 + DRM」项。
   - 支持**移至系统回收站**、**移动到隔离文件夹（支持保留原相对目录层级且重名自动编号不覆盖）**、以及导出 **Excel 兼容 CSV (UTF-8 BOM) / JSON** 检测报告。

## 下载与直接运行

- **Windows 免安装绿色版**：前往本仓库 [**Releases**](https://github.com/Telluluu/epub-probe/releases) 页面下载最新发布的压缩包，完整解压后直接运行其中的 `EpubProbe.exe` 即可（无需安装 Python）。

## 从源码运行与本地构建

要求 Python `3.11+`。在仓库根目录下执行：

### Windows (PowerShell)

```powershell
# 1. 创建虚拟环境并安装依赖
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt

# 2. 启动程序（也可直接双击运行根目录下的 run_epubprobe.bat）
.\.venv\Scripts\python main.py

# 3. 运行自动化测试
.\.venv\Scripts\pytest -v

# 4. 本地打包 Windows 应用（构建产物输出至 ./build/EpubProbe/，已被 .gitignore 忽略）
.\.venv\Scripts\pip install pyinstaller
.\.venv\Scripts\python scripts/build_windows.py
```

### macOS / Linux

```bash
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
./.venv/bin/python main.py
```
