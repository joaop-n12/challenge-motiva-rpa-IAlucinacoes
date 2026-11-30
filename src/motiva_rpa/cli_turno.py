"""Comandos da Sprint 2 (passagem de turno). Registrados em __main__.py."""

from __future__ import annotations

import json
import shutil
from datetime import timedelta
from types import SimpleNamespace

from .config import RAIZ, carregar_config
from .modelos import agora
from .modelos_turno import STATUS_TURNO


def _tabela(linhas, cabecalho) -> str:
    from .__main__ import _tabela as t

    return t(linhas, cabecalho)


def _fluxo(cfg=None):
    from .fluxo_turno import FluxoTurno

    return FluxoTurno.criar(cfg)


def _linhas(passagens) -> list[list[str]]:
    return [[p.codigo, p.turno, f"{p.operador_saida} → {p.operador_entrada}", p.criticidade or "—", p.status,
             (p.tipo_livro or "—"), f"{p.segundos_ia:.1f}s", (p.motor_ia or "—")[:24]] for p in passagens]


CABECALHO = ["passagem", "turno", "sai → entra", "criticidade", "status", "livro", "IA", "motor"]


def cmd_turno_demo(args) -> None:
    from .__main__ import cmd_demo
    from .amostras_turno import gerar_livros
    from .registro import Repositorio

    cfg = carregar_config()
    if cfg.envio_modo == "smtp" and not cfg.envio_redirecionar_para:
        cfg.envio_modo = "arquivo"
    if args.limpar:
        shutil.rmtree(cfg.banco_dados.parent / "livros", ignore_errors=True)
        shutil.rmtree(cfg.pasta_saida / "turnos", ignore_errors=True)
        shutil.rmtree(cfg.pasta_saida / "livros_demo", ignore_errors=True)
    if args.limpar or not cfg.banco_dados.exists() or not Repositorio(cfg.banco_dados).listar(limite=1):
        print("== 1/3  Sprint 1: criando as solicitações a partir das amostras ==")
        cmd_demo(SimpleNamespace(limpar=True))

    fluxo = _fluxo(cfg)
    agora_ = agora()
    turno_a = fluxo.cfg.turno_de(agora_ - timedelta(hours=16))
    turno_b = fluxo.cfg.turno_de(agora_ - timedelta(hours=8))
    turno_c = fluxo.cfg.turno_de(agora_)
    print(f"\n== 2/3  Gerando os livros fictícios do CCO ViaOeste ({turno_a} e {turno_b}) ==")
    livros = gerar_livros(fluxo.p.repo, cfg.pasta_saida / "livros_demo", turno_a, turno_b)
    for k, v in livros.items():
        print(f"  Livro {k}: {v.relative_to(RAIZ)}")

    print(f"\n== 3/3  Registrando as passagens (IA: {fluxo.motor.nome}) ==")
    cenarios = [
        ("A", "Carla Mendes", "Diego Rocha", turno_a, livros["A"], "PDF digitado: interdição ativa → VERMELHO"),
        ("B", "Diego Rocha", "Fernanda Lopes", turno_b, livros["B"], "FOTO do papel: sem interdição → AMARELO"),
        ("C", "Fernanda Lopes", "Marcelo Prado", turno_c, None, "sem livro → exceção PENDENTE_LIVRO"),
    ]
    feitas = []
    for _, sai, entra, turno, livro, descricao in cenarios:
        existente = fluxo.repo.aberta_do_turno("VIAOESTE", turno)
        if existente and existente.status != "PENDENTE_LIVRO":
            print(f"  {turno}: já existe {existente.codigo} em aberto (use --limpar para recomeçar)")
            continue
        p = fluxo.registrar(sai, entra, "VIAOESTE", livro, "", turno, canal="linha_de_comando")
        feitas.append((p, descricao))
    print()
    print(_tabela([l + [d] for l, (_, d) in zip(_linhas([p for p, _ in feitas]), feitas)], CABECALHO + ["cenário"]))
    print("\nNenhum turno foi passado: todos esperam a decisão humana.")
    print("Abra o painel:  python main.py painel   →  http://localhost:8000")


def cmd_turno(args) -> None:
    from .fluxo_turno import ErroPassagem

    fluxo = _fluxo()
    try:
        p = fluxo.registrar(args.saida, args.entrada, args.concessao, args.livro, args.relato or "", args.turno,
                            canal="linha_de_comando")
    except ErroPassagem as exc:
        raise SystemExit(f"Recusado ({exc.codigo}): {exc.mensagem}")
    print(_tabela(_linhas([p]), CABECALHO))
    if p.relatorio:
        print("\n" + p.relatorio.get("resumo_executivo", ""))
        for i, x in enumerate(p.relatorio.get("prioridades", []), 1):
            print(f"  {i}. {x}")


def cmd_turnos(args) -> None:
    fluxo = _fluxo()
    passagens = fluxo.repo.listar(args.status, args.limite)
    print(_tabela(_linhas(passagens), CABECALHO) if passagens else "Nenhuma passagem registrada.")


