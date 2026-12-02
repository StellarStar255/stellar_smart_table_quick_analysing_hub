# -*- coding: utf-8 -*-
"""
Smart Table Hub PyQt6 主窗口。

对应旧版 Tkinter 实现的核心功能：
文件读写 / Sheet 管理 / 表格编辑 / 筛选 / 排序 / 剪贴板 / 查找替换 / 统计 / 缩放。

Qt 的 QTableView 是虚拟化渲染，因此旧版的行分页、列分页、增量加载、
虚拟滚动条等全部性能补丁在这里都不需要了。
"""

import bisect
import csv
import io
import os
import re
from collections import OrderedDict

import numpy as np
import pandas as pd

from PyQt6.QtCore import (
    Qt, QTimer, QSettings, QEvent, QPoint, QRect, QItemSelection,
    QItemSelectionModel, pyqtSignal, QPersistentModelIndex, QModelIndex, QSignalBlocker,
)
from PyQt6.QtGui import (
    QAction, QKeySequence, QFont, QFontMetrics, QColor, QPainter, QPen, QTextOption,
)
from PyQt6.QtWidgets import (
    QMainWindow, QTableView, QVBoxLayout, QHBoxLayout, QWidget, QLabel,
    QTabBar, QToolBar, QPushButton, QMessageBox, QFileDialog,
    QInputDialog, QAbstractItemView, QAbstractItemDelegate, QStyledItemDelegate,
    QStyle, QMenu, QCheckBox, QDialog,
    QDialogButtonBox, QListWidget, QListWidgetItem, QPlainTextEdit,
    QApplication, QDockWidget, QLineEdit, QSplitter,
)

from core.formula_engine import FormulaEngine
from core.formula_help import local, reference_tokens
from .formula_assistant import FormulaAssistant, FormulaLibrary, FormulaPreviewEdit
from .formula_workbench import FormulaWorkbench
from . import file_io, filter_engine, xlsx_filters
from .pandas_model import PandasTableModel, to_numeric_or_keep

# 视图第 0 行是虚拟表头行；所有视图行 <-> 数据行换算共用此常量
HEADER_ROWS = PandasTableModel.HEADER_ROWS


class _RectSelection:
    """矩形选区的 (row, col) 成员判断，替代逐格集合（全选时省内存）。"""

    __slots__ = ("r0", "r1", "c0", "c1")

    def __init__(self, r0, r1, c0, c1):
        self.r0, self.r1, self.c0, self.c1 = r0, r1, c0, c1

    def __contains__(self, rc):
        r, c = rc
        return self.r0 <= r <= self.r1 and self.c0 <= c <= self.c1


class _RangeSelection:
    """多个矩形选区的 (row, col) 成员判断（不连续选区，同样不逐格展开）。"""

    __slots__ = ("rects",)

    def __init__(self, rects):
        self.rects = [_RectSelection(*r) for r in rects]

    def __contains__(self, rc):
        return any(rc in rect for rect in self.rects)


def _selection_ranges(sel_model):
    """选区里有效且非空的 QItemSelectionRange 列表。

    整列/全选时 selectedIndexes() 会为每一格生成 QModelIndex（百万行时
    直接耗尽内存），所有批量操作都应从这些范围推导行列，而不是逐格枚举。
    """
    if sel_model is None:
        return []
    return [r for r in sel_model.selection() if r.isValid() and not r.isEmpty()]


def _rows_in_ranges(ranges, min_row=0, max_row=None):
    """范围覆盖的视图行号（升序去重），可裁到 [min_row, max_row]。"""
    rows = set()
    for rg in ranges:
        bottom = rg.bottom() if max_row is None else min(rg.bottom(), max_row)
        rows.update(range(max(rg.top(), min_row), bottom + 1))
    return sorted(rows)


def _cols_in_ranges(ranges, max_col=None):
    """范围覆盖的列号（升序去重），可裁到 max_col。"""
    cols = set()
    for rg in ranges:
        right = rg.right() if max_col is None else min(rg.right(), max_col)
        cols.update(range(rg.left(), right + 1))
    return sorted(cols)


def _iter_range_cells(ranges, min_row=0):
    """逐格遍历范围（视图坐标），不经过 QModelIndex。"""
    for rg in ranges:
        for r in range(max(rg.top(), min_row), rg.bottom() + 1):
            for c in range(rg.left(), rg.right() + 1):
                yield r, c


# 可直接打开的文件后缀（打开对话框 / 拖拽 / 粘贴文件共用）
TEXT_EXTS = (".csv", ".tsv", ".txt")
_OPENABLE_EXTS = (".xlsx", ".xls") + TEXT_EXTS


def _is_text_format(path):
    """CSV/TSV/TXT 等按文本表格读写的文件。优先用 file_io 的判定。"""
    fn = getattr(file_io, "is_text_format", None)
    if fn is not None:
        return bool(fn(path))
    return os.path.splitext(str(path))[1].lower() in TEXT_EXTS


def _widget_alive(w):
    """底层 C++ 对象是否还在（窗口被销毁后访问会抛 RuntimeError）。"""
    try:
        w.isVisible()
        return True
    except RuntimeError:
        return False


def _isna_scalar(v):
    try:
        return v is None or v != v
    except Exception:
        return False
from .dialogs import LoadingProgressDialog
from .filter_dialog import FilterDialog
from .header_filter import (ColumnFilterPopup, FilterHeaderView, arrow_rect_in,
                            paint_arrow, MIN_SECTION_FOR_ARROW)
from .find_dialog import FindReplaceDialog
from .sort_dialog import SortDialog
from .image_panel import ImagePreviewPanel
from qtui.i18n import tr
from qtui.image_utils import is_video, resolve_media_path

# 背景色选项（与 Tkinter 版一致的六色 + 清除）
CELL_COLORS = [
    ("红色", "#a04040"), ("橙色", "#b07030"), ("黄色", "#a89a30"),
    ("绿色", "#3f7a44"), ("蓝色", "#3a6ea5"), ("紫色", "#7a4f9d"),
]

FILE_CONFIG_PATH = os.path.expanduser("~/.smart_table_hub/qt_file_config.json")

MAX_SHEET_CACHE = 5
AUTO_SAVE_DELAY_MS = 30000
DEFAULT_ROWS, DEFAULT_COLS = 100, 26


def _make_settings():
    """用户偏好（窗口布局、复制列名开关等）的存储；测试可替换为临时 ini。"""
    return QSettings("SmartTableHub", "SmartTableHubQt")


def _file_config_entry(path):
    """读取单个文件的持久化配置（图片列、最后停留的 sheet 等）。"""
    import json
    try:
        with open(FILE_CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f).get(os.path.abspath(path), {})
    except (OSError, ValueError):
        return {}


def _col_letter(n):
    """0 -> A, 25 -> Z, 26 -> AA"""
    result = ""
    n += 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        result = chr(65 + rem) + result
    return result


_PEN_DARK = QColor(0, 0, 0)      # 浅底黑字
_PEN_LIGHT = QColor(255, 255, 255)  # 深底白字


class _FastCellDelegate(QStyledItemDelegate):
    """精简单元格绘制：跳过 QStyle 全套状态机，只画背景/选中/文字。

    默认代理每格要取 7~8 种角色并跑完整样式流程，是大数据量滚动
    卡顿的最后一块开销；这里只取 3 种角色，且缓存文本截断结果。
    编辑器相关行为全部继承默认实现，不受影响。
    """

    _PAD = 4  # 文字左右内边距

    def __init__(self, model, parent=None):
        super().__init__(parent)
        self._model = model
        self._elide_cache = {}   # (text, width) -> 截断后的文本
        self.active_editor = None  # 当前打开的单元格编辑器（公式点选引用用）

    def createEditor(self, parent, option, index):
        editor = super().createEditor(parent, option, index)
        self.active_editor = editor
        view = self.parent()
        # 打字模式（直接敲字开始的编辑，Excel 的 Enter 模式）：方向键提交并移动；
        # 光标模式（F2/双击）：方向键在文本内移动光标，且光标放到末尾而不是全选
        typing = bool(getattr(view, "_typing_pending", False))
        editor._typing_mode = typing
        editor._edit_index = QPersistentModelIndex(index)   # 点选时区分"本格"与被盖住的邻格
        editor._point_drag = False
        if isinstance(editor, QLineEdit) and index.row() > 0:
            editor.setMaxLength(2147483647)
            editor.formula_assistant = FormulaAssistant(editor, view)
            workbench = getattr(view.window(), 'formula_workbench', None)
            if workbench:
                editor.textChanged.connect(lambda _text, e=editor, w=workbench: w.cell_editor_changed(e))
        if not typing and isinstance(editor, QLineEdit):
            QTimer.singleShot(0, lambda e=editor: self._caret_to_end(e))
        return editor

    def setEditorData(self, editor, index):
        workbench = getattr(self.parent().window(), 'formula_workbench', None)
        pending_preview = (workbench and getattr(workbench.window, '_preview_cell', None) == (index.row(), index.column())
                           and (getattr(workbench.window, '_preview_formula_pending', False)
                                or workbench.window._preview_save_timer.isActive()))
        if workbench and isinstance(editor, QLineEdit) and ((workbench.dirty and workbench.cell == index) or pending_preview):
            text = workbench.edit.text() if workbench.dirty else workbench.window.cell_preview_text.toPlainText()
            workbench.dirty = False
            workbench.window._preview_formula_pending = False
            workbench.window._preview_save_timer.stop()
            editor.setText(text)
            if getattr(editor, '_typing_mode', False):
                editor.selectAll()
            workbench.update_state()
            QTimer.singleShot(0, workbench.update_state)
        else:
            super().setEditorData(editor, index)

    @staticmethod
    def _caret_to_end(editor):
        try:
            if editor.isVisible():
                editor.deselect()
                editor.end(False)
        except RuntimeError:
            pass   # 编辑器已销毁

    _ARROW_DELTAS = {
        Qt.Key.Key_Down: (1, 0), Qt.Key.Key_Up: (-1, 0),
        Qt.Key.Key_Left: (0, -1), Qt.Key.Key_Right: (0, 1),
    }

    def destroyEditor(self, editor, index):
        if hasattr(editor, 'formula_assistant'):
            editor.formula_assistant.clear()
        if editor is self.active_editor:
            self.active_editor = None
        super().destroyEditor(editor, index)
        window = self.parent().window()
        if hasattr(window, 'formula_workbench'):
            QTimer.singleShot(0, window._after_cell_editor_closed)

    def eventFilter(self, editor, event):
        view = self.parent()
        if (event.type() == QEvent.Type.KeyPress and editor is self.active_editor
                and isinstance(editor, QLineEdit) and isinstance(view, _ExcelTableView)):
            assistant = getattr(editor, 'formula_assistant', None)
            if assistant and assistant.composing:
                return False
            if assistant and assistant.handle_key(event):
                return True
            key = event.key()
            mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if assistant and not assistant.validate_commit():
                    return True
                if mods & Qt.KeyboardModifier.ControlModifier:
                    # Excel：Ctrl+Enter 提交且不移动；有多格选区时填满整个选区
                    view.commit_and_fill(editor)
                    return True
                view.commit_and_move(editor, -1 if shift else 1, 0, enter=True)
                return True
            if key == Qt.Key.Key_F4 and editor.text().startswith("="):
                # Excel：公式编辑中 F4 循环切换光标处引用的绝对/相对（A1→$A$1→A$1→$A1）
                view.toggle_absolute_ref(editor)
                return True
            if key == Qt.Key.Key_Tab:
                if assistant and not assistant.validate_commit():
                    return True
                view.commit_and_move(editor, 0, 1, tab=True)
                return True
            if key == Qt.Key.Key_Backtab:
                if assistant and not assistant.validate_commit():
                    return True
                view.commit_and_move(editor, 0, -1, tab=True)
                return True
            if (key in self._ARROW_DELTAS and mods == Qt.KeyboardModifier.NoModifier
                    and getattr(editor, "_typing_mode", False)
                    and not editor.text().startswith("=")):
                # 打字模式下方向键 = 提交并移动（公式输入除外：保留光标移动/点选）
                dr, dc = self._ARROW_DELTAS[key]
                view.commit_and_move(editor, dr, dc)
                return True
        # 公式编辑器是会随文字变宽的 QExpandingLineEdit，长公式会盖住右侧
        # 邻格，点击落在编辑器里而到不了表格。这里接住：点在本格范围内照常
        # 移光标；点在被盖住的邻格上且光标处可插引用时，插入该格引用，
        # 拖动扩成区域引用（与视图 mousePressEvent 的点选逻辑一致）
        if (editor is self.active_editor and isinstance(editor, QLineEdit)
                and event.type() in (QEvent.Type.MouseButtonPress,
                                     QEvent.Type.MouseMove,
                                     QEvent.Type.MouseButtonRelease)):
            if self._point_mode_mouse(editor, event):
                return True
        # 公式点选引用（Excel point mode）：正在输入公式且光标处可插入
        # 引用时，点击表格导致的失焦不提交编辑器——随后视图的
        # mousePressEvent 会把点中的单元格引用插入公式
        if (event.type() == QEvent.Type.FocusOut
                and editor is self.active_editor):
            view = self.parent()
            assistant = getattr(editor, 'formula_assistant', None)
            workbench = getattr(view.window(), 'formula_workbench', None)
            if workbench and QApplication.focusWidget() in (workbench.edit, getattr(workbench.window, 'cell_preview_text', None)):
                return True
            if (getattr(editor, '_formula_library_open', False)
                    or event.reason() in (Qt.FocusReason.ActiveWindowFocusReason, Qt.FocusReason.PopupFocusReason)):
                return True
            if (isinstance(view, _ExcelTableView)
                    and view._formula_editor() is editor
                    and view._point_insert_start(editor) is not None):
                w = QApplication.focusWidget()
                if w is view or w is view.viewport():
                    return False
            if assistant and not assistant.validate_commit():
                QTimer.singleShot(0, editor.setFocus)
                return True
        return super().eventFilter(editor, event)

    def _point_mode_mouse(self, editor, event):
        """编辑器内的鼠标事件转成点选引用；返回 True 表示已处理。"""
        view = self.parent()
        if not isinstance(view, _ExcelTableView):
            return False
        etype = event.type()
        if etype == QEvent.Type.MouseButtonRelease:
            if getattr(editor, "_point_drag", False):
                editor._point_drag = False
                view._point_anchor = None
                return True
            return False
        pos_vp = editor.mapTo(view.viewport(), event.position().toPoint())
        if etype == QEvent.Type.MouseMove:
            if not getattr(editor, "_point_drag", False):
                return False
            idx = view.indexAt(pos_vp)
            if idx.isValid() and view._formula_editor() is editor:
                view._drag_point_range(editor, idx)
            return True
        # MouseButtonPress
        if event.button() != Qt.MouseButton.LeftButton or view._formula_editor() is not editor:
            return False
        own = getattr(editor, "_edit_index", None)
        own_index = QModelIndex(own) if own is not None and own.isValid() else QModelIndex()
        if own_index.isValid() and view.visualRect(own_index).contains(pos_vp):
            return False          # 本格范围内：正常放光标
        idx = view.indexAt(pos_vp)
        if not idx.isValid() or idx == own_index:
            return False
        if not view._insert_point_ref(editor, idx):
            return False
        view._point_anchor = idx
        editor._point_drag = True
        editor.setFocus()
        return True

    def paint(self, painter, option, index):
        model = self._model
        rect = option.rect
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        # 背景：选中 > 单元格色/行高亮 > 斑马纹
        if selected:
            painter.fillRect(rect, option.palette.highlight())
        else:
            bg = model.data(index, Qt.ItemDataRole.BackgroundRole)
            if bg is not None:
                painter.fillRect(rect, bg)
            elif index.row() % 2:
                painter.fillRect(rect, option.palette.alternateBase())

        text = model.data(index, Qt.ItemDataRole.DisplayRole)
        if text:
            if selected:
                pen_color = option.palette.highlightedText().color()
            else:
                fg = (model.data(index, Qt.ItemDataRole.ForegroundRole)
                      if (model.formulas or index.row() == 0) else None)
                if fg is not None:
                    pen_color = fg
                elif bg is not None and bg.alpha() == 255:
                    # 不透明自定义底色（文件填充/表头橙底）按亮度配黑白字，
                    # 避免深色主题下浅底白字不可读
                    lum = (299 * bg.red() + 587 * bg.green()
                           + 114 * bg.blue()) // 1000
                    pen_color = _PEN_DARK if lum >= 128 else _PEN_LIGHT
                else:
                    pen_color = option.palette.text().color()
            painter.setPen(pen_color)
            is_header = index.row() == 0
            if is_header:
                # 表头行加粗（自绘委托不走模型的 FontRole）
                bold = QFont(option.font)
                bold.setBold(True)
                painter.setFont(bold)
                metrics = QFontMetrics(bold)
            else:
                painter.setFont(option.font)
                metrics = option.fontMetrics
            avail = rect.width() - 2 * self._PAD
            arrow_box = None
            if is_header and isinstance(view := self.parent(), _ExcelTableView) \
                    and view.has_filter_arrow(index.column()):
                arrow_box = arrow_rect_in(rect)
                avail -= arrow_box.width() + 2
            # 粗体宽度不同，缓存键必须区分表头行，且按对应字体度量省略
            key = (text, avail, is_header)
            elided = self._elide_cache.get(key)
            if elided is None:
                elided = metrics.elidedText(
                    text, Qt.TextElideMode.ElideRight, avail)
                if len(self._elide_cache) > 100_000:
                    self._elide_cache.clear()
                self._elide_cache[key] = elided
            align = model.data(index, Qt.ItemDataRole.TextAlignmentRole)
            painter.drawText(rect.adjusted(self._PAD, 0, -self._PAD, 0),
                             align, elided)
            if arrow_box is not None:
                # 列筛选箭头：颜色跟列名文字一致（橙底白字/浅底黑字都可读）
                header = view.horizontalHeader()
                filtered = (index.column() in header.filtered_columns
                            if isinstance(header, FilterHeaderView) else False)
                paint_arrow(painter, arrow_box, filtered, pen_color)

        if (index.row() > 0 and (index.row() - HEADER_ROWS, index.column()) in model.formulas
                and FormulaEngine.is_error(text)):
            painter.save()
            painter.setPen(QPen(QColor('#d17b20'), 2))
            painter.drawLine(rect.right() - 8, rect.top() + 2, rect.right() - 2, rect.top() + 2)
            painter.drawLine(rect.right() - 2, rect.top() + 2, rect.right() - 2, rect.top() + 8)
            painter.restore()

        # 当前单元格边框（保留可见的焦点指示）
        if option.state & QStyle.StateFlag.State_HasFocus:
            painter.setPen(option.palette.highlight().color())
            painter.drawRect(rect.adjusted(0, 0, -1, -1))

    def clear_cache(self):
        self._elide_cache.clear()


