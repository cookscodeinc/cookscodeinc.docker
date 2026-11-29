# Apache Guacamole

Uses official matching images and initializes a new PostgreSQL volume from the image schema. Default Guacamole administrator credentials must be changed immediately before exposing the service beyond loopback. LDAP is optional and TLS is required. No embedded reverse proxy; configure the existing central Nginx separately. See https://guacamole.apache.org/doc/gug/guacamole-docker.html.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `guacamole_state` | str | Container lifecycle state. Choices: present, absent, teardown. | `"present"` |
| `guacamole_debug` | bool | Display non-sensitive configuration. | `false` |
| `guacamole_container_engine` | str | Supported Compose engine. Choices: docker. | `"docker"` |
| `guacamole_base_dir` | path | Absolute role-owned deployment directory. | `"/opt/guacamole"` |
| `guacamole_bind_ip` | str | Host bind address for published ports. | `"127.0.0.1"` |
| `guacamole_pull_images` | bool | Pull images before starting the stack. | `false` |
| `guacamole_restart_policy` | str | Container restart policy. Choices: no, always, on-failure, unless-stopped. | `"unless-stopped"` |
| `guacamole_docker_image` | str | Guacamole web application image repository. | `"guacamole/guacamole"` |
| `guacamole_docker_tag` | str | Matching Guacamole and guacd release tag. | `"1.6.0"` |
| `guacamole_guacd_image` | str | guacd image repository. | `"guacamole/guacd"` |
| `guacamole_db_image` | str | PostgreSQL image. | `"postgres:16-alpine"` |
| `guacamole_db_name` | str | Database name. | `"guacamole_db"` |
| `guacamole_db_user` | str | Database user. | `"guacamole_user"` |
| `guacamole_db_password` | str | Required database password. | `""` |
| `guacamole_port` | int | Published HTTP port. | `8080` |
| `guacamole_auth_type` | str | Authentication selection; LDAP augments PostgreSQL. Choices: postgresql, ldap. | `"postgresql"` |
| `guacamole_ldap` | dict | LDAP host, base DN, port and TLS method. | `{"hostname": "", "user_base_dn": "", "port": 636, "encryption_method": "ssl"}` |

Uninstall stops and removes the stack, preserving configuration and data. Teardown explicitly removes its managed configuration and Compose volumes. One role-managed stack per host is supported. Existing deployments using older layouts are not automatically migrated. Back up before changing image tags or invoking teardown.
