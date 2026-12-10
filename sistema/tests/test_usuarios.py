"""Contas com usuário e senha, convivendo com os convites.

Os pontos sensíveis são três: a senha e a sessão não podem estar legíveis no
arquivo, a chave de API guardada não pode estar legível no arquivo, e a conta
não pode alcançar o banco de outra pessoa nem administrar sem ser administradora.
"""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from api import main as api_main
from questoes.banco import BancoQuestoes
from questoes.convites import Convites
from questoes.usuarios import ErroDeConta, Usuarios, conferir_senha, gerar_chave_mestra, hash_senha

from test_api import ESPECIFICACAO, LLMFake

SENHA = "senha-boa-123"


@pytest.fixture
def contas(tmp_path, monkeypatch):
    usuarios = Usuarios(tmp_path / "usuarios.db")
    monkeypatch.setattr(api_main, "_usuarios", usuarios)
    monkeypatch.setattr(api_main, "_banco", BancoQuestoes(tmp_path / "banco.db"))
    monkeypatch.setattr(api_main, "_convites", Convites(tmp_path / "convites.json"))
    monkeypatch.setattr(api_main.config_app, "ARQUIVO", tmp_path / "config.json")
    monkeypatch.setattr(api_main, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setenv("QUESTOES_CHAVE_CIFRA", gerar_chave_mestra())
    chaves_usadas = []

    def provedor_fake(nome, modelo=None, api_key=None, url=None):
        chaves_usadas.append(api_key)
        return LLMFake()

    monkeypatch.setattr(api_main, "criar_provedor", provedor_fake)
    return usuarios, TestClient(api_main.app), chaves_usadas


def _conta_pronta(usuarios, cliente, login="maria", admin=False, **extra):
    """Cria a conta, entra e troca a senha temporária; devolve o cabeçalho."""
    _, temporaria = usuarios.criar(login, extra.pop("nome", login.title()), admin=admin, **extra)
    sessao = cliente.post("/api/sessao", json={"login": login, "senha": temporaria}).json()["sessao"]
    nova = cliente.post(
        "/api/conta/senha", json={"atual": temporaria, "nova": SENHA},
        headers={"X-Sessao": sessao},
    ).json()["sessao"]
    return {"X-Sessao": nova}


# ------------------------------------------------------------------ senhas
def test_senha_vira_hash_com_sal():
    a, b = hash_senha("segredo-123"), hash_senha("segredo-123")
    assert a != b  # sal diferente a cada vez
    assert "segredo" not in a
    assert conferir_senha("segredo-123", a)
    assert not conferir_senha("segredo-124", a)


def test_arquivo_so_nasce_com_a_primeira_conta(tmp_path):
    """Importar ou consultar não pode ligar o modo compartilhado."""
    usuarios = Usuarios(tmp_path / "usuarios.db")
    assert usuarios.identificar("qualquer") is None
    assert usuarios.listar() == []
    assert not usuarios.modo_compartilhado
    usuarios.criar("ana", "Ana")
    assert usuarios.modo_compartilhado


def test_conta_cria_modo_compartilhado_e_exige_entrada(contas):
    usuarios, cliente, _ = contas
    assert cliente.get("/api/estado").json()["compartilhado"] is False
    usuarios.criar("ana", "Ana")
    assert cliente.get("/api/estado").status_code == 401


def test_login_invalido_e_senha_curta_sao_recusados(contas):
    usuarios, _, _ = contas
    with pytest.raises(ErroDeConta):
        usuarios.criar("Ana Maria", "Ana")
    with pytest.raises(ErroDeConta):
        usuarios.criar("ana", "Ana", "curta")
    usuarios.criar("ana", "Ana")
    with pytest.raises(ErroDeConta, match="Já existe"):
        usuarios.criar("ana", "Outra Ana")


# ------------------------------------------------------------------ sessões
def test_senha_errada_e_login_inexistente_respondem_igual(contas):
    usuarios, cliente, _ = contas
    usuarios.criar("ana", "Ana", SENHA)
    errada = cliente.post("/api/sessao", json={"login": "ana", "senha": "outra-senha"})
    inexistente = cliente.post("/api/sessao", json={"login": "zeca", "senha": "outra-senha"})
    assert errada.status_code == inexistente.status_code == 401
    assert errada.json() == inexistente.json()


def test_tentativas_em_serie_bloqueiam_a_conta(contas):
    usuarios, cliente, _ = contas
    usuarios.criar("ana", "Ana", SENHA)
    for _ in range(usuarios.MAXIMO_FALHAS):
        cliente.post("/api/sessao", json={"login": "ana", "senha": "chute-errado"})
    certa = cliente.post("/api/sessao", json={"login": "ana", "senha": SENHA})
    assert certa.status_code == 401
    assert "Muitas tentativas" in certa.json()["detail"]


def test_senha_temporaria_so_abre_a_propria_conta(contas):
    usuarios, cliente, _ = contas
    _, temporaria = usuarios.criar("ana", "Ana")
    resposta = cliente.post("/api/sessao", json={"login": "ana", "senha": temporaria}).json()
    assert resposta["conta"]["trocar_senha"] is True
    cabecalho = {"X-Sessao": resposta["sessao"]}
    assert cliente.get("/api/estado", headers=cabecalho).status_code == 428
    assert cliente.get("/api/conta", headers=cabecalho).status_code == 200


def test_trocar_senha_derruba_as_outras_sessoes(contas):
    usuarios, cliente, _ = contas
    cabecalho = _conta_pronta(usuarios, cliente)
    outra = {"X-Sessao": cliente.post(
        "/api/sessao", json={"login": "maria", "senha": SENHA}).json()["sessao"]}
    assert cliente.get("/api/estado", headers=outra).status_code == 200

    nova = cliente.post("/api/conta/senha", json={"atual": SENHA, "nova": "outra-senha-boa"},
                        headers=cabecalho).json()["sessao"]
    assert cliente.get("/api/estado", headers=outra).status_code == 401
    assert cliente.get("/api/estado", headers=cabecalho).status_code == 401
    assert cliente.get("/api/estado", headers={"X-Sessao": nova}).status_code == 200


def test_sair_encerra_a_sessao(contas):
    usuarios, cliente, _ = contas
    cabecalho = _conta_pronta(usuarios, cliente)
    cliente.delete("/api/sessao", headers=cabecalho)
    assert cliente.get("/api/estado", headers=cabecalho).status_code == 401


def test_conta_desativada_perde_a_sessao_e_nao_entra(contas):
    usuarios, cliente, _ = contas
    _conta_pronta(usuarios, cliente, "chefe", admin=True)
    cabecalho = _conta_pronta(usuarios, cliente)
    usuarios.atualizar("maria", ativo=False)
    assert cliente.get("/api/estado", headers=cabecalho).status_code == 401
    assert cliente.post("/api/sessao", json={"login": "maria", "senha": SENHA}).status_code == 401


def test_arquivo_nao_guarda_senha_nem_token(contas, tmp_path):
    usuarios, cliente, _ = contas
    cabecalho = _conta_pronta(usuarios, cliente)
    bruto = (tmp_path / "usuarios.db").read_bytes()
    assert SENHA.encode() not in bruto
    assert cabecalho["X-Sessao"].encode() not in bruto


# ---------------------------------------------------------------- banco
def test_conta_herda_o_banco_pelo_identificador(contas):
    """A conta do orientador aponta para o banco que o convite dele já usava."""
    usuarios, cliente, _ = contas
    convite = api_main._convites.criar("Moiseis")
    cliente.post("/api/banco", json=_ciclo(cliente, {"X-Convite": convite["codigo"]}),
                 headers={"X-Convite": convite["codigo"]})

    cabecalho = _conta_pronta(usuarios, cliente, "moiseis", nome="Moiseis Cecconello",
                              identificador="moiseis")
    assert cliente.get("/api/estado", headers=cabecalho).json()["total_no_banco"] == 1


def test_contas_nao_veem_o_banco_uma_da_outra(contas):
    usuarios, cliente, _ = contas
    maria = _conta_pronta(usuarios, cliente, "maria", usa_chave_do_servidor=True)
    joao = _conta_pronta(usuarios, cliente, "joao")
    api_main.os.environ["ANTHROPIC_API_KEY"] = "sk-do-dono"
    try:
        cliente.post("/api/banco", json=_ciclo(cliente, maria), headers=maria)
    finally:
        del api_main.os.environ["ANTHROPIC_API_KEY"]
    assert cliente.get("/api/banco", headers=maria).json() != []
    assert cliente.get("/api/banco", headers=joao).json() == []


def _ciclo(cliente, cabecalho):
    """Gera um ciclo com o LLM fake e devolve o resultado pronto para salvar."""
    tarefa = cliente.post("/api/gerar", json=ESPECIFICACAO,
                          headers={**cabecalho, "X-Chave-API": "sk-teste"}).json()["tarefa"]
    for _ in range(200):
        andamento = cliente.get(f"/api/gerar/{tarefa}", headers=cabecalho).json()
        if andamento["estado"] != "executando":
            return andamento["resultado"]
    raise AssertionError("o ciclo não terminou")


# ---------------------------------------------------------- chaves guardadas
def test_chave_guardada_paga_a_geracao_e_fica_cifrada(contas, tmp_path):
    usuarios, cliente, chaves_usadas = contas
    cabecalho = _conta_pronta(usuarios, cliente)
    assert cliente.post("/api/gerar", json=ESPECIFICACAO, headers=cabecalho).status_code == 402

    guardada = cliente.post("/api/conta/chaves", json={"provedor": "anthropic",
                                                      "chave": "sk-ant-segredo-9876"},
                            headers=cabecalho).json()["chaves"]
    assert guardada[0]["final"] == "9876"
    assert "sk-ant-segredo" not in str(cliente.get("/api/conta", headers=cabecalho).json())
    assert cliente.get("/api/estado", headers=cabecalho).json()["chave_presente"] is True

    assert cliente.post("/api/gerar", json=ESPECIFICACAO, headers=cabecalho).status_code == 200
    assert chaves_usadas[-1] == "sk-ant-segredo-9876"
    assert b"sk-ant-segredo" not in (tmp_path / "usuarios.db").read_bytes()


def test_chave_no_cabecalho_tem_precedencia(contas):
    usuarios, cliente, chaves_usadas = contas
    cabecalho = _conta_pronta(usuarios, cliente)
    cliente.post("/api/conta/chaves", json={"provedor": "anthropic", "chave": "sk-guardada"},
                 headers=cabecalho)
    cliente.post("/api/gerar", json=ESPECIFICACAO,
                 headers={**cabecalho, "X-Chave-API": "sk-do-navegador"})
    assert chaves_usadas[-1] == "sk-do-navegador"


def test_chave_guardada_vem_antes_da_banca_do_dono(contas, monkeypatch):
    usuarios, cliente, chaves_usadas = contas
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-do-dono")
    cabecalho = _conta_pronta(usuarios, cliente, usa_chave_do_servidor=True)
    cliente.post("/api/conta/chaves", json={"provedor": "anthropic", "chave": "sk-dela"},
                 headers=cabecalho)
    cliente.post("/api/gerar", json=ESPECIFICACAO, headers=cabecalho)
    assert chaves_usadas[-1] == "sk-dela"
    assert usuarios.usos("maria") == 0  # o dono não pagou


def test_chave_de_outro_provedor_nao_serve(contas):
    usuarios, cliente, _ = contas
    cabecalho = _conta_pronta(usuarios, cliente)
    cliente.post("/api/conta/chaves", json={"provedor": "openai", "chave": "sk-openai"},
                 headers=cabecalho)
    assert cliente.post("/api/gerar", json=ESPECIFICACAO,
                        headers={**cabecalho, "X-Provedor": "anthropic"}).status_code == 402


def test_sem_chave_mestra_o_servidor_recusa_guardar(contas, monkeypatch):
    usuarios, cliente, _ = contas
    cabecalho = _conta_pronta(usuarios, cliente)
    monkeypatch.delenv("QUESTOES_CHAVE_CIFRA")
    resposta = cliente.post("/api/conta/chaves", json={"provedor": "anthropic", "chave": "sk-x"},
                            headers=cabecalho)
    assert resposta.status_code == 503
    assert usuarios.chaves_guardadas("maria") == []


def test_mestra_trocada_torna_a_chave_ausente_e_nao_um_erro(contas, monkeypatch):
    usuarios, cliente, _ = contas
    cabecalho = _conta_pronta(usuarios, cliente)
    cliente.post("/api/conta/chaves", json={"provedor": "anthropic", "chave": "sk-x"},
                 headers=cabecalho)
    monkeypatch.setenv("QUESTOES_CHAVE_CIFRA", gerar_chave_mestra())
    assert cliente.post("/api/gerar", json=ESPECIFICACAO, headers=cabecalho).status_code == 402


def test_convite_nao_guarda_chave_no_servidor(contas):
    _, cliente, _ = contas
    convite = api_main._convites.criar("Convidado")
    resposta = cliente.post("/api/conta/chaves", json={"provedor": "anthropic", "chave": "sk"},
                            headers={"X-Convite": convite["codigo"]})
    assert resposta.status_code == 403


# ------------------------------------------------------------- tetos e cota
def test_teto_de_questoes_vale_para_a_conta(contas):
    usuarios, cliente, _ = contas
    cabecalho = {**_conta_pronta(usuarios, cliente), "X-Chave-API": "sk"}
    usuarios.atualizar("maria", limite_de_geracoes=1)
    assert cliente.post("/api/gerar", json=ESPECIFICACAO, headers=cabecalho).status_code == 200
    segunda = cliente.post("/api/gerar", json=ESPECIFICACAO, headers=cabecalho)
    assert segunda.status_code == 429
    assert "Esta conta" in segunda.json()["detail"]


def test_banca_do_dono_conta_na_conta(contas, monkeypatch):
    usuarios, cliente, chaves_usadas = contas
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-do-dono")
    cabecalho = _conta_pronta(usuarios, cliente, usa_chave_do_servidor=True, cota=1)
    assert cliente.post("/api/gerar", json=ESPECIFICACAO, headers=cabecalho).status_code == 200
    assert chaves_usadas[-1] == "sk-do-dono"
    assert cliente.post("/api/gerar", json=ESPECIFICACAO, headers=cabecalho).status_code == 429


def test_convites_continuam_funcionando_ao_lado_das_contas(contas):
    usuarios, cliente, _ = contas
    usuarios.criar("ana", "Ana")
    convite = api_main._convites.criar("Convidado")
    cabecalho = {"X-Convite": convite["codigo"], "X-Chave-API": "sk"}
    assert cliente.get("/api/estado", headers=cabecalho).json()["origem"] == "convite"
    assert cliente.post("/api/gerar", json=ESPECIFICACAO, headers=cabecalho).status_code == 200


# ------------------------------------------------------------- administração
def test_so_administrador_gerencia_contas(contas):
    usuarios, cliente, _ = contas
    comum = _conta_pronta(usuarios, cliente)
    assert cliente.get("/api/usuarios", headers=comum).status_code == 403
    assert cliente.get("/api/convites", headers=comum).status_code == 403
    assert cliente.post("/api/usuarios", json={"login": "x", "nome": "X"},
                        headers=comum).status_code == 403


def test_administrador_cria_conta_e_redefine_senha(contas):
    usuarios, cliente, _ = contas
    chefe = _conta_pronta(usuarios, cliente, "chefe", admin=True)
    assert cliente.get("/api/convites", headers=chefe).status_code == 200

    criada = cliente.post("/api/usuarios", json={"login": "Bia", "nome": "Beatriz Souza"},
                          headers=chefe).json()
    assert criada["login"] == "bia"
    assert criada["identificador"] == "beatriz-souza"
    entrou = cliente.post("/api/sessao", json={"login": "bia", "senha": criada["senha_temporaria"]})
    assert entrou.status_code == 200

    nova = cliente.post("/api/usuarios/bia/senha", headers=chefe).json()["senha_temporaria"]
    sessao_velha = {"X-Sessao": entrou.json()["sessao"]}
    assert cliente.get("/api/conta", headers=sessao_velha).status_code == 401
    assert cliente.post("/api/sessao", json={"login": "bia", "senha": nova}).status_code == 200

    lista = cliente.get("/api/usuarios", headers=chefe).json()["usuarios"]
    assert {u["login"] for u in lista} == {"chefe", "bia"}
    assert all("senha_hash" not in u for u in lista)


def test_ultimo_administrador_nao_se_remove(contas):
    usuarios, cliente, _ = contas
    chefe = _conta_pronta(usuarios, cliente, "chefe", admin=True)
    assert cliente.post("/api/usuarios/chefe", json={"admin": False},
                        headers=chefe).status_code == 409
    assert cliente.delete("/api/usuarios/chefe", headers=chefe).status_code == 409
    assert usuarios.obter("chefe")["admin"] is True


def test_remover_conta_apaga_chaves_mas_preserva_banco(contas, tmp_path):
    usuarios, cliente, _ = contas
    chefe = _conta_pronta(usuarios, cliente, "chefe", admin=True)
    maria = _conta_pronta(usuarios, cliente)
    cliente.post("/api/conta/chaves", json={"provedor": "anthropic", "chave": "sk"},
                 headers=maria)
    cliente.post("/api/banco", json=_ciclo(cliente, maria), headers=maria)
    assert cliente.delete("/api/usuarios/maria", headers=chefe).status_code == 200
    with sqlite3.connect(tmp_path / "usuarios.db") as conexao:
        assert conexao.execute("SELECT COUNT(*) FROM chaves").fetchone()[0] == 0
    assert api_main._banco.total(dono="maria") == 1


def test_senha_avulsa_de_admin_continua_valendo(contas):
    _, cliente, _ = contas
    api_main.config_app.salvar({"chave_admin": "senha-avulsa-longa"})
    assert cliente.get("/api/usuarios",
                       headers={"X-Chave-Admin": "senha-avulsa-longa"}).status_code == 200
