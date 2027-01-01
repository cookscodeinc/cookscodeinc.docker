# llama.cpp

Deploy a standalone local inference endpoint using Docker and the shared
container engine role. This is an opt-in alternative to other inference
servers. The endpoint binds only to loopback; it is not published to a
reverse proxy or other machines. No GPU drivers or model weights are
installed by this role.

## Requirements

- Docker Compose, the shared container engine role, and Docker Buildx
  when building from source.
- A compatible NVIDIA host driver and container runtime for CUDA use.
- An explicitly provisioned, readable GGUF file in the models directory.
  Record the model source and license. Configure its verified SHA-256;
  the role rejects missing or mismatched checksums before building or starting.
- Source builds require the upstream commit SHA and CUDA architecture.
  Older GPUs such as Maxwell require a compatible CUDA 12 toolchain;
  compatibility and throughput must still be validated on actual hardware.

## Role Variables

| Variable | Type | Description | Default |
| --- | --- | --- | --- |
| `llama_cpp_container_engine` | str | Container engine; Docker Compose is supported. | `"docker"` |
| `llama_cpp_state` | str | Desired lifecycle. Teardown removes deployment configuration, not models. | `"present"` |
| `llama_cpp_debug_mode` | bool | Display non-sensitive deployment settings. | `false` |
| `llama_cpp_base_dir` | str | Root-owned deployment directory; must end in llama_cpp. | `"/opt/llama_cpp"` |
| `llama_cpp_image` | str | Upstream server image; pin a tested digest for repeatability. | `"ghcr.io/ggml-org/llama.cpp:server-cuda"` |
| `llama_cpp_build_from_source` | bool | Build the upstream CUDA server from an explicit immutable source revision. | `false` |
| `llama_cpp_source_revision` | str | Full upstream commit SHA; required for a source build. | `""` |
| `llama_cpp_cuda_version` | str | CUDA toolkit version for the upstream Docker build. | `"12.8.1"` |
| `llama_cpp_cuda_architecture` | str | CUDA architecture for a source build, for example 52. | `""` |
| `llama_cpp_model_filename` | str | Existing GGUF filename under the models directory; required when present. | `""` |
| `llama_cpp_model_sha256` | str | Expected SHA-256 of the local GGUF model; required when present. | `""` |
| `llama_cpp_external_port` | int | Loopback-only server port. | `8082` |
| `llama_cpp_context_length` | int | Total server context allocation in tokens. | `4096` |
| `llama_cpp_parallel` | int | Number of parallel server slots. | `1` |
| `llama_cpp_gpu_layers` | int | Number of layers to offload; zero selects CPU execution. | `99` |
| `llama_cpp_gpu_device_ids` | list | NVIDIA device IDs exposed when GPU offloading is enabled. | `["0"]` |
| `llama_cpp_restart_policy` | str | Container restart policy. | `"unless-stopped"` |

## Usage and lifecycle

Provision the model file before applying the role. Use a tested image digest
or build the upstream server for a specific device. The source-build image tag
includes the revision, toolkit version and architecture; the upstream base
image tags and package repositories can still change over time. Build once
and record the resulting image digest or ID. For a CPU-only deployment use
the upstream CPU server image and set GPU layers to zero.

The `present` lifecycle deploys the server; `absent` stops the stack;
`teardown` removes only its Compose configuration. Models, source and images
are retained. No automatic model downloads or host driver changes occur.
Do not run the benchmark simultaneously with another model using the same GPU.
Applying the role makes the container new only when its settings or its image
changed; that ends a running benchmark.

## Manual GPU and model preparation

On the inference host, inspect the installed GPU and runtime before changing
any driver or deployment:

```bash
nvidia-smi
docker version
docker compose version
docker buildx version
```

Select a compatible CUDA toolkit and architecture for the actual device.
For example, a Maxwell device with compute capability 5.2 requires an
appropriate CUDA 12 build with architecture 52. This is a hardware-specific
choice, not a general requirement. Do not apply a virtual GPU patch or
downgrade a working driver merely to test an inference engine.

The operator must provision the permitted local GGUF file and record its
source, license and SHA-256. For content-addressed model stores, identify the
actual weights blob; the model manifest digest is not necessarily the weights
digest. Verify the file with `sha256sum` before deploying. Keep the original
model store intact and ensure sufficient disk and GPU memory.

Reserve the loopback port, use one GPU inference engine at a time for a
comparison, and record the existing service image and settings. For source
builds pin the upstream revision and record the resulting local image ID.
Reuse a verified matching build rather than compiling again for each context
size. Run the role only in an approved maintenance window. Preserve the
original endpoint and model data until the replacement has passed acceptance.

## Acceptance

Check the server health endpoint and logs on the target. Compare the same
model weights, prompt, output limit, context size, and sampling settings
against the baseline engine. Record GPU allocation, prompt processing,
generation throughput, memory consumption and any CPU offload. A successful
image build does not prove device compatibility or faster inference.

### Benchmark helper

Run `files/benchmark.py` on the inference host from the role checkout.
It uses the local API only, does not pull models, rejects remote Ollama
models, and reports server timings and optional GPU memory snapshots.
It does not stop, unload, or reconfigure either server. Run one engine
at a time in an approved test window. The weights checksum is supplied
by the operator, not independently verified by the script. GPU snapshots
are not peak measurements. Prompt caching and differing token counts
can affect comparisons; review the per-trial counts before drawing
conclusions. Use a common prompt file to test a realistic workload.

Examples (replace the checksum and model tag with verified local values):

```bash
python3 files/benchmark.py --engine ollama --model example:7b \
    --weights-sha256 "$MODEL_SHA256" --context 8192
python3 files/benchmark.py --engine llama_cpp \
    --weights-sha256 "$MODEL_SHA256" --context 8192
```

The first request may include a cold model load; reported token rates
exclude separate loading time. Both runs must use matching weights and
sampling settings. Compare memory use, context allocation and output
quality, not only generation speed.

Upstream: https://github.com/ggml-org/llama.cpp

## Old builds

Each source build replaces the previous one. Once the service runs the current build, every other tag of
`local/llama-cpp` (an older revision, CUDA version or GPU architecture) is removed (`tasks/configure/superseded.yml`),
so old builds never pile up on the disk.

## Example

```yaml
- name: "Deploy llama.cpp"
  ansible.builtin.include_role:
    name: "cookscodeinc.docker.llama_cpp"
```

Provision the model file before applying the role, and configure its verified SHA-256.

The collection ships a play for this role. Run it, and remove the role's work again:

```shell
ansible-playbook cookscodeinc.docker.llama_cpp -K
ansible-playbook cookscodeinc.docker.llama_cpp -K -e "llama_cpp_state=absent"
```
