# GitLab CE

Docker Compose deployment of GitLab CE. HTTP is bound to loopback by default for a reverse proxy. Configure hostname and external URL before deployment; TLS is terminated by your external proxy. See https://docs.gitlab.com/install/docker/installation/.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `gitlab_state` | str | Container lifecycle state. Choices: present, absent, teardown. | `"present"` |
| `gitlab_debug` | bool | Display non-sensitive configuration. | `false` |
| `gitlab_container_engine` | str | Supported Compose engine. Choices: docker. | `"docker"` |
| `gitlab_base_dir` | path | Absolute role-owned deployment directory. | `"/opt/gitlab"` |
| `gitlab_bind_ip` | str | Host bind address for published ports. | `"127.0.0.1"` |
| `gitlab_pull_images` | bool | Pull images before starting the stack. | `false` |
| `gitlab_restart_policy` | str | Container restart policy. Choices: no, always, on-failure, unless-stopped. | `"unless-stopped"` |
| `gitlab_image` | str | GitLab CE image; pin a supported release before production use. | `"gitlab/gitlab-ce:latest"` |
| `gitlab_hostname` | str | GitLab container hostname. | `"gitlab.example.com"` |
| `gitlab_external_url` | str | External GitLab URL; HTTP port must match the published port. | `"http://gitlab.example.com:8929"` |
| `gitlab_http_port` | int | HTTP host and container port. | `8929` |
| `gitlab_ssh_port` | int | Published SSH port. | `2222` |

Uninstall stops and removes the stack, preserving configuration and data. Teardown explicitly removes its managed configuration and Compose volumes. One role-managed stack per host is supported. Existing deployments using older layouts are not automatically migrated. Back up before changing image tags or invoking teardown.

## Example

```yaml
- name: "Deploy GitLab CE"
  ansible.builtin.include_role:
    name: "cookscodeinc.docker.gitlab"
```

Configure hostname and external URL before deployment.

The collection ships a play for this role. Run it, and remove the role's work again:

```shell
ansible-playbook cookscodeinc.docker.gitlab -K
ansible-playbook cookscodeinc.docker.gitlab -K -e "gitlab_state=absent"
```
