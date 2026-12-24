#!/usr/bin/env python3
"""Integration test: self-update a Remote Agent that shares a sidecar's network namespace.

Renders the role's agent Compose template, starts it next to a throwaway Arcane
Manager on the local Docker daemon, triggers an update from the Manager, and
checks which container the updater replaced.

The Pangolin image only holds the network namespace (it runs `sleep`), so this
test does not cover the Pangolin tunnel itself. It needs Docker with the Compose
v2 plugin, ansible-playbook, registry access, PyYAML, Jinja2, and a host with no Arcane containers.
The agent mounts the Docker socket, so run it on a disposable or development host.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parent.parent
PROJECT = "arcane-selfupdate-test"
AGENT = "arcane-agent"
SIDECAR = "arcane-agent-pangolin"
MANAGER = "arcane-selfupdate-test-manager"
AGENT_IMAGE = "ghcr.io/getarcaneapp/agent"


def load_renderer():
    spec = importlib.util.spec_from_file_location("variants", ROOT / "scripts/validate-compose-variants.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.render_agent


def docker(*args: str, check: bool = True) -> str:
    result = subprocess.run(["docker", *args], capture_output=True, text=True)
    if check and result.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def inspect(name: str) -> dict | None:
    result = subprocess.run(["docker", "inspect", name], capture_output=True, text=True)
    return json.loads(result.stdout)[0] if result.returncode == 0 else None


def identity(name: str) -> tuple[str, str, str]:
    data = inspect(name)
    if data is None:
        raise RuntimeError(f"{name} no longer exists")
    return data["Id"], data["State"]["StartedAt"], data["Config"]["Image"]


def role_version(pinned: str, workdir: Path) -> str:
    """Run the role's real self-update tasks and return the version it would deploy."""
    output = workdir / "effective-version"
    playbook = workdir / "playbook.yml"
    playbook.write_text(yaml.safe_dump([{
        "hosts": "localhost",
        "connection": "local",
        "gather_facts": False,
        "vars": {"arcane_agent_version": pinned},
        "tasks": [
            {"ansible.builtin.include_role": {"name": "arcane_agent", "tasks_from": "self_update"}},
            {"ansible.builtin.copy": {"content": "{{ arcane_agent_effective_version }}", "dest": str(output)}},
        ],
    }]))
    result = subprocess.run(
        ["ansible-playbook", "-i", "localhost,", str(playbook)],
        capture_output=True, text=True, env={**os.environ, "ANSIBLE_ROLES_PATH": str(ROOT / "roles")},
    )
    require(result.returncode == 0, f"role tasks failed: {result.stdout[-2000:]}{result.stderr[-2000:]}")
    return output.read_text()


