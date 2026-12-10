"""Cria e administra contas com usuário e senha.

    python gerenciar_usuarios.py listar
    python gerenciar_usuarios.py criar maria "Maria Silva"
    python gerenciar_usuarios.py criar moiseis "Moiseis Cecconello" --admin --banco moiseis
    python gerenciar_usuarios.py criar ana "Ana Lima" --banca --cota 10
    python gerenciar_usuarios.py senha maria            # sorteia senha temporária nova
    python gerenciar_usuarios.py ajustar maria --limite 15 --geradas 10
    python gerenciar_usuarios.py ajustar maria --banca --cota 0      # dono banca, sem teto
    python gerenciar_usuarios.py ajustar maria --sem-banca --desativar
    python gerenciar_usuarios.py remover maria
    python gerenciar_usuarios.py chave-mestra --gravar-em ~/.config/questoes/ambiente

A senha inicial é sempre temporária: a pessoa troca no primeiro acesso. Com
`--arquivo-senha CAMINHO` ela vai para um arquivo legível só pelo dono da
máquina, em vez de aparecer na tela.

A primeira conta criada liga o modo compartilhado, como o primeiro convite.
`--banco` aponta a conta para um banco que já existe (o identificador que
`gerenciar_convites.py listar` mostra), e é assim que quem usava convite leva
as questões para a conta.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
sys.path.insert(0, str(RAIZ / "src"))

from questoes.usuarios import (  # noqa: E402
    VARIAVEL_CIFRA, ErroDeConta, Usuarios, gerar_chave_mestra, senha_temporaria,
)


def _entregar_senha(login: str, senha: str, arquivo: str | None) -> None:
    if not arquivo:
        print(f"  Senha temporária de {login}: {senha}")
        print("  A pessoa troca no primeiro acesso.\n")
        return
    caminho = Path(arquivo).expanduser()
    # Criado já com 0600: escrever primeiro e restringir depois deixa uma
    # janela em que o arquivo é legível por qualquer usuário da máquina.
    descritor = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descritor, "w", encoding="utf-8") as saida:
        saida.write(f"{login}\n{senha}\n")
    print(f"  Senha temporária de {login} gravada em {caminho} (só o dono lê).")
    print("  Apague o arquivo depois do primeiro acesso.\n")


def _descrever(u: dict, cota_global: int) -> str:
    papel = "admin" if u["admin"] else "     "
    situacao = "" if u["ativo"] else "  DESATIVADA"
    teto = (f"{u['geracoes']}/{u['limite_de_geracoes']}" if u["limite_de_geracoes"]
            else "sem teto")
    if u["usa_chave_do_servidor"]:
        cota = u["cota_da_chave_do_servidor"]
        cota = cota_global if cota is None else cota
        banca = (f"{u['usos_da_chave_do_servidor']}/{cota}" if cota
                 else f"{u['usos_da_chave_do_servidor']}, sem teto")
    else:
        banca = "não"
    chaves = ", ".join(u["chaves"]) or "nenhuma"
    return (f"  {u['login']:<14} {papel}  {u['nome']:<28} banco: {u['identificador']:<20} "
            f"questões: {teto:<10} chave do servidor: {banca:<14} chaves guardadas: {chaves}"
            f"{situacao}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Contas do gerador de questões.")
    sub = parser.add_subparsers(dest="comando")
    sub.add_parser("listar")

    criar = sub.add_parser("criar")
    criar.add_argument("login")
    criar.add_argument("nome")
    criar.add_argument("--admin", action="store_true")
    criar.add_argument("--banco", help="identificador de um banco já existente")
    criar.add_argument("--banca", action="store_true", help="gerações pela chave do servidor")
    criar.add_argument("--cota", type=int, help="gerações que o servidor banca (0 = sem teto)")
    criar.add_argument("--arquivo-senha")

    senha = sub.add_parser("senha")
    senha.add_argument("login")
    senha.add_argument("--arquivo-senha")

    ajustar = sub.add_parser("ajustar")
    ajustar.add_argument("login")
    ajustar.add_argument("--admin", dest="admin", action="store_true", default=None)
    ajustar.add_argument("--sem-admin", dest="admin", action="store_false")
    ajustar.add_argument("--ativar", dest="ativo", action="store_true", default=None)
    ajustar.add_argument("--desativar", dest="ativo", action="store_false")
    ajustar.add_argument("--banca", dest="banca", action="store_true", default=None)
    ajustar.add_argument("--sem-banca", dest="banca", action="store_false")
    ajustar.add_argument("--cota", type=int)
    ajustar.add_argument("--usos", type=int, help="acerta o gasto já contado do servidor")
    ajustar.add_argument("--limite", type=int, help="teto de questões (0 = sem teto)")
    ajustar.add_argument("--geradas", type=int, help="quantas já gerou, para o teto valer do ponto certo")

    remover = sub.add_parser("remover")
    remover.add_argument("login")

    mestra = sub.add_parser("chave-mestra")
    mestra.add_argument("--gravar-em", help="acrescenta a variável a este arquivo de ambiente")

    args = parser.parse_args(argv[1:])
    usuarios = Usuarios()

    from questoes import config_app
    cota_global = int(config_app.carregar()["cota_por_convite"] or 0)

    try:
        if args.comando == "criar":
            conta, senha_inicial = usuarios.criar(
                args.login, args.nome, admin=args.admin, identificador=args.banco,
                usa_chave_do_servidor=args.banca, cota=args.cota,
            )
            print(f"\nConta criada: {conta['login']} ({conta['nome']}), "
                  f"banco '{conta['identificador']}'{', administradora' if conta['admin'] else ''}.")
            _entregar_senha(conta["login"], senha_inicial, args.arquivo_senha)
            return 0
        if args.comando == "senha":
            nova = senha_temporaria()
            usuarios.definir_senha(args.login, nova, temporaria=True)
            print("\nSenha redefinida. As sessões abertas desta conta foram encerradas.")
            _entregar_senha(args.login, nova, args.arquivo_senha)
            return 0
        if args.comando == "ajustar":
            campos = {"admin": args.admin, "ativo": args.ativo, "usa_chave_do_servidor": args.banca,
                      "limite_de_geracoes": args.limite, "geracoes": args.geradas,
                      "usos_da_chave_do_servidor": args.usos}
            if args.cota is not None:
                campos["cota_da_chave_do_servidor"] = args.cota
            conta = usuarios.atualizar(args.login, **campos)
            if conta is None:
                print(f"Conta {args.login} não encontrada.")
                return 1
            print("\n" + _descrever({**conta, "chaves": [
                c["provedor"] for c in usuarios.chaves_guardadas(args.login)]}, cota_global) + "\n")
            return 0
        if args.comando == "remover":
            if usuarios.remover(args.login):
                print(f"Conta {args.login} removida. O banco de questões continua guardado.")
                return 0
            print(f"Conta {args.login} não encontrada.")
            return 1
        if args.comando == "chave-mestra":
            return _chave_mestra(args.gravar_em)
    except ErroDeConta as exc:
        print(f"Recusado: {exc}")
        return 1

    lista = usuarios.listar()
    if not lista:
        print("\nNenhuma conta. Crie a primeira com: "
              'python gerenciar_usuarios.py criar LOGIN "Nome" --admin\n')
        return 0
    print(f"\n{len(lista)} conta(s):\n")
    for u in lista:
        print(_descrever(u, cota_global))
    if not os.environ.get(VARIAVEL_CIFRA):
        print(f"\n  Aviso: {VARIAVEL_CIFRA} não está neste ambiente. O servidor só guarda "
              "chaves de API se ela estiver no ambiente dele.")
    print()
    return 0


def _chave_mestra(destino: str | None) -> int:
    """Gera a chave que cifra as chaves de API guardadas.

    Trocar a chave-mestra depois torna ilegíveis as chaves já guardadas (cada
    pessoa cadastra de novo). Por isso gravar recusa um arquivo que já a tem.
    """
    chave = gerar_chave_mestra()
    if not destino:
        print(f"{VARIAVEL_CIFRA}={chave}")
        return 0
    caminho = Path(destino).expanduser()
    existente = caminho.read_text(encoding="utf-8") if caminho.exists() else ""
    if any(linha.startswith(f"{VARIAVEL_CIFRA}=") for linha in existente.splitlines()):
        print(f"{caminho} já define {VARIAVEL_CIFRA}. Nada foi alterado.")
        return 1
    separador = "" if not existente or existente.endswith("\n") else "\n"
    descritor = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descritor, "a", encoding="utf-8") as saida:
        saida.write(f"{separador}{VARIAVEL_CIFRA}={chave}\n")
    print(f"{VARIAVEL_CIFRA} acrescentada a {caminho}. Reinicie o serviço para valer.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
