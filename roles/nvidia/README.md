# Nvidia

The nvidia/cuda:12.8.1-base-ubuntu24.04 is an official Docker container image provided by NVIDIA that packages a minimal CUDA 12.8.1 runtime environment on top of an Ubuntu 24.04 LTS operating system base.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `nvidia_container_engine` | `str` | Container engine to configure for NVIDIA GPU access. Choices: `docker`. | `docker` |
| `nvidia_state` | `str` | `present` runs the GPU check container; `absent` and `teardown` remove its image from the local cache. Choices: `present`, `absent`, `teardown`. | `present` |
| `nvidia_debug_mode` | `bool` | Enable additional debug output during role execution. | `false` |

Role is equivalent to the below docker command.  The entire purpose of this role is to test the connection between nvidia-container-runtime and docker/podman.

``` shell
docker run --rm --runtime=nvidia --gpus all   nvidia/cuda:12.8.1-base-ubuntu24.04 nvidia-smi
```

## Example

```yaml
- name: "Check NVIDIA GPU access from Docker"
  ansible.builtin.include_role:
    name: "cookscodeinc.docker.nvidia"
```

The role only tests the connection between nvidia-container-runtime and Docker: the host needs an NVIDIA GPU
and that runtime.

The collection ships a play for this role. Run it, and remove the role's work again:

```shell
ansible-playbook cookscodeinc.docker.nvidia -K
ansible-playbook cookscodeinc.docker.nvidia -K -e "nvidia_state=absent"
```

## Author Information

Maintained by **Jared W. Cook** as part of the core infrastructure and container management ecosystem.

## Cleanup

The GPU check container (`ansible_nvidia_test`) is removed when it ends (`cleanup: true`); no stopped container is
left behind.
