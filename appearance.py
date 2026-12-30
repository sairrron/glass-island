"""Lazy, modeless preference editor. Only Save changes the active integrations."""
from dataclasses import replace
from PySide6.QtCore import Qt, Signal, QSignalBlocker
from PySide6.QtGui import QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDialog, QHBoxLayout,
                               QLabel, QMessageBox, QPushButton, QScrollArea, QSlider,
                               QTabWidget, QVBoxLayout, QWidget)
from preferences import FAVORITES, GESTURES, LIMITS, POSITIONS, THEMES, VIEWS, Options, Palette, ink
from drawing import dot, pen


class Choice(QComboBox):
    """Keep native keyboard/accessibility handling with a theme-aware arrow."""

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(pen(self.palette().buttonText().color(), 1.6))
        x, y = self.width()-17, self.height()//2
        p.drawLine(x-4, y-2, x, y+2)
        p.drawLine(x, y+2, x+4, y-2)
        p.end()


def style(t):
    return f"""
        QWidget {{font: 14px 'Segoe UI'; color: {t.fg.name()};}}
        QDialog#preferences, QWidget#page, QScrollArea, QTabWidget::pane {{
            background: {t.bg.name()}; border: none;}}
        QLabel#heading {{font: 600 22px 'Segoe UI';}}
        QLabel#hint {{color: {t.secondary.name()}; font-size: 13px;}}
        QLabel#value {{color: {t.accent.name()}; font-weight: 600;}}
        QTabBar::tab {{background: transparent; color: {t.secondary.name()};
            padding: 9px 15px; border-bottom: 2px solid {t.edge.name()};}}
        QTabBar::tab:selected {{color: {t.fg.name()}; border-color: {t.accent.name()};}}
        QComboBox, QPushButton {{background: {t.surface.name()}; padding: 7px 12px;
            border: 1px solid {t.edge.name()}; border-radius: 9px;}}
        QComboBox::drop-down {{border: none; width: 27px;}}
        QComboBox:focus, QComboBox:hover, QPushButton:hover, QPushButton:focus {{
            border-color: {t.accent.name()};}}
        QComboBox QAbstractItemView {{background: {t.surface.name()};
            selection-background-color: {t.accent.name()}; selection-color: {t.action_text.name()};}}
        QPushButton#save {{background: {t.accent.name()}; color: {t.action_text.name()};
            font-weight: 600;}}
        QPushButton:pressed {{background: {t.edge.name()};}}
        QPushButton:disabled {{color: {t.secondary.name()}; background: transparent; border: none;}}
        QSlider::groove:horizontal {{height: 5px; border-radius: 2px; background: {t.edge.name()};}}
        QSlider::sub-page:horizontal {{background: {t.accent.name()}; border-radius: 2px;}}
        QSlider::handle:horizontal {{background: {t.accent.name()}; margin: -5px 0;
            width: 15px; border-radius: 7px;}}
        QCheckBox {{spacing: 9px; padding: 2px 0;}}
        QCheckBox::indicator {{width: 16px; height: 16px; border: 1px solid {t.secondary.name()};
            background: {t.surface.name()}; border-radius: 5px;}}
        QCheckBox::indicator:checked {{background: {t.accent.name()}; border: 3px solid {t.edge.name()};
            width: 12px; height: 12px;}}
        QCheckBox:focus {{color: {t.accent.name()};}}
        QScrollBar:vertical {{background: {t.bg.name()}; width: 9px;}}
        QScrollBar::handle:vertical {{background: {t.edge.name()}; border-radius: 4px; min-height: 28px;}}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{height: 0px;}}
    """


