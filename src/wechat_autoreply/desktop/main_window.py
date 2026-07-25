"""Native Qt Widgets control surface for local operations."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QStyle,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from wechat_autoreply.application.console_service import OperationsService
from wechat_autoreply.desktop.migration import MigrationResult, migrate_legacy_database
from wechat_autoreply.desktop.paths import ApplicationPaths


class _CompatibilityThread(QThread):
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, service: OperationsService, conversation: str | None) -> None:
        super().__init__()
        self._service = service
        self._conversation = conversation

    def run(self) -> None:
        try:
            self.completed.emit(self._service.compatibility_check(self._conversation))
        except Exception as error:
            self.failed.emit(str(error))


class MainWindow(QMainWindow):
    """Desktop management window that never controls WeChat during construction."""

    def __init__(
        self,
        *,
        service: OperationsService,
        paths: ApplicationPaths,
        migration: MigrationResult,
    ) -> None:
        super().__init__()
        self.service = service
        self.paths = paths
        self.migration = migration
        self._exit_requested = False
        self._rule_names: list[str] = []
        self._compatibility_thread: _CompatibilityThread | None = None
        self._compatibility_report: dict[str, object] | None = None
        self.setWindowTitle("微信自动回复实验室")
        self.resize(1120, 780)
        self.setStatusBar(QStatusBar(self))
        self._build_window()
        self._build_tray()
        self.refresh()

    def refresh(self) -> None:
        """Refresh every visible state from the shared operations service."""

        try:
            status = self.service.status()
            configuration = self.service.configuration()
            health = self.service.health()
        except Exception as error:
            self._show_error(error)
            return
        self._populate_dashboard(status, health)
        self._populate_runtime(configuration["runtime"])
        self._populate_rules(configuration)
        self._populate_model(configuration["model"])
        self._populate_activity(configuration)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        """Keep the local worker reachable in the tray until explicit exit."""

        if self._exit_requested:
            event.accept()
            return
        self.hide()
        if self.tray.isVisible():
            self.tray.showMessage(
                "微信自动回复实验室",
                "程序仍在托盘运行；请从托盘菜单选择“退出”。",
                QSystemTrayIcon.MessageIcon.Information,
                3500,
            )
        event.ignore()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        """Hide a minimized window so the tray remains the only background surface."""

        super().changeEvent(event)
        if (
            not self._exit_requested
            and event.type() == QEvent.Type.WindowStateChange
            and self.isMinimized()
        ):
            QTimer.singleShot(0, self.hide)

    def _build_window(self) -> None:
        tabs = QTabWidget(self)
        tabs.addTab(self._build_dashboard_tab(), "概览")
        tabs.addTab(self._build_runtime_tab(), "运行设置")
        tabs.addTab(self._build_rules_tab(), "白名单与规则")
        tabs.addTab(self._build_model_tab(), "模型")
        tabs.addTab(self._build_activity_tab(), "模拟与审计")
        tabs.addTab(self._build_diagnostics_tab(), "诊断与数据")
        self.setCentralWidget(tabs)

    def _build_dashboard_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        summary = QGroupBox("运行状态")
        summary_layout = QVBoxLayout(summary)
        self.status_summary = QPlainTextEdit(readOnly=True)
        self.status_summary.setMaximumHeight(150)
        summary_layout.addWidget(self.status_summary)
        controls = QHBoxLayout()
        for label, callback in (
            ("启动", self._start),
            ("暂停", self._pause),
            ("恢复", self._resume),
            ("停止", self._stop),
            ("刷新", self.refresh),
        ):
            button = QPushButton(label)
            button.clicked.connect(callback)
            controls.addWidget(button)
        controls.addStretch()
        summary_layout.addLayout(controls)
        layout.addWidget(summary)
        health = QGroupBox("安全自检")
        health_layout = QVBoxLayout(health)
        self.health_summary = QPlainTextEdit(readOnly=True)
        health_layout.addWidget(self.health_summary)
        layout.addWidget(health)
        note = QLabel("默认使用模拟发送。真实发送仍需专用测试账号、精确白名单和显式环境确认。")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch()
        return tab

    def _build_runtime_tab(self) -> QWidget:
        tab = QWidget()
        form = QFormLayout(tab)
        self.timezone_input = QLineEdit()
        self.poll_input = QDoubleSpinBox()
        self.poll_input.setRange(0.1, 3600)
        self.poll_input.setDecimals(1)
        self.adapter_input = QComboBox()
        self.adapter_input.addItem("Windows 微信界面", "windows_wechat_ui")
        self.adapter_input.addItem("模拟适配器", "fake")
        self.window_title_input = QLineEdit()
        self.cooldown_input = QSpinBox()
        self.cooldown_input.setRange(0, 86_400)
        self.max_reply_input = QSpinBox()
        self.max_reply_input.setRange(1, 10_000)
        self.default_reply_input = QPlainTextEdit()
        self.default_reply_input.setMaximumHeight(100)
        self.dry_run_input = QCheckBox("模拟发送（建议始终保持勾选）")
        form.addRow("时区", self.timezone_input)
        form.addRow("轮询间隔（秒）", self.poll_input)
        form.addRow("适配器", self.adapter_input)
        form.addRow("微信窗口标题", self.window_title_input)
        form.addRow("会话冷却（秒）", self.cooldown_input)
        form.addRow("最大回复字符数", self.max_reply_input)
        form.addRow("默认回复", self.default_reply_input)
        form.addRow("安全模式", self.dry_run_input)
        save = QPushButton("保存运行设置（将停止并暂停运行器）")
        save.clicked.connect(self._save_runtime)
        form.addRow(save)
        return tab

    def _build_rules_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        whitelist_box = QGroupBox("精确白名单")
        whitelist_layout = QVBoxLayout(whitelist_box)
        whitelist_layout.addWidget(QLabel("每行一个已同意自动回复的会话标题。"))
        self.whitelist_input = QPlainTextEdit()
        whitelist_layout.addWidget(self.whitelist_input)
        save_whitelist = QPushButton("保存白名单（将停止并暂停运行器）")
        save_whitelist.clicked.connect(self._save_whitelist)
        whitelist_layout.addWidget(save_whitelist)
        layout.addWidget(whitelist_box)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        table_box = QWidget()
        table_layout = QVBoxLayout(table_box)
        self.rules_table = QTableWidget(0, 5)
        self.rules_table.setHorizontalHeaderLabels(["名称", "优先级", "关键词", "限定会话", "回复"])
        self.rules_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.rules_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.rules_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.rules_table.itemSelectionChanged.connect(self._load_selected_rule)
        table_layout.addWidget(self.rules_table)
        row_controls = QHBoxLayout()
        for label, callback in (("上移", self._move_rule_up), ("下移", self._move_rule_down)):
            button = QPushButton(label)
            button.clicked.connect(callback)
            row_controls.addWidget(button)
        delete = QPushButton("删除所选规则")
        delete.clicked.connect(self._delete_rule)
        row_controls.addWidget(delete)
        row_controls.addStretch()
        table_layout.addLayout(row_controls)
        splitter.addWidget(table_box)

        editor = QWidget()
        editor_form = QFormLayout(editor)
        self.rule_name_input = QLineEdit()
        self.rule_priority_input = QSpinBox()
        self.rule_priority_input.setRange(-10_000, 10_000)
        self.rule_keywords_input = QPlainTextEdit()
        self.rule_conversations_input = QPlainTextEdit()
        self.rule_reply_input = QPlainTextEdit()
        self.rule_keywords_input.setPlaceholderText("每行一个关键词")
        self.rule_conversations_input.setPlaceholderText("可选；每行一个精确会话标题")
        self.rule_reply_input.setPlaceholderText("规则命中后的固定回复")
        editor_form.addRow("规则名称", self.rule_name_input)
        editor_form.addRow("优先级", self.rule_priority_input)
        editor_form.addRow("关键词", self.rule_keywords_input)
        editor_form.addRow("限定会话", self.rule_conversations_input)
        editor_form.addRow("回复内容", self.rule_reply_input)
        save_rule = QPushButton("新增或覆盖同名规则")
        save_rule.clicked.connect(self._save_rule)
        editor_form.addRow(save_rule)
        splitter.addWidget(editor)
        splitter.setSizes([650, 450])
        layout.addWidget(splitter)
        return tab

    def _build_model_tab(self) -> QWidget:
        tab = QWidget()
        form = QFormLayout(tab)
        self.model_enabled_input = QCheckBox("启用未命中规则时的模型兜底")
        self.provider_input = QComboBox()
        for label, value in (
            ("自定义", "custom"),
            ("OpenAI", "openai"),
            ("DeepSeek", "deepseek"),
            ("Qwen", "qwen"),
        ):
            self.provider_input.addItem(label, value)
        self.provider_input.currentIndexChanged.connect(self._apply_model_preset)
        self.base_url_input = QLineEdit()
        self.model_name_input = QLineEdit()
        self.credential_name_input = QLineEdit("default")
        self.api_key_input = QLineEdit()
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(self.model_enabled_input)
        form.addRow("提供商预设", self.provider_input)
        form.addRow("兼容接口 Base URL", self.base_url_input)
        form.addRow("模型名", self.model_name_input)
        form.addRow("凭据引用", self.credential_name_input)
        form.addRow("API Key（留空保留已有凭据）", self.api_key_input)
        note = QLabel("密钥只写入 Windows 凭据管理器，不会保存到 SQLite 或日志。")
        note.setWordWrap(True)
        form.addRow(note)
        save = QPushButton("保存模型设置（将停止并暂停运行器）")
        save.clicked.connect(self._save_model)
        form.addRow(save)
        return tab

    def _build_activity_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        simulation = QGroupBox("模拟回复")
        simulation_form = QFormLayout(simulation)
        self.simulation_conversation_input = QLineEdit()
        self.simulation_text_input = QPlainTextEdit()
        self.simulation_result = QPlainTextEdit(readOnly=True)
        self.simulation_result.setMaximumHeight(110)
        simulation_form.addRow("精确会话标题", self.simulation_conversation_input)
        simulation_form.addRow("模拟收到的消息", self.simulation_text_input)
        simulate = QPushButton("运行模拟（不连接或发送微信）")
        simulate.clicked.connect(self._simulate)
        simulation_form.addRow(simulate)
        simulation_form.addRow("结果", self.simulation_result)
        layout.addWidget(simulation)

        audit = QGroupBox("脱敏审计（保留 7 天）")
        audit_layout = QVBoxLayout(audit)
        self.audit_table = QTableWidget(0, 5)
        self.audit_table.setHorizontalHeaderLabels(["时间", "类型", "结果", "会话预览", "消息预览"])
        self.audit_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.audit_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        audit_layout.addWidget(self.audit_table)
        refresh = QPushButton("刷新审计与定时通知状态")
        refresh.clicked.connect(self.refresh)
        audit_layout.addWidget(refresh)
        self.notifications_summary = QPlainTextEdit(readOnly=True)
        self.notifications_summary.setMaximumHeight(100)
        audit_layout.addWidget(self.notifications_summary)
        layout.addWidget(audit)
        return tab

    def _build_diagnostics_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        locations = QGroupBox("本机数据目录")
        locations_form = QFormLayout(locations)
        for label, path in (
            ("数据", self.paths.data_directory),
            ("数据库", self.paths.database_path),
            ("备份", self.paths.backups_directory),
            ("日志", self.paths.logs_directory),
        ):
            value = QLineEdit(str(path))
            value.setReadOnly(True)
            locations_form.addRow(label, value)
        layout.addWidget(locations)
        migration = QGroupBox("第二版数据迁移")
        migration_layout = QVBoxLayout(migration)
        self.migration_summary = QLabel(self._migration_text(self.migration))
        self.migration_summary.setWordWrap(True)
        migration_layout.addWidget(self.migration_summary)
        choose = QPushButton("选择旧版 SQLite 数据库并迁移")
        choose.clicked.connect(self._choose_legacy_database)
        migration_layout.addWidget(choose)
        layout.addWidget(migration)
        compatibility = QGroupBox("微信 4.1 兼容性检查（零发送）")
        compatibility_layout = QVBoxLayout(compatibility)
        self.adapter_capabilities = QPlainTextEdit(readOnly=True)
        self.adapter_capabilities.setMaximumHeight(150)
        compatibility_layout.addWidget(self.adapter_capabilities)
        controls = QHBoxLayout()
        self.compatibility_conversation = QComboBox()
        self.compatibility_conversation.addItem("仅基础检查，不切换会话", None)
        controls.addWidget(self.compatibility_conversation)
        self.compatibility_button = QPushButton("运行兼容性检查")
        self.compatibility_button.clicked.connect(self._run_compatibility)
        controls.addWidget(self.compatibility_button)
        export = QPushButton("导出脱敏 JSON")
        export.clicked.connect(self._export_compatibility)
        controls.addWidget(export)
        compatibility_layout.addLayout(controls)
        self.compatibility_result = QPlainTextEdit(readOnly=True)
        compatibility_layout.addWidget(self.compatibility_result)
        layout.addWidget(compatibility)
        layout.addStretch()
        return tab

    def _build_tray(self) -> None:
        icon = self.windowIcon()
        if icon.isNull():
            icon = QApplication.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip("微信自动回复实验室")
        show_action = QAction("显示窗口", self)
        show_action.triggered.connect(self._show_window)
        start_action = QAction("启动", self)
        start_action.triggered.connect(self._start)
        pause_action = QAction("暂停", self)
        pause_action.triggered.connect(self._pause)
        resume_action = QAction("恢复", self)
        resume_action.triggered.connect(self._resume)
        stop_action = QAction("停止", self)
        stop_action.triggered.connect(self._stop)
        exit_action = QAction("退出", self)
        exit_action.triggered.connect(self.quit_safely)
        menu = QMenu(self)
        for action in (show_action, start_action, pause_action, resume_action, stop_action):
            menu.addAction(action)
        menu.addSeparator()
        menu.addAction(exit_action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._handle_tray_activation)
        self.tray.show()

    def quit_safely(self) -> None:
        self._exit_requested = True
        self.service.stop()
        if self._compatibility_thread is not None:
            self._compatibility_thread.wait(12_000)
        self.tray.hide()
        QApplication.instance().quit()

    def _populate_dashboard(self, status: dict[str, object], health: dict[str, object]) -> None:
        self.status_summary.setPlainText(json.dumps(status, ensure_ascii=False, indent=2))
        self.health_summary.setPlainText(json.dumps(health, ensure_ascii=False, indent=2))
        adapter = health.get("adapter", {})
        detail = adapter.get("detail", {}) if isinstance(adapter, dict) else {}
        self.adapter_capabilities.setPlainText(json.dumps(detail, ensure_ascii=False, indent=2))

    def _populate_runtime(self, runtime: dict[str, object]) -> None:
        self.timezone_input.setText(str(runtime["timezone"]))
        self.poll_input.setValue(float(runtime["poll_interval_seconds"]))
        adapter_index = self.adapter_input.findData(runtime["adapter_kind"])
        self.adapter_input.setCurrentIndex(max(adapter_index, 0))
        self.window_title_input.setText(str(runtime["window_title"]))
        self.cooldown_input.setValue(int(runtime["cooldown_seconds"]))
        self.max_reply_input.setValue(int(runtime["max_reply_characters"]))
        self.default_reply_input.setPlainText(str(runtime["default_reply"]))
        self.dry_run_input.setChecked(bool(runtime["dry_run"]))

    def _populate_rules(self, configuration: dict[str, object]) -> None:
        self.whitelist_input.setPlainText("\n".join(configuration["whitelist"]))
        selected = self.compatibility_conversation.currentData()
        self.compatibility_conversation.blockSignals(True)
        self.compatibility_conversation.clear()
        self.compatibility_conversation.addItem("仅基础检查，不切换会话", None)
        for conversation in configuration["whitelist"]:
            self.compatibility_conversation.addItem(str(conversation), str(conversation))
        selected_index = self.compatibility_conversation.findData(selected)
        self.compatibility_conversation.setCurrentIndex(max(selected_index, 0))
        self.compatibility_conversation.blockSignals(False)
        rules = configuration["rules"]
        self._rule_names = [str(rule["name"]) for rule in rules]
        self.rules_table.setRowCount(len(rules))
        for row, rule in enumerate(rules):
            values = (
                rule["name"],
                rule["priority"],
                "、".join(rule["keywords"]),
                "、".join(rule["conversation_ids"]) or "全部白名单",
                rule["reply_text"],
            )
            for column, value in enumerate(values):
                self.rules_table.setItem(row, column, QTableWidgetItem(str(value)))

    def _populate_model(self, model: dict[str, object]) -> None:
        self.model_enabled_input.setChecked(bool(model["enabled"]))
        provider_index = self.provider_input.findData(model["provider"])
        self.provider_input.setCurrentIndex(max(provider_index, 0))
        self.base_url_input.setText(str(model["base_url"] or ""))
        self.model_name_input.setText(str(model["model"] or ""))
        self.credential_name_input.setText(str(model["credential_name"] or "default"))
        self.api_key_input.clear()

    def _populate_activity(self, configuration: dict[str, object]) -> None:
        audit = self.service.audit()
        self.audit_table.setRowCount(len(audit))
        for row, record in enumerate(audit):
            values = (
                record["event_at"],
                record["event_type"],
                record["outcome"],
                record["conversation_preview"] or "",
                record["message_preview"] or "",
            )
            for column, value in enumerate(values):
                self.audit_table.setItem(row, column, QTableWidgetItem(str(value)))
        self.notifications_summary.setPlainText(
            json.dumps(
                {
                    "configured": configuration["notifications"],
                    "recent_runs": configuration["notification_runs"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )

    def _start(self) -> None:
        self._perform(self.service.start, "运行器已启动。")

    def _pause(self) -> None:
        self._perform(self.service.pause, "自动回复已暂停。")

    def _resume(self) -> None:
        self._perform(self.service.resume, "自动回复已恢复；请确认仍处于模拟发送。")

    def _stop(self) -> None:
        self._perform(self.service.stop, "运行器已停止并暂停。")

    def _save_runtime(self) -> None:
        values = {
            "dry_run": self.dry_run_input.isChecked(),
            "timezone": self.timezone_input.text(),
            "poll_interval_seconds": self.poll_input.value(),
            "adapter_kind": self.adapter_input.currentData(),
            "window_title": self.window_title_input.text(),
            "cooldown_seconds": self.cooldown_input.value(),
            "default_reply": self.default_reply_input.toPlainText(),
            "max_reply_characters": self.max_reply_input.value(),
        }
        self._perform(lambda: self.service.save_runtime(**values), "运行设置已保存；运行器已暂停。")

    def _save_whitelist(self) -> None:
        conversations = _nonblank_lines(self.whitelist_input.toPlainText())
        self._perform(
            lambda: self.service.replace_whitelist(conversations),
            "白名单已保存；运行器已暂停。",
        )

    def _save_rule(self) -> None:
        values = {
            "name": self.rule_name_input.text(),
            "priority": self.rule_priority_input.value(),
            "keywords": _nonblank_lines(self.rule_keywords_input.toPlainText()),
            "conversation_ids": _nonblank_lines(self.rule_conversations_input.toPlainText()),
            "reply_text": self.rule_reply_input.toPlainText(),
        }
        self._perform(lambda: self.service.save_rule(values), "规则已保存；运行器已暂停。")

    def _delete_rule(self) -> None:
        row = self.rules_table.currentRow()
        if row < 0:
            self._show_error(ValueError("请先选择一条规则"))
            return
        name = self._rule_names[row]
        self._perform(lambda: self.service.delete_rule(name), "规则已删除。")

    def _move_rule_up(self) -> None:
        self._move_rule(-1)

    def _move_rule_down(self) -> None:
        self._move_rule(1)

    def _move_rule(self, offset: int) -> None:
        row = self.rules_table.currentRow()
        target = row + offset
        if row < 0 or target < 0 or target >= len(self._rule_names):
            return
        names = list(self._rule_names)
        names[row], names[target] = names[target], names[row]
        self._perform(
            lambda: self.service.reorder_rules(names),
            "规则顺序已保存；仅同优先级规则受顺序影响。",
        )

    def _load_selected_rule(self) -> None:
        row = self.rules_table.currentRow()
        if row < 0:
            return
        configuration = self.service.configuration()
        rule = configuration["rules"][row]
        self.rule_name_input.setText(str(rule["name"]))
        self.rule_priority_input.setValue(int(rule["priority"]))
        self.rule_keywords_input.setPlainText("\n".join(rule["keywords"]))
        self.rule_conversations_input.setPlainText("\n".join(rule["conversation_ids"]))
        self.rule_reply_input.setPlainText(str(rule["reply_text"]))

    def _apply_model_preset(self) -> None:
        presets = {
            "openai": "https://api.openai.com/v1",
            "deepseek": "https://api.deepseek.com/v1",
            "qwen": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        }
        endpoint = presets.get(str(self.provider_input.currentData()))
        if endpoint:
            self.base_url_input.setText(endpoint)

    def _save_model(self) -> None:
        values = {
            "enabled": self.model_enabled_input.isChecked(),
            "provider": self.provider_input.currentData(),
            "base_url": self.base_url_input.text(),
            "model": self.model_name_input.text(),
            "credential_name": self.credential_name_input.text(),
            "api_key": self.api_key_input.text(),
        }
        self._perform(lambda: self.service.save_model(values), "模型设置已保存；运行器已暂停。")

    def _simulate(self) -> None:
        self._perform(
            lambda: self.service.simulate(
                conversation=self.simulation_conversation_input.text(),
                text=self.simulation_text_input.toPlainText(),
            ),
            "模拟完成，未连接或发送微信。",
            show_result=self.simulation_result,
        )

    def _choose_legacy_database(self) -> None:
        source, _ = QFileDialog.getOpenFileName(
            self,
            "选择第二版 SQLite 数据库",
            str(Path.cwd()),
            "SQLite 数据库 (*.db *.sqlite *.sqlite3)",
        )
        if not source:
            return
        result = migrate_legacy_database(self.paths, source)
        self.migration = result
        self.migration_summary.setText(self._migration_text(result))
        if result.status == "migrated":
            self._show_info("迁移完成。请重启应用以加载迁移后的配置。")
        else:
            self._show_error(ValueError(result.detail or result.status))

    def _run_compatibility(self) -> None:
        if self._compatibility_thread is not None:
            return
        conversation = self.compatibility_conversation.currentData()
        if conversation is not None:
            answer = QMessageBox.question(
                self,
                "微信 4.1 深度检查",
                "检查会暂停自动回复并切换可见微信窗口，但绝不会发送消息。是否继续？",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.compatibility_button.setEnabled(False)
        self.compatibility_result.setPlainText("正在检查；运行器已安全暂停……")
        thread = _CompatibilityThread(self.service, conversation)
        thread.completed.connect(self._compatibility_finished)
        thread.failed.connect(self._compatibility_failed)
        thread.finished.connect(thread.deleteLater)
        self._compatibility_thread = thread
        thread.start()

    def _compatibility_finished(self, report: object) -> None:
        assert isinstance(report, dict)
        self._compatibility_report = report
        self.compatibility_result.setPlainText(json.dumps(report, ensure_ascii=False, indent=2))
        self._compatibility_thread = None
        self.compatibility_button.setEnabled(True)
        self.statusBar().showMessage("兼容性检查完成；运行器保持暂停。", 6000)
        self.refresh()

    def _compatibility_failed(self, detail: str) -> None:
        self._compatibility_thread = None
        self.compatibility_button.setEnabled(True)
        self.compatibility_result.setPlainText(
            json.dumps({"compatible": False, "error": detail}, ensure_ascii=False, indent=2)
        )
        self._show_error(RuntimeError(detail))

    def _export_compatibility(self) -> None:
        if self._compatibility_report is None:
            self._show_error(ValueError("请先运行兼容性检查"))
            return
        target, _ = QFileDialog.getSaveFileName(
            self,
            "导出脱敏兼容性报告",
            str(self.paths.logs_directory / "wechat-4.1-compatibility.json"),
            "JSON (*.json)",
        )
        if not target:
            return
        Path(target).write_text(
            json.dumps(self._compatibility_report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        self.statusBar().showMessage("脱敏兼容性报告已导出。", 6000)

    def _perform(
        self,
        operation: Callable[[], object],
        success_message: str,
        *,
        show_result: QPlainTextEdit | None = None,
    ) -> None:
        try:
            result = operation()
        except Exception as error:
            self._show_error(error)
            return
        if show_result is not None:
            show_result.setPlainText(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        self.statusBar().showMessage(success_message, 6000)
        self.refresh()

    def _show_window(self) -> None:
        self.showNormal()
        self.activateWindow()
        self.raise_()

    def _handle_tray_activation(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self._show_window()

    def _show_error(self, error: Exception) -> None:
        self.statusBar().showMessage(f"操作未完成：{error}", 8000)
        QMessageBox.warning(self, "操作未完成", str(error))

    def _show_info(self, message: str) -> None:
        QMessageBox.information(self, "微信自动回复实验室", message)

    @staticmethod
    def _migration_text(result: MigrationResult) -> str:
        labels = {
            "migrated": "已备份并迁移第二版数据库。",
            "target_exists": "已使用现有第三版数据目录。",
            "started_fresh": "未找到旧版数据库，已创建空的安全配置。",
            "needs_migration_choice": "请在首次启动向导中选择旧版数据库或从空配置开始。",
            "source_invalid": "旧版数据库无效；已创建空的安全配置。",
            "migration_failed": "迁移失败；已创建空的安全配置。",
            "target_corrupt_recovered": "数据目录中的损坏数据库已备份，并创建了空的安全配置。",
            "target_corrupt_unrecovered": (
                "数据目录中的损坏数据库无法安全恢复；请使用备份文件处理。"
            ),
        }
        source = f"\n来源：{result.source}" if result.source else ""
        backup = f"\n备份：{result.backup}" if result.backup else ""
        return labels.get(result.status, result.status) + source + backup


def _nonblank_lines(value: str) -> list[str]:
    return [line.strip() for line in value.splitlines() if line.strip()]


__all__ = ["MainWindow"]
