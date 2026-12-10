# Guia de Customização

Este guia mostra como adaptar modelos, limites de contexto, gatilhos e escopo de instalação do `antigravity-advisor`.

---

## 1. Trocar os modelos fixados no MCP

Liste primeiro os slugs exatos disponíveis na sua conta:

```bash
agy models
```

Em seguida, edite as constantes no topo de [`mcp/advisor_server.py`](../mcp/advisor_server.py):

```python
ADVISOR_MODEL = "gemini-4-neon-high"      # ex.: "gemini-4-neon-xhigh" ou "claude-opus-5-5-high"
REVIEWER_MODEL = "gemini-4-carbon-high"   # ex.: "claude-opus-5-5-high" ou "gemini-4-neon-high"
ESCALATED_MODELS = (
    "gemini-4-hydrogen-xhigh",
    "gemini-4-neon-high",
    "gemini-4-neon-xhigh",
    "gemini-4-carbon-high",
)
```

Se alterar os modelos permitidos ou os nomes de referência, atualize também a tabela de papéis em [`skills/advisor/SKILL.md`](../skills/advisor/SKILL.md).

> Após qualquer edição em `mcp/advisor_server.py`, **reinicie o Antigravity** (ou recarregue o MCP) para que o processo Python em execução leia o novo código. Se tiver instalado sem `--link`, rode `./install.sh --force` antes de reiniciar.

---

## 2. Ajustar limites de contexto e timeouts

No mesmo arquivo [`mcp/advisor_server.py`](../mcp/advisor_server.py):

- **Teto absoluto do argumento `-p`:** `MAX_PROMPT_BYTES = 96 * 1024` (mantenha abaixo de `120 * 1024` no Linux para evitar `E2BIG`).
- **Excerpts de `files_to_read` (`consult_advisor` e `run_escalated_worker`):** `max_per_file=15000`, `max_total=35000`.
- **Revisão (`_collect_review_context`):** diff limitado a `35000` chars e arquivos não rastreados a `max_per_file=15000` com teto dinâmico de `25000` até `55000` chars (reaproveitando orçamento ocioso de diff e priorizando código sobre documentação).
- **Timeouts por tool:**
  - `consult_advisor`: `120s`
  - `run_reviewer`: `300s`
  - `run_escalated_worker`: `300s`

---

## 3. Customizar os subagentes nativos

Os subagentes vivem em:
- [`agents/advisor-researcher/agent.md`](../agents/advisor-researcher/agent.md) (`model: flash`, `commandExecutionPolicy: off`)
- [`agents/advisor-worker/agent.md`](../agents/advisor-worker/agent.md) (`model: inherit`, `commandExecutionPolicy: sandbox`)

> **Atenção:** Evite adicionar uma lista manual `tools:` no frontmatter YAML sem conferir os nomes exatos da sua versão/superfície do Antigravity — a documentação oficial registra um bug conhecido em que nomes de tools não mapeados no YAML podem travar o subagente.

---

## 4. Usar apenas em um repositório específico (escopo de workspace)

Se você não quiser instalar globalmente em `~/.gemini/config/`, pode versionar a skill e os subagentes dentro do seu projeto:

```text
seu-projeto/
└── .agents/
    ├── skills/advisor/SKILL.md
    └── agents/
        ├── advisor-researcher/agent.md
        └── advisor-worker/agent.md
```

O servidor MCP pode ser configurado no `.agents/mcp_config.json` do projeto ou globalmente em `~/.gemini/config/mcp_config.json`.

---

## 5. Ativar automaticamente em todas as conversas (opcional)

Por padrão, `/advisor` é uma **Skill sob demanda** (zero interferência em sessões comuns). Caso prefira deixar o protocolo sempre ativo em todas as conversas, crie uma regra global em `~/.gemini/config/rules/advisor.md` com `trigger: always_on` (ou inclua a skill via `@[Advisor](../skills/advisor/SKILL.md)`). Tenha em mente que isso aumentará o consumo de cota em tarefas rotineiras.

---

## 6. Fluxo recomendado para evoluir este repositório

1. Instale em modo symlink:
   ```bash
   ./install.sh --link --force
   ```
2. Edite `mcp/advisor_server.py`, `skills/advisor/SKILL.md` ou `agents/*/agent.md` diretamente no clone Git.
3. Rode os testes offline:
   ```bash
   python3 -m unittest discover -s tests -v
   ```
4. Reinicie o Antigravity quando alterar `mcp/advisor_server.py` (alterações em `SKILL.md` são relidas automaticamente entre turnos).
5. Faça `git commit` e `git push` para manter sua versão sincronizada no GitHub.
