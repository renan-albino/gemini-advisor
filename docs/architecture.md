# Arquitetura do `antigravity-advisor`

Este documento detalha como o modo **Hybrid Advisor** funciona por baixo dos panos no Google Antigravity, quais decisões de segurança foram adotadas e quais são as diferenças estruturais em relação ao `/advisor` do Claude Code e ao modo nativo `Orchestrator`.

---

## 1. Por que um modelo híbrido (MCP + Subagentes Nativos + Skill)?

No Antigravity, subagentes customizados em Markdown (`~/.gemini/config/agents/<nome>/agent.md`) aceitam apenas **tiers abstratos** no campo `model:` (`inherit`, `flash`, `pro`), sem permitir fixar um modelo e *thinking effort* específicos (como `gemini-4-neon-high`, `gemini-4-carbon-high` ou `gemini-4-hydrogen-xhigh`).

Para combinar o melhor dos dois mundos:

1. **MCP Server (`mcp/advisor_server.py`)** — garante **modelo e esforço exatos** usando a CLI oficial em modo headless (`agy -p --model <slug>`), conforme permitido pelos Termos de Serviço do Antigravity para chamadas como tool/subagente:
   - `consult_advisor` → `gemini-4-neon-high` com `--mode plan` e `--json-schema`.
   - `run_reviewer` → `gemini-4-carbon-high` com `--mode plan` (read-only).
   - `run_escalated_worker` → `gemini-4-hydrogen-xhigh` (padrão), `gemini-4-neon-high`, `gemini-4-neon-xhigh` ou `gemini-4-carbon-high`, com `--mode accept-edits` ou `--mode plan`.
2. **Subagentes nativos (`agents/`)** — mantêm paralelismo real, monitoramento visual e permissões interativas para o trabalho cotidiano:
   - `advisor-researcher` (`model: flash`, `commandExecutionPolicy: off`) — buscas read-only.
   - `advisor-worker` (`model: inherit`, `commandExecutionPolicy: sandbox`) — execução delegada padrão.
3. **Skill `/advisor` (`skills/advisor/SKILL.md`)** — ativa o protocolo sob demanda via comando `/advisor` sem impor custo nem regras em conversas normais.

---

## 2. Mecanismos de segurança e confiabilidade do servidor MCP

### Guarda anti-recursão (`AGY_ADVISOR_CHILD=1`)
Como `~/.gemini/config/mcp_config.json` é global, qualquer subprocesso `agy -p` iniciado pelo servidor MCP também tenta conectar ao servidor `advisor`.
- Ao invocar `agy -p`, `_run_agy` injeta `AGY_ADVISOR_CHILD=1` no ambiente do processo filho.
- Quando `advisor_server.py` detecta `AGY_ADVISOR_CHILD=1`:
  - `tools/list` retorna `{"tools": []}` (handshake limpo, sem erros de inicialização);
  - `tools/call` bloqueia qualquer execução retornando `isError: true`.
- Nos subagentes nativos (`invoke_subagent`), a prevenção é feita explicitamente nas instruções dos arquivos `agent.md` e reforçada no `Prompt` conforme `SKILL.md`.

### Proteção contra `E2BIG` (`MAX_ARG_STRLEN`) e bloat de tokens
No Linux, um único argumento em `argv` (como `-p <prompt>`) tem limite de **128 KiB (131.072 bytes)**.
- `_read_file_excerpts` limita trechos a `15.000` chars/arquivo (`35.000` total).
- `_collect_review_context` limita o diff a `35.000` chars e arquivos não rastreados/tocados a `15.000` chars/arquivo (orçamento base de `25.000` chars, reaproveitando o saldo ocioso do diff até `55.000` chars e priorizando arquivos de código/scripts sobre `.md`/`LICENSE`).
- `_run_agy` aplica um corte final rígido em bytes UTF-8 (`MAX_PROMPT_BYTES = 96 * 1024`), garantindo que `execve` nunca falhe com `Argument list too long`.

