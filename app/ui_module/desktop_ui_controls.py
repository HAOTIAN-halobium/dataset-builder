"""Shared device-free Qt presentation controls for Desktop.

The helpers in this module own presentation geometry only.  They do not import
runtime controllers, scientific configuration, hardware factories or COMPONENTs.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, cast

from PySide6 import QtCore, QtGui, QtWidgets


class SemanticSplitterHandle(QtWidgets.QSplitterHandle):
    """Paint one stable-hit, thin-visual splitter handle from shell tokens."""

    def __init__(
        self,
        orientation: QtCore.Qt.Orientation,
        parent: QtWidgets.QSplitter,
    ) -> None:
        super().__init__(orientation, parent)
        self._hovered = False
        self._pressed = False
        self.setMouseTracking(True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)

    @property
    def visual_line_thickness(self) -> int:
        return 8 if self._hovered or self._pressed or self.hasFocus() else 4

    def _colour(self) -> QtGui.QColor:
        owner = cast(Any, self.splitter())
        theme = getattr(owner, "semantic_theme", None)
        if theme is None:
            return QtGui.QColor("#718090")
        if self._pressed or self.hasFocus():
            return QtGui.QColor(theme.focus)
        if self._hovered:
            return QtGui.QColor(theme.border_strong)
        return QtGui.QColor(theme.border)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        del event
        owner = cast(Any, self.splitter())
        theme = getattr(owner, "semantic_theme", None)
        track = QtGui.QColor(
            getattr(theme, "workspace", "#eef1f4")
        )
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), track)
        thickness = self.visual_line_thickness
        if self.orientation() == QtCore.Qt.Orientation.Horizontal:
            offset = (self.width() - thickness) // 2
            line = QtCore.QRect(offset, 0, thickness, self.height())
        else:
            offset = (self.height() - thickness) // 2
            line = QtCore.QRect(0, offset, self.width(), thickness)
        painter.fillRect(line, self._colour())
        painter.end()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        self._pressed = True
        self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def focusInEvent(self, event: QtGui.QFocusEvent) -> None:
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event: QtGui.QFocusEvent) -> None:
        self.update()
        super().focusOutEvent(event)


class SemanticThemeSplitter(QtWidgets.QSplitter):
    """Shell splitter that never falls back to a native white/dither grip."""

    def __init__(
        self,
        orientation: QtCore.Qt.Orientation,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(orientation, parent)
        self.semantic_theme: Any | None = None
        self.setHandleWidth(12)

    def createHandle(self) -> QtWidgets.QSplitterHandle:
        return SemanticSplitterHandle(self.orientation(), self)

    def set_theme(self, theme: Any) -> None:
        self.semantic_theme = theme
        for index in range(1, self.count()):
            self.handle(index).update()


class AtomicTextField(QtWidgets.QLineEdit):
    """Single-line atomic value with complete selectable overflow truth."""

    def __init__(
        self,
        text: str = "",
        *,
        read_only: bool = False,
        accessible_name: str = "",
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(str(text), parent)
        self._context_detail = ""
        self.setObjectName("atomicTextField")
        self.setProperty("atomicTextField", True)
        self.setReadOnly(read_only)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self._height_timer = QtCore.QTimer(self)
        self._height_timer.setSingleShot(True)
        self._height_timer.timeout.connect(self._sync_control_height)
        if accessible_name:
            self.setAccessibleName(accessible_name)
        self.textChanged.connect(self._sync_complete_truth)
        self._sync_complete_truth()
        self._sync_control_height()

    def setPlaceholderText(self, text: str) -> None:
        super().setPlaceholderText(text)
        self._sync_complete_truth()

    def _complete_truth(self) -> str:
        return self.text() or self.placeholderText()

    def setContextDetail(self, detail: str) -> None:
        self._context_detail = str(detail).strip()
        self._sync_complete_truth()

    @QtCore.Slot(str)
    def _sync_complete_truth(self, _text: str = "") -> None:
        truth = self._complete_truth()
        tooltip = truth
        if truth and self._context_detail:
            tooltip = f"{truth}\n{self._context_detail}"
        elif self._context_detail:
            tooltip = self._context_detail
        self.setToolTip(tooltip)
        self.setAccessibleDescription(truth)

    def _sync_control_height(self) -> None:
        self.ensurePolished()
        self.setMinimumHeight(self.sizeHint().height())
        self.updateGeometry()

    def focusOutEvent(self, event: QtGui.QFocusEvent) -> None:
        super().focusOutEvent(event)
        if self.isReadOnly():
            self.deselect()
            self.setCursorPosition(0)

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() in {
            QtCore.QEvent.Type.FontChange,
            QtCore.QEvent.Type.StyleChange,
        }:
            timer = getattr(self, "_height_timer", None)
            if timer is not None:
                timer.start(0)


class FormLabelColumnController(QtCore.QObject):
    """Keep related forms on one measured label column as fonts change."""

    def __init__(self, host: QtWidgets.QWidget, forms: Sequence[QtWidgets.QFormLayout]) -> None:
        super().__init__(host)
        self.labels = [
            form.itemAt(row, QtWidgets.QFormLayout.ItemRole.LabelRole).widget()
            for form in forms for row in range(form.rowCount())
        ]
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.apply)
        for label in self.labels:
            label.installEventFilter(self)
        self._timer.start(0)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if event.type() in {QtCore.QEvent.Type.FontChange, QtCore.QEvent.Type.StyleChange}:
            self._timer.start(0)
        return super().eventFilter(watched, event)

    def apply(self) -> None:
        width = max(label.fontMetrics().horizontalAdvance(label.text()) for label in self.labels)
        for label in self.labels:
            label.setFixedWidth(width)


class ContentWidthController(QtCore.QObject):
    """Cap a short field by expected content, following font/style changes.

    This is a maximum, not a fixed width or an input length limit. Comboboxes
    reserve room for every option so selecting an item never changes width.
    """

    def __init__(
        self,
        field: QtWidgets.QLineEdit | QtWidgets.QComboBox,
        *,
        characters: int,
    ) -> None:
        super().__init__(field)
        self.field = field
        self.characters = characters
        field.setProperty("contentSizedField", True)
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.apply)
        if isinstance(field, QtWidgets.QComboBox):
            field.setSizeAdjustPolicy(
                QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            field.setMinimumContentsLength(1)
        field.installEventFilter(self)
        self._timer.start(0)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if watched is self.field and event.type() in {
            QtCore.QEvent.Type.Show,
            QtCore.QEvent.Type.FontChange,
            QtCore.QEvent.Type.StyleChange,
        }:
            self._timer.start(0)
        return super().eventFilter(watched, event)

    def apply(self) -> None:
        field = self.field
        field.ensurePolished()
        metrics = field.fontMetrics()
        text_width = metrics.horizontalAdvance("0" * self.characters)
        if isinstance(field, QtWidgets.QComboBox):
            text_width = max([text_width] + [
                metrics.horizontalAdvance(field.itemText(i))
                for i in range(field.count())
            ])
            option = QtWidgets.QStyleOptionComboBox()
            option.initFrom(field)
            content_type = QtWidgets.QStyle.ContentsType.CT_ComboBox
        else:
            option = QtWidgets.QStyleOptionFrame()
            option.initFrom(field)
            content_type = QtWidgets.QStyle.ContentsType.CT_LineEdit
        size = field.style().sizeFromContents(
            content_type, option, QtCore.QSize(text_width, metrics.height()), field
        )
        field.setMaximumWidth(size.width())


class ResponsiveFormController(QtCore.QObject):
    """Switch one QFormLayout between measured two-column and stacked rows."""

    def __init__(
        self,
        host: QtWidgets.QWidget,
        form: QtWidgets.QFormLayout,
        *,
        minimum_field_characters: int = 18,
    ) -> None:
        super().__init__(host)
        self.host = host
        self.form = form
        self.minimum_field_characters = max(8, int(minimum_field_characters))
        self.stacked = False
        host.installEventFilter(self)
        self.schedule()

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if watched is self.host and event.type() in {
            QtCore.QEvent.Type.Show,
            QtCore.QEvent.Type.Resize,
            QtCore.QEvent.Type.FontChange,
            QtCore.QEvent.Type.StyleChange,
            QtCore.QEvent.Type.LayoutRequest,
        }:
            self.schedule()
        return super().eventFilter(watched, event)

    @QtCore.Slot()
    def schedule(self) -> None:
        QtCore.QTimer.singleShot(0, self.apply)

    def _label_width(self) -> int:
        widths: list[int] = []
        for row in range(self.form.rowCount()):
            item = self.form.itemAt(row, QtWidgets.QFormLayout.ItemRole.LabelRole)
            if item is None:
                continue
            widget = item.widget()
            if widget is not None:
                widths.append(max(widget.sizeHint().width(), widget.minimumSizeHint().width()))
        return max(widths, default=0)

    def _field_width(self) -> int:
        metric_floor = self.host.fontMetrics().horizontalAdvance(
            "0" * self.minimum_field_characters
        )
        widths = [metric_floor]
        for row in range(self.form.rowCount()):
            item = self.form.itemAt(row, QtWidgets.QFormLayout.ItemRole.FieldRole)
            if item is None:
                continue
            widget = item.widget()
            if widget is not None:
                widths.append(max(widget.minimumSizeHint().width(), widget.minimumWidth()))
        return max(widths)

    @QtCore.Slot()
    def apply(self) -> None:
        try:
            available = self.host.contentsRect().width()
        except RuntimeError:
            return
        margins = self.form.contentsMargins()
        spacing = max(0, self.form.horizontalSpacing())
        required = (
            margins.left()
            + margins.right()
            + self._label_width()
            + spacing
            + self._field_width()
        )
        stacked = available > 0 and available < required
        policy = (
            QtWidgets.QFormLayout.RowWrapPolicy.WrapAllRows
            if stacked
            else QtWidgets.QFormLayout.RowWrapPolicy.DontWrapRows
        )
        if self.form.rowWrapPolicy() != policy:
            self.form.setRowWrapPolicy(policy)
            self.form.invalidate()
            self.host.updateGeometry()
        self.stacked = stacked


class DirectNumericInput(QtWidgets.QWidget):
    """Direct validated numeric text with a separately painted unit label."""

    valueChanged = QtCore.Signal(float)

    def __init__(
        self,
        *,
        minimum: float = 0.0,
        maximum: float = 100.0,
        decimals: int = 2,
        value: float | None = None,
        unit: str = "",
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("directNumericInput")
        self.setProperty("directNumericInput", True)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self._height_timer = QtCore.QTimer(self)
        self._height_timer.setSingleShot(True)
        self._height_timer.timeout.connect(self._sync_control_height)
        self._minimum = float(minimum)
        self._maximum = float(maximum)
        self._decimals = int(decimals)
        self._special_value_text = ""
        self._last_value = self._minimum

        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.editor = QtWidgets.QLineEdit(self)
        self.editor.setObjectName("typedInput")
        self.editor.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self.unit_label = QtWidgets.QLabel(unit.strip(), self)
        self.unit_label.setObjectName("inputUnit")
        self.unit_label.setVisible(bool(unit.strip()))
        layout.addWidget(self.editor, 1)
        layout.addWidget(self.unit_label)
        self._validator = QtGui.QDoubleValidator(self)
        self._validator.setNotation(QtGui.QDoubleValidator.Notation.StandardNotation)
        self.editor.setValidator(self._validator)
        self._sync_validator()
        self.editor.textChanged.connect(self._on_text_changed)
        self.editor.editingFinished.connect(self._commit_text)
        self.setValue(self._minimum if value is None else value)
        self._sync_control_height()

    def _sync_control_height(self) -> None:
        layout = self.layout()
        if layout is not None:
            layout.activate()
        required = max(
            self.editor.sizeHint().height(),
            self.unit_label.sizeHint().height(),
        )
        self.setMinimumHeight(required)
        self.updateGeometry()

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() in {
            QtCore.QEvent.Type.FontChange,
            QtCore.QEvent.Type.StyleChange,
        }:
            timer = getattr(self, "_height_timer", None)
            if timer is not None:
                timer.start(0)

    def _sync_validator(self) -> None:
        self._validator.setBottom(self._minimum)
        self._validator.setTop(self._maximum)
        self._validator.setDecimals(self._decimals)

    def _format(self, value: float) -> str:
        rendered = f"{float(value):.{self._decimals}f}"
        return rendered.rstrip("0").rstrip(".") if "." in rendered else rendered

    def _parsed(self) -> float | None:
        text = self.editor.text().strip()
        if not text:
            return self._minimum if self._special_value_text else None
        try:
            value = float(text)
        except ValueError:
            return None
        if not self._minimum <= value <= self._maximum:
            return None
        return value

    def _set_state(self, valid: bool) -> None:
        state = "valid" if valid else "error"
        if self.property("inputState") == state:
            return
        self.setProperty("inputState", state)
        self.editor.setProperty("inputState", state)
        self.style().unpolish(self)
        self.style().polish(self)
        self.editor.style().unpolish(self.editor)
        self.editor.style().polish(self.editor)

    @QtCore.Slot(str)
    def _on_text_changed(self, _text: str) -> None:
        parsed = self._parsed()
        self._set_state(parsed is not None)
        if parsed is not None and parsed != self._last_value:
            self._last_value = parsed
            self.valueChanged.emit(parsed)

    @QtCore.Slot()
    def _commit_text(self) -> None:
        parsed = self._parsed()
        if parsed is None:
            self._set_state(False)
            return
        self.editor.setText(
            "" if self._special_value_text and parsed == self._minimum else self._format(parsed)
        )
        self._set_state(True)

    def value(self) -> float:
        parsed = self._parsed()
        return self._last_value if parsed is None else parsed

    def setValue(self, value: float) -> None:
        bounded = min(self._maximum, max(self._minimum, float(value)))
        changed = bounded != self._last_value
        self._last_value = bounded
        self.editor.setText(
            ""
            if self._special_value_text and bounded == self._minimum
            else self._format(bounded)
        )
        self._set_state(True)
        if changed:
            self.valueChanged.emit(bounded)

    def setRange(self, minimum: float, maximum: float) -> None:
        if float(maximum) < float(minimum):
            raise ValueError("numeric input maximum must be >= minimum")
        self._minimum = float(minimum)
        self._maximum = float(maximum)
        self._sync_validator()
        self.setValue(self._last_value)

    def setDecimals(self, decimals: int) -> None:
        self._decimals = max(0, int(decimals))
        self._sync_validator()
        self.setValue(self._last_value)

    def setSuffix(self, suffix: str) -> None:
        unit = suffix.strip()
        self.unit_label.setText(unit)
        self.unit_label.setVisible(bool(unit))

    def setSpecialValueText(self, text: str) -> None:
        self._special_value_text = str(text)
        self.editor.setPlaceholderText(self._special_value_text)
        self.setValue(self._last_value)

    def setPlaceholderText(self, text: str) -> None:
        self.editor.setPlaceholderText(text)

    def text(self) -> str:
        return self.editor.text()

    def setText(self, text: str) -> None:
        self.editor.setText(str(text))

    def hasAcceptableInput(self) -> bool:
        return self._parsed() is not None

    def setReadOnly(self, read_only: bool) -> None:
        self.editor.setReadOnly(read_only)

    def setAccessibleName(self, name: str) -> None:
        super().setAccessibleName(name)
        self.editor.setAccessibleName(name)


class FiniteIntCombo(QtWidgets.QComboBox):
    """Finite integer selector with the small compatibility API old callers use."""

    valueChanged = QtCore.Signal(int)

    def __init__(
        self,
        values: Iterable[int] = (),
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("typedInput")
        self.currentIndexChanged.connect(self._emit_value)
        self.setValues(values)

    @QtCore.Slot(int)
    def _emit_value(self, _index: int) -> None:
        if self.currentData() is not None:
            self.valueChanged.emit(int(self.currentData()))

    def setValues(self, values: Iterable[int]) -> None:
        previous = self.currentData()
        blocker = QtCore.QSignalBlocker(self)
        self.clear()
        for value in values:
            integer = int(value)
            self.addItem(str(integer), integer)
        del blocker
        if previous is not None:
            self.setValue(int(previous))

    def setRange(self, minimum: int, maximum: int) -> None:
        self.setValues(range(int(minimum), int(maximum) + 1))

    def value(self) -> int:
        data = self.currentData()
        return int(data) if data is not None else 0

    def setValue(self, value: int) -> None:
        index = self.findData(int(value))
        if index >= 0:
            self.setCurrentIndex(index)


class CollapsibleSection(QtWidgets.QWidget):
    """Compact disclosure group whose header remains visible while collapsed."""

    def __init__(
        self,
        title: str,
        *,
        expanded: bool = True,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        self.toggle = QtWidgets.QToolButton(self)
        self.toggle.setObjectName("sectionDisclosure")
        self.toggle.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.setCheckable(True)
        self.toggle.setChecked(expanded)
        self.toggle.setText(title)
        self.toggle.setArrowType(
            QtCore.Qt.ArrowType.DownArrow if expanded else QtCore.Qt.ArrowType.RightArrow
        )
        self.content = QtWidgets.QWidget(self)
        self.content_layout = QtWidgets.QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(8, 0, 2, 6)
        self.content_layout.setSpacing(6)
        self.content.setVisible(expanded)
        layout.addWidget(self.toggle)
        layout.addWidget(self.content)
        self.toggle.toggled.connect(self.set_expanded)

    @QtCore.Slot(bool)
    def set_expanded(self, expanded: bool) -> None:
        self.toggle.setChecked(expanded)
        self.toggle.setArrowType(
            QtCore.Qt.ArrowType.DownArrow
            if expanded
            else QtCore.Qt.ArrowType.RightArrow
        )
        self.content.setVisible(expanded)

    def set_summary(self, title: str, complete: int, required: int) -> None:
        self.toggle.setText(f"{title}  {int(complete)}/{int(required)}")


ColumnKind = Literal["compact", "content", "elastic", "detail"]


@dataclass(frozen=True)
class ResponsiveColumn:
    kind: ColumnKind = "content"
    minimum: int = 0
    maximum: int = 360
    weight: int = 1
    representative: tuple[str, ...] = ()


class ResponsiveTableController(QtCore.QObject):
    """Compute readable defaults while preserving session-owned manual widths."""

    def __init__(
        self,
        view: QtWidgets.QTableView | QtWidgets.QTreeView,
        columns: Sequence[ResponsiveColumn],
    ) -> None:
        super().__init__(view)
        self.view = view
        self.columns = tuple(columns)
        self._applying = False
        self._header_pressed = False
        # One model update emits many cell/layout signals. Coalesce them into
        # one measurement; unbounded singleShot callbacks starve the Live loop.
        self._resize_timer = QtCore.QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.timeout.connect(self._apply_scheduled)
        self._overrides: dict[int, int] = {}
        self._header_minima: dict[int, int] = {}
        self._font_height = max(1, view.fontMetrics().height())
        header = view.header() if isinstance(view, QtWidgets.QTreeView) else view.horizontalHeader()
        self.header = header
        header.setSectionsMovable(False)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(24)
        for column in range(len(self.columns)):
            header.setSectionResizeMode(column, QtWidgets.QHeaderView.ResizeMode.Interactive)
        header.sectionPressed.connect(self._begin_manual_resize)
        header.sectionResized.connect(self._section_resized)
        header.installEventFilter(self)
        view.installEventFilter(self)
        view.viewport().installEventFilter(self)
        model = view.model()
        if model is not None:
            model.modelReset.connect(self.schedule)
            model.rowsInserted.connect(self.schedule)
            model.rowsRemoved.connect(self.schedule)
            model.dataChanged.connect(self.schedule)
        view.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.schedule()

    @QtCore.Slot(int)
    def _begin_manual_resize(self, _section: int) -> None:
        self._header_pressed = True

    @QtCore.Slot(int, int, int)
    def _section_resized(self, section: int, _old: int, new: int) -> None:
        if self._applying or not self._header_pressed:
            return
        minimum = self._header_minima.get(section, 24)
        self._overrides[section] = max(minimum, int(new))
        if new < minimum:
            self._applying = True
            self.header.resizeSection(section, minimum)
            self._applying = False

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if watched is self.header and event.type() == QtCore.QEvent.Type.MouseButtonRelease:
            self._header_pressed = False
        if event.type() in (
            QtCore.QEvent.Type.Show,
            QtCore.QEvent.Type.Resize,
            QtCore.QEvent.Type.FontChange,
            QtCore.QEvent.Type.LayoutRequest,
        ):
            if event.type() == QtCore.QEvent.Type.FontChange:
                current = max(1, self.view.fontMetrics().height())
                ratio = current / self._font_height
                self._overrides = {
                    column: round(width * ratio)
                    for column, width in self._overrides.items()
                }
                self._font_height = current
            self.schedule()
        return super().eventFilter(watched, event)

    @QtCore.Slot()
    def schedule(self, *_args: object) -> None:
        if not self._applying and not self._resize_timer.isActive():
            self._resize_timer.start(0)

    @QtCore.Slot()
    def _apply_scheduled(self) -> None:
        # Hidden routes need no live column measurements. Their Show event
        # schedules a fresh measurement using the current data and font.
        if self.view.isVisible():
            self.apply()

    def _header_text(self, column: int) -> str:
        model = self.view.model()
        if model is None:
            return ""
        value = model.headerData(
            column,
            QtCore.Qt.Orientation.Horizontal,
            QtCore.Qt.ItemDataRole.DisplayRole,
        )
        return "" if value is None else str(value)

    def _sample_texts(self, column: int, policy: ResponsiveColumn) -> tuple[str, ...]:
        model = self.view.model()
        values = list(policy.representative)
        if model is None:
            return tuple(values)
        for row in range(min(model.rowCount(), 80)):
            index = model.index(row, column)
            value = model.data(index, QtCore.Qt.ItemDataRole.DisplayRole)
            if value is not None:
                values.append(str(value))
        return tuple(values)

    def _measured_width(self, column: int, policy: ResponsiveColumn) -> tuple[int, int]:
        metrics = self.view.fontMetrics()
        header_metrics = self.header.fontMetrics()
        header_minimum = header_metrics.horizontalAdvance(self._header_text(column)) + 30
        self._header_minima[column] = max(36, header_minimum)
        content = max(
            (metrics.horizontalAdvance(line) for value in self._sample_texts(column, policy) for line in value.splitlines()),
            default=0,
        ) + 24
        minimum = max(self._header_minima[column], int(policy.minimum), 36)
        preferred = max(minimum, content)
        if policy.kind == "compact" or policy.kind == "content":
            preferred = min(preferred, max(minimum, int(policy.maximum)))
        return minimum, preferred

    @QtCore.Slot()
    def apply(self) -> None:
        if self._applying or not self.columns:
            return
        try:
            model = self.view.model()
        except RuntimeError:
            return
        if model is None:
            return
        self._applying = True
        try:
            measured = [self._measured_width(index, policy) for index, policy in enumerate(self.columns)]
            widths = [
                max(measured[index][0], self._overrides.get(index, measured[index][1]))
                for index in range(len(self.columns))
            ]
            scrollbar = self.view.verticalScrollBar()
            scrollbar_budget = scrollbar.sizeHint().width() if scrollbar.isVisible() else 0
            available = max(0, self.view.viewport().width() - scrollbar_budget)
            remaining = available - sum(widths)
            flexible = [
                index
                for index, policy in enumerate(self.columns)
                if policy.kind in ("elastic", "detail") and index not in self._overrides
            ]
            if remaining > 0 and flexible:
                total_weight = sum(max(1, self.columns[index].weight) for index in flexible)
                for index in flexible:
                    addition = remaining * max(1, self.columns[index].weight) // total_weight
                    widths[index] += addition
            for index, width in enumerate(widths):
                self.header.resizeSection(index, max(self._header_minima[index], int(width)))
        finally:
            self._applying = False

    @property
    def manual_overrides(self) -> dict[int, int]:
        return dict(self._overrides)


def install_responsive_columns(
    view: QtWidgets.QTableView | QtWidgets.QTreeView,
    columns: Sequence[ResponsiveColumn],
) -> ResponsiveTableController:
    controller = ResponsiveTableController(view, columns)
    cast(Any, view)._responsive_column_controller = controller
    return controller


def text_fits_widget(widget: QtWidgets.QWidget, text: str) -> bool:
    """Return whether a one-line label/control owns enough glyph width and height."""

    metrics = widget.fontMetrics()
    rectangle = widget.contentsRect()
    return rectangle.width() >= metrics.horizontalAdvance(text) and rectangle.height() >= metrics.height()


def physical_channel_identity_text(
    *,
    physical_index: int | None,
    display_name: str = "",
    channel_id: str = "",
    controller_id: str = "",
) -> tuple[str, str]:
    """Return compact and complete text for one admitted channel descriptor.

    The raw physical index is deliberately not renumbered.  The compact value
    is suitable for a combo/list row; the complete value is suitable for a
    tooltip or accessibility description and retains the whole identity tuple.
    """

    name = str(display_name or "").strip()
    descriptor_id = str(channel_id or "").strip()
    controller = str(controller_id or "").strip()
    physical = (
        "Physical NOT BOUND"
        if physical_index is None
        else f"Physical {int(physical_index)}"
    )
    compact = f"{name} · {physical}" if name else physical
    complete = " · ".join(
        (
            f"display_name={name or 'UNKNOWN'}",
            f"channel_id={descriptor_id or 'UNKNOWN'}",
            f"physical_index={physical_index if physical_index is not None else 'NOT BOUND'}",
            f"controller_id={controller or 'UNKNOWN'}",
        )
    )
    return compact, complete


__all__ = [
    "AtomicTextField",
    "ContentWidthController",
    "FormLabelColumnController",
    "CollapsibleSection",
    "DirectNumericInput",
    "FiniteIntCombo",
    "ResponsiveColumn",
    "ResponsiveFormController",
    "ResponsiveTableController",
    "SemanticSplitterHandle",
    "SemanticThemeSplitter",
    "install_responsive_columns",
    "physical_channel_identity_text",
    "text_fits_widget",
]
