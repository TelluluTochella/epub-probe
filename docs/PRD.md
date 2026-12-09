# 产品开发需求文档（PRD v1.2）：轻量级跨平台 EPUB 可用性检测工具（EpubProbe）

> [!NOTE]
> 本文档记录了 **EpubProbe** 的产品设计规格、双核检测判定标准、单/双窗口切换架构、官方 EpubCheck 自动在线拉取机制及验收要求。

---

## 1. 项目定位与核心特性

开发一款**纯本地运行、轻量快速、跨平台（Windows / macOS / Linux）**的桌面端工具，用于批量扫描本地书库中的 `.epub` 文件，检测其能否正常打开阅读及标准合规性，并支持安全地批量隔离或清理问题文件。

- **视觉与交互标杆**：参考 **dupeGuru** —— 采用系统原生紧凑控件、高信息密度数据表格，以及经典的 **「扫描 → 筛选/标记（Mark）→ 批量处置（Action）」** 工作流。
- **双布局自由切换**：同时支持 **「单窗口整合模式」** 与 **「经典 dupeGuru 双窗口模式（目录窗 + 结果窗）」**，用户可在设置或视图菜单中随时无损切换。
- **双核检测体系 + 按需在线拉取**：既内置零外部依赖的**毫秒级四级实用检测引擎**（面向“阅读器实际能否打开”），又支持调用 **官方 W3C `EpubCheck`**；当本地未安装 `EpubCheck` 时，支持自动从官方 GitHub Releases 仓库拉取版本列表（默认选中 `Latest`）并一键下载解压部署。

---

## 2. 技术栈与跨平台规范

- **编程语言**：Python 3.11+
- **GUI 框架**：`PySide6-Essentials`（精简 QtWidgets 原生桌面组件，剔除臃肿的 WebEngine；利用 `QTableView` + `QAbstractTableModel` + `QSortFilterProxyModel` 保证万级数据行流畅排序筛选；利用 `QSettings` 持久化本地配置）。
- **核心依赖**：Python 标准库（`zipfile`、`xml.etree.ElementTree`、`subprocess`、`urllib.request`、`concurrent.futures`、`pathlib`、`json`）+ `send2trash`（跨平台安全移入回收站）。
- **前后端解耦**：`core/` 模块严禁导入任何 `PySide6` 代码，确保检测内核可独立进行 CLI 调用与 `pytest` 自动化测试。

---

## 3. 核心业务：双核检测引擎设计

扫描过程遵循**严格只读原则**：仅流式读取必要数据，严禁整包解压落盘，严禁修改原文件或改变其修改时间（`mtime`）。

### 3.1 内置四级实用检测引擎（零依赖，面向“能否正常打开”）

