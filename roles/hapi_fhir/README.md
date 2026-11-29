# HAPI FHIR

Uses PostgreSQL with an internal database network. This is an application deployment, not a validated clinical production system. Supply credentials and protect endpoints with authentication and TLS. See https://hapifhir.github.io/hapi-fhir-jpaserver-starter/.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `hapi_fhir_state` | str | Container lifecycle state. Choices: present, absent, teardown. | `"present"` |
| `hapi_fhir_debug` | bool | Display non-sensitive configuration. | `false` |
| `hapi_fhir_container_engine` | str | Supported Compose engine. Choices: docker. | `"docker"` |
| `hapi_fhir_base_dir` | path | Absolute role-owned deployment directory. | `"/opt/hapi_fhir"` |
| `hapi_fhir_bind_ip` | str | Host bind address for published ports. | `"127.0.0.1"` |
| `hapi_fhir_pull_images` | bool | Pull images before starting the stack. | `false` |
| `hapi_fhir_restart_policy` | str | Container restart policy. Choices: no, always, on-failure, unless-stopped. | `"unless-stopped"` |
| `hapi_fhir_image` | str | Application container image; pin a tested release before production. | `"hapiproject/hapi:latest"` |
| `hapi_fhir_db_image` | str | PostgreSQL image. | `"postgres:16-alpine"` |
| `hapi_fhir_db_name` | str | Database name. | `"hapi"` |
| `hapi_fhir_db_user` | str | Database user. | `"hapi_admin"` |
| `hapi_fhir_db_password` | str | Required database password supplied via encrypted inventory. | `""` |
| `hapi_fhir_web_port` | int | Published application port. | `8085` |

Uninstall stops and removes the stack, preserving configuration and data. Teardown explicitly removes its managed configuration and Compose volumes. One role-managed stack per host is supported. Existing deployments using older layouts are not automatically migrated. Back up before changing image tags or invoking teardown.