def cmd_decidir_turno(args) -> None:
    from .fluxo_turno import ErroPassagem

    fluxo = _fluxo()
    abrir = None if args.abrir is None else [int(x) for x in args.abrir.split(",") if x.strip().isdigit()]
    try:
        r = fluxo.aprovar_ou_devolver(args.id, args.aprovador, "DEVOLVER" if args.devolver else "APROVAR",
                          args.comentario or "", None, abrir)
    except ErroPassagem as exc:
        raise SystemExit(f"Recusado ({exc.codigo}): {exc.mensagem}")
    print(f"{r.passagem.codigo}: {r.mensagem}  [{STATUS_TURNO[r.passagem.status]}]")


def cmd_voz_turno(args) -> None:
    from . import agente_voz

    fluxo = _fluxo()
    agente_voz.configurar(fluxo.p)
    agente_voz.configurar_turno(fluxo)
    turno = args.turno or f"{agora():%Y-%m-%d}-VOZ"

    def chamar(nome: str, argumentos: dict) -> dict:
        print(f"\nAgente de voz → {nome}({json.dumps(argumentos, ensure_ascii=False)})")
        r = agente_voz.executar_ferramenta(nome, argumentos)
        print(f"  fala: \"{r.get('mensagem_para_falar')}\"")
        return r

    # 1. Quem sai pede para passar o turno, mas não manda nada → exceção
    chamar("iniciar_passagem_turno", {"operador_saida": "Fernanda Lopes", "operador_entrada": "Marcelo Prado",
                                      "turno": turno})
    # 2. Dita as ocorrências
    r = chamar("iniciar_passagem_turno", {
        "operador_saida": "Fernanda Lopes", "operador_entrada": "Marcelo Prado", "turno": turno,
        "relato": "1) SP-280 km 70+300 sentido capital, cerca rompida no canteiro, gado perto da cerca, "
                  "equipe da conservação acionada às 19h, ainda não chegou. "
                  "2) SP-270 km 88+200, pintura apagada, sem novidade. "
                  "3) Viatura I-03 voltou da manutenção."})
    # 3. Quem entra pede o resumo
    chamar("consultar_passagem_turno", {"passagem_id": r.get("passagem_id")})
    # 4. E aprova (com comentário, porque há pendências críticas que o relato não citou)
    d = chamar("decidir_passagem_turno", {"passagem_id": r.get("passagem_id"), "aprovador": "Marcelo Prado",
                                          "decisao": "APROVAR",
                                          "comentario": "Ciente das pendências do sistema; acompanho a cerca do km 70."})
    # 5. Turno vermelho: o supervisor também aprova por voz
    if d.get("status") == "AGUARDANDO_SUPERVISOR":
        chamar("decidir_passagem_turno", {"passagem_id": r.get("passagem_id"), "aprovador": "Simone Tavares",
                                          "decisao": "APROVAR", "comentario": "De acordo."})


def cmd_painel(args) -> None:
    import uvicorn

    from .web import criar_web

    print(f"Painel em http://localhost:{args.porta}  ·  API e agente de voz em http://localhost:{args.porta}/docs")
    uvicorn.run(criar_web(), host=args.host, port=args.porta)


def cmd_estimativa(args) -> None:
    from .estimativa import gerar_estimativa

    destino = gerar_estimativa()
    print(destino.read_text(encoding="utf-8"))
    print(f"\nGravado em {destino.relative_to(RAIZ)}")


def registrar_comandos(sub) -> None:
    p = sub.add_parser("turno-demo", help="Sprint 2: livros de exemplo e 3 passagens de turno")
    p.add_argument("--limpar", action="store_true", help="recria o banco, os livros e os relatórios")
    p.set_defaults(func=cmd_turno_demo)

    p = sub.add_parser("turno", help="Sprint 2: registra uma passagem de turno")
    p.add_argument("--saida", required=True, help="operador que sai")
    p.add_argument("--entrada", required=True, help="operador que entra")
    p.add_argument("--livro", help="PDF ou foto do livro de ocorrências")
    p.add_argument("--relato", help="ocorrências em texto (no lugar ou além do livro)")
    p.add_argument("--concessao", default="VIAOESTE")
    p.add_argument("--turno", help="ex.: 2026-11-30-NOITE (padrão: turno atual)")
    p.set_defaults(func=cmd_turno)

    p = sub.add_parser("turnos", help="Sprint 2: lista as passagens")
    p.add_argument("--status")
    p.add_argument("--limite", type=int, default=30)
    p.set_defaults(func=cmd_turnos)

    p = sub.add_parser("decidir-turno", help="Sprint 2: aprova ou devolve uma passagem")
    p.add_argument("id", type=int)
    p.add_argument("--aprovador", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--aprovar", action="store_true")
    g.add_argument("--devolver", action="store_true")
    p.add_argument("--comentario")
    p.add_argument("--abrir", help="itens que viram solicitação, ex.: 4 ou 3,4 (padrão: todos os propostos)")
    p.set_defaults(func=cmd_decidir_turno)

    p = sub.add_parser("voz-turno", help="Sprint 2: simula a passagem de turno pelo agente de voz")
    p.add_argument("--turno")
    p.set_defaults(func=cmd_voz_turno)

    p = sub.add_parser("painel", help="Sprint 2: painel do CCO + API (http://localhost:8000)")
    p.add_argument("--porta", type=int, default=8000)
    p.add_argument("--host", default="127.0.0.1")
    p.set_defaults(func=cmd_painel)

    sub.add_parser("estimativa", help="Sprint 2: recalcula a estimativa de ganho").set_defaults(func=cmd_estimativa)
