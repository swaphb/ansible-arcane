#!/usr/bin/env python3
"""Regression tests for CI Nix installation and --require-nix enforcement."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
WORKFLOWS_DIR = ROOT / ".gitea/workflows"


def load_script_module(name: str, path: Path, *, stub_deps: bool = False) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load module spec from {path}")
    module = importlib.util.module_from_spec(spec)
    if not stub_deps:
        spec.loader.exec_module(module)
        return module

    stubs: dict[str, types.ModuleType] = {}
    for dep in ("yaml", "jinja2"):
        if dep not in sys.modules:
            try:
                __import__(dep)
            except ImportError:
                stub = types.ModuleType(dep)
                if dep == "yaml":
                    stub.YAMLError = Exception  # type: ignore[attr-defined]
                if dep == "jinja2":
                    stub.Environment = object  # type: ignore[attr-defined]
                    stub.FileSystemLoader = object  # type: ignore[attr-defined]
                    stub.StrictUndefined = object  # type: ignore[attr-defined]
                stubs[dep] = stub

    with mock.patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


def find_validation_python() -> str:
    """Return a Python executable that has PyYAML and Jinja2 installed."""
    candidates: list[str] = [sys.executable]
    ansible = shutil.which("ansible-playbook")
    if ansible:
        first_line = Path(ansible).read_text(errors="ignore").splitlines()[0]
        if first_line.startswith("#!"):
            shebang_parts = first_line[2:].strip().split()
            if shebang_parts:
                if Path(shebang_parts[0]).name == "env" and len(shebang_parts) > 1:
                    resolved = shutil.which(shebang_parts[1])
                    if resolved:
                        candidates.append(resolved)
                else:
                    candidates.append(shebang_parts[0])

    for candidate in candidates:
        probe = subprocess.run(
            [candidate, "-c", "import yaml, jinja2"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if probe.returncode == 0:
            return candidate
    raise RuntimeError("could not find a Python interpreter with PyYAML and Jinja2")


def find_ansible_playbook(python_executable: str) -> Path:
    sibling = Path(python_executable).with_name("ansible-playbook")
    if sibling.exists():
        return sibling
    discovered = shutil.which("ansible-playbook")
    if discovered:
        return Path(discovered)
    raise RuntimeError("ansible-playbook is required to run CLI regression tests")


class TestValidateComposeVariantsNixGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.module = load_script_module(
            "validate_compose_variants",
            SCRIPTS_DIR / "validate-compose-variants.py",
            stub_deps=True,
        )

    def test_validate_flake_requires_nix_when_flag_enabled(self) -> None:
        with mock.patch.object(self.module.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "nix is required for flake validation"):
                self.module.validate_flake(require_nix=True)

    def test_validate_flake_allows_missing_nix_by_default(self) -> None:
        with mock.patch.object(self.module.shutil, "which", return_value=None):
            self.module.validate_flake(require_nix=False)

    def test_cli_require_nix_fails_when_nix_is_missing(self) -> None:
        python_executable = find_validation_python()
        ansible_playbook = find_ansible_playbook(python_executable)

        with tempfile.TemporaryDirectory() as tmpdir:
            bin_dir = Path(tmpdir)
            (bin_dir / "ansible-playbook").symlink_to(ansible_playbook)
            env = os.environ.copy()
            env["PATH"] = str(bin_dir)

            result = subprocess.run(
                [python_executable, str(SCRIPTS_DIR / "validate-compose-variants.py"), "--require-nix"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
            )

        self.assertNotEqual(result.returncode, 0, msg=f"expected non-zero exit, stdout={result.stdout!r}")
        self.assertIn("nix is required for flake validation", result.stderr)


class TestUpdateServicePinsNixGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.module = load_script_module(
            "update_service_pins",
            SCRIPTS_DIR / "update-service-pins.py",
        )

    def test_update_flake_lock_requires_nix_when_apply_and_require_nix(self) -> None:
        report: dict[str, dict[str, object]] = {"updated": {}, "unchanged": {}, "skipped": {}}
        with mock.patch.object(self.module.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "nix is required to update flake.lock"):
                self.module.update_flake_lock(apply_changes=True, report=report, require_nix=True)

    def test_update_flake_lock_skips_when_require_nix_is_false(self) -> None:
        report: dict[str, dict[str, object]] = {"updated": {}, "unchanged": {}, "skipped": {}}
        with mock.patch.object(self.module.shutil, "which", return_value=None):
            self.module.update_flake_lock(apply_changes=True, report=report, require_nix=False)
        self.assertIn("nixpkgs", report["skipped"])

    def test_cli_apply_require_nix_fails_when_nix_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as empty_path:
            env = os.environ.copy()
            env["PATH"] = empty_path

            result = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "update-service-pins.py"), "--apply", "--require-nix"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
            )

        self.assertNotEqual(result.returncode, 0, msg=f"expected non-zero exit, stdout={result.stdout!r}")
        self.assertIn("nix is required to update flake.lock", result.stderr)


class TestWorkflowHardening(unittest.TestCase):
    WORKFLOWS = ("validate.yml", "service-updates.yml")

    def test_workflows_do_not_pipe_curl_into_sh_and_verify_nix(self) -> None:
        curl_pipe_sh = re.compile(r"curl[^\n]*\|[^\n]*\bsh\b")
        for filename in self.WORKFLOWS:
            text = (WORKFLOWS_DIR / filename).read_text()
            with self.subTest(workflow=filename):
                self.assertIsNone(
                    curl_pipe_sh.search(text),
                    f"{filename} must not pipe curl directly into sh",
                )
                self.assertIn(
                    "curl -fsSL https://nixos.org/nix/install -o /tmp/nix-install.sh",
                    text,
                )
                self.assertIn("test -s /tmp/nix-install.sh", text)
                self.assertIn("USER=root sh /tmp/nix-install.sh --no-daemon --yes", text)
                self.assertIn("rm -f /tmp/nix-install.sh", text)
                self.assertIn("nix --version", text)
                self.assertRegex(
                    text,
                    r"scripts/validate-compose-variants\.py[^\n]*--require-nix",
                )

    def test_service_updates_workflow_passes_require_nix_to_updater(self) -> None:
        text = (WORKFLOWS_DIR / "service-updates.yml").read_text()
        self.assertRegex(
            text,
            r"scripts/update-service-pins\.py[\s\\]+[^\n]*--apply[^\n]*--require-nix",
        )

    def test_validate_workflow_runs_ci_guard_tests(self) -> None:
        text = (WORKFLOWS_DIR / "validate.yml").read_text()
        self.assertIn("scripts/test-ci-guards.py", text)


class TestRoleRegressionGuards(unittest.TestCase):
    DOCKER_TASK_FILES = (
        ROOT / "roles/arcane/tasks/docker.yml",
        ROOT / "roles/arcane_agent/tasks/docker.yml",
    )

    def test_docker_bootstrap_uses_official_apt_repo_and_verifies_compose_v2(self) -> None:
        for path in self.DOCKER_TASK_FILES:
            text = path.read_text()
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertNotIn("docker-compose-v2", text)
                self.assertIn("https://download.docker.com/linux/{{ ansible_distribution | lower }}", text)
                self.assertIn("/etc/apt/keyrings/docker.asc", text)
                self.assertIn("docker-compose-plugin", text)
                self.assertIn("docker-ce", text)
                self.assertIn("compose", text)
                self.assertIn("version", text)

    def test_agent_readiness_does_not_depend_on_unsupported_healthcheck(self) -> None:
        agent_tasks = (ROOT / "roles/arcane_agent/tasks/agent.yml").read_text()
        agent_compose = (ROOT / "roles/arcane_agent/templates/compose.yml.j2").read_text()
        self.assertNotIn("State.Health.Status", agent_tasks)
        self.assertIn("State.Status", agent_tasks)
        self.assertIn("State.Restarting", agent_tasks)
        self.assertNotIn("healthcheck:", agent_compose)

    def test_validate_service_images_covers_agent_smoke_and_debian_releases(self) -> None:
        module = load_script_module(
            "validate_service_images",
            SCRIPTS_DIR / "validate-service-images.py",
        )
        self.assertEqual(module.DEBIAN_BOOTSTRAP_RELEASES, ("bookworm", "trixie"))
        self.assertTrue(callable(module.smoke_test_agent_image))
        self.assertTrue(callable(module.smoke_test_debian_docker_bootstrap))



class TestContainerdImageStoreTasks(unittest.TestCase):
    """Run each role's containerd_image_store.yml against a scratch daemon.json
    with a fake docker CLI and a simulated Restart Docker handler."""

    ROLES = (("arcane", "arcane"), ("arcane_agent", "arcane_agent"))
    ACTIVE = "active"
    INACTIVE = "inactive"
    DOWN = "down"

    FAKE_DOCKER = """#!/bin/sh
