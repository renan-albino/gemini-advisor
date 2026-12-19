# antigravity-advisor

Modo **Hybrid Advisor (`/advisor`)** para o **Google Antigravity** (App, CLI `agy` e IDE), inspirado no [`/advisor` do Claude Code](https://code.claude.com/docs/en/advisor) e no projeto [SpaikSaucus/claude-advisor](https://github.com/SpaikSaucus/claude-advisor).

A ideia é manter a sessão principal em um modelo rápido e econômico (como **Gemini 4 Hydrogen**) e escalar sob demanda para modelos mais fortes em momentos decisivos — com triagem de *thinking effort*, subagentes especializados e revisão independente de código antes da conclusão.

---

## Arquitetura híbrida

```mermaid
flowchart LR
    U["Usuário: /advisor &lt;tarefa&gt;"] --> M["Sessão Principal<br/>(ex.: Gemini 4 Hydrogen Medium/High)"]
    M -->|"1. Triagem / Travou / Pivot / Final"| A["MCP: consult_advisor<br/>(gemini-4-neon-high, --mode plan)"]
    A -->|"complexity, recommended_effort,<br/>escalation_decision, subagents"| M
    M -->|"Pesquisa read-only"| R["Subagente: advisor-researcher<br/>(tier flash)"]
    M -->|"Subtarefa padrão"| W["Subagente: advisor-worker<br/>(tier inherit)"]
    M -->|"Escalada de effort/modelo"| E["MCP: run_escalated_worker<br/>(hydrogen-xhigh / neon / carbon)"]
    M -->|"Revisão pré-entrega"| V["MCP: run_reviewer<br/>(gemini-4-carbon-high, --mode plan)"]
```

| Papel | Modelo | Mecanismo | Responsabilidade |
| :--- | :--- | :--- | :--- |
| **Main Coordinator** | Modelo da sessão (recomendado: `Gemini 4 Hydrogen Medium/High`) | Chat principal | Coordena o fluxo, edita arquivos rotineiros e roda testes |
| **Advisor** | `gemini-4-neon-high` | MCP `consult_advisor` | Triagem inicial, decisão de *thinking effort*/escalada e orientação estratégica (~100–150 palavras) |
| **Researcher** | Tier `flash` | Subagente nativo `advisor-researcher` | Buscas rápidas e read-only no código ou na web |
| **Standard Worker** | Tier `inherit` | Subagente nativo `advisor-worker` | Implementação isolada sem chamar tools do advisor |
| **Escalated Worker** | `gemini-4-hydrogen-xhigh` *(ou `neon-high`/`xhigh`, `carbon-high`)* | MCP `run_escalated_worker` | Executa etapas complexas quando o Advisor recomenda subir esforço ou modelo |
| **Reviewer** | `gemini-4-carbon-high` | MCP `run_reviewer` | Revisão independente e read-only via `git status` + `git diff` antes de encerrar |

---

## Estrutura do repositório

```text
antigravity-advisor/
├── README.md                          # Guia principal e instalação rápida
├── LICENSE                            # Licença MIT
├── install.sh                         # Instalador Linux/macOS/WSL (cópia, --link ou --install-deps)
├── uninstall.sh                       # Desinstalador Linux/macOS/WSL
├── install.ps1                        # Instalador Windows via WSL (instala Python/Git/agy no WSL + MCP bridge)
├── uninstall.ps1                      # Desinstalador Windows + WSL
├── mcp/
│   └── advisor_server.py              # Servidor MCP stdio (Python stdlib, zero dependências)
├── skills/
│   └── advisor/
│       └── SKILL.md                   # Skill sob demanda /advisor
├── agents/
│   ├── advisor-researcher/
│   │   └── agent.md                   # Subagente read-only (flash)
│   └── advisor-worker/
│       └── agent.md                   # Subagente worker (inherit)
├── docs/
│   ├── architecture.md                # Detalhes técnicos, anti-recursão e limitações
│   ├── customization.md               # Como trocar modelos, limites e escopo por projeto
│   └── token-costs.md                 # Medições reais de tokens e dicas de economia
├── tests/
│   └── test_advisor_server.py         # Testes unitários e de protocolo MCP (sem chamadas pagas)
└── .github/
    └── workflows/
        └── test.yml                   # CI automática (unittest + validação de scripts)
```

---

## Pré-requisitos

- **Google Antigravity** (App, CLI ou IDE) autenticado em um plano com acesso a `gemini-4-neon-high`, `gemini-4-carbon-high` e `gemini-4-hydrogen-xhigh` (verifique com `agy models`).
- **Antigravity CLI (`agy`)** instalada e autenticada no `PATH` (o servidor MCP executa `agy -p` em modo headless com suas credenciais locais).
- **Python 3.10+** (apenas biblioteca padrão — nenhum `pip install` necessário).
- **Git** (usado pelo `run_reviewer` para coletar `git status` e `git diff`).
- **Linux, macOS ou Windows (via WSL):**
  - No **Windows**, o instalador `install.ps1` roda o servidor MCP, Python, Git e a CLI `agy` dentro do **WSL** (`wsl.exe`) e traduz automaticamente caminhos Windows (`C:\...`, `\\wsl.localhost\...`) para caminhos POSIX. Basta ter uma distribuição Linux no WSL (`wsl --install -d Ubuntu`).

---

## Instalação rápida

### Windows (via WSL — recomendado no Windows)

No PowerShell (não precisa instalar Python, Git nem `agy` no Windows — tudo roda pelo WSL):

```powershell
# Se ainda não tiver WSL com Ubuntu instalado:
# wsl --install -d Ubuntu

git clone https://github.com/renan-albino/gemini-advisor.git
cd gemini-advisor
.\install.ps1
```

Se já houver uma instalação anterior, use `.\install.ps1 -Force`. Para escolher uma distribuição WSL específica, use `.\install.ps1 -Distro Ubuntu-22.04`.

O `install.ps1` automaticamente:
1. Garante `python3` (3.10+), `git`, `curl` e a CLI `agy` instalados dentro do WSL (use `-SkipDeps` para pular).
2. Instala a skill `/advisor`, os subagentes e o servidor MCP tanto no WSL (`~/.gemini/config/`) quanto no Windows (`%USERPROFILE%\.gemini\config\`).
3. Configura o `mcp_config.json` do Windows para executar `advisor_server.py` via `wsl.exe -d <distro> -- python3 ...`.

> **Primeira autenticação da CLI no WSL:** se ainda não tiver feito login na CLI `agy` dentro do WSL, rode uma vez:
> ```powershell
> wsl -- ~/.local/bin/agy
> ```
> conclua o login com Google e saia com `Ctrl+D` duas vezes. Depois **reinicie o Antigravity**.

### Linux / macOS / direto no WSL (cópia para `~/.gemini/config/`)

```bash
git clone https://github.com/renan-albino/gemini-advisor.git
cd gemini-advisor
./install.sh --install-deps
```

Se já houver uma instalação anterior e você quiser sobrescrever:

```bash
./install.sh --force
```

### Modo desenvolvimento (symlinks para editar direto no repositório)

Para evoluir a skill, os subagentes ou o servidor MCP direto neste repositório Git sem precisar reinstalar a cada alteração:

```bash
./install.sh --link --force
```

> **Importante:** Após instalar ou editar `mcp/advisor_server.py`, **reinicie o Antigravity** (ou recarregue o servidor MCP e abra uma nova conversa) para que o novo processo MCP e os subagentes em `~/.gemini/config/agents/` sejam carregados.

---

## Como usar

1. Selecione um modelo rápido na conversa principal — recomendado: **Gemini 4 Hydrogen (Medium ou High)**.
2. Invoque a skill sob demanda com **`/advisor`** seguido da sua tarefa:

```text
/advisor Refatore o módulo de autenticação para suportar refresh tokens com rotação segura e adicione testes unitários.
```

3. O fluxo seguirá 4 momentos-chave (evitando chamadas desnecessárias em tarefas triviais):
   - **Triagem inicial (`triage`):** após ler os arquivos iniciais, consulta o `gemini-4-neon-high` para avaliar complexidade, esforço recomendado e subagentes.
   - **Bloqueio (`stuck`):** se o mesmo erro persistir após 2 tentativas diferentes.
   - **Mudança de rota (`pivot`):** antes de trocar de arquitetura/estratégia.
   - **Entrega (`run_reviewer` + `final`):** revisão independente com `gemini-4-carbon-high` seguida da validação final no `gemini-4-neon-high`.

---

## Estimativa resumida de tokens

Cada chamada `agy -p` inicia uma sessão headless nova com *cold-start* medido de **~9,8k–11k tokens de input**:

- **Sem ativar `/advisor`:** ~100 tokens/turno (skill em *progressive disclosure* e MCP *lazy-loaded*).
- **Consulta única `consult_advisor` (`Neon High`, `--mode plan`):** ~11k–13k tokens.
- **Revisão `run_reviewer` (`Carbon High`, `--mode plan`, diff pequeno/médio):** ~10,5k–30k tokens.
- **Tarefa padrão multi-arquivo:** ~65k–105k tokens de overhead total (~40k–60k em `Neon`/`Carbon` + restante em `flash`).
- **Tarefa complexa com escalada `Hydrogen XHigh`:** ~125k–240k tokens de overhead total.

Veja a tabela completa e medições reais em [docs/token-costs.md](./docs/token-costs.md).

---

## Desenvolvimento e testes

Execute a suíte de testes locais (100% offline, zero gasto de cota):

```bash
python3 -m unittest discover -s tests -v
```

Valide também a sintaxe dos scripts de instalação:

```bash
bash -n install.sh uninstall.sh
```

---

## Desinstalação

**Windows (via WSL):**

```powershell
.\uninstall.ps1
```

**Linux / macOS / WSL:**

```bash
./uninstall.sh
```

Remove apenas os arquivos do `advisor` em `~/.gemini/config/` (e no Windows `%USERPROFILE%\.gemini\config\`) e desregistra a entrada `advisor` em `mcp_config.json`, sem tocar em outras skills, regras ou servidores MCP.

---

## Documentação adicional

- [Arquitetura e garantias de segurança](./docs/architecture.md)
- [Guia de customização (modelos, limites e escopo por projeto)](./docs/customization.md)
- [Estimativa detalhada de tokens e economia de cota](./docs/token-costs.md)

---

## Licença

MIT — veja [LICENSE](./LICENSE).
