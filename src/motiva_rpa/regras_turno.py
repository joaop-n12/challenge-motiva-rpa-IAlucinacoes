"""Regras de decisão da passagem de turno.

A IA só LÊ o livro. Aqui, com código auditável e limites em config/turno.yaml:

1. **Cruzamento livro × sistema** — cada ocorrência é ligada à solicitação da
   Sprint 1 (pelo protocolo citado ou pela proximidade de km) e o robô aponta:
   - livro diz "resolvido", sistema diz aberta → CONFERIR_BAIXA;
   - ocorrência sem solicitação e não resolvida → ABRIR_SOLICITACAO;
   - protocolo citado que não existe → alerta.
2. **Prioridade de cada item** — CRITICA (interdição ativa ou risco imediato),
   ALTA (prazo vencendo no próximo turno ou solicitação de urgência alta), NORMAL.
3. **Pendências que o livro esqueceu** — solicitações abertas importantes da
   concessão que não aparecem no livro.
4. **Criticidade do turno e alçada** (a regra de decisão principal):
   - VERMELHO (algo acontecendo na pista agora: interdição ativa ou risco
     imediato; ou livro ilegível) → operador que entra **e** supervisor do CCO;
   - AMARELO (alertas, pendências ou itens de prioridade alta) → só o operador
     que entra, com comentário quando um alerta exige;
   - VERDE → só o operador que entra.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from .modelos import STATUS_ABERTOS, Solicitacao, agora, formatar_km
from .modelos_turno import Alerta, AnaliseTurno, ItemPassagem, LeituraLivro
from .registro import Repositorio
from .trechos import CadastroTrechos

CATEGORIAS_SEM_SOLICITACAO = {"OCORRENCIA_TRAFEGO", "FORA_ESCOPO"}  # o próprio CCO trata


@dataclass
class ConfigTurno:
    turnos: dict[str, int]
    cco: dict[str, dict]
    pessoas: list[dict]
    horizonte_sla_horas: float = 8
    raio_vinculo_km: float = 1.5
    confianca_minima: float = 0.6
    urgencias_pendencia: list[str] = field(default_factory=lambda: ["CRITICA", "ALTA"])
    extensoes: list[str] = field(default_factory=lambda: [".pdf", ".jpg", ".jpeg", ".png", ".webp"])
    tamanho_maximo_mb: float = 15

    @classmethod
    def carregar(cls, caminho: Path) -> "ConfigTurno":
        d = yaml.safe_load(Path(caminho).read_text(encoding="utf-8"))
        regras, arquivos = d.get("regras", {}), d.get("arquivos", {})
        return cls(
            turnos=d["turnos"], cco=d["cco"], pessoas=d["pessoas"],
            horizonte_sla_horas=float(regras.get("horizonte_sla_horas", 8)),
            raio_vinculo_km=float(regras.get("raio_vinculo_km", 1.5)),
            confianca_minima=float(regras.get("confianca_minima", 0.6)),
            urgencias_pendencia=list(regras.get("urgencias_pendencia", ["CRITICA", "ALTA"])),
            extensoes=[e.lower() for e in arquivos.get("extensoes", [".pdf", ".jpg", ".jpeg", ".png", ".webp"])],
            tamanho_maximo_mb=float(arquivos.get("tamanho_maximo_mb", 15)),
        )

    def pessoa(self, nome: str | None) -> dict | None:
        alvo = (nome or "").strip().lower()
        return next((p for p in self.pessoas if p["nome"].lower() == alvo), None)

    def nomes(self, papel: str) -> list[str]:
        return [p["nome"] for p in self.pessoas if p["papel"] == papel]

    def turno_de(self, momento: datetime) -> str:
        """Identificador do turno em andamento: 2026-11-30-NOITE (a noite começa num dia e acaba no outro)."""
        inicios = sorted(self.turnos.items(), key=lambda kv: kv[1])
        atual, data = inicios[-1][0], momento.date()
        if momento.hour < inicios[0][1]:  # madrugada: ainda é a noite do dia anterior
            data = data - timedelta(days=1)
        else:
            for nome, hora in inicios:
                if momento.hour >= hora:
                    atual = nome
        return f"{data:%Y-%m-%d}-{atual}"


def _local(rodovia: str | None, km: float | None, sentido: str | None) -> str:
    if not rodovia:
        return "local não informado"
    texto = rodovia + (f" km {formatar_km(km)}" if km is not None else " (km não informado)")
    return texto + (f" sentido {sentido}" if sentido else "")


def _prazo(s: Solicitacao) -> datetime | None:
    return datetime.fromisoformat(s.prazo_retorno) if s.prazo_retorno else None


def _situacao_prazo(s: Solicitacao, momento: datetime, horizonte_h: float) -> str | None:
    prazo = _prazo(s)
    if prazo is None or s.status not in STATUS_ABERTOS:
        return None
    if prazo < momento:
        return f"prazo (SLA) vencido em {prazo:%d/%m %H:%M}"
    if prazo <= momento + timedelta(hours=horizonte_h):
        return f"prazo (SLA) vence às {prazo:%H:%M} de {prazo:%d/%m}, durante o próximo turno"
    return None


def analisar_turno(
    leitura: LeituraLivro,
    repo: Repositorio,
    trechos: CadastroTrechos,
    concessao: str,
    cfg: ConfigTurno,
    momento: datetime | None = None,
) -> AnaliseTurno:
    momento = momento or agora()
    abertas = [s for s in repo.listar(limite=100_000) if s.status in STATUS_ABERTOS and s.concessao == concessao]
    itens: list[ItemPassagem] = []
    alertas: list[Alerta] = []
    vinculadas: set[str] = set()

    for n, oc in enumerate(leitura.ocorrencias, 1):
        rodovia = trechos.codigo_rodovia(oc.rodovia) if oc.rodovia else None
        item = ItemPassagem(
            numero=n, descricao=oc.descricao, situacao=oc.situacao, categoria=oc.categoria,
            local=_local(rodovia, oc.km, oc.sentido), prioridade="NORMAL", rodovia=rodovia, km=oc.km,
            sentido=oc.sentido, acao_pendente=oc.acao_pendente,
            interdicao_ativa=oc.interdicao_ativa, risco_imediato=oc.risco_imediato,
        )

        # 1. vínculo com a solicitação da Sprint 1
        s: Solicitacao | None = None
        if oc.protocolo_citado:
            s = repo.por_protocolo(oc.protocolo_citado)
            if s is None:
                item.observacoes.append(f"Protocolo {oc.protocolo_citado} citado no livro não existe no sistema.")
                alertas.append(Alerta("ALERTA", "PROTOCOLO_INEXISTENTE",
                                      f"Item {n}: o livro cita {oc.protocolo_citado}, que não existe no sistema."))
            else:
                item.tipo_vinculo = "CITADO"
        if s is None and rodovia and oc.km is not None:
            candidatas = [a for a in abertas if a.rodovia == rodovia and a.km is not None
                          and abs(a.km - oc.km) <= cfg.raio_vinculo_km]
            candidatas.sort(key=lambda a: (a.categoria != oc.categoria, abs(a.km - oc.km)))
            if candidatas and candidatas[0].categoria == oc.categoria:
                s = candidatas[0]
                item.tipo_vinculo = "PROXIMIDADE"
                item.observacoes.append(f"Sem protocolo no livro; ligado a {s.protocolo} pela categoria e pelo km.")
        if s is not None:
            item.vinculo = s.protocolo
            vinculadas.add(s.protocolo)

        # 2. divergências e propostas
        if s is not None and s.status in STATUS_ABERTOS and oc.situacao == "RESOLVIDA":
            item.proposta = "CONFERIR_BAIXA"
            alertas.append(Alerta("ALERTA", "DIVERGENCIA_LIVRO_SISTEMA",
                                  f"Item {n}: o livro diz que está resolvido, mas {s.protocolo} segue "
                                  f"{s.status.lower()} no sistema — conferir e dar baixa."))
        elif s is not None and s.status not in STATUS_ABERTOS and oc.situacao != "RESOLVIDA":
            item.proposta = "ABRIR_SOLICITACAO"
            alertas.append(Alerta("ALERTA", "DIVERGENCIA_LIVRO_SISTEMA",
                                  f"Item {n}: {s.protocolo} está {s.status.lower()} no sistema, mas o livro "
                                  "diz que o problema continua — proposta de nova solicitação."))
        elif s is None and oc.situacao != "RESOLVIDA" and oc.categoria not in CATEGORIAS_SEM_SOLICITACAO:
            item.proposta = "ABRIR_SOLICITACAO"
            if not rodovia or oc.km is None:
                item.observacoes.append("Falta rodovia ou km: a solicitação será aberta pedindo o complemento.")

        if rodovia:
            trecho = trechos.localizar(rodovia, oc.km)
            if trecho and trecho.concessao != concessao:
                item.observacoes.append(f"Trecho da concessão {trecho.nome_concessao}, não desta.")

        # 3. prioridade
        prazo_txt = _situacao_prazo(s, momento, cfg.horizonte_sla_horas) if s else None
        if prazo_txt and oc.situacao != "RESOLVIDA":
            item.observacoes.append(f"{s.protocolo}: {prazo_txt}.")
        if oc.situacao != "RESOLVIDA" and (oc.interdicao_ativa or oc.risco_imediato):
            item.prioridade = "CRITICA"
        elif oc.situacao != "RESOLVIDA" and (prazo_txt or (s and s.urgencia in ("CRITICA", "ALTA"))):
            item.prioridade = "ALTA"
        itens.append(item)

    # 4. pendências do sistema que o livro não citou
    pendencias = []
    for s in sorted(abertas, key=lambda a: (_prazo(a) or momento + timedelta(days=999))):
        if s.protocolo in vinculadas:
            continue
        prazo_txt = _situacao_prazo(s, momento, cfg.horizonte_sla_horas)
        if s.urgencia not in cfg.urgencias_pendencia and not prazo_txt:
            continue
        motivo = prazo_txt or f"urgência {s.urgencia.lower()}"
        pendencias.append({"protocolo": s.protocolo, "urgencia": s.urgencia, "categoria": s.categoria,
                           "local": s.localizacao, "resumo": s.resumo, "equipe": s.equipe_nome,
                           "prazo": s.prazo_retorno, "motivo": motivo,
                           "vencido": bool(prazo_txt and "vencido" in prazo_txt)})
    criticas_esquecidas = [p for p in pendencias if p["urgencia"] == "CRITICA"]
    if criticas_esquecidas:
        alertas.append(Alerta("ALERTA", "PENDENCIA_CRITICA_NAO_CITADA",
                              f"{len(criticas_esquecidas)} solicitação(ões) CRÍTICA(S) aberta(s) não aparece(m) no "
                              f"livro: {', '.join(p['protocolo'] for p in criticas_esquecidas)}. O operador que entra "
                              "deve confirmar que está ciente.", exige_justificativa=True))

    # 5. qualidade da leitura (exceção: livro ilegível)
    if leitura.legibilidade == "RUIM" or leitura.confianca < cfg.confianca_minima:
        alertas.append(Alerta("CRITICO", "LEITURA_DUVIDOSA",
                              f"Leitura do livro com confiança {leitura.confianca:.0%} (legibilidade "
                              f"{leitura.legibilidade.lower()}). Conferir o livro original com o operador que sai.",
                              exige_justificativa=True))
    elif leitura.trechos_ilegiveis:
        alertas.append(Alerta("ALERTA", "LEITURA_PARCIAL",
                              "Trechos não lidos com segurança: " + "; ".join(leitura.trechos_ilegiveis),
                              exige_justificativa=True))
    if leitura.instrucoes_ignoradas:
        alertas.append(Alerta("ALERTA", "INSTRUCAO_NO_LIVRO",
                              "O livro contém instruções dirigidas ao sistema, que foram ignoradas: "
                              + "; ".join(f"“{x}”" for x in leitura.instrucoes_ignoradas)))

    # 6. criticidade do turno → alçada de aprovação (regra de decisão)
    motivos = []
    for i in itens:
        if i.situacao != "RESOLVIDA" and i.interdicao_ativa:
            motivos.append(f"Interdição ativa: {i.local}.")
        elif i.situacao != "RESOLVIDA" and i.risco_imediato:
            motivos.append(f"Risco imediato: {i.local}.")
    if leitura.legibilidade == "RUIM":
        motivos.append("O livro não pôde ser lido.")
    if motivos:
        criticidade = "VERMELHO"
    elif alertas or pendencias or any(i.prioridade != "NORMAL" for i in itens):
        criticidade = "AMARELO"
        motivos = ["Há pontos de atenção (alertas, pendências ou itens de prioridade alta)."]
    else:
        criticidade = "VERDE"
        motivos = ["Sem interdição, risco ou pendência relevante."]

    return AnaliseTurno(
        itens=itens, pendencias_sistema=pendencias, alertas=alertas, criticidade=criticidade,
        motivos_criticidade=motivos,
        aprovacoes_exigidas=["OPERADOR", "SUPERVISOR"] if criticidade == "VERMELHO" else ["OPERADOR"],
    )