state=$(cat "$FAKE_DOCKER_STATE")
case "$state" in
  active) echo "[[driver-type io.containerd.snapshotter.v1]]" ;;
  inactive) echo "[[Backing Filesystem extfs] [Supports d_type true] [Using metacopy false] [Native Overlay Diff true]]" ;;
  *) echo "Cannot connect to the Docker daemon" >&2; exit 1 ;;
esac
"""

    PLAYBOOK = """- hosts: localhost
  gather_facts: false
  tasks:
    - name: Configure Docker containerd image store
      ansible.builtin.include_tasks:
        file: {tasks_file}
        apply:
          tags: [always]
      tags: [always]
  handlers:
    - name: Restart Docker
      ansible.builtin.shell: |
        if grep -q '"containerd-snapshotter": true' "{daemon_json}"; then echo active > "{state}"; fi
        echo restart >> "{restarts}"
"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.python = find_validation_python()
        cls.ansible_playbook = find_ansible_playbook(cls.python)

    def run_fixture(
        self,
        role: str,
        prefix: str,
        tmp: Path,
        *,
        flag: object,
        state: str,
        daemon_json: str | None,
        mode: int = 0o600,
        extra_args: tuple[str, ...] = (),
    ) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text(self.FAKE_DOCKER)
        docker.chmod(0o755)
        state_file = tmp / "docker-state"
        state_file.write_text(state)
        restarts = tmp / "restarts"
        daemon_path = tmp / "etc-docker" / "daemon.json"
        daemon_path.parent.mkdir()
        if daemon_json is not None:
            daemon_path.write_text(daemon_json)
            daemon_path.chmod(mode)
        playbook = tmp / "fixture.yml"
        playbook.write_text(self.PLAYBOOK.format(
            tasks_file=ROOT / f"roles/{role}/tasks/containerd_image_store.yml",
            daemon_json=daemon_path,
            state=state_file,
            restarts=restarts,
        ))
        extra_vars = tmp / "vars.json"
        extra_vars.write_text(json.dumps({
            f"{prefix}_containerd_image_store": flag,
            f"{prefix}_docker_daemon_json_path": str(daemon_path),
            "ansible_python_interpreter": self.python,
        }))
        env = os.environ.copy()
        env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
        env["FAKE_DOCKER_STATE"] = str(state_file)
        env.pop("ANSIBLE_CONFIG", None)
        env["ANSIBLE_LOCALHOST_WARNING"] = "False"
        env["ANSIBLE_NOCOLOR"] = "1"
        result = subprocess.run(
            [str(self.ansible_playbook), "-i", "localhost,", "-c", "local", str(playbook),
             "-e", f"@{extra_vars}", *extra_args],
            cwd=tmp,
            env=env,
            capture_output=True,
            text=True,
        )
        return result, daemon_path, restarts

    @staticmethod
    def restart_count(restarts: Path) -> int:
        return len(restarts.read_text().split()) if restarts.exists() else 0

    def test_enable_preserves_unrelated_config_and_0600_mode(self) -> None:
        original = {
            "log-driver": "json-file",
            "proxies": {"http-proxy": "http://user:pass@proxy.example.test:3128"},
            "features": {"buildkit": True},
        }
        for role, prefix in self.ROLES:
            with self.subTest(role=role), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                result, daemon_path, restarts = self.run_fixture(
                    role, prefix, tmp, flag=True, state=self.INACTIVE, daemon_json=json.dumps(original), mode=0o600,
                )
                self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
                merged = json.loads(daemon_path.read_text())
                self.assertEqual(merged["log-driver"], "json-file")
                self.assertEqual(merged["proxies"], original["proxies"])
                self.assertEqual(merged["features"], {"buildkit": True, "containerd-snapshotter": True})
                self.assertEqual(daemon_path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(self.restart_count(restarts), 1)

    def test_retry_restarts_when_setting_written_but_backend_inactive(self) -> None:
        written = json.dumps({"features": {"containerd-snapshotter": True}}, indent=2) + "\n"
        for role, prefix in self.ROLES:
            with self.subTest(role=role), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                result, daemon_path, restarts = self.run_fixture(
                    role, prefix, tmp, flag=True, state=self.INACTIVE, daemon_json=written,
                )
                self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
                self.assertEqual(daemon_path.read_text(), written)
                self.assertEqual(self.restart_count(restarts), 1)

    def test_active_backend_with_setting_present_is_not_restarted(self) -> None:
        written = json.dumps({"features": {"containerd-snapshotter": True}}, indent=2) + "\n"
        for role, prefix in self.ROLES:
            with self.subTest(role=role), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                result, daemon_path, restarts = self.run_fixture(
                    role, prefix, tmp, flag=True, state=self.ACTIVE, daemon_json=written,
                )
                self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
                self.assertEqual(daemon_path.read_text(), written)
                self.assertEqual(self.restart_count(restarts), 0)
                self.assertRegex(result.stdout, r"localhost\s*:.*changed=0 ")

    def test_already_active_backend_pins_setting_without_restart(self) -> None:
        for role, prefix in self.ROLES:
            with self.subTest(role=role), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                result, daemon_path, restarts = self.run_fixture(
                    role, prefix, tmp, flag=True, state=self.ACTIVE, daemon_json='{"log-level": "warn"}', mode=0o640,
                )
                self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
                self.assertEqual(
                    json.loads(daemon_path.read_text()),
                    {"log-level": "warn", "features": {"containerd-snapshotter": True}},
                )
                self.assertEqual(daemon_path.stat().st_mode & 0o777, 0o640)
                self.assertEqual(self.restart_count(restarts), 0)

    def test_tag_limited_run_fails_when_backend_inactive(self) -> None:
        for role, prefix in self.ROLES:
            with self.subTest(role=role), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                result, daemon_path, restarts = self.run_fixture(
                    role, prefix, tmp, flag=True, state=self.INACTIVE, daemon_json="{}", extra_args=("--tags", "arcane"),
                )
                self.assertNotEqual(result.returncode, 0, msg=result.stdout)
                self.assertIn("excludes the Docker setup tasks", result.stdout)
                self.assertEqual(daemon_path.read_text(), "{}")
                self.assertEqual(self.restart_count(restarts), 0)

    def test_tag_limited_run_passes_when_backend_active_or_docker_absent(self) -> None:
        for state in (self.ACTIVE, self.DOWN):
            for role, prefix in self.ROLES:
                with self.subTest(role=role), tempfile.TemporaryDirectory() as tmpdir:
                    tmp = Path(tmpdir)
                    result, daemon_path, restarts = self.run_fixture(
                        role, prefix, tmp, flag=True, state=state, daemon_json="{}", extra_args=("--tags", "agent,arcane"),
                    )
                    self.assertEqual(result.returncode, 0, msg=f"{state}: {result.stdout}{result.stderr}")
                    self.assertEqual(daemon_path.read_text(), "{}")
                    self.assertEqual(self.restart_count(restarts), 0)

    def test_daemon_json_contents_never_appear_in_output(self) -> None:
        sentinel = "SENTINEL_SECRET_VALUE"
        proxy = f"http://user:{sentinel}@proxy.example:3128"
        scenarios = (
            ("enable", self.INACTIVE, {"proxies": {"http-proxy": proxy}}),
            ("retry", self.INACTIVE, {"proxies": {"http-proxy": proxy}, "features": {"containerd-snapshotter": True}}),
            ("already-active", self.ACTIVE, {"proxies": {"http-proxy": proxy}}),
        )
        expected = {"proxies": {"http-proxy": proxy}, "features": {"containerd-snapshotter": True}}
        for args in (("--check", "--diff"), ("-vvv",), ("--diff", "-vvv")):
            for scenario, state, original in scenarios:
                for role, prefix in self.ROLES:
                    with self.subTest(role=role, scenario=scenario, args=args), tempfile.TemporaryDirectory() as tmpdir:
                        tmp = Path(tmpdir)
                        original_text = json.dumps(original)
                        result, daemon_path, restarts = self.run_fixture(
                            role, prefix, tmp, flag=True, state=state, daemon_json=original_text, mode=0o600,
                            extra_args=args,
                        )
                        output = result.stdout + result.stderr
                        self.assertEqual(result.returncode, 0, msg=output.replace(sentinel, "<redacted>"))
                        self.assertNotIn(sentinel, output)
                        self.assertEqual(daemon_path.stat().st_mode & 0o777, 0o600)
                        if "--check" in args:
                            self.assertEqual(daemon_path.read_text(), original_text)
                        else:
                            self.assertEqual(json.loads(daemon_path.read_text()), expected)

    def test_invalid_daemon_json_fails_without_echoing_contents(self) -> None:
        sentinel = "SENTINEL_SECRET_VALUE"
        for bad in (f'["http://user:{sentinel}@proxy.example:3128"]', f'{{"http-proxy": "http://user:{sentinel}@proxy'):
            for role, prefix in self.ROLES:
                with self.subTest(role=role, bad=bad[:12]), tempfile.TemporaryDirectory() as tmpdir:
                    tmp = Path(tmpdir)
                    result, daemon_path, restarts = self.run_fixture(
                        role, prefix, tmp, flag=True, state=self.INACTIVE, daemon_json=bad, extra_args=("-vvv",),
                    )
                    output = result.stdout + result.stderr
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn(sentinel, output)
                    self.assertEqual(daemon_path.read_text(), bad)
                    self.assertEqual(self.restart_count(restarts), 0)

    def test_flag_accepts_string_forms_and_rejects_typos(self) -> None:
        for role, prefix in self.ROLES:
            with self.subTest(role=role), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                result, daemon_path, restarts = self.run_fixture(
                    role, prefix, tmp, flag="ture", state=self.INACTIVE, daemon_json="{}",
                )
                self.assertNotEqual(result.returncode, 0, msg=result.stdout)
                self.assertIn(f"{prefix}_containerd_image_store must be true or false", result.stdout)
                self.assertEqual(daemon_path.read_text(), "{}")
        for value, expect_enabled in (("false", False), ("False", False), (False, False), ("true", True)):
            for role, prefix in self.ROLES:
                with self.subTest(role=role), tempfile.TemporaryDirectory() as tmpdir:
                    tmp = Path(tmpdir)
                    result, daemon_path, restarts = self.run_fixture(
                        role, prefix, tmp, flag=value, state=self.INACTIVE, daemon_json="{}",
                    )
                    self.assertEqual(result.returncode, 0, msg=f"{value!r}: {result.stdout}{result.stderr}")
                    self.assertEqual(daemon_path.read_text() != "{}", expect_enabled, msg=repr(value))
                    self.assertEqual(self.restart_count(restarts), 1 if expect_enabled else 0, msg=repr(value))

if __name__ == "__main__":
    unittest.main()