| 层级 | 检测项 | 失败时的状态归类 | 错误码示例 |
| :--- | :--- | :--- | :--- |
| **L1 容器层** | 1. 文件存在、可读且大小 `> 0` 字节<br>2. 合法的 ZIP 归档（Central Directory 可正常读取）<br>3. 未设置 ZIP 级密码加密 | `BROKEN`（损坏） | `ERR_EMPTY_FILE`<br>`ERR_BAD_ZIP`<br>`ERR_ZIP_ENCRYPTED` |
| **L2 入口与 DRM 层** | 1. 检查 `META-INF/encryption.xml`、`rights.xml`、`license.lcpl`：识别 Adobe ADEPT、Apple FairPlay、Readium LCP 等正文加密（**排除**仅对字体做 IDPF/Adobe 字体混淆 Font Obfuscation 的合法书籍）<br>2. `META-INF/container.xml` 存在且 XML 可解析，提取有效 `rootfile` (`full-path`) | 1. 命中正文加密 → `DRM`<br>2. 缺失或解析失败 → `BROKEN` | `DRM_PROTECTED`<br>`ERR_NO_CONTAINER`<br>`ERR_CONTAINER_XML` |
| **L3 OPF 与骨架层** | 1. `.opf` 文件在 ZIP 内真实存在且 XML 可解析（提取 `<dc:title>` 与 `<dc:creator>`）<br>2. 解析 `<manifest>` 与 `<spine>`：`<spine>` 至少包含 1 个可读条目<br>3. `<spine>` 引用的所有正文章节文件在 ZIP 内存在且大小 `> 0`（兼容 URL 编码与 UTF-8 路径） | `BROKEN`（损坏） | `ERR_NO_OPF`<br>`ERR_OPF_XML`<br>`ERR_EMPTY_SPINE`<br>`ERR_MISSING_CHAPTER` |
| **L4 深度层（深度模式启用）** | 1. **CRC 全量校验**：调用 `ZipFile.testzip()` 验证无数据块比特损坏<br>2. **章节解码校验**：检查 `<spine>` 章节无致命截断或二进制乱码<br>3. **静态资源与规范检查**：验证 `<manifest>` 中声明的图片/CSS/导航是否存在，检查 `mimetype` 首文件规范 | 1~2 失败 → `BROKEN`<br>3 缺失或不规范 → `WARNING` | `ERR_CRC_CORRUPT`<br>`ERR_HTML_DECODE`<br>`WARN_MISSING_ASSET`<br>`WARN_MIMETYPE` |

### 3.2 官方 W3C EpubCheck 引擎集成与自动在线拉取

1. **未下载时自动在线拉取**：
   - 当用户触发严格规范检测但本地尚未安装 `epubcheck.jar` 时，自动从官方 GitHub Release API（`w3c/epubcheck`）获取发布列表（API 限流时自动回退内置官方稳定版本清单）。
   - 提供版本选择下拉列表，**默认选中 `Latest`（最新正式版，跳过预发布与源码包）**，一键流式下载并校验解压 `epubcheck.jar` 与 `lib/` 至 `./tools/epubcheck/`，完成后无缝继续检测任务。
   - 在「设置」面板中也提供常驻的 `在线下载/切换版本...` 按钮，支持随时升级或切换历史版本。
2. **两种触发入口**：
   - **全局扫描模式**：在扫描下拉框选择 `严格规范检测 (W3C EpubCheck)`。
   - **按需单点/批量复核**：先用「快速模式」秒扫全库，再在结果表格右键选中可疑文件 → `对选中项运行 EpubCheck 深度校验`，原地更新规范报告。
3. **状态映射规则**：
   - `FATAL` 级错误 → `BROKEN`
   - `ERROR` / `WARNING` → 默认归为 `WARNING`（可在设置中开启严格开关将 `ERROR` 也归为 `BROKEN`）
   - 0 错误 0 警告 → `OK`

---

## 4. 界面架构：双窗口模式与单窗口模式自由切换

将 **「目录与扫描配置区（`DirectoryPanel`）」** 与 **「结果列表与操作区（`ResultsPanel`）」** 封装为高内聚的可复用 `QWidget` 组件：

1. **单窗口整合模式（默认）**：单一主窗口内使用垂直 `QSplitter` 上下整合目录面板与结果表格。
2. **经典 dupeGuru 双窗口模式**：独立「目录选择窗口 (Directories)」+ 独立「结果列表窗口 (Results)」，通过菜单 `视图(V)` 或 `设置` 实时切换，切换时目录与已扫描数据 100% 保留。

---

## 5. 安全批量处置与导出

- **支持目录级排除（Normal / Excluded）**：与 dupeGuru 一致，可将特定子目录设为「排除」以在递归扫描时跳过。
- **安全处置动作（均带二次确认）**：
  1. **移至系统回收站**（默认推荐，绝不默认永久删除）。
  2. **移动到隔离文件夹（Quarantine）**：支持保留原相对目录层级树，遇同名文件自动编号避免覆盖。
  3. **导出检测报告**：支持导出 UTF-8 with BOM 的 `CSV`（Excel 双击中文无乱码）与结构化 `JSON`。
