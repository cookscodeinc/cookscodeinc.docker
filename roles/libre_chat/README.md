# LibreChat

Core chat and MongoDB deployment, not the complete upstream optional RAG/search/admin-panel stack. Supply provider credentials and API configuration through encrypted inventory. Registration is disabled by default. MongoDB is not published. See https://www.librechat.ai/docs/local/docker.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `libre_chat_state` | str | Container lifecycle state. Choices: present, absent, teardown. | `"present"` |
| `libre_chat_debug` | bool | Display non-sensitive configuration. | `false` |
| `libre_chat_container_engine` | str | Supported Compose engine. Choices: docker. | `"docker"` |
| `libre_chat_base_dir` | path | Absolute role-owned deployment directory. | `"/opt/libre_chat"` |
| `libre_chat_bind_ip` | str | Host bind address for published ports. | `"127.0.0.1"` |
| `libre_chat_pull_images` | bool | Pull images before starting the stack. | `false` |
| `libre_chat_restart_policy` | str | Container restart policy. Choices: no, always, on-failure, unless-stopped. | `"unless-stopped"` |
| `libre_chat_image` | str | Official stable-channel API image; pin a tested release. | `"registry.librechat.ai/librechat-ai/librechat-api:latest"` |
| `libre_chat_mongo_image` | str | MongoDB image; requires supported CPU. | `"mongo:8.0"` |
| `libre_chat_port` | int | Published web port. | `3080` |
| `libre_chat_url` | str | Browser-facing URL. | `"http://localhost:3080"` |
| `libre_chat_allow_registration` | bool | Permit new user registration; enable initially to create the first account. | `false` |
| `libre_chat_creds_key` | str | Required 64-character hexadecimal encryption key. | `""` |
| `libre_chat_creds_iv` | str | Required 32-character hexadecimal IV. | `""` |
| `libre_chat_jwt_secret` | str | Required JWT secret. | `""` |
| `libre_chat_jwt_refresh_secret` | str | Required refresh-token secret. | `""` |
| `libre_chat_environment` | dict | Additional API environment variables, supplied explicitly. | `{}` |

Uninstall stops and removes the stack, preserving configuration and data. Teardown explicitly removes its managed configuration and Compose volumes. One role-managed stack per host is supported. Existing deployments using older layouts are not automatically migrated. Back up before changing image tags or invoking teardown.

## Example

```yaml
- name: "Deploy LibreChat"
  ansible.builtin.include_role:
    name: "cookscodeinc.docker.libre_chat"
```

Supply provider credentials and API configuration through encrypted inventory.

The collection ships a play for this role. Run it, and remove the role's work again:

```shell
ansible-playbook cookscodeinc.docker.libre_chat -K
ansible-playbook cookscodeinc.docker.libre_chat -K -e "libre_chat_state=absent"
```
