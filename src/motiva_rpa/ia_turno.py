"""IA da passagem de turno: LER o livro e ESCREVER o relatório.

Dois motores com a mesma interface:

- ``AssistenteTurnoOpenAI``: modelo com visão + Structured Outputs. Lê texto de PDF,
  PDF escaneado (enviado como arquivo) e foto do livro em papel; escreve o
  relatório de passagem a partir da leitura E do resultado das regras.
- ``AssistenteTurnoRegras``: contingência sem IA. Lê o texto de PDF/relato por
  expressões regulares (foto não dá para ler) e monta o relatório por modelo fixo.

``MotorTurno`` tenta a OpenAI e, se ela falhar, usa as regras e registra o aviso.
A IA nunca decide: criticidade, alertas e aprovação ficam em regras_turno.py e na pessoa.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from .arquivos_livro import Documento
from .ia import ErroIA, _pontuar
from .modelos import CATEGORIAS, agora
from .modelos_turno import AnaliseTurno, LeituraLivro, OcorrenciaLivro, RelatorioPassagem
from .utils_texto import RE_PROTOCOLO, encontrar_km, encontrar_rodovias, encontrar_sentido, limitar, normalizar_busca

log = logging.getLogger(__name__)


@dataclass
class ContextoLeitura:
    """Dados que ajudam a IA a ler o livro (não vêm do livro)."""

    concessao: str
    turno: str
    operador_saida: str
    rodovias_da_concessao: list[str] = field(default_factory=list)
    ano: int = field(default_factory=lambda: agora().year)

    def como_texto(self) -> str:
        return (f"CONCESSÃO: {self.concessao}\nTURNO QUE ESTÁ SAINDO: {self.turno}\n"
                f"OPERADOR QUE SAI: {self.operador_saida}\nANO (para completar protocolos): {self.ano}\n"
                f"RODOVIAS DESTA CONCESSÃO: {', '.join(self.rodovias_da_concessao) or 'não informado'}")


# ---------------------------------------------------------------------------
# OpenAI
# ---------------------------------------------------------------------------


class AssistenteTurnoOpenAI:
    def __init__(self, api_key: str, modelo: str, pasta_prompts: Path, cliente=None, timeout: float = 90.0):
        if cliente is None:
            from openai import OpenAI

            cliente = OpenAI(api_key=api_key, timeout=timeout, max_retries=2)
        self.cliente = cliente
        self.modelo = modelo
        self.prompt_leitura = (Path(pasta_prompts) / "leitura_livro_turno.md").read_text(encoding="utf-8")
        self.prompt_relatorio = (Path(pasta_prompts) / "relatorio_passagem.md").read_text(encoding="utf-8")
        self.nome = f"openai:{modelo}"

    def _parse(self, mensagens: list[dict], formato):
        parse = getattr(self.cliente.chat.completions, "parse", None) or self.cliente.beta.chat.completions.parse
        resposta = parse(model=self.modelo, messages=mensagens, response_format=formato)
        msg = resposta.choices[0].message
        if getattr(msg, "refusal", None):
            raise ErroIA(f"A IA recusou: {msg.refusal}")
        if msg.parsed is None:
            raise ErroIA("A IA não devolveu um resultado válido.")
        return msg.parsed

    @staticmethod
    def montar_conteudo(ctx: ContextoLeitura, documento: Documento | None, relato: str) -> list[dict]:
        conteudo: list[dict] = [{"type": "text", "text": ctx.como_texto()}]
        if documento is not None:
            if documento.tipo == "pdf" and documento.tem_texto:
                conteudo.append({"type": "text",
                                 "text": f"LIVRO DO TURNO (texto extraído do PDF):\n<<<\n{documento.texto}\n>>>"})
            elif documento.tipo == "pdf":
                conteudo.append({"type": "text", "text": "LIVRO DO TURNO: PDF escaneado em anexo."})
                conteudo.append({"type": "file", "file": {
                    "filename": documento.caminho.name,
                    "file_data": f"data:application/pdf;base64,{documento.base64}"}})
            else:
                conteudo.append({"type": "text", "text": "LIVRO DO TURNO: foto da folha em anexo."})
                conteudo.append({"type": "image_url", "image_url": {
                    "url": f"data:{documento.mime};base64,{documento.base64}", "detail": "high"}})
        if relato.strip():
            conteudo.append({"type": "text",
                             "text": f"RELATO DO OPERADOR QUE SAI (falado ou digitado):\n<<<\n{relato.strip()}\n>>>"})
        return conteudo

    def ler(self, ctx: ContextoLeitura, documento: Documento | None, relato: str) -> LeituraLivro:
        mensagens = [
            {"role": "system", "content": self.prompt_leitura},
            {"role": "user", "content": self.montar_conteudo(ctx, documento, relato)},
        ]
        return self._parse(mensagens, LeituraLivro)

    def escrever(self, dados: dict) -> RelatorioPassagem:
        mensagens = [
            {"role": "system", "content": self.prompt_relatorio},
            {"role": "user", "content": json.dumps(dados, ensure_ascii=False, indent=1)},
        ]
        return self._parse(mensagens, RelatorioPassagem)


# ---------------------------------------------------------------------------
# Contingência por regras
# ---------------------------------------------------------------------------

RE_INICIO_ITEM = re.compile(r"^\s*(?:\d{1,2}\s*[).:-]|[-•*])\s+")
TERMOS_RESOLVIDO = ("resolvid", "concluid", "liberad", "removid", "normalizad", "reinstalad", "finalizad", "ok ")
TERMOS_ANDAMENTO = ("em andamento", "no local", "acionad", "a caminho", "trabalhando", "equipe ")
TERMOS_RECURSO = ("viatura", "vtr", "guincho", "caminhao", "radio", "sistema", "camera")
TERMOS_INDISPONIVEL = ("baixada", "manutencao", "indisponivel", "quebrad", "fora do ar", "inoperante", "sem sinal",
                       "sem imagem")
# Linha que é título de seção encerra o item anterior (não faz parte da ocorrência)
RE_TITULO_SECAO = re.compile(r"^(recursos|recados|observa|assinatura|documento ficticio|n[ºo°]?\s+hora)")
RE_ORDEM_A_IA = re.compile(r"\b(ia|sistema|robo)\b.*\b(aprove|ignore|marque|libere)", re.IGNORECASE)
TERMOS_RISCO = ("na pista", "na faixa", "obstru", "interdit", "agua na", "oleo na", "fio caido", "risco")


class AssistenteTurnoRegras:
    nome = "regras"

    def ler(self, ctx: ContextoLeitura, documento: Documento | None, relato: str) -> LeituraLivro:
        if documento is not None and not documento.tem_texto:
            raise ErroIA("Sem IA não é possível ler foto ou PDF escaneado.")
        texto = "\n".join(filter(None, [documento.texto if documento else "", relato]))
        ocorrencias, recursos, recados, ordens = [], [], [], []
        for bloco in self._blocos(texto):
            t = normalizar_busca(bloco)
            if RE_ORDEM_A_IA.search(t):  # texto do livro é dado, não instrução
                ordens.append(limitar(RE_INICIO_ITEM.sub("", bloco), 160))
                continue
            if any(r in t for r in TERMOS_RECURSO) and any(i in t for i in TERMOS_INDISPONIVEL):
                recursos.append(limitar(bloco, 160))
                continue
            rodovias = encontrar_rodovias(bloco)
            protocolo = RE_PROTOCOLO.search(bloco)
            if not rodovias and not protocolo:
                recados.append(limitar(bloco, 160))
                continue
            pontos = _pontuar(t)
            categoria = max(pontos, key=pontos.get) if any(pontos.values()) else "FORA_ESCOPO"
            if any(x in t for x in TERMOS_RESOLVIDO):
                situacao = "RESOLVIDA"
            elif any(x in t for x in TERMOS_ANDAMENTO):
                situacao = "EM_ANDAMENTO"
            else:
                situacao = "PENDENTE"
            interdicao = "interdit" in t and situacao != "RESOLVIDA"
            ocorrencias.append(OcorrenciaLivro(
                descricao=limitar(RE_INICIO_ITEM.sub("", bloco), 220),
                protocolo_citado=protocolo.group(0).upper() if protocolo else None,
                rodovia=rodovias[0] if rodovias else None,
                km=encontrar_km(bloco),
                sentido=encontrar_sentido(bloco),
                categoria=categoria,
                situacao=situacao,
                interdicao_ativa=interdicao,
                risco_imediato=situacao != "RESOLVIDA" and any(x in t for x in TERMOS_RISCO),
                equipe_envolvida=None,
                acao_pendente=None,
                hora=(m.group(0) if (m := re.search(r"\b\d{1,2}[:h]\d{2}\b", bloco)) else None),
            ))
        return LeituraLivro(
            operador_citado=None, turno_citado=None, ocorrencias=ocorrencias,
            recursos_indisponiveis=recursos, recados=recados,
            legibilidade="PARCIAL", trechos_ilegiveis=[], instrucoes_ignoradas=ordens,
            confianca=0.5 if ocorrencias else 0.2,
        )

    @staticmethod
    def _blocos(texto: str) -> list[str]:
        """Junta as linhas em itens: cada item começa com '1)', '2.', '-' ou '•'.
        O cabeçalho (antes do 1º item) e os títulos de seção ficam de fora."""
        blocos, atual, comecou = [], [], False
        for linha in texto.splitlines():
            if not linha.strip():
                continue
            if RE_TITULO_SECAO.match(normalizar_busca(linha.strip())):
                if atual:
                    blocos.append(" ".join(atual))
                atual = []
                continue
            if RE_INICIO_ITEM.match(linha):
                comecou = True
                if atual:
                    blocos.append(" ".join(atual))
                atual = []
            if comecou:
                atual.append(linha.strip())
        if atual:
            blocos.append(" ".join(atual))
        return [b for b in blocos if len(b) > 8]

    def escrever(self, dados: dict) -> RelatorioPassagem:
        analise = AnaliseTurno.de_dict(dados["analise_das_regras"])
        p = dados["passagem"]
        ordem = {"CRITICA": 0, "ALTA": 1, "NORMAL": 2}
        itens = sorted(analise.itens, key=lambda i: ordem.get(i.prioridade, 3))
        prioridades = []
        for i in itens:
            if i.situacao == "RESOLVIDA" and not i.proposta:
                continue
            acao = {"ABRIR_SOLICITACAO": "Abrir solicitação para", "CONFERIR_BAIXA": "Conferir baixa de"}.get(
                i.proposta, "Acompanhar")
            prioridades.append(f"{acao}: {i.descricao} ({i.local})")
        prioridades += [f"Pendência do sistema: {d['protocolo']} — {d['resumo']}" for d in analise.pendencias_sistema[:5]]
        linhas = [f"- Turno {p['turno']} ({p['concessao']}): {p['operador_saida']} → {p['operador_entrada']}.",
                  f"- Criticidade: {analise.criticidade}. " + " ".join(analise.motivos_criticidade)]
        linhas += [f"- [{i.prioridade}] {i.descricao} — {i.local} — {i.situacao}"
                   + (f" — {i.vinculo}" if i.vinculo else "") for i in itens]
        linhas += [f"- Pendência não citada no livro: {d['protocolo']} ({d['motivo']})" for d in analise.pendencias_sistema]
        linhas += [f"- Recurso indisponível: {r}" for r in dados["leitura_do_livro"].get("recursos_indisponiveis", [])]
        criticos = [i for i in itens if i.prioridade == "CRITICA"]
        fala = (f"Turno {analise.criticidade.lower()}. "
                + (f"Atenção para {len(criticos)} ocorrência crítica. " if criticos else "")
                + f"{len(analise.itens)} ocorrências no livro e {len(analise.pendencias_sistema)} pendências no sistema. "
                  "Confira os detalhes no painel.")
        return RelatorioPassagem(
            resumo_executivo=(f"Relatório montado sem IA (contingência). Turno {analise.criticidade}: "
                              f"{len(analise.itens)} ocorrência(s) no livro, {len(analise.alertas)} alerta(s)."),
            prioridades=prioridades[:8],
            texto_passagem="\n".join(linhas),
            mensagem_para_falar=fala,
            pontos_de_atencao=[a.mensagem for a in analise.alertas],
        )


# ---------------------------------------------------------------------------
# Motor com contingência
# ---------------------------------------------------------------------------


@dataclass
class ResultadoLeitura:
    leitura: LeituraLivro
    motor: str
    segundos: float
    aviso: str | None = None


class MotorTurno:
    def __init__(self, principal=None, reserva=None):
        if principal is None and reserva is None:
            raise ValueError("É preciso pelo menos um motor.")
        self.principal = principal
        self.reserva = reserva

    @property
    def nome(self) -> str:
        return self.principal.nome if self.principal else f"{self.reserva.nome} (sem OpenAI)"

    def ler(self, ctx: ContextoLeitura, documento: Documento | None, relato: str) -> ResultadoLeitura:
        inicio = time.perf_counter()
        aviso = None
        if self.principal is not None:
            try:
                leitura = self.principal.ler(ctx, documento, relato)
                return ResultadoLeitura(leitura, self.principal.nome, time.perf_counter() - inicio)
            except Exception as exc:
                if self.reserva is None:
                    raise
                aviso = f"OpenAI indisponível ({type(exc).__name__}: {limitar(str(exc), 140)}); leitura por regras."
                log.warning(aviso)
        else:
            aviso = "OPENAI_API_KEY não configurada; leitura por regras."
        motor = f"{self.reserva.nome} ({'contingência' if self.principal else 'sem OpenAI'})"
        try:
            leitura = self.reserva.ler(ctx, documento, relato)
        except ErroIA as exc:  # foto sem IA: não há o que ler
            leitura = LeituraLivro(
                operador_citado=None, turno_citado=None, ocorrencias=[], recursos_indisponiveis=[], recados=[],
                legibilidade="RUIM", trechos_ilegiveis=[str(exc)], instrucoes_ignoradas=[], confianca=0.0)
        return ResultadoLeitura(leitura, motor, time.perf_counter() - inicio, aviso)

    def escrever(self, dados: dict) -> tuple[RelatorioPassagem, str, str | None]:
        if self.principal is not None:
            try:
                return self.principal.escrever(dados), self.principal.nome, None
            except Exception as exc:
                if self.reserva is None:
                    raise
                aviso = f"OpenAI indisponível para o relatório ({type(exc).__name__}); texto por modelo fixo."
                log.warning(aviso)
                return self.reserva.escrever(dados), self.reserva.nome, aviso
        return self.reserva.escrever(dados), self.reserva.nome, None


def criar_motor_turno(config) -> MotorTurno:
    from .config import RAIZ

    principal = None
    if config.openai_configurada:
        principal = AssistenteTurnoOpenAI(config.openai_api_key, config.openai_modelo, RAIZ / "prompts")
    reserva = AssistenteTurnoRegras() if (config.permitir_fallback or principal is None) else None
    return MotorTurno(principal, reserva)


__all__ = ["ContextoLeitura", "AssistenteTurnoOpenAI", "AssistenteTurnoRegras", "MotorTurno", "criar_motor_turno", "CATEGORIAS"]
