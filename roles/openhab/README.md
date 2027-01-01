# openHAB

Bridge networking is the default. Set host_network only when LAN discovery is required and the host network is trusted. See https://www.openhab.org/docs/installation/docker.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `openhab_state` | str | Container lifecycle state. Choices: present, absent, teardown. | `"present"` |
| `openhab_debug` | bool | Display non-sensitive configuration. | `false` |
| `openhab_container_engine` | str | Supported Compose engine. Choices: docker. | `"docker"` |
| `openhab_base_dir` | path | Absolute role-owned deployment directory. | `"/opt/openhab"` |
| `openhab_bind_ip` | str | Host bind address for published ports. | `"127.0.0.1"` |
| `openhab_pull_images` | bool | Pull images before starting the stack. | `false` |
| `openhab_restart_policy` | str | Container restart policy. Choices: no, always, on-failure, unless-stopped. | `"unless-stopped"` |
| `openhab_image` | str | openHAB image; pin a tested release. | `"openhab/openhab:latest"` |
| `openhab_http_port` | int | Published HTTP port. | `8080` |
| `openhab_https_port` | int | Published HTTPS port. | `8443` |
| `openhab_uid` | int | Container user UID. | `9001` |
| `openhab_gid` | int | Container group GID. | `9001` |
| `openhab_host_network` | bool | Use host networking for discovery; bypasses bind address and published ports. | `false` |
| `openhab_timezone` | str | Container timezone. | `"UTC"` |

Uninstall stops and removes the stack, preserving configuration and data. Teardown explicitly removes its managed configuration and Compose volumes. One role-managed stack per host is supported. Existing deployments using older layouts are not automatically migrated. Back up before changing image tags or invoking teardown.

## Example

```yaml
- name: "Deploy openHAB"
  ansible.builtin.include_role:
    name: "cookscodeinc.docker.openhab"
```

The collection ships a play for this role. Run it, and remove the role's work again:

```shell
ansible-playbook cookscodeinc.docker.openhab -K
ansible-playbook cookscodeinc.docker.openhab -K -e "openhab_state=absent"
```
