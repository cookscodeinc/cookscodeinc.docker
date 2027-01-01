# Unifi OS Server

Deploys the UniFi controller from the `jacobalberty/unifi` image with Docker Compose: one container on its own
network, with its data, log and certificate directories on the host below `/opt/unifi-os`, the controller's ports
published on the host, and the Java memory limits.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| **unifi_os_server_container_engine** | str | Container engine that runs the Compose stack. <br> Choices: `docker`, `podman` | `"docker"` |
| **unifi_os_server_state** | str | `present` deploys the stack, `absent` removes the stack, `teardown` also deletes the base directory with all its data. <br> Choices: `present`, `absent`, `teardown` | `"present"` |
| **unifi_os_server_debug** | bool | Debug switch. No task of the role reads it yet. | `false` |
| **unifi_os_server_image** | str | The container image registry path for the UniFi application. | `"jacobalberty/unifi"` |
| **unifi_os_server_version** | str | The version tag of the UniFi image to deploy. | `"latest"` |
| **unifi_os_server_base_dir** | str | The absolute base directory path on the host for all persistent container deployment subdirectories. | `"/opt/unifi-os"` |
| **unifi_os_server_data_dir** | str | Host directory mapping path for persistent internal database files. | `"{{ unifi_os_server_base_dir }}/data"` |
| **unifi_os_server_log_dir** | str | Host directory of the log files, mounted at `/unifi/log`. | `"{{ unifi_os_server_base_dir }}/logs"` |
| **unifi_os_server_cert_dir** | str | Host directory of custom certificates, mounted at `/unifi/cert`. | `"{{ unifi_os_server_base_dir }}/cert"` |
| **unifi_os_server_container_name** | str | Name of the container. | `"unifi-os-server"` |
| **unifi_os_server_network_name** | str | Name of the stack's Docker network. | `"unifi-network"` |
| **unifi_os_server_restart_policy** | str | Container restart policy. <br> Choices: `no`, `always`, `on-failure`, `unless-stopped` | `"unless-stopped"` |
| **unifi_os_server_port_http** | int | Host port for device inform (container port 8080/tcp). | `8080` |
| **unifi_os_server_port_https** | int | Host port of the web interface (container port 8443/tcp). | `8443` |
| **unifi_os_server_port_portal** | int | Host port of the HTTPS guest portal (container port 8843/tcp). | `8843` |
| **unifi_os_server_port_speedtest** | int | Host port of the speed test (container port 6789/tcp). | `6789` |
| **unifi_os_server_port_stun** | int | Host port for STUN (container port 3478/udp). | `3478` |
| **unifi_os_server_port_discovery** | int | Host port for device discovery (container port 10001/udp). | `10001` |
| **unifi_os_server_port_syslog** | int | Host port for remote syslog (container port 5514/udp). | `5514` |
| **unifi_os_server_jvm_init_xms** | str | Starting Java memory of the controller (`JVM_INIT_XMS`). | `"1024m"` |
| **unifi_os_server_jvm_max_xmx** | str | Largest Java memory of the controller (`JVM_MAX_XMX`). | `"2048m"` |

## Example

```yaml
- name: "Deploy the UniFi controller"
  ansible.builtin.include_role:
    name: "cookscodeinc.docker.unifi_os_server"
```

The collection ships a play for this role. Run it, and remove the role's work again:

```shell
ansible-playbook cookscodeinc.docker.unifi_os_server -K
ansible-playbook cookscodeinc.docker.unifi_os_server -K -e "unifi_os_server_state=absent"
```

## Author Information

Maintained by **Jared W. Cook** as part of the core infrastructure and container management ecosystem.
