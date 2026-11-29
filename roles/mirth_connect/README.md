# Mirth Connect

Uses PostgreSQL with an internal database network. This is an application deployment, not a validated clinical production system. Supply credentials and protect endpoints with authentication and TLS. Uses the documented NextGen Connect image and appdata path; configure HL7 channels separately. See https://github.com/nextgenhealthcare/connect-docker.

Legacy `mirth_project_dir`, `edan_mllp_port` and `mirth_db_*` inventory inputs remain accepted as fallbacks. Explicit prefixed inputs take precedence. No default database password is supplied.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `mirth_connect_state` | str | Container lifecycle state. Choices: present, absent, teardown. | `"present"` |
| `mirth_connect_debug` | bool | Display non-sensitive configuration. | `false` |
| `mirth_connect_container_engine` | str | Supported Compose engine. Choices: docker. | `"docker"` |
| `mirth_connect_base_dir` | path | Absolute role-owned deployment directory. | `"/opt/mirth-gateway"` |
| `mirth_connect_bind_ip` | str | Host bind address for published ports. | `"127.0.0.1"` |
| `mirth_connect_pull_images` | bool | Pull images before starting the stack. | `false` |
| `mirth_connect_restart_policy` | str | Container restart policy. Choices: no, always, on-failure, unless-stopped. | `"unless-stopped"` |
| `mirth_connect_image` | str | Application container image; pin a tested release before production. | `"nextgenhealthcare/connect:latest"` |
| `mirth_connect_db_image` | str | PostgreSQL image. | `"postgres:15-alpine"` |
| `mirth_connect_db_name` | str | Database name. | `"mirth_db"` |
| `mirth_connect_db_user` | str | Database user. | `"mirth_admin"` |
| `mirth_connect_db_password` | str | Required database password supplied via encrypted inventory. | `""` |
| `mirth_connect_web_port` | int | Published application port. | `8443` |
| `mirth_connect_mllp_port` | int | Published MLLP port; configure an application channel separately. | `2575` |
| `mirth_connect_project_dir` | path | Legacy project directory input; set base_dir for new deployments. | `"/opt/mirth-gateway"` |

Uninstall stops and removes the stack, preserving configuration and data. Teardown explicitly removes its managed configuration and Compose volumes. One role-managed stack per host is supported. Existing deployments using older layouts are not automatically migrated. Back up before changing image tags or invoking teardown.