class Settings(QDialog):
    preview = Signal(object)

    def __init__(self, options, status, parent=None, storage=None):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle("Glass Island")
        self.setObjectName("preferences")
        self.storage = storage
        self.options = self.original = options
        self.controls = {}
        self.readouts = {}
        self.diagnostics = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 15, 20, 19)
        root.setSpacing(13)
        head = QHBoxLayout()
        title = QLabel("Островок")
        title.setObjectName("heading")
        head.addWidget(title)
        head.addStretch()
        label = QLabel("Предпросмотр включён")
        label.setObjectName("hint")
        head.addWidget(label)
        root.addLayout(head)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs)
        self.page("Оформление")
        self.combo("theme", "Тема", {k: v[0] for k, v in THEMES.items()})
        themes = self.controls["theme"]
        for i, key in enumerate(THEMES):
            token = Palette(replace(options, theme=key))
            mark = QPixmap(24, 24)
            mark.fill(Qt.GlobalColor.transparent)
            p = QPainter(mark)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            dot(p, 12, 12, 11, token.edge)
            dot(p, 12, 12, 10, token.bg)
            dot(p, 12, 12, 5, token.accent)
            p.end()
            themes.setItemIcon(i, QIcon(mark))
        self.swatches = {}
        line = QHBoxLayout()
        for k, name in (("base", "Фон"), ("accent", "Акцент")):
            btn = QPushButton()
            btn.setAccessibleName(name)
            btn.clicked.connect(lambda _checked=False, key=k: self.pick_color(key))
            line.addWidget(btn)
            self.swatches[k] = btn
        self.body.addLayout(line)
        self.slider("scale", "Размер", "%")
        self.slider("opacity", "Непрозрачность", "%")
        self.slider("radius", "Скругление", " пкс")
        self.combo("position", "Положение", dict(enumerate(POSITIONS)))
        self.slider("margin", "Отступ от края", " пкс")
        self.check("glow", "Мягкий блик")
        self.check("mini", "Мини-часы поверх приложений")
        self.check("battery", "Заряд батареи, если доступен")
        self.hint("Системная тема следует за оформлением Windows. Для читаемости островок корректирует контраст текста и акцента.")
        self.page("Виды")
        self.combo("favorite", "На часах", FAVORITES)
        self.hint("Выберите действие для большой кнопки под часами. Если оно недоступно, здесь появится плеер или список событий.")
        self.body.addWidget(QLabel("Порядок переключения колесом"))
        self.order_rows = []
        for i in range(len(VIEWS)):
            row = QHBoxLayout()
            view = QLabel()
            row.addWidget(view, 1)
            controls = []
            for caption, step in (("Выше", -1), ("Ниже", 1)):
                button = QPushButton(caption)
                button.setAutoDefault(False)
                button.setEnabled(0 <= i+step < len(VIEWS))
                button.clicked.connect(lambda _, index=i, delta=step: self.move_view(index, delta))
                row.addWidget(button)
                controls.append(button)
            self.order_rows.append((view, *controls))
            self.body.addLayout(row)
        self.hint("Из часов и плеера в свёрнутом виде показывается тот, что выше в списке. Звонки и временные сообщения имеют приоритет. Недоступные виды пропускаются.")
        self.page("Управление")
        self.check("media", "Показывать плеер Windows")
        self.check("hover", "Раскрывать при наведении")
        self.slider("delay", "Задержка", " мс")
        self.combo("click", "Щелчок", GESTURES)
        self.combo("hold", "Удержание", GESTURES)
        self.hint("Нажимайте на свободную область. Колесо мыши меняет вид, правая кнопка открывает настройки.")
        self.slider("speed", "Скорость", "%")
        self.slider("intensity", "Движение", "%")
        self.hint("При 0 % или отключённых эффектах анимации в Windows переходы мгновенные.")
        self.page("События")
        self.check("banners", "Показывать временные сообщения")
        self.slider("duration", "Длительность", " с")
        self.check("tracks", "Уведомлять при смене трека")
        self.check("power_alerts", "Смена питания и низкий заряд")
        self.hint("До 8 событий остаются в памяти до выхода. Отдельно можно подключить источники звонков после сохранения.")
        self.check("phone", "Телефонная линия Windows · TAPI")
        self.diagnostics["phone"] = self.hint("")
        self.check("discord", "Голосовой канал Discord")
        self.diagnostics["discord"] = self.hint("")
        self.hint("Discord требует настроенного бота на вашем сервере. См. README. Личные звонки VK и Discord недоступны. Приложение не читает переписку.")
        self.set_status(status)
        buttons = QHBoxLayout()
        for text, handler in (("Сбросить", self.reset), ("Отмена", self.reject), ("Сохранить", self.accept)):
            b = QPushButton(text)
            b.setAutoDefault(False)
            b.clicked.connect(handler)
            buttons.addWidget(b)
            if text == "Сбросить":
                buttons.addStretch()
        b.setObjectName("save")
        b.setDefault(True)
        root.addLayout(buttons)
        self.populate()
        QGuiApplication.styleHints().colorSchemeChanged.connect(self.system_changed)
        area = self.screen().availableGeometry()
        self.resize(min(area.width()-16, 474), min(area.height()-60, 637))

    def set_status(self, status):
        self.source_status = status
        for key, label in self.diagnostics.items():
            if getattr(self.options, key) != getattr(self.original, key):
                message = ("Подключится после сохранения" if getattr(self.options, key)
                           else "Отключится после сохранения")
            else:
                message = status.get(key) or ("Нет подключения" if getattr(self.original, key) else "Выключено")
            label.setText(message)

    def move_view(self, index, step):
        keys = list(self.options.order)
        other = index + step
        if not 0 <= other < len(keys):
            return
        keys[index], keys[other] = keys[other], keys[index]
        self.change("order", tuple(keys))
        self.refresh_order()

    def refresh_order(self):
        for i, (label, up, down) in enumerate(self.order_rows):
            name = VIEWS[self.options.order[i]]
            label.setText(f"{i+1}    {name}")
            up.setAccessibleName(f"{name} выше")
            down.setAccessibleName(f"{name} ниже")

    def page(self, name):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        box = QWidget()
        box.setObjectName("page")
        self.body = QVBoxLayout(box)
        self.body.setContentsMargins(4, 16, 8, 10)
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.body.setSpacing(13)
        scroll.setWidget(box)
        self.tabs.addTab(scroll, name)

    def hint(self, text):
        label = QLabel(text)
        label.setWordWrap(True)
        label.setObjectName("hint")
        self.body.addWidget(label)
        return label

    def row(self, title):
        row = QHBoxLayout()
        label = QLabel(title)
        label.setMinimumWidth(130)
        row.addWidget(label)
        self.body.addLayout(row)
        return row

    def combo(self, key, title, choices):
        combo = Choice()
        self.controls[key] = combo
        combo.setAccessibleName(title)
        for value, text in choices.items():
            combo.addItem(text, value)
        combo.currentIndexChanged.connect(lambda _: self.change(key, combo.currentData()))
        self.row(title).addWidget(combo, 1)

    def slider(self, key, title, unit):
        control = QSlider(Qt.Orientation.Horizontal)
        control.setRange(*LIMITS[key])
        control.setAccessibleName(title)
        value = QLabel()
        value.setObjectName("value")
        value.setFixedWidth(66)
        value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.readouts[key] = value, unit
        self.controls[key] = control
        line = self.row(title)
        line.addWidget(control, 1)
        line.addWidget(value)
        control.valueChanged.connect(lambda v: self.change(key, v))

    def check(self, key, name):
        box = QCheckBox(name)
        box.toggled.connect(lambda on: self.change(key, on))
        self.controls[key] = box
        self.body.addWidget(box)

    def populate(self):
        for key, widget in self.controls.items():
            v = getattr(self.options, key)
            with QSignalBlocker(widget):
                if isinstance(widget, QSlider):
                    widget.setValue(v)
                    label, unit = self.readouts[key]
                    label.setText(f"{v}{unit}")
                elif isinstance(widget, QComboBox):
                    widget.setCurrentIndex(widget.findData(v))
                else:
                    widget.setChecked(v)
        self.refresh_order()
        self.set_status(self.source_status)
        self.refresh_colors()

    def system_changed(self, *_):
        if self.options.theme == "system":
            self.refresh_colors()

    def refresh_colors(self):
        t = Palette(self.options)
        self.setStyleSheet(style(t))
        for key, color in (("base", t.bg), ("accent", t.accent)):
            btn = self.swatches[key]
            btn.setText(f"{btn.accessibleName()}   {color.name().upper()}")
            btn.setStyleSheet(f"background: {color.name()}; color: {ink(color).name()};")

    def change(self, key, v):
        self.options = replace(self.options, **{key: v})
        if key in self.readouts:
            label, unit = self.readouts[key]
            label.setText(f"{v}{unit}")
        if key == "theme":
            self.refresh_colors()
        if key in self.diagnostics:
            self.set_status(self.source_status)
        self.preview.emit(self.options)

    def pick_color(self, key):
        before = self.options
        theme = Palette(before)
        initial = replace(before, theme="custom", base=theme.bg.name().upper(),
                          accent=theme.accent.name().upper())
        dlg = QColorDialog(getattr(theme, "bg" if key == "base" else "accent"), self)
        dlg.setWindowTitle(self.swatches[key].accessibleName())
        dlg.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog)

        def change(c):
            self.options = replace(initial, **{key: c.name().upper()})
            self.preview.emit(self.options)
        dlg.currentColorChanged.connect(change)
        if dlg.exec():
            change(dlg.selectedColor())
        else:
            self.options = before
            self.preview.emit(before)
        self.populate()
        dlg.deleteLater()

    def reset(self):
        self.options = Options()
        self.populate()
        self.preview.emit(self.options)

    def accept(self):
        if not self.options.save(self.storage):
            QMessageBox.warning(self, "Настройки", "Не удалось записать настройки в профиль Windows.")
            return
        super().accept()

    def reject(self):
        self.preview.emit(self.original)
        super().reject()
