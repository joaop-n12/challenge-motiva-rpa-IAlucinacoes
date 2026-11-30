"""E-mails da passagem de turno (usa o mesmo Notificador da Sprint 1).

- aprovação pendente → operador que entra (ou supervisor, na 2ª etapa);
- pedido do livro → operador que sai, quando a passagem chegou sem livro;
- devolução → operador que sai, com o motivo;
- passagem concluída → CCO, operador que entra e supervisão, com o relatório anexo.
"""

from __future__ import annotations

import html
import os
from email.message import EmailMessage
from pathlib import Path

from .modelos_turno import CRITICIDADE, PassagemTurno
from .notificacao import Notificador, _html, _texto

CORES = {"VERDE": "#067647", "AMARELO": "#b54708", "VERMELHO": "#b42318"}


def _url(p: PassagemTurno) -> str:
    return f"{os.environ.get('URL_PAINEL', 'http://localhost:8000').rstrip('/')}/turnos/{p.id}"


def _rotulo_turno(turno: str) -> str:
    """2026-11-30-NOITE -> 'NOITE de 30/11/2026'."""
    partes = turno.split("-")
    if len(partes) == 4:
        return f"{partes[3]} de {partes[2]}/{partes[1]}/{partes[0]}"
    return turno


class NotificadorTurno:
    def __init__(self, base: Notificador):
        self.base = base

    def _msg(self, tipo, para, assunto, paragrafos, cor, copias=None, extras=None) -> EmailMessage:
        return self.base._mensagem(tipo, para, assunto, _texto(assunto, paragrafos, None, extras),
                                   _html(assunto, cor, paragrafos, None, extras), copias=copias)

    def aprovacao_pendente(self, p: PassagemTurno, para: str, papel: str, copias=None) -> EmailMessage:
        rel = p.relatorio or {}
        assunto = (f"[{p.codigo}][{p.criticidade}] Passagem de turno aguardando "
                   f"{'o supervisor' if papel == 'SUPERVISOR' else 'sua aprovação'} — {_rotulo_turno(p.turno)}")
        paragrafos = [
            f"Passagem de turno de <strong>{html.escape(p.operador_saida)}</strong> para "
            f"<strong>{html.escape(p.operador_entrada)}</strong> ({html.escape(p.concessao)}).",
            f"<strong>{CRITICIDADE.get(p.criticidade, p.criticidade)}.</strong> "
            f"{html.escape(rel.get('resumo_executivo', ''))}",
            f"Revise e aprove no painel: <a href=\"{_url(p)}\">{_url(p)}</a>",
        ]
        extras = [("Prioridades", "\n".join(f"• {x}" for x in rel.get("prioridades", [])))] if rel.get("prioridades") else None
        return self._msg("turno_aprovacao_pendente", para, assunto, paragrafos, CORES.get(p.criticidade, "#475467"),
                         copias, extras)

    def pedido_livro(self, p: PassagemTurno, para: str, motivo: str) -> EmailMessage:
        assunto = f"[{p.codigo}] Envie o livro do turno {_rotulo_turno(p.turno)}"
        paragrafos = [
            f"{html.escape(p.operador_saida.split()[0])}, a passagem de turno para "
            f"<strong>{html.escape(p.operador_entrada)}</strong> foi aberta, mas <strong>não pode seguir</strong>: "
            f"{html.escape(motivo)}",
            "Envie a foto ou o PDF do livro de ocorrências pelo painel, ou dite o resumo ao agente de voz. "
            "Enquanto isso o turno não é passado.",
        ]
        return self._msg("turno_pedido_livro", para, assunto, paragrafos, "#b54708")

    def devolucao(self, p: PassagemTurno, para: str, quem: str, motivo: str) -> EmailMessage:
        assunto = f"[{p.codigo}] Passagem de turno devolvida — {_rotulo_turno(p.turno)}"
        paragrafos = [f"<strong>{html.escape(quem)}</strong> devolveu a passagem de turno.",
                      f"<strong>Motivo:</strong> {html.escape(motivo)}",
                      "Corrija o livro e envie de novo pelo painel ou pelo agente de voz."]
        return self._msg("turno_devolucao", para, assunto, paragrafos, "#b42318")

    def concluida(self, p: PassagemTurno, para: str, copias: list[str], relatorio_html: Path | None) -> EmailMessage:
        rel = p.relatorio or {}
        assunto = f"[{p.codigo}][{p.criticidade}] Passagem de turno concluída — {_rotulo_turno(p.turno)}"
        aprovadores = ", ".join(f"{a['nome']} ({a['papel'].lower()})" for a in p.aprovacoes if a["decisao"] == "APROVAR")
        paragrafos = [
            f"Turno passado de <strong>{html.escape(p.operador_saida)}</strong> para "
            f"<strong>{html.escape(p.operador_entrada)}</strong>. Aprovado por {html.escape(aprovadores)}.",
            html.escape(rel.get("resumo_executivo", "")),
        ]
        if p.solicitacoes_abertas:
            paragrafos.append("Solicitações abertas a partir do livro: <strong>"
                              + ", ".join(p.solicitacoes_abertas) + "</strong>.")
        extras = [("Relatório de passagem", rel.get("texto_passagem", ""))]
        msg = self._msg("turno_concluido", para, assunto, paragrafos, CORES.get(p.criticidade, "#475467"),
                        copias, extras)
        if relatorio_html and Path(relatorio_html).exists():
            msg.add_attachment(Path(relatorio_html).read_bytes(), maintype="text", subtype="html",
                               filename=Path(relatorio_html).name)
        return msg
