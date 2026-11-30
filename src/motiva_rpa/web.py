"""Painel web da passagem de turno (FastAPI + Jinja2), junto com a API da Sprint 1.

    python main.py painel   →   http://localhost:8000

Páginas:  /  ·  /turnos/nova  ·  /turnos/{id}  ·  /turnos/{id}/relatorio
API e funções do agente de voz (Sprint 1 + Sprint 2):  /docs
"""

from __future__ import annotations

import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from . import agente_voz
from .api import criar_app
from .fluxo_turno import ErroPassagem, FluxoTurno
from .modelos import STATUS_ABERTOS, agora
from .modelos_turno import STATUS_TURNO
from .relatorio_turno import ambiente


def _nome_seguro(nome: str) -> str:
    base = Path(nome or "livro").name
    return re.sub(r"[^A-Za-z0-9._-]+", "_", base)[:80] or "livro"


def criar_web(fluxo: FluxoTurno | None = None):
    fluxo = fluxo or FluxoTurno.criar()
    agente_voz.configurar(fluxo.p)
    agente_voz.configurar_turno(fluxo)
    app = criar_app(fluxo.p)
    app.title = "Motiva — CCO: solicitações (Sprint 1) e passagem de turno (Sprint 2)"
    env = ambiente()

    def render(nome: str, status: int = 200, **ctx) -> HTMLResponse:
        return HTMLResponse(env.get_template(nome).render(motor=fluxo.motor.nome, **ctx), status_code=status)

    def obter(passagem_id: int):
        p = fluxo.repo.obter(passagem_id)
        if p is None:
            raise HTTPException(404, "Passagem não encontrada")
        return p

    def ctx_detalhe(p) -> dict:
        etapa = p.etapa_atual
        if etapa == "OPERADOR":
            aprovadores = [p.operador_entrada]
        elif etapa == "SUPERVISOR":
            aprovadores = fluxo.cfg.nomes("SUPERVISOR")
        else:
            aprovadores = []
        return {"p": p, "a": p.analise_obj, "historico": fluxo.repo.historico(p.id), "aprovadores": aprovadores}

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def painel(msg: Optional[str] = None):
        passagens = fluxo.repo.listar(limite=200)
        kpis = {s: 0 for s in STATUS_TURNO}
        for p in passagens:
            kpis[p.status] = kpis.get(p.status, 0) + 1
        momento = agora()
        abertas: dict[str, dict] = {}
        for s in fluxo.p.repo.listar(limite=100_000):
            if s.status not in STATUS_ABERTOS or not s.concessao:
                continue
            c = abertas.setdefault(s.concessao, {"concessao": s.concessao, "total": 0, "criticas": 0, "vencidas": 0})
            c["total"] += 1
            c["criticas"] += s.urgencia == "CRITICA"
            c["vencidas"] += bool(s.prazo_retorno and datetime.fromisoformat(s.prazo_retorno) < momento)
        return render("painel.html", aba="painel", passagens=passagens, kpis=kpis, msg=msg,
                      abertas=sorted(abertas.values(), key=lambda c: c["concessao"]),
                      turno_atual=fluxo.cfg.turno_de(momento))

    def form_nova(erro: str | None = None, form: dict | None = None, status: int = 200) -> HTMLResponse:
        return render("nova.html", status=status, aba="nova", erro=erro, form=form or {}, cco=fluxo.cfg.cco,
                      operadores=fluxo.cfg.nomes("OPERADOR"), turno_atual=fluxo.cfg.turno_de(agora()))

    @app.get("/turnos/nova", response_class=HTMLResponse, include_in_schema=False)
    def nova(concessao: str = "", turno: str = "", operador_saida: str = "", operador_entrada: str = ""):
        return form_nova(form={"concessao": concessao, "turno": turno, "operador_saida": operador_saida,
                               "operador_entrada": operador_entrada})

    @app.post("/turnos", include_in_schema=False)
    async def enviar(
        concessao: str = Form("VIAOESTE"), turno: str = Form(""), operador_saida: str = Form(...),
        operador_entrada: str = Form(...), relato: str = Form(""), livro: Optional[UploadFile] = File(None),
    ):
        form = {"concessao": concessao, "turno": turno, "operador_saida": operador_saida,
                "operador_entrada": operador_entrada, "relato": relato}
        with tempfile.TemporaryDirectory() as tmp:
            caminho = None
            if livro is not None and livro.filename:
                caminho = Path(tmp) / _nome_seguro(livro.filename)
                caminho.write_bytes(await livro.read())
            try:
                p = fluxo.registrar(operador_saida, operador_entrada, concessao, caminho, relato,
                                    turno.strip() or None, canal="painel")
            except ErroPassagem as exc:
                return form_nova(exc.mensagem, form, status=400)
        msg = ("Sem livro: a passagem ficou pendente e o operador que sai foi avisado."
               if p.status == "PENDENTE_LIVRO" else f"Livro lido. Turno {p.criticidade}: aguardando {p.operador_entrada}.")
        return RedirectResponse(f"/turnos/{p.id}?msg={quote(msg)}", status_code=303)

    @app.get("/turnos/{passagem_id}", response_class=HTMLResponse, include_in_schema=False)
    def detalhe(passagem_id: int, msg: Optional[str] = None):
        return render("detalhe.html", msg=msg, **ctx_detalhe(obter(passagem_id)))

    @app.post("/turnos/{passagem_id}/decisao", include_in_schema=False)
    def aprovar_ou_devolver(
        passagem_id: int, aprovador: str = Form(...), decisao: str = Form(...), comentario: str = Form(""),
        texto: str = Form(""), abrir: list[str] = Form(default=[]),
    ):
        p = obter(passagem_id)
        abrir_itens = [int(x) for x in abrir if x.isdigit()] if p.etapa_atual == "OPERADOR" else None
        try:
            r = fluxo.aprovar_ou_devolver(passagem_id, aprovador, decisao, comentario, texto or None, abrir_itens)
        except ErroPassagem as exc:
            return render("detalhe.html", status=400, erro=exc.mensagem, **ctx_detalhe(obter(passagem_id)))
        return RedirectResponse(f"/turnos/{passagem_id}?msg={quote(r.mensagem)}", status_code=303)

    @app.get("/turnos/{passagem_id}/livro", include_in_schema=False)
    def livro(passagem_id: int):
        p = obter(passagem_id)
        if not p.arquivo_livro:
            raise HTTPException(404, "Esta passagem não tem livro")
        caminho = Path(p.arquivo_livro).resolve()
        if fluxo.pasta_livros.resolve() not in caminho.parents or not caminho.exists():
            raise HTTPException(404, "Arquivo não encontrado")
        return FileResponse(caminho)

    @app.get("/turnos/{passagem_id}/relatorio", response_class=HTMLResponse, include_in_schema=False)
    def relatorio(passagem_id: int):
        p = obter(passagem_id)
        if not p.arquivo_relatorio or not Path(p.arquivo_relatorio).exists():
            raise HTTPException(404, "O relatório só existe depois da aprovação final")
        return HTMLResponse(Path(p.arquivo_relatorio).read_text(encoding="utf-8"))

    return app
