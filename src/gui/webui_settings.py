"""Desktop-only controls for the optional WebUI. Never pass a password to ok-script Config."""

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.inputs import NumberBox
from ok.ui.qt.kit.labels import Label
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QFormLayout, QLineEdit, QVBoxLayout, QWidget

from src.core.user_data import WEBUI_FILE
from src.workshop.store import atomic_write


@dataclass(frozen=True)
class Options:
    enabled: bool = False
    lan: bool = False
    port: int = 8765
    digest: str = ""

    def __post_init__(self):
        if type(self.enabled) is not bool or type(self.lan) is not bool:
            raise ValueError
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError
        if (self.digest != "" or self.enabled) and not re.fullmatch("[0-9a-f]{96}", self.digest):
            raise ValueError


class WebUI:
    def __init__(self, executor, tr):
        self.executor = executor
        self.translate = tr
        self.options = Options()
        self.error = ""
        self.monitor = None
        self.server = None
        try:
            self.options = Options(**json.loads(WEBUI_FILE.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return
        except (ValueError, TypeError, OSError):
            self.error = tr("远程面板配置无效，服务未启动。")
            return
        self.start()

    def start(self):
        if not self.options.enabled:
            return
        try:
            from src.webui.monitor import Monitor
            from src.webui.server import Dashboard, Server

            self.monitor = Monitor(self.executor, self.translate)
            keys = json.loads(Path("i18n_src/webui.json").read_text(encoding="utf-8"))
            labels = {key: self.translate(key) for key in (*keys, "关闭", "运行中", "已暂停", "退出登录")}
            app = Dashboard(self.monitor, self.options.digest, labels)
            self.server = Server(app.app, self.options.lan, self.options.port)
        except (ImportError, RuntimeError, ValueError, OSError):
            self.close()
            self.error = self.translate("远程面板未启动，请检查端口和依赖。")

    def close(self):
        if self.monitor:
            self.monitor.close()
            self.monitor = None
        if self.server:
            self.server.close()
            self.server = None

    def apply(self, enabled, lan, port, password):
        digest = self.options.digest
        if password or (enabled and not digest):
            if not 8 <= len(password) <= 128 or not password.strip():
                return self.translate("请设置 8 至 128 位访问密码。")
            from src.webui.server import password_hash

            digest = password_hash(password)
        options = Options(enabled, lan, port, digest)
        try:
            atomic_write(WEBUI_FILE, json.dumps(asdict(options)).encode())
        except OSError:
            return self.translate("无法保存远程面板设置。")
        self.close()
        self.options = options
        self.error = ""
        self.start()
        return self.error


class WebSettings(QWidget):
    def __init__(self, ui):
        super().__init__()
        self.ui = ui
        tr = ui.translate
        self.title = tr("远程面板") + " · WebUI"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(Label(self.title, "subtitle"))
        card = Card(look="inset")
        layout.addWidget(card)
        body = QVBoxLayout(card)
        body.setContentsMargins(18, 14, 18, 14)
        body.setSpacing(12)
        self.enabled = QCheckBox(tr("启用远程面板"))
        self.enabled.setChecked(ui.options.enabled)
        self.lan = QCheckBox(tr("允许其他设备连接（监听所有 IPv4 网卡）"))
        self.lan.setChecked(ui.options.lan)
        body.addWidget(self.enabled)
        body.addWidget(self.lan)
        body.addWidget(
            Label(
                tr("可查看游戏画面、任务日志并控制当前任务。HTTP 不加密，仅限可信网络，请勿开放到公网。"),
                "secondary",
                word_wrap=True,
            )
        )
        form = QFormLayout()
        self.port = NumberBox(ui.options.port, 1, 65535)
        form.addRow(tr("访问端口"), self.port)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setMaxLength(128)
        self.password.setPlaceholderText(tr("至少 8 位，已设置时留空可保留原密码"))
        form.addRow(tr("访问密码"), self.password)
        body.addLayout(form)
        button = Button(tr("保存并应用"), variant="primary")
        button.clicked.connect(self.save)
        body.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        self.note = Label("", word_wrap=True)
        self.note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.addWidget(self.note)
        self.show_state(ui.error)

    def show_state(self, error):
        tr = self.ui.translate
        settings = self.ui.options
        if error:
            self.note.setText(error)
        elif not self.ui.server:
            self.note.setText(tr("远程面板已关闭"))
        else:
            address = f"http://127.0.0.1:{settings.port}/"
            if settings.lan:
                address += "  " + tr("手机访问时，将 127.0.0.1 换成此电脑的局域网地址。")
            self.note.setText(address)

    def save(self):
        error = self.ui.apply(self.enabled.isChecked(), self.lan.isChecked(), self.port.value(), self.password.text())
        self.password.clear()
        self.show_state(error)
