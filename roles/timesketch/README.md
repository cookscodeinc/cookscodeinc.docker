# Timesketch

[Timesketch](https://timesketch.org/) is an open-source tool for collaborative forensic timeline analysis. Using sketches you and your collaborators can organize and work together.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| **timesketch_container_engine** | `str` | Container engine that runs the stack.<br>Choices: `docker`, `podman` | `"docker"` |
| **timesketch_state** | `str` | `present` deploys the stack, `absent` removes the stack, `teardown` also deletes the base directory with all its data.<br>Choices: `present`, `absent`, `teardown` | `"present"` |
| **timesketch_debug_mode** | `bool` | Print the base directory before a teardown. | `true` |
| **timesketch_image** | `str` | Timesketch image, used by the web and the worker container. | `"us-docker.pkg.dev/osdfir-registry/timesketch/timesketch:latest"` |
| **timesketch_opensearch_version** | `str` | Tag of the `opensearchproject/opensearch` image. | `"2.11.0"` |
| **timesketch_postgres_version** | `str` | Tag of the `postgres` image. | `"15-alpine"` |
| **timesketch_redis_version** | `str` | Tag of the `redis` image. | `"7-alpine"` |
| **timesketch_base_dir** | `path` | Base directory on the host: the Compose file, the key of the web sessions and, by default, every directory below. | `"/opt/timesketch"` |
| **timesketch_config_dir** | `path` | Host directory of `timesketch.conf`, mounted at `/etc/timesketch`. | `"{{ timesketch_base_dir }}/config"` |
| **timesketch_upload_dir** | `path` | Host directory of the uploaded files, mounted at `/usr/share/timesketch/upload`. | `"{{ timesketch_base_dir }}/upload"` |
| **timesketch_postgres_data_dir** | `path` | Host directory of the PostgreSQL data. | `"{{ timesketch_base_dir }}/postgres_data"` |
| **timesketch_opensearch_data_dir** | `path` | Host directory of the OpenSearch data. | `"{{ timesketch_base_dir }}/opensearch_data"` |
| **timesketch_bind_ip** | `str` | Host address of the web page. It speaks plain http: another address only behind a TLS proxy. | `"127.0.0.1"` |
| **timesketch_listen_port** | `int` | Host port of the web page. | `5000` |
| **timesketch_network_name** | `str` | Name of the stack's bridge network. | `"timesketch_net"` |
| **timesketch_admin_user** | `str` | User name of the administrator. | `"admin"` |
| **timesketch_admin_password** | `str` | Password of the administrator. *(Required; keep it in the Vault)* | `""` |
| **timesketch_db_user** | `str` | PostgreSQL user of Timesketch. | `"timesketch"` |
| **timesketch_db_password** | `str` | Password of that PostgreSQL user. *(Required; keep it in the Vault)* | `""` |
| **timesketch_db_name** | `str` | Name of the PostgreSQL database. | `"timesketch"` |
| **timesketch_opensearch_jvm_opts** | `str` | Java memory options of OpenSearch (`OPENSEARCH_JAVA_OPTS`). | `"-Xms2g -Xmx2g"` |

## Example

```yaml
- name: "Deploy Timesketch"
  ansible.builtin.include_role:
    name: "cookscodeinc.docker.timesketch"
```

`timesketch_admin_password` and `timesketch_db_password` are required; keep them in the Vault.

The collection ships a play for this role. Run it, and remove the role's work again:

```shell
ansible-playbook cookscodeinc.docker.timesketch -K
ansible-playbook cookscodeinc.docker.timesketch -K -e "timesketch_state=absent"
```

## Author Information

Maintained by **Jared W. Cook** as part of the core infrastructure and container management ecosystem.

<!--
## Authors Notes

### Helpful Links

1. [Setup Guide](https://timesketch.org/guides/admin/install/)

-->