### Coleta segura de contexto Git no `run_reviewer`
- Usa `git -c core.quotepath=false status --porcelain=v1 -uall -z` para interpretar caminhos separados por NUL (`\0`), evitando bugs com espaços, aspas e acentos UTF-8.
- Em repositórios recém-inicializados (sem commit `HEAD`), coleta tanto `git diff --cached` (staged) quanto `git diff` (unstaged).
- Evita duplicar arquivos já cobertos pelo `git diff`, lendo o conteúdo completo apenas de arquivos não rastreados (`??`) ou quando não há diff/Git.

### Suporte a Windows via WSL (`wsl.exe` bridge)
No Windows, o `install.ps1` registra o servidor MCP em `%USERPROFILE%\.gemini\config\mcp_config.json` executando `wsl.exe -d <distro> -- python3 ~/.gemini/config/mcp/advisor_server.py`.
- Quando `advisor_server.py` detecta execução dentro do WSL (`WSL_DISTRO_NAME`, `WSL_INTEROP` ou `/proc/version`), traduz automaticamente caminhos recebidos do Antigravity Windows (`C:\...`, `C:/...`, `\\wsl$\<distro>\...`, `\\wsl.localhost\<distro>\...` e caminhos relativos com `\`) via `wslpath -u` (com fallback em Python puro) antes de validar o workspace, ler arquivos ou executar `git`.
- Também inclui `~/.local/bin` no `PATH` dos processos filhos para que a CLI `agy` funcione mesmo em invocações não-interativas de `wsl.exe`.

### Limpeza de processos e *framing* `stdio`
- Cada chamada `agy -p` roda com `stdin=subprocess.DEVNULL` em um *process group* isolado (`start_new_session=True` no POSIX / `CREATE_NEW_PROCESS_GROUP` no Windows). Em caso de timeout, `_terminate_process_group` encerra o grupo inteiro (`os.killpg` no POSIX ou `taskkill /F /T /PID` no Windows) e fecha `stdout`/`stderr`.
- `_read_message` opera sobre `sys.stdin.buffer` (binário), suportando tanto NDJSON padrão do MCP *stdio* quanto headers `Content-Length` contados exatamente em **bytes UTF-8**.

---

## 3. Comparação com alternativas

| Característica | Claude Code `/advisor` | Antigravity `Orchestrator` | `antigravity-advisor` (este repo) |
| :--- | :--- | :--- | :--- |
| **Como acessa o histórico** | *Server tool* lê toda a conversa (sem cache próprio) | Troca interna Planner ↔ Executor no mesmo turno | Resumo explícito + trechos/diff enviados via MCP |
| **Controle de modelo exato** | Via `/advisor <modelo>` | Planner/Executor no App e CLI `1.5.x+` (não disponível em IDE extensions) | Qualquer slug de `agy models` fixado no MCP |
| **Escalada de *thinking effort*** | Fixa no advisor | Configurada no par Planner/Executor | Neon recomenda `low/medium/high/xhigh` e escala via `run_escalated_worker` |
| **Troca de modelo da conversa aberta** | Não muda o modelo principal | Automática no turno | Não altera o seletor da conversa aberta; escala por delegação |
| **Disponibilidade por superfície** | Claude Code | Antigravity App e CLI (`1.5.x+`) | App, CLI e IDE (qualquer superfície com MCP + Skills) |

---

## 4. Limitações conhecidas

- **Seletor da conversa principal:** uma tool MCP não pode mudar programaticamente o modelo/*effort* do chat principal aberto. Quando o Neon recomenda `xhigh`, o fluxo delega o bloco pesado via `run_escalated_worker` e avisa o usuário caso valha subir o seletor manualmente para os próximos turnos.
- **Permissões de shell em modo headless (`agy -p`):** comandos shell executados dentro de `run_escalated_worker` em `accept-edits` dependem das regras em `~/.gemini/antigravity-cli/settings.json` (`permissions.allow`). Por isso, o worker é instruído a aplicar edições nos arquivos e deixar a execução de testes/comandos para o agente principal interativo.
- **Recarregamento após edições no `.py`:** o servidor MCP fica residente em memória por sessão; após alterar `mcp/advisor_server.py`, reinicie o Antigravity ou recarregue os servidores MCP.
