"""Fluxo de ponta a ponta da passagem de turno do CCO (Sprint 2).

    registrar()  livro (PDF / foto / relato) → IA lê → regras cruzam com o sistema
                 → IA escreve o relatório → fila de aprovação
    decidir()    operador que entra aprova/devolve; no turno VERMELHO o supervisor também
    _efetivar_passagem()  SÓ depois da última aprovação: abre as solicitações dos itens novos
                 (pipeline da Sprint 1), registra no histórico das solicitações citadas,
                 gera o relatório e avisa CCO, operador e supervisão.

Painel web, agente de voz e linha de comando chamam estas mesmas funções.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

from .config import RAIZ, Config, carregar_config
from .arquivos_livro import DocumentoInvalido, ler_documento, validar_arquivo
from .ia_turno import ContextoLeitura, MotorTurno, criar_motor_turno
from .modelos import Entrada, agora
from .modelos_turno import STATUS_TURNO, PassagemTurno
from .notificacao_turno import NotificadorTurno
from .pipeline import Pipeline
from .regras_turno import ConfigTurno, analisar_turno
from .registro_turno import RepositorioTurno

log = logging.getLogger(__name__)

ARQUIVO_CONFIG = RAIZ / "config" / "turno.yaml"


class ErroPassagem(Exception):
    """Exceção de negócio: a operação foi recusada com um motivo claro."""

    def __init__(self, codigo: str, mensagem: str):
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem


@dataclass
class Decisao:
    passagem: PassagemTurno
    mensagem: str


class FluxoTurno:
    def __init__(self, pipeline: Pipeline, motor: MotorTurno | None = None, cfg: ConfigTurno | None = None):
        self.p = pipeline
        self.config: Config = pipeline.config
        self.cfg = cfg or ConfigTurno.carregar(ARQUIVO_CONFIG)
        self.motor = motor or criar_motor_turno(self.config)
        self.repo = RepositorioTurno(self.config.banco_dados)
        self.notificador = NotificadorTurno(pipeline.notificador)
        self.pasta_livros = self.config.banco_dados.parent / "livros"
        self.pasta_relatorios = self.config.pasta_saida / "turnos"

    @classmethod
    def criar(cls, config: Config | None = None) -> "FluxoTurno":
        return cls(Pipeline.criar(config or carregar_config()))

    # ------------------------------------------------------------------
    # utilidades
    # ------------------------------------------------------------------
    def _email(self, nome: str) -> str | None:
        pessoa = self.cfg.pessoa(nome)
        return pessoa.get("email") if pessoa else None

    def _enviar(self, p: PassagemTurno, evento: str, montar) -> None:
        """Falha de e-mail não para o fluxo: fica registrada no histórico."""
        try:
            destino = self.p.notificador.enviar(montar(), p.codigo)
            self.repo.evento(p, evento, destino)
        except Exception as exc:
            log.error("Falha no envio (%s) de %s: %s", evento, p.codigo, exc)
            self.repo.evento(p, "FALHA_ENVIO", f"{evento}: {exc}")

    def _validar_operador(self, nome: str, quem: str) -> str:
        pessoa = self.cfg.pessoa(nome)
        if pessoa is None or pessoa["papel"] != "OPERADOR":
            raise ErroPassagem("OPERADOR_DESCONHECIDO",
                               f"{quem} '{nome}' não está cadastrado como operador do CCO. "
                               f"Operadores: {', '.join(self.cfg.nomes('OPERADOR'))}.")
        return pessoa["nome"]

    # ------------------------------------------------------------------
    # 1. registrar
    # ------------------------------------------------------------------
    def registrar(
        self,
        operador_saida: str,
        operador_entrada: str,
        concessao: str = "VIAOESTE",
        arquivo_livro: str | Path | None = None,
        relato: str = "",
        turno: str | None = None,
        canal: str = "painel",
    ) -> PassagemTurno:
        concessao = (concessao or "").strip().upper()
        if concessao not in self.cfg.cco:
            raise ErroPassagem("CONCESSAO_DESCONHECIDA",
                               f"Concessão '{concessao}' sem CCO cadastrado. Opções: {', '.join(self.cfg.cco)}.")
        saida = self._validar_operador(operador_saida, "Operador que sai")
        entrada = self._validar_operador(operador_entrada, "Operador que entra")
        if saida == entrada:
            raise ErroPassagem("MESMO_OPERADOR", "O operador que sai e o que entra precisam ser pessoas diferentes.")
        turno = turno or self.cfg.turno_de(agora())

        aberta = self.repo.aberta_do_turno(concessao, turno)
        if aberta and aberta.status != "PENDENTE_LIVRO":
            raise ErroPassagem("PASSAGEM_EM_ANDAMENTO",
                               f"Já existe a passagem {aberta.codigo} deste turno "
                               f"({STATUS_TURNO[aberta.status].lower()}). Decida ou devolva essa antes.")
        if arquivo_livro:
            try:
                validar_arquivo(Path(arquivo_livro), self.cfg.extensoes, self.cfg.tamanho_maximo_mb)
            except DocumentoInvalido as exc:
                raise ErroPassagem("ARQUIVO_INVALIDO", str(exc)) from exc

        p = self.repo.inserir(PassagemTurno(
            concessao=concessao, turno=turno, operador_saida=saida, operador_entrada=entrada,
            canal=canal, relato=(relato or "").strip(), status="PENDENTE_LIVRO"))
        self.repo.evento(p, "RECEBIDA", f"canal={canal} livro={'sim' if arquivo_livro else 'não'} "
                                        f"relato={'sim' if p.relato else 'não'}")
        # Reenvio: a passagem anterior sem livro ou devolvida é substituída por esta
        for antiga in self.repo.listar(limite=50):
            if (antiga.id != p.id and antiga.concessao == concessao and antiga.turno == turno
                    and antiga.status in ("PENDENTE_LIVRO", "DEVOLVIDA")):
                antiga.status = "REENVIADA"
                self.repo.atualizar(antiga)
                self.repo.evento(antiga, "REENVIADA", f"por {p.codigo}")

        if arquivo_livro:
            destino = self.pasta_livros / p.codigo / Path(arquivo_livro).name
            destino.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(arquivo_livro, destino)
            p.arquivo_livro = str(destino)

        # Exceção: sem livro e sem relato → não há o que passar
        documento = None
        if p.arquivo_livro:
            try:
                documento = ler_documento(Path(p.arquivo_livro))
                p.tipo_livro = documento.tipo
            except DocumentoInvalido as exc:
                p.avisos_ia.append(f"Livro descartado: {exc}")
                self.repo.evento(p, "LIVRO_ILEGIVEL", str(exc))
        if documento is None and not p.relato:
            motivo = ("o livro enviado não pôde ser aberto." if p.arquivo_livro
                      else "nenhum livro de ocorrências nem relato foi enviado.")
            self.repo.atualizar(p)
            self.repo.evento(p, "PENDENTE_LIVRO", motivo)
            email = self._email(saida)
            if email:
                self._enviar(p, "PEDIDO_LIVRO_ENVIADO", lambda: self.notificador.pedido_livro(p, email, motivo))
            log.info("%s → PENDENTE_LIVRO (%s)", p.codigo, motivo)
            return p
        if documento is None:
            p.tipo_livro = "texto"
        elif not p.tipo_livro:
            p.tipo_livro = documento.tipo

        # IA lê o livro
        ctx = ContextoLeitura(
            concessao=concessao, turno=turno, operador_saida=saida,
            rodovias_da_concessao=sorted({t.rodovia for t in self.p.trechos.trechos if t.concessao == concessao}))
        lido = self.motor.ler(ctx, documento, p.relato)
        p.leitura = lido.leitura.model_dump()
        p.motor_ia, p.segundos_ia = lido.motor, round(lido.segundos, 2)
        if lido.aviso:
            p.avisos_ia.append(lido.aviso)
        self.repo.evento(p, "LIVRO_LIDO", f"motor {p.motor_ia} · {len(lido.leitura.ocorrencias)} ocorrência(s) · "
                                          f"confiança {lido.leitura.confianca:.0%} · {p.segundos_ia:.1f} s")

        # Regras decidem
        analise = analisar_turno(lido.leitura, self.p.repo, self.p.trechos, concessao, self.cfg)
        p.analise, p.criticidade = analise.como_dict(), analise.criticidade
        self.repo.evento(p, "REGRAS_APLICADAS", f"{analise.criticidade} · {len(analise.alertas)} alerta(s) · "
                                                f"aprovação: {' + '.join(analise.aprovacoes_exigidas)}")

        # IA escreve o relatório
        dados = {
            "passagem": {"concessao": self.cfg.cco[concessao]["nome"], "turno": turno,
                         "operador_saida": saida, "operador_entrada": entrada},
            "leitura_do_livro": p.leitura,
            "analise_das_regras": p.analise,
        }
        relatorio, motor_rel, aviso = self.motor.escrever(dados)
        p.relatorio = relatorio.model_dump() | {"motor": motor_rel}
        if aviso:
            p.avisos_ia.append(aviso)

        p.status = "AGUARDANDO_OPERADOR"
        self.repo.atualizar(p)
        self.repo.evento(p, "AGUARDANDO_APROVACAO", f"operador que entra: {entrada}")
        email = self._email(entrada)
        if email:
            copias = [self.cfg.cco[concessao]["supervisor_email"]] if p.criticidade == "VERMELHO" else []
            self._enviar(p, "APROVACAO_PENDENTE_ENVIADA",
                         lambda: self.notificador.aprovacao_pendente(p, email, "OPERADOR", copias))
        log.info("%s %s → %s (%s, %.1f s)", p.codigo, turno, p.status, p.criticidade, p.segundos_ia)
        return p

    # ------------------------------------------------------------------
    # 2. decisão humana
    # ------------------------------------------------------------------
    def aprovar_ou_devolver(
        self,
        passagem_id: int,
        aprovador: str,
        decisao: str,
        comentario: str = "",
        texto_editado: str | None = None,
        abrir_itens: list[int] | None = None,
    ) -> Decisao:
        p = self.repo.obter(passagem_id)
        if p is None:
            raise ErroPassagem("NAO_ENCONTRADA", f"Passagem {passagem_id} não encontrada.")
        etapa = p.etapa_atual
        if etapa is None:
            raise ErroPassagem("NAO_AGUARDA_DECISAO",
                               f"A passagem {p.codigo} está '{STATUS_TURNO.get(p.status, p.status)}' e não espera decisão.")
        decisao = (decisao or "").strip().upper()
        if decisao not in ("APROVAR", "DEVOLVER"):
            raise ErroPassagem("DECISAO_INVALIDA", "A decisão deve ser APROVAR ou DEVOLVER.")
        pessoa = self.cfg.pessoa(aprovador)
        if pessoa is None:
            raise ErroPassagem("APROVADOR_DESCONHECIDO", f"'{aprovador}' não está cadastrado no CCO.")
        nome = pessoa["nome"]
        if nome == p.operador_saida:
            raise ErroPassagem("APROVADOR_E_QUEM_SAI", "Quem passa o turno não pode aprovar a própria passagem.")
        if etapa == "OPERADOR" and nome != p.operador_entrada:
            raise ErroPassagem("APROVADOR_ERRADO",
                               f"Esta etapa é do operador que entra ({p.operador_entrada}).")
        if etapa == "SUPERVISOR" and pessoa["papel"] != "SUPERVISOR":
            raise ErroPassagem("APROVADOR_ERRADO",
                               f"Turno VERMELHO: esta etapa é do supervisor ({', '.join(self.cfg.nomes('SUPERVISOR'))}).")
        comentario = (comentario or "").strip()
        analise = p.analise_obj

        if decisao == "DEVOLVER":
            if not comentario:
                raise ErroPassagem("MOTIVO_OBRIGATORIO", "Para devolver, escreva o motivo.")
            p.aprovacoes.append({"nome": nome, "papel": etapa, "decisao": "DEVOLVER", "comentario": comentario,
                                 "data": agora().isoformat()})
            p.status = "DEVOLVIDA"
            self.repo.atualizar(p)
            self.repo.evento(p, "DEVOLVIDA", f"{nome}: {comentario}")
            email = self._email(p.operador_saida)
            if email:
                self._enviar(p, "DEVOLUCAO_ENVIADA", lambda: self.notificador.devolucao(p, email, nome, comentario))
            return Decisao(p, f"Passagem {p.codigo} devolvida a {p.operador_saida}.")

        if analise and analise.exige_justificativa and not comentario:
            motivos = [a.mensagem for a in analise.alertas if a.exige_justificativa]
            raise ErroPassagem("JUSTIFICATIVA_OBRIGATORIA",
                               "Escreva um comentário para aprovar. Motivo: " + " | ".join(motivos))

        registro = {"nome": nome, "papel": etapa, "decisao": "APROVAR", "comentario": comentario,
                    "data": agora().isoformat()}
        if texto_editado is not None and texto_editado.strip() and \
                texto_editado.strip() != (p.relatorio.get("texto_passagem") or "").strip():
            p.relatorio["texto_passagem"] = texto_editado.strip()
            p.texto_editado = True
            self.repo.evento(p, "TEXTO_EDITADO", nome)
        if etapa == "OPERADOR":
            propostos = [i.numero for i in analise.itens if i.proposta == "ABRIR_SOLICITACAO"] if analise else []
            escolhidos = propostos if abrir_itens is None else [n for n in abrir_itens if n in propostos]
            registro["itens_para_abrir"] = escolhidos
        p.aprovacoes.append(registro)
        self.repo.evento(p, "APROVADA", f"{nome} ({etapa.lower()})" + (f": {comentario}" if comentario else ""))

        exigidas = analise.aprovacoes_exigidas if analise else ["OPERADOR"]
        if etapa == "OPERADOR" and "SUPERVISOR" in exigidas:
            p.status = "AGUARDANDO_SUPERVISOR"
            self.repo.atualizar(p)
            sup = self.cfg.cco[p.concessao]["supervisor_email"]
            self._enviar(p, "APROVACAO_PENDENTE_ENVIADA",
                         lambda: self.notificador.aprovacao_pendente(p, sup, "SUPERVISOR"))
            return Decisao(p, f"Aprovado por {nome}. Turno VERMELHO: agora falta o supervisor.")

        self._efetivar_passagem(p)
        abertas = f" Solicitações abertas: {', '.join(p.solicitacoes_abertas)}." if p.solicitacoes_abertas else ""
        return Decisao(p, f"Turno passado. Relatório em {Path(p.arquivo_relatorio).name}.{abertas}")

    # ------------------------------------------------------------------
    # 3. ação final — só depois da última aprovação humana
    # ------------------------------------------------------------------
    def _efetivar_passagem(self, p: PassagemTurno) -> None:
        analise = p.analise_obj
        escolhidos = next((a.get("itens_para_abrir", []) for a in p.aprovacoes if a["papel"] == "OPERADOR"), [])

        # a) abre na Sprint 1 as solicitações dos itens novos aprovados
        for item in (analise.itens if analise else []):
            if item.numero not in escolhidos:
                continue
            linhas = [f"Item {item.numero} do livro de ocorrências do CCO ({p.turno}), "
                      f"registrado na passagem de turno {p.codigo}.", item.descricao]
            if item.acao_pendente:
                linhas.append(f"Ação pendente: {item.acao_pendente}")
            dados = {k: str(v) for k, v in {"rodovia": item.rodovia, "km": item.km, "sentido": item.sentido,
                                             "equipe_origem": self.cfg.cco[p.concessao]["nome"],
                                             "solicitante_nome": p.operador_saida}.items() if v not in (None, "")}
            r = self.p.processar(Entrada(
                canal="turno", origem_ref=f"turno:{p.codigo}:item{item.numero}", texto="\n".join(linhas),
                assunto=f"Passagem de turno {p.codigo} — item {item.numero}", remetente_nome=p.operador_saida,
                dados_planilha=dados))
            if r.protocolo:
                p.solicitacoes_abertas.append(r.protocolo)
                item.vinculo = r.protocolo
                self.repo.evento(p, "SOLICITACAO_ABERTA", f"item {item.numero} → {r.protocolo} ({r.status})")

        # b) registra a passagem no histórico das solicitações citadas
        for item in (analise.itens if analise else []):
            if item.vinculo and item.vinculo not in p.solicitacoes_abertas:
                s = self.p.repo.por_protocolo(item.vinculo)
                if s:
                    nota = {"CONFERIR_BAIXA": " — livro diz resolvido: conferir baixa"}.get(item.proposta, "")
                    self.p.repo.registrar_evento(s, "CITADA_PASSAGEM_TURNO",
                                                 f"{p.codigo} ({p.turno}): {item.situacao.lower()}{nota}")
        if analise:
            p.analise = analise.como_dict()

        # c) relatório + avisos
        p.status = "CONCLUIDA"
        p.concluida_em = agora().isoformat()
        from .relatorio_turno import salvar_relatorio

        p.arquivo_relatorio = str(salvar_relatorio(p, self.repo.historico(p.id), self.pasta_relatorios))
        self.repo.atualizar(p)
        self.repo.evento(p, "CONCLUIDA", f"relatório {Path(p.arquivo_relatorio).name}")
        cco = self.cfg.cco[p.concessao]
        copias = [e for e in (self._email(p.operador_entrada), self._email(p.operador_saida),
                              cco["supervisor_email"]) if e]
        self._enviar(p, "RELATORIO_ENVIADO",
                     lambda: self.notificador.concluida(p, cco["email"], copias, Path(p.arquivo_relatorio)))
        log.info("%s CONCLUIDA · %d solicitação(ões) aberta(s)", p.codigo, len(p.solicitacoes_abertas))
