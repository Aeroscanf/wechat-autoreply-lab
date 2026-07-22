"""Desktop application bootstrap and first-run migration choice."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from wechat_autoreply.application.console_service import OperationsService
from wechat_autoreply.desktop.main_window import MainWindow
from wechat_autoreply.desktop.migration import (
    MigrationResult,
    bootstrap_application_data,
    initialize_fresh_database,
    migrate_legacy_database,
)
from wechat_autoreply.desktop.paths import ApplicationPaths


class MigrationChoiceDialog(QDialog):
    """Ask before creating fresh state when automatic legacy detection is inconclusive."""

    def __init__(self, paths: ApplicationPaths) -> None:
        super().__init__()
        self.paths = paths
        self.result_data: MigrationResult | None = None
        self.setWindowTitle("迁移第二版数据")
        self.setModal(True)
        layout = QVBoxLayout(self)
        label = QLabel(
            "未自动发现第二版数据库。可选择旧版 wechat_autoreply.db 进行备份迁移，"
            "或从空的安全配置开始。"
        )
        label.setWordWrap(True)
        layout.addWidget(label)
        choose = QPushButton("选择旧版数据库")
        choose.clicked.connect(self._choose_source)
        layout.addWidget(choose)
        fresh = QPushButton("从空配置开始")
        fresh.clicked.connect(self._start_fresh)
        layout.addWidget(fresh)
        cancel = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        cancel.rejected.connect(self.reject)
        layout.addWidget(cancel)

    def _choose_source(self) -> None:
        source, _ = QFileDialog.getOpenFileName(
            self,
            "选择第二版 SQLite 数据库",
            str(Path.cwd()),
            "SQLite 数据库 (*.db *.sqlite *.sqlite3)",
        )
        if not source:
            return
        self.result_data = migrate_legacy_database(self.paths, source)
        self.accept()

    def _start_fresh(self) -> None:
        self.result_data = initialize_fresh_database(self.paths)
        self.accept()


def create_main_window(
    *,
    paths: ApplicationPaths | None = None,
    migration: MigrationResult | None = None,
) -> MainWindow:
    """Create a testable main window after data is already initialized."""

    selected_paths = paths or ApplicationPaths.default()
    selected_paths.ensure()
    selected_migration = migration or bootstrap_application_data(selected_paths)
    service = OperationsService(
        database_path=selected_paths.database_path,
        control_path=selected_paths.control_path,
    )
    return MainWindow(service=service, paths=selected_paths, migration=selected_migration)


def main(argv: Sequence[str] | None = None) -> int:
    """Start the native GUI and keep the process alive in its system tray."""

    arguments = list(argv or sys.argv)
    application = QApplication.instance() or QApplication(arguments)
    application.setQuitOnLastWindowClosed(False)
    paths = ApplicationPaths.default()
    if "--smoke-test" in arguments:
        migration = bootstrap_application_data(paths)
        window = create_main_window(paths=paths, migration=migration)
        window.show()
        QTimer.singleShot(100, window.quit_safely)
        return application.exec()
    migration = bootstrap_application_data(paths, require_migration_choice=True)
    if migration.status == "needs_migration_choice":
        chooser = MigrationChoiceDialog(paths)
        if chooser.exec() != QDialog.DialogCode.Accepted or chooser.result_data is None:
            return 0
        migration = chooser.result_data
    window = create_main_window(paths=paths, migration=migration)
    window.show()
    return application.exec()


__all__ = ["MigrationChoiceDialog", "create_main_window", "main"]
