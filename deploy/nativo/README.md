# Modo nativo (padrão): vLLM, treino e avaliação sem Docker

O assistente inteiro roda em ambientes Python isolados **dentro do disco de
dados** (`/srv/dados` no servidor atual), instalados **sem sudo** e **sem tocar
no Docker de produção** (nada de `data-root`, `daemon.json` ou reinício do
`dockerd`). O disco do sistema (`/`, que também guarda `/var/lib/docker` e
`/home`) não recebe nada do assistente: os scripts recusam rodar se
`ASSISTANT_DATA_DIR` ou o repositório estiverem no mesmo sistema de arquivos de `/`.

Passo a passo copiável: [RUNBOOK.md, seção "Modo nativo (padrão)"](../RUNBOOK.md#modo-nativo-padrão).

## Arquivos

| Arquivo | Para quê |
| --- | --- |
| `ambiente.sh` | Carregado por todos os scripts. Lê `deploy/.env` sem executar, exige `MODO_EXECUCAO=nativo`, **recusa** `ASSISTANT_DATA_DIR`, repositório, `TRAIN_*_DIR` e `ADAPTERS_DIR` no sistema de arquivos de `/` (compara `st_dev` e o ponto de montagem do `findmnt`), aponta HOME, XDG_*, TMPDIR e todos os caches para `ASSISTANT_DATA_DIR`, desliga telemetria, prende gloo/NCCL/rendezvous no loopback (`GLOO_SOCKET_IFNAME=lo`, `NCCL_SOCKET_IFNAME=lo`, `VLLM_HOST_IP=127.0.0.1`, `MASTER_ADDR=127.0.0.1`), zera o core dump (`ulimit -c 0`) e exporta `CC`/`CXX` para o zig cc quando o host não tem compilador |
| `gpu_guard.sh` | Guarda de GPU: confere antes (UUID existe, não é a GPU 0 nem `GPU_PROIBIDA_UUID`, sem processos), exporta `CUDA_VISIBLE_DEVICES=<UUID>` e `CUDA_DEVICE_ORDER=PCI_BUS_ID`, confere depois **por PID** (todos os processos da sessão) e mata a sessão se algum aparecer fora da GPU do papel |
| `vigia_gpu.sh` | Repete a conferência por PID a cada `NATIVO_VIGIA_INTERVALO` s enquanto o processo vive; sem cgroup, também aplica o limite de memória (PSS). Iniciada logo depois do lançamento (antes da espera por `/health` ou pela GPU) |
| `instalar.sh` | uv fixado (versão + sha256), Python gerenciado, `venv-vllm`, `venv-treino`, `venv-eval`, pacotes fixados por hash, kernels do FlashInfer, teste do compilador C do Triton (com `zig cc` em `venv-ferramentas` se o host não tiver gcc/clang utilizável), `pip freeze` em `logs/`, espaço usado. Idempotente |
| `requisitos/*.in`, `requisitos/*.lock.txt` | Versões de topo e locks com hash (`uv pip compile --generate-hashes`); `gerar_locks.sh` regenera |
| `baixar_modelo.sh` | Snapshot BF16 na revisão fixada para `models/`, com `SHA256SUMS` e `.accessos-revision` (também chamado por `scripts/download_model.sh` no modo nativo) |
| `subir_vllm.sh` | Preflight, guarda de GPU, `vllm serve` com os argumentos de `vllm/argumentos.sh` (os mesmos do container) em `127.0.0.1`, NUMA1, nice/ionice, limite de memória, segundo plano, PID e log rotacionado, vigia logo após o lançamento, espera `/health`, conferência com `ss` de que nenhuma porta da sessão está fora do loopback. Recusa subir com `run/vllm.violacao` sem `--violacao-conferida`; `--so-vigia` religa a vigia |
| `parar_vllm.sh` | SIGTERM no grupo da sessão, espera, SIGKILL; só depois de provar que o PID é nosso (dono + marca `ACCESSOS_ASSISTANT_PAPEL=vllm`). Funciona com qualquer `MODO_EXECUCAO` |
| `parar_treino.sh` | O mesmo para o treino (`run/treino.pid`, marca `ACCESSOS_ASSISTANT_PAPEL=treino`) |
| `subir_voz.sh` | Servidor de STT da voz, fase 1 (`python -m accessos_agente.voz.servidor`, `venv-voz`): CPU por padrão (`CUDA_VISIBLE_DEVICES` vazio); com `STT_DEVICE=cuda`, só em `STT_GPU_UUID` (nunca a GPU 0; GPU do vLLM aceita só com os processos da sessão do vLLM). NUMA1, nice/ionice, limite de memória, `run/voz.pid`, vigia com o papel `voz`, espera o health no unix socket e confere permissão 0600/0660, nenhuma porta TCP e GPU por PID (RUNBOOK N12) |
| `parar_voz.sh` | Para a vigia e a sessão do STT (marca `ACCESSOS_ASSISTANT_PAPEL=voz`) e remove socket velho |
| `subir_fala.sh [principal\|reserva]` | Servidor de fala, fase 3 (`python -m accessos_agente.voz.servidor_fala`, `venv-fala-<motor>`). Principal: `FALA_MOTOR_PRINCIPAL=qwen` só em `FALA_GPU_UUID` (por UUID; recusa vazio, índice, a GPU de índice 0, `GPU_PROIBIDA_UUID`, fora de `FALA_GPUS_PERMITIDAS` e menos de 8 GiB livres; depois `gpu_guard_antes`), VRAM limitada por `FALA_FRACAO_VRAM`. Reserva: `FALA_MOTOR_RESERVA=pocket` no CPU. CPUs fixas no NUMA1 (`FALA_CPUSET_*`, recusa sobreposição com o STT e com o outro servidor), limite de memória, `run/fala[-reserva].pid`, vigia com o papel `fala`/`fala-reserva`, espera o `saude` aquecido no unix socket, confere 0600/0660, nenhuma porta e GPU por PID (RUNBOOK N13) |
| `parar_fala.sh [principal\|reserva\|tudo]` | Para a vigia e a sessão de cada servidor de fala (marcas `fala`, `fala-reserva`) e remove socket velho |
| `status.sh` | PID, `/health`, `/v1/models`, GPU por PID, GPU 0, vigia (e como religá-la), violações, disco de `/` e de dados, logs, caches vazados no disco do sistema. Funciona com qualquer `MODO_EXECUCAO` |
| `treinar.sh` | Mesmos comandos de `training/run_train.sh` (gerar, destilar, ambiente, tokens, carga, smoke, completo) no `venv-treino`; `vigia` religa a vigia de um treino em execução |
| `avaliar.sh` | `eval/run_eval.py`, `compare.py` e `testes.py` com o Python do `venv-eval` (ou o `python3` do host) |
| `rotacionar_log.py` | Rotação simples por tamanho (`NATIVO_LOG_MAX` x `NATIVO_LOG_ARQUIVOS`) |

`training/run_train.sh` e `scripts/download_model.sh` delegam para cá quando
`MODO_EXECUCAO=nativo`; `scripts/subir.sh` e `scripts/preparar_dados.sh` recusam
(são do modo Docker). `smoke_test.sh`, `load_adapter.sh`, `teste_carga_lora.sh`,
`preflight.sh` e `remover_dados.sh` funcionam nos dois modos.

## Layout de `ASSISTANT_DATA_DIR` (ex.: `/srv/dados/accessos-assistant`)

```
ferramentas/uv-0.13.13/uv   ferramentas/bin/uv -> uv fixado
python/cpython-3.12.13-...  Python gerenciado pelo uv (--no-bin: nada em ~/.local/bin)
venvs/venv-vllm             vLLM 0.34.0, torch 2.14.0 (CUDA 13.0)
venvs/venv-treino           Unsloth 2026.11.8, transformers 5.17.0, TRL 1.15.0, PEFT 0.22.0, FLA 0.6.1
venvs/venv-eval             Python 3.12 puro (eval/ só usa a biblioteca padrão)
venvs/venv-ferramentas      só se o host não tiver compilador C: ziglang (zig cc) -> ferramentas/bin/zig-cc, zig-c++
venvs/venv-voz              só com "instalar.sh voz": faster-whisper, PyAV, numpy (requisitos/voz.lock.txt)
venvs/venv-fala-{qwen,pocket,piper}  só com instalar_fala.sh: um venv por motor de TTS
models/Qwen3.5-9B           snapshot BF16 + SHA256SUMS + .accessos-revision
cache/{uv,pip,huggingface,vllm,torch,torchinductor,triton,cuda-compute,flashinfer-base,unsloth_compiled_cache,...}
home/ config/ share/ state/ HOME e XDG_* isolados    tmp/  TMPDIR
logs/vllm.log*  logs/vigia-*.log  logs/freeze-*.txt  logs/treino-atual.log  logs/violacoes/
run/vllm.pid  run/vllm.info  run/treino.pid  run/treino.info  run/*.violacao
run/voz.pid  run/voz.info  run/voz/stt.sock (0600, diretório 0700)   logs/voz.log*
run/fala.pid  run/fala-reserva.pid  run/voz/fala.sock  run/voz/fala-reserva.sock (0600)   logs/fala*.log*
treino/data  treino/output/<experimento>/{adapter,checkpoints,logs,...}
```

Medido na simulação (dez/2026): `venv-vllm` + `venv-treino` ocupam ~10 GB
juntos (o uv usa hardlinks entre o cache e os venvs, e o torch é o mesmo nos
dois); o preflight prevê 15 + 12 GB por segurança. Modelo BF16: ~19 GB.

## Versões fixadas e fontes (pesquisa de dez/2026)

| Item | Versão | Como é fixado | Fonte |
| --- | --- | --- | --- |
| uv | 0.13.13 (binário estático musl x86_64) | `NATIVO_UV_VERSION` + `NATIVO_UV_SHA256` (`926d1122...a271`), conferido com `sha256sum -c` antes de extrair | <https://github.com/astral-sh/uv/releases/download/0.13.13/uv-x86_64-unknown-linux-musl.tar.gz.sha256>; instalação sem mexer no perfil: <https://docs.astral.sh/uv/reference/installer/> |
| Python | 3.12.13 gerenciado pelo uv | `NATIVO_PYTHON_VERSION`; `UV_PYTHON_INSTALL_DIR`, `UV_PYTHON_BIN_DIR` e `--no-bin` | <https://docs.astral.sh/uv/reference/environment/>, <https://docs.astral.sh/uv/reference/storage/> |
| vLLM | 0.34.0 (wheel `cp38-abi3-manylinux_2_28_x86_64`, sha256 `79ca4b3c...4ca2`) | `requisitos/vllm.lock.txt` com hash | <https://pypi.org/project/vllm/0.34.0/>; release notes: <https://newreleases.io/project/github/vllm-project/vllm/release/v0.34.0> ("PyTorch stays at 2.14.0. FlashInfer 0.7.3"; CUDA 13.0 no PyPI) |
| torch | 2.14.0 (build CUDA 13.0 do próprio PyPI: depende de `cuda-toolkit==13.0.3`) | locks | <https://pypi.org/project/torch/2.14.0/> |
| Unsloth / unsloth_zoo | 2026.11.8 / 2026.11.8 (20/11/2026) | `requisitos/treino.lock.txt` | <https://pypi.org/project/unsloth/2026.11.8/>; Qwen3.5 exige transformers v5: <https://unsloth.ai/docs/de/modelle/qwen3.5/fine-tune> |
| transformers / TRL / PEFT | 5.17.0 / 1.15.0 / 0.22.0 (tetos do Unsloth: `transformers<=5.17.0`, `trl<=1.15.0`) | lock | metadados do PyPI |
| flash-linear-attention | 0.6.1 (wheel pura) | lock | <https://pypi.org/project/flash-linear-attention/0.6.1/> |
| ziglang (zig cc) | 0.16.0, só quando o host não tem gcc/clang + libc6-dev | `requisitos/ferramentas.lock.txt` com hash | <https://pypi.org/project/ziglang/0.16.0/> |
| causal-conv1d | opcional, fora do lock | `NATIVO_CAUSAL_CONV1D_WHL_URL` + `_SHA256` | <https://pypi.org/project/causal-conv1d/1.7.0/> (só sdist) |

Respostas da pesquisa:

- **vLLM 0.34.0 sem Docker**: `uv pip install vllm` com o PyPI basta. Os binários
  de release são compilados com CUDA 13.0 e o vLLM 0.34 exige `torch==2.14.0`, cujo
  wheel no PyPI já é CUDA 13.0. A documentação sugere `uv pip install vllm
  --torch-backend=auto` (ou `pip install vllm --extra-index-url
  https://download.pytorch.org/whl/cu130`); aqui não é preciso nem um nem outro,
  porque o lock com hash fixa o build exato do PyPI (`instalar.sh` confere
  `torch.version.cuda == 13.0`). Python 3.11-3.14, compute capability >= 7.5
  (a L4 é sm_89), driver R580+ para CUDA 13: o driver 595 (CUDA 13.2) atende.
  Fonte: <https://docs.vllm.ai/en/latest/getting_started/installation/gpu/>.
  Depois de instalar, a documentação manda rodar `vllm download-kernels`
  (kernels pré-compilados do FlashInfer). `instalar.sh` chama o equivalente com a
  arquitetura explícita (`python -m flashinfer download-kernels --sm sm89`),
  porque sem GPU visível a detecção automática falha.
- **uv sem sudo**: o tarball de cada release traz o binário estático e um
  `.sha256` ao lado. `instalar.sh` baixa a versão fixada direto do GitHub,
  confere o sha256 e extrai em `ferramentas/` (equivale a
  `UV_UNMANAGED_INSTALL`/`UV_NO_MODIFY_PATH` do instalador oficial, sem executar
  script remoto e sem mexer em `~/.bashrc`).
- **Python 3.12 gerenciado num diretório escolhido**: sim. `UV_PYTHON_INSTALL_DIR`
  define onde o uv instala os Pythons; **atenção**: o uv também cria por padrão
  `~/.local/bin/python3.12` (testado: acontece com o uv 0.13.13). Por isso
  `instalar.sh` usa `uv python install --no-bin` e `UV_PYTHON_BIN_DIR` dentro de
  `ASSISTANT_DATA_DIR`.
- **Unsloth para Qwen3.5**: venv próprio (Unsloth limita transformers, TRL e
  torch); Qwen3.5 exige transformers v5; LoRA BF16 do 9B pede ~22 GB segundo a
  Unsloth. Kernels do Gated DeltaNet: no transformers 5.17 o Qwen3.5 usa o pacote
  `fla` instalado (conferido: `chunk_gated_delta_rule` vem de
  `fla.ops.gated_delta_rule.chunk`) e cai para PyTorch puro só no `causal_conv1d`
  (convolução curta, barata) se o pacote não existir.

## Decisões e limites

- **Sem rede no treino**: `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`,
  `HF_DATASETS_OFFLINE=1` sempre; com `NATIVO_TREINO_SEM_REDE=auto`, também um
  namespace de rede vazio (`unshare -rn`, sem root, só loopback) quando o kernel
  permite. O vLLM não pode usar namespace de rede (a porta 127.0.0.1:8000 precisa
  ser do host); ele roda offline pelas variáveis.
- **Limite de memória sem root**: `systemd-run --user --scope -p MemoryMax=` só
  quando o controlador `memory` está delegado ao usuário **e** o usuário tem
  *linger* (sem linger, o `user@UID.service` para no logout e leva o escopo
  junto). Senão: `oom_score_adj=500` e a vigia mata a sessão quando o PSS passa
  do limite. `ulimit -v` não serve: o CUDA reserva centenas de GB de endereço
  virtual (UVM) e falharia; `RLIMIT_RSS` é ignorado pelo Linux.
- **NUMA**: `numactl --physcpubind=<CPUSET> --preferred=<nó>` (vLLM) e
  `--membind=<nó>` (treino) quando existe `numactl`; sem ele (não dá para instalar
  sem sudo), `taskset -c <CPUSET>` e memória por first-touch no nó das CPUs.
- **Processos em segundo plano**: `setsid nohup`, sessão própria (o PID da
  sessão é o do wrapper; `EngineCore` e workers ficam na mesma sessão), código de
  saída em `run/<papel>.status`. Sobrevivem ao logout SSH (`KillUserProcesses=no`,
  padrão do Ubuntu). **Não voltam sozinhos depois de um reboot**, de propósito:
  toda subida passa pelo preflight.
- **GPU por UUID**: o CUDA aceita o UUID em `CUDA_VISIBLE_DEVICES`, e o vLLM 0.34
  converte UUID em índice físico pelo NVML. Em nenhum momento o processo recebe
  a GPU 0; se, mesmo assim, algum PID da sessão aparecer nela, a sessão morre.
- **Sem pip no host**: tudo vem do uv fixado; os venvs têm `pip` só porque o
  FlashInfer o usa para baixar os kernels (`--seed`).
- **Proxy/CA**: o uv respeita `HTTPS_PROXY` e `SSL_CERT_FILE` do ambiente.
- **Compilador C**: o Triton 3.8 (vLLM com `torch.compile`, kernels do Gated
  DeltaNet, Unsloth, FLA) compila o lançador CUDA na primeira execução e procura
  `$CC`, `gcc` ou `clang`. No container esse compilador já vem; no host, sem sudo,
  não dá para instalar. `instalar.sh` e o preflight compilam uma biblioteca de
  teste com o compilador que o Triton vai escolher; se o host não tiver um
  utilizável, `instalar.sh` instala o `zig cc` (ziglang, fixado por hash) e
  `ambiente.sh` exporta `CC`/`CXX` para ele.
- **Rede só no loopback**: o vLLM com uma GPU ainda cria o grupo CPU do gloo, que
  por padrão escuta no IP do hostname (pode ser o da LAN); no treino trl/FSDP2, o
  rendezvous do torch escuta em `0.0.0.0`. `ambiente.sh` prende gloo/NCCL no `lo`,
  `subir_vllm.sh` reprova qualquer socket da sessão fora de `127.0.0.1`/`::1`
  (`ss`), `VLLM_EXTRA_ARGS` não pode mudar `--host`/`--port`/`--uds`/`--config`, e o
  backend trl com 2 GPUs exige o namespace de rede vazio.
- **Interrupção e parada**: a vigia sobe logo depois do lançamento. Ctrl+C ou
  queda do SSH antes disso matam o processo lançado (falha fechada); depois disso
  o processo segue vigiado. Para parar: `parar_vllm.sh` ou `parar_treino.sh`
  (nunca `pkill`). Uma violação registrada (`run/<papel>.violacao`) bloqueia a
  próxima subida até o operador passar `--violacao-conferida` (o registro vai
  para `logs/violacoes/`). Um PID de `run/` vivo mas sem a marca do papel (número
  reaproveitado depois de um reboot) é tratado como arquivo velho.

## Testes feitos (container de nuvem, sem GPU)

- `bash -n`, `shellcheck -x` (0.11, sem avisos de nível warning) e `py_compile`.
- `instalar.sh` real num ext4 separado montado em `/srv/dados` (loop): uv com
  sha256, Python 3.12.13, `venv-vllm` (vLLM 0.34.0, torch 2.14.0+cu130),
  `venv-treino` (Unsloth 2026.11.8 etc.), `venv-eval`; segunda execução em 25 s
  (idempotente); nenhum cache em `~/.cache`, `~/.local`, `~/.nv`, `~/.triton` ou `/tmp`.
- `ambiente.sh` recusando `ASSISTANT_DATA_DIR` e repositório no FS de `/`.
- Preflight nativo com `nvidia-smi` falso e `/sys` falso: aprova, reprova GPU 0,
  GPU ocupada, NUMA errado, disco de dados insuficiente, saída de treino em `/`;
  disco `/` baixo vira só AVISO.
- `subir_vllm.sh`/`status.sh`/`parar_vllm.sh`/`--recriar` e `smoke_test.sh` com
  um vLLM falso (HTTP + processo filho registrado no `nvidia-smi` falso);
  violação na subida (processo na GPU 0: morto e abortado), violação em execução
  (vigia mata em ~2 s) e limite de memória pela vigia.
- `treinar.sh gerar|ambiente|tokens|carga` (o carga até o carregamento do modelo,
  que é falso no teste) e `avaliar.sh --dry-run` (100%).
- Mesmos argumentos do `vllm serve` no container antes e depois da extração de
  `vllm/argumentos.sh` (diff vazio, com e sem LoRA e `VLLM_EXTRA_ARGS`).
