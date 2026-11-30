# Estimativa de ganho — passagem de turno do CCO

> Gerado por `python main.py estimativa` a partir de `config/estimativa_premissas.yaml`. **Premissas do grupo, a validar com a Motiva.**

Volume: 4 CCOs × 3 turnos/dia × 30 dias = **360 passagens de turno por mês**.

## Comparação direta

| Métrica | Processo atual | Com automação | Diferença |
|---|---|---|---|
| Tempo de equipe em cada troca de turno | 79 min | 18 min | **−77%** |
| Horas de equipe no mês (4 CCOs) | 474 h | 108 h | **366 h liberadas** |
| Custo de cada troca (mão de obra + IA) | R$ 77,42 | R$ 17,05 | R$ 60,37 |
| Custo no mês | R$ 27.870,00 | R$ 6.138,00 | **R$ 21.732,00 / mês** |

## De onde vêm os números

**Processo atual, etapa por etapa**

| O que a equipe faz | Min | R$ |
|---|---|---|
| Operador que sai passa o livro a limpo / escreve e-mail de passagem | 15.0 | R$ 13,75 |
| Conversa de passagem (os dois operadores, 15 min cada) | 30.0 | R$ 27,50 |
| Operador que entra confere no sistema o que está aberto e o que vence | 15.0 | R$ 13,75 |
| Abrir solicitações das ocorrências novas (6 min cada) | 9.0 | R$ 8,25 |
| Supervisor lê os e-mails de passagem e liga para entender o turno crítico | 10.0 | R$ 14,17 |
| **Total** | **79.0** | **R$ 77,42** |

**Com automação, etapa por etapa**

| O que a equipe faz | Min | R$ |
|---|---|---|
| Operador que sai fotografa/envia o livro (ou dita ao agente de voz) | 2.0 | R$ 1,83 |
| Conversa de passagem curta, guiada pelo relatório (5 min cada) | 10.0 | R$ 9,17 |
| Operador que entra revisa o relatório e aprova | 5.0 | R$ 4,58 |
| Supervisor revisa e aprova (só turno vermelho) | 1.0 | R$ 1,42 |
| IA (OpenAI) | — | R$ 0,05 |
| **Total** | **18.0** | **R$ 17,05** |

## Benefícios fora da planilha

- **Nada se perde na troca de turno:** o robô compara o livro com o sistema e mostra as pendências críticas que ninguém citou — no manual, isso depende da memória de quem sai.
- **Divergências aparecem na hora:** o livro diz "resolvido" e o sistema diz "aberto" → o robô aponta para dar baixa; protocolo citado errado → alerta.
- **Ocorrência nova vira solicitação no mesmo minuto** da aprovação, com protocolo, equipe e prazo da Sprint 1.
- **Supervisor só é chamado quando precisa** (turno vermelho), com o relatório pronto.
- **Trilha de auditoria:** quem passou, quem recebeu, quem aprovou, com que comentário e a que horas.

## Medição real da IA neste repositório

Média de **8.2 s** por passagem para ler o livro com a OpenAI (2 passagem(ns) no banco). Somando regras e relatório, o turno que entra recebe tudo em menos de 1 minuto.

## Etapas que seguem com pessoas

- **A aprovação**: o operador que entra revisa e aprova; no turno vermelho, o supervisor também.
- **A conversa entre os operadores** continua, mais curta e guiada pelo relatório.
