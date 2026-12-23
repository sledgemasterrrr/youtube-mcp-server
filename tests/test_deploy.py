import xml.etree.ElementTree as ET
from pathlib import Path

import yaml


def test_isolation():
    doc = yaml.safe_load(Path("compose.yaml").read_text())
    roots = set()
    networks = set()
    for name, service in doc["services"].items():
        assert "ports" not in service and not service.get("privileged")
        assert service["cap_drop"] == ["ALL"] and service["read_only"]
        assert service["user"] == "10001:10001"
        assert service["environment"]["YT_HTTP_HOST"] == name + ":8000"
        assert "offline" in service["environment"]["YT_MODE"]
        networks.update(service["networks"])
        for mount in service["volumes"]:
            assert mount["read_only"] == (mount["target"] != "/state")
            assert not mount["bind"]["create_host_path"]
            roots.add(mount["source"])
    assert len(roots) == 9 and len(networks) == 3


def test_unraid_template():
    # Constant, checked-in XML. No remote input.
    root = ET.parse("deploy/unraid.xml").getroot()  # noqa: S314
    assert root.findtext("Privileged") == "false" and root.findtext("Network") != "host"
    assert not root.findall("Config[@Type='Port']")
    assert {c.get("Target"): c.get("Mode") for c in root.findall("Config[@Type='Path']")} == {
        "/secrets": "ro",
        "/media": "ro",
        "/state": "rw",
    }
