"""Relatório final da passagem de turno (HTML pronto para imprimir / salvar em PDF)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .modelos import CATEGORIAS, URGENCIAS
from .modelos_turno import CRITICIDADE, STATUS_TURNO, PassagemTurno

PASTA_TEMPLATES = Path(__file__).resolve().parent / "templates"


def _data(iso: str | None) -> str:
    if not iso:
        return "—"
    return datetime.fromisoformat(iso).strftime("%d/%m/%Y %H:%M")


def _turno(turno: str) -> str:
    partes = (turno or "").split("-")
    return f"{partes[3].capitalize()} de {partes[2]}/{partes[1]}/{partes[0]}" if len(partes) == 4 else turno


def ambiente() -> Environment:
    env = Environment(loader=FileSystemLoader(PASTA_TEMPLATES), autoescape=select_autoescape(["html"]))
    env.filters["data"] = _data
    env.filters["turno"] = _turno
    env.filters["pct"] = lambda v: f"{float(v or 0):.0%}"
    env.globals.update(STATUS_TURNO=STATUS_TURNO, CRITICIDADE=CRITICIDADE, CATEGORIAS=CATEGORIAS, URGENCIAS=URGENCIAS)
    return env


def renderizar_relatorio(p: PassagemTurno, historico: list[dict]) -> str:
    return ambiente().get_template("relatorio_turno.html").render(p=p, a=p.analise_obj, historico=historico)


def salvar_relatorio(p: PassagemTurno, historico: list[dict], pasta: Path) -> Path:
    pasta = Path(pasta)
    pasta.mkdir(parents=True, exist_ok=True)
    destino = pasta / f"{p.codigo}_{p.turno}.html"
    destino.write_text(renderizar_relatorio(p, historico), encoding="utf-8")
    return destino
