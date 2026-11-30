"""Registro das passagens de turno no MESMO banco SQLite da Sprint 1.

Tabelas:
- ``passagens_turno``: uma linha por passagem (livro, leitura da IA, análise das
  regras, relatório, aprovações e status);
- ``historico_turno``: trilha de auditoria de cada passagem.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import fields
from pathlib import Path

from .modelos import agora
from .modelos_turno import STATUS_TURNO_ABERTOS, PassagemTurno

COLUNAS_JSON = {"avisos_ia", "leitura", "analise", "relatorio", "aprovacoes", "solicitacoes_abertas"}
TIPOS = {"id": "INTEGER PRIMARY KEY AUTOINCREMENT", "segundos_ia": "REAL", "texto_editado": "INTEGER"}


class RepositorioTurno:
    def __init__(self, caminho: Path):
        self.caminho = Path(caminho)
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        with self._conexao() as con:
            colunas = ", ".join(f"{f.name} {TIPOS.get(f.name, 'TEXT')}" for f in fields(PassagemTurno))
            con.execute(f"CREATE TABLE IF NOT EXISTS passagens_turno ({colunas})")
            con.execute("""CREATE TABLE IF NOT EXISTS historico_turno (
                id INTEGER PRIMARY KEY AUTOINCREMENT, passagem_id INTEGER, data TEXT, evento TEXT, detalhe TEXT)""")

    @contextmanager
    def _conexao(self):
        con = sqlite3.connect(self.caminho)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        finally:
            con.close()

    @staticmethod
    def _linha(p: PassagemTurno) -> dict:
        d = p.como_dict()
        for c in COLUNAS_JSON:
            d[c] = json.dumps(d[c], ensure_ascii=False)
        d["texto_editado"] = int(bool(d["texto_editado"]))
        return d

    @staticmethod
    def _objeto(row: sqlite3.Row) -> PassagemTurno:
        d = dict(row)
        for c in COLUNAS_JSON:
            d[c] = json.loads(d[c]) if d.get(c) else ([] if c in ("avisos_ia", "aprovacoes", "solicitacoes_abertas") else {})
        d["texto_editado"] = bool(d.get("texto_editado"))
        return PassagemTurno(**d)

    def inserir(self, p: PassagemTurno) -> PassagemTurno:
        p.criado_em = p.atualizado_em = agora().isoformat()
        linha = self._linha(p)
        linha.pop("id")
        with self._conexao() as con:
            cur = con.execute(f"INSERT INTO passagens_turno ({', '.join(linha)}) VALUES "
                              f"({', '.join(':' + c for c in linha)})", linha)
            p.id = cur.lastrowid
        return p

    def atualizar(self, p: PassagemTurno) -> PassagemTurno:
        p.atualizado_em = agora().isoformat()
        linha = self._linha(p)
        with self._conexao() as con:
            con.execute(f"UPDATE passagens_turno SET {', '.join(f'{c} = :{c}' for c in linha if c != 'id')} "
                        "WHERE id = :id", linha)
        return p

    def evento(self, p: PassagemTurno, evento: str, detalhe: str = "") -> None:
        with self._conexao() as con:
            con.execute("INSERT INTO historico_turno (passagem_id, data, evento, detalhe) VALUES (?, ?, ?, ?)",
                        (p.id, agora().isoformat(), evento, detalhe))

    def obter(self, passagem_id: int) -> PassagemTurno | None:
        with self._conexao() as con:
            row = con.execute("SELECT * FROM passagens_turno WHERE id = ?", (int(passagem_id),)).fetchone()
        return self._objeto(row) if row else None

    def listar(self, status: str | None = None, limite: int = 100) -> list[PassagemTurno]:
        sql, params = "SELECT * FROM passagens_turno", []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        with self._conexao() as con:
            rows = con.execute(sql + " ORDER BY id DESC LIMIT ?", (*params, limite)).fetchall()
        return [self._objeto(r) for r in rows]

    def aberta_do_turno(self, concessao: str, turno: str) -> PassagemTurno | None:
        marcas = ", ".join("?" for _ in STATUS_TURNO_ABERTOS)
        with self._conexao() as con:
            row = con.execute(
                f"SELECT * FROM passagens_turno WHERE concessao = ? AND turno = ? AND status IN ({marcas}) "
                "ORDER BY id DESC LIMIT 1", (concessao, turno, *STATUS_TURNO_ABERTOS)).fetchone()
        return self._objeto(row) if row else None

    def ultima_do_turno(self, concessao: str, turno: str) -> PassagemTurno | None:
        with self._conexao() as con:
            row = con.execute("SELECT * FROM passagens_turno WHERE concessao = ? AND turno = ? ORDER BY id DESC "
                              "LIMIT 1", (concessao, turno)).fetchone()
        return self._objeto(row) if row else None

    def historico(self, passagem_id: int) -> list[dict]:
        with self._conexao() as con:
            return [dict(r) for r in con.execute(
                "SELECT * FROM historico_turno WHERE passagem_id = ? ORDER BY id", (passagem_id,)).fetchall()]
