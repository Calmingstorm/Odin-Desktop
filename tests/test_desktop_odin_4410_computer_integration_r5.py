"""Odin 4.41.0's tests/test_computer_integration_r5.py:
the case whose settings gained the apps Odin may open (4.38.0).
"""

from types import SimpleNamespace

from src.computer.integration import ComputerIntegration


def fixture(controller):
    settings = SimpleNamespace(
        enabled=True, runtime_sudo=False, storage_dir="/unused", open_app_allowlist=["*"]
    )
    bot = SimpleNamespace(config=SimpleNamespace(computer=settings))
    return ComputerIntegration(bot, controller=controller), settings


def test_attached_factory_is_generic_with_pinned_operator_settings():
    service, _ = fixture(SimpleNamespace())
    service.settings.environment = "existing_session"
    service.settings.platform = "x11"
    service.settings.display = ":187"
    service.settings.xauthority = ""
    service.settings.monitor_names = ["fixture"]
    service.settings.runtime_sudo = True
    xed = service._backend()
    assert xed._input_enabled and xed._runtime_sudo
    assert "app_profile" not in xed._config
    assert not xed._children
