# Smart Table Hub

**English** | [中文](#smart-table-hub---智能表格处理工具)

A lightweight spreadsheet app built with Python and PyQt6. It opens and saves Excel (.xlsx/.xls) and CSV files, and comes with a rich set of data manipulation features.

> The app UI is available in English and Chinese — switch via "View → Language" menu, takes effect after restart.

## Download & Install

Download the installer for your platform from [Releases](https://github.com/StellarStar255/stellar_smart_table_quick_analysing_hub/releases/latest):

| Platform | Installer |
|---|---|
| macOS (Apple Silicon) | `SmartTableHub-<版本>-macos-arm64.dmg` |
| Ubuntu / Debian | `SmartTableHub-<版本>-linux-amd64.deb` |
| Windows 10/11 (64-bit) | `SmartTableHub-<版本>-windows-x64-setup.exe` |

From v1.16.10, macOS releases support **Apple Silicon only**. Intel Macs are no longer supported; [v1.16.9](https://github.com/StellarStar255/stellar_smart_table_quick_analysing_hub/releases/tag/v1.16.9) is the last historical release with an Intel package.

Once installed, the app checks for new versions automatically. You can also update in one click via "Help → Check for Updates..." (download → SHA256 verification → silent install → automatic restart).

> On macOS, if you see a "cannot verify the developer" warning on first launch, go to
> System Settings → Privacy & Security and click "Open Anyway" (this only happens when the installer is not notarized by Apple).

## Quick Start

```bash
# Pass a file path directly (positional argument)
python smart_table_quick_analysing_hub.py data.xlsx
python smart_table_quick_analysing_hub.py /path/to/file.csv

# Specify a file with -f or --file
python smart_table_quick_analysing_hub.py -f report.xlsx
python smart_table_quick_analysing_hub.py --file /path/to/data.xlsx

# Show help
python smart_table_quick_analysing_hub.py -h

```

## Features

Latest release: [v1.16.13 — Keep the window open after closing the last document](https://github.com/StellarStar255/stellar_smart_table_quick_analysing_hub/releases/tag/v1.16.13).

- **Themes and control skins**: View → Appearance offers Follow system plus Deep blue, Night purple, Amber, Midnight, Light and Pink, with muted surfaces, subtle selections and coordinated controls. Combine any theme with Standard, Rounded or Compact controls. Changes apply immediately across document windows and dialogs, and are remembered at restart. Compact mode reduces row spacing while respecting zoom. Formula hints, reference colors and Python syntax adapt to the background; workbook cell fills, data and undo history are preserved. 中文入口：视图 → 外观 → 主题 / 控件皮肤。
- **Independent spreadsheet windows**: Open several files at once using the file picker, drag and drop, or command-line paths. Each document keeps its own edits, undo history, filters and previews. The Window Navigator lists all open documents; click to switch, close a selected document, or use Float Navigator / Dock Navigator. Reopen a hidden navigator from View → Window Navigator. Opening the same file again activates its existing window.
  - The embedded navigator has its own resizable sidebar beside the table. Each row shows a filename and its folder to distinguish identically named workbooks; hover for the full path. Use the top-right arrows to float/dock or hide the sidebar, and the bottom close button to close the selected document. After closing the last document, use New or Open in the same window.
- **Image and video columns**: Right-click a column header and choose "Set as Image Column" to preview local images or videos (including mixed columns). Videos have play/pause and seek controls; double-click to open a separate viewer. Relative paths resolve from the spreadsheet folder. Video format support depends on the available media codecs.
  - Videos show decoded preview frames before playback, including in the thumbnail strip. Mark multiple columns to compare the same row in vertically split panels; drag the divider to resize. Each panel shows its column name and keeps its own prefix. Thumbnail strips can be expanded individually.
  - Set an optional folder prefix when marking the column, or edit it later via "Set Image Column Prefix...". For example, prefix `/Users/me/media` plus cell `clip.mp4` opens `/Users/me/media/clip.mp4`. Absolute paths are used as-is; prefixes are remembered per file and column.

### 📊 File Operations
- **Multi-format support**: Open and save .xlsx, .xls, and .csv files
- **Smart encoding detection**: Automatically detects CSV file encodings (UTF-8, GBK, GB2312, and more)
- **Quick import/export**: One-click CSV import and export
- ✨ **Smart save**: The save dialog pre-selects the file name so you can rename it instantly
- ✨ **Save vs. Save As**:
  - **Save**: switches to the new file after saving
  - **Save As**: saves a copy while you keep editing the original file

### ✏️ Data Editing
- **Intuitive editing**: Double-click any cell to edit
- **Copy & paste**: Standard copy/paste operations
- **Undo/redo**: Full undo/redo support (up to 500 steps), including row/column insert & delete, sort, and promote-to-header
- **Batch operations**: Multi-row selection and bulk deletion

### 🧮 Cell Formulas
- **Excel-consistent grid**: Fixed letter columns (A/B/C...), row 1 is the editable header row, data starts at row 2 — formula coordinates mean exactly the same thing here and in Excel
- **Excel-style formulas**: Type `=` in any cell, e.g. `=SUM(A2:A10)`, `=IF(A2>10, "high", "low")`
- **47 function names**: SUM / AVERAGE / MAX / MIN / COUNT / COUNTA / COUNTIF / SUMIF / AVERAGEIF / COUNTIFS / SUMIFS / AVERAGEIFS / IF / IFERROR / AND / OR / NOT / VLOOKUP / XLOOKUP / INDEX / MATCH / TODAY / NOW / DATE / YEAR / MONTH / DAY / WEEKDAY / DAYS / DATEDIF / ABS / INT / ROUND / ROUNDUP / ROUNDDOWN / POWER / SQRT / MOD / CONCAT / CONCATENATE / LEFT / RIGHT / MID / LEN / UPPER / LOWER / TRIM, with arbitrary nesting
- **Excel syntax**: `=` and `<>` comparisons, TRUE/FALSE, absolute references (`$A$1`), criteria like `">10"` and wildcards in COUNTIF/SUMIF
- **Formula bar and wizard**: Edit complete formulas with explicit commit/cancel, see background result previews, fill function arguments by picking ranges, and click error references to navigate. Unfinished drafts require a decision before context changes.
- **Formula assistance**: Function completion (Tab), cursor-aware argument help, searchable `fx` library, error explanations and colored reference ranges. [Usage guide](docs/formulas.md).
- **Auto recalculation**: Dependent formulas update when referenced cells change
- **References follow your data**: Formulas adjust automatically on sort and row/column insert/delete (deleted references show `#REF!`); copy/paste shifts relative references like Excel fill; filtering suspends formulas and restores them when filters are cleared
- **Error codes**: `#DIV/0!`, `#NAME?`, `#NUM!`, `#VALUE!`, `#REF!`, `#N/A`
- **Round-trip with Excel**: Formulas are read from and written back to .xlsx as real formulas

### 🔧 Data Processing
- **Sorting**: Sort by one or more columns, each ascending or descending (stable; blanks last)
- **Filtering**: Multiple conditions including equals, contains, greater than, and less than
  - ✨ Pick filter values from a dropdown list
  - ✨ All active filters shown as live tags
  - ✨ Click a tag to edit the filter, click X to remove it
  - ✨ Stack multiple filter conditions
- **Find & replace**: Global find and replace
- **Insert/delete**: Flexible row and column insertion and deletion

### 🐍 Python Data Analysis
- **Presets with a parameter form**: pick a preset (pivot table, group & aggregate, Top N, charts, cleaning...) and choose column names from dropdowns instead of editing strings; the form and the code stay in sync both ways
- **Column-name autocomplete**: type inside quotes to complete column names (Ctrl+Space to force), or insert them from the toolbar menu
- **Results and charts inline**: DataFrames appear in a result table, matplotlib figures in a chart tab (copy / save as PNG); pivot row labels and multi-level columns are flattened for you
- **Friendly errors**: a wrong column name shows the failing line, close matches, and the list of available columns
- **Whole-workbook access**: `sheets['name']`, `df_full` (unfiltered), `selection` and `selected_columns` are available in your code
- **Write back**: save a result as a new sheet, replace the current sheet, or append the result columns to the current sheet (always confirmed first, always undoable)
- **History**: the last 30 runs and the editor content are kept across restarts
- **AI code generation** (optional): describe the analysis in plain language and let Claude write the pandas code, or ask it to fix the last error. Needs `pip install anthropic` and an Anthropic API key (menu AI → Settings); only column names, types and a few sample values are sent, never the whole table

### 📈 Statistics
- **Descriptive statistics**: View complete statistics for your data in one click
- **Common functions**: Sum, average, max, min, and count
- **Instant calculation**: Select a column and get its statistics right away

## Keyboard Shortcuts

**File Operations**
- `Ctrl+N`: New file
- `Ctrl+Shift+N`: New window
- `Ctrl+Shift+L`: Show or hide Window Navigator (also available at the left of the toolbar)
- `Ctrl+Shift+W`: Close window (checks unsaved changes)
- `Ctrl+Q`: Quit all windows (stops if closing is cancelled)
- `Ctrl+O`: Open file
- `Ctrl+S`: Save (switches to the new file after saving)
- `Ctrl+Shift+S`: Save As a copy (keep editing the original file)

**Editing** (Ctrl = Cmd on macOS)
- `Ctrl+Z`: Undo; `Ctrl+Y` / `Ctrl+Shift+Z`: Redo
- `Ctrl+X` / `Ctrl+C` / `Ctrl+V`: Cut / Copy / Paste
- `Delete` / `Backspace`: Clear selected cells
- `Ctrl+D` / `Ctrl+R`: Fill down / fill right from the first row / column of the selection
- `Ctrl+Enter`: Commit without moving; with a multi-cell selection, fills every selected cell (formulas shift like Excel)
- `F4` (while editing a formula): Cycle the reference under the caret `A1` → `$A$1` → `A$1` → `$A1`
- `Alt+=`: AutoSum the contiguous numbers above (or to the left)
- `Ctrl+;` / `Ctrl+Shift+;`: Insert today's date / current time
- `Ctrl+Shift+=`: Insert as many rows as selected (columns when whole columns are selected); `Ctrl+Shift+-`: delete them
- `Ctrl+F` / `Ctrl+H`: Find / Replace
- Just type on a selected cell to overwrite it (Excel-style); arrow keys commit and move
- `Enter`: Commit and move down (`Shift+Enter` moves up); `Tab` commits and moves right, and a following `Enter` returns to the column where you started tabbing
- `F2` / double-click: Edit in place with the caret at the end; `Esc` cancels

**Navigation & Selection**
- `↑` / `↓`: Move up/down (auto page-turn at boundaries)
- `Ctrl+↑/↓/←/→`: Jump to the table edge; add `Shift` to extend the selection
- `Ctrl+Home` / `Ctrl+End`: First data cell / last cell
- `Shift+Space` / `Ctrl+Space` (`^Space` on macOS): Select the whole row / column
- `Ctrl+G` / `F5`: Go to a cell (e.g. `B12`) or row number
- `Ctrl+PgUp` / `Ctrl+PgDn`: Previous / next sheet
- `Page Up` / `Page Down`: Previous/next page
- `Home` / `End`: First/last row of the current page

## Run from Source

### 1. Clone or download the project

```bash
cd smart_table_quick_analysing_hub
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Run the app

```bash
python smart_table_quick_analysing_hub.py
```

## System Requirements

- Python 3.8 or later
- OS: Windows, macOS (Apple Silicon only), Linux

## Dependencies

- `pandas`: Core data processing
- `numpy`: Numerical computation
- `openpyxl`: Excel file I/O
- `PyQt6`: GUI framework

## User Guide

### Interactive Tutorial

The first launch shows a spotlight tour, following the tutorial style of
[Stellar Smart Terminal](https://github.com/StellarStar255/stellar_smart_terminal).
Reopen it any time from **Help → Tutorial**. Try filtering, dragging columns,
entering a formula, and opening the right-click menu in the real interface;
completed actions advance automatically. **Back**, **Skip this step**, and
**Exit tutorial** are always available.

A blank document gets temporary sample data for practice, cleared when you exit.
On an existing document, the column-moving and formula steps provide explanations.
Opening or creating another document ends the tour. The tutorial supports Chinese
and English.

### Basic Operations

1. **Create a new spreadsheet**
   - Click "File" > "New" or press `Ctrl+N`
   - Creates an empty 100-row x 26-column spreadsheet by default

2. **Open an existing file**
   - Click "File" > "Open" or press `Ctrl+O`
   - Select an .xlsx, .xls, or .csv file

3. **Edit data**
   - Double-click any cell to start editing
   - Press `Enter` to confirm your input
   - Press `Esc` to cancel editing

4. **Save your file**

   **Save (switch to the new file)**:
   - Click "Save" on the toolbar or press `Ctrl+S`
   - A dialog appears with the file name pre-selected
   - Rename and save; the app switches to the new file automatically

   **Save As (keep editing the original file)**:
   - Click "Save As" on the toolbar or press `Ctrl+Shift+S`
   - Saves a copy to a new file while you keep editing the original
   - Great for backups or exporting filtered results

### Advanced Features

#### Sorting
1. Click "Data" > "Sort"
2. Choose the column to sort
3. Choose ascending or descending order
4. Click "Sort"

Alternatively, click a column header for quick sorting.

#### Filtering
1. Click "Data" > "Filter"
2. Choose a column and a condition
3. Click the "Value" dropdown arrow and pick a value from the list (or type one)
4. Click "Apply Filter"
5. Filter tags appear below the toolbar
6. Click a tag to edit the filter, click X to remove it
7. Click "Clear All Filters" to restore the original data

**Multiple filters**:
- Apply as many filter conditions as you like, one after another
- All conditions are combined (AND logic)
- The filter bar shows every active filter condition

#### Statistical Analysis
1. Click "Statistics" > "Descriptive Statistics" for a full summary
2. Or pick a specific function (sum, average, etc.)
3. Choose the column to calculate
4. View the result

#### Find & Replace
1. Click "Edit" > "Find & Replace"
2. Enter the search text and the replacement text
3. Click "Replace All"

## Comparison with Excel

| Feature | Smart Table Hub | Microsoft Excel |
|------|-------------|-----------------|
| Open Excel files | ✅ | ✅ |
| Save Excel files | ✅ | ✅ |
| CSV support | ✅ | ✅ |
| Data editing | ✅ | ✅ |
| Sorting & filtering | ✅ | ✅ |
| Basic statistics | ✅ | ✅ |
| Find & replace | ✅ | ✅ |
| Undo/redo | ✅ (500 steps, incl. structural ops) | ✅ |
| Free, no subscription | ✅ | ❌ (desktop app is paid; the web version is free with limited features) |
| Open source | ✅ | ❌ |
| Linux support | ✅ | ❌ |
| Cell formulas | ✅ (47 function names) | ✅ |
| Charts | ⚠️ Planned | ✅ |

> Comparison based on publicly available information as of September 2026 and may become outdated.

## Roadmap

- [x] Excel-compatible formula evaluation (43 functions, nesting, auto-recalc, `#REF!` tracking)
- [x] Keep formulas while filtering (suspended as static values during filtering, restored and recalculated when filters are cleared)
- [ ] Data visualization (charts)
- [ ] Conditional formatting
- [ ] Pivot tables
- [x] Multiple worksheets (create, delete, switch with `Ctrl+PgUp` / `Ctrl+PgDn`)
- [ ] More data processing functions
- [ ] Themes and style customization

## FAQ

**Q: Some Excel files won't open?**
A: Make sure the `openpyxl` library is installed. Legacy .xls files require the `xlrd` library.

**Q: My CSV file shows garbled characters. What can I do?**
A: The app automatically tries multiple encodings (UTF-8, GBK, GB2312, and more). If the problem persists, convert the encoding with a text editor first.

**Q: Does it handle large files?**
A: The app limits the display to the first 1,000 rows for performance. For files with over 100,000 rows, a dedicated database tool is recommended. This tool works best with small to medium datasets (<100k rows).

**Q: Can I export to PDF?**
A: Not in the current version; it is being considered for a future release.

**Q: I see ghosting/double images on macOS. How do I fix it?**
A: Fixed in v1.1.0. The app now detects macOS and adjusts its display settings automatically.

**Q: Opening large files is slow or laggy?**
A: Performance was optimized in v1.2.0. Turn off the "Image Preview" toggle on the toolbar for maximum performance. The app uses paginated display with 50 rows per page.

**Q: Photos in the image preview look squashed?**
A: Fixed in v1.2.0. Images now keep their original aspect ratio without stretching. Photos in 16:9, 4:3, square, and other ratios all display correctly.

**Q: I set 50 rows per page but only 20 are shown?**
A: Fixed in v1.2.0. Previously the row count was automatically reduced for files with many columns. The algorithm has been improved to guarantee at least 30-50 rows. A status hint is shown for files with an exceptionally large number of columns (>150).

## License

This project is licensed under the MIT License — free to use, modify, and distribute.

## Trademarks

Microsoft and Excel are trademarks of the Microsoft group of companies. Smart Table Hub is an independent project and is not affiliated with, endorsed by, or sponsored by Microsoft. References to Excel are made solely to describe file-format compatibility and comparable features.

## Contributing

Issues and Pull Requests are welcome!

---

# Smart Table Hub - 智能表格处理工具

[English](#smart-table-hub) | **中文**

一个使用 Python 和 PyQt6 构建的轻量表格工具，可打开和保存 Excel（.xlsx/.xls）与 CSV 文件，并提供丰富的数据处理功能。

> 应用界面支持中英文切换，菜单「视图 → 语言 / Language」，切换后重启生效。

## 下载安装

从 [Releases](https://github.com/StellarStar255/stellar_smart_table_quick_analysing_hub/releases/latest) 下载对应平台的安装包：

| 平台 | 安装包 |
|---|---|
| macOS（Apple Silicon） | `SmartTableHub-<版本>-macos-arm64.dmg` |
| Ubuntu / Debian | `SmartTableHub-<版本>-linux-amd64.deb` |
| Windows 10/11（64 位） | `SmartTableHub-<版本>-windows-x64-setup.exe` |

从 v1.16.10 起，Mac **仅支持 Apple Silicon（Apple 芯片）**，Intel Mac 停止支持；[v1.16.9](https://github.com/StellarStar255/stellar_smart_table_quick_analysing_hub/releases/tag/v1.16.9) 是最后提供 Intel 包的历史版本。

安装后应用会自动检查新版本，也可通过菜单「帮助 → 检查更新...」
一键升级（下载 → SHA256 校验 → 静默安装 → 自动重启）。

> macOS 首次打开若提示"无法验证开发者"，请在
> 系统设置 → 隐私与安全性 中点击"仍要打开"（安装包未经 Apple 公证时才会出现）。

## Quick Start

```bash
# 直接传入文件路径（位置参数）
python smart_table_quick_analysing_hub.py data.xlsx
python smart_table_quick_analysing_hub.py /path/to/file.csv

# 使用 -f 或 --file 参数指定文件
python smart_table_quick_analysing_hub.py -f report.xlsx
python smart_table_quick_analysing_hub.py --file /path/to/data.xlsx

# 查看帮助信息
python smart_table_quick_analysing_hub.py -h

```




## 功能特性

最新版本：[v1.16.13 — 关闭最后一份文档后保留窗口](https://github.com/StellarStar255/stellar_smart_table_quick_analysing_hub/releases/tag/v1.16.13)。

- **主题配色优化**：六套手动主题采用低饱和背景、柔和表头与选中底色，统一按钮、面板、滚动条和焦点提示；支持标准、圆润、紧凑三种控件皮肤。
- **单元格内容换行优化**：英文单词和 JSON 字段名按词边界折行，中文正常换行，仅调整显示，不向原始内容插入换行符。

- **图片与视频列**：右键列头选择「设为图片列」，即可在右侧查看本地图片或视频，同一列可混放。视频支持播放、暂停和拖动进度，双击可打开独立查看窗口。相对路径以表格所在文件夹为基准，视频格式支持取决于可用的媒体解码器。
  - 视频在播放前会显示实际预览画面，缩略条也显示视频画面。可将多列同时设为图片列，在右侧上下分割的面板中核对同一行，拖动分隔条可调节高度。各面板标明列名，前缀独立保存；多列时可按需展开各自的缩略条。
  - 设置时可填写文件夹前缀，也可通过「设置图片列前缀...」修改。例如前缀 `/Users/me/media` 加单元格 `clip.mp4`，即可打开 `/Users/me/media/clip.mp4`。完整路径按原样使用，前缀按文件和列记忆。

### 📊 文件操作
- **多个独立窗口**：打开对话框支持多选，也可一次拖入多个文件，每个窗口独立编辑、撤销、筛选和预览。窗口导航列出全部已打开的文件，点击切换或关闭选中的文档，可通过「悬浮导航 / 内嵌导航」切换模式；隐藏后从「视图 → 窗口导航」重新显示。同一文件重复打开时激活已有窗口。
  - 内嵌导航在表格左侧独立占位，可拖动分隔条调宽。条目分两行显示文件名和目录，便于区分同名表格；悬停查看完整路径。右上角箭头用于切换悬浮/内嵌或收起，底部按钮可关闭选中的文档。关闭最后一份文档后，可在原窗口继续新建或打开文件。
- **多格式支持**: 打开和保存 .xlsx, .xls, .csv 文件
- **智能编码**: 自动检测CSV文件编码（UTF-8, GBK, GB2312等）
- **快速导入导出**: 一键导入/导出CSV文件
- ✨ **智能保存**: 保存时弹出对话框，文件名自动全选，方便快速修改
- ✨ **保存 vs 保存为**:
  - **保存**：保存后切换到新文件
  - **保存为**：保存副本但继续编辑原文件

### ✏️ 数据编辑
- **直观编辑**: 双击单元格即可编辑
- **复制粘贴**: 支持标准的复制粘贴操作
- **撤销重做**: 完整的撤销/重做功能（最多 500 步），增删行列、排序、设为表头也能撤销
- **批量操作**: 支持多行选择和批量删除

### 🧮 单元格公式
- **Excel 一致的网格**: 固定字母列（A/B/C...），第 1 行是可编辑的表头行，数据从第 2 行起——公式坐标与 Excel 完全一致，跨应用含义相同
- **Excel 风格公式**: 单元格输入 `=` 即可，如 `=SUM(A2:A10)`、`=IF(A2>10, "高", "低")`
- **47 个函数名**: SUM / AVERAGE / MAX / MIN / COUNT / COUNTA / COUNTIF / SUMIF / AVERAGEIF / COUNTIFS / SUMIFS / AVERAGEIFS / IF / IFERROR / AND / OR / NOT / VLOOKUP / XLOOKUP / INDEX / MATCH / TODAY / NOW / DATE / YEAR / MONTH / DAY / WEEKDAY / DAYS / DATEDIF / ABS / INT / ROUND / ROUNDUP / ROUNDDOWN / POWER / SQRT / MOD / CONCAT / CONCATENATE / LEFT / RIGHT / MID / LEN / UPPER / LOWER / TRIM，支持任意嵌套
- **Excel 语法**: `=`、`<>` 比较符，TRUE/FALSE，绝对引用（`$A$1`），COUNTIF/SUMIF 支持 `">10"` 条件和通配符
- **公式栏与参数向导**：查看完整公式并确认/取消，后台预览结果，逐项填写参数并选区，点击错误地址定位；未完成草稿在切换、保存或关闭前明确处理。
- **公式输入助手**：Tab 补全函数、按光标位置解释参数、`fx` 搜索函数与示例、错误原因和修正建议、引用区域着色。[使用说明](docs/formulas.md)。
- **自动重算**: 被引用单元格变化时依赖公式自动更新
- **引用跟随数据**: 排序、插入/删除行列后公式自动调整（被删引用显示 `#REF!`），复制粘贴时相对引用平移（同 Excel 填充）；筛选期间公式挂起，清除筛选后恢复重算
- **错误码**: `#DIV/0!`、`#NAME?`、`#NUM!`、`#VALUE!`、`#REF!`、`#N/A`
- **与 Excel 互通**: 公式从 .xlsx 读入，保存时也以真公式写回

### 🔧 数据处理
- **排序**: 支持多列排序，每列可分别指定升序/降序（稳定排序，空值排最后）
- **筛选**: 支持等于、包含、大于、小于等多种筛选条件
  - ✨ 从下拉列表选择筛选值
  - ✨ 实时显示所有筛选条件标签
  - ✨ 点击标签编辑筛选，点击X删除筛选
  - ✨ 支持多个筛选条件叠加
- **查找替换**: 全局查找和替换功能
- **插入/删除**: 灵活插入和删除行列

### 🐍 Python 数据分析
- **带参数表单的预设**：选一个预设（透视表、分组聚合、TopN、图表、清洗……），列名从下拉框里选，不用改字符串；表单和代码双向同步
- **列名补全**：在引号里打字自动补全列名（Ctrl+Space 强制弹出），也可从工具栏菜单直接插入
- **结果与图表内嵌**：DataFrame 显示在结果表页，matplotlib 图显示在图表页（可复制 / 存 PNG）；透视表的行标签和多级列名自动展开
- **友好报错**：列名写错时给出出错行、相近列名和当前可用列
- **访问整个工作簿**：代码里可用 `sheets['名字']`、`df_full`（筛选前全表）、`selection`（当前选区）、`selected_columns`
- **结果回写**：结果可存为新 Sheet、替换当前 Sheet、或追加为当前 Sheet 的新列（都会先确认，都可撤销）
- **历史记录**：最近 30 次运行和编辑器内容重启后仍在
- **AI 生成代码**（可选）：用一句话描述分析需求，由 Claude 生成 pandas 代码，或让它修复上次报错。需要 `pip install anthropic` 和 Anthropic API Key（菜单 AI → 设置）；只发送列名、类型和少量样例值，不上传整张表

### 📈 数据统计
- **描述性统计**: 一键查看数据的完整统计信息
- **常用函数**: 求和、平均值、最大值、最小值、计数
- **实时计算**: 选择列后即可计算统计值

### ⌨️ 快捷键

**文件操作**
- `Ctrl+N`: 新建文件
- `Ctrl+Shift+N`: 新建窗口
- `Ctrl+Shift+L`: 显示/隐藏窗口导航（也可点击工具栏最左侧的「窗口导航」）
- `Ctrl+Shift+W`: 关闭窗口（检查未保存修改）
- `Ctrl+Q`: 退出全部窗口（取消关闭时停止退出）
- `Ctrl+O`: 打开文件
- `Ctrl+S`: 保存文件（保存后切换到新文件）
- `Ctrl+Shift+S`: 保存为副本（继续编辑原文件）

**编辑操作**（macOS 上 Ctrl 即 Cmd）
- `Ctrl+Z`: 撤销；`Ctrl+Y` / `Ctrl+Shift+Z`: 重做
- `Ctrl+X` / `Ctrl+C` / `Ctrl+V`: 剪切 / 复制 / 粘贴
- `Delete` / `Backspace`: 清空选中单元格
- `Ctrl+D` / `Ctrl+R`: 用选区首行 / 首列向下 / 向右填充
- `Ctrl+Enter`: 提交但不移动；选中多格时填满整个选区（公式按 Excel 规则平移）
- `F4`（编辑公式时）: 循环切换光标处引用 `A1` → `$A$1` → `A$1` → `$A1`
- `Alt+=`: 自动求和（上方连续数字，其次左侧）
- `Ctrl+;` / `Ctrl+Shift+;`: 插入今天日期 / 当前时间
- `Ctrl+Shift+=`: 插入与选区等高的行（整列选区时插入列）；`Ctrl+Shift+-`: 删除
- `Ctrl+F` / `Ctrl+H`: 查找 / 替换
- 选中单元格后直接打字即覆盖输入（与 Excel 一致），方向键提交并移动
- `Enter`: 提交并下移（`Shift+Enter` 上移）；`Tab` 提交并右移，之后按 `Enter` 回到开始 Tab 的那一列
- `F2` / 双击: 光标编辑模式（光标在末尾），`Esc` 取消

**导航与选择**
- `↑` / `↓`: 上下移动（到边界时自动翻页）
- `Ctrl+↑/↓/←/→`: 跳到表格边缘；加 `Shift` 扩展选区
- `Ctrl+Home` / `Ctrl+End`: 第一个数据格 / 最后一格
- `Shift+Space` / `Ctrl+Space`（macOS 为 `^Space`）: 选中整行 / 整列
- `Ctrl+G` / `F5`: 定位到单元格（如 `B12`）或行号
- `Ctrl+PgUp` / `Ctrl+PgDn`: 上一个 / 下一个 Sheet
- `Page Up` / `Page Down`: 上一页/下一页
- `Home` / `End`: 当前页首行/末行

## 安装方法

### 1. 克隆或下载项目

```bash
cd smart_table_quick_analysing_hub
```

### 2. 安装依赖

```bash
pip install -r requirements.txt
```

### 3. 运行程序

```bash
python smart_table_quick_analysing_hub.py
```

## 系统要求

- Python 3.8 或更高版本
- 操作系统: Windows, macOS（仅 Apple Silicon）,Linux

## 依赖库

- `pandas`: 数据处理核心库
- `numpy`: 数值计算支持
- `openpyxl`: Excel文件读写
- `PyQt6`: GUI界面

## 使用指南

### 互动新手教程

首次启动会显示聚光灯式引导，参考
[Stellar Smart Terminal](https://github.com/StellarStar255/stellar_smart_terminal)
的教程方式。也可随时从 **帮助 → 新手教程** 重看。在真实界面中试着点筛选箭头、
拖动列头、输入公式、打开右键菜单，完成后会自动进入下一步；随时可点
**上一步**、**跳过此步** 或 **退出教程**。

空白表会载入临时示例数据供练习，退出时清除；已有文档中的拖列和公式步骤
只作讲解。打开或新建其他文档时教程会结束。教程支持中英文。

### 基本操作

1. **创建新表格**
   - 点击"文件" > "新建"或按 `Ctrl+N`
   - 默认创建 100行 x 26列 的空表格

2. **打开现有文件**
   - 点击"文件" > "打开"或按 `Ctrl+O`
   - 选择 .xlsx, .xls 或 .csv 文件

3. **编辑数据**
   - 双击任意单元格开始编辑
   - 输入数据后按 `Enter` 保存
   - 按 `Esc` 取消编辑

4. **保存文件**

   **保存（切换到新文件）**:
   - 点击工具栏"保存"或按 `Ctrl+S`
   - 弹出对话框，文件名自动全选
   - 修改文件名后保存，程序自动切换到新文件

   **保存为（继续编辑原文件）**:
   - 点击工具栏"保存为"或按 `Ctrl+Shift+S`
   - 保存副本到新文件，但继续编辑原文件
   - 适合保存备份或导出筛选结果

### 高级功能

#### 数据排序
1. 点击"数据" > "排序"
2. 选择要排序的列
3. 选择升序或降序
4. 点击"排序"

或者：直接点击列标题进行快速排序

#### 数据筛选
1. 点击"数据" > "筛选"
2. 选择列、条件
3. 点击"值"下拉箭头，从列表选择值（或手动输入）
4. 点击"应用筛选"
5. 工具栏下方会显示筛选条件标签
6. 点击标签可编辑，点击X删除筛选
7. 点击"清除所有筛选"恢复原始数据

**多重筛选**：
- 可以连续应用多个筛选条件
- 所有条件会叠加（AND关系）
- 筛选栏会显示所有激活的筛选条件

#### 统计分析
1. 点击"统计" > "描述性统计"查看完整统计
2. 或选择具体函数（求和、平均值等）
3. 选择要计算的列
4. 查看结果

#### 查找替换
1. 点击"编辑" > "查找替换"
2. 输入查找内容和替换内容
3. 点击"全部替换"

## 功能对比

| 功能 | Smart Table Hub | Microsoft Excel |
|------|-------------|-----------------|
| 打开Excel文件 | ✅ | ✅ |
| 保存Excel文件 | ✅ | ✅ |
| CSV支持 | ✅ | ✅ |
| 数据编辑 | ✅ | ✅ |
| 排序筛选 | ✅ | ✅ |
| 基本统计 | ✅ | ✅ |
| 查找替换 | ✅ | ✅ |
| 撤销重做 | ✅ (500 步，含结构操作) | ✅ |
| 免费、无需订阅 | ✅ | ❌（桌面版收费；网页版免费但功能受限） |
| 开源 | ✅ | ❌ |
| Linux 支持 | ✅ | ❌ |
| 单元格公式 | ✅（47 个函数名） | ✅ |
| 图表 | ⚠️ 待开发 | ✅ |

> 对比基于 2026 年 9 月的公开信息，可能随时间变化。

## 未来规划

- [x] 兼容 Excel 的公式计算（43 个函数、嵌套、自动重算、`#REF!` 追踪）
- [x] 筛选时保留公式（筛选期间挂起为静态值，清除筛选后恢复并重算）
- [ ] 数据可视化（图表）
- [ ] 条件格式化
- [ ] 数据透视表
- [x] 多工作表支持（新建、删除，`Ctrl+PgUp` / `Ctrl+PgDn` 切换）
- [ ] 更多数据处理函数
- [ ] 主题和样式定制

## 常见问题

**Q: 无法打开某些Excel文件？**
A: 请确保安装了 `openpyxl` 库。对于较老的 .xls 文件，需要 `xlrd` 库。

**Q: CSV文件乱码怎么办？**
A: 程序会自动尝试多种编码（UTF-8, GBK, GB2312等），如仍有问题，可以先用文本编辑器转换编码。

**Q: 支持大文件吗？**
A: 程序会自动限制显示前1000行以保证性能。对于超过10万行的大文件，建议使用专业数据库工具。本工具适合中小型数据集（<10万行）。

**Q: 可以导出PDF吗？**
A: 当前版本暂不支持，未来版本会考虑添加。

**Q: macOS上显示有重影怎么办？**
A: v1.1.0已修复此问题。程序会自动检测macOS并调整显示设置。

**Q: 打开大文件很慢或卡顿？**
A: v1.2.0已优化性能。关闭工具栏的"图片预览"开关可获得极致性能。程序使用分页显示，每页50行。

**Q: 图片预览中的照片被拉扁变形？**
A: v1.2.0已修复此问题。图片现在会保持原始宽高比，不会拉伸变形。16:9、4:3、正方形等不同比例的照片都能正确显示。

**Q: 设置每页50行，但实际只显示20行？**
A: v1.2.0已修复此问题。之前对于多列文件会自动降低显示行数，现在优化了算法，确保至少显示30-50行。如果列数特别多（>150列），会显示状态提示。

## 许可证

本项目采用 MIT 许可证，可自由使用、修改和分发。

## 商标声明

Microsoft 和 Excel 是微软公司集团的商标。Smart Table Hub 是独立项目，与微软没有任何隶属、背书或赞助关系。文中提及 Excel 仅用于说明文件格式兼容性和功能对照。

## 贡献

欢迎提交 Issue 和 Pull Request！
