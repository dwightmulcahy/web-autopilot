"""The container files say what the docs say."""
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).parents[1]


def test_seccomp_profile_is_dockers_default_plus_one_rule():
    profile = json.loads((ROOT / "docker" / "seccomp-chromium.json").read_text())
    assert profile["defaultAction"] == "SCMP_ACT_ERRNO"
    added = profile["syscalls"][-1]
    assert added == {"names": ["chroot", "clone", "setns", "unshare"], "action": "SCMP_ACT_ALLOW",
                     "comment": added["comment"]}
    assert not any(r.get("action") == "SCMP_ACT_ALLOW" and not r.get("includes") and not r.get("args")
                   and {"mount", "ptrace", "bpf", "kexec_load"} & set(r["names"]) for r in profile["syscalls"])


def test_dockerfile_hardening():
    text = (ROOT / "Dockerfile").read_text()
    assert re.search(r"python:3\.15-slim-bookworm@sha256:[0-9a-f]{64}", text)
    assert "USER app" in text and "pip uninstall -y pip" in text and "xvfb" in text and "fonts-noto-cjk" in text


def test_compose_files_are_hardened_alike():
    for name in ("compose.yaml", "compose.qnap.yaml"):
        text = (ROOT / name).read_text()
        for needed in ("read_only: true", "cap_drop: [ALL]", "no-new-privileges:true", "seccomp=", "init: true"):
            assert needed in text, (name, needed)


def test_runtime_pins_match_the_package_ranges():
    pins = dict(line.split("==") for line in (ROOT / "requirements.txt").read_text().splitlines()
                if "==" in line and not line.startswith("#"))
    pyproject = (ROOT / "pyproject.toml").read_text()
    for name in pins:
        assert f'"{name}>=' in pyproject, name
