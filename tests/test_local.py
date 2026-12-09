from xml.etree import ElementTree

from voice_ltl import local, server


def test_fake_is_local_and_isolated_from_robot(monkeypatch, tmp_path):
    monkeypatch.setattr(local, "ROOT", tmp_path)
    (tmp_path / "env.txt").write_text("LLM_BACKEND=codex\nGO2_IFACE=enp3s0\n")
    env = local.environment("fake", {"PATH": "/usr/bin", "ROS_DOMAIN_ID": "0"})
    assert env["SIM"] == "1"
    assert env["GO2_OBSTACLE_AUTHORITY"] == "pc"
    assert env["ROS_DOMAIN_ID"] == "73"
    config = ElementTree.fromstring(env["CYCLONEDDS_URI"])
    assert config.find(".//NetworkInterface").get("name") == "lo"
    assert config.find(".//AllowMulticast").text == "false"
    assert config.find(".//Peer").get("Address") == "127.0.0.1"
    assert config.find(".//ParticipantIndex").text == "auto"
    assert server.listen_address(env) == ("127.0.0.1", 8810)


def test_robot_uses_selected_interface_and_domain_zero(monkeypatch, tmp_path):
    monkeypatch.setattr(local, "ROOT", tmp_path)
    (tmp_path / "env.txt").write_text("LLM_BACKEND=codex\nGO2_IFACE=enp3s0\nGO2_UI_PORT=9123\n")
    env = local.environment("robot", {"PATH": "/usr/bin", "ROS_DOMAIN_ID": "73"})
    assert env["SIM"] == "0"
    assert env["GO2_OBSTACLE_AUTHORITY"] == "go2"
    assert env["ROS_DOMAIN_ID"] == "0"
    config = ElementTree.fromstring(env["CYCLONEDDS_URI"])
    assert config.find(".//NetworkInterface").get("name") == "enp3s0"
    assert server.listen_address(env) == ("127.0.0.1", 9123)


def test_follow_uses_onboard_avoidance_with_the_real_robot(monkeypatch, tmp_path):
    monkeypatch.setattr(local, "ROOT", tmp_path)
    (tmp_path / "env.txt").write_text("GO2_IFACE=enp3s0\nGO2_OBSTACLE_AUTHORITY=pc\n")
    env = local.environment("follow", {"PATH": "/usr/bin"})
    assert env["SIM"] == "0"
    assert env["ROS_DOMAIN_ID"] == "0"
    assert env["GO2_OBSTACLE_AUTHORITY"] == "go2"


def test_watch_photo_reads_openrouter_settings_from_dotenv(monkeypatch, tmp_path):
    monkeypatch.setattr(local, "ROOT", tmp_path)
    (tmp_path / "env.txt").write_text("GO2_IFACE=enp3s0\nVISION_MODEL=configured-model\n")
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=example-key\nVISION_MODEL=other-model\nSIM=1\n")
    env = local.environment("watch-photo", {"PATH": "/usr/bin"})
    assert env["OPENROUTER_API_KEY"] == "example-key"
    assert env["VISION_MODEL"] == "configured-model"
    assert env["SIM"] == "0"
    assert env["ROS_DOMAIN_ID"] == "0"


def test_say_check_runs_the_speaker_tool_on_the_robot(monkeypatch):
    started = []

    class FakeProcess:
        def __init__(self, command, **kw):
            started.append(command)

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(local.sys, "argv", ["local", "say-check"])
    monkeypatch.setattr(local, "environment", lambda mode: {"mode": mode})
    monkeypatch.setattr(local.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(local, "stop", lambda process: None)
    assert local.main() == 0
    assert started == [[local.sys.executable, "-m", "voice_ltl.say_check"]]
