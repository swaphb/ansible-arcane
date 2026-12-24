# Self-hosted Arcane with Ansible

## TL;DR

> This repository provides two separate Ansible playbooks and roles with zero external Galaxy dependencies: `arcane-manager.yml` (`roles/arcane`) provisions a non-root `arcane` user, hardens the host with Fail2ban, unattended security updates, and dynamic UFW rules, optionally installs Docker, and deploys [Arcane Manager](https://getarcane.app) (`v3.4.2`) with optional Pangolin Newt (`1.22.2`) and machine client (`0.24.3`) sidecars; `arcane-agents.yml` (`roles/arcane_agent`) bootstraps remote Docker hosts with Arcane Remote Agents (`v3.4.2`) routed through a Pangolin CLI sidecar (`0.24.3`) with DNS override and no published host ports.

---

Ansible roles and playbooks for deploying Arcane Manager and Arcane Remote Agents with Docker Compose on Debian, Ubuntu, or RHEL-family Linux hosts.

## Requirements

Control machine:

- [Nix](https://nixos.org) with flakes enabled (`nix develop` provides Ansible, Python with `PyYAML` and `Jinja2`, `openssh`, `make`, `gitleaks`, `pre-commit`, `openssl`, and `git`), or Ansible Core 2.15 or newer installed locally
- SSH access to target hosts (`root` for initial manager LXC bootstrap, then `arcane`; existing SSH user with `sudo` for remote Docker hosts)

Target hosts:

- Debian 12/13 or Ubuntu 22.04/24.04 when Docker auto-installation is enabled (`arcane_install_docker: true` or `arcane_agent_install_docker: true`); RHEL-family hosts require Docker Engine and the Compose v2 plugin pre-installed with Docker auto-installation disabled
- For Proxmox LXC targets: nesting enabled (`features: nesting=1`), plus `/dev/net/tun` passed through (`pct set <CTID> --dev0 /dev/net/tun`) whenever a Pangolin machine client sidecar is enabled

## Quick start: Arcane Manager

1. Copy the example manager inventory and group variables, then set your host IP, `arcane_app_url`, and any firewall or Pangolin settings:

   ```bash
   cp inventory/manager.yml.example inventory/manager.yml
   cp group_vars/arcane_manager.yml.example group_vars/arcane_manager.yml
   $EDITOR inventory/manager.yml
   $EDITOR group_vars/arcane_manager.yml
   ```

2. If storing secrets (such as `arcane_newt_secret`, `arcane_pangolin_client_secret`, or `arcane_encryption_key`) in `group_vars/arcane_manager.yml`, encrypt the file with Ansible Vault:

   ```bash
   ansible-vault encrypt group_vars/arcane_manager.yml
   ```

3. Run the initial bootstrap against a fresh LXC as `root` using `make manager-bootstrap` (or shorthand `make bootstrap`). This installs `sudo`, creates the `arcane` user with passwordless `sudo`, syncs `/root/.ssh/authorized_keys`, hardens the host, and starts Arcane Manager:

   ```bash
   make manager-bootstrap VAULT=1
   # Or equivalently:
   make manager-deploy BOOTSTRAP=1 VAULT=1
   ```

> [!NOTE]
> `BOOTSTRAP=1` (and `make manager-bootstrap`) connects as `root` for initial provisioning. All subsequent manager `make` commands default to the `arcane` user.

4. Run subsequent checks and deployments as `arcane` (omit `VAULT=1` if `group_vars/arcane_manager.yml` is not encrypted):

   ```bash
   make manager-ping VAULT=1
   make manager-check VAULT=1
   make manager-deploy VAULT=1
   ```

5. Retrieve Arcane's generated initial admin password on first boot (username `arcane`):

   ```bash
   sudo docker compose -f /opt/arcane/compose.yml cp arcane:/app/data/initial-admin-password .
   ```

## Quick start: Arcane Remote Agents

`arcane-agents.yml` (`roles/arcane_agent`) is independent from the manager host-hardening role and targets existing remote Docker hosts in the `arcane_agents` group.

1. Copy the example agent inventory and group variables, then set your remote Docker hosts, `arcane_agent_manager_api_url`, `arcane_agent_token`, and Pangolin machine client credentials:

   ```bash
   cp inventory/agents.yml.example inventory/agents.yml
   cp group_vars/arcane_agents.yml.example group_vars/arcane_agents.yml
   $EDITOR inventory/agents.yml
   $EDITOR group_vars/arcane_agents.yml
   ```

2. Encrypt `group_vars/arcane_agents.yml` with Ansible Vault. Per-host secrets go in encrypted `host_vars` files, covered in Per-host variables below:

   ```bash
   ansible-vault encrypt group_vars/arcane_agents.yml
   ```

3. Test connectivity, preview changes, and deploy agents (use `LIMIT=<host>` to target a single host, or `AGENTS_USER=<user>` to override the inventory `ansible_user`):

   ```bash
   make agents-ping VAULT=1
   make agents-check VAULT=1
   make agents-deploy VAULT=1
   ```

By default, `roles/arcane_agent` runs `docker.io/fosrl/pangolin-cli` (`0.24.3`) on a dedicated `arcane-agent-pangolin` Docker bridge network with DNS override enabled (`--override-dns=true` and `PANGOLIN_OVERRIDE_DNS: "true"`). `arcane-agent` attaches via `network_mode: "service:pangolin-client"` so all traffic to the Arcane Manager traverses the WireGuard tunnel and uses Pangolin's DNS resolver without publishing any host ports. The role persists the agent's encrypted key in the `arcane-agent-data` named volume and verifies that the `arcane-agent` container reaches and remains in the `running` state without restarting.

> [!IMPORTANT]
> When `arcane_agent_pangolin_enabled: true`, the target host must expose `/dev/net/tun`. On Proxmox LXC, pass the device through from the Proxmox host with `pct set <CTID> --dev0 /dev/net/tun`. For Proxmox LXC agent targets, set `arcane_agent_lxc_mode: true` to configure `pid: host` and mount `/proc:/proc`.

#### Per-host variables

Variables in `host_vars/<inventory hostname>.yml` apply to one host and override the same variable in `group_vars/arcane_agents.yml`. Use them for values that differ per host: `arcane_agent_token`, `arcane_agent_pangolin_client_id`, `arcane_agent_pangolin_client_secret`, and `arcane_agent_lxc_mode`. Ansible loads the file automatically, so no flag or playbook change is needed.

1. Create the Pangolin machine client for the host first (Clients, then Machine, then Create Client). Copy the ID and secret immediately, because the secret is shown only once. Use one client per host so a single host can be revoked without affecting the others, and do not reuse the Arcane Manager's client, since two machines connecting with the same credentials displace each other.
2. Copy the example, naming the file after the host as it appears in `inventory/agents.yml` (the inventory hostname, not the IP address):

   ```bash
   cp host_vars/docker-host-1.yml.example host_vars/docker-host-1.yml
   $EDITOR host_vars/docker-host-1.yml
   ansible-vault encrypt host_vars/docker-host-1.yml
   ```

3. Confirm the merged values without deploying. This prints the host's variables, secrets included, so run it only in a private terminal:

   ```bash
   ansible-inventory -i inventory/agents.yml --host docker-host-1 --ask-vault-pass
   ```

`host_vars/*.yml` is gitignored, so only the `.example` file is committed. Variables set inline on a host in `inventory/agents.yml` sit at the same precedence level as `host_vars` or slightly higher, so avoid defining the same variable in both places. The Pangolin machine client also needs a role that grants access to the Arcane Manager resource, or the sidecar connects but the agent cannot reach the manager.

#### Troubleshooting agent connectivity

The role creates `/opt/arcane-agent` as `root:root` with mode `0750` and writes `compose.yml` with mode `0600`, because it contains secrets. Inspect it with `sudo`:

```bash
sudo sh -c 'cd /opt/arcane-agent && docker compose ps -a && docker compose logs --tail=60 --no-color'
```

A sidecar log line of `No olm found with that olmId` means the Pangolin server has no machine client with the configured `arcane_agent_pangolin_client_id`. Check the ID against Clients, then Machine in the Pangolin dashboard, and confirm `arcane_agent_pangolin_endpoint` is the same server where the client was created.

#### Updating agents from the Manager

With the Pangolin sidecar enabled, `arcane-agent` shares the sidecar's network namespace, so its hostname resolves to the sidecar. The role labels the agent `com.getarcaneapp.arcane: "true"` so that Arcane 3.2.x updates the agent and not the sidecar. Arcane 3.3.0 and later also find the agent without this label.

For an agent deployed before the label was added, rerun `make agents-deploy` once, then start the update from the Manager.

After a Manager-initiated update:

- A later run keeps the newer agent version instead of applying an older `arcane_agent_version`, which cannot open the migrated database. Update the pin to match.
- A run fails while the updater is still working, because recreating the stack then can restore the old agent. Rerun after it finishes.

The label lookup takes the first running container that carries the label. If the same Docker host also runs another labeled container, such as an Arcane Manager, a 3.2.x agent can still select the sidecar. Set `arcane_agent_version` to `v3.3.0` or later on that host.

To test the update flow on a development Docker host with no Arcane containers, run the following in `nix develop`. It takes a few minutes, mounts the Docker socket, and does not exercise the Pangolin tunnel:

```bash
python3 scripts/test-agent-self-update.py
python3 scripts/test-agent-self-update.py --without-label   # reproduces the bug and fails
```

## Manager deployment modes

`arcane_lxc_mode` switches the manager Compose definition between Arcane's two supported host layouts:

- **LXC mode** (`arcane_lxc_mode: true`, default): mounts `/sys/fs/cgroup:/sys/fs/cgroup:ro` per Arcane's [LXC container guide](https://getarcane.app/docs/get-started/lxc-container).
- **Standard VM or bare-metal mode** (`arcane_lxc_mode: false`): sets `cgroup: host` on the `arcane` container per Arcane's [standard installation guide](https://getarcane.app/docs/get-started/installation).

When `arcane_encryption_key` is left empty, the role generates a 32-byte hex key on first run and persists it at `/opt/arcane/secrets/encryption-key` (`mode: 0600`). The container runs with `PUID` and `PGID` matched to the `arcane` user and waits for `/api/health` to return HTTP 200 before completing.

## Host hardening and dynamic UFW rules

These controls apply only to `roles/arcane` (manager hosts):

- **Fail2ban** (`arcane_fail2ban_enabled: true`): configures an SSH jail using the `systemd` backend, incremental ban time, and `ufw` banaction when UFW is enabled (or `nftables-multiport` otherwise).
- **Automatic security updates** (`arcane_unattended_upgrades_enabled: true`): installs and configures `unattended-upgrades` for Debian and Ubuntu security origins with automatic reboot disabled by default.
- **UFW** (`arcane_ufw_enabled: true`): sets default incoming and routed policies to `deny` and outgoing to `allow`, pre-allows SSH (`arcane_ssh_port`) before enabling the firewall, and allows `arcane_port/tcp` automatically only when Newt is disabled.

Supply additional firewall rules dynamically with `arcane_ufw_rules`:

```yaml
arcane_ufw_allow_arcane_port: false
arcane_ufw_rules:
  - rule: allow
    direction: in
    port: "3552"
    proto: tcp
    from_ip: 192.168.1.0/24
    comment: "Arcane UI from LAN"
  - rule: limit
    port: "22"
    proto: tcp
    from_ip: 192.168.1.0/24
    comment: "Rate-limited SSH from LAN"
  - rule: allow
    port: "8000:8010"
    proto: tcp
    from_ip: 10.0.0.0/8
    comment: "App range from internal network"
```

Re-apply only UFW rules with:

```bash
make manager-ufw VAULT=1
```

## Optional Pangolin Newt exposure and private resource access (Manager)

Set `arcane_newt_enabled: true` to run a Newt sidecar (`1.22.2`) alongside Arcane Manager on an internal `arcane-newt` Docker bridge. In this mode, neither container publishes host ports, `arcane_ufw_allow_arcane_port` defaults to `false`, and Newt credentials are mounted as a root-only Compose secret (`/opt/arcane/secrets/newt-config.json`).

Create a Newt site in Pangolin, point your Pangolin HTTP resource at `arcane:3552`, and set:

```yaml
arcane_newt_enabled: true
arcane_newt_version: "1.22.2"
arcane_newt_pangolin_endpoint: https://pangolin.example.com
arcane_newt_id: site-id-from-pangolin
arcane_newt_secret: "{{ vault_arcane_newt_secret }}"
arcane_app_url: https://arcane.example.com
```

To let Arcane Manager reach remote Pangolin private resources over zero-trust tunnels, enable the Pangolin machine client sidecar (`fosrl/pangolin-cli` pinned to `0.24.3`). Arcane attaches via `network_mode: "service:pangolin-client"` so it shares the WireGuard tunnel and private DNS directly without host networking or published host ports (when Newt is enabled, `pangolin-client` joins `arcane-newt` with the `arcane` network alias so Newt still targets `arcane:3552`):

```yaml
arcane_pangolin_client_enabled: true
arcane_pangolin_cli_version: "0.24.3"
arcane_pangolin_client_endpoint: https://pangolin.example.com
arcane_pangolin_client_id: machine-client-id-from-pangolin
arcane_pangolin_client_secret: "{{ vault_arcane_pangolin_client_secret }}"
```

## Optional containerd image store for image patching

Arcane's image vulnerability patching requires Docker's containerd image store. Set `arcane_containerd_image_store: true` for manager hosts or `arcane_agent_containerd_image_store: true` for agent hosts to enable it. Both default to `false`, which leaves `/etc/docker/daemon.json` and the Docker service untouched.

The flag accepts `true` or `false`, including the strings `"true"` and `"false"` that `-e` produces, and the run fails on any other value. When enabled, the role runs these steps after its Docker setup tasks, so Docker is already installed (`arcane_install_docker` or `arcane_agent_install_docker`) or found running, and before any Compose stack is started:

1. Asks Docker which storage backend is active with `docker info --format '{{ .DriverStatus }}'`.
2. Reads `/etc/docker/daemon.json` (`arcane_docker_daemon_json_path` or `arcane_agent_docker_daemon_json_path`) if it exists, merges `"features": {"containerd-snapshotter": true}` into it, and keeps every other key. The file is written only when the merged result differs, and is then rewritten as indented JSON. An existing file keeps its owner, group, and mode, so a root-only `0600` file stays root-only; a new file is created as `root:root` with mode `0600`. The run fails if the existing file is not a JSON object. Because `daemon.json` can hold authenticated proxy URLs or logging credentials, the tasks that read, merge, and write it use `no_log` and suppress diffs, so its contents never appear in Ansible output, including `make manager-check` or `make agents-check` (`--check --diff`) and verbose runs. The role reports only whether the setting will be added and whether a restart is needed.
3. Restarts Docker through a handler when the containerd image store is not already active, and flushes handlers immediately so the restart completes before the Arcane Manager or agent stack is deployed. The decision uses the live backend rather than whether the file changed, so a retry after an interrupted run, or a host where the setting was written by hand without a restart, still gets the restart. A host already on the containerd image store, such as a fresh Docker Engine 29.0+ install, is never restarted; the setting is only written to pin it.
4. Checks that `docker info` reports `io.containerd.snapshotter.v1` and fails the run otherwise.

The check runs on every run, including tag-limited ones such as `make manager-arcane`, `make manager-ufw`, or `--tags agent`, which skip the Docker setup tasks. Those runs pass when the containerd image store is already active or Docker is not installed yet, and fail with a clear message when Docker is running on another backend, because activating it needs the Docker setup tasks. Run the full playbook (`make manager-deploy` or `make agents-deploy`) once to activate it.

Enable it for a single run from the command line with the `CONTAINERD_IMAGE_STORE` Makefile toggle, or pass the variable yourself through `EXTRA_ARGS`:

```bash
make manager-deploy CONTAINERD_IMAGE_STORE=1 VAULT=1
make agents-deploy CONTAINERD_IMAGE_STORE=1 VAULT=1
make agents-deploy VAULT=1 EXTRA_ARGS='-e arcane_agent_containerd_image_store=true'
```

Setting the variable back to `false` does not remove the setting from `daemon.json`, because switching back would hide every image and container created since. To revert, delete the `containerd-snapshotter` entry from `/etc/docker/daemon.json` by hand and restart Docker.

> [!WARNING]
> Per Docker's [containerd image store documentation](https://docs.docker.com/engine/storage/containerd/), switching storage backends hides the images and containers created with the other backend. On an existing Docker host that uses `overlay2`, they stay on disk but Docker shows them as missing until you switch back, so other containers on the host must be recreated and their images pulled again. Push local-only images to a registry or export them with `docker save` first. The role's own `docker compose up` step recreates the Arcane Manager or agent containers afterwards. Docker's page describes images and containers as hidden and does not mention named volumes, so back up the `arcane-data` or `arcane-agent-data` volume before switching as a precaution. The activating run also restarts Docker, which briefly stops every container on the host.

> [!NOTE]
> Docker Engine 29.0 and later uses the containerd image store by default on fresh installations, but upgraded hosts keep `overlay2` until it is enabled. On a fresh 29.0+ host the backend is already active, so the role writes the setting without restarting Docker. Docker's documentation does not cover LXC, and this setting has not been verified on Proxmox LXC targets, so enable it on one LXC host first. The `docker info` check fails the run if Docker does not switch.

## Key variables

### Manager role (`roles/arcane`)

| Variable | Default | Purpose |
|---|---|---|
| `arcane_lxc_mode` | `true` | `true` for LXC (`/sys/fs/cgroup:ro`), `false` for standard VM (`cgroup: host`) |
| `arcane_install_docker` | `true` | Install Docker Engine and the Compose v2 plugin from Docker's official APT repository on Debian/Ubuntu |
| `arcane_containerd_image_store` | `false` | Enable Docker's containerd image store in `/etc/docker/daemon.json` so Arcane can patch image vulnerabilities (restarts Docker when it is not already active) |
| `arcane_docker_daemon_json_path` | `/etc/docker/daemon.json` | Docker daemon configuration file edited when the containerd image store is enabled |
| `arcane_version` | `v3.4.2` | Pinned `ghcr.io/getarcaneapp/manager` image tag |
| `arcane_app_url` | `http://<host-ip>:3552` | Public or LAN URL for Arcane |
| `arcane_port` | `3552` | Host port in direct mode |
| `arcane_base_dir` | `/opt/arcane` | Root for Compose file and secrets |
| `arcane_projects_dir` | `/opt/docker` | Compose projects directory mounted into Arcane |
| `arcane_encryption_key` | auto-generated | 32+ char key (persisted at `/opt/arcane/secrets/encryption-key` if omitted) |
| `arcane_user` | `arcane` | Non-root user created with passwordless `sudo` and synced `root` SSH keys |
| `arcane_fail2ban_enabled` | `true` | Install and configure Fail2ban SSH jail |
| `arcane_unattended_upgrades_enabled` | `true` | Enable automatic Debian/Ubuntu security updates |
| `arcane_ufw_enabled` | `true` | Enable UFW with default deny incoming and dynamic `arcane_ufw_rules` |
| `arcane_ufw_rules` | `[]` | Dynamic list of user-supplied UFW rules |
| `arcane_newt_enabled` | `false` | Isolate Arcane behind a Pangolin Newt connector |
| `arcane_newt_version` | `1.22.2` | Pinned `docker.io/fosrl/newt` image tag |
| `arcane_newt_pangolin_endpoint` | `""` | Pangolin server URL |
| `arcane_newt_id` | `""` | Pangolin Newt site ID |
| `arcane_newt_secret` | `""` | Pangolin Newt site secret |
| `arcane_pangolin_client_enabled` | `false` | Run a Pangolin machine client sidecar so Arcane can reach private resources |
| `arcane_pangolin_cli_version` | `0.24.3` | Pinned `docker.io/fosrl/pangolin-cli` image tag |
| `arcane_pangolin_client_endpoint` | `arcane_newt_pangolin_endpoint` | Pangolin server URL for the machine client |
| `arcane_pangolin_client_id` | `""` | Pangolin machine client ID |
| `arcane_pangolin_client_secret` | `""` | Pangolin machine client secret |

### Remote Agent role (`roles/arcane_agent`)

| Variable | Default | Purpose |
|---|---|---|
| `arcane_agent_lxc_mode` | `false` | `true` for Proxmox LXC (`pid: host` and `/proc:/proc`), `false` for VM or bare-metal |
| `arcane_agent_install_docker` | `false` | Install Docker Engine and the Compose v2 plugin from Docker's official APT repository on Debian/Ubuntu |
| `arcane_agent_containerd_image_store` | `false` | Enable Docker's containerd image store in `/etc/docker/daemon.json` so Arcane can patch image vulnerabilities (restarts Docker when it is not already active) |
| `arcane_agent_docker_daemon_json_path` | `/etc/docker/daemon.json` | Docker daemon configuration file edited when the containerd image store is enabled |
| `arcane_agent_version` | `v3.4.2` | Pinned `ghcr.io/getarcaneapp/agent` image tag |
| `arcane_agent_base_dir` | `/opt/arcane-agent` | Root directory for the agent Compose file |
| `arcane_agent_transport` | `auto` | Manager connection transport (`auto`, `websocket`, or `grpc`) |
| `arcane_agent_token` | `""` | Enrollment token (`arc_etkn_...`) or agent API key (`arc_...`). Can be set per host in `host_vars` |
| `arcane_agent_manager_api_url` | `""` | Arcane Manager API URL reachable from the agent |
| `arcane_agent_extra_env` | `{}` | Optional extra environment variables passed to `arcane-agent` |
| `arcane_agent_pangolin_enabled` | `true` | Route agent traffic through a Pangolin machine client sidecar |
| `arcane_agent_pangolin_cli_version` | `0.24.3` | Pinned `docker.io/fosrl/pangolin-cli` image tag |
| `arcane_agent_network_name` | `arcane-agent-pangolin` | Dedicated Docker bridge network name for the Pangolin sidecar |
| `arcane_agent_pangolin_endpoint` | `""` | Pangolin server URL |
| `arcane_agent_pangolin_client_id` | `""` | Pangolin machine client ID. Set per host in `host_vars` |
| `arcane_agent_pangolin_client_secret` | `""` | Pangolin machine client secret. Set per host in `host_vars` |
| `arcane_agent_pangolin_override_dns` | `true` | Override container DNS with Pangolin private DNS |
| `arcane_agent_pangolin_upstream_dns` | `""` | Optional comma-separated upstream DNS servers (`PANGOLIN_UPSTREAM_DNS`) |
| `arcane_agent_pangolin_match_domains` | `""` | Optional domain patterns for split DNS (`PANGOLIN_MATCH_DOMAINS`) |
| `arcane_agent_pangolin_tunnel_dns` | `false` | Route DNS queries through the Pangolin tunnel (`PANGOLIN_TUNNEL_DNS`) |

## Gitea CI lifecycle automation

- `.gitea/workflows/validate.yml` runs on pushes to `main`, pull requests targeting `main`, and manual `workflow_dispatch`. It runs CI guard tests and validates YAML syntax, Ansible syntax for both `arcane-manager.yml` and `arcane-agents.yml`, all supported Manager and Remote Agent Compose variants, and the Nix flake (`flake.nix` and `flake.lock`) across all supported systems.
- `.gitea/workflows/gitleaks.yml` runs on pushes to `main`, pull requests targeting `main`, and manual `workflow_dispatch`. It scans the repository history with Gitleaks (`v8.30.1`) using `.gitleaks.toml`, which extends the default ruleset with custom checks for unencrypted `arcane_encryption_key`, `arcane_newt_secret`, `arcane_pangolin_client_secret`, `arcane_agent_token`, `arcane_agent_pangolin_client_secret`, and `arcane_database_url` values. For local pre-commit protection, install [pre-commit](https://pre-commit.com) and run `pre-commit install` (configured in `.pre-commit-config.yaml`).
- `.gitea/workflows/service-updates.yml` runs every Monday at 03:23 UTC (and on manual `workflow_dispatch`). It checks for newer stable Arcane, Newt, Pangolin CLI, and `nixpkgs` (`flake.lock`) revisions, updates pinned values across tracked manager and agent files, validates YAML syntax, Ansible syntax, rendered Compose variants, and the Nix flake, pulls all pinned images, and opens or refreshes the `automation/service-updates` pull request.
- `.gitea/workflows/release-on-main.yml` runs when a pull request is merged into `main` and publishes a sequentially versioned SemVer Gitea release with categorized release notes.
