# Estimativa de Gasto de Tokens e Economia de Cota

Estes números são baseados em medições reais coletadas nos logs da Antigravity CLI (`agy -p --output-format json`) com o `advisor_server.py` v1.1.0.

---

## 1. Custo unitário por chamada

Cada invocação via `agy -p` inicia uma conversa headless nova, pagando um **cold-start fixo de ~9,8k–11k tokens de input** (system prompt e definições internas da CLI), sem reutilizar cache de chamadas anteriores.

| Componente | Modelo | Turnos | Tokens novos (medidos) | Cache interno | Latência típica |
| :--- | :--- | :---: | :--- | :--- | :--- |
| **Chat comum sem `/advisor`** | — | — | **~100 tokens/turno** | — | 0s |
| **`consult_advisor` (`--mode plan`)** | `gemini-4-neon-high` | 1 | **~11,2k** *(10,2k in + ~1k out)* | `0` | ~6s – 11s |
| **`run_reviewer` (`--mode plan`, diff curto)** | `gemini-4-carbon-high` | 1 | **~10,6k** *(9,8k in + ~0,7k out)* | `0` | ~9s – 12s |
| **`run_reviewer` (diff/arquivo grande ~25 KB)** | `gemini-4-carbon-high` | 1 | **~20k – 40k** | `0` | ~25s – 90s |
| **`run_escalated_worker`** | `gemini-4-hydrogen-xhigh` | 3–10 | **~38k – 120k** | ~45k+ | ~35s – 180s |
| **`advisor-researcher` (subagente nativo)** | tier `flash` | 3 | **~30k – 45k** | ~30k | ~10s – 25s |

---

## 2. Estimativa por porte de tarefa (overhead do `/advisor`)

Valores estimados de overhead **além** dos turnos do seu chat principal:

| Porte da tarefa | Chamadas típicas | Overhead total estimado | Distribuição aproximada |
| :--- | :--- | :--- | :--- |
| **Trivial** (1 arquivo, ajuste direto) | Skill pula advisor e reviewer | **0 tokens** *(~11k se fizer triage)* | Quase zero |
| **Padrão** (multi-arquivo sem escalada) | 1× `researcher` + 2× `Neon` (`triage`, `final`) + 1× `Carbon` (`review`) | **~65k – 105k tokens** | ~35k–60k em `Neon`/`Carbon` + ~30k–45k em `flash` |
| **Complexa** (com escalada `xhigh` + 1 consulta `stuck`/`pivot`) | 1× `researcher` + 3× `Neon` + 1× `Hydrogen XHigh` + 1× `Carbon` | **~125k – 240k tokens** | ~50k–85k em `Neon`/`Carbon` + ~40k–110k em `Hydrogen XHigh` + ~30k–45k em `flash` |

---

## 3. Comparação com o `/advisor` nativo do Claude Code

- **Sessões curtas:** este setup paga o cold-start de ~10k tokens por chamada `agy -p`.
- **Sessões longas:** tende a ser **mais econômico** que o `/advisor` do Claude Code, porque no Claude Code o advisor reprocessa a conversa inteira sem cache a cada consulta (facilmente 100k–200k+ tokens por chamada em threads longas), enquanto aqui cada `consult_advisor` recebe apenas o resumo objetivo + trechos relevantes (~11k–15k tokens).

---

## 4. Boas práticas para gastar menos cota

1. **Use `Gemini 4 Hydrogen (Medium ou High)` na conversa principal:** se o chat principal já estiver em `Gemini 4 Neon (High/XHigh)` ou `Gemini 4 Carbon (High)`, a skill pula a triagem redundante no `neon-high` (Regra 4) — nesse cenário, use apenas o `run_reviewer` para segunda opinião cruzada.
2. **Acione `/advisor` só quando houver risco arquitetural ou múltiplos arquivos:** para correções triviais, continue no chat normal (~100 tokens de overhead).
3. **Passe `context_summary` conciso e apenas arquivos essenciais em `files_to_read`:** menos texto no prompt reduz tanto input tokens quanto *thinking tokens* no `Neon` e no `Carbon`.
4. **Prefira diffs limpos antes de chamar `run_reviewer`:** o servidor deduplica arquivos já presentes no `git diff` para evitar enviar código repetido ao `Carbon`.