def wait_for(description: str, probe, timeout: int = 180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(2)
    raise RuntimeError(f"timed out waiting for {description}")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def run(args: argparse.Namespace, workdir: Path) -> None:
    compose_file = workdir / "compose.yml"
    agent_log = workdir / "agent.log"
    api_key = "arc_" + secrets.token_hex(32)

    compose = load_renderer()({
        "arcane_agent_version": args.agent_version,
        "arcane_agent_network_name": PROJECT,
        "arcane_agent_manager_api_url": "http://arcane-manager:3552",
    })
    sidecar = compose["services"]["pangolin-client"]
    del sidecar["command"]
    sidecar["entrypoint"] = ["sleep", "infinity"]
    if args.without_label:
        compose["services"][AGENT].get("labels", {}).pop("com.getarcaneapp.arcane", None)
    compose["services"]["manager"] = {
        "image": f"ghcr.io/getarcaneapp/manager:{args.manager_version}",
        "container_name": MANAGER,
        "networks": {"arcane-agent-pangolin": {"aliases": ["arcane-manager"]}},
        "ports": ["127.0.0.1::3552"],
        # The agent's label lookup must not find this co-located Manager.
        "labels": {"com.getarcaneapp.arcane": "false"},
        "environment": {
            "ARCANE_APP_URL": "http://arcane-manager:3552",
            "ARCANE_ENCRYPTION_KEY": secrets.token_hex(32),
            "ARCANE_ADMIN_STATIC_API_KEY": api_key,
        },
    }

    def write_compose() -> None:
        compose_file.write_text(yaml.safe_dump(compose))

    def up(*services: str) -> None:
        docker("compose", "-p", PROJECT, "-f", str(compose_file), "up", "-d", *services)

    write_compose()
    up("manager")
    address = docker("port", MANAGER, "3552").splitlines()[0]

    def api(method: str, path: str, body: dict | None = None) -> dict:
        request = urllib.request.Request(
            f"http://{address}/api{path}",
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"X-API-Key": api_key, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"{method} {path} returned {error.code}: {error.read().decode()[:500]}") from error

    def manager_ready() -> bool:
        try:
            api("GET", "/agents")
            return True
        except (RuntimeError, urllib.error.URLError, ConnectionError, json.JSONDecodeError):
            return False

    wait_for("the Manager API", manager_ready)
    environment_id = api("POST", "/agents", {"name": "selfupdate-test"})["data"]["id"]
    token = api("POST", f"/agents/{environment_id}/deployment")["data"]["enrollmentToken"]
    compose["services"][AGENT]["environment"]["ARCANE_AGENT_TOKEN"] = token
    write_compose()
    up()

    def online() -> bool:
        return api("GET", f"/agents/{environment_id}")["data"]["status"] == "online"

    wait_for("the agent to connect", online)
    sidecar_before = identity(SIDECAR)
    agent_before = identity(AGENT)

    with agent_log.open("w") as log:
        follower = subprocess.Popen(["docker", "logs", "-f", AGENT], stdout=log, stderr=log)
        api("POST", f"/agents/{environment_id}/system/upgrade", {"targetVersion": args.target_version})

        def selected() -> re.Match | None:
            plain = re.sub(r"\x1b\[[0-9;]*m", "", agent_log.read_text())
            return re.search(r"Pulling upgrader image.*?containerName=(\S+) image=(\S+)", plain)

        match = wait_for("the updater to select a container", selected)
        follower.terminate()

    name, image = match.group(1), match.group(2).strip('"')
    print(f"updater selected containerName={name} image={image}")
    require(name == AGENT, f"updater selected {name}, expected {AGENT}")
    expected = f"{AGENT_IMAGE}:{args.target_version}"
    require(image == expected, f"updater pulls {image}, expected {expected}")

    def replaced() -> bool:
        data = inspect(AGENT)
        return bool(data and data["Id"] != agent_before[0] and data["State"]["Running"]
                    and data["Config"]["Image"] == expected)

    wait_for("the agent container to be replaced", replaced, timeout=600)
    wait_for("the updated agent to reconnect", online)
    require(identity(SIDECAR) == sidecar_before, "the update changed the sidecar")
    print(f"agent replaced with {expected}, reconnected, sidecar unchanged")

    def upgrader_finished() -> bool:
        names = docker("ps", "-a", "--format", "{{.Names}}").splitlines()
        return not any(n.startswith((f"{AGENT}-upgrader-", f"{AGENT}-old-")) for n in names)

    # Rerunning Compose while the upgrader is still working restores the old agent.
    wait_for("the upgrader to finish", upgrader_finished)
    require(inspect(AGENT)["Config"]["Image"] == expected, "the upgrader rolled the agent back")

    # A rerun with the old pin must not downgrade: the database is already migrated.
    version = role_version(args.agent_version, workdir)
    require(version == args.target_version, f"a rerun would deploy {version} over {args.target_version}")
    compose["services"][AGENT]["image"] = f"{AGENT_IMAGE}:{version}"
    write_compose()
    up()
    wait_for("the agent to reconnect after a rerun", online)
    require(identity(SIDECAR) == sidecar_before, "the rerun changed the sidecar")
    labels = inspect(AGENT)["Config"]["Labels"]
    require(labels.get("com.getarcaneapp.arcane") == "true", "the rerun dropped the label")
    print(f"rerun applied {identity(AGENT)[2]}, reconnected, sidecar unchanged")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent-version", default="v3.2.1")
    parser.add_argument("--manager-version", default="v3.2.1")
    parser.add_argument("--target-version", default="v3.5.0")
    parser.add_argument("--without-label", action="store_true", help="drop the fix to reproduce the bug")
    args = parser.parse_args()

    existing = docker("ps", "-a", "--format", "{{.Names}}").splitlines()
    for label in ("com.getarcaneapp.arcane", "com.getarcaneapp.arcane.agent"):
        existing_arcane = docker("ps", "-a", "--filter", f"label={label}=true", "--format", "{{.Names}}")
        require(not existing_arcane, f"refusing to run: Arcane containers already exist: {existing_arcane}")
    for name in (AGENT, SIDECAR, MANAGER):
        require(name not in existing, f"refusing to run: container {name} already exists")

    with tempfile.TemporaryDirectory() as directory:
        workdir = Path(directory)
        try:
            run(args, workdir)
        except Exception:
            for name in (AGENT, MANAGER):
                logs = subprocess.run(["docker", "logs", "--tail", "25", name], capture_output=True, text=True)
                output = re.sub(r"arc_[A-Za-z0-9_]+", "<REDACTED>", logs.stdout + logs.stderr)
                print(f"--- {name} logs ---\n{output}", file=sys.stderr)
            raise
        finally:
            compose_file = workdir / "compose.yml"
            if compose_file.exists():
                docker("compose", "-p", PROJECT, "-f", str(compose_file), "down", "-v", "--remove-orphans", check=False)
    print("PASS")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as error:
        print(f"FAIL: {error}", file=sys.stderr)
        raise SystemExit(1)
