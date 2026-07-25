from pathlib import Path


def test_packaged_dependencies_are_present_in_third_party_notice() -> None:
    notice = (Path(__file__).parents[1] / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")

    for dependency in ("PySide6", "shiboken6", "wxauto4", "comtypes", "pywin32", "keyring"):
        assert dependency in notice
    assert "No license is declared" in notice
    assert "not covered by this project's MIT license" in notice
