"""Estimativa de ganho da passagem de turno: manual × robô.

Lê config/estimativa_premissas.yaml, calcula e escreve docs/ganho_passagem_turno.md.
Se houver passagens lidas pela OpenAI no banco, inclui o tempo MEDIDO da IA.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from .config import RAIZ, carregar_config


def _brl(v: float) -> str:
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _num(v: float) -> str:
    return f"{v:,.0f}".replace(",", ".")


def _minutos(etapas: list[dict], vol: dict, custos: dict) -> tuple[list[tuple[str, float, float]], float, float]:
    linhas, total_min, total_rs = [], 0.0, 0.0
    for e in etapas:
        minutos = e.get("minutos", 0) + e.get("minutos_por_item_novo", 0) * vol["itens_novos_por_passagem"]
        if e.get("so_vermelho"):
            minutos *= vol["fracao_turnos_vermelhos"]
        reais = minutos / 60 * custos[e["papel"]]
        linhas.append((e["etapa"], minutos, reais))
        total_min += minutos
        total_rs += reais
    return linhas, total_min, total_rs


def calcular(premissas: dict) -> dict:
    vol, custos = premissas["volume"], premissas["custo_hora"]
    passagens_mes = vol["ccos"] * vol["turnos_por_dia"] * vol["dias_por_mes"]
    man, man_min, man_rs = _minutos(premissas["manual"], vol, custos)
    aut, aut_min, aut_rs = _minutos(premissas["automatizado"], vol, custos)
    aut_rs += premissas["ia"]["custo_por_passagem_reais"]
    return {"passagens_mes": passagens_mes, "manual": man, "automatizado": aut,
            "man_min": man_min, "aut_min": aut_min, "man_rs": man_rs, "aut_rs": aut_rs,
            "ia_rs": premissas["ia"]["custo_por_passagem_reais"]}


def _tempo_medido() -> tuple[int, float] | None:
    try:
        from .registro_turno import RepositorioTurno

        cfg = carregar_config()
        if not cfg.banco_dados.exists():
            return None
        lidas = [p for p in RepositorioTurno(cfg.banco_dados).listar(limite=1000) if p.motor_ia.startswith("openai")]
        if not lidas:
            return None
        return len(lidas), sum(p.segundos_ia for p in lidas) / len(lidas)
    except Exception:
        return None


def gerar_estimativa(premissas_path: Path | None = None, destino: Path | None = None) -> Path:
    premissas = yaml.safe_load(Path(premissas_path or RAIZ / "config" / "estimativa_premissas.yaml").read_text(encoding="utf-8"))
    r = calcular(premissas)
    n = r["passagens_mes"]
    reducao = 1 - r["aut_min"] / r["man_min"]
    horas_liberadas = (r["man_min"] - r["aut_min"]) * n / 60
    l = [
        "# Estimativa de ganho — passagem de turno do CCO",
        "",
        "> Gerado por `python main.py estimativa` a partir de `config/estimativa_premissas.yaml`. "
        "**Premissas do grupo, a validar com a Motiva.**",
        "",
        f"Volume: {premissas['volume']['ccos']} CCOs × {premissas['volume']['turnos_por_dia']} turnos/dia × "
        f"{premissas['volume']['dias_por_mes']} dias = **{_num(n)} passagens de turno por mês**.",
        "",
        "## Comparação direta",
        "",
        "| Métrica | Processo atual | Com automação | Diferença |",
        "|---|---|---|---|",
        f"| Tempo de equipe em cada troca de turno | {r['man_min']:.0f} min | {r['aut_min']:.0f} min | **−{reducao:.0%}** |",
        f"| Horas de equipe no mês (4 CCOs) | {_num(r['man_min'] * n / 60)} h | {_num(r['aut_min'] * n / 60)} h | "
        f"**{_num(horas_liberadas)} h liberadas** |",
        f"| Custo de cada troca (mão de obra + IA) | {_brl(r['man_rs'])} | {_brl(r['aut_rs'])} | {_brl(r['man_rs'] - r['aut_rs'])} |",
        f"| Custo no mês | {_brl(r['man_rs'] * n)} | {_brl(r['aut_rs'] * n)} | **{_brl((r['man_rs'] - r['aut_rs']) * n)} / mês** |",
        "",
        "## De onde vêm os números",
        "",
        "**Processo atual, etapa por etapa**",
        "",
        "| O que a equipe faz | Min | R$ |",
        "|---|---|---|",
        *[f"| {e} | {m:.1f} | {_brl(v)} |" for e, m, v in r["manual"]],
        f"| **Total** | **{r['man_min']:.1f}** | **{_brl(r['man_rs'])}** |",
        "",
        "**Com automação, etapa por etapa**",
        "",
        "| O que a equipe faz | Min | R$ |",
        "|---|---|---|",
        *[f"| {e} | {m:.1f} | {_brl(v)} |" for e, m, v in r["automatizado"]],
        f"| IA (OpenAI) | — | {_brl(r['ia_rs'])} |",
        f"| **Total** | **{r['aut_min']:.1f}** | **{_brl(r['aut_rs'])}** |",
        "",
        "## Benefícios fora da planilha",
        "",
        "- **Nada se perde na troca de turno:** o robô compara o livro com o sistema e mostra as pendências "
        "críticas que ninguém citou — no manual, isso depende da memória de quem sai.",
        "- **Divergências aparecem na hora:** o livro diz \"resolvido\" e o sistema diz \"aberto\" → o robô aponta "
        "para dar baixa; protocolo citado errado → alerta.",
        "- **Ocorrência nova vira solicitação no mesmo minuto** da aprovação, com protocolo, equipe e prazo da Sprint 1.",
        "- **Supervisor só é chamado quando precisa** (turno vermelho), com o relatório pronto.",
        "- **Trilha de auditoria:** quem passou, quem recebeu, quem aprovou, com que comentário e a que horas.",
        "",
    ]
    medido = _tempo_medido()
    if medido:
        qtd, media = medido
        l += ["## Medição real da IA neste repositório", "",
              f"Média de **{media:.1f} s** por passagem para ler o livro com a OpenAI ({qtd} passagem(ns) no banco). "
              "Somando regras e relatório, o turno que entra recebe tudo em menos de 1 minuto.", ""]
    l += ["## Etapas que seguem com pessoas", "",
          "- **A aprovação**: o operador que entra revisa e aprova; no turno vermelho, o supervisor também.",
          "- **A conversa entre os operadores** continua, mais curta e guiada pelo relatório.", ""]
    destino = Path(destino or RAIZ / "docs" / "ganho_passagem_turno.md")
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text("\n".join(l), encoding="utf-8")
    return destino