class _ExcelTableView(QTableView):
    """Excel 风格交互：回车提交后跳下一行继续编辑；
    输入公式时点击/拖选其他单元格插入引用（point mode）；
    拖拽选区右下角填充柄把公式/值填充到相邻区域（fill handle）；
    列名行（视图第 0 行）每格右侧有列筛选箭头，点击发 filterArrowClicked(列号)。"""

    filterArrowClicked = pyqtSignal(int)

    # 光标紧跟这些字符时点击才插入引用，否则视为普通点击（提交编辑）
    _REF_TRIGGERS = '=(,:+-*/^&<>'
    _point_anchor = None   # 点选拖拽的起始 index（拖出区域引用用）
    _HANDLE_SIZE = 6       # 填充柄边长（像素）
    _fill_source = None    # 拖拽起始选区 (top, left, bottom, right)，视图行号
    _fill_target = None    # 拖拽预览区域（含源区），同上格式

    _typing_pending = False   # 本次按键将以"打字模式"打开编辑器
    _tab_origin_col = None    # 连续 Tab 的起点列：回车后回到该列（Excel 语义）

    def __init__(self, parent=None):
        super().__init__(parent)
        # 悬停填充柄要变十字光标，需要无按键的 move 事件
        self.viewport().setMouseTracking(True)
        self._resizing_last_column = False

    def _last_column_resize_hit(self, pos):
        header = self.horizontalHeader()
        if not isinstance(header, FilterHeaderView) or not header.last_resize_handle_at(pos.x()):
            return False
        cell = self.visualRect(self.model().index(0, header.count() - 1))
        return cell.top() <= pos.y() <= cell.bottom()

    # ---------- 列名行的筛选箭头 ----------

    def has_filter_arrow(self, col):
        return self.columnWidth(col) >= MIN_SECTION_FOR_ARROW

    def filter_arrow_rect(self, col):
        """视口坐标下该列筛选箭头的点击区；列名行不可见时返回 None。"""
        m = self.model()
        if m is None or not self.has_filter_arrow(col):
            return None
        rect = self.visualRect(m.index(0, col))
        if not rect.isValid() or rect.isEmpty():
            return None
        return arrow_rect_in(rect)

    def _arrow_hit(self, pos):
        """pos 落在哪一列的筛选箭头上；没有返回 -1。"""
        idx = self.indexAt(pos)
        if idx.isValid() and idx.row() == 0:
            box = self.filter_arrow_rect(idx.column())
            if box is not None and box.adjusted(-2, -2, 2, 2).contains(pos):
                return idx.column()
        return -1

    # ---------- 滚动 ----------

    def wheelEvent(self, event):
        """Shift + 滚轮 = 横向滚动（部分平台 Qt 不会自动把纵向增量转成横向）。"""
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            bar = self.horizontalScrollBar()
            pixel = event.pixelDelta()
            delta = pixel.x() or pixel.y()          # 触控板/像素级滚动
            if not delta:
                angle = event.angleDelta()
                steps = (angle.x() or angle.y()) / 120.0
                lines = QApplication.wheelScrollLines() or 3
                delta = int(round(steps * lines * max(bar.singleStep(), 1)))
            if delta:
                bar.setValue(bar.value() - delta)
                event.accept()
                return
        super().wheelEvent(event)

    # ---------- Excel 式提交与移动 ----------

    def move_relative(self, dr, dc, enter=False, tab=False):
        """当前格相对移动并滚动到可见。enter=True 时若之前连续按过 Tab，
        回到起点列；tab=True 记录起点列。"""
        m = self.model()
        cur = self.currentIndex()
        if m is None or not cur.isValid():
            return
        row, col = cur.row(), cur.column()
        if enter and self._tab_origin_col is not None:
            col = self._tab_origin_col
            self._tab_origin_col = None
        elif tab:
            if self._tab_origin_col is None:
                self._tab_origin_col = col
        else:
            self._tab_origin_col = None
        row = min(max(row + dr, 0), m.rowCount() - 1)
        col = min(max(col + dc, 0), m.columnCount() - 1)
        target = m.index(row, col)
        if target.isValid():
            self.setCurrentIndex(target)
            self.scrollTo(target)

    def commit_and_move(self, editor, dr, dc, enter=False, tab=False):
        """提交编辑器内容、关闭编辑器（不自动打开下一格的编辑器），再移动。"""
        assistant = getattr(editor, 'formula_assistant', None)
        if assistant and not assistant.validate_commit():
            return
        self.commitData(editor)
        self.closeEditor(editor, QAbstractItemDelegate.EndEditHint.NoHint)
        self.move_relative(dr, dc, enter=enter, tab=tab)

    def commit_and_fill(self, editor):
        """Ctrl+Enter：提交编辑器、留在原格；选区有多格时把输入填进每一格
        （公式按相对位置平移，与 Excel 一致）。"""
        assistant = getattr(editor, 'formula_assistant', None)
        if assistant and not assistant.validate_commit():
            return
        text = editor.text()
        cur = self.currentIndex()
        self.commitData(editor)
        self.closeEditor(editor, QAbstractItemDelegate.EndEditHint.NoHint)
        m = self.model()
        sm = self.selectionModel()
        if m is None or sm is None or not cur.isValid():
            return
        is_formula = text.startswith("=") and len(text) > 1
        cur_rc = (cur.row(), cur.column())
        entries = [
            (r, c, m.shift_formula(text, r - cur.row(), c - cur.column())
             if is_formula else text)
            for r, c in _iter_range_cells(_selection_ranges(sm), min_row=1)
            if (r, c) != cur_rc]
        # 整批写入：一条撤销记录、一次 dataChanged、一次重算
        filled = len(entries) if entries and m.set_cells(entries) else 0
        sm.setCurrentIndex(cur, QItemSelectionModel.SelectionFlag.NoUpdate)
        win = self.window()
        if filled and hasattr(win, "update_statusbar"):
            win.update_statusbar(tr("已填充 {} 个单元格").format(filled))

    @staticmethod
    def _cycle_absolute(ref):
        """A1 -> $A$1 -> A$1 -> $A1 -> A1（区域按首端点的状态整体切换）。"""
        parts = ref.split(":")
        col_abs, row_abs = parts[0].startswith("$"), "$" in parts[0].lstrip("$")
        nxt = {(False, False): (True, True), (True, True): (False, True),
               (False, True): (True, False), (True, False): (False, False)}[(col_abs, row_abs)]
        out = []
        for part in parts:
            m = re.match(r'\$?([A-Za-z]+)\$?(\d+)$', part)
            out.append(("$" if nxt[0] else "") + m.group(1) + ("$" if nxt[1] else "") + m.group(2))
        return ":".join(out)

    def toggle_absolute_ref(self, editor):
        """F4：切换光标所在（或紧邻）引用的绝对/相对形式。"""
        text = editor.text()
        pos = len(text.encode('utf-16-le')[:editor.cursorPosition() * 2].decode('utf-16-le', errors='ignore'))
        for token in reference_tokens(text):
            if token.start <= pos <= token.end:
                new = self._cycle_absolute(token.text)
                start = len(text[:token.start].encode('utf-16-le')) // 2
                length = len(token.text.encode('utf-16-le')) // 2
                editor.setSelection(start, length)
                editor.insert(new)
                editor._point_span = None
                return True
        return False

    def clear_selected_cells(self):
        """清空选中单元格内容（表头行跳过——清列名属重命名）。返回清空数。"""
        sm = self.selectionModel()
        model = self.model()
        ranges = [r for r in sm.selection() if r.isValid()] if sm is not None else []
        if not ranges or model is None:
            return 0
        nrows = len(model.df)
        cells = set()
        for rg in ranges:
            for r in range(max(rg.top(), 1), min(rg.bottom(), nrows) + 1):
                for c in range(rg.left(), rg.right() + 1):
                    cells.add((r - 1, c))
        return model.clear_cells(cells) if cells else 0

    def _editing(self):
        return self.state() == QAbstractItemView.State.EditingState

    def select_whole_rows(self):
        """Shift+Space：选区所在的整行（多行选区取包围盒）。"""
        if self._editing():
            return
        rng = self._selection_range()
        m = self.model()
        if rng is None or m is None or m.columnCount() == 0:
            return
        sm = self.selectionModel()
        sm.select(QItemSelection(m.index(rng[0], 0), m.index(rng[2], m.columnCount() - 1)),
                  QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def select_whole_columns(self):
        """Ctrl+Space：选区所在的整列（含表头行）。"""
        if self._editing():
            return
        rng = self._selection_range()
        m = self.model()
        if rng is None or m is None or m.rowCount() == 0:
            return
        sm = self.selectionModel()
        sm.select(QItemSelection(m.index(0, rng[1]), m.index(m.rowCount() - 1, rng[3])),
                  QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def whole_columns_selected(self):
        """选区是否覆盖整列（而非整表）：决定 Ctrl+Shift+= / - 作用于列还是行。"""
        rng = self._selection_range()
        m = self.model()
        if rng is None or m is None:
            return False
        return (rng[0] == 0 and rng[2] == m.rowCount() - 1
                and rng[3] - rng[1] + 1 < m.columnCount())

    def fill_selection(self, down=True):
        """Ctrl+D / Ctrl+R：用选区首行/首列填充整个选区；单行/单列选区则从
        上方/左侧相邻格填入（Excel 语义）。"""
        rng = self._selection_range()
        if rng is None or self.model() is None or self._editing():
            return
        t, l, b, r = rng
        if down:
            if b == t:
                if t <= 1:
                    return      # 上方只有表头行
                t -= 1
            src, tgt = (t, l, t, r), (t, l, b, r)
        else:
            if r == l:
                if l == 0:
                    return
                l -= 1
            src, tgt = (t, l, b, l), (t, l, b, r)
        self._fill_source, self._fill_target = src, tgt
        try:
            self._perform_fill()
        finally:
            self._fill_source = self._fill_target = None
            self.viewport().update()

    def _formula_editor(self):
        """正在编辑且内容以 = 开头的单元格编辑器；否则 None。"""
        editor = getattr(self.itemDelegate(), 'active_editor', None)
        workbench = getattr(self.window(), 'formula_workbench', None)
        if editor is None and workbench and (workbench.dirty or workbench.edit.hasFocus()):
            editor = workbench.edit
        if (isinstance(editor, QLineEdit) and editor.isVisible()
                and editor.text().startswith('=')):
            return editor
        return None

    def _point_insert_start(self, editor):
        """公式点选状态下引用应插入/替换的起始位置；不可插入返回 None。

        连续点击不同单元格时替换上一次点选插入的引用（记录在
        editor._point_span），与 Excel 行为一致。
        """
        text = editor.text()
        pos = editor.cursorPosition()
        span = getattr(editor, '_point_span', None)
        if span and span[1] == pos and text[span[0]:pos] == span[2]:
            return span[0]
        i = pos
        while i and text[i - 1] == ' ':
            i -= 1
        if i and text[i - 1] in self._REF_TRIGGERS:
            return pos
        return None

    @staticmethod
    def _cell_ref(index):
        # 视图行 0 是表头行（引用为第 1 行），数据行依次 +1，与公式引擎一致
        return FormulaEngine.col_index_to_letter(index.column()) + str(index.row() + 1)

    def _apply_point_ref(self, editor, start, ref):
        text = editor.text()
        pos = editor.cursorPosition()
        editor.setText(text[:start] + ref + text[pos:])
        end = start + len(ref)
        editor.setCursorPosition(end)
        editor._point_span = (start, end, ref)

    def _insert_point_ref(self, editor, index):
        start = self._point_insert_start(editor)
        if start is None:
            return False
        self._apply_point_ref(editor, start, self._cell_ref(index))
        return True

    def _drag_point_range(self, editor, index):
        """拖选时把已插入的单格引用扩成区域引用（如 A2:B5）。"""
        span = getattr(editor, '_point_span', None)
        if not span:
            return
        text = editor.text()
        if editor.cursorPosition() != span[1] or text[span[0]:span[1]] != span[2]:
            return
        a = self._point_anchor
        r1, r2 = sorted((a.row(), index.row()))
        c1, c2 = sorted((a.column(), index.column()))
        ref = FormulaEngine.col_index_to_letter(c1) + str(r1 + 1)
        if (r1, c1) != (r2, c2):
            ref += ':' + FormulaEngine.col_index_to_letter(c2) + str(r2 + 1)
        self._apply_point_ref(editor, span[0], ref)

    # ---------- 填充柄（fill handle） ----------

    def _selection_range(self):
        """当前选区包围盒 (top, left, bottom, right)；无选区返回 None。"""
        sm = self.selectionModel()
        if sm is None:
            return None
        ranges = sm.selection()
        if ranges:
            return (min(r.top() for r in ranges),
                    min(r.left() for r in ranges),
                    max(r.bottom() for r in ranges),
                    max(r.right() for r in ranges))
        idx = self.currentIndex()
        if idx.isValid():
            return idx.row(), idx.column(), idx.row(), idx.column()
        return None

    def _fill_handle_rect(self):
        """选区右下角填充柄的视口矩形；不可用时返回 None。"""
        if self.state() == QAbstractItemView.State.EditingState:
            return None    # 编辑中不显示（避免与公式点选冲突）
        rng = self._selection_range()
        if rng is None or self.model() is None:
            return None
        cell = self.visualRect(self.model().index(rng[2], rng[3]))
        if not cell.isValid():
            return None
        s = self._HANDLE_SIZE
        return QRect(cell.right() - s // 2, cell.bottom() - s // 2, s, s)

    def _fill_step(self, pos):
        """拖拽中按光标位置更新预览区域（Excel 语义：主轴向外扩展）。"""
        idx = self.indexAt(pos)
        if not idx.isValid():
            return
        t, l, b, r = self._fill_source
        row, col = idx.row(), idx.column()
        dr = 0 if t <= row <= b else (row - b if row > b else row - t)
        dc = 0 if l <= col <= r else (col - r if col > r else col - l)
        if abs(dr) >= abs(dc):    # 纵向填充（含拖回源区 = 取消）
            top = max(1, min(t, row))   # 表头行不参与填充
            new = (top, l, max(b, row), r)
        else:
            new = (t, min(l, col), b, max(r, col))
        if new != self._fill_target:
            self._fill_target = new
            self.viewport().update()

    def _perform_fill(self):
        """把源区公式/值循环填充到目标区（公式平移相对引用，整批一次可撤销）。"""
        src, tgt = self._fill_source, self._fill_target
        if not src or not tgt or tgt == src:
            return
        m = self.model()
        t, l, b, r = src
        entries = []
        for row in range(tgt[0], tgt[2] + 1):
            for col in range(tgt[1], tgt[3] + 1):
                if (t <= row <= b and l <= col <= r) or row == 0:
                    continue    # 跳过源区与表头行
                src_row = t + (row - t) % (b - t + 1)
                src_col = l + (col - l) % (r - l + 1)
                formula = (m.formulas.get((src_row - 1, src_col))
                           if src_row >= 1 else None)
                if formula:
                    val = m.shift_formula(formula, row - src_row, col - src_col)
                else:
                    val = m.data(m.index(src_row, src_col),
                                 Qt.ItemDataRole.EditRole)
                entries.append((row, col, val))
        # 整批写入：一条撤销记录、一次 dataChanged、一次重算（源区值已读完再写，
        # 不会读到本批刚写入的结果）
        filled = len(entries) if entries and m.set_cells(entries) else 0
        sm = self.selectionModel()
        if sm is not None:
            sm.select(QItemSelection(m.index(tgt[0], tgt[1]),
                                     m.index(tgt[2], tgt[3])),
                      QItemSelectionModel.SelectionFlag.ClearAndSelect)
        win = self.window()
        if filled and hasattr(win, 'update_statusbar'):
            win.update_statusbar(tr("已填充 {} 个单元格").format(filled))

    def paintEvent(self, event):
        super().paintEvent(event)
        spans = getattr(self, '_formula_reference_spans', [])
        if spans:
            painter = QPainter(self.viewport())
            painter.setClipRect(self.viewport().rect())
            m = self.model()
            top = max(0, self.rowAt(0))
            bottom = self.rowAt(self.viewport().height() - 1)
            if bottom < 0:
                bottom = m.rowCount() - 1
            left = max(0, self.columnAt(0))
            right = self.columnAt(self.viewport().width() - 1)
            if right < 0:
                right = m.columnCount() - 1
            for ref, color in spans:
                ends = ref.split(':')
                try:
                    def rc(value):
                        match = re.fullmatch(r'\$?([A-Za-z]+)\$?(\d+)', value)
                        return int(match.group(2)) - 1, FormulaEngine.col_letter_to_index(match.group(1))
                    r0, c0 = rc(ends[0]); r1, c1 = rc(ends[-1])
                    r0, r1 = sorted((r0, r1)); c0, c1 = sorted((c0, c1))
                    r0, r1 = max(r0, top), min(r1, bottom, m.rowCount() - 1)
                    c0, c1 = max(c0, left), min(c1, right, m.columnCount() - 1)
                    if r0 > r1 or c0 > c1:
                        continue
                    rect = self.visualRect(m.index(r0, c0)).united(self.visualRect(m.index(r1, c1)))
                    fill = QColor(color); fill.setAlpha(22)
                    painter.fillRect(rect, fill)
                    painter.setPen(QPen(QColor(color), 2))
                    painter.drawRect(rect.adjusted(1, 1, -1, -1))
                except (ValueError, AttributeError):
                    continue
            painter.end()
        header = self.horizontalHeader()
        gap = getattr(header, "drop_gap", None)
        if gap is not None:
            # 拖动列头移动列：目标位置画一条贯穿表格的竖线
            painter = QPainter(self.viewport())
            painter.fillRect(QRect(header.gap_x(gap) - 1, 0, 3,
                                   self.viewport().height()),
                             self.palette().highlight().color())
            painter.end()
        handle = self._fill_handle_rect()
        if handle is None:
            return
        painter = QPainter(self.viewport())
        color = self.palette().highlight().color()
        if self._fill_target is not None:
            m = self.model()
            area = self.visualRect(
                m.index(self._fill_target[0], self._fill_target[1])).united(
                self.visualRect(
                    m.index(self._fill_target[2], self._fill_target[3])))
            painter.setPen(QPen(color, 2, Qt.PenStyle.DashLine))
            painter.drawRect(area.adjusted(1, 1, -2, -2))
        painter.fillRect(handle, color)

    # ---------- 鼠标事件分发（公式点选 / 填充柄 / 默认） ----------

    def keyPressEvent(self, event):
        workbench = getattr(self.window(), 'formula_workbench', None)
        if workbench and workbench.picking is not None and event.key() == Qt.Key.Key_Escape:
            workbench.finish_pick()
            event.accept()
            return
        key = event.key()
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        arrows = (Qt.Key.Key_Down, Qt.Key.Key_Up,
                  Qt.Key.Key_Left, Qt.Key.Key_Right)
        editing = self.state() == QAbstractItemView.State.EditingState
        if not editing:
            # 非编辑状态：回车下移（Shift 上移）、Tab 右移（Shift+Tab 左移），
            # 不打开编辑器——Qt 在 macOS 上默认回车会开编辑器，与 Excel 不符
            shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            plain = not (mods & ~Qt.KeyboardModifier.ShiftModifier)
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and plain:
                self.move_relative(-1 if shift else 1, 0, enter=True)
                event.accept()
                return
            if key == Qt.Key.Key_Tab and plain:
                self.move_relative(0, 1, tab=True)
                event.accept()
                return
            if key == Qt.Key.Key_Backtab:
                self.move_relative(0, -1, tab=True)
                event.accept()
                return
            if key in arrows or key in (Qt.Key.Key_Home, Qt.Key.Key_End,
                                        Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
                self._tab_origin_col = None
            if key == Qt.Key.Key_F2 and plain and self.currentIndex().isValid():
                # macOS 上 Qt 不把 F2 绑定为编辑键；Excel 语义：F2 进入光标编辑模式
                self.edit(self.currentIndex())
                event.accept()
                return
        # Cmd/Ctrl+方向键：跳到表格边缘；Ctrl+Home/End：跳到首格/末格；
        # 加 Shift 扩展选区（Excel 语义；macOS 上 Cmd 映射为 Qt 的 ControlModifier）
        if (key in arrows + (Qt.Key.Key_Home, Qt.Key.Key_End)
                and mods & Qt.KeyboardModifier.ControlModifier
                and not mods & ~(Qt.KeyboardModifier.ControlModifier
                                 | Qt.KeyboardModifier.ShiftModifier)
                and self.state() != QAbstractItemView.State.EditingState):
            m = self.model()
            cur = self.currentIndex()
            if m is not None and cur.isValid():
                row, col = cur.row(), cur.column()
                if key == Qt.Key.Key_Down:
                    row = m.rowCount() - 1
                elif key == Qt.Key.Key_Up:
                    row = min(1, m.rowCount() - 1)   # 首数据行（0 是表头）
                elif key == Qt.Key.Key_Left:
                    col = 0
                elif key == Qt.Key.Key_Right:
                    col = m.columnCount() - 1
                elif key == Qt.Key.Key_Home:
                    row, col = min(1, m.rowCount() - 1), 0
                else:   # End
                    row, col = m.rowCount() - 1, m.columnCount() - 1
                target = m.index(row, col)
                sm = self.selectionModel()
                if mods & Qt.KeyboardModifier.ShiftModifier and sm is not None:
                    tl = m.index(min(cur.row(), row), min(cur.column(), col))
                    br = m.index(max(cur.row(), row), max(cur.column(), col))
                    sm.select(
                        QItemSelection(tl, br),
                        QItemSelectionModel.SelectionFlag.ClearAndSelect)
                    sm.setCurrentIndex(
                        target, QItemSelectionModel.SelectionFlag.NoUpdate)
                else:
                    self.setCurrentIndex(target)
                self.scrollTo(target)
                event.accept()
                return
        # Delete/Backspace 清空选中单元格内容（Excel 语义，逐格可撤销）；
        # 表头行跳过——清列名属重命名，不随手清
        if (event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace)
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and self.state() != QAbstractItemView.State.EditingState):
            sm = self.selectionModel()
            if sm is not None and sm.hasSelection():
                cleared = self.clear_selected_cells()
                win = self.window()
                if cleared and hasattr(win, 'update_statusbar'):
                    win.update_statusbar(
                        tr("已清除 {} 个单元格").format(cleared))
                event.accept()
                return
        # 直接打字（无 Ctrl/Alt/Meta 的可打印字符）：以打字模式打开编辑器
        self._typing_pending = (
            not editing and bool(event.text()) and event.text().isprintable()
            and not (mods & (Qt.KeyboardModifier.ControlModifier
                             | Qt.KeyboardModifier.AltModifier
                             | Qt.KeyboardModifier.MetaModifier)))
        try:
            super().keyPressEvent(event)
        finally:
            self._typing_pending = False

    def mousePressEvent(self, event):
        workbench = getattr(self.window(), 'formula_workbench', None)
        if workbench and workbench.picking is not None and event.button() == Qt.MouseButton.LeftButton:
            workbench.pick(self.indexAt(event.position().toPoint()))
            event.accept()
            return
        self._tab_origin_col = None
        editor = self._formula_editor()
        if editor is None and event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            if (event.modifiers() == Qt.KeyboardModifier.NoModifier
                    and self._last_column_resize_hit(pos)
                    and self.horizontalHeader().begin_last_resize(pos.x())):
                self._resizing_last_column = True
                self.viewport().setCursor(Qt.CursorShape.SplitHCursor)
                event.accept()
                return
            col = self._arrow_hit(event.position().toPoint())
            if col >= 0:
                self.filterArrowClicked.emit(col)
                event.accept()      # 不选中/不编辑该格
                return
        if editor is not None and event.button() == Qt.MouseButton.LeftButton:
            idx = self.indexAt(event.position().toPoint())
            if idx.isValid() and self._insert_point_ref(editor, idx):
                self._point_anchor = idx
                editor.setFocus()
                event.accept()
                return
        if event.button() == Qt.MouseButton.LeftButton and editor is None:
            handle = self._fill_handle_rect()
            if (handle is not None and handle.adjusted(-2, -2, 2, 2)
                    .contains(event.position().toPoint())):
                self._fill_source = self._selection_range()
                self._fill_target = None
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        workbench = getattr(self.window(), 'formula_workbench', None)
        if workbench and workbench.picking is not None and workbench.pick_anchor is not None:
            workbench.pick(self.indexAt(event.position().toPoint()))
            event.accept()
            return
        if self._resizing_last_column:
            self.horizontalHeader().update_last_resize(event.position().toPoint().x())
            event.accept()
            return
        if self._point_anchor is not None:
            editor = self._formula_editor()
            idx = self.indexAt(event.position().toPoint())
            if editor is not None and idx.isValid():
                self._drag_point_range(editor, idx)
            event.accept()
            return
        if self._fill_source is not None:
            self._fill_step(event.position().toPoint())
            event.accept()
            return
        # 悬停填充柄时提示可拖拽；悬停筛选箭头时显示手形
        handle = self._fill_handle_rect()
        if self._last_column_resize_hit(event.position().toPoint()):
            self.viewport().setCursor(Qt.CursorShape.SplitHCursor)
        elif (handle is not None and handle.adjusted(-2, -2, 2, 2)
                .contains(event.position().toPoint())):
            self.viewport().setCursor(Qt.CursorShape.CrossCursor)
        elif self._arrow_hit(event.position().toPoint()) >= 0:
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.viewport().unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        workbench = getattr(self.window(), 'formula_workbench', None)
        if workbench and workbench.picking is not None and event.button() == Qt.MouseButton.LeftButton:
            workbench.pick(self.indexAt(event.position().toPoint()), finish=True)
            event.accept()
            return
        if self._resizing_last_column and event.button() == Qt.MouseButton.LeftButton:
            header = self.horizontalHeader()
            header.update_last_resize(event.position().toPoint().x())
            header.end_last_resize()
            self._resizing_last_column = False
            self.viewport().unsetCursor()
            event.accept()
            return
        if self._point_anchor is not None:
            self._point_anchor = None
            event.accept()
            return
        if self._fill_source is not None:
            self._perform_fill()
            self._fill_source = None
            self._fill_target = None
            self.viewport().update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _fill_to_bottom(self):
        """双击填充柄：把选区向下填充到表格最后一行（Excel 语义）。"""
        src = self._selection_range()
        if src is None or self.model() is None:
            return
        last = self.model().rowCount() - 1
        if last <= src[2]:
            return    # 已在最后一行，无处可填
        self._fill_source = src
        self._fill_target = (src[0], src[1], last, src[3])
        cells = (last - src[2]) * (src[3] - src[1] + 1)
        if cells > 1000:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._perform_fill()
        finally:
            if cells > 1000:
                QApplication.restoreOverrideCursor()
            self._fill_source = None
            self._fill_target = None
            self.viewport().update()

    def mouseDoubleClickEvent(self, event):
        if self._formula_editor() is not None:
            event.accept()   # 公式点选中，双击不切换编辑目标
            return
        if self._arrow_hit(event.position().toPoint()) >= 0:
            event.accept()   # 连点箭头不进入列名编辑
            return
        handle = self._fill_handle_rect()
        if (handle is not None
                and event.button() == Qt.MouseButton.LeftButton
                and handle.adjusted(-2, -2, 2, 2)
                .contains(event.position().toPoint())):
            self._fill_to_bottom()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def closeEditor(self, editor, hint):
        # 回车/Tab 的移动由 commit_and_move 处理；Qt 自带的 EditNextItem /
        # SubmitModelCache 提示会顺手在目标格再开一个编辑器（旧行为），
        # 这会让随后的方向键落在编辑器里而不是移动单元格——统一按 NoHint 关闭
        if hint in (QAbstractItemDelegate.EndEditHint.SubmitModelCache,
                    QAbstractItemDelegate.EndEditHint.EditNextItem,
                    QAbstractItemDelegate.EndEditHint.EditPreviousItem):
            hint = QAbstractItemDelegate.EndEditHint.NoHint
        super().closeEditor(editor, hint)


class MainWindow(QMainWindow):

    def __init__(self, initial_file=None, window_manager=None, restore_session=True):
        super().__init__()
        self.window_manager = window_manager
        self.document_closed = False
        self.setWindowTitle("Smart Table Hub (PyQt)")
        self.resize(1400, 860)

        # ---------- 数据状态 ----------
        self.current_file = None
        self._excel_file = None          # pd.ExcelFile（懒加载）
        self.sheet_names = []
        self.current_sheet = None
        self._sheet_cache = OrderedDict()  # LRU: sheet名 -> DataFrame
        # 不可淘汰的 sheet：已修改或不存在于磁盘文件（淘汰后无处可读，保存会丢数据）
        self._pinned_sheets = set()
        self.active_filters = []
        self.sheet_filters = {}          # sheet名 -> {'filters':…, 'original_df':…, 'idx_map':…}
        self._sheet_formulas = {}        # sheet名 -> {(row, col): "=..."}
        self._sheet_colors = {}          # sheet名 -> {(row, col): '#rrggbb'}
        self.original_df = None          # 筛选前的完整数据
        self._filtered_idx_map = None    # 筛选行 -> original_df 索引标签
        self._suspended_formulas = None  # 筛选期间挂起的公式（original_df 坐标）
        # 筛选切换的撤销/重做记录（见 _record_filter_change）
        self._filter_undo = []
        self._filter_redo = []
        self._replaying_filters = False
        self._view_snapshot = {"filters": [], "idx_map": None}
        # 本次筛选有变化的 sheet（保存 xlsx 时只改写这些 sheet 的 AutoFilter）
        self._filters_touched = set()
        self._filter_scan_pending = set()   # 还没读过文件里筛选的 sheet
        self.image_columns = set()       # 标记为图片列的列名
        self.image_prefixes = {}         # 列名 -> 图片/视频路径前缀
        self._image_queue_win = None
        self._image_viewers = []
        self._lossy_confirmed = set()   # 已确认过"保存会丢失X"的文件
        self._auto_save_declined = set()  # 用户拒绝有损自动保存的文件（不再反复弹窗）
        self._coord_marker_cache = {}   # 文件路径 -> 是否带本应用坐标标记（避免反复解压扫描）
        self._active_image_col = None   # 图片面板当前生效的图片列名
        self._image_synced_df = None    # 图片面板最近同步到的 df 对象
        self._analysis_win = None
        self.recent_files, self.auto_save = file_io.load_recent_files()
        # 用户偏好（复制列名开关等）在构建工具栏时就要读取，必须先于 UI 创建
        self._settings = _make_settings()

        # ---------- 模型与视图 ----------
        self.model = PandasTableModel()
        self.model.dataChanged.connect(self._on_cell_edited)
        # 撤销筛选后又做了新编辑：筛选的重做记录作废（与普通撤销栈语义一致）
        self.model.historyPushed.connect(self._filter_redo.clear)

        self.table = _ExcelTableView()
        self.table.setModel(self.model)
        self.table.setAlternatingRowColors(True)
        # 大数据量下的滚动性能：
        # 单元格不换行（省去每格文本布局计算），按像素平滑滚动
        # （默认按整格滚动，一格动辄上百像素，每步都要大面积重绘）
        self.table.setWordWrap(False)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._cell_delegate = _FastCellDelegate(self.model, self.table)
        self.table.setItemDelegate(self._cell_delegate)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        # Excel 语义：选中后直接打字即覆盖式编辑（AnyKeyPressed），
        # 双击 / F2 进入光标编辑；不用 SelectedClicked（慢速二次单击会误开编辑器）
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed)
        self.filter_header = FilterHeaderView(self.table)
        self.table.setHorizontalHeader(self.filter_header)
        self.table.filterArrowClicked.connect(self.open_column_filter)
        self.filter_header.columnsMoveRequested.connect(self.move_columns)
        self.table.horizontalHeader().setDefaultSectionSize(140)
        # 列头单击仅选中整列，不触发排序——大表排序开销大且易误触，
        # 排序走工具栏/菜单/右键三个显式入口
        self.table.horizontalHeader().setSectionsClickable(True)
        self.table.horizontalHeader().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.horizontalHeader().customContextMenuRequested.connect(self._show_col_menu)
        self.table.horizontalHeader().sectionDoubleClicked.connect(self._rename_column_at)
        self.table.verticalHeader().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.verticalHeader().customContextMenuRequested.connect(self._show_row_menu)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_cell_menu)

        # ---------- 缩放 ----------
        self._base_font_size = 13
        self._base_row_height = 28
        self._zoom = 1.0

        # ---------- UI ----------
        self._build_toolbar()
        self._build_python_toolbar()
        self._build_filter_bar()
        self._build_central()
        self._build_docks()
        self._build_menu()
        self._build_statusbar()
        self.model.dataChanged.connect(self._refresh_formula_feedback)
        self.model.modelReset.connect(self._refresh_formula_feedback)
        self._apply_zoom()
        self.table.selectionModel().currentChanged.connect(self._on_current_cell_changed)
        # 列重命名联动：同步筛选条件/original_df；失败时状态栏提示
        self.model.columnRenamed.connect(self._after_column_rename)
        self.model.renameFailed.connect(self.update_statusbar)
        # 背景色变化（含撤销/重做）同步筛选期间的颜色底账
        self.model.cellColorsChanged.connect(self._on_cell_colors_changed)

        # 数据结构变化（排序/筛选/粘贴/插删行列都会替换 df 对象）时，
        # 图片面板必须换成新 df，否则行号和图片对不上
        for sig in (self.model.modelReset, self.model.rowsInserted,
                    self.model.rowsRemoved, self.model.columnsInserted,
                    self.model.columnsRemoved):
            sig.connect(self._sync_image_panel)
        # 整表替换（换 sheet/筛选/新建）后旧的预览坐标已无意义：
        # modelReset 不会触发 currentChanged，必须单独作废未落盘的预览编辑
        self.model.modelReset.connect(self._on_model_reset_preview)

        # ---------- 自动保存 ----------
        self._auto_save_timer = QTimer(self)
        self._auto_save_timer.setSingleShot(True)
        self._auto_save_timer.setInterval(AUTO_SAVE_DELAY_MS)
        self._auto_save_timer.timeout.connect(self._do_auto_save)

        # ---------- 拖拽 ----------
        self.setAcceptDrops(True)

        self._find_dialog = None
        self._formula_clipboard = None   # 最近一次复制的公式矩阵（见 copy_selection）
        self._preview_cell = None        # 内容预览框对应的视图坐标

        # ---------- 恢复上次的窗口布局（面板位置/大小、工具栏、窗口几何） ----------
        geo = self._settings.value("window/geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        state = self._settings.value("window/state")
        if state is not None:
            self.restoreState(state)

        self.new_file(confirm=False)

        self._initial_load_timer = QTimer(self)
        self._initial_load_timer.setSingleShot(True)
        if initial_file:
            self._initial_load_timer.timeout.connect(lambda: self.load_file(initial_file))
            self._initial_load_timer.start(100)
        elif restore_session and self.recent_files and os.path.exists(self.recent_files[0]):
            # 恢复上次会话（与 Tkinter 版行为一致）
            recent_path = self.recent_files[0]
            self._initial_load_timer.timeout.connect(lambda: self.load_file(recent_path))
            self._initial_load_timer.start(100)

        # ---------- 启动后静默检查更新 ----------
        from qtui.updater import UpdateManager
        self._update_manager = UpdateManager(self)
        self._update_check_timer = QTimer(self)
        self._update_check_timer.setSingleShot(True)
        self._update_check_timer.timeout.connect(lambda: self._update_manager.check(silent=True))
        if window_manager is None or not window_manager.windows:
            self._update_check_timer.start(3000)

        from .themes import manager
        self.appearance = manager(self._settings)
        self.appearance.register(self)

    # ================= UI 构建 =================

    def _build_menu(self):
        menubar = self.menuBar()

        # 文件
        file_menu = menubar.addMenu(tr("文件"))
        self._add_action(file_menu, tr("新建"), self.new_file, "Ctrl+N")
        if self.window_manager:
            self._add_action(file_menu, tr("新建窗口"),
                             lambda: self.window_manager.create_window(), "Ctrl+Shift+N")
        self._add_action(file_menu, tr("打开..."), self.open_file_dialog, "Ctrl+O")
        self._recent_menu = file_menu.addMenu(tr("打开最近的文件"))
        self._rebuild_recent_menu()
        self._add_action(file_menu, tr("保存"), self.save_file, "Ctrl+S")
        self._add_action(file_menu, tr("保存为..."), self.save_as_copy, "Ctrl+Shift+S")
        self._add_action(file_menu, tr("关闭文件"), self.close_file, "Ctrl+W")
        file_menu.addSeparator()
        self._add_action(file_menu, tr("新建Sheet..."), self.create_new_sheet)
        self._add_action(file_menu, tr("保存为新Sheet..."), self.save_as_new_sheet)
        self._add_action(file_menu, tr("删除Sheet..."), self.delete_sheets)
        self._add_action(file_menu, tr("下一个Sheet"), lambda: self.switch_sheet_relative(1), "Ctrl+PgDown")
        self._add_action(file_menu, tr("上一个Sheet"), lambda: self.switch_sheet_relative(-1), "Ctrl+PgUp")
        file_menu.addSeparator()
        self._add_action(file_menu, tr("导入CSV..."), self.import_csv)
        self._add_action(file_menu, tr("导出CSV..."), self.export_csv)
        file_menu.addSeparator()
        self._add_action(file_menu, tr("退出"),
                         self.window_manager.close_all if self.window_manager else self.close,
                         "Ctrl+Q")

        # 编辑
        edit_menu = menubar.addMenu(tr("编辑"))
        self._add_action(edit_menu, tr("撤销"), self.undo, "Ctrl+Z")
        self._add_action(edit_menu, tr("重做"), self.redo, ["Ctrl+Shift+Z", "Ctrl+Y"])
        edit_menu.addSeparator()
        self._add_action(edit_menu, tr("剪切"), self.cut_selection, "Ctrl+X")
        self._add_action(edit_menu, tr("复制"), self.copy_selection, "Ctrl+C")
        self._add_action(edit_menu, tr("粘贴"), self.paste_selection, "Ctrl+V")
        self._add_action(edit_menu, tr("清除内容"), self.clear_selected_cells)
        self._add_action(edit_menu, tr("删除选中行"), self.delete_selected_rows)
        edit_menu.addSeparator()
        self._add_action(edit_menu, tr("向下填充"), lambda: self.table.fill_selection(True), "Ctrl+D")
        self._add_action(edit_menu, tr("向右填充"), lambda: self.table.fill_selection(False), "Ctrl+R")
        self._add_action(edit_menu, tr("自动求和"), self.auto_sum, "Alt+=")
        self._add_action(edit_menu, local("插入函数…", "Insert Function…"), self.open_formula_library)
        self._add_action(edit_menu, tr("插入日期"), lambda: self.insert_datetime(False), "Ctrl+;")
        self._add_action(edit_menu, tr("插入时间"), lambda: self.insert_datetime(True),
                         ["Ctrl+Shift+;", "Ctrl+:"])
        edit_menu.addSeparator()
        self._add_action(edit_menu, tr("全选"), self.select_all, "Ctrl+A")
        self._add_action(edit_menu, tr("选择整行"), self.table.select_whole_rows, "Shift+Space")
        # macOS 上 Cmd+Space 被 Spotlight 占用，Meta+Space（即 ^Space）与 Excel for Mac 一致
        self._add_action(edit_menu, tr("选择整列"), self.table.select_whole_columns,
                         ["Ctrl+Space", "Meta+Space"])
        self._add_action(edit_menu, tr("定位..."), self.goto_cell_dialog, ["Ctrl+G", "F5"])
        edit_menu.addSeparator()
        self._add_action(edit_menu, tr("查找替换..."), self.open_find_dialog, "Ctrl+F")
        self._add_action(edit_menu, tr("替换..."), lambda: self.open_find_dialog(replace=True), "Ctrl+H")

        # 视图
        view_menu = menubar.addMenu(tr("视图"))
        from .themes import add_appearance_menu
        add_appearance_menu(self, view_menu)
        view_menu.addSeparator()
        if self.window_manager:
            view_menu.addAction(self.navigator_action)
            self._add_action(view_menu, tr("关闭窗口"), self.close, "Ctrl+Shift+W")
            view_menu.addSeparator()
        self._add_action(view_menu, tr("放大"), self.zoom_in, "Ctrl+=")
        self._add_action(view_menu, tr("缩小"), self.zoom_out, "Ctrl+-")
        self._add_action(view_menu, tr("重置缩放"), self.zoom_reset, "Ctrl+0")
        view_menu.addSeparator()
        view_menu.addAction(self.cell_preview_dock.toggleViewAction())
        view_menu.addAction(self.image_dock.toggleViewAction())
        toggle_py = self.python_toolbar.toggleViewAction()
        toggle_py.setText(tr("Python数据分析工具栏"))
        view_menu.addAction(toggle_py)
        view_menu.addSeparator()
        self._add_action(view_menu, tr("自适应列宽"), self.refit_columns)
        view_menu.addSeparator()
        # 语言子菜单（两种语言都写明，方便任一语言环境的用户找到）
        lang_menu = view_menu.addMenu("语言 / Language")
        from qtui import i18n
        current = i18n.current_language()
        self._lang_actions = {}   # 语言代码 -> 菜单项（刷新勾选状态用，不按文字查找）
        for code, label in ((i18n.LANG_ZH, "中文"), (i18n.LANG_EN, "English")):
            action = QAction(label, self)
            action.setCheckable(True)
            action.setChecked(code == current)
            action.triggered.connect(
                lambda checked=False, c=code: self._switch_language(c))
            lang_menu.addAction(action)
            self._lang_actions[code] = action

        # 分析
        analysis_menu = menubar.addMenu(tr("分析"))
        self._add_action(analysis_menu, tr("Python数据分析..."), self.open_python_analysis)

        # 数据
        data_menu = menubar.addMenu(tr("数据"))
        self._add_action(data_menu, tr("排序..."), self.sort_dialog)
        self._add_action(data_menu, tr("筛选..."), self.open_filter_dialog)
        self._add_action(data_menu, tr("清除所有筛选"), self.clear_all_filters, "Ctrl+Shift+L")
        data_menu.addSeparator()
        self._add_action(data_menu, tr("插入行"), self.insert_row)
        self._add_action(data_menu, tr("插入列"), self.insert_column)
        self._add_action(data_menu, tr("删除行"), self.delete_selected_rows)
        self._add_action(data_menu, tr("删除列"), self.delete_selected_columns)
        data_menu.addSeparator()
        # Excel：Ctrl+Shift+= 插入、Ctrl+Shift+- 删除，按选区是整列还是整行决定对象
        self._add_action(data_menu, tr("按选区插入行/列"), self.insert_by_selection,
                         ["Ctrl+Shift+=", "Ctrl++"])
        self._add_action(data_menu, tr("按选区删除行/列"), self.delete_by_selection,
                         ["Ctrl+Shift+-", "Ctrl+_"])

        # 统计
        stats_menu = menubar.addMenu(tr("统计"))
        self._add_action(stats_menu, tr("描述性统计"), self.show_statistics)
        stats_menu.addSeparator()
        for label, func in (("求和", "sum"), ("平均值", "mean"), ("最大值", "max"),
                            ("最小值", "min"), ("计数", "count")):
            self._add_action(stats_menu, tr(label),
                             lambda checked=False, f=func: self.apply_function(f))

        # 帮助
        help_menu = menubar.addMenu(tr("帮助"))
        self._add_action(help_menu, tr("新手教程"), self.start_onboarding_tour)
        self._add_action(help_menu, tr("检查更新..."),
                         lambda: self._update_manager.check(silent=False))
        self._add_action(help_menu, tr("关于"), self._show_about)

    # ---------- 新手教程 ----------

    def start_onboarding_tour(self):
        """开始（或重新开始）互动式新手教程。"""
        from qtui.onboarding_tour import OnboardingTour
        tour = getattr(self, "_onboarding_tour", None)
        if tour is not None and tour.is_active():
            tour.skip()
        self._onboarding_tour = OnboardingTour(self, self._settings)
        self._onboarding_tour.start()
        return self._onboarding_tour

    def schedule_onboarding_tour(self, delay_ms=800):
        """首次启动：等窗口排好版（以及上次会话的文件载入）后再开始教程。"""
        def show_when_ready():
            from qtui.onboarding_tour import should_show_onboarding
            if not self.isVisible() or not should_show_onboarding(self._settings):
                return
            tour = getattr(self, "_onboarding_tour", None)
            if tour is not None and tour.is_active():
                return
            if QApplication.activeModalWidget() is not None:
                QTimer.singleShot(200, show_when_ready)
                return
            self.start_onboarding_tour()
        QTimer.singleShot(delay_ms, show_when_ready)

    def _end_onboarding_for_document_change(self):
        tour = getattr(self, "_onboarding_tour", None)
        if tour is not None and tour.is_active():
            tour.document_replaced()

    def _switch_language(self, lang):
        from qtui import i18n
        if lang == i18n.current_language():
            self._build_menu_refresh_language_checks(lang)
            return
        i18n.set_language(lang)
        box = QMessageBox(self)
        box.setWindowTitle(tr("切换语言"))
        box.setText(tr("语言设置已保存，重启应用后生效。\n是否立即重启？"))
        restart = box.addButton(tr("立即重启"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(tr("稍后手动重启"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is restart:
            self._restart_app()
        else:
            self._build_menu_refresh_language_checks(lang)

    def _build_menu_refresh_language_checks(self, lang):
        """让语言子菜单的勾选状态反映已保存的选择。"""
        for code, action in getattr(self, "_lang_actions", {}).items():
            action.setChecked(code == lang)

    @staticmethod
    def _restart_command():
        """重启用的命令行：打包版直接重跑可执行文件，源码版重跑当前入口脚本。"""
        import sys as _sys
        if getattr(_sys, "frozen", False):
            return [_sys.executable]
        script = os.path.abspath(_sys.argv[0]) if _sys.argv and _sys.argv[0] else ""
        if not os.path.isfile(script):
            # 交互式/-c 启动时 argv[0] 不是文件，退回项目入口脚本
            script = os.path.join(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))), "smart_table_quick_analysing_hub.py")
        return [_sys.executable, script]

    def _restart_app(self):
        import subprocess
        closed = self.window_manager.close_all() if self.window_manager else self.close()
        if not closed:   # 用户在"未保存"提示里取消
            return
        subprocess.Popen(self._restart_command(), start_new_session=True)
        QTimer.singleShot(0, QApplication.quit)

    def _show_about(self):
        from version import __version__, APP_NAME, GITHUB_REPO
        QMessageBox.about(
            self, tr("关于 {}").format(APP_NAME),
            f"<b>{APP_NAME}</b> v{__version__}<br><br>"
            + tr("智能表格快速分析工具") + "<br>"
            f"<a href='https://github.com/{GITHUB_REPO}'>"
            f"github.com/{GITHUB_REPO}</a>")

    def _add_action(self, menu, text, slot, shortcut=None):
        action = QAction(text, self)
        if shortcut:
            keys = [shortcut] if isinstance(shortcut, str) else list(shortcut)
            action.setShortcuts([QKeySequence(k) for k in keys])
        # triggered(bool) 会把 checked 透传给带可选参数的槽
        # （insert_row(position=False) 崩溃、new_file(confirm=False) 跳过保存确认），
        # 统一丢弃信号参数
        action.triggered.connect(lambda *_a, _s=slot: _s())
        menu.addAction(action)
        return action

    def _build_toolbar(self):
        tb = QToolBar(tr("主工具栏"))
        tb.setObjectName("main_toolbar")
        tb.setMovable(False)
        self.addToolBar(tb)
        if self.window_manager:
            self.navigator_action = QAction(tr("窗口导航"), self)
            self.navigator_action.setCheckable(True)
            self.navigator_action.setShortcut(QKeySequence("Ctrl+Shift+L"))
            self.navigator_action.setToolTip(tr("显示或隐藏窗口导航（Ctrl+Shift+L；macOS 为 Cmd+Shift+L）"))
            self.navigator_action.triggered.connect(
                lambda visible: self.window_manager.set_navigator_visible(self, visible))
            # Put recovery before document actions, so it remains accessible
            # even when a narrow toolbar overflows.
            tb.addAction(self.navigator_action)
            tb.addSeparator()
        self._add_toolbar_buttons(tb, (
            ("新建", self.new_file), ("打开", self.open_file_dialog),
            ("保存", self.save_file), ("保存为", self.save_as_copy),
            ("关闭文件", self.close_file)))
        tb.addSeparator()
        self.formula_library_button = QPushButton('fx')
        self.formula_library_button.setToolTip(local('插入函数：搜索用途、查看参数与示例', 'Insert Function: search purposes, arguments and examples'))
        self.formula_library_button.setAccessibleName(local('插入函数', 'Insert Function'))
        self.formula_library_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.formula_library_button.clicked.connect(self.open_formula_library)
        tb.addWidget(self.formula_library_button)
        self._add_toolbar_buttons(tb, (
            ("撤销", self.undo), ("重做", self.redo), ("查找", self.open_find_dialog)))
        tb.addSeparator()
        self._add_toolbar_buttons(tb, (
            ("插入行", self.insert_row), ("删除行", self.delete_selected_rows),
            ("排序", self.sort_dialog), ("筛选", self.open_filter_dialog),
            ("统计", self.show_statistics)))
        tb.addSeparator()

        self.copy_headers_cb = QCheckBox(tr("复制列名"))
        self.copy_headers_cb.setToolTip(tr(
            "复制时在第一行附带列名，方便粘贴到 Excel 等外部软件。\n"
            "在本应用内粘贴时会自动去掉这一行，不会把列名粘进单元格。"))
        self.copy_headers_cb.setChecked(
            bool(self._settings.value("copy/headers", False, type=bool)))
        self.copy_headers_cb.toggled.connect(
            lambda on: self._settings.setValue("copy/headers", bool(on)))
        tb.addWidget(self.copy_headers_cb)
        self.auto_save_cb = QCheckBox(tr("自动保存"))
        self.auto_save_cb.setChecked(self.auto_save)
        self.auto_save_cb.toggled.connect(self._on_auto_save_toggled)
        tb.addWidget(self.auto_save_cb)

    def _add_toolbar_buttons(self, tb, pairs):
        """按 (中文文案, 槽) 批量加按钮；丢弃 clicked(bool) 参数（见 _add_action）。

        按钮按中文文案登记到 _toolbar_buttons，新手教程据此定位高亮目标。
        """
        registry = self.__dict__.setdefault("_toolbar_buttons", {})
        for text, slot in pairs:
            btn = QPushButton(tr(text))
            btn.clicked.connect(lambda *_a, _s=slot: _s())
            tb.addWidget(btn)
            registry[text] = btn

    def _build_filter_bar(self):
        self.filter_bar = QWidget()
        self.filter_bar_layout = QHBoxLayout(self.filter_bar)
        self.filter_bar_layout.setContentsMargins(8, 2, 8, 2)
        self.filter_bar_layout.setSpacing(6)
        self.filter_bar.hide()

    def _build_central(self):
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.filter_bar)
        self.formula_workbench = FormulaWorkbench(self)
        layout.addWidget(self.formula_workbench.widget)
        self.formula_feedback = QWidget()
        feedback_layout = QHBoxLayout(self.formula_feedback)
        feedback_layout.setContentsMargins(8, 5, 8, 5)
        self.formula_error_label = QLabel()
        self.formula_error_label.setTextFormat(Qt.TextFormat.RichText)
        self.formula_error_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.formula_error_label.setOpenExternalLinks(False)
        self.formula_error_label.linkActivated.connect(self.formula_workbench.jump_error)
        self.formula_error_label.setWordWrap(True)
        feedback_layout.addWidget(self.formula_error_label, 1)
        self.formula_edit_button = QPushButton(local('编辑公式', 'Edit formula'))
        self.formula_edit_button.clicked.connect(self.edit_current_formula)
        feedback_layout.addWidget(self.formula_edit_button)
        self.formula_feedback.hide()
        layout.addWidget(self.formula_feedback)
        layout.addWidget(self.table, 1)
        layout.addWidget(self._build_sheet_bar())
        self.document_widget = central
        if self.window_manager:
            from .window_manager import Navigator
            self.document_splitter = QSplitter(Qt.Orientation.Horizontal, self)
            self.document_splitter.setChildrenCollapsible(False)
            self.document_splitter.setHandleWidth(5)
            # An embedded child from construction; old floating dock geometry
            # can never move this sidebar over the menu/toolbars/table.
            self.navigator_panel = Navigator(self.window_manager, parent=self.document_splitter)
            self.navigator_panel.setMaximumWidth(360)
            self.document_splitter.addWidget(self.navigator_panel)
            self.document_splitter.addWidget(central)
            self.document_splitter.setStretchFactor(0, 0)
            self.document_splitter.setStretchFactor(1, 1)
            width = max(200, min(360, self._settings.value("navigator/width", 240, type=int)))
            self.document_splitter.setSizes([width, max(400, self.width() - width)])
            self.document_splitter.splitterMoved.connect(self._save_navigator_width)
            self.setCentralWidget(self.document_splitter)
        else:
            self.setCentralWidget(central)

    def _save_navigator_width(self, *_):
        if self.navigator_panel.isVisible():
            self._settings.setValue("navigator/width", self.navigator_panel.width())

    def _build_sheet_bar(self):
        """表格底部的 Excel 式 Sheet 标签栏：点击切换、双击重命名、拖拽排序、右键菜单。"""
        bar = QWidget()
        bar.setObjectName("sheet_bar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(4, 0, 4, 0)
        lay.setSpacing(2)
        self.sheet_tabs = QTabBar()
        self.sheet_tabs.setShape(QTabBar.Shape.RoundedSouth)
        self.sheet_tabs.setDocumentMode(True)
        self.sheet_tabs.setExpanding(False)
        self.sheet_tabs.setMovable(True)
        self.sheet_tabs.setUsesScrollButtons(True)
        self.sheet_tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.sheet_tabs.setDrawBase(False)
        self.sheet_tabs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sheet_tabs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        # 原生样式在深色模式下当前标签几乎看不出来：当前 sheet 用表头同款橙色
        # 加粗高亮，其余标签用弱化的窗口色；颜色取自调色板，浅色/深色模式都适用
        self._sheet_tab_stylesheet = """
            QTabBar::tab {
                background: palette(window);
                color: palette(text);
                border: 1px solid palette(mid);
                border-top: none;
                padding: 3px 14px;
                margin-right: 1px;
                min-width: 48px;
            }
            QTabBar::tab:!selected { color: palette(placeholder-text); }
            QTabBar::tab:hover { background: palette(midlight); color: palette(text); }
            QTabBar::tab:selected {
                background: palette(base);
                color: rgb(230, 126, 34);
                font-weight: bold;
                border-top: 3px solid rgb(230, 126, 34);
                border-bottom-color: palette(base);
            }
        """
        self.sheet_tabs.setStyleSheet(self._sheet_tab_stylesheet)
        self.sheet_tabs.currentChanged.connect(self._on_sheet_tab_changed)
        self.sheet_tabs.tabBarDoubleClicked.connect(self._on_sheet_tab_double_clicked)
        self.sheet_tabs.tabMoved.connect(self._on_sheet_tab_moved)
        self.sheet_tabs.customContextMenuRequested.connect(self._on_sheet_tab_menu)
        lay.addWidget(self.sheet_tabs)
        add_btn = QPushButton("+")
        self.sheet_add_btn = add_btn
        add_btn.setFlat(True)
        add_btn.setFixedSize(24, 22)
        add_btn.setToolTip(tr("新建Sheet"))
        add_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        add_btn.clicked.connect(self.create_new_sheet)
        lay.addWidget(add_btn)
        lay.addStretch(1)
        return bar

    def _build_docks(self):
        # 单元格内容预览（可编辑，方便查看/修改长文本）
        self.cell_preview_dock = QDockWidget(tr("单元格内容"), self)
        self.cell_preview_dock.setObjectName("cell_preview_dock")
        self.cell_preview_text = FormulaPreviewEdit()
        # 按词边界折行，避免将 JSON 字段名、英文单词等从中间拆开。
        self.cell_preview_text.setWordWrapMode(QTextOption.WrapMode.WordWrap)
        self.cell_preview_text.workbench = self.formula_workbench
        self.cell_preview_text.formula_assistant = FormulaAssistant(self.cell_preview_text, self.table)
        self._preview_formula_pending = False
        self.cell_preview_text.setPlaceholderText(tr("选中单元格后在此查看/编辑内容"))
        self.cell_preview_dock.setWidget(self.cell_preview_text)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.cell_preview_dock)
        self._preview_loading = False
        self._preview_save_timer = QTimer(self)
        self._preview_save_timer.setSingleShot(True)
        self._preview_save_timer.setInterval(400)
        self._preview_save_timer.timeout.connect(self._save_cell_preview)
        self.cell_preview_text.textChanged.connect(self._on_preview_text_changed)

        # 图片预览
        self.image_dock = QDockWidget(tr("图片预览"), self)
        self.image_dock.setObjectName("image_dock")
        self.image_splitter = QSplitter(Qt.Orientation.Vertical)
        self.image_splitter.setChildrenCollapsible(False)
        self.image_splitter.setHandleWidth(7)
        self.image_splitter.setStyleSheet(
            "QSplitter::handle:vertical { background: palette(mid); "
            "margin: 1px 24px; border-radius: 2px; }")
        self._image_panels = {}
        self.image_panel = self._make_image_panel()
        self.image_splitter.addWidget(self.image_panel)
        self.image_dock.setWidget(self.image_splitter)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.image_dock)
        self.image_dock.hide()

    def _make_image_panel(self):
        panel = ImagePreviewPanel()
        panel.rowActivated.connect(self._on_image_row_activated)
        panel.openImageRequested.connect(
            lambda path, p=panel: self.open_image_viewer(path, colname=p._image_col))
        panel.copyImageRequested.connect(self.copy_image_to_clipboard)
        return panel

    def _build_python_toolbar(self):
        self.python_toolbar = QToolBar(tr("Python分析"))
        self.python_toolbar.setObjectName("python_toolbar")
        self.python_toolbar.setMovable(False)
        self.addToolBarBreak()
        self.addToolBar(self.python_toolbar)
        self.python_toolbar.addWidget(QLabel(" " + tr("Python分析") + ": "))
        open_btn = QPushButton(tr("打开分析窗口"))
        open_btn.clicked.connect(self.open_python_analysis)
        self.python_toolbar.addWidget(open_btn)
        self.python_toolbar.addSeparator()
        for label, code in (
            ("描述统计", "print(df.describe(include='all'))"),
            ("数据类型", "print(df.dtypes)"),
            ("缺失值统计", "print(df.isnull().sum())"),
            ("数据形状", "print(f'{df.shape[0]} 行 x {df.shape[1]} 列')"),
            ("唯一值计数", "print(df.nunique())"),
        ):
            btn = QPushButton(tr(label))
            btn.clicked.connect(lambda checked=False, c=code: self._quick_python(c))
            self.python_toolbar.addWidget(btn)
        self.python_toolbar.addSeparator()
        self.python_toolbar.addWidget(QLabel(" " + tr("快速执行") + ": "))
        self._python_quick_entry = QLineEdit()
        self._python_quick_entry.setMinimumWidth(320)
        self._python_quick_entry.setPlaceholderText(tr("df 可用，如: print(df['列名'].value_counts())"))
        self._python_quick_entry.returnPressed.connect(
            lambda: self._quick_python(self._python_quick_entry.text()))
        self.python_toolbar.addWidget(self._python_quick_entry)
        run_btn = QPushButton(tr("运行"))
        run_btn.clicked.connect(
            lambda: self._quick_python(self._python_quick_entry.text()))
        self.python_toolbar.addWidget(run_btn)
        self.python_toolbar.hide()

    def _quick_python(self, code):
        if not code.strip():
            return
        import io as _io
        import contextlib
        import traceback
        buf = _io.StringIO()
        env = {"df": self.model.df.copy(), "pd": pd, "np": np}
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                try:
                    # 表达式直接打印结果
                    result = eval(code, env)
                    if result is not None:
                        print(result)
                except SyntaxError:
                    exec(code, env)
        except Exception:
            buf.write(traceback.format_exc())
        finally:
            QApplication.restoreOverrideCursor()
        output = buf.getvalue().strip() or tr("(无输出)")
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)  # 关掉即释放
        dialog.setWindowTitle(tr("Python 快速分析"))
        dialog.resize(760, 480)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setFont(QFont("Menlo", 12))
        text.setPlainText(output)
        layout.addWidget(text)
        dialog.show()

    def open_python_analysis(self):
        try:
            from .python_analysis import PythonAnalysisWindow
        except Exception as e:
            QMessageBox.critical(self, tr("Python分析"), tr("分析窗口加载失败: {}").format(e))
            return
        if self._analysis_win is None or not self._analysis_win.isVisible():
            self._analysis_win = PythonAnalysisWindow(self, parent=self)
        self._analysis_win.show()
        self._analysis_win.raise_()

    def add_sheet_from_df(self, df, name):
        """供分析窗口回调：把 DataFrame 存为新 sheet。"""
        if not isinstance(df, pd.DataFrame):
            raise TypeError("需要 DataFrame")
        # 程序化入口：自动清洗成合法 sheet 名（非法字符→_，≤31 字符，不区分大小写去重）
        name = re.sub(r'[\\/?*\[\]:]', '_', str(name)).strip()[:31] or tr("结果")
        if not self.sheet_names:
            self.sheet_names = ["Sheet1"]
            self.current_sheet = "Sheet1"
            self._cache_sheet("Sheet1", self.model.df, pin=True)
        base = name
        i = 1
        existing = {n.lower() for n in self.sheet_names}
        while name.lower() in existing:
            suffix = f"_{i}"
            name = base[:31 - len(suffix)] + suffix
            i += 1
        self.sheet_names.append(name)
        self._cache_sheet(name, df.reset_index(drop=True), pin=True)
        self._refresh_sheet_tabs()
        self._mark_modified()
        self.update_statusbar(tr("已添加 Sheet: {}（保存文件后写入文件）").format(name))

    # ---- 供 Python 分析窗口调用的数据接口 ----

    def get_sheet_df(self, name):
        """按名取某个 sheet 的完整数据副本（当前 sheet 取筛选前的全表）。

        未缓存的 sheet 直接从文件读，不写缓存。只能在主线程调用：分析窗口的
        sheets[] 访问器会通过 BlockingQueuedConnection 把调用投递到主线程。
        """
        if name == self.current_sheet or (not self.sheet_names and name in (None, "")):
            full = self.original_df if self.original_df is not None else self.model.df
            return full.copy()
        if name in self._sheet_cache:
            return self._sheet_cache[name].copy()
        if self._excel_file is not None and name in self._excel_file.sheet_names:
            return file_io.read_sheet(self._excel_file, name)
        raise KeyError(name)

    def selection_frame(self):
        """当前选区的数据块 (DataFrame, 选中列名列表)；没有选中数据格时为 (None, [])。"""
        ranges = _selection_ranges(self.table.selectionModel())
        df = self.model.df
        cols = _cols_in_ranges(ranges, max_col=len(df.columns) - 1)
        rows = [r - HEADER_ROWS for r in
                _rows_in_ranges(ranges, min_row=HEADER_ROWS, max_row=len(df))]
        names = [str(df.columns[c]) for c in cols]
        if not rows or not cols:
            return None, names
        return df.iloc[rows, cols].copy(), names

    def replace_current_sheet_df(self, df):
        """分析结果整表回写当前 sheet（可撤销）。筛选中不允许，避免把视图当全表。"""
        if self.active_filters:
            raise RuntimeError(tr("筛选状态下不支持此操作，请先清除筛选"))
        self.model.replace_dataframe(df)
        self._after_structure_change()
        self.update_statusbar(tr("已用分析结果替换当前 Sheet（可撤销）"))

    def append_columns_to_current(self, df):
        """把结果的各列追加到当前 sheet 末尾（按行位置对齐，可撤销）。"""
        if self.active_filters:
            raise RuntimeError(tr("筛选状态下不支持此操作，请先清除筛选"))
        pairs = [(str(c), df[c].to_numpy(copy=True)) for c in df.columns]
        names = self.model.append_columns(pairs)
        self._after_structure_change()
        self.update_statusbar(tr("已追加 {} 列: {}").format(
            len(names), ", ".join(names[:5]) + ("..." if len(names) > 5 else "")))
        return names

    def _build_statusbar(self):
        self.statusBar().showMessage(tr("就绪"))

    def update_statusbar(self, message=None):
        if message is None:
            df = self.model.df
            message = tr("共 {} 行 × {} 列").format(len(df), len(df.columns))
            if self.active_filters:
                message += tr("（已筛选，{} 个条件）").format(len(self.active_filters))
        self.statusBar().showMessage(message)

    # ================= 文件操作 =================

    def new_file(self, confirm=True):
        if confirm and self.window_manager:
            return self.window_manager.create_window()
        if self._flush_preview() is False:
            return False
        if confirm and not self._check_save_before_discard():
            return
        self._end_onboarding_for_document_change()
        self.document_closed = False
        cols = [_col_letter(i) for i in range(10)]
        df = pd.DataFrame(np.full((DEFAULT_ROWS, len(cols)), np.nan), columns=cols)
        self.current_file = None
        self._release_excel_file()
        self.sheet_names = []
        self.current_sheet = None
        self._sheet_cache.clear()
        self._pinned_sheets.clear()
        self._reset_filter_state()
        self.sheet_filters.clear()
        self._sheet_formulas.clear()
        self._sheet_colors.clear()
        self.model.cell_colors.clear()
        self.image_columns = set()   # 先清图片列，modelReset 触发的面板同步才不会沿用旧列
        self.image_prefixes = {}
        self.model.set_dataframe(df)
        self._reset_history()
        self._filters_touched = set()
        self._filter_scan_pending = set()
        self.model.modified = False
        self.image_dock.hide()
        self._refresh_sheet_tabs()
        self._update_title()
        self.update_statusbar(tr("新建空白表格"))

    def _release_excel_file(self):
        """关闭并丢弃当前工作簿句柄（重开/换文件前调用，避免句柄泄漏）。"""
        excel_file, self._excel_file = self._excel_file, None
        if excel_file is not None:
            try:
                excel_file.close()  # 释放文件句柄，关闭后文件可被移动/覆盖
            except Exception:
                pass

    def close_file(self):
        """关闭文档，最后一个窗口保留供新建或打开。"""
        if self.window_manager and len(self.window_manager.windows) > 1:
            return self.close()
        if self._flush_preview() is False:
            return False
        if not self._check_save_before_discard():
            return
        if not self._close_document_analysis():
            return False
        name = os.path.basename(self.current_file) if self.current_file else None
        self._save_file_config()
        self._auto_save_timer.stop()
        self._release_excel_file()
        self._initial_load_timer.stop()
        self.new_file(confirm=False)
        if self.window_manager:
            self.document_closed = True
            self._update_title()
        if name:
            self.update_statusbar(tr("已关闭 {}").format(name))

    def open_file_dialog(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, tr("打开文件"), "",
            tr("支持的文件 (*.xlsx *.xls *.csv *.tsv *.txt);;Excel (*.xlsx *.xls);;CSV/TSV (*.csv *.tsv *.txt);;所有文件 (*)"))
        for path in paths:
            self.load_file(path)

    def _file_has_coord_marker(self, path):
        """xlsx 是否带本应用坐标标记；每个文件只解压扫描一次。"""
        cache = self._coord_marker_cache
        if path not in cache:
            cache[path] = file_io.xlsx_has_coord_marker(path)
        return cache[path]

    def load_file(self, path, _in_window=False):
        if self.window_manager and not _in_window:
            return self.window_manager.open_file(path, source=self)
        if not os.path.exists(path):
            QMessageBox.warning(self, tr("打开文件"), tr("文件不存在:\n{}").format(path))
            self.recent_files = [p for p in self.recent_files if p != path]
            self._save_recent()
            return
        if self._flush_preview() is False:
            return False
        if not self._check_save_before_discard():
            return

        ext = os.path.splitext(path)[1].lower()
        dialog = LoadingProgressDialog(self, tr("加载中"), tr("正在加载 {} ...").format(os.path.basename(path)))
        dialog.set_indeterminate()

        def work():
            if ext in (".xlsx", ".xls"):
                excel_file, sheets = file_io.load_workbook_lazy(path)
                # 恢复上次停留的 sheet
                target = _file_config_entry(path).get("last_sheet")
                active = target if target in sheets else sheets[0]
                df, formulas, colors = self._read_sheet_bundle(active, excel_file, path)
                marker = file_io.xlsx_has_coord_marker(path)
                file_filters = xlsx_filters.read_saved_filters(path, sheets=[active])
                return ("excel", excel_file, sheets, active, df, formulas, colors, marker,
                        file_filters)
            df = file_io.read_csv_any_encoding(path)
            return ("csv", None, [], None, df, {}, {}, False, None)

        def done(result):
            if result is None:
                self._show_error(tr("打开文件"), tr("加载失败:\n{}").format(path),
                                 dialog.last_error)
                return
            (kind, excel_file, sheets, active_sheet, df, formulas, colors, marker,
             file_filters) = result
            self._end_onboarding_for_document_change()
            self.document_closed = False
            self.current_file = path
            self._release_excel_file()
            self._excel_file = excel_file
            self._coord_marker_cache = {path: marker}
            self.sheet_names = sheets
            self.current_sheet = active_sheet if sheets else None
            self._sheet_cache.clear()
            self._pinned_sheets.clear()
            self.sheet_filters.clear()
            self._sheet_formulas.clear()
            self._sheet_colors.clear()
            self._reset_filter_state()
            if self.current_sheet:
                self._cache_sheet(self.current_sheet, df)
            self.model.cell_colors = dict(colors)   # 文件里的背景色
            # 图片列配置要在模型重置前就位：modelReset 触发的面板同步才能拿到正确的列
            self._load_file_config()
            # 本应用（新坐标系）保存的文件带标记，公式结果可放心写入；
            # 无标记（Excel/旧版来源）保守处理：错误不覆盖文件缓存值
            self.model.set_dataframe(df, formulas=formulas, from_file=not marker)
            self.model.modified = False
            self._refresh_image_dock()
            self._refresh_sheet_tabs()
            self._update_title()
            self.recent_files = file_io.add_recent_file(self.recent_files, path)
            self._save_recent()
            self._rebuild_recent_menu()
            self.update_statusbar(tr("已打开 {}：{} 行 × {} 列").format(os.path.basename(path), len(df), len(df.columns)))
            # 恢复筛选（不算修改文档，也不进撤销历史）
            self._filters_touched = set()
            # 其余 sheet 文件里的筛选切过去时再扫（见 _scan_file_filters）
            self._filter_scan_pending = ({n for n in sheets if n != active_sheet}
                                         if kind == "excel" else set())
            self._restore_saved_filters(file_filters)
            self._reset_history()
            self.model.modified = False
            self._update_title()
            # 整文件原样载入（无表头）的文件：提示是否提升表头，由用户决定
            self._offer_header_promotion()

        dialog.run_in_background(work, done)

    def save_file(self):
        """保存到当前文件。未命名或旧版 .xls（只能写出 xlsx）时转到另存为。
        返回是否真正保存成功——"未保存修改"提示里选"保存"后取消/失败都不能丢数据。"""
        if self._flush_preview() is False:
            return False
        if not self.current_file:
            return self._save_as(switch_to=True)
        if os.path.splitext(self.current_file)[1].lower() == ".xls":
            QMessageBox.information(
                self, tr("保存"), tr("旧版 .xls 格式不支持直接保存，将另存为 .xlsx"))
            return self._save_as(switch_to=True)
        return self._do_save(self.current_file)

    def save_as_copy(self):
        if self._flush_preview() is False:
            return False
        return self._save_as(switch_to=False)

    def _ask_save_path(self, switch_to):
        """另存对话框；返回带合法后缀的路径，取消返回 None。"""
        default = ""
        if self.current_file:
            base, ext = os.path.splitext(self.current_file)
            ext = ext.lower() if ext.lower() in (".xlsx",) + TEXT_EXTS else ".xlsx"
            default = base + ext if switch_to else tr("{}_副本{}").format(base, ext)
        path, _ = QFileDialog.getSaveFileName(
            self, tr("保存为"), default,
            "Excel (*.xlsx);;CSV (*.csv);;TSV (*.tsv);;" + tr("文本 (*.txt)"))
        if not path:
            return None
        if os.path.splitext(path)[1].lower() not in (".xlsx",) + TEXT_EXTS:
            path += ".xlsx"
        return path

    def _save_as(self, switch_to):
        path = self._ask_save_path(switch_to)
        if not path:
            return False
        if _is_text_format(path) and len(self.sheet_names) > 1:
            # 多 sheet 工作簿写成 CSV/TSV 只能装下当前 sheet：按"导出"处理——
            # 当前文件、修改标记、其他 sheet 全部保持原样，绝不把工作簿
            # 静默换成一个只剩一张表的文本文件
            ret = QMessageBox.question(
                self, tr("保存为"),
                tr("CSV/TSV 只能装下当前 Sheet，其他 {} 个 Sheet 不会写入。\n"
                   "将只导出当前 Sheet，工作簿本身仍保持打开且未保存。是否继续？").format(
                    len(self.sheet_names) - 1))
            if ret != QMessageBox.StandardButton.Yes:
                return False
            switch_to = False
        return self._do_save(path, switch_to=switch_to)

    def _show_error(self, title, text, details=None):
        box = QMessageBox(QMessageBox.Icon.Critical, title, text, parent=self)
        if details:
            box.setDetailedText(details)
        box.exec()

    def _collect_all_sheets(self):
        """收集所有 sheet 的数据引用（当前 sheet 用筛选前数据）。

        只取内存中已有的数据，不读盘；未缓存的 sheet 返回在 missing 列表里，
        由调用方在后台线程读取（大文件读盘放 UI 线程会冻结界面）。
        返回 (sheets, order, missing)。
        """
        current_full = self.original_df if self.original_df is not None else self.model.df
        if not self.sheet_names:
            return {"Sheet1": current_full}, ["Sheet1"], []
        sheets, missing = {}, []
        for name in self.sheet_names:
            if name == self.current_sheet:
                sheets[name] = current_full
            elif name in self._sheet_cache:
                sheets[name] = self._sheet_cache[name]
            elif name in self.sheet_filters and self.sheet_filters[name].get("original_df") is not None:
                sheets[name] = self.sheet_filters[name]["original_df"]
            elif self._excel_file is not None:
                missing.append(name)
        return sheets, list(self.sheet_names), missing

    def _dirty_sheets(self):
        """本次保存必须写回的 sheet：改过的 + 新建的。其余在原工作簿里原样保留。"""
        dirty = set(self._pinned_sheets)
        if self.model.modified:
            dirty.add(self.current_sheet or (self.sheet_names[0] if self.sheet_names else None))
        return {n for n in dirty if n}

    def _patch_source(self, path):
        """能就地打补丁时返回作模板的原 xlsx 路径，否则 None（走整表重建）。"""
        src = self.current_file
        if not src or not os.path.exists(src) or self._excel_file is None:
            return None
        if not str(src).lower().endswith((".xlsx", ".xlsm")):
            return None
        if not str(path).lower().endswith((".xlsx", ".xlsm")):
            return None
        return src

    def _confirm_lossy_save(self, src):
        """原文件里有就地保存也保不住的东西时先让用户确认（每个文件问一次）。"""
        if src in self._lossy_confirmed:
            return True
        try:
            parts = file_io.xlsx_lossy_parts(src)
        except Exception:
            parts = []
        self._lossy_confirmed.add(src)
        if not parts:
            return True
        ret = QMessageBox.warning(
            self, tr("保存"),
            tr("这个文件里的以下内容，本程序保存后会丢失：\n\n{}\n\n"
               "其余内容（透视表、公式、条件格式、数据验证、列宽、图表、图片）"
               "会原样保留。\n\n继续保存？取消的话可以用「另存为」写到新文件。").format(
                   "、".join(parts)),
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if ret != QMessageBox.StandardButton.Save:
            self._lossy_confirmed.discard(src)
            return False
        return True

    def _do_save(self, path, switch_to=True):
        """同步等待后台保存完成（进度框模态），返回是否成功。"""
        if self.window_manager:
            owner = self.window_manager.find_window(path)
            if owner is not None and owner is not self:
                QMessageBox.warning(self, tr("保存"),
                                    tr("此文件已在另一个窗口打开，请在对应窗口中保存：\n{}").format(path))
                return False
        text_format = _is_text_format(path)
        # 多 sheet 工作簿写成文本只是导出当前 sheet，文档本身不算已保存
        export_only = text_format and len(self.sheet_names) > 1
        saved = [False]
        kept_header = [0]      # 就地保存时原样保留下来的表头公式数
        dialog = LoadingProgressDialog(self, tr("保存中"), tr("正在保存 {} ...").format(os.path.basename(path)))
        dialog.set_indeterminate()

        if text_format:
            df = self.original_df if self.original_df is not None else self.model.df
            work = lambda: file_io.save_csv(path, df)
            colors_dropped = bool(self._current_colors())
        else:
            colors_dropped = False
            sheets, order, missing = self._collect_all_sheets()
            excel_file = self._excel_file
            formulas_map = dict(self._sheet_formulas)
            colors_map = dict(self._sheet_colors)
            # 当前 sheet 用权威副本：筛选中为原始坐标的公式/颜色底账，
            # 与保存的 original_df 数据一致
            current_formulas = self._live_formulas()
            current_colors = self._current_colors()
            if self.current_sheet:
                formulas_map[self.current_sheet] = dict(current_formulas)
                colors_map[self.current_sheet] = dict(current_colors)
            elif not self.sheet_names:
                if current_formulas:
                    formulas_map["Sheet1"] = dict(current_formulas)
                if current_colors:
                    colors_map["Sheet1"] = dict(current_colors)

            # 从未切换到过的 sheet（含删除 sheet 时预载进缓存的）没有公式/颜色底账，
            # 必须从原文件补读，否则它们的公式会被写成静态值、背景色丢失
            source_file = self.current_file
            on_disk = set(excel_file.sheet_names) if excel_file is not None else set()
            need_meta = [n for n in order
                         if n != self.current_sheet and n in on_disk and source_file
                         and (n not in formulas_map or n not in colors_map)]

            # 筛选写进文件（AutoFilter + 精确副本）；键是保存后的 sheet 名
            filter_state = self._filters_for_save(order)
            touched = {("Sheet1" if not self.sheet_names else n)
                       for n in self._filters_touched}

            # 能在原工作簿上打补丁时就打补丁：透视表/条件格式/数据验证/列宽/
            # 数字格式/图表等 pandas 重建会全丢，只有就地更新才能保住
            dirty = self._dirty_sheets()
            patch_src = self._patch_source(path)
            if patch_src and (any(n not in sheets for n in dirty)
                              or any(n not in on_disk and n not in sheets
                                     for n in order)):
                patch_src = None   # 要写回的数据不在手，退回整表重建更安全
            if patch_src:
                if not self._confirm_lossy_save(patch_src):
                    return False
                dirty_sheets = {n: sheets[n] for n in dirty}
                # 只改写本次筛选变过的 sheet，其余 sheet 的 AutoFilter 原样保留
                patch_filters = {n: filter_state.get(n, {"filters": [], "visible": None})
                                 for n in touched if n in order}

                def work():
                    frames = {n: sheets[n] for n in patch_filters if n in sheets}
                    for name in patch_filters:
                        if name not in frames and excel_file is not None \
                                and name in excel_file.sheet_names:
                            frames[name] = file_io.read_sheet(excel_file, name)
                    kept_header[0] = file_io.patch_workbook(
                        patch_src, path, dirty_sheets, order, formulas_map,
                        filters=patch_filters, filter_frames=frames,
                        cell_colors=colors_map,
                        progress_cb=lambda name, i, total: dialog.report(
                            tr("正在写入 {} ({}/{}) ...").format(name, i, total)),
                    )["kept_header_formulas"]
                    return True
            else:

                def work():
                    # 未缓存 sheet 的读盘和写盘都在后台线程完成，UI 不冻结
                    for name in missing:
                        dialog.report(tr("正在读取 {} ...").format(name))
                        sheets[name] = file_io.read_sheet(excel_file, name)
                    for name in need_meta:
                        if name not in formulas_map:
                            formulas_map[name] = file_io.read_sheet_formulas(source_file, name)
                        if name not in colors_map:
                            colors_map[name] = file_io.read_sheet_colors(source_file, name)
                    file_io.save_workbook(
                        path, sheets, order, formulas_map,
                        progress_cb=lambda name, i, total: dialog.report(
                            tr("正在写入 {} ({}/{}) ...").format(name, i, total)),
                        cell_colors=colors_map, filters=filter_state)

        def done(result):
            # run_in_background 失败时回调 None；成功且 work 返回 None 无法区分，
            # 因此 work 内部约定返回 True
            if result is not True:
                self._show_error(tr("保存"), tr("保存失败:\n{}").format(path),
                                 dialog.last_error)
                return
            saved[0] = True
            if not export_only and (switch_to or path == self.current_file):
                self.current_file = path
                if not text_format:
                    self._filters_touched = set()   # 筛选已写进文件
                    self._release_excel_file()
                    self._excel_file, self.sheet_names = file_io.load_workbook_lazy(path)
                    # 刚由本应用写出，坐标标记以磁盘为准，下次切 sheet 时重新读取
                    self._coord_marker_cache.pop(path, None)
                    if self.current_sheet not in self.sheet_names:
                        self.current_sheet = self.sheet_names[0]
                    self._refresh_sheet_tabs()
                    # 全部 sheet 已落盘，可以重新参与缓存淘汰
                    self._pinned_sheets.clear()
                self.model.modified = False
                self._update_title()
            self.recent_files = file_io.add_recent_file(self.recent_files, path)
            self._save_recent()
            self._rebuild_recent_menu()
            self._save_file_config()   # 记住当前 sheet，重开时恢复
            if export_only:
                msg = tr("已导出当前 Sheet: {}（其他 {} 个 Sheet 未写入，工作簿本身仍未保存）").format(
                    path, len(self.sheet_names) - 1)
            else:
                msg = tr("已保存: {}").format(path)
            if colors_dropped:
                msg += tr("；") + tr("提示：CSV 格式不保存背景色，用 xlsx 可保留")
            if self.active_filters and self.model.formulas:
                msg += tr("；") + tr("筛选中输入的 {} 个公式已按静态值保存").format(
                    len(self.model.formulas))
            if kept_header[0]:
                msg += tr("；") + tr("{} 个表头公式已原样保留（改名请在 Excel 中改）").format(
                    kept_header[0])
            self.update_statusbar(msg)

        inner = work
        dialog.run_in_background(lambda: (inner(), True)[1], done)
        return saved[0]

    def import_csv(self):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("导入CSV"), "", tr("CSV/TSV (*.csv *.tsv *.txt);;所有文件 (*)"))
        if path:
            self.load_file(path)

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(
            self, tr("导出CSV"), "",
            "CSV (*.csv);;TSV (*.tsv);;" + tr("文本 (*.txt)"))
        if not path:
            return
        df = self.original_df if self.original_df is not None else self.model.df
        try:
            file_io.save_csv(path, df)
            self.update_statusbar(tr("已导出: {}").format(path))
        except Exception as e:
            QMessageBox.critical(self, tr("导出CSV"), tr("导出失败: {}").format(e))

    # ---------- 最近文件 ----------

    def _rebuild_recent_menu(self):
        self._recent_menu.clear()
        for path in self.recent_files:
            action = QAction(path, self._recent_menu)
            action.triggered.connect(lambda checked=False, p=path: self.load_file(p))
            self._recent_menu.addAction(action)
        if self.recent_files:
            self._recent_menu.addSeparator()
            clear = QAction(tr("清除记录"), self._recent_menu)
            clear.triggered.connect(self._clear_recent)
            self._recent_menu.addAction(clear)

    def _clear_recent(self):
        self.recent_files = []
        self._save_recent()
        self._rebuild_recent_menu()

    def _save_recent(self):
        try:
            file_io.save_recent_files(self.recent_files, self.auto_save_cb.isChecked())
            if self.window_manager:
                for window in self.window_manager.windows:
                    window.recent_files = list(self.recent_files)
                    window._rebuild_recent_menu()
        except OSError as e:
            print(f"保存最近文件记录失败: {e}")

    # ---------- 修改标记 / 自动保存 ----------

    def _update_title(self):
        if self.current_file or self.model.modified:
            self.document_closed = False
        if self.document_closed:
            self.setWindowTitle("Smart Table Hub (PyQt)")
            return
        name = os.path.basename(self.current_file) if self.current_file else tr("未命名")
        star = " *" if self.model.modified else ""
        self.setWindowTitle(f"Smart Table Hub (PyQt) - {name}{star}")

    def _mark_modified(self):
        self.model.modified = True
        self._update_title()
        if self._auto_save_enabled_for(self.current_file):
            self._auto_save_timer.start()

    def _auto_save_enabled_for(self, path):
        return bool(self.auto_save_cb.isChecked() and path
                    and path not in self._auto_save_declined)

    def _on_auto_save_toggled(self, checked):
        self.auto_save = checked
        self._save_recent()
        if not checked:
            self._auto_save_timer.stop()
            return
        # 重新勾选 = 用户想再试：有损文件此刻问一次，而不是等 30 秒后在输入中弹窗
        if self.current_file:
            self._auto_save_declined.discard(self.current_file)
            if self._auto_save_lossy_ok(self.current_file) and self.model.modified:
                self._auto_save_timer.start()

    def _auto_save_lossy_ok(self, path):
        """就地保存会丢内容的文件，自动保存前只确认一次；拒绝则停用该文件的自动保存。"""
        if path in self._auto_save_declined:
            return False
        if path in self._lossy_confirmed or self._patch_source(path) is None:
            return True
        if self._confirm_lossy_save(path):
            return True
        self._auto_save_declined.add(path)
        self._auto_save_timer.stop()
        self.update_statusbar(tr("已停用 {} 的自动保存（手动保存不受影响，重新勾选可再次开启）").format(
            os.path.basename(path)))
        return False

    def _do_auto_save(self):
        path = self.current_file
        if not (self.model.modified and path and not path.lower().endswith(".xls")):
            return
        if not self._auto_save_enabled_for(path):
            return
        if (self.table.state() == QAbstractItemView.State.EditingState
                or self._preview_save_timer.isActive() or self._preview_formula_pending
                or self.formula_workbench.dirty):
            self._auto_save_timer.start()   # 正在输入，别弹窗打断，稍后再试
            return
        if self._auto_save_lossy_ok(path):
            self._do_save(path)

    def _check_save_before_discard(self):
        """返回 False 表示用户取消操作。"""
        if not self.model.modified:
            return True
        ret = QMessageBox.question(
            self, tr("未保存的修改"), tr("当前数据已修改，是否保存？"),
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel)
        if ret == QMessageBox.StandardButton.Cancel:
            return False
        if ret == QMessageBox.StandardButton.Save:
            # 另存对话框被取消、保存失败、或只是把当前 sheet 导出成了 CSV
            # （工作簿仍处于修改状态）时，都不能继续丢弃数据
            return bool(self.save_file()) and not self.model.modified
        return True

    # ================= Sheet 管理 =================

    def _refresh_sheet_tabs(self):
        """让底部标签栏与 sheet_names / current_sheet 保持一致。
        单表（CSV/空白）时也显示一个 Sheet1 标签，和 Excel 的观感一致。"""
        tabs = self.sheet_tabs
        names = self.sheet_names or ["Sheet1"]
        tabs.blockSignals(True)
        while tabs.count() > len(names):
            tabs.removeTab(tabs.count() - 1)
        for i, name in enumerate(names):
            if i < tabs.count():
                if tabs.tabText(i) != name:
                    tabs.setTabText(i, name)
            else:
                tabs.addTab(name)
            tabs.setTabToolTip(i, name)
        current = self.current_sheet if self.sheet_names else names[0]
        if current in names:
            tabs.setCurrentIndex(names.index(current))
        tabs.blockSignals(False)

    def _sheet_name_at_tab(self, index):
        if index < 0 or index >= self.sheet_tabs.count():
            return None
        return self.sheet_tabs.tabText(index)

    def _ensure_named_sheets(self):
        """单表模式（CSV/空白）没有 sheet_names；需要按名操作时把当前表登记为 Sheet1。"""
        if not self.sheet_names:
            self.sheet_names = ["Sheet1"]
            self.current_sheet = "Sheet1"
            self._cache_sheet("Sheet1", self.model.df, pin=True)

    def _on_sheet_tab_changed(self, index):
        name = self._sheet_name_at_tab(index)
        if not name or not self.sheet_names or name == self.current_sheet:
            return
        self.switch_sheet(name)

    def _on_sheet_tab_double_clicked(self, index):
        name = self._sheet_name_at_tab(index)
        if name:
            self.rename_sheet(name)

    def _on_sheet_tab_moved(self, _from, _to):
        """拖拽标签排序：以标签栏的顺序为准重排 sheet_names（保存时按此顺序写入）。"""
        if not self.sheet_names:
            return
        new_order = [self.sheet_tabs.tabText(i) for i in range(self.sheet_tabs.count())]
        if sorted(new_order) != sorted(self.sheet_names) or new_order == self.sheet_names:
            return
        self.sheet_names = new_order
        self._mark_modified()
        self.update_statusbar(tr("已调整 Sheet 顺序（保存文件后生效）"))

    def _on_sheet_tab_menu(self, pos):
        index = self.sheet_tabs.tabAt(pos)
        name = self._sheet_name_at_tab(index)
        menu = QMenu(self)
        menu.addAction(tr("新建Sheet..."), self.create_new_sheet)
        if name:
            menu.addAction(tr("重命名..."), lambda: self.rename_sheet(name))
            act = menu.addAction(tr("删除"), lambda: self.delete_sheet(name))
            act.setEnabled(len(self.sheet_names) > 1)
        menu.exec(self.sheet_tabs.mapToGlobal(pos))

    def rename_sheet(self, old):
        """重命名 sheet：内存里所有按名索引的状态一起改名；
        原文件里的 sheet 先读进内存钉住，保存时才能按新名写出。"""
        if self.sheet_names and old not in self.sheet_names:
            return
        new, ok = QInputDialog.getText(self, tr("重命名Sheet"), tr("新名称:"), text=old)
        if not ok:
            return
        new = new.strip()
        if not new or new == old:
            return
        others = [n for n in self.sheet_names if n != old]
        err = file_io.check_sheet_name(new, others)
        if err:
            QMessageBox.warning(self, tr("重命名Sheet"), err)
            return
        self._ensure_named_sheets()
        if old != self.current_sheet and old not in self._sheet_cache:
            excel_file = self._excel_file
            if excel_file is None:
                return
            ok, loaded = self._run_blocking(
                tr("重命名Sheet"), tr("正在读取 {} ...").format(old),
                lambda: file_io.read_sheet(excel_file, old))
            if not ok:
                self._show_error(tr("重命名Sheet"), tr("读取 sheet 失败: {}").format(old), loaded)
                return
            self._sheet_cache[old] = loaded
        if old != self.current_sheet:
            # 公式/背景色底账也要一起带走，否则按新名保存时只剩静态值
            if old not in self._sheet_formulas or old not in self._sheet_colors:
                bundle = self._load_sheet_bundle(
                    old, self._sheet_formulas.get(old), self._sheet_colors.get(old))
                if bundle is None:
                    return
                _df, formulas, colors = bundle
                self._sheet_formulas.setdefault(old, dict(formulas or {}))
                self._sheet_colors.setdefault(old, dict(colors or {}))
        self.sheet_names = [new if n == old else n for n in self.sheet_names]
        if self.current_sheet == old:
            self.current_sheet = new
        for store in (self._sheet_cache, self.sheet_filters,
                      self._sheet_formulas, self._sheet_colors):
            if old in store:
                store[new] = store.pop(old)
        # 新名字在磁盘文件里还不存在：先把旧名下文件里的筛选读进来，并标记为要写——
        # 改名后的 sheet 保存时是整张新建的，原来的 AutoFilter 不会自己跟过去
        self._scan_file_filters(old)
        if old in self.sheet_filters and new not in self.sheet_filters:
            self.sheet_filters[new] = self.sheet_filters.pop(old)
        self._filters_touched.discard(old)
        self._filters_touched.add(new)
        self._pinned_sheets.discard(old)
        self._pinned_sheets.add(new)   # 新名不在原文件里，必须整体写出
        self._refresh_sheet_tabs()
        self._mark_modified()
        self.update_statusbar(tr("已重命名 Sheet: {} → {}（保存文件后生效）").format(old, new))

    def _cache_sheet(self, name, df, pin=False):
        """缓存 sheet 数据。pin=True 表示该 sheet 只存在于内存（新建/已修改），
        绝不能被淘汰——淘汰后保存时只能从原文件重读，用户的修改会静默丢失。"""
        self._sheet_cache[name] = df
        self._sheet_cache.move_to_end(name)
        if pin:
            self._pinned_sheets.add(name)
        if len(self._sheet_cache) <= MAX_SHEET_CACHE:
            return
        on_disk = set(self._excel_file.sheet_names) if self._excel_file is not None else set()
        for old in list(self._sheet_cache):
            if len(self._sheet_cache) <= MAX_SHEET_CACHE:
                break
            if old in self._pinned_sheets or old not in on_disk:
                continue   # 只能淘汰"未修改且可从文件重读"的 sheet
            del self._sheet_cache[old]

    def _run_blocking(self, title, message, func):
        """后台线程跑 func，模态进度框等待；返回 (ok, 结果或 traceback 文本)。"""
        dialog = LoadingProgressDialog(self, title, message)
        dialog.set_indeterminate()
        box = []
        # 用单元素元组包住结果：run_in_background 以 None 表示失败，结果本身可能为 None
        dialog.run_in_background(lambda: (func(),), box.append)
        if not box or box[0] is None:
            return False, dialog.last_error
        return True, box[0][0]

    def _read_sheet_bundle(self, name, excel_file=None, path=None,
                           df=None, formulas=None, colors=None):
        """读一个 sheet 的 (数据, 公式, 背景色)，已给出的部分不重复读。

        纯 IO、不碰 UI，供工作线程调用。公式/背景色只有 .xlsx 才有，其它
        格式（如 .xls）返回空表。
        """
        excel_file = self._excel_file if excel_file is None else excel_file
        path = self.current_file if path is None else path
        if df is None:
            df = file_io.read_sheet(excel_file, name)
        if formulas is None:
            formulas = file_io.read_sheet_formulas(path, name) if path else {}
        if colors is None:
            colors = file_io.read_sheet_colors(path, name) if path else {}
        return df, formulas, colors

    def _load_sheet_bundle(self, name, formulas, colors):
        """切换 sheet 时取目标 sheet 的 (df, formulas, colors)；缺的部分在后台
        线程读盘（每一步都要重新打开工作簿，大文件放 UI 线程会冻结界面）。
        读取失败返回 None（已提示用户）。"""
        cached = self._sheet_cache.get(name)
        excel_file, path = self._excel_file, self.current_file
        on_disk = excel_file is not None and name in excel_file.sheet_names
        if not (path and on_disk):
            formulas = formulas if formulas is not None else {}
            colors = colors if colors is not None else {}
        need_df = cached is None and excel_file is not None
        if not need_df and formulas is not None and colors is not None:
            return (cached if cached is not None else pd.DataFrame()), formulas, colors
        ok, result = self._run_blocking(
            tr("切换Sheet"), tr("正在读取 {} ...").format(name),
            lambda: self._read_sheet_bundle(name, excel_file, path,
                                            df=cached, formulas=formulas, colors=colors))
        if not ok:
            self._show_error(tr("切换Sheet"), tr("读取 sheet 失败: {}").format(name), result)
            return None
        if need_df:
            self._cache_sheet(name, result[0])
        return result

    def switch_sheet(self, name):
        if self._flush_preview() is False:
            self._refresh_sheet_tabs()
            return False
        # 保存当前 sheet 状态（含筛选和公式）
        dropped_view_formulas = 0
        if self.current_sheet:
            full = self.original_df if self.original_df is not None else self.model.df
            # modified 是整个文档的标志：为 True 时当前 sheet 可能被改过，保守钉住
            self._cache_sheet(self.current_sheet, full, pin=self.model.modified)
            self._sheet_formulas[self.current_sheet] = dict(self._live_formulas())
            # 背景色权威副本：筛选中为原始行坐标底账
            self._sheet_colors[self.current_sheet] = dict(
                self._orig_cell_colors
                if self.active_filters and self._orig_cell_colors is not None
                else self.model.cell_colors)
            if self.active_filters:
                # 筛选中输入的公式（视图坐标）无法随 sheet 保存，转为静态值
                dropped_view_formulas = len(self.model.formulas)
            if self.active_filters:
                self.sheet_filters[self.current_sheet] = {
                    "filters": list(self.active_filters),
                    "original_df": self.original_df,
                }
            else:
                self.sheet_filters.pop(self.current_sheet, None)

        # 加载目标 sheet；公式/背景色首次访问时从文件读
        # （删除 sheet 时预载进缓存的 sheet 也需要）
        bundle = self._load_sheet_bundle(
            name, self._sheet_formulas.get(name), self._sheet_colors.get(name))
        if bundle is None:
            self._refresh_sheet_tabs()   # 标签栏回到实际停留的 sheet
            return
        df, formulas, colors = bundle
        formulas = formulas or None
        colors = colors or {}

        self.current_sheet = name
        self._reset_filter_state()

        # 恢复该 sheet 的筛选
        self._scan_file_filters(name)
        saved = self.sheet_filters.get(name)
        saved_filters = (self._prune_missing_filter_columns(saved["filters"], df)[0]
                         if saved and saved.get("filters") else [])
        if saved_filters:
            self.original_df = df
            self.active_filters = list(saved_filters)
            # 公式保持挂起（original_df 坐标），清除筛选时恢复
            self._suspended_formulas = dict(formulas) if formulas else None
            filtered, idx_map = filter_engine.apply_filters(df, self.active_filters)
            self._report_filter_errors()
            self._filtered_idx_map = idx_map
            self.model.set_dataframe(filtered)
            # 颜色底账按原始坐标保存，映射到筛选后的显示行
            self._orig_cell_colors = dict(colors)
            self.model.cell_colors = self._map_colors_to_view(colors, idx_map)
        else:
            self.model.set_dataframe(
                df, formulas=formulas,
                from_file=bool(self.current_file)
                and not self._file_has_coord_marker(self.current_file))
            self.model.cell_colors = dict(colors)
        self._reset_history()      # 撤销历史属于上一个 sheet
        self._refresh_sheet_tabs()
        self._rebuild_filter_bar()
        self._refresh_image_dock()
        self._save_file_config()   # 记住最后停留的 sheet
        if dropped_view_formulas:
            self.update_statusbar(
                tr("上一 sheet 筛选中输入的 {} 个公式已转为静态值").format(
                    dropped_view_formulas))
        else:
            self.update_statusbar()

    def _valid_sheet_name(self, title, name):
        """Excel 的 sheet 名限制在输入时就检查，而不是保存时才报错。"""
        err = file_io.check_sheet_name(name, self.sheet_names)
        if err:
            QMessageBox.warning(self, title, err)
            return False
        return True

    def create_new_sheet(self):
        name, ok = QInputDialog.getText(self, tr("新建Sheet"), tr("Sheet 名称:"))
        if not ok or not name.strip():
            return
        name = name.strip()
        if not self._valid_sheet_name(tr("新建Sheet"), name):
            return
        cols = [_col_letter(i) for i in range(10)]
        df = pd.DataFrame(np.full((DEFAULT_ROWS, len(cols)), np.nan), columns=cols)
        if not self.sheet_names:
            # 当前是单表（CSV/空白），把现有数据变成 Sheet1
            self.sheet_names = ["Sheet1"]
            self.current_sheet = "Sheet1"
            self._cache_sheet("Sheet1", self.model.df, pin=True)
        self.sheet_names.append(name)
        self._cache_sheet(name, df, pin=True)
        self.switch_sheet(name)
        self._mark_modified()

    def save_as_new_sheet(self):
        name, ok = QInputDialog.getText(self, tr("保存为新Sheet"), tr("新 Sheet 名称:"))
        if not ok or not name.strip():
            return
        name = name.strip()
        if not self._valid_sheet_name(tr("保存为新Sheet"), name):
            return
        if not self.sheet_names:
            self.sheet_names = ["Sheet1"]
            self.current_sheet = "Sheet1"
            self._cache_sheet("Sheet1", self.model.df, pin=True)
        self.sheet_names.append(name)
        self._cache_sheet(name, self.model.df.copy(), pin=True)
        self._mark_modified()
        self._refresh_sheet_tabs()
        self.update_statusbar(tr("已添加 Sheet: {}（保存文件后生效）").format(name))

    def delete_sheets(self):
        if len(self.sheet_names) <= 1:
            QMessageBox.warning(self, tr("删除Sheet"), tr("至少需要保留一个 Sheet"))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("删除Sheet"))
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(tr("勾选要删除的 Sheet:")))
        lst = QListWidget()
        for name in self.sheet_names:
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            lst.addItem(item)
        layout.addWidget(lst)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        to_delete = [lst.item(i).text() for i in range(lst.count())
                     if lst.item(i).checkState() == Qt.CheckState.Checked]
        if not to_delete:
            return
        self._delete_sheet_names(to_delete)

    def delete_sheet(self, name):
        """标签右键「删除」：删除单个 sheet，先确认。"""
        if name not in self.sheet_names:
            return
        if len(self.sheet_names) <= 1:
            QMessageBox.warning(self, tr("删除Sheet"), tr("至少需要保留一个 Sheet"))
            return
        ret = QMessageBox.question(
            self, tr("删除Sheet"), tr("确定删除 Sheet「{}」？此操作可在保存前通过关闭文件放弃。").format(name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if ret != QMessageBox.StandardButton.Yes:
            return
        self._delete_sheet_names([name])

    def _delete_sheet_names(self, to_delete):
        if len(to_delete) >= len(self.sheet_names):
            QMessageBox.warning(self, tr("删除Sheet"), tr("不能删除所有 Sheet"))
            return
        # 删除前确保保留的 sheet 数据都在内存里（保存时不再依赖原文件）；
        # 读盘放后台线程，UI 不冻结
        excel_file = self._excel_file
        to_preload = [n for n in self.sheet_names
                      if n not in to_delete and n != self.current_sheet
                      and n not in self._sheet_cache and excel_file is not None]
        if to_preload:
            ok, loaded = self._run_blocking(
                tr("删除Sheet"), tr("正在读取保留的 Sheet ..."),
                lambda: {n: file_io.read_sheet(excel_file, n) for n in to_preload})
            if not ok:
                self._show_error(tr("删除Sheet"), tr("读取 sheet 失败: {}").format(
                    ", ".join(to_preload)), loaded)
                return
            self._sheet_cache.update(loaded)
        self.sheet_names = [n for n in self.sheet_names if n not in to_delete]
        for name in to_delete:
            self._sheet_cache.pop(name, None)
            self._pinned_sheets.discard(name)
            self.sheet_filters.pop(name, None)
            self._sheet_formulas.pop(name, None)
            self._sheet_colors.pop(name, None)
        if self.current_sheet in to_delete:
            self.switch_sheet(self.sheet_names[0])
        else:
            self._refresh_sheet_tabs()
        self._mark_modified()
        self.update_statusbar(tr("已删除 {} 个 Sheet（保存文件后生效）").format(len(to_delete)))

    # ================= 编辑 =================

    def undo(self):
        if self._text_editor_focused():
            QApplication.focusWidget().undo()
            return
        version = self.model.structure_version
        if self.model.undo():
            self._mark_modified()
            if self.model.structure_version != version:
                self._refresh_image_dock()
            self.update_statusbar(tr("已撤销"))
        elif self._filter_undo:
            # 当前视图上的编辑都撤完了，再往前是一次筛选切换
            self._undo_filter_change()

    def redo(self):
        if self._text_editor_focused():
            QApplication.focusWidget().redo()
            return
        version = self.model.structure_version
        if self.model.redo():
            self._mark_modified()
            if self.model.structure_version != version:
                self._refresh_image_dock()
            self.update_statusbar(tr("已重做"))
        elif self._filter_redo:
            self._redo_filter_change()

    def _text_editor_focused(self):
        from PyQt6.QtWidgets import QLineEdit, QTextEdit, QPlainTextEdit
        w = QApplication.focusWidget()
        return isinstance(w, (QLineEdit, QTextEdit, QPlainTextEdit))

    def _on_cell_edited(self, top_left, bottom_right, roles=None):
        # 仅背景色刷新（行高亮、单元格着色）不算数据修改
        if roles and Qt.ItemDataRole.DisplayRole not in roles \
                and Qt.ItemDataRole.EditRole not in roles:
            return
        # 筛选状态下把编辑同步回 original_df（视图行 0 是表头行，
        # 重命名联动由 columnRenamed 信号统一处理，这里跳过）
        if self.original_df is not None and self._filtered_idx_map:
            r0 = max(top_left.row(), HEADER_ROWS) - HEADER_ROWS
            r1 = min(bottom_right.row() - HEADER_ROWS, len(self._filtered_idx_map) - 1)
            if r1 < r0:
                return
            orig_labels = self._filtered_idx_map[r0:r1 + 1]
            view_df = self.model.df
            for col in range(top_left.column(), bottom_right.column() + 1):
                colname = view_df.columns[col]
                values = view_df.iloc[r0:r1 + 1, col].to_numpy()
                if values.dtype == object:
                    try:   # 全数值的 object 数组压成 float/int，避免 pandas 升型警告
                        values = np.asarray(values.tolist())
                    except (ValueError, TypeError):
                        pass
                target = self.original_df[colname]
                # 文本写入数值列：先整列转 object（pandas 3 起不再隐式升型）
                if values.dtype.kind in "OUS" and target.dtype != object:
                    self.original_df[colname] = target.astype(object)
                    values = values.astype(object)
                try:
                    self.original_df.loc[orig_labels, colname] = values
                except (ValueError, TypeError):
                    self.original_df[colname] = self.original_df[colname].astype(object)
                    self.original_df.loc[orig_labels, colname] = values
                # 编辑覆盖了挂起的公式单元格 -> 该公式作废，保留新值
                if self._suspended_formulas:
                    for orig_label in orig_labels:
                        self._suspended_formulas.pop((orig_label, col), None)
        self._mark_modified()

    def select_all(self):
        if self._text_editor_focused():
            QApplication.focusWidget().selectAll()
            return
        self.table.selectAll()

    def cut_selection(self):
        """Ctrl+X：复制到剪贴板后清空选区（Excel 的延迟移动简化为复制+清空）。"""
        if self._text_editor_focused():
            w = QApplication.focusWidget()
            if hasattr(w, "cut"):
                w.cut()
            return
        self.copy_selection()
        cleared = self.table.clear_selected_cells()
        if cleared:
            self._mark_modified()
            self.update_statusbar(tr("已剪切 {} 个单元格").format(cleared))

    def clear_selected_cells(self):
        cleared = self.table.clear_selected_cells()
        if cleared:
            self._mark_modified()
            self.update_statusbar(tr("已清除 {} 个单元格").format(cleared))

    def insert_datetime(self, with_time):
        """Ctrl+; 插入今天日期，Ctrl+Shift+; 插入当前时间；编辑中则插到光标处。"""
        import datetime as _dt
        now = _dt.datetime.now()
        text = now.strftime("%H:%M") if with_time else now.strftime("%Y-%m-%d")
        if self._text_editor_focused():
            QApplication.focusWidget().insert(text)
            return
        idx = self.table.currentIndex()
        if idx.isValid() and idx.row() > 0:
            self.model.setData(idx, text)
            self._mark_modified()

    def auto_sum(self):
        """Alt+=：在当前格写入对上方（其次左侧）连续数字区域的 SUM 公式。"""
        idx = self.table.currentIndex()
        if not idx.isValid() or idx.row() == 0 or self._text_editor_focused():
            return
        df = self.model.df
        row, col = idx.row() - HEADER_ROWS, idx.column()

        def is_num(v):
            return isinstance(v, (int, float, np.integer, np.floating)) and not (
                isinstance(v, (float, np.floating)) and np.isnan(v)) and not isinstance(v, bool)

        def run(cells):
            """从近到远的连续数字格数。"""
            n = 0
            for v in cells:
                if not is_num(v):
                    break
                n += 1
            return n

        letter = FormulaEngine.col_index_to_letter
        up = run(df.iat[r, col] for r in range(row - 1, -1, -1))
        if up:
            # 数据行 r 对应 Excel 行 r+2（第 1 行是表头）
            formula = "=SUM({0}{1}:{0}{2})".format(letter(col), row - up + 2, row + 1)
        else:
            left = run(df.iat[row, c] for c in range(col - 1, -1, -1))
            if not left:
                self.update_statusbar(tr("上方/左侧没有可求和的数字"))
                return
            formula = "=SUM({0}{2}:{1}{2})".format(letter(col - left), letter(col - 1), row + 2)
        self.model.setData(idx, formula)
        self._mark_modified()
        self.update_statusbar(formula)

    def goto_cell_dialog(self):
        """Ctrl+G / F5：跳到指定单元格（如 B12）或行号。"""
        text, ok = QInputDialog.getText(self, tr("定位"), tr("单元格引用（如 B12）或行号:"))
        if not ok or not text.strip():
            return
        ref = text.strip().replace("$", "").upper()
        m = re.match(r"^([A-Z]{1,3})?(\d+)$", ref)
        if not m:
            self.update_statusbar(tr("无效的单元格引用: {}").format(text.strip()))
            return
        col = FormulaEngine.col_letter_to_index(m.group(1)) if m.group(1) else \
            max(self.table.currentIndex().column(), 0)
        excel_row = int(m.group(2))
        ncols, nrows = self.model.columnCount(), self.model.rowCount()
        if ncols == 0 or nrows == 0 or excel_row < 1:
            return
        # Excel 第 1 行是表头（视图行 0），第 n 行是视图行 n-1
        index = self.model.index(min(excel_row - 1, nrows - 1), min(col, ncols - 1))
        self.table.setCurrentIndex(index)
        self.table.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
        self.table.setFocus()

    def switch_sheet_relative(self, delta):
        """Ctrl+PgDown / PgUp：切到下一个/上一个 Sheet（循环）。"""
        names = self.sheet_names
        if len(names) < 2 or self.current_sheet not in names:
            return
        target = names[(names.index(self.current_sheet) + delta) % len(names)]
        self.switch_sheet(target)

    def insert_by_selection(self):
        """Ctrl+Shift+=：整列选区插入同样多的列，否则插入同样多的行（Excel 语义）。"""
        rng = self.table._selection_range()
        if rng is None or self._text_editor_focused():
            return
        t, l, b, r = rng
        if self.table.whole_columns_selected():
            for i in range(r - l + 1):
                self._insert_col_at(l)
            self.update_statusbar(tr("已插入 {} 列").format(r - l + 1))
        else:
            top = max(t, 1) - HEADER_ROWS
            count = b - max(t, 1) + 1
            if count <= 0:
                return
            for i in range(count):
                self.insert_row(top)
            self.update_statusbar(tr("已插入 {} 行").format(count))

    def delete_by_selection(self):
        """Ctrl+Shift+-：整列选区删列，否则删行（都会先确认）。"""
        if self._text_editor_focused():
            return
        if self.table.whole_columns_selected():
            self.delete_selected_columns()
        else:
            self.delete_selected_rows()

    # ---------- 行列操作 ----------

    def _after_structure_change(self):
        """结构操作（增删行列/排序）后的统一收尾。

        筛选状态下 original_df / 行映射 / 原坐标底账由本窗口手工同步，
        模型的撤销记录回退不了这些，只能作废历史；非筛选时结构操作可撤销。
        """
        if self.active_filters:
            self._reset_history()
        self._mark_modified()

    def _require_no_filter(self):
        """只剩"设为表头"这种整表重构还要求先清筛选；增删行列都已支持筛选中操作。"""
        if self.active_filters:
            QMessageBox.information(self, tr("提示"),
                                    tr("筛选状态下不支持此操作，请先清除筛选"))
            return False
        return True

    def _remap_original_ledgers(self, row_map=None, col_map=None):
        """把原坐标底账（挂起公式、原始底色）的行/列号按映射重排。

        row_map / col_map: 旧号 -> 新号，返回 None 表示该行/列已删除；
        表头行（-1）不参与行映射。公式内的引用同步重写。
        """
        def remap(d):
            out = {}
            for (r, c), v in d.items():
                nr = r if (r < 0 or row_map is None) else row_map(r)
                nc = c if col_map is None else col_map(c)
                if nr is None or nc is None:
                    continue
                out[(nr, nc)] = v
            return out
        if self._orig_cell_colors:
            self._orig_cell_colors = remap(self._orig_cell_colors)
        if self._suspended_formulas:
            shifted = remap(self._suspended_formulas)
            engine = self.model.engine
            self._suspended_formulas = {
                key: engine.adjust_formula_refs(f, row_map, col_map)
                for key, f in shifted.items()
            }

    def _orig_positions(self):
        """筛选视图各行在 original_df 里的位置（idx_map 存的是索引标签）。"""
        index = self.original_df.index
        return [index.get_loc(label) for label in (self._filtered_idx_map or [])]

    def _insert_row_filtered(self, view_pos):
        """筛选中插入行：原表里紧贴目标行上方插入（末尾则接在最后可见行后），
        新行同时留在视图里（哪怕它不满足筛选条件）。"""
        positions = self._orig_positions()
        view_pos = min(max(view_pos, 0), len(positions))
        if not positions:
            orig_pos = len(self.original_df)
        elif view_pos < len(positions):
            orig_pos = positions[view_pos]
        else:
            orig_pos = positions[-1] + 1
        self.model.insert_row(view_pos)
        df = self.original_df
        empty = pd.DataFrame([[np.nan] * len(df.columns)], columns=df.columns)
        self.original_df = pd.concat(
            [df.iloc[:orig_pos], empty, df.iloc[orig_pos:]]).reset_index(drop=True)
        positions = [p + 1 if p >= orig_pos else p for p in positions]
        positions.insert(view_pos, orig_pos)
        self._filtered_idx_map = positions      # reset_index 后标签 == 位置
        self._remap_original_ledgers(row_map=lambda r: r + 1 if r >= orig_pos else r)

    def _remove_rows_filtered(self, view_rows):
        """筛选中删行：按行映射删掉原表里对应的行。"""
        positions = self._orig_positions()
        view_rows = sorted({r for r in view_rows if 0 <= r < len(positions)})
        if not view_rows:
            return
        deleted = sorted({positions[r] for r in view_rows})
        deleted_set = set(deleted)

        def row_map(r):
            if r in deleted_set:
                return None
            return r - bisect.bisect_left(deleted, r)
        self.model.remove_rows(view_rows)
        df = self.original_df
        self.original_df = df.drop(df.index[deleted]).reset_index(drop=True)
        gone = set(view_rows)
        self._filtered_idx_map = [row_map(p) for i, p in enumerate(positions)
                                  if i not in gone]
        self._remap_original_ledgers(row_map=row_map)

    def _sync_original_columns(self, insert_pos=None, name=None, removed=None):
        """筛选中做的列增删同步到 original_df（列与行筛选无关，可以安全同步）。

        removed: 已删除的列号列表（按删除前的列位置）。
        """
        if self.original_df is None:
            return
        if insert_pos is not None:
            self.original_df.insert(insert_pos, name, np.nan)
            self._remap_original_ledgers(
                col_map=lambda c: c + 1 if c >= insert_pos else c)
        if removed:
            dropped = sorted(removed)
            names = [self.original_df.columns[c] for c in dropped]
            self.original_df = self.original_df.drop(columns=names)
            deleted = set(dropped)

            def col_map(c):
                if c in deleted:
                    return None
                return c - bisect.bisect_left(dropped, c)
            self._remap_original_ledgers(col_map=col_map)

    def _current_row(self):
        """当前数据行（0 基）；视图第 0 行是表头行。"""
        idx = self.table.currentIndex()
        if not idx.isValid():
            return len(self.model.df)
        return max(0, idx.row() - HEADER_ROWS)

    def _current_col(self):
        idx = self.table.currentIndex()
        return idx.column() if idx.isValid() else len(self.model.df.columns)

    def insert_row(self, position=None):
        pos = position if position is not None else self._current_row()
        if self.active_filters and self.original_df is not None:
            self._insert_row_filtered(pos)
        else:
            self.model.insert_row(pos)
        self._after_structure_change()

    def insert_column(self, position=None):
        name, ok = QInputDialog.getText(self, tr("插入列"), tr("列名（留空自动命名）:"))
        if not ok:
            return
        pos = position if position is not None else self._current_col()
        self._insert_col_at(pos, name.strip() or None)

    def delete_selected_rows(self):
        # 视图行 0 是表头行，不可删除；转换为数据行坐标（按选区范围推导，不逐格枚举）
        rows = [r - HEADER_ROWS for r in _rows_in_ranges(
            _selection_ranges(self.table.selectionModel()),
            min_row=HEADER_ROWS, max_row=len(self.model.df))]
        if not rows:
            return
        ret = QMessageBox.question(self, tr("删除行"), tr("确定删除选中的 {} 行？").format(len(rows)))
        if ret != QMessageBox.StandardButton.Yes:
            return
        if self.active_filters and self.original_df is not None:
            self._remove_rows_filtered(rows)
        else:
            self.model.remove_rows(rows)
        self._after_structure_change()
        self.update_statusbar()

    def _remove_columns(self, cols):
        """删除列并同步 original_df；该列上的筛选条件一并撤掉。"""
        was_filtered = bool(self.active_filters)
        names = {str(self.model.df.columns[c]) for c in cols}
        self.model.remove_columns(cols)
        self._sync_original_columns(removed=cols)
        dropped_filters = [f for f in self.active_filters if f.get("col") in names]
        if dropped_filters:
            self.active_filters = [f for f in self.active_filters
                                   if f.get("col") not in names]
            if self.active_filters:
                self._reapply_filters()
            else:
                self.clear_all_filters()
        else:
            self._rebuild_filter_bar()   # 漏斗标记跟着列位置变
        if was_filtered:
            # 删的是筛选视图里的列（original_df 已手工同步），撤销记录回退不了这些
            self._reset_history()
        self._after_structure_change()

    def delete_selected_columns(self):
        cols = _cols_in_ranges(_selection_ranges(self.table.selectionModel()),
                               max_col=len(self.model.df.columns) - 1)
        if not cols:
            return
        names = [str(self.model.df.columns[c]) for c in cols]
        ret = QMessageBox.question(
            self, tr("删除列"),
            tr("确定删除列: {}？").format(
                ", ".join(names[:5]) + ("..." if len(names) > 5 else "")))
        if ret != QMessageBox.StandardButton.Yes:
            return
        self._remove_columns(cols)
        self.update_statusbar()

    def _rename_column_at(self, col_idx):
        """进入列名编辑：列名住在视图第 1 行，字母坐标行不可编辑。

        双击字母列头 / 右键"重命名列"都跳转到第 1 行的对应单元格编辑。
        """
        index = self.model.index(0, col_idx)
        self.table.setCurrentIndex(index)
        self.table.scrollTo(index)
        self.table.edit(index)

    def _after_column_rename(self, col_idx, old, new):
        """列重命名后的联动（所有路径共用：表头行编辑/列头双击/撤销重做）。"""
        # 筛选状态下 model.df 是副本，需同步 original_df 的列名和筛选条件
        if self.original_df is not None and old in self.original_df.columns:
            self.original_df.rename(columns={old: new}, inplace=True)
            for f in self.active_filters:
                if f["col"] == old:
                    f["col"] = new
            self._rebuild_filter_bar()
            self._save_file_config()   # 记忆的筛选条件跟着改列名
        if old in self.image_prefixes:
            self.image_prefixes[new] = self.image_prefixes.pop(old)
        if old in self.image_columns:
            self.image_columns.discard(old)
            self.image_columns.add(new)
            for viewer in self._image_viewers:
                if _widget_alive(viewer) and getattr(viewer, "_preview_col", None) == old:
                    viewer._preview_col = new
            self._update_image_context()
            self._save_file_config()   # 图片列名持久化在配置里，改名同步落盘
        self._mark_modified()

    # ================= 排序 =================

    def sort_dialog(self):
        df = self.model.df
        if df.empty:
            return
        current = self.table.currentIndex()
        preset = current.column() if current.isValid() else 0
        dialog = SortDialog([str(c) for c in df.columns], self, preset_col=preset)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._sort_by_keys(dialog.keys())

    def _sort_by(self, col_idx, ascending):
        self._sort_by_keys([(col_idx, ascending)])

    def _sort_by_keys(self, keys):
        """按多个键排序（[(列号, 是否升序), ...]，靠前的优先）。"""
        positions = self.model.sort_positions(keys)
        if positions is None:
            return
        if self.active_filters:
            # 筛选视图下位置引用语义模糊，公式仍冻结为静态值
            self._freeze_formulas(tr("排序"))
        if self._filtered_idx_map:
            self._filtered_idx_map = [self._filtered_idx_map[i] for i in positions]
        # 公式单元格/引用与背景色在模型内跟随行序移动；
        # 含部分区域的公式无法安全重排，被冻结为静态值
        frozen = self.model.reorder_rows(positions)
        self._after_structure_change()
        columns = self.model.df.columns
        parts = [tr("{}（{}）").format(columns[c], tr("升序") if asc else tr("降序"))
                 for c, asc in keys]
        message = tr("已按 {} 排序").format(tr("，").join(parts))
        if frozen:
            message += tr("；{} 个含部分区域引用的公式已转为静态值").format(frozen)
        self.update_statusbar(message)

    # ================= 筛选 =================

    def _reset_filter_state(self):
        self.active_filters = []
        self.original_df = None
        self._filtered_idx_map = None
        self._orig_cell_colors = None   # 筛选期间颜色的原始行坐标底账
        self._suspended_formulas = None
        self._view_snapshot = self._view_state()
        self._rebuild_filter_bar()

    # ---------- 筛选的撤销 / 重做 ----------
    #
    # 筛选切换会整表替换视图（set_dataframe 清空模型的撤销栈），而模型的撤销
    # 记录是按"当时那个视图"的行号记的。所以把历史按视图分段：每次筛选切换
    # 记一条 {before, after, undo}，undo 是切换前那段视图上的撤销栈。
    # 撤销时先撤完当前视图上的编辑，再恢复切换前的视图、把那段撤销栈放回去。
    # 视图按记下的行映射（idx_map）原样重建而不是重新筛选：视图里改过的行可能
    # 已不满足条件，重新筛选会少行，放回的撤销记录就会对错行。

    _FILTER_HISTORY_LIMIT = 100

    def _view_state(self):
        """当前视图 = 筛选条件 + 显示行到原表行的映射（未筛选时为 None）。"""
        filtered = bool(self.active_filters) and self._filtered_idx_map is not None
        return {"filters": [dict(f) for f in self.active_filters] if filtered else [],
                "idx_map": list(self._filtered_idx_map) if filtered else None}

    def _record_filter_change(self, before, history):
        """一次筛选切换完成后记账。history 为切换前模型的 (undo, redo) 栈。"""
        after = self._view_state()
        self._view_snapshot = after
        if before != after:
            self._on_filters_changed()
        if self._replaying_filters:
            return
        if before == after:
            # 视图没变（比如重新套用同样的条件）：切换前的历史照样有效，放回去
            self.model.set_history(*history)
            return
        self._filter_undo.append({"before": before, "after": after,
                                  "undo": history[0], "redo": []})
        del self._filter_undo[:-self._FILTER_HISTORY_LIMIT]
        self._filter_redo.clear()

    def _on_filters_changed(self):
        """筛选变了：xlsx 的筛选要随文件保存，所以算修改文档；CSV 存不了筛选，不算。"""
        self._filters_touched.add(self.current_sheet or self._SINGLE_SHEET_KEY)
        if self.current_file and not _is_text_format(self.current_file):
            self._mark_modified()

    def _apply_view_state(self, state):
        self._replaying_filters = True
        try:
            if state["filters"]:
                self.active_filters = [dict(f) for f in state["filters"]]
                self._reapply_filters(idx_map=state["idx_map"])
            elif self.original_df is not None:
                self.clear_all_filters()
        finally:
            self._replaying_filters = False

    def _undo_filter_change(self):
        record = self._filter_undo.pop()
        record["redo"] = self.model.take_history()[1]   # 这段视图上撤掉的编辑，重做时放回
        self._apply_view_state(record["before"])
        self.model.set_history(record["undo"], [])
        self._filter_redo.append(record)
        self.update_statusbar(tr("已撤销筛选：{}").format(self._describe_filters()))

    def _redo_filter_change(self):
        record = self._filter_redo.pop()
        record["undo"] = self.model.take_history()[0]
        self._apply_view_state(record["after"])
        self.model.set_history([], record["redo"])
        self._filter_undo.append(record)
        self.update_statusbar(tr("已重做筛选：{}").format(self._describe_filters()))

    def _describe_filters(self):
        if not self.active_filters:
            return tr("无筛选，显示全部 {} 行").format(len(self.model.df))
        return tr("{} 个条件，{} 行").format(len(self.active_filters), len(self.model.df))

    def _reset_history(self):
        """作废全部撤销/重做（模型的和筛选的）：换文件/换 sheet/筛选中的结构操作之后。"""
        self.model.clear_history()
        self._filter_undo.clear()
        self._filter_redo.clear()
        self._view_snapshot = self._view_state()

    def _current_colors(self):
        """当前 sheet 的权威背景色表：筛选中为原始行坐标底账。"""
        if self.active_filters and self._orig_cell_colors is not None:
            return self._orig_cell_colors
        return self.model.cell_colors

    def _live_formulas(self):
        """当前 sheet 的权威公式表（original_df 坐标）。

        筛选中返回挂起的公式；筛选中新输入的公式是视图坐标、语义
        不明确，不计入。
        """
        if self.active_filters:
            return self._suspended_formulas or {}
        return self.model.formulas

    def open_filter_dialog(self, preset_col=None, edit_index=None):
        base_df = self.original_df if self.original_df is not None else self.model.df
        edit_filter = self.active_filters[edit_index] if edit_index is not None else None
        dialog = FilterDialog(self, base_df, preset_col=preset_col, edit_filter=edit_filter)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.result is None:
            return
        if edit_index is not None:
            self.active_filters[edit_index] = dialog.result
        else:
            self.active_filters.append(dialog.result)
        self._reapply_filters()

    def _column_value_filter(self, colname):
        """该列当前的"值在列表中"筛选，没有则 None。"""
        for f in self.active_filters:
            if f.get("col") == colname and f.get("condition") == "值在列表中":
                return f
        return None

    def open_column_filter(self, col_idx):
        """列头箭头：Excel 式筛选弹层（升序/降序 + 值勾选）。"""
        df = self.model.df
        if not (0 <= col_idx < len(df.columns)):
            return
        colname = str(df.columns[col_idx])
        base_df = self.original_df if self.original_df is not None else df
        if colname not in base_df.columns:
            return
        # 和 Excel 一样：只列"其它列筛选之后还剩下"的值，多列逐步收窄时
        # 不会看到一堆勾了也没结果的值；本列自己的条件不参与（否则只剩已勾的）
        others = [f for f in self.active_filters if f.get("col") != colname]
        scope = filter_engine.apply_filters(base_df, others)[0] if others else base_df
        counts = filter_engine.value_counts(scope[colname])
        existing = self._column_value_filter(colname)
        has_filter = any(f.get("col") == colname for f in self.active_filters)
        popup = ColumnFilterPopup(
            self, colname, counts,
            checked=set(existing["value"]) if existing else None,
            has_filter=has_filter)
        popup.popup_at(self._column_filter_anchor(col_idx))
        if popup.sort_ascending is not None:
            self._sort_by(col_idx, popup.sort_ascending)
            return
        if popup.result is None:
            return
        if popup.result == "advanced":
            self.open_filter_dialog(preset_col=colname)
            return
        # 该列旧的筛选条件一律替换，弹层显示的就是这列的全部筛选
        self.active_filters = [f for f in self.active_filters
                               if f.get("col") != colname]
        if popup.result != "clear":
            self.active_filters.append(
                {"col": colname, "condition": "值在列表中", "value": popup.result})
        if self.active_filters:
            self._reapply_filters()
        else:
            self.clear_all_filters()

    def _column_filter_anchor(self, col_idx):
        """筛选弹层的锚点：列名行该格的左下角；列名行滚出视野时退到字母列头下方。"""
        cell = self.table.visualRect(self.model.index(0, col_idx))
        viewport_rect = self.table.viewport().rect()
        if cell.isValid() and not cell.isEmpty() and viewport_rect.intersects(cell):
            return self.table.viewport().mapToGlobal(QPoint(cell.left(), cell.bottom() + 1))
        header = self.table.horizontalHeader()
        anchor = QPoint(header.sectionViewportPosition(col_idx), header.height())
        return header.viewport().mapToGlobal(anchor)

    def _update_filter_indicators(self):
        """把已筛选的列画成漏斗。"""
        if not hasattr(self, "filter_header"):
            return
        cols = {f.get("col") for f in self.active_filters}
        self.filter_header.set_filtered_columns(
            i for i, c in enumerate(self.model.df.columns) if str(c) in cols)

    def _report_filter_errors(self):
        """筛选条件无法应用（如"大于 abc"）时明确提示，而不是标签挂着却没生效。"""
        errs = filter_engine.last_errors
        if errs:
            detail = "; ".join(
                "{} {} {}: {}".format(f.get("col"), f.get("condition"), f.get("value"), e)
                for f, e in errs)
            QMessageBox.warning(self, tr("筛选"),
                                tr("以下筛选条件无法应用，已跳过：\n{}").format(detail))

    def _freeze_formulas(self, reason):
        """排序/筛选会打乱行位置，公式按位置引用会失效——先转为静态值。"""
        if self.model.formulas:
            n = len(self.model.formulas)
            self.model.clear_formulas()   # 公式表与两个依赖索引一起清
            self._sheet_formulas.pop(self.current_sheet, None)
            self.update_statusbar(tr("{}后 {} 个公式已转为静态值").format(reason, n))

    @staticmethod
    def _map_colors_to_view(orig_colors, idx_map):
        """把原始行坐标的背景色映射到筛选后的显示行；表头行（-1）原样保留。"""
        by_row = {}
        for (r, c), v in orig_colors.items():
            by_row.setdefault(r, []).append((c, v))
        mapped = {(disp, c): v
                  for disp, orig in enumerate(idx_map)
                  for c, v in by_row.get(orig, ())}
        mapped.update({(r, c): v for (r, c), v in orig_colors.items() if r < 0})
        return mapped

    def _reapply_filters(self, idx_map=None):
        """按 active_filters 重建筛选视图。

        idx_map 不为 None 时不重新筛选，直接按这份行映射重建视图（撤销/重做筛选用）。
        """
        if self._flush_preview() is False:
            return False
        before, history = self._view_snapshot, self.model.take_history()
        frozen_view = 0
        if self.original_df is None:
            # 首次进入筛选：挂起公式（original_df 坐标），清除筛选后恢复。
            # 单元格保留公式的计算结果静态显示。
            if self.model.formulas:
                self._suspended_formulas = dict(self.model.formulas)
        else:
            # 调整筛选条件：筛选中新输入的公式是视图坐标，语义失效，
            # 转为静态值（计数用于提示，不能无声丢弃）
            frozen_view = len(self.model.formulas)
        if self.original_df is None:
            self.original_df = self.model.df
            self._orig_cell_colors = dict(self.model.cell_colors)
        self.model.clear_formulas()   # 公式表与两个依赖索引一起清
        if not self.active_filters:
            self.clear_all_filters()
            return
        if idx_map is None:
            filtered, idx_map = filter_engine.apply_filters(
                self.original_df, self.active_filters)
            self._report_filter_errors()
        else:
            idx_map = list(idx_map)
            filtered = self.original_df.loc[idx_map].reset_index(drop=True)
        self._filtered_idx_map = idx_map
        # 背景色从原始行坐标映射到筛选后的显示行
        self.model.cell_colors = self._map_colors_to_view(
            self._orig_cell_colors or {}, idx_map)
        self.model.set_dataframe(filtered)
        self._record_filter_change(before, history)
        self._rebuild_filter_bar()
        self._refresh_image_dock()
        message = tr("筛选结果: {} 行（共 {} 个筛选条件）").format(
            len(filtered), len(self.active_filters))
        if self._suspended_formulas:
            message += tr("；{} 个公式已挂起，清除筛选后恢复").format(
                len(self._suspended_formulas))
        if frozen_view:
            message += tr("；筛选中输入的 {} 个公式已转为静态值").format(frozen_view)
        self.update_statusbar(message)
        self._save_file_config()   # 筛选条件随文件记忆，下次打开自动恢复

    def remove_filter(self, index):
        if 0 <= index < len(self.active_filters):
            self.active_filters.pop(index)
            if self.active_filters:
                self._reapply_filters()
            else:
                self.clear_all_filters()

    def clear_all_filters(self):
        if self._flush_preview() is False:
            return False
        before, history = self._view_snapshot, self.model.take_history()
        # 筛选中输入的公式是视图坐标，恢复原表时转为静态值（值已同步）
        frozen_view = len(self.model.formulas) if self.original_df is not None else 0
        if self.original_df is not None:
            if self._orig_cell_colors is not None:
                self.model.cell_colors = self._orig_cell_colors
            # 恢复挂起的公式并重算（筛选期间的编辑会反映到公式结果里）
            self.model.set_dataframe(self.original_df,
                                     formulas=self._suspended_formulas)
        restored = len(self._suspended_formulas) if self._suspended_formulas else 0
        self._reset_filter_state()
        self._record_filter_change(before, history)
        self._refresh_image_dock()
        self._save_file_config()   # 清掉记忆的筛选，下次打开不再恢复
        parts = []
        if restored:
            parts.append(tr("已恢复 {} 个公式").format(restored))
        if frozen_view:
            parts.append(tr("筛选中输入的 {} 个公式已转为静态值").format(frozen_view))
        if parts:
            self.update_statusbar(tr("；").join(parts))
        else:
            self.update_statusbar()

    def _rebuild_filter_bar(self):
        self._update_filter_indicators()
        while self.filter_bar_layout.count():
            item = self.filter_bar_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not self.active_filters:
            self.filter_bar.hide()
            return
        self.filter_bar_layout.addWidget(QLabel(tr("筛选:")))
        for i, f in enumerate(self.active_filters):
            chip = QPushButton(f"{filter_engine.describe_filter(f)}  ✕")
            # 浅底必须配深字：不显式指定 color 时深色主题继承白色文字，
            # 白字浅蓝底完全看不清
            chip.setStyleSheet(
                "QPushButton{background:#e3f2fd;color:#0d47a1;"
                "border:1px solid #90caf9;border-radius:9px;padding:2px 8px;}"
                "QPushButton:hover{background:#bbdefb;}")
            chip.clicked.connect(lambda checked=False, idx=i: self.remove_filter(idx))
            chip.setToolTip(tr("点击移除该筛选条件"))
            self.filter_bar_layout.addWidget(chip)
        clear_btn = QPushButton(tr("清除全部"))
        clear_btn.clicked.connect(self.clear_all_filters)
        self.filter_bar_layout.addWidget(clear_btn)
        self.filter_bar_layout.addStretch(1)
        self.filter_bar.show()

    # ================= 剪贴板 =================

    def copy_selection(self, with_headers=None):
        if self._text_editor_focused():
            w = QApplication.focusWidget()
            if hasattr(w, "copy"):
                w.copy()
            return
        sel_model = self.table.selectionModel()
        ranges = [r for r in sel_model.selection() if r.isValid() and not r.isEmpty()]
        if not ranges:
            return
        df = self.model.df
        matrix = []
        if with_headers is None:
            with_headers = self.copy_headers_cb.isChecked()
        # 选区一律按矩形范围处理，不为每格生成 QModelIndex
        # ——百万行全选/整列时逐格枚举会耗尽内存
        rects = [(rg.top(), min(rg.bottom(), len(df)),
                  rg.left(), min(rg.right(), len(df.columns) - 1)) for rg in ranges]
        rects = [r for r in rects if r[1] >= r[0] and r[3] >= r[2]]
        if not rects:
            return
        if len(rects) == 1:
            r0, r1, c0, c1 = rects[0]
            rows = list(range(r0, r1 + 1))
            cols = list(range(c0, c1 + 1))
            selected = _RectSelection(r0, r1, c0, c1)
        else:
            rows = sorted({r for r0, r1, _c0, _c1 in rects for r in range(r0, r1 + 1)})
            cols = sorted({c for _r0, _r1, c0, c1 in rects for c in range(c0, c1 + 1)})
            selected = _RangeSelection(rects)
        # 选区含视图表头行（行 0）时它本身就是列名行：与"复制列名"选项
        # 合并，保证列名在剪贴板里最多出现一次。勾选选项输出全部列名；
        # 只选中部分表头单元格时，未选中的列留空占位
        header_selected = 0 in rows
        if header_selected:
            rows = [r for r in rows if r != 0]
        if with_headers or header_selected:
            matrix.append([
                str(df.columns[c]) if (with_headers or (0, c) in selected) else ""
                for c in cols])
        header_line = 1 if (with_headers or header_selected) else 0

        if isinstance(selected, _RectSelection) and rows:
            block = df.iloc[rows[0] - 1:rows[-1], cols[0]:cols[-1] + 1]
            arr = block.to_numpy(dtype=object)
            matrix.extend(["" if _isna_scalar(v) else str(v) for v in row_arr]
                          for row_arr in arr)
        else:
            for r in rows:
                row_vals = []
                for c in cols:
                    if (r, c) in selected:
                        v = df.iat[r - 1, c]
                        row_vals.append("" if pd.isna(v) else str(v))
                    else:
                        row_vals.append("")
                matrix.append(row_vals)
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter="\t", quotechar='"',
                            quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
        writer.writerows(matrix)
        clip_text = buf.getvalue().rstrip("\n")
        QApplication.clipboard().setText(clip_text)
        # 记录选区内的公式：键为剪贴板矩阵位置（不连续选区按秩压缩，
        # 与矩阵行列一一对应），并带上源单元格视图坐标供逐格计算平移量
        row_rank = {r: i for i, r in enumerate(rows)}
        col_rank = {c: i for i, c in enumerate(cols)}
        # 公式通常远少于单元格：遍历公式表而不是选区
        formula_cells = {
            (row_rank[dr + HEADER_ROWS] + header_line, col_rank[dc]): {
                "text": f, "src": (dr + HEADER_ROWS, dc)}
            for (dr, dc), f in self.model.formulas.items()
            if f and (dr + HEADER_ROWS, dc) in selected}
        # 应用内粘贴时用来识别自己复制的内容：选项附带的列名行不该粘进表格
        self._own_clipboard = {
            "text": clip_text,
            "optional_header": bool(with_headers and not header_selected),
        }
        self._formula_clipboard = {
            "text": clip_text,
            "cells": formula_cells,
            # 复制后行列结构一旦变化（插删/排序/换表），公式引用已被
            # 重写，剪贴板里的旧公式文本作废，粘贴退回按值处理
            "version": self.model.structure_version,
        } if formula_cells else None
        self.update_statusbar(
            tr("已复制 {} 行 × {} 列").format(len(matrix), len(cols)))

    def paste_selection(self):
        if self._text_editor_focused():
            w = QApplication.focusWidget()
            if hasattr(w, "paste"):
                w.paste()
            return
        # Finder/资源管理器里 Cmd+C 复制的文件：直接作为文件打开（与拖拽一致）
        mime = QApplication.clipboard().mimeData()
        if mime.hasUrls():
            for url in mime.urls():
                path = url.toLocalFile()
                if path and path.lower().endswith(_OPENABLE_EXTS):
                    self.load_file(path)
                    return
            if not mime.hasText():
                QMessageBox.information(self, tr("粘贴打开"), tr("仅支持 Excel / CSV 文件"))
                return
            # 带 URL 但也有文本（如网页链接）：按普通文本粘贴
        text = QApplication.clipboard().text()
        if not text:
            return
        # 公式粘贴的判定必须在扩表之前：剪贴板文本未被改写，且复制后
        # 行列结构没有变化（结构变化会重写公式引用，剪贴板旧文本作废）
        clip = getattr(self, "_formula_clipboard", None)
        use_formulas = (clip is not None and clip["text"] == text
                        and clip.get("version") == self.model.structure_version)
        # 公式粘贴需与复制矩阵逐行对齐（公式结果可能是空串产生全空行），
        # 保留空行；按值粘贴维持旧行为（跳过全空行）
        rows = self._parse_clipboard_text(text, keep_blank=use_formulas)
        if not rows:
            return

        # 空白默认表：作为整表载入
        if self._is_empty_default_table():
            self._load_rows_as_table(rows)
            return

        idx = self.table.currentIndex()
        start_row = idx.row() if idx.isValid() else 1
        start_col = idx.column() if idx.isValid() else 0
        clip_cells = clip["cells"] if use_formulas else {}
        own = getattr(self, "_own_clipboard", None)
        if (start_row != 0 and own is not None and own["text"] == text
                and own["optional_header"] and len(rows) > 1):
            # 「复制列名」附带的列名行只是给外部软件用的：在本应用内粘贴到
            # 数据区时去掉，否则列名会顶掉目标格、数据整体下移一行
            rows = rows[1:]
            clip_cells = {(r - 1, c): v for (r, c), v in clip_cells.items() if r >= 1}
        # 视图容量 = 数据行数 + 1 行表头
        need_rows = start_row + len(rows) - (len(self.model.df) + 1)
        need_cols = start_col + max(len(r) for r in rows) - len(self.model.df.columns)
        if (need_rows > 0 or need_cols > 0) and self.active_filters:
            QMessageBox.information(self, tr("粘贴"), tr("筛选状态下粘贴内容不能超出表格范围"))
            return
        df = self.model.df
        if need_cols > 0:
            for i in range(need_cols):
                self.model.insert_column(len(df.columns),
                                         self.model._unique_col_name(_col_letter(len(df.columns))))
        if need_rows > 0:
            self._append_empty_rows(need_rows)
        if start_row == 0 and rows:
            # 表头行粘贴预处理：目标名被"本次同样会被改名的列"占用时
            # （如互换/轮换列名），先把占名列挪到临时名，避免误判重名加后缀
            desired = {}
            for c_off, val in enumerate(rows[0]):
                col_pos = start_col + c_off
                name = str(val).strip()
                if name and col_pos < len(self.model.df.columns):
                    desired[col_pos] = name
            targets = set(desired.values())
            for col_pos in desired:
                cur = str(self.model.df.columns[col_pos])
                if cur in targets and desired[col_pos] != cur:
                    self.model.rename_column(
                        col_pos, self.model._unique_col_name("__重命名中转"))

        entries = []
        for r_off, row_vals in enumerate(rows):
            for c_off, val in enumerate(row_vals):
                target_row = start_row + r_off
                formula = clip_cells.get((r_off, c_off))
                if formula and target_row > 0:
                    # 逐格计算平移量（不连续选区各格偏移不同）
                    src_r, src_c = formula["src"]
                    val = self.model.shift_formula(
                        formula["text"],
                        target_row - src_r,
                        start_col + c_off - src_c)
                elif target_row == 0:
                    # 粘贴到表头行 = 批量重命名（公式也按其计算结果文本处理）；
                    # 与既有列真重名时自动唯一化，避免静默丢弃
                    name = str(val).strip()
                    col_pos = start_col + c_off
                    if (name and col_pos < len(self.model.df.columns)
                            and name != str(self.model.df.columns[col_pos])
                            and name in self.model.df.columns):
                        val = self.model._unique_col_name(name)
                entries.append((target_row, start_col + c_off, val))
        # 整批写入：一条撤销记录（Ctrl+Z 一次撤掉整次粘贴）、一次外接矩形的
        # dataChanged（筛选中由 _on_cell_edited 按矩形整块镜像回 original_df）、
        # 一次公式重算；_mark_modified 也只在批后触发一次
        self.model.set_cells(entries)
        self._mark_modified()
        errors = sum(1 for r, c, value in entries
                     if r > 0 and isinstance(value, str) and value.startswith('=')
                     and FormulaEngine.is_error(self.model.data(self.model.index(r, c), Qt.ItemDataRole.DisplayRole)))
        message = tr("已粘贴 {} 行").format(len(rows))
        if errors:
            message += local('；其中 {} 个公式计算出错，选中错误单元格可查看原因。', '; {} formulas have errors. Select an error cell for details.').format(errors)
        self.update_statusbar(message)

    def _append_empty_rows(self, n):
        """在表尾追加 n 个空行——走可撤销的结构操作，而不是 set_dataframe
        （后者会把整个撤销栈清空，粘贴前的编辑就再也撤不回去了）。"""
        if hasattr(self.model, "append_rows"):
            self.model.append_rows(n)
            return
        for _ in range(n):
            self.model.insert_row(len(self.model.df))

    @staticmethod
    def _parse_clipboard_text(text, keep_blank=False):
        """自动识别制表符/逗号分隔（与旧版 _parse_tsv_clipboard 一致）。

        keep_blank: 保留全空行。公式粘贴按行偏移对齐复制矩阵时必须保留，
        否则空行（如公式结果为空串）会让后续公式错位。
        """
        lines = text.splitlines()
        if "\t" in text:
            delimiter = "\t"
        else:
            # 没有制表符时，只有多行且每行逗号字段数一致才当 CSV；
            # 单个含逗号的值（如 "Smith, John"）与 Excel 一样保持为一格
            counts = {len(next(csv.reader([ln]))) for ln in lines if ln.strip()}
            delimiter = "," if (len(lines) > 1 and len(counts) == 1
                                and counts.pop() > 1) else "\t"
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        if keep_blank:
            return list(reader)
        return [row for row in reader if any(cell.strip() for cell in row)]

    def _is_empty_default_table(self):
        df = self.model.df
        return (self.current_file is None and not self.model.modified
                and df.isna().all().all())

    @staticmethod
    def _detect_preamble_end(rows):
        """返回真正表格区起始行号（0 基）。

        以出现次数最多的行宽（并列取更宽者）为数据区宽度，前面比它窄的
        行视为说明性前言（如世界银行导出的元数据行）。
        """
        from collections import Counter
        if len(rows) < 3:
            return 0
        widths = [len(r) for r in rows]
        target = max(Counter(widths).items(), key=lambda t: (t[1], t[0]))[0]
        return next((i for i, w in enumerate(widths) if w == target), 0)

    def _load_rows_as_table(self, rows):
        preamble = self._detect_preamble_end(rows)
        if preamble > 0:
            ret = QMessageBox.question(
                self, tr("粘贴"),
                tr("前 {} 行比数据区窄，像是说明性内容。是否跳过它们？").format(preamble),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes)
            if ret == QMessageBox.StandardButton.Yes:
                rows = rows[preamble:]
        header_likely = self._detect_header_row(rows)
        ret = QMessageBox.question(
            self, tr("粘贴"), tr("是否把第一行作为列名？"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes if header_likely else QMessageBox.StandardButton.No)
        width = max(len(r) for r in rows)
        norm = [r + [""] * (width - len(r)) for r in rows]
        if ret == QMessageBox.StandardButton.Yes and len(norm) > 1:
            headers = file_io._dedupe_headers([h.strip() or _col_letter(i)
                                               for i, h in enumerate(norm[0])])
            df = pd.DataFrame(norm[1:], columns=headers)
        else:
            df = pd.DataFrame(norm, columns=[_col_letter(i) for i in range(width)])
        df = df.apply(to_numeric_or_keep)
        self.model.set_dataframe(df, mark_modified=True)
        self._reset_history()
        self._mark_modified()
        self.update_statusbar(tr("已从剪贴板载入 {} 行 × {} 列").format(len(df), len(df.columns)))

    @staticmethod
    def _detect_header_row(rows):
        """启发式判断第一行是否表头（简化自旧版 _detect_header_row）。"""
        if len(rows) < 2:
            return False
        def numeric_ratio(row):
            vals = [c for c in row if c.strip()]
            if not vals:
                return 0.0
            num = sum(1 for c in vals if c.replace(".", "", 1).replace("-", "", 1).isdigit())
            return num / len(vals)
        return numeric_ratio(rows[0]) < 0.3 and numeric_ratio(rows[1]) > 0.5

    # ================= 统计 =================

    def show_statistics(self):
        df = self.model.df
        if df.empty:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)   # 大表 describe 要几秒
        try:
            report = df.describe(include="all").to_string()
        except Exception as e:
            report = tr("统计失败: {}").format(e)
        finally:
            QApplication.restoreOverrideCursor()
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dialog.setWindowTitle(tr("描述性统计"))
        dialog.resize(720, 480)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setFont(QFont("Menlo", 12))
        text.setPlainText(report)
        layout.addWidget(text)
        dialog.exec()

    def apply_function(self, func):
        df = self.model.df
        # 按选区范围整块切片（跳过表头行），不为每格生成 QModelIndex
        blocks = [df.iloc[max(rg.top(), HEADER_ROWS) - HEADER_ROWS:rg.bottom(),
                          rg.left():rg.right() + 1].to_numpy(dtype=object).ravel()
                  for rg in _selection_ranges(self.table.selectionModel())]
        blocks = [b for b in blocks if b.size]
        if blocks:
            values = pd.to_numeric(pd.Series(np.concatenate(blocks)), errors="coerce")
        else:
            values = pd.Series(dtype=float)
        if values.notna().sum() == 0:
            QMessageBox.information(self, tr("统计"), tr("请先选中包含数值的单元格"))
            return
        result = getattr(values, func)()
        label = tr({"sum": "求和", "mean": "平均值", "max": "最大值",
                    "min": "最小值", "count": "计数"}[func])
        if func == "count":
            result = int(values.notna().sum())
        self.update_statusbar(f"{label}: {result}")
        QMessageBox.information(self, label, f"{label}: {result}")

    # ================= 查找 / 跳转 =================

    def open_find_dialog(self, replace=False):
        if self._find_dialog is None:
            self._find_dialog = FindReplaceDialog(self)
        self._find_dialog.show()
        self._find_dialog.raise_()
        (self._find_dialog.replace_edit if replace else self._find_dialog.find_edit).setFocus()

    def jump_to_cell(self, row, col):
        """跳转到数据行 row（0 基）；视图中偏移一行表头。"""
        index = self.model.index(row + HEADER_ROWS, col)
        self.table.setCurrentIndex(index)
        self.table.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)

    def open_formula_library(self):
        editor = self._cell_delegate.active_editor
        if editor is None and (self.formula_workbench.edit.hasFocus() or self.formula_workbench.dirty):
            editor = self.formula_workbench.edit
        if editor is None and self.cell_preview_text.hasFocus():
            editor = self.cell_preview_text
        if editor is not None:
            editor._formula_library_open = True
            if hasattr(editor, 'formula_assistant'):
                editor.formula_assistant.hide()
        dialog = FormulaLibrary(self)
        try:
            accepted = dialog.exec()
        finally:
            if editor is not None:
                editor._formula_library_open = False
        if not accepted or not dialog.selected_function:
            if editor is not None:
                editor.setFocus()
            return
        if editor is None:
            idx = self.table.currentIndex()
            if not idx.isValid() or idx.row() == 0:
                self.update_statusbar(local('请先选择一个数据单元格。', 'Select a data cell first.'))
                return
            self.table.edit(idx)
            editor = self._cell_delegate.active_editor
        if editor is not None and hasattr(editor, 'formula_assistant'):
            editor.formula_assistant.insert_function(dialog.selected_function)

    def edit_current_formula(self):
        index = self.table.currentIndex()
        if index.isValid() and index.row() > 0:
            self.table.setFocus()
            self.table.edit(index)

    def _refresh_formula_feedback(self, *_):
        if not hasattr(self, 'formula_feedback'):
            return
        idx = self.table.currentIndex()
        if not idx.isValid() or idx.row() == 0:
            self.formula_feedback.hide()
            return
        key = (idx.row() - HEADER_ROWS, idx.column())
        value = self.model.data(idx, Qt.ItemDataRole.DisplayRole)
        formula = self.model.formulas.get(key)
        if formula and FormulaEngine.is_error(value):
            from html import escape
            targets = self.model.formula_error_targets(*key)
            links = ' · '.join('<a href="{},{}">{}</a>'.format(r, c, escape(name)) for name, r, c in targets)
            message = escape(value + '  ' + self.model.formula_error_details(*key, targets=targets))
            if links:
                message += '<br>' + local('点击定位：', 'Go to: ') + links
            self.formula_error_label.setText(message)
            self.formula_feedback.show()
        else:
            self.formula_feedback.hide()

    # ================= 单元格内容预览 =================

    def _flush_preview(self):
        """预览框里还没落盘的编辑立即写回原单元格。

        400ms 延迟保存期间若发生换 sheet / 新建 / 筛选 / 关窗，模型整表重置
        但不会发 currentChanged，定时器到点会把文字写进新表的同一坐标；
        所有整表替换的入口都必须先调用这里。
        """
        workbench = getattr(self, 'formula_workbench', None)
        if workbench and not workbench.resolve_pending():
            return False
        timer = getattr(self, "_preview_save_timer", None)
        if timer is not None and (timer.isActive() or getattr(self, '_preview_formula_pending', False)):
            timer.stop()
            self._save_cell_preview(validate=False)
        return True

    def _on_model_reset_preview(self):
        """模型整表重置后旧的预览坐标已失效：作废未落盘的编辑并清空预览框。"""
        timer = getattr(self, "_preview_save_timer", None)
        if timer is None:
            return
        timer.stop()
        self._preview_cell = None
        self._preview_formula_pending = False
        self.cell_preview_dock.setWindowTitle(tr('单元格内容'))
        self._preview_loading = True
        self.cell_preview_text.clear()
        self._preview_loading = False

    def _after_cell_editor_closed(self):
        wb = self.formula_workbench
        if wb._closed:
            return
        if not wb.dirty and not self._preview_formula_pending and not self._preview_save_timer.isActive():
            wb.sync()
            current = self.table.currentIndex()
            if current.isValid():
                self._load_preview_cell(current)
        wb.update_state()

    def _load_preview_cell(self, current):
        self._preview_loading = True
        self.cell_preview_text.setPlainText(self.model.data(current, Qt.ItemDataRole.EditRole) or '')
        self._preview_loading = False
        self._preview_formula_pending = False
        self._preview_cell = (current.row(), current.column())
        self.cell_preview_dock.setWindowTitle(tr('单元格内容'))

    def _on_current_cell_changed(self, current, previous):
        if self._flush_preview() is False:
            with QSignalBlocker(self.table.selectionModel()):
                self.table.setCurrentIndex(previous)
            self._refresh_formula_feedback()
            return
        self._refresh_formula_feedback()
        self.formula_workbench.sync()
        if current.isValid():
            self._preview_loading = True
            # EditRole：公式单元格显示公式本身，可直接编辑
            text = self.model.data(current, Qt.ItemDataRole.EditRole)
            self.cell_preview_text.setPlainText(text or "")
            self._preview_loading = False
            self._preview_cell = (current.row(), current.column())
            self.model.set_highlight_row(current.row())
            # 图片面板按数据行工作（视图行 0 是表头行）
            for panel in self._image_panels.values():
                panel.set_current_row(current.row() - HEADER_ROWS)
        else:
            self._preview_cell = None
            self.model.set_highlight_row(-1)
            for panel in self._image_panels.values():
                panel.set_current_row(-1)

    def _cancel_preview_formula(self):
        cell = getattr(self, '_preview_cell', None)
        if cell:
            self._preview_save_timer.stop()
            self._preview_loading = True
            self.cell_preview_text.setPlainText(self.model.data(self.model.index(*cell), Qt.ItemDataRole.EditRole) or '')
            self._preview_loading = False
            self._preview_formula_pending = False
            self.cell_preview_dock.setWindowTitle(tr('单元格内容'))
            self.cell_preview_text.formula_assistant.suppressed = True
            self.cell_preview_text.formula_assistant.clear()
            if hasattr(self, 'formula_workbench'):
                self.formula_workbench.sync()

    def _on_preview_text_changed(self):
        if not self._preview_loading and getattr(self, "_preview_cell", None):
            text = self.cell_preview_text.toPlainText()
            if text.startswith('='):
                self._preview_save_timer.stop()
                self._preview_formula_pending = True
                self.cell_preview_dock.setWindowTitle(local('单元格内容 · 公式草稿（Enter 提交）', 'Cell contents · Formula draft (Enter to commit)'))
                self.cell_preview_text.setToolTip(local('按 Enter 检查并提交，Esc 取消。未完成的草稿在切换、保存或关闭前会询问处理方式。', 'Enter checks and commits; Esc cancels. Unfinished drafts require a decision before switching, saving or closing.'))
            else:
                self._preview_formula_pending = False
                self.cell_preview_dock.setWindowTitle(tr('单元格内容'))
                self.cell_preview_text.setToolTip('')
                self._preview_save_timer.start()
            if hasattr(self, 'formula_workbench'):
                self.formula_workbench.dirty = False
                self.formula_workbench.set_bar(text)
                self.formula_workbench.update_state()
                self.formula_workbench.schedule()

    def _save_cell_preview(self, validate=True):
        if not getattr(self, "_preview_cell", None):
            return
        row, col = self._preview_cell   # 视图坐标；行 0 = 表头（编辑即重命名）
        if row > len(self.model.df) or col >= len(self.model.df.columns):
            return
        text = self.cell_preview_text.toPlainText()
        if validate and row > 0 and text.startswith('='):
            if not self.cell_preview_text.formula_assistant.validate_commit():
                return
        self.model.setData(self.model.index(row, col), text)
        self._preview_formula_pending = False
        self.cell_preview_text.setToolTip('')
        self.cell_preview_dock.setWindowTitle(tr('单元格内容'))
        self.formula_workbench.update_state()
        self.formula_workbench.schedule()

    # ================= 图片列 / 图片预览 =================

    def _base_image_dir(self):
        return os.path.dirname(self.current_file) if self.current_file else ""

    def _sync_image_panel(self, *_):
        """把当前 model.df 同步给图片面板（排序/筛选/插删行列都会换 df 对象，
        面板持有旧引用会导致行号和图片对不上）。"""
        active_cols = [str(col) for col in self.model.df.columns
                       if str(col) in self.image_columns]
        previous = self._image_panels
        current = self.table.currentIndex()
        row = current.row() - HEADER_ROWS if current.isValid() else self.image_panel._current_row
        panels = {}
        for index, col in enumerate(active_cols):
            panel = previous.get(col)
            if panel is None:
                panel = self.image_panel if not previous and index == 0 else self._make_image_panel()
                panel.set_current_row(row)
            if self.image_splitter.indexOf(panel) != index:
                self.image_splitter.insertWidget(index, panel)
            panel.set_context(self.model.df, col, self._base_image_dir(),
                              self.image_prefixes.get(col, ""))
            panel.set_compact(len(active_cols) > 1)
            panel.show()
            panels[col] = panel
        # Preserve an empty panel for the existing single-panel entry points.
        keep = next(iter(panels.values()), self.image_panel)
        for panel in previous.values():
            if panel not in panels.values():
                panel.set_context(None, None, "")
                if panel is not keep:
                    panel.setParent(None)
                    panel.deleteLater()
        self.image_panel = keep
        self._image_panels = panels
        if not panels:
            keep.set_context(self.model.df, None, self._base_image_dir())
        elif list(previous) != active_cols:
            self.image_splitter.setSizes([1] * len(panels))
        active_col = active_cols[0] if active_cols else None
        self._active_image_col = active_col
        self._image_synced_df = self.model.df
        return active_col

    def _update_image_context(self):
        """图片列设置变化后强制刷新图片面板并按需显示。"""
        was_multiple = len(self._image_panels) > 1
        if self._sync_image_panel():
            self.image_dock.show()
            if not was_multiple and len(self._image_panels) > 1:
                self.resizeDocks([self.cell_preview_dock, self.image_dock],
                                 [100, max(400, self.height() - 180)], Qt.Orientation.Vertical)
        else:
            self.image_dock.hide()

    def _refresh_image_dock(self):
        """整表替换后只决定面板是否显示：内容已由 modelReset 等信号同步过，
        不再重建一遍（大表时面板重建不便宜）。"""
        if self._image_synced_df is not self.model.df:
            self._sync_image_panel()   # 兜底：没有走信号的路径
        if self._active_image_col:
            self.image_dock.show()

    def _configure_image_column(self, colname):
        default_prefix = (os.path.dirname(os.path.abspath(self.current_file))
                          if self.current_file else "")
        prefix, ok = QInputDialog.getText(
            self, tr("设置图片列"),
            tr("图片/视频文件夹前缀（可选，清空则不添加）：\n默认使用当前表格所在文件夹，可修改；末尾有无 / 均可。\n单元格中的完整路径不受影响。"),
            text=self.image_prefixes.get(colname, default_prefix))
        if ok:
            self._set_image_column(colname, prefix=prefix)

    def _set_image_column(self, colname, prefix=None):
        if prefix is not None:
            self.image_prefixes[colname] = prefix.strip()
        self.image_columns.add(colname)
        self._update_image_context()
        self._save_file_config()
        self.update_statusbar(tr("已把 '{}' 设为图片列").format(colname))

    def _unset_image_column(self, colname):
        self.image_columns.discard(colname)
        self._update_image_context()
        self._save_file_config()
        if not self.image_columns:
            self.image_dock.hide()

    def _on_image_row_activated(self, row):
        if 0 <= row < len(self.model.df):
            col = self.table.currentIndex().column()
            self.jump_to_cell(row, max(0, col))

    def open_image_viewer(self, path, new_window=None, colname=None):
        """默认复用同一个查看器窗口（换图 + 置顶），Cmd/Ctrl+双击才另开一个用于对比。"""
        for panel in self._image_panels.values():
            if path == panel.video_view.path:
                panel.video_view.player.pause()
            if colname is None and path == panel._current_path():
                colname = panel._image_col
        try:
            from .image_viewer import ImageViewer
        except Exception as e:
            QMessageBox.critical(self, tr("图片查看"), tr("图片查看器加载失败: {}").format(e))
            return
        if new_window is None:
            new_window = bool(QApplication.keyboardModifiers()
                              & Qt.KeyboardModifier.ControlModifier)
        # 关掉的窗口不再留在列表里，顺手释放它持有的大图
        alive = []
        for v in self._image_viewers:
            if not _widget_alive(v):
                continue
            if v.isVisible():
                alive.append(v)
            else:
                v.deleteLater()
        self._image_viewers = alive
        if not new_window and alive:
            viewer = alive[-1]
            viewer.set_image(path)
        else:
            viewer = ImageViewer(path, parent=self)
            viewer.navigateRequested.connect(
                lambda step, v=viewer: self._viewer_navigate(v, step))
            self._image_viewers.append(viewer)
        viewer._preview_col = colname if colname is not None else self._active_image_col
        viewer.show()
        viewer.raise_()
        viewer.activateWindow()

    def _viewer_navigate(self, viewer, step):
        """查看器里按 ←/→：按图片列顺序换到上一张/下一张，表格当前行跟着走。"""
        colname = getattr(viewer, "_preview_col", None)
        panel = self._image_panels.get(colname) if colname is not None else self.image_panel
        if panel is None:
            return
        found = panel.neighbor_with_image(step)
        if not found:
            return                        # 到头了：什么都不做
        row, path = found
        col = self.table.currentIndex().column()
        self.jump_to_cell(row, max(0, col))
        for preview in self._image_panels.values():
            preview.set_current_row(row)
        viewer.set_image(path)

    def copy_image_to_clipboard(self, path):
        """右键预览图直接复制到剪贴板，不必先打开查看器。"""
        try:
            from .image_viewer import copy_image_to_clipboard
        except Exception as e:
            QMessageBox.critical(self, tr("复制图片"), tr("图片查看器加载失败: {}").format(e))
            return
        if not path or not os.path.exists(path):
            self.update_statusbar(tr("图片不存在:\n{}").format(path).replace("\n", " "))
            return
        if copy_image_to_clipboard(path):
            self.update_statusbar(tr("已复制图片: {}").format(os.path.basename(path)))
        else:
            QMessageBox.warning(self, tr("复制图片"), tr("复制图片失败"))

    def _open_image_queue(self, colname=None):
        """图片队列复制：把图片列的图片按行逐个复制到剪贴板。"""
        try:
            from .image_queue import FloatingImageQueue
        except Exception as e:
            QMessageBox.critical(self, tr("图片队列"), tr("图片队列加载失败: {}").format(e))
            return
        if colname is None:
            colname = self._active_image_col
        if colname is None or colname not in self.model.df.columns:
            QMessageBox.information(self, tr("图片队列"), tr("请先把某一列设为图片列"))
            return
        # 从选中行（或全部行）收集图片路径（视图行 -> 数据行，跳过表头行）
        rows = [r - HEADER_ROWS for r in _rows_in_ranges(
            _selection_ranges(self.table.selectionModel()),
            min_row=HEADER_ROWS, max_row=len(self.model.df))]
        if len(rows) <= 1:
            rows = range(len(self.model.df))
        col_idx = list(self.model.df.columns).index(colname)
        base = self._base_image_dir()
        paths = []
        for r in rows:
            p = resolve_media_path(self.model.df.iat[r, col_idx], base,
                                   self.image_prefixes.get(colname, ""))
            if p and not is_video(p):
                paths.append(p)
        if not paths:
            QMessageBox.information(self, tr("图片队列"), tr("没有找到可用的图片路径"))
            return
        # 上一个队列窗口可能还开着（含其全局按键监听），先关掉再开新的
        if self._image_queue_win is not None:
            try:
                self._image_queue_win.close()
            except RuntimeError:
                pass   # C++ 对象已销毁
        self._image_queue_win = FloatingImageQueue(paths, parent=self)
        self._image_queue_win.show()

    # ---------- 图片列配置随文件记忆 ----------

    def _load_file_config(self):
        if not self.current_file:
            return
        entry = _file_config_entry(self.current_file)
        self.image_columns = set(entry.get("image_columns", []))
        prefixes = entry.get("image_prefixes", {})
        self.image_prefixes = ({k: v for k, v in prefixes.items()
                                if isinstance(k, str) and isinstance(v, str)}
                               if isinstance(prefixes, dict) else {})

    # 筛选条件随文件记忆：按 sheet 存（CSV 等单表文件用空串作键）。
    # 只是视图状态，写在侧车配置里，不改动文件内容
    _SINGLE_SHEET_KEY = ""

    def _filters_snapshot(self):
        """各 sheet 当前的筛选条件 {sheet 名: [条件, ...]}，没有筛选的 sheet 不写。"""
        snap = {}
        for name, saved in self.sheet_filters.items():
            if name != self.current_sheet and saved.get("filters"):
                snap[name] = [dict(f) for f in saved["filters"]]
        if self.active_filters:
            key = self.current_sheet or self._SINGLE_SHEET_KEY
            snap[key] = [dict(f) for f in self.active_filters]
        return snap

    @staticmethod
    def _valid_saved_filters(filters):
        """配置文件里读出的条件做一遍结构校验，坏条目直接丢掉（配置可能被手改或来自旧版）。"""
        allowed = set(filter_engine.CONDITIONS) | {"值在列表中"}
        out = []
        for f in filters if isinstance(filters, list) else []:
            if (isinstance(f, dict)
                    and (isinstance(f.get("col"), str) or isinstance(f.get("col_index"), int))
                    and f.get("condition") in allowed and "value" in f):
                out.append(dict(f))
        return out

    def _prune_missing_filter_columns(self, filters, df):
        """去掉引用了已不存在列的条件（文件被外部改过列名/删过列），返回 (保留, 丢弃数)。

        来自 Excel AutoFilter 的条件只有列号，这里先按表头换成列名。
        """
        from qtui import xlsx_filters
        total = len(filters)
        filters = xlsx_filters.resolve_columns(filters, df.columns)
        cols = {str(c) for c in df.columns}
        kept = [f for f in filters if f["col"] in cols]
        return kept, total - len(kept)

    def _scan_file_filters(self, name):
        """第一次切到某个 sheet 时读文件里它的筛选；文件里有就以文件为准。"""
        if name not in self._filter_scan_pending:
            return
        self._filter_scan_pending.discard(name)
        if not self.current_file or name in self._filters_touched:
            return
        found = xlsx_filters.read_saved_filters(self.current_file, sheets=[name])
        if found is None or name not in found:
            return
        filters = self._valid_saved_filters(found[name])
        if filters:
            self.sheet_filters[name] = {"filters": filters, "original_df": None}
        else:
            self.sheet_filters.pop(name, None)

    def _filters_for_save(self, order):
        """保存 xlsx 用：{保存后的 sheet 名: {"filters": [...], "visible": 行位置或 None}}。

        当前 sheet 用视图的实际行映射（筛选中改过、已不满足条件的行也还在视图里，
        文件里同样不隐藏）；其余 sheet 的可见行在保存线程里按条件现算。
        """
        state = {}
        for key, filters in self._filters_snapshot().items():
            name = key if self.sheet_names else "Sheet1"
            if name in order:
                state[name] = {"filters": filters, "visible": None}
        current = self.current_sheet if self.sheet_names else "Sheet1"
        if current in state and self.original_df is not None and self._filtered_idx_map is not None:
            state[current]["visible"] = self._orig_positions()
        return state

    def _restore_saved_filters(self, file_filters=None):
        """打开文件后恢复筛选：当前 sheet 立即应用，其余 sheet 切过去时应用。

        file_filters 是 xlsx 文件里自带的筛选（AutoFilter / 精确副本，见 xlsx_filters），
        有就以文件为准——它随文件走、也反映别人在 Excel 里改过的筛选；
        文件里没有任何筛选信息时才用本机侧车配置（CSV，或旧版只记在本机的 xlsx）。
        """
        from_file = file_filters is not None
        saved = file_filters if from_file else _file_config_entry(self.current_file).get("filters")
        if not isinstance(saved, dict):
            return
        current_key = self.current_sheet or self._SINGLE_SHEET_KEY
        for name, filters in saved.items():
            filters = self._valid_saved_filters(filters)
            if not filters or name == current_key:
                continue
            if name in self.sheet_names:
                self.sheet_filters[name] = {"filters": filters, "original_df": None}
        filters = self._valid_saved_filters(saved.get(current_key))
        if not filters:
            return
        filters, dropped = self._prune_missing_filter_columns(filters, self.model.df)
        if not filters:
            self._save_file_config()   # 条件全部失效：顺手把配置里的旧条件清掉
            return
        self.active_filters = filters
        self._reapply_filters()
        key = self.current_sheet or self._SINGLE_SHEET_KEY
        if from_file:
            # 文件里本来就是这个筛选：保存时不改写它（Excel 里设的颜色筛选等应用表达不了，
            # 改写会丢）
            self._filters_touched.discard(key)
        elif not _is_text_format(self.current_file):
            # 旧版只记在本机的 xlsx 筛选：下次保存时写进文件（不算修改文档）
            self._filters_touched.add(key)
        message = tr("已恢复上次的 {} 个筛选条件，筛选后 {} 行").format(
            len(filters), len(self.model.df))
        if dropped:
            message += tr("；{} 个条件引用的列已不存在，已忽略").format(dropped)
        self.update_statusbar(message)

    def _save_file_config(self):
        import json
        if not self.current_file:
            return
        try:
            cfg = {}
            if os.path.exists(FILE_CONFIG_PATH):
                with open(FILE_CONFIG_PATH, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
            cfg[os.path.abspath(self.current_file)] = {
                "image_columns": sorted(self.image_columns),
                "image_prefixes": dict(self.image_prefixes),
                "last_sheet": self.current_sheet,
                "filters": self._filters_snapshot()}
            os.makedirs(os.path.dirname(FILE_CONFIG_PATH), exist_ok=True)
            with open(FILE_CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except (OSError, ValueError) as e:
            print(f"保存文件配置失败: {e}")

    # ================= 背景颜色 =================

    def _set_selection_color(self, color_hex):
        cells = [(r - HEADER_ROWS, c)   # -1 = 表头行（同样支持着色）
                 for r, c in _iter_range_cells(
                     _selection_ranges(self.table.selectionModel()))]
        # 批量应用并记入撤销栈；筛选底账经 cellColorsChanged 信号统一同步
        if cells and self.model.apply_cell_colors(cells, color_hex):
            self._mark_modified()

    def _on_cell_colors_changed(self, changes):
        """背景色变化（含撤销/重做）时同步筛选期间的原始行坐标底账。"""
        if self._filtered_idx_map is None or self._orig_cell_colors is None:
            return
        for row, col, color_hex in changes:
            if 0 <= row < len(self._filtered_idx_map):
                key = (self._filtered_idx_map[row], col)
            elif row == -1:
                key = (-1, col)   # 表头行颜色不随筛选映射
            else:
                continue
            if color_hex:
                self._orig_cell_colors[key] = color_hex
            else:
                self._orig_cell_colors.pop(key, None)

    # ================= 右键菜单 =================

    def _add_row_actions(self, menu, view_row):
        """行相关动作：上/下插入、删除选中行、设为表头（表头行本身除外）。

        视图行 -> 数据行（-1）；表头行（视图 0）上两个插入都落到数据行 0。
        """
        data_row = max(0, view_row - HEADER_ROWS)
        below = data_row + (1 if view_row > 0 else 0)
        menu.addAction(tr("向上插入一行"), lambda: self.insert_row(data_row))
        menu.addAction(tr("向下插入一行"), lambda: self.insert_row(below))
        menu.addAction(tr("删除选中行"), self.delete_selected_rows)
        if view_row > 0:
            menu.addAction(tr("将此行设为表头"),
                           lambda: self.promote_row_to_header(view_row - 1))

    def _add_column_actions(self, menu, col, header_menu=False):
        """列相关动作。header_menu=True 是字母列头的右键菜单：筛选走列头箭头
        同一个弹层、删除只删这一列；单元格菜单则打开筛选对话框、删除选中列。"""
        colname = str(self.model.df.columns[col])
        if header_menu:
            filter_slot = lambda: self.open_column_filter(col)
        else:
            filter_slot = lambda: self.open_filter_dialog(preset_col=colname)
        menu.addAction(tr("筛选此列 ({})...").format(colname), filter_slot)
        menu.addAction(tr("升序排序"), lambda: self._sort_by(col, True))
        menu.addAction(tr("降序排序"), lambda: self._sort_by(col, False))
        menu.addSeparator()
        menu.addAction(tr("重命名列"), lambda: self._rename_column_at(col))
        menu.addAction(tr("向左插入一列"), lambda: self._insert_col_at(col))
        menu.addAction(tr("向右插入一列"), lambda: self._insert_col_at(col + 1))
        if header_menu:
            menu.addAction(tr("删除此列"), lambda: self._delete_col_at(col))
        else:
            menu.addAction(tr("删除选中列"), self.delete_selected_columns)

    def _add_image_actions(self, menu, colname, index=None):
        """图片列相关动作：设为/取消图片列、（有单元格时）查看图片、队列复制。"""
        is_image_col = colname in self.image_columns
        if is_image_col and index is not None:
            menu.addAction(tr("查看图片"), lambda: self._view_cell_image(index))
        if is_image_col:
            menu.addAction(tr("设置图片列前缀..."), lambda: self._configure_image_column(colname))
            menu.addAction(tr("取消图片列"), lambda: self._unset_image_column(colname))
        else:
            menu.addAction(tr("设为图片列"), lambda: self._configure_image_column(colname))
        menu.addAction(tr("图片队列复制..."), lambda: self._open_image_queue(
            colname if is_image_col else None))

    def _show_cell_menu(self, pos):
        index = self.table.indexAt(pos)
        menu = QMenu(self)
        if index.isValid():
            self._add_row_actions(menu, index.row())
            menu.addSeparator()
            self._add_column_actions(menu, index.column())
            menu.addSeparator()
        else:
            # 空白区域：支持直接在末尾追加行/列
            menu.addAction(tr("在末尾新增一列"),
                           lambda: self._insert_col_at(len(self.model.df.columns)))
            menu.addAction(tr("在末尾新增一行"),
                           lambda: self.insert_row(len(self.model.df)))
            menu.addSeparator()
        menu.addAction(tr("剪切"), self.cut_selection)
        menu.addAction(tr("复制"), lambda: self.copy_selection())
        menu.addAction(tr("不带列名复制"), lambda: self.copy_selection(with_headers=False))
        menu.addAction(tr("复制后转置"), self.copy_selection_transposed)
        menu.addAction(tr("粘贴"), self.paste_selection)
        if index.isValid():
            menu.addSeparator()
            self._add_image_actions(menu, str(self.model.df.columns[index.column()]), index)
            menu.addSeparator()
            color_menu = menu.addMenu(tr("设置背景颜色"))
            for label, color_hex in CELL_COLORS:
                color_menu.addAction(
                    tr(label), lambda checked=False, c=color_hex: self._set_selection_color(c))
            color_menu.addSeparator()
            color_menu.addAction(tr("清除颜色"), lambda: self._set_selection_color(None))
        if self.current_file:
            menu.addSeparator()
            menu.addAction(tr("打开所在文件夹"), self._open_file_folder)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _view_cell_image(self, index):
        if index.row() == 0:
            return  # 表头行没有图片
        raw = str(self.model.df.iat[index.row() - HEADER_ROWS, index.column()]).strip()
        if not raw or raw.lower() in ("nan", "none"):
            return
        colname = str(self.model.df.columns[index.column()])
        prefix = self.image_prefixes.get(colname, "")
        path = resolve_media_path(raw, self._base_image_dir(), prefix)
        if path:
            self.open_image_viewer(path, colname=colname)
        else:
            path = resolve_media_path(raw, self._base_image_dir(), prefix, must_exist=False)
            QMessageBox.warning(self, tr("查看图片"), tr("图片不存在:\n{}").format(path))

    def copy_selection_transposed(self):
        ranges = _selection_ranges(self.table.selectionModel())
        if not ranges:
            return
        df = self.model.df
        # 视图行 -> 数据行；表头行由列名行独立提供，选中它不再重复
        rows = [r - HEADER_ROWS for r in
                _rows_in_ranges(ranges, min_row=HEADER_ROWS, max_row=len(df))]
        cols = _cols_in_ranges(ranges, max_col=len(df.columns) - 1)
        if not cols:
            return
        matrix = [[str(df.columns[c]) for c in cols]]
        matrix.extend(["" if pd.isna(df.iat[r, c]) else str(df.iat[r, c]) for c in cols]
                      for r in rows)
        transposed = list(zip(*matrix))
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter="\t", quotechar='"',
                            quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
        writer.writerows(transposed)
        QApplication.clipboard().setText(buf.getvalue().rstrip("\n"))
        # 转置后行列互换，公式偏移模型不适用，粘贴按值处理
        self._formula_clipboard = None
        self.update_statusbar(tr("已转置复制 {} 行 × {} 列").format(len(rows), len(cols)))

    def _insert_col_at(self, pos, name=None):
        """插入列。筛选状态下也允许：列与行筛选无关，同步给 original_df 即可。"""
        self.model.insert_column(pos, name)
        self._sync_original_columns(insert_pos=pos,
                                    name=self.model.df.columns[pos])
        self._after_structure_change()

    def move_columns(self, cols, gap):
        """拖动列头：把 cols 整体移到间隙 gap（原第 gap 列之前）。

        列宽跟着列走；筛选中同步 original_df 与原坐标底账（筛选条件按列名记，不受影响）。
        """
        header = self.table.horizontalHeader()
        widths = [header.sectionSize(i) for i in range(header.count())]
        order = self.model.move_columns(cols, gap)
        if order is None:
            return
        new_pos = {old: new for new, old in enumerate(order)}
        if self.original_df is not None:
            self.original_df = self.original_df.iloc[:, order]
            self._remap_original_ledgers(col_map=lambda c: new_pos.get(c, c))
        for new, old in enumerate(order):
            if old < len(widths):
                header.resizeSection(new, widths[old])
        self._rebuild_filter_bar()     # 漏斗标记跟着列位置变
        self._after_structure_change()
        # 选中移动后的列，方便连续拖动
        first, last = new_pos[min(cols)], new_pos[max(cols)]
        m = self.model
        self.table.selectionModel().select(
            QItemSelection(m.index(0, first), m.index(m.rowCount() - 1, last)),
            QItemSelectionModel.SelectionFlag.ClearAndSelect
            | QItemSelectionModel.SelectionFlag.Columns)
        self.table.selectionModel().setCurrentIndex(
            m.index(0, first), QItemSelectionModel.SelectionFlag.NoUpdate)
        self.update_statusbar(tr("已移动 {} 列").format(len(cols)))

    def _show_col_menu(self, pos):
        col = self.table.horizontalHeader().logicalIndexAt(pos)
        if col < 0:
            # 列头右侧空白区域：支持在末尾追加列
            menu = QMenu(self)
            menu.addAction(tr("在末尾新增一列"),
                           lambda: self._insert_col_at(len(self.model.df.columns)))
            menu.exec(self.table.horizontalHeader().mapToGlobal(pos))
            return
        menu = QMenu(self)
        self._add_column_actions(menu, col, header_menu=True)
        menu.addSeparator()
        self._add_image_actions(menu, str(self.model.df.columns[col]))
        menu.exec(self.table.horizontalHeader().mapToGlobal(pos))

    def _delete_col_at(self, col):
        colname = str(self.model.df.columns[col])
        ret = QMessageBox.question(self, tr("删除列"), tr("确定删除列 '{}'？").format(colname))
        if ret == QMessageBox.StandardButton.Yes:
            self._remove_columns([col])

    def _show_row_menu(self, pos):
        row = self.table.verticalHeader().logicalIndexAt(pos)
        if row < 0:
            return
        menu = QMenu(self)
        self._add_row_actions(menu, row)
        menu.exec(self.table.verticalHeader().mapToGlobal(pos))

    @staticmethod
    def _detect_header_candidate(df):
        """整文件原样载入（列名是位置字母）时，找出更像表头的行号。

        表头行通常是首个非空单元格数达到全表最大的行；仅当它前面的行都
        明显更窄（≤ 一半）时才提示，避免误报。返回 0 基数据行号；
        不适用（正常带表头的文件等）返回 -1。
        """
        if df.empty or len(df) < 3:
            return -1
        letters = [_col_letter(i) for i in range(len(df.columns))]
        if [str(c) for c in df.columns] != letters:
            return -1
        widths = df.notna().sum(axis=1).tolist()
        target = max(widths)
        if target < 2:
            return -1
        idx = next((i for i, w in enumerate(widths) if w == target), 0)
        if idx > 0 and all(w <= target / 2 for w in widths[:idx]):
            return idx
        return -1

    def _offer_header_promotion(self):
        """检测到疑似表头行时提示用户（用户拒绝则保持原样，绝不静默删行）。"""
        idx = self._detect_header_candidate(self.model.df)
        if idx >= 0:
            self.promote_row_to_header(idx)   # 内部弹确认对话框

    def promote_row_to_header(self, data_row):
        """把数据行提升为表头（真实表头不在首行的文件，如带元数据前言的导出）。"""
        if not self._require_no_filter():
            return
        message = tr("将第 {} 行设为表头？").format(data_row + 2)
        if data_row > 0:
            message += tr("其上方的 {} 行将被删除。").format(data_row)
        ret = QMessageBox.question(self, tr("设为表头"), message)
        if ret != QMessageBox.StandardButton.Yes:
            return
        if self.model.promote_row_to_header(data_row):
            self._mark_modified()
            self.update_statusbar(tr("已将该行设为表头"))

    def _open_file_folder(self):
        if not self.current_file:
            return
        import platform
        import subprocess
        system = platform.system()
        if system == "Darwin":
            subprocess.Popen(["open", "-R", self.current_file])
        elif system == "Windows":
            subprocess.Popen(["explorer", "/select,", self.current_file])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(self.current_file)])

    # ================= 缩放 =================

    def zoom_in(self):
        self._zoom = min(2.0, self._zoom + 0.1)
        self._apply_zoom()

    def zoom_out(self):
        self._zoom = max(0.5, self._zoom - 0.1)
        self._apply_zoom()

    def zoom_reset(self):
        self._zoom = 1.0
        self._apply_zoom()

    def _apply_zoom(self):
        font = self.table.font()
        font.setPointSizeF(self._base_font_size * self._zoom)
        self.table.setFont(font)
        self._cell_delegate.clear_cache()  # 字号变化后截断缓存全部失效
        # A stylesheet's header padding otherwise clamps compact rows to the
        # previous style's minimum. Keep enough room for the actual scaled font.
        self.table.verticalHeader().setMinimumSectionSize(QFontMetrics(font).height() + 2)
        self.table.verticalHeader().setDefaultSectionSize(
            int(self._base_row_height * self._zoom * getattr(self, '_appearance_density', 1.0)))
        self.update_statusbar(tr("缩放: {}%").format(int(self._zoom * 100)))

    def refit_columns(self):
        self.table.resizeColumnsToContents()
        header = self.table.horizontalHeader()
        for i in range(header.count()):
            if header.sectionSize(i) > 400:
                header.resizeSection(i, 400)

    # ================= 拖拽 =================

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = []
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if path.lower().endswith(_OPENABLE_EXTS):
                event.acceptProposedAction()
                # 加载带模态进度框（嵌套事件循环），不能在拖放事件处理中直接跑：
                # 让拖放先结束，下一轮事件循环再加载
                paths.append(path)
        if paths:
            QTimer.singleShot(0, lambda: self._open_dropped_files(paths))
            return
        QMessageBox.information(self, tr("拖拽打开"), tr("仅支持 Excel / CSV 文件"))

    def _open_dropped_files(self, paths):
        for path in paths:
            self.load_file(path)

    # ================= 关闭 =================

    def _close_document_analysis(self):
        analysis = self._analysis_win
        return analysis is None or not analysis.isVisible() or analysis.close()

    def closeEvent(self, event):
        if self._flush_preview() is False:
            event.ignore()
            return
        if not self._close_document_analysis():
            event.ignore()
            return
        if self._check_save_before_discard():
            self.formula_workbench.shutdown()
            self._save_recent()
            self._save_file_config()   # 记住最后停留的 sheet / 图片列
            self._settings.setValue("window/geometry", self.saveGeometry())
            self._settings.setValue("window/state", self.saveState())
            # 下载/检查线程还在跑时随窗口一起销毁，Qt 会 abort
            manager = getattr(self, "_update_manager", None)
            if manager is not None:
                manager.shutdown()
            for panel in self._image_panels.values():
                panel.shutdown()
            self._auto_save_timer.stop()
            self._update_check_timer.stop()
            self._initial_load_timer.stop()
            self._release_excel_file()
            for viewer in self._image_viewers:
                viewer.close()
            if self._image_queue_win is not None:
                self._image_queue_win.close()
            if self.window_manager:
                self.window_manager.unregister(self)
            event.accept()
        else:
            event.ignore()
