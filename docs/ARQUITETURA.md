# Arquitetura (Etapa 1)

O documento completo, com diagrama e discussão, está no projeto do Claude
("AccessOS Assistant — Arquitetura (Etapa 1)"). Este arquivo resume as decisões
para quem lê o código.

## Fluxo de uma pergunta

1. O operador pergunta no botão flutuante do PWA (Socket.IO já existente, sessão do usuário).
2. O backend repassa ao agente, conectado ao namespace `/assistant` por conexão de saída `wss://`
   (mesmo padrão do namespace `/controller`).
3. O agente consulta o vLLM, que devolve chamadas de ferramenta.
4. O backend executa cada ferramenta com a identidade do usuário (tenant, `TenantPermissionGuard`,
   `TenantModuleGuard`, escopo de site), via `TenantPrismaManager`.
5. O modelo redige a resposta citando a fonte; o PWA mostra link para a tela filtrada.

## Ferramentas v1 (somente leitura, no backend)

| Ferramenta | Reaproveita |
| --- | --- |
| `resolver_entidade` | `person/search`, `parking/tags`, sites, locais, câmeras |
| `buscar_passagens` | `AccessEventsService` |
| `contar_passagens` | `AccessEventsService` (agregado) |
| `ultima_passagem` | `PresenceService` |
| `observacoes_lpr` | observações de `analytics_lpr` |
| `veiculo_por_placa` | `parking/sites/:id/vehicle-by-plate` |
| `eventos_camera` | `camera-analytics/events` e `summary` |
| `ocorrencias` | `incidents` e `incidents/metrics` |
| `alarmes` | `alarm-center` e `metrics` |
| `resumo_turno` | `shift-book/entries`, `operator-shifts/current` |

Padrões: site ativo e últimas 24 horas quando a pergunta não diz; até 50 linhas com total;
credenciais mascaradas como já são hoje.

## Segurança

- Autorização sempre no backend; o token do agente autentica o serviço, não dá acesso a dados.
- Auditoria por tenant de pergunta, ferramenta, parâmetros e número de linhas.
- Dataset de treino com nomes e placas sintéticos; nenhum dado real nos pesos.
- Se o servidor GPU cair, o botão mostra "assistente indisponível" e nada mais é afetado.

## Servidor GPU

- 5x NVIDIA L4 (23 GB). A GPU 0 é usada pelo FindFace e nunca deve ser usada.
- GPUs 2 e 3 (mesmo nó NUMA) servem o vLLM e o treino; 1 e 4 ficam de reserva.
- Modo nativo (padrão): vLLM, treino e avaliação em venvs Python dentro do disco de dados
  (`/srv/dados`), instalados sem sudo; cada processo recebe só `CUDA_VISIBLE_DEVICES=<UUID>`
  e é conferido por PID no `nvidia-smi` (se aparecer na GPU 0, é morto). O disco do sistema
  e o Docker de produção não são tocados.
- Modo Docker (alternativa): o runtime padrão do Docker no host é `nvidia`, então todo
  container do assistente fixa a GPU por UUID, lido do `.env` local.
- CPU fixada no nó NUMA das GPUs usadas; nada instalado fora de `/srv/dados`.
- Alvo de portabilidade: RTX 4000 Ada (20 GB), com a mesma imagem e o mesmo compose.
